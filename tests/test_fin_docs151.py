"""The documented umik-audit options and statuses must exist in the scripts."""

from pathlib import Path
import re
import subprocess
import sys
import unittest

SKILL = Path(__file__).resolve().parents[1] / "helix-rew-tuner"


class DocumentedNamesTests(unittest.TestCase):
    def setUp(self):
        self.guide = (SKILL / "references" / "polarity_flip_audit.md").read_text(encoding="utf-8")

    def test_every_option_in_the_guide_is_accepted(self):
        helps = ""
        for command in ("umik-audit", "capture-plan", "test-signal"):
            run = subprocess.run(
                [sys.executable, "-B", str(SKILL / "scripts" / "pipeline.py"), command, "--help"],
                capture_output=True, text=True)
            self.assertEqual(0, run.returncode, run.stderr)
            helps += run.stdout
        known = set(re.findall(r"--[a-z][a-z-]*", helps))
        used = set(re.findall(r"--[a-z][a-z-]*", self.guide))
        self.assertIn("--retune-from", used)
        self.assertEqual(set(), used - known)

    def test_every_status_in_the_guide_is_in_the_code(self):
        code = "".join(p.read_text(encoding="utf-8") for p in (SKILL / "scripts").glob("*.py"))
        names = set(re.findall(r"`([A-Z]+(?:_[A-Z]+)+|LANDED)`", self.guide))
        self.assertIn("NOT_LOADED", names)
        self.assertEqual([], sorted(n for n in names if n not in code))


if __name__ == "__main__":
    unittest.main()
