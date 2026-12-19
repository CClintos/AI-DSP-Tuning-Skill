"""Unit and integration tests for v1.47.0 guarded crossover_freq writes."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import afpx
import pipeline


SYNTH_2WAY = (
    '<ATF V="4.80b">'
    '<OC ON="0" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="1">'
    '<Fil T="17" F="2800.00" Q="2.0" G="-2" dF="2500" FN="0" I="0" FilBy="0"/>'
    '<Fil T="1" F="1600.00" Q="4.3" G="0" dF="1600" FN="1" I="0" FilBy="0"/>'
    '<Fil T="15" F="20480.00" Q="1" G="0" dF="5000" FN="30" I="0" FilBy="0"/>'
    '<Fil T="16" F="2600.00" Q="0.7" G="-24" dF="150" FN="31" I="0" FilBy="0"/>'
    '<Vol T="15" L="0.5" i="0"/>'
    '<T PM="4" P="0" T="209"/>'
    '</OC>'
    '<OC ON="1" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="0">'
    '<Fil T="17" F="1800.00" Q="2.5" G="-3" dF="1600" FN="100" I="0" FilBy="0"/>'
    '<Fil T="1" F="2000.00" Q="4.3" G="0" dF="2000" FN="101" I="0" FilBy="0"/>'
    '<Fil T="15" F="2600.00" Q="0.7" G="-24" dF="5000" FN="130" I="0" FilBy="0"/>'
    '<Fil T="16" F="80.00" Q="0.7" G="-24" dF="150" FN="131" I="0" FilBy="0"/>'
    '<Vol T="15" L="0.65" i="0"/>'
    '<T PM="1" P="0" T="173"/>'
    '</OC>'
    '</ATF>'
)


class CrossoverFreq147Tests(unittest.TestCase):
    def test_write_and_verify_hp_and_lp_only_change_F(self):
        xml1 = afpx.write_crossover_freq(SYNTH_2WAY, 0, 3, 2200.0, driver_fs_hz=1200.0)
        res1 = afpx.verify_crossover_freq_write(SYNTH_2WAY, xml1, 0, 3, 2200.0)
        self.assertTrue(res1["pass"], res1["errors"])
        self.assertIn('F="2200.00"', afpx.filters(afpx.channel_blocks(xml1)[0])[3])
        self.assertIn('G="-24"', afpx.filters(afpx.channel_blocks(xml1)[0])[3])
        self.assertIn('HPi="31"', xml1)
        self.assertIn('T="209"', xml1)

        xml2 = afpx.write_crossover_freq(xml1, 1, 2, 2200.0)
        res2 = afpx.verify_crossover_freq_write(xml1, xml2, 1, 2, 2200.0)
        self.assertTrue(res2["pass"], res2["errors"])

        # Masked lint allows ONLY the explicitly listed crossover slots' F changes.
        lint_ok = afpx.roundtrip_lint_crossover_freq(
            SYNTH_2WAY, xml2, {(0, 3), (1, 2)}, expect_changed=2)
        self.assertTrue(lint_ok["pass"], lint_ok["errors"])
        # Default roundtrip_lint MUST still fail closed on changed crossovers.
        lint_default = afpx.roundtrip_lint(SYNTH_2WAY, xml2)
        self.assertFalse(lint_default["pass"])
        # Omitting one of the authorized slots fails closed.
        lint_miss = afpx.roundtrip_lint_crossover_freq(SYNTH_2WAY, xml2, {(0, 3)})
        self.assertFalse(lint_miss["pass"])

    def test_refusals_and_driver_fs_guards(self):
        # Non-crossover slot refused.
        with self.assertRaisesRegex(ValueError, "not a crossover"):
            afpx.write_crossover_freq(SYNTH_2WAY, 0, 0, 2200.0)
        # Disengaged crossover (G=0) refused.
        with self.assertRaisesRegex(ValueError, "not engaged"):
            afpx.write_crossover_freq(SYNTH_2WAY, 0, 2, 16000.0)
        # Bypassed crossover (FilBy="1") refused.
        bypassed = SYNTH_2WAY.replace(
            '<Fil T="16" F="2600.00" Q="0.7" G="-24" dF="150" FN="31" I="0" FilBy="0"/>',
            '<Fil T="16" F="2600.00" Q="0.7" G="-24" dF="150" FN="31" I="0" FilBy="1"/>',
        )
        with self.assertRaisesRegex(ValueError, "bypassed"):
            afpx.write_crossover_freq(bypassed, 0, 3, 2200.0, driver_fs_hz=1200.0)
        # HPF below 1.1 * Fs at -24 dB/oct refused.
        with self.assertRaisesRegex(ValueError, "driver protection floor"):
            afpx.write_crossover_freq(SYNTH_2WAY, 0, 3, 1300.0, driver_fs_hz=1200.0)
        # Tweeter HPF below 1200 Hz without Fs refused.
        with self.assertRaisesRegex(ValueError, "below 1200 Hz"):
            afpx.write_crossover_freq(SYNTH_2WAY, 0, 3, 1100.0)
        # Lowering >1 octave without Fs refused.
        with self.assertRaisesRegex(ValueError, ">1 octave"):
            afpx.write_crossover_freq(SYNTH_2WAY, 1, 3, 35.0)
        # Ordinary write_filter_slot STILL refuses crossover slots.
        with self.assertRaisesRegex(ValueError, "crossover.*refus"):
            afpx.write_filter_slot(SYNTH_2WAY, 0, 3, F=2200.0)

    def test_pipeline_apply_crossover_freq_plus_peq_and_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.afpx"
            out = root / "out.afpx"
            afpx._encode_unchecked(SYNTH_2WAY, str(src))
            sha = hashlib.sha256(src.read_bytes()).hexdigest()

            plan = {
                "version": 1,
                "source_path": str(src),
                "source_sha256": sha,
                "format": "afpx",
                "output_path": str(out),
                "edits": [
                    {"id": "xo-tw-hp", "kind": "crossover_freq", "channel": 0, "slot": 3, "F": 2200.0, "driver_fs_hz": 1200.0},
                    {"id": "xo-md-lp", "kind": "crossover_freq", "channel": 1, "slot": 2, "F": 2200.0},
                    {"id": "peq-tw", "kind": "filter_slot", "channel": 0, "slot": 1, "type_code": "17", "F": 3150.0, "Q": 3.0, "G": -1.0},
                ],
                "confirmations": {"xo-tw-hp": True, "xo-md-lp": True, "peq-tw": True},
            }
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")

            manifest = pipeline.apply_plan(str(plan_path))
            self.assertTrue(manifest["verification"]["roundtrip_lint"]["pass"])
            self.assertEqual(manifest["verification"]["roundtrip_lint"]["slots_changed"], 3)
            out_xml = afpx.decode(str(out))
            self.assertIn('F="2200.00"', afpx.filters(afpx.channel_blocks(out_xml)[0])[3])
            self.assertIn('F="2200.00"', afpx.filters(afpx.channel_blocks(out_xml)[1])[2])
            self.assertIn('F="3150.00"', afpx.filters(afpx.channel_blocks(out_xml)[0])[1])
            self.assertEqual(afpx.semantic_delay_key(SYNTH_2WAY), afpx.semantic_delay_key(out_xml))

            # Missing confirmation refuses.
            bad_conf = dict(plan, output_path=str(root / "out2.afpx"),
                            confirmations={"xo-tw-hp": False, "xo-md-lp": True, "peq-tw": True})
            with self.assertRaisesRegex(ValueError, "confirmation"):
                pipeline.validate_plan(bad_conf, str(src))

            # No-op F refuses.
            noop = dict(plan, output_path=str(root / "out3.afpx"),
                        edits=[{"id": "xo-noop", "kind": "crossover_freq", "channel": 0, "slot": 3, "F": 2600.0}],
                        confirmations={"xo-noop": True})
            with self.assertRaisesRegex(ValueError, "no-op"):
                pipeline.validate_plan(noop, str(src))

            # Mixing crossover_freq (EQ-domain) with delay_samples (phase-domain) refuses.
            mixed = dict(plan, output_path=str(root / "out4.afpx"),
                         edits=[
                             {"id": "xo-tw-hp", "kind": "crossover_freq", "channel": 0, "slot": 3, "F": 2200.0, "driver_fs_hz": 1200.0},
                             {"id": "del-tw", "kind": "delay_samples", "channel": 0, "samples": 240},
                         ],
                         confirmations={"xo-tw-hp": True, "del-tw": True})
            with self.assertRaisesRegex(ValueError, "phase-domain and EQ-domain"):
                pipeline.validate_plan(mixed, str(src))


if __name__ == "__main__":
    unittest.main()
