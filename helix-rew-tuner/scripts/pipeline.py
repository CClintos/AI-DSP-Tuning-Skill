# pipeline.py -- one deterministic entry point for the analysis layer.
#
# Every session up to now hand-wrote bespoke `python -c` snippets to load
# exports, resample, compute deviation, and run the audits. It worked, but
# it was re-derived slightly differently every time (different thresholds,
# different region-finding logic, easy to skip a check by accident without
# noticing) and each invocation cost tokens the same handful of numbers
# doesn't need to repay every session.
#
# `analyze` is reporting-only. `plan` creates a reviewable JSON draft, while
# `apply` is the explicit, fail-closed write boundary for a confirmed plan.
# Judgment (what to actually DO about a flagged region) still lives in
# methodology.md and the conversation; this module keeps both the analysis
# numbers and approved writes deterministic by delegating to the independently
# tested tunelib.py/measure.py/afpx.py functions.
#
# python pipeline.py analyze --measurement <export.txt> --target <target.txt|default> [options]
# python pipeline.py plan --source <input.afpx> --output <new.afpx> --out <plan.json>
# python pipeline.py apply --plan <plan.json>
# python pipeline.py propose --measurement <export.txt> | --positions A B C ... --target <file|default>
# python pipeline.py refine --afpx <tune.afpx> --channels N [N...] --dsp-rate HZ --measurement|--positions ... --target ...
# python pipeline.py ab-make --a <A.afpx> --b <B.afpx> --loudness-db X --out-dir <dir> [--confirm-trim]
# python pipeline.py ab-result --key <dir>/.ab_key.json --choices X Y Y X ...
# python pipeline.py mmm-compare --captures now=a.txt d05=b.txt ... --band LO HI [--repeat now2.txt]
# python pipeline.py lr-match --left L.txt --right R.txt [--band 300 6000]
# python pipeline.py verify --report refine.json --before B1 B2 --after A1 A2 --dsp-rate HZ
# python pipeline.py voice-variants --afpx T --out-dir D --bass-channels .. --bass-db -1 1 [--confirm]
# python pipeline.py emma-volume --normal judge.txt --loud judge_plus6.txt
# python pipeline.py noise-check --off system_off.txt --on zero_bit.txt
# python pipeline.py capture-audit --captures session.mdat [more files ...]
# python pipeline.py coherence --a L.txt --b R.txt --together BOTH.txt [--floor solos...]
# python pipeline.py mmm-align --a SUB --b MIDBASS --together BOTH --together-delayed BOTH_T1 --tau1-ms 3 --band 50 130
# python pipeline.py stability --average AVG.txt --peak PEAK.txt
# python pipeline.py xo-check --raw RAW --xo XO [--eq EQ] --afpx T --channel N --dsp-rate HZ
# python pipeline.py listening-level --capture SYSTEM.txt [--volume-offset-db X]
# python pipeline.py road-noise --noise ROAD.txt --music SYSTEM.txt
# python pipeline.py prefs --log ab_log.json [--base current.afpx]
# python pipeline.py frames --wav pass.wav [--cal mic.txt] --out-dir D
# python pipeline.py test-signal --kind multitone-empty --out sig.wav
# python pipeline.py signal-analyze --wav recording.wav --spec sig.wav.json
#   any capture path may be a REW .mdat measurement: "session.mdat::LF Mid XO"
#   or "session.mdat::#3"
#   analyze/propose/refine also take: --capture mmm (each --positions file is a
#   repeat MMM run, not a seat), --ambient noise.txt, --cancel-check A B BOTH,
#   --accept-tilt
# python pipeline.py session check --tune <file>  |  session save --tune <file> --answers <json>
#   --measurement FILE           REW text export (system sum or primary trace)
#   --positions FILE [FILE...]   2+ position sweeps -> spatial_consistency
#                                 (first one doubles as --measurement if that
#                                 flag is omitted)
#   --target FILE | default      target curve, or the skill's default in-car curve
#   --voice tilt=X bass=Y presence=Z air=W   voice_target knobs applied to target
#   --solo-a FILE --solo-b FILE --together FILE [--pair-band LO HI]
#                                 one interference_audit pass (+ crossover_confidence
#                                 if solo files carry phase and --pair-band is given)
#   --gate-ms N                   only if you KNOW the capture was time-gated --
#                                 REW's text export doesn't carry this, so it's
#                                 never inferred. Bins below the gate's trust
#                                 floor are dropped from analysis AND from
#                                 propose's fit band (both commands take it)
#   --afpx FILE                   read-only context (model, channel map) in the
#                                 report -- never written to
#   --dev-flag-db N (default 2.0) deviation-region flagging threshold
#   --out FILE                    write JSON here instead of stdout
import argparse
import hashlib
import json
import math
import os
import random
import shutil
import sys
import tempfile

import numpy as np

import afpx
import measure
import tunelib
import judging
import audible
import loudness
import capture_audit

ASSETS_DEFAULT_TARGET = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'assets', 'default_incar_target.txt')


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def slot_state(slot):
    """What a filter slot holds now, for an edit's 'expect' field."""
    return {'T': slot['type_code'], 'F': slot['F'], 'Q': slot['Q'], 'G': slot['G']}


def _slot_text(state):
    if state['T'] == '1':
        return 'a free slot'
    name = afpx.TYPE.get(state['T'], 'type %s' % state['T'])
    return '%s %s' % (name, ' '.join('%s %g' % (k, state[k]) for k in ('F', 'Q', 'G')
                                     if state.get(k) is not None))


def _check_expect(edit_id, channel, slot, expect, found):
    """Refuse an edit worked out on a tune whose slot held something else."""
    if (not isinstance(expect, dict) or set(expect) != {'T', 'F', 'Q', 'G'}
            or not isinstance(expect['T'], str)
            or any(v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))
                                      or not math.isfinite(v))
                   for v in (expect['F'], expect['Q'], expect['G']))):
        raise ValueError('%s: expect must hold T (string), F, Q and G as the report gave them'
                         % edit_id)
    same = expect['T'] == found['T']
    if same and found['T'] != '1':              # a free slot's stored numbers do nothing
        for key, tol in (('F', 0.011), ('Q', 0.0011), ('G', 0.0011)):
            a, b = expect[key], found[key]
            same = same and (a is None) == (b is None) and (a is None or abs(a - b) <= tol)
    if not same:
        raise ValueError('%s: ch%d slot%d now holds %s, but this edit was worked out when it held '
                         '%s. The tune has changed since the proposal. Run the proposal again on '
                         'this file.' % (edit_id, channel, slot, _slot_text(found),
                                         _slot_text(expect)))


def validate_plan(plan, source_path, source_bytes=None):
    """Validate and normalize an AFPX tune plan without writing files."""
    if not isinstance(plan, dict):
        raise ValueError('plan must be a JSON object')
    required = {'version', 'source_path', 'source_sha256', 'format',
                'output_path', 'edits', 'confirmations'}
    missing = required - set(plan)
    extra = set(plan) - required
    if missing:
        raise ValueError('plan is missing required field(s): %s' % sorted(missing))
    if extra:
        raise ValueError('plan has unknown field(s): %s' % sorted(extra))
    if type(plan['version']) is not int or plan['version'] != 1:
        raise ValueError('unsupported plan version %r (expected 1)' % plan['version'])
    if plan['format'] != 'afpx':
        raise ValueError('unsupported format %r (only afpx is writable)' % plan['format'])
    if not isinstance(plan['source_path'], str) or not plan['source_path']:
        raise ValueError('source_path must be a non-empty string')
    if not isinstance(plan['output_path'], str) or not plan['output_path']:
        raise ValueError('output_path must be a non-empty string')
    if not isinstance(plan['edits'], list) or not plan['edits']:
        raise ValueError('edits must be a non-empty list')
    if not isinstance(plan['confirmations'], dict):
        raise ValueError('confirmations must be an object keyed by edit id')

    source_path = os.path.abspath(os.fspath(source_path))
    plan_source = os.path.abspath(plan['source_path'])
    if os.path.normcase(os.path.realpath(plan_source)) != os.path.normcase(
            os.path.realpath(source_path)):
        raise ValueError('plan source_path does not match supplied source path')
    if not os.path.isfile(source_path):
        raise ValueError('source_path is not a file: %s' % source_path)
    if os.path.splitext(source_path)[1].lower() != '.afpx':
        raise ValueError('format afpx requires a .afpx source_path')

    supplied_hash = plan['source_sha256']
    if (not isinstance(supplied_hash, str) or len(supplied_hash) != 64 or
            any(ch not in '0123456789abcdefABCDEF' for ch in supplied_hash)):
        raise ValueError('source_sha256 must be 64 hexadecimal characters')
    if source_bytes is None:
        with open(source_path, 'rb') as fh:
            source_bytes = fh.read()
    else:
        source_bytes = bytes(source_bytes)
    actual_hash = _sha256_bytes(source_bytes)
    if supplied_hash.lower() != actual_hash:
        raise ValueError('source_sha256 does not match source file: the tune has changed since this '
                         'plan was made. Make a new plan from the current file')

    output_path = os.path.abspath(plan['output_path'])
    if os.path.splitext(output_path)[1].lower() != '.afpx':
        raise ValueError('format afpx requires a .afpx output_path')
    if os.path.normcase(os.path.realpath(output_path)) == os.path.normcase(
            os.path.realpath(source_path)):
        raise ValueError('output_path must be different from source path')
    if os.path.exists(output_path):
        raise ValueError('output_path already exists; refusing to overwrite: %s' % output_path)

    source_xml = afpx.decode_bytes(source_bytes, source_path)
    confirmations = plan['confirmations']
    normalized_edits = []
    edit_ids = set()
    target_keys = set()
    phase_edit_ids = set()
    eq_edit_ids = set()
    working_xml = source_xml

    def integer_field(edit, key):
        value = edit.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError('%s: %s must be an integer' % (edit.get('id'), key))
        return value

    def numeric_field(edit, key):
        value = edit.get(key)
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                not math.isfinite(value)):
            raise ValueError('%s: %s must be a finite JSON number' %
                             (edit.get('id'), key))
        return float(value)

    for raw_edit in plan['edits']:
        if not isinstance(raw_edit, dict):
            raise ValueError('every edit must be an object')
        edit_id = raw_edit.get('id')
        if not isinstance(edit_id, str) or not edit_id:
            raise ValueError('every edit requires a non-empty string id')
        if edit_id in edit_ids:
            raise ValueError('duplicate edit id: %s' % edit_id)
        edit_ids.add(edit_id)
        kind = raw_edit.get('kind')
        if kind not in {'filter_slot', 'crossover_freq', 'delay_samples',
                        'output_trim', 'phase_rotation'}:
            raise ValueError('%s: unsupported edit kind %r; polarity and crossover '
                             'slope/type/bypass writes are not supported' % (edit_id, kind))

        allowed = {
            'filter_slot': {'id', 'kind', 'channel', 'slot', 'F', 'Q', 'G', 'type_code',
                            'replace_graphic_band', 'expect'},
            'crossover_freq': {'id', 'kind', 'channel', 'slot', 'F', 'driver_fs_hz'},
            'delay_samples': {'id', 'kind', 'channel', 'samples'},
            'output_trim': {'id', 'kind', 'channel', 'trim_db'},
            'phase_rotation': {'id', 'kind', 'channel', 'degrees'},
        }[kind]
        unknown = set(raw_edit) - allowed
        if unknown:
            raise ValueError('%s: unknown field(s): %s' % (edit_id, sorted(unknown)))

        channel = integer_field(raw_edit, 'channel')
        normalized_edit = {'id': edit_id, 'kind': kind, 'channel': channel}
        if kind == 'filter_slot':
            slot = integer_field(raw_edit, 'slot')
            if not any(key in raw_edit for key in ('F', 'Q', 'G', 'type_code')):
                raise ValueError('%s: filter_slot edit has nothing to change' % edit_id)
            key = ('slot_target', channel, slot)
            if key in target_keys:
                raise ValueError('%s: duplicate filter target ch%d slot%d' %
                                 (edit_id, channel, slot))
            target_keys.add(key)
            try:
                old_tag = afpx.filters(afpx.channel_blocks(working_xml)[channel])[slot]
            except (IndexError, TypeError):
                raise ValueError('%s: channel or slot is out of range' % edit_id)
            old_attrs = afpx.attrs(old_tag)
            old_type = old_attrs.get('T')
            if ('type_code' in raw_edit and
                    (not isinstance(raw_edit['type_code'], str) or
                     not raw_edit['type_code'])):
                raise ValueError('%s: type_code must be a non-empty string' % edit_id)
            target_type = str(raw_edit.get('type_code', old_type))
            if target_type in afpx.CROSSOVER_TYPES:
                raise ValueError('%s: crossover edit requested; refusing' % edit_id)
            if target_type not in {'1', '17', '3', '4', '19', '20'}:
                raise ValueError('%s: unsupported filter type_code %r' %
                                 (edit_id, target_type))
            if target_type == '3' and old_attrs.get('dF') != '25':
                raise ValueError('%s: low shelf requires the dF 25 end slot' % edit_id)
            if target_type == '4' and old_attrs.get('dF') != '20000':
                raise ValueError('%s: high shelf requires the dF 20000 end slot' % edit_id)
            graphic = afpx.holds_graphic_gain(old_attrs)
            if type(raw_edit.get('replace_graphic_band', False)) is not bool:
                raise ValueError('%s: replace_graphic_band must be true or false' % edit_id)
            if graphic and 'type_code' in raw_edit:
                if raw_edit.get('replace_graphic_band') is not True:
                    raise ValueError(
                        '%s: ch%d slot %d holds a graphic-EQ band (%s Hz, %s dB), not a free slot. '
                        'Check it in PC-Tool. To overwrite or clear it, add '
                        '"replace_graphic_band": true to this edit'
                        % (edit_id, channel, slot, old_attrs.get('F'), old_attrs.get('G')))
                normalized_edit['replace_graphic_band'] = True
            if 'expect' in raw_edit:
                _check_expect(edit_id, channel, slot, raw_edit['expect'],
                              slot_state(afpx.channel_summary(
                                  afpx.channel_blocks(working_xml)[channel])['slots'][slot]))
                normalized_edit['expect'] = dict(raw_edit['expect'])
            kwargs = {}
            for field in ('F', 'Q', 'G'):
                if field in raw_edit:
                    kwargs[field] = numeric_field(raw_edit, field)
                    normalized_edit[field] = kwargs[field]
            if 'type_code' in raw_edit:
                kwargs['type_code'] = target_type
                normalized_edit['type_code'] = target_type
                if target_type == '1':  # a freed slot never keeps its old gain
                    kwargs.setdefault('G', 0.0)
                    normalized_edit['G'] = kwargs['G']
            candidate_xml = afpx.write_filter_slot(
                working_xml, channel, slot, **kwargs)
            if candidate_xml == working_xml:
                raise ValueError('%s is a no-op; requested slot values already match'
                                 % edit_id)
            working_xml = candidate_xml
            normalized_edit['slot'] = slot
            domain_types = {old_type, target_type}
            if domain_types & {'19', '20'}:
                phase_edit_ids.add(edit_id)
            if domain_types & {'3', '4', '17'} or graphic:
                eq_edit_ids.add(edit_id)
        elif kind == 'crossover_freq':
            slot = integer_field(raw_edit, 'slot')
            if 'F' not in raw_edit:
                raise ValueError('%s: crossover_freq edit requires F' % edit_id)
            freq_hz = numeric_field(raw_edit, 'F')
            driver_fs = (numeric_field(raw_edit, 'driver_fs_hz')
                         if 'driver_fs_hz' in raw_edit else None)
            key = ('slot_target', channel, slot)
            if key in target_keys:
                raise ValueError('%s: duplicate filter target ch%d slot%d' %
                                 (edit_id, channel, slot))
            target_keys.add(key)
            try:
                old_tag = afpx.filters(afpx.channel_blocks(working_xml)[channel])[slot]
            except (IndexError, TypeError):
                raise ValueError('%s: channel or slot is out of range' % edit_id)
            old_attrs = afpx.attrs(old_tag)
            try:
                old_f = float(old_attrs.get('F'))
            except (TypeError, ValueError):
                old_f = None
            candidate_xml = afpx.write_crossover_freq(
                working_xml, channel, slot, freq_hz, driver_fs_hz=driver_fs)
            if old_f is not None and abs(freq_hz - old_f) < 1e-6:
                raise ValueError('%s is a no-op; requested crossover F already matches'
                                 % edit_id)
            if candidate_xml == working_xml:
                raise ValueError('%s is a no-op; requested crossover F already matches'
                                 % edit_id)
            working_xml = candidate_xml
            normalized_edit['slot'] = slot
            normalized_edit['F'] = freq_hz
            if driver_fs is not None:
                normalized_edit['driver_fs_hz'] = driver_fs
            eq_edit_ids.add(edit_id)
        elif kind == 'delay_samples':
            samples = integer_field(raw_edit, 'samples')
            key = (kind, channel)
            if key in target_keys:
                raise ValueError('%s: duplicate delay target ch%d' % (edit_id, channel))
            target_keys.add(key)
            delay_tags = afpx.delay_tags(working_xml)
            if 0 <= channel < len(delay_tags):
                existing = afpx.attrs(delay_tags[channel]).get('T')
                try:
                    existing_samples = int(existing, 10)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        '%s: existing delay T=%r must be an integer'
                        % (edit_id, existing)
                    ) from exc
                if existing_samples == samples:
                    raise ValueError('%s is a no-op; requested delay already matches'
                                     % edit_id)
            candidate_xml = afpx.write_delay_samples(working_xml, channel, samples)
            if candidate_xml == working_xml:
                raise ValueError('%s is a no-op; requested delay already matches'
                                 % edit_id)
            working_xml = candidate_xml
            normalized_edit['samples'] = samples
            phase_edit_ids.add(edit_id)
        elif kind == 'phase_rotation':
            if 'degrees' not in raw_edit:
                raise ValueError('%s: degrees is required' % edit_id)
            degrees = numeric_field(raw_edit, 'degrees')
            key = (kind, channel)
            if key in target_keys:
                raise ValueError('%s: duplicate phase target ch%d' % (edit_id, channel))
            target_keys.add(key)
            tags = afpx.delay_tags(working_xml)
            if not 0 <= channel < len(tags):
                raise ValueError('%s: channel is out of range' % edit_id)
            try:
                current = float(afpx.attrs(tags[channel]).get('P'))
            except (TypeError, ValueError):
                raise ValueError('%s: channel has no readable P= phase attribute' % edit_id)
            if abs(current - degrees) < 1e-9:
                raise ValueError('%s is a no-op; requested phase already matches' % edit_id)
            working_xml = afpx.write_phase_rotation(working_xml, channel, degrees)
            normalized_edit['degrees'] = degrees
            phase_edit_ids.add(edit_id)
        else:
            if 'trim_db' not in raw_edit:
                raise ValueError('%s: trim_db is required' % edit_id)
            trim_db = numeric_field(raw_edit, 'trim_db')
            key = (kind, channel)
            if key in target_keys:
                raise ValueError('%s: duplicate output trim target ch%d' % (edit_id, channel))
            target_keys.add(key)
            if trim_db == 0.0:
                raise ValueError('%s is a no-op; zero dB output trim changes nothing'
                                 % edit_id)
            candidate_xml = afpx.write_output_trim(working_xml, {channel: trim_db})
            if candidate_xml == working_xml:
                raise ValueError('%s is a no-op; requested output trim changes nothing'
                                 % edit_id)
            working_xml = candidate_xml
            normalized_edit['trim_db'] = trim_db
        if confirmations.get(edit_id) is not True:
            raise ValueError('%s requires explicit per-change confirmation' % edit_id)
        normalized_edits.append(normalized_edit)

    unknown_confirmations = set(confirmations) - edit_ids
    if unknown_confirmations:
        raise ValueError('confirmations reference unknown edit id(s): %s' %
                         sorted(unknown_confirmations))
    if any(type(value) is not bool for value in confirmations.values()):
        raise ValueError('confirmation values must be JSON booleans')
    if phase_edit_ids and eq_edit_ids:
        raise ValueError(
            'phase-domain and EQ-domain edits (including delay and filter edits '
            'on the same channel) cannot share one plan; apply the '
            'phase change, remeasure, then create a fresh EQ plan (phase=%s, EQ=%s)'
            % (sorted(phase_edit_ids), sorted(eq_edit_ids)))
    xover_slots = {(edit['channel'], edit['slot']) for edit in normalized_edits
                   if edit['kind'] == 'crossover_freq'}
    warnings = (afpx.check_crossover_corners(
        source_xml, working_xml, xover_slots,
        eq_in_plan=any(edit['kind'] == 'filter_slot' for edit in normalized_edits),
        driver_fs={(edit['channel'], edit['slot']): edit.get('driver_fs_hz') for edit in normalized_edits
                   if edit['kind'] == 'crossover_freq'})
        if xover_slots else [])

    return {
        'version': 1,
        'source_path': source_path,
        'source_sha256': actual_hash,
        'format': 'afpx',
        'output_path': output_path,
        'edits': normalized_edits,
        'confirmations': dict(confirmations),
        'warnings': warnings,
    }


def _slot_expect(edit):
    expect = {}
    if 'F' in edit:
        expect['F'] = '%.2f' % edit['F']
    if 'Q' in edit:
        expect['Q'] = '%g' % edit['Q']
    if 'G' in edit:
        expect['G'] = '%g' % edit['G']
    if 'type_code' in edit:
        expect['T'] = edit['type_code']
    return expect


def _apply_edits(source_xml, edits):
    working_xml = source_xml
    results = []
    for edit in edits:
        before = working_xml
        if edit['kind'] == 'filter_slot':
            kwargs = {key: edit[key] for key in ('F', 'Q', 'G', 'type_code')
                      if key in edit}
            working_xml = afpx.write_filter_slot(
                before, edit['channel'], edit['slot'], **kwargs)
            result = afpx.verify_slot_write(
                before, working_xml, edit['channel'], edit['slot'], _slot_expect(edit))
        elif edit['kind'] == 'crossover_freq':
            working_xml = afpx.write_crossover_freq(
                before, edit['channel'], edit['slot'], edit['F'],
                driver_fs_hz=edit.get('driver_fs_hz'))
            result = afpx.verify_crossover_freq_write(
                before, working_xml, edit['channel'], edit['slot'], edit['F'])
        elif edit['kind'] == 'delay_samples':
            working_xml = afpx.write_delay_samples(
                before, edit['channel'], edit['samples'])
            result = afpx.verify_delay_write(
                before, working_xml, edit['channel'], edit['samples'])
        elif edit['kind'] == 'phase_rotation':
            working_xml = afpx.write_phase_rotation(
                before, edit['channel'], edit['degrees'])
            result = afpx.verify_phase_write(
                before, working_xml, edit['channel'], edit['degrees'])
        elif edit['kind'] == 'output_trim':
            trims = {edit['channel']: edit['trim_db']}
            working_xml = afpx.write_output_trim(before, trims)
            result = afpx.verify_output_trim_write(before, working_xml, trims)
        else:
            raise ValueError('application is not implemented for edit kind %r' % edit['kind'])
        if not result['pass']:
            raise ValueError('%s verification failed: %s' %
                             (edit['id'], '; '.join(result['errors'])))
        results.append({'id': edit['id'], 'kind': edit['kind'], 'result': result})
    return working_xml, results


def _edit_changes(source_xml, result_xml, edits):
    """Before and after values of every edit, and a warning per filter replaced."""
    before, after = afpx.channels(source_xml), afpx.channels(result_xml)
    levels = afpx.read_output_levels(source_xml), afpx.read_output_levels(result_xml)
    rows, warnings = [], []
    for edit in edits:
        c = edit['channel']
        row = {'id': edit['id'], 'kind': edit['kind'], 'channel': c}
        if edit['kind'] in ('filter_slot', 'crossover_freq'):
            old = before[c]['slots'][edit['slot']]
            row.update(slot=edit['slot'], before=slot_state(old),
                       after=slot_state(after[c]['slots'][edit['slot']]))
            # type_code is how a NEW filter is written; a planned change of one omits it,
            # and type_code 1 is a removal the user asked for
            if (edit.get('type_code', '1') != '1' and old['active']
                    and (old['G'] or old['type_code'] in ('19', '20'))):
                row['replaces_active_filter'] = True
                warnings.append('%s replaces an active filter: ch%d slot%d held %s. Check that you '
                                'meant to remove it.' % (edit['id'], c, edit['slot'],
                                                         _slot_text(row['before'])))
        elif edit['kind'] == 'output_trim':
            row.update(before={'level_db': round(levels[0][c]['db'], 3)},
                       after={'level_db': round(levels[1][c]['db'], 3)})
        else:
            key = 'delay_samples' if edit['kind'] == 'delay_samples' else 'phase_deg'
            row.update(before={key: before[c].get(key)}, after={key: after[c].get(key)})
        rows.append(row)
    return rows, warnings


# One legal boost is at most +6 dB (tunelib.validate_peq_band), so a channel whose EQ
# plus output level peaks above +6 dBFS can only get there with stacked boosts.
REVIEW_PEAK_LIMIT_DBFS = 6.0
REVIEW_BELOW_HP_BOOST_DB = 3.0   # twice the power into the range a high-pass keeps out
REVIEW_DELAY_LIMIT_MS = 30.0     # about 10 m of path: longer than any car
REVIEW_RATES_HZ = (48000.0, 96000.0)


def _slot_bands(slot):
    """(peaking bands, shelves) this slot contributes to the channel's EQ."""
    if slot['type_code'] not in ('3', '4', '17') or not slot['G'] or slot['bypassed']:
        return [], []
    band = (slot['F'], slot['Q'], slot['G'])
    if slot['type_code'] == '17':
        return [band], []
    return [], [('low' if slot['type_code'] == '3' else 'high',) + band]


def _slots_db(freqs, slots, fs):
    peqs, shelves = [], []
    for slot in slots:
        p, s = _slot_bands(slot)
        peqs += p
        shelves += s
    total = tunelib.cascade_db(freqs, peqs, fs=fs)
    for kind, F, Q, G in shelves:
        shelf = tunelib.low_shelf_db if kind == 'low' else tunelib.high_shelf_db
        total = total + shelf(freqs, F, Q, G, fs=fs)
    return total


def plan_review(source_xml, result_xml, source_path, fs=None):
    """Last look at the whole tune before a file is written.

    Raises ValueError for what is clearly unsafe: stacked boosts, a boost into
    a zone recorded as off limits for this car, an impossible delay. The rest
    is returned under 'warnings'. Only what this edit changes is judged."""
    fs = float(fs or tunelib.FS)
    before, after = afpx.channels(source_xml), afpx.channels(result_xml)
    levels = afpx.read_output_levels(source_xml), afpx.read_output_levels(result_xml)
    grid = measure.common_grid(20.0, 20000.0, 96)
    warnings, peaks, delays = [], [], []
    guards = load_guards(source_path, warnings)

    for c, (old, new) in enumerate(zip(before, after)):
        moved = [(a, b) for a, b in zip(old['slots'], new['slots']) if a != b]
        old_level, new_level = (lv.get(c, {}).get('db') for lv in levels)
        if moved or old_level != new_level:
            # include every filter centre, so a narrow band is not missed between grid points
            f = np.unique(np.concatenate([grid, [s['F'] for s in old['slots'] + new['slots']
                                                 if s['F'] and 20.0 <= s['F'] <= 20000.0]]))
            old_db, new_db = _slots_db(f, old['slots'], fs), _slots_db(f, new['slots'], fs)
            # from just below the high-pass, where _review_below_high_pass stops looking
            sel = (f >= 0.8 * (new['hp_hz'] or 25.0)) & (f <= (new['lp_hz'] or 20000.0))
            if not np.any(sel):
                sel[:] = True
            row = {'channel': c, 'eq_peak_db': round(float(np.max(new_db[sel])), 2),
                   'peak_hz': round(float(f[sel][np.argmax(new_db[sel])]), 1),
                   'output_level_db': None if new_level is None else round(new_level, 2)}
            peaks.append(row)
            if new_level is None:
                warnings.append('ch%d: output level not found, so headroom was not checked.' % c)
            elif math.isfinite(new_level):
                net = float(np.max(new_db[sel])) + new_level
                was = (float(np.max(old_db[sel])) + old_level
                       if old_level is not None and math.isfinite(old_level) else float('-inf'))
                row['net_peak_dbfs'] = round(net, 2)
                if net > was + 0.05:
                    if net > REVIEW_PEAK_LIMIT_DBFS + 0.05:
                        raise ValueError(
                            'ch%d: EQ plus output level would peak at %+.1f dBFS near %.0f Hz (it was '
                            '%+.1f). That will clip. Use fewer or smaller boosts, or add an output '
                            'trim to the plan.' % (c, net, row['peak_hz'], was))
                    if net > 0.05:
                        warnings.append(
                            'ch%d: EQ plus output level now peaks at %+.1f dBFS near %.0f Hz (it was '
                            '%+.1f). Loud music may clip there. Trim the channel by %.1f dB, or '
                            'check the input level leaves that much room.'
                            % (c, net, row['peak_hz'], was, net))
            graphic = [(b['F'], b['Q'], b['G']) for b in new['graphic_bands'] if not b['bypassed']]
            if graphic:
                # not proven to play, so never a refusal, but never left out silently either
                with_graphic = float(np.max((new_db + tunelib.cascade_db(f, graphic, fs=fs))[sel]))
                level = new_level if new_level is not None and math.isfinite(new_level) else None
                row['net_peak_with_graphic_eq_dbfs'] = (
                    None if level is None else round(with_graphic + level, 2))
                warnings.append(
                    'ch%d: the headroom figure leaves out %d graphic-EQ band%s with gain.%s Check the '
                    'EQ page in PC-Tool before loading this.'
                    % (c, len(graphic), '' if len(graphic) == 1 else 's',
                       '' if level is None else ' If they play, the peak is %+.1f dBFS.'
                       % (with_graphic + level)))
            if moved and new['hp_hz']:
                _review_below_high_pass(c, new['hp_hz'], f, old_db, new_db, warnings)
            if guards and moved:
                _review_guards(guards, c, moved, f, new_db - old_db, fs, warnings)

        old_t, new_t = old.get('delay_samples'), new.get('delay_samples')
        if old_t != new_t:
            samples = int(new_t)
            ms = {'%d' % r: round(samples / r * 1000.0, 3) for r in REVIEW_RATES_HZ}
            delays.append({'channel': c, 'samples': samples, 'ms_at_hz': ms})
            low, high = (samples / r * 1000.0 for r in REVIEW_RATES_HZ)
            if high > REVIEW_DELAY_LIMIT_MS:
                raise ValueError(
                    'ch%d: a delay of %d samples is %.1f ms at 96 kHz and %.1f ms at 48 kHz. No car '
                    'needs that. Check the unit: this field is samples, not ms or microseconds.'
                    % (c, samples, high, low))
            if low > REVIEW_DELAY_LIMIT_MS:
                warnings.append('ch%d: %d samples is %.1f ms at 96 kHz but %.1f ms at 48 kHz. Confirm '
                                'the DSP sample rate before loading this.' % (c, samples, high, low))

    _review_twin_subs(before, after, levels, grid, fs, warnings)
    return {'peaks': peaks, 'delays': delays,
            'guards': 'checked' if guards else 'none recorded for this tune file',
            'model_rate_hz': fs, 'warnings': warnings}


def _review_below_high_pass(channel, hp_hz, freqs, old_db, new_db, warnings):
    """Boosts well below the high-pass undo the driver's protection, and the
    in-band headroom check cannot see them. Only a boost this plan raises counts.
    A sub's rumble filter (corner up to 45 Hz) sits inside a bass shelf's reach, so
    there only the part above what the sub gets just over the corner counts."""
    sel = (freqs <= 0.8 * hp_hz) & (new_db > old_db + 0.05)
    if not np.any(sel):
        return
    k = int(np.argmax(np.where(sel, new_db, -np.inf)))
    shared = 0.0
    if hp_hz <= 45.0:
        above = (freqs >= hp_hz) & (freqs <= 1.5 * hp_hz)
        shared = max(0.0, float(np.min(new_db[above])))
    if new_db[k] - shared > REVIEW_PEAK_LIMIT_DBFS + 0.05:
        raise ValueError(
            'ch%d: stacked boosts add %+.1f dB at %.0f Hz (it was %+.1f), below the %.0f Hz '
            'high-pass that protects this driver. Take out or lower the boosts there.'
            % (channel, new_db[k], freqs[k], old_db[k], hp_hz))
    if new_db[k] - shared > REVIEW_BELOW_HP_BOOST_DB:
        warnings.append(
            'ch%d: the EQ now boosts %.0f Hz by %.1f dB, below the %.0f Hz high-pass. That works '
            'against the driver\'s protection. Leave it out unless you are sure.'
            % (channel, freqs[k], new_db[k], hp_hz))


def _review_guards(guards, channel, moved, freqs, rise, fs, warnings):
    """Refuse a slot change that lifts a no-boost zone, unless the rest of the
    plan cancels it; several small skirts that add up are warned about."""
    advice = (' This limit was recorded for this car. Leave it alone, or update the guards with '
              'session save if they no longer apply.')
    qmax = guards.get('max_boost_q')
    for a, b in moved:
        (old, _), (new, _) = _slot_bands(a), _slot_bands(b)
        why = guard_move_check({'max_boost_q': qmax}, [channel], freqs, fs)(
            old[0] if old else None, new[0] if new else None)
        if why:
            raise ValueError('ch%d slot%d: %s.%s' % (channel, b['slot_index'], why, advice))
    for z in guards.get('no_boost') or []:
        if z.get('channels') is not None and channel not in z['channels']:
            continue
        sel = (freqs >= z['lo_hz']) & (freqs <= z['hi_hz'])
        lift = float(np.max(rise[sel])) if np.any(sel) else 0.0
        if lift <= GUARD_TOLERANCE_DB:
            continue
        single = max(float(np.max((_slots_db(freqs, [b], fs) - _slots_db(freqs, [a], fs))[sel]))
                     for a, b in moved)
        text = 'ch%d: raises %.0f-%.0f Hz by %.2f dB: %s.' % (channel, z['lo_hz'], z['hi_hz'], lift,
                                                             z['reason'].rstrip('.'))
        # small skirts each passed the proposal's own check; together they may reach twice it
        if single > GUARD_TOLERANCE_DB or lift > 2 * GUARD_TOLERANCE_DB:
            raise ValueError(text + advice)
        warnings.append(text + ' Each edit is small, but together they add up.')


def _review_twin_subs(before, after, levels, grid, fs, warnings):
    """Warn when sub outputs that were identical no longer are."""
    def state(ch, level):
        return (sorted((s['type_code'], s['F'], s['Q'], s['G'], s['bypassed'])
                       for s in ch['slots'] if s['active']),
                level.get(ch['index'], {}).get('L'), ch.get('delay_samples'),
                ch.get('phase_deg'), ch['polarity'])
    subs = [c for c, ch in enumerate(before) if ch['inferred_role'] == 'sub']
    for i, a in enumerate(subs):
        for b in subs[i + 1:]:
            if (state(before[a], levels[0]) != state(before[b], levels[0])
                    or state(after[a], levels[1]) == state(after[b], levels[1])):
                continue
            gap = _slots_db(grid, after[a]['slots'], fs) - _slots_db(grid, after[b]['slots'], fs)
            sel = grid <= (before[a]['lp_hz'] or 120.0)
            k = int(np.argmax(np.abs(gap[sel])))
            detail = (' Their EQ now differs by %.1f dB at %.0f Hz.' % (abs(gap[sel][k]), grid[sel][k])
                      if abs(gap[sel][k]) >= 0.05 else '')
            warnings.append('ch%d and ch%d are sub outputs that were set the same. This plan makes them '
                            'different.%s If they drive the same sub or a matched pair, make the same '
                            'change on both.' % (a, b, detail))


def apply_plan(plan_path, dsp_rate=None):
    """Apply a validated plan to a new AFPX and return its verification manifest."""
    plan_path = os.path.abspath(os.fspath(plan_path))
    with open(plan_path, encoding='utf-8') as fh:
        plan = json.load(fh)
    plan_dir = os.path.dirname(plan_path)
    for key in ('source_path', 'output_path'):
        if isinstance(plan.get(key), str) and not os.path.isabs(plan[key]):
            plan[key] = os.path.join(plan_dir, plan[key])
    source_path = plan.get('source_path') if isinstance(plan, dict) else None
    if not isinstance(source_path, str) or not source_path:
        raise ValueError('source_path must be a non-empty string')
    if not os.path.isfile(source_path):
        raise ValueError('source_path is not a file: %s' % source_path)
    with open(source_path, 'rb') as fh:
        source_bytes = fh.read()
    normalized = validate_plan(plan, source_path, source_bytes=source_bytes)
    source_xml = afpx.decode_bytes(source_bytes, normalized['source_path'])
    intended_xml, _ = _apply_edits(source_xml, normalized['edits'])
    changes, warnings = _edit_changes(source_xml, intended_xml, normalized['edits'])
    review = plan_review(source_xml, intended_xml, normalized['source_path'], fs=dsp_rate)

    output_dir = os.path.dirname(normalized['output_path']) or os.curdir
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(prefix='.tune-plan-', suffix='.afpx', dir=output_dir)
        os.close(fd)
        afpx._encode_unchecked(intended_xml, temp_path)
        emitted_xml = afpx.decode(temp_path)
        replayed_xml, edit_results = _apply_edits(source_xml, normalized['edits'])
        if replayed_xml != emitted_xml:
            raise ValueError('encoded output did not decode to the verified edit result')
        xover_slots = {(edit['channel'], edit['slot']) for edit in normalized['edits']
                       if edit['kind'] == 'crossover_freq'}
        filter_count = sum(1 for edit in normalized['edits']
                           if edit['kind'] in ('filter_slot', 'crossover_freq'))
        allow_delay = any(edit['kind'] == 'delay_samples'
                          for edit in normalized['edits'])
        allow_phase = any(edit['kind'] == 'phase_rotation'
                          for edit in normalized['edits'])
        allow_trim = {edit['channel']: edit['trim_db'] for edit in normalized['edits']
                      if edit['kind'] == 'output_trim'}
        if xover_slots:
            lint = afpx.roundtrip_lint_crossover_freq(
                source_xml, emitted_xml, xover_slots, expect_changed=filter_count,
                allow_delay=allow_delay, allow_phase=allow_phase, allow_trim=allow_trim)
        else:
            lint = afpx.roundtrip_lint(
                source_xml, emitted_xml, expect_changed=filter_count,
                allow_delay=allow_delay, allow_phase=allow_phase, allow_trim=allow_trim)
        if not lint['pass']:
            raise ValueError('roundtrip_lint failed: %s' % '; '.join(lint['errors']))
        if _sha256_file(normalized['source_path']) != normalized['source_sha256']:
            raise ValueError('source file changed after plan validation; refusing output')
        if xover_slots:
            afpx.write_with_verified_crossovers(
                normalized['source_path'], emitted_xml, normalized['output_path'],
                xover_slots)
        else:
            afpx.write_preserving_crossovers(
                normalized['source_path'], emitted_xml, normalized['output_path'])
    finally:
        if temp_path is not None and os.path.exists(temp_path):
            os.unlink(temp_path)

    return {
        'plan_version': normalized['version'],
        'format': normalized['format'],
        'source_path': normalized['source_path'],
        'output_path': normalized['output_path'],
        'source_sha256': normalized['source_sha256'],
        'output_sha256': _sha256_file(normalized['output_path']),
        'normalized_edits': normalized['edits'],
        'changes': changes,
        'warnings': list(normalized.get('warnings', [])) + warnings + review.pop('warnings'),
        'review': review,
        'verification': {'edits': edit_results, 'roundtrip_lint': lint},
        'predicted_not_measured': True,
    }


def create_plan(source_path, output_path):
    """Create an empty version-1 AFPX plan for review and editing."""
    source_path = os.path.abspath(os.fspath(source_path))
    output_path = os.path.abspath(os.fspath(output_path))
    if not os.path.isfile(source_path):
        raise ValueError('source is not a file: %s' % source_path)
    if os.path.splitext(source_path)[1].lower() != '.afpx':
        raise ValueError('plan currently supports .afpx sources only')
    if os.path.splitext(output_path)[1].lower() != '.afpx':
        raise ValueError('output must use the .afpx extension')
    if os.path.normcase(os.path.realpath(source_path)) == os.path.normcase(
            os.path.realpath(output_path)):
        raise ValueError('output must be different from source')
    return {
        'version': 1,
        'source_path': source_path,
        'source_sha256': _sha256_file(source_path),
        'format': 'afpx',
        'output_path': output_path,
        'edits': [],
        'confirmations': {},
    }


# ------------------------------------------------------------ intake session sidecar
# core_workflow.md step 1: a small record of confirmed intake answers kept next
# to the tune as <tune>.tuner_session.json, bound to the tune's SHA-256 so a
# PC-Tool edit between sessions is detected instead of trusted.
SESSION_FIELDS = ('dsp_model', 'sample_rate_hz', 'channel_map', 'listening_seat',
                  'drive_side', 'rear_channel_routing', 'target_curve_path', 'voicing',
                  'guards')
# Answers read or inferred from the tune file's own bytes; stale once it changes.
SESSION_FILE_DERIVED = ('dsp_model', 'sample_rate_hz', 'channel_map')


def session_path(tune_path):
    return os.fspath(tune_path) + '.tuner_session.json'


def session_check(tune_path):
    """Report the sidecar for `tune_path`: absent, hash-matching, or stale."""
    tune_path = os.fspath(tune_path)
    if not os.path.isfile(tune_path):
        raise ValueError('tune file not found: %s' % tune_path)
    path = session_path(tune_path)
    current = _sha256_file(tune_path)
    report = {'session_path': path, 'exists': os.path.isfile(path),
              'current_sha256': current, 'hash_matches': None,
              'answers': None, 'stale_fields': []}
    if not report['exists']:
        folder, tail = os.path.dirname(tune_path) or '.', session_path('')
        others = sorted(n[:-len(tail)] for n in os.listdir(folder) if n.endswith(tail))
        report['guidance'] = ('no prior session: run intake, then session save' if not others else
                              'no session for this file, but there is one for %s in the same folder. If this file '
                              'was made from that tune, confirm the answers still hold, then run session save for '
                              'this file with them. If not, run intake' % ' and '.join(others[:3]))
        return report
    try:
        with open(path, encoding='utf-8') as fh:
            stored = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ValueError('cannot read session file %s: %s' % (path, exc)) from exc
    if not isinstance(stored, dict):
        raise ValueError('session file %s is not a JSON object' % path)
    report['hash_matches'] = stored.get('afpx_sha256') == current
    report['answers'] = {k: stored.get(k) for k in SESSION_FIELDS}
    if report['hash_matches']:
        report['guidance'] = ('tune unchanged since recorded: present these answers '
                              'back for a quick "still correct?"')
    else:
        report['stale_fields'] = list(SESSION_FILE_DERIVED)
        report['guidance'] = ('tune file changed since recorded: tell the user, re-run '
                              'afpx.py inspect, and treat stale_fields as unconfirmed; '
                              'offer the other answers back for confirmation')
    return report


def session_save(tune_path, answers):
    """Write the sidecar from confirmed intake answers. Never touches the tune."""
    tune_path = os.fspath(tune_path)
    if not os.path.isfile(tune_path):
        raise ValueError('tune file not found: %s' % tune_path)
    if not isinstance(answers, dict):
        raise ValueError('answers must be a JSON object')
    if 'afpx_sha256' in answers:
        raise ValueError('afpx_sha256 is computed from the tune file; do not supply it')
    unknown = sorted(set(answers) - set(SESSION_FIELDS))
    if unknown:
        raise ValueError('unknown session field(s): %s (allowed: %s)'
                         % (unknown, ', '.join(SESSION_FIELDS)))
    if answers.get('guards') is not None:
        _validate_guards(answers['guards'])
    record = {k: answers.get(k) for k in SESSION_FIELDS}
    record['afpx_sha256'] = _sha256_file(tune_path)
    path = session_path(tune_path)
    fd, tmp = tempfile.mkstemp(prefix='.tuner-session-', suffix='.json',
                               dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(record, fh, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


# Vehicle guards: physical facts about THIS car that no single measurement
# shows, learned once and enforced on every later proposal. Stored in the
# session sidecar because they belong to the car, not to one tune file -- they
# stay valid when the tune changes. Example from a real car: boosting 380-540
# Hz on the mids fills a seated-listener body-reflection null that only an
# MMM shows (a fixed mic reads it as a fixable dip), and the left tweeter has
# two physical notches that EQ cannot raise.
GUARD_TOLERANCE_DB = 0.25        # a boost's skirt may touch a zone by this much


def _validate_guards(guards):
    if not isinstance(guards, dict):
        raise ValueError('guards must be a JSON object: {"no_boost": [...], "max_boost_q": N}')
    unknown = sorted(set(guards) - {'no_boost', 'max_boost_q'})
    if unknown:
        raise ValueError('unknown guard key(s): %s (allowed: no_boost, max_boost_q)' % unknown)
    q = guards.get('max_boost_q')
    if q is not None and not (isinstance(q, (int, float)) and q > 0):
        raise ValueError('max_boost_q must be a positive number')
    zones = guards.get('no_boost') or []
    if not isinstance(zones, list):
        raise ValueError('no_boost must be a list of zones')
    for z in zones:
        if not isinstance(z, dict) or set(z) - {'lo_hz', 'hi_hz', 'channels', 'reason'}:
            raise ValueError('a no_boost zone is {lo_hz, hi_hz, channels, reason}: %r' % (z,))
        lo, hi = z.get('lo_hz'), z.get('hi_hz')
        if not (isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and 0 < lo < hi):
            raise ValueError('no_boost zone needs 0 < lo_hz < hi_hz: %r' % (z,))
        ch = z.get('channels')
        if ch is not None and not (isinstance(ch, list) and ch
                                   and all(isinstance(c, int) and c >= 0 for c in ch)):
            raise ValueError('no_boost channels must be null (every channel) or a list of '
                             'channel indexes: %r' % (z,))
        if not isinstance(z.get('reason'), str) or not z['reason'].strip():
            raise ValueError('every no_boost zone needs a reason -- the physical fact it '
                             'protects: %r' % (z,))
    return guards


def load_guards(tune_path, notes):
    """The sidecar's vehicle guards for `tune_path`, or None."""
    path = session_path(tune_path)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8') as fh:
            stored = json.load(fh)
    except ValueError as exc:
        raise ValueError('cannot read session file %s (%s). It may hold limits for this car. Restore it, '
                         'or move it away and run session save again' % (path, exc)) from exc
    guards = stored.get('guards') if isinstance(stored, dict) else None
    if not guards:
        return None
    _validate_guards(guards)
    if stored.get('afpx_sha256') != _sha256_file(tune_path):
        notes.append('vehicle guards applied from a session file recorded for an earlier '
                     'version of this tune: they describe the car, not the file, so they '
                     'still hold -- re-confirm them if the car changed')
    return guards


def guard_check(guards, channels=None, freqs=None, fs=tunelib.FS):
    """(F, Q, G) -> None, or the reason a BOOST breaks a vehicle guard.

    A zone applies when its channels are null, the caller names no channels,
    or the two share one. A new cut is never blocked. Edits to EXISTING
    filters (relaxing, moving or removing a cut) can raise a zone too; refine
    checks those with guard_move_check."""
    if not guards:
        return None
    f = measure.common_grid(20.0, 20000.0, 96) if freqs is None else np.asarray(freqs)
    qmax = guards.get('max_boost_q')
    zones = [z for z in guards.get('no_boost') or []
             if z.get('channels') is None or channels is None
             or set(z['channels']) & set(channels)]

    def check(F, Q, G):
        if G <= 0:
            return None
        if qmax is not None and Q > qmax + 1e-9:
            return 'boost Q %.2f exceeds the max_boost_q %g set for this car' % (Q, qmax)
        rise = tunelib.peaking_db(f, F, Q, G, fs=fs)
        for z in zones:
            sel = (f >= z['lo_hz']) & (f <= z['hi_hz'])
            if np.any(sel) and float(np.max(rise[sel])) > GUARD_TOLERANCE_DB:
                return ('raises %.0f-%.0f Hz by %.1f dB: %s'
                        % (z['lo_hz'], z['hi_hz'], float(np.max(rise[sel])), z['reason']))
        return None
    return check


def guard_move_check(guards, channels=None, freqs=None, fs=96000.0):
    """(old, new) -> None, or why replacing filter `old` with `new` breaks a guard.

    Judged on the move's net transfer, cascade(new) - cascade(old), so it sees
    what a per-band boost check cannot: relaxing, re-centring, narrowing or
    removing an existing cut raises the response where the old cut used to
    act. On a real car a refit of a left-tweeter cut (3677 Hz Q2.1 -6 ->
    3775 Hz Q3.3 -7.5) deepened the filter yet lifted the tweeter's physical
    4.4-4.9 kHz notch by 0.45 dB, and a boost kept at its gain but narrowed to
    Q4 slipped past a Q3 cap. Either is refused here."""
    if not guards:
        return None
    f = measure.common_grid(20.0, 20000.0, 96) if freqs is None else np.asarray(freqs)
    qmax = guards.get('max_boost_q')
    zones = [z for z in guards.get('no_boost') or []
             if z.get('channels') is None or channels is None
             or set(z['channels']) & set(channels)]

    def check(old, new):
        if qmax is not None and new is not None and new[2] > 0 and new[1] > qmax + 1e-9 and (
                old is None or old[2] <= 0 or new[1] > old[1] + 1e-9 or new[2] > old[2]):
            return 'boost Q %.2f exceeds the max_boost_q %g set for this car' % (new[1], qmax)
        olds = [tuple(old)] if old is not None else []
        news = [tuple(new)] if new is not None else []
        rise = tunelib.cascade_db(f, news, fs=fs) - tunelib.cascade_db(f, olds, fs=fs)
        for z in zones:
            sel = (f >= z['lo_hz']) & (f <= z['hi_hz'])
            if np.any(sel) and float(np.max(rise[sel])) > GUARD_TOLERANCE_DB:
                return ('raises %.0f-%.0f Hz by %.2f dB: %s'
                        % (z['lo_hz'], z['hi_hz'], float(np.max(rise[sel])), z['reason']))
        return None
    return check


def _find_regions(freqs, y, flag_db, smooth_oct=1.0 / 6.0):
    """Generic contiguous-region finder -- same smooth/flag/collapse-to-runs
    pattern tunelib.lr_match_report already uses, kept local (not imported)
    so nothing here can regress an already-tested tunelib function."""
    sm = tunelib.octave_smooth_log(freqs, y, smooth_oct)
    flagged = np.abs(sm) >= flag_db
    regions = []
    in_run, start = False, 0
    for i in range(len(freqs)):
        if flagged[i] and not in_run:
            start, in_run = i, True
        if in_run and (not flagged[i] or i == len(freqs) - 1):
            end = i if flagged[i] else i - 1
            seg = slice(start, end + 1)
            j = start + int(np.argmax(np.abs(sm[seg])))
            regions.append({'f_lo': round(float(freqs[start]), 1),
                            'f_hi': round(float(freqs[end]), 1),
                            'peak_hz': round(float(freqs[j]), 1),
                            'peak_db': round(float(sm[j]), 2),
                            'direction': 'boost_needed' if sm[j] < 0 else 'cut_needed'})
            in_run = False
    return regions


def _trust_band(freqs, spl_db, down_db=20.0, smooth_oct=1.0 / 3.0, inset_oct=1.0 / 3.0):
    """The band this trace actually produces output in, as (lo, hi).

    Bounds where the boost gate measures its robust spread. Two things this has
    to avoid, both of which quietly corrupt that statistic:
      - a STOPBAND is mostly noise, and letting it in inflates the normalizer,
        which makes the gate permissive everywhere;
      - the AXIS EDGES carry extraction artifacts, because the cepstral
        minimum-phase step clamps the magnitude flat past the ends of the
        measured range and the smoothing pads there. Those show up as
        high-S outliers on data that is perfectly minimum-phase (measured:
        max S 8.1 in the top octave of a fixture whose true excess phase is
        zero), and they were the whole reason a full-axis band needed a
        blocking threshold ~50 % higher than a per-driver one.
    So: widest contiguous run within `down_db` of the smoothed peak, then inset
    by `inset_oct` at each end."""
    sm = tunelib.octave_smooth_log(freqs, spl_db, smooth_oct)
    live = sm >= (np.max(sm) - down_db)
    best, start = None, None
    for i, on in enumerate(live):
        if on and start is None:
            start = i
        if start is not None and (not on or i == len(live) - 1):
            end = i if on else i - 1
            if best is None or (end - start) > (best[1] - best[0]):
                best = (start, end)
            start = None
    lo, hi = ((float(freqs[0]), float(freqs[-1])) if best is None
              else (float(freqs[best[0]]), float(freqs[best[1]])))
    lo = max(lo, float(freqs[0]) * 2 ** inset_oct)
    hi = min(hi, float(freqs[-1]) / 2 ** inset_oct)
    if hi <= lo:                      # degenerate/narrow trace -- don't inset
        return ((float(freqs[0]), float(freqs[-1])) if best is None
                else (float(freqs[best[0]]), float(freqs[best[1]])))
    return lo, hi


_VOICE_KEYS = {'tilt': 'tilt_db_per_oct', 'bass': 'bass_shelf_db',
              'presence': 'presence_db', 'air': 'air_db'}


def _parse_voice(pairs):
    knobs = {}
    for p in pairs or []:
        if '=' not in p:
            raise ValueError('--voice expects key=value pairs, e.g. tilt=-0.5 (got %r)' % p)
        k, v = p.split('=', 1)
        if k not in _VOICE_KEYS:
            raise ValueError('unknown voice knob %r -- choose from %s' % (k, sorted(_VOICE_KEYS)))
        knobs[_VOICE_KEYS[k]] = float(v)
    return knobs


def _capture_id(path):
    """Read provenance written by frames; absent metadata never proves independence."""
    if not os.path.isfile(path):
        return None  # e.g. session.mdat::measurement; the loader validates the source
    with open(path, encoding='utf-8-sig', errors='replace') as fh:
        for _ in range(30):
            line = fh.readline()
            if not line or not line.lstrip().startswith(('*', '#')):
                break
            if 'capture_id:' in line.lower():
                return line.split(':', 1)[1].strip()
    return None


def _independent_capture_paths(paths):
    ids = [_capture_id(path) for path in paths]
    known = [x for x in ids if x]
    if len(known) != len(set(known)):
        raise ValueError('two exports come from the SAME MMM recording; use separate full passes '
                         'for repeatability or one robust/mean export for a single run')


def _load_session(args, freqs, level_band=None):
    """Load measurement/positions/target the same way for analyze and propose.

    Tonal deviation comes from the level-aligned mean when two or more
    positions exist -- EQ what is common, not what one mic spot happened to
    see (methodology.md §Multi-position variance). The phase-bearing
    --measurement, when given, stays the trace for phase-based checks.

    Evidence rules enforced here rather than left to the instructions:
      - only MEASURED bins count: `support` is the intersection of every
        trace's measured range (and the gate's trust floor, with --gate-ms);
        anchoring and fitting are confined to it;
      - an identical trace given twice is ONE position, not two: duplicates
        are dropped before they can inflate confidence."""
    notes = []
    profile = _load_capture_profile(args, notes)
    support = np.ones_like(freqs, dtype=bool)
    raw_positions, positions_db, kept_index = {}, [], []
    coherence = []
    if (getattr(args, 'capture', None) == 'mmm' and args.positions):
        _independent_capture_paths(args.positions)
        if len(args.positions) > 1 and any(_capture_id(p) is None for p in args.positions):
            notes.append('MMM run independence is unverified: exports without capture_id may '
                         'share one recording; fresh independent passes are required for '
                         'a measured repeatability claim')
    for i, p in enumerate(args.positions or []):
        f, s, _ph, _coh = measure.load_text_export(p)
        if _coh is not None:
            coherence.append(measure.coherence_grid(f,_coh,freqs))
        raw_positions[p if p not in raw_positions else '%s (#%d)' % (p, i + 1)] = (f, s)
    duplicates = tunelib.detect_duplicate_traces(raw_positions) if raw_positions else []
    dropped = {label for grp in duplicates for label in grp[1:]}
    for grp in duplicates:
        notes.append('positions %s are the SAME capture -- counted once; a repeated file '
                     'is not a second mic position' % ', '.join(grp))
    for i, (p, (f, s)) in enumerate(raw_positions.items()):
        if p in dropped:
            continue
        kept_index.append(i)
        positions_db.append(measure.resample_log(f, s, freqs))
        support &= measure.support_mask(f, freqs)

    capture = getattr(args, 'capture', None) or 'sweep'
    measurement_phase = meas_axis = None
    measurement_header = None
    if args.measurement:
        f, s, ph, _coh = measure.load_text_export(args.measurement)
        if _coh is not None:
            coherence.append(measure.coherence_grid(f,_coh,freqs))
        primary_db = measure.resample_log(f, s, freqs)
        measurement_phase, meas_axis = ph, f
        measurement_header = measure.read_export_header(args.measurement)
        support &= measure.support_mask(f, freqs)
        if capture == 'mmm' and ph is not None:
            notes.append('phase column ignored: a moving-mic RTA average has no meaningful '
                         'phase, so nothing phase-based is run on it')
            measurement_phase = None
    elif positions_db:
        primary_db = positions_db[0]
    else:
        raise ValueError('need --measurement or --positions')

    blocked = np.zeros_like(support)
    if coherence:
        blocked = support & (np.min(coherence,axis=0)<.75)
        if np.any(blocked):
            notes.append('Low coherence excluded. Phase checks held across coherence gaps.')
            measurement_phase = None
            support &= ~blocked
    ambient = None
    floor_files = getattr(args, 'noise_floor', None) or []
    if getattr(args, 'ambient', None) or floor_files:
        # Static ambient and the moving-mic floor (band-limited solos' stopbands,
        # measured while the mic moved): the higher one per bin gates the data.
        amb_db = np.full_like(freqs, -np.inf)
        amb_ok = np.zeros_like(freqs, dtype=bool)
        if getattr(args, 'ambient', None):
            fa, sa, _pa, _ca = measure.load_text_export(args.ambient)
            amb_db = measure.resample_log(fa, sa, freqs)
            amb_ok = measure.support_mask(fa, freqs)
        moving = None
        if floor_files:
            import mmm
            moving = mmm._floor(floor_files, freqs)
            have = np.isfinite(moving)
            amb_db = np.where(have, np.maximum(amb_db, np.where(have, moving, -np.inf)), amb_db)
            amb_ok |= have
        raw = positions_db + ([primary_db] if args.measurement else [])
        ok, snr = tunelib.snr_support(np.min(np.vstack(raw), axis=0), amb_db,
                                      getattr(args, 'min_snr_db', 10.0))
        ok = (ok & amb_ok) | ~amb_ok if not getattr(args, 'ambient', None) else ok & amb_ok
        lost = _mask_runs(freqs, support & ~ok)
        live = support & ok & amb_ok
        ambient = {'file': getattr(args, 'ambient', None), 'moving_floor_files': floor_files or None,
                   'min_snr_db': getattr(args, 'min_snr_db', 10.0),
                   'excluded_hz': lost,
                   'median_snr_db': round(float(np.median(snr[live])), 1) if np.any(live) else None}
        if lost:
            notes.append('excluded where the capture is less than %.0f dB above the %s '
                         '(an RTA adds the noise in, so a dip there can be noise-filled): %s'
                         % (ambient['min_snr_db'],
                            'ambient capture' if not floor_files else
                            'moving-mic noise floor' if not getattr(args, 'ambient', None) else
                            'higher of the ambient and moving-mic floors', ', '.join(lost)))
        if not floor_files and capture == 'mmm':
            notes.append('the ambient capture is static: mic-movement noise exists only while the '
                         'mic moves -- add --noise-floor <band-limited solos> (their stopbands are '
                         'a moving-mic floor), or capture the ambient with the same movement')
        support &= ok

    if not np.all(support) and np.any(support):
        covered = freqs[support]
        notes.append('analysis confined to the measured range %.0f-%.0f Hz -- the '
                     'traces hold no data outside it' % (covered[0], covered[-1]))
    gate_ms = getattr(args, 'gate_ms', None)
    gate_floor = None
    if gate_ms:
        gate_floor = tunelib.gating_frequency_limit(gate_ms)
        support &= freqs >= gate_floor
    if not np.any(support):
        raise ValueError('no frequency is covered by every trace (and the gate floor) -- '
                         'nothing measured to analyse')

    target_path = ASSETS_DEFAULT_TARGET if args.target == 'default' else args.target
    target_db = measure.load_target(target_path, freqs)
    voice_knobs = _parse_voice(args.voice)
    if voice_knobs:
        target_db = tunelib.voice_target(freqs, target_db, fs=getattr(args, 'dsp_rate', None), **voice_knobs)

    sc = aligned = None
    repeatability = None
    if len(positions_db) >= 2:
        sc = tunelib.spatial_consistency(freqs, positions_db, min_positions=2)
        if capture == 'mmm':
            # The volume knob is not tone: line the runs up before they are fitted,
            # validated and pooled, and keep their mean level.
            repeatability = tunelib.capture_repeatability(
                freqs, positions_db, support=support,
                level_band=level_band or getattr(args, 'fit_band', None))
            offsets = np.asarray(repeatability['level_offsets_db'])
            aligned = np.vstack(positions_db) - (offsets - np.mean(offsets))[:, None]
            basis_db = tunelib.mmm_power_pool(aligned)
            if repeatability['level_spread_db'] > MMM_RUN_LEVEL_NOTE_DB:
                notes.append('The runs were played at levels %.1f dB apart. They were lined up so only '
                             'their shape is compared. Do not read playback level from this pool. '
                             'Next time, leave the volume alone between runs.'
                             % repeatability['level_spread_db'])
        else:
            aligned = np.vstack(positions_db) - np.asarray(sc['level_offsets_db'])[:, None]
            basis_db = sc['mean_db']
        source = ('power mean of %d MMM runs' if capture == 'mmm' else
                  'mean of %d positions') % len(positions_db)
    else:
        basis_db = primary_db
        source = 'MMM average (one run)' if capture == 'mmm' else 'single position'
    # Two positions cannot separate a real dip from a seat-specific null, so
    # only three or more earn a mask/confidence.
    authority = sc if len(positions_db) >= 3 else None
    conf = authority['conf'] * support if authority else None
    mask = authority['mask'] & support if authority else (None if np.all(support) else support)
    stability = None
    peak_trace = getattr(args, 'peak_trace', None)
    if peak_trace:
        if capture != 'mmm':
            raise ValueError('--peak-trace is the RTA peak of an MMM capture: pass --capture mmm')
        if conf is not None:
            notes.append('--peak-trace ignored: 3+ runs already give a measured spatial confidence')
        else:
            import mmm
            base_path = args.measurement or args.positions[0]
            conf = mmm.stability_conf(freqs, base_path, peak_trace, support)
            moving = (freqs <= 250.0) & support & (conf <= 0.5)
            stability = {'peak_trace': peak_trace, 'average': base_path,
                         'moving_hz': _mask_runs(freqs, moving)}
            notes.append('bass below 250 Hz weighted by the peak trace\'s stability%s'
                         % (': moves with head position at ' + ', '.join(stability['moving_hz'])
                            if stability['moving_hz'] else ' (nothing moves much)'))
    sidecar = getattr(args,'spatial_spread',None)
    if sidecar and (capture!='mmm' or not args.measurement or args.positions):
        raise ValueError('--spatial-spread requires one robust --measurement with --capture mmm')
    if capture=='mmm':
        import frames
        for capture_path in (args.positions or [args.measurement]):
            path = sidecar
            if not path and str(capture_path).endswith('_robust.txt') and _capture_id(capture_path):
                candidate = str(capture_path)[:-len('_robust.txt')]+'_stability.json'
                if os.path.isfile(candidate):
                    path = candidate
            if not path:
                continue
            spread = frames.load_spread(path,capture_path,_capture_id(capture_path),freqs)
            unstable = support & (spread>2.5)
            blocked |= unstable
            weight = np.clip((2.5-spread)/1.3,0.,1.)
            conf = np.minimum(support.astype(float) if conf is None else conf,weight)
            notes.append('Within-run block spread from %s reduces EQ confidence. '
                         'No boost or Q above 3 in unstable regions.' % path)
            stability = dict(stability or {}, spatial_spread=path,
                             unstable_hz=_mask_runs(freqs,blocked))
    if conf is not None and not np.any(conf>0):
        raise ValueError('no reliable bins for fitting')
    auto = _auto_profile(args, notes)
    anchor_conf = conf if conf is not None else support.astype(float)
    anchor = tunelib.target_anchor_offset(freqs, basis_db, target_db, confidence=anchor_conf)
    validated = tunelib.validated_anchor_offset(freqs, basis_db, target_db, confidence=anchor_conf)
    if validated != anchor:
        notes.append('mid-band anchor adjusted %+.2f dB: independent low/high reference bands agree' % (validated - anchor))
        anchor = validated
    return {
        'positions_db': positions_db, 'kept_index': kept_index, 'primary_db': primary_db,
        'measurement_phase': measurement_phase, 'meas_axis': meas_axis,
        'measurement_header': measurement_header,
        'target_db': target_db, 'voice_knobs': voice_knobs,
        'basis_db': basis_db, 'deviation_source': source, 'aligned': aligned,
        'mask': mask, 'conf': conf, 'support': support, 'gate_floor_hz': gate_floor,
        'low_authority': blocked,
        'duplicates': duplicates, 'notes': notes,
        'anchor': anchor, 'dev_db': basis_db - (target_db + anchor),
        'capture': capture, 'repeatability': repeatability, 'ambient': ambient,
        'profile': profile, 'auto_profile': auto, 'stability': stability,
    }


def _session_paths(args):
    paths = list(args.positions or [])
    if getattr(args, 'measurement', None):
        paths.append(args.measurement)
    for files in getattr(args, 'cancel_check', None) or []:
        paths.extend(files)
    return list(dict.fromkeys(paths))


def _auto_profile(args, notes):
    """The capture setup the files' own headers state (capture_audit), and
    notes where the captures being compared were made differently."""
    paths = _session_paths(args)
    if not paths:
        return None
    caps = []
    for p in paths:
        try:
            caps.append(capture_audit.load_capture(p))
        except (ValueError, OSError):
            continue
    if not caps:
        return None
    auto = capture_audit.auto_profile(caps)
    for key, vals in auto['differs'].items():
        if key in ('rta', 'export_smoothing', 'mic_serial', 'mic_cal_file', 'fft_length', 'window',
                   'input_volume'):
            notes.append('the captures differ in %s (%s): compare like with like -- run '
                         'capture-audit' % (key.replace('_', ' '), '; '.join(
                             '%s: %d file(s)' % (v, len(n)) for v, n in vals.items())))
    for cap in caps:
        for flag in capture_audit.check_capture(cap)[0]:
            if flag['level'] == 'problem':
                notes.append('%s: %s' % (cap['name'], flag['text']))
    return auto


def _load_capture_profile(args, notes):
    """The REW setup the captures were made with, checked against REW's rules.
    A problem refuses the session; warnings become notes."""
    path = getattr(args, 'capture_profile', None)
    if not path:
        return None
    with open(path, encoding='utf-8') as fh:
        raw = json.load(fh)
    chk = tunelib.check_capture_profile(raw)
    if chk['problems']:
        raise ValueError('capture profile %s: %s' % (path, '; '.join(chk['problems'])))
    notes.extend('capture profile: %s' % w for w in chk['warnings'])
    return {'file': path, 'id': chk['profile_id'], 'warnings': chk['warnings']}


def _mask_runs(freqs, mask):
    """Contiguous True runs of `mask` as 'LO-HI Hz' strings."""
    runs, start = [], None
    for i, on in enumerate(mask):
        if on and start is None:
            start = i
        if start is not None and (not on or i == len(mask) - 1):
            end = i if on else i - 1
            runs.append('%.0f-%.0f Hz' % (freqs[start], freqs[end]))
            start = None
    return runs


TILT_BAND_HZ = (120.0, 10000.0)    # tunelib.measure_tilt's default fit band


def _narrow_band(band):
    """True when a fit band misses much of the tilt band: one driver's range."""
    return band[0] > 2 * TILT_BAND_HZ[0] or band[1] < TILT_BAND_HZ[1] / 2


def _rta_tilt(freqs, sess, notes, refuse, accept=False, solo=False):
    """MMM only: catch an RTA in the wrong mode before it tilts the tune.
    refuse=True for a full-system proposal; analyze only notes it (it may be
    looking at a solo). solo=True (a band-limited driver capture) never
    refuses: a single driver's broadband tilt says nothing about the RTA mode
    (a midbass solo low-passed at 2.6 kHz measures about -5 dB/oct on a
    correctly set RTA)."""
    if sess['capture'] != 'mmm':
        return None
    if solo:
        notes.append('single-driver capture: the RTA-mode tilt check needs a full-system '
                     'capture, so it was not applied here -- run analyze on the System Sum')
        return {'tilt_db_per_oct': None, 'problem': None, 'skipped': 'single-driver capture'}
    live = sess['support']
    tilt = tunelib.measure_tilt(freqs[live], sess['basis_db'][live])['tilt_db_per_oct']
    problem = tunelib.rta_tilt_check(tilt)
    recorded = sess.get('profile') is not None
    if problem and refuse and not accept and not recorded:
        raise ValueError(problem + ' (record the setup with --capture-profile, or pass '
                         '--accept-tilt only if this really is the car)')
    if problem and recorded:
        notes.append(problem + ' -- but the recorded capture profile says the RTA setup was '
                     'right: confirm the car really is this far off before voicing')
    elif problem:
        notes.append(problem + ('' if refuse else ' -- if this is a full-system capture'))
    return {'tilt_db_per_oct': tilt, 'problem': problem}


def _cancel_checks(args, freqs):
    """Magnitude-only cancellation maps from (part A, part B, both together)
    captures at one playback level: where the pair measures BELOW the power
    sum of its halves, the dip is destructive summation and no boost fills it."""
    checks = []
    for files in getattr(args, 'cancel_check', None) or []:
        traces, live = [], np.ones_like(freqs, dtype=bool)
        for path in files:
            f, s, _ph, _c = measure.load_text_export(path)
            traces.append(measure.resample_log(f, s, freqs))
            live &= measure.support_mask(f, freqs)
        _ps, _cs, interf, flagged = tunelib.interference_audit(freqs, *traces)
        flagged = flagged & live
        checks.append({'files': list(files), 'flagged': flagged,
                       'cancellation_hz': _mask_runs(freqs, flagged)})
    return checks


def _fillable_bins(args, freqs):
    """Where a dip may still be filled: not inside or right beside a dip a cancel-check
    pair makes together. False without such a pair, because nothing can tell them apart."""
    checks = _cancel_checks(args, freqs)
    if not checks:
        return False
    near = np.zeros(len(freqs), dtype=bool)
    for i in np.flatnonzero(np.any([c['flagged'] for c in checks], axis=0)):
        near |= np.abs(np.log2(freqs / freqs[i])) <= NULL_MARGIN_OCT
    return ~near


def _triple_coherence(files, args):
    """Summation coherence per third-octave from a cancel-check triple, gated
    by the parts' shared passband and the session's noise floor."""
    import mmm
    floor = list(getattr(args, 'noise_floor', None) or [])
    if getattr(args, 'ambient', None):
        floor.append(args.ambient)
    rows, _floor, _band = mmm.triple_rows(list(files), floor or None,
                                          getattr(args, 'min_snr_db', 10.0))
    return [r for r in rows if r['verdict'] != 'not_reported']


def _cancel_verdict(freqs, checks, F, Q):
    order = {'ALLOW': 0, 'WARN': 1, 'BLOCK': 2}
    verdict = 'ALLOW'
    for c in checks:
        v = tunelib.cancellation_boost_verdict(freqs, c['flagged'], F, Q)
        verdict = max(verdict, v, key=order.get)
    return verdict


def _capture_report(sess, tilt):
    public = tunelib.public_repeatability(sess['repeatability'])
    return {'method': sess['capture'],
            'runs': len(sess['positions_db']) or 1,
            'repeatability': public,
            'verification_noise_db': (public or {}).get('noise_db'),
            'rta_tilt': tilt, 'ambient': sess['ambient'],
            'profile': sess.get('profile'), 'auto_profile': sess.get('auto_profile'),
            'stability': sess.get('stability')}


MMM_SINGLE_RUN_Q_MAX = 4.0
# A cut that fails the whole-band percentage gate is still proposed from a moving-mic
# capture when it lowers what sits above target around it by this much (tunelib.local_cut_gain).
MMM_LOCAL_CUT_GATE_DB = 1.0
BOOST_Q_MAX = 3.0               # hardware_inspect flags a narrower boost
NULL_MARGIN_OCT = 1.0 / 6.0     # a dip this close to a cancellation is its skirt, not a dip of its own
MMM_RUN_LEVEL_NOTE_DB = 0.75    # same limit stereo_refine holds repeat runs to


SESSION_ANCHOR_BAND = (300.0, 3000.0)    # tunelib.target_anchor_offset's first choice


def _band_anchor(freqs, sess, band):
    """The level anchor taken inside `band` instead of the session default."""
    conf = sess['conf'] if sess['conf'] is not None else sess['support'].astype(float)
    return tunelib.target_anchor_offset(freqs, sess['basis_db'], sess['target_db'],
                                        confidence=conf, anchor_bands=(tuple(band),))


def _outside_anchor(band, min_cover=0.8):
    """True when `band` holds too little of the session anchor band for that
    anchor to stand for it -- a fit confined to one driver's passband (a
    tweeter above it, a sub below it). Decided from the band the user gave,
    not from the trace: an in-car solo's stopband is often filled with road
    noise louder than the driver itself (measured: 50 dB at 25 Hz on a
    tweeter solo playing 38 dB), so the trace cannot be trusted to say where
    the driver plays."""
    a_lo, a_hi = SESSION_ANCHOR_BAND
    inside = max(0.0, np.log2(min(band[1], a_hi) / max(band[0], a_lo)))
    return inside < min_cover * np.log2(a_hi / a_lo)


def _bass_note(balance):
    """The low end as a whole off target is a level decision, said plainly."""
    v, db = balance['verdict'], balance['sub_region_db']
    if v == 'bass_heavy':
        return ('25-80 Hz sits %+.1f dB above the anchored target as a whole: that is a sub/'
                'midbass LEVEL question before it is an EQ one -- lower the sub channel '
                '(output trim) or the sub amplifier gain, then re-measure before fitting '
                'bells to what is left' % db)
    if v == 'bass_light':
        return ('25-80 Hz sits %+.1f dB below the anchored target as a whole: a LEVEL '
                'question first. Trims here only cut, so raise the sub amplifier gain (or '
                'lower every other channel equally) rather than boosting with bells -- and '
                'confirm the deficit is not a sub/midbass cancellation (junction) first' % db)
    return None


def _treble_note(balance):
    """The top end as a whole off target is a tweeter level decision, said plainly."""
    v, db = balance['verdict'], balance['treble_region_db']
    if v == 'treble_heavy':
        return ('3-16 kHz sits %+.1f dB above the anchored target as a whole. Decide level or shape '
                'from the tweeter solos before filtering: if they sit evenly above the target across '
                'their range, lower both tweeter channels equally (output trim) and re-measure; if the '
                'excess is in parts of the range, EQ those. A trim also pulls the crossover region down '
                '(on the 2026-07-14 captures every trim past 1 dB made the whole error worse)' % db)
    if v == 'treble_light':
        return ('3-16 kHz sits %+.1f dB below the anchored target as a whole: a LEVEL question '
                'first. Trims here only cut, so raise the tweeter amplifier gain (or lower every '
                'other channel equally) rather than boosting with bells -- and check the mic '
                'calibration file and aim first: a 0-degree file on an upward mic reads the top low'
                % db)
    return None


def _both_ends_note(bass, treble):
    """Bass AND treble above the anchored target is one fact, not two."""
    if bass and treble and bass['verdict'] == 'bass_heavy' and treble['verdict'] == 'treble_heavy':
        return ('both ends sit above the anchored target, which is the same as the 300-3000 Hz '
                'midrange sitting low. Lowering the sub and tweeter levels (then turning the '
                'volume up) is that correction without spending headroom on midrange boosts')
    return None


def _shelf_note(check, then=None):
    """The shelf-before-trim verdict, said plainly (tunelib.high_shelf_check).
    then: propose_cmd's preview of the PEQ that would follow the shelf -- with
    it the note also says whether the shelf-first route beats the bands alone
    by more than the report's own judging margin, or ties with them."""
    if not check or check['verdict'] == 'not_needed':
        return None
    s = check['score_db']
    trim = check.get('level_trim') or {}
    if check['verdict'] == 'shelf_first':
        hs = check['high_shelf']
        versus = ('no level trim qualifies: the range above %g Hz as a whole is not high (1 dB of trim: '
                  '%.2f dB)' % (tunelib.SHELF_TRIM_MAX_HZ, s['level_trim_of_1db'])
                  if trim.get('qualifies') is False else
                  'no tweeter level trim helps (1 dB of trim: %.2f dB)' % s['level_trim_of_1db']
                  if not trim.get('helps') else
                  'the best level trim, about %+.1f dB, reaches %.2f dB' % (trim['gain_db'], s['with_level_trim']))
        found = ('top end: one high shelf does more than a level trim -- %+.1f dB at %g Hz (Q %g) on the '
                 'channels that play above it (the tweeters, end shelf slot) takes the target error from '
                 '%.2f to %.2f dB; %s (modelled). '
                 % (hs['gain_db'], hs['f_hz'], hs['q'], s['now'], s['with_shelf'], versus))
        if then is None:
            return found + ('Write the shelf alone, re-capture, then run propose again; --shelf-first '
                            'previews the PEQ on top of it')
        e = then['target_error_db']
        if then['route'] == 'shelf_first':
            return found + ('Shelf first is the better route (predicted): the PEQ fitted after it reaches '
                            '%.2f dB, against %.2f dB for the bands below without the shelf -- %.2f dB '
                            'closer, more than the %.1f dB margin this report judges by. Write the shelf '
                            'alone, re-capture, check it landed (verify --report <this report> --written '
                            'shelf), then run propose again -- shelf_check.then_peq previews that PEQ and '
                            'is not for writing'
                            % (e['shelf_then_peq'], e['peq_alone'], then['gain_over_peq_alone_db'],
                               then['margin_db']))
        return found + ('The shelf is optional here (predicted): the PEQ fitted after it reaches %.2f dB, '
                        'against %.2f dB for the bands below without it -- %.2f dB apart, inside the '
                        '%.1f dB margin this report judges by, so the two routes tie and the bands below '
                        'are the simpler one: no extra capture session (shelf_check.then_peq is the '
                        'preview, not for writing)'
                        % (e['shelf_then_peq'], e['peq_alone'], then['gain_over_peq_alone_db'],
                           then['margin_db']))
    if check.get('route') == 'peq_alone' and abs(trim['gain_db']) < TRIM_MIN_DB:
        return ('top end: the range above about %s reads only a little high. A tweeter level trim of about '
                '%+.1f dB is not worth its own capture session: the bands below do the job (predicted error '
                '%.2f against %.2f dB with bands added after the trim). Leave the tweeter level alone and use '
                'the bands. Never do both'
                % (trim.get('modelled_as', 'the crossover').replace('a high shelf at ', ''), trim['gain_db'],
                   s['bands_alone'], s['trim_then_bands']))
    if check.get('route') == 'peq_alone':
        return ('top end: the range above about %s is high in parts, not as a whole. The bands below fit it '
                'better than a tweeter level trim of about %+.1f dB would (predicted error %.2f against '
                '%.2f dB with bands added after the trim). Leave the tweeter level alone and use the bands. '
                'Never do both'
                % (trim.get('modelled_as', 'the crossover').replace('a high shelf at ', ''), trim['gain_db'],
                   s['bands_alone'], s['trim_then_bands']))
    return ('top end: the whole range above about %s is high, so a tweeter LEVEL trim of about %+.1f dB '
            '(modelled) takes the target error from %.2f to %.2f dB and a shelf does no better: lower '
            'both tweeter channels equally (output trim), re-capture, then fit bells to what is left. '
            'Do not load any bands below as well as the trim: they were fitted without it. Bands that act '
            'on the tweeters are held in needs_trial'
            % (trim.get('modelled_as', 'the crossover').replace('a high shelf at ', ''), trim['gain_db'],
               s['now'], s['with_level_trim']))


TRIM_FILTER_COST_DB = 0.05      # as high_shelf_check's simpler_db: what one more filter must earn
TRIM_KEEP_DB = 0.1              # the bands must beat the trim by this much, or the trim stands
# A smaller trim costs a capture session and gains nothing over the bands, unless it is predicted clearly
# better (a tweeter that is only too loud). On 41 synthetic cars played to the end both ways, 3 dB kept
# the whole gain where the tweeters really were too loud.
TRIM_MIN_DB = 3.0
TRIM_CLEAR_DB = 0.2


def _trim_corner_hz(check):
    return float(check['level_trim']['modelled_as'].split(' at ')[1].split()[0])


def _trim_db(freqs, check, fs):
    """The tweeter trim as high_shelf_check modelled it."""
    return tunelib.high_shelf_db(freqs, _trim_corner_hz(check), 0.7, check['level_trim']['gain_db'], fs)


def _route_level_trim(freqs, dev_db, check, band, mask, conf, fs, max_bands, lens):
    """Set check['route']: trim the tweeters first, or use the bands alone.

    high_shelf_check only compares a trim with a shelf. Two or three true
    treble peaks also read 'level_trim', though a trim leaves holes between
    them. So fit cuts with and without the trim in place and compare."""
    cost, scores = [], []
    for dev in (dev_db, dev_db + _trim_db(freqs, check, fs)):
        bands, _report = tunelib.fit_peq(
            freqs, dev, band, n_bands_max=max_bands, mask=mask, conf=conf, fit_smoothed=True,
            cut_seed_retry=True, boost_mode='off', local_cut_gate_db=MMM_LOCAL_CUT_GATE_DB,
            q_lim=(0.5, MMM_SINGLE_RUN_Q_MAX), fs=fs, lens=lens)
        scores.append(_lens_score(freqs, bands, dev, band, mask, fs, 'erb'))
        cost.append(scores[-1] + TRIM_FILTER_COST_DB * len(bands))
    check['score_db']['bands_alone'] = round(float(scores[0]), 3)
    check['score_db']['trim_then_bands'] = round(float(scores[1]), 3)
    gain = cost[0] - cost[1]                # what trimming first is predicted to win
    needed = (TRIM_FILTER_COST_DB - TRIM_KEEP_DB if abs(check['level_trim']['gain_db']) >= TRIM_MIN_DB
              else TRIM_CLEAR_DB)
    check['route'] = 'level_trim_first' if gain >= needed else 'peq_alone'


def _hold_for_trim(freqs, kept, needs_trial, corner_hz, fs):
    """Take every band that acts on the tweeters' range out of the list to load.

    The trim lowers that range by itself, so loading both would cut it twice."""
    top = freqs >= 1.4 * corner_hz          # where the modelled trim acts in full
    for row in list(kept) + list(needs_trial):
        reach = np.max(np.abs(tunelib.peaking_db(freqs[top], row['f_hz'], row['q'], row['gain_db'], fs=fs)))
        if row['f_hz'] < corner_hz and reach < 0.5 * abs(row['gain_db']):
            continue                        # a midrange band: still right with the trim in
        row['hold'] = 'level_trim_first'
        row['reason'] = ('fitted without the tweeter level trim: with the trim it would act twice. Trim both '
                         'tweeters, re-capture, then run propose again. What is still needed comes back')
        if 'action' in row:
            row['action'] = 'HOLD'
        if row in kept:
            kept.remove(row)
            needs_trial.append(row)


def _tilt_note(vs):
    """One slope across the band misreads a response that is heavy below and bright above."""
    if not vs['conflict']:
        return None
    return ('tilt: the full-band slope reads %s than the target (%+.2f dB/oct) only because of '
            'the level below %.0f Hz; above it the response is %+.2f dB/oct %s than the target. '
            'Do not choose a target tilt from the full-band reading -- read bass_balance, '
            'treble_balance and emma_bands'
            % ('darker' if vs['full_band_db_per_oct'] < 0 else 'brighter', vs['full_band_db_per_oct'],
               vs['top_from_hz'], vs['top_db_per_oct'],
               'BRIGHTER' if vs['top_db_per_oct'] > 0 else 'DARKER'))


def _smoothing_note(sess):
    """A boost-gate verdict on a smoothed export needs saying so."""
    hdr = sess.get('measurement_header') or {}
    if hdr.get('unsmoothed') is False:
        return ('--measurement header says it was smoothed (%s) -- the boost gate reads '
                'phase anomalies best on an UNSMOOTHED export (REW File > Export, no '
                'smoothing); the REW API cannot supply one' % hdr['smoothing'])
    return None


def _phase_fields(args, freqs, sess):
    chk = measure.phase_step_check(sess['meas_axis'], sess['measurement_phase'])
    trust = tuple(args.trust_band) if args.trust_band else _trust_band(freqs, sess['primary_db'])
    covered = freqs[sess['support']]
    hi = float(covered[-1]) if chk['ok'] else min(float(covered[-1]), chk['first_bad_hz'])
    trust = (max(trust[0], float(covered[0])), min(trust[1], hi))
    if trust[1] <= trust[0]:
        raise ValueError('no band left where the phase is measured and unwraps reliably')
    fields = tunelib.excess_phase_fields(
        freqs,
        sess['primary_db'],
        measure.resample_phase(sess['meas_axis'], sess['measurement_phase'], freqs),
        trust_band=trust)
    return trust, fields


def analyze(args):
    freqs = measure.common_grid(20.0, 20000.0, 96)
    report = {}
    notes = []

    sess = _load_session(args, freqs)
    notes.extend(sess['notes'])
    positions_db = sess['positions_db']
    measurement_phase, target_db = sess['measurement_phase'], sess['target_db']
    anchor, dev_db = sess['anchor'], sess['dev_db']
    support = sess['support']
    report['brightness'] = loudness.brightness(freqs, sess['basis_db'], target_db, support)
    report['judging'] = judging.scorecard(freqs, dev_db, dev_db, support)
    report['judging']['unassessed'] = ['distortion', 'compression', 'imaging', 'decay', 'headroom', 'listening']
    if sess['voice_knobs']:
        report['voicing_applied'] = sess['voice_knobs']

    tilt = _rta_tilt(freqs, sess, notes, refuse=False)
    report['capture'] = _capture_report(sess, tilt)
    cancel = _cancel_checks(args, freqs)
    if cancel:
        report['cancellation'] = [{'files': c['files'], 'cancellation_hz': c['cancellation_hz'],
                                   'coherence': _triple_coherence(c['files'], args)}
                                  for c in cancel]
    report['meta'] = {
        'measurement_file': args.measurement,
        'positions_used': len(positions_db),
        'deviation_source': sess['deviation_source'],
        'target_file': ('assets/default_incar_target.txt' if args.target == 'default' else args.target),
        'anchor_offset_db': round(float(anchor), 2),
        'phase_available': measurement_phase is not None,
        'measured_range_hz': [round(float(freqs[support][0]), 1),
                              round(float(freqs[support][-1]), 1)],
        'duplicate_positions': sess['duplicates'],
        'measurement_smoothing': (sess['measurement_header'] or {}).get('smoothing'),
    }
    if measurement_phase is None and sess['capture'] != 'mmm':
        if args.measurement:
            notes.append('no phase column in --measurement -- minimum-phase/delay '
                         'decisions are unavailable from this file alone')
        else:
            notes.append('--positions are used for magnitude only: give one fixed-position '
                         'export with phase as --measurement for the boost gate and other '
                         'phase-based checks')

    report['tilt'] = {'measured': tunelib.measure_tilt(freqs, sess['basis_db']),
                      'target': tunelib.measure_tilt(freqs, target_db)}
    report['bass_balance'] = tunelib.bass_balance(freqs, dev_db, support)
    report['bass_notes'] = judging.bass_notes(freqs, dev_db, support)
    report['emma_bands'] = tunelib.emma_band_balance(freqs, dev_db, support)
    note = _bass_note(report['bass_balance'])
    if note:
        notes.append(note)
    if not getattr(args, 'solo_band', None):
        report['treble_balance'] = tunelib.treble_balance(freqs, dev_db, support)
        report['tilt']['vs_target'] = tunelib.tilt_vs_target(freqs, sess['basis_db'], target_db)
        if report['tilt']['vs_target']['conflict']:
            # the single-slope reading would send the tilt choice the wrong way
            vs, measured = report['tilt']['vs_target'], report['tilt']['measured']
            measured['full_band_read'] = measured['read']
            measured['read'] = ('not one tilt: the full-band slope is steered by the level below '
                                '%.0f Hz, and above it the response is %s than the target -- read '
                                'vs_target, bass_balance and treble_balance; do not choose a target '
                                'tilt from this number'
                                % (vs['top_from_hz'], 'BRIGHTER' if vs['top_db_per_oct'] > 0 else 'DARKER'))
        for note in (_treble_note(report['treble_balance']),
                     _both_ends_note(report['bass_balance'], report['treble_balance']),
                     _tilt_note(report['tilt']['vs_target'])):
            if note:
                notes.append(note)
    report['deviation_regions'] = _find_regions(freqs, np.where(support, dev_db, 0.0),
                                                args.dev_flag_db)

    # Phase objection per dip a boost would target. Answers the one question
    # the deviation list cannot: is this dip a shape deficit EQ can fill, or a
    # cancellation that will eat the gain? Advisory by design -- see
    # tunelib.boost_gate_verdict on why this informs the proposal table rather
    # than silently dropping bands.
    boost_regions = [r for r in report['deviation_regions']
                     if r['direction'] == 'boost_needed']
    if measurement_phase is None:
        pass                      # already noted above; needs phase
    elif not boost_regions:
        notes.append('boost gate not run -- no dip regions deep enough to flag '
                     '(nothing here tempts a boost)')
    else:
        try:
            trust, fields = _phase_fields(args, freqs, sess)
        except ValueError as exc:
            notes.append('boost gate skipped: %s' % exc)
        else:
            rows = []
            for r in boost_regions:
                width = max(r['f_hi'] - r['f_lo'], 1e-6)
                q = float(np.clip(r['peak_hz'] / width, 0.5, 8.0))
                v = tunelib.boost_gate_verdict(fields, r['peak_hz'], q)
                v.update({'region_hz': [r['f_lo'], r['f_hi']],
                          'peak_hz': r['peak_hz'], 'assumed_q': round(q, 2),
                          'deficit_db': r['peak_db']})
                rows.append(v)
            report['boost_gate'] = {
                'trust_band_hz': [round(float(trust[0]), 1), round(float(trust[1]), 1)],
                'trust_band_source': 'explicit' if args.trust_band else 'derived (-20 dB from peak)',
                'low_confidence': bool(fields['mad_floored']),
                'regions': rows,
                'counts': {v: sum(1 for r in rows if r['verdict'] == v)
                           for v in ('ALLOW', 'WARN', 'BLOCK')},
            }
            if fields['mad_floored']:
                notes.append('boost gate ran on a trace too smooth to support it '
                             '(MAD floored) -- re-export WITHOUT smoothing before '
                             'trusting any verdict below')
            elif _smoothing_note(sess):
                notes.append(_smoothing_note(sess))

    if len(positions_db) >= 3:
        sc = tunelib.spatial_consistency(freqs, positions_db)
        report['spatial_consistency'] = {
            'positions_used': len(positions_db),
            'mean_confidence': round(float(np.mean(sc['conf'])), 2),
            'low_confidence_regions': _find_regions(freqs, sc['spread_db'], args.dev_flag_db),
        }
    elif positions_db and sess['capture'] != 'mmm':
        notes.append('%d position(s) given -- need >=3 for spatial_consistency '
                     '(fewer positions cannot tell a real dip from a '
                     'position-specific null)' % len(positions_db))

    if args.solo_a and args.solo_b and args.together:
        solo_a = measure.load_complex(args.solo_a, freqs, require_phase=False)
        solo_b = measure.load_complex(args.solo_b, freqs, require_phase=False)
        together = measure.load_complex(args.together, freqs, require_phase=False)
        pair_support = solo_a['support'] & solo_b['support'] & together['support']
        _psum, _csum, interf_db, flagged = tunelib.interference_audit(
            freqs, solo_a['db'], solo_b['db'], together['db'])
        report['interference'] = {
            'flagged_regions': _find_regions(
                freqs, np.where(flagged & pair_support, interf_db, 0.0), args.dev_flag_db)
        }
        if args.pair_band:
            lo, hi = args.pair_band
            if solo_a['complex'] is not None and solo_b['complex'] is not None:
                refusal = (measure.shared_timing_problem(solo_a, solo_b)
                           or measure.unwrap_problem(solo_a, solo_b, band=(lo, hi)))
                if refusal:
                    notes.append('crossover_confidence skipped: %s' % refusal)
                else:
                    report['crossover_confidence'] = tunelib.crossover_confidence(
                        freqs, solo_a['complex'], solo_b['complex'], together['db'], (lo, hi))
                    unstated = measure.timing_unstated(solo_a, solo_b)
                    if unstated:
                        notes.append(_unstated_note(unstated))
            else:
                notes.append('--pair-band given but --solo-a/--solo-b have no phase '
                             'column -- crossover_confidence needs phase, ran '
                             'interference_audit only')
    elif args.solo_a or args.solo_b or args.together:
        notes.append('interference audit needs all three of --solo-a, --solo-b, '
                     'and --together -- skipped, only some were given')

    if args.gate_ms:
        report['gating'] = {'gate_ms': args.gate_ms,
                            'trust_floor_hz': round(tunelib.gating_frequency_limit(args.gate_ms), 1),
                            'warning': tunelib.gating_warning(args.gate_ms),
                            'applied': 'bins below the trust floor are excluded from this report'}

    if args.afpx:
        xml = afpx.decode(args.afpx)
        report['afpx'] = {'path': args.afpx, 'channels': afpx.channels(xml)}

    report['notes'] = notes
    return report


def _sitting_groups(args, sess, notes):
    """One sitting label per kept position (--sittings), or None.

    Held-out validation then withholds a whole sitting per fold
    (tunelib.held_out_band_validation `groups`)."""
    labels = getattr(args, 'sittings', None)
    if not labels:
        if len(sess['positions_db']) >= 3:
            notes.append('held-out validation withheld one POSITION at a time: positions from '
                         'the same sitting share its seat, mic and noise, so label them with '
                         '--sittings for a check that has to survive a whole new sitting')
        return None
    if len(labels) != len(args.positions or []):
        raise ValueError('--sittings needs one label per --positions file (%d given for %d)'
                         % (len(labels), len(args.positions or [])))
    groups = [labels[i] for i in sess['kept_index']]
    if len(set(groups)) < 3:
        notes.append('only %d sitting(s): held-out validation needs 3+ sittings, so it was '
                     'not run -- these positions agree with each other, not with another day'
                     % len(set(groups)))
    return groups


# Top edge = the skill's moving-mic ceiling (finish.IMAGE_TOP_HZ, EMMA treble band). At
# 12 kHz a real car's 12.5-14 kHz drifted to +2.6 dB over a day of L/R-led edits and
# nothing scored it.
def bound_proposal_cuts(f, bank, fs):
    # Bound the cuts even if every boost is removed during validation.
    bounded = list(bank)
    while bounded:
        cuts = np.array([tunelib.peaking_db(f, hz, q, min(g, 0.), fs=fs)
                         for hz,q,g in bounded])
        excess = tunelib.cut_ceiling_db(f) - cuts.sum(axis=0)
        if max(excess) <= 0:
            break
        i = int(np.argmin(cuts[:, np.argmax(excess)]))
        hz,q,g = bounded[i]
        if g >= -.25:
            bounded.pop(i)
        else:
            bounded[i] = (hz, q, g+.25)
    return bounded


def refit_bounded_cuts(f, bounded, dev, band, mask, fs):
    # One pass over widths and depths, preserving centres and never
    # increasing Q. Only for single captures with no held-out labels.
    bank = list(bounded)
    def scores(b):
        d = tunelib.cascade_db(f, b, fs=fs)
        return np.array([tunelib.audibility_score(f, dev+d, band=band, mask=mask, lens=l)
                         for l in ('resolution', 'erb')])
    best = scores(bank)
    for i,(hz,q,g) in enumerate(bank):
        if g >= 0:
            continue
        for width in (q, round(q*.95,2), round(q*.9,2)):
            if width < .5:
                continue
            for gain in np.arange(g-1,g+1.01,.25):
                if not -15 <= gain <= -.5:
                    continue
                trial = bank[:i]+[(hz,width,float(gain))]+bank[i+1:]
                if bound_proposal_cuts(f,trial,fs) != trial:
                    continue
                loss = scores(trial)
                if np.all(loss < best):
                    best,bank = loss,trial
    return bank


def proposal_exceeds_limits(freqs, rows, fs, ceiling):
    if not rows:
        return False
    bank = [(r['f_hz'], r['q'], r['gain_db']) for r in rows]
    net = tunelib.cascade_db(freqs, bank, fs=fs)
    return (not np.all(np.isfinite(net)) or tunelib.deepens_past_ceiling(freqs, 0., net)
            or np.max(net) > 3.25 or (ceiling is not None and np.any(net > ceiling + .1)))


PROPOSE_FIT_BAND = (60.0, 16000.0)


def _lens_score(freqs, bands, dev_db, band, mask, fs, lens):
    """The score of dev_db with `bands` on it, about its own weighted mean level.

    Shape only: a cut that takes out a real peak also lowers the average, and
    against the level from before the cuts it was charged for that -- three
    true 6-7 dB peaks on a mid solo were written as 2-3 dB cuts. Level is a
    channel-trim decision."""
    y = dev_db + tunelib.cascade_db(freqs, bands, fs=fs)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if mask is not None:
        sel &= np.asarray(mask, dtype=bool)
    if np.any(sel):
        y = y - np.average(y[sel], weights=tunelib.audibility_weight(freqs[sel]) ** 2)
    return tunelib.audibility_score(freqs, y, band=band, mask=mask, lens=lens)


def _erb_exempt(b):
    """A bass cut is judged by the 1/6-octave view alone (tunelib.ERB_VETO_MIN_HZ)."""
    return b[2] < 0.0 and b[0] < tunelib.ERB_VETO_MIN_HZ


def _lenses_agree(freqs, bands, dev_db, band, mask, fs, notes, tol_db=0.01):
    """Two-lens agreement for a proposal fitted at the 1/6-octave resolution
    lens: drop, worst first, any band whose removal improves the ERB (timbre)
    score by more than tol_db. Resolution may find structure ERB hides; it may
    not buy it with an audible timbre loss. A cut below
    tunelib.ERB_VETO_MIN_HZ is not dropped here (a bass note is one partial)."""
    bands = list(bands)

    def erb(bb):
        return _lens_score(freqs, bb, dev_db, band, mask, fs, 'erb')
    while len(bands) > 0:
        now = erb(bands)
        gains = [-1.0 if _erb_exempt(bands[i]) else now - erb(bands[:i] + bands[i + 1:])
                 for i in range(len(bands))]
        worst = int(np.argmax(gains))
        if gains[worst] <= tol_db:
            break
        F, Q, G = bands.pop(worst)
        notes.append('dropped %.0f Hz Q%.2f %+.2f dB: it helped the 1/6-octave view but cost '
                     '%.3f dB on the ERB (timbre) view' % (F, Q, G, gains[worst]))
    return bands


def _retrim_cuts(freqs, kept, rejected, dev_db, band, mask, fs, notes, lens):
    """Re-size the kept cuts after a boost they were fitted with was parked.

    The fit sizes every band jointly. When a boost is then parked for a trial
    (or refused), the cuts beside it are deeper than what will be written can
    use: on a real capture seven cuts fitted with a parked +3 dB boost at 2 kHz
    made 1-4 kHz worse and the judge read 'regressed'. Each cut is made as
    shallow as the fitting-lens score prefers, in 0.25 dB steps: never deeper,
    F and Q untouched. A cut the score prefers gone, or that ends at 1 dB and
    is not missed, is moved to `rejected`.
    Rows are edited in place and keep the fitted depth as `fitted_gain_db`."""
    def score(bb):
        return _lens_score(freqs, bb, dev_db, band, mask, fs, lens)
    for _pass in range(3):
        moved = False
        for r in list(kept):
            if r['gain_db'] >= 0.0:
                continue
            others = [(x['f_hz'], x['q'], x['gain_db']) for x in kept if x is not r]
            best_g, best_s = r['gain_db'], score(others + [(r['f_hz'], r['q'], r['gain_db'])])
            g = r['gain_db'] + 0.25
            while g <= -1.0 + 1e-9:
                s_g = score(others + [(r['f_hz'], r['q'], g)])
                if s_g < best_s - 0.005:
                    best_g, best_s = g, s_g
                g += 0.25
            s_drop = score(others)
            # gone when the score prefers it gone, or when it is already down to
            # 1 dB and leaving it out costs nothing: that is not worth a filter
            if s_drop < best_s - 0.005 or (best_g >= -1.0 - 1e-9 and s_drop < best_s + 0.01):
                kept.remove(r)
                why = ('fitted together with a boost that is not being written: on its own this '
                       'cut does not help')
                rejected.append({'f_hz': r['f_hz'], 'q': r['q'], 'gain_db': r['gain_db'],
                                 'kind': 'cut', 'boost_gate': None, 'reason': why})
                notes.append('dropped %.0f Hz Q%.2f %+.2f dB: %s' % (r['f_hz'], r['q'], r['gain_db'], why))
                moved = True
            elif best_g != r['gain_db']:
                r.setdefault('fitted_gain_db', r['gain_db'])
                r['gain_db'] = round(float(best_g), 2)
                moved = True
        if not moved:
            break
    trimmed = [r for r in kept if 'fitted_gain_db' in r]
    if trimmed:
        notes.append('re-sized %d cut(s) that were fitted together with a boost that is not being '
                     'written (never deeper, same F and Q): %s'
                     % (len(trimmed), ', '.join('%.0f Hz %+.2f -> %+.2f dB'
                                                % (r['f_hz'], r['fitted_gain_db'], r['gain_db'])
                                                for r in trimmed)))


def _kept_set_agrees(freqs, bands, dev_db, band, mask, fs, notes, tol_db=0.01):
    """The bands that would be WRITTEN, judged as a set against writing nothing.

    The fit pairs cuts with boosts; a boost without evidence is then parked for
    a trial, and what is left was never judged on its own. If the set makes
    the 1/6-octave view worse than doing nothing, drop the band that costs it
    most and look again. If it makes the ERB view worse, do the same among the
    bands that are not bass cuts; when only bass cuts are left they are kept
    and the cost is stated (tunelib.ERB_VETO_MIN_HZ). A set that improves both
    views is returned untouched. Returns (bands, [((F, Q, G), reason), ...])."""
    bands, dropped = list(bands), []

    def score(bb, lens):
        return _lens_score(freqs, bb, dev_db, band, mask, fs, lens)
    base = {lens: score([], lens) for lens in ('resolution', 'erb')}
    while len(bands) > 0:
        over_r = score(bands, 'resolution') - base['resolution']
        over_e = score(bands, 'erb') - base['erb']
        if over_r > tol_db:
            lens, pool, why = 'resolution', list(range(len(bands))), (
                'what would be written made the 1/6-octave view worse than writing nothing: '
                'this band was fitted together with one that is not being written')
        elif over_e > tol_db:
            pool = [i for i in range(len(bands)) if not _erb_exempt(bands[i])]
            if not pool:
                notes.append('what is kept (%s) costs %.3f dB on the ERB (timbre) view: below '
                             '%.0f Hz a bass note is one partial, so the 1/6-octave view decides '
                             'a cut. The band-average bass level drops a little -- compare by ear '
                             '(ab-make) before keeping it'
                             % (', '.join('%.0f Hz %+.2f dB' % (b[0], b[2]) for b in bands),
                                over_e, tunelib.ERB_VETO_MIN_HZ))
                break
            lens, why = 'erb', ('lenses disagree: what would be written helps the 1/6-octave view '
                                'but costs the ERB (timbre) view')
        else:
            break
        now = score(bands, lens)
        worst = max(pool, key=lambda i: now - score(bands[:i] + bands[i + 1:], lens))
        F, Q, G = bands.pop(worst)
        dropped.append(((F, Q, G), why))
        notes.append('dropped %.0f Hz Q%.2f %+.2f dB: %s' % (F, Q, G, why))
    return bands, dropped


def _unstable_move(f, blocked, old, new, fs):
    if not np.any(blocked):
        return None
    def transfer(b):
        return tunelib.peaking_db(f[blocked],*b,fs=fs) if b is not None else 0.
    if np.any(transfer(new)-transfer(old)>.1):
        return 'additional gain in unstable or low-coherence region'
    if new is not None and new[1]>3:
        lo,hi = tunelib.peq_region(*new[:2])
        if np.any(blocked & (f>=lo) & (f<=hi)):
            return 'Q above 3 in unstable or low-coherence region'
    return None


def propose(args):
    """Deterministic EQ proposal: fit, gate boosts, predict. Writes nothing.

    One entry point instead of re-deriving the fitter call each session, so
    the same data always gets the same proposal. The judgment calls stay
    with the agent and the user: every band still needs a stated reason,
    per-edit confirmation, and pipeline.py plan/apply to be written."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    notes = []
    rate = getattr(args, 'dsp_rate', None)
    fs = float(rate) if rate is not None else tunelib.FS
    tunelib._validate_peq_rate(freqs, fs)
    sess = _load_session(args, freqs)
    notes.extend(sess['notes'])
    if rate is None:
        notes.append('bands modelled at %.0f Hz (P SIX MK2) because no --dsp-rate was given; '
                     'on a unit that runs at another rate a band above about 6 kHz lands up to '
                     '0.4-0.65 dB differently -- pass the CONFIRMED rate' % tunelib.FS)
    band = tuple(args.fit_band) if args.fit_band else PROPOSE_FIT_BAND
    covered = freqs[sess['support']]
    clipped = (max(band[0], float(covered[0])), min(band[1], float(covered[-1])))
    if clipped != band:
        if clipped[1] <= clipped[0]:
            raise ValueError('fit band %g-%g Hz lies wholly outside the measured/trusted range '
                             '%.0f-%.0f Hz' % (band[0], band[1], covered[0], covered[-1]))
        notes.append('fit band narrowed from %g-%g Hz to %.0f-%.0f Hz: only measured%s bins '
                     'may be corrected' % (band[0], band[1], clipped[0], clipped[1],
                                           ', gate-trusted' if sess['gate_floor_hz'] else ''))
        band = clipped
    solo_band = bool(args.fit_band) and _outside_anchor(band)
    if solo_band:
        # Fitting one driver's passband: the 300-3000 Hz anchor sits in its
        # stopband and would read the whole passband as one level error.
        anchor = _band_anchor(freqs, sess, band)
        notes.append('fit band lies outside the %.0f-%.0f Hz session anchor: level anchored '
                     'inside %.0f-%.0f Hz instead (%+.1f dB) -- shape, not loudness, is judged '
                     'here; set the channel level separately' % (SESSION_ANCHOR_BAND + band
                                                                 + (anchor - sess['anchor'],)))
        sess['anchor'] = anchor
        sess['dev_db'] = sess['basis_db'] - (sess['target_db'] + anchor)
    shelf_check, shelf_preview = None, False
    if not solo_band:
        shelf_check = tunelib.high_shelf_check(freqs, sess['dev_db'], band=band, mask=sess['mask'],
                                               conf=sess['conf'], fs=fs)
        if shelf_check['verdict'] == 'level_trim':
            _route_level_trim(freqs, sess['dev_db'], shelf_check, band, sess['mask'], sess['conf'], fs,
                              args.max_bands, getattr(args, 'lens', 'resolution'))
        note = _shelf_note(shelf_check)
        if note:
            notes.append(note)
        if getattr(args, 'shelf_first', False):
            if shelf_check['verdict'] != 'shelf_first':
                notes.append('--shelf-first ignored: the shelf check did not call for a shelf (%s)'
                             % shelf_check['verdict'])
            else:
                # PREVIEW: fit the PEQ on the response as predicted with the shelf in place.
                hs = shelf_check['high_shelf']
                shelf_db = tunelib.high_shelf_db(freqs, hs['f_hz'], hs['q'], hs['gain_db'], fs)
                sess['basis_db'] = sess['basis_db'] + shelf_db
                sess['dev_db'] = sess['dev_db'] + shelf_db
                if sess['aligned'] is not None:
                    sess['aligned'] = sess['aligned'] + shelf_db[None, :]
                shelf_preview = True
                notes.append('PREVIEW ONLY (--shelf-first): everything below was fitted on the response '
                             'as PREDICTED with the shelf in place. Do not write these bands: write the '
                             'shelf alone, re-capture, and run propose on the new capture')
    mask, conf, dev_db = sess['mask'], sess['conf'], sess['dev_db']
    evidence_kw, evidence = audible.fitting_evidence(args, freqs, sess)
    partner_db = evidence.pop('partner_db', None)

    tilt = None
    if not solo_band:
        tilt = _rta_tilt(freqs, sess, notes, refuse=True,
                         accept=getattr(args, 'accept_tilt', False),
                         solo=bool(args.fit_band) and _narrow_band(band))
    mmm = sess['capture'] == 'mmm'
    unit = 'run' if mmm else 'position'
    lens = getattr(args, 'lens', 'resolution')
    # A boost refused early is looked at again after the cuts only where the captures
    # can tell a fillable dip from a cancellation (the boost gate further down).
    qkw = {'lens': lens, 'boost_q_max': BOOST_Q_MAX,
           'boost_retry': sess['measurement_phase'] is not None or _fillable_bins(args, freqs)}
    if mmm and sess['repeatability'] is None:
        qkw['q_lim'] = (0.5, MMM_SINGLE_RUN_Q_MAX)
        notes.append('one MMM run: filters are kept broad (Q <= %g) -- a narrower feature '
                     'needs a repeat run to show it is real' % MMM_SINGLE_RUN_Q_MAX)
    if mmm:
        qkw['local_cut_gate_db'] = MMM_LOCAL_CUT_GATE_DB
    qkw.update(evidence_kw)
    held_out = None
    band_validation = {}
    groups = _sitting_groups(args, sess, notes)
    if sess['aligned'] is not None and sess['aligned'].shape[0] >= 3 and (
            groups is None or len(set(groups)) >= 3):
        deviations = sess['aligned'] - (sess['target_db'] + sess['anchor'])
        # Leave-one-position-out: the proposal must help positions it was not
        # fitted on (tunelib.held_out_band_validation). Its final fit IS the
        # proposal, so validation and proposal cannot drift apart.
        held_out = tunelib.held_out_band_validation(
            freqs, deviations, band, mask=mask, conf=conf,
            fitter_kwargs=dict({'n_bands_max': args.max_bands}, **qkw), groups=groups, fs=fs)
        bands = [(r['f_hz'], r['q'], r['gain_db']) for r in held_out['bands']]
        band_validation = {(r['f_hz'], r['q'], r['gain_db']): r for r in held_out['bands']}
        fit_report = {'held_out_verdict': held_out['verdict'],
                      'median_held_out_gain_db': held_out['median_held_out_gain_db'],
                      'worst_held_out_gain_db': held_out['worst_held_out_gain_db']}
        if held_out['verdict'] == 'not_validated':
            notes.append('held-out validation FAILED: refitted without each %s in '
                         'turn, the proposal did not reliably help the %s left out -- '
                         'treat every band as unconfirmed until more %ss agree'
                         % (unit, unit, unit))
    elif sess['aligned'] is not None:
        deviations = sess['aligned'] - (sess['target_db'] + sess['anchor'])
        bands, fit_report = tunelib.fit_peq_robust(
            freqs, deviations, band, n_bands_max=args.max_bands,
            mask=mask, conf=conf, fit_smoothed=True, fs=fs, **qkw)
        if groups is None and mmm:
            notes.append('two MMM runs: fitted jointly; their repeatability (%.2f dB) is the '
                         'resolution any re-measure must beat' % sess['repeatability']['noise_db'])
        elif groups is None:
            notes.append('two positions: fitted jointly, but held-out validation needs 3+ '
                         'positions, so no band carries a generalisation check')
    else:
        deviations = None
        bands, fit_report = tunelib.fit_peq(
            freqs, dev_db, band, n_bands_max=args.max_bands, mask=mask, fit_smoothed=True,
            cut_seed_retry=mmm, fs=fs, conf=conf, **qkw)
        if mmm:
            notes.append('one MMM run: already a spatial average, so the fit is not chasing '
                         'one mic spot -- capture the same tune a second time to measure '
                         'repeatability, which verification and mmm-compare need')
        else:
            notes.append('single position: the fit cannot tell a real feature from '
                         'a seat-specific one, and held-out validation needs 3+ '
                         'positions -- capture them (or MMM) before trusting narrow bands')
    if not band_validation:
        # (the 3+ position path keeps its bands: each carries its own held-out record)
        bands, merges = tunelib.merge_near_duplicates(freqs, bands, fs=fs)
        for m in merges:
            notes.append('merged two near-identical bands (%s) into %.1f Hz Q%.2f %+.2f dB: the '
                         'same response within %.2f dB in one slot, and judged as the one change it is'
                         % (' and '.join('%.1f Hz Q%.2f %+.2f dB' % tuple(b) for b in m['from']),
                            m['to'][0], m['to'][1], m['to'][2], m['max_difference_db']))
    bounded, too_deep = bound_proposal_cuts(freqs, bands, fs), []
    if list(map(tuple,bands)) != bounded:
        notes.append('Reduced cuts to respect combined depth limits.')
        if band_validation:
            # Never transfer held-out evidence to an untested edit, and never
            # lose the cut without a word: it is usually the biggest peak.
            too_deep = [(b, next((x for x in bounded if tuple(x[:2]) == tuple(b[:2])), None))
                        for b in bands if b not in bounded]
            bands = [b for b in bands if b in bounded]
        elif deviations is None:
            bands = refit_bounded_cuts(freqs, bounded, dev_db, band, mask, fs)
        else:
            bands = bounded
    bands, stacked = tunelib.limit_stacked_boosts(freqs, bands, band=band, dev_db=dev_db, fs=fs)
    bands, limited = audible.enforce_ceiling(freqs, bands, evidence_kw.get('boost_ceiling_db'), fs=fs)
    if lens == 'resolution':
        bands = _lenses_agree(freqs, bands, dev_db, band, mask, fs, notes)

    gate = {}
    has_boost = any(g > 0 for _f, _q, g in bands)
    if sess['measurement_phase'] is not None and has_boost:
        try:
            _trust, fields = _phase_fields(args, freqs, sess)
            rows, _summary = tunelib.gate_boost_bands(fields, bands, fs=fs)
            gate = {(r['f_hz'], r['q'], r['gain_db']): r['verdict'] for r in rows}
            if fields['mad_floored']:
                notes.append('boost gate ran on a trace too smooth to support it -- '
                             're-export WITHOUT smoothing before trusting it')
            elif _smoothing_note(sess):
                notes.append(_smoothing_note(sess))
        except ValueError as exc:
            notes.append('boost gate skipped: %s' % exc)
    elif has_boost and _cancel_checks(args, freqs):
        cancel = _cancel_checks(args, freqs)
        for F, Q, G in bands:
            if G > 0:
                gate[(float(F), float(Q), float(G))] = _cancel_verdict(freqs, cancel, F, Q)
        notes.append('no phase: boosts were checked against %d measured pair(s) instead -- '
                     'a boost into a dip the pair creates together (measured sum below the '
                     'power sum of its halves) is BLOCKed' % len(cancel))
    elif has_boost and mmm:
        notes.append('boosts are UNGATED: an MMM capture has no phase. Give --cancel-check '
                     'LEFT RIGHT BOTH (and SUB MIDS SUB+MIDS), captured at one playback level, '
                     'to check them for cancellation from magnitude alone')
    elif has_boost:
        notes.append('boosts are UNGATED: no phase column in --measurement, so the '
                     'boost gate could not check them for cancellation '
                     '(methodology.md §The boost gate)')

    gcheck = None
    if args.session_tune:
        gcheck = guard_check(load_guards(args.session_tune, notes), args.channels, freqs, fs=fs)
        if gcheck is None:
            notes.append('no vehicle guards recorded in the session file for %s'
                         % args.session_tune)
    kept, rejected, needs_trial = [], [], []
    for F, Q, G in bands:
        tunelib.validate_peq_band(F, Q, G)
        verdict = gate.get((float(F), float(Q), float(G)))
        row = {'f_hz': F, 'q': Q, 'gain_db': G,
               'kind': 'boost' if G > 0 else 'cut', 'boost_gate': verdict}
        why = _unstable_move(freqs,sess['low_authority'],None,(F,Q,G),fs)
        if why:
            rejected.append(dict(row,reason=why))
            continue
        validation = band_validation.get((F, Q, G))
        if validation:
            for key in ('confidence', 'action', 'stability', 'held_out_help',
                        'median_held_out_gain_db', 'worst_held_out_dig_db'):
                row[key] = validation[key]
            if validation['action'] == 'DO NOT APPLY':
                row['reason'] = ('held-out validation: refitted without each position in '
                                 'turn, this band did not reliably come back or did not help '
                                 'the position left out -- it is fitted to particular seats')
                rejected.append(row)
                continue
        why = gcheck(F, Q, G) if gcheck else None
        if why:
            row['reason'] = 'vehicle guard: %s' % why
            rejected.append(row)
            continue
        if verdict == 'BLOCK':
            row['reason'] = ('boost gate BLOCK: the dip is a cancellation (phase-anomalous, or '
                             'the pair sums below its power sum); gain would be eaten')
            rejected.append(row)
            continue
        if verdict == 'WARN':
            row['caution'] = 're-measure with the mic moved ~10 cm before proposing this boost'
        if mmm:
            support_v = tunelib.mmm_change_support(
                freqs, tunelib.peaking_db(freqs, F, Q, G, fs=fs), tunelib.peq_region(F, Q),
                sess['repeatability'])
            row['repeatability'] = support_v
            if support_v['status'] == 'below_repeatability':
                row['reason'] = ('smaller than the repeat-capture variation where it acts '
                                 '(%.2f vs %.2f dB): a re-capture could not confirm it'
                                 % (support_v['local_change_db'],
                                    support_v['local_resolution_db']))
                rejected.append(row)
                continue
            if G > 0 and verdict is None:
                row['reason'] = ('boost with no cancellation evidence (no phase, no '
                                 '--cancel-check): write it ALONE, re-capture, and keep it '
                                 'only if pipeline.py verify confirms it')
                needs_trial.append(row)
                continue
        kept.append(row)
    for (F, Q, G), limited_cut in too_deep:
        row = {'f_hz': F, 'q': Q, 'gain_db': G, 'kind': 'cut', 'boost_gate': None}
        why = 'too deep together with the other cuts here'
        if limited_cut:
            why = (gcheck(*limited_cut) if gcheck else None) or _unstable_move(
                freqs, sess['low_authority'], None, limited_cut, fs)
        if why:
            rejected.append(dict(row, reason=why))
            continue
        needs_trial.append(dict(row, gain_db=limited_cut[2], fitted_gain_db=G, reason=(
            'a real peak, but the fitted %+.2f dB goes past the combined depth limit. This shallower cut was '
            'not checked against the %ss left out: write it alone, re-capture, and keep it if pipeline.py '
            'verify confirms it' % (G, unit))))
    for F, Q, G in stacked:
        rejected.append({'f_hz': F, 'q': Q, 'gain_db': G, 'kind': 'boost', 'boost_gate': None,
                         'reason': 'stacks on another boost past the +3 dB boost limit: the fit '
                                   'was filling one dip with several bands'})
    for F, Q, G in limited:
        rejected.append({'f_hz': F, 'q': Q, 'gain_db': G, 'reason': 'exceeds measured additional-gain ceiling'})
    written_dev = dev_db
    if shelf_check and shelf_check.get('route') == 'level_trim_first':
        _hold_for_trim(freqs, kept, needs_trial, _trim_corner_hz(shelf_check), fs)
        written_dev = dev_db + _trim_db(freqs, shelf_check, fs)      # the trim goes in first
    if kept and any((r.get('gain_db') or 0.0) > 0.0 for r in needs_trial + rejected):
        _retrim_cuts(freqs, kept, rejected, written_dev, band, mask, fs, notes, lens)
    if lens == 'resolution' and kept:
        # What would actually be WRITTEN is judged as a set: a boost parked for a
        # trial is not part of it, and its partner cut was never judged alone.
        agreed, dropped = _kept_set_agrees(freqs, [(r['f_hz'], r['q'], r['gain_db']) for r in kept],
                                           written_dev, band, mask, fs, notes)
        for (F, Q, G), why in dropped:
            rejected.append({'f_hz': F, 'q': Q, 'gain_db': G, 'kind': 'cut' if G < 0 else 'boost',
                             'boost_gate': None, 'reason': why})
        kept = [r for r in kept if (r['f_hz'], r['q'], r['gain_db']) in set(agreed)]
    unstable = sess['low_authority']
    if np.any(unstable):
        for row in list(kept):
            why = _unstable_move(freqs,unstable,None,(row['f_hz'],row['q'],row['gain_db']),fs)
            if why:
                kept.remove(row)
                rejected.append(dict(row,reason=why))
        while kept and np.any(tunelib.cascade_db(freqs[unstable],[
                (r['f_hz'],r['q'],r['gain_db']) for r in kept],fs=fs)>.1):
            row = max(kept,key=lambda r:r['gain_db'])
            kept.remove(row)
            rejected.append(dict(row,reason='combined gain in unstable region'))
    if evidence.get('midbass',{}).get('block_lift'):
        # Recheck after all removals. A rejected cut can expose a boost.
        blocked = evidence['midbass']['band']
        ix = (freqs>=blocked[0]) & (freqs<=blocked[1])
        for row in list(kept)+list(needs_trial):
            if row['gain_db'] > 0 and max(tunelib.peaking_db(
                    freqs[ix],row['f_hz'],row['q'],row['gain_db'],fs=fs)) > .1:
                (kept if row in kept else needs_trial).remove(row)
                rejected.append(dict(row,reason='midbass evidence blocks lift'))
        while kept and max(tunelib.cascade_db(freqs[ix],[
                (r['f_hz'],r['q'],r['gain_db']) for r in kept],fs=fs))>.1:
            row = max(kept,key=lambda r:r['gain_db'])
            kept.remove(row)
            rejected.append(dict(row,reason='combined lift exceeds midbass guard'))
    # Removing a cut may expose a refused boost, so veto the entire
    # interacting proposal instead of silently dropping one filter.
    if proposal_exceeds_limits(freqs, kept, fs, evidence_kw.get('boost_ceiling_db')):
        rejected.extend(dict(r, reason='final cascade exceeds cut or boost ceiling') for r in kept)
        kept.clear()
    final = [(r['f_hz'], r['q'], r['gain_db']) for r in kept]

    eq = tunelib.cascade_db(freqs, final, fs=fs)
    smoothed_before = tunelib.erb_smooth(freqs, dev_db)
    smoothed_after = tunelib.erb_smooth(freqs, dev_db + eq)
    for row in kept:
        i = int(np.argmin(np.abs(freqs - row['f_hz'])))
        row['predicted_deviation_db'] = {'before': round(float(smoothed_before[i]), 2),
                                         'after': round(float(smoothed_after[i]), 2)}
    prediction = {
        'score_before_db': round(tunelib.audibility_score(
            freqs, dev_db, band=band, mask=mask, conf=conf), 3),
        'score_after_db': round(tunelib.audibility_score(
            freqs, dev_db + eq, band=band, mask=mask, conf=conf), 3),
        'max_cascade_boost_db': round(float(np.max(eq)), 2) if final else 0.0,
    }
    if lens == 'resolution':
        prediction['resolution_score_before_db'] = round(tunelib.audibility_score(
            freqs, dev_db, band=band, mask=mask, conf=conf, lens='resolution'), 3)
        prediction['resolution_score_after_db'] = round(tunelib.audibility_score(
            freqs, dev_db + eq, band=band, mask=mask, conf=conf, lens='resolution'), 3)
    if deviations is not None:
        prediction['position_scores_before_db'] = [
            round(tunelib.audibility_score(freqs, d, band=band), 3) for d in deviations]
        prediction['position_scores_after_db'] = [
            round(tunelib.audibility_score(freqs, d + eq, band=band), 3) for d in deviations]
    if not final and not any(r.get('hold') for r in needs_trial):
        notes.append('no band earned its place: nothing here is both fixable and '
                     'worth a filter -- stopping is a valid outcome')
    support = sess['support']
    # A band-limited solo's region below the fit band is its stopband, not a
    # deviation; and its low end says nothing about the system's bass balance.
    below = [] if solo_band else _find_regions(
        freqs, np.where(support & (freqs < band[0]), dev_db, 0.0), 2.0)
    if below:
        notes.append('deviation below the fit band (%s) was NOT considered -- for the sub '
                     'region run propose again with --fit-band on the sub measurement, or treat '
                     'it as a level question (bass_balance)'
                     % ', '.join('%.0f-%.0f Hz %+.1f dB' % (r['f_lo'], r['f_hi'], r['peak_db'])
                                 for r in below))
    balance = None if solo_band else tunelib.bass_balance(freqs, dev_db, support)
    note = _bass_note(balance) if balance else None
    if note:
        notes.append(note)
    treble = None if solo_band else tunelib.treble_balance(freqs, dev_db, support)
    decided = bool(shelf_check and shelf_check['verdict'] != 'not_needed')
    for note in ((None if decided else _treble_note(treble), _both_ends_note(balance, treble))
                 if treble else ()):
        if note:
            notes.append(note)
    if final:
        prediction['loudness_change_db'] = round(loudness.equal_loudness_change_db(
            freqs[support], sess['basis_db'][support], (sess['basis_db'] + eq)[support], programme=getattr(args, 'programme', 'pink')), 2)
        # the pre-1.30 figure (a weighted power sum): kept so an old A/B can be read
        prediction['level_change_energy_db'] = round(tunelib.loudness_change_db(
            freqs[support], sess['basis_db'][support], (sess['basis_db'] + eq)[support]), 2)

    margin = max(0.5, 2 * (sess['repeatability'] or {}).get('noise_db', 0.0))
    judged = sess['support'] & (freqs >= band[0]) & (freqs <= band[1])
    # Shape is judged, as in _lens_score: the after-curve is moved back by what
    # the bands did to the anchor band's level (one driver: the fit band's).
    level = judged if solo_band else (judged & (freqs >= SESSION_ANCHOR_BAND[0])
                                      & (freqs <= SESSION_ANCHOR_BAND[1]))
    level = level if np.any(level) else judged
    level_move = (float(np.median((written_dev + eq)[level]) - np.median(written_dev[level]))
                  if np.any(level) else 0.0)
    judgement = judging.scorecard(freqs, written_dev, written_dev + eq - level_move, judged, margin)
    if judgement['verdict'] == 'regressed' and judgement['shape_review']['worst_change'] < 0.0:
        # Taking peaks out of the anchor band also moves the anchor, and an untouched
        # treble or bass error then reads bigger than it was. The level is the user's
        # to set, so a set with a better shape is only 'regressed' if it is at every
        # level between the two.
        for part in (0.5, 0.0):
            again = judging.scorecard(freqs, written_dev, written_dev + eq - part * level_move, judged, margin)
            if again['verdict'] != 'regressed':
                judgement, level_move = again, part * level_move
                break
    judgement['level_change_removed_db'] = round(level_move, 2)
    if partner_db is not None:
        judgement['partner_balance'] = audible.partner_guard(freqs, dev_db, partner_db, eq, sess['support'])
        if judgement['partner_balance']['status'] == 'regressed':
            judgement['verdict'] = 'regressed'
    judgement['junction_guard'] = audible.junction_guard(args, final, probe)
    if judgement['junction_guard']['status'] == 'hold_for_review':
        judgement['verdict'] = 'regressed'
    judgement['evidence'] = evidence
    judgement['predicted_not_measured'] = True
    judgement['additional_peq_peak_gain_db'] = round(float(np.max(eq)), 3)
    judgement['headroom_status'] = 'unknown: full existing chain, routing and levels required'
    judgement['apply_recommendation'] = ('hold_for_review' if judgement['verdict'] == 'regressed' else 'review_bands')
    if shelf_preview and judgement['verdict'] != 'regressed':
        judgement['apply_recommendation'] = 'shelf_then_remeasure'
    elif (shelf_check or {}).get('route') == 'level_trim_first' and judgement['verdict'] != 'regressed':
        judgement['apply_recommendation'] = 'level_trim_then_remeasure'
    if judgement['verdict'] == 'regressed':
        notes.append('judging regression veto: hold this proposal; a regional or score-component loss exceeds the margin')
    return {
        'judging': judgement,
        'bass_notes': judging.bass_notes(freqs, dev_db, support & (freqs >= band[0]) & (freqs <= band[1]), eq),
        'meta': {'measurement_file': args.measurement,
                 'positions_used': len(sess['positions_db']),
                 'sittings_used': None if groups is None else len(set(groups)),
                 'deviation_source': sess['deviation_source'],
                 'fit_band_hz': list(band),
                 'capture': _capture_report(sess, tilt),
                 'gate_floor_hz': (round(sess['gate_floor_hz'], 1)
                                   if sess['gate_floor_hz'] else None),
                 'duplicate_positions': sess['duplicates'],
                 'anchor_offset_db': round(float(sess['anchor']), 2),
                 'voicing_applied': sess['voice_knobs'] or None,
                 'dsp_sample_rate_hz': None if rate is None else fs,
                 'prediction_sample_rate_hz': fs},
        'tilt': {'measured': tunelib.measure_tilt(freqs, sess['basis_db']),
                 'target': tunelib.measure_tilt(freqs, sess['target_db'])},
        'proposal': dict({'bands': kept, 'rejected': rejected, 'needs_trial': needs_trial},
                         **({'preview_only': True, 'shelf': shelf_check['high_shelf']}
                            if shelf_preview else {})),
        'shelf_check': shelf_check,
        'bass_balance': balance,
        'held_out_validation': None if held_out is None else {
            'verdict': held_out['verdict'], 'folds': held_out['folds'],
            'median_held_out_gain_db': held_out['median_held_out_gain_db'],
            'worst_held_out_gain_db': held_out['worst_held_out_gain_db']},
        'prediction': prediction,
        'fitter': {k: v for k, v in fit_report.items()
                   if isinstance(v, (int, float, bool, str))},
        'notes': notes,
        'predicted_not_measured': True,
        'next_step': ('present each band with its reason and predicted before/after; '
                      'write only user-confirmed bands via pipeline.py plan/apply, '
                      'then re-measure'),
    }


def _slots_needed(chans, channels, bands):
    """{channel: proposed bands it must hold}. A band goes on every channel whose
    crossover passes its frequency (high-pass <= f <= low-pass)."""
    need = {c: 0 for c in channels}
    for b in bands:
        for c in channels:
            if (chans[c]['hp_hz'] or 0.0) <= b['f_hz'] <= (chans[c]['lp_hz'] or float('inf')):
                need[c] += 1
    return need


def _fit_to_free_slots(args, report):
    """Refit with a smaller band budget until every proposed band has a free
    middle PEQ slot on each channel that plays it. Never raises the budget:
    more bands than --max-bands are not asked for. Returns (report, args) --
    args carry the budget used, so the shelf preview fits to it as well."""
    chans = afpx.channels(afpx.decode(args.slots_from))
    channels = list(args.channels) if args.channels else list(range(len(chans)))
    for c in channels:
        if not 0 <= c < len(chans):
            raise ValueError('channel %d is not in %s (0..%d)' % (c, args.slots_from, len(chans) - 1))
    free = {c: int(chans[c]['free_middle_slots']) for c in channels}
    asked = args.max_bands
    while True:
        bands = report['proposal']['bands']
        need = _slots_needed(chans, channels, bands)
        short = [c for c in channels if need[c] > free[c]]
        # fewer bands cannot help a channel with no free slot at all: keep the proposal and say so
        if not short or len(bands) <= 1 or any(free[c] == 0 for c in short):
            break
        args = argparse.Namespace(**dict(vars(args), max_bands=len(bands) - 1))
        report = propose(args)
    report['slot_check'] = {
        'tune': args.slots_from, 'afpx_sha256': _sha256_file(args.slots_from),
        'rule': 'a band goes on every channel whose crossover passes its frequency',
        'channels_counted': 'given' if args.channels else 'all channels of the tune',
        'max_bands_asked': asked, 'max_bands_used': args.max_bands,
        'writable': not short,
        'channels': [{'channel': c, 'role': chans[c]['inferred_role'],
                      'passband_hz': [chans[c]['hp_hz'], chans[c]['lp_hz']],
                      'free_middle_slots': free[c], 'bands_here': need[c]} for c in channels],
    }
    graphic = afpx.graphic_note([chans[c] for c in channels])
    if graphic:
        report['notes'].append(graphic)
    tight = ', '.join('ch%d %d free' % (c, free[c]) for c in channels
                      if free[c] < asked and any(_slots_needed(chans, [c], [b])[c] for b in bands))
    if short:
        report['notes'].append('not writable as it stands: %s %s too few free PEQ slots for the bands '
                               'it plays (slot_check) -- free slots, or use refine, which re-fits the '
                               'bands already there' % (', '.join('ch%d' % c for c in short),
                                                        'has' if len(short) == 1 else 'have'))
    elif args.max_bands < asked:
        report['notes'].append('fitted to the free PEQ slots of %s (%s): --max-bands %d instead of %d, so '
                               'every band has a slot on each channel that plays it'
                               % (os.path.basename(args.slots_from), tight or 'see slot_check',
                                  args.max_bands, asked))
    if not args.channels:
        report['notes'].append('slot_check counts every channel of the tune; pass --channels to count only '
                               'the ones this EQ goes on')
    return report, args


def propose_cmd(args):
    """`pipeline.py propose`: propose(), plus -- where its shelf check calls for
    a shelf -- the PEQ that would follow that shelf, as shelf_check['then_peq'].

    That second fit runs on the response as PREDICTED with the shelf in place,
    so it is a preview and nothing in it may be written. It is there so the
    choice between "the bands alone, now" and "the shelf, a re-capture, then
    bands" comes with the predicted result of each, without anyone having to
    know that --shelf-first exists.

    The two routes are two candidates, and they are judged the way this report
    judges any candidate (judging.scorecard): shelf first costs one more
    filter and one more capture session, so it is called the better route only
    where shelf-then-PEQ is predicted closer to the target than the PEQ alone
    by MORE than the report's own margin (0.5 dB, or twice the measured
    repeatability when that is larger). Inside the margin the routes tie and
    the simpler one, the PEQ alone, stands. A decision margin, not an
    audibility limit.

    With --slots-from, the proposal is first fitted to the PEQ slots the tune
    has free (_fit_to_free_slots), and the shelf preview uses that budget too.

    propose() itself is unchanged: the benchmark and the held-out tests call
    it directly."""
    report = propose(args)
    if getattr(args, 'slots_from', None):
        report, args = _fit_to_free_slots(args, report)
    check = report.get('shelf_check')
    if not check or check['verdict'] != 'shelf_first' or getattr(args, 'shelf_first', False):
        return report
    try:
        preview = propose(argparse.Namespace(**dict(vars(args), shelf_first=True)))
    except (ValueError, ArithmeticError, LookupError) as exc:
        # the preview is advice on top of a proposal that already stands: its failure must not cost the report
        report['notes'].append('the PEQ that would follow the shelf could not be previewed (%s: %s)'
                               % (type(exc).__name__, exc))
        return report
    if not preview['proposal'].get('preview_only'):
        return report

    def slim(rows):
        return [{k: b[k] for k in ('f_hz', 'q', 'gain_db', 'kind') if k in b} for b in rows]
    alone = report['prediction']['score_after_db']
    after_shelf = preview['prediction']['score_after_db']
    gain = round(alone - after_shelf, 3)
    margin = float(report['judging']['margin_db'])
    before = _shelf_note(check)
    check['then_peq'] = {
        'preview_only': True,
        'bands': slim(preview['proposal']['bands']),
        'needs_trial': slim(preview['proposal']['needs_trial']),
        'target_error_db': {'now': check['score_db']['now'], 'peq_alone': alone,
                            'shelf_alone': preview['prediction']['score_before_db'],
                            'shelf_then_peq': after_shelf},
        'gain_over_peq_alone_db': gain,
        'margin_db': margin,
        'route': 'shelf_first' if gain > margin else 'peq_alone',
    }
    note = _shelf_note(check, check['then_peq'])
    if before in report['notes']:
        report['notes'][report['notes'].index(before)] = note
    else:
        report['notes'].append(note)
    return report


def source_audit(args):
    """Is the signal ENTERING the DSP level-independent? (roadmap item 01)

    Everything else in this skill assumes it is. Nothing else can check."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    traces, levels, notes = [], [], []
    for spec in args.at:
        path, _, lvl = spec.partition('=')
        if not lvl:
            raise ValueError('--at wants PATH=DB (the volume setting in dB '
                             'relative to your reference), got %r' % spec)
        f, s, _ph, _c = measure.load_text_export(path)
        traces.append(measure.resample_log(f, s, freqs))
        levels.append(float(lvl))

    audit = tunelib.source_level_audit(freqs, traces, levels,
                                       electrical=bool(args.electrical))
    report = {'meta': {'traces': len(traces), 'commanded_db': levels,
                       'capture': 'electrical' if args.electrical else 'acoustic'},
              'verdict': audit['verdict'],
              'attribution': audit['attribution'],
              'steps': [], 'notes': list(audit['notes'])}
    for step, spec in zip(audit['steps'], args.at):
        row = {k: step[k] for k in
               ('index', 'measured_db', 'tracking_error_db', 'max_shape_db', 'verdict')}
        row['file'] = spec.split('=')[0]
        row['shape_regions'] = _find_regions(freqs, step['shape_delta_db'],
                                             args.shape_flag_db)
        report['steps'].append(row)

    ref = traces[audit['reference_index']]
    report['bandwidth'] = tunelib.source_bandwidth_limits(freqs, ref)
    if report['bandwidth']['low_hz']:
        notes.append('source is already down 6 dB by %.0f Hz -- output EQ cannot '
                     'recover what the source does not send'
                     % report['bandwidth']['low_hz'])
    report['notes'].extend(notes)
    return report


def stage_drift(reports):
    # Compare the same bands with the same kind of usable cues at every position.
    by_band = [{(b['f_lo'],b['f_hi']): b for b in r['bands']} for r in reports]
    rows, levels = [], []
    for key in sorted(set.intersection(*(set(d) for d in by_band))):
        group = [d[key] for d in by_band]
        ild = [b.get('ild_db') for b in group]
        if all(x is not None for x in ild):
            levels.append(dict(band_hz=key, left_minus_right_db=ild,
                               range_db=round(max(ild)-min(ild),3)))
        if len({b['time_cue_used'] for b in group}) != 1:
            continue
        pulls = [b['pull'] for b in group]
        rows.append(dict(band_hz=key, pulls=pulls, range=round(max(pulls)-min(pulls),4),
                         time_cue_used=group[0]['time_cue_used']))
    return dict(status='advisory' if rows else 'missing_evidence', bands=rows,
                level_drift=levels,
                max_change=max((r['range'] for r in rows),default=None))


def imaging(args):
    """Where does the image sit, as a function of frequency? (roadmap item 04)"""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    left = measure.load_complex(args.solo_l, freqs, require_phase=False)
    right = measure.load_complex(args.solo_r, freqs, require_phase=False)
    support = left['support'] & right['support']
    if not np.any(support):
        raise ValueError('the two solo exports share no measured frequency range')
    # Bands outside the shared measured range must not be read; band_itd_ild
    # skips any band left with too few finite bins.
    left_db = np.where(support, left['db'], np.nan)
    right_db = np.where(support, right['db'], np.nan)

    notes = []
    lp = rp = None
    if left['phase_deg'] is not None and right['phase_deg'] is not None:
        refusal = measure.shared_timing_problem(left, right)
        if refusal:
            notes.append('TIME cue dropped: %s. Only level differences were used.' % refusal)
        else:
            phase_ok = support & left['phase_support'] & right['phase_support']
            lp = np.where(phase_ok, left['phase_deg'], np.nan)
            rp = np.where(phase_ok, right['phase_deg'], np.nan)
            if not np.all(phase_ok[support]):
                notes.append('TIME cue limited to %.0f Hz and below: %s'
                             % (freqs[phase_ok][-1] if np.any(phase_ok) else 0.0,
                                measure.unwrap_problem(left, right)))
            unstated = measure.timing_unstated(left, right)
            if unstated:
                notes.append(_unstated_note(unstated))
    else:
        notes.append('no phase column in one or both solo exports -- the TIME cue '
                     'is unavailable, so only level differences were used. Any '
                     'arrival-time difference between the sides is missing from '
                     'this prediction')

    emma = getattr(args, 'bands', 'default') == 'emma'
    rows = (tunelib.band_itd_ild(freqs, left_db, right_db, lp, rp,
                                 bands=tunelib.EMMA_IMAGING_BANDS) if emma
            else tunelib.band_itd_ild(freqs, left_db, right_db, lp, rp))
    pull = tunelib.image_pull(rows)
    if pull['verdict'] == 'smeared':
        notes.append('image position disagrees across frequency -- one delay or trim '
                     'cannot fix this; see methodology.md §Image position is '
                     'frequency-dependent')
    elif pull['verdict'] == 'pulled':
        notes.append('image sits consistently off-centre -- this IS the case a '
                     'delay or level trim addresses (see centre_steering)')
    if pull.get('phase_split'):
        notes.append('left and right are out of phase with each other beyond what their arrival '
                     'times explain: %s. Level and timing can read centred while there is no solid '
                     'phantom centre. About 180 degrees in every band is one side inverted (check '
                     'polarity and wiring); about 90 degrees in some bands is a one-sided all-pass, '
                     'Phase setting or crossover difference. A delay or trim does not fix this'
                     % ', '.join('%.0f-%.0f Hz %+.0f deg' % (b['f_lo'], b['f_hi'], b['phase_offset_deg'])
                                 for b in pull['phase_split']))
    report = {'meta': {'solo_l': args.solo_l, 'solo_r': args.solo_r,
                       'phase_available': lp is not None,
                       'convention': 'positive = image pulls LEFT (left leads or is louder)',
                       'model': 'inter-channel: ~1 ms or ~16 dB = full shift, cues trade'},
              'verdict': pull['verdict'],
              'spread': pull['spread'], 'mean_pull': pull['mean_pull'],
              'phase_split': pull.get('phase_split', []),
              'cue_split': pull.get('cue_split', []),
              'bands': pull['bands'], 'notes': notes}
    if emma:
        instruments = dict(zip(tunelib.EMMA_IMAGING_BANDS, tunelib.EMMA_IMAGING_INSTRUMENTS))
        for band in report['bands']:
            band['instrument'] = instruments[(band['f_lo'], band['f_hi'])]
        report['meta']['emma_edition'] = 2026
        notes.append('instrument ranges follow the 2026 SQ judgebook: position tracks 2-6, '
                     'focus tracks 7-11. These overlapping ranges are diagnostic summaries, '
                     'not isolated test bands or predictions of judging points. A broad-band '
                     'average can hide opposing pulls: also inspect the default frequency '
                     'bands and listen to the actual tracks. MMM supplies level cues only.')
    near_side = getattr(args, 'near_side', None)
    if near_side:
        report['centre_steering'] = tunelib.centre_steering(rows, near_side)
    if getattr(args,'position',None):
        import stereo_pan
        from argparse import Namespace
        paths = [args.solo_l,args.solo_r]+[p for pair in args.position for p in pair]
        _independent_capture_paths(paths)
        stereo_pan.distinct(paths)
        extra = [imaging(Namespace(**dict(vars(args),solo_l=l,solo_r=r,position=None)))
                 for l,r in args.position]
        report['other_positions'] = extra
        report['stage_drift'] = stage_drift([report]+extra)
    return report


def _unstated_note(paths):
    return ('%s: the header does not say whether a timing reference was used -- the '
            'time-based result is only valid if every capture shared one (REW timing '
            'reference, or the rew_api.py export which records it)' % ', '.join(paths))


def _complex_exports(paths, freqs):
    """Load phase-bearing exports for relative-phase work, refusing captures
    that cannot share a time base. Returns (loaded items, notes); each
    caller then checks its own band with measure.unwrap_problem."""
    loaded = [measure.load_complex(path, freqs) for path in paths]
    refusal = measure.shared_timing_problem(*loaded)
    if refusal:
        raise ValueError(refusal)
    notes = []
    unstated = measure.timing_unstated(*loaded)
    if unstated:
        notes.append(_unstated_note(unstated))
    return loaded, notes


def probe(args):
    """What would these candidate changes do, at every junction they touch?
    Reads complex exports named in a JSON spec; writes nothing."""
    with open(args.spec, encoding='utf-8') as fh:
        spec = json.load(fh)
    if not isinstance(spec, dict):
        raise ValueError('probe spec must be a JSON object')
    unknown = set(spec) - {'dsp_sample_rate_hz', 'drivers', 'positions', 'junctions',
                           'pairs', 'variants', 'notes'}
    if unknown:
        raise ValueError('probe spec has unknown field(s): %s' % sorted(unknown))
    if ('drivers' in spec) == ('positions' in spec):
        raise ValueError('probe spec needs exactly one of "drivers" (one mic position) or '
                         '"positions" (a list of driver maps, one per mic position)')
    fs = spec.get('dsp_sample_rate_hz')
    if not isinstance(fs, (int, float)) or fs <= 0:
        raise ValueError('dsp_sample_rate_hz is required -- the CONFIRMED internal rate, '
                         'never assumed (it decides how every filter is realized)')
    base_dir = os.path.dirname(os.path.abspath(args.spec))
    freqs = measure.common_grid(20.0, 20000.0, 96)
    position_maps = spec['positions'] if 'positions' in spec else [spec['drivers']]
    if not isinstance(position_maps, list) or not position_maps:
        raise ValueError('"positions" must be a non-empty list of driver maps')
    junctions = [(j['lower'], j['upper'], float(j['crossover_hz']))
                 for j in spec.get('junctions') or []]
    pairs = [tuple(pair) for pair in spec.get('pairs') or []]
    if any(len(pair) != 2 for pair in pairs):
        raise ValueError('"pairs" entries are [left_driver, right_driver]')
    variants = spec.get('variants') or []
    notes, per_position, driver_names = [], [], None
    for k, pmap in enumerate(position_maps):
        names, paths = [], []
        for name, path in (pmap or {}).items():
            names.append(name)
            paths.append(path if os.path.isabs(path) else os.path.join(base_dir, path))
        loaded, pnotes = _complex_exports(paths, freqs) if paths else ([], [])
        notes.extend(n for n in pnotes if n not in notes)
        by_name = dict(zip(names, loaded))
        drivers = {name: item['complex'] for name, item in by_name.items()}
        if len(drivers) < 2:
            raise ValueError('probe needs at least two drivers on one time base')
        if driver_names is None:
            driver_names = sorted(drivers)
        elif sorted(drivers) != driver_names:
            raise ValueError('position %d names different drivers than position 0' % k)
        for lo, up, fc in junctions:
            involved = [by_name[n] for n in (lo, up) if n in by_name]
            refusal = measure.unwrap_problem(*involved, band=(fc / 2.0, fc * 2.0))
            if refusal:
                raise ValueError(refusal)
        per_position.append(tunelib.probe_variants(freqs, drivers, junctions, variants,
                                                   fs=float(fs), pairs=pairs))
    if any('crossover' in change for v in variants for change in v.get('changes', {}).values()):
        notes.append('crossover changes are ADVISORY: probe writes nothing. A corner you like can go '
                     'through a confirmed crossover_freq edit in a file of its own. Slope and type are set '
                     'by hand in PC-Tool. Re-measure after either; '
                     'crossover_lift_db above ~6 dB means the prediction leans on stopband '
                     'data below the measured corner -- treat it as a direction, not a number. '
                     'Lowering a high-pass raises that driver\'s excursion: check it before '
                     'trying it at volume (hpf_excursion_risk)')
    report = {'meta': {'spec': args.spec, 'dsp_sample_rate_hz': fs,
                       'drivers': driver_names, 'positions': len(per_position),
                       'junctions': [j[0] + '-' + j[1] for j in junctions],
                       'pairs': ['%s/%s' % pair for pair in pairs],
                       'convention': 'delay_ms positive = later; changes are added on top of '
                                     'the tune the exports were measured through'},
              'variants': per_position[0],
              'notes': notes,
              'predicted_not_measured': True,
              'note': ('a probe ranks candidates; the chosen one still goes through a plan '
                       '(per-edit confirmation) and a re-measure')}
    if len(per_position) > 1:
        report['positions'] = per_position
        report['robust'] = tunelib.aggregate_probe_positions(per_position)
    elif len(per_position) == 1 and variants:
        notes.append('one mic position only: a handover change can help here and hurt a few '
                     'centimetres away -- give "positions" (2-3 head positions) before '
                     'treating a candidate as an improvement')
    return report


REFINE_END_SLOTS = ('25', '32', '20000')
REFINE_SUB_LP_HZ = 250.0        # a channel low-passed below this is a sub channel
REFINE_SUB_FLOOR_HZ = 20.0


def _peq_bank(summary):
    """[(slot_index, F, Q, G)] of the channel's active, un-bypassed PEQ bells."""
    return [(sl['slot_index'], sl['F'], sl['Q'], sl['G']) for sl in summary['slots']
            if sl['type_code'] == '17' and not sl['bypassed'] and sl['G']]


def refine(args):
    """Refine the PEQ bank the measurement was taken through (writes nothing).

    The current tune is the starting point: every filter is kept, relaxed,
    re-fitted in place or removed, and a filter is added only where free
    slots and a real residual both exist. Predictions are dev +
    cascade(new) - cascade(old), so a measured filter is never counted twice.
    Several channels can be refined together only when they carry the SAME
    bank -- a shared measurement cannot justify unequal edits."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    notes = []
    if not args.dsp_rate or args.dsp_rate <= 0:
        raise ValueError('--dsp-rate is required: the CONFIRMED internal rate, never assumed')
    if getattr(args,'signal_path','unknown')=='dynamic':
        raise ValueError('active dynamic processing invalidates linear PEQ projections')
    fs = float(args.dsp_rate)
    xml = afpx.decode(args.afpx)
    chans = afpx.channels(xml)
    for c in args.channels:
        if not 0 <= c < len(chans):
            raise ValueError('channel %d does not exist (0..%d)' % (c, len(chans) - 1))
    hp = max((chans[c]['hp_hz'] or 0.0) for c in args.channels)
    lp = min((chans[c]['lp_hz'] or 1e9) for c in args.channels)
    sess = _load_session(args, freqs, level_band=args.fit_band or (hp, lp))
    notes.extend(sess['notes'])
    graphic = afpx.graphic_note([chans[c] for c in args.channels])
    if graphic:
        notes.append(graphic)
    banks = {c: _peq_bank(chans[c]) for c in args.channels}
    ref = sorted((F, Q, G) for _s, F, Q, G in banks[args.channels[0]])
    for c in args.channels[1:]:
        if sorted((F, Q, G) for _s, F, Q, G in banks[c]) != ref:
            raise ValueError('channels %d and %d carry different PEQ banks -- one shared '
                             'measurement cannot justify unequal edits; refine each channel '
                             'from its own solo measurement' % (args.channels[0], c))
    order = {c: sorted(banks[c], key=lambda b: (b[1], b[2], b[3])) for c in args.channels}
    old_bank = [(F, Q, G) for _s, F, Q, G in order[args.channels[0]]]
    free = {c: [sl['slot_index'] for sl in chans[c]['slots']
                if sl['free'] and sl['dF'] not in REFINE_END_SLOTS] for c in args.channels}
    retained = sorted({'%s %.0f Hz' % (sl['type'], sl['F'] or 0) for c in args.channels
                       for sl in chans[c]['slots'] if sl['active']
                       and sl['type_code'] not in ('17',) and sl['type_code'] not in afpx.CROSSOVER_TYPES})
    if retained:
        notes.append('non-PEQ filters are kept as they are and not re-evaluated: %s'
                     % ', '.join(retained))

    covered = freqs[sess['support']]
    if args.fit_band:
        band = tuple(args.fit_band)
    elif lp < REFINE_SUB_LP_HZ:
        # A sub channel lives below the general 60 Hz floor; judging it from
        # there leaves a sliver of passband (60-64 Hz behind an 80 Hz low-pass).
        band = (REFINE_SUB_FLOOR_HZ, PROPOSE_FIT_BAND[1])
    else:
        band = PROPOSE_FIT_BAND
    band = (max(band[0], float(covered[0]), hp * 2 ** (1 / 3.0)),
            min(band[1], float(covered[-1]), lp / 2 ** (1 / 3.0)))
    if band[1] <= band[0]:
        raise ValueError('no frequency range is inside both the measurement and the channel '
                         'passband (kept 1/3 octave inside the crossovers)')
    if np.log2(band[1] / band[0]) < 1.0:
        notes.append('judged band %.0f-%.0f Hz is under an octave -- too little passband for a '
                     'bank decision; widen it with --fit-band if the driver plays wider'
                     % band)

    tilt = None
    if not _outside_anchor(band):
        tilt = _rta_tilt(freqs, sess, notes, refuse=True,
                         accept=getattr(args, 'accept_tilt', False),
                         solo=hp > TILT_BAND_HZ[0] or lp < TILT_BAND_HZ[1])
    # Level is anchored inside the judged band, never the session's 300-3000 Hz
    # default: that lies in a tweeter's or a sub's stopband (tunelib.refine_bank).
    anchor = _band_anchor(freqs, sess, band) if _outside_anchor(band) else sess['anchor']
    if abs(anchor - sess['anchor']) > 1.0:
        notes.append('level anchored inside the judged band (%+.1f dB vs the %.0f-%.0f Hz '
                     'session anchor) -- this solo is band-limited' % (
                         anchor - sess['anchor'], 300, 3000))
    sess['anchor'] = anchor
    sess['dev_db'] = sess['basis_db'] - (sess['target_db'] + anchor)
    evidence_kw, evidence = audible.fitting_evidence(args, freqs, sess)
    partner_db = evidence.pop('partner_db', None)
    if sess['aligned'] is not None:
        devs = list(sess['aligned'] - (sess['target_db'] + anchor))
    else:
        devs = [sess['basis_db'] - (sess['target_db'] + anchor)]
        if sess['capture'] == 'mmm':
            notes.append('one MMM run: a spatial average already -- capture the same tune again '
                         'to measure repeatability before trusting a small change')
        else:
            notes.append('single position: refining against one mic spot -- capture 3+ '
                         'positions before trusting a re-fit or an added band')

    boost_check = None
    if sess['measurement_phase'] is not None:
        try:
            _trust, fields = _phase_fields(args, freqs, sess)

            def boost_check(F, Q, G):
                rows, _summary = tunelib.gate_boost_bands(fields, [(F, Q, G)], fs=fs)
                return rows[0]['verdict']
        except ValueError as exc:
            notes.append('boost gate unavailable: %s' % exc)
    cancel = _cancel_checks(args, freqs)
    if boost_check is None and cancel:
        def boost_check(F, Q, G):
            return _cancel_verdict(freqs, cancel, F, Q)
        notes.append('no phase: candidate boosts are checked for cancellation against %d '
                     'measured pair(s)' % len(cancel))
    mmm = sess['capture'] == 'mmm'
    if mmm and boost_check is None:
        def boost_check(F, Q, G):
            return 'BLOCK'
        notes.append('MMM with no --cancel-check: raised or added boosts are not proposed -- '
                     'give --cancel-check evidence, or trial one boost alone and verify it')
    local_check = None
    if mmm:
        captures = list(args.positions or []) + ([args.measurement] if args.measurement else [])
        missing = measure.matched_power_headers([measure.read_export_header(path) for path in captures])
        if missing:
            notes.append('Confirm missing capture metadata: '+', '.join(missing))
        prof = sess['repeatability']

        def local_check(action, old, new):
            olds = [tuple(old)] if old is not None else []
            news = [tuple(new)] if new is not None else []
            T = (tunelib.cascade_db(freqs, news, fs=fs) - tunelib.cascade_db(freqs, olds, fs=fs))
            spans = [tunelib.peq_region(b[0], b[1]) for b in olds + news]
            region = (min(lo for lo, _hi in spans), max(hi for _lo, hi in spans))
            v = tunelib.mmm_change_support(freqs, T, region, prof)
            if v['status'] == 'below_repeatability':
                return ('change %.2f dB is inside the repeat-capture variation (%.2f dB) '
                        'where it acts' % (v['local_change_db'], v['local_resolution_db']))
            return None

    unstable = sess['low_authority']
    if np.any(unstable):
        prior_check = local_check
        def local_check(action,old,new):
            return (_unstable_move(freqs,unstable,old,new,fs) or
                    (prior_check(action,old,new) if prior_check else None))
    guards = load_guards(args.afpx, notes)
    gcheck = guard_check(guards, args.channels, freqs, fs=fs)
    mcheck = guard_move_check(guards, args.channels, freqs, fs)
    guard_blocks, move_blocks = {}, {}
    if mcheck:
        repeat_check = local_check

        def local_check(action, old, new):
            why = mcheck(old, new)
            if why:
                move_blocks.setdefault(why, (action, old, new))
                return 'vehicle guard: ' + why
            return repeat_check(action, old, new) if repeat_check else None
    if gcheck:
        phase_check = boost_check

        def boost_check(F, Q, G):
            why = gcheck(F, Q, G)
            if why:
                guard_blocks.setdefault(why, (F, Q, G))
                return 'BLOCK'
            return phase_check(F, Q, G) if phase_check else 'UNCHECKED'

    margin = max(0.5, 2 * (sess['repeatability'] or {}).get('noise_db', 0.0))
    support = sess['support']
    judge_mask = support & (freqs >= band[0]) & (freqs <= band[1])

    def judge_transfer(delta):
        dev = sess['dev_db']
        card = judging.scorecard(freqs, dev, dev+delta, judge_mask, margin)
        if partner_db is not None:
            balance = audible.partner_guard(freqs, dev, partner_db, delta, support)
            card['partner_balance'] = balance
            if balance['status'] == 'regressed':
                card['verdict'] = 'regressed'
        return card

    def finalist_score(delta):
        if np.any(delta[unstable]>.1):
            return None
        card = judge_transfer(delta)
        if card['verdict'] == 'regressed':
            return None
        return card['after']['total']

    if evidence.get('midbass',{}).get('block_lift') and not getattr(args,'limits',None):
        # A diagnostic zero cap is not evidence of available headroom elsewhere.
        old = tunelib.cascade_db(freqs,old_bank,fs=fs)
        evidence_kw['boost_ceiling_db'] = np.minimum(evidence_kw['boost_ceiling_db'],
                                                     max(3.,float(max(old)))-old)
    engine = judging.select_refinement if mmm else tunelib.refine_bank
    if mmm:
        evidence_kw['judge_mask'] = judge_mask
    result = engine(
        freqs, devs, old_bank, band, finalist_score=finalist_score, mask=sess['mask'], conf=sess['conf'], fs=fs,
        max_edits=args.max_edits, free_slots=min(len(v) for v in free.values()),
        boost_check=boost_check, local_check=local_check, fixed_anchor=True, **evidence_kw,
        lens=getattr(args, 'lens', 'resolution'),
        add_cut_retry=bool(mmm),
        add_local_cut_gate_db=MMM_LOCAL_CUT_GATE_DB if mmm else None,
        q_lim=((0.5, MMM_SINGLE_RUN_Q_MAX) if mmm and sess['repeatability'] is None
               else (0.5, 8.0)))
    for e in result['edits']:
        if e.get('erb_cost_db') is not None:
            notes.append('%s %.0f Hz Q%.2f %+.2f dB was kept although it costs %.3f dB on the ERB '
                         '(timbre) view: below %.0f Hz the 1/6-octave view decides a cut (a bass '
                         'note is one partial). Compare by ear (ab-make) before keeping it'
                         % (e['action'], e['new'][0], e['new'][1], e['new'][2], e['erb_cost_db'],
                            tunelib.ERB_VETO_MIN_HZ))
    small = [v for v in result['vetoed'] if not v['reason'].startswith(
        ('vehicle guard:', 'lenses disagree', 'cut-depth ceiling'))]
    for tag, msg in (('lenses disagree', 'improved the 1/6-octave view but worsened the ERB (timbre) '
                                         'view and were not proposed'),
                     ('cut-depth ceiling', 'would have cut the bank past -15/-12/-10 dB '
                                           '(<300 / 300-1k / >1 kHz) and were not proposed')):
        hit = {(v['action'], str(v['old']), str(v['new'])) for v in result['vetoed']
               if v['reason'].startswith(tag)}
        if hit:
            notes.append('%d candidate edit(s) %s' % (len(hit), msg))
    if small:
        notes.append('%d candidate edit(s) were smaller than the repeat-capture variation where '
                     'they act and were not proposed' % len(small))
    for why, (action, old, new) in list(move_blocks.items())[:3]:
        notes.append('vehicle guard blocked a candidate %s (%s -> %s): %s' % (
            action, 'new band' if old is None else '%.0f Hz Q%.2f %+.2f dB' % tuple(old),
            'removed' if new is None else '%.0f Hz Q%.2f %+.2f dB' % tuple(new), why))
    if len(move_blocks) > 3:
        notes.append('vehicle guards blocked %d more candidate edits' % (len(move_blocks) - 3))
    if mmm and sess['repeatability'] is None:
        notes.append('one MMM run: edits are kept broad (Q <= %g) and none can be checked '
                     'against repeatability -- capture the tune twice' % MMM_SINGLE_RUN_Q_MAX)
    for why, (F, Q, G) in list(guard_blocks.items())[:3]:
        notes.append('vehicle guard blocked a candidate boost (%.0f Hz Q%.2f %+.2f dB): %s'
                     % (F, Q, G, why))
    if len(guard_blocks) > 3:
        notes.append('vehicle guards blocked %d more candidate boosts' % (len(guard_blocks) - 3))

    edits, plan_edits = [], []
    next_free = {c: list(free[c]) for c in args.channels}
    for k, e in enumerate(result['edits']):
        slots = {}
        for c in args.channels:
            slot = next_free[c].pop(0) if e['index'] is None else order[c][e['index']][0]
            slots[c] = slot
            edit = {'id': 'refine-%d-ch%d-s%d' % (k + 1, c, slot), 'kind': 'filter_slot',
                    'channel': c, 'slot': slot, 'expect': slot_state(chans[c]['slots'][slot])}
            if e['action'] == 'remove':
                edit['G'] = 0.0
            else:
                F, Q, G = e['new']
                edit.update({'F': F, 'Q': Q, 'G': G})
                if e['action'] == 'add':
                    edit['type_code'] = '17'
            plan_edits.append(edit)
        row = dict(e)
        row['slots'] = {str(c): s for c, s in slots.items()}
        if e['boost_gate'] == 'UNCHECKED':
            row['caution'] = 'boost not phase-checked: no phase in --measurement'
        edits.append(row)

    old_db = tunelib.cascade_db(freqs, old_bank, fs=fs)
    transfer = tunelib.cascade_db(freqs, [tuple(b) for b in result['bank']], fs=fs) - old_db
    comparison = None
    if edits:
        loud = loudness.equal_loudness_change_db(freqs[support], sess['basis_db'][support],
                                                 (sess['basis_db'] + transfer)[support], programme=getattr(args, 'programme', 'pink'))
        comparison = {'loudness_change_db': round(loud, 2),
                      'louder_version': 'refined' if loud > 0 else 'current',
                      'match_trim_db': round(-abs(loud), 2),
                      'how': ('compare by ear only at matched loudness: pipeline.py ab-make '
                              '--loudness-db %.2f applies this trim to the louder copy' % loud)}
    else:
        notes.append('the current bank already earns its place -- no edit beats it at the '
                     'measured positions. Leaving it alone is the result')
    judgement = judge_transfer(transfer)
    if 'selection' in result:
        judgement['selection'] = result['selection']
    judgement['pass_review'] = judging.repeat_review(freqs, devs, transfer, judge_mask)
    judgement['junction_guard'] = audible.junction_guard(args, [tuple(b) for b in result['bank']], probe, old_bands=old_bank)
    if judgement['junction_guard']['status'] == 'hold_for_review':
        judgement['verdict'] = 'regressed'
    judgement['evidence'] = evidence
    judgement['predicted_not_measured'] = True
    judgement['headroom_status'] = 'unknown: full chain and routing required'
    judgement['apply_recommendation'] = ('hold_for_review' if judgement['verdict'] == 'regressed' else 'review_edits')
    if judgement['verdict'] == 'regressed':
        notes.append('judging regression veto: hold this refinement for review')
        plan_edits = []
    judgement['signal_path'] = getattr(args,'signal_path','unknown')
    if getattr(args,'routing',None):
        import budget
        routing = budget.routing_model(args.routing,xml,fs)
        original = routing()
        if not set(args.channels).issubset(original):
            raise ValueError('routing needs every refined output')
        predicted = routing({c:result['bank'] for c in args.channels})
        judgement['routing'] = dict(before=original,after=predicted)
        if any(predicted[c]['possible_overload'] for c in args.channels):
            judgement['apply_recommendation'] = 'hold_for_review'
            plan_edits = []
            notes.append('Predicted output above full scale. Check routing and trim.')
    if judgement['signal_path']=='unknown':
        notes.append('Verify routing and adaptive processing before using linear predictions.')
    if mmm and abs(judgement['pass_review']['common_shift_db']) > .5:
        notes.append('Mean level shift exceeds 0.5 dB. Check the gain reference before applying edits.')
        judgement['apply_recommendation'] = 'hold_for_review'
        plan_edits = []
    if getattr(args,'allow_shelves',False):
        import shelf_preview
        if (judgement['apply_recommendation']=='hold_for_review' or
                judgement['signal_path']!='linear' or getattr(args,'junction_spec',None)):
            judgement['shelf_preview'] = dict(status='hold', reason='Requires a linear path and no pending veto or timed junction analysis.')
        else:
            judgement['shelf_preview'] = shelf_preview.preview(
                freqs, {c:chans[c] for c in args.channels}, devs, sess, judge_mask, fs,
                edits, old_db, transfer, args.max_edits, finalist_score)
    return {
        'judging': judgement,
        'meta': {'afpx': args.afpx, 'afpx_sha256': _sha256_file(args.afpx),
                 'channels': args.channels, 'dsp_sample_rate_hz': fs,
                 'judged_band_hz': [round(band[0], 1), round(band[1], 1)],
                 'positions_used': len(sess['positions_db']) or 1,
                 'deviation_source': sess['deviation_source']},
        'current_bank': [{'F': F, 'Q': Q, 'G': G,
                          'slots': {str(c): order[c][i][0] for c in args.channels}}
                         for i, (F, Q, G) in enumerate(old_bank)],
        'baseline': result['baseline'], 'refined': result['final'],
        'edits': edits, 'plan_edits': plan_edits,
        'comparison': comparison,
        'verify_with': {'bands': result['bank'], 'old_bands': result['old_bank'],
                        'noise_db': (tunelib.public_repeatability(sess['repeatability'])
                                     or {}).get('noise_db'),
                        'note': ('after writing, re-capture the same way and run pipeline.py '
                                 'verify --report <this file> --before <these captures> '
                                 '--after <the re-captures>')},
        'capture': _capture_report(sess, tilt),
        'notes': notes,
        'predicted_not_measured': True,
        'next_step': ('present each edit (what, slot, why, predicted change), copy only the '
                      'confirmed ones into a plan with confirmations, apply, then compare the '
                      'two tunes level-matched by ear (ab-make) and re-measure'),
    }


AB_LABELS = ('X', 'Y')


def ab_make(args):
    """Two blind, loudness-matched copies of tunes A and B for a listening test.

    The louder one is trimmed by |loudness_db| on every channel through the
    normal verified plan/apply path (output_trim, attenuation only); the
    other is copied byte-for-byte. Which file is which is written only to the
    key file, so the listener can load X and Y without knowing."""
    a, b = os.path.abspath(args.a), os.path.abspath(args.b)
    for path in (a, b):
        if not os.path.isfile(path):
            raise ValueError('not a file: %s' % path)
    loud = float(args.loudness_db)
    if abs(loud) > 6.0:
        raise ValueError('|loudness_db| %.2f exceeds the 6 dB trim floor -- the two versions '
                         'differ too much in level to match by trimming' % abs(loud))
    trim = -abs(loud) if abs(loud) >= 0.1 else 0.0
    louder = b if loud > 0 else a
    if trim and not args.confirm_trim:
        raise ValueError('matching needs a %.2f dB output trim on every channel of the louder '
                         'copy (comparison copy only; the originals are untouched). Show the '
                         'user that number and re-run with --confirm-trim once they agree' % trim)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    key_path = os.path.join(out_dir, '.ab_key.json')
    targets = {lab: os.path.join(out_dir, '%s.afpx' % lab) for lab in AB_LABELS}
    for path in list(targets.values()) + [key_path]:
        if os.path.exists(path):
            raise ValueError('%s already exists -- use a fresh --out-dir' % path)
    rng = random.Random(args.seed) if args.seed is not None else random.SystemRandom()
    sources = [a, b]
    rng.shuffle(sources)
    key = {'version': 1, 'loudness_db': loud, 'trim_db': trim, 'labels': {}}
    for lab, src in zip(AB_LABELS, sources):
        dst = targets[lab]
        applied = 0.0
        if src == louder and trim:
            xml = afpx.decode(src)
            chans = sorted(afpx.read_output_levels(xml))
            if not chans:
                raise ValueError('%s has no channel output levels to trim' % src)
            with tempfile.TemporaryDirectory() as tmp:
                plan = create_plan(src, dst)
                plan['edits'] = [{'id': 'ab-match-ch%d' % c, 'kind': 'output_trim',
                                  'channel': c, 'trim_db': trim} for c in chans]
                plan['confirmations'] = {e['id']: True for e in plan['edits']}
                plan_path = os.path.join(tmp, 'ab_plan.json')
                with open(plan_path, 'w', encoding='utf-8') as fh:
                    json.dump(plan, fh)
                apply_plan(plan_path)
            applied = trim
        else:
            with open(src, 'rb') as fh_in, open(dst, 'xb') as fh_out:
                shutil.copyfileobj(fh_in, fh_out)
        key['labels'][lab] = {'source': src, 'is': 'A' if src == a else 'B',
                              'trim_db': applied, 'sha256': _sha256_file(dst), 'source_sha256': _sha256_file(src)}
    import uuid
    key['run_id'] = str(uuid.uuid4())
    with open(key_path, 'x', encoding='utf-8') as fh:
        json.dump(key, fh, indent=2)
    return {
        'files': targets,
        'key': key_path,
        'level_matched_by_db': trim,
        'protocol': [
            'Do not open %s until the test is done.' % os.path.basename(key_path),
            'Same seat, same normal listening volume, same 2-3 short clips you know well '
            '(a centred vocal, something with bass and kick, something bright).',
            'Load X and Y in the order X, Y, Y, X (then repeat), about 20 seconds each; if '
            'someone else can load them for you, even better.',
            'On a unit with two setup memories (the P SIX DSP MK2 has two, switched by holding its '
            'control button for one second): load X into memory 1 and Y into memory 2 and switch '
            'between them instead of reloading -- seconds between versions instead of a PC-Tool load, '
            'so the comparison is made while the last version is still fresh. It stays blind as long '
            'as the key is not opened. Afterwards load the winner (or your current tune) back into '
            'both memories.',
            'For each pair write which you prefer (X, Y, or same), then run pipeline.py '
            'ab-result --key %s --choices ...' % key_path,
            'At least 6 choices: fewer cannot tell a real preference from chance.',
        ],
    }


def _binomial_tail(k, n):
    """P(at least k of n) for a fair coin."""
    return sum(math.comb(n, i) for i in range(k, n + 1)) / 2.0 ** n if n else 1.0


def ab_result(args):
    """Score a blind A/B, reveal which label was which, and log it."""
    with open(args.key, encoding='utf-8') as fh:
        key = json.load(fh)
    choices = [c.strip().upper() for c in args.choices]
    bad = [c for c in choices if c not in AB_LABELS + ('SAME',)]
    if bad:
        raise ValueError('choices must be X, Y or same; got %s' % bad)
    counts = {lab: choices.count(lab) for lab in AB_LABELS}
    n = counts['X'] + counts['Y']
    top = max(AB_LABELS, key=lambda lab: counts[lab])
    p = min(1.0, 2*_binomial_tail(counts[top], n)) if n else 1.0
    winner = key['labels'][top]['is'] if n and counts['X'] != counts['Y'] else None
    if winner and p < 0.1:
        verdict = '%s preferred (%d of %d, chance would do this %.0f%% of the time)' % (
            winner, counts[top], n, 100 * p)
    else:
        verdict = 'no reliable preference (%d of %d)' % (counts[top], n)
    entry = {'choices': choices, 'counts': counts, 'p_chance': round(p, 3),
             'verdict': verdict, 'preferred': winner if p < 0.1 else None,
             'reveal': {lab: key['labels'][lab]['is'] for lab in AB_LABELS},
             'sources': {key['labels'][lab]['is']: key['labels'][lab]['source']
                         for lab in AB_LABELS},
             'loudness_matched_db': key.get('trim_db'), 'note': args.note}
    log_path = os.path.join(os.path.dirname(os.path.abspath(args.key)), 'ab_log.json')
    if key.get('mode') == 'headphone_eq_preview':
        entry['mode'] = key['mode']
        if getattr(args, 'context', None):
            raise ValueError('headphone previews cannot establish in-car preferences')
    if getattr(args, 'context', None):
        import mmm
        entry['context'] = mmm.load_preference_context(args.context)
        entry['context_verified'] = mmm.verify_context_sources(entry['context'], entry['sources'])
        entry['stimulus_knobs'] = {k: ({x: 0.0 for x in mmm.KNOBS} if _sha256_file(v) == entry['context']['baseline_sha256'] else mmm.knobs_for(v)) for k, v in entry['sources'].items()}
    if getattr(args, 'out', None) and (os.path.normcase(os.path.abspath(args.out)) == os.path.normcase(log_path) or (os.path.exists(args.out) and os.path.exists(log_path) and os.path.samefile(args.out, log_path))):
        raise ValueError('--out cannot overwrite the A/B log')
    import hashlib
    entry['run_id'] = key.get('run_id') or hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    for label in key['labels'].values():
        if label.get('source_sha256') and _sha256_file(label['source']) != label['source_sha256']:
            raise ValueError('A/B source changed since the test key was created')
    entry['source_sha256'] = {k: _sha256_file(v) for k, v in entry['sources'].items() if os.path.isfile(v)}
    log = []
    if os.path.exists(log_path):
        with open(log_path, encoding='utf-8') as fh:
            log = json.load(fh)
    if not isinstance(log, list):
        raise ValueError('A/B log must be a list')
    previous = next((e for e in log if e.get('run_id') == entry['run_id']), None)
    if previous and previous['choices'] != choices:
        raise ValueError('listening run already recorded with different choices')
    if previous is None:
        log.append(entry)
        import tempfile
        fd, temporary = tempfile.mkstemp(dir=os.path.dirname(log_path), suffix='.json')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(log, fh, indent=2)
            os.replace(temporary, log_path)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
    entry['log'] = log_path
    if n < 6:
        entry['caution'] = 'fewer than 6 decided choices -- treat any preference as provisional'
    return entry


VERIFY_ADVICE = {
    'confirmed': 'keep: the change landed as predicted',
    'diverged': 'partly landed: re-capture, then refine from the new state',
    'reverted_recommended': ('the change did not show up: remove or rethink this band '
                             '(refine on the new captures)'),
    'inconclusive': ('not resolvable by measurement here: keep it only if the blind, '
                     'loudness-matched A/B prefers it'),
}


def _verify_bands(args):
    """(bands, old_bands) from --bands/--old-bands or a refine/propose report.
    The high shelves written and replaced come from _verify_shelves."""
    def triples(specs):
        out = []
        for spec in specs:
            parts = spec.split(',')
            if len(parts) != 3:
                raise ValueError('a band is F,Q,G -- got %r' % spec)
            out.append(tuple(float(x) for x in parts))
        return out
    bands = old = None
    written = getattr(args, 'written', None) or 'bands'
    if args.report:
        with open(args.report, encoding='utf-8') as fh:
            report = json.load(fh)
        if written != 'bands' and 'proposal' not in report:
            raise ValueError('--written %s needs a propose report: its shelf_check holds the shelf' % written)
        if written == 'shelf':
            bands, old = [], []
        elif 'verify_with' in report:
            bands = [tuple(b) for b in report['verify_with']['bands']]
            old = [tuple(b) for b in report['verify_with']['old_bands']]
        elif 'proposal' in report and report['proposal'].get('preview_only'):
            raise ValueError('%s is a --shelf-first preview: its bands were fitted on a predicted '
                             'response and were not meant to be written (--written shelf checks the '
                             'shelf alone)' % args.report)
        elif 'proposal' in report:
            bands = [(b['f_hz'], b['q'], b['gain_db']) for b in report['proposal']['bands']]
            old = []
        else:
            raise ValueError('%s is neither a refine nor a propose report' % args.report)
    if args.bands:
        bands = triples(args.bands)
        old = triples(args.old_bands or [])
    if bands is None and getattr(args, 'high_shelf', None):
        bands, old = [], []                     # the shelf alone
    if bands is None:
        raise ValueError('give --report (refine/propose output), --bands F,Q,G ... or --high-shelf F,Q,G')
    return bands, old


def _verify_shelves(args):
    """(shelves, old_shelves): the high shelf written to the end slot, from
    --high-shelf or -- with --written shelf/both -- the propose report's
    shelf_check; and the shelf it replaced (--old-high-shelf)."""
    def triple(spec, flag):
        parts = spec.split(',')
        if len(parts) != 3:
            raise ValueError('%s is F,Q,G -- got %r' % (flag, spec))
        return tuple(float(x) for x in parts)
    shelves = []
    if getattr(args, 'high_shelf', None):
        shelves = [triple(args.high_shelf, '--high-shelf')]
    elif (getattr(args, 'written', None) or 'bands') != 'bands':
        with open(args.report, encoding='utf-8') as fh:
            shelf = (json.load(fh).get('shelf_check') or {}).get('high_shelf')
        if not shelf or not shelf.get('gain_db'):
            raise ValueError('%s proposes no high shelf: give the one written with --high-shelf F,Q,G'
                             % args.report)
        shelves = [(float(shelf['f_hz']), float(shelf['q']), float(shelf['gain_db']))]
    old = [triple(args.old_high_shelf, '--old-high-shelf')] if getattr(args, 'old_high_shelf', None) else []
    return shelves, old


def verify(args):
    """Did the written change land? Before vs after captures, judged per changed
    filter against the repeatability where that filter acts (writes nothing)."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    if not args.dsp_rate or args.dsp_rate <= 0:
        raise ValueError('--dsp-rate is required: the CONFIRMED internal rate')
    notes = []
    profile = _load_capture_profile(args, notes)
    _independent_capture_paths(args.before + args.after)
    if getattr(args, 'capture', 'positions') == 'mmm' and any(
            _capture_id(path) is None for path in args.before + args.after):
        notes.append('MMM capture provenance is unknown for an export without capture_id; '
                     'confirm separate full passes before claiming repeatability')

    def load(paths):
        runs, live = [], np.ones_like(freqs, dtype=bool)
        for path in paths:
            f, s, _ph, _c = measure.load_text_export(path)
            runs.append(measure.resample_log(f, s, freqs))
            live &= measure.support_mask(f, freqs)
        return runs, live

    before, lb = load(args.before)
    after, la = load(args.after)
    live = lb & la

    def mean_of(runs, paths):
        if len(runs) >= 2:
            if getattr(args, 'capture', 'positions') == 'mmm' or all(_capture_id(path) for path in paths):
                return tunelib.mmm_power_pool(runs)
            return tunelib.spatial_consistency(freqs, runs, min_positions=2)['mean_db']
        return runs[0]

    b_db, a_db = mean_of(before, args.before), mean_of(after, args.after)
    prof = None
    if len(before) >= 2:
        prof = tunelib.capture_repeatability(freqs, before, support=live)
    if len(after) >= 2:
        prof = tunelib.combine_repeatability(
            prof, tunelib.capture_repeatability(freqs, after, support=live))
    if prof is None:
        notes.append('one capture each side: resolution ASSUMED from --noise-db %.2f dB -- '
                     'capture before and after twice to measure it' % args.noise_db)
    bands, old = _verify_bands(args)
    shelves, old_shelves = _verify_shelves(args)
    if args.report and (getattr(args, 'written', None) or 'bands') == 'bands' and not shelves:
        with open(args.report, encoding='utf-8') as fh:
            ruled = json.load(fh).get('shelf_check') or {}
        if (ruled.get('then_peq') or {}).get('route') == 'shelf_first':
            notes.append('this report advised writing the shelf alone first: if that is what was '
                         'written, run verify again with --written shelf')
    result = tunelib.predicted_vs_measured(freqs, b_db, a_db, bands, old_bands=old,
                                           repeatability=prof, noise_db=args.noise_db,
                                           fs=float(args.dsp_rate), support=live,
                                           shelves=shelves, old_shelves=old_shelves)
    resolved = [row for row in result['bands'] if row['verdict'] != 'inconclusive']
    nothing_landed = bool(resolved) and all(row['verdict'] == 'reverted_recommended' for row in resolved)
    for row in result['bands']:
        row['advice'] = VERIFY_ADVICE.get(row['verdict'])
        if nothing_landed and row in resolved:
            row['advice'] = ('check first that the new tune was loaded and the right preset selected, then '
                             're-capture. Remove or rethink this band only if it was')
        elif row['verdict'] == 'confirmed' and abs(row['error_db']) > row['resolution_db']:
            row['advice'] = ('keep: the change is there, but it measured %+.1f dB where %+.1f dB was predicted'
                             % (row['actual_change_db'], row['predicted_change_db']))
    target_path = ASSETS_DEFAULT_TARGET if args.target == 'default' else args.target
    target = measure.load_target(target_path, freqs)
    covered = freqs[live]
    band = (max(60.0, float(covered[0])), min(PROPOSE_FIT_BAND[1], float(covered[-1])))

    def target_error(x, lens='erb'):
        anchor = tunelib.target_anchor_offset(freqs, x, target, confidence=live.astype(float))
        return tunelib.audibility_score(freqs, x - target - anchor, band=band, mask=live, lens=lens)

    te_b, te_a = target_error(b_db), target_error(a_db)
    # the fitter works at 1/6 octave: a narrow fix (one bass note) barely moves the ERB figure
    tr_b, tr_a = target_error(b_db, 'resolution'), target_error(a_db, 'resolution')
    shared_anchor = tunelib.validated_anchor_offset(
        freqs, b_db, target, confidence=live.astype(float))
    decision = judging.scorecard(freqs, b_db - target - shared_anchor,
                                 a_db - result['level_offset_db'] - target - shared_anchor, live,
                                 max(.5, 2 * (prof or {}).get('noise_db', args.noise_db)))
    counts = {v: sum(1 for r in result['bands'] if r['verdict'] == v)
              for v in tunelib.VERIFY_VERDICTS}
    return {'meta': {'before': args.before, 'after': args.after, 'report': args.report,
                     'dsp_sample_rate_hz': args.dsp_rate, 'profile': profile},
            'repeatability': tunelib.public_repeatability(prof),
            'level_offset_db': result['level_offset_db'],
            'trace_changed': result['trace_changed'],
            'target_error_db': {'before': round(te_b, 3), 'after': round(te_a, 3),
                                'change': round(round(te_a, 3) - round(te_b, 3), 3),
                                'resolution_before': round(tr_b, 3), 'resolution_after': round(tr_a, 3),
                                'resolution_change': round(round(tr_a, 3) - round(tr_b, 3), 3)},
            'candidate_judging': decision,
            'counts': counts, 'bands': result['bands'],
            'notes': notes + result['notes'],
            'next_step': ('nothing that was written shows in this capture: check that the new tune was loaded, '
                          'then re-capture before you change any band' if nothing_landed else
                          'keep confirmed bands; act on reverted ones; settle inconclusive '
                          'ones by the blind A/B (ab-make with the measured level offset)')}


# Voicing knobs: (end-shelf dF, or None for a free PEQ slot; filter type code).
# height: a broad lift near 8 kHz, Blauert's band heard "above"; distance: a
# broad band near 4 kHz, where the "presence dip" practice pushes the stage
# back. Both are taste variants for blind A/B, never corrections.
VOICE_KNOBS = {'bass': ('25', '3'), 'treble': ('20000', '4'), 'presence': (None, '17'),
               'height': (None, '17'), 'distance': (None, '17')}

def voice_variants(args):
    """Single-filter voicing variants of a finished tune, for a blind A/B.

    Each variant changes ONE thing -- a low shelf on the bass channels, a high
    shelf on the tweeter channels, or one broad peaking band (presence, height
    near 8 kHz, distance near 4 kHz) in a free slot of the channels that play
    it -- through the verified plan/apply path. Without --confirm it only
    shows the edits. Voicing is a preference decision: compare the variants
    blind and level-matched (ab-make with the predicted loudness change),
    never by which one measures closer to a curve."""
    xml = afpx.decode(args.afpx)
    chans = afpx.channels(xml)
    variants = [(kind, d) for kind in VOICE_KNOBS for d in (getattr(args, kind + '_db', None) or [])]
    if not variants:
        raise ValueError('give at least one of --bass-db, --treble-db, --presence-db, --height-db '
                         'or --distance-db, e.g. --bass-db -1 1')
    freqs = measure.common_grid(20.0, 20000.0, 96)
    program = measure.load_target(ASSETS_DEFAULT_TARGET, freqs)
    out_dir = os.path.abspath(args.out_dir)
    if args.confirm:
        # check every variant first, so a refusal never leaves half a set written
        dry = voice_variants(argparse.Namespace(**dict(vars(args), confirm=False)))
        paths = [row['file'] for row in dry['variants']]
        for path in paths:
            if os.path.exists(path):
                raise ValueError('%s already exists -- use a fresh --out-dir' % path)
            if paths.count(path) > 1:
                raise ValueError('two of the steps you gave round to the same variant (%s). Steps are '
                                 '0.25 dB: give each one once' % os.path.basename(path))
    manifest = os.path.join(out_dir, 'voice_variants.json')
    known = {'version': 1, 'variants': []}
    if args.confirm and os.path.exists(manifest):
        try:
            with open(manifest, encoding='utf-8') as fh:
                known = json.load(fh)
            known['variants'].extend([])
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ValueError('%s cannot be read as a list of variants -- use a fresh --out-dir' % manifest)
    os.makedirs(out_dir, exist_ok=True)
    rows = []
    for kind, delta in variants:
        step = round(float(delta) * 4.0) / 4.0
        if step == 0.0:
            raise ValueError('%s variant %+g dB rounds to 0 at the 0.25 dB step' % (kind, delta))
        channels = getattr(args, kind + '_channels', None)
        if not channels:
            raise ValueError('--%s-channels is required for a %s variant' % (kind, kind))
        end, code = VOICE_KNOBS[kind]
        hz = getattr(args, kind + '_hz')
        q = getattr(args, kind + '_q', None) or args.q
        edits, curve_spec = [], None
        use_peq_fallback = False
        fallback_approx = None
        if kind == 'bass' and getattr(args, 'allow_peq_shelf_fallback', False):
            for c in channels:
                if not 0 <= c < len(chans):
                    raise ValueError('channel %d does not exist' % c)
                ls_slot = next((sl for sl in chans[c]['slots'] if sl['dF'] == end), None)
                if ls_slot is None or (not ls_slot['free'] and ls_slot['type_code'] != code):
                    use_peq_fallback = True
                    break
        if use_peq_fallback:
            rate_for_fit = getattr(args, 'dsp_rate', None) or tunelib.FS
            if not np.isfinite(rate_for_fit) or rate_for_fit <= 40000:
                raise ValueError('invalid variant sample rate')
            fallback_approx = tunelib.peq_approx_low_shelf(
                float(hz), float(q), step, fs=rate_for_fit)
        for c in channels:
            if not 0 <= c < len(chans):
                raise ValueError('channel %d does not exist' % c)
            if use_peq_fallback:
                slot = next((sl for sl in chans[c]['slots']
                             if sl['free'] and sl['dF'] not in ('25', '20000')), None)
                if slot is None:
                    raise ValueError('channel %d has no free PEQ slot for low-shelf fallback' % c)
                edit = {'id': 'voice-%s%+.2f-ch%d' % (kind, step, c), 'kind': 'filter_slot',
                        'channel': c, 'slot': slot['slot_index'], 'type_code': '17',
                        'F': float(fallback_approx['F']), 'Q': float(fallback_approx['Q']),
                        'G': float(fallback_approx['G'])}
                spec = (float(fallback_approx['F']), float(fallback_approx['Q']),
                        float(fallback_approx['G']))
                curve_spec = curve_spec or spec
                edits.append(edit)
                continue
            slot = next((sl for sl in chans[c]['slots']
                         if (sl['free'] and sl['dF'] not in ('25', '20000') if end is None
                             else sl['dF'] == end)), None)
            if slot is None:
                raise ValueError('channel %d has no %s slot (%s)'
                                 % (c, kind, 'a free PEQ slot' if end is None else 'dF=%s' % end))
            edit = {'id': 'voice-%s%+.2f-ch%d' % (kind, step, c), 'kind': 'filter_slot',
                    'channel': c, 'slot': slot['slot_index']}
            if end is not None and slot['type_code'] == code and slot['G']:
                G = float(slot['G'] + step)
                if not -15.0 <= G <= 6.0:
                    # a clipped step would write a file whose name says more than it does
                    limit = 6.0 if step > 0 else -15.0
                    raise ValueError('channel %d %s shelf is at %+g dB and its limit is %+g dB, so a %+g dB '
                                     'step does not fit. Leave that step out or give a smaller one'
                                     % (c, kind, slot['G'], limit, step))
                edit['G'] = G
                spec = (slot['F'], slot['Q'], G - slot['G'])
            elif slot['free'] or slot['type_code'] == code:
                edit.update({'type_code': code, 'F': float(hz), 'Q': float(q), 'G': step})
                spec = (float(hz), float(q), step)
            else:
                raise ValueError('channel %d %s slot holds a %s filter%s' % (
                    c, kind, slot['type'], '. Add --allow-peq-shelf-fallback to use a free PEQ slot instead'
                    if kind == 'bass' else ''))
            if curve_spec is not None and abs(curve_spec[2]-spec[2]) > .001:
                raise ValueError('variant channels receive different effective changes; use separate variants')
            curve_spec = curve_spec or spec
            edits.append(edit)
        F, Q, G = curve_spec
        rate = getattr(args, 'dsp_rate', None)
        if rate is not None and (not np.isfinite(rate) or rate <= 40000):
            raise ValueError('invalid variant sample rate')
        response = (tunelib.peaking_db if use_peq_fallback else
                    {'bass': tunelib.low_shelf_db, 'treble': tunelib.high_shelf_db}.get(
                        kind, tunelib.peaking_db))
        shelf = response(freqs, F, Q, G, fs=rate or tunelib.FS)
        loud = loudness.equal_loudness_change_db(freqs, program, program + shelf)
        name = '%s%+.2fdB' % (kind, step)
        path = os.path.join(out_dir, name + '.afpx')
        graphic = afpx.graphic_note([chans[c] for c in channels])
        row = {'variant': name, 'file': path, 'edits': edits, 'knobs': {kind: G},
               'preview_rate_hz': rate or tunelib.FS, 'rate_confirmed': rate is not None,
               'loudness_status': 'provisional: use voice-match on actual candidate system captures',
               'predicted_loudness_change_db': round(loud, 2),
               'ab_make': ('pipeline.py ab-make --a %s --b %s --loudness-db %.2f --out-dir '
                           '<dir> --confirm-trim' % (args.afpx, path, loud))}
        if graphic:
            row['graphic_eq_note'] = graphic
        if use_peq_fallback:
            row['peq_shelf_fallback'] = fallback_approx
        try:
            row['review'] = plan_review(xml, _apply_edits(xml, edits)[0], args.afpx, fs=rate)
        except ValueError as exc:
            raise ValueError('%s: %s' % (name, exc)) from exc
        if args.confirm:
            if os.path.exists(path):
                raise ValueError('%s already exists -- use a fresh --out-dir' % path)
            with tempfile.TemporaryDirectory() as tmp:
                plan = create_plan(args.afpx, path)
                plan['edits'] = edits
                plan['confirmations'] = {e['id']: True for e in edits}
                plan_path = os.path.join(tmp, 'voice_plan.json')
                with open(plan_path, 'w', encoding='utf-8') as fh:
                    json.dump(plan, fh)
                row['manifest_output_sha256'] = apply_plan(
                    plan_path, dsp_rate=rate)['output_sha256']
        rows.append(row)
    if args.confirm:
        # The knob values let `prefs` learn from the blind A/Bs these files go into.
        known['variants'].extend({'file': r['file'], 'base': os.path.abspath(args.afpx),
                                 'base_sha256': _sha256_file(args.afpx), 'file_sha256': _sha256_file(r['file']),
                                  'knobs': r['knobs']} for r in rows)
        with open(manifest, 'w', encoding='utf-8') as fh:
            json.dump(known, fh, indent=2)
    return {'meta': {'afpx': args.afpx, 'out_dir': out_dir, 'written': bool(args.confirm)},
            'variants': rows,
            'notes': ['each variant changes one filter; the original tune is untouched',
                      'height and distance are taste variants with weak evidence behind them '
                      '(Blauert\'s directional bands; the "presence dip" practice): keep one '
                      'only if it wins blind',
                      'compare each against the current tune blind and level-matched '
                      '(its ab_make line), at your normal volume, on familiar tracks',
                      'predicted loudness assumes the filter reaches the whole system -- '
                      'confirm the match by ear'] +
                     ([] if args.confirm else ['dry run: show the user these edits, then '
                                               're-run with --confirm to write the files'])}


def _load_pair(a_path, b_path, freqs):
    fa, sa, _p, _c = measure.load_text_export(a_path)
    fb, sb, _p, _c = measure.load_text_export(b_path)
    live = measure.support_mask(fa, freqs) & measure.support_mask(fb, freqs)
    return measure.resample_log(fa, sa, freqs), measure.resample_log(fb, sb, freqs), live


def emma_volume(args):
    """EMMA's higher-volume spectral balance check from two captures (writes nothing)."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    normal, loud, live = _load_pair(args.normal, args.loud, freqs)
    result = tunelib.emma_volume_check(freqs, normal, loud, step_db=args.step_db, support=live)
    result['meta'] = {'normal': args.normal, 'loud': args.loud}
    result['notes'].append('capture both with the same signal, mic path and everything else; '
                           'only the head-unit volume changes (about 2-3 steps for 6 dB -- '
                           'check with an SPL meter on pink noise)')
    return result


def noise_check(args):
    """What the system adds to the quiet cabin: system off vs on with silence."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    off, on, live = _load_pair(args.off, args.on, freqs)
    result = tunelib.system_noise_check(freqs, off, on, support=live)
    result['meta'] = {'off': args.off, 'on': args.on}
    result['notes'] = ['capture both at the judging seat with the same RTA settings and no '
                       'generator; "on" plays digital silence (the zero-bit track) at the '
                       'volume you will suggest',
                       'hum points at grounding or the source; hiss at amplifier gain set too '
                       'high for the source level; also listen for turn-on pops and noise while '
                       'changing volume or track -- EMMA deducts for those too']
    return result


def _labelled(specs, what):
    out = {}
    for spec in specs:
        label, sep, path = spec.partition('=')
        if not sep or not label or not path:
            raise ValueError('%s wants LABEL=PATH, got %r' % (what, spec))
        if label in out:
            raise ValueError('duplicate label %r' % label)
        out[label] = path
    return out


def mmm_compare(args):
    """Which setting is better, from magnitude captures alone (writes nothing).

    Capture the same MMM path at each candidate setting -- a sub delay, sub
    polarity, a Phase angle, a trim -- and rank them over one band. Nothing
    wins unless it beats the baseline by more than the measured repeatability
    (--repeat: a second capture of the baseline setting)."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    files = _labelled(args.captures, '--captures')
    if len(files) < 2:
        raise ValueError('mmm-compare needs at least two captures')
    captures, live = {}, np.ones_like(freqs, dtype=bool)
    for label, path in files.items():
        f, s, _ph, _c = measure.load_text_export(path)
        captures[label] = measure.resample_log(f, s, freqs)
        live &= measure.support_mask(f, freqs)
    repeat = None
    if args.repeat:
        f, s, _ph, _c = measure.load_text_export(args.repeat)
        repeat = measure.resample_log(f, s, freqs)
        live &= measure.support_mask(f, freqs)
    baseline = args.baseline or next(iter(files))
    if baseline not in files:
        raise ValueError('--baseline must name a label in --captures')
    if args.repeat:
        _independent_capture_paths([files[baseline], args.repeat])
    repeat_files = _labelled(getattr(args, 'candidate_repeat', None) or [], '--candidate-repeat')
    candidate_repeats = {}
    for label, path in repeat_files.items():
        if label == baseline or label not in files:
            raise ValueError('--candidate-repeat must name a non-baseline label in --captures')
        _independent_capture_paths([files[label], path])
        f, s, _ph, _c = measure.load_text_export(path)
        candidate_repeats[label] = measure.resample_log(f, s, freqs)
        live &= measure.support_mask(f, freqs)
    notes = []
    if args.repeat and (not _capture_id(files[baseline]) or not _capture_id(args.repeat)):
        notes.append('baseline repeat provenance is unknown; confirm that both are separate full MMM passes')
    for label, path in repeat_files.items():
        if not _capture_id(files[label]) or not _capture_id(path):
            notes.append('%s repeat provenance is unknown; confirm separate full MMM passes' % label)
    if args.ambient:
        f, s, _ph, _c = measure.load_text_export(args.ambient)
        all_runs = list(captures.values()) + list(candidate_repeats.values())
        if repeat is not None:
            all_runs.append(repeat)
        ok, _snr = tunelib.snr_support(np.min(np.vstack(all_runs), axis=0),
                                       measure.resample_log(f, s, freqs), args.min_snr_db)
        ok &= measure.support_mask(f, freqs)
        lost = _mask_runs(freqs, live & ~ok)
        if lost:
            notes.append('excluded below %.0f dB SNR: %s' % (args.min_snr_db, ', '.join(lost)))
        live &= ok
    target_path = ASSETS_DEFAULT_TARGET if args.target == 'default' else args.target
    target_db = measure.load_target(target_path, freqs)
    result = tunelib.compare_captures(freqs, captures, target_db, tuple(args.band), baseline,
                                      repeat_db=repeat, noise_db=args.noise_db,
                                      objective=args.objective, support=live,
                                      reference_band=tuple(args.reference_band),
                                      candidate_repeats=candidate_repeats)
    if args.objective == 'level':
        notes.append('level ranking assumes every capture used the same playback volume and '
                     'gain: change only the setting under test between captures')
    notes.append('a choice is a provisional tonal improvement, not proof of phase or image '
                 'position; repeat it at the same source level and confirm by listening '
                 'before keeping it; write any change through its own plan')
    result['files'] = files
    result['repeat_files'] = {'baseline': args.repeat, 'candidates': repeat_files}
    result['notes'] = notes
    return result


def lr_match(args):
    """Left/right tonal match from two half-system captures (writes nothing).

    Left side only and right side only, same MMM path and playback level:
    reports a trim and cuts only where matching AND target error improve."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    fl, sl, _p, _c = measure.load_text_export(args.left)
    fr, sr, _p, _c = measure.load_text_export(args.right)
    left = measure.resample_log(fl, sl, freqs)
    right = measure.resample_log(fr, sr, freqs)
    live = measure.support_mask(fl, freqs) & measure.support_mask(fr, freqs)
    covered = freqs[live]
    if len(covered) < 8:
        raise ValueError('L/R captures have insufficient common measured coverage')
    band = (max(args.band[0], float(covered[0])), min(args.band[1], float(covered[-1])))
    target_path = ASSETS_DEFAULT_TARGET if args.target == 'default' else args.target
    target = measure.load_target(target_path, freqs)
    if getattr(args, 'mode', 'target') == 'image':
        rate = getattr(args, 'dsp_rate', None)
        confirm = []
        for path in getattr(args, 'confirm', None) or []:
            fc, sc, _p, _c = measure.load_text_export(path)
            if not np.all(measure.support_mask(fc, freqs)[live & (freqs >= band[0]) & (freqs <= band[1])]):
                raise ValueError('%s does not cover %g-%g Hz' % (path, band[0], band[1]))
            confirm.append(np.where(measure.support_mask(fc, freqs), measure.resample_log(fc, sc, freqs),
                                    0.0)[live])
        result = tunelib.lr_image_cuts(freqs[live], left[live], right[live], band=band,
                                       flag_db=args.flag_db, target_db=target[live],
                                       fs=float(rate) if rate else tunelib.FS, confirm_db=confirm)
        if not rate:
            result['notes'].append('cuts modelled at %.0f Hz (P SIX MK2) because no --dsp-rate was given'
                                   % tunelib.FS)
    else:
        result = tunelib.lr_match_cuts(freqs[live], left[live], right[live], band=band,
                                       flag_db=args.flag_db, target_db=target[live],
                                       fs=getattr(args, 'dsp_rate', None) or tunelib.FS)
        if not getattr(args, 'dsp_rate', None):
            result['notes'].append('Preview at 96 kHz only. Confirm --dsp-rate before use.')
    # Two solos of one driver group (told from their names and levels) are
    # not two sides: what they say holds for that driver's channels only.
    import mmm
    try:
        pair = mmm.shared_passband([args.left, args.right])
    except (ValueError, OSError, KeyError):
        pair = None
    if pair:
        where = ('these two are one driver pair (playing %.0f-%.0f Hz, by their names and levels): the '
                 "trim goes on that driver's channel on the louder side only (output_trim, attenuation "
                 'only), and so does each cut' % pair)
    else:
        where = ('the trim goes on every channel of the louder side (output_trim, attenuation only), each '
                 'cut on the driver of that side that plays its frequency')
    notes = result['notes'] + ['captures must share one MMM path and playback level; ' + where,
                               'image balance is a listening decision too: confirm with a centred mono '
                               'vocal, and re-capture both halves after writing']
    if pair and (band[0] < pair[0] or band[1] > pair[1]):
        notes.append('the band %.0f-%.0f Hz reaches outside the passband this pair shares (%.0f-%.0f Hz): a '
                     'stopband inside the band can put the trim on the wrong side -- pass --band inside the '
                     'passband (`next` prints it)' % (band + pair))
    import stereo_refine
    pair_banks = [[(b['f_hz'],b['q'],b['gain_db']) for b in result['cuts'] if b['side']==s]
                  for s in ('left','right')]
    risk = stereo_refine.phase_change([[],[]],pair_banks,getattr(args,'dsp_rate',None))
    result['phase_change'] = risk
    if risk['status'] != 'screened' and result['cuts']:
        result['apply_recommendation'] = 'hold_for_review'
        notes.append('Check differential filter phase at the confirmed rate before applying.')
    result.update({'meta': {'left': args.left, 'right': args.right, 'target': str(target_path),
                            'band_hz': [round(band[0], 1), round(band[1], 1)],
                            'scope': 'driver_pair' if pair else 'whole_sides',
                            'pair_passband_hz': [round(pair[0], 1), round(pair[1], 1)] if pair else None},
                   'notes': notes, 'predicted_not_measured': True})
    return result


def junction(args):
    """Phase score + sum loss for one crossover pair (methodology.md
    §The crossover action-ladder). Read-only; writes nothing."""
    freqs = measure.common_grid(20.0, 20000.0, 96)
    loaded, notes = _complex_exports([args.lower, args.upper], freqs)
    fc = float(args.crossover)
    band = (fc / 2.0, fc * 2.0)
    refusal = measure.unwrap_problem(*loaded, band=band)
    if refusal:
        raise ValueError(refusal)
    lower, upper = loaded[0]['complex'], loaded[1]['complex']
    phase = tunelib.junction_phase_score(freqs, lower, upper, fc)
    if phase is None:
        notes.append('fewer than 8 usable bins around the crossover -- no read-out')
    else:
        if not phase['alignable']:
            notes.append('best score below 0.5: the two drivers do not hold one phase '
                         'relation across the band -- no delay is trustworthy here')
        if phase['lobe_margin'] == phase['lobe_margin'] and phase['lobe_margin'] < 0.05:
            notes.append('lobe margin under 0.05: a whole-period hop cannot be ruled out')
        if phase['polarity_ambiguous']:
            notes.append('polarity is ambiguous here (within 0.05) -- keep the current one')
        if fc >= 1000.0 and not args.direct_sound:
            notes.append('above ~1 kHz full-window phase is decorrelated by the cabin; '
                         'repeat with direct-sound exports (decay.py fdw) and pass '
                         '--direct-sound before trusting a delay here')
    return {'meta': {'lower': args.lower, 'upper': args.upper, 'crossover_hz': fc,
                     'window': 'direct-sound (FDW)' if args.direct_sound else 'as exported',
                     'convention': 'extra delay/polarity apply to the LOWER channel'},
            'phase': phase,
            'delay_consensus': tunelib.delay_consensus(freqs, lower, upper, fc),
            'sum_loss': tunelib.junction_sum_loss(freqs, lower, upper, band),
            'notes': notes,
            'reminder': ('a channel hands over twice: re-check its OTHER junction with '
                         'any delay/polarity you carry to it')}


def align_cmd(args):
    """Junction delay / polarity / Phase control from timed solos at 3+ mic
    positions, offered only when every position improves and no third-octave
    of the overlap loses level (align.py). Read-only; writes nothing."""
    import align as align_mod
    n = len(args.lower)
    if len(args.upper) != n or (args.together and len(args.together) != n):
        raise ValueError('--lower, --upper (and --together) need one capture per mic position, '
                         'in the same order')
    if not args.dsp_rate:
        raise ValueError('--dsp-rate is required: the CONFIRMED internal rate, never assumed')
    fc = float(args.crossover)
    freqs = measure.common_grid(max(20.0, fc / 4.0), min(20000.0, fc * 4.0), 96)
    positions, notes = [], []
    for i in range(n):
        paths = [args.lower[i], args.upper[i]] + ([args.together[i]] if args.together else [])
        loaded, more = _complex_exports(paths, freqs)
        notes.extend(more)
        if any(item['header']['timing_reference'] is None for item in loaded):
            raise ValueError('position %d: a header does not state a timing reference -- align '
                             'needs every capture on one acoustic or loopback timing reference' % (i + 1))
        refusal = measure.unwrap_problem(*loaded, band=(fc / 2.6, fc * 2.3))
        if refusal:
            raise ValueError(refusal)
        positions.append({'lower': loaded[0]['complex'], 'upper': loaded[1]['complex'],
                          'together': loaded[2]['complex'] if args.together else None})
    import mdat
    direct = None
    if fc>=1000 and all(mdat.is_spec(p) for p in args.lower+args.upper):
        direct = [dict(lower=align_mod.direct_response(l,freqs),upper=align_mod.direct_response(u,freqs))
                  for l,u in zip(args.lower,args.upper)]
    rep = align_mod.align(freqs, positions, fc, float(args.dsp_rate),
                          tone_band=args.tone_band, labels=args.labels, direct=direct,
                          joint=getattr(args,'joint',False))
    rep['meta']['dual_window'] = direct is not None
    rep['meta']['window'] = 'direct-sound (FDW)' if args.direct_sound else 'as exported'
    rep['notes'] = sorted(set(notes)) + rep['notes']
    return rep


def peak_budget_cmd(args):
    """Clean peak SPL per speaker group at the seat vs what music needs
    (budget.py). Read-only; writes nothing."""
    import budget
    with open(args.drivers, encoding='utf-8') as fh:
        spec = json.load(fh)
    if args.afpx and (args.dsp_rate is None or not 40000 < args.dsp_rate <= 384000):
        raise ValueError('peak-budget --afpx requires a confirmed --dsp-rate in Hz')
    tune_notes = []
    margins = (budget.channel_margins(args.afpx, fs=args.dsp_rate, notes=tune_notes)
               if args.afpx else None)
    rep = budget.peak_budget(spec, margins=margins, listening_db=args.listening_db,
                             crest_db=args.crest_db, step_db=args.emma_step_db)
    rep['notes'].extend(tune_notes)
    if getattr(args,'routing',None):
        if not args.afpx or not args.dsp_rate:
            raise ValueError('--routing needs --afpx and confirmed --dsp-rate')
        import afpx
        rep['routing'] = budget.routing_model(args.routing,afpx.decode(args.afpx),args.dsp_rate)()
        rep['notes'].append('Routing is a separate coherent full-scale output check. '
                            'Group SPL does not include it. Verify actual limiting with measured steps.')
    rep['meta']['drivers'] = args.drivers
    rep['meta']['afpx'] = args.afpx
    return rep


def check_doc_refs(core_path=None, methodology_path=None):
    """Validate canonical workflow section names and methodology anchors.

    This exists because line-number references kept going stale: another
    session edits methodology.md, every heading shifts, and core workflow silently
    points at the wrong place. It broke three times before being replaced with
    section names, which survive insertions. This check makes the remaining
    drift (a renamed or deleted heading) fail loudly instead of being
    rediscovered by accident. Returns a list of problems; empty means OK."""
    here = os.path.dirname(os.path.abspath(__file__))
    core = (os.fspath(core_path) if core_path is not None else
            os.path.join(here, '..', 'references', 'core_workflow.md'))
    meth = (os.fspath(methodology_path) if methodology_path is not None else
            os.path.join(here, '..', 'references', 'methodology.md'))
    if not (os.path.isfile(core) and os.path.isfile(meth)):
        return ['references/core_workflow.md or references/methodology.md not found']
    import re as _re
    with open(meth, encoding='utf-8') as fh:
        headings = [ln.lstrip('#').strip() for ln in fh if ln.startswith('#')]
    with open(core, encoding='utf-8') as fh:
        core_text = fh.read()
    if core_path is None:
        # the ad-hoc function table moved out of core_workflow; its section
        # references are checked the same way
        api = os.path.join(here, '..', 'references', 'tunelib_api.md')
        if os.path.isfile(api):
            with open(api, encoding='utf-8') as fh:
                core_text += '\n' + fh.read()
    refs = sorted(set(_re.findall(r'§((?:[^|,()\n]|\([^()\n]*\))+)', core_text)))
    linked_anchors = sorted(set(_re.findall(
        r'\]\((?:[^)\s]*/)?methodology\.md#([^)]+)\)', core_text,
        flags=_re.IGNORECASE)))

    def anchor(heading):
        value = _re.sub(r'[`*_]', '', heading.strip().lower())
        value = _re.sub(r'[^\w\- ]', '', value)
        return _re.sub(r'[ \t]+', '-', value)

    anchors = {anchor(heading) for heading in headings}
    problems = []
    for ref in refs:
        ref = ref.strip()
        if not any(h.lower().startswith(ref.lower()) for h in headings):
            problems.append('core_workflow.md references "§%s" but no such heading in '
                            'methodology.md' % ref)
    for linked_anchor in linked_anchors:
        if linked_anchor.lower() not in anchors:
            problems.append('core_workflow.md has unresolved methodology.md anchor #%s'
                            % linked_anchor)
    return problems


def _selftest():
    """Self-contained self-test -- no real REW/afpx files needed, matching
    afpx.py's/pct6.py's selftest convention. Builds synthetic fixtures on
    measure.common_grid (the same grid analyze() uses internally, so
    resampling is a clean pass-through) and drives analyze() directly with a
    hand-built argparse.Namespace, exactly like the CLI would populate one."""
    import tempfile

    freqs = measure.common_grid(20.0, 20000.0, 96)

    with tempfile.TemporaryDirectory() as d:
        def save(name, *cols):
            path = os.path.join(d, name)
            # every capture states its timing reference, as rew_api.py writes it
            np.savetxt(path, np.column_stack(cols), fmt='%.4f',
                       header='timing reference: Acoustic', comments='* ')
            return path

        spl = 78.0 + tunelib.peaking_db(freqs, 300.0, 2.0, -6.0)   # real, fillable dip
        phase = np.zeros_like(freqs)
        # The measurement gets the dip's TRUE minimum phase plus ordinary
        # measurement noise, so the fixture is physically coherent: a
        # minimum-phase dip is by definition fillable, which is what the boost
        # gate must conclude below. Noise matters -- a noiseless trace collapses
        # the gate's MAD normalizer (see tunelib.excess_phase_fields).
        meas_phase = (np.rad2deg(tunelib.minphase_from_mag(freqs, spl))
                      + np.random.RandomState(3).normal(0, 0.2, len(freqs)))
        meas_path = save('measurement.txt', freqs, spl, meas_phase)
        target_path = save('target.txt', freqs, 76.0 * np.ones_like(freqs))

        rng = np.random.RandomState(7)
        pos_paths = [save('pos_%d.txt' % i,
                          freqs, spl + tunelib.peaking_db(freqs, nc, 8.0, -8.0) +
                          rng.normal(0, 0.15, len(freqs)), phase)
                    for i, nc in enumerate((380.0, 415.0, 450.0))]  # wandering null

        tau = 1.0 / (2 * 415.0)
        A = np.ones_like(freqs) * 10 ** (50 / 20.0)
        Bc = 10 ** (50 / 20.0) * np.exp(-1j * 2 * np.pi * freqs * tau)
        solo_a_path = save('solo_a.txt', freqs, 20 * np.log10(A), np.zeros_like(freqs))
        solo_b_path = save('solo_b.txt', freqs, 20 * np.log10(np.abs(Bc)), np.rad2deg(np.angle(Bc)))
        together_path = save('together.txt', freqs, 20 * np.log10(np.abs(A + Bc)))

        xml = ('<ATF><OC ON="0" CINV="0"><Fil T="1"/></OC>'
              '<OC ON="1" CINV="1"><Fil T="17" F="100" G="-2" Q="1"/></OC></ATF>'
              '<T PM="1" P="0" T="0"/><T PM="2" P="0" T="91"/>')
        afpx_path = os.path.join(d, 'test.afpx')
        afpx._encode_unchecked(xml, afpx_path)

        args = argparse.Namespace(
            measurement=meas_path, positions=pos_paths, target=target_path,
            voice=['tilt=-0.5'], solo_a=solo_a_path, solo_b=solo_b_path,
            together=together_path, pair_band=[200.0, 800.0], gate_ms=2.9,
            afpx=afpx_path, dev_flag_db=2.0, trust_band=None, out=None)
        report = analyze(args)

        assert report['voicing_applied'] == {'tilt_db_per_oct': -0.5}
        assert abs(report['meta']['anchor_offset_db'] - 2.0) < 1.0, \
            'should roughly recover the injected +2dB level offset'
        assert abs(report['tilt']['target']['tilt_db_per_oct'] - (-0.5)) < 0.2
        assert any(200.0 <= r['peak_hz'] <= 400.0 and r['direction'] == 'boost_needed'
                  for r in report['deviation_regions']), \
            'the real -6dB dip @300Hz should be flagged as a boost-needed region'
        assert report['spatial_consistency']['low_confidence_regions'], \
            'the wandering (position-dependent) null should be flagged low-confidence'
        assert not any(280.0 <= r['peak_hz'] <= 320.0
                       for r in report['spatial_consistency']['low_confidence_regions']), \
            'the real dip must NOT be flagged low-confidence -- it holds across positions'
        assert report['interference']['flagged_regions'], \
            'the 415Hz antiphase construction should trip interference_audit'
        assert report['crossover_confidence']['destructive_interference_in_band']
        assert abs(report['gating']['trust_floor_hz'] - 344.8) < 1.0
        assert len(report['afpx']['channels']) == 2
        assert report['afpx']['channels'][1]['polarity'] == 'inverted'
        # The 300 Hz dip is minimum-phase by construction, so the boost gate
        # must NOT object to filling it -- a BLOCK here would mean the gate is
        # rejecting exactly the case EQ is for.
        bg = report['boost_gate']
        assert not bg['low_confidence'], \
            'fixture carries measurement noise; MAD should not have floored: %r' % bg
        dip_rows = [r for r in bg['regions'] if 200.0 <= r['peak_hz'] <= 400.0]
        assert dip_rows, 'the 300Hz dip should have reached the boost gate: %r' % bg
        assert all(r['verdict'] == 'ALLOW' for r in dip_rows), \
            'a minimum-phase dip must not be gated: %r' % dip_rows
        assert bg['trust_band_source'].startswith('derived')
        assert report['notes'] == [], 'a fully-specified run should have no skip notes: %r' % report['notes']
        print('pipeline selftest: analyze() wiring OK (voicing, level anchor, '
             'deviation regions, spatial_consistency, interference_audit, '
             'crossover_confidence, gating, boost_gate, afpx read-through)')

        try:
            analyze(argparse.Namespace(measurement=None, positions=None, target=target_path,
                                       voice=None, solo_a=None, solo_b=None, together=None,
                                       pair_band=None, gate_ms=None, afpx=None,
                                       dev_flag_db=2.0, trust_band=None, out=None))
            raise AssertionError('missing --measurement/--positions should have raised')
        except ValueError:
            pass
        print('pipeline selftest: missing measurement/positions correctly raises')

        try:
            _parse_voice(['foo=1'])
            raise AssertionError('unknown voice knob should have raised')
        except ValueError:
            pass
        print('pipeline selftest: unknown voice knob correctly raises')

        # ---- source-audit wiring: a head unit with a loudness contour -------
        base = 80.0 + tunelib.peaking_db(freqs, 900.0, 1.2, -3.0)
        cmd_levels = [0.0, -6.0, -12.0]
        contour_paths = []
        for c in cmd_levels:
            trace = base + c + (abs(c) / 12.0) * tunelib.low_shelf_db(freqs, 120.0, 0.7, 6.0)
            contour_paths.append('%s=%g' % (save('src_%g.txt' % abs(c), freqs, trace,
                                                 np.zeros_like(freqs)), c))
        sa = source_audit(argparse.Namespace(at=contour_paths, electrical=False,
                                             shape_flag_db=1.0, out=None))
        assert sa['verdict'] == 'level_dependent_shape', sa
        assert sa['attribution'] == 'source_or_driver_compression', sa
        worst = max(sa['steps'], key=lambda s: s['max_shape_db'])
        assert any(r['peak_hz'] < 300.0 for r in worst['shape_regions']), \
            'the bass contour should be localised in the bass: %r' % worst['shape_regions']
        assert any('CANNOT ATTRIBUTE' in n for n in sa['notes']), sa['notes']
        print('pipeline selftest: source-audit catches a loudness contour and '
              'refuses to attribute it from an acoustic capture')

        # a clean source must come back clean, with no invented findings
        clean_paths = ['%s=%g' % (save('clean_%g.txt' % abs(c), freqs, base + c,
                                       np.zeros_like(freqs)), c) for c in cmd_levels]
        sc = source_audit(argparse.Namespace(at=clean_paths, electrical=True,
                                            shape_flag_db=1.0, out=None))
        assert sc['verdict'] == 'clean', sc
        print('pipeline selftest: source-audit reports a clean source as clean')

        # ---- imaging wiring: opposing cues across the duplex region ---------
        lead_s = 300e-6
        l_db = 80.0 * np.ones_like(freqs)
        r_db = 80.0 + tunelib.high_shelf_db(freqs, 2000.0, 0.7, 6.0)
        l_ph = np.zeros_like(freqs)
        r_ph = (-360.0 * freqs * lead_s + 180.0) % 360.0 - 180.0   # right late, wrapped
        im = imaging(argparse.Namespace(
            solo_l=save('img_l.txt', freqs, l_db, l_ph),
            solo_r=save('img_r.txt', freqs, r_db, r_ph), out=None))
        assert im['meta']['phase_available'], im['meta']
        assert im['verdict'] == 'smeared', im
        lo_band = [b for b in im['bands'] if b['f_hi'] <= 400][0]
        hi_band = [b for b in im['bands'] if b['f_lo'] >= 5000][0]
        assert lo_band['side'] == 'left' and hi_band['side'] == 'right', (lo_band, hi_band)
        print('pipeline selftest: imaging reports left-at-LF / right-at-HF from '
              'opposing time and level cues (spread %.2f)' % im['spread'])

        # without phase the time cue must be withdrawn, not guessed
        im2 = imaging(argparse.Namespace(
            solo_l=save('img_l2.txt', freqs, l_db),
            solo_r=save('img_r2.txt', freqs, r_db), out=None))
        assert not im2['meta']['phase_available']
        assert any('TIME cue is unavailable' in n for n in im2['notes']), im2['notes']
        print('pipeline selftest: imaging withdraws the time cue when phase is absent')

    doc_problems = check_doc_refs()
    assert not doc_problems, 'stale doc cross-references:\n  ' + '\n  '.join(doc_problems)
    print('pipeline selftest: core_workflow.md section refs and anchors resolve OK')

    print('\nALL PIPELINE SELFTESTS PASSED')


def _capture_args(parser):
    parser.add_argument('--spatial-spread',help='frames stability JSON matching the robust MMM export')
    parser.add_argument('--capture', choices=('sweep', 'mmm'), default='sweep',
                        help='mmm: a moving-mic RTA average -- each --positions file is a '
                             'repeat run of the same tune, not a seat')
    parser.add_argument('--ambient', help='RTA capture with the generator off (same settings)')
    parser.add_argument('--min-snr-db', type=float, default=10.0)
    parser.add_argument('--cancel-check', nargs=3, action='append',
                        metavar=('PART_A', 'PART_B', 'BOTH'),
                        help='two halves and both together at one playback level (e.g. left, '
                             'right, both): boosts into their cancellation are blocked')
    parser.add_argument('--accept-tilt', action='store_true',
                        help='proceed although the MMM tilt looks like a wrong RTA mode')
    parser.add_argument('--capture-profile', metavar='JSON',
                        help='the recorded REW setup (analyzer, noise, FFT, playback route, '
                             'mic cal/aim ...), checked against REW\'s rules')
    parser.add_argument('--noise-floor', nargs='+', metavar='FILE',
                        help='band-limited solo captures (their stopbands give the moving-mic '
                             'noise floor) and/or an ambient capture made with the same movement')
    parser.add_argument('--peak-trace', metavar='FILE',
                        help='REW RTA peak trace of the same single MMM run ("Save both"): '
                             'weights bass below 250 Hz by how much it moves')


def build_parser():
    """The full CLI parser (separate from main so tests can check defaults)."""
    ap = argparse.ArgumentParser(description='Deterministic analysis report for a tuning session.')
    sub = ap.add_subparsers(dest='cmd', required=True)

    sub.add_parser('selftest', help='run the self-contained synthetic-fixture self-test')

    qc = sub.add_parser('quality-check', help='evidence-aware tone, compression and distortion judging')
    qc.add_argument('--spec', required=True, help='version-1 quality manifest; paths relative to this file')
    qc.add_argument('--out', help='write JSON report')

    ast = sub.add_parser('audible-study', help='compare measured crossover, bass, workload and listening finalists')
    ast.add_argument('--spec', required=True, help='version-1 audible study manifest; paths relative to this file')
    ast.add_argument('--out')

    cc = sub.add_parser('corpus-check', help='replay hashed real-car before/after sessions')
    cc.add_argument('--spec', required=True, help='version-1 local corpus index')
    cc.add_argument('--out')

    sp = sub.add_parser('stereo-propose', help='shared voicing and limited side-specific cuts, judged together')
    sp.add_argument('--left', nargs='+', required=True)
    sp.add_argument('--right', nargs='+', required=True)
    sp.add_argument('--target', default='default')
    sp.add_argument('--band', nargs=2, type=float, default=(300, 6000))
    sp.add_argument('--max-bands', type=int, default=3)
    sp.add_argument('--dsp-rate', type=float, help='confirmed internal DSP rate; otherwise 96 kHz model is declared')
    sp.add_argument('--out')

    sr = sub.add_parser('stereo-refine', help='jointly refine existing left/right PEQ banks from repeated MMM')
    sr.add_argument('--afpx', required=True)
    sr.add_argument('--left-channel', type=int, required=True)
    sr.add_argument('--right-channel', type=int, required=True)
    sr.add_argument('--left', nargs='+', required=True)
    sr.add_argument('--right', nargs='+', required=True)
    sr.add_argument('--dsp-rate', type=float, required=True)
    sr.add_argument('--target', default='default')
    sr.add_argument('--band', nargs=2, type=float, help='default: shared measured 200-5000 Hz inside both crossovers')
    sr.add_argument('--max-edits', type=int, default=4)
    sr.add_argument('--together', help='matched identical-input MMM of these two channels alone for pan bounds')
    sr.add_argument('--system', help='matching complete system MMM, requires --rest and --together')
    sr.add_argument('--rest', help='all unchanged paths together with the selected pair muted')
    sr.add_argument('--signal-path',choices=['unknown','linear','dynamic'],default='unknown',
                    help='confirm fixed linear routing, or flag active dynamic processing')
    sr.add_argument('--routing', help='confirmed output-to-linear-input-gains JSON')
    sr.add_argument('--left-limits')
    sr.add_argument('--right-limits')
    sr.add_argument('--left-junction-spec')
    sr.add_argument('--right-junction-spec')
    sr.add_argument('--out')

    bt = sub.add_parser('bass-trials', help='predict sub gain/delay/polarity trials, validated against the actual sum')
    bt.add_argument('--sub', required=True)
    bt.add_argument('--front', required=True)
    bt.add_argument('--together', required=True)
    bt.add_argument('--target', default='default')
    bt.add_argument('--band', nargs=2, type=float, default=(40, 200))
    bt.add_argument('--delays-ms', nargs='+', type=float, default=(-0.5, 0, 0.5))
    bt.add_argument('--gains-db', nargs='+', type=float, default=(-1, 0, 1))
    bt.add_argument('--try-invert', action='store_true')
    bt.add_argument('--limits')
    bt.add_argument('--out')

    vm = sub.add_parser('voice-match', help='estimate blind A/B level trims from actual measured system responses')
    vm.add_argument('--baseline', required=True)
    vm.add_argument('--candidates', nargs='+', required=True, metavar='LABEL=PATH')
    vm.add_argument('--out')

    pl = sub.add_parser('plan', help='create a versioned AFPX tune-plan draft')
    pl.add_argument('--source', required=True, help='source .afpx tune')
    pl.add_argument('--output', required=True, help='new .afpx output path')
    pl.add_argument('--out', help='write the JSON plan here instead of stdout')

    app = sub.add_parser('apply', help='validate and apply a tune plan')
    app.add_argument('--plan', required=True, help='version-1 JSON tune plan')

    an = sub.add_parser('analyze', help='load measurement(s) + target, emit one JSON report')
    an.add_argument('--measurement')
    an.add_argument('--positions', nargs='+')
    an.add_argument('--target', required=True, help='target curve file, or "default"')
    an.add_argument('--voice', nargs='+', help='e.g. tilt=-0.5 bass=2 presence=1 air=0')
    an.add_argument('--solo-a')
    an.add_argument('--solo-b')
    an.add_argument('--together')
    an.add_argument('--pair-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'))
    an.add_argument('--gate-ms', type=float)
    an.add_argument('--trust-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'),
                    help='band this driver actually produces output in, for the '
                         'boost gate; default derived as -20 dB from the peak')
    an.add_argument('--afpx')
    an.add_argument('--dev-flag-db', type=float, default=2.0)
    an.add_argument('--out')

    _capture_args(an)

    pr = sub.add_parser('propose',
                        help='deterministic PEQ proposal from the same inputs (writes nothing)')
    pr.add_argument('--programme', choices=('pink', 'music'), default='pink')
    pr.add_argument('--measurement')
    pr.add_argument('--positions', nargs='+')
    pr.add_argument('--sittings', nargs='+', metavar='LABEL',
                    help='one sitting label per --positions file (e.g. 8aug 8aug 10aug): '
                         'held-out validation then withholds a whole sitting at a time')
    pr.add_argument('--target', required=True, help='target curve file, or "default"')
    pr.add_argument('--dsp-rate', type=float,
                    help='the CONFIRMED DSP sample rate in Hz; without it bands are '
                         'modelled at 96000 (P SIX MK2) and the report says so')
    pr.add_argument('--session-tune', metavar='AFPX',
                    help='enforce the vehicle guards recorded in the session file of this tune')
    pr.add_argument('--channels', nargs='+', type=int,
                    help='channel(s) this proposal is for: selects channel-specific guards')
    pr.add_argument('--voice', nargs='+', help='e.g. tilt=-0.5 bass=2 presence=1 air=0')
    pr.add_argument('--fit-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'),
                    help='band to correct (default %g-%g Hz)' % PROPOSE_FIT_BAND)
    pr.add_argument('--max-bands', type=int, default=5)
    pr.add_argument('--slots-from', metavar='AFPX',
                    help='fit no more bands than this tune has free PEQ slots for, on each channel '
                         'whose crossover passes a band (counted over --channels when given); never '
                         'more than --max-bands')
    pr.add_argument('--shelf-first', action='store_true',
                    help='PREVIEW the PEQ on top of the high shelf the shelf check recommends; '
                         'write the shelf alone and re-capture before writing any of it')
    pr.add_argument('--lens', choices=('resolution', 'erb'), default='resolution',
                    help='resolution (default): fit at the finer of 1/6 octave and ERB, then drop '
                         'any band that worsens the ERB score; erb: the pre-1.27 fit')
    pr.add_argument('--trust-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'))
    pr.add_argument('--gate-ms', type=float,
                    help='the capture was time-gated: never fit below its trust floor')
    pr.add_argument('--out')
    pr.add_argument('--junction-spec', help='timed neighbour probe spec plus apply_to; veto tonal edits that worsen a supplied junction')
    pr.add_argument('--partner', help='other side capture on the SAME level scale; constrain target-supported L/R matching')
    pr.add_argument('--limits', help='quality-check report from this driver/preset/level; constrain additional gain')
    _capture_args(pr)

    dh = sub.add_parser('diagnose-heard', help='screen listening symptoms against matched evidence')
    dh.add_argument('--symptoms', nargs='+', required=True)
    dh.add_argument('--captures', nargs='+', required=True,
                    help='role=path (system, left/right, low/high, sub, ir or solo)')
    dh.add_argument('--target', default='default')
    dh.add_argument('--afpx')
    dh.add_argument('--out')
    hi = sub.add_parser('hardware-inspect', help='inventory tune features without writing')
    hi.add_argument('--tune', required=True)
    hi.add_argument('--out')
    ua = sub.add_parser('umik-audit', help='run zero-loopback UMIK-1 MMM & psychoacoustic audits (read-only)')
    ua.add_argument('--afpx', help='Helix .afpx preset for EQ health audit')
    ua.add_argument('--dir', help='folder containing exported REW .txt MMM captures')
    ua.add_argument('--fc-hz', type=float, help='tweeter/mid crossover (Hz); default: read from --afpx')
    ua.add_argument('--tweeter-fs-hz', type=float, help='tweeter Fs (Hz) from its data sheet; without it the HPF safety check is not run')
    ua.add_argument('--mid-fs-hz', type=float,
                    help='front midbass Fs (Hz) from its data sheet: without it no lower mid high-pass is suggested')
    ua.add_argument('--road-noise', help='explicit path to Road Noise.txt capture')
    ua.add_argument('--cruise-spl-dba', type=float, default=78.0, help='typical cruising music level in dBA')
    ua.add_argument('--target', help='optional target curve .txt (defaults to bundled in-car target)')
    ua.add_argument('--dsp-rate', type=float, help='CONFIRMED DSP rate in Hz; without it delays in ms are not checked')
    ua.add_argument('--mono-sum', help='System Sum of the same session played with correlated (mono) noise')
    ua.add_argument('--sum-noise', choices=('uncorrelated', 'mono'),
                    help='noise System Sum.txt was played with: uncorrelated (independent noise left and right) '
                         'or mono (the same noise both sides, as test-signal writes)')
    ua.add_argument('--mono-ref', nargs=3, metavar=('MONO', 'UNCORRELATED', 'AFPX'),
                    help='an earlier mono and uncorrelated System Sum pair and the tune loaded then')
    ua.add_argument('--solos', nargs=2, metavar=('DIR', 'AFPX'),
                    help='session to take driver solos from, and its tune, when --dir has none')
    ua.add_argument('--candidate', action='append', metavar='AFPX',
                    help='tune to score against --afpx: noise tone, mono tone and L/R evidence (repeatable)')
    ua.add_argument('--lr-session', nargs=2, action='append', metavar=('DIR', 'AFPX'),
                    help='captures from another date and the tune loaded then, as L/R evidence (repeatable)')
    ua.add_argument('--retune-from', nargs=2, metavar=('DIR', 'AFPX'),
                    help='session measured before a retune and its tune: checks that --afpx landed as predicted in --dir')
    ua.add_argument('--phase-before', metavar='DIR',
                    help='folder with earlier sub+midbass Normal/Inverted captures before a single phase-only step')
    ua.add_argument('--phase-before-afpx', metavar='AFPX',
                    help='tune loaded for --phase-before: with --afpx it also reads whether the sub is early or late')
    ua.add_argument('--rehab', action='store_true', help='propose clean-slate health-checked PEQ banks')
    ua.add_argument('--out', help='optional JSON output path')
    rear = sub.add_parser('rear-fill', help='screen differential rear fill')
    rear.add_argument('--front', required=True)
    rear.add_argument('--rear', required=True)
    rear.add_argument('--matched-level', action='store_true',
                      help='same mic gain and per-channel drive, isolated fronts vs anti-phase rears')
    rear.add_argument('--shared-clock', action='store_true', help='same fixed loopback and mic position')
    rear.add_argument('--out')
    bi = sub.add_parser('binaural', help='compare a mono centre at two ear positions')
    bi.add_argument('--captures', nargs=4, required=True, metavar=('LL','LR','RL','RR'))
    bi.add_argument('--shared-clock', action='store_true', help='confirm fixed timing across ear positions')
    bi.add_argument('--out')
    lrph = sub.add_parser('lr-phase', help='screen L/R phase options from timed solos')
    lrph.add_argument('--left', required=True)
    lrph.add_argument('--right', required=True)
    lrph.add_argument('--dsp-rate', type=float, required=True)
    lrph.add_argument('--band', type=float, nargs=2, default=[100,1500])
    lrph.add_argument('--afpx')
    lrph.add_argument('--channels', type=int, nargs=2)
    lrph.add_argument('--out')
    stress = sub.add_parser('driver-stress', help='inspect saved sweep harmonics and early energy')
    stress.add_argument('--captures', nargs='+', required=True)
    stress.add_argument('--out')
    au = sub.add_parser('audition', help='blind headphone preview of an EQ change')
    au.add_argument('--audio', required=True)
    au.add_argument('--dsp-rate', type=float, required=True)
    au.add_argument('--report')
    au.add_argument('--before-afpx')
    au.add_argument('--after-afpx')
    au.add_argument('--channels', type=int, nargs='+')
    au.add_argument('--out-dir', required=True)
    ce = sub.add_parser('common-eq', help='optimize identical PEQ additions on measured system sums')
    ce.add_argument('--sums', nargs='+', required=True)
    ce.add_argument('--verify-sums', nargs='+', default=[])
    ce.add_argument('--matched-mmm', action='store_true',
                    help='confirm independent full walks with unchanged preset, level, mic and linear path')
    ce.add_argument('--mmm-pair', nargs=3, metavar=('LEFT','RIGHT','BOTH'),
                    help='matched same-level correlated RTA captures for the contributing pair')
    ce.add_argument('--dsp-rate', type=float, required=True)
    ce.add_argument('--target', default='default')
    ce.add_argument('--band', nargs=2, type=float, default=[80,320])
    ce.add_argument('--windows', nargs=6, type=float, default=[135,165,175,205,215,250])
    ce.add_argument('--max-bands', type=int, choices=[1,2,3], default=2)
    ce.add_argument('--trial-lift', action='store_true', help='test a shared lift (default ceiling 1.5 dB), never release it')
    ce.add_argument('--trial-max-db', type=float, choices=[1.5,2.,2.5,3.], default=1.5,
                    help='optional screened sweep or matched MMM ceiling for screened trials, never for plan edits')
    ce.add_argument('--all-paths', action='store_true', help='confirm all contributors selected exactly once')
    ce.add_argument('--signal-path', choices=['linear','unknown','dynamic'], default='unknown')
    ce.add_argument('--afpx')
    ce.add_argument('--channels', nargs='+', type=int)
    ce.add_argument('--routing')
    ce.add_argument('--limits')
    ce.add_argument('--out')
    rf = sub.add_parser('refine',
                        help='keep / relax / re-fit / remove / add on the existing PEQ bank '
                             '(writes nothing)')
    rf.add_argument('--allow-shelves',action='store_true',
                    help='preview one end shelf with PEQ cuts on repeated linear MMM, separate from plan edits')
    rf.add_argument('--programme', choices=('pink', 'music'), default='pink')
    rf.add_argument('--afpx', required=True, help='the tune the measurement was taken through')
    rf.add_argument('--channels', nargs='+', type=int, required=True,
                    help='channel index(es) the measurement covers; several only if they '
                         'carry the same PEQ bank')
    rf.add_argument('--dsp-rate', type=float, required=True,
                    help='the CONFIRMED DSP sample rate in Hz (P SIX DSP MK2: 96000)')
    rf.add_argument('--signal-path', choices=('unknown','linear','dynamic'),default='unknown')
    rf.add_argument('--routing',help='output to linear input coefficients, verified in PC-Tool')
    rf.add_argument('--measurement')
    rf.add_argument('--positions', nargs='+')
    rf.add_argument('--target', required=True, help='target curve file, or "default"')
    rf.add_argument('--voice', nargs='+')
    rf.add_argument('--fit-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'))
    rf.add_argument('--trust-band', nargs=2, type=float, metavar=('LO_HZ', 'HI_HZ'))
    rf.add_argument('--gate-ms', type=float)
    rf.add_argument('--max-edits', type=int, default=4)
    rf.add_argument('--lens', choices=('resolution', 'erb'), default='resolution',
                    help='resolution (default): judge at the finer of 1/6 octave and ERB, '
                         'and a move must not worsen the ERB score; erb: the pre-1.27 judge')
    rf.add_argument('--out')
    rf.add_argument('--junction-spec', help='timed neighbour probe spec plus apply_to; veto tonal edits that worsen a supplied junction')
    rf.add_argument('--partner', help='other side capture on the SAME level scale; constrain target-supported L/R matching')
    rf.add_argument('--limits', help='quality-check report from this driver/preset/level; constrain additional gain')
    _capture_args(rf)

    mc = sub.add_parser('mmm-compare',
                        help='rank magnitude captures of different settings over one band')
    mc.add_argument('--captures', nargs='+', required=True, metavar='LABEL=PATH')
    mc.add_argument('--baseline', help='label of the current setting (default: the first)')
    mc.add_argument('--repeat', help='a second capture of the baseline setting')
    mc.add_argument('--candidate-repeat', nargs='+', metavar='LABEL=PATH',
                    help='independent second capture of a candidate; compare both runs '
                         'against both baseline runs with the same target anchor')
    mc.add_argument('--band', nargs=2, type=float, required=True, metavar=('LO_HZ', 'HI_HZ'))
    mc.add_argument('--target', default='default')
    mc.add_argument('--objective', choices=('balanced', 'shape', 'level'), default='balanced',
                    help='balanced: target balance with output guard; shape: band shape only; '
                         'level: output with tonal guards')
    mc.add_argument('--reference-band', nargs=2, type=float, default=(300.0, 3000.0),
                    metavar=('LO_HZ', 'HI_HZ'),
                    help='unchanged measured band outside trial band (default 300-3000 Hz)')
    mc.add_argument('--noise-db', type=float,
                    help='repeatability when no --repeat was captured (default 0.25)')
    mc.add_argument('--ambient')
    mc.add_argument('--min-snr-db', type=float, default=10.0)
    mc.add_argument('--out')

    vf = sub.add_parser('verify', help='did a written change land? before vs after captures')
    vf.add_argument('--before', nargs='+', required=True, help='captures the change was made from')
    vf.add_argument('--after', nargs='+', required=True, help='re-captures with the new tune')
    vf.add_argument('--report', help='the refine or propose JSON the change came from')
    vf.add_argument('--bands', nargs='+', metavar='F,Q,G', help='bands actually written')
    vf.add_argument('--old-bands', nargs='+', metavar='F,Q,G', help='bands they replaced')
    vf.add_argument('--high-shelf', metavar='F,Q,G', help='the high shelf actually written (end slot)')
    vf.add_argument('--old-high-shelf', metavar='F,Q,G', help='the high shelf it replaced')
    vf.add_argument('--written', choices=('bands', 'shelf', 'both'), default='bands',
                    help="with a propose --report: what was written -- its bands (default), the "
                         "shelf its shelf_check proposed, or both")
    vf.add_argument('--dsp-rate', type=float, required=True)
    vf.add_argument('--capture', choices=('positions', 'mmm'), default='positions',
                    help='treat repeated full MMM passes as equal-power runs; default preserves fixed-position analysis')
    vf.add_argument('--target', default='default')
    vf.add_argument('--noise-db', type=float, default=0.3,
                    help='resolution when before/after were each captured once')
    vf.add_argument('--capture-profile', metavar='JSON')
    vf.add_argument('--out')

    vv = sub.add_parser('voice-variants', help='single-filter voicing variants for a blind A/B')
    vv.add_argument('--afpx', required=True)
    vv.add_argument('--out-dir', required=True)
    vv.add_argument('--dsp-rate', type=float)
    vv.add_argument('--bass-channels', nargs='+', type=int)
    vv.add_argument('--treble-channels', nargs='+', type=int)
    vv.add_argument('--bass-db', nargs='+', type=float, help='e.g. -1 1')
    vv.add_argument('--treble-db', nargs='+', type=float, help='e.g. -1 1')
    vv.add_argument('--presence-db', nargs='+', type=float)
    vv.add_argument('--presence-channels', nargs='+', type=int)
    vv.add_argument('--presence-hz', type=float, default=2200.0)
    vv.add_argument('--bass-hz', type=float, default=120.0)
    vv.add_argument('--treble-hz', type=float, default=6000.0)
    vv.add_argument('--q', type=float, default=0.7)
    vv.add_argument('--height-db', nargs='+', type=float,
                    help='broad band near 8 kHz, heard higher when raised (taste variant)')
    vv.add_argument('--height-channels', nargs='+', type=int, help='the channels that play 8 kHz')
    vv.add_argument('--height-hz', type=float, default=8000.0)
    vv.add_argument('--height-q', type=float, default=1.4)
    vv.add_argument('--distance-db', nargs='+', type=float,
                    help='broad band near 4 kHz: negative pushes the stage back (taste variant)')
    vv.add_argument('--distance-channels', nargs='+', type=int, help='the channels that play 4 kHz')
    vv.add_argument('--distance-hz', type=float, default=4000.0)
    vv.add_argument('--distance-q', type=float, default=1.0)
    vv.add_argument('--allow-peq-shelf-fallback', action='store_true',
                    help='for bass variants, use one shared broad PEQ in a free middle slot '
                         'on all target channels when Slot 0 (dF=25) is unavailable')
    vv.add_argument('--confirm', action='store_true', help='write the variant files')
    vv.add_argument('--out')

    ev = sub.add_parser('emma-volume', help='does the balance hold 6 dB louder? (EMMA)')
    ev.add_argument('--normal', required=True, help='capture at the volume you will suggest')
    ev.add_argument('--loud', required=True, help='same capture about 6 dB louder')
    ev.add_argument('--step-db', type=float, default=6.0)
    ev.add_argument('--out')

    nc = sub.add_parser('noise-check', help='system noise: system off vs on playing silence')
    nc.add_argument('--off', required=True, help='RTA with the audio system off')
    nc.add_argument('--on', required=True, help='RTA with the system on, playing silence')
    nc.add_argument('--out')

    lm = sub.add_parser('lr-match', help='left/right tonal match from half-system captures')
    lm.add_argument('--left', required=True, help='left side only')
    lm.add_argument('--right', required=True, help='right side only')
    lm.add_argument('--target', default='default', help='desired tonal curve, or default')
    lm.add_argument('--band', nargs=2, type=float, default=(300.0, 6000.0),
                    metavar=('LO_HZ', 'HI_HZ'))
    lm.add_argument('--flag-db', type=float, default=1.5)
    lm.add_argument('--mode', choices=('target', 'image'), default='target',
                    help='target (default): cut a side only where it is louder AND above the target. '
                         'image: even out the left/right balance band by band -- cuts only, on the '
                         "louder side, where that side has a peak of its own (judged against its own "
                         'trend, no target anchor); tone is checked on the sum')
    lm.add_argument('--dsp-rate', type=float, help='confirmed internal DSP rate (image mode models its cuts at it)')
    lm.add_argument('--confirm', nargs='+', metavar='CAPTURE',
                    help='image mode: other captures of the session in which these sides play (the pair '
                         'together, the full system). A cut narrower than Q 4 is kept only where one of '
                         'them shows the same peak')
    lm.add_argument('--out')

    abm = sub.add_parser('ab-make', help='blind, loudness-matched copies of two tunes')
    abm.add_argument('--a', required=True, help='current tune')
    abm.add_argument('--b', required=True, help='candidate tune')
    abm.add_argument('--loudness-db', required=True, type=float,
                     help='B relative to A (refine/propose report it); positive = B louder')
    abm.add_argument('--out-dir', required=True)
    abm.add_argument('--confirm-trim', action='store_true',
                     help='the user agreed to the matching trim on the comparison copy')
    abm.add_argument('--seed', type=int, help='fixed shuffle, for tests only')
    abm.add_argument('--out')

    abr = sub.add_parser('ab-result', help='score a blind A/B and reveal which was which')
    abr.add_argument('--key', required=True)
    abr.add_argument('--choices', nargs='+', required=True, help='X, Y or same per pair')
    abr.add_argument('--note')
    abr.add_argument('--context', help='JSON listener, baseline hash, level and environment context')
    abr.add_argument('--out')

    sa = sub.add_parser('source-audit',
                        help='is the signal entering the DSP level-independent?')
    sa.add_argument('--at', nargs='+', required=True, metavar='PATH=DB',
                    help='the same sweep at several SOURCE volumes, e.g. '
                         'ref.txt=0 down6.txt=-6 down12.txt=-12')
    sa.add_argument('--electrical', action='store_true',
                    help='captured at the DSP input, not acoustically -- only '
                         'then can a finding be attributed to the source rather '
                         'than to driver compression')
    sa.add_argument('--shape-flag-db', type=float, default=1.0)
    sa.add_argument('--out')

    im = sub.add_parser('imaging',
                        help='predicted image position vs frequency from solo L/R')
    im.add_argument('--position', nargs=2, action='append', metavar=('LEFT','RIGHT'),
                    help='additional matched position, repeat for each pair')
    im.add_argument('--solo-l', required=True)
    im.add_argument('--solo-r', required=True)
    im.add_argument('--bands', choices=('default', 'emma'), default='default',
                    help='emma: the five instrument bands of the EMMA imaging tracks')
    im.add_argument('--near-side', choices=('left', 'right'),
                    help='the side nearer the listener (right = RHD driver seat): '
                         'adds centre-steering options')
    im.add_argument('--out')

    pb = sub.add_parser('probe', help='evaluate candidate changes at every junction (writes nothing)')
    pb.add_argument('--spec', required=True, help='JSON: dsp_sample_rate_hz, drivers, junctions, variants')
    pb.add_argument('--out')

    jn = sub.add_parser('junction', help='phase score and sum loss for one crossover pair')
    jn.add_argument('--lower', required=True, help='lower driver export (with phase)')
    jn.add_argument('--upper', required=True, help='upper driver export (with phase)')
    jn.add_argument('--crossover', required=True, type=float, help='crossover frequency, Hz')
    jn.add_argument('--direct-sound', action='store_true',
                    help='the exports are direct-sound (decay.py fdw) responses')
    jn.add_argument('--out')

    al = sub.add_parser('align', help='junction delay/polarity/Phase control from timed solos at '
                                      '3+ mic positions, with a tone check (writes nothing)')
    al.add_argument('--lower', nargs='+', required=True, help='lower driver solo, one per position (with phase)')
    al.add_argument('--upper', nargs='+', required=True, help='upper driver solo, same positions and order')
    al.add_argument('--together', nargs='+', help='both drivers together, same positions: checks the model')
    al.add_argument('--crossover', required=True, type=float, help='crossover frequency, Hz')
    al.add_argument('--dsp-rate', type=float, help='the CONFIRMED DSP internal sample rate, Hz')
    al.add_argument('--tone-band', nargs=2, type=float, metavar=('LO', 'HI'),
                    help='overlap whose third-octaves must not lose level (default crossover/2.6 to x2.3)')
    al.add_argument('--labels', nargs='+', help='names for the positions')
    al.add_argument('--joint', action='store_true',help='also test delay with polarity or Phase')
    al.add_argument('--direct-sound', action='store_true',
                    help='the exports are direct-sound (decay.py fdw) responses')
    al.add_argument('--out')

    pk = sub.add_parser('peak-budget', help='clean peak SPL per speaker group at the seat vs what '
                                            'music at your level needs (writes nothing)')
    pk.add_argument('--drivers', required=True, help='JSON: {"groups": [{name, channels, '
                    'sensitivity_db_1w, rated_w, amp_w, distances_m, cabin_gain_db, xmax_spl_1m_db, '
                    'box_loss_db, digital_margin_db}]}')
    pk.add_argument('--afpx', help='tune: digital margin per channel from its trims and EQ peaks')
    pk.add_argument('--dsp-rate', type=float, help='confirmed DSP internal rate in Hz, required with --afpx')
    pk.add_argument('--listening-db', type=float, default=85.0, help='average level at the seat')
    pk.add_argument('--crest-db', type=float, default=15.0, help='music crest factor')
    pk.add_argument('--emma-step-db', type=float, default=6.0, help='the EMMA volume step')
    pk.add_argument('--routing', help='confirmed output-to-linear-input-gains JSON')
    pk.add_argument('--out')

    cp = sub.add_parser('capture-plan', help='what to capture, named, with REW settings and limits')
    cp.add_argument('--goal', nargs='+', default=['tone', 'lr', 'bass'],
                    help='tone lr bass xo stability repeat frames validate, binaural (by name), polarity-flip (by name: the Normal/Inverted set umik-audit reads), or all (default: tone lr bass); bass3 (by name only): the sweeps bass-optimize needs')
    cp.add_argument('--afpx', help='the tune: bass junctions and per-driver crossover checks from it')
    cp.add_argument('--sample-rate', type=float, default=48000.0, help='REW input rate')
    cp.add_argument('--fft', type=int, default=65536)
    cp.add_argument('--seconds', type=float, default=25.0, help='capture length to plan for')
    cp.add_argument('--mic', default='UMIK-1')
    cp.add_argument('--mic-gain-db', type=float, default=18.0)
    cp.add_argument('--dsp-rate', type=float, help='CONFIRMED DSP rate, to show delays in samples')
    cp.add_argument('--junction-hz', type=float, help='sub/midbass crossover when there is no --afpx')
    cp.add_argument('--out')

    fi = sub.add_parser('finish', help='after the curve: residual peaks, image focus per instrument, '
                                       'height overlaps, sub, bass decay and a listening sheet '
                                       '(writes nothing)')
    fi.add_argument('--system', help='full-system capture (MMM or sweep): residual low-Q peaks')
    fi.add_argument('--matched-solos',action='store_true',
                    help='confirm same position, gain and timing reference for driver solos')
    fi.add_argument('--height-pair', nargs=2, metavar=('LOW_SOLO','HIGH_SOLO'),
                    help='matched-level low and high mounted solo captures')
    fi.add_argument('--left', nargs='+', help='left-side matched solos at one position')
    fi.add_argument('--right', nargs='+', help='right-side matched solos at one position')
    fi.add_argument('--floor', nargs='+', help='band-limited solos and/or a moving ambient capture')
    fi.add_argument('--sub', help='sub-only capture; a .mdat sweep adds its harmonics')
    fi.add_argument('--ir', nargs='+', help='impulse responses (file.mdat::sweep, .wav or text) for bass decay')
    fi.add_argument('--afpx', help='the tune: overlapping passbands between driver pairs')
    fi.add_argument('--low', nargs='+', type=int, help='channels mounted low (doors, kicks)')
    fi.add_argument('--high', nargs='+', type=int, help='channels mounted high (dash, pillars)')
    fi.add_argument('--target', default='default')
    fi.add_argument('--voice', nargs='+')
    fi.add_argument('--noise-db', type=float, default=0.3, help='capture repeatability for the peak floor')
    fi.add_argument('--max-peaks', type=int, default=6)
    fi.add_argument('--heard', help='a listening sheet exported from assets/emma_listening_sheet.html '
                                    '(your own listening, or a judge\'s sheet copied into it)')
    fi.add_argument('--out')

    tc = sub.add_parser('trust-check', help='after capture-plan --goal validate: is mmm-align, the '
                                            'stability map, frames or the test signal trusted on this car?')
    tc.add_argument('--align', help='mmm-align report (--out) for the sub/midbass junction')
    tc.add_argument('--junction', help='junction report (--out) from timed sweeps of the same junction')
    tc.add_argument('--average', help='REW average of the first full-system run')
    tc.add_argument('--peak', help='the peak trace saved with that run (Save both)')
    tc.add_argument('--repeat', help='REW average of a second identical run')
    tc.add_argument('--frames-mean', help='frames mean from a WAV recorded during the first run')
    tc.add_argument('--signal', help='signal-analyze report (--out) of an lr-interleaved pass')
    tc.add_argument('--front-l', help='Front L capture (REW, same volume)')
    tc.add_argument('--front-r', help='Front R capture (REW, same volume)')
    tc.add_argument('--out')

    nx = sub.add_parser('next', help='audit what was captured and list the commands that apply')
    nx.add_argument('--captures', nargs='+', required=True,
                    help='files, folders or .mdat files (WAV recordings and ab_log.json are picked up too)')
    nx.add_argument('--afpx', help='the tune the captures were made through')
    nx.add_argument('--target', default='default')
    nx.add_argument('--dsp-rate', type=float,
                    help='the CONFIRMED internal DSP rate: written into every listed command that takes one')
    nx.add_argument('--out')

    ca = sub.add_parser('capture-audit', help='what each capture can feed, read from its own header')
    ca.add_argument('--captures', nargs='+', required=True,
                    help='text exports, file.mdat::name, or whole .mdat files')
    ca.add_argument('--labels', nargs='+', help='names to use instead of the files\' own')
    ca.add_argument('--band', nargs='+', metavar='NAME=LO,HI',
                    help='passband of a solo whose name does not say which driver it is')
    ca.add_argument('--triple', nargs=3, action='append', metavar=('A', 'B', 'BOTH'),
                    help='a cancel-check set by capture name (default: found from the names)')
    ca.add_argument('--overlap', type=float, help='RTA overlap if not REW\'s maximum (0-1)')
    ca.add_argument('--min-length-s', type=float, default=capture_audit.MIN_CAPTURE_S)
    ca.add_argument('--method', choices=sorted(capture_audit.METHODS),
                    help='flag captures that do not match how the target (resonix), the skill'
                         ' MMM (mmm) or a phase decision (timing) needs them measured')
    ca.add_argument('--out')

    co = sub.add_parser('coherence', help='summation coherence from an A, B, A+B triple')
    co.add_argument('--a', required=True)
    co.add_argument('--b', required=True)
    co.add_argument('--together', required=True)
    co.add_argument('--floor', nargs='+', help='band-limited solos and/or a moving ambient capture')
    co.add_argument('--min-snr-db', type=float, default=10.0)
    co.add_argument('--stereo-pair', action='store_true',
                    help='confirm matched L/R MMM with identical signal together, model other input correlations')
    co.add_argument('--out')

    a4 = sub.add_parser('mmm-align', help='junction delay/polarity from four MMM captures (writes nothing)')
    a4.add_argument('--midbass-spec', help='check matching capture consistency before timing')
    a4.add_argument('--a', help='part A alone (e.g. the sub)')
    a4.add_argument('--b', help='part B alone (e.g. the midbass): the side that gets delayed')
    a4.add_argument('--together', help='A and B together')
    a4.add_argument('--together-delayed', help='A and B together with --tau1-ms added to B')
    a4.add_argument('--sum', help='flip form: A and B together')
    a4.add_argument('--diff', help='flip form: A and B together with B inverted')
    a4.add_argument('--sum-delayed', help='flip form: together, B delayed by --tau1-ms')
    a4.add_argument('--diff-delayed', help='flip form: B inverted and delayed by --tau1-ms')
    a4.add_argument('--tau1-ms', type=float, required=True,
                    help='the extra delay added to B for the delayed capture(s)')
    a4.add_argument('--band', nargs=2, type=float, required=True, metavar=('LO_HZ', 'HI_HZ'))
    a4.add_argument('--target', help='matched sum target file or default, requires --target-offset-db')
    a4.add_argument('--target-offset-db', type=float, help='fixed SPL offset from an independent unchanged reference')
    a4.add_argument('--max-delay-ms', type=float)
    a4.add_argument('--step-ms', type=float, default=0.05)
    a4.add_argument('--gains-db', nargs='+', type=float, default=[0.0])
    a4.add_argument('--no-invert', action='store_true')
    a4.add_argument('--noise-db', type=float, default=0.3,
                    help='capture repeatability (default 0.3 dB)')
    a4.add_argument('--smooth', type=float, default=12.0,
                    help='power smoothing, 1/N octave (default 12; 0 = none)')
    a4.add_argument('--dsp-rate', type=float, help='CONFIRMED DSP rate, to show samples')
    a4.add_argument('--out')

    st = sub.add_parser('stability', help='bass stability from one run\'s RTA peak trace')
    st.add_argument('--average', required=True)
    st.add_argument('--peak', required=True)
    st.add_argument('--band', nargs=2, type=float, default=(20.0, 250.0))
    st.add_argument('--out')

    xc = sub.add_parser('xo-check', help='the crossover and PEQ the DSP applied, from RAW/XO/EQ captures')
    xc.add_argument('--raw', help='driver with the checked crossover section and EQ bypassed '
                                  '(omit for a PEQ-only check, e.g. a tweeter)')
    xc.add_argument('--section', choices=('both', 'hp', 'lp'), default='both',
                    help='which section RAW bypassed (a RAW capture keeps a protective high-pass)')
    xc.add_argument('--xo', required=True, help='crossover on, EQ bypassed')
    xc.add_argument('--eq', help='crossover and EQ on')
    xc.add_argument('--afpx', help='the tune the captures were made through')
    xc.add_argument('--channel', type=int, help='channel index in --afpx')
    xc.add_argument('--hp', metavar='HZ,SLOPE', help='stated high-pass, without an .afpx')
    xc.add_argument('--lp', metavar='HZ,SLOPE', help='stated low-pass, without an .afpx')
    xc.add_argument('--peq', nargs='+', metavar='F,Q,G', help='stated PEQ bank, without an .afpx')
    xc.add_argument('--dsp-rate', type=float, required=True,
                    help='the CONFIRMED DSP sample rate in Hz')
    xc.add_argument('--floor', nargs='+', help='band-limited solos and/or a moving ambient capture')
    xc.add_argument('--noise-db', type=float, default=0.3)
    xc.add_argument('--out')

    ax = sub.add_parser('acoustic-xo', help="one driver's acoustic roll-off against the slope its "
                                            "crossover was chosen for; cuts-only skirt proposal (writes nothing)")
    ax.add_argument('--capture', required=True, help='the driver alone, crossover and EQ on')
    ax.add_argument('--afpx', help='the tune the capture was made through')
    ax.add_argument('--channel', type=int, help='channel index in --afpx')
    ax.add_argument('--hp', metavar='HZ,SLOPE', help='intended high-pass, without an .afpx')
    ax.add_argument('--lp', metavar='HZ,SLOPE', help='intended low-pass, without an .afpx')
    ax.add_argument('--family', choices=('LR', 'BW'),
                    help='ideal slope family (default: Linkwitz-Riley for 12/24/36/48 dB/oct, else Butterworth)')
    ax.add_argument('--target', default='default', help='house curve: default or a file')
    ax.add_argument('--dsp-rate', type=float, required=True, help='confirmed internal DSP rate')
    ax.add_argument('--floor', nargs='+', help="the session's other band-limited solos and/or an ambient capture")
    ax.add_argument('--out-target', help="write this driver's target (house curve plus ideal slopes)")
    ax.add_argument('--out')
    ax.set_defaults(peq=None)
    bo = sub.add_parser('bass-optimize', help='the sub and both midbasses solved together from timed '
                                              'sweeps at several fixed mic positions (writes nothing)')
    for cmd in (bo, ce, pr, rf, sr):
        cmd.add_argument('--midbass-spec', help='matching audible-study manifest, re-evaluated before optimization')
    bo.add_argument('--sub', nargs='+', required=True,
                    help='sub alone: one timed sweep export per mic position')
    bo.add_argument('--left', nargs='+', required=True, help='left midbass alone, same positions, same order')
    bo.add_argument('--right', nargs='+', required=True, help='right midbass alone, same positions, same order')
    bo.add_argument('--band', nargs=2, type=float, default=[40.0, 200.0], metavar=('LO', 'HI'))
    bo.add_argument('--target', default='default', help='house curve: default or a file')
    bo.add_argument('--confirmed-phase-zero',action='store_true',
                    help='confirm sub fine Phase mode at zero degrees and supplied low-pass reference')
    bo.add_argument('--dsp-rate', type=float, required=True, help='confirmed internal DSP rate')
    bo.add_argument('--max-delay-ms', type=float, default=10.0,
                    help='how far the sub may move against the others, either way')
    bo.add_argument('--no-allpass', action='store_true', help='polarity and delay only')
    bo.add_argument('--sub-lp', metavar='HZ,SLOPE', help="the sub's current low-pass: also report nearby corners")
    bo.add_argument('--mid-hp', metavar='HZ,SLOPE', help="the midbasses' current high-pass")
    bo.add_argument('--out')
    ll = sub.add_parser('listening-level', help='ISO 226 voicing option for your listening level')
    ll.add_argument('--programme', choices=('pink', 'music'), default='pink')
    ll.add_argument('--capture', help='calibrated full-system RTA capture (its header levels)')
    ll.add_argument('--volume-offset-db', type=float, default=0.0,
                    help='your listening volume minus the capture volume, dB')
    ll.add_argument('--listening-db', type=float, help='or: your listening level directly (dB C)')
    ll.add_argument('--reference-phon', type=float, default=83.0,
                    help='level the target is assumed voiced at (default 83)')
    ll.add_argument('--max-db', type=float, default=6.0)
    ll.add_argument('--out')

    rn = sub.add_parser('road-noise', help='a driving voicing option from a road-noise capture')
    rn.add_argument('--programme', choices=('pink', 'music'), default='pink')
    rn.add_argument('--noise', required=True, help='RTA while cruising, system off (passenger holds the mic)')
    rn.add_argument('--music', required=True, help='full-system pink-noise capture')
    rn.add_argument('--listening-offset-db', type=float, default=0.0,
                    help='your listening volume minus the --music capture volume, dB')
    rn.add_argument('--max-db', type=float, default=4.0)
    rn.add_argument('--out')

    pf = sub.add_parser('prefs', help='your voicing preferences from logged blind A/Bs')
    pf.add_argument('--log', nargs='+', required=True, help='ab_log.json file(s)')
    pf.add_argument('--base', help='the base tune the variants were made from (knobs 0)')
    pf.add_argument('--context', help='learn only from the matching JSON listening context')
    pf.add_argument('--knobs', nargs='+', metavar='PATH=bass:X,treble:Y',
                    help='knob values for tunes the manifest/name does not describe')
    pf.add_argument('--out')

    fr = sub.add_parser('frames', help='per-block statistics of one MMM run (WAV or REW frames)')
    fr.add_argument('--wav', help='mic recording made during the MMM pass')
    fr.add_argument('--api-frames', help='rew_api.py rta-frames output')
    fr.add_argument('--cal', help='mic calibration file (applied to the WAV)')
    fr.add_argument('--fft', type=int, default=65536)
    fr.add_argument('--overlap', type=float)
    fr.add_argument('--rta-fraction', type=int, default=48)
    fr.add_argument('--spl-offset-db', type=float, help='dBFS to dB SPL, if known')
    fr.add_argument('--channel', type=int)
    fr.add_argument('--name', help='file name stem for the outputs')
    fr.add_argument('--out-dir', required=True)
    fr.add_argument('--out')

    ts = sub.add_parser('test-signal', help='EXPERIMENTAL: write a periodic test-signal WAV')
    ts.add_argument('--kind', choices=('pink-periodic', 'pink-stereo-uncorrelated', 'multitone-empty', 'lr-interleaved', 'quadrature', 'vocal-load', 'anti-phase'),
                    required=True)
    ts.add_argument('--wav-out', required=True, help='new .wav path (a .json description goes beside it)')
    ts.add_argument('--rate', type=int, default=48000)
    ts.add_argument('--fft', type=int, default=65536)
    ts.add_argument('--seconds', type=float, default=45.0)
    ts.add_argument('--level-dbfs', type=float, default=-15.0)
    ts.add_argument('--seed', type=int, default=1)
    ts.add_argument('--lo', type=float, default=15.0)
    ts.add_argument('--hi', type=float, default=20000.0)
    ts.add_argument('--empty-every', type=int, default=3)
    ts.add_argument('--lead-in', type=float, default=3.0)

    sga = sub.add_parser('signal-analyze', help='EXPERIMENTAL: analyse a recording of a test signal')
    sga.add_argument('--wav', required=True)
    sga.add_argument('--spec', required=True, help='the .json written beside the test signal')
    sga.add_argument('--channel', type=int)
    sga.add_argument('--hand-speed', type=float, default=0.3, help='mic speed, m/s')
    sga.add_argument('--out')

    se = sub.add_parser('session', help='read or record the intake session sidecar')
    se_sub = se.add_subparsers(dest='session_cmd', required=True)
    se_check = se_sub.add_parser('check', help='compare the sidecar against the tune hash')
    se_check.add_argument('--tune', required=True)
    se_save = se_sub.add_parser('save', help='record confirmed intake answers')
    se_save.add_argument('--tune', required=True)
    se_save.add_argument('--answers', required=True,
                         help='JSON object with any of: ' + ', '.join(SESSION_FIELDS))
    return ap


def main():
    args = build_parser().parse_args()
    try:
        _dispatch(args)
    except (ValueError, OSError) as exc:
        # An input problem, not a bug: one line an agent can act on instead of
        # a traceback that buries it. HELIX_TUNER_DEBUG=1 shows the traceback.
        if os.environ.get('HELIX_TUNER_DEBUG'):
            raise
        print('error: %s' % exc, file=sys.stderr)
        sys.exit(2)


# Reports are JSON. A mistyped --out must never replace a tune, a capture, or
# one of the command's own inputs: plan/apply is the only route that writes tunes.
_PROTECTED_OUT_SUFFIXES = ('.afpx', '.pct6', '.jssh', '.mdat', '.wav')


def _arg_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _arg_strings(item)


def _check_report_out(args):
    out = getattr(args, 'out', None)
    if not out:
        return
    if os.path.splitext(out)[1].lower() in _PROTECTED_OUT_SUFFIXES:
        raise ValueError('--out %s looks like a tune or capture file; reports are JSON, '
                         'so choose a new .json path' % out)
    if not os.path.exists(out):
        return
    for name, value in vars(args).items():
        if name == 'out':
            continue
        for text in _arg_strings(value):
            for path in {text, text.partition('=')[2]}:
                if path and os.path.exists(path) and os.path.samefile(path, out):
                    raise ValueError('--out %s is one of this command\'s inputs; '
                                     'refusing to overwrite it' % out)


def _dispatch(args):
    if args.cmd == 'selftest':
        _selftest()
    elif args.cmd == 'corpus-check':
        import audible_study
        import corpus
        _check_report_out(args)
        with open(args.spec, encoding='utf-8-sig') as fh:
            spec = json.load(fh)
        audible_study.protect_output(spec, os.path.dirname(os.path.abspath(args.spec)), args.out)
        report = corpus.replay(spec, os.path.dirname(os.path.abspath(args.spec)))
        text = json.dumps(report, indent=2, allow_nan=False)
        if args.out:
            with open(args.out, 'w', encoding='utf-8') as fh:
                fh.write(text)
            print('wrote %s' % args.out)
        else:
            print(text)
    elif args.cmd == 'audible-study':
        import audible_study
        _check_report_out(args)
        with open(args.spec, encoding='utf-8-sig') as fh:
            spec = json.load(fh)
        audible_study.protect_output(spec, os.path.dirname(os.path.abspath(args.spec)), args.out)
        report = audible_study.study(spec, os.path.dirname(os.path.abspath(args.spec)))
        text = json.dumps(report, indent=2, allow_nan=False)
        if args.out:
            with open(args.out, 'w', encoding='utf-8') as fh:
                fh.write(text)
            print('wrote %s' % args.out)
        else:
            print(text)
    elif args.cmd == 'quality-check':
        _check_report_out(args)
        with open(args.spec, encoding='utf-8-sig') as fh:
            spec = json.load(fh)
        report = judging.load_spec(spec, os.path.dirname(os.path.abspath(args.spec)))
        if args.out:
            for source in report['input_files']:
                if os.path.exists(args.out) and os.path.samefile(source, args.out):
                    raise ValueError('--out is a manifest input; refusing to overwrite it')
            with open(args.out, 'w', encoding='utf-8') as fh:
                json.dump(report, fh, indent=2, allow_nan=False)
            print('wrote %s' % args.out)
        else:
            print(json.dumps(report, indent=2, allow_nan=False))
    elif args.cmd == 'session':
        if args.session_cmd == 'check':
            print(json.dumps(session_check(args.tune), indent=2))
        else:
            with open(args.answers, encoding='utf-8') as fh:
                answers = json.load(fh)
            print('wrote %s' % session_save(args.tune, answers))
    elif args.cmd == 'plan':
        draft = create_plan(args.source, args.output)
        text = json.dumps(draft, indent=2)
        if args.out:
            with open(args.out, 'x', encoding='utf-8') as fh:
                fh.write(text)
            print('wrote %s' % args.out)
        else:
            print(text)
    elif args.cmd == 'apply':
        print(json.dumps(apply_plan(args.plan), indent=2))
    elif args.cmd in ('analyze', 'propose', 'source-audit', 'imaging', 'junction', 'probe', 'align', 'peak-budget',
                      'common-eq', 'hardware-inspect', 'umik-audit', 'rear-fill', 'diagnose-heard', 'binaural', 'lr-phase', 'driver-stress', 'audition', 'refine', 'ab-make', 'ab-result', 'mmm-compare', 'lr-match',
                      'verify', 'voice-variants', 'emma-volume', 'noise-check', 'bass-trials', 'voice-match', 'stereo-propose', 'stereo-refine',
                      'capture-plan', 'next', 'finish', 'capture-audit', 'coherence', 'mmm-align', 'stability', 'xo-check',
                      'acoustic-xo', 'bass-optimize',
                      'listening-level', 'road-noise', 'prefs', 'frames', 'test-signal',
                      'signal-analyze', 'trust-check'):
        _check_report_out(args)
        import mmm
        import frames as frames_mod
        import signals as signals_mod
        import planner
        import finish as finish_mod
        import trust as trust_mod
        import stereo_refine
        import bassopt
        import common_eq
        import driver_stress
        import audition
        import binaural
        import lr_phase
        import diagnose_heard
        import rear_fill
        import hardware_inspect
        import zero_loopback
        report = {'diagnose-heard': diagnose_heard.command, 'hardware-inspect': hardware_inspect.command,
                  'umik-audit': zero_loopback.command,
                  'rear-fill': rear_fill.command, 'binaural': binaural.command, 'lr-phase': lr_phase.command,
                  'driver-stress': driver_stress.command, 'audition': audition.command,
                  'common-eq': common_eq.command, 'analyze': analyze, 'propose': propose_cmd, 'source-audit': source_audit,
                  'imaging': imaging, 'junction': junction, 'probe': probe, 'align': align_cmd, 'peak-budget': peak_budget_cmd,
                  'refine': refine, 'ab-make': ab_make,
                  'ab-result': ab_result, 'mmm-compare': mmm_compare,
                  'lr-match': lr_match, 'verify': verify,
                  'voice-variants': voice_variants, 'emma-volume': emma_volume,
                  'noise-check': noise_check, 'bass-trials': audible.bass_trials,
                  'voice-match': audible.measured_voice_match, 'stereo-propose': audible.stereo_propose,
                  'stereo-refine': stereo_refine.command,
                  'capture-plan': planner.capture_plan_cmd, 'next': planner.next_cmd,
                  'finish': finish_mod.finish_cmd,
                  'capture-audit': capture_audit.cli, 'coherence': mmm.coherence_cmd,
                  'mmm-align': mmm.align4_cmd, 'stability': mmm.stability_cmd,
                  'xo-check': mmm.xo_check_cmd, 'acoustic-xo': mmm.acoustic_xo_cmd,
                  'bass-optimize': bassopt.bass_optimize_cmd,
                  'listening-level': mmm.listening_level_cmd,
                  'road-noise': mmm.road_noise_cmd, 'prefs': mmm.prefs_cmd,
                  'frames': frames_mod.run, 'test-signal': signals_mod.make_cmd,
                  'signal-analyze': signals_mod.analyze_cmd,
                  'trust-check': trust_mod.trust_cmd}[args.cmd](args)
        text = json.dumps(report, indent=2, default=_json_default)
        if getattr(args, 'out', None):
            with open(args.out, 'w', encoding='utf-8') as fh:
                fh.write(text)
            print('wrote %s' % args.out)
        else:
            print(text)


def _json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError('%r is not JSON serialisable' % type(value).__name__)


if __name__ == '__main__':
    main()
