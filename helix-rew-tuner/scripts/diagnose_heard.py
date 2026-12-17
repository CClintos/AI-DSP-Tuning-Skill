"""Listening prompts grounded in the supplied captures. No plan or writer."""
import re
from argparse import Namespace

import driver_stress
import finish


ROUTES = {
    'vocals': ('chesty|muddy|boomy|muddiness', 'system and ir', 'vocal body on a dry male voice'),
    'treble': ('harsh|sibilan|fatigu|piercing|bright', 'system and solo', 'S sounds and cymbal edge'),
    'image': ('smear|hollow|pull|glass|blur', 'left/right or ll/lr/rl/rr', 'mono voice centre and width'),
    'kick': ('soft|slow|rear|kick|punch', 'sub and ir', 'kick attack and rear localisation'),
    'height': ('height|low stage|pitch.jump', 'low/high', 'voice height across a pitch glide'),
}


def diagnose(symptoms, report, stress):
    text = ' '.join(symptoms).lower()
    rows = []
    for key, (pattern, need, listen) in ROUTES.items():
        if not re.search(pattern, text):
            continue
        evidence = []
        assessed = False
        if key in ('vocals', 'treble'):
            lo, hi = (150, 350) if key == 'vocals' else (1500, 9000)
            tone = report.get('tone', {})
            for peak in tone.get('residual_peaks', []):
                if lo <= peak['hz'] <= hi:
                    evidence.append(('target-relative peak', peak['hz'], peak['height_db']))
            if key == 'treble':
                bright = tone.get('brightness', {})
                assessed = bright.get('status') == 'advisory'
                if bright.get('check_sibilance'):
                    evidence.append(('5.5–9 kHz excess', None, bright['sibilance_excess_db']))
            for path, data in stress.items():
                for feature in (data.get('field') or {}).get('features', []):
                    if lo <= feature['hz'] <= hi and feature['hypothesis'] == 'early_reflection_peak':
                        evidence.append(('possible reflection', feature['hz'], path))
                for band in data['distortion'].get('bands', []):
                    if lo <= band['centre_hz'] <= hi and band['hold_boost']:
                        evidence.append(('elevated higher harmonics', band['centre_hz'], path))
        if key in ('vocals', 'kick'):
            for path, data in report.get('bass_decay', {}).items():
                for band in data['bands']:
                    if (band['hz'] >= 150) == (key == 'vocals'):
                        assessed |= band['verdict'] in ('audible', 'inaudible')
                        if band['verdict'] == 'audible':
                            evidence.append(('extended decay', band['hz'], path))
        if key == 'kick':
            sub = report.get('sub', {})
            for name, bad, good in [('harmonics','over_limit','within_limits'),
                                    ('stopband','leaking','clean')]:
                data = sub.get(name, {})
                assessed |= data.get('verdict') == good
                if data.get('verdict') == bad:
                    evidence.append(('sub ' + name, None, data.get('worst') or data))
        if key == 'image':
            image = report.get('imaging', {})
            for band in image.get('bands', []):
                assessed |= 'centre' in band
                if (band.get('cue_split') or band.get('centre','').startswith('pulled')
                        or band.get('focus') == 'smeared'):
                    evidence.append(('centre or cue conflict', None, band))
            if image.get('phase_split'):
                evidence.append(('phase split', None, image['phase_split']))
            if 'ears' in report:
                assessed = True
                ild = report['ears']['median_ild_db']
                if abs(ild) >= 1:
                    evidence.append(('median ear imbalance (1 dB screen)', None, ild))
        if key == 'height':
            data = report.get('height', {}).get('acoustic', {})
            assessed = data.get('status') == 'no_sustained_overlap_detected'
            if data.get('status') == 'height_risk':
                evidence.append(('mounted driver overlap', None, data['regions']))
        rows.append(dict(symptom=key, measurements=need, listen=listen,
                         status='consistent' if evidence else 'not_explained' if assessed else 'missing_evidence',
                         findings=[dict(screen=name, hz=hz, detail=value) for name,hz,value in evidence]))
    rows.sort(key=lambda r: -len({f['screen'] for f in r['findings']}))
    return dict(symptoms=symptoms, ranked=rows, blind_checks=[
        dict(memory_1='unchanged reference', memory_2='one independently validated variant addressing '
             + row['findings'][0]['screen'], listen=row['listen'])
        for row in rows[:2] if row['findings']],
        note='Ranked by distinct positive screens, not probability. No matching category means unassessed. '
             'Only supplied checks count. No causal diagnosis or edit approval. Use ab-make with measured '
             'loudness difference, randomise, then ab-result. Keep level and programme fixed.')


def command(args):
    files = {}
    for spec in args.captures:
        role, sep, path = spec.partition('=')
        if not sep:
            role, path = 'system', spec
        if role not in 'system left right sub solo ir low high ll lr rl rr'.split() or not path:
            raise ValueError('expected role=path')
        if role in files and role not in ('solo','ir'):
            raise ValueError('duplicate role ' + role)
        files.setdefault(role, []).append(path)
    def pair(a,b):
        if (a in files) != (b in files):
            raise ValueError('need both ' + a + ' and ' + b)
        return files[a]+files[b] if a in files else None
    height = pair('low','high')
    ears = (pair('ll','lr') or []) + (pair('rl','rr') or [])
    report = {}
    if args.afpx or height or set(files).intersection(('left','right','sub','ir','system')):
        report = finish.finish_cmd(Namespace(
            system=files.get('system',[None])[0], left=files.get('left'), right=files.get('right'),
            sub=files.get('sub',[None])[0], ir=files.get('ir'), afpx=args.afpx, low=None, high=None,
            height_pair=height, floor=None, target=args.target, voice=None, noise_db=.3, max_peaks=6))
    if ears:
        import binaural
        if len(ears) != 4:
            raise ValueError('need ll lr rl rr')
        report['ears'] = binaural.command(Namespace(captures=ears,shared_clock=False))
    stress = {p:driver_stress.inspect(p) for p in files.get('solo', [])}
    result = diagnose(args.symptoms, report, stress)
    if args.afpx:
        result['electrical_context'] = dict(tune=args.afpx,
            overlaps=report['height']['overlaps'],
            note='Electrical overlap alone cannot establish acoustic height or location.')
    result['inputs'] = files
    return result
