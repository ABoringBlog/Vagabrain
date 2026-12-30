#!/usr/bin/env python3
"""macOS 12.7 first-run checks and shared AI-volume settings."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(os.environ.get("AI_ROOT") or Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
import portable_runtime as port
import local_storage as storage
PORTABLE = (ROOT / "config/portable.json").is_file()


def passwords():
    spec = importlib.util.spec_from_file_location("frw", str(ROOT / "firstrun-win.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def swap_status():
    def sysctl(name):
        try:
            return subprocess.check_output(["sysctl", "-n", name], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            return "unknown"
    try:
        free = shutil.disk_usage(Path.home()).free / 1024**3
    except OSError:
        free = 0
    print("RAM bytes: %s | swap: %s | home free: %.1f GiB" %
          (sysctl("hw.memsize"), sysctl("vm.swapusage"), free))
    print("macOS manages swap dynamically. Keep sufficient free space on the Mac system volume.")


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


def check():
    ok = True
    def row(name, good, detail=""):
        nonlocal ok
        print("[%s] %s %s" % ("OK" if good else "FAIL", name, detail))
        ok &= good
    row("macOS", sys.platform == "darwin", platform.platform())
    row("Python 3.9+", sys.version_info >= (3, 9), sys.version.split()[0])
    row("AI_ROOT", (ROOT / "chat.py").is_file() and (ROOT / "config").is_dir(), str(ROOT))
    for name in ("models", "runtime"):
        row(name, (ROOT / name).is_dir())
    row("host localai", storage.writable(), str(storage.storage_dir()))
    row("sd-cli", port.sd_binary(True).is_file(), str(port.sd_binary(True)))
    if port.sd_binary(True).is_file():
        missing = sd_cli_missing_options(port.sd_binary(True))
        row("sd-cli options", not missing,
            "all planner options present" if not missing else
            "MISSING " + ",".join(missing) +
            " - stale sd-cli build; planner commands will fail")
    row("llama-server", port.text_binary(True).is_file(), str(port.text_binary(True)))
    row("llama-cli", port.translate_binary(True).is_file(), str(port.translate_binary(True)))
    row("chafa", port.chafa_binary().is_file(), str(port.chafa_binary()))
    if PORTABLE:
        try:
            reg = json.loads((ROOT / "config/custom-models.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            reg = None
        row("deployed-models", isinstance(reg, list),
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
            row("model " + str(e.get("name", e.get("id", "?"))), not missing,
                "READY" if not missing else "MISSING " + ", ".join(missing))
    else:
        for rel in port.TEXT_FILES.values():
            row("model " + Path(rel).name, (ROOT / "models" / rel).is_file())
        row("upscaler", (ROOT / "models/upscaler/4x-UltraSharp.pth").is_file())
        row("translator", (ROOT / "models/translate/qwen2.5-0.5b-instruct-q5_k_m.gguf").is_file())
    print("Shared settings:", port.settings())
    swap_status()
    print("RESULT:", "PASS" if ok else "INCOMPLETE")
    return 0 if ok else 1


def mark_done():
    path = storage.path("config/mac-setup.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    hosts = data.get("hosts", [])
    if platform.node() not in hosts:
        hosts.append(platform.node())
    data["hosts"] = hosts
    port.atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def save_lang(lang):
    path = storage.path("memory/settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data["ui"] = lang
    port.atomic_text(path, json.dumps(data, ensure_ascii=False) + "\n")


def download_deps():
    fails = []
    print("Dependency install/check (macOS 12.7+):")
    print(" [Python]", sys.version.split()[0], sys.executable)
    for name, path in (("sd-cli", port.sd_binary(True)),
                       ("llama-server", port.text_binary(True)),
                       ("llama-cli", port.translate_binary(True))):
        print(" [%s]" % name, path if path.is_file() else "MISSING (build in ~/Documents or copy to partition runtime)")
        if not path.is_file():
            fails.append(name)
    ch = shutil.which("chafa")
    print(" [chafa]", ch or "MISSING")
    if not ch:
        brew = shutil.which("brew")
        if brew:
            subprocess.call([brew, "install", "chafa"])
            ch = shutil.which("chafa")
        if not ch:
            print("  MANUAL: brew install chafa  (thumbnail preview only; dialogs still work)")
            fails.append("chafa")
    try:
        import ctypes
        from ctypes.util import find_library
        lib = find_library("zstd")
        if lib:
            ctypes.CDLL(lib)
        print(" [zstd]", lib or "system default")
    except Exception as exc:
        print(" [zstd] FAIL", exc)
        fails.append("zstd")
    print("DEPS RESULT:", "OK" if not fails else "INCOMPLETE - " + ", ".join(fails))
    return 0 if not fails else 1


def install_app_bundle(desktop, command_path):
    """Create 'AI Menu (macOS Intel x86-64).app' on Desktop with Vagabrain icon.icns.

    The .command shortcut stays; the .app is the icon-bearing entry.
    """
    import shutil as _sh
    app = desktop / "AI Menu (macOS Intel x86-64).app"
    macos = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    icns = ROOT / "icon.icns"
    if icns.is_file():
        _sh.copyfile(icns, resources / "icon.icns")
    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<plist version="1.0"><dict>'
        '<key>CFBundleName</key><string>AI Menu (macOS Intel x86-64)</string>'
        '<key>CFBundleExecutable</key><string>AI Menu</string>'
        '<key>CFBundleIconFile</key><string>icon</string>'
        '<key>CFBundlePackageType</key><string>APPL</string>'
        '</dict></plist>\n')
    (app / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")
    exe = macos / "AI Menu"
    exe.write_text('#!/bin/sh\nexec /bin/sh "%s"\n' % command_path, encoding="utf-8")
    exe.chmod(0o755)
    print("app bundle installed:", app)
    return app


def install_shortcut():
    desktop = Path.home() / "Desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    target = desktop / "AI Menu.command"
    if PORTABLE:
        target.write_text("#!/bin/sh\nexport AI_ROOT=\"%s\"\nexec python3 \"%s/mac/ai-mac.py\"\n" % (ROOT, ROOT), encoding="utf-8")
        target.chmod(0o755)
        install_app_bundle(desktop, target)
        print("shortcut installed:", target, "-> portable menu in", ROOT)
        print("NOTE: if the USB path changes, re-run firstrun or open mac/ai-mac.py in the program folder.")
        return 0
    local_boot = Path.home() / "Documents/ai-mac/bootstrap-ai-mac.command"
    boot = local_boot if local_boot.is_file() else ROOT / "mac/bootstrap-ai-mac.command"
    target.write_text("#!/bin/sh\nexec /bin/sh \"%s\" --no-firstrun\n" % boot, encoding="utf-8")
    target.chmod(0o755)
    install_app_bundle(desktop, target)
    print("shortcut installed:", target, "->", boot)
    return 0


def wizard():
    # Existing default localai first: wait for y/n before the install UI.
    answer = storage.prompt_existing_default()
    print("FIRST-RUN SETUP / \u9996\u6b21\u90e8\u7f72 (macOS)")
    print("This will: choose language, install/check dependencies,")
    print("install a desktop shortcut, set an optional launch password,")
    print("then verify models and shared settings on the AI volume.")
    print("Default storage:", storage.resolve_storage())
    print("Current storage:", storage.storage_dir())
    if answer == "use":
        print("Resolved storage:", storage.storage_dir())
    elif answer == "new":
        storage.choose_new_storage()
    elif input("Change storage location? [y/N] ").strip().lower() in ("y", "yes"):
        entered = input("Parent folder (localai will be created): ").strip()
        print("Resolved storage:", storage.configure(parent=entered) if entered else storage.configure())
    else:
        print("Resolved storage:", storage.configure(storage_dir_arg=str(storage.storage_dir())))
    ans = input("Interface language [1=Chinese(default) 2=English]: ").strip()
    save_lang("en" if ans == "2" else "zh")
    steps = [("dependencies", download_deps()), ("shortcut", install_shortcut())]
    if not (storage.path("config/password.json")).exists():
        steps.append(("password", passwords().set_password_interactive(True)))
    rc = check()
    steps.append(("full-check", rc))
    bad = [n for n, r in steps if r != 0]
    print("SETUP RESULT:", "OK" if not bad else "INCOMPLETE: " + ", ".join(bad))
    if rc == 0:
        mark_done()
    return 0 if not bad else 1


def compiler_local_copy():
    """Resident compiler: copy small model to host localai (SHA-verified)."""
    try:
        import instruction_compiler as compiler
        if compiler.model_available():
            path = compiler.effective_model_path()
            print(" [compiler] local copy:", path)
    except Exception as e:
        print(" [compiler] local copy skipped:", e)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--storage-parent")
    parser.add_argument("--storage-dir")
    parser.add_argument("--show-storage", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--swap-status", action="store_true")
    parser.add_argument("--password-gate", action="store_true")
    parser.add_argument("--password-set", action="store_true")
    parser.add_argument("--first", action="store_true")
    parser.add_argument("--set-mmap", choices=("on", "off"))
    parser.add_argument("--set-auto-swap", choices=("on", "off"))
    parser.add_argument("--wizard", action="store_true")
    parser.add_argument("--download-deps", action="store_true")
    parser.add_argument("--install-shortcut", action="store_true")
    parser.add_argument("--settings", action="store_true")
    args = parser.parse_args()
    if args.show_storage:
        print(storage.storage_dir()); return 0
    if args.storage_parent or args.storage_dir:
        print("Host storage:", storage.configure(args.storage_parent, args.storage_dir))
        if not args.full: return 0
    if args.password_gate:
        return passwords().password_gate()
    if args.password_set:
        return passwords().set_password_interactive(args.first)
    if args.set_mmap:
        port.save_setting("mmap", args.set_mmap == "on")
        return 0
    if args.set_auto_swap:
        port.save_setting("auto_swap", args.set_auto_swap == "on")
        swap_status()
        return 0
    if args.swap_status:
        swap_status()
        return 0
    if args.download_deps:
        return download_deps()
    if args.install_shortcut:
        return install_shortcut()
    if args.settings:
        print(json.dumps(port.settings()))
        return 0
    if args.wizard or (not args.check and not args.full and sys.stdin.isatty()):
        return wizard()
    if args.full:
        storage.ensure()
        compiler_local_copy()
    rc = check()
    if args.full and rc == 0:
        mark_done()
    return rc


if __name__ == "__main__":
    sys.exit(main())
