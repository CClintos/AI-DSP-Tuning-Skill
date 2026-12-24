"""Whole umik-audit runs on synthetic cars with known answers and the capture names in the guide."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import afpx
import pipeline
import tunelib
import zero_loopback as zl

F = np.geomspace(18.0, 21000.0, 700)
TARGET = np.interp(np.log10(F), np.log10(zl.f_grid()), zl._load_default_target(zl.f_grid())[0]) + 75.0
NORMAL = "Front Midbass + Subwoofer Mono Normal"
INVERTED = "Front Midbass + Subwoofer Mono Subwoofer Inverted"
FS = 96000


def _pw(h):
    return np.abs(h) ** 2


def _pair(a, b, sign, coherence=1.0):
    return _pw(a) + _pw(b) + 2.0 * sign * coherence * np.real(a * np.conj(b))


class Car:
    """bands: (high-pass, low-pass) of tweeters, [midranges,] midbasses and sub, one slope for all."""

    def __init__(self, xs=80, xf=2000, slope=24, sub_late_ms=0.0, xm=None):
        fronts = [(xf, None)] * 2 + ([(xm, xf)] * 2 if xm else []) + [(xs, xm or xf)] * 2
        self.bands, self.slope = fronts + [(None, xs)], slope
        self.delay = [1000] * len(self.bands)
        self.late = sub_late_ms

    def tune(self, path):
        known = 'HPi="31" LPi="30"' if self.slope == 24 else 'HPi="5" LPi="4"'
        flip = {0, 1, len(self.bands) - 1} if self.slope == 12 else set()
        body = ""
        for i, (band, delay) in enumerate(zip(self.bands, self.delay)):
            fil = "".join(f'<Fil T="{t}" F="{hz}" Q="0.7" G="-{self.slope}" dF="{hz}" FN="{t}" I="0"/>'
                          for t, hz in zip((16, 15), band) if hz)
            body += (f'<OC ON="{i}" CINV="{int(i in flip)}" {known}>{fil}<Vol T="15" L="1.0" i="0"/>'
                     f'<T PM="4" P="0" T="{delay}"/></OC>')
        afpx._encode_unchecked(f"<ATF>{body}</ATF>", str(path))
        return str(path)

    def driver(self, i):
        h = 10.0 ** (TARGET / 20.0) * np.exp(-2j * np.pi * F * self.delay[i] / FS)
        for kind, hz in zip(("hp", "lp"), self.bands[i]):
            if hz:
                h = h * tunelib.crossover_H(F, kind, "BW" if self.slope == 18 else "LR", self.slope, hz)
        return h

    def capture(self, folder, skip=(), only=None):
        """Every name in the guide's table that these checks read."""
        os.makedirs(folder, exist_ok=True)
        n = len(self.bands)
        tw, up, low = self.driver(0), self.driver(2), self.driver(n - 2)
        flip = -1.0 if self.slope == 12 else 1.0     # 12 dB/oct pairs need one driver inverted
        sub = 2.0 ** 0.5 * self.driver(n - 1) * np.exp(-2j * np.pi * F * self.late / 1000.0)
        # Left and right midbass play as one at the sub crossover and add as power higher up
        both = low * np.sqrt(2.0 + 2.0 / np.sqrt(1.0 + (F / 400.0) ** 2))
        half = _pair(tw, up, flip) + (_pw(low) if n > 5 else 0.0)
        caps = {"Ambient": np.zeros_like(F), "Subwoofer Mono": _pw(sub), "Front Midbass Mono": _pw(both),
                NORMAL: _pair(both, sub, flip), INVERTED: _pair(both, sub, -flip), "Front Stage": 2.0 * half,
                "System Sum": 2.0 * half + 2.0 * (_pair(low, sub / 2.0, flip) - _pw(low))}
        for s in "LR":
            caps.update({f"Front {s} Tweeter": _pw(tw), f"Front {s} Mid": _pw(up),
                         f"Front {s} Tweeter + Mid Normal": _pair(tw, up, flip),
                         f"Front {s} Tweeter + Mid Tweeter Inverted": _pair(tw, up, -flip)})
        for name, p in caps.items():
            if name in skip or (only and name not in only):
                continue
            db = 10.0 * np.log10(p + 10.0 ** 2.5)
            (Path(folder) / f"{name}.txt").write_text(
                "* Dated: Dec 22, 2026, 10:15:00 PM\n" + "".join(f"{a:.3f} {b:.3f}\n" for a, b in zip(F, db)),
                encoding="utf-8")
        return str(folder)


def audit(*argv):
    return zl.command(pipeline.build_parser().parse_args(["umik-audit", *map(str, argv)]))


class CarCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_car(self, car, *extra, skip=()):
        return audit("--dir", car.capture(self.dir / "new", skip), "--afpx", car.tune(self.dir / "new.afpx"),
                     "--dsp-rate", FS, "--sum-noise", "uncorrelated", *extra)


class QuadratureTests(CarCase):
    def test_18_db_slopes_are_not_blamed_on_the_mic(self):
        for xs, xf in ((60, 2000), (110, 3500)):
            with self.subTest(xs=xs, xf=xf):
                pairs = self.run_car(Car(xs, xf, 18))["sections"]["polarity_flip_phase"]
                self.assertEqual({k: v["status"] for k, v in pairs.items()},
                                 {"FL": "CANNOT_TELL", "FR": "CANNOT_TELL", "Sub_Mids": "CANNOT_TELL"})

    def test_24_db_slopes_still_get_an_answer(self):
        pairs = self.run_car(Car(80, 2000, 24))["sections"]["polarity_flip_phase"]
        self.assertTrue(all(v["within_60_deg_corridor"] for v in pairs.values()))


class ThreeWayTests(CarCase):
    def test_the_midrange_is_never_judged_as_the_driver_that_meets_the_sub(self):
        rep = self.run_car(Car(80, 3500, 24, xm=350), skip=("Front Midbass Mono",))
        self.assertNotIn("Sub_Mids", rep["sections"]["polarity_flip_phase"])
        self.assertNotIn("upfront_bass", rep["sections"])
        self.assertTrue(any("Front Midbass Mono.txt" in w for w in rep["captures"]["warnings"]))
        self.assertNotIn("--afpx", rep["sections"]["polarity_flip_phase"]["FL"]["advice"])

    def test_a_retune_is_not_predicted_without_the_midranges(self):
        car = Car(80, 3500, 24, xm=350)
        old, old_tune = car.capture(self.dir / "old"), car.tune(self.dir / "old.afpx")
        xml = afpx.decode(old_tune).replace('L="1.0"', 'L="0.6"', 2)      # both tweeters down
        afpx._encode_unchecked(xml, str(self.dir / "new.afpx"))
        rep = audit("--dir", car.capture(self.dir / "new"), "--afpx", self.dir / "new.afpx", "--retune-from", old, old_tune)
        check = rep["sections"]["prediction_check"]
        self.assertEqual(check["status"], "NOT_CHECKED")
        self.assertIn("3-way", check["advice"])

    def test_with_the_midbass_capture_the_sub_is_checked(self):
        s = self.run_car(Car(80, 3500, 24, xm=350, sub_late_ms=1.0))["sections"]
        self.assertTrue(s["polarity_flip_phase"]["Sub_Mids"]["within_60_deg_corridor"])
        self.assertEqual(s["upfront_bass"]["flags"], [])


class PhaseStepTests(CarCase):
    """The sub moved by a known delay between two sessions, each with its own tune."""

    def step(self, late_ms, step_ms, xs=80, slope=24, swap=False, skip_old=(), skip_new=(), names=None):
        car = Car(xs, 2000, slope, sub_late_ms=late_ms)
        old, old_tune = car.capture(self.dir / "old", skip_old), car.tune(self.dir / "old.afpx")
        car.delay[-1] += int(round(step_ms * FS / 1000.0))
        new, new_tune = car.capture(self.dir / "new", skip_new, names), car.tune(self.dir / "new.afpx")
        tunes = (old_tune, new_tune) if swap else (new_tune, old_tune)
        return audit("--dir", new, "--phase-before", old, "--afpx", tunes[0], "--phase-before-afpx", tunes[1],
                     "--dsp-rate", FS)["sections"]["sub_phase_step_verify"]

    def test_the_signed_phase_is_the_true_one(self):
        for xs, slope, late, move in ((60, 24, 5.0, -2.0), (80, 24, -4.0, 1.5), (110, 24, 3.0, -1.0),
                                      (80, 12, 4.0, -1.5), (110, 12, -3.0, 1.0), (80, 18, 3.0, 1.5)):
            with self.subTest(xs=xs, slope=slope, late=late, move=move):
                r = self.step(late, move, xs, slope, names=(NORMAL, INVERTED))
                car, hz = Car(xs, 2000, slope), r["fc_hz"]
                filters = car.driver(4) * np.conj(car.driver(2)) * (-1.0 if slope == 12 else 1.0)
                at = np.degrees(np.angle(filters[np.argmin(np.abs(F - hz))]))
                want = (at - 0.36 * hz * (late + move) + 180.0) % 360.0 - 180.0
                self.assertEqual(r["signed_phase"]["status"], "SIGN_RESOLVED")
                self.assertAlmostEqual(r["signed_phase"]["phase_now_deg"], want, delta=6.0)

    def test_the_advice_says_what_to_check_when_the_tunes_are_swapped(self):
        for swap, way in ((False, "earlier"), (True, "later")):
            with self.subTest(swap=swap):
                advice = self.step(5.0, -1.5, swap=swap)["signed_phase"]["advice"]
                self.assertIn(f"made the sub {way}", advice)
                self.assertIn("swapped", advice)

    def test_a_step_past_half_a_cycle_keeps_its_direction(self):
        signed = self.step(9.0, -8.0)["signed_phase"]
        self.assertLess(signed["step_deg_at_fc"], 0.0)
        self.assertIn("made the sub earlier", signed["advice"])

    def test_a_missing_capture_is_named_with_its_folder(self):
        for gone, kept in ((NORMAL, INVERTED), (INVERTED, NORMAL)):
            for skips, folder in (({"skip_old": (gone,)}, "old"), ({"skip_new": (gone,)}, "new")):
                with self.subTest(gone=gone, folder=folder):
                    setup = tempfile.TemporaryDirectory(dir=self.dir)
                    self.addCleanup(setup.cleanup)
                    home, self.dir = self.dir, Path(setup.name)
                    r = self.step(3.0, -1.5, **skips)
                    self.dir = home
                    self.assertEqual(r["status"], "NOT_RUN")
                    self.assertIn(f'"{folder}" has no "{gone}.txt"', r["advice"])
                    self.assertNotIn(f'"{kept}.txt"', r["advice"])

    def test_both_folders_short_are_both_named(self):
        r = self.step(3.0, -1.5, skip_old=(NORMAL,), skip_new=(INVERTED,))
        self.assertIn(f'"new" has no "{INVERTED}.txt"', r["advice"])
        self.assertIn(f'"old" has no "{NORMAL}.txt"', r["advice"])

    def test_a_step_check_that_cannot_run_says_so(self):
        car = Car()
        new, tune = car.capture(self.dir / "new"), car.tune(self.dir / "new.afpx")
        for argv in (("--phase-before", new), ("--dir", new, "--phase-before-afpx", tune)):
            self.assertEqual(audit(*argv)["sections"]["sub_phase_step_verify"]["status"], "NOT_RUN")
        with self.assertRaisesRegex(ValueError, "same folder"):
            audit("--dir", new, "--phase-before", new)

    def test_a_folder_with_both_kinds_of_pair_uses_the_kind_both_have(self):
        stereo = {NORMAL: "Front Midbass + Subwoofer Normal", INVERTED: "Front Midbass + Subwoofer Subwoofer Inverted"}
        car = Car(sub_late_ms=4.0)
        old, new = Path(car.capture(self.dir / "old")), self.dir / "new"
        car.delay[-1] -= 192
        car.capture(new)
        for mono, name in stereo.items():
            (old / f"{mono}.txt").replace(old / f"{name}.txt")
            (new / f"{name}.txt").write_bytes((new / f"{mono}.txt").read_bytes())
        r = audit("--dir", new, "--phase-before", old)["sections"]["sub_phase_step_verify"]
        self.assertEqual(r["status"], "PASS_SIGN_CONFIRMED")


class HealthyCarTests(CarCase):
    def test_a_healthy_car_collects_no_warnings(self):
        for xs, xf, slope in ((60, 2000, 24), (110, 3500, 24), (80, 2000, 12), (80, 3500, 12), (80, 2000, 18)):
            with self.subTest(xs=xs, xf=xf, slope=slope):
                s = self.run_car(Car(xs, xf, slope))["sections"]
                self.assertEqual(s["stage_height"]["flags"], [])
                self.assertEqual(s["upfront_bass"]["flags"], [])
                self.assertEqual((s["duplex_lr"]["status"], s["solo_levels"]["status"]), ("OK", "OK"))
                self.assertEqual({v["decision"] for v in s["acoustic_xo"].values()}, {"keep_current"})

    def test_a_loud_door_mid_is_still_flagged_on_shallow_slopes(self):
        car = Car(80, 2000, 12)
        new = Path(car.capture(self.dir / "new"))
        hot = new / "Front L Mid.txt"
        rows = [x.split() for x in hot.read_text(encoding="utf-8").splitlines()[1:]]
        hot.write_text("".join(f"{a} {float(b) + 2.0:.3f}\n" for a, b in rows), encoding="utf-8")
        s = audit("--dir", new, "--afpx", car.tune(self.dir / "new.afpx"))["sections"]
        self.assertEqual(s["stage_height"]["flags"], ["VERTICAL_STAGE_PULL_TO_DOORS_FL"])


class SameNoiseTests(CarCase):
    def test_a_stereo_sub_solo_does_not_hide_a_cancelling_sub(self):
        car = Car(sub_late_ms=6.0)
        new = Path(car.capture(self.dir / "new"))
        rows = [x.split() for x in (new / "Subwoofer Mono.txt").read_text(encoding="utf-8").splitlines()[1:]]
        (new / "Subwoofer.txt").write_text("".join(f"{a} {float(b) - 3.0:.3f}\n" for a, b in rows), encoding="utf-8")
        s = audit("--dir", new, "--afpx", car.tune(self.dir / "new.afpx"))["sections"]
        self.assertIn("REAR_PULL_NODE_RISK", s["upfront_bass"]["flags"])

    def test_a_mono_pair_without_mono_solos_names_the_files_to_add(self):
        car = Car()
        new = Path(car.capture(self.dir / "new", skip=("Front Midbass Mono",)))
        s = audit("--dir", new, "--afpx", car.tune(self.dir / "new.afpx"))["sections"]
        r = s["polarity_flip_phase"]["Sub_Mids"]
        self.assertEqual(r["status"], "CAPTURE_MISMATCH")
        self.assertIn('"Front Midbass Mono.txt"', r["advice"])
        self.assertNotIn("Subwoofer Mono.txt", r["advice"])

    def test_an_ambient_from_another_folder_is_named(self):
        car = Car()
        car.capture(self.dir / "other car", only=("Ambient",))
        new = car.capture(self.dir / "new", skip=("Ambient",))
        self.assertIn('"other car"', audit("--dir", new)["inputs"]["ambient"]["source"])
        car.capture(new, only=("Ambient",))
        self.assertEqual(audit("--dir", new)["inputs"]["ambient"]["source"], "Ambient.txt in this folder")


if __name__ == "__main__":
    unittest.main()
