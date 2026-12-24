"""Final check of umik-audit 1.51: sections must agree with each other. Synthetic data only."""
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "helix-rew-tuner", "scripts"))
import session_checks as sc
import tunelib
import zero_loopback as zl

F = np.geomspace(20.0, 20000.0, 1200)
TARGET = np.full_like(F, 75.0)
ERR = 1.5 * np.sin(np.log2(F) * 3.0)
SAME = {"better": "better", "worse": "worse", "mixed": "mixed", "tie": "no clear change", "not_checked": "not judged"}


class OneToneVerdictTests(unittest.TestCase):
    def judge(self, change):
        base = TARGET + ERR
        anchor = sc.tone_scores(F, base, TARGET)["uncorrelated_noise"]["anchor_offset_db"]
        return sc.level_matched_tone(F, base, base + change, TARGET, None, anchor)

    def test_the_two_verdicts_never_disagree(self):
        for lo, hi in ((20, 120), (120, 300), (300, 3000), (3000, 16000), (20, 20000)):
            for k in (-0.9, -0.5, -0.3, -0.15, 0.15, 0.3, 0.5, 0.9):
                with self.subTest(band=(lo, hi), k=k):
                    r = self.judge(np.where((F >= lo) & (F < hi), k, 0.0) * ERR)
                    self.assertEqual(r["tone_verdict"], SAME[r["tone_change"]["verdict"]])

    def test_a_better_band_alone_does_not_ask_for_a_new_tune(self):
        found = 0
        for k in np.arange(-0.9, 0.0, 0.05):
            r = self.judge(np.where((F >= 120) & (F < 300), k, 0.0) * ERR)
            t = r["tone_change"]
            rows = t["uncorrelated_noise"]
            seen = {x["verdict"] for x in rows.values()}
            if rows["all_30_16000"]["verdict"] == "tie" and seen == {"tie", "better"}:
                found += 1
                self.assertEqual(r["tone_verdict"], "no clear change")
                self.assertIn("Keep the current tune", t["note"])
        self.assertGreater(found, 0)

    def test_tunes_too_far_apart_in_level_are_not_judged_anywhere(self):
        r = self.judge(np.full_like(F, -20.0))
        self.assertEqual((r["tone_verdict"], r["tone_change"]["verdict"]), ("not judged", "not_checked"))


class QuadratureCrossoverTests(unittest.TestCase):
    def test_18_db_slopes_are_not_blamed_on_the_mic(self):
        hp, lp = (tunelib.crossover_H(F, k, "BW", 18, 2500.0) for k in ("hp", "lp"))
        db = lambda h: 20.0 * np.log10(np.abs(h) + 1e-9) + 75.0
        dphi = np.angle(hp * np.conj(lp))
        curves = (F, db(hp), db(lp), db(hp + lp), db(hp - lp), 2500.0)
        r = zl.polarity_flip_phase_audit(*curves, delta_phi_mp_rad=dphi)
        self.assertEqual(r["status"], "CANNOT_TELL")
        self.assertIn("timed sweeps", r["advice"])
        # Filters that should add or cancel still get the mic warning.
        r = zl.polarity_flip_phase_audit(*curves, delta_phi_mp_rad=np.zeros_like(F))
        self.assertEqual(r["status"], "DECOHERENT_SWEEP")


class ThreeWayCrossoverTests(unittest.TestCase):
    def test_a_mid_capture_on_a_3_way_has_no_assumed_crossover(self):
        chs = ([{"hp_hz": 3000.0, "lp_hz": None}] * 2 + [{"hp_hz": 350.0, "lp_hz": 3000.0}] * 2
               + [{"hp_hz": 80.0, "lp_hz": 350.0}] * 2)
        roles = {"fl_tw": 0, "fr_tw": 1, "fl_mid": None, "fr_mid": None}
        with mock.patch.object(zl, "_three_way_front", lambda c: ([4, 5], [2, 3])):
            out, warnings = zl._front_crossovers(chs, roles)
        self.assertIsNone(out["FL"]["fc_hz"])
        self.assertIn("3-way", warnings[0])
        self.assertEqual(zl._front_crossovers(chs, roles, 3000.0)[0]["FL"]["fc_hz"], 3000.0)


class NoiseNoteTests(unittest.TestCase):
    def test_no_one_car_numbers(self):
        text = " ".join(zl.uncorrelated_noise_bias_note()["guidance"])
        for one_car in ("38-40 Hz", "95 Hz", "Memory 1", "+0.75"):
            self.assertNotIn(one_car, text)
        self.assertIn("System Sum Mono", text)


if __name__ == "__main__":
    unittest.main()
