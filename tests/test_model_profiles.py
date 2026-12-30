import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALAI_HOME", "/tmp/vagabrain-test-localai")

import instruction_compiler as compiler
import model_profiles
import skills as skillmod


class ProfileTests(unittest.TestCase):
    def test_all_tiers_resolve(self):
        for tier in ("pixelwave", "balanced", "fast", "pony", "chroma",
                     "lustify", "bigasp", "max"):
            prof = model_profiles.resolve_profile(tier, "image")
            self.assertIsNotNone(prof, tier)
        for tier in ("minimax-h3", "wan2.2-a14b", "wan2.2-ti2v-5b"):
            prof = model_profiles.resolve_profile(tier, "video")
            self.assertIsNotNone(prof, tier)
            self.assertEqual(prof["target"], "video")

    def test_pony_score_prefix_and_negative(self):
        out = compiler.template_fallback("image", "a woman in a cafe",
                                         model="pony")
        self.assertTrue(out["prompt"].startswith("score_9, score_8_up"))
        self.assertIn("score_6", out["negative"])
        self.assertEqual(out["profile"], "pony")

    def test_flux_negative_cleared_steps_clamped(self):
        skill = skillmod.load_skills()["photo-portrait"]
        out = compiler.template_fallback("image", "a portrait", skill,
                                         model="pixelwave")
        self.assertEqual(out["negative"], "")
        self.assertEqual((out["steps"], out["cfg"], out["width"], out["height"]),
                         (4, 1.0, 1024, 1024))

    def test_sdxl_suffix_and_strong_negative(self):
        out = compiler.template_fallback("image", "a man", model="balanced")
        self.assertIn("photorealistic", out["prompt"])
        self.assertIn("extra fingers", out["negative"])

    def test_skill_times_profile_compose(self):
        skill = skillmod.load_skills()["adult-style"]
        out = compiler.template_fallback("image", "studio scene", skill,
                                         model="lustify")
        self.assertEqual(out["profile"], "lustify")
        self.assertEqual((out["steps"], out["cfg"], out["width"], out["height"]),
                         (8, 1.0, 1024, 1536))

    def test_negative_baselines_and_deduplication(self):
        for name in ("chroma", "lustify"):
            prof = model_profiles.resolve_profile(name, "image")
            out = compiler.normalize("image", {"prompt": "macro leaf", "negative":
                "blurred, bad hands, score_7_up, score_8_up, score_9, no fluid, missing hair, "
                "without texture, watermark, extra noise"}, profile=prof)
            terms = out["negative"].split(", ")
            for base in prof["params"]["negative"].split(", "):
                self.assertIn(base, terms)
            self.assertLessEqual(len(terms), 8)
            for bad in ("score_7_up", "score_8_up", "score_9", "no fluid", "missing hair", "without texture"):
                self.assertNotIn(bad, terms)
            self.assertNotIn("blurred", terms)
            self.assertNotIn("bad hands", terms)

    def test_affixes_are_assembled_once(self):
        pony = compiler.normalize("image", {"prompt":
            "score_9, score_8_up, source_photo, score_7_up, flower, score_9"}, model="pony")
        for tag in ("score_9", "score_8_up", "score_7_up", "source_photo"):
            self.assertEqual(pony["prompt"].split(", ").count(tag), 1)
        realvis = compiler.normalize("image", {"prompt":
            "flower, photorealistic, sharp focus, ultra detailed, photorealistic"}, model="realvisxl")
        for tag in ("photorealistic", "sharp focus", "ultra detailed"):
            self.assertEqual(realvis["prompt"].split(", ").count(tag), 1)

    def test_strong_negative_preserves_baseline_and_dedupes_synonyms(self):
        prof = model_profiles.resolve_profile("realvisxl", "image")
        out = compiler.normalize("image", {"prompt": "flower", "negative":
            "bad hands, blurry, waxy skin, low resolution, extra fingers, score_9, "
            "without light, color banding"}, profile=prof)
        terms = out["negative"].split(", ")
        for base in prof["params"]["negative"].split(", "):
            self.assertIn(base, terms)
        self.assertIn("color banding", terms)
        for duplicate in ("bad hands", "waxy skin", "low resolution", "score_9", "without light"):
            self.assertNotIn(duplicate, terms)

    def test_negative_additions_are_limited_to_two_even_for_strong_policy(self):
        prof = model_profiles.resolve_profile("pony", "image")
        out = compiler.normalize("image", {"prompt": "a cat", "negative":
            "anatomy distortion, extra noise, color banding, face in frame, eyes in frame"},
            profile=prof, user_text="a cat")
        base = prof["params"]["negative"].split(", ")
        terms = out["negative"].split(", ")
        self.assertTrue(all(x in terms for x in base))
        self.assertLessEqual(len(terms), len(base) + 2)
        self.assertLessEqual(sum(x in terms for x in ("face in frame", "eyes in frame")), 1)

    def test_video_profiles(self):
        skill = skillmod.load_skills()["camera-move"]
        out = compiler.template_fallback("video", "a cat runs", skill,
                                         model="wan2.2-a14b")
        self.assertEqual(out["profile"], "wan-a14b")
        self.assertIn("morphing", out["negative"])
        out = compiler.template_fallback("video", "a cat", model="minimax-h3")
        self.assertEqual(out["fps"], 24)

    def test_unknown_model_no_profile(self):
        self.assertIsNone(model_profiles.resolve_profile("nope-xyz", "image"))
        out = compiler.template_fallback("image", "x", model="nope-xyz")
        self.assertNotIn("profile", out)


if __name__ == "__main__":
    unittest.main()
