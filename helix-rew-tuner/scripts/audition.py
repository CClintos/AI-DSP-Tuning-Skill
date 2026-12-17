"""Short blind EQ previews. No channel mixing or hardware writes."""
import json
import secrets
import uuid
from pathlib import Path

import numpy as np
from scipy import signal, fft

import afpx
import frames
import loudness
import tunelib as t


def transfer(f, bank, fs):
    h = np.ones_like(f, complex)
    for kind, hz, q, gain in bank:
        if not (0 < hz < fs/2 and np.isfinite([hz,q,gain]).all() and q > 0):
            raise ValueError('invalid audition filter')
        if kind == 'peq':
            t.validate_peq_band(hz,q,gain)
            h *= t.peaking_H(f,hz,q,gain,fs)
        elif kind in ('low_shelf','high_shelf'):
            h *= t.shelf_H(f,kind.split('_')[0],hz,q,gain,fs)
        else:
            raise ValueError('unsupported audition filter')
    return h


def bank(path, index):
    channels = afpx.channels(afpx.decode(path))
    if not 0 <= index < len(channels):
        raise ValueError('select an existing DSP output')
    ch = channels[index]
    return [('peq',*b) for b in ch['peqs']] + ch['shelves']


def preview(x, rate, fs, pairs):
    if (not np.isfinite(fs) or fs < 44100 or rate < 40000 or len(x)<rate/4 or
            not np.isfinite(x).all() or np.max(np.abs(x))==0):
        raise ValueError('use non-silent PCM audio and a confirmed DSP rate')
    n = fft.next_fast_len(len(x)+int(rate))
    f = fft.rfftfreq(n,1/rate)
    y = np.empty_like(x,dtype=float)
    for i,(old,new) in enumerate(pairs):
        ratio = transfer(f,new,fs)/transfer(f,old,fs)
        y[:,i] = fft.irfft(fft.rfft(x[:,i],n)*ratio,n)[:len(x)]
    # Integrate actual clip energy into logarithmic bands before matching.
    edges = np.geomspace(30,17000,145)
    centres = np.sqrt(edges[:-1]*edges[1:])
    def spectrum(z):
        a,p = signal.welch(z,rate,nperseg=min(32768,len(z)),axis=0)
        return 10*np.log10(np.histogram(a,edges,weights=p.sum(1))[0]+1e-25)
    before,after = spectrum(x),spectrum(y)
    if max(before)<-200:
        raise ValueError('no programme in the listening band')
    trim = loudness.equal_loudness_change_db(centres,before,after)
    if abs(trim)>=11.99:
        raise ValueError('loudness correction exceeds match range')
    y *= 10**(-trim/20)
    peak = max(np.max(np.abs(signal.resample_poly(z,4,1,axis=0))) for z in (x,y))
    scale = min(1.,10**(-1.01/20)/peak)
    return x*scale,y*scale,trim


def command(args):
    import pipeline
    x,rate = frames.read_wav(args.audio)
    if x.shape[1] not in (1,2) or len(x)>rate*60:
        raise ValueError('use at most 60 seconds of mono or stereo WAV')
    fs = args.dsp_rate
    if args.report:
        if args.before_afpx or args.after_afpx or args.channels:
            raise ValueError('choose a common-eq report or two banks')
        r = json.loads(Path(args.report).read_text(encoding='utf-8-sig'))
        if r.get('dsp_rate_hz') != fs or not isinstance(r.get('filters'),list):
            raise ValueError('expected a common-eq report at the supplied rate')
        pairs = [([], [('peq',*b) for b in r['filters']])]*x.shape[1]
        sources = [args.audio,args.report]
    else:
        if not (args.before_afpx and args.after_afpx and args.channels and
                len(args.channels) in (1,x.shape[1])):
            raise ValueError('supply both AFPX files and one common or two stereo channels')
        sources = [args.before_afpx,args.after_afpx]
        pairs = [tuple(bank(s,i) for s in sources) for i in args.channels]
        if len(pairs)==1:
            pairs *= x.shape[1]
    a,b,trim = preview(x,rate,fs,pairs)
    dest = Path(args.out_dir)
    dest.mkdir(parents=True,exist_ok=False)
    key = dict(run_id=str(uuid.uuid4()),labels={},trim_db=trim,mode='headphone_eq_preview')
    order = secrets.randbelow(2)
    for i,label in enumerate('XY'):
        j = i ^ order
        path = dest/('audition_'+label+'.wav')
        frames.write_wav(path,(a,b)[j],rate)
        key['labels'][label] = dict(source=str(Path(sources[j]).resolve()),
                                    source_sha256=pipeline._sha256_file(sources[j]),
                                    sha256=pipeline._sha256_file(path), **{'is':'AB'[j]})
    with (dest/'audition_key.json').open('x',encoding='utf8') as fh:
        json.dump(key,fh,indent=2)
    return dict(folder=str(dest),scope='Headphone preview of PEQ and shelves only. '
                'Approximate programme loudness match, shared 4x peak attenuation. '
                'Use ab-result after listening. Verify in the car separately.')
