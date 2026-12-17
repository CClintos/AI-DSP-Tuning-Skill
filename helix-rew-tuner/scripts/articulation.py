"""Read-only musical event diagnostics from saved impulse responses."""
from pathlib import Path
import numpy as np
from scipy import signal
import decay
import mdat
import measure


def _ir(path, timed):
    if mdat.is_spec(path):
        m = mdat.select(path)
        sweep = m.get('sweep') or {}
        ir = sweep.get('ir')
        if not ir or m['kind'] != 'sweep':
            raise ValueError('need an actual sweep impulse, not a magnitude or RTA capture')
        if timed and not sweep.get('timing_reference_used'):
            raise ValueError('shared timing reference required for each sweep')
        lo, hi = m['valid_range_hz']
        if (lo and lo > 30) or (hi and hi < 250):
            raise ValueError('sweep must cover 30-250 Hz for these tests')
        x, fs, t = ir['samples'], ir['sample_rate_hz'], ir['start_time_s']
    elif path.lower().endswith('.wav'):
        import frames
        data, fs = frames.read_wav(path)
        if data.shape[1] != 1:
            raise ValueError('export a mono IR')
        x,t = data[:,0],0.
    else:
        if timed and measure.read_export_header(path)['timing_reference'] is False:
            raise ValueError('IR states no shared timing reference')
        x, fs, t = decay.load_ir_text_timed(path)
    x = np.asarray(x, float)
    if not np.isfinite([fs,t]).all() or not 8000 <= fs <= 384000 or not np.isfinite(x).all() or not np.any(x):
        raise ValueError('invalid or silent impulse')
    peak = int(np.argmax(abs(x)))
    if len(x)-peak < .4*fs:
        raise ValueError('need at least 400 ms after the IR peak')
    if not np.isfinite(t+peak/fs):
        raise ValueError('invalid impulse time axis')
    return x, int(round(fs)), t, t+peak/fs


def _db(x):
    return float(10*np.log10(max(float(x),1e-15)))


def _energy(x):
    return float(np.dot(x,x))


def _response(h, fs):
    """Two notes, 120 ms each. Compare separate contributions in the
    next note window. No attempt to turn energy ratios into audibility."""
    n = round(.12*fs)
    t = np.arange(n)/fs
    env = signal.windows.tukey(n,.35)
    def note(hz):
        stimulus = env*np.sin(2*np.pi*hz*t)
        y = signal.fftconvolve(h,stimulus)
        # Estimate arrival for this note and trial. Search only the +/-40 ms
        # capture tolerance plus 15 ms of trial delay, excluding late echoes.
        corr = signal.correlate(y,stimulus,mode='valid',method='fft')
        lo,hi = round(.005*fs),round(.115*fs)
        start = lo+int(np.argmax(abs(corr[lo:hi+1])))
        if start+2*n+round(.100*fs)>len(y):
            raise ValueError('incomplete burst decay window')
        return y,start
    notes = {hz:note(hz) for hz in (45,60,80,100)}
    result = []
    for f1,f2 in ((45,60),(60,80),(80,100),(100,80)):
        y,start = notes[f1]
        z,second_start = notes[f2]
        first = _energy(y[start:start+n])
        second = _energy(z[second_start:second_start+n])*.25
        if min(first,second) <= 1e-15:
            raise ValueError('insufficient output for burst comparison')
        for gap in (40,100):
            i = start+n+round(gap*.001*fs)
            tail = _energy(y[i:i+n])
            result.append(dict(first_hz=f1, next_hz=f2, gap_ms=gap,
                first_energy_db=_db(first), residual_energy_db=_db(tail),
                residual_vs_first_db=_db(tail/first),
                residual_vs_quieter_next_db=_db(tail/second)))
    t = np.arange(round(fs*.25))/fs
    kick = np.sin(2*np.pi*(52*t+2*(1-np.exp(-t/.018))))*np.exp(-t/.055)
    kick *= signal.windows.tukey(len(kick),.025)
    def centres(x):
        out = []
        for band in [(35,80),(100,200)]:
            sos = signal.butter(3,band,fs=fs,btype='bandpass',output='sos')
            y = signal.sosfiltfilt(sos,x)
            out.append(1000*float(np.average(np.arange(len(y)),weights=y*y))/fs)
        return out[0]-out[1]
    spread = centres(signal.fftconvolve(h,kick))-centres(np.pad(kick,(round(.06*fs),len(h)-round(.06*fs)-1)))
    return dict(low_minus_high_centroid_shift_ms=round(spread,3), notes=result)


def _position(pos, base, delays):
    paired = 'sub' in pos or 'front' in pos
    keys = ('sub','front','together') if paired else ('system',)
    if paired and pos.get('shared_time_and_gain') is not True:
        raise ValueError('confirm shared_time_and_gain for unnormalised sub, front and sum')
    paths = [str(Path(base)/pos[k]) for k in keys]
    if paired:
        import stereo_pan
        stereo_pan.distinct(paths)
    traces = [_ir(p,paired) for p in paths]
    fs = traces[0][1]
    if any(rate!=fs for _,rate,_,_ in traces):
        raise ValueError('IR sample rates must match')
    origin = traces[-1][3]
    grid = origin + (np.arange(round(.44*fs))-round(.06*fs))/fs
    if any(abs(p-origin)>.04 for _,_,_,p in traces):
        raise ValueError('check IR time origins, peaks differ by more than 40 ms')
    def render(trace, ms=0):
        x,_,t0,_ = trace
        return np.interp(grid-ms*.001,t0+np.arange(len(x))/fs,x,left=0,right=0)
    observed = render(traces[-1])
    # Compare late level to the strongest equal-duration segment after a
    # bass low-pass. Poor tail separation means residuals are upper bounds.
    lp = signal.sosfilt(signal.butter(4,250,fs=fs,output='sos'),observed)
    n = int(.04*fs)
    late = _db(_energy(lp[-n:])/max(1e-30,max(_energy(lp[i:i+n]) for i in range(0,len(lp)-n,n))))
    out = dict(name=pos.get('name',keys[-1]), measured_ir_model=_response(observed,fs),
               late_40ms_relative_db=round(late,2),status='descriptive_only')
    if late > -25:
        out.update(status='hold_for_review',reason='late energy or noise too high for reliable decay comparison')
        return out
    if paired:
        front = render(traces[1])
        ref = render(traces[0])+front
        freq = np.fft.rfftfreq(len(ref),1/fs)
        band = (freq>=35)&(freq<=200)
        obs,model = [np.fft.rfft(x)[band] for x in (observed,ref)]
        err = np.linalg.norm(obs-model)/max(1e-15,np.linalg.norm(obs))
        out['relative_complex_error'] = round(float(err),4)
        if err>.2 or not np.linalg.norm(obs):
            out.update(status='hold_for_review',reason='measured sum disagrees with timed solos')
            return out
        out['trials'] = []
        for d in delays:
            trial = _response(render(traces[0],d)+front,fs)
            out['trials'].append(dict(sub_delay_change_ms=d, **trial))
    return out


def articulation(spec, base):
    positions = spec.get('positions',[])
    delays = sorted({0.,*map(float,spec.get('delays_ms',[]))})
    if not positions or len(delays)>15 or not all(-15<=x<=15 for x in delays):
        raise ValueError('need positions and at most 15 delays including zero, within +/-15 ms')
    rows = [_position(p,base,delays) for p in positions]
    return dict(positions=rows, status='hold_for_review' if any(p['status']=='hold_for_review' for p in rows)
                else 'descriptive_only',
                note='Predictions from fixed IRs. Energy is relative to export scale. Compare against the zero trial at each position. '
                'A higher residual can mask a quieter note but does not prove masking. Centroid shifts are not delay settings. '
                'Confirm with timed junction checks, repeated MMM and listening.')

def early_spectrum(samples, fs, band):
    """Window sensitivity around the largest arrival. No direct-path assumption."""
    x = np.asarray(samples,float)
    lo,hi = map(float,band)
    if (x.ndim!=1 or not x.size or not np.all(np.isfinite(x)) or not np.any(x)
            or not np.isfinite(fs) or not 500<=lo<hi<=min(20000,fs/2)):
        raise ValueError('finite impulse and a supported 500 Hz to Nyquist analysis band required')
    peak = int(np.argmax(abs(x)))
    left = int(round(.001*fs))
    if peak<left or len(x)-peak < round(.020*fs):
        raise ValueError('need 1 ms before and 20 ms after the largest arrival')
    nfft = int(2**np.ceil(np.log2(fs*.1)))
    axis = np.fft.rfftfreq(nfft,1/fs)
    centres = 1000*2**(np.arange(-4,14)/3)
    centres = centres[(centres/2**(1/6)>=lo)&(centres*2**(1/6)<=hi)]
    if len(centres)<2:
        raise ValueError('need two complete third octaves')
    levels = []
    windows = [1.2,3.,8.,20.]
    for end in windows:
        right = round(fs*end/1000)
        excerpt = x[peak-left:peak+right].copy()
        fade = max(2,round(.0005*fs))
        ramp = np.sin(np.linspace(0,np.pi/2,fade))**2
        excerpt[:fade] *= ramp
        excerpt[-fade:] *= ramp[::-1]
        power = abs(np.fft.rfft(excerpt,nfft))**2
        levels.append([_db(np.mean(power[(axis>=c/2**(1/6))&(axis<c*2**(1/6))])) for c in centres])
    levels = np.array(levels)
    shape = levels-levels.mean(axis=1,keepdims=True)
    return dict(centres_hz=centres.round(1).tolist(),windows_ms=windows,
                relative_spectra_db=shape.round(3).tolist(),
                window_spread_db=np.ptp(shape,axis=0).round(3).tolist(),
                later_to_early_energy_db=round(_db(_energy(x[peak+round(.005*fs):peak+round(.020*fs)])/
                                                    _energy(x[peak-left:peak+round(.005*fs)])),3))


def early_review(spec, base):
    if not spec.get('captures') or not isinstance(spec['captures'],list):
        raise ValueError('early requires timed MDAT captures')
    rows = []
    for path in spec['captures']:
        m = mdat.select(str(Path(base)/path))
        sw = m.get('sweep') or {}
        ir = sw.get('ir')
        if not ir or not sw.get('timing_reference_used'):
            raise ValueError('early requires a time-referenced sweep impulse')
        band = spec.get('band_hz',[500,10000])
        lo,hi = m['valid_range_hz']
        if (lo and band[0]<lo) or (hi and band[1]>hi):
            raise ValueError('early analysis band outside measured range')
        rows.append(dict(name=m['name'],delay_ms=sw.get('delay_ms'),
                         **early_spectrum(ir['samples'],ir['sample_rate_hz'],band)))
    return dict(captures=rows,scope='Peak-relative, single position. Early reflections may remain. '
                'Use only in the driver passband. Window sensitivity alone cannot justify EQ.')
