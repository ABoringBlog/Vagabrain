#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Register and launch additional models on the AI volume.

The menu calls this file with no arguments (wizard) or with --list/--launch.
--dry-run performs all validation and prints the proposed registration/command.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
import local_storage as storage
import model_admin as admin
import ui_text
REGISTRY = ROOT / "config/custom-models.json"
TYPES = ("text", "image", "upscale", "video", "other")
IMAGE_SIZES = {"fast": 768, "balanced": 1024, "max": 1280}
IMAGE_STEPS = {"fast": 8, "balanced": 20, "max": 30}
LANG = 'en'
WORDS = {
    'Local file, folder, URL, or hf://owner/repo/path':'本地文件、文件夹、URL 或 hf://owner/repo/path',
    'Type (text/image/upscale/video/other)':'类型（text/image/upscale/video/other）',
    'Additional model file (local path, URL, or hf://owner/repo/path; empty to finish)':'附加模型文件（本地路径、URL 或 hf://owner/repo/path；留空结束）',
    'Display name':'显示名称', 'Image tier (fast/balanced/max)':'图像档位（fast/balanced/max）',
    'Image format (checkpoint/diffusion)':'图像格式（checkpoint/diffusion）',
    'Image steps':'图像步数', 'Image CFG':'图像 CFG', 'Text context':'文本上下文',
    'Expected bytes (optional)':'预期字节数（可选）', 'SHA256 (optional)':'SHA256（可选）',
    'Add to menu':'添加到菜单', 'Apply mmap':'启用 mmap', 'Apply auto swap':'启用自动 swap',
    'Apply exclusive mode (Linux only)':'启用独占模式（仅 Linux）',
    'Download/copy now (otherwise register only)':'立即下载或复制（否则仅登记）',
}
def tr(s): return WORDS.get(s,s) if LANG=='zh' else s


class OneLineProgress:
    """Exactly one terminal line: truncated to width, cleared on redraw,
    percent capped at 100, duplicate updates suppressed, and the line is
    terminated cleanly on finish/cancel/error (no residue)."""
    def __init__(self, label):
        self.label = label
        self.last = None
        self.active = False
    def show(self, received, total=None):
        if total:
            pct = min(100.0, max(0.0, 100.0 * received / total))
            suffix = ": %.1f%% (%d/%d bytes)" % (pct, received, total)
            key = round(pct, 1)
        else:
            suffix = ": %d bytes" % received
            key = received // (8 * 1024 * 1024)
        if key == self.last:
            return
        self.last = key
        cols = shutil.get_terminal_size((80, 24)).columns
        # Truncate the label, never the percent/counter suffix.
        room = max(8, cols - 1 - ui_text.text_width(suffix))
        label = ui_text.clip_ellipsis(self.label, room)
        text = label + suffix
        sys.stdout.write("\r\x1b[K" + text)
        sys.stdout.flush()
        self.active = True
    def finish(self, message=None):
        if self.active:
            sys.stdout.write("\r\x1b[K")
            self.active = False
        if message:
            print(message, flush=True)
        elif self.last is not None:
            print(flush=True)


def check_space(target, needed):
    if not needed:
        return
    anchor = target.parent
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    free = shutil.disk_usage(anchor).free
    if free < needed:
        raise ValueError("Not enough free space for %s: need %d bytes, free %d bytes on %s"
                         % (target.name, needed, free, anchor))


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + os.urandom(6).hex())
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def registry():
    if not REGISTRY.exists():
        return []
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("custom-models.json must contain a JSON list")
    return data


def setting(name, default=True):
    candidates = [storage.path("config/memory-settings.json"), storage.path("config/win-settings.json")]
    for p in candidates:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if name in data:
                return bool(data[name])
        except (OSError, ValueError):
            pass
    return default


def source_url(source):
    if source.startswith("hf://"):
        rest = source[5:]
        parts = rest.split("/", 2)
        if len(parts) != 3 or not all(parts):
            raise ValueError("HuggingFace URL format: hf://owner/repo/path/to/file")
        return "https://huggingface.co/%s/%s/resolve/main/%s" % tuple(urllib.parse.quote(x, safe="/") for x in parts)
    url = urllib.parse.urlparse(source)
    if url.scheme in ("https", "http") and url.netloc:
        if url.netloc.lower() in ("huggingface.co", "www.huggingface.co") and "/blob/" in url.path:
            return urllib.parse.urlunparse(url._replace(path=url.path.replace("/blob/", "/resolve/", 1)))
        return source
    return None


def filename(source):
    url = source_url(source)
    raw = urllib.parse.urlparse(url).path if url else source
    name = Path(urllib.parse.unquote(raw.replace("\\", "/"))).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not name or name in (".", ".."):
        raise ValueError("Source needs a filename")
    return name


def source_relpath(source):
    """Destination path relative to the model folder.

    hf:// sources keep their in-repo subpath (video models are usually a
    tree: transformer/, vae/, text_encoder/...); other sources land flat
    under their filename. Components are sanitized and traversal is refused.
    """
    if source.startswith("hf://"):
        parts = source[5:].split("/", 2)
        if len(parts) != 3 or not all(parts):
            raise ValueError("HuggingFace URL format: hf://owner/repo/path/to/file")
        comps = []
        for comp in urllib.parse.unquote(parts[2]).replace("\\", "/").split("/"):
            comp = re.sub(r'[<>:"|?*\x00-\x1f]', "_", comp).strip(" .")
            if not comp:
                raise ValueError("Bad path component in source: " + source)
            comps.append(comp)
        return "/".join(comps)
    return filename(source)


def gguf_type(path):
    # Only read the GGUF header and early metadata keys; never scan the tensor payload.
    if not path or not path.is_file() or path.suffix.lower() != ".gguf":
        return None
    with open(path, "rb") as f:
        head = f.read(131072)
    if head[:4] != b"GGUF":
        return None
    lower = head.lower()
    if any(x in lower for x in (b"minimax", b"hunyuan", b"ltx", b"wanvideo")):
        return "video"
    if b"stable-diffusion" in lower or b"flux" in lower or b"diffusion" in lower:
        return "image"
    if b"general.architecture" in lower:
        return "text"
    return None


def _is_video_name(n):
    # Substring keywords are unambiguous; wan/ltx/h3 match whole name tokens
    # (wan2.2, ltx-video, minimax-h3) so e.g. "wanda" or "flash3" stay out.
    if any(x in n for x in ("minimax", "hunyuan", "video")):
        return True
    for token in re.split(r"[^a-z0-9]+", n):
        if token == "h3" or token.startswith("ltx"):
            return True
        if token.startswith("wan") and (len(token) == 3 or token[3].isdigit()):
            return True
    return False


def detect(name, path=None):
    n = name.lower()
    if any(x in n for x in ("upscal", "esrgan", "realesrgan", "ultrasharp", "swinir")) or n.endswith((".pth", ".onnx")):
        return "upscale"
    if _is_video_name(n):
        return "video"
    if any(x in n for x in ("flux", "diffusion", "sdxl", "pony", "realvis", "chroma", "checkpoint")):
        return "image"
    if n.endswith(".safetensors"):
        return "image"
    if n.endswith(".gguf"):
        return gguf_type(path) or "text"
    return "other"


def image_architecture(name):
    n = name.lower()
    return "diffusion" if n.endswith(".gguf") or any(x in n for x in ("flux", "chroma", "diffusion")) else "checkpoint"


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify(path, size=None, sha256=None):
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.stat().st_size == 0:
        raise ValueError("Empty file: " + str(path))
    if size is not None and path.stat().st_size != size:
        raise ValueError("Size mismatch: expected %d, got %d" % (size, path.stat().st_size))
    if sha256 and digest(path).lower() != sha256.lower():
        raise ValueError("SHA256 mismatch: " + str(path))


def download(url, target, size=None, sha256=None):
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    if target.is_file():
        # Already complete: verify and finish without demanding free space
        # for a download that will not happen.
        verify(target, size, sha256)
        return
    check_space(target, size)
    offset = part.stat().st_size if part.exists() else 0
    for attempt in range(2):
        req = urllib.request.Request(url, headers={"User-Agent": "AI-SSD-deploy/1", **({"Range": "bytes=%d-" % offset} if offset else {})})
        with urllib.request.urlopen(req, timeout=60) as response:
            status = response.status
            if offset and status != 206:
                offset = 0
                continue
            if offset:
                content_range = response.headers.get("Content-Range", "")
                if not content_range.startswith("bytes %d-" % offset):
                    raise ValueError("Server returned an unexpected resume range")
            remote_total = response.headers.get("Content-Length")
            expected_total = size or (int(remote_total) + offset if remote_total is not None else None)
            if size is not None and remote_total is not None and int(remote_total) + offset != size:
                raise ValueError("Server size differs from --size")
            if not offset and part.exists():
                part.unlink()
            progress = OneLineProgress("Downloading " + target.name)
            try:
                with open(part, "ab" if offset else "xb") as out:
                    received = offset
                    progress.show(received, expected_total)
                    while True:
                        block = response.read(8 * 1024 * 1024)
                        if not block:
                            break
                        out.write(block)
                        received += len(block)
                        if expected_total and received > expected_total:
                            raise ValueError("Download larger than expected: %d > %d bytes"
                                             % (received, expected_total))
                        progress.show(received, expected_total)
                    out.flush()
                    os.fsync(out.fileno())
            except KeyboardInterrupt:
                progress.finish("Download cancelled; partial file kept for resume: " + str(part))
                raise
            except BaseException:
                progress.finish()
                raise
            progress.finish()
            if expected_total:
                if part.stat().st_size != expected_total:
                    raise ValueError("Download incomplete: expected %d bytes, got %d" % (expected_total, part.stat().st_size))
            break
    else:
        raise ValueError("Could not restart download")
    verify(part, size, sha256)
    os.replace(part, target)


def copy_local(source, target, size=None, sha256=None):
    verify(source, size, sha256)
    if source.resolve() == target.resolve():
        return
    if sha256 and target.is_file():
        # Identical copy already in place (multi-file redeploy/resume):
        # a matching SHA256 is proof enough to skip re-copying gigabytes.
        try:
            verify(target, size, sha256)
            return
        except ValueError:
            pass
    target.parent.mkdir(parents=True, exist_ok=True)
    # Same-volume hardlink avoids re-reading/re-writing gigabytes; the
    # source was already verified above. Cross-volume falls through to copy.
    try:
        if target.exists():
            target.unlink()
        os.link(source, target)
        return
    except OSError:
        pass
    check_space(target, size or source.stat().st_size)
    part = target.with_name(target.name + ".part")
    if part.exists():
        part.unlink()
    total = size or source.stat().st_size
    progress = OneLineProgress("Copying " + target.name)
    try:
        with open(source, "rb") as src, open(part, "xb") as dst:
            received = 0
            progress.show(0, total)
            while True:
                block = src.read(8 * 1024 * 1024)
                if not block:
                    break
                dst.write(block)
                received += len(block)
                progress.show(received, total)
            dst.flush()
            os.fsync(dst.fileno())
    except KeyboardInterrupt:
        progress.finish("Copy cancelled; partial file kept: " + str(part))
        raise
    except BaseException:
        progress.finish()
        raise
    progress.finish()
    verify(part, size or source.stat().st_size, sha256)
    os.replace(part, target)


def model_path(entry):
    p = Path(entry["path"])
    return p if p.is_absolute() else ROOT / p


def model_dir(entry):
    """Folder holding the model: explicit model_dir, else the primary
    file's folder (or the path itself when it already is a folder)."""
    md = entry.get("model_dir")
    if md:
        p = Path(md).expanduser()
        return p if p.is_absolute() else ROOT / p
    p = model_path(entry)
    return p if p.is_dir() else p.parent


def entry_files(entry):
    """[(path, size, sha256)] for a multi-file entry, else None.

    files[].path is stored relative to ROOT (like entry.path); a path
    relative to the model folder is also accepted for hand-written entries.
    Raises ValueError on a malformed files list.
    """
    files = entry.get("files")
    if files is None:
        return None
    if not isinstance(files, list) or not files:
        raise ValueError("files must be a non-empty list")
    out = []
    for item in files:
        if not isinstance(item, dict) or not item.get("path"):
            raise ValueError("each files entry needs a path")
        p = Path(item["path"]).expanduser()
        if not p.is_absolute():
            root_rel = ROOT / p
            if root_rel.exists() or p.parts[:1] == ("models",):
                p = root_rel
            else:
                p = model_dir(entry) / p
        out.append((p, item.get("size"), item.get("sha256")))
    return out


def entry_detail(entry):
    # Second menu row, same style as builtin spec lines.
    if entry.get("detail"):
        return str(entry["detail"])
    kind=entry.get("type"); name=str(entry.get("name") or entry.get("id") or "")
    path=str(entry.get("path") or "")
    m=re.search(r"(Q\d(?:_[A-Z0-9]+)?|IQ\d_[A-Z]+|FP16|FP32|BF16|INT8)",path,re.I)
    quant=m.group(1).upper() if m else ""
    if kind=="text":
        ctx=entry.get("ctx")
        bits=[b for b in (quant, ("ctx %d"%ctx) if ctx else "") if b]
        return "  ".join(bits) or "text"
    if kind=="image":
        bits=[]
        if entry.get("steps"): bits.append("%d steps"%entry["steps"])
        if quant: bits.append(quant)
        return " | ".join(bits) or "image"
    if kind=="video":
        low=(name+" "+path).lower()
        if "minimax" in low: return "video | MiniMax H3"
        if "a14b" in low: return "video | Wan2.2 A14B"
        if "ti2v" in low: return "video | Wan2.2 TI2V-5B"
        return "video"
    return kind or "other"

def entry_state(entry):
    if not isinstance(entry, dict) or not entry.get("type"):
        return "NOT INSTALLED"
    if entry["type"] == "other":
        return "NO ENGINE"
    try:
        # Menu rendering must not hash a 100+ GB model on every key press:
        # existence + recorded size only, for every file of the model.
        files = entry_files(entry)
        if files is not None:
            for path, size, _sha in files:
                verify(path, size)
        else:
            verify(model_path(entry), entry.get("size"))
        # A .gguf primary must at least carry the GGUF magic; a same-
        # size placeholder file is not a model. (Full integrity is the
        # deploy-time SHA256, not rehashed per menu render.)
        primary = model_path(entry)
        if primary.suffix.lower() == ".gguf":
            with open(primary, "rb") as f:
                if f.read(4) != b"GGUF":
                    return "NOT INSTALLED"
        # Sharded GGUF: every shard must exist, not just the first one
        # named in the registry (missing shards are not READY).
        m = re.match(r"^(.+)-(\d{5})-of-(\d{5})(\.gguf)$", primary.name, re.I)
        if m:
            total = int(m.group(3))
            for i in range(1, total + 1):
                shard = primary.with_name(
                    "%s-%05d-of-%05d%s" % (m.group(1), i, total, m.group(4)))
                verify(shard)
        return "READY"
    except (OSError, ValueError, KeyError):
        return "NOT INSTALLED"


def cli_args(entry, prompt=None, input_image=None):
    model = model_path(entry)
    kind = entry["type"]
    mmap = setting("mmap")
    if kind == "text":
        # --no-repack: weight repacking allocates a second full-size CPU
        # buffer (14.4GB for a 32B Q4), defeating mmap streaming on
        # 8/16GB machines; current llama builds reject --mmap/--no-mmap.
        return ["-m", str(model), "--ctx-size", str(entry.get("ctx", 16384)), "--host", "127.0.0.1", "--port", "8765", "--load-mode", "mmap" if mmap else "none", "--no-repack"]
    if kind == "image":
        dimension = IMAGE_SIZES.get(entry.get("tier"), 1024)
        args = (["--diffusion-model"] if entry.get("architecture") == "diffusion" else ["-m"]) + [str(model)]
        for key, flag in (("t5xxl", "--t5xxl"), ("clip_l", "--clip_l"), ("vae", "--vae"), ("llm", "--llm")):
            if entry.get(key):
                cpath = Path(entry[key]).expanduser()
                if not cpath.is_absolute():
                    cpath = ROOT / cpath
                args += [flag, str(cpath)]
        steps = entry.get("steps", IMAGE_STEPS.get(entry.get("tier"), 20))
        args += ["-p", prompt or "a photorealistic portrait, natural light", "-W", str(dimension), "-H", str(dimension), "--steps", str(steps), "--cfg-scale", str(entry.get("cfg", 5))]
        # Extreme-memory planner (menu cap G + actual available, exact
        # segmented VAE, checkpoint); its fallback is segmented, never
        # blend tiling. Custom VAE class unknown: segmented refusal in
        # sd.cpp is explicit, not a silent quality loss.
        try:
            sys.path.insert(0, str(ROOT))
            from runner_integration import planner_args
            args += planner_args("custom", args, str(ROOT), dimension,
                                 dimension, int(steps),
                                 mmap_enabled=bool(mmap))
        except Exception:
            # Fallback must still bound --max-ram (missing = unbounded
            # in sd.cpp, silently lifting the menu-G cap). memory_cap
            # is standalone stdlib; if even it fails, honour an env
            # cap directly as the last resort.
            args += ["--params-backend", "disk", "--vae-segmented"]
            try:
                from memory_cap import fallback_max_ram_args, thread_args
                args += fallback_max_ram_args() + thread_args()
            except Exception:
                raw = (os.environ.get("IMAGE_MEMORY_BUDGET_GB") or "")
                raw = raw.strip().lower()
                for suffix in ("gib", "gb", "g"):
                    if raw.endswith(suffix):
                        raw = raw[:-len(suffix)].strip()
                        break
                try:
                    cap_gib = float(raw)
                except ValueError:
                    cap_gib = 0.0
                if 0 < cap_gib <= 1024:
                    budget = int(cap_gib * 1024 ** 3)
                    runtime = min(min(96 * 1024 ** 2,
                                      max(48 * 1024 ** 2, budget // 12)),
                                  budget // 2)
                    args += ["--max-ram", "%.3f" % max(
                        0.001,
                        int((budget - runtime) / 1024 ** 3 * 1000) / 1000)]
                else:
                    # No readable cap: fail closed, not unbounded.
                    args += ["--max-ram", "0.001"]
                # Threads bounded by the env-cap budget (one per
                # 256MiB); IMAGE_THREADS only within that bound.
                try:
                    _want = int(os.environ.get('IMAGE_THREADS') or 0)
                except ValueError:
                    _want = 0
                _limit = 1   # unknown budget: fail closed
                if 0 < cap_gib <= 1024:
                    _limit = max(1, min(os.cpu_count() or 1,
                                        int(cap_gib * 4)))
                args += ['--threads', str(max(1, min(_want, _limit))
                                          if _want > 0 else _limit)]
            args += ["--mmap" if mmap else "--no-mmap"]
        output = entry["id"] + "-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".png"
        return args + ["-o", str(storage.path("images") / output)]
    if kind == "video":
        # Engine not chosen yet: emit the runner command template only.
        # launch() refuses to run it while video_runner.py is absent, so
        # nothing pretends to generate video.
        output = str(entry.get("id", "video")) + "-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".mp4"
        return [str(ROOT / "video_runner.py"), "--model-dir", str(model_dir(entry)),
                "--prompt", prompt or "a short cinematic video, natural motion",
                "--output", str(storage.path("videos") / output)]
    if kind == "upscale":
        if not input_image:
            raise ValueError("An input image is required")
        src = Path(input_image).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(src)
        return ["-M", "upscale", "-i", str(src), "--upscale-model", str(model), "--upscale-repeats", "1", "--upscale-tile-size", "128"] + _upscale_memory_args() + ["--mmap" if mmap else "--no-mmap", "-o", str(src.with_name(src.stem + "-4x.png"))]
    raise ValueError("Other models need a supported type before they can launch")



def _upscale_memory_args():
    """Menu-G cap bound for ESRGAN upscale (missing --max-ram is
    unbounded in sd.cpp). memory_cap is standalone stdlib; if even it
    fails, honour an env cap directly as the last resort."""
    try:
        from memory_cap import upscale_memory_args
        return upscale_memory_args()
    except Exception:
        args = ["--params-backend", "disk"]
        raw = (os.environ.get("IMAGE_MEMORY_BUDGET_GB") or "").strip().lower()
        for suffix in ("gib", "gb", "g"):
            if raw.endswith(suffix):
                raw = raw[:-len(suffix)].strip()
                break
        try:
            cap_gib = float(raw)
        except ValueError:
            cap_gib = 0.0
        if 0 < cap_gib <= 1024:
            budget = int(cap_gib * 1024 ** 3)
            runtime = min(min(96 * 1024 ** 2,
                              max(48 * 1024 ** 2, budget // 12)),
                          budget // 2)
            args += ["--max-ram", "%.3f" % max(
                0.001, int((budget - runtime) / 1024 ** 3 * 1000) / 1000)]
        else:
            # No readable cap at all: fail closed at the planner
            # floor instead of unbounded (missing --max-ram).
            args += ["--max-ram", "0.001"]
        # Threads bounded by the same budget (one per 256MiB);
        # IMAGE_THREADS honoured only within that bound.
        try:
            want = int(os.environ.get("IMAGE_THREADS") or 0)
        except ValueError:
            want = 0
        limit = 1   # unknown budget: fail closed
        if 0 < cap_gib <= 1024:
            limit = max(1, min(os.cpu_count() or 1, int(cap_gib * 4)))
        args += ["--threads", str(max(1, min(want, limit)) if want > 0 else limit)]
        return args

def engine(kind, dry_run=False):
    if kind == "video":
        # cli_args() supplies video_runner.py as the first argument.
        return sys.executable
    if os.name == "nt":
        import importlib.util
        spec = importlib.util.spec_from_file_location("frw", ROOT / "firstrun-win.py")
        frw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(frw)
        found = frw.find_text_engine() if kind == "text" else frw.find_sd_cli()
        if found and not dry_run:
            found = frw.stage_exe(found)
        return str(found or (ROOT / ("runtime/llama-win/llama-server.exe" if kind == "text" else "runtime/sd-cpp-win/sd-cli.exe")))
    if sys.platform == "darwin":
        import portable_runtime as port
        return str(port.text_binary(dry_run) if kind == "text" else port.sd_binary(dry_run))
    return str(ROOT / ("runtime/llama/llama-server" if kind == "text" else "runtime/sd-cpp/sd-cli"))


def launch(entry, prompt=None, input_image=None, dry_run=False):
    if not dry_run:
        files = entry_files(entry)
        if files is not None:
            for path, size, sha in files:
                verify(path, size, sha)
        else:
            verify(model_path(entry), entry.get("size"), entry.get("sha256"))
        if entry["type"] == "image":
            for key in ("t5xxl", "clip_l", "vae", "llm"):
                if entry.get(key):
                    cpath = Path(entry[key]).expanduser()
                    if not cpath.is_absolute():
                        cpath = ROOT / cpath
                    if not cpath.is_file():
                        raise FileNotFoundError("Companion model missing: " + str(cpath))
    args = [engine(entry["type"], dry_run)] + cli_args(entry, prompt, input_image)
    print("CMD:", subprocess.list2cmdline(args) if os.name == "nt" else " ".join(__import__("shlex").quote(x) for x in args))
    if dry_run:
        return 0
    if entry["type"] == "video" and not (ROOT / "video_runner.py").is_file():
        raise FileNotFoundError(
            "Video engine not installed yet (runner undecided): expected %s. "
            "The model files are registered and verified; generation starts "
            "once a video_runner.py exists. / 视频引擎尚未安装（runner 未定）："
            "缺少 %s，模型文件已登记并校验，装上 video_runner.py 后即可生成。"
            % (ROOT / "video_runner.py", ROOT / "video_runner.py"))
    if not Path(args[0]).is_file():
        raise FileNotFoundError("Engine missing: " + args[0])
    if entry["type"] == "image":
        (storage.path("images")).mkdir(exist_ok=True)
    if entry["type"] == "video":
        (storage.path("videos")).mkdir(parents=True, exist_ok=True)
    if entry.get("auto_swap"):
        if os.name == "nt":
            import importlib.util
            spec = importlib.util.spec_from_file_location("frw", ROOT / "firstrun-win.py")
            frw = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(frw)
            if not frw.load_settings()["auto_swap"]:
                subprocess.run([sys.executable, str(ROOT / "firstrun-win.py"), "--set-auto-swap", "on"], check=True)
            ram, commit, recommended = frw.pagefile_info()
            if (commit or 0) < (ram or 0) + recommended * 0.8:
                subprocess.run([sys.executable, str(ROOT / "firstrun-win.py"), "--apply-pagefile"], check=True)
        elif sys.platform == "darwin":
            print("macOS swap is managed by the system; check available disk space and memory pressure.")
        else:
            subprocess.run([sys.executable, str(ROOT / "firstrun.py"), "--ensure-swap"], check=True)
    exclusive_started = False
    try:
        if entry.get("exclusive") and sys.platform == "linux":
            state = storage.path("config/exclusive-state.json")
            if not state.exists():
                subprocess.run([sys.executable, str(ROOT / "exclusive.py"), "on"], check=True)
                exclusive_started = True
        rc = subprocess.call(args, cwd=str(ROOT if entry["type"] == "video" else Path(args[0]).parent))
        if entry["type"] == "image":
            out = args[args.index("-o") + 1]
            print(("DONE: " if rc == 0 and Path(out).is_file() else "FAILED rc=%d " % rc) + out, flush=True)
        if entry["type"] == "video":
            out = args[args.index("--output") + 1]
            print(("DONE: " if rc == 0 and Path(out).is_file() else "FAILED rc=%d " % rc) + out, flush=True)
        return rc
    finally:
        if exclusive_started:
            subprocess.run([sys.executable, str(ROOT / "exclusive.py"), "off"], check=False)


def ask(label, default=""):
    label = tr(label)
    prompt = "%s [%s]: " % (label, default) if default != "" else label + ": "
    if ui_text.text_width(prompt) > max(20, ui_text.terminal_columns() - 1):
        ui_text.print_wrapped(prompt.rstrip())
        prompt = "> "
    value = input(prompt).strip()
    return value or str(default)


def checkbox(label, default):
    while True:
        value = ask(("[x] " if default else "[ ] ") + label + " (Space/y/n)", "y" if default else "n").lower()
        if value in ("y", "yes", " "):
            return True
        if value in ("n", "no"):
            return False


def choose_flags():
    labels = ["Add to menu", "Apply mmap", "Apply auto swap", "Apply exclusive mode (Linux only)",
              "Download/copy now (otherwise register only)"]
    checks = [True, setting("mmap"), setting("auto_swap"), False, True]
    while True:
        print("\n选项：输入编号切换勾选；回车继续" if LANG=='zh' else "\nOptions: type a number to toggle its checkbox; Enter to continue")
        for i, (label, on) in enumerate(zip(labels, checks), 1):
            print(" %d  [%s] %s" % (i, "x" if on else " ", tr(label)))
        choice = input("> ").strip().lower()
        if not choice:
            return checks
        if choice == "q":
            raise ValueError("Cancelled")
        if choice.isdigit() and 1 <= int(choice) <= len(checks):
            checks[int(choice)-1] = not checks[int(choice)-1]


def _plan_item(source, size=None, sha256=None):
    url = source_url(source)
    return {"source": source, "url": url,
            "local": None if url else Path(source).expanduser().resolve(),
            "rel": source_relpath(source), "size": size, "sha256": sha256}


def build_plan(source, extra_files=()):
    """Ordered file plan for one model: primary file first.

    The main source may be a local folder (expanded recursively, subpaths
    preserved, largest file becomes the primary); extra sources are single
    files/URLs added beside it. Returns (plan, folder_source).
    """
    folder = None
    if not source_url(source):
        candidate = Path(source).expanduser()
        if candidate.is_dir():
            folder = candidate.resolve()
    if folder is not None:
        plan = []
        for path in sorted(folder.rglob("*")):
            if path.is_symlink():
                raise ValueError("Symlink in model folder: " + str(path))
            if not path.is_file() or path.name.endswith(".part"):
                continue
            plan.append({"source": str(path), "url": None, "local": path.resolve(),
                         "rel": path.relative_to(folder).as_posix(),
                         "size": path.stat().st_size, "sha256": None})
        if not plan:
            raise ValueError("Model folder is empty: " + str(folder))
        # Primary = largest component (the diffusion transformer, usually).
        plan.sort(key=lambda item: -item["size"])
        primary, rest = plan[0], sorted(plan[1:], key=lambda item: item["rel"])
        plan = [primary] + rest
    else:
        plan = [_plan_item(source)]
    for extra in extra_files or ():
        if not source_url(extra) and Path(extra).expanduser().is_dir():
            raise ValueError("Additional source is a folder; use it as the main source instead: " + extra)
        plan.append(_plan_item(extra))
    seen = {}
    for item in plan:
        key = item["rel"].lower()  # Windows/macOS filesystems fold case
        if key in seen:
            raise ValueError("Two sources map to the same model file: %s and %s"
                             % (seen[key], item["source"]))
        seen[key] = item["source"]
    return plan, folder


def wizard():
    print("部署新模型  |  回车接受默认值\n" if LANG=='zh' else "DEPLOY NEW MODEL  |  Enter accepts defaults\n")
    source = ask("Local file, folder, URL, or hf://owner/repo/path")
    if not source:
        return 2
    is_folder = not source_url(source) and Path(source).expanduser().is_dir()
    detected = detect(filename(source), None if is_folder or source_url(source) else Path(source))
    print("检测到的类型：" if LANG=='zh' else "Detected type:", detected)
    kind = ask("Type (text/image/upscale/video/other)", detected).lower()
    if kind not in TYPES:
        raise ValueError("Invalid model type")
    extra_files = []
    if kind == "video" and not is_folder:
        # Video models are multi-file: keep asking until an empty line.
        while True:
            extra = ask("Additional model file (local path, URL, or hf://owner/repo/path; empty to finish)")
            if not extra:
                break
            extra_files.append(extra)
    name = ask("Display name", filename(source) if is_folder else Path(filename(source)).stem)
    add, mmap, swap, exclusive, now = choose_flags()
    tier = ask("Image tier (fast/balanced/max)", "balanced") if kind == "image" else None
    if tier and tier not in ("fast", "balanced", "max"):
        raise ValueError("Image tier must be fast, balanced or max")
    architecture = ask("Image format (checkpoint/diffusion)", image_architecture(filename(source))) if kind == "image" else None
    if architecture and architecture not in ("checkpoint", "diffusion"):
        raise ValueError("Image format must be checkpoint or diffusion")
    steps = ask("Image steps", IMAGE_STEPS[tier]) if kind == "image" else None
    cfg = ask("Image CFG", "1" if architecture == "diffusion" else "5") if kind == "image" else None
    ctx = ask("Text context", "16384") if kind == "text" else None
    companions = {}
    if kind == "image" and architecture == "diffusion":
        print("如该架构需要，请输入配套模型本地路径/URL/hf://（会下载/复制到 U 盘模型目录）：" if LANG=='zh' else "Companion local path/URL/hf:// if required (downloaded/copied beside the model):")
        companions = {key: ask(key) for key in ("t5xxl", "clip_l", "vae", "llm")}
    # Expected size/SHA256 describe the primary file; a folder source has
    # per-file values computed during deploy instead.
    size = ask("Expected bytes (optional)") if not is_folder else None
    sha = ask("SHA256 (optional)") if not is_folder else None
    options = dict(source=source, extra_files=extra_files, type=kind, name=name, add_to_menu=add, mmap=mmap,
                   auto_swap=swap, exclusive=exclusive, tier=tier, architecture=architecture, steps=steps, cfg=cfg,
                   ctx=ctx, size=size, sha256=sha, now=now, **companions)
    return deploy(options)


def deploy(o, dry_run=False):
    source = o["source"]
    name = filename(source)
    plan, folder = build_plan(source, o.get("extra_files"))
    primary = plan[0]
    kind = o.get("type") or detect(name, None if folder else primary["local"])
    if kind not in TYPES:
        raise ValueError("Invalid model type")
    default_name = name if folder else Path(name).stem
    ident = re.sub(r"[^a-z0-9]+", "-", (o.get("name") or default_name).lower()).strip("-")[:48]
    if not ident:
        raise ValueError("Display name needs letters or digits")
    now = o.get("now", True)
    target_dir = ROOT / "models/custom" / ident
    target = target_dir / primary["rel"]
    size = int(o["size"]) if o.get("size") else None
    sha = o.get("sha256") or None
    if sha and not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
        raise ValueError("SHA256 must be 64 hexadecimal characters")
    if folder and (size is not None or sha):
        raise ValueError("--size/--sha256 describe a single primary file; "
                         "folder sources record per-file size/SHA256 automatically")
    if size is not None: primary["size"] = size
    if sha: primary["sha256"] = sha.lower()
    existing = registry()
    prior = next((e for e in existing if isinstance(e, dict) and e.get("id") == ident), None)
    prior_path = Path(prior["path"]) if prior and prior.get("path") else None
    prior_on_usb = bool(prior_path and (not prior_path.is_absolute()
                                        or ROOT in prior_path.resolve().parents))
    if prior is not None and prior_on_usb and entry_state(prior) == "READY" and admin.visible('custom:'+ident):
        raise ValueError("A model with this display name is already registered and installed")
    if prior is not None and not now:
        admin.restore('custom:'+ident)
        print('模型已恢复到菜单：' if LANG=='zh' else 'Model restored to menu:', ident)
        return 0
    # prior but NOT INSTALLED + download now: fall through and (re)deploy
    # into the same folder, replacing the registry entry below.
    if now:
        for item in plan:
            if not item["url"] and not item["local"].is_file():
                raise FileNotFoundError(item["local"])
    multi = kind == "video" or len(plan) > 1
    if multi:
        # Record every file with size+SHA256: from the local source when
        # present, otherwise filled in after download/copy below.
        for item in plan:
            if item["local"] is not None and item["local"].is_file():
                if item["size"] is None:
                    item["size"] = item["local"].stat().st_size
                if not item["sha256"]:
                    item["sha256"] = digest(item["local"])
    def portable(path):
        # Register-only sources already on the AI volume must stay portable:
        # record ROOT-relative paths, never the mount point of the machine
        # that happened to register them (WSL/Pengwin/host paths differ).
        try:
            return Path(path).resolve().relative_to(ROOT.resolve()).as_posix()
        except ValueError:
            return str(path)
    def recorded_path(item):
        if now or item["url"]:
            return (target_dir / item["rel"]).relative_to(ROOT).as_posix()
        return portable(item["local"])
    entry = {"id": ident, "name": o.get("name") or default_name, "type": kind,
             "source": source, "path": recorded_path(primary),
             "add_to_menu": bool(o.get("add_to_menu", True)), "mmap": bool(o.get("mmap", setting("mmap"))),
             "auto_swap": bool(o.get("auto_swap", setting("auto_swap"))), "exclusive": bool(o.get("exclusive", False))}
    if multi:
        if now or primary["url"]:
            entry["model_dir"] = target_dir.relative_to(ROOT).as_posix()
        elif folder:
            entry["model_dir"] = portable(folder)
        else:
            entry["model_dir"] = portable(primary["local"].parent)
        entry["files"] = []
        for item in plan:
            record = {"path": recorded_path(item)}
            if item["size"] is not None: record["size"] = item["size"]
            if item["sha256"]: record["sha256"] = item["sha256"]
            entry["files"].append(record)
    if primary["size"] is not None and (multi or size is not None):
        entry["size"] = primary["size"]
    if primary["sha256"] and (multi or sha):
        entry["sha256"] = primary["sha256"]
    if kind == "text": entry["ctx"] = int(o.get("ctx") or 16384)
    if kind == "image":
        tier = o.get("tier") or "balanced"
        architecture = o.get("architecture") or image_architecture(name)
        entry.update(tier=tier, architecture=architecture,
                     steps=int(o.get("steps") or IMAGE_STEPS[tier]), cfg=float(o.get("cfg") or (1 if architecture == "diffusion" else 5)))
        for key in ("t5xxl", "clip_l", "vae", "llm"):
            if o.get(key):
                value = str(o[key])
                if o.get("now", True) and not dry_run:
                    # Companion files travel with the USB copy: download/copy
                    # them beside the model and store a relative path.
                    ctarget = target_dir / filename(value)
                    curl = source_url(value)
                    if curl:
                        download(curl, ctarget)
                    else:
                        csrc = Path(value).expanduser().resolve()
                        if csrc != ctarget.resolve():
                            copy_local(csrc, ctarget)
                    entry[key] = ctarget.relative_to(ROOT).as_posix()
                else:
                    entry[key] = value if source_url(value) else str(Path(value).expanduser().resolve())
    if dry_run:
        print(json.dumps(entry, indent=2, ensure_ascii=False))
        print("DRY-RUN: no download, copy, or registration")
        return 0
    if now:
        # Whole-model space precheck (known sizes only), so a multi-file
        # deploy fails before filling the disk halfway through the set.
        needed = 0
        for item in plan:
            if item["size"] is None:
                continue
            dest = target_dir / item["rel"]
            have = dest.stat().st_size if dest.is_file() else 0
            part = dest.with_name(dest.name + ".part")
            if not have and part.is_file():
                have = min(part.stat().st_size, item["size"])
            needed += max(0, item["size"] - have)
        check_space(target_dir / "model-files", needed)
        for index, item in enumerate(plan):
            dest = target_dir / item["rel"]
            if item["url"]:
                download(item["url"], dest, item["size"], item["sha256"])
            else:
                copy_local(item["local"], dest, item["size"], item["sha256"])
            verify(dest, item["size"], item["sha256"])
            if multi:
                # Fill in whatever the source could not tell us up front
                # (e.g. a URL download with no declared size/SHA256).
                record = entry["files"][index]
                record["size"] = dest.stat().st_size
                if not record.get("sha256"):
                    record["sha256"] = digest(dest)
        if multi:
            entry["size"] = entry["files"][0]["size"]
            entry["sha256"] = entry["files"][0]["sha256"]
    kept = [e for e in existing if not (isinstance(e, dict) and e.get("id") == ident)]
    atomic_bytes(REGISTRY, (json.dumps(kept + [entry], ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    admin.restore('custom:'+ident)
    print("已登记：" if LANG=='zh' else "Registered:", entry["name"], "|", entry_state(entry))
    return 0


def main():
    global LANG
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--lang',choices=('zh','en'))
    p.add_argument("source", nargs="?",
                   help="local file/folder, URL, or hf://owner/repo/path")
    p.add_argument("--file", dest="extra_files", action="append", default=[],
                   metavar="SOURCE",
                   help="additional model file (local path, URL, or "
                        "hf://owner/repo/path); repeat for multi-file models")
    p.add_argument("--type", choices=TYPES)
    p.add_argument("--name")
    p.add_argument("--size", type=int)
    p.add_argument("--sha256")
    p.add_argument("--ctx", type=int)
    p.add_argument("--tier", choices=("fast", "balanced", "max"))
    p.add_argument("--architecture", choices=("checkpoint", "diffusion"))
    p.add_argument("--steps", type=int)
    p.add_argument("--cfg", type=float)
    for key in ("t5xxl", "clip_l", "vae", "llm"):
        p.add_argument("--" + key)
    for key in ("mmap", "auto-swap", "exclusive", "add-to-menu"):
        p.add_argument("--" + key, choices=("on", "off"))
    p.add_argument("--register-only", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--list", action="store_true")
    p.add_argument("--launch")
    p.add_argument("--prompt")
    p.add_argument("--input-image")
    args = p.parse_args()
    if args.lang:
        LANG=args.lang
    else:
        try: LANG=json.loads(storage.path('memory/settings.json').read_text(encoding='utf-8')).get('ui','zh')
        except (OSError,ValueError): LANG='zh'
    if args.list:
        for e in registry():
            # One malformed entry must not blank every menu's model list;
            # tabs/newlines in a display name would break the row format.
            if not isinstance(e, dict) or not e.get("id") or not e.get("type"):
                continue
            if e.get("add_to_menu", True) and admin.visible('custom:'+e['id']):
                label = re.sub(r"[\t\r\n]+", " ", str(e.get("name") or e["id"]))
                print("%s\t%s\t%s\t%s\t%s" % (e["id"], e["type"], label, entry_state(e), re.sub(r"[\t\r\n]+"," ",entry_detail(e))))
        return 0
    if args.launch:
        e = next((e for e in registry() if isinstance(e, dict) and e.get("id") == args.launch), None)
        if e is None:
            raise ValueError("Unknown model: " + args.launch)
        return launch(e, args.prompt, args.input_image, args.dry_run)
    if not args.source:
        return wizard()
    o = vars(args)
    for key in ("mmap", "auto_swap", "exclusive", "add_to_menu"):
        if o[key] is not None: o[key] = o[key] == "on"
    o = {k: v for k, v in o.items() if v is not None}
    o["now"] = not args.register_only
    return deploy(o, args.dry_run)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\r\x1b[K已取消。" if LANG=='zh' else "\r\x1b[KCancelled.")
        sys.exit(130)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print("失败：" if LANG=='zh' else "FAILED:", exc, file=sys.stderr)
        sys.exit(1)
