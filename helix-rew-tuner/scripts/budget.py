#!/usr/bin/env python3
"""Peak power budget per speaker group (`pipeline.py peak-budget`).

How loud each driver group can play cleanly at the seat, against what music
at the listening level needs (average + crest factor), and again after the
EMMA +6 dB step. Every EQ boost spends this budget: +3 dB at a frequency needs
twice the amplifier power there.

Per group the ceiling is the smallest of
  - the amplifier power the channel can actually reach: amp power scaled by
    the tune's digital margin (output trim + the highest point of EQ, shelves
    and crossovers together inside the passband, read from the .afpx when given) -- a channel trimmed -6 dB never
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
              'band_peak_offset_db', 'notes', 'excursion'}


def _range(v):
    if isinstance(v, (int, float)):
        return float(v), float(v)
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return float(min(v)), float(max(v))
    raise ValueError('sensitivity_db_1w must be a number or [low, high]')


def _graphic_bells(ch):
    """Un-bypassed graphic-EQ bands: whether they play is not proven."""
    return [(b['F'], b['Q'], b['G']) for b in ch.get('graphic_bands') or [] if not b['bypassed']]


def channel_margins(afpx_path, fs=96000.0, notes=None):
    """{channel: dB the channel's output can reach at 0 dBFS input}: output
    trim plus the highest point of PEQ, shelves and crossovers together inside
    the channel's passband; cuts count, bypassed filters do not. Routing
    matrix gains are not included (the report says so). What could not be
    modelled is appended to `notes`."""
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
        curve = np.zeros_like(f)
        for s in ch['slots']:
            if s['bypassed'] or not s['G']:
                continue
            if s['type_code'] == '17':
                curve += tunelib.cascade_db(f, [(s['F'], s['Q'], s['G'])], fs=fs)
            elif s['type_code'] in ('3', '4'):
                shelf = tunelib.low_shelf_db if s['type_code'] == '3' else tunelib.high_shelf_db
                curve += shelf(f, s['F'], s['Q'], s['G'], fs=fs)
        for kind, idx in (('hp', '31'), ('lp', '30')):
            hz = ch.get(kind + '_hz')
            if not hz:
                continue
            if ch[kind + '_char_idx'] == idx and ch[kind + '_slope_db_oct'] == 24 and hz < fs / 2:
                H = tunelib.crossover_H(f, kind, 'LR', 24, hz, fs)
                curve += 20 * np.log10(np.maximum(np.abs(H), 1e-12))
            elif notes is not None:
                notes.append('ch%d %s crossover type is not one this tool can model: its loss is not '
                             'counted, so the real margin may be lower' % (i, kind.upper()))
        peak = float(np.max(curve))
        graphic = _graphic_bells(ch)
        if graphic:
            # not proven to play: use whichever answer promises less power
            peak = min(peak, float(np.max(curve + tunelib.cascade_db(f, graphic, fs=fs))))
            if notes is not None:
                notes.append('ch%d stores %d graphic-EQ bands that may or may not play: the lower margin '
                             'is used. Check the EQ page in PC-Tool' % (i, len(graphic)))
        out[i] = round(levels[i]['db'] + peak, 2)
    return out


def group_ceiling(g, margin_db):
    """(low, high) clean peak SPL at the seat, the limiting factor, power used (W).
    margin_db: one number, or one per distance; the power returned is then the lowest."""
    lo_s, hi_s = _range(g['sensitivity_db_1w'])
    amp_w = float(g['amp_w'])
    dists = [float(d) for d in g['distances_m']]
    each = list(margin_db) if isinstance(margin_db, (list, tuple)) else [margin_db] * len(dists)
    watts = [min(float(g['rated_w']), amp_w * 10 ** (min(m, 0.0) / 10.0)) for m in each]
    used_w = min(watts)
    limit = 'rated power' if used_w >= float(g['rated_w']) - 1e-9 else 'amplifier at the tune\'s digital margin'
    res = []
    for s in (lo_s, hi_s):
        per = [s + 10 * math.log10(w) - 20 * math.log10(d) for w, d in zip(watts, dists)]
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
        each = None
        if 'digital_margin_db' in g:
            margin, source = float(g['digital_margin_db']), 'drivers file'
        elif margins is not None and g.get('channels'):
            missing = [c for c in g['channels'] if int(c) not in margins]
            if missing:
                raise ValueError('group %r lists channel(s) %s, which have no output level in this tune '
                                 '(channels with one: %s). Fix "channels" in the drivers file'
                                 % (g['name'], missing, sorted(margins)))
            silent = [c for c in g['channels'] if not math.isfinite(margins[int(c)])]
            if silent:
                raise ValueError('group %r: channel(s) %s are turned right down in this tune, so they '
                                 'cannot play. Turn them up in PC-Tool, or take them out of the group'
                                 % (g['name'], silent))
            each = [margins[int(c)] for c in g['channels']]
            margin, source = min(each), 'tune (trim + EQ, shelf and crossover peak)'
        else:
            margin = 0.0
            source = 'assumed 0 dB (%s)' % ('no tune given' if margins is None else 'no channels listed')
        # one channel per driver: each driver gets its own margin; otherwise the lowest
        lo, hi, lim, used = group_ceiling(
            g, each if each and len(each) == len(g['distances_m']) else margin)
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
        if each and len(set(each)) > 1:
            rows[-1]['digital_margin_by_channel_db'] = each
        if 'excursion' in g:
            rows[-1]['excursion'] = excursion_advice(g['excursion'])
            d = 1/np.asarray(g['distances_m'],float)
            rows[-1]['coherent_bass_upper_bonus_db'] = round(
                float(20*np.log10(d.sum()/np.linalg.norm(d))),3)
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


def excursion_advice(spec):
    """Half-space piston estimate at 1 m. No inferred box, impedance or cabin."""
    import tunelib
    required = {'sd_cm2','xmax_mm','fs_hz','hpf_hz','slope_db_oct','family','dsp_rate_hz'}
    if not isinstance(spec,dict) or set(spec)!=required:
        raise ValueError('excursion requires '+', '.join(sorted(required)))
    for k in required-{'family'}:
        if type(spec[k]) not in (float,int) or not np.isfinite(spec[k]) or spec[k]<=0:
            raise ValueError('expected positive excursion field '+k)
    fs,hp,slope = spec['dsp_rate_hz'],spec['hpf_hz'],spec['slope_db_oct']
    if not 40000<fs<=384000 or not 15<=hp<=200 or slope not in (6,12,18,24,30,36,42,48):
        raise ValueError('invalid bass HPF, slope or DSP rate')
    f = np.array([20.,25.,31.5,40.,50.,63.,80.,100.,125.,160.,200.])
    # p_rms = rho * omega^2 * displacement volume / (2 pi r sqrt(2)).
    volume = spec['sd_cm2']*1e-4*spec['xmax_mm']*.001
    limit = 20*np.log10(1.2*2*np.pi*f**2*volume/(np.sqrt(2)*20e-6))
    def demand(hz,db):
        return np.abs(tunelib.crossover_H(f,'hp',spec['family'],db,hz,fs))/f**2
    base = demand(hp,slope)
    variants = [(hp+10,slope),(hp+15,slope)]
    if slope<24:
        variants.append((hp,24))
    return dict(hz=f.tolist(),xmax_spl_1m_db=limit.round(2).tolist(),
                hpf_check=tunelib.hpf_excursion_risk(hp,slope,spec['fs_hz']),
                alternatives=[dict(hpf_hz=hz,slope_db_oct=db,
                    peak_demand_change_db=round(float(20*np.log10(demand(hz,db).max()/base.max())),2))
                    for hz,db in variants],
                note='Advisory half-space piston estimate per driver at one metre. '
                     'Relative demand assumes flat unfiltered pressure. No extra gain authorised. '
                     'Coherent bonus assumes equal phase below 200 Hz and is excluded from margins.')


def transient_screen(ch,bells,gain_db,fs):
    """Periodic stress stimuli through the complex transfer, including phase."""
    import tunelib as t
    import afpx
    def unknown(reason):
        return dict(transient_status='unknown',transient_peak_dbfs=None,reason=reason)
    if not 40000<fs<=384000 or not np.isfinite(gain_db):
        raise ValueError('invalid DSP rate or gain')
    sections = set()
    for slot in ch['slots']:
        code = slot['type_code']
        if code in afpx.CROSSOVER_TYPES:
            kind = afpx.TYPE[code]
            if kind in sections or slot['G'] is None or (code=='9' and slot['G'] and not slot['bypassed']):
                return unknown('ambiguous crossover sections or unsupported filter family')
            sections.add(kind)
            continue
        if code=='1' and slot['G'] and not slot['bypassed']:
            return unknown('graphic-EQ bands hold gain: check in PC-Tool whether they play')
        if code not in ('1','3','4','17','19','20'):
            return unknown('unmodelled filter type')
        if slot['bypassed'] and code!='1':
            return unknown('confirm bypassed bank and candidate mapping')
    n = 1<<int(np.ceil(np.log2(.25*fs)))
    f = np.fft.rfftfreq(n,1/fs)
    h = np.ones(len(f),complex)
    for k,idx in [('hp','31'),('lp','30')]:
        hz = ch[k+'_hz']
        if hz is not None:
            if ch[k+'_char_idx']!=idx or ch[k+'_slope_db_oct']!=24:
                return unknown('unsupported crossover characteristic')
            h *= t.crossover_H(f,k,'LR',24,hz,fs)
    if ch.get('phase_deg')!=0:
        return unknown('verify channel Phase transfer first')
    for kind,hz,q,g in ch['shelves']:
        h *= t.shelf_H(f,kind.split('_')[0],hz,q,g,fs)
    for hz,q,g in bells:
        h *= t.peaking_H(f,hz,q,g,fs)
    for slot in ch['slots']:
        code = slot['type_code']
        if code in ('19','20'):
            if not slot['F'] or not 0<slot['F']<fs/2 or (code=='20' and not (slot['Q'] or 0)>0):
                return unknown('invalid all-pass parameters')
            h *= t.allpass_H(f,slot['F'],slot['Q'],1 if code=='19' else 2,fs)
    if not np.isfinite(h).all():
        raise ValueError('invalid transient transfer')
    time = np.arange(n)/fs
    rng = np.random.default_rng(802)
    # Band limit and normalise each source to 0 dBFS sample peak.
    x = np.stack([np.sign(np.sin(2*np.pi*8*np.arange(n)/n)),
                  np.eye(1,n)[0],np.sin(2*np.pi*(58*time-1.8*np.exp(-50*time)))*np.exp(-26*time),
                  rng.normal(size=n)*np.exp(-80*time),
                  sum(np.sin(2*np.pi*hz*time) for hz in (173,346,690,1381,2753))])
    spectra = np.fft.rfft(x)
    spectra[:,f>18000] = 0
    spectra /= np.max(np.abs(np.fft.irfft(spectra)),axis=1)[:,None]
    z = spectra*h
    peaks = np.max(abs(np.fft.irfft(z)),axis=1)
    true = np.max(abs(np.fft.irfft(z,n=4*n)*4),axis=1)
    db = gain_db+20*np.log10(max(true))
    return dict(transient_status='simulated',transient_peak_dbfs=float(db),
                sample_peak_dbfs=float(gain_db+20*np.log10(max(peaks))),
                full_chain_sine_peak_dbfs=float(gain_db+20*np.log10(max(abs(h)))),
                stimulus=['square','impulse','kick','snare','multitone'][int(np.argmax(true))],
                attenuation_for_test_db=max(0.,float(db)),
                scope='Periodic sample-normalised tests, 4x peak estimate, coherent route bound. '
                      'No guarantee for programme peaks, internal stages or dynamic processing.')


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

    from functools import lru_cache
    @lru_cache(maxsize=128)
    def screen(i,bank):
        return transient_screen(channels[i],bank,fixed[i][0]+levels[i]['db'],fs)

    def report(banks=None):
        result = {}
        for i,(route,base) in fixed.items():
            bells = (banks or {}).get(i,channels[i]['peqs'])
            total = base+tunelib.cascade_db(f,bells,fs)
            peak = float(np.max(total))
            graphic = _graphic_bells(channels[i])
            if graphic:  # not proven to play: keep the higher, safer peak
                peak = max(peak,float(np.max(total+tunelib.cascade_db(f,graphic,fs))))
            if not math.isfinite(peak):
                raise ValueError('invalid routing or EQ transfer')
            transient = screen(i,tuple(map(tuple,bells)))
            stress = transient['transient_peak_dbfs']
            result[i] = dict(**transient,coherent_input_dbfs=route, output_peak_dbfs=peak,
                             output_reserve_db=-peak,possible_overload=peak>1e-6 or (stress is not None and stress>1e-6))
        return result
    return report


if __name__ == '__main__':
    _selftest()
