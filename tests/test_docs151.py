"""Tests for the v1.51.0 documentation: the rules an agent must see come first, the
documents agree with each other, and the capture names they give are ones the tool reads."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "helix-rew-tuner"
if str(SKILL / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL / "scripts"))

import zero_loopback as zl

spec = importlib.util.spec_from_file_location("build_skill_docs151", ROOT / "tools" / "build_skill.py")
build_skill = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = build_skill
spec.loader.exec_module(build_skill)


def _raw(path):
    return Path(path).read_text(encoding="utf-8")


def _flat(path):
    return " ".join(_raw(path).split())


CORE = SKILL / "references" / "core_workflow.md"
FLIP = SKILL / "references" / "polarity_flip_audit.md"
BY_EAR = SKILL / "references" / "by_ear_voicing.md"


class CodexWindowTests(unittest.TestCase):
    def test_the_rules_are_inside_the_part_codex_loads(self):
        head = " ".join(build_skill._agents_bytes(ROOT)[:32768].decode("utf-8", "ignore").split())
        for phrase in ("Codex loads only the first 32 KiB", "Never boost a null or a reflection",
                       "Never disable a crossover", "Never combine a phase-domain write",
                       "Never assume the DSP's internal sample rate", "Missing evidence stays unknown",
                       "Re-decode the current `.afpx`", "Respect hardware limits"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, head)

    def test_the_build_refuses_rules_past_the_limit(self):
        with mock.patch.object(build_skill, "AGENTS_RULES_LIMIT", 1000):
            with self.assertRaises(build_skill.BuildError):
                build_skill._agents_bytes(ROOT)


class RestructureTests(unittest.TestCase):
    def test_every_audit_tool_has_a_table_row(self):
        text = _raw(CORE)
        for name in ("umik-audit", "diagnose-heard", "hardware-inspect", "rear-fill", "binaural",
                     "lr-phase", "driver-stress", "audition", "common-eq", "test-signal"):
            with self.subTest(command=name):
                self.assertRegex(text, r"(?m)^\| `%s`" % name)

    def test_no_heading_carries_a_version_stamp(self):
        for path in (SKILL / "references").glob("*.md"):
            for line in _raw(path).splitlines():
                if line.startswith("#"):
                    with self.subTest(doc=path.name, line=line[:60]):
                        self.assertNotRegex(line, r"\bv?1\.[2-5]\d(\.\d+)?\b(?! ?(dB|ms|kHz|Hz))")

    def test_every_step_verdict_is_explained(self):
        text = _raw(FLIP)
        for status in ("PASS_SIGN_CONFIRMED", "RIGHT_DIRECTION_NOT_ENOUGH", "FAIL_WRONG_DIRECTION",
                       "INCONCLUSIVE", "--phase-before-afpx"):
            with self.subTest(status=status):
                self.assertIn(status, text)


class AgreementTests(unittest.TestCase):
    def test_one_order_for_eq_and_phase(self):
        skill, core = _flat(SKILL / "SKILL.md"), _flat(CORE)
        self.assertIn("driver-local EQ, re-measure, phase, re-measure, then system tone", skill)
        self.assertIn("driver-local EQ the solos justify first, re-measure, then polarity/delay/all-pass", core)
        for text in (skill, core):
            self.assertNotIn("Do phase first", text)
            self.assertIn("put it in its own file", text)

    def test_no_document_says_crossovers_are_never_written(self):
        for path in (SKILL / "references").glob("*.md"):
            with self.subTest(doc=path.name):
                self.assertNotRegex(_flat(path).lower(), r"never writes? crossovers|skill never writes a crossover")

    def test_the_corner_move_rule_is_given_once(self):
        text = _flat(SKILL / "references" / "tune_plan_schema.md")
        self.assertEqual(1, text.count("A corner move also turns the phase at that junction"))

    def test_a_one_sided_cut_has_one_rule(self):
        self.assertIn("A left/right-only cut from one date is a trial, not a correction", _flat(CORE))
        self.assertIn("A left/right-only cut from one date is a trial",
                      _flat(SKILL / "references" / "audible_tuning.md"))

    def test_the_two_noises_are_told_apart(self):
        self.assertIn("Know which noise each capture used", _flat(CORE))
        self.assertIn("Save a mono one as `System Sum Mono`", _flat(FLIP))

    def test_no_car_specific_defaults(self):
        self.assertNotIn("--fc-hz 2000", _raw(CORE) + _raw(FLIP))
        self.assertNotRegex(_raw(BY_EAR), r"ch0/1|2\.6 kHz")


class CaptureNameTests(unittest.TestCase):
    def test_the_tool_reads_every_name_in_the_capture_table(self):
        table = _raw(FLIP).split("| File name |")[1].split("\n\n")[0]
        names = [n for row in table.splitlines()[2:] for n in re.findall(r"`([^`]+)`", row.split("|")[1])]
        for n in list(names):
            if n.startswith("Front L "):
                names.append(n.replace("Front L ", "Front R "))
        names = sorted(set(names) - {"R"})
        self.assertGreater(len(names), 12)
        f = zl.f_grid()
        with tempfile.TemporaryDirectory() as tmp:
            for i, name in enumerate(names):
                level = 30.0 if name == "Ambient" else 80.0 + 0.1 * i
                (Path(tmp) / (name + ".txt")).write_text(
                    "* Measurement data\n" + "".join("%.3f %.3f\n" % (a, level) for a in np.asarray(f)),
                    encoding="utf-8")
            rep = zl.command(SimpleNamespace(dir=tmp))
        self.assertEqual([], rep["captures"]["not_used"])
        self.assertIn("sub_phase_check", rep["sections"])


if __name__ == "__main__":
    unittest.main()
