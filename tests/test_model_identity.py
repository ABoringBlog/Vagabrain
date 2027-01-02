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
                     "fast"):
            self.assertTrue(port.model_identity_matches(self.FAST, "fast", [cand]), cand)

    def test_strong_path_conflict_beats_weak_id(self):
        # Dot counterexample: /props model_path names another model
        # while /v1/models id says "fast" -- conflict must reject.
        self.assertFalse(port.model_identity_matches(
            self.FAST, "fast",
            ["fast", "/ai/models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf"]))
        self.assertFalse(port.model_identity_matches(
            self.FAST, "fast",
            [self.FAST, "/ai/models/qwen38-flash-next/Qwen3.8-Flash-Next-Uncensored.Q3_K_M.gguf"]))

    def test_same_basename_other_directory_rejected(self):
        self.assertFalse(port.model_identity_matches(
            self.FAST, "fast",
            ["/elsewhere/Qwen3.6-35B-A3B-Uncensored-xCloud-Q4_K_M.gguf"]))
        self.assertFalse(port.model_identity_matches(
            "/ai/models/demo-c/demo-c-Q4_K_M-00001-of-00040.gguf",
            "custom:demo-c", ["/tmp/demo-c/demo-c-Q4_K_M-00001-of-00040.gguf"]))

    def test_substring_display_id_rejected(self):
        self.assertFalse(port.model_identity_matches(
            self.FAST, "fast", ["Qwen3.6-35B-A3B"]))

    def test_shard_total_must_match(self):
        expected = "/ai/models/demo-c/demo-c-Q4_K_M-00001-of-00040.gguf"
        self.assertFalse(port.model_identity_matches(
            expected, "custom:demo-c",
            ["/ai/models/demo-c/demo-c-Q4_K_M-00001-of-00027.gguf"]))
        self.assertTrue(port.model_identity_matches(
            expected, "custom:demo-c",
            ["/ai/models/demo-c/demo-c-Q4_K_M-00002-of-00040.gguf"]))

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

    def _write(self, root, name, data):
        (root / "config").mkdir(exist_ok=True)
        (root / "config" / name).write_text(json.dumps(data))

    def test_forged_record_without_manifest_never_ready(self):
        # Dot counterexample: a*64 record + size + mtime must not pass.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            path = self._sparse(root, rel, size)
            self._write(root, "model-verification.json",
                        {rel: {"size": size, "mtime_ns": path.stat().st_mtime_ns,
                               "sha256": "a" * 64}})
            self.assertEqual(self.menu.builtin_state("upscale", root), "UNVERIFIED")
            # verify_models without a manifest only fingerprints.
            self.assertEqual(self.menu.verify_models(root), 0)
            self.assertEqual(self.menu.builtin_state("upscale", root), "UNVERIFIED")

    def test_manifest_verified_ready_and_mismatch_rejected(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            path = root / rel
            path.parent.mkdir(parents=True)
            data = b"\x01" * size
            path.write_bytes(data)
            self._write(root, "model-integrity-manifest.json",
                        {rel: {"size": size,
                               "sha256": hashlib.sha256(data).hexdigest()}})
            self.assertEqual(self.menu.builtin_state("upscale", root), "UNVERIFIED")
            self.assertEqual(self.menu.verify_models(root), 0)
            self.assertEqual(self.menu.builtin_state("upscale", root), "READY")
            # Same-size tamper, mtime restored to the same second but
            # different nanoseconds: no longer READY.
            st = path.stat()
            path.write_bytes(b"\x02" * size)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
            self.assertNotEqual(self.menu.builtin_state("upscale", root), "READY")
            # Re-verifying the corrupt file: HASH MISMATCH, rc != 0.
            self.assertNotEqual(self.menu.verify_models(root), 0)
            self.assertEqual(self.menu.builtin_state("upscale", root), "HASH MISMATCH")

    def test_record_disagreeing_with_manifest_is_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rel, size = self.menu.BUILTIN_FILES["upscale"][0]
            path = self._sparse(root, rel, size)
            self._write(root, "model-integrity-manifest.json",
                        {rel: {"size": size, "sha256": "b" * 64}})
            self._write(root, "model-verification.json",
                        {rel: {"size": size, "mtime_ns": path.stat().st_mtime_ns,
                               "sha256": "a" * 64}})
            self.assertEqual(self.menu.builtin_state("upscale", root), "HASH MISMATCH")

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
            (root / "config/model-integrity-manifest.json").write_text(json.dumps(
                {rel: {"size": size, "sha256": "b" * 64}}))
            (root / "config/model-verification.json").write_text(json.dumps(
                {rel: {"size": size, "mtime_ns": path.stat().st_mtime_ns,
                       "sha256": "b" * 64}}))
            with mock.patch.object(self.menu.admin, "visible",
                                   lambda key: key == "upscale"):
                self.assertEqual(self.menu.deployment_state(root), "VERIFIED")



class ManifestPathCollisionTests(unittest.TestCase):
    """Dot P0 (2027-01-02): the trusted-SHA dict must not ship at
    config/model-manifest.json, firstrun's deployment list path."""

    @classmethod
    def setUpClass(cls):
        cls.menu = load("ai_win_manifest_test", "ai-win.py")

    def test_shipped_manifests_do_not_collide(self):
        # Deployment list path: absent in repo (supplied by the SSD
        # deployment) or a list, never the trusted-SHA dict.
        deploy = ROOT / "config/model-manifest.json"
        if deploy.exists():
            self.assertIsInstance(json.loads(deploy.read_text()), list)
        integrity = json.loads(
            (ROOT / "config/model-integrity-manifest.json").read_text())
        self.assertIsInstance(integrity, dict)
        # Seeded Lustify entries parse as trusted expectations.
        manifest = self.menu._trusted_manifest(ROOT)
        for rel, size in (
                ("models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors",
                 13148974712),
                ("models/lustify/Qwen3VL-4B-Instruct-Q8_0.gguf", 4280406144),
                ("models/lustify/wan_2.1_vae.safetensors", 253815318)):
            entry = self.menu._manifest_entry(manifest, rel, size)
            self.assertIsNotNone(entry, rel)
            self.assertEqual(len(entry["sha256"]), 64)

    def test_firstrun_nonportable_lists_three_text_models(self):
        firstrun = load("firstrun_manifest_test", "firstrun.py")
        import model_admin as admin
        with tempfile.TemporaryDirectory() as d:
            manifest = Path(d) / "model-manifest.json"
            manifest.write_text(json.dumps([
                {"key": key, "repo": "example/" + key, "revision": "r1",
                 "files": [{"path": key + ".gguf", "bytes": 123}]}
                for key in ("qwen36-35b", "qwen38-flash-next",
                            "qwen35-397b")]))
            with mock.patch.object(firstrun, "PORTABLE", False), \
                    mock.patch.object(firstrun, "MANIFEST_FILE", manifest), \
                    mock.patch.object(admin, "required_path",
                                      lambda rel: True):
                entries = firstrun.model_entries()
            keys = [e["key"] for e in entries]
            for key in ("qwen36-35b", "qwen38-flash-next", "qwen35-397b"):
                self.assertIn(key, keys)

    def test_other_version_at_same_path_is_unverified_not_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel, size, *_ in self.menu.BUILTIN_FILES["image:lustify"]:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "wb") as f:
                    f.truncate(size)  # 14135121080 B main version
            (root / "config").mkdir()
            (root / "config/model-integrity-manifest.json").write_text(
                json.dumps({
                    "models/lustify/lustify-v10-krea-turbo-int8_convrot.safetensors":
                    [{"size": 13148974712, "sha256": "a" * 64}]}))
            self.assertEqual(
                self.menu.builtin_state("image:lustify", root),
                "UNVERIFIED")

class CustomEntryStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.deploy = load("deploy_model_test", "deploy-model.py")

    def test_missing_shards_rejected_complete_set_ready(self):
        with tempfile.TemporaryDirectory() as d:
            first = Path(d) / "demo-Q4_K_M-00001-of-00003.gguf"
            first.write_bytes(b"GGUF" + b"\x00" * 12)
            entry = {"id": "demo", "type": "text", "name": "demo",
                     "path": str(first)}
            self.assertEqual(self.deploy.entry_state(entry), "NOT INSTALLED")
            for i in (2, 3):
                (Path(d) / ("demo-Q4_K_M-%05d-of-00003.gguf" % i)).write_bytes(
                    b"GGUF" + b"\x00" * 12)
            self.assertEqual(self.deploy.entry_state(entry), "READY")

    def test_fake_gguf_header_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "demo.gguf"
            fake.write_bytes(b"x" * 16)
            self.assertEqual(self.deploy.entry_state(
                {"id": "demo", "type": "text", "name": "demo",
                 "path": str(fake)}), "NOT INSTALLED")

    def test_zero_byte_and_missing_component_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            empty = Path(d) / "empty.gguf"
            empty.write_bytes(b"")
            self.assertEqual(self.deploy.entry_state(
                {"id": "e", "type": "text", "name": "e", "path": str(empty)}),
                "NOT INSTALLED")
            main = Path(d) / "main.gguf"
            main.write_bytes(b"GGUF" + b"\x00" * 12)
            entry = {"id": "m", "type": "image", "name": "m", "path": str(main),
                     "files": [{"path": str(main), "size": 16},
                               {"path": str(Path(d) / "vae.safetensors"), "size": 8}]}
            self.assertEqual(self.deploy.entry_state(entry), "NOT INSTALLED")


if __name__ == "__main__":
    unittest.main()
