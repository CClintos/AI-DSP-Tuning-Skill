"""Known-answer tests from the independent review of the v1.51.0 sub phase step and
level-matched score. Synthetic captures and tunes only."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import afpx
import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()
W = 2.0 * np.pi * F / 1000.0      # radians per millisecond


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def _pair(phase_rad, fc=80.0, coherence=0.9, sub_db=0.0, noise=(0.0, 0.0)):
    s = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, fc)) ** 2 * 1e8 * 10.0 ** (sub_db / 10.0)
    m = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, fc)) ** 2 * 1e8
    x = 2.0 * np.sqrt(s * m) * coherence * np.cos(phase_rad)
    return _db(s + m + x) + noise[0], _db(s + m - x) + noise[1]


def _flat(deg):
    return np.full_like(F, np.deg2rad(deg))


def _channel(hp, lp, delay=0, all_pass=None, level="1.0", cinv="0", lp_type="30"):
    fils = '<Fil T="16" F="%.2f" Q="0.7" G="-24" dF="%d" FN="1" I="0" FilBy="0"/>' % (hp, hp)
    if lp:
        fils += '<Fil T="15" F="%.2f" Q="0.7" G="-24" dF="%d" FN="2" I="0" FilBy="0"/>' % (lp, lp)
    if all_pass:
        fils += '<Fil T="19" F="%.2f" Q="0.7" G="0" dF="100" FN="3" I="0" FilBy="0"/>' % all_pass
    return ('<OC ON="1" CINV="%s" HPi="31" LPi="%s">%s<Vol T="15" L="%s" i="0"/><T PM="1" P="0" T="%d"/></OC>'
            % (cinv, lp_type, fils, level, delay))


def _step(before, after):
    """Step in radians between two synthetic tunes, and why not when there is none."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, sub in (("before.afpx", before), ("after.afpx", after)):
            paths.append(str(Path(tmp) / name))
            afpx._encode_unchecked("<ATF>" + _channel(2600, None) * 2 + _channel(80, 2600) * 2
                                   + _channel(20, 80, **sub) + "</ATF>", paths[-1])
        return zl.sub_step_between_tunes(F, paths[0], paths[1], 96000.0)


def _at(step, hz=80.0):
    return float(np.degrees(np.interp(hz, F, np.unwrap(step))))


class SignConventionTests(unittest.TestCase):
    def test_delay_removed_and_all_pass_moved_up_both_advance_the_sub(self):
        step, why = _step({"delay": 480}, {"delay": 384})
        self.assertIsNone(why)
        self.assertAlmostEqual(_at(step), 28.8, delta=0.2)           # 1 ms at 80 Hz
        step, _why = _step({"all_pass": 60.0}, {"all_pass": 120.0})
        self.assertGreater(_at(step), 30.0)

    def test_the_timed_truth_comes_back_through_both_tunes(self):
        for late_ms in (3.0, -2.5):
            for before, after in (({"delay": 480}, {"delay": 288}), ({"all_pass": 60.0}, {"all_pass": 120.0})):
                with self.subTest(late=late_ms, after=after):
                    step, _why = _step(before, after)
                    r = zl.sub_phase_from_step(F, *_pair(-W * late_ms), *_pair(-W * late_ms + step), step, 80.0)
                    want = (-28.8 * late_ms + _at(step) + 180.0) % 360.0 - 180.0
                    self.assertAlmostEqual(r["phase_now_deg"], want, delta=4.0)

    def test_a_crossover_type_change_is_not_a_phase_only_step(self):
        step, why = _step({}, {"lp_type": "12", "delay": 96})
        self.assertIsNone(step)
        self.assertIn("crossover type", why)


class StepSizeTests(unittest.TestCase):
    def test_steps_that_pass_180_degrees_inside_the_band_keep_the_sign(self):
        for deg in (-200.0, -180.0, 165.0, 176.0, 184.0):
            for now in (-60.0, 100.0):
                with self.subTest(step=deg, now=now):
                    step = np.deg2rad(deg) * F / 80.0
                    r = zl.sub_phase_from_step(F, *_pair(_flat(now) - step), *_pair(_flat(now)),
                                               np.angle(np.exp(1j * step)), 80.0)
                    self.assertAlmostEqual(r["phase_now_deg"], now, delta=8.0)

    def test_the_reason_for_no_answer_is_the_true_one(self):
        pair = _pair(_flat(60.0))
        same = zl.sub_phase_from_step(F, *pair, *pair, _flat(0.0), 80.0)
        self.assertIn("same sub phase", same["advice"])
        flip = zl.sub_phase_from_step(F, *pair, *pair[::-1], _flat(180.0), 80.0)
        self.assertEqual(flip["status"], "STEP_NEAR_HALF_CYCLE")
        self.assertNotIn("too little", flip["advice"])

    def test_the_wrong_earlier_tune_is_refused(self):
        late = -W * 3.0
        step, _why = _step({"delay": 960}, {"delay": 384})         # the real step was 1 ms, not 6
        r = zl.sub_phase_from_step(F, *_pair(late), *_pair(late + W), step, 80.0)
        self.assertEqual(r["status"], "TUNES_DO_NOT_FIT")
        self.assertNotIn("next_trial", r)

    def test_half_a_cycle_out_is_neither_early_nor_late(self):
        for now in (178.0, -178.0):
            r = zl.sub_phase_from_step(F, *_pair(_flat(now - 60.0)), *_pair(_flat(now)), _flat(60.0), 80.0)
            self.assertEqual(r["status"], "SIGN_NOT_RESOLVED")
            self.assertIn("half a cycle", r["advice"])
            self.assertNotIn("next_trial", r)


class TrialTests(unittest.TestCase):
    def test_the_trial_raises_the_true_sum_and_never_costs_it(self):
        for fc in (50.0, 80.0, 120.0):
            for late in (-0.36, -0.22, 0.22, 0.36):          # periods of the crossover
                for sub_db in (-8.0, 0.0, 8.0):
                    with self.subTest(fc=fc, late=late, sub_db=sub_db):
                        ms = 1000.0 / fc
                        step = W * 0.4 * ms * (-1.0 if late > 0 else 1.0)
                        now = -W * late * ms + step
                        r = zl.sub_phase_from_step(
                            F, *_pair(now - step, fc, 1.0, sub_db), *_pair(now, fc, 1.0, sub_db),
                            np.angle(np.exp(1j * step)), fc)
                        trial = r.get("next_trial")
                        if not trial:
                            continue
                        moved = now - W * trial["sub_delay_change_ms"]
                        band = (F >= fc / 2.0 ** 0.5) & (F <= fc * 2.0 ** 0.5)
                        gain = (zl._smooth_frac_oct(F, _pair(moved, fc, 1.0, sub_db)[0], 1.0 / 6.0)
                                - zl._smooth_frac_oct(F, _pair(now, fc, 1.0, sub_db)[0], 1.0 / 6.0))[band]
                        self.assertGreater(float(np.mean(gain)), 0.3)
                        self.assertGreater(float(np.min(gain)), -1.2)


class VerdictTests(unittest.TestCase):
    def verdict(self, before, after, nb=(0.0, 0.0), na=(0.0, 0.0)):
        return zl.sub_phase_step_verify(F, *_pair(_flat(before), noise=nb), *_pair(_flat(after), noise=na), fc_hz=80.0)

    def test_capture_noise_on_an_unchanged_null_is_no_verdict(self):
        for before, after in ((170.0, 170.0), (120.0, -120.0), (60.0, -60.0)):
            for e in (0.2, -0.2):
                with self.subTest(before=before, e=e):
                    r = self.verdict(before, after, (-e, e), (e, -e))
                    self.assertEqual(r["status"], "INCONCLUSIVE")

    def test_it_only_says_cancel_when_they_do(self):
        r = self.verdict(120.0, 88.0)
        self.assertEqual(r["status"], "RIGHT_DIRECTION_NOT_ENOUGH")
        self.assertGreater(r["norm_minus_inv_after_fc_db"], 0.0)
        self.assertNotIn("cancel", r["advice"])


class LevelTests(unittest.TestCase):
    def test_a_level_too_far_off_to_match_is_not_called_worse(self):
        target = np.full_like(F, 75.0)
        base = target + 1.5 * np.sin(np.log2(F) * 3.0)
        for gain in (15.0, -20.0):
            r = sc.level_matched_tone(F, base, base + gain, target, None, 0.0)
            self.assertEqual(r["tone_verdict"], "not judged")
            self.assertIn("right file", r["level_note"])


if __name__ == "__main__":
    unittest.main()
