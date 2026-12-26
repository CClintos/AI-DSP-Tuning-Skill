"""Tests for v1.48.x zero-loopback UMIK-1 MMM suite and afpx <IC> delay fix."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "helix-rew-tuner" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import afpx
import tunelib
import zero_loopback as zl


PSIX_IC_LAYOUT = (
    '<ATF>'
    '<OC ON="0" CINV="0"><Fil T="1"/><T T="209" PM="4" P="0"/></OC>'
    '<OC ON="1" CINV="0"><Fil T="1"/><T T="339" PM="4" P="0"/></OC>'
    '<OC ON="2" CINV="0"><Fil T="1"/><T T="1369" PM="1" P="0"/></OC>'
    '<IC IN="0"><Fil T="17" F="3200.00" Q="4.3" G="0"/><T T="0"/></IC>'
    '<IC IN="6"/>'
    '<IC IN="1"><Fil T="17" F="12500.00" Q="4.3" G="0"/><T T="0"/></IC>'
    '</ATF>'
)


class AfpxIcDelayLayoutTests(unittest.TestCase):
    def test_delay_tags_exclude_ic_blocks_and_allow_write(self):
        afpx.check_layout(PSIX_IC_LAYOUT, delays=True)
        self.assertEqual(len(afpx.delay_tags(PSIX_IC_LAYOUT)), 3)
        updated = afpx.write_delay_samples(PSIX_IC_LAYOUT, 2, 1705)
        self.assertTrue(afpx.verify_delay_write(PSIX_IC_LAYOUT, updated, 2, 1705)["pass"])
        self.assertIn('T="1705"', updated)
        # IC blocks stay byte-identical
        self.assertEqual(updated.count('<T T="0"/>'), 2)

    def test_phase_write_allows_ic_blocks_and_catches_ic_tamper(self):
        updated = afpx.write_phase_rotation(PSIX_IC_LAYOUT, 0, 84.375)
        self.assertTrue(afpx.verify_phase_write(PSIX_IC_LAYOUT, updated, 0, 84.375)["pass"])
        tampered = updated.replace('<T T="0"/>', '<T T="5"/>', 1)
        self.assertFalse(afpx.verify_phase_write(PSIX_IC_LAYOUT, tampered, 0, 84.375)["pass"])
        d_upd = afpx.write_delay_samples(PSIX_IC_LAYOUT, 2, 1705).replace('<T T="0"/>', '<T T="5"/>', 1)
        self.assertFalse(afpx.verify_delay_write(PSIX_IC_LAYOUT, d_upd, 2, 1705)["pass"])

    def test_unbalanced_ic_or_stray_t_tag_still_refused(self):
        stray = PSIX_IC_LAYOUT.replace("</ATF>", '<T T="0" PM="1" P="0"/></ATF>')
        with self.assertRaisesRegex(ValueError, "refusing to write"):
            afpx.check_layout(stray, delays=True)
        nested_ic = PSIX_IC_LAYOUT.replace("</IC>", '<IC IN="9"></IC></IC>', 1)
        with self.assertRaisesRegex(ValueError, "refusing to write"):
            afpx.check_layout(nested_ic, delays=True)


class ZeroLoopbackSuiteTests(unittest.TestCase):
    def setUp(self):
        self.freqs = np.geomspace(20.0, 20000.0, 600)

    def test_polarity_flip_recovers_polarity_and_delay_magnitude(self):
        fc = 2000.0
        dt_true = 0.00018  # 0.18 ms
        gamma_true = 0.65
        ha = tunelib.crossover_H(self.freqs, "hp", "LR", 24, fc)
        hb = tunelib.crossover_H(self.freqs, "lp", "LR", 24, fc)
        pa = np.abs(ha) ** 2
        pb = np.abs(hb) ** 2
        dphi = 2.0 * np.pi * self.freqs * dt_true
        p_norm = pa + pb + 2.0 * np.sqrt(pa * pb) * gamma_true * np.cos(dphi)
        p_inv = pa + pb - 2.0 * np.sqrt(pa * pb) * gamma_true * np.cos(dphi)

        res = zl.polarity_flip_phase_audit(
            self.freqs,
            10 * np.log10(np.maximum(pa, 1e-20)),
            10 * np.log10(np.maximum(pb, 1e-20)),
            10 * np.log10(np.maximum(p_norm, 1e-20)),
            10 * np.log10(np.maximum(p_inv, 1e-20)),
            fc_hz=fc,
        )
        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["polarity"], 1)
        self.assertAlmostEqual(res["residual_delay_abs_ms"], 0.18, delta=0.03)
        self.assertAlmostEqual(res["gamma_hat"], gamma_true, delta=0.05)
        self.assertFalse(res["sign_known"])
        self.assertTrue(res["front_delay_locked"])

    def test_polarity_flip_gates_capture_mismatch_and_decoherence(self):
        fc = 2000.0
        pa_db = np.zeros_like(self.freqs)
        pb_db = np.zeros_like(self.freqs)
        # Level drift fails energy conservation
        bad_e = zl.polarity_flip_phase_audit(self.freqs, pa_db, pb_db, pa_db + 6.0, pb_db + 6.0, fc)
        self.assertEqual(bad_e["status"], "CAPTURE_MISMATCH")
        # Zero contrast fails decoherence gate
        deco = zl.polarity_flip_phase_audit(self.freqs, pa_db, pb_db, pa_db + 3.01, pb_db + 3.01, fc)
        self.assertEqual(deco["status"], "DECOHERENT_SWEEP")

    def test_acoustic_xo_synthesize_detects_beaming_and_recommends_gentler_lpf(self):
        # Simulate a 6.5" door mid with 2nd-order beaming at 2350 Hz Q=0.65 + current LR24@2000
        h_beam = zl._biquad_lp2_H(self.freqs, 2350.0, 0.65)
        h_elec = tunelib.crossover_H(self.freqs, "lp", "LR", 24, 2000.0)
        mid_db = 80.0 + 20.0 * np.log10(np.maximum(np.abs(h_beam * h_elec), 1e-12))
        amb_db = np.full_like(self.freqs, 20.0)
        res = zl.acoustic_xo_synthesize(self.freqs, mid_db, amb_db, h_elec, fc_hz=2000.0, tweeter_fs_hz=1205.0)
        self.assertEqual(res["status"], "OK")
        self.assertFalse(res["tweeter_hpf_safe"])  # 2000 < 1.8 * 1205 = 2169
        self.assertTrue(res["recommended_mid_lpf"]["cost"] < res["symmetric_lr24_baseline"]["cost"])

    def test_xo_peq_phase_screen_and_allpass_guard(self):
        ha = tunelib.peaking_H(self.freqs, 2550.0, 2.5, -6.5)
        hb = np.ones_like(self.freqs, dtype=np.complex128)
        pa_db = np.zeros_like(self.freqs)
        pb_db = np.zeros_like(self.freqs)
        rho = np.zeros_like(self.freqs)  # ~90 deg baseline phase error
        scr = zl.xo_peq_phase_screen(self.freqs, pa_db, pb_db, ha, hb, 2000.0, rho, 1.0, sign_known=False)
        self.assertTrue(scr["minimax_violation"])
        self.assertLess(scr["worst_pure_phase_delta_db"], -1.0)

        # Unilateral front all-pass @ 2 kHz breaches 35 us Moller limit
        ap_tw = zl.allpass_lateralization_guard("tweeter", 1, 2000.0, paired_lr=False)
        self.assertFalse(ap_tw["allowed"])
        self.assertGreater(ap_tw["tau_lf_us"], 150.0)
        # Matched L+R 2nd-order @ 2 kHz Q=0.707 stays <= 0.5 ms
        ap_pair = zl.allpass_lateralization_guard("tweeter", 2, 2000.0, q=0.707, paired_lr=True)
        self.assertTrue(ap_pair["allowed"])
        # Mono sub allows Q=0.707, rejects Q=1.5
        self.assertTrue(zl.allpass_lateralization_guard("sub", 2, 80.0, q=0.707)["allowed"])
        self.assertFalse(zl.allpass_lateralization_guard("sub", 2, 80.0, q=1.5)["allowed"])

    def test_eq_health_audit_flags_aggressive_ping_pong_and_passes_light_tune(self):
        light = [(80.0, 1.2, -3.0), (500.0, 1.5, -2.5), (2500.0, 1.6, -2.0)]
        r_ok = zl.eq_health_audit(light, shelves=[("low_shelf", 40.0, 0.7, 3.0)])
        self.assertEqual(r_ok["status"], "OK")
        self.assertEqual(r_ok["exempt_shelf_count"], 1)

        agg = [
            (600.0, 5.0, -5.0), (750.0, 5.0, 4.5), (950.0, 5.0, -5.0),
            (1200.0, 5.5, 4.0), (1500.0, 5.5, -6.0), (2000.0, 6.0, 4.5),
            (2600.0, 6.0, -6.0),
        ]
        r_bad = zl.eq_health_audit(agg)
        self.assertEqual(r_bad["status"], "FAIL")
        self.assertIn("PING_PONG_PAIRS", r_bad["flags"])
        self.assertIn("Q_LIMIT_VIOLATIONS", r_bad["flags"])
        self.assertGreater(r_bad["max_mid_gd_ms"], 0.60)
        # Buecklein weights peaks higher than dips
        self.assertGreater(
            zl.bucklein_asymmetric_loss([2.0], [1000.0]),
            zl.bucklein_asymmetric_loss([-2.0], [1000.0]),
        )

    def test_duplex_lr_audit_flags_asymmetric_hf_peq(self):
        fl = np.zeros_like(self.freqs)
        fr = np.zeros_like(self.freqs)
        res = zl.duplex_lr_audit(
            self.freqs, fl, fr,
            fl_peqs=[(8234.0, 9.5, -4.5)],
            fr_peqs=[(6100.0, 4.0, -1.75)],
        )
        self.assertEqual(res["status"], "WARN")
        self.assertEqual(len(res["asymmetric_hf_peqs_above_4k5"]), 2)

    def test_road_noise_masking_voicing_warns_on_idle(self):
        rn = 75.0 - 12.0 * np.log2(self.freqs / 50.0)
        ss = np.full_like(self.freqs, 76.0)
        res_cruise = zl.road_noise_masking_voicing(self.freqs, rn, ss, cruise_spl_dba=78.0, speed_tag="60-80kmh")
        self.assertEqual(len(res_cruise["erb_centers_hz"]), 39)
        self.assertLessEqual(res_cruise["recommended_bass_lift_db"], 5.0)
        self.assertLess(res_cruise["recommended_fatigue_trim_3k5_db"], 0.0)
        res_idle = zl.road_noise_masking_voicing(self.freqs, rn - 25.0, ss, cruise_spl_dba=78.0, speed_tag="idle")
        self.assertEqual(res_idle["status"], "WARN")
        self.assertTrue(len(res_idle["warnings"]) >= 1)

    def test_upfront_bass_audit_and_offset_xo(self):
        h_sub = tunelib.crossover_H(self.freqs, "lp", "LR", 24, 65.0)
        h_mid = tunelib.crossover_H(self.freqs, "hp", "LR", 24, 80.0)
        sub_db = 20.0 * np.log10(np.maximum(np.abs(h_sub), 1e-12))
        mid_db = 20.0 * np.log10(np.maximum(np.abs(h_mid), 1e-12))
        front_db = np.zeros_like(self.freqs)
        res = zl.upfront_bass_audit(self.freqs, sub_db, mid_db, front_db, front_db)
        self.assertTrue(res["isolation_pass"])
        self.assertIsNotNone(res["recommended_offset_xo"])
        self.assertGreaterEqual(res["recommended_offset_xo"]["mid_hp_hz"], res["recommended_offset_xo"]["sub_lp_hz"])

    def test_vol_up_strain_classifier(self):
        nom = np.full_like(self.freqs, 78.0)
        # Simulate +8 dB linear step, -1.6 dB sub excursion, -1.1 dB tweeter thermal comp
        vup = nom + 8.0
        vup[(self.freqs >= 30.0) & (self.freqs <= 75.0)] -= 1.6
        vup[(self.freqs >= 2500.0) & (self.freqs <= 8000.0)] -= 1.1
        res = zl.vol_up_strain_classify(self.freqs, nom, vup)
        self.assertIn("SUB_EXCURSION_OR_LIMITER", res["flags"])
        self.assertIn("TWEETER_THERMAL_COMP", res["flags"])

    def test_stage_height_blauert_audit_respects_hardware_cap(self):
        fs = np.zeros_like(self.freqs)
        fs[(self.freqs >= 800.0) & (self.freqs <= 1200.0)] += 3.5
        tg = np.zeros_like(self.freqs)
        res = zl.stage_height_blauert_audit(
            self.freqs, fs, tg, rear_delays_ms=(17.5, 20.5), max_delay_ms=20.0
        )
        self.assertIn("STAGE_RECESSION_WARNING", res["flags"])
        self.assertIn("REAR_DELAY_OVER_HARDWARE_CAP", res["flags"])
        self.assertFalse(res["rear_stagger"]["within_hardware_cap"])

    def test_eq_health_exempts_sub_250hz_modal_cuts_from_dig_warning(self):
        sub_peqs = [(47.0, 3.0, -12.5), (56.5, 4.5, -6.5), (78.5, 1.4, -6.5)]
        h = zl.eq_health_audit(sub_peqs)
        self.assertEqual(h["status"], "OK")
        self.assertNotIn("WARN_CUMULATIVE_DIG", h["flags"])
        self.assertAlmostEqual(h["cumulative_dig_above_250_db"], 0.0)
        self.assertGreater(h["cumulative_dig_total_db"], 24.0)

    def test_clean_slate_peq_rehab_improves_rms_and_passes_health_gates(self):
        # Resonant midbass curve (+5.5 dB @ 450 Hz, +4.0 dB @ 1100 Hz)
        raw = 75.0 + 20.0 * np.log10(
            np.abs(tunelib.peaking_H(self.freqs, 450.0, 2.2, 5.5))
            * np.abs(tunelib.peaking_H(self.freqs, 1100.0, 2.5, 4.0))
        )
        targ = np.full_like(self.freqs, 75.0)
        amb = np.full_like(self.freqs, 20.0)
        res = zl.clean_slate_peq_rehab(
            self.freqs, raw, targ, ambient_db=amb, role="midbass/mid",
            passband_hz=(100.0, 2000.0), max_bands=6,
        )
        self.assertEqual(res["status"], "OK")
        self.assertGreater(res["band_count"], 0)
        self.assertLess(res["erb_rms_after_db"], res["erb_rms_before_db"] - 0.5)
        self.assertEqual(res["health"]["status"], "OK")

        # Tweeter with dip below fc and narrow comb above 4.5 kHz
        tw_raw = 75.0 + 20.0 * np.log10(
            np.abs(tunelib.peaking_H(self.freqs, 1500.0, 2.0, -5.0))
            * np.abs(tunelib.peaking_H(self.freqs, 6000.0, 4.0, 5.0))
        )
        tw_res = zl.clean_slate_peq_rehab(
            self.freqs, tw_raw, targ, ambient_db=amb, role="tweeter",
            passband_hz=(2000.0, 16000.0), fc_hz=2000.0, max_bands=5,
        )
        self.assertEqual(tw_res["health"]["status"], "OK")
        for b in tw_res["peqs"]:
            if b["g_db"] > 0:
                self.assertGreaterEqual(b["f_hz"], 2000.0)
            if b["f_hz"] > 4500.0:
                self.assertLessEqual(b["q"], 0.8)

    def test_pipeline_umik_audit_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            def save_txt(name, vals_db):
                p = tdir / name
                lines = [f"{fr:.2f} {db:.2f} 0.0\n" for fr, db in zip(self.freqs, vals_db)]
                p.write_text("* REW export\n" + "".join(lines), encoding="utf-8")

            # Synthetic 2-way full-word checklist files
            amb = np.full_like(self.freqs, 25.0)
            tw = 75.0 + 20.0 * np.log10(np.maximum(np.abs(tunelib.crossover_H(self.freqs, "hp", "LR", 24, 2000.0)), 1e-6))
            mid = 75.0 + 20.0 * np.log10(np.maximum(np.abs(tunelib.crossover_H(self.freqs, "lp", "LR", 24, 2000.0) * tunelib.crossover_H(self.freqs, "hp", "LR", 24, 80.0)), 1e-6))
            sub = 78.0 + 20.0 * np.log10(np.maximum(np.abs(tunelib.crossover_H(self.freqs, "lp", "LR", 24, 80.0)), 1e-6))
            front = 10.0 * np.log10(2.0 * (10 ** (tw / 10) + 10 ** (mid / 10)))
            sys_s = 10.0 * np.log10(10 ** (front / 10) + 10 ** (sub / 10))
            rn = 74.0 - 10.0 * np.log2(self.freqs / 50.0)
            norm_tm = 10.0 * np.log10(10 ** (tw / 10) + 10 ** (mid / 10) + 1.2 * np.sqrt(10 ** ((tw + mid) / 10)))
            inv_tm = 10.0 * np.log10(np.maximum(10 ** (tw / 10) + 10 ** (mid / 10) - 1.2 * np.sqrt(10 ** ((tw + mid) / 10)), 1e-6))
            mids_mono = mid + 3.0
            norm_sm = 10.0 * np.log10(10 ** (sub / 10) + 10 ** (mids_mono / 10) + 1.6 * np.sqrt(10 ** ((sub + mids_mono) / 10)))
            inv_sm = 10.0 * np.log10(np.maximum(10 ** (sub / 10) + 10 ** (mids_mono / 10) - 1.6 * np.sqrt(10 ** ((sub + mids_mono) / 10)), 1e-6))

            save_txt("Ambient.txt", amb)
            save_txt("Front Left Tweeter.txt", tw)
            save_txt("Front Right Tweeter.txt", tw)
            save_txt("Front Left Midbass.txt", mid)
            save_txt("Front Right Midbass.txt", mid)
            save_txt("Front Midbass Mono.txt", mids_mono)
            save_txt("Subwoofer.txt", sub)
            save_txt("Front Left Tweeter + Midbass Normal.txt", norm_tm)
            save_txt("Front Left Tweeter + Midbass Tweeter Inverted.txt", inv_tm)
            save_txt("Front Right Tweeter + Midbass Normal.txt", norm_tm)
            save_txt("Front Right Tweeter + Midbass Tweeter Inverted.txt", inv_tm)
            save_txt("Front Midbass + Subwoofer Normal.txt", norm_sm)
            save_txt("Front Midbass + Subwoofer Subwoofer Inverted.txt", inv_sm)
            save_txt("Front Stage.txt", front)
            save_txt("System Sum.txt", sys_s)
            save_txt("System Sum Volume Up.txt", sys_s + 7.0)
            save_txt("Road Noise.txt", rn)

            out_json = tdir / "report.json"
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "pipeline.py"), "umik-audit",
                 "--dir", str(tdir), "--fc-hz", "2000", "--out", str(out_json)],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], "1.51.2")
            self.assertIn("uncorrelated_noise_bias", data["sections"])
            for key in ("vol_up_strain", "road_noise_voicing", "duplex_lr", "polarity_flip_phase", "upfront_bass", "stage_height"):
                self.assertIn(key, data["sections"], proc.stdout + proc.stderr)
            self.assertIn("Sub_Mids", data["sections"]["polarity_flip_phase"])
            # The pair is named without "Mono", so every part of the report calls it stereo noise
            self.assertTrue(data["sections"]["polarity_flip_phase"]["Sub_Mids"]["uncorrelated_sub_mode"])
            self.assertEqual(data["sections"]["sub_phase_check"]["mode"], "stereo_uncorrelated")

    def test_road_noise_dba_calibration_and_partial_loudness(self):
        # Construct an A-weighted flat noise spectrum integrating to 68.0 dBA across 20-20k Hz
        def make_68dba(f):
            f2 = f * f
            ra = (12194.0 ** 2 * f2 * f2) / (
                (f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2)
            )
            a_wt = 20.0 * np.log10(np.maximum(ra, 1e-12)) + 2.0
            n_1_48 = 48.0 * math.log2(f[-1] / f[0])
            return (68.0 - 10.0 * math.log10(n_1_48)) - a_wt

        rn600 = make_68dba(self.freqs)
        ss600 = np.full_like(self.freqs, 50.0)
        res600 = zl.road_noise_masking_voicing(self.freqs, rn600, ss600, cruise_spl_dba=74.0, speed_tag="60-80kmh")
        self.assertAlmostEqual(res600["est_road_noise_dba"], 68.0, delta=2.0)

        # Verify grid-density invariance (1200 points gives same dBA)
        f1200 = np.geomspace(20.0, 20000.0, 1200)
        res1200 = zl.road_noise_masking_voicing(f1200, make_68dba(f1200), np.full_like(f1200, 50.0), cruise_spl_dba=74.0)
        self.assertAlmostEqual(res1200["est_road_noise_dba"], res600["est_road_noise_dba"], delta=0.5)

        # Moderate-SNR bass road noise triggers partial-loudness bass recovery (> 0 dB)
        rn_bass = rn600.copy()
        rn_bass[self.freqs <= 120.0] += 18.0
        res_bass = zl.road_noise_masking_voicing(self.freqs, rn_bass, np.full_like(self.freqs, 55.0), cruise_spl_dba=78.0)
        self.assertGreater(res_bass["recommended_bass_lift_db"], 0.0)

    def test_upfront_bass_offset_xo_responds_to_measured_curves(self):
        # Case A: sub already has LR24@80 and leaks HF above 100 Hz
        h_sub_80 = tunelib.crossover_H(self.freqs, "lp", "LR", 24, 80.0)
        h_mid_80 = tunelib.crossover_H(self.freqs, "hp", "LR", 24, 80.0)
        sub_a = 80.0 + 20.0 * np.log10(np.maximum(np.abs(h_sub_80), 1e-12))
        mid_a = 80.0 + 20.0 * np.log10(np.maximum(np.abs(h_mid_80), 1e-12))
        targ = np.full_like(self.freqs, 80.0)
        res_a = zl.upfront_bass_audit(
            self.freqs, sub_a, mid_a, targ, targ, cur_sub_lp_hz=80.0, cur_mid_hp_hz=80.0
        )
        xo_a = res_a["recommended_offset_xo"]
        for k in ("predicted_iso_120hz_db", "predicted_iso_100hz_db", "predicted_bass_rms_db", "peak_cycles"):
            self.assertIn(k, xo_a)
        # A matched LR24 pair at 80 Hz only has its normal slope, so it keeps its crossover
        self.assertEqual((xo_a["sub_lp_hz"], xo_a["mid_hp_hz"]), (80.0, 80.0))

        # Case B: sub has a +6 dB peak at 65 Hz -> optimizer should respond differently
        sub_b = sub_a + 20.0 * np.log10(np.abs(tunelib.peaking_H(self.freqs, 65.0, 3.0, 6.0)))
        res_b = zl.upfront_bass_audit(
            self.freqs, sub_b, mid_a, targ, targ, cur_sub_lp_hz=80.0, cur_mid_hp_hz=80.0
        )
        self.assertNotEqual(
            (res_a["recommended_offset_xo"]["predicted_bass_rms_db"], res_a["recommended_offset_xo"]["sub_lp_hz"]),
            (res_b["recommended_offset_xo"]["predicted_bass_rms_db"], res_b["recommended_offset_xo"]["sub_lp_hz"]),
        )

    def test_stage_height_relative_barron_window(self):
        fs = np.zeros_like(self.freqs)
        tg = np.zeros_like(self.freqs)
        r_short = zl.stage_height_blauert_audit(
            self.freqs, fs, tg, rear_delays_ms=(14.26, 15.75), front_mid_delays_ms=(1.80, 3.11), max_delay_ms=20.0
        )
        self.assertFalse(r_short["rear_stagger"]["within_barron_15_25_window"])
        self.assertTrue(r_short["rear_stagger"]["within_hardware_cap"])
        self.assertAlmostEqual(r_short["rear_stagger"]["rel_rl_ms"], 12.46, delta=0.02)

        r_ok = zl.stage_height_blauert_audit(
            self.freqs, fs, tg, rear_delays_ms=(17.76, 19.25), front_mid_delays_ms=(1.80, 3.11), max_delay_ms=20.0
        )
        self.assertTrue(r_ok["rear_stagger"]["within_barron_15_25_window"])
        self.assertTrue(r_ok["rear_stagger"]["within_hardware_cap"])

    def test_rear_fill_audit_flags_glare_and_passes_clean_fill(self):
        front = np.full_like(self.freqs, 80.0)
        # Clean -12 dB combined (-15 dB each) with 1800 Hz LR24 LP
        lp_1800 = 20.0 * np.log10(np.maximum(np.abs(tunelib.crossover_H(self.freqs, "lp", "LR", 24, 1800.0)), 1e-12))
        rl_ok = front - 15.0 + lp_1800
        rr_ok = front - 15.0 + lp_1800
        res_ok = zl.rear_fill_audit(
            self.freqs, rl_ok, rr_ok, front, rear_delays_ms=(17.76, 19.25), front_mid_delays_ms=(1.80, 3.11)
        )
        self.assertEqual(res_ok["status"], "OK")
        self.assertTrue(res_ok["delays"]["within_barron_15_25_window"])

        # Glare spike (+8 dB at 2.2 kHz relative to -15 dB each -> -7 dB peak glare > -9 dB)
        rl_glare = rl_ok.copy()
        rr_glare = rr_ok.copy()
        glare_bump = np.where((self.freqs >= 1900.0) & (self.freqs <= 2600.0), 14.0, 0.0)
        res_glare = zl.rear_fill_audit(self.freqs, rl_glare + glare_bump, rr_glare + glare_bump, front)
        self.assertIn("REAR_GLARE_EXCESS", res_glare["flags"])

    def test_clean_slate_rehab_snr_gate_uses_measured_db(self):
        amb = np.full_like(self.freqs, 50.0)
        # Actual measured SPL is only 4 dB above ambient (should fail >= 12 dB SNR gate)
        measured = np.full_like(self.freqs, 54.0)
        # De-embedded curve was boosted +18 dB (looks like 22 dB SNR if mistakenly checked!)
        de_embedded = measured + 18.0
        targ = np.full_like(self.freqs, 72.0)
        res = zl.clean_slate_peq_rehab(
            self.freqs, de_embedded, targ, ambient_db=amb, measured_db=measured,
            role="midbass/mid", passband_hz=(100.0, 1800.0),
        )
        self.assertEqual(res["status"], "INSUFFICIENT_SNR")

    def test_acoustic_xo_masking_ignores_stopband_noise_spikes(self):
        h_beam = zl._biquad_lp2_H(self.freqs, 2300.0, 0.65)
        h_elec = tunelib.crossover_H(self.freqs, "lp", "LR", 24, 2000.0)
        clean_mid = 80.0 + 20.0 * np.log10(np.maximum(np.abs(h_beam * h_elec), 1e-12))
        amb = np.full_like(self.freqs, 25.0)
        # Clean run
        r_clean = zl.acoustic_xo_synthesize(self.freqs, clean_mid, amb, h_elec, fc_hz=2000.0)
        # Inject massive +60 dB noise spike in stopband where real signal < ambient + 12 dB
        noisy_mid = clean_mid.copy()
        stop_mask = (clean_mid - amb) < 12.0
        noisy_mid[stop_mask] = 32.0  # still < amb + 12 dB (37 dB), huge vs attenuated -40 dB signal
        r_noisy = zl.acoustic_xo_synthesize(self.freqs, noisy_mid, amb, h_elec, fc_hz=2000.0)
        self.assertEqual(r_clean["beaming_model"]["fb_hz"], r_noisy["beaming_model"]["fb_hz"])
        self.assertEqual(r_clean["beaming_model"]["qb"], r_noisy["beaming_model"]["qb"])
        self.assertIn("beam_off_db", r_clean["beaming_model"])

    def test_eq_health_separates_causal_cut_gd_from_boost_gd_and_reports_apfs(self):
        # Deep causal minimum-phase cut produces negative GD (zero pre-ringing) and must NOT fail GD
        cut = [(632.0, 4.4, -12.75)]
        r_cut = zl.eq_health_audit(cut, apfs=[("allpass2", 402.8, 8.0)])
        self.assertGreater(r_cut["max_neg_mid_gd_ms"], 2.0)
        self.assertLess(r_cut["max_pos_mid_gd_ms"], 0.6)
        self.assertNotIn("FAIL_MID_GROUP_DELAY", r_cut["flags"])
        self.assertIn("INFO_LEGACY_APF_EXCESS_PHASE", r_cut["flags"])
        self.assertGreater(r_cut["apf_max_pos_gd_ms"], 10.0)
        self.assertGreater(r_cut["apf_max_lf_delay_us"], 90.0)

        # Positive boost of similar depth creates large positive GD and MUST fail
        boost = [(632.0, 4.4, +10.0)]
        r_boost = zl.eq_health_audit(boost)
        self.assertGreater(r_boost["max_pos_mid_gd_ms"], 1.60)
        self.assertIn("FAIL_MID_GROUP_DELAY", r_boost["flags"])

    def test_uncorrelated_noise_bias_note(self):
        note = zl.uncorrelated_noise_bias_note(rear_vs_front_db=-11.66)
        self.assertEqual(note["mono_bass_rise_below_120hz_db"], [2.5, 4.0])
        self.assertAlmostEqual(note["estimated_music_rear_vs_front_db"][0], -19.9, places=1)
        self.assertAlmostEqual(note["estimated_music_rear_vs_front_db"][1], -13.2, places=1)


if __name__ == "__main__":
    unittest.main()
