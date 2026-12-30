#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Windows 10/11 first-run check for the portable AI partition.

Parallel to firstrun.py (Linux). Does not modify Linux files, fstab, or
Linux runtime binaries. Stdlib only; Python 3.8+.
Usage:
  firstrun-win.py [--check|--dry-run|--menu-check]
  firstrun-win.py --password-gate|--password-set [--first]|--password-status
"""
import argparse, base64, getpass, hashlib, hmac, json, os, platform
import secrets, shutil, subprocess, sys
from pathlib import Path

import local_storage as storage
import model_admin as admin
ROOT = Path(__file__).resolve().parent
CONFIG = storage.path("config")
PASSWORD_FILE = CONFIG / "password.json"
MANIFEST_FILE = ROOT / "config/model-manifest.json"
PORTABLE = (ROOT / "config/portable.json").is_file()
STATE_FILE = CONFIG / "firstrun-win-state.json"
PROFILE_FILE = CONFIG / "host-profile-win.json"
PASSWORD_ITERATIONS = 600000
SETTINGS_FILE = CONFIG / "memory-settings.json"
DEFAULT_SETTINGS = {"auto_swap": True, "mmap": True}
# Per-computer completion marker (NOT on the SSD: a fresh computer still
# needs its own firstrun). ai-win.py checks it and opens straight into
# the menu instead of showing the setup wizard again.
SETUP_DONE_FILE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ai-win-runtime" / "setup-done"

def compiler_local_copy():
    """Resident compiler: copy small model to host localai (SHA-verified)."""
    try:
        import instruction_compiler as compiler
        if compiler.model_available():
            path = compiler.effective_model_path()
            print(" [compiler] local copy:", path)
    except Exception as e:
        print(" [compiler] local copy skipped:", e)

def refresh_storage_paths():
    """Rebind host-storage globals after firstrun chooses a localai folder."""
    global CONFIG, PASSWORD_FILE, STATE_FILE, PROFILE_FILE, SETTINGS_FILE
    CONFIG = storage.path("config")
    PASSWORD_FILE = CONFIG / "password.json"
    STATE_FILE = CONFIG / "firstrun-win-state.json"
    PROFILE_FILE = CONFIG / "host-profile-win.json"
    SETTINGS_FILE = CONFIG / "memory-settings.json"
def mark_setup_done():
    try:
        SETUP_DONE_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETUP_DONE_FILE.touch(exist_ok=True)
    except Exception:
        pass
    return SETUP_DONE_FILE

TEXT_MODELS = [
    ("models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf", 21166757664),
    ("models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf", 94137093632),
    ("models/qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensensored-Q3_K_M.gguf".replace("Uncensensored","Uncensored"), 189510738752),
]
IMAGE_FILES = [
    ("models/flux1-dev/flux1-dev-Q5_K_S.gguf", 8285267232),
    ("models/flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf", 3293271232),
    ("models/flux1-dev/clip_l.safetensors", 246144152),
    ("models/flux1-dev/ae.safetensors", 335304388),
    ("models/realvisxl-v5/RealVisXL_V5.0_fp16.safetensors", 6938065488),
    ("models/realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors", 6938065512),
    ("models/chroma1-hd/Chroma1-HD-Q8_0.gguf", 9735409824),
    ("models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors", 14135121080),
    ("models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf", 4280406144),
    ("models/lustify/wan_2.1_vae.safetensors", 253815318),
    ("models/pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf", 12701058080),
    ("models/bigasp-3/3fph2juh_flux2klein9b.safetensors", 18157185168),
    ("models/bigasp-3/Qwen3-8B-Q8_0.gguf", 8709519168),
    ("models/bigasp-3/flux2-vae.safetensors", 336211292),
    ("models/cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors", 13875718752),
    ("models/upscaler/4x-UltraSharp.pth", 66961958),
    ("models/translate/qwen2.5-0.5b-instruct-q5_k_m.gguf", 522186592),
]
ALT_BYTES = {"models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors": 13148974712}
REQUIRED_DIRS = ["models", "config", "runtime"]
WRITABLE_DIRS = []

def read_json(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None

def write_atomic(p, text):
    # Pengwin/WinFsp: opening an existing partition file with 'w' (truncate)
    # fails with Errno 22, and a leftover fixed-name temp file hits the same
    # error on the next run. Write a fresh unique temp file with 'wb', then
    # os.replace over the target (verified on the mount); fall back to r+b
    # in-place write padded with newlines to the old size if replace fails.
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    tmp = None
    for _ in range(20):
        cand = p.with_name(p.name + ".tmp-%d-%s" % (os.getpid(), os.urandom(4).hex()))
        if not cand.exists():
            tmp = cand
            break
    if tmp is not None:
        try:
            with open(str(tmp), "wb") as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            os.replace(str(tmp), str(p))
            return
        except OSError:
            try:
                tmp.unlink()
            except Exception:
                pass
    old = p.stat().st_size if p.exists() else 0
    mode = "r+b" if p.exists() else "wb"
    with open(str(p), mode) as f:
        f.seek(0); f.write(data)
        if len(data) < old:
            f.write(b"\n" * (old - len(data)))
        f.flush(); os.fsync(f.fileno())

def load_password_config():
    if not PASSWORD_FILE.is_file():
        return None
    cfg = read_json(PASSWORD_FILE)
    if not isinstance(cfg, dict) or "enabled" not in cfg:
        return {"corrupt": True}
    return cfg

def password_status():
    cfg = load_password_config()
    if cfg is None:
        return "unconfigured"
    if cfg.get("corrupt"):
        return "corrupt"
    return "enabled" if cfg.get("enabled") else "disabled"

def verify_password(password, cfg):
    try:
        salt = base64.b64decode(cfg["salt"]); expected = base64.b64decode(cfg["hash"])
        iterations = int(cfg.get("iterations", PASSWORD_ITERATIONS))
    except Exception:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)

def write_password_config(password):
    import datetime
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if password:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
        cfg = {"enabled": True, "algo": "pbkdf2_hmac_sha256", "iterations": PASSWORD_ITERATIONS,
               "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(digest).decode(),
               "updated": now}
    else:
        cfg = {"enabled": False, "updated": now}
    write_atomic(PASSWORD_FILE, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")

def password_gate():
    cfg = load_password_config()
    if cfg is None or not cfg.get("enabled"):
        if cfg and cfg.get("corrupt"):
            print("Password config corrupt; run firstrun-win.py --password-set", file=sys.stderr)
            return 1
        return 0
    for attempt in range(3):
        try:
            pw = getpass.getpass("Launch password: ")
        except (EOFError, KeyboardInterrupt):
            return 1
        if verify_password(pw, cfg):
            return 0
        print("Wrong password, %d attempts left" % (2 - attempt))
    return 1

def set_password_interactive(first=False):
    cfg = load_password_config()
    try:
        if cfg and cfg.get("enabled"):
            for attempt in range(3):
                if verify_password(getpass.getpass("Current password: "), cfg):
                    break
                print("Wrong, %d left" % (2 - attempt))
            else:
                return 1
        while True:
            pw = getpass.getpass("New launch password (empty = none): ")
            if not pw or getpass.getpass("Confirm: ") == pw:
                break
            print("Mismatch, retry")
    except (EOFError, KeyboardInterrupt):
        return 1
    write_password_config(pw)
    print("Launch password set." if pw else "Launch password disabled.")
    return 0

def file_state(rel, size):
    p = ROOT / rel
    if not p.is_file():
        return "NOT INSTALLED"
    actual = p.stat().st_size
    if actual == size or actual == ALT_BYTES.get(rel):
        return "READY"
    return "SIZE MISMATCH (%d != %d)" % (actual, size)

def find_sd_cli():
    env = os.environ.get("AI_SD_CLI")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates += [
        ROOT / "runtime" / "sd-cpp-win" / "sd-cli.exe",
        ROOT / "runtime" / "sd-cpp" / "sd-cli.exe",
    ]
    for c in candidates:
        if c and c.is_file():
            return c
    found = shutil.which("sd-cli.exe") or shutil.which("sd-cli")
    return Path(found) if found else None

# sd-cli-required-options: keep in sync across firstrun* + tools/runtime_check.py
SD_CLI_REQUIRED_OPTIONS = ("--backend", "--params-backend", "--max-ram", "--max-vram",
    "--threads", "--batched-cfg", "--attn-type",
    "--vae-segmented", "--vae-scratch-dir",
    "--vae-workspace-mb", "--checkpoint-dir",
    "--resume-from", "--disable-prefetch",
    "--mmap", "--no-mmap", "--diffusion-model",
    "--t5xxl", "--clip_l", "--llm", "--vae",
    "--cfg-scale", "--sampling-method", "--scheduler",
    "--flow-shift", "--clip-skip", "--extra-sample-args",
    "--linear-type", "--init-img", "--strength",
    "--steps", "--seed")

def sd_cli_missing_options(sd):
    try:
        r = subprocess.run([str(sd), "--help"], capture_output=True,
                           text=True, timeout=20)
        help_text = (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return list(SD_CLI_REQUIRED_OPTIONS)
    return [opt for opt in SD_CLI_REQUIRED_OPTIONS if opt not in help_text]

def find_text_engine():
    env = os.environ.get("AI_TEXT_ENGINE")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates += [
        ROOT / "runtime" / "llama-win" / "llama-server.exe",
        ROOT / "runtime" / "bmoe-win" / "bmoe-server.exe",
        ROOT / "runtime" / "llama" / "llama-server.exe",
    ]
    for c in candidates:
        if c and c.is_file():
            return c
    return None

def load_settings():
    cfg = read_json(SETTINGS_FILE)
    out = dict(DEFAULT_SETTINGS)
    if isinstance(cfg, dict):
        for k in out:
            if isinstance(cfg.get(k), bool): out[k]=cfg[k]
    return out
def save_setting(key, value):
    cfg=load_settings(); cfg[key]=bool(value)
    write_atomic(SETTINGS_FILE, json.dumps(cfg, indent=2)+"\n"); return cfg
def physical_ram_gb():
    try:
        import ctypes
        class MS(ctypes.Structure):
            _fields_=[("dwLength",ctypes.c_ulong),("dwMemoryLoad",ctypes.c_ulong),("ullTotalPhys",ctypes.c_ulonglong),("ullAvailPhys",ctypes.c_ulonglong),("ullTotalPageFile",ctypes.c_ulonglong),("ullAvailPageFile",ctypes.c_ulonglong),("ullTotalVirtual",ctypes.c_ulonglong),("ullAvailVirtual",ctypes.c_ulonglong),("ullAvailExtendedVirtual",ctypes.c_ulonglong)]
        m=MS(); m.dwLength=ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullTotalPhys/1024**3, m.ullTotalPageFile/1024**3
    except Exception:
        return None, None
def recommended_pagefile_gb(ram):
    if ram is None: return 32
    if ram<=9: return 32
    if ram<=17: return 32
    return 16
def cache_mb_for_ram(ram):
    if ram is None: return 2000
    if ram<=9: return 2000
    if ram<=17: return 6000
    if ram<=33: return 12000
    return 16000
def pagefile_info():
    ram, commit = physical_ram_gb(); rec=recommended_pagefile_gb(ram)
    return ram, commit, rec
def apply_pagefile():
    cfg=load_settings()
    if not cfg["auto_swap"]:
        print("auto_swap OFF: pagefile not changed"); return 0
    ram,commit,rec=pagefile_info(); mb=int(rec*1024)
    print("RAM %.1f GB, commit limit %.1f GB, recommended pagefile %d GB" % (ram or 0, commit or 0, rec))
    try:
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            print("Not administrator: requesting elevation (UAC prompt)...")
            ps_elev="Start-Process -FilePath '%s' -ArgumentList '-B','%s','--apply-pagefile' -Verb RunAs -Wait" % (sys.executable, str(Path(__file__).resolve()))
            rc_elev=subprocess.call(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-Command",ps_elev])
            print("Elevated pagefile run finished rc=%d. RESTART REQUIRED to take effect." % rc_elev if rc_elev==0 else "Elevation failed/cancelled rc=%d; re-run as Administrator: python firstrun-win.py --apply-pagefile" % rc_elev)
            return rc_elev
    except Exception as e:
        print("Admin check failed:",e); return 2
    ps=(" $cs=Get-CimInstance Win32_ComputerSystem; Set-CimInstance -InputObject $cs -Property @{AutomaticManagedPagefile=$false};"
        " $pf=Get-CimInstance Win32_PageFileSetting -ErrorAction SilentlyContinue | Select-Object -First 1;"
        " if($pf){Set-CimInstance -InputObject $pf -Property @{InitialSize=%d;MaximumSize=%d}}"
        " else{New-CimInstance -ClassName Win32_PageFileSetting -Property @{Name='C:\\pagefile.sys';InitialSize=%d;MaximumSize=%d}}") % (mb,mb,mb,mb)
    rc=subprocess.call(["powershell","-NoProfile","-Command",ps])
    print("Pagefile set to %d GB. RESTART REQUIRED to take effect." % rec if rc==0 else "Pagefile set failed rc=%d" % rc)
    return rc

def stage_exe(exe):
    """Pengwin/WinFsp mount cannot exec .exe; stage exe+dlls to local disk."""
    exe=Path(exe)
    try:
        if str(exe).lower().startswith(str(ROOT).lower()):
            base=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"ai-win-runtime"/exe.parent.name
            base.mkdir(parents=True,exist_ok=True)
            for f in exe.parent.rglob("*"):
                if f.is_file():
                    dst=base/f.relative_to(exe.parent); dst.parent.mkdir(parents=True,exist_ok=True)
                    if not dst.is_file() or dst.stat().st_size!=f.stat().st_size:
                        shutil.copyfile(str(f),str(dst))
            return base/exe.name
    except Exception as e:
        print("stage_exe warn:",e)
    return exe
def check(readonly=True, dry_run=False):
    ok = True
    def rec(name, status, detail=""):
        nonlocal ok
        print("[%s] %s %s" % (status, name, detail))
        if status == "FAIL":
            ok = False
    rec("platform", "OK" if sys.platform.startswith("win") else "WARN",
        "%s %s Python %s" % (platform.system(), platform.release(), platform.python_version()))
    rec("root", "OK" if ROOT.is_dir() else "FAIL", str(ROOT))
    for d in REQUIRED_DIRS:
        rec("dir " + d, "OK" if (ROOT / d).is_dir() else "FAIL")
    rec("host localai", "OK" if storage.writable(create=not readonly and not dry_run) else "FAIL", str(storage.storage_dir()))
    try:
        usage = shutil.disk_usage(str(ROOT))
        rec("storage", "OK", "%.1f GB free / %.1f GB total" % (usage.free/1e9, usage.total/1e9))
    except Exception as e:
        rec("storage", "WARN", str(e))
    rec("password", "WARN" if password_status() == "corrupt" else "OK", password_status())
    if PORTABLE:
        reg = read_json(ROOT / "config/custom-models.json")
        rec("deployed-models", "OK" if isinstance(reg, list) else "FAIL",
            "%d deployed (0 is valid; use menu D to deploy)" % (len(reg) if isinstance(reg, list) else -1))
        for e in (reg if isinstance(reg, list) else []):
            if not isinstance(e, dict):
                continue
            # Multi-file entries: every files[] component must exist with
            # its recorded size, not just the primary path.
            items = [(i.get("path", ""), i.get("size")) for i in e.get("files") or []
                     if isinstance(i, dict)] or [(e.get("path", ""), e.get("size"))]
            missing = []
            for value, size in items:
                p = Path(value)
                if not p.is_absolute():
                    if not (ROOT / p).exists() and p.parts[:1] != ("models",) and e.get("model_dir"):
                        p = Path(e["model_dir"]) / p
                    if not p.is_absolute():
                        p = ROOT / p
                if not p.is_file() or (size is not None and p.stat().st_size != size):
                    missing.append(str(p))
            rec("model " + str(e.get("name", e.get("id", "?"))),
                "OK" if not missing else "WARN",
                "READY" if not missing else "MISSING " + ", ".join(missing))
    else:
        manifest = read_json(MANIFEST_FILE)
        rec("model-manifest", "OK" if isinstance(manifest, list) else "FAIL", str(MANIFEST_FILE))
        for rel, size in TEXT_MODELS + IMAGE_FILES:
            if not admin.required_path(rel):
                continue
            st = file_state(rel, size)
            rec(rel, "OK" if st == "READY" else "WARN", st)
    sd = find_sd_cli()
    rec("sd-cli.exe (Windows)", "OK" if sd else "WARN",
        str(sd) if sd else "MISSING - put sd-cli.exe in runtime/sd-cpp-win/ or set AI_SD_CLI; Linux runtime/sd-cpp/sd-cli cannot run on Windows")
    if sd:
        missing = sd_cli_missing_options(sd)
        rec("sd-cli options", "OK" if not missing else "WARN",
            "all planner options present" if not missing else
            "MISSING " + ",".join(missing) +
            " - stale sd-cli build; planner commands will fail")
    eng = find_text_engine()
    rec("text engine (Windows)", "OK" if eng else "WARN",
        str(eng) if eng else "MISSING - no Windows llama/bmoe server found; set AI_TEXT_ENGINE; Linux bmoe-server cannot run on Windows")
    cfg=load_settings(); ram,commit,rec_pf=pagefile_info()
    rec("win-settings", "OK", "auto_swap=%s mmap=%s (%s)" % (cfg["auto_swap"], cfg["mmap"], SETTINGS_FILE))
    rec("pagefile", "OK" if (commit or 0) >= (ram or 0)+rec_pf*0.8 else "WARN",
        "RAM %.1f GB commit %.1f GB recommended pagefile %d GB; run --apply-pagefile as Admin, restart required" % (ram or 0, commit or 0, rec_pf))
    rec("program folder", "OK" if os.access(str(ROOT), os.W_OK) else "WARN",
        ("portable folder writable" if PORTABLE else "partition writable via Pengwin")
        if os.access(str(ROOT), os.W_OK) else "read-only or not writable")
    if not readonly and not dry_run:
        profile = {"platform": platform.platform(), "python": platform.python_version(),
                   "root": str(ROOT), "sd_cli": str(sd) if sd else None,
                   "text_engine": str(eng) if eng else None}
        write_atomic(PROFILE_FILE, json.dumps(profile, ensure_ascii=False, indent=2) + "\n")
        write_atomic(STATE_FILE, json.dumps({"ok": ok, "profile": str(PROFILE_FILE)}, indent=2) + "\n")
        rec("host-profile-win", "OK", str(PROFILE_FILE))
    elif dry_run:
        print("DRY-RUN: would write %s and %s" % (PROFILE_FILE, STATE_FILE))
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1

LAUNCHER_CMD = r"""@echo off
rem AI Menu launcher (Windows 10/11) - auto-mount AI partition, then open menu.
rem Canonical copy: win11\launch-ai-win.cmd next to the program files
rem AI Menu.exe stages and runs this script from %LOCALAPPDATA%\ai-win-runtime\
rem because the partition script is unreachable before the partition is mounted.
setlocal
title AI Menu
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
if not defined AI_ROOT set "AI_ROOT=C:\mnt\ai"
set "PENGWIN_EXE=%LOCALAPPDATA%\ai-win-runtime\pengwin.exe"
set "PENGWIN_DEV=\\.\Harddisk1Partition1"
if exist "%LOCALAPPDATA%\ai-win-runtime\pengwin-device.txt" set /p PENGWIN_DEV=<"%LOCALAPPDATA%\ai-win-runtime\pengwin-device.txt"

call :find_python
if defined PY goto :mounted_check
echo Python 3 not found. Installing via winget (Python.Python.3.12)...
where winget >nul 2>&1
if errorlevel 1 goto :no_python
winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
call :find_python
if defined PY goto :mounted_check
:no_python
echo.
echo ERROR: Python 3.8+ is required and could not be installed automatically.
echo Install it from https://www.python.org/downloads/ ticking "Add python.exe to PATH",
echo or run: winget install --id Python.Python.3.12 -e
pause
exit /b 1

:mounted_check
call :is_mounted
if not errorlevel 1 goto :menu
echo AI partition not mounted yet. Starting Pengwin mount task...
schtasks /run /tn PengwinAI >nul 2>&1
call :wait_mount 30
call :is_mounted
if not errorlevel 1 goto :menu
echo Scheduled task did not mount it. Trying Pengwin directly, silently (may ask for admin)...
if exist "%PENGWIN_EXE%" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PENGWIN_EXE%' -ArgumentList 'mount','--rw','%PENGWIN_DEV%','%AI_ROOT%' -Verb RunAs -WindowStyle Hidden"
  call :wait_mount 30
)
call :is_mounted
if not errorlevel 1 goto :menu
echo.
echo ERROR: AI partition did not mount at %AI_ROOT%.
echo Check: SSD plugged in, WinFsp installed (winget install --id WinFsp.WinFsp -e),
echo Pengwin staged at %LOCALAPPDATA%\ai-win-runtime\pengwin.exe, device %PENGWIN_DEV% correct.
pause
exit /b 1

:menu
rem ai-win.py shows the firstrun wizard only when this computer has no
rem setup-done marker; otherwise straight to menu.
echo AI partition ready at %AI_ROOT%. Opening menu...
"%PY%" -B "%AI_ROOT%\ai-win.py" %*
set "_rc=%ERRORLEVEL%"
echo.
echo Menu closed. Pengwin runs silently in the background; do not kill pengwin.exe.
pause
exit /b %_rc%

:find_python
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
exit /b 0

:wait_mount
set /a _tries=%~1
:wait_loop
call :is_mounted
if not errorlevel 1 exit /b 0
if %_tries% LEQ 0 exit /b 1
timeout /t 1 /nobreak >nul
set /a _tries-=1
goto :wait_loop

:is_mounted
rem Pengwin/WinFsp quirk: cmd exact-name "if exist" returns false for
rem existing files on the mount; Python lookup works. PY is set before
rem :mounted_check, so use it to test the mount.
"%PY%" -B -c "import os,sys;sys.exit(0 if os.path.isfile(os.path.join(os.environ.get('AI_ROOT',r'C:\mnt\ai'),'ai-win.py')) else 1)" >nul 2>&1
exit /b %ERRORLEVEL%
"""

BOOTSTRAP_CMD = r"""@echo off
rem Fresh Windows 10/11 bootstrap: ensures Python, then runs firstrun-win.py.
rem Copy this file to a local disk (e.g. Desktop) - .cmd files cannot run
rem directly from the Pengwin mount. Prerequisite to read the AI partition:
rem WinFsp + Pengwin mount at %AI_ROOT% (default C:\mnt\ai, override with AI_ROOT).
setlocal
chcp 65001 >nul 2>&1
set PYTHONUTF8=1
if not defined AI_ROOT set "AI_ROOT=C:\mnt\ai"
set "PY="
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :run
echo Python 3 not found. Installing via winget (Python.Python.3.12)...
where winget >nul 2>&1
if errorlevel 1 goto :no_python
winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
for %%P in (python.exe) do if not "%%~$PATH:P"=="" set "PY=%%~$PATH:P"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY goto :run
:no_python
echo ERROR: install Python 3.8+ from https://www.python.org/downloads/
echo ticking "Add python.exe to PATH", then run this file again.
pause
exit /b 1
:run
if exist "%~dp0firstrun-win.py" (
  "%PY%" -B "%~dp0firstrun-win.py" %*
) else if exist "%~dp0..\firstrun-win.py" (
  "%PY%" -B "%~dp0..\firstrun-win.py" %*
) else if exist "%AI_ROOT%\firstrun-win.py" (
  "%PY%" -B "%AI_ROOT%\firstrun-win.py" %*
) else (
  echo ERROR: firstrun-win.py not found next to this file or at %AI_ROOT%.
  echo Mount the AI partition first: install WinFsp, run Pengwin mount --rw.
  pause
  exit /b 1
)
pause
"""


def install_desktop_exe():
    """Deploy the AI Menu exe本体 to the Desktop (no .lnk shortcut).

    "AI Menu.exe" (built from win11/launcher.c, icon embedded) stages the
    canonical launcher cmd under %LOCALAPPDATA%\\ai-win-runtime\\ and runs
    it: auto-mount the AI partition, then open the menu. Any legacy
    "AI Menu.lnk" on the Desktop is removed. Portable installs record
    their root in ai-root.txt so the exe finds the program folder
    regardless of drive letter.
    """
    local_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ai-win-runtime"
    local_dir.mkdir(parents=True, exist_ok=True)
    if not PORTABLE:
        win11 = ROOT / "win11"
        win11.mkdir(parents=True, exist_ok=True)
        data = LAUNCHER_CMD.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
        write_atomic(win11 / "launch-ai-win.cmd", data)
        write_atomic(local_dir / "launch-ai-win.cmd", data)
    else:
        write_atomic(local_dir / "ai-root.txt", str(ROOT) + "\n")
    exe_src = ROOT / "AI Menu (Windows x86-64).exe"
    if not exe_src.exists():
        exe_src = ROOT / "AI Menu.exe"  # legacy name fallback
    if not exe_src.is_file():
        print("desktop exe install FAILED: AI Menu (Windows x86-64).exe not found in", ROOT)
        return 1
    desktop = Path.home() / "Desktop"
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "[Environment]::GetFolderPath('Desktop')"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            desktop = Path(r.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    desktop.mkdir(parents=True, exist_ok=True)
    exe_dst = desktop / "AI Menu (Windows x86-64).exe"
    write_atomic(exe_dst, exe_src.read_bytes())
    for legacy in ("AI Menu.lnk", "AI Bootstrap (Windows).lnk", "AI Menu.exe"):
        try:
            (desktop / legacy).unlink()
            print("removed legacy shortcut:", desktop / legacy)
        except FileNotFoundError:
            pass
    print("desktop exe:", exe_dst)
    print("OK: double-click AI Menu (Windows x86-64).exe to auto-mount C:\\mnt\\ai and open the menu.")
    print("setup-done marker:", mark_setup_done())
    return 0

# Back-compat alias (older docs/flags say shortcut; no .lnk is created).
install_shortcut = install_desktop_exe


def winget_path():
    p=shutil.which("winget")
    if p: return p
    cand=Path(os.environ.get("LOCALAPPDATA",""))/"Microsoft"/"WindowsApps"/"winget.exe"
    return str(cand) if cand.is_file() else None
def winget_install(pkg_id):
    wg=winget_path()
    if not wg:
        print("  winget NOT FOUND: install 'App Installer' from Microsoft Store,")
        print("  or download the package manually (see prompt below).")
        return 1
    print("  installing %s via winget (network/admin/UAC may be needed)..." % pkg_id)
    rc=subprocess.call([wg,"install","--id",pkg_id,"-e","--accept-source-agreements","--accept-package-agreements"])
    print("  winget %s rc=%d" % (pkg_id,rc))
    return rc
def winfsp_installed():
    for base in (os.environ.get("ProgramFiles(x86)",""),os.environ.get("ProgramFiles","")):
        if base and (Path(base)/"WinFsp").is_dir(): return str(Path(base)/"WinFsp")
    return None
def pengwin_candidates():
    return [ROOT/"runtime"/"pengwin-win"/"pengwin.exe",
            Path(os.environ.get("LOCALAPPDATA",""))/"ai-win-runtime"/"pengwin.exe",
            ]
def detect_ai_device():
    """Largest Unknown-type partition = AI ext4 partition (verified layout)."""
    try:
        ps="Get-Partition | Where-Object {$_.Type -eq 'Unknown'} | Sort-Object Size -Descending | Select-Object -First 1 | ForEach-Object {\"$($_.DiskNumber) $($_.PartitionNumber) $($_.Size)\"}"
        r=subprocess.run(["powershell","-NoProfile","-Command",ps],capture_output=True,text=True,timeout=30)
        parts=r.stdout.strip().split()
        if len(parts)>=2:
            return r"\\.\Harddisk%sPartition%s" % (parts[0],parts[1])
    except Exception as e:
        print("  device detect failed:",e)
    return r"\\.\Harddisk1Partition1"
PENGWIN_HIDDEN_PY = 'import os, subprocess, sys\nruntime = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ai-win-runtime")\npengwin = os.path.join(runtime, "pengwin.exe")\ndev = r"\\\\.\\Harddisk1Partition1"\ndevfile = os.path.join(runtime, "pengwin-device.txt")\ntry:\n    with open(devfile, encoding="ascii") as f:\n        v = f.read().strip()\n    if v:\n        dev = v\nexcept OSError:\n    pass\nos.makedirs(runtime, exist_ok=True)\nlog = open(os.path.join(runtime, "pengwin-mount.log"), "ab", buffering=0)\np = subprocess.Popen([pengwin, "mount", "--rw", dev, r"C:\\mnt\\ai"],\n                     stdout=log, stderr=log,\n                     creationflags=subprocess.CREATE_NO_WINDOW)\nsys.exit(p.wait())\n'
def ensure_pengwin():
    src=None
    for c in pengwin_candidates():
        if c.is_file(): src=c; break
    if src is None:
        print("  Pengwin MISSING: no pengwin.exe on partition runtime/pengwin-win/,")
        print("  or local ai-win-runtime. Build/copy pengwin.exe")
        print("  to %LOCALAPPDATA%\\ai-win-runtime\\pengwin.exe manually.")
        return 1
    local_dir=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"ai-win-runtime"
    local_dir.mkdir(parents=True,exist_ok=True)
    dst=local_dir/"pengwin.exe"
    if src.resolve()!=dst.resolve() and (not dst.is_file() or dst.stat().st_size!=src.stat().st_size):
        shutil.copyfile(str(src),str(dst)); print("  Pengwin staged:",dst)
    else:
        print("  Pengwin OK:",dst)
    # pengwin.exe needs winfsp-x64.dll next to it
    dll_dst=local_dir/"winfsp-x64.dll"
    if not dll_dst.is_file():
        for base in (os.environ.get("ProgramFiles(x86)",""),os.environ.get("ProgramFiles","")):
            dll_src=Path(base)/"WinFsp"/"bin"/"winfsp-x64.dll"
            if base and dll_src.is_file():
                shutil.copyfile(str(dll_src),str(dll_dst)); print("  winfsp-x64.dll staged:",dll_dst); break
    dev=detect_ai_device()
    write_atomic(local_dir/"pengwin-device.txt",dev+"\n")
    print("  AI device:",dev)
    # Silent launcher: pythonw + CREATE_NO_WINDOW, no desktop window
    hidden=local_dir/"pengwin-hidden.pyw"
    write_atomic(hidden, PENGWIN_HIDDEN_PY)
    pyw=Path(sys.executable).with_name("pythonw.exe")
    ps=("$a=New-ScheduledTaskAction -Execute '%s' -Argument '%s';"
        "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden;"
        "Register-ScheduledTask -TaskName PengwinAI -Action $a -Settings $s -RunLevel Highest -Force | Out-Null") % (pyw,hidden)
    rc=subprocess.call(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-Command",ps])
    print("  scheduled task PengwinAI (hidden, silent) register rc=%d" % rc)
    if rc!=0:
        print("  MANUAL: create hidden task PengwinAI running:",pyw,hidden)
        return 1
    return 0
def install_font():
    src=ROOT/"NotoSansMonoCJKsc-Regular.otf"
    if not src.is_file():
        print("Font MISSING on partition:",src); return 1
    dst=Path(os.environ.get("LOCALAPPDATA",""))/"Microsoft"/"Windows"/"Fonts"/src.name
    try:
        dst.parent.mkdir(parents=True,exist_ok=True)
        if not dst.is_file() or dst.stat().st_size!=src.stat().st_size:
            shutil.copyfile(str(src),str(dst))
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows NT\CurrentVersion\Fonts",0,winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k,"Noto Sans Mono CJK SC (OpenType)",0,winreg.REG_SZ,str(dst))
        except Exception as e:
            print("Font registry note:",e)
        print("Font installed:",dst); return 0
    except Exception as e:
        print("Font install FAILED:",e); return 1
def enable_utf8():
    os.environ["PYTHONUTF8"]="1"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Environment",0,winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k,"PYTHONUTF8",0,winreg.REG_SZ,"1")
        print("UTF-8 enabled: PYTHONUTF8=1 for current user (new terminals); launcher also sets it per-app.")
        return 0
    except Exception as e:
        print("UTF-8 registry FAILED:",e,"launcher still sets PYTHONUTF8=1 per-app."); return 1
def download_deps():
    fails=[]
    print("Dependency install/check (Windows 10/11):")
    print(" [Python] %s %s" % (sys.version.split()[0],sys.executable))
    if sys.version_info<(3,8):
        print("  Python too old: winget install --id Python.Python.3.12 -e"); fails.append("python")
    wg=winget_path()
    print(" [winget]",wg or "NOT FOUND (install App Installer from Microsoft Store)")
    if not wg: fails.append("winget")
    wf=winfsp_installed()
    if PORTABLE:
        print(" [WinFsp/Pengwin] not needed (portable folder, no ext4 mount)")
    print(" [WinFsp]",wf or "MISSING")
    if not wf and not PORTABLE:
        if winget_install("WinFsp.WinFsp")!=0 or not winfsp_installed():
            print("  MANUAL: install WinFsp from https://winfsp.dev/ (admin required), then re-run.")
            fails.append("winfsp")
        else:
            print("  WinFsp installed:",winfsp_installed())
    tag="cp%d%d"%sys.version_info[:2]
    wheels_dir=ROOT/"runtime"/"python-win-wheels"
    for pkg,pat in [("windows-curses","windows_curses-*-%s-%s-win_amd64.whl"%(tag,tag)),("zstandard","zstandard-*-%s-%s-win_amd64.whl"%(tag,tag))]:
        have=list(wheels_dir.glob(pat)) if wheels_dir.is_dir() else []
        print(" [%s wheel]"%pkg,have[0].name if have else "MISSING")
        if not have:
            wheels_dir.mkdir(parents=True,exist_ok=True)
            rc=subprocess.call([sys.executable,"-m","pip","download",pkg,"--only-binary=:all:","--python-version","%d.%d"%sys.version_info[:2],"--platform","win_amd64","--implementation","cp","--abi",tag,"-d",str(wheels_dir),"--no-deps"])
            if rc!=0 or not list(wheels_dir.glob(pat)):
                print("  MANUAL: py -m pip download %s -d %s"%(pkg,wheels_dir)); fails.append(pkg)
    if PORTABLE:
        print(" [Pengwin] skipped (portable)")
    else:
        print(" [Pengwin]")
        if ensure_pengwin()!=0: fails.append("pengwin")
    ch=shutil.which("chafa")
    print(" [chafa]",ch or "MISSING")
    if not ch:
        winget_install("hpjansson.Chafa")
        ch=shutil.which("chafa")
        if not ch:
            print("  MANUAL: winget install --id hpjansson.Chafa -e  (new terminal may be needed for PATH)")
            fails.append("chafa")
        else:
            print("  chafa installed:",ch)
    for name,path in [("sd-cli",find_sd_cli()),("text engine",find_text_engine())]:
        print(" [%s]"%name,path or "MISSING on partition runtime (rebuild/re-copy; not downloadable here)")
        if not path: fails.append(name)
    # stage bootstrap + launcher locally for fresh-machine recovery
    try:
        local_dir=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"ai-win-runtime"
        local_dir.mkdir(parents=True,exist_ok=True)
        write_atomic(local_dir/"firstrun-win.cmd",BOOTSTRAP_CMD.replace("\r\n","\n").replace("\n","\r\n").encode("utf-8"))
        write_atomic(ROOT/"win11"/"firstrun-win.cmd",BOOTSTRAP_CMD.replace("\r\n","\n").replace("\n","\r\n").encode("utf-8"))
        print(" [bootstrap] staged:",local_dir/"firstrun-win.cmd")
    except Exception as e:
        print(" [bootstrap] FAILED:",e); fails.append("bootstrap")
    ram,commit,rec_pf=pagefile_info()
    print(" [pagefile] RAM %.1f GB commit %.1f GB recommended %d GB; wizard/menu S applies it (admin+restart)." % (ram or 0,commit or 0,rec_pf))
    compiler_local_copy()
    print("Models are not downloaded here; use --check to verify model files.")
    if fails:
        print("DEPS RESULT: INCOMPLETE -",", ".join(fails)); return 1
    print("DEPS RESULT: OK"); return 0
def record_hardware():
    import platform
    out=PROFILE_FILE
    data={"platform":platform.platform(),"machine":platform.machine(),"processor":platform.processor(),"ram_gb":physical_ram_gb()}
    write_atomic(out,json.dumps(data,indent=2))
    print("hardware recorded:",out,data); return 0
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--storage-parent")
    ap.add_argument("--storage-dir")
    ap.add_argument("--show-storage", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--menu-check", action="store_true")
    ap.add_argument("--password-gate", action="store_true")
    ap.add_argument("--password-set", action="store_true")
    ap.add_argument("--password-status", action="store_true")
    ap.add_argument("--first", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--no-shortcut-prompt", action="store_true")
    ap.add_argument("--apply-pagefile", action="store_true")
    ap.add_argument("--pagefile-status", action="store_true")
    ap.add_argument("--set-auto-swap", choices=["on","off"])
    ap.add_argument("--set-mmap", choices=["on","off"])
    ap.add_argument("--settings", action="store_true")
    ap.add_argument("--download-deps", action="store_true", help="install/check runtime dependencies")
    ap.add_argument("--record-hardware", action="store_true")
    ap.add_argument("--install-font", action="store_true")
    ap.add_argument("--enable-utf8", action="store_true")
    ap.add_argument("--install-shortcut", action="store_true", help="deploy AI Menu (Windows x86-64).exe to the Desktop (no shortcut); auto-mounts the AI partition and opens the menu")
    args = ap.parse_args()
    if args.show_storage:
        print(storage.storage_dir()); return 0
    if args.storage_parent or args.storage_dir:
        print("Host storage:", storage.configure(args.storage_parent, args.storage_dir))
        if not args.full: return 0
    if args.download_deps:
        return download_deps()
    if args.record_hardware:
        return record_hardware()
    if args.install_font:
        return install_font()
    if args.enable_utf8:
        return enable_utf8()
    if args.install_shortcut:
        return install_shortcut()
    if args.set_auto_swap:
        print(save_setting("auto_swap", args.set_auto_swap=="on")); return 0
    if args.set_mmap:
        print(save_setting("mmap", args.set_mmap=="on")); return 0
    if args.settings:
        print(json.dumps(load_settings())); return 0
    if args.pagefile_status:
        ram,commit,rec_pf=pagefile_info(); print("RAM %.1f GB commit %.1f GB recommended pagefile %d GB settings %s" % (ram or 0,commit or 0,rec_pf,load_settings())); return 0
    if args.apply_pagefile:
        return apply_pagefile()
    if args.password_gate:
        return password_gate()
    if args.password_set:
        return set_password_interactive(first=args.first)
    if args.password_status:
        print(password_status()); return 0
    if args.check or args.menu_check:
        return check(readonly=True)
    if args.dry_run:
        return check(readonly=True, dry_run=True)
    if not args.full and sys.stdin.isatty():
        return subprocess.call([sys.executable, "-B", str(ROOT/"ai-win.py"), "--wizard"])
    # Full Windows firstrun: check + write Windows-only profile/state.
    if sys.stdin.isatty() and not (args.storage_parent or args.storage_dir):
        answer = storage.prompt_existing_default()
        if answer == "new":
            storage.choose_new_storage()
        if answer:
            refresh_storage_paths()
    rc = check(readonly=False)
    if sys.stdin.isatty() and not args.no_shortcut_prompt:
        try:
            ans = input("Put AI Menu (Windows x86-64).exe on the Desktop (auto-mount AI partition + open menu)? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans in ("y", "yes"):
            install_shortcut()
    if password_status() == "unconfigured" and sys.stdin.isatty():
        set_password_interactive(first=True)
    if rc == 0:
        mark_setup_done()
    return rc

if __name__ == "__main__":
    sys.exit(main())

#----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
