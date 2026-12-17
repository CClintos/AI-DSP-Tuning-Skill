"""Common system EQ and integration controls. Synthetic inputs only."""
from argparse import Namespace
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import afpx
import audible
import bassopt
import common_eq as eq
import measure
import mmm
import tunelib
from tests.test_mmm_capability import _channel


class CommonTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.f=measure.common_grid(20,20000,96)
        self.target=self.path('target.txt',self.f*0)
        self.peak=tunelib.peaking_db(self.f,100,3,3,96000)
        self.dip=tunelib.peaking_db(self.f,190,4,-6,96000)
        self.a=Namespace(sums=[self.path('sum.txt',75+self.peak+self.dip)],
                         verify_sums=[self.path('check.txt',76+self.peak+self.dip+.02*np.sin(self.f))],
                         max_bands=2, band=[80,320], windows=[135,165,175,205,215,250],
                         target=self.target,dsp_rate=96000,signal_path='linear',trial_lift=False,
                         all_paths=True,afpx=None,channels=None,routing=None,limits=None,out=None)

    def path(self,name,y):
        p=self.root/name
        np.savetxt(p,np.c_[self.f,y],header='Format: 65536-point 1/24 octave RTA using Hann window, no smoothing and 32 averages\n* Smoothing: None',comments='* ')
        return str(p)

    def hardware(self):
        self.a.channels=[0,1]
        self.a.afpx=str(self.root/'test.afpx')
        afpx._encode_unchecked('<ATF>'+_channel([])+_channel([(800,2,-1)])+'</ATF>',self.a.afpx)
        self.a.routing=str(self.root/'routing.json')
        Path(self.a.routing).write_text('{"0":[0.25],"1":[0.25]}')

    def test_held_out_does_not_train(self):
        first=eq.command(self.a)
        self.assertTrue(first['filters'])
        self.assertTrue(all(b[2]<0 for b in first['filters']))
        self.a.verify_sums=[self.path('bad.txt',75-self.peak)]
        second=eq.command(self.a)
        self.assertEqual(first['filters'],second['filters'])
        self.assertIn('verification',second['hold_reasons'])

    def test_trial_lift_cannot_release(self):
        self.hardware()
        self.a.trial_lift=True
        old=Path(self.a.afpx).read_bytes()
        row=eq.command(self.a)
        self.assertIn('positive_gain_trial',row['hold_reasons'])
        self.assertFalse(row['plan_edits'])
        self.assertEqual(Path(self.a.afpx).read_bytes(),old)

    def test_cut_slots_and_routing(self):
        self.hardware()
        self.assertEqual({0,1},{r['channel'] for r in eq.command(self.a)['plan_edits']})
        Path(self.a.routing).write_text('{"0":[2],"1":[2]}')
        row=eq.command(self.a)
        self.assertIn('routing_overload',row['hold_reasons'])
        self.assertFalse(row['plan_edits'])

    def test_shallow_reference_cannot_lift(self):
        self.a.sums=[self.path('shallow.txt',75+self.dip*.15)]
        self.a.trial_lift=True
        self.assertFalse(eq.command(self.a)['filters'])

    def test_flat_stays_flat(self):
        self.a.sums=[self.path('flat.txt',self.f*0+75)]
        self.assertEqual(eq.command(self.a)['status'],'keep_current')

    def test_sweep_phase_veto_before_selection(self):
        self.a.trial_lift=True
        with patch.object(measure,'read_export_header',return_value=dict(unsmoothed=True,rew=dict(format=dict(kind='sweep')))), \
                patch.object(eq,'phase_fields',return_value=[dict(mad_floored=False)]), \
                patch.object(tunelib,'boost_gate_verdict',return_value={'verdict':'BLOCK'}):
            r=eq.command(self.a)
        self.assertGreater(r['search']['phase_gate']['blocked'],0)
        self.assertTrue(all(b[2]<0 for b in r['filters']))

    def test_dense_scan_covers_every_offset(self):
        f=self.f[(self.f>=60)&(self.f<=430)]
        rng=np.random.default_rng(143)
        dev=rng.normal(size=(2,len(f)))
        changes=rng.normal(size=(4,len(f)))
        def rms(x): return np.sqrt(np.mean(x*x))
        expected=[[max(rms((y+d)[i:i+24])-rms(y[i:i+24])
                       for i in range(len(f)-23)) for d in changes] for y in dev]
        np.testing.assert_allclose(eq.dense_losses(f,dev,changes),expected,atol=1e-10)

    def test_hearing_batch_matches_independent_scorecard(self):
        f=self.f[(self.f>=60)&(self.f<=430)]
        live=(f>=80)&(f<=320)
        masks=[(f>=a)&(f<=b) for a,b in [(135,165),(175,205),(215,250)]]
        rng=np.random.default_rng(143)
        dev=rng.normal(size=(3,len(f)))
        changes=rng.normal(size=(6,len(f)))
        scores=eq._batch_gains(f,live,dev,changes)
        for i,d in enumerate(changes):
            expected=eq.metrics(f,dev,live,masks,d)
            for j,key in enumerate(['improvement_db','erb_gain_db','resolution_gain_db']):
                np.testing.assert_allclose(scores[j,:,i],expected[key],atol=1e-10)

    def test_extended_needs_lift_flag(self):
        self.a.trial_max_db=3
        with self.assertRaises(ValueError):
            eq.command(self.a)

    def test_mmm_stays_limited(self):
        self.a.trial_lift=True
        self.a.trial_max_db=3
        report=eq.command(self.a)
        self.assertEqual(1.5,report['search']['trial_ceiling_db'])
        self.assertFalse(report['search']['extended_trial'])
        self.assertTrue(all(g<=1.5 and q<=4 for _,q,g in report['filters']))

    def test_extended_sweep_is_trial_and_holdout_does_not_change_selection(self):
        self.hardware()
        self.a.trial_lift=True
        self.a.trial_max_db=3
        field=dict(mad_floored=False,g=self.f,trust_mask=self.f>0)
        with patch.object(measure,'read_export_header',return_value=dict(unsmoothed=True,rew=dict(format=dict(kind='sweep')))), \
                patch.object(eq,'phase_fields',return_value=[field]), \
                patch.object(tunelib,'boost_gate_verdict',return_value={'verdict':'ALLOW'}):
            first=eq.command(self.a)
            self.assertTrue(first['search']['extended_trial'])
            self.assertIn('extended_sweep_trial',first['hold_reasons'])
            self.assertFalse(first['plan_edits'])
            self.a.verify_sums=[self.path('opposite.txt',75-self.dip-self.peak)]
            second=eq.command(self.a)
            self.assertEqual(first['filters'],second['filters'])
            self.assertIn('verification',second['hold_reasons'])
            field['trust_mask']=self.f<100
            self.assertFalse(eq.command(self.a)['search']['extended_trial'])

    def test_warning_never_qualifies_for_expanded_search(self):
        self.a.trial_lift=True
        self.a.trial_max_db=3
        field=dict(mad_floored=False,g=self.f,trust_mask=self.f>0)
        with patch.object(measure,'read_export_header',return_value=dict(unsmoothed=True,rew=dict(format=dict(kind='sweep')))), \
                patch.object(eq,'phase_fields',return_value=[field]), \
                patch.object(tunelib,'boost_gate_verdict',return_value={'verdict':'WARN'}):
            self.assertFalse(eq.command(self.a)['search']['extended_trial'])

    def test_repeat_identity(self):
        self.a.verify_sums=self.a.sums
        with self.assertRaises(ValueError):
            eq.command(self.a)

    def test_invalid_route_and_missing_data(self):
        self.a.signal_path='dynamic'
        with self.assertRaises(ValueError):
            eq.command(self.a)
        self.a.signal_path='linear'
        p=self.root/'short.txt'
        np.savetxt(p,np.c_[self.f[:100],self.peak[:100]])
        self.a.sums=[str(p)]
        with self.assertRaises(ValueError):
            eq.command(self.a)

    def test_mixed_captures_stop_both_timing_solvers(self):
        p=self.root/'spec.json'
        p.write_text('{"version":1,"midbass":{}}')
        self.a.midbass_spec=str(p)
        with patch('audible_study.study', return_value={'evidence':{'midbass':dict(
                status='hold_mixed_captures',pair={'status':'likely_lr24_change'})}}):
            for fn in (eq.command,bassopt.bass_optimize_cmd,mmm.align4_cmd):
                with self.assertRaisesRegex(ValueError,'likely_lr24_change'):
                    fn(self.a)

    def test_persistent_lift_guard_reaches_fitter(self):
        p=self.root/'spec.json'
        rows={key:self.path(key+'.txt',75+self.dip+i*.1) for i,key in enumerate(['raw','xo','eq'])}
        p.write_text(json.dumps(dict(version=1,midbass=dict(
            bands=[[135,165],[175,205],[215,250]],stages=rows))))
        self.a.midbass_spec=str(p)
        kw,report=audible.fitting_evidence(self.a,self.f,{})
        self.assertIn('persistent_dip',report['midbass']['block_lift'])
        self.assertEqual(0,kw['boost_ceiling_db'][np.argmin(abs(self.f-190))])
        self.a.trial_lift=True
        self.assertTrue(all(x[2]<0 for x in eq.command(self.a)['filters']))
        self.a.out=rows['raw']
        with self.assertRaises(ValueError):
            eq.command(self.a)

    def test_existing_measured_ceiling_survives(self):
        cap=np.ones_like(self.f)*.2
        result=eq.ceiling(self.f,cap,dict(block_lift=['excess_delay'],band=[180,200]))
        self.assertTrue(np.all(result<=cap))
        self.assertEqual(0.,min(result))
        self.assertEqual(.2,min(cap))

    def test_repeat_mmm_uses_only_fitting_walks(self):
        self.a.trial_lift=True
        self.a.trial_max_db=3
        self.a.sums.append(self.path('second.txt',75+self.peak+self.dip+.1*np.cos(.1*self.f)))
        self.assertEqual(eq.command(self.a)['search']['trial_ceiling_db'],1.5)
        self.a.matched_mmm=True
        row=eq.command(self.a)
        self.assertIn('extended_mmm_trial',row['hold_reasons'])
        self.assertTrue(any(g>1.5 for _,_,g in row['filters']))
        self.assertEqual(row['plan_edits'],[])
        self.a.verify_sums=[self.path('opposite.txt',75-self.peak-self.dip)]
        bad=eq.command(self.a)
        self.assertEqual(row['filters'],bad['filters'])
        self.assertIn('verification',bad['hold_reasons'])

    def test_mmm_shape_and_averaging(self):
        self.a.trial_lift=self.a.matched_mmm=True
        self.a.trial_max_db=3
        for change,reason in [(0,'duplicate_shape'),(self.peak,'unstable_shape')]:
            self.a.sums=self.a.sums[:1]+[self.path('second.txt',76+self.peak+self.dip+change)]
            trial=eq.command(self.a)['search']
            self.assertEqual(1.5,trial['trial_ceiling_db'])
            self.assertIn(reason,trial['mmm_repeat']['extension_blocks'])
        p=Path(self.a.sums[0])
        p.write_text(p.read_text().replace('32 averages','4 averages'))
        self.assertEqual(5,eq.command(self.a)['search']['mmm_cut_q_max'])

    def test_duplicate_verification_level_shift(self):
        self.hardware()
        self.a.verify_sums=[self.path('copy.txt',79+self.peak+self.dip)]
        row=eq.command(self.a)
        self.assertIn('duplicate_verification_shape',row['hold_reasons'])
        self.assertFalse(row['plan_edits'])

    def test_mmm_pair_veto_and_transfer(self):
        self.a.trial_lift=True
        y=72+self.dip
        self.a.mmm_pair=[self.path('left.txt',y),self.path('right.txt',y+.1),
                         self.path('both.txt',y-.1)]
        row=eq.command(self.a)
        pair=row['search']['mmm_pair']
        self.assertEqual(pair['lift_veto'],'destructive_sum')
        self.assertTrue(all(g<0 for _,_,g in row['filters']))
        np.testing.assert_allclose(pair['independent_change_db'],pair['correlated_change_db'],atol=1e-9)
        self.a.mmm_pair[2]=self.path('big.txt',y+8)
        self.assertEqual(eq.command(self.a)['search']['mmm_pair']['lift_veto'],'inconsistent_pair')
        self.a.mmm_pair[2]=self.a.verify_sums[0]
        with self.assertRaises(ValueError):
            eq.command(self.a)

    def test_precise_cuts_are_guarded(self):
        self.a.max_bands=1
        row=eq.command(self.a)
        self.assertIsNotNone(row['search']['mmm_shift_loss_db'])
        self.assertEqual(6,row['search']['mmm_cut_q_max'])
        self.assertLessEqual(len(row['filters']),1)
        self.assertLessEqual(max(row['search']['fit']['dense_loss_db']),.30)
        self.assertTrue(all(g<0 for _,_,g in row['filters']))

    def test_shift_warning_cannot_release(self):
        self.hardware()
        with patch('mmm_eq.shifted_residuals',side_effect=lambda paths,f,*rest: np.zeros((2,len(f)))):
            row=eq.command(self.a)
        self.assertIn('mmm_shift_sensitivity',row['hold_reasons'])
        self.assertFalse(row['plan_edits'])
