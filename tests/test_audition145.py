"""Known-answer headphone preview and blind reveal."""
from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import unittest
import sys
import numpy as np
from scipy import signal
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import audition
import pipeline
import frames


class Preview(unittest.TestCase):
    def test_shelf_ratio_and_peak(self):
        rng = np.random.default_rng(9)
        x = rng.normal(size=(48000,1))
        a,b,trim = audition.preview(x*.01,48000,96000,[([],[])])
        np.testing.assert_allclose(a,b,atol=1e-9)
        self.assertAlmostEqual(trim,0,places=6)
        a,b,trim = audition.preview(x,48000,96000,[([],[('low_shelf',120,.7,4)])])
        self.assertGreater(trim,0)
        for v in (a,b):
            self.assertLess(np.max(abs(signal.resample_poly(v,4,1,axis=0))),10**(-1/20))
        freq = np.fft.rfftfreq(len(x),1/48000)
        ratio = 20*np.log10(abs(np.fft.rfft(b[:,0])/np.fft.rfft(a[:,0]))) + trim
        self.assertAlmostEqual(np.median(ratio[(freq>10)&(freq<40)]),4,delta=.15)
        self.assertAlmostEqual(np.median(ratio[freq>10000]),0,delta=.05)

    def test_selected_sweep_limits_only_withhold(self):
        import audible
        from unittest.mock import patch
        f=np.array([100.,200.,300.,500.])
        r=dict(distortion=dict(status='measured',bands=[dict(centre_hz=200,hold_boost=True)]),
               field=dict(features=[dict(hz=300,advice='block_boost')]))
        with patch('driver_stress.inspect',return_value=r):
            np.testing.assert_array_equal(audible.load_limits('x.mdat::#1',f)[0],[3,0,0,3])
            r['distortion']['status']='noise_limited'
            with self.assertRaises(ValueError):
                audible.load_limits('x.mdat::#1',f)

    def test_reveal_and_exclusive_files(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            frames.write_wav(p/'test.wav',np.random.default_rng(1).normal(0,.05,(24000,2)),48000)
            (p/'eq.json').write_text(json.dumps(dict(dsp_rate_hz=48000,filters=[[100,2,-2]])))
            args=SimpleNamespace(audio=p/'test.wav',dsp_rate=48000,report=p/'eq.json',
                before_afpx=None,after_afpx=None,channels=None,out_dir=p/'blind')
            audition.command(args)
            with self.assertRaises(FileExistsError):
                audition.command(args)
            result = pipeline.ab_result(SimpleNamespace(key=p/'blind/audition_key.json',
                                                        choices=['X']*8,note='test'))
            self.assertEqual(set(result['reveal'].values()),{'A','B'})
            self.assertEqual(result['preferred'],result['reveal']['X'])
