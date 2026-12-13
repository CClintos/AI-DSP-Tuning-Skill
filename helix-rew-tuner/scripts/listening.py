"""Optional evidence for audible-study. No tune edits or automatic approvals."""
import os
import numpy as np
import frames
import measure
import mmm

PROBES = [360, 740, 1460, 2980]


def load_signal(rate):
    """One 10 second pattern. Do not normalise sections independently."""
    t = np.arange(rate*10)/rate
    def gate(start,stop):
        return np.clip(np.minimum(t-start, stop-t)/.02,0,1)
    voice = sum(np.sin(2*np.pi*f*t+i*i) for i,f in enumerate(PROBES)) / 4
    bass = np.sin(2*np.pi*80*t)
    return voice*(gate(0,2)+gate(4,10)) + bass*(gate(2,4)+gate(5,7))


def vocal_load(spec, base):
    if spec.get('fixed_gain_and_mic') is not True:
        raise ValueError('confirm fixed_gain_and_mic with no AGC or normalisation')
    x,fs = frames.read_wav(os.path.join(base,spec['recording']))
    fs = int(fs)
    start = float(spec['pattern_start_s'])
    if not 0 <= start <= len(x)/fs-10 or fs<8000 or x.shape[1]!=1:
        raise ValueError('need full ten-second pattern on a mono fixed mic recording')
    x = x[round(start*fs):round(start*fs)+10*fs,0]
    if not np.all(np.isfinite(x)) or np.max(abs(x))>=.999:
        raise ValueError('invalid recording or possible clipping')
    n=round(.2*fs)
    def levels(t, hz):
        i=round(t*fs)
        w=np.hanning(n)
        return np.array([20*np.log10(max(1e-12,abs(np.sum(
            x[i:i+n]*w*np.exp(-2j*np.pi*f*np.arange(n)/fs)))*2/w.sum())) for f in hz])
    def med(times, hz=PROBES):
        return np.median([levels(t,hz) for t in times],axis=0)
    ref = med([.4,.8,1.2])
    repeat = med([4.2,4.5])
    bass_only = med([2.4,2.8,3.2])
    loaded = med([5.25,5.7,6.25,6.6])
    recovered = med([8.4,9.2])
    check = [float(levels(t,[80])[0]) for t in (1,3,6)]
    if min(check[1:]) < max(-100,check[0]+15) or abs(check[1]-check[2])>3:
        return dict(status='hold_for_review',reason='check recording offset and bass excitation',bass_dbfs=check)
    rows=[]
    for i,hz in enumerate(PROBES):
        drift=abs(ref[i]-repeat[i])
        baseline=(ref[i]+repeat[i])/2
        if min(ref[i],repeat[i]) < max(-100,bass_only[i]+25) or drift>.5:
            rows.append(dict(hz=hz,hold='weak, contaminated or unstable probe'))
            continue
        rows.append(dict(hz=hz, repeat_gap_db=round(float(drift),3),
            loaded_delta_db=round(float(loaded[i]-baseline),3),
            recovery_db=[round(float(levels(t,[hz])[0]-baseline),3) for t in (7.05,7.35,7.75)],
            final_delta_db=round(float(recovered[i]-baseline),3)))
    return dict(status='hold_for_review' if any('hold' in r for r in rows) else 'descriptive_only',
                lines=rows,recovery_window_start_ms=[50,350,750],
                note='Repeat before interpreting. Probe movement is not a diagnosis of distortion or masking.')


def contrast(spec):
    rows=spec.get('trials',[])
    if not rows:
        return dict(status='unknown')
    axes=('centre','space','head_turn')
    if spec.get('blind') is not True or any(not abs(float(r['level_difference_db']))<=.5
        or any(r[k] not in ('baseline','candidate','tie') for k in axes) for r in rows):
        raise ValueError('need blind matched-level votes on centre, space and head_turn')
    counts={k:{v:sum(r[k]==v for r in rows) for v in ('baseline','candidate','tie')} for k in axes}
    cost=any(r[k]=='baseline' for r in rows for k in ('centre','head_turn'))
    status='insufficient' if len(rows)<4 or len({r['track'] for r in rows})<2 else (
        'hold_for_review' if cost else 'descriptive_only')
    return dict(status=status,votes=counts,
                note='Report width and centre stability separately. A vote for space cannot erase a focus loss.')


def seat(spec):
    if spec.get('same_mount_and_scale') is not True:
        raise ValueError('confirm identical sensor, axis, mounting and reference scale')
    rows=[]
    for r in spec['bands']:
        hz,a,b,p,q=map(float,(r['hz'],r['baseline_rms'],r['candidate_rms'],
                              r['baseline_spl_db'],r['candidate_spl_db']))
        if not np.isfinite([hz,a,b,p,q]).all() or min(a,b)<=0 or not 15<=hz<=200:
            raise ValueError('invalid seat acceleration or SPL')
        if abs(q-p)>.5:
            rows.append(dict(hz=hz,hold='acoustic bass levels differ by more than 0.5 dB'))
        else:
            rows.append(dict(hz=hz,acceleration_change_db=round(float(20*(np.log10(b)-np.log10(a))),2)))
    return dict(status='unknown' if not rows else 'hold_for_review' if any('hold' in r for r in rows)
                else 'descriptive_only',bands=rows,note='Mechanical coupling only. No sub gain recommendation.')


def quadrature(spec,base):
    """Recover C = E[A conj(B)] with a -j copy on B. Check another sum."""
    import pipeline
    if spec.get('verified_routes') is not True:
        raise ValueError('confirm independent verified routes, identical gains and matched MMM passes')
    paths=[os.path.join(base,spec[k]) for k in ('a','b','together','quadrature','validation')]
    import stereo_pan
    stereo_pan.distinct(paths)
    pipeline._independent_capture_paths(paths)
    lo,hi=map(float,spec['band_hz'])
    tau=float(spec['validation_delay_ms'])
    if not 20<=lo<hi<=16000 or not 0<tau<=30:
        raise ValueError('check quadrature band and independent validation delay')
    f=mmm.GRID
    band=(f>=lo)&(f<=hi)
    traces=[]
    for path in paths:
        axis,db,phase,_=measure.load_text_export(path)
        if phase is not None or not measure.read_export_header(path)['unsmoothed']:
            raise ValueError('use unsmoothed MMM magnitude captures')
        if not measure.support_mask(axis,f)[band].all():
            raise ValueError('incomplete quadrature coverage')
        traces.append(mmm._p(measure.resample_log(axis,db,f)))
    a,b,t,q,v=traces
    c=(t-a-b+1j*(a+b-q))/2
    valid=band & (abs(c)<=np.sqrt(a*b)*(1+1e-8)) & (abs(mmm._db(a/b))<=10)
    frac=float(valid.sum()/max(1,band.sum()))
    sensitive=valid & (abs(np.sin(2*np.pi*f*tau/1000))>=.25)
    if valid.sum()<12 or frac<.8 or sensitive.sum()<.5*valid.sum():
        return dict(status='hold_for_review',retained=frac,reason='insufficient physical or validation coverage')
    predicted=mmm.predict_power(f,a,b,c,tau)
    err=abs(mmm._db(predicted/v))
    p90=float(np.percentile(err[sensitive],90))
    result=dict(retained=frac,validation_p90_db=p90,
                note='Experimental only. Check noise floor, repeat and verify any trial independently.')
    if p90>1 or float(np.percentile(err[valid],90))>1:
        return dict(result,status='hold_for_review',reason='held-out sum mismatch')
    trials=sorted({0.,*map(float,spec.get('delays_ms',[]))})
    if len(trials)>41 or not all(-15<=d<=15 for d in trials):
        raise ValueError('up to 41 delays including zero within +/-15 ms')
    rows,_=mmm.alignment_table(f,a,b,c,(lo,hi),valid,mmm._db(t),trials,try_invert=False)
    return dict(result,status='experimental_only',trials=rows)
