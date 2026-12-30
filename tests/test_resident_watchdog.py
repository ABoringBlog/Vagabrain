import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import compiler_resident
import resident_watchdog as wd

FAKE_LLAMA = textwrap.dedent("""
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    port = int(sys.argv[sys.argv.index('--port') + 1])
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0)); self.rfile.read(n)
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"ok"}}]}')
    HTTPServer(('127.0.0.1', port), H).serve_forever()
""")

FAKE_SD = textwrap.dedent("""
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    port = int(sys.argv[sys.argv.index('--listen-port') + 1])
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"status":"ready"}')
    HTTPServer(('127.0.0.1', port), H).serve_forever()
""")


def kill(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    for _ in range(50):
        if not compiler_resident._pid_alive(pid):
            return
        time.sleep(0.1)


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.localai = root / "localai"
        self.model = root / "model.gguf"
        self.model.write_bytes(b"GGUF" + b"\0" * 64)
        self.llama = root / "fake-llama-server"
        self.llama.write_text("#!/usr/bin/env python3\n" + FAKE_LLAMA)
        self.llama.chmod(0o755)
        self.sd = root / "fake-sd-server"
        self.sd.write_text("#!/usr/bin/env python3\n" + FAKE_SD)
        self.sd.chmod(0o755)
        self.pids = []

    def tearDown(self):
        for pid in self.pids:
            kill(pid)
        self.tmp.cleanup()

    def _compiler_service(self):
        comp = compiler_resident.ResidentCompiler(
            self.localai, self.model, binary=self.llama, threads=1)
        svc = wd.CompilerService(self.localai)
        svc.desired = lambda: True
        svc.restart = comp.ensure
        return svc, comp

    def test_killed_compiler_auto_restarts_new_pid(self):
        svc, comp = self._compiler_service()
        dog = wd.ResidentWatchdog(self.localai, services=[svc])
        ev = dog.check_once()[0]
        self.assertEqual(ev["event"], "restarted")  # missing attach -> start
        pid1 = ev["pid"]
        self.pids.append(pid1)
        self.assertEqual(dog.check_once()[0]["event"], "healthy")
        kill(pid1)  # simulate cleanup kill / crash
        ev = dog.check_once()[0]
        self.assertEqual(ev["event"], "restarted")
        self.assertNotEqual(ev["pid"], pid1)
        self.pids.append(ev["pid"])
        state = compiler_resident.read_state(self.localai)
        self.assertEqual(state["pid"], ev["pid"])  # attach rewritten
        self.assertEqual(dog.check_once()[0]["event"], "healthy")

    def test_corrupt_attach_repaired(self):
        svc, comp = self._compiler_service()
        dog = wd.ResidentWatchdog(self.localai, services=[svc])
        path = compiler_resident.state_path(self.localai)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        ev = dog.check_once()[0]
        self.assertEqual(ev["event"], "restarted")
        self.pids.append(ev["pid"])
        self.assertEqual(compiler_resident.read_state(self.localai)["pid"],
                         ev["pid"])

    def test_killed_image_server_revived_from_state_cmd(self):
        import image_resident
        port_no = image_resident.free_port()
        cmd = [sys.executable, str(self.sd), "--listen-port", str(port_no)]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        self.pids.append(proc.pid)
        state = {"pid": proc.pid, "port": port_no, "tier": "pixelwave",
                 "cmd": cmd, "cwd": str(self.sd.parent),
                 "started": time.time()}
        wd._write_json(wd.image_state_path(self.localai), state)
        svc = wd.ImageService(self.localai)
        dog = wd.ResidentWatchdog(self.localai, services=[svc])
        # wait healthy
        for _ in range(50):
            if dog.check_once()[0]["event"] == "healthy":
                break
            time.sleep(0.1)
        kill(proc.pid)
        ev = dog.check_once()[0]
        self.assertEqual(ev["event"], "restarted")
        self.assertNotEqual(ev["pid"], proc.pid)
        self.pids.append(ev["pid"])
        new = wd._read_json(wd.image_state_path(self.localai))
        self.assertEqual(new["pid"], ev["pid"])
        self.assertEqual(new["restarts"], 1)

    def test_clean_stop_not_revived(self):
        svc = wd.ImageService(self.localai)
        dog = wd.ResidentWatchdog(self.localai, services=[svc])
        self.assertEqual(dog.check_once()[0]["event"], "not-desired")

    def test_consecutive_failures_alarm_and_degradation_recorded(self):
        svc = wd.CompilerService(self.localai, starter=lambda: False)
        svc.desired = lambda: True
        alarms = []
        dog = wd.ResidentWatchdog(self.localai, services=[svc],
                                  alarm_after=3,
                                  on_alarm=alarms.append)
        events = [dog.check_once()[0]["event"] for _ in range(3)]
        self.assertEqual(events, ["restart-failed", "restart-failed",
                                  "alarm"])
        self.assertEqual(len(alarms), 1)
        lines = wd.degradation_path(self.localai).read_text(
            encoding="utf-8").strip().splitlines()
        rec = json.loads(lines[-1])
        self.assertEqual(rec["service"], "compiler")
        self.assertIn("3 times", rec["reason"])
        status = wd._read_json(wd.status_path(self.localai))
        self.assertEqual(status["failures"]["compiler"], 3)

    def test_degradation_never_silent(self):
        rec = wd.record_degradation("image", "one-shot fallback test",
                                    self.localai)
        lines = wd.degradation_path(self.localai).read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(json.loads(lines[-1])["reason"], rec["reason"])
        self.assertIn("ALARM degradation image",
                      wd.log_path(self.localai).read_text(encoding="utf-8"))

    def test_disabled_watchdog_noop(self):
        wd.save_config(self.localai, {"enabled": False, "interval_s": 15})
        svc, comp = self._compiler_service()
        dog = wd.ResidentWatchdog(self.localai, services=[svc])
        self.assertEqual(dog.check_once()[0]["event"], "disabled")
        self.assertFalse(wd.watchdog_enabled(self.localai))

    def test_background_loop_recovers(self):
        svc, comp = self._compiler_service()
        dog = wd.ResidentWatchdog(self.localai, services=[svc],
                                  interval_s=0.2).start()
        try:
            deadline = time.time() + 10
            pid1 = None
            while time.time() < deadline:
                state = compiler_resident.read_state(self.localai)
                if state and compiler_resident._pid_alive(state["pid"]):
                    pid1 = state["pid"]
                    break
                time.sleep(0.1)
            self.assertIsNotNone(pid1)
            self.pids.append(pid1)
            kill(pid1)
            deadline = time.time() + 10
            pid2 = None
            while time.time() < deadline:
                state = compiler_resident.read_state(self.localai)
                if state and state["pid"] != pid1 and \
                        compiler_resident._pid_alive(state["pid"]):
                    pid2 = state["pid"]
                    break
                time.sleep(0.1)
            self.assertIsNotNone(pid2)
            self.pids.append(pid2)
        finally:
            dog.stop()


if __name__ == "__main__":
    unittest.main()
