"""Advisory screen for isolated front and differential rear measurements."""
import numpy as np
import mdat
import measure
import stereo_pan


def arrival(paths, headers):
    delays = []
    for path, header in zip(paths, headers):
        fmt = header['rew'].get('format') or {}
        if (not mdat.is_spec(path) or fmt.get('timing_reference') != 'loopback'
                or header['timing_reference'] is not True):
            return None
        sweep = mdat.select(path).get('sweep') or {}
        ir = sweep.get('ir')
        d = sweep.get('delay_ms')
        if not ir or d is None or sweep.get('timing_reference_used') is not True:
            return None
        x = np.abs(ir['samples'])
        rate = ir['sample_rate_hz']
        if (not len(x) or not np.all(np.isfinite(x)) or not np.isfinite(d)
                or not np.isfinite(rate) or rate <= 0 or not x.max()):
            return None
        peak = 1000*(ir['start_time_s'] + np.argmax(x)/rate)
        if not np.isfinite(peak) or abs(peak-d) > 2000/rate:
            return None
        delays.append(d)
    return delays[1]-delays[0]


def screen(f, front, rear, matched, lag):
    def level(x, lo, hi):
        y = x[(f>=lo)&(f<=hi)]
        if len(y)<6 or not np.all(np.isfinite(y)):
            raise ValueError('missing rear-fill band evidence')
        return float(y.max()+10*np.log10(np.mean(10**((y-y.max())/10))))

    ref = level(rear,500,2000)
    leakage = {label:round(level(rear,lo,hi)-ref,2) for label,lo,hi in (
        ('80_160',80,160),('4500_9000',4500,9000))}
    delta = round(ref-level(front,500,2000),2) if matched else None
    trials = [] if not matched else [
        dict(target_db=t, trim_delta_db=round(t-delta,2)) for t in (-12,-15) if t<=delta]
    return dict(status='advisory',rear_minus_front_db=delta,
                level_in_range=None if delta is None else -16<=delta<=-10,
                stopbands_vs_mid_db=leakage,possible_leakage=max(leakage.values())>-10,
                rear_later_ms=lag, delay_in_range=None if lag is None else 15<=lag<=25,
                trial_delay_delta_ms=None if lag is None or not 0<lag<15 else round(20-lag,3),
                attenuation_trials=trials,
                note='500-2000 Hz log-frequency mean power. Check rear bandwidth near 250-3500 Hz. '
                     'Stopband energy can include noise. Ranges are trial preferences, not limits. '
                     'Delay uses saved loopback peaks only. Check for reflections and echo. '
                     'Test delay separately, confirm routing and headroom, then blind compare '
                     'trim cuts with overall playback loudness rematched. No edits approved.')


def command(args):
    paths = [args.front,args.rear]
    stereo_pan.distinct(paths)
    headers = [measure.read_export_header(p) for p in paths]
    formats = [h['rew'].get('format') or {} for h in headers]
    kinds = {fmt.get('kind') for fmt in formats}
    if kinds not in ({'sweep'},{'rta'}):
        raise ValueError('need two REW sweeps or two octave RTA captures')
    if any(h['unsmoothed'] is not True for h in headers):
        raise ValueError('need unsmoothed exports')
    for key in ('mic_serial','mic_cal_file'):
        if len({h['rew'].get(key) for h in headers})>1:
            raise ValueError('incompatible microphone metadata')
    if kinds=={'rta'}:
        if measure.matched_power_headers(headers):
            raise ValueError('incomplete RTA metadata')
    elif len({fmt.get('level_dbfs') for fmt in formats})>1:
        raise ValueError('incompatible sweep levels')
    grid = measure.common_grid(80,9000,48)
    curves = []
    for path in paths:
        f,spl,*_ = measure.load_text_export(path)
        if (not measure.support_mask(f,grid).all() or
                np.max(np.diff(np.log2(f[(f>=80)&(f<=9000)])))>.18):
            raise ValueError('need continuous 80-9000 Hz support')
        curves.append(measure.resample_log(f,spl,grid))
    lag = arrival(paths,headers) if args.shared_clock and kinds=={'sweep'} else None
    return screen(grid,*curves,args.matched_level,lag)
