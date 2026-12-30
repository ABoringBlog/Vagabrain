"""Zero-quality-loss guard: no runner may emit blend VAE tiling.

Overlap-blended --vae-tiling is not exact (smootherstep blend +
tile-local GroupNorm stats). Every image path must use the planner
(exact segmented VAE, lustify monolithic) or its segmented fallback.
Historical mentions in comments/docstrings of runner_integration and
portable_image_runner describe the old flags and are exempt.
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXEMPT = {"runner_integration.py", "portable_image_runner.py"}
SUFFIXES = {".py", ".sh", ".ps1", ".cmd"}


class NoBlendTiling(unittest.TestCase):
    def test_no_vae_tiling_flag_anywhere(self):
        offenders = []
        for path in ROOT.rglob("*"):
            if not path.is_file() or path.suffix not in SUFFIXES:
                continue
            if "__pycache__" in path.parts or "tests" in path.parts:
                continue
            if path.name in EXEMPT:
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8", errors="ignore")
                    .splitlines(), 1):
                if "--vae-tiling" in line and not line.strip().startswith("#"):
                    offenders.append("%s:%d" % (path.relative_to(ROOT), lineno))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
