import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import skills

class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["LOCALAI_HOME"] = self.tmp.name
    def tearDown(self):
        os.environ.pop("LOCALAI_HOME", None); self.tmp.cleanup()
    def test_defaults_load(self):
        names = skills.load_skills()
        for n in ("translate","summarize","code-explain","polish","analyze","plan"):
            self.assertIn(n, names)
    def test_photo_and_adult_guides_are_conditional(self):
        names = skills.load_skills()
        for name in ("photo-portrait", "adult-style"):
            skill = names[name]
            self.assertFalse({"steps", "cfg", "width", "height"} & skill["params"].keys())
        photo = names["photo-portrait"]["body"].lower()
        adult = names["adult-style"]["body"].lower()
        self.assertIn("eye detail requires visible eyes", photo)
        self.assertIn("outdoor scenes", photo)
        self.assertIn("full-body view remains full-body", adult)
        self.assertIn("only when the user explicitly supplies", adult)
    def test_parse_and_reject(self):
        ok = skills.parse_skill("---\nname: x\ndescription: d\nkeywords: a, b\n---\nbody", "user")
        self.assertEqual(ok["keywords"], ["a","b"])
        self.assertIsNone(skills.parse_skill("no frontmatter", "user"))
        self.assertIsNone(skills.parse_skill("---\nname: bad name!\n---\nbody", "user"))
    def test_user_overrides_default(self):
        d = Path(self.tmp.name)/"skills"; d.mkdir(parents=True)
        (d/"translate.md").write_text("---\nname: translate\ndescription: mine\nkeywords: 翻译\n---\nMY BODY", encoding="utf-8")
        s = skills.load_skills()["translate"]
        self.assertEqual((s["source"], s["body"]), ("user", "MY BODY"))
    def test_keyword_match_and_disable(self):
        hits = [s["name"] for s in skills.match_skills("帮我翻译这段话")]
        self.assertIn("translate", hits)
        skills.save_disabled({"translate"})
        self.assertNotIn("translate", [s["name"] for s in skills.match_skills("帮我翻译")])
        self.assertEqual(skills.resolve("x", explicit="translate"), [])
    def test_explicit_and_compose(self):
        got = skills.resolve("hello", explicit="summarize")
        self.assertEqual([s["name"] for s in got], ["summarize"])
        self.assertIn("## Skill: summarize", skills.compose_system(got))
        self.assertEqual(skills.compose_system([]), "")
    def test_custom_skill_models_persist_and_filter(self):
        path = skills.create_skill("my-lustify", "mine", ["圆"], ["image"], ["lustify"], "BODY")
        self.assertTrue(path.exists())
        loaded = skills.load_skills()["my-lustify"]
        self.assertEqual(loaded["models"], ["lustify"])
        self.assertIn("my-lustify", skills.for_model(skills.enabled_skills(), "lustify"))
        self.assertNotIn("my-lustify", skills.for_model(skills.enabled_skills(), "pony"))
        self.assertEqual([x["name"] for x in skills.resolve("画个圆", target="image", model="lustify")], ["my-lustify"])
        self.assertEqual(skills.resolve("画个圆", explicit="my-lustify", target="image", model="pony"), [])
    def test_cli(self):
        self.assertEqual(skills.main(["--list"]), 0)
        self.assertEqual(skills.main(["--toggle","plan"]), 0)
        self.assertIn("plan", skills.load_disabled())
        self.assertEqual(skills.main(["--show","nope"]), 1)

if __name__ == "__main__":
    unittest.main()
