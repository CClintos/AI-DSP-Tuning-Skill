"""Lessons from a full-range audit of one real car, made into rules:
ERB smoothing alone hides bass and low-mid structure, two lenses must agree,
scoring stops at 16 kHz not 12 kHz, and stacked cuts stop at a depth ceiling."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import measure  # noqa: E402
import pipeline  # noqa: E402
import tunelib  # noqa: E402


F = measure.common_grid(20.0, 20000.0, 96)


def bump(fc, gain_db, width_oct=1 / 12.0):
    return gain_db * np.exp(-0.5 * (np.log2(F / fc) / width_oct) ** 2)


class ResolutionSmoothTest(unittest.TestCase):
    def test_keeps_a_bass_pair_erb_flattens(self):
        # The car: +2 dB at 56 Hz beside -2.5 dB at 71 Hz, same in every sitting.
        dev = bump(56, 2.0) + bump(71, -2.5)
        sel = (F > 45) & (F < 90)
        self.assertLess(np.ptp(tunelib.erb_smooth(F, dev)[sel]), 1.6)
        self.assertGreater(np.ptp(tunelib.resolution_smooth(F, dev)[sel]), 3.0)

    def test_is_erb_where_erb_is_already_finer(self):
        y = np.random.default_rng(1).normal(0, 1, len(F))
        hi = F > 4500
        np.testing.assert_allclose(tunelib.resolution_smooth(F, y)[hi], tunelib.erb_smooth(F, y)[hi])

    def test_masked_bins_are_ignored(self):
        y = np.zeros(len(F))
        mask = np.ones(len(F), bool)
        hole = (F > 440) & (F < 470)
        y[hole] = -30.0
        mask[hole] = False
        out = tunelib.masked_resolution_smooth(F, y, mask)
        self.assertLess(np.max(np.abs(out[(F > 380) & (F < 540) & mask])), 1e-9)

    def test_unknown_lens_is_refused(self):
        with self.assertRaises(ValueError):
            tunelib.lens_smooth(F, np.zeros(len(F)), 'third-octave')


class RefineLensTest(unittest.TestCase):
    BAND = (25.0, 120.0)
    OLD = [(47.0, 3.0, -6.0), (68.0, 2.5, 2.5), (85.0, 2.0, -2.0)]

    def _run(self, lens):
        dev = bump(56, 2.0) + bump(71, -2.5)
        devs = [dev, dev + 0.2 * bump(60, 1.0), dev - 0.2 * bump(80, 1.0)]
        out = tunelib.refine_bank(F, devs, self.OLD, self.BAND, free_slots=1, lens=lens)
        transfer = (tunelib.cascade_db(F, [tuple(b) for b in out['bank']])
                    - tunelib.cascade_db(F, self.OLD))
        score = lambda d, l: tunelib.audibility_score(F, d, band=self.BAND, lens=l)
        return out, score(dev, 'resolution'), score(dev + transfer, 'resolution'), \
            score(dev, 'erb'), score(dev + transfer, 'erb')

    def test_resolution_lens_fixes_what_erb_lens_leaves(self):
        _o, r0, r_erb, _e0, _e1 = self._run('erb')
        out, r0b, r_res, e0, e1 = self._run('resolution')
        self.assertAlmostEqual(r0, r0b)
        self.assertLess(r_res, 0.6 * r_erb)
        self.assertLess(e1, e0)                      # the timbre view improves too
        self.assertEqual(out['final']['lens'], 'resolution')
        self.assertIn('erb_mean_score_db', out['final'])

    def test_erb_lens_is_the_unchanged_default(self):
        dev = bump(1000, 3.0, 1 / 3.0)
        a = tunelib.refine_bank(F, [dev], [(1000.0, 1.0, -1.0)], (200.0, 5000.0))
        b = tunelib.refine_bank(F, [dev], [(1000.0, 1.0, -1.0)], (200.0, 5000.0), lens='erb')
        self.assertEqual(a['bank'], b['bank'])
        self.assertNotIn('erb_mean_score_db', a['final'])


class CutCeilingTest(unittest.TestCase):
    OLD = [(600.0, 2.5, -2.5), (615.0, 5.5, -7.5), (630.0, 3.5, -1.5)]

    def test_ceiling_values(self):
        c = tunelib.cut_ceiling_db(np.array([100.0, 615.0, 5000.0]))
        np.testing.assert_allclose(c, [-15.0, -12.0, -10.0])

    def test_refine_will_not_stack_a_resonance_past_the_ceiling(self):
        dev = bump(615, 2.5, 1 / 20.0)
        devs = [dev, dev * 1.1, dev * 0.9]
        sel = (F > 500) & (F < 750)
        free = tunelib.refine_bank(F, devs, self.OLD, (300.0, 1000.0), free_slots=1,
                                   lens='resolution', cut_ceiling=False)
        self.assertLess(tunelib.cascade_db(F, [tuple(b) for b in free['bank']])[sel].min(), -12.0)
        capped = tunelib.refine_bank(F, devs, self.OLD, (300.0, 1000.0), free_slots=1,
                                     lens='resolution')
        net = tunelib.cascade_db(F, [tuple(b) for b in capped['bank']])
        self.assertGreaterEqual(net[sel].min(), tunelib.cascade_db(F, self.OLD)[sel].min() - 0.05)
        self.assertTrue(any(v['reason'].startswith('cut-depth ceiling') for v in capped['vetoed']))

    def test_existing_depth_is_tolerated(self):
        old = np.full(3, -14.0)
        self.assertFalse(tunelib.deepens_past_ceiling(np.array([500.0, 600.0, 700.0]), old, old))
        self.assertTrue(tunelib.deepens_past_ceiling(np.array([500.0, 600.0, 700.0]), old, old - 1))


class PipelineDefaultsTest(unittest.TestCase):
    def test_fit_band_reaches_16k(self):
        # A real car's 12.5-14 kHz drifted to +2.6 dB unscored with a 12 kHz top edge.
        self.assertEqual(pipeline.PROPOSE_FIT_BAND, (60.0, 16000.0))

    def test_propose_and_refine_default_to_the_resolution_lens(self):
        parser = pipeline.build_parser() if hasattr(pipeline, 'build_parser') else None
        if parser is None:
            self.skipTest('pipeline exposes no parser builder')
        for cmd in (['propose', '--target', 'default'],
                    ['refine', '--afpx', 'x.afpx', '--channels', '0', '--dsp-rate', '96000',
                     '--target', 'default']):
            self.assertEqual(parser.parse_args(cmd).lens, 'resolution')
            self.assertEqual(parser.parse_args(cmd + ['--lens', 'erb']).lens, 'erb')

    def test_a_band_that_only_helps_resolution_is_dropped(self):
        dev = bump(2000, 3.0, 1 / 3.0)                 # a broad, real peak
        good = (2000.0, 1.4, -3.0)
        bad = (300.0, 0.7, 3.0)                         # wide boost over flat response
        notes = []
        kept = pipeline._lenses_agree(F, [good, bad], dev, (60.0, 16000.0), None, 96000.0, notes)
        self.assertEqual(kept, [good])
        self.assertTrue(any('ERB (timbre)' in n for n in notes))


if __name__ == '__main__':
    unittest.main()
