import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import compiler_resident as resident
import memory_planner as planner

FAKE_SERVER = textwrap.dedent("""
    import json, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    port = int(sys.argv[sys.argv.index('--port') + 1])
    # touch ~64MiB so working-set trim has something to drop
    buf = bytearray(64 * 1024 * 1024)
    for i in range(0, len(buf), 4096):
        buf[i] = 1
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            self.rfile.read(n)
            body = json.dumps({"choices": [{"message": {"content":
                json.dumps({"prompt": "a cat", "negative": "blurry",
                            "steps": 20, "cfg": 7, "width": 1024,
                            "height": 1024})}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers(); self.wfile.write(body)
    HTTPServer(('127.0.0.1', port), H).serve_forever()
""")


class CompilerResidentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.localai = root / "localai"
        self.model = root / "model.gguf"
        self.model.write_bytes(b"GGUF" + b"\0" * 1024)
        self.server = root / "fake-llama-server"
        self.server.write_text("#!/usr/bin/env python3\n" + FAKE_SERVER)
        self.server.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_local_copy_sha_verified_and_reused(self):
        data = b"compiler-model-bytes" * 1000
        src = Path(self.tmp.name) / "src.gguf"
        src.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        dst = resident.ensure_local_copy(src, self.localai, "m.gguf", sha)
        self.assertEqual(dst.read_bytes(), data)
        # wrong sha refuses
        self.assertIsNone(resident.ensure_local_copy(
            src, self.localai, "bad.gguf", "0" * 64))
        # reuse without source present
        src.unlink()
        self.assertEqual(resident.ensure_local_copy(
            src, self.localai, "m.gguf", sha), dst)
        self.assertGreater(resident.remove_local_copy(self.localai, "m.gguf"), 0)

    def test_resident_compile_twice_same_pid(self):
        comp = resident.ResidentCompiler(self.localai, self.model,
                                         binary=self.server, threads=1)
        try:
            out1 = comp.complete("sys", "cat")
            pid1 = comp.pid
            out2 = comp.complete("sys", "cat again")
            self.assertIn("a cat", out1)
            self.assertIn("a cat", out2)
            self.assertEqual(comp.pid, pid1)
            self.assertEqual(comp.starts, 1)  # second compile: no reload
            state = resident.read_state(self.localai)
            self.assertEqual(state["pid"], pid1)
            # attach from a second manager: same pid, no new start
            other = resident.ResidentCompiler(self.localai, self.model,
                                              binary=self.server, threads=1)
            self.assertTrue(other.ensure())
            self.assertEqual(other.pid, pid1)
            self.assertEqual(other.starts, 0)
        finally:
            comp.stop()

    def test_idle_trim_drops_working_set(self):
        comp = resident.ResidentCompiler(self.localai, self.model,
                                         binary=self.server, threads=1)
        try:
            self.assertIsNotNone(comp.complete("sys", "cat"))
            method, before, after = comp.trim_now()
            self.assertNotEqual(method, "none")
            # process_madvise needs ptrace attach; sandboxed CI may EPERM
            # (fadvise page-cache drop still runs). Assert the RSS drop
            # only where PAGEOUT actually succeeded.
            if "PAGEOUT" in method or "EmptyWorkingSet" in method:
                self.assertLess(after, before)
        finally:
            comp.stop()

    def test_planner_counts_reclaimable(self):
        dev = planner.DeviceProbe(
            "Linux", 4, planner.MemoryProbe(8 << 30, 1 << 30, "test"))
        spec = planner.ModelSpec("t", 10 << 30, 8 << 30, 1 << 30, 512, 512)
        base = planner.make_plan(dev, spec)
        boosted = planner.make_plan(dev, spec,
                                    reclaimable_bytes=512 * 1024 * 1024)
        self.assertGreater(boosted.budget_bytes, base.budget_bytes)

    def test_server_command_mmap_never_mlock(self):
        cmd = resident.server_command("llama-server", "m.gguf", 1234, 4)
        self.assertIn("127.0.0.1", cmd)
        self.assertNotIn("--mlock", cmd)
        self.assertTrue(any("mmap" in a for a in cmd))


if __name__ == "__main__":
    unittest.main()
