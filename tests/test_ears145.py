"""Known ear matrix, clock and sweep order."""
import sys
from pathlib import Path
import unittest
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import binaural
import planner
import measure


class EarEvidence(unittest.TestCase):
    def test_coherent_centre(self):
        f=measure.common_grid(200,10000,192)
        flat=np.ones_like(f)
        right=.5*np.exp(-2j*np.pi*f*.00025)
        matrix=[flat,right,.5*flat,.5*right]
        timed=binaural.centre(f,matrix,True)
        self.assertAlmostEqual(timed[0]['ild_db'],6.02,places=2)
        self.assertAlmostEqual(timed[0]['itd_us'],250,delta=1)
        self.assertIsNone(timed[-1]['itd_us'])
        self.assertTrue(all(b['itd_us'] is None for b in binaural.centre(f,matrix,False)))
        with self.assertRaises(ValueError):
            binaural.centre(f,[flat,right,-flat,-right],True)

    def test_correlation_and_no_late_energy(self):
        x=np.zeros((4,24000))
        x[:,100]=1
        base=binaural.correlations(x,48000)
        self.assertAlmostEqual(base[4]['early'],1)
        self.assertIsNone(base[4]['late'])
        x[0,129]=1.7
        reflected=binaural.correlations(x,48000)
        self.assertLess(reflected[4]['early'],.98)
        self.assertEqual(binaural.correlations(x[:,:500],48000),[])

    def test_plan(self):
        rows=planner.plan(['binaural'])['captures']
        self.assertEqual([r['name'] for r in rows],['Ear LL','Ear RL','Ear LR','Ear RR'])
        self.assertTrue(all(r['kind']=='sweep' for r in rows))
    def test_moving_reference_and_early_energy(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        f=measure.common_grid(200,10000,192)
        raw=np.zeros((4,24000))
        raw[:,100]=1
        raw[0,129]=.65
        fmt=dict(level_dbfs=-12,timing_reference='acoustic')
        header=dict(unsmoothed=True,timing_reference=True,rew=dict(format=fmt),lines=[])
        data=dict(phase_support=f>0,complex=np.ones_like(f),header=header)
        args=SimpleNamespace(captures=['LL','LR','RL','RR'],shared_clock=True)
        with patch('stereo_pan.distinct'),patch('measure.load_complex',return_value=data),patch(
                'binaural.aligned_impulses',return_value=(raw,48000)):
            self.assertFalse(binaural.command(args)['cross_ear_time'])
            fmt['timing_reference']='loopback'
            r=binaural.command(args)
            self.assertTrue(r['cross_ear_time'])
            self.assertGreater(r['early_energy']['left_near_minus_far_db'],0)
