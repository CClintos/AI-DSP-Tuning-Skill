"""Bounded joint refinement of two measured existing banks; proposals only."""
from functools import lru_cache
import numpy as np
import stereo_pan
import judging
import measure
import tunelib


def _balance_moves(f, current, used, band, mismatch):
    """Try opposite gain steps at overlapping bells outside the solo shortlist.
    The current signed residual sets direction and size, never a fixed blend.
    """
    for i, left in enumerate(current[0]):
        if left is None or (0, i) in used or not band[0] <= left[0] <= band[1]:
            continue
        for j, right in enumerate(current[1]):
            if right is None or (1, j) in used or not band[0] <= right[0] <= band[1]:
                continue
            if abs(np.log2(left[0]/right[0])) > min(1/6, .5/max(left[1], right[1])):
                continue
            error = np.interp(np.sqrt(left[0]*right[0]), f, mismatch)
            # Split the mismatch across the two sides, up to 1.5 dB each.
            steps = min(6, int(round(abs(error)*2)))
            if not steps:
                continue
            for n in sorted({steps, max(1, steps//2), (steps+1)//2}):
                shift = float(np.sign(error)*n*.25)
                gains = (left[2]-shift, right[2]+shift)
                if not all(-15 <= g < 0 for g in gains):
                    continue
                yield [(None, None, side, idx, 'refit', old, (*old[:2], gains[side]))
                       for side, idx, old in ((0, i, left), (1, j, right))]


RANK_VERSION = 'stereo.2'


def decision(metrics, margin):
    """One primary tonal objective. Correlated views cannot buy extra votes."""
    m = metrics
    solo, lr = m['solo'], m['lr']
    primary = m.get('system', m.get('centre', solo))
    spatial = min(lr, m['region']) < -margin and lr < 0 and solo <= .02
    if primary < -margin:
        reason = 'primary_tone'
    # Opposite L/R corrections can widen the unknown-phase interval even
    # when the independent stereo sum is unchanged. Permit a bounded tie
    # only for a clear balance win, never a local regression.
    elif spatial and primary <= .25 and m.get('uncorrelated', solo) <= .02:
        reason = 'balance'
    elif primary <= .02 and solo < -margin:
        reason = 'solo_in_primary_tie'
    elif primary <= .02 and m['removals_only'] and solo <= .02 and lr <= .02:
        reason = 'simpler'
    else:
        reason = None
    priority = ('primary_tone','balance','solo_in_primary_tie','simpler',None).index(reason)
    key = (priority, primary, lr, m.get('intermediate', 0.), solo, m['count'])
    return key, reason


def refine_pair(f, runs, target, banks, support, band, fs, max_edits=4, ceilings=None, move_checks=None, together=None, finalist_check=None, system=None):
    if not np.isfinite(fs) or fs <= 0 or not 1 <= max_edits <= 8:
        raise ValueError('confirmed positive DSP rate and 1-8 edits required')
    sel = support & (f >= band[0]) & (f <= band[1])
    if np.count_nonzero(sel) < 8 or np.any(((f >= band[0]) & (f <= band[1])) & ~support):
        raise ValueError('both sides must cover the full refinement band')
    mean = [tunelib.mmm_power_pool(r) for r in runs]
    anchor = tunelib.validated_anchor_offset(f, (mean[0]+mean[1])/2, target, confidence=sel.astype(float))
    dev = [x-target-anchor for x in mean]
    old = [[tuple(b) for b in bank] for bank in banks]
    base_transfer = [tunelib.cascade_db(f, b, fs=fs) for b in old]
    profiles = [tunelib.capture_repeatability(f, r, band=band, support=sel) for r in runs]
    if any(p['level_spread_db'] > .75 for p in profiles):
        raise ValueError('MMM repeat levels differ by more than 0.75 dB; resolve playback level or mic coverage before joint refinement')
    margins = [max(.5, 2*p['noise_db']) for p in profiles]
    lr_sel = sel & (f >= 200) & (f <= 5000)
    if np.count_nonzero(lr_sel) < 8:
        raise ValueError('joint refinement needs common support in 200-5000 Hz')

    if together is not None and (np.shape(together)!=np.shape(f) or not np.isfinite(together[sel]).all()):
        raise ValueError('matched Both needs complete measured coverage')
    rejected = {}
    def reject(reason):
        rejected[reason] = rejected.get(reason,0)+1

    @lru_cache(maxsize=512)
    def side_eval(s, bank):
        transfer = tunelib.cascade_db(f, [b for b in bank if b is not None], fs=fs)-base_transfer[s]
        return transfer, judging.scorecard(f,dev[s],dev[s]+transfer,sel,margins[s])

    def evaluate(pair):
        transfers, cards = zip(*(side_eval(i,tuple(b)) for i,b in enumerate(pair)))
        after = [dev[s]+transfers[s] for s in range(2)]
        lr = float(np.sqrt(np.mean(tunelib.masked_erb_smooth(f, after[0]-after[1], lr_sel)[lr_sel]**2)))
        return transfers, cards, lr

    _, baseline, base_lr = evaluate(old)
    base_cost = np.mean([c['before']['total'] for c in baseline])
    ceilings = ceilings or [np.full(len(f), 3.), np.full(len(f), 3.)]

    # At each bin the change in |L-R| is worst at one of the extreme
    # repeat differences (the ERB smoother is linear in dB). No pass pairing
    # or quadratic expansion is needed, even with unequal repeat counts.
    sm = [np.array([tunelib.masked_erb_smooth(f, r, sel) for r in side]) for side in runs]
    extremes = np.array([sm[0].min(0)-sm[1].max(0), sm[0].max(0)-sm[1].min(0)])[:, sel]

    def local_loss(transfer):
        delta = tunelib.masked_erb_smooth(f, transfer[0]-transfer[1], sel)[sel]
        return float(np.max(np.abs(extremes+delta)-np.abs(extremes)))

    @lru_cache(maxsize=512)
    def pass_ok(side, bank):
        transfer,_ = side_eval(side,bank)
        for run in runs[side]:
            d = run-target-anchor
            if judging.scorecard(f,d,d+transfer,sel,margins[side])['verdict']=='regressed':
                return False
        return True

    # Widening coverage must not dilute the original vocal-band test.
    regions = [lr_sel & (f<700), lr_sel & (f>=700)]
    regions = [mask for mask in regions if mask.sum()>=8]
    def regional_lr(transfers):
        diff = mean[0]-mean[1]+transfers[0]-transfers[1]
        return np.array([np.sqrt(np.mean(tunelib.masked_erb_smooth(f,diff,m)[m]**2)) for m in regions])
    baseline_regions = regional_lr([0.,0.])

    def repeat_check(pair):
        transfers = [side_eval(s,tuple(pair[s]))[0] for s in range(2)]
        common = float(np.mean((transfers[0]+transfers[1])[sel])/2)
        changes = []
        for side in range(2):
            # Only the common level may move. Retain the L/R difference.
            delta = transfers[side]-common
            changes.append([round(tunelib.perceptual_score(f,r-target-anchor+delta,mask=sel)['total']-
                                  tunelib.perceptual_score(f,r-target-anchor,mask=sel)['total'],5)
                            for r in runs[side]])
        conflict = any(min(x)<-.05 and max(x)>.05 for x in changes)
        return dict(common_shift_db=common,pass_changes=changes,conflict=conflict)

    def assess(pair):
        transfer, cards, lr = evaluate(pair)
        regional = regional_lr(transfer)-baseline_regions
        if max(regional)>.25:
            return None
        if local_loss(transfer) > .5 or lr > base_lr+.25 or any(c['verdict'] == 'regressed' for c in cards):
            return None
        for side in range(2):
            before_sm = tunelib.masked_erb_smooth(f, dev[side], sel)
            after_sm = tunelib.masked_erb_smooth(f, dev[side]+transfer[side], sel)
            dug = np.maximum(-after_sm, 0)-np.maximum(-before_sm, 0)
            if np.max(dug[sel]) > .5:
                return None
            if move_checks and move_checks[side]:
                for old_band, new_band in zip(old[side], pair[side]):
                    if old_band != new_band and move_checks[side](old_band, new_band):
                        return None
            if np.any(transfer[side] > ceilings[side]+.1):
                return None
            # Every independent pass must avoid a regional regression.
            if not pass_ok(side,tuple(pair[side])):
                return None
        cost = float(np.mean([c['after']['total'] for c in cards]))
        return cost,lr,regional

    def moves_for(current, used, remaining):
        options = []
        for side in range(2):
            choices = []
            for i, b in enumerate(current[side]):
                if b is None or (side, i) in used or not band[0] <= b[0] <= band[1]:
                    continue
                hz, q, gain = b
                candidates = [('remove', None), ('relax', (hz, q, round(gain*2)/4))]
                candidates += [('refit', (round(hz*2**shift, 1), round(q if qm == 1 else np.clip(q*qm, .5, 8), 2), round(g*4)/4))
                               for shift, qm, g in [(-1/6, 1, gain), (1/6, 1, gain),
                                                    (0, .75, gain), (0, 1.25, gain),
                                                    (0, 1, gain-.5), (0, 1, min(0, gain+.5))]]
                for action, new in candidates:
                    if new == b or (new and (not band[0] <= new[0] <= band[1] or not -15 <= new[2] <= 0)):
                        continue
                    pair = [list(x) for x in current]
                    pair[side][i] = new
                    # Physical feasibility precedes shortlisting; joint tonal guards follow.
                    transfer, cards, lr = evaluate(pair)
                    if np.any(transfer[side] > ceilings[side]+.1):
                        continue
                    if move_checks and move_checks[side] and move_checks[side](b, new):
                        continue
                    cost = float(np.mean([c['after']['total'] for c in cards]))
                    choices.append((cost, lr, side, i, action, b, new))
            picks = sorted(choices, key=lambda x: x[:2])[:6]
            # Also admit moves the solo shortlist would miss. Use a cheap
            # common-transfer estimate only for discovery, never acceptance.
            if together is not None:
                reference = system[1] if system is not None else together
                residual = (reference-target)[sel]
                residual = residual-np.median(residual)
                def proxy(c):
                    trial = list(current[side])
                    trial[c[3]] = c[-1]
                    change = side_eval(side,tuple(trial))[0][sel]
                    return np.mean((residual+change)**2)
                for c in sorted(choices,key=proxy)[:3] + sorted(choices,key=lambda c:c[1])[:2]:
                    if c not in picks:
                        picks.append(c)
            options.append(picks)
        moves = [[c] for group in options for c in group]
        moves += [[a, b] for a in options[0] for b in options[1]]
        if remaining >= 2:
            delta, _, _ = evaluate(current)
            mismatch = tunelib.masked_erb_smooth(f, mean[0]-mean[1]+delta[0]-delta[1], sel)
            moves.extend(_balance_moves(f, current, used, band, mismatch))
        return moves

    # Beam search by number of slots changed. Keep sub-margin steps for
    # combinations, but require the final result to beat the original.
    beam = [[] for _ in range(max_edits+1)]
    beam[0] = [((0.,),old,[])]
    seen = {tuple(map(tuple,old))}
    finalists, records = [], []
    margin = max(margins)
    def projection(pair):
        return stereo_pan.project(f, [*mean,together], sel, old,
            [[b for b in bank if b is not None] for bank in pair], fs, target)
    def full(pair):
        return stereo_pan.system_projection(f, [*mean,together,*system],sel,old,
            [[b for b in bank if b is not None] for bank in pair],fs,target)
    if system is not None and together is None:
        raise ValueError('system review requires the matched pair')
    for depth in range(max_edits):
        for _,current,history in sorted(beam[depth],key=lambda v:v[0])[:3]:
            used = {(c[2],c[3]) for c in history}
            for move in moves_for(current,used,max_edits-depth):
                count = depth+len(move)
                if count>max_edits:
                    continue
                pair = [list(x) for x in current]
                for _,_,side,i,action,before,new in move:
                    pair[side][i] = new
                fingerprint = tuple(map(tuple,pair))
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                result = assess(pair)
                if result is None:
                    reject('solo_or_repeat_guard')
                    continue
                cost,lr,regional = result
                dc,dl = cost-base_cost, lr-base_lr
                # Score changes in dB relative to keeping the original.
                metrics = dict(solo=float(dc), lr=float(dl), region=float(min(regional)), count=count)
                if together is not None:
                    pr = projection(pair)
                    if pr['status']!='bounded':
                        reject('combined_or_pan_guard')
                        continue
                    a = pr['target_assessment']
                    metrics.update(centre=a['centre_change_db'], intermediate=a['intermediate_change_db'],
                                   uncorrelated=a['uncorrelated_change_db'])
                if system is not None:
                    system_report = full(pair)
                    if system_report['status']!='bounded':
                        reject('system_guard')
                        continue
                    metrics['system'] = system_report['rms_change_db']
                steps = history+move
                metrics['removals_only'] = all(c[4]=='remove' for c in steps)
                key, reason = decision(metrics, margin)
                state = (key,pair,steps)
                if key[1] <= .02:
                    beam[count].append(state)
                if reason:
                    finalists.append((state,metrics,reason))
    current, edits, chosen = old, [], None
    for (key,pair,history),metrics,reason in sorted(finalists,key=lambda v:v[0][0]):
        passed = None if chosen is not None else (not finalist_check or bool(finalist_check(pair)))
        review = repeat_check(pair) if passed else None
        if review and review['conflict']:
            reject('repeat_direction')
            passed = False
        records.append(dict(metrics=metrics, reason=reason, passed=passed,repeat_review=review,
                            changes=[[c[2],c[3],c[-1]] for c in history]))
        if passed is None:
            continue
        if not passed:
            reject('junction_or_headroom')
            continue
        current,chosen = pair,key
        for _,_,side,i,action,before,new in history:
            edits.append(dict(side=('left','right')[side],index=i,action=action,old=before,new=new))
    search = dict(unique_candidates=len(seen)-1,finalists=len(finalists),rejected=rejected,
                  beam_width=3, score_change=None if chosen is None else float(chosen[1]),
                  ranking_version=RANK_VERSION, margin=margin, reviewed=records,
                  winner=next((r['reason'] for r in records if r['passed']), 'keep_current'),
                  primary='system' if system is not None else 'centre' if together is not None else 'solo',
                  scope='system, pair and solos' if system is not None else 'measured pair and solos' if together is not None else 'solos only')
    final, cards, lr = evaluate(current)
    return {'search':search, **({'system_projection':full(current)} if system is not None else {}), **({'pan_projection':projection(current)} if together is not None else {}),
            'banks': [[b for b in bank if b is not None] for bank in current], 'old_banks': old,
            'edits': edits, 'judging': cards, 'baseline_lr_mismatch_db': base_lr,
            'final_lr_mismatch_db': lr,
            'lr_regions':[dict(band_hz=[float(f[m][0]),float(f[m][-1])],before_db=float(x),model_db=float(y))
                          for m,x,y in zip(regions,baseline_regions,regional_lr(final))],
            'worst_local_lr_increase_db': max(0., local_loss(final)),
            'peak_mean_solo_change_db': float(np.max(np.abs((final[0]+final[1])[sel]))/2),
            'decision_margins_db': margins,
            'target_anchor_db': anchor, 'unchanged': not edits,
            'prediction_sample_rate_hz': fs, 'predicted_not_measured': True}


def phase_change(old, new, fs):
    if fs is None:
        return dict(status='missing_evidence')
    if not np.isfinite(fs) or fs<=8000:
        raise ValueError('invalid DSP rate')
    f = np.geomspace(200,4000,1024)
    def response(bank):
        h = np.ones(len(f),complex)
        for b in bank:
            if b is not None:
                h *= tunelib.peaking_H(f,*b,fs=fs)
        return h
    l,r = [response(after)/response(before) for before,after in zip(old,new)]
    twist = float(np.max(abs(np.angle(l/r,deg=True))))
    gd = float(1000*np.max(abs(tunelib.interaural_group_delay_ms(f,l,r))))
    return dict(max_lr_phase_twist_deg=twist, interaural_gd_us=gd,
                status='hold_for_review' if twist>45 or gd>500 else 'screened',
                warning=gd>150, predicted_not_measured=True)


def command(args):
    import afpx
    import audible
    import pipeline
    from types import SimpleNamespace
    if args.left_channel == args.right_channel:
        raise ValueError('left and right channels must differ')
    if getattr(args,'signal_path','unknown')=='dynamic':
        raise ValueError('linear stereo projection invalid with active dynamic or adaptive processing')
    xml = afpx.decode(args.afpx)
    channels = afpx.channels(xml)
    selected = [args.left_channel, args.right_channel]
    if any(c < 0 or c >= len(channels) for c in selected):
        raise ValueError('selected channel does not exist')
    f = measure.common_grid(20, 20000, 96)
    live = np.ones(len(f), bool)
    runs = []
    pipeline._independent_capture_paths(args.left+args.right)
    for paths in (args.left, args.right):
        if len(paths) < 2:
            raise ValueError('stereo-refine needs two independent full MMM passes per side')
        raw, traces = {}, []
        for path in paths:
            axis, db, phase, _ = measure.load_text_export(path)
            if getattr(args, 'together', None) and phase is not None:
                raise ValueError('pan bounds require magnitude-only MMM passes')
            raw[path] = (axis, db)
            traces.append(measure.resample_log(axis, db, f))
            live &= measure.support_mask(axis, f)
        if len(raw) != len(paths) or tunelib.detect_duplicate_traces(raw):
            raise ValueError('duplicate stereo captures cannot count as independent runs')
        runs.append(traces)
    if args.band is None:
        if not live.any():
            raise ValueError('no common measured stereo band')
        lo = max(200.,float(f[live][0]),max((channels[c]['hp_hz'] or 0)*2**(1/3) for c in selected))
        hi = min(5000.,float(f[live][-1]),min((channels[c]['lp_hz'] or 1e9)/2**(1/3) for c in selected))
        band = (lo,hi)
    else:
        band = tuple(args.band)
    if not 60 <= band[0] < band[1] <= 16000:
        raise ValueError('stereo refinement band must lie within 60-16000 Hz')
    for c in selected:
        ch = channels[c]
        if band[0] < (ch['hp_hz'] or 0)*2**(1/3) or band[1] > (ch['lp_hz'] or 1e9)/2**(1/3):
            raise ValueError('refinement band must stay inside both selected channel passbands')
    entries = [pipeline._peq_bank(channels[c]) for c in selected]
    banks = [[(hz, q, g) for slot, hz, q, g in bank] for bank in entries]
    target = measure.load_target(pipeline.ASSETS_DEFAULT_TARGET if args.target == 'default' else args.target, f)
    limits = [audible.load_limits(p, f)[0] if p else np.full(len(f), 3.) for p in (args.left_limits, args.right_limits)]
    import common_eq
    review = common_eq.evidence(args)
    if review:
        limits = [common_eq.ceiling(f,cap,review) for cap in limits]
    notes = []
    guards = pipeline.load_guards(args.afpx, notes)
    checks = [pipeline.guard_move_check(guards, [c], f, args.dsp_rate) for c in selected]
    together = system = None
    extra = [getattr(args,k,None) for k in ('rest','system')]
    if any(extra) and not (all(extra) and getattr(args,'together',None)):
        raise ValueError('full-system scoring needs --system, --rest and --together')
    if getattr(args, 'together', None):
        paths = args.left+args.right+[args.together]+[p for p in extra if p]
        pipeline._independent_capture_paths(paths)
        headers = [measure.read_export_header(p) for p in paths]
        stereo_pan.distinct(paths)
        measure.matched_power_headers(headers)
        if not all(h['unsmoothed'] for h in headers):
            raise ValueError('pan bounds need separate unsmoothed MMM captures for L, R and Both')
        axis, db, phase, _ = measure.load_text_export(args.together)
        sel = (f >= band[0]) & (f <= band[1])
        if phase is not None or not measure.support_mask(axis, f)[sel].all():
            raise ValueError('Both must be a magnitude-only MMM covering the refinement band')
        together = measure.resample_log(axis, db, f)
        if all(extra):
            system = []
            for p in extra:
                axis,db,phase,_ = measure.load_text_export(p)
                if phase is not None or not measure.support_mask(axis,f)[sel].all():
                    raise ValueError('rest and system need magnitude-only MMM across the entire fit band')
                system.append(measure.resample_log(axis,db,f))
    routing = None
    if getattr(args,'routing',None):
        import budget
        routing = budget.routing_model(args.routing,xml,args.dsp_rate)
        if not set(selected)<=set(routing()):
            raise ValueError('routing needs both selected outputs')
    paths = (args.left_junction_spec,args.right_junction_spec)
    for path in paths:
        if path:
            import json
            with open(path, encoding='utf-8-sig') as fh:
                if json.load(fh).get('dsp_sample_rate_hz') != args.dsp_rate:
                    raise ValueError('junction spec DSP rate must match --dsp-rate')

    @lru_cache(maxsize=64)
    def junction(side, bank):
        return audible.junction_guard(SimpleNamespace(junction_spec=paths[side],dsp_rate=args.dsp_rate),
                                      list(bank),pipeline.probe,banks[side])

    def route_report(pair):
        return routing({s:[b for b in bank if b is not None] for s,bank in zip(selected,pair)})

    def finalist(pair):
        if routing:
            peaks = route_report(pair)
            if any(peaks[s]['possible_overload'] for s in selected):
                return False
        for side,bank in enumerate(pair):
            if paths[side] and junction(side,tuple(b for b in bank if b is not None))['status']!='assessed':
                return False
        return True

    result = refine_pair(f,runs,target,banks,live,band,args.dsp_rate,args.max_edits,limits,checks,
                         together=together,finalist_check=finalist,system=system)
    risk = phase_change(result['old_banks'],result['banks'],args.dsp_rate)
    result['phase_change'] = risk
    if routing:
        result['routing'] = dict(before=routing(),after=route_report(result['banks']))
    guards = [junction(s,tuple(bank)) for s,bank in enumerate(result['banks'])]
    pan_hold = risk['status']!='screened' or together is None or result['pan_projection']['status']!='bounded'
    for e in result['edits']:
        s = 0 if e['side'] == 'left' else 1
        e['channel'] = selected[s]
        e['slot_index'] = entries[s][e['index']][0]
    result.update(fit_band_hz=list(band),source_afpx=args.afpx,
                  source_afpx_sha256=pipeline._sha256_file(args.afpx), channels=selected, junction_guards=guards,
                  apply_recommendation=('keep_current' if result['unchanged'] else
                    'hold_for_review' if pan_hold or any(g['status'] != 'assessed' for g in guards) else 'review_edits'),
                  notes=['Missing Both or timed junctions holds any change. A driver pair is not the full system.',
                         'Capture through these exact existing banks; left/right levels and mic coverage must match.',
                         'Unknown capture IDs require operator confirmation of separate full passes.',
                         'Load approved edits through plan/apply, then remeasure left, right and both; confirm mono vocals at matched level.'])
    if review:
        result['midbass'] = review
    result['signal_path'] = getattr(args,'signal_path','unknown')
    if result['signal_path']=='unknown':
        result['notes'].append('Verify fixed routing, VCP and inactive adaptive effects before trusting projections.')
        if result['edits']:
            result['apply_recommendation']='hold_for_review'
    return result
