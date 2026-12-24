"""v1.51 review: one answer for a hot top end, and good cuts not judged as a regression."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import measure  # noqa: E402
import pipeline  # noqa: E402
import tunelib  # noqa: E402

F = measure.common_grid(20.0, 20000.0, 96)
TARGET = measure.load_target(SCRIPTS.parent / "assets" / "default_incar_target.txt", F)


def write(path, spl):
    path.write_text("* Freq(Hz) SPL(dB)\n" + "".join("%.4f %.3f\n" % r for r in zip(F, spl)),
                    encoding="utf-8")
    return str(path)


def propose(error, *extra, noise=0.1, runs=1):
    with tempfile.TemporaryDirectory() as tmp:
        paths = [write(Path(tmp) / ("System Sum %d.txt" % i), 80.0 + TARGET + error
                       + np.random.default_rng(50 + i).normal(0.0, noise, len(F))) for i in range(runs)]
        return pipeline.propose_cmd(pipeline.build_parser().parse_args(
            ["propose", "--measurement" if runs == 1 else "--positions", *paths, "--target", "default",
             "--capture", "mmm", "--dsp-rate", "96000", *extra]))


def tweeter_level(gain_db, fc=3000.0):
    """The error left by a tweeter gain_db too loud above an LR24 crossover."""
    x = (F / fc) ** 4
    return 20 * np.log10(1 / (1 + x) + x / (1 + x) * 10 ** (gain_db / 20))


def near(bands, hz, octaves=0.2):
    return [b for b in bands if abs(np.log2(b["f_hz"] / hz)) < octaves]


class TrimOrBandsTests(unittest.TestCase):
    def test_a_tweeter_level_error_leaves_no_treble_band_to_load(self):
        for gain, fc in ((2.0, 3000.0), (4.0, 2000.0), (6.0, 2500.0)):
            with self.subTest(gain=gain, fc=fc):
                r = propose(tweeter_level(gain, fc))
                self.assertEqual("level_trim_first", r["shelf_check"]["route"])
                self.assertEqual([], r["proposal"]["bands"])
                held = r["proposal"]["needs_trial"]
                self.assertTrue(held)
                for b in held:
                    self.assertEqual("level_trim_first", b["hold"])
                    self.assertIn("act twice", b["reason"])
                self.assertEqual("level_trim_then_remeasure", r["judging"]["apply_recommendation"])
                self.assertFalse([n for n in r["notes"] if "no band earned" in n])
                with tempfile.TemporaryDirectory() as tmp:          # verify reads the same list
                    path = Path(tmp) / "report.json"
                    path.write_text(json.dumps(r), encoding="utf-8")
                    self.assertEqual(([], []), pipeline._verify_bands(
                        SimpleNamespace(report=str(path), written=None, bands=None, old_bands=None)))

    def test_midrange_peaks_stay_when_the_treble_waits_for_the_trim(self):
        r = propose(tweeter_level(6.0) + tunelib.cascade_db(F, [(150.0, 3.0, 6.0), (400.0, 3.0, 5.0)]))
        self.assertEqual("level_trim_first", r["shelf_check"]["route"])
        bands = r["proposal"]["bands"]
        for hz in (150.0, 400.0):
            self.assertTrue([b for b in near(bands, hz) if b["gain_db"] <= -3.0], bands)
        self.assertFalse([b for b in bands if b["f_hz"] > 2500.0], bands)
        self.assertNotEqual("regressed", r["judging"]["verdict"])

    def test_a_small_trim_is_not_worth_a_capture_session(self):
        r = propose(tweeter_level(4.0) + tunelib.cascade_db(F, [(400.0, 3.0, 6.0), (1000.0, 3.0, 5.0)]))
        self.assertEqual(("level_trim", "peq_alone"), (r["shelf_check"]["verdict"], r["shelf_check"]["route"]))
        self.assertLess(-3.0, r["shelf_check"]["level_trim"]["gain_db"])
        self.assertTrue([b for b in r["proposal"]["bands"] if b["f_hz"] > 3000.0 and b["gain_db"] < 0.0])
        self.assertFalse([b for b in r["proposal"]["needs_trial"] if b.get("hold")])
        (note,) = [n for n in r["notes"] if n.startswith("top end:")]
        self.assertIn("not worth its own capture session", note)
        score = r["shelf_check"]["score_db"]
        self.assertLess(score["bands_alone"] - score["trim_then_bands"], 0.2)

    def test_a_treble_peak_comes_back_after_the_trim(self):
        peak = tunelib.cascade_db(F, [(8000.0, 3.0, 5.0)])
        first = propose(tweeter_level(4.0) + peak)
        self.assertEqual([], first["proposal"]["bands"])
        self.assertTrue(near(first["proposal"]["needs_trial"], 8000.0))
        again = propose(peak)["proposal"]["bands"]
        self.assertTrue([b for b in near(again, 8000.0) if b["gain_db"] <= -3.0], again)

    def test_true_treble_peaks_are_cut_and_the_tweeter_level_left_alone(self):
        for peaks in ([(4000.0, 3.0, 5.0), (7000.0, 3.0, 5.0), (12000.0, 3.0, 5.0)],
                      [(4000.0, 2.0, 6.0), (9000.0, 2.0, 6.0)], [(5000.0, 1.0, 6.0)]):
            with self.subTest(peaks=peaks):
                r = propose(tunelib.cascade_db(F, peaks))
                self.assertEqual("level_trim", r["shelf_check"]["verdict"])
                self.assertEqual("peq_alone", r["shelf_check"]["route"])
                for hz, _q, g in peaks:
                    self.assertTrue([b for b in near(r["proposal"]["bands"], hz) if b["gain_db"] <= 1.0 - g])
                (note,) = [n for n in r["notes"] if n.startswith("top end:")]
                self.assertIn("Leave the tweeter level alone", note)
                self.assertNotIn("lower both tweeter channels", note)


class JudgeLevelTests(unittest.TestCase):
    def test_cuts_on_three_real_peaks_are_not_a_regression_because_the_treble_waits(self):
        # three bands allowed, three real peaks, and a hot top end nothing touches: the cuts lower
        # the 300-3000 Hz anchor, which made the untouched treble read worse than before
        peaks = [(120.0, 3.0, 5.0), (400.0, 3.0, 6.0), (1000.0, 3.0, 5.0)]
        r = propose(tunelib.high_shelf_db(F, 4500.0, 0.7, 4.0) + tunelib.cascade_db(F, peaks),
                    "--max-bands", "3")
        for hz, _q, _g in peaks:
            self.assertTrue(near(r["proposal"]["bands"], hz))
        self.assertNotEqual("regressed", r["judging"]["verdict"])
        self.assertEqual("review_bands", r["judging"]["apply_recommendation"])


class DepthLimitTests(unittest.TestCase):
    def test_the_biggest_peak_is_not_lost_when_three_runs_meet_the_depth_limit(self):
        # a true +12 dB at 1500 Hz: the fitted cuts pass the -10 dB limit together, and the
        # deepest one was left out of the whole report
        r = propose(tunelib.cascade_db(F, [(1500.0, 5.0, 8.0), (1500.0, 0.7, 4.0)]), runs=3)
        self.assertFalse(near(r["proposal"]["bands"], 1500.0))
        (cut,) = near(r["proposal"]["needs_trial"], 1500.0)
        self.assertGreater(cut["gain_db"], cut["fitted_gain_db"])
        self.assertLess(cut["gain_db"], -5.0)
        self.assertNotIn("action", cut)                  # no held-out record is claimed for it
        self.assertIn("write it alone", cut["reason"])


if __name__ == "__main__":
    unittest.main()
