"""1.40 regressions. Synthetic and local, no customer files required."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
import tempfile

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import articulation
import corpus
import judging
import measure
import mmm
import stereo_pan


class EvidenceTests(unittest.TestCase):
    f = measure.common_grid(20,20000,96)

    def test_retry_inside_bank_limit(self):
        f = self.f
        dev = -judging.tunelib.cascade_db(f, [(1000,1,5)], fs=96000)
        def candidate(*args, **kwargs):
            ceiling = kwargs.get('boost_ceiling_db')
            if ceiling is not None:
                np.testing.assert_allclose(ceiling,3.)
            return dict(bank=[(1000,1,5 if ceiling is None else 2)], edits=[1])
        with patch.object(judging.tunelib,'refine_bank',side_effect=candidate):
            fit = judging.select_refinement(f,[dev],[],(20,16000),judge_mask=f>0,
                                            finalist_score=lambda x:0,fs=96000)
        self.assertEqual(fit['selection']['winner'],'limited')
        self.assertLess(fit['selection']['comparisons'][-1]['peak_bank_db'],3.)

    def test_level_invariant_and_does_not_call_trim_tone(self):
        f = self.f
        d = 3*np.sin(2*np.pi*np.log2(f/25))
        self.assertEqual(judging.shape_score(f,d,f>0),judging.shape_score(f,d-.83,f>0))
        report = judging.scorecard(f,0*f+4,0*f+2,f>0)
        self.assertEqual(report['verdict'],'tie')
        self.assertEqual(report['shape_review']['common_shift_db'],-2)

    def test_conflict_and_eligibility(self):
        f = self.f
        d = np.sin(np.log2(f)*2)*3
        self.assertEqual(judging.repeat_review(f,[d,-d],-d,f>0)['status'],'conflict')
        self.assertIsNone(judging.refinement_rank(f,[d,-d],f>0,lambda x:1.)(-d))

    def test_covariance_encloses_truth(self):
        rng = np.random.default_rng(140)
        for _ in range(1000):
            p,d,u = rng.normal(size=(3,5))+1j*rng.normal(size=(3,5))
            h,k = rng.normal(size=2)+1j*rng.normal(size=2)
            def dot(x,y):
                return np.vdot(x,y).real
            lo,hi = stereo_pan.covariance_interval(dot(p,p),dot(d,d),dot(u,u),dot(p,d),dot(p,u),h,k)
            self.assertLessEqual(lo,np.linalg.norm(u+h*p+k*d))
            self.assertGreaterEqual(hi,np.linalg.norm(u+h*p+k*d))

    def test_covariance_infeasible(self):
        with self.assertRaises(ValueError):
            stereo_pan.covariance_interval(1,1,1,2,0,1,.1)

    def test_cancellation_cannot_win(self):
        f = self.f
        p = np.ones_like(f)
        rows,_ = mmm.alignment_table(f,p,p,p+0j,(60,100),f>0,mmm._db(4*p),
                   np.arange(-6,6,.1),target_db=-6*p)
        self.assertGreater(max(r['target_improvement_db'] for r in rows),5)
        self.assertEqual(mmm.timing_choices(rows,.6)[0]['delay_ms'],0.)
        self.assertFalse(mmm.timing_choices(rows,.6)[0]['invert'])

    def test_target_aware_local_loss(self):
        f = self.f
        p = np.ones_like(f)
        c = .75*np.exp(2j*np.pi*(f-90)*.005)
        target = mmm._db(mmm.predict_power(f,p,p,c,-1,False))
        rows,_ = mmm.alignment_table(f,p,p,c,(50,125),f>0,mmm._db(2*p+2*c.real),
                                     [-1,0],try_invert=False,target_db=target)
        best = mmm.timing_choices(rows,.6)[0]
        self.assertEqual(best['delay_ms'],-1)
        self.assertLess(best['worst_window_db'],-.6)
        self.assertGreaterEqual(best['worst_target_window_db'],-1e-6)

    def test_target_coverage(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'target.txt'
            path.write_text('300 0\n4000 0\n')
            with self.assertRaisesRegex(ValueError,'cover'):
                measure.load_target(str(path),self.f,required_band=(60,100))

    def test_capture_check(self):
        a = dict(unsmoothed=True,rew=dict(format={'window':'Hann'}),lines=[])
        with self.assertRaisesRegex(ValueError,'window'):
            measure.matched_power_headers([a,dict(a,rew=dict(format={'window':'Rect'}))])
        with self.assertRaisesRegex(ValueError,'averaging'):
            measure.matched_power_headers([dict(a,lines=['Averaging: dB'])])

    def test_ir_window_sensitivity(self):
        x = np.zeros(2048)
        x[100] = 1
        a = articulation.early_spectrum(x,48000,[500,4000])
        self.assertEqual(max(a['window_spread_db']),0)
        x[292] = .7
        b = articulation.early_spectrum(x,48000,[500,4000])
        self.assertGreater(max(b['window_spread_db']),.1)

    def test_sham_guess_preserves_track_votes(self):
        vote = dict(blinded=True,level_matched=True,track='A',preferred='after')
        trials = [vote,dict(vote,track='B'),dict(vote,sham=True,confident=False)]
        result = corpus.listening_result(dict(blind_trials=trials+[dict(vote,sham=True,preferred='tie')]*3))
        self.assertEqual(result['preferred'],'after')
        self.assertEqual(result['control'],'caution')
        self.assertEqual(result['confident_sham_choices'],0)
