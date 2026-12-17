"""Read-only harmonic evidence from REW sweeps. No automatic crossover changes."""
import numpy as np

import direct_field
import mdat


def distortion_profile(m):
    floor = m.get('noise_floor')
    h = m.get('harmonics')
    if floor is None or not h or 'fundamental' not in h:
        return dict(status='missing_evidence')
    f,n = map(lambda x: np.asarray(x,float),floor)
    if (f.ndim!=1 or len(f)<3 or n.shape!=f.shape or not np.isfinite(f).all()
            or np.any(f<=0) or np.any(np.diff(f)<=0) or any(np.shape(v)!=f.shape for v in h.values())):
        raise ValueError('need harmonics and floor on one ascending axis')
    b = np.asarray(h['fundamental'],float)
    lo,hi = m.get('valid_range_hz') or (None,None)
    base = np.isfinite(b)&np.isfinite(n)&(b>=n+10)&(f>=(lo or 0))&(f<=(hi or f[-1]))
    if not base.any():
        return dict(status='noise_limited')
    # Do not read a stopband's vanishing fundamental as driver breakup.
    base &= b>=np.max(b[base])-20
    rows, spikes = {}, []
    for k in sorted(key for key in h if key!='fundamental'):
        a = np.asarray(h[k],float)
        valid = base & (a>=n+10) & np.isfinite(a) & (k*f<=f[-1])
        weight = {2:.25,3:1.,4:2.}.get(k,4.)
        for i in np.flatnonzero(valid):
            centre = int(round(3*np.log2(f[i]/1000)))
            item = rows.setdefault(centre,{})
            pct = float(100*10**((a[i]-b[i])/20))
            if k not in item or item[k]['pct']<pct:
                item[k] = dict(hz=float(f[i]),spl_db=float(a[i]),pct=pct,weight=weight)
            if k>=5 and 30<=f[i]<=1000 and 0<i<len(f)-1 and a[i]>a[i-1] and a[i]>=a[i+1]:
                dist = np.abs(np.log2(f/f[i]))
                around = valid & (dist>.04) & (dist<.2)
                if around.sum()>=4 and a[i]>np.median(a[around])+6:
                    spikes.append(dict(order=k, excitation_hz=round(float(f[i]),2), pct=pct))
    bands = []
    for centre,orders in sorted(rows.items()):
        # A relative index of resolved peaks, never THD or a calibrated perceptual unit.
        index = sum(o['weight']*o['pct']**2 for o in orders.values())**.5
        bands.append(dict(centre_hz=round(1000*2**(centre/3),1),orders=orders,
                          strain_index=index,hold_boost=any(k>=3 and o['pct']>=1 for k,o in orders.items())))
    return dict(status='measured' if bands else 'noise_limited', bands=bands,
                buzz_candidates=spikes,
                note='Unlisted orders are unknown. Compare only matching levels and resolved orders. Inspect suspected rattles by ear.')


def inspect(path):
    if not mdat.is_spec(path):
        raise ValueError('driver-stress needs a selected REW sweep')
    m = mdat.select(path)
    sweep = m.get('sweep') or {}
    ir = sweep.get('ir')
    field = dict(status='missing_evidence')
    if ir:
        f,db = m['freqs'],m['spl']
        live = np.isfinite(db)
        if np.any(live):
            band = f[live & (db>=max(db[live])-20)]
            field = direct_field.inspect(ir['samples'],ir['sample_rate_hz'],(band.min(),band.max()))
    mic = m.get('mic') or {}
    slope = None
    if mic.get('cal_freqs') is not None and mic.get('cal_gain_db') is not None:
        axis,cal = mic['cal_freqs'],mic['cal_gain_db']
        if (len(axis)==len(cal) and len(axis)>1 and axis[0]<=1000 and axis[-1]>=10000
                and np.all(np.diff(axis)>0) and np.isfinite(cal).all()):
            slope = float(np.diff(np.interp([1000,10000],axis,cal))[0])
    return dict(name=m['name'], distortion=distortion_profile(m), field=field,
                snr_db=sweep.get('snr_db'), signal_to_distortion_db=sweep.get('signal_to_distortion_db'),
                calibration_change_1k_to_10k_db=slope)


def command(args):
    return dict(captures=[inspect(p) for p in args.captures], status='advisory',
                note='Use solo sweeps. Treat strain and reflection hypotheses as screening heuristics. No crossover or filter is approved.')
