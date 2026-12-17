"""Common-path midbass PEQ search and evidence guards for ordinary tuning."""
import json
from pathlib import Path

import numpy as np

import afpx
import audible
import stereo_pan
import measure
import midbass
import tunelib


def evidence(args):
    """Recompute from linked captures instead of trusting a report's approval."""
    path = getattr(args, 'midbass_spec', None)
    if not path:
        return None
    import audible_study
    p = Path(path).resolve()
    spec = json.loads(p.read_text(encoding='utf-8-sig'))
    audible_study.protect_output(spec, str(p.parent), getattr(args, 'out', None))
    if set(spec) != {'version', 'midbass'}:
        raise ValueError('supply a version 1 study with just the midbass section')
    r = audible_study.study(spec, str(p.parent))['evidence']['midbass']
    if r['status'] == 'hold_mixed_captures':
        raise ValueError('midbass capture mismatch (%s): hold EQ and timing, verify settings' %
                         r['pair']['status'])
    reasons = []
    if r.get('persistent'):
        reasons.append('persistent_dip')
    if r.get('excess_delay_guard') == 'hold_boost':
        reasons.append('excess_delay')
    if any(x['depth_db'] < 2 for x in r.get('sums', [])):
        reasons.append('shallow_sum')
    return dict(band=r['bands'][1], block_lift=reasons,
                phase_ceiling_db=r.get('ideal_phase_ceiling_db'),
                pair_status=r.get('pair', {}).get('status'))


def ceiling(f, cap, review):
    if not review or not review['block_lift']:
        return cap
    result = np.full(len(f), 3.) if cap is None else np.array(cap, float, copy=True)
    result[midbass.mask(f, review['band'])] = 0.
    return result


def traces(paths, f, target, live):
    data = []
    for path in paths:
        a, y, _, _ = measure.load_text_export(path)
        if (not np.all(np.isfinite(y)) or np.any(np.diff(a) <= 0) or
                not measure.support_mask(a, f).all() or np.max(np.diff(np.log2(a[(a>=f[0]) & (a<=f[-1])])), initial=0) > .09 or
                np.count_nonzero((a>=f[0]) & (a<=f[-1])) < 20):
            raise ValueError('need dense, complete midbass sum coverage')
        raw = measure.resample_log(a, y, f)
        dev = raw-target
        data.append(dev-np.median(dev[live]))
    return np.array(data)


def metrics(f, dev, live, masks, delta):
    """An unchanged level reference for each recording, including verification."""
    a = dev + delta
    rms = lambda x: np.sqrt(np.mean(x*x, axis=1))
    before, after = rms(dev[:,live]), rms(a[:,live])
    depth = lambda y: (np.mean(y[:,masks[0]],axis=1)+np.mean(y[:,masks[2]],axis=1))/2-np.mean(y[:,masks[1]],axis=1)
    # Include adjacent junctions. Inspect sliding quarter-octave windows.
    windows = [(f >= c/2**.125) & (f <= c*2**.125)
               for c in np.geomspace(f[0]*2**.125, f[-1]/2**.125, 24)]
    loss = np.max([rms(a[:,w])-rms(dev[:,w]) for w in windows], axis=0)
    def hearing(row, lens):
        band = (f[live][0],f[live][-1])
        return float(tunelib.audibility_score(f,row,band,lens=lens) -
                     tunelib.audibility_score(f,row+delta,band,lens=lens))
    return dict(before_db=before.tolist(), after_db=after.tolist(),
                erb_gain_db=[hearing(row,'erb') for row in dev],
                resolution_gain_db=[hearing(row,'resolution') for row in dev],
                improvement_db=(before-after).tolist(), worst_window_loss_db=loss.tolist(),
                depth_before_db=depth(dev).tolist(), depth_after_db=depth(a).tolist(),
                shift_db=float(np.mean(delta[live])), peak_db=float(np.max(delta)))


def search(f, dev, live, masks, fs, max_bands, boost, check, cap, q_max=5):
    """Fit bounded digital bells. Retain no edit as a competitor at each step."""
    initial = metrics(f, dev, live, masks, np.zeros(len(f)))
    allow = boost and min(initial['depth_before_db']) >= 2
    centres = np.unique(np.round(np.geomspace(f[live][0], f[live][-1], 55)))
    choices = []
    for hz in centres:
        centre = (f>=hz/2**.08)&(f<=hz*2**.08)
        residual = np.mean(dev[:,centre], axis=1)
        gains = []
        if min(residual) > .5:
            gains = [-.5,-1.,-1.5,-2.,-2.5]
        elif allow and max(residual) < -1 and f[masks[1]][0] <= hz <= f[masks[1]][-1]:
            gains = [.5,1.,1.5]
        for q in (1.5,2,3,4,5):
            if q > q_max:
                continue
            for g in gains:
                band = (float(hz),float(q),g)
                if not check(band):
                    choices.append((band,tunelib.peaking_db(f,*band,fs=fs)))
    selected, delta = [], np.zeros(len(f))
    best = 0.
    history = []
    for step in range(max_bands):
        moves = [(b,t) for b,t in choices if all(abs(np.log2(b[0]/x[0]))>.25 for x in selected)
                 and not (b[2]>0 and any(x[2]>0 for x in selected))]
        if not moves:
            break
        candidates = np.stack([delta+t for _,t in moves])
        viable = (np.max(candidates-cap,axis=1)<=1e-6)&(np.abs(np.mean(candidates[:,live],axis=1))<=.5)
        errors = np.array([np.sqrt(np.mean((candidates[:,live]+row[live])**2,axis=1)) for row in dev])
        gains = np.min(np.asarray(initial['before_db'])[:,None]-errors,axis=0)
        for i in np.argsort(-gains,kind='stable'):
            if gains[i] < best+.05:
                break
            if not viable[i]:
                continue
            stats = metrics(f,dev,live,masks,candidates[i])
            if min(stats['erb_gain_db']+stats['resolution_gain_db']) < -.02:
                continue
            if max(stats['worst_window_loss_db']) > .35:
                continue
            if min(stats['depth_after_db']) < -.5 and max(candidates[i][masks[1]]) > .1:
                continue
            picked = moves[i][0]
            selected.append(picked)
            delta = candidates[i]
            best = float(gains[i])
            history.append(dict(filter=picked, worst_improvement_db=best))
            break
        if len(selected) == step:
            break
    return selected, delta, dict(candidates=len(choices), steps=history,
                                 fit=metrics(f,dev,live,masks,delta))


def phase_fields(paths, f):
    import pipeline
    from types import SimpleNamespace
    fields = []
    for path in paths:
        a,y,p,_ = measure.load_text_export(path)
        if p is None:
            raise ValueError('sweep boost checks require measured phase')
        session = dict(meas_axis=a,measurement_phase=p,primary_db=measure.resample_log(a,y,f),
                       support=measure.support_mask(a,f))
        fields.append(pipeline._phase_fields(SimpleNamespace(trust_band=None),f,session)[1])
    return fields


def command(args):
    import pipeline
    if args.signal_path == 'dynamic':
        raise ValueError('common EQ needs a linear fixed signal path')
    fs = args.dsp_rate
    if not np.isfinite(fs) or fs < 44100:
        raise ValueError('supply a valid DSP sample rate')
    review = evidence(args)
    lo,hi = args.band
    if not 35 <= lo < hi <= 500 or hi/lo < 1.5:
        raise ValueError('choose a 35-500 Hz region spanning at least a factor of 1.5')
    bands = np.asarray(args.windows).reshape(3,2)
    if (bands[0,0]<lo or bands[-1,1]>hi or np.any(bands[:-1,1]>=bands[1:,0])):
        raise ValueError('order the three windows within the fit band')
    paths = args.sums + args.verify_sums
    pipeline._independent_capture_paths(paths)
    stereo_pan.distinct(paths)
    headers = [measure.read_export_header(p) for p in paths]
    kinds = {h['rew'].get('format',{}).get('kind') for h in headers}
    if 'sweep' in kinds and len(kinds)>1:
        raise ValueError('keep sweep and RTA comparisons separate')
    if 'sweep' not in kinds:
        measure.matched_power_headers(headers)
    q_max = 4 if len(args.sums)==1 and 'sweep' not in kinds else 5
    f = measure.common_grid(20.,20000.,96)
    region = (f>=lo/1.35)&(f<=hi*1.35)
    local = f[region]
    live = (local>=lo)&(local<=hi)
    masks = [midbass.mask(local, b) for b in bands]
    target = measure.load_target(pipeline.ASSETS_DEFAULT_TARGET if args.target=='default' else args.target,
                                 local,required_band=(local[0],local[-1]))
    dev = traces(args.sums,local,target,live)
    cap = np.full(len(f),1.5)
    if args.limits:
        cap = np.minimum(cap,audible.load_limits(args.limits,f)[0])
    cap = ceiling(f,cap,review)
    notes = []
    if bool(args.afpx) != bool(args.channels) or (args.routing and not args.afpx):
        raise ValueError('supply both --afpx and --channels for slot or routing checks')
    slots, banks = {}, {}
    check = lambda b: False
    routing = None
    count = args.max_bands
    if args.afpx:
        xml = afpx.decode(args.afpx)
        channels = afpx.channels(xml)
        if len(set(args.channels)) != len(args.channels) or any(c<0 or c>=len(channels) for c in args.channels):
            raise ValueError('select each contributing output exactly once')
        for c in args.channels:
            slots[c] = [v['slot_index'] for v in channels[c]['slots'] if v['free'] and v['dF'] not in pipeline.REFINE_END_SLOTS]
            banks[c] = [tuple(x[1:]) for x in pipeline._peq_bank(channels[c])]
            count = min(count,len(slots[c]))
            old = tunelib.cascade_db(f,banks[c],fs=fs)
            cap = np.minimum(cap,max(float(max(old)),3.)-old)
        guards = pipeline.load_guards(args.afpx,notes)
        move = pipeline.guard_move_check(guards,args.channels,f,fs)
        if move:
            check = lambda b: move(None,b)
        if args.routing:
            import budget
            routing = budget.routing_model(args.routing,xml,fs)
            if not set(slots).issubset(routing()):
                raise ValueError('routing must include each selected channel')
    # Hold positive gain unless the explicit trial is requested. A trial
    # never bypasses an excess-delay, persistent-dip or headroom veto.
    allow = args.trial_lift and not (review and review['block_lift'])
    phase = dict(blocked=0, status='unavailable')
    if allow and 'sweep' in kinds:
        try:
            fields = phase_fields(args.sums,f)
        except ValueError as exc:
            notes.append('No trusted sweep phase for lift: '+str(exc))
            allow = False
        else:
            phase['status'] = 'screened'
            vehicle_check = check
            def check(band):
                if band[2]>0 and any(tunelib.boost_gate_verdict(
                        field,band[0],band[1],fs=fs)['verdict']=='BLOCK' for field in fields):
                    phase['blocked'] += 1
                    return True
                return vehicle_check(band)
    selected,delta,result = search(local,dev,live,masks,fs,count,allow,check,cap[region],q_max)
    if phase['status']=='screened':
        phase['fit'] = [tunelib.gate_boost_bands(field,selected,fs=fs)[1]['worst'] for field in fields]
    result['phase_gate'] = phase
    held = []
    if any(h['unsmoothed'] is not True for h in headers):
        held.append('unverified_smoothing')
    if count == 0:
        held.append('no_shared_slots')
    if args.verify_sums:
        test = traces(args.verify_sums,local,target,live)
        assessment = metrics(local,test,live,masks,delta)
        result['verification'] = assessment
        if min(assessment['erb_gain_db']+assessment['resolution_gain_db']) < -.02:
            held.append('audibility_proxy_regression')
        if min(assessment['improvement_db'])<.1 or max(assessment['worst_window_loss_db'])>.35:
            held.append('verification')
        if any(g>0 for _,_,g in selected) and min(assessment['depth_before_db']) < 2:
            held.append('shallow_verification')
    else:
        held.append('no_verification')
    if any(g>0 for _,_,g in selected):
        held.append('positive_gain_trial')
        if args.verify_sums and 'sweep' in kinds:
            try:
                tests = phase_fields(args.verify_sums,f)
                phase['verification'] = [tunelib.gate_boost_bands(field,selected,fs=fs)[1]['worst']
                                         for field in tests]
                if 'BLOCK' in phase['verification']:
                    held.append('verification_phase_block')
            except ValueError:
                held.append('verification_phase_unknown')
    if args.signal_path!='linear':
        held.append('unconfirmed_linear_path')
    if not args.all_paths or not slots:
        held.append('unconfirmed_common_path')
    if min(result['fit']['improvement_db'])<.1:
        held.append('small_change')
    if None in kinds:
        held.append('unverified_capture_type')
    if not routing:
        held.append('unknown_routing')
    else:
        peaks = routing({c:bank+selected for c,bank in banks.items()})
        result['routing'] = dict(before=routing(),after=peaks)
        if any(peaks[c]['possible_overload'] for c in slots):
            held.append('routing_overload')
    if np.any(tunelib.cascade_db(f,selected,fs=fs)>cap+1e-6):
        held.append('full_bank_limit')
    edits = [dict(id='shared-%d-%d'%(i,c),kind='filter_slot',channel=c,slot=free[i],
                  F=b[0],Q=b[1],G=b[2],type_code='17') for c,free in slots.items()
             for i,b in enumerate(selected)]
    return dict(filters=selected,search=result,midbass=review,notes=notes,
                band_hz=list(args.band),windows=bands.tolist(),target=args.target,dsp_rate_hz=fs,
                sums=args.sums, verification_sums=args.verify_sums, afpx=args.afpx,
                fit_q_max=q_max,
                plan_edits=[] if held else edits, trial_slots=edits,
                status='keep_current' if not selected else ('hold_for_review' if held else 'review_edits'),
                hold_reasons=held,predicted_not_measured=True,
                instruction='Use one identical transfer on all contributing paths exactly once. Never apply a subset.')
