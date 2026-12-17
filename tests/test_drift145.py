"""Known answers for image movement and differential EQ."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import pipeline
import stereo_refine as sr


class Drift(unittest.TestCase):
    def test_consistent_cues(self):
        def position(p, time):
            return dict(bands=[dict(f_lo=300,f_hi=600,pull=p,ild_db=p*16,time_cue_used=time)])
        a,b = position(.15,True),position(-.2,True)
        self.assertEqual(pipeline.stage_drift([a,b])['level_drift'][0]['range_db'],5.6)
        self.assertEqual(pipeline.stage_drift([a,b])['max_change'],.35)
        self.assertEqual(pipeline.stage_drift([a,b,position(.5,False)])['status'],'missing_evidence')

    def test_relative_change(self):
        cut = [(800.,6.,-15.)]
        flat = [[],[]]
        self.assertEqual(sr.phase_change(flat,flat,None)['status'],'missing_evidence')
        for old,new in ((flat,[cut,cut]),([cut,[]],[cut,[]])):
            self.assertAlmostEqual(sr.phase_change(old,new,48000)['max_lr_phase_twist_deg'],0)
        risk = sr.phase_change(flat,[cut+cut,[]],48000)
        self.assertGreater(risk['max_lr_phase_twist_deg'],45)
        self.assertGreater(risk['interaural_gd_us'],500)
        self.assertEqual(risk['status'],'hold_for_review')
