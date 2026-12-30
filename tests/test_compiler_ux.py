import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import compiler_ux


class UxTextTests(unittest.TestCase):
    def test_notices_name_the_rewrite_model(self):
        for text in (compiler_ux.skill_selected_notice("anime"),
                     compiler_ux.compiling_notice("anime"),
                     compiler_ux.skill_selected_notice("anime", lang="en"),
                     compiler_ux.compiling_notice("anime", lang="en")):
            self.assertIn("Huihui-Qwen3-4B", text)
        preview = compiler_ux.preview_notice("compiled prompt")
        for key in ("y ", "n ", "c "):
            self.assertIn(key, preview)

    def test_preview_shows_english_and_chinese_translation(self):
        preview = compiler_ux.preview_notice(
            "english prompt", translation="中文翻译文本")
        self.assertIn("english prompt", preview)
        self.assertIn("中文翻译文本", preview)
        self.assertIn("仅预览，不发送", preview)
        en = compiler_ux.preview_notice(
            "english prompt", lang="en", translation="中文翻译文本")
        self.assertIn("中文翻译文本", en)
        self.assertIn("never sent", en)

    def test_preview_translation_unavailable_does_not_block(self):
        preview = compiler_ux.preview_notice("english prompt",
                                             translation=None)
        self.assertIn("翻译不可用", preview)
        for key in ("y ", "n ", "c "):
            self.assertIn(key, preview)

    def test_edited_preview_title_and_choices(self):
        preview = compiler_ux.preview_notice(
            "edited prompt", translation="修改后中文", edited=True)
        self.assertIn("修改后指令预览", preview)
        self.assertIn("edited prompt", preview)
        self.assertIn("修改后中文", preview)
        for key in ("y ", "n ", "c "):
            self.assertIn(key, preview)

    def test_resolve_y_n_c(self):
        self.assertEqual(
            compiler_ux.resolve("y", "orig", "comp", "neg", "oneg"),
            ("generate", "comp", "neg"))
        self.assertEqual(
            compiler_ux.resolve("n", "orig", "comp", "neg", "oneg"),
            ("generate", "orig", "oneg"))
        self.assertEqual(
            compiler_ux.resolve("c", "orig", "comp", "neg", "oneg"),
            ("edit", "comp", "neg"))
        self.assertEqual(compiler_ux.parse_choice("/go"), "y")
        self.assertIsNone(compiler_ux.parse_choice("hello"))


def fake_image_app():
    import image_chat
    app = image_chat.App.__new__(image_chat.App)
    app.transcript = []
    app.buf = ""
    app.cursor = 0
    app.scroll = 0
    app.message = ""
    app.steps, app.w, app.h = 99, 2048, 2048
    app.strength, app.negative = 0.5, "compiled-neg"
    app.pending_compiled = {
        "original": "orig", "prompt": "compiled prompt",
        "negative": "compiled-neg", "translation": "编译后中文翻译",
        "pre": (28, 1024, 1024, 0.75, "orig-neg")}
    import queue as _queue
    app.trans_queue = _queue.Queue()
    app.state = "READY"
    app.note = lambda text: app.transcript.append(("系统", text))
    app.editing_compiled = None
    app.generated = []
    app.start_generation = lambda o, p, n: app.generated.append((o, p, n))
    app.history_keypress = lambda k: False
    app.popup = None
    app.gen = None
    app.pending = None
    return app


class ImageFlowTests(unittest.TestCase):
    def test_y_generates_compiled_english_only(self):
        app = fake_image_app()
        app.keypress("y")
        self.assertEqual(app.generated,
                         [("orig", "compiled prompt", "compiled-neg")])
        # Chinese translation is preview-only, never sent.
        self.assertNotIn("编译后中文翻译", app.generated[0][1])

    def test_n_generates_original_and_restores_params(self):
        app = fake_image_app()
        app.keypress("n")
        self.assertEqual(app.generated, [("orig", "orig", "orig-neg")])
        self.assertEqual((app.steps, app.w, app.h), (28, 1024, 1024))

    def test_c_edit_enter_previews_again_then_y_sends_english(self):
        import time
        import image_chat
        app = fake_image_app()
        app.keypress("c")
        self.assertEqual(app.buf, "compiled prompt")
        self.assertEqual(app.generated, [])
        app.buf = "edited prompt"
        app.cursor = len(app.buf)
        real_compiler = image_chat.compiler
        class Stub:
            @staticmethod
            def translate_preview(text):
                return "修改后中文翻译"
            @staticmethod
            def load_settings():
                return {"preview": True}
        image_chat.compiler = Stub
        try:
            app.keypress("\n")
            # Enter after edit must NOT generate; it re-previews.
            self.assertEqual(app.generated, [])
            for _ in range(100):
                app.check_translate()
                if app.pending_compiled:
                    break
                time.sleep(0.01)
        finally:
            image_chat.compiler = real_compiler
        self.assertIsNotNone(app.pending_compiled)
        self.assertEqual(app.pending_compiled["prompt"], "edited prompt")
        notes = "\n".join(t for _who, t in app.transcript)
        self.assertIn("修改后指令预览", notes)
        self.assertIn("edited prompt", notes)
        self.assertIn("修改后中文翻译", notes)
        app.keypress("y")
        self.assertEqual(app.generated,
                         [("orig", "edited prompt", "compiled-neg")])
        self.assertNotIn("修改后中文翻译", app.generated[0][1])

    def test_c_edit_enter_preview_then_n_uses_original(self):
        import time
        import image_chat
        app = fake_image_app()
        app.keypress("c")
        app.buf = "edited prompt"
        app.cursor = len(app.buf)
        real_compiler = image_chat.compiler
        class Stub:
            @staticmethod
            def translate_preview(text):
                return None  # translation failure must not block
            @staticmethod
            def load_settings():
                return {"preview": True}
        image_chat.compiler = Stub
        try:
            app.keypress("\n")
            for _ in range(100):
                app.check_translate()
                if app.pending_compiled:
                    break
                time.sleep(0.01)
        finally:
            image_chat.compiler = real_compiler
        notes = "\n".join(t for _who, t in app.transcript)
        self.assertIn("翻译不可用", notes)
        app.keypress("n")
        self.assertEqual(app.generated, [("orig", "orig", "orig-neg")])


def fake_text_app():
    import chat
    app = chat.App.__new__(chat.App)
    app.transcript = []
    app.buf = ""
    app.cursor = 0
    app.scroll = 0
    app.message = ""
    app.cfg = {"ui": "zh"}
    app.pending_compiled = {"original": "orig", "prompt": "compiled",
                            "translation": "编译中文"}
    import queue as _queue
    app.compile_queue = _queue.Queue()
    app.note = lambda text: app.transcript.append(("系统", text))
    app.editing_compiled = None
    app.sent = []
    app._send = lambda p, already_shown=None: app.sent.append(p)
    app.history_keypress = lambda k: False
    app.popup = None
    return app


class TextFlowTests(unittest.TestCase):
    def test_y_n_c(self):
        app = fake_text_app(); app.keypress("y")
        self.assertEqual(app.sent, ["compiled"])
        app = fake_text_app(); app.keypress("n")
        self.assertEqual(app.sent, ["orig"])
        app = fake_text_app(); app.keypress("y")
        self.assertNotIn("编译中文", app.sent[0])
        # c + edit + Enter previews again (English + Chinese), then y.
        import time
        import chat as chatmod
        app = fake_text_app(); app.keypress("c")
        self.assertEqual(app.buf, "compiled")
        app.buf = "edited"; app.cursor = len(app.buf)
        real_compiler = chatmod.compiler
        class Stub:
            @staticmethod
            def translate_preview(text):
                return "修改后中文"
            @staticmethod
            def load_settings():
                return {"preview": True}
        chatmod.compiler = Stub
        try:
            app.keypress("\n")
            self.assertEqual(app.sent, [])
            for _ in range(100):
                app.check_compile()
                if app.pending_compiled:
                    break
                time.sleep(0.01)
        finally:
            chatmod.compiler = real_compiler
        notes = "\n".join(t for _who, t in app.transcript)
        self.assertIn("修改后指令预览", notes)
        self.assertIn("修改后中文", notes)
        app.keypress("y")
        self.assertEqual(app.sent, ["edited"])
        self.assertNotIn("修改后中文", app.sent[0])


if __name__ == "__main__":
    unittest.main()
