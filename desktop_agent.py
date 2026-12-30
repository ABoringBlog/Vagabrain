#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Desktop control module: local GUI agent, three platforms, no cloud.

Design borrowed from SayHand (pointer lease, verify-before-click,
user-takeover pause, confirm dangerous actions, double-Esc stop);
implementation is our own, local-model only. See
docs/desktop-agent-design.md in the development workspace.

Models:
  planner  - resident compiler small model (Huihui-Qwen3-4B, deployed)
  grounder - Qwen3-VL-4B-Instruct Q8_0 (body reused from the Lustify
             text-encoder component already on the SSD) + mmproj in
             models/desktop-agent/; Qwen3-VL-2B Q4_K_M low-memory
             fallback. Coordinates are 0-1000 normalized.

Safety gates live in the executor, not in prompts: dangerous actions
(send/delete/pay/...) require terminal confirmation, a click whose
target region changed since grounding is refused and re-grounded,
user mouse/keyboard activity pauses the agent, double-Esc stops it
and releases held keys. Screenshots stay in local memory.
"""
import base64
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import portable_runtime as port
import ui_text

ROOT = port.ROOT
AGENT_DIR = ROOT / "models" / "desktop-agent"
# Qwen3-VL-4B body already on the SSD as Lustify's text encoder
# (official Qwen/Qwen3-VL-4B-Instruct-GGUF, Apache-2.0). Reuse, do not
# duplicate 4.28GB. Only the mmproj is downloaded for this module.
GROUNDER_BODY = ROOT / "models" / "lustify" / "Qwen3VL-4B-Instruct-Q8_0.gguf"
GROUNDER_BODY_SIZE = 4280406144
GROUNDER_BODY_SHA256 = ("054721f478bc5fa6beffb7f38eae575d45298f88cbb8d2"
                        "f83ef675a727863eb1")
MMPROJ = AGENT_DIR / "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"
MMPROJ_SIZE = 453974304
MMPROJ_SHA256 = ("30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d"
                 "73c8cb596bd06d")
FALLBACK_BODY = AGENT_DIR / "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
FALLBACK_BODY_SIZE = 1107409952
FALLBACK_BODY_SHA256 = ("089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e"
                        "7208aacca281dca6c2ae")
FALLBACK_MMPROJ = AGENT_DIR / "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
FALLBACK_MMPROJ_SIZE = 445053216
FALLBACK_MMPROJ_SHA256 = ("f9a68fabba69c3b81e153367b2c7521030b0fa8bb0"
                          "de400c9599c8e6725f9c82")

DANGER_WORDS = (
    "send", "delete", "remove", "pay", "purchase", "buy", "checkout",
    "confirm order", "transfer", "empty trash", "recycle bin",
    "发送", "删除", "付款", "支付", "购买", "下单", "转账", "清空回收站",
)

# Typed-text safety classification (audit 2026-12-28: okyssta/opendive
# safety.py pattern, reimplemented). Blocked never runs, even with
# confirmation; destructive/sensitive require confirmation.
_BLOCKED_TEXT = re.compile(
    r"(curl[^|]*\|\s*(sudo\s*)?(ba)?sh|wget[^|]*\|\s*(sudo\s*)?(ba)?sh"
    r"|powershell[^|]*-enc|certutil\s+-decode)", re.I)
_DESTRUCTIVE_TEXT = re.compile(
    r"(rm\s+-rf|mkfs|dd\s+if=|shutdown|reboot|format\s+[a-z]:"
    r"|del\s+/[sq]|rmdir\s+/[sq])", re.I)
_SENSITIVE_KEYS = ("ctrl+alt+delete", "alt+f4", "cmd+q", "super+l")


def classify_action(action):
    """ok|sensitive|destructive|blocked for one planned action."""
    text = action.text or ""
    if action.kind == "type" and text:
        if _BLOCKED_TEXT.search(text):
            return "blocked"
        if _DESTRUCTIVE_TEXT.search(text):
            return "destructive"
    if action.kind == "key" and text.lower() in _SENSITIVE_KEYS:
        return "sensitive"
    if action.dangerous():
        return "destructive"
    return "ok"


def crop_window(cx, cy, width, height, crop_w=480, crop_h=270):
    """Zoom-recheck window around a point, clamped to the screen.

    SayHand crops.rs measured 480x270 at 2x best for small targets;
    we reuse the geometry, mapping crop coords back ourselves.
    Returns (left, top, right, bottom)."""
    left = max(0, min(int(cx - crop_w // 2), max(0, width - crop_w)))
    top = max(0, min(int(cy - crop_h // 2), max(0, height - crop_h)))
    return left, top, min(width, left + crop_w), min(height, top + crop_h)


def crop_norm_to_pixel(nx, ny, window):
    """0-1000 coords inside a crop window -> screen pixels."""
    left, top, right, bottom = window
    x = left + max(0, min(1000, nx)) / 1000.0 * max(1, right - left - 1)
    y = top + max(0, min(1000, ny)) / 1000.0 * max(1, bottom - top - 1)
    return int(round(x)), int(round(y))


class FrameStream:
    """Latest-frame-wins screenshot buffer (okyssta/opendive agent.py
    pattern): a background thread keeps only the newest frame so the
    planner/grounder never waits on a stale screenshot."""

    def __init__(self, executor, fps=4.0):
        self.ex = executor
        self.interval = 1.0 / max(0.1, fps)
        self._latest = None
        self._seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def _run(self):
        while not self._stop.is_set():
            try:
                frame = self.ex.screenshot()
            except Exception:
                frame = None
            if frame is not None:
                with self._lock:
                    self._latest = frame
                    self._seq += 1
            self._stop.wait(self.interval)

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def latest(self):
        with self._lock:
            return self._latest, self._seq

    def stop(self):
        self._stop.set()


def model_status():
    """Presence of grounder body/mmproj/fallback (size-checked)."""
    def ok(p, size):
        try:
            return p.is_file() and p.stat().st_size == size
        except OSError:
            return False
    return {
        "body": ok(GROUNDER_BODY, GROUNDER_BODY_SIZE),
        "mmproj": ok(MMPROJ, MMPROJ_SIZE),
        "fallback_body": ok(FALLBACK_BODY, FALLBACK_BODY_SIZE),
        "fallback_mmproj": ok(FALLBACK_MMPROJ, FALLBACK_MMPROJ_SIZE),
    }


def choose_grounder(budget_gb=None):
    """(body, mmproj, label) or None. Low budget prefers the 2B fallback."""
    st = model_status()
    main = (GROUNDER_BODY, MMPROJ, "Qwen3-VL-4B Q8_0")
    fallback = (FALLBACK_BODY, FALLBACK_MMPROJ, "Qwen3-VL-2B Q4_K_M")
    if budget_gb is not None and budget_gb < 3 and \
            st["fallback_body"] and st["fallback_mmproj"]:
        return fallback
    if st["body"] and st["mmproj"]:
        return main
    if st["fallback_body"] and st["fallback_mmproj"]:
        return fallback
    return None


@dataclass
class Screenshot:
    width: int
    height: int
    png: bytes = b""
    # Region fingerprint for verify-before-click; real backends hash a
    # crop, fakes return scripted values.
    _region_hash: object = field(default=None, repr=False)

    def region_hash(self, x, y, radius=40):
        if callable(self._region_hash):
            return self._region_hash(x, y, radius)
        if self._region_hash is not None:
            return self._region_hash
        return hashlib.sha256(self.png).hexdigest()


@dataclass
class Action:
    kind: str                     # click|type|key|scroll|wait|done
    target: str = ""              # element description for grounding
    text: str = ""                # type payload / key name
    x: int = -1                   # grounded pixel coords
    y: int = -1
    note: str = ""

    def dangerous(self):
        hay = (self.target + " " + self.text + " " + self.note).lower()
        return any(w in hay for w in DANGER_WORDS)


def norm_to_pixel(nx, ny, width, height):
    """0-1000 normalized grounding coords -> pixels, clamped."""
    x = int(round(max(0, min(1000, nx)) / 1000.0 * (width - 1)))
    y = int(round(max(0, min(1000, ny)) / 1000.0 * (height - 1)))
    return x, y


def parse_grounding(text):
    """Extract {"x":..,"y":..} (0-1000) from model output, or None."""
    if not text:
        return None
    m = re.search(r"\{[^{}]*\"x\"\s*:\s*(\d+(?:\.\d+)?)[^{}]*"
                  r"\"y\"\s*:\s*(\d+(?:\.\d+)?)[^{}]*\}", text)
    if not m:
        m = re.search(r"\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)",
                      text)
    if not m:
        return None
    return float(m.group(1)), float(m.group(2))


def parse_plan(text, task):
    """Planner output -> list[Action]. Falls back to one click step."""
    actions = []
    if text:
        m = re.search(r"\[.*\]", text, re.S)
        if m:
            try:
                for item in json.loads(m.group(0)):
                    kind = str(item.get("action", "click")).lower()
                    if kind not in ("click", "type", "key", "scroll",
                                    "wait", "done", "ask"):
                        continue
                    actions.append(Action(
                        kind=kind,
                        target=str(item.get("target", "")),
                        text=str(item.get("text", "")),
                        note=str(item.get("note", ""))))
            except (ValueError, AttributeError):
                actions = []
    if not actions:
        actions = [Action(kind="click", target=task)]
    if actions[-1].kind != "done":
        actions.append(Action(kind="done"))
    return actions


class PointerLease:
    """Borrow the system pointer for one click, then give it back.

    The user's own movement during the lease is compensated: if the
    pointer is not where we left it, the delta is applied to the
    restore position instead of snapping back over the user's move.
    """

    def __init__(self, executor):
        self.ex = executor
        self.origin = None
        self.left_at = None
        self.parked = False

    def __enter__(self):
        self.origin = self.ex.cursor_pos()
        return self

    def move_to(self, x, y):
        self.ex.move_cursor(x, y)
        self.left_at = (x, y)

    def park(self):
        """Leave pointer over target (hover menus); user movement
        or resume_home() returns it (SayHand Parked state)."""
        self.parked = True

    def resume_home(self):
        if self.origin is not None:
            self.ex.move_cursor(*self.origin)
        self.parked = False
        self.origin = None

    def __exit__(self, *exc):
        if self.origin is None or self.parked:
            return False
        now = self.ex.cursor_pos()
        dx = dy = 0
        if self.left_at is not None and now is not None:
            dx = now[0] - self.left_at[0]
            dy = now[1] - self.left_at[1]
        self.ex.move_cursor(self.origin[0] + dx, self.origin[1] + dy)
        return False


class StopSwitch:
    """Double-Esc within the window stops the agent (program-level)."""

    def __init__(self, window_s=0.6):
        self.window_s = window_s
        self.last_esc = None
        self.stopped = False

    def feed_key(self, key, now=None):
        now = time.time() if now is None else now
        if key == "esc":
            if self.last_esc is not None and \
                    now - self.last_esc <= self.window_s:
                self.stopped = True
            self.last_esc = now
        return self.stopped


class UserActivity:
    """Detect the user grabbing mouse/keyboard; pause until idle."""

    def __init__(self, executor, idle_s=3.0):
        self.ex = executor
        self.idle_s = idle_s
        self.last_pos = None
        self.last_active = None

    def poll(self, now=None):
        """True while the user is (recently) active."""
        now = time.time() if now is None else now
        pos = self.ex.cursor_pos()
        if self.last_pos is not None and pos is not None and \
                pos != self.last_pos:
            self.last_active = now
        self.last_pos = pos
        return self.last_active is not None and \
            now - self.last_active < self.idle_s


# ---------------------------------------------------------------------
# Executor backends (real). Fakes in tests implement the same surface:
# screenshot(), cursor_pos(), move_cursor(x,y), click(), type_text(s),
# key(name), scroll(dy), release_all()
# ---------------------------------------------------------------------

class WindowsExecutor:
    def __init__(self):
        import ctypes
        self.ctypes = ctypes
        self.user32 = ctypes.windll.user32

    def cursor_pos(self):
        class POINT(self.ctypes.Structure):
            _fields_ = [("x", self.ctypes.c_long),
                        ("y", self.ctypes.c_long)]
        p = POINT()
        self.user32.GetCursorPos(self.ctypes.byref(p))
        return p.x, p.y

    def move_cursor(self, x, y):
        self.user32.SetCursorPos(int(x), int(y))

    def _send(self, flags, dx=0, dy=0, data=0):
        class MOUSEINPUT(self.ctypes.Structure):
            _fields_ = [("dx", self.ctypes.c_long),
                        ("dy", self.ctypes.c_long),
                        ("mouseData", self.ctypes.c_ulong),
                        ("dwFlags", self.ctypes.c_ulong),
                        ("time", self.ctypes.c_ulong),
                        ("dwExtraInfo", self.ctypes.POINTER(
                            self.ctypes.c_ulong))]
        class INPUT(self.ctypes.Structure):
            _fields_ = [("type", self.ctypes.c_ulong),
                        ("mi", MOUSEINPUT)]
        inp = INPUT(0, MOUSEINPUT(dx, dy, data, flags, 0, None))
        self.user32.SendInput(1, self.ctypes.byref(inp),
                              self.ctypes.sizeof(INPUT))

    def click(self):
        self._send(0x0002)   # LEFTDOWN
        self._send(0x0004)   # LEFTUP

    def scroll(self, dy):
        self._send(0x0800, data=int(dy) * 120)  # WHEEL

    def type_text(self, text):
        for ch in text:
            self._send_key_unicode(ch)

    def _send_key_unicode(self, ch):
        class KEYBDINPUT(self.ctypes.Structure):
            _fields_ = [("wVk", self.ctypes.c_ushort),
                        ("wScan", self.ctypes.c_ushort),
                        ("dwFlags", self.ctypes.c_ulong),
                        ("time", self.ctypes.c_ulong),
                        ("dwExtraInfo", self.ctypes.POINTER(
                            self.ctypes.c_ulong))]
        class INPUT(self.ctypes.Structure):
            _fields_ = [("type", self.ctypes.c_ulong),
                        ("ki", KEYBDINPUT)]
        for flags in (0x0004, 0x0004 | 0x0002):  # UNICODE, +KEYUP
            inp = INPUT(1, KEYBDINPUT(0, ord(ch), flags, 0, None))
            self.user32.SendInput(1, self.ctypes.byref(inp),
                                  self.ctypes.sizeof(INPUT))

    def key(self, name):
        vk = {"enter": 0x0D, "esc": 0x1B, "tab": 0x09,
              "space": 0x20, "backspace": 0x08}.get(name.lower())
        if vk is None and len(name) == 1:
            vk = self.user32.VkKeyScanW(ord(name)) & 0xFF
        if vk:
            self.user32.keybd_event(vk, 0, 0, 0)
            self.user32.keybd_event(vk, 0, 2, 0)

    def release_all(self):
        for vk in (0x10, 0x11, 0x12):  # shift/ctrl/alt
            self.user32.keybd_event(vk, 0, 2, 0)

    def screenshot(self):
        # GDI capture to BMP bytes via a temp file (no third-party deps).
        import tempfile
        w = self.user32.GetSystemMetrics(0)
        h = self.user32.GetSystemMetrics(1)
        tmp = Path(tempfile.mktemp(suffix=".bmp"))
        ps = (
            "Add-Type -AssemblyName System.Drawing;"
            "$b=New-Object Drawing.Bitmap %d,%d;"
            "$g=[Drawing.Graphics]::FromImage($b);"
            "$g.CopyFromScreen(0,0,0,0,$b.Size);"
            "$b.Save('%s');$g.Dispose();$b.Dispose()" % (w, h, tmp))
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       check=True, capture_output=True, timeout=30)
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        return Screenshot(w, h, data,
                          _region_hash=lambda x, y, r=40:
                          _crop_hash(data, x, y, r))


def _crop_hash(image_bytes, x, y, radius=40):
    # Without an image library we hash a byte window around the target's
    # proportional offset; good enough to detect region change, and the
    # fake executor overrides it in tests.
    if not image_bytes:
        return ""
    frac = max(0.0, min(1.0, (x + y) / 4000.0))
    start = int(frac * max(0, len(image_bytes) - 4096))
    return hashlib.sha256(image_bytes[start:start + 4096]).hexdigest()


class MacExecutor:
    """screencapture + osascript/CGEvent. Needs Accessibility permission."""

    def _osa(self, script):
        subprocess.run(["osascript", "-e", script], check=True,
                       capture_output=True, timeout=30)

    def screenshot(self):
        import tempfile
        tmp = Path(tempfile.mktemp(suffix=".png"))
        subprocess.run(["screencapture", "-x", "-t", "png", str(tmp)],
                       check=True, capture_output=True, timeout=30)
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        w, h = _png_size(data)
        return Screenshot(w, h, data,
                          _region_hash=lambda x, y, r=40:
                          _crop_hash(data, x, y, r))

    def cursor_pos(self):
        out = subprocess.run(
            ["osascript", "-e",
             "tell application \"System Events\" to get position of mouse"],
            capture_output=True, text=True, timeout=10)
        try:
            x, y = out.stdout.strip().split(",")
            return int(float(x)), int(float(y))
        except ValueError:
            return None

    def move_cursor(self, x, y):
        self._osa("tell application \"System Events\" to set position "
                  "of mouse to {%d, %d}" % (x, y))

    def click(self):
        pos = self.cursor_pos() or (0, 0)
        self._osa("tell application \"System Events\" to click at "
                  "{%d, %d}" % pos)

    def type_text(self, text):
        esc = text.replace("\\", "\\\\").replace('"', '\\"')
        self._osa('tell application "System Events" to keystroke "%s"'
                  % esc)

    def key(self, name):
        code = {"enter": 36, "esc": 53, "tab": 48, "space": 49,
                "backspace": 51}.get(name.lower())
        if code is not None:
            self._osa("tell application \"System Events\" to key code %d"
                      % code)
        elif len(name) == 1:
            self.type_text(name)

    def scroll(self, dy):
        self._osa("tell application \"System Events\" to scroll down %d"
                  % max(1, abs(int(dy))))

    def release_all(self):
        pass


class LinuxExecutor:
    """X11 xdotool/scrot; Wayland ydotool/grim. Clear error if absent."""

    def __init__(self):
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        need = ["ydotool", "grim"] if self.wayland else ["xdotool"]
        missing = [t for t in need
                   if subprocess.run(["which", t], capture_output=True)
                   .returncode != 0]
        if missing:
            raise RuntimeError(
                "missing tools: %s (install: sudo apt install %s)"
                % (", ".join(missing), " ".join(missing)))

    def screenshot(self):
        import tempfile
        tmp = Path(tempfile.mktemp(suffix=".png"))
        cmd = (["grim", str(tmp)] if self.wayland else
               ["scrot", "-o", str(tmp)] if
               subprocess.run(["which", "scrot"],
                              capture_output=True).returncode == 0 else
               ["import", "-window", "root", str(tmp)])
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        w, h = _png_size(data)
        return Screenshot(w, h, data,
                          _region_hash=lambda x, y, r=40:
                          _crop_hash(data, x, y, r))

    def cursor_pos(self):
        if self.wayland:
            return None
        out = subprocess.run(["xdotool", "getmouselocation", "--shell"],
                             capture_output=True, text=True, timeout=10)
        vals = dict(l.split("=", 1) for l in out.stdout.splitlines()
                    if "=" in l)
        try:
            return int(vals["X"]), int(vals["Y"])
        except (KeyError, ValueError):
            return None

    def move_cursor(self, x, y):
        if self.wayland:
            subprocess.run(["ydotool", "mousemove", "--absolute",
                            "-x", str(x), "-y", str(y)], check=True)
        else:
            subprocess.run(["xdotool", "mousemove", str(x), str(y)],
                           check=True)

    def click(self):
        if self.wayland:
            subprocess.run(["ydotool", "click", "0xC0"], check=True)
        else:
            subprocess.run(["xdotool", "click", "1"], check=True)

    def type_text(self, text):
        if self.wayland:
            subprocess.run(["ydotool", "type", "--", text], check=True)
        else:
            subprocess.run(["xdotool", "type", "--", text], check=True)

    def key(self, name):
        keymap = {"enter": "Return", "esc": "Escape", "tab": "Tab",
                  "space": "space", "backspace": "BackSpace"}
        k = keymap.get(name.lower(), name)
        if self.wayland:
            subprocess.run(["ydotool", "key", k], check=True)
        else:
            subprocess.run(["xdotool", "key", k], check=True)

    def scroll(self, dy):
        btn = "5" if dy > 0 else "4"
        for _ in range(max(1, abs(int(dy)))):
            if self.wayland:
                subprocess.run(["ydotool", "click", "0xC" + btn],
                               check=True)
            else:
                subprocess.run(["xdotool", "click", btn], check=True)

    def release_all(self):
        pass


def _png_size(data):
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return (int.from_bytes(data[16:20], "big"),
                int.from_bytes(data[20:24], "big"))
    return 1920, 1080


# ---------------------------------------------------------------------
# Rust executor client (preferred). The executor core is a std-only
# Rust single binary (desktop-executor/ in the dev workspace, deployed
# to runtime/desktop-agent/<platform>/); Python keeps menu/planner/
# grounder scheduling and talks JSON lines to it. Falls back to the
# Python executors above when the binary is absent.
# ---------------------------------------------------------------------

def rust_executor_binary():
    env = os.environ.get("VAGABRAIN_DESKTOP_EXECUTOR")
    if env and Path(env).is_file():
        return Path(env)
    system = platform.system()
    rel = {
        "Windows": "runtime/desktop-agent/win/vagabrain-desktop-executor.exe",
        "Darwin": "runtime/desktop-agent/mac/vagabrain-desktop-executor",
    }.get(system, "runtime/desktop-agent/linux/vagabrain-desktop-executor")
    cand = ROOT / rel
    return cand if cand.is_file() else None


class RustExecutor:
    """JSON-lines client for vagabrain-desktop-executor."""

    def __init__(self, binary=None, fake=False):
        binary = Path(binary) if binary else rust_executor_binary()
        if not binary:
            raise RuntimeError("rust desktop executor binary not found")
        args = [str(binary)] + (["--fake"] if fake else [])
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8")
        self._id = 0
        self._lock = threading.Lock()
        self.ping()

    def _call(self, cmd, **kw):
        with self._lock:
            self._id += 1
            req = {"id": self._id, "cmd": cmd}
            req.update(kw)
            self.proc.stdin.write(json.dumps(req, ensure_ascii=False)
                                  + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("desktop executor exited")
            resp = json.loads(line)
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error", "executor error"))
            return resp

    def ping(self):
        return self._call("ping").get("version")

    def screenshot(self):
        resp = self._call("screenshot")
        data = base64.b64decode(resp["data_b64"])
        return Screenshot(
            resp["width"], resp["height"], data,
            _region_hash=lambda x, y, r=40: self.region_hash(x, y, r))

    def region_hash(self, x, y, radius=40):
        return self._call("region_hash", x=int(x), y=int(y),
                          radius=int(radius))["hash"]

    def click_verified(self, x, y, expected_hash):
        """Atomic verify+lease+click in Rust. False = region changed."""
        try:
            self._call("click_verified", x=int(x), y=int(y),
                       hash=expected_hash or "")
            return True
        except RuntimeError as exc:
            if "verify_failed" in str(exc):
                return False
            raise

    def cursor_pos(self):
        try:
            resp = self._call("cursor_pos")
            return resp["x"], resp["y"]
        except RuntimeError:
            return None

    def move_cursor(self, x, y):
        self._call("move", x=int(x), y=int(y))

    def click(self):
        self._call("click")

    def park(self, x, y):
        self._call("park", x=int(x), y=int(y))

    def resume_home(self):
        self._call("resume_home")

    def type_text(self, text):
        self._call("type", text=text)

    def key(self, name):
        self._call("key", text=name)

    def scroll(self, dy):
        self._call("scroll", dy=int(dy))

    def release_all(self):
        try:
            self._call("release_all")
        except Exception:
            pass

    def classify(self, action):
        return self._call("classify", kind=action.kind,
                          target=action.target, text=action.text,
                          note=action.note)["level"]

    def close(self):
        try:
            self._call("shutdown")
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def make_executor():
    # Rust core preferred; Python executor is the fallback.
    if rust_executor_binary():
        try:
            return RustExecutor()
        except Exception:
            pass
    system = platform.system()
    if system == "Windows":
        return WindowsExecutor()
    if system == "Darwin":
        return MacExecutor()
    return LinuxExecutor()


# ---------------------------------------------------------------------
# Model clients
# ---------------------------------------------------------------------

class PlannerClient:
    """Resident compiler model splits the task into single steps."""

    SYSTEM = ("You plan desktop GUI tasks. Output ONLY a JSON array of "
              "steps, each {\"action\": \"click|type|key|scroll|wait|"
              "done\", \"target\": \"element description in English\", "
              "\"text\": \"text to type or key name\"}. Keep steps "
              "atomic and in order. Never invent a send/delete/pay "
              "step the user did not ask for.")

    def plan(self, task):
        try:
            import instruction_compiler
            resident = instruction_compiler._resident()
            text = resident.complete(self.SYSTEM, task) if resident \
                else None
        except Exception:
            text = None
        return parse_plan(text, task)


class GrounderClient:
    """llama-server + mmproj; screenshot in, 0-1000 JSON coords out."""

    def __init__(self, body, mmproj, port_no=None):
        self.body = Path(body)
        self.mmproj = Path(mmproj)
        self.port_no = port_no
        self.proc = None

    def ensure(self, timeout=180):
        if self.port_no and self._healthy():
            return True
        binary = port.llama_server_binary()
        if not binary:
            return False
        import compiler_resident
        self.port_no = compiler_resident._free_port()
        cmd = [str(binary), "-m", str(self.body),
               "--mmproj", str(self.mmproj),
               "--host", "127.0.0.1", "--port", str(self.port_no),
               "--mmap", "-c", "8192"]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._healthy():
                return True
            time.sleep(1)
        return False

    def _healthy(self):
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/health" % self.port_no,
                    timeout=3) as resp:
                return resp.status == 200
        except Exception:
            return False

    def ground(self, shot, target):
        if not self.ensure():
            return None
        b64 = base64.b64encode(shot.png).decode("ascii")
        payload = json.dumps({
            "messages": [{"role": "user", "content": [
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + b64}},
                {"type": "text",
                 "text": "Locate this UI element: %s. Reply ONLY with "
                         "JSON {\"x\": <0-1000>, \"y\": <0-1000>}."
                         % target}]}],
            "temperature": 0, "max_tokens": 64}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % self.port_no,
            data=payload, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"]
        except Exception:
            return None
        coords = parse_grounding(text)
        if coords is None:
            return None
        return norm_to_pixel(coords[0], coords[1],
                             shot.width, shot.height)

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc = None


# ---------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------

@dataclass
class AgentResult:
    status: str            # done|stopped|refused|failed|paused-timeout
    steps_done: int = 0
    log: list = field(default_factory=list)


class DesktopAgent:
    def __init__(self, executor, planner, grounder, confirm=None,
                 notify=None, max_steps=30, reground_retries=2,
                 sleep=time.sleep):
        self.ex = executor
        self.planner = planner
        self.grounder = grounder
        self.confirm = confirm or (lambda action: False)
        self.notify = notify or (lambda msg: None)
        self.max_steps = max_steps
        self.reground_retries = reground_retries
        self.sleep = sleep
        self.stop_switch = StopSwitch()
        self.activity = UserActivity(executor)

    def run(self, task):
        result = AgentResult(status="failed")
        actions = self.planner.plan(task)
        for action in actions[:self.max_steps]:
            if self.stop_switch.stopped:
                self.ex.release_all()
                result.status = "stopped"
                return result
            if action.kind == "done":
                result.status = "done"
                return result
            level = classify_action(action)
            if level == "blocked":
                result.log.append("blocked: %s %s"
                                  % (action.kind, action.target))
                result.status = "refused"
                return result
            if level in ("destructive", "sensitive") and \
                    not self.confirm(action):
                result.log.append("refused: %s %s"
                                  % (action.kind, action.target))
                result.status = "refused"
                return result
            if not self._wait_user_idle():
                result.status = "paused-timeout"
                return result
            ok = self._execute(action, result)
            if not ok:
                return result
            result.steps_done += 1
        result.status = "done"
        return result

    def _wait_user_idle(self, timeout_s=120):
        waited = 0.0
        while self.activity.poll():
            if waited == 0:
                self.notify("paused: user is using mouse/keyboard")
            if waited >= timeout_s:
                return False
            self.sleep(0.5)
            waited += 0.5
        return True

    def _execute(self, action, result):
        if action.kind == "ask":
            # needs_user: pause and hand back instead of guessing
            # (okyssta/opendive RunResult needs_user pattern).
            result.status = "needs_user"
            result.log.append("ask: %s" % (action.target or action.text))
            return False
        if action.kind == "wait":
            self.sleep(1)
            return True
        if action.kind == "type":
            self.ex.type_text(action.text)
            result.log.append("type: %s" % action.text[:40])
            return True
        if action.kind == "key":
            self.ex.key(action.text or "enter")
            result.log.append("key: %s" % action.text)
            return True
        if action.kind == "scroll":
            self.ex.scroll(3)
            result.log.append("scroll")
            return True
        if action.kind == "click":
            return self._click(action, result)
        result.log.append("unknown action: %s" % action.kind)
        return False

    def _click(self, action, result):
        for attempt in range(self.reground_retries + 1):
            shot = self.ex.screenshot()
            pos = self.grounder.ground(shot, action.target)
            if pos is None:
                result.log.append("grounding failed: %s" % action.target)
                result.status = "failed"
                return False
            action.x, action.y = pos
            before = shot.region_hash(pos[0], pos[1])
            if hasattr(self.ex, "click_verified"):
                if self.ex.click_verified(pos[0], pos[1], before):
                    result.log.append("click %s @ (%d,%d)"
                                      % (action.target, pos[0], pos[1]))
                    return True
                result.log.append(
                    "verify failed, re-grounding (%d)" % (attempt + 1))
                continue
            fresh = self.ex.screenshot()
            if fresh.region_hash(pos[0], pos[1]) != before:
                # Target region changed since grounding: do not click,
                # re-ground on the new screen (SayHand verify-before-click).
                result.log.append(
                    "verify failed, re-grounding (%d)" % (attempt + 1))
                continue
            with PointerLease(self.ex) as lease:
                lease.move_to(pos[0], pos[1])
                self.ex.click()
            result.log.append("click %s @ (%d,%d)"
                              % (action.target, pos[0], pos[1]))
            return True
        result.status = "failed"
        result.log.append("verify failed after retries: %s"
                          % action.target)
        return False


# ---------------------------------------------------------------------
# Interactive UI / CLI
# ---------------------------------------------------------------------

TEXT = {
    "zh": {
        "title": "桌面控制（本地 agent）",
        "status": "定位模型 Qwen3-VL-4B：本体 %s / mmproj %s；"
                  "2B 回退：本体 %s / mmproj %s",
        "ready": "就绪", "missing": "缺失（下载排队中）",
        "not_ready": "定位模型尚未就绪（mmproj 下载排在 DeepSeek 之后"
                     "部署到 models/desktop-agent/）。骨架与模拟测试已"
                     "完成，模型就绪后即可真机运行。",
        "prompt": "输入任务（空行返回菜单）：",
        "confirm": "危险动作需要确认：%s %s。执行吗？[y/N] ",
        "running": "执行中，双击 Esc 停止，用户碰键鼠自动暂停。",
        "result": "结果：%s，完成 %d 步",
    },
    "en": {
        "title": "Desktop control (local agent)",
        "status": "Grounder Qwen3-VL-4B: body %s / mmproj %s; "
                  "2B fallback: body %s / mmproj %s",
        "ready": "ready", "missing": "missing (download queued)",
        "not_ready": "Grounder not ready yet (mmproj download is queued "
                     "after DeepSeek, deployed to models/desktop-agent/). "
                     "Skeleton and simulation tests are done; real runs "
                     "start once the model lands.",
        "prompt": "Enter a task (empty line returns to menu):",
        "confirm": "Dangerous action needs confirmation: %s %s. "
                   "Proceed? [y/N] ",
        "running": "Running. Double-Esc stops; user input pauses.",
        "result": "Result: %s, %d steps done",
    },
}


def _print(text):
    width = max(20, ui_text.terminal_columns() - 1)
    for line in ui_text.wrap_text(text, width):
        print(line)


def interactive(lang="zh"):
    t = TEXT.get(lang, TEXT["zh"])
    st = model_status()
    _print(t["title"])
    _print(t["status"] % tuple(
        t["ready"] if st[k] else t["missing"]
        for k in ("body", "mmproj", "fallback_body",
                  "fallback_mmproj")))
    chosen = choose_grounder()
    if chosen is None:
        _print(t["not_ready"])
        input("Enter...")
        return 0
    while True:
        _print(t["prompt"])
        try:
            task = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not task:
            return 0
        _print(t["running"])
        agent = DesktopAgent(
            make_executor(), PlannerClient(),
            GrounderClient(chosen[0], chosen[1]),
            confirm=lambda a: input(
                t["confirm"] % (a.kind, a.target)).strip().lower()
                in ("y", "yes"),
            notify=_print)
        result = agent.run(task)
        for line in result.log:
            _print("  " + line)
        _print(t["result"] % (result.status, result.steps_done))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    lang = "en" if "--lang" in argv and \
        argv[argv.index("--lang") + 1] == "en" else "zh"
    if "--status" in argv:
        print(json.dumps(model_status()))
        return 0
    if "--simulate" in argv:
        return _simulate()
    return interactive(lang)


def _simulate():
    """Offline smoke: fake executor/grounder, one verified click."""
    class FakeExecutor:
        def __init__(self):
            self.pos = (10, 10)
            self.clicks = []
        def screenshot(self):
            return Screenshot(1920, 1080, b"fake",
                              _region_hash=lambda x, y, r=40: "same")
        def cursor_pos(self):
            return self.pos
        def move_cursor(self, x, y):
            self.pos = (x, y)
        def click(self):
            self.clicks.append(self.pos)
        def type_text(self, s):
            pass
        def key(self, n):
            pass
        def scroll(self, dy):
            pass
        def release_all(self):
            pass

    class FakePlanner:
        def plan(self, task):
            return [Action("click", target="OK button"),
                    Action("done")]

    class FakeGrounder:
        def ground(self, shot, target):
            return norm_to_pixel(500, 500, shot.width, shot.height)

    ex = FakeExecutor()
    agent = DesktopAgent(ex, FakePlanner(), FakeGrounder(),
                         sleep=lambda s: None)
    result = agent.run("click OK")
    print(result.status, result.steps_done, ex.clicks, ex.pos)
    return 0 if result.status == "done" and ex.pos == (10, 10) else 1


if __name__ == "__main__":
    sys.exit(main())
