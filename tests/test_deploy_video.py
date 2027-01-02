#!/usr/bin/env python3
"""Unit tests for the video model type + multi-file deploy support.

Run: python3 -m unittest discover -s tests -v   (from the repo root)
No network beyond a loopback HTTP server; no model downloads.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dm = load("deploy_model", ROOT / "deploy-model.py")


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DeployCase(unittest.TestCase):
    """deploy-model.py pointed at a throwaway ROOT/registry."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "usb"
        (self.root / "config").mkdir(parents=True)
        self.src = Path(self.tmp.name) / "src"
        self.src.mkdir()
        self._saved = (dm.ROOT, dm.REGISTRY, dm.LANG, dm.setting,
                       dm.admin.restore, dm.admin.visible, dm.storage)
        dm.ROOT = self.root
        dm.REGISTRY = self.root / "config/custom-models.json"
        dm.LANG = "en"
        dm.setting = lambda name, default=True: default
        dm.admin.restore = lambda key: None
        dm.admin.visible = lambda key: True

        class Storage:
            def path(self, *parts):
                return Path(self_tmp.name).joinpath("localai", *parts)
        self_tmp = self.tmp
        dm.storage = Storage()
        self.addCleanup(self._restore)

    def _restore(self):
        (dm.ROOT, dm.REGISTRY, dm.LANG, dm.setting,
         dm.admin.restore, dm.admin.visible, dm.storage) = self._saved

    def write_src(self, rel, data):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def deploy(self, options, dry_run=False):
        options.setdefault("now", True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = dm.deploy(options, dry_run=dry_run)
        return rc, out.getvalue()

    def registry(self):
        return json.loads(dm.REGISTRY.read_text(encoding="utf-8"))


class DetectTest(unittest.TestCase):
    def test_video_keywords(self):
        for name in ("Wan2.2-TI2V-5B", "wan2.1_vae.safetensors",
                     "MiniMax-H3", "minimax_h3.gguf", "LTX-Video-2B",
                     "ltxv-13b.safetensors", "HunyuanVideo-720p",
                     "hunyuan-video", "some-video-model.safetensors",
                     "h3-turbo.gguf"):
            self.assertEqual(dm.detect(name), "video", name)

    def test_non_video_regressions(self):
        cases = {
            "flux1-dev-Q5.gguf": "image",
            "RealVisXL_V5.safetensors": "image",
            "model.safetensors": "image",
            "4x-UltraSharp.pth": "upscale",
            "realesrgan-x4.onnx": "upscale",
            "video-upscaler.pth": "upscale",  # upscale wins over video
            "qwen3-32b.gguf": "text",
            "wanda-7b.gguf": "text",          # wan must be a token
            "flash3-8b.gguf": "text",         # h3 must be a token
            "notes.txt": "other",
        }
        for name, kind in cases.items():
            self.assertEqual(dm.detect(name), kind, name)

    def test_source_relpath(self):
        self.assertEqual(
            dm.source_relpath("hf://Wan-AI/Wan2.2/transformer/model.safetensors"),
            "transformer/model.safetensors")
        self.assertEqual(dm.source_relpath("https://x.test/a/b.safetensors"),
                         "b.safetensors")
        with self.assertRaises(ValueError):
            dm.source_relpath("hf://o/r/../escape.safetensors")


class DeployVideoTest(DeployCase):
    def make_folder(self):
        folder = self.src / "Wan2.2-TI2V"
        (folder / "transformer").mkdir(parents=True)
        (folder / "vae").mkdir()
        (folder / "transformer/model.safetensors").write_bytes(b"T" * 100)
        (folder / "vae/model.safetensors").write_bytes(b"V" * 10)
        (folder / "config.json").write_bytes(b"{}")
        return folder

    def test_folder_dry_run_registers_nothing(self):
        folder = self.make_folder()
        rc, out = self.deploy({"source": str(folder)}, dry_run=True)
        self.assertEqual(rc, 0)
        entry = json.loads(out.split("DRY-RUN")[0])
        self.assertEqual(entry["type"], "video")  # detected from folder name
        self.assertEqual(entry["model_dir"], "models/custom/wan2-2-ti2v")
        self.assertEqual(entry["path"],
                         "models/custom/wan2-2-ti2v/transformer/model.safetensors")
        paths = [f["path"] for f in entry["files"]]
        self.assertEqual(paths[0], entry["path"])  # primary first
        self.assertEqual(len(paths), 3)
        for f in entry["files"]:
            self.assertIn("size", f)
            self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
        self.assertFalse(dm.REGISTRY.exists())
        self.assertFalse((self.root / "models").exists())

    def test_folder_deploy_and_state(self):
        folder = self.make_folder()
        rc, _ = self.deploy({"source": str(folder)})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(dm.entry_state(entry), "READY")
        copied = self.root / "models/custom/wan2-2-ti2v/vae/model.safetensors"
        self.assertEqual(copied.read_bytes(), b"V" * 10)
        # Missing component -> not installed; wrong size -> not installed.
        copied.unlink()
        self.assertEqual(dm.entry_state(entry), "NOT INSTALLED")
        copied.write_bytes(b"V" * 9)
        self.assertEqual(dm.entry_state(entry), "NOT INSTALLED")

    def test_extra_files_local_copy(self):
        primary = self.write_src("ltx-transformer.safetensors", b"P" * 50)
        vae = self.write_src("vae.safetensors", b"V" * 5)
        enc = self.write_src("text_encoder.safetensors", b"E" * 20)
        rc, _ = self.deploy({"source": str(primary), "type": "video",
                             "name": "LTX Test",
                             "extra_files": [str(vae), str(enc)]})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(entry["model_dir"], "models/custom/ltx-test")
        self.assertEqual([f["size"] for f in entry["files"]], [50, 5, 20])
        self.assertEqual(entry["files"][1]["sha256"], sha(b"V" * 5))
        self.assertEqual(dm.entry_state(entry), "READY")

    def test_register_only_local_files(self):
        primary = self.write_src("wan-main.safetensors", b"P" * 8)
        vae = self.write_src("wan-vae.safetensors", b"V" * 4)
        rc, _ = self.deploy({"source": str(primary), "type": "video",
                             "extra_files": [str(vae)], "now": False})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertTrue(Path(entry["files"][0]["path"]).is_absolute())
        self.assertEqual(entry["model_dir"], str(self.src))
        self.assertEqual(dm.entry_state(entry), "READY")
        self.assertFalse((self.root / "models").exists())

    def test_register_only_folder_on_volume_records_relative_paths(self):
        # Models already on the AI volume (e.g. streamed there in batches)
        # register in place: paths must be ROOT-relative so the registry
        # survives moving the SSD between WSL/Pengwin/Linux/macOS mounts.
        folder = self.root / "models/minimax-h3"
        (folder / "vae").mkdir(parents=True)
        (folder / "diffusion.safetensors").write_bytes(b"D" * 9)
        (folder / "vae/v.safetensors").write_bytes(b"V" * 3)
        rc, _ = self.deploy({"source": str(folder), "type": "video",
                             "name": "MiniMax-H3", "now": False})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(entry["model_dir"], "models/minimax-h3")
        self.assertEqual(entry["path"],
                         "models/minimax-h3/diffusion.safetensors")
        self.assertEqual([f["path"] for f in entry["files"]],
                         ["models/minimax-h3/diffusion.safetensors",
                          "models/minimax-h3/vae/v.safetensors"])
        self.assertEqual(dm.entry_state(entry), "READY")

    def test_handwritten_model_dir_relative_files(self):
        folder = self.root / "models/custom/hand"
        (folder / "vae").mkdir(parents=True)
        (folder / "main.safetensors").write_bytes(b"M" * 7)
        (folder / "vae/v.safetensors").write_bytes(b"V" * 3)
        entry = {"id": "hand", "type": "video", "name": "Hand",
                 "path": "models/custom/hand/main.safetensors",
                 "model_dir": "models/custom/hand",
                 "files": [{"path": "main.safetensors", "size": 7},
                           {"path": "vae/v.safetensors", "size": 3}]}
        self.assertEqual(dm.entry_state(entry), "READY")
        entry["files"][1]["size"] = 99
        self.assertEqual(dm.entry_state(entry), "NOT INSTALLED")

    def test_malformed_entries_do_not_crash_state(self):
        for entry in ({}, {"type": "video"}, {"type": "video", "files": []},
                      {"type": "video", "files": [{"size": 1}]},
                      {"type": "other", "path": "x"}, "junk", None):
            self.assertIn(dm.entry_state(entry),
                          ("NOT INSTALLED", "NO ENGINE"), entry)

    def test_duplicate_destination_rejected(self):
        a = self.write_src("a/model.safetensors", b"A")
        b = self.write_src("b/model.safetensors", b"B")
        with self.assertRaises(ValueError):
            self.deploy({"source": str(a), "type": "video",
                         "extra_files": [str(b)]})

    def test_extra_folder_rejected(self):
        primary = self.write_src("wan-main.safetensors", b"P")
        with self.assertRaises(ValueError):
            self.deploy({"source": str(primary), "type": "video",
                         "extra_files": [str(self.src)]})

    def test_single_file_non_video_unchanged(self):
        src = self.write_src("qwen-test.gguf", b"GGUF" + b"\0" * 32)
        rc, _ = self.deploy({"source": str(src)})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(entry["type"], "text")
        self.assertNotIn("files", entry)
        self.assertNotIn("model_dir", entry)
        self.assertEqual(dm.entry_state(entry), "READY")


class DownloadTest(DeployCase):
    def setUp(self):
        super().setUp()
        self.payloads = {"/transformer.safetensors": b"T" * 1000,
                         "/vae.safetensors": b"V" * 100}
        self.ranges = []
        payloads, ranges = self.payloads, self.ranges

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = payloads.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                start = 0
                rng = self.headers.get("Range")
                if rng:
                    ranges.append(rng)
                    start = int(rng.removeprefix("bytes=").rstrip("-"))
                    self.send_response(206)
                    self.send_header("Content-Range",
                                     "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def test_multi_file_download_records_size_and_sha(self):
        rc, _ = self.deploy({
            "source": self.base + "/transformer.safetensors",
            "type": "video", "name": "DL Video",
            "extra_files": [self.base + "/vae.safetensors"]})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(dm.entry_state(entry), "READY")
        self.assertEqual(entry["files"][0]["size"], 1000)
        self.assertEqual(entry["files"][0]["sha256"], sha(b"T" * 1000))
        self.assertEqual(entry["files"][1]["sha256"], sha(b"V" * 100))

    def test_download_resumes_from_part(self):
        dest = self.root / "models/custom/resume-video/transformer.safetensors"
        dest.parent.mkdir(parents=True)
        Path(str(dest) + ".part").write_bytes(b"T" * 400)
        rc, _ = self.deploy({
            "source": self.base + "/transformer.safetensors",
            "type": "video", "name": "Resume Video",
            "extra_files": [self.base + "/vae.safetensors"]})
        self.assertEqual(rc, 0)
        self.assertEqual(dest.read_bytes(), b"T" * 1000)
        self.assertIn("bytes=400-", self.ranges)


class LaunchTest(DeployCase):
    def entry(self):
        folder = self.root / "models/custom/wan-test"
        folder.mkdir(parents=True)
        (folder / "main.safetensors").write_bytes(b"M" * 6)
        (folder / "vae.safetensors").write_bytes(b"V" * 2)
        return {"id": "wan-test", "type": "video", "name": "Wan Test",
                "path": "models/custom/wan-test/main.safetensors",
                "model_dir": "models/custom/wan-test",
                "files": [{"path": "models/custom/wan-test/main.safetensors",
                           "size": 6, "sha256": sha(b"M" * 6)},
                          {"path": "models/custom/wan-test/vae.safetensors",
                           "size": 2, "sha256": sha(b"V" * 2)}]}

    def test_cli_args_template(self):
        args = dm.cli_args(self.entry(), prompt="a cat surfing")
        self.assertTrue(args[0].endswith("video_runner.py"))
        self.assertEqual(args[1], "--model-dir")
        self.assertTrue(args[2].endswith("models/custom/wan-test"))
        self.assertEqual(args[3:5], ["--prompt", "a cat surfing"])
        self.assertTrue(args[6].endswith(".mp4"))

    def test_launch_dry_run_prints_template(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = dm.launch(self.entry(), prompt="hello", dry_run=True)
        self.assertEqual(rc, 0)
        self.assertIn("video_runner.py", out.getvalue())
        self.assertIn("--model-dir", out.getvalue())
        self.assertIn("--prompt hello", out.getvalue())

    def test_launch_without_runner_refuses_honestly(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(FileNotFoundError) as ctx:
                dm.launch(self.entry(), prompt="hello")
        self.assertIn("Video engine not installed yet", str(ctx.exception))
        self.assertIn("CMD:", out.getvalue())  # template still shown

    def test_launch_verifies_all_files_first(self):
        entry = self.entry()
        (self.root / "models/custom/wan-test/vae.safetensors").write_bytes(b"XX")
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):  # SHA256 mismatch, not runner
                dm.launch(entry, prompt="hello")


class WizardTest(DeployCase):
    def test_wizard_video_collects_extra_files(self):
        answers = iter(["hf://o/r/transformer/model.safetensors", "video",
                        "hf://o/r/vae/model.safetensors", "",
                        "My Video", "", ""])
        saved = (dm.ask, dm.choose_flags, dm.deploy)
        captured = {}
        dm.ask = lambda label, default="": next(answers)
        dm.choose_flags = lambda: [True, True, True, False, True]
        dm.deploy = lambda options, dry_run=False: captured.update(options) or 0
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dm.wizard(), 0)
        finally:
            dm.ask, dm.choose_flags, dm.deploy = saved
        self.assertEqual(captured["type"], "video")
        self.assertEqual(captured["extra_files"],
                         ["hf://o/r/vae/model.safetensors"])

    def test_bilingual_labels(self):
        dm.LANG = "zh"
        self.assertIn("video", dm.tr("Type (text/image/upscale/video/other)"))
        self.assertIn("附加模型文件", dm.tr(
            "Additional model file (local path, URL, or "
            "hf://owner/repo/path; empty to finish)"))


class MenuParityTest(unittest.TestCase):
    ROW = ["wan-test", "video", "Wan Test", "READY"]

    def test_win_menu_shows_and_launches_video(self):
        menu = load("ai_win_menu", ROOT / "ai-win.py")
        menu.custom_rows = lambda: [list(self.ROW)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            menu.render(27)
        self.assertIn("Wan Test", out.getvalue())
        self.assertIn("video", out.getvalue())
        calls = []
        menu.run = lambda args, env=None: calls.append(args) or 0
        self.assertEqual(menu.custom_action(27), 0)
        self.assertTrue(calls[0][0].endswith("deploy-model.py"))
        self.assertEqual(calls[0][1:], ["--launch", "wan-test"])
        # zh mmap row mentions video models
        menu.lang = lambda: "zh"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            menu.render(27)
        self.assertIn("视频模型", out.getvalue())

    def test_win_custom_rows_rank_video_before_other(self):
        menu = load("ai_win_menu_rank", ROOT / "ai-win.py")
        menu.PORTABLE = True
        # custom_rows shells out to deploy-model --list; stub the subprocess
        # result instead of touching the real registry.
        real_run = menu.subprocess.run

        class Result:
            returncode = 0
            stdout = ("a\tother\tA\tNO ENGINE\n"
                      "b\tvideo\tB\tREADY\n"
                      "c\ttext\tC\tREADY\n")
        menu.subprocess.run = lambda *a, **k: Result()
        try:
            rows = menu.custom_rows()
        finally:
            menu.subprocess.run = real_run
        self.assertEqual([r[1] for r in rows], ["text", "video", "other"])

    def test_mac_menu_launches_video(self):
        os.environ["AI_ROOT"] = str(ROOT)
        mac = load("ai_mac_menu", ROOT / "mac/ai-mac.py")
        mac.menu.custom_rows = lambda: [list(self.ROW)]
        calls = []
        mac.run = lambda *args, env=None: calls.append(args) or 0
        self.assertEqual(mac.act(27), 0)
        self.assertTrue(str(calls[0][0]).endswith("deploy-model.py"))
        self.assertEqual(calls[0][1:], ("--launch", "wan-test"))

    def test_linux_menu_has_video_branch(self):
        text = (ROOT / "ai").read_text(encoding="utf-8")
        self.assertIn('"$custom_type" == video', text)
        self.assertIn("text/image/upscale/video", text)
        subprocess.run(["bash", "-n", str(ROOT / "ai")], check=True)


class ModelAdminTest(unittest.TestCase):
    def test_custom_files_and_remove(self):
        admin = load("model_admin_test", ROOT / "model_admin.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "models/custom/wan-test/vae"
            folder.mkdir(parents=True)
            (root / "models/custom/wan-test/main.safetensors").write_bytes(b"M")
            (folder / "v.safetensors").write_bytes(b"V")
            entry = {"id": "wan-test", "type": "video", "name": "Wan",
                     "path": "models/custom/wan-test/main.safetensors",
                     "model_dir": "models/custom/wan-test",
                     "files": [{"path": "models/custom/wan-test/main.safetensors"},
                               {"path": "vae/v.safetensors"}]}
            admin.ROOT = root
            admin.REGISTRY = root / "config/custom-models.json"
            admin.STATE = root / "config/model-admin.json"
            admin.REGISTRY.parent.mkdir(parents=True)
            admin.REGISTRY.write_text(json.dumps([entry]), encoding="utf-8")
            files = admin.custom_files(entry)
            self.assertEqual(files, ["models/custom/wan-test/main.safetensors",
                                     "models/custom/wan-test/vae/v.safetensors"])
            result = admin.remove("custom:wan-test", delete_files=True)
            self.assertEqual(len(result["removed"]), 2)
            self.assertFalse((root / "models/custom/wan-test").exists())
            self.assertEqual(json.loads(admin.REGISTRY.read_text()), [])


class RegressionTest(DeployCase):
    def test_image_companion_still_copied_beside_model(self):
        src = self.write_src("flux-test.gguf", b"GGUF" + b"F" * 36)
        vae = self.write_src("ae.safetensors", b"A" * 9)
        rc, _ = self.deploy({"source": str(src), "vae": str(vae)})
        self.assertEqual(rc, 0)
        (entry,) = self.registry()
        self.assertEqual(entry["type"], "image")
        self.assertEqual(entry["vae"], "models/custom/flux-test/ae.safetensors")
        self.assertTrue((self.root / entry["vae"]).is_file())
        self.assertEqual(dm.entry_state(entry), "READY")

    def test_firstrun_model_entries_expand_files(self):
        fr = load("firstrun_test", ROOT / "firstrun.py")
        reg = [{"id": "wan", "type": "video", "name": "Wan",
                "path": "models/custom/wan/main.safetensors", "size": 6,
                "model_dir": "models/custom/wan",
                "files": [{"path": "models/custom/wan/main.safetensors",
                           "size": 6},
                          {"path": "vae/v.safetensors", "size": 2}]},
               {"id": "txt", "type": "text", "path": "models/custom/t.gguf",
                "size": 123}]
        (self.root / "config/custom-models.json").write_text(
            json.dumps(reg), encoding="utf-8")
        saved = (fr.ROOT, fr.PORTABLE)
        fr.ROOT, fr.PORTABLE = self.root, True
        try:
            entries = fr.model_entries()
        finally:
            fr.ROOT, fr.PORTABLE = saved
        self.assertEqual([(e["path"], e["bytes"]) for e in entries],
                         [("models/custom/wan/main.safetensors", 6),
                          ("models/custom/wan/vae/v.safetensors", 2),
                          ("models/custom/t.gguf", 123)])


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "deploy-model.py"),
                               *args], capture_output=True, text=True, cwd=ROOT)

    def test_type_video_accepted_and_list_ok(self):
        # dry-run against an hf source: no network, no registration
        proc = self.run_cli("hf://o/r/transformer/model.safetensors",
                            "--type", "video", "--name", "CLI Video",
                            "--file", "hf://o/r/vae/model.safetensors",
                            "--dry-run", "--lang", "en")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        entry = json.loads(proc.stdout.split("DRY-RUN")[0])
        self.assertEqual(entry["type"], "video")
        self.assertEqual([f["path"] for f in entry["files"]],
                         ["models/custom/cli-video/transformer/model.safetensors",
                          "models/custom/cli-video/vae/model.safetensors"])
        proc = self.run_cli("--list")
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
