"""Growl (VOCALOID4's GWL parameter) for converted banks.

A VOCALOID4 voicebank keeps its growl as a few short growled sounds at different pitches (the DDI's VQM
block: one VQMp per sound, each an EpR-analysed stretch plus its samples). The DBTool cannot make that
block, but it can analyse any held sound. So:

1. convert: ``add_growl`` writes the growl sounds into the converted folder as held notes of an extra
   phoneme, ``gwl`` (in the Vowels group, so the DBTool analyses it like a held vowel);
2. build: the DBTool analyses them like any other held note;
3. pack: ``pack.pack_db`` copies their analysis into a VQM block, which is what the editor's GWL slider
   plays (``gwl`` itself stays in the DB; nobody types it).

Where the growl comes from (``source``):

* ``auto``: made from the bank's own held vowel: period doubling locked to the voice's pitch (the
  rattling half-pitch of a real growl), a rough flutter, a little drive and rasp;
* ``alias:<oto alias>``: a growl the bank recorded itself (e.g. ``alias:a growl``);
* ``wav:<file>``: any growl recording of this singer.

Each source is turned into a few pitches around the bank's own, so GWL works across the range.
"""
import csv
import os

import numpy as np

from . import audio, dbtool_io, phonemes as P

GWL = 'gwl'
SR = 44100
SHIFTS = (-5, 0, 5)                   # semitones around the source pitch: one growl sound per pitch
PREFERRED = ('a', 'Q', '{', 'V', 'aa', 'o', 'e', 'O:', 'i', 'M', 'u', 'i:', 'u:')


def _lowpassed_noise(n, cutoff, sr, rng):
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / sr)
    X[f > cutoff] = 0
    y = np.fft.irfft(X, n)
    return y / (np.abs(y).max() + 1e-9)


def _bandpassed_noise(n, lo, hi, sr, rng):
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / sr)
    X[(f < lo) | (f > hi)] = 0
    y = np.fft.irfft(X, n)
    return y / (np.sqrt(np.mean(y ** 2)) + 1e-9)


def _envelope(x, sr, ms=5.0):
    k = max(1, int(ms * sr / 1000))
    return np.convolve(np.abs(x), np.ones(k) / k, 'same')


def pitch_phase(x, sr, f0_hint=None):
    """Instantaneous phase (radians, per sample) following the sound's own pitch."""
    ts, f0 = audio.f0_track(x, sr, 0.0, len(x) / sr)
    if len(f0) < 3:
        f = np.full(len(x), float(f0_hint or 150.0))
    else:
        f0 = np.clip(f0, 0.6 * np.median(f0), 1.6 * np.median(f0))
        f = np.interp(np.arange(len(x)) / sr, ts + 0.015, f0)
    return 2 * np.pi * np.cumsum(f) / sr


def growlify(x, sr=SR, f0=None, amount=1.0, seed=7):
    """A growled version of a held vowel: same vowel, same pitch, same loudness, with the rattle of a
    growl. amount 0..1.5."""
    x = np.asarray(x, dtype=np.float64)
    n = len(x)
    rng = np.random.default_rng(seed)
    phase = pitch_phase(x, sr, f0)
    # period doubling: every other glottal pulse weaker (the subharmonic that makes a growl rattle),
    # with its depth wandering a little so it does not sound like a machine
    depth = 0.55 * amount * (0.8 + 0.2 * _lowpassed_noise(n, 3.0, sr, rng))
    sub = 0.5 * (1 + np.cos(0.5 * phase))
    flutter = 0.22 * amount * _lowpassed_noise(n, 55.0, sr, rng)           # false-fold flutter
    y = x * (1 - depth * sub + flutter)
    # drive: rounds the peaks and adds the dense upper harmonics of a strained voice
    peak = np.abs(y).max() + 1e-9
    drive = 1.8 + 1.2 * amount
    y = 0.55 * y + 0.45 * peak * np.tanh(drive * y / peak) / np.tanh(drive)
    # rasp: air noise riding on the voice, pulsing with it
    rasp = _bandpassed_noise(n, 1200, 6000, sr, rng) * _envelope(y, sr) * (0.10 * amount) * (0.6 + 0.4 * sub)
    y = y + rasp
    y *= np.sqrt(np.mean(x ** 2) / (np.mean(y ** 2) + 1e-12))
    m = np.abs(y).max()
    if m > 0.95:
        y *= 0.95 / m
    return y.astype(np.float32)


def shift_pitch(x, semitones, sr=SR):
    """Pitch (and length) shift by resampling: fine for a few semitones of a held sound."""
    if not semitones:
        return x
    ratio = 2 ** (semitones / 12.0)
    return audio.resample(x, int(round(sr * ratio)), sr)


# ------------------------------------------------------------------ where the growl comes from
def _rows(seg):
    with open(os.path.join(seg, 'manifest.csv'), encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _held_vowel(seg):
    """(samples, f0, name) of the bank's best held vowel in the converted folder: its stationary's
    steady part."""
    stats = {r['unit']: r for r in _rows(seg) if r['kind'] == 'stationary'}
    for v in PREFERRED + tuple(sorted(stats)):
        r = stats.get(v)
        if r is None or v.split('#')[0] not in P.VOWELS:
            continue
        x, sr = audio.read_wav(os.path.join(seg, r['file'] + '.wav'))
        segs = dbtool_io.read_seg(os.path.join(seg, r['file'] + '.seg'))[0]
        body = [(a, b) for p, a, b in segs if p not in P.SIL]
        if not body:
            continue
        a, b = body[0]
        y = x[int(a * sr):int(b * sr)]
        if sr != SR:
            y = audio.resample(y, sr, SR)
        if len(y) > int(0.25 * SR):
            return y, float(r['f0_hz'] or 0) or None, '%s (%s)' % (v, r['file'])
    raise ValueError('no held vowel in %s to make a growl from' % seg)


def _trim(x, sr=SR):
    """The loud middle of a recording: from where it first reaches -20 dB of its peak to where it last does."""
    e = _envelope(x, sr, 10)
    on = np.where(e > 0.1 * e.max())[0]
    if not len(on):
        return x
    return x[on[0]:on[-1] + 1]


def load_source(seg, source='auto', bank=None):
    """(samples at 44.1 kHz, f0 hint or None, description, already growled?) for a growl source spec."""
    if source in (None, '', 'auto'):
        y, f0, what = _held_vowel(seg)
        return y, f0, 'made from the held vowel %s' % what, False
    if source.startswith('wav:'):
        path = source[4:]
        x, sr = audio.read_wav(path)
        if sr != SR:
            x = audio.resample(x, sr, SR)
        return _trim(x), None, 'recorded: %s' % os.path.basename(path), True
    if source.startswith('alias:'):
        alias = source[6:].strip()
        from . import oto
        if not bank or not os.path.isdir(bank):
            raise ValueError('growl alias "%s": the UTAU bank folder is needed' % alias)
        for e in oto.read_bank(bank):
            if alias in (e.raw_alias, e.alias, e.full):
                x, sr = audio.read_wav(e.wav)
                if sr != SR:
                    x = audio.resample(x, sr, SR)
                a = int(e.consonant * SR)
                b = int(e.end(len(x) / SR) * SR)
                if b - a < int(0.2 * SR):
                    a = int(e.offset * SR)
                return _trim(x[a:b]), None, 'recorded: alias "%s" (%s)' % (alias, os.path.basename(e.wav)), True
        raise ValueError('growl alias "%s" is not in the bank\'s oto.ini' % alias)
    raise ValueError('growl source must be auto, alias:<oto alias> or wav:<file>, not %r' % source)


# ------------------------------------------------------------------ writing the growl units
def add_growl(seg, source='auto', bank=None, amount=1.0, shifts=SHIFTS, log=print):
    """Write the growl sounds into a converted folder as held notes of the phoneme gwl (one per pitch),
    add gwl to its dictionary.txt and manifest.csv. Returns the number of growl sounds written."""
    rows = _rows(seg)
    rows = [r for r in rows if r['unit'] != GWL]
    for fn in os.listdir(seg):                            # a growl written before: replace it
        if fn.startswith('gwl_'):
            os.remove(os.path.join(seg, fn))
    y, f0, what, growled = load_source(seg, source, bank)
    if len(y) < int(0.2 * SR):
        raise ValueError('the growl source is too short (%.2f s; at least 0.2 s)' % (len(y) / SR))
    y = y[:int(1.6 * SR)]
    if not growled:
        y = growlify(y, SR, f0, amount)
    if f0 is None:
        _ts, tr = audio.f0_track(y, SR, 0.0, len(y) / SR)
        f0 = float(np.median(tr)) if len(tr) else 0.0
    pad, fade = int(0.2 * SR), int(0.01 * SR)
    sil = (np.random.default_rng(3).standard_normal(pad) * 1e-4).astype(np.float32)
    n = 0
    for k, st in enumerate(shifts):
        body = shift_pitch(y, st).astype(np.float32)
        if len(body) < int(0.25 * SR):
            continue
        body = body.copy()
        body[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
        body[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        x = np.concatenate([sil, body, sil])
        name = 'gwl_%02d' % (k + 1)
        base = os.path.join(seg, name)
        audio.write_wav(base + '.wav', x, SR)
        p0, p1, d = pad / SR, (pad + len(body)) / SR, len(x) / SR
        edge = fade / SR + min(0.05, 0.15 * (p1 - p0))        # same layout as the converter's stationaries
        p0, p1 = p0 + edge, p1 - edge
        dbtool_io.write_seg(base + '.seg', [('Sil', 0.0, p0), (GWL, p0, p1), ('Sil', p1, d)], stationaries=True)
        dbtool_io.write_trans(base + '.trans', ['Sil', GWL, 'Sil'], [([GWL], 1)])
        inset = min(0.02, 0.1 * (p1 - p0))
        dbtool_io.write_as(base + '.as0', dbtool_io.ArtSeg([GWL], 0, len(x), [p0 + inset, p1 - inset], [True]))
        hz = f0 * 2 ** (st / 12.0) if f0 else 0.0
        rows.append({'file': name, 'kind': 'stationary', 'unit': GWL, 'group': 'growl', 'utau_alias': '',
                     'utau_wav': '', 'f0_hz': '%.1f' % hz, 'boundary_detected': '',
                     'derived': 'growl %s%+d st' % ('' if growled else 'made ', st)})
        n += 1
    with open(os.path.join(seg, 'manifest.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else
                           ['file', 'kind', 'unit', 'group', 'utau_alias', 'utau_wav', 'f0_hz',
                            'boundary_detected', 'derived'])
        w.writeheader()
        w.writerows(rows)
    dpath = os.path.join(seg, 'dictionary.txt')
    if os.path.exists(dpath):
        add_to_dictionary(dpath)
    with open(os.path.join(seg, 'report.txt'), 'a', encoding='utf-8') as f:
        f.write('\ngrowl (GWL in VOCALOID4): %d sound(s), %s, around %.0f Hz\n' % (n, what, f0 or 0))
    log('growl: %d sound(s) %s' % (n, what))
    return n


def add_to_dictionary(path):
    """gwl into the Vowels group of a dictionary.txt, leaving every other line as it is."""
    lines = open(path, encoding='latin-1').read().splitlines()
    if any(ln.strip() == GWL for ln in lines):
        return
    for i, ln in enumerate(lines):
        if ln.startswith('phonetic_group(name="Vowels"'):
            lines.insert(i + 1, '\t' + GWL)
            break
    else:
        lines += ['', 'phonetic_group(name="Vowels", voiced=true):', '\t' + GWL, '']
    with open(path, 'w', encoding='latin-1', newline='\r\n') as f:
        f.write('\n'.join(lines) + '\n')


def has_growl(seg):
    return any(fn.startswith('gwl_') and fn.endswith('.wav') for fn in os.listdir(seg))
