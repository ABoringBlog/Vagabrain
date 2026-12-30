"""Host-local scratch/checkpoint directory convention for image runs.

Convention (all three OSes, identical layout under the host localai):

    <localai>/scratch/image/<run-id>/        activation spill, temp tiles
    <localai>/checkpoints/image/<tier>/<run-id>/
        manifest.json                        run identity + progress
        latent-step-0007.bin                 per-step latent checkpoint
        conditioning.bin                     text-encoder output handoff

Rules:
- Scratch/checkpoints NEVER live on the model store (SSD/USB): it may be
  read-only (Pengwin/OmniMount) and is slow; the host internal disk is
  both writable and faster. A guard refuses paths inside the program
  root when the caller supplies it.
- Scratch is disposable: removed on success, kept on failure for debug
  until the next run of the same tier prunes it.
- Checkpoints survive process death (crash/power loss) so a long
  generation resumes from the last completed step instead of restarting;
  removed only after the final image is written.
- Manifest writes are atomic (temp file + os.replace) so a crash mid-
  write cannot corrupt resume state.

Stdlib only.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SCRATCH_ENV = "VAGABRAIN_SCRATCH_DIR"      # explicit override (tests/power users)
BUDGET_ENV = "IMAGE_MEMORY_BUDGET_GB"      # planner budget override, GiB


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def safe_dirname(name) -> str:
    """One safe path component for a tier/run name.

    Tier/run_id normally come from the fixed menu table and
    new_run_id(), but callers pass them through unchecked: "../.."
    escaped host localai, and finish_run() rmtree's the resulting
    scratch/checkpoint paths. Keep [A-Za-z0-9._-], replace the
    rest, strip leading/trailing dots (Windows reserved device
    names get a suffix), fall back to "custom". Keep in sync with
    runner_integration._safe_dirname.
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


@dataclass
class RunDirs:
    localai: Path
    tier: str
    run_id: str
    scratch: Path
    checkpoint: Path

    @property
    def manifest(self) -> Path:
        return self.checkpoint / "manifest.json"

    def latent_path(self, step: int) -> Path:
        return self.checkpoint / ("latent-step-%04d.bin" % step)

    @property
    def conditioning(self) -> Path:
        return self.checkpoint / "conditioning.bin"


def resolve_run_dirs(localai: str, tier: str,
                     run_id: Optional[str] = None,
                     program_root: Optional[str] = None) -> RunDirs:
    base = Path(os.environ.get(SCRATCH_ENV) or localai).expanduser()
    if program_root:
        root = Path(program_root).expanduser().resolve()
        resolved = base.resolve()
        if resolved == root or root in resolved.parents:
            raise ValueError(
                "scratch/checkpoint must be host-local, not on the "
                "model store: %s" % resolved)
    rid = run_id or new_run_id()
    return RunDirs(
        localai=base, tier=tier, run_id=rid,
        scratch=base / "scratch" / "image" / safe_dirname(rid),
        checkpoint=(base / "checkpoints" / "image" / safe_dirname(tier)
                    / safe_dirname(rid)),
    )


def ensure_run_dirs(dirs: RunDirs) -> RunDirs:
    dirs.scratch.mkdir(parents=True, exist_ok=True)
    dirs.checkpoint.mkdir(parents=True, exist_ok=True)
    return dirs


def write_manifest(dirs: RunDirs, data: dict) -> Path:
    ensure_run_dirs(dirs)
    payload = dict(data)
    payload.setdefault("tier", dirs.tier)
    payload.setdefault("run_id", dirs.run_id)
    payload["updated_unix"] = time.time()
    tmp = dirs.checkpoint / (".manifest.tmp-" + uuid.uuid4().hex)
    try:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, dirs.manifest)
    finally:
        tmp.unlink(missing_ok=True)
    return dirs.manifest


def read_manifest(dirs: RunDirs) -> Optional[dict]:
    try:
        return json.loads(dirs.manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def latest_resumable(localai: str, tier: str) -> Optional[RunDirs]:
    """Newest checkpoint dir for a tier whose manifest says unfinished."""
    parent = (Path(os.environ.get(SCRATCH_ENV) or localai).expanduser()
              / "checkpoints" / "image" / safe_dirname(tier))
    if not parent.is_dir():
        return None
    candidates = sorted((p for p in parent.iterdir() if p.is_dir()),
                        key=lambda p: p.name, reverse=True)
    for cand in candidates:
        dirs = resolve_run_dirs(localai, tier, run_id=cand.name)
        manifest = read_manifest(dirs)
        if manifest and not manifest.get("finished"):
            return dirs
    return None


def finish_run(dirs: RunDirs, success: bool) -> None:
    """Success: drop scratch + checkpoint. Failure: keep both for resume."""
    if not success:
        manifest = read_manifest(dirs) or {}
        manifest["finished"] = False
        write_manifest(dirs, manifest)
        return
    shutil.rmtree(dirs.scratch, ignore_errors=True)
    shutil.rmtree(dirs.checkpoint, ignore_errors=True)


def budget_override_bytes(env=None) -> Optional[int]:
    raw = (env if env is not None else os.environ).get(BUDGET_ENV)
    if not raw:
        return None
    try:
        gib = float(raw)
    except ValueError:
        return None
    return int(gib * 1024 ** 3) if gib > 0 else None
