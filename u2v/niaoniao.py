"""Export a converted folder as a NiaoNiao (袅袅虚拟歌手) voicebank: src/<name>/ with voice.d, inf.d,
charactor.txt, readme.txt and head.d.

NiaoNiao sings every note from one recording of its whole syllable, "ka" = the consonant and a long held
vowel, and stretches the vowel between two marks (FORMATS.md, "NiaoNiao"). Henkan makes each syllable from
its converted units: the [k a] transition, joined (phase aligned) onto the steady [a] it holds, so a CV,
VCV or CVVC bank alike gives clean, level-matched syllables, including ones it had to splice.
"""
import base64
import os
import shutil

import numpy as np

from . import audio, dbtool_io
from .deepvocal import CONS, SYMBOLS, VOWEL, read_units, group_pitch, _settle_pitches, _read_manifest

SR = 44100
XFADE = 0.03         # the [C V] -> held vowel crossfade
RELEASE = 0.1        # NiaoNiao's tail mark sits this far before the end: the release it plays at note off
FADE_OUT = 0.02


class Stationary:
    def __init__(self, name, ph, begin, end, group, f0):
        self.name, self.ph, self.begin, self.end, self.group, self.f0 = name, ph, begin, end, group, f0


def read_stationaries(seg):
    out = []
    for r in _read_manifest(seg):
        if r.get('kind') != 'stationary':
            continue
        p = os.path.join(seg, r['file'] + '.as0')
        try:
            a = dbtool_io.read_as(p)
        except (OSError, ValueError):
            continue
        off = a.cut_offset / float(SR)
        try:
            f0 = float(r.get('f0_hz') or 0)
        except ValueError:
            f0 = 0.0
        out.append(Stationary(r['file'], r['unit'].strip(), off + a.boundaries[0], off + a.boundaries[-1],
                              r.get('group', ''), f0))
    return out


def _load(seg, name):
    x, sr = audio.read_wav(os.path.join(seg, name + '.wav'))
    if sr != SR:
        x = audio.resample(x, sr, SR)
    return np.asarray(x, dtype=np.float64)


def join_held(head, body, f0):
    """head (ending in the vowel) crossfaded into the held vowel body at the offset within one pitch period
    where their waveforms line up best, the body's level matched to the head's."""
    ov = int(XFADE * SR)
    if len(head) < ov or len(body) < 2 * ov:
        return np.concatenate([head, body])
    period = int(SR / max(60.0, f0 or 120.0))
    ref = head[-ov:]
    best_d, best_r = 0, -2.0
    for d in range(0, min(period, len(body) - ov) + 1, 2):
        seg = body[d:d + ov]
        r = float(np.dot(ref, seg) / (np.linalg.norm(ref) * np.linalg.norm(seg) + 1e-9))
        if r > best_r:
            best_d, best_r = d, r
    rest = body[best_d:]
    rest = rest * 10 ** (float(np.clip(audio.rms_db(ref) - audio.rms_db(rest[:ov]), -9, 9)) / 20)
    w = np.linspace(0, 1, ov)
    return np.concatenate([head[:-ov], ref * (1 - w) + rest[:ov] * w, rest[ov:]])


def syllable(seg, unit, stat):
    """(samples, vowel start) for one syllable: [C V] from just before its consonant, then the held vowel."""
    begin, align, end = unit.marks
    x = _load(seg, unit.name)
    a = max(0, int(round((begin - 0.01) * SR)))
    cut = min(len(x), int(round((end + 0.04) * SR)))
    head = x[a:cut]
    if stat is not None:
        s = _load(seg, stat.name)
        body = s[int(round(stat.begin * SR)):int(round(stat.end * SR))]
        y = join_held(head, body, unit.f0 or stat.f0)
    else:
        y = x[a:]
    n = int(FADE_OUT * SR)
    if len(y) > 2 * n:
        y = y.copy()
        y[-n:] *= np.linspace(1, 0, n)
    return audio.limit(y, SR), int(round((align - begin + 0.01) * SR))


def plan(units, stats):
    """{symbol: (unit, stationary)} for the one pitch group the bank sings with."""
    best = {}
    for u in units:
        a, b = u.phns
        if b not in VOWEL.values() or (b == 'N\\' and a != 'Sil'):
            continue
        v = next(k for k, ph in VOWEL.items() if ph == b)
        if a == 'Sil':
            cands = [(v, 0)]
        else:
            cands = [(sym, CONS[c].index(a)) for sym, c, sv in SYMBOLS if sv == v and c in CONS and a in CONS[c]]
        for sym, rank in cands:
            if sym not in best or rank < best[sym][0]:
                best[sym] = (rank, u)
    held = {}
    for s in stats:
        held.setdefault(s.ph, s)          # the first take is Henkan's best
    return {sym: (u, held.get(u.phns[1])) for sym, (_, u) in best.items()}


def _encode(line):
    return base64.b64encode(line.encode('utf-8')) + b'\n'


def held_pitch(y, vowel):
    """The pitch the syllable holds after its consonant (Hz), or 0. NiaoNiao spaces its grains by the pitch
    inf.d gives and never measures it: the [C V] unit's own f0 can be two semitones off the held vowel."""
    t0 = vowel / float(SR) + 0.05
    t1 = len(y) / float(SR) - RELEASE
    if t1 - t0 < 0.1:
        return 0.0
    _ts, f = audio.f0_track(y, SR, t0, t1)
    f = f[np.isfinite(f) & (f > 0)]
    return float(np.median(f)) if len(f) else 0.0


def write_bank(folder, name, syllables, image=None, readme=''):
    """syllables: [(symbol, samples float, vowel start, pitch Hz)] -> NiaoNiao's files in folder."""
    os.makedirs(folder, exist_ok=True)
    # header lines carry no newline of their own, the entries do (as the Voicebank Maker writes them)
    inf = [base64.b64encode(b'v1') + b'\n',
           base64.b64encode(('%d 0 0 0 0 0 0 0 0 0' % len(syllables)).encode()) + b'\n']
    total = 0
    with open(os.path.join(folder, 'voice.d'), 'wb') as f:
        for sym, y, vowel, f0 in sorted(syllables, key=lambda s: s[0]):
            pcm = np.clip(np.round(y * 32767), -32768, 32767).astype('<i2')
            data = pcm.tobytes()
            tail = max(vowel + 1, len(pcm) - int(RELEASE * SR))
            amp_part = int(np.mean(np.abs(pcm[:vowel].astype(float)))) if vowel > 0 else 0
            amp_all = int(np.mean(np.abs(pcm.astype(float))))
            inf.append(_encode('%s %d %d %d %d %.1f %d %d\n' % (sym, total, len(data), vowel, tail, f0,
                                                                  amp_part, amp_all)))
            f.write(data)
            total += len(data)
    with open(os.path.join(folder, 'inf.d'), 'wb') as f:
        f.write(b''.join(inf))
    with open(os.path.join(folder, 'charactor.txt'), 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write('姓名:%s\n' % name)
    with open(os.path.join(folder, 'readme.txt'), 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write(readme)
    if image:
        try:
            from PIL import Image
            Image.open(image).convert('RGBA').resize((100, 100)).save(os.path.join(folder, 'head.d'), 'PNG')
        except Exception:                                   # noqa: BLE001 - the picture is optional
            pass


def bank_image(seg):
    """The UTAU bank's character picture (character.txt image=...), when the converted folder knows its bank."""
    from .fixer import bank_of
    bank = bank_of(seg)
    if not bank:
        return None
    for enc in ('utf-8-sig', 'cp932'):
        try:
            with open(os.path.join(bank, 'character.txt'), encoding=enc) as f:
                for line in f:
                    if line.lower().startswith('image='):
                        p = os.path.join(bank, line.split('=', 1)[1].strip())
                        return p if os.path.exists(p) else None
            return None
        except (OSError, UnicodeDecodeError):
            continue
    return None


def export(seg, out, name, color=None, log=print):
    """Write the NiaoNiao bank for converted folder seg into out/<name> (copy that folder into NiaoNiao's
    src folder). Returns the syllable names."""
    units = [u for u in read_units(seg) if color is None or u.group.split('@')[0] == color]
    stats = [s for s in read_stationaries(seg) if color is None or s.group.split('@')[0] == color]
    if not units:
        raise ValueError('no articulation units in %s' % seg)
    _settle_pitches(units)
    # NiaoNiao has one pitch per syllable: keep the group with the most units
    counts = {}
    for u in units:
        counts[u.group] = counts.get(u.group, 0) + 1
    group = max(counts, key=counts.get)
    units = [u for u in units if u.group == group]
    stats = [s for s in stats if s.group == group]
    pl = plan(units, stats)
    syl = []
    for sym, (u, st) in pl.items():
        y, vowel = syllable(seg, u, st)
        f0 = held_pitch(y, vowel) or u.f0 or (st.f0 if st else 0) \
            or 440.0 * 2 ** ((_midi(group_pitch(u)) - 69) / 12.0)
        syl.append((sym, y, vowel, f0))
    folder = os.path.join(out, name)
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    write_bank(folder, name, syl, bank_image(seg),
               'Ported from UTAU with Henkan.\r\nType the romaji syllables (ka, shi, tsu, n ...) as lyrics.\r\n')
    no_held = sorted(s for s, (_, st) in pl.items() if st is None)
    log('NiaoNiao: %d syllables at %s -> %s' % (len(syl), group_pitch(units[0]) or group, folder))
    if no_held:
        log('  no held vowel for: %s (they end where their unit does)' % ' '.join(no_held))
    if os.path.basename(os.path.normpath(out)).lower() == 'src' and \
            os.path.exists(os.path.join(os.path.dirname(os.path.normpath(out)), 'Niao.exe')):
        log('  installed: restart NiaoNiao and pick %s as the singer' % name)
    else:
        log('  copy that folder into NiaoNiao\'s "src" folder and pick %s as the singer' % name)
    return sorted(s[0] for s in syl)


def _midi(note):
    from .deepvocal import NOTES
    import re
    m = re.match(r'([A-G]#?)(-?\d)$', note or '')
    if not m:
        return 60
    return NOTES.index(m.group(1)) + 12 * (int(m.group(2)) + 1)
