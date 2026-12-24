"""Tests for v1.51: acoustic_xo scores the present crossover before advising a change."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import tunelib
import zero_loopback as zl

F = np.geomspace(20.0, 20000.0, 600)
ONE = np.ones(F.size, dtype=complex)


def lp(fc, fam="LR", slope=24):
    return tunelib.crossover_H(F, "lp", fam, slope, fc)


def hp(fc, fam="LR", slope=24):
    return tunelib.crossover_H(F, "hp", fam, slope, fc)


def run(driver, eq, low_pass, fc, noise=0.0, **kw):
    elec = eq * low_pass
    solo = 80.0 + 20.0 * np.log10(np.maximum(np.abs(driver * elec), 1e-12))
    solo = solo + np.random.default_rng(1).normal(0.0, noise, F.size) if noise else solo
    return zl.acoustic_xo_synthesize(F, solo, np.full(F.size, 20.0), elec, fc_hz=fc, eq_H=eq, cur_lp_H=low_pass, **kw)


def rec_H(rec):
    if rec["self_define_q"] is not None:
        h = zl._biquad_lp2_H(F, rec["lp_hz"], rec["self_define_q"])
    else:
        h = lp(rec["lp_hz"], rec["topology"][:2], int(rec["topology"][2:]))
    return h * 10.0 ** (rec["gain_trim_db"] / 20.0)


def ripple(h_mid, fc):
    b = (F >= 0.5 * fc) & (F <= 2.0 * fc)
    return float(np.max(np.abs(20.0 * np.log10(np.abs(h_mid + hp(fc))[b]))))


class AcousticXoKeepsHealthyCrossoverTests(unittest.TestCase):
    def assertKeeps(self, res):
        self.assertEqual((res["status"], res["decision"]), ("OK", "keep_current"), res)
        self.assertIsNone(res["recommended_mid_lpf"])
        self.assertIn("Keep the present", res["advice"])

    def test_flat_driver_on_lr24_is_kept(self):
        for fc in (2000.0, 2500.0, 3000.0, 3500.0):
            for noise in (0.0, 0.5):
                with self.subTest(fc=fc, noise=noise):
                    res = run(ONE, ONE, lp(fc), fc, noise)
                    self.assertKeeps(res)
                    self.assertEqual(res["beaming_model"]["type"], "no_rolloff")
                    self.assertLess(abs(res["current_setting"]["phase_err_at_fc_deg"]), 5.0)

    def test_driver_that_rolls_off_well_above_the_crossover_is_kept(self):
        for corner in (6000.0, 9000.0):
            with self.subTest(corner=corner):
                self.assertKeeps(run(zl._biquad_lp2_H(F, corner, 0.7), ONE, lp(2000.0), 2000.0))

    def test_peak_already_corrected_by_a_peq_is_kept(self):
        for gain in (6.0, -6.0):
            with self.subTest(gain=gain):
                peak = tunelib.peaking_H(F, 1900.0, 2.0, gain)
                self.assertKeeps(run(peak, tunelib.peaking_H(F, 1900.0, 2.0, -gain), lp(2000.0), 2000.0))

    def test_matched_crossover_of_another_type_is_kept(self):
        for fam, slope in (("LR", 12), ("BW", 18)):
            with self.subTest(fam=fam, slope=slope):
                self.assertKeeps(run(ONE, ONE, lp(2500.0, fam, slope), 2500.0, tw_hp_H=hp(2500.0, fam, slope)))


class AcousticXoRecommendsOnlyWhatItScoredTests(unittest.TestCase):
    def test_rolled_off_driver_still_gets_a_better_low_pass(self):
        driver = zl._biquad_lp2_H(F, 2500.0, 0.55)
        res = run(driver, ONE, lp(2000.0), 2000.0)
        self.assertEqual(res["decision"], "change_lpf")
        new = ripple(driver * rec_H(res["recommended_mid_lpf"]), 2000.0)
        self.assertLess(new, 1.0)
        self.assertLess(new, ripple(driver * lp(2000.0), 2000.0) - 1.0)

    def test_recommendation_with_peqs_kept_is_right_with_the_peqs_in_place(self):
        driver = zl._biquad_lp2_H(F, 2500.0, 0.55) * tunelib.peaking_H(F, 1900.0, 2.0, 6.0)
        eq = tunelib.peaking_H(F, 1900.0, 2.0, -6.0)
        res = run(driver, eq, lp(2000.0), 2000.0)
        self.assertEqual((res["decision"], res["assumes_peqs"]), ("change_lpf", "kept"))
        self.assertLess(ripple(driver * eq * rec_H(res["recommended_mid_lpf"]), 2000.0), 1.2)
        self.assertIn("Leave the PEQs", res["advice"])

    def test_harmful_peqs_are_named_when_the_advice_needs_them_gone(self):
        eq = tunelib.peaking_H(F, 2000.0, 4.0, 12.0) * tunelib.peaking_H(F, 1200.0, 4.0, -12.0)
        res = run(ONE, eq, lp(2000.0), 2000.0)
        self.assertEqual((res["decision"], res["assumes_peqs"]), ("change_lpf", "removed"))
        self.assertIn("removed", res["advice"])

    def test_model_on_the_grid_edge_gives_no_recommendation(self):
        res = run(zl._biquad_lp2_H(F, 700.0, 0.7), ONE, lp(2000.0), 2000.0)
        self.assertEqual((res["status"], res["decision"]), ("MODEL_AT_LIMIT", "no_recommendation"))
        self.assertIsNone(res["recommended_mid_lpf"])

    def test_crossover_hidden_by_noise_is_not_called_healthy(self):
        solo = 80.0 + 20.0 * np.log10(np.abs(lp(2000.0)))
        res = zl.acoustic_xo_synthesize(F, solo, np.full(F.size, 66.0), lp(2000.0), fc_hz=2000.0, eq_H=ONE)
        self.assertEqual((res["status"], res["decision"]), ("XO_NOT_MEASURED", "no_recommendation"))
        self.assertIsNone(res["recommended_mid_lpf"])

    def test_advice_must_also_suit_the_present_tweeter_high_pass(self):
        # Crossover at 3 kHz, report run at the default 2 kHz: a 2 kHz low-pass would leave a hole
        driver = zl._biquad_lp2_H(F, 2500.0, 0.55)
        self.assertEqual(run(driver, ONE, lp(2000.0), 2000.0)["decision"], "change_lpf")
        res = run(driver, ONE, lp(2000.0), 2000.0, tw_hp_H=hp(3000.0))
        self.assertEqual(res["decision"], "keep_current")
        self.assertTrue(any("tweeter high-pass" in w for w in res["warnings"]))

    def test_gap_between_midbass_and_tweeter_is_not_kept(self):
        res = run(ONE, ONE, lp(1400.0), 2000.0, tw_hp_H=hp(3000.0))
        self.assertEqual(res["decision"], "change_lpf")
        self.assertGreater(res["current_setting"]["sum_error_db_rms"], 5.0)

    def test_unknown_eq_is_not_claimed_as_kept(self):
        driver = zl._biquad_lp2_H(F, 2350.0, 0.65)
        solo = 80.0 + 20.0 * np.log10(np.abs(driver * lp(2000.0)))
        res = zl.acoustic_xo_synthesize(F, solo, np.full(F.size, 20.0), lp(2000.0), fc_hz=2000.0)
        self.assertEqual(res["assumes_peqs"], "not_checked")


if __name__ == "__main__":
    unittest.main()
