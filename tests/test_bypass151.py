"""Bypassed sections stored on the .afpx <OC> header, and what a write check compares."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import afpx
import pipeline


# Real .afpx layout: no FilBy anywhere, bypass flags on the <OC> header.
# Channel 0's low-pass is simply OFF: slope 0 and lpBy="1".
XML = (
    '<ATF V="4.80b" D="1">'
    '<OC ON="0" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="1" EqBy="0" MT="1">'
    '<Fil T="17" F="2800.00" Q="2" G="-2" dF="2500" FN="0" I="0"/>'
    '<Fil T="15" F="20480.00" Q="1" G="0" dF="5000" FN="30" I="0"/>'
    '<Fil T="16" F="2600.00" Q="0.7" G="-24" dF="150" FN="31" I="0"/>'
    '<Vol T="15" L="0.5" i="0"/><T PM="4" P="0" T="209"/></OC>'
    '<OC ON="1" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="0" EqBy="0" MT="1">'
    '<Fil T="17" F="1800.00" Q="2.5" G="-3" dF="1600" FN="100" I="0"/>'
    '<Fil T="15" F="2600.00" Q="0.7" G="-24" dF="5000" FN="130" I="0"/>'
    '<Fil T="16" F="80.00" Q="0.7" G="-24" dF="150" FN="131" I="0"/>'
    '<Vol T="15" L="0.65" i="0"/><T PM="1" P="0" T="173"/></OC>'
    '<IC IN="0" hpBy="0"><Fil T="17" F="50.00" Q="4.3" G="0"/><T T="0"/></IC>'
    '<Route><R I="0" O="0" G="1"/></Route>'
    '</ATF>'
)
HP_OFF = XML.replace('hpBy="0"', 'hpBy="1"', 1)
LP_OFF = XML.replace('lpBy="0"', 'lpBy="1"', 1)
EQ_OFF = XML.replace('EqBy="0"', 'EqBy="1"', 1)


def _plan(root, xml, edits):
    src = root / 'src.afpx'
    afpx._encode_unchecked(xml, str(src))
    plan = {'version': 1, 'source_path': str(src), 'format': 'afpx',
            'source_sha256': hashlib.sha256(src.read_bytes()).hexdigest(),
            'output_path': str(root / 'out.afpx'), 'edits': edits,
            'confirmations': {e['id']: True for e in edits}}
    path = root / 'plan.json'
    path.write_text(json.dumps(plan), encoding='utf-8')
    return path


class HeaderBypassTests(unittest.TestCase):
    def test_a_bypassed_high_pass_is_not_reported_as_protection(self):
        ch = afpx.channels(HP_OFF)[0]
        self.assertIsNone(ch['hp_hz'])
        self.assertIsNone(ch['hp_slope_db_oct'])
        self.assertTrue(ch['slots'][2]['bypassed'])
        self.assertIn('HP 2600 Hz BYPASSED', afpx._fmt_ch(ch))

    def test_a_bypassed_low_pass_is_not_reported_as_a_corner(self):
        ch = afpx.channels(LP_OFF)[1]
        self.assertIsNone(ch['lp_hz'])
        self.assertEqual(ch['hp_hz'], 80.0)
        self.assertIn('LP 2600 Hz BYPASSED', afpx._fmt_ch(ch))

    def test_healthy_tune_is_unchanged_and_prints_no_bypass(self):
        tweeter, mid = afpx.channels(XML)
        self.assertEqual((tweeter['hp_hz'], tweeter['lp_hz']), (2600.0, None))
        self.assertEqual((mid['hp_hz'], mid['lp_hz']), (80.0, 2600.0))
        self.assertNotIn('BYPASSED', afpx._fmt_ch(tweeter) + afpx._fmt_ch(mid))

    def test_edits_to_a_bypassed_section_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'bypassed'):
            afpx.write_crossover_freq(HP_OFF, 0, 2, 2800.0)
        with self.assertRaisesRegex(ValueError, 'bypassed'):
            afpx.write_crossover_freq(LP_OFF, 1, 1, 2800.0)
        with self.assertRaisesRegex(ValueError, 'EQ section is bypassed'):
            afpx.write_filter_slot(EQ_OFF, 0, 0, G=-3.0)
        # The other sections of the same channel can still be edited.
        afpx.write_crossover_freq(LP_OFF, 1, 2, 90.0)
        afpx.write_filter_slot(HP_OFF, 0, 0, G=-3.0)

    def test_plan_on_a_bypassed_crossover_is_refused(self):
        edit = {'id': 'x', 'kind': 'crossover_freq', 'channel': 1, 'slot': 1, 'F': 2800.0}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'bypassed'):
                pipeline.apply_plan(str(_plan(Path(tmp), LP_OFF, [edit])))
            self.assertFalse((Path(tmp) / 'out.afpx').exists())

    def test_bypassed_eq_is_flagged(self):
        ch = afpx.channels(EQ_OFF)[0]
        self.assertTrue(ch['slots'][0]['bypassed'])
        self.assertFalse(ch['slots'][2]['bypassed'])
        self.assertIn('1 EQ band BYPASSED', afpx._fmt_ch(ch))

    def test_lints_and_writers_catch_a_bypass_or_characteristic_change(self):
        changes = (HP_OFF, LP_OFF, EQ_OFF, XML.replace('HPi="31"', 'HPi="0"', 1),
                   XML.replace('LPi="30"', 'LPi="0"', 1))
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / 'src.afpx', Path(tmp) / 'out.afpx'
            afpx._encode_unchecked(XML, str(src))
            for new in changes:
                self.assertFalse(afpx.roundtrip_lint(XML, new, expect_changed=0)['pass'])
                self.assertFalse(afpx.roundtrip_lint_crossover_freq(XML, new, {(1, 1)})['pass'])
                with self.assertRaisesRegex(ValueError, 'refusing'):
                    afpx.write_preserving_crossovers(str(src), new, str(out))
                with self.assertRaisesRegex(ValueError, 'refusing'):
                    afpx.write_with_verified_crossovers(str(src), new, str(out), {(1, 1)})
                self.assertFalse(out.exists())


class LintStateTests(unittest.TestCase):
    def test_unconfirmed_level_polarity_header_input_and_routing_changes_fail(self):
        for old, new in (('L="0.5"', 'L="4.0"'), ('L="0.5"', 'L="0.4"'),
                         ('CINV="0"', 'CINV="1"'), ('MT="1"', 'MT="0"'),
                         ('<IC IN="0" hpBy="0"', '<IC IN="0" hpBy="1"'),
                         ('<T T="0"/>', '<T T="9"/>'), ('G="1"/></Route>', 'G="0"/></Route>')):
            changed = XML.replace(old, new, 1)
            self.assertNotEqual(changed, XML)
            with self.subTest(change=new):
                self.assertFalse(afpx.roundtrip_lint(XML, changed, expect_changed=0)['pass'])
                self.assertFalse(afpx.roundtrip_lint_crossover_freq(XML, changed, {(1, 1)})['pass'])

    def test_attribute_order_is_not_a_change(self):
        same = XML.replace('<Vol T="15" L="0.5" i="0"/>', '<Vol L="0.5" i="0" T="15"/>')
        same = same.replace('<OC ON="0" CINV="0"', '<OC CINV="0" ON="0"')
        self.assertTrue(afpx.roundtrip_lint(XML, same, expect_changed=0)['pass'])

    def test_confirmed_trim_must_match_channel_and_size(self):
        new = afpx.write_output_trim(XML, {0: -3.0})
        self.assertFalse(afpx.roundtrip_lint(XML, new)['pass'])
        ok = afpx.roundtrip_lint(XML, new, expect_changed=0, allow_trim={0: -3.0})
        self.assertTrue(ok['pass'], ok['errors'])
        for wrong in ({0: -2.0}, {1: -3.0}, {9: -3.0}):
            self.assertFalse(afpx.roundtrip_lint(XML, new, allow_trim=wrong)['pass'])

    def test_confirmed_polarity_covers_only_that_channel(self):
        new = XML.replace('CINV="0"', 'CINV="1"', 1)
        self.assertTrue(afpx.roundtrip_lint(XML, new, allow_polarity={0})['pass'])
        self.assertFalse(afpx.roundtrip_lint(XML, new, allow_polarity={1})['pass'])
        self.assertFalse(afpx.roundtrip_lint(XML, XML, allow_polarity={0})['pass'])

    def test_apply_still_passes_confirmed_trim_delay_and_crossover_edits(self):
        plans = ([{'id': 't', 'kind': 'output_trim', 'channel': 0, 'trim_db': -1.5},
                  {'id': 'p', 'kind': 'filter_slot', 'channel': 1, 'slot': 0, 'G': -4.0}],
                 [{'id': 't', 'kind': 'output_trim', 'channel': 1, 'trim_db': -6.0},
                  {'id': 'x', 'kind': 'crossover_freq', 'channel': 1, 'slot': 1, 'F': 2800.0}],
                 [{'id': 'd', 'kind': 'delay_samples', 'channel': 0, 'samples': 215},
                  {'id': 't', 'kind': 'output_trim', 'channel': 0, 'trim_db': -1.0}])
        for edits in plans:
            with self.subTest(edits=edits), tempfile.TemporaryDirectory() as tmp:
                manifest = pipeline.apply_plan(str(_plan(Path(tmp), XML, edits)))
                self.assertTrue(manifest['verification']['roundtrip_lint']['pass'])


if __name__ == '__main__':
    unittest.main()
