"""Known-answer checks of propose with the 1.51.0 changes working together."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import measure  # noqa: E402
import tunelib  # noqa: E402

F = measure.common_grid(20.0, 20000.0, 96)
TARGET = measure.load_target(SCRIPTS.parent / "assets" / "default_incar_target.txt", F)
PEAKS = [(120.0, 3.0, 5.0), (400.0, 3.0, 6.0), (1300.0, 3.0, 5.0), (5000.0, 3.0, 5.0)]


class FinalProposeTests(unittest.TestCase):
    def propose(self, *errors, capture="mmm", noise=0.1, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, err in enumerate(errors):
                rng = np.random.default_rng(50 + i)
                spl = 80 + TARGET + err + rng.normal(0.0, noise, len(F))
                path = Path(tmp) / ("run%d.txt" % i)
                path.write_text("* Freq(Hz) SPL(dB)\n" + "".join(
                    "%.4f %.3f\n" % row for row in zip(F, spl)), encoding="utf-8")
                paths.append(str(path))
            flag = ["--measurement"] if len(paths) == 1 else ["--positions"]
            run = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "pipeline.py"), "propose", *flag, *paths,
                 "--target", "default", "--capture", capture, *extra],
                text=True, capture_output=True, cwd=tmp)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def check_peaks(self, report, truth=PEAKS):
        bands = report["proposal"]["bands"]
        for f, _q, g in truth:
            near = [b for b in bands if abs(np.log2(b["f_hz"] / f)) < 0.25]
            self.assertTrue(near, "no cut at %g Hz: %s" % (f, bands))
            self.assertGreaterEqual(sum(b["gain_db"] for b in near), -g - 1.0)
        rows = [(b["f_hz"], b["q"], b["gain_db"]) for b in bands]
        before = tunelib.cascade_db(F, truth)
        after = before + tunelib.cascade_db(F, rows)
        band = (F > 60) & (F < 10000)
        self.assertLess(np.std(after[band]), 0.6 * np.std(before[band]))
        return bands

    def test_four_peaks_mmm_and_sweep_one_and_three_runs(self):
        err = tunelib.cascade_db(F, PEAKS)
        for capture in ("mmm", "sweep"):
            for runs in (1, 3):
                with self.subTest(capture=capture, runs=runs):
                    self.check_peaks(self.propose(*[err] * runs, capture=capture))

    def test_playback_level_between_runs_does_not_change_the_cuts(self):
        err = tunelib.cascade_db(F, PEAKS)
        same = self.check_peaks(self.propose(err, err, err))
        moved = self.check_peaks(self.propose(err, err + 4.0, err))
        self.assertEqual(len(same), len(moved))
        for a, b in zip(same, moved):
            self.assertAlmostEqual(a["f_hz"], b["f_hz"], delta=0.03 * a["f_hz"])
            self.assertAlmostEqual(a["gain_db"], b["gain_db"], delta=0.5)

    def test_nulls_are_never_filled(self):
        nulls = tunelib.cascade_db(F, [(75.0, 6.0, -14.0), (800.0, 8.0, -14.0)])
        err = tunelib.cascade_db(F, PEAKS) + nulls
        for runs in (1, 3):
            with self.subTest(runs=runs):
                for b in self.check_peaks(self.propose(*[err] * runs)):
                    if b["gain_db"] > 0:
                        for null in (75.0, 800.0):
                            self.assertGreater(abs(np.log2(b["f_hz"] / null)), 0.5, b)

    def test_flat_car_and_level_only_error_get_no_eq(self):
        for level in (0.0, 5.0, -5.0):
            for runs in (1, 3):
                with self.subTest(level=level, runs=runs):
                    r = self.propose(*[np.full(len(F), level)] * runs)
                    self.assertEqual([], r["proposal"]["bands"])

    def test_only_top_octave_high_gets_no_midrange_eq(self):
        err = 5.0 / (1.0 + np.exp(-(np.log2(F / 10000.0)) * 8.0))
        for b in self.propose(err)["proposal"]["bands"]:
            self.assertGreater(b["f_hz"], 5000.0, b)
            self.assertLess(b["gain_db"], 0.0, b)


    def test_tweeter_level_error_says_trim_first_and_not_both(self):
        err = 4.0 / (1.0 + np.exp(-np.log2(F / 3000.0) * 10.0))
        notes = " ".join(self.propose(err)["notes"])
        self.assertIn("tweeter LEVEL trim of about -4.0 dB", notes)
        self.assertIn("Do not load any bands below as well as the trim", notes)


if __name__ == "__main__":
    unittest.main()
