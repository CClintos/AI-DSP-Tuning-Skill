"""v1.51: the second look for a boost goes to a dip that can be filled, not to a cancellation."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "helix-rew-tuner" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import measure  # noqa: E402
import pipeline  # noqa: E402
import tunelib  # noqa: E402

F = measure.common_grid(20.0, 20000.0, 96)
TARGET = measure.load_target(SCRIPTS.parent / "assets" / "default_incar_target.txt", F)
NULL_HZ, DIP_HZ = 300.0, 2200.0


def files(folder, error, null):
    """Full system, then left, right and both: the null is only there when both play."""
    out = []
    for i, (name, spl) in enumerate((("System Sum", error + null), ("Left", error - 3.01),
                                     ("Right", error - 3.01), ("Both", error + null))):
        path = Path(folder) / (name + ".txt")
        noise = np.random.default_rng(70 + i).normal(0.0, 0.1, len(F))
        path.write_text("* Freq(Hz) SPL(dB)\n" + "".join(
            "%.4f %.3f\n" % r for r in zip(F, 80.0 + TARGET + spl + noise)), encoding="utf-8")
        out.append(str(path))
    return out


class SecondLookTests(unittest.TestCase):
    # The peaks hide the broad dip until they are cut, and the cancellation is deeper than the dip.
    ERROR = tunelib.cascade_db(F, [(120.0, 1.0, 8.0), (700.0, 3.0, 7.0), (8000.0, 1.0, 7.0), (DIP_HZ, 0.9, -5.0)])
    NULL = tunelib.cascade_db(F, [(NULL_HZ, 6.0, -13.0)])

    def test_the_bins_beside_a_cancellation_are_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            _full, *pair = files(tmp, self.ERROR, self.NULL)
            fillable = pipeline._fillable_bins(SimpleNamespace(cancel_check=[pair]), F)
        self.assertFalse(np.any(fillable[np.abs(np.log2(F / NULL_HZ)) < 1.0 / 6.0]))
        self.assertTrue(np.all(fillable[np.abs(np.log2(F / DIP_HZ)) < 1.0]))
        self.assertIs(False, pipeline._fillable_bins(SimpleNamespace(cancel_check=None), F))

    def test_a_real_dip_is_filled_and_the_cancellation_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            full, *pair = files(tmp, self.ERROR, self.NULL)
            r = pipeline.propose_cmd(pipeline.build_parser().parse_args(
                ["propose", "--measurement", full, "--target", "default", "--capture", "mmm", "--dsp-rate", "96000",
                 "--cancel-check", *pair]))
        bands = r["proposal"]["bands"]
        boosts = [b for b in bands if b["gain_db"] > 0.0]
        self.assertTrue([b for b in boosts if abs(np.log2(b["f_hz"] / DIP_HZ)) < 0.6], bands)
        self.assertFalse([b for b in boosts if abs(np.log2(b["f_hz"] / NULL_HZ)) < 0.5], bands)
        for hz in (120.0, 700.0, 8000.0):
            self.assertTrue([b for b in bands if b["gain_db"] < -3.0 and abs(np.log2(b["f_hz"] / hz)) < 0.4], bands)

    def test_the_fitters_pass_over_the_cancellation(self):
        f = measure.common_grid(40.0, 18000.0, 24)
        y = np.interp(np.log(f), np.log(F), self.ERROR + self.NULL)
        y = y - np.median(y[(f > 300.0) & (f < 3000.0)])
        fillable = np.abs(np.log2(f / NULL_HZ)) > 0.35
        kw = dict(n_bands_max=6, lens="resolution", fit_smoothed=True, local_cut_gate_db=1.0, boost_q_max=3.0,
                  cut_seed_retry=True)
        for look, found in ((False, False), (fillable, True)):
            one, _r = tunelib.fit_peq(f, y, (60.0, 16000.0), boost_retry=look, **kw)
            two, _r = tunelib.fit_peq_robust(f, [y, y + 0.2 * np.sin(np.log2(f) * 7)], (60.0, 16000.0),
                                             boost_retry=look, **kw)
            for bands in (one, two):
                boosts = [b for b in bands if b[2] > 0.0]
                self.assertEqual(found, any(abs(np.log2(b[0] / DIP_HZ)) < 0.5 for b in boosts), bands)
                self.assertFalse([b for b in boosts if abs(np.log2(b[0] / NULL_HZ)) < 0.35], bands)


if __name__ == "__main__":
    unittest.main()
