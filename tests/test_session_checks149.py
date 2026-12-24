"""Tests for v1.49.0 session evidence checks: volume changes between captures,
safe sub advice, capture names, mono tone scoring and L/R repeats across dates."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()


def db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def pair(fc=2000.0):
    tw = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, fc)) ** 2 * 1e8
    mid = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, fc)) ** 2 * 1e8
    return tw, mid


class SoloLevelTests(unittest.TestCase):
    def test_finds_volume_change_on_either_or_both_solos(self):
        tw, mid = pair()
        cross = 0.8 * np.sqrt(tw * mid)
        for shift in ((0.0, 0.0), (-5.6, 0.0), (0.0, -5.6), (-5.6, -5.6), (4.0, 4.0)):
            for inv in (db(tw + mid - cross), None):
                with self.subTest(shift=shift, inverted=inv is not None):
                    r = sc.solo_level_offsets(F, db(tw) + shift[0], db(mid) + shift[1], db(tw + mid + cross), inv)
                    for one, s in zip(r, shift):
                        self.assertAlmostEqual(one["offset_db"], -s, delta=0.5)
                        self.assertEqual(one["status"], "LEVEL_SHIFT" if s else "OK")
                        self.assertEqual(one["apply_db"], one["offset_db"] if s else 0.0)

    def test_shape_mismatch_is_held_not_corrected(self):
        tw, mid = pair()
        tilt = 9.0 * np.log2(F / 400.0)
        r = sc.solo_level_offsets(F, db(tw), db(mid) + tilt - 6.0, db(tw + mid), None)[1]
        self.assertEqual(r["status"], "UNEXPLAINED_MISMATCH")
        self.assertEqual(r["apply_db"], 0.0)


class SubAdviceTests(unittest.TestCase):
    @staticmethod
    def run_case(polarity, dt_ms, fc=80.0):
        sub = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, fc)) ** 2
        mid = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, fc)) ** 2
        x = 2.0 * np.sqrt(sub * mid) * polarity * np.cos(2 * np.pi * F * dt_ms / 1000.0)
        return zl.polarity_flip_phase_audit(F, db(sub), db(mid), db(sub + mid + x), db(sub + mid - x), fc)

    def test_no_change_when_crossover_phase_is_acceptable(self):
        # Inverted plus about half a cycle: the December case that produced "+6.62 ms"
        for pol, dt in ((1, 0.0), (1, 1.2), (-1, 6.25), (-1, 6.6), (-1, 5.5)):
            r = self.run_case(pol, dt)
            self.assertTrue(r["within_60_deg_corridor"], (pol, dt, r))
            self.assertIn("no delay or polarity change", r["action"])
            self.assertEqual(r["sub_trials"], [])

    def test_half_cycle_error_asks_for_sweeps(self):
        r = self.run_case(1, 6.25)
        self.assertFalse(r["within_60_deg_corridor"])
        # The inverted capture already shows the flip is louder, so that trial comes first
        self.assertEqual(r["sub_trials"], [{"sub_delay_change_ms": 0.0, "flip_sub_polarity": True}])
        self.assertIn("timed sweeps", r["action"])

    def test_trials_always_state_polarity(self):
        r = self.run_case(1, 3.0)
        self.assertEqual([t["flip_sub_polarity"] for t in r["sub_trials"]], [False, False])
        self.assertAlmostEqual(abs(r["sub_trials"][0]["sub_delay_change_ms"]), 3.0, delta=0.3)
        self.assertIn("polarity unchanged", r["action"])
        # A plain reversed sub used to be called acceptable because its delay is small
        r = self.run_case(-1, 0.0)
        self.assertEqual(r["sub_trials"], [{"sub_delay_change_ms": 0.0, "flip_sub_polarity": True}])


class CaptureNameTests(unittest.TestCase):
    def find(self, files, names):
        with tempfile.TemporaryDirectory() as tmp:
            for n in files:
                (Path(tmp) / n).write_text("x", encoding="utf-8")
            hit = zl._find_trace(tmp, names)
            return Path(hit).name if hit else None

    def test_short_inverted_names_are_found_on_both_sides(self):
        for side in "LR":
            files = [f"Front {side} Tweeter + Mid Normal.txt", f"Front {side} Tweeter + Mid Tweeter Inverted.txt"]
            normal, inverted = zl._pair_names(side)
            self.assertEqual(self.find(files, normal), files[0])
            self.assertEqual(self.find(files, inverted), files[1])
            self.assertIsNone(self.find(files[1:], normal))
            self.assertIsNone(self.find(files[:1], inverted))

    def test_loose_match_never_swaps_capture_type(self):
        self.assertIsNone(self.find(["System Sum Louder.txt"], ["System Sum.txt"]))
        self.assertIsNone(self.find(["System Sum Mono.txt"], ["System Sum.txt"]))
        self.assertIsNone(self.find(["Front Midbass + Subwoofer Normal.txt"], ["Subwoofer.txt", "Sub.txt"]))
        self.assertEqual(self.find(["Pass 2 System Sum.txt"], ["System Sum.txt"]), "Pass 2 System Sum.txt")


class ToneAndConsensusTests(unittest.TestCase):
    def test_mono_score_shows_bass_that_noise_hides(self):
        flat = np.full_like(F, 75.0)
        mono = flat + 9.0 + np.where(F < 200.0, 3.0, 0.0)  # +9 dB playback level must cancel
        d = sc.mono_delta(F, mono, flat)
        r = sc.tone_scores(F, flat, flat, d)
        self.assertAlmostEqual(r["uncorrelated_noise"]["bass_30_120"], 0.0, delta=0.05)
        self.assertAlmostEqual(r["mono_programme"]["bass_mean_error_db"], 3.0, delta=0.2)
        self.assertIsNone(sc.tone_scores(F, flat, flat)["mono_programme"])

    @staticmethod
    def session(date, hz, gain):
        flat = np.full_like(F, 75.0)
        return {"date": date, "right_db": flat,
                "left_db": flat + 20 * np.log10(np.abs(tunelib.peaking_H(F, hz, 4.0, gain)))}

    def test_repeats_in_one_evening_are_one_date(self):
        s = [self.session("2026-12-21", 157.0, 6.0)] * 3 + [self.session(None, 157.0, 6.0)]
        r = sc.lr_consensus(F, s)
        self.assertEqual(r["status"], "NEEDS_ANOTHER_DATE")
        self.assertEqual(r["undated_sessions_ignored"], 1)

    def test_only_errors_seen_on_every_date_count(self):
        s = [self.session("2026-10-23", 157.0, 6.0), self.session("2026-12-21", 157.0, 5.0)]
        r = sc.lr_consensus(F, s)
        self.assertEqual(len(r["repeatable"]), 1)
        self.assertAlmostEqual(r["repeatable"][0]["peak_hz"], 157.0, delta=6.0)
        s[1] = self.session("2026-12-21", 900.0, 5.0)
        self.assertEqual(sc.lr_consensus(F, s)["repeatable"], [])

    def test_edit_verdict_judges_each_region(self):
        s = [self.session("2026-10-23", 157.0, 6.0), self.session("2026-12-21", 157.0, 5.0)]
        zero = np.zeros_like(F)

        def cut(hz):
            return 20 * np.log10(np.abs(tunelib.peaking_H(F, hz, 4.0, -2.0)))
        self.assertEqual(sc.lr_edit_verdict(F, s, cut(157.0), zero)["status"], "SUPPORTED")
        self.assertEqual(sc.lr_edit_verdict(F, s[:1], cut(157.0), zero)["status"], "NEEDS_ANOTHER_DATE")
        self.assertEqual(sc.lr_edit_verdict(F, s, zero, cut(157.0))["status"], "HOLD")
        mixed = sc.lr_edit_verdict(F, s, cut(157.0) + cut(1500.0), zero)
        self.assertEqual(mixed["status"], "HOLD")
        self.assertEqual([x["verdict"] for x in mixed["regions"]], ["SUPPORTED", "NOT_REPEATED"])
        self.assertEqual(sc.lr_edit_verdict(F, s, cut(157.0), cut(157.0))["status"], "NO_SIDE_SPECIFIC_CHANGE")
        self.assertEqual(sc.lr_edit_verdict(F, s, zero - 1.0, zero)["status"], "CHECK_BALANCE_BY_EAR")

    def test_capture_date_reads_header_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.txt"
            p.write_text("* Measurement data\n* Dated: Dec 21, 2026, 8:41:26 PM\n20 70\n", encoding="utf-8")
            self.assertEqual(sc.capture_date(p), "2026-12-21")
            p.write_text("20 70\n", encoding="utf-8")
            self.assertIsNone(sc.capture_date(p))


class CommandTests(unittest.TestCase):
    def test_level_change_is_corrected_and_unused_files_are_listed(self):
        tw, mid = pair()
        cross = 0.8 * np.sqrt(tw * mid)
        curves = {}
        for side, shift in (("L", -5.6), ("R", 0.0)):
            curves[f"Front {side} Tweeter"] = db(tw) + shift
            curves[f"Front {side} Mid"] = db(mid) + shift
            curves[f"Front {side} Tweeter + Mid Normal"] = db(tw + mid + cross)
            curves[f"Front {side} Tweeter + Mid Tweeter Inverted"] = db(tw + mid - cross)
        curves["System Sum"] = db(2 * (tw + mid))
        curves["Mystery"] = curves["System Sum"]
        with tempfile.TemporaryDirectory() as tmp:
            for name, v in curves.items():
                (Path(tmp) / f"{name}.txt").write_text(
                    "* Dated: Dec 21, 2026, 8:41:26 PM\n" + "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, v)),
                    encoding="utf-8")
            r = zl.command(SimpleNamespace(dir=tmp))
        s = r["sections"]
        self.assertEqual(s["solo_levels"]["corrected"], ["fl_mid", "fl_tw"])
        self.assertLess(max(b["rms_diff_db"] for b in s["duplex_lr"]["bands"]), 0.3)
        self.assertEqual(set(s["polarity_flip_phase"]), {"FL", "FR"})
        self.assertEqual(r["captures"]["not_used"], ["Mystery.txt"])
        self.assertIsNone(s["tone_scores"]["current"]["mono_programme"])


if __name__ == "__main__":
    unittest.main()
