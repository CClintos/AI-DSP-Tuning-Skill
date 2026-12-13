#!/usr/bin/env python3
"""Peak power budget per speaker group (`pipeline.py peak-budget`).

How loud each driver group can play cleanly at the seat, against what music
at the listening level needs (average + crest factor), and again after the
EMMA +6 dB step. Every EQ boost spends this budget: +3 dB at a frequency needs
twice the amplifier power there.

Per group the ceiling is the smallest of
  - the amplifier power the channel can actually reach: amp power scaled by
    the tune's digital margin (output trim + the EQ cascade's peak inside the
    passband, read from the .afpx when given) -- a channel trimmed -6 dB never
    sees more than a quarter of its amplifier,
  - the driver's rated power, and
  - an excursion ceiling (SPL at 1 m where the cone reaches Xmax) when given,
converted to SPL at the seat from 1 W / 1 m sensitivity, the seat distance of
each driver in the group (incoherent power sum) and an in-band cabin gain.

Everything here is a PREDICTION from published or estimated specs; it assumes
DSP full scale drives the amplifier to its rated power. A measured compression
check (emma-volume) outranks it.
"""
import json
import math

import numpy as np

DEFAULT_CREST_DB = 15.0
EMMA_STEP_DB = 6.0
GROUP_KEYS = {'name', 'channels', 'sensitivity_db_1w', 'rated_w', 'amp_w', 'distances_m',
              'cabin_gain_db', 'xmax_spl_1m_db', 'box_loss_db', 'digital_margin_db',
              'band_peak_offset_db', 'notes'}


def _range(v):
    if isinstance(v, (int, float)):
        return float(v), float(v)
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return float(min(v)), float(max(v))
    raise ValueError('sensitivity_db_1w must be a number or [low, high]')


def channel_margins(afpx_path, fs=96000.0):
    """{channel: dB the channel's output can reach at 0 dBFS input}: output
    trim plus the PEQ cascade's peak inside the channel's passband. Routing
    matrix gains are not included (the report says so)."""
    import afpx
    import tunelib
    xml = afpx.decode(afpx_path)
    levels = afpx.read_output_levels(xml)
    out = {}
    for ch in afpx.channels(xml):
        i = ch['index']
        if i not in levels:
            continue
        lo = ch.get('hp_hz') or 20.0
        hi = ch.get('lp_hz') or 20000.0
        f = np.geomspace(max(10.0, lo), min(20000.0, hi), 400)
        bands = [(float(F), float(Q), float(G)) for F, Q, G in (ch.get('peqs') or [])]
        peak = float(np.max(tunelib.cascade_db(f, bands, fs=fs))) if bands else 0.0
        out[i] = round(levels[i]['db'] + max(peak, 0.0), 2)
    return out


def group_ceiling(g, margin_db):
    """(low, high) clean peak SPL at the seat, the limiting factor, power used (W)."""
    lo_s, hi_s = _range(g['sensitivity_db_1w'])
    amp_w = float(g['amp_w'])
    used_w = min(float(g['rated_w']), amp_w * 10 ** (min(margin_db, 0.0) / 10.0))
    limit = 'rated power' if used_w >= float(g['rated_w']) - 1e-9 else 'amplifier at the tune\'s digital margin'
    dists = [float(d) for d in g['distances_m']]
    res = []
    for s in (lo_s, hi_s):
        per = [s + 10 * math.log10(used_w) - 20 * math.log10(d) for d in dists]
        tot = 10 * math.log10(sum(10 ** (x / 10.0) for x in per))
        tot += float(g.get('cabin_gain_db', 0.0)) - float(g.get('box_loss_db', 0.0))
        res.append(tot)
    lim = limit
    if g.get('xmax_spl_1m_db') is not None:
        xm = [float(g['xmax_spl_1m_db']) - 20 * math.log10(d) for d in dists]
        xm_tot = 10 * math.log10(sum(10 ** (x / 10.0) for x in xm)) + float(g.get('cabin_gain_db', 0.0))
        if xm_tot < max(res):
            lim = 'excursion (Xmax)'
        res = [min(r, xm_tot) for r in res]
    return min(res), max(res), lim, used_w


def peak_budget(spec, margins=None, listening_db=85.0, crest_db=DEFAULT_CREST_DB,
                step_db=EMMA_STEP_DB):
    groups = spec.get('groups') if isinstance(spec, dict) else None
    if not groups:
        raise ValueError('drivers file needs "groups": [{name, channels, sensitivity_db_1w, '
                         'rated_w, amp_w, distances_m, ...}]')
    need = listening_db + crest_db
    rows, notes = [], []
    for g in groups:
        unknown = set(g) - GROUP_KEYS
        if unknown:
            raise ValueError('group %r has unknown field(s): %s' % (g.get('name'), sorted(unknown)))
        for key in ('name', 'sensitivity_db_1w', 'rated_w', 'amp_w', 'distances_m'):
            if key not in g:
                raise ValueError('group %r needs %r' % (g.get('name'), key))
        if 'digital_margin_db' in g:
            margin, source = float(g['digital_margin_db']), 'drivers file'
        elif margins and g.get('channels'):
            margin = max(margins.get(int(c), 0.0) for c in g['channels'])
            source = 'tune (trim + EQ peak)'
        else:
            margin, source = 0.0, 'assumed 0 dB (no tune given)'
        lo, hi, lim, used = group_ceiling(g, margin)
        # A group that plays only part of the spectrum meets band peaks, which
        # sit below the broadband peak (e.g. -6 dB for a tweeter band).
        g_need = need + float(g.get('band_peak_offset_db', 0.0))
        short = g_need + step_db - lo
        rows.append({'group': g['name'], 'channels': g.get('channels'),
                     'digital_margin_db': round(margin, 2), 'margin_source': source,
                     'power_used_w': round(used, 1), 'rated_w': g['rated_w'],
                     'ceiling_at_seat_db': [round(lo, 1), round(hi, 1)], 'limited_by': lim,
                     'peaks_needed_db': round(g_need, 1),
                     'margin_vs_peaks_db': [round(lo - g_need, 1), round(hi - g_need, 1)],
                     'margin_vs_emma_step_db': [round(lo - g_need - step_db, 1),
                                                round(hi - g_need - step_db, 1)],
                     'verdict': ('ok' if lo >= g_need + step_db else
                                 'ok at the listening level, short after the EMMA step'
                                 if lo >= g_need else 'short at the listening level')})
        if short > 0 and lim != 'rated power':
            rows[-1]['advice'] = ('do not boost this group; if it must be louder relative to the rest, '
                                  'cut the other groups instead')
    notes.append('predicted from published or estimated specs, assuming DSP full scale drives each '
                 'amplifier to its rated power; a measured emma-volume step outranks this')
    notes.append('a group covering only part of the spectrum meets band peaks below the broadband '
                 'peak: set band_peak_offset_db (negative) for it, or read its margin as conservative')
    if margins is not None:
        notes.append('digital margin from the tune excludes routing-matrix gains')
    return {'meta': {'listening_db': listening_db, 'crest_db': crest_db, 'peaks_needed_db': need,
                     'emma_step_db': step_db},
            'groups': rows, 'notes': notes}


def _selftest():
    spec = {'groups': [
        {'name': 'mids', 'channels': [2, 3], 'sensitivity_db_1w': [81, 83], 'rated_w': 90,
         'amp_w': 120, 'distances_m': [0.87, 1.35], 'digital_margin_db': -5.6},
        {'name': 'sub', 'channels': [6, 7], 'sensitivity_db_1w': 86.5, 'rated_w': 600, 'amp_w': 600,
         'distances_m': [1.7], 'cabin_gain_db': 12, 'box_loss_db': 5.5, 'xmax_spl_1m_db': 99,
         'digital_margin_db': 0}]}
    rep = peak_budget(spec)
    mids, sub = rep['groups']
    assert abs(mids['power_used_w'] - 120 * 10 ** (-0.56)) < 0.2, mids
    assert 98.0 < mids['ceiling_at_seat_db'][0] < 100.0, mids
    assert sub['limited_by'] == 'excursion (Xmax)', sub
    assert abs(sub['ceiling_at_seat_db'][0] - (99 - 20 * math.log10(1.7) + 12)) < 0.1, sub
    assert mids['verdict'] == 'ok at the listening level, short after the EMMA step' or \
        mids['verdict'] == 'short at the listening level', mids
    try:
        peak_budget({'groups': [{'name': 'x'}]})
    except ValueError:
        pass
    else:
        raise AssertionError('incomplete group accepted')
    print('budget selftest: ok')


def routing_model(path, xml, fs):
    """Coherent worst-case input bound, output trim and enabled EQ.
    Route coefficients must be supplied explicitly by the operator.
    """
    import afpx
    import tunelib
    with open(path, encoding='utf-8-sig') as fh:
        routes = json.load(fh)
    if not isinstance(routes, dict) or not routes or not fs or not np.isfinite(fs) or fs<=40000:
        raise ValueError('need a confirmed DSP rate above 40 kHz and nonempty routing map')
    channels = afpx.channels(xml)
    levels = afpx.read_output_levels(xml)
    f = np.geomspace(20,20000,2048)
    fixed = {}
    for key,weights in routes.items():
        if not key.isdecimal() or str(int(key))!=key or int(key) not in levels:
            raise ValueError('routing requires output channel indices with decoded trims')
        i = int(key)
        if (not isinstance(weights,list) or not weights or
            any(type(w) not in (int,float) or not math.isfinite(w) for w in weights)
            or not 0<sum(map(abs,weights))<math.inf or not math.isfinite(levels[i]['db'])):
            raise ValueError('use finite signed linear gains, one per active input, on a non-muted channel')
        route = 20*math.log10(sum(map(abs,weights)))
        base = np.full_like(f,route+levels[i]['db'])
        for kind,hz,q,gain in channels[i]['shelves']:
            func = tunelib.high_shelf_db if kind=='high_shelf' else tunelib.low_shelf_db
            base += func(f,hz,q,gain,fs)
        fixed[i] = route,base

    def report(banks=None):
        result = {}
        for i,(route,base) in fixed.items():
            bells = (banks or {}).get(i,channels[i]['peqs'])
            peak = float(np.max(base+tunelib.cascade_db(f,bells,fs)))
            if not math.isfinite(peak):
                raise ValueError('invalid routing or EQ transfer')
            result[i] = dict(coherent_input_dbfs=route, output_peak_dbfs=peak,
                             output_reserve_db=-peak,possible_overload=peak>1e-6)
        return result
    return report


if __name__ == '__main__':
    _selftest()
