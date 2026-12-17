"""Timing ambiguity and two-window alignment checks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import align
import bassopt
import tunelib


class BassChecks(unittest.TestCase):
    def test_one_period_is_not_zero_lag(self):
        f = np.geomspace(40,200,200)
        t = .014
        flat = np.ones((3,len(f)),complex)
        late = flat*np.exp(-2j*np.pi*f*t)
        np.testing.assert_allclose(bassopt.overlap_lag(f,flat,late),[14]*3,atol=1e-9)
        report = bassopt.optimise(f,late,flat/2,flat/2,fs=48000,max_delay_ms=15,allpass=False)
        self.assertAlmostEqual(report['recommended']['settings']['sub_delay_ms'],-14,places=2)
        bounded = bassopt.optimise(f,late,flat/2,flat/2,fs=48000,max_delay_ms=0,allpass=False)
        self.assertEqual(bounded['recommended']['settings']['sub_delay_samples'],0)

    def test_phase_saves_slot_and_unilateral_delay_limit(self):
        f = np.geomspace(40,200,150)
        flat = np.ones((2,len(f)),complex)
        mids = flat*tunelib.helix_phase_rotation_H(f,90,80,48000)
        _,W = bassopt.band_matrix(f,(40,200))
        ladder = bassopt.search(f,flat,mids*.5,mids*.5,f*0,W,48000,phase_ref=80)
        phase,score = ladder['channel_phase']
        self.assertAlmostEqual(score,0,places=5)
        self.assertEqual(phase['phase_deg'],90)
        self.assertIsNone(phase['allpass'])
        self.assertGreater(bassopt.unilateral_delay_ms(500,1,48000),.5)

    def test_direct_conflict_veto_and_combined_fix(self):
        f = np.geomspace(400,4000,256)
        fs = 48000
        flat = np.ones_like(f,dtype=complex)
        lower = flat
        upper = -np.exp(2j*np.pi*f*.000125)
        pos = [dict(lower=lower,upper=upper)]*3
        cand = [(name,k) for name,k in align.default_candidates(1000,fs,joint=True)
                if k.get('invert') and k.get('delay_ms')==.125]
        self.assertEqual(len(cand),1)
        good = align.align(f,pos,1000,fs,candidates=cand)
        self.assertTrue(good['offered'])
        bad = align.align(f,pos,1000,fs,candidates=cand,direct=[dict(lower=flat,upper=flat)]*3)
        self.assertFalse(bad['offered'])
        self.assertIn('direct-window',bad['best_rejected'][0]['reasons'][0])

    def test_direct_window_preserves_start(self):
        f = np.array([1000.,2000.])
        x = np.zeros(2048)
        x[48] = 1
        with patch('decay._mdat_ir',return_value=(x,48000,-.00075)):
            z = align.direct_response('a.mdat::example',f)
        np.testing.assert_allclose(z,[-1j,-1],atol=1e-8)
