# mmm.py -- decisions a single moving-mic (MMM) capture set can support that
# magnitude averages were assumed unable to make.
#
# An MMM capture is a power average over the head area: P = <|p|^2>. Two
# parts A and B playing together average to
#
#     P_AB = P_A + P_B + 2 Re(C),    C(f) = <a b*>   (the head-area cross-spectrum)
#
# and with B delayed by tau (and its polarity s = +-1, gain g):
#
#     P(tau) = P_A + g^2 P_B + 2 s g Re(C e^{j w tau}).
#
# So the captures the cancel check already makes (A, B, A+B) give Re(C), and
# ONE more capture at a known extra delay tau1 gives Im(C). With C, the
# head-area result of any delay, polarity or gain on either side is predicted
# -- the MMM equivalent of a timed-sweep probe, for users who only have MMM.
#
#   coherence    rho = Re(C)/sqrt(P_A P_B) per band from the A, B, A+B triple:
#                +1 adds coherently wherever the mic went, 0 adds as a power
#                sum (alignment cannot change the tone there), <0 cancels.
#   mmm-align    four captures -> predicted best delay/polarity (and gain) at
#                a junction, as a proposal for the normal confirmed phase plan.
#                Simulated on an image-source cabin: within ~0.1 dB of the best
#                achievable at an 80 Hz sub/midbass junction. Above a few
#                hundred Hz the field decorrelates across the head and the
#                method honestly reports little to gain.
#   stability    REW's peak trace minus its average, from ONE run: below
#                250 Hz it tracks how much a frequency moves across the head
#                (simulated r ~ 0.8; useless above 250 Hz).
#   xo-check     RAW -> XO -> EQ captures of one driver: the crossover and PEQ
#                the DSP actually applied, compared with the .afpx.
#   listening-level, road-noise
#                voicing for the level you listen at (ISO 226) and for road
#                noise -- taste options for a blind A/B, never corrections.
#   prefs        a paired-comparison model over logged blind A/Bs: your
#                preferred voicing, its uncertainty, and the next pair to test.
#
# Everything here reads captures and writes only its JSON report. Delays come
# out in ms (and in samples only at a --dsp-rate you confirm); applying one
# still goes through pipeline.py plan/apply with per-edit confirmation, and a
# phase change is never mixed with EQ.
import json
import math
import os
import re

import numpy as np

import capture_audit
import loudness
import stereo_pan
import measure
import tunelib

GRID = measure.common_grid(10.0, 24000.0, 96)


def _load(path, freqs=GRID):
    f, s, _p, _c = measure.load_text_export(path)
    return measure.resample_log(f, s, freqs), measure.support_mask(f, freqs)


def _p(db):
    return 10.0 ** (np.asarray(db, dtype=float) / 10.0)


def _db(p):
    return 10.0 * np.log10(np.maximum(p, 1e-30))


def _smooth_power(freqs, p, frac):
    """Linear powers in and out. smooth_oct already averages in power internally."""
    if not frac:
        return p
    return _p(capture_audit.smooth_oct(freqs, _db(p), frac))


def _floor(paths, freqs, label='--floor'):
    """A noise floor from captures: band-limited solos contribute their
    stopbands (moving-mic floor); anything else (an ambient capture) counts
    whole. The highest wins per bin."""
    if not paths:
        return None
    caps = [capture_audit.load_capture(p) for p in paths]
    rows = []
    solos = [c for c in caps if c['passband']]
    if solos:
        fl = capture_audit.stopband_floor(freqs, solos)
        rows.append(fl['floor_db'])
    for c in caps:
        if not c['passband']:
            db = measure.resample_log(c['freqs'], c['db'], freqs)
            rows.append(np.where(measure.support_mask(c['freqs'], freqs), db, np.nan))
    stack = np.vstack(rows)
    with np.errstate(all='ignore'):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            return np.nanmax(stack, axis=0)


# ------------------------------------------------------------------ B1
def summation_coherence(freqs, pa_db, pb_db, pab_db, floor_db=None, centres=None,
                        max_gap_db=10.0, min_snr_db=10.0, band=None, stereo=False):
    """Per fractional-octave band: rho = (P_AB - P_A - P_B) / (2 sqrt(P_A P_B)).

    Reported only where the two parts are within max_gap_db of each other (a
    much quieter part cannot change the sum measurably) and, with a floor,
    every capture stands min_snr_db above it, and inside `band` (the parts'
    shared passband) when given. |rho| > 1.1 cannot happen for one playback
    level and noise-free data: it flags captures that do not share a level,
    or noise. Three noise-only captures read rho = -0.5 exactly (P_AB = P_A =
    P_B), which is why the passband and floor gates matter."""
    centres = capture_audit.THIRD_OCT if centres is None else centres
    la = capture_audit.band_levels(freqs, pa_db, centres)
    lb = capture_audit.band_levels(freqs, pb_db, centres)
    lab = capture_audit.band_levels(freqs, pab_db, centres)
    fl = None if floor_db is None else capture_audit.band_levels(
        freqs, np.where(np.isfinite(floor_db), floor_db, -200.0), centres)
    rows = []
    for i, c in enumerate(centres):
        if not np.isfinite([la[i], lb[i], lab[i]]).all():
            continue
        row = {'hz': round(float(c), 1), 'a_db': round(float(la[i]), 1), 'b_db': round(float(lb[i]), 1),
               'both_db': round(float(lab[i]), 1)}
        reason = None
        if band is not None and not band[0] <= c <= band[1]:
            reason = "outside the parts' shared passband"
        elif abs(la[i] - lb[i]) > max_gap_db:
            reason = 'parts %.0f dB apart' % abs(la[i] - lb[i])
        elif fl is not None and fl[i] > -150 and min(la[i], lb[i], lab[i]) - fl[i] < min_snr_db:
            reason = 'within %.0f dB of the noise floor' % min_snr_db
        if reason:
            row.update(rho=None, verdict='not_reported', why=reason)
        else:
            pa, pb, pab = _p(la[i]), _p(lb[i]), _p(lab[i])
            rho = (pab - pa - pb) / (2.0 * math.sqrt(pa * pb))
            if stereo:
                lo, hi = c / 2**(1/6), c * 2**(1/6)
                if abs(rho) > 1 + 1e-9:
                    row['stereo_hold'] = 'outside physical sum bounds'
                elif band is None or lo < band[0] or hi > band[1]:
                    row['stereo_hold'] = 'need full shared passband coverage'
                else:
                    # Real equal-power input correlations 0 and 0.5. A
                    # correlation of 1 recovers the measured pair exactly.
                    row['stereo_delta_db'] = {
                        'independent': round(float(_db((pa+pb)/pab)), 2),
                        'half_correlated': round(float(_db(.5*(pa+pb+pab)/pab)), 2)}
                    row['_pan_power'] = stereo_pan.pan(pa, pb, (pab-pa-pb)/2).tolist()
                    # A true channel trim scales its power by g^2 and
                    # the real cross term by g. This is NOT a PEQ model.
                    g = 10**(-1/20)
                    for name, own, other in (('a', pa, pb), ('b', pb, pa)):
                        power = g*g*own + other + g*(pab-pa-pb)
                        row['trim_minus_1db_on_'+name+'_pair_delta_db'] = (
                            round(float(_db(power/pab)), 2) if power > 1e-12*pab else None)
            row['rho'] = round(float(rho), 2)
            row['verdict'] = ('inconsistent' if abs(rho) > 1.1 else
                              'coherent' if rho >= 0.7 else
                              'cancelling' if rho <= -0.3 else
                              'power_sum' if abs(rho) < 0.3 else 'partial')
            if row['verdict'] == 'power_sum' and c <= QUADRATURE_HZ:
                row['check'] = 'quadrature_possible'
        rows.append(row)
    return rows


# rho measures only the IN-PHASE part of the cross-spectrum. Two parts 90 degrees
# apart read rho = 0 exactly like two incoherent ones, and at a sub/midbass
# handover that is the common case. Below this the head-area field is coherent
# (wavelength over 1.3 m), so rho near 0 means quadrature, not incoherence.
QUADRATURE_HZ = 250.0

COHERENCE_MEANING = {
    'coherent': 'adds coherently across the head area: delay and polarity change the tone here',
    'partial': 'partly coherent: alignment has some tonal effect',
    'power_sum': 'the in-phase part of the sum is near zero. Either the parts are incoherent '
                 'across the head area (alignment cannot change the tone; fix it with EQ or '
                 'level), or they are coherent but about 90 degrees apart (alignment can add up '
                 'to 3 dB). The triple cannot tell these apart. Rows marked quadrature_possible '
                 '(%d Hz and below, where the field stays coherent across the head) need mmm-align '
                 '-- one more capture with a known delay -- before any EQ or level fix' % 250,
    'cancelling': 'cancels on average across the head area: a dip here is summation, not a '
                  'driver fault -- try polarity/delay before any EQ, and never boost it',
    'inconsistent': 'impossible for one playback level: the captures do not share a level, or '
                    'noise dominates',
}


def shared_passband(paths):
    """Where both parts of a triple play, from their names and levels (None
    when either part's passband cannot be told)."""
    bands = [capture_audit.load_capture(p)['passband'] for p in paths[:2]]
    if any(b is None for b in bands):
        return None
    lo, hi = max(b[0] for b in bands), min(b[1] for b in bands)
    return (lo, hi) if hi > lo else None


def triple_rows(paths, floor_paths=None, min_snr_db=10.0, stereo=False):
    loaded = [_load(p) for p in paths]
    live = np.logical_and.reduce([s for _d, s in loaded])
    dbs = [np.where(live, d, np.nan) for d, _s in loaded]
    floor = _floor(floor_paths, GRID)
    band = shared_passband(paths)
    if stereo and band is not None:
        covered = GRID[live]
        if not len(covered):
            raise ValueError('no common stereo capture coverage')
        band = (max(band[0], covered[0]), min(band[1], covered[-1]))
    rows = summation_coherence(GRID, *dbs, floor_db=floor, min_snr_db=min_snr_db,
                               band=band, stereo=stereo)
    return rows, floor, band


def coherence_cmd(args):
    paths = [args.a, args.b, args.together]
    stereo = getattr(args, 'stereo_pair', False)
    if stereo:
        import pipeline
        pipeline._independent_capture_paths(paths)
        if any(measure.load_text_export(p)[2] is not None for p in paths):
            raise ValueError('stereo pair needs magnitude-only MMM, not sweeps')
        stereo_pan.distinct(paths)
    rows, floor, band = triple_rows(paths, args.floor, args.min_snr_db, stereo=stereo)
    counts = {}
    for r in rows:
        counts[r['verdict']] = counts.get(r['verdict'], 0) + 1
    notes = []
    if floor is None:
        notes.append('no --floor given: low bands may be noise-filled (pass the band-limited '
                     'solos or a moving ambient capture)')
    quad = [r['hz'] for r in rows if r.get('check') == 'quadrature_possible']
    if quad:
        notes.append('rho is near 0 at %s Hz: this low the parts are coherent across the head, so '
                     'they are probably about 90 degrees apart, not incoherent. Alignment can add '
                     'up to 3 dB there -- run mmm-align (one more capture with a known delay) '
                     'before fixing this with EQ or level' % ', '.join('%g' % h for h in quad))
    hdrs = [measure.read_export_header(p) for p in (args.a, args.b, args.together)]
    smooth = {('none' if h['unsmoothed'] else h['smoothing']) for h in hdrs}
    if stereo:
        notes.append('Trim probes are separate -1 dB gain changes on A or B with identical excitation, '
                     'not PEQ predictions. Null means near-total cancellation.')
        notes.append('Model only: dB relative to identical L/R excitation, at equal per-channel '
                     'power. Compare broad changes across mixes. Never EQ this difference or infer image position.')
        if len(smooth) > 1 or None in smooth:
            for row in rows:
                if row.pop('stereo_delta_db', None) is not None:
                    row.pop('_pan_power', None)
                    for side in ('a', 'b'):
                        row.pop('trim_minus_1db_on_'+side+'_pair_delta_db', None)
                    row['stereo_hold'] = 'unmatched or unknown smoothing'
    if len(smooth) > 1:
        notes.append('the three captures were exported with different smoothing (%s): rho is '
                     'not trustworthy until they match' % ', '.join(sorted(map(str, smooth))))
    return {'meta': {'a': args.a, 'b': args.b, 'together': args.together, 'floor': args.floor,
                     'shared_passband_hz': None if band is None else [round(x) for x in band]},
            **({'pan': stereo_pan.pan_report(rows)} if stereo else {}),
            'bands': rows, 'verdict_counts': counts, 'meaning': COHERENCE_MEANING, 'notes': notes}


# ------------------------------------------------------------------ B2
def cross_spectrum(freqs, pa, pb, pab, pab1, tau1_ms, min_sin=0.25):
    """C = <a b*> from P_A, P_B, P_AB and P_AB at B delayed by tau1 (linear
    powers). Returns (C, valid) -- valid is False where sin(w tau1) is too
    small for Im(C) to be read."""
    w1 = 2 * np.pi * freqs * tau1_ms / 1e3
    re0 = (pab - pa - pb) / 2.0
    re1 = (pab1 - pa - pb) / 2.0
    s = np.sin(w1)
    valid = np.abs(s) >= min_sin
    with np.errstate(divide='ignore', invalid='ignore'):
        im = np.where(valid, (re0 * np.cos(w1) - re1) / s, 0.0)
    return _clip_c(re0 + 1j * im, pa, pb), valid


def cross_spectrum_flip(freqs, pp, pm, pp1, pm1, tau1_ms=None, min_sin=0.25, step_rad=None):
    """The same from A+B, A-B (B inverted) and both again with B delayed by
    tau1: no solos, and the flip cancels each path's own bias.
    step_rad replaces the delay with any known phase step per frequency: how far
    A's phase was advanced against B's (an all-pass change, a Phase control step).
    Returns (C, P_A + P_B, valid)."""
    w1 = 2 * np.pi * freqs * tau1_ms / 1e3 if step_rad is None else np.asarray(step_rad, dtype=float)
    re0 = (pp - pm) / 4.0
    re1 = (pp1 - pm1) / 4.0
    papb = (pp + pm + pp1 + pm1) / 4.0
    s = np.sin(w1)
    valid = np.abs(s) >= min_sin
    with np.errstate(divide='ignore', invalid='ignore'):
        im = np.where(valid, (re0 * np.cos(w1) - re1) / s, 0.0)
    c = re0 + 1j * im
    mag = np.abs(c)
    lim = papb / 2.0                      # |C| <= sqrt(PA PB) <= (PA + PB)/2
    return np.where(mag > lim, c / np.maximum(mag, 1e-30) * lim, c), papb, valid


def _clip_c(c, pa, pb):
    lim = np.sqrt(np.maximum(pa * pb, 0.0))
    mag = np.abs(c)
    return np.where(mag > lim, c / np.maximum(mag, 1e-30) * lim, c)


def predict_power(freqs, pa, pb, c, delay_ms=0.0, invert=False, gain_db=0.0):
    """Head-area power with B delayed by delay_ms, optionally inverted and
    re-levelled by gain_db (A unchanged)."""
    g = 10.0 ** (gain_db / 20.0)
    s = -1.0 if invert else 1.0
    rot = np.exp(1j * 2 * np.pi * freqs * delay_ms / 1e3)
    return np.maximum(pa + g * g * pb + 2 * s * g * np.real(c * rot), 1e-30)


def alignment_table(freqs, pa, pb, c, band, valid, current_db, delays_ms, gains_db=(0.0,),
                    try_invert=True, target_db=None, reliability=None):
    """Every candidate's predicted band-mean level change against the current
    capture (dB, positive = more summation), and its worst bin."""
    sel = (freqs >= band[0]) & (freqs <= band[1]) & valid
    if np.count_nonzero(sel) < 4:
        raise ValueError('too few usable bins in %.0f-%.0f Hz: choose --tau1-ms near a quarter '
                         'period of the band centre' % band)
    rows = []
    axis = freqs[sel]
    # Sliding sixth-octave windows catch sustained losses even across
    # third-octave boundaries. Exclude windows that bridge missing data.
    starts = np.arange(len(axis))
    ends = np.searchsorted(axis, axis*2**(1/6), side='right')
    ix = np.flatnonzero(sel)
    ok = ((axis*2**(1/6) <= axis[-1]) & (ends-starts >= 3) &
          (ix[ends-1]-ix == ends-starts-1))
    starts, ends = starts[ok], ends[ok]
    if not len(starts):
        starts, ends = np.arange(len(axis)), np.arange(1,len(axis)+1)
    def trough(delta):
        cs = np.r_[0., np.cumsum(delta)]
        levels = (cs[ends]-cs[starts])/(ends-starts)
        j = levels.argmin()
        return float(levels[j]), [float(axis[starts[j]]), float(axis[ends[j]-1])]
    weights = np.ones_like(axis) if reliability is None else reliability[sel]
    def rms(x):
        return float(np.sqrt(np.average(x*x,weights=weights)))
    model = _db(predict_power(freqs,pa,pb,c)[sel])
    if target_db is not None:
        base = current_db[sel]-target_db[sel]
        independent = _db((pa+pb)[sel])
    for g in dict.fromkeys([0., *gains_db]):
        reference = _db(predict_power(freqs, pa, pb, c, 0., False, g)[sel])
        for inv in ((False, True) if try_invert else (False,)):
            for d in dict.fromkeys([0., *(round(float(x),3) for x in delays_ms)]):
                p = predict_power(freqs, pa, pb, c, d, inv, g)
                timing = _db(p[sel]) - reference
                change = _db(p[sel]) - model
                loss, span = trough(timing)
                result = dict(conditioned_db=float(np.average(timing,weights=weights)))
                if target_db is not None:
                    # Positive is an improvement, irrespective of loss or gain.
                    projected = current_db[sel]+change
                    benefit = abs(base)-abs(projected-target_db[sel])
                    cancellation = (np.maximum(independent-current_db[sel],0) -
                                    np.maximum(independent-projected,0))
                    cancel_loss,_ = trough(cancellation)
                    # A timing edit must recover output somewhere. A uniform
                    # excess calls for level correction, never deliberate cancellation.
                    recovery,_ = trough(-timing)
                    local, where = trough(benefit)
                    result.update(target_improvement_db=rms(base)-rms(projected-target_db[sel]),
                                  cancellation_loss_db=-cancel_loss, recovery_db=-recovery,
                                  worst_target_window_db=local,target_window_hz=where)
                rows.append(dict(**result,delay_ms=d, invert=inv, gain_db=float(g),
                                 mean_change_db=float(np.mean(change)),
                                 timing_only_db=float(np.mean(timing)),
                                 gain_only_db=float(np.mean(reference-model)),
                                 worst_window_db=loss, worst_window_hz=span,
                                 worst_bin_change_db=float(np.min(change))))
    return rows, sel


def timing_choices(rows, margin):
    # Only a fixed-level trial can recommend a timing change.
    if 'target_improvement_db' in rows[0]:
        choices = [r for r in rows if r['gain_db']==0 and r['worst_target_window_db']>=-margin
                   and r['cancellation_loss_db']<=margin
                   and (r['recovery_db']>=margin or (r['delay_ms']==0 and not r['invert']))]
        return sorted(choices,key=lambda r:(-r['target_improvement_db'],abs(r['delay_ms']),r['invert']))
    choices = [r for r in rows if r['gain_db']==0 and r['worst_window_db'] >= -margin]
    return sorted(choices, key=lambda r: (-r.get('conditioned_db',r['timing_only_db']), abs(r['delay_ms']), r['invert']))


def align4_cmd(args):
    import common_eq
    review = common_eq.evidence(args)
    band = tuple(args.band)
    tau1 = float(args.tau1_ms)
    if not np.isfinite(tau1) or tau1 <= 0:
        raise ValueError('--tau1-ms must be the positive extra delay added to B for the delayed capture')
    centre = math.sqrt(band[0] * band[1])
    quarter = 1e3 / (4 * centre)
    notes = []
    if not 0.5 * quarter <= tau1 <= 1.5 * quarter:
        notes.append('tau1 %.2f ms is far from a quarter period at the band centre (%.2f ms): '
                     'part of the band cannot be read' % (tau1, quarter))
    flip = args.sum is not None
    paths = ([args.sum, args.diff, args.sum_delayed, args.diff_delayed] if flip else
             [args.a, args.b, args.together, args.together_delayed])
    if any(p is None for p in paths):
        raise ValueError('give either --a --b --together --together-delayed, or --sum --diff '
                         '--sum-delayed --diff-delayed')
    stereo_pan.distinct(paths)
    unknown = measure.matched_power_headers([measure.read_export_header(p) for p in paths])
    if unknown:
        notes.append('Confirm missing metadata: '+', '.join(unknown))
    loaded = [_load(p) for p in paths]
    live = np.logical_and.reduce([s for _d, s in loaded])
    powers = [_smooth_power(GRID, _p(d), args.smooth) for d, _s in loaded]
    if flip:
        c, papb, valid = cross_spectrum_flip(GRID, *powers, tau1)
        pa = pb = papb / 2.0          # only P_A + P_B is known: gain trials need the solo form
        current = _db(powers[0])
        if any(g != 0 for g in args.gains_db):
            raise ValueError('gain trials need the solo captures (A and B separately); the flip '
                             'form only knows P_A + P_B')
    else:
        pa, pb, pab, pab1 = powers
        c, valid = cross_spectrum(GRID, pa, pb, pab, pab1, tau1)
        current = _db(pab)
    valid &= live
    target = getattr(args,'target',None)
    offset = getattr(args,'target_offset_db',None)
    if (target is None) != (offset is None) or (offset is not None and not np.isfinite(offset)):
        raise ValueError('supply both --target and a finite independent --target-offset-db')
    if target is not None:
        import pipeline
        target = measure.load_target(pipeline.ASSETS_DEFAULT_TARGET if target=='default' else target,GRID,required_band=band)+offset
    reliability = np.sin(2*np.pi*GRID*tau1/1000)**2
    inside = (GRID>=band[0]) & (GRID<=band[1])
    missing = int(np.count_nonzero(inside & ~valid))
    if missing:
        notes.append('Incomplete timing support. Repeat with matched coverage and tau near %.3f ms.' % quarter)
    if not np.isfinite([args.noise_db,args.step_ms,*args.gains_db]).all() or args.noise_db<0 or args.step_ms<=0:
        raise ValueError('need finite gain, nonnegative noise and a positive step')
    span = args.max_delay_ms if args.max_delay_ms else min(10.0, 500.0 / band[0])
    delays = np.arange(-span, span + 1e-9, args.step_ms)
    rows, sel = alignment_table(GRID, pa, pb, c, band, valid, current, delays,
                                args.gains_db, not args.no_invert, target, reliability)
    need = max(0.5, 2.0 * args.noise_db)
    checks = ([(0,False,powers[0]),(0,True,powers[1]),(tau1,False,powers[2]),(tau1,True,powers[3])]
              if flip else [(0,False,pab),(tau1,False,pab1)])
    errors = [float(np.sqrt(np.mean((_db(predict_power(GRID,pa,pb,c,d,inv)[sel])-
                                     _db(observed[sel]))**2))) for d,inv,observed in checks]
    ranked = timing_choices(rows, need)
    best = ranked[0]
    raw = max((r for r in rows if r['gain_db']==0), key=lambda r:r['timing_only_db'])
    if target is None and raw['worst_window_db'] < -need:
        notes.append('Highest mean timing gain risks a local loss. Inspect excluded_mean_winner against the target.')
    keep = next(r for r in rows if r['delay_ms'] == 0.0 and not r['invert'] and r['gain_db'] == 0.0)
    coh = float(np.median((np.abs(c) / np.sqrt(np.maximum(pa * pb, 1e-30)))[sel]))
    gain = best.get('target_improvement_db',best['conditioned_db'])
    if max(errors)>need:
        verdict,advice = 'hold_for_review','Power model cannot reproduce the captures. Check level, routing and mic path.'
    elif missing:
        verdict,advice = 'hold_for_review','Missing or ill-conditioned bins. Re-capture before a timing decision.'
    elif target is not None:
        verdict = 'candidate' if gain >= need else 'keep_current'
        advice = ('Condition-weighted target RMS reduction %.2f dB. Verify with matched repeated sums.' % gain)
    elif gain < need:
        verdict = 'keep_current'
        advice = ('the best candidate gains %.2f dB, below what one re-capture can confirm (%.2f dB): '
                  'keep the current setting' % (gain, need))
    else:
        verdict = 'candidate'
        advice = ('predicted %+.2f dB more summation across %.0f-%.0f Hz: confirm it with one '
                  'capture of the candidate against a repeat of the current setting (pipeline.py '
                  'mmm-compare --repeat ...) before planning it as a phase-only edit'
                  % (gain, band[0], band[1]))
    if verdict=='hold_for_review':
        best = keep
        ranked = [keep]
    if coh < 0.5:
        notes.append('head-area coherence %.2f: the parts barely interact here, so alignment is an '
                     'imaging decision more than a tonal one' % coh)

    def show(r):
        d = r['delay_ms']
        out = {'delay_change_ms': d, 'invert_b': r['invert'], 'gain_change_db': r['gain_db'],
               'predicted_mean_change_db': round(r['mean_change_db'] - keep['mean_change_db'], 2),
               'timing_only_db': round(r['timing_only_db'], 3),
               'gain_only_db': round(r['gain_only_db'], 3),
               'worst_timing_window_db': round(r['worst_window_db'], 3),
               'window_hz': r['worst_window_hz'],
               'predicted_worst_bin_db': round(r['worst_bin_change_db'], 2),
               'how': ('no delay change' if d == 0 else
                       'add %.3f ms to B (or remove it from A)' % d if d > 0 else
                       'add %.3f ms to A (or remove it from B)' % -d)}
        out['conditioned_db'] = round(r['conditioned_db'],3)
        if target is not None:
            out.update({k:r[k] for k in ('target_improvement_db','worst_target_window_db','target_window_hz','cancellation_loss_db')})
        if args.dsp_rate:
            out['delay_change_samples'] = round(tunelib.ms_to_samples(abs(d), args.dsp_rate))
        return out
    trials = [show(max((r for r in rows if r['gain_db']==g), key=lambda r:r['timing_only_db']))
              for g in sorted(set(args.gains_db)) if g != 0]
    ranked = ranked[:5]
    return {**({'midbass':review} if review else {}), 'meta': {'mode': 'flip' if flip else 'solo', 'files': paths, 'band_hz': list(band),
                     'tau1_ms': tau1, 'usable_bins': int(np.count_nonzero(sel)),
                     'smoothing_oct': (1.0 / args.smooth) if args.smooth else None,
                     'dsp_rate_hz': args.dsp_rate},
            'head_area_coherence': round(coh, 2),
            'swing_db': round(raw['mean_change_db'] - min(r['mean_change_db'] for r in rows if not r['gain_db']), 2),
            'gain_trials_advisory': trials,
            'objective': 'anchored_target' if target is not None else 'conditioned_summation',
            'reconstruction_rms_db': errors, 'excluded_bins': missing, 'quarter_delay_ms': quarter,
            'excluded_mean_winner': show(raw) if raw.get('worst_target_window_db',raw['worst_window_db']) < -need else None,
            'verdict': verdict, 'advice': advice, 'best': show(best), 'top': [show(r) for r in ranked],
            'notes': notes + ['a PREDICTION from magnitude averages: nothing is written; a delay goes '
                              'through plan/apply only after you see it in ms and samples at your '
                              'confirmed DSP rate, and never in the same plan as EQ',
                              'undo the temporary tau1 delay you set for the delayed capture']}


# ------------------------------------------------------------------ B3
def stability_weights(freqs, avg_db, peak_db, band=(20.0, 250.0), floor_w=0.25):
    """Confidence weights (1 = stable) from peak-minus-average of ONE run.

    Inside `band`, bins whose peak-minus-average sits high relative to the
    rest of the band move with head position. The scale is relative: the
    absolute gap grows with the number of averages. Outside the band the
    weight is 1 (the peak trace does not discriminate there)."""
    gap = capture_audit.smooth_oct(freqs, np.asarray(peak_db) - np.asarray(avg_db), 6.0) \
        if len(freqs) > 8 else np.asarray(peak_db) - np.asarray(avg_db)
    sel = (freqs >= band[0]) & (freqs <= band[1]) & np.isfinite(gap)
    w = np.ones_like(freqs, dtype=float)
    if np.count_nonzero(sel) < 8:
        return w, gap, None
    p25, p90 = np.percentile(gap[sel], [25, 90])
    scale = max(p90 - p25, 0.5)
    w[sel] = np.clip(1.0 - 0.75 * (gap[sel] - p25) / scale, floor_w, 1.0)
    return w, gap, (float(p25), float(p90))


def stability_cmd(args):
    avg, sa = _load(args.average)
    peak, sp = _load(args.peak)
    live = sa & sp
    if np.median((peak - avg)[live]) < -0.1:
        raise ValueError('--peak reads below --average: are the files swapped?')
    band = tuple(args.band)
    w, gap, ref = stability_weights(GRID, np.where(live, avg, np.nan), np.where(live, peak, np.nan), band)
    rows = []
    for c in capture_audit.THIRD_OCT:
        if c < band[0] / 1.12 or c > band[1] * 1.12:
            continue
        sel = live & (GRID >= c / 2 ** (1 / 6)) & (GRID < c * 2 ** (1 / 6))
        if not np.any(sel):
            continue
        wm = float(np.mean(w[sel]))
        rows.append({'hz': round(float(c), 1), 'peak_minus_average_db': round(float(np.mean(gap[sel])), 1),
                     'weight': round(wm, 2),
                     'reads': 'stable' if wm >= 0.8 else 'moves with head position' if wm <= 0.5 else 'mixed'})
    return {'meta': {'average': args.average, 'peak': args.peak, 'band_hz': list(band),
                     'reference_gap_db': None if ref is None else [round(x, 2) for x in ref]},
            'bands': rows,
            'notes': ['relative within this run: high peak-minus-average marks a frequency that '
                      'changes across the head area. EQ a stable modal peak with confidence; leave '
                      'a null that moves alone',
                      'above 250 Hz the peak trace does not track spatial spread (simulation r~0.1-0.2)',
                      'needs peak hold for the whole capture with no decay, and a quiet capture: a '
                      'door thump lifts the peak (run capture-audit)',
                      'pass the peak file as --peak-trace to propose/refine for the same weighting']}


def stability_conf(freqs, avg_path, peak_path, support):
    avg, sa = _load(avg_path, freqs)
    peak, sp = _load(peak_path, freqs)
    w, _gap, _ref = stability_weights(freqs, avg, peak)
    return np.where(support & sa & sp, w, 0.0)


# ------------------------------------------------------------------ B4
XO_SLOPES = {'LR': (12, 24, 36, 48), 'BW': (6, 12, 18, 24, 30, 36, 42, 48)}


def _section_db(freqs, kind, family, slope, hz, fs):
    return 20 * np.log10(np.maximum(np.abs(tunelib.crossover_H(freqs, kind, family, slope, hz, fs)), 1e-12))


def fit_crossover(freqs, transfer_db, kind, stated_hz, fs, live, search_oct=1.0):
    """Best corner per (family, slope) for one measured crossover section,
    best first. transfer_db is XO minus RAW, level-aligned in the passband;
    only bins the model puts above -30 dB are compared (deeper is noise)."""
    sel_base = live & np.isfinite(transfer_db)
    grid = stated_hz * 2.0 ** (np.arange(-24 * search_oct, 24 * search_oct + 1) / 24.0)
    out = []
    for family, slopes in XO_SLOPES.items():
        for slope in slopes:
            best = None
            for hz in grid:
                if not 0 < hz < fs / 2:
                    continue
                model = _section_db(freqs, kind, family, slope, hz, fs)
                sel = sel_base & (model > -30.0)
                if np.count_nonzero(sel) < 8:
                    continue
                rms = float(np.sqrt(np.mean((transfer_db[sel] - model[sel]) ** 2)))
                if best is None or rms < best['rms_db']:
                    best = {'family': family, 'slope_db_oct': slope, 'hz': float(hz), 'rms_db': rms}
            if best:
                out.append(best)
    return sorted(out, key=lambda r: r['rms_db'])


def minus6_hz(kind, family, slope, hz, fs):
    """Where a section is 6 dB down: comparable across families (a
    Butterworth corner is its -3 dB point, a Linkwitz-Riley corner -6 dB)."""
    f = hz * 2.0 ** (np.arange(-480, 481) / 240.0)
    f = f[f < fs / 2]
    db = _section_db(f, kind, family, int(slope), hz, fs)
    return float(f[int(np.argmin(np.abs(db + 6.0)))])


def _stated_section(text, what):
    try:
        hz, slope = (float(x) for x in text.split(','))
    except ValueError:
        raise ValueError('--%s takes HZ,SLOPE_DB_OCT (e.g. 270,24), got %r' % (what, text))
    return hz, slope


def _channel_from_args(args):
    """The channel's stated filters: from the .afpx, or --hp/--lp/--peq for a
    DSP this skill cannot read."""
    if args.afpx:
        import afpx
        chans = afpx.channels(afpx.decode(args.afpx))
        if args.channel is None or not 0 <= args.channel < len(chans):
            raise ValueError('--channel must be one of 0-%d for %s' % (len(chans) - 1, args.afpx))
        return chans[args.channel]
    if not (args.hp or args.lp):
        raise ValueError('give --afpx with --channel, or the stated crossover as --hp/--lp HZ,SLOPE')
    ch = {'hp_hz': None, 'lp_hz': None, 'hp_slope_db_oct': None, 'lp_slope_db_oct': None,
          'hp_char_idx': None, 'lp_char_idx': None, 'shelves': [], 'peqs': []}
    if args.hp:
        ch['hp_hz'], ch['hp_slope_db_oct'] = _stated_section(args.hp, 'hp')
    if args.lp:
        ch['lp_hz'], ch['lp_slope_db_oct'] = _stated_section(args.lp, 'lp')
    for band in args.peq or []:
        try:
            ch['peqs'].append(tuple(float(x) for x in band.split(',')))
        except ValueError:
            raise ValueError('--peq takes F,Q,G, got %r' % band)
    return ch


# How far down the ideal slope a driver's skirt is judged. Deeper than this the
# neighbour is 18 dB up and the skirt no longer shapes the sum; in a car it is
# also where a solo's stopband meets the noise.
SKIRT_DEPTH_DB = 18.0
SKIRT_SHALLOW_DB = 2.0        # skirt above the slope by this much somewhere: cut it down
SKIRT_STEEP_DB = -3.0         # median this far below the slope: the driver falls faster


def _stopband_plateau(freqs, level, own, side, live):
    """Level of a FLAT stopband beyond the judged skirt, or None.

    Where the ideal slope is 18 to 40 dB down, a driver keeps falling. A
    capture that stays flat there (under 6 dB/oct) is showing the cabin's
    noise, and the same noise lifts the skirt above it: without this check a
    solo 12 dB above its noise read as a 9 dB shallow skirt."""
    outer = side & live & np.isfinite(level) & (own < -SKIRT_DEPTH_DB) & (own > -40.0)
    if np.count_nonzero(outer) < 12:
        return None
    slope = abs(float(np.polyfit(np.log2(freqs[outer]), level[outer], 1)[0]))
    return float(np.median(level[outer])) if slope < 6.0 else None


def acoustic_xo_cmd(args):
    """One driver's ACOUSTIC roll-off against the slope its crossover was chosen
    for (writes nothing).

    The crossover in the tune is electrical; the drivers sum acoustically. This
    builds the driver's own target -- the house curve inside its passband and
    the crossover's ideal slope outside it -- anchors the level inside the
    passband, and reports for each section where the acoustic -6 dB point
    landed, the slope the measured roll-off fits best, and how far the skirt
    sits above or below the ideal slope down to SKIRT_DEPTH_DB. A skirt above
    the slope gets a cuts-only proposal that brings it down; a skirt below it
    is never boosted, and crossovers are never written (methodology.md, "Cut
    a shallow acoustic skirt down onto the crossover")."""
    import os
    ch = _channel_from_args(args)
    fs = float(args.dsp_rate)
    freqs = measure.common_grid(20.0, 20000.0, 96)
    cap, live = _load(args.capture, freqs)
    target_path = (os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'assets',
                                'default_incar_target.txt')
                   if args.target == 'default' else args.target)
    target = measure.load_target(target_path, freqs)
    sections = []
    for kind in ('hp', 'lp'):
        hz, slope = ch.get(kind + '_hz'), ch.get(kind + '_slope_db_oct')
        if hz and slope and 20.0 < float(hz) < 20000.0:      # 20 Hz / 20 kHz corners are "no section"
            family = (getattr(args, 'family', None) or ('LR' if int(slope) % 12 == 0 else 'BW')).upper()
            sections.append({'kind': kind, 'family': family, 'slope_db_oct': int(slope), 'hz': float(hz)})
    if not sections:
        raise ValueError('this channel has no crossover section inside 20 Hz-20 kHz to check')
    ideal = np.zeros_like(freqs)
    for s in sections:
        ideal = ideal + _section_db(freqs, s['kind'], s['family'], s['slope_db_oct'], s['hz'], fs)
    pass_lo = next((s['hz'] for s in sections if s['kind'] == 'hp'), 20.0)
    pass_hi = next((s['hz'] for s in sections if s['kind'] == 'lp'), 20000.0)
    if pass_hi <= pass_lo:
        raise ValueError('the low-pass (%g Hz) is at or below the high-pass (%g Hz)' % (pass_hi, pass_lo))
    notes = []
    interior = live & (freqs >= pass_lo * 2 ** 0.75) & (freqs <= pass_hi / 2 ** 0.75)
    if np.count_nonzero(interior) < 8:
        interior = live & (freqs >= pass_lo) & (freqs <= pass_hi)
        notes.append('narrow passband: the level was anchored across the whole passband')
    if np.count_nonzero(interior) < 8:
        raise ValueError('the capture does not cover the %g-%g Hz passband' % (pass_lo, pass_hi))
    anchor = float(np.median((cap - target - ideal)[interior]))
    dev = cap - (target + ideal) - anchor                    # + = above the driver's own target
    level = capture_audit.smooth_oct(freqs, cap, 6.0)
    ref = float(np.median(level[interior]))
    trusted = live & np.isfinite(dev) & (level >= ref - 30.0)
    floor = _floor(getattr(args, 'floor', None), freqs)
    if floor is not None:
        quiet = np.isfinite(floor)
        trusted &= ~quiet | (level >= np.where(quiet, floor, -np.inf) + 10.0)
    else:
        notes.append("no --floor given: in a car a solo's stopband fills with noise, which reads as a "
                     "shallow skirt. Treat 'shallow_skirt' as provisional until the session's other "
                     "solos or an ambient capture are passed as --floor")
    dev0 = np.where(np.isfinite(dev), dev, 0.0)
    fine = tunelib.lens_smooth(freqs, dev0, 'resolution', trusted)
    transfer = cap - target - anchor                         # the acoustic response on the house curve
    mid = math.sqrt(pass_lo * pass_hi)
    rows, cuts = [], []
    for s in sections:
        kind = s['kind']
        own = _section_db(freqs, kind, s['family'], s['slope_db_oct'], s['hz'], fs)
        side = (freqs <= mid) if kind == 'hp' else (freqs >= mid)
        zone = side & (own <= -1.0) & (own >= -SKIRT_DEPTH_DB)
        plateau = _stopband_plateau(freqs, level, own, side, live)
        side_ok = trusted if plateau is None else trusted & (level >= plateau + 10.0)
        seen = zone & side_ok
        intended_m6 = minus6_hz(kind, s['family'], s['slope_db_oct'], s['hz'], fs)
        row = {'section': kind, 'intended': dict(s, minus_6db_hz=round(intended_m6, 1))}
        row['intended'].pop('kind')
        if plateau is not None:
            row['noise_plateau_db'] = round(plateau - ref, 1)        # relative to the passband level
        if np.count_nonzero(zone) < 8 or np.count_nonzero(seen) < 0.6 * np.count_nonzero(zone):
            row.update(verdict='noise_limited',
                       why=('less than 60%% of the skirt (%d to %d dB down the ideal slope) is 10 dB '
                            'above the noise in this capture%s: capture louder, or closer to the driver'
                            % (1, SKIRT_DEPTH_DB, '' if plateau is None else
                               ' (its stopband is flat at %+.0f dB re the passband)' % (plateau - ref))))
            rows.append(row)
            continue
        fits = fit_crossover(freqs, transfer, kind, s['hz'], fs, side & side_ok)
        if fits:
            fit = fits[0]
            m6 = minus6_hz(kind, fit['family'], fit['slope_db_oct'], fit['hz'], fs)
            row['measured'] = {'family': fit['family'], 'slope_db_oct': fit['slope_db_oct'],
                               'minus_6db_hz': round(m6, 1), 'rms_error_db': round(fit['rms_db'], 2)}
            row['corner_error_oct'] = round(math.log2(m6 / intended_m6), 3)
        excess = fine[seen]
        worst = int(np.argmax(excess))
        row['skirt_vs_slope_db'] = {'max': round(float(excess[worst]), 1),
                                    'max_at_hz': round(float(freqs[seen][worst]), 1),
                                    'median': round(float(np.median(excess)), 1)}
        if float(excess[worst]) >= SKIRT_SHALLOW_DB:
            row['verdict'] = 'shallow_skirt'
            outer = float(freqs[zone][0] if kind == 'hp' else freqs[zone][-1])
            inner = s['hz'] * 2.0 if kind == 'hp' else s['hz'] / 2.0
            band = (min(outer, inner), max(outer, inner))
            found, _rep = tunelib.fit_peq(freqs, dev0, band, n_bands_max=2, mask=side_ok & side,
                                          boost_mode='off', fit_smoothed=True, cut_seed_retry=True,
                                          lens='resolution', q_lim=(0.5, 4.0), local_cut_gate_db=1.0,
                                          fs=fs)
            found = [(float(F), float(Q), float(G)) for F, Q, G in found if G < 0.0]
            after = tunelib.lens_smooth(freqs, dev0 + tunelib.cascade_db(freqs, found, fs=fs),
                                        'resolution', trusted)[seen]
            row['advice'] = ('the skirt sits up to %+.1f dB above the ideal slope near %.0f Hz: bring it '
                             'down with the proposed cut%s (driver-local, cuts only), then re-capture '
                             'and check the junction (coherence, mmm-align)'
                             % (excess[worst], freqs[seen][worst], '' if len(found) == 1 else 's'))
            if found:
                row['after_cuts_max_db'] = round(float(np.max(after)), 1)
            else:
                row['advice'] = ('the skirt sits up to %+.1f dB above the ideal slope near %.0f Hz but no '
                                 'cut cleared the fitting gates: leave it, or steepen this section by '
                                 'hand in PC-Tool and re-capture'
                                 % (excess[worst], freqs[seen][worst]))
            cuts += [{'section': kind, 'f_hz': round(F, 1), 'q': round(Q, 2), 'gain_db': round(G, 2)}
                     for F, Q, G in found]
        elif float(np.median(excess)) <= SKIRT_STEEP_DB:
            row['verdict'] = 'falls_faster'
            row['advice'] = ('the driver falls faster than the slope it was given (median %+.1f dB): never '
                             'boost a skirt. If the sum dips at this junction, check alignment first '
                             '(mmm-align); if it still dips, move THIS corner about %.2f octave %s, by '
                             'hand in PC-Tool or with a confirmed crossover_freq edit in a file of its '
                             'own, and re-capture'
                             % (np.median(excess), abs(row.get('corner_error_oct', 0.0)),
                                'down' if kind == 'hp' else 'up'))
        else:
            row['verdict'] = 'on_slope'
        rows.append(row)
    out_target = getattr(args, 'out_target', None)
    if out_target:
        with open(out_target, 'w', encoding='utf-8') as fh:
            fh.write('* driver target: house curve plus the ideal acoustic slope of each crossover section\n')
            fh.write('* %s\n' % '; '.join('%s %s %d dB/oct at %g Hz' % (s['kind'].upper(), s['family'],
                                                                         s['slope_db_oct'], s['hz'])
                                           for s in sections))
            fh.write('* Freq(Hz) dB\n')
            fh.writelines('%.3f %.3f\n' % (f, d) for f, d in zip(freqs, target + np.maximum(ideal, -60.0)))
    return {'meta': {'capture': args.capture, 'afpx': getattr(args, 'afpx', None),
                     'channel': getattr(args, 'channel', None), 'dsp_sample_rate_hz': fs,
                     'target': args.target, 'floor': getattr(args, 'floor', None)},
            'passband_hz': [pass_lo, pass_hi], 'level_anchor_db': round(anchor, 2),
            'skirt_judged_to_db': -SKIRT_DEPTH_DB,
            'sections': rows,
            'proposal': {'cuts': cuts,
                         'rule': 'cuts only: a skirt is never boosted and no crossover is changed here'},
            'target_file': out_target,
            'notes': notes,
            'next_step': ('apply accepted cuts to this channel through plan/apply, re-capture the solo and '
                          'the pair, and confirm with coherence or mmm-align that the junction sum '
                          'improved; for the passband, propose --target <target_file> --fit-band %g %g '
                          'judges this driver against the same target' % (pass_lo, pass_hi))}


def xo_check_cmd(args):
    ch = _channel_from_args(args)
    fs = float(args.dsp_rate)
    freqs = measure.common_grid(15.0, min(20000.0, 0.45 * fs), 48)
    if not args.raw and not args.eq:
        raise ValueError('give --raw (crossover check) and/or --eq (PEQ check) with --xo')
    # Without a RAW capture (a tweeter must never play without its high-pass)
    # only the PEQ is checked: EQ minus XO needs no RAW.
    raw, sr = _load(args.raw or args.xo, freqs)
    xo, sx = _load(args.xo, freqs)
    live = sr & sx
    transfer = xo - raw
    pass_lo = ch['hp_hz'] or 20.0
    pass_hi = ch['lp_hz'] or 20000.0
    interior = live & (freqs >= pass_lo * 2 ** 0.75) & (freqs <= pass_hi / 2 ** 0.75)
    notes = []
    if np.count_nonzero(interior) < 8:
        interior = live & (freqs >= pass_lo) & (freqs <= pass_hi)
        notes.append('narrow passband: the level offset was taken across the whole passband')
    offset = float(np.median(transfer[interior]))
    transfer = transfer - offset
    raw_peak = float(np.max(capture_audit.smooth_oct(freqs, raw)[live]))
    xo_ref = float(np.median(capture_audit.smooth_oct(freqs, xo)[interior]))
    # Bins the XO capture holds above its noise: in-car stopbands fill with
    # movement noise, which would read as "no attenuation".
    trusted = live & (raw >= raw_peak - 40.0) & (capture_audit.smooth_oct(freqs, xo) >= xo_ref - 30.0)
    floor = _floor(getattr(args, 'floor', None), freqs)
    if floor is not None:
        quiet = np.isfinite(floor)
        trusted &= ~quiet | (capture_audit.smooth_oct(freqs, xo) >= np.where(quiet, floor, -np.inf) + 10.0)
    else:
        notes.append("no --floor given: where movement noise fills the XO capture's stopband the "
                     "fit can misread a corner (pass the session's band-limited solos)")
    sections = []
    wanted = {'both': ('hp', 'lp'), 'hp': ('hp',), 'lp': ('lp',)}[getattr(args, 'section', None) or 'both']
    for kind, hz, slope, idx in (('hp', ch['hp_hz'], ch.get('hp_slope_db_oct'), ch.get('hp_char_idx')),
                                 ('lp', ch['lp_hz'], ch.get('lp_slope_db_oct'), ch.get('lp_char_idx'))):
        if not hz or not args.raw or kind not in wanted:
            continue
        side = trusted & ((freqs <= math.sqrt(pass_lo * pass_hi)) if kind == 'hp'
                          else (freqs >= math.sqrt(pass_lo * pass_hi)))
        fits = fit_crossover(freqs, transfer, kind, hz, fs, side) if np.count_nonzero(side) >= 12 else []
        row = {'section': kind, 'stated_hz': hz, 'stated_slope_db_oct': slope,
               'pc_tool_characteristic_index': idx}
        if not fits:
            row.update(verdict='noise_limited', why='too few bins above the noise to fit')
            sections.append(row)
            continue
        fit = fits[0]
        family = 'LR' if slope and int(slope) % 12 == 0 else 'BW'
        stated_db = _section_db(freqs, kind, family, int(slope), hz, fs) if slope else None
        same_slope = [r for r in fits if slope and r['slope_db_oct'] == int(slope)]
        other_family = [r for r in fits if r['slope_db_oct'] == fit['slope_db_oct']
                        and r['family'] != fit['family']]
        m6 = minus6_hz(kind, fit['family'], fit['slope_db_oct'], fit['hz'], fs)
        s6 = minus6_hz(kind, family, slope, hz, fs) if slope else hz
        err_oct = math.log2(m6 / s6)
        row.update(measured={'family': fit['family'], 'slope_db_oct': fit['slope_db_oct'],
                             'hz': round(fit['hz'], 1), 'minus_6db_hz': round(m6, 1),
                             'rms_error_db': round(fit['rms_db'], 2)},
                   stated_minus_6db_hz=round(s6, 1), corner_error_oct=round(err_oct, 3))
        transition = side & (stated_db > -12.0) & (stated_db < -3.0) if stated_db is not None else None
        if transition is not None and np.count_nonzero(transition) >= 4 and                 float(np.median(transfer[transition])) > -1.0:
            row['verdict'] = 'not_applied'
            row['why'] = ('no attenuation in the band where the stated filter is already 3-12 dB '
                          'down: the section is off, bypassed, or the captures were swapped')
        elif fit['rms_db'] > 2.0:
            row['verdict'] = 'shape_unclear'
        elif abs(err_oct) > 1.0 / 6.0 + 1.0 / 48.0:      # 1/6 octave plus the fit grid
            row['verdict'] = 'corner_differs'
        elif same_slope and fit['slope_db_oct'] != int(slope) and                 same_slope[0]['rms_db'] - fit['rms_db'] > 0.5:
            row['verdict'] = 'slope_differs'
        else:
            row['verdict'] = 'matches'
        if other_family and other_family[0]['rms_db'] - fit['rms_db'] < 0.3:
            row['family_note'] = ('Linkwitz-Riley and Butterworth fit about equally well here: the '
                                  'family is not identified by this capture')
        sections.append(row)
    out = {'meta': {'afpx': args.afpx, 'channel': args.channel, 'raw': args.raw, 'xo': args.xo,
                    'stated': {k: ch[k] for k in ('hp_hz', 'hp_slope_db_oct', 'lp_hz', 'lp_slope_db_oct')},
                    'dsp_rate_hz': fs, 'passband_level_change_db': round(offset, 2)},
           'crossover': sections, 'notes': notes + [
               'XO minus RAW cancels the cabin only when both captures followed the same seat, path '
               'and playback level; the passband offset above is removed before fitting',
               'this reads what the DSP applied; it never writes a crossover. If a section '
               'differs, set it by hand in PC-Tool']}
    if args.eq:
        eq, se = _load(args.eq, freqs)
        live_eq = live & se
        bands = [tuple(b) for b in ch['peqs']]
        pred = tunelib.cascade_db(freqs, bands, fs=fs)
        for kind, F, Q, G in ch.get('shelves') or []:
            pred = pred + (tunelib.low_shelf_db(freqs, F, Q, G, fs=fs) if 'low' in kind.lower()
                           else tunelib.high_shelf_db(freqs, F, Q, G, fs=fs))
        meas = eq - xo
        quiet = live_eq & (np.abs(pred) < 0.2) & trusted
        meas_off = float(np.median(meas[quiet])) if np.count_nonzero(quiet) >= 8 else float(np.median(meas[live_eq]))
        meas = tunelib.erb_smooth(freqs, meas - meas_off)
        acts = live_eq & trusted & (np.abs(pred) >= 0.5)
        if np.count_nonzero(acts) < 8:
            out['eq'] = {'verdict': 'nothing_to_check', 'why': 'the stated PEQ bank changes less than 0.5 dB'}
        else:
            resid = float(np.sqrt(np.mean((meas[acts] - pred[acts]) ** 2)))
            moved = float(np.sqrt(np.mean(meas[acts] ** 2)))
            stated = float(np.sqrt(np.mean(pred[acts] ** 2)))
            tol = max(1.0, 2.0 * args.noise_db)
            verdict = ('not_applied' if moved < 0.35 * stated else
                       'matches' if resid <= tol else 'differs')
            out['eq'] = {'eq_capture': args.eq, 'stated_rms_change_db': round(stated, 2),
                         'measured_rms_change_db': round(moved, 2),
                         'residual_rms_db': round(resid, 2), 'tolerance_db': round(tol, 2),
                         'verdict': verdict,
                         'advice': {'matches': 'the DSP applied the PEQ bank the file states',
                                    'differs': 'what changed is not what the file states: check the '
                                               'loaded setup, the channel, and that the captures '
                                               'followed the same path',
                                    'not_applied': 'the EQ capture shows almost none of the stated '
                                                   'change: was the EQ bypassed or another setup '
                                                   'loaded?'}[verdict]}
    return out


# ------------------------------------------------------------------ C1
def listening_phon(capture_path, offset_db=0.0, programme="pink"):
    """C-weighted calibration and spectrum-based relative loudness."""
    dbc = measure.read_export_header(capture_path)['rew']['levels'].get('dbc')
    if dbc is not None:
        f, db, _, _ = measure.load_text_export(capture_path)
        return (loudness.equivalent_pink_level(f, db, dbc + offset_db, programme),
                'ERB equivalent flat pink level from %.1f dBC %+.1f dB offset' % (dbc, offset_db))
    raise ValueError('%s carries no calibrated dBC level note (REW RTA captures do): give '
                     '--listening-db instead' % capture_path)


def shelf_for(freqs, comp_db, fit_band=(30.0, 300.0), hz_choices=(80.0, 100.0, 125.0, 160.0),
              q=0.7, cap_db=6.0):
    """The low shelf (F, gain) that best matches a compensation curve over fit_band."""
    sel = (freqs >= fit_band[0]) & (freqs <= fit_band[1])
    best = None
    for hz in hz_choices:
        unit = tunelib.low_shelf_db(freqs, hz, q, 1.0)
        g = float(np.dot(unit[sel], comp_db[sel]) / max(np.dot(unit[sel], unit[sel]), 1e-9))
        g = float(np.clip(round(g * 4) / 4, -cap_db, cap_db))
        err = float(np.sqrt(np.mean((unit[sel] * g - comp_db[sel]) ** 2)))
        if best is None or err < best['fit_rms_db']:
            best = {'hz': hz, 'q': q, 'gain_db': g, 'fit_rms_db': round(err, 2)}
    return best


def listening_level_cmd(args):
    programme = getattr(args, 'programme', 'pink')
    if args.listening_db is not None and programme != 'pink':
        raise ValueError('music weighting needs a calibrated pink capture without --listening-db')
    if args.listening_db is not None:
        phon, how = float(args.listening_db), 'stated listening level %.1f dB' % args.listening_db
    elif args.capture:
        phon, how = listening_phon(args.capture, args.volume_offset_db, programme)
    else:
        raise ValueError('give --capture (with --volume-offset-db if you listen at another volume) '
                         'or --listening-db')
    ref = float(args.reference_phon)
    if not all(np.isfinite([phon, ref, args.max_db])) or args.max_db < 0 or min(phon, ref) < 1:
        raise ValueError('need finite positive levels and a non-negative shelf cap')
    freqs = measure.common_grid(20.0, 12500.0, 24)
    comp = loudness.compensation_db(freqs, phon, ref)
    notes = []
    for p, name in ((phon, 'listening'), (ref, 'reference')):
        if not loudness.in_valid_range(p):
            notes.append('%s level %.0f phon is outside ISO 226\'s 20-90 phon range: extrapolated'
                         % (name, p))
    shelf = shelf_for(freqs, comp, cap_db=args.max_db)
    rows = [{'hz': round(float(c), 1), 'compensation_db': round(float(x), 1)}
            for c, x in zip(capture_audit.THIRD_OCT, loudness.compensation_db(capture_audit.THIRD_OCT, phon, ref))
            if c <= 12500]
    air = min(1., args.max_db, max(0., round(float(np.mean(comp[freqs >= 9000]))*4)/4))
    out = {'meta': {'programme': programme, 'listening_phon': round(phon, 1), 'how': how, 'reference_phon': ref,
                    'model': 'ISO 226:2003 equal-loudness contours, relative to 1 kHz'},
           'compensation': rows,
           'voicing_option': {'low_shelf': shelf,
                              'optional_air_shelf': ({'hz': 10000, 'gain_db': air}
                                                     if phon < ref and air > 0 else None),
                              'half_strength_db': round(shelf['gain_db'] / 2 * 4) / 4,
                              'propose_voice': 'bass=%g' % shelf['gain_db'],
                              'voice_variants': '--bass-db %g %g --bass-hz %g' % (
                                  round(shelf['gain_db'] / 2 * 4) / 4, shelf['gain_db'], shelf['hz'])},
           'emma_plus_6db': {'bass_shift_db': round(float(np.mean(
               loudness.compensation_db([40.0, 63.0, 100.0], phon + 6.0, phon))), 1),
               'meaning': 'how much heavier the bass sounds when the same tune plays 6 dB louder '
                          '(negative = the bass gains relative to 1 kHz)'},
           'notes': notes + [
               'a model of an average listener: offer the full and half-strength shelves as blind, '
               'level-matched A/B variants (voice-variants, ab-make) -- your ears decide',
               'reference %.0f phon is the level the target is assumed voiced at; change it with '
               '--reference-phon' % ref,
               'Spectrum estimate is a flat pink equivalent proxy, not absolute phons. '
               'Direct --listening-db supplies the proxy manually. Music assumes -3 dB/oct above 1 kHz.']}
    if args.capture:
        f, s, _p, _c = measure.load_text_export(args.capture)
        lows = capture_audit.band_levels(f, s + args.volume_offset_db, capture_audit.THIRD_OCT[:8])
        thr = loudness.threshold_db(capture_audit.THIRD_OCT[:8])
        out['below_threshold_hz'] = [round(float(c), 1) for c, x, t in
                                     zip(capture_audit.THIRD_OCT[:8], lows, thr) if np.isfinite(x) and x < t]
        if out['below_threshold_hz']:
            out['notes'].append('at this level the %s Hz third-octaves of the capture are below the '
                                'hearing threshold: bass decisions there are inaudible at this volume'
                                % '/'.join('%g' % x for x in out['below_threshold_hz']))
    return out


# ------------------------------------------------------------------ C2
def masking_loss_db(margin_db):
    """Approximate loudness lost by music `margin_db` above masking noise: the
    noise's share of the band power. 0 dB margin -> 3 dB, -10 dB -> 10.4 dB.
    A simplification of partial loudness, used only to rank bands."""
    return 10.0 * np.log10(1.0 + 10.0 ** (-np.asarray(margin_db, dtype=float) / 10.0))


def road_noise_cmd(args):
    fn, sn, _p, _c = measure.load_text_export(args.noise)
    fm, sm, _p, _c = measure.load_text_export(args.music)
    centres = capture_audit.THIRD_OCT[capture_audit.THIRD_OCT <= 10000]
    noise = capture_audit.band_levels(fn, sn, centres)
    music = capture_audit.band_levels(fm, sm + args.listening_offset_db, centres)
    programme = getattr(args, 'programme', 'pink')
    music += loudness.programme_tilt(centres, programme)
    if not np.isfinite(args.max_db) or args.max_db < 0:
        raise ValueError('need a finite non-negative shelf cap')
    margin = music - noise
    bass = (centres >= 24.) & (centres <= 400.)
    if not np.all(np.isfinite(margin[bass])):
        raise ValueError('road-noise needs matching music and noise bands across 25-400 Hz')
    spread = loudness.excitation_pattern(centres, noise)
    spread_margin = music - spread
    # Compressed power difference between mixture and masker, relative
    # to music alone. This is a ranking proxy, not a calibrated dB loss.
    ratio = 10**(np.clip(-spread_margin, -120., 80.)/10.)
    partial = (1 + ratio)**.3 - ratio**.3
    loss = np.where(np.isfinite(margin), masking_loss_db(margin), 0.0)
    loss = np.minimum(loss, 6.0)
    freqs = measure.common_grid(20.0, 10000.0, 24)
    spread_loss = np.minimum(6., masking_loss_db(spread_margin))
    loss_f = np.interp(np.log10(freqs), np.log10(centres), np.nan_to_num(spread_loss))
    lo_shelf = shelf_for(freqs, loss_f, fit_band=(25.0, 400.0), hz_choices=(100.0, 150.0, 200.0, 300.0),
                         cap_db=args.max_db)
    rows = [{'hz': round(float(c), 1), 'music_db': None if not np.isfinite(m) else round(float(m), 1),
             'road_noise_db': None if not np.isfinite(n) else round(float(n), 1),
             'margin_db': None if not np.isfinite(g) else round(float(g), 1),
             'masking_loss_db': round(float(x), 1) if np.isfinite(g) else None}
            for c, m, n, g, x in zip(centres, music, noise, margin, loss)]
    for row, excitation, retained, estimate in zip(rows, spread, partial, spread_loss):
        row.update(excitation_proxy_db=round(float(excitation), 2) if np.isfinite(excitation) else None,
                   partial_loudness_fraction=round(float(retained), 3) if np.isfinite(retained) else None,
                   spread_loss_proxy_db=round(float(estimate), 3) if np.isfinite(estimate) else None)
    lower = (centres >= 150) & (centres <= 320)
    remaining = spread_loss[lower] - tunelib.low_shelf_db(
        centres[lower], lo_shelf['hz'], lo_shelf['q'], lo_shelf['gain_db'])
    extra = min(1.5, args.max_db-lo_shelf['gain_db'], round(float(np.mean(remaining))*4)/4)
    masked = [r['hz'] for r in rows if r['margin_db'] is not None and r['margin_db'] < 6.0]
    hdr = measure.read_export_header(args.noise)['rew']
    spread_masked = [round(float(c), 1) for c, g in zip(centres, spread_margin)
                     if np.isfinite(g) and g < 6.]
    return {'meta': {'noise': args.noise, 'music': args.music,
                     'listening_offset_db': args.listening_offset_db,
                     'noise_dba': hdr['levels'].get('dba'),
                     'programme': programme,
                     'model': 'Asymmetric Bark masker envelope and compressed power proxy. '
                              'Music assumes -3 dB/oct above 1 kHz on a pink capture.'},
            'bands': rows, 'masked_bands_hz': masked, 'spread_masked_bands_hz': spread_masked,
            'parked_variant': {'label': 'Parked SQ', 'changes': []},
            'driving_variant': {'low_shelf': lo_shelf, 'label': 'Highway Driving',
                                'optional_bell': ({'hz': 220, 'q': .8, 'gain_db': extra}
                                                  if extra >= .5 else None),
                                'voice_variants': '--bass-db %g --bass-hz %g' % (lo_shelf['gain_db'], lo_shelf['hz'])},
            'notes': [
                'Compare at matched loudness. Optional bell is a listening suggestion only and '
                'is excluded from the shelf command. Verify gain headroom first.',
                'voicing, not correction: write it as a separate variant file for a second preset '
                '(voice-variants --confirm), never into the tune you voiced parked',
                'choose between the parked and driving presets by blind A/B ON THE ROAD, switched '
                'by a passenger or the DSP remote at a stop -- never by the driver while moving',
                'the road-noise capture must be made by a passenger holding the mic, system off, '
                'at your usual cruising speed and road surface',
                'levels above the hearing-safety limits are not a goal: this rebalances the bass '
                'the noise masks, it may increase overall level',
                'apply road-noise bass lifts identically across both subwoofer and front midbass '
                'channels (linked low shelf, or --allow-peq-shelf-fallback when Helix Slot 0 is '
                'occupied) rather than boosting the subwoofer alone, which shifts the acoustic '
                'crossover upward and pulls bass rearward',
                'leave treble flat on the first driving pass; if highway volume exposes 2-5 kHz '
                'fatigue, trial a gentle -1.0 dB high shelf around 3-4 kHz as a separate '
                'daily-driving comparison']}


# ------------------------------------------------------------------ C3
KNOBS = ('bass', 'treble', 'presence', 'height', 'distance')
_VARIANT_RE = re.compile(r'(bass|treble|presence|height|distance)([+-]\d+(?:\.\d+)?)dB', re.I)


def knobs_for(path, manifest_cache=None, manual=None, base=None):
    """Voicing knob vector of a tune file: from a manual mapping, the
    voice_variants.json manifest beside it, its variant file name, or zero for
    the base tune. None if unknown."""
    norm = os.path.normcase(os.path.abspath(path))
    for key, vec in (manual or {}).items():
        if os.path.normcase(os.path.abspath(key)) == norm:
            return vec
    if base and os.path.normcase(os.path.abspath(base)) == norm:
        return {k: 0.0 for k in KNOBS}
    man = os.path.join(os.path.dirname(path), 'voice_variants.json')
    if os.path.isfile(man):
        cache = manifest_cache if manifest_cache is not None else {}
        if man not in cache:
            with open(man, encoding='utf-8') as fh:
                cache[man] = json.load(fh)
        for row in cache[man].get('variants', []):
            if os.path.normcase(os.path.abspath(row.get('file', ''))) == norm:
                return {k: float(row.get('knobs', {}).get(k, 0.0)) for k in KNOBS}
    m = _VARIANT_RE.search(os.path.basename(path))
    if m:
        vec = {k: 0.0 for k in KNOBS}
        vec[m.group(1).lower()] = float(m.group(2))
        return vec
    return None


def load_preference_context(path):
    with open(path, encoding='utf-8-sig') as fh:
        context = json.load(fh)
    if not isinstance(context,dict) or set(context)-{'genre'} != {'listener','baseline_sha256','level_db','environment'}:
        raise ValueError('preference context needs listener, baseline_sha256, level_db, environment')
    if 'genre' in context and (not isinstance(context['genre'],str) or not context['genre'].strip()):
        raise ValueError('genre must be a nonempty listening label')
    if not isinstance(context['listener'], str) or not context['listener'].strip():
        raise ValueError('context listener must be nonempty')
    if not isinstance(context['baseline_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', context['baseline_sha256']):
        raise ValueError('context baseline_sha256 must be the baseline tune SHA-256')
    level = context['level_db']
    if isinstance(level, bool) or not isinstance(level, (int, float)) or not np.isfinite(level):
        raise ValueError('context level_db must be a finite listening SPL')
    if context['environment'] not in ('parked', 'driving'):
        raise ValueError('context environment must be parked or driving')
    return context


def verify_context_sources(context, sources):
    import hashlib
    def digest(path):
        with open(path, 'rb') as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    for source in sources.values():
        if not os.path.isfile(source):
            raise ValueError('context source is missing')
        if digest(source) == context['baseline_sha256']:
            continue
        manifest = os.path.join(os.path.dirname(source), 'voice_variants.json')
        if not os.path.isfile(manifest):
            raise ValueError('context variant needs a source-bound voice manifest')
        with open(manifest, encoding='utf-8') as fh:
            variants = json.load(fh).get('variants', [])
        row = next((r for r in variants if os.path.normcase(os.path.abspath(r['file'])) == os.path.normcase(os.path.abspath(source))), None)
        if not row or row.get('base_sha256') != context['baseline_sha256'] or row.get('file_sha256') != digest(source):
            raise ValueError('variant or baseline hash does not match listening context')
    return True


def _trials(logs, manual, base, context=None, verified_only=False):
    trials, skipped = [], []
    cache = {}
    contexts = set()
    seen = set()
    for log_path in logs:
        with open(log_path, encoding='utf-8') as fh:
            entries = json.load(fh)
        for e in entries:
            identity = e.get('run_id') or json.dumps(e, sort_keys=True)
            if identity in seen:
                skipped.append('duplicate listening run')
                continue
            seen.add(identity)
            entry_context = e.get('context')
            if context is not None and entry_context != context:
                skipped.append('different or unknown listening context')
                continue
            contexts.add(json.dumps(entry_context, sort_keys=True))
            if context is None and len(contexts) > 1:
                raise ValueError('A/B logs mix listening contexts; select one with --context')
            if verified_only and context is not None and not e.get('context_verified'):
                skipped.append('unverified listening context provenance')
                continue
            if e.get('sham') or e.get('level_matched') is False or e.get('blinded') is False:
                skipped.append('sham, sighted or level-mismatched comparison')
                continue
            src = e.get('sources') or {}
            reveal = e.get('reveal') or {}
            counts = e.get('counts') or {}
            if not ('A' in src and 'B' in src):
                skipped.append('entry without sources')
                continue
            if verified_only and context is not None:
                ka, kb = (e.get('stimulus_knobs', {}).get(x) for x in ('A', 'B'))
            else:
                ka, kb = (knobs_for(src[x], cache, manual, base) for x in ('A', 'B'))
            if ka is None or kb is None:
                skipped.append('%s vs %s: knob values unknown' % (os.path.basename(src['A']),
                                                                   os.path.basename(src['B'])))
                continue
            wins = {'A': 0, 'B': 0}
            for lab, n in counts.items():
                if lab in reveal:
                    wins[reveal[lab]] += int(n)
            if wins['A'] + wins['B'] == 0:
                continue
            trials.append((ka, kb, wins['A'], wins['B']))
    return trials, skipped


def fit_preferences(trials, knobs=KNOBS, prior_sd=1.0, n_draws=4000, seed=0):
    """Bradley-Terry with a concave quadratic utility per knob:
    u(x) = sum_k b_k x_k - c_k x_k^2,  P(A preferred) = logistic(u(A) - u(B)).
    MAP fit with Gaussian priors (b ~ N(0, prior_sd), c ~ N(0.15, 0.15),
    c >= 0.02), then a Laplace approximation for the uncertainty of each
    knob's preferred value b/(2c)."""
    from scipy import optimize
    active = [k for k in knobs if any(t[0][k] != t[1][k] for t in trials)]
    if not active:
        return None
    X = []
    for ka, kb, na, nb in trials:
        lin = [ka[k] - kb[k] for k in active]
        quad = [-(ka[k] ** 2 - kb[k] ** 2) for k in active]
        X.append((lin + quad, na, nb))
    m = len(active)
    mu = np.array([0.0] * m + [0.15] * m)
    sd = np.array([prior_sd] * m + [0.15] * m)

    def nlp(theta):
        total = np.sum(((theta - mu) / sd) ** 2) / 2.0
        for x, na, nb in X:
            z = float(np.dot(theta, x))
            total += na * np.logaddexp(0.0, -z) + nb * np.logaddexp(0.0, z)
        return total

    bounds = [(None, None)] * m + [(0.02, None)] * m
    res = optimize.minimize(nlp, mu, method='L-BFGS-B', bounds=bounds)
    theta = res.x
    H = np.diag(1.0 / sd ** 2)
    for x, na, nb in X:
        x = np.asarray(x)
        pz = 1.0 / (1.0 + math.exp(-float(np.dot(theta, x))))
        H += (na + nb) * pz * (1 - pz) * np.outer(x, x)
    cov = np.linalg.inv(H)
    rng = np.random.default_rng(seed)
    draws = rng.multivariate_normal(theta, cov, n_draws)
    out = {}
    for i, k in enumerate(active):
        b, c = draws[:, i], np.maximum(draws[:, m + i], 0.02)
        opt = np.clip(b / (2 * c), -6.0, 6.0)
        lo, med, hi = np.percentile(opt, [10, 50, 90])
        tested = sorted({t[0][k] for t in trials} | {t[1][k] for t in trials})
        out[k] = {'preferred_db': round(float(theta[i] / (2 * max(theta[m + i], 0.02))), 2),
                  'interval_80_db': [round(float(lo), 2), round(float(hi), 2)],
                  'median_db': round(float(med), 2), 'tested_db': tested}
    return out


def prefs_cmd(args):
    manual = {}
    for item in args.knobs or []:
        path, _, spec = item.partition('=')
        vec = {k: 0.0 for k in KNOBS}
        for part in filter(None, spec.split(',')):
            k, _, v = part.partition(':')
            if k.strip().lower() not in KNOBS:
                raise ValueError('--knobs knob must be one of %s (got %r)' % (', '.join(KNOBS), k))
            vec[k.strip().lower()] = float(v)
        manual[path] = vec
    context = load_preference_context(args.context) if getattr(args, 'context', None) else None
    trials, skipped = _trials(args.log, manual, args.base, context, verified_only=True)
    if not trials:
        raise ValueError('no logged A/B has known knob values (%s). Run voice-variants, ab-make and '
                         'ab-result first, or map files with --knobs PATH=bass:1,treble:0'
                         % ('; '.join(skipped[:3]) or 'empty log'))
    fit = fit_preferences(trials)
    if fit is None:
        raise ValueError('every logged pair has the same knob values: nothing to learn from')
    # Distinguish an interpolated optimum from a best guess outside
    # tested settings. A single recording block must not define the taste.
    for knob, result in fit.items():
        low, high = result['interval_80_db']
        tested = result['tested_db']
        active = [t for t in trials if t[0][knob] != t[1][knob]]
        result['informative_blocks'] = len(active)
        result['status'] = ('unverified_context' if not context else
                            'insufficient_blocks' if len(active) < 2 else
                            'extend_test' if low < min(tested) or high > max(tested)
                            or not min(tested) <= result['preferred_db'] <= max(tested) else
                            'within_tested_range')
    # Sensitivity to a single listening block. This is not an independent CI.
    if 3 <= len(trials) <= 64:
        fits = [fit_preferences(trials[:i]+trials[i+1:], n_draws=200) or {}
                for i in range(len(trials))]
        for knob, result in fit.items():
            values = [x[knob]['preferred_db'] for x in fits if knob in x]
            if values:
                result['leave_one_block_out_db'] = [min(values),max(values)]
            if result['status']=='within_tested_range' and (len(values)<len(trials) or min(values)<0<max(values)):
                result['status']='block_sensitive'
    decided = sum(t[2] + t[3] for t in trials)
    widest = max(fit, key=lambda k: fit[k]['interval_80_db'][1] - fit[k]['interval_80_db'][0])
    centre = fit[widest]['median_db']
    half = (fit[widest]['interval_80_db'][1] - fit[widest]['interval_80_db'][0]) / 2.0
    step = max(0.5, round(min(half, 3.0) * 4) / 4)
    tested = fit[widest]['tested_db']
    lo, hi = min(tested), max(tested)
    centre = float(np.clip(centre, lo, hi))
    pair = [round(max(lo-.5, centre-step)*4)/4, round(min(hi+.5, centre+step)*4)/4]
    return {'meta': {'logs': args.log, 'trials': len(trials), 'decided_choices': decided,
                     'context': context, 'context_scope': 'selected' if context else 'single context or legacy unverified',
                     'skipped': skipped},
            'preferences': fit,
            'next_test': {'knob': widest, 'variants_db': pair,
                          'voice_variants': '--%s-db %g %g' % (widest, pair[0], pair[1]),
                          'why': 'the %s preference is the least certain (80%% interval %s dB)'
                                 % (widest, fit[widest]['interval_80_db'])},
            'notes': ['a model of your blind choices: preferred values outside the range you tested '
                      'are extrapolations -- test them before trusting them',
                      'fewer than about 20 decided choices give wide intervals; keep testing'
                      if decided < 20 else 'confirm within-range estimates on held-out tracks before using --voice '
                                           'as a taste layer on the target']}
