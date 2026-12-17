"""Magnitude-only spatial EQ. Every edit acts once on every path."""
import numpy as np

import measure
import stereo_pan
import tunelib


def dense_source(a,f):
    inside = a[(a>=f[0]) & (a<=f[-1])]
    return len(inside)>1 and np.max(np.diff(np.log2(np.r_[f[0],inside,f[-1]])))<=.045


def _powers(path, f):
    a, y, _, _ = measure.load_text_export(path)
    if (not np.all(np.isfinite(y)) or not measure.support_mask(a,f).all() or
            np.any(np.diff(a)<=0) or not dense_source(a,f)):
        raise ValueError('incomplete MMM pair coverage')
    return 10**(measure.resample_log(a,y,f)/10)


def pair_check(paths, f, masks, headers):
    """Compare correlated and independent input power, without phase recovery."""
    stereo_pan.distinct(paths)
    pair_headers = [measure.read_export_header(p) for p in paths]
    if any(h['rew'].get('format',{}).get('kind')!='rta' for h in pair_headers):
        raise ValueError('MMM pair requires three RTA captures')
    missing = measure.matched_power_headers(headers+pair_headers)
    rows = []
    p = np.array([_powers(path,f) for path in paths])
    for k in masks:
        l,r,b = np.mean(p[:,k],axis=1)
        if min(l,r,b)<=0 or not np.isfinite([l,r,b]).all():
            raise ValueError('invalid pair power')
        rho = (b-l-r)/(2*np.sqrt(l*r))
        rows.append(dict(pair_vs_independent_db=float(10*np.log10(b/(l+r))),
                         real_cross_term_normalized=float(rho),
                         feasible=bool(abs(rho)<=1)))
    centre = rows[1]
    reason = ('inconsistent_pair' if missing or not all(row['feasible'] for row in rows) else
              'destructive_sum' if centre['pair_vs_independent_db'] <= -1 else
              'weak_side' if abs(10*np.log10(np.mean(p[0,masks[1]])/np.mean(p[1,masks[1]])))>10 else None)
    return dict(windows=rows, lift_veto=reason, missing=missing,
                note='Same signal and level on both channels. Cross term does not recover signed phase.')


def project_pair(paths, f, masks, delta):
    # Power ratios of band integrals. Keep absolute capture levels intact.
    l,r,b = [_powers(path,f) for path in paths]
    ratio = 10**(delta/10)
    def shifts(p):
        return [float(10*np.log10(np.sum((p*ratio)[k])/np.sum(p[k]))) for k in masks]
    return dict(correlated_change_db=shifts(b),independent_change_db=shifts(l+r))


def repeat_check(f, live, masks, dev, headers, requested, confirmed, paths):
    """Use fitting passes only. Variation is a screen, not a confidence interval."""
    formats = [h['rew'].get('format',{}) for h in headers]
    blocked = []
    if not confirmed:
        blocked.append('matched_passes_unconfirmed')
    if len(dev)<2:
        blocked.append('single_capture')
    if any(h['unsmoothed'] is not True for h in headers) or any(
            (fmt.get('rta_fraction') or 0)<24 or (fmt.get('averages') or 0)<16
            for fmt in formats):
        blocked.append('check_resolution_or_averaging')
    if measure.matched_power_headers(headers):
        blocked.append('incomplete_headers')
    if not all(dense_source(measure.load_text_export(p)[0],f) for p in paths):
        blocked.append('sparse_export')
    precise = not {'check_resolution_or_averaging','incomplete_headers','sparse_export'}.intersection(blocked)
    spread = np.ptp(dev,axis=0)
    rms = float(np.mean(spread[live]**2)**.5)
    centre = float(np.mean(spread[masks[1]]**2)**.5)
    if rms>.8 or centre>.6:
        blocked.append('unstable_shape')
    if len(dev)>1 and any(np.std(dev[i]-row)<1e-6 for i in range(len(dev)) for row in dev[:i]):
        blocked.append('duplicate_shape')
    if min((dev[:,masks[0]].mean(1)+dev[:,masks[2]].mean(1))/2-dev[:,masks[1]].mean(1))<3:
        blocked.append('insufficient_depth')
    return dict(passes=len(dev), precise_cuts=precise, band_spread_rms_db=rms, dip_spread_rms_db=centre,
                extension_blocks=blocked, ceiling_db=1.5 if blocked else requested)


def shifted_residuals(paths,f,target,live):
    """Perturb feature positions by 1/24 octave. Never count these as captures."""
    runs = []
    for path in paths:
        a,y,_,_ = measure.load_text_export(path)
        for direction in (-1,1):
            x = f*2**(direction/24)
            if not measure.support_mask(a,x).all():
                return None
            row = measure.resample_log(a,y,x)-target
            runs.append(row-np.median(row[live]))
    return np.stack(runs)


def optimize(f,dev,live,masks,fs,count,allow,check,cap,qmax,limit,bank,delta,result,cut_q,shifted):
    """Compare joint moves to the 1.43 fit using the same three lenses and guards."""
    import common_eq as eq
    log = dict(incumbent=list(bank),candidates=0,replaced=False)
    result['mmm_search'] = log
    if not count:
        return bank,delta,result
    cuts, lifts = [], []
    region = masks[1]
    lo,hi = f[region][[0,-1]]
    deep = min(result['fit']['depth_before_db']) >= 2.
    for hz in np.unique(np.round(np.geomspace(f[live][0],f[live][-1],72),1)):
        centre = (f>=hz/2**.09)&(f<=hz*2**.09)
        mean = np.mean(dev[:,centre],axis=1)
        if min(mean)>.4:
            positive=False
        elif allow and deep and lo<=hz<=hi and max(mean)<-1.:
            positive=True
        else:
            continue
        for q in (1.25,1.5,2,2.5,3,3.5,4,4.5,5,5.5,6,6.5,7):
            if q > ((7 if limit>1.5 else qmax) if positive else cut_q):
                continue
            gain_max = limit if positive else (3.5 if cut_q>qmax else 2.5)
            for gain in np.arange(.5,gain_max+.01,.25):
                if not positive and (gain>2.5 or q>qmax):
                    core = np.abs(np.log(f/hz)) <= np.arcsinh(.5/q)
                    if min(dev[:,core].mean(1)) < .7*gain or min((dev[:,core]>0).mean(1)) < .75:
                        continue
                if positive and (gain>1.5 or q>qmax):
                    # A common transfer also lifts off-centre content. Demand
                    # a real deficit over the whole bell core on every pass.
                    k = np.abs(np.log(f/hz)) <= np.arcsinh(.5/q)
                    if max(dev[:,k].mean(1)) > -gain or np.max(np.ptp(dev[:,k],axis=0))>1.25:
                        continue
                b = (float(hz),float(q),float(gain if positive else -gain))
                if not check(b):
                    (lifts if positive else cuts).append(b)

    def shortlist(options):
        if not options:
            return []
        transfers = np.array([tunelib.peaking_db(f,*b,fs=fs) for b in options])
        scores = eq._objective(eq._batch_gains(f,live,dev,transfers))
        # Preserve varied widths and frequencies, including candidates
        # which improve only after a second bell controls their skirts.
        seen, picks, bins = set(), [], {}
        if options[0][2]<0:
            # No second cut can rescue excessive attenuation. Retain
            # candidates for a counterbalancing lift when available.
            if not lifts:
                scores[transfers[:,live].mean(1)<-.5] = -np.inf
        for i in np.argsort(-scores,kind='stable'):
            if not np.isfinite(scores[i]):
                break
            hz,q,g = options[i]
            key = (int(8*np.log2(hz)),q,g)
            if key in seen or bins.get(key[0],0)>=30:
                continue
            seen.add(key)
            bins[key[0]] = bins.get(key[0],0)+1
            picks.append((options[i],transfers[i]))
            if len(picks)>=125:
                break
        return picks

    neg,pos = shortlist(cuts),shortlist(lifts)
    moves = [([b],v) for b,v in neg+pos]
    if count>=2:
        moves += [([b,c],u+v) for i,(b,u) in enumerate(neg)
                  for c,v in neg[:i]+pos if abs(np.log2(b[0]/c[0]))>.25]
    initial = eq._batch_gains(f,live,dev,delta[None,:])
    score = float(eq._objective(initial)[0])
    log.update(candidates=len(moves),initial_score_db=score)
    best = score+.01
    window_limit = min(.275,max(result['fit']['worst_window_loss_db'])+.05)
    for start in range(0,len(moves),256):
        batch = moves[start:start+256]
        d = np.stack([x[1] for x in batch])
        ok = (np.max(d-cap,axis=1)<=1e-6)&(np.abs(np.mean(d[:,live],axis=1))<=.5)
        inds = np.flatnonzero(ok)
        if not len(inds):
            continue
        d = d[inds]
        gains = eq._batch_gains(f,live,dev,d)
        scores = eq._objective(gains)
        valid = np.all(gains>=np.maximum(initial-.02,-.02),axis=(0,1)) & (scores>best)
        for i in np.argsort(-scores,kind='stable'):
            if scores[i]<=best:
                break
            if not valid[i]:
                continue
            proposed,change = batch[inds[i]]
            if shifted is not None and np.max(eq.dense_losses(f,shifted,change[None,:]))>.35:
                continue
            stats = eq.metrics(f,dev,live,masks,change)
            if max(stats['dense_loss_db'])>.30 or max(stats['worst_window_loss_db'])>window_limit:
                continue
            if min(stats['depth_after_db']) < -.5 and max(change[region])>.1:
                continue
            bank,delta,best = proposed,change,float(scores[i])
            result['fit']=stats
            log.update(replaced=True,score_db=best)
    return bank,delta,result
