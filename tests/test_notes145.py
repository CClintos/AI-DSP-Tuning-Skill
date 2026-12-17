"""Time translation, spectral bias and bass note resolution checks."""
from argparse import Namespace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'helix-rew-tuner'/'scripts'))
import articulation
import audible
import audible_study
import measure


class NoteChecks(unittest.TestCase):
    def test_delayed_echo_is_half_the_first_note(self):
        fs = 16000
        for ms in (45,60,75):
            x = np.zeros(round(.44*fs))
            x[16*ms] = 1
            x[16*(ms+160)] = .5
            for row in articulation._response(x,fs)['notes']:
                if row['gap_ms']==40:
                    self.assertAlmostEqual(row['residual_vs_first_db'],20*np.log10(.5),places=6)

    def test_window_can_separate_two_ms_bounce(self):
        x = np.zeros(4096)
        x[96],x[192] = 1,.6
        row = articulation.early_spectrum(x,48000,[500,8000])
        self.assertEqual(row['windows_ms'],[1.2,3,8,20])
        self.assertLess(np.ptp(row['relative_spectra_db'][0]),.01)
        self.assertGreater(np.ptp(row['relative_spectra_db'][1]),3)

    def test_decay_wins_unless_quieter_note_suffers(self):
        def trial(delay, decay, quiet):
            return dict(sub_delay_change_ms=delay,notes=[
                dict(residual_vs_first_db=decay,residual_vs_quieter_next_db=quiet)])
        positions = [dict(sub='x.mdat::sub',front='x.mdat::front',together='x.mdat::sum')]
        rows = [trial(0,-20,-15),trial(1,-19,-24),trial(2,-22,-16),trial(3,-24,-14)]
        choices = [dict(worst_improvement_db=.8,delay_change_ms=i,gain_change_db=0,
                        invert_sub=False) for i in (1,2,3)]
        mock = dict(status='descriptive_only',positions=[dict(trials=rows)])
        with patch.object(articulation,'articulation',return_value=mock):
            audible_study._bass_tiebreak(choices,positions,'.')
            self.assertEqual(choices[0]['delay_change_ms'],2)
            del rows[1]['notes'][0]['residual_vs_first_db']
            self.assertEqual(audible_study._bass_tiebreak(choices,positions,'.')['status'],'hold_for_review')

    def test_one_sixth_octave_bass_dip(self):
        f = measure.common_grid(20,20000,96)
        level = np.where(abs(np.log2(f/63)) < 1/12,-8.,0.)
        with tempfile.TemporaryDirectory() as tmp:
            paths = [str(Path(tmp)/name) for name in ('sub','front','sum','target')]
            for path,y in zip(paths,[level-20*np.log10(2)]*2+[level,0*f]):
                np.savetxt(path,np.c_[f,y,0*f],header='timing reference: Acoustic',comments='* ')
            result = audible.bass_trials(Namespace(sub=paths[0],front=paths[1],together=paths[2],
                target=paths[3],band=(40,120),limits=None,delays_ms=[0],gains_db=[0],try_invert=False))
        self.assertGreater(result['baseline_score_db'],1.9)
        self.assertEqual(result['trials'][0]['erb_improvement_db'],0)
        self.assertIsNone(result['candidate'])
