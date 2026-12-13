"""Stereo pan and conservative PEQ projections from three matched MMM powers."""
import os
import numpy as np
import tunelib

ANGLES = [0, 22.5, 45, 67.5, 90]
A = np.cos(np.deg2rad(ANGLES))
B = A[::-1].copy()
A[-1] = B[0] = 0.


def distinct(paths):
    """Resolve relative aliases, hard links and .mdat name/index aliases."""
    import mdat
    seen = set()
    for path in paths:
        filename, _ = mdat.split_spec(path)
        st = os.stat(filename)
        index = mdat.select(path)['index'] if mdat.is_spec(path) else None
        key = (st.st_dev, st.st_ino, index)
        if key in seen:
            raise ValueError('use separate captures, not aliases of one measurement')
        seen.add(key)


def pan(a, b, x):
    return a*A*A + b*B*B + 2*x*A*B


def pan_report(rows):
    usable = []
    for row in rows:
        if 'stereo_delta_db' not in row:
            continue
        p = np.array(row.pop('_pan_power'))
        if p.min() <= 1e-10*p.max():
            row['pan_hold'] = 'near-total cancellation'
            continue
        levels = 10*np.log10(p)
        row['pan_db'] = levels.round(2).tolist()
        usable.append((row, levels))
    out = dict(equal_power_angles_deg=ANGLES, bands_used=len(usable),
               note='Predicted mono pan gains, not image angles. Centre is Both minus 3.01 dB. '
                    'Compare colour after removing each pan position\'s mean across usable bands. '
                    'Check with a panned source before changing the tune.')
    if len(usable) < 3:
        return dict(out, status='insufficient')
    y = np.array([x for _, x in usable])
    colour = y-y.mean(axis=0)
    spread = np.ptp(colour, axis=1)
    for (row, _), delta, width in zip(usable, colour, spread):
        row.update(pan_shape_db=delta.round(2).tolist(), pan_spread_db=round(float(width), 2))
    return dict(out, status='model_only', peak_spread_hz=usable[int(spread.argmax())][0]['hz'],
                peak_spread_db=round(float(max(spread)), 2))


def bank(f, bands, fs):
    h = np.ones(len(f), complex)
    for bell in bands:
        h *= tunelib.peaking_H(f, *bell, fs=fs)
    return h


def project(f, db, selected, old, new, fs):
    """Bandwise Cauchy bounds. Never assume that MMM reveals signed phase.
    For k=a*conj(b), use k0 times the integrated cross term, plus a
    conservative remainder bound for k variation within the band.
    """
    l, r, t = 10**(np.asarray(db)/10)
    a,b = [bank(f, y, fs)/bank(f, x, fs) for x,y in zip(old,new)]
    k = a*b.conj()
    rows = []
    for hz in 1000*2**(np.arange(-17,14)/3):
        mask = (f >= hz/2**(1/6)) & (f < hz*2**(1/6))
        if not mask.any() or not selected[mask].all():
            continue
        u,v,w = l[mask], r[mask], t[mask]
        L,R,T = map(np.mean,(u,v,w))
        x = (T-L-R)/2
        row = {'hz': round(float(hz),1)}
        rows.append(row)
        if abs(x) > np.sqrt(L*R)*(1+1e-9) or abs(10*np.log10(L/R)) > 10:
            row['hold'] = 'inconsistent or weak pair'
            continue
        k0 = k[mask].mean()
        rad = abs(k0.imag)*np.sqrt(max(0,L*R-x*x)) + np.mean(abs(k[mask]-k0)*np.sqrt(u*v))
        lp,rp = np.mean(u*abs(a[mask])**2), np.mean(v*abs(b[mask])**2)
        before = pan(L,R,x)
        low,high = [pan(lp,rp,k0.real*x+s*rad) for s in (-1,1)]
        if min(low.min(),before.min()) <= 1e-10*max(L,R):
            row['hold'] = 'cannot exclude cancellation'
            continue
        lo,hi = [10*np.log10(p/before) for p in (low,high)]
        row.update(min_delta_db=lo.round(3).tolist(),max_delta_db=hi.round(3).tolist())
        if max(hi-lo)>1:
            row['hold'] = 'unknown phase permits more than 1 dB variation'
    return dict(equal_power_angles_deg=ANGLES, bands=rows,
                status='hold_for_review' if len(rows)<3 or any('hold' in x for x in rows) else 'bounded',
                note='Conditional on unchanged paths and matched power averages. Bounds exclude capture error. '
                     'Review each position against its original. These are changes, not target errors.')
