"""Known answers for tonal shape, peak prominence and SPL integration."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import judging
import mmm
import tunelib as t


class TonalEvidence(unittest.TestCase):
    f = 1000 * 2**(np.arange(-480, 385)/96)

    def test_peak_width_and_sibilance(self):
        def score(hz, q, gain):
            return t.perceptual_score(self.f, t.peaking_db(self.f, hz, q, gain, fs=48000))['resonance']
        self.assertGreater(score(2500, 2, 2.5), score(2500, 16, 2.5))
        self.assertGreater(score(7000, 2.5, 3), .3)
        self.assertEqual(score(7000, 2.5, -3), 0.)

    def test_quieter_but_less_even(self):
        f = self.f
        before = f*0+3
        after = before + t.peaking_db(f, 1500, .5, -1.5, fs=48000)
        card = judging.scorecard(f, before, after, f>0, tolerance_db=.15)
        self.assertGreater(card['before']['total']-card['after']['total'], .15)
        self.assertGreater(card['shape_review']['worst_change'], 0)
        self.assertEqual(card['verdict'], 'tie')

    def test_dip_shoulders_are_not_peaks(self):
        y = 2 - 6*np.exp(-np.log2(self.f/2500)**2/.1)
        self.assertEqual(t.perceptual_score(self.f,y)['resonance'],0)

    def test_power_notch(self):
        f = self.f
        y = f*0
        y[478:482] = -18.
        expected = 10*np.log10((15+4*10**-1.8)/19)
        self.assertAlmostEqual(t.erb_smooth(f,y,domain='power')[480], expected)
        self.assertLess(t.erb_smooth(f,y,domain='db')[480], -3)
        # 1/6 octave on a 96 PPO grid includes 17 bins at 1 kHz.
        self.assertAlmostEqual(t.resolution_smooth(f,y,domain='power')[480],
                               10*np.log10((13+4*10**-1.8)/17))
        self.assertAlmostEqual(mmm._smooth_power(f,10**(y/10),6)[480], (13+4*10**-1.8)/17)

    def test_power_respects_target_and_gap(self):
        f = self.f
        target = 85+25*np.log2(f/1000)
        live = f!=1000
        measured = target + 3
        measured[~live] = np.nan
        delta = t.power_smooth_db(f, measured, mask=live)-t.power_smooth_db(f, target, mask=live)
        np.testing.assert_allclose(delta[live],3,atol=1e-6)
