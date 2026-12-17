"""Known answers for coherent multi-driver sums, cue conflicts and acoustic height."""
from tests import test_finish as ex
import numpy as np
import tunelib
import finish


class Imaging(ex._Tmp):
    def test_opposing_cues_do_not_disappear(self):
        row = dict(f_lo=300,f_hi=600,ild_db=4,itd_us=-250,itd_fit_quality=.99)
        report = tunelib.image_pull([row])
        self.assertEqual(report['mean_pull'],0)
        self.assertEqual(report['cue_split'][0]['cue_conflict'],.5)
        self.assertFalse(tunelib.image_pull([dict(row,itd_fit_quality=.2)])['cue_split'])

    def test_solo_sums_need_shared_timing(self):
        data = [ex._with_phase(self.root / f'{i}.txt',ex.F,ex.F*0+80,
                              ex.F*0+p,str(i)) for i,p in enumerate([0,120,0,0])]
        left,right,_,lp,rp,_ = finish.stereo_sides(data[:2],data[2:],True)
        np.testing.assert_allclose(left,80,atol=.001)
        np.testing.assert_allclose(right,86.0206,atol=.001)
        np.testing.assert_allclose(lp,60,atol=.01)
        np.testing.assert_allclose(rp,0,atol=.01)
        self.assertIsNone(finish.stereo_sides(data[:2],data[2:],False)[3])
        p = self.root/'1.txt'
        p.write_text(p.read_text().replace('Acoustic','None'))
        self.assertIsNone(finish.stereo_sides(data[:2],data[2:],True)[3])

    def test_height_breakup(self):
        x = ex.F
        door = 60+15*np.exp(-np.log2(x/1400)**2/.025)
        a = ex.rew_text(self.root/'door.txt',x,door,'door')
        b = ex.rew_text(self.root/'pillar.txt',x,x*0+80,'pillar')
        self.assertFalse(finish.acoustic_overlap(finish.GRID*0+60,finish.GRID*0+80,
                                                 finish.GRID>0)['regions'])
        overlap = self.cli('finish','--height-pair',a,b)['height']['acoustic']
        self.assertEqual(overlap['status'],'height_risk')
        self.assertTrue(any(lo<1400<hi for lo,hi in overlap['regions']))
