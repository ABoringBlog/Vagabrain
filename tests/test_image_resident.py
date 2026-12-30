import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from image_resident import (ResidentError, ResidentImageServer,  # noqa: E402
                            ResidentManager, split_planner_args)

PNG = base64.b64encode(b"\x89PNG-fake").decode()


class FakeSD(BaseHTTPRequestHandler):
    posts = []

    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"configured": True})

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        FakeSD.posts.append(json.loads(self.rfile.read(n)))
        self._json({"status": "completed", "images": [PNG]})


class SplitTest(unittest.TestCase):
    def test_split(self):
        ctx, gen = split_planner_args([
            "--backend", "cpu", "--params-backend", "diffusion=disk",
            "--max-ram", "0.917", "--threads", "4", "--mmap",
            "--vae-segmented", "--vae-scratch-dir", "/tmp/scratch",
            "--vae-workspace-mb", "256",
            "--checkpoint-dir", "/tmp/ckpt"])
        self.assertIn("--max-ram", ctx)
        self.assertNotIn("--vae-segmented", ctx)
        self.assertTrue(gen["vae_tiling_params"]["segmented"])
        self.assertFalse(gen["vae_tiling_params"]["enabled"])
        self.assertEqual(gen["checkpoint_dir"], "/tmp/ckpt")
        self.assertEqual(gen["vae_tiling_params"]["workspace_bytes"],
                         256 * 1024 * 1024)

    def test_disable_prefetch_is_ctx(self):
        # Planner emits --disable-prefetch at tiny budgets; it is a
        # context setting, not an unmapped flag (unmapped raised and
        # silently forced one-shot fallback in the extreme case).
        ctx, gen = split_planner_args([
            "--backend", "cpu", "--max-ram", "0.400",
            "--disable-prefetch", "--no-mmap"])
        self.assertIn("--disable-prefetch", ctx)
        self.assertIn("--no-mmap", ctx)
        self.assertEqual(gen, {})

    def test_unknown_flag_refused(self):
        with self.assertRaises(ResidentError):
            split_planner_args(["--vae-tiling"])


class ResidentTest(unittest.TestCase):
    def setUp(self):
        FakeSD.posts = []
        self.httpd = HTTPServer(("127.0.0.1", 0), FakeSD)
        threading.Thread(target=self.httpd.serve_forever,
                         daemon=True).start()
        self.tmp = tempfile.mkdtemp()
        self.binary = Path(self.tmp) / "sd-server"
        self.binary.write_bytes(b"fake")

    def tearDown(self):
        self.httpd.shutdown()

    def make(self, tier="pixelwave"):
        srv = ResidentImageServer(
            self.binary, tier, ["--diffusion-model", "m.gguf"],
            ["--max-ram", "2.0", "--vae-segmented"], self.tmp)
        srv.port = self.httpd.server_address[1]
        srv.proc = type("P", (), {"poll": lambda s: None,
                                  "pid": 4242})()
        return srv

    def test_second_generation_reuses_process(self):
        srv = self.make()
        pid = srv.proc.pid
        out1 = srv.generate("cat", "bad", 512, 512, 4, seed=42,
                            output=Path(self.tmp) / "1.png")
        out2 = srv.generate("dog", "bad", 512, 512, 4, seed=43,
                            output=Path(self.tmp) / "2.png")
        self.assertEqual(srv.proc.pid, pid)
        self.assertEqual(srv.generations, 2)
        self.assertEqual(out1.read_bytes(), out2.read_bytes())
        self.assertEqual(FakeSD.posts[1]["prompt"], "dog")
        self.assertTrue(
            FakeSD.posts[0]["vae_tiling_params"]["segmented"])

    def test_cfg_overrides_tier_default_per_request(self):
        srv = self.make()
        srv.generate("cat", "", 512, 512, 4, cfg=7.5,
                     output=Path(self.tmp) / "c.png")
        sp = FakeSD.posts[0]["sample_params"]
        self.assertEqual(sp["guidance"]["txt_cfg"], 7.5)
        srv.generate("cat", "", 512, 512, 4,
                     output=Path(self.tmp) / "d.png")
        self.assertNotIn("guidance", FakeSD.posts[1]["sample_params"])

    def test_manager_restarts_on_tier_change(self):
        mgr = ResidentManager()
        a = mgr.get(self.binary, "pixelwave", [], ["--max-ram", "2"],
                    self.tmp)
        a.proc = type("P", (), {"poll": lambda s: None,
                                "terminate": lambda s: None,
                                "wait": lambda s, timeout=None: 0})()
        b = mgr.get(self.binary, "pixelwave", [], ["--max-ram", "2"],
                    self.tmp)
        self.assertIs(a, b)
        c = mgr.get(self.binary, "lustify", [], ["--max-ram", "2"],
                    self.tmp)
        self.assertIsNot(a, c)

    def test_reuse_refreshes_per_request_gen_defaults(self):
        # Same startup ctx reuses the process, but checkpoint-dir /
        # vae workspace / resume-from are per-request: generation 2
        # must not inherit generation 1's values.
        mgr = ResidentManager()
        a = mgr.get(self.binary, "pixelwave", [],
                    ["--max-ram", "0.917", "--vae-segmented",
                     "--vae-workspace-mb", "64",
                     "--checkpoint-dir", "/tmp/ckpt1"], self.tmp)
        a.proc = type("P", (), {"poll": lambda s: None,
                                "terminate": lambda s: None,
                                "wait": lambda s, timeout=None: 0})()
        b = mgr.get(self.binary, "pixelwave", [],
                    ["--max-ram", "0.917", "--vae-segmented",
                     "--vae-workspace-mb", "256",
                     "--checkpoint-dir", "/tmp/ckpt2"], self.tmp)
        self.assertIs(a, b)
        self.assertEqual(b.gen_defaults["checkpoint_dir"], "/tmp/ckpt2")
        self.assertEqual(
            b.gen_defaults["vae_tiling_params"]["workspace_bytes"],
            256 * 1024 * 1024)
        # A one-shot resume must not stick to the next generation.
        mgr.get(self.binary, "pixelwave", [],
                ["--max-ram", "0.917", "--resume-from", "/tmp/old"],
                self.tmp)
        self.assertEqual(b.gen_defaults.get("resume_from"), "/tmp/old")
        mgr.get(self.binary, "pixelwave", [],
                ["--max-ram", "0.917",
                 "--checkpoint-dir", "/tmp/ckpt3"], self.tmp)
        self.assertNotIn("resume_from", b.gen_defaults)
        self.assertEqual(b.gen_defaults["checkpoint_dir"], "/tmp/ckpt3")


class SpawnRetryTest(unittest.TestCase):
    def test_early_exit_retried_then_succeeds(self):
        import image_resident
        tmp = tempfile.mkdtemp()
        binary = Path(tmp) / "sd-server"
        binary.write_text("x")
        srv = ResidentImageServer(str(binary), "pixelwave", [],
                                  ["--max-ram", "2"], tmp)
        srv._request = lambda *a, **k: {"configured": True}
        spawns = []

        class Dead:
            returncode = 3221225794
            pid = 111

            def poll(self):
                return self.returncode

        class Alive:
            returncode = None
            pid = 222

            def poll(self):
                return None

        real_popen, real_sleep = (image_resident.subprocess.Popen,
                                  image_resident.time.sleep)
        image_resident.subprocess.Popen = lambda *a, **k: (
            spawns.append(1) or (Dead() if len(spawns) == 1 else Alive()))
        image_resident.time.sleep = lambda s: None
        try:
            srv.start(timeout=10, attempts=3)
        finally:
            image_resident.subprocess.Popen = real_popen
            image_resident.time.sleep = real_sleep
        self.assertEqual(len(spawns), 2)
        self.assertEqual(srv.proc.pid, 222)


if __name__ == "__main__":
    unittest.main()
