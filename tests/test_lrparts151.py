"""Tests for v1.51.1: a good left/right edit must not hide a bad one beside it, and the guide gives the
Q limits the EQ health check uses. Made-up curves only."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

import numpy as np

SKILL = Path(__file__).resolve().parents[1] / "helix-rew-tuner"
if str(SKILL / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL / "scripts"))

import afpx
import pipeline
import session_checks as sc
import tunelib
import zero_loopback as zl

F = np.geomspace(20.0, 20000.0, 1200)
ZERO = np.zeros_like(F)
DATES = ("2026-01-10", "2026-02-10")


def _bump(hz, db, width_oct, f=F):
    return db * np.exp(-0.5 * (np.log2(f / hz) / width_oct) ** 2)


def _bell(hz, q, gain, f=F):
    return 20 * np.log10(np.abs(tunelib.peaking_H(f, hz, q, gain, fs=96000.0)))


def _error(f=F):
    """Left minus right on two dates: a dip on the left at 4600 Hz, and a small lift at 3200 Hz."""
    return {d: _bump(4600.0, dip, 0.12, f) + _bump(3200.0, lift, 0.12, f)
            for d, dip, lift in zip(DATES, (-6.0, -5.5), (0.6, 0.8))}


def _sessions(left_minus_right):
    return [{"date": d, "left_db": 75.0 + e, "right_db": np.full_like(e, 75.0)} for d, e in left_minus_right.items()]


# Both cut the right side. The first fits the dip on the left; the second cuts where left is already louder.
GOOD, BAD = (4600.0, 3.0, -2.5), (3200.0, 2.5, -1.6)


class JoinedEditTests(unittest.TestCase):
    def judge(self, *bells, error=None, **kw):
        right = sum((_bell(*b) for b in bells), ZERO)
        return sc.lr_edit_verdict(F, _sessions(error or _error()), ZERO, right, **kw)

    def test_the_bad_edit_alone_holds(self):
        r = self.judge(BAD)
        self.assertEqual((r["status"], r["regions"][0]["verdict"]), ("HOLD", "NOT_REPEATED"))

    def test_the_good_edit_alone_passes(self):
        r = self.judge(GOOD)
        self.assertEqual(r["status"], "SUPPORTED")
        self.assertNotIn("note", r)
        self.assertNotIn("worst_part", r["regions"][0])

    def test_together_they_hold_and_the_bad_part_is_named(self):
        r = self.judge(GOOD, BAD)
        self.assertEqual(len(r["regions"]), 1)      # the two edits run together
        region = r["regions"][0]
        self.assertLess(max(region["lr_error_change_db"].values()), -0.3)      # one figure hides the bad one
        self.assertEqual((r["status"], region["verdict"]), ("HOLD", "PART_WORSE"))
        lo, hi = region["worst_part"]["band_hz"]
        self.assertTrue(2500.0 < lo < 3200.0 < hi < 4000.0, (lo, hi))
        self.assertAlmostEqual(np.log2(hi / lo), 0.5, delta=0.02)
        self.assertEqual(set(region["worst_part"]["lr_error_change_db"]), set(DATES))
        self.assertGreater(min(region["worst_part"]["lr_error_change_db"].values()), 1.5)
        self.assertIn("worst_part", r["note"])

    def test_the_answer_is_the_same_on_the_grid_umik_audit_uses(self):
        g = zl.f_grid()
        for bells, want in (((GOOD,), "SUPPORTED"), ((BAD,), "HOLD"), ((GOOD, BAD), "HOLD")):
            right = sum(_bell(*b, f=g) for b in bells)
            self.assertEqual(sc.lr_edit_verdict(g, _sessions(_error(g)), 0.0 * g, right)["status"], want, bells)

    def test_a_part_that_gets_worse_on_one_date_only_still_holds(self):
        error = _error()
        error[DATES[0]] = _bump(4600.0, -6.0, 0.12) + _bump(3200.0, -3.0, 0.2)      # here the second cut helps
        part = self.judge(GOOD, BAD, error=error)["regions"][0]
        self.assertEqual(part["verdict"], "PART_WORSE")
        self.assertLess(part["worst_part"]["lr_error_change_db"][DATES[0]], 0.0)
        self.assertGreater(part["worst_part"]["lr_error_change_db"][DATES[1]], 0.5)

    def test_the_last_half_octave_of_a_region_is_judged_too(self):
        # A flat +1 dB edit from 2 to 4.5 kHz, on an error that turns against it only near the top.
        inside = (F >= 2000.0) & (F <= 4500.0)
        error = {d: np.where((F > 1500.0) & (F < 6000.0), 3.0 * np.log2(F / hz), 0.0)
                 for d, hz in zip(DATES, (3900.0, 3800.0))}
        region = sc.lr_edit_verdict(F, _sessions(error), np.where(inside, 1.0, 0.0), ZERO)["regions"][0]
        self.assertLess(max(region["lr_error_change_db"].values()), -0.3)
        self.assertEqual(region["verdict"], "PART_WORSE")
        self.assertEqual(region["worst_part"]["band_hz"][1], round(float(F[inside][-1]), 0))

    def test_with_one_date_the_bad_part_is_named_before_anyone_measures_again(self):
        r = self.judge(GOOD, BAD, error={DATES[0]: _error()[DATES[0]]})
        self.assertEqual((r["status"], r["regions"][0]["verdict"]), ("NEEDS_ANOTHER_DATE", "NEEDS_ANOTHER_DATE"))
        self.assertIn("worst_part", r["regions"][0])
        self.assertIn("Another date will not clear it", r["note"])

    def test_captures_without_a_date_are_not_judged(self):
        s = [dict(x, date=None) for x in _sessions(_error())]
        r = sc.lr_edit_verdict(F, s, ZERO, _bell(*GOOD) + _bell(*BAD))
        self.assertEqual((r["status"], r["dates"]), ("NEEDS_ANOTHER_DATE", []))


class OrdinaryEditTests(unittest.TestCase):
    """The margin has to let through one bell that fits its error."""

    def test_single_bells_that_fit_the_error_still_pass(self):
        ripple = 0.4 * np.sin(2.0 * np.pi * np.log2(F / 100.0) / 0.7)
        for hz in (160.0, 500.0, 1500.0, 4600.0, 8000.0):
            for q in (1.0, 2.0, 4.0):
                for gain in (-2.5, -3.5, -5.0):
                    with self.subTest(hz=hz, q=q, gain=gain):
                        cut = _bell(hz, q, gain)
                        s = _sessions({DATES[0]: -1.5 * cut + ripple, DATES[1]: -1.2 * cut - ripple})
                        self.assertEqual(sc.lr_edit_verdict(F, s, cut, ZERO)["status"], "SUPPORTED")

    def test_the_margin_allows_a_small_overshoot_and_not_a_large_one(self):
        # A Q 3 error and one cut that is too broad for it, so the cut's skirts over-correct either side.
        def judge(q, **kw):
            s = _sessions({d: k * _bell(4600.0, 3.0, 4.0) for d, k in zip(DATES, (1.2, 1.1))})
            r = sc.lr_edit_verdict(F, s, _bell(4600.0, q, -4.0), ZERO, **kw)
            self.assertLess(max(r["regions"][0]["lr_error_change_db"].values()), -0.3)      # helps overall
            return r
        small = judge(1.2, max_part_loss_db=0.0)["regions"][0]["worst_part"]["lr_error_change_db"]
        self.assertTrue(0.3 < max(small.values()) < 0.5, small)
        self.assertEqual(judge(1.2)["status"], "SUPPORTED")
        self.assertEqual((judge(1.0)["status"], judge(1.0)["regions"][0]["verdict"]), ("HOLD", "PART_WORSE"))


class CandidateReportTests(unittest.TestCase):
    """The same three edits through the command that uses the rule."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.grid = zl.f_grid()

    def tune(self, name, right_tweeter=()):
        body = ""
        for i, (hp, lp) in enumerate([(2000, None), (2000, None), (80, 2000), (80, 2000), (20, 80)]):
            fil = "".join(f'<Fil T="{t}" F="{hz or 1000}" Q="0.7" G="{-24 if hz else 0}" FilBy="0"/>'
                          for t, hz in ((16, hp), (15, lp)))
            fil += "".join(f'<Fil T="17" F="{hz}" Q="{q}" G="{g}" FilBy="0"/>' for hz, q, g in right_tweeter if i == 1)
            body += f'<OC ON="{i}" CINV="0">{fil}<Vol L="1.0"/><T PM="4" P="0" T="200"/></OC>'
        path = self.dir / name
        afpx._encode_unchecked(f"<ATF>{body}</ATF>", str(path))
        return str(path)

    def session(self, name, dated, left_minus_right):
        folder = self.dir / name
        folder.mkdir()
        power = [np.abs(zl._channel_complex_H(self.grid, c, 0.0)) ** 2 * 1e7
                 for c in afpx.channels(afpx.decode(self.tune("ref.afpx")))]
        for i in (0, 2):
            power[i] = power[i] * 10.0 ** (left_minus_right / 10.0)
        for cap, p in {"Front L Tweeter": power[0], "Front R Tweeter": power[1], "Front L Mid": power[2],
                       "Front R Mid": power[3], "Subwoofer": power[4], "System Sum": sum(power)}.items():
            (folder / f"{cap}.txt").write_text(f"* Dated: {dated}, 8:00:00 PM\n" + "".join(
                f"{a:.3f} {b:.3f}\n" for a, b in zip(self.grid, 10.0 * np.log10(p + 1e2))), encoding="utf-8")
        return str(folder)

    def test_umik_audit_holds_the_candidate_and_names_the_part(self):
        now, before = (self.session(n, d, e) for n, d, e in zip(
            ("feb", "jan"), ("Feb 10, 2026", "Jan 10, 2026"), reversed(list(_error(self.grid).values()))))
        ref = self.tune("ref.afpx")
        argv = ["umik-audit", "--afpx", ref, "--dir", now, "--lr-session", before, ref, "--dsp-rate", "96000"]
        for name, bells in (("good", (GOOD,)), ("bad", (BAD,)), ("both", (GOOD, BAD))):
            argv += ["--candidate", self.tune(f"{name}.afpx", bells)]
        rep = json.loads(json.dumps(zl.command(pipeline.build_parser().parse_args(argv))))
        got = {k: v["lr_edit"] for k, v in rep["sections"]["candidates"].items()}
        self.assertEqual({k: v["status"] for k, v in got.items()},
                         {"good.afpx": "SUPPORTED", "bad.afpx": "HOLD", "both.afpx": "HOLD"})
        region = got["both.afpx"]["regions"][0]
        self.assertEqual((region["verdict"], got["both.afpx"]["dates"]), ("PART_WORSE", list(DATES)))
        self.assertTrue(region["worst_part"]["band_hz"][0] < 3200 < region["worst_part"]["band_hz"][1])


class GuideTests(unittest.TestCase):
    GUIDE = " ".join((SKILL / "references" / "polarity_flip_audit.md").read_text(encoding="utf-8").split())

    def test_the_guide_gives_the_q_limits_the_health_check_uses(self):
        m = re.search(r"Above 2 kHz it lists boosts over Q ([\d.]+\d) and cuts over Q ([\d.]*\d)", self.GUIDE)
        self.assertIsNotNone(m, "the guide no longer states the Q limits above 2 kHz")
        for gain, limit in ((2.0, float(m[1])), (-3.0, float(m[2]))):
            for q, listed in ((limit, False), (limit + 0.1, True)):
                rows = zl.eq_health_audit([(4140.0, q, gain)])["q_violations"]
                self.assertEqual(bool(rows), listed, (gain, q))

    def test_every_region_verdict_that_needs_action_is_explained(self):
        for word in ("SUPPORTED", "TOO_SMALL", "PART_WORSE", "worst_part"):
            self.assertIn(f"`{word}`", self.GUIDE)


if __name__ == "__main__":
    unittest.main()
