"""v1.51.0: the sub + midbass verdict reads the measured pair before the delay fit."""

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

import tunelib
import zero_loopback as zl

F = zl.f_grid()
FLIP = {"sub_delay_change_ms": 0.0, "flip_sub_polarity": True}


def db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def audit(rho, fc=80.0, noise_db=0.0):
    """Audit a pair whose normalised cross term is `rho` (a number or one value per bin)."""
    a = np.abs(tunelib.crossover_H(F, "lp", "LR", 24, fc)) ** 2
    b = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, fc)) ** 2
    x = 2.0 * np.sqrt(a * b) * rho
    n = np.random.default_rng(3).normal(size=(4, F.size)) * noise_db
    return zl.polarity_flip_phase_audit(
        F, db(a) + n[0], db(b) + n[1], db(a + b + x) + n[2], db(a + b - x) + n[3], fc)


def delay(ms, gamma=1.0):
    return gamma * np.cos(2.0 * np.pi * F * ms / 1000.0)


class MeasuredPairFirstTests(unittest.TestCase):
    def test_louder_inverted_capture_gives_a_flip_trial_in_the_ambiguous_branch(self):
        r = audit(delay(6.25))
        self.assertTrue(r["ambiguous_half_cycle"])
        self.assertEqual(r["sub_trials"], [FLIP])
        self.assertGreater(r["flip_gain_measured_db"], 5.0)
        self.assertIn("already measured", r["action"])
        self.assertNotIn("Do not change the sub", r["action"])

    def test_flip_that_costs_more_than_it_gains_is_not_offered(self):
        # Inverted is louder at the crossover only; normal wins over the rest of the overlap
        r = audit(np.where(np.abs(np.log2(F / 80.0)) < 0.25, -0.8, 0.9))
        self.assertGreater(r["flip_gain_measured_db"], 1.5)
        self.assertNotIn(FLIP, r["sub_trials"])

    def test_poor_fit_cannot_claim_the_corridor(self):
        # True phase about 73 deg at the crossover, no single delay fits the band
        r = audit(0.3 + 0.35 * np.sin(2.0 * np.pi * 2.0 * np.log2(F / 80.0)))
        self.assertLessEqual(r["phase_abs_deg_at_fc"], 60.0)
        self.assertGreater(r["raw_phase_abs_deg_at_fc"], 60.0)
        self.assertIsNone(r["within_60_deg_corridor"])
        self.assertIn("undetermined", r["action"])
        self.assertEqual(r["sub_trials"], [])

    def test_unsupported_delay_is_not_printed_as_a_trial(self):
        # Quarter cycle at the crossover with a shape no delay explains
        r = audit(0.15 + 0.5 * np.sin(2.0 * np.pi * 2.0 * np.log2(F / 80.0) + np.pi))
        self.assertFalse(r["delay_supported"])
        self.assertEqual([t for t in r["sub_trials"] if t["sub_delay_change_ms"]], [])
        self.assertNotRegex(r["action"], r"\d ms")

    def test_supported_delay_still_gives_trials(self):
        r = audit(delay(3.0, 0.8))
        self.assertTrue(r["delay_supported"])
        self.assertAlmostEqual(abs(r["sub_trials"][0]["sub_delay_change_ms"]), 3.0, delta=0.3)

    def test_healthy_joins_stay_clean(self):
        for rho in (1.0, 0.7, delay(0.5, 0.9), delay(1.2)):
            for noise in (0.0, 0.3):
                r = audit(rho, noise_db=noise)
                self.assertTrue(r["within_60_deg_corridor"], r)
                self.assertEqual(r["sub_trials"], [])
                self.assertIn("no delay or polarity change", r["action"])

    def test_front_fix_text_only_outside_the_corridor(self):
        good, bad = audit(0.95, fc=2000.0), audit(-0.9, fc=2000.0)
        self.assertIn("no change needed", good["action"])
        self.assertNotIn("Fix phase", good["action"])
        self.assertIn("Fix phase", bad["action"])
        for r in (good, bad):
            self.assertIn("physical delays locked", r["action"])
            self.assertEqual(r["sub_trials"], [])

    def test_high_sub_join_is_not_treated_as_a_front_pair(self):
        # Sub 8 dB hot with a 280 Hz low-pass: the levels meet above 300 Hz
        a = 6.3 * np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 280.0)) ** 2
        b = np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 280.0)) ** 2
        x = -1.8 * np.sqrt(a * b)
        r = zl.polarity_flip_phase_audit(F, db(a), db(b), db(a + b + x), db(a + b - x), 280.0)
        self.assertGreater(r["fc_hz"], 300.0)
        self.assertFalse(r["front_delay_locked"])
        self.assertEqual(r["sub_trials"][0], FLIP)

    def test_energy_gate_ignores_bin_scatter_but_not_level_drift(self):
        self.assertEqual(audit(0.9, noise_db=1.2)["status"], "OK")
        a = db(np.ones_like(F))
        self.assertEqual(zl.polarity_flip_phase_audit(F, a, a, a + 6.0, a + 3.5, 80.0)["status"], "CAPTURE_MISMATCH")


class HalfCaptureNoteTests(unittest.TestCase):
    def test_half_captures_without_a_tune_say_what_they_need(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("Front L Normal", "Front R Normal", "System Sum"):
                (Path(tmp) / f"{name}.txt").write_text(
                    "".join(f"{a:.3f} 75.0\n" for a in F), encoding="utf-8")
            cap = zl.command(SimpleNamespace(dir=tmp, sum_noise="uncorrelated"))["captures"]
        self.assertEqual(cap["not_used"], ["Front L Normal.txt", "Front R Normal.txt"])
        self.assertEqual(len(cap["warnings"]), 1)
        self.assertIn("--afpx", cap["warnings"][0])


if __name__ == "__main__":
    unittest.main()
