# afpx.py -- generic Helix .afpx read / inspect / channel-detect / write / lint.
# No hardcoded channel map: driver roles are INFERRED from each channel's own
# crossover corners, then confirmed by the user. Works for any Helix DSP channel
# count. Encodings verified on P SIX DSP MK2 -- for other models, run a controlled
# round-trip (write, load in PC-Tool, export, diff) before trusting writes.
#
# CLI:
#   python afpx.py inspect  <file.afpx>            # channel roles + filters + free slots
#   python afpx.py channels <file.afpx> --json     # machine-readable channel map
import argparse
import json
import math
import re
import struct
import sys
import zlib


# ---------------------------------------------------------------- codec
def decode(path):
    with open(path, 'rb') as fh:
        raw = fh.read()
    return decode_bytes(raw, path)


# Byte-preserving text codec. 'surrogateescape' maps any byte that isn't valid
# UTF-8 to a lone surrogate and back to the same byte on encode, so untouched
# fields (paths in FN=, binary-ish attributes) round-trip exactly. 'replace'
# would substitute U+FFFD and silently rewrite those bytes on every write.
_TEXT_CODEC = ('utf-8', 'surrogateescape')


def decode_bytes(raw, source='<bytes>'):
    """Decode one immutable AFPX byte snapshot (byte-preserving text view)."""
    raw = bytes(raw)
    if len(raw) < 5:
        raise ValueError('file too short to be a valid .afpx: %s' % source)
    declared = struct.unpack('>I', raw[:4])[0]
    payload = zlib.decompress(raw[4:])
    if declared != len(payload):
        print('warning: header length %d != decoded length %d' % (declared, len(payload)),
              file=sys.stderr)
    return payload.decode(*_TEXT_CODEC)


def _encode_unchecked(xml, path):
    """Internal fixture/temp codec. Public outputs must be source-bound."""
    payload = xml.encode(*_TEXT_CODEC)
    with open(path, 'wb') as fh:
        fh.write(struct.pack('>I', len(payload)) + zlib.compress(payload, 9))


def _encode_exclusive_unchecked(xml, path):
    """Internal exclusive codec used only after a source-bound safety check."""
    payload = xml.encode(*_TEXT_CODEC)
    with open(path, 'xb') as fh:
        fh.write(struct.pack('>I', len(payload)) + zlib.compress(payload, 9))


def write_preserving_crossovers(source_path, xml, output_path):
    """Write one new AFPX only when every crossover stays in its source slot."""
    source_xml = decode(source_path)
    if semantic_xover_key(source_xml) != semantic_xover_key(xml):
        raise ValueError(
            'crossover state or channel/slot identity changed; refusing AFPX output')
    _encode_exclusive_unchecked(xml, output_path)


# ---------------------------------------------------------------- parsing
def attrs(tag):
    return dict(re.findall(r'([A-Za-z]+)="([^"]*)"', tag))


def channel_blocks(xml):
    return re.findall(r'<OC\b.*?</OC>', xml, re.S)


def filters(block):
    return re.findall(r'<Fil\b[^>]*/?>', block)


# Filter type codes (verified P SIX MK2). See references/afpx_format.md.
TYPE = {'1': 'free', '17': 'PEQ', '9': 'LP', '15': 'LP', '16': 'HP',
        '3': 'low_shelf', '4': 'high_shelf', '19': 'allpass1', '20': 'allpass2'}

# THE crossover type codes, in ONE place. T=9 is a confirmed low-pass code
# (VERIFIED 2026-07-07: a Butterworth-characteristic LP encoded as T=9, not
# T=15 -- see afpx_format.md). Anything that protects, detects, or infers
# crossovers must use this set, never a local literal tuple: the whole point
# of a verified format finding is that every guard enforces it.
CROSSOVER_TYPES = frozenset({'9', '15', '16'})

# Fields that define a crossover's STATE. FilBy is not optional here --
# FilBy="1" bypasses the filter section entirely (VERIFIED 2026-07-07 by
# controlled diff) with F/Q/G untouched, so a signature that omits it cannot
# see a crossover being switched off. On a tweeter that is a driver-damage
# scenario, not a tonal one.
CROSSOVER_FIELDS = ('T', 'F', 'Q', 'G', 'dF', 'FilBy')

# Fields that define any filter SLOT's state, for change counting. Also
# includes FilBy so bypassing an ordinary PEQ counts as a real change.
SLOT_FIELDS = ('T', 'F', 'Q', 'G', 'dF', 'I', 'FilBy')

# FilBy is only in .pct6 files. PC-Tool 4.80b .afpx files store the bypass per
# SECTION on the <OC> header instead: hpBy, lpBy and EqBy. HPi/LPi hold the
# crossover characteristic. All of them are part of a crossover's state.
# hpBy/lpBy are also "1" on a section whose slope is simply OFF (G=0).
XOVER_HEADER_FIELDS = ('hpBy', 'lpBy', 'EqBy', 'HPi', 'LPi')


def section_bypassed(oc_attrs, fil_attrs):
    """True when this filter is switched off by its own FilBy (.pct6) or by its
    section's flag on the <OC> header (.afpx)."""
    code = fil_attrs.get('T')
    flag = 'hpBy' if code == '16' else 'lpBy' if code in CROSSOVER_TYPES else 'EqBy'
    return fil_attrs.get('FilBy') == '1' or oc_attrs.get(flag) == '1'


def _header(block):
    return attrs(re.match(r'<OC\b[^>]*>', block).group(0))


def _xover_header_key(xml):
    return tuple(tuple((k, _header(b).get(k)) for k in XOVER_HEADER_FIELDS)
                 for b in channel_blocks(xml))


def holds_graphic_gain(a):
    """True when a T=1 slot stores gain (attrs dict of the slot).

    Whole real tunes keep a graphic EQ in T=1 slots (ISO centres, Q 4.3,
    0.25 dB steps), so such a slot is NOT free. Whether every one of them
    plays is not confirmed in PC-Tool: report it, never overwrite it silently."""
    if a.get('T') != '1':
        return False
    try:
        return float(a.get('G') or 0) != 0
    except ValueError:
        return True  # unreadable gain is not evidence of an empty slot


def graphic_note(summaries):
    """One plain sentence naming the channels whose T=1 slots store gain, or None."""
    held = ['ch%s %d' % (s.get('index', '?'), len(s['graphic_bands']))
            for s in summaries if s.get('graphic_bands')]
    if not held:
        return None
    return ('graphic-EQ bands with gain are stored in this tune (%s). They are not counted as free '
            'slots, and they are not in the modelled EQ, because the file alone does not prove they '
            'play. Check the EQ page in PC-Tool before changing EQ on these channels'
            % ', '.join(held))


def channel_summary(block):
    """Everything known about one output channel, incl. an INFERRED driver role."""
    fils = [attrs(f) for f in filters(block)]
    active = [a for a in fils if a.get('T') != '1']
    hp = next((a for a in fils if a.get('T') == '16'), None)
    # Lowpass isn't always T=15 -- VERIFIED 2026-07-07: a Butterworth-characteristic
    # lowpass on a real file was encoded as T=9, not T=15 (T=15 has so far only been
    # seen on Linkwitz-characteristic filters). The crossover type code family
    # appears to vary by characteristic (Linkwitz/Butterworth/Bessel/etc.), not
    # just by LP-vs-HP -- treat T=15/T=9 as the LP codes confirmed so far, not
    # necessarily the complete set. If a channel's role won't classify and it has
    # an unrecognized T code with a plausible crossover-like F/G/Q shape, that's
    # worth investigating rather than assuming it's just an unused/PEQ slot.
    lp = next((a for a in fils if a.get('T') in CROSSOVER_TYPES and a.get('T') != '16'), None)
    # On crossover filters, `G` encodes the SLOPE (dB/oct), not gain -- VERIFIED
    # 2026-07-07 by controlled diff: F="1000.00" G="0" matched a real screenshot
    # showing that LP's Slope as OFF, while F="6000.00" G="-12" matched "-12 dB/Oct"
    # on the HP of the same channel. G=="0" means the crossover is NOT actually
    # engaged -- its frequency must be ignored for role inference, even though the
    # frequency value is still present in the file.
    #
    # G!=0 is NOT sufficient to call a crossover "engaged", though -- VERIFIED
    # 2026-07-07 by a second controlled diff: toggling a filter section's own
    # "Bypass" button (in its header, separate from the Slope dropdown) flipped
    # FilBy 0->1 on BOTH the HP and LP of the same channel with G, F, and every
    # other value completely unchanged. So FilBy="1" means that filter section
    # is bypassed via its own header button, independent of what slope is
    # stored in G. A filter can hold a real slope value and still be bypassed.
    # Real .afpx files have no FilBy: there the flag is hpBy/lpBy on <OC>.
    oc_head = _header(block)
    hp_engaged = hp is not None and float(hp.get('G', 0)) != 0 and not section_bypassed(oc_head, hp)
    lp_engaged = lp is not None and float(lp.get('G', 0)) != 0 and not section_bypassed(oc_head, lp)
    hp_f = float(hp['F']) if hp_engaged else None
    lp_f = float(lp['F']) if lp_engaged else None
    role = infer_role(hp_f, lp_f)
    # Q on a CROSSOVER filter is usually NOT the operating parameter -- VERIFIED
    # 2026-08-01 against a user's live PC-Tool display. A file showed Q=0.7 on the
    # front mids, Q=0.5 on the sub lowpass and Q=1 on the rears, yet PC-Tool
    # reported EVERY channel as "Linkwitz-Riley -24 dB/Oct". The alignment lives in
    # the <OC>-level HPi/LPi index (uniform across all 8 active channels there),
    # not in the Fil tag's Q. The stored Q only becomes live when Characteristic is
    # set to "Self-define", which -- per the same PC-Tool screenshot -- also FORCES
    # Slope to -12 dB/Oct (greyed out). So you cannot have LR24 with a custom Q:
    # picking Self-define trades the 24 dB/oct slope for a 2nd-order filter whose
    # knee Q you control (Q>~0.8 puts a real gain peak just below the corner).
    # Same failure mode as the T=19 all-pass Q above: a number that looks
    # meaningful, isn't, and will happily support a confident wrong conclusion.
    # Three separate analyses "diagnosed" a resonant shoulder from these values
    # before one glance at the UI settled it. Report the index as authoritative
    # and mark the Q as merely stored. Do NOT reason about a decoded field's value
    # until you have established the field is actually live.
    # HPi/LPi mapping is not fully known -- 31/30 == LR24 on the one file confirmed
    # against a UI. Treat other values as unidentified rather than assuming.
    hp_char_idx = oc_head.get('HPi')
    lp_char_idx = oc_head.get('LPi')
    peqs = [(float(a['F']), float(a['Q']), float(a['G']))
            for a in fils if a.get('T') == '17' and float(a.get('G', 0)) != 0]
    # Q on a T=19 (1st-order all-pass) is not real data -- VERIFIED 2026-07-07:
    # PC-Tool shows "Q: N/A for 1st order" even when the file stores a nonzero
    # Q (likely left over from when the band was a 2nd-order all-pass). Report
    # None rather than a number that looks meaningful but isn't.
    apfs = [(TYPE[a['T']], float(a['F']), None if a['T'] == '19' else float(a.get('Q', 0)))
            for a in fils if a.get('T') in ('19', '20')]
    shelves = [(TYPE[a['T']], float(a['F']), float(a['Q']), float(a['G']))
               for a in fils if a.get('T') in ('3', '4') and float(a.get('G', 0)) != 0]
    free_mid = sum(1 for a in fils if a.get('T') == '1' and not holds_graphic_gain(a)
                   and a.get('dF') not in ('25', '32', '20000'))
    oc = attrs(re.match(r'<OC\b[^>]*>', block).group(0))
    # Polarity: CINV on the <OC> tag -- VERIFIED 2026-07-07 by controlled diff
    # (flipping polarity in PC-Tool flipped CINV 1->0 and changed nothing else
    # meaningful; the delay tag's PM/P attributes did NOT move). Trust CINV, not
    # PM -- see afpx_format.md for the full account of why PM was a false lead.
    polarity = None
    if 'CINV' in oc:
        polarity = 'inverted' if oc.get('CINV') == '1' else 'normal'
    # STABLE SLOT IDENTITY -- the positional index of every filter slot in this
    # channel, alongside its stored FN. `peqs`/`shelves`/`all_passes` above are
    # deliberately unchanged (callers pass them straight to cascade_db /
    # headroom_report as (F,Q,G) tuples), but they carry NO identity: two bands
    # 10% apart are indistinguishable once reduced to a tuple. Editing an
    # EXISTING filter therefore has no stable handle, and matching by nearest
    # frequency is genuinely ambiguous on real tunes -- a real 16-band channel
    # had five pairs within 10% of each other (129.4/136.9, 258.3/277.0,
    # 621.8/650.0, 1015.9/1115.0, 1236.6/1300.0). Re-centring 97 -> 100 Hz by
    # proximity could hit the wrong band, or create a duplicate instead of
    # moving one. Address a filter by (channel_index, slot_index) instead --
    # see write_filter_slot().
    slots = []
    for si, a in enumerate(fils):
        t = a.get('T')
        num = lambda k: float(a[k]) if k in a and a[k] not in ('', None) else None
        slots.append({
            'slot_index': si,
            'apf_i_raw': a.get('I') if t in ('19', '20') else None,
            'fn': a.get('FN'),
            'type_code': t,
            'type': 'graphic EQ' if holds_graphic_gain(a) else TYPE.get(t, 'unknown:%s' % t),
            'F': num('F'), 'Q': num('Q'), 'G': num('G'), 'dF': a.get('dF'),
            'bypassed': section_bypassed(oc_head, a),
            # 'free' means genuinely available to convert to a new PEQ
            'free': t == '1' and not holds_graphic_gain(a),
            # a T=17 with G==0 occupies a slot but does nothing audible
            'active': t != '1' and not (t == '17' and (num('G') or 0.0) == 0.0),
        })
    return {
        'slots': slots, 'mt_raw': oc.get('MT'),
        'hp_hz': hp_f, 'lp_hz': lp_f, 'inferred_role': role,
        # Slope in dB/oct: a crossover filter's G holds it (VERIFIED 2026-07-07,
        # see above). None when the section is not engaged.
        'hp_slope_db_oct': abs(float(hp['G'])) if hp_engaged else None,
        'lp_slope_db_oct': abs(float(lp['G'])) if lp_engaged else None,
        # Alignment/characteristic index -- AUTHORITATIVE, unlike the Q below.
        'hp_char_idx': hp_char_idx, 'lp_char_idx': lp_char_idx,
        # Stored crossover Q. Only live when Characteristic == "Self-define"
        # (which also forces -12 dB/Oct). Under Linkwitz/Butterworth/Bessel this
        # is leftover state -- do not read a slope or a resonance from it.
        'hp_q_stored_not_live': float(hp['Q']) if hp is not None and 'Q' in hp else None,
        'lp_q_stored_not_live': float(lp['Q']) if lp is not None and 'Q' in lp else None,
        'active_filter_count': len(active),
        'peqs': peqs, 'all_passes': apfs, 'shelves': shelves,
        # T=1 slots that store gain: reported, never offered as free
        'graphic_bands': [{'slot_index': s['slot_index'], 'F': s['F'], 'Q': s['Q'], 'G': s['G'],
                           'bypassed': s['bypassed']} for s in slots if s['type'] == 'graphic EQ'],
        'free_middle_slots': free_mid,
        'low_shelf_slot_free': any(a.get('T') == '1' and a.get('dF') == '25' and not holds_graphic_gain(a) for a in fils),
        'high_shelf_slot_free': any(a.get('T') == '1' and a.get('dF') == '20000' and not holds_graphic_gain(a) for a in fils),
        'polarity': polarity, 'cinv_raw': oc.get('CINV'),
        'delay_samples': oc.get('__delay__'),  # filled in by channels()
    }


def infer_role(hp_hz, lp_hz):
    """Classify a driver from its crossover band. Heuristic -- the user confirms.
    Order matters: check the specific bands before the catch-all 'wide'."""
    if lp_hz is not None and lp_hz <= 120:
        return 'sub'
    if hp_hz is not None and hp_hz >= 1500:
        return 'tweeter'
    if hp_hz is not None and hp_hz <= 250 and lp_hz is not None and lp_hz <= 4000:
        return 'midbass/mid'
    if hp_hz is not None and 250 < hp_hz < 1500:
        return 'midrange'
    if (hp_hz is None or hp_hz <= 60) and (lp_hz is None or lp_hz >= 6000):
        return 'wide/full-range?'
    return 'unknown (confirm manually)'


def _input_channel_spans(xml):
    return list(re.finditer(r'<IC\b(?![^>]*/>)[^>]*>.*?</IC>', xml, re.S))


def _output_delay_matches(xml):
    ic_spans = _input_channel_spans(xml)
    return [
        m for m in re.finditer(r'<T [^>]*/?>', xml)
        if not any(ic.start() <= m.start() < ic.end() for ic in ic_spans)
    ]


def delay_tags(xml):
    return [m.group(0) for m in _output_delay_matches(xml)]


def check_layout(xml, delays=False):
    """Refuse to write into a file whose channel layout is not the verified one:
    one <OC> block per output channel, never nested -- and, for a delay or
    phase write (delays=True), one output <T> delay tag per channel (excluding
    <T> tags inside balanced, non-nested <IC>...</IC> input blocks, which real
    P SIX DSP MK2 exports include). Channels and delays are found by position,
    so a file with extra blocks or stray delay tags -- for example one saved
    with Virtual Channel Processing switched on, whose layout has not been
    checked -- could put an edit on the wrong channel.
    Reading such a file is still allowed."""
    opens = len(re.findall(r'<OC\b', xml))
    closes = xml.count('</OC>')
    blocks = len(channel_blocks(xml))
    ic_opens = len(re.findall(r'<IC\b(?![^>]*/>)[^>]*>', xml))
    ic_closes = xml.count('</IC>')
    ic_blocks = len(_input_channel_spans(xml))
    tags = len(delay_tags(xml))
    ic_bad = delays and not (ic_opens == ic_closes == ic_blocks)
    if not opens == closes == blocks or ic_bad or (delays and tags != blocks):
        raise ValueError('refusing to write: this file has %d channel blocks (%d opening tags, %d closing) '
                         'and %d delay tags, where the verified layout has one of each per channel. If '
                         'it was saved with Virtual Channel Processing on, its layout has not been '
                         'checked yet: switch VCP off, or send a VCP file to have it verified'
                         % (blocks, opens, closes, tags))


def channels(xml):
    """List every channel with inferred role, filters, delay, free slots.
    Also guesses L/R pairing from adjacent same-role channels."""
    blocks = channel_blocks(xml)
    delays = [attrs(t) for t in delay_tags(xml)]
    out = []
    for i, b in enumerate(blocks):
        s = channel_summary(b)
        if i < len(delays):
            s['delay_samples'] = delays[i].get('T')
            # Polarity comes from CINV on <OC> (set in channel_summary) -- VERIFIED
            # 2026-07-07, see afpx_format.md. The delay tag's PM/P attributes are
            # kept here only as raw context; they do NOT reliably encode polarity
            # (confirmed: PM/P stayed identical across a real polarity flip).
            s['polarity_delay_tag_raw'] = {'PM': delays[i].get('PM'), 'P': delays[i].get('P')}
            # P is the channel Phase control in degrees -- VERIFIED 2026-10-01 by
            # controlled diff on a P SIX DSP MK2 tune (PC-Tool 4.80b): setting
            # one channel's Phase to 84.375 changed exactly P="0" -> P="84.375".
            try:
                s['phase_deg'] = float(delays[i]['P']) if 'P' in delays[i] else None
            except ValueError:
                s['phase_deg'] = None
            s['fine_phase_available'] = fine_phase_available(delays[i])
        # The Phase control is stated at the channel's configured crossover:
        # its low-pass on a subwoofer channel, its high-pass otherwise.
        s['phase_reference_hz'] = (s.get('lp_hz') if s.get('inferred_role') == 'sub'
                                   else s.get('hp_hz'))
        s['index'] = i
        out.append(s)
    # pair guess: consecutive equal-role channels are likely L/R
    for i in range(0, len(out) - 1, 2):
        if out[i]['inferred_role'] == out[i + 1]['inferred_role']:
            out[i]['pair_guess'] = out[i + 1]['pair_guess'] = (i, i + 1)
    return out


# ---------------------------------------------------------------- lint
def semantic_delay_key(xml):
    """Order-independent -- PC-Tool reorders attributes inside <T> tags on save."""
    return [tuple(sorted(attrs(t).items())) for t in delay_tags(xml)]


def semantic_xover_key(xml):
    """Channel/slot-bound signature of every crossover's full state. Uses the
    central CROSSOVER_TYPES/CROSSOVER_FIELDS so it can't drift out of step
    with what channel_summary() already treats as a crossover."""
    return tuple(
        (channel_index, slot_index,
         tuple((key, attrs(filter_tag).get(key)) for key in CROSSOVER_FIELDS))
        for channel_index, block in enumerate(channel_blocks(xml))
        for slot_index, filter_tag in enumerate(filters(block))
        if attrs(filter_tag).get('T') in CROSSOVER_TYPES
    ) + (_xover_header_key(xml),)


# ---------------------------------------------------------------- delay write
# WRITE_DELAY_SAMPLES is a real, verified capability -- but this does NOT
# change the project's standing rule (helix_hardware.md, SKILL.md): delay
# writes are USER-INITIATED and EXPLICITLY CONFIRMED only, never applied
# automatically from an analysis result. This function makes the write
# possible and safe (touches only the one intended T= value; verify_
# delay_write proves nothing else moved); it does not authorize when to call
# it. Only writes the T= (samples) attribute -- never PM/P, which are NOT
# confirmed to mean polarity (see afpx_format.md) and are left untouched.
def write_delay_samples(xml, channel_index, samples):
    """Write ONLY the T= (delay, in samples) attribute on the delay tag for
    channel_index -- every other attribute on that tag (PM, P, ...) stays
    byte-identical, and every other channel's delay tag is untouched.
    channel_index is position-matched to channel_blocks()/channels() order,
    the same convention already used for reading. samples must be a
    non-negative integer (the DSP's actual internal rate determines what
    physical delay that represents -- convert with tunelib.ms_to_samples
    using the CONFIRMED rate for this unit, never assume 96 kHz)."""
    check_layout(xml, delays=True)
    samples = int(round(samples))
    if samples < 0:
        raise ValueError('delay samples must be non-negative: %d' % samples)
    matches = _output_delay_matches(xml)
    if channel_index < 0 or channel_index >= len(matches):
        raise ValueError('channel_index %d out of range (%d delay tags found)'
                         % (channel_index, len(matches)))
    m = matches[channel_index]
    old_tag = m.group(0)
    if not re.search(r'(?<![A-Za-z])T="[^"]*"', old_tag):
        raise ValueError('could not find a T= attribute in tag: %s' % old_tag)
    new_tag = re.sub(r'(?<![A-Za-z])T="[^"]*"', 'T="%d"' % samples, old_tag, count=1)
    return xml[:m.start()] + new_tag + xml[m.end():]


PHASE_STEP_DEG = 360.0 / 64.0
# Audiotec Fischer knowledge base (DSP PC-Tool > Time alignment): the fine
# Phase slider exists only on channels the IO menu defines as subwoofer or
# mid/high in a fully active system; "low" and "fullrange" channels get
# polarity only (0/180 deg). On a real P SIX MK2 tune PM read "4" on exactly
# the High and Subwoofer channels and "1" on the Low and Full ones, so PM="4"
# is read as "fine phase available" -- an observed correlation consistent with
# the documented rule, used to FAIL CLOSED: anything else refuses a write.
FINE_PHASE_PM = '4'


def fine_phase_available(delay_tag_attrs):
    return delay_tag_attrs.get('PM') == FINE_PHASE_PM
PHASE_MAX_DEG = 360.0 - PHASE_STEP_DEG


def _fmt_phase(degrees):
    return ('%.3f' % degrees).rstrip('0').rstrip('.')


def write_phase_rotation(xml, channel_index, degrees):
    """Write ONLY the P= attribute (channel Phase control, degrees) on
    channel_index's delay tag. Storage VERIFIED by controlled diff on a real
    P SIX MK2 tune (2026-10-01); every other byte stays identical.

    The angle must sit on PC-Tool's grid (multiples of 5.625 deg, 0-354.375):
    an off-grid value is refused rather than rounded, because the caller must
    have seen and confirmed the exact number that lands. What the processor
    BUILDS from the angle (one Q=1 all-pass at the channel's crossover) is
    modelled in tunelib.helix_phase_rotation -- measured on a DSP ULTRA S;
    tunelib.phase_control_check verifies it on another unit."""
    check_layout(xml, delays=True)
    degrees = float(degrees)
    if not math.isfinite(degrees) or degrees < 0 or degrees > PHASE_MAX_DEG + 1e-9:
        raise ValueError('phase must be 0-%.3f deg: %r' % (PHASE_MAX_DEG, degrees))
    steps = degrees / PHASE_STEP_DEG
    if abs(steps - round(steps)) > 1e-9:
        raise ValueError('phase %r deg is off the 5.625 deg grid' % degrees)
    matches = _output_delay_matches(xml)
    if channel_index < 0 or channel_index >= len(matches):
        raise ValueError('channel_index %d out of range (%d delay tags found)'
                         % (channel_index, len(matches)))
    m = matches[channel_index]
    old_tag = m.group(0)
    if not re.search(r'(?<![A-Za-z])P="[^"]*"', old_tag):
        raise ValueError('no P= attribute in tag %s -- unknown layout, refusing' % old_tag)
    if not fine_phase_available(attrs(old_tag)):
        raise ValueError('channel %d is set up for polarity only (PM=%r): PC-Tool offers '
                         'the 5.625 deg Phase control only on subwoofer and mid/high '
                         'channels of a fully active system -- change the channel type '
                         'in the IO menu first if a fine phase is really wanted'
                         % (channel_index, attrs(old_tag).get('PM')))
    new_tag = re.sub(r'(?<![A-Za-z])P="[^"]*"', 'P="%s"' % _fmt_phase(degrees),
                     old_tag, count=1)
    return xml[:m.start()] + new_tag + xml[m.end():]


def verify_phase_write(old_xml, new_xml, channel_index, expected_degrees):
    """Like verify_delay_write, for P: channel_index's P equals the expected
    angle numerically, its other delay-tag attributes are byte-identical,
    every other delay tag is unchanged, and every <OC> block is unchanged
    apart from that one tag. Returns {'pass': bool, 'errors': [...]}."""
    old_raw, new_raw = delay_tags(old_xml), delay_tags(new_xml)
    errors = []
    if len(old_raw) != len(new_raw):
        return {'pass': False,
                'errors': ['delay tag count changed (%d -> %d)' % (len(old_raw), len(new_raw))]}
    for i, (o, n) in enumerate(zip(map(attrs, old_raw), map(attrs, new_raw))):
        if i == channel_index:
            try:
                ok = abs(float(n.get('P')) - float(expected_degrees)) < 1e-6
            except (TypeError, ValueError):
                ok = False
            if not ok:
                errors.append('ch%d: P is %r, expected %r' % (i, n.get('P'), expected_degrees))
            if {k: v for k, v in o.items() if k != 'P'} != {k: v for k, v in n.items() if k != 'P'}:
                errors.append('ch%d: attributes other than P changed' % i)
        elif o != n:
            errors.append('ch%d: delay tag changed unexpectedly' % i)
    old_blocks, new_blocks = channel_blocks(old_xml), channel_blocks(new_xml)
    if len(old_blocks) != len(new_blocks):
        errors.append('channel count changed unexpectedly')
    else:
        for i, (ob, nb) in enumerate(zip(old_blocks, new_blocks)):
            if i == channel_index and i < len(old_raw):
                ob = ob.replace(old_raw[i], '', 1)
                nb = nb.replace(new_raw[i], '', 1)
            if ob != nb:
                errors.append('ch%d: <OC> block content changed unexpectedly' % i)
    if [m.group(0) for m in _input_channel_spans(old_xml)] != [m.group(0) for m in _input_channel_spans(new_xml)]:
        errors.append('input channel (<IC>) blocks changed unexpectedly')
    return {'pass': not errors, 'errors': errors}


def verify_delay_write(old_xml, new_xml, channel_index, expected_samples):
    """Strong, SPECIFIC verification for a delay write -- deliberately stronger
    than roundtrip_lint(allow_delay=True), which only checks THAT delay tags
    changed, not WHAT changed or whether anything else moved too. Confirms:
      - channel_index's new T is exactly expected_samples;
      - channel_index's other delay-tag attributes (PM, P, ...) are BYTE-
        IDENTICAL to before -- only T should have moved;
      - every OTHER channel's delay tag is completely unchanged;
      - every <OC> block's content (filters, CINV/polarity, etc.) is
        completely unchanged -- confirms the write really touched nothing
        else in the whole file.
    Returns {'pass': bool, 'errors': [...]}.

    BUG FIXED 2026-08-08 (found via a real user session, not synthetic
    testing): on real P SIX MK2 exports the per-channel `<T .../>` delay tag
    lives INSIDE that channel's `<OC>...</OC>` block, not after it. The old
    OC-block-content check compared the two blocks byte-for-byte with no
    exception for the tag this function's own caller had just changed on
    purpose -- so it reported a false failure on every single correct delay
    write on that file layout, 100% of the time. It went undetected because
    the synthetic self-test fixture placed the delay tags AFTER </ATF>,
    matching an older/simplified layout, not the real nested one -- a "check
    that cannot fail" in the opposite direction from the usual case (this one
    could not PASS on real input, rather than couldn't fail on bad input).
    Confirmed via direct byte-level diff of a real file: a single-channel
    delay write produced exactly 2 changed characters in a 25KB file, with
    the intended <T .../> tag as the sole differing line -- yet the old
    checker still reported OC-block corruption on that channel. Fixed by
    excluding channel_index's own (before, after) delay-tag substrings from
    the OC-block equality check for that one channel only; every other
    channel's OC block is still compared byte-for-byte, so unrelated
    collateral edits are still caught."""
    old_delay_tags_raw = delay_tags(old_xml)
    new_delay_tags_raw = delay_tags(new_xml)
    old_delays = [attrs(t) for t in old_delay_tags_raw]
    new_delays = [attrs(t) for t in new_delay_tags_raw]
    errors = []
    if len(old_delays) != len(new_delays):
        return {'pass': False,
                'errors': ['delay tag count changed (%d -> %d)' % (len(old_delays), len(new_delays))]}
    expected_str = str(int(round(expected_samples)))
    for i, (o, n) in enumerate(zip(old_delays, new_delays)):
        if i == channel_index:
            if n.get('T') != expected_str:
                errors.append('ch%d: T is %r, expected %r' % (i, n.get('T'), expected_str))
            other_old = {k: v for k, v in o.items() if k != 'T'}
            other_new = {k: v for k, v in n.items() if k != 'T'}
            if other_old != other_new:
                errors.append('ch%d: attributes other than T changed (old=%r new=%r)'
                              % (i, other_old, other_new))
        elif o != n:
            errors.append('ch%d: delay tag changed unexpectedly (old=%r new=%r)' % (i, o, n))
    old_blocks, new_blocks = channel_blocks(old_xml), channel_blocks(new_xml)
    if len(old_blocks) != len(new_blocks):
        errors.append('channel count changed unexpectedly')
    else:
        for i, (ob, nb) in enumerate(zip(old_blocks, new_blocks)):
            ob_cmp, nb_cmp = ob, nb
            if i == channel_index and i < len(old_delay_tags_raw):
                # Strip the one tag this write intentionally changed (a no-op
                # .replace if that tag isn't actually inside this OC block on
                # a file where delay tags live elsewhere -- safe either way).
                ob_cmp = ob_cmp.replace(old_delay_tags_raw[i], '', 1)
                nb_cmp = nb_cmp.replace(new_delay_tags_raw[i], '', 1)
            if ob_cmp != nb_cmp:
                errors.append('ch%d: <OC> block content changed unexpectedly '
                              '(only the delay tag should differ)' % i)
    if [m.group(0) for m in _input_channel_spans(old_xml)] != [m.group(0) for m in _input_channel_spans(new_xml)]:
        errors.append('input channel (<IC>) blocks changed unexpectedly')
    return {'pass': not errors, 'errors': errors}


# ---------------------------------------------------------------- slot write
# Edit an EXISTING filter by stable (channel_index, slot_index) identity.
#
# Why this exists: every other writer here either converts a FREE slot into a
# new PEQ or touches a per-channel scalar. Modifying a filter that is already
# there had no safe handle, because channel_summary()'s `peqs` reduces bands to
# (F,Q,G) tuples with no identity -- so "move the 97 Hz band to 100 Hz" could
# only be expressed as "find the band nearest 97 Hz", which is ambiguous when
# neighbouring bands sit within ~10% (common: one real channel had five such
# pairs). Proximity matching can retune the wrong band, or -- if the caller
# writes rather than edits -- leave the original in place and create a
# duplicate at the new frequency.
#
# Deliberately NOT a policy decision: this is the mechanism for expressing an
# edit precisely. Whether an existing filter SHOULD be relaxed, re-centred or
# removed is a judgement call that still needs measured justification and the
# same per-change user confirmation as any other write.
def write_filter_slot(xml, channel_index, slot_index, F=None, Q=None, G=None,
                      type_code=None):
    """Rewrite one filter slot's attributes in place. Only the attributes you
    pass are changed; everything else on that tag (FN, dF, I, FilBy, ...) is
    left byte-identical, and no other slot or channel is touched.

    Set type_code='1' to FREE a slot (removal); its gain is always written as
    0, so no old gain is left behind. Refuses every crossover-slot
    edit unconditionally, so neither a mis-indexed edit nor a caller override
    can silently retune or disable driver protection.

    Returns the new XML. Verify with verify_slot_write()."""
    check_layout(xml)
    # Positions come from the match itself, never from searching for the
    # block's text: two channels with identical settings are identical text,
    # and a text search would edit the first of them.
    spans = list(re.finditer(r'<OC\b.*?</OC>', xml, re.S))
    if channel_index < 0 or channel_index >= len(spans):
        raise ValueError('channel_index %d out of range (%d channels)'
                         % (channel_index, len(spans)))
    block = spans[channel_index].group(0)
    fil_ms = list(re.finditer(r'<Fil\b[^>]*/?>', block))
    if slot_index < 0 or slot_index >= len(fil_ms):
        raise ValueError('slot_index %d out of range (ch%d has %d filter slots)'
                         % (slot_index, channel_index, len(fil_ms)))
    m = fil_ms[slot_index]
    old_tag = m.group(0)
    a = attrs(old_tag)
    if a.get('T') in CROSSOVER_TYPES:
        raise ValueError(
            'ch%d slot %d is a crossover (T=%s) -- refusing to edit. Crossovers '
            'cannot be written or changed by this tool.'
            % (channel_index, slot_index, a.get('T')))
    if a.get('T') not in TYPE:
        raise ValueError(
            'ch%d slot %d holds a filter type this tool does not know (T=%s). It may be a '
            'crossover, so it is left alone. Change it in PC-Tool instead.'
            % (channel_index, slot_index, a.get('T')))
    requested_type = str(type_code) if type_code is not None else a.get('T')
    if requested_type == '1':
        if type_code is None:
            raise ValueError("ch%d slot %d is not a PEQ (T=1): set type_code '17' to make it one, "
                             "or type_code '1' to clear it" % (channel_index, slot_index))
        if G is not None and float(G) != 0:
            raise ValueError('ch%d slot %d: a freed slot must have 0 dB gain'
                             % (channel_index, slot_index))
        G = 0.0
        if F is not None or Q is not None:
            validate_peq_band_attrs(a.get('F') if F is None else F, a.get('Q') if Q is None else Q, G)
    if requested_type in CROSSOVER_TYPES:
        raise ValueError(
            'ch%d slot %d requested crossover type T=%s -- refusing to create '
            'or change a crossover.' % (channel_index, slot_index, requested_type))
    if _header(block).get('EqBy') == '1':
        raise ValueError(
            'ch%d: the EQ section is bypassed (EqBy=1), so this edit would do nothing. '
            'Switch the EQ back on in PC-Tool, save, and measure again first' % channel_index)

    updates = {}
    if type_code is not None:
        updates['T'] = str(type_code)
    if F is not None:
        updates['F'] = '%.2f' % float(F)
    if Q is not None:
        updates['Q'] = ('%g' % float(Q))
    if G is not None:
        updates['G'] = ('%g' % float(G))
    if not updates:
        raise ValueError('nothing to change -- pass at least one of F/Q/G/type_code')
    target_type = updates.get('T', a.get('T'))
    if target_type == '19' and Q is not None:
        raise ValueError('1st-order all-pass has no Q; omit Q for T=19')
    validate_filter_band_attrs(target_type,
                               updates.get('F', a.get('F')),
                               updates.get('Q', a.get('Q')),
                               updates.get('G', a.get('G')))

    new_tag = old_tag
    for k, v in updates.items():
        if re.search(r'(?<![A-Za-z])%s="[^"]*"' % k, new_tag):
            new_tag = re.sub(r'(?<![A-Za-z])%s="[^"]*"' % k, '%s="%s"' % (k, v),
                             new_tag, count=1)
        else:  # attribute absent -- insert before the closing marker
            new_tag = re.sub(r'\s*/?>$', ' %s="%s"/>' % (k, v), new_tag, count=1)
    b0 = spans[channel_index].start()
    new_block = block[:m.start()] + new_tag + block[m.end():]
    return xml[:b0] + new_block + xml[b0 + len(block):]


def validate_peq_band_attrs(F, Q, G):
    """Hardware-limit check on raw attribute strings (P SIX: G -15..+6,
    Q 0.5..15, F 20..20000). Mirrors tunelib.validate_peq_band without
    importing it, so afpx.py stays dependency-free."""
    F, Q, G = float(F), float(Q), float(G)
    if not (20.0 <= F <= 20000.0):
        raise ValueError('F %g Hz out of range 20..20000' % F)
    if not (0.5 <= Q <= 15.0):
        raise ValueError('Q %g out of range 0.5..15' % Q)
    if not (-15.0 <= G <= 6.0):
        raise ValueError('G %g dB out of hardware range -15..+6' % G)


def validate_filter_band_attrs(type_code, F, Q, G):
    """Validate the live parameters for writable Helix filter types.

    T=19 deliberately ignores its stored Q because PC-Tool exposes no Q for a
    first-order all-pass; write_filter_slot separately refuses an explicitly
    requested Q edit for that type.
    """
    if type_code not in {'17', '3', '4', '19', '20'}:
        return
    try:
        F, G = float(F), float(G)
        Q_value = float(Q)
    except (TypeError, ValueError):
        raise ValueError('filter F/Q/G must be numeric')
    if not all(math.isfinite(v) for v in (F, Q_value, G)):
        raise ValueError('filter F/Q/G must be finite')
    if not (20.0 <= F <= 20000.0):
        raise ValueError('F %g Hz out of range 20..20000' % F)
    if type_code == '17':
        validate_peq_band_attrs(F, Q_value, G)
    elif type_code in {'3', '4'}:
        if not (0.1 <= Q_value <= 2.0):
            raise ValueError('shelf Q %g out of range 0.1..2' % Q_value)
        if not (-15.0 <= G <= 6.0):
            raise ValueError('shelf gain %g dB out of Helix range -15..+6' % G)
        if abs(G * 4.0 - round(G * 4.0)) > 1e-9:
            raise ValueError('shelf gain must use 0.25 dB steps: %g' % G)
    elif type_code == '19':
        if G != 0.0:
            raise ValueError('all-pass gain must be exactly 0 dB')
    elif type_code == '20':
        if Q_value <= 0.0:
            raise ValueError('2nd-order all-pass Q must be positive')
        if G != 0.0:
            raise ValueError('all-pass gain must be exactly 0 dB')


def verify_slot_write(old_xml, new_xml, channel_index, slot_index, expect):
    """Confirm a by-slot edit: the target slot matches `expect` (dict of
    attribute name -> expected value, e.g. {'F': '100.00'}), its other
    attributes are byte-identical, and EVERY other slot in every channel is
    unchanged. Also confirms delays and crossover state did not move.
    Returns {'pass': bool, 'errors': [...]}."""
    errors = []
    ob, nb = channel_blocks(old_xml), channel_blocks(new_xml)
    if len(ob) != len(nb):
        return {'pass': False, 'errors': ['channel count changed']}
    for ci, (o, n) in enumerate(zip(ob, nb)):
        of, nf = filters(o), filters(n)
        if len(of) != len(nf):
            errors.append('ch%d: slot count changed (%d -> %d)' % (ci, len(of), len(nf)))
            continue
        for si, (ot, nt) in enumerate(zip(of, nf)):
            if ci == channel_index and si == slot_index:
                oa, na = attrs(ot), attrs(nt)
                for k, want in expect.items():
                    if na.get(k) != want:
                        errors.append('ch%d slot %d: %s is %r, expected %r'
                                      % (ci, si, k, na.get(k), want))
                rest_o = {k: v for k, v in oa.items() if k not in expect}
                rest_n = {k: v for k, v in na.items() if k not in expect}
                if rest_o != rest_n:
                    errors.append('ch%d slot %d: unintended attribute change (%r -> %r)'
                                  % (ci, si, rest_o, rest_n))
            elif ot != nt:
                errors.append('ch%d slot %d changed unexpectedly' % (ci, si))
    if semantic_delay_key(old_xml) != semantic_delay_key(new_xml):
        errors.append('delays changed -- a slot edit must not touch timing')
    if semantic_xover_key(old_xml) != semantic_xover_key(new_xml):
        errors.append('crossover filters changed -- a slot edit must preserve them')
    return {'pass': not errors, 'errors': errors}


# ---------------------------------------------------------------- output trim
# tunelib.headroom_report already COMPUTES recommended_trim_db when a boost
# stack risks clipping -- but until now there was no way to APPLY it, so the
# recommendation just sat in a report and the user had to find the output
# level control in PC-Tool by hand. This closes that loop.
#
# The output level lives in a <Vol L="..."/> tag inside each <OC> block, where
# L is LINEAR amplitude (dB = 20*log10(L)) -- VERIFIED 2026-07-14 by reading
# real files: a mid channel at L="0.7286181745132278" = -2.75 dB matched its
# PC-Tool output trim, and that trim was exactly what offset a +2.7 dB PEQ
# cascade peak (which is why headroom_report's clip_risk on that channel was
# a false alarm -- it only sees the PEQ stage, not the output trim).
#
# GOTCHA THAT WOULD SILENTLY CORRUPT A WRITE: there are FEWER <Vol> tags than
# channels -- unused/empty output channels have no <Vol> tag at all (a real
# 10-channel file had Vol in ch0-ch7 only). So the Nth <Vol> tag in the file
# is NOT channel N. These functions map each Vol tag to its containing <OC>
# block and index by CHANNEL, matching channels()/channel_blocks() order like
# every other function here. Never index Vol tags positionally.
#
# SAFETY BY CONSTRUCTION, not just by convention: trim_db must be <= 0 and
# >= min_trim_db (default -6). This can only ever ATTENUATE. Unlike the delay
# write (which is gated by user confirmation but could be given a bad number),
# a trim write is structurally incapable of raising output level or pushing a
# channel further into clipping. It still follows the same standing rule --
# user-initiated, explicitly confirmed for that specific change, verified
# after -- because it IS an audible level change to their tune.
def _vol_spans(xml):
    """[(channel_index, match)] for every <Vol> tag, mapped to the <OC> block
    it lives inside. Channels with no <Vol> tag are simply absent."""
    out = []
    for i, m in enumerate(re.finditer(r'<OC\b.*?</OC>', xml, re.S)):
        block, base = m.group(0), m.start()
        v = re.search(r'<Vol\b[^>]*/?>', block)
        if v:
            out.append((i, base + v.start(), base + v.end(), v.group(0)))
    return out


def read_output_levels(xml):
    """{channel_index: {'L': float, 'db': float, 'tag': str}} for channels that
    have a <Vol> tag. dB = 20*log10(L); L=1.0 is unity (0 dB)."""
    import math
    out = {}
    for ci, s, e, tag in _vol_spans(xml):
        a = attrs(tag)
        if 'L' not in a:
            continue
        L = float(a['L'])
        out[ci] = {'L': L, 'db': (20.0 * math.log10(L) if L > 0 else float('-inf')),
                   'tag': tag}
    return out


def write_output_trim(xml, trims_db, min_trim_db=-6.0):
    """Apply protective output attenuation. trims_db: {channel_index: dB},
    every value <= 0 (attenuation only) and >= min_trim_db. The trim is
    RELATIVE to the channel's existing level -- new_L = old_L * 10**(dB/20) --
    so it composes with whatever trim the user already had rather than
    replacing it. Only the L= attribute moves; T=/i= and every other tag in
    the file stay byte-identical. Returns the new XML.

    Use tunelib.headroom_report(...)['recommended_trim_db'] to source the
    number, but read the channel's CURRENT level first (read_output_levels)
    and tell the user both the current and resulting dB -- an existing trim
    may already cover the risk (see the false-alarm note above)."""
    check_layout(xml)
    if not trims_db:
        raise ValueError('trims_db is empty -- nothing to write')
    spans = {ci: (s, e, tag) for ci, s, e, tag in _vol_spans(xml)}
    for ci, db in sorted(trims_db.items()):
        if db > 0:
            raise ValueError('ch%d: trim must be <= 0 dB (attenuation only), got %+.2f'
                             % (ci, db))
        if db < min_trim_db:
            raise ValueError('ch%d: trim %+.2f dB exceeds the %+.1f dB safety floor'
                             % (ci, db, min_trim_db))
        if ci not in spans:
            raise ValueError('ch%d has no <Vol> tag (unused channel?) -- channels '
                             'with a Vol tag: %s' % (ci, sorted(spans)))
    # apply right-to-left so earlier offsets stay valid
    new_xml = xml
    for ci in sorted(trims_db, key=lambda c: spans[c][0], reverse=True):
        s, e, tag = spans[ci]
        a = attrs(tag)
        if 'L' not in a:
            raise ValueError('ch%d: <Vol> tag has no L= attribute: %s' % (ci, tag))
        new_L = float(a['L']) * (10.0 ** (trims_db[ci] / 20.0))
        new_tag = re.sub(r'(?<![A-Za-z])L="[^"]*"', 'L="%r"' % new_L, tag, count=1)
        new_xml = new_xml[:s] + new_tag + new_xml[e:]
    return new_xml


def verify_output_trim_write(old_xml, new_xml, trims_db, tol_db=0.01):
    """Strong verification for a trim write. Confirms:
      - each trimmed channel's new level is old + trim_db (within tol_db);
      - the change is ATTENUATION (new level strictly <= old, per channel);
      - every other channel's <Vol> tag is BYTE-IDENTICAL;
      - the trimmed tags' other attributes (T=, i=) are unchanged;
      - delays are semantically equal and every <OC> block differs ONLY by
        its <Vol> tag (so no filter/polarity/crossover moved).
    Returns {'pass': bool, 'errors': [...]}."""
    errors = []
    old_lv, new_lv = read_output_levels(old_xml), read_output_levels(new_xml)
    if sorted(old_lv) != sorted(new_lv):
        return {'pass': False, 'errors': ['set of channels with a <Vol> tag changed '
                                          '(%s -> %s)' % (sorted(old_lv), sorted(new_lv))]}
    for ci in sorted(old_lv):
        o, n = old_lv[ci], new_lv[ci]
        if ci in trims_db:
            want = o['db'] + trims_db[ci]
            if abs(n['db'] - want) > tol_db:
                errors.append('ch%d: level is %+.3f dB, expected %+.3f dB'
                              % (ci, n['db'], want))
            if n['L'] > o['L'] + 1e-12:
                errors.append('ch%d: level INCREASED (%.4f -> %.4f) -- trim must only '
                              'attenuate' % (ci, o['L'], n['L']))
            oa = {k: v for k, v in attrs(o['tag']).items() if k != 'L'}
            na = {k: v for k, v in attrs(n['tag']).items() if k != 'L'}
            if oa != na:
                errors.append('ch%d: <Vol> attributes other than L changed (%r -> %r)'
                              % (ci, oa, na))
        elif o['tag'] != n['tag']:
            errors.append('ch%d: untrimmed channel\'s <Vol> tag changed (%s -> %s)'
                          % (ci, o['tag'], n['tag']))
    if semantic_delay_key(old_xml) != semantic_delay_key(new_xml):
        errors.append('delays changed -- a trim write must not touch timing')
    ob, nb = channel_blocks(old_xml), channel_blocks(new_xml)
    if len(ob) != len(nb):
        errors.append('channel count changed')
    else:
        strip = lambda b: re.sub(r'<Vol\b[^>]*/?>', '<Vol/>', b)
        for i, (a, b) in enumerate(zip(ob, nb)):
            if strip(a) != strip(b):
                errors.append('ch%d: <OC> content other than <Vol> changed' % i)
    return {'pass': not errors, 'errors': errors}


def _state_errors(old_xml, new_xml, allow_trim=None, allow_polarity=()):
    """Everything a filter/delay lint does not look at: <OC> header attributes
    (polarity, bypass, ...), output levels, and all settings outside the output
    channels (inputs, routing, master volume). allow_trim {channel: dB} and
    allow_polarity (channels to flip) must match what the new file holds."""
    trims = {int(c): float(db) for c, db in (allow_trim or {}).items()}
    flips = {int(c) for c in allow_polarity}
    errors = []
    ob, nb = channel_blocks(old_xml), channel_blocks(new_xml)
    for ci in sorted(set(trims) | flips):
        if not 0 <= ci < min(len(ob), len(nb)):
            errors.append('ch%d: allowed change is for a channel that is not in the file' % ci)
    for ci, (bo, bn) in enumerate(zip(ob, nb)):
        ho, hn = _header(bo), _header(bn)
        if ci in flips:
            if {ho.pop('CINV', None), hn.pop('CINV', None)} != {'0', '1'}:
                errors.append('ch%d: polarity was not flipped as confirmed' % ci)
        for k in sorted(set(ho) | set(hn)):
            if ho.get(k) != hn.get(k):
                errors.append('ch%d: %s changed (%s %r -> %r)' % (
                    ci, 'polarity' if k == 'CINV' else '<OC> header', k, ho.get(k), hn.get(k)))
        vo, vn = ([attrs(t) for t in re.findall(r'<Vol\b[^>]*>', b)] for b in (bo, bn))
        if ci in trims:
            try:
                want = float(vo[0].pop('L')) * 10.0 ** (trims[ci] / 20.0)
                got = float(vn[0].pop('L'))
                ok = math.isfinite(got) and abs(got - want) <= 1e-3 * want
            except (IndexError, KeyError, ValueError):
                ok = False
            if not ok:
                errors.append('ch%d: output level did not change by the confirmed %+.2f dB'
                              % (ci, trims[ci]))
        if vo != vn:
            errors.append('ch%d: output level (<Vol>) changed (%r -> %r)' % (ci, vo, vn))

    def outside(xml):
        # Output delay tags can sit outside <OC>; the delay check covers those.
        for m in reversed(_output_delay_matches(xml)):
            xml = xml[:m.start()] + xml[m.end():]
        rest = re.sub(r'<OC\b.*?</OC>', '', xml, flags=re.S)
        return [(re.match(r'</?\w+', t).group(0), attrs(t))
                for t in re.findall(r'</?[A-Za-z][^>]*>', rest) if not re.match(r'</?ATF\b', t)]
    if outside(old_xml) != outside(new_xml):
        errors.append('settings outside the output channels changed '
                      '(inputs, routing or master volume)')
    return errors


def roundtrip_lint(old_xml, new_xml, expect_changed=None, allow_delay=False,
                   allow_phase=False, allow_trim=None, allow_polarity=()):
    """Verify a write: crossovers are always preserved; delays are preserved
    unless the verified write is an explicitly confirmed delay; the Phase
    control (P on the delay tag) only when `allow_phase` -- which never
    excuses a change to T or any other delay-tag attribute. Output levels,
    polarity, <OC> headers, inputs and routing must also match, apart from
    confirmed trims in `allow_trim` ({channel: dB}) and confirmed polarity
    flips in `allow_polarity` (channel numbers). Also checks only the intended
    slots changed. Returns a dict."""
    errors = _state_errors(old_xml, new_xml, allow_trim, allow_polarity)
    if not allow_delay:
        def key(x):
            return [tuple(sorted((k, v) for k, v in attrs(t).items()
                                 if not (allow_phase and k == 'P')))
                    for t in delay_tags(x)]
        if key(old_xml) != key(new_xml):
            errors.append('delay tags changed')
    if semantic_xover_key(old_xml) != semantic_xover_key(new_xml):
        errors.append('crossover filters changed')
    # count changed PEQ/shelf/APF slots (FN-insensitive).
    # FAIL CLOSED on structure changes: a plain zip() silently truncates to the
    # shorter list, so a DELETED slot or a DELETED channel would compare as
    # "nothing changed" and pass. Length is checked explicitly first, and any
    # missing/extra entries are counted as changes rather than skipped.
    def sig(xml):
        out = []
        for b in channel_blocks(xml):
            out.append([tuple((k, attrs(f).get(k)) for k in SLOT_FIELDS)
                        for f in filters(b)])
        return out
    so, sn = sig(old_xml), sig(new_xml)
    changed = 0
    if len(so) != len(sn):
        errors.append('channel count changed (%d -> %d)' % (len(so), len(sn)))
        changed += abs(len(so) - len(sn))
    for ci, (co, cn) in enumerate(zip(so, sn)):
        if len(co) != len(cn):
            errors.append('ch%d: filter slot count changed (%d -> %d)'
                          % (ci, len(co), len(cn)))
            changed += abs(len(co) - len(cn))
        changed += sum(1 for a, b in zip(co, cn) if a != b)
    if expect_changed is not None and changed != expect_changed:
        errors.append('changed %d slots, expected %d' % (changed, expect_changed))
    return {'pass': not errors, 'errors': errors, 'slots_changed': changed}


def _semantic_xover_key_masked(xml, allowed_freq_slots):
    """Crossover signature across all channels, omitting ONLY 'F' on the
    explicitly authorized (channel, slot) pairs. T, Q, G (slope), dF, FilBy
    and every other crossover slot remain strictly enforced."""
    allowed = {(int(c), int(s)) for c, s in allowed_freq_slots}
    key = []
    for ci, b in enumerate(channel_blocks(xml)):
        row = []
        for si, f in enumerate(filters(b)):
            a = attrs(f)
            if a.get('T') in CROSSOVER_TYPES:
                fields = CROSSOVER_FIELDS
                if (ci, si) in allowed:
                    fields = tuple(k for k in fields if k != 'F')
                row.append((si,) + tuple((k, a.get(k)) for k in fields))
        key.append(tuple(row))
    return tuple(key) + (_xover_header_key(xml),)


# A tweeter high-pass is comfortable from here up; umik-audit uses the same figure.
TWEETER_COMFORT_RATIO = 1.8


def hpf_floor_ratio(slope_db_oct, tweeter=False):
    """Lowest high-pass corner, as a multiple of driver Fs. None = no corner is
    acceptable on Fs alone. A shallower slope leaves MORE drive at and below
    resonance, so its floor is never lower than a steep slope's. The wider
    shallow-slope floors are for tweeters: bass and midbass drivers are
    routinely run close to Fs in a car and are limited by Xmax instead."""
    slope = abs(float(slope_db_oct))
    if slope >= 24.0 or not tweeter:
        return 1.1
    if slope >= 18.0:
        return 1.5
    if slope >= 12.0:
        return 2.0
    return None


def write_crossover_freq(xml, channel_index, slot_index, F, driver_fs_hz=None):
    """Update ONLY the corner frequency (F) of an ALREADY-ENGAGED, non-bypassed
    crossover slot (T in CROSSOVER_TYPES, G != 0, not section_bypassed).

    Never creates, enables, disables, or changes slope/type/characteristic.
    Enforces high-pass driver protection (with driver_fs_hz if supplied, or
    conservative bounds when lowering without Fs)."""
    check_layout(xml)
    spans = list(re.finditer(r'<OC\b.*?</OC>', xml, re.S))
    if channel_index < 0 or channel_index >= len(spans):
        raise ValueError('channel_index %d out of range (%d channels)'
                         % (channel_index, len(spans)))
    block_m = spans[channel_index]
    block = block_m.group(0)
    fil_ms = list(re.finditer(r'<Fil\b[^>]*/?>', block))
    if slot_index < 0 or slot_index >= len(fil_ms):
        raise ValueError('slot_index %d out of range (ch%d has %d filter slots)'
                         % (slot_index, channel_index, len(fil_ms)))
    m = fil_ms[slot_index]
    old_tag = m.group(0)
    a = attrs(old_tag)
    if a.get('T') not in CROSSOVER_TYPES:
        raise ValueError('ch%d slot %d is not a crossover (T=%s) -- use filter_slot instead'
                         % (channel_index, slot_index, a.get('T')))
    try:
        slope_raw = float(a.get('G', '0'))
        old_F = float(a['F'])
    except (KeyError, ValueError):
        raise ValueError('ch%d slot %d has unreadable crossover F/G attributes'
                         % (channel_index, slot_index))
    if slope_raw == 0.0:
        raise ValueError('ch%d slot %d crossover is not engaged (G=0) -- refusing to enable'
                         % (channel_index, slot_index))
    if section_bypassed(_header(block), a):
        raise ValueError('ch%d slot %d crossover is bypassed -- refusing to edit. Switch it '
                         'back on in PC-Tool, save, and check the tune again'
                         % (channel_index, slot_index))
    F = float(F)
    if not math.isfinite(F) or not (15.0 <= F <= 20480.0):
        raise ValueError('ch%d slot %d crossover F=%r out of valid range 15..20480 Hz'
                         % (channel_index, slot_index, F))
    if a.get('T') == '16':
        slope = abs(slope_raw)
        lp_hz = channel_summary(block)['lp_hz']
        tweeter = old_F >= 1500.0 or (old_F >= 1000.0 and (lp_hz is None or lp_hz >= 8000.0))
        if F < old_F and hpf_floor_ratio(
                slope, tweeter or (driver_fs_hz is not None and float(driver_fs_hz) >= 400.0)) is None:
            raise ValueError(
                'ch%d slot %d: refusing to lower a tweeter HPF with a -%g dB/oct slope '
                '(%.1f -> %.1f Hz). It protects the tweeter too little. Set a steeper '
                'slope in PC-Tool first' % (channel_index, slot_index, slope, old_F, F))
        if driver_fs_hz is not None:
            fs_hz = float(driver_fs_hz)
            if not math.isfinite(fs_hz) or fs_hz <= 0.0:
                raise ValueError('driver_fs_hz must be a finite positive number')
            floor_hz = 1.1 * fs_hz if slope >= 24.0 else fs_hz
            if F < old_F:
                # Raising the corner only ever reduces drive, so the wider
                # shallow-slope floor applies to lowering it.
                floor_hz = hpf_floor_ratio(slope, tweeter or fs_hz >= 400.0) * fs_hz
            if F < floor_hz:
                raise ValueError(
                    'ch%d slot %d HPF %.1f Hz is below driver protection floor %.1f Hz '
                    '(Fs=%.1f Hz, slope=-%g dB/oct)'
                    % (channel_index, slot_index, F, floor_hz, fs_hz, slope))
        elif F < old_F:
            if tweeter and F < 1200.0:
                raise ValueError(
                    'ch%d slot %d lowering tweeter HPF below 1200 Hz (%.1f -> %.1f Hz) '
                    'requires driver_fs_hz' % (channel_index, slot_index, old_F, F))
            if F < old_F * 0.5:
                raise ValueError(
                    'ch%d slot %d lowering HPF from %.1f to %.1f Hz (>1 octave) requires '
                    'driver_fs_hz' % (channel_index, slot_index, old_F, F))
    if not re.search(r'(?<![A-Za-z])F="[^"]*"', old_tag):
        raise ValueError('ch%d slot %d has no F= attribute' % (channel_index, slot_index))
    new_tag = re.sub(r'(?<![A-Za-z])F="[^"]*"', 'F="%.2f"' % F, old_tag, count=1)
    new_block = block[:m.start()] + new_tag + block[m.end():]
    return xml[:block_m.start()] + new_block + xml[block_m.end():]


def _crossover_phase_deg(f, corner_hz, slope_db_oct, highpass):
    """Phase of one crossover section (analogue; Linkwitz-Riley at 12/24/36/48
    dB/oct, otherwise Butterworth). None for a slope or corner it cannot model."""
    order = int(round(abs(slope_db_oct) / 6.0))
    if corner_hz <= 0.0 or order < 1 or abs(order * 6.0 - abs(slope_db_oct)) > 0.01:
        return None
    n, repeats = (order // 2, 2) if order % 2 == 0 else (order, 1)
    s = 1j * f / corner_hz
    total = 90.0 * order if highpass else 0.0
    for k in range(n):
        ang = math.pi * (2 * k + n + 1) / (2.0 * n)
        d = s - complex(math.cos(ang), math.sin(ang))
        total -= repeats * math.degrees(math.atan2(d.imag, d.real))
    return total


def check_crossover_corners(old_xml, new_xml, slots, eq_in_plan=False, driver_fs=None):
    """Check the finished corners on every channel with a crossover_freq edit.

    slots: the edited (channel, slot) pairs. Raises ValueError when a channel's
    corners cross or sit so close that the driver is nearly silenced, or when a
    subwoofer low-pass is opened up. Returns warnings for the user. A missing or
    disengaged corner counts as the edge of hearing (20 Hz or 20 kHz).
    driver_fs: {(channel, slot): the driver_fs_hz given, or None when it was left out}."""
    old_blocks, new_blocks = channel_blocks(old_xml), channel_blocks(new_xml)
    warnings = []
    for ci in sorted({c for c, _ in slots}):
        old, new = channel_summary(old_blocks[ci]), channel_summary(new_blocks[ci])
        ratio = (new['lp_hz'] or 20000.0) / (new['hp_hz'] or 20.0)
        old_ratio = (old['lp_hz'] or 20000.0) / (old['hp_hz'] or 20.0)
        corners = 'high-pass %s, low-pass %s' % tuple(
            '%g Hz' % hz if hz else 'off' for hz in (new['hp_hz'], new['lp_hz']))
        if ratio < math.sqrt(2.0) and ratio <= old_ratio:
            raise ValueError(
                'ch%d would be left with almost no output (%s). The high-pass must sit at least '
                'half an octave below the low-pass. Check the corner for a typing mistake'
                % (ci, corners))
        if ratio < 2.0:
            warnings.append('ch%d: the corners are less than one octave apart (%s), so this '
                            'driver loses level. Check that is intended.' % (ci, corners))
        # A low-pass up to 200 Hz with no real high-pass still counts, so the corner
        # cannot be walked up in steps.
        sub = old['inferred_role'] == 'sub' or (
            old['lp_hz'] is not None and old['lp_hz'] <= 200.0 and (old['hp_hz'] or 0.0) <= 45.0)
        if sub and new['lp_hz'] and new['lp_hz'] > 200.0 and new['lp_hz'] > old['lp_hz']:
            raise ValueError(
                'ch%d looks like a subwoofer (low-pass %g Hz). Refusing to raise its low-pass to '
                '%g Hz: the limit here is 200 Hz. If it is not a subwoofer, change it in PC-Tool'
                % (ci, old['lp_hz'], new['lp_hz']))
    moves, unchecked, close = {}, [], {}
    for ci, si in sorted(slots):
        a = attrs(filters(old_blocks[ci])[si])
        old_f, slope = float(a['F']), float(a['G'])
        new_f = float(attrs(filters(new_blocks[ci])[si])['F'])
        highpass = a.get('T') == '16'
        moves.setdefault((highpass, old_f, new_f, slope), []).append('ch%d' % ci)
        if highpass and new_f < old_f and (ci, si) in (driver_fs or {}):
            fs_hz = driver_fs[ci, si]
            if fs_hz is None:
                unchecked.append('ch%d' % ci)
            elif fs_hz >= 400.0 and new_f < TWEETER_COMFORT_RATIO * fs_hz:
                close.setdefault((new_f, TWEETER_COMFORT_RATIO * fs_hz), []).append('ch%d' % ci)
    if unchecked:
        warnings.append(
            '%s: the high-pass goes lower, but no driver resonance (Fs) was given, so driver protection '
            'is not confirmed. Find Fs on the data sheet, add it as driver_fs_hz and apply again '
            'before you play this.' % ', '.join(unchecked))
    for (new_f, comfort), names in close.items():
        warnings.append(
            '%s: %g Hz is above the hard limit for this slope, but below %g x the tweeter\'s resonance '
            '(%g Hz). Treat it as a low-volume trial, and go back up if the tweeter sounds strained.'
            % (', '.join(names), new_f, TWEETER_COMFORT_RATIO, comfort))
    # a left/right pair moved the same way gets one line
    for (highpass, old_f, new_f, slope), names in moves.items():
        before = _crossover_phase_deg(old_f, old_f, slope, highpass)
        after = _crossover_phase_deg(old_f, new_f, slope, highpass)
        turn = ('by an amount not worked out for this slope' if before is None else
                'by about %.0f degrees at %g Hz (estimate)' % (abs(after - before), old_f))
        partner = any(other[0] != highpass and abs(math.log2(other[1] / old_f)) < 0.5
                      and abs(math.log2(other[2] / new_f)) < 0.5 for other in moves)
        warnings.append(
            '%s: moving the %s from %g to %g Hz also turns this driver\'s phase %s. '
            '%s the crossover before any delay, phase or EQ change.'
            % (', '.join(names), 'high-pass' if highpass else 'low-pass', old_f, new_f, turn,
               'Re-measure' if partner else
               'Move the matching corner on the driver it meets if needed, then re-measure'))
    if eq_in_plan:
        warnings.append(
            'This plan moves a crossover and changes EQ together. EQ worked out before the move '
            'may be wrong near the crossover. Safer: apply the crossover alone, re-measure, '
            'then work out the EQ again.')
    return warnings


def verify_crossover_freq_write(old_xml, new_xml, channel_index, slot_index, expected_F):
    """Verify ONLY F changed on (channel_index, slot_index) while T, G, Q, I,
    FN, dF, FilBy, <OC> header tags, delays, and all other slots stayed intact."""
    errors = []
    ob, nb = channel_blocks(old_xml), channel_blocks(new_xml)
    if len(ob) != len(nb):
        return {'pass': False, 'errors': ['channel count changed (%d -> %d)'
                                          % (len(ob), len(nb))]}
    if semantic_delay_key(old_xml) != semantic_delay_key(new_xml):
        errors.append('delays changed -- a crossover_freq write must not touch timing')
    for ci, (bo, bn) in enumerate(zip(ob, nb)):
        ho = re.match(r'<OC\b[^>]*>', bo)
        hn = re.match(r'<OC\b[^>]*>', bn)
        if (ho.group(0) if ho else None) != (hn.group(0) if hn else None):
            errors.append('ch%d: <OC> header changed' % ci)
        fo, fn = filters(bo), filters(bn)
        if len(fo) != len(fn):
            errors.append('ch%d: filter slot count changed (%d -> %d)'
                          % (ci, len(fo), len(fn)))
            continue
        for si, (to, tn) in enumerate(zip(fo, fn)):
            if ci == channel_index and si == slot_index:
                ao, an = attrs(to), attrs(tn)
                want_f = '%.2f' % float(expected_F)
                if an.get('F') != want_f:
                    errors.append('ch%d slot %d: F is %r, expected %r'
                                  % (ci, si, an.get('F'), want_f))
                oa = {k: v for k, v in ao.items() if k != 'F'}
                na = {k: v for k, v in an.items() if k != 'F'}
                if oa != na:
                    errors.append('ch%d slot %d: attributes other than F changed (%r -> %r)'
                                  % (ci, si, oa, na))
            elif to != tn:
                errors.append('ch%d slot %d: unrelated slot changed' % (ci, si))
    return {'pass': not errors, 'errors': errors}


def roundtrip_lint_crossover_freq(old_xml, new_xml, allowed_freq_slots,
                                  expect_changed=None, allow_delay=False,
                                  allow_phase=False, allow_trim=None, allow_polarity=()):
    """Like roundtrip_lint, but permits F-only changes on the explicitly listed
    allowed_freq_slots (ch, slot) pairs. All other crossover fields/slots remain
    strictly locked."""
    allowed = {(int(c), int(s)) for c, s in allowed_freq_slots}
    if not allowed:
        raise ValueError('allowed_freq_slots must be non-empty')
    errors = _state_errors(old_xml, new_xml, allow_trim, allow_polarity)
    if not allow_delay:
        def key(x):
            return [tuple(sorted((k, v) for k, v in attrs(t).items()
                                 if not (allow_phase and k == 'P')))
                    for t in delay_tags(x)]
        if key(old_xml) != key(new_xml):
            errors.append('delay tags changed')
    if _semantic_xover_key_masked(old_xml, allowed) != _semantic_xover_key_masked(new_xml, allowed):
        errors.append('protected crossover field or unauthorized crossover slot changed')
    def sig(xml):
        out = []
        for b in channel_blocks(xml):
            out.append([tuple((k, attrs(f).get(k)) for k in SLOT_FIELDS)
                        for f in filters(b)])
        return out
    so, sn = sig(old_xml), sig(new_xml)
    changed = 0
    if len(so) != len(sn):
        errors.append('channel count changed (%d -> %d)' % (len(so), len(sn)))
        changed += abs(len(so) - len(sn))
    for ci, (co, cn) in enumerate(zip(so, sn)):
        if len(co) != len(cn):
            errors.append('ch%d: filter slot count changed (%d -> %d)'
                          % (ci, len(co), len(cn)))
            changed += abs(len(co) - len(cn))
        changed += sum(1 for a, b in zip(co, cn) if a != b)
    if expect_changed is not None and changed != expect_changed:
        errors.append('changed %d slots, expected %d' % (changed, expect_changed))
    return {'pass': not errors, 'errors': errors, 'slots_changed': changed}


def write_with_verified_crossovers(source_path, xml, output_path, allowed_freq_slots):
    """Write one new AFPX when only F changed on the explicitly authorized
    crossover slots and every other crossover field/slot stays identical."""
    allowed = {(int(c), int(s)) for c, s in allowed_freq_slots}
    if not allowed:
        raise ValueError('allowed_freq_slots must be non-empty')
    source_xml = decode(source_path)
    if _semantic_xover_key_masked(source_xml, allowed) != _semantic_xover_key_masked(xml, allowed):
        raise ValueError(
            'protected crossover state or unauthorized slot changed; refusing AFPX output')
    _encode_exclusive_unchecked(xml, output_path)


# ---------------------------------------------------------------- CLI
def _fmt_ch(c):
    xo = '%s-%s Hz' % (('%.0f' % c['hp_hz']) if c['hp_hz'] else 'DC',
                       ('%.0f' % c['lp_hz']) if c['lp_hz'] else 'open')
    line = ('ch%d  %-16s  band %-14s  %d active' %
            (c['index'], c['inferred_role'], xo, c['active_filter_count']))
    extra = ['%s %g dB/oct (slot %d)' % ('high-pass' if s['type_code'] == '16' else 'low-pass',
                                         abs(s['G']), s['slot_index'])
             for s in c['slots'] if s['type_code'] in CROSSOVER_TYPES and s['G'] and not s['bypassed']]
    # A section with its slope OFF is also flagged as bypassed: only name the
    # ones that look set but are switched off.
    for s in c['slots']:
        if s['bypassed'] and s['type_code'] in CROSSOVER_TYPES and s['G']:
            extra.append('%s %.0f Hz BYPASSED: it is not filtering' % (s['type'], s['F']))
    off = sum(1 for s in c['slots'] if s['bypassed'] and s['active']
              and s['type_code'] not in CROSSOVER_TYPES)
    if off:
        extra.append('%d EQ band%s BYPASSED' % (off, '' if off == 1 else 's'))
    if c.get('all_passes'):
        extra.append('APF ' + ','.join('%s@%.0f' % (t, f) for t, f, q in c['all_passes']))
    if c.get('shelves'):
        extra.append('shelf ' + ','.join('%s@%.0f' % (t, f) for t, f, q, g in c['shelves']))
    if c.get('graphic_bands'):
        extra.append('%d graphic-EQ bands with gain, not free: check them in PC-Tool'
                     % len(c['graphic_bands']))
    extra.append('%d free mid slots' % c['free_middle_slots'])
    return line + '   [' + ' | '.join(extra) + ']'


def _selftest():
    """Synthetic-XML self-test for write_delay_samples/verify_delay_write --
    the write path with real hardware-timing consequences, so it gets a real
    test, not just manual scratch verification. No real .afpx sample files
    needed or used."""
    xml = ('<ATF><OC ON="0" CINV="0"><Fil T="1"/></OC>'
           '<OC ON="1" CINV="1"><Fil T="17" F="100" G="-2" Q="1"/></OC></ATF>'
           '<T PM="1" P="0" T="0"/><T PM="2" P="0" T="91"/>')

    new_xml = write_delay_samples(xml, 1, 216)
    v = verify_delay_write(xml, new_xml, 1, 216)
    assert v['pass'], 'positive case should pass: %r' % v['errors']
    assert delay_tags(new_xml)[0] == delay_tags(xml)[0], 'untouched channel must be byte-identical'
    print('afpx selftest: positive write+verify OK')

    same_xml = write_delay_samples(xml, 0, 0)
    v2 = verify_delay_write(xml, same_xml, 0, 0)
    assert v2['pass'], 'same-value write should still pass: %r' % v2['errors']
    print('afpx selftest: same-value edge case OK')

    corrupted = new_xml.replace('CINV="0"', 'CINV="1"')
    v3 = verify_delay_write(xml, corrupted, 1, 216)
    assert not v3['pass'], 'must catch an unrelated OC change'
    print('afpx selftest: unrelated-corruption detection OK')

    tampered = new_xml.replace('PM="2"', 'PM="9"')
    v4 = verify_delay_write(xml, tampered, 1, 216)
    assert not v4['pass'], 'must catch PM/P being disturbed on the written tag'
    print('afpx selftest: PM/P-disturbed detection OK')

    try:
        write_delay_samples(xml, 99, 100)
        raise AssertionError('out-of-range channel_index should have raised')
    except ValueError:
        pass
    print('afpx selftest: out-of-range channel_index correctly raises')

    # Regression test for the 2026-08-08 real-file bug: delay tag NESTED
    # inside its own <OC> block (the layout real P SIX MK2 exports actually
    # use), not trailing the file as in the fixture above. A correct write
    # here must still verify as pass=True, and an unrelated edit inside the
    # SAME block must still be caught.
    nested_xml = ('<ATF>'
                  '<OC ON="0" CINV="0"><Fil T="1"/><T PM="1" P="0" T="0"/></OC>'
                  '<OC ON="1" CINV="1"><Fil T="17" F="100" G="-2" Q="1"/>'
                  '<T PM="4" P="0" T="98"/></OC>'
                  '</ATF>')
    nested_new = write_delay_samples(nested_xml, 1, 182)
    vn = verify_delay_write(nested_xml, nested_new, 1, 182)
    assert vn['pass'], 'nested-in-OC delay write must verify clean: %r' % vn['errors']
    print('afpx selftest: nested-delay-tag (real file layout) write+verify OK')

    nested_corrupted = nested_new.replace('G="-2"', 'G="-5"')
    vn2 = verify_delay_write(nested_xml, nested_corrupted, 1, 182)
    assert not vn2['pass'], 'must still catch a filter-gain edit inside the same nested OC block'
    print('afpx selftest: nested-delay-tag collateral-edit detection OK')

    ic_xml = ('<ATF>'
              '<OC ON="0" CINV="0"><Fil T="1"/><T PM="1" P="0" T="10"/></OC>'
              '<OC ON="1" CINV="0"><Fil T="1"/><T PM="4" P="0" T="20"/></OC>'
              '<IC IN="0"><Fil T="17" F="1000" G="0" Q="4.3"/><T T="0"/></IC>'
              '<IC IN="1"><Fil T="17" F="1000" G="0" Q="4.3"/><T T="0"/></IC>'
              '</ATF>')
    check_layout(ic_xml, delays=True)
    ic_new = write_delay_samples(ic_xml, 1, 96)
    vi = verify_delay_write(ic_xml, ic_new, 1, 96)
    assert vi['pass'], 'IC input delay tags must be ignored for OC delay write: %r' % vi['errors']
    print('afpx selftest: <IC> input delay tags excluded + preserved OK')

    # ---- output trim -------------------------------------------------------
    # NOTE ch1 deliberately has NO <Vol> tag, and ch2 does -- this reproduces
    # the real-file gotcha (fewer Vol tags than channels, so the Nth Vol tag
    # is NOT channel N). If the mapping were positional, the ch2 write below
    # would silently land on ch1's tag and the byte-identical check would fail.
    vxml = ('<ATF>'
            '<OC ON="0" CINV="0"><Vol T="15" L="0.5" i="0"/><Fil T="1"/></OC>'
            '<OC ON="1" CINV="0"><Fil T="17" F="100" G="-2" Q="1"/></OC>'
            '<OC ON="2" CINV="0"><Vol T="15" L="1.0" i="0"/><Fil T="1"/></OC>'
            '</ATF><T PM="1" P="0" T="0"/><T PM="1" P="0" T="5"/><T PM="1" P="0" T="9"/>')

    lv = read_output_levels(vxml)
    assert sorted(lv) == [0, 2], 'Vol tags must map to channels 0 and 2, got %s' % sorted(lv)
    assert abs(lv[0]['db'] - (-6.0206)) < 0.01 and abs(lv[2]['db'] - 0.0) < 1e-9
    print('afpx selftest: read_output_levels maps Vol->channel (skips ch1, no Vol) OK')

    t = write_output_trim(vxml, {2: -3.0})
    v = verify_output_trim_write(vxml, t, {2: -3.0})
    assert v['pass'], 'positive trim case should pass: %r' % v['errors']
    assert abs(read_output_levels(t)[2]['db'] - (-3.0)) < 0.01
    assert read_output_levels(t)[0]['tag'] == lv[0]['tag'], 'ch0 Vol must be byte-identical'
    print('afpx selftest: trim write on the correct channel + verify OK')

    # relative composition: trimming an already-trimmed channel stacks
    t2 = write_output_trim(vxml, {0: -2.0})
    assert abs(read_output_levels(t2)[0]['db'] - (-8.0206)) < 0.01, 'trim must be relative'
    assert verify_output_trim_write(vxml, t2, {0: -2.0})['pass']
    print('afpx selftest: trim is relative to existing level OK')

    for bad, why in [({2: +1.0}, 'positive gain'), ({2: -99.0}, 'below safety floor'),
                     ({1: -3.0}, 'channel with no Vol tag'), ({}, 'empty dict')]:
        try:
            write_output_trim(vxml, bad)
            raise AssertionError('%s should have raised' % why)
        except ValueError:
            pass
    print('afpx selftest: rejects boost / over-floor / no-Vol-channel / empty OK')

    # a boost smuggled past the writer must still be caught by verification.
    # Derive the written L from the file rather than hardcoding it -- a stale
    # literal here would silently make this a no-op test that always passes.
    trimmed = write_output_trim(vxml, {2: -3.0})
    written_L = attrs(read_output_levels(trimmed)[2]['tag'])['L']
    sneaky = trimmed.replace('L="%s"' % written_L, 'L="2.0"')
    assert sneaky != trimmed, 'sneaky-edit fixture failed to apply'
    assert not verify_output_trim_write(vxml, sneaky, {2: -3.0})['pass'], \
        'verification must catch a level INCREASE'
    # and an unrelated filter change must be caught too
    tampered = write_output_trim(vxml, {2: -3.0}).replace('G="-2"', 'G="-5"')
    assert not verify_output_trim_write(vxml, tampered, {2: -3.0})['pass'], \
        'verification must catch an unrelated filter change'
    print('afpx selftest: verification catches level increase + unrelated edits OK')

    # ---- roundtrip_lint must FAIL CLOSED on crossover + structure changes ----
    # Every case below silently PASSED before 2026-07-31. Each is a real
    # scenario the format notes already documented but the guard didn't
    # enforce -- the T=16 bypass one is the worst: a crossover switched off
    # entirely (full-range signal to a tweeter) read as "nothing changed".
    XO = '<Fil T="%s" F="%s" Q="0.70" G="%s" dF="0" FilBy="%s" I="0"/>'
    PEQ = '<Fil T="17" F="1000" Q="1" G="%s" dF="1000" I="0"%s/>'
    wrap = lambda *chans: '<ATF>' + ''.join('<OC>%s</OC>' % c for c in chans) + '</ATF>'

    must_fail = [
        ('T=9 low-pass frequency change',
         wrap(XO % ('9', '3000.00', '-12', '0')), wrap(XO % ('9', '1200.00', '-12', '0')), {}),
        ('T=9 low-pass slope change',
         wrap(XO % ('9', '3000.00', '-12', '0')), wrap(XO % ('9', '3000.00', '-24', '0')), {}),
        ('crossover BYPASSED via FilBy (driver-risk case)',
         wrap(XO % ('16', '2600.00', '-12', '0')), wrap(XO % ('16', '2600.00', '-12', '1')), {}),
        ('filter slot deleted',
         wrap(PEQ % ('-2', '') + '<Fil T="1" F="1000" Q="1" G="0" dF="1000" I="0"/>'),
         wrap(PEQ % ('-2', '')), {'expect_changed': 0}),
        ('whole channel deleted',
         wrap(PEQ % ('-2', ''), PEQ % ('-3', '')), wrap(PEQ % ('-2', '')), {'expect_changed': 0}),
        ('PEQ bypassed via FilBy',
         wrap(PEQ % ('-2', ' FilBy="0"')), wrap(PEQ % ('-2', ' FilBy="1"')), {'expect_changed': 0}),
    ]
    for name, o, n, kw in must_fail:
        res = roundtrip_lint(o, n, **kw)
        assert not res['pass'], 'roundtrip_lint MISSED: %s -> %r' % (name, res)
    print('afpx selftest: roundtrip_lint fails closed on all %d crossover/structure '
          'cases OK' % len(must_fail))

    # and must NOT false-positive on a legitimate single-PEQ edit
    ok = roundtrip_lint(wrap(XO % ('16', '2600', '-12', '0') + PEQ % ('-2', '')),
                        wrap(XO % ('16', '2600', '-12', '0') + PEQ % ('-4', '')),
                        expect_changed=1)
    assert ok['pass'], 'legitimate PEQ edit must still pass: %r' % ok
    assert '9' in CROSSOVER_TYPES and 'FilBy' in CROSSOVER_FIELDS
    print('afpx selftest: legitimate PEQ edit still passes (no false positive) OK')

    # ---- stable slot identity + by-slot editing --------------------------------
    # The motivating case: two PEQs close enough that "the band near 97 Hz" is
    # ambiguous. Editing by slot index must move exactly one of them.
    sxml = ('<ATF><OC ON="0" CINV="0">'
            '<Fil T="16" F="80.00" Q="0.70" G="-12" dF="80" I="0" FilBy="0"/>'
            '<Fil T="17" F="97.00" Q="3.00" G="-4.00" dF="100" I="0" FN="11"/>'
            '<Fil T="17" F="103.00" Q="3.00" G="-4.00" dF="100" I="0" FN="12"/>'
            '<Fil T="1" F="250.00" Q="1" G="0" dF="250" I="0" FN="13"/>'
            '</OC></ATF><T PM="1" P="0" T="0"/>')

    ch = channels(sxml)[0]
    assert [s['slot_index'] for s in ch['slots']] == [0, 1, 2, 3]
    assert ch['slots'][1]['fn'] == '11' and ch['slots'][2]['fn'] == '12'
    assert ch['slots'][3]['free'] and not ch['slots'][0]['free']
    assert ch['peqs'] == [(97.0, 3.0, -4.0), (103.0, 3.0, -4.0)]  # unchanged shape
    print('afpx selftest: slots expose stable index/FN; peqs stays (F,Q,G) OK')

    # re-centre 97 -> 100 by SLOT, not proximity: slot 2 must not move
    rec = write_filter_slot(sxml, 0, 1, F=100.0)
    v = verify_slot_write(sxml, rec, 0, 1, {'F': '100.00'})
    assert v['pass'], v['errors']
    rch = channels(rec)[0]
    assert rch['peqs'] == [(100.0, 3.0, -4.0), (103.0, 3.0, -4.0)], rch['peqs']
    assert len(rch['slots']) == len(ch['slots']), 'must edit in place, not duplicate'
    assert rch['slots'][1]['fn'] == '11', 'FN must be preserved by an edit'
    print('afpx selftest: 97->100 Hz re-centre hits the right band, no duplicate OK')

    # coarse Q change (3.0 -> 1.2) and removal (free the slot)
    wide = write_filter_slot(sxml, 0, 2, Q=1.2)
    assert channels(wide)[0]['peqs'][1] == (103.0, 1.2, -4.0)
    gone = write_filter_slot(sxml, 0, 1, type_code='1', G=0.0)
    gch = channels(gone)[0]
    assert gch['peqs'] == [(103.0, 3.0, -4.0)], gch['peqs']
    assert gch['slots'][1]['free'] and len(gch['slots']) == 4, 'removal frees, not deletes'
    print('afpx selftest: coarse Q edit + removal-by-freeing-slot OK')

    # guards
    for bad, why in [
        (dict(channel_index=0, slot_index=0, F=90.0), 'crossover slot'),
        (dict(channel_index=0, slot_index=1, type_code='16'), 'PEQ to crossover'),
        (dict(channel_index=0, slot_index=3, type_code='16'), 'free to crossover'),
        (dict(channel_index=0, slot_index=99, F=90.0), 'slot out of range'),
        (dict(channel_index=9, slot_index=1, F=90.0), 'channel out of range'),
        (dict(channel_index=0, slot_index=1, G=99.0), 'gain over hardware limit'),
        (dict(channel_index=0, slot_index=1, Q=99.0), 'Q over hardware limit'),
        (dict(channel_index=0, slot_index=1), 'no attributes to change'),
    ]:
        try:
            write_filter_slot(sxml, **bad)
            raise AssertionError('%s should have raised' % why)
        except ValueError:
            pass
    # A former allow_crossover keyword was an unsafe escape hatch. It no longer
    # belongs to the API, and attempted legacy use must still fail closed.
    try:
        write_filter_slot(sxml, 0, 0, F=90.0, allow_crossover=True)
        raise AssertionError('legacy crossover opt-in should have raised')
    except TypeError:
        pass
    print('afpx selftest: rejects crossover/out-of-range/illegal edits; no crossover escape hatch OK')

    # verification must catch collateral damage
    tampered = write_filter_slot(sxml, 0, 1, F=100.0).replace('F="103.00"', 'F="105.00"')
    assert not verify_slot_write(sxml, tampered, 0, 1, {'F': '100.00'})['pass'], \
        'must catch an unrelated slot changing'
    created_xover = sxml.replace('<Fil T="1" F="250.00"',
                                 '<Fil T="16" F="250.00"', 1)
    assert not verify_slot_write(sxml, created_xover, 0, 3, {'T': '16'})['pass'], \
        'expected target attributes must not hide crossover creation'
    print('afpx selftest: slot-write verification catches collateral edits OK')

    print('\nALL AFPX SELFTESTS PASSED')


def main():
    ap = argparse.ArgumentParser(description='Inspect / analyze a Helix .afpx file.')
    ap.add_argument('cmd', choices=['inspect', 'channels', 'selftest'])
    ap.add_argument('file', nargs='?')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    if a.cmd == 'selftest':
        _selftest()
        return
    xml = decode(a.file)
    chans = channels(xml)
    if a.json:
        print(json.dumps(chans, indent=2))
        return
    print('%d output channels. Inferred driver roles (CONFIRM these with the user):\n' % len(chans))
    for c in chans:
        print(_fmt_ch(c))
    late = ['ch%d %s' % (c['index'], c['delay_samples']) for c in chans if float(c.get('delay_samples') or 0)]
    print('\nDelays set (samples):', ', '.join(late) or 'none, every channel is at 0',
          '| Reminder: roles are inferred from crossover corners -- verify against the actual install.')


if __name__ == '__main__':
    main()
