"""Release review of the write path. Synthetic tunes only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))

import afpx  # noqa: E402
import budget  # noqa: E402
import hardware_inspect  # noqa: E402
import pipeline  # noqa: E402
from tests.test_applyreview151 import ApplyCase, peq  # noqa: E402

FREE = 8            # slots 0..7 are free, then the low-pass and the high-pass
LP, HP = FREE, FREE + 1


def channel(hp=0, lp=0, slope=24, level="0.35", slots=None, hp_type="16"):
    tags = []
    for i in range(FREE):
        t, f, q, g = (slots or {}).get(i, ("1", 100.0 * (i + 1), 4.3, 0))
        df = {0: 25, FREE - 1: 20000}.get(i, 100 * (i + 1))
        tags.append('<Fil T="%s" FN="%d" dF="%d" F="%.2f" Q="%g" I="0" G="%g"/>' % (t, i, df, f, q, g))
    tags.append('<Fil T="15" FN="30" dF="5000" F="%.2f" Q="1" I="0" G="%g"/>'
                % (lp or 20480, -slope if lp else 0))
    tags.append('<Fil T="%s" FN="31" dF="150" F="%.2f" Q="0.7" I="0" G="%g"/>'
                % (hp_type, hp or 20, -slope if hp else 0))
    return ('<OC ON="1" CINV="0" HPi="31" LPi="30" hpBy="0" lpBy="0" EqBy="0">%s'
            '<Vol T="15" i="0" L="%s"/><T T="0" PM="4" P="0"/></OC>' % ("".join(tags), level))


class ReviewCase(ApplyCase):
    def tune(self, *channels):
        path = str(self.root / "t.afpx")
        afpx._encode_unchecked("<ATF>" + "".join(channels) + "</ATF>", path)
        return path

    def refused(self, tune, edits, text):
        before = Path(tune).read_bytes()
        with self.assertRaisesRegex(ValueError, text):
            self.apply(tune, edits)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.root.glob(".tune-plan-*")), [])
        self.assertEqual(Path(tune).read_bytes(), before)


class DriverProtection(ReviewCase):
    def test_boosts_below_the_high_pass_are_not_missed(self):
        tune = self.tune(channel(hp=2000))
        stack = [peq(i, 1000.0, 3.0, 6.0) for i in range(1, 6)]
        self.refused(tune, stack, "stacked boosts add .* below the 2000 Hz high-pass")
        man = self.apply(tune, stack[:1])
        self.assertEqual(len(man["warnings"]), 1)
        self.assertIn("boosts 1000 Hz by 6.0 dB, below the 2000 Hz high-pass", man["warnings"][0])

    def test_stacked_boosts_just_below_the_high_pass_are_not_missed(self):
        # narrow bands between 0.8 x the corner and the corner
        self.refused(self.tune(channel(hp=2000)), [peq(i, 1800.0, 15.0, 6.0) for i in range(1, 6)],
                     "would peak at .* near 1800 Hz")

    def test_a_bass_shelf_is_allowed_on_a_sub_with_a_rumble_filter(self):
        shelf = {"kind": "filter_slot", "channel": 0, "slot": 0}
        tune = self.tune(channel(30, 80, level="0.3", slots={0: ("3", 60.0, 0.7, 4),
                                                             3: ("17", 35.0, 1.4, 3)}))
        self.assertEqual(self.apply(tune, [dict(shelf, G=5.0)])["warnings"], [])
        # boosts aimed below the filter are still caught
        tune = self.tune(channel(30, 80, level="0.3"))
        man = self.apply(tune, [peq(1, 21.0, 3.0, 6.0)])
        self.assertIn("below the 30 Hz high-pass", " ".join(man["warnings"]))
        self.refused(tune, [peq(i, 21.0, 3.0, 6.0) for i in (1, 2, 3)], "stacked boosts")

    def test_a_stack_already_in_the_tune_is_named_with_its_old_value(self):
        tune = self.tune(channel(hp=2000, slots={1: ("17", 1000.0, 3.0, 6), 2: ("17", 1000.0, 3.0, 3)}))
        self.refused(tune, [peq(4, 2500.0, 1.0, 2.0)], r"it was \+9\.0\), below the 2000 Hz high-pass")
        self.assertEqual(self.apply(tune, [dict(kind="filter_slot", channel=0, slot=2,
                                                type_code="1")])["warnings"], [])

    def test_ordinary_eq_near_the_high_pass_stays_quiet(self):
        tune = self.tune(channel(hp=2000, slots={2: ("17", 1800.0, 2.0, -6.0)}))
        for edits in ([peq(1, 2400.0, 1.5, 3.0)], [peq(1, 1000.0, 3.0, -6.0)],
                      [{"kind": "filter_slot", "channel": 0, "slot": 2, "type_code": "1"}]):
            self.assertEqual(self.apply(tune, edits)["warnings"], [])

    def test_a_damaged_session_file_is_named(self):
        tune = self.tune(channel(hp=2000))
        Path(pipeline.session_path(tune)).write_text("{")
        self.refused(tune, [peq(1, 3000.0, 1.0, -2.0)], "cannot read session file .*tuner_session.json")

    def test_a_filter_type_the_tool_does_not_know_is_left_alone(self):
        tune = self.tune(channel(hp=2000, hp_type="10"))
        for edit in ({"type_code": "1"}, {"type_code": "17", "F": 3000.0, "Q": 1.0, "G": -2.0}):
            self.refused(tune, [dict(edit, kind="filter_slot", channel=0, slot=HP)],
                         "may be a crossover")

    def test_leaving_out_fs_does_not_get_round_the_slope_rule(self):
        move = {"kind": "crossover_freq", "channel": 0, "slot": HP, "F": 2500.0}
        for extra in ({}, {"driver_fs_hz": 1000.0}):
            self.refused(self.tune(channel(hp=4000, slope=6)), [dict(move, **extra)], "steeper slope")
        for slope in (12, 18, 24, 36, 48):
            tune = self.tune(channel(hp=4000, slope=slope))
            self.assertIn("no driver resonance (Fs) was given",
                          " ".join(self.apply(tune, [move])["warnings"]))
            man = self.apply(tune, [dict(move, driver_fs_hz=1000.0)])
            self.assertEqual(len(man["warnings"]), 1)      # the phase line only

    def test_a_pair_moved_together_gets_one_line_per_move(self):
        tune = self.tune(channel(hp=2000), channel(hp=2000), channel(80, 2000), channel(80, 2000))
        man = self.apply(tune, [{"kind": "crossover_freq", "channel": c, "slot": s, "F": 2200.0}
                                for c, s in ((0, HP), (1, HP), (2, LP), (3, LP))])
        self.assertEqual([w.split(" from")[0] for w in man["warnings"]],
                         ["ch0, ch1: moving the high-pass", "ch2, ch3: moving the low-pass"])

    def test_a_shelf_or_all_pass_that_replaces_a_filter_is_flagged(self):
        def edit(slot, code, q, g):
            return [{"kind": "filter_slot", "channel": 0, "slot": slot, "type_code": code,
                     "F": 9000.0, "Q": q, "G": g}]
        for slot, held, new in ((FREE - 1, ("17", 9000.0, 2.0, -3.0), ("4", 0.7, -1.0)),
                                (3, ("20", 1800.0, 2.0, 0), ("20", 0.7, 0.0))):
            man = self.apply(self.tune(channel(hp=2000, slots={slot: held})), edit(slot, *new))
            self.assertIn("replaces an active filter", " ".join(man["warnings"]))
        # a shelf slot at 0 dB does nothing, so filling it replaces nothing
        flat = self.tune(channel(hp=2000, slots={FREE - 1: ("4", 9000.0, 0.7, 0)}))
        self.assertEqual(self.apply(flat, edit(FREE - 1, "4", 0.7, -1.0))["warnings"], [])


class VoiceAndBudget(ReviewCase):
    def test_a_refused_voice_set_writes_none_of_its_files(self):
        full = channel(lp=80, level="0.3", slots={0: ("3", 80.0, 0.7, 6)})
        flat = channel(lp=80)
        near = channel(lp=80, level="0.3", slots={0: ("3", 80.0, 0.7, 5.5)})
        for sub, steps, text, stale in ((full, ("-1", "1"), r"its limit is \+6 dB", None),
                                        (near, ("0.5", "1", "2"), r"a \+1 dB step does not fit", None),
                                        (flat, ("-1", "1"), "cannot be read as a list", "voice_variants.json"),
                                        (flat, ("1", "1.1"), "round to the same variant", None),
                                        (flat, ("-1", "1"), "already exists", "bass+1.00dB.afpx")):
            out = self.root / ("v%d" % len(list(self.root.glob("v*"))))
            out.mkdir()
            if stale:
                (out / stale).write_bytes(b"mine")
            args = pipeline.build_parser().parse_args(
                ["voice-variants", "--afpx", self.tune(sub), "--bass-db", *steps, "--bass-channels", "0",
                 "--out-dir", str(out), "--confirm"])
            with self.assertRaisesRegex(ValueError, text):
                pipeline.voice_variants(args)
            self.assertEqual([p.name for p in out.iterdir()], [stale] if stale else [])

    def test_a_channel_turned_right_down_is_named_not_a_crash(self):
        margins = budget.channel_margins(self.tune(channel(hp=2000, level="0"), channel(hp=2000)))
        group = {"name": "tweeters", "sensitivity_db_1w": 90, "rated_w": 50, "amp_w": 100,
                 "distances_m": [1.0, 1.1], "channels": [0, 1]}
        with self.assertRaisesRegex(ValueError, r"channel\(s\) \[0\] are turned right down"):
            budget.peak_budget({"groups": [group]}, margins=margins)


class InspectTests(ReviewCase):
    def test_a_bypassed_all_pass_is_listed(self):
        xml = afpx.decode(self.tune(channel(hp=2000, slots={3: ("20", 900.0, 2.0, 0)})))
        self.assertEqual(hardware_inspect.inventory(xml)["bypassed_filters"], [])
        off = xml.replace('T="20"', 'FilBy="1" T="20"')
        self.assertEqual([(b["slot"], b["type"]) for b in hardware_inspect.inventory(off)["bypassed_filters"]],
                         [(3, "allpass2")])


if __name__ == "__main__":
    unittest.main()
