"""Advisory joint search over a common end shelf and screened PEQ additions."""
import numpy as np

import judging
import tunelib as t


def preview(f, channels, devs, sess, live, fs, edits, old_db, reference, max_edits, score):
    def hold(reason):
        return dict(status='hold', reason=reason)
    profile = sess['repeatability']
    if len(devs)<2 or not profile or max_edits<1:
        return hold('Need repeated MMM and one edit available.')
    trusted = sess['support'] & ~sess['low_authority']
    if sess['mask'] is not None:
        trusted &= sess['mask']
    if np.any(live & ~trusted) or np.count_nonzero(live)<8:
        return hold('Untrusted bins in the judged band.')
    if any(s['bypassed'] and s['type_code']=='17' for ch in channels.values() for s in ch['slots']):
        return hold('Check bypassed PEQs before modelling the bank.')
    # Only reuse PEQ cuts accepted by the regular search. Compare zero,
    # one, ... additions, never assume a removal frees a physical slot.
    subsets = [([], np.zeros_like(f))]
    for edit in edits:
        if len(subsets)>=max_edits:
            break
        if edit['action']=='add' and edit['new'][2]<0:
            prev,db = subsets[-1]
            subsets.append((prev+[edit['new']],db+t.cascade_db(f,[edit['new']],fs=fs)))
    candidates = []
    lo,hi = f[live][[0,-1]]
    for end,code,response in [('25','3',t.low_shelf_db),('20000','4',t.high_shelf_db)]:
        slots,states = {},set()
        for c,ch in channels.items():
            matching = [s for s in ch['slots'] if s['dF']==end]
            if len(matching)!=1:
                break
            s = matching[0]
            if s['bypassed'] or s['type_code'] not in ('1',code) or (s['type_code']=='1' and not s['free']):
                break
            slots[str(c)] = s['slot_index']
            states.add(None if s['free'] else (s['F'],s['Q'],s['G']))
        if len(slots)!=len(channels) or len(states)!=1:
            continue
        old = states.pop()
        if old and (None in old or not 0<old[1]<=2 or old[2]>0):
            continue
        prior = response(f,*old,fs) if old else np.zeros_like(f)
        for hz in np.unique(np.rint(np.geomspace(lo,hi,25))):
            if not lo<=hz<=hi:
                continue
            for g in (-.75,-1,-1.5,-2,-2.5,-3,-4):
                shelf = response(f,hz,.7,g,fs)
                move = shelf-prior
                if move.max()>1e-6 or np.any(move[~trusted]<-.1):
                    continue
                for bells,db in subsets:
                    delta = db+move
                    if abs(delta[live].mean())>.5 or np.any(delta[~trusted]<-.1):
                        continue
                    if t.deepens_past_ceiling(f,old_db+prior,old_db+prior+delta):
                        continue
                    errors = [np.std((dev+delta)[live])-np.std(dev[live]) for dev in devs]
                    if max(errors)<-.05:
                        candidates.append((max(errors),delta,move,dict(
                            kind='low' if code=='3' else 'high', slots=slots,
                            previous=old, shelf=[float(hz),.7,g], peq_additions=bells)))
    baseline = score(reference)
    best = None
    for _,delta,move,params in sorted(candidates,key=lambda x:x[0])[:10]:
        area = f[live & (move<=-.25)]
        if not len(area) or t.mmm_change_support(f,move,(area[0],area[-1]),profile)['status']!='supported':
            continue
        value = score(delta)
        if value is None or baseline is None or value>=baseline-.01:
            continue
        review = judging.repeat_review(f,devs,delta,live)
        if review['worst_change']>=0:
            continue
        if best is None or value<best['score']:
            best = dict(status='preview_only',score=float(value),peq_only_score=float(baseline),
                        pass_review=review,**params,
                        warning='Alternative to the PEQ plan. Do not stack. Headroom and crossover '
                                'summation unverified. Confirm each edit separately and remeasure.')
    return best or hold('No eligible shared end slot and cut combination beats the PEQ search.')
