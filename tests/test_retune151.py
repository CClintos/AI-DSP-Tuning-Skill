"""Tests for v1.51.0 umik-audit --retune-from: did a whole multi-channel retune land as predicted?"""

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

import tunelib
import zero_loopback as zl

F = zl.f_grid()
ROLES = ("fl_tw", "fr_tw", "fl_mid", "fr_mid", "sub")
FILES = {"fl_tw": "Front Left Tweeter", "fr_tw": "Front Right Tweeter", "fl_mid": "Front Left Midbass",
         "fr_mid": "Front Right Midbass", "sub": "Subwoofer"}
# Three channels on two sides, plus a different kind of change on each
RETUNE = {"fl_mid": [(250.0, 1.5, -6.0), (900.0, 2.0, 5.0)], "fr_mid": [(400.0, 1.5, -6.0), (150.0, 2.0, -5.0)],
          "fr_tw": [(6000.0, 1.5, -6.0)]}


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-12))


def _mag(bands=None):
    """{role: |H|^2} of crossover and EQ, as _tune_mag2 returns it."""
    def xo(kind, fc):
        return np.abs(tunelib.crossover_H(F, kind, "LR", 24, fc)) ** 2
    out = {"fl_tw": xo("hp", 2000), "fr_tw": xo("hp", 2000), "sub": xo("lp", 80),
           "fl_mid": xo("hp", 80) * xo("lp", 2000), "fr_mid": xo("hp", 80) * xo("lp", 2000)}
    for role, peqs in (bands or {}).items():
        for f0, q, g in peqs:
            out[role] = out[role] * np.abs(tunelib.peaking_H(F, f0, q, g, fs=96000.0)) ** 2
    return out


def _capture(mag, seed, knob_db=0.0):
    """System Sum with ripple of the car and a little repeat noise."""
    car = 3.0 * np.sin(5.0 * np.log(F))
    noise = np.random.default_rng(seed).normal(0.0, 0.4, len(F))
    return _db(sum(mag.values()) * 1e7) + car + noise + knob_db


def _write(path, vals):
    Path(path).write_text("* Measurement data\n" + "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, vals)),
                          encoding="utf-8")


class RetuneTests(unittest.TestCase):
    stray = ()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old, self.new = Path(tmp.name, "old"), Path(tmp.name, "new")
        self.old.mkdir()
        self.new.mkdir()
        self.mags = {"old.afpx": _mag(), "new.afpx": _mag(RETUNE)}
        self.chans = {k: {r: {"index": i, "delay_samples": 0} for i, r in enumerate(ROLES)} for k in self.mags}
        car = 3.0 * np.sin(5.0 * np.log(F))
        for role, name in FILES.items():
            _write(self.old / f"{name}.txt", _db(self.mags["old.afpx"][role] * 1e7) + car)
        _write(self.old / "System Sum.txt", _capture(self.mags["old.afpx"], 1))

    def run_section(self, after, **kw):
        def load(path):
            if not path:
                return None
            f, d = zl._load_rew_txt(path)
            return np.interp(np.log10(F), np.log10(f), d)
        args = SimpleNamespace(**{"retune_from": [str(self.old), "old.afpx"], "dir": str(self.new),
                                  "afpx": "new.afpx", "solos": None, **kw})
        with mock.patch.object(zl, "_tune_mag2", lambda g, p, fs: (self.mags[p], self.chans[p])), \
                mock.patch.object(zl, "_unmodelled_channel_changes", lambda *a: self.stray):
            return zl._retune_section(args, F, 96000.0, load, after, None)

    def test_three_channel_retune_reads_landed_at_another_volume(self):
        r = self.run_section(_capture(self.mags["new.afpx"], 2, knob_db=-4.0))
        self.assertEqual(r["status"], "LANDED")
        self.assertLess(r["rms_error_db"], 0.5)
        self.assertGreater(r["rms_if_nothing_loaded_db"], 1.0)
        self.assertAlmostEqual(r["volume_change_removed_db"], -4.0, delta=0.3)

    def test_old_tune_still_playing_reads_not_loaded(self):
        r = self.run_section(_capture(self.mags["old.afpx"], 3, knob_db=2.0))
        self.assertEqual(r["status"], "NOT_LOADED")
        self.assertIn("Do not change any EQ", r["advice"])

    def test_small_change_or_a_third_tune_cannot_be_told(self):
        self.mags["new.afpx"] = _mag({"fl_mid": [(500.0, 3.0, -1.0)]})
        self.assertEqual(self.run_section(_capture(self.mags["new.afpx"], 4))["status"], "CANNOT_TELL")
        self.mags["new.afpx"] = _mag(RETUNE)
        other = _mag({"fl_mid": [(700.0, 1.0, -12.0)], "fr_mid": [(700.0, 1.0, -12.0)], "sub": [(50.0, 1.0, 10.0)]})
        self.assertEqual(self.run_section(_capture(other, 5))["status"], "CANNOT_TELL")

    def test_part_of_the_retune_missing_is_neither_landed_nor_not_loaded(self):
        big = {**RETUNE, "fl_tw": [(6000.0, 0.7, -6.0)], "fr_tw": [(6000.0, 0.7, -6.0)], "sub": [(50.0, 1.0, -6.0)]}
        self.mags["new.afpx"] = _mag(big)
        self.assertEqual(self.run_section(_capture(_mag(big), 6))["status"], "LANDED")
        r = self.run_section(_capture(_mag({k: v for k, v in big.items() if k != "sub"}), 6))
        self.assertEqual((r["status"], r["ranges_that_disagree"]), ("CANNOT_TELL", ["bass_30_120"]))
        self.mags["new.afpx"] = _mag(RETUNE)
        r = self.run_section(_capture(_mag({k: v for k, v in RETUNE.items() if k != "fl_mid"}), 7))
        self.assertEqual((r["status"], r["ranges_that_disagree"]), ("CANNOT_TELL", ["top_3000_16000"]))

    def test_missing_evidence_is_not_checked(self):
        self.assertEqual(self.run_section(None)["status"], "NOT_CHECKED")
        # the mono solo of the polarity guide is not the one this check reads: name the file it needs
        (self.old / "Subwoofer.txt").rename(self.old / "Subwoofer Mono.txt")
        r = self.run_section(_capture(self.mags["new.afpx"], 2))
        self.assertEqual(r["status"], "NOT_CHECKED")
        self.assertIn('Subwoofer.txt (the sub alone, with the same noise as System Sum; "Subwoofer Mono" is not '
                      'used here)', r["advice"])

    def test_changes_it_cannot_predict_are_listed(self):
        self.chans["new.afpx"]["sub"] = {"index": 4, "delay_samples": 90}
        after = _capture(self.mags["new.afpx"], 2)
        self.assertEqual(self.run_section(after)["not_modelled"], ["sub: delay_samples"])
        self.stray = ["ch7"]
        self.assertEqual(self.run_section(after)["status"], "CANNOT_TELL")

    def test_second_sub_is_covered_but_another_channel_is_not(self):
        def chs(sub_gain, extra_gain, twin_gain):
            return [{"index": 0, "peqs": [(50.0, 1.0, sub_gain)]}, {"index": 1, "peqs": [(50.0, 1.0, twin_gain)]},
                    {"index": 2, "peqs": [(900.0, 1.0, extra_gain)]}]
        chan = {"sub": {"index": 0}}
        for new, want in ((chs(-3.0, 0.0, -3.0), []), (chs(-3.0, 0.0, -1.0), ["ch1"]), (chs(0.0, 2.0, 0.0), ["ch2"])):
            tunes = {"old": chs(0.0, 0.0, 0.0), "new": new}
            with mock.patch.object(zl.afpx, "decode", lambda p: p), \
                    mock.patch.object(zl.afpx, "read_output_levels", lambda x: {}), \
                    mock.patch.object(zl.afpx, "channels", lambda x: tunes[x]):
                self.assertEqual(zl._unmodelled_channel_changes("old", "new", chan, chan), want)

    def test_bands_in_the_noise_are_skipped(self):
        b, a = _capture(self.mags["old.afpx"], 1), _capture(self.mags["new.afpx"], 2)
        change = _db(sum(self.mags["new.afpx"].values())) - _db(sum(self.mags["old.afpx"].values()))
        r = zl.prediction_check(F, b, a, change, np.where(F < 45.0, 90.0, 20.0))
        self.assertEqual(r["bands_skipped_near_noise_hz"], [31, 39])
        self.assertEqual(zl.prediction_check(F, b, a, change, b)["status"], "NOT_CHECKED")

    def test_same_folder_is_refused_and_command_reports_the_section(self):
        with self.assertRaises(ValueError):
            self.run_section(None, dir=str(self.old))
        r = zl.command(SimpleNamespace(retune_from=[str(self.old), "old.afpx"], dir=str(self.new)))
        self.assertEqual(r["sections"]["prediction_check"]["status"], "NOT_CHECKED")


if __name__ == "__main__":
    unittest.main()
