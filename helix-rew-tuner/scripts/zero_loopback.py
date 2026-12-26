#!/usr/bin/env python3
"""Zero-loopback UMIK-1 MMM & psychoacoustic audit suite (v1.51.2).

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
import measure
import mmm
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
    for line in measure._read_lines(path):
        s = line.strip().lstrip('"')
        if not s or s[0] in '*#/' or s[0].isalpha():
            continue
        parts = measure._split_row(s.replace(';', ' '))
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
    step = np.diff(f_arr)
    if (np.any(step < 0.0) and np.any(step > 0.0)) or np.max(v_arr) > 250.0:
        # "1,000.5" or "20,5,72,3" splits in the wrong place and reads as plausible numbers
        raise ValueError(f'The numbers in {path} do not read as frequency and level. Export it again from REW '
                         'as text, with no thousands separator and with a tab or space between columns.')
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
    crossover_phase_rad=None,
):
    """Recover discrete polarity, residual delay magnitude & coherence from
    magnitude-only Normal vs Inverted MMM pairs (no loopback required).
    crossover_phase_rad: phase between the two crossover filters alone, without the
    driver roll-off that delta_phi_mp_rad also holds."""
    if crossover_phase_rad is None:
        crossover_phase_rad = delta_phi_mp_rad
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

    # 1/6 octave first: single-bin scatter between captures is not a level mismatch
    e_err_db = (_smooth_frac_oct(f, 10.0 * np.log10(np.maximum(pnorm + pinv, 1e-30)), frac=1.0 / 6.0)
                - _smooth_frac_oct(f, 10.0 * np.log10(denom_sum), frac=1.0 / 6.0))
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
    if rho_p90 < 0.25 and crossover_phase_rad is not None:
        # 18 dB/oct slopes: two drivers 90 deg apart read the same normal and inverted, however good the sweep
        electrical = np.abs(np.cos(np.asarray(crossover_phase_rad, dtype=np.float64)[ov_mask]))
        if float(np.percentile(electrical, 90)) < 0.35:
            return {
                'status': 'CANNOT_TELL',
                'fc_hz': fc,
                'energy_err_rms_db': round(e_rms_db, 3),
                'rho_p90': round(rho_p90, 3),
                'advice': (
                    'The crossovers in this tune put these two drivers about 90 degrees apart, which is normal for '
                    '18 dB/oct slopes. Normal and Inverted then read the same, so this pair cannot show whether the '
                    'timing or polarity is right. Do not change either from this result. Use timed sweeps to check it.'
                ),
            }
    if rho_p90 < 0.25:
        return {
            'status': 'DECOHERENT_SWEEP',
            'fc_hz': fc,
            'energy_err_rms_db': round(e_rms_db, 3),
            'rho_p90': round(rho_p90, 3),
            'advice': (
                'Spatial coherence collapsed (<0.25). Keep polarity-flip MMM sweeps compact '
                '(12-16 cm diameter along the ear axis) for mid/tweeter pairs.' if is_front else
                'Normal and sub-inverted read almost the same, so this pair cannot show the phase. Do not change the '
                'sub from this result: take timed sweeps of the sub and front mids and use `bass-trials`.'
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
    # Share of the overlap-band variation the fit explains, and whether the captures
    # prefer its delay to no delay at all. Without both, the delay is only noise.
    rho_mean = float(np.sum(w_fit * rho_band) / np.sum(w_fit))
    rho_var = float(np.sum(w_fit * (rho_band - rho_mean) ** 2) / np.sum(w_fit))
    fit_r2 = max(0.0, 1.0 - rmse_best ** 2 / max(rho_var, 1e-12))
    rmse_zero = best_by_dt.get(dt_grid[len(dt_grid) // 2], (rmse_best,))[0]
    delay_supported = bool(fit_r2 >= 0.5 and (rmse_zero - rmse_best) > 0.03)

    # Power-average +-1/6 octave: one noisy bin must not decide the corridor
    near = (f >= fc / 2.0 ** (1.0 / 6.0)) & (f <= fc * 2.0 ** (1.0 / 6.0))
    rho_at_fc = float(np.interp(fc, f, rho_all)) if not np.any(near) else float(np.clip(
        np.mean((pnorm - pinv)[near]) / max(float(np.mean(denom_cross[near])), 1e-30), -1.1, 1.1))
    norm_rho_fc = float(np.clip(rho_at_fc / max(gamma_best, 0.25), -1.0, 1.0))
    phase_mag_deg_fc = float(np.rad2deg(np.arccos(norm_rho_fc)))
    # Lost coherence can only make the raw phase read nearer 90 deg, so raw inside 60 is
    # safe. The coherence-corrected figure counts only when the fit is a good one.
    raw_phase_deg_fc = float(np.rad2deg(np.arccos(np.clip(rho_at_fc, -1.0, 1.0))))
    within_60 = phase_mag_deg_fc <= 60.0
    if within_60 and raw_phase_deg_fc > 60.0 and not (fit_r2 >= 0.5 and gamma_best >= 0.6):
        within_60 = None

    dt_ms = dt_best * 1000.0
    # Half a cycle of delay plus a polarity flip looks like no delay near fc, so a
    # magnitude-only fit cannot separate the two.
    half_cycle_ms = 500.0 / fc
    ambiguous_half_cycle = (abs(dt_ms) > 0.6 * half_cycle_ms) or (
        pol_best == -1 and abs(dt_ms) > 0.4 * half_cycle_ms)
    # The inverted capture already is the flipped sub, so read that gain before any fit
    third = (f >= fc / 2.0 ** (1.0 / 3.0)) & (f <= fc * 2.0 ** (1.0 / 3.0))
    flip_gain_db = None
    flip_measured, flip_cost = False, ''
    if not is_front and np.any(third):
        flip_gain_db = float(np.mean((_smooth_frac_oct(f, p_inv_db, frac=1.0 / 6.0)
                                      - _smooth_frac_oct(f, p_norm_db, frac=1.0 / 6.0))[third]))
        flip_by_third = _smooth_frac_oct(f, p_inv_db) - _smooth_frac_oct(f, p_norm_db)
        worst = int(np.argmin(np.where(ov_mask, flip_by_third, np.inf)))
        # A flip that costs something elsewhere must still win over the whole overlap
        flip_measured = bool(flip_gain_db >= 1.5 and (
            flip_by_third[worst] >= -1.0 or np.mean(flip_by_third[ov_mask]) >= 1.5))
        if flip_by_third[worst] < -1.0:
            flip_cost = f', but {flip_by_third[worst]:+.1f} dB near {f[worst]:.0f} Hz'
    sub_trials = []
    if is_front:
        lock = 'Keep FL/FR physical delays locked (never shift one front side to fix crossover phase). '
        if within_60:
            action = lock + 'Phase at the crossover is inside the 60 deg corridor: no change needed.'
        elif within_60 is None:
            action = lock + (
                'Phase at the crossover is undetermined: the captures do not fit one delay well enough. Change nothing '
                'from this result. Repeat the normal and inverted captures with a compact mic path.')
        else:
            action = lock + 'Fix phase with polarity, asymmetric acoustic XO, or crossover-band PEQ placement.'
    elif within_60 and not flip_measured:
        action = 'Phase at the crossover is inside the 60 deg corridor: no delay or polarity change.'
    else:
        if flip_measured:
            sub_trials.append({'sub_delay_change_ms': 0.0, 'flip_sub_polarity': True})
        if within_60 is False and delay_supported and not ambiguous_half_cycle and abs(dt_ms) >= 0.25:
            sub_trials += [{'sub_delay_change_ms': round(d, 2), 'flip_sub_polarity': pol_best == -1}
                           for d in ((dt_ms,) if sign_known else (abs(dt_ms), -abs(dt_ms)))]
        sweeps = 'take timed sweeps of the sub and front mids and use `bass-trials`.'
        if sub_trials:
            action = 'Sub trials, one at a time, each re-measured before it is kept: ' + '; '.join(
                f'flip sub polarity only, no delay change (already measured: {flip_gain_db:+.1f} dB around the crossover{flip_cost})'
                if flip_measured and n == 0 else
                f"{t['sub_delay_change_ms']:+.2f} ms with sub polarity {'flipped' if t['flip_sub_polarity'] else 'unchanged'}"
                for n, t in enumerate(sub_trials)) + '.'
            if len(sub_trials) == 1 and flip_measured:
                action += ' This result gives no sub delay. If the join is still weak after the flip, ' + sweeps
        elif within_60 is None:
            action = ('Phase at the crossover is undetermined: the captures do not fit one delay well enough to say it is '
                      'inside the 60 deg corridor. Do not change the sub from this result: ' + sweeps)
        elif ambiguous_half_cycle:
            action = (
                'Phase at the crossover is outside the 60 deg corridor, but this fit cannot separate a polarity flip '
                'from about half a cycle of delay. Do not change the sub from this result: ' + sweeps)
        else:
            action = ('Phase at the crossover looks outside the 60 deg corridor, but the captures do not support a delay '
                      'figure. Do not change the sub from this result: ' + sweeps)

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
        'fit_r2': round(fit_r2, 3),
        'delay_supported': delay_supported,
        'phase_abs_deg_at_fc': round(phase_mag_deg_fc, 1),
        'raw_phase_abs_deg_at_fc': round(raw_phase_deg_fc, 1),
        'within_60_deg_corridor': within_60,
        'front_delay_locked': is_front,
        'uncorrelated_sub_mode': bool(uncorrelated_sub_mode),
        'ambiguous_half_cycle': bool(ambiguous_half_cycle),
        'flip_gain_measured_db': None if flip_gain_db is None else round(flip_gain_db, 1),
        'sub_trials': sub_trials,
        'action': action,
    }
    if not is_front and uncorrelated_sub_mode:
        out['note'] = (
            'Stereo uncorrelated noise caps observable Front Mids + Sub coherence at cos(delta_phi_LR / 2); '
            'gamma_hat absorbs that ceiling automatically. Prefer correlated mono captures for sub/midbass phase.'
        )
    return out


# What one repeat of an unchanged capture can move a level by, dB. A change in the
# sub + midbass sum smaller than this is not evidence either way.
STEP_MIN_GAIN_DB = 0.6


def _sum_gain_db(norm_db, inv_db):
    """Level of the normal sum against the same two drivers added without phase, dB.
    +3 is fully in phase at equal level, 0 is a quarter cycle apart. Normal and
    inverted share one level, so a volume change between sessions cancels."""
    pn, pi = _db_to_power(norm_db), _db_to_power(inv_db)
    return 10.0 * np.log10(np.maximum(2.0 * pn / np.maximum(pn + pi, 1e-30), 1e-6))


def _wrap_deg(x):
    return (float(x) + 180.0) % 360.0 - 180.0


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
    step_rad=None,
):
    """Did one phase-only step on the sub help, and what phase is left?

    The verdict is the change in the sub + midbass sum at the crossover, so a step
    that helps but does not finish the job is told apart from a wrong one. With
    step_rad (how far the sub's phase was advanced at each frequency, read from the
    two tunes) the two pairs also give the signed phase: see sub_phase_from_step.
    """
    f = np.asarray(freqs, dtype=np.float64)
    fc = float(fc_hz)

    def sm(x, frac=1.0 / 6.0):
        return _smooth_frac_oct(f, x, frac=frac)

    ni_before = sm(before_norm_db) - sm(before_inv_db)
    ni_after = sm(after_norm_db) - sm(after_inv_db)
    ni_after_12 = sm(after_norm_db, 1.0 / 12.0) - sm(after_inv_db, 1.0 / 12.0)
    gain_before = _sum_gain_db(sm(before_norm_db), sm(before_inv_db))
    gain_after = _sum_gain_db(sm(after_norm_db), sm(after_inv_db))
    change = gain_after - gain_before

    def at(arr, hz):
        return float(np.interp(hz, f, arr))

    xo_band = (f >= fc * 0.90) & (f <= fc * 1.10)
    hi_band = (f >= fc * 1.10) & (f <= fc * 1.35)

    def band_mean(arr, m, fallback):
        return float(np.mean(arr[m])) if np.any(m) else fallback

    b_fc, a_fc = at(ni_before, fc), at(ni_after, fc)
    b_band, a_band = band_mean(ni_before, xo_band, b_fc), band_mean(ni_after, xo_band, a_fc)
    d_fc = at(change, fc)
    d_band = band_mean(change, xo_band, d_fc)

    # In a cancellation a capture error lands on the sum undiluted, so ask for up to twice the change.
    inv_share = [1.0 - 10.0 ** (at(g, fc) / 10.0) / 2.0 for g in (gain_before, gain_after)]
    need = STEP_MIN_GAIN_DB * max(1.0, 2.0 * math.sqrt((inv_share[0] ** 2 + inv_share[1] ** 2) / 2.0))

    if min(d_fc, d_band) >= need:
        if a_fc >= 0.8:
            verdict = 'PASS_SIGN_CONFIRMED'
            advice = (f'The step raised the sub + midbass sum by {d_fc:.1f} dB at the crossover and the two now add. '
                      'Keep the phase step.')
        else:
            verdict = 'RIGHT_DIRECTION_NOT_ENOUGH'
            state = 'cancel there' if a_fc < 0.0 else 'barely add there'
            advice = (f'The step raised the sub + midbass sum by {d_fc:.1f} dB at the crossover, but the two still '
                      f'{state}. Keep the step and take one more in the same direction, then re-capture.')
    elif max(d_fc, d_band) <= -need:
        verdict = 'FAIL_WRONG_DIRECTION'
        advice = (f'The step cost {-d_fc:.1f} dB of sub + midbass sum at the crossover: '
                  'revert to the previous all-pass/delay setting.')
    elif abs(d_fc) < STEP_MIN_GAIN_DB and min(at(gain_before, fc), at(gain_after, fc)) >= 2.3:
        verdict = 'INCONCLUSIVE'
        advice = ('The sub and midbass already add almost fully at the crossover, before and after the step. '
                  'There is nothing left to gain here: keep whichever setting you started with.')
    else:
        verdict = 'INCONCLUSIVE'
        advice = (f'The step changed the sub + midbass sum by {d_fc:+.1f} dB at the crossover and {d_band:+.1f} dB '
                  'across the 10% either side: too little, or too uneven, to tell from one capture to the next. '
                  'Repeat the Normal/Inverted pair once before keeping or reverting.')

    out = {
        'status': verdict,
        'fc_hz': round(fc, 1),
        'sum_change_at_fc_db': round(d_fc, 2),
        'sum_change_xo_band_db': round(d_band, 2),
        'sum_change_needed_db': round(need, 2),
        'norm_minus_inv_before_fc_db': round(b_fc, 2),
        'norm_minus_inv_after_fc_db': round(a_fc, 2),
        'norm_minus_inv_after_fc_1_12_db': round(at(ni_after_12, fc), 2),
        'swing_at_fc_db': round(a_fc - b_fc, 2),
        'xo_band_mean_before_db': round(b_band, 2),
        'xo_band_mean_after_db': round(a_band, 2),
        'xo_band_swing_db': round(a_band - b_band, 2),
        'upper_band_mean_after_db': round(float(np.mean(ni_after[hi_band])), 2) if np.any(hi_band) else None,
        'profile_norm_minus_inv_after_db': _xo_profile(f, ni_after, fc),
        'advice': advice,
    }

    if step_rad is not None:
        out['signed_phase'] = sub_phase_from_step(
            f, before_norm_db, before_inv_db, after_norm_db, after_inv_db, step_rad, fc)
        if verdict == 'PASS_SIGN_CONFIRMED' and out['signed_phase']['status'] == 'STEP_NEAR_HALF_CYCLE':
            out['signed_phase']['advice'] = ('A polarity flip, or a step of about half a cycle, cannot show early or late. '
                                             'That is fine here: the two now add, so no further step is needed.')

    anc = (f >= 300.0) & (f <= 3000.0)
    if before_sys_stereo_db is not None and after_sys_stereo_db is not None:
        bs, as_ = sm(before_sys_stereo_db), sm(after_sys_stereo_db)
        vol_shift = float(np.median((as_ - bs)[anc])) if np.any(anc) else 0.0
        out['stereo_gain_at_fc_db'] = round(at(as_ - bs, fc) - vol_shift, 2)
        out['stereo_level_shift_db'] = round(vol_shift, 3)
        out['stereo_coupling_note'] = (
            'Shared L+R subwoofer feeds couple partially with FL/FR midbasses in stereo too; '
            'never assume a sub phase move leaves stereo summation unchanged.'
        )
    if before_sys_mono_db is not None and after_sys_mono_db is not None:
        bm, am = sm(before_sys_mono_db), sm(after_sys_mono_db)
        hf = (f >= 3000.0) & (f <= 12000.0)
        m_shift = float(np.median((am - bm)[hf])) if np.any(hf) else 0.0
        out['mono_gain_at_fc_db'] = round(at(am - bm, fc) - m_shift, 2)
        out['mono_level_shift_db'] = round(m_shift, 3)
    return out


def _xo_profile(f, arr, fc):
    """A curve sampled at 1/6-octave steps either side of the crossover in use."""
    return {f'{fc * 2.0 ** (k / 6.0):.0f}': round(float(np.interp(fc * 2.0 ** (k / 6.0), f, arr)), 2)
            for k in range(-2, 5)}


def sub_phase_from_step(freqs, before_norm_db, before_inv_db, after_norm_db, after_inv_db,
                        step_rad, fc_hz, noise_db=0.5):
    """Signed sub-to-midbass phase from two Normal/Inverted pairs either side of a
    KNOWN phase step on the sub (radians the sub was advanced, per frequency).

    One pair gives only the cosine of the phase. The second pair, with the phase
    moved by a known amount, gives the sine as well, so early and late separate.
    The range moves each of the four captures by +-noise_db, one at a time.
    A prediction: one trial, re-captured, before anything is kept.
    """
    f = np.asarray(freqs, dtype=np.float64)
    fc = float(fc_hz)
    step = np.asarray(step_rad, dtype=np.float64)
    band = (f >= fc / 2.0 ** 0.5) & (f <= fc * 2.0 ** 0.5)
    near = (f >= fc / 2.0 ** (1.0 / 6.0)) & (f <= fc * 2.0 ** (1.0 / 6.0))
    step_full = float(np.degrees(np.interp(fc, f, np.unwrap(step))))    # a step past half a cycle keeps its direction
    step_fc = _wrap_deg(step_full)
    base = {'step_deg_at_fc': round(step_fc, 1)}
    if np.count_nonzero(near & (np.abs(np.sin(step)) >= 0.25)) < 3:
        if abs(step_fc) < 1.0:
            why = ('The two tunes hold the same sub phase at the crossover: check that the earlier tune given is the '
                   'one that was loaded for the earlier pair.')
        elif abs(step_fc) > 90.0:
            why = 'The step is too close to half a cycle at the crossover to tell early from late.'
        else:
            why = 'The step moved the phase by too little at the crossover to read its sign.'
        return dict(base, status='STEP_TOO_SMALL' if abs(step_fc) <= 90.0 else 'STEP_NEAR_HALF_CYCLE',
                    advice=why + ' Use a step of 20 to 160 degrees there.')
    caps = [_smooth_frac_oct(f, x, frac=1.0 / 6.0)
            for x in (before_norm_db, before_inv_db, after_norm_db, after_inv_db)]

    def solve(shift):
        bn, bi, an, ai = (_db_to_power(c + d) for c, d in zip(caps, shift))
        # The two sessions need not share a volume: N + I is 2(A+B) in both.
        k = float(np.median((bn + bi)[band] / np.maximum((an + ai)[band], 1e-30)))
        c, papb, valid = mmm.cross_spectrum_flip(f, bn, bi, an * k, ai * k, step_rad=step)
        m = near & valid
        turned = c * np.exp(1j * step)      # per bin: a mean of a step that wraps at 180 is wrong
        return float(np.degrees(np.angle(np.sum(turned[m])))), turned, papb, valid

    now, c_now, papb, valid = solve((0.0,) * 4)
    dev = []
    for i in range(4):
        for sign in (1.0, -1.0):
            shift = [0.0] * 4
            shift[i] = sign * float(noise_db)
            dev.append(_wrap_deg(solve(shift)[0] - now))
    spread = math.sqrt(sum(max(abs(dev[2 * i]), abs(dev[2 * i + 1])) ** 2 for i in range(4)))
    lo, hi = now - spread, now + spread
    m = near & valid
    aligned = float(np.mean(papb[m] + 2.0 * np.abs(c_now[m])))
    left = 10.0 * math.log10(aligned / max(float(np.mean(papb[m] + 2.0 * np.real(c_now[m]))), 1e-30))
    out = dict(base, phase_now_deg=round(now, 0), range_deg=[round(lo, 0), round(hi, 0)],
               phase_before_step_deg=round(_wrap_deg(now - step_fc), 0),
               most_left_to_gain_at_fc_db=round(left, 1),
               reads='positive: the sub is ahead of the midbass; negative: it is late. This rests on the two tunes, '
                     f'which moved the sub {step_full:+.0f} degrees at the crossover (plus is earlier). If that is not the '
                     'change made, the tune files are swapped or wrong and early and late come out reversed')

    def misfit(n, i, c):
        pn, pi = _db_to_power(n), _db_to_power(i)
        return float(np.mean(np.abs((pn - pi) / (pn + pi) - 2.0 * np.real(c) / np.maximum(papb, 1e-30))[m]))
    if max(misfit(caps[0], caps[1], c_now * np.exp(-1j * step)), misfit(caps[2], caps[3], c_now)) > 0.15:
        return dict(base, status='TUNES_DO_NOT_FIT',
                    advice='No sub phase fits both pairs with the step between these two tunes. Check that each tune is '
                           'the one that was loaded for its pair.')
    if hi >= 180.0 or lo <= -180.0:
        return dict(out, status='SIGN_NOT_RESOLVED',
                    advice='The sub is close to half a cycle out at the crossover, so early and late cannot be told '
                           'apart. The sub-inverted capture already shows the sum with the sub polarity flipped: '
                           'compare that before any more delay or all-pass.')
    if lo <= 0.0 <= hi or spread >= 90.0:
        return dict(out, status='SIGN_NOT_RESOLVED',
                    advice='Early or late cannot be told apart within one capture to the next. '
                           'Make no further phase change from this.')
    out['status'] = 'SIGN_RESOLVED'
    side = 'late' if now < 0 else 'early'
    check = (f'First check: these tunes say the step made the sub {"earlier" if step_full > 0 else "later"} at the crossover. '
             'If you moved it the other way, --afpx and --phase-before-afpx are swapped: ignore this and run it again with them the other way round. ')
    span = 500.0 / fc
    half = papb / 2.0
    # Bins where the step is near 0 or 180 degrees cannot be read. Carry their neighbours
    # across, so the trial is checked over the whole band and not only where it was easy.
    rho = c_now / np.maximum(papb, 1e-30)
    c_all = np.where(valid, c_now, papb * (np.interp(f, f[valid], rho.real[valid])
                                           + 1j * np.interp(f, f[valid], rho.imag[valid])))
    rows, _sel = mmm.alignment_table(
        f, half, half, c_all, (fc / 2.0 ** 0.5, fc * 2.0 ** 0.5), np.ones_like(valid),
        10.0 * np.log10(np.maximum(papb + 2.0 * np.real(c_all), 1e-30)),
        np.arange(-span, span + 1e-9, 0.05), try_invert=False)
    best = mmm.timing_choices([r for r in rows if r['worst_bin_change_db'] >= -STEP_MIN_GAIN_DB], STEP_MIN_GAIN_DB)[0]
    if best['timing_only_db'] < STEP_MIN_GAIN_DB or best['delay_ms'] == 0:
        return dict(out, next_trial=None,
                    advice=check + f'The sub reads {side} by about {abs(now):.0f} degrees at the crossover, but no delay gains '
                           f'{STEP_MIN_GAIN_DB} dB across the crossover band. Leave the sub timing alone.')
    out['next_trial'] = {'sub_delay_change_ms': round(-best['delay_ms'], 2),
                         'predicted_band_gain_db': round(best['timing_only_db'], 1),
                         'worst_window_db': round(best['worst_window_db'], 1)}
    return dict(out, advice=check + (
        f'The sub reads {side} by about {abs(now):.0f} degrees at the crossover (range {abs(hi if now < 0 else lo):.0f} to '
        f'{abs(lo if now < 0 else hi):.0f}). One trial: change the sub delay by {-best["delay_ms"]:+.2f} ms, or the same '
        'phase with its all-pass, then re-capture the pair before keeping it. This is a prediction, not a setting.'))


def _phase_only_H(freqs, ch, fs):
    """All-pass, delay, polarity and Phase control of one channel (no magnitude)."""
    H = np.ones_like(freqs, dtype=np.complex128)
    for sl in ch.get('slots', []):
        if sl.get('type_code') not in ('19', '20') or sl.get('bypassed') or not sl.get('F'):
            continue
        order = 1 if sl['type_code'] == '19' else 2
        H = H * tunelib.allpass_H(freqs, sl['F'], sl.get('Q') or 0.7, order=order, fs=fs)
        if sl.get('apf_i_raw') == '1':
            H = -H
    if ch.get('polarity') == 'inverted':
        H = -H
    if ch.get('phase_deg') and ch.get('phase_reference_hz'):
        H = H * tunelib.helix_phase_rotation_H(freqs, ch['phase_deg'], ch['phase_reference_hz'], fs)
    return H * np.exp(-2j * np.pi * freqs * float(ch.get('delay_samples') or 0.0) / fs)


def sub_step_between_tunes(freqs, before_afpx, after_afpx, fs):
    """(radians the sub was advanced against the front mids, or None, why not)."""
    f = np.asarray(freqs, dtype=np.float64)
    tunes, both = [], []
    for path in (before_afpx, after_afpx):
        xml = afpx.decode(path)
        chs, lvls = afpx.channels(xml), afpx.read_output_levels(xml)
        both.append(chs)
        roles = _resolve_channel_roles(chs)
        subs = [c['index'] for c in chs if c.get('inferred_role') == 'sub']
        three_way = _three_way_front(chs)
        mids = three_way[0] if three_way else [roles[k] for k in ('fl_mid', 'fr_mid') if roles[k] is not None]
        if not subs or not mids:
            return None, 'the sub or the front midbass channels could not be found in the tune'
        tunes.append({i: (_channel_complex_H(f, chs[i], lvls.get(i, {}).get('db', 0.0), fs=fs),
                          _phase_only_H(f, chs[i], fs)) for i in subs + mids})
        tunes[-1]['ids'] = (subs, mids)
    if tunes[0]['ids'] != tunes[1]['ids']:
        return None, 'the two tunes do not have the same sub and midbass channels'
    subs, mids = tunes[0]['ids']
    kinds = [[(c.get('hp_char_idx'), c.get('lp_char_idx')) for c in chs if c['index'] in subs + mids] for chs in both]
    if kinds[0] != kinds[1]:
        return None, 'the crossover type of the sub or midbass also changed, so this was not a phase-only step'
    b = (f >= 30.0) & (f <= 200.0)
    turn = {}
    for i in subs + mids:
        (mag_a, ph_a), (mag_b, ph_b) = tunes[0][i], tunes[1][i]
        ratio = mag_b / np.where(np.abs(mag_a) > 1e-12, mag_a, 1e-12)
        if np.max(np.abs(20.0 * np.log10(np.maximum(np.abs(ratio[b]), 1e-12)))) > 0.25:
            return None, f'channel {i} also changed in level, EQ or crossover, so this was not a phase-only step'
        turn[i] = ph_b / ph_a

    def same(ids):
        return all(np.max(np.abs(np.angle(turn[i][b] / turn[ids[0]][b]))) < math.radians(2.0) for i in ids)
    if not same(subs) or not same(mids):
        return None, 'the sub channels, or the left and right midbass, were not all moved by the same step'
    return np.angle(turn[subs[0]] / turn[mids[0]]), None


# ---------------------------------------------------------------------------
# 2. Rank 1: De-embedded acoustic-target asymmetric XO synthesizer
# ---------------------------------------------------------------------------
XO_KEEP_GAIN_DB = 1.0  # smaller predicted gains than this are not worth a crossover change


def acoustic_xo_synthesize(
    freqs,
    mid_solo_db,
    ambient_db,
    cur_elec_H,
    fc_hz=2000.0,
    tweeter_fs_hz=None,
    max_inv_db=18.0,
    min_snr_db=12.0,
    lambda_phi=20.0,
    eq_H=None,
    cur_lp_H=None,
    tw_hp_H=None,
    tweeter_hp_hz=None,
):
    """De-embed natural door-midbass roll-off (SNR-gated, +18 dB cap) and
    recommend Helix-native asymmetric midbass LPF settings targeting true
    acoustic LR24 summation at fc_hz (advisory only).

    eq_H is the PEQs and shelves in the channel, cur_lp_H its present low-pass
    and tw_hp_H the tweeter's present high-pass. The present setting is scored
    beside the best low-pass with the PEQs kept and with them removed, and it
    stays unless a change gains XO_KEEP_GAIN_DB in the predicted sum."""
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
    fb_grid = np.geomspace(1100.0, 12000.0, 59)
    for fb in fb_grid:
        for qb in (0.45, 0.55, 0.65, 0.75, 0.90, 1.05):
            h_b = _biquad_lp2_H(f_fit, fb, qb)
            m_b = 20.0 * np.log10(np.maximum(np.abs(h_b), 1e-12))
            offset = float(np.median(y_fit - m_b))
            offset = float(np.clip(offset, -4.0, 4.0))
            err = float(np.mean((y_fit - (m_b + offset)) ** 2))
            if best_beam is None or err < best_beam[0]:
                best_beam = (err, float(fb), float(qb), offset)

    beam_mse, fb_opt, qb_opt, beam_off = best_beam
    # A driver with no roll-off of its own: keep the simpler model when it fits as well.
    flat_off = float(np.clip(np.median(y_fit), -4.0, 4.0))
    flat_mse = float(np.mean((y_fit - flat_off) ** 2))
    no_rolloff = math.sqrt(flat_mse) <= math.sqrt(beam_mse) + 0.1
    if no_rolloff:
        beam_mse, fb_opt, qb_opt, beam_off = flat_mse, None, None, flat_off
        H_mid_raw = np.full(f.shape, 10.0 ** (beam_off / 20.0), dtype=np.complex128)
    else:
        H_mid_raw = _biquad_lp2_H(f, fb_opt, qb_opt) * (10.0 ** (beam_off / 20.0))
    at_limit = not no_rolloff and (fb_opt <= fb_grid[0] * 1.001 or fb_opt >= fb_grid[-1] * 0.999)

    # What the model misses (peaks and dips) is still in the driver, and the PEQs
    # may be there to correct it. Hold the end values where nothing was measured.
    seen = valid_mask & (f >= 400.0) & (f <= 5000.0)
    miss_db = np.interp(np.log10(f), np.log10(f[seen]),
                        (raw_norm_db - 20.0 * np.log10(np.maximum(np.abs(H_mid_raw), 1e-12)))[seen])
    H_drv = H_mid_raw * 10.0 ** (miss_db / 20.0) * np.exp(
        1j * tunelib.minphase_from_mag(f, miss_db, fs=max(48000.0, 2.0 * float(f[-1]))))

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
    sum_mask = (f_xo <= 2.0 * fc_hz)
    hp_xo = tunelib.crossover_H(f_xo, 'hp', 'LR', 24, fc_hz)

    def ripple(h_mid, h_tw):
        s_db = 20.0 * np.log10(np.maximum(np.abs(h_mid + h_tw)[sum_mask], 1e-12))
        return float(np.sqrt(np.mean(s_db ** 2)))

    def score(h_ac_xo):
        """(cost, trim, phase error, dB rms the sum with an LR24 tweeter is off flat)"""
        mag_xo = 20.0 * np.log10(np.maximum(np.abs(h_ac_xo), 1e-12))
        # Optimal trim within +-2.5 dB
        trim = float(np.clip(np.sum(w_xo * (tmag_xo - mag_xo)), -2.5, 2.5))
        mag_err = (mag_xo + trim) - tmag_xo
        ph_err = np.angle(np.exp(1j * (np.angle(h_ac_xo) - tph_xo)))
        cost = float(np.sum(w_xo * (mag_err ** 2 + lambda_phi * (ph_err ** 2))))
        return (cost, trim, float(np.interp(fc_hz, f_xo, np.rad2deg(ph_err))),
                ripple(h_ac_xo * 10.0 ** (trim / 20.0), hp_xo))

    # Channel EQ relative to its own passband level, so level alone is never scored
    eq_c = np.ones(f.shape, dtype=np.complex128) if eq_H is None else np.asarray(eq_H, dtype=np.complex128)
    eq_pb_db = float(np.median(20.0 * np.log10(np.maximum(np.abs(eq_c[pb_mask]), 1e-12)))) if np.any(pb_mask) else 0.0
    eq_c = eq_c * 10.0 ** (-eq_pb_db / 20.0)
    if cur_lp_H is None:
        cur_lp = He / np.where(np.abs(eq_c) > 1e-12, eq_c, 1e-12) * 10.0 ** (-he_ref / 20.0)
    else:
        cur_lp = np.asarray(cur_lp_H, dtype=np.complex128)
    cur_ac = (H_drv * eq_c * cur_lp)[xo_mask]
    cur_cost, cur_trim, cur_ph, cur_sum = score(cur_ac)
    tw_xo = None if tw_hp_H is None else np.asarray(tw_hp_H, dtype=np.complex128)[xo_mask]

    def ripple_now(h_mid, trims):
        # With the tweeter high-pass that is in the tune. Either polarity: the
        # polarity check judges that from the pair captures.
        return min(ripple(h_mid * 10.0 ** (t / 20.0), sg * tw_xo) for t in trims for sg in (1.0, -1.0))

    if tw_xo is not None:
        # A matched pair of another type (LR12, BW18) is healthy too.
        cur_sum = ripple_now(cur_ac, (0.0, cur_trim))

    lp_grid = np.linspace(0.7 * fc_hz, 1.6 * fc_hz, 19)
    specs = [
        ('LR24', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'LR', 24, flp), None),
        ('BW18', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'BW', 18, flp), None),
        ('BW12', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'BW', 12, flp), None),
        ('LR12', lambda fx, flp: tunelib.crossover_H(fx, 'lp', 'LR', 12, flp), None),
    ]
    for q_sd in (0.45, 0.55, 0.65, 0.75, 0.85, 0.95, 1.05, 1.15):
        specs.append((f'Self-Define 12dB Q={q_sd:.2f}', lambda fx, flp, q=q_sd: _biquad_lp2_H(fx, flp, q), q_sd))

    def best_lpf(h_ch):
        candidates = []
        for topo, fn, q_sd in specs:
            for flp in lp_grid:
                h_ac_xo = h_ch[xo_mask] * fn(f_xo, flp)
                cost, trim, ph_fc, sum_err = score(h_ac_xo)
                # Breakup guard past 2.5 * fc_hz
                brk_ok = True
                max_brk_db = -99.0
                if np.any(brk_mask):
                    h_ac_brk = h_ch[brk_mask] * fn(f[brk_mask], flp) * (10.0 ** (trim / 20.0))
                    max_brk_db = float(np.max(20.0 * np.log10(np.maximum(np.abs(h_ac_brk), 1e-12))))
                    brk_ok = max_brk_db <= -12.0
                candidates.append((brk_ok, cost, topo, float(flp), trim, q_sd, max_brk_db, ph_fc, sum_err, h_ac_xo))
        # Prefer breakup-safe candidates
        best = min([c for c in candidates if c[0]] or candidates, key=lambda c: c[1])
        # Only the midbass low-pass would change, so it must also suit the present tweeter high-pass
        sum_err = best[8] if tw_xo is None else max(best[8], ripple_now(best[9], (best[4],)))
        return best[:8] + (sum_err,)

    options = {'kept' if eq_H is not None else 'not_checked': best_lpf(H_drv * eq_c)}
    if eq_H is not None:
        options['removed'] = best_lpf(H_drv)
    # Keeping the PEQs is the smaller change, so it wins whenever it gains enough
    peqs, best = next(((k, c) for k, c in options.items() if cur_sum - c[8] >= XO_KEEP_GAIN_DB), (None, None))

    # Evaluate symmetric LR24 @ fc for comparison
    sym_cost, _sym_trim, sym_ph_fc, sym_sum = score(hmr_xo * tunelib.crossover_H(f_xo, 'lp', 'LR', 24, fc_hz))

    # The lower of the target and the high-pass in the tune is what the tweeter has to survive
    tw_hp = min(float(fc_hz), float(tweeter_hp_hz or fc_hz))
    comfort_hz = None if tweeter_fs_hz is None else afpx.TWEETER_COMFORT_RATIO * float(tweeter_fs_hz)
    tw_fs_ok = None if comfort_hz is None else tw_hp >= comfort_hz
    warnings = []
    if tw_fs_ok is None:
        warnings.append('Tweeter high-pass safety not checked: give --tweeter-fs-hz from the tweeter data sheet.')
    elif not tw_fs_ok:
        warnings.append(
            f'Target tweeter HPF {tw_hp:.0f} Hz is below {afpx.TWEETER_COMFORT_RATIO:g}x Fs ({comfort_hz:.0f} Hz).'
        )
    if best is not None and not best[0]:
        warnings.append('No candidate cleared the -12 dB breakup guard past 2.5*fc.')

    # The driver must be seen up to the crossover, or its sum there is a guess
    near_xo = (f >= fc_hz / math.sqrt(2.0)) & (f <= fc_hz)
    xo_seen = bool(np.any(near_xo)) and float(np.mean(valid_mask[near_xo])) >= 0.5
    if not xo_seen:
        decision, peqs, best = 'no_recommendation', None, None
        advice = (f'The midbass was not measured clearly enough up to {fc_hz:.0f} Hz to judge its low-pass. '
                  'Do not change the low-pass from this report. Re-measure the midbass alone, louder or in a quieter car.')
    elif at_limit:
        decision, peqs, best = 'no_recommendation', None, None
        advice = ('The driver roll-off could not be modelled: its corner sits at the edge of the search range. '
                  'Do not change the low-pass from this report.')
    elif best is None:
        decision = 'keep_current'
        advice = (f'Keep the present midbass low-pass. No other setting gains {XO_KEEP_GAIN_DB:.0f} dB '
                  'in the predicted sum with the tweeter.')
    else:
        decision = 'change_lpf'
        advice = f'Try {best[2]} at {best[3]:.0f} Hz on the midbass as one trial, then re-measure before keeping it. ' + {
            'kept': 'Leave the PEQs on this channel as they are.',
            'removed': 'This is only right with every PEQ and shelf on this channel removed. '
                       'Do not enter it over the present EQ. The channel will need new EQ afterwards.',
            'not_checked': 'The channel EQ was not checked, so compare it with the present setting first.',
        }[peqs]
    left_err = cur_sum if best is None else best[8]
    if decision != 'no_recommendation' and left_err >= 2.0 * XO_KEEP_GAIN_DB:
        warnings.append(f'The predicted sum with the tweeter would still be {left_err:.1f} dB rms off flat. The midbass '
                        'low-pass alone does not fix it. Check that --fc-hz and the tweeter high-pass match this crossover.')

    return {
        'status': 'XO_NOT_MEASURED' if not xo_seen else 'MODEL_AT_LIMIT' if at_limit else 'OK',
        'decision': decision,
        'advice': advice,
        'assumes_peqs': peqs,
        'advisory_only': True,
        'fc_hz': float(fc_hz),
        'tweeter_fs_hz': None if tweeter_fs_hz is None else float(tweeter_fs_hz),
        'tweeter_hpf_safe': tw_fs_ok,
        'beaming_model': {
            'type': 'no_rolloff' if no_rolloff else 'lowpass_2nd_order',
            'fb_hz': None if no_rolloff else round(fb_opt, 1),
            'qb': None if no_rolloff else round(qb_opt, 3),
            'beam_off_db': round(beam_off, 2),
            'fit_rmse_db': round(math.sqrt(beam_mse), 2),
            'raw_loss_at_fc_db': round(float(np.interp(fc_hz, f, 20.0 * np.log10(np.maximum(np.abs(H_mid_raw), 1e-12)))), 2),
        },
        'current_setting': {
            'phase_err_at_fc_deg': round(cur_ph, 1),
            'sum_error_db_rms': round(cur_sum, 2),
            'cost': round(cur_cost, 3),
        },
        'best_sum_error_db_rms': {('peqs_' + k): round(c[8], 2) for k, c in options.items()},
        'recommended_mid_lpf': None if best is None else {
            'topology': best[2],
            'lp_hz': round(best[3], 0),
            # With the PEQs gone the passband level they held has to come from the trim
            'gain_trim_db': round(best[4] + (eq_pb_db if peqs == 'removed' else 0.0), 2),
            'self_define_q': best[5],
            'phase_err_at_fc_deg': round(best[7], 1),
            'max_above_2p5fc_db': round(best[6], 2),
            'breakup_guard_pass': bool(best[0]),
            'sum_error_db_rms': round(best[8], 2),
            'cost': round(best[1], 3),
        },
        'symmetric_lr24_baseline': {
            'lp_hz': float(fc_hz),
            'phase_err_at_fc_deg': round(sym_ph_fc, 1),
            'sum_error_db_rms': round(sym_sum, 2),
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


def _cam_ripple(cam_grid, vals_db):
    """(worst 3-Cam peak-to-valley dB, total variation dB/Cam) of a curve on an even Cam grid."""
    win = max(2, int(round(3.0 / float(cam_grid[1] - cam_grid[0]))))
    pv = max((float(np.ptp(vals_db[i:i + win])) for i in range(0, len(vals_db) - win + 1)), default=0.0)
    return pv, float(np.sum(np.abs(np.diff(vals_db))) / (cam_grid[-1] - cam_grid[0]))


def _measured_eq_effect(freqs, measured_db, target_db, peqs, passband_hz, ambient_db=None, fs=96000.0):
    """Did these PEQs make the measured driver smoother or rougher against its target?

    `measured_db` is the solo captured WITH the PEQs running; they are divided back
    out for the 'without' case. Verdict: 'smoother', 'smoother_in_band' (strong EQ
    outside the band is not judged), 'rougher', 'unclear' or 'not_judged' (with the reason).
    """
    f = np.asarray(freqs, dtype=np.float64)
    meas = np.asarray(measured_db, dtype=np.float64)
    lo, hi = max(250.0, float(passband_hz[0])), min(10000.0, float(passband_hz[1]))
    if hi <= lo or float(_hz_to_cam(hi) - _hz_to_cam(lo)) < 4.0:
        return {'verdict': 'not_judged', 'reason': "the driver's band above 250 Hz is too narrow to judge", 'next': ''}
    band = (f >= lo) & (f <= hi)
    if not np.all(np.isfinite((meas - np.asarray(target_db, dtype=np.float64))[band])):
        return {'verdict': 'not_judged', 'reason': 'the solo or target has missing values in this band',
                'next': ' Export the solo again, then run the check again.'}
    if ambient_db is not None and np.mean((meas - np.asarray(ambient_db, dtype=np.float64))[band] >= 10.0) < 0.9:
        return {'verdict': 'not_judged', 'reason': 'the solo capture is too close to the noise floor',
                'next': ' Repeat the solo in a quieter spot, then run the check again.'}

    def eq_db(fr):
        H = np.ones_like(fr, dtype=np.complex128)
        for f0, q0, g0 in peqs:
            H *= tunelib.peaking_H(fr, f0, q0, g0, fs=fs)
        return 20.0 * np.log10(np.maximum(np.abs(H), 1e-12))

    # EQ outside the judged band has no evidence behind it, so it cannot be cleared here
    full = np.linspace(float(_hz_to_cam(250.0)), float(_hz_to_cam(10000.0)), 400)
    c_lo, c_hi = float(_hz_to_cam(lo)), float(_hz_to_cam(hi))
    outside = 0.0
    for part in (full[full < c_lo], full[full > c_hi]):
        if len(part) > 1:
            outside = max(outside, _cam_ripple(part, eq_db(_cam_to_hz(part)))[0])

    cam = np.linspace(c_lo, c_hi, 300)
    err = meas - np.asarray(target_db, dtype=np.float64)
    out = {}
    for key, curve in (('with_eq', err), ('without_eq', err - eq_db(f))):
        z = np.interp(cam, _hz_to_cam(f), _smooth_frac_oct(f, curve, 1.0 / 6.0))
        pv, tv = _cam_ripple(cam, z)
        out[key] = (pv, tv, float(np.sqrt(np.mean((z - np.median(z)) ** 2))))
    d_pv, d_tv, d_rms = (a - b for a, b in zip(out['with_eq'], out['without_eq']))
    if d_pv > 1.0 or d_tv > 0.5 or d_rms > 1.0:
        verdict = 'rougher'
    elif d_pv <= -1.0 and d_tv <= 0.0 and d_rms <= 0.0:
        verdict = 'smoother' if outside <= 4.0 else 'smoother_in_band'
    else:
        verdict = 'unclear'
    return {
        'verdict': verdict,
        'band_hz': [round(lo, 1), round(hi, 1)],
        'eq_ripple_outside_band_db': round(outside, 2),
        'noise_floor_checked': ambient_db is not None,
        **{k: {'pv_3cam_db': round(v[0], 2), 'tv_cam_db_per_cam': round(v[1], 3), 'rms_error_db': round(v[2], 2)}
           for k, v in out.items()},
    }


def eq_health_audit(peqs, fs=96000.0, shelves=None, apfs=None, freqs=None, measured_db=None,
                    target_db=None, passband_hz=None, ambient_db=None):
    """Audit a PEQ chain for over-EQ artifacts: Cam-scale direct-sound ripple,
    opposite-sign ping-pong pairs, frequency-banded Q limits, causal positive
    midrange group delay (<=1.60 ms; negative GD from causal minimum-phase cuts
    produces zero pre-ringing and is reported separately), cumulative filter dig
    (>24 dB above 250 Hz), and optional advisory excess-phase APF reporting.

    Smooth broadband voicing shelves are passed via `shelves` and intentionally
    exempted from ripple and cumulative-dig budgets.

    EQ that flattens a real driver peak has the same electrical ripple as EQ that
    roughens a flat driver. Give the driver's solo captured on this tune
    (`freqs`, `measured_db`, `target_db`, `passband_hz`, optional `ambient_db`) to
    judge the ripple on the result. Without it the ripple flags stop at WARN.
    """
    active = [(float(f), float(q), float(g)) for f, q, g in (peqs or []) if abs(float(g)) > 1e-6]
    cam_grid = np.linspace(float(_hz_to_cam(250.0)), float(_hz_to_cam(10000.0)), 400)
    f_cam = _cam_to_hz(cam_grid)

    H_eq = np.ones_like(f_cam, dtype=np.complex128)
    for f0, q0, g0 in active:
        H_eq *= tunelib.peaking_H(f_cam, f0, q0, g0, fs=fs)
    mag_db = 20.0 * np.log10(np.maximum(np.abs(H_eq), 1e-12))

    # 3-Cam sliding peak-to-valley ripple, and total variation in dB/Cam, 250 Hz - 10 kHz
    pv_3cam, tv_cam = _cam_ripple(cam_grid, mag_db)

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
            # propose, refine and acoustic-xo write cuts up to Q 4 here: do not flag the skill's own filters
            limit = 2.5 if g0 > 0 else 4.0
            if q0 > limit:
                q_violations.append({'f_hz': f0, 'q': q0, 'g_db': g0, 'limit': limit, 'band': '>2000Hz'})

    cum_dig_total_db = float(sum(abs(g) for _f, _q, g in active))
    cum_dig_above_250_db = float(sum(abs(g) for f0, _q, g in active if f0 >= 250.0))
    flags = []
    ripple_over = tv_cam > 1.5 or pv_3cam > 4.0
    effect = None
    if ripple_over and freqs is not None and measured_db is not None and target_db is not None and passband_hz is not None:
        effect = _measured_eq_effect(freqs, measured_db, target_db, active, passband_hz, ambient_db=ambient_db, fs=fs)
    verdict = effect['verdict'] if effect else 'not_judged'
    ripple_note = None
    # Filling a dip looks smoother at the mic but costs headroom and driver travel, so it is never cleared
    max_boost_db = float(np.max(mag_db))
    if verdict == 'smoother' and max_boost_db <= 4.0:
        flags.append('INFO_LARGE_CORRECTION')
        ripple_note = (f"Large correction. Measured ripple improved from {effect['without_eq']['pv_3cam_db']:.1f} "
                       f"to {effect['with_eq']['pv_3cam_db']:.1f} dB, so its size alone is not a fault.")
    elif ripple_over:
        # Only a measured result that got rougher is a FAIL; the electrical shape alone is a WARN
        if tv_cam > 1.5:
            flags.append('FAIL_TV_CAM' if tv_cam > 2.0 and verdict == 'rougher' else 'WARN_TV_CAM')
        if pv_3cam > 4.0:
            flags.append('FAIL_PV_3CAM' if pv_3cam > 6.5 and verdict == 'rougher' else 'WARN_PV_3CAM')
        if verdict == 'not_judged':
            ripple_note = ('Electrical only, not judged against the driver'
                           + (f": {effect['reason']}. " if effect else '. ')
                           + 'Do not remove this EQ on this flag alone.'
                           + (effect['next'] if effect else
                              ' Measure this driver on its own with this tune loaded, then run the check again.'))
        else:
            ripple_note = (f"Measured ripple is {effect['without_eq']['pv_3cam_db']:.1f} dB without this EQ and "
                           f"{effect['with_eq']['pv_3cam_db']:.1f} dB with it; rms error {effect['without_eq']['rms_error_db']:.1f} "
                           f"and {effect['with_eq']['rms_error_db']:.1f} dB. "
                           + ('The EQ makes this driver rougher. Soften or remove the filters that do not match a measured peak.'
                              if verdict == 'rougher' else
                              f"The EQ helps from {effect['band_hz'][0]:.0f} to {effect['band_hz'][1]:.0f} Hz, so its size there is not a fault. "
                              'There is also strong EQ outside that band, which this capture cannot judge. Check those filters by hand.'
                              if verdict == 'smoother_in_band' else
                              f"The result is smoother, but the EQ boosts by up to {max_boost_db:.1f} dB. That uses headroom and works the driver harder. "
                              'If the dip is a cancellation, boosting will not fix it. Reduce the boost and cut the peaks around it instead.'
                              if verdict == 'smoother' else
                              'That does not clearly show the EQ helping or hurting. Check the biggest filters against the solo before changing them.'))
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
        'ripple_note': ripple_note,
        'measured_ripple': effect,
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
    mid_fs_hz=None,
    cur_sub_lp_hz=80.0,
    cur_mid_hp_hz=80.0,
    cur_sub_lp_slope=24,
    cur_mid_hp_slope=24,
    cur_xo_known=True,
):
    """Evaluate boot-sub HF isolation (>=120 Hz), node-free +-60 deg phase
    corridor (45-110 Hz), data-driven offset-XO search, and 80-160 vs
    160-280 Hz balance.

    The search keeps the slopes in the tune and always scores the current
    crossover too. Without mid_fs_hz it never goes below the current mid
    high-pass. cur_xo_known=False means the crossover was not read from a
    tune: nothing is recommended and isolation is not judged."""
    f = np.asarray(freqs, dtype=np.float64)
    sub = np.asarray(sub_db, dtype=np.float64)
    mids = np.asarray(mids_db, dtype=np.float64)
    front = np.asarray(front_stage_db, dtype=np.float64)
    targ = np.asarray(target_db, dtype=np.float64)
    cur_lp = max(float(cur_sub_lp_hz), 20.0)
    cur_hp = max(float(cur_mid_hp_hz), 20.0)

    def xo_db(kind, hz, slope, at):
        slope = int(round(float(slope or 24)))
        h = tunelib.crossover_H(at, kind, 'LR' if slope % 12 == 0 else 'BW', slope, float(hz))
        return 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))

    # 1. Boot-sub HF isolation. The goal is Sub <= Mids - 15 dB at 120-250 Hz and
    # - 10 dB at 100 Hz, but a matched 80 Hz LR24 pair only gives 14.1 and 7.8 dB.
    # So it is a leak only when the sub also sits 3 dB above the crossover's own slope.
    iso_120 = (f >= 120.0) & (f <= 250.0)
    min_iso_120_db = float(np.min((mids - sub)[iso_120])) if np.any(iso_120) else 99.0
    iso_100_db = float(np.interp(100.0, f, mids - sub))
    # Overlapped filters (sub low-pass above the mid high-pass) are judged against a
    # matched pair near the middle of the overlap, so the overlap cannot excuse itself.
    ref_lp, ref_hp = cur_lp, cur_hp
    if cur_lp > cur_hp:
        ref_lp = ref_hp = min((cur_lp * cur_hp) ** 0.5, 1.25 * cur_hp)
    slope_iso = xo_db('hp', ref_hp, cur_mid_hp_slope, f) - xo_db('lp', ref_lp, cur_sub_lp_slope, f)
    goal_120 = min(15.0, float(np.min(slope_iso[iso_120]))) if np.any(iso_120) else 15.0
    goal_100 = min(10.0, float(np.interp(100.0, f, slope_iso)))
    gate_120 = min(15.0, float(np.min(slope_iso[iso_120])) - 3.0) if np.any(iso_120) else 15.0
    gate_100 = min(10.0, float(np.interp(100.0, f, slope_iso)) - 3.0)
    isolation_ok = (min_iso_120_db > gate_120 and iso_100_db > gate_100) if cur_xo_known else None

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

    # 4. Data-driven offset-XO search around the crossover in the tune.
    # Shift measured sub/mids using exact |H_cand / H_cur| ratios.
    fs_floor = 1.15 * float(mid_fs_hz) if mid_fs_hz else None
    min_hp_mid = fs_floor if fs_floor else cur_hp
    f_chk = np.geomspace(30.0, 250.0, 220)
    sub_chk = np.interp(np.log10(f_chk), np.log10(f), sub)
    mids_chk = np.interp(np.log10(f_chk), np.log10(f), mids)
    targ_chk = np.interp(np.log10(f_chk), np.log10(f), targ)
    hs_cur_db = xo_db('lp', cur_lp, cur_sub_lp_slope, f_chk)
    hm_cur_db = xo_db('hp', cur_hp, cur_mid_hp_slope, f_chk)
    chk_120 = (f_chk >= 120.0) & (f_chk <= 250.0)
    chk_bass = (f_chk >= 35.0) & (f_chk <= 160.0)

    def score_xo(lp_s, hp_m):
        slope_s = int(round(float(cur_sub_lp_slope or 24)))
        hs_cand = tunelib.crossover_H(f_chk, 'lp', 'LR' if slope_s % 12 == 0 else 'BW', slope_s, float(lp_s))
        cyc = float(np.max(np.abs(tunelib.group_delay_ms_from_H(f_chk, hs_cand)) * f_chk / 1000.0))
        sub_cand = sub_chk + np.clip(xo_db('lp', lp_s, cur_sub_lp_slope, f_chk) - hs_cur_db, -24.0, 24.0)
        mids_cand = mids_chk + np.clip(xo_db('hp', hp_m, cur_mid_hp_slope, f_chk) - hm_cur_db, -24.0, 24.0)
        pred_iso_120 = float(np.min((mids_cand - sub_cand)[chk_120]))
        pred_iso_100 = float(np.interp(100.0, f_chk, mids_cand - sub_cand))
        # Predicted bass power sum vs target curve (shape-matched on 35-160 Hz)
        sum_cand = 10.0 * np.log10(np.maximum(_db_to_power(sub_cand) + _db_to_power(mids_cand), 1e-30))
        off_b = float(np.median((sum_cand - targ_chk)[chk_bass]))
        err_b = _smooth_frac_oct(f_chk, sum_cand - off_b - targ_chk, frac=1.0 / 3.0)
        pred_bass_rms = float(np.sqrt(np.mean(err_b[chk_bass] ** 2)))
        iso_pen = max(0.0, goal_120 - pred_iso_120) * 0.4 + max(0.0, goal_100 - pred_iso_100) * 0.4
        cyc_pen = max(0.0, cyc - 1.0) * 2.0 + cyc * 0.35
        return {
            'sub_lp_hz': round(float(lp_s), 1),
            'mid_hp_hz': round(float(hp_m), 1),
            'predicted_iso_120hz_db': round(pred_iso_120, 1),
            'predicted_iso_100hz_db': round(pred_iso_100, 1),
            'predicted_bass_rms_db': round(pred_bass_rms, 2),
            'peak_cycles': round(cyc, 2),
            'score': round(pred_bass_rms + iso_pen + cyc_pen, 2),
        }

    recommended = None
    xo_search = {'verdict': 'not_checked', 'mid_fs_hz': float(mid_fs_hz) if mid_fs_hz else None}
    if not cur_xo_known:
        xo_search['advice'] = ('The sub low-pass and mid high-pass were not both read from a tune, so no crossover is suggested. '
                               'Run again with --afpx and the tune that was loaded.')
    else:
        lp_top = max(80, 5 * int(cur_lp // 5) + 15)
        hp_top = max(95, 5 * int(cur_hp // 5) + 15)
        cur_xo = score_xo(cur_lp, cur_hp)
        cands = [score_xo(lp_s, hp_m)
                 for lp_s in sorted(set(range(50, lp_top + 1, 5)) | {cur_lp})
                 for hp_m in sorted(set(range(50, hp_top + 1, 5)) | {cur_hp})
                 if hp_m >= lp_s and hp_m >= min_hp_mid]
        best = min(cands, key=lambda c: c['score']) if cands else None
        xo_search.update(current=cur_xo, best=best)
        below_floor = fs_floor is not None and cur_hp < fs_floor
        if below_floor:
            xo_search['verdict'] = 'mid_hp_below_fs_floor'
            xo_search['advice'] = (
                f'The mid high-pass is {cur_hp:.0f} Hz. For a mid with Fs {float(mid_fs_hz):.0f} Hz keep it at {fs_floor:.0f} Hz or higher. '
                'Raise it before playing loud, then measure again.')
        elif best is None or cur_xo['score'] - best['score'] < 0.5:
            xo_search['verdict'] = 'keep_current'
            xo_search['advice'] = 'Keep the current crossover. No other setting scored at least 0.5 dB better.'
            recommended = cur_xo
        else:
            lp_b, hp_b = best['sub_lp_hz'], best['mid_hp_hz']
            lp_edge = lp_b != cur_xo['sub_lp_hz'] and lp_b in (50.0, float(lp_top))
            hp_edge = hp_b != cur_xo['mid_hp_hz'] and (hp_b == float(hp_top) or hp_b - 5.0 < max(50.0, min_hp_mid))
            if lp_edge or hp_edge:
                xo_search['verdict'] = 'at_search_limit'
                xo_search['advice'] = ('The best score is at the edge of the search, so it is not a recommendation. Keep the current crossover. '
                                       'Check the sub and mid levels and EQ first.')
            else:
                xo_search['verdict'] = 'try_change'
                xo_search['advice'] = (f'Try sub low-pass {lp_b:.0f} Hz and mid high-pass {hp_b:.0f} Hz as a test, then measure again. '
                                       'This is a prediction.')
                recommended = best
        if not mid_fs_hz:
            xo_search['advice'] += (' The mid resonance (Fs) was not given, so a mid high-pass below the current one was not considered. '
                                    'Look up Fs in the driver data sheet and add --mid-fs-hz to check lower settings.')

    flags = []
    if isolation_ok is False:
        flags.append('BOOT_SUB_HF_LEAK')
    if xo_search['verdict'] == 'mid_hp_below_fs_floor':
        flags.append('MID_HP_BELOW_FS_FLOOR')
    if node_risk:
        flags.append('REAR_PULL_NODE_RISK')
    if mud_peak > 1.5:
        flags.append('CABIN_MUD_EXCESS')

    return {
        'status': 'WARN' if flags else ('OK' if cur_xo_known else 'NOT_CHECKED'),
        'flags': flags,
        'cur_sub_lp_hz': round(cur_lp, 1) if cur_xo_known else None,
        'cur_mid_hp_hz': round(cur_hp, 1) if cur_xo_known else None,
        'min_iso_120hz_db': round(min_iso_120_db, 1),
        'iso_100hz_db': round(iso_100_db, 1),
        'isolation_pass': bool(isolation_ok) if isolation_ok is not None else None,
        'isolation_goal_met': bool(min_iso_120_db >= 15.0 and iso_100_db >= 10.0),
        'isolation_gate_db': {'120hz': round(gate_120, 1), '100hz': round(gate_100, 1)} if cur_xo_known else None,
        'min_norm_rho_45_110': round(min_norm_rho, 3) if min_norm_rho is not None else None,
        'node_risk': bool(node_risk),
        'punch_rms_80_160_db': round(punch_dev, 2),
        'mud_max_160_280_db': round(mud_peak, 2),
        'recommended_offset_xo': recommended,
        'xo_search': xo_search,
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
    xo_hz=None,
    xo_slope_db=None,
):
    """Defensive Blauert front/back check (never recommends synthetic 4-8 kHz
    boosts), door-pull stage-height check, and hardware-capped rear stagger check.
    xo_hz {'FL': hz, 'FR': hz}: tweeter/mid crossover; the door check reads just above it.
    xo_slope_db {'FL': dB/oct, 'FR': dB/oct}: mean slope of the two filters there."""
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
            fc = (xo_hz or {}).get(side) or 2000.0
            bm = (f >= 1.1 * fc) & (f <= 1.25 * fc)
            dom = float(np.mean((t_arr - m_arr)[bm])) if np.any(bm) else 0.0
            door_pull[side] = round(dom, 2)
            # Just above the corner a matched pair is only 0.23 octave of its slope apart: 4.1 dB at
            # 18 dB/oct but 2.8 dB at 12, so shallow slopes cannot reach the 3 dB gate.
            slope = (xo_slope_db or {}).get(side) or 24.0
            if dom < min(3.0, 0.23 * slope - 1.1):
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
            'Real correlated mono bass (<120 Hz) sums ~2.5-4.0 dB hotter than uncorrelated stereo pink noise in car cabins; check any sub or midbass boost against System Sum Mono before you keep it. If the mono capture already sits above the target in that band, leave the boost out.',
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


# Read only as the whole file name: "Front L High Volume" is not a tweeter
_WHOLE_NAMES = ('Front Left High.txt', 'Front L High.txt', 'Front Right High.txt', 'Front R High.txt')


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
        if cand in _WHOLE_NAMES:
            continue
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


_SHORT_SUB_INVERTED = ['Subwoofer Inverted.txt', 'Sub Inverted.txt']


def _short_sub_inverted(load, find, norm_db):
    """(capture, warning) for the short name the re-measure steps use for the inverted half
    of a mono pair. The short name does not say the midbass played, so check that it did."""
    inv = load(find(_SHORT_SUB_INVERTED))
    if inv is None:
        return None, None
    g = f_grid()
    b = (g >= 250.0) & (g <= 500.0)     # only the midbass plays here, so both halves must match
    if abs(float(np.median((inv - norm_db)[b]))) > 6.0:
        return None, ('Sub phase check: not run. The sub-inverted capture does not match the normal one at 250-500 Hz, '
                      'so it looks like the sub played alone. Re-capture the front midbass and the sub together, '
                      'with the sub inverted.')
    return inv, None


def _inverted_not_used(unused, sub_ran, sides_ran):
    """One line for each unused inverted capture: the check it was meant for and the name that check reads."""
    out = []
    for fn in unused:
        n = fn.lower().replace('_', ' ')
        if 'invert' not in n and not _INVERTED.search(n):
            continue
        side = 'L' if re.search(r'\b(?:left|l|fl)\b', n) else 'R' if re.search(r'\b(?:right|r|fr)\b', n) else None
        if re.search(r'\bsub(?:woofer)?\b', n):
            ran, check = sub_ran, 'sub to midbass phase check'
            want = ('"Front Midbass + Subwoofer Mono.txt" and "Front Midbass + Subwoofer Mono Subwoofer Inverted.txt" '
                    '(for stereo noise, "Front Midbass + Subwoofer Normal.txt" and '
                    '"Front Midbass + Subwoofer Subwoofer Inverted.txt")')
        elif side and re.search(r'\b(?:tweeter|tw)\b', n):
            ran, check = side in sides_ran, f"{'left' if side == 'L' else 'right'} tweeter/mid phase check"
            want = (f'"Front {side} Tweeter + Mid Normal.txt" and '
                    f'"Front {side} Tweeter + Mid Tweeter Inverted.txt"')
        else:
            out.append(f'{fn}: not used. Its name does not say which driver was inverted on which side, '
                       'so no phase check could use it.')
            continue
        if ran:
            out.append(f'{fn}: not used. The {check} ran on other captures.')
        else:
            out.append(f'{fn}: not used, so the {check} did not run. If these are the right captures, name them {want}, '
                       'then run umik-audit again.')
    return out


def _sub_pair(load, find):
    """(normal, inverted, is_mono, warning). Both captures of a pair must be the same
    signal: mono against uncorrelated noise is a level difference, not a phase."""
    mono = [load(find(n)) for n in _sub_mids_pair_names(mono=True)]
    stereo = [load(find(n)) for n in _sub_mids_pair_names(mono=False)]
    if all(x is not None for x in mono):
        return mono[0], mono[1], True, None
    if all(x is not None for x in stereo):
        return stereo[0], stereo[1], False, None
    if mono[0] is not None and stereo[0] is None:
        short, warn = _short_sub_inverted(load, find, mono[0])
        if short is not None or warn:
            return mono[0] if short is not None else None, short, True, warn
    have = [k for k, x in (('mono normal', mono[0]), ('mono inverted', mono[1]),
                           ('stereo normal', stereo[0]), ('stereo inverted', stereo[1])) if x is not None]
    warn = None
    if have:
        warn = (f"Sub phase check: not run, only the {' and '.join(have)} sub + midbass capture was found. "
                'It needs a normal and a sub-inverted capture of the same signal (both mono or both stereo).')
    return None, None, mono[0] is not None or mono[1] is not None, warn


def _step_pair_missing(folder, label):
    """What this folder lacks for the phase-step check, by file name, or None when it holds a pair."""
    def there(names):
        return _find_trace(folder, names) is not None
    mono, stereo = ([there(n) for n in _sub_mids_pair_names(mono=m)] for m in (True, False))
    if not stereo[0]:
        mono[1] = mono[1] or there(_SHORT_SUB_INVERTED)
    if all(mono) or all(stereo):
        return None
    use_mono = any(mono) or not any(stereo)
    base = 'Front Midbass + Subwoofer ' + ('Mono ' if use_mono else '')
    gone = [f'"{base}{half}.txt"' for half, ok in zip(('Normal', 'Subwoofer Inverted'), mono if use_mono else stereo)
            if not ok]
    return (f'{label} "{os.path.basename(os.path.normpath(folder))}" has no {" and no ".join(gone)}. Name the file that way '
            'if you have it. If not, load the tune from that session and take both captures again, with the same noise and '
            'volume.')


def _channel_eq_only_H(freqs, ch_info, fs=96000.0):
    """Build complex transfer function for PEQs + shelves only (no XO/trim)."""
    H = np.ones_like(freqs, dtype=np.complex128)
    for f0, q0, g0 in ch_info.get('peqs', []):
        H *= tunelib.peaking_H(freqs, f0, q0, g0, fs=fs)
    for kind, f0, q0, g0 in ch_info.get('shelves', []):
        skind = 'high' if 'high' in str(kind).lower() else 'low'
        H *= tunelib.shelf_H(freqs, skind, f0, g0, q0, fs=fs)
    return H


def _three_way_front(chs):
    """(midbass channels, midrange channels) when one pair hands over to another below
    the tweeters, else None. Rear fill does not count: its band overlaps the front mids."""
    rest = [c for c in chs if c.get('inferred_role') not in ('tweeter', 'sub')]
    low = [c for c in rest if c.get('hp_hz') and c.get('lp_hz')
           and any(o.get('hp_hz') and o['hp_hz'] > c['hp_hz'] and c['lp_hz'] <= 2.0 * o['hp_hz'] for o in rest)]
    if not low or not any(c.get('inferred_role') == 'tweeter' for c in chs):
        return None
    high = [o for o in rest if o.get('hp_hz') and any(
        o['hp_hz'] > c['hp_hz'] and c['lp_hz'] <= 2.0 * o['hp_hz'] for c in low)]
    return [c['index'] for c in low], [o['index'] for o in high]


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

    three_way = _three_way_front(chs)
    if three_way:
        pass  # a "mid" capture could be either pair, so neither is mapped
    elif len(mids) >= 4:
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


def _idle(ch):
    """No crossover, EQ, shelf or all-pass on this output."""
    return not (ch.get('hp_hz') or ch.get('lp_hz') or ch.get('peqs') or ch.get('shelves') or ch.get('all_passes'))


def _channel_map(chs):
    """Which output each check reads as which speaker, and which outputs no check reads."""
    roles = _resolve_channel_roles(chs)
    shown = {r: i for r, i in roles.items() if i is not None}
    subs = [c['index'] for c in chs if c.get('inferred_role') == 'sub']
    if len(subs) > 1:
        shown['sub'] = subs
    known = {i for i in roles.values() if i is not None} | set(subs)

    def band(c):
        lo, hi = (f'{c[k]:.0f} Hz' if c.get(k) else 'open' for k in ('hp_hz', 'lp_hz'))
        return f'{lo} to {hi}'
    three_way = _three_way_front(chs)
    # An open output may be the front speaker that is missing, for example a tweeter with a passive filter
    lost = not three_way and any(roles[m] is None for _side, ms in _SIDES for m in ms)
    unmapped = {f"ch{c['index']}": band(c) for c in chs if c['index'] not in known and (lost or not _idle(c))}
    warnings = []
    if three_way:
        low, high = (', '.join(f'ch{i}' for i in ids) for ids in three_way)
        warnings.append(f'This looks like a 3-way front: {low} (midbass) hand over to {high} (midrange). The front mid checks '
                        'that read the tune were not run, because a "Mid" capture could be either pair.')
    if shown and all(c.get('inferred_role') not in ('tweeter', 'midbass/mid', 'midrange', 'sub') for c in chs):
        warnings.append('No speaker could be recognised from the crossovers, so the roles are guessed from the output order. '
                        'Check them before using any result.')
    if unmapped:
        warnings.append('Not matched to a speaker, so the checks that need them were not run: '
                        + ', '.join(f'{k} ({v})' for k, v in unmapped.items())
                        + '. Check what these outputs drive in DSP PC-Tool.')
    out = {'roles': shown, 'unmapped': unmapped,
           'note': 'Channels count from 0. Roles are read from the crossovers and left is assumed first. Check them against the car.'}
    if warnings:
        out['warnings'] = warnings
    return out


def _channel_complex_H(freqs, ch_info, lvl_db, fs=96000.0):
    """Build exact complex digital transfer function for one afpx channel."""
    H = _channel_eq_only_H(freqs, ch_info, fs=fs) * (10.0 ** (float(lvl_db) / 20.0))
    hp_f = ch_info.get('hp_hz')
    lp_f = ch_info.get('lp_hz')
    for kind, hz in (('hp', hp_f), ('lp', lp_f)):
        if hz and ch_info.get(kind + '_slope_db_oct'):
            slope = int(round(ch_info[kind + '_slope_db_oct']))
            H *= tunelib.crossover_H(freqs, kind, 'LR' if slope % 12 == 0 else 'BW', slope, hz, fs=fs)
    return H


def _rehab_reference(freqs, ch_info, passband_hz, fs=96000.0):
    """(crossover shape in dB, passband, notes) for one channel's clean-slate fit.

    A driver's own target rolls off with its crossover. Only 24 dB/oct with
    HPi 31 / LPi 30 is confirmed as Linkwitz-Riley; near any other corner the
    shape is unknown, so the passband stops short of it instead of guessing."""
    lo, hi = passband_hz
    H = np.ones_like(freqs, dtype=np.complex128)
    notes = []
    for kind, idx, word in (('hp', '31', 'high-pass'), ('lp', '30', 'low-pass')):
        hz, slope = ch_info.get(kind + '_hz'), ch_info.get(kind + '_slope_db_oct')
        if not hz:
            continue
        if slope == 24 and ch_info.get(kind + '_char_idx') == idx:
            H *= tunelib.crossover_H(freqs, kind, 'LR', 24, hz, fs=fs)
            continue
        margin = 2.0 if slope and slope >= 24 else 4.0
        if kind == 'hp':
            lo = max(lo, hz * margin)
        else:
            hi = min(hi, hz / margin)
        notes.append(f'The {word} type at {hz:g} Hz is not confirmed, so EQ near it was not checked. '
                     'Read the type and slope in PC-Tool before you EQ there.')
    return 20.0 * np.log10(np.maximum(np.abs(H), 1e-12)), (lo, hi), notes


def _assumed_crossovers(chs):
    """Crossover sections whose filter type is assumed: only LR24 is confirmed in the file format."""
    out = []
    for ch in chs:
        for kind, word, known in (('hp', 'high-pass', '31'), ('lp', 'low-pass', '30')):
            hz, slope = ch.get(kind + '_hz'), ch.get(kind + '_slope_db_oct')
            if not hz or not slope or (str(ch.get(kind + '_char_idx')) == known and int(round(slope)) == 24):
                continue
            family = 'Linkwitz-Riley' if int(round(slope)) % 12 == 0 else 'Butterworth'
            out.append(f"ch{ch['index']} {word} {hz:g} Hz, {slope:g} dB/oct: modelled as {family}")
    return out


def f_grid():
    """The log grid every capture is interpolated to."""
    return np.geomspace(20.0, 20000.0, 600)


def _role_power(solos, ambient_db=None, offsets_db=None, mag2=None):
    """Per-driver power with the noise floor removed, for power-share predictions.

    solos are as captured: the noise comes off before offsets_db (volume change) is
    applied. A driver that dips to the noise keeps a tenth of its reading, because its
    true level there is unknown, not zero. mag2 is |H|^2 of the tune the solos were
    captured on: more than 30 dB below a driver's own peak the reading is cabin noise.
    """
    amb = 0.0 if ambient_db is None else _db_to_power(ambient_db)
    out = {}
    for k, v in solos.items():
        if v is None:
            continue
        raw = _db_to_power(v)
        p = np.maximum(raw - amb, 0.1 * raw) * _db_to_power((offsets_db or {}).get(k, 0.0))
        if mag2 is not None and k in mag2:
            p = np.where(mag2[k] < 1e-3 * np.max(mag2[k]), 1e-6 * p, p)
        out[k] = p
    return out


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


def _passband(mag2, *roles):
    """Bins where the tune passes every one of these drivers (within 12 dB of its own
    peak), or None when the tune does not hold them all."""
    if not mag2 or any(r not in mag2 for r in roles):
        return None
    return np.all([mag2[r] >= 10.0 ** -1.2 * np.max(mag2[r]) for r in roles], axis=0)


def _non_eq_differences(chan_a, chan_b):
    """Changes a power-share model cannot score: timing, polarity, all-pass, crossover."""
    keys = ('hp_hz', 'lp_hz', 'hp_slope_db_oct', 'lp_slope_db_oct', 'delay_samples', 'polarity', 'phase_deg', 'all_passes')
    diff = [f'{r}: {k}' for r in chan_a for k in keys if chan_a[r].get(k) != chan_b.get(r, {}).get(k)]
    return diff + [f'{r}: missing' for r in set(chan_a) ^ set(chan_b)]


def _other_differences(grid, path_a, path_b, fs, eq=True):
    """Changes between two tunes that the role comparison cannot see, by output number:
    outputs with no role, a second sub, and filters bypassed or inverted in place."""
    tunes = []
    for path in (path_a, path_b):
        xml = afpx.decode(path)
        chs = afpx.channels(xml)
        lvls = afpx.read_output_levels(xml)
        eq_h = [_channel_eq_only_H(grid, c, fs=fs) * 10.0 ** (lvls.get(c['index'], {}).get('db', 0.0) / 20.0) for c in chs]
        tunes.append((chs, _resolve_channel_roles(chs), eq_h))
    (chs_a, roles_a, h_a), (chs_b, roles_b, h_b) = tunes
    if len(chs_a) != len(chs_b):
        return [f'number of outputs: {len(chs_a)} against {len(chs_b)}']
    mapped = {i for r, i in roles_a.items() if i is not None and roles_b[r] == i}
    main = roles_a['sub'] if roles_a['sub'] in mapped else None
    diff = []
    for i, (a, b) in enumerate(zip(chs_a, chs_b)):
        name = f"ch{i} ({a['inferred_role'].split(' ')[0].rstrip('?')})"
        for sa, sb in zip(a['slots'], b['slots']):
            # The EQ model reads a bypassed filter as live, so any edit around one cannot be scored
            hidden = [s for s in (sa, sb) if s['bypassed'] and s['active'] and s['type_code'] in ('3', '4', '17', '19', '20')]
            if hidden and any(sa[k] != sb[k] for k in ('type_code', 'F', 'Q', 'G')):
                diff.append(f"{name}: bypassed {hidden[0]['F']:g} Hz {hidden[0]['type']} edited")
            elif sa['type_code'] in ('3', '4', '17', '19', '20') and all(sa[k] == sb[k] for k in ('type_code', 'F', 'Q', 'G')):
                diff += [f"{name}: {what} on the {sa['F']:g} Hz {sa['type']}" for k, what in (
                    ('bypassed', 'bypass'), ('apf_i_raw', 'invert')) if sa['active'] and sa[k] != sb[k]]
        if i in mapped:
            continue
        diff += [d.replace('x:', name + ':', 1) for d in _non_eq_differences({'x': a}, {'x': b})]
        if not eq:
            continue
        # A second sub may follow the first: its solo capture has both playing
        twin = main is not None and a['inferred_role'] == b['inferred_role'] == 'sub'
        left, right = (h_b[i] * h_a[main], h_a[i] * h_b[main]) if twin else (h_b[i], h_a[i])
        if np.any(np.abs(left - right) > 0.005 * np.maximum(np.abs(left), np.abs(right))):
            diff.append(f"{name}: EQ or level{' not changed the same as ch%d' % main if twin else ''}")
    return diff


def _retune_db(power, mag_from, mag_to, members):
    """Predicted level change (dB) of the members' power sum between two tunes.
    Drivers add as powers, so junction phase is not modelled."""
    if any(m not in power or m not in mag_from or m not in mag_to for m in members):
        return None
    ratio = {m: np.clip(mag_to[m] / np.maximum(mag_from[m], 1e-20), 1e-3, 1e3) for m in members}
    num = sum(power[m] * ratio[m] for m in members)
    return 10.0 * np.log10(np.maximum(num, 1e-30) / np.maximum(sum(power[m] for m in members), 1e-30))


def _linked_edit(mag_from, mag_to, tol_db=0.1):
    """True at each frequency where every front left/right pair got the same change."""
    d = {m: 10.0 * np.log10(np.maximum(mag_to[m], 1e-20) / np.maximum(mag_from[m], 1e-20))
         for _s, ms in _SIDES for m in ms}
    return np.all([np.abs(d[a] - d[b]) < tol_db for a, b in zip(_SIDES[0][1], _SIDES[1][1])], axis=0)


_SOLO_NAMES = {
    'fl_tw': ['Front Left Tweeter.txt', 'Front L Tweeter.txt', 'Front Left High.txt', 'Front L High.txt'],
    'fr_tw': ['Front Right Tweeter.txt', 'Front R Tweeter.txt', 'Front Right High.txt', 'Front R High.txt'],
    'fl_mid': ['Front Left Midbass.txt', 'Front L Mid.txt', 'Front Left Mid.txt'],
    'fr_mid': ['Front Right Midbass.txt', 'Front R Mid.txt', 'Front Right Mid.txt'],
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


def _lost_solos(lost, folder=None):
    """The drivers whose solo is missing or unusable, each with the file it is read from."""
    names, rows = {**_SOLO_NAMES, **_MORE_SOLO_NAMES}, []
    for m in lost:
        there = folder and _find_trace(folder, names[m])
        rows.append(f'{os.path.basename(there)} (it is there, but its level or shape does not fit its pair)' if there else
                    names[m][0] + (' (the sub alone, with the same noise as System Sum; "Subwoofer Mono" is not used here)'
                                   if m == 'sub' else ''))
    return ', '.join(rows)


def _how_to_enter(ms, sub_ch, rate):
    """A sub delay change in the words of PC-Tool. rate: the confirmed DSP rate, or None."""
    size = f'{abs(ms):.2f} ms' + (f' ({abs(ms) / 1000.0 * rate:.0f} samples)' if rate else '')
    if ms > 0:
        return f'add {size} to the sub delay'
    if sub_ch is None or not rate:
        return f'take {size} off the sub delay, or add {size} to every other channel if the sub has less than that'
    have = float(sub_ch.get('delay_samples') or 0) / rate * 1000.0
    if have >= abs(ms) - 0.005:
        return f'take {size} off the sub delay'
    return f'add {size} to every other channel, because the sub has only {have:.2f} ms to take off'


def _folder_power(folder, load, mag2=None):
    """Level-checked driver powers from another session's folder. A driver whose
    solo disagrees with its pair in shape is left out. mag2: |H|^2 of the tune that session was captured on."""
    got = {k: load(_find_trace(folder, n)) for k, n in {**_SOLO_NAMES, **_MORE_SOLO_NAMES}.items()}
    amb = load(_find_trace(folder, ['Ambient.txt']))
    offsets = {}
    for side, (tw, mid) in _SIDES:
        norm, inv = (load(_find_trace(folder, n)) for n in _pair_names(side))
        if norm is None or got[tw] is None or got[mid] is None:
            continue
        for key, res in zip((tw, mid), session_checks.solo_level_offsets(
                f_grid(), got[tw], got[mid], norm, inv, ambient_db=amb,
                passband=(_passband(mag2, tw), _passband(mag2, mid)))):
            offsets[key] = res['apply_db']
            if res['status'] == 'UNEXPLAINED_MISMATCH':
                got[key] = None
    return _role_power(got, amb, offsets, mag2)


_RETUNE_BANDS = (('bass_30_120', 30.0, 120.0), ('low_mid_120_300', 120.0, 300.0),
                 ('mid_300_3000', 300.0, 3000.0), ('top_3000_16000', 3000.0, 16000.0))


def prediction_check(grid, before_db, after_db, predicted_db, ambient_db=None):
    """Did a retune land? Compares the measured change between two System Sums with the
    predicted change, and with no change at all, in 1/3-octave bands. Volume is removed."""
    third = session_checks._third
    centres = 1000.0 * 2.0 ** (np.arange(-15, 13) / 3.0)
    masks = [(grid >= c / 2.0 ** (1 / 6)) & (grid < c * 2.0 ** (1 / 6)) for c in centres]

    def per_band(y):
        return np.array([float(np.mean(y[m])) for m in masks])
    mid = (grid >= 300.0) & (grid <= 3000.0)
    after = third(grid, after_db)
    ok = np.ones(len(centres), dtype=bool)
    if ambient_db is not None:
        ok = per_band(np.minimum(before_db, after_db) - ambient_db) >= 6.0

    def error(expected_db):
        level = float(np.median((after_db - expected_db)[mid]))
        return per_band(after - third(grid, expected_db)) - level, level

    def rms(e):
        return float(np.sqrt(np.mean(e ** 2)))
    if np.count_nonzero(ok) < 14:
        return {'status': 'NOT_CHECKED',
                'advice': 'Too much of System Sum is close to the background noise. Re-measure it louder or somewhere quieter.'}
    err, level = error(before_db + predicted_db)
    none, _level = error(before_db)
    e_new, e_old = rms(err[ok]), rms(none[ok])
    worst = int(np.argmax(np.where(ok, np.abs(err), -1.0)))
    # The better story must win clearly, and must also explain most of the difference
    clear = abs(e_new - e_old) > 0.3 and min(e_new, e_old) <= 0.67 * max(e_new, e_old)
    status = 'CANNOT_TELL' if not clear else 'LANDED' if e_new < e_old else 'NOT_LOADED'
    # One range that fits the other story means part of the retune may be missing
    split = []
    for name, lo, hi in _RETUNE_BANDS:
        sel = ok & (centres >= lo) & (centres < hi)
        gap = rms(err[sel]) - rms(none[sel]) if np.any(sel) else 0.0
        if (status == 'LANDED' and gap > 0.3) or (status == 'NOT_LOADED' and gap < -0.3):
            split.append(name)
    if split:
        status = 'CANNOT_TELL'
    out = {
        'status': status,
        'rms_error_db': round(e_new, 2),
        'rms_if_nothing_loaded_db': round(e_old, 2),
        'bias_db': round(float(np.mean(err[ok])), 2),
        'worst_band': {'hz': round(float(centres[worst])), 'error_db': round(float(err[worst]), 1)},
        'band_error_db': {k: (round(rms(err[sel]), 2) if np.any(sel) else None) for k, sel in (
            (k, ok & (centres >= lo) & (centres < hi)) for k, lo, hi in _RETUNE_BANDS)},
        'volume_change_removed_db': round(level, 2),
        'advice': {
            'LANDED': 'System Sum changed about as predicted overall. One driver of a left/right pair could still have '
                      'missed its change, and a similar version of the tune could look the same. Check the file name in '
                      'PC-Tool, and look at worst_band before more EQ.',
            'NOT_LOADED': 'System Sum looks as if the old tune is still playing. Load the new tune in PC-Tool, check the '
                          'active setup, then re-measure System Sum. Do not change any EQ from this capture.',
            'CANNOT_TELL': 'The capture does not clearly fit the new tune or the old one. The change may be too small to '
                           'see, only part of it may be loaded, or the mic or volume moved. Check the active setup in '
                           'PC-Tool, then repeat System Sum.'}[status],
    }
    if split:
        out['ranges_that_disagree'] = split
        out['advice'] = ('Part of the range fits the new tune and part fits the old one (see ranges_that_disagree). Only '
                         'part of the retune may be loaded. Check the channels that play there in PC-Tool, then repeat '
                         'System Sum before any more EQ.')
    if not np.all(ok):
        out['bands_skipped_near_noise_hz'] = [round(float(c)) for c in centres[~ok]]
    return out


def _unmodelled_channel_changes(old_tune, new_tune, chan_old, chan_new):
    """Channels outside the modelled roles whose EQ, crossover or level the retune changed.
    A second sub set the same as the first in both tunes is covered by the Subwoofer solo."""
    def settings(path):
        xml = afpx.decode(path)
        lvls = afpx.read_output_levels(xml)
        return {c['index']: tuple(c.get(k) for k in ('peqs', 'shelves', 'hp_hz', 'lp_hz', 'hp_slope_db_oct', 'lp_slope_db_oct'))
                + (lvls.get(c['index'], {}).get('db'),) for c in afpx.channels(xml)}
    old, new = settings(old_tune), settings(new_tune)
    known = {c['index'] for c in list(chan_old.values()) + list(chan_new.values())}
    sub = chan_old.get('sub', {}).get('index')
    twin = {i for i in old if sub is not None and old[i] == old[sub] and new.get(i) == new.get(sub)}
    return [f'ch{i}' for i in sorted((set(old) | set(new)) - known - twin) if old.get(i) != new.get(i)]


def _retune_section(args, grid, fs, load, sys_sum, amb):
    """The prediction_check section: gathers the earlier session, both tunes and the driver shares."""
    old_dir, old_tune = args.retune_from
    if not os.path.isdir(old_dir):
        raise ValueError(f'--retune-from folder not found: {old_dir}')
    if getattr(args, 'dir', None) and os.path.realpath(old_dir) == os.path.realpath(args.dir):
        raise ValueError('--retune-from and --dir are the same folder: give the session measured before the retune')
    before = load(_find_trace(old_dir, ['System Sum.txt']))
    new_tune = getattr(args, 'afpx', None)
    missing = [what for what, absent in (
        ('--afpx (the new tune)', not new_tune), ('System Sum.txt in --dir', sys_sum is None),
        ('System Sum.txt in the --retune-from folder', before is None)) if absent]
    if missing:
        return {'status': 'NOT_CHECKED', 'advice': 'Needs ' + ' and '.join(missing) + '.'}
    mag_old, chan_old = _tune_mag2(grid, old_tune, fs)
    mag_new, chan_new = _tune_mag2(grid, new_tune, fs)
    members = [m for m in _ALL_ROLES if m in chan_old]
    unmapped = {}
    if any(m not in chan_old for _side, ms in _SIDES for m in ms):
        unmapped = _channel_map(afpx.channels(afpx.decode(old_tune)))['unmapped']
    if unmapped:
        # A sum predicted without the midranges or midbasses is wrong everywhere, not only where they play
        return {'status': 'NOT_CHECKED',
                'advice': 'Not every front speaker could be matched to an output (' + ', '.join(unmapped) + '), as on a 3-way '
                          'front, so the whole system cannot be predicted. Do not repeat System Sum for this. Check the file '
                          'name in PC-Tool, and measure each driver you changed on its own.'}
    power, source = _folder_power(old_dir, load), 'the --retune-from session'
    solos = getattr(args, 'solos', None)
    if solos and any(m not in power for m in members):
        if not os.path.isdir(solos[0]):
            raise ValueError(f'--solos folder not found: {solos[0]}')
        mag_s, _chan = _tune_mag2(grid, solos[1], fs)
        power = {m: p * mag_old[m] / np.maximum(mag_s[m], 1e-20)
                 for m, p in _folder_power(solos[0], load).items() if m in mag_old and m in mag_s}
        source = 'the --solos session, moved to the --retune-from tune (predicted)'
    change = _retune_db(power, mag_old, mag_new, members) if members else None
    if change is None:
        lost = [m for m in members if m not in power or m not in mag_new]
        return {'status': 'NOT_CHECKED',
                'advice': 'Needs a consistent solo of every driver, from the --retune-from folder or --solos DIR AFPX. '
                          'Missing or not usable: ' + (_lost_solos(lost, old_dir) or 'no driver roles found in the tune') + '.'}
    out = prediction_check(grid, before, sys_sum, change, amb)
    out['driver_shares'] = source
    if out['status'] == 'NOT_CHECKED':
        return out
    stray = _unmodelled_channel_changes(old_tune, new_tune, chan_old, chan_new)
    if stray:
        out['status'] = 'CANNOT_TELL'
        out['changed_channels_not_in_prediction'] = stray
        out['advice'] = ('The retune also changed channels this check cannot predict (listed). '
                         'Measure those drivers on their own before and after to confirm them.')
    diff = _non_eq_differences(chan_old, chan_new)
    if diff:
        out['not_modelled'] = diff
        out['note'] = ('Timing, polarity, all-pass and crossover phase are not predicted, so errors near a crossover may '
                       'come from these changes. This check does not confirm them.')
    return out


def available_checks(folder):
    """Checks the captures in this folder can feed that no other command reads:
    Normal/Inverted pairs, a volume-up pass, a mono system sum."""
    def there(names):
        return _find_trace(folder, names) is not None
    out = []
    for side, word in (('L', 'left'), ('R', 'right')):
        norm, inv = _pair_names(side)
        if there(norm) and there(inv):
            out.append(f'{word} tweeter/mid phase at the crossover')
    mono, stereo = _sub_mids_pair_names(mono=True), _sub_mids_pair_names(mono=False)
    if (any(there(n) and there(i) for n, i in (mono, stereo))
            or (there(mono[0]) and there(_SHORT_SUB_INVERTED) and not there(stereo[0]))):
        out.append('sub to midbass phase at the crossover')
    if there(['System Sum.txt']):
        if there(['System Sum Volume Up.txt', 'System Sum Vol Up.txt', 'System Sum Louder.txt']):
            out.append('strain at the louder setting')
        if there(['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt']):
            out.append('tone on mono programme')
    return out


def _load_default_target(grid, target_path=None):
    if target_path and target_path != 'default':
        if not os.path.isfile(target_path):
            raise ValueError(f'target curve not found: {target_path}')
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
    changed = _non_eq_differences(chan_a, chan_b) + _other_differences(grid, ref_tune, tune, fs, eq=False)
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


def _same_noise(grid, delta):
    """True when System Sum and the mono capture have one shape, so both were the same noise.
    Mono and uncorrelated noise sum differently in the bass and comb differently in the midrange."""
    if delta is None:
        return False
    bass = delta[(grid >= 30.0) & (grid <= 100.0)]
    mid = delta[(grid >= 300.0) & (grid <= 3000.0)]
    return abs(float(np.median(bass))) < 1.0 and float(np.sqrt(np.mean(mid ** 2))) < 1.0


def _session_evidence(args, grid, target_db, fs, load, find, sys_sum, amb, solos, hold, offsets=None):
    """Mono/uncorrelated tone scores, candidate tunes and L/R consensus across dates.
    solos are as captured; offsets are their level corrections in dB."""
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
    noise = getattr(args, 'sum_noise', None)
    if sys_sum is not None and noise == 'mono':
        # Mono noise reads the bass hot against a target meant for uncorrelated noise
        out['tone_scores'] = {
            'status': 'NOT_SCORED',
            'warning': ('Tone not scored: System Sum was played with mono noise. Capture System Sum.txt again with '
                        'uncorrelated stereo noise, and keep the mono one as "System Sum Mono.txt".')}
        sys_sum = delta = None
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
        if _same_noise(grid, delta):
            tone['warning'] = ('System Sum and the mono capture have the same shape, so they look like the same noise. '
                               'Do not change the bass from these scores. Check which noise each one was played with, '
                               'then re-capture the wrong one: System Sum needs uncorrelated stereo noise.')
        elif noise is None and not (mono_path and delta is not None):
            tone['warning'] = ('This score assumes System Sum was played with uncorrelated stereo noise. The file does not '
                               'say. If both sides played the same noise (as test-signal writes), the bass can read '
                               'about 3 dB too hot: do not cut bass from this score. Run umik-audit again with '
                               '--sum-noise uncorrelated or --sum-noise mono.')
        out['tone_scores'] = tone

    ref = getattr(args, 'afpx', None)
    if not ref:
        return out
    mag_ref, chan_ref = _tune_mag2(grid, ref, fs)
    power = measured = _role_power(solos, amb, offsets, mag_ref)
    borrowed = getattr(args, 'solos', None)
    if borrowed and not hold and any(m in chan_ref and m not in power for m in _ALL_ROLES):
        if not os.path.isdir(borrowed[0]):
            raise ValueError(f'--solos folder not found: {borrowed[0]}')
        mag_b, _chan = _tune_mag2(grid, borrowed[1], fs)
        power = {m: p * mag_ref[m] / np.maximum(mag_b[m], 1e-20)
                 for m, p in _folder_power(borrowed[0], load, mag_b).items() if m in mag_ref and m in mag_b}
        out['driver_shares'] = 'borrowed from the --solos session and moved to the --afpx tune (predicted)'
        moved = _other_differences(grid, borrowed[1], ref, fs)
        if moved:
            out['driver_shares'] += '; ROUGH, these changes between the two tunes are not counted: ' + ', '.join(moved)

    sessions, notes = [], []

    def add(label, look, own, shares, mag_own):
        """own: driver powers measured in this session. shares: how the drivers split the work, which may come
        from another session. Only what was measured here can say what left and right did on this date."""
        halves, used = [], []
        for side, members in _SIDES:
            path = look(_half_names(side))
            arr = load(path)
            if arr is not None:
                used.append(path)
            elif all(m in own for m in members):
                arr = 10.0 * np.log10(sum(own[m] for m in members))
                used += [look(_SOLO_NAMES[m]) for m in members]
            else:
                notes.append(f'{label}: not used, it has no usable {"left" if side == "L" else "right"} side. Name the '
                             f'captures "Front {side} Normal", or "Front {side} Tweeter" and "Front {side} Mid".')
                return
            change = _retune_db(shares, mag_own, mag_ref, members)
            if change is None:
                notes.append(f'{label}: not used, how the front drivers share the work is not known. Add their solos, or --solos.')
                return
            halves.append(arr + change)
        date = next((d for d in map(session_checks.capture_date, filter(None, used)) if d), None)
        if not date:
            notes.append(f'{label}: no REW date in the file header, so it does not count as a separate date')
        sessions.append({'date': date, 'left_db': halves[0], 'right_db': halves[1]})

    if not hold:
        add('this session', find, measured, power, mag_ref)
    for d, tune in getattr(args, 'lr_session', None) or []:
        if not os.path.isdir(d):
            raise ValueError(f'--lr-session folder not found: {d}')
        mag_s, _chan = _tune_mag2(grid, tune, fs)
        own = shares = _folder_power(d, load, mag_s)
        if not all(m in own for _side, ms in _SIDES for m in ms):
            # driver shares from the solos in use, moved to that session's tune
            shares = {m: power[m] * mag_s[m] / np.maximum(mag_ref[m], 1e-20)
                   for _side, ms in _SIDES for m in ms if m in power and m in mag_s and m in mag_ref}
        add(os.path.basename(os.path.normpath(d)), lambda names, d=d: _find_trace(d, names), own, shares, mag_s)
    lr = session_checks.lr_consensus(grid, sessions)
    if notes:
        lr['notes'] = notes
    out['lr_consensus'] = lr

    members = [m for m in _ALL_ROLES if m in chan_ref]
    no_front = [m for _side, ms in _SIDES for m in ms if m not in chan_ref]
    unmapped = _channel_map(afpx.channels(afpx.decode(ref)))['unmapped']
    cands = {}
    for path in getattr(args, 'candidate', None) or []:
        mag_c, chan_c = _tune_mag2(grid, path, fs)
        diff = _non_eq_differences(chan_ref, chan_c)
        other = _other_differences(grid, ref, path, fs)
        if diff or other:
            why = []
            if diff:
                why.append('differs in timing, polarity, all-pass or crossover, which needs phase data')
            if other:
                why.append('differs on an output or filter this prediction does not cover')
            cands[os.path.basename(path)] = {
                'status': 'NOT_SCORED',
                'reason': '; '.join(why) + '. Load it and re-measure to compare',
                'differences': diff + other}
            continue
        row = {'status': 'PREDICTED'}
        change = None if hold or (no_front and unmapped) else _retune_db(power, mag_ref, mag_c, members)
        if no_front and unmapped:
            row['status'] = 'NOT_SCORED'
            row['reason'] = ('Tone not scored: not every front speaker could be matched to an output. '
                             'See channel_map, then load the candidate and re-measure to compare.')
        elif change is None or sys_sum is None:
            lost = _lost_solos([m for m in members if m not in power], getattr(args, 'dir', None))
            row['tone_note'] = ('Tone not scored: needs System Sum on uncorrelated stereo noise and consistent solos for every driver '
                                '(this folder, or --solos from another session).'
                                + (f' Missing or not usable: {lost}.' if lost and not hold else ''))
        else:
            row['tone'] = session_checks.tone_scores(
                grid, sys_sum + change, target_db, delta, anchor_offset_db=base_anchor
            )
            row['tone_anchor_mode'] = 'frozen_baseline'
            if unmapped:
                row['tone_note'] = 'Rough: the share of ' + ', '.join(unmapped) + ' is not in this prediction.'
            row.update(session_checks.level_matched_tone(
                grid, sys_sum, sys_sum + change, target_db, delta, base_anchor))
        side = [_retune_db(power, mag_ref, mag_c, m) for _s, m in _SIDES]
        if not hold and all(x is not None for x in side):
            row['lr_edit'] = session_checks.lr_edit_verdict(
                grid, sessions, side[0], side[1], linked=_linked_edit(mag_ref, mag_c))
        cands[os.path.basename(path)] = row
    if cands:
        out['candidates'] = cands
    return out


def _front_crossovers(chs, roles, fc_given=None):
    """Tweeter/mid crossover per side: --fc-hz, else the corners in the tune, else unknown."""
    out, warnings = {}, []
    for side, tw_k, mid_k in (('FL', 'fl_tw', 'fl_mid'), ('FR', 'fr_tw', 'fr_mid')):
        tw_i, mid_i = roles[tw_k], roles[mid_k]
        hp = chs[tw_i].get('hp_hz') if chs and tw_i is not None else None
        lp = chs[mid_i].get('lp_hz') if chs and mid_i is not None else None
        gap = abs(math.log2(hp / lp)) if hp and lp else 0.0
        in_tune = f'tweeter high-pass {hp:.0f} Hz, mid low-pass {lp:.0f} Hz' if hp and lp else (
            f'tweeter high-pass {hp:.0f} Hz' if hp else f'mid low-pass {lp:.0f} Hz' if lp else None)
        # An octave apart is not one crossover (a 3-way front, or a channel read as the wrong driver)
        # On a 3-way a "Mid" capture may be the midbass, which does not meet the tweeter at all
        either_mid = bool(chs) and mid_i is None and _three_way_front(chs) is not None
        tune_fc = None if gap > 1.0 or not in_tune or either_mid else math.sqrt((hp or lp) * (lp or hp))
        if fc_given is not None:
            fc, source = fc_given, 'given with --fc-hz'
            if tune_fc and abs(math.log2(fc_given / tune_fc)) > 1.0 / 6.0:
                warnings.append(f'{side}: --fc-hz {fc_given:.0f} does not match the tune ({in_tune}). '
                                'Leave --fc-hz out to use the tune, unless you are planning a new crossover.')
        elif tune_fc:
            fc, source = tune_fc, f'read from the tune: {in_tune}'
            if gap > 1.0 / 3.0:
                warnings.append(f'{side}: the two sides of the crossover differ ({in_tune}). Checked at '
                                f'{fc:.0f} Hz, midway. Give --fc-hz if you know where they cross in the car.')
        else:
            fc, source = None, 'unknown'
            warnings.append(f'{side}: tweeter/mid crossover checks not run, ' + (
                'this looks like a 3-way front, so a "Mid" capture could be the midbass or the midrange. If it is the '
                'midrange, give --fc-hz with the tweeter crossover.' if either_mid else
                f'{in_tune} are too far apart to be one crossover. Give --fc-hz.' if in_tune else
                'the crossover is not known. Give --afpx or --fc-hz.'))
        out[side] = {'fc_hz': None if fc is None else round(fc, 1), 'source': source,
                     'tweeter_high_pass_hz': hp, 'mid_low_pass_hz': lp}
    return out, warnings


def command(args):
    """Run all available zero-loopback UMIK-1 audits on a capture folder and/or AFPX."""
    rate_given = bool(getattr(args, 'dsp_rate', None))
    dsp_rate = float(args.dsp_rate) if rate_given else 96000.0
    fc_given = getattr(args, 'fc_hz', None)
    if fc_given is not None and not fc_given > 0:
        raise ValueError('--fc-hz is the tweeter/mid crossover in Hz: give a number above 0, or leave it out')
    tw_fs_hz = getattr(args, 'tweeter_fs_hz', None)
    mid_fs = getattr(args, 'mid_fs_hz', None)
    if mid_fs is not None and not 10.0 <= float(mid_fs) <= 1000.0:
        raise ValueError('--mid-fs-hz must be the midbass resonance in Hz, between 10 and 1000')
    if tw_fs_hz is not None and not tw_fs_hz > 0:
        raise ValueError('--tweeter-fs-hz is the tweeter resonance in Hz from its data sheet: give a number above 0, or leave it out')
    report = {'version': '1.51.2', 'dsp_rate_hz': dsp_rate, 'sections': {}}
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
        three_way = _three_way_front(chs)
        report['sections']['channel_map'] = _channel_map(chs)
        assumed = _assumed_crossovers(chs)
        if assumed:
            report['crossover_model'] = {
                'status': 'ASSUMED',
                'sections': assumed,
                'advice': 'The filter type of these crossovers could not be confirmed from the file. Compare each one with '
                          'the type shown in PC-Tool. If it differs, do not use the acoustic_xo results or any early or '
                          'late result for that driver.'}
        eq_health = {}
        for ch in chs:
            if ch.get('inferred_role') in ('tweeter', 'midbass/mid', 'midrange', 'sub') or not _idle(ch):
                eq_health[f"ch{ch['index']}_{ch['inferred_role'].split(' ')[0].rstrip('?')}"] = eq_health_audit(
                    ch.get('peqs'), fs=dsp_rate, shelves=ch.get('shelves'), apfs=ch.get('all_passes')
                )
        report['sections']['eq_health'] = eq_health
    else:
        roles, three_way = _resolve_channel_roles([]), None

    # Say where each value came from: another car's number must never pass as this car's
    front_xo, xo_warnings = _front_crossovers(chs, roles, None if fc_given is None else float(fc_given))
    fc_by_side = {side: row['fc_hz'] for side, row in front_xo.items()}
    report['inputs'] = {
        'front_crossover': front_xo,
        'dsp_rate': {'hz': dsp_rate, 'source': 'given with --dsp-rate' if rate_given else
                     'assumed for the filter models only; delays in ms are not reported'},
        'tweeter_fs': {'hz': tw_fs_hz, 'source': 'unknown: tweeter high-pass safety not checked'
                       if tw_fs_hz is None else 'given with --tweeter-fs-hz'},
    }
    if chs and not rate_given:
        xo_warnings.append('DSP rate not given: filters were modelled at 96 kHz and delays in ms were not checked. '
                           'Confirm the rate in PC-Tool, then run again with --dsp-rate.')
    if xo_warnings:
        report['warnings'] = xo_warnings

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
        amb_dir = os.path.dirname(os.path.abspath(amb_path)) if amb_path else None
        report['inputs']['ambient'] = {'source': (
            'none: background noise not checked' if not amb_dir else
            'Ambient.txt in this folder' if os.path.realpath(amb_dir) == os.path.realpath(folder) else
            f'not in this folder: taken from the "{os.path.basename(amb_dir)}" folder beside it. If that is another car or '
            'day, capture Ambient.txt here with the generator off and run it again')}
        amb = load_interp(amb_path)
        fl_tw = load_interp(find(_SOLO_NAMES['fl_tw']))
        fr_tw = load_interp(find(_SOLO_NAMES['fr_tw']))
        fl_mid = load_interp(find(_SOLO_NAMES['fl_mid']))
        fr_mid = load_interp(find(_SOLO_NAMES['fr_mid']))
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
        sm_n, sm_i, sub_pair_is_mono, sub_pair_warning = _sub_pair(load_interp, find)
        if sub_pair_is_mono and sm_i is not None:
            sm_i_mono = sm_i
        elif sm_i is None:
            used.discard(os.path.basename(_find_trace(folder, _SHORT_SUB_INVERTED) or ''))
        # As captured: signal-to-noise gates and shape-only fits must not see a corrected level
        raw = {'fl_tw': fl_tw, 'fr_tw': fr_tw, 'fl_mid': fl_mid, 'fr_mid': fr_mid, 'sub': sub}

        # 0. Was the volume changed between the solos and the combined captures?
        level = {}
        solos = dict(raw)
        mag2 = _tune_mag2(grid, args.afpx, dsp_rate)[0] if chs else None
        mids_pass = _passband(mag2, 'fl_mid', 'fr_mid')
        for tw_k, mid_k, n_arr, i_arr in (('fl_tw', 'fl_mid', fl_n, fl_i), ('fr_tw', 'fr_mid', fr_n, fr_i)):
            if n_arr is None or solos[tw_k] is None or solos[mid_k] is None:
                continue
            for key, res in zip((tw_k, mid_k), session_checks.solo_level_offsets(
                    grid, solos[tw_k], solos[mid_k], n_arr, i_arr, ambient_db=amb,
                    passband=(_passband(mag2, tw_k), _passband(mag2, mid_k)))):
                level[key] = res
                solos[key] = solos[key] + res['apply_db']
        # On a 3-way a "Mid" solo may be the midrange, which does not meet the sub
        if (sm_n_st is not None and sub is not None and solos['fl_mid'] is not None and solos['fr_mid'] is not None
                and not three_way):
            both = 10.0 * np.log10(_db_to_power(solos['fl_mid']) + _db_to_power(solos['fr_mid']))
            level['sub'] = session_checks.solo_level_offsets(
                grid, sub, both, sm_n_st, sm_i_st, ambient_db=amb,
                passband=(_passband(mag2, 'sub'), mids_pass))[0]
            solos['sub'] = sub + level['sub']['apply_db']
        elif sm_n_mono is not None and sub_mono is not None and mids_mono is not None:
            res_sub_m, res_mids_m = session_checks.solo_level_offsets(
                grid, sub_mono, mids_mono, sm_n_mono, sm_i_mono, ambient_db=amb,
                passband=(_passband(mag2, 'sub'), mids_pass))
            level['sub_mono'] = res_sub_m
            level['mids_mono'] = res_mids_m
            sub_mono = sub_mono + res_sub_m['apply_db']
            mids_mono = mids_mono + res_mids_m['apply_db']
        shifted = sorted(k for k, r in level.items() if r['status'] == 'LEVEL_SHIFT')
        odd = sorted(k for k, r in level.items() if r['status'] == 'UNEXPLAINED_MISMATCH')
        unchecked = sorted(k for k, r in level.items() if r['status'] == 'NOT_CHECKED')
        solo_levels = {
            'status': 'HOLD' if odd else ('CORRECTED' if shifted else (
                'OK' if len(unchecked) < len(level) else 'NOT_CHECKED')),
            'solos': level,
            'corrected': shifted,
            'advice': (
                'Do not re-measure yet. ' + ', '.join(odd) + ': the solo differs from its pair capture in shape, and '
                'this may only be cabin noise. Run it again with --afpx (the tune loaded for these captures)'
                + (' or add Ambient.txt' if amb is None else '') + '. Until then do not use L/R, phase or share '
                'results built on it.' if odd and not mag2 else
                'Re-measure ' + ', '.join(odd) + ': the solo differs from its pair capture in shape, not just level. '
                'Do not use L/R, phase or share results built on it.' if odd else
                'Volume changed during the session. ' + ', '.join(shifted) + ' were shifted to match the pair captures '
                'for this report only; the files are untouched.' if shifted else
                'Solo and pair levels agree.' if level and not unchecked else
                'Not checked: ' + ', '.join(unchecked) + '. There was no band where the solo could be compared with its '
                'pair capture, so results that use it assume the volume never moved.' if level else
                'No pair capture to check the solo levels against, so L/R results assume the volume never moved.'),
        }
        if front is not None and fl_n is not None and fr_n is not None:
            fm = (grid >= 300.0) & (grid <= 5000.0)
            halves = 10.0 * np.log10(sum(_db_to_power(v) for v in (fl_n, fr_n)))
            solo_levels['front_stage_minus_pairs_db'] = round(float(np.median((front - halves)[fm])), 2)
        report['sections']['solo_levels'] = solo_levels

        # EQ ripple again, now against each driver's own solo (captured on --afpx)
        for key, solo in (*raw.items(), ('rl', rl_tr), ('rr', rr_tr)):
            ci = roles[key]
            name = f"ch{ci}_{chs[ci]['inferred_role']}" if ci is not None and ci < len(chs) else None
            if solo is None or key in odd or name not in report['sections'].get('eq_health', {}):
                continue
            ch = chs[ci]
            # Stay clear of the crossover slopes: they are not a driver error
            band = ((ch.get('hp_hz') or 20.0) * 1.25, (ch.get('lp_hz') or 20000.0) / 1.25)
            report['sections']['eq_health'][name] = eq_health_audit(
                ch.get('peqs'), fs=dsp_rate, shelves=ch.get('shelves'), apfs=ch.get('all_passes'),
                freqs=grid, measured_db=solo, target_db=target_db, passband_hz=band, ambient_db=amb)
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
            def xo_only(i, drop):
                bare = dict(chs[i], peqs=[], shelves=[], **{drop: None})
                return _channel_complex_H(grid, bare, 0.0, fs=dsp_rate)
            for side, role_key, mid_arr in (('FL', 'fl_mid', raw['fl_mid']), ('FR', 'fr_mid', raw['fr_mid'])):
                ci = roles[role_key]
                if ci is not None and ci < len(chs) and mid_arr is not None and fc_by_side[side]:
                    h_cur = _channel_complex_H(grid, chs[ci], lvls.get(ci, {}).get('db', 0.0), fs=dsp_rate)
                    axo[side] = acoustic_xo_synthesize(
                        grid, mid_arr, amb, h_cur, fc_hz=fc_by_side[side], tweeter_fs_hz=tw_fs_hz,
                        eq_H=_channel_eq_only_H(grid, chs[ci], fs=dsp_rate),
                        cur_lp_H=xo_only(ci, 'hp_hz'),
                        tw_hp_H=None if roles[side.lower() + '_tw'] is None else xo_only(roles[side.lower() + '_tw'], 'lp_hz'),
                        tweeter_hp_hz=front_xo[side]['tweeter_high_pass_hz'],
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
            h_mid_ac = _channel_complex_H(grid, chs[mid_i], lvls.get(mid_i, {}).get('db', 0.0), fs=dsp_rate)
            if bm['fb_hz'] is not None:
                h_mid_ac = h_mid_ac * _biquad_lp2_H(grid, bm['fb_hz'], bm['qb'])
            return np.angle(h_tw / np.where(np.abs(h_mid_ac) > 1e-12, h_mid_ac, 1e-12))

        def _crossover_phase(a, b):
            """Phase between the crossover filters of outputs a and b, or None."""
            if a is None or b is None:
                return None
            ha, hb = (_channel_complex_H(grid, dict(chs[i], peqs=[], shelves=[]), 0.0, fs=dsp_rate) for i in (a, b))
            return np.angle(ha * np.conj(hb))

        pairs = {}
        dphi_mp_map = {}
        xo_unknown = ('Crossover unknown: see warnings, then give --fc-hz.' if chs else
                      'Crossover unknown: give --afpx or --fc-hz.')
        if fl_n is not None and fl_i is not None and not fc_by_side['FL']:
            pairs['FL'] = {'status': 'NOT_CHECKED', 'advice': xo_unknown}
        elif fl_tw is not None and fl_mid is not None and fl_n is not None and fl_i is not None:
            dphi_fl = _side_delta_phi_mp('FL', 'fl_tw', 'fl_mid')
            dphi_mp_map['FL'] = dphi_fl
            pairs['FL'] = polarity_flip_phase_audit(grid, fl_tw, fl_mid, fl_n, fl_i, fc_hz=fc_by_side['FL'], delta_phi_mp_rad=dphi_fl,
                                                    crossover_phase_rad=_crossover_phase(roles['fl_tw'], roles['fl_mid']))
        if fr_n is not None and fr_i is not None and not fc_by_side['FR']:
            pairs['FR'] = {'status': 'NOT_CHECKED', 'advice': xo_unknown}
        elif fr_tw is not None and fr_mid is not None and fr_n is not None and fr_i is not None:
            dphi_fr = _side_delta_phi_mp('FR', 'fr_tw', 'fr_mid')
            dphi_mp_map['FR'] = dphi_fr
            pairs['FR'] = polarity_flip_phase_audit(grid, fr_tw, fr_mid, fr_n, fr_i, fc_hz=fc_by_side['FR'], delta_phi_mp_rad=dphi_fr,
                                                    crossover_phase_rad=_crossover_phase(roles['fr_tw'], roles['fr_mid']))

        sub_for_phase = sub_mono if (sub_pair_is_mono and sub_mono is not None) else (sub if sub is not None else sub_mono)
        mids_for_sub = (10.0 * np.log10(_db_to_power(fl_mid) + _db_to_power(fr_mid))
                        if (fl_mid is not None and fr_mid is not None and not three_way) else None)
        # Mono noise reads the bass about 3 dB hotter, so the solos must be the same noise as the pair
        if mids_mono is not None and (sub_pair_is_mono or sm_n is None or mids_for_sub is None):
            mids_for_sub = mids_mono
        uncorr_sub = not sub_pair_is_mono      # the pair's own noise, whatever solos sit beside it
        cur_sub_lp_est = 80.0
        if chs and roles['sub'] is not None and chs[roles['sub']].get('lp_hz'):
            cur_sub_lp_est = float(chs[roles['sub']]['lp_hz'])
        if sub_for_phase is not None and mids_for_sub is not None and sm_n is not None and sm_i is not None:
            pairs['Sub_Mids'] = polarity_flip_phase_audit(
                grid, sub_for_phase, mids_for_sub, sm_n, sm_i,
                fc_hz=cur_sub_lp_est, uncorrelated_sub_mode=uncorr_sub, detect_acoustic_fc=True,
                crossover_phase_rad=_crossover_phase(roles['sub'], three_way[0][0] if three_way else roles['fl_mid']),
            )
            if (pairs['Sub_Mids']['status'] == 'CAPTURE_MISMATCH' and sub_pair_is_mono
                    and (sub_mono is None or mids_mono is None)):
                pairs['Sub_Mids']['advice'] = (
                    'The pair was played with mono noise but a solo was not, so the levels do not compare. Capture '
                    + ' and '.join(f'"{n}.txt"' for n, arr in (('Subwoofer Mono', sub_mono), ('Front Midbass Mono', mids_mono))
                                   if arr is None) + ' with the same mono noise and volume, then run it again.')
        sub_out = chs[roles['sub']] if chs and roles['sub'] is not None else None
        for trial in pairs.get('Sub_Mids', {}).get('sub_trials', []):
            ms = trial['sub_delay_change_ms']
            if ms:
                trial['how_to_enter'] = _how_to_enter(ms, sub_out, dsp_rate if rate_given else None)
                pairs['Sub_Mids']['action'] += f" For {ms:+.2f} ms: {trial['how_to_enter']}."
        if pairs:
            report['sections']['polarity_flip_phase'] = pairs

        before_dir = getattr(args, 'phase_before', None)
        if before_dir and not os.path.isdir(before_dir):
            raise ValueError(f'--phase-before folder not found: {before_dir}')
        if before_dir and os.path.realpath(before_dir) == os.path.realpath(folder):
            raise ValueError('--phase-before and --dir are the same folder: give the session captured before the step')
        if getattr(args, 'phase_before_afpx', None) and not before_dir:
            report['sections']['sub_phase_step_verify'] = {
                'status': 'NOT_RUN', 'advice': 'Phase step not checked. Add --phase-before with the earlier folder.'}
        if before_dir and (sm_n is None or sm_i is None):
            gaps = [_step_pair_missing(folder, 'The new folder (--dir)') or sub_pair_warning,
                    _step_pair_missing(before_dir, 'The --phase-before folder')]
            report['sections']['sub_phase_step_verify'] = {
                'status': 'NOT_RUN', 'advice': 'Phase step not checked. ' + ' '.join(g for g in gaps if g)}

        # Direct Normal-vs-Inverted sub handoff check (works even on 3-capture
        # verification runs that omit fresh solos).
        if sm_n is not None and sm_i is not None:
            ni_sub = _smooth_frac_oct(grid, sm_n, frac=1.0 / 6.0) - _smooth_frac_oct(grid, sm_i, frac=1.0 / 6.0)
            xo_hz = float(pairs.get('Sub_Mids', {}).get('acoustic_fc_hz') or cur_sub_lp_est)
            b_at = (grid >= xo_hz / 2.0 ** 0.125) & (grid <= xo_hz * 2.0 ** 0.125)
            b_up = (grid > xo_hz * 2.0 ** 0.125) & (grid <= xo_hz * 2.0 ** 0.4)
            report['sections']['sub_phase_check'] = {
                'mode': 'correlated_mono' if sub_pair_is_mono else 'stereo_uncorrelated',
                'eval_fc_hz': round(xo_hz, 1),
                'eval_fc_source': ('equal level of the sub and midbass solos' if 'acoustic_fc_hz' in pairs.get('Sub_Mids', {})
                                   else 'sub low-pass in the tune' if chs else 'assumed: give --afpx or the solos'),
                'norm_minus_inv_at_fc_db': round(float(np.interp(xo_hz, grid, ni_sub)), 2),
                'crossover_band_hz': [round(float(grid[b_at][0]), 0), round(float(grid[b_at][-1]), 0)],
                'mean_at_crossover_db': round(float(np.mean(ni_sub[b_at])), 2),
                'mean_above_crossover_db': round(float(np.mean(ni_sub[b_up])), 2),
                'crossover_band_positive': bool(np.min(ni_sub[b_at]) > 0.0),
                'profile_db': _xo_profile(grid, ni_sub, xo_hz),
            }

            # Optional two-capture phase-step sign verification (--phase-before DIR)
            if before_dir:
                a_norm, a_inv = sm_n, sm_i
                b_norm, b_inv, b_mono, b_warn = _sub_pair(load_interp, lambda n: _find_trace(before_dir, n))
                if b_norm is not None and b_mono != sub_pair_is_mono:
                    # One folder may hold both kinds: use the stereo pair when both folders have it
                    b_st = [load_interp(_find_trace(before_dir, n)) for n in _sub_mids_pair_names(mono=False)]
                    if all(x is not None for x in (*b_st, sm_n_st, sm_i_st)):
                        (b_norm, b_inv), a_norm, a_inv, b_mono = b_st, sm_n_st, sm_i_st, sub_pair_is_mono
                if b_norm is None or b_mono != sub_pair_is_mono:
                    report['sections']['sub_phase_step_verify'] = {
                        'status': 'NOT_RUN',
                        'advice': 'Phase step not checked. ' + (
                            _step_pair_missing(before_dir, 'The --phase-before folder')
                            or (f'In the --phase-before folder: {b_warn}' if b_warn else
                                'One folder holds mono pairs and the other stereo pairs: re-capture with the same signal.'))}
                    b_norm = None
                if b_norm is not None and b_inv is not None:
                    b_sub = load_interp(_find_trace(before_dir, ['Subwoofer Mono.txt', 'Sub Mono.txt', 'Subwoofer.txt', 'Sub.txt']))
                    b_mids = load_interp(_find_trace(before_dir, ['Front Midbass Mono.txt', 'Front Mids Mono.txt', 'Front Mids.txt']))
                    step_fc = xo_hz
                    if b_sub is not None and b_mids is not None:
                        sa_b = _smooth_frac_oct(grid, b_sub, frac=1.0 / 6.0)
                        sb_b = _smooth_frac_oct(grid, b_mids, frac=1.0 / 6.0)
                        srch = (grid >= 0.55 * cur_sub_lp_est) & (grid <= 1.45 * cur_sub_lp_est)
                        if np.any(srch):
                            idx_m = int(np.argmin(np.abs(sa_b[srch] - sb_b[srch])))
                            if float(np.abs(sa_b[srch] - sb_b[srch])[idx_m]) <= 6.0:
                                step_fc = float(grid[srch][idx_m])
                    b_sys_m = load_interp(_find_trace(before_dir, ['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt']))
                    a_sys_m = load_interp(getattr(args, 'mono_sum', None) or _find_trace(folder, ['System Sum Mono.txt', 'System Sum Correlated.txt', 'Correlated System Sum.txt']))
                    b_sys_s = load_interp(_find_trace(before_dir, ['System Sum.txt']))
                    step_rad, why_not = None, 'give --afpx and --phase-before-afpx to read early or late as well'
                    if getattr(args, 'phase_before_afpx', None) and getattr(args, 'afpx', None) and not rate_given:
                        why_not = 'give --dsp-rate: the size of a delay step depends on the confirmed rate'
                    elif getattr(args, 'phase_before_afpx', None) and getattr(args, 'afpx', None):
                        step_rad, why_not = sub_step_between_tunes(grid, args.phase_before_afpx, args.afpx, dsp_rate)
                    res = sub_phase_step_verify(
                        grid, b_norm, b_inv, a_norm, a_inv, fc_hz=step_fc,
                        before_sys_mono_db=b_sys_m, after_sys_mono_db=a_sys_m,
                        before_sys_stereo_db=b_sys_s, after_sys_stereo_db=sys_sum, step_rad=step_rad,
                    )
                    if step_rad is None:
                        res['signed_phase'] = {'status': 'NOT_RUN', 'advice': why_not}
                    trial = res['signed_phase'].get('next_trial')
                    if trial:
                        trial['how_to_enter'] = _how_to_enter(trial['sub_delay_change_ms'], sub_out, dsp_rate)
                        res['signed_phase']['advice'] += f" For the delay: {trial['how_to_enter']}."
                    report['sections']['sub_phase_step_verify'] = res

        # 6. Up-front bass node-avoidance & data-driven offset-XO optimizer
        same_noise = sub_mono is not None and mids_mono is not None and mids_for_sub is mids_mono
        sub_for_upfront = sub_mono if same_noise or sub is None else sub
        if front is not None and sub_for_upfront is not None and mids_for_sub is not None:
            sub_ch = chs[roles['sub']] if chs and roles['sub'] is not None else {}
            mid_idx = [roles[k] for k in ('fl_mid', 'fr_mid') if chs and roles[k] is not None]
            if not mid_idx and _three_way_front(chs):
                mid_idx = list(_three_way_front(chs)[0])  # a 3-way front meets the sub at its midbasses
            mid_chs = [chs[i] for i in mid_idx]
            mid_ch = mid_chs[0] if mid_chs else {}
            # Both filters must be on, and both mids set the same, or there is no one current crossover to move.
            xo_known = bool(sub_ch.get('lp_hz') and sub_ch.get('lp_slope_db_oct')
                            and mid_ch.get('hp_hz') and mid_ch.get('hp_slope_db_oct')
                            and all(m.get('hp_hz') and abs(float(m['hp_hz']) - float(mid_ch['hp_hz'])) < 0.5
                                    and m.get('hp_slope_db_oct') == mid_ch['hp_slope_db_oct'] for m in mid_chs)
                            and sub_ch['lp_slope_db_oct'] % 6 == 0 and mid_ch['hp_slope_db_oct'] % 6 == 0)
            report['sections']['upfront_bass'] = upfront_bass_audit(
                grid, sub_for_upfront, mids_for_sub, front, target_db, norm_db=sm_n, inv_db=sm_i,
                mid_fs_hz=getattr(args, 'mid_fs_hz', None),
                cur_sub_lp_hz=sub_ch['lp_hz'] if xo_known else 80.0,
                cur_mid_hp_hz=mid_ch['hp_hz'] if xo_known else 80.0,
                cur_sub_lp_slope=sub_ch['lp_slope_db_oct'] if xo_known else 24,
                cur_mid_hp_slope=mid_ch['hp_slope_db_oct'] if xo_known else 24,
                cur_xo_known=xo_known,
            )

        # Shared delay lookups for Barron relative window checks
        rear_ms = None
        front_mid_ms = None
        rear_unchecked = None
        if chs and roles['rl'] is not None and roles['rr'] is not None:
            dl_r = chs[roles['rl']].get('delay_samples')
            dr_r = chs[roles['rr']].get('delay_samples')
            if dl_r is not None and dr_r is not None and not rate_given:
                rear_unchecked = {'status': 'NOT_CHECKED', 'rl_samples': int(float(dl_r)), 'rr_samples': int(float(dr_r)),
                                  'advice': 'Give --dsp-rate to read the rear delays in ms.'}
            elif dl_r is not None and dr_r is not None:
                rear_ms = (float(dl_r) / (dsp_rate / 1000.0), float(dr_r) / (dsp_rate / 1000.0))
        if chs and roles['fl_mid'] is not None and roles['fr_mid'] is not None:
            dl_f = chs[roles['fl_mid']].get('delay_samples')
            dr_f = chs[roles['fr_mid']].get('delay_samples')
            if dl_f is not None and dr_f is not None and rate_given:
                front_mid_ms = (float(dl_f) / (dsp_rate / 1000.0), float(dr_f) / (dsp_rate / 1000.0))

        # 7. Defensive Blauert stage-height & hardware-capped rear stagger audit
        if front is not None:
            xo_slope = {}
            for side, tw_k, mid_k in (('FL', 'fl_tw', 'fl_mid'), ('FR', 'fr_tw', 'fr_mid')):
                if roles[tw_k] is not None and roles[mid_k] is not None:
                    pair_slopes = chs[roles[tw_k]].get('hp_slope_db_oct'), chs[roles[mid_k]].get('lp_slope_db_oct')
                    xo_slope[side] = sum(pair_slopes) / 2.0 if all(pair_slopes) else None
            sh_res = stage_height_blauert_audit(
                grid, front, target_db, fl_mid if fc_by_side['FL'] else None, fl_tw,
                fr_mid if fc_by_side['FR'] else None, fr_tw,
                rear_delays_ms=rear_ms, front_mid_delays_ms=front_mid_ms, xo_hz=fc_by_side,
                xo_slope_db=xo_slope,
            )
            if rear_unchecked:
                sh_res['rear_stagger'] = rear_unchecked
            sh_res['door_pull_not_checked'] = [s for s in ('FL', 'FR') if s not in sh_res['door_pull_tw_minus_mid_db']]
            report['sections']['stage_height'] = sh_res

        # 8. Differential rear-fill audit (level, glare, L/R balance, delays)
        rear_vs_front_db = None
        if front is not None and rl_tr is not None and rr_tr is not None:
            rf_res = rear_fill_audit(
                grid, rl_tr, rr_tr, front,
                rear_delays_ms=rear_ms, front_mid_delays_ms=front_mid_ms,
            )
            if rear_unchecked:
                rf_res['delays'] = rear_unchecked
            report['sections']['rear_fill'] = rf_res
            rear_vs_front_db = rf_res.get('rear_vs_front_400_1500_db')

        report['sections']['uncorrelated_noise_bias'] = uncorrelated_noise_bias_note(
            rear_vs_front_db=rear_vs_front_db
        )

        # Tone for uncorrelated noise and for mono programme, then candidate tunes and L/R evidence
        report['sections'].update(_session_evidence(
            args, grid, target_db, dsp_rate, load_interp, find, sys_sum, amb,
            dict(raw, rl=rl_tr, rr=rr_tr), bool(odd),
            offsets={k: r['apply_db'] for k, r in level.items()}))
        if getattr(args, 'retune_from', None):
            report['sections']['prediction_check'] = _retune_section(args, grid, dsp_rate, load_interp, sys_sum, amb)

        # 9. Optional clean-slate psychoacoustic PEQ rehab proposals (PEQ-only de-embed)
        if getattr(args, 'rehab', False) and chs:
            rehab = {}
            # Passband edges (low, high) as multiples of the channel's own corners;
            # the last pair is used where the tune has no crossover on that side.
            rehab_specs = []
            for side, tw_k, mid_k in (('FL', 'fl_tw', 'fl_mid'), ('FR', 'fr_tw', 'fr_mid')):
                if not fc_by_side[side]:
                    continue
                tw_lo = mid_hi = fc_by_side[side]
                if fc_given is None:
                    # Corners apart: never lift a driver outside its own filter
                    tw_lo = max(tw_lo, front_xo[side]['tweeter_high_pass_hz'] or tw_lo)
                    mid_hi = min(mid_hi, front_xo[side]['mid_low_pass_hz'] or mid_hi)
                rehab_specs += [(roles[tw_k], raw[tw_k], 'tweeter', (1.0, None), (tw_lo, 16000.0), 6, 1.5),
                                (roles[mid_k], raw[mid_k], 'midbass/mid', (95.0 / 80.0, 0.90), (95.0, 0.90 * mid_hi), 7, 2.5)]
            rehab_specs.append((roles['sub'], raw['sub'], 'sub', (95.0 / 80.0, 75.0 / 80.0), (28.0, 75.0), 5, 2.0))
            rehab_by_ci = {}
            for ci, arr, role, edge, pb, mb, mbst in rehab_specs:
                if ci is None or arr is None or ci >= len(chs):
                    continue
                h_eq = _channel_eq_only_H(grid, chs[ci], fs=dsp_rate)
                he_db = 20.0 * np.log10(np.maximum(np.abs(h_eq), 1e-12))
                hp_f, lp_f = chs[ci].get('hp_hz'), chs[ci].get('lp_hz')
                pb = (edge[0] * hp_f if hp_f else pb[0], edge[1] * lp_f if lp_f and edge[1] else pb[1])
                if role == 'sub':
                    pb = (max(28.0, pb[0]), pb[1])
                xo_db, pb, xo_notes = _rehab_reference(grid, chs[ci], pb, fs=dsp_rate)
                pb_m = (grid >= pb[0]) & (grid <= pb[1])
                if np.count_nonzero(pb_m) < 6:
                    rehab[f'ch{ci}_{role}'] = {
                        'status': 'NOT_CHECKED', 'peqs': [], 'band_count': 0,
                        'notes': xo_notes or ['The crossovers leave no usable band for this driver. Check them in PC-Tool.']}
                    continue
                he_ref = float(np.median(he_db[pb_m]))
                # Cap de-embedding boost at +18 dB to prevent noise-floor amplification
                delta_inv = np.clip(he_ref - he_db, -18.0, 18.0)
                raw_drv = arr + delta_inv
                res = clean_slate_peq_rehab(
                    grid, raw_drv, target_db + xo_db, ambient_db=amb, measured_db=arr, role=role,
                    passband_hz=pb, fc_hz=(pb[0] if role == 'tweeter' else None),
                    max_bands=mb, fs=dsp_rate, max_boost_db=mbst,
                )
                if any(p['g_db'] > 0 and abs(math.log2(p['f_hz'] / hz)) < 0.5
                       for p in res['peqs'] for hz in (hp_f, lp_f) if hz):
                    xo_notes.append('A boost here sits close to the crossover, where the other driver also plays. '
                                    'It can make a hump in the sum. Load it only if the drivers measured together '
                                    'also dip there, then re-measure.')
                if xo_notes:
                    res['notes'] = xo_notes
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
                        fc_hz=fc_by_side[side], rho=rho, gamma_hat=float(p_res['gamma_hat']),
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
        if sub_pair_warning:
            notes.append(sub_pair_warning)
        if three_way and mids_mono is None and (sub is not None or sub_mono is not None):
            notes.append('Sub to midbass checks: not run in full. On a 3-way front they need "Front Midbass Mono.txt" '
                         '(both midbasses, mono noise, midranges and tweeters muted).')
        notes.extend(report['sections'].get('channel_map', {}).get('warnings', []))
        tone_warning = report['sections'].get('tone_scores', {}).get('warning')
        if tone_warning:
            notes.append(tone_warning)
        notes.extend(_inverted_not_used(
            unused, sm_i is not None, [s for s, arr in (('L', fl_i), ('R', fr_i)) if arr is not None]))
        halves = [] if chs else [fn for fn in unused if fn.lower().endswith(
            ('front l normal.txt', 'front r normal.txt', 'front left normal.txt', 'front right normal.txt'))]
        if halves:
            notes.append(f"{', '.join(halves)}: used only for the left/right comparison, which needs the tune file. "
                         'Run again with --afpx and the tune that was playing.')
        if len(unused) > len(halves):
            notes.append('Some captures were not recognised by name: check captures.not_used.')
        if notes:
            report['captures']['warnings'] = notes
    else:
        if getattr(args, 'retune_from', None):
            report['sections']['prediction_check'] = {
                'status': 'NOT_CHECKED', 'advice': 'Give --dir, the folder measured after the retune.'}
        if getattr(args, 'phase_before', None):
            report['sections']['sub_phase_step_verify'] = {
                'status': 'NOT_RUN', 'advice': 'Phase step not checked. Give --dir, the folder captured after the step.'}

    return report


if __name__ == '__main__':
    print('Import zero_loopback or run via: python pipeline.py umik-audit ...')
    sys.exit(0)
