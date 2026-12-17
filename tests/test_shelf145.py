"""Known shelf plus narrow residual from matched duplicate MMM."""
import unittest
import numpy as np
from tests.test_mmm_capability import _channel
import afpx
import shelf_preview
import tunelib as t


class Joint(unittest.TestCase):
    def setUp(self):
        self.ch = afpx.channels('<ATF>'+_channel([])+'</ATF>')[0]
        f = self.f = np.geomspace(20,16000,320)
        self.bell = [800,3,-2]
        self.ref = t.cascade_db(f,[self.bell],fs=48000)
        self.dev = -t.low_shelf_db(f,61,.7,-2,48000)-self.ref
        self.runs = [self.dev,self.dev.copy()]
        self.live = np.ones(len(f),bool)
        self.sess = dict(repeatability=t.capture_repeatability(f,self.runs),
                         support=self.live,mask=self.live.copy(),low_authority=~self.live)

    def run_preview(self):
        return shelf_preview.preview(self.f,{0:self.ch},self.runs,self.sess,self.live,48000,
            [dict(action='add',new=self.bell)],self.f*0,self.ref,2,lambda d:np.std(self.dev+d))

    def test_cut(self):
        result = self.run_preview()
        self.assertEqual(result['status'],'preview_only')
        self.assertEqual(result['kind'],'low')
        self.assertEqual(result['shelf'],[61.,.7,-2])
        self.assertEqual(result['peq_additions'],[self.bell])
        self.assertNotIn('plan_edits',result)

    def test_occupied_and_mask(self):
        self.sess['mask'][2]=False
        self.assertEqual(self.run_preview()['status'],'hold')
        self.sess['mask'][2]=True
        next(s for s in self.ch['slots'] if s['dF']=='25')['type_code']='20'
        self.assertEqual(self.run_preview()['status'],'hold')

    def test_cli_keeps_the_existing_plan(self):
        from tests.test_mmm_capability import Cli, FREQS
        cli = Cli()
        cli.setUp()
        self.addCleanup(cli.doCleanups)
        tune = cli.root/'t.afpx'
        afpx._encode_unchecked('<ATF>'+_channel([])+'</ATF>',str(tune))
        unchanged = tune.read_bytes()
        room = t.low_shelf_db(FREQS,200,.7,2,48000)
        args = ['refine','--afpx',str(tune),'--channels','0','--dsp-rate','48000',
                '--capture','mmm','--positions',*cli.runs(room),'--target','default',
                '--signal-path','linear']
        r = cli.run_cli(*args,'--allow-shelves')
        self.assertEqual(r['judging']['shelf_preview']['status'],'preview_only')
        self.assertEqual(r['plan_edits'],cli.run_cli(*args)['plan_edits'])
        self.assertEqual(tune.read_bytes(),unchanged)
