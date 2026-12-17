"""Digital response guards must follow the supplied DSP rate."""
import unittest
import sys
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import pipeline
import audible
import tunelib as t


class RateTests(unittest.TestCase):
    def test_cuts_and_exposed_boost(self):
        for hz,limit in ((100,15),(500,12),(2500,10)):
            f=np.array([float(hz)])
            row=dict(f_hz=hz,q=3,gain_db=-limit*.6)
            bounded=pipeline.bound_proposal_cuts(f,[(hz,3,-limit*.6)]*2,48000)
            self.assertAlmostEqual(sum(b[2] for b in bounded),-limit,delta=.25)
            self.assertFalse(pipeline.proposal_exceeds_limits(f,[row],48000,None))
            self.assertTrue(pipeline.proposal_exceeds_limits(f,[row,row],48000,None))
            self.assertTrue(pipeline.proposal_exceeds_limits(
                f,[dict(row,gain_db=1)],48000,np.zeros(1)))

    def test_bounded_refit(self):
        f = np.geomspace(20.,20000.,960)
        peak = t.peaking_db(f,2400,1.8,9.,fs=48000)
        result = pipeline.refit_bounded_cuts(f,[(2400,2.,-10.)],peak,
                                                (60,16000),f>0,48000)
        self.assertEqual(result,[(2400,1.8,-9.)])

    def test_ceiling_at_48k(self):
        f=np.array([18000.])
        bell=(14000,1,3)
        mid=(t.peaking_db(f,*bell,fs=48000)+t.peaking_db(f,*bell,fs=96000))/2
        for fs,want in [(48000,[bell]),(96000,[])]:
            self.assertEqual(audible.enforce_ceiling(f,[bell],mid,fs=fs)[0],want)
            self.assertEqual(t.limit_stacked_boosts(f,[bell],cap_db=mid[0],slack_db=0,
                                                   band=(15000,19000),fs=fs)[0],want)

    def test_voicing_matches_digital_filters(self):
        f=np.geomspace(20,20000,300)
        expected=(t.low_shelf_db(f,120,.7,2,48000)+t.peaking_db(f,2200,.7,-1,48000)
                  +t.high_shelf_db(f,6000,.7,3,48000))
        np.testing.assert_allclose(t.voice_target(f,f*0,bass_shelf_db=2,presence_db=-1,
                                                 air_db=3,fs=48000),expected)
