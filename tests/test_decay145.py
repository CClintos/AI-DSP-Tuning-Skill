"""Known-answer checks for bass decay and noise-qualified sub data."""
import unittest
from unittest.mock import patch

import numpy as np
from tests import test_finish as examples
import decay
import finish


class DecayEvidence(examples._Tmp):
    def test_modal_decay_and_analytic_envelope(self):
        fs = 48000
        t = np.arange(2*fs)/fs
        x = (np.sin(2*np.pi*63*t) * 10**(-3*t/.70)
             + self.rng.normal(size=t.size)*10**(-3*t/.08)
             + self.rng.normal(size=t.size)*10**(-55/20))
        row = finish.decay_check(x, fs, [63])['bands'][0]
        self.assertEqual(row['verdict'], 'audible')
        self.assertAlmostEqual(row['t20_s'], .70, delta=.07)
        self.assertAlmostEqual(row['t10_s'], .70, delta=.10)
        self.assertGreater(row['edt_s'], 0)
        levels = decay.csd(x, fs, bands=[63], slices_ms=range(85,100), frac=1/3)[0]
        self.assertLess(np.ptp(levels['levels_db']), 3)
        self.assertIsNone(decay.decay_band(np.zeros(fs),fs,63)['t20_s'])

    def test_mdat_sweep_and_missing_ir(self):
        ir = dict(samples=[0,1,0],sample_rate_hz=44100,start_time_s=-.03)
        with patch('mdat.select', return_value=dict(sweep=dict(ir=ir))):
            self.assertEqual(decay._mdat_ir('a.mdat::#2')[2], -.03)
            x, fs = decay._load_any('a.mdat::Solo')
            self.assertEqual(fs,44100)
            np.testing.assert_array_equal(x,[0,1,0])
        with patch('mdat.select', return_value=dict(sweep=None)):
            with self.assertRaises(ValueError):
                decay._load_any('a.mdat::MMM')

    def test_noise_limited_and_off_centre_distortion(self):
        f = np.arange(20.,105.)
        h = {'fundamental':f*0+90, 3:f*0+42}
        h[3][32] = 65
        low = finish.sub_harmonics(f,h,noise_db=f*0+56)
        self.assertEqual(low['verdict'],'noise_limited')
        self.assertIsNone(low['worst'])
        good = finish.sub_harmonics(f,h,noise_db=f*0+55)
        self.assertEqual(good['verdict'],'over_limit')
        self.assertIn('52 Hz',good['worst'])

    def test_target_relative_ripple_and_midrange_reference(self):
        f = examples.F
        path = examples.rew_text(self.root/'sum.txt',f,80+examples._target(),'System Sum')
        sub = 90-10*np.log10(1+(f/70)**8)
        solo = examples.rew_text(self.root/'sub.txt',f,np.maximum(15,sub),'Subwoofer')
        report = self.cli('finish','--system',path,'--sub',solo)
        self.assertLess(report['tone']['nbd_db'],.02)
        stop = report['sub']['stopband']
        self.assertGreater(stop['level_relative_to_system_mid_db']-stop['level_above_rel_db'],7)
