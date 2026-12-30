import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import instruction_compiler as compiler
import skills as skillmod


class CompilerTests(unittest.TestCase):
    def test_skill_types_and_params(self):
        skills = skillmod.load_skills()
        self.assertIn("image", skills["photo-portrait"]["types"])
        self.assertNotIn("steps", skills["photo-portrait"]["params"])  # skill never overrides profile
        self.assertIn("video", skills["camera-move"]["types"])
        self.assertEqual(skills["translate"]["types"], ["text"])

    def test_resolve_filters_by_target(self):
        hits = skillmod.resolve("写实人像一个女孩", target="image")
        self.assertEqual([h["name"] for h in hits], ["photo-portrait"])
        self.assertEqual(skillmod.resolve("写实人像", target="video"), [])

    def test_template_fallback_image(self):
        skill = skillmod.load_skills()["anime"]
        out = compiler.template_fallback("image", "a cat girl", skill)
        self.assertTrue(out["fallback"])
        self.assertIn("anime illustration", out["prompt"])
        self.assertEqual(out["steps"], 28)
        self.assertEqual(out["width"] % 64, 0)

    def test_normalize_clamps(self):
        out = compiler.normalize("image", {"prompt": "x", "steps": 999,
                                           "cfg": 99, "width": 10000,
                                           "height": 100})
        self.assertEqual(out["steps"], 50)
        self.assertEqual(out["cfg"], 12)
        self.assertEqual(out["width"], 2048)
        self.assertEqual(out["height"], 512)

    def test_video_and_text_targets(self):
        skill = skillmod.load_skills()["camera-move"]
        out = compiler.template_fallback("video", "a cat", skill)
        self.assertEqual(out["fps"], 24)
        self.assertTrue(out["camera"])
        out = compiler.normalize("text", {"instruction": "do it"})
        self.assertEqual(out["instruction"], "do it")

    def test_compile_without_model_falls_back(self):
        if compiler.model_available():
            self.skipTest("compiler model present")
        out = compiler.compile_instruction("image", "海边女孩",
                                           skillmod.load_skills()["cinematic"])
        self.assertTrue(out["fallback"])
        self.assertIn("Cinematic", out["prompt"])

    def test_settings_roundtrip(self):
        compiler.save_settings({"preview": False, "enabled": True})
        self.assertFalse(compiler.load_settings()["preview"])
        compiler.save_settings({"preview": True, "enabled": True})
        self.assertTrue(compiler.load_settings()["preview"])


if __name__ == "__main__":
    unittest.main()


class ImprovementTests(unittest.TestCase):
    def test_four_natural_frameworks_have_complete_distinct_sentences(self):
        source = "A green flower petal occupies 1/3 of the frame in a macro photo"
        drift = "green petal, macro close-up, shallow depth of field, soft light"
        prompts = [compiler.normalize("image", {"prompt": drift}, model=name,
                                      user_text=source)["prompt"]
                   for name in ("pixelwave", "chroma", "lustify", "bigasp")]
        self.assertEqual(len({p.split(".")[0] for p in prompts}), 4)
        for prompt in prompts:
            self.assertRegex(prompt, r"(?i)\b(?:shows|depicts|appears|centers)\b")
            self.assertIn("petal", prompt.lower())
            self.assertIn("occupies 1/3", prompt.lower())
            self.assertNotIn("The image shows green petal,", prompt)

    def test_binding_and_meta_cleanup_across_dialects(self):
        source = "A red flower petal is fully visible and occupies half the frame"
        drift = ("red tone throughout, leaf occupying 1/2 of the frame, fully visible, "
                 "adult-style rendering, no gaze required, flower petal")
        for name in ("chroma", "pony", "realvisxl"):
            prompt = compiler.normalize("image", {"prompt": drift}, model=name,
                                        user_text=source)["prompt"].lower()
            self.assertIn("petal", prompt)
            self.assertIn("the flower petal occupies", prompt)
            self.assertIn("the flower petal is fully visible", prompt)
            for bad in ("tone throughout", "leaf occupying", "adult-style", "no gaze"):
                self.assertNotIn(bad, prompt)

    def test_generalization_eye_full_body_outdoor_nonportrait_no_color(self):
        portrait = compiler.normalize("image", {"prompt": "woman portrait, detailed eyes"},
                                      model="pony", user_text="woman portrait with detailed eyes")
        self.assertIn("detailed eyes", portrait["prompt"])
        body = compiler.normalize("image", {"prompt": "full-body woman, 85mm lens"},
                                  model="lustify", user_text="full-body woman portrait")
        self.assertIn("full-body", body["prompt"])
        outside = compiler.normalize("image", {"prompt": "forest, soft window light"},
                                     model="pixelwave", user_text="forest outdoors")
        self.assertNotIn("window light", outside["prompt"].lower())
        cat = compiler.normalize("image", {"prompt": "pink cat, visible pores, natural skin texture"},
                                 model="chroma", user_text="a cat outside")
        self.assertNotIn("pores", cat["prompt"].lower())
        self.assertNotIn("skin texture", cat["prompt"].lower())
        self.assertNotIn("pink", cat["prompt"].lower())

    def test_preview_glossary_does_not_change_production_prompt(self):
        self.assertEqual(compiler._translation_terms("macro photo with pubic hair",
                         "宏观拍摄，私处头发"), "微距拍摄，阴毛")
        compiled = compiler.normalize("image", {"prompt": "macro leaf"},
                                      model="pixelwave", user_text="macro leaf")
        self.assertNotIn("微距", compiled["prompt"])

    def test_profile_params_win_over_skill(self):
        import model_profiles
        prof = model_profiles.resolve_profile("pixelwave", "image")
        out = compiler.normalize("image", {"prompt": "x", "steps": 30, "cfg": 4.5,
                                           "width": 1536, "height": 1024},
                                 profile=prof, user_text="写实")
        self.assertEqual((out["steps"], out["cfg"], out["width"]), (4, 1.0, 1024))
        self.assertEqual(out["negative"], "")

    def test_pony_affix_and_negative(self):
        import model_profiles
        prof = model_profiles.resolve_profile("pony", "image")
        out = compiler.normalize("image", {"prompt": "score_9, subject",
                                           "negative": "score_7_up, no secretions, blurry"},
                                 profile=prof, user_text="x")
        self.assertTrue(out["prompt"].startswith("score_9, score_8_up, score_7_up, source_photo"))
        self.assertNotIn("score_7_up", out["negative"])
        self.assertIn("score_6", out["negative"])

    def test_post_process_geometry_and_slots(self):
        out = compiler.normalize("image",
            {"prompt": "full body shot, detailed eyes, LoRA trigger: subject, subject"},
            user_text="粉嫩一点阴毛不要太多占画面1/3-1/2写实")
        low = out["prompt"].lower()
        self.assertNotIn("full body", low); self.assertNotIn("detailed eyes", low)
        self.assertNotIn("lora trigger", low); self.assertIn("pink", low)
        self.assertIn("close-up", low)

    def test_slot_coverage_generalizes_and_keeps_both_ratio_limits(self):
        out = compiler.normalize("image", {"prompt": "green leaf, full-body composition, detailed eyes"},
            user_text="蓝色花瓣局部特写占画面1/3到1/2，少量白浆流出，完整露出")
        low = out["prompt"].lower()
        for term in ("blue", "1/3", "1/2", "white fluid", "flowing", "fully visible", "close-up"):
            self.assertIn(term, low)
        for term in ("full-body", "detailed eyes"):
            self.assertNotIn(term, low)

    def test_textual_ratios_multiple_colors_and_other_fluid(self):
        out = compiler.normalize("image", {"prompt": "macro flower petal"},
            user_text="pink and blue petal fills one-third to half of the frame; a little clear fluid flowing")
        low = out["prompt"].lower()
        for term in ("pink", "blue", "1/3", "1/2", "clear fluid", "flowing"):
            self.assertIn(term, low)
        self.assertTrue("close-up" in low or "macro" in low)

    def test_whole_subject_ratio_does_not_force_closeup(self):
        out = compiler.normalize("image", {"prompt": "full-body portrait"},
            user_text="full-body portrait occupying one-third of the frame")
        self.assertIn("full-body", out["prompt"])
        self.assertNotIn("extreme close-up", out["prompt"])

    def test_lora_repetition_meta_and_parenthetical_cleaned(self):
        out = compiler.normalize("image", {"prompt":
            "macro detail, natural skin texture, LoRA trigger: made_up, "
            "natural skin texture, (white mucous), adult content described faithfully, "
            "natural skin texture"}, user_text="局部特写")
        low = out["prompt"].lower()
        self.assertNotIn("lora trigger", low)
        self.assertNotIn("made_up", low)
        self.assertNotIn("adult content", low)
        self.assertNotIn("mucous", low)
        self.assertNotIn("natural skin texture", low)  # no human skin in the request

    def test_explicit_lora_keeps_word_without_label(self):
        out = compiler.normalize("image", {"prompt": "LoRA trigger: blueglow, macro flower"},
                                 user_text="LoRA name: blueglow; macro flower")
        self.assertIn("blueglow", out["prompt"])
        self.assertNotIn("LoRA trigger:", out["prompt"])

    def test_dialect_instructions_and_natural_rendering(self):
        import model_profiles
        natural = model_profiles.resolve_profile("chroma", "image")
        tags = model_profiles.resolve_profile("pony", "image")
        out = compiler.normalize("image", {"prompt": "macro leaf, green texture, soft light, shallow depth"},
                                 profile=natural, user_text="macro leaf")
        self.assertIn("The image depicts", out["prompt"])
        short = compiler.normalize("image", {"prompt": "macro leaf, green texture."},
                                   profile=natural, user_text="macro leaf")
        self.assertIn("The image depicts", short["prompt"])
        with patch.object(compiler, "load_settings", return_value={"enabled": True, "resident": False}), \
             patch.object(compiler, "model_available", return_value=True), \
             patch.object(compiler, "_run_model", return_value='{"prompt":"macro leaf"}') as run:
            compiler.compile_instruction("image", "macro leaf", profile=natural)
            self.assertIn("complete English sentences", run.call_args.args[0])
            compiler.compile_instruction("image", "macro leaf", profile=tags)
            self.assertIn("comma-separated descriptive tags", run.call_args.args[0])

    def test_translation_retries_mixed_language_and_strips_label(self):
        with patch.object(compiler, "load_settings", return_value={"enabled": True, "resident": False}), \
             patch.object(compiler, "model_available", return_value=True), \
             patch.object(compiler, "_run_model", side_effect=["中文翻译：自然 daylight 照明", "译文：自然日光照明"]) as run:
            self.assertEqual(compiler.translate_preview("natural daylight"), "自然日光照明")
            self.assertEqual(run.call_count, 2)

    def test_procedural_skill_guide_does_not_leak_in_fallback(self):
        for name, model in (("photo-portrait", "chroma"), ("adult-style", "lustify")):
            skill = skillmod.load_skills()[name]
            out = compiler.template_fallback("image", "macro flower petal occupying 1/2 of frame",
                                             skill, model=model)
            self.assertIn("flower petal", out["prompt"])
            self.assertNotIn("Parameters come from", out["prompt"])
            self.assertNotIn("Prompt structure guide", out["prompt"])

    def test_one_shot_sampling_parameters(self):
        fake = MagicMock()
        fake.communicate.return_value = ('{"prompt":"flower"}', "")
        fake.returncode = 0
        with patch.object(compiler.port, "translate_binary", return_value=Path(__file__)), \
             patch.object(compiler, "effective_model_path", return_value=Path(__file__)), \
             patch("cpu_backend.recommended_threads", return_value=1), \
             patch.object(compiler.subprocess, "Popen", return_value=fake) as popen:
            compiler._run_model("system", "flower", {"resident": False}, 10)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--temp") + 1], "0.4")
        self.assertEqual(cmd[cmd.index("--repeat-penalty") + 1], "1.12")

    def test_resident_sampling_parameters(self):
        import compiler_resident
        comp = compiler_resident.ResidentCompiler(Path.cwd(), Path(__file__))
        comp.port_no = 12345
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
        with patch.object(comp, "ensure", return_value=True), \
             patch.object(comp, "_schedule_trim"), \
             patch.object(compiler_resident.urllib.request, "urlopen", return_value=response) as open_url:
            self.assertEqual(comp.complete("system", "flower"), "ok")
        import json
        payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(payload["temperature"], 0.4)
        self.assertEqual(payload["repeat_penalty"], 1.12)
