"""Exercise the Windows gate's planner -> resident path without opening a model."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from image_specs import TIERS
from image_resident import ResidentManager, split_planner_args
from memory_planner import DeviceProbe, MemoryProbe, ModelSpec, make_plan, sd_cli_args, GIB, MIB
from runner_integration import planner_args

SPEC = ModelSpec("pixelwave", 12701058080, 3375*MIB, 320*MIB, 512, 512, 4)


def device(free=6*GIB):
    return DeviceProbe("Windows", 4, MemoryProbe(8*GIB, free, "test"))


def gate_args(gb, free=6*GIB):
    env = dict(IMAGE_MEMORY_BUDGET_GB=str(gb), IMAGE_THREADS="4",
               LOCALAI_HOME=str(ROOT.parent / "fixture-home"),
               IMAGE_CHECKPOINT_DIR=str(ROOT.parent / "fixture-ckpt"))
    sizes = dict(pixelwave=12701058080, t5=3200*MIB, clip=235*MIB, ae=320*MIB)
    def size(path):
        return next(n for k, n in sizes.items() if Path(path).name.startswith(k))
    with patch("model_scan.os.path.getsize", side_effect=size), \
            patch("model_scan.os.path.isfile", return_value=True):
        return planner_args("pixelwave", TIERS["pixelwave"][1], str(ROOT),
                            512, 512, 4, True, device(free), env) + ["--threads", "4"]


class PixelWaveBudget(unittest.TestCase):
    def test_full_im2col_alone_exceeds_workspace(self):
        for gb in (1, 2):
            with self.subTest(gb=gb):
                p = make_plan(device(), SPEC, gb*GIB)
                self.assertLess(p.workspace_bytes, 1152*MIB)
                self.assertTrue(p.vae_exact_halo_required)
                self.assertIn("--vae-segmented", sd_cli_args(p))

    def test_no_phantom_minimum_or_canceled_targets(self):
        for n in (0, 1, 32, 128, 256, 512):
            with self.subTest(mib=n), self.assertRaises(ValueError):
                make_plan(device(), SPEC, n*MIB)

    def test_probe_zero_even_with_compiler_pages(self):
        with self.assertRaises(ValueError):
            make_plan(device(0), SPEC, GIB, reclaimable_bytes=2*GIB)

    def test_runner_cannot_turn_refusal_into_unbounded_fallback(self):
        with self.assertRaises(ValueError):
            gate_args(1, 0)

    def test_failed_scan_under_cap_refuses(self):
        with self.assertRaises(ValueError):
            planner_args("pixelwave", [], str(ROOT), 512, 512, 4, True,
                         device(), dict(IMAGE_MEMORY_BUDGET_GB="1", IMAGE_CHECKPOINT="off"))

    def test_no_double_booked_cache_or_prefetch(self):
        for gb in (1, 2):
            with self.subTest(gb=gb):
                p = make_plan(device(), SPEC, gb*GIB)
                self.assertIn("vae=disk", p.params_backend)
                self.assertFalse(p.prefetch)
                self.assertLessEqual(p.max_ram_gib*GIB + p.io_buffer_bytes + p.runtime_bytes, gb*GIB)
                self.assertLessEqual(sum((p.runtime_bytes,p.io_buffer_bytes,p.workspace_bytes,
                                          p.activation_bytes,p.weight_cache_bytes)), gb*GIB)

    def test_bare_prefetch_flag(self):
        ctx, gen = split_planner_args(["--disable-prefetch", "--threads", "4"])
        self.assertEqual(ctx, ["--disable-prefetch", "--threads", "4"])
        self.assertFalse(gen)

    def test_real_tier_resident_command_and_payload(self):
        for gb in (1, 2):
            with self.subTest(gb=gb):
                args = gate_args(gb)
                srv = ResidentManager().get("sd-server", "pixelwave", TIERS["pixelwave"][1], args, ROOT)
                self.assertIn("--no-mmap", srv.cmd)
                self.assertNotIn("--mmap", srv.cmd)
                self.assertNotIn("--eager-load", srv.cmd)
                self.assertIn("--disable-prefetch", srv.cmd)
                self.assertEqual(srv.cmd.count("--threads"), 1)
                self.assertEqual(srv.cmd[srv.cmd.index("--threads")+1], "4")
                self.assertEqual(srv.cmd[srv.cmd.index("--sampling-method")+1], "euler")
                t = srv.gen_defaults["vae_tiling_params"]
                self.assertTrue(t["segmented"])
                self.assertFalse(t["enabled"])
                self.assertGreater(t["workspace_bytes"], 0)
                self.assertTrue(t["scratch_dir"])
                self.assertIn("checkpoint_dir", srv.gen_defaults)

    def test_reuse_refreshes_per_request_fields(self):
        mgr = ResidentManager()
        srv = mgr.get("sd-server", "pixelwave", [], ["--checkpoint-dir", "first"], ROOT)
        srv.proc = type("P", (), {"poll": lambda self: None})()
        again = mgr.get("sd-server", "pixelwave", [], ["--checkpoint-dir", "second"], ROOT)
        self.assertIs(srv, again)
        self.assertEqual(again.gen_defaults["checkpoint_dir"], "second")

    def test_server_checkpoint_and_scratch_write_policy(self):
        args = gate_args(1)
        srv = ResidentManager().get("sd-server", "pixelwave", TIERS["pixelwave"][1], args, ROOT)
        self.assertIn("--output-dir", srv.cmd)
        output = Path(srv.cmd[srv.cmd.index("--output-dir")+1])
        self.assertTrue(Path(srv.gen_defaults["checkpoint_dir"]).is_relative_to(output))
        self.assertTrue(Path(srv.gen_defaults["vae_tiling_params"]["scratch_dir"]).is_relative_to(output))
        self.assertNotEqual(output, ROOT)
        self.assertNotEqual(output, Path(output.anchor))

    def test_strict_plan_resident_round_trip(self):
        # Exercise the same image specs, pin, split and HTTP serialization
        # that _generate uses. Never send the source prompt to a service.
        import json
        import tempfile
        import os
        import hashlib
        from tests.test_image_resident import FakeSD
        from http.server import HTTPServer
        from threading import Thread
        source = ROOT.parents[1] / "run2-compiled.json"
        if not source.is_file():
            self.skipTest("gate source unavailable")
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),
                         "548d78f95dc235e1b65748472694fc9db87f8fb7996c54c9ec2c9588bb011a48")
        spec = json.loads(source.read_text(encoding="utf-8-sig"))["pixelwave"]
        with HTTPServer(("127.0.0.1",0),FakeSD) as endpoint, tempfile.TemporaryDirectory() as temp:
            thread = Thread(target=endpoint.serve_forever,daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"NO_PROXY":"127.0.0.1"}):
                    for gb in (1,2):
                        srv = ResidentManager().get("stub", "pixelwave", TIERS["pixelwave"][1], gate_args(gb), ROOT)
                        srv.port = endpoint.server_port
                        srv.proc = type("P", (), {"poll": lambda self: None})()
                        srv.generate(spec["prompt"],spec.get("negative") or "",512,512,4,seed=42,
                                     cfg=spec["cfg"],output=Path(temp)/"fake.png")
                        payload = FakeSD.posts.pop()
                        self.assertTrue(payload["prompt"]==spec["prompt"])
                        self.assertTrue(payload["negative_prompt"]==(spec.get("negative") or ""))
                        self.assertEqual([payload[k] for k in ("width","height","seed")],[512,512,42])
                        self.assertEqual(payload["sample_params"],{"sample_steps":4,"guidance":{"txt_cfg":1.0}})
                        self.assertTrue(payload["vae_tiling_params"]["segmented"])
                        self.assertFalse(payload["vae_tiling_params"]["enabled"])
                        self.assertIn("checkpoint_dir",payload)
            finally:
                endpoint.shutdown()
                thread.join()

    def test_roomy_streamed_vae_is_charged(self):
        p=make_plan(device(),SPEC,None)
        self.assertIn("vae=cpu",p.params_backend)
        self.assertLessEqual(p.runtime_bytes+p.workspace_bytes+p.io_buffer_bytes+p.activation_bytes+
                             p.weight_cache_bytes+SPEC.vae_bytes,p.budget_bytes)

    def test_auto_roomy_unchanged(self):
        args = gate_args("auto")
        self.assertIn("--mmap", args)
        self.assertNotIn("--disable-prefetch", args)
        self.assertNotIn("--vae-segmented", args)


if __name__ == "__main__":
    unittest.main()
