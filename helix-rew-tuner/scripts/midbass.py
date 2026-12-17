"""Read-only midbass diagnostics. Raw IRs keep REW's common time origin."""
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

import mdat
import measure


def db(x):
    return 20*np.log10(np.maximum(abs(x), 1e-14))


def lr24(f, hz, kind):
    if kind not in ('hp', 'lp') or not 15 <= hz <= 1000:
        raise ValueError('need hp or lp and a corner within 15-1000 Hz')
    s = 1j*f/hz
    return ((s*s if kind == 'hp' else 1)/(s*s+np.sqrt(2)*s+1))**2


def bell(f, hz, q, gain):
    if not (20 <= hz <= 600 and .5 <= q <= 10 and -6 <= gain <= 3):
        raise ValueError('check bell Hz, Q and gain (-6 to +3 dB)')
    a = 10**(gain/40)
    s = 1j*f/hz
    return (s*s+s*a/q+1)/(s*s+s/(a*q)+1)


def mask(f, band):
    lo, hi = band
    k = (f >= lo) & (f <= hi)
    if not 20 <= lo < hi <= 600 or k.sum() < 5:
        raise ValueError('need a supported band between 20 and 600 Hz')
    return k


def levels(y, masks):
    return np.array([10*np.log10(max(1e-28, np.mean(abs(y[k])**2))) for k in masks])


def depth(values):
    return float((values[0]+values[2])/2-values[1])


def mismatch(r):
    return dict(rms_db=float(np.mean(db(r)**2)**.5),
                phase_rms_deg=float(np.mean(np.angle(r, deg=True)**2)**.5))


def diagnose(f, summed, pair, span):
    """Fit on alternating frequency blocks, check unseen magnitudes and all phase."""
    k = mask(f, span)
    f, summed, pair = f[k], summed[k], pair[k]
    if (f[-1]/f[0] < 1.6 or any(not np.all(np.isfinite(v)) or
            min(abs(v)) <= max(abs(v))*.01 for v in (summed,pair))):
        return dict(status='insufficient_support')
    ratio = pair/summed
    before = mismatch(ratio)
    if before['rms_db'] <= .35 and before['phase_rms_deg'] <= 4:
        return dict(status='consistent', before=before)
    train = (np.arange(len(f))*8//len(f)) % 2 == 0
    fits = []
    for kind in ('hp', 'lp'):
        def residual(corners):
            a, b = corners
            return ratio*lr24(f, a, kind)/lr24(f, b, kind)
        result = least_squares(lambda z: db(residual(z)[train]),
                               np.quantile(f, [.3, .6]), bounds=(f[0], f[-1]))
        a, b = result.x
        r = residual(result.x)
        test, after = mismatch(r[~train]), mismatch(r)
        passed = (abs(a-b) >= 1 and before['rms_db'] > .5 and
                  max(test['rms_db'], after['rms_db']) < min(.35, .35*before['rms_db']) and
                  max(test['phase_rms_deg'], after['phase_rms_deg']) < min(4, .4*before['phase_rms_deg']))
        fits.append(dict(kind=kind, solo_hz=float(a), pair_hz=float(b),
                         held_bands=test, after=after, passed=bool(passed)))
    winners = [r for r in fits if r['passed']]
    return dict(status='likely_lr24_change' if len(winners)==1 else 'unresolved',
                before=before, fits=fits, action='hold timing and check capture settings')


def impulse(path, f, bands):
    if not mdat.is_spec(path):
        raise ValueError('use a referenced MDAT impulse for phase diagnostics')
    item = mdat.select(path)
    sweep = item.get('sweep') or {}
    ir = sweep.get('ir')
    if not ir or not sweep.get('timing_reference_used'):
        raise ValueError('need a time-referenced sweep, never an RTA phase estimate')
    samples = np.asarray(ir['samples'], float)
    fs = ir['sample_rate_hz']
    n = len(samples)
    lo, hi = item['valid_range_hz']
    if (lo is None or hi is None or lo > f[0] or hi < f[-1] or fs/2 < f[-1] or not np.all(np.isfinite(samples))
            or not np.any(samples) or not np.isfinite(ir['start_time_s'])):
        raise ValueError('unsupported sweep range or invalid impulse')
    axis = np.fft.rfftfreq(n, 1/fs)
    spectrum = np.fft.rfft(samples)
    z = spectrum*np.exp(-2j*np.pi*axis*(ir['start_time_s'] % (n/fs)))
    slopes = []
    for floor in (-45, -60):
        cep = np.fft.irfft(np.log(np.maximum(abs(spectrum), max(abs(spectrum))*10**(floor/20))), n)
        cep[1:(n+1)//2] *= 2
        cep[n//2+1:] = 0
        excess = z/np.exp(np.fft.rfft(cep))
        values = []
        for band in bands:
            k = mask(axis, band)
            phase = np.unwrap(np.angle(excess[k]))
            values.append(float(-1000*np.polyfit(axis[k], phase, 1)[0]/(2*np.pi)))
        slopes.append(values)
    bump = [-depth(row) for row in slopes]
    review = dict(excess_ms=slopes[-1], bump_ms=bump[-1], floor_sensitivity_ms=abs(bump[0]-bump[1]),
                  caution=bool(min(bump) > 5 or abs(bump[0]-bump[1]) > 3))
    reference = (item.get('notes') or '').partition('relative to ')[2].split(' Clock adjustment')[0]
    identity = (fs, item['source'], item['output'], item['format'], item['level_adjusted'], reference)
    return np.interp(f, axis, z), review, identity


def capture(f, path, bands, masks):
    axis, spl, _, _ = measure.load_text_export(path)
    if (axis[0] > bands[0][0] or axis[-1] < bands[-1][1] or
            not np.all(np.isfinite(spl)) or np.any(np.diff(axis) <= 0)):
        raise ValueError('capture must cover both shoulders and dip')
    for band in bands:
        mask(axis, band)
    y = 10**(np.interp(f, axis, spl)/20)
    k = mask(axis, bands[1])
    return y, dict(depth_db=depth(levels(y, masks)), minimum_hz=float(axis[k][np.argmin(spl[k])]))


def trials(f, groups, masks, spec, common_only=False):
    total = sum(groups.values())
    initial = levels(total, masks)
    rows = []
    # Fix the local reference before any trial. Cutting both shoulders
    # can make a notch look smaller while losing useful output everywhere.
    region = (f >= f[masks[0]][0]) & (f <= f[masks[-1]][-1])
    centres = [np.mean(np.log(f[k])) for k in masks[::2]]
    reference = np.interp(np.log(f[region]), centres, initial[::2])
    def error(y):
        return float(np.mean((db(y[region])-reference)**2)**.5)
    start = error(total)
    def add(label, changed):
        result = levels(changed, masks)
        reduction = depth(initial)-depth(result)
        improvement = start-error(changed)
        flags = []
        if depth(initial) < 2:
            flags.append('shallow_baseline')
        if reduction <= 0 or improvement <= 0:
            flags.append('no_local_improvement')
        if result[1] <= initial[1] or np.min(result-initial) < -1:
            flags.append('lost_output')
        if depth(result) < -.5:
            flags.append('overshoot')
        rows.append(dict(change=label, band_delta_db=(result-initial).tolist(),
                         depth_reduction_db=reduction, local_rms_reduction_db=improvement,
                         hold_reasons=flags))
    for hz, q, gain in spec.get('bells', []):
        filt = bell(f, hz, q, gain)
        add(['common', hz, q, gain], total*filt)
        if common_only:
            continue
        for key, value in groups.items():
            add([key, hz, q, gain], total+value*(filt-1))
    for key, kind, old, new in spec.get('lr24', []):
        ratio = lr24(f, new, kind)/lr24(f, old, kind)
        add([key, kind, old, new], total+groups[key]*(ratio-1))
    for key in spec.get('invert', []):
        add([key, 'invert'], total-2*groups[key])
    return dict(depth_db=depth(initial), local_rms_db=start, trials=rows)

def review(spec, base):
    if set(spec)-{'bands', 'stages', 'sums', 'groups', 'pair', 'bells', 'lr24',
                  'invert', 'shared_time_and_gain'}:
        raise ValueError('unknown midbass field')
    bands = spec['bands']
    if len(bands) != 3 or any(a[1] >= b[0] for a,b in zip(bands, bands[1:])):
        raise ValueError('need three ordered, nonoverlapping bands')
    f = np.geomspace(20, 600, 1601)
    masks = [mask(f, b) for b in bands]
    result = dict(status='diagnostic_only', bands=bands, boost_clearance=False)
    def source(name):
        path = str(Path(base)/name)
        if mdat.is_spec(path):
            item = mdat.select(path)
            return (Path(item['file']).resolve(), item['index'])
        return (Path(path).resolve(), None)
    def get(name):
        return capture(f, str(Path(base)/name), bands, masks)
    if 'stages' in spec:
        stage = spec['stages']
        if set(stage) != {'raw', 'xo', 'eq'} or len({source(v) for v in stage.values()}) != 3:
            raise ValueError('supply distinct raw, xo and eq captures of one driver')
        rows = {key:get(path)[1] for key,path in stage.items()}
        result.update(stages=rows, persistent=all(r['depth_db'] >= 3 for r in rows.values()))
    if 'sums' in spec:
        paths = spec['sums']
        if not isinstance(paths, list) or not paths or len({source(v) for v in paths}) != len(paths):
            raise ValueError('supply distinct measured sum captures')
        sums = []
        for name in paths:
            y, row = get(name)
            fit = trials(f, {'sum':y}, masks, {'bells':spec.get('bells', [])}, common_only=True)
            sums.append(dict(row, local_rms_db=fit['local_rms_db'], common=fit['trials']))
        result['sums'] = sums
        if len(sums) > 1:
            result['across_sums'] = [
                dict(change=rows[0]['change'],
                     worst_local_rms_reduction_db=min(r['local_rms_reduction_db'] for r in rows),
                     hold_reasons=sorted({flag for r in rows for flag in r['hold_reasons']}))
                for rows in zip(*(s['common'] for s in sums))]
    if 'groups' not in spec:
        if 'pair' in spec or 'lr24' in spec or 'invert' in spec or not (result.get('sums') or result.get('stages')):
            raise ValueError('supply captures and timed groups for phase work')
        return result
    if spec.get('shared_time_and_gain') is not True:
        raise ValueError('confirm shared time, position, gain and linear route')
    groups = spec['groups']
    if not groups or 'common' in groups or any(not isinstance(v,list) or not v for v in groups.values()):
        raise ValueError('need named groups of timed sweeps')
    paths = [path for names in groups.values() for path in names]
    pair = spec.get('pair')
    if 'pair' in spec:
        if not pair or len(groups[pair['group']]) < 2:
            raise ValueError('pair requires a group with at least two sweeps')
        paths.append(pair['capture'])
    # Resolve aliases before summing. Impulses must have the same reference chain.
    z, notes, seen, chain = {}, {}, set(), set()
    required = [bands[0][0], bands[-1][1]]
    if pair:
        mask(f, pair['band'])
        required.extend(pair['band'])
    k = (f >= min(required)) & (f <= max(required))
    f = f[k]
    masks = [mask(f, b) for b in bands]
    for path in paths:
        full = str(Path(base)/path)
        z[path], notes[path], identity = impulse(full, f, bands)
        seen.add(source(path))
        chain.add(identity)
    if len(seen) != len(paths) or len(chain) != 1:
        raise ValueError('duplicate sweep or inconsistent source, level, format or sample rate')
    result['impulses'] = notes
    result['excess_delay_guard'] = 'hold_boost' if any(x['caution'] for x in notes.values()) else 'unverified'
    vectors = {key:sum(z[path] for path in names) for key,names in groups.items()}
    if pair:
        summed = vectors[pair['group']]
        measured = z[pair['capture']]
        check = diagnose(f, summed, measured, pair['band'])
        if 'corners' in pair:
            kind, old, new = pair['corners']
            ix = mask(f, pair['band'])
            if np.any(abs(summed[ix]) == 0):
                raise ValueError('silent sum')
            check['specified_lr24'] = mismatch((measured[ix]/summed[ix])*
                                                lr24(f[ix],old,kind)/lr24(f[ix],new,kind))
        result['pair'] = check
        if check['status'] != 'consistent':
            result['status'] = 'hold_mixed_captures'
            return result
    total = sum(vectors.values())
    ideal = sum(abs(z[path]) for names in groups.values() for path in names)
    if np.any(levels(total,masks) < levels(ideal,masks)-40):
        raise ValueError('sum too weak to score reliably')
    result['ideal_phase_ceiling_db'] = float(levels(ideal,masks)[1]-levels(total,masks)[1])
    result['model'] = trials(f, vectors, masks, spec)
    return result
