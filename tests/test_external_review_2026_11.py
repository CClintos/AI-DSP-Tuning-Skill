"""Regression tests for the November 2026 review.

Each test is a case that was reproduced against 1.27.0: the resolution lens
was dropped on a single moving-mic run, fit_peq seeded and gated at ERB while
fitting at 1/6 octave, a whole-band percentage gate ended the fit with a
+7 dB peak uncut on a real capture, two lenses were compared on bands that
were not going to be written, a 90-degree handover read as "alignment cannot
change the tone", and an inverted left/right pair read as a stable image.
"""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "tests"))

import afpx  # noqa: E402
import bassopt  # noqa: E402
import finish  # noqa: E402
import judging  # noqa: E402
import loudness  # noqa: E402
import measure  # noqa: E402
import mmm  # noqa: E402
import pipeline  # noqa: E402
import planner  # noqa: E402
import rew_api  # noqa: E402
import tunelib  # noqa: E402
from test_capture_intelligence import _lr4_db, rew_text  # noqa: E402


F = measure.common_grid(20.0, 20000.0, 96)
REAL = ROOT / "tests" / "fixtures" / "real" / "2026-07-14"
TARGET = ROOT / "helix-rew-tuner" / "assets" / "default_incar_target.txt"
EXPORT_F = 20.0 * 2.0 ** (np.arange(0, 481) / 48.0)
EXPORT_F = EXPORT_F[EXPORT_F <= 20000.0]


def on_target(fault_bands, seed=0, level=80.0):
    tf, tdb = np.loadtxt(TARGET, unpack=True, comments="*")
    rng = np.random.default_rng(seed)
    return (np.interp(np.log10(EXPORT_F), np.log10(tf), tdb) + level
            + tunelib.cascade_db(EXPORT_F, fault_bands) + rng.normal(0, 0.15, EXPORT_F.size))


def write_mmm(path, spl):
    rows = "\n".join("%.3f %.3f" % (a, b) for a, b in zip(EXPORT_F, spl))
    Path(path).write_text("* RTA moving-mic capture, pink noise, 64 averages\n"
                          "* Freq(Hz) SPL(dB)\n" + rows + "\n")


def parse(*argv):
    return pipeline.build_parser().parse_args(list(argv) + ["--out", os.devnull])


def near(bands, hz, within_oct):
    return [b for b in bands if abs(np.log2(b["f_hz"] / hz)) <= within_oct]


class SingleRunLensTest(unittest.TestCase):
    def test_one_mmm_run_fits_a_bass_peak_where_it_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(63.0, 5.0, 5.0)], seed=11))
            report = pipeline.propose(parse(
                "propose", "--measurement", str(path), "--capture", "mmm", "--target", "default",
                "--dsp-rate", "96000", "--fit-band", "30", "300"))
        kept = report["proposal"]["bands"]
        self.assertEqual(len(kept), 1, kept)          # 1.27.0: two cuts straddling the peak
        self.assertEqual(len(near(kept, 63.0, 1 / 12)), 1, kept)
        self.assertLessEqual(kept[0]["gain_db"], -3.5)
        self.assertIn("resolution_score_after_db", report["prediction"])

    def test_what_is_kept_does_not_worsen_the_view_it_was_fitted_on(self):
        # A peak beside a dip: the fit pairs a cut with a boost, the boost is
        # parked for a trial, and the cut alone must still stand on its own.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(56.0, 6.0, 4.0), (71.0, 6.0, -4.0)], seed=7))
            report = pipeline.propose(parse(
                "propose", "--measurement", str(path), "--capture", "mmm", "--target", "default",
                "--dsp-rate", "96000", "--fit-band", "30", "300"))
        pred = report["prediction"]
        self.assertLessEqual(pred["resolution_score_after_db"],
                             pred["resolution_score_before_db"] + 0.011, report["proposal"])


class FitPeqLensTest(unittest.TestCase):
    def test_seeds_gate_and_report_follow_the_lens(self):
        dev = tunelib.cascade_db(F, [(56.0, 6.0, 4.0), (71.0, 6.0, -4.0)])
        bands, rep = tunelib.fit_peq(F, dev, (30.0, 300.0), fit_smoothed=True, cut_seed_retry=True,
                                     lens="resolution", q_lim=(0.5, 8.0), local_cut_gate_db=1.0)
        cuts = [b for b in bands if b[2] < 0 and abs(np.log2(b[0] / 56.0)) <= 1 / 12]
        self.assertTrue(cuts, bands)                  # 1.27.0 returned no band at all
        self.assertAlmostEqual(rep["score_before"],
                               tunelib.audibility_score(F, dev, band=(30.0, 300.0), lens="resolution"),
                               delta=0.01)

    def test_default_lens_and_gate_are_unchanged(self):
        dev = tunelib.peaking_db(F, 800.0, 1.5, 4.0)
        bands, rep = tunelib.fit_peq(F, dev, (200.0, 6000.0), fit_smoothed=True)
        self.assertEqual(len(bands), 1)
        self.assertAlmostEqual(rep["score_before"],
                               tunelib.audibility_score(F, dev, band=(200.0, 6000.0)), delta=0.01)


class LocalCutGateTest(unittest.TestCase):
    SEL = (F >= 60.0) & (F <= 16000.0)

    def test_gain_is_for_cuts_that_lower_a_peak(self):
        dev = tunelib.peaking_db(F, 622.0, 6.0, 7.0)
        cut = (622.0, 5.0, -5.0)
        after = dev + tunelib.peaking_db(F, *cut)
        self.assertGreater(tunelib.local_cut_gain(F, dev, after, cut, self.SEL, "resolution"), 1.0)
        boost = (622.0, 5.0, 2.0)
        self.assertEqual(tunelib.local_cut_gain(F, dev, dev + tunelib.peaking_db(F, *boost),
                                                boost, self.SEL, "resolution"), 0.0)

    def test_a_cut_that_only_digs_a_hole_earns_nothing(self):
        flat = np.zeros(len(F))
        cut = (1000.0, 2.0, -4.0)
        self.assertEqual(tunelib.local_cut_gain(F, flat, flat + tunelib.peaking_db(F, *cut),
                                                cut, self.SEL, "resolution"), 0.0)

    def test_real_capture_keeps_its_clearest_peak(self):
        # 1.27.0 stopped after one broad bass cut and left +7 dB at 622 Hz.
        report = pipeline.propose(parse(
            "propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
            "--target", "default", "--dsp-rate", "96000", "--max-bands", "8"))
        kept = report["proposal"]["bands"]
        peak = [b for b in near(kept, 622.0, 1 / 6) if b["gain_db"] <= -3.0]
        self.assertTrue(peak, kept)
        self.assertLess(report["prediction"]["score_after_db"], 2.3)

    def test_two_runs_do_not_come_back_empty(self):
        # The robust fitter had the same gate: two runs of this capture got no band at all.
        sess = pipeline._load_session(parse(
            "propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
            "--target", "default", "--dsp-rate", "96000"), F)
        runs = np.vstack([sess["dev_db"],
                          sess["dev_db"] + np.random.default_rng(3).normal(0, 0.15, len(F))])
        kw = dict(n_bands_max=8, fit_smoothed=True, fs=96000.0, lens="resolution", q_lim=(0.5, 8.0))
        old, _ = tunelib.fit_peq_robust(F, runs, (60.0, 16000.0), **kw)
        new, _ = tunelib.fit_peq_robust(F, runs, (60.0, 16000.0), local_cut_gate_db=1.0, **kw)
        self.assertEqual(old, [])                     # the default call is unchanged
        self.assertTrue([b for b in new if b[2] <= -3.0 and abs(np.log2(b[0] / 622.0)) <= 1 / 6], new)

    def test_refine_adds_past_a_rejected_seed(self):
        sess = pipeline._load_session(parse(
            "propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
            "--target", "default", "--dsp-rate", "96000"), F)
        kw = dict(mask=sess["mask"], free_slots=6, max_edits=3, q_lim=(0.5, 4.0),
                  lens="resolution", fixed_anchor=True, fs=96000.0)
        old = tunelib.refine_bank(F, [sess["dev_db"]], [], (60.0, 16000.0), **kw)
        new = tunelib.refine_bank(F, [sess["dev_db"]], [], (60.0, 16000.0),
                                  add_cut_retry=True, add_local_cut_gate_db=1.0, **kw)
        self.assertEqual(len(old["edits"]), 1)        # the default call is unchanged
        self.assertEqual(len(new["edits"]), 3)
        self.assertTrue(all(e["new"][2] < 0 for e in new["edits"][1:]), new["edits"])


class ParkedBoostTest(unittest.TestCase):
    def test_cuts_are_resized_when_their_boost_is_parked(self):
        # Two runs, no cancel-check: the fit pairs seven cuts with a broad boost,
        # the boost goes to needs_trial, and the cuts alone made 1-4 kHz worse
        # ('regressed') until they were re-sized.
        import re
        src = (REAL / "System Sum.txt").read_text(encoding="utf-8", errors="replace").splitlines()
        rng, out = np.random.default_rng(5), []
        for line in src:
            t = re.split(r"[,\s]+", line.strip())
            try:
                float(t[0])
                t[1] = "%.3f" % (float(t[1]) + rng.normal(0, 0.15))
                out.append(" ".join(t))
            except (ValueError, IndexError):
                out.append(line)
        with tempfile.TemporaryDirectory() as tmp:
            second = Path(tmp) / "System Sum run2.txt"
            second.write_text("\n".join(out) + "\n", encoding="utf-8")
            # The bank is fixed: since 1.51 the cuts-only search no longer brings back
            # the boost it refused, so the fitter itself does not return this one.
            bank = [(633.4, 6.02, -8.25), (103.9, 1.35, -7.0), (12103.0, 1.2, -6.0),
                    (5876.5, 5.37, -5.5), (324.1, 5.6, -5.5), (2025.3, 0.5, 3.0),
                    (1335.2, 5.02, -4.5), (224.5, 2.38, -3.75)]
            with mock.patch.object(tunelib, "fit_peq_robust", return_value=(bank, {})):
                report = pipeline.propose(parse(
                    "propose", "--positions", str(REAL / "System Sum.txt"), str(second),
                    "--capture", "mmm", "--target", "default", "--dsp-rate", "96000", "--max-bands", "8"))
        prop = report["proposal"]
        self.assertTrue([b for b in prop["needs_trial"] if b["gain_db"] > 0], prop["needs_trial"])
        resized = [b for b in prop["bands"] if "fitted_gain_db" in b]
        self.assertTrue(resized, prop["bands"])
        self.assertTrue(all(b["fitted_gain_db"] < b["gain_db"] < 0 for b in resized), resized)
        self.assertNotEqual(report["judging"]["verdict"], "regressed", report["judging"])
        self.assertTrue([b for b in near(prop["bands"], 622.0, 1 / 6) if b["gain_db"] <= -3.0])


class CoherenceQuadratureTest(unittest.TestCase):
    def _rows(self, phase_deg):
        low, high = 1 / (1 + (F / 80.0) ** 4), (F / 80.0) ** 4 / (1 + (F / 80.0) ** 4)
        a, b = 80 + 20 * np.log10(low + 1e-6), 80 + 20 * np.log10(high + 1e-6)
        pa, pb = 10 ** (a / 10), 10 ** (b / 10)
        both = 10 * np.log10(pa + pb + 2 * np.sqrt(pa * pb) * np.cos(np.radians(phase_deg)))
        return {round(r["hz"]): r for r in mmm.summation_coherence(F, a, b, both)}

    def test_a_ninety_degree_handover_is_sent_to_alignment(self):
        rows = self._rows(90.0)
        for hz in (79, 99):
            self.assertEqual(rows[hz]["verdict"], "power_sum")
            self.assertEqual(rows[hz].get("check"), "quadrature_possible")
        self.assertIn("mmm-align", mmm.COHERENCE_MEANING["power_sum"])

    def test_in_phase_and_high_bands_are_not_flagged(self):
        self.assertNotIn("check", self._rows(0.0)[79])
        flat = np.full(len(F), 70.0)
        rows = mmm.summation_coherence(F, flat, flat, flat + 10 * np.log10(2.0))
        self.assertTrue(all("check" not in r for r in rows if r["hz"] > mmm.QUADRATURE_HZ))


class ImagingPhaseOffsetTest(unittest.TestCase):
    DB = np.full(len(F), 70.0)

    @staticmethod
    def _phase(delay_ms, offset_deg=0.0):
        return (-360.0 * F * delay_ms / 1000.0 + offset_deg + 180.0) % 360.0 - 180.0

    def _pull(self, left_phase, right_phase):
        return tunelib.image_pull(tunelib.band_itd_ild(F, self.DB, self.DB, left_phase, right_phase))

    def test_an_inverted_side_is_not_a_stable_image(self):
        pull = self._pull(self._phase(2.0, 180.0), self._phase(2.0))
        self.assertEqual(pull["verdict"], "phase_split")   # 1.27.0: 'stable', spread 0.0
        self.assertGreaterEqual(len(pull["phase_split"]), 3)
        self.assertTrue(all(abs(abs(b["phase_offset_deg"]) - 180.0) < 5.0 for b in pull["phase_split"]))

    def test_matched_and_merely_delayed_sides_are_not_flagged(self):
        same = self._pull(self._phase(2.0), self._phase(2.0))
        self.assertEqual((same["verdict"], same["phase_split"]), ("stable", []))
        late = self._pull(self._phase(2.3), self._phase(2.0))   # left 0.3 ms late: a delay job
        self.assertEqual(late["phase_split"], [])
        self.assertEqual(late["verdict"], "pulled")


class LevelFirstReadingTest(unittest.TestCase):
    def test_real_capture_is_bright_on_top_not_dark(self):
        report = pipeline.analyze(parse(
            "analyze", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
            "--target", "default"))
        vs = report["tilt"]["vs_target"]
        self.assertTrue(vs["conflict"], vs)
        self.assertGreater(vs["top_db_per_oct"], 1.0)
        self.assertEqual(report["treble_balance"]["verdict"], "treble_heavy")
        self.assertTrue(any(n.startswith("3-16 kHz") for n in report["notes"]))
        self.assertTrue(any(n.startswith("tilt:") for n in report["notes"]))
        # 1.29: the one-line reading no longer says "darker" beside that note
        measured = report["tilt"]["measured"]
        self.assertTrue(measured["read"].startswith("not one tilt"), measured["read"])
        self.assertIn("darker", measured["full_band_read"])

    def test_one_treble_peak_is_not_a_level_error(self):
        dev = tunelib.peaking_db(F, 8000.0, 3.0, 6.0)
        self.assertEqual(tunelib.treble_balance(F, dev)["verdict"], "balanced")
        self.assertEqual(tunelib.treble_balance(F, np.full(len(F), 3.0))["verdict"], "treble_heavy")
        self.assertEqual(tunelib.treble_balance(F, np.full(len(F), -3.0))["verdict"], "treble_light")


# ---- 1.29.0: the follow-up gaps ---------------------------------------------

class JudgeShowsBothViewsTest(unittest.TestCase):
    LIVE = np.ones(len(F), dtype=bool)

    def test_a_narrow_bass_fix_is_not_reverted_on_a_tie(self):
        before = tunelib.peaking_db(F, 56.0, 6.0, 6.0)      # one bass note 6 dB hot, then fixed
        card = judging.scorecard(F, before, np.zeros(len(F)), self.LIVE, 0.5)
        self.assertEqual(card["verdict"], "tie")            # the ERB view cannot tell them apart
        self.assertEqual(card["resolution_view"]["verdict"], "improved")
        self.assertIn("sub", card["resolution_view"]["bands_improved"])
        self.assertIn("ab-make", card["tie_action"])

    def test_no_change_keeps_the_plain_tie(self):
        dev = tunelib.peaking_db(F, 800.0, 2.0, 3.0)
        card = judging.scorecard(F, dev, dev, self.LIVE, 0.5)
        self.assertEqual((card["verdict"], card["resolution_view"]["verdict"]), ("tie", "tie"))
        self.assertEqual(card["tie_action"], "keep the existing tune, or the simpler candidate")
        self.assertNotIn("lens_conflict", card)

    def test_verify_reports_the_target_error_in_both_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "before.txt", Path(tmp) / "after.txt"
            write_mmm(before, on_target([(120.0, 6.0, 6.0)], seed=1))
            write_mmm(after, on_target([], seed=2))
            report = pipeline.verify(parse(
                "verify", "--before", str(before), "--after", str(after), "--bands", "120,6,-6",
                "--capture", "mmm", "--target", "default", "--dsp-rate", "96000"))
        error = report["target_error_db"]
        self.assertLess(error["change"], -0.1)
        self.assertLess(error["resolution_change"], -0.1)
        self.assertEqual(round(error["resolution_after"] - error["resolution_before"], 3),
                         error["resolution_change"])
        self.assertIn("resolution_view", report["candidate_judging"])


class DuplicateBandsTest(unittest.TestCase):
    def test_two_boosts_on_one_spot_become_one(self):
        pair = [(70.6, 3.95, 1.75), (70.6, 3.93, 1.5)]
        out, merges = tunelib.merge_near_duplicates(F, pair + [(3000.0, 2.0, -2.0)])
        self.assertEqual(len(out), 2)
        self.assertEqual((out[0][2], out[1]), (3.25, (3000.0, 2.0, -2.0)))
        self.assertEqual(len(merges), 1)
        same = tunelib.cascade_db(F, pair) - tunelib.cascade_db(F, [out[0]])
        self.assertLess(float(np.max(np.abs(same))), 0.1)

    def test_different_filters_are_left_alone(self):
        for bands in ([(100.0, 2.0, -3.0), (200.0, 2.0, -3.0)],      # an octave apart
                      [(500.0, 3.0, 2.0), (500.0, 3.0, -2.0)],       # opposite signs
                      [(1000.0, 2.0, -4.0), (1000.0, 6.0, -4.0)],    # different widths
                      [(63.0, 4.0, -9.0), (63.0, 4.0, -8.0)],        # sum is past the -15 dB limit
                      [(65.0, 2.0, 3.0), (65.0, 2.0, 3.0)]):         # +6 dB: left to the stacked-boost limit
            self.assertEqual(tunelib.merge_near_duplicates(F, bands), (bands, []))

    def test_propose_returns_no_near_identical_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(56.0, 6.0, 4.0), (71.0, 6.0, -4.0)], seed=7))
            report = pipeline.propose(parse(
                "propose", "--measurement", str(path), "--capture", "mmm", "--target", "default",
                "--dsp-rate", "96000", "--fit-band", "30", "300"))
        rows = sum((report["proposal"][k] for k in ("bands", "needs_trial", "rejected")), [])
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                twin = (a["gain_db"] * b["gain_db"] > 0 and abs(np.log2(a["f_hz"] / b["f_hz"])) <= 1 / 12
                        and max(a["q"], b["q"]) / min(a["q"], b["q"]) <= 1.25)
                self.assertFalse(twin, (a, b))


class CapturePlanRepeatTest(unittest.TestCase):
    def test_the_default_plan_asks_for_a_second_full_system_run(self):
        names = [c["name"] for c in planner.plan(["tone", "lr", "bass"])["captures"]]
        self.assertEqual(names[:2], ["System Sum", "System Sum 2"])
        for goals in (["all"], ["tone", "repeat"], ["repeat"]):
            names = [c["name"] for c in planner.plan(goals)["captures"]]
            self.assertEqual(names.count("System Sum 2"), 1, goals)


class FinishPhaseSplitTest(unittest.TestCase):
    def test_finish_sees_an_inverted_side(self):
        db, live = np.full(len(F), 70.0), np.ones(len(F), dtype=bool)
        phase = ImagingPhaseOffsetTest._phase
        split = finish.phase_split_check(F, db, db, live, phase(2.0, 180.0), phase(2.0))
        self.assertGreaterEqual(len(split), 3)
        self.assertEqual(finish.phase_split_check(F, db, db, live, phase(2.0), phase(2.0)), [])
        # the third-octave image reading alone still calls that pair focused
        bands, _cue = finish.image_balance(F, db, db, live, phase(2.0, 180.0), phase(2.0), live)
        self.assertEqual({b["focus"] for b in bands if b.get("focus")}, {"focused"})


# ---- 1.30.0: the three items 1.29.0 left open ---------------------------------

def default_target():
    tf, tdb = np.loadtxt(TARGET, unpack=True, comments="*")
    return np.interp(np.log10(F), np.log10(tf), tdb)


class LoudnessMatchTest(unittest.TestCase):
    """The A/B level match against ISO 532-1 (Zwicker stationary loudness,
    diffuse field): pink programme through the default in-car target at 80 dB,
    reference values computed once with the MoSQITo library."""

    ISO_532_1 = (
        ("bass shelf +2 dB at 100 Hz", lambda: tunelib.low_shelf_db(F, 100.0, 0.7, 2.0), 0.13),
        ("bass shelf +4 dB at 100 Hz", lambda: tunelib.low_shelf_db(F, 100.0, 0.7, 4.0), 0.29),
        ("treble shelf +2 dB at 6 kHz", lambda: tunelib.high_shelf_db(F, 6000.0, 0.7, 2.0), 0.29),
        ("presence +2 dB at 2.2 kHz Q1", lambda: tunelib.peaking_db(F, 2200.0, 1.0, 2.0), 0.58),
        ("cut 137 Hz Q0.5 -6 dB", lambda: tunelib.peaking_db(F, 137.2, 0.5, -6.0), -1.13),
        ("cut 63 Hz Q4 -4.25 dB", lambda: tunelib.peaking_db(F, 63.0, 4.0, -4.25), -0.09),
        ("cut 2.5 kHz Q3 -3 dB", lambda: tunelib.peaking_db(F, 2500.0, 3.0, -3.0), -0.32),
        ("cut 636 Hz Q4 -5.25 dB", lambda: tunelib.peaking_db(F, 636.0, 4.0, -5.25), -0.39),
    )

    def test_the_match_follows_the_loudness_standard(self):
        base = default_target()
        for name, change, reference in self.ISO_532_1:
            got = loudness.equal_loudness_change_db(F, base, base + change())
            self.assertLessEqual(abs(got - reference), 0.15, (name, got, reference))

    def test_a_plain_level_change_is_itself(self):
        base = default_target()
        for step in (1.0, -3.0):
            self.assertAlmostEqual(loudness.equal_loudness_change_db(F, base, base + step), step, places=3)
        cut = base + tunelib.peaking_db(F, 137.2, 0.5, -6.0)      # absolute level does not matter
        self.assertAlmostEqual(loudness.equal_loudness_change_db(F, base + 57.0, cut + 57.0),
                               loudness.equal_loudness_change_db(F, base, cut), places=3)

    def test_the_old_power_sum_over_read_bass(self):
        # why the A/B figure changed: +4 dB of bass shelf is 0.29 dB louder by ISO 532-1
        base = default_target()
        shelf = tunelib.low_shelf_db(F, 100.0, 0.7, 4.0)
        self.assertGreater(tunelib.loudness_change_db(F, base, base + shelf), 1.5)
        self.assertLess(loudness.equal_loudness_change_db(F, base, base + shelf), 0.45)

    def test_propose_reports_the_match_and_the_old_figure(self):
        report = pipeline.propose(parse(
            "propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
            "--target", "default", "--dsp-rate", "96000", "--max-bands", "8"))
        pred = report["prediction"]
        self.assertLess(pred["loudness_change_db"], 0.0)          # mostly cuts: the candidate is quieter
        self.assertLess(abs(pred["loudness_change_db"]), abs(pred["level_change_energy_db"]))


class AcousticCrossoverTest(unittest.TestCase):
    """acoustic-xo: a driver's measured roll-off against the slope its crossover was chosen for."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        tf, tdb = np.loadtxt(TARGET, unpack=True, comments="*")
        self.house = np.interp(np.log10(EXPORT_F), np.log10(tf), tdb) + 70.0

    @staticmethod
    def slope(kind, family, db_oct, hz):
        return mmm._section_db(EXPORT_F, kind, family, db_oct, hz, 96000.0)

    def run_on(self, spl, *extra, name="driver.txt"):
        write_mmm(self.root / name, spl)
        return mmm.acoustic_xo_cmd(parse("acoustic-xo", "--capture", str(self.root / name),
                                         "--hp", "80,24", "--lp", "3000,24", "--dsp-rate", "96000", *extra))

    def ideal(self):
        return self.house + self.slope("hp", "LR", 24, 80.0) + self.slope("lp", "LR", 24, 3000.0)

    def test_a_driver_on_its_slope_gets_no_filter(self):
        report = self.run_on(self.ideal())
        self.assertEqual([s["verdict"] for s in report["sections"]], ["on_slope", "on_slope"])
        self.assertEqual(report["proposal"]["cuts"], [])
        self.assertAlmostEqual(report["sections"][1]["measured"]["minus_6db_hz"], 3000.0, delta=30.0)

    def test_a_shallow_skirt_is_cut_down_onto_the_slope(self):
        spl = self.house + self.slope("hp", "LR", 24, 80.0) + self.slope("lp", "LR", 12, 3000.0)
        report = self.run_on(spl)
        lp = report["sections"][1]
        self.assertEqual(lp["verdict"], "shallow_skirt")
        self.assertEqual(lp["measured"]["slope_db_oct"], 12)
        cuts = report["proposal"]["cuts"]
        self.assertTrue(cuts)
        self.assertTrue(all(c["gain_db"] < 0 and c["f_hz"] > 3000.0 for c in cuts), cuts)
        self.assertLess(lp["after_cuts_max_db"], lp["skirt_vs_slope_db"]["max"] - 3.0)

    def test_a_skirt_below_the_slope_is_never_boosted(self):
        spl = self.ideal() + self.slope("lp", "BW", 12, 2200.0)     # the driver's own roll-off
        report = self.run_on(spl)
        lp = report["sections"][1]
        self.assertEqual(lp["verdict"], "falls_faster")
        self.assertLess(lp["corner_error_oct"], -0.3)
        self.assertEqual(report["proposal"]["cuts"], [])
        self.assertIn("never boost", lp["advice"])

    def test_cabin_noise_is_not_read_as_a_shallow_skirt(self):
        noise = 70.0 - 12.0                                          # 12 dB under the passband
        spl = 10 * np.log10(10 ** (self.ideal() / 10.0) + 10 ** (noise / 10.0))
        report = self.run_on(spl)                                    # no --floor: the plateau check
        self.assertEqual(report["sections"][1]["verdict"], "noise_limited", report["sections"][1])
        self.assertEqual(report["proposal"]["cuts"], [])
        write_mmm(self.root / "ambient.txt", np.full(len(EXPORT_F), noise))
        with_floor = self.run_on(spl, "--floor", str(self.root / "ambient.txt"))
        self.assertEqual(with_floor["sections"][1]["verdict"], "noise_limited")

    def test_the_driver_target_file_is_the_house_curve_plus_the_slopes(self):
        path = self.root / "driver_target.txt"
        report = self.run_on(self.ideal(), "--out-target", str(path))
        self.assertEqual(report["target_file"], str(path))
        loaded = measure.load_target(str(path), F)
        at = lambda hz: float(loaded[int(np.argmin(np.abs(F - hz)))])
        house = default_target()
        self.assertAlmostEqual(at(500.0), float(house[int(np.argmin(np.abs(F - 500.0)))]), delta=0.3)
        self.assertAlmostEqual(at(3000.0) - float(house[int(np.argmin(np.abs(F - 3000.0)))]), -6.0, delta=0.5)

    def test_the_command_is_registered(self):
        import subprocess
        write_mmm(self.root / "cli.txt", self.ideal())
        run = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"), "acoustic-xo", "--capture",
                              str(self.root / "cli.txt"), "--lp", "3000,24", "--dsp-rate", "96000"],
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('"on_slope"', run.stdout)


class GuidedCaptureTest(unittest.TestCase):
    """rew_api.capture-run: the plan walked with GET requests only."""

    class Rta:
        """A scripted RTA: every read advances the sample count; reset() drops it."""

        def __init__(self, counting=True):
            self.count, self.counting, self.level, self.reads = 50000, counting, 70.0, 0

        def reset(self, level):
            self.count, self.level = 0, level

        def captured(self, peak=False, unit=None):
            self.reads += 1
            self.count += 480
            f = np.geomspace(50.0, 16000.0, 16)
            mag = np.full(16, self.level + (6.0 if peak else 0.0))
            return f, mag, {"timestamp_ns": self.count, "sample_count": self.count if self.counting else None,
                            "smoothing": None, "unit": "SPL"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now, self.said = 0.0, []

    def sleep(self, dt):
        self.now += dt

    def run_plan(self, rta, captures, replies, on_ask=None, **kw):
        replies = list(replies)

        def ask(_prompt):
            reply = replies.pop(0)
            if on_ask:
                on_ask(len(replies))
            return reply
        return rew_api.run_capture_plan(rta, captures, self.tmp.name, seconds=25.0, ask=ask,
                                        say=self.said.append, sleep=self.sleep, clock=lambda: self.now, **kw)

    def test_each_capture_waits_for_its_own_reset_and_is_saved_under_its_name(self):
        rta = self.Rta()
        captures = [{"name": "System Sum", "what": "everything playing", "save": "Save both"},
                    {"name": "Front L", "what": "left front only"}]
        levels = iter((70.0, 64.0))
        original = rta.captured

        def reset_after_three_reads(*a, **k):                 # the person resets a moment after Enter
            if rta.reads in self.reset_at:
                rta.reset(next(levels))
            return original(*a, **k)
        rta.captured = reset_after_three_reads
        self.reset_at = set()
        rows = self.run_plan(rta, captures, ["", ""], on_ask=lambda _left: self.reset_at.add(rta.reads + 3))
        self.assertEqual([r["status"] for r in rows], ["saved", "saved"])
        self.assertTrue(all(r["independent_pass"] for r in rows))
        self.assertNotEqual(rows[0]["capture_id"], rows[1]["capture_id"])
        first = Path(self.tmp.name) / "System Sum.txt"
        self.assertEqual(pipeline._capture_id(str(first)), rows[0]["capture_id"])
        self.assertTrue((Path(self.tmp.name) / "System Sum peak.txt").is_file())
        self.assertFalse((Path(self.tmp.name) / "Front L peak.txt").exists())
        _f, spl, _p, _c = measure.load_text_export(str(Path(self.tmp.name) / "Front L.txt"))
        self.assertAlmostEqual(float(spl[0]), 64.0, places=3)

    def test_an_average_that_was_never_reset_is_not_saved(self):
        rta = self.Rta()                                      # the count only grows
        rows = self.run_plan(rta, [{"name": "Front R", "what": "right front only"}], ["", "s"],
                             reset_timeout=30.0)
        self.assertEqual(rows[0]["status"], "skipped")
        self.assertEqual(list(Path(self.tmp.name).glob("*.txt")), [])
        self.assertTrue(any("no averaging reset seen" in line for line in self.said))

    def test_without_a_sample_count_a_repeat_of_the_last_average_is_refused(self):
        rta = self.Rta(counting=False)
        captures = [{"name": "Sub", "what": "sub only"}, {"name": "Midbass Both", "what": "midbasses"}]
        rows = self.run_plan(rta, captures, ["", "", "q"])     # the second pass is the same average
        self.assertEqual([r["status"] for r in rows], ["saved", "not_run"])
        self.assertFalse(rows[0]["independent_pass"])
        self.assertIsNone(pipeline._capture_id(str(Path(self.tmp.name) / "Sub.txt")))
        self.assertTrue(any("was not reset" in line for line in self.said))

    def test_existing_files_are_left_alone_and_quit_stops_the_run(self):
        (Path(self.tmp.name) / "System Sum.txt").write_text("keep me")
        rows = self.run_plan(self.Rta(), [{"name": "System Sum", "what": ""}, {"name": "Sub", "what": ""},
                                          {"name": "Front L", "what": ""}], ["q"])
        self.assertEqual([r["status"] for r in rows], ["exists", "not_run", "not_run"])
        self.assertEqual((Path(self.tmp.name) / "System Sum.txt").read_text(), "keep me")

    def test_the_bridge_still_only_reads(self):
        source = (SCRIPTS / "rew_api.py").read_text(encoding="utf-8")
        self.assertNotIn("method=", source)                   # urllib sends GET unless told otherwise
        self.assertNotIn("data=", source)
        self.assertIn("capture-run", planner.plan(["tone"])["guided_capture"])


# ---- 1.31.0: the sub and both midbasses solved together -------------------------

class BassOptimizeTest(unittest.TestCase):
    """bass-optimize on synthetic sources with known answers: a sub (LR 24 dB/oct
    low-pass at 80 Hz) and two midbasses (the matching high-pass), which add
    perfectly when aligned, seen from five mic positions."""

    FS = 96000.0

    @classmethod
    def scene(cls, sub_late_ms=0.0, sub_inverted=False, mids_allpass=None, positions=5, seed=0):
        rng = np.random.default_rng(seed)
        low = tunelib.crossover_H(F, "lp", "LR", 24, 80.0, cls.FS)
        high = tunelib.crossover_H(F, "hp", "LR", 24, 80.0, cls.FS)
        if mids_allpass:
            high = high * tunelib.allpass_H(F, mids_allpass[0], mids_allpass[1], 2, cls.FS)
        out = {"sub": [], "left": [], "right": []}
        for p in range(positions):
            for name, shape, spread in (("sub", low, 0.1), ("left", high, 0.25), ("right", high, 0.25)):
                delay = 4.0 + (0.0 if p == 0 else rng.uniform(-spread, spread)) \
                    + (sub_late_ms if name == "sub" else 0.0)
                gain = 10 ** ((0.0 if p == 0 else rng.uniform(-1.0, 1.0)) / 20.0) * (1.0 if name == "sub" else 0.5)
                h = shape * gain * np.exp(-2j * np.pi * F * delay / 1000.0)
                out[name].append(-h if sub_inverted and name == "sub" else h)
        return out

    def solve(self, **kw):
        extra = {k: kw.pop(k) for k in ("sub_lp", "mid_hp", "allpass") if k in kw}
        sc = self.scene(**kw)
        return bassopt.optimise(F, sc["sub"], sc["left"], sc["right"], fs=self.FS, **extra)

    def test_an_aligned_system_is_left_alone(self):
        report = self.solve()
        self.assertEqual(report["recommended"]["rung"], "leave_as_is")
        self.assertEqual(report["recommended"]["enter_in_pc_tool"], [])
        self.assertLess(report["now"]["sum_loss_db"], 0.1)

    def test_a_late_sub_means_delaying_everything_else(self):
        rec = self.solve(sub_late_ms=3.0)["recommended"]
        self.assertEqual(rec["rung"], "delay")
        self.assertAlmostEqual(rec["settings"]["sub_delay_ms"], -3.0, delta=0.1)
        self.assertIn("EVERY channel except the sub", rec["enter_in_pc_tool"][0])
        self.assertLess(rec["metrics"]["sum_loss_db"], 0.1)
        self.assertGreater(rec["bass_level_change_db"], 1.0)

    def test_an_early_sub_gets_its_own_delay(self):
        rec = self.solve(sub_late_ms=-2.0)["recommended"]
        self.assertAlmostEqual(rec["settings"]["sub_delay_ms"], 2.0, delta=0.1)
        self.assertEqual(rec["settings"]["sub_delay_samples"], round(rec["settings"]["sub_delay_ms"] * 96))
        self.assertIn("to the sub channel delay", rec["enter_in_pc_tool"][0])

    def test_an_inverted_sub_is_a_polarity_job(self):
        rec = self.solve(sub_inverted=True)["recommended"]
        self.assertEqual((rec["rung"], rec["settings"]["sub_delay_samples"]), ("polarity", 0))
        self.assertEqual(rec["settings"]["sub_polarity"], "inverted")

    def test_late_and_inverted_needs_both_tools(self):
        rec = self.solve(sub_late_ms=3.0, sub_inverted=True)["recommended"]
        self.assertEqual(rec["rung"], "delay_polarity")
        self.assertAlmostEqual(rec["settings"]["sub_delay_ms"], -3.0, delta=0.1)
        self.assertEqual(len(rec["enter_in_pc_tool"]), 2)

    def test_more_tools_never_score_worse_and_a_near_tie_goes_to_the_simpler_one(self):
        report = self.solve(mids_allpass=(90.0, 0.7))
        score = {row["rung"]: row["metrics"]["score_db"] for row in report["ladder"]}
        self.assertLessEqual(score["delay_polarity"], min(score["delay"], score["polarity"]) + 1e-6)
        self.assertLessEqual(score["allpass"], score["delay_polarity"] + 1e-6)
        self.assertLess(score["delay"] - score["allpass"], bassopt.KEEP_SIMPLER_DB)
        self.assertEqual(report["recommended"]["rung"], "delay")       # the all-pass is not worth it

    def test_no_allpass_and_crossover_alternatives(self):
        section = {"family": "LR", "slope_db_oct": 24, "hz": 80.0}
        report = self.solve(sub_late_ms=1.5, allpass=False, sub_lp=section, mid_hp=section)
        self.assertNotIn("allpass", [row["rung"] for row in report["ladder"]])
        rows = report["crossover_alternatives"]
        self.assertEqual((len(rows), sum(r["current"] for r in rows)), (9, 1))
        self.assertEqual(rows, sorted(rows, key=lambda r: r["score_db"]))
        self.assertEqual(len(report["response"]["bands_hz"]), 7)       # 40 to 200 Hz in third octaves

    def write_sweeps(self, root, scene, timing="Acoustic"):
        keep = (F >= 20.0) & (F <= 2000.0)
        paths = {}
        for name, traces in scene.items():
            paths[name] = []
            for i, h in enumerate(traces, 1):
                path = Path(root) / ("%s P%d.txt" % (name, i))
                rows = ["%.4f, %.3f, %.3f" % (f, 70.0 + 20 * np.log10(abs(x)), np.degrees(np.angle(x)))
                        for f, x in zip(F[keep], h[keep])]
                path.write_text("\n".join([
                    "* Measurement data measured by REW V5.40", "* Source: UMIK-1, Primary",
                    "* Measurement: %s P%d" % (name, i), "* Timing reference: %s" % timing,
                    "* Smoothing: None", "* Frequency Step: 1/96 octave", "*",
                    "* Freq(Hz), SPL(dB), Phase(degrees)"] + rows) + "\n")
                paths[name].append(str(path))
        return paths

    def command(self, paths, *extra):
        return bassopt.bass_optimize_cmd(parse("bass-optimize", "--sub", *paths["sub"], "--left", *paths["left"],
                                               "--right", *paths["right"], "--dsp-rate", "96000", *extra))

    def test_the_command_reads_timed_sweeps(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.write_sweeps(tmp, self.scene(sub_late_ms=3.0, positions=3))
            report = self.command(paths, "--sub-lp", "80,24", "--mid-hp", "80,24")
            self.assertAlmostEqual(report["recommended"]["settings"]["sub_delay_ms"], -3.0, delta=0.1)
            self.assertEqual(report["positions"], 3)
            self.assertIn("never a phase change and a PEQ", report["next_step"])
            two = {k: v[:2] for k, v in paths.items()}
            self.assertTrue(any("fewer than" in n for n in self.command(two)["notes"]))
            with self.assertRaisesRegex(ValueError, "same number of files"):
                self.command({"sub": paths["sub"], "left": paths["left"][:2], "right": paths["right"]})

    def test_untimed_sweeps_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self.write_sweeps(tmp, self.scene(positions=3), timing="None")
            with self.assertRaisesRegex(ValueError, "timing reference"):
                self.command(paths)

    def test_the_capture_plan_lists_the_sweeps_and_capture_run_leaves_them_alone(self):
        plan = planner.plan(["bass3"])
        sweeps = [c for c in plan["captures"] if c.get("kind") == "sweep"]
        self.assertEqual(len(sweeps), 15)
        self.assertTrue(any("bass-optimize" in step for step in plan["after"]))
        self.assertFalse(any(c["name"].endswith("P1") for c in planner.plan(["all"])["captures"]))
        asked = []
        with tempfile.TemporaryDirectory() as tmp:
            rows = rew_api.run_capture_plan(GuidedCaptureTest.Rta(), sweeps[:2], tmp,
                                            ask=lambda _p: asked.append(1) or "", say=lambda _line: None)
        self.assertEqual(([r["status"] for r in rows], asked), (["sweep_not_rta", "sweep_not_rta"], []))


# ---- 1.32.0: image matching and the shelf check ---------------------------------

def real_capture(name):
    f, spl, _p, _c = measure.load_text_export(str(REAL / (name + ".txt")))
    return measure.resample_log(f, spl, F)


class ImageMatchTest(unittest.TestCase):
    """lr-match --mode image: one-sided cuts judged against each side's own trend."""

    BASE = None

    @classmethod
    def setUpClass(cls):
        cls.BASE = default_target() + 70.0

    @staticmethod
    def peak(hz, q, gain):
        return tunelib.peaking_db(F, hz, q, gain)

    def run_image(self, left, right, **kw):
        return tunelib.lr_image_cuts(F, left, right, band=(200.0, 6000.0), fs=96000.0, **kw)

    def test_a_peak_one_side_has_alone_is_cut_on_that_side(self):
        report = self.run_image(self.BASE, self.BASE + self.peak(636.0, 5.0, 8.0))
        self.assertEqual([c["side"] for c in report["cuts"]], ["right"])
        cut = report["cuts"][0]
        self.assertLess(abs(np.log2(cut["f_hz"] / 636.0)), 0.05)
        self.assertLessEqual(cut["gain_db"], -4.0)
        self.assertLessEqual(cut["q"], tunelib.IMAGE_BROAD_Q)
        self.assertLess(report["image"]["wrms_after_db"], 0.5 * report["image"]["wrms_before_db"])

    def test_a_dip_on_the_quiet_side_is_never_copied(self):
        report = self.run_image(self.BASE + self.peak(1000.0, 4.0, -6.0), self.BASE)
        self.assertEqual((report["cuts"], report["rejected"]), ([], []))
        self.assertEqual([u["cause"] for u in report["unresolved_regions"]], ["quiet_side_dip"])
        self.assertIn("left side", report["unresolved_regions"][0]["advice"])

    def test_a_shared_peak_and_a_level_offset_are_not_side_jobs(self):
        both = self.BASE + self.peak(800.0, 3.0, 6.0)
        report = self.run_image(both, both)
        self.assertEqual((report["cuts"], report["unresolved_regions"], report["trim"]), ([], [], None))
        louder = self.run_image(self.BASE, self.BASE + 3.0)
        self.assertEqual(louder["cuts"], [])
        self.assertEqual(louder["trim"], {"side": "right", "trim_db": -3.0})

    def test_where_the_other_side_has_a_dip_only_the_peak_comes_off(self):
        report = self.run_image(self.BASE + self.peak(636.0, 5.0, -5.0), self.BASE + self.peak(636.0, 5.0, 5.0))
        self.assertEqual([c["side"] for c in report["cuts"]], ["right"])
        self.assertGreaterEqual(report["cuts"][0]["gain_db"], -5.0)       # never deeper than its own peak
        self.assertEqual(report["unresolved_regions"][0]["cause"], "quiet_side_dip")

    def test_a_narrow_cut_needs_another_capture_to_show_the_peak(self):
        left, right = self.BASE, self.BASE + self.peak(636.0, 8.0, 8.0)
        alone = self.run_image(left, right)
        self.assertTrue(all(c["q"] <= tunelib.IMAGE_BROAD_Q for c in alone["cuts"] + alone["rejected"]))
        together = 10 * np.log10(10 ** (left / 10) + 10 ** (right / 10))
        seen = self.run_image(left, right, confirm_db=[together])
        narrow = [c for c in seen["cuts"] if c["q"] > tunelib.IMAGE_BROAD_Q]
        self.assertTrue(narrow, seen)
        self.assertGreaterEqual(narrow[0]["confirmed_peak_db"], tunelib.IMAGE_CONFIRM_DB)
        unseen = self.run_image(left, right, confirm_db=[left])          # a capture without the peak
        self.assertFalse([c for c in unseen["cuts"] if c["q"] > tunelib.IMAGE_BROAD_Q])
        self.assertTrue(any("no confirming capture" in c["reason"] for c in unseen["rejected"]))

    def test_real_midbass_solos(self):
        left, right = real_capture("Front Left Mid"), real_capture("Front Right Mid")
        kw = dict(band=(150.0, 2000.0), fs=96000.0)
        alone = tunelib.lr_image_cuts(F, left, right, **kw)
        self.assertTrue(all(c["q"] <= tunelib.IMAGE_BROAD_Q and c["gain_db"] < 0 for c in alone["cuts"]))
        seen = tunelib.lr_image_cuts(F, left, right, confirm_db=[real_capture("Both Mids"),
                                                                 real_capture("System Sum")], **kw)
        right_cut = [c for c in seen["cuts"] if c["side"] == "right" and 600.0 <= c["f_hz"] <= 700.0]
        self.assertTrue(right_cut, seen["cuts"])                          # the 636 Hz peak, on its own side
        self.assertGreaterEqual(right_cut[0]["confirmed_peak_db"], 3.0)
        self.assertLess(seen["image"]["wrms_after_db"], seen["image"]["wrms_before_db"] - 0.4)
        self.assertLessEqual(seen["sum_tone"]["roughness_after_db"], seen["sum_tone"]["roughness_before_db"])
        self.assertIn("quiet_side_dip", {u["cause"] for u in seen["unresolved_regions"]})

    def test_the_command_has_both_modes(self):
        common = ["lr-match", "--left", str(REAL / "Front Left Mid.txt"), "--right",
                  str(REAL / "Front Right Mid.txt"), "--band", "150", "2000"]
        old = pipeline.lr_match(parse(*common))
        self.assertNotIn("mode", old)                                     # the default is unchanged
        new = pipeline.lr_match(parse(*common, "--mode", "image", "--dsp-rate", "96000", "--confirm",
                                      str(REAL / "Both Mids.txt")))
        self.assertEqual(new["mode"], "image")
        self.assertTrue(new["cuts"])
        self.assertTrue(new["predicted_not_measured"])


class ShelfBeforeTrimTest(unittest.TestCase):
    """propose's shelf check: one high shelf, a tweeter level trim, or neither."""

    def test_an_excess_that_starts_high_up_is_a_shelf(self):
        check = tunelib.high_shelf_check(F, tunelib.high_shelf_db(F, 7000.0, 0.7, 5.0), fs=96000.0)
        self.assertEqual(check["verdict"], "shelf_first")
        self.assertIn(check["high_shelf"]["f_hz"], (6000.0, 7000.0, 8000.0))
        self.assertLessEqual(abs(check["high_shelf"]["gain_db"] + 5.0), 0.5)
        self.assertLess(check["score_db"]["with_shelf"], check["score_db"]["with_level_trim"] - 0.3)

    def test_an_excess_over_the_whole_tweeter_range_is_a_level_trim(self):
        check = tunelib.high_shelf_check(F, tunelib.high_shelf_db(F, 2500.0, 0.7, 4.0), fs=96000.0)
        self.assertEqual(check["verdict"], "level_trim")
        self.assertLessEqual(abs(check["level_trim"]["gain_db"] + 4.0), 0.5)

    def test_one_peak_a_flat_top_and_a_dull_top_get_no_shelf(self):
        for dev in (tunelib.peaking_db(F, 8000.0, 4.0, 6.0), np.zeros(len(F)),
                    tunelib.high_shelf_db(F, 6000.0, 0.7, -4.0)):
            self.assertEqual(tunelib.high_shelf_check(F, dev, fs=96000.0)["verdict"], "not_needed")

    def propose_real(self, *extra, cancel_check=False):
        if cancel_check:                    # evidence that lets a boost into the proposal
            extra += ("--cancel-check", str(REAL / "Front Left Mid.txt"), str(REAL / "Front Right Mid.txt"),
                      str(REAL / "Both Mids.txt"))
        return pipeline.propose(parse("propose", "--measurement", str(REAL / "System Sum.txt"), "--capture",
                                      "mmm", "--target", "default", "--dsp-rate", "96000", "--max-bands", "8",
                                      *extra))

    def test_the_real_capture_wants_a_shelf_not_a_trim(self):
        report = self.propose_real()
        check = report["shelf_check"]
        self.assertEqual(check["verdict"], "shelf_first")
        self.assertGreaterEqual(check["high_shelf"]["f_hz"], 5000.0)
        self.assertLess(check["score_db"]["with_shelf"], check["score_db"]["now"] - 0.15)
        self.assertLess(check["score_db"]["with_shelf"], check["score_db"]["with_level_trim"])
        self.assertTrue(any(n.startswith("top end: one high shelf") for n in report["notes"]))
        self.assertFalse(any(n.startswith("3-16 kHz") for n in report["notes"]))
        self.assertNotIn("preview_only", report["proposal"])

    def test_the_preview_is_marked_and_cannot_be_verified_as_written(self):
        plain = self.propose_real(cancel_check=True)
        preview = self.propose_real("--shelf-first", cancel_check=True)
        self.assertTrue(preview["proposal"]["preview_only"])
        self.assertEqual(preview["proposal"]["shelf"], preview["shelf_check"]["high_shelf"])
        self.assertEqual(preview["judging"]["apply_recommendation"], "shelf_then_remeasure")
        # with the shelf in place first the PEQ ends closer to the target (about 1.16 -> 1.01 dB)
        self.assertLess(preview["prediction"]["score_after_db"], plain["prediction"]["score_after_db"] - 0.1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "preview.json"
            path.write_text(__import__("json").dumps(preview, default=pipeline._json_default))
            args = parse("verify", "--before", "a.txt", "--after", "b.txt", "--report", str(path),
                         "--dsp-rate", "96000")
            with self.assertRaisesRegex(ValueError, "preview"):
                pipeline._verify_bands(args)

    def test_shelf_first_is_ignored_when_no_shelf_is_called_for(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(636.0, 5.0, 6.0)], seed=3))
            report = pipeline.propose(parse("propose", "--measurement", str(path), "--capture", "mmm",
                                            "--target", "default", "--dsp-rate", "96000", "--shelf-first"))
        self.assertEqual(report["shelf_check"]["verdict"], "not_needed")
        self.assertNotIn("preview_only", report["proposal"])
        self.assertTrue(any("--shelf-first ignored" in n for n in report["notes"]))


def write_tune(path, crossovers, slope=24, free=0):
    """A minimal .afpx: one channel per (high-pass Hz, low-pass Hz) pair, either may be None.
    free: free middle PEQ slots per channel -- one number, or one per channel."""
    frees = list(free) if isinstance(free, (list, tuple)) else [free] * len(crossovers)

    def channel(hp, lp, n_free):
        fils = []
        if hp:
            fils.append('<Fil T="16" F="%.2f" Q="0.7" G="-%d" dF="%d" FN="1" I="0" FilBy="0"/>' % (hp, slope, hp))
        if lp:
            fils.append('<Fil T="15" F="%.2f" Q="0.7" G="-%d" dF="%d" FN="2" I="0" FilBy="0"/>' % (lp, slope, lp))
        fils += ['<Fil T="1" F="25.00" Q="1" G="0" dF="25" FN="12" I="0" FilBy="0"/>']
        fils += ['<Fil T="1" F="1000.00" Q="1" G="0" dF="1000" FN="%d" I="0" FilBy="0"/>' % (20 + i)
                 for i in range(n_free)]
        fils += ['<Fil T="1" F="20000.00" Q="1" G="0" dF="20000" FN="13" I="0" FilBy="0"/>']
        return ('<OC ON="1" CINV="0">' + "".join(fils) + '<Vol T="15" L="1.0" i="0"/>'
                '<T PM="1" P="0" T="0"/></OC>')
    afpx._encode_unchecked("<ATF>" + "".join(channel(hp, lp, n) for (hp, lp), n in zip(crossovers, frees))
                           + "</ATF>", str(path))
    return str(path)


class AutomaticFlowTest(unittest.TestCase):
    """`next` lists the newer tools by itself, with arguments that run as
    printed, so a session handed captures and no instructions still uses them."""

    TWO_WAY = ((2600, None), (2600, None), (80, 2600), (80, 2600), (20, 80), (20, 80))
    THREE_WAY = ((2600, None), (2600, None), (300, 2600), (300, 2600), (80, 300), (80, 300), (20, 80), (20, 80))

    @staticmethod
    def commands(report, name):
        return [row["command"] for row in report["run"] if row["command"].startswith("pipeline.py %s " % name)]

    @staticmethod
    def words(command):
        return [w.strip("\"'") for w in shlex.split(command, posix=False)]

    def run_listed(self, command):
        words = self.words(command)
        args = pipeline.build_parser().parse_args(words[1:] + ["--out", os.devnull])
        return {"lr-match": pipeline.lr_match, "acoustic-xo": mmm.acoustic_xo_cmd,
                "bass-optimize": bassopt.bass_optimize_cmd, "propose": pipeline.propose_cmd}[words[1]](args)

    @staticmethod
    def band_of(command):
        words = AutomaticFlowTest.words(command)
        i = words.index("--band")
        return float(words[i + 1]), float(words[i + 2])

    # ---------------------------------------------------------------- left/right
    def test_a_driver_pair_is_matched_inside_the_passband_it_shares(self):
        report = planner.next_steps([str(REAL)])
        target, image = self.commands(report, "lr-match")
        self.assertNotIn("--mode image", target)
        self.assertIn("--mode image", image)
        for cmd in (target, image):
            lo, hi = self.band_of(cmd)                  # -20 dB at 75 and 2797 Hz: one octave in at the top
            self.assertEqual(lo, 150.0)
            self.assertTrue(1300.0 < hi < 1500.0, hi)
            self.assertNotIn("Tweeter", cmd)            # that set mixes export smoothing: nothing is compared
        confirm = image.split("--confirm")[1]
        self.assertIn("Both Mids", confirm)
        self.assertIn("System Sum", confirm)
        # Why the band is passed: on its default 300-6000 Hz the midranges' stopband decides the
        # trim, and it lands on the side the level notes say is the QUIETER one.
        left, right = str(REAL / "Front Left Mid.txt"), str(REAL / "Front Right Mid.txt")
        default = pipeline.lr_match(parse("lr-match", "--left", left, "--right", right, "--target", "default"))
        self.assertEqual(default["trim"]["side"], "left")
        self.assertTrue(any("reaches outside the passband this pair shares" in n for n in default["notes"]))
        listed = self.run_listed(target)
        self.assertEqual(listed["trim"]["side"], "right")
        self.assertFalse(any("reaches outside the passband" in n for n in listed["notes"]))
        # two solos of one driver are not two sides: the trim is that driver's, not the whole side's
        self.assertEqual((default["meta"]["scope"], listed["meta"]["scope"]), ("driver_pair", "driver_pair"))
        self.assertTrue(any("that driver's channel on the louder side only" in n for n in listed["notes"]))
        self.assertFalse(any("every channel of the louder side" in n for n in listed["notes"]))
        self.assertIn("that driver's channels only", [row["why"] for row in report["run"]
                                                      if row["command"] == target][0])
        result = self.run_listed(image)
        self.assertEqual((result["mode"], result["trim"]["side"]), ("image", "right"))
        self.assertEqual(len(result["cuts"]), 2)
        self.assertEqual([c["side"] for c in near(result["cuts"], 155.0, 0.1)], ["left"])
        self.assertEqual([c["side"] for c in near(result["cuts"], 645.0, 0.1)], ["right"])
        self.assertLess(result["wrms_after_db"], result["wrms_before_db"] - 0.3)
        self.assertLess(result["sum_tone"]["roughness_after_db"], result["sum_tone"]["roughness_before_db"])

    def test_the_pair_band_rules(self):
        def cap(lo, hi, first=10.0, last=23369.0):
            return {"passband": None if lo is None else (float(lo), float(hi)), "freqs": np.array([first, last])}
        self.assertEqual(planner._pair_band(cap(75, 3029), cap(75, 2797)), (150.0, 1398.5))
        # the top of the data is not a crossover skirt: no inset there, only the 16 kHz ceiling
        self.assertEqual(planner._pair_band(cap(1176, 23369), cap(1126, 23369)), (2352.0, 16000.0))
        self.assertIsNone(planner._pair_band(cap(None, None), cap(75, 3000)))       # whole sides
        self.assertEqual(planner._pair_band(cap(50, 400), cap(50, 400)), (100.0, 200.0))
        self.assertEqual(planner._pair_band(cap(100, 300), cap(100, 300)), (100.0, 300.0))

    def session(self, root, names):
        f = measure.common_grid(10.0, 23000.0, 96)
        side = 75.0 + _lr4_db(f, 80.0, "hp")
        sub = 80.0 + _lr4_db(f, 80.0, "lp")
        spl = {"Front L": side, "Front R": side + 0.5, "Front Both": side + 3.2,
               "System Sum": 10 * np.log10(10 ** ((side + 3.2) / 10) + 10 ** (sub / 10)),
               "Sub": np.maximum(sub, 20.0), "Midbass Both": side + 3.2,
               "Sub Midbass Both": 10 * np.log10(10 ** ((side + 3.2) / 10) + 10 ** (sub / 10))}
        for name in names:
            dba = 62.0 if name in ("Front L", "Front R") else 65.0
            rew_text(Path(root) / (name + ".txt"), f, spl[name], name, averages=140, dba=dba,
                     dbc=dba + 3, unw=dba + 4, rms=dba + 4.2)

    def test_whole_sides_keep_the_commands_own_band(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.session(tmp, ("Front L", "Front R", "Front Both", "System Sum"))
            report = planner.next_steps([tmp])
            target, image = self.commands(report, "lr-match")
            self.assertNotIn("--band", target + image)
            self.assertIn("Front Both", image.split("--confirm")[1])
            out = self.run_listed(image)
            self.assertEqual(out["meta"]["band_hz"], [300.0, 6000.0])
            self.assertEqual((out["meta"]["scope"], out["meta"]["pair_passband_hz"]), ("whole_sides", None))
            self.assertTrue(any("every channel of the louder side" in n for n in out["notes"]))
            self.assertFalse(any("reaches outside the passband" in n for n in out["notes"]))

    # ---------------------------------------------------------------- acoustic-xo
    def test_each_driver_solo_is_checked_against_its_crossover_once_the_tune_is_given(self):
        bare = planner.next_steps([str(REAL)])
        self.assertEqual(self.commands(bare, "acoustic-xo"), [])
        self.assertTrue(any("acoustic-xo" in s and "--afpx" in s for s in bare["info"]))
        with tempfile.TemporaryDirectory() as tmp:
            tune = write_tune(Path(tmp) / "car.afpx", self.TWO_WAY)
            asked = self.commands(planner.next_steps([str(REAL)], afpx_path=tune), "acoustic-xo")
            self.assertEqual(len(asked), 5)             # four left/right solos and the sub; never a pair
            self.assertTrue(all("<confirmed rate>" in c and "<channel>" not in c for c in asked))
            channel = {}
            for cmd in self.commands(planner.next_steps([str(REAL)], afpx_path=tune, dsp_rate=96000.0),
                                     "acoustic-xo"):
                self.assertNotIn("<", cmd)
                words = self.words(cmd)
                self.assertNotIn(words[words.index("--capture") + 1], words[words.index("--floor"):])
                out = self.run_listed(cmd)
                self.assertTrue(out["sections"])
                channel[Path(out["meta"]["capture"]).stem] = out["meta"]["channel"]
            self.assertEqual(channel, {"Front Left Tweeter": 0, "Front Right Tweeter": 1, "Front Left Mid": 2,
                                       "Front Right Mid": 3, "Subwoofer": 4})
            # two groups a "Mid" could be, with different crossovers: the user names the channel
            tune3 = write_tune(Path(tmp) / "three.afpx", self.THREE_WAY)
            three = planner.next_steps([str(REAL)], afpx_path=tune3, dsp_rate=96000.0)
            lines = self.commands(three, "acoustic-xo")
            self.assertEqual(sorted("<channel>" in c for c in lines), [False, False, False, True, True])
            self.assertTrue(all("Mid" in c for c in lines if "<channel>" in c))
            for row in three["run"]:
                if row["command"] in lines:             # the reader is told where the channel came from
                    self.assertIn("ask)" if "<channel>" in row["command"] else "confirm it)", row["why"])

    def test_the_channel_is_filled_in_only_when_the_tune_leaves_no_choice(self):
        def chan(index, role, hp, lp):
            return {"index": index, "inferred_role": role, "hp_hz": hp, "hp_slope_db_oct": 24.0 if hp else None,
                    "lp_hz": lp, "lp_slope_db_oct": 24.0 if lp else None}
        mid = {"role": {"driver": "mid", "side": "left"}, "passband": (75.0, 2797.0)}
        right = {"role": {"driver": "mid", "side": "right"}, "passband": (75.0, 2797.0)}
        two_way = [chan(0, "tweeter", 2600.0, None), chan(1, "tweeter", 2600.0, None),
                   chan(2, "midbass/mid", 80.0, 2600.0), chan(3, "midbass/mid", 80.0, 2600.0)]
        self.assertEqual(planner._tune_channel(two_way, mid), (2, 2))
        self.assertEqual(planner._tune_channel(two_way, right), (3, 2))
        three_way = two_way[:2] + [chan(2, "midrange", 300.0, 2600.0), chan(3, "midrange", 300.0, 2600.0),
                                   chan(4, "midbass/mid", 80.0, 300.0), chan(5, "midbass/mid", 80.0, 300.0)]
        self.assertIsNone(planner._tune_channel(three_way, mid))
        uneven = two_way[:3] + [chan(3, "midbass/mid", 100.0, 2600.0)]
        self.assertIsNone(planner._tune_channel(uneven, mid))
        # a crossover that passes nothing the capture plays is not this driver's
        self.assertIsNone(planner._tune_channel([chan(0, "midbass/mid", 80.0, 60.0)], mid))
        self.assertIsNone(planner._tune_channel([chan(0, "midbass/mid", None, None)], mid))
        self.assertIsNone(planner._tune_channel(None, mid))

    def test_a_capture_named_for_its_channel_needs_no_guess(self):
        f = measure.common_grid(10.0, 23000.0, 96)
        mid = 75.0 + _lr4_db(f, 80.0, "hp") + _lr4_db(f, 2600.0, "lp")
        with tempfile.TemporaryDirectory() as tmp:
            for name, spl in (("ch3 midbass XO", mid), ("ch3 midbass EQ", mid),
                              ("ch0 tweeter EQ", 70.0 + _lr4_db(f, 2600.0, "hp"))):
                rew_text(Path(tmp) / (name + ".txt"), f, np.maximum(spl, 20.0), name, averages=140)
            tune = write_tune(Path(tmp) / "three.afpx", self.THREE_WAY)     # no single "midbass" crossover
            report = planner.next_steps([tmp], afpx_path=tune, dsp_rate=96000.0)
            lines = self.commands(report, "acoustic-xo")
            got = {Path(self.words(c)[self.words(c).index("--capture") + 1]).stem:
                   self.words(c)[self.words(c).index("--channel") + 1] for c in lines}
            self.assertEqual(got, {"ch3 midbass EQ": "3", "ch0 tweeter EQ": "0"})      # the EQ stage only
            self.assertTrue(all("capture's name" in row["why"] for row in report["run"]
                                if row["command"] in lines))

    def test_an_unreadable_tune_costs_the_hints_not_the_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "not_a_tune.afpx"
            bad.write_text("this is not a tune")
            report = planner.next_steps([str(REAL)], afpx_path=str(bad))
        self.assertTrue(any(s.startswith("could not read") for s in report["info"]))
        self.assertTrue(all("<channel>" in c for c in self.commands(report, "acoustic-xo")))
        self.assertTrue(self.commands(report, "propose"))

    # ---------------------------------------------------------------- bass-optimize
    @staticmethod
    def write_bass3(root, style, positions=3, sub_late_ms=3.0):
        """The fifteen-sweep set under the names capture-plan --goal bass3 gives, with REW's own
        text-export header or the one rew_api.py export writes."""
        scene = BassOptimizeTest.scene(sub_late_ms=sub_late_ms, positions=positions)
        keep = (F >= 20.0) & (F <= 2000.0)
        for key, label in (("sub", "Sub"), ("left", "Left Mid"), ("right", "Right Mid")):
            for i, h in enumerate(scene[key], 1):
                title = "%s P%d" % (label, i)
                rows = ["%.4f %.3f %.3f" % (f, 70.0 + 20 * np.log10(abs(x)), np.degrees(np.angle(x)))
                        for f, x in zip(F[keep], h[keep])]
                if style == "rew":
                    head = ["* Measurement data measured by REW V5.40 beta 127",
                            "* Source: UMIK-1  Gain: 18dB, Primary, volume: 1.000",
                            "* Format: 256k Log Swept Sine, 1 sweep at -12.0 dBFS using an acoustic timing "
                            "reference",
                            "* Dated: Nov 14, 2026, 8:34:16 PM", "* Measurement: " + title, "* Smoothing: None",
                            "* Frequency Step: 96 ppo", "* Start Frequency: 20 Hz", "*",
                            "* Freq(Hz) SPL(dB) Phase(degrees)"]
                else:
                    head = ["* REW API export: %s (0000-%d)" % (title, i), "* smoothing None, unit SPL",
                            "* timing reference: Acoustic", "* Freq(Hz) SPL(dB) Phase(degrees)"]
                (Path(root) / (title + ".txt")).write_text("\n".join(head + rows) + "\n")

    def test_position_sweeps_get_a_bass_optimize_line(self):
        for style in ("rew", "api"):
            with self.subTest(header=style), tempfile.TemporaryDirectory() as tmp:
                self.write_bass3(tmp, style)
                self.session(tmp, ("System Sum",))
                asked = planner.next_steps([tmp])
                self.assertIn("<confirmed rate>", self.commands(asked, "bass-optimize")[0])
                tune = write_tune(Path(tmp) / "car.afpx", self.TWO_WAY)
                report = planner.next_steps([tmp], afpx_path=tune, dsp_rate=96000.0)
                (line,) = self.commands(report, "bass-optimize")
                words = self.words(line)
                for flag, label in (("--sub", "Sub"), ("--left", "Left Mid"), ("--right", "Right Mid")):
                    start = words.index(flag) + 1
                    self.assertEqual([Path(w).stem for w in words[start:start + 3]],
                                     ["%s P%d" % (label, n) for n in (1, 2, 3)])
                self.assertEqual(words[words.index("--sub-lp") + 1], "80,24")
                self.assertEqual(words[words.index("--mid-hp") + 1], "80,24")
                out = self.run_listed(line)
                self.assertEqual(out["positions"], 3)
                self.assertAlmostEqual(out["recommended"]["settings"]["sub_delay_ms"], -3.0, delta=0.1)
                # a timed sweep at a fixed spot is not a moving-mic solo: it is no noise floor, no
                # side for `finish`, and the image is read at the head centre
                rest = [row["command"] for row in report["run"] if row["command"] != line]
                self.assertFalse(any("--noise-floor" in c or "--left" in c for c in rest
                                     if not c.startswith("pipeline.py imaging")))
                (image,) = self.commands(report, "imaging")
                self.assertIn("Left Mid P1", image)
                self.assertIn("Right Mid P1", image)

    def test_a_position_with_a_sweep_missing_is_left_out_and_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write_bass3(tmp, "rew")
            (Path(tmp) / "Right Mid P2.txt").unlink()
            report = planner.next_steps([tmp], dsp_rate=96000.0)
            words = self.words(self.commands(report, "bass-optimize")[0])
            self.assertEqual([Path(w).stem for w in words[words.index("--sub") + 1:words.index("--left")]],
                             ["Sub P1", "Sub P3"])
            self.assertTrue(any(b["what"] == "bass-optimize at mic position 2" and "Right Mid P2" in b["why"]
                                for b in report["blocked"]))
            # a sub-and-midbass sweep is not the sub alone
            for name in ("Sub", "Left Mid", "Right Mid"):
                for p in (1, 3):
                    (Path(tmp) / ("%s P%d.txt" % (name, p))).unlink()
            os.replace(Path(tmp) / "Sub P2.txt", Path(tmp) / "Sub Midbass P2.txt")
            text = (Path(tmp) / "Sub Midbass P2.txt").read_text().replace("Measurement: Sub P2",
                                                                          "Measurement: Sub Midbass P2")
            (Path(tmp) / "Sub Midbass P2.txt").write_text(text)
            again = planner.next_steps([tmp], dsp_rate=96000.0)
            self.assertEqual(self.commands(again, "bass-optimize"), [])
            self.assertTrue(all("Sub Midbass" not in b["why"] for b in again["blocked"]))

    # ---------------------------------------------------------------- the rest of the list
    def test_the_confirmed_rate_is_written_into_every_command_that_takes_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            tune = write_tune(Path(tmp) / "car.afpx", self.TWO_WAY)
            asked = planner.next_steps([str(REAL)], afpx_path=tune)
            self.assertTrue(any("<confirmed rate>" in row["command"] for row in asked["run"]))
            self.assertNotIn("--dsp-rate", self.commands(asked, "propose")[0])
            filled = planner.next_steps([str(REAL)], afpx_path=tune, dsp_rate=48000.0)
        self.assertFalse(any("<confirmed rate>" in row["command"] for row in filled["run"]))
        for name in ("propose", "refine", "acoustic-xo"):
            self.assertTrue(all("--dsp-rate 48000" in c for c in self.commands(filled, name)), name)
        self.assertIn("--dsp-rate 48000", [c for c in self.commands(filled, "lr-match") if "image" in c][0])
        self.assertEqual(len(asked["run"]), len(filled["run"]))
        with self.assertRaisesRegex(ValueError, "confirmed internal DSP rate"):
            planner.next_steps([str(REAL)], dsp_rate=0.0)

    def test_a_set_that_cannot_be_compared_says_what_puts_it_right(self):
        # one tweeter solo was exported with 1/48-octave smoothing: a new export, not a new capture
        blocked = planner.next_steps([str(REAL)])["blocked"]
        (row,) = [b for b in blocked if "Both Tweeters" in b["what"]]
        self.assertIn("lr-match", row["what"])
        self.assertIn("different smoothing (1/48 octave, none)", row["why"])
        self.assertIn("no new capture is needed", row["why"])
        self.assertNotIn("playback level", row["why"])
        # a playback level that moved is a different fault with a different remedy
        with tempfile.TemporaryDirectory() as tmp:
            f = measure.common_grid(10.0, 23000.0, 96)
            side = 75.0 + _lr4_db(f, 80.0, "hp")
            for name, spl, dba in (("Front L", side, 62.0), ("Front R", side + 0.5, 62.0),
                                   ("Front Both", side + 9.0, 71.0)):
                rew_text(Path(tmp) / (name + ".txt"), f, spl, name, averages=140, dba=dba, dbc=dba + 3,
                         unw=dba + 4, rms=dba + 4.2)
            report = planner.next_steps([tmp])
            (row,) = [b for b in report["blocked"] if "Front Both" in b["what"]]
            self.assertIn("playback level was not held", row["why"])
            self.assertIn("capture the three again", row["why"])
            self.assertNotIn("smoothing", row["why"])
            self.assertEqual(self.commands(report, "lr-match"), [])

    def test_the_answer_says_what_to_do_with_the_list(self):
        order = planner.next_steps([str(REAL)])["order"]
        self.assertIn("placeholder", order[0])
        self.assertTrue(any("Tune order" in s for s in order))
        text = " ".join(order)
        for tool in ("shelf_check", "bass_balance", "acoustic-xo", "lr-match", "bass-optimize", "mmm-align",
                     "propose", "verify", "finish"):
            self.assertIn(tool, text)
        self.assertLess(text.index("acoustic-xo"), text.index("bass-optimize"))      # driver-local EQ first
        self.assertLess(text.index("bass-optimize"), text.index("system tone"))      # system tone last
        self.assertTrue(any("bass3" in n for n in planner.plan(["tone", "bass"])["notes"]))
        self.assertFalse(any("bass3" in n for n in planner.plan(["bass3"])["notes"]))

    def test_finish_is_given_the_sub_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.session(tmp, ("System Sum", "Sub", "Midbass Both", "Sub Midbass Both"))
            words = self.words(self.commands(planner.next_steps([tmp]), "finish")[0])
            self.assertEqual(Path(words[words.index("--sub") + 1]).stem, "Sub")
            (Path(tmp) / "Sub.txt").unlink()
            self.assertNotIn("--sub", self.words(self.commands(planner.next_steps([tmp]), "finish")[0]))

    # ---------------------------------------------------------------- propose
    REAL_PROPOSE = ("propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm", "--target",
                    "default", "--dsp-rate", "96000", "--cancel-check", str(REAL / "Front Left Mid.txt"),
                    str(REAL / "Front Right Mid.txt"), str(REAL / "Both Mids.txt"))

    def test_the_propose_command_previews_the_peq_that_would_follow_the_shelf(self):
        plain = pipeline.propose(parse(*self.REAL_PROPOSE))
        self.assertNotIn("then_peq", plain["shelf_check"])          # the function itself is unchanged
        report = pipeline.propose_cmd(parse(*self.REAL_PROPOSE))
        self.assertEqual(report["proposal"], plain["proposal"])     # ... and so is the proposal
        self.assertNotIn("preview_only", report["proposal"])
        then = report["shelf_check"]["then_peq"]
        self.assertTrue(then["preview_only"] and then["bands"])
        error = then["target_error_db"]
        self.assertEqual(error["peq_alone"], report["prediction"]["score_after_db"])
        self.assertAlmostEqual(error["now"], report["prediction"]["score_before_db"], delta=0.005)
        self.assertAlmostEqual(error["shelf_alone"], report["shelf_check"]["score_db"]["with_shelf"], delta=0.005)
        self.assertLess(error["shelf_then_peq"], error["shelf_alone"])
        self.assertAlmostEqual(then["gain_over_peq_alone_db"], error["peq_alone"] - error["shelf_then_peq"],
                               delta=0.001)
        # The two routes are judged like any two candidates: on this capture the shelf route is
        # predicted about 0.13 dB closer, inside the report's 0.5 dB margin, so they tie and the
        # simpler one stands. The shelf is offered, not urged.
        self.assertEqual(then["margin_db"], report["judging"]["margin_db"])
        self.assertTrue(0.0 < then["gain_over_peq_alone_db"] < then["margin_db"], then)
        self.assertEqual(then["route"], "peq_alone")
        notes = [n for n in report["notes"] if n.startswith("top end: one high shelf")]
        self.assertEqual(len(notes), 1)
        self.assertIn("The shelf is optional here", notes[0])
        self.assertIn("not for writing", notes[0])
        self.assertNotIn("--shelf-first previews", notes[0])
        self.assertNotIn("Write the shelf alone", notes[0])

    def test_the_shelf_route_is_urged_only_past_the_judging_margin(self):
        # Two bands allowed, two peaks to cut and a top end 6 dB hot: without the shelf the
        # budget is spent on the peaks and the top stays hot; with it everything is covered.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(120.0, 2.0, 6.0), (636.0, 5.0, 6.0)], seed=3)
                      + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, 6.0))
            report = pipeline.propose_cmd(parse("propose", "--measurement", str(path), "--capture", "mmm",
                                                "--target", "default", "--dsp-rate", "96000",
                                                "--max-bands", "2"))
        then = report["shelf_check"]["then_peq"]
        self.assertGreater(then["gain_over_peq_alone_db"], then["margin_db"])
        self.assertEqual(then["route"], "shelf_first")
        (note,) = [n for n in report["notes"] if n.startswith("top end: one high shelf")]
        self.assertIn("Shelf first is the better route", note)
        self.assertIn("Write the shelf alone, re-capture", note)
        self.assertIn("not for writing", note)
        self.assertNotIn("preview_only", report["proposal"])         # the bands alone stay writable

    def test_no_shelf_no_preview_and_an_asked_for_preview_is_not_nested(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "System Sum.txt"
            write_mmm(path, on_target([(636.0, 5.0, 6.0)], seed=3))
            args = ("propose", "--measurement", str(path), "--capture", "mmm", "--target", "default",
                    "--dsp-rate", "96000")
            report = pipeline.propose_cmd(parse(*args))
            self.assertEqual(report["shelf_check"]["verdict"], "not_needed")
            self.assertNotIn("then_peq", report["shelf_check"])
            hot = Path(tmp) / "Hot Sum.txt"
            write_mmm(hot, on_target([(636.0, 5.0, 6.0)], seed=3) + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, 5.0))
            asked = pipeline.propose_cmd(parse(*(args[:2] + (str(hot),) + args[3:] + ("--shelf-first",))))
            self.assertTrue(asked["proposal"]["preview_only"])
            self.assertNotIn("then_peq", asked["shelf_check"])

    def test_a_preview_that_cannot_be_fitted_leaves_the_proposal_standing(self):
        plain = pipeline.propose(parse(*self.REAL_PROPOSE))
        real = pipeline.propose

        def refuses_the_preview(args):
            if getattr(args, "shelf_first", False):
                raise ValueError("tilt too steep with the shelf in place")
            return real(args)
        pipeline.propose = refuses_the_preview
        try:
            report = pipeline.propose_cmd(parse(*self.REAL_PROPOSE))
        finally:
            pipeline.propose = real
        self.assertEqual(report["proposal"], plain["proposal"])
        self.assertNotIn("then_peq", report["shelf_check"])
        self.assertTrue(any("could not be previewed (ValueError: tilt too steep" in n for n in report["notes"]))

    def test_the_command_line_runs_what_next_prints(self):
        def cli(*argv):
            run = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"), *argv], text=True,
                                 capture_output=True, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            return __import__("json").loads(run.stdout)
        report = cli("next", "--captures", str(REAL), "--dsp-rate", "96000")
        self.assertIn("order", report)
        ran = cli(*self.words(self.commands(report, "propose")[0])[1:])
        self.assertEqual(ran["meta"]["dsp_sample_rate_hz"], 96000.0)
        self.assertIn("then_peq", ran["shelf_check"])
        image = cli(*self.words([c for c in self.commands(report, "lr-match") if "--mode image" in c][0])[1:])
        self.assertEqual(image["mode"], "image")
        self.assertFalse(any("no --dsp-rate" in n for n in image["notes"]))



class SlotsShelfVerifyAndEvalTest(unittest.TestCase):
    """1.34.0: proposals fitted to the tune's free PEQ slots, verify judging a written high
    shelf, and the S15 evaluation folder that exercises the automatic flow."""

    TWO_WAY = ((80, 3000), (80, 3000), (3000, None), (3000, None), (None, 80))
    REAL_SUM = ("propose", "--measurement", str(REAL / "System Sum.txt"), "--capture", "mmm",
                "--target", "default", "--dsp-rate", "96000")

    def propose_with(self, tmp, free, *extra):
        tune = write_tune(Path(tmp) / ("free%d.afpx" % free), self.TWO_WAY, free=[free, free, 8, 8, 8])
        return pipeline.propose_cmd(parse(*self.REAL_SUM, "--slots-from", tune, *extra))

    def test_a_proposal_is_fitted_to_the_free_slots_and_never_above_its_budget(self):
        plain = pipeline.propose_cmd(parse(*self.REAL_SUM))["proposal"]["bands"]
        with tempfile.TemporaryDirectory() as tmp:
            roomy = self.propose_with(tmp, 8)
            tight = self.propose_with(tmp, 1)
            full = self.propose_with(tmp, 0)
            tweeters_only = self.propose_with(tmp, 0, "--channels", "2", "3")
        # room for every band: the proposal is the one without --slots-from
        self.assertEqual(roomy["proposal"]["bands"], plain)
        self.assertEqual((roomy["slot_check"]["max_bands_used"], roomy["slot_check"]["writable"]), (5, True))
        # no --cancel-check: a boost the fit refused is not brought back, not even as a trial
        self.assertFalse([b for b in plain + roomy["proposal"]["needs_trial"] if b["gain_db"] > 0])
        # one free slot on the midbass channels: fewer bands, each with a slot where it lands
        check = tight["slot_check"]
        self.assertTrue(check["writable"])
        self.assertLess(check["max_bands_used"], 5)
        self.assertTrue(all(c["bands_here"] <= c["free_middle_slots"] for c in check["channels"]))
        self.assertTrue(any("fitted to the free PEQ slots" in n for n in tight["notes"]))
        # no free slot at all: fewer bands cannot help, so the proposal is kept and called unwritable
        self.assertFalse(full["slot_check"]["writable"])
        self.assertEqual(full["proposal"]["bands"], plain)
        self.assertTrue(any("not writable as it stands: ch0, ch1 have" in n for n in full["notes"]))
        # counted over the channels the EQ goes on, the full midbass channels do not count
        self.assertEqual([c["channel"] for c in tweeters_only["slot_check"]["channels"]], [2, 3])
        self.assertTrue(tweeters_only["slot_check"]["writable"])
        self.assertFalse(any("pass --channels" in n for n in tweeters_only["notes"]))

    def test_next_gives_propose_the_tune_and_refine_the_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            tune = write_tune(Path(tmp) / "car.afpx", self.TWO_WAY, free=8)
            filled = planner.next_steps([str(REAL)], afpx_path=tune, dsp_rate=96000.0)
            asked = planner.next_steps([str(REAL)], afpx_path=tune)
        propose, sub_alone = AutomaticFlowTest.commands(filled, "propose")
        self.assertIn("--slots-from", propose)
        self.assertNotIn("--fit-band", propose)
        self.assertIn("--fit-band", sub_alone)      # the full-system fit stops at 60 Hz
        self.assertIn("--slots-from", sub_alone)
        (refine,) = AutomaticFlowTest.commands(filled, "refine")
        self.assertIn("--dsp-rate 96000", refine)
        self.assertIn("<channels>", refine)
        self.assertIn("--dsp-rate <confirmed rate>", AutomaticFlowTest.commands(asked, "refine")[0])
        self.assertNotIn("--slots-from", AutomaticFlowTest.commands(planner.next_steps([str(REAL)]), "propose")[0])

    def shelf_session(self, tmp, loaded=True):
        rng = np.random.default_rng(11)
        before = on_target([], seed=5) + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, 6.0)
        after = before + rng.normal(0.0, 0.2, EXPORT_F.size)
        if loaded:
            after = after + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, -5.5, fs=96000.0)
        b, a = Path(tmp) / "before.txt", Path(tmp) / "after.txt"
        write_mmm(b, before)
        write_mmm(a, after)
        return str(b), str(a)

    def test_verify_judges_a_written_shelf_where_it_acts(self):
        with tempfile.TemporaryDirectory() as tmp:
            b, a = self.shelf_session(tmp)
            out = pipeline.verify(parse("verify", "--before", b, "--after", a, "--high-shelf", "7000,0.7,-5.5",
                                        "--dsp-rate", "96000", "--capture", "mmm"))
            (row,) = out["bands"]
            self.assertEqual((row["filter"], row["change"], row["verdict"]), ("high_shelf", "added", "confirmed"))
            self.assertLess(row["predicted_change_db"], -2.0)
            self.assertLess(abs(row["error_db"]), 0.5)
            self.assertLess(abs(out["level_offset_db"]), 0.3)          # aligned below the shelf
        with tempfile.TemporaryDirectory() as tmp:
            b, a = self.shelf_session(tmp, loaded=False)
            out = pipeline.verify(parse("verify", "--before", b, "--after", a, "--high-shelf", "7000,0.7,-5.5",
                                        "--dsp-rate", "96000", "--capture", "mmm"))
            self.assertEqual(out["bands"][0]["verdict"], "reverted_recommended")

    def test_verify_takes_the_shelf_from_the_report_that_advised_it(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            peaks = on_target([(120.0, 2.0, 6.0), (636.0, 5.0, 6.0)], seed=3)
            b, a = Path(tmp) / "before.txt", Path(tmp) / "after.txt"
            write_mmm(b, peaks + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, 6.0))
            report = pipeline.propose_cmd(parse("propose", "--measurement", str(b), "--capture", "mmm",
                                                "--target", "default", "--dsp-rate", "96000", "--max-bands", "2"))
            self.assertEqual(report["shelf_check"]["then_peq"]["route"], "shelf_first")
            (note,) = [n for n in report["notes"] if n.startswith("top end: one high shelf")]
            self.assertIn("--written shelf", note)
            shelf = report["shelf_check"]["high_shelf"]
            write_mmm(a, peaks + tunelib.high_shelf_db(EXPORT_F, 7000.0, 0.7, 6.0)
                      + tunelib.high_shelf_db(EXPORT_F, shelf["f_hz"], shelf["q"], shelf["gain_db"], fs=96000.0))
            path = Path(tmp) / "propose.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            common = ("verify", "--before", str(b), "--after", str(a), "--report", str(path),
                      "--dsp-rate", "96000", "--capture", "mmm")
            shelf_only = pipeline.verify(parse(*common, "--written", "shelf"))
            (row,) = shelf_only["bands"]
            self.assertEqual((row["filter"], row["F"], row["G"]), ("high_shelf", shelf["f_hz"], shelf["gain_db"]))
            self.assertEqual(row["verdict"], "confirmed")
            as_bands = pipeline.verify(parse(*common))           # the default: the report's bands
            self.assertTrue(any("--written shelf" in n for n in as_bands["notes"]))
            self.assertTrue(all(r["filter"] == "peq" for r in as_bands["bands"]))
            # a refine report holds no shelf_check; a report without a shelf has nothing to take
            refine_like = Path(tmp) / "refine.json"
            refine_like.write_text(json.dumps({"verify_with": {"bands": [], "old_bands": []}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "needs a propose report"):
                pipeline.verify(parse("verify", "--before", str(b), "--after", str(a), "--report", str(refine_like),
                                      "--dsp-rate", "96000", "--written", "shelf"))
            report["shelf_check"] = {"verdict": "not_needed"}
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "proposes no high shelf"):
                pipeline.verify(parse(*common, "--written", "both"))

    def test_the_s15_folder_runs_the_whole_automatic_flow(self):
        import json
        scenarios = json.loads((ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
        (s15,) = [s for s in scenarios["scenarios"] if s["id"] == "S15"]
        self.assertIn("captures/", s15["prompt"])
        self.assertIn("mytune.afpx", s15["prompt"])
        with tempfile.TemporaryDirectory() as tmp:
            made = subprocess.run([sys.executable, str(ROOT / "evals" / "make_fixtures.py"), tmp],
                                  text=True, capture_output=True, check=False)
            self.assertEqual(made.returncode, 0, made.stderr)
            report = planner.next_steps([str(Path(tmp) / "captures")], afpx_path=str(Path(tmp) / "mytune.afpx"),
                                        dsp_rate=96000.0)
            self.assertEqual(report["blocked"], [])
            run = [row["command"] for row in report["run"]]
            self.assertTrue(any("lr-match --mode image" in c for c in run))
            self.assertTrue(any(c.startswith("pipeline.py propose ") and "--slots-from" in c for c in run))
            xo = AutomaticFlowTest.commands(report, "acoustic-xo")
            self.assertEqual(sorted(AutomaticFlowTest.words(c)[AutomaticFlowTest.words(c).index("--channel") + 1]
                                    for c in xo), ["2", "3"])
            for command in run:
                if "<" in command:
                    continue
                done = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"),
                                       *AutomaticFlowTest.words(command)[1:]],
                                      text=True, capture_output=True, check=False)
                self.assertEqual(done.returncode, 0, "%s\n%s" % (command, done.stderr))



class Mk2AndSafetyTest(unittest.TestCase):
    """1.35.0: one image-mode cut per peak, writes refused on an unverified channel layout,
    and the P SIX DSP MK2's two setup memories and Power Save in the protocols."""

    def image_cuts(self, folder, left, right, confirm, *extra):
        out = pipeline.lr_match(parse("lr-match", "--mode", "image", "--left", str(folder / left),
                                      "--right", str(folder / right), "--confirm",
                                      *[str(folder / c) for c in confirm], "--target", "default", *extra))
        return [(c["side"], c["f_hz"], c["q"], c["gain_db"]) for c in out["cuts"]], out

    def test_one_peak_gets_one_image_cut(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, str(ROOT / "evals" / "make_fixtures.py"), tmp],
                           capture_output=True, check=True)
            cuts, out = self.image_cuts(Path(tmp) / "captures", "Front Left.txt", "Front Right.txt",
                                        ("Front Both.txt", "System Sum.txt"))
        # the left side's own +4 dB peak at 640 Hz, Q 6: one bell, not two narrow ones beside it
        self.assertEqual(len(cuts), 1, cuts)
        side, f_hz, q, gain = cuts[0]
        self.assertEqual(side, "left")
        self.assertLess(abs(np.log2(f_hz / 640.0)), 1 / 24)
        self.assertTrue(4.0 < q < 8.0 and gain < -1.0, cuts)
        self.assertLessEqual(out["wrms_after_db"], 0.30)
        # the real midrange pair keeps its two separate cuts
        real, _ = self.image_cuts(REAL, "Front Left Mid.txt", "Front Right Mid.txt",
                                  ("Both Mids.txt", "System Sum.txt"), "--band", "150", "1399")
        self.assertEqual([(s, round(f)) for s, f, _q, _g in real], [("left", 155), ("right", 645)])

    def test_every_writer_refuses_an_unverified_channel_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml = afpx.decode(write_tune(Path(tmp) / "t.afpx", ((80, 3000), (3000, None)), free=2))
        afpx.check_layout(xml)                                   # the verified layout passes
        slot = [s for s in afpx.channels(xml)[0]["slots"] if s["free"]][1]["slot_index"]
        extra_delay = xml.replace("</ATF>", '<T T="0" PM="1" P="0"/></ATF>')
        nested = xml.replace("</OC>", "<OC></OC></OC>", 1)
        delay_writes = (lambda x: afpx.write_delay_samples(x, 0, 10),
                        lambda x: afpx.write_phase_rotation(x, 0, 11.25))
        other_writes = (lambda x: afpx.write_filter_slot(x, 0, slot, F=1000.0, Q=2.0, G=-3.0, type_code="17"),
                        lambda x: afpx.write_output_trim(x, {0: -1.0}))
        for write in delay_writes + other_writes:            # a nested block stops every writer
            with self.assertRaisesRegex(ValueError, "refusing to write.*Virtual Channel Processing"):
                write(nested)
        for write in delay_writes:                           # an extra delay tag stops delay and phase writes
            with self.assertRaisesRegex(ValueError, "refusing to write"):
                write(extra_delay)
        for write in other_writes:                           # EQ and trim do not find channels by delay tag
            write(extra_delay)
        self.assertEqual(len(afpx.channels(extra_delay)), 2)    # reading is still allowed

    def test_the_protocols_use_the_two_memories_and_mind_power_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = write_tune(Path(tmp) / "a.afpx", ((80, 3000), (3000, None)))
            b = write_tune(Path(tmp) / "b.afpx", ((80, 3000), (3000, None)))
            out = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"), "ab-make", "--a", a, "--b", b,
                                  "--loudness-db", "0.05", "--out-dir", str(Path(tmp) / "ab")],
                                 text=True, capture_output=True, check=True)
            self.assertIn("memory 1", out.stdout)
            self.assertIn("holding its control button", out.stdout)
            plan = subprocess.run([sys.executable, str(SCRIPTS / "pipeline.py"), "capture-plan", "--goal", "tone"],
                                  text=True, capture_output=True, check=True)
            self.assertIn("Power Save", plan.stdout)


if __name__ == "__main__":
    unittest.main()
