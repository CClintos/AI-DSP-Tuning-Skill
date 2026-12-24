"""Tests for v1.51.0 left/right edit verdicts and candidate tone scores: an improvement
smaller than captures repeat is not evidence."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
import warnings

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()
ZERO = np.zeros_like(F)


def _bell(hz, gain, q=3.0):
    return 20 * np.log10(np.abs(tunelib.peaking_H(F, hz, q, gain)))


def _session(date, hz, gain):
    flat = np.full_like(F, 75.0)
    return {"date": date, "left_db": flat + _bell(hz, gain), "right_db": flat}


class SmallGainTests(unittest.TestCase):
    def test_an_improvement_smaller_than_captures_repeat_is_not_supported(self):
        # Second date: the error is about half the cut, so the cut only just helps there.
        s = [_session("2026-01-10", 1500.0, 4.0), _session("2026-02-10", 1500.0, 1.1)]
        r = sc.lr_edit_verdict(F, s, _bell(1500.0, -2.0), ZERO)
        chg = r["regions"][0]["lr_error_change_db"]
        self.assertTrue(all(v < 0 for v in chg.values()), chg)
        self.assertGreater(max(chg.values()), -0.3)
        self.assertEqual(r["regions"][0]["verdict"], "TOO_SMALL")
        self.assertEqual(r["status"], "HOLD")
        self.assertIn("hold", r["note"].lower())
        # Every date must reach the floor, so one more date cannot rescue this edit.
        self.assertNotIn("another date", r["note"])
        again = sc.lr_edit_verdict(F, s + [_session("2026-03-10", 1500.0, 4.0)], _bell(1500.0, -2.0), ZERO)
        self.assertEqual(again["status"], "HOLD")

    def test_a_clear_improvement_on_both_dates_stays_supported(self):
        s = [_session("2026-01-10", 1500.0, 4.0), _session("2026-02-10", 1500.0, 3.0)]
        r = sc.lr_edit_verdict(F, s, _bell(1500.0, -2.0), ZERO)
        self.assertEqual(r["status"], "SUPPORTED")
        self.assertNotIn("note", r)


class ToneChangeTests(unittest.TestCase):
    TARGET = np.full_like(F, 75.0)
    ERR = 1.5 * np.sin(np.log2(F) * 3.0)
    ANCHOR = sc.tone_scores(F, TARGET + ERR, TARGET)["uncorrelated_noise"]["anchor_offset_db"]

    def judge(self, change, delta=None, **kw):
        base = self.TARGET + self.ERR
        return sc.level_matched_tone(F, base, base + change, self.TARGET, delta, self.ANCHOR, **kw)

    def test_a_change_smaller_than_captures_repeat_is_a_tie(self):
        r = self.judge(-0.04 * self.ERR)
        row = r["tone_change"]["uncorrelated_noise"]["all_30_16000"]
        self.assertLess(row["change_db"], 0.0)
        self.assertGreater(row["change_db"], -0.1)
        self.assertEqual(row["verdict"], "tie")
        self.assertEqual(r["tone_change"]["verdict"], "tie")
        self.assertIn("Keep the current tune", r["tone_change"]["note"])
        self.assertIn("not measured in this car", r["tone_change"]["resolution_source"])

    def test_clear_changes_are_named_better_or_worse_per_band(self):
        self.assertEqual(self.judge(-0.7 * self.ERR)["tone_change"]["verdict"], "better")
        self.assertEqual(self.judge(0.7 * self.ERR)["tone_change"]["verdict"], "worse")
        mixed = self.judge(np.where(F < 120.0, 0.7, -0.7) * self.ERR)["tone_change"]
        self.assertEqual(mixed["verdict"], "mixed")
        self.assertEqual(mixed["uncorrelated_noise"]["bass_30_120"]["verdict"], "worse")
        self.assertEqual(mixed["uncorrelated_noise"]["mid_300_3000"]["verdict"], "better")

    def test_both_verdicts_use_one_floor_and_it_can_be_replaced(self):
        change = -0.12 * self.ERR
        r = self.judge(change)
        self.assertEqual((r["tone_verdict"], r["tone_change"]["verdict"]), ("no clear change", "tie"))
        r = self.judge(change, resolution_db={"all_30_16000": 0.05})
        self.assertEqual((r["tone_verdict"], r["tone_change"]["verdict"]), ("better", "better"))
        # Bands the caller did not supply keep the typical floor, and the label says which.
        self.assertIn("not measured in this car (bass_30_120", r["tone_change"]["resolution_source"])
        r = self.judge(change, resolution_db=dict(sc.SCORE_RESOLUTION_DB))
        self.assertEqual(r["tone_change"]["resolution_source"], "supplied by the caller")

    def test_a_band_without_data_is_not_checked(self):
        m = F > 150.0
        y = (self.TARGET + self.ERR)[m]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            r = sc.level_matched_tone(F[m], y, y, self.TARGET[m], None, self.ANCHOR)["tone_change"]
        self.assertEqual(r["uncorrelated_noise"]["bass_30_120"]["verdict"], "not_checked")
        self.assertIsNone(r["uncorrelated_noise"]["bass_30_120"]["change_db"])
        self.assertEqual(r["verdict"], "tie")
        self.assertIn("Not checked, no data: bass_30_120", r["note"])

    def test_mono_programme_is_judged_when_it_was_captured(self):
        self.assertNotIn("mono_programme", self.judge(ZERO)["tone_change"])
        self.assertIn("mono_programme", self.judge(ZERO, delta=ZERO)["tone_change"])


class LinkedEditTests(unittest.TestCase):
    ROLES = ("fl_tw", "fl_mid", "fr_tw", "fr_mid")
    REF = {m: np.ones_like(F) for m in ROLES}
    # The left mid does all the work at 158 Hz; on the right the tweeter channel leaks in.
    POWER = {"fl_tw": 0.01 + ZERO, "fl_mid": 1.0 + ZERO, "fr_tw": 0.3 + ZERO, "fr_mid": 1.0 + ZERO}
    ONE_DATE = [_session("2026-01-10", 1500.0, 4.0)]

    def verdict(self, change_db):
        new = {m: self.REF[m] * 10 ** (change_db.get(m, ZERO) / 10) for m in self.ROLES}
        left, right = (zl._retune_db(self.POWER, self.REF, new, ms) for _s, ms in zl._SIDES)
        self.assertGreater(np.max(np.abs(left - right)), 0.3)
        return sc.lr_edit_verdict(F, self.ONE_DATE, left, right, linked=zl._linked_edit(self.REF, new))

    def test_the_same_shelf_on_both_sides_is_not_a_left_right_edit(self):
        shelf = _bell(100.0, 3.0, 0.7)
        r = self.verdict({"fl_mid": shelf, "fr_mid": shelf})
        self.assertEqual(r["status"], "NO_SIDE_SPECIFIC_CHANGE")
        self.assertIn("not a left/right-only edit", r["linked_edit_note"])

    def test_one_sided_cuts_still_need_another_date(self):
        cut = _bell(1560.0, -1.75, 4.0)
        self.assertEqual(self.verdict({"fl_tw": cut, "fl_mid": cut})["status"], "NEEDS_ANOTHER_DATE")
        # Linking a shelf elsewhere must not hide a one-sided cut, nor a one-sided extra on top of it.
        shelf = _bell(100.0, 3.0, 0.7)
        r = self.verdict({"fl_tw": cut, "fl_mid": cut + shelf, "fr_mid": shelf})
        self.assertEqual(r["status"], "NEEDS_ANOTHER_DATE")
        self.assertTrue(any(abs(x["peak_hz"] - 1560) < 60 for x in r["regions"]))
        r = self.verdict({"fl_mid": shelf, "fr_mid": 0.5 * shelf})
        self.assertEqual(r["status"], "NEEDS_ANOTHER_DATE")

    def test_a_one_sided_trim_still_asks_for_a_balance_check(self):
        r = self.verdict({"fl_tw": ZERO - 1.0, "fl_mid": ZERO - 1.0})
        self.assertEqual(r["status"], "CHECK_BALANCE_BY_EAR")


if __name__ == "__main__":
    unittest.main()
