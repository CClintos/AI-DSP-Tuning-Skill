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


def project(f, db, selected, old, new, fs, target=None):
    """Bandwise Cauchy bounds. Never assume that MMM reveals signed phase.
    For k=a*conj(b), use k0 times the integrated cross term, plus a
    conservative remainder bound for k variation within the band.
    """
    l, r, t = 10**(np.asarray(db)/10)
    a,b = [bank(f, y, fs)/bank(f, x, fs) for x,y in zip(old,new)]
    k = a*b.conj()
    rows, residuals, lower, upper = [], [], [], []
    independent = []
    groups = np.floor(3*np.log2(f/1000)+.5)
    span = np.unique(groups[selected]) if target is not None else np.arange(-17,14)
    for group in span:
        hz = 1000*2**(group/3)
        mask = groups == group
        if target is not None:
            mask &= selected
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
        if np.array_equal(a[mask],b[mask]):
            # A common filter scales the known pair at every frequency.
            low = high = pan(lp,rp,(np.mean(w*abs(a[mask])**2)-lp-rp)/2)
        else:
            low,high = [pan(lp,rp,k0.real*x+s*rad) for s in (-1,1)]
        if min(low.min(),before.min()) <= 1e-10*max(L,R):
            row['hold'] = 'cannot exclude cancellation'
            continue
        lo,hi = [10*np.log10(p/before) for p in (low,high)]
        if target is not None:
            target_power = np.mean(10**(target[mask]/10))
            # Equal input powers, zero inter-channel correlation. No phase
            # reconstruction is needed because the cross term vanishes.
            independent.append([10*np.log10((L+R)/target_power), 10*np.log10((lp+rp)/(L+R))])
            residuals.append(10*np.log10(before/target_power))
            lower.append(lo)
            upper.append(hi)
        row.update(min_delta_db=lo.round(3).tolist(),max_delta_db=hi.round(3).tolist())
        if max(hi-lo)>1:
            row['hold'] = 'unknown phase permits more than 1 dB variation'
    assessment = {}
    if target is not None and len(rows)>=3 and len(residuals)==len(rows):
        # Each pan has its own baseline level. Never re-anchor after EQ.
        initial = np.array(residuals)
        initial -= np.median(initial, axis=0)
        before = abs(initial)
        worst = np.maximum(abs(initial+lower), abs(initial+upper))
        loss = worst-before
        # The centre is exactly the measured Both shape. Side endpoints
        # already have per-run checks, retain all five here for reporting.
        for row, delta in zip(rows, loss):
            row['worst_error_increase_db'] = delta.round(3).tolist()
            if np.max(delta[1:4]) > .5+1e-8:
                row['hold'] = 'possible local centre or intermediate pan regression >0.5 dB'
        rms = lambda x: np.sqrt(np.mean(x*x, axis=0))
        start, end = rms(before), rms(worst)
        level, shift = np.array(independent).T
        level -= np.median(level)
        for row, change in zip(rows, abs(level+shift)-abs(level)):
            row['uncorrelated_error_change_db'] = round(float(change), 4)
            if change > .5+1e-8:
                row['hold'] = 'possible uncorrelated stereo regression >0.5 dB'
        assessment = dict(uncorrelated_change_db=float(rms(level+shift)-rms(level)),
                          baseline_rms_db=start.tolist(), worst_rms_db=end.tolist(),
                          centre_change_db=float(end[2]-start[2]),
                          intermediate_change_db=float(np.mean((end-start)[[1,3]])))
    return dict(equal_power_angles_deg=ANGLES, bands=rows, target_assessment=assessment,
                status='hold_for_review' if len(rows)<3 or any('hold' in x for x in rows) else 'bounded',
                note='Conditional on unchanged paths and matched power averages. Bounds exclude capture error. '
                     'Pan deltas are changes. Target errors use fixed baseline offsets at each pan.')

def covariance_interval(P, D, U, pd, pu, h, d):
    """Outer interval for ||U+hP+dD|| using the real Gram matrix.

    t=Re<D,U> lies in a Schur-complement interval. For Z=X+iY, the
    unknown imaginary cross term has magnitude <= 2 sqrt(xx*yy-xy**2).
    Enclose *each whole subinterval*, never sample extrema on a grid.
    """
    eps = 1e-9*max(P,D,U)
    if P<=0 or pd*pd>P*(D+eps) or pu*pu>P*(U+eps):
        raise ValueError('inconsistent power covariance')
    mid = pd*pu/P
    rad = np.sqrt(max(0.,D-pd**2/P)*max(0.,U-pu**2/P))
    edges = np.linspace(mid-rad,mid+rad,17)
    a,b,c,e = h.real,d.real,h.imag,d.imag
    xx = U+a*a*P+b*b*D+2*(a*b*pd+a*pu+b*edges)
    yy = max(0.,c*c*P+e*e*D+2*c*e*pd)
    xy = a*c*P+b*e*D+(a*e+b*c)*pd+c*pu+e*edges
    lo, hi = np.minimum(xx[:-1],xx[1:]), np.maximum(xx[:-1],xx[1:])
    min_abs = np.maximum(0.,abs((xy[1:]+xy[:-1])/2)-abs(np.diff(xy))/2)
    spread = 2*np.sqrt(np.maximum(0.,hi*yy-min_abs**2))
    return np.sqrt(max(0.,min(lo+yy-spread)-eps)), np.sqrt(max(0.,max(hi+yy+spread)+eps))


def system_projection(f, db, selected, old, new, fs, target):
    """Protect the complete measured system when the unchanged rest is known.

    With P=L+R, D=L-R, unchanged U, a and b filter ratios, the candidate
    field is U + hP + dD, h=(a+b)/2 and d=(a-b)/2. The norm of D follows
    from the parallelogram identity. No signed phase is inferred.
    """
    l,r,p,u,t = 10**(np.asarray(db)/10)
    a,b = [bank(f,y,fs)/bank(f,x,fs) for x,y in zip(old,new)]
    h,d = (a+b)/2,(a-b)/2
    rows, widths = [], []
    # Cover the entire fit interval, including partial third octaves.
    groups = np.floor(3*np.log2(f/1000)+.5)
    for g in np.unique(groups[selected]):
        mask = selected & (groups==g)
        P,U,T = [float(np.mean(x[mask])) for x in (p,u,t)]
        D = float(np.mean(2*(l[mask]+r[mask])-p[mask]))
        cross = (T-P-U)/2
        row = dict(hz=round(float(np.exp(np.mean(np.log(f[mask])))),1))
        rows.append(row)
        if abs(cross) > np.sqrt(P*U)*(1+1e-8) or D < -1e-8*P:
            row['hold'] = 'inconsistent rest, pair or system'
            continue
        h0 = h[mask].mean()
        centre = U + abs(h0)**2*P + 2*h0.real*cross
        radius = 2*abs(h0.imag)*np.sqrt(max(0,P*U-cross**2))
        remainder = np.sqrt(np.mean(abs(h[mask]-h0)**2*p[mask])) + max(abs(d[mask]))*np.sqrt(max(0,D))
        low = np.sqrt(max(0,centre-radius))-remainder
        high = np.sqrt(max(0,centre+radius))+remainder
        # Equivalent expansion h*(P+U)+(1-h)*U+d*D. The triangle
        # bound is tight when the unchanged rest is quiet, even for a
        # rapidly varying common filter. Intersect both valid intervals.
        field = np.sqrt(np.mean(abs(h[mask])**2*t[mask]))
        uncertainty = (np.sqrt(np.mean(abs(1-h[mask])**2*u[mask])) +
                       max(abs(d[mask]))*np.sqrt(max(0,D)))
        low, high = max(low,field-uncertainty), min(high,field+uncertainty)
        row['prior_width_db'] = float(20*np.log10(high/low)) if low>0 and high>=low else None
        pd = float(np.mean(l[mask]-r[mask]))
        d0 = d[mask].mean()
        try:
            bottom, top = covariance_interval(P,max(0.,D),U,pd,cross,h0,d0)
        except ValueError:
            row['hold'] = 'inconsistent pair covariance'
            continue
        # h,d vary within a bin group. Bound both remainder fields.
        residual = (np.sqrt(np.mean(abs(h[mask]-h0)**2*p[mask])) +
                    max(abs(d[mask]-d0))*np.sqrt(max(0.,D)))
        low, high = max(low,bottom-residual), min(high,top+residual)
        if low > high+1e-8*np.sqrt(T):
            row['hold'] = 'inconsistent full-system bounds'
            continue
        high = max(high, low)
        if low<=0:
            row['hold'] = 'cannot exclude full-system cancellation'
            continue
        lower,upper = 20*np.log10(np.array([low,high])/np.sqrt(T))
        row.update(min_delta_db=round(float(lower),3),max_delta_db=round(float(upper),3))
        widths.append((10*np.log10(T/np.mean(10**(target[mask]/10))),lower,upper))
        if upper-lower>1:
            row['hold'] = 'full-system change uncertain by more than 1 dB'
    out = dict(bands=rows, bounds="triangle and covariance intersection, conditional on matched captures")
    if len(widths)==len(rows) and len(rows)>=3:
        before,lo,hi = np.array(widths).T
        before -= np.median(before)
        worst = np.maximum(abs(before+lo),abs(before+hi))
        for row,loss in zip(rows,worst-abs(before)):
            if loss>.5+1e-8:
                row['hold'] = 'possible full-system regression above 0.5 dB'
        out['rms_change_db'] = float(np.sqrt(np.mean(worst**2))-np.sqrt(np.mean(before**2)))
    out['status'] = 'bounded' if len(rows)>=3 and not any('hold' in r for r in rows) else 'hold_for_review'
    return out
