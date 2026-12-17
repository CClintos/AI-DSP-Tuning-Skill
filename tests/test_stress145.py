"""Synthetic driver evidence and comb conventions."""
from pathlib import Path
import sys
import unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import direct_field
import driver_stress


class StressTests(unittest.TestCase):
    def test_rattle_and_floor(self):
        f = np.arange(10.,2500.)
        h7 = np.full_like(f,45.)
        h7[f==112] = 58
        noise = np.full_like(f,33.)
        h = {'fundamental':f*0+90, 7:h7, 3:f*0+42}
        data = dict(noise_floor=(f,noise),harmonics=h)
        report = driver_stress.distortion_profile(data)
        self.assertEqual([r['excitation_hz'] for r in report['buzz_candidates']], [112])
        self.assertTrue(all(3 not in row['orders'] for row in report['bands']))
        top = max(report['bands'],key=lambda b:b['strain_index'])
        self.assertTrue(top['hold_boost'])
        self.assertAlmostEqual(top['strain_index'],200*10**(-32/20))
        noise[:] = 60
        self.assertEqual(driver_stress.distortion_profile(data)['status'],'noise_limited')
        self.assertEqual(driver_stress.distortion_profile({})['status'],'missing_evidence')

    def test_delayed_echo_and_inverted_comb(self):
        x = np.zeros(48000)
        x[500] = 1
        x[538] = .63
        report = direct_field.inspect(x,48000)
        self.assertEqual(report['arrival_index'],500)
        self.assertTrue(any(r['advice']=='block_boost' and abs(r['hz']-1895)<80
                            for r in report['features']))
        a = report['bands'][0]['arrivals']
        self.assertEqual(direct_field.comb_paths(1263,a)[0]['possible_polarity'],'inverted')
        self.assertEqual(direct_field.comb_paths(632,a)[0]['possible_polarity'],'same')
        self.assertGreater(report['bands'][0]['c10_db'],report['bands'][0]['c5_db'])
        self.assertEqual(direct_field.classify(2,0,3,[]),'direct_driver_peak')
        self.assertEqual(direct_field.classify(0,2,3,[]),'early_reflection_peak')
        self.assertEqual(direct_field.inspect(x*0,48000)['status'],'missing_evidence')
