"""Planner integration layer shared by both Vagabrain image runners.

Replaces the fixed flags both runners used to append

    --params-backend disk --vae-tiling        (run-image.sh, Linux)
    --params-backend disk --mmap/--no-mmap --vae-tiling
                                              (portable_image_runner.py,
                                               Windows/macOS)

with planner-generated placement/budget/tiling arguments derived from
the actual machine and the actual model files on disk. Everything else
about the runners is untouched: same tier tokens, same prompt/size/
steps/cfg, same output/log contract, same menu behaviour.

Parity rules (three OSes identical):
- mmap setting from memory-settings.json is preserved as --mmap/--no-mmap.
- IMAGE_THREADS (explicit user/menu choice) wins over planner threads
  within the budget bound (one thread per 256MiB, never above CPU
  count); runners must not append it themselves.
- Memory cap: menu setting G (persisted in host localai
  config/memory-settings.json) chooses a maximum; effective budget is
  min(cap, actual available - reserve), no cap fills actual available
  memory, and only-1GB-left still runs. IMAGE_MEMORY_BUDGET_GB env
  overrides the saved setting ("auto"/"0" forces automatic).
- If planning fails for any reason, fall back to the old fixed flags so
  generation never breaks because of the planner -- but the fallback
  still carries a --max-ram bound from the user cap / actual available
  memory, so a planner failure can never silently lift the memory cap
  (sd.cpp treats a missing --max-ram as unbounded).
- Zero quality loss: planner args only move bytes between RAM cache and
  storage streaming; quantization/steps/resolution/cfg/sampler are the
  tier's original values and are never rewritten here.

CLI (for run-image.sh):
    python3 runner_integration.py --root "$ROOT" --tier pixelwave \
        --width "$W" --height "$H" --steps "$steps" \
        --mmap 1 --format shell -- <tier tokens...>
prints one shell-quoted argument line; bash reads it with
    read -r -a planner_args <<< "$(...)"
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import time
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from memory_cap import (bounded_thread_count,            # noqa: E402
                        resolve_cap_bytes)
from memory_planner import (DeviceProbe, NoFeasibleBudget,  # noqa: E402
                            make_plan, probe_device,
                            runtime_reserve_bytes, sd_cli_args,
                            usable_bytes)
from model_scan import scan_tokens                      # noqa: E402

# Fallback keeps zero-quality-loss: exact segmented VAE, never blend tiling.
FIXED_FALLBACK = ["--params-backend", "disk", "--vae-segmented"]

# Tiers whose VAE has no segmented exact decode in sd.cpp yet: emitting
# --vae-segmented makes decode refuse outright (vae.hpp default), so the
# run would fail after sampling. Lustify is Krea2 with a Wan2.1 VAE
# (vae_kind=WAN -> WanVAERunner, no decode_segmented override; verified
# in src/dgl/models/component_builders.cpp + src/model/vae/). For these
# tiers omit the flag: monolithic decode is exact (full-extent norms),
# it just does not bound VAE workspace. Remove a tier here only when its
# VAE class gains a byte-identical segmented decode.
SEGMENTED_UNSUPPORTED_TIERS = {"lustify"}


def _fallback_args(cap_bytes, device, root):
    """Fixed fallback flags plus a --max-ram bound.

    Budget semantics match the planner: min(user cap if set, actual
    available - reserve); --max-ram leaves the unmanaged runtime
    reserve inside that budget. If neither a cap nor a memory probe is
    available (or nothing is actually available, so min(cap, 0 usable)
    = 0) the bound fails closed at the planner's 0.001GiB floor:
    omitting --max-ram is unbounded in sd.cpp and would lift even a
    set cap exactly when memory is scarcest.
    """
    args = list(FIXED_FALLBACK)
    budget = cap_bytes
    dev = device
    if dev is None:
        try:
            dev = probe_device(root)
        except Exception:
            dev = None
    if dev is not None:
        # Same invariant as make_plan: available never exceeds total
        # (macOS vm_stat subset double-count), fallback included.
        avail = max(0, dev.memory.available_bytes)
        if dev.memory.total_bytes > 0:
            avail = min(avail, dev.memory.total_bytes)
        usable = usable_bytes(avail)
        budget = min(budget, usable) if budget else usable
    if budget and budget > 0:
        runtime = min(runtime_reserve_bytes(budget), budget // 2)
        max_ram_bytes = budget - runtime
        # Floor to milli-GiB, never 0 (0 = unbounded in sd.cpp).
        max_ram_gib = max(0.001, int(max_ram_bytes / 1024 ** 3 * 1000) / 1000)
    else:
        max_ram_gib = 0.001   # fail closed, see docstring
    args += ["--max-ram", "%.3f" % max_ram_gib]
    cpu_count = dev.cpu_count if dev is not None else None
    return args, budget, cpu_count


def _inside_root(path, root) -> bool:
    """True if `path` resolves inside the program root / model store.

    Scratch, checkpoint and resume dirs must stay host-local: the model
    store may be read-only (Pengwin/OmniMount) and SSD writes are
    forbidden outside the batched WSL2 deploy path. Compare resolved
    paths, not lexical ones -- a symlink/junction pointing into the
    root (or a root reached through one) must not bypass the guard,
    and Windows paths compare case-insensitively (normcase). Anything
    unresolvable fails closed (treated as inside, flag omitted);
    different Windows drives are genuinely outside.
    """
    try:
        target = os.path.normcase(os.path.realpath(path))
        base = os.path.normcase(os.path.realpath(root))
    except Exception:
        return True
    try:
        return os.path.commonpath([target, base]) == base
    except ValueError:
        return False   # different drives: cannot be inside


def _strip_segmented(args):
    cleaned, skip = [], False
    for tok in args:
        if skip:
            skip = False
            continue
        if tok == "--vae-segmented":
            continue
        if tok == "--vae-workspace-mb":
            skip = True
            continue
        cleaned.append(tok)
    return cleaned


def _safe_dirname(name) -> str:
    """One safe path component for a tier/run name.

    Tier normally comes from the fixed menu table, but the CLI and
    custom-model paths pass it through unchecked: a tier of "../.."
    moved the checkpoint parent up to the localai root, so the
    finished-sibling prune below rmtree'd arbitrary localai dirs
    carrying a finished manifest.json, and the fresh checkpoint dir
    escaped host localai entirely (an absolute tier discards the
    parent in os.path.join). Keep [A-Za-z0-9._-], replace the rest,
    strip leading/trailing dots (Windows also strips trailing
    dots/spaces; reserved device names get a suffix), and fall back
    to "custom" when nothing usable remains. Keep in sync with
    localai_dirs.safe_dirname.
    """
    cleaned = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                      else "_" for ch in str(name or ""))
    cleaned = cleaned.strip(". ")
    if not cleaned:
        return "custom"
    if cleaned.split(".")[0].upper() in (
            "CON", "PRN", "AUX", "NUL",
            "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7",
            "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5",
            "LPT6", "LPT7", "LPT8", "LPT9"):
        cleaned += "_"
    return cleaned


def latest_unfinished_checkpoint(tier: str, env=None) -> Optional[str]:
    """Newest unfinished host-local checkpoint dir for a tier, or None."""
    env = os.environ if env is None else env
    localai = env.get("LOCALAI_HOME") or os.path.join(
        os.path.expanduser("~"), "localai")
    parent = os.path.join(localai, "checkpoints", "image",
                          _safe_dirname(tier))
    best, best_mtime = None, -1.0
    try:
        names = os.listdir(parent)
    except OSError:
        return None
    for name in names:
        sib = os.path.join(parent, name)
        manifest = os.path.join(sib, "manifest.json")
        try:
            with open(manifest, encoding="utf-8") as fh:
                if json.load(fh).get("finished"):
                    continue
            mtime = os.path.getmtime(manifest)
        except Exception:
            continue
        if mtime > best_mtime:
            best, best_mtime = sib, mtime
    return best


def planner_args(tier: str, tier_tokens: Sequence[str], root: str,
                 width: int, height: int, steps: int,
                 mmap_enabled: bool = True,
                 device: Optional[DeviceProbe] = None,
                 env=None,
                 settings_path: Optional[str] = None) -> list:
    """sd-cli placement args for one image run (planner or fallback)."""
    env = os.environ if env is None else env
    try:
        cap_bytes = resolve_cap_bytes(env, settings_path)
    except Exception:
        cap_bytes = None
    try:
        scan = scan_tokens(tier_tokens, root=root, name=tier,
                           width=width, height=height, steps=steps)
        if scan.spec.total_bytes <= 0:
            raise ValueError("no model files found to plan against")
        if scan.missing:
            # Planning against a partial component set understates the
            # model (e.g. diffusion absent, VAE present) and can pick
            # resident placement the real weights would blow past.
            # Bounded fixed fallback instead.
            raise ValueError("model components missing: %s"
                             % ", ".join(scan.missing))
        dev = device if device is not None else probe_device(root)
        # Resident compiler mmap pages count as reclaimable (best effort).
        reclaimable = 0
        try:
            import compiler_resident
            localai = env.get("LOCALAI_HOME") or os.path.join(
                os.path.expanduser("~"), "localai")
            if cap_bytes is None and tier != "pixelwave":
                reclaimable = compiler_resident.reclaimable_bytes(localai)
        except Exception:
            reclaimable = 0
        plan = make_plan(dev, scan.spec,
                         budget_override_bytes=cap_bytes,
                         reclaimable_bytes=reclaimable)
        # Compute backend: explicit env wins; a probed discrete NVIDIA
        # GPU means the sd-cli build should run on cuda0 (params still
        # stream per plan), otherwise CPU (NAS/Mac default).
        backend = env.get("VAGABRAIN_SD_BACKEND") or (
            "cuda0" if dev.vram_bytes else "cpu")
        args = sd_cli_args(plan, backend=backend)
        budget_bytes, cpu_count = plan.budget_bytes, dev.cpu_count
    except NoFeasibleBudget:
        raise
    except Exception as exc:
        # A capped run (or PixelWave gate) must never turn a planner
        # refusal/scan failure into an unbounded fallback.
        if cap_bytes is not None or tier == "pixelwave":
            raise NoFeasibleBudget(
                "cannot verify image memory plan") from exc
        args, budget_bytes, cpu_count = _fallback_args(
            cap_bytes, device, root)
    if tier in SEGMENTED_UNSUPPORTED_TIERS:
        args = _strip_segmented(args)
    # Exact segmented VAE spills intermediates to host-local scratch,
    # never the model store. Skip the flag if the only candidate would
    # land inside the program root (segmented stays exact in RAM).
    if "--vae-segmented" in args and "--vae-scratch-dir" not in args:
        scratch = env.get("VAGABRAIN_SCRATCH_DIR")
        if not scratch:
            localai = env.get("LOCALAI_HOME") or os.path.join(
                os.path.expanduser("~"), "localai")
            scratch = os.path.join(localai, "scratch", "image", "vae")
        inside_root = _inside_root(scratch, root)
        if not inside_root:
            args += ["--vae-scratch-dir", scratch]
        elif "--disable-prefetch" in args:
            raise NoFeasibleBudget(
                "bounded decode requires host scratch outside model root")
    # Latent checkpoint/resume: every run gets a fresh host-local
    # checkpoint dir (sd.cpp refuses a dir already holding a checkpoint;
    # an interrupted run is continued with --resume-from <that dir>).
    # IMAGE_CHECKPOINT=off/0 disables; IMAGE_CHECKPOINT_DIR pins the dir
    # (caller then owns emptiness). Never inside the program root/SSD.
    # Finished sibling checkpoints are pruned so dirs do not accumulate;
    # unfinished ones are kept for resume.
    # Resume entry (otherwise checkpoints are write-only from the menu):
    # IMAGE_RESUME_FROM=<dir> continues that exact checkpoint;
    # IMAGE_RESUME=latest continues the newest unfinished checkpoint of
    # this tier. Resume emits --resume-from only (sd.cpp then writes
    # further checkpoints into the same dir). Parameter mismatch is
    # refused by sd.cpp itself, never silently restarted here. A resume
    # target without a manifest falls back to a fresh checkpoint dir.
    resume = env.get("IMAGE_RESUME_FROM")
    if not resume and str(env.get("IMAGE_RESUME", "")).lower() == "latest":
        resume = latest_unfinished_checkpoint(tier, env)
    if resume and os.path.isfile(os.path.join(resume, "manifest.json")):
        inside_root = _inside_root(resume, root)
        if not inside_root and "--resume-from" not in args:
            args += ["--resume-from", resume]
            resume = None  # handled; skip fresh checkpoint below
        else:
            resume = None
    else:
        resume = None
    if "--resume-from" not in args and \
            str(env.get("IMAGE_CHECKPOINT", "")).lower() not in ("off", "0", "no"):
        ckpt = env.get("IMAGE_CHECKPOINT_DIR")
        if not ckpt:
            localai = env.get("LOCALAI_HOME") or os.path.join(
                os.path.expanduser("~"), "localai")
            parent = os.path.join(localai, "checkpoints", "image",
                                  _safe_dirname(tier))
            # Microsecond + pid: second-resolution names collide when
            # the same long-lived process (image_chat resident path,
            # quick failure retry) plans two runs within one second,
            # and sd.cpp refuses a checkpoint dir already in use.
            now = time.time()
            ckpt = os.path.join(
                parent, time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
                + "-%06d-%d" % (int(now % 1 * 1_000_000), os.getpid()))
            try:
                for name in os.listdir(parent):
                    sib = os.path.join(parent, name)
                    try:
                        with open(os.path.join(sib, "manifest.json"),
                                  encoding="utf-8") as fh:
                            if json.load(fh).get("finished"):
                                shutil.rmtree(sib, ignore_errors=True)
                    except Exception:
                        pass
            except OSError:
                pass
        inside_root = _inside_root(ckpt, root)
        if not inside_root and "--checkpoint-dir" not in args:
            args += ["--checkpoint-dir", ckpt]
    # mmap switch parity, unless a bounded plan already forced
    # --no-mmap for this invocation (settings file untouched).
    if "--no-mmap" not in args:
        args.append("--mmap" if mmap_enabled else "--no-mmap")
    # Threads: explicit IMAGE_THREADS wins within the budget bound
    # (one per 256MiB, never above CPU count -- each ggml thread
    # needs workspace/stack, so an unbounded choice blows a 1GB cap
    # the planner otherwise honours). Emitted here exactly once;
    # runners must not append IMAGE_THREADS themselves. Fallback
    # args carry no --threads yet, so this also bounds sd.cpp's
    # CPU-count default on that path. Invalid values get the bound.
    cleaned, skip = [], False
    for tok in args:
        if skip:
            skip = False
            continue
        if tok == "--threads":
            skip = True
            continue
        cleaned.append(tok)
    args = cleaned + ["--threads", str(bounded_thread_count(
        env.get("IMAGE_THREADS"), budget_bytes or 0, cpu_count))]
    return args


def _main(argv: list) -> int:
    if "--" in argv:
        split = argv.index("--")
        head, tier_tokens = argv[:split], argv[split + 1:]
    else:
        head, tier_tokens = argv, []
    p = argparse.ArgumentParser(description="Vagabrain planner args")
    p.add_argument("--root", required=True)
    p.add_argument("--tier", default="custom")
    p.add_argument("--width", type=int, default=1024)
    p.add_argument("--height", type=int, default=1024)
    p.add_argument("--steps", type=int, default=20)
    p.add_argument("--mmap", type=int, default=1)
    p.add_argument("--format", choices=("shell", "json"), default="shell")
    a = p.parse_args(head)
    args = planner_args(a.tier, tier_tokens, a.root, a.width, a.height,
                        a.steps, mmap_enabled=bool(a.mmap))
    if a.format == "json":
        print(json.dumps(args))
    else:
        print(" ".join(shlex.quote(x) for x in args))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
