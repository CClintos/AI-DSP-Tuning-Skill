"""Peak estimates, incomplete chains, and mechanical bounds."""
from pathlib import Path
import tempfile
import unittest
from tests.test_mmm_capability import _channel
import budget


class PeakScreen(unittest.TestCase):
    def test_lr24_cut_and_phase_overshoot(self):
        ch = _channel([(500,1,-3)]).replace('ON="1"','ON="1" HPi="31" LPi="30"')
        ch = ch.replace('<Fil T="1" F="200.00"','<Fil T="20" F="80"')
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'route.json'
            path.write_text('{"0":[1]}')
            def run(channel):
                return budget.routing_model(path,'<ATF>'+channel+'</ATF>',48000)()[0]
            row = run(ch)
            self.assertLess(row['full_chain_sine_peak_dbfs'],0)
            self.assertGreater(row['transient_peak_dbfs'],1.5)
            self.assertGreaterEqual(row['transient_peak_dbfs'],row['sample_peak_dbfs']-1e-9)
            self.assertTrue(row['possible_overload'])
            self.assertEqual(run(ch.replace('HPi="31"','HPi="5"'))['transient_status'],'unknown')
            self.assertEqual(run(ch.replace('<Fil T="15"','<Fil T="9"'))['transient_status'],'unknown')
            path.write_text('{"0":[0.25,-0.25]}')
            quieter = run(ch)
            self.assertAlmostEqual(row['transient_peak_dbfs']-quieter['transient_peak_dbfs'],6.0206,places=4)
            self.assertFalse(quieter['possible_overload'])

    def test_excursion_does_not_increase_budget(self):
        g = dict(name='midbass',distances_m=[1,1],sensitivity_db_1w=88,amp_w=100,rated_w=60)
        def run():
            return budget.peak_budget(dict(groups=[g]))['groups'][0]
        before = run()
        g['excursion'] = dict(sd_cm2=140,xmax_mm=5,fs_hz=75,hpf_hz=80,slope_db_oct=24,
                              family='LR',dsp_rate_hz=48000)
        result = run()
        self.assertEqual(before['ceiling_at_seat_db'],result['ceiling_at_seat_db'])
        self.assertAlmostEqual(result['coherent_bass_upper_bonus_db'],3.01,places=2)
        advice = result['excursion']
        self.assertTrue(advice['hpf_check']['excursion_risk'])
        self.assertLess(advice['alternatives'][0]['peak_demand_change_db'],0)
        spl = advice['xmax_spl_1m_db']
        self.assertAlmostEqual(spl[3]-spl[0],12.04,places=1)
        g['excursion'].pop('dsp_rate_hz')
        with self.assertRaises(ValueError):
            run()

    def test_tune_requires_confirmed_rate(self):
        import pipeline
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'drivers.json'
            path.write_text('{}')
            for rate in [None, 0, float('nan'), 32000]:
                with self.assertRaisesRegex(ValueError, 'confirmed --dsp-rate'):
                    pipeline.peak_budget_cmd(Namespace(drivers=path, afpx='test.afpx', dsp_rate=rate))
