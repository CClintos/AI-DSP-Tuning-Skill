"""Session-level evidence checks for magnitude-only MMM captures (read-only).

- solo_level_offsets: was the volume changed between the solo captures and the
  combined captures of the same session?
- tone_scores / mono_delta: score a system curve for uncorrelated noise and for
  mono programme (bass, lead vocal) side by side.
- lr_consensus / lr_edit_verdict: does a left/right error, and the edit meant to
  fix it, repeat on separate dates?
"""

from __future__ import annotations

from datetime import datetime
import re

import numpy as np

import tunelib

# A repeat MMM pass of an unchanged system moves broadband level by well under
# 1 dB; a volume knob step is usually 2 dB or more.
LEVEL_SHIFT_DB = 2.5
LEVEL_SPREAD_DB = 2.5
ANCHOR_HZ = (300.0, 3000.0)
SCORE_BANDS = {'all_30_16000': (30.0, 16000.0), 'bass_30_120': (30.0, 120.0),
               'low_mid_120_300': (120.0, 300.0), 'mid_300_3000': (300.0, 3000.0)}


def _pw(db):
    return 10.0 ** (np.asarray(db, dtype=float) / 10.0)


def _db(p):
    return 10.0 * np.log10(np.maximum(np.asarray(p, dtype=float), 1e-30))


def _band(f, lo_hi):
    return (f >= lo_hi[0]) & (f <= lo_hi[1])


def _rms(x):
    return float(np.sqrt(np.mean(np.square(x))))


def capture_date(path):
    """ISO date from a REW export's own '* Dated:' header, or None."""
    with open(path, 'r', encoding='utf-8', errors='ignore') as fh:
        for i, line in enumerate(fh):
            m = re.match(r'\*\s*Dated:\s*([A-Za-z]{3})\w*\s+(\d{1,2}),\s+(\d{4})', line)
            if m:
                try:
                    return datetime.strptime(' '.join(m.groups()), '%b %d %Y').date().isoformat()
                except ValueError:
                    return None
            if i > 40:
                break
    return None


# ---------------------------------------------------------------------------
# Volume change between solos and combined captures
# ---------------------------------------------------------------------------
def solo_level_offsets(freqs, a_db, b_db, norm_db, inv_db=None, ambient_db=None):
    """Level offset (dB to ADD) of solos A and B against their own A+B capture.

    Only bins where one driver carries the pair by 10 dB are used, so the unknown
    crossover phase cannot bias the answer: there A+B equals the driver alone.
    A volume change is one constant, so an offset that varies over frequency is
    reported as unexplained and must not be corrected.
    """
    f = np.asarray(freqs, dtype=float)
    solo = [np.asarray(tunelib.power_smooth_db(f, a_db)), np.asarray(tunelib.power_smooth_db(f, b_db))]
    pair_raw = _db((_pw(norm_db) + _pw(inv_db)) / 2.0) if inv_db is not None else np.asarray(norm_db, dtype=float)
    pair = np.asarray(tunelib.power_smooth_db(f, pair_raw))
    usable = [np.ones(len(f), dtype=bool) for _ in solo]
    if ambient_db is not None:
        amb = np.asarray(tunelib.power_smooth_db(f, ambient_db))
        usable = [(s - amb >= 10.0) & (pair - amb >= 10.0) for s in solo]
    off = [0.0, 0.0]
    info = [None, None]
    for _ in range(4):
        new = list(off)
        for i in (0, 1):
            own, other = solo[i] + off[i], solo[1 - i] + off[1 - i]
            m = usable[i] & (own - other >= 10.0) & (own >= np.max(own) - 25.0)
            if np.count_nonzero(m) < 12:
                info[i] = None
                continue
            d = (pair - solo[i])[m]
            med = float(np.median(d))
            info[i] = {'offset_db': round(med, 2),
                       'spread_db': round(float(np.percentile(np.abs(d - med), 75)), 2),
                       'bins': int(np.count_nonzero(m)),
                       'band_hz': [round(float(f[m][0]), 0), round(float(f[m][-1]), 0)]}
            new[i] = med
        if max(abs(new[0] - off[0]), abs(new[1] - off[1])) < 0.02:
            off = new
            break
        off = new
    out = []
    for r in info:
        if r is None:
            out.append({'status': 'NOT_CHECKED', 'apply_db': 0.0,
                        'note': 'no band where this driver carries the pair by 10 dB'})
            continue
        if r['spread_db'] > LEVEL_SPREAD_DB:
            st, ap = 'UNEXPLAINED_MISMATCH', 0.0
        elif abs(r['offset_db']) < LEVEL_SHIFT_DB:
            st, ap = 'OK', 0.0
        else:
            st, ap = 'LEVEL_SHIFT', r['offset_db']
        out.append(dict(r, status=st, apply_db=ap))
    return out


# ---------------------------------------------------------------------------
# Uncorrelated-noise tone against mono-programme tone
# ---------------------------------------------------------------------------
def mono_delta(freqs, mono_db, stereo_db):
    """Shape of (correlated mono - uncorrelated noise), 1/3 octave, anchored at
    300 Hz-3 kHz so a different playback level between the two cancels."""
    f = np.asarray(freqs, dtype=float)
    d = _third(f, mono_db) - _third(f, stereo_db)
    return d - float(np.median(d[_band(f, ANCHOR_HZ)]))


def _third(f, y_db):
    p = _pw(y_db)
    r = 2.0 ** (1.0 / 6.0)
    c = np.concatenate([[0.0], np.cumsum(p)])
    a = np.searchsorted(f, f / r, side='left')
    b = np.searchsorted(f, f * r, side='right')
    return _db((c[b] - c[a]) / np.maximum(b - a, 1))


def tone_scores(freqs, system_db, target_db, delta_mono_db=None, anchor_offset_db=None):
    """RMS target error per band for uncorrelated noise and, with a mono delta,
    for mono programme. When anchor_offset_db is supplied, that fixed 300 Hz-3 kHz
    offset is held constant (preventing median re-anchoring from flattering cuts)."""
    f = np.asarray(freqs, dtype=float)
    t_sm = np.asarray(tunelib.power_smooth_db(f, target_db, lens='resolution'))

    def score(y, fixed_off=None, include_mono_shape=False):
        e = np.asarray(tunelib.power_smooth_db(f, y, lens='resolution')) - t_sm
        off = float(np.median(e[_band(f, ANCHOR_HZ)])) if fixed_off is None else float(fixed_off)
        e = e - off
        rep = {k: round(_rms(e[_band(f, b)]), 2) for k, b in SCORE_BANDS.items()}
        rep['bass_mean_error_db'] = round(float(np.mean(e[_band(f, (30.0, 120.0))])), 2)
        rep['anchor_offset_db'] = round(off, 3)
        if include_mono_shape:
            m30 = float(np.median(e[_band(f, (30.0, 100.0))]))
            rep['mono_bass_median_30_100_db'] = round(m30, 2)
            rep['mono_shape_30_100_db'] = round(_rms(e[_band(f, (30.0, 100.0))] - m30), 2)
            rep['mono_shape_55_110_db'] = round(_rms(e[_band(f, (55.0, 110.0))] - m30), 2)
        return rep

    uncorr = score(np.asarray(system_db, dtype=float), fixed_off=anchor_offset_db)
    out = {'uncorrelated_noise': uncorr}
    if delta_mono_db is None:
        out['mono_programme'] = None
    else:
        # Hold the uncorrelated stereo anchor on mono programme so the real mono
        # bass shift is preserved (delta_mono_db is already anchored at 300-3k Hz).
        out['mono_programme'] = score(
            np.asarray(system_db, dtype=float) + np.asarray(delta_mono_db, dtype=float),
            fixed_off=uncorr['anchor_offset_db'],
            include_mono_shape=True,
        )
    return out


# ---------------------------------------------------------------------------
# Left/right evidence across dates
# ---------------------------------------------------------------------------
def _lr_curve(f, left_db, right_db):
    d = np.asarray(tunelib.power_smooth_db(f, left_db, lens='resolution')) - np.asarray(
        tunelib.power_smooth_db(f, right_db, lens='resolution'))
    return d - float(np.median(d[_band(f, (300.0, 5000.0))]))


def _by_date(f, sessions):
    groups = {}
    for s in sessions:
        if s.get('date'):
            groups.setdefault(s['date'], []).append(_lr_curve(f, s['left_db'], s['right_db']))
    return {k: np.mean(v, axis=0) for k, v in sorted(groups.items())}


def lr_consensus(freqs, sessions, min_db=1.2, band_hz=(90.0, 10000.0)):
    """Left/right errors with one sign and at least min_db on EVERY date.

    sessions: [{'date', 'left_db', 'right_db'}], all referred to one tune. Passes
    from one date are averaged first: three passes in an evening are one session.
    """
    f = np.asarray(freqs, dtype=float)
    by_date = _by_date(f, sessions)
    out = {'dates': list(by_date), 'min_db': min_db,
           'undated_sessions_ignored': sum(1 for s in sessions if not s.get('date'))}
    if len(by_date) < 2:
        return dict(out, status='NEEDS_ANOTHER_DATE', repeatable=[],
                    note='Left/right-only edits need the same error on at least two separate dates.')
    a = np.array(list(by_date.values()))
    ok = (np.abs(np.sign(a).sum(0)) == len(a)) & (np.abs(a).min(0) >= min_db) & _band(f, band_hz)
    rows, i = [], 0
    while i < len(f):
        if not ok[i]:
            i += 1
            continue
        k = i
        while k + 1 < len(f) and ok[k + 1]:
            k += 1
        p = i + int(np.argmax(np.abs(a.mean(0)[i:k + 1])))
        rows.append({'band_hz': [round(float(f[i]), 0), round(float(f[k]), 0)], 'peak_hz': round(float(f[p]), 0),
                     'left_minus_right_db': {d: round(float(c[p]), 1) for d, c in by_date.items()}})
        i = k + 1
    return dict(out, status='OK', repeatable=rows,
                note='A repeatable gap can still be a physical dip on the quiet side. Never boost it; '
                     'cut the loud side only if the system tone allows it.')


def lr_edit_verdict(freqs, sessions, left_change_db, right_change_db):
    """Does the left/right-only part of an edit help on every separate date?"""
    f = np.asarray(freqs, dtype=float)
    diff = np.asarray(left_change_db, dtype=float) - np.asarray(right_change_db, dtype=float)
    # The L-R curves carry no absolute balance (each is centred), so a one-sided
    # trim cannot be judged here: report it apart from the shape.
    trim = float(np.median(diff[_band(f, (300.0, 5000.0))]))
    diff = np.where(_band(f, (80.0, 16000.0)), diff - trim, 0.0)
    broad = {'broadband_balance_change_db': round(trim, 2)} if abs(trim) >= 0.3 else {}
    peak = float(np.max(np.abs(diff)))
    if peak < 0.3:
        return dict(broad, status='CHECK_BALANCE_BY_EAR' if broad else 'NO_SIDE_SPECIFIC_CHANGE')
    by_date = _by_date(f, sessions)
    # Judge every side-specific region on its own: a good edit must not carry a bad one.
    m = np.abs(diff) >= max(0.25, 0.25 * peak)
    regions, i = [], 0
    while i < len(f):
        if not m[i]:
            i += 1
            continue
        k = i
        while k + 1 < len(f) and m[k + 1] and np.sign(diff[k + 1]) == np.sign(diff[i]):
            k += 1
        z = slice(i, k + 1)
        p = i + int(np.argmax(np.abs(diff[z])))
        chg = {d: round(_rms((c + diff)[z]) - _rms(c[z]), 2) for d, c in by_date.items()}
        verdict = ('NEEDS_ANOTHER_DATE' if len(by_date) < 2 else
                   'SUPPORTED' if max(chg.values()) < 0 else 'NOT_REPEATED')
        regions.append({'peak_hz': round(float(f[p]), 0), 'side_specific_db': round(float(diff[p]), 2),
                        'lr_error_change_db': chg, 'verdict': verdict})
        i = k + 1
    vs = {r['verdict'] for r in regions}
    status = 'SUPPORTED' if vs == {'SUPPORTED'} else (
        'NEEDS_ANOTHER_DATE' if len(by_date) < 2 else 'HOLD')
    return dict(broad, status=status, dates=list(by_date), regions=regions)
