"""Small platform boundary for the original full-screen AI dialogs.

Models and runtime live on AI_ROOT; persistent user data lives on the host.  Windows native
binaries (including the curses extension) are staged off the WinFsp mount.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import zipfile
import local_storage as storage

ROOT = Path(os.environ.get("AI_ROOT") or Path(__file__).resolve().parent).resolve()
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"


def settings():
    result = {"mmap": True, "auto_swap": True}
    for path in (storage.path("config/win-settings.json"), storage.path("config/memory-settings.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for key in result:
                if isinstance(data.get(key), bool):
                    result[key] = data[key]
        except (OSError, ValueError, AttributeError):
            pass
    return result


def atomic_text(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + os.urandom(8).hex())
    try:
        with tmp.open("xb") as stream:
            stream.write(value.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink()


def save_setting(key, value):
    path = storage.path("config/memory-settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[key] = bool(value)
    atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def custom_model(ident, kind=None):
    try:
        data = json.loads((ROOT / "config/custom-models.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return next((e for e in data if e.get("id") == ident and (kind is None or e.get("type") == kind)), None)


def custom_models(kind):
    try:
        data = json.loads((ROOT / "config/custom-models.json").read_text(encoding="utf-8"))
        return [e for e in data if e.get("type") == kind and e.get("add_to_menu", True)]
    except (OSError, ValueError):
        return []


def _local_runtime():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ai-win-runtime"


def stage_exe(path):
    path = Path(path)
    if not WINDOWS:
        return path
    try:
        path.relative_to(ROOT)
    except ValueError:
        return path
    dst_dir = _local_runtime() / path.parent.name
    dst_dir.mkdir(parents=True, exist_ok=True)
    for src in path.parent.rglob("*"):
        if src.is_file():
            dst = dst_dir / src.relative_to(path.parent)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
                shutil.copyfile(str(src), str(dst))
    return dst_dir / path.name


def ensure_curses():
    if not WINDOWS:
        return
    tag = "cp%d%d" % sys.version_info[:2]
    target = _local_runtime() / ("python-" + tag)
    target.mkdir(parents=True, exist_ok=True)
    for pattern, marker in (("windows_curses-*-%s-%s-win_amd64.whl", "_curses*.pyd"),
                            ("zstandard-*-%s-%s-win_amd64.whl", "zstandard")):
        if any(target.glob(marker)):
            continue
        wheels = list((ROOT / "runtime/python-win-wheels").glob(pattern % (tag, tag)))
        if not wheels:
            if "curses" in pattern:
                raise RuntimeError("Windows curses wheel missing for Python %s; run firstrun-win.py --download-deps" % tag)
            continue
        with zipfile.ZipFile(str(wheels[0])) as wheel:
            wheel.extractall(str(target))
    sys.path.insert(0, str(target))


def _find_binary(env, paths):
    if os.environ.get(env):
        return Path(os.environ[env]).expanduser()
    return next((p for p in paths if p.is_file()), paths[0])


def text_binary(dry_run=False):
    if WINDOWS:
        p = _find_binary("AI_TEXT_ENGINE", [ROOT / "runtime/llama-win/llama-server.exe"])
    elif MAC:
        p = _find_binary("AI_TEXT_ENGINE", [Path.home() / "Documents/llama-cpp-mac/build/bin/llama-server", ROOT / "runtime/llama-mac/llama-server"])
    else:
        p = ROOT / "runtime/bmoe-cli-v0.56.0-linux-x86_64/bmoe-server"
    return p if dry_run else stage_exe(p)


def translate_binary(dry_run=False):
    if WINDOWS:
        p = _find_binary("AI_LLAMA_CLI", [ROOT / "runtime/llama-win/llama-cli.exe"])
    elif MAC:
        p = _find_binary("AI_LLAMA_CLI", [Path.home() / "Documents/llama-cpp-mac/build/bin/llama-cli", ROOT / "runtime/llama-mac/llama-cli"])
    else:
        p = ROOT / "runtime/llama/llama-cli"
    return p if dry_run else stage_exe(p)


def llama_server_binary(dry_run=False):
    """llama-server for the resident instruction compiler (mmap, no mlock)."""
    if WINDOWS:
        p = _find_binary("AI_LLAMA_SERVER", [ROOT / "runtime/llama-win/llama-server.exe"])
    elif MAC:
        p = _find_binary("AI_LLAMA_SERVER", [Path.home() / "Documents/llama-cpp-mac/build/bin/llama-server", ROOT / "runtime/llama-mac/llama-server"])
    else:
        p = _find_binary("AI_LLAMA_SERVER", [ROOT / "runtime/llama/llama-server"])
    return p if dry_run else stage_exe(p)


def sd_binary(dry_run=False):
    if WINDOWS:
        p = _find_binary("AI_SD_CLI", [ROOT / "runtime/sd-cpp-win/sd-cli.exe"])
    elif MAC:
        p = _find_binary("AI_SD_CLI", [Path.home() / "Documents/sd-cpp-mac/build/bin/sd-cli", ROOT / "runtime/sd-cpp-mac/sd-cli"])
    else:
        p = ROOT / "runtime/sd-cpp/sd-cli"
    return p if dry_run else stage_exe(p)


def sd_server_binary(dry_run=False):
    """Resident sd-server beside sd-cli (same runtime dir/DLLs)."""
    if WINDOWS:
        p = _find_binary("AI_SD_SERVER",
                         [ROOT / "runtime/sd-cpp-win/sd-server.exe"])
    elif MAC:
        p = _find_binary("AI_SD_SERVER",
                         [Path.home() / "Documents/sd-cpp-mac/build/bin/sd-server",
                          ROOT / "runtime/sd-cpp-mac/sd-server"])
    else:
        p = ROOT / "runtime/sd-cpp/sd-server"
    return p if dry_run else stage_exe(p)


TEXT_FILES = {
    "fast": "qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf",
    "balanced": "qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf",
    "max": "qwen35-397b/Qwen3.5-397B-A17B-Opus-4.6-Reasoning-Uncensored-Q3_K_M.gguf",
}


def text_model_path(key):
    """Absolute path of the GGUF a text key must load (identity anchor)."""
    if key.startswith("custom:"):
        entry = custom_model(key[7:], "text")
        if entry is None:
            raise ValueError("Custom text model not found: " + key)
        model = Path(entry["path"])
        return model if model.is_absolute() else ROOT / model
    return ROOT / "models" / TEXT_FILES[key]


def _identity_parts(value):
    """(normalized text, dir parts, stem, shard total or None)."""
    import re
    text = str(value or "").strip().strip('"').replace("\\", "/").rstrip("/")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    name = parts[-1] if parts else ""
    stem = name[:-5] if name.lower().endswith(".gguf") else name
    m = re.match(r"^(.+)-\d{5}-of-(\d{5})$", stem)
    if m:
        return text, parts[:-1], m.group(1), int(m.group(2))
    return text, parts[:-1], stem, None


def _strong_path_verdict(expected_path, candidate):
    """True/False for path evidence, None if candidate is not a path.

    A candidate naming a file in a directory is strong evidence: it
    must agree with the expected file's directory (at least the parent
    directory), base name, and shard total. Same basename in another
    directory, or a shard set with a different total, conflicts.
    """
    text, dirs, stem, total = _identity_parts(candidate)
    if not dirs or not stem:
        return None
    _, exp_dirs, exp_stem, exp_total = _identity_parts(expected_path)
    if stem != exp_stem or total != exp_total:
        return False
    # Directory agreement: parent and grandparent (when reported)
    # must match; the mount root above them may differ. Same parent
    # name under a different grandparent is a different directory.
    if not exp_dirs:
        return False
    n = min(2, len(dirs), len(exp_dirs))
    return dirs[-n:] == exp_dirs[-n:]


def model_identity_matches(expected_path, key, candidates):
    """True only if a serving engine identifies as the expected model.

    candidates: ids/paths reported by the engine (/v1/models id,
    /props model_path/alias). Strong evidence (a reported file path)
    decides alone: any conflicting path rejects, however many weak
    ids agree, and a matching path accepts. Weak evidence (exact key
    alias, exact file stem / unsharded set name) only counts when no
    path is reported; substring/display-name resemblance never does.
    """
    _, _, exp_stem, _ = _identity_parts(expected_path)
    aliases = {key, key[7:] if key.startswith("custom:") else key}
    weak_ok = strong_ok = False
    for cand in candidates or []:
        verdict = _strong_path_verdict(expected_path, cand)
        if verdict is False:
            return False
        if verdict is True:
            strong_ok = True
            continue
        text, _, stem, total = _identity_parts(cand)
        if text in aliases:
            weak_ok = True
        elif stem and stem == exp_stem and total is None:
            # Exact stem / unsharded set name. A bare shard filename
            # without directory cannot prove which set it belongs to.
            weak_ok = True
    return strong_ok or weak_ok


def text_command(key, context=16384, dry_run=False):
    model = text_model_path(key)
    if sys.platform == "linux":
        return [str(ROOT / "run-model.sh"), key, "--ctx-size", str(context)]
    cmd = [str(text_binary(dry_run)), "-m", str(model), "--ctx-size", str(context),
           "--host", "127.0.0.1", "--port", "8765"]
    # --no-repack: weight repacking allocates a second full-size CPU buffer
    # (14.4GB for a 32B Q4), defeating mmap streaming on 8/16GB machines.
    cmd += ["--load-mode", "mmap" if settings()["mmap"] else "none", "--no-repack"]
    return cmd


def image_command(tier, prompt, w, h, steps):
    if tier.startswith("custom:"):
        return [sys.executable, "-u", str(ROOT / "deploy-model.py"), "--launch", tier[7:], "--prompt", prompt]
    if WINDOWS or MAC:
        return [sys.executable, "-u", str(ROOT / "portable_image_runner.py"), tier, prompt, str(w), str(h), str(steps)]
    return ["bash", str(ROOT / "run-image.sh"), tier, prompt, str(w), str(h), str(steps)]


def upscale_command(src, out, factor):
    if WINDOWS or MAC:
        return [sys.executable, "-u", str(ROOT / "portable_image_runner.py"), "upscale", str(src), str(out), str(factor)]
    return ["bash", str(ROOT / "run-image.sh"), "upscale", str(src), str(out), str(factor)]


def popen_session_kwargs():
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}


def terminate_group(proc):
    if proc.poll() is not None:
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def chafa_binary():
    if os.environ.get("AI_CHAFA"):
        return Path(os.environ["AI_CHAFA"])
    if WINDOWS:
        return stage_exe(Path(shutil.which("chafa.exe") or ROOT / "runtime/chafa-win/chafa.exe"))
    if MAC:
        return Path(shutil.which("chafa") or ROOT / "runtime/chafa-mac/chafa")
    return ROOT / "runtime/chafa/chafa"


def wait_key():
    if WINDOWS:
        import msvcrt
        msvcrt.getwch()
    else:
        import termios, tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


RENDER_ONLY = False


class PreviewScreen:
    """A small curses window substitute used only to capture a real render()."""
    def __init__(self, rows=30, cols=112):
        self.rows, self.cols = rows, cols
        self.erase()

    def getmaxyx(self):
        return self.rows, self.cols

    def erase(self):
        self.cells = [[" "] * self.cols for _ in range(self.rows)]

    clear = erase

    def addstr(self, y, x, value, attr=0):
        for ch in str(value):
            if 0 <= y < self.rows and 0 <= x < self.cols:
                self.cells[y][x] = ch
                if __import__("unicodedata").east_asian_width(ch) in ("W", "F") and x + 1 < self.cols:
                    self.cells[y][x + 1] = None
            x += 2 if __import__("unicodedata").east_asian_width(ch) in ("W", "F") else 1

    def keypad(self, value):
        pass

    def timeout(self, value):
        pass

    def move(self, y, x):
        pass

    def refresh(self):
        pass

    def frame(self):
        return "\n".join("".join(ch or "" for ch in row).rstrip() for row in self.cells)


def render_preview(factory):
    import curses
    global RENDER_ONLY
    old_color, old_cursor = curses.has_colors, curses.curs_set
    curses.has_colors = lambda: False
    curses.curs_set = lambda _n: None
    RENDER_ONLY = True
    try:
        screen = PreviewScreen()
        app = factory(screen)
        app.render()
        print(screen.frame())
        return 0
    finally:
        RENDER_ONLY = False
        curses.has_colors, curses.curs_set = old_color, old_cursor
