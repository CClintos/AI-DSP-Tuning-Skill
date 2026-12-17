#!/usr/bin/env python3
"""Junction alignment across several mic positions, with a tone check.

`pipeline.py align` searches delay, polarity and the Helix Phase control on the
UPPER driver of one crossover pair, using timed solo captures of both drivers
taken at three or more mic positions on one timing reference. A candidate is
offered only when it

  1. improves the junction sum (tunelib.junction_sum_loss) at EVERY position,
     not on average -- the delay surface of a real car is periodic (one cycle
     at the crossover) and its optimum moves several samples between head
     positions 20 cm apart, so a single-position or mean optimiser picks
     reflection structure; and
  2. costs no level anywhere in the overlap: no third-octave of
     |lower + upper| over the whole overlap (default about 1-6 kHz for a
     2.6 kHz junction) may LOSE more than the tolerance. A lift is the
     cancellation being filled (|a + b| cannot exceed |a| + |b|); a loss is
     the trade a junction-only score hides. Built from a real case: a one-cycle
     tweeter delay improved the 1.8-3.6 kHz junction sum at all four positions
     of a Golf MK7 while taking 2-3 dB out of 1.26-2 kHz, where the tweeter's
     shallow acoustic skirt still overlaps the mid. Junction loss is weighted
     by |a||b| and cannot see that.

When together captures are given, the solo model is checked against them per
position; a model that misses by more than MODEL_TOL_DB holds every candidate
for review. Writes nothing: an accepted candidate goes through plan/apply.
"""
import numpy as np

import tunelib

MIN_POSITIONS = 3
MODEL_TOL_DB = 1.0          # rms |lower+upper| vs measured together, junction band
TONE_TOL_DB = 1.0           # mean third-octave change allowed over the tone band
TONE_POS_TOL_DB = 2.0       # largest third-octave change allowed at any one position
MIN_GAIN_DB = 0.1           # junction-sum gain every position must reach


def third_octave_change(freqs, lower, upper, H, band):
    """[(centre_hz, dB change of |lower + upper*H|^2 vs |lower + upper|^2)]
    in third-octave power bands across `band`."""
    f = np.asarray(freqs, dtype=float)
    new = np.abs(lower + upper * H) ** 2
    old = np.abs(lower + upper) ** 2
    out = []
    lo = float(band[0])
    while lo * 2 ** (1 / 3.0) <= band[1] * 1.0001:
        hi = lo * 2 ** (1 / 3.0)
        sel = (f >= lo) & (f < hi)
        if np.any(sel) and np.sum(old[sel]) > 0:
            out.append((round(float(np.sqrt(lo * hi)), 1),
                        float(10 * np.log10(np.sum(new[sel]) / np.sum(old[sel])))))
        lo = hi
    return out


def default_candidates(crossover_hz, fs, max_delay_ms=None, delay_step_samples=1, joint=False):
    """Delay up to one crossover period either way (in DSP samples), polarity,
    and every Phase-control step. Each: (label, chain_response kwargs)."""
    period_ms = 1000.0 / float(crossover_hz)
    span = period_ms if max_delay_ms is None else float(max_delay_ms)
    n = int(np.floor(span * fs / 1000.0))
    out = [('invert', {'invert': True})]
    for s in range(-n, n + 1, max(1, int(delay_step_samples))):
        if s:
            out.append(('delay %+d samples (%+.3f ms)' % (s, 1000.0 * s / fs),
                        {'delay_ms': 1000.0 * s / fs}))
    step = tunelib.HELIX_PHASE_STEP_DEG
    for k in range(1, int(round(tunelib.HELIX_PHASE_MAX_DEG / step)) + 1):
        a = k * step
        out.append(('phase %.3f deg' % a, {'phase_deg': a, 'phase_reference_hz': float(crossover_hz)}))
    if joint:
        # Bound the extra search to a sample-snapped eighth-period grid.
        rotations = [(label,kw) for label,kw in out if 'delay_ms' not in kw]
        for samples in sorted(set(np.rint(np.linspace(-n,n,17)).astype(int))-{0}):
            ms = 1000.*samples/fs
            for label,kw in rotations:
                out.append(('%s and delay %+d samples' % (label,samples),dict(kw,delay_ms=float(ms))))
    return out


def direct_response(path,f):
    import decay
    x,rate,start = decay._mdat_ir(path)
    if max(f)>=rate/2 or not np.isfinite(x).all() or not np.isfinite(start):
        raise ValueError('invalid or insufficient timed impulse for direct alignment')
    db,phase = decay.fdw_response(x,rate,f,cycles=8.,t0_s=start)
    return 10**(db/20)*np.exp(1j*np.deg2rad(phase))


def model_check(freqs, lower, upper, together, band):
    """rms dB of |lower + upper| against the measured together capture."""
    f = np.asarray(freqs, dtype=float)
    sel = (f >= band[0]) & (f <= band[1]) & (np.abs(together) > 0)
    if not np.any(sel):
        return None
    err = 20 * np.log10(np.maximum(np.abs(lower[sel] + upper[sel]), 1e-12) / np.abs(together[sel]))
    return float(np.sqrt(np.mean(err ** 2)))


def align(freqs, positions, crossover_hz, fs, junction_band=None, tone_band=None,
          candidates=None, labels=None, direct=None, joint=False):
    """positions: [{'lower': complex, 'upper': complex, 'together': complex or None}].
    Returns the report dict (accepted candidates first, best mean gain first)."""
    if len(positions) < MIN_POSITIONS:
        raise ValueError('align needs timed captures from at least %d mic positions (got %d): '
                         'at one position a delay optimum cannot be told from reflection '
                         'structure' % (MIN_POSITIONS, len(positions)))
    fc = float(crossover_hz)
    jb = tuple(junction_band) if junction_band else (fc / 1.5, fc * 1.4)
    tb = tuple(tone_band) if tone_band else (fc / 2.6, fc * 2.3)
    f = np.asarray(freqs, dtype=float)
    labels = labels or ['position %d' % (i + 1) for i in range(len(positions))]
    models, held = [], False
    for lab, p in zip(labels, positions):
        rms = None if p.get('together') is None else model_check(f, p['lower'], p['upper'], p['together'], jb)
        if rms is not None and rms > MODEL_TOL_DB:
            held = True
        models.append({'position': lab, 'model_rms_db': None if rms is None else round(rms, 2)})
    base = [tunelib.junction_sum_loss(f, p['lower'], p['upper'], jb)['average_db'] for p in positions]
    if direct is not None and len(direct)!=len(positions):
        raise ValueError('direct and full windows must cover the same positions')
    rows = []
    for name, kw in (candidates or default_candidates(fc, fs, joint=joint)):
        H = tunelib.chain_response(f, fs=fs, **kw)
        gains = [tunelib.junction_sum_loss(f, p['lower'], p['upper'] * H, jb)['average_db'] - b
                 for p, b in zip(positions, base)]
        tones = [third_octave_change(f, p['lower'], p['upper'], H, tb) for p in positions]
        centres = [c for c, _ in tones[0]]
        per_band = np.array([[d for _, d in t] for t in tones])
        mean_tone = per_band.mean(axis=0)
        # A lift is cancellation being filled (|a+b| can never exceed |a|+|b|);
        # a LOSS anywhere in the overlap is the trade that must not happen.
        dev_mean = np.minimum(mean_tone, 0.0)
        dev_pos = np.minimum(per_band, 0.0)
        worst_mean = float(np.max(np.abs(dev_mean))) if len(centres) else 0.0
        worst_pos = float(np.max(np.abs(dev_pos))) if per_band.size else 0.0
        reasons = []
        if min(gains) < MIN_GAIN_DB:
            reasons.append('junction sum not better at every position (worst %+.2f dB)' % min(gains))
        if worst_mean > TONE_TOL_DB:
            i = int(np.argmax(np.abs(dev_mean)))
            reasons.append('takes level out of the overlap: %+.1f dB at %g Hz on average' % (mean_tone[i], centres[i]))
        elif worst_pos > TONE_POS_TOL_DB:
            reasons.append('takes up to %.1f dB out of the overlap at one position' % worst_pos)
        if not reasons and direct is not None:
            check = align(f,direct,fc,fs,jb,tb,candidates=[(name,kw)])
            if not check['offered']:
                reasons.append('failed 8-cycle direct-window cross-check')
        rows.append({'candidate': name, 'change': kw,
                     'junction_gain_db': [round(g, 2) for g in gains],
                     'mean_gain_db': round(float(np.mean(gains)), 2),
                     'tone_change_db': {('%g' % c): round(float(d), 2) for c, d in zip(centres, mean_tone)},
                     'worst_tone_change_db': round(max(worst_mean, worst_pos), 2),
                     'verdict': 'reject' if reasons else ('review' if held else 'offer'),
                     'reasons': reasons})
    rows.sort(key=lambda r: (r['verdict'] == 'reject', -r['mean_gain_db']))
    offered = [r for r in rows if r['verdict'] != 'reject']
    return {'meta': {'crossover_hz': fc, 'dsp_sample_rate_hz': fs, 'junction_band_hz': list(jb),
                     'tone_band_hz': list(tb), 'positions': labels,
                     'convention': 'delay, polarity and Phase control apply to the UPPER channel'},
            'model_check': models,
            'current_junction_loss_db': [round(b, 2) for b in base],
            'verdict': ('no change: nothing improves every position without taking level out of the overlap'
                        if not offered else
                        ('%s (held for review: the solo model misses the together capture)'
                         % offered[0]['candidate'] if held else
                         'offer %s, then re-measure and blind A/B' % offered[0]['candidate'])),
            'offered': offered[:5],
            'best_rejected': [r for r in rows if r['verdict'] == 'reject'][:5],
            'notes': ['a channel hands over twice: re-check its other junction with any delay '
                      'you carry to it',
                      'a delay on one side also moves that side\'s left/right timing: apply the '
                      'same change to both sides unless the image is being moved on purpose',
                      'above about 1 kHz full-window phase is cabin-dominated: run once more with '
                      'direct-sound (decay.py fdw) exports and keep only what passes both']}


def _selftest():
    fs = 96000.0
    f = np.geomspace(500.0, 8000.0, 800)
    xo = 2600.0
    lp = tunelib.crossover_H(f, 'lp', 'LR', 24, xo, fs=fs)
    hp = tunelib.crossover_H(f, 'hp', 'LR', 24, xo, fs=fs)
    # Three positions where the upper driver arrives 0.10 ms early (plus small
    # position-dependent ripple): a +0.10 ms delay must be offered.
    pos = []
    for k, rip in enumerate((0.0, 0.02, -0.02)):
        early = np.exp(2j * np.pi * f * (0.10 + rip * 0.1) / 1000.0)
        pos.append({'lower': lp, 'upper': hp * early, 'together': lp + hp * early})
    rep = align(f, pos, xo, fs)
    best = rep['offered'][0]
    assert best['change'].get('delay_ms') is not None, best
    assert abs(best['change']['delay_ms'] - 0.10) < 0.03, best
    # Aligned pair: nothing is offered.
    rep2 = align(f, [{'lower': lp, 'upper': hp, 'together': None}] * 3, xo, fs)
    assert not rep2['offered'], rep2['offered'][:1]
    # Fewer than three positions is refused.
    try:
        align(f, pos[:2], xo, fs)
    except ValueError:
        pass
    else:
        raise AssertionError('two positions accepted')
    print('align selftest: ok')


if __name__ == '__main__':
    _selftest()
