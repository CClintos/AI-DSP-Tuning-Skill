"""Regression cases for matched MMM pairs and differential PEQ."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import measure
import mmm
import stereo_refine as sr
import tunelib


class StereoMixTests(unittest.TestCase):
    def row(self, ratio, **kwargs):
        f = measure.common_grid(20, 20000, 96)
        l = np.full_like(f, 70.)
        return mmm.summation_coherence(f, l, l, l+10*np.log10(ratio),
                centres=[1000], stereo=True, **kwargs)[0]

    def test_equal_in_phase_and_cancelling(self):
        band = (300, 4000)
        self.assertEqual(self.row(4, band=band)['stereo_delta_db'],
                         {'independent': -3.01, 'half_correlated': -1.25})
        self.assertEqual(self.row(1, band=band)['stereo_delta_db']['independent'], 3.01)

    def test_trim_uses_measured_cross_term_and_can_raise_sum(self):
        f = measure.common_grid(20, 20000, 96)
        l = np.full_like(f, 70.)
        r = l+20*np.log10(2)
        row = mmm.summation_coherence(f, l, r, l, centres=[1000], stereo=True,
                                        band=(300, 4000))[0]
        self.assertAlmostEqual(row['trim_minus_1db_on_a_pair_delta_db'],
                               20*np.log10(2-10**(-1/20)), places=2)
        self.assertLess(row['trim_minus_1db_on_b_pair_delta_db'], -1)

    def test_hold_even_just_beyond_ceiling_and_at_band_edge(self):
        for row in (self.row(4.01, band=(300, 4000)), self.row(3, band=(980, 1500)),
                    self.row(2), self.row(2, band=(300, 4000), floor_db=np.full_like(
                        measure.common_grid(20, 20000, 96), 68.))):
            self.assertNotIn('stereo_delta_db', row)

    def test_real_exports_opt_in_and_mismatched_smoothing(self):
        root = Path(__file__).parent/'fixtures'/'real'/'2026-07-14'
        for driver in ('Mid', 'Tweeter'):
            a,b,t = [str(root/(n+'.txt')) for n in
                     ('Front Left '+driver, 'Front Right '+driver, 'Both '+driver+'s')]
            args = SimpleNamespace(a=a, b=b, together=t, floor=None, min_snr_db=10.)
            self.assertFalse(any('stereo_delta_db' in x for x in mmm.coherence_cmd(args)['bands']))
            args.stereo_pair = True
            rows = mmm.coherence_cmd(args)['bands']
            self.assertEqual(any('stereo_delta_db' in x for x in rows), driver=='Mid')


class BalanceTests(unittest.TestCase):
    def trial(self, max_edits=2, checks=None, dissent=False):
        f = measure.common_grid(20, 20000, 24)
        d = tunelib.peaking_db(f, 1800, 1, 1.25, fs=48000)
        w = .01*np.sin(np.log(f)*4)
        runs = [[80+d+w, 80+d-w], [80-d+w, 80-d-w]]
        if dissent:
            runs[0].append(80+d-tunelib.peaking_db(f, 1800, 5, 3, fs=48000))
        return sr.refine_pair(f, runs, np.zeros_like(f), [[(1800, 1, -4)]]*2,
            np.ones(len(f), bool), (700, 5000), 48000, max_edits, move_checks=checks)

    def test_opposite_gain_preserves_mean_tone(self):
        r = self.trial()
        self.assertEqual([e['new'][2] for e in r['edits']], [-5.25, -2.75])
        self.assertLess(r['peak_mean_solo_change_db'], .01)
        self.assertLess(r['final_lr_mismatch_db'], .03)
        self.assertLessEqual(r['worst_local_lr_increase_db'], .5)

    def test_limits_and_guards(self):
        self.assertLessEqual(len(self.trial(1)['edits']), 1)
        r = self.trial(checks=[lambda a,b: True, None])
        self.assertFalse(any(e['side']=='left' for e in r['edits']))

    def test_one_conflicting_pass_blocks_large_balancing_move(self):
        r = self.trial(dissent=True)
        self.assertLessEqual(r['worst_local_lr_increase_db'], .5)
        self.assertNotIn((1800, 1, -5.25), r['banks'][0])
