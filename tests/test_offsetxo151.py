"""1.51: the offset-crossover search must be safe for mids other than one car's."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import tunelib  # noqa: E402
import zero_loopback as zl  # noqa: E402

F = np.geomspace(20.0, 20000.0, 900)


def db(h):
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))


def car(xo_hz, fs_hz=None, slope=24):
    """A car correctly crossed at xo_hz, with an optional 2nd-order mid roll-off at fs_hz."""
    sub = 80.0 + db(tunelib.crossover_H(F, "lp", "LR", slope, xo_hz))
    mid = 80.0 + db(tunelib.crossover_H(F, "hp", "LR", slope, xo_hz))
    if fs_hz:
        r = F / fs_hz
        mid = mid + db(-r ** 2 / (1.0 - r ** 2 + 1j * r / 0.9))
    return sub, mid


def audit(sub, mid, xo_hz, **kw):
    flat = np.full_like(F, 80.0)
    return zl.upfront_bass_audit(F, sub, mid, flat, flat, cur_sub_lp_hz=xo_hz, cur_mid_hp_hz=xo_hz, **kw)


class OffsetCrossoverSafety(unittest.TestCase):
    def test_small_mid_is_never_told_to_go_below_its_high_pass(self):
        for xo in (110.0, 120.0):
            res = audit(*car(xo, 95.0), xo)
            for entry in (res["recommended_offset_xo"], res["xo_search"]["best"]):
                if entry:
                    self.assertGreaterEqual(entry["mid_hp_hz"], xo)
            self.assertIn("--mid-fs-hz", res["xo_search"]["advice"])

    def test_known_fs_sets_the_floor(self):
        res = audit(*car(120.0, 95.0), 120.0, mid_fs_hz=95.0)
        self.assertGreaterEqual(res["xo_search"]["best"]["mid_hp_hz"], 1.15 * 95.0)
        low = audit(*car(80.0, 95.0), 80.0, mid_fs_hz=95.0)
        self.assertIn("MID_HP_BELOW_FS_FLOOR", low["flags"])
        self.assertIsNone(low["recommended_offset_xo"])

    def test_textbook_cars_keep_their_crossover_without_a_leak_warning(self):
        for slope in (12, 24, 48):
            for xo in (50.0, 60.0, 80.0, 100.0):
                for fs in (None, 40.0):
                    with self.subTest(xo=xo, slope=slope, fs=fs):
                        res = audit(*car(xo, slope=slope), xo, mid_fs_hz=fs,
                                    cur_sub_lp_slope=slope, cur_mid_hp_slope=slope)
                        self.assertNotIn("BOOT_SUB_HF_LEAK", res["flags"])
                        self.assertEqual(res["xo_search"]["verdict"], "keep_current", res["xo_search"])
                        self.assertEqual(res["recommended_offset_xo"]["mid_hp_hz"], xo)

    def test_a_real_leak_is_still_flagged(self):
        sub, mid = car(80.0)
        self.assertIn("BOOT_SUB_HF_LEAK", audit(sub + 4.0, mid, 80.0)["flags"])
        self.assertFalse(audit(sub, mid, 80.0)["isolation_goal_met"])  # still told, just not a warning
        self.assertNotIn("BOOT_SUB_HF_LEAK", audit(sub + 2.0, mid, 80.0)["flags"])

    def test_overlapped_filters_do_not_excuse_their_own_leak(self):
        for lp, hp, leak in ((120.0, 60.0, True), (100.0, 60.0, True), (2000.0, 80.0, True),
                             (90.0, 70.0, False), (80.0, 63.0, False), (80.0, 70.0, False)):
            with self.subTest(lp=lp, hp=hp):
                flat = np.full_like(F, 80.0)
                res = zl.upfront_bass_audit(F, car(lp)[0], car(hp)[1], flat, flat, cur_sub_lp_hz=lp, cur_mid_hp_hz=hp)
                self.assertEqual("BOOT_SUB_HF_LEAK" in res["flags"], leak, res["isolation_gate_db"])

    def test_edge_of_the_search_is_not_a_recommendation(self):
        sub, mid = car(80.0)
        res = audit(sub + 14.0 * (F > 90.0), mid, 80.0)
        self.assertEqual(res["xo_search"]["best"]["sub_lp_hz"], 50.0)
        self.assertEqual(res["xo_search"]["verdict"], "at_search_limit")
        self.assertIsNone(res["recommended_offset_xo"])
        self.assertIn("BOOT_SUB_HF_LEAK", res["flags"])

    def test_unknown_crossover_is_not_checked(self):
        res = audit(*car(80.0), 80.0, cur_xo_known=False)
        self.assertIsNone(res["recommended_offset_xo"])
        self.assertIsNone(res["isolation_pass"])
        self.assertEqual(res["status"], "NOT_CHECKED")
        self.assertEqual(res["xo_search"]["verdict"], "not_checked")
        self.assertIn("--afpx", res["xo_search"]["advice"])

    def test_command_line_passes_fs_and_does_not_guess_a_crossover(self):
        sub, mid = car(80.0)
        with tempfile.TemporaryDirectory() as tmp:
            for name, y in (("Subwoofer", sub), ("Front Midbass Mono", mid), ("Front Stage", np.full_like(F, 80.0))):
                (Path(tmp) / f"{name}.txt").write_text(
                    "".join(f"{a:.4f} {b:.3f}\n" for a, b in zip(F, y)), encoding="utf-8")
            out = Path(tmp) / "out.json"
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS / "pipeline.py"), "umik-audit", "--dir", tmp,
                 "--mid-fs-hz", "95", "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            up = json.loads(out.read_text(encoding="utf-8"))["sections"]["upfront_bass"]
        self.assertEqual(up["xo_search"]["mid_fs_hz"], 95.0)
        self.assertEqual(up["xo_search"]["verdict"], "not_checked")
        self.assertIsNone(up["cur_sub_lp_hz"])


if __name__ == "__main__":
    unittest.main()
