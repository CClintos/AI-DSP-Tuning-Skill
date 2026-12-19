"""Unit tests for v1.46.0 psychoacoustic screens, rear-fill glare/delay zones,
boost-Q audit, and linked low-shelf PEQ fallback."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helix-rew-tuner" / "scripts"))
import afpx
import binaural
import hardware_inspect
import measure
import pipeline
import rear_fill
import tunelib


class Psychoacoustic146Tests(unittest.TestCase):
    def test_better_ear_boost_screen_blocks_comb_and_allows_consistent(self):
        freqs = np.geomspace(40.0, 12000.0, 600)
        # 750 Hz diverges by ~6 dB across ear/position traces (comb filtering);
        # 120 Hz sits consistently dipped across all traces.
        dip_120 = tunelib.peaking_db(freqs, 120.0, 2.5, -5.0)
        comb_a = tunelib.peaking_db(freqs, 750.0, 3.0, -3.5)
        comb_b = tunelib.peaking_db(freqs, 750.0, 3.0, +3.0)
        pos_c = dip_120 + tunelib.peaking_db(freqs, 750.0, 3.0, -2.5)
        pos_l = dip_120 + comb_a
        pos_r = dip_120 + comb_b

        rows, summary = tunelib.better_ear_boost_screen(
            freqs,
            [pos_c, pos_l, pos_r],
            [(750.0, 3.0, 1.5), (120.0, 2.8, 2.0), (1000.0, 4.0, -2.0), (450.0, 2.0, 0.5)],
        )
        verdicts = {r["f_hz"]: r["verdict"] for r in rows}
        self.assertEqual(verdicts[750.0], "BLOCK")
        self.assertGreater(rows[0]["span_db"], 4.0)
        self.assertEqual(verdicts[120.0], "N/A")   # below 250 Hz ear-comb band
        self.assertEqual(verdicts[1000.0], "N/A")  # cut
        self.assertEqual(verdicts[450.0], "ALLOW") # spatially consistent
        self.assertEqual(summary["worst"], "BLOCK")

        with self.assertRaises(ValueError):
            tunelib.better_ear_boost_screen(freqs, [pos_c], [(750.0, 3.0, 1.5)])

    def test_peq_approx_low_shelf_accuracy(self):
        approx = tunelib.peq_approx_low_shelf(100.0, 0.65, 2.0, band=(25.0, 400.0), fs=96000.0)
        self.assertLess(approx["rmse_db"], 0.15)
        self.assertGreaterEqual(approx["Q"], 0.5)
        self.assertAlmostEqual(approx["G"] * 4.0, round(approx["G"] * 4.0))
        self.assertEqual(approx["band_hz"], [25.0, 400.0])

        with self.assertRaises(ValueError):
            tunelib.peq_approx_low_shelf(100.0, 0.65, 0.0)

    def test_rear_fill_peak_glare_and_delay_zones(self):
        f = np.geomspace(80.0, 9000.0, 500)
        front = np.full_like(f, 80.0)
        # Broadband rear ~-12 dB, but narrow 1.6 kHz spike up to -3 dB.
        rear = np.where((f > 250) & (f < 3500), 68.0, 50.0) + tunelib.peaking_db(f, 1600.0, 4.0, 9.0)
        res = rear_fill.screen(f, front, rear, True, 12.5)
        self.assertTrue(res["peak_glare_warning"])
        self.assertAlmostEqual(res["peak_glare_hz"], 1600.0, delta=120.0)
        self.assertGreater(res["peak_rear_minus_front_db"], -6.0)
        self.assertEqual(res["delay_zone"], "short_coloration_risk")

        zones = {
            None: None,
            0.0: "leading_or_zero",
            -2.0: "leading_or_zero",
            12.0: "short_coloration_risk",
            15.0: "sweet_spot",
            20.0: "sweet_spot",
            25.0: "sweet_spot",
            27.5: "near_echo_threshold",
            32.0: "echo_risk",
        }
        for lag, expected in zones.items():
            out = rear_fill.screen(f, front, np.where((f > 250) & (f < 3500), 68.0, 50.0), False, lag)
            self.assertEqual(out["delay_zone"], expected)
            self.assertIsNone(out["peak_glare_warning"])

    def test_binaural_comb_boost_risk_bands(self):
        f = measure.common_grid(200.0, 10000.0, 192)
        fmt = dict(level_dbfs=-12, timing_reference="loopback")
        header = dict(unsmoothed=True, timing_reference=True, rew=dict(format=fmt), lines=[])

        def load_pair(gain_l, gain_r):
            ll = dict(phase_support=f > 0, complex=np.full_like(f, gain_l, dtype=complex), header=header)
            lr = dict(phase_support=f > 0, complex=np.full_like(f, gain_r, dtype=complex), header=header)
            rl = dict(phase_support=f > 0, complex=np.full_like(f, 0.5 * gain_l, dtype=complex), header=header)
            rr = dict(phase_support=f > 0, complex=np.full_like(f, 0.5 * gain_r, dtype=complex), header=header)
            return [ll, lr, rl, rr]

        args = SimpleNamespace(captures=["LL", "LR", "RL", "RR"], shared_clock=False)
        with patch("stereo_pan.distinct"), patch("measure.load_complex", side_effect=load_pair(1.0, 0.5)):
            rep = binaural.command(args)
        self.assertTrue(rep["comb_boost_risk_bands"])
        self.assertTrue(all(abs(b["ild_db"]) >= 4.0 for b in rep["comb_boost_risk_bands"]))

        with patch("stereo_pan.distinct"), patch("measure.load_complex", side_effect=load_pair(1.0, 1.0)):
            rep_even = binaural.command(args)
        self.assertEqual(rep_even["comb_boost_risk_bands"], [])

    def test_hardware_inspect_boost_q_violations(self):
        xml = (
            '<ATF><OC MT="1">'
            '<Fil T="17" FN="0" dF="25" F="7492.00" Q="3.94" I="0" G="2.5"/>'
            '<Fil T="17" FN="1" dF="32" F="7500.00" Q="3.0" I="0" G="1.5"/>'
            '<Fil T="17" FN="2" dF="40" F="600.00" Q="6.0" I="0" G="-4.0"/>'
            '</OC></ATF>'
        )
        inv = hardware_inspect.inventory(xml)
        self.assertEqual(len(inv["boost_q_violations"]), 1)
        v = inv["boost_q_violations"][0]
        self.assertEqual((v["channel"], v["slot"], v["f_hz"], v["q"], v["gain_db"]), (0, 0, 7492.0, 3.94, 2.5))

    def test_voice_variants_peq_shelf_fallback(self):
        # Minimal two-channel AFPX where Slot 0 (dF=25) holds an active PEQ on both channels.
        def oc(ch):
            base = ch * 100
            return (
                f'<OC LG="0" CINV="0" CN="{ch+1}" ON="{ch}" MT="1">'
                f'<Fil T="17" FN="{base}" dF="25" F="60.00" Q="2.0" I="0" G="-2.0"/>'
                f'<Fil T="1" FN="{base+1}" dF="100" F="100.00" Q="4.3" I="0" G="0"/>'
                f'<Fil T="1" FN="{base+2}" dF="20000" F="20000.00" Q="4.3" I="0" G="0"/>'
                f'</OC>'
            )
        xml = f'<ATF V="4.80b">{oc(0)}{oc(1)}<T T="0" PM="1" P="0"/><T T="0" PM="1" P="0"/></ATF>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "base.afpx"
            src.write_bytes(b"placeholder")
            args_default = SimpleNamespace(
                afpx=str(src), out_dir=str(root / "out1"), dsp_rate=96000.0,
                bass_channels=[0, 1], bass_db=[2.0], bass_hz=100.0,
                treble_channels=None, treble_db=None, treble_hz=6000.0,
                presence_channels=None, presence_db=None, presence_hz=2200.0,
                height_channels=None, height_db=None, height_hz=8000.0, height_q=1.4,
                distance_channels=None, distance_db=None, distance_hz=4000.0, distance_q=1.0,
                q=0.65, confirm=False, allow_peq_shelf_fallback=False,
            )
            with patch.object(afpx, "decode", return_value=xml):
                with self.assertRaises(ValueError):
                    pipeline.voice_variants(args_default)

                args_fb = SimpleNamespace(**{**vars(args_default), "allow_peq_shelf_fallback": True})
                res = pipeline.voice_variants(args_fb)
            row = res["variants"][0]
            self.assertIn("peq_shelf_fallback", row)
            self.assertLess(row["peq_shelf_fallback"]["rmse_db"], 0.15)
            self.assertEqual(len(row["edits"]), 2)
            for e in row["edits"]:
                self.assertEqual(e["slot"], 1)
                self.assertEqual(e["type_code"], "17")
            self.assertEqual(row["edits"][0]["F"], row["edits"][1]["F"])
            self.assertEqual(row["edits"][0]["Q"], row["edits"][1]["Q"])
            self.assertEqual(row["edits"][0]["G"], row["edits"][1]["G"])


if __name__ == "__main__":
    unittest.main()
