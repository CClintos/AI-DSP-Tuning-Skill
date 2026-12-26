"""Tests for v1.51.2: a small bad left/right edit must not pass because a bigger good one sits elsewhere
in the range. Made-up curves only."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import session_checks as sc
import tunelib
import zero_loopback as zl

DATES = ("2026-01-10", "2026-02-10")


def _bump(f, hz, db, width_oct=0.12):
    return db * np.exp(-0.5 * (np.log2(f / hz) / width_oct) ** 2)


def _bell(f, hz, q, gain):
    return 20 * np.log10(np.abs(tunelib.peaking_H(f, hz, q, gain, fs=96000.0)))


def _judge(f, right, *errors):
    """Verdict on a right-side edit; errors are left minus right, one per date."""
    s = [{"date": d, "left_db": 75.0 + e, "right_db": np.full_like(f, 75.0)} for d, e in zip(DATES, errors)]
    return sc.lr_edit_verdict(f, s, np.zeros_like(f), right)


def _verdicts(r):
    return [(x["peak_hz"], x["verdict"]) for x in r["regions"]]


class SmallEditTests(unittest.TestCase):
    F = np.geomspace(20.0, 20000.0, 1200)

    def errors(self, at_400=(0.6, 0.8)):
        # Left dips at 4600 Hz on both dates. At 400 Hz left is louder when at_400 is positive.
        return [_bump(self.F, 4600.0, a) + _bump(self.F, 400.0, b) for a, b in zip((-6.0, -5.5), at_400)]

    def cuts(self, *bells):
        return sum(_bell(self.F, *b) for b in bells)

    GOOD, SMALL = (4600.0, 3.0, -4.0), (400.0, 2.0, -0.95)

    def test_each_edit_alone(self):
        self.assertEqual(_judge(self.F, self.cuts(self.GOOD), *self.errors())["status"], "SUPPORTED")
        self.assertEqual(_judge(self.F, self.cuts(self.SMALL), *self.errors())["status"], "HOLD")

    def test_a_small_bad_edit_is_held_beside_a_big_good_one(self):
        r = _judge(self.F, self.cuts(self.GOOD, self.SMALL), *self.errors())
        self.assertEqual(r["status"], "HOLD")
        self.assertEqual([v for _hz, v in _verdicts(r)], ["NOT_REPEATED", "SUPPORTED"])
        small = r["regions"][0]
        self.assertAlmostEqual(small["peak_hz"], 400.0, delta=5.0)
        # Under 0.95 dB, because the overall balance is taken out first.
        self.assertTrue(0.6 < small["side_specific_db"] < 1.0, small)
        self.assertGreater(min(small["lr_error_change_db"].values()), 0.4)

    def test_the_answer_is_the_same_on_the_grid_umik_audit_uses(self):
        self.F = zl.f_grid()
        r = _judge(self.F, self.cuts(self.GOOD, self.SMALL), *self.errors())
        self.assertEqual((r["status"], len(r["regions"])), ("HOLD", 2))

    def test_a_small_bad_boost_is_held_too(self):
        r = _judge(self.F, self.cuts(self.GOOD, (400.0, 2.0, 0.95)), *self.errors((-0.6, -0.8)))
        self.assertEqual((r["status"], r["regions"][0]["verdict"]), ("HOLD", "NOT_REPEATED"))

    def test_a_small_edit_that_helps_passes_and_is_listed(self):
        r = _judge(self.F, self.cuts(self.GOOD, self.SMALL), *self.errors((-1.6, -1.8)))
        self.assertEqual(r["status"], "SUPPORTED")
        self.assertEqual([v for _hz, v in _verdicts(r)], ["SUPPORTED", "SUPPORTED"])

    def test_a_small_edit_beside_two_big_ones_is_judged(self):
        big = (4600.0, 3.0, -4.0), (1300.0, 4.0, -4.0)
        errors = [e + _bump(self.F, 1300.0, -5.0) for e in self.errors()]
        self.assertEqual(_judge(self.F, self.cuts(*big), *errors)["status"], "SUPPORTED")
        r = _judge(self.F, self.cuts(*big, self.SMALL), *errors)
        self.assertEqual((r["status"], len(r["regions"])), ("HOLD", 3))

    def test_a_small_bad_shelf_at_either_end_is_held(self):
        for shelf, hz in ((tunelib.low_shelf_db, 200.0), (tunelib.high_shelf_db, 8000.0)):
            with self.subTest(hz=hz):
                step = shelf(self.F, hz, 0.7, -0.9)
                # Left is already louder where the shelf cuts the right.
                errors = [_bump(self.F, 1500.0, a) - 0.8 * step for a in (-6.0, -5.5)]
                good = _bell(self.F, 1500.0, 3.0, -4.0)
                self.assertEqual(_judge(self.F, good, *errors)["status"], "SUPPORTED")
                self.assertEqual(_judge(self.F, good + step, *errors)["status"], "HOLD")


class OrdinaryEditTests(unittest.TestCase):
    """The skirts of a big edit, and the gap between two, are not small edits."""

    F = zl.f_grid()

    def check(self, cut):
        ripple = 0.4 * np.sin(2.0 * np.pi * np.log2(self.F / 100.0) / 0.7)
        r = _judge(self.F, cut, 1.5 * cut + ripple, 1.2 * cut - ripple)
        self.assertEqual(r["status"], "SUPPORTED", _verdicts(r))

    def small_edits(self, cut):
        """What the rule picks out as small edits, on the curve lr_edit_verdict judges."""
        band = (self.F >= 80.0) & (self.F <= 16000.0)
        core = (self.F >= 300.0) & (self.F <= 5000.0)
        d = np.where(band, np.median(cut[core]) - cut, 0.0)
        return sc._small_edits(d, np.abs(d) >= max(0.25, 0.25 * np.abs(d).max()), band)

    BELLS = [(hz, q, g) for hz in (160.0, 500.0, 1500.0, 4600.0, 8000.0) for q in (1.0, 2.0, 4.0) for g in (-2.5, -6.0)]
    SHELVES = [(tunelib.low_shelf_db, 200.0), (tunelib.high_shelf_db, 6500.0)]
    # The cuts pull the median down, so the untouched range between them reads as a small boost.
    PAIR = ((450.0, 1.4, -5.0), (4200.0, 1.4, -5.0))

    def test_single_bells_shelves_and_good_pairs_still_pass(self):
        for bell in self.BELLS:
            with self.subTest(bell=bell):
                self.check(_bell(self.F, *bell))
        for shelf, hz in self.SHELVES:
            with self.subTest(shelf=hz):
                self.check(shelf(self.F, hz, 0.7, -3.0))
        self.check(sum(_bell(self.F, *b) for b in self.PAIR))

    def test_skirts_and_gaps_are_not_picked_out_as_small_edits(self):
        for bell in self.BELLS:
            with self.subTest(bell=bell):
                self.assertEqual(self.small_edits(_bell(self.F, *bell)), [])
        for shelf, hz in self.SHELVES:
            with self.subTest(shelf=hz):
                self.assertEqual(self.small_edits(shelf(self.F, hz, 0.7, -3.0)), [])
        pair = sum(_bell(self.F, *b) for b in self.PAIR)
        gap = (self.F > 1000.0) & (self.F < 2000.0)
        self.assertGreater(pair[gap].max() - np.median(pair[(self.F >= 300.0) & (self.F <= 5000.0)]), sc.MIN_EDIT_DB)
        self.assertEqual(self.small_edits(pair), [])

    def test_ragged_shares_do_not_make_small_edits(self):
        # A measured curve is never smooth: a ripple of 0.12 dB either way is not an edit.
        ripple = 0.12 * np.sin(2.0 * np.pi * np.log2(self.F / 100.0) / 0.4)
        self.assertEqual(self.small_edits(_bell(self.F, 4600.0, 3.0, -4.0) + ripple), [])


class GuideTests(unittest.TestCase):
    def test_the_guide_says_small_edits_are_judged(self):
        guide = " ".join((SCRIPTS.parent / "references" / "polarity_flip_audit.md").read_text(encoding="utf-8").split())
        self.assertIn("Small edits are judged", guide)
        self.assertIn(f"under about {sc.MIN_EDIT_DB:g} dB", guide)


if __name__ == "__main__":
    unittest.main()
