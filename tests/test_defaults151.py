"""umik-audit takes the crossover, DSP rate and tweeter Fs from this car, or says it does not know."""

from __future__ import annotations

from functools import lru_cache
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

import afpx
import pipeline
import tunelib
import zero_loopback as zl

F = zl.f_grid()


def write_tune(path, crossovers, delays):
    def channel(hp, lp, delay):
        fils = "".join('<Fil T="%d" F="%.2f" Q="0.7" G="-24" dF="%d" FN="%d" I="0" FilBy="0"/>' % (t, hz, hz, n)
                       for t, hz, n in ((16, hp, 1), (15, lp, 2)) if hz)
        return ('<OC ON="1" CINV="0">' + fils + '<Fil T="1" F="1000.00" Q="1" G="0" dF="1000" FN="20" I="0" FilBy="0"/>'
                '<Vol T="15" L="1.0" i="0"/><T PM="1" P="0" T="%d"/></OC>' % delay)
    afpx._encode_unchecked("<ATF>" + "".join(channel(h, l, d) for (h, l), d in zip(crossovers, delays)) + "</ATF>",
                           str(path))
    return str(path)


@lru_cache(maxsize=None)
def audit(tw_hp, mid_lp, late_deg=0.0, tune=True, **kw):
    """A two-way front with a sub and rear fill; the left tweeter late by late_deg at the crossover."""
    fc = (tw_hp * mid_lp) ** 0.5
    X = lambda kind, hz: tunelib.crossover_H(F, kind, "LR", 24, hz)
    tw, mid = X("hp", tw_hp), X("lp", mid_lp) * X("hp", 80.0)
    late = tw * np.exp(-2j * np.pi * F * late_deg / 360.0 / fc)
    db = lambda p: 10.0 * np.log10(p * 1e7 + 1e2)
    with tempfile.TemporaryDirectory() as tmp:
        def save(name, p):
            Path(tmp, name + ".txt").write_text("".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, db(p))), encoding="utf-8")
        save("Ambient", np.zeros_like(F))
        for side, t in (("L", late), ("R", tw)):
            save(f"Front {side} Tweeter", abs(t) ** 2)
            save(f"Front {side} Mid", abs(mid) ** 2)
            save(f"Front {side} Tweeter + Mid Normal", abs(mid + t) ** 2)
            save(f"Front {side} Tweeter + Mid Tweeter Inverted", abs(mid - t) ** 2)
            save(f"Rear {side}", 0.03 * abs(mid) ** 2)
        save("Front Stage", abs(mid + late) ** 2 + abs(mid + tw) ** 2)
        if tune:
            # 48 kHz unit: fronts 1 ms, rears 18 ms
            kw["afpx"] = write_tune(Path(tmp, "car.afpx"), [(tw_hp, None)] * 2 + [(80, mid_lp)] * 2
                                    + [(300, 1800)] * 2 + [(20, 80)], [48] * 4 + [864] * 2 + [48])
        return zl.command(SimpleNamespace(dir=tmp, **kw))


class CrossoverSourceTests(unittest.TestCase):
    def test_a_late_tweeter_is_caught_at_the_crossover_in_the_tune(self):
        for hz in (3000, 3500):
            rep = audit(hz, hz, late_deg=90)
            fl, fr = (rep["sections"]["polarity_flip_phase"][s] for s in ("FL", "FR"))
            self.assertAlmostEqual(fl["fc_hz"], hz, delta=1)
            self.assertFalse(fl["within_60_deg_corridor"])
            self.assertTrue(fr["within_60_deg_corridor"])
            self.assertIn("read from the tune", rep["inputs"]["front_crossover"]["FL"]["source"])

    def test_a_healthy_higher_crossover_is_not_called_pulled_to_the_doors(self):
        for hz in (2000, 2600, 3500):
            rep = audit(hz, hz)
            self.assertFalse([x for x in rep["sections"]["stage_height"]["flags"] if "DOORS" in x])
            self.assertEqual(rep["sections"]["stage_height"]["door_pull_not_checked"], [])

    def test_without_a_tune_the_crossover_is_unknown_not_2000(self):
        rep = audit(3500, 3500, late_deg=90, tune=False)
        self.assertIsNone(rep["inputs"]["front_crossover"]["FL"]["fc_hz"])
        self.assertEqual(rep["sections"]["polarity_flip_phase"]["FL"]["status"], "NOT_CHECKED")
        self.assertEqual(rep["sections"]["stage_height"]["door_pull_not_checked"], ["FL", "FR"])
        self.assertTrue(any("--fc-hz" in w for w in rep["warnings"]))
        given = audit(3500, 3500, late_deg=90, tune=False, fc_hz=3500.0)
        self.assertFalse(given["sections"]["polarity_flip_phase"]["FL"]["within_60_deg_corridor"])

    def test_a_given_crossover_wins_but_a_mismatch_is_said(self):
        rep = audit(3500, 3500, fc_hz=2000.0)
        self.assertEqual(rep["inputs"]["front_crossover"]["FL"]["source"], "given with --fc-hz")
        self.assertTrue(any("does not match the tune" in w for w in rep["warnings"]))
        self.assertFalse(any("does not match" in w for w in audit(2000, 2000, fc_hz=2000.0)["warnings"]))

    def test_corners_that_differ_are_both_reported(self):
        row = audit(3500, 2500)
        self.assertTrue(any("3500" in w and "2500" in w for w in row["warnings"]))
        far = audit(3500, 400)
        self.assertIsNone(far["inputs"]["front_crossover"]["FL"]["fc_hz"])

    def test_rehab_never_lifts_a_tweeter_below_its_own_high_pass(self):
        rep = audit(3500, 2500, rehab=True)
        rows = {k: v for k, v in rep["sections"]["clean_slate_rehab"].items() if k.endswith("tweeter")}
        self.assertTrue(rows)
        for row in rows.values():
            self.assertFalse([p for p in row.get("peqs", []) if p["g_db"] > 0 and p["f_hz"] < 3500])


class TweeterFsAndRateTests(unittest.TestCase):
    def test_tweeter_safety_needs_this_tweeters_fs(self):
        axo = audit(2000, 2000)["sections"]["acoustic_xo"]["FL"]
        self.assertIsNone(axo["tweeter_hpf_safe"])
        self.assertTrue(any("--tweeter-fs-hz" in w for w in axo["warnings"]))
        self.assertFalse(audit(2000, 2000, tweeter_fs_hz=1205.0)["sections"]["acoustic_xo"]["FL"]["tweeter_hpf_safe"])

    def test_a_zero_or_negative_fs_is_refused_not_called_safe(self):
        for bad in (0.0, -5.0):
            with self.assertRaises(ValueError):
                zl.command(SimpleNamespace(tweeter_fs_hz=bad))

    def test_the_lower_of_target_and_tune_is_what_the_tweeter_must_survive(self):
        rep = audit(2000, 3000, tweeter_fs_hz=1205.0)  # midway is 2449 Hz, the tweeter still runs from 2000
        self.assertFalse(rep["sections"]["acoustic_xo"]["FL"]["tweeter_hpf_safe"])

    def test_no_rate_means_no_millisecond_rear_delay(self):
        rep = audit(2000, 2000)
        for row in (rep["sections"]["rear_fill"]["delays"], rep["sections"]["stage_height"]["rear_stagger"]):
            self.assertEqual(row["status"], "NOT_CHECKED")
            self.assertEqual(row["rl_samples"], 864)
            self.assertNotIn("rl_ms", row)
        self.assertTrue(any("--dsp-rate" in w for w in rep["warnings"]))
        given = audit(2000, 2000, dsp_rate=48000.0)
        self.assertAlmostEqual(given["sections"]["rear_fill"]["delays"]["rel_rl_ms"], 17.0, places=1)
        self.assertTrue(given["sections"]["rear_fill"]["delays"]["within_barron_15_25_window"])
        self.assertNotIn("warnings", given)

    def test_the_command_line_has_no_car_specific_defaults(self):
        args = pipeline.build_parser().parse_args(["umik-audit", "--dir", "x"])
        self.assertEqual((args.fc_hz, args.dsp_rate, args.tweeter_fs_hz), (None, None, None))


if __name__ == "__main__":
    unittest.main()
