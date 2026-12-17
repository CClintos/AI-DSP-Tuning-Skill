"""Hardware inspection and rear-fill known answers."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import hardware_inspect
import rear_fill
import signals


class HardwareTests(unittest.TestCase):
    def test_raw_tags_and_unassigned_volume(self):
        xml = ('<ATF><OC MT="0"><Fil T="20" I="1" F="90" G="0" Q="1"/>'
               '<Vol L="1"/></OC><Vol L="0.5"/><Route><R G0="0.5" G1="-0.5"/>'
               '</Route><DBE/></ATF>')
        a = hardware_inspect.inventory(xml)
        self.assertEqual(a['channels'][0]['mt_raw'],'0')
        self.assertEqual(a['channels'][0]['apf'][0]['i_raw'],'1')
        self.assertTrue(a['routes'][0]['opposed_weights'])
        self.assertEqual(a['effect_markers'],['DBE'])
        self.assertEqual(a['linear_path'],'unknown')
        self.assertFalse(a['writes_enabled'])
        self.assertEqual([v['oc_index'] for v in a['volume_evidence']],[0,None])
        self.assertAlmostEqual(a['volume_evidence'][1]['db'],-6.02059991)
        with self.assertRaises(ValueError):
            hardware_inspect.inventory(xml.replace('G0="0.5"','G0="nan"'))

    def test_anti_phase(self):
        x,_ = signals.make('anti-phase',seconds=.2,fft=4096,lead_in_s=0)
        np.testing.assert_array_equal(x[:,0],-x[:,1])
        np.testing.assert_array_equal(x[:4096],x[4096:8192])
        y = abs(np.fft.rfft(x[:4096,0]))
        self.assertAlmostEqual(y[10]/y[40],2)

    def test_screen(self):
        f = np.geomspace(80,9000,500)
        front = np.full_like(f,80)
        rear = np.where((f>250)&(f<3500),70,50)
        s = rear_fill.screen(f,front,rear,True,9)
        self.assertFalse(s['possible_leakage'])
        self.assertEqual(s['trial_delay_delta_ms'],11)
        self.assertEqual([t['trim_delta_db'] for t in s['attenuation_trials']],[-2,-5])
        s = rear_fill.screen(f,front,front,False,None)
        self.assertTrue(s['possible_leakage'])
        self.assertIsNone(s['delay_in_range'])
        self.assertIsNone(s['rear_minus_front_db'])
        self.assertEqual(s['attenuation_trials'],[])

    def test_delay(self):
        h = dict(rew=dict(format=dict(timing_reference='loopback')),timing_reference=True)
        def item(d):
            ir = dict(samples=np.eye(1,1200,d*48)[0],sample_rate_hz=48000,start_time_s=0)
            return dict(sweep=dict(ir=ir,delay_ms=d,timing_reference_used=True))
        paths = ['a.mdat::#1','a.mdat::#2']
        with patch('mdat.select',side_effect=[item(2),item(22)]):
            self.assertEqual(rear_fill.arrival(paths,[h,h]),20)
        h['rew']['format']['timing_reference']='acoustic'
        self.assertIsNone(rear_fill.arrival(paths,[h,h]))
