"""Apply-time checks: stale proposals and the final plan review. Synthetic tunes only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import afpx  # noqa: E402
import pipeline  # noqa: E402
import tunelib  # noqa: E402
from tests import test_common_eq  # noqa: E402
from tests.test_refine_ab_crossover import CliCase, FREQS, _afpx  # noqa: E402


class ApplyCase(CliCase):
    count = 0

    def apply(self, tune, edits):
        self.count += 1
        out = self.root / ("out%d.afpx" % self.count)
        plan = pipeline.create_plan(tune, out)
        plan["edits"] = [dict({"id": "e%d" % i}, **e) for i, e in enumerate(edits)]
        plan["confirmations"] = {e["id"]: True for e in plan["edits"]}
        path = self.root / ("plan%d.json" % self.count)
        path.write_text(json.dumps(plan), encoding="utf-8")
        self.out = out
        return pipeline.apply_plan(path)


class StaleProposalTests(ApplyCase):
    def refine(self):
        room = tunelib.peaking_db(FREQS, 500.0, 2.0, 6.0)
        bank = [(1000.0, 2.0, -0.5)]
        tune = _afpx(self.root / "a.afpx", [bank, bank])
        return tune, self.cli("refine", "--afpx", tune, "--channels", "0", "1", "--dsp-rate", "96000",
                              "--positions", *self.positions(room, bank), "--target", "default")

    def test_refine_edits_apply_to_their_own_tune_and_are_refused_on_a_changed_one(self):
        tune, r = self.refine()
        self.assertEqual(r["meta"]["afpx_sha256"], pipeline._sha256_file(tune))
        edits = [e for e in r["plan_edits"] if e.get("type_code") == "17"]
        self.assertTrue(edits)
        man = self.apply(tune, r["plan_edits"])
        self.assertEqual(man["warnings"], [])
        self.assertEqual(len(man["changes"]), len(r["plan_edits"]))
        e = edits[0]
        newer = str(self.root / "b.afpx")
        afpx._encode_unchecked(afpx.write_filter_slot(
            afpx.decode(tune), e["channel"], e["slot"], type_code="17", F=90.0, Q=7.0, G=-1.0), newer)
        with self.assertRaisesRegex(ValueError, "now holds PEQ F 90 Q 7 G -1.*Run the proposal again"):
            self.apply(newer, [e])
        self.assertFalse(self.out.exists())

    def test_new_band_on_an_active_filter_is_flagged_with_the_old_values(self):
        tune = _afpx(self.root / "a.afpx", [[(90.0, 7.0, -1.0)]])
        man = self.apply(tune, [{"kind": "filter_slot", "channel": 0, "slot": 2, "type_code": "17",
                                 "F": 1500.0, "Q": 2.0, "G": -2.0}])
        self.assertTrue(man["changes"][0]["replaces_active_filter"])
        self.assertEqual(man["changes"][0]["before"], {"T": "17", "F": 90.0, "Q": 7.0, "G": -1.0})
        self.assertEqual(man["changes"][0]["after"]["F"], 1500.0)
        self.assertIn("replaces an active filter", " ".join(man["warnings"]))
        # changing the same band on purpose is ordinary refining
        man = self.apply(tune, [{"kind": "filter_slot", "channel": 0, "slot": 2, "G": -2.0}])
        self.assertEqual(man["warnings"], [])

    def test_malformed_expect_is_refused(self):
        tune = _afpx(self.root / "a.afpx", [[(90.0, 7.0, -1.0)]])
        for bad in ({}, {"T": "17"}, {"T": "17", "F": "90", "Q": 7.0, "G": -1.0}):
            with self.assertRaisesRegex(ValueError, "expect must hold"):
                self.apply(tune, [{"kind": "filter_slot", "channel": 0, "slot": 2, "G": -2.0,
                                   "expect": bad}])

    def test_common_eq_edits_carry_the_slot_they_were_made_for(self):
        import common_eq
        case = test_common_eq.CommonTests("test_cut_slots_and_routing")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.hardware()
        row = common_eq.command(case.a)
        self.assertTrue(row["plan_edits"])
        self.assertTrue(all(e["expect"]["T"] == "1" for e in row["plan_edits"]))
        self.assertEqual(row["afpx_sha256"], pipeline._sha256_file(case.a.afpx))


def sub_channel(cut=-10.0, delay=0):
    return ('<OC ON="1" CINV="0">'
            '<Fil T="15" F="80.00" Q="0.7" G="-24" dF="80" FN="1" I="0" FilBy="0"/>'
            '<Fil T="17" F="46.00" Q="4" G="%g" dF="46" FN="2" I="0" FilBy="0"/>'
            '<Fil T="1" F="50.00" Q="1" G="0" dF="50" FN="3" I="0" FilBy="0"/>'
            '<Vol T="15" L="1.0" i="0"/><T PM="1" P="0" T="%d"/></OC>' % (cut, delay))


def peq(slot, F, Q, G, channel=0):
    return {"kind": "filter_slot", "channel": channel, "slot": slot, "type_code": "17",
            "F": F, "Q": Q, "G": G}


class PlanReviewTests(ApplyCase):
    zone = {"no_boost": [{"lo_hz": 380, "hi_hz": 540, "channels": None, "reason": "body reflection"}],
            "max_boost_q": 3}

    def tune(self, bank=((1000.0, 2.0, -1.0),), guards=None):
        tune = _afpx(self.root / "t.afpx", [list(bank), list(bank)])
        if guards:
            pipeline.session_save(tune, {"guards": guards})
        return tune

    def subs(self):
        path = str(self.root / "subs.afpx")
        afpx._encode_unchecked("<ATF>" + sub_channel() * 2 + "</ATF>", path)
        return path

    def test_stacked_boosts_are_refused_and_a_trim_in_the_plan_clears_it(self):
        tune = self.tune()
        stack = [peq(3, 1500.0, 1.0, 5.0), peq(4, 1500.0, 1.0, 5.0)]
        with self.assertRaisesRegex(ValueError, "would peak at .*That will clip"):
            self.apply(tune, stack)
        self.assertFalse(self.out.exists())
        man = self.apply(tune, stack + [{"kind": "output_trim", "channel": 0, "trim_db": -6.0}])
        self.assertIn("Loud music may clip", " ".join(man["warnings"]))

    def test_sensible_cut_applies_without_a_warning_and_small_boost_only_warns(self):
        tune = self.tune()
        man = self.apply(tune, [peq(3, 500.0, 2.0, -3.0)])
        self.assertEqual(man["warnings"], [])
        self.assertEqual(man["review"]["guards"], "none recorded for this tune file")
        man = self.apply(tune, [peq(3, 500.0, 2.0, 2.0)])
        self.assertAlmostEqual(man["review"]["peaks"][0]["net_peak_dbfs"], 2.0, delta=0.3)
        self.assertEqual(len(man["warnings"]), 1)

    def test_existing_overload_does_not_block_a_cut(self):
        tune = self.tune(bank=((1500.0, 1.0, 6.0), (1500.0, 1.0, 6.0)))
        self.assertEqual(self.apply(tune, [peq(4, 1500.0, 2.0, -3.0)])["warnings"], [])

    def test_recorded_no_boost_zone_is_enforced_at_apply(self):
        tune = self.tune(guards=self.zone, bank=((450.0, 2.0, -4.0),))
        with self.assertRaisesRegex(ValueError, "380-540 Hz.*body reflection"):
            self.apply(tune, [peq(3, 450.0, 2.0, 3.0)])
        with self.assertRaisesRegex(ValueError, "380-540 Hz"):       # removing a cut lifts it too
            self.apply(tune, [{"kind": "filter_slot", "channel": 0, "slot": 2, "G": 0.0}])
        with self.assertRaisesRegex(ValueError, "max_boost_q 3"):
            self.apply(tune, [peq(3, 2500.0, 5.0, 2.0)])
        man = self.apply(tune, [peq(3, 450.0, 2.0, -1.0)])
        self.assertEqual((man["warnings"], man["review"]["guards"]), ([], "checked"))

    def test_voice_variants_check_guards_before_writing_anything(self):
        tune = self.tune(guards=self.zone)
        out = self.root / "vv"
        args = ("voice-variants", "--afpx", tune, "--out-dir", str(out), "--presence-channels", "0", "1",
                "--dsp-rate", "96000", "--presence-hz", "450", "--presence-db", "-1", "2")
        self.assertIn("body reflection", self.cli(*args, "--confirm", ok=False))
        self.assertIn("body reflection", self.cli(*args, ok=False))
        self.assertFalse(list(out.glob("*.afpx")) if out.exists() else [])
        r = self.cli(*args[:-3], "--presence-db", "-1", "--confirm")
        self.assertEqual(r["variants"][0]["review"]["guards"], "checked")

    def test_one_sided_edit_on_twin_subs_warns(self):
        edit = {"kind": "filter_slot", "slot": 1, "G": 0.0}
        man = self.apply(self.subs(), [dict(edit, channel=0)])
        self.assertRegex(" ".join(man["warnings"]), "ch0 and ch1 are sub outputs.*10.0 dB at 46 Hz")
        man = self.apply(self.subs(), [dict(edit, channel=0), dict(edit, channel=1)])
        self.assertNotIn("sub outputs", " ".join(man["warnings"]))

    def test_absurd_delay_is_refused_and_ms_is_shown(self):
        tune = self.tune()
        edit = {"kind": "delay_samples", "channel": 0}
        with self.assertRaisesRegex(ValueError, "10416.7 ms at 96 kHz.*samples, not ms"):
            self.apply(tune, [dict(edit, samples=1000000)])
        man = self.apply(tune, [dict(edit, samples=480)])
        self.assertEqual(man["review"]["delays"][0]["ms_at_hz"], {"48000": 10.0, "96000": 5.0})
        self.assertEqual(man["warnings"], [])
        man = self.apply(tune, [dict(edit, samples=1848)])
        self.assertIn("Confirm the DSP sample rate", " ".join(man["warnings"]))


if __name__ == "__main__":
    unittest.main()
