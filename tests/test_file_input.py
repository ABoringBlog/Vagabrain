import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import file_input


class ExpandRefs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_single_and_quoted_and_multi(self):
        a = self.write("a.txt", "alpha")
        b = self.write("b c.txt", "beta")
        out, notes = file_input.expand_file_refs(
            'summarize @%s and @"%s" please' % (a, b))
        self.assertIn("alpha", out)
        self.assertIn("beta", out)
        self.assertEqual(len(notes), 2)

    def test_escaped_space_drag_paste(self):
        b = self.write("b c.txt", "beta")
        out, _ = file_input.expand_file_refs("read @%s" % str(b).replace(" ", "\\ "))
        self.assertIn("beta", out)

    def test_truncation_budget(self):
        big = self.write("big.txt", "字" * 50000)
        out, notes = file_input.expand_file_refs(
            "@%s" % big, context_tokens=16384)
        self.assertIn("已截断", out)
        self.assertLess(file_input.estimate_tokens(out), 16384)

    def test_missing_and_binary_left_as_is(self):
        out, notes = file_input.expand_file_refs("@/nope/x.txt @/nope/y.png")
        self.assertIn("@/nope/x.txt", out)
        self.assertEqual(len(notes), 2)

    def test_no_refs(self):
        out, notes = file_input.expand_file_refs("hello @ world")
        self.assertEqual(out, "hello @ world")
        self.assertEqual(notes, [])


class InitImage(unittest.TestCase):
    def test_parse_with_strength(self):
        with tempfile.TemporaryDirectory() as d:
            img = pathlib.Path(d) / "in put.png"
            img.write_bytes(b"\x89PNG")
            path, strength = file_input.parse_init_image('"%s" 0.6' % img)
            self.assertEqual(path, img)
            self.assertEqual(strength, 0.6)

    def test_clear_and_missing(self):
        self.assertEqual(file_input.parse_init_image("-"), (None, None))
        with self.assertRaises(ValueError):
            file_input.parse_init_image("/nope/x.png")


if __name__ == "__main__":
    unittest.main()
