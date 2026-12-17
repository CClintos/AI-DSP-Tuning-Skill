"""Phase trial search and hard holds."""
import sys
import unittest
from pathlib import Path
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import lr_phase as lr


class PhaseTrialTests(unittest.TestCase):
    def setUp(self):
        self.f = np.geomspace(250.,500.,97)
        self.l = np.ones(97,complex)
        self.r = self.l*np.exp(2j*np.pi/3)

    def test_opposing_pair_and_group_delay(self):
        row = lr.search(self.f,self.l,self.r,48000)
        self.assertGreater(row['gd_rejections'],0)
        self.assertEqual(row['trial']['kind'],'apf1')
        self.assertGreater(row['trial']['sum_gain_db'],4)
        self.assertLess(row['trial']['after']['mean_abs_deg'],20)
        self.assertLess(row['trial']['peak_lr_gd_ms'],.5)
        self.assertTrue(row['trial']['delay_warning'])
        self.assertEqual(row['plan_edits'],[])
        self.assertEqual(row['status'],'hold_for_review')

    def test_no_slots_direct_conflict_and_polarity(self):
        c = [dict(free_middle_slots=0)]*2
        self.assertIsNone(lr.search(self.f,self.l,self.r,48000,c)['trial'])
        self.assertEqual(lr.search(self.f,self.l,-self.l,48000,c)['trial']['kind'],'polarity')
        d = (self.f,self.l,self.l)
        self.assertIsNone(lr.search(self.f,self.l,self.r,48000,direct=d)['trial'])
        c = [dict(fine_phase_available=True,phase_deg=0,phase_reference_hz=300,free_middle_slots=0)]*2
        self.assertEqual(lr.search(self.f,self.l,self.r,48000,c)['trial']['kind'],'channel_phase')

    def test_missing_timing_and_rate(self):
        with self.assertRaises(ValueError):
            lr.search(self.f,self.l,self.r,float('nan'))
        h = dict(rew=dict(format=dict(kind='sweep')),timing_reference=None,unsmoothed=True)
        with self.assertRaises(ValueError):
            lr._timing(dict(header=h))
        h.update(timing_reference=True, lines=[])
        fmt = h['rew']['format']
        fmt['timing_reference'] = 'loopback'
        with self.assertRaisesRegex(ValueError, 'missing sweep level'):
            lr._timing(dict(header=h))
        fmt['level_dbfs'] = -12.
        self.assertEqual(lr._timing(dict(header=h)), ('loopback',None,-12.))
