#!/usr/bin/env python3
"""Native Windows/macOS sd-cli runner with the Linux run-image.sh output contract."""
import datetime
import os
from pathlib import Path
import shlex
import subprocess
import sys

import portable_runtime as port
import local_storage as storage
from image_specs import TIERS

ROOT = port.ROOT


def quote(cmd):
    return subprocess.list2cmdline(cmd) if port.WINDOWS else shlex.join(cmd)


def apply_cfg_override(args):
    """IMAGE_CFG (compiler/profile cfg) replaces the tier's fixed
    --cfg-scale in place; never append a duplicate flag."""
    raw = os.environ.get("IMAGE_CFG")
    if not raw:
        return args
    cfg = float(raw)
    if not 0 < cfg <= 100:
        raise ValueError("IMAGE_CFG must be >0 and <=100")
    out = list(args)
    for i, tok in enumerate(out[:-1]):
        if tok == "--cfg-scale":
            out[i + 1] = str(cfg)
            return out
    return out + ["--cfg-scale", str(cfg)]


def command(tier, prompt, width, height, steps, output, dry_run=False):
    if tier not in TIERS:
        raise ValueError("Unknown image tier: " + tier)
    args = []
    for token in TIERS[tier][1]:
        args.append(str(ROOT / token) if token.startswith("models/") else token)
    args += ["-p", prompt, "-n", os.environ.get("IMAGE_NEGATIVE", "bad hands, bad anatomy, ugly, deformed, blurry"),
             "-W", str(width), "-H", str(height), "--steps", str(steps)]
    # Extreme-memory planner: placement/budget/tiling args derived from the
    # actual machine and model files; falls back to the old fixed flags
    # (--params-backend disk --vae-tiling + mmap switch) on any failure.
    # IMAGE_THREADS is honoured by planner_args within the budget
    # bound; do not append it here (unbounded duplicate).
    from runner_integration import planner_args
    args += planner_args(tier, TIERS[tier][1], str(ROOT),
                         int(width), int(height), int(steps),
                         mmap_enabled=bool(port.settings()["mmap"]))
    if os.environ.get("IMAGE_INIT_IMG"):
        init = Path(os.environ["IMAGE_INIT_IMG"]).expanduser()
        if not dry_run and not init.is_file():
            raise ValueError("init image missing: " + str(init))
        strength = float(os.environ.get("IMAGE_STRENGTH", "0.75"))
        if not 0 <= strength <= 1:
            raise ValueError("IMAGE_STRENGTH must be 0..1")
        args += ["--init-img", str(init), "--strength", str(strength)]
    args = apply_cfg_override(args)
    if os.environ.get("IMAGE_SEED"):
        args += ["--seed", os.environ["IMAGE_SEED"]]
    return [str(port.sd_binary(dry_run))] + args + ["-o", str(output)]


def run_sd(args, log, dry_run):
    if dry_run:
        print("DRY-RUN:", quote(args), flush=True)
        return 0
    if not Path(args[0]).is_file():
        print("FAILED: sd-cli missing:", args[0], flush=True)
        return 1
    with log.open("ab") as f:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                cwd=str(Path(args[0]).parent), **port.popen_session_kwargs())
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            f.write(chunk)
            f.flush()
        return proc.wait()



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
        return args

def upscale(src, output, factor, log, dry_run):
    if factor not in (2, 4, 8, 16):
        print("FAILED upscale factor must be 2, 4, 8 or 16", flush=True)
        return 2
    model = ROOT / "models/upscaler/4x-UltraSharp.pth"
    ident = os.environ.get("AI_CUSTOM_UPSCALE_ID")
    if ident:
        entry = port.custom_model(ident, "upscale")
        if entry is None:
            print("FAILED: custom upscaler missing", flush=True)
            return 1
        model = Path(entry["path"])
        if not model.is_absolute():
            model = ROOT / model
    if not dry_run and not model.is_file():
        print("FAILED upscale model missing:", model, flush=True)
        return 1
    half = factor in (2, 8)
    tmp = output.with_name(output.stem + "-tmp.png") if half else output
    args = [str(port.sd_binary(dry_run)), "-M", "upscale", "-i", str(src),
            "--upscale-model", str(model), "--upscale-repeats", "2" if factor in (8, 16) else "1",
            "--upscale-tile-size", "128"] + _upscale_memory_args() + ["--mmap" if port.settings()["mmap"] else "--no-mmap", "-o", str(tmp)]
    rc = run_sd(args, log, dry_run)
    if rc == 0 and half:
        half_cmd = [sys.executable, "-B", str(ROOT / "png_half.py"), str(tmp), str(output)]
        if dry_run:
            print("DRY-RUN:", quote(half_cmd), flush=True)
        else:
            rc = subprocess.call(half_cmd)
            if rc == 0:
                try: tmp.unlink()
                except OSError: pass
    print(("UPSCALED: " if rc == 0 else "FAILED upscale rc=%d " % rc) + str(output), flush=True)
    return rc


def main(argv):
    dry_run = bool(os.environ.get("IMAGE_DRY_RUN")) or "--dry-run" in argv
    argv = [x for x in argv if x != "--dry-run"]
    tier = argv[0] if argv else "fast"
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    log = storage.path("logs") / ("image-" + stamp + ".log")
    if not dry_run:
        log.parent.mkdir(parents=True, exist_ok=True)
        (storage.path("images")).mkdir(parents=True, exist_ok=True)
    print("LOG:", log, flush=True)
    if tier == "upscale":
        if len(argv) < 2:
            raise SystemExit("Usage: portable_image_runner.py upscale INPUT [OUTPUT] [FACTOR]")
        src = Path(argv[1])
        factor = int(argv[3]) if len(argv) > 3 else int(os.environ.get("IMAGE_UPSCALE_FACTOR", "4"))
        output = storage.host_output(argv[2], ROOT) if len(argv) > 2 else storage.path("images") / (src.stem + "-%dx.png" % factor)
        if not dry_run and not src.is_file():
            print("FAILED input image missing:", src, flush=True)
            return 1
        return upscale(src, output, factor, log, dry_run)
    if tier not in TIERS:
        raise SystemExit("Unknown tier: " + tier)
    prompt = argv[1] if len(argv) > 1 else "a photorealistic portrait, natural light"
    width = argv[2] if len(argv) > 2 else "1024"
    height = argv[3] if len(argv) > 3 else "1024"
    steps = argv[4] if len(argv) > 4 else TIERS[tier][0]
    output = storage.path("images") / (tier + "-" + stamp + ".png")
    print("Tier: %s  Size: %sx%s  Output: %s" % (tier, width, height, output), flush=True)
    rc = run_sd(command(tier, prompt, width, height, steps, output, dry_run), log, dry_run)
    if rc == 0 and os.environ.get("IMAGE_UPSCALE") == "1":
        factor = int(os.environ.get("IMAGE_UPSCALE_FACTOR", "4"))
        return upscale(output, output.with_name(output.stem + "-%dx.png" % factor), factor, log, dry_run)
    print(("DONE: " if rc == 0 and (dry_run or output.is_file()) else "FAILED rc=%d " % rc) + str(output), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
