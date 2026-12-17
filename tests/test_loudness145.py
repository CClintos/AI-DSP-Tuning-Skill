"""Known answers for advisory listening-level and road-noise models."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import loudness
import mmm
if __package__:
    from .test_capture_intelligence import GRID, rew_text
else:
    from test_capture_intelligence import GRID, rew_text


class Listening(unittest.TestCase):
    def test_spectrum_calibration_and_air(self):
        flat = np.zeros_like(GRID)
        self.assertAlmostEqual(loudness.equivalent_pink_level(GRID, flat, 64.), 64.)
        bass = flat + (GRID < 150)*12.
        self.assertLess(loudness.equivalent_pink_level(GRID, bass, 64.), 60.)
        with self.assertRaises(ValueError):
            loudness.equivalent_pink_level(GRID[:20], flat[:20], 64.)
        sparse = (GRID < 500) | (GRID > 2000)
        with self.assertRaises(ValueError):
            loudness.equivalent_pink_level(GRID[sparse], flat[sparse], 64.)
        args = SimpleNamespace(listening_db=64., reference_phon=83., max_db=6., capture=None)
        shelf = mmm.listening_level_cmd(args)['voicing_option']['optional_air_shelf']
        self.assertEqual(shelf, {'hz': 10000, 'gain_db': 1.})
        args.listening_db = 83.
        self.assertIsNone(mmm.listening_level_cmd(args)['voicing_option']['optional_air_shelf'])

    def test_programme_weight(self):
        np.testing.assert_allclose(loudness.programme_tilt([500, 1000, 4000], 'music'), [0, 0, -6])
        flat = np.zeros_like(GRID)
        change = loudness.equal_loudness_change_db
        self.assertAlmostEqual(change(GRID, flat, flat + 3, programme='music'), 3.)
        shelf = (GRID >= 6000)*3.
        self.assertLess(change(GRID, flat, shelf, programme='music'), change(GRID, flat, shelf))

    def test_excitation_direction_and_unknowns(self):
        f = np.array([80., 100., 120., 200.])
        e = loudness.excitation_pattern(f, [10., 75., 10., np.nan])
        z = loudness.bark(f)
        self.assertAlmostEqual(e[0], 75.-27*(z[1]-z[0]))
        self.assertAlmostEqual(e[2], 75.-10*(z[2]-z[1]))
        self.assertTrue(np.isnan(e[-1]))

    def test_rumble(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            music = rew_text(root / 'music.txt', GRID, np.full_like(GRID, 80.), 'System Sum')
            noise = rew_text(root / 'road.txt', GRID, np.where(
                (GRID > 55) & (GRID < 140), 75., 30.), 'Road noise ambient')
            r = mmm.road_noise_cmd(SimpleNamespace(noise=noise, music=music,
                                                  listening_offset_db=0., max_db=4.))
            lower = [b for b in r['bands'] if 150 < b['hz'] < 320]
            self.assertEqual(lower[0]['masking_loss_db'], 0.)
            self.assertGreater(lower[0]['spread_loss_proxy_db'], .5)
            self.assertLess(lower[0]['partial_loudness_fraction'], .5)
            self.assertGreater(lower[-1]['partial_loudness_fraction'], .7)
            self.assertEqual(r['parked_variant']['changes'], [])
            self.assertLessEqual(r['driving_variant']['low_shelf']['gain_db'], 4.)

    def test_brightness(self):
        live = GRID > 0
        reports = [loudness.brightness(GRID, (GRID >= 6000)*g, GRID*0, live) for g in (0., 1., 3.)]
        self.assertLess(reports[0]['sharpness_proxy'], reports[1]['sharpness_proxy'])
        self.assertLess(reports[1]['sharpness_proxy'], reports[2]['sharpness_proxy'])
        self.assertTrue(reports[-1]['check_sibilance'])
        self.assertFalse(reports[0]['check_sibilance'])
        self.assertEqual(loudness.brightness(GRID, GRID, GRID, GRID < 7000)['status'], 'missing_evidence')
