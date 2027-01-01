#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""NAS AI full-screen image upscaler. --preview never runs sd-cli."""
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
import ui_text

ROOT = port.ROOT
FACTORS = [2, 4, 8, 16]
COMMANDS = ["/help", "/back", "/quit", "/cancel", "/factor", "/batch",
            "/view", "/preview", "/status", "/clear", "/history", "/resume", "/new"]
HELP = ("/factor 选择放大倍数（2 / 4 / 8 / 16）\n"
        "/batch 批量放大：先选倍数，然后在底部输入框输入（回车开始）：\n"
        "  ① 目录路径 = 放大该目录下全部图片（png/jpg/webp/bmp，跳过已放大的 -Nx 文件）\n"
        "     例：~/localai/images\n"
        "  ② 多个文件路径，空格或逗号分隔（路径本身不能含空格）\n"
        "     例：a.png b.png    或    ~/localai/images/a.png, ~/localai/images/b.png\n"
        "/view [路径] 放大查看图片（默认最新成果，/preview 同义）  /cancel 取消当前放大  /status 状态  /history 历史记录（回车看详情，r 继续）  /resume 选择历史记录继续（载入文件/倍数）\n"
        "/new 开始新对话（清空上下文、倍数重置 4 倍，历史保留）  /clear 清空对话区  /back 返回菜单  /quit 退出  /help 帮助\n"
        "PgUp/PgDn 滚动  Tab 补全命令\n"
        "文件地址可填绝对路径，或相对 images/ 的文件名。")
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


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
    out, used = [], 0
    for c in clean(s).replace("\n", " "):
        w = char_width(c)
        if used + w > n:
            break
        out.append(c)
        used += w
    return "".join(out)


def wrapped(text, n):
    return ui_text.wrap_text(clean(text), n)


def split_progress(buf, chunk):
    buf += chunk
    parts = re.split(r"[\r\n]+", buf)
    return parts[:-1], parts[-1]


def resolve_path(text):
    """Absolute path, ~ path, or filename relative to host localai/images."""
    text = text.strip().strip('"').strip("'")
    if not text:
        return None
    p = pathlib.Path(text).expanduser()
    if p.is_absolute():
        return p
    cand = storage.path("images") / p
    if cand.exists():
        return cand
    cand2 = ROOT / p
    if cand2.exists():
        return cand2
    return cand  # default guess, for the not-found message


def output_for(src, factor):
    return storage.path("images") / ("%s-%dx.png" % (src.stem, factor))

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


class Worker:
    """Runs run-image.sh upscale in a thread, streaming progress events."""

    def __init__(self, src, out, factor):
        self.events = queue.Queue()
        cmd = port.upscale_command(src,out,factor)
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=ROOT, **port.popen_session_kwargs(), text=True,
            errors="replace", bufsize=1)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        out_path, buf = None, ""
        try:
            fd = self.proc.stdout.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                lines, buf = split_progress(
                    buf, chunk.decode("utf-8", errors="replace"))
                for line in lines:
                    if line.startswith(("DONE: ", "UPSCALED: ")):
                        out_path = line.split(": ", 1)[1].strip()
                    self.events.put(("line", line))
                if buf.strip():
                    # Emit the unterminated tail now: sd-cli progress
                    # segments end with ANSI erase, not \r/\n, so waiting
                    # for a terminator lags one step behind the log.
                    self.events.put(("line", buf))
            if buf.strip():
                if buf.startswith(("DONE: ", "UPSCALED: ")):
                    out_path = buf.split(": ", 1)[1].strip()
                self.events.put(("line", buf))
            rc = self.proc.wait()
        except Exception as exc:
            self.events.put(("error", str(exc)))
            return
        self.events.put(("done", (rc, out_path)))

    def cancel(self):
        if self.proc.poll() is None:
            port.terminate_group(self.proc)


def clear_terminal_graphics():
    """Delete terminal-graphics images (Kitty delete-all; Sixel/iTerm
    pixels are erased by the caller's full-screen clear/redraw, as
    they have no delete sequence). Never raises."""
    try:
        sys.stdout.buffer.write(b"\x1b_Ga=d,d=A\x1b\\")
        sys.stdout.buffer.flush()
    except Exception:
        pass


class App:
    def __init__(self, screen, preview):
        self.s = screen
        self.preview = preview
        self.transcript = []
        self.buf = ""
        self.cursor = 0
        self.scroll = 0
        self.popup = "factor"      # factor|warn|result|None
        self.awaiting = None       # path|batch|None: bottom input takes address
        self.pick = 1              # default 4x
        self.factor = 4
        self.after_factor = "path"  # path|batch|None (None = just set)
        self.batch_mode = False
        self.jobs = []             # queued (src, out) pairs
        self.job_total = 0
        self.job_index = 0
        self.results = []          # (src, ok, detail)
        self.last_output = ""
        self.hist_items = []
        self.hist_pick = 0
        self.hist_scroll = 0
        self.hist_mode = "view"
        self._frame_sig = None
        self._thumb_sig = None      # transcript/scroll/popup/size at last draw
        self._thumb_drawn = False   # a graphics thumbnail is on screen
        self._force_gfx_clear = False
        self.worker = None
        self.current = None
        self.started = None
        self.job_started = None
        self.progress = ""
        self.cancelling = False
        self.load_counter = None  # (cur, total) 加载进度计数
        self.eta_deadline = None
        self.eta_rate = None
        self.eta_units_left = 0
        self.eta_updated = None
        self.step_marks = {}
        self.tail_lines = []
        self.log_path = ""
        self.exit_code = None
        self.state = "PREVIEW" if preview else "READY"
        self.message = "先选择放大倍数。"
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
        self.note("图像放大就绪：4x-UltraSharp（ESRGAN）"
                  + (" | 预览模式，不运行真实模型。" if preview else ""))
        self.note("先选倍数，弹窗关闭后在底部输入框输入文件地址回车开始；批量放大用 /batch。")

    # ---------- helpers ----------
    def note(self, msg):
        self.transcript.append(("系统", msg))
        self.message = msg.split("\n")[0]
        self.scroll = 0

    def busy_hint(self):
        return "放大中不可输入指令，仅 /cancel 可取消" if self.worker is not None else ""

    def put(self, y, x, text, attr=0, limit=None):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and 0 <= x < w - 1:
            try:
                self.s.addstr(y, x, clip(text, min(w - x - 1,
                                limit if limit is not None else w)), attr)
            except curses.error:
                pass

    def record(self, src, out, seconds, failed=False):
        entry = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), tier="upscale",
                     model="4x-UltraSharp", prompt="[upscale %dx] %s" % (self.factor, src),
                     width=0, height=0, steps=0, seed=-1, output=str(out),
                     seconds=round(seconds, 1), preview=self.preview,
                     failed=failed, log=self.log_path)
        try:
            hist = storage.path("images") / "history.jsonl"
            hist.parent.mkdir(parents=True, exist_ok=True)
            with hist.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ---------- render ----------
    def popup_rect(self, h, w):
        if not self.popup:
            return None
        dims = {"factor": (64, 10), "warn": (72, 9),
                "result": (76, min(14, 8 + len(self.results))),
                "history": (84, min(h - 4, max(7, len(self.hist_items) + 5))),
                "history_detail": (84, min(h - 4, 24))}
        ww, hh = dims.get(self.popup, (70, 9))
        ww = min(ww, w - 4)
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
        busy_sec = int(time.monotonic() - self.started) if self.worker and self.started else -1
        sig = hash((h, w, tuple(self.transcript), self.buf, self.cursor, self.scroll,
                    self.popup, self.pick, self.factor, self.awaiting,
                    self.message, self.state, self.progress, self.cancelling, busy_sec,
                    self.job_total, self.job_index, tuple(self.results), self.hist_pick, self.hist_scroll,
                    self.eta_text() if self.worker else ""))
        if sig == self._frame_sig:
            self._assert_cursor()  # thumbnail bytes may have hidden it
            return  # unchanged frame: keep inline thumbnail, no flicker

        self._frame_sig = sig
        thumb_sig = (h, w, tuple(self.transcript), self.scroll, self.popup)
        if self._force_gfx_clear or (self._thumb_drawn and thumb_sig != self._thumb_sig):
            clear_terminal_graphics()
            self.s.clear()  # clearok: next refresh erases whole screen (Sixel/iTerm)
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
        self.put(0, 1, "图像放大" + (" [预览]" if self.preview else ""), self.accent)
        status = self.state + " | 倍数 " + str(self.factor) + "x | 模型 4x-UltraSharp"
        if self.job_total > 1:
            status += " | 批量 %d/%d" % (min(self.job_index, self.job_total), self.job_total)
        self.put(1, 1, status, self.accent)
        if self.worker is not None:
            self.put(2, 1, self.progress_line(w))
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
        if self.worker is not None and not self.buf:
            self.put(h - 2, 1 + width(prefix), clip(self.busy_hint(), available), curses.A_DIM)
        elif self.awaiting and not self.buf:
            hint = ("在此输入文件地址，回车开始放大（Esc 取消）" if self.awaiting == "path"
                    else "在此输入目录或多个文件路径（空格/逗号分隔），回车开始（Esc 取消）")
            self.put(h - 2, 1 + width(prefix), clip(hint, available), curses.A_DIM)
        else:
            self.put(h - 2, 1 + width(prefix), clip(self.buf[start:], available))
        self.put(h - 1, 1, self.busy_hint() or
                 ("/new  /factor  /batch  /view  /cancel  /status  /history  /clear  /back  /help" if w >= 80 else "/new  /factor  /batch  /view  /back  /help"),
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

    def box(self, h, w, ww, hh):
        ww = min(ww, w - 4)
        top = 3  # anchored top so inline thumbnail stays visible below popup
        left = (w - ww) // 2
        for y in range(hh):
            self.put(top + y, left, " " * ww, curses.A_REVERSE, ww)
        self.put(top, left, "+" + "-" * (ww - 2) + "+")
        self.put(top + hh - 1, left, "+" + "-" * (ww - 2) + "+")
        return top, left, ww

    def draw_popup(self, h, w):
        if self.popup in ("history", "history_detail"):
            self.draw_history_popup(h, w)
            return
        if self.popup == "factor":
            top, left, ww = self.box(h, w, 64, 10)
            self.put(top + 1, left + 2, "选择放大倍数", self.accent, ww - 4)
            labels = ["2 倍（轻量，细节最真实）", "4 倍（推荐，模型原生倍数）",
                      "8 倍（重复放大，细节开始变假）", "16 倍（两遍放大，体积耗时大增）"]
            for i, lab in enumerate(labels):
                mark = "> " if i == self.pick else "  "
                attr = curses.A_REVERSE | curses.A_BOLD if i == self.pick else 0
                self.put(top + 2 + i, left + 2, ui_text.pad(ui_text.clip_ellipsis(mark + lab, ww - 4), ww - 4), attr, ww - 4)
            self.put(top + 7, left + 2, "↑↓ 选择  回车确认  数字键 2/4/8 直达  Esc 取消", 0, ww - 4)
            self.put(top + 8, left + 2, "8 倍以上会先提示后果再确认。", 0, ww - 4)
        elif self.popup == "warn":
            f = FACTORS[self.pick]
            top, left, ww = self.box(h, w, 72, 9)
            self.put(top + 1, left + 2, "确认放大 %d 倍？" % f, self.accent, ww - 4)
            self.put(top + 2, left + 2, "后果：重复放大，细节是模型编造的、会变假；", 0, ww - 4)
            self.put(top + 3, left + 2, "输出像素约 %d 倍，文件体积和耗时大增；" % (f * f), 0, ww - 4)
            self.put(top + 4, left + 2, "内存占用很高，虚拟机里可能失败，NAS 上更稳妥。", 0, ww - 4)
            self.put(top + 6, left + 2, "y 确认    n 返回选倍数",
                     curses.A_REVERSE | curses.A_BOLD, ww - 4)
        elif self.popup == "result":
            ok = [r for r in self.results if r[1]]
            bad = [r for r in self.results if not r[1]]
            hh = min(14, 8 + len(self.results))
            top, left, ww = self.box(h, w, 76, hh)
            if self.job_total <= 1 and ok:
                self.put(top + 1, left + 2, "放大完成（%d 倍）" % self.factor, self.accent, ww - 4)
                self.put(top + 2, left + 2, "成果地址：", 0, ww - 4)
                [self.put(top + 3 + i, left + 2, line, curses.A_BOLD, ww - 4) for i, line in enumerate(ui_text.wrap_text(ok[0][2], ww - 4)[:max(1, hh - 7)])]
            elif self.job_total <= 1:
                self.put(top + 1, left + 2, "放大失败", self.accent, ww - 4)
                [self.put(top + 2 + i, left + 2, line, 0, ww - 4) for i, line in enumerate(ui_text.wrap_text(bad[0][2] if bad else "", ww - 4)[:max(1, hh - 6)])]
            else:
                self.put(top + 1, left + 2, "批量放大完成：成功 %d / 失败 %d（共 %d）"
                         % (len(ok), len(bad), self.job_total), self.accent, ww - 4)
                row = top + 2
                for src, good, detail in self.results[:hh - 6]:
                    self.put(row, left + 2, ui_text.clip_ellipsis(("✓ " if good else "✗ ") + detail, ww - 4), 0, ww - 4)
                    row += 1
            self.put(top + hh - 3, left + 2, "下一步：", 0, ww - 4)
            self.put(top + hh - 2, left + 2,
                     "回车/n 继续下一个  b 批量  v 放大查看  q/Esc 返回菜单",
                     curses.A_REVERSE | curses.A_BOLD, ww - 4)

    # ---------- flow ----------
    def choose_factor(self):
        f = FACTORS[self.pick]
        if f >= 8:
            self.popup = "warn"
            self.message = "放大 %d 倍后果见弹窗，y 确认 / n 返回" % f
            return
        self.factor = f
        self.factor_chosen()

    def factor_chosen(self):
        self.popup = None  # close popup; address is typed in the dialog input below
        if self.after_factor == "path":
            self.awaiting = "path"
            self.note("已选 %d 倍。在底部输入框输入要放大的文件地址，回车开始（Esc 取消）。\n"
                      "地址可填绝对路径，或相对 images/ 的文件名，如 fast-20261216-120000.png"
                      % self.factor)
        elif self.after_factor == "batch":
            self.awaiting = "batch"
            self.note("批量放大 %d 倍。在底部输入框输入，回车开始（Esc 取消）：\n"
                      "① 目录路径 = 放大该目录下全部图片（png/jpg/webp/bmp，跳过已放大的 -Nx 文件），例：~/localai/images\n"
                      "② 多个文件路径，空格或逗号分隔（路径本身不能含空格），例：a.png b.png" % self.factor)
        else:
            self.awaiting = None
            self.note("放大倍数已设为 %d 倍。输入文件地址回车放大，或 /batch 批量。" % self.factor)
        self.after_factor = None

    def preview_image(self, path):
        msg = show_image_preview(self.s, path, preview=self.preview)
        self.request_graphics_clear()
        if msg:
            self.note(msg)
        self.scroll = 0

    def add_thumb(self, path):
        """Embed result thumbnail in the dialog flow (no fullscreen break)."""
        self.last_output = str(path)
        self.transcript.append(("图片", str(path)))
        self.scroll = 0

    def start_jobs(self, sources):
        self.popup = None
        self.awaiting = None
        self.jobs = [(s, output_for(s, self.factor)) for s in sources]
        self.job_total = len(self.jobs)
        self.job_index = 0
        self.results = []
        self.started = time.monotonic()
        self.next_job()

    def next_job(self):
        if not self.jobs:
            self.worker = None
            self.current = None
            self.state = "READY" if not self.preview else "PREVIEW"
            done_ok = [r[2] for r in self.results if r[1]]
            if done_ok:
                self.last_output = done_ok[-1]
            self.popup = "result"
            ok = sum(1 for r in self.results if r[1])
            self.message = "完成：成功 %d / 共 %d。回车继续，b 批量，q 返回菜单。" % (
                ok, self.job_total)
            return
        self.current = self.jobs.pop(0)
        self.job_index += 1
        src, out = self.current
        self.job_started = time.monotonic()
        self.eta_deadline = None
        self.eta_rate = None
        self.eta_units_left = 0
        self.eta_updated = None
        self.step_marks = {}
        self.progress = "加载放大模型"
        self.cancelling = False
        self.load_counter = None
        self.tail_lines = []
        self.log_path = ""
        if self.job_total > 1:
            self.note("批量 %d/%d：%s -> %s" % (self.job_index, self.job_total, src.name, out.name))
        else:
            self.transcript.append(("你", "放大 %d 倍：%s" % (self.factor, src)))
            self.scroll = 0
        if self.preview:
            self.results.append((src, True, str(out)))
            self.transcript.append(("AI [模拟]", "模拟放大 %d 倍完成（未运行真实模型）：\n%s"
                                    % (self.factor, out)))
            self.record(src, out, 0.0)
            self.add_thumb(str(out))
            self.next_job()
            return
        try:
            self.worker = Worker(src, out, self.factor)
        except Exception as exc:
            self.results.append((src, False, "启动失败：" + str(exc)))
            self.next_job()
            return
        self.state = "UPSCALING"
        self.message = "放大 %d 倍中 | /cancel 取消" % self.factor

    def clear_progress(self):
        self.progress = ""
        self.cancelling = False
        self.load_counter = None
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
        core = self.progress or "加载放大模型"
        eta = self.eta_text()
        batch = " | %d/%d" % (self.job_index, self.job_total) if self.job_total > 1 else ""
        elapsed = fmt_dur(int(time.monotonic() - self.started)) if self.started else "0:00"
        for text in ("放大中… 已用 %s | %s%s%s | /cancel 取消" % (elapsed, core, batch, eta),
                     "%s%s%s | /cancel" % (core, batch, eta),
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
        # 加载阶段不显示预计剩余：清掉旧 ETA，eta_text 改显示加载进度计数。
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
        if cur is not None and total and cur < total:
            self.step_marks.setdefault(cur, now)
            if spi:
                self.eta_rate = spi
                self.eta_units_left = total - cur
                self.eta_deadline = now + spi * (total - cur)
                self.eta_updated = now
            elif cur >= 2 and 1 in self.step_marks:
                per = (now - self.step_marks[1]) / max(1, cur - 1)
                self.eta_rate = per
                self.eta_units_left = total - cur
                self.eta_deadline = now + per * (total - cur)
                self.eta_updated = now

    def parse_stage(self, payload):
        payload = strip_ansi(payload)
        low = payload.lower()
        m = re.search(r"(\d+)\s*/\s*(\d+)", payload)
        if "upscal" in low or "esrgan" in low:
            return "放大中 %s/%s" % (m.group(1), m.group(2)) if m else "放大中"
        if any(k in low for k in ("loading", "load model", "tensor", "weights")):
            if m:
                self.load_counter = (int(m.group(1)), int(m.group(2)))
            return "加载放大模型"
        if any(k in low for k in ("save", "saving", "write")):
            return "保存图片"
        if m:
            # 加载中的裸进度条（大计数）仍是加载进度，不是放大步数。
            if self.progress.startswith("加载") and int(m.group(2)) >= 100:
                self.load_counter = (int(m.group(1)), int(m.group(2)))
                return "加载放大模型"
            return "放大中 %s/%s" % (m.group(1), m.group(2))
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", payload)
        if pct:
            return "放大中 " + pct.group(1) + "%"
        return None

    def check_worker(self):
        if self.worker is None:
            return
        while True:
            try:
                kind, payload = self.worker.events.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                text = payload.strip()
                if text.startswith("LOG: "):
                    self.log_path = text[5:].strip()
                elif text and not text.startswith(("Tier: ", "DONE: ", "FAILED", "UPSCALED: ")):
                    clean = clip(strip_ansi(text), 200)
                    if not self.tail_lines or self.tail_lines[-1] != clean:
                        self.tail_lines.append(clean)
                        self.tail_lines = self.tail_lines[-8:]
                if not self.cancelling:
                    stage = self.parse_stage(payload)
                    self.update_eta(payload, stage)
                    if stage:
                        self.progress = stage
            elif kind == "error":
                src, out = self.current
                self.clear_progress()
                self.results.append((src, False, "放大失败：" + payload))
                self.record(src, out, time.monotonic() - self.job_started, failed=True)
                self.worker = None
                self.next_job()
                break
            elif kind == "done":
                rc, out_path = payload
                src, out = self.current
                seconds = time.monotonic() - self.job_started
                detail_progress = self.progress
                self.clear_progress()
                self.worker = None
                if rc == 0 and out_path:
                    self.results.append((src, True, out_path))
                    self.transcript.append(("AI", "放大完成（%.0fs）：\n%s" % (seconds, out_path)))
                    self.record(src, out_path, seconds)
                    self.add_thumb(out_path)
                elif rc in (-15, 143):
                    self.results.append((src, False, "已取消：" + str(src)))
                    self.note("放大已取消。")
                    self.jobs = []  # cancel stops the whole batch
                else:
                    detail = "\n".join(self.tail_lines[-5:]) or detail_progress
                    msg = "放大失败（退出码 %s）。真实错误输出：\n%s" % (rc, detail)
                    if self.log_path:
                        msg += "\n完整日志：" + self.log_path
                    self.results.append((src, False, msg.split("\n")[0]
                                         + (" 日志：" + self.log_path if self.log_path else "")))
                    self.note(msg)
                    self.record(src, out, seconds, failed=True)
                self.scroll = 0
                self.next_job()
                break

    def cancel(self):
        if self.worker is None:
            self.message = "当前没有正在放大的任务。"
            return
        self.cancelling = True
        self.progress = ""
        self.load_counter = None
        self.eta_deadline = None
        self.worker.cancel()
        self.message = "正在取消…"
        self.request_graphics_clear()  # erase any progress residue

    def submit_path(self, text):
        p = resolve_path(text)
        if p is None:
            self.note("地址为空，请输入文件地址。")
            return
        if p.is_dir():
            self.note("这是目录。单张请填文件地址；批量放大整个目录请用 /batch。")
            return
        if not p.is_file():
            self.note("文件不存在：%s\n重新输入文件地址，或 Esc 取消。" % p)
            return
        self.start_jobs([p])

    def submit_batch(self, text):
        text = text.strip()
        if not text:
            self.note("地址为空。输入目录路径，或多个文件路径（空格/逗号分隔）。")
            return
        p = resolve_path(text)
        sources = []
        if p is not None and p.is_dir():
            sources = sorted(f for f in p.iterdir()
                             if f.is_file() and f.suffix.lower() in IMG_EXTS
                             and not re.search(r"-\d+x$", f.stem))
            if not sources:
                self.note("目录里没有图片（png/jpg/webp/bmp）：%s\n重新输入，或 Esc 取消。" % p)
                return
        else:
            missing = []
            for tok in re.split(r"[,\s]+", text):
                if not tok:
                    continue
                f = resolve_path(tok)
                if f is not None and f.is_file():
                    sources.append(f)
                else:
                    missing.append(tok)
            if missing:
                self.note("这些文件不存在：" + ", ".join(missing) + "\n重新输入，或 Esc 取消。")
                return
            if not sources:
                self.note("没有可放大的文件。重新输入，或 Esc 取消。")
                return
        self.note("批量放大 %d 倍：共 %d 个文件，逐个处理，单个失败不中断。"
                  % (self.factor, len(sources)))
        self.start_jobs(sources)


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
        if m:
            self.factor = int(m.group(1)) if int(m.group(1)) in FACTORS else 4
            self.pick = FACTORS.index(self.factor)
        # Show full record read-only; input stays blank for a new path.
        self.transcript.extend(self.history_detail(e))
        if not e.get("failed") and e.get("output"):
            self.add_thumb(str(e["output"]))
        self.awaiting = "path"
        self.buf = ""
        self.cursor = 0
        self.scroll = 0
        self.note("已载入参数：放大 %d 倍。历史记录只读，输入新文件地址继续放大（Esc 取消输入）。" % self.factor)
        self.message = "已继续历史记录（只读），输入新文件地址"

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
                self.put(top + 2 + i - start, left + 2, label.ljust(ww - 4), attr, ww - 4)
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
        op, arg = op.lower(), arg.strip()
        if op == "/help":
            self.note(HELP)
        elif op in ("/back", "/quit"):
            if self.worker is not None:
                self.worker.cancel()
            self.exit_code = 0 if op == "/back" else 10
        elif op == "/cancel":
            self.cancel()
        elif op == "/factor":
            if arg:
                try:
                    f = int(arg)
                except ValueError:
                    f = 0
                if f not in FACTORS:
                    self.message = "用法：/factor 2|4|8|16（只支持 2 的幂）"
                    return
                self.pick = FACTORS.index(f)
                self.after_factor = None
                self.choose_factor()
            else:
                self.after_factor = None
                self.pick = FACTORS.index(self.factor)
                self.popup = "factor"
                self.message = "选择放大倍数。"
        elif op == "/batch":
            if self.worker is not None:
                self.message = "正在放大，先 /cancel 或等完成。"
                return
            self.after_factor = "batch"
            self.pick = FACTORS.index(self.factor)
            self.popup = "factor"
            self.message = "批量放大：先选择倍数。"
        elif op in ("/view", "/preview"):
            target = arg or self.last_output
            if not target:
                self.message = "用法：/view [图片路径]（无参数放大查看最新成果）"
            else:
                self.preview_image(target)
        elif op == "/status":
            from cpu_backend import image_status
            self.note(image_status(self.log_path))
            self.note("放大模型：4x-UltraSharp | %s | 倍数 %d 倍\n输出：原图同目录 -%dx.png\n图片目录：%s"
                      % (self.state, self.factor, self.factor, storage.path("images")))
        elif op == "/history":
            self.open_history()
        elif op == "/resume":
            self.open_history("resume")
        elif op == "/new":
            if self.worker is not None:
                self.message = "正在放大不能开始新对话，先 /cancel 或等完成。"
                return
            self.transcript = []
            self.request_graphics_clear()
            self.buf = ""
            self.cursor = 0
            self.scroll = 0
            self.factor = 4
            self.pick = 1
            self.batch_mode = False
            self.jobs = []
            self.job_total = 0
            self.job_index = 0
            self.results = []
            self.last_output = ""
            self.current = None
            self.after_factor = "path"
            self.awaiting = None
            self.popup = "factor"
            self.note("已开始新对话：上下文已清空，倍数重置默认 4 倍。历史记录保留，/history 查看。先选倍数。")
        elif op == "/clear":
            self.transcript = []
            self.request_graphics_clear()
            self.note("对话区已清空（历史文件保留，/history 查看）。")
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
        if self.history_keypress(k):
            return
        if self.popup == "factor":
            if k == curses.KEY_UP:
                self.pick = (self.pick - 1) % len(FACTORS)
            elif k == curses.KEY_DOWN:
                self.pick = (self.pick + 1) % len(FACTORS)
            elif k in ("2", "4", "8"):
                self.pick = FACTORS.index(int(k))
                self.choose_factor()
            elif k in ("\n", "\r", curses.KEY_ENTER):
                self.choose_factor()
            elif k == "\x1b":
                self.popup = None
                self.after_factor = None
                self.message = "已取消选择。输入文件地址回车放大，或 /factor 重选。"
            return
        if self.popup == "warn":
            if isinstance(k, str) and k.lower() == "y":
                self.factor = FACTORS[self.pick]
                self.factor_chosen()
            elif isinstance(k, str) and (k.lower() == "n" or k == "\x1b"):
                self.popup = "factor"
                self.message = "选择放大倍数。"
            return
        if self.popup == "result":
            if k in ("\n", "\r", curses.KEY_ENTER) or (isinstance(k, str) and k.lower() == "n"):
                self.after_factor = "path"
                self.pick = FACTORS.index(self.factor)
                self.popup = "factor"
                self.message = "继续放大下一个：先选择倍数。"
            elif isinstance(k, str) and k.lower() == "v" and self.last_output:
                self.popup = None
                self.preview_image(self.last_output)
                self.popup = "result"
            elif isinstance(k, str) and k.lower() == "b":
                self.after_factor = "batch"
                self.pick = FACTORS.index(self.factor)
                self.popup = "factor"
                self.message = "批量放大：先选择倍数。"
            elif k == "\x1b" or (isinstance(k, str) and k.lower() == "q"):
                self.exit_code = 0
            return
        if k in ("\n", "\r", curses.KEY_ENTER):
            text = self.buf.strip()
            self.buf = ""
            self.cursor = 0
            if self.worker is not None and text:
                normalized = ("/" + text[1:]) if text.startswith(("／",)) else text
                if normalized.split()[0].lower() == "/cancel":
                    self.command("/cancel")
                else:
                    self.note(self.busy_hint() + "。刚才的输入未执行：" + text)
            elif text.startswith(("/", "／")) and \
                    ("/" + text[1:].split()[0].lower()) in COMMANDS:
                self.command("/" + text[1:])
            elif text:
                if self.awaiting == "batch":
                    self.submit_batch(text)
                else:
                    self.awaiting = "path"
                    self.submit_path(text)
        elif k == "\x1b" and self.awaiting:
            self.awaiting = None
            self.message = "已取消输入。/factor 选倍数，/batch 批量，或直接输入文件地址。"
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
        elif k == curses.KEY_PPAGE:
            self.scroll += max(1, self.s.getmaxyx()[0] - 8)
        elif k == curses.KEY_NPAGE:
            self.scroll = max(0, self.scroll - max(1, self.s.getmaxyx()[0] - 8))
        elif k == "\x04":
            if self.worker is not None:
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
        except curses.error:
            pass
        finally:
            self.s.timeout(100)
        return {"[A": curses.KEY_UP, "OA": curses.KEY_UP,
                "[B": curses.KEY_DOWN, "OB": curses.KEY_DOWN}.get(seq, "\x1b")

    def run(self):
        while self.exit_code is None:
            try:
                self.check_worker()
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
                elif self.worker is not None:
                    self.cancel()
                else:
                    self.buf = ""
                    self.cursor = 0
                    self.message = "输入已清空。/back 返回菜单。"
        if self.worker is not None:
            self.worker.cancel()
        clear_terminal_graphics()
        try:
            self.s.clear()
            self.s.refresh()
        except Exception:
            pass
        return self.exit_code


def main():
    os.environ["VAGABRAIN_UI"]="1"
    args = sys.argv[1:]
    if args == ["--render-preview"]:
        with storage.preview_home(): return port.render_preview(lambda s:App(s,True))
    if args and args[0] == "--dry-run":
        src = args[1] if len(args)>1 else str(storage.path("images/example.png"))
        out = args[2] if len(args)>2 else str(storage.path("images/example-4x.png"))
        factor = int(args[3]) if len(args)>3 else 4
        env=dict(os.environ,IMAGE_DRY_RUN="1")
        return subprocess.call(port.upscale_command(src,out,factor),env=env,cwd=ROOT)
    preview = "--preview" in args
    args = [a for a in args if a != "--preview"]
    if args:
        raise SystemExit("Usage: upscale_chat.py [--preview]")
    if preview:
        with storage.preview_home(): return curses.wrapper(lambda s: App(s, preview).run())
    return curses.wrapper(lambda s: App(s, preview).run())


if __name__ == "__main__":
    sys.exit(main())
