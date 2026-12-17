"""Read-only early energy checks. Windows cannot identify a reflecting surface."""
import numpy as np
from scipy import signal

import capture_audit
import decay
import measure


def comb_paths(hz, arrivals):
    hits = []
    for row in arrivals:
        cycles = hz * row['delay_ms'] / 1000
        for offset, polarity in ((.5,'same'), (0.,'inverted')):
            k = round(cycles-offset)
            if k >= 0 and k+offset > 0 and abs(cycles-k-offset) <= .08:
                hits.append(dict(delay_ms=row['delay_ms'], path_diff_cm=row['path_diff_cm'],
                                 possible_polarity=polarity))
    return hits


def classify(d, e, t, hits):
    """Local prominence in dB. These are cautions, never permission to boost."""
    if t < -3 and (abs(d)<1 or hits):
        return 'reflection_comb_null'
    if t > 2 and d > 1.5:
        return 'direct_driver_peak'
    if t > 2 and abs(d)<1 and e>1:
        return 'early_reflection_peak'
    return 'unresolved'


def inspect(ir, fs, band=None):
    x = np.asarray(ir,float)
    unknown = dict(status='missing_evidence')
    if (x.ndim != 1 or not np.isfinite(fs) or fs<16000 or len(x)<.05*fs
            or not np.isfinite(x).all() or not np.any(x)):
        return unknown
    # A short running energy estimate sets onset. Require separation from late noise.
    length = max(3, round(.00025*fs))
    energy = np.convolve(x*x, np.ones(length)/length, mode='valid')
    noise = float(np.mean(x[-round(.01*fs):]**2))
    peak = float(energy.max())
    if peak <= noise*100:
        return unknown
    first = int(np.flatnonzero(energy>=max(peak*.04,noise*100))[0])
    start = first + int(np.argmax(np.abs(x[first:first+length])))
    if len(x)-start < .04*fs:
        return unknown
    f = measure.common_grid(500, min(10000,fs*.45), 48)
    direct,_ = decay.fdw_response(x,fs,f,cycles=5,arrival_index=start,pre_ms=.2)
    def spectrum(y):
        n = max(len(y),int(fs))
        return 20*np.log10(np.maximum(np.interp(f,np.fft.rfftfreq(n,1/fs),
                                               np.abs(np.fft.rfft(y,n))),1e-15))
    early = x[start+round(.0015*fs):start+round(.012*fs)]
    e = spectrum(early * signal.windows.tukey(len(early),.1))
    t = spectrum(x)
    def prominence(db):
        return capture_audit.smooth_oct(f,db,12) - capture_audit.smooth_oct(f,db,1)
    dp,ep,tp = map(prominence,(direct,e,t))
    regions, features = [], []
    for lo,hi in [(500,2000),(2000,8000)]:
        if hi >= fs/2 or (band is not None and (band[1]<lo or band[0]>hi)):
            continue
        y = signal.sosfilt(signal.butter(3,[lo,hi],btype='bandpass',fs=fs,output='sos'),x)
        ys = y[start:]
        if np.mean(ys[:round(.005*fs)]**2) < 100*max(1e-30,np.mean(ys[-round(.01*fs):]**2)):
            continue
        arrivals = decay.reflections(y, fs, min_delay_ms=max(.25,1000/(hi-lo)),
                                     rel_threshold_db=-16.)['arrivals']
        region = dict(band_hz=[lo,hi], arrivals=arrivals)
        for ms in (5,10):
            j = round(ms*fs/1000)
            region['c%d_db'%ms] = float(10*np.log10(np.sum(ys[:j]**2)/max(1e-30,np.sum(ys[j:]**2))))
        regions.append(region)
        for i in signal.find_peaks(np.abs(tp),height=2,distance=5)[0]:
            if not lo<=f[i]<hi or t[i]<t.max()-25 or (band and not band[0]<=f[i]<=band[1]):
                continue
            hits = comb_paths(f[i],arrivals) if tp[i]<0 else []
            tag = classify(dp[i],ep[i],tp[i],hits)
            if tag=='direct_driver_peak' and comb_paths(f[i],arrivals):
                # A five-cycle window can include a very early bounce.
                tag = 'unresolved'
            if tag=='unresolved':
                continue
            features.append(dict(hz=round(float(f[i]),1), hypothesis=tag, comb_paths=hits,
                                 prominence_db=[round(float(a[i]),2) for a in (dp,ep,tp)],
                                 advice={'reflection_comb_null':'block_boost',
                                         'direct_driver_peak':'check_repeat_before_cut',
                                         'early_reflection_peak':'test_half_cut_only'}[tag]))
    return dict(status='advisory' if regions else 'missing_evidence', arrival_index=start,
                bands=regions, features=features,
                note='Direct-window, early and total local contrast. Windows overlap. Confirm with independent positions.')
