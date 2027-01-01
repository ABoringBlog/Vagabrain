#!/usr/bin/env python3
# Vagabrain - Author: Xiangping Yin. Developed with Muse.
"""Resident watchdog: keep compiler llama-server + image sd-server alive.

User order 2026-12-28: a program that guarantees residency -- the
compiler silently degraded to one-shot (reloading 3.4GB per rewrite)
after the resident process was killed, and nobody noticed. This
watchdog makes that impossible to miss:

- Monitors both resident services: process alive + HTTP health port.
- Dead/unhealthy -> automatic restart, attach state rewritten
  (<localai>/config/compiler-resident.json / image-resident.json).
- Corrupt/stale attach config is repaired or replaced, never trusted.
- Degradation to one-shot/template fallback is NEVER silent:
  record_degradation() appends <localai>/logs/resident-degradations.jsonl
  and an alarm line in <localai>/logs/resident-watchdog.log.
- Consecutive restart failures escalate to an alarm in the status
  file <localai>/config/resident-watchdog-status.json (menu shows it).
- Desired-state semantics: the compiler is desired-on when settings
  say resident+enabled and the model exists. The image server is
  desired-on only while its state file exists (a clean stop removes
  it; a crash leaves it, and the watchdog revives the same command).
  The watchdog never spawns an sd-server nobody asked for.
- Menu C toggles it (config <localai>/config/resident-watchdog.json,
  default ON). Three platforms share this module; CLI:
  --status / --once / --daemon / --on / --off.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import compiler_resident
import portable_runtime as port

DEFAULT_INTERVAL_S = 15.0
ALARM_AFTER = 3          # consecutive failed restarts -> alarm
MAX_BACKOFF_S = 3600.0
_HEALTH_TIMEOUT = 3.0


# ------------------------------------------------------------------ paths
def localai_dir():
    try:
        import local_storage
        return local_storage.storage_dir()
    except Exception:
        return Path(os.environ.get("LOCALAI_HOME")
                    or Path.home() / "localai")


def config_path(localai):
    return Path(localai) / "config" / "resident-watchdog.json"


def status_path(localai):
    return Path(localai) / "config" / "resident-watchdog-status.json"


def log_path(localai):
    return Path(localai) / "logs" / "resident-watchdog.log"


def degradation_path(localai):
    return Path(localai) / "logs" / "resident-degradations.jsonl"


def image_state_path(localai):
    return Path(localai) / "config" / "image-resident.json"


def load_config(localai):
    try:
        data = json.loads(config_path(localai).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"enabled": bool(data.get("enabled", True)),
                    "interval_s": float(data.get("interval_s",
                                                 DEFAULT_INTERVAL_S))}
    except (OSError, ValueError, TypeError):
        pass
    return {"enabled": True, "interval_s": DEFAULT_INTERVAL_S}


def save_config(localai, cfg):
    path = config_path(localai)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


def watchdog_enabled(localai):
    if str(os.environ.get("RESIDENT_WATCHDOG", "")).lower() in (
            "off", "0", "no", "false"):
        return False
    return load_config(localai)["enabled"]


# ------------------------------------------------------------------ alarm
def _append_log(localai, line):
    try:
        path = log_path(localai)
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (stamp, line))
    except OSError:
        pass


def record_degradation(service, reason, localai=None):
    """One-shot/template fallback must never be silent. Returns record."""
    localai = Path(localai) if localai else localai_dir()
    record = {"time": time.time(), "service": service, "reason": reason,
              "kind": "degradation"}
    try:
        path = degradation_path(localai)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    _append_log(localai, "ALARM degradation %s: %s" % (service, reason))
    import os as _os
    if not _os.environ.get("VAGABRAIN_UI"):
        print("⚠ 常驻降级 %s: %s（已记录，见 resident-degradations.jsonl）"
          % (service, reason), file=sys.stderr)
    return record


# ----------------------------------------------------------------- health
def _healthy(port_no, path):
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d%s" % (port_no, path),
                timeout=_HEALTH_TIMEOUT) as resp:
            return resp.status == 200
    except Exception:
        return False


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- services
class CompilerService:
    name = "compiler"
    health_path = "/health"

    def __init__(self, localai, starter=None):
        self.localai = Path(localai)
        self._starter = starter  # test hook: () -> bool

    def desired(self):
        try:
            import instruction_compiler
            settings = instruction_compiler.load_settings()
            return bool(settings.get("resident", True)
                        and settings.get("enabled", True)
                        and instruction_compiler.model_available())
        except Exception:
            return False

    def state(self):
        return compiler_resident.read_state(self.localai)

    def restart(self):
        if self._starter is not None:
            return bool(self._starter())
        import instruction_compiler
        comp = instruction_compiler.resident_compiler()
        # Drop any dead attach in the cached object so ensure() really
        # re-attaches or restarts instead of trusting stale pid/port.
        if comp.pid and not compiler_resident._pid_alive(comp.pid):
            comp.pid = comp.port_no = None
            comp.owned = False
        return bool(comp.ensure())


class ImageService:
    name = "image"
    health_path = "/sdcpp/v1/models/status"

    def __init__(self, localai, popen=None):
        self.localai = Path(localai)
        self._popen = popen  # test hook

    def desired(self):
        # State file exists only while a server was started and not
        # cleanly stopped: revive crashes, never spawn unprompted.
        state = _read_json(image_state_path(self.localai))
        return bool(state and state.get("cmd"))

    def state(self):
        return _read_json(image_state_path(self.localai))

    def restart(self):
        state = self.state()
        if not state or not state.get("cmd"):
            return False
        cmd = [str(c) for c in state["cmd"]]
        cwd = state.get("cwd") or str(Path(cmd[0]).parent)
        popen = self._popen or subprocess.Popen
        try:
            proc = popen(cmd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, cwd=cwd,
                         **port.popen_session_kwargs())
        except OSError:
            return False
        deadline = time.time() + 1800
        while time.time() < deadline:
            if proc.poll() is not None:
                return False
            if _healthy(int(state["port"]), self.health_path):
                state["pid"] = proc.pid
                state["started"] = time.time()
                state["restarts"] = int(state.get("restarts", 0)) + 1
                _write_json(image_state_path(self.localai), state)
                return True
            time.sleep(0.5)
        return False


# ---------------------------------------------------------------- watchdog
class ResidentWatchdog:
    """Check/restart loop; check_once() is the testable core."""

    def __init__(self, localai=None, services=None, interval_s=None,
                 alarm_after=ALARM_AFTER, on_alarm=None):
        self.localai = Path(localai) if localai else localai_dir()
        self.services = services if services is not None else [
            CompilerService(self.localai), ImageService(self.localai)]
        cfg = load_config(self.localai)
        self.interval_s = interval_s or cfg["interval_s"]
        self.alarm_after = alarm_after
        self.on_alarm = on_alarm
        self.failures = {s.name: 0 for s in self.services}
        self.restarts = {s.name: 0 for s in self.services}
        self._stop = threading.Event()
        self._thread = None

    # -- one pass --------------------------------------------------------
    def check_once(self):
        events = []
        if not watchdog_enabled(self.localai):
            return [{"service": "*", "event": "disabled"}]
        for svc in self.services:
            events.append(self._check_service(svc))
        self._write_status(events)
        return events

    def _check_service(self, svc):
        if not svc.desired():
            self.failures[svc.name] = 0
            return {"service": svc.name, "event": "not-desired"}
        state = svc.state()
        if state and state.get("pid") and state.get("port"):
            pid, port_no = int(state["pid"]), int(state["port"])
            if compiler_resident._pid_alive(pid) and _healthy(
                    port_no, svc.health_path):
                self.failures[svc.name] = 0
                return {"service": svc.name, "event": "healthy",
                        "pid": pid, "port": port_no}
            reason = ("pid %d dead" % pid
                      if not compiler_resident._pid_alive(pid)
                      else "pid %d unhealthy on port %d" % (pid, port_no))
        elif state:
            reason = "attach config incomplete: %r" % (state,)
        else:
            reason = "attach config missing/corrupt"
        # Dead, unhealthy or broken attach: restart rewrites the state.
        _append_log(self.localai, "%s %s -> restart" % (svc.name, reason))
        try:
            ok = bool(svc.restart())
        except Exception as exc:  # restart path itself broke
            ok, reason = False, "%s; restart raised %r" % (reason, exc)
        if ok:
            self.failures[svc.name] = 0
            self.restarts[svc.name] += 1
            new = svc.state() or {}
            _append_log(self.localai, "%s restarted pid=%s port=%s"
                        % (svc.name, new.get("pid"), new.get("port")))
            return {"service": svc.name, "event": "restarted",
                    "reason": reason, "pid": new.get("pid"),
                    "port": new.get("port")}
        self.failures[svc.name] += 1
        event = {"service": svc.name, "event": "restart-failed",
                 "reason": reason,
                 "consecutive_failures": self.failures[svc.name]}
        if self.failures[svc.name] == self.alarm_after:  # record once per failure streak, no spam
            event["event"] = "alarm"
            _append_log(self.localai,
                        "ALARM %s restart failed %d times consecutively: %s"
                        % (svc.name, self.failures[svc.name], reason))
            record_degradation(
                svc.name,
                "watchdog restart failed %d times: %s"
                % (self.failures[svc.name], reason), self.localai)
            if self.on_alarm:
                try:
                    self.on_alarm(event)
                except Exception:
                    pass
        return event

    def _write_status(self, events):
        try:
            _write_json(status_path(self.localai), {
                "time": time.time(), "enabled": True,
                "events": events, "failures": self.failures,
                "restarts": self.restarts})
        except OSError:
            pass

    # -- background loop ---------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()

        def loop():
            while not self._stop.is_set():
                try:
                    events = self.check_once()
                except Exception as exc:
                    _append_log(self.localai, "watchdog loop error %r" % exc)
                    events = []
                worst = max(self.failures.values(), default=0)
                delay = self.interval_s
                if worst:
                    delay = min(MAX_BACKOFF_S,
                                self.interval_s * (2 ** min(worst, 5)))
                self._stop.wait(delay)

        self._thread = threading.Thread(target=loop, daemon=True,
                                        name="resident-watchdog")
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None


_WATCHDOG = None


def ensure_watchdog(localai=None):
    """Start the in-process watchdog once (menu/chat entry points)."""
    global _WATCHDOG
    localai = Path(localai) if localai else localai_dir()
    if not watchdog_enabled(localai):
        return None
    if _WATCHDOG is None:
        _WATCHDOG = ResidentWatchdog(localai).start()
    return _WATCHDOG


def status(localai=None):
    localai = Path(localai) if localai else localai_dir()
    return {"enabled": watchdog_enabled(localai),
            "config": load_config(localai),
            "last": _read_json(status_path(localai)),
            "compiler_state": compiler_resident.read_state(localai),
            "image_state": _read_json(image_state_path(localai))}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    localai = localai_dir()
    if "--off" in argv or "--on" in argv:
        cfg = load_config(localai)
        cfg["enabled"] = "--on" in argv
        save_config(localai, cfg)
        print("watchdog", "on" if cfg["enabled"] else "off")
        return 0
    if "--once" in argv:
        events = ResidentWatchdog(localai).check_once()
        print(json.dumps(events, ensure_ascii=False))
        return 0 if all(e["event"] in ("healthy", "restarted",
                                        "not-desired", "disabled")
                        for e in events) else 1
    if "--daemon" in argv:
        dog = ResidentWatchdog(localai).start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            dog.stop()
        return 0
    print(json.dumps(status(localai), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
