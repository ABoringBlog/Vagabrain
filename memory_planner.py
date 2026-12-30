"""Vagabrain extreme-memory planner.

Design contract (hard requirements, 2026-12-27):
- No image-quality loss: the planner NEVER changes quantization, steps,
  resolution, CFG, sampler, or substitutes a smaller VAE. It only decides
  *where bytes live* (RAM cache vs storage streaming) and tile/workspace
  sizes that preserve the math.
- Memory is a cache, storage is the model store. Given a process memory
  budget (down to 1 GiB), fill the usable budget with resident weights /
  prefetch / workspace and stream the remainder from storage.
- Automatic: probe available RAM, VRAM (when detectable) and storage,
  then derive the plan. Same code path for 1 GiB, 8 GiB and 16 GiB.

Stdlib only, so it runs inside Vagabrain's menu Python on
Linux / Windows / macOS without new dependencies.
"""

from __future__ import annotations

import json
import math
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Optional

MIB = 1024 * 1024
GIB = 1024 * MIB


# ---------------------------------------------------------------- probes

@dataclass
class MemoryProbe:
    total_bytes: int
    available_bytes: int
    source: str


@dataclass
class StorageProbe:
    path: str
    free_bytes: int
    total_bytes: int
    seq_read_bps: Optional[float] = None  # measured only on request


@dataclass
class DeviceProbe:
    os_name: str
    cpu_count: int
    memory: MemoryProbe
    vram_bytes: Optional[int] = None      # discrete VRAM, None if unknown/shared
    vram_source: str = "unknown"
    storage: Optional[StorageProbe] = None


def _probe_memory_linux() -> MemoryProbe:
    info = {}
    with open("/proc/meminfo", "r", encoding="ascii") as fh:
        for line in fh:
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                info[key.strip()] = int(parts[0]) * 1024
    return MemoryProbe(info["MemTotal"], info.get("MemAvailable", info["MemFree"]),
                       "/proc/meminfo")


def _probe_memory_macos() -> MemoryProbe:
    total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"]).strip())
    out = subprocess.check_output(["vm_stat"], text=True)
    page = 4096
    pages = {}
    for line in out.splitlines():
        if "page size of" in line:
            page = int(line.split("page size of")[1].split()[0])
        elif ":" in line:
            key, _, rest = line.partition(":")
            rest = rest.strip().rstrip(".")
            if rest.isdigit():
                pages[key.strip()] = int(rest)
    # Reclaimable-ish pages: free + inactive + speculative + purgeable.
    avail_pages = sum(pages.get(k, 0) for k in
                      ("Pages free", "Pages inactive",
                       "Pages speculative", "Pages purgeable"))
    return MemoryProbe(total, avail_pages * page, "vm_stat")


def _probe_memory_windows() -> MemoryProbe:
    import ctypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("GlobalMemoryStatusEx failed")
    return MemoryProbe(status.ullTotalPhys,
                       min(status.ullAvailPhys, status.ullAvailPageFile),
                       "GlobalMemoryStatusEx (physical and commit)")


def probe_memory() -> MemoryProbe:
    system = platform.system()
    if system == "Linux":
        probe = _probe_memory_linux()
    elif system == "Darwin":
        probe = _probe_memory_macos()
    elif system == "Windows":
        probe = _probe_memory_windows()
    else:
        raise RuntimeError(f"unsupported OS: {system}")
    # Available can never exceed physical total. The macOS vm_stat sum
    # (free+inactive+speculative+purgeable) double-counts subset
    # categories and can report more than the machine has; budgeting
    # from that would hand sd.cpp a --max-ram larger than the RAM.
    if probe.total_bytes > 0:
        probe.available_bytes = min(max(0, probe.available_bytes),
                                    probe.total_bytes)
    return probe


def probe_vram() -> tuple[Optional[int], str]:
    """Discrete VRAM via nvidia-smi when present; shared/unknown otherwise.

    Shared-memory iGPUs must NOT be double-counted with RAM, so unknown is
    reported as None and the planner budgets RAM only.
    """
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, "no nvidia-smi (shared or unknown)"
    try:
        out = subprocess.check_output(
            [exe, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            text=True, timeout=10)
        free_mib = max(int(x) for x in out.split())
        return free_mib * MIB, "nvidia-smi free"
    except Exception:
        return None, "nvidia-smi failed"


def probe_storage(path: str, measure_read: bool = False,
                  measure_bytes: int = 64 * MIB) -> StorageProbe:
    usage = shutil.disk_usage(path)
    probe = StorageProbe(path=path, free_bytes=usage.free, total_bytes=usage.total)
    if measure_read:
        probe.seq_read_bps = _measure_seq_read(path, measure_bytes)
    return probe


def _measure_seq_read(path: str, nbytes: int) -> Optional[float]:
    """Bounded sequential-read estimate from the largest file under path.

    Read-only; never writes to the model store (Pengwin/OmniMount safety).
    """
    import time
    target, best = None, 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                size = os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
            if size > best:
                best, target = size, os.path.join(root, name)
        if best >= nbytes:
            break
    if not target or best == 0:
        return None
    to_read = min(nbytes, best)
    start = time.monotonic()
    read = 0
    with open(target, "rb", buffering=0) as fh:
        while read < to_read:
            chunk = fh.read(min(8 * MIB, to_read - read))
            if not chunk:
                break
            read += len(chunk)
    elapsed = time.monotonic() - start
    return read / elapsed if elapsed > 0 else None


def probe_device(storage_path: Optional[str] = None,
                 measure_storage: bool = False,
                 cpu_only: bool = False) -> DeviceProbe:
    vram, vram_source = (None, "CPU") if cpu_only else probe_vram()
    return DeviceProbe(
        os_name=platform.system(),
        cpu_count=os.cpu_count() or 1,
        memory=probe_memory(),
        vram_bytes=vram,
        vram_source=vram_source,
        storage=(probe_storage(storage_path, measure_storage)
                 if storage_path else None),
    )


# ------------------------------------------------------------------ model

@dataclass
class ModelSpec:
    """Component sizes are the *stored* sizes at original quantization."""
    name: str
    diffusion_bytes: int
    text_encoder_bytes: int = 0
    vae_bytes: int = 0
    width: int = 512
    height: int = 512
    steps: int = 20
    cfg: float = 1.0
    arch: str = "flux"          # flux | sdxl | sd15 | chroma | other

    @property
    def total_bytes(self) -> int:
        return self.diffusion_bytes + self.text_encoder_bytes + self.vae_bytes


# ------------------------------------------------------------------- plan

@dataclass
class MemoryPlan:
    budget_bytes: int          # effective: min(cap, available - reserve)
    reserve_bytes: int
    runtime_bytes: int
    workspace_bytes: int
    io_buffer_bytes: int
    activation_bytes: int
    weight_cache_bytes: int
    # sd.cpp placement decisions
    params_backend: str                 # e.g. diffusion=disk,te=disk,vae=disk
    max_ram_gib: float
    max_vram_gib: Optional[float]
    vae_tile_px: int                    # >= image size means no tiling
    vae_exact_halo_required: bool       # workspace too small for monolithic VAE -> exact segmented decode required
    batched_cfg: bool
    threads: int
    prefetch: bool
    streamed_bytes_per_step: int
    est_read_bytes_total: int
    est_io_seconds: Optional[float]
    notes: list = field(default_factory=list)
    available_bytes: int = 0   # actual remaining memory probed
    user_cap_bytes: Optional[int] = None  # chosen maximum, None = auto
    bounded_cpu: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


class NoFeasibleBudget(ValueError):
    """The execution floor cannot be met without changing the request."""


def decoder_peak_bytes(width: int, height: int) -> int:
    # Match runtime/vae_strips.hpp conv_rows: FP16 im2col, two
    # input-map copies and three output-map copies. Conservative
    # geometry bound, not an observed process peak. No tile blending.
    if width <= 0 or height <= 0:
        raise NoFeasibleBudget("invalid decoder extent")
    return width * height * (2 * 9 * 256 + 4 * (256 * 2 + 128 * 3))


def _vae_tile_for_workspace(workspace: int, width: int, height: int) -> int:
    """Largest power-of-two-ish tile whose FP32 RGBA-ish buffers fit.

    Conservative model: ~64 bytes/pixel of live VAE workspace. Tile is
    capped at the image size (no tiling) and floored at 64px.
    """
    px_budget = max(64 * 64, workspace // 64)
    side = int(px_budget ** 0.5)
    for cand in (1024, 768, 512, 384, 256, 192, 128, 96, 64):
        if cand <= side:
            return min(cand, max(width, height))
    return 64


def system_reserve_bytes(available_bytes: int) -> int:
    """System reserve held back from actual available memory."""
    avail = max(0, available_bytes)
    reserve = min(256 * MIB, max(64 * MIB, avail // 4))
    if avail >= 2 * GIB:
        reserve = max(reserve, min(int(avail * 0.12), 256 * MIB))
    return reserve


def usable_bytes(available_bytes: int) -> int:
    """Actual available memory minus the system reserve (32MiB floor).

    The floor must never exceed what is actually available: with less
    than 32MiB free (machine nearly out of memory) a flat 32MiB floor
    handed sd.cpp a budget larger than reality, inviting OOM exactly
    when memory is scarcest. Cap the floor at the available bytes;
    behaviour at >=32MiB available is unchanged.
    """
    avail = max(0, available_bytes)
    return max(min(32 * MIB, avail), avail - system_reserve_bytes(avail))


def runtime_reserve_bytes(budget_bytes: int) -> int:
    """Unmanaged runtime reserve inside a budget (outside --max-ram)."""
    return min(96 * MIB, max(48 * MIB, budget_bytes // 12))


def make_plan(device: DeviceProbe, model: ModelSpec,
              budget_override_bytes: Optional[int] = None,
              reclaimable_bytes: int = 0) -> MemoryPlan:
    # Dot 1/2GiB repair (2026-12-29), merged with later local hardening:
    # bounded CPU plans (budget <=2GiB or decoder peak does not fit)
    # reserve real process headroom outside ggml, stream every
    # component from disk, disable prefetch/mmap/eager loading and
    # require exact full-extent VAE strip decode. A cap below the
    # execution floor is refused (NoFeasibleBudget) instead of being
    # silently widened or turned into an unbounded fallback.
    # Compiler mmap pages are reclaimable only for uncapped,
    # non-PixelWave plans; never use speculative reclamation to admit
    # a capped run or a failed (zero) probe.
    avail = max(0, device.memory.available_bytes)
    cap = budget_override_bytes
    if cap is not None and cap <= 0:
        raise NoFeasibleBudget("memory cap must be positive")
    if avail and cap is None and model.name != "pixelwave":
        avail += max(0, reclaimable_bytes)
    if device.memory.total_bytes > 0:
        avail = min(avail, device.memory.total_bytes)
    reserve = system_reserve_bytes(avail)
    usable = max(0, avail - reserve)
    budget = min(cap, usable) if cap is not None else usable
    if budget < 192 * MIB:
        raise NoFeasibleBudget("insufficient available RAM after system reserve")
    peak = decoder_peak_bytes(model.width, model.height)
    bounded = budget <= 2 * GIB or peak + 384 * MIB > budget

    notes: list[str] = []
    if cap and cap > usable:
        notes.append(
            "user memory cap %.2fGiB exceeds actual usable %.2fGiB; "
            "clamped to actual remaining memory" % (cap / GIB, usable / GIB))
    if avail <= 1 * GIB:
        notes.append(
            "only %.2fGiB actually available; budget tightened to "
            "%.2fGiB (extreme streaming, quality unchanged)"
            % (avail / GIB, budget / GIB))
    tokens = max(1, (model.width // 16) * (model.height // 16))
    if bounded:
        # Process headroom is *outside* ggml: executable, tokenizer,
        # scheduler metadata, host tensor copies, the resident client
        # and allocator slack. Reserve four independent reader windows.
        runtime = 256 * MIB + min(192 * MIB, budget // 16)
        io_buf = 4 * 16 * MIB
        workspace = min(256 * MIB, max(160 * MIB, budget // 8))
        activation = max(96 * MIB, tokens * 3072 * 4 * 4)
    else:
        runtime = runtime_reserve_bytes(budget)
        workspace = min(384 * MIB, max(96 * MIB, budget // 4))
        io_buf = min(192 * MIB, max(32 * MIB, budget // 8))
        activation = min(256 * MIB, max(32 * MIB, tokens * 3072 * 4 * 2))
    managed = budget - runtime - io_buf
    weight_cache = managed - workspace - activation
    # FLUX double-stream block floor for PixelWave: two streams, each
    # modulation (6), QKV+out (4) and MLP (8), Q8_0 34 bytes/32 values.
    floor = 0
    if model.name == "pixelwave":
        floor = max(103 * MIB, 36 * 3072**2 * 34 // 32 + 2 * MIB)
        if bounded and 4 * model.width * model.height * 8 * 4 > workspace:
            raise NoFeasibleBudget("full GroupNorm group exceeds workspace")
    if weight_cache < floor:
        raise NoFeasibleBudget("insufficient RAM for graph, live tensors and weights")
    if bounded:
        notes.append("CPU streaming with explicit reads, no prefetch or eager loading")

    # Charge a pinned VAE against the reusable weight partition so
    # diffusion cache and VAE residency never double-book the budget.
    if not bounded and model.total_bytes <= weight_cache:
        diffusion_place = "cpu"
        te_place = "cpu" if model.text_encoder_bytes else "disk"
        vae_place = "cpu" if model.vae_bytes else "disk"
        weight_cache -= model.vae_bytes
    else:
        diffusion_place = "disk"
        te_place = "disk"
        vae_place = "disk"
        if not bounded and 0 < model.vae_bytes <= min(512 * MIB, weight_cache - floor):
            weight_cache -= model.vae_bytes
            vae_place = "cpu"
    params_backend = f"diffusion={diffusion_place},te={te_place},vae={vae_place}"

    streamed_per_step = 0
    if diffusion_place == "disk":
        streamed_per_step = max(0, model.diffusion_bytes - weight_cache)
    passes = 2 if model.cfg > 1.0 else 1
    est_read = streamed_per_step * model.steps * passes
    est_io = None
    if device.storage and device.storage.seq_read_bps:
        est_io = est_read / device.storage.seq_read_bps

    halo = bounded or peak > managed
    if bounded:
        vae_tile = max(model.width, model.height)  # full spatial extent
    else:
        vae_tile = _vae_tile_for_workspace(workspace, model.width, model.height)
        halo = halo or vae_tile < max(model.width, model.height)
    if halo:
        notes.append("Full-extent GroupNorm and separate convolution "
                     "strip graphs required (exact segmented decode, "
                     "never overlap-blended tiling)")

    threads = max(1, min(device.cpu_count,
                         4 if bounded else max(1, budget // (256 * MIB))))
    batched_cfg = model.cfg > 1.0 and budget >= 4 * GIB
    if model.cfg > 1.0 and not batched_cfg:
        notes.append("CFG cond/uncond run sequentially (exact, saves memory)")

    max_vram = None
    if device.vram_bytes:
        vram_reserve = min(512 * MIB, device.vram_bytes // 4)
        usable_vram = max(0, device.vram_bytes - vram_reserve)
        max_vram = max(0.01, math.floor(usable_vram / GIB * 100) / 100)
        max_vram = min(max_vram,
                       max(0.01, math.floor(device.vram_bytes / GIB * 100) / 100))

    return MemoryPlan(
        budget_bytes=budget,
        reserve_bytes=reserve,
        available_bytes=avail,
        user_cap_bytes=cap,
        runtime_bytes=runtime,
        workspace_bytes=workspace,
        io_buffer_bytes=io_buf,
        activation_bytes=activation,
        weight_cache_bytes=weight_cache,
        params_backend=params_backend,
        # Round down at the CLI boundary. The engine admits weights and
        # graph buffers together; runtime + IO stay outside --max-ram
        # so the whole process stays inside the budget. Never 0
        # (0 = unbounded in sd.cpp).
        max_ram_gib=max(0.001, (managed * 1000 // GIB) / 1000),
        bounded_cpu=bounded,
        max_vram_gib=max_vram,
        vae_tile_px=vae_tile,
        vae_exact_halo_required=halo,
        batched_cfg=batched_cfg,
        threads=threads,
        prefetch=not bounded and io_buf >= 64 * MIB,
        streamed_bytes_per_step=streamed_per_step,
        est_read_bytes_total=est_read,
        est_io_seconds=est_io,
        notes=notes,
    )


def sd_cli_args(plan: MemoryPlan, backend: str = "cpu") -> list[str]:
    """Translate a plan into stable-diffusion.cpp CLI arguments.

    Only placement/budget/tiling flags are emitted. Quantization, steps,
    resolution, CFG and sampler are the caller's original values and are
    never touched here (zero quality loss contract).
    """
    args = ["--backend", backend,
            "--params-backend", plan.params_backend,
            "--max-ram", f"{max(0.001, plan.max_ram_gib):.3f}",
            "--threads", str(plan.threads),
            "--batched-cfg", "on" if plan.batched_cfg else "off",
            "--attn-type", "flash"]
    if plan.max_vram_gib is not None and backend != "cpu":
        args += ["--max-vram", f"{plan.max_vram_gib:.2f}"]
    if getattr(plan, "bounded_cpu", False) and backend == "cpu":
        args += ["--segmented-compute", "on", "--auto-fit", "off",
                 "--no-mmap"]
    if plan.vae_exact_halo_required:
        # Exact layer-segmented decode, never overlap-blended tiling:
        # intermediates larger than the workspace partition spill to
        # host scratch (runner appends --vae-scratch-dir).
        args += ["--vae-segmented", "--vae-workspace-mb",
                 str(max(0, plan.workspace_bytes // MIB))]
    if not plan.prefetch:
        args.append("--disable-prefetch")
    return args


# -------------------------------------------------------------------- CLI

def _main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Vagabrain extreme-memory planner")
    p.add_argument("--diffusion-gb", type=float, required=True)
    p.add_argument("--te-gb", type=float, default=0.0)
    p.add_argument("--vae-gb", type=float, default=0.0)
    p.add_argument("--width", type=int, default=512)
    p.add_argument("--height", type=int, default=512)
    p.add_argument("--steps", type=int, default=20)
    p.add_argument("--cfg", type=float, default=1.0)
    p.add_argument("--budget-gb", type=float, default=None,
                   help="user maximum memory cap in GiB (e.g. 1); effective budget "
                   "is min(cap, actual available - reserve)")
    p.add_argument("--storage-path", default=None)
    p.add_argument("--measure-storage", action="store_true")
    a = p.parse_args(argv)

    device = probe_device(a.storage_path, a.measure_storage)
    model = ModelSpec(
        name="cli", diffusion_bytes=int(a.diffusion_gb * GIB),
        text_encoder_bytes=int(a.te_gb * GIB), vae_bytes=int(a.vae_gb * GIB),
        width=a.width, height=a.height, steps=a.steps, cfg=a.cfg)
    plan = make_plan(device, model,
                     int(a.budget_gb * GIB) if a.budget_gb else None)
    print(plan.to_json())
    print("sd-cli args:", " ".join(sd_cli_args(plan)))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
