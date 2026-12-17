import sys
import json
import unittest
import tempfile
from pathlib import Path
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import measure
import frames
import tunelib
import pipeline


class SpreadTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.f=measure.common_grid(20,20000,96)
        self.parse=pipeline.build_parser().parse_args

    def test_steady_peak_and_moving_comb(self):
        f=self.f
        target=measure.load_target(pipeline.ASSETS_DEFAULT_TARGET,f)
        y=80+target+tunelib.peaking_db(f,640,2,5,fs=48000)
        rows=[dict(db=(y+j*((f>2400)&(f<3200))).tolist()) for j in (-5,5)*12]
        p=self.root/'pass.json'
        p.write_text(json.dumps(dict(format='rew-rta-frames-v1',freqs=f.tolist(),frames=rows)))
        r=frames.run(self.parse(['frames','--api-frames',str(p),'--out-dir',str(self.root)]))
        a=self.parse(['propose','--capture','mmm','--measurement',r['files']['robust'],
                      '--target','default','--dsp-rate','48000'])
        sess=pipeline._load_session(a,f)
        moving=np.argmin(abs(f-2800))
        self.assertEqual(sess['conf'][moving],0)
        self.assertEqual(sess['conf'][np.argmin(abs(f-640))],1)
        for move in [(2800,4,-2),(2800,2,1)]:
            self.assertTrue(pipeline._unstable_move(f,sess['low_authority'],None,move,48000))
        self.assertTrue(pipeline._unstable_move(f,sess['low_authority'],(2800,2,-2),None,48000))
        report=pipeline.propose(a)
        self.assertTrue(any(abs(b['f_hz']-640)<50 and b['gain_db']<0 for b in report['proposal']['bands']))
        a.spatial_spread=r['spatial_spread']
        with open(a.measurement,'a') as out:
            out.write('\n')
        with self.assertRaisesRegex(ValueError,'exact robust'):
            pipeline._load_session(a,f)

    def test_coherence_gates_phase_and_eq(self):
        f=self.f
        p=self.root/'test.txt'
        coh=np.where(f>1500,.7,1.)
        np.savetxt(p,np.c_[f,f*0+82,f*0,coh])
        row=measure.load_complex(str(p),f)
        self.assertTrue(np.array_equal(row['phase_support'],f<=1500))
        a=self.parse(['propose','--measurement',str(p),'--target','default','--dsp-rate','48000'])
        sess=pipeline._load_session(a,f)
        self.assertTrue(np.array_equal(sess['support'],f<=1500))
        self.assertIsNone(sess['measurement_phase'])
        with self.assertRaises(ValueError):
            measure.coherence_grid(f,coh*2,f)
