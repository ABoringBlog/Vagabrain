"""User-selectable maximum memory cap for image generation.

Semantics (user clarification, 2026-12-28):
- Goal: still runs when only 1 GB remains, but on every machine use the
  actual remaining/available memory.
- The user may additionally choose a maximum memory usage (menu item G,
  persisted in host localai config/memory-settings.json).
- Effective budget = min(user cap if set, actual available - reserve).
  No cap = fill actual available memory. A cap larger than reality
  never causes overuse; the planner clamps to what is actually free.
- IMAGE_MEMORY_BUDGET_GB env var overrides the persisted setting
  ("auto"/"0" forces automatic even when a cap is saved).

Stdlib only; identical file ships in planner/ and the Vagabrain root.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Optional

CAP_KEY = "image_memory_cap_gb"
CAP_ENV = "IMAGE_MEMORY_BUDGET_GB"
PRESETS_GB = (4.0, 8.0, 16.0)   # None (auto) is always offered
MAX_CAP_GB = 1024.0


def settings_path(explicit: Optional[str] = None) -> Path:
    """Host localai memory-settings.json (same file as mmap/auto_swap)."""
    if explicit:
        return Path(explicit).expanduser()
    localai = os.environ.get("VAGABRAIN_LOCALAI_DIR") or \
        os.environ.get("LOCALAI_DIR")
    if localai:
        return Path(localai).expanduser() / "config" / "memory-settings.json"
    try:
        import local_storage as storage
        return Path(storage.path("config/memory-settings.json"))
    except Exception:
        return Path.home() / "localai" / "config" / "memory-settings.json"


def _valid_cap(value) -> Optional[float]:
    if isinstance(value, bool):
        return None   # JSON true/false is not a 1GB/0GB cap
    try:
        cap = float(value)
    except (TypeError, ValueError):
        return None
    if cap != cap or cap in (float("inf"), float("-inf")):
        return None
    return cap if 0 < cap <= MAX_CAP_GB else None


def load_cap_gb(path: Optional[str] = None) -> Optional[float]:
    """Persisted cap in GiB, or None for automatic (fill available)."""
    try:
        data = json.loads(settings_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _valid_cap(data.get(CAP_KEY))


def save_cap_gb(cap_gb: Optional[float],
                path: Optional[str] = None) -> Optional[float]:
    """Persist cap (None = auto); preserves mmap/auto_swap keys."""
    target = settings_path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    cap = _valid_cap(cap_gb) if cap_gb is not None else None
    if cap is None:
        data.pop(CAP_KEY, None)
    else:
        data[CAP_KEY] = cap
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp-" + uuid.uuid4().hex)
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return cap


def parse_cap_input(text: str) -> Optional[float]:
    """'auto'/'自动'/''/'0' -> None; '4'/'4GB'/'1.5' -> GiB float."""
    raw = (text or "").strip().lower()
    if raw in ("", "auto", "自动", "0", "none", "off"):
        return None
    for suffix in ("gib", "gb", "g"):
        if raw.endswith(suffix):
            raw = raw[:-len(suffix)].strip()
            break
    try:
        if float(raw) == 0:
            return None   # any zero spelling ("0.0", "0GB") forces auto;
            # treating it as invalid made resolve_cap_bytes fall back to
            # the saved cap, the opposite of the documented override
    except ValueError:
        pass
    cap = _valid_cap(raw)
    if cap is None:
        raise ValueError("invalid memory cap: %r" % text)
    return cap


def resolve_cap_bytes(env=None,
                      path: Optional[str] = None) -> Optional[int]:
    """Env override wins over persisted setting; None = automatic."""
    env = os.environ if env is None else env
    raw = env.get(CAP_ENV)
    if raw is not None and str(raw).strip() != "":
        try:
            cap = parse_cap_input(str(raw))
        except ValueError:
            cap = load_cap_gb(path)     # bad env value: ignore it
            return int(cap * 1024 ** 3) if cap else None
        return int(cap * 1024 ** 3) if cap else None
    cap = load_cap_gb(path)
    return int(cap * 1024 ** 3) if cap else None


def probe_available_bytes() -> Optional[int]:
    """Actual available RAM in bytes, or None when unprobeable.

    Standalone (no memory_planner import) so fallback paths can bound
    --max-ram even when the planner modules fail to import. Available
    is clamped to physical total: macOS vm_stat subset categories
    (speculative/purgeable) double-count if summed naively.
    """
    try:
        if sys.platform.startswith("linux"):
            info = {}
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    key, _, rest = line.partition(":")
                    parts = rest.split()
                    if parts:
                        info[key.strip()] = int(parts[0]) * 1024
            avail = info.get("MemAvailable", info.get("MemFree"))
            total = info.get("MemTotal")
        elif sys.platform == "darwin":
            import subprocess
            total = int(subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"]).strip())
            out = subprocess.check_output(["vm_stat"], text=True)
            page, pages = 4096, {}
            for line in out.splitlines():
                if "page size of" in line:
                    page = int(line.split("page size of")[1].split()[0])
                elif ":" in line:
                    key, _, rest = line.partition(":")
                    rest = rest.strip().rstrip(".")
                    if rest.isdigit():
                        pages[key.strip()] = int(rest)
            avail = sum(pages.get(k, 0) for k in
                        ("Pages free", "Pages inactive",
                         "Pages speculative", "Pages purgeable")) * page
        elif sys.platform == "win32":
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
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(
                    ctypes.byref(status)):
                return None
            total, avail = status.ullTotalPhys, status.ullAvailPhys
        else:
            return None
    except Exception:
        return None
    if avail is None:
        return None
    avail = max(0, int(avail))
    if total:
        avail = min(avail, int(total))
    return avail


def effective_budget_bytes(env=None, path: Optional[str] = None,
                           available_bytes: Optional[int] = None
                           ) -> Optional[int]:
    """min(user cap if set, actual available - reserve), or None.

    Same semantics as memory_planner.make_plan, standalone for the
    fallback paths. A set cap is honoured even when probing fails.
    """
    mib = 1024 * 1024
    try:
        cap = resolve_cap_bytes(env, path)
    except Exception:
        cap = None
    avail = available_bytes
    if avail is None:
        avail = probe_available_bytes()
    budget = cap
    if avail is not None:
        avail = max(0, int(avail))
        reserve = min(256 * mib, max(64 * mib, avail // 4))
        if avail >= 2 * 1024 * mib:
            reserve = max(reserve, min(int(avail * 0.12), 256 * mib))
        usable = max(min(32 * mib, avail), avail - reserve)
        budget = min(budget, usable) if budget else usable
    return budget if budget and budget > 0 else None


def bounded_thread_count(requested=None,
                         budget_bytes: Optional[int] = None,
                         cpu_count: Optional[int] = None) -> int:
    """Thread count that cannot blow the memory budget.

    Mirrors memory_planner.make_plan: each ggml thread needs its own
    workspace/stack, so threads are capped at one per 256MiB of
    budget and never above the CPU count. An explicit IMAGE_THREADS
    choice is honoured only within that bound -- IMAGE_THREADS=256
    under a 1GB cap previously reached sd-cli verbatim, and a garbage
    value was passed through unvalidated. Invalid/absent requests get
    the bounded maximum (sd.cpp's own default is CPU-count based and
    ignores the budget entirely).
    """
    cpus = cpu_count if cpu_count and cpu_count > 0 else (os.cpu_count() or 1)
    limit = max(1, cpus)
    if budget_bytes is not None:
        # A known zero budget (nothing actually available) or an
        # unknown budget passed as 0 must fail closed to one thread,
        # not fall through to the CPU-count limit.
        limit = max(1, min(limit, budget_bytes // (256 * 1024 * 1024)))
    try:
        want = int(str(requested).strip())
    except (TypeError, ValueError):
        want = None
    if want is None or want <= 0:
        return limit
    return max(1, min(want, limit))


def thread_args(env=None, path: Optional[str] = None,
                available_bytes: Optional[int] = None,
                budget_bytes: Optional[int] = None,
                cpu_count: Optional[int] = None) -> list:
    """['--threads', N] bounded by the effective budget (see above)."""
    env = os.environ if env is None else env
    budget = budget_bytes
    if budget is None:
        budget = effective_budget_bytes(env, path, available_bytes)
    if budget is None:
        budget = 0   # unknown budget: fail closed, one thread
    return ["--threads", str(bounded_thread_count(
        env.get("IMAGE_THREADS"), budget, cpu_count))]


def fallback_max_ram_gib(env=None, path: Optional[str] = None,
                         available_bytes: Optional[int] = None
                         ) -> float:
    """--max-ram bound for planner-failure fallbacks (always a bound).

    Mirrors memory_planner.make_plan/runner_integration._fallback_args
    semantics without importing them (the fallback exists precisely
    for when planner import/planning fails, and sd.cpp treats a
    missing --max-ram as unbounded, silently lifting the user's
    menu-G cap): budget = min(user cap if set, actual available -
    system reserve); --max-ram leaves the unmanaged runtime reserve
    inside that budget, floored to milli-GiB, never 0. A set cap is
    honoured even when probing fails; auto is bounded by actual
    available instead of unbounded. Reserve formulas must stay in
    sync with memory_planner.system_reserve_bytes/usable_bytes/
    runtime_reserve_bytes.
    """
    mib = 1024 * 1024
    budget = effective_budget_bytes(env, path, available_bytes)
    if not budget:
        # Nothing actually available, or auto with an unprobeable
        # machine: omitting --max-ram would be unbounded in sd.cpp
        # exactly when memory is scarcest (and would lift even a
        # set cap, since min(cap, 0 usable) = 0). Fail closed at
        # the same 0.001GiB floor the planner emits at budget 0;
        # extreme streaming may be slow, unbounded OOM is worse.
        return 0.001
    runtime = min(min(96 * mib, max(48 * mib, budget // 12)), budget // 2)
    return max(0.001, int((budget - runtime) / 1024 ** 3 * 1000) / 1000)


def fallback_max_ram_args(env=None, path: Optional[str] = None,
                          available_bytes: Optional[int] = None) -> list:
    gib = fallback_max_ram_gib(env, path, available_bytes)
    return ["--max-ram", "%.3f" % gib]


def upscale_memory_args(env=None, path: Optional[str] = None,
                        available_bytes: Optional[int] = None) -> list:
    """Memory-bound args for ESRGAN upscale sd-cli invocations.

    Upscale is an image-model run under the same menu-G cap, but the
    upscale call sites historically emitted no --max-ram at all, and
    sd.cpp treats a missing --max-ram as unbounded: a large input at
    8x/16x could blow past a 1GB cap while generation honoured it.
    Bound it exactly like the planner-failure fallback (budget =
    min(user cap, actual available - reserve), runtime reserve
    inside) and stream params from disk so weights never need to be
    resident. Tile size stays 128 at the call sites; segmented
    execution in sd.cpp opens when max_ram > 0. Threads are bounded
    by the same budget (sd.cpp's CPU-count default ignores it).
    """
    budget = effective_budget_bytes(env, path, available_bytes)
    return (["--params-backend", "disk"]
            + fallback_max_ram_args(env, path, available_bytes)
            + thread_args(env, path, available_bytes,
                          budget_bytes=budget))


def format_cap(cap_gb: Optional[float], lang: str = "en") -> str:
    if cap_gb is None:
        return "自动" if lang == "zh" else "AUTO"
    text = ("%g" % cap_gb)
    return text + " GB"


def interactive_choose(lang: str = "zh", input_fn=input, print_fn=print,
                       path: Optional[str] = None) -> Optional[float]:
    """Menu chooser shared by Linux/Windows/macOS (parity)."""
    zh = lang == "zh"
    current = load_cap_gb(path)
    print_fn("最高内存占用（图像模型）" if zh else
             "Maximum memory usage (image models)")
    print_fn(("当前：%s。实际可用更少时自动按实际剩余内存收紧。" % format_cap(current, lang)) if zh else
             ("Current: %s. If less is actually free, the planner "
              "tightens to real remaining memory." % format_cap(current, lang)))
    print_fn("  0  自动（用满实际可用内存）" if zh else
             "  0  Auto (fill actual available memory)")
    for i, preset in enumerate(PRESETS_GB, 1):
        print_fn("  %d  最高 %s" % (i, format_cap(preset, lang)) if zh else
                 "  %d  Max %s" % (i, format_cap(preset, lang)))
    custom = len(PRESETS_GB) + 1
    print_fn("  %d  自定义数值（GB）" % custom if zh else
             "  %d  Custom value (GB)" % custom)
    answer = input_fn("选择（回车取消）：" if zh else
                      "Choose (Enter cancels): ").strip()
    if not answer:
        return current
    try:
        choice = int(answer)
    except ValueError:
        choice = -1
    if choice == 0:
        cap = None
    elif 1 <= choice <= len(PRESETS_GB):
        cap = PRESETS_GB[choice - 1]
    elif choice == custom:
        raw = input_fn("最高占用 GB（例如 3 或 1.5）：" if zh else
                       "Max GB (e.g. 3 or 1.5): ")
        try:
            cap = parse_cap_input(raw)
        except ValueError:
            print_fn("数值无效，未更改。" if zh else
                     "Invalid value; unchanged.")
            return current
        if cap is None:
            print_fn("数值无效，未更改。" if zh else
                     "Invalid value; unchanged.")
            return current
    else:
        # Direct numeric entry is accepted too (e.g. typing 6).
        try:
            cap = parse_cap_input(answer)
        except ValueError:
            print_fn("选择无效，未更改。" if zh else
                     "Invalid choice; unchanged.")
            return current
        if cap is None:
            print_fn("选择无效，未更改。" if zh else
                     "Invalid choice; unchanged.")
            return current
    saved = save_cap_gb(cap, path)
    print_fn(("已保存：%s（重启菜单保留）" % format_cap(saved, lang)) if zh
             else ("Saved: %s (kept across menu restarts)"
                   % format_cap(saved, lang)))
    return saved


def _main(argv: list) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Vagabrain memory cap setting")
    p.add_argument("--show", action="store_true",
                   help="print current cap (AUTO or GB number)")
    p.add_argument("--choose", action="store_true",
                   help="interactive menu chooser")
    p.add_argument("--set", default=None,
                   help="set cap: auto|1|2|4|8|16|<custom GB>")
    p.add_argument("--lang", default="zh", choices=("zh", "en"))
    p.add_argument("--settings", default=None,
                   help="explicit memory-settings.json path (tests)")
    p.add_argument("--fallback-max-ram", action="store_true",
                   help="print '--max-ram X' bound for planner-failure "
                   "fallbacks (empty when unbounded is unavoidable)")
    p.add_argument("--bounded-threads", action="store_true",
                   help="print '--threads N' bounded by the effective "
                   "budget (IMAGE_THREADS honoured within the bound)")
    a = p.parse_args(argv)
    if a.fallback_max_ram:
        print(" ".join(fallback_max_ram_args(path=a.settings)))
        return 0
    if a.bounded_threads:
        print(" ".join(thread_args(path=a.settings)))
        return 0
    if a.set is not None:
        try:
            cap = parse_cap_input(a.set)
        except ValueError:
            print("invalid memory cap: %s" % a.set, file=sys.stderr)
            return 2
        print(format_cap(save_cap_gb(cap, a.settings), a.lang))
        return 0
    if a.choose:
        interactive_choose(a.lang, path=a.settings)
        return 0
    print(format_cap(load_cap_gb(a.settings), a.lang))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
