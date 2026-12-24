"""1.51: playback level between MMM runs, cuts-only search, L/R image cuts."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / 'helix-rew-tuner/scripts'
sys.path.insert(0, str(SCRIPTS))
import measure
import tunelib as t

F = measure.common_grid(20.0, 20000.0, 96)
TARGET = measure.load_target(SCRIPTS.parent / 'assets/default_incar_target.txt', F)


def smooth_noise(rng, octaves, sd):
    x = rng.normal(0, 1, len(F))
    n = max(3, int(96 * octaves))
    x = np.convolve(x, np.hanning(n + 2)[1:-1], 'same')
    return sd * x / np.std(x)


class RunLevel(unittest.TestCase):
    def runs(self, shape, louder, n=4):
        rng = np.random.default_rng(5)
        out = [shape + smooth_noise(rng, 1 / 4, 0.4) for _ in range(n)]
        out[0] = out[0] + louder
        return out

    def session(self, runs, **kw):
        import argparse
        import pipeline
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i, y in enumerate(runs):
                p = Path(d) / ('r%d.txt' % i)
                p.write_text('* RTA 1/48 octave\n' + ''.join('%.4f %.4f\n' % v for v in zip(F, y)),
                             encoding='utf-8')
                paths.append(str(p))
            args = argparse.Namespace(positions=paths, measurement=None, capture='mmm',
                                      target='default', voice=None, **kw.pop('args', {}))
            return pipeline._load_session(args, F, **kw)

    def test_a_louder_run_changes_neither_shape_nor_mask(self):
        shape = 80 + TARGET + t.cascade_db(F, [(955, 3, 6), (4225, 3, 5)])
        same = self.session(self.runs(shape, 0.0))
        loud = self.session(self.runs(shape, 3.7))
        self.assertLess(np.max(np.abs(same['dev_db'] - loud['dev_db'])), 0.05)
        self.assertLess(np.max(np.std(loud['aligned'], axis=0)), 1.5)
        # the mean playback level is kept, not run 1's
        self.assertAlmostEqual(float(np.median(loud['basis_db'] - same['basis_db'])), 3.7 / 4, delta=0.05)
        self.assertTrue([n for n in loud['notes'] if 'levels 3.' in n and 'apart' in n])
        self.assertFalse([n for n in same['notes'] if 'apart' in n])

    def test_a_solo_is_lined_up_in_its_passband_not_its_noise(self):
        hp = -24 * np.maximum(np.log2(3000 / F), 0)
        floor = 45 + 0 * F
        runs = []
        for lift in (4.0, 0.0, 0.0):
            tone = 80 + hp + lift
            runs.append(10 * np.log10(10 ** (tone / 10) + 10 ** (floor / 10)))
        s = self.session(runs, level_band=(3000.0, 1e9))
        top = (F > 4000) & (F < 12000)
        self.assertLess(np.max(np.ptp(s['aligned'], axis=0)[top]), 0.1)

    def cli(self, runs, *extra):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i, y in enumerate(runs):
                p = Path(d) / ('r%d.txt' % i)
                p.write_text('* RTA 1/48 octave\n' + ''.join('%.4f %.4f\n' % v for v in zip(F, y)),
                             encoding='utf-8')
                paths.append(str(p))
            run = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'pipeline.py'), *extra,
                                  '--capture', 'mmm', '--target', 'default', '--dsp-rate', '96000',
                                  '--positions', *paths], text=True, capture_output=True, cwd=d)
            self.assertEqual(0, run.returncode, run.stderr)
            return json.loads(run.stdout)

    def test_propose_gives_the_same_bands(self):
        shape = 80 + TARGET + t.cascade_db(F, [(955, 3, 6), (4225, 3, 5)])
        a, b = (self.cli(self.runs(shape, lift), 'propose', '--max-bands', '3') for lift in (0.0, 3.7))
        x, y = a['proposal']['bands'], b['proposal']['bands']
        self.assertEqual(len(x), 2)
        self.assertEqual(len(x), len(y))
        for p, q in zip(x, y):
            self.assertAlmostEqual(p['f_hz'] / q['f_hz'], 1.0, delta=0.01)
            self.assertAlmostEqual(p['gain_db'], q['gain_db'], delta=0.25)
        self.assertTrue([n for n in b['notes'] if 'apart' in n])

    def test_refine_gives_the_same_edits(self):
        import afpx
        from tests.test_mmm_capability import _channel
        bank = [(500.0, 2.0, -6.0)]
        shape = 80 + TARGET + t.cascade_db(F, [(1000, 2, 5)] + bank)
        with tempfile.TemporaryDirectory() as d:
            tune = Path(d) / 't.afpx'
            afpx._encode_unchecked('<ATF>' + _channel(bank) + '</ATF>', str(tune))
            a, b = (self.cli(self.runs(shape, lift), 'refine', '--afpx', str(tune), '--channels', '0')
                    for lift in (0.0, 3.7))
        self.assertTrue(a['edits'])
        self.assertEqual([e['action'] for e in a['edits']], [e['action'] for e in b['edits']])
        for p, q in zip(a['edits'], b['edits']):
            if p['new']:
                self.assertAlmostEqual(p['new'][0] / q['new'][0], 1.0, delta=0.01)
                self.assertAlmostEqual(p['new'][2], q['new'][2], delta=0.25)


class CutsOnlySearch(unittest.TestCase):
    F = measure.common_grid(100.0, 4000.0, 24)
    KW = dict(n_bands_max=4, lens='resolution', fit_smoothed=True, local_cut_gate_db=1.0)

    def fits(self, bells, **kw):
        y = t.cascade_db(self.F, bells)
        ys = [y, y + 0.2 * np.sin(np.log2(self.F) * 7)]
        kw = dict(self.KW, **kw)
        one, _r = t.fit_peq(self.F, y, (110.0, 3500.0), cut_seed_retry=True, **kw)
        two, report = t.fit_peq_robust(self.F, ys, (110.0, 3500.0), **kw)
        return one, two, report

    def test_a_refused_boost_does_not_come_back_through_a_cut_seed(self):
        one, two, report = self.fits([(447, 8, -4), (700, 2, 3), (180, 2, 2)])
        self.assertTrue(report['boost_rejections'])
        for bands in (one, two):
            self.assertFalse([b for b in bands if b[2] > 0], bands)
            self.assertTrue([b for b in bands if 600 < b[0] < 800], bands)

    def test_boosts_are_kept_no_narrower_than_the_cap(self):
        bells = [(447, 4, -9), (700, 2, 2), (180, 2, 2)]
        one, two, _r = self.fits(bells)
        self.assertGreater(max(q for _f, q, g in one + two if g > 0), 3.0)
        one, two, _r = self.fits(bells, boost_q_max=3.0)
        self.assertTrue([b for b in one + two if b[2] > 0])
        self.assertLessEqual(max(q for _f, q, g in one + two if g > 0), 3.0)

    def test_a_refused_boost_gets_one_more_look_only_when_asked(self):
        # The dip fails the gates while the three peaks are still there and would pass after them.
        f, band = measure.common_grid(40.0, 18000.0, 24), (60.0, 16000.0)
        y = t.cascade_db(f, [(120, 0.6, 8), (630, 3, 8), (9000, 1.0, 7), (2400, 8, -9)])
        y = y - np.median(y[(f > 300) & (f < 3000)])
        kw = dict(n_bands_max=6, lens='resolution', fit_smoothed=True, local_cut_gate_db=1.0, boost_q_max=3.0)
        for retry in (False, True):
            one, _r = t.fit_peq(f, y, band, cut_seed_retry=True, boost_retry=retry, **kw)
            two, report = t.fit_peq_robust(f, [y, y + 0.2 * np.sin(np.log2(f) * 7)], band, boost_retry=retry, **kw)
            self.assertTrue(report['boost_rejections'])
            for bands in (one, two):
                near = [b for b in bands if b[2] > 0 and 2200 < b[0] < 2600]
                self.assertEqual(bool(near), retry, bands)
                # the cuts found before the second look are still cuts
                for centre in (120, 630, 9000):
                    self.assertTrue([b for b in bands if b[2] < -4 and abs(np.log2(b[0] / centre)) < 0.2], bands)


class ImageCutBetweenTwoLouderRegions(unittest.TestCase):
    F = measure.common_grid(100.0, 10000.0, 48)

    def match(self, right_extra):
        shared = 80 + t.peaking_db(self.F, 943, 2, 7)
        left = shared + t.cascade_db(self.F, [(806, 4, 5.5), (1076, 4, 5.5)])
        return t.lr_image_cuts(self.F, left, shared + t.cascade_db(self.F, right_extra))

    def test_the_cut_says_so_and_the_other_side_is_not_blamed(self):
        r = self.match([(943, 2, 1.5), (943, 4, 2.75)])
        cut = [c for c in r['cuts'] if 900 < c['f_hz'] < 990][0]
        self.assertEqual(cut['side'], 'left')
        self.assertLess(cut['mismatch_there_db'][0], 1.0)
        self.assertLessEqual(cut['mismatch_there_db'][1], -1.5)
        self.assertIn('already matched', cut['caution'])
        self.assertIn('right side', cut['caution'])
        made = [u for u in r['unresolved_regions'] if u['louder_side'] == 'right']
        self.assertEqual([u['cause'] for u in made], ['made_by_cut'])
        self.assertIn('do not cut the right side', made[0]['advice'])

    def test_an_ordinary_cut_carries_no_caution(self):
        left = 80 + t.peaking_db(self.F, 943, 2, 5)
        r = t.lr_image_cuts(self.F, left, np.full(len(self.F), 80.0))
        self.assertTrue(r['cuts'])
        self.assertFalse([c for c in r['cuts'] if 'caution' in c])
        self.assertNotIn('made_by_cut', {u['cause'] for u in r['unresolved_regions']})


if __name__ == '__main__':
    unittest.main()
