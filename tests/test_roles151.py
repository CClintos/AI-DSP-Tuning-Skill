"""Tests for v1.51: outputs umik-audit cannot match to a speaker are named, never ignored."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import afpx
import zero_loopback as zl

F = zl.f_grid()
TWO_WAY = [(2000, None), (2000, None), (80, 2000), (80, 2000), (300, 1800), (300, 1800), (20, 80), (20, 80), (None, None)]
OPEN_MIDS = TWO_WAY[:2] + [(80, 4500), (80, 4500)] + TWO_WAY[4:]
THREE_WAY = [(3500, None), (3500, None), (350, 3500), (350, 3500), (80, 350), (80, 350), (20, 80), (20, 80)]
MID_CUT = {2: [(1000, 1.0, -6.0)], 3: [(1000, 1.0, -6.0)]}
NAMES = {0: "Front L Tweeter", 1: "Front R Tweeter", 2: "Front L Mid", 3: "Front R Mid", 4: "Rear L", 5: "Rear R"}


def _tune(xo, peq=None, polarity=None, delay=None, level=None, bypass=()):
    out = []
    for i, (hp, lp) in enumerate(xo):
        fil = "".join(f'<Fil T="{t}" F="{f or 1000}" Q="0.7" G="{-24 if f else 0}" FilBy="0"/>' for t, f in (("16", hp), ("15", lp)))
        fil += "".join(f'<Fil T="17" F="{f}" Q="{q}" G="{g}" FilBy="{int(i in bypass)}"/>' for f, q, g in (peq or {}).get(i, []))
        # rear fill is late, as in a real two-way car with rears
        t = (delay or {}).get(i, 1700 if hp == 300 else 200)
        out.append(f'<OC ON="{i}" CINV="{int(i in (polarity or ()))}">{fil}<Vol L="{(level or {}).get(i, 1.0)}"/>'
                   f'<T PM="4" P="0" T="{t}"/></OC>')
    return "<ATF>" + "".join(out) + "</ATF>"


class UnmappedChannelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def tune(self, name, *args, **kw):
        path = self.dir / name
        afpx._encode_unchecked(_tune(*args, **kw), str(path))
        return str(path)

    def audit(self, xo, base=None, **cand):
        caps = self.dir / "caps"
        caps.mkdir(exist_ok=True)

        def write(name, power):
            body = "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, 10 * np.log10(power + 1e2)))
            (caps / f"{name}.txt").write_text("* Dated: Dec 22, 2026, 10:15:00 PM\n" + body, encoding="utf-8")
        chs = afpx.channels(_tune(xo))
        p = [np.abs(zl._channel_complex_H(F, c, 0.0)) ** 2 * 1e7 for c in chs[:8]]
        write("Ambient", np.zeros_like(F))
        for i, name in NAMES.items():
            write(name, p[i])
        write("Subwoofer", 4 * p[6])
        write("System Sum", sum(p[:6]) + 4 * p[6])
        ref = self.tune("ref.afpx", xo, **(base or {}))
        rep = zl.command(SimpleNamespace(afpx=ref, dir=str(caps), candidate=[self.tune("cand.afpx", xo, **cand)]))
        return rep, rep["sections"]["candidates"]["cand.afpx"]

    def test_mapped_eq_change_is_still_scored(self):
        rep, row = self.audit(TWO_WAY, peq=MID_CUT)
        self.assertEqual(row["status"], "PREDICTED")
        now = rep["sections"]["tone_scores"]["current"]["uncorrelated_noise"]
        self.assertNotEqual(row["tone"]["uncorrelated_noise"], now)
        cmap = rep["sections"]["channel_map"]
        self.assertEqual(cmap["roles"], {"fl_tw": 0, "fr_tw": 1, "fl_mid": 2, "fr_mid": 3, "rl": 4, "rr": 5, "sub": [6, 7]})
        self.assertEqual(cmap["unmapped"], {})
        self.assertNotIn("warnings", cmap)

    def test_change_on_the_second_sub_only_is_not_scored(self):
        for change in ({"polarity": (7,)}, {"peq": {7: [(40, 1.0, 6.0)]}}, {"delay": {7: 500}}, {"level": {7: 0.5}}):
            with self.subTest(change=change):
                _rep, row = self.audit(TWO_WAY, **change)
                self.assertEqual(row["status"], "NOT_SCORED")
                self.assertTrue(any("ch7" in d for d in row["differences"]))
                self.assertNotIn("tone", row)

    def test_the_same_edit_on_both_subs_is_scored(self):
        _rep, row = self.audit(TWO_WAY, peq={6: [(40, 1.0, -3.0)], 7: [(40, 1.0, -3.0)]})
        self.assertEqual(row["status"], "PREDICTED")
        self.assertIn("tone", row)

    def test_a_bypassed_filter_is_a_change(self):
        _rep, row = self.audit(TWO_WAY, base={"peq": MID_CUT}, peq=MID_CUT, bypass=(2,))
        self.assertEqual(row["status"], "NOT_SCORED")
        self.assertTrue(any("ch2" in d and "bypass" in d for d in row["differences"]))

    def test_an_edit_to_a_bypassed_filter_is_not_scored_as_live(self):
        deeper = {2: [(1000, 1.0, -9.0)]}
        for base, cand in (({"peq": MID_CUT}, {"peq": {**MID_CUT, **deeper}, "bypass": (2,)}),
                           ({"peq": {2: [(1000, 1.0, 0)]}}, {"peq": deeper, "bypass": (2,)})):
            with self.subTest(base=base):
                _rep, row = self.audit(TWO_WAY, base=base, **cand)
                self.assertEqual(row["status"], "NOT_SCORED")
                self.assertTrue(any("ch2" in d and "bypass" in d for d in row["differences"]))

    def test_tweeters_with_no_crossover_are_named_and_not_scored(self):
        rep, row = self.audit([(None, None)] * 2 + TWO_WAY[2:8], peq=MID_CUT)
        self.assertEqual(set(rep["sections"]["channel_map"]["unmapped"]), {"ch0", "ch1"})
        self.assertEqual(row["status"], "NOT_SCORED")
        self.assertNotIn("tone", row)

    def test_mids_with_a_high_low_pass_are_named_not_ignored(self):
        rep, row = self.audit(OPEN_MIDS, peq=MID_CUT)
        self.assertEqual(row["status"], "NOT_SCORED")
        self.assertTrue(any("ch2" in d for d in row["differences"]))
        self.assertEqual({"ch2", "ch3"} & set(rep["sections"]["channel_map"]["unmapped"]), {"ch2", "ch3"})
        self.assertTrue(any("ch2" in w for w in rep["captures"]["warnings"]))
        self.assertIn("ch2_unknown", rep["sections"]["eq_health"])

    def test_no_score_when_a_front_speaker_is_not_matched(self):
        _rep, row = self.audit(OPEN_MIDS, peq={0: [(5000, 1.0, -3.0)], 1: [(5000, 1.0, -3.0)]})
        self.assertEqual(row["status"], "NOT_SCORED")
        self.assertNotIn("tone", row)

    def test_three_way_front_gives_no_mid_advice_for_the_midbass(self):
        for late in (200, 760):
            with self.subTest(delay=late):
                delay = {2: late, 3: late}
                rep, row = self.audit(THREE_WAY, base={"delay": delay}, delay=delay, peq=MID_CUT)
                self.assertNotIn("acoustic_xo", rep["sections"])
                self.assertEqual(row["status"], "NOT_SCORED")
                cmap = rep["sections"]["channel_map"]
                self.assertNotIn("fl_mid", cmap["roles"])
                self.assertNotIn("rl", cmap["roles"])
                self.assertIn("3-way", cmap["warnings"][0])

    def test_three_way_midbass_is_still_the_one_that_meets_the_sub(self):
        a = self.tune("a.afpx", THREE_WAY)
        b = self.tune("b.afpx", THREE_WAY, delay={6: 296, 7: 296})
        step, why = zl.sub_step_between_tunes(F, a, b, 96000.0)
        self.assertIsNone(why)
        self.assertAlmostEqual(float(np.interp(80.0, F, step)), -2 * np.pi * 80.0 * 96 / 96000.0, places=2)

    def test_mono_reference_names_a_second_sub_change(self):
        a = self.tune("a.afpx", TWO_WAY)
        b = self.tune("b.afpx", TWO_WAY, polarity=(7,))
        self.assertIn("ch7", zl._mono_ref_source(F, a, b, 96000.0))
        self.assertNotIn("ROUGH", zl._mono_ref_source(F, a, a, 96000.0))


if __name__ == "__main__":
    unittest.main()
