"""v1.51: graphic-EQ bands stored in T=1 slots, and the peak-budget margins."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'helix-rew-tuner' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import afpx  # noqa: E402
import budget  # noqa: E402
import hardware_inspect  # noqa: E402
import pipeline  # noqa: E402

FIL = '<Fil T="%s" F="%s" dF="%s" Q="%s" G="%s" I="0" FilBy="%s"/>'
GRAPHIC = FIL % ('1', '50.00', '50', '4.3', '-6.75', '0')
EMPTY = FIL % ('1', '250.00', '250', '4.3', '0', '0')


def tune(*channels, vol='1'):
    blocks = ''.join('<OC ON="1" CINV="0" HPi="31" LPi="30">%s<Vol L="%s"/></OC>' % (''.join(c), vol)
                     for c in channels)
    return '<ATF>%s%s</ATF>' % (blocks, '<T PM="1" P="0" T="0"/>' * len(channels))


class GraphicBands(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write(self, xml):
        path = self.dir / 'source.afpx'
        afpx._encode_unchecked(xml, str(path))
        return str(path)

    def apply(self, xml, **edit):
        out = str(self.dir / 'out.afpx')
        plan = pipeline.create_plan(self.write(xml), out)
        plan['edits'] = [dict(id='e', kind='filter_slot', channel=0, **edit)]
        plan['confirmations'] = {'e': True}
        path = self.dir / 'plan.json'
        path.write_text(json.dumps(plan), encoding='utf-8')
        pipeline.apply_plan(str(path))
        return afpx.channels(afpx.decode(out))[0]['slots'][edit['slot']]

    def test_slot_with_gain_is_reported_and_not_free(self):
        ch = afpx.channels(tune([GRAPHIC, EMPTY]))[0]
        self.assertEqual([s['free'] for s in ch['slots']], [False, True])
        self.assertEqual(ch['free_middle_slots'], 1)
        self.assertEqual([(b['F'], b['G']) for b in ch['graphic_bands']], [(50.0, -6.75)])
        self.assertEqual(ch['peqs'], [])  # not claimed to play
        self.assertIn('graphic-EQ', afpx._fmt_ch(ch))

    def test_end_slot_with_gain_is_not_a_free_shelf_slot(self):
        ch = afpx.channels(tune([FIL % ('1', '25.00', '25', '4.3', '6', '0')]))[0]
        self.assertFalse(ch['low_shelf_slot_free'])

    def test_hardware_inspect_reports_them(self):
        rep = hardware_inspect.inventory(tune([GRAPHIC, EMPTY]))
        self.assertEqual(len(rep['channels'][0]['graphic_bands']), 1)
        self.assertIn('ch0 1', rep['graphic_eq_note'])
        self.assertIsNone(hardware_inspect.inventory(tune([EMPTY]))['graphic_eq_note'])

    def test_freeing_a_slot_clears_its_gain(self):
        slot = self.apply(tune([FIL % ('17', '3800.00', '4000', '3', '-10.25', '0')]),
                          slot=0, type_code='1')
        self.assertEqual((slot['type_code'], slot['G'], slot['free']), ('1', 0.0, True))

    def test_graphic_band_needs_an_explicit_replace(self):
        new = dict(slot=0, type_code='17', F=60.0, Q=2.0, G=-1.0)
        with self.assertRaisesRegex(ValueError, 'graphic-EQ band'):
            self.apply(tune([GRAPHIC]), **new)
        with self.assertRaisesRegex(ValueError, 'graphic-EQ band'):
            self.apply(tune([GRAPHIC]), slot=0, type_code='1')
        self.assertEqual(self.apply(tune([GRAPHIC]), replace_graphic_band=True, **new)['G'], -1.0)

    def test_leftover_gain_can_be_cleared(self):
        self.assertTrue(self.apply(tune([GRAPHIC]), slot=0, type_code='1',
                                   replace_graphic_band=True)['free'])

    def test_values_without_a_type_are_refused_on_a_free_slot(self):
        with self.assertRaisesRegex(ValueError, "type_code '17'"):
            self.apply(tune([EMPTY]), slot=0, F=100.0, Q=2.0, G=-3.0)
        with self.assertRaises(ValueError):
            afpx.write_filter_slot(tune([EMPTY]), 0, 0, F=99999, type_code='1')
        with self.assertRaises(ValueError):
            afpx.write_filter_slot(tune([EMPTY]), 0, 0, G=40, type_code='1')

    def voice(self, xml, *flags):
        args = pipeline.build_parser().parse_args(
            ['voice-variants', '--afpx', self.write(xml), '--out-dir', str(self.dir / 'v'), *flags])
        return pipeline.voice_variants(args)

    def test_voice_variants_never_take_a_graphic_band(self):
        end = FIL % ('1', '25.00', '25', '4.3', '6', '0')
        with self.assertRaisesRegex(ValueError, 'graphic EQ'):
            self.voice(tune([end]), '--bass-db', '1', '--bass-channels', '0')
        rep = self.voice(tune([GRAPHIC, EMPTY]), '--presence-db', '1', '--presence-channels', '0')
        rows = rep['variants']
        self.assertEqual(rows[0]['edits'][0]['slot'], 1)
        self.assertIn('graphic-EQ', rows[0]['graphic_eq_note'])



GROUP = dict(name='g', channels=[0], sensitivity_db_1w=90, rated_w=100, amp_w=100, distances_m=[1.0])
LP = FIL % ('15', '80.00', '20000', '0.7', '-24', '0')


class BudgetMargins(unittest.TestCase):
    def margins(self, *channels, notes=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 't.afpx')
            afpx._encode_unchecked(tune(*channels, vol='0.5'), path)
            return budget.channel_margins(path, fs=96000.0, notes=notes)

    def test_cuts_and_crossover_lower_the_margin(self):
        wide = FIL % ('17', '40.00', '50', '0.5', '-6', '0')
        m = self.margins([], [LP], [LP, wide])
        self.assertAlmostEqual(m[0], -6.02, places=2)
        self.assertLessEqual(m[1], m[0])
        self.assertLess(m[2], m[1] - 2.0)

    def test_shelf_lowers_and_bypassed_filters_do_not_count(self):
        hp = FIL % ('16', '2500.00', '20', '0.7', '-24', '0')
        shelf = FIL.replace('FilBy="%s"', 'FilBy="%%s"') % ('4', '2500.00', '20000', '0.7', '-3.5')
        boost = FIL % ('17', '6000.00', '6300', '1', '6', '1')
        m = self.margins([hp], [hp, shelf % '0'], [hp, shelf % '1', boost])
        self.assertLess(m[1], m[0] - 2.0)
        self.assertEqual(m[2], m[0])

    def test_unproven_graphic_bands_give_the_lower_margin_and_a_note(self):
        notes = []
        boost = FIL % ('1', '1000.00', '1000', '4.3', '6', '0')
        cuts = [FIL % ('1', '%g' % hz, '50', '0.5', '-6', '0') for hz in (30, 60)]
        m = self.margins([], [boost], [LP], [LP] + cuts, notes=notes)
        self.assertEqual(m[1], m[0])
        self.assertLess(m[3], m[2] - 2.0)
        self.assertIn('graphic-EQ', ' '.join(notes))

    def test_unknown_crossover_type_is_said(self):
        notes = []
        self.margins([FIL % ('15', '80.00', '20000', '0.7', '-18', '0')], notes=notes)
        self.assertIn('not counted', notes[0])

    def test_wrong_channel_number_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'no output level'):
            budget.peak_budget({'groups': [dict(GROUP, channels=[60])]}, margins={0: -3.0})
        with self.assertRaises(ValueError):
            budget.peak_budget({'groups': [GROUP]}, margins={})

    def test_each_driver_gets_its_own_margin(self):
        def top(margins):
            g = dict(GROUP, channels=[0, 1], distances_m=[1.0, 1.0])
            return budget.peak_budget({'groups': [g]}, margins=margins)['groups'][0]
        both, split = top({0: 0.0, 1: 0.0}), top({0: 0.0, 1: -10.0})
        self.assertAlmostEqual(both['ceiling_at_seat_db'][0], 113.0, places=1)
        self.assertAlmostEqual(split['ceiling_at_seat_db'][0], 110.4, places=1)
        self.assertEqual(split['digital_margin_by_channel_db'], [0.0, -10.0])


if __name__ == '__main__':
    unittest.main()
