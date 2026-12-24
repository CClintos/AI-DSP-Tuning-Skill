"""Read-only hardware inventory. No mapping by tag ordinal or effect inference."""
import re
import math
from pathlib import Path

import afpx
import pct6


def inventory(xml):
    if not re.search(r'<ATF\b',xml) or not afpx.channel_blocks(xml):
        raise ValueError('expected ATF output channel data')
    channels = []
    summaries = []
    boost_q_violations = []
    for i,block in enumerate(afpx.channel_blocks(xml)):
        row = afpx.channel_summary(block)
        for s in row['slots']:
            if s['type_code'] == '17' and s['G'] > 0 and s['Q'] > 3.0:
                boost_q_violations.append(dict(
                    channel=i, slot=s['slot_index'], f_hz=s['F'],
                    q=s['Q'], gain_db=s['G']))
        row['index'] = i
        summaries.append(row)
        channels.append(dict(index=i, mt_raw=row['mt_raw'], graphic_bands=row['graphic_bands'],
                             apf=[dict(slot=s['slot_index'],type=s['type_code'],i_raw=s['apf_i_raw'])
                                  for s in row['slots'] if s['type_code'] in ('19','20')]))
    bypassed = [dict(channel=c['index'], slot=s['slot_index'], type=s['type'], f_hz=s['F'])
                for c in summaries for s in c['slots']
                if s['bypassed'] and (s['G'] or s['type_code'] in ('19', '20'))]
    routes = []
    for route in re.findall(r'<Route\b[^>]*>(.*?)</Route>',xml,re.S):
        for row in re.findall(r'<R\b[^>]*>',route):
            attrs = dict(re.findall(r'\b(G\d+|INS|OUTS|OFFS)="([^"]*)"',row))
            vals = {k:float(v) for k,v in attrs.items() if k.startswith('G')}
            if not all(math.isfinite(v) for v in vals.values()):
                raise ValueError('invalid routing coefficient')
            nonzero={k:v for k,v in vals.items() if v}
            routes.append(dict(inputs_raw=attrs.get('INS'),outputs_raw=attrs.get('OUTS'),
                               offset_raw=attrs.get('OFFS'),coefficient_count=len(vals),
                               nonzero=nonzero,opposed_weights=any(-v in nonzero.values()
                                                                 for v in nonzero.values())))
    markers = sorted(set(re.findall(
        r'\b(?:VCP|Virtual|ACO|RealCenter|StageXpander|DBE|SubXpander|ClarityXpander|ToneControl|STX|TC)\b(?=[\s=>/])',
        xml,re.I)))
    return dict(status='hold_for_review', channels=channels,routes=routes,
                boost_q_violations=boost_q_violations,
                bypassed_filters=bypassed,
                bypassed_note=('These filters are set but switched off, so they do nothing. A '
                               'bypassed high-pass does not protect its driver. Check them in '
                               'PC-Tool before playing or measuring.') if bypassed else None,
                graphic_eq_note=afpx.graphic_note(summaries),
                volume_evidence=pct6.volume_evidence(xml),effect_markers=markers,
                linear_path='unknown',writes_enabled=False,
                note='Stored markers cannot establish effect state. Verify mute, APF inversion, '
                     'routing indices, virtual channels and FX in PC-Tool. Opposed weights '
                     'alone cannot establish differential routing.')


def command(args):
    decoder={'.pct6':pct6.decode,'.afpx':afpx.decode}.get(Path(args.tune).suffix.lower())
    if decoder is None:
        raise ValueError('inspect an AFPX or unprotected PCT6')
    return inventory(decoder(args.tune))
