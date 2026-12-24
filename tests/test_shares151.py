"""Tests for v1.51.0 driver shares: noise in a solo must not be taken for the driver."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import session_checks as sc
import tunelib
import zero_loopback as zl

F = zl.f_grid()
AT_160 = int(np.argmin(np.abs(F - 160.0)))


def pw(db):
    return 10.0 ** (np.asarray(db, dtype=float) / 10.0)


def db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def bell(hz, gain, octaves=0.3):
    return gain * np.exp(-0.5 * (np.log2(F / hz) / octaves) ** 2)


def drivers():
    """|H|^2 of a tweeter and a mid crossed at 2 kHz."""
    return {"fr_tw": np.abs(tunelib.crossover_H(F, "hp", "LR", 24, 2000.0)) ** 2,
            "fr_mid": np.abs(tunelib.crossover_H(F, "lp", "LR", 24, 2000.0)) ** 2}


class DriverShareTests(unittest.TestCase):
    MEMBERS = ("fr_tw", "fr_mid")

    def setUp(self):
        self.mag = drivers()
        self.amb = np.full(len(F), 42.0)
        noise = pw(41.0)
        # The tweeter solo is only noise at 160 Hz; the mid dips to the noise there.
        self.solos = {"fr_tw": db(self.mag["fr_tw"] * pw(75.0) + noise),
                      "fr_mid": db(self.mag["fr_mid"] * pw(75.0 + bell(160.0, -45.0, 0.1)) + noise)}
        self.mag_to = {"fr_tw": self.mag["fr_tw"] * pw(-3.0),
                       "fr_mid": self.mag["fr_mid"] * pw(bell(160.0, 4.0))}

    def assert_mid_change(self, power):
        change = zl._retune_db(power, self.mag, self.mag_to, self.MEMBERS)
        self.assertAlmostEqual(change[AT_160], 4.0, delta=0.5)
        self.assertAlmostEqual(change[int(np.argmin(np.abs(F - 8000.0)))], -3.0, delta=0.1)

    def test_mid_that_dips_to_the_noise_still_owns_its_band(self):
        off = {"fr_tw": 5.9}
        self.assert_mid_change(zl._role_power(self.solos, self.amb, off, self.mag))
        self.assert_mid_change(zl._role_power(self.solos, None, off, self.mag))

    def test_noise_comes_off_before_the_level_correction(self):
        p = zl._role_power({"fr_tw": self.amb + 0.0}, self.amb, {"fr_tw": 6.0})["fr_tw"]
        self.assertAlmostEqual(float(db(p)[AT_160]), 42.0 - 10.0 + 6.0, delta=0.01)

    def test_folder_shares_use_the_tune_of_that_session(self):
        curves = {"Front R Tweeter": self.solos["fr_tw"], "Front R Mid": self.solos["fr_mid"], "Ambient": self.amb}

        def load(path):
            return None if not path else np.interp(np.log10(F), *(
                lambda a: (np.log10(a[0]), a[1]))(zl._load_rew_txt(path)))
        with tempfile.TemporaryDirectory() as tmp:
            for name, v in curves.items():
                (Path(tmp) / f"{name}.txt").write_text(
                    "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, v)), encoding="utf-8")
            self.assert_mid_change(zl._folder_power(tmp, load, self.mag))

    def test_healthy_solos_keep_their_shares(self):
        loud = {k: db(m * pw(80.0)) for k, m in self.mag.items()}
        p = zl._role_power(loud, np.full(len(F), 30.0), None, self.mag)
        band = (F >= 1000.0) & (F <= 4000.0)
        for k in loud:
            self.assertLess(np.max(np.abs(db(p[k]) - loud[k])[band]), 0.05)


class NoisySoloTests(unittest.TestCase):
    """Loud low-frequency cabin noise during the tweeter solo, a quiet moment for the pair."""

    def setUp(self):
        self.mag = drivers()
        self.tw = db(self.mag["fr_tw"] * pw(40.0) + pw(55.0) / (1.0 + (F / 60.0) ** 4))
        self.mid = db(self.mag["fr_mid"] * pw(np.where(F < 60.0, 15.0, 40.0)))
        self.pair = db(self.mag["fr_tw"] * pw(40.0) + self.mag["fr_mid"] * pw(np.where(F < 60.0, 15.0, 40.0)))
        self.masks = tuple(zl._passband(self.mag, k) for k in ("fr_tw", "fr_mid"))

    def test_passband_stops_noise_reading_as_a_shape_mismatch(self):
        plain = sc.solo_level_offsets(F, self.tw, self.mid, self.pair)
        self.assertEqual(plain[0]["status"], "UNEXPLAINED_MISMATCH")
        quiet_ambient = np.full(len(F), 10.0)
        for amb in (None, quiet_ambient):
            for shift, status in ((0.0, "OK"), (-5.6, "LEVEL_SHIFT")):
                r = sc.solo_level_offsets(F, self.tw + shift, self.mid, self.pair, ambient_db=amb, passband=self.masks)
                self.assertEqual([x["status"] for x in r], [status, "OK"])
                self.assertAlmostEqual(r[0]["offset_db"], -shift, delta=0.5)

    def test_a_real_mismatch_in_the_passband_is_still_held(self):
        tilt = 9.0 * np.log2(F / 6000.0)
        r = sc.solo_level_offsets(F, self.tw + tilt, self.mid, self.pair, passband=self.masks)
        self.assertEqual(r[0]["status"], "UNEXPLAINED_MISMATCH")
        self.assertEqual(r[0]["apply_db"], 0.0)

    def test_a_driver_with_no_usable_bins_is_not_checked(self):
        none = np.zeros(len(F), dtype=bool)
        r = sc.solo_level_offsets(F, self.tw, self.mid, self.pair, passband=(none, None))
        self.assertEqual(r[0]["status"], "NOT_CHECKED")

    def test_command_uses_the_tune_and_otherwise_asks_for_it(self):
        curves = {"Front R Tweeter": self.tw, "Front R Mid": self.mid, "Front R Tweeter + Mid Normal": self.pair}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "a" / "caps"
            folder.mkdir(parents=True)
            for name, v in curves.items():
                (folder / f"{name}.txt").write_text(
                    "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, v)), encoding="utf-8")
            r = zl.command(SimpleNamespace(dir=str(folder)))["sections"]["solo_levels"]
            self.assertEqual(r["status"], "HOLD")
            self.assertIn("--afpx", r["advice"])
            self.assertIn("Ambient.txt", r["advice"])
            chs = [{"index": 0, "inferred_role": "other", "peqs": []}]
            with mock.patch.object(zl.afpx, "decode", return_value=""), \
                    mock.patch.object(zl.afpx, "channels", return_value=chs), \
                    mock.patch.object(zl.afpx, "read_output_levels", return_value={}), \
                    mock.patch.object(zl, "_resolve_channel_roles", return_value=dict.fromkeys(zl._ALL_ROLES)), \
                    mock.patch.object(zl, "_tune_mag2", return_value=(self.mag, {})):
                r = zl.command(SimpleNamespace(dir=str(folder), afpx="x.afpx"))["sections"]["solo_levels"]
            self.assertEqual(r["status"], "OK")

    def solo_levels(self, curves, mag=None):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "a" / "caps"
            folder.mkdir(parents=True)
            for name, v in curves.items():
                (folder / f"{name}.txt").write_text(
                    "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, v)), encoding="utf-8")
            if mag is None:
                return zl.command(SimpleNamespace(dir=str(folder)))["sections"]["solo_levels"]
            chs = [{"index": 0, "inferred_role": "other", "peqs": []}]
            with mock.patch.object(zl.afpx, "decode", return_value=""), \
                    mock.patch.object(zl.afpx, "channels", return_value=chs), \
                    mock.patch.object(zl.afpx, "read_output_levels", return_value={}), \
                    mock.patch.object(zl, "_resolve_channel_roles", return_value=dict.fromkeys(zl._ALL_ROLES)), \
                    mock.patch.object(zl, "_tune_mag2", return_value=(mag, {})):
                return zl.command(SimpleNamespace(dir=str(folder), afpx="x.afpx"))["sections"]["solo_levels"]

    def test_a_quiet_ambient_still_asks_for_the_tune_before_a_re_measure(self):
        r = self.solo_levels({"Front R Tweeter": self.tw, "Front R Mid": self.mid,
                              "Front R Tweeter + Mid Normal": self.pair, "Ambient": np.zeros(len(F))})
        self.assertEqual(r["status"], "HOLD")
        self.assertIn("Do not re-measure yet", r["advice"])
        self.assertIn("--afpx", r["advice"])
        self.assertNotIn("Ambient.txt", r["advice"])

    def test_nothing_compared_is_not_reported_as_agreement(self):
        flat = np.full(len(F), 60.0)
        curves = {"Front R Tweeter": flat, "Front R Mid": flat, "Front R Tweeter + Mid Normal": flat + 3.0}
        for mag in (None, self.mag):
            r = self.solo_levels(curves, mag)
            self.assertEqual(r["status"], "NOT_CHECKED")
            self.assertIn("fr_tw", r["advice"])

    def test_a_real_mismatch_with_the_tune_still_asks_for_a_re_measure(self):
        r = self.solo_levels({"Front R Tweeter": self.tw + 9.0 * np.log2(F / 6000.0), "Front R Mid": self.mid,
                              "Front R Tweeter + Mid Normal": self.pair}, self.mag)
        self.assertEqual(r["status"], "HOLD")
        self.assertTrue(r["advice"].startswith("Re-measure fr_tw"))


if __name__ == "__main__":
    unittest.main()
