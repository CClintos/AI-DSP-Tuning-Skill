"""Candidate selection against measured pan, system, routing and IR evidence."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import audible_study
import budget
import measure
import mmm
import stereo_refine
import stereo_pan
import tunelib


class Selection(unittest.TestCase):
    def fit(self, q=2, together='flat', system=None, check=None, band=(700,5000), centre=2500):
        f=measure.common_grid(20,20000,96)
        w=.01*np.sin(np.log(f)*4)
        d=tunelib.peaking_db(f,centre,q,-3,fs=48000)
        z=0*f
        t={'flat':83+z,'dip':83+d,'none':None}[together]
        full=(80+z,84.5+z) if system=='flat' else None
        return stereo_refine.refine_pair(f,[[80+d+w,80+d-w],[80+d+w*.8,80+d-w*.8]],z,
            [[(centre,q,-3)]]*2,f>0,band,48000,2,together=t,system=full,finalist_check=check)

    def test_two_bad_solos_flat_pair(self):
        self.assertEqual(len(self.fit(together='none')['edits']),2)
        r=self.fit()
        self.assertTrue(r['unchanged'])
        self.assertGreater(r['search']['rejected']['combined_or_pan_guard'],0)
        self.assertAlmostEqual(r['pan_projection']['target_assessment']['centre_change_db'],0,places=6)

    def test_flat_system_veto_even_when_pair_benefits(self):
        self.assertEqual(len(self.fit(3,'dip')['edits']),2)
        r=self.fit(3,'dip','flat')
        self.assertTrue(r['unchanged'])
        self.assertGreater(r['search']['rejected']['system_guard'],0)

    def test_reject_failed_junction(self):
        self.assertTrue(self.fit(3,'dip',check=lambda p:False)['unchanged'])

    def test_lower_mids_without_vocal_coverage(self):
        r=self.fit(3,'flat',band=(200,660),centre=400)
        self.assertEqual(len(r['lr_regions']),1)
        self.assertLess(r['lr_regions'][0]['band_hz'][1],700)
        self.assertTrue(r['unchanged'])

    def test_full_system_interval_contains_complex_truth(self):
        f=measure.common_grid(20,20000,96)
        l=np.exp(.0001j*f)
        r=.8*np.exp(.0005j*f)
        u=.3*np.exp(.003j*f)
        t=l+r+u
        db=20*np.log10(abs(np.array([l,r,l+r,u,t])))
        new=[[(1600,2,-.6)],[(1800,2,-.25)]]
        after=u+l*stereo_pan.bank(f,new[0],48000)+r*stereo_pan.bank(f,new[1],48000)
        sel=(f>=700)&(f<=5000)
        report=stereo_pan.system_projection(f,db,sel,[[],[]],new,48000,0*f)
        groups=np.floor(3*np.log2(f/1000)+.5)
        self.assertEqual(len(report['bands']),len(np.unique(groups[sel])))
        for g,row in zip(np.unique(groups[sel]),report['bands']):
            ix=(groups==g)&sel
            true=10*np.log10(np.mean(abs(after[ix])**2)/np.mean(abs(t[ix])**2))
            self.assertLessEqual(row['min_delta_db']-.001,true)
            self.assertGreaterEqual(row['max_delta_db']+.001,true)

    def test_search_tries_next_viable_bank(self):
        f=measure.common_grid(20,20000,24)
        w=.01*np.sin(np.log(f)*4)
        d=tunelib.peaking_db(f,1800,1,1.25,fs=48000)
        visited=[]
        def guard(pair):
            visited.append(pair)
            return len(visited)>1
        r=stereo_refine.refine_pair(f,[[80+d+w,80+d-w],[80-d+w,80-d-w]],0*f,
            [[(1800,1,-4)]]*2,f>0,(700,5000),48000,2,finalist_check=guard)
        self.assertEqual(len(visited),2)
        self.assertEqual(visited[1],r['banks'])
        self.assertNotEqual(visited[0],visited[1])


class OptionalEvidence(unittest.TestCase):
    def test_routing(self):
        from tests.test_mmm_capability import _channel
        xml='<ATF>'+_channel([])+_channel([])+'</ATF>'
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'route.json'
            path.write_text('{"0":[1,-1],"1":[0.5,0.5]}')
            report=budget.routing_model(path,xml,48000)()
            self.assertAlmostEqual(report[0]['output_peak_dbfs'],6.0206,places=3)
            self.assertTrue(report[0]['possible_overload'])
            self.assertFalse(report[1]['possible_overload'])
            path.write_text('{"0":[0,0]}')
            with self.assertRaises(ValueError): budget.routing_model(path,xml,48000)

    def test_genre_is_part_of_context(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            ctx=dict(listener='A',baseline_sha256='a'*64,level_db=75,environment='parked',genre='jazz')
            (root/'ctx.json').write_text(json.dumps(ctx))
            self.assertEqual(mmm.load_preference_context(root/'ctx.json'),ctx)
            log=root/'log.json'
            log.write_text(json.dumps([{'context':dict(ctx,genre='pop')}]))
            trials,skipped=mmm._trials([log],{},None,ctx)
            self.assertFalse(trials)
            self.assertIn('different or unknown listening context',skipped)

    def test_ir_tiebreak_and_hold(self):
        pos=[dict(sub='x.mdat::sub',front='x.mdat::front',together='x.mdat::sum')]*2
        choices=[dict(worst_improvement_db=v,delay_change_ms=d,gain_change_db=0,invert_sub=False)
                 for v,d in [(.8,1),(.75,2)]]
        def trial(d,y):
            return dict(sub_delay_change_ms=d,notes=[dict(residual_vs_quieter_next_db=y)])
        mock=dict(status='descriptive_only',positions=[dict(trials=[trial(0,-20),trial(1,-19),trial(2,-22)])]*2)
        with patch('articulation.articulation',return_value=mock):
            r=audible_study._bass_tiebreak(choices,pos,'.')
            self.assertEqual(r['status'],'changed_order')
            self.assertEqual(choices[0]['delay_change_ms'],2)
            mock['status']='hold_for_review'
            self.assertEqual(audible_study._bass_tiebreak(choices,pos,'.')['status'],'hold_for_review')
