#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Resident instruction-compiler service (llama-server, mmap, idle trim).

Design (user-approved 2026-12-28): the small compiler model stays resident
as a llama-server bound to 127.0.0.1 on an ephemeral port, weights mmap'd
(never mlock'd) from a host-local copy under <localai>/models/compiler/ so
page-in avoids the slow Pengwin/ext4 mount. Between compiles the working
set is trimmed (Windows EmptyWorkingSet, Linux process_madvise
MADV_PAGEOUT + fadvise DONTNEED on the model file, macOS relies on OS
reclaim of inactive pages); the virtual mapping stays, so the next compile
only pages back what it touches. The planner counts the resident working
set as reclaimable when budgeting a large model.

Cross-process: the owning process writes <localai>/config/
compiler-resident.json {pid, port, model}; other menu/chat processes
attach to the live server instead of starting a second one. Stale state
(dead pid / unhealthy) is ignored and replaced.
"""
import ctypes
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import portable_runtime as port

IDLE_TRIM_S = 30.0
_HEALTH_TIMEOUT = 2.0


# --------------------------------------------------------------- local copy
def local_model_path(localai, model_file):
    return Path(localai) / "models" / "compiler" / model_file


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_local_copy(src, localai, model_file, expected_sha256=None):
    """Copy compiler model SSD -> host localai once, SHA-verified.

    Returns the local Path, or None when the source is absent / copy fails
    (caller then mmaps the SSD original). A sidecar json records the
    verified size+sha so later starts do not re-hash 3.4 GiB.
    """
    src = Path(src)
    dst = local_model_path(localai, model_file)
    sidecar = dst.with_suffix(dst.suffix + ".json")
    if dst.is_file() and dst.stat().st_size == (src.stat().st_size
                                                if src.is_file() else -1):
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            if meta.get("size") == dst.stat().st_size and (
                    not expected_sha256
                    or meta.get("sha256") == expected_sha256):
                return dst
        except (OSError, ValueError):
            pass
        if not expected_sha256 or _sha256_file(dst) == expected_sha256:
            _write_sidecar(sidecar, dst, expected_sha256)
            return dst
    if not src.is_file():
        return dst if dst.is_file() else None
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp-%d" % os.getpid())
    try:
        h = hashlib.sha256()
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            for chunk in iter(lambda: fin.read(8 * 1024 * 1024), b""):
                h.update(chunk)
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        if expected_sha256 and h.hexdigest() != expected_sha256:
            tmp.unlink(missing_ok=True)
            return None
        os.replace(tmp, dst)
        _write_sidecar(sidecar, dst, h.hexdigest())
        return dst
    except OSError:
        tmp.unlink(missing_ok=True)
        return None


def _write_sidecar(sidecar, dst, sha):
    try:
        sidecar.write_text(json.dumps(
            {"size": dst.stat().st_size, "sha256": sha}), encoding="utf-8")
    except OSError:
        pass


def remove_local_copy(localai, model_file):
    dst = local_model_path(localai, model_file)
    removed = 0
    for p in (dst, dst.with_suffix(dst.suffix + ".json")):
        try:
            removed += p.stat().st_size
            p.unlink()
        except OSError:
            pass
    return removed


# ---------------------------------------------------------- working set
def working_set_bytes(pid):
    """Resident set size of pid, or None when unknown/dead."""
    try:
        if sys.platform == "win32":
            return _ws_windows(pid)
        if sys.platform == "darwin":
            out = subprocess.check_output(
                ["ps", "-o", "rss=", "-p", str(pid)], text=True)
            return int(out.strip()) * 1024
        with open("/proc/%d/status" % pid, encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        return None
    return None


def _ws_windows(pid):
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]
    handle = ctypes.windll.kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        if ctypes.windll.psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(pmc), pmc.cb):
            return int(pmc.WorkingSetSize)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return None


def trim_working_set(pid, model_path=None):
    """Best-effort idle trim; returns (method, before, after).

    The virtual mapping is untouched: pages fault back in on next use.
    """
    before = working_set_bytes(pid)
    method = "none"
    try:
        if sys.platform == "win32":
            handle = ctypes.windll.kernel32.OpenProcess(
                0x0100 | 0x0400, False, pid)  # SET_QUOTA | QUERY_INFORMATION
            if handle:
                try:
                    if ctypes.windll.psapi.EmptyWorkingSet(handle):
                        method = "EmptyWorkingSet"
                    elif ctypes.windll.kernel32.SetProcessWorkingSetSize(
                            handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1)):
                        method = "SetProcessWorkingSetSize"
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        elif sys.platform.startswith("linux"):
            if _linux_pageout(pid):
                method = "process_madvise(MADV_PAGEOUT)"
            if model_path and _fadvise_dontneed(model_path):
                method = (method + "+fadvise(DONTNEED)"
                          if method != "none" else "fadvise(DONTNEED)")
        elif sys.platform == "darwin":
            # No supported API to trim another process; mmap pages become
            # inactive and macOS reclaims them under pressure. Dropping the
            # file cache hint is the closest equivalent.
            method = "os-reclaim (macOS inactive pages)"
    except Exception:
        pass
    time.sleep(0.05)
    return method, before, working_set_bytes(pid)


def _linux_pageout(pid):
    """process_madvise(pidfd, mapped ranges, MADV_PAGEOUT)."""
    try:
        ranges = []
        with open("/proc/%d/maps" % pid, encoding="ascii") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 2 or "rw" not in parts[1]:
                    continue
                if any(tag in line for tag in
                       ("[vdso]", "[vsyscall]", "[vvar]")):
                    continue
                start, end = (int(x, 16) for x in parts[0].split("-"))
                if end > start:
                    ranges.append((start, end - start))
        if not ranges:
            return False
        libc = ctypes.CDLL(None, use_errno=True)
        SYS_pidfd_open = 434
        SYS_process_madvise = 440
        pidfd = libc.syscall(SYS_pidfd_open, pid, 0)
        if pidfd < 0:
            return False
        try:
            class Iovec(ctypes.Structure):
                _fields_ = [("iov_base", ctypes.c_void_p),
                            ("iov_len", ctypes.c_size_t)]
            MADV_PAGEOUT = 21
            ok = 0
            for addr, length in ranges:
                vec = Iovec(ctypes.c_void_p(addr), ctypes.c_size_t(length))
                if libc.syscall(SYS_process_madvise, pidfd,
                                ctypes.byref(vec), 1, MADV_PAGEOUT, 0) == 0:
                    ok += 1
            return ok > 0
        finally:
            os.close(pidfd)
    except Exception:
        return False


def _fadvise_dontneed(path):
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            return True
        finally:
            os.close(fd)
    except Exception:
        return False


# ------------------------------------------------------------- state file
def state_path(localai):
    return Path(localai) / "config" / "compiler-resident.json"


def read_state(localai):
    try:
        data = json.loads(state_path(localai).read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("pid") and data.get("port"):
            return data
    except (OSError, ValueError):
        pass
    return None


def _write_state(localai, data):
    path = state_path(localai)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid):
    try:
        if sys.platform == "win32":
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def reclaimable_bytes(localai):
    """Resident compiler pages the planner may count as available.

    mmap pages are clean file-backed: under pressure the OS reclaims them
    without swap-out, so the whole working set above a small floor counts.
    """
    state = read_state(localai)
    if not state or not _pid_alive(int(state["pid"])):
        return 0
    ws = working_set_bytes(int(state["pid"]))
    if not ws:
        return 0
    return max(0, ws - 64 * 1024 * 1024)


# --------------------------------------------------------------- resident
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_command(binary, model, port_no, threads):
    cmd = [str(binary), "-m", str(model), "--host", "127.0.0.1",
           "--port", str(port_no), "--ctx-size", "4096",
           "--parallel", "1", "-t", str(threads)]
    # mmap on, mlock never: pages stay reclaimable while resident.
    if sys.platform == "win32":
        cmd += ["--load-mode", "mmap"]
    else:
        cmd += ["--mmap"]
    return cmd


class ResidentCompiler:
    """One resident llama-server; attach to a live one when present."""

    def __init__(self, localai, model_path, binary=None, threads=None):
        self.localai = Path(localai)
        self.model = Path(model_path)
        self.binary = Path(binary) if binary else port.llama_server_binary()
        self.threads = threads
        self.proc = None
        self.pid = None
        self.port_no = None
        self.owned = False
        self.starts = 0
        self.last_used = 0.0
        self._lock = threading.Lock()
        self._trim_timer = None

    # -- lifecycle ------------------------------------------------------
    def _healthy(self, port_no):
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/health" % port_no,
                    timeout=_HEALTH_TIMEOUT) as resp:
                return resp.status == 200
        except Exception:
            return False

    def ensure(self, timeout=180):
        with self._lock:
            if self.port_no and self.pid and _pid_alive(self.pid) \
                    and self._healthy(self.port_no):
                return True
            state = read_state(self.localai)
            if state and _pid_alive(int(state["pid"])) \
                    and self._healthy(int(state["port"])):
                self.pid, self.port_no, self.owned = \
                    int(state["pid"]), int(state["port"]), False
                return True
            if not self.binary.is_file() or not self.model.is_file():
                return False
            if self.threads is None:
                from cpu_backend import recommended_threads
                self.threads = recommended_threads()
            self.port_no = _free_port()
            cmd = server_command(self.binary, self.model, self.port_no,
                                 self.threads)
            try:
                self.proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, cwd=str(port.ROOT),
                    **port.popen_session_kwargs())
            except OSError:
                return False
            self.pid, self.owned = self.proc.pid, True
            self.starts += 1
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    return False
                if self._healthy(self.port_no):
                    _write_state(self.localai, {
                        "pid": self.pid, "port": self.port_no,
                        "model": str(self.model), "started": time.time()})
                    return True
                time.sleep(0.25)
            self.stop()
            return False

    def stop(self):
        if self._trim_timer:
            self._trim_timer.cancel()
            self._trim_timer = None
        if self.owned and self.proc and self.proc.poll() is None:
            port.terminate_group(self.proc)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.owned:
            try:
                state = read_state(self.localai)
                if state and int(state["pid"]) == self.pid:
                    state_path(self.localai).unlink(missing_ok=True)
            except (OSError, ValueError, TypeError):
                pass
        self.proc = self.pid = self.port_no = None
        self.owned = False

    # -- use ------------------------------------------------------------
    def complete(self, system, user, timeout=300, max_tokens=512):
        """One chat completion; returns assistant text or None."""
        # Cancel any pending idle-trim: it must never fire mid-generation
        # (EmptyWorkingSet during a request thrashes paging under memory
        # pressure and looks like a hang). Trim is rescheduled on success.
        if self._trim_timer:
            self._trim_timer.cancel()
            self._trim_timer = None
        if not self.ensure():
            return None
        payload = json.dumps({
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.4, "repeat_penalty": 1.12, "max_tokens": max_tokens}).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % self.port_no,
            data=payload, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"]
        except Exception:
            return None
        self.last_used = time.time()
        self._schedule_trim()
        return text

    def trim_now(self):
        if self.pid and _pid_alive(self.pid):
            return trim_working_set(self.pid, self.model)
        return ("none", None, None)

    def _schedule_trim(self):
        if self._trim_timer:
            self._trim_timer.cancel()
        self._trim_timer = threading.Timer(IDLE_TRIM_S, self.trim_now)
        self._trim_timer.daemon = True
        self._trim_timer.start()
