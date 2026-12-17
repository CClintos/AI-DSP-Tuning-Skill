"""bassopt.py -- the sub, the left midbass and the right midbass solved TOGETHER.

Below about 200 Hz three sources overlap in a car: the sub and both door
drivers. Aligning them pair by pair leaves the third to chance, and a setting
that sums well at one mic spot can cancel a hand's width away. This module
takes each source's complex response at several FIXED mic positions (timed
sweeps on one timing reference) and searches the phase tools in the order of
the crossover action-ladder -- polarity, delay, then one all-pass -- for the
setting where the three add closest to their in-phase maximum at every
position. The simplest rung that gets within KEEP_SIMPLER_DB of the best is
recommended.

It writes nothing and proposes no EQ: enter the change by hand, re-capture,
and only then cut what is left (never a phase change and a PEQ in one pass).
Crossover alternatives are reported when the current sections are given and
are never written.

What is scored (dB, lower is better), over the band at every position:
  sum_loss     mean level below the in-phase maximum (0 = a perfect sum)
  worst_band   the third-octave band that loses most
  spatial      how much the summed level differs between mic positions
  hole         how far the position-averaged response dips below the target's
               shape once level and tilt are taken out (a hole cannot be
               equalised; a peak can be cut later, and level and tilt are
               channel-gain decisions, not alignment ones)
  score = sum_loss + 0.5 * worst_band + 0.5 * spatial + 0.5 * hole
The weights are a judgement, kept here in one place. Tested on synthetic
sources with known answers; not yet run on a car.
"""
import math
import os

import numpy as np

import measure
import tunelib

BAND = (40.0, 200.0)
DELAY_STEP_MS = 0.25                    # coarse grid; the winner is refined to one DSP sample
APF_F0 = (50.0, 63.0, 80.0, 100.0, 125.0, 160.0, 200.0)
APF_Q = (0.5, 0.7, 1.0, 1.4, 2.0)
W_WORST, W_SPATIAL, W_HOLE = 0.5, 0.5, 0.5
KEEP_SIMPLER_DB = 0.2                   # a more complex rung must beat a simpler one by this
MIN_GAIN_DB = 0.3                       # below this nothing is worth entering
LOSS_CAP_DB = 20.0                      # one deep null must not outvote the band
LADDER = ('now', 'polarity', 'delay', 'delay_polarity', 'channel_phase', 'allpass')


def overlap_lag(f, mids, sub):
    """Energy-weighted group delay difference in ms at each seat.

    Uses the same overlap weight on both branches so common flight time
    and identical crossover phase cancel. A cycle ambiguity at a single
    frequency is resolved only by the slope across adjacent bins.
    """
    w = np.abs(sub*mids)*np.gradient(f)
    if np.any(w.sum(axis=1)<=0):
        raise ValueError('no shared sub and midbass energy')
    phase = np.unwrap(np.angle(sub*mids.conj()),axis=1)
    gd = -1000*np.gradient(phase,2*np.pi*f,axis=1)
    return (w*gd).sum(axis=1)/w.sum(axis=1)


def unilateral_delay_ms(hz,q,fs):
    f = np.geomspace(500,4000,257)
    h = tunelib.allpass_H(f,hz,q,2,fs)
    return float(np.max(np.abs(tunelib.interaural_group_delay_ms(f,h))))


def band_matrix(freqs, band):
    """(centres, W): each row of W averages the bins of one third-octave band."""
    half = 2.0 ** (1.0 / 6.0)
    centres, rows = [], []
    c = band[0] * half
    while c / half < band[1] * 0.999:
        sel = (freqs >= c / half) & (freqs < c * half)
        if np.any(sel):
            centres.append(c)
            rows.append(sel / float(np.count_nonzero(sel)))
        c *= 2.0 ** (1.0 / 3.0)
    if not rows:
        raise ValueError('the band holds no third-octave band on this frequency axis')
    return np.array(centres), np.array(rows, dtype=float)


def _holes(dev, x):
    """RMS of what lies BELOW a straight line through each row of dev (dB per
    third-octave band against x = log2 of the band centre). The line is
    fitted twice, the second time without bands more than 1 dB under the
    first, so a hole does not pull its own baseline down. Level and tilt are
    removed on purpose: a response that is merely tilted against the target
    is a gain question, and without this a crossover gap that happened to
    tilt the bass the target's way scored better than no gap."""
    def line(w):
        s0, s1, s2 = w.sum(axis=1), (w * x).sum(axis=1), (w * x * x).sum(axis=1)
        t0, t1 = (w * dev).sum(axis=1), (w * x * dev).sum(axis=1)
        det = s0 * s2 - s1 * s1
        ok = det > 1e-9
        slope = np.where(ok, (s0 * t1 - s1 * t0) / np.where(ok, det, 1.0), 0.0)
        level = (t0 - slope * s1) / np.maximum(s0, 1e-9)
        return dev - (level[:, None] + slope[:, None] * x[None, :])
    first = line(np.ones_like(dev))
    keep = (first >= -1.0).astype(float)
    enough = keep.sum(axis=1) >= 3
    res = np.where(enough[:, None], line(np.where(enough[:, None], keep, 1.0)), first)
    return np.sqrt((np.minimum(res, 0.0) ** 2).mean(axis=1))


def score_batch(mids, subs, coherent, target, W, x=None):
    """Score K candidates at once.

    mids [P, B]: left + right after their own transfer; subs [K, P, B]: the
    sub after each candidate's transfer; coherent [P, B]: the three
    magnitudes added (the in-phase maximum); target [B]; W from band_matrix.
    Returns arrays of length K."""
    mag = np.maximum(np.abs(mids[None, :, :] + subs), 1e-12)
    loss = np.minimum(20.0 * np.log10(coherent[None] / mag), LOSS_CAP_DB)
    loss_f = loss.mean(axis=1)
    band_loss = loss_f @ W.T
    level = 20.0 * np.log10(mag)
    spatial = level.std(axis=1).mean(axis=1) if mag.shape[1] > 1 else np.zeros(mag.shape[0])
    mean_db = 10.0 * np.log10((mag ** 2).mean(axis=1))
    dev = (mean_db - target[None]) @ W.T
    hole = _holes(dev, np.arange(W.shape[0], dtype=float) / 3.0 if x is None else x)
    sum_loss, worst = loss_f.mean(axis=1), band_loss.max(axis=1)
    return {'score': sum_loss + W_WORST * worst + W_SPATIAL * spatial + W_HOLE * hole,
            'sum_loss': sum_loss, 'worst': worst, 'worst_band': band_loss.argmax(axis=1),
            'spatial': spatial, 'hole': hole, 'level': mean_db.mean(axis=1)}


def _transfer(f, S, L, R, setting, fs):
    """(mids, sub) in-band after one setting's polarity, delay and all-pass."""
    ap = setting.get('allpass')
    A = tunelib.allpass_H(f, ap['f_hz'], ap['q'], 2, fs) if ap else None
    sub = S * (A if ap and ap['on'] == 'sub' else 1.0)
    if setting.get('phase_deg'):
        sub = sub * tunelib.helix_phase_rotation_H(f,setting['phase_deg'],setting['reference_hz'],fs)
    mids = L * (A if ap and ap['on'] == 'left' else 1.0) + R * (A if ap and ap['on'] == 'right' else 1.0)
    pol = -1.0 if setting['sub_polarity'] == 'inverted' else 1.0
    rot = np.exp(-2j * np.pi * f * setting['sub_delay_samples'] / fs)
    return mids, pol * sub * rot[None, :]


def evaluate(f, S, L, R, setting, target, W, fs, centres):
    """Every metric for one setting, as plain numbers."""
    mids, sub = _transfer(f, S, L, R, setting, fs)
    coherent = np.abs(S) + np.abs(L) + np.abs(R)
    r = score_batch(mids, sub[None], coherent, target, W)
    return {'overlap_lag_ms':overlap_lag(f,mids,sub).round(3).tolist(),
            'score_db': round(float(r['score'][0]), 3), 'sum_loss_db': round(float(r['sum_loss'][0]), 3),
            'worst_band_loss_db': round(float(r['worst'][0]), 3),
            'worst_band_hz': round(float(centres[int(r['worst_band'][0])]), 1),
            'spatial_std_db': round(float(r['spatial'][0]), 3), 'hole_db': round(float(r['hole'][0]), 3),
            'mean_level_db': round(float(r['level'][0]), 2)}


def _setting(samples, inverted, allpass, fs):
    return {'sub_delay_samples': int(samples), 'sub_delay_ms': round(1000.0 * samples / fs, 3),
            'sub_polarity': 'inverted' if inverted else 'normal', 'allpass': allpass}


def search(f, S, L, R, target, W, fs, max_delay_ms=10.0, allpass=True, phase_ref=None):
    """Best setting per rung of the ladder: {rung: (setting, score)}.

    S, L, R are [positions, bins] complex, in-band. The sub's delay is
    relative: negative means every OTHER channel gets that delay. Left and
    right midbass keep their own timing, so the image above the band is not
    touched; an all-pass goes on at most one of the three sources."""
    coherent = np.abs(S) + np.abs(L) + np.abs(R)
    n = int(round(max_delay_ms / DELAY_STEP_MS))
    coarse = np.arange(-n, n + 1) * (DELAY_STEP_MS / 1000.0)
    fine = int(math.ceil(DELAY_STEP_MS / 1000.0 * fs))

    if not np.isfinite([fs,max_delay_ms]).all() or fs<=8000 or not 0<=max_delay_ms<=100:
        raise ValueError('invalid DSP rate or delay span')
    original = np.abs(overlap_lag(f,L+R,S))
    def best_delay(mids, sub, pol, taus):
        rot = np.exp(-2j * np.pi * f[None, :] * taus[:, None])
        r = score_batch(mids, pol * sub[None] * rot[:, None, :], coherent, target, W)
        # A practically identical narrowband sum can be one cycle late.
        # Exclude candidates that add >5 ms of mismatch at ANY position.
        lags = np.abs(overlap_lag(f,mids,sub)[None,:]+1000*taus[:,None])
        r['score'][np.any(lags>original+5.,axis=1) | (abs(taus)>max_delay_ms/1000)] = np.inf
        k = int(np.argmin(r['score'] + 1e-4 * np.abs(taus) * 1000.0))
        return float(taus[k]), float(r['score'][k])

    def solve(mids, sub, pols, taus=None):
        best = None
        for pol in pols:
            tau, _s = best_delay(mids, sub, pol, coarse if taus is None else taus)
            centre = int(round(tau * fs))
            tau, s = best_delay(mids, sub, pol, (centre + np.arange(-fine, fine + 1)) / fs)
            if best is None or s < best[2]:
                best = (int(round(tau * fs)), pol < 0, s)
        return best

    zero = np.zeros(1)
    plain = L + R
    out = {}
    for rung, pols, taus in (('now', (1.0,), zero), ('polarity', (-1.0,), zero)):
        _tau, s = best_delay(plain, S, pols[0], taus)
        out[rung] = (_setting(0, pols[0] < 0, None, fs), s)
    samples, inv, s = solve(plain, S, (1.0,))
    out['delay'] = (_setting(samples, inv, None, fs), s)
    samples, inv, s = solve(plain, S, (1.0, -1.0))
    out['delay_polarity'] = (_setting(samples, inv, None, fs), s)
    if phase_ref is not None:
        out['channel_phase'] = out['delay_polarity']
        for angle in np.arange(tunelib.HELIX_PHASE_STEP_DEG,tunelib.HELIX_PHASE_MAX_DEG+.01,
                               tunelib.HELIX_PHASE_STEP_DEG):
            A = tunelib.helix_phase_rotation_H(f,angle,phase_ref,fs)
            samples,inv,s = solve(plain,S*A,(1.,-1.))
            if s < out['channel_phase'][1]-1e-9:
                setting = dict(_setting(samples,inv,None,fs),phase_deg=float(angle),reference_hz=phase_ref)
                out['channel_phase'] = (setting,s)
    if allpass:
        out['allpass'] = out['delay_polarity']
        for on in ('sub', 'left', 'right'):
            for f0 in APF_F0:
                if not f[0] <= f0 <= f[-1] * 1.25:
                    continue
                for q in APF_Q:
                    if on!='sub' and unilateral_delay_ms(f0,q,fs)>.5:
                        continue
                    A = tunelib.allpass_H(f, f0, q, 2, fs)
                    sub = S * A if on == 'sub' else S
                    mids = (L * A if on == 'left' else L) + (R * A if on == 'right' else R)
                    samples, inv, s = solve(mids, sub, (1.0, -1.0))
                    if s < out['allpass'][1] - 1e-9:
                        out['allpass'] = (_setting(samples, inv, {'on': on, 'f_hz': f0, 'q': q, 'order': 2}, fs), s)
    return out


def choose(found):
    """The simplest rung within KEEP_SIMPLER_DB of the best; 'now' if the
    gain over the current setting is under MIN_GAIN_DB."""
    best = min(s for _setting_, s in found.values())
    rung = next(r for r in LADDER if r in found and found[r][1] <= best + KEEP_SIMPLER_DB)
    if found['now'][1] - found[rung][1] < MIN_GAIN_DB:
        return 'now'
    return rung


def how_to_enter(setting, fs):
    """What to type into PC-Tool for one setting, in words."""
    lines = []
    if setting.get('phase_deg'):
        lines.append('set sub channel Phase from zero to %g degrees at %g Hz' %
                     (setting['phase_deg'],setting['reference_hz']))
    n, ms = setting['sub_delay_samples'], abs(setting['sub_delay_ms'])
    if setting['sub_polarity'] == 'inverted':
        lines.append('invert the polarity of the sub channel (from what it is now)')
    if n > 0:
        lines.append('add %.2f ms (%d samples at %g Hz) to the sub channel delay' % (ms, n, fs))
    elif n < 0:
        lines.append('add %.2f ms (%d samples at %g Hz) to EVERY channel except the sub -- both '
                     'midbasses and both tweeters -- or take it off the sub if the sub already has at '
                     'least that much delay' % (ms, -n, fs))
    ap = setting.get('allpass')
    if ap:
        name = {'sub': 'sub', 'left': 'left midbass', 'right': 'right midbass'}[ap['on']]
        lines.append('add a 2nd-order all-pass at %g Hz, Q %g, on the %s channel' % (ap['f_hz'], ap['q'], name))
    return lines


def _section(text, what):
    try:
        hz, slope = (float(x) for x in text.split(','))
    except ValueError:
        raise ValueError('--%s takes HZ,SLOPE_DB_OCT (e.g. 80,24), got %r' % (what, text))
    return {'family': 'LR' if int(slope) % 12 == 0 else 'BW', 'slope_db_oct': int(slope), 'hz': hz}


def crossover_alternatives(freqs, sel, S, L, R, target, W, fs, sub_lp, mid_hp, max_delay_ms):
    """Corners a third of an octave either side of the current ones, each with
    its best polarity and delay. Reported only: crossovers are never written."""
    rows = []
    for ds in (-1, 0, 1):
        for dm in (-1, 0, 1):
            hs = hm = 1.0
            if ds:
                hs = tunelib.crossover_change_H(freqs, {'kind': 'lp', 'from': sub_lp, 'to': dict(
                    sub_lp, hz=sub_lp['hz'] * 2.0 ** (ds / 3.0))}, fs=fs)[0][sel]
            if dm:
                hm = tunelib.crossover_change_H(freqs, {'kind': 'hp', 'from': mid_hp, 'to': dict(
                    mid_hp, hz=mid_hp['hz'] * 2.0 ** (dm / 3.0))}, fs=fs)[0][sel]
            found = search(freqs[sel], S * hs, L * hm, R * hm, target, W, fs, max_delay_ms, allpass=False)
            setting, score = found['delay_polarity']
            rows.append({'sub_lp_hz': round(sub_lp['hz'] * 2.0 ** (ds / 3.0), 1),
                         'mid_hp_hz': round(mid_hp['hz'] * 2.0 ** (dm / 3.0), 1),
                         'current': ds == 0 and dm == 0, 'score_db': round(score, 3), 'with': setting})
    return sorted(rows, key=lambda r: r['score_db'])


def optimise(freqs, sub, left, right, band=BAND, fs=96000.0, target_db=None, max_delay_ms=10.0,
             allpass=True, sub_lp=None, mid_hp=None, confirmed_phase_zero=False):
    """The whole analysis on arrays: sub, left and right are lists of complex
    responses on `freqs`, one per mic position, in the same position order."""
    freqs = np.asarray(freqs, dtype=float)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    f = freqs[sel]
    S, L, R = (np.array([np.asarray(x)[sel] for x in src], dtype=complex) for src in (sub, left, right))
    if not (S.shape == L.shape == R.shape) or S.ndim != 2 or S.shape[1] < 16:
        raise ValueError('sub, left and right need the same number of positions and bins in the band')
    target = np.zeros(len(f)) if target_db is None else np.asarray(target_db, dtype=float)[sel]
    centres, W = band_matrix(f, band)
    if confirmed_phase_zero and (not sub_lp or not allpass):
        raise ValueError('channel Phase requires the sub low-pass and enabled all-pass search')
    found = search(f, S, L, R, target, W, fs, max_delay_ms, allpass,
                   sub_lp['hz'] if confirmed_phase_zero else None)
    rung = choose(found)
    now = evaluate(f, S, L, R, found['now'][0], target, W, fs, centres)
    ladder = []
    for name in LADDER[1:]:
        if name not in found:
            continue
        setting, _score = found[name]
        m = evaluate(f, S, L, R, setting, target, W, fs, centres)
        ladder.append({'rung': name, 'settings': setting, 'metrics': m,
                       'gain_db': round(now['score_db'] - m['score_db'], 3)})
    chosen = found[rung][0]
    after = evaluate(f, S, L, R, chosen, target, W, fs, centres)

    def table(setting):
        mids, s = _transfer(f, S, L, R, setting, fs)
        level = 20.0 * np.log10(np.maximum(np.abs(mids + s), 1e-12))
        mean = 10.0 * np.log10((np.abs(mids + s) ** 2).mean(axis=0))
        return [[round(float(x), 1) for x in row] for row in level @ W.T], \
               [round(float(x), 1) for x in W @ mean]
    now_rows, now_mean = table(found['now'][0])
    new_rows, new_mean = table(chosen)
    report = {
        'positions': int(S.shape[0]), 'band_hz': [float(band[0]), float(band[1])],
        'now': now,
        'ladder': ladder,
        'recommended': {'rung': 'leave_as_is' if rung == 'now' else rung, 'settings': chosen,
                        'enter_in_pc_tool': how_to_enter(chosen, fs), 'metrics': after,
                        'gain_db': round(now['score_db'] - after['score_db'], 3),
                        'bass_level_change_db': round(after['mean_level_db'] - now['mean_level_db'], 2)},
        'response': {'bands_hz': [round(float(c), 1) for c in centres],
                     'mean_now_db': now_mean, 'mean_recommended_db': new_mean,
                     'positions': [{'position': i + 1, 'now_db': a, 'recommended_db': b}
                                   for i, (a, b) in enumerate(zip(now_rows, new_rows))]},
    }
    if sub_lp and mid_hp:
        report['crossover_alternatives'] = crossover_alternatives(
            freqs, sel, S, L, R, target, W, fs, sub_lp, mid_hp, max_delay_ms)
    return report


def default_target_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, 'assets',
                        'default_incar_target.txt')


def bass_optimize_cmd(args):
    """pipeline.py bass-optimize: timed sweeps of the sub, left and right
    midbass alone at each of several fixed mic positions (writes nothing)."""
    import common_eq
    review = common_eq.evidence(args)
    lists = {'sub': args.sub, 'left': args.left, 'right': args.right}
    if len({len(v) for v in lists.values()}) != 1:
        raise ValueError('give --sub, --left and --right the same number of files: one per mic '
                         'position, in the same position order')
    if not args.dsp_rate or args.dsp_rate <= 0:
        raise ValueError('--dsp-rate is required: delays are entered in samples at the CONFIRMED rate')
    fs = float(args.dsp_rate)
    band = (float(args.band[0]), float(args.band[1]))
    if not 20.0 <= band[0] < band[1] <= 500.0:
        raise ValueError('--band must lie inside 20-500 Hz, low edge first')
    freqs = measure.common_grid(20.0, 20000.0, 96)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    loaded = {k: [measure.load_complex(p, freqs) for p in v] for k, v in lists.items()}
    notes = []
    for i in range(len(args.sub)):
        trio = [loaded[k][i] for k in ('sub', 'left', 'right')]
        problem = measure.shared_timing_problem(*trio) or measure.unwrap_problem(*trio, band=band)
        if problem:
            raise ValueError('position %d: %s' % (i + 1, problem))
        for item in trio:
            if not np.all(item['phase_support'][sel]):
                raise ValueError('%s does not cover %g-%g Hz with phase' % (item['path'], band[0], band[1]))
    everything = [item for v in loaded.values() for item in v]
    unstated = measure.timing_unstated(*everything)
    if unstated:
        notes.append('%d of %d exports do not say whether a timing reference was used: the result '
                     'holds only if every sweep used the same one' % (len(unstated), len(everything)))
    if len(args.sub) < 3:
        notes.append('%d mic position%s: evenness between positions cannot be judged from fewer than '
                     'three, and a setting fitted to one spot may not hold a hand\'s width away'
                     % (len(args.sub), '' if len(args.sub) == 1 else 's'))
    target = measure.load_target(default_target_path() if args.target == 'default' else args.target, freqs)
    sub_lp = _section(args.sub_lp, 'sub-lp') if getattr(args, 'sub_lp', None) else None
    mid_hp = _section(args.mid_hp, 'mid-hp') if getattr(args, 'mid_hp', None) else None
    if bool(sub_lp) != bool(mid_hp):
        raise ValueError('give both --sub-lp and --mid-hp (the current sections) or neither')
    report = optimise(freqs, [x['complex'] for x in loaded['sub']], [x['complex'] for x in loaded['left']],
                      [x['complex'] for x in loaded['right']], band=band, fs=fs, target_db=target,
                      max_delay_ms=float(args.max_delay_ms), allpass=not args.no_allpass,
                      sub_lp=sub_lp, mid_hp=mid_hp, confirmed_phase_zero=getattr(args,'confirmed_phase_zero',False))
    if review:
        report['midbass'] = review
    rec = report['recommended']
    notes.append('The overlap lag is a weighted phase-slope proxy. The 5 ms worsening limit and '
                 '0.5 ms unilateral 500-4000 Hz group-delay guard are engineering screens.')
    if rec['rung'] == 'leave_as_is':
        notes.append('nothing here beats the current setting by %.1f dB of score: leave it' % MIN_GAIN_DB)
    elif rec['settings'].get('allpass') and rec['settings']['allpass']['on'] != 'sub':
        notes.append('the all-pass sits on one midbass: it also turns that side\'s phase a little above '
                     'the band, so check the image (imaging) after entering it')
    if 'crossover_alternatives' in report:
        rows = report['crossover_alternatives']
        best, current = rows[0], next(r for r in rows if r['current'])
        if not best['current'] and current['score_db'] - best['score_db'] >= MIN_GAIN_DB:
            notes.append('a different corner scores better (sub low-pass %g Hz, midbass high-pass %g Hz): '
                         'crossovers are never written here -- try it in PC-Tool only if the drivers '
                         'can take it, and measure again' % (best['sub_lp_hz'], best['mid_hp_hz']))
    report['meta'] = {'sub': args.sub, 'left': args.left, 'right': args.right, 'dsp_sample_rate_hz': fs,
                      'target': args.target, 'max_delay_ms': float(args.max_delay_ms),
                      'weights': {'worst_band': W_WORST, 'spatial': W_SPATIAL, 'hole': W_HOLE}}
    report['notes'] = notes
    report['next_step'] = ('enter the recommended change by hand in PC-Tool, then capture the sub and both '
                           'midbasses together again (MMM) and compare with the capture before it; EQ the '
                           'sum only from that new capture -- never a phase change and a PEQ in one pass')
    return report
