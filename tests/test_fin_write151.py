"""The write path with all its 1.51 checks together. Synthetic tunes only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))

import afpx  # noqa: E402
import hardware_inspect  # noqa: E402
from tests.test_applyreview151 import ApplyCase, peq  # noqa: E402

CHANNEL = ('<OC ON="1" CINV="0" hpBy="0" lpBy="0" EqBy="0">'
           '<Fil T="16" F="80.00" Q="0.7" G="-24" dF="80" FN="1" I="0"/>'
           '<Fil T="1" F="1000.00" Q="4.3" G="%s" dF="1000" FN="2" I="0"/>'
           '<Fil T="1" F="2000.00" Q="1" G="0" dF="2000" FN="3" I="0"/>'
           '<Vol T="15" L="1.0" i="0"/><T PM="4" P="0" T="0"/></OC>')


class WritePathTests(ApplyCase):
    def tune(self, gain="0"):
        path = str(self.root / "t.afpx")
        afpx._encode_unchecked("<ATF>" + (CHANNEL % gain) * 2 + "</ATF>", path)
        return path

    def test_headroom_does_not_hide_graphic_eq_boost(self):
        man = self.apply(self.tune("6"), [peq(2, 1000.0, 2.0, 5.0)])
        row = man["review"]["peaks"][0]
        self.assertAlmostEqual(row["net_peak_with_graphic_eq_dbfs"], 11.0, delta=0.2)
        self.assertIn("leaves out 1 graphic-EQ band with gain. If they play, the peak is +11.0",
                      " ".join(man["warnings"]))

    def test_ordinary_edits_apply_quietly(self):
        tune = self.tune()
        for edits in ([peq(2, 1500.0, 2.0, -3.0),
                       {"kind": "output_trim", "channel": 1, "trim_db": -1.0}],
                      [{"kind": "delay_samples", "channel": 0, "samples": 100},
                       {"kind": "phase_rotation", "channel": 1, "degrees": 22.5}]):
            man = self.apply(tune, edits)
            self.assertEqual(man["warnings"], [])
            self.assertTrue(man["verification"]["roundtrip_lint"]["pass"])

    def test_crossover_and_trim_lint_accepts_only_what_was_confirmed(self):
        tune = self.tune()
        man = self.apply(tune, [
            {"kind": "crossover_freq", "channel": 0, "slot": 0, "F": 100.0},
            {"kind": "output_trim", "channel": 0, "trim_db": -1.0}])
        self.assertEqual(len(man["warnings"]), 1)
        old, new = afpx.decode(tune), afpx.decode(man["output_path"])

        def lint(xml, trim):
            return afpx.roundtrip_lint_crossover_freq(
                old, xml, {(0, 0)}, expect_changed=1, allow_trim=trim)["pass"]
        self.assertTrue(lint(new, {0: -1.0}))
        self.assertFalse(lint(new, None))
        self.assertFalse(lint(new, {0: -2.0}))
        for a, b in (('hpBy="0"', 'hpBy="1"'), ('EqBy="0"', 'EqBy="1"'), ('CINV="0"', 'CINV="1"')):
            self.assertFalse(lint(new.replace(a, b, 1), {0: -1.0}))

    def test_hardware_inspect_names_a_bypassed_high_pass(self):
        xml = afpx.decode(self.tune())
        self.assertEqual(hardware_inspect.inventory(xml)["bypassed_filters"], [])
        row = hardware_inspect.inventory(xml.replace('hpBy="0"', 'hpBy="1"', 1))
        self.assertEqual([(b["channel"], b["slot"], b["f_hz"]) for b in row["bypassed_filters"]],
                         [(0, 0, 80.0)])
        self.assertIn("does not protect its driver", row["bypassed_note"])


if __name__ == "__main__":
    unittest.main()
