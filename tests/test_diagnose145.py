import sys
from pathlib import Path
import unittest
from argparse import Namespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helix-rew-tuner' / 'scripts'))
import diagnose_heard as dh


class Heard(unittest.TestCase):
    symptoms = ['muddy vocals', 'harsh', 'pulls to glass', 'soft kick', 'stage height']

    def test_evidence_only(self):
        report = dict(tone=dict(brightness=dict(check_sibilance=True, sibilance_excess_db=3)),
                      imaging=dict(phase_split=[dict(phase_offset_deg=100)]),
                      height=dict(acoustic=dict(status='height_risk', regions=[[600,800]])),
                      sub=dict(stopband=dict(verdict='leaking')),
                      bass_decay={'ir':dict(bands=[dict(hz=200, verdict='audible')])})
        result = dh.diagnose(self.symptoms, report, {})
        self.assertEqual([r['findings'][0]['screen'] for r in result['ranked']],
                         ['extended decay','5.5–9 kHz excess','phase split','sub stopband','mounted driver overlap'])
        self.assertEqual(len(result['blind_checks']), 2)
        self.assertNotIn('gain_db', str(result))

    def test_no_support(self):
        for report in ({}, {'sub':{'harmonics':{'verdict':'noise_limited'}}}):
            result = dh.diagnose(self.symptoms, report, {})
            self.assertEqual([r['status'] for r in result['ranked']], ['missing_evidence']*5)
            self.assertEqual(result['blind_checks'], [])
        self.assertEqual(dh.diagnose(['kick'],{'sub':{'stopband':{'verdict':'clean'}}},
                                     {})['ranked'][0]['status'], 'not_explained')

    def test_rank(self):
        solo = dict(field=dict(features=[dict(hz=250,hypothesis='early_reflection_peak')]),
                    distortion=dict(bands=[dict(centre_hz=3500,hold_boost=True)]))
        data = dh.diagnose(self.symptoms, dict(tone=dict(residual_peaks=[dict(hz=3000,height_db=3)])),
                           {'test':solo})
        self.assertEqual([r['symptom'] for r in data['ranked'][:2]], ['treble','vocals'])
        self.assertEqual(dh.diagnose(['hollow'],dict(ears=dict(median_ild_db=-2)),
                                     {})['ranked'][0]['status'], 'consistent')

    def test_roles(self):
        for paths in [['system=a','system=b'],['bad=a'],['low=a'],['ll=a','lr=b']]:
            with self.assertRaises(ValueError):
                dh.command(Namespace(captures=paths,afpx=None))
