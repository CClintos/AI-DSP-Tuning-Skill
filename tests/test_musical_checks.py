"""Read-only regressions for pan bounds and musical evidence."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest

import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import articulation
import audible_study as study
import frames
import listening
import measure
import mmm
import signals
import stereo_pan as pan


class PanTests(unittest.TestCase):
    def test_fixture_endpoints_and_physical_hold(self):
        root=Path(__file__).parent/'fixtures'/'real'/'2026-07-14'
        a,b,t=[str(root/(name+'.txt')) for name in ['Front Left Mid','Front Right Mid','Both Mids']]
        report=mmm.coherence_cmd(SimpleNamespace(a=a,b=b,together=t,stereo_pair=True,floor=None,min_snr_db=10))
        self.assertGreater(report['pan']['bands_used'],5)
        for row in report['bands']:
            self.assertNotIn('_pan_power',row)
            if 'pan_db' in row:
                self.assertAlmostEqual(row['pan_db'][0],row['a_db'],delta=.06)
                self.assertAlmostEqual(row['pan_db'][4],row['b_db'],delta=.06)
                self.assertAlmostEqual(row['pan_db'][2],row['both_db']-3.0103,delta=.06)
            if 'stereo_hold' in row:
                self.assertNotIn('pan_db',row)
        json.dumps(report,allow_nan=False)

    def test_band_bounds_contain_complex_truth(self):
        f=measure.common_grid(20,20000,96)
        left=np.exp(.005j*f)
        right=.8*np.exp(.002j*f)
        paths=[left,right,left+right]
        new=[[(1000,1,-.5)],[(1250,1,-.25)]]
        after=[x*pan.bank(f,b,48000) for x,b in zip(paths,new)]
        z=pan.project(f,20*np.log10(abs(np.array(paths))), (f>700)&(f<5000),[[],[]],new,48000)
        checked=0
        for r in z['bands']:
            if 'min_delta_db' not in r: continue
            hz=1000*2**(round(3*np.log2(r['hz']/1000))/3)
            take=(f>=hz/2**(1/6))&(f<hz*2**(1/6))
            def levels(x):
                return np.mean(abs(x[0][take,None]*pan.A+x[1][take,None]*pan.B)**2,axis=0)
            change=10*np.log10(levels(after)/levels(paths))
            self.assertTrue(np.all(change>=np.array(r['min_delta_db'])-.001))
            self.assertTrue(np.all(change<=np.array(r['max_delta_db'])+.001))
            checked+=1
        self.assertGreater(checked,3)

    def test_bad_sums_hold(self):
        f=measure.common_grid(20,20000,96)
        r=pan.project(f,[f*0,f*0,f*0+7],f>0,[[],[]],[[],[]],48000)
        self.assertEqual(r['status'],'hold_for_review')


class MusicalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def wav(self,name,x):
        frames.write_wav(str(self.root/name),x,16000)

    def test_transient_and_bad_sum(self):
        d=np.zeros(9600)
        d[1200]=.2
        s=np.roll(d,64)*.5
        for name,x in [('sub',s),('front',d),('sum',d+s),('bad',d-s)]:
            self.wav(name+'.wav',x)
        p=dict(sub='sub.wav',front='front.wav',together='sum.wav',shared_time_and_gain=True)
        spec=dict(version=1,articulation=dict(positions=[p],delays_ms=[-4,4]))
        def report():
            out=study.study(spec,self.root)
            json.dumps(out,allow_nan=False)
            return out['evidence']['articulation']['positions'][0]
        r=report()
        self.assertEqual(len(r['trials']),3)
        self.assertLess(r['relative_complex_error'],.001)
        p['together']='bad.wav'
        self.assertNotIn('trials',report())
        p['shared_time_and_gain']=False
        with self.assertRaises(ValueError): report()

    def test_no_mmm_as_ir(self):
        path=next((Path(__file__).parent/'fixtures'/'real').glob('*.mdat'))
        with self.assertRaises(ValueError): articulation._ir(str(path),False)

    def test_tail_and_direct(self):
        fs=16000
        x=np.zeros(fs//2)
        x[960]=.3
        y=articulation._response(x,fs)
        self.assertAlmostEqual(y['low_minus_high_centroid_shift_ms'],0,places=2)
        self.assertLess(y['notes'][0]['residual_vs_first_db'],-90)
        echo=articulation._response(x+np.roll(x,round(.16*fs))*.5,fs)
        self.assertAlmostEqual(echo['notes'][0]['residual_vs_first_db'],-6.02,places=1)

    def test_vocal_gain_and_contamination(self):
        x,_=signals.make('vocal-load',rate=16000,lead_in_s=1,level_dbfs=-24)
        x=x[:,0].copy()
        i=slice(6*16000,8*16000)
        # Reduce the voice during the overlap, keep the 80 Hz tone unchanged.
        bass=np.sin(2*np.pi*80*np.arange(32000)/16000)
        a=2*np.mean(x[i]*bass)
        x[i]=.5*(x[i]+a*bass)
        self.wav('load.wav',x)
        cfg=dict(recording='load.wav',pattern_start_s=1,fixed_gain_and_mic=True)
        r=listening.vocal_load(cfg,self.root)
        for row in r['lines']:
            self.assertAlmostEqual(row['loaded_delta_db'],-6.02,places=1)
            self.assertAlmostEqual(row['final_delta_db'],0,places=2)
        cfg['pattern_start_s']=.1
        self.assertEqual(listening.vocal_load(cfg,self.root)['status'],'hold_for_review')

    def test_quadrature_source(self):
        x,_=signals.make('quadrature',fft=8192,lead_in_s=0,seconds=1)
        a,b=np.fft.rfft(x[:8192],axis=0).T
        np.testing.assert_allclose(b,-1j*a,atol=1e-10)

    def test_quadrature_holds_out_another_capture(self):
        f=mmm.GRID
        a=1+.04*np.sin(f*.01)
        b=.9+.03*np.cos(f*.009)
        c=.28+.31j
        spec=dict(band_hz=[60,150],verified_routes=True,validation_delay_ms=2,delays_ms=[1])
        for name,p in zip(['a','b','together','quadrature','validation'],
                          [a,b,a+b+2*c.real,a+b-2*c.imag,mmm.predict_power(f,a,b,c,2)]):
            spec[name]=name+'.txt'
            np.savetxt(self.root/spec[name],np.c_[f,70+10*np.log10(p)],header='Smoothing: None')
        r=listening.quadrature(spec,self.root)
        self.assertLess(r['validation_p90_db'],.001)
        self.assertEqual(len(r['trials']),2)
        spec['validation_delay_ms']=5
        self.assertNotIn('trials',listening.quadrature(spec,self.root))

    def test_contrast_and_motion_hold(self):
        rows=[dict(centre='baseline',space='candidate',head_turn='tie',track=str(i),level_difference_db=.1)
              for i in range(4)]
        r=study.study(dict(version=1,spatial_contrast=dict(blind=True,trials=rows),
            seat_motion=dict(same_mount_and_scale=True,bands=[dict(hz=63,baseline_rms=1,candidate_rms=2,
                baseline_spl_db=80,candidate_spl_db=81)])),self.root)
        for row in r['evidence'].values(): self.assertEqual(row['status'],'hold_for_review')

class ArchiveTests(unittest.TestCase):
    def test_bass_notes_respect_coverage_and_model(self):
        import judging
        f=measure.common_grid(20,20000,96)
        dev=np.sin(f*.05)
        rows=judging.bass_notes(f,dev,(f>=50)&(f<=120),-dev)['bands']
        self.assertGreater(len(rows),3)
        self.assertTrue(all(50<r['hz']<120 and r['model_db']==0 for r in rows))
        self.assertEqual(judging.bass_notes(f,dev,f>500)['status'],'insufficient')

    def test_mdat_name_and_index_alias(self):
        import mdat
        path=next((Path(__file__).parent/'fixtures'/'real').glob('*.mdat'))
        with self.assertRaisesRegex(ValueError,'aliases'):
            pan.distinct([str(path),str(path)+'::'+mdat.select(str(path))['name']])

    def test_refine_through_cli(self):
        import afpx,subprocess
        from tests.test_mmm_capability import _channel
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            tune=root/'active.afpx'
            channel=_channel([(1800,1,-4)]).replace('F="3000.00"','F="8000.00"')
            afpx._encode_unchecked('<ATF>'+channel+channel+'</ATF>',str(tune))
            before=tune.read_bytes()
            f=measure.common_grid(20,20000,96)
            np.savetxt(root/'target.txt',np.c_[f,0*f])
            d=20*np.log10(abs(pan.bank(f,[(1800,1,1.25)],48000)))
            for i,delta in enumerate([d,d,-d,-d,0*f+3]):
                np.savetxt(root/('%d.txt'%i),np.c_[f,80+delta+.01*np.sin((i+1)*np.log(f))],
                           header='Smoothing: None\ncapture_id: test%d'%i)
            cli=Path(mmm.__file__).with_name('pipeline.py')
            cmd=[sys.executable,str(cli),'stereo-refine','--afpx','active.afpx','--left-channel','0',
                 '--right-channel','1','--left','0.txt','1.txt','--right','2.txt','3.txt',
                 '--together','4.txt','--dsp-rate','48000','--target','target.txt']
            out=json.loads(subprocess.check_output(cmd,cwd=root))
            self.assertTrue(out['edits'])
            self.assertGreater(len(out['pan_projection']['bands']),3)
            self.assertEqual(before,tune.read_bytes())
