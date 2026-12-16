"""Cases where an attractive raw score is insufficient to choose a tune."""
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import corpus
import judging
import measure
import mmm
import stereo_pan
import stereo_refine
import tunelib as t


class AudiblePriorities(unittest.TestCase):
    f = measure.common_grid(20, 20000, 96)

    def test_padding_and_internal_gap(self):
        f = self.f
        live = (f >= 1000) & (f < 4000)
        self.assertEqual('tie', judging.scorecard(f, f*0, (~live)*12., live)['verdict'])
        gap = live & ((f < 1980) | (f > 2010))
        for lens in t.LENSES:
            sm = t.lens_smooth(f, (f > 2000)*12., lens, gap)
            self.assertTrue(np.allclose(sm[gap & (f < 1980)], 0))
            self.assertTrue(np.allclose(sm[gap & (f > 2010)], 12))

    def test_peak_width_convergence(self):
        values = []
        for ppo in (48, 96, 192):
            f = measure.common_grid(20, 20000, ppo)
            peak = t.peaking_db(f, 3000, 15, 3, fs=48000)
            values.append(judging.scorecard(f, peak, f*0, f>0)['before']['total'])
        self.assertLess(np.ptp(values), .03)

    def test_gain_cannot_buy_a_timing_win(self):
        f = self.f
        p = np.ones_like(f)
        rows, _ = mmm.alignment_table(f,p,p,p+0j,(60,100),f>0,mmm._db(4*p),[-1,1],[2])
        raw = max(rows, key=lambda r:r['mean_change_db'])
        self.assertGreater(raw['gain_only_db'], 1.)
        self.assertAlmostEqual(raw['timing_only_db'], 0.)
        best = mmm.timing_choices(rows,.6)[0]
        self.assertEqual((0,0,False),(best['delay_ms'],best['gain_db'],best['invert']))

    def test_local_loss_disqualifies_highest_mean(self):
        f = self.f
        c = .9*np.exp(2j*np.pi*f*.009)*(1+1.2*np.exp(2j*np.pi*f*.008))
        p = abs(c/.9)**2
        rows, _ = mmm.alignment_table(f,np.ones_like(f),p,c,(50,125),f>0,
                     mmm._db(1+p+2*c.real),np.arange(-10,10.01,.1))
        raw = max(rows,key=lambda r:r['timing_only_db'])
        self.assertGreater(raw['timing_only_db'],2)
        self.assertLess(raw['worst_window_db'],-2.5)
        self.assertGreaterEqual(mmm.timing_choices(rows,.6)[0]['worst_window_db'],-.6)

    def test_primary_win_can_clear_without_a_solo_win_and_replay(self):
        f = self.f
        d = t.peaking_db(f,2500,2,-4,fs=48000)
        w = .01*np.sin(np.log(f)*4)
        report = stereo_refine.refine_pair(f,[[80+.9*d+w,80+.9*d-w]]*2,0*f,
            [[(2500,2,-4)]]*2,f>0,(400,7000),48000,2,together=83+d,system=(25+d,83+d))
        saved = json.loads(json.dumps(report,allow_nan=False))
        metrics = saved['search']['reviewed'][0]['metrics']
        self.assertGreater(metrics['solo'],-.5)
        self.assertFalse(metrics['removals_only'])
        self.assertLess(metrics['system'],-.5)
        self.assertAlmostEqual(metrics['lr'],0.)
        self.assertEqual('primary_tone',corpus.replay_search(saved)['reason'])
        saved['edits'] = []
        with self.assertRaises(ValueError):
            corpus.replay_search(saved)

    def test_checked_finalists_only(self):
        metrics = dict(solo=-1.,lr=0.,region=0.,count=1,removals_only=False)
        row = dict(metrics=metrics,reason='primary_tone',passed=None,changes=[])
        search = dict(ranking_version=stereo_refine.RANK_VERSION,reviewed=[row],finalists=1,margin=.5)
        with self.assertRaisesRegex(ValueError,'unchecked'):
            corpus.replay_search(dict(search=search))

    def test_independent_stereo_check(self):
        f = self.f
        d = t.peaking_db(f,2000,2,-3,fs=48000)
        baseline = [[(2000,2,-3)]]*2
        pr = stereo_pan.project(f,[80+0*f,80+0*f,83+d],(f>500)&(f<6000),
                                baseline,[[],[]],48000,0*f)
        self.assertTrue(any('uncorrelated' in r.get('hold','') for r in pr['bands']))

    def test_system_bounds_known_complex_fields(self):
        f = self.f
        selected = (f>300)&(f<5000)
        groups = np.floor(3*np.log2(f/1000)+.5)
        rng = np.random.default_rng(31)
        for _ in range(24):
            left,right,rest = np.exp(2j*np.pi*rng.uniform(0,.002,(3,1))*f)
            rest *= rng.uniform(.001,.7)
            total = left+right+rest
            db = 20*np.log10(abs(np.array([left,right,left+right,rest,total])))
            bank = [[(1600,2,-.5)],[(1700,1,-.65)]]
            actual = rest+left*stereo_pan.bank(f,bank[0],48000)+right*stereo_pan.bank(f,bank[1],48000)
            report = stereo_pan.system_projection(f,db,selected,[[],[]],bank,48000,0*f)
            for g,row in zip(np.unique(groups[selected]),report['bands']):
                if 'min_delta_db' not in row:
                    self.assertIn('hold',row)
                    continue
                ix = (groups==g)&selected
                change = 10*np.log10(np.mean(abs(actual[ix])**2)/np.mean(abs(total[ix])**2))
                self.assertLessEqual(row['min_delta_db']-.001,change)
                self.assertGreaterEqual(row['max_delta_db']+.001,change)

    def test_track_repeats_and_sham(self):
        a = dict(track='a',preferred='after',blinded=True,level_matched=True)
        b = dict(a,track='b')
        def vote(trials):
            return corpus.listening_result(dict(blind_trials=trials))['preferred']
        self.assertEqual('after',vote([a,b]))
        self.assertEqual('inconclusive',vote([a]*12+[dict(b,preferred='before')]))
        self.assertEqual('inconclusive',vote([a,b,dict(a,sham=True)]))
        self.assertEqual('inconclusive',vote([a,dict(b,level_matched=False)]))

    def test_real_system_support_invariance(self):
        path = Path(__file__).parent/'fixtures'/'real'/'2026-07-14'/'System Sum.txt'
        f = self.f
        x,y,_,_ = measure.load_text_export(str(path))
        db = measure.resample_log(x,y,f)
        live = measure.support_mask(x,f)&(f>=250)&(f<4000)
        d = db-np.median(db[live])
        card = judging.scorecard(f,d,np.where(live,d,100.),live)
        self.assertEqual('tie',card['verdict'])
        self.assertEqual(0.,card['resolution_view']['improvement_db'])
