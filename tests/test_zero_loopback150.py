"""Tests for v1.50.0: correlated mono sub capture recognition, acoustic crossover
detection, two-capture zero-loopback phase-step verification, and frozen-anchor
candidate tone scoring."""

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

import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def _write_rew(path: Path, freqs, vals, date_str="Dec 22, 2026, 10:15:00 PM"):
    header = f"* Measurement data\n* Dated: {date_str}\n"
    body = "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(freqs, vals))
    path.write_text(header + body, encoding="utf-8")


class AcousticCrossoverAndMonoCaptureTests(unittest.TestCase):
    def test_detects_acoustic_fc_below_electrical_80hz(self):
        # Mids +6 dB hotter at electrical 80 Hz shifts equal magnitude down near 72 Hz
        sub = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 80.0)) ** 2 * 1e8
        mid = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 80.0)) ** 2 * 1e8 * (10.0 ** (6.0 / 10.0))
        # Near the LR24 knee (slope ~12 dB/oct each), +6 dB mid lift shifts equal
        # magnitude ~0.25 oct below 80 Hz (~67 Hz); put the phase pocket there.
        phi = np.where((F >= 60.0) & (F <= 74.0), np.deg2rad(95.0), np.deg2rad(20.0))
        x = 2.0 * np.sqrt(sub * mid) * np.cos(phi)
        r = zl.polarity_flip_phase_audit(
            F, _db(sub), _db(mid), _db(sub + mid + x), _db(sub + mid - x),
            fc_hz=80.0, detect_acoustic_fc=True,
        )
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["electrical_fc_hz"], 80.0)
        self.assertAlmostEqual(r["acoustic_fc_hz"], 67.3, delta=2.0)
        self.assertFalse(r["within_60_deg_corridor"])

    def test_recognises_correlated_mono_sub_captures_and_never_drops_them(self):
        sub = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 80.0)) ** 2 * 1e8
        mid = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 80.0)) ** 2 * 1e8
        x = 2.0 * np.sqrt(sub * mid) * np.cos(np.deg2rad(25.0))
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            _write_rew(t / "Subwoofer Mono.txt", F, _db(sub))
            _write_rew(t / "Front Midbass Mono.txt", F, _db(mid))
            _write_rew(t / "Front Midbass + Sub Mono.txt", F, _db(sub + mid + x))
            _write_rew(t / "Front Midbass + Subwoofer Mono Subwoofer Inverted.txt", F, _db(sub + mid - x))
            _write_rew(t / "System Sum Mono.txt", F, _db(sub + mid + x))
            _write_rew(t / "System Sum.txt", F, _db(sub + mid))
            rep = zl.command(SimpleNamespace(dir=tmp))
        self.assertEqual(rep["captures"]["not_used"], [])
        self.assertIn("Sub_Mids", rep["sections"]["polarity_flip_phase"])
        self.assertFalse(rep["sections"]["polarity_flip_phase"]["Sub_Mids"]["uncorrelated_sub_mode"])
        self.assertIn("sub_phase_check", rep["sections"])
        self.assertEqual(rep["sections"]["sub_phase_check"]["mode"], "correlated_mono")
        self.assertTrue(rep["sections"]["sub_phase_check"]["crossover_band_positive"])
        self.assertEqual(rep["sections"]["solo_levels"]["status"], "OK")


class SubPhaseStepVerifyTests(unittest.TestCase):
    @staticmethod
    def _pair_at_angle(deg):
        sub = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 72.0)) ** 2 * 1e8
        mid = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 72.0)) ** 2 * 1e8
        x = 2.0 * np.sqrt(sub * mid) * np.cos(np.deg2rad(deg))
        return _db(sub + mid + x), _db(sub + mid - x)

    def test_pass_fail_and_inconclusive_verdicts(self):
        bn, bi = self._pair_at_angle(95.0)
        an_good, ai_good = self._pair_at_angle(70.0)
        res_pass = zl.sub_phase_step_verify(
            F, bn, bi, an_good, ai_good, fc_hz=72.0,
            before_sys_mono_db=bn, after_sys_mono_db=an_good,
            before_sys_stereo_db=bn, after_sys_stereo_db=an_good,
        )
        self.assertEqual(res_pass["status"], "PASS_SIGN_CONFIRMED")
        self.assertGreater(res_pass["swing_at_fc_db"], 2.0)
        self.assertGreater(res_pass["mono_gain_at_fc_db"], 0.8)
        self.assertGreater(res_pass["stereo_gain_at_fc_db"], 0.8)

        an_bad, ai_bad = self._pair_at_angle(118.0)
        res_fail = zl.sub_phase_step_verify(F, bn, bi, an_bad, ai_bad, fc_hz=72.0)
        self.assertEqual(res_fail["status"], "FAIL_WRONG_DIRECTION")

        an_same, ai_same = self._pair_at_angle(92.0)
        res_inc = zl.sub_phase_step_verify(F, bn, bi, an_same, ai_same, fc_hz=72.0)
        self.assertEqual(res_inc["status"], "INCONCLUSIVE")

    def test_cli_phase_before_runs_on_3_capture_verification_without_solos(self):
        bn, bi = self._pair_at_angle(95.0)
        an, ai = self._pair_at_angle(68.0)
        with tempfile.TemporaryDirectory() as tmp:
            before_d = Path(tmp) / "before"
            after_d = Path(tmp) / "after"
            before_d.mkdir()
            after_d.mkdir()
            _write_rew(before_d / "Front Midbass + Subwoofer Mono.txt", F, bn)
            _write_rew(before_d / "Front Midbass + Subwoofer Mono Subwoofer Inverted.txt", F, bi)
            _write_rew(before_d / "System Sum Mono.txt", F, bn)
            _write_rew(before_d / "System Sum.txt", F, bn)

            _write_rew(after_d / "Front Midbass + Sub Mono.txt", F, an)
            _write_rew(after_d / "Front Midbass + Subwoofer Mono Subwoofer Inverted.txt", F, ai)
            _write_rew(after_d / "System Sum Mono.txt", F, an)
            _write_rew(after_d / "System Sum.txt", F, an)

            rep = zl.command(SimpleNamespace(dir=str(after_d), phase_before=str(before_d)))
        self.assertEqual(rep["captures"]["not_used"], [])
        self.assertEqual(rep["sections"]["sub_phase_step_verify"]["status"], "PASS_SIGN_CONFIRMED")
        self.assertIn("sub_phase_check", rep["sections"])


class FrozenAnchorToneTests(unittest.TestCase):
    def test_frozen_anchor_prevents_midrange_cut_reanchor_illusion(self):
        # When bass and treble sit +1.2 dB above the 300-3000 Hz midrange, cutting
        # broadly across 300-3000 Hz pulls the re-anchored median down, making the
        # outer bands look artificially MORE off-target or vice versa; conversely,
        # when outer bands sit -1.5 dB below 300-3000 Hz, cutting a flat midrange
        # looks BETTER under a shifting anchor while worsening true target error.
        target = np.full_like(F, 75.0)
        sys_base = target + np.where((F >= 300.0) & (F <= 3000.0), 0.0, -1.5)
        sys_cut = sys_base + 20.0 * np.log10(np.abs(tunelib.peaking_H(F, 1000.0, 0.5, -2.0)))
        base = sc.tone_scores(F, sys_base, target)
        anchor = base["uncorrelated_noise"]["anchor_offset_db"]
        frozen = sc.tone_scores(F, sys_cut, target, anchor_offset_db=anchor)
        reanchored = sc.tone_scores(F, sys_cut, target)
        self.assertEqual(frozen["uncorrelated_noise"]["anchor_offset_db"], anchor)
        self.assertNotEqual(reanchored["uncorrelated_noise"]["anchor_offset_db"], anchor)
        # Re-anchoring makes the bad cut look better than baseline, while freezing
        # the baseline anchor exposes the true worsening in full-band RMS.
        self.assertLess(reanchored["uncorrelated_noise"]["all_30_16000"],
                        base["uncorrelated_noise"]["all_30_16000"])
        self.assertGreater(frozen["uncorrelated_noise"]["all_30_16000"],
                           base["uncorrelated_noise"]["all_30_16000"])

    def test_mono_programme_reports_shape_rms(self):
        flat = np.full_like(F, 75.0)
        # Uniform +3.5 dB mono bass offset below 120 Hz -> high absolute bass error,
        # but near-zero mono shape unevenness.
        mono = flat + np.where(F <= 120.0, 3.5, 0.0)
        delta = sc.mono_delta(F, mono, flat)
        res = sc.tone_scores(F, flat, flat, delta)
        mp = res["mono_programme"]
        self.assertIsNotNone(mp)
        self.assertAlmostEqual(mp["mono_bass_median_30_100_db"], 3.5, delta=0.25)
        self.assertLess(mp["mono_shape_30_100_db"], 0.3)


if __name__ == "__main__":
    unittest.main()
