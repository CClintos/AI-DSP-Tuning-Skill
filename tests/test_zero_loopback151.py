"""Tests for v1.51.0: a helpful sub phase step is never called wrong, signed phase from
one known step, mono and stereo captures are never paired, level is told apart from tone,
and `next` lists umik-audit for the captures only it can read."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pct6
import planner
import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def _sub_mid(fc):
    return (np.abs(tunelib.crossover_H(F, "lp", "LR", 24, fc)) ** 2 * 1e8,
            np.abs(tunelib.crossover_H(F, "hp", "LR", 24, fc)) ** 2 * 1e8)


def _pair(phase_rad, fc=72.0, coherence=1.0, level_db=0.0):
    s, m = _sub_mid(fc)
    x = 2.0 * np.sqrt(s * m) * coherence * np.cos(phase_rad)
    return _db(s + m + x) + level_db, _db(s + m - x) + level_db


def _late(ms):
    """Phase of a sub that arrives `ms` after the midbass."""
    return -2.0 * np.pi * F * ms / 1000.0


def _write(path, vals):
    head = "* Measurement data\n* Dated: Dec 22, 2026, 10:15:00 PM\n"
    Path(path).write_text(head + "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, vals)), encoding="utf-8")


class StepVerdictTests(unittest.TestCase):
    def verdict(self, before_deg, after_deg, **kw):
        return zl.sub_phase_step_verify(
            F, *_pair(np.deg2rad(before_deg)), *_pair(np.deg2rad(after_deg), **kw), fc_hz=72.0)

    def test_a_step_that_helps_is_never_called_wrong(self):
        for before, after in ((170, 140), (150, 120), (140, 110), (125, 102)):
            with self.subTest(before=before, after=after):
                r = self.verdict(before, after)
                self.assertEqual(r["status"], "RIGHT_DIRECTION_NOT_ENOUGH")
                self.assertIn("same direction", r["advice"])
                self.assertGreater(r["sum_change_at_fc_db"], 0.6)

    def test_a_step_that_hurts_is_called_wrong(self):
        for before, after in ((95, 118), (60, 100), (110, 140)):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.verdict(before, after)["status"], "FAIL_WRONG_DIRECTION")

    def test_a_deep_null_moving_does_not_condemn_an_inaudible_change(self):
        # 10 to 25 degrees moves Normal minus Inverted by many dB and the sum by about 0.1 dB
        r = self.verdict(10, 25)
        self.assertLess(r["swing_at_fc_db"], -5.0)
        self.assertEqual(r["status"], "INCONCLUSIVE")
        self.assertIn("nothing left to gain", r["advice"])

    def test_a_volume_change_between_sessions_does_not_move_the_verdict(self):
        a, b = self.verdict(95, 70), self.verdict(95, 70, level_db=5.0)
        self.assertEqual(a["status"], "PASS_SIGN_CONFIRMED")
        self.assertEqual(a["sum_change_at_fc_db"], b["sum_change_at_fc_db"])


class SignedPhaseTests(unittest.TestCase):
    STEP_MS = 1.0

    def solve(self, late_ms, fc):
        return zl.sub_phase_from_step(
            F, *_pair(_late(late_ms), fc, 0.9), *_pair(_late(late_ms - self.STEP_MS), fc, 0.9, 3.0),
            2.0 * np.pi * F * self.STEP_MS / 1000.0, fc)

    def test_recovers_late_and_early_and_the_delay_that_fixes_it(self):
        for fc in (50.0, 72.0, 100.0):
            for late in (-3.0, 3.5):
                with self.subTest(fc=fc, late=late):
                    r = self.solve(late, fc)
                    left = late - self.STEP_MS
                    self.assertEqual(r["status"], "SIGN_RESOLVED")
                    want = (-360.0 * fc * left / 1000.0 + 180.0) % 360.0 - 180.0
                    self.assertAlmostEqual(r["phase_now_deg"], want, delta=3.0)
                    self.assertAlmostEqual(r["next_trial"]["sub_delay_change_ms"], -left, delta=0.1)

    def test_an_aligned_sub_is_left_alone(self):
        r = self.solve(self.STEP_MS, 72.0)
        self.assertEqual(r["status"], "SIGN_NOT_RESOLVED")
        self.assertNotIn("next_trial", r)

    def test_a_small_error_gets_no_trial(self):
        r = self.solve(self.STEP_MS + 0.8, 72.0)
        self.assertIsNone(r.get("next_trial"))
        self.assertIn("alone", r["advice"])

    def test_a_step_too_small_to_read_is_refused(self):
        bn, bi = _pair(_late(3.0))
        r = zl.sub_phase_from_step(F, bn, bi, bn, bi, np.full_like(F, np.deg2rad(5.0)), 72.0)
        self.assertEqual(r["status"], "STEP_TOO_SMALL")


class PairingTests(unittest.TestCase):
    def test_mono_and_stereo_captures_are_never_paired(self):
        n, i = _pair(np.deg2rad(60.0))
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp) / "Front Midbass + Subwoofer Mono.txt", n)
            _write(Path(tmp) / "Front Midbass + Subwoofer Subwoofer Inverted.txt", i)
            rep = zl.command(SimpleNamespace(dir=tmp))
        self.assertNotIn("sub_phase_check", rep["sections"])
        self.assertTrue(any("same signal" in w for w in rep["captures"]["warnings"]))

    def test_before_and_after_must_use_the_same_signal(self):
        n, i = _pair(np.deg2rad(60.0))
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "before", Path(tmp) / "after"
            before.mkdir()
            after.mkdir()
            _write(before / "Front Midbass + Subwoofer Normal.txt", n)
            _write(before / "Front Midbass + Subwoofer Subwoofer Inverted.txt", i)
            _write(after / "Front Midbass + Subwoofer Mono.txt", n)
            _write(after / "Front Midbass + Subwoofer Mono Subwoofer Inverted.txt", i)
            rep = zl.command(SimpleNamespace(dir=str(after), phase_before=str(before)))
        self.assertEqual(rep["sections"]["sub_phase_step_verify"]["status"], "NOT_RUN")

    def test_the_check_follows_the_crossover_of_the_car(self):
        # A sub crossed at 110 Hz that cancels there and adds at 66-78 Hz
        s, m = _sub_mid(110.0)
        x = 2.0 * np.sqrt(s * m) * np.cos(np.where(F > 90.0, np.deg2rad(120.0), 0.0))
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp) / "Subwoofer Mono.txt", _db(s))
            _write(Path(tmp) / "Front Midbass Mono.txt", _db(m))
            _write(Path(tmp) / "Front Midbass + Sub Mono.txt", _db(s + m + x))
            _write(Path(tmp) / "Front Midbass + Sub Mono Sub Inverted.txt", _db(s + m - x))
            r = zl.command(SimpleNamespace(dir=tmp))["sections"]["sub_phase_check"]
        self.assertAlmostEqual(r["eval_fc_hz"], 110.0, delta=4.0)
        self.assertFalse(r["crossover_band_positive"])

    def test_a_missing_target_file_is_an_error_not_the_default(self):
        with self.assertRaises(ValueError):
            zl._load_default_target(F, "no such target.txt")


class LevelMatchedToneTests(unittest.TestCase):
    TARGET = np.full_like(F, 75.0)
    BASE = TARGET + 1.5 * np.sin(np.log2(F) * 3.0)

    def judge(self, change):
        anchor = sc.tone_scores(F, self.BASE, self.TARGET)["uncorrelated_noise"]["anchor_offset_db"]
        return sc.level_matched_tone(F, self.BASE, self.BASE + change, self.TARGET, None, anchor)

    def test_a_volume_change_is_not_a_worse_tune(self):
        for gain in (-2.0, -1.0, 1.0):
            with self.subTest(gain=gain):
                r = self.judge(np.full_like(F, gain))
                self.assertAlmostEqual(r["louder_than_baseline_db"], gain, delta=0.05)
                self.assertEqual(r["tone_verdict"], "no clear change")

    def test_a_real_improvement_still_counts(self):
        r = self.judge(-0.7 * (self.BASE - self.TARGET))
        self.assertEqual(r["tone_verdict"], "better")


class RoutingTests(unittest.TestCase):
    def test_next_lists_umik_audit_when_only_it_can_read_the_captures(self):
        n, i = _pair(np.deg2rad(60.0))
        with tempfile.TemporaryDirectory() as tmp:
            _write(Path(tmp) / "System Sum.txt", n)
            before = [r["command"] for r in planner.next_steps([tmp])["run"]]
            _write(Path(tmp) / "Front Midbass + Sub Mono.txt", n)
            _write(Path(tmp) / "Front Midbass + Sub Mono Sub Inverted.txt", i)
            after = [r["command"] for r in planner.next_steps([tmp], dsp_rate=48000.0)["run"]]
        self.assertFalse(any("umik-audit" in c for c in before))
        hit = [c for c in after if "umik-audit" in c]
        self.assertEqual(len(hit), 1)
        self.assertIn("--dsp-rate 48000", hit[0])


class PcToolVersionTests(unittest.TestCase):
    def test_untested_version_is_named(self):
        self.assertIsNone(pct6.version_note(b'<ATF JPT="1" V="6.03.04"><OC></OC></ATF>'))
        self.assertIn("6.05.01", pct6.version_note(b'<ATF JPT="1" V="6.05.01"><OC></OC></ATF>'))


if __name__ == "__main__":
    unittest.main()
