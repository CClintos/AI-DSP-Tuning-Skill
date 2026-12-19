"""Sequential ear-position measurements. Read-only, no automatic steering."""
import re

import numpy as np
from scipy import signal

import decay
import mdat
import measure
import stereo_pan
import tunelib


def centre(f, h, timed):
    ll, lr, rl, rr = h
    l, r = ll+rl, lr+rr
    scale = np.maximum(abs(l),abs(r))
    valid = (np.minimum(abs(l),abs(r)) > scale.max()*1e-4)
    if valid.sum()<8:
        raise ValueError('insufficient mono energy at both ears')
    left,right = [np.where(valid,20*np.log10(np.maximum(abs(z),1e-30)),np.nan) for z in (l,r)]
    phases = [np.where(valid,np.angle(z,deg=True),np.nan) for z in (l,r)] if timed else [None,None]
    bands = []
    edge = 200.
    while edge<9999:
        end = min(10000.,edge+float(tunelib.erb_hz(edge)))
        bands.append((edge,end))
        edge=end
    rows = tunelib.band_itd_ild(f,left,right,*phases,bands=bands,min_bins=8)
    for row in rows:
        sel = (f>=row['f_lo'])&(f<=row['f_hi'])
        if not np.all(valid[sel]):
            row['ild_db'] = None
        if (row['f_hi']>1500 or row['ild_db'] is None or
                (row.get('itd_fit_quality') or 0)<.6):
            row['itd_us'] = None
    return rows


def correlations(x,fs):
    """Common-clock centre impulses, preserving relative arrival times."""
    ll,lr,rl,rr = x
    stereo = np.array([ll+rl,lr+rr])
    peak = np.max(abs(stereo))
    if not peak or np.min(np.max(abs(stereo),axis=1)) < peak*1e-4:
        return []
    start = np.flatnonzero(np.max(abs(stereo),axis=0) >= peak*.1)[0]
    if start+round(.26*fs)>len(ll):
        return []
    rows=[]
    for hz in (250,500,1000,2000,4000,8000):
        if hz*2**.5>=fs/2:
            continue
        sos=signal.butter(3,[hz/2**.5,hz*2**.5],btype='bandpass',fs=fs,output='sos')
        ir=signal.sosfilt(sos,stereo)[:,start:]
        row={'hz':hz}
        for name,a,b in [('early',0,.08),('late',.08,.25)]:
            l,r=ir[:,round(a*fs):round(b*fs)]
            energy=np.mean(np.array([l,r])**2,axis=1)
            if np.any(energy<=10*np.mean(ir[:,-round(.01*fs):]**2,axis=1)) or min(energy)<peak**2*1e-13:
                row[name]=None
                continue
            n=round(.001*fs)
            c=signal.correlate(l,r,method='fft')
            row[name]=float(max(abs(c[len(l)-1-n:len(l)+n]))/(np.linalg.norm(l)*np.linalg.norm(r)))
        rows.append(row)
    return rows


def aligned_impulses(paths):
    if not all(mdat.is_spec(p) for p in paths):
        return None
    try:
        ir=[decay._mdat_ir(p) for p in paths]
    except ValueError:
        return None
    fs=ir[0][1]
    if any(abs(rate-fs)>.01 or t is None or not np.isfinite(x).all() for x,rate,t in ir):
        return None
    origin=max(t for _,_,t in ir)
    axis=np.arange(round((min(t+len(x)/fs for x,_,t in ir)-origin)*fs))/fs+origin
    if len(axis)<.26*fs or fs<=16000:
        return None
    return np.array([np.interp(axis,np.arange(len(x))/fs+t,x) for x,_,t in ir]),fs


def command(args):
    paths=args.captures
    stereo_pan.distinct(paths)
    f=measure.common_grid(200,10000,192)
    loaded=[measure.load_complex(p,f) for p in paths]
    headers=[r['header'] for r in loaded]
    formats=[h['rew'].get('format') or {} for h in headers]
    refs={fmt.get('timing_reference') for fmt in formats}
    if (any(h['unsmoothed'] is not True or h['timing_reference'] is not True for h in headers)
            or len(refs)!=1 or not refs.issubset({'loopback','acoustic'})
            or len({fmt.get('level_dbfs') for fmt in formats})!=1
            or formats[0].get('level_dbfs') is None):
        raise ValueError('need four unsmoothed timed sweeps with matching level and reference type')
    speakers={m.group(1).upper() for h in headers for line in h['lines']
              if (m:=re.search(r'played from speaker\s+(\w+)',line,re.I))}
    if len(speakers)>1:
        raise ValueError('inconsistent acoustic timing speakers')
    timed=args.shared_clock and refs=={'loopback'}
    valid=np.logical_and.reduce([r['phase_support'] for r in loaded])
    matrix=np.array([np.where(valid,r['complex'],0j) for r in loaded])
    bands=centre(f,matrix,timed)
    ild=[r['ild_db'] for r in bands if r['ild_db'] is not None]
    if not ild:
        raise ValueError('no shared measured band')
    ir=aligned_impulses(paths) if timed else None
    reflection = None
    if ir:
        raw,fs=ir
        y=signal.sosfilt(signal.butter(3,[1500,8000],btype='bandpass',fs=fs,output='sos'),raw)
        start=np.argmax(abs(y),axis=1)
        a,b=round(.0002*fs),round(.002*fs)
        if all(a<=i<len(v)-b and abs(v[i])>20*np.std(v[-round(.01*fs):])
               for v,i in zip(y,start)):
            db=[10*np.log10(max(1e-30,sum(v[i+a:i+b]**2))/sum(v[i-a:i+a]**2))
                for v,i in zip(y,start)]
            reflection=dict(left_near_minus_far_db=float(db[0]-db[1]),
                            right_near_minus_far_db=float(db[3]-db[2]),
                            window_ms=[.2,2],note='Early energy includes driver ringing and reflections.')
    comb_boost_risk_bands = [
        dict(f_lo=r['f_lo'], f_hi=r['f_hi'], ild_db=round(float(r['ild_db']), 2))
        for r in bands
        if r.get('ild_db') is not None
        and r['f_hi'] >= 250.0
        and r['f_lo'] <= 4000.0
        and abs(r['ild_db']) >= 4.0
    ]
    return dict(status='advisory',early_energy=reflection,cross_ear_time=bool(timed),bands=bands,
                comb_boost_risk_bands=comb_boost_risk_bands,
                median_ild_db=float(np.median(ild)),iacc=correlations(*ir) if ir else None,
                note='Positive means left louder or earlier. Confirm unchanged seat, level and '
                     'same reference speaker within each pair. Timing requires fixed loopback '
                     'and --shared-clock. IACC requires saved impulses at matched gain. '
                     'comb_boost_risk_bands flags ear-divergent bands (|ILD| >= 4 dB, 250-4000 Hz) '
                     'where boosting a spatial-average dip risks a better-ear coloration peak. '
                     'Sequential captures are proxies. No delay or gain is approved.')
