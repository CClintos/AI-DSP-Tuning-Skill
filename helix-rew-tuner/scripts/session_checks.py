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

import loudness
import measure
import tunelib

# A repeat MMM pass of an unchanged system moves broadband level by well under
# 1 dB; a volume knob step is usually 2 dB or more.
LEVEL_SHIFT_DB = 2.5
LEVEL_SPREAD_DB = 2.5
ANCHOR_HZ = (300.0, 3000.0)
SCORE_BANDS = {'all_30_16000': (30.0, 16000.0), 'bass_30_120': (30.0, 120.0),
               'low_mid_120_300': (120.0, 300.0), 'mid_300_3000': (300.0, 3000.0)}
# Smallest score change (dB) worth acting on, from ONE pass per tune. Typical single-pass
# repeatability, not a measurement of the car in hand: pass resolution_db when it is known.
SCORE_RESOLUTION_DB = {'all_30_16000': 0.15, 'bass_30_120': 0.35, 'low_mid_120_300': 0.20, 'mid_300_3000': 0.15}
# Neighbouring left/right edits with one sign read as one region, and a single figure for all of it can
# hide a stretch that gets worse. So a longer region is also judged this much at a time.
PART_OCTAVES = 0.5
# A left/right change (dB) smaller than this is not treated as an edit. A small edit beside a big one
# must also stand this far clear of the big one's skirt, or the two cannot be told apart.
MIN_EDIT_DB = 0.3
MIN_RISE_DB = 0.2


def _pw(db):
    return 10.0 ** (np.asarray(db, dtype=float) / 10.0)


def _db(p):
    return 10.0 * np.log10(np.maximum(np.asarray(p, dtype=float), 1e-30))


def _band(f, lo_hi):
    return (f >= lo_hi[0]) & (f <= lo_hi[1])


def _rms(x):
    return float(np.sqrt(np.mean(np.square(x))))


def capture_date(path):
    """ISO date from the '* Dated:' header of a REW text export, or of one mdat.py wrote; else None."""
    with open(path, 'rb') as raw:
        utf16 = raw.read(2) in (b'\xff\xfe', b'\xfe\xff')
    with open(path, 'r', encoding='utf-16' if utf16 else 'utf-8', errors='ignore') as fh:
        for i, line in enumerate(fh):
            m = re.match(r'\*\s*Dated:\s*([A-Za-z]{3})\w*\s+(\d{1,2}),\s+(\d{4})', line)
            if m:
                try:
                    return datetime.strptime(' '.join(m.groups()), '%b %d %Y').date().isoformat()
                except ValueError:
                    return None
            m = re.match(r'\*\s*Dated:\s*(.+)', line)
            iso = measure.parse_rew_date(m.group(1)) if m else None
            if iso:
                return iso[:10]
            if i > 40:
                break
    return None


# ---------------------------------------------------------------------------
# Volume change between solos and combined captures
# ---------------------------------------------------------------------------
def solo_level_offsets(freqs, a_db, b_db, norm_db, inv_db=None, ambient_db=None, passband=None):
    """Level offset (dB to ADD) of solos A and B against their own A+B capture.

    Only bins where one driver carries the pair by 10 dB are used, so the unknown
    crossover phase cannot bias the answer: there A+B equals the driver alone.
    A volume change is one constant, so an offset that varies over frequency is
    reported as unexplained and must not be corrected.

    passband: (mask_a, mask_b), the bins where the loaded tune passes each driver, or
    None for a driver that is not known. Outside it a solo can be nothing but cabin noise.
    """
    f = np.asarray(freqs, dtype=float)
    solo = [np.asarray(tunelib.power_smooth_db(f, a_db)), np.asarray(tunelib.power_smooth_db(f, b_db))]
    pair_raw = _db((_pw(norm_db) + _pw(inv_db)) / 2.0) if inv_db is not None else np.asarray(norm_db, dtype=float)
    pair = np.asarray(tunelib.power_smooth_db(f, pair_raw))
    usable = [np.ones(len(f), dtype=bool) for _ in solo]
    if ambient_db is not None:
        amb = np.asarray(tunelib.power_smooth_db(f, ambient_db))
        usable = [(s - amb >= 10.0) & (pair - amb >= 10.0) for s in solo]
    for i, mask in enumerate(passband or ()):
        if mask is not None:
            usable[i] = usable[i] & np.asarray(mask, dtype=bool)
    off = [0.0, 0.0]
    info = [None, None]
    for _ in range(4):
        new = list(off)
        for i in (0, 1):
            own, other = solo[i] + off[i], solo[1 - i] + off[1 - i]
            m = usable[i] & (own - other >= 10.0) & (own >= np.max(own[usable[i]], initial=-np.inf) - 25.0)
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


def level_matched_tone(freqs, base_db, cand_db, target_db, delta_mono_db, anchor_offset_db, min_db=None,
                       resolution_db=None):
    """The candidate again with the volume knob set so it is as loud as the baseline.

    A tune that is only quieter or louder is not a worse tune. When the plain and
    the level-matched score disagree on better or worse, the difference is mostly
    level, and the tone verdict must wait for a level-matched listen or capture.

    tone_change compares each band at matched level. A change inside resolution_db is a tie.
    The target is set as loud as the baseline too. Against a target held at the baseline's
    midrange, a tune that takes out too much treble or bass reads as too loud in the mids."""
    floors = dict(SCORE_RESOLUTION_DB, **(resolution_db or {}))
    min_db = floors['all_30_16000'] if min_db is None else min_db
    f = np.asarray(freqs, dtype=float)
    base, cand = np.asarray(base_db, dtype=float), np.asarray(cand_db, dtype=float)
    louder = loudness.equal_loudness_change_db(f, base, cand)
    aim = np.asarray(target_db, dtype=float) + anchor_offset_db
    level_anchor = anchor_offset_db + loudness.equal_loudness_change_db(f, aim, base)

    def total(y, anchor=anchor_offset_db):
        return tone_scores(f, y, target_db, delta_mono_db, anchor_offset_db=anchor)
    matched, ref = total(cand - louder, level_anchor), total(base, level_anchor)

    def move(scores, ref):
        d = scores['uncorrelated_noise']['all_30_16000'] - ref['uncorrelated_noise']['all_30_16000']
        return 0 if round(abs(d), 2) < min_db else (1 if d > 0 else -1)
    a, b = move(total(cand), total(base)), move(matched, ref)
    out = {'louder_than_baseline_db': round(louder, 2), 'tone_level_matched': matched,
           'baseline_level_matched': ref,
           'tone_verdict': {-1: 'better', 0: 'no clear change', 1: 'worse'}[b]}
    if abs(louder) >= 11.9:      # the loudness match stops at 12 dB
        out['tone_verdict'] = 'not judged'
        out['level_note'] = ('The candidate is 12 dB or more louder or quieter than the baseline, too far apart to '
                             'match by volume. Check that it is the right file before comparing tone.')
    elif a != b:
        out['level_note'] = ('The plain and level-matched scores disagree, so part of the difference is only volume. '
                             'Use the level-matched score to compare tone.')
    bands, seen, unread = {}, set(), []
    for kind in ('uncorrelated_noise', 'mono_programme'):
        if not matched.get(kind) or not ref.get(kind):
            continue
        bands[kind] = {}
        for k in SCORE_BANDS:
            d = round(matched[kind][k] - ref[kind][k], 2)
            if not np.isfinite(d):      # no data in this band: never a better or a worse
                unread.append(k)
                bands[kind][k] = {'change_db': None, 'resolution_db': floors[k], 'verdict': 'not_checked'}
                continue
            v = 'tie' if abs(d) < floors[k] else ('worse' if d > 0 else 'better')
            seen.add(v)
            bands[kind][k] = {'change_db': d, 'resolution_db': floors[k], 'verdict': v}
    verdict = ('mixed' if {'better', 'worse'} <= seen else
               'better' if 'better' in seen else 'worse' if 'worse' in seen else
               'tie' if seen else 'not_checked')
    # One overall verdict. A better band is not a better tune while the whole range is inside repeatability.
    whole = {b['all_30_16000']['verdict'] for b in bands.values()}
    only_bands = verdict == 'better' and 'better' not in whole and 'tie' in whole
    too_far = out['tone_verdict'] == 'not judged'
    verdict = 'not_checked' if too_far else 'tie' if only_bands else verdict
    out['tone_verdict'] = {'tie': 'no clear change', 'not_checked': 'not judged'}.get(verdict, verdict)
    typical = [k for k in SCORE_BANDS if k not in (resolution_db or {})]
    lost = [k for k in SCORE_BANDS if k != 'all_30_16000' and any(b[k]['verdict'] == 'worse' for b in bands.values())]
    lost = ' and '.join('%.0f-%.0f Hz' % SCORE_BANDS[k] for k in lost)
    out['tone_change'] = dict(
        bands, verdict=verdict,
        resolution_source=('supplied by the caller' if not typical else
                           'typical single-pass repeatability, not measured in this car'
                           + (f" ({', '.join(typical)}); the rest supplied by the caller" if resolution_db else '')),
        note={'tie': ('Tie overall: some bands look better, but the change over the whole range is smaller than two '
                      'captures of one tune can differ. Keep the current tune.' if only_bands else
                      'Tie: every change is smaller than captures repeat. Keep the current tune.'),
              'better': 'Better in at least one band and worse in none. This is a prediction: re-measure to confirm.',
              'worse': 'Worse in at least one band and better in none. Keep the current tune, unless a level-matched listen prefers this one.',
              'mixed': (f'Closer to the target over the whole range, but {lost} gets worse. Fix that as well, or choose by a '
                        'level-matched listen.' if whole == {'better'} else
                        'Some bands get better and some get worse. Keep the current tune unless a level-matched listen prefers this one.'),
              'not_checked': ('Not judged: the two tunes are too far apart in level. Check the file first.' if too_far
                              else 'Not checked: no band has data.')}[verdict]
        + (f" Not checked, no data: {', '.join(dict.fromkeys(unread))}." if unread and seen else ''))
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


def _lr_error_change(by_date, diff, z):
    """Change in rms left/right error over bins z, per date. Below 0 is better."""
    return {d: round(_rms(c[z] + diff[z]) - _rms(c[z]), 2) for d, c in by_date.items()}


def _worst_part(f, by_date, diff, i, k):
    """(bins, change per date) of the PART_OCTAVES stretch inside bins i..k that the edit hurts
    most on any one date. None when the region is no longer than that, or nothing is dated."""
    worst = None
    end = f[k + 1] if k + 1 < len(f) else f[k]      # so that the last stretch reaches bin k, often the worst one
    for a in range(i, k + 1):
        top = f[a] * 2.0 ** PART_OCTAVES
        if top >= end or not by_date:
            break
        z = slice(a, int(np.searchsorted(f, top, side='right')))
        chg = _lr_error_change(by_date, diff, z)
        if worst is None or max(chg.values()) > max(worst[1].values()):
            worst = z, chg
    return worst


def _runs(d, m):
    """(first, last) bin of every run of True in m where d keeps one sign."""
    runs, i = [], 0
    while i < len(d):
        if not m[i]:
            i += 1
            continue
        k = i
        while k + 1 < len(d) and m[k + 1] and np.sign(d[k + 1]) == np.sign(d[i]):
            k += 1
        runs.append((i, k))
        i = k + 1
    return runs


def _small_edits(d, taken, band):
    """(first, last) bin of each separate small edit outside the bins already taken.

    d is the left/right change. Beside a big edit, a small one is a peak of its own; the skirts of
    the big one only fall away. So a peak counts when it is MIN_EDIT_DB from the level the curve mostly
    rests at, which is where nothing was changed, and MIN_RISE_DB above both its sides. A small shelf
    has no peak but levels off at an end of the band, so the ends count as peaks too."""
    lo, hi = np.flatnonzero(band)[[0, -1]]
    rest = d[lo:hi + 1]
    rest = float(rest[np.argmax([np.sum(np.abs(rest - v) < 0.1) for v in rest])])
    out = []
    for x, away in ((d, d - rest), (-d, rest - d)):
        for p in range(lo, hi + 1):
            if (taken[p] or min(x[p], away[p]) < MIN_EDIT_DB
                    or (p > lo and x[p] <= x[p - 1]) or (p < hi and x[p] < x[p + 1])):
                continue
            a, b = p, p     # as far as this is the highest point
            while a > lo and x[a - 1] <= x[p]:
                a -= 1
            while b < hi and x[b + 1] < x[p]:
                b += 1
            foot = [a + int(np.argmin(x[a:p + 1])), p + int(np.argmin(x[p:b + 1]))]
            sides = [x[j] for j, at_end in zip(foot, (p == lo, p == hi)) if not at_end]
            if x[p] - max(sides) < MIN_RISE_DB:
                continue
            keep = max(0.25, 0.25 * x[p])
            i, k = p, p
            while i > foot[0] and not taken[i - 1] and x[i - 1] >= keep:
                i -= 1
            while k < foot[1] and not taken[k + 1] and x[k + 1] >= keep:
                k += 1
            out.append((i, k))
    return out


def lr_edit_verdict(freqs, sessions, left_change_db, right_change_db, min_gain_db=0.3, linked=None,
                    max_part_loss_db=0.5):
    """Does the left/right-only part of an edit help on every separate date?

    It must help by min_gain_db on each date: a smaller gain is within what a repeat
    capture moves by itself, and often turns into a loss on the next date.

    No half octave inside a region may get worse by more than max_part_loss_db on any
    date, or a bad edit could hide behind the good one next to it. The margin is there
    because the skirts of one ordinary bell always over-correct a little.

    A small edit is judged by the same rule as a big one, wherever it sits: an edit that
    would not pass alone must not pass because a bigger one elsewhere does. One lost in a
    big edit's skirt (see MIN_RISE_DB) is still not judged.

    linked: True where the tune changes every left/right driver pair equally. The two
    sides can still move by different amounts there, because the car splits the work
    between the drivers differently, but that is not a left/right-only edit."""
    f = np.asarray(freqs, dtype=float)
    diff = np.asarray(left_change_db, dtype=float) - np.asarray(right_change_db, dtype=float)
    shared = {}
    if linked is not None:
        gap = float(np.max(np.abs(np.where(linked & _band(f, (80.0, 16000.0)), diff, 0.0))))
        if gap >= 0.3:
            shared = {'linked_edit_note': f'The same edit on both sides moves left and right apart by up to {gap:.1f} dB. '
                                          'It is not a left/right-only edit. Check the image by ear.'}
        diff = np.where(linked, 0.0, diff)
    # The L-R curves carry no absolute balance (each is centred), so a one-sided
    # trim cannot be judged here: report it apart from the shape.
    trim = float(np.median(diff[_band(f, (300.0, 5000.0))]))
    diff = np.where(_band(f, (80.0, 16000.0)), diff - trim, 0.0)
    broad = {'broadband_balance_change_db': round(trim, 2)} if abs(trim) >= 0.3 else {}
    broad.update(shared)
    peak = float(np.max(np.abs(diff)))
    if peak < MIN_EDIT_DB:
        return dict(broad, status='CHECK_BALANCE_BY_EAR' if abs(trim) >= 0.3 else 'NO_SIDE_SPECIFIC_CHANGE')
    by_date = _by_date(f, sessions)
    # Judge every side-specific region on its own: a good edit must not carry a bad one.
    m = np.abs(diff) >= max(0.25, 0.25 * peak)
    regions = []
    for i, k in sorted(_runs(diff, m) + _small_edits(diff, m, _band(f, (80.0, 16000.0)))):
        z = slice(i, k + 1)
        p = i + int(np.argmax(np.abs(diff[z])))
        chg = _lr_error_change(by_date, diff, z)
        part = _worst_part(f, by_date, diff, i, k)
        hurt = part is not None and max(part[1].values()) > max_part_loss_db
        verdict = ('NEEDS_ANOTHER_DATE' if len(by_date) < 2 else
                   'NOT_REPEATED' if max(chg.values()) >= 0 else
                   'PART_WORSE' if hurt else
                   'SUPPORTED' if max(chg.values()) <= -min_gain_db else 'TOO_SMALL')
        regions.append({'peak_hz': round(float(f[p]), 0), 'side_specific_db': round(float(diff[p]), 2),
                        'lr_error_change_db': chg, 'verdict': verdict})
        if hurt:
            regions[-1]['worst_part'] = {
                'band_hz': [round(float(f[part[0]][0]), 0), round(float(f[part[0]][-1]), 0)],
                'lr_error_change_db': part[1]}
    vs = {r['verdict'] for r in regions}
    status = 'SUPPORTED' if vs == {'SUPPORTED'} else (
        'NEEDS_ANOTHER_DATE' if len(by_date) < 2 else 'HOLD')
    notes = []
    if any('worst_part' in r for r in regions):
        notes.append(f'worst_part: the left/right match gets more than {max_part_loss_db:g} dB worse there on at least one '
                     'date, even if the region as a whole improves. Drop, soften or narrow the filter that acts there, '
                     'then score the tune again. Another date will not clear it.')
    if 'TOO_SMALL' in vs:
        notes.append(f'TOO_SMALL: the edit helps on every date, but by less than {min_gain_db:g} dB on at least one. '
                     'Captures vary by about that much. Hold the edit and keep the current tune there.')
    note = {'note': ' '.join(notes)} if notes else {}
    return dict(broad, status=status, dates=list(by_date), regions=regions, **note)
