import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import compiler_ux
import ui_text


class WrapTests(unittest.TestCase):
    def test_cjk_and_english_wrap_within_width(self):
        text = ("正在使用重编模型 Huihui-Qwen3-4B-Instruct-2507-abliterated "
                "Q6_K 重编指令（skill：photo-portrait）… | /cancel 取消")
        for width in (40, 60, 78):
            lines = ui_text.wrap_text(text, width)
            self.assertTrue(all(ui_text.text_width(l) <= width for l in lines))
            self.assertIn("/cancel", " ".join(lines))
            self.assertNotIn("… |", lines[-1][:2])

    def test_english_words_not_split_mid_word(self):
        lines = ui_text.wrap_text("alpha beta gamma delta epsilon", 12)
        self.assertEqual(lines, ["alpha beta", "gamma delta", "epsilon"])

    def test_long_token_hard_split_only_when_needed(self):
        lines = ui_text.wrap_text("x" * 50, 20)
        self.assertEqual([len(l) for l in lines], [20, 20, 10])

    def test_box_lines_hanging_indent_and_padding(self):
        lines = ui_text.box_lines(
            "> D  Deploy a very long model name that keeps going and going",
            30)
        self.assertTrue(all(ui_text.text_width(l) == 30 for l in lines))
        self.assertTrue(lines[1].startswith("     "))

    def test_menu_width_adapts(self):
        self.assertEqual(ui_text.menu_inner_width(120), 72)
        self.assertEqual(ui_text.menu_inner_width(80), 72)
        self.assertEqual(ui_text.menu_inner_width(60), 56)
        self.assertGreaterEqual(ui_text.menu_inner_width(35), 24)

    def test_fit_segments_drops_optional_tail(self):
        line = ui_text.fit_segments(
            ["CyberRealistic Pony v18 CoreShift FP32", "READY",
             "1024x1024", "步数 30", "seed 随机", "放大 询问", "译英 开"],
            78, sep="  |  ")
        self.assertLessEqual(ui_text.text_width(line), 78)
        self.assertTrue(line.startswith("CyberRealistic Pony"))

    def test_compiler_notices_fit_message_area(self):
        for lang in ("zh", "en"):
            for notice in (compiler_ux.skill_selected_notice("anime", lang=lang),
                           compiler_ux.compiling_notice("anime", lang=lang)):
                lines = ui_text.message_lines(notice, 80)
                self.assertLessEqual(len(lines), 3)
                self.assertTrue(all(ui_text.text_width(l) <= 78 for l in lines))
                self.assertIn("Huihui-Qwen3-4B", " ".join(lines))


class PreviewTests(unittest.TestCase):
    def run_preview(self, argv, columns, extra_env=None):
        env = dict(os.environ, COLUMNS=str(columns),
                   HOME="/tmp/ui-audit-home", LOCALAI_HOME="/tmp/ui-audit-home/localai")
        env.update(extra_env or {})
        proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def assert_preview_clean(self, out, columns):
        for line in out.splitlines():
            self.assertLessEqual(ui_text.text_width(line), columns, line)
            self.assertNotIn("… |", line)
        self.assertIn("C", out)
        self.assertNotIn("G…", out)

    def test_windows_mac_menu_preview_widths(self):
        for columns in (60, 80, 120):
            out = self.run_preview(
                [sys.executable, "-B", "ai-win.py", "--preview"], columns)
            self.assert_preview_clean(out, columns)
            self.assertIn("编译器常驻", out)

    def test_linux_menu_preview_widths_zh_en(self):
        for columns in (60, 80, 120):
            out = self.run_preview(["./ai", "--preview"], columns)
            self.assert_preview_clean(out, columns)
            self.assertIn("编译器常驻", out)
            out = self.run_preview(["./ai", "--preview"], columns,
                                   {"NASAI_ENGLISH": "1"})
            self.assert_preview_clean(out, columns)
            self.assertIn("Compiler resident", out)


if __name__ == "__main__":
    unittest.main()
