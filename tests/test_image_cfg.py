#!/usr/bin/env python3
"""IMAGE_CFG override: compiler/profile cfg must reach one-shot runners."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")
import portable_image_runner as runner


class ImageCfgTest(unittest.TestCase):
    def test_replaces_tier_cfg_in_place(self):
        with mock.patch.dict(os.environ, {"IMAGE_CFG": "7.5"}):
            out = runner.apply_cfg_override(["-m", "x", "--cfg-scale", "5.0", "--type", "q8_0"])
        self.assertEqual(out, ["-m", "x", "--cfg-scale", "7.5", "--type", "q8_0"])
        self.assertEqual(out.count("--cfg-scale"), 1)

    def test_no_env_keeps_tier_cfg(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            out = runner.apply_cfg_override(["--cfg-scale", "1.0"])
        self.assertEqual(out, ["--cfg-scale", "1.0"])

    def test_appends_when_tier_has_no_cfg(self):
        with mock.patch.dict(os.environ, {"IMAGE_CFG": "3"}):
            out = runner.apply_cfg_override(["-m", "x"])
        self.assertEqual(out, ["-m", "x", "--cfg-scale", "3.0"])

    def test_invalid_cfg_refused(self):
        for bad in ("0", "-1", "101", "abc"):
            with mock.patch.dict(os.environ, {"IMAGE_CFG": bad}):
                with self.assertRaises(ValueError):
                    runner.apply_cfg_override(["--cfg-scale", "5.0"])

    def test_shell_and_win_runners_carry_override(self):
        sh = (ROOT / "run-image.sh").read_text(encoding="utf-8")
        self.assertIn("${IMAGE_CFG:-", sh)
        self.assertNotIn("--cfg-scale 5.0", sh)
        win = (ROOT / "win11" / "run-image-win.py").read_text(encoding="utf-8")
        self.assertIn("apply_cfg_override", win)

    def test_build_env_carries_and_clears_cfg(self):
        import image_chat
        with mock.patch.dict(os.environ, {"IMAGE_CFG": "9"}):
            self.assertEqual(image_chat.build_env(1, "n", cfg=2.25)["IMAGE_CFG"], "2.25")
            self.assertNotIn("IMAGE_CFG", image_chat.build_env(1, "n"))

    def _fake_app(self):
        import image_chat
        app = image_chat.App.__new__(image_chat.App)
        app.transcript, app.buf, app.cursor, app.scroll = [], "", 0, 0
        app.message = ""
        app.steps, app.w, app.h, app.strength = 4, 512, 512, 0.75
        app.negative, app.cfg = "compiled-neg", 2.25
        app.pending_compiled = {
            "original": "orig", "prompt": "compiled",
            "negative": "compiled-neg",
            "pre": (28, 1024, 1024, 0.75, "orig-neg", None)}
        app.editing_compiled = None
        app.generated = []
        app.start_generation = lambda o, p, n: app.generated.append((o, p, n))
        return app

    def test_compiled_choice_n_restores_cfg(self):
        app = self._fake_app()
        self.assertTrue(app.compiled_choice("n"))
        self.assertIsNone(app.cfg)
        self.assertEqual(app.steps, 28)

    def test_compiled_choice_y_keeps_cfg(self):
        app = self._fake_app()
        self.assertTrue(app.compiled_choice("y"))
        self.assertEqual(app.cfg, 2.25)


if __name__ == "__main__":
    unittest.main()
