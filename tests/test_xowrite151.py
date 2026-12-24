"""v1.51.0 crossover_freq guards: tweeter floor, corner clashes, phase warning."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import afpx
import pipeline
import tunelib


def channel(number, hp, lp, hp_slope=24, lp_slope=24):
    return (
        '<OC ON="%d" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="0">'
        '<Fil T="17" F="500.00" Q="2.0" G="-2" dF="500" FN="0" I="0" FilBy="0"/>'
        '<Fil T="15" F="%.2f" Q="0.7" G="-%d" dF="5000" FN="30" I="0" FilBy="0"/>'
        '<Fil T="16" F="%.2f" Q="0.7" G="-%d" dF="150" FN="31" I="0" FilBy="0"/>'
        '<Vol T="15" L="0.5" i="0"/><T PM="4" P="0" T="209"/></OC>'
        % (number, lp, lp_slope, hp, hp_slope))


def tune(*channels):
    return '<ATF V="4.80b">%s</ATF>' % ''.join(channels)


LP, HP = 1, 2


class TweeterFloor(unittest.TestCase):
    def tweeter(self, slope=24, hp=2000):
        return tune(channel(0, hp, 20480, slope, 0))

    def test_corner_cannot_be_walked_down_in_steps(self):
        step1 = afpx.write_crossover_freq(self.tweeter(), 0, HP, 1200.0)
        with self.assertRaisesRegex(ValueError, "requires driver_fs_hz"):
            afpx.write_crossover_freq(step1, 0, HP, 600.0)
        with self.assertRaisesRegex(ValueError, "requires driver_fs_hz"):
            afpx.write_crossover_freq(step1, 0, HP, 1100.0)
        afpx.write_crossover_freq(step1, 0, HP, 1100.0, driver_fs_hz=900.0)

    def test_shallow_slope_needs_a_higher_corner(self):
        for slope, bad, good in ((24, 1090, 1110), (18, 1490, 1510), (12, 1990, 2010)):
            xml = self.tweeter(slope, 3000)
            with self.assertRaisesRegex(ValueError, "protection floor"):
                afpx.write_crossover_freq(xml, 0, HP, bad, driver_fs_hz=1000.0)
            afpx.write_crossover_freq(xml, 0, HP, good, driver_fs_hz=1000.0)
        with self.assertRaisesRegex(ValueError, "steeper"):
            afpx.write_crossover_freq(self.tweeter(6, 5000), 0, HP, 4000.0, driver_fs_hz=1000.0)

    def test_raising_and_ordinary_midbass_still_work(self):
        afpx.write_crossover_freq(self.tweeter(12, 1500), 0, HP, 1800.0, driver_fs_hz=1000.0)
        mid = tune(channel(0, 100, 2500, 12))
        afpx.write_crossover_freq(mid, 0, HP, 80.0, driver_fs_hz=60.0)
        dome = tune(channel(0, 1200, 5000))
        afpx.write_crossover_freq(dome, 0, HP, 900.0)

    def test_advisory_uses_the_same_rule(self):
        self.assertTrue(tunelib.hpf_excursion_risk(1000, 12, 1000)["excursion_risk"])
        self.assertTrue(tunelib.hpf_excursion_risk(5000, 6, 1000)["excursion_risk"])
        self.assertIsNone(tunelib.hpf_excursion_risk(80, 12, 60)["excursion_risk"])
        self.assertTrue(tunelib.hpf_excursion_risk(62, 12, 60)["excursion_risk"])


class CornerClashes(unittest.TestCase):
    MID = channel(0, 80, 2000)
    SUB = channel(1, 20, 80)

    def plan(self, edits):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        src, self.out = root / "src.afpx", root / "out.afpx"
        afpx._encode_unchecked(tune(self.MID, self.SUB), str(src))
        edits = [dict(e, id="e%d" % i) for i, e in enumerate(edits)]
        path = root / "plan.json"
        path.write_text(json.dumps({
            "version": 1, "source_path": str(src), "format": "afpx",
            "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
            "output_path": str(self.out), "edits": edits,
            "confirmations": {e["id"]: True for e in edits}}), encoding="utf-8")
        return pipeline.apply_plan(str(path))

    @staticmethod
    def move(ch, slot, F):
        return {"kind": "crossover_freq", "channel": ch, "slot": slot, "F": F}

    def test_silencing_corners_are_refused(self):
        for edit in (self.move(0, HP, 3000), self.move(0, LP, 40), self.move(0, LP, 100),
                     self.move(1, LP, 20.5)):
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "almost no output"):
                self.plan([edit])
            self.assertFalse(self.out.exists())

    def test_sub_low_pass_cannot_be_opened_up(self):
        with self.assertRaisesRegex(ValueError, "subwoofer"):
            self.plan([self.move(1, LP, 20000)])
        self.plan([self.move(1, LP, 120)])
        with self.assertRaisesRegex(ValueError, "subwoofer"):
            afpx.check_crossover_corners(tune(channel(0, 20, 150)), tune(channel(0, 20, 300)),
                                         {(0, LP)})
        afpx.check_crossover_corners(tune(channel(0, 80, 180)), tune(channel(0, 80, 300)),
                                     {(0, LP)})

    def test_pair_is_judged_after_all_edits(self):
        # Either edit order: only the finished pair of corners matters.
        self.plan([self.move(0, HP, 2500), self.move(0, LP, 6000)])

    def test_a_too_narrow_channel_may_be_widened(self):
        old, new = tune(channel(0, 1000, 1100)), tune(channel(0, 1000, 1300))
        self.assertTrue(afpx.check_crossover_corners(old, new, {(0, LP)}))
        with self.assertRaisesRegex(ValueError, "almost no output"):
            afpx.check_crossover_corners(new, old, {(0, LP)})

    def test_unreadable_old_corner_gives_a_warning_not_a_crash(self):
        old, new = tune(channel(0, 0, 2000)), tune(channel(0, 80, 2000))
        warnings = afpx.check_crossover_corners(old, new, {(0, HP)})
        self.assertIn("not worked out", warnings[0])

    def test_manifest_warns_about_phase_and_shared_eq(self):
        alone = self.plan([self.move(1, LP, 100)])["warnings"]
        self.assertEqual(len(alone), 1)
        self.assertIn("about 35 degrees at 80 Hz", alone[0])
        eq = {"kind": "filter_slot", "channel": 1, "slot": 0, "G": -3.0}
        mixed = self.plan([self.move(1, LP, 100), eq])["warnings"]
        self.assertIn("changes EQ together", mixed[-1])
        self.assertEqual(self.plan([eq])["warnings"], [])

    def test_phase_estimate_matches_the_filter_model(self):
        for slope, family in ((6, "BW"), (12, "LR"), (18, "BW"), (24, "LR"), (36, "LR")):
            for kind in ("hp", "lp"):
                H = [tunelib.crossover_H([80.0], kind, family, slope, hz, 96000)[0]
                     for hz in (80.0, 100.0)]
                want = tunelib.np.degrees(tunelib.np.angle(H[1] / H[0]))
                got = (afpx._crossover_phase_deg(80.0, 100.0, slope, kind == "hp")
                       - afpx._crossover_phase_deg(80.0, 80.0, slope, kind == "hp"))
                self.assertAlmostEqual((got - want + 180) % 360 - 180, 0.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
