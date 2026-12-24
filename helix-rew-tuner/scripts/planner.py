# planner.py -- before and after an MMM session: what to capture, and what
# the captures you have can now run.
#
#   capture-plan  From the tune (optional) and the goals, the exact capture
#                 list with names capture-audit recognises, the REW settings,
#                 the averages that make each capture long enough, the level
#                 window between the movement noise and the mic's clip point,
#                 the extra delay for mmm-align at each bass junction, and the
#                 RAW/XO/EQ sequence for xo-check -- with the safety limits
#                 (a tweeter never plays without its high-pass).
#   next          From whatever was captured (files, folders, a whole .mdat),
#                 the audit's verdict and the commands that apply, with their
#                 arguments filled in.
#
# Both only read. Every real session reviewed had captures of 5-11 s, mic
# movement noise as loud as the signal, mixed smoothing or resolution, or a
# clipping mic: problems capture-audit can only report afterwards. The plan
# prevents them; `next` stops the wrong tool being picked for the data.
import glob
import math
import os
import re
import shlex

import capture_audit
import zero_loopback

GOALS = ('tone', 'lr', 'bass', 'xo', 'stability', 'repeat', 'frames', 'validate')
# Asked for by name only: 'all' does not add fifteen sweeps to a session.
EXTRA_GOALS = ('bass3','binaural','polarity-flip')
BASS3_POSITIONS = 5
NOISE_MONO = 'mono: the same noise on both sides'
NOISE_STEREO = 'stereo uncorrelated: different noise on each side'
CREST_DB = capture_audit.PINK_CREST_DB
HEADROOM_DB = 3.0


def _q(path):
    """A path as one shell word, for the command lines printed. On Windows it must
    read the same in PowerShell, cmd and Git Bash, and Bash drops a bare backslash."""
    if os.name != 'nt':
        return shlex.quote(path)
    path = path.replace('\\', '/')
    if re.fullmatch(r'[A-Za-z0-9_./:-]+', path):
        return path
    # Inside double quotes both shells read $ and `, Bash reads !, and PowerShell takes a curly quote as a plain one
    risky = re.search('[$`!\u201c-\u201e]', path) and not re.search("['\u2018-\u201b]", path)
    return "'%s'" % path if risky else '"%s"' % path


def averages_for(seconds, fft, sample_rate, overlap=None):
    """RTA averages that cover `seconds` at REW's overlap for this FFT."""
    overlap = capture_audit.REW_OVERLAP.get(fft, 0.5) if overlap is None else overlap
    hop = fft * (1.0 - overlap)
    return max(1, int(math.ceil((seconds * sample_rate - fft) / hop)) + 1)


def mic_ceiling_db(mic_model, gain_db):
    clip = capture_audit.MIC_CLIP_DB_SPL.get((mic_model, gain_db))
    return None if clip is None else clip - CREST_DB - HEADROOM_DB


def _junctions(chans):
    """(lower role, upper role, crossover Hz) for the bass junction(s) the
    tune states: where a sub's low-pass meets the midbasses' high-pass."""
    subs = [c for c in chans if c['inferred_role'] == 'sub' and c.get('lp_hz')]
    mids = [c for c in chans if c['inferred_role'] in ('midbass', 'midbass/mid', 'woofer')
            and c.get('hp_hz')]
    out = []
    if subs and mids:
        lp = subs[0]['lp_hz']
        hp = min(c['hp_hz'] for c in mids)
        out.append({'lower': 'sub', 'upper': 'midbass', 'hz': round(math.sqrt(lp * hp), 1),
                    'sub_channels': [c['index'] for c in subs],
                    'midbass_channels': [c['index'] for c in mids]})
    return out


def _cap(name, what, how=None, goal=None, peak=False, kind=None, noise=NOISE_MONO):
    row = {'name': name, 'what': what,
           'noise': 'none: this is a sweep' if kind == 'sweep' else noise}
    if how:
        row['how'] = how
    if goal:
        row['for'] = goal
    if peak:
        row['save'] = 'Save both (average and peak)'
    if kind:
        row['kind'] = kind                        # 'sweep': REW's Measure button, not the RTA
    return row


def _flip_set():
    """The Normal/Inverted captures under the exact names umik-audit reads."""
    rows = []
    for s, side in (('L', 'left'), ('R', 'right')):
        both = 'Front %s Tweeter + Mid' % s
        rows += [('Front %s Tweeter' % s, side + ' tweeter only', None),
                 ('Front %s Mid' % s, side + ' midbass only', None),
                 (both + ' Normal', '%s tweeter and midbass together' % side, None),
                 (both + ' Tweeter Inverted', 'the same two, tweeter polarity flipped',
                  'in PC-Tool flip the polarity of the %s tweeter only, capture, then flip it back' % side)]
    rows += [('Subwoofer Mono', 'sub only', None),
             ('Front Midbass Mono', 'both midbasses only', None),
             ('Front Midbass + Subwoofer Mono Normal', 'sub and both midbasses together', None),
             ('Front Midbass + Subwoofer Mono Subwoofer Inverted', 'the same, sub polarity flipped',
              'in PC-Tool flip the polarity of the sub (every sub channel), capture, then flip it back'),
             ('System Sum Mono', 'everything playing', None)]
    return [_cap(n, w, h, goal='polarity-flip') for n, w, h in rows] + [
        _cap('System Sum', 'everything playing', 'change to the stereo uncorrelated noise for this one and '
             'leave the volume alone', goal='polarity-flip', noise=NOISE_STEREO),
        _cap('Subwoofer', 'sub only', 'the stereo noise again. umik-audit needs this one to score a new tune '
             'or to check later that it landed', goal='polarity-flip', noise=NOISE_STEREO)]


def plan(goals, chans=None, sample_rate=48000, fft=65536, seconds=25.0, mic_model='UMIK-1',
         mic_gain_db=18.0, dsp_rate=None, junction_hz=None):
    goals = list(GOALS) if 'all' in goals else list(dict.fromkeys(goals))
    unknown = [g for g in goals if g not in GOALS + EXTRA_GOALS]
    if unknown:
        raise ValueError('unknown goal(s) %s (choose from %s, or all)' % (unknown, ', '.join(GOALS + EXTRA_GOALS)))
    avg = averages_for(seconds, fft, sample_rate)
    ceiling = mic_ceiling_db(mic_model, mic_gain_db)
    settings = {
        'rta': 'RTA mode 1/48 octave (never Spectrum mode)',
        'fft_length': fft, 'window': 'Hann (the car plays the noise on its own clock)',
        'averaging': 'Forever, Stop at %d averages (about %.0f s at REW\'s %.2f%% overlap for %d '
                     'points)' % (avg, seconds, 100 * capture_audit.REW_OVERLAP.get(fft, 0.5), fft),
        'max_overlap': 'leave at its maximum: a lower setting lengthens every capture',
        'smoothing': 'export and save every capture with NO smoothing; never mix smoothing in a set',
        'input_volume': '1.00 (the mic cal file assumes 100%)',
        'mic': 'one mic and one cal file for the whole session (the 90 degree file, mic pointing up)',
        'test_signal': 'pink periodic noise from the car source at the RTA FFT length (or '
                       '`pipeline.py test-signal --kind pink-periodic --wav-out pink.wav`), same volume for every capture. '
                       'Each capture says which noise it needs: mono, or stereo uncorrelated '
                       '(`pipeline.py test-signal --kind pink-stereo-uncorrelated --wav-out stereo.wav`). Never compare '
                       'or score one as the other',
        'peak': 'Peak hold at its maximum and Peak decay 0 dB/s, so "Save both" keeps the whole '
                'capture\'s peak',
        'engine': 'engine off, doors and windows closed, fan off',
        'movement': 'use the same small path around the judged seat head area each pass: '
                    'left ear, centre, right ear and normal fore-aft extent; spend similar time '
                    'in each part, move slowly, and hold the cable still',
        'repeat_provenance': 'a fresh full pass is an independent repeat; two halves exported '
                             'from one recording only describe within-pass consistency',
    }
    levels = {
        'full_system': 'near your normal listening level (about 75-85 dB C): it beats the movement '
                       'noise and is the level the tune is heard at',
        'solos': 'the same volume setting as the full system -- never touch the volume between '
                 'captures of a set',
    }
    if ceiling is not None:
        levels['mic_ceiling'] = ('keep Input RMS below %.0f dB SPL: the %s at %g dB gain clips peaks '
                                 'near %.0f dB SPL' % (ceiling, mic_model, mic_gain_db,
                                                       ceiling + CREST_DB + HEADROOM_DB))
    caps, steps, safety = [], [], []
    juncs = _junctions(chans) if chans else []
    if junction_hz:
        juncs = [{'lower': 'sub', 'upper': 'midbass', 'hz': float(junction_hz),
                  'sub_channels': None, 'midbass_channels': None}]
    if 'tone' in goals or 'validate' in goals:
        caps.append(_cap('System Sum', 'everything playing', goal='tone', peak='stability' in goals))
        if 'validate' not in goals:                   # validate brings its own run 1 / run 2
            # One run caps every filter at Q 4 and measures no repeatability.
            caps.append(_cap('System Sum 2', 'a second full-system run, same path and duration: '
                             'the pair measures repeatability and lets the fit use filters '
                             'narrower than Q 4', goal='repeatability'))
        caps.append(_cap('Ambient moving', 'generator OFF, the same mic movement and duration',
                         goal='noise floor', noise='none: generator off'))
    if 'lr' in goals:
        caps += [_cap('Front L', 'left front channels only (sub off)', goal='lr'),
                 _cap('Front R', 'right front channels only (sub off)', goal='lr'),
                 _cap('Front Both', 'both front sides (sub off)', goal='lr')]
    if 'bass' in goals or 'validate' in goals:
        caps += [_cap('Sub', 'sub only', goal='bass'),
                 _cap('Midbass Both', 'both midbasses only', goal='bass'),
                 _cap('Sub Midbass Both', 'sub and both midbasses together', goal='bass')]
        for j in juncs or [{'hz': 80.0, 'midbass_channels': None}]:
            tau1 = round(250.0 / j['hz'], 2)          # a quarter period at the junction
            where = ('channels %s' % ', '.join(str(c) for c in j['midbass_channels'])
                     if j.get('midbass_channels') else 'both midbass channels')
            how = ('in PC-Tool add %.2f ms to the delay of %s, capture, then set it back' % (tau1, where))
            if dsp_rate:
                how += ' (%.2f ms = %d samples at %g Hz)' % (tau1, round(tau1 * dsp_rate / 1e3), dsp_rate)
            caps.append(_cap('Sub Midbass Both T1 %.2fms' % tau1, 'sub and midbasses, midbass delayed '
                             'by %.2f ms' % tau1, how, goal='bass'))
            steps.append('mmm-align: pipeline.py mmm-align --a "Sub" --b "Midbass Both" --together '
                         '"Sub Midbass Both" --together-delayed "Sub Midbass Both T1 %.2fms" '
                         '--tau1-ms %.2f --band %.0f %.0f' % (tau1, tau1, j['hz'] / 1.6, j['hz'] * 1.6))
        safety.append('undo the temporary T1 delay before anything else: the tune file must not keep it')
    if 'stability' in goals and not any(c.get('save') for c in caps):
        caps.append(_cap('System Sum', 'everything playing', goal='stability', peak=True))
    if 'repeat' in goals and not any(c['name'] == 'System Sum 2' for c in caps):
        caps.append(_cap('System Sum 2', 'a second full-system run, same path and duration',
                         goal='repeatability'))
    if 'frames' in goals:
        steps.append('record the mic as a 48 kHz WAV for the whole System Sum pass (any recorder), then '
                     'pipeline.py frames --wav "System Sum.wav" --cal <mic cal file> --out-dir frames')
    if 'xo' in goals:
        rows = []
        for c in (chans or []):
            role = c['inferred_role']
            if not (c.get('hp_hz') or c.get('lp_hz')) or role.startswith('wide'):
                continue
            label = 'ch%d %s' % (c['index'], role.split('/')[0])
            if role == 'tweeter' or (c.get('hp_hz') and c['hp_hz'] >= 1000):
                rows += [_cap('%s XO' % label, 'crossover on, PEQ bypassed', goal='xo'),
                         _cap('%s EQ' % label, 'crossover and PEQ on', goal='xo')]
                steps.append('xo-check (PEQ only): pipeline.py xo-check --xo "%s XO" --eq "%s EQ" '
                             '--afpx <tune> --channel %d --dsp-rate <confirmed rate>' % (label, label, c['index']))
                steps.append('acoustic-xo: pipeline.py acoustic-xo --capture "%s EQ" --afpx <tune> '
                             '--channel %d --dsp-rate <confirmed rate> --floor <the other solos>'
                             % (label, c['index']))
                continue
            section = 'lp' if c.get('lp_hz') else None
            if section:
                rows += [_cap('%s RAW' % label, 'LOW-PASS bypassed, high-pass kept, PEQ bypassed',
                              goal='xo'),
                         _cap('%s XO' % label, 'crossover on, PEQ bypassed', goal='xo'),
                         _cap('%s EQ' % label, 'crossover and PEQ on', goal='xo')]
                steps.append('xo-check: pipeline.py xo-check --raw "%s RAW" --xo "%s XO" --eq "%s EQ" '
                             '--section lp --afpx <tune> --channel %d --dsp-rate <confirmed rate>'
                             % (label, label, label, c['index']))
                steps.append('acoustic-xo: pipeline.py acoustic-xo --capture "%s EQ" --afpx <tune> '
                             '--channel %d --dsp-rate <confirmed rate> --floor <the other solos>'
                             % (label, c['index']))
        if not chans:
            rows.append(_cap('<driver> RAW / XO / EQ', 'per driver: low-pass bypassed (high-pass kept), '
                             'crossover on, crossover and PEQ on', goal='xo'))
        caps += rows
        safety += ['never bypass a tweeter\'s or a midrange\'s high-pass: check those drivers\' PEQ '
                   'only (XO and EQ captures)',
                   'a RAW capture is played at the set\'s volume or lower; stop at any distress sound',
                   'set every bypassed section back before the next capture, and check the tune in '
                   'PC-Tool matches the file at the end']
    if 'validate' in goals:
        caps += [_cap('Sub sweep', 'timed sweep at the head centre, sub only, loopback or acoustic '
                      'timing reference', goal='validate', kind='sweep'),
                 _cap('Midbass sweep', 'same, both midbasses', goal='validate', kind='sweep'),
                 _cap('Sub Midbass sweep', 'same, together', goal='validate', kind='sweep'),
                 _cap('System Sum run 1', 'MMM full system with Save both', goal='validate', peak=True),
                 _cap('System Sum run 2', 'a second identical run with Save both', goal='validate', peak=True)]
        fc = juncs[0]['hz'] if juncs else 80.0
        steps += ['junction: pipeline.py junction --lower "Sub sweep" --upper "Midbass sweep" '
                  '--crossover %.0f --out junction.json (and the mmm-align step above with --out '
                  'align.json)' % fc,
                  'record a WAV of run 1 for frames (frames --wav ... --out-dir frames)',
                  'decide: pipeline.py trust-check --align align.json --junction junction.json '
                  '--average "System Sum run 1" --peak "System Sum run 1 peak" --repeat "System Sum '
                  'run 2" --frames-mean <frames mean file> -- trusted, advisory or remove for each '
                  'simulation-checked tool']
    if 'binaural' in goals:
        for ear in 'LR':
            for speaker in 'LR':
                caps.append(_cap('Ear '+speaker+ear, 'TIMED SWEEP, front '+speaker+
                                 ' only, mic just outside '+ear+' ear entrance, seated',
                                 'Keep head fixed and gain unchanged. Measure both speakers '
                                 'separately before moving the mic. Use unsmoothed sweeps on '
                                 'one fixed loopback reference for cross-ear timing.',
                                 goal='binaural', kind='sweep'))
        steps.append('pipeline.py binaural --captures "Ear LL" "Ear LR" "Ear RL" "Ear RR" '
                     '(speaker then ear). Add --shared-clock only with a verified common '
                     'loopback time base and identical IR gain.')
    if 'bass3' in goals:
        where = ('head centre', 'a hand to the left', 'a hand to the right', 'a hand forward', 'a hand back')
        for p in range(1, BASS3_POSITIONS + 1):
            for label, what in (('Sub', 'sub only'), ('Left Mid', 'left midbass only'),
                                ('Right Mid', 'right midbass only')):
                caps.append(_cap('%s P%d' % (label, p), 'TIMED SWEEP, %s, mic fixed at position %d (%s, ear '
                                 'height)' % (what, p, where[p - 1]),
                                 'same timing reference for every sweep; do not move the mic between the '
                                 'three sweeps of one position', goal='bass3', kind='sweep'))
        steps.append('bass-optimize: pipeline.py bass-optimize --sub %s --left %s --right %s --dsp-rate '
                     '<confirmed rate> --sub-lp <HZ,SLOPE> --mid-hp <HZ,SLOPE>'
                     % tuple(' '.join('"%s P%d"' % (label, p) for p in range(1, BASS3_POSITIONS + 1))
                             for label in ('Sub', 'Left Mid', 'Right Mid')))
    if 'polarity-flip' in goals:
        # umik-audit reads "System Sum" as stereo uncorrelated noise: the other
        # goals' mono full-system captures take the name it reads as mono.
        for c in caps:
            if re.fullmatch(r'System Sum( 2)?', c['name']):
                c['name'] = c['name'].replace('System Sum', 'System Sum Mono')
        have = {c['name'] for c in caps}
        if 'Ambient moving' not in have:
            caps.append(_cap('Ambient', 'generator OFF, the same mic movement and duration',
                             goal='polarity-flip', noise='none: generator off'))
        caps += [c for c in _flip_set() if c['name'] not in have]
        steps.append('umik-audit: pipeline.py umik-audit --dir <folder with these captures> --afpx <tune> '
                     '--dsp-rate <confirmed rate> --tweeter-fs-hz <Fs from the tweeter data sheet> '
                     '--target <target.txt>')
        safety.append('flip polarity only, never a crossover, and set every flipped channel back before the '
                      'next capture')
    elif any(c['name'] == 'System Sum' for c in caps):
        for c in caps:
            if c['name'] == 'System Sum':
                c['how'] = ('for umik-audit, save this mono capture as "System Sum Mono": it reads '
                            '"System Sum" as stereo uncorrelated noise')
    names = [c['name'] for c in caps]
    triples = []
    if all(n in names for n in ('Front L', 'Front R', 'Front Both')):
        triples.append(['Front L', 'Front R', 'Front Both'])
    if all(n in names for n in ('Sub', 'Midbass Both', 'Sub Midbass Both')):
        triples.append(['Sub', 'Midbass Both', 'Sub Midbass Both'])
    audit = 'pipeline.py capture-audit --captures <the exported files or the session .mdat>'
    for t in triples:
        audit += ' --triple "%s" "%s" "%s"' % tuple(t)
    return {'goals': goals, 'rew_settings': settings, 'levels': levels,
            'capture_seconds': seconds, 'averages': avg,
            'captures': caps, 'cancel_check_sets': triples, 'safety': safety,
            'guided_capture': ('with REW open and its API on, python rew_api.py capture-run --plan <this plan saved with --out> --out-dir <folder> walks this list and saves each capture under its name; it only reads from REW -- you start the noise and reset the averaging'),
            'after': [audit, 'pipeline.py next --captures <the same files>'] + steps,
            'junctions': juncs,
            'notes': ['name each capture exactly as listed: the audit and `next` read the names',
                      'nothing here changes the tune; delays and bypasses are set by hand in '
                      'PC-Tool and set back',
                      'P SIX DSP MK2 (and other Helix units with Power Save): the amp powers down after '
                      '60 s with no input; for a capture session disable Power Save or lengthen its delay '
                      'in PC-Tool, or keep the noise playing between captures, and restart the RTA '
                      'averaging once the noise is back -- set it back afterwards. With the optical '
                      'input, keep any other optical source silent: the unit switches to optical by '
                      'itself when it sees a signal'] +
                     ([] if 'bass3' in goals else
                      ['optional, by name only: --goal bass3 adds %d timed sweeps (the sub and each midbass '
                       'alone at %d fixed mic positions) for bass-optimize, which solves the three '
                       'together -- offer it when the bass is the complaint'
                       % (3 * BASS3_POSITIONS, BASS3_POSITIONS)]) +
                     ([] if 'polarity-flip' in goals else
                      ['optional, by name only: --goal polarity-flip lists the Normal/Inverted set umik-audit '
                       'reads, with the exact names. Its System Sum, Subwoofer and driver captures are also '
                       'what umik-audit --retune-from needs to check a new tune that changes several channels '
                       'or an output level: offer them before writing one'])}


def capture_plan_cmd(args):
    chans = None
    if args.afpx:
        import afpx
        chans = afpx.channels(afpx.decode(args.afpx))
    return plan(args.goal, chans, args.sample_rate, args.fft, args.seconds, args.mic,
                args.mic_gain_db, args.dsp_rate, args.junction_hz)


# ------------------------------------------------------------------ next
_PEAK = re.compile(r'\bpeak\b', re.I)
_T1 = re.compile(r'\bT1\s*([\d.]+)\s*ms\b', re.I)
_ROAD = re.compile(r'\b(road|driving|cruise|cruising)\b', re.I)
_CH = re.compile(r'\bch(\d+)\b', re.I)
_ENGINE = re.compile(r'\b(?:engine|motor) (?:idle|idling|on|running)\b|\bidle\b', re.I)
_POS = re.compile(r'\bP(\d+)\b', re.I)
_SYSTEM = re.compile(r'\b(system|sum|full|all)\b', re.I)
# switched off, these leave a hole in what would otherwise be the tonal reference
_TONE_PART = re.compile(r'\b(sub|subs|sub ?woofers?|front|mid|mids|mid ?bass(es)?|mid ?ranges?|woofers?|tweeters?|tw|left|right)\b')
_OTHER_DRIVER = re.compile(r'\b(mid|mids|midbass|midbasses|midrange|woofers?|doors?|tweeters?|front)\b', re.I)

# A left/right pair of one driver group is compared inside the passband both
# share: this far inside each -20 dB edge that is a crossover skirt (at or
# inside the crossover point for 24 dB/oct and steeper), and never above
# PAIR_BAND_TOP_HZ. Left to its default band, lr-match read the midranges'
# stopband on the 2026-07-14 solos and put the trim on the other side.
PAIR_BAND_INSET_OCT = 1.0
PAIR_BAND_TOP_HZ = 16000.0
PAIR_MAX_HOURS = 3.0           # a left and a right further apart than this are not one session at one volume
AMBIENT_GAP_DB = 10.0          # an "ambient" capture closer than this to the music is worth asking about
IMAGE_BAND_MIN_OCT = 2.0       # image mode reads each side against its own trend: it needs this much band
# afpx.infer_role names for each capture-name driver
_TUNE_ROLES = {'sub': ('sub',), 'tweeter': ('tweeter',), 'midbass': ('midbass/mid',),
               'mid': ('midbass/mid', 'midrange')}
# What to do with the list, for a session that is handed captures and no
# instructions. The order is the methodology's ("Tune order", "MMM-first
# tuning"); the commands only supply the findings.
ORDER = ('run every command in `run` that has no <placeholder>; fill a placeholder only with what the '
         'user confirmed (the DSP rate: pass --dsp-rate to `next` and it is filled in; a channel: ask)',
         'then act on what they report in this order, skipping a step with nothing to change, '
         're-capturing after each write (methodology.md, "Tune order"):',
         '1. levels and each driver alone (these may share one file): the top end as propose rules it '
         '(shelf_check: a tweeter level trim, or the shelf when shelf first is the better route) and the '
         'bass level (bass_balance); acoustic-xo skirt cuts; lr-match cuts. One cut per peak: where two '
         'of these cut the same driver at the same place, keep one',
         '2. timing and polarity, never in a file with EQ: the sub action umik-audit gives from Normal/Inverted '
         'captures (Sub_Mids), or bass-optimize or mmm-align (delay, polarity, all-pass)',
         '3. system tone, last: the bands propose gives on a capture made AFTER steps 1 and 2 (refine once '
         'the tune holds PEQ), then finish. Bands proposed before a step 1 or 2 change were '
         'fitted to a response that change replaces: show them as a preview, do not write them',
         'to check that a file landed: umik-audit --retune-from for several channels or any level trim; '
         'verify for EQ on the one channel you measured')


def _timed_sweep(cap):
    """A sweep measurement: REW's Format line says so, or -- an export without
    one, as rew_api.py writes -- the header states a timing reference, which
    an RTA capture never has."""
    kind = (cap['rew']['format'] or {}).get('kind')
    return kind == 'sweep' or (kind is None and cap['header'].get('timing_reference') is True)


def _binaural_problem(caps):
    """Why these four ear sweeps cannot go to binaural as they are, or None (its own rules)."""
    formats = [c['rew']['format'] or {} for c in caps]
    if any(c['header'].get('unsmoothed') is not True for c in caps):
        return ('they were exported with smoothing' if any(c['header'].get('unsmoothed') is False for c in caps) else
                'the files do not say they were exported without smoothing') + ': export the four again from REW with no smoothing. No new sweep is needed'
    if any(c['header'].get('timing_reference') is not True for c in caps):
        return 'they have no timing reference: measure the four again with one loopback or acoustic timing reference'
    if len({f.get('timing_reference') for f in formats}) > 1:
        return 'they do not share one timing reference: measure the four again with the same one'
    if formats[0].get('timing_reference') is None or None in [f.get('level_dbfs') for f in formats]:
        return ('the files do not state the sweep level and the kind of timing reference: use the saved .mdat session, '
                'or text exports made by REW itself')
    if len({f['level_dbfs'] for f in formats}) > 1:
        return 'they were swept at different levels: measure the four again at one level'
    return None


def _head_centre(cap):
    """A sweep with no position number, or position 1 (capture-plan's head centre)."""
    m = _POS.search(cap['name'])
    return not m or int(m.group(1)) == 1


def _at_ear(cap):
    return (cap['role']['position'] or '').endswith('ear')


def _pair_band(a, b):
    """(lo, hi) Hz where a left/right pair of one driver group plays at full
    level, or None for whole sides (no passband: the command's own band)."""
    if not (a['passband'] and b['passband']):
        return None
    lo, hi = max(a['passband'][0], b['passband'][0]), min(a['passband'][1], b['passband'][1])
    first = max(float(a['freqs'][0]), float(b['freqs'][0]))
    last = min(float(a['freqs'][-1]), float(b['freqs'][-1]))
    inset = 2.0 ** PAIR_BAND_INSET_OCT
    # an edge at the end of the data is the end of the measurement, not a skirt
    lo_in = lo if lo <= first * 1.01 else lo * inset
    hi_in = min(hi if hi >= last * 0.99 else hi / inset, PAIR_BAND_TOP_HZ)
    if hi_in <= lo_in:                      # under two octaves of passband: compare all of it
        lo_in, hi_in = lo, min(hi, PAIR_BAND_TOP_HZ)
    return (lo_in, hi_in) if hi_in > lo_in else None


def _has_section(chan):
    return any(chan.get(k + '_hz') and chan.get(k + '_slope_db_oct') and 20.0 < float(chan[k + '_hz']) < 20000.0
               for k in ('hp', 'lp'))


def _tune_channel(chans, cap):
    """The tune channel a driver solo was played through, when the tune leaves
    no choice that matters: every channel that could be this driver has ONE
    crossover, and the capture plays where that crossover passes. Returns
    (index, how many channels share it) or None (the user names the channel)."""
    role = cap['role']
    cands = [c for c in chans or [] if c.get('inferred_role') in _TUNE_ROLES.get(role['driver'], ())]
    xo = {(c.get('hp_hz'), c.get('hp_slope_db_oct'), c.get('lp_hz'), c.get('lp_slope_db_oct')) for c in cands}
    if len(xo) != 1 or not _has_section(cands[0]):
        return None
    lo, hi = cap['passband']
    hp, lp = cands[0].get('hp_hz'), cands[0].get('lp_hz')
    if (hp and float(hp) >= hi) or (lp and float(lp) <= lo):
        return None
    pick = cands[1] if role['side'] == 'right' and len(cands) == 2 else cands[0]
    return pick['index'], len(cands)


def _shared_section(chans, role, kind):
    """'HZ,SLOPE' of the one crossover section every channel of that role has, or None."""
    found = {(c.get(kind + '_hz'), c.get(kind + '_slope_db_oct')) for c in chans or []
             if c.get('inferred_role') == role}
    if len(found) != 1:
        return None
    hz, slope = next(iter(found))
    return '%g,%g' % (hz, slope) if hz and slope and 20.0 < float(hz) < 20000.0 else None


def _expand_inputs(paths):
    import scoresheet
    out, wavs, logs, sheets = [], [], [], []
    for p in paths:
        if os.path.isdir(p):
            for q in sorted(glob.glob(os.path.join(p, '*'))):
                low = q.lower()
                if low.endswith(('.txt', '.mdat')):
                    out.append(q)
                elif low.endswith('.wav'):
                    wavs.append(q)
                elif os.path.basename(low) == 'ab_log.json':
                    logs.append(q)
                elif low.endswith('.json') and scoresheet.is_sheet(q):
                    sheets.append(q)
        elif p.lower().endswith('.wav'):
            wavs.append(p)
        elif os.path.basename(p).lower() == 'ab_log.json':
            logs.append(p)
        elif p.lower().endswith('.json') and scoresheet.is_sheet(p):
            sheets.append(p)
        else:
            out.append(p)
    return out, wavs, logs, sheets


def _spec_by_name(caps):
    """Readable paths: file.mdat::Name when the name is unique in that file."""
    import mdat
    names = {}
    for c in caps:
        base, sel = mdat.split_spec(c['path'])
        names.setdefault(base, []).append(c['name'])
    out = {}
    for c in caps:
        base, sel = mdat.split_spec(c['path'])
        # a name like 12" Sub cannot be quoted for both shells: its number can
        if (sel is not None and names[base].count(c['name']) == 1
                and not re.search('["$`!\u2018-\u201e]', c['name'])):
            out[c['path']] = '%s::%s' % (base, c['name'])
        else:
            out[c['path']] = c['path']
    return out


# "System Sum 2" and "System Sum run 2" are repeats of "System Sum"; "System Sum v4" and
# "System Sum preset 2" are other settings, and "System Sum 120" is a frequency.
_RUN_INDEX = re.compile(r'(?:\s+0?(?:[1-9]|1\d|20)|\s*\brun\s*\d+)$')
_VERSION = re.compile(r'\b(?:v|ver|version|preset|stage|setup|tune|setting)\s*\d+[a-z]?\b|\b(?:before|after)\b')


def _folder(cap):
    """The folder of a text export, or the .mdat session a measurement is in."""
    import mdat
    base, sel = mdat.split_spec(cap['path'])
    return os.path.normcase(os.path.abspath(base if sel is not None else os.path.dirname(base) or '.'))


def _names(cap):
    """Everything the capture is called: its REW name and, for a text export, its
    file name (two exports named "System Sum" in REW can be a mono and a stereo one)."""
    import mdat
    names = [cap['name']]
    if mdat.split_spec(cap['path'])[1] is None:
        names.append(os.path.splitext(os.path.basename(cap['path']))[0])
    return [re.sub(r'[_\s]+', ' ', n.lower()).strip() for n in names]


def _said(cap):
    """(inverted, louder, mono) as the REW name or the file name says."""
    return tuple(any(q) for q in zip(*(zero_loopback._qualifiers(n)[:3] for n in _names(cap))))


def _sitting_numbers(caps):
    """{id(cap): sitting number} for the dated captures; an undated one is left out."""
    dated = [c for c in caps if c['rew'].get('date')]
    number = {(r['name'], r['date']): r['sitting'] for r in capture_audit._sittings(dated) or []}
    return {id(c): number.get((c['name'], c['rew']['date'])) for c in dated}


def _setting(cap, sittings):
    """What two captures must share to be runs of ONE setting."""
    tags = {m.group(0).replace(' ', '') for n in _names(cap) for m in _VERSION.finditer(n)}
    return (_folder(cap), sittings.get(id(cap)), _said(cap), frozenset(tags),
            str(capture_audit.settings(cap)['export_smoothing']))


def _hours_apart(a, b):
    import datetime
    dates = [c['rew'].get('date') for c in (a, b)]
    if None in dates:
        return 0.0
    first, second = (datetime.datetime.fromisoformat(d) for d in dates)
    return abs((first - second).total_seconds()) / 3600.0


def _side_pairs(lefts, rights, sittings, base):
    """(pairs, left out): one left and one right capture per driver. finish adds the captures of a
    side together, so a repeat, an old version or a tweeter only one side has reads as a pulled image."""
    def key(c):
        role = c['role']
        return tuple(role['drivers']) if role['combined'] else (role['driver'],), role['position']
    groups = [{}, {}]
    for group, rows in zip(groups, (lefts, rights)):
        for c in rows:
            group.setdefault(key(c), []).append(c)
    for a, b in (groups, groups[::-1]):             # "Left Door" beside "Right Mid" is one pair of midbasses
        for drivers, seat in [k for k in a if k[0] == ('midbass',) and k not in b]:
            if (('mid',), seat) in b and (('mid',), seat) not in a:
                a[('mid',), seat] = a.pop((drivers, seat))
    pairs = []
    for k in groups[0]:
        best = [(l, r) for l in groups[0][k] for r in groups[1].get(k, ()) if _hours_apart(l, r) < PAIR_MAX_HOURS]
        if best:
            pairs.append(max(best, key=lambda pair: (
                _setting(pair[0], sittings) == _setting(pair[1], sittings),
                pair[0]['role']['stage'] == pair[1]['role']['stage'],
                base is not None and _setting(pair[0], sittings)[:2] == _setting(base, sittings)[:2],
                min(c['rew'].get('date') or '' for c in pair))))
    used = [id(c) for pair in pairs for c in pair]
    return pairs, [c for c in lefts + rights if id(c) not in used]


_NOT_A_CAPTURE = re.compile(r'\b(target|house curve)\b', re.I)


def _from_rew(cap):
    """Does the header say REW (or rew_api.py) measured this? A target curve or a
    table of numbers loads as well as a capture does."""
    return (cap['header'].get('timing_reference') is not None or not cap['path'].lower().endswith('.txt')
            or any(re.match(r'(?i)(measurement data\b|(format|source|dated|measurement|capture|smoothing)\s*:)', ln)
                   for ln in cap['header']['lines']))


def _is_impulse_wav(path):
    """An impulse response saved as a WAV, not a recording of noise: nearly all of its
    energy sits in one half second."""
    import numpy as np
    import frames
    try:
        x, rate = frames.read_wav(path)
    except (ValueError, OSError):
        return False
    energy = np.concatenate([[0.0], np.cumsum(x[:, 0] ** 2)]) if len(x) else np.zeros(1)
    if not energy[-1] > 0:
        return False
    peak, half = int(np.argmax(np.abs(x[:, 0]))), int(rate / 4)
    return bool(energy[min(len(x), peak + half)] - energy[max(0, peak - half)] >= 0.9 * energy[-1])


def _is_impulse_text(path):
    import decay
    try:
        decay.load_ir_text(path)
    except (ValueError, OSError):
        return False
    return True


def _has_impulse(cap):
    """A text export of a sweep is a frequency response; only the saved session holds the impulse."""
    import mdat
    return mdat.is_spec(cap['path']) and bool((mdat.select(cap['path']).get('sweep') or {}).get('ir'))


def _readable(files):
    """(captures, what was left out and why, impulse exports): one stray text file must not stop the rest."""
    caps, skipped, impulses, error = [], [], [], None
    for path in capture_audit.expand(files):
        if os.name == 'nt':
            path = path.replace('\\', '/')      # one spelling everywhere, and Git Bash can read it
        try:
            caps.append(capture_audit.load_capture(path))
        except (ValueError, OSError) as exc:
            if not path.lower().endswith('.txt') or not os.path.isfile(path):
                raise                       # a damaged session or a mistyped name is not a stray note
            if _is_impulse_text(path):
                impulses.append(path)
                continue
            error = error or exc
            skipped.append('%s was skipped: not a REW export (%s). If it is a capture, export it again '
                           'from REW as text' % (path, exc))
    some = any(_from_rew(c) for c in caps)
    keep = []
    for c in caps:
        if not _from_rew(c) and (some or _NOT_A_CAPTURE.search(' '.join(_names(c)))):
            skipped.append('%s was skipped: it has no REW measurement header, so it reads as a target or '
                           'other curve, not a capture. If it is a capture, export it again from REW as text '
                           '(give a target to --target)' % c['path'])
        else:
            keep.append(c)
    if error and not keep and not impulses:
        raise error
    return keep, skipped, impulses


def _sub_midbass_triples(caps, sittings):
    """Rows like the audit's left/right/both triples, for the sub alone, the midbasses alone
    and the two together ("Sub", "Midbass Both", "Sub Midbass Both"), with their captures.
    One folder, one sitting, and all three mono or none: otherwise they are not one set."""
    groups = {}
    for c in caps:
        role, low = c['role'], ' '.join(_names(c))
        inverted, louder, mono = _said(c)
        if (role['ambient'] or role['stage'] or role['side'] not in (None, 'both') or inverted or louder
                or _T1.search(c['name']) or _PEAK.search(c['name']) or _ROAD.search(c['name'])):
            continue
        sub = bool(re.search(r'\b(sub|subs|subwoofers?)\b', low))
        mids = bool(re.search(r'\b(mid ?bass(es)?|woofers?|doors?)\b', low))
        other = bool(re.search(r'\b(tweeters?|mids?(?! ?bass)|midranges?|rears?|system|sum|full|stage)\b', low))
        if other or not (sub or mids):
            continue
        slot = 'both' if sub and mids else 'sub' if sub else 'mids'
        if slot != 'both' and role.get('combined'):
            continue
        key = (_folder(c), sittings.get(id(c)), mono, _setting(c, sittings)[3])
        groups.setdefault(key, {}).setdefault(slot, []).append(c)
    out = []
    for g in groups.values():
        if len(g) == 3 and all(len(v) == 1 for v in g.values()):
            trio = [g['sub'][0], g['mids'][0], g['both'][0]]
            row = capture_audit.triple_levels(trio, (0, 1, 2))
            smooth = {str(capture_audit.settings(c)['export_smoothing']) for c in trio}
            if len(smooth) > 1:
                row.update(smoothing_mismatch=sorted(smooth), consistent=False)
            out.append((row, trio))
    return out


# The single captures umik-audit takes from its folder, by file name (its pairs come from zero_loopback)
_UMIK_SINGLES = (
    'Ambient', 'Front Left Tweeter|Front L Tweeter', 'Front Right Tweeter|Front R Tweeter',
    'Front Left Midbass|Front L Mid', 'Front Right Midbass|Front R Mid',
    'Front Midbass Mono|Front Mids Mono|Front Mids', 'Front Stage|Front Tweeters + Mids', 'System Sum',
    'System Sum Volume Up|System Sum Vol Up|System Sum Louder', 'Road Noise', 'Subwoofer|Sub',
    'Subwoofer Mono|Sub Mono', 'Rear Left|Rear L Mid|Rear L', 'Rear Right|Rear R Mid|Rear R',
    'System Sum Mono|System Sum Correlated|Correlated System Sum')


def _umik_reads(folder, with_tune):
    """The file names umik-audit --dir takes from this folder."""
    names = [[n + '.txt' for n in row.split('|')] for row in _UMIK_SINGLES]
    sides = [zero_loopback._pair_names(s) for s in 'LR']
    mono, stereo = zero_loopback._sub_mids_pair_names(mono=True), zero_loopback._sub_mids_pair_names(mono=False)
    names += [n for pair in sides + [mono, stereo] for n in pair]
    if with_tune:
        names += [zero_loopback._half_names(s) for s in 'LR']
    found = [zero_loopback._find_trace(folder, n) for n in names]
    if (zero_loopback._find_trace(folder, mono[0]) and not zero_loopback._find_trace(folder, mono[1])
            and not zero_loopback._find_trace(folder, stereo[0])):
        found.append(zero_loopback._find_trace(folder, zero_loopback._SHORT_SUB_INVERTED))
    return {os.path.basename(f) for f in found if f}


def _flip_partner(cap):
    """What a normal/inverted capture umik-audit knows by name still needs beside it, or None."""
    name = os.path.basename(cap['path']).lower()
    sides = [(zero_loopback._pair_names(s), 'Front %s Tweeter + Mid ' % s, 'Tweeter Inverted') for s in 'LR']
    for (normal, inverted), stem, flipped in sides + [
            (zero_loopback._sub_mids_pair_names(mono=True), 'Front Midbass + Subwoofer Mono ', 'Subwoofer Inverted'),
            (zero_loopback._sub_mids_pair_names(mono=False), 'Front Midbass + Subwoofer ', 'Subwoofer Inverted')]:
        if name in [n.lower() for n in normal]:
            return stem + flipped
        if name in [n.lower() for n in inverted]:
            return stem + 'Normal'
    return None


def _unused(caps, run, word, blocked, held, umik=()):
    """Every capture no listed command names, and why.
    held: ids of the captures in a cancel-check set that is blocked.
    umik: ids of the captures a listed umik-audit takes from its folder."""
    commands = ' '.join(' %s ' % r['command'] for r in run)
    out = []
    for c in caps:
        if ' %s ' % word(c) in commands:
            continue
        role, (inverted, louder, mono) = c['role'], _said(c)
        inverted, partner = inverted or role['inverted'], _flip_partner(c)
        drivers = ' and '.join(role['drivers'])
        if id(c) in umik:
            why = 'its name is right: umik-audit in `run` reads it from the folder'
        elif id(c) in held or any(b['what'].endswith(' with ' + c['name']) for b in blocked):
            why = 'the check it belongs to is blocked: see `blocked`'
        elif _timed_sweep(c) and (_at_ear(c) or _POS.search(c['name'])) and any(
                b['what'].startswith(('binaural', 'bass-optimize')) for b in blocked):
            why = 'the check it belongs to is blocked: see `blocked`'
        elif _timed_sweep(c):
            why = ('a full-system sweep: no listed command needs it. audible-study articulation can use its saved '
                   'impulse' if role['driver'] == 'full' else
                   'a timed sweep: junction, probe and bass-trials can use it once you confirm the pair of '
                   'drivers' if role['driver'] else 'a sweep whose name does not say which driver and side played')
        elif partner:
            why = 'its name is right, but umik-audit needs "%s" beside it in the same folder' % partner
        elif inverted:
            why = ('an inverted capture: only umik-audit can use it, with its normal capture beside it. '
                   'capture-plan --goal polarity-flip lists the names it reads')
        elif role['driver'] == 'rear' or re.search(r'\brears?\b', c['name'], re.I):
            why = 'a rear speaker: no listed command reads it. rear-fill compares it with the fronts'
        elif role['ambient'] or _ROAD.search(c['name']):
            why = 'a noise capture that no listed command needs'
        elif _ENGINE.search(c['name']) and role['driver'] is None:
            why = 'reads as the engine running with no music: no listed command needs it'
        elif _at_ear(c):
            why = 'made at one ear: no listed command compares moving-mic captures of the two ears'
        elif _PEAK.search(c['name']):
            why = 'a peak trace: it needs the average capture of the same name from the same sitting'
        elif _T1.search(c['name']):
            why = 'a delayed capture: mmm-align needs the same capture without the delay beside it'
        elif role['stage']:
            why = 'a %s capture: xo-check needs the XO capture of this driver and its RAW or EQ one' % role['stage']
        elif louder:
            why = ('a louder capture: emma-volume needs the plain full-system capture from the same '
                   'folder and sitting beside it')
        elif role['side'] in ('left', 'right') and role['driver'] in ('full', None) and any(
                o is not c and o['role']['driver'] == role['driver'] and o['role']['side'] == role['side']
                and o['role']['stage'] == role['stage'] and not _timed_sweep(o) for o in caps):
            why = ('there is more than one %s capture of this kind, so `next` cannot tell which left, right and '
                   'both belong together. Pass one session at a time' % role['side'])
        elif role['side'] in ('left', 'right') and role['driver'] in ('full', None):
            why = 'one side alone: it needs the left, the right and both together from one sitting'
        elif role['driver'] == 'full':
            why = ('a mono capture: only umik-audit reads it, if listed' if mono else
                   'another full-system or front-stage capture: the tone commands use one setting')
        elif role['driver'] is None:
            why = 'its name does not say which driver and side played: rename it and run `next` again'
        elif role['combined']:
            why = ('its name is right, but it is %s together, so it is no driver\'s solo. Run `pipeline.py '
                   'capture-plan` for the captures it needs beside it' % drivers)
        else:
            why = ('its name is right (%s), but no listed command needs it as it stands. Run `pipeline.py '
                   'capture-plan` for the captures it needs beside it' % ' '.join(filter(None, (role['side'], drivers))))
        out.append({'name': c['name'], 'file': c['path'], 'why': why})
    return out


def next_steps(paths, afpx_path=None, target='default', dsp_rate=None):
    """dsp_rate: the CONFIRMED internal rate. It is written into every listed
    command that takes one; without it the commands that cannot run without a
    rate carry a <confirmed rate> placeholder."""
    if dsp_rate is not None and not dsp_rate > 0:
        raise ValueError('--dsp-rate is the confirmed internal DSP rate in Hz, for example 96000')
    files, wavs, logs, sheets = _expand_inputs(paths)
    if not files and not wavs and not logs and not sheets:
        raise ValueError('no captures found in %s' % ', '.join(paths))
    caps, skipped, impulses = _readable(files) if files else ([], [], [])
    impulses += [w for w in wavs if _is_impulse_wav(w)]
    wavs = [w for w in wavs if w not in impulses]
    files = [c['path'] for c in caps]
    if not files and not wavs and not logs and not sheets and not impulses:
        raise ValueError('no REW captures found: %s' % '; '.join(skipped))
    report = capture_audit.audit(files) if files else {'captures': [], 'set': {'flags': [], 'triples': []},
                                                       'table': []}
    show = _spec_by_name(caps)
    rows = report['captures']
    sittings = _sitting_numbers(caps)
    # the captures behind each triple, by position: two files can carry one REW name
    triple_caps = {id(t): [caps[i] for i in found]
                   for t, found in zip(report['set']['triples'], capture_audit.find_triples(caps))}
    run, blocked, missing, info = [], [], [], list(skipped)

    def add(cmd, why):
        run.append({'command': 'pipeline.py ' + cmd, 'why': why})

    def p(cap):
        return _q(show[cap['path']])
    target_arg = target if target == 'default' else _q(target)
    rate_opt = (' --dsp-rate %g' % dsp_rate) if dsp_rate else ''
    chans = None
    if afpx_path:
        try:
            import afpx
            chans = afpx.channels(afpx.decode(afpx_path))
        except Exception as exc:              # `next` only reads: an unreadable tune costs the channel hints
            info.append('could not read %s (%s): channels and crossovers are left for you to fill in'
                        % (afpx_path, exc))
    sweeps = [c for c in caps if _timed_sweep(c)]
    timed = {id(c) for c in sweeps}
    rta = [c for c in caps if id(c) not in timed and (c['rew']['format'] or {}).get('kind') in ('rta', None)]
    peaks = [c for c in rta if _PEAK.search(c['name'])]
    plain = [c for c in rta if c not in peaks]
    ambient = [c for c in plain if c['role']['ambient'] and not _ROAD.search(c['name'])]
    road = [c for c in plain if _ROAD.search(c['name'])]
    playing = [c for c in plain if c['passband'] and not c['role']['ambient'] and not c['role']['inverted']]
    # two drivers together are nobody's solo: the second one's music would be read as noise
    solos = [c for c in playing if not c['role']['combined']]
    full = [c for c in plain if c['role']['driver'] == 'full' and c['role']['side'] in ('both', None)
            and not c['role']['ambient'] and not _ROAD.search(c['name'])
            and not c['role']['inverted'] and not c['role']['combined']
            and not (_SYSTEM.search(c['name']) and any(_TONE_PART.search(m) for m in c['role']['muted']))]
    # "System Sum" over "Front Stage": the whole system, sub included, is the tonal reference
    # and the plain capture over a mono, louder or inverted one, from the latest sitting
    newest = {}
    for c in full:
        newest[_folder(c)] = max(newest.get(_folder(c), ''), c['rew'].get('date') or '')
    full.sort(key=lambda c: (capture_audit.settings(c)['export_smoothing'] not in ('none', None), c['name']))
    full.sort(key=lambda c: (sittings.get(id(c)) or 0, newest[_folder(c)]), reverse=True)
    full.sort(key=lambda c: (_at_ear(c), not re.search(r'\b(system|sum|full|all)\b', c['name'], re.I), any(_said(c))))
    problems = {r['file']: [f['code'] for f in r['flags'] if f['level'] == 'problem'] for r in rows}

    if ambient and full:
        quiet, loud = ((c['rew']['levels'] or {}).get('dba') for c in (ambient[0], full[0]))
        if quiet is not None and loud is not None and loud - quiet < AMBIENT_GAP_DB:
            info.append('%s is read as background noise from its name, but it is only %.0f dB below %s. '
                        'If music or test noise was playing in it, rename it and run `next` again. If not, '
                        'the car was too noisy: capture the system louder or the car quieter'
                        % (ambient[0]['name'], loud - quiet, full[0]['name']))
    floor_args = (' --noise-floor ' + ' '.join(p(c) for c in solos)) if solos else ''
    amb_arg = (' --ambient ' + p(ambient[0])) if ambient else ''
    triple_rows = [t for t in report['set']['triples'] if t.get('consistent') is not False]
    bad_triples = [t for t in report['set']['triples'] if t.get('consistent') is False]
    for t in list(triple_rows):
        # two folders AND two sittings: nothing says they were one tune at one volume
        used = triple_caps[id(t)]
        if len({_folder(c) for c in used}) > 1 and len({sittings.get(id(c)) for c in used}) > 1:
            triple_rows.remove(t)
            blocked.append({'what': 'cancel check, coherence and lr-match for %s' % ' / '.join(t['files']),
                            'why': 'they come from different folders and sittings, so they may be different '
                                   'tunes: capture the three together in one sitting'})
    bass_triples = _sub_midbass_triples(rta, sittings)
    for row, trio in bass_triples:
        triple_caps[id(row)] = trio
        if row['consistent'] is False:
            bad_triples.append(row)
    bass_triples = [row for row, _trio in bass_triples if row['consistent'] is not False]
    for t in bad_triples:
        why = []
        halves, together = triple_caps[id(t)][:2], triple_caps[id(t)][2]
        # "Front L" + "Front R" is not "System Sum": the sub (and rears) play in that one too
        whole = (_SYSTEM.search(together['name']) and not re.search(r'\bfront\b', together['name'], re.I)
                 and all(re.search(r'\bfront\b', c['name'], re.I) or c['role']['muted'] for c in halves))
        if t.get('smoothing_mismatch'):
            why.append('they were exported with different smoothing (%s): export the three again from REW '
                       'with one smoothing setting, or hand over the saved .mdat session, which is read '
                       'unsmoothed%s' % (', '.join(t['smoothing_mismatch']), '' if whole else
                                         ' -- no new capture is needed'))
        off = [c for c in t.get('checks') or [] if c.get('consistent') is False]
        if whole:
            why.append('%s has the whole system playing, sub included, so it is not %s and %s together: capture '
                       '"Front Both" (both front sides, sub off) at the same volume'
                       % (together['name'], halves[0]['name'], halves[1]['name']))
        elif off:
            why.append('the playback level was not held: together they read %+.1f dB against the sum of '
                       'the two halves -- capture the three again without touching the volume'
                       % off[0]['difference_db'])
        first = triple_caps[id(t)][0]['role']
        matched = first['driver'] in ('full', None, 'mid', 'tweeter', 'midbass') and first['side'] == 'left'
        blocked.append({'what': 'cancel check%s for %s' % (', coherence and lr-match' if matched else
                                                           ' and coherence', ' / '.join(t['files'])),
                        'why': '; '.join(why) or 'its captures do not share one playback level or export '
                                                 'setting'})
    cancel = ''.join(' --cancel-check %s' % ' '.join(p(c) for c in triple_caps[id(t)])
                     # a sub/midbass set says nothing above the bass, and any --cancel-check lets
                     # propose offer boosts: it goes in beside a left/right set, never by itself
                     for t in (triple_rows + bass_triples if triple_rows else []))
    if full:
        base = full[0]
        stem = _RUN_INDEX.sub('', _names(base)[0])
        repeats = [c for c in full if _RUN_INDEX.sub('', _names(c)[0]) == stem
                   and _setting(c, sittings) == _setting(base, sittings)]
        others = [c for c in full if not any(c is o for o in repeats)
                  and (_VERSION.sub('', _RUN_INDEX.sub('', _names(c)[0])) == _VERSION.sub('', stem)
                       or _setting(c, sittings)[:2] != _setting(base, sittings)[:2])]
        if others:
            info.append('%d other full-system capture%s not averaged with %s (%s): another folder, sitting, '
                        'tune version or smoothing, or a mono, louder or inverted capture. Pass one session at a time. '
                        'To compare before and after, use mmm-compare or verify'
                        % (len(others), ' was' if len(others) == 1 else 's were', show[base['path']],
                           ', '.join(show[c['path']] for c in others)))
        source = ('--positions %s' % ' '.join(p(c) for c in repeats)) if len(repeats) >= 2 \
            else '--measurement %s' % p(base)
        peak = next((c for c in peaks if re.sub(_PEAK, '', c['name']).strip().lower()
                     == base['name'].strip().lower() and _setting(c, sittings) == _setting(base, sittings)), None)
        peak_arg = (' --peak-trace %s' % p(peak)) if peak and len(repeats) < 2 else ''
        if problems.get(base['path']):
            blocked.append({'what': 'trusting %s for bass' % base['name'],
                            'why': ', '.join(problems[base['path']])})
        bass_use = next((r['usable_for']['bass_decisions'] for r in rows if r['file'] == base['path']), '')
        if str(bass_use).startswith('above'):
            info.append('%s: bass is usable %s' % (base['name'], bass_use))
        common = '%s --target %s --capture mmm%s%s%s%s' % (source, target_arg, amb_arg, floor_args, cancel, peak_arg)
        add('analyze ' + common, 'tone, bass balance and the cancellation map of the full system')
        add('propose ' + common + rate_opt + (' --slots-from %s' % _q(afpx_path) if afpx_path else ''),
            'a PEQ proposal from the same evidence (writes nothing). Its shelf_check says whether a '
            'top-end shelf or a tweeter level trim comes first, with the PEQ that would follow the shelf' +
            ('; it is fitted to the PEQ slots the tune has free (slot_check)' if afpx_path else ''))
        if afpx_path:
            add('refine --afpx %s --channels <channels> --dsp-rate %s %s'
                % (_q(afpx_path), ('%g' % dsp_rate) if dsp_rate else '<confirmed rate>', common),
                'when the capture was made through a tune that already has PEQ')
        dbc = ((base['header'].get('rew') or {}).get('levels') or {}).get('dbc')
        add('listening-level ' + ('--capture %s' % p(base) if dbc is not None else
                                  '--listening-db <your listening level in dBC>'), 'the ISO 226 voicing option for your listening level')
        if road:
            add('road-noise --noise %s --music %s' % (p(road[0]), p(base)),
                'a driving-preset voicing option from the road-noise capture')
        if peak:
            add('stability --average %s --peak %s' % (p(base), p(peak)), 'which bass moves with your head')
        base_said = _said(base)
        loud = next((c for c in full if _said(c) == (base_said[0], True, base_said[2]) and not base_said[1]
                     and _setting(c, sittings)[:2] == _setting(base, sittings)[:2]), None)
        if loud:
            add('emma-volume --normal %s --loud %s' % (p(base), p(loud)),
                'whether the balance holds when the volume goes up; it says so when the two captures '
                'are not about 6 dB apart')
        if not peak and len(repeats) < 2:
            missing.append('a peak trace of the full system ("Save both") or a second run: '
                           'bass stability and measured repeatability')
    else:
        missing.append('a full-system capture ("System Sum")')
    for t in triple_rows + bass_triples:
        a, b, both = triple_caps[id(t)]
        others = [c for c in solos if all(c is not x for x in (a, b, both))]
        floor = (' --floor ' + ' '.join(p(c) for c in others)) if others else ''
        add('coherence --a %s --b %s --together %s%s' % (p(a), p(b), p(both), floor),
            'where alignment can change the tone between these two, and where only EQ can')
        if a['role']['driver'] in ('full', None, 'mid', 'tweeter', 'midbass') and a['role']['side'] == 'left':
            info.append('For %s and %s, confirm equal-level L/R MMM with identical excitation together, '
                        'then rerun coherence with --stereo-pair for the five-position pan and trim tests.'
                        % (a['name'], b['name']))
            pair = _pair_band(a, b)
            band_arg = (' --band %.0f %.0f' % pair) if pair else ''
            add('lr-match --left %s --right %s --target %s%s' % (p(a), p(b), target_arg, band_arg),
                'left/right tonal match from the two halves' +
                (" (one driver pair, inside the passband the two share: its trim and cuts go on that "
                 "driver's channels only)" if pair else ''))
            if pair is None or pair[1] >= pair[0] * 2.0 ** IMAGE_BAND_MIN_OCT:
                confirm = [both] + [c for c in full[:1] if c not in (a, b, both)]
                add('lr-match --mode image --left %s --right %s --target %s%s --confirm %s%s'
                    % (p(a), p(b), target_arg, band_arg, ' '.join(p(c) for c in confirm), rate_opt),
                    'left/right balance band by band: cuts only, on the louder side where it has a peak '
                    'of its own; %s confirm%s a cut narrower than Q 4. One set of cuts per pair: these '
                    'when it proposes any, otherwise the target-mode ones above -- never both (each set '
                    'was sized without the other)'
                    % (' and '.join(c['name'] for c in confirm), 's' if len(confirm) == 1 else ''))
    # each driver alone against the slope its crossover was chosen for
    drivers = [c for c in solos if c['role']['stage'] in (None, 'EQ') and not _T1.search(c['name'])
               and (_CH.search(c['name']) or c['role']['side'] in ('left', 'right')
                    or c['role']['driver'] == 'sub' and c['role']['side'] is None
                    and not _OTHER_DRIVER.search(c['name']))]
    if drivers and afpx_path:
        for c in drivers:
            named = _CH.search(c['name'])           # capture-plan's "ch2 midbass EQ" says its channel
            hit = None if named else _tune_channel(chans, c)
            others = [o for o in solos if o is not c] + ambient[:1]
            add('acoustic-xo --capture %s --afpx %s --channel %s --dsp-rate <confirmed rate>%s'
                % (p(c), _q(afpx_path), int(named.group(1)) if named else hit[0] if hit else '<channel>',
                   (' --floor ' + ' '.join(p(o) for o in others)) if others else ''),
                "this driver's acoustic roll-off against the slope its crossover was chosen for; a skirt "
                'above the slope gets a cuts-only proposal' +
                (' (channel %d is read from the tune: %s; confirm it)'
                 % (hit[0], 'the only channel with this driver\'s crossover' if hit[1] == 1 else
                    '%s channels that could be this driver share one crossover, so the verdict does not '
                    'depend on which it is' % ('both' if hit[1] == 2 else 'all %d' % hit[1])) if hit else
                 " (the channel is the one in the capture's name)" if named else
                 ' (the tune leaves more than one answer for which channel this is: ask)'))
    elif drivers:
        info.append('acoustic-xo checks each driver solo (%s) against the slope its crossover was chosen '
                    'for: pass --afpx <the tune these captures were made through> to have it listed, or '
                    'run it with --hp/--lp HZ,SLOPE' % ', '.join(c['name'] for c in drivers[:8]))
    t1 = [c for c in plain if _T1.search(c['name'])]
    for d in t1:
        base_name = _T1.sub('', d['name']).strip()
        together = next((c for c in caps if c['name'] == base_name and _folder(c) == _folder(d)), None)
        near = sorted(plain, key=lambda c: (_folder(c) != _folder(d), sittings.get(id(c)) != sittings.get(id(d))))
        sub = next((c for c in near if c['role']['driver'] == 'sub' and not c['role']['combined'] and c['role']['side'] in (None, 'both')
                    and c is not together and not _T1.search(c['name']) and c['role']['stage'] is None), None)
        mb = next((c for c in near if c['role']['driver'] == 'midbass' and not c['role']['combined']
                   and c is not together
                   and not _T1.search(c['name'])), None)
        tau = float(_T1.search(d['name']).group(1))
        if together and sub and mb:
            hz = 250.0 / tau
            add('mmm-align --a %s --b %s --together %s --together-delayed %s --tau1-ms %g --band %.0f %.0f%s'
                % (p(sub), p(mb), p(together), p(d), tau, hz / 1.6, hz * 1.6, rate_opt),
                'sub/midbass delay and polarity from the four captures (a prediction to confirm)')
        else:
            blocked.append({'what': 'mmm-align with %s' % d['name'],
                            'why': 'needs "Sub", "Midbass Both" and "%s" captures as well' % base_name})
    stages = {}
    for c in plain:
        r = c['role']
        if r['stage']:
            ch = _CH.search(c['name'])
            key = ('ch', int(ch.group(1))) if ch else (r['driver'] or '', r['side'] or '')
            stages.setdefault(key, {})[r['stage']] = c
    for key, st in sorted(stages.items(), key=lambda kv: str(kv[0])):
        planned = key[0] == 'ch'          # capture-plan names: RAW keeps the high-pass
        label = 'channel %d' % key[1] if planned else ('%s %s' % (key[1], key[0] or 'driver')).strip()
        if 'XO' in st and ('RAW' in st or 'EQ' in st):
            cmd = 'xo-check --xo %s' % p(st['XO'])
            if 'RAW' in st:
                cmd = 'xo-check --raw %s --xo %s' % (p(st['RAW']), p(st['XO']))
                if planned:
                    cmd += ' --section lp'
            if 'EQ' in st:
                cmd += ' --eq %s' % p(st['EQ'])
            if afpx_path:
                cmd += ' --afpx %s --channel %s' % (_q(afpx_path), key[1] if planned else '<channel>')
            else:
                cmd += ' --hp HZ,SLOPE [--lp HZ,SLOPE]'
            cmd += ' --dsp-rate <confirmed rate>'
            if solos:
                cmd += ' --floor ' + ' '.join(p(c) for c in solos[:4])
            add(cmd, 'the crossover and PEQ the DSP actually applied on %s' % label)
    if sweeps:
        info.append('Reuse saved bass/system sweep impulses with audible-study articulation. '
                    'Shared timing and a measured sum are required to compare sub/front delays.')
        # the sub and both midbasses, one timed sweep each at every mic position ("Sub P1",
        # "Left Mid P1", "Right Mid P1", ... as capture-plan --goal bass3 names them)
        spots = {}
        for c in sweeps:
            m, r = _POS.search(c['name']), c['role']
            if r['combined'] and r['driver'] != 'sub':
                continue
            slot = ('sub' if r['driver'] == 'sub' and r['side'] is None and not _OTHER_DRIVER.search(c['name'])
                    else r['side'] if r['driver'] in ('mid', 'midbass') and r['side'] in ('left', 'right')
                    else None)
            if m and slot:
                spots.setdefault(int(m.group(1)), {})[slot] = c
        whole = [n for n in sorted(spots) if len(spots[n]) == 3]
        for n in sorted(spots):
            if len(spots[n]) < 3:
                blocked.append({'what': 'bass-optimize at mic position %d' % n,
                                'why': 'needs the sub, the left midbass and the right midbass there ("Sub P%d", '
                                       '"Left Mid P%d", "Right Mid P%d"): found only %s'
                                       % (n, n, n, ', '.join(c['name'] for c in spots[n].values()))})
        for n in list(whole):
            trio = spots[n].values()
            refs = {(c['rew']['format'] or {}).get('timing_reference') for c in trio} - {None}
            if len(refs) > 1 or any(c['header'].get('timing_reference') is False for c in trio):
                whole.remove(n)
                blocked.append({'what': 'bass-optimize at mic position %d' % n,
                                'why': 'the three sweeps %s: measure them again with one loopback or acoustic '
                                       'timing reference' % ('use different timing references' if len(refs) > 1
                                                             else 'have no timing reference')})
        if whole:
            lp, hp = _shared_section(chans, 'sub', 'lp'), _shared_section(chans, 'midbass/mid', 'hp')
            add('bass-optimize --sub %s --left %s --right %s --dsp-rate <confirmed rate>%s'
                % (' '.join(p(spots[n]['sub']) for n in whole), ' '.join(p(spots[n]['left']) for n in whole),
                   ' '.join(p(spots[n]['right']) for n in whole),
                   (' --sub-lp %s --mid-hp %s' % (lp, hp)) if lp and hp else ''),
                'the sub and both midbasses solved together over %d mic position%s: polarity, then delay, '
                'then one all-pass (a prediction to enter by hand and re-capture; no EQ)%s'
                % (len(whole), '' if len(whole) == 1 else 's',
                   '; the crossover corners are read from the tune, to score nearby ones as well'
                   if lp and hp else ''))
        by_driver, ears = {}, {}
        for c in sorted(sweeps, key=_head_centre):  # position 1 (the head centre) wins: an image is read there
            r = c['role']
            driver = '+'.join(r['drivers']) if r['combined'] else r['driver']
            if r['inverted'] or r['ambient']:
                continue
            if _at_ear(c):
                ears.setdefault(driver, {})[r['side'], r['position']] = c
            else:
                by_driver.setdefault((driver, r['position']), {})[r['side']] = c
        for driver, got in sorted(ears.items(), key=lambda kv: str(kv[0])):
            four = [(s, e + ' ear') for s in ('left', 'right') for e in ('left', 'right')]
            if driver == 'sub' or not any(k in got for k in four):
                continue
            problem = _binaural_problem([got[k] for k in four]) if all(k in got for k in four) else None
            if problem:
                blocked.append({'what': 'binaural for the %s sweeps at the ears' % (driver or 'front'), 'why': problem})
            elif all(k in got for k in four):
                add('binaural --captures %s' % ' '.join(p(got[k]) for k in four),
                    'what each ear hears from the %s left and right speakers together. Add --shared-clock '
                    'only with one fixed loopback reference for all four' % (driver or 'front'))
            else:
                blocked.append({'what': 'binaural for the %s sweeps at the ears' % (driver or 'front'),
                                'why': 'needs four sweeps, each speaker at each ear. Still to capture: %s'
                                       % ', '.join('%s speaker at the %s' % k for k in four if k not in got)})
        for (driver, _seat), sides in sorted(by_driver.items(), key=lambda kv: str(kv[0])):
            if 'left' in sides and 'right' in sides and driver != 'sub':     # a sub places no image
                add('imaging --solo-l %s --solo-r %s' % (p(sides['left']), p(sides['right'])),
                    'where the %s image sits against frequency (timed sweeps carry phase)'
                    % (driver or 'L/R'))
        for side in ('left', 'right'):
            pair = [next((c for c in sweeps if c['role']['side'] == side and c['role']['driver'] in names
                          and not c['role']['combined'] and not c['role']['inverted'] and not _at_ear(c)
                          and _head_centre(c)), None) for names in (('midbass', 'mid', 'midrange'), ('tweeter',))]
            if all(pair):
                hz = next((c['hp_hz'] for c in chans or [] if c['inferred_role'] == 'tweeter' and c.get('hp_hz')), None)
                add('junction --lower %s --upper %s --crossover %s'
                    % (p(pair[0]), p(pair[1]), '%g' % hz if hz else '<tweeter crossover Hz>'),
                    'how the %s mid and tweeter add at their crossover%s. On a 3-way, use the driver that '
                    'meets the tweeter' % (side, ' (read from the tune: confirm it)' if hz else ''))
        info.append('timed sweeps found (%s): junction, probe and bass-trials take them for delays '
                    'and polarity -- they need the crossover and a pair of drivers, so confirm which '
                    'pair first' % ', '.join(c['name'] for c in sweeps[:8]))
    for w in wavs:
        add('frames --wav %s --out-dir frames' % _q(w),
            'per-block statistics of that pass: its own repeatability, robust mean and peak trace')
    for lg in logs:
        add('prefs --log %s' % _q(lg), 'your voicing preference from the logged blind A/Bs')
    # finishing touches after the curve, from whatever this set holds
    lefts, rights = ([c for c in solos if c['role']['side'] == side and not _at_ear(c) and c['role']['stage'] in (None, 'EQ')]
                     for side in ('left', 'right'))
    pairs, left_out = _side_pairs(lefts, rights, sittings, full[0] if full else None)
    if not pairs:                               # no solos of both sides: each side's drivers together
        lefts, rights = ([c for c in playing if c['role']['side'] == side and not _at_ear(c) and c['role']['stage'] in (None, 'EQ')]
                         for side in ('left', 'right'))
        pairs, left_out = _side_pairs(lefts, rights, sittings, full[0] if full else None)
    lefts, rights = [l for l, _r in pairs], [r for _l, r in pairs]
    if left_out:
        info.append('finish compares one left and one right capture per driver from one session: %s left out '
                    '(a repeat, another version or day, or no partner on the other side)'
                    % ', '.join(c['name'] for c in left_out))
    subs = [c for c in plain if c['role']['driver'] == 'sub' and c['role']['side'] in (None, 'both')
            and c['role']['stage'] in (None, 'EQ') and not _T1.search(c['name'])
            and not c['role']['combined'] and not c['role']['inverted']]
    # the sub ALONE: "Sub Midbass Both" also reads as a sub by name, and its midbass would be
    # reported as sub leakage
    if full:                                    # the sub of the session the system capture is from
        subs.sort(key=lambda c: _setting(c, sittings)[:2] != _setting(full[0], sittings)[:2])
    subs.sort(key=lambda c: (bool(_OTHER_DRIVER.search(c['name'])), c['role']['side'] is not None))
    sub_solo = subs[0] if subs and not _OTHER_DRIVER.search(subs[0]['name']) else None
    if sub_solo and full and any(r['command'].startswith('pipeline.py propose ') for r in run):
        tune_subs = [c for c in chans or [] if c.get('inferred_role') == 'sub']
        tune_sub = tune_subs[0] if tune_subs else {}
        # only the sub played in this capture: an unused output with no crossover must not count
        only = ' --channels ' + ' '.join(str(c['index']) for c in tune_subs) if tune_subs else ''
        low, high = max(25.0, tune_sub.get('hp_hz') or 25.0), tune_sub.get('lp_hz') or 80.0
        if high > 1.4 * low:
            add('propose --measurement %s --target %s --capture mmm --fit-band %.0f %.0f%s'
                % (p(sub_solo), target_arg, low, high,
                   rate_opt + (' --slots-from %s%s' % (_q(afpx_path), only) if afpx_path else '')),
                'EQ for the sub on its own: the full-system propose starts at 60 Hz, so a boom below that shows '
                'only here. Where refine moves an old filter for the same peak, use one of the two')
    bass_sweeps = [c for c in sweeps if c['role']['driver'] in ('sub', 'midbass')]
    bass_irs = [p(c) for c in bass_sweeps if _has_impulse(c)]
    for path in impulses:
        role = capture_audit.role_from_name(os.path.splitext(os.path.basename(path))[0])
        if role['driver'] in ('sub', 'midbass'):
            bass_irs.append(_q(path))
        else:
            info.append('%s is an impulse response of no named bass driver, so no listed command reads it. '
                        'For bass decay, run finish --ir with it' % _q(path))
    if bass_sweeps and not bass_irs:
        info.append('No --ir for finish: a text export of a sweep is a frequency response and holds '
                    'no impulse. For the bass decay, pass the saved .mdat session to `next`, or export the '
                    'impulse response of %s from REW as a WAV into this folder'
                    % ', '.join(c['name'] for c in bass_sweeps[:4]))
    parts = []
    if full:
        parts.append('--system %s' % p(full[0]))
    if lefts and rights:
        parts.append('--left %s --right %s' % (' '.join(p(c) for c in lefts), ' '.join(p(c) for c in rights)))
    if not sub_solo and not full:               # sweeps only: the head-centre one of the sub alone
        sub_solo = next((c for c in sorted(bass_sweeps, key=lambda c: not _head_centre(c))
                         if c['role']['driver'] == 'sub' and c['role']['side'] in (None, 'both')
                         and not c['role']['combined'] and not c['role']['inverted'] and not _at_ear(c)
                         and not _OTHER_DRIVER.search(c['name'])), None)
    if sub_solo:
        parts.append('--sub %s' % p(sub_solo))
    if bass_irs:
        parts.append('--ir %s' % ' '.join(bass_irs[:4]))
    if afpx_path:
        parts.append('--afpx %s' % _q(afpx_path))
    if sheets:
        parts.append('--heard %s' % _q(sheets[-1]))
    if full or (lefts and rights) or sub_solo or bass_irs or sheets:   # a tune alone gives it nothing to read
        floor_part = (' --floor ' + ' '.join(p(c) for c in solos)) if solos else ''
        add('finish %s%s' % (' '.join(parts), floor_part),
            'after the curve: residual low-Q peaks, each instrument band imaging in one place, '
            'height overlaps, the sub and bass decay' +
            ('; and each lost point on the listening sheet against them' if sheets else ''))
    # Normal/Inverted pairs, a volume-up pass and mono sums: only umik-audit reads these
    folders = sorted({os.path.dirname(c['path']) for c in rta if c['path'].lower().endswith('.txt')})
    umik = set()
    for folder in folders:
        checks = zero_loopback.available_checks(folder or '.')
        if checks:
            reads = _umik_reads(folder or '.', afpx_path)
            umik |= {id(c) for c in caps if os.path.dirname(c['path']) == folder
                     and os.path.basename(c['path']) in reads}
            add('umik-audit --dir %s%s --target %s%s' % (
                _q(folder or '.'), (' --afpx %s' % _q(afpx_path)) if afpx_path else '',
                target_arg, " --dsp-rate <confirmed rate>"),
                'from the normal/inverted, louder or mono captures: %s. Read solo_levels and '
                'captures.not_used in its report first%s'
                % (', '.join(checks), '' if afpx_path else '; pass --afpx for the EQ and left/right parts'))
    if not triple_rows:
        missing.append('a cancel-check set (left, right, both): summation coherence and boost evidence')
    if not ambient and not solos:
        missing.append('a moving ambient capture or band-limited solos: the noise floor')
    if dsp_rate:
        for row in run:
            row['command'] = row['command'].replace('<confirmed rate>', '%g' % dsp_rate)
    if rows and folders and any(r['command'].startswith('pipeline.py umik-audit') for r in run):
        info.append('umik-audit reads its whole folder by file name: its captures.not_used says which '
                    'captures it did not read')
    return {'audit': {'table': report['table'],
                      'problems': [f['text'] for f in report['set']['flags'] if f['level'] == 'problem'] +
                                  ['%s: %s' % (r['name'], ', '.join(problems[r['file']]))
                                   for r in rows if problems[r['file']]]},
            'run': run, 'unused': _unused(caps, run, p, blocked, {id(c) for t in bad_triples for c in triple_caps[id(t)]}, umik),
            'order': list(ORDER), 'info': info, 'blocked': blocked,
            'missing': missing + (['run `pipeline.py capture-plan` for a capture list that unlocks the '
                                   'rest'] if missing else []),
            'notes': ['commands are suggestions from the file names and headers: confirm the drivers, '
                      'channels and seat with the user first',
                      'nothing is written by any of them except voice-variants/ab-make with their '
                      'confirmation flags and plan/apply']}


def next_cmd(args):
    return next_steps(args.captures, args.afpx, args.target, getattr(args, 'dsp_rate', None))
