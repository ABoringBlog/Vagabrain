"""Batch-1 regression: model identity + no fake READY/VERIFIED.

Four rejection classes must never reach READY/VERIFIED: a foreign
service occupying the port, wrong model identity, missing/corrupt
files (incl. missing GGUF shards), and partial installation. A
complete, verified model must still pass.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import portable_runtime as port


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IdentityMatchTests(unittest.TestCase):
    FAST = "/ai/models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf"

    def test_correct_identity_forms(self):
        for cand in (self.FAST,
                     "models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf",
                     "Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf",
                     "Qwen3.6-35B-A3B", "fast"):
            self.assertTrue(port.model_identity_matches(self.FAST, "fast", [cand]), cand)

    def test_wrong_tier_rejected(self):
        self.assertFalse(port.model_identity_matches(
            self.FAST, "fast",
            ["models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf"]))

    def test_wrong_shard_set_rejected(self):
        expected = "/ai/models/demo-c/demo-c-Q4_K_M-00001-of-00040.gguf"
        self.assertFalse(port.model_identity_matches(
            expected, "custom:demo-c", ["demo-a-Q4_K_M-00001-of-00040.gguf"]))
        self.assertTrue(port.model_identity_matches(
            expected, "custom:demo-c", ["demo-c-Q4_K_M"]))
        self.assertTrue(port.model_identity_matches(
            expected, "custom:demo-c", [expected]))

    def test_empty_candidates_rejected(self):
        self.assertFalse(port.model_identity_matches(self.FAST, "fast", [None, ""]))


class EngineReadyTests(unittest.TestCase):
    def _engine(self, chat, model_id):
        eng = chat.Engine.__new__(chat.Engine)
        eng.key = "fast"
        eng.started = time.monotonic()
        eng.url = eng.model = eng.context = None
        eng.expected_model = port.text_model_path("fast")
        eng.proc = mock.Mock()
        eng.proc.poll.return_value = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        eng.portfile = Path(tmp.name) / "port"
        eng.portfile.write_text("8765")
        eng.logpath = Path(tmp.name) / "chat-fast.log"

        def fake_api(url, timeout=0.6, body=None):
            if url.endswith("/health"):
                return {"status": "ok"}
            if url.endswith("/v1/models"):
                return {"data": [{"id": model_id}]}
            if url.endswith("/props"):
                return {"default_generation_settings": {"n_ctx": 16384}}
            raise AssertionError(url)
        return eng, fake_api

    def test_foreign_service_not_ready(self):
        import chat
        eng, fake = self._engine(
            chat, "models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf")
        with mock.patch.object(chat, "api_json", fake):
            with self.assertRaises(chat.IdentityError):
                eng.ready()

    def test_correct_service_ready(self):
        import chat
        eng, fake = self._engine(
            chat, "models/qwen36-35b/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf")
        with mock.patch.object(chat, "api_json", fake):
            self.assertTrue(eng.ready())
        self.assertEqual(eng.context, 16384)

    def test_occupied_port_refused_before_spawn(self):
        import chat
        with mock.patch.object(chat, "api_json",
                               lambda url, timeout=0.6, body=None: {"status": "ok"}):
            with self.assertRaises(RuntimeError):
                chat.Engine("fast")


class BuiltinStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.menu = load("ai_win_menu_test", "ai-win.py")

    def _sparse(self, root, rel, size):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def test_missing_and_partial_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(self.menu.builtin_state("upscale", root), "NOT INSTALLED")
            # partial multi-component install: main file only
            rel, size = self.menu.BUILTIN_FILES["image:max"][0]
            self._sparse(root, rel, size)
            self.assertEqual(self.menu.builtin_state("image:max", root), "NOT INSTALLED")

    def test_corrupt_size_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            self._sparse(root, rel, size - 1)
            self.assertEqual(self.menu.builtin_state("upscale", root), "SIZE MISMATCH")

    def test_size_ok_without_sha_record_is_unverified(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            self._sparse(root, rel, size)
            self.assertEqual(self.menu.builtin_state("upscale", root), "UNVERIFIED")

    def test_verified_record_allows_ready_and_stale_record_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            path = self._sparse(root, rel, size)
            (root / "config").mkdir()
            record = {rel: {"size": size, "mtime": int(path.stat().st_mtime),
                            "sha256": "a" * 64}}
            (root / "config/model-verification.json").write_text(json.dumps(record))
            self.assertEqual(self.menu.builtin_state("upscale", root), "READY")
            record[rel]["mtime"] += 10
            (root / "config/model-verification.json").write_text(json.dumps(record))
            self.assertEqual(self.menu.builtin_state("upscale", root), "UNVERIFIED")

    def test_deployment_never_verified_without_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(self.menu.deployment_state(root), "NOT VERIFIED")
            (root / "REPORT.md").write_text("DEPLOYMENT_VERIFIED\n")
            # marker alone, models missing: partial, not verified
            with mock.patch.object(self.menu.admin, "visible", lambda key: True):
                self.assertEqual(self.menu.deployment_state(root),
                                 "PARTIAL - see model states")
            # marker + the only visible model verified: verified
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            path = self._sparse(root, rel, size)
            (root / "config").mkdir(exist_ok=True)
            (root / "config/model-verification.json").write_text(json.dumps(
                {rel: {"size": size, "mtime": int(path.stat().st_mtime),
                       "sha256": "b" * 64}}))
            with mock.patch.object(self.menu.admin, "visible",
                                   lambda key: key == "upscale"):
                self.assertEqual(self.menu.deployment_state(root), "VERIFIED")


class CustomEntryStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.deploy = load("deploy_model_test", "deploy-model.py")

    def test_missing_shards_rejected_complete_set_ready(self):
        with tempfile.TemporaryDirectory() as d:
            first = Path(d) / "demo-Q4_K_M-00001-of-00003.gguf"
            first.write_bytes(b"x" * 16)
            entry = {"id": "demo", "type": "text", "name": "demo",
                     "path": str(first)}
            self.assertEqual(self.deploy.entry_state(entry), "NOT INSTALLED")
            for i in (2, 3):
                (Path(d) / ("demo-Q4_K_M-%05d-of-00003.gguf" % i)).write_bytes(b"x" * 16)
            self.assertEqual(self.deploy.entry_state(entry), "READY")

    def test_zero_byte_and_missing_component_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            empty = Path(d) / "empty.gguf"
            empty.write_bytes(b"")
            self.assertEqual(self.deploy.entry_state(
                {"id": "e", "type": "text", "name": "e", "path": str(empty)}),
                "NOT INSTALLED")
            main = Path(d) / "main.gguf"
            main.write_bytes(b"x" * 16)
            entry = {"id": "m", "type": "image", "name": "m", "path": str(main),
                     "files": [{"path": str(main), "size": 16},
                               {"path": str(Path(d) / "vae.safetensors"), "size": 8}]}
            self.assertEqual(self.deploy.entry_state(entry), "NOT INSTALLED")


if __name__ == "__main__":
    unittest.main()
