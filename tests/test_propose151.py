"""v1.51 propose fixes: a top-octave-only excess, and cuts beside a parked boost."""

import argparse
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import measure  # noqa: E402
import pipeline  # noqa: E402
import tunelib  # noqa: E402


F = measure.common_grid(20.0, 20000.0, 96)
TARGET = measure.load_target(SCRIPTS.parent / "assets" / "default_incar_target.txt", F)


def _propose(spl, *extra):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "capture.txt"
        rows = ["* Freq(Hz) SPL(dB)"] + ["%.4f %.3f" % r for r in zip(F, spl)]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        args = pipeline.build_parser().parse_args(
            ["propose", "--measurement", str(path), "--target", "default", "--capture", "mmm",
             "--dsp-rate", "96000", *extra])
        return pipeline.propose_cmd(args)


class TopOctaveOnlyTests(unittest.TestCase):
    def test_shelf_note_when_only_the_top_octave_is_high(self):
        for corner in (7000.0, 8000.0):
            with self.subTest(corner=corner):
                check = tunelib.high_shelf_check(F, np.where(F >= corner, 4.0, 0.0), fs=96000.0)
                self.assertEqual("shelf_first", check["verdict"])
                self.assertFalse(check["level_trim"]["helps"])
                self.assertIn("level_trim_of_1db", check["score_db"])
                note = pipeline._shelf_note(check)
                self.assertIn("one high shelf", note)
                self.assertIn("no level trim qualifies", note)

    def test_propose_returns_a_report(self):
        report = _propose(80.0 + TARGET + np.where(F >= 7000.0, 4.0, 0.0))
        self.assertEqual("shelf_first", report["shelf_check"]["verdict"])
        self.assertTrue(any("one high shelf" in n for n in report["notes"]))


class ParkedBoostKeepsRealCutsTests(unittest.TestCase):
    PEAKS = [(150.0, 2.0, 6.0), (300.0, 3.0, 6.0), (620.0, 4.0, 7.0), (1000.0, 3.0, 6.0)]

    def test_four_real_peaks_on_a_mid_solo_keep_their_cuts(self):
        xo = 20 * np.log10(np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 80.0, fs=96000.0)
                                  * tunelib.crossover_H(F, "lp", "LR", 24, 2000.0, fs=96000.0)) + 1e-9)
        fault = tunelib.cascade_db(F, self.PEAKS, fs=96000.0)
        spl = 75.0 + TARGET + xo + fault
        report = _propose(np.maximum(spl, np.max(spl) - 45.0),
                          "--fit-band", "90", "1800", "--max-bands", "8")
        bands = report["proposal"]["bands"]
        self.assertTrue([b for b in report["proposal"]["needs_trial"] if b["gain_db"] > 0])
        for hz, _q, _g in self.PEAKS:
            near = [b for b in bands if abs(np.log2(b["f_hz"] / hz)) < 1 / 6 and b["gain_db"] <= -3.0]
            self.assertTrue(near, (hz, bands))
        for b in bands:
            self.assertGreaterEqual(b["gain_db"], b.get("fitted_gain_db", b["gain_db"]))
        sel = (F >= 90.0) & (F <= 1800.0)

        def left(eq):
            z = tunelib.resolution_smooth(F, fault + eq)[sel]
            return float(np.sqrt(np.mean((z - np.median(z)) ** 2)))
        eq = tunelib.cascade_db(F, [(b["f_hz"], b["q"], b["gain_db"]) for b in bands], fs=96000.0)
        self.assertLess(left(eq), 0.5 * left(np.zeros_like(F)))
        self.assertNotEqual("regressed", report["judging"]["verdict"])

    def test_the_score_ignores_level_but_not_shape(self):
        dev = tunelib.peaking_db(F, 1000.0, 2.0, 6.0, fs=96000.0)

        def score(d, bands=()):
            return pipeline._lens_score(F, list(bands), d, (60.0, 16000.0), None, 96000.0, "resolution")
        self.assertAlmostEqual(score(dev), score(dev - 5.0), places=6)
        self.assertLess(score(dev, [(1000.0, 2.0, -6.0)]), 0.01)
        self.assertGreater(score(dev, [(1000.0, 2.0, -15.0)]), score(dev))


if __name__ == "__main__":
    unittest.main()
