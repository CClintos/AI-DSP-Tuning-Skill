#!/usr/bin/env python3
"""Zero-loopback UMIK-1 MMM & psychoacoustic audit suite (v1.50.0).

Implements nine advisory modules for car-audio DSP tuning without requiring
a loopback cable or acoustic timing reference:
  1. De-embedded acoustic-target asymmetric crossover synthesis (Rank 1)
  2. Zero-loopback polarity-flip phase, delay & coherence estimator (Rank 2)
  3. Crossover-band minimum-phase PEQ co-screen & all-pass guard (Rank 3)
  4. Anti-over-EQ Cam-scale ripple & phase-roughness regularizer (Rank 4)
  5. Duplex-theory frequency-segmented L/R matching audit (Rank 5)
  6. Measured road-noise ERB-masking & ISO 226 daily voicing (Rank 6)
  7. Up-front bass node-avoidance & offset-XO optimizer (Rank 7)
  8. Klippel-grounded Vol-Up non-linear strain classifier (Rank 8)
  9. Staggered differential rear-fill & defensive Blauert audit (Rank 9)

All outputs are read-only recommendations / diagnostics; nothing writes to
any .afpx file.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys

import numpy as np

import afpx
import session_checks
import tunelib

# Full 29-band ISO 226:2003 Table 1 (Section 4.1) anchor parameters
_ISO226_FREQS = np.array([
    20.0, 25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0,
    200.0, 250.0, 315.0, 400.0, 500.0, 630.0, 800.0, 1000.0, 1250.0, 1600.0,
    2000.0, 2500.0, 3150.0, 4000.0, 5000.0, 6300.0, 8000.0, 10000.0, 12500.0,
], dtype=np.float64)

_ISO226_AF = np.array([
    0.532, 0.506, 0.480, 0.455, 0.432, 0.409, 0.387, 0.367, 0.349, 0.330,
    0.315, 0.301, 0.288, 0.276, 0.267, 0.259, 0.253, 0.250, 0.246, 0.244,
    0.243, 0.243, 0.243, 0.242, 0.242, 0.245, 0.254, 0.271, 0.301,
], dtype=np.float64)

_ISO226_LU = np.array([
    -31.6, -27.2, -23.0, -19.1, -15.9, -13.0, -10.3, -8.1, -6.2, -4.5,
    -3.1, -2.0, -1.1, -0.4, 0.0, 0.3, 0.5, 0.0, -2.7, -4.1,
    -1.0, 1.7, 2.5, 1.2, -2.1, -7.1, -11.2, -10.7, -3.1,
], dtype=np.float64)

_ISO226_TF = np.array([
    78.5, 68.7, 59.5, 51.1, 44.0, 37.5, 31.5, 26.5, 22.1, 17.9,
    14.4, 11.4, 8.6, 6.2, 4.4, 3.0, 2.2, 2.4, 3.5, 1.7,
    -1.3, -4.2, -6.0, -5.4, -1.5, 6.0, 12.6, 13.9, 12.3,
], dtype=np.float64)


def _hz_to_cam(f_hz):
    f = np.asarray(f_hz, dtype=np.float64)
    return 21.4 * np.log10(0.00437 * np.maximum(f, 1e-9) + 1.0)


def _cam_to_hz(cam):
    c = np.asarray(cam, dtype=np.float64)
    return (10.0 ** (c / 21.4) - 1.0) / 0.00437


def _iso226_spl(freq_hz, phon):
    """Equal-loudness SPL (dB) at freq_hz for loudness level phon (ISO 226:2003)."""
    log_f = np.log10(np.clip(np.asarray(freq_hz, dtype=np.float64), _ISO226_FREQS[0], _ISO226_FREQS[-1]))
    lf_tab = np.log10(_ISO226_FREQS)
    af = np.interp(log_f, lf_tab, _ISO226_AF)
    lu = np.interp(log_f, lf_tab, _ISO226_LU)
    tf = np.interp(log_f, lf_tab, _ISO226_TF)
    A = 4.47e-3 * (10.0 ** (0.025 * phon) - 1.15) + (0.4 * (10.0 ** ((tf + lu) / 10.0 - 9.0))) ** af
    return (10.0 / af) * np.log10(np.maximum(A, 1e-30)) - lu + 94.0


def _db_to_power(db):
    return np.power(10.0, np.asarray(db, dtype=np.float64) / 10.0)


def _smooth_frac_oct(freqs, vals_db, frac=1.0 / 3.0):
    """Power-domain fractional-octave smoothing on a log-spaced frequency axis."""
    f = np.asarray(freqs, dtype=np.float64)
    p = _db_to_power(vals_db)
    half_bw = 2.0 ** (frac / 2.0)
    out = np.empty_like(p)
    for i, fi in enumerate(f):
        m = (f >= fi / half_bw) & (f <= fi * half_bw)
        out[i] = float(np.mean(p[m])) if np.any(m) else p[i]
    return 10.0 * np.log10(np.maximum(out, 1e-30))


def _smooth_frac_oct_masked(freqs, vals_db, valid_mask, frac=1.0 / 3.0):
    """Power-domain fractional-octave smoothing averaging only valid bins."""
    f = np.asarray(freqs, dtype=np.float64)
    p = _db_to_power(vals_db)
    vm = np.asarray(valid_mask, dtype=bool)
    half_bw = 2.0 ** (frac / 2.0)
    out = np.empty_like(p)
    for i, fi in enumerate(f):
        m = vm & (f >= fi / half_bw) & (f <= fi * half_bw)
        out[i] = float(np.mean(p[m])) if np.any(m) else p[i]
    return 10.0 * np.log10(np.maximum(out, 1e-30))


def _load_rew_txt(path):
    """Load REW magnitude export (.txt) returning ascending (freqs, db)."""
    freqs, vals = [], []
    with open(path, 'r', encoding='utf-8', errors='ignore') as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith('*') or s[0].isalpha():
                continue
            parts = s.replace(',', ' ').split()
            if len(parts) >= 2:
                try:
                    fr, db = float(parts[0]), float(parts[1])
                except ValueError:
                    continue
                if fr > 0.0 and math.isfinite(fr) and math.isfinite(db):
                    freqs.append(fr)
                    vals.append(db)
    if len(freqs) < 4:
        raise ValueError(f'Not enough valid frequency points in {path}')
    f_arr = np.asarray(freqs, dtype=np.float64)
    v_arr = np.asarray(vals, dtype=np.float64)
    order = np.argsort(f_arr)
    f_arr, v_arr = f_arr[order], v_arr[order]
    # Deduplicate identical frequencies defensively
    uniq, idx = np.unique(f_arr, return_index=True)
    return uniq, v_arr[idx]


def _biquad_lp2_H(freqs, fc_hz, q=0.70710678):
    """Analog-prototype 2nd-order low-pass complex response (used for Self-Define/BW12/LR12/beaming)."""
    w = np.asarray(freqs, dtype=np.float64) / max(float(fc_hz), 1e-6)
    s = 1j * w
    return 1.0 / (s * s + s / max(float(q), 1e-6) + 1.0)


def _peq_group_delay_ms(freqs, peqs, fs=96000.0):
    """Total group delay (ms) of a cascade of Helix RBJ peaking EQs."""
    H = np.ones_like(freqs, dtype=np.complex128)
    for f0, q0, g0 in peqs:
        if abs(g0) > 1e-9:
            H *= tunelib.peaking_H(freqs, f0, q0, g0, fs=fs)
    return tunelib.group_delay_ms_from_H(freqs, H)


# ---------------------------------------------------------------------------
# 1. Rank 2: Zero-loopback polarity-flip phase, delay & coherence estimator
# ---------------------------------------------------------------------------
def polarity_flip_phase_audit(
    freqs,
    p_a_db,
    p_b_db,
    p_norm_db,
    p_inv_db,
    fc_hz,
    delta_phi_mp_rad=None,
    uncorrelated_sub_mode=False,
    detect_acoustic_fc=None,
):
    """Recover discrete polarity, residual delay magnitude & coherence from
    magnitude-only Normal vs Inverted MMM pairs (no loopback required)."""
    f = np.asarray(freqs, dtype=np.float64)
    pa = _db_to_power(p_a_db)
    pb = _db_to_power(p_b_db)
    pnorm = _db_to_power(p_norm_db)
    pinv = _db_to_power(p_inv_db)
    fc_elec = float(fc_hz)
    is_front = fc_elec >= 300.0
    if detect_acoustic_fc is None:
        detect_acoustic_fc = not is_front

    # Detect true acoustic equal-magnitude crossover for sub/midbass so a
    # phase pocket at e.g. 72 Hz is not masked by checking electrical 80 Hz.
    fc = fc_elec
    if detect_acoustic_fc:
        search = (f >= max(25.0, 0.55 * fc_elec)) & (f <= 1.45 * fc_elec)
        if np.any(search):
            sa = _smooth_frac_oct(f, p_a_db, frac=1.0 / 6.0)
            sb = _smooth_frac_oct(f, p_b_db, frac=1.0 / 6.0)
            diff_s = np.abs(sa[search] - sb[search])
            idx_min = int(np.argmin(diff_s))
            if float(diff_s[idx_min]) <= 6.0:
                fc = float(f[search][idx_min])

    band = (f >= 0.45 * fc) & (f <= 2.2 * fc)
    if not np.any(band):
        return {'status': 'INSUFFICIENT_BAND', 'fc_hz': fc}

    denom_sum = np.maximum(2.0 * (pa + pb), 1e-30)
    denom_cross = np.maximum(4.0 * np.sqrt(pa * pb), 1e-30)
    w_ov = 2.0 * np.sqrt(pa * pb) / np.maximum(pa + pb, 1e-30)

    e_err_db = 10.0 * np.log10(np.maximum(pnorm + pinv, 1e-30) / denom_sum)
    ov_mask = band & (w_ov >= 0.45)
    if np.count_nonzero(ov_mask) < 3:
        return {'status': 'INSUFFICIENT_OVERLAP', 'fc_hz': fc}

    w_e = w_ov[ov_mask]
    e_rms_db = float(np.sqrt(np.sum(w_e * (e_err_db[ov_mask] ** 2)) / np.sum(w_e)))
    if e_rms_db > 1.0:
        return {
            'status': 'CAPTURE_MISMATCH',
            'fc_hz': fc,
            'energy_err_rms_db': round(e_rms_db, 3),
            'advice': (
                'Normal + Inverted energy does not conserve 2*(A+B) within 1.0 dB. '
                'Check mic trajectory repeatability, level drift, or pass Front Mids Mono Solo for correlated sub captures.'
            ),
        }

    rho_all = np.clip((pnorm - pinv) / denom_cross, -1.1, 1.1)
    rho_band = rho_all[ov_mask]
    rho_p90 = float(np.percentile(np.abs(rho_band), 90))
    if rho_p90 < 0.25:
        return {
            'status': 'DECOHERENT_SWEEP',
            'fc_hz': fc,
            'energy_err_rms_db': round(e_rms_db, 3),
            'rho_p90': round(rho_p90, 3),
            'advice': (
                'Spatial coherence collapsed (<0.25). Keep polarity-flip MMM sweeps compact '
                '(12-16 cm diameter along the ear axis) for mid/tweeter pairs.'
            ),
        }

    f_ov = f[ov_mask]
    w_fit = w_ov[ov_mask]
    if delta_phi_mp_rad is not None:
        phi_mp = np.asarray(delta_phi_mp_rad, dtype=np.float64)[ov_mask]
    else:
        phi_mp = np.zeros_like(f_ov)

    dt_max = 0.75 / fc
    dt_grid = np.linspace(-dt_max, dt_max, 601)
    best = None
    best_by_dt = {}

    for s in (1, -1):
        for dt in dt_grid:
            c = s * np.cos(phi_mp + 2.0 * np.pi * f_ov * dt)
            denom = float(np.sum(w_fit * c * c))
            if denom <= 1e-12:
                continue
            gamma = float(np.clip(np.sum(w_fit * rho_band * c) / denom, 0.25, 1.0))
            rmse = float(np.sqrt(np.sum(w_fit * (rho_band - gamma * c) ** 2) / np.sum(w_fit)))
            prev = best_by_dt.get(dt)
            if prev is None or rmse < prev[0]:
                best_by_dt[dt] = (rmse, s, gamma)
            if best is None or rmse < best[0]:
                best = (rmse, s, float(dt), gamma)

    rmse_best, pol_best, dt_best, gamma_best = best
    # Compare opposite delay sign rmse(-dt_best)
    opp_dt = dt_grid[int(np.argmin(np.abs(dt_grid - (-dt_best))))]
    rmse_opp = best_by_dt.get(opp_dt, (rmse_best, pol_best, gamma_best))[0]
    sign_known = bool((rmse_opp - rmse_best) > 0.03)

    # Power-average +-1/6 octave: one noisy bin must not decide the corridor
    near = (f >= fc / 2.0 ** (1.0 / 6.0)) & (f <= fc * 2.0 ** (1.0 / 6.0))
    rho_at_fc = float(np.interp(fc, f, rho_all)) if not np.any(near) else float(np.clip(
        np.mean((pnorm - pinv)[near]) / max(float(np.mean(denom_cross[near])), 1e-30), -1.1, 1.1))
    norm_rho_fc = float(np.clip(rho_at_fc / max(gamma_best, 0.25), -1.0, 1.0))
    phase_mag_deg_fc = float(np.rad2deg(np.arccos(norm_rho_fc)))
    within_60 = phase_mag_deg_fc <= 60.0

    is_front = fc >= 300.0
    dt_ms = dt_best * 1000.0
    # Half a cycle of delay plus a polarity flip looks like no delay near fc, so a
    # magnitude-only fit cannot separate the two.
    half_cycle_ms = 500.0 / fc
    ambiguous_half_cycle = (abs(dt_ms) > 0.6 * half_cycle_ms) or (
        pol_best == -1 and abs(dt_ms) > 0.4 * half_cycle_ms)
    sub_trials = []
    if is_front:
        action = (
            'Keep FL/FR physical delays locked (never shift one front side to fix crossover phase). '
            'Fix phase with polarity, asymmetric acoustic XO, or crossover-band PEQ placement.'
        )
    elif within_60:
        action = 'Phase at the crossover is inside the 60 deg corridor: no delay or polarity change.'
    elif ambiguous_half_cycle:
        action = (
            'Phase at the crossover is outside the 60 deg corridor, but this fit cannot separate a polarity flip '
            'from about half a cycle of delay. Do not change the sub from this result: take timed sweeps of the '
            'sub and front mids and use `bass-trials`.'
        )
    else:
        flip = pol_best == -1
        delays = (dt_ms,) if sign_known else (abs(dt_ms), -abs(dt_ms))
        if abs(dt_ms) < 0.25:
            delays = (0.0,)
        sub_trials = [{'sub_delay_change_ms': round(d, 2), 'flip_sub_polarity': flip} for d in delays]
        action = 'Sub trials, one at a time, each re-measured before it is kept: ' + '; '.join(
            f"{t['sub_delay_change_ms']:+.2f} ms with sub polarity {'flipped' if flip else 'unchanged'}"
            for t in sub_trials) + '.'

    out = {
        'status': 'OK',
        'fc_hz': round(fc, 1),
        'electrical_fc_hz': round(fc_elec, 1),
        'acoustic_fc_hz': round(fc, 1),
        'energy_err_rms_db': round(e_rms_db, 3),
        'rho_p90': round(rho_p90, 3),
        'polarity': pol_best,
        'polarity_label': 'normal' if pol_best == 1 else 'inverted',
        'gamma_hat': round(gamma_best, 3),
        'residual_delay_ms': round(dt_ms, 3),
        'residual_delay_abs_ms': round(abs(dt_ms), 3),
        'sign_known': sign_known,
        'fit_rmse': round(rmse_best, 4),
        'opp_sign_rmse': round(rmse_opp, 4),
        'phase_abs_deg_at_fc': round(phase_mag_deg_fc, 1),
        'within_60_deg_corridor': within_60,
        'front_delay_locked': is_front,
        'uncorrelated_sub_mode': bool(uncorrelated_sub_mode),
        'ambiguous_half_cycle': bool(ambiguous_half_cycle),
        'sub_trials': sub_trials,
        'action': action,
    }
    if not is_front and uncorrelated_sub_mode:
        out['note'] = (
            'Stereo uncorrelated noise caps observable Front Mids + Sub coherence at cos(delta_phi_LR / 2); '
            'gamma_hat absorbs that ceiling automatically. Prefer correlated mono captures for sub/midbass phase.'
        )
    return out


def sub_phase_step_verify(
    freqs,
    before_norm_db,
    before_inv_db,
    after_norm_db,
    after_inv_db,
    fc_hz=72.0,
    before_sys_mono_db=None,
    after_sys_mono_db=None,
    before_sys_stereo_db=None,
    after_sys_stereo_db=None,
):
    """Resolve zero-loopback sub-to-midbass phase sign by comparing Normal vs
    Inverted captures before and after a single known phase-only step
    (e.g. sub 1st-order all-pass frequency shift or small sub delay step).

    A single magnitude-only flip pair cannot distinguish +phi from -phi because
    cos(phi) is even. Taking one reversible phase step breaks the symmetry
    directly from UMIK-1 MMM captures without a loopback or timing reference.
    """
    f = np.asarray(freqs, dtype=np.float64)
    fc = float(fc_hz)
    ni_before = _smooth_frac_oct(f, before_norm_db, frac=1.0 / 6.0) - _smooth_frac_oct(f, before_inv_db, frac=1.0 / 6.0)
    ni_after = _smooth_frac_oct(f, after_norm_db, frac=1.0 / 6.0) - _smooth_frac_oct(f, after_inv_db, frac=1.0 / 6.0)
    ni_after_12 = _smooth_frac_oct(f, after_norm_db, frac=1.0 / 12.0) - _smooth_frac_oct(f, after_inv_db, frac=1.0 / 12.0)

    def at(arr, hz):
        return float(np.interp(hz, f, arr))

    xo_band = (f >= fc * 0.90) & (f <= fc * 1.10)
    hi_band = (f >= max(fc * 1.10, 80.0)) & (f <= max(fc * 1.35, 95.0))
    b_fc, a_fc = at(ni_before, fc), at(ni_after, fc)
    swing_fc = a_fc - b_fc
    b_band = float(np.mean(ni_before[xo_band])) if np.any(xo_band) else b_fc
    a_band = float(np.mean(ni_after[xo_band])) if np.any(xo_band) else a_fc
    swing_band = a_band - b_band

    if swing_fc >= 1.0 and a_fc >= 0.8 and swing_band >= 0.8:
        verdict = 'PASS_SIGN_CONFIRMED'
        advice = (
            'Phase step moved crossover Normal-minus-Inverted decisively positive: '
            'phase direction is confirmed without loopback. Keep the phase step.'
        )
    elif swing_fc <= -1.0 or a_fc <= -1.5:
        verdict = 'FAIL_WRONG_DIRECTION'
        advice = (
            'Phase step degraded crossover summation (wrong direction): '
            'revert to the previous all-pass/delay setting.'
        )
    else:
        verdict = 'INCONCLUSIVE'
        advice = (
            'Crossover Normal-minus-Inverted change is small or ambiguous: '
            'repeat the Normal/Inverted pair once before keeping or reverting.'
        )

    out = {
        'status': verdict,
        'fc_hz': round(fc, 1),
        'norm_minus_inv_before_fc_db': round(b_fc, 2),
        'norm_minus_inv_after_fc_db': round(a_fc, 2),
        'norm_minus_inv_after_fc_1_12_db': round(at(ni_after_12, fc), 2),
        'swing_at_fc_db': round(swing_fc, 2),
        'xo_band_mean_before_db': round(b_band, 2),
        'xo_band_mean_after_db': round(a_band, 2),
        'xo_band_swing_db': round(swing_band, 2),
        'upper_band_mean_after_db': round(float(np.mean(ni_after[hi_band])), 2) if np.any(hi_band) else None,
        'profile_norm_minus_inv_after_db': {
            f'{hz:g}': round(at(ni_after, hz), 2) for hz in (63, 68, 72, 76, 80, 85, 90, 95, 100)
        },
        'advice': advice,
    }

    anc = (f >= 300.0) & (f <= 3000.0)
    if before_sys_stereo_db is not None and after_sys_stereo_db is not None:
        bs = _smooth_frac_oct(f, before_sys_stereo_db, frac=1.0 / 6.0)
        as_ = _smooth_frac_oct(f, after_sys_stereo_db, frac=1.0 / 6.0)
        vol_shift = float(np.median((as_ - bs)[anc])) if np.any(anc) else 0.0
        out['stereo_gain_at_fc_db'] = round(at(as_ - bs, fc) - vol_shift, 2)
        out['stereo_level_shift_db'] = round(vol_shift, 3)
        out['stereo_coupling_note'] = (
            'Shared L+R subwoofer feeds couple partially with FL/FR midbasses in stereo too; '
            'never assume a sub phase move leaves stereo summation unchanged.'
        )
    if before_sys_mono_db is not None and after_sys_mono_db is not None:
        bm = _smooth_frac_oct(f, before_sys_mono_db, frac=1.0 / 6.0)
        am = _smooth_frac_oct(f, after_sys_mono_db, frac=1.0 / 6.0)
        hf = (f >= 3000.0) & (f <= 12000.0)
        m_shift = float(np.median((am - bm)[hf])) if np.any(hf) else 0.0
        out['mono_gain_at_fc_db'] = round(at(am - bm, fc) - m_shift, 2)
        out['mono_level_shift_db'] = round(m_shift, 3)
    return out


# ---------------------------------------------------------------------------
# 2. Rank 1: De-embedded acoustic-target asymmetric XO synthesizer
# ---------------------------------------------------------------------------
def acoustic_xo_synthesize(
    freqs,
    mid_solo_db,
    ambient_db,
    cur_elec_H,
    fc_hz=2000.0,
    tweeter_fs_hz=1205.0,
    max_inv_db=18.0,
    min_snr_db=12.0,
    lambda_phi=20.0,
):
    """De-embed natural door-midbass roll-off (SNR-gated, +18 dB cap) and
    recommend Helix-native asymmetric midbass LPF settings targeting true
    acoustic LR24 summation at fc_hz (advisory only)."""
    f = np.asarray(freqs, dtype=np.float64)
    m_db = np.asarray(mid_solo_db, dtype=np.float64)
    amb = np.interp(np.log10(f), np.log10(f), np.asarray(ambient_db, dtype=np.float64))
    He = np.asarray(cur_elec_H, dtype=np.complex128)
    he_db = 20.0 * np.log10(np.maximum(np.abs(He), 1e-12))

    # Passband reference (400-900 Hz) for normalized de-embedding inversion cap
    pb_mask = (f >= 400.0) & (f <= 900.0)
    he_ref = float(np.median(he_db[pb_mask])) if np.any(pb_mask) else 0.0
    inv_gain_db = he_ref - he_db

    valid_mask = ((m_db - amb) >= min_snr_db) & (inv_gain_db <= max_inv_db)
    fit_mask = (f >= 600.0) & (f <= 5000.0) & valid_mask
    if np.count_nonzero(fit_mask) < 8:
        return {
            'status': 'INSUFFICIENT_SNR',
            'fc_hz': float(fc_hz),
            'valid_bins': int(np.count_nonzero(fit_mask)),
        }

    # Mask noise-floor / capped-inversion bins BEFORE smoothing so stopband
    # energy cannot bleed downward into the passband beaming fit.
    raw_db = _smooth_frac_oct_masked(f, m_db - he_db, valid_mask, frac=1.0 / 3.0)
    pb_valid = pb_mask & valid_mask
    raw_ref = float(np.median(raw_db[pb_valid])) if np.any(pb_valid) else (
        float(np.median(raw_db[pb_mask])) if np.any(pb_mask) else float(np.median(raw_db[fit_mask]))
    )
    raw_norm_db = raw_db - raw_ref

    # Parametric 2nd-order minimum-phase beaming roll-off fit
    f_fit = f[fit_mask]
    y_fit = raw_norm_db[fit_mask]
    best_beam = None
    for fb in np.geomspace(1100.0, 4500.0, 35):
        for qb in (0.45, 0.55, 0.65, 0.75, 0.90, 1.05):
            h_b = _biquad_lp2_H(f_fit, fb, qb)
            m_b = 20.0 * np.log10(np.maximum(np.abs(h_b), 1e-12))
            offset = float(np.median(y_fit - m_b))
            offset = float(np.clip(offset, -4.0, 4.0))
            err = float(np.mean((y_fit - (m_b + offset)) ** 2))
            if best_beam is None or err < best_beam[0]:
                best_beam = (err, float(fb), float(qb), offset)

    beam_mse, fb_opt, qb_opt, beam_off = best_beam
    H_mid_raw = _biquad_lp2_H(f, fb_opt, qb_opt) * (10.0 ** (beam_off / 20.0))

    # Ideal acoustic LR24 LP target at fc_hz
    H_targ = tunelib.crossover_H(f, 'lp', 'LR', 24, fc_hz)
    targ_mag = 20.0 * np.log10(np.maximum(np.abs(H_targ), 1e-12))
    targ_ph = np.angle(H_targ)

    xo_mask = (f >= 0.5 * fc_hz) & (f <= 2.5 * fc_hz)
    f_xo = f[xo_mask]
    hmr_xo = H_mid_raw[xo_mask]
    tmag_xo = targ_mag[xo_mask]
    tph_xo = targ_ph[xo_mask]
    # Weight highest around fc_hz
    w_xo = np.exp(-0.5 * (np.log2(f_xo / fc_hz) / 0.7) ** 2)
    w_xo /= np.sum(w_xo)

    brk_mask = f >= 2.5 * fc_hz
    candidates = []
    lp_grid = np.linspace(0.7 * fc_hz, 1.6 * fc_hz, 19)
    specs = [
        ('LR24', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'LR', 24, flp), None),
        ('BW18', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'BW', 18, flp), None),
        ('BW12', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'BW', 12, flp), None),
        ('LR12', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'LR', 12, flp), None),
    ]
    for q_sd in (0.45, 0.55, 0.65, 0.75, 0.85, 0.95, 1.05, 1.15):
        specs.append((f'Self-Define 12dB Q={q_sd:.2f}', lambda fx, flp, q=q_sd: _biquad_lp2_H(fx, flp, q), q_sd))

    for topo, fn, q_sd in specs:
        for flp in lp_grid:
            h_lp_xo = fn(f_xo, flp)
            h_ac_xo = hmr_xo * h_lp_xo
            mag_xo = 20.0 * np.log10(np.maximum(np.abs(h_ac_xo), 1e-12))
            # Optimal trim within +-2.5 dB
            trim = float(np.clip(np.sum(w_xo * (tmag_xo - mag_xo)), -2.5, 2.5))
            mag_err = (mag_xo + trim) - tmag_xo
            ph_err = np.angle(np.exp(1j * (np.angle(h_ac_xo) - tph_xo)))
            cost = float(np.sum(w_xo * (mag_err ** 2 + lambda_phi * (ph_err ** 2))))
            # Breakup guard past 2.5 * fc_hz
            brk_ok = True
            max_brk_db = -99.0
            if np.any(brk_mask):
                h_ac_brk = H_mid_raw[brk_mask] * fn(f[brk_mask], flp) * (10.0 ** (trim / 20.0))
                max_brk_db = float(np.max(20.0 * np.log10(np.maximum(np.abs(h_ac_brk), 1e-12))))
                brk_ok = max_brk_db <= -12.0
            candidates.append((brk_ok, cost, topo, float(flp), trim, q_sd, max_brk_db, float(np.interp(fc_hz, f_xo, np.rad2deg(ph_err)))))

    # Prefer breakup-safe candidates; compare against symmetric LR24 @ fc
    safe = [c for c in candidates if c[0]]
    pool = safe if safe else candidates
    pool.sort(key=lambda c: c[1])
    best = pool[0]

    # Evaluate symmetric LR24 @ fc for comparison
    sym_h_xo = hmr_xo * tunelib.crossover_H(f_xo, 'lp', 'LR', 24, fc_hz)
    sym_mag = 20.0 * np.log10(np.maximum(np.abs(sym_h_xo), 1e-12))
    sym_ph_fc = float(np.interp(fc_hz, f_xo, np.rad2deg(np.angle(np.exp(1j * (np.angle(sym_h_xo) - tph_xo))))))
    sym_cost = float(np.sum(w_xo * ((sym_mag - tmag_xo) ** 2 + lambda_phi * (np.angle(np.exp(1j * (np.angle(sym_h_xo) - tph_xo))) ** 2))))

    tw_fs_ok = fc_hz >= (1.8 * float(tweeter_fs_hz))
    warnings = []
    if not tw_fs_ok:
        warnings.append(
            f'Target tweeter HPF {fc_hz:.0f} Hz is below 1.8x Fs ({1.8 * tweeter_fs_hz:.0f} Hz).'
        )
    if not safe:
        warnings.append('No candidate cleared the -12 dB breakup guard past 2.5*fc.')

    return {
        'status': 'OK',
        'advisory_only': True,
        'fc_hz': float(fc_hz),
        'tweeter_fs_hz': float(tweeter_fs_hz),
        'tweeter_hpf_safe': tw_fs_ok,
        'beaming_model': {
            'fb_hz': round(fb_opt, 1),
            'qb': round(qb_opt, 3),
            'beam_off_db': round(beam_off, 2),
            'fit_rmse_db': round(math.sqrt(beam_mse), 2),
            'raw_loss_at_fc_db': round(float(np.interp(fc_hz, f, 20.0 * np.log10(np.maximum(np.abs(H_mid_raw), 1e-12)))), 2),
        },
        'recommended_mid_lpf': {
            'topology': best[2],
            'lp_hz': round(best[3], 0),
            'gain_trim_db': round(best[4], 2),
            'self_define_q': best[5],
            'phase_err_at_fc_deg': round(best[7], 1),
            'max_above_2p5fc_db': round(best[6], 2),
            'breakup_guard_pass': bool(best[0]),
            'cost': round(best[1], 3),
        },
        'symmetric_lr24_baseline': {
            'lp_hz': float(fc_hz),
            'phase_err_at_fc_deg': round(sym_ph_fc, 1),
            'cost': round(sym_cost, 3),
        },
        'warnings': warnings,
    }


# ---------------------------------------------------------------------------
# 3. Rank 3: Crossover-band min-phase PEQ co-screen & all-pass guard
# ---------------------------------------------------------------------------
def xo_peq_phase_screen(
    freqs,
    p_a_db,
    p_b_db,
    cand_eq_a_H,
    cand_eq_b_H,
    fc_hz,
    rho,
    gamma_hat,
    sign_known=False,
    signed_phase_rad=None,
):
    """Evaluate minimum-phase PEQ rotation inside [0.5*fc, 2.0*fc].

    When sign_known is False, checks both +delta_phi_0 and -delta_phi_0
    (minimax) and flags phase differentials >15 deg inside [0.7*fc, 1.4*fc]
    whenever baseline |delta_phi_0| > 35 deg.
    """
    f = np.asarray(freqs, dtype=np.float64)
    pa = _db_to_power(p_a_db)
    pb = _db_to_power(p_b_db)
    ha = np.asarray(cand_eq_a_H, dtype=np.complex128)
    hb = np.asarray(cand_eq_b_H, dtype=np.complex128)
    rho_arr = np.asarray(rho, dtype=np.float64)
    g = float(np.clip(gamma_hat, 0.25, 1.0))

    if sign_known and signed_phase_rad is not None:
        phi0 = np.asarray(signed_phase_rad, dtype=np.float64)
        signs = [1.0]
    else:
        phi0 = np.arccos(np.clip(rho_arr / g, -1.0, 1.0))
        signs = [1.0, -1.0]

    dphi_eq = np.angle(ha / np.where(np.abs(hb) > 1e-12, hb, 1e-12))
    dphi_eq_deg = np.rad2deg(np.angle(np.exp(1j * dphi_eq)))

    band = (f >= 0.5 * fc_hz) & (f <= 2.0 * fc_hz)
    tight = (f >= 0.7 * fc_hz) & (f <= 1.4 * fc_hz)

    pa_p = pa * (np.abs(ha) ** 2)
    pb_p = pb * (np.abs(hb) ** 2)
    p_base = pa + pb + 2.0 * np.sqrt(pa * pb) * g * np.cos(phi0)
    worst_delta_db = 99.0
    for sgn in signs:
        p_pred = pa_p + pb_p + 2.0 * np.sqrt(pa_p * pb_p) * g * np.cos(sgn * phi0 + dphi_eq)
        # Pure-phase delta (remove magnitude-only effect by comparing against dphi_eq=0)
        p_mag_only = pa_p + pb_p + 2.0 * np.sqrt(pa_p * pb_p) * g * np.cos(sgn * phi0)
        delta_db = 10.0 * np.log10(np.maximum(p_pred, 1e-30) / np.maximum(p_mag_only, 1e-30))
        if np.any(band):
            worst_delta_db = min(worst_delta_db, float(np.min(delta_db[band])))

    max_eq_dphi_tight_deg = float(np.max(np.abs(dphi_eq_deg[tight]))) if np.any(tight) else 0.0
    max_base_phi_deg = float(np.max(np.abs(np.rad2deg(phi0[tight])))) if np.any(tight) else 0.0
    minimax_violated = (not sign_known) and (max_base_phi_deg > 35.0) and (max_eq_dphi_tight_deg > 15.0)

    return {
        'status': 'WARN' if (minimax_violated or worst_delta_db < -1.0) else 'OK',
        'fc_hz': float(fc_hz),
        'sign_known': bool(sign_known),
        'worst_pure_phase_delta_db': round(worst_delta_db, 2) if worst_delta_db < 90 else 0.0,
        'max_eq_phase_diff_deg_tight': round(max_eq_dphi_tight_deg, 1),
        'max_baseline_phase_deg_tight': round(max_base_phi_deg, 1),
        'minimax_violation': bool(minimax_violated),
    }


def allpass_lateralization_guard(channel_role, order, f0_hz, q=0.707, paired_lr=False):
    """Enforce Moller et al. (JAES 2007) 35 us unilateral lateralization limit
    and Audiofrog mono-subwoofer Q=0.5-0.707 ceiling."""
    role = str(channel_role).lower()
    order = int(order)
    f0 = float(f0_hz)
    qv = float(q)
    if order not in (1, 2):
        raise ValueError(f'All-pass order must be 1 or 2, got {order}')
    if f0 <= 0.0 or qv <= 0.0:
        raise ValueError('f0_hz and q must be positive')

    if order == 1:
        tau_lf_s = 1.0 / (math.pi * f0)
        tau_peak_s = tau_lf_s
    else:
        tau_lf_s = 1.0 / (math.pi * f0 * qv)
        tau_peak_s = (2.0 * qv) / (math.pi * f0)

    tau_lf_us = tau_lf_s * 1e6
    tau_peak_ms = tau_peak_s * 1e3
    is_sub = 'sub' in role

    if is_sub:
        if order == 2 and not (0.5 <= qv <= 0.707 + 1e-6):
            return {
                'allowed': False,
                'reason': f'Mono subwoofer 2nd-order all-pass Q={qv:.3f} outside 0.5-0.707 (keeps cumulative group delay near ~1 cycle).',
                'tau_lf_us': round(tau_lf_us, 1),
                'tau_peak_ms': round(tau_peak_ms, 3),
            }
        return {
            'allowed': True,
            'reason': 'Mono subwoofer has no L/R ITD mismatch; use explicit EQ-slot APF (not opaque P= slider) after polarity/XO/delay.',
            'tau_lf_us': round(tau_lf_us, 1),
            'tau_peak_ms': round(tau_peak_ms, 3),
        }

    if not paired_lr and tau_lf_us > 35.0:
        return {
            'allowed': False,
            'reason': f'Unilateral {order}st/2nd-order APF at {f0:.0f} Hz adds {tau_lf_us:.0f} us LF delay (>35 us Moller lateralization ceiling).',
            'tau_lf_us': round(tau_lf_us, 1),
            'tau_peak_ms': round(tau_peak_ms, 3),
        }
    if paired_lr and tau_peak_ms > 0.5:
        return {
            'allowed': False,
            'reason': f'Matched L/R dual APF peak group delay {tau_peak_ms:.3f} ms exceeds 0.50 ms ceiling.',
            'tau_lf_us': round(tau_lf_us, 1),
            'tau_peak_ms': round(tau_peak_ms, 3),
        }
    return {
        'allowed': True,
        'reason': 'Within Moller 35 us lateralization and 0.50 ms peak group-delay guardrails.',
        'tau_lf_us': round(tau_lf_us, 1),
        'tau_peak_ms': round(tau_peak_ms, 3),
    }


# ---------------------------------------------------------------------------
# 4. Rank 4: Anti-over-EQ Cam-scale ripple & phase-roughness regularizer
# ---------------------------------------------------------------------------
def bucklein_asymmetric_loss(err_db, freqs=None, peak_weight=1.8):
    """Buecklein (JAES 1981) peak-weighted squared error (peaks > dips above 300 Hz)."""
    e = np.asarray(err_db, dtype=np.float64)
    if freqs is not None:
        f = np.asarray(freqs, dtype=np.float64)
        w = np.where((f > 300.0) & (e > 0.0), float(peak_weight), 1.0)
    else:
        w = np.where(e > 0.0, float(peak_weight), 1.0)
    return float(np.mean(w * (e ** 2)))


def eq_health_audit(peqs, fs=96000.0, shelves=None, apfs=None):
    """Audit a PEQ chain for over-EQ artifacts: Cam-scale direct-sound ripple,
    opposite-sign ping-pong pairs, frequency-banded Q limits, causal positive
    midrange group delay (<=1.60 ms; negative GD from causal minimum-phase cuts
    produces zero pre-ringing and is reported separately), cumulative filter dig
    (>24 dB above 250 Hz), and optional advisory excess-phase APF reporting.

    Smooth broadband voicing shelves are passed via `shelves` and intentionally
    exempted from ripple and cumulative-dig budgets.
    """
    active = [(float(f), float(q), float(g)) for f, q, g in (peqs or []) if abs(float(g)) > 1e-6]
    cam_grid = np.linspace(float(_hz_to_cam(250.0)), float(_hz_to_cam(10000.0)), 400)
    f_cam = _cam_to_hz(cam_grid)
    d_cam = float(cam_grid[1] - cam_grid[0])

    H_eq = np.ones_like(f_cam, dtype=np.complex128)
    for f0, q0, g0 in active:
        H_eq *= tunelib.peaking_H(f_cam, f0, q0, g0, fs=fs)
    mag_db = 20.0 * np.log10(np.maximum(np.abs(H_eq), 1e-12))

    # Total variation in dB/Cam across 250 Hz - 10 kHz
    tv_cam = float(np.sum(np.abs(np.diff(mag_db))) / (cam_grid[-1] - cam_grid[0]))

    # 3-Cam sliding peak-to-valley ripple
    win = max(2, int(round(3.0 / d_cam)))
    pv_3cam = 0.0
    for i in range(0, len(mag_db) - win + 1):
        seg = mag_db[i:i + win]
        pv_3cam = max(pv_3cam, float(np.max(seg) - np.min(seg)))

    # Midrange PEQ group delay (500-4000 Hz): separate positive (boost/post-ringing)
    # from negative (causal minimum-phase cuts: zero pre-ringing, cancels modal GD).
    f_gd = np.geomspace(500.0, 4000.0, 400)
    gd_ms = _peq_group_delay_ms(f_gd, active, fs=fs)
    max_mid_gd_ms = float(np.max(np.abs(gd_ms))) if len(gd_ms) else 0.0
    max_pos_mid_gd_ms = float(np.max(np.maximum(gd_ms, 0.0))) if len(gd_ms) else 0.0
    max_neg_mid_gd_ms = float(np.max(np.maximum(-gd_ms, 0.0))) if len(gd_ms) else 0.0

    # Optional advisory excess-phase all-pass summary (never auto-fails legacy APFs)
    apf_max_pos_gd_ms = 0.0
    apf_max_lf_delay_us = 0.0
    apf_advisories = []
    for ap in (apfs or []):
        if len(ap) < 2:
            continue
        kind, f0 = str(ap[0]).lower(), float(ap[1])
        q0 = float(ap[2]) if len(ap) > 2 and ap[2] is not None else 0.707
        if f0 <= 0.0:
            continue
        if '2' in kind:
            # 2nd-order APF: peak GD ~ 2*Q / (pi * f0), LF phase delay = 2 / (2*pi*f0*Q)
            pk_gd = (2.0 * q0 / (math.pi * f0)) * 1000.0
            lf_us = (2.0 / (2.0 * math.pi * f0 * max(q0, 1e-6))) * 1e6
            apf_max_pos_gd_ms = max(apf_max_pos_gd_ms, pk_gd)
            apf_max_lf_delay_us = max(apf_max_lf_delay_us, lf_us)
            if pk_gd > 1.60 or lf_us > 35.0:
                apf_advisories.append({
                    'kind': kind,
                    'f_hz': round(f0, 1),
                    'q': round(q0, 2),
                    'peak_gd_ms': round(pk_gd, 2),
                    'lf_delay_us': round(lf_us, 1),
                    'note': 'Verify coherent L+R phase with timed sweeps before changing or disabling; legacy high-Q APFs often cancel a 180-deg cabin reflection wrap.',
                })
        else:
            pk_gd = (1.0 / (math.pi * f0)) * 1000.0
            apf_max_pos_gd_ms = max(apf_max_pos_gd_ms, pk_gd)

    # Opposite-sign ping-pong pairs (>350 Hz, <0.55 oct, both |g| >= 2.0 dB)
    sorted_peqs = sorted(active, key=lambda x: x[0])
    ping_pong = []
    for a, b in zip(sorted_peqs, sorted_peqs[1:]):
        if a[0] > 350.0 and b[0] > 350.0 and (a[2] * b[2] < 0.0):
            if abs(a[2]) >= 2.0 and abs(b[2]) >= 2.0:
                spacing = abs(math.log2(b[0] / a[0]))
                if spacing < 0.55:
                    ping_pong.append({'f1_hz': a[0], 'g1_db': a[2], 'f2_hz': b[0], 'g2_db': b[2], 'spacing_oct': round(spacing, 3)})

    # Frequency-banded Q checks
    q_violations = []
    for f0, q0, g0 in active:
        if f0 < 250.0:
            if g0 < 0 and q0 > 8.0:
                q_violations.append({'f_hz': f0, 'q': q0, 'g_db': g0, 'limit': 8.0, 'band': '<250Hz'})
            elif g0 > 0 and q0 > 3.0:
                q_violations.append({'f_hz': f0, 'q': q0, 'g_db': g0, 'limit': 3.0, 'band': '<250Hz boost'})
        elif f0 <= 2000.0:
            limit = 3.0 if g0 > 0 else 4.5
            if q0 > limit:
                q_violations.append({'f_hz': f0, 'q': q0, 'g_db': g0, 'limit': limit, 'band': '300-2000Hz'})
        else:
            limit = 2.5
            if q0 > limit:
                q_violations.append({'f_hz': f0, 'q': q0, 'g_db': g0, 'limit': limit, 'band': '>2000Hz'})

    cum_dig_total_db = float(sum(abs(g) for _f, _q, g in active))
    cum_dig_above_250_db = float(sum(abs(g) for f0, _q, g in active if f0 >= 250.0))
    flags = []
    if tv_cam > 2.0:
        flags.append('FAIL_TV_CAM')
    elif tv_cam > 1.5:
        flags.append('WARN_TV_CAM')
    if pv_3cam > 6.5:
        flags.append('FAIL_PV_3CAM')
    elif pv_3cam > 4.0:
        flags.append('WARN_PV_3CAM')
    if max_pos_mid_gd_ms > 1.60:
        flags.append('FAIL_MID_GROUP_DELAY')
    if ping_pong:
        flags.append('PING_PONG_PAIRS')
    if cum_dig_above_250_db > 24.0:
        flags.append('WARN_CUMULATIVE_DIG')
    if q_violations:
        flags.append('Q_LIMIT_VIOLATIONS')
    if apf_advisories:
        flags.append('INFO_LEGACY_APF_EXCESS_PHASE')

    status = 'FAIL' if any(fl.startswith('FAIL_') or fl == 'PING_PONG_PAIRS' for fl in flags) else ('WARN' if any(fl.startswith('WARN_') or fl == 'Q_LIMIT_VIOLATIONS' for fl in flags) else 'OK')
    return {
        'status': status,
        'active_peq_count': len(active),
        'exempt_shelf_count': len(shelves or []),
        'tv_cam_db_per_cam': round(tv_cam, 3),
        'pv_3cam_db': round(pv_3cam, 2),
        'max_mid_gd_ms': round(max_mid_gd_ms, 3),
        'max_pos_mid_gd_ms': round(max_pos_mid_gd_ms, 3),
        'max_neg_mid_gd_ms': round(max_neg_mid_gd_ms, 3),
        'apf_max_pos_gd_ms': round(apf_max_pos_gd_ms, 2),
        'apf_max_lf_delay_us': round(apf_max_lf_delay_us, 1),
        'apf_advisories': apf_advisories,
        'cumulative_dig_db': round(cum_dig_above_250_db, 2),
        'cumulative_dig_above_250_db': round(cum_dig_above_250_db, 2),
        'cumulative_dig_total_db': round(cum_dig_total_db, 2),
        'ping_pong_pairs': ping_pong,
        'q_violations': q_violations,
        'flags': flags,
    }


def clean_slate_peq_rehab(
    freqs,
    raw_driver_db,
    target_db,
    ambient_db=None,
    measured_db=None,
    role='midbass/mid',
    passband_hz=(100.0, 2000.0),
    fc_hz=None,
    max_bands=7,
    fs=96000.0,
    max_boost_db=3.0,
    symmetric_hf=False,
):
    """Build a lean, health-checked clean-slate PEQ bank from scratch.

    Iteratively allocates up to `max_bands` Helix-valid PEQs (1 Hz steps,
    0.25 dB gain steps) minimizing ERB-smoothed Buecklein (1.8x peak-weighted)
    error against `target_db` while strictly keeping `eq_health_audit` OK.
    When `measured_db` is provided, the >=12 dB SNR gate is evaluated on the
    actual measured SPL rather than the de-embedded curve.
    """
    f = np.asarray(freqs, dtype=np.float64)
    raw = np.asarray(raw_driver_db, dtype=np.float64)
    targ = np.asarray(target_db, dtype=np.float64)
    lo_hz, hi_hz = float(passband_hz[0]), float(passband_hz[1])
    mask = (f >= lo_hz) & (f <= hi_hz)
    if ambient_db is not None:
        amb = np.asarray(ambient_db, dtype=np.float64)
        snr_src = raw if measured_db is None else np.asarray(measured_db, dtype=np.float64)
        mask &= (snr_src - amb) >= 12.0
    if np.count_nonzero(mask) < 6:
        return {
            'status': 'INSUFFICIENT_SNR',
            'peqs': [],
            'band_count': 0,
            'erb_rms_before_db': None,
            'erb_rms_after_db': None,
            'improvement_db': 0.0,
            'health': eq_health_audit([], fs=fs),
        }

    is_tw = 'tw' in str(role).lower()
    is_sub = 'sub' in str(role).lower()

    def eval_curve_err(peqs_list):
        H = np.ones_like(f, dtype=np.complex128)
        for f0, q0, g0 in peqs_list:
            H *= tunelib.peaking_H(f, f0, q0, g0, fs=fs)
        cur = raw + 20.0 * np.log10(np.maximum(np.abs(H), 1e-12))
        off = float(np.median((cur - targ)[mask]))
        err_sm = tunelib.erb_smooth(f, cur - off - targ)
        return err_sm, float(np.sqrt(np.mean(err_sm[mask] ** 2))), bucklein_asymmetric_loss(err_sm[mask], f[mask], peak_weight=1.8)

    def max_q_for(f0, g0):
        if f0 > 4500.0 and not symmetric_hf:
            return 0.8
        if f0 < 250.0:
            return 2.5 if g0 > 0 else 6.0
        if f0 <= 2000.0:
            return 2.5 if g0 > 0 else 4.0
        return 2.2

    def health_ok(cand_peqs):
        h = eq_health_audit(cand_peqs, fs=fs)
        return (
            h['status'] == 'OK'
            and h['pv_3cam_db'] <= 5.0
            and h['tv_cam_db_per_cam'] <= 1.5
            and h['max_mid_gd_ms'] <= 0.60
            and h['cumulative_dig_above_250_db'] <= 24.0
            and not h['ping_pong_pairs']
            and not h['q_violations']
        )

    err0, rms0, loss0 = eval_curve_err([])
    peqs = []
    cur_rms = rms0
    cur_loss = loss0
    cur_err = err0

    # Candidate centre grid across passband (~1/6-oct spacing, rounded to 1 Hz)
    cand_freqs = np.unique(np.round(np.geomspace(max(20.0, lo_hz), min(18000.0, hi_hz), 48)))

    for _step in range(int(max_bands)):
        # Shortlist up to 10 most prominent error peaks/dips to keep search fast & clean
        f_mask_vals = []
        for cf in cand_freqs:
            e_cf = float(np.interp(cf, f, cur_err))
            f_mask_vals.append((abs(e_cf), float(cf), e_cf))
        f_mask_vals.sort(key=lambda x: x[0], reverse=True)
        shortlist = f_mask_vals[:10]

        best = None
        for _mag, cf, e_cf in shortlist:
            if abs(e_cf) < 0.75:
                continue
            # Propose corrective sign (cut peak if e_cf > 0, boost dip if e_cf < 0)
            if e_cf > 0:
                max_g = -min(12.0, round(abs(e_cf) * 1.2 * 4.0) / 4.0)
                g_steps = sorted({round(v * 4.0) / 4.0 for v in np.linspace(-1.0, max_g, 5) if -12.0 <= v <= -0.5})
                q_cap = max_q_for(cf, -1.0)
                q_grid = sorted({q for q in (0.7, 1.0, 1.5, 2.2, 3.0, 4.0, 6.0) if q <= q_cap})
            else:
                if is_tw and fc_hz is not None and cf < float(fc_hz):
                    continue
                if is_sub and cf > 0.85 * hi_hz:
                    continue
                if float(max_boost_db) <= 0.0:
                    continue
                # Avoid stacking multiple same-sign boosts inside 0.35 oct (prevents chasing a dip/XO knee)
                if any(g0 > 0 and abs(math.log2(cf / f0)) < 0.35 for f0, _q0, g0 in peqs):
                    continue
                cap_b = min(float(max_boost_db), round(abs(e_cf) * 0.9 * 4.0) / 4.0)
                if cap_b < 0.5:
                    continue
                g_steps = sorted({round(v * 4.0) / 4.0 for v in np.linspace(0.5, cap_b, 4) if 0.5 <= v <= float(max_boost_db)})
                q_cap = max_q_for(cf, 1.0)
                q_grid = sorted({q for q in (0.7, 1.0, 1.5, 2.2, 2.5) if q <= q_cap})
            if not q_grid:
                continue
            # Also avoid duplicate same-sign cuts stacked within 0.20 oct
            if e_cf > 0 and any(g0 < 0 and abs(math.log2(cf / f0)) < 0.20 for f0, _q0, g0 in peqs):
                continue

            for qv in q_grid:
                for gv in g_steps:
                    cand_peqs = peqs + [(float(cf), float(qv), float(gv))]
                    if is_sub and cf < 250.0:
                        pass
                    if not health_ok(cand_peqs):
                        continue
                    c_err, c_rms, c_loss = eval_curve_err(cand_peqs)
                    if c_loss < cur_loss and (best is None or c_loss < best[0]):
                        best = (c_loss, c_rms, c_err, (float(cf), float(qv), float(gv)))

        if best is None or (cur_rms - best[1]) < 0.10:
            break
        cur_loss, cur_rms, cur_err, chosen = best
        peqs.append(chosen)

    final_health = eq_health_audit(peqs, fs=fs)
    return {
        'status': 'OK',
        'role': role,
        'passband_hz': [lo_hz, hi_hz],
        'peqs': [{'f_hz': f0, 'q': q0, 'g_db': g0} for f0, q0, g0 in peqs],
        'band_count': len(peqs),
        'erb_rms_before_db': round(rms0, 2),
        'erb_rms_after_db': round(cur_rms, 2),
        'improvement_db': round(rms0 - cur_rms, 2),
        'health': final_health,
    }


# ---------------------------------------------------------------------------
# 5. Rank 5: Duplex-theory frequency-segmented L/R matching audit
# ---------------------------------------------------------------------------
def duplex_lr_audit(freqs, fl_db, fr_db, fl_peqs=None, fr_peqs=None):
    """Frequency-segmented L/R matching schedule grounded in Duplex theory."""
    f = np.asarray(freqs, dtype=np.float64)
    fl = np.asarray(fl_db, dtype=np.float64)
    fr = np.asarray(fr_db, dtype=np.float64)

    schedule = [
        ('80-250 Hz', 80.0, 250.0, 1.0 / 6.0, 2.5, 'Cabin modes + summing'),
        ('250-2500 Hz', 250.0, 2500.0, 1.0 / 6.0, 1.5, 'Primary phantom-center lock (ITD + emerging ILD)'),
        ('2500-4500 Hz', 2500.0, 4500.0, 1.0 / 3.0, 2.0, 'Smooth 1/3-oct envelope only'),
        ('4500-20000 Hz', 4500.0, 20000.0, 1.0, 2.0, 'Broadband tilt only; no narrow asymmetric PEQ'),
    ]
    bands = []
    for name, lo, hi, frac, tol_db, role in schedule:
        sm_l = _smooth_frac_oct(f, fl, frac=frac)
        sm_r = _smooth_frac_oct(f, fr, frac=frac)
        m = (f >= lo) & (f <= hi)
        if not np.any(m):
            continue
        diff = sm_l[m] - sm_r[m]
        rms = float(np.sqrt(np.mean(diff ** 2)))
        mx = float(np.max(np.abs(diff)))
        bands.append({
            'band': name,
            'role': role,
            'smoothing_oct': round(frac, 3),
            'rms_diff_db': round(rms, 2),
            'max_abs_diff_db': round(mx, 2),
            'tol_db': tol_db,
            'pass': rms <= tol_db,
        })

    # Detect asymmetric narrowband PEQs (Q > 0.8) above 4.5 kHz
    asym_hf = []
    lp_list = [(round(float(fq), 1), round(float(q), 2), round(float(g), 2)) for fq, q, g in (fl_peqs or []) if float(fq) > 4500.0 and float(q) > 0.8 and abs(float(g)) > 0.1]
    rp_list = [(round(float(fq), 1), round(float(q), 2), round(float(g), 2)) for fq, q, g in (fr_peqs or []) if float(fq) > 4500.0 and float(q) > 0.8 and abs(float(g)) > 0.1]
    for fq, q, g in lp_list:
        matched = any(abs(math.log2(rf / fq)) < 0.08 and abs(rq - q) < 0.4 and abs(rg - g) < 0.75 for rf, rq, rg in rp_list)
        if not matched:
            asym_hf.append({'side': 'FL', 'f_hz': fq, 'q': q, 'g_db': g})
    for fq, q, g in rp_list:
        matched = any(abs(math.log2(lf / fq)) < 0.08 and abs(lq - q) < 0.4 and abs(lg - g) < 0.75 for lf, lq, lg in lp_list)
        if not matched:
            asym_hf.append({'side': 'FR', 'f_hz': fq, 'q': q, 'g_db': g})

    return {
        'status': 'WARN' if (asym_hf or any(not b['pass'] for b in bands)) else 'OK',
        'bands': bands,
        'asymmetric_hf_peqs_above_4k5': asym_hf,
    }


# ---------------------------------------------------------------------------
# 6. Rank 6: Measured road-noise ERB-masking & ISO 226 daily voicing
# ---------------------------------------------------------------------------
def road_noise_masking_voicing(
    freqs,
    road_noise_db,
    system_sum_db,
    cruise_spl_dba=78.0,
    speed_tag='60-80kmh',
    sub_compression_db=0.0,
):
    """Compute a non-bloated daily-driving voicing offset from measured cabin
    Road Noise using 39 1-Cam ERB bands, Raemoe/Vaelimaeki spreading, and
    ISO 226:2003 equal-loudness delta."""
    f = np.asarray(freqs, dtype=np.float64)
    rn_db = np.asarray(road_noise_db, dtype=np.float64)
    ss_db = np.asarray(system_sum_db, dtype=np.float64)

    # Approximate broadband dBA of road noise (coarse A-weighting curve)
    f2 = f * f
    ra = (12194.0 ** 2 * f2 * f2) / (
        (f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2)
    )
    a_wt_db = 20.0 * np.log10(np.maximum(ra, 1e-12)) + 2.0
    # Convert log-grid point density to 1/48-oct energy-integrated broadband dBA
    pts_per_oct = (len(f) - 1) / max(math.log2(f[-1] / f[0]), 1e-6)
    norm_1_48_db = 10.0 * math.log10(max(pts_per_oct / 48.0, 1e-6))
    rn_a_db = 10.0 * np.log10(np.maximum(np.sum(_db_to_power(rn_db + a_wt_db)), 1e-30)) - norm_1_48_db

    warnings = []
    if str(speed_tag).lower() == 'idle':
        warnings.append('Road Noise tagged idle-only: misses 60-300 Hz tire/pavement masking energy.')
    if rn_a_db < 60.0:
        warnings.append(f'Estimated Road Noise {rn_a_db:.1f} dBA < 60 dBA; verify UMIK-1 Sens Factor calibration or capture speed.')

    # 39 contiguous 1-Cam ERB bands from 20 Hz to 16 kHz
    cam_edges = np.linspace(float(_hz_to_cam(20.0)), float(_hz_to_cam(16000.0)), 40)
    cam_c = 0.5 * (cam_edges[:-1] + cam_edges[1:])
    fc_erb = _cam_to_hz(cam_c)

    # Scale System Sum to nominal cruise SPL
    ss_a_raw = 10.0 * np.log10(np.maximum(np.sum(_db_to_power(ss_db + a_wt_db)), 1e-30)) - norm_1_48_db
    ss_cal_db = ss_db + (float(cruise_spl_dba) - ss_a_raw)

    l_noise = np.zeros(39, dtype=np.float64)
    l_music = np.zeros(39, dtype=np.float64)
    tonal_offset = np.zeros(39, dtype=np.float64)
    for b in range(39):
        lo, hi = _cam_to_hz(cam_edges[b]), _cam_to_hz(cam_edges[b + 1])
        hi = max(hi, lo * 1.0001)
        n_bins_48 = 48.0 * math.log2(hi / lo)
        m = (f >= lo) & (f < hi)
        if not np.any(m):
            idx = int(np.argmin(np.abs(f - fc_erb[b])))
            l_noise[b] = rn_db[idx] + 10.0 * math.log10(max(n_bins_48, 1e-6))
            l_music[b] = ss_cal_db[idx] + 10.0 * math.log10(max(n_bins_48, 1e-6))
        else:
            p_n = _db_to_power(rn_db[m])
            p_m = _db_to_power(ss_cal_db[m])
            # Energy integrated across exact number of 1/48-oct bins in this ERB band
            l_noise[b] = 10.0 * np.log10(np.maximum(np.mean(p_n) * n_bins_48, 1e-30))
            l_music[b] = 10.0 * np.log10(np.maximum(np.mean(p_m) * n_bins_48, 1e-30))
            # Spectral flatness tonality check (geometric mean / arithmetic mean)
            sfm_db = 10.0 * np.log10(max(float(np.exp(np.mean(np.log(np.maximum(p_n, 1e-30))))) / max(float(np.mean(p_n)), 1e-30), 1e-12))
            alpha_m = min(sfm_db / -60.0, 1.0)
            nu_b = b + 1.0
            tonal_offset[b] = alpha_m * (14.5 + nu_b) + (1.0 - alpha_m) * 5.5

    # Two-slope auditory spreading (Raemoe & Vaelimaeki)
    l_spread = np.full(39, -100.0, dtype=np.float64)
    for j in range(39):
        lm = l_noise[j]
        up_slope = min(-5.0, -27.0 + 0.37 * max(lm - 40.0, 0.0))
        for i in range(39):
            d_nu = (cam_c[i] - cam_c[j]) / 1.35
            att = (-27.0 * abs(d_nu)) if d_nu < 0 else (up_slope * d_nu)
            l_spread[i] = max(l_spread[i], lm + att)
    l_mask = l_spread - np.where(tonal_offset > 0, tonal_offset, 5.5)

    # Complete masking recovery + Moore & Glasberg partial loudness + ISO 226 1 kHz-anchored delta
    delta_unmask = 0.65 * np.maximum(0.0, (l_mask + 2.0) - l_music)
    lf_erb = np.log10(np.clip(fc_erb, _ISO226_FREQS[0], _ISO226_FREQS[-1]))
    lf_tab = np.log10(_ISO226_FREQS)
    af_erb = np.interp(lf_erb, lf_tab, _ISO226_AF)
    tf_erb = np.interp(lf_erb, lf_tab, _ISO226_TF)
    e_s = np.power(10.0, np.clip(l_music, -60.0, 140.0) / 10.0)
    e_m = np.power(10.0, np.clip(l_mask, -60.0, 140.0) / 10.0)
    e_tn = np.power(10.0, np.clip(tf_erb, -60.0, 140.0) / 10.0)
    e_req = np.maximum(
        np.power(
            np.maximum(np.power(e_s, af_erb) - np.power(e_tn, af_erb), 0.0) + np.power(e_m, af_erb),
            1.0 / af_erb,
        ) - e_m,
        e_s,
    )
    delta_part = 0.55 * 10.0 * np.log10(np.maximum(e_req, 1e-30) / np.maximum(e_s, 1e-30))
    delta_comb = np.maximum(delta_unmask, delta_part)

    idx_1k = int(np.argmin(np.abs(fc_erb - 1000.0)))
    delta_iso = (_iso226_spl(fc_erb, cruise_spl_dba) - _iso226_spl(1000.0, cruise_spl_dba)) - (
        _iso226_spl(fc_erb, 82.0) - _iso226_spl(1000.0, 82.0)
    )
    delta_mask = np.maximum(0.0, delta_comb - delta_comb[idx_1k])
    raw_offset = delta_mask + 0.30 * delta_iso

    # Anti-mud notch at 200 Hz, 4th-order LP gate at 450 Hz, cap at +5.0 dB (reduced if sub compresses)
    anti_mud = 1.0 - 0.70 * np.exp(-0.5 * (np.log2(fc_erb / 200.0) / 0.50) ** 2)
    lp_gate = 1.0 / (1.0 + (fc_erb / 450.0) ** 8)
    cap_db = max(1.0, 5.0 + min(0.0, float(sub_compression_db)))
    bass_lift = np.clip(raw_offset * anti_mud * lp_gate, 0.0, cap_db)

    # Ear-canal fatigue trim around 3.5 kHz
    fatigue = np.clip(-0.22 * max(0.0, float(cruise_spl_dba) - 74.0) * np.exp(-0.5 * (np.log2(fc_erb / 3500.0) / 0.75) ** 2), -1.8, 0.0)
    total_offset = bass_lift + fatigue

    peak_bass_idx = int(np.argmax(bass_lift))
    return {
        'status': 'WARN' if warnings else 'OK',
        'speed_tag': speed_tag,
        'cruise_spl_dba': float(cruise_spl_dba),
        'est_road_noise_dba': round(float(rn_a_db), 1),
        'recommended_bass_lift_db': round(float(bass_lift[peak_bass_idx]), 2),
        'recommended_bass_peak_hz': round(float(fc_erb[peak_bass_idx]), 1),
        'recommended_fatigue_trim_3k5_db': round(float(np.interp(3500.0, fc_erb, fatigue)), 2),
        'cap_applied_db': round(cap_db, 2),
        'erb_centers_hz': [round(float(x), 1) for x in fc_erb],
        'offset_db': [round(float(x), 2) for x in total_offset],
        'warnings': warnings,
    }


# ---------------------------------------------------------------------------
# 7. Rank 7: Up-front bass node-avoidance & offset-XO optimizer
# ---------------------------------------------------------------------------
def upfront_bass_audit(
    freqs,
    sub_db,
    mids_db,
    front_stage_db,
    target_db,
    norm_db=None,
    inv_db=None,
    mid_fs_hz=49.0,
    cur_sub_lp_hz=80.0,
    cur_mid_hp_hz=80.0,
):
    """Evaluate boot-sub HF isolation (>=120 Hz), node-free +-60 deg phase
    corridor (45-110 Hz), data-driven offset-XO LR24 search, and 80-160 vs
    160-280 Hz balance."""
    f = np.asarray(freqs, dtype=np.float64)
    sub = np.asarray(sub_db, dtype=np.float64)
    mids = np.asarray(mids_db, dtype=np.float64)
    front = np.asarray(front_stage_db, dtype=np.float64)
    targ = np.asarray(target_db, dtype=np.float64)
    cur_lp = max(float(cur_sub_lp_hz), 20.0)
    cur_hp = max(float(cur_mid_hp_hz), 20.0)

    # 1. Boot-sub HF isolation gate (>=120 Hz: Sub <= Mids - 15 dB; at 100 Hz: <= -10 dB)
    iso_120 = (f >= 120.0) & (f <= 250.0)
    min_iso_120_db = float(np.min((mids - sub)[iso_120])) if np.any(iso_120) else 99.0
    iso_100_db = float(np.interp(100.0, f, mids - sub))
    isolation_ok = (min_iso_120_db >= 15.0) and (iso_100_db >= 10.0)

    # 2. Node-free +-60 deg corridor (45-110 Hz)
    node_risk = False
    min_norm_rho = None
    if norm_db is not None and inv_db is not None:
        p_info = polarity_flip_phase_audit(f, sub, mids, norm_db, inv_db, fc_hz=80.0)
        if p_info.get('status') == 'OK':
            gamma = p_info['gamma_hat']
            pn, pi = _db_to_power(norm_db), _db_to_power(inv_db)
            ps, pm = _db_to_power(sub), _db_to_power(mids)
            rho = np.clip((pn - pi) / np.maximum(4.0 * np.sqrt(ps * pm), 1e-30), -1.1, 1.1)
            ov = (f >= 45.0) & (f <= 110.0) & (np.abs(sub - mids) <= 10.0)
            if np.any(ov):
                min_norm_rho = float(np.min(rho[ov] / max(gamma, 0.25)))
                node_risk = min_norm_rho < 0.0

    # 3. Front punch (80-160 Hz) vs cabin mud (160-280 Hz)
    anc = (f >= 300.0) & (f <= 2000.0)
    off = float(np.median(front[anc] - targ[anc])) if np.any(anc) else 0.0
    f_err = _smooth_frac_oct(f, front - off - targ, frac=1.0 / 3.0)
    punch_m = (f >= 80.0) & (f <= 160.0)
    mud_m = (f >= 160.0) & (f <= 280.0)
    punch_dev = float(np.sqrt(np.mean(f_err[punch_m] ** 2))) if np.any(punch_m) else 0.0
    mud_peak = float(np.max(f_err[mud_m])) if np.any(mud_m) else 0.0

    # 4. Data-driven offset-XO LR24 search (LP_sub in [50..80], HP_mid in [65..95])
    # Shift measured sub/mids using exact |H_cand / H_cur| ratios.
    min_hp_mid = 1.15 * float(mid_fs_hz)
    best_xo = None
    f_chk = np.geomspace(30.0, 250.0, 220)
    sub_chk = np.interp(np.log10(f_chk), np.log10(f), sub)
    mids_chk = np.interp(np.log10(f_chk), np.log10(f), mids)
    targ_chk = np.interp(np.log10(f_chk), np.log10(f), targ)
    hs_cur = tunelib.crossover_H(f_chk, 'lp', 'LR', 24, cur_lp)
    hm_cur = tunelib.crossover_H(f_chk, 'hp', 'LR', 24, cur_hp)
    abs_hs_cur = np.maximum(np.abs(hs_cur), 1e-12)
    abs_hm_cur = np.maximum(np.abs(hm_cur), 1e-12)
    chk_120 = (f_chk >= 120.0) & (f_chk <= 250.0)
    chk_bass = (f_chk >= 35.0) & (f_chk <= 160.0)

    for lp_s in range(50, 81, 5):
        hs_cand = tunelib.crossover_H(f_chk, 'lp', 'LR', 24, float(lp_s))
        ds_db = np.clip(20.0 * np.log10(np.maximum(np.abs(hs_cand), 1e-12) / abs_hs_cur), -24.0, 24.0)
        sub_cand = sub_chk + ds_db
        p_sub_c = _db_to_power(sub_cand)
        gd_s = tunelib.group_delay_ms_from_H(f_chk, hs_cand)
        cyc = float(np.max(np.abs(gd_s) * f_chk / 1000.0))

        for hp_m in range(65, 96, 5):
            if hp_m < lp_s or hp_m < min_hp_mid:
                continue
            hm_cand = tunelib.crossover_H(f_chk, 'hp', 'LR', 24, float(hp_m))
            dm_db = np.clip(20.0 * np.log10(np.maximum(np.abs(hm_cand), 1e-12) / abs_hm_cur), -24.0, 24.0)
            mids_cand = mids_chk + dm_db

            pred_iso_120 = float(np.min((mids_cand - sub_cand)[chk_120])) if np.any(chk_120) else 99.0
            pred_iso_100 = float(np.interp(100.0, f_chk, mids_cand - sub_cand))

            # Predicted bass power sum vs target curve (shape-matched on 35-160 Hz)
            sum_cand = 10.0 * np.log10(np.maximum(p_sub_c + _db_to_power(mids_cand), 1e-30))
            off_b = float(np.median((sum_cand - targ_chk)[chk_bass])) if np.any(chk_bass) else 0.0
            err_b = _smooth_frac_oct(f_chk, sum_cand - off_b - targ_chk, frac=1.0 / 3.0)
            pred_bass_rms = float(np.sqrt(np.mean(err_b[chk_bass] ** 2))) if np.any(chk_bass) else 0.0

            iso_pen = max(0.0, 15.0 - pred_iso_120) * 0.4 + max(0.0, 10.0 - pred_iso_100) * 0.4
            cyc_pen = max(0.0, cyc - 1.0) * 2.0 + cyc * 0.35
            score = pred_bass_rms + iso_pen + cyc_pen
            if best_xo is None or score < best_xo[0]:
                best_xo = (score, lp_s, hp_m, cyc, pred_iso_120, pred_iso_100, pred_bass_rms)

    flags = []
    if not isolation_ok:
        flags.append('BOOT_SUB_HF_LEAK')
    if node_risk:
        flags.append('REAR_PULL_NODE_RISK')
    if mud_peak > 1.5:
        flags.append('CABIN_MUD_EXCESS')

    return {
        'status': 'WARN' if flags else 'OK',
        'flags': flags,
        'cur_sub_lp_hz': round(cur_lp, 1),
        'cur_mid_hp_hz': round(cur_hp, 1),
        'min_iso_120hz_db': round(min_iso_120_db, 1),
        'iso_100hz_db': round(iso_100_db, 1),
        'isolation_pass': bool(isolation_ok),
        'min_norm_rho_45_110': round(min_norm_rho, 3) if min_norm_rho is not None else None,
        'node_risk': bool(node_risk),
        'punch_rms_80_160_db': round(punch_dev, 2),
        'mud_max_160_280_db': round(mud_peak, 2),
        'recommended_offset_xo': {
            'sub_lp_hz': best_xo[1],
            'mid_hp_hz': best_xo[2],
            'predicted_iso_120hz_db': round(best_xo[4], 1),
            'predicted_iso_100hz_db': round(best_xo[5], 1),
            'predicted_bass_rms_db': round(best_xo[6], 2),
            'peak_cycles': round(best_xo[3], 2),
        } if best_xo else None,
    }


# ---------------------------------------------------------------------------
# 8. Rank 8: Klippel-grounded Vol-Up non-linear strain classifier
# ---------------------------------------------------------------------------
def vol_up_strain_classify(freqs, nom_db, volup_db, ambient_db=None):
    """Classify subwoofer excursion, woofer thermal Qts shift, tweeter thermal
    compression, and amp/DSP clipping from nominal vs Vol-Up MMM captures."""
    f = np.asarray(freqs, dtype=np.float64)
    nom = np.asarray(nom_db, dtype=np.float64)
    vup = np.asarray(volup_db, dtype=np.float64)

    warnings = []
    if ambient_db is not None:
        amb = np.asarray(ambient_db, dtype=np.float64)
        snr_m = (f >= 30.0) & (f <= 14000.0)
        min_snr = float(np.min((nom - amb)[snr_m])) if np.any(snr_m) else 99.0
        if min_snr < 15.0:
            warnings.append(f'Minimum SNR across 30 Hz-14 kHz is {min_snr:.1f} dB (<15 dB target).')

    delta = _smooth_frac_oct(f, vup - nom, frac=1.0 / 3.0)
    anc = (f >= 700.0) & (f <= 1800.0)
    if not np.any(anc):
        return {'status': 'INSUFFICIENT_BAND'}
    d_ref = float(np.median(delta[anc]))
    d_res = delta - d_ref

    def bmean(lo, hi):
        m = (f >= lo) & (f <= hi)
        return float(np.mean(d_res[m])) if np.any(m) else 0.0

    d_sub = bmean(30.0, 75.0)
    d_fs = bmean(45.0, 68.0)
    d_midb = bmean(100.0, 250.0)
    d_tw = bmean(2500.0, 8000.0)
    d_uhf = bmean(6000.0, 14000.0)

    flags = []
    if d_sub < -1.0:
        flags.append('SUB_EXCURSION_CRITICAL' if d_sub <= -2.0 else 'SUB_EXCURSION_OR_LIMITER')
    if (d_fs - d_midb) > 0.8 and d_midb < -0.35:
        flags.append('KLIPPEL_THERMAL_QTS_SHIFT')
    if d_tw < -0.8:
        flags.append('TWEETER_THERMAL_COMP')
    if d_uhf > 0.8 and (d_sub < -0.5 or d_midb < -0.5):
        flags.append('CLIPPING_HARMONIC_SPILLOVER')

    return {
        'status': 'FAIL' if any(fl in ('SUB_EXCURSION_CRITICAL', 'CLIPPING_HARMONIC_SPILLOVER') for fl in flags) else ('WARN' if flags else 'OK'),
        'linear_step_db': round(d_ref, 2),
        'residuals_db': {
            'sub_30_75': round(d_sub, 2),
            'fs_mid_45_68': round(d_fs, 2),
            'midb_100_250': round(d_midb, 2),
            'tw_2k5_8k': round(d_tw, 2),
            'uhf_6k_14k': round(d_uhf, 2),
        },
        'flags': flags,
        'warnings': warnings,
    }


# ---------------------------------------------------------------------------
# 9. Rank 9: Staggered differential rear-fill & defensive Blauert audit
# ---------------------------------------------------------------------------
def stage_height_blauert_audit(
    freqs,
    front_stage_db,
    target_db,
    fl_mid_db=None,
    fl_tw_db=None,
    fr_mid_db=None,
    fr_tw_db=None,
    rear_delays_ms=None,
    front_mid_delays_ms=None,
    max_delay_ms=20.0,
):
    """Defensive Blauert front/back check (never recommends synthetic 4-8 kHz
    boosts), door-pull stage-height check, and hardware-capped rear stagger check."""
    f = np.asarray(freqs, dtype=np.float64)
    fs = np.asarray(front_stage_db, dtype=np.float64)
    tg = np.asarray(target_db, dtype=np.float64)
    anc = (f >= 300.0) & (f <= 3000.0)
    off = float(np.median(fs[anc] - tg[anc])) if np.any(anc) else 0.0
    err = fs - off - tg

    def emean(lo, hi):
        m = (f >= lo) & (f <= hi)
        return float(np.mean(err[m])) if np.any(m) else 0.0

    delta_fb = emean(2500.0, 4500.0) - emean(800.0, 1200.0)
    flags = []
    if delta_fb < -2.5:
        flags.append('STAGE_RECESSION_WARNING')

    door_pull = {}
    for side, mid, tw in (('FL', fl_mid_db, fl_tw_db), ('FR', fr_mid_db, fr_tw_db)):
        if mid is not None and tw is not None:
            m_arr = np.asarray(mid, dtype=np.float64)
            t_arr = np.asarray(tw, dtype=np.float64)
            bm = (f >= 2200.0) & (f <= 2500.0)
            dom = float(np.mean((t_arr - m_arr)[bm])) if np.any(bm) else 0.0
            door_pull[side] = round(dom, 2)
            if dom < 3.0:
                flags.append(f'VERTICAL_STAGE_PULL_TO_DOORS_{side}')

    rear_stagger = None
    if rear_delays_ms is not None and len(rear_delays_ms) == 2:
        rl_ms, rr_ms = float(rear_delays_ms[0]), float(rear_delays_ms[1])
        stagger = abs(rr_ms - rl_ms)
        over_cap = (rl_ms > max_delay_ms) or (rr_ms > max_delay_ms)
        if front_mid_delays_ms is not None and len(front_mid_delays_ms) == 2:
            rel_rl = rl_ms - float(front_mid_delays_ms[0])
            rel_rr = rr_ms - float(front_mid_delays_ms[1])
            within_barron = (15.0 <= rel_rl <= 25.0) and (15.0 <= rel_rr <= 25.0)
        else:
            rel_rl = None
            rel_rr = None
            within_barron = (15.0 <= rl_ms <= 25.0) and (15.0 <= rr_ms <= 25.0)
        rear_stagger = {
            'rl_ms': round(rl_ms, 2),
            'rr_ms': round(rr_ms, 2),
            'rel_rl_ms': round(rel_rl, 2) if rel_rl is not None else None,
            'rel_rr_ms': round(rel_rr, 2) if rel_rr is not None else None,
            'stagger_ms': round(stagger, 2),
            'max_delay_ms': float(max_delay_ms),
            'within_hardware_cap': not over_cap,
            'within_barron_15_25_window': bool(within_barron),
        }
        if over_cap:
            flags.append('REAR_DELAY_OVER_HARDWARE_CAP')
        if stagger > 4.0:
            flags.append('REAR_STAGGER_EXCESSIVE')

    return {
        'status': 'WARN' if flags else 'OK',
        'blauert_front_back_ratio_db': round(delta_fb, 2),
        'door_pull_tw_minus_mid_db': door_pull,
        'rear_stagger': rear_stagger,
        'flags': flags,
    }


def rear_fill_audit(
    freqs,
    rl_db,
    rr_db,
    front_stage_db,
    rear_delays_ms=None,
    front_mid_delays_ms=None,
    max_delay_ms=20.0,
):
    """Audit differential rear fill level, glare, L/R balance, and delays."""
    f = np.asarray(freqs, dtype=np.float64)
    rl = np.asarray(rl_db, dtype=np.float64)
    rr = np.asarray(rr_db, dtype=np.float64)
    front = np.asarray(front_stage_db, dtype=np.float64)

    rear_sum = 10.0 * np.log10(np.maximum(_db_to_power(rl) + _db_to_power(rr), 1e-30))
    pb = (f >= 400.0) & (f <= 1500.0)
    rear_vs_front = float(np.mean((rear_sum - front)[pb])) if np.any(pb) else -99.0

    glare_sm = _smooth_frac_oct(f, rear_sum - front, frac=1.0 / 6.0)
    gm = (f >= 1500.0) & (f <= 3500.0)
    glare_peak = float(np.max(glare_sm[gm])) if np.any(gm) else -99.0

    bm = (f >= 300.0) & (f <= 1800.0)
    lr_diff = float(np.mean((rl - rr)[bm])) if np.any(bm) else 0.0
    lr_imbal = abs(lr_diff)

    flags = []
    if rear_vs_front > -10.0:
        flags.append('REAR_LEVEL_HIGH')
    elif rear_vs_front < -15.0:
        flags.append('REAR_LEVEL_LOW')
    if glare_peak > -9.0:
        flags.append('REAR_GLARE_EXCESS')
    if lr_imbal > 1.5:
        flags.append('REAR_LR_IMBALANCE')

    delay_info = None
    if rear_delays_ms is not None and len(rear_delays_ms) == 2:
        rl_ms, rr_ms = float(rear_delays_ms[0]), float(rear_delays_ms[1])
        over_cap = (rl_ms > max_delay_ms) or (rr_ms > max_delay_ms)
        if front_mid_delays_ms is not None and len(front_mid_delays_ms) == 2:
            rel_rl = rl_ms - float(front_mid_delays_ms[0])
            rel_rr = rr_ms - float(front_mid_delays_ms[1])
            within_barron = (15.0 <= rel_rl <= 25.0) and (15.0 <= rel_rr <= 25.0)
        else:
            rel_rl = None
            rel_rr = None
            within_barron = (15.0 <= rl_ms <= 25.0) and (15.0 <= rr_ms <= 25.0)
        delay_info = {
            'rl_ms': round(rl_ms, 2),
            'rr_ms': round(rr_ms, 2),
            'rel_rl_ms': round(rel_rl, 2) if rel_rl is not None else None,
            'rel_rr_ms': round(rel_rr, 2) if rel_rr is not None else None,
            'within_hardware_cap': not over_cap,
            'within_barron_15_25_window': bool(within_barron),
        }
        if over_cap:
            flags.append('REAR_DELAY_OVER_HARDWARE_CAP')

    return {
        'status': 'WARN' if flags else 'OK',
        'rear_vs_front_400_1500_db': round(rear_vs_front, 2),
        'target_range_db': [-15.0, -10.0],
        'glare_peak_1500_3500_db': round(glare_peak, 2),
        'lr_balance_300_1800_db': round(lr_diff, 2),
        'lr_imbalance_abs_db': round(lr_imbal, 2),
        'delays': delay_info,
        'flags': flags,
    }


def uncorrelated_noise_bias_note(rear_vs_front_db=None):
    """Quantify systematic biases of uncorrelated stereo pink noise (r = 0)
    relative to correlated mono bass and typical stereo music (r = 0.3..0.85)."""
    note = {
        'mono_bass_rise_below_120hz_db': [2.5, 4.0],
        'rear_fill_drop_stereo_music_db': [-1.6, -8.2],
        'guidance': [
            'Real correlated mono bass (<120 Hz) sums ~2.5-4.0 dB hotter than uncorrelated stereo pink noise in car cabins; always check daily-road sub/midbass boosts against System Sum Mono (cap sub lift near +0.75-1.0 dB around 38-40 Hz when Memory 1 already hits a warm target, and omit 95 Hz lift if 85-100 Hz already sits hot).',
            'Differential rear fill (L-R) drops 1.6-8.2 dB on typical stereo music (r=0.3-0.85) and drops out completely on dead-centre mono vocals (r->1).',
            'Verify phantom-centre lock with correlated mono pink noise by ear; use level-matched 5-minute Stereo Uncorrelated and Correlated Mono WAVs to capture <120 Hz handoff and prove sub phase sign via a reversible phase-only step.',
            'Shared L+R subwoofer feeds partially correlate with FL and FR midbasses in stereo uncorrelated noise too, so a sub all-pass or delay step changes stereo summation around the acoustic crossover as well as mono.',
        ],
    }
    if rear_vs_front_db is not None:
        rv = float(rear_vs_front_db)
        note['estimated_music_rear_vs_front_db'] = [round(rv - 8.24, 1), round(rv - 1.55, 1)]
    return note


# ---------------------------------------------------------------------------
# CLI entrypoint wired into pipeline.py `umik-audit`
# ---------------------------------------------------------------------------
_INVERTED = re.compile(r'\binv(?:erted)?\b')
_LOUDER = re.compile(r'\blouder\b|\bvol(?:ume)?\s*up\b|\+\s*\d+\s*db\b')
_MONO = re.compile(r'\b(?:mono|correlated)\b')


def _qualifiers(name):
    """What a capture name says beyond which speakers played. A loose name match
    must agree on these, or an inverted or louder capture passes for the plain one."""
    n = name.lower().replace('_', ' ')
    return (bool(_INVERTED.search(n)), bool(_LOUDER.search(n)),
            bool(_MONO.search(n.replace('uncorrelated', ''))), '+' in re.sub(r'\+\s*\d+\s*db', '', n))


def _find_trace(folder, candidates, used=None):
    if not folder or not os.path.isdir(folder):
        return None
    low = {fn.lower(): os.path.join(folder, fn) for fn in sorted(os.listdir(folder)) if fn.lower().endswith('.txt')}

    def take(path):
        if used is not None:
            used.add(os.path.basename(path))
        return path

    for cand in candidates:
        if cand.lower() in low:
            return take(low[cand.lower()])
    for cand in candidates:
        cl = cand.lower().replace('.txt', '')
        for fn_l, path in low.items():
            if re.search(r'(?<![a-z0-9])' + re.escape(cl) + r'(?![a-z0-9])', fn_l) and _qualifiers(fn_l) == _qualifiers(cl):
                return take(path)
    return None


def _pair_names(side):
    """(normal, tweeter-inverted) spellings of one side's tweeter + mid capture."""
    out = ([], [])
    for s in ({'L': 'Left', 'R': 'Right'}[side], side):
        for mid in ('Midbass', 'Mid'):
            base = f'Front {s} Tweeter + {mid}'
            out[0].extend([f'{base} Normal.txt', f'{base}.txt'])
            out[1].extend([f'{base} (Tweeter Inverted).txt', f'{base} Tweeter Inverted.txt', f'{base} Inverted.txt'])
        out[0].append(f'Front {s} (Tw + Mid) Normal.txt')
        out[1].append(f'Front {s} (Tw + Mid) Tw Inverted.txt')
    return out


def _sub_mids_pair_names(mono=False):
    """(normal, sub-inverted) spellings of Front Midbass + Subwoofer captures."""
    if mono:
        norm = [
            'Front Midbass + Subwoofer Mono Normal.txt',
            'Front Midbass + Subwoofer Mono.txt',
            'Front Midbass + Sub Mono Normal.txt',
            'Front Midbass + Sub Mono.txt',
            'Front Mids + Sub Mono Normal.txt',
            'Front Mids + Sub Mono.txt',
        ]
        inv = [
            'Front Midbass + Subwoofer Mono (Subwoofer Inverted).txt',
            'Front Midbass + Subwoofer Mono Subwoofer Inverted.txt',
            'Front Midbass + Subwoofer Mono (Sub Inverted).txt',
            'Front Midbass + Subwoofer Mono Sub Inverted.txt',
            'Front Midbass + Subwoofer Mono Inverted.txt',
            'Front Midbass + Sub Mono (Subwoofer Inverted).txt',
            'Front Midbass + Sub Mono Subwoofer Inverted.txt',
            'Front Midbass + Sub Mono (Sub Inverted).txt',
            'Front Midbass + Sub Mono Sub Inverted.txt',
            'Front Midbass + Sub Mono Inverted.txt',
            'Front Mids + Sub Mono (Sub Inverted).txt',
            'Front Mids + Sub Mono Sub Inverted.txt',
            'Front Mids + Sub Mono Inverted.txt',
        ]
        return norm, inv
    norm = [
        'Front Midbass + Subwoofer Normal.txt',
        'Front Midbass + Sub Normal.txt',
        'Front Mids + Sub Normal.txt',
    ]
    inv = [
        'Front Midbass + Subwoofer (Subwoofer Inverted).txt',
        'Front Midbass + Subwoofer Subwoofer Inverted.txt',
        'Front Midbass + Subwoofer (Sub Inverted).txt',
        'Front Midbass + Sub (Sub Inverted).txt',
        'Front Midbass + Sub Sub Inverted.txt',
        'Front Mids + Sub (Sub Inverted).txt',
        'Front Mids + Sub Sub Inverted.txt',
    ]
    return norm, inv


def _channel_eq_only_H(freqs, ch_info, fs=96000.0):
    """Build complex transfer function for PEQs + shelves only (no XO/trim)."""
    H = np.ones_like(freqs, dtype=np.complex128)
    for f0, q0, g0 in ch_info.get('peqs', []):
        H *= tunelib.peaking_H(freqs, f0, q0, g0, fs=fs)
    for kind, f0, q0, g0 in ch_info.get('shelves', []):
        skind = 'high' if 'high' in str(kind).lower() else 'low'
        H *= tunelib.shelf_H(freqs, skind, f0, g0, q0, fs=fs)
    return H


def _resolve_channel_roles(chs):
    """Map semantic driver roles to channel indices using afpx inferred_role."""
    roles = {
        'fl_tw': None,
        'fr_tw': None,
        'fl_mid': None,
        'fr_mid': None,
        'rl': None,
        'rr': None,
        'sub': None,
    }
    if not chs:
        return roles
    tws = [c['index'] for c in chs if c.get('inferred_role') == 'tweeter']
    mids = [c['index'] for c in chs if c.get('inferred_role') == 'midbass/mid']
    midranges = [c['index'] for c in chs if c.get('inferred_role') == 'midrange']
    subs = [c['index'] for c in chs if c.get('inferred_role') == 'sub']

    if len(tws) >= 1:
        roles['fl_tw'] = tws[0]
    if len(tws) >= 2:
        roles['fr_tw'] = tws[1]

    if len(mids) >= 4:
        p1, p2 = mids[0:2], mids[2:4]
        def _avg_delay(idxs):
            vals = [float(chs[i]['delay_samples']) for i in idxs if i < len(chs) and chs[i].get('delay_samples') is not None]
            return sum(vals) / len(vals) if vals else 0.0
        # If the first pair is much more delayed than the second, assume rear came first
        if _avg_delay(p1) > _avg_delay(p2) + 400.0:
            p1, p2 = p2, p1
        roles['fl_mid'], roles['fr_mid'] = p1[0], p1[1]
        roles['rl'], roles['rr'] = p2[0], p2[1]
    elif len(mids) >= 2:
        roles['fl_mid'], roles['fr_mid'] = mids[0], mids[1]
        if len(midranges) >= 2:
            vals = [float(chs[i]['delay_samples']) for i in midranges[:2] if i < len(chs) and chs[i].get('delay_samples') is not None]
            if vals and (sum(vals) / len(vals)) > 480.0:
                roles['rl'], roles['rr'] = midranges[0], midranges[1]
    elif len(mids) == 1:
        roles['fl_mid'] = mids[0]

    if subs:
        roles['sub'] = subs[0]

    # Fallback only when no semantic roles were detected at all
    if all(v is None for v in roles.values()) and len(chs) >= 7:
        roles.update({'fl_tw': 0, 'fr_tw': 1, 'fl_mid': 2, 'fr_mid': 3, 'rl': 4, 'rr': 5, 'sub': 6})
    return roles


def _channel_complex_H(freqs, ch_info, lvl_db, fs=96000.0):
    """Build exact complex digital transfer function for one afpx channel."""
    H = _channel_eq_only_H(freqs, ch_info, fs=fs) * (10.0 ** (float(lvl_db) / 20.0))
    hp_f = ch_info.get('hp_hz')
    lp_f = ch_info.get('lp_hz')
    if hp_f and ch_info.get('hp_slope_db_oct'):
        H *= tunelib.crossover_H(freqs, 'hp', 'LR', int(round(ch_info['hp_slope_db_oct'])), hp_f, fs=fs)
    if lp_f and ch_info.get('lp_slope_db_oct'):
        H *= tunelib.crossover_H(freqs, 'lp', 'LR', int(round(ch_info['lp_slope_db_oct'])), lp_f, fs=fs)
    return H


def f_grid():
    """The log grid every capture is interpolated to."""
    return np.geomspace(20.0, 20000.0, 600)


def _role_power(solos, ambient_db=None):
    """Per-driver power with the noise floor removed, for power-share predictions."""
    amb = 0.0 if ambient_db is None else _db_to_power(ambient_db)
    return {k: np.maximum(_db_to_power(v) - amb, 1e-30) for k, v in solos.items() if v is not None}


def _tune_mag2(grid, path, fs):
    """({role: |H|^2 of EQ, trim and crossover}, {role: channel}) for one tune."""
    xml = afpx.decode(path)
    chs = afpx.channels(xml)
    lvls = afpx.read_output_levels(xml)
    roles = _resolve_channel_roles(chs)
    chan = {r: chs[i] for r, i in roles.items() if i is not None and i < len(chs)}
    mag = {r: np.abs(_channel_complex_H(grid, chs[roles[r]], lvls.get(roles[r], {}).get('db', 0.0), fs=fs)) ** 2
           for r in chan}
    return mag, chan


def _non_eq_differences(chan_a, chan_b):
    """Changes a power-share model cannot score: timing, polarity, all-pass, crossover."""
    keys = ('hp_hz', 'lp_hz', 'hp_slope_db_oct', 'lp_slope_db_oct', 'delay_samples', 'polarity', 'phase_deg', 'all_passes')
    diff = [f'{r}: {k}' for r in chan_a for k in keys if chan_a[r].get(k) != chan_b.get(r, {}).get(k)]
    return diff + [f'{r}: missing' for r in set(chan_a) ^ set(chan_b)]


def _retune_db(power, mag_from, mag_to, members):
    """Predicted level change (dB) of the members' power sum between two tunes.
    Drivers add as powers, so junction phase is not modelled."""
    if any(m not in power or m not in mag_from or m not in mag_to for m in members):
        return None
    ratio = {m: np.clip(mag_to[m] / np.maximum(mag_from[m], 1e-20), 1e-3, 1e3) for m in members}
    num = sum(power[m] * ratio[m] for m in members)
    return 10.0 * np.log10(np.maximum(num, 1e-30) / np.maximum(sum(power[m] for m in members), 1e-30))


_SOLO_NAMES = {
    'fl_tw': ['Front Left Tweeter.txt', 'Front L Tweeter.txt'],
    'fr_tw': ['Front Right Tweeter.txt', 'Front R Tweeter.txt'],
    'fl_mid': ['Front Left Midbass.txt', 'Front L Mid.txt'],
    'fr_mid': ['Front Right Midbass.txt', 'Front R Mid.txt'],
}
_ALL_ROLES = ('fl_tw', 'fr_tw', 'fl_mid', 'fr_mid', 'rl', 'rr', 'sub')
_SIDES = (('L', ('fl_tw', 'fl_mid')), ('R', ('fr_tw', 'fr_mid')))


def _half_names(side):
    """Spellings of one side's whole front half (tweeter and mid together)."""
    return _pair_names(side)[0] + [f"Front {'Left' if side == 'L' else 'Right'} Normal.txt", f'Front {side} Normal.txt']


_MORE_SOLO_NAMES = {
    'rl': ['Rear Left.txt', 'Rear L Mid.txt', 'Rear L.txt'],
    'rr': ['Rear Right.txt', 'Rear R Mid.txt', 'Rear R.txt'],
    'sub': ['Subwoofer.txt', 'Sub.txt'],
}


def _folder_power(folder, load):
    """Level-checked driver powers from another session's folder. A driver whose
    solo disagrees with its pair in shape is left out."""
    got = {k: load(_find_trace(folder, n)) for k, n in {**_SOLO_NAMES, **_MORE_SOLO_NAMES}.items()}
    amb = load(_find_trace(folder, ['Ambient.txt']))
    for side, (tw, mid) in _SIDES:
        norm, inv = (load(_find_trace(folder, n)) for n in _pair_names(side))
        if norm is None or got[tw] is None or got[mid] is None:
            continue
        for key, res in zip((tw, mid), session_checks.solo_level_offsets(
                f_grid(), got[tw], got[mid], norm, inv, ambient_db=amb)):
            got[key] = None if res['status'] == 'UNEXPLAINED_MISMATCH' else got[key] + res['apply_db']
    return _role_power(got, amb)


def _load_default_target(grid, target_path=None):
    if target_path and os.path.isfile(target_path):
        tf, tdb = _load_rew_txt(target_path)
        return np.interp(np.log10(grid), np.log10(tf), tdb), target_path
    asset = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'assets', 'default_incar_target.txt')
    if os.path.isfile(asset):
        tf, tdb = _load_rew_txt(asset)
        return np.interp(np.log10(grid), np.log10(tf), tdb), asset
    return np.zeros_like(grid), None


def _mono_ref_source(grid, ref_tune, tune, fs):
    """How far a mono/uncorrelated difference measured on another tune can be trusted."""
    base = 'transferred from an earlier mono/uncorrelated pair'
    if not tune:
        return base + '; ROUGH: give --afpx so the two tunes can be compared'
    mag_a, chan_a = _tune_mag2(grid, ref_tune, fs)
    mag_b, chan_b = _tune_mag2(grid, tune, fs)
    changed = _non_eq_differences(chan_a, chan_b)
    if all(k in m for m in (mag_a, mag_b) for k in ('rl', 'rr', 'fl_mid', 'fr_mid')):
        # Differential rear fill vanishes on mono, so its level is part of the difference
        b = (grid >= 400.0) & (grid <= 1500.0)

        def rear_level(m):
            return 10.0 * math.log10(float(np.mean((m['rl'] + m['rr'])[b]) / np.mean((m['fl_mid'] + m['fr_mid'])[b])))
        step = rear_level(mag_b) - rear_level(mag_a)
        if abs(step) >= 1.5:
            changed.append(f'rear fill level: {step:+.1f} dB')
    if changed:
        return base + '; ROUGH, use for direction only, because the tune has changed since: ' + ', '.join(changed)
    return base + '; tunes match in timing, all-pass, crossover and rear level'


def _session_evidence(args, grid, target_db, fs, load, find, sys_sum, amb, solos, hold):
    """Mono/uncorrelated tone scores, candidate tunes and L/R consensus across dates."""
    out = {}
    delta, source = None, None
    mono_ref = getattr(args, 'mono_ref', None)
    mono_path = getattr(args, 'mono_sum', None) or find(
        ['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt'])
    if mono_path and sys_sum is not None:
        delta, source = session_checks.mono_delta(grid, load(mono_path), sys_sum), 'same session'
    elif mono_ref:
        delta = session_checks.mono_delta(grid, load(mono_ref[0]), load(mono_ref[1]))
        source = _mono_ref_source(grid, mono_ref[2], getattr(args, 'afpx', None), fs)
    base_anchor = None
    if sys_sum is not None:
        cur_tone = session_checks.tone_scores(grid, sys_sum, target_db, delta)
        base_anchor = cur_tone['uncorrelated_noise']['anchor_offset_db']
        tone = {'mono_delta_source': source, 'current': cur_tone}
        if delta is None:
            tone['note'] = ('No mono capture: this scores uncorrelated noise only. Bass and lead vocals are mostly mono; '
                            'add System Sum Mono.txt (correlated noise, same volume) or --mono-ref.')
        else:
            tone['mono_minus_uncorrelated_db'] = {
                f'{hz:g}': round(float(np.interp(hz, grid, delta)), 1)
                for hz in (40, 63, 80, 100, 125, 160, 250, 500, 1000, 2000, 4000)}
            tone['note'] = ('Report both scores. A bass excess that appears only in the mono score is not a reason to cut '
                            'by itself: a target measured with uncorrelated noise already contains it. Do not EQ a mono '
                            'dip above 300 Hz without ear-position sweeps.')
        out['tone_scores'] = tone

    ref = getattr(args, 'afpx', None)
    if not ref:
        return out
    mag_ref, chan_ref = _tune_mag2(grid, ref, fs)
    power = _role_power(solos, amb)
    borrowed = getattr(args, 'solos', None)
    if borrowed and not hold and any(m in chan_ref and m not in power for m in _ALL_ROLES):
        if not os.path.isdir(borrowed[0]):
            raise ValueError(f'--solos folder not found: {borrowed[0]}')
        mag_b, _chan = _tune_mag2(grid, borrowed[1], fs)
        power = {m: p * mag_ref[m] / np.maximum(mag_b[m], 1e-20)
                 for m, p in _folder_power(borrowed[0], load).items() if m in mag_ref and m in mag_b}
        out['driver_shares'] = 'borrowed from the --solos session and moved to the --afpx tune (predicted)'

    sessions, notes = [], []

    def add(label, path, pair, own, mag_own):
        halves = []
        for (_side, members), arr in zip(_SIDES, pair):
            if arr is None and all(m in own for m in members):
                arr = 10.0 * np.log10(sum(own[m] for m in members))
            change = _retune_db(own, mag_own, mag_ref, members)
            if arr is None or change is None:
                notes.append(f'{label}: skipped, left and right halves or their solos are missing')
                return
            halves.append(arr + change)
        date = session_checks.capture_date(path) if path else None
        if not date:
            notes.append(f'{label}: no REW date in the file header, so it does not count as a separate date')
        sessions.append({'date': date, 'left_db': halves[0], 'right_db': halves[1]})

    if not hold:
        half_paths = [find(_half_names(side)) for side, _m in _SIDES]
        add('this session', half_paths[0] or find(_SOLO_NAMES['fl_mid']), [load(p) for p in half_paths], power, mag_ref)
    for d, tune in getattr(args, 'lr_session', None) or []:
        if not os.path.isdir(d):
            raise ValueError(f'--lr-session folder not found: {d}')
        mag_s, _chan = _tune_mag2(grid, tune, fs)
        paths = [_find_trace(d, _half_names(side)) for side, _m in _SIDES]
        pair = [load(p) for p in paths]
        own = _folder_power(d, load)
        if not all(m in own for _side, ms in _SIDES for m in ms):
            # driver shares from the solos in use, moved to that session's tune
            own = {m: power[m] * mag_s[m] / np.maximum(mag_ref[m], 1e-20)
                   for _side, ms in _SIDES for m in ms if m in power and m in mag_s and m in mag_ref}
        add(os.path.basename(os.path.normpath(d)), paths[0] or _find_trace(d, _SOLO_NAMES['fl_mid']), pair, own, mag_s)
    lr = session_checks.lr_consensus(grid, sessions)
    if notes:
        lr['notes'] = notes
    out['lr_consensus'] = lr

    members = [m for m in _ALL_ROLES if m in chan_ref]
    cands = {}
    for path in getattr(args, 'candidate', None) or []:
        mag_c, chan_c = _tune_mag2(grid, path, fs)
        diff = _non_eq_differences(chan_ref, chan_c)
        if diff:
            cands[os.path.basename(path)] = {
                'status': 'NOT_SCORED',
                'reason': 'differs in timing, polarity, all-pass or crossover, which needs phase data',
                'differences': diff}
            continue
        row = {'status': 'PREDICTED'}
        change = None if hold else _retune_db(power, mag_ref, mag_c, members)
        if change is None or sys_sum is None:
            row['tone_note'] = ('Tone not scored: needs System Sum and consistent solos for every driver '
                                '(this folder, or --solos from another session).')
        else:
            row['tone'] = session_checks.tone_scores(
                grid, sys_sum + change, target_db, delta, anchor_offset_db=base_anchor
            )
            row['tone_anchor_mode'] = 'frozen_baseline'
        side = [_retune_db(power, mag_ref, mag_c, m) for _s, m in _SIDES]
        if not hold and all(x is not None for x in side):
            row['lr_edit'] = session_checks.lr_edit_verdict(grid, sessions, side[0], side[1])
        cands[os.path.basename(path)] = row
    if cands:
        out['candidates'] = cands
    return out


def command(args):
    """Run all available zero-loopback UMIK-1 audits on a capture folder and/or AFPX."""
    dsp_rate = float(getattr(args, 'dsp_rate', 96000.0) or 96000.0)
    fc_hz = float(getattr(args, 'fc_hz', 2000.0))
    tw_fs_hz = float(getattr(args, 'tweeter_fs_hz', 1205.0))
    report = {'version': '1.50.0', 'dsp_rate_hz': dsp_rate, 'sections': {}}
    grid = f_grid()
    target_db, target_used = _load_default_target(grid, getattr(args, 'target', None))
    if target_used:
        report['target_file'] = target_used

    def load_interp(path):
        if not path:
            return None
        fr, db = _load_rew_txt(path)
        return np.interp(np.log10(grid), np.log10(fr), db)

    chs = []
    lvls = {}
    if getattr(args, 'afpx', None):
        xml = afpx.decode(args.afpx)
        chs = afpx.channels(xml)
        lvls = afpx.read_output_levels(xml)
        roles = _resolve_channel_roles(chs)
        eq_health = {}
        for ch in chs:
            if ch.get('inferred_role') in ('tweeter', 'midbass/mid', 'midrange', 'sub'):
                eq_health[f"ch{ch['index']}_{ch['inferred_role']}"] = eq_health_audit(
                    ch.get('peqs'), fs=dsp_rate, shelves=ch.get('shelves'), apfs=ch.get('all_passes')
                )
        report['sections']['eq_health'] = eq_health
    else:
        roles = _resolve_channel_roles([])

    folder = getattr(args, 'dir', None)
    used = set()

    def find(names):
        return _find_trace(folder, names, used)

    if folder:
        amb_path = find(['Ambient.txt'])
        if not amb_path:
            # Check sibling correlated System Sum folder commonly used in Golf7 library layout
            parent = os.path.dirname(os.path.normpath(folder))
            for sib in os.listdir(parent) if os.path.isdir(parent) else []:
                sp = os.path.join(parent, sib, 'Ambient.txt')
                if os.path.isfile(sp):
                    amb_path = sp
                    break
        amb = load_interp(amb_path)
        fl_tw = load_interp(find(['Front Left Tweeter.txt', 'Front L Tweeter.txt']))
        fr_tw = load_interp(find(['Front Right Tweeter.txt', 'Front R Tweeter.txt']))
        fl_mid = load_interp(find(['Front Left Midbass.txt', 'Front L Mid.txt']))
        fr_mid = load_interp(find(['Front Right Midbass.txt', 'Front R Mid.txt']))
        mids_mono = load_interp(find(['Front Midbass Mono.txt', 'Front Mids Mono.txt', 'Front Mids.txt']))
        front = load_interp(find(['Front Stage.txt', 'Front Tweeters + Mids.txt']))
        sys_sum = load_interp(find(['System Sum.txt']))
        sys_up = load_interp(find(['System Sum Volume Up.txt', 'System Sum Vol Up.txt', 'System Sum Louder.txt']))
        road = load_interp(getattr(args, 'road_noise', None) or find(['Road Noise.txt']))
        sub = load_interp(find(['Subwoofer.txt', 'Sub.txt']))
        sub_mono = load_interp(find(['Subwoofer Mono.txt', 'Sub Mono.txt']))
        rl_tr = load_interp(find(['Rear Left.txt', 'Rear L Mid.txt', 'Rear L.txt']))
        rr_tr = load_interp(find(['Rear Right.txt', 'Rear R Mid.txt', 'Rear R.txt']))

        # Pair captures: they carry the phase evidence and anchor the solo levels.
        # Recognise both correlated mono and stereo uncorrelated sub+midbass pairs.
        fl_n, fl_i = (load_interp(find(n)) for n in _pair_names('L'))
        fr_n, fr_i = (load_interp(find(n)) for n in _pair_names('R'))
        sm_n_mono, sm_i_mono = (load_interp(find(n)) for n in _sub_mids_pair_names(mono=True))
        sm_n_st, sm_i_st = (load_interp(find(n)) for n in _sub_mids_pair_names(mono=False))
        sm_n = sm_n_mono if sm_n_mono is not None else sm_n_st
        sm_i = sm_i_mono if sm_i_mono is not None else sm_i_st
        sub_pair_is_mono = sm_n_mono is not None
        # As captured: signal-to-noise gates and shape-only fits must not see a corrected level
        raw = {'fl_tw': fl_tw, 'fr_tw': fr_tw, 'fl_mid': fl_mid, 'fr_mid': fr_mid, 'sub': sub}

        # 0. Was the volume changed between the solos and the combined captures?
        level = {}
        solos = dict(raw)
        for tw_k, mid_k, n_arr, i_arr in (('fl_tw', 'fl_mid', fl_n, fl_i), ('fr_tw', 'fr_mid', fr_n, fr_i)):
            if n_arr is None or solos[tw_k] is None or solos[mid_k] is None:
                continue
            for key, res in zip((tw_k, mid_k), session_checks.solo_level_offsets(
                    grid, solos[tw_k], solos[mid_k], n_arr, i_arr, ambient_db=amb)):
                level[key] = res
                solos[key] = solos[key] + res['apply_db']
        if sm_n_st is not None and sub is not None and solos['fl_mid'] is not None and solos['fr_mid'] is not None:
            both = 10.0 * np.log10(_db_to_power(solos['fl_mid']) + _db_to_power(solos['fr_mid']))
            level['sub'] = session_checks.solo_level_offsets(grid, sub, both, sm_n_st, sm_i_st, ambient_db=amb)[0]
            solos['sub'] = sub + level['sub']['apply_db']
        elif sm_n_mono is not None and sub_mono is not None and mids_mono is not None:
            res_sub_m, res_mids_m = session_checks.solo_level_offsets(
                grid, sub_mono, mids_mono, sm_n_mono, sm_i_mono, ambient_db=amb)
            level['sub_mono'] = res_sub_m
            level['mids_mono'] = res_mids_m
            sub_mono = sub_mono + res_sub_m['apply_db']
            mids_mono = mids_mono + res_mids_m['apply_db']
        shifted = sorted(k for k, r in level.items() if r['status'] == 'LEVEL_SHIFT')
        odd = sorted(k for k, r in level.items() if r['status'] == 'UNEXPLAINED_MISMATCH')
        solo_levels = {
            'status': 'HOLD' if odd else ('CORRECTED' if shifted else ('OK' if level else 'NOT_CHECKED')),
            'solos': level,
            'corrected': shifted,
            'advice': (
                'Re-measure ' + ', '.join(odd) + ': the solo differs from its pair capture in shape, not just level. '
                'Do not use L/R, phase or share results built on it.' if odd else
                'Volume changed during the session. ' + ', '.join(shifted) + ' were shifted to match the pair captures '
                'for this report only; the files are untouched.' if shifted else
                'Solo and pair levels agree.' if level else
                'No pair capture to check the solo levels against, so L/R results assume the volume never moved.'),
        }
        if front is not None and fl_n is not None and fr_n is not None:
            fm = (grid >= 300.0) & (grid <= 5000.0)
            halves = 10.0 * np.log10(sum(_db_to_power(v) for v in (fl_n, fr_n)))
            solo_levels['front_stage_minus_pairs_db'] = round(float(np.median((front - halves)[fm])), 2)
        report['sections']['solo_levels'] = solo_levels
        fl_tw, fr_tw, fl_mid, fr_mid, sub = (solos[k] for k in ('fl_tw', 'fr_tw', 'fl_mid', 'fr_mid', 'sub'))

        # 1. Vol-Up Klippel strain classifier
        if sys_sum is not None and sys_up is not None:
            report['sections']['vol_up_strain'] = vol_up_strain_classify(grid, sys_sum, sys_up, ambient_db=amb)

        # 2. Road-noise ERB-masking & ISO 226 daily voicing
        if road is not None and sys_sum is not None:
            report['sections']['road_noise_voicing'] = road_noise_masking_voicing(
                grid, road, sys_sum, cruise_spl_dba=float(getattr(args, 'cruise_spl_dba', 78.0))
            )

        # 3. Duplex-theory frequency-segmented L/R matching (with real AFPX PEQs)
        if fl_tw is not None and fr_tw is not None and fl_mid is not None and fr_mid is not None:
            fl_tot = 10.0 * np.log10(_db_to_power(fl_tw) + _db_to_power(fl_mid))
            fr_tot = 10.0 * np.log10(_db_to_power(fr_tw) + _db_to_power(fr_mid))
            fl_peqs = None
            fr_peqs = None
            if chs and roles['fl_tw'] is not None and roles['fl_mid'] is not None:
                fl_peqs = list(chs[roles['fl_tw']]['peqs']) + list(chs[roles['fl_mid']]['peqs'])
            if chs and roles['fr_tw'] is not None and roles['fr_mid'] is not None:
                fr_peqs = list(chs[roles['fr_tw']]['peqs']) + list(chs[roles['fr_mid']]['peqs'])
            report['sections']['duplex_lr'] = duplex_lr_audit(grid, fl_tot, fr_tot, fl_peqs=fl_peqs, fr_peqs=fr_peqs)

        # 4. De-embedded acoustic-target asymmetric XO synthesis (FL & FR Mid)
        axo = {}
        if chs and amb is not None:
            for side, role_key, mid_arr in (('FL', 'fl_mid', raw['fl_mid']), ('FR', 'fr_mid', raw['fr_mid'])):
                ci = roles[role_key]
                if ci is not None and ci < len(chs) and mid_arr is not None:
                    h_cur = _channel_complex_H(grid, chs[ci], lvls.get(ci, {}).get('db', 0.0), fs=dsp_rate)
                    axo[side] = acoustic_xo_synthesize(
                        grid, mid_arr, amb, h_cur, fc_hz=fc_hz, tweeter_fs_hz=tw_fs_hz
                    )
            if axo:
                report['sections']['acoustic_xo'] = axo

        # 5. All 3 zero-loopback polarity-flip pairs (FL, FR, Sub_Mids)
        def _side_delta_phi_mp(side, tw_key, mid_key):
            tw_i, mid_i = roles[tw_key], roles[mid_key]
            bm = axo.get(side, {}).get('beaming_model') if axo else None
            if not (chs and bm and tw_i is not None and mid_i is not None):
                return None
            h_tw = _channel_complex_H(grid, chs[tw_i], lvls.get(tw_i, {}).get('db', 0.0), fs=dsp_rate)
            h_mid_ac = _channel_complex_H(grid, chs[mid_i], lvls.get(mid_i, {}).get('db', 0.0), fs=dsp_rate) * _biquad_lp2_H(grid, bm['fb_hz'], bm['qb'])
            return np.angle(h_tw / np.where(np.abs(h_mid_ac) > 1e-12, h_mid_ac, 1e-12))

        pairs = {}
        dphi_mp_map = {}
        if fl_tw is not None and fl_mid is not None and fl_n is not None and fl_i is not None:
            dphi_fl = _side_delta_phi_mp('FL', 'fl_tw', 'fl_mid')
            dphi_mp_map['FL'] = dphi_fl
            pairs['FL'] = polarity_flip_phase_audit(grid, fl_tw, fl_mid, fl_n, fl_i, fc_hz=fc_hz, delta_phi_mp_rad=dphi_fl)
        if fr_tw is not None and fr_mid is not None and fr_n is not None and fr_i is not None:
            dphi_fr = _side_delta_phi_mp('FR', 'fr_tw', 'fr_mid')
            dphi_mp_map['FR'] = dphi_fr
            pairs['FR'] = polarity_flip_phase_audit(grid, fr_tw, fr_mid, fr_n, fr_i, fc_hz=fc_hz, delta_phi_mp_rad=dphi_fr)

        sub_for_phase = sub_mono if (sub_pair_is_mono and sub_mono is not None) else (sub if sub is not None else sub_mono)
        mids_for_sub = mids_mono if mids_mono is not None else (
            10.0 * np.log10(_db_to_power(fl_mid) + _db_to_power(fr_mid))
            if (fl_mid is not None and fr_mid is not None) else None
        )
        uncorr_sub = (not sub_pair_is_mono) and (mids_mono is None)
        cur_sub_lp_est = 80.0
        if chs and roles['sub'] is not None and chs[roles['sub']].get('lp_hz'):
            cur_sub_lp_est = float(chs[roles['sub']]['lp_hz'])
        if sub_for_phase is not None and mids_for_sub is not None and sm_n is not None and sm_i is not None:
            pairs['Sub_Mids'] = polarity_flip_phase_audit(
                grid, sub_for_phase, mids_for_sub, sm_n, sm_i,
                fc_hz=cur_sub_lp_est, uncorrelated_sub_mode=uncorr_sub, detect_acoustic_fc=True,
            )
        if pairs:
            report['sections']['polarity_flip_phase'] = pairs

        # Direct Normal-vs-Inverted sub handoff check (works even on 3-capture
        # verification runs that omit fresh solos).
        if sm_n is not None and sm_i is not None:
            ni_sub = _smooth_frac_oct(grid, sm_n, frac=1.0 / 6.0) - _smooth_frac_oct(grid, sm_i, frac=1.0 / 6.0)
            xo_hz = float(pairs['Sub_Mids']['acoustic_fc_hz']) if 'Sub_Mids' in pairs and pairs['Sub_Mids'].get('acoustic_fc_hz') else min(cur_sub_lp_est, 72.0)
            b_lo = (grid >= 66.0) & (grid <= 78.0)
            b_hi = (grid >= 80.0) & (grid <= 95.0)
            report['sections']['sub_phase_check'] = {
                'mode': 'correlated_mono' if sub_pair_is_mono else 'stereo_uncorrelated',
                'eval_fc_hz': round(xo_hz, 1),
                'norm_minus_inv_at_fc_db': round(float(np.interp(xo_hz, grid, ni_sub)), 2),
                'mean_66_78_hz_db': round(float(np.mean(ni_sub[b_lo])), 2),
                'mean_80_95_hz_db': round(float(np.mean(ni_sub[b_hi])), 2),
                'crossover_band_positive': bool(np.min(ni_sub[b_lo]) > 0.0),
                'profile_db': {f'{hz:g}': round(float(np.interp(hz, grid, ni_sub)), 2) for hz in (63, 68, 72, 76, 80, 85, 90, 95, 100)},
            }

            # Optional two-capture phase-step sign verification (--phase-before DIR)
            before_dir = getattr(args, 'phase_before', None)
            if before_dir:
                if not os.path.isdir(before_dir):
                    raise ValueError(f'--phase-before folder not found: {before_dir}')
                bn_m, bi_m = (load_interp(_find_trace(before_dir, n)) for n in _sub_mids_pair_names(mono=True))
                bn_s, bi_s = (load_interp(_find_trace(before_dir, n)) for n in _sub_mids_pair_names(mono=False))
                b_norm = bn_m if bn_m is not None else bn_s
                b_inv = bi_m if bi_m is not None else bi_s
                if b_norm is not None and b_inv is not None:
                    b_sub = load_interp(_find_trace(before_dir, ['Subwoofer Mono.txt', 'Sub Mono.txt', 'Subwoofer.txt', 'Sub.txt']))
                    b_mids = load_interp(_find_trace(before_dir, ['Front Midbass Mono.txt', 'Front Mids Mono.txt', 'Front Mids.txt']))
                    step_fc = xo_hz
                    if b_sub is not None and b_mids is not None:
                        sa_b = _smooth_frac_oct(grid, b_sub, frac=1.0 / 6.0)
                        sb_b = _smooth_frac_oct(grid, b_mids, frac=1.0 / 6.0)
                        srch = (grid >= 45.0) & (grid <= 115.0)
                        if np.any(srch):
                            idx_m = int(np.argmin(np.abs(sa_b[srch] - sb_b[srch])))
                            if float(np.abs(sa_b[srch] - sb_b[srch])[idx_m]) <= 6.0:
                                step_fc = float(grid[srch][idx_m])
                    b_sys_m = load_interp(_find_trace(before_dir, ['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt']))
                    a_sys_m = load_interp(getattr(args, 'mono_sum', None) or _find_trace(folder, ['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt']))
                    b_sys_s = load_interp(_find_trace(before_dir, ['System Sum.txt']))
                    report['sections']['sub_phase_step_verify'] = sub_phase_step_verify(
                        grid, b_norm, b_inv, sm_n, sm_i, fc_hz=step_fc,
                        before_sys_mono_db=b_sys_m, after_sys_mono_db=a_sys_m,
                        before_sys_stereo_db=b_sys_s, after_sys_stereo_db=sys_sum,
                    )

        # 6. Up-front bass node-avoidance & data-driven offset-XO optimizer
        sub_for_upfront = sub if sub is not None else sub_mono
        if front is not None and sub_for_upfront is not None and mids_for_sub is not None:
            cur_sub_lp = 80.0
            cur_mid_hp = 80.0
            if chs and roles['sub'] is not None and chs[roles['sub']].get('lp_hz'):
                cur_sub_lp = float(chs[roles['sub']]['lp_hz'])
            if chs and roles['fl_mid'] is not None and chs[roles['fl_mid']].get('hp_hz'):
                cur_mid_hp = float(chs[roles['fl_mid']]['hp_hz'])
            report['sections']['upfront_bass'] = upfront_bass_audit(
                grid, sub_for_upfront, mids_for_sub, front, target_db, norm_db=sm_n, inv_db=sm_i,
                cur_sub_lp_hz=cur_sub_lp, cur_mid_hp_hz=cur_mid_hp,
            )

        # Shared delay lookups for Barron relative window checks
        rear_ms = None
        front_mid_ms = None
        if chs and roles['rl'] is not None and roles['rr'] is not None:
            dl_r = chs[roles['rl']].get('delay_samples')
            dr_r = chs[roles['rr']].get('delay_samples')
            if dl_r is not None and dr_r is not None:
                rear_ms = (float(dl_r) / (dsp_rate / 1000.0), float(dr_r) / (dsp_rate / 1000.0))
        if chs and roles['fl_mid'] is not None and roles['fr_mid'] is not None:
            dl_f = chs[roles['fl_mid']].get('delay_samples')
            dr_f = chs[roles['fr_mid']].get('delay_samples')
            if dl_f is not None and dr_f is not None:
                front_mid_ms = (float(dl_f) / (dsp_rate / 1000.0), float(dr_f) / (dsp_rate / 1000.0))

        # 7. Defensive Blauert stage-height & hardware-capped rear stagger audit
        if front is not None:
            report['sections']['stage_height'] = stage_height_blauert_audit(
                grid, front, target_db, fl_mid, fl_tw, fr_mid, fr_tw,
                rear_delays_ms=rear_ms, front_mid_delays_ms=front_mid_ms,
            )

        # 8. Differential rear-fill audit (level, glare, L/R balance, delays)
        rear_vs_front_db = None
        if front is not None and rl_tr is not None and rr_tr is not None:
            rf_res = rear_fill_audit(
                grid, rl_tr, rr_tr, front,
                rear_delays_ms=rear_ms, front_mid_delays_ms=front_mid_ms,
            )
            report['sections']['rear_fill'] = rf_res
            rear_vs_front_db = rf_res.get('rear_vs_front_400_1500_db')

        report['sections']['uncorrelated_noise_bias'] = uncorrelated_noise_bias_note(
            rear_vs_front_db=rear_vs_front_db
        )

        # Tone for uncorrelated noise and for mono programme, then candidate tunes and L/R evidence
        report['sections'].update(_session_evidence(
            args, grid, target_db, dsp_rate, load_interp, find, sys_sum, amb,
            dict(solos, rl=rl_tr, rr=rr_tr), bool(odd)))

        # 9. Optional clean-slate psychoacoustic PEQ rehab proposals (PEQ-only de-embed)
        if getattr(args, 'rehab', False) and chs:
            rehab = {}
            rehab_specs = [
                (roles['fl_tw'], raw['fl_tw'], 'tweeter', (fc_hz, 16000.0), 6, 1.5),
                (roles['fr_tw'], raw['fr_tw'], 'tweeter', (fc_hz, 16000.0), 6, 1.5),
                (roles['fl_mid'], raw['fl_mid'], 'midbass/mid', (95.0, 0.90 * fc_hz), 7, 2.5),
                (roles['fr_mid'], raw['fr_mid'], 'midbass/mid', (95.0, 0.90 * fc_hz), 7, 2.5),
                (roles['sub'], raw['sub'], 'sub', (28.0, 75.0), 5, 2.0),
            ]
            rehab_by_ci = {}
            for ci, arr, role, pb, mb, mbst in rehab_specs:
                if ci is None or arr is None or ci >= len(chs):
                    continue
                h_eq = _channel_eq_only_H(grid, chs[ci], fs=dsp_rate)
                he_db = 20.0 * np.log10(np.maximum(np.abs(h_eq), 1e-12))
                pb_m = (grid >= pb[0]) & (grid <= pb[1])
                if not np.any(pb_m):
                    continue
                he_ref = float(np.median(he_db[pb_m]))
                # Cap de-embedding boost at +18 dB to prevent noise-floor amplification
                delta_inv = np.clip(he_ref - he_db, -18.0, 18.0)
                raw_drv = arr + delta_inv
                res = clean_slate_peq_rehab(
                    grid, raw_drv, target_db, ambient_db=amb, measured_db=arr, role=role,
                    passband_hz=pb, fc_hz=(fc_hz if role == 'tweeter' else None),
                    max_bands=mb, fs=dsp_rate, max_boost_db=mbst,
                )
                rehab[f'ch{ci}_{role}'] = res
                rehab_by_ci[ci] = res
            if rehab:
                report['sections']['clean_slate_rehab'] = rehab

            # 10. Crossover-band PEQ phase co-screen on proposed rehab vs current EQ
            if pairs and rehab_by_ci:
                xo_screen = {}
                for side, tw_k, mid_k, tw_arr, mid_arr, n_arr, i_arr in (
                    ('FL', 'fl_tw', 'fl_mid', fl_tw, fl_mid, fl_n, fl_i),
                    ('FR', 'fr_tw', 'fr_mid', fr_tw, fr_mid, fr_n, fr_i),
                ):
                    p_res = pairs.get(side)
                    tw_i, mid_i = roles[tw_k], roles[mid_k]
                    if not (p_res and p_res.get('status') == 'OK' and tw_i in rehab_by_ci and mid_i in rehab_by_ci):
                        continue
                    def _cand_delta_H(ci):
                        h_old = _channel_eq_only_H(grid, chs[ci], fs=dsp_rate)
                        h_new = np.ones_like(grid, dtype=np.complex128)
                        for p in rehab_by_ci[ci].get('peqs', []):
                            h_new *= tunelib.peaking_H(grid, p['f_hz'], p['q'], p['g_db'], fs=dsp_rate)
                        return h_new / np.where(np.abs(h_old) > 1e-12, h_old, 1e-12)
                    p_a = _db_to_power(tw_arr)
                    p_b = _db_to_power(mid_arr)
                    rho = np.clip((_db_to_power(n_arr) - _db_to_power(i_arr)) / np.maximum(4.0 * np.sqrt(p_a * p_b), 1e-30), -1.1, 1.1)
                    signed_phi = None
                    if p_res.get('sign_known') and dphi_mp_map.get(side) is not None:
                        dt_s = float(p_res['residual_delay_ms']) / 1000.0
                        pol_off = math.pi if int(p_res['polarity']) == -1 else 0.0
                        signed_phi = dphi_mp_map[side] + 2.0 * np.pi * grid * dt_s + pol_off
                    xo_screen[side] = xo_peq_phase_screen(
                        grid, tw_arr, mid_arr, _cand_delta_H(tw_i), _cand_delta_H(mid_i),
                        fc_hz=fc_hz, rho=rho, gamma_hat=float(p_res['gamma_hat']),
                        sign_known=bool(p_res.get('sign_known')), signed_phase_rad=signed_phi,
                    )
                if xo_screen:
                    report['sections']['rehab_xo_phase_screen'] = xo_screen

        # Never drop a capture silently
        unused = sorted(fn for fn in os.listdir(folder) if fn.lower().endswith('.txt') and fn not in used)
        report['captures'] = {'used': sorted(used), 'not_used': unused}
        notes = [f'{side} {what}: not run, no tweeter-inverted capture was recognised'
                 for side, n_arr, i_arr, what in (('FL', fl_n, fl_i, 'phase check'), ('FR', fr_n, fr_i, 'phase check'))
                 if n_arr is not None and i_arr is None]
        if unused:
            notes.append('Some captures were not recognised by name: check captures.not_used.')
        if notes:
            report['captures']['warnings'] = notes

    return report


if __name__ == '__main__':
    print('Import zero_loopback or run via: python pipeline.py umik-audit ...')
    sys.exit(0)
