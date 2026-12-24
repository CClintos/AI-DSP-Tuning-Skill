"""What a person re-measuring after a retune ran into with verify. Synthetic data only."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))

import judging  # noqa: E402
import measure  # noqa: E402
import pipeline  # noqa: E402
import tunelib as t  # noqa: E402

F = measure.common_grid(20.0, 20000.0, 96)
FS = 96000.0
TWEETER = 20.0 * np.log10(np.abs(t.crossover_H(F, "hp", "LR", 24, 2500.0)) + 1e-9) + 2.0 * np.sin(3.1 * np.log2(F))
SYSTEM = 8.0 / (1.0 + (F / 90.0) ** 2) - np.log2(np.maximum(F, 1000.0) / 1000.0) + 2.0 * np.sin(3.1 * np.log2(F))
TWO = [(3629.0, 4.0, -3.0), (4140.0, 4.0, -3.0)]
WIDE = [(114.0, 1.0, -6.0), (640.0, 3.0, -4.0), (6000.0, 1.5, -3.0)]


def capture(shape, seed, floor_db=20.0):
    """A solo or system capture over cabin noise, with the ripple one pass differs from the next by."""
    y = 10.0 * np.log10(10.0 ** ((70.0 + shape) / 10.0) + 10.0 ** (floor_db / 10.0))
    wobble = t.erb_smooth(F, np.random.default_rng(seed).normal(0.0, 1.0, len(F)))
    return y + 0.2 * wobble / np.std(wobble)


def compare(shape, bands, loaded, shift, seed=0, floor_db=20.0):
    after = shape + shift + (t.cascade_db(F, bands, fs=FS) if loaded else 0.0)
    return t.predicted_vs_measured(F, capture(shape, 2 * seed, floor_db), capture(after, 2 * seed + 1, floor_db), bands,
                                   fs=FS, support=np.ones(len(F), bool))


class LevelBetweenCaptures(unittest.TestCase):
    def test_a_trim_or_the_volume_knob_does_not_condemn_good_cuts(self):
        for shape, bands, floor in ((TWEETER, TWO, 35.0), (SYSTEM, WIDE, 20.0)):
            for shift in (-5.5, 0.0, 2.0):
                for seed in range(4):
                    r = compare(shape, bands, True, shift, seed, floor)
                    self.assertAlmostEqual(r["level_offset_db"], shift, delta=0.35)
                    self.assertEqual({b["verdict"] for b in r["bands"]}, {"confirmed"}, (shift, r["bands"]))
                    self.assertEqual(any("umik-audit --retune-from" in n for n in r["notes"]), bool(shift))

    def test_the_old_tune_still_playing_is_not_a_changed_trace(self):
        for shape, bands, floor in ((TWEETER, TWO, 35.0), (SYSTEM, WIDE, 20.0)):
            for shift in (0.0, 2.0):
                changed = [compare(shape, bands, False, shift, seed, floor) for seed in range(8)]
                self.assertEqual([r["trace_changed"] for r in changed], [False] * 8)
                self.assertTrue(all("confirm the new tune was loaded" in r["notes"][-1] for r in changed))
                self.assertEqual({b["verdict"] for r in changed for b in r["bands"]}, {"reverted_recommended"})

    def test_one_narrow_cut_and_a_different_tune_still_count_as_changed(self):
        self.assertTrue(compare(SYSTEM, [(250.0, 4.0, -3.0)], True, 0.0)["trace_changed"])
        # typed with the wrong sign: the band did not land, but the tune did change
        wrong = capture(SYSTEM + t.cascade_db(F, [(250.0, 4.0, 3.0)], fs=FS), 5)
        r = t.predicted_vs_measured(F, capture(SYSTEM, 4), wrong, [(250.0, 4.0, -3.0)], fs=FS, support=np.ones(len(F), bool))
        self.assertEqual((r["trace_changed"], r["bands"][0]["verdict"]), (True, "reverted_recommended"))
        other = capture(SYSTEM + t.cascade_db(F, [(300.0, 0.7, 5.0), (3000.0, 0.7, -5.0)], fs=FS), 5)
        self.assertTrue(t.predicted_vs_measured(F, capture(SYSTEM, 4), other, WIDE, fs=FS,
                                                support=np.ones(len(F), bool))["trace_changed"])


class WhatItSays(unittest.TestCase):
    def verify(self, played, bands=WIDE):
        """verify --bands WIDE after a re-measure in which `played` was really playing."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, y in enumerate((SYSTEM, SYSTEM + t.cascade_db(F, played, fs=FS))):
                paths.append(str(Path(tmp) / ("cap%d.txt" % i)))
                Path(paths[-1]).write_text("* Freq(Hz) SPL(dB)\n" + "".join(
                    "%.4f %.4f\n" % row for row in zip(F, capture(y, i))), encoding="utf-8")
            args = pipeline.build_parser().parse_args(
                ["verify", "--before", paths[0], "--after", paths[1], "--dsp-rate", "96000", "--bands",
                 *["%g,%g,%g" % b for b in bands]])
            return pipeline.verify(args)

    def test_nothing_landed_says_check_the_tune_was_loaded_before_removing_anything(self):
        r = self.verify([])
        self.assertFalse(r["trace_changed"])
        self.assertIn("check that the new tune was loaded", r["next_step"])
        for row in r["bands"]:
            self.assertTrue(row["advice"].startswith("check first that the new tune was loaded"), row)

    def test_one_band_missing_among_others_is_still_named(self):
        r = self.verify(WIDE[:2])
        self.assertEqual([b["verdict"] for b in r["bands"]], ["confirmed", "confirmed", "reverted_recommended"])
        self.assertIn("remove or rethink this band", r["bands"][2]["advice"])
        self.assertIn("keep confirmed bands", r["next_step"])

    def test_a_change_that_missed_its_size_is_not_called_as_predicted(self):
        r = self.verify([(114.0, 1.0, -4.2)] + WIDE[1:])
        self.assertEqual({b["verdict"] for b in r["bands"]}, {"confirmed"})
        self.assertRegex(r["bands"][0]["advice"], r"measured -\d\.\d dB where -\d\.\d dB was predicted")
        self.assertIn("landed as predicted", r["bands"][1]["advice"])

    def test_a_band_that_got_much_better_is_called_improved(self):
        peak = t.cascade_db(F, [(5000.0, 0.8, 6.0)], fs=FS)
        rows = judging.scorecard(F, peak, 0.0 * F, np.ones(len(F), bool))["bands"]
        self.assertIn("improved", [r["status"] for r in rows])
        back = judging.scorecard(F, 0.0 * F, peak, np.ones(len(F), bool))["bands"]
        self.assertEqual([r["name"] for r in back if r["status"] == "regressed"],
                         [r["name"] for r in rows if r["status"] == "improved"])


if __name__ == "__main__":
    unittest.main()
