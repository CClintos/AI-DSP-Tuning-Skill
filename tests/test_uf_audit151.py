"""What two people following the guides ran into with umik-audit. Synthetic data only."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))

import session_checks as sc  # noqa: E402
import tunelib as t  # noqa: E402
import zero_loopback as zl  # noqa: E402
from tests.test_zero_loopback151 import _pair, _sub_mid, _db, _write  # noqa: E402

F = zl.f_grid()
TARGET = 9.0 / (1.0 + (F / 90.0) ** 2) - 1.2 * np.log2(np.maximum(F, 1000.0) / 1000.0)
HOT_TOP = t.high_shelf_db(F, 3000.0, 0.7, 5.0) + t.cascade_db(F, [(4000.0, 3.0, 5.5)])
HOT_BASS = t.cascade_db(F, [(48.0, 3.0, 6.0), (45.0, 0.7, 2.0)])


def judge(before, after):
    anchor = sc.tone_scores(F, TARGET + before, TARGET)["uncorrelated_noise"]["anchor_offset_db"]
    r = sc.level_matched_tone(F, TARGET + before, TARGET + after, TARGET, None, anchor)
    return r, {k: v["verdict"] for k, v in r["tone_change"]["uncorrelated_noise"].items()}


class CandidateTone(unittest.TestCase):
    def test_a_tune_that_lands_on_the_target_is_better_in_every_band(self):
        for level in (0.0, -4.0, 3.0):
            r, bands = judge(HOT_TOP + HOT_BASS, 0.0 * F + level)
            self.assertEqual(r["tone_verdict"], "better")
            self.assertEqual(set(bands.values()), {"better"})
            self.assertLess(r["tone_level_matched"]["uncorrelated_noise"]["all_30_16000"], 0.05)
            self.assertGreater(r["baseline_level_matched"]["uncorrelated_noise"]["all_30_16000"], 2.0)

    def test_volume_alone_is_still_no_change_and_a_worse_tune_is_still_worse(self):
        for level in (-3.0, 5.0):
            self.assertEqual(judge(HOT_TOP, HOT_TOP + level)[0]["tone_verdict"], "no clear change")
        for change in (HOT_TOP, t.cascade_db(F, [(900.0, 0.5, -1.5)])):
            self.assertEqual(judge(0.0 * F, change)[0]["tone_verdict"], "worse")

    def test_a_half_finished_fix_names_the_band_that_is_left(self):
        r, bands = judge(HOT_TOP + HOT_BASS, HOT_BASS)
        self.assertEqual((r["tone_verdict"], bands["all_30_16000"], bands["bass_30_120"]), ("mixed", "better", "worse"))
        self.assertIn("30-120 Hz gets worse", r["tone_change"]["note"])


class ItsOwnFilters(unittest.TestCase):
    def test_a_cut_the_skill_proposes_is_not_flagged(self):
        for band, flagged in (((4140.0, 4.0, -3.0), False), ((4140.0, 5.0, -3.0), True), ((4140.0, 4.0, 2.0), True)):
            self.assertEqual("Q_LIMIT_VIOLATIONS" in zl.eq_health_audit([band])["flags"], flagged, band)


class SubDelay(unittest.TestCase):
    def test_a_delay_is_given_the_way_it_is_typed(self):
        sub = {"delay_samples": "96"}
        self.assertEqual(zl._how_to_enter(2.82, sub, 96000.0), "add 2.82 ms (271 samples) to the sub delay")
        self.assertEqual(zl._how_to_enter(-1.0, sub, 96000.0), "take 1.00 ms (96 samples) off the sub delay")
        self.assertIn("to every other channel, because the sub has only 1.00 ms", zl._how_to_enter(-1.5, sub, 96000.0))
        self.assertIn("if the sub has less than that", zl._how_to_enter(-1.5, sub, None))

    def test_the_full_command_says_how_to_enter_each_trial(self):
        import tempfile
        s, m = _sub_mid(80.0)
        x = 2.0 * np.sqrt(s * m) * np.cos(2.0 * np.pi * F * 3.0 / 1000.0)
        with tempfile.TemporaryDirectory() as tmp:
            for name, p in (("Subwoofer Mono", s), ("Front Midbass Mono", m), ("Front Midbass + Subwoofer Mono", s + m + x),
                            ("Front Midbass + Subwoofer Mono Subwoofer Inverted", s + m - x)):
                _write(Path(tmp) / (name + ".txt"), _db(p))
            r = zl.command(SimpleNamespace(dir=tmp))["sections"]["polarity_flip_phase"]["Sub_Mids"]
        trials = [q for q in r["sub_trials"] if q["sub_delay_change_ms"]]
        self.assertEqual([q["sub_delay_change_ms"] > 0 for q in trials], [True, False])
        for q in trials:
            self.assertIn(q["how_to_enter"], r["action"])

    def test_a_flip_that_worked_does_not_ask_for_another_step(self):
        late = np.deg2rad(130.0)
        r = zl.sub_phase_step_verify(F, *_pair(late), *_pair(late + np.pi), fc_hz=72.0, step_rad=np.full_like(F, np.pi))
        self.assertEqual((r["status"], r["signed_phase"]["status"]), ("PASS_SIGN_CONFIRMED", "STEP_NEAR_HALF_CYCLE"))
        self.assertIn("no further step is needed", r["signed_phase"]["advice"])
        worse = zl.sub_phase_step_verify(F, *_pair(late + np.pi), *_pair(late), fc_hz=72.0, step_rad=np.full_like(F, np.pi))
        self.assertIn("20 to 160 degrees", worse["signed_phase"]["advice"])


if __name__ == "__main__":
    unittest.main()
