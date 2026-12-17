"""Read-only phase trials. No neighbouring crossover evidence means no release."""
import re
import numpy as np

import afpx
import align
import mdat
import measure
import stereo_pan
import tunelib as t


def _options(fs, channels):
    yield 'polarity', 0, {}, lambda f: -np.ones_like(f)
    for side,c in enumerate(channels):
        ref = c.get('phase_reference_hz')
        if c.get('fine_phase_available') and ref and c.get('phase_deg') == 0:
            for angle in np.arange(t.HELIX_PHASE_STEP_DEG,360,t.HELIX_PHASE_STEP_DEG):
                yield ('channel_phase',side,dict(degrees=float(angle),reference_hz=ref),
                       lambda f: t.helix_phase_rotation_H(f,angle,ref,fs))
    for order in [1,2]:
        for side,c in enumerate(channels):
            if c and not c.get('free_middle_slots'):
                continue
            for hz in np.geomspace(40,3000,62).round(1):
                for q in ([None] if order==1 else [.5,.7,1.,1.4,2.,2.8,4.]):
                    yield ('apf%d'%order,side,dict(hz=float(hz),q=q),
                           lambda f: t.allpass_H(f,hz,q,order,fs))


def _score(f,l,r):
    ratio = np.abs(l+r)/(np.abs(l)+np.abs(r))
    db = 20*np.log10(np.maximum(1e-4,ratio))
    theta = np.angle(l*np.conj(r))
    return dict(sum_db=float(db.mean()),mean_cos=float(np.cos(theta).mean()),
                mean_abs_deg=float(np.abs(np.degrees(theta)).mean())),db


def search(f,l,r,fs,channels=None,direct=None):
    if not np.isfinite(fs) or fs<44100 or fs>384000:
        raise ValueError('confirm a valid DSP sample rate')
    if len(f)<16 or any(np.any(~np.isfinite(v)) or np.any(abs(v)<=0) for v in (l,r)):
        raise ValueError('insufficient overlapping complex data')
    before,original = _score(f,l,r)
    if direct is not None:
        d0,orig_direct = _score(*direct)
    guard = np.geomspace(500.,4000.,512)
    windows = np.array_split(np.arange(len(f)),max(1,round(3*np.log2(f[-1]/f[0]))))
    def local_ok(change):
        return all(change[k].mean() >= -.25 for k in windows)
    best, rejected = {}, 0
    for kind,side,params,response in _options(fs,channels or [{},{}]):
        if kind=='polarity' and before['mean_cos']>-.8:
            continue
        h = response(guard)
        gd = float(np.max(abs(t.interaural_group_delay_ms(guard,h))))
        if not np.isfinite(gd) or gd>.5:
            rejected += 1
            continue
        z = response(f)
        after,db = _score(f,l if side else l*z,r*z if side else r)
        gain = after['sum_db']-before['sum_db']
        improvement = after['mean_cos']-before['mean_cos']
        if gain<.25 or improvement<.02 or not local_ok(db-original):
            continue
        if direct is not None:
            axis,a,b = direct
            h = response(axis)
            d1,d = _score(axis,a if side else a*h,b*h if side else b)
            if (d1['mean_cos']<d0['mean_cos'] or d1['sum_db']<d0['sum_db']
                    or np.min(d-orig_direct)<-1):
                continue
        score = gain + improvement
        if kind not in best or score>best[kind]['score']:
            best[kind] = dict(kind=kind,side=['left','right'][side],params=params,
                              score=score,sum_gain_db=gain,after=after,peak_lr_gd_ms=gd,
                              delay_warning=gd>.15)
    high = max((row['score'] for row in best.values()),default=0.)
    choice = next((row for row in best.values() if row['score']>=high-.2),None)
    return dict(before=before,trial=choice,ladder=list(best.values()),gd_rejections=rejected,
                direct_checked=direct is not None, status='hold_for_review' if choice else 'keep_current',
                plan_edits=[],predicted_not_measured=True,
                note='One-position prediction only. Confirm same preset, timing source, level, '
                     'channel map and measured pair sum. Check every adjacent junction with probe '
                     'and remeasure before any phase plan. Thresholds are heuristic.')


def _timing(item):
    h = item['header']
    fmt = h['rew'].get('format') or {}
    ref = fmt.get('timing_reference') or h.get('timing_reference_text')
    if (h.get('timing_reference') is not True or h.get('unsmoothed') is not True
            or fmt.get('kind')!='sweep' or ref not in ('acoustic','loopback')):
        raise ValueError('need unsmoothed sweeps with known timing references')
    if fmt.get('level_dbfs') is None or not np.isfinite(fmt['level_dbfs']):
        raise ValueError('missing sweep level in dBFS')
    source = re.search(r'reference played from (.+?) with',' '.join(h['lines']),re.I)
    if ref=='acoustic' and not source:
        raise ValueError('missing acoustic reference speaker')
    return ref,source.group(1) if source else None,fmt.get('level_dbfs')


def command(args):
    lo,hi = args.band
    if not 60<=lo<hi<=2000 or hi/lo<1.25:
        raise ValueError('select a shared passband within 60-2000 Hz')
    f = np.geomspace(lo,hi,1+round(96*np.log2(hi/lo)))
    paths = [args.left,args.right]
    stereo_pan.distinct(paths)
    a,b = [measure.load_complex(path,f) for path in paths]
    if _timing(a)!=_timing(b) or not np.all(a['phase_support'] & b['phase_support']):
        raise ValueError('timing, coherence, level or sweep coverage mismatch')
    channels = None
    if args.afpx or args.channels:
        if not args.afpx or not args.channels or len(args.channels)!=2 or len(set(args.channels))!=2:
            raise ValueError('supply one AFPX and two distinct output indices')
        c = afpx.channels(afpx.decode(args.afpx))
        if min(args.channels)<0 or max(args.channels)>=len(c):
            raise ValueError('invalid output indices')
        channels = [c[i] for i in args.channels]
    direct = None
    if hi>=500 and any(mdat.is_spec(p) for p in paths):
        if not all(mdat.is_spec(p) for p in paths):
            raise ValueError('use two saved impulses for direct comparison')
        axis = f[f>=500]
        direct = (axis,*(align.direct_response(p,axis) for p in paths))
    result = search(f,a['complex'],b['complex'],args.dsp_rate,channels,direct)
    result.update(band_hz=[lo,hi],dsp_rate_hz=args.dsp_rate,channels=args.channels)
    return result
