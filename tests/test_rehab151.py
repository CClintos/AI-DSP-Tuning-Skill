"""--rehab must compare each driver with its own crossed-over share of the target."""
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix-rew-tuner" / "scripts"))

import afpx
import tunelib
import zero_loopback as zl

F = zl.f_grid()
NAMES = ("Front L Tweeter", "Front R Tweeter", "Front L Mid", "Front R Mid", "Subwoofer")


def _channel(hp, lp, slope, known):
    fils = ""
    if hp:
        fils += f'<Fil T="16" F="{hp:.2f}" Q="0.7" G="-{slope}" dF="{hp}" FN="1" I="0" FilBy="0"/>'
    if lp:
        fils += f'<Fil T="15" F="{lp:.2f}" Q="0.7" G="-{slope}" dF="{lp}" FN="2" I="0" FilBy="0"/>'
    codes = 'HPi="31" LPi="30"' if known else 'HPi="5" LPi="4"'
    return (f'<OC ON="1" CINV="0" {codes}>{fils}<Vol T="15" L="1.0" i="0"/><T PM="1" P="0" T="0"/></OC>')


def rehab(xf, xs, slope=24, family="LR", known=True, bumps=None, fc_hz=None, mid_lp=None):
    """Rehab bands for a car whose drivers sit exactly on target, plus optional bumps."""
    layout = [(xf, None), (xf, None), (xs, mid_lp or xf), (xs, mid_lp or xf), (20, xs)]
    target, _used = zl._load_default_target(F, None)
    with tempfile.TemporaryDirectory() as tmp:
        tune = Path(tmp) / "tune.afpx"
        afpx._encode_unchecked("<ATF>" + "".join(_channel(h, l, slope, known) for h, l in layout) + "</ATF>", str(tune))

        def save(name, db):
            (Path(tmp) / f"{name}.txt").write_text(
                "* REW\n" + "".join(f"{a:.4f} {b:.3f} 0.0\n" for a, b in zip(F, db)), encoding="utf-8")

        save("Ambient", np.full_like(F, 20.0))
        for i, (name, (hp, lp)) in enumerate(zip(NAMES, layout)):
            H = np.ones_like(F, dtype=complex)
            for kind, hz in (("hp", hp), ("lp", lp)):
                if hz:
                    H *= tunelib.crossover_H(F, kind, family, slope, hz)
            for f0, q, g in (bumps or {}).get(i, ()):
                H *= tunelib.peaking_H(F, f0, q, g)
            level = target - np.median(target) + 75.0 + 20.0 * np.log10(np.maximum(np.abs(H), 1e-12))
            save(name, 10.0 * np.log10(10 ** (level / 10) + 10 ** 2.0))
        report = zl.command(types.SimpleNamespace(afpx=str(tune), dir=tmp, rehab=True, fc_hz=float(fc_hz or xf)))
    return report["sections"]["clean_slate_rehab"]


class RehabCrossoverTest(unittest.TestCase):
    def test_a_car_already_on_target_gets_no_bands(self):
        for xf, xs in ((2000, 80), (3500, 100)):
            res = rehab(xf, xs)
            self.assertEqual(len(res), 5)
            for name, r in res.items():
                self.assertEqual((r["status"], r["peqs"]), ("OK", []), (xf, xs, name))

    def test_passband_follows_the_tune_not_the_fc_argument(self):
        res = rehab(3500, 80, fc_hz=2000, mid_lp=300)
        self.assertEqual(res["ch0_tweeter"]["passband_hz"][0], 3500.0)
        self.assertEqual(res["ch2_midbass/mid"]["passband_hz"], [95.0, 270.0])
        for name, r in res.items():
            self.assertEqual(r["peqs"], [], name)

    def test_a_real_peak_is_still_cut(self):
        res = rehab(2000, 80, bumps={2: [(500.0, 2.0, 6.0)]})
        bands = res["ch2_midbass/mid"]["peqs"]
        self.assertTrue(any(b["g_db"] < -2 and 400 < b["f_hz"] < 630 for b in bands), bands)
        self.assertEqual(res["ch3_midbass/mid"]["peqs"], [])

    def test_an_unconfirmed_crossover_type_is_not_guessed(self):
        res = rehab(2000, 80, family="BW", known=False)
        for name, r in res.items():
            self.assertEqual(r["peqs"], [], name)
            self.assertIn("not checked", r["notes"][0])
        self.assertEqual(res["ch2_midbass/mid"]["passband_hz"], [160.0, 1000.0])
        res = rehab(2000, 80, slope=12, known=False)
        self.assertEqual(res["ch4_sub"]["status"], "NOT_CHECKED")
        for name, r in res.items():
            self.assertEqual(r["peqs"], [], name)

    def test_a_boost_beside_the_crossover_carries_a_warning(self):
        res = rehab(2000, 80, bumps={2: [(1600.0, 2.5, -6.0)], 3: [(500.0, 2.0, -6.0)]})
        near, far = res["ch2_midbass/mid"], res["ch3_midbass/mid"]
        self.assertTrue(any(b["g_db"] > 0 and b["f_hz"] > 1420 for b in near["peqs"]), near["peqs"])
        self.assertIn("close to the crossover", near["notes"][-1])
        self.assertTrue(any(b["g_db"] > 0 for b in far["peqs"]), far["peqs"])
        self.assertNotIn("notes", far)


if __name__ == "__main__":
    unittest.main()
