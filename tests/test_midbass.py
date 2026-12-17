"""Synthetic archive review tests. No private captures required."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import audible_study
import midbass as mb


class MidbassTests(unittest.TestCase):
    f = np.geomspace(30,400,1000)
    bands = [[135,165],[175,205],[215,250]]
    a = np.exp(-2j*np.pi*f*.006)

    def check_ratio(self, r):
        return mb.diagnose(self.f,self.a,self.a*r,[40,260])

    def test_hp_and_lp_both_directions(self):
        for kind in ['hp','lp']:
            for old,new in [(58,82),(194,157)]:
                check = self.check_ratio(mb.lr24(self.f,new,kind)/mb.lr24(self.f,old,kind))
                self.assertEqual(check['status'],'likely_lr24_change')
                fit, = [x for x in check['fits'] if x['passed']]
                self.assertEqual(kind,fit['kind'])
                self.assertAlmostEqual(fit['solo_hz'],old,places=3)
                self.assertAlmostEqual(fit['pair_hz'],new,places=3)

    def test_no_change_or_other_changes(self):
        self.assertEqual(self.check_ratio(1)['status'],'consistent')
        for ratio in [1.2,-1,np.exp(2j*np.pi*self.f*.0008),mb.bell(self.f,70,2,-3)]:
            self.assertEqual(self.check_ratio(ratio)['status'],'unresolved')

    def test_cannot_match_magnitude_alone(self):
        ratio = mb.lr24(self.f,65,'hp')/mb.lr24(self.f,55,'hp')
        self.assertEqual(self.check_ratio(abs(ratio))['status'],'unresolved')

    def test_weak_sum_or_narrow_band(self):
        for a,span in [(self.a,[90,110]),(0*self.a,[45,190])]:
            self.assertEqual(mb.diagnose(self.f,a,self.a,span)['status'],'insufficient_support')

    def test_trials_are_independent(self):
        masks = [mb.mask(self.f,b) for b in self.bands]
        result = mb.trials(self.f,dict(x=self.a,y=self.a),masks,
                           dict(bells=[[190,4,2]],lr24=[['x','hp',185,185]]))
        common,x,y,same = result['trials']
        self.assertGreater(common['depth_reduction_db'],x['depth_reduction_db'])
        self.assertEqual(x['band_delta_db'],y['band_delta_db'])
        np.testing.assert_allclose(same['band_delta_db'],0,atol=1e-8)

    def test_mmm_no_phase(self):
        with tempfile.TemporaryDirectory() as folder:
            stages = dict(raw='a.txt',xo='b.txt',eq='c.txt')
            for fn in stages.values():
                np.savetxt(Path(folder)/fn,np.c_[self.f,75+mb.db(mb.bell(self.f,190,4,-6))])
            spec = dict(bands=self.bands, stages=stages, sums=['c.txt'], bells=[[190,5,1.5]])
            row = audible_study.study(dict(version=1,midbass=spec),folder)['evidence']['midbass']
            self.assertTrue(row['persistent'])
            self.assertFalse(row['boost_clearance'])
            self.assertNotIn('ideal_phase_ceiling_db',row)
            self.assertEqual(len(row['sums'][0]['common']),1)
            json.dumps(row,allow_nan=False)

    def test_confirm_chain(self):
        with self.assertRaises(ValueError):
            mb.review(dict(bands=self.bands,groups={'x':['a']}),'.')

    def test_shallow_repeat_holds_the_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            for name,gain in [('a',-6),('b',0)]:
                np.savetxt(Path(folder)/(name+'.txt'),np.c_[self.f,70+mb.db(mb.bell(self.f,190,4,gain))])
            spec = dict(bands=self.bands,sums=['a.txt','b.txt'],bells=[[190,5,2]])
            row = mb.review(spec,folder)['across_sums'][0]
            self.assertIn('shallow_baseline',row['hold_reasons'])
            self.assertIn('overshoot',row['hold_reasons'])
            self.assertLess(row['worst_local_rms_reduction_db'],0)
            spec['sums']=['a.txt','./a.txt']
            with self.assertRaises(ValueError):
                mb.review(spec,folder)

    def test_shoulder_loss_is_not_a_win(self):
        masks=[mb.mask(self.f,b) for b in self.bands]
        row=mb.trials(self.f,dict(a=self.a,b=self.a*.5),masks,dict(invert=['b']))
        self.assertIn('lost_output',row['trials'][0]['hold_reasons'])

    def test_reject_bad_bands(self):
        with self.assertRaises(ValueError):
            mb.review(dict(bands=[[100,190],[180,210],[225,245]]),'.')

    def test_reject_rta(self):
        with patch.object(mb.mdat,'select',return_value=dict(sweep=None)):
            with self.assertRaises(ValueError):
                mb.impulse('a.mdat::#1',self.f,self.bands)

    def test_impulse_time_origin_and_delay(self):
        ir=dict(samples=np.r_[np.zeros(200),1.,np.zeros(15799)],sample_rate_hz=8000,start_time_s=-.02)
        item=dict(sweep=dict(ir=ir,timing_reference_used=True),valid_range_hz=[20,2000],
                  source='same',output='same',format='same',level_adjusted=None)
        with patch.object(mb.mdat,'select',return_value=item):
            z,review,_ = mb.impulse('a.mdat::#1',self.f,self.bands)
        np.testing.assert_allclose(z,np.exp(-2j*np.pi*self.f*.005),atol=.0001)
        self.assertFalse(review['caution'])
        np.testing.assert_allclose(review['excess_ms'],5)

    def test_mixed_pair_blocks_trials_and_duplicate_refused(self):
        def load(path,f,bands):
            return np.ones_like(f),dict(caution=False),('same',)
        def select(path):
            return dict(index=path,file='test.mdat')
        spec = dict(bands=self.bands,groups=dict(mb=['a','b']),shared_time_and_gain=True,
                    pair=dict(group='mb',capture='c',band=[50,130]))
        with patch.object(mb,'impulse',side_effect=load),patch.object(mb.mdat,'select',side_effect=select):
            row=mb.review(spec,'.')
            self.assertEqual(row['status'],'hold_mixed_captures')
            self.assertNotIn('model',row)
            del spec['pair']
            self.assertAlmostEqual(mb.review(spec,'.')['ideal_phase_ceiling_db'],0)
            spec['groups']['mb']=['a','a']
            with self.assertRaises(ValueError):
                mb.review(spec,'.')
