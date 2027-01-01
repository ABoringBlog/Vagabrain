#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""NAS AI full-screen image generation chat. --preview never runs sd-cli."""
import portable_runtime as port
import local_storage as storage
port.ensure_curses()
import curses
import json
import math
import os
import pathlib
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import file_input
import ui_text
try:
    import skills as skillmod
    import instruction_compiler as compiler
    import compiler_ux
except ImportError:
    skillmod = None
    compiler = None
    compiler_ux = None

try:
    import translate as prompt_translate
except ImportError:
    prompt_translate = None

ROOT = port.ROOT
MODELS = {
    "max": ("FLUX.1 dev Q5【通用】", "极致档 | 写实最强 | 慢", 20),
    "balanced": ("RealVisXL V5【通用】", "均衡档 | 写实主力", 28),
    "fast": ("RealVisXL Lightning【通用】", "快速档 | 6 步出图", 6),
    "chroma": ("Chroma1-HD Q8_0【兼容】", "Chroma | 40 步", 40),
    "lustify": ("Lustify v10 Krea 2 Turbo INT8【特化】", "Krea2 | 8 步", 8),
    "pixelwave": ("PixelWave FLUX.1-schnell 04 Q8_0【通用】", "FLUX.1 | 4 步", 4),
    "bigasp": ("bigASP 3 FLUX.2 Klein 9B【特化】", "FLUX.2 | 20 步", 20),
    "pony": ("CyberRealistic Pony v18 CoreShift FP32【特化】", "Pony | 30 步", 30),
}
for _e in port.custom_models("image"):
    MODELS["custom:" + _e["id"]] = (_e["name"], "?????", int(_e.get("steps", 20)))
KEYS = list(MODELS)
MODEL_FILES = {
    "max": (("flux1-dev/flux1-dev-Q5_K_S.gguf", 8285267232),
            ("flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf", 3293271232),
            ("flux1-dev/clip_l.safetensors", 246144152),
            ("flux1-dev/ae.safetensors", 335304388)),
    "balanced": (("realvisxl-v5/RealVisXL_V5.0_fp16.safetensors", 6938065488),),
    "fast": (("realvisxl-lightning/RealVisXL_V5.0_Lightning_fp16.safetensors", 6938065512),),
    "chroma": (("chroma1-hd/Chroma1-HD-Q8_0.gguf", 9735409824),
               ("flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf", 3293271232),
               ("flux1-dev/ae.safetensors", 335304388)),
    "lustify": (("lustify/lustify-v10-krea-turbo-int8_convrot.safetensors", (14135121080, 13148974712)),
                ("lustify/Qwen3VL-4B-Instruct-Q8_0.gguf", 4280406144),
                ("lustify/wan_2.1_vae.safetensors", 253815318)),
    "pixelwave": (("pixelwave/pixelwave_flux1_schnell_04_Q8_0.gguf", 12701058080),
                  ("flux1-dev/t5-v1_1-xxl-encoder-Q5_K_S.gguf", 3293271232),
                  ("flux1-dev/clip_l.safetensors", 246144152),
                  ("flux1-dev/ae.safetensors", 335304388)),
    "bigasp": (("bigasp-3/3fph2juh_flux2klein9b.safetensors", 18157185168),
               ("bigasp-3/Qwen3-8B-Q8_0.gguf", 8709519168),
               ("bigasp-3/flux2-vae.safetensors", 336211292)),
    "pony": (("cyberrealistic-pony/cyberrealisticPony_v180Coreshift-fp32.safetensors", (13875718752, 13708411142)),),
}


def model_error(tier):
    if tier.startswith("custom:"):
        entry=port.custom_model(tier[7:],"image")
        if entry is None:return "????????"
        path=pathlib.Path(entry["path"])
        if not path.is_absolute():path=ROOT/path
        return "" if path.is_file() else "???????"+str(path)
    for rel, expected in MODEL_FILES[tier]:
        path = ROOT / "models" / rel
        try:
            actual = path.stat().st_size
        except OSError:
            return "模型组件缺失：" + rel
        allowed = expected if isinstance(expected, tuple) else (expected,)
        if actual not in allowed:
            return "模型组件大小不符：%s（%d/允许 %s）" % (rel, actual, "/".join(map(str, allowed)))
    return ""
DEFAULT_NEGATIVE = "bad hands, bad anatomy, ugly, deformed, blurry"
COMMANDS = ["/help", "/back", "/quit", "/cancel", "/model", "/mode", "/size",
            "/steps", "/seed", "/negative", "/init", "/img2img", "/strength", "/upscale", "/translate", "/view", "/preview", "/history", "/resume", "/clear", "/new",
            "/status", "/retry", "/skill", "/skills", "/compile", "/go"]
HELP = ("/model max|balanced|fast|chroma|lustify|pixelwave|bigasp|pony 切换模型（/mode 弹窗选择）\n"
        "/size 宽x高 尺寸（如 /size 1024x1024）  /steps 步数  /seed 种子（-1 随机）\n"
        "/init [路径] [强度] 输入图 img2img（- 清除，可拖拽粘贴路径）  /strength 0-1 重绘强度（默认0.75）\n"
        "/negative 文本 负面提示词（- 清除）  /status 状态  /retry 重跑上一条\n"
        "/upscale ask|on|off 生成后放大：询问/自动4倍/不放大（默认询问，询问时 o 选倍数 2/4/8/16）\n"
        "/translate on|off 中文 prompt 自动译英（默认开，离线翻译）\n"
        "/skill [名称|-] 选择图像 skill（提示将使用重编模型）  /skills 列表  /compile preview on|off 重编预览确认（y 生成/n 原指令/c 修改）\n"
        "/view [路径] 放大查看图片（默认最新一张，/preview 同义）  /history 历史记录列表（回车看详情，r 继续，Esc 返回）  /resume 选择历史记录继续（载入 prompt/参数）  /new 开始新对话（清空上下文、参数重置默认，历史保留）  /clear 清空对话区  /cancel 取消生成\n"
        "/back 返回菜单  /quit 退出  /help 帮助  PgUp/PgDn 滚动  Tab 补全命令")


def char_width(c):
    if unicodedata.combining(c):
        return 0
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def width(s):
    return sum(char_width(c) for c in s)


def clean(s):
    return "".join(" " if c == "\t" else c for c in str(s)
                   if c in "\n\t" or not unicodedata.category(c).startswith("C"))


def clip(s, n):
    out = []
    used = 0
    for c in clean(s).replace("\n", " "):
        w = char_width(c)
        if used + w > n:
            break
        out.append(c)
        used += w
    return "".join(out)


def pad(s, n):
    """Pad to display width n. str.ljust counts characters, so a label
    with Chinese (double-width) chars would overrun the popup box."""
    return s + " " * max(0, n - width(s))


def wrapped(text, n):
    return ui_text.wrap_text(clean(text), n)


def build_env(seed, negative, dry_run=False, init_img="", strength=None, cfg=None):
    env = dict(os.environ)
    if seed is not None and seed >= 0:
        env["IMAGE_SEED"] = str(seed)
    if negative is not None:
        env["IMAGE_NEGATIVE"] = negative
    if init_img:
        env["IMAGE_INIT_IMG"] = str(init_img)
        env["IMAGE_STRENGTH"] = str(0.75 if strength is None else strength)
    else:
        env.pop("IMAGE_INIT_IMG", None); env.pop("IMAGE_STRENGTH", None)
    if cfg is not None:
        env["IMAGE_CFG"] = str(cfg)
    else:
        env.pop("IMAGE_CFG", None)
    if dry_run:
        env["IMAGE_DRY_RUN"] = "1"
    return env


def run_command(tier, prompt, w, h, steps):
    return port.image_command(tier,prompt,w,h,steps)


def split_progress(buf, chunk):
    """Split sd-cli output on CR as well as LF.

    sd-cli redraws its sampling progress bar with carriage returns and no
    newline, so line iteration over the pipe never yields those updates
    until the process ends. Returns (complete_segments, remainder).
    """
    buf += chunk
    parts = re.split(r"[\r\n]+", buf)
    return parts[:-1], parts[-1]

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")

def strip_ansi(text):
    return ANSI_RE.sub("", text)

def parse_eta(text):
    """Return (eta_seconds, sec_per_it, cur, total) from an sd-cli progress segment."""
    text = strip_ansi(text)
    eta = None
    m = re.search(r"ETA\s+(?:(\d+):)?(\d{1,2}):(\d{2})", text)
    if m:
        eta = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    spi = None
    m = re.search(r"([\d.]+)\s*s/it", text)
    if m:
        try: spi = float(m.group(1))
        except ValueError: pass
    cur = total = None
    m = re.search(r"(\d+)\s*/\s*(\d+)", text)
    if m:
        cur, total = int(m.group(1)), int(m.group(2))
    return eta, spi, cur, total

def fmt_dur(sec):
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600); m, s = divmod(rem, 60)
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


CHAFA_BIN = port.chafa_binary()


def resolve_image_path(text):
    text = (text or "").strip().strip('"').strip("'")
    if not text:
        return None
    p = pathlib.Path(text).expanduser()
    if not p.is_absolute():
        cand = storage.path("images") / text
        p = cand if cand.is_file() else (ROOT / text)
    return p


def show_image_preview(screen, path, preview=False):
    """Preview an image in the terminal via chafa; never raises.

    Suspends curses, lets chafa auto-probe the terminal graphics protocol
    (kitty/sixel/iterm, falling back to symbols), waits for a keypress,
    then restores the full-screen UI. Returns a status string for the
    transcript, or None when the preview was shown.
    """
    p = resolve_image_path(str(path))
    if preview:
        return "模拟预览（未运行 chafa）：" + str(p)
    if p is None or not p.is_file():
        return "预览失败：文件不存在 " + str(path)
    if not (CHAFA_BIN.is_file() and os.access(CHAFA_BIN, os.X_OK)):
        return "预览不可用：缺 chafa（" + str(CHAFA_BIN) + "），图片在 " + str(p)
    try:
        cols, rows = os.get_terminal_size()
    except OSError:
        cols, rows = 80, 24
    size = "%dx%d" % (max(20, cols - 2), max(8, rows - 4))
    try:
        curses.endwin()
        print("预览：" + str(p))
        print("（终端支持图形协议时显示真图，否则字符画；按任意键返回）")
        rc = subprocess.call([str(CHAFA_BIN), "--size=" + size, str(p)])
        if rc != 0:
            print("chafa 预览失败（退出码 %s），图片在 %s" % (rc, p))
        print("按任意键返回界面…", flush=True)
        try:
            port.wait_key()
        except Exception:
            try:
                input()
            except Exception:
                pass
    except Exception as exc:
        return "预览失败：" + str(exc) + "；图片在 " + str(p)
    finally:
        clear_terminal_graphics()
        try:
            screen.clear()
            screen.refresh()
        except Exception:
            pass
    return None


# ---------- inline thumbnail (dialog-embedded) ----------
THUMB_MAX_PX = 512  # inline thumbnail cap: at most 512x512 pixels
_thumb_cache = {}
_thumb_format = [None]  # detected chafa format: sixels|kitty|iterm|symbols


def _cell_pixel_size(w, h):
    """Terminal cell size in pixels (for the 512px thumbnail cap).

    Asked from the tty via TIOCGWINSZ pixel dimensions; many terminals
    report 0, then assume 10x20, the cell size chafa itself assumes
    when it cannot probe. Reported sizes are also floored at 10x20 so
    a cached-format render (no probe) can never exceed the 512px cap.
    NASAI_CELL_PX=WxH overrides (testing / odd fonts).
    """
    override = os.environ.get("NASAI_CELL_PX", "").strip().lower()
    if "x" in override:
        try:
            cw, ch = (float(v) for v in override.split("x", 1))
            if 2 <= cw <= 64 and 4 <= ch <= 96:
                return cw, ch
        except ValueError:
            pass
    try:
        import fcntl
        import struct
        import termios
        packed = fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ,
                             struct.pack("HHHH", 0, 0, 0, 0))
        rows, cols, xpix, ypix = struct.unpack("HHHH", packed)
        if cols > 0 and rows > 0 and xpix > 0 and ypix > 0:
            cw, ch = xpix / cols, ypix / rows
            if 2 <= cw <= 64 and 4 <= ch <= 96:
                return max(cw, 10.0), max(ch, 20.0)
    except Exception:
        pass
    return 10.0, 20.0


def _image_pixel_size(path):
    """Original image size from file header (PNG/JPEG/GIF/BMP/WebP), or None."""
    try:
        p = resolve_image_path(str(path))
        if p is None:
            return None
        with p.open("rb") as f:
            data = f.read(262144)
    except Exception:
        return None
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if data[:2] == b"BM" and len(data) >= 26:
            return abs(int.from_bytes(data[18:22], "little", signed=True)), abs(int.from_bytes(data[22:26], "little", signed=True))
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
            kind = data[12:16]
            if kind == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
            if kind == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8 " and len(data) >= 30:
                return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg = int.from_bytes(data[i + 2:i + 4], "big")
                if seg < 2:
                    break
                i += 2 + seg
    except Exception:
        return None
    return None


def thumb_geometry(w, h, path=None):
    """Thumbnail box in cells: aspect-preserving fit, never cropped,
    never stretched, never enlarged. Original image is scaled down
    only, to fit within 512x512 px and the dialog area; images
    smaller than that keep their original pixel size."""
    cell_w, cell_h = _cell_pixel_size(w, h)
    box_cols = max(10, min(int(THUMB_MAX_PX // cell_w), w - 6))
    room = h - 7  # transcript rows between header and input box
    box_rows = max(6, min(int(THUMB_MAX_PX // cell_h), room - 4))
    size = _image_pixel_size(path) if path else None
    if not size or size[0] <= 0 or size[1] <= 0:
        return box_cols, box_rows
    iw, ih = size
    scale = min(1.0, THUMB_MAX_PX / iw, THUMB_MAX_PX / ih,
                box_cols * cell_w / iw, box_rows * cell_h / ih)
    cols = max(1, min(box_cols, math.ceil(iw * scale / cell_w)))
    rows = max(1, min(box_rows, math.ceil(ih * scale / cell_h)))
    return cols, rows


def _detect_thumb_format(payload):
    if payload.startswith(b"\x1bP"):
        return "sixels"
    if payload.startswith(b"\x1b_G"):
        return "kitty"
    if payload.startswith(b"\x1b]1337"):
        return "iterm"
    return "symbols"


def thumbnail_payload(path, cols, rows, preview=False):
    """chafa thumbnail bytes for inline display, or None. Never raises.

    First call lets chafa probe the terminal via /dev/tty (ctty) so a
    Sixel/Kitty/iTerm terminal yields a real image and others fall back
    to colored symbols; the detected format is cached afterwards.
    """
    if preview:
        return None
    p = resolve_image_path(str(path))
    if p is None or not p.is_file():
        return None
    if not (CHAFA_BIN.is_file() and os.access(CHAFA_BIN, os.X_OK)):
        return None
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, cols, rows)
    except OSError:
        return None
    if key in _thumb_cache:
        return _thumb_cache[key]
    payload = None
    try:
        override = os.environ.get("NASAI_THUMB_FORMAT", "").strip().lower()
        fmt = override if override in ("sixels", "kitty", "iterm", "symbols") else None
        base = [str(CHAFA_BIN), "--size=%dx%d" % (cols, rows), "--animate=off"]
        if fmt:
            cmd = base + ["--format=" + fmt]
            if fmt == "symbols":
                cmd.append("--colors=full")
            payload = subprocess.run(cmd + [str(p)], stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, timeout=15).stdout
        else:
            payload = subprocess.run(base + ["--probe=on", "--probe-mode=ctty", str(p)],
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, timeout=15).stdout
            if payload:
                _thumb_format[0] = _detect_thumb_format(payload)
                if _thumb_format[0] == "symbols":
                    # probed symbols may be monochrome; re-render in color
                    payload = subprocess.run(
                        base + ["--format=symbols", "--colors=full", str(p)],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        timeout=15).stdout
        if not payload:
            payload = None
    except Exception:
        payload = None
    if len(_thumb_cache) > 24:
        _thumb_cache.clear()
    _thumb_cache[key] = payload
    return payload


def draw_thumbnail(payload, top, left, fallback_text, rows=None):
    """Write thumbnail bytes at screen position (top,left), 0-based.

    Called right after curses refresh; the caller reserves blank rows in
    the transcript so text never overlaps the image.
    """
    try:
        out = sys.stdout.buffer
        if payload and _detect_thumb_format(payload) != "symbols":
            out.write(b"\x1b[%d;%dH" % (top + 1, left + 1))
            out.write(payload.rstrip(b"\r\n"))
        elif payload:
            for i, line in enumerate(payload.split(b"\n")):
                if rows is not None and i >= rows:
                    break
                out.write(b"\x1b[%d;%dH" % (top + 1 + i, left + 1))
                out.write(line.rstrip(b"\r"))
            out.write(b"\x1b[0m")
        else:
            out.write(b"\x1b[%d;%dH" % (top + 1, left + 1))
            out.write(fallback_text.encode("utf-8", "replace"))
        out.flush()
    except Exception:
        pass


def clear_terminal_graphics():
    """Delete terminal-graphics images (Kitty delete-all; Sixel/iTerm
    pixels are erased by the caller's full-screen clear/redraw, as
    they have no delete sequence). Never raises."""
    try:
        sys.stdout.buffer.write(b"\x1b_Ga=d,d=A\x1b\\")
        sys.stdout.buffer.flush()
    except Exception:
        pass


class Generator:
    """Resident sd-server when available, else one-shot runner thread.

    Resident path keeps weights cached in the server process across
    generations (planner budget still bounds residency); any failure
    before sampling falls back to the one-shot runner so generation
    never breaks because of residency. IMAGE_RESIDENT=off disables.
    """

    def __init__(self, tier, prompt, w, h, steps, seed, negative, cmd=None, env=None):
        self.events = queue.Queue()
        self.proc = None
        self._resident = None
        env = env or build_env(seed, negative)
        if cmd is None and self._try_resident(
                tier, prompt, w, h, steps, seed, negative, env):
            return
        self.proc = subprocess.Popen(
            cmd or run_command(tier, prompt, w, h, steps),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=env or build_env(seed, negative), cwd=ROOT,
            **port.popen_session_kwargs(), text=True, errors="replace", bufsize=1)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        out_path = None
        buf = ""
        try:
            fd = self.proc.stdout.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                lines, buf = split_progress(
                    buf, chunk.decode("utf-8", errors="replace"))
                for line in lines:
                    if line.startswith("DONE: "):
                        out_path = line[6:].strip()
                    elif line.startswith("UPSCALED: "):
                        out_path = line[10:].strip()
                    self.events.put(("line", line))
                if buf.strip():
                    # Emit the unterminated tail now: sd-cli progress
                    # segments end with ANSI erase, not \r/\n, so waiting
                    # for a terminator lags one step behind the log.
                    self.events.put(("line", buf))
            if buf.strip():
                if buf.startswith("DONE: "):
                    out_path = buf[6:].strip()
                elif buf.startswith("UPSCALED: "):
                    out_path = buf[10:].strip()
                self.events.put(("line", buf))
            rc = self.proc.wait()
        except Exception as exc:
            self.events.put(("error", str(exc)))
            return
        self.events.put(("done", (rc, out_path)))

    def _try_resident(self, tier, prompt, w, h, steps, seed, negative, env):
        try:
            import datetime
            import image_resident
            from image_specs import TIERS
            from runner_integration import planner_args
            if not image_resident.resident_enabled(env):
                return False
            if tier not in TIERS or env.get("IMAGE_DRY_RUN"):
                return False
            binary = port.sd_server_binary()
            if not pathlib.Path(binary).is_file():
                try:
                    import resident_watchdog
                    resident_watchdog.record_degradation(
                        "image",
                        "sd-server binary missing (%s), one-shot fallback"
                        % binary)
                except Exception:
                    pass
                return False
            tier_args = [str(ROOT / t) if t.startswith("models/") else t
                         for t in TIERS[tier][1]]
            try:
                pargs = planner_args(
                    tier, TIERS[tier][1], str(ROOT), int(w), int(h),
                    int(steps), mmap_enabled=bool(port.settings()["mmap"]),
                    env=env)
            except Exception as exc:
                # A bounded-plan refusal must not degrade into an
                # unbounded one-shot run.
                from memory_planner import NoFeasibleBudget
                if isinstance(exc, NoFeasibleBudget):
                    self.events.put(("error", str(exc)))
                    return True
                raise
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            output = storage.path("images") / (tier + "-" + stamp + ".png")
            log = storage.path("logs") / "image-resident.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            output.parent.mkdir(parents=True, exist_ok=True)
            try:
                import resident_watchdog
                resident_watchdog.ensure_watchdog()
            except Exception:
                pass
            server = image_resident.MANAGER.get(
                binary, tier, tier_args, pargs, ROOT, env=env,
                popen_kwargs=port.popen_session_kwargs(),
                log_path=str(log))
            self._resident = server
            reused = server.generations > 0
            self.events.put(("line",
                             "常驻模型已加载，复用权重缓存" if reused
                             else "常驻模型加载中（首次）"))

            def on_progress(job):
                prog = job.get("progress") or {}
                stage = str(prog.get("stage") or "")
                cur, total = prog.get("completed"), prog.get("total")
                label = {"sampling": "sampling", "loading": "loading tensors",
                         "encoding": "encoding prompt", "executing": "executing dgl",
                         "waiting": "waiting", "downloading": "downloading",
                         "decoding": "vae decoding"}.get(stage, stage)
                if cur is not None and total:
                    self.events.put(("line", "%s %s/%s" % (label or "sampling", cur, total)))
                elif label:
                    self.events.put(("line", label))

            def work():
                try:
                    out = server.generate(
                        prompt, negative, w, h, steps, seed=seed,
                        init_img=env.get("IMAGE_INIT_IMG", ""),
                        strength=float(env.get("IMAGE_STRENGTH", "0.75")),
                        cfg=(float(env["IMAGE_CFG"])
                             if env.get("IMAGE_CFG") else None),
                        output=output, progress=on_progress)
                    self.events.put(("line", "DONE: " + str(out)))
                    self.events.put(("done", (0, str(out))))
                except Exception as exc:
                    self.events.put(("error", "resident: " + str(exc)))

            self.thread = threading.Thread(target=work, daemon=True)
            self.thread.start()
            return True
        except Exception as exc:
            # Resident failure -> one-shot fallback is a degradation:
            # record + alarm + tell the user, never silent.
            try:
                import resident_watchdog
                resident_watchdog.record_degradation(
                    "image",
                    "sd-server resident failed (%r), one-shot fallback"
                    % (exc,))
                resident_watchdog.ensure_watchdog()
            except Exception:
                pass
            self.events.put(("line",
                             "⚠ 常驻 sd-server 失败，已降级 one-shot 并记录报警"))
            return False

    def cancel(self):
        if self._resident is not None:
            # Cancelling unloads the resident model; next generation
            # reloads. Checkpoint dir keeps resumable state.
            import image_resident
            image_resident.MANAGER.shutdown()
            self._resident = None
        elif self.proc is not None and self.proc.poll() is None:
            port.terminate_group(self.proc)


class App:
    def __init__(self, screen, tier, preview):
        self.s = screen
        self.tier = tier
        self.preview = preview
        self.transcript = []
        self.buf = ""
        self.cursor = 0
        self.scroll = 0
        self.popup = None
        self.pick = KEYS.index(tier)
        self.exit_code = None
        self.w = 1024
        self.h = 1024
        self.steps = MODELS[tier][2]
        self.seed = -1
        self.negative = DEFAULT_NEGATIVE
        self.init_img = ""
        self.strength = 0.75
        self.cfg = None  # None = tier fixed --cfg-scale
        self.gen = None
        self.gen_kind = "image"
        self.gen_source = ""
        self.upscale_mode = "ask"
        self.translate_on = True
        self.skill_name = ""
        self.pending_compiled = None
        self.editing_compiled = None
        self.trans_cache = {}
        self.pending = None          # 原始 prompt，翻译中
        self.trans_queue = queue.Queue()
        self.trans_procs = []
        self.trans_started = None
        self.eta_rate = None         # 每单位（步/块）秒数，用于 ETA 顺延
        self.eta_units_left = 0
        self.eta_updated = None
        self.ask_path = ""
        self.factor_buf = ""
        self.factor_error = ""
        self.pending_factor = 4
        self.last_result = ("none", "")
        self.last_image = ""
        self._frame_sig = None
        self._thumb_sig = None      # transcript/scroll/popup/size at last draw
        self._thumb_drawn = False   # a graphics thumbnail is on screen
        self._force_gfx_clear = False
        self._prev_popup = None  # popup state at last rendered frame
        self.gen_started = None
        self.gen_prompt = None
        self.progress = ""
        self.cancelling = False
        self.load_counter = None  # (cur, total) 加载进度计数
        self.sampling_started = False
        self.eta_deadline = None
        self.step_marks = {}
        self.last_line = ""
        self.tail_lines = []
        self.log_path = ""
        self.last_prompt = ""
        self.hist_items = []
        self.hist_pick = 0
        self.hist_scroll = 0
        self._prev_size = None
        self.degradation_notice = ""
        self._degrad_seen = 0
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        except Exception:
            pass
        try:  # bracketed paste: pasted multi-line text arrives as one block
            sys.stdout.write("\x1b[?2004h"); sys.stdout.flush()
        except Exception:
            pass
        self.hist_mode = "view"
        self.gen_translated = ""
        self.state = "PREVIEW" if preview else "READY"
        self.message = "输入画面描述回车生成，或 /help 看命令。"
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(60)
        self.s.keypad(True)
        self.s.timeout(100)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        self.accent = curses.A_BOLD
        if curses.has_colors():
            try:
                curses.start_color()
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_CYAN, -1)
                self.accent = curses.color_pair(1) | curses.A_BOLD
            except curses.error:
                pass
        self.note("图像生成就绪：" + self.name() + "（" + MODELS[tier][1] + "）"
                  + (" | 预览模式，不运行真实模型。" if preview else ""))
        self.note("尺寸 %dx%d | 步数 %d | seed 随机 | 输出 %s"
                  % (self.w, self.h, self.steps, storage.path("images")))

    def memory_cap_text(self):
        try:
            import memory_cap
            return memory_cap.format_cap(memory_cap.load_cap_gb(), "zh")
        except Exception:
            return "自动"

    def name(self, tier=None):
        return MODELS[tier or self.tier][0]

    def note(self, msg):
        self.transcript.append(("系统", msg))
        self.message = msg.split("\n")[0]
        self.scroll = 0

    def busy_verb(self):
        if self.pending is not None:
            return "翻译中"
        if self.gen is not None:
            return "放大中" if self.gen_kind == "upscale" else "生成中"
        return None

    def busy_hint(self):
        verb = self.busy_verb()
        return ("%s不可输入指令，仅 /cancel 可取消" % verb) if verb else ""

    def put(self, y, x, text, attr=0, limit=None):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and 0 <= x < w - 1:
            try:
                self.s.addstr(y, x, clip(text, min(w - x - 1, limit if limit is not None else w)), attr)
            except curses.error:
                pass

    def popup_rect(self, h, w):
        if not self.popup:
            return None
        if self.popup in ("history", "history_detail"):
            ww = min(84, w - 4)
            hh = min(h - 4, len(self.hist_items) + 5) if self.popup == "history" else min(h - 4, 24)
            return (3, (w - ww) // 2, max(hh, 7), ww)
        if self.popup in ("upscale", "upscale_factor", "upscale_warn"):
            ww = min(72, w - 4)
            path_lines = ui_text.wrap_text(self.ask_path, min(72, w - 4) - 4)[:2]
            extra = len(path_lines) - 1
            hh = (10 if self.popup == "upscale_warn" else 8) + extra
        else:
            ww, hh = min(70, w - 4), len(KEYS) + 6
        return (3, (w - ww) // 2, hh, ww)

    def request_graphics_clear(self):
        """Force graphics delete + full redraw next frame (/new, /clear,
        resume, preview return): curses' incremental refresh never
        rewrites blank cells, so Sixel/Kitty pixels would linger."""
        self._force_gfx_clear = True
        self._frame_sig = None

    def _assert_cursor(self):
        """Show cursor at input position (hide in popup). Raw graphics
        payloads and the menu can hide the terminal cursor; curs_set
        alone does not revive it in some terminals."""
        if port.RENDER_ONLY:return
        try:
            if self.popup:
                sys.stdout.buffer.write(b"\x1b[?25l")
            elif getattr(self, "_cursor_pos", None):
                cy, cx = self._cursor_pos
                sys.stdout.buffer.write(b"\x1b[%d;%dH\x1b[?25h" % (cy + 1, cx + 1))
            sys.stdout.buffer.flush()
        except Exception:
            pass

    def render(self):
        h, w = self.s.getmaxyx()
        if self._prev_size is not None and self._prev_size != (h, w):
            self._force_gfx_clear = True
            self._frame_sig = None
        self._prev_size = (h, w)
        busy_sec = int(time.monotonic() - self.gen_started) if self.gen_started and self.gen else -1
        trans_sec = int(time.monotonic() - self.trans_started) if self.pending and self.trans_started else -1
        sig = hash((h, w, tuple(self.transcript), self.buf, self.cursor, self.scroll,
                    self.popup, self.pick, self.factor_buf, self.factor_error,
                    self.ask_path, self.message, self.state, self.progress, self.cancelling,
                    busy_sec, trans_sec, self.tier, self.w, self.h, self.steps, self.hist_pick, self.hist_scroll,
                    self.seed, self.upscale_mode, self.translate_on, self.eta_text() if self.gen else ""))
        if sig == self._frame_sig:
            self._assert_cursor()  # thumbnail bytes may have hidden it
            return  # unchanged frame: keep inline thumbnail, no flicker

        self._frame_sig = sig
        thumb_sig = (h, w, tuple(self.transcript), self.scroll, self.popup)
        if self.popup != self._prev_popup:
            # Popup opened/closed/switched: incremental erase+diff
            # refresh leaves wide-char popup fragments behind on
            # PDCurses (windows-curses); force a full repaint.
            self._force_gfx_clear = True
        self._prev_popup = self.popup
        if self._force_gfx_clear or (self._thumb_drawn and thumb_sig != self._thumb_sig):
            clear_terminal_graphics()
            self.s.clear()  # clearok: next refresh erases whole screen (Sixel/iTerm)
            for _m in ("redrawwin", "touchwin"):
                try:
                    getattr(self.s, _m)()
                except Exception:
                    pass
            self._thumb_drawn = False
        else:
            self.s.erase()
        self._force_gfx_clear = False
        self._thumb_sig = thumb_sig
        if h < 12 or w < 35:
            self.put(0, 0, "请放大终端，至少 35 列、12 行。")
            self.s.refresh()
            self._thumb_drawn = False
            return
        self.put(0, 1, "图像生成" + (" [预览]" if self.preview else ""), self.accent)
        self.put(1, 1, ui_text.fit_segments(
            [self.name(), self.state, "%dx%d" % (self.w, self.h),
             "步数 " + str(self.steps),
             "内存 " + self.memory_cap_text(),
             "seed " + ("随机" if self.seed < 0 else str(self.seed)),
             "放大 " + {"ask": "询问", "on": "自动", "off": "关"}[self.upscale_mode],
             "译英 " + ("开" if self.translate_on else "关")],
            w - 2, sep="  |  "), self.accent)
        if self.pending is not None:
            elapsed = int(time.monotonic() - self.trans_started)
            self.put(2, 1, ui_text.fit_segments(
                ["翻译中… 已用 %s" % fmt_dur(elapsed),
                 "中文 prompt 译英（离线）", "仅 /cancel 可取消"], w - 2))
        else:
            self.put(2, 1, "-" * (w - 3))
        lines = []  # (text, attr, thumb_path, thumb_row)
        for role, text in self.transcript:
            if role == "图片":
                lines.append(("AI > 图片：", 0, None, None))
                tcols, trows = thumb_geometry(w, h, text)
                for r in range(trows):
                    lines.append(("", 0, text, (r, trows, tcols)))
                for line in wrapped(text, w - 4):
                    lines.append((line, curses.A_DIM, None, None))
                lines.append(("输入 /view 放大查看", curses.A_DIM, None, None))
            else:
                for line in wrapped(role + " > " + text, w - 4):
                    lines.append((line, self.accent if role == "你" else
                                  curses.A_DIM if role == "系统" else 0, None, None))
            lines.append(("", 0, None, None))
        if self.gen is not None:
            lines.append(("AI > " + self.progress_line(w), self.accent, None, None))
            if self.degradation_notice:
                for _l in wrapped(self.degradation_notice, w - 4):
                    lines.append((_l, curses.A_DIM, None, None))
            lines.append(("", 0, None, None))
        msg_lines = ui_text.message_lines(self.message, w)
        room = max(1, h - 6 - len(msg_lines))
        self.scroll = min(self.scroll, max(0, len(lines) - room))
        end = max(0, len(lines) - self.scroll)
        visible = lines[max(0, end - room):end]
        for i, (line, attr, _tp, _tr) in enumerate(visible):
            self.put(3 + i, 1, line, attr)
        for i, line in enumerate(msg_lines):
            self.put(h - 3 - len(msg_lines) + i, 1, line, curses.A_DIM)
        self.put(h - 3, 1, "-" * (w - 3))
        prefix = "你 > "
        self.put(h - 2, 1, prefix, self.accent)
        available = max(1, w - 10)
        start = 0
        while width(self.buf[start:self.cursor]) >= available and start < self.cursor:
            start += 1
        if self.busy_verb() and not self.buf:
            self.put(h - 2, 1 + width(prefix), clip(self.busy_hint(), available), curses.A_DIM)
        else:
            self.put(h - 2, 1 + width(prefix), clip(self.buf[start:].replace("\n", "⏎"), available))
        self.put(h - 1, 1, self.busy_hint() or
                 ("/new  /model  /size  /steps  /seed  /negative  /upscale  /translate  /view  /history  /back  /help" if w >= 100 else "/new  /model  /size  /steps  /skill  /view  /history  /back  /help"),
                 curses.A_DIM)
        cy = h - 2
        cx = min(w - 2, 1 + width(prefix) + width(self.buf[start:self.cursor]))
        if self.popup:
            self.draw_popup(h, w)
            try:
                curses.curs_set(0)
            except curses.error:
                pass
        else:
            self._cursor_pos = (cy, cx)
            try:
                curses.curs_set(2)
                self.s.move(cy, cx)
            except curses.error:
                pass
        self.s.refresh()
        # inline thumbnails: draw over reserved blank rows, fully visible
        # only, and never over a popup (popup closes -> frame redraws).
        rect = self.popup_rect(h, w)
        groups = []
        run = []
        for i, (_line, _attr, tp, tr) in enumerate(visible):
            if tp is not None and isinstance(tr, tuple):
                if run and (run[-1][2] != tp or tr[0] != run[-1][1][0] + 1):
                    groups.append(run)
                    run = []
                run.append((i, tr, tp))
            elif run:
                groups.append(run)
                run = []
        if run:
            groups.append(run)
        drawn_graphics = False
        for cells in groups:
            tp = cells[0][2]
            trows, tcols = cells[0][1][1], cells[0][1][2]
            if len(cells) != trows or cells[0][1][0] != 0:
                continue  # partially scrolled out: placeholder rows only
            top = 3 + cells[0][0]
            if rect and not (top + trows <= rect[0] or top >= rect[0] + rect[2]
                             or 1 + tcols <= rect[1] or 1 >= rect[1] + rect[3]):
                continue
            payload = thumbnail_payload(tp, tcols, trows, preview=self.preview)
            fallback = ("[缩略图模拟] " if self.preview else "[缩略图不可用] ") + tp
            draw_thumbnail(payload, top, 1, fallback, rows=trows)
            if payload and _detect_thumb_format(payload) != "symbols":
                drawn_graphics = True
        self._thumb_drawn = drawn_graphics
        self._assert_cursor()

    def draw_popup(self, h, w):
        if self.popup in ("history", "history_detail"):
            self.draw_history_popup(h, w)
            return
        if self.popup in ("upscale", "upscale_factor", "upscale_warn"):
            ww = min(72, w - 4)
            path_lines = ui_text.wrap_text(self.ask_path, min(72, w - 4) - 4)[:2]
            extra = len(path_lines) - 1
            hh = (10 if self.popup == "upscale_warn" else 8) + extra
            top = 3  # anchored top so inline thumbnail stays visible below popup
            left = (w - ww) // 2
            for y in range(hh):
                self.put(top + y, left, " " * ww, curses.A_REVERSE, ww)
            self.put(top, left, "+" + "-" * (ww - 2) + "+")
            if self.popup == "upscale":
                self.put(top + 1, left + 2, "生成完成，是否放大？", self.accent, ww - 4)
                [self.put(top + 2 + i, left + 2, line, 0, ww - 4) for i, line in enumerate(path_lines)]
                self.put(top + 3 + extra, left + 2, "放大模型 4x-UltraSharp，输出同目录 -Nx.png", 0, ww - 4)
                self.put(top + 5 + extra, left + 2, "y 放大 4 倍    n 不放大    o 其他倍数",
                         curses.A_REVERSE | curses.A_BOLD, ww - 4)
            elif self.popup == "upscale_factor":
                self.put(top + 1, left + 2, "输入放大倍数（只支持 2 / 4 / 8 / 16）", self.accent, ww - 4)
                [self.put(top + 2 + i, left + 2, line, 0, ww - 4) for i, line in enumerate(path_lines)]
                self.put(top + 4 + extra, left + 2, "倍数 > " + self.factor_buf + "_",
                         curses.A_REVERSE | curses.A_BOLD, ww - 4)
                if self.factor_error:
                    self.put(top + 5 + extra, left + 2, self.factor_error, curses.A_BOLD, ww - 4)
                self.put(top + 6 + extra, left + 2, "回车确认    Esc 返回", 0, ww - 4)
            else:
                f = self.pending_factor
                self.put(top + 1, left + 2, "确认放大 %d 倍？" % f, self.accent, ww - 4)
                [self.put(top + 2 + i, left + 2, line, 0, ww - 4) for i, line in enumerate(path_lines)]
                self.put(top + 3 + extra, left + 2, "后果：重复放大，细节是模型编造的、会变假；", 0, ww - 4)
                self.put(top + 4 + extra, left + 2, "输出 %dx%d，文件体积和耗时大增（约 %d 倍像素）；"
                         % (self.w * f, self.h * f, f * f), 0, ww - 4)
                self.put(top + 5 + extra, left + 2, "内存占用很高，虚拟机里可能失败，NAS 上更稳妥。", 0, ww - 4)
                self.put(top + 7 + extra, left + 2, "y 确认放大    n 取消",
                         curses.A_REVERSE | curses.A_BOLD, ww - 4)
            self.put(top + hh - 1, left, "+" + "-" * (ww - 2) + "+")
            return
        ww = min(70, w - 4)
        hh = len(KEYS) + 6
        top = 3  # anchored top so inline thumbnail stays visible below popup
        left = (w - ww) // 2
        for y in range(hh):
            self.put(top + y, left, " " * ww, curses.A_REVERSE, ww)
        self.put(top, left, "+" + "-" * (ww - 2) + "+")
        self.put(top + 1, left + 2, "选择图像模型  /model", self.accent, ww - 4)
        for i, key in enumerate(KEYS):
            mark = "> " if i == self.pick else "  "
            current = " [当前]" if key == self.tier else ""
            attr = curses.A_REVERSE | curses.A_BOLD if i == self.pick else 0
            label = ui_text.fit_segments([mark + str(i + 1) + " " + self.name(key), MODELS[key][1] + current], ww - 4)
            self.put(top + 2 + i, left + 2, pad(ui_text.clip_ellipsis(label, ww - 4), ww - 4), attr, ww - 4)
        self.put(top + 2 + len(KEYS), left + 2, "↑↓ 选择  回车切换  Esc 取消", 0, ww - 4)
        self.put(top + 3 + len(KEYS), left + 2, "切换只改档位和默认步数，不加载模型。", 0, ww - 4)
        self.put(top + hh - 1, left, "+" + "-" * (ww - 2) + "+")

    def switch(self, tier):
        self.popup = None
        if not self.preview:
            error = model_error(tier)
            if error:
                self.message = error + "；切换已阻止。"
                return
        if tier == self.tier:
            self.message = "已在使用 " + self.name()
            return
        old = self.tier
        self.tier = tier
        self.steps = MODELS[tier][2]
        self.cfg = None
        self.note("已切换：" + self.name(old) + " -> " + self.name()
                  + " | 步数重置为 " + str(self.steps))

    def begin(self, prompt):
        if not self.preview:
            error = model_error(self.tier)
            if error:
                self.message = error + "；生成已阻止。"
                return
        self.buf = ""
        self.cursor = 0
        if self.gen is not None or self.pending is not None:
            self.message = "正在生成，先 /cancel 或等完成。"
            return
        self.last_prompt = prompt
        self.transcript.append(("你", prompt))
        self.scroll = 0
        if self.preview:
            if self.translate_on and prompt_translate and prompt_translate.has_cjk(prompt):
                self.transcript.append(("系统", "[模拟] 中文 prompt 将自动译英后生成（预览不跑翻译模型）"))
            out = str(storage.path("images") / (self.tier + "-preview.png"))
            self.transcript.append(("AI [模拟]", "模拟生成完成（未运行真实模型）：\n" + out))
            self.record(prompt, out, 0.0, preview=True)
            self.last_result = ("success", out)
            self.message = "预览生成完成 | " + out
            self.after_success(out)
            return
        skill = None
        if skillmod is not None and compiler is not None:
            hits = (skillmod.resolve(prompt, self.skill_name, target="image", model=self.tier)
                    if self.skill_name else [])  # only explicit skill rewrites
            skill = hits[0] if hits else None
        if skill is not None:
            self.pending = prompt
            self.trans_started = time.monotonic()
            self.trans_procs = []
            self.state = "TRANSLATING"
            self._pre_compile = (self.steps, self.w, self.h,
                                 self.strength, self.negative, self.cfg)
            notice = compiler_ux.compiling_notice(
                skill["name"], available=compiler.model_available())
            self.note(notice)
            self.message = notice
            threading.Thread(target=self._compile_worker,
                             args=(prompt, skill), daemon=True).start()
            return
        need = self.translate_on and prompt_translate is not None and (
            prompt_translate.has_cjk(prompt)
            or prompt_translate.has_cjk(self.negative))
        if need:
            self.pending = prompt
            self.trans_started = time.monotonic()
            self.trans_procs = []
            self.state = "TRANSLATING"
            self.message = "翻译中…中文 prompt 译英（离线）| /cancel 取消"
            threading.Thread(target=self._translate_worker,
                             args=(prompt, self.negative), daemon=True).start()
            return
        self.start_generation(prompt, prompt, self.negative)

    def _translate_worker(self, prompt, negative):
        """后台线程：译 prompt 与负面词，失败用原文。结果进队列。"""
        out_prompt, out_negative, notes = prompt, negative, []
        for src, is_neg in ((prompt, False), (negative, True)):
            if not src or not prompt_translate.has_cjk(src):
                continue
            label = "负面提示词" if is_neg else "prompt"
            if src in self.trans_cache:
                translated = self.trans_cache[src]
            else:
                try:
                    translated = prompt_translate.translate(
                        src, negative=is_neg, proc_holder=self.trans_procs)
                    self.trans_cache[src] = translated
                except Exception as exc:
                    notes.append("翻译失败（%s）：%s。将用原文继续生成。"
                                 % (label, exc))
                    continue
            notes.append("%s 译文：%s" % (label, translated))
            if is_neg:
                out_negative = translated
            else:
                out_prompt = translated
        self.trans_queue.put((prompt, out_prompt, out_negative, notes))

    def _compile_worker(self, prompt, skill):
        try:
            compiled = compiler.compile_instruction(
                "image", prompt, skill, proc_holder=self.trans_procs,
                model=self.tier)
            notes = [compiler.describe(compiled)]
            # Chinese translation is preview-only; y sends English alone.
            translation = (compiler.translate_preview(compiled["prompt"])
                           if compiled["prompt"] != prompt else None)
            if compiled.get("steps"):
                self.steps = compiled["steps"]
            if compiled.get("cfg"):
                self.cfg = float(compiled["cfg"])
            if compiled.get("width") and compiled.get("height"):
                self.w, self.h = compiled["width"], compiled["height"]
            if skill.get("params", {}).get("strength") is not None:
                self.strength = skill["params"]["strength"]
            self.trans_queue.put((prompt, compiled["prompt"],
                                  compiled.get("negative") or self.negative,
                                  notes, {"compiled": True,
                                          "translation": translation}))
        except Exception as exc:
            self.trans_queue.put((prompt, prompt, self.negative,
                                  ["编译失败：%s。将用原文继续。" % exc],
                                  {"compiled": False}))

    def _edited_preview_worker(self, pend, edited):
        translation = (compiler.translate_preview(edited)
                       if compiler is not None else None)
        self.trans_queue.put((pend["original"], edited, pend["negative"],
                              [], {"compiled": True, "edited": True,
                                   "translation": translation,
                                   "pre": pend.get("pre")}))

    def check_translate(self):
        if self.pending is None:
            return
        try:
            item = self.trans_queue.get_nowait()
        except queue.Empty:
            return
        original, prompt, negative, notes = item[:4]
        meta = item[4] if len(item) > 4 else None
        self.pending = None
        self.state = "READY"
        for n in notes:
            self.note(n)
        edited = bool(meta and meta.get("edited"))
        if (meta and meta.get("compiled") and compiler is not None
                and (compiler.load_settings()["preview"] or edited)
                and (prompt != original or edited)):
            self.pending_compiled = {
                "original": original, "prompt": prompt,
                "negative": negative,
                "translation": meta.get("translation"),
                "pre": (meta.get("pre") if edited
                        else getattr(self, "_pre_compile", None))}
            self.note(compiler_ux.preview_notice(
                prompt, translation=meta.get("translation"),
                edited=edited))
            self.message = "重编预览：y 生成 | n 原指令 | c 修改"
            return
        self.start_generation(original, prompt, negative)

    def compiled_choice(self, choice):
        """y generate compiled / n original / c edit in input box."""
        pend = self.pending_compiled
        if not pend:
            return False
        action, prompt, negative = compiler_ux.resolve(
            choice, pend["original"], pend["prompt"], pend["negative"],
            original_negative=pend["pre"][4] if pend.get("pre") else None)
        if action == "invalid":
            self.message = "重编预览：y 生成 | n 原指令 | c 修改"
            return True
        self.pending_compiled = None
        if action == "edit":
            self.editing_compiled = pend
            self.buf = prompt
            self.cursor = len(self.buf)
            self.note(compiler_ux.edit_notice())
            self.message = "修改后按 Enter 显示修改后预览（英文+中文翻译），再选 y/n/c"
            return True
        if choice == "n" and pend.get("pre"):
            pre = pend["pre"]
            (self.steps, self.w, self.h,
             self.strength, self.negative) = pre[:5]
            self.cfg = pre[5] if len(pre) > 5 else None
            self.note("不接受重编，使用原指令生成。")
        self.start_generation(pend["original"], prompt, negative)
        return True

    def start_generation(self, original, prompt, negative):
        try:
            self.gen = Generator(self.tier, prompt, self.w, self.h,
                                 self.steps, self.seed, negative,
                                 env=build_env(self.seed, negative, init_img=self.init_img, strength=self.strength, cfg=self.cfg))
        except Exception as exc:
            self.note("启动失败：" + str(exc))
            return
        self.gen_kind = "image"
        self.gen_prompt = original
        self.gen_translated = prompt if prompt != original else ""
        self.gen_started = time.monotonic()
        self.eta_deadline = None
        self.eta_rate = None
        self.eta_units_left = 0
        self.eta_updated = None
        self.step_marks = {}
        self.progress = "加载模型"
        self.cancelling = False
        self.load_counter = None
        self.sampling_started = False
        self.last_line = ""
        self.tail_lines = []
        self.log_path = ""
        self.state = "GENERATING"
        self.message = "生成中 | /cancel 取消"

    def preview_image(self, path):
        msg = show_image_preview(self.s, path, preview=self.preview)
        self.request_graphics_clear()
        if msg:
            self.note(msg)
        self.scroll = 0

    def add_thumb(self, path):
        """Embed result thumbnail in the dialog flow (no fullscreen break)."""
        self.last_image = str(path)
        self.transcript.append(("图片", str(path)))
        self.scroll = 0

    def after_success(self, out_path):
        self.add_thumb(out_path)
        if self.upscale_mode == "on":
            self.begin_upscale(out_path)
        elif self.upscale_mode == "ask":
            self.ask_path = out_path
            self.popup = "upscale"
            self.factor_buf = ""
            self.factor_error = ""
            self.message = "生成完成，是否放大？y 4倍 / n 不放大 / o 其他倍数"

    def begin_upscale(self, source, factor=4):
        self.popup = None
        if self.preview:
            out = (source[:-4] if source.endswith(".png") else source) + "-%dx.png" % factor
            self.transcript.append(("AI [模拟]", "模拟放大 %d 倍完成（未运行真实模型）：\n%s" % (factor, out)))
            self.record("[upscale %dx] " % factor + source, out, 0.0, preview=True)
            self.last_result = ("success", out)
            self.message = "预览放大完成 | " + out
            self.add_thumb(out)
            return
        out = (source[:-4] if source.endswith(".png") else source) + "-%dx.png" % factor
        cmd = port.upscale_command(source,out,factor)
        try:
            self.gen = Generator(self.tier, "", self.w, self.h, self.steps,
                                 self.seed, self.negative, cmd=cmd,
                                 env=build_env(None, None))
        except Exception as exc:
            self.note("放大启动失败：" + str(exc))
            return
        self.gen_kind = "upscale"
        self.gen_source = source
        self.gen_prompt = "[upscale %dx] " % factor + source
        self.gen_started = time.monotonic()
        self.eta_deadline = None
        self.eta_rate = None
        self.eta_units_left = 0
        self.eta_updated = None
        self.step_marks = {}
        self.progress = "加载放大模型"
        self.cancelling = False
        self.load_counter = None
        self.last_line = ""
        self.tail_lines = []
        self.log_path = ""
        self.state = "UPSCALING"
        self.message = "放大 %d 倍中 | /cancel 取消" % factor

    def write_result(self):
        try:
            hist = storage.path("images")
            hist.mkdir(parents=True, exist_ok=True)
            port.atomic_text(hist / ".last-result.json",json.dumps(
                dict(status=self.last_result[0],path=self.last_result[1]),
                ensure_ascii=False))
        except OSError:
            pass

    def record(self, prompt, out_path, seconds, preview=False, failed=False):
        entry = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), tier=self.tier,
                     model=self.name(), prompt=prompt, negative=self.negative,
                     width=self.w, height=self.h, steps=self.steps,
                     seed=self.seed, output=out_path, seconds=round(seconds, 1),
                     preview=preview, failed=failed, log=self.log_path,
                     translated=getattr(self, "gen_translated", ""))
        try:
            hist = storage.path("images") / "history.jsonl"
            hist.parent.mkdir(parents=True, exist_ok=True)
            with hist.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.note("历史记录写入失败：" + str(exc))

    def clear_progress(self):
        self.progress = ""
        self.cancelling = False
        self.load_counter = None
        self.sampling_started = False
        self.eta_deadline = None
        self.eta_rate = None
        self.eta_units_left = 0
        self.eta_updated = None
        self.step_marks = {}
        self._frame_sig = None

    def progress_line(self, w):
        """The ONE progress line: compact enough that 201/219 is never cut."""
        if self.cancelling:
            return "正在取消…"
        verb = "放大中" if self.gen_kind == "upscale" else "生成中"
        core = self.progress or "加载模型"
        eta = self.eta_text()
        elapsed = fmt_dur(int(time.monotonic() - self.gen_started)) if self.gen_started else "0:00"
        for text in ("%s… 已用 %s | %s%s | /cancel 取消" % (verb, elapsed, core, eta),
                     "%s%s | /cancel" % (core, eta),
                     "%s%s" % (core, eta)):
            if width(text) <= max(10, w - 2):
                return text
        return clip("%s%s" % (core, eta), max(10, w - 2))

    def eta_text(self):
        # 加载阶段不显示预计剩余，改显示加载进度计数；无计数只显示阶段名。
        if self.progress.startswith("加载"):
            if self.load_counter:
                return " %d/%d" % self.load_counter
            return ""
        if self.eta_deadline is None:
            return " | 预计剩余 估算中"
        now = time.monotonic()
        remain = self.eta_deadline - now
        if remain <= 0:
            # ETA 到期但任务未完：按每单位耗时顺延重新估算，不停在 0；
            # 长时间无进度更新则放弃旧估算，显示估算中。
            stale = self.eta_updated is None or \
                now - self.eta_updated > max(600.0, 5 * (self.eta_rate or 0))
            if self.eta_rate and self.eta_units_left and not stale:
                self.eta_deadline = now + self.eta_rate
                remain = self.eta_rate
            else:
                self.eta_deadline = None
                return " | 预计剩余 估算中"
        return " | 预计剩余 %s" % fmt_dur(remain)

    def update_eta(self, payload, stage=None):
        # 加载阶段不显示预计剩余：清掉旧 ETA，eta_text 改显示加载进度计数，
        # 直到采样/解码/放大进度给出真实速率。
        if stage and stage.startswith("加载"):
            self.eta_deadline = None
            self.eta_rate = None
            self.eta_units_left = 0
            self.eta_updated = None
            return
        if stage:
            self.load_counter = None
        eta, spi, cur, total = parse_eta(payload)
        now = time.monotonic()
        if eta is not None and eta > 0:
            self.eta_deadline = now + eta
            self.eta_updated = now
            if spi:
                self.eta_rate = spi
            if cur is not None and total and cur < total:
                self.eta_units_left = total - cur
                if not spi and self.eta_units_left:
                    self.eta_rate = eta / self.eta_units_left
            return
        if cur is not None and total and 0 < total < 100:
            self.step_marks.setdefault(cur, now)
            if spi and cur < total:
                self.eta_rate = spi
                self.eta_units_left = total - cur
                self.eta_deadline = now + spi * (total - cur)
                self.eta_updated = now
            elif cur >= 2 and 1 in self.step_marks and cur < total:
                per = (now - self.step_marks[1]) / max(1, cur - 1)
                self.eta_rate = per
                self.eta_units_left = total - cur
                self.eta_deadline = now + per * (total - cur)
                self.eta_updated = now

    def parse_stage(self, payload):
        payload = strip_ansi(payload)
        low = payload.lower()
        if "upscal" in low or "esrgan" in low:
            m = re.search(r"(\d+)\s*/\s*(\d+)", payload)
            if m:
                return "放大中 %s/%s" % (m.group(1), m.group(2))
            return "放大中"
        m = re.search(r"(\d+)\s*/\s*(\d+)", payload)
        if "executing" in low:
            return "准备中"
        if "waiting" in low:
            return "排队等待"
        if "downloading" in low:
            return "下载模型"
        if "sampling started" in low:
            self.sampling_started = True
            self.load_counter = None
            return "采样 0/%d" % self.steps
        if "loading tensors completed" in low or "encode_prompt completed" in low:
            self.load_counter = None
            if getattr(self, "sampling_started", False):
                return "采样 0/%d" % self.steps
            return "准备中"
        if "host memory precheck" in low or "trying allocation" in low:
            if getattr(self, "sampling_started", False):
                self.load_counter = None
                return "采样 0/%d" % self.steps
            return None
        if any(k in low for k in ("loading", "load model", "tensor", "weights")) \
                or re.search(r"\bload(ing|ed)?\b", low):
            if m:
                self.load_counter = (int(m.group(1)), int(m.group(2)))
            return "加载模型"
        if any(k in low for k in ("condition", "clip", "text encoder", "encoding prompt", "encode_prompt", "tokeniz")):
            return "文本编码"
        if "sampling" in low and "complet" not in low:
            if m and int(m.group(2)) < 100:
                return "采样 %s/%s" % (m.group(1), m.group(2))
            return "采样 0/%d" % self.steps
        if any(k in low for k in ("vae", "decoding", "decode")):
            return "VAE 解码"
        if any(k in low for k in ("save", "saving", "write image", "output")):
            return "保存图片"
        if m:
            cur, total = int(m.group(1)), int(m.group(2))
            if total >= 100:
                if cur >= total:
                    self.load_counter = None
                    if getattr(self, "sampling_started", False):
                        return "采样 0/%d" % self.steps
                    return "准备中"
                self.load_counter = (cur, total)
                return "加载模型"
            return "采样 %d/%d" % (cur, total) if total == self.steps else "采样分段 %d/%d" % (cur, total)
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", payload)
        if pct:
            return "生成中 " + pct.group(1) + "%"
        return None

    def poll_degradations(self):
        try:
            import resident_watchdog, json as _json
            path = resident_watchdog.degradation_path(resident_watchdog.localai_dir())
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            if len(lines) > self._degrad_seen:
                last = _json.loads(lines[-1])
                self.degradation_notice = "常驻降级 %s: %s（已记录）" % (last.get("service",""), last.get("reason",""))
                self._degrad_seen = len(lines)
        except Exception:
            pass

    def check_gen(self):
        self.poll_degradations()
        if self.gen is None:
            return
        while True:
            try:
                kind, payload = self.gen.events.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                text = payload.strip()
                if text.startswith("LOG: "):
                    self.log_path = text[5:].strip()
                elif text and not text.startswith(("Tier: ", "DONE: ", "FAILED ", "UPSCALED: ")):
                    clean = clip(strip_ansi(text), 200)
                    if not self.tail_lines or self.tail_lines[-1] != clean:
                        self.tail_lines.append(clean)
                        self.tail_lines = self.tail_lines[-8:]
                if not self.cancelling:
                    stage = self.parse_stage(payload)
                    self.update_eta(payload, stage)
                    if stage:
                        self.progress = stage
                elif text:
                    self.last_line = clip(text, 120)
            elif kind == "error":
                self.clear_progress()
                self.note(("放大失败：" if self.gen_kind == "upscale" else "生成失败：") + payload)
                self.last_result = ("failed", self.log_path)
                self.gen = None
                self.state = "READY"
                break
            elif kind == "done":
                rc, out_path = payload
                seconds = time.monotonic() - self.gen_started
                prompt = self.gen_prompt
                kind_done = self.gen_kind
                detail_progress = self.progress
                self.clear_progress()
                self.gen = None
                self.state = "READY"
                verb = "放大" if kind_done == "upscale" else "生成"
                if rc == 0 and out_path:
                    self.transcript.append(("AI", "%s完成（%.0fs）：\n%s" % (verb, seconds, out_path)))
                    self.record(prompt, out_path, seconds)
                    self.last_result = ("success", out_path)
                    self.message = verb + "完成 | " + out_path
                    self.scroll = 0
                    if kind_done == "image":
                        self.after_success(out_path)
                    elif kind_done == "upscale":
                        self.add_thumb(out_path)
                elif rc in (-15, 143):
                    self.note(verb + "已取消。")
                    if kind_done == "image":
                        self.last_result = ("cancelled", "")
                else:
                    detail = "\n".join(self.tail_lines[-5:]) or self.last_line or detail_progress
                    msg = "%s失败（退出码 %s）。真实错误输出：\n%s" % (verb, rc, detail)
                    if self.log_path:
                        msg += "\n完整日志：" + self.log_path
                    self.note(msg)
                    self.record(prompt, "", seconds, failed=True)
                    self.last_result = ("failed", self.log_path)
                self.scroll = 0
                break

    def cancel(self):
        if self.pending is not None:
            for proc in self.trans_procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self.pending = None
            self.state = "READY"
            self.note("翻译已取消，未开始生成。")
            return
        if self.gen is None:
            self.message = "当前没有正在生成/放大的任务。"
            return
        self.cancelling = True
        self.progress = ""
        self.load_counter = None
        self.eta_deadline = None
        self.gen.cancel()
        self.message = "正在取消…"
        self.request_graphics_clear()  # erase any progress residue


    # ---------- history list / detail ----------
    def history_entries(self, limit=None):
        hist = storage.path("images") / "history.jsonl"
        if not hist.is_file():
            return []
        rows = []
        try:
            for line in hist.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("preview"):
                    continue  # simulated preview runs are not user history
                rows.append(e)
        except OSError:
            return []
        return (rows if limit is None else rows[-limit:])[::-1]  # newest first, all records

    def history_title(self, e):
        prompt = str(e.get("prompt", ""))
        m = re.match(r"\[upscale (\d+)x\] (.*)", prompt)
        if m:
            action, short = "放大", "%s倍 %s" % (m.group(1), pathlib.Path(m.group(2)).name)
        else:
            action, short = "生成", prompt
        short = clip(short.replace("\n", " "), 60)
        title = short if action == "生成" else "放大 " + short
        if e.get("failed"):
            title += "（失败）"
        return title

    def history_detail(self, e):
        prompt = str(e.get("prompt", ""))
        m = re.match(r"\[upscale (\d+)x\] (.*)", prompt)
        status = "失败" if e.get("failed") else "成功"
        meta = "%s | %s | 状态 %s" % (e.get("time", ""), e.get("model", e.get("tier", "")), status)
        if e.get("width"):
            meta += " | %dx%d 步数 %s seed %s" % (e.get("width", 0), e.get("height", 0),
                                                  e.get("steps", ""), e.get("seed", ""))
        if e.get("seconds"):
            meta += " | 耗时 %.0fs" % e["seconds"]
        lines = [("系统", meta)]
        if m:
            lines.append(("你", "放大 %s 倍：%s" % (m.group(1), m.group(2))))
        else:
            lines.append(("你", prompt))
            if e.get("translated") and e["translated"] != prompt:
                lines.append(("系统", "译文：" + str(e["translated"])))
            if e.get("negative"):
                lines.append(("系统", "负面提示词：" + str(e["negative"])))
        if e.get("failed"):
            lines.append(("AI", "失败，无输出。日志：" + str(e.get("log", "") or "（无）")))
        else:
            lines.append(("AI", "结果：" + str(e.get("output", ""))))
        return lines

    def open_history(self, mode="view"):
        self.hist_items = self.history_entries()
        self.hist_pick = 0
        self.hist_scroll = 0
        self.hist_mode = mode
        if not self.hist_items:
            self.note("暂无历史记录。")
            return
        self.popup = "history"
        self.message = ("选择要继续的记录：↑↓ 选择 回车继续 Esc 返回" if mode == "resume"
                        else "历史记录 %d 条：↑↓ 选择 回车查看 r 继续对话 Esc 返回" % len(self.hist_items))

    def resume_history(self, e):
        self.popup = None
        self.request_graphics_clear()
        prompt = str(e.get("prompt", ""))
        m = re.match(r"\[upscale (\d+)x\] (.*)", prompt)
        # Show the full historical record read-only in the transcript;
        # never refill the input box (new input must not edit history).
        self.transcript.extend(self.history_detail(e))
        if not e.get("failed") and e.get("output"):
            self.add_thumb(str(e["output"]))
        self.buf = ""
        self.cursor = 0
        self.scroll = 0
        if m:
            self.note("已继续放大记录（%s 倍，历史只读）。这是图像界面：输入新 prompt 生成；放大请用菜单 12 号放大界面 /resume。" % m.group(1))
            self.message = "已继续历史记录（只读），输入新 prompt"
            return
        if e.get("tier") in MODELS:
            self.tier = e["tier"]
        if e.get("width"): self.w = int(e["width"])
        if e.get("height"): self.h = int(e["height"])
        if e.get("steps"): self.steps = int(e["steps"])
        self.seed = int(e.get("seed", -1))
        if e.get("negative"): self.negative = str(e["negative"])
        self.last_prompt = prompt
        self.note("已载入参数：%s | %dx%d 步数 %d seed %s。历史记录只读，输入新 prompt 继续生成。"
                  % (self.name(), self.w, self.h, self.steps, "随机" if self.seed < 0 else self.seed))
        self.message = "已继续历史记录（只读），输入新 prompt"

    def draw_history_popup(self, h, w):
        ww = min(84, w - 4)
        if self.popup == "history":
            hh = min(h - 4, len(self.hist_items) + 5)
            hh = max(hh, 7)
            top, left = 3, (w - ww) // 2
            for y in range(hh):
                self.put(top + y, left, " " * ww, curses.A_REVERSE, ww)
            self.put(top, left, "+" + "-" * (ww - 2) + "+")
            self.put(top + 1, left + 2, "历史记录（只读，共 %d 条）  %d/%d" % (len(self.hist_items), self.hist_pick + 1, len(self.hist_items)),
                     self.accent, ww - 4)
            room = hh - 5
            start = min(max(0, self.hist_pick - room + 1), max(0, len(self.hist_items) - room))
            for i in range(start, min(len(self.hist_items), start + room)):
                mark = "> " if i == self.hist_pick else "  "
                attr = curses.A_REVERSE | curses.A_BOLD if i == self.hist_pick else 0
                label = mark + self.history_title(self.hist_items[i])
                self.put(top + 2 + i - start, left + 2, pad(label, ww - 4), attr, ww - 4)
            self.put(top + hh - 2, left + 2,
                     "↑↓ 选择  回车/r 继续对话  Esc 返回" if self.hist_mode == "resume"
                     else "↑↓ 选择  回车查看内容  r 继续对话  Esc 返回", 0, ww - 4)
            self.put(top + hh - 1, left, "+" + "-" * (ww - 2) + "+")
        else:  # history_detail
            e = self.hist_items[self.hist_pick]
            hh = min(h - 4, 24)
            hh = max(hh, 9)
            top, left = 3, (w - ww) // 2
            for y in range(hh):
                self.put(top + y, left, " " * ww, curses.A_REVERSE, ww)
            self.put(top, left, "+" + "-" * (ww - 2) + "+")
            self.put(top + 1, left + 2, self.history_title(e), self.accent, ww - 4)
            lines = []
            for role, text in self.history_detail(e):
                for line in wrapped(role + " > " + text, ww - 6):
                    lines.append((line, self.accent if role == "你" else
                                  curses.A_DIM if role == "系统" else 0))
                lines.append(("", 0))
            room = hh - 5
            self.hist_scroll = min(self.hist_scroll, max(0, len(lines) - room))
            for i, (line, attr) in enumerate(lines[self.hist_scroll:self.hist_scroll + room]):
                self.put(top + 2 + i, left + 2, line, attr, ww - 4)
            self.put(top + hh - 2, left + 2, "PgUp/PgDn 滚动  r 继续对话  Esc 返回列表（只读）", 0, ww - 4)
            self.put(top + hh - 1, left, "+" + "-" * (ww - 2) + "+")

    def history_keypress(self, k):
        if self.popup == "history":
            if k == curses.KEY_UP:
                self.hist_pick = (self.hist_pick - 1) % len(self.hist_items)
            elif k == curses.KEY_DOWN:
                self.hist_pick = (self.hist_pick + 1) % len(self.hist_items)
            elif k in ("\n", "\r", curses.KEY_ENTER):
                if self.hist_mode == "resume":
                    self.resume_history(self.hist_items[self.hist_pick])
                else:
                    self.popup = "history_detail"
                    self.hist_scroll = 0
                    self.message = "r 继续对话 | Esc 返回历史列表"
            elif isinstance(k, str) and k.lower() == "r":
                self.resume_history(self.hist_items[self.hist_pick])
            elif k == "\x1b":
                self.popup = None
                self.message = "已返回。"
            return True
        if self.popup == "history_detail":
            page = max(1, self.s.getmaxyx()[0] - 10)
            if k == "\x1b":
                self.popup = "history"
                self.message = "历史记录 %d 条：↑↓ 选择 回车查看 r 继续对话 Esc 返回" % len(self.hist_items)
            elif isinstance(k, str) and k.lower() == "r":
                self.resume_history(self.hist_items[self.hist_pick])
            elif k == curses.KEY_PPAGE:
                self.hist_scroll = max(0, self.hist_scroll - page)
            elif k == curses.KEY_NPAGE:
                self.hist_scroll += page
            elif k == curses.KEY_UP:
                self.hist_scroll = max(0, self.hist_scroll - 1)
            elif k == curses.KEY_DOWN:
                self.hist_scroll += 1
            return True
        return False

    def command(self, text):
        text = text.strip()
        op, _, arg = text.partition(" ")
        op = op.lower()
        arg = arg.strip()
        if op == "/help":
            self.note(HELP)
        elif op in ("/back", "/quit"):
            if self.gen is not None:
                self.gen.cancel()
            self.exit_code = 0 if op == "/back" else 10
        elif op == "/cancel":
            self.cancel()
        elif op in ("/model", "/mode"):
            if not arg:
                self.popup = "mode"
                self.pick = KEYS.index(self.tier)
            elif arg.lower() in MODELS:
                self.switch(arg.lower())
            else:
                self.message = "用法：/model " + "|".join(KEYS)
        elif op == "/size":
            m = re.fullmatch(r"(\d+)\s*[xX×]\s*(\d+)", arg)
            if not m:
                self.message = "用法：/size 宽x高，如 /size 1024x1024"
                return
            w, h = int(m.group(1)), int(m.group(2))
            if not (64 <= w <= 4096 and 64 <= h <= 4096):
                self.message = "尺寸范围 64–4096。"
                return
            self.w, self.h = w, h
            msg = "尺寸已设为 %dx%d（下次生成生效）" % (w, h)
            if w < 384 or h < 384:
                msg += "\n警告：尺寸过小构图会崩，建议 ≥384"
            if w > 1536 or h > 1536:
                msg += "\n警告：超出训练分辨率构图易崩，建议 1024 生成后放大"
            self.note(msg)
        elif op == "/steps":
            try:
                n = int(arg)
            except ValueError:
                n = 0
            if not 1 <= n <= 200:
                self.message = "用法：/steps 1–200"
                return
            self.steps = n
            self.note("步数已设为 %d（下次生成生效）" % n)
        elif op == "/seed":
            try:
                n = int(arg)
            except ValueError:
                self.message = "用法：/seed 整数（-1 随机）"
                return
            self.seed = n
            self.note("seed 已设为 " + ("随机" if n < 0 else str(n)))
        elif op == "/negative":
            if arg == "-":
                self.negative = ""
            elif arg:
                self.negative = arg
            self.note("负面提示词：" + (self.negative or "（无）"))
        elif op in ("/init", "/img2img"):
            try:
                path, strength = file_input.parse_init_image(arg)
            except ValueError as exc:
                self.message = str(exc); return
            self.init_img = str(path) if path else ""
            if strength is not None: self.strength = strength
            self.note("img2img 输入图：" + (self.init_img + " | 强度 %.2f" % self.strength if self.init_img else "（无，文生图）"))
        elif op == "/strength":
            try: v = float(arg)
            except ValueError: v = -1
            if not 0 <= v <= 1:
                self.message = "用法：/strength 0-1（0 保留原图，1 完全重绘）"; return
            self.strength = v
            self.note("img2img 强度 %.2f" % v)
        elif op == "/upscale":
            if arg.lower() in ("ask", "on", "off"):
                self.upscale_mode = arg.lower()
            elif not arg:
                order = ["ask", "on", "off"]
                self.upscale_mode = order[(order.index(self.upscale_mode) + 1) % 3]
            else:
                self.message = "用法：/upscale ask|on|off"
                return
            self.note("生成后放大：" + {"ask": "询问（y/n）", "on": "自动放大",
                                        "off": "不放大"}[self.upscale_mode])
        elif op in ("/skill", "/skills"):
            if skillmod is None:
                self.message = "skills 模块不可用"
            elif not arg or op == "/skills":
                allsk = skillmod.for_model(skillmod.enabled_skills(), self.tier)
                img = [n for n in sorted(allsk) if "image" in allsk[n].get("types", ["text"])]
                self.note("图像 skills：" + (", ".join(img) or "无")
                          + "\n用法 /skill 名称 选择，/skill - 清除；当前："
                          + (self.skill_name or "无（未选 skill，不改写）"))
            elif arg == "-":
                self.skill_name = ""
                self.note("已清除 skill（未选 skill，不改写）")
            elif arg in skillmod.for_model(skillmod.enabled_skills(), self.tier) and "image" in skillmod.enabled_skills()[arg].get("types", ["text"]):
                self.skill_name = arg
                self.note(compiler_ux.skill_selected_notice(
                    arg, available=compiler.model_available())
                    if compiler is not None and compiler_ux is not None
                    else "已选 skill：" + arg)
            else:
                self.message = "没有这个图像 skill：" + arg
        elif op == "/compile":
            if compiler is None:
                self.message = "编译器模块不可用"
            elif arg.lower() in ("preview on", "preview off"):
                settings = compiler.load_settings()
                settings["preview"] = arg.lower().endswith("on")
                compiler.save_settings(settings)
                self.note("编译预览确认：" + ("开" if settings["preview"] else "关"))
            else:
                st = compiler.load_settings()
                self.note("指令编译器：模型" + ("就绪" if compiler.model_available() else "未下载（模板直拼）")
                          + " | 预览确认" + ("开" if st["preview"] else "关")
                          + " | /compile preview on|off")
        elif op == "/go":
            if not self.compiled_choice("y"):
                self.message = "没有待确认的重编预览"
        elif op == "/translate":
            if arg.lower() in ("on", "off"):
                self.translate_on = arg.lower() == "on"
            elif not arg:
                self.translate_on = not self.translate_on
            else:
                self.message = "用法：/translate on|off"
                return
            self.note("中文 prompt 自动译英：" + ("开（离线翻译）" if self.translate_on else "关"))
        elif op in ("/view", "/preview"):
            target = arg or self.last_image or \
                (self.last_result[1] if self.last_result[0] == "success" else "")
            if not target:
                self.message = "用法：/view [图片路径]（无参数放大查看最新一张）"
            else:
                self.preview_image(target)
        elif op == "/history":
            self.open_history()
        elif op == "/resume":
            self.open_history("resume")
        elif op == "/new":
            if self.gen is not None or self.pending is not None:
                self.message = "生成/翻译中不能开始新对话，先 /cancel 或等完成。"
                return
            self.transcript = []
            self.request_graphics_clear()
            self.buf = ""
            self.cursor = 0
            self.scroll = 0
            self.popup = None
            self.w = 1024
            self.h = 1024
            self.steps = MODELS[self.tier][2]
            self.seed = -1
            self.negative = DEFAULT_NEGATIVE
            self.init_img = ""
            self.strength = 0.75
            self.cfg = None
            self.upscale_mode = "ask"
            self.translate_on = True
            self.skill_name = ""
            self.pending_compiled = None
            self.editing_compiled = None
            self.last_prompt = ""
            self.last_image = ""
            self.last_result = ("none", "")
            self.ask_path = ""
            self.note("已开始新对话：上下文已清空，参数重置默认（1024x1024、步数 %d、seed 随机、放大询问、译英开；模型档位保留）。历史记录保留，/history 查看。" % self.steps)
        elif op == "/clear":
            self.transcript = []
            self.request_graphics_clear()
            self.note("对话区已清空（历史文件保留，/history 查看）。")
        elif op == "/status":
            from cpu_backend import image_status
            self.note(image_status(self.log_path))
            self.note("模型：" + self.name() + "（" + self.tier + "）| " + self.state
                      + " | %dx%d | 步数 %d | seed %s | 放大 %s\n负面提示词：%s\n输出目录：%s"
                      % (self.w, self.h, self.steps,
                         "随机" if self.seed < 0 else self.seed,
                         self.upscale_mode + " | 译英 " + ("开" if self.translate_on else "关"),
                         self.negative or "（无）", storage.path("images")))
            if self.init_img: self.note("img2img 输入图：" + self.init_img + " | 强度 %.2f" % self.strength)
        elif op == "/retry":
            if self.last_prompt:
                self.begin(self.last_prompt)
            else:
                self.message = "没有上一条 prompt。"
        else:
            self.message = "未知命令，输入 /help。"

    def complete(self):
        if not self.buf.startswith("/"):
            return
        hits = [c for c in COMMANDS if c.startswith(self.buf.split(" ")[0])]
        if len(hits) == 1:
            self.buf = hits[0] + " "
            self.cursor = len(self.buf)
        elif hits:
            self.message = "  ".join(hits)

    def keypress(self, k):
        if isinstance(k, tuple) and k and k[0] == "paste":
            if not self.popup:  # one instruction, blank lines included
                text = k[1][:max(0, 16000 - len(self.buf))]
                self.buf = self.buf[:self.cursor] + text + self.buf[self.cursor:]
                self.cursor += len(text)
            return
        if self.history_keypress(k):
            return
        if self.popup == "upscale":
            if isinstance(k, str) and k.lower() == "y":
                self.begin_upscale(self.ask_path, 4)
            elif isinstance(k, str) and k.lower() == "o":
                self.popup = "upscale_factor"
                self.factor_buf = ""
                self.factor_error = ""
                self.message = "输入放大倍数：只支持 2 / 4 / 8 / 16"
            elif isinstance(k, str) and (k.lower() == "n" or k == "\x1b"):
                self.popup = None
                self.message = "已跳过放大 | " + self.ask_path
            return
        if self.popup == "upscale_factor":
            if k in ("\n", "\r", curses.KEY_ENTER):
                try:
                    factor = int(self.factor_buf)
                except ValueError:
                    factor = 0
                if factor not in (2, 4, 8, 16):
                    self.factor_error = "不支持的倍数：%s。只支持 2 / 4 / 8 / 16，请重新输入。" % (
                        self.factor_buf or "（空）")
                    self.factor_buf = ""
                    self.message = self.factor_error
                elif factor >= 8:
                    self.pending_factor = factor
                    self.popup = "upscale_warn"
                    self.message = "放大 %d 倍后果见弹窗，y 确认 / n 取消" % factor
                else:
                    self.begin_upscale(self.ask_path, factor)
            elif k == "\x1b":
                self.popup = "upscale"
                self.message = "生成完成，是否放大？y 4倍 / n 不放大 / o 其他倍数"
            elif k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                self.factor_buf = self.factor_buf[:-1]
            elif isinstance(k, str) and k.isdigit() and len(self.factor_buf) < 3:
                self.factor_buf += k
            return
        if self.popup == "upscale_warn":
            if isinstance(k, str) and k.lower() == "y":
                self.begin_upscale(self.ask_path, self.pending_factor)
            elif isinstance(k, str) and (k.lower() == "n" or k == "\x1b"):
                self.popup = None
                self.message = "已取消放大 | " + self.ask_path
            return
        if self.popup == "mode":
            if k == curses.KEY_UP:
                self.pick = (self.pick - 1) % len(KEYS)
            elif k == curses.KEY_DOWN:
                self.pick = (self.pick + 1) % len(KEYS)
            elif isinstance(k, str) and k in "12345678":
                self.switch(KEYS[int(k) - 1])
            elif k in ("\n", "\r", curses.KEY_ENTER):
                self.switch(KEYS[self.pick])
            elif k == "\x1b":
                self.popup = None
                self.message = "切换已取消。"
            return
        if (self.pending_compiled and not self.buf
                and isinstance(k, str) and k.lower() in ("y", "n", "c")):
            self.compiled_choice(k.lower())
            return
        if k in ("\n", "\r", curses.KEY_ENTER):
            text = self.buf.strip()
            self.buf = ""
            self.cursor = 0
            if self.editing_compiled is not None:
                pend, self.editing_compiled = self.editing_compiled, None
                if text:
                    # Edited text previews again (English + Chinese)
                    # with y/n/c; nothing generates until y.
                    self.transcript.append(("你", text))
                    self.pending = pend["original"]
                    self.state = "TRANSLATING"
                    self.message = "正在翻译修改后预览…"
                    threading.Thread(target=self._edited_preview_worker,
                                     args=(pend, text),
                                     daemon=True).start()
                else:
                    self.message = "修改内容为空，已取消。"
            elif self.pending_compiled and compiler_ux is not None \
                    and compiler_ux.parse_choice(text):
                self.compiled_choice(compiler_ux.parse_choice(text))
            elif self.busy_verb() and text:
                normalized = ("/" + text[1:]) if text.startswith(("／",)) else text
                if normalized.split()[0].lower() == "/cancel":
                    self.command("/cancel")
                else:
                    self.note(self.busy_hint() + "。刚才的输入未执行：" + text)
            elif text.startswith(("/", "／")):
                self.command("/" + text[1:])
            elif text:
                self.begin(text)
        elif k == "\t":
            self.complete()
        elif k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            if self.cursor:
                self.buf = self.buf[:self.cursor - 1] + self.buf[self.cursor:]
                self.cursor -= 1
        elif k == curses.KEY_DC:
            self.buf = self.buf[:self.cursor] + self.buf[self.cursor + 1:]
        elif k == curses.KEY_LEFT:
            self.cursor = max(0, self.cursor - 1)
        elif k == curses.KEY_RIGHT:
            self.cursor = min(len(self.buf), self.cursor + 1)
        elif k in (curses.KEY_HOME, "\x01"):
            self.cursor = 0
        elif k in (curses.KEY_END, "\x05"):
            self.cursor = len(self.buf)
        elif k == curses.KEY_MOUSE:
            try:
                _id, _x, _y, _z, bstate = curses.getmouse()
                if bstate & getattr(curses, "BUTTON4_PRESSED", 0):
                    self.scroll += 3
                elif bstate & getattr(curses, "BUTTON5_PRESSED", 0):
                    self.scroll = max(0, self.scroll - 3)
            except Exception:
                pass
        elif k == curses.KEY_PPAGE:
            self.scroll += max(1, self.s.getmaxyx()[0] - 8)
        elif k == curses.KEY_NPAGE:
            self.scroll = max(0, self.scroll - max(1, self.s.getmaxyx()[0] - 8))
        elif k == "\x04":
            if self.busy_verb():
                self.note(self.busy_hint() + "。")
            else:
                self.command("/back")
        elif isinstance(k, str) and k.isprintable() and len(self.buf) < 16000:
            self.buf = self.buf[:self.cursor] + k + self.buf[self.cursor:]
            self.cursor += len(k)

    def read_key(self):
        k = self.s.get_wch()
        if k != "\x1b":
            return k
        seq = ""
        self.s.timeout(60)
        try:
            for _ in range(2):
                v = self.s.get_wch()
                if not isinstance(v, str):
                    return v
                seq += v
            if seq == "[2":  # possible bracketed-paste start ESC[200~
                for _ in range(3):
                    v = self.s.get_wch()
                    if not isinstance(v, str):
                        break
                    seq += v
                if seq == "[200~":
                    return ("paste", self._read_paste())
                seq = seq[:2]
        except curses.error:
            pass
        finally:
            self.s.timeout(100)
        return {"[A": curses.KEY_UP, "OA": curses.KEY_UP,
                "[B": curses.KEY_DOWN, "OB": curses.KEY_DOWN}.get(seq, "\x1b")

    def _read_paste(self):
        # Collect until ESC[201~; blank lines stay inside the one instruction.
        buf = []
        self.s.timeout(1000)
        try:
            while len(buf) < 16000:
                v = self.s.get_wch()
                if v == "\x1b":
                    tail = ""
                    for _ in range(5):
                        c = self.s.get_wch()
                        if not isinstance(c, str):
                            break
                        tail += c
                    if tail == "[201~":
                        break
                    buf.append("\x1b" + tail)
                elif isinstance(v, str):
                    buf.append(v)
        except curses.error:
            pass
        finally:
            self.s.timeout(100)
        return "".join(buf).replace("\r\n", "\n").replace("\r", "\n")

    def run(self):
        while self.exit_code is None:
            try:
                self.check_translate()
                self.check_gen()
                if self.exit_code is not None:
                    break
                self.render()
                self.keypress(self.read_key())
            except curses.error:
                pass
            except Exception as exc:
                self.note("错误：" + str(exc))
            except KeyboardInterrupt:
                if self.popup:
                    self.popup = None
                elif self.pending is not None:
                    self.cancel()
                elif self.gen is not None:
                    self.cancel()
                else:
                    self.buf = ""
                    self.cursor = 0
                    self.message = "输入已清空。/back 返回菜单。"
        if self.gen is not None:
            self.gen.cancel()
        for proc in self.trans_procs:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            sys.stdout.write("\x1b[?2004l"); sys.stdout.flush()
        except Exception:
            pass
        clear_terminal_graphics()
        try:
            self.s.clear()
            self.s.refresh()
        except Exception:
            pass
        self.write_result()
        return self.exit_code


def main():
    os.environ["VAGABRAIN_UI"]="1"
    args = sys.argv[1:]
    if args == ["--render-preview"]:
        with storage.preview_home(): return port.render_preview(lambda s:App(s,"fast",True))
    if len(args) == 2 and args[0] == "--check-model":
        if args[1] not in MODELS:
            print("未知模型：" + args[1])
            return 2
        error = model_error(args[1])
        print(error or "READY")
        return 1 if error else 0
    preview = "--preview" in args
    args = [a for a in args if a != "--preview"]
    if args and args[0] == "--dry-run":
        tier = args[1] if len(args) > 1 else "fast"
        prompt = args[2] if len(args) > 2 else "a photorealistic portrait, natural light"
        if tier not in MODELS:
            raise SystemExit("Usage: image_chat.py [--preview] [" + "|".join(KEYS) + "]")
        env = build_env(-1, DEFAULT_NEGATIVE, dry_run=True)
        cmd = run_command(tier, prompt, 1024, 1024, MODELS[tier][2])
        if tier.startswith("custom:"): cmd.append("--dry-run")
        return subprocess.call(cmd, env=env, cwd=ROOT)
    if len(args) > 1 or (args and args[0] not in MODELS):
        raise SystemExit("Usage: image_chat.py [--preview] [" + "|".join(KEYS) + "]")
    tier = args[0] if args else "fast"
    try:
        if preview:
            with storage.preview_home(): return curses.wrapper(lambda s: App(s, tier, preview).run())
        return curses.wrapper(lambda s: App(s, tier, preview).run())
    finally:
        try:
            import image_resident
            image_resident.MANAGER.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
