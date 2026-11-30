"""Junction alignment with a tone check, the capture-method check, and the
per-group peak power budget."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import align  # noqa: E402
import budget  # noqa: E402
import capture_audit  # noqa: E402
import tunelib  # noqa: E402


FS = 96000.0
F = np.geomspace(500.0, 8000.0, 800)
XO = 2600.0
LP = tunelib.crossover_H(F, "lp", "LR", 24, XO, fs=FS)
HP = tunelib.crossover_H(F, "hp", "LR", 24, XO, fs=FS)


def _early(ms):
    return np.exp(2j * np.pi * F * ms / 1000.0)


class AlignTests(unittest.TestCase):
    def test_recovers_a_real_misalignment_seen_at_every_position(self):
        pos = [{"lower": LP, "upper": HP * _early(0.10 + d), "together": None}
               for d in (0.0, 0.002, -0.002)]
        rep = align.align(F, pos, XO, FS)
        best = rep["offered"][0]
        self.assertIn("delay_ms", best["change"])
        self.assertAlmostEqual(best["change"]["delay_ms"], 0.10, delta=0.03)
        self.assertTrue(all(g > 0 for g in best["junction_gain_db"]))

    def test_aligned_pair_gets_no_change(self):
        rep = align.align(F, [{"lower": LP, "upper": HP, "together": None}] * 3, XO, FS)
        self.assertEqual(rep["offered"], [])
        self.assertTrue(rep["verdict"].startswith("no change"))

    def test_position_dependent_optimum_is_not_offered(self):
        # Opposite timing errors at different positions: no single change
        # helps everywhere (reflection structure, not a channel error).
        pos = [{"lower": LP, "upper": HP * _early(e), "together": None} for e in (0.12, -0.12, 0.0)]
        rep = align.align(F, pos, XO, FS)
        for row in rep["offered"]:
            self.assertGreaterEqual(min(row["junction_gain_db"]), align.MIN_GAIN_DB)
        self.assertFalse(any("delay_ms" in r["change"] and abs(r["change"]["delay_ms"]) > 0.05
                             for r in rep["offered"]))

    def test_tone_loss_in_the_overlap_rejects_a_junction_win(self):
        # The upper driver's shallow skirt still overlaps the lower driver an
        # octave below the crossover, in phase. A one-cycle delay keeps the
        # crossover summing but pushes that skirt out of phase: the junction
        # band may score better while the octave below loses level.
        skirt = tunelib.crossover_H(F, "hp", "BW", 6, XO / 2.0, fs=FS)
        rep = align.align(F, [{"lower": LP, "upper": skirt, "together": None}] * 3, XO, FS,
                          candidates=[("one cycle", {"delay_ms": 1000.0 / XO})])
        row = (rep["offered"] + rep["best_rejected"])[0]
        self.assertEqual(row["verdict"], "reject")
        self.assertTrue(any("level out of the overlap" in r or "junction" in r for r in row["reasons"]))

    def test_model_mismatch_holds_for_review(self):
        pos = [{"lower": LP, "upper": HP * _early(0.10), "together": (LP + HP) * 0.5}] * 3
        rep = align.align(F, pos, XO, FS)
        self.assertTrue(rep["offered"])
        self.assertTrue(all(r["verdict"] == "review" for r in rep["offered"]))

    def test_needs_three_positions(self):
        with self.assertRaises(ValueError):
            align.align(F, [{"lower": LP, "upper": HP, "together": None}] * 2, XO, FS)


def _cap(fmt, timing=None):
    return {"rew": {"format": fmt}, "header": {"timing_reference": timing}}


class MethodCheckTests(unittest.TestCase):
    def test_short_low_resolution_rta_against_resonix(self):
        fmt = {"kind": "rta", "fft_length": 65536, "rta_fraction": 24, "averages": 32}
        codes = {f["code"] for f in capture_audit.method_flags(_cap(fmt), capture_audit.METHODS["resonix"], 7.0)}
        self.assertEqual(codes, {"method_fft", "method_resolution", "method_short"})

    def test_matching_rta_passes(self):
        fmt = {"kind": "rta", "fft_length": 131072, "rta_fraction": 48, "averages": 400}
        self.assertEqual(capture_audit.method_flags(_cap(fmt), capture_audit.METHODS["resonix"], 90.0), [])

    def test_rta_cannot_feed_timing(self):
        fmt = {"kind": "rta", "fft_length": 65536, "rta_fraction": 24, "averages": 32}
        flags = capture_audit.method_flags(_cap(fmt), capture_audit.METHODS["timing"])
        self.assertEqual([f["code"] for f in flags], ["method_kind"])
        self.assertEqual(flags[0]["level"], "problem")

    def test_sweep_without_timing_reference(self):
        fmt = {"kind": "sweep", "timing_reference": None}
        flags = capture_audit.method_flags(_cap(fmt, timing=None), capture_audit.METHODS["timing"])
        self.assertEqual([f["code"] for f in flags], ["method_no_timing_reference"])
        ok = capture_audit.method_flags(_cap({"kind": "sweep", "timing_reference": "acoustic"}, True),
                                        capture_audit.METHODS["timing"])
        self.assertEqual(ok, [])

    def test_mixed_timing_references_are_a_set_problem(self):
        caps = [_cap({"kind": "sweep", "timing_reference": "acoustic"}, True),
                _cap({"kind": "sweep", "timing_reference": "loopback"}, True)]
        rows = [{"name": "a", "flags": []}, {"name": "b", "flags": []}]
        out = capture_audit.method_check(caps, rows, "timing")
        self.assertIn("problem", out)
        self.assertEqual(out["mismatched"], [])

    def test_unknown_method_refused(self):
        with self.assertRaises(ValueError):
            capture_audit.method_check([], [], "nope")


SPEC = {"groups": [
    {"name": "mids", "channels": [2, 3], "sensitivity_db_1w": [81, 83], "rated_w": 90,
     "amp_w": 120, "distances_m": [0.87, 1.35], "digital_margin_db": -5.6},
    {"name": "tweeters", "channels": [0, 1], "sensitivity_db_1w": 86, "rated_w": 90, "amp_w": 80,
     "distances_m": [0.9, 1.35], "digital_margin_db": -6.75, "band_peak_offset_db": -6},
    {"name": "sub", "channels": [6, 7], "sensitivity_db_1w": 86.5, "rated_w": 600, "amp_w": 600,
     "distances_m": [1.7], "cabin_gain_db": 12, "box_loss_db": 5.5, "xmax_spl_1m_db": 99,
     "digital_margin_db": 0}]}


class PeakBudgetTests(unittest.TestCase):
    def test_digital_margin_limits_power(self):
        rep = budget.peak_budget(SPEC)
        mids = rep["groups"][0]
        self.assertAlmostEqual(mids["power_used_w"], 120 * 10 ** (-0.56), delta=0.2)
        self.assertEqual(mids["limited_by"], "amplifier at the tune's digital margin")

    def test_band_offset_and_xmax(self):
        rep = budget.peak_budget(SPEC)
        tw, sub = rep["groups"][1], rep["groups"][2]
        self.assertEqual(tw["peaks_needed_db"], 94.0)
        self.assertEqual(sub["limited_by"], "excursion (Xmax)")

    def test_short_group_gets_cut_others_advice(self):
        spec = {"groups": [dict(SPEC["groups"][0], digital_margin_db=-12.0)]}
        g = budget.peak_budget(spec)["groups"][0]
        self.assertEqual(g["verdict"], "short at the listening level")
        self.assertIn("cut the other groups", g["advice"])

    def test_unknown_field_refused(self):
        with self.assertRaises(ValueError):
            budget.peak_budget({"groups": [dict(SPEC["groups"][0], bogus=1)]})

    def test_cli_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "drivers.json"
            p.write_text(json.dumps(SPEC), encoding="utf-8")
            out = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"), "peak-budget",
                                  "--drivers", str(p)], capture_output=True, text=True, check=True)
            rep = json.loads(out.stdout)
            self.assertEqual(len(rep["groups"]), 3)


if __name__ == "__main__":
    unittest.main()
