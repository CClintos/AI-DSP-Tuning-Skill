"""EQ health judges ripple on the measured driver when its solo is there (v1.51)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import tunelib
import zero_loopback as zl

F = zl.f_grid()
FLAT = np.zeros_like(F)
CUT = [(630.0, 4.0, -10.0)]


def _db(*peqs):
    return sum(20.0 * np.log10(np.abs(tunelib.peaking_H(F, *p, fs=96000.0))) for p in peqs)


class EqHealthMeasuredTests(unittest.TestCase):
    def audit(self, driver_db, peqs=CUT, band=(100.0, 2000.0), **kw):
        """`driver_db` is the driver before EQ; the solo is taken with the EQ running."""
        return zl.eq_health_audit(peqs, freqs=F, measured_db=70.0 + driver_db + _db(*peqs),
                                  target_db=FLAT, passband_hz=band, **kw)

    def test_the_exact_inverse_of_a_driver_peak_is_ok(self):
        r = self.audit(_db((630.0, 4.0, 10.0)))
        self.assertEqual(r["status"], "OK")
        self.assertEqual(r["flags"], ["INFO_LARGE_CORRECTION"])
        self.assertLess(r["measured_ripple"]["with_eq"]["pv_3cam_db"], 0.1)
        self.assertIn("improved from", r["ripple_note"])

    def test_the_same_eq_on_a_flat_driver_still_fails(self):
        r = self.audit(FLAT)
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("FAIL_PV_3CAM", r["flags"])
        self.assertIn("rougher", r["ripple_note"])

    def test_eq_at_the_wrong_frequency_still_fails(self):
        self.assertEqual(self.audit(_db((1100.0, 4.0, 10.0)))["status"], "FAIL")

    def test_without_a_solo_the_ripple_is_a_warning_and_says_so(self):
        r = zl.eq_health_audit(CUT)
        self.assertEqual(r["status"], "WARN")
        self.assertIn("not judged against the driver", r["ripple_note"])

    def test_a_solo_in_the_noise_is_not_evidence(self):
        peak = _db((630.0, 4.0, 10.0))
        r = self.audit(peak, ambient_db=FLAT + 65.0)
        self.assertEqual(r["status"], "WARN")
        self.assertIn("noise floor", r["ripple_note"])

    def test_strong_eq_outside_the_judged_band_is_never_cleared(self):
        extra = (5000.0, 2.5, -9.0)
        r = self.audit(_db((630.0, 4.0, 10.0)), peqs=CUT + [extra], band=(100.0, 1600.0))
        self.assertEqual(r["status"], "WARN")
        self.assertIn("outside that band", r["ripple_note"])

    def test_other_checks_are_not_excused_by_a_good_result(self):
        pair = [(700.0, 3.0, -8.0), (900.0, 3.0, 5.0)]
        r = self.audit(-_db(*pair), peqs=pair)
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("PING_PONG_PAIRS", r["flags"])

    def test_a_big_boost_into_a_dip_is_never_cleared(self):
        for boost in ((800.0, 2.0, 10.0), (3000.0, 2.0, 8.0)):
            r = self.audit(-_db(boost), peqs=[boost], band=(300.0, 9000.0))
            self.assertEqual(r["measured_ripple"]["verdict"], "smoother")
            self.assertEqual(r["status"], "WARN")
            self.assertNotIn("INFO_LARGE_CORRECTION", r["flags"])
            self.assertIn("headroom", r["ripple_note"])

    def test_missing_values_in_the_solo_are_not_judged(self):
        holes = FLAT.copy()
        holes[::7] = np.nan
        r = self.audit(_db((630.0, 4.0, 10.0)) + holes)
        self.assertEqual(r["status"], "WARN")
        self.assertIn("missing values", r["ripple_note"])

    def run_command(self, driver_db):
        ch = {"index": 0, "inferred_role": "midbass/mid", "peqs": CUT, "shelves": [], "all_passes": [],
              "hp_hz": 80.0, "lp_hz": 2500.0, "hp_slope_db_oct": 24, "lp_slope_db_oct": 24}
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "flat_target.txt"
            for path, vals in ((target, FLAT), (Path(tmp) / "Front Left Midbass.txt", 70.0 + driver_db + _db(*CUT))):
                path.write_text("\n".join(f"{f:.4f} {v:.4f}" for f, v in zip(F, vals)), encoding="utf-8")
            with mock.patch.object(zl.afpx, "decode", return_value=""), \
                    mock.patch.object(zl.afpx, "channels", return_value=[ch]), \
                    mock.patch.object(zl.afpx, "read_output_levels", return_value={}):
                rep = zl.command(SimpleNamespace(afpx="x.afpx", dir=tmp, target=str(target)))
        return rep["sections"]["eq_health"]["ch0_midbass/mid"]

    def test_umik_audit_uses_the_solo_in_the_folder(self):
        self.assertEqual(self.run_command(_db((630.0, 4.0, 10.0)))["status"], "OK")
        self.assertEqual(self.run_command(FLAT)["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
