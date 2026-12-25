"""Export a converted folder as a DeepVocal voicebank source: the unit wavs, voice.dvcfg and a DeepVocal
ToolBox project (.dvtb), ready for the ToolBox's "build models" and "export singer".

DeepVocal sings a note with two kinds of sample (FORMATS.md, "DeepVocal"):

* CV  "ka": the consonant into the vowel, with a steady vowel stretch it holds the note on.
* VX  "a_k", "a_a", "a_-": the vowel leaving into the next sound (a consonant, another vowel, silence).

Henkan's units are exactly these transitions, already cut, cleaned, level matched and with missing ones
spliced from others: [k a] becomes the CV "ka", [a k] the VX "a_k", [a Sil] "a_-". So the converted
folder (henkan.py convert) is the source, and every DeepVocal entry points into one of its wavs.
"""
import json
import os
import re
import shutil
import struct
import time

import numpy as np

from . import dbtool_io

# DeepVocal's built-in Japanese table, as the ToolBox stores it: symbol,consonant,vowel.
SYMBOLS_TXT = (
    'a,a,a i,i,i u,u,u e,e,e o,o,o n,n,n '
    'ba,b,a bya,by,a cha,ch,a da,d,a dya,dy,a fa,f,a fya,fy,a ga,g,a gya,gy,a ha,h,a hya,hy,a ja,j,a ka,k,a '
    'qa,q,a kya,ky,a ma,m,a mya,my,a na,n,a nya,ny,a pa,p,a pya,py,a ra,r,a rya,ry,a sa,s,a sha,sh,a ta,t,a '
    'tsa,ts,a tya,ty,a va,v,a vya,vy,a wa,w,a za,z,a nga,ng,a '
    'bi,by,i chi,ch,i di,dy,i fi,fy,i gi,gy,i hi,hy,i ji,jy,i ki,ky,i qi,qy,i mi,my,i ni,ny,i pi,py,i ri,ry,i '
    'shi,sh,i ti,ty,i tsi,ts,i vi,vy,i wi,w,i ngi,ng,i '
    'bu,b,u byu,by,u chu,ch,u du,d,u dyu,dy,u fu,f,u fyu,fy,u gu,g,u gyu,gy,u hu,h,u hyu,hy,u ju,j,u ku,k,u '
    'kyu,ky,u mu,m,u myu,my,u nu,n,u nyu,ny,u pu,p,u pyu,py,u ru,r,u ryu,ry,u su,s,u shu,sh,u tu,t,u '
    'tsu,ts,u tyu,ty,u vu,v,u vyu,vy,u zu,z,u ngu,ng,u '
    'be,b,e bye,by,e che,ch,e de,d,e dye,dy,e fe,f,e fye,fy,e ge,g,e gye,gy,e he,h,e hye,hy,e je,j,e ke,k,e '
    'qe,q,e kye,ky,e me,m,e mye,my,e ne,n,e nye,ny,e pe,p,e pye,py,e re,r,e rye,ry,e se,s,e she,sh,e te,t,e '
    'tse,ts,e tye,ty,e ve,v,e vye,vy,e we,w,e ze,z,e nge,ng,e '
    'bo,b,o byo,by,o cho,ch,o do,d,o dyo,dy,o fo,f,o fyo,fy,o go,g,o gyo,gy,o ho,h,o hyo,hy,o jo,j,o ko,k,o '
    'qo,q,o kyo,ky,o mo,m,o myo,my,o no,n,o nyo,ny,o po,p,o pyo,py,o ro,r,o ryo,ry,o so,s,o sho,sh,o to,t,o '
    'tso,ts,o tyo,ty,o vo,v,o vyo,vy,o wo,w,o ya,y,a yu,y,u ye,y,e yo,y,o zo,z,o ngo,ng,o '
    'zwa,zw,a zwi,zw,i zwe,zw,e zwo,zw,o sui,s,i')
SYMBOLS = [tuple(s.split(',')) for s in SYMBOLS_TXT.split()]
DV_VOWELS = ['a', 'i', 'u', 'e', 'o', 'n']
DV_VOICED = ['m', 'my', 'ny', 'r', 'ry', 'v', 'vy', 'w', 'y', 'ng']
DV_UNVOICED = ['b', 'by', 'd', 'dy', 'f', 'fy', 'h', 'hy', 'j', 'jy', 'k', 'ky', 'q', 'p', 'py', 's', 'sh',
               't', 'ts', 'ty', 'z', 'zw']

# DeepVocal vowel -> Henkan (VOCALOID) phoneme, and back
VOWEL = {'a': 'a', 'i': 'i', 'u': 'M', 'e': 'e', 'o': 'o', 'n': 'N\\'}
DV_OF_VOWEL = {v: k for k, v in VOWEL.items()}
# DeepVocal consonant -> the Henkan consonants that sing it, best first. Medial z / Z first: the CV follows
# a VX in a phrase far more often than it starts one. Later ones stand in when a bank lacks the first:
# ヴ sung as b (like the stock dictionary), "hu" as ふ. q (kw), ng (nasal g) and zw have no VOCALOID unit.
CONS = {
    'k': ['k'], 'ky': ["k'"], 'g': ['g'], 'gy': ["g'"], 's': ['s'], 'sh': ['S'], 'z': ['z', 'dz'],
    'j': ['Z', 'dZ'], 'jy': ['Z', 'dZ'], 'ts': ['ts'], 'ch': ['tS'], 't': ['t'], 'ty': ["t'"], 'd': ['d'],
    'dy': ["d'"], 'n': ['n'], 'ny': ['J'], 'h': ['h', 'p\\'], 'hy': ['C'], 'f': ['p\\'], 'fy': ["p\\'"],
    'b': ['b'], 'by': ["b'"], 'p': ['p'], 'py': ["p'"], 'm': ['m'], 'my': ["m'"], 'y': ['j'], 'r': ['4'],
    'ry': ["4'"], 'w': ['w'], 'v': ['v', 'b'], 'vy': ["v'", "b'"], 'ng': ['g'],
}

# A VX only carries the closure of what follows, which a palatal consonant shares with its plain one: a
# bank with no [a k'] still gets "a_ky" from [a k] (ranked after the real thing).
VX_PLAIN = {'ky': 'k', 'gy': 'g', 'ty': 't', 'dy': 'd', 'ny': 'n', 'hy': 'h', 'fy': 'f', 'by': 'b', 'py': 'p',
            'my': 'm', 'ry': 'r', 'vy': 'v', 'jy': 'j', 'q': 'k', 'qy': 'k', 'ng': 'g', 'zw': 'z'}

# ん: N\\ on its own, and the nasal VOCALOID gives it before a consonant
N_CODA = ['N\\', 'N', 'n', 'm', "N'", 'J', "m'"]

LEAD = 0.06          # DeepVocal's connect point: the crossfade into a sample starts this far into it
TAIL_PAD = 0.06      # a VX runs this far past its tail point (the next CV fades in over it)
TAIL_IN_CONS = 0.025  # a VX's tail point sits this far into the consonant it leads to
TAIL_IN_VOWEL = 0.08  # ... or into a vowel / silence (the next sound's onset needs more room)

NOTES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
NOTE_IN_GROUP = re.compile(r'([A-G]#?)(-?\d)$')


def note_name(hz):
    """'D#4' for 311 Hz."""
    m = int(round(69 + 12 * np.log2(hz / 440.0)))
    return '%s%d' % (NOTES[m % 12], m // 12 - 1)


class Unit:
    """One Henkan articulation unit: file, phonemes, marks (begin, align, end) and its wav length."""

    def __init__(self, name, phns, marks, length, group, f0):
        self.name, self.phns, self.marks, self.length = name, phns, marks, length
        self.group, self.f0 = group, f0


def read_units(seg):
    """The two-phoneme articulation units of a converted folder."""
    out = []
    for r in _read_manifest(seg):
        if r.get('kind') != 'art' or len(r['unit'].split()) != 2:
            continue
        base = os.path.join(seg, r['file'])
        want = r['unit'].split()
        a = None
        for i in range(8):
            p = '%s.as%d' % (base, i)
            if not os.path.exists(p):
                break
            try:
                b = dbtool_io.read_as(p)
            except ValueError:
                continue
            if b.phns == want:
                a = b
                break
        if a is None or not os.path.exists(base + '.wav'):
            continue
        n = _wav_frames(base + '.wav')
        off = a.cut_offset / 44100.0
        marks = [off + t for t in a.boundaries]
        try:
            f0 = float(r.get('f0_hz') or 0)
        except ValueError:
            f0 = 0.0
        out.append(Unit(r['file'], want, marks, n / 44100.0, r.get('group', ''), f0))
    return out


def _read_manifest(seg):
    import csv
    with open(os.path.join(seg, 'manifest.csv'), encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _wav_frames(path):
    import wave
    with wave.open(path, 'rb') as w:
        return w.getnframes()


def cv_entry(u):
    """A CV sample from [C V] (or [Sil V]): start a little before the consonant, the vowel held from the
    end mark (where the transition has settled) to near the end of the recording."""
    begin, align, end = u.marks
    start = max(0.0, begin - LEAD)
    stop = u.length
    vowel_end = stop - 0.06
    vowel_start = end
    if vowel_start > vowel_end - 0.03:            # a short tail: hold the later half of the vowel
        vowel_start = align + 0.5 * (vowel_end - align)
    if not (start <= begin <= align < vowel_start < vowel_end):
        return None
    return {'srcType': 'CV', 'startTime': start, 'endTime': stop, 'connectPoint': begin - start,
            'preutterance': align - start, 'vowelStart': vowel_start - start, 'vowelEnd': vowel_end - start,
            'tailPoint': stop - 0.005 - start}


def vx_entry(u):
    """A VX sample from [V X]: from inside the held vowel to just past the onset of what follows."""
    begin, align, end = u.marks
    start = max(0.0, begin - LEAD)
    into = TAIL_IN_VOWEL if u.phns[1] in DV_OF_VOWEL or u.phns[1] == 'Sil' else TAIL_IN_CONS
    tail = min(align + into, u.length - TAIL_PAD)
    if not (start <= begin < align < tail):
        return None
    return {'srcType': 'VX', 'startTime': start, 'endTime': tail + TAIL_PAD, 'connectPoint': begin - start,
            'tailPoint': tail - start}


def _rank(options, ph):
    return options.index(ph) if ph in options else len(options)


def plan(units):
    """{(pitch, symbol): (entry, unit)} for every DeepVocal sample the units can make."""
    best = {}

    def put(pitch, sym, rank, u, entry):
        if entry is None:
            return
        k = (pitch, sym)
        if k not in best or rank < best[k][0]:
            best[k] = (rank, entry, u)

    for u in units:
        pitch = group_pitch(u)
        a, b = u.phns
        if a == 'Sil' and b in DV_OF_VOWEL:                       # "a", "n": a vowel from silence
            v = DV_OF_VOWEL[b]
            put(pitch, v, 0, u, cv_entry(u))
        elif a not in DV_OF_VOWEL and a != 'Sil' and b in DV_OF_VOWEL and b != 'N\\':
            v = DV_OF_VOWEL[b]
            for sym, c, sv in SYMBOLS:
                if sv == v and c in CONS and a in CONS[c]:
                    put(pitch, sym, _rank(CONS[c], a), u, cv_entry(u))
        elif a in DV_OF_VOWEL:
            v = DV_OF_VOWEL[a]
            if b == 'Sil':
                put(pitch, v + '_-', 0, u, vx_entry(u))
            elif b in DV_OF_VOWEL:
                # "n" is both ん (a vowel to DeepVocal) and the n of "na": a real [a n] wins
                put(pitch, v + '_' + DV_OF_VOWEL[b], 1, u, vx_entry(u))
            else:
                for c, rank in _next_consonants(b):
                    put(pitch, v + '_' + c, rank, u, vx_entry(u))
        elif a in N_CODA and b not in DV_OF_VOWEL and b != 'Sil':
            # ん before a consonant: VOCALOID sings it as the nasal that consonant wants ([N k], [m b], [n t])
            for c, rank in _next_consonants(b):
                put(pitch, 'n_' + c, 10 * rank + N_CODA.index(a), u, vx_entry(u))
    return {k: (e, u) for k, (_, e, u) in best.items()}


def _next_consonants(ph):
    """[(DeepVocal consonant, rank)] a VX into Henkan consonant ph can stand for."""
    out = []
    for c in DV_VOICED + DV_UNVOICED + ['g', 'gy', 'ch', 'n']:
        opts = CONS.get(c, []) + [p for p in CONS.get(VX_PLAIN.get(c), []) if p not in CONS.get(c, [])]
        if ph in opts:
            out.append((c, _rank(opts, ph)))
    return out


_pitch_cache = {}


def group_pitch(u):
    """The note a unit's group was recorded at: the group's own note name (main@D#4), else its pitch."""
    m = NOTE_IN_GROUP.search(u.group.split('@')[-1])
    if m:
        return m.group(1) + m.group(2)
    if u.group in _pitch_cache:
        return _pitch_cache[u.group]
    return note_name(u.f0) if u.f0 > 0 else ''


def _settle_pitches(units):
    """One note per group (the median of its units' pitch), so a group's samples share a key."""
    _pitch_cache.clear()
    by = {}
    for u in units:
        if u.f0 > 0:
            by.setdefault(u.group, []).append(u.f0)
    for g, v in by.items():
        _pitch_cache[g] = note_name(float(np.median(v)))


def write_dvcfg(path, entries):
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    out = {}
    for (pitch, sym), (e, u) in sorted(entries.items()):
        d = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in e.items()}
        d.update(pitch=pitch, symbol=sym, wavName=u.name + '.wav', updateTime=stamp)
        out['%s->%s' % (pitch, sym)] = d
    txt = json.dumps(out, indent=3, sort_keys=True, ensure_ascii=False, separators=(',', ' : '))
    with open(path, 'w', encoding='utf-8', newline='\r\n') as f:
        f.write(txt + '\n')


def _qstr(s):
    b = s.encode('utf-8') if isinstance(s, str) else s
    return struct.pack('<I', len(b)) + b


def write_dvtb(path, wav_dir, model_dir, export_dir, pitch, name):
    """A DeepVocal ToolBox project: DeepVocal's Japanese tables plus the folders to build from and into."""
    crlf = '\r\n'.join
    body = (_qstr('') + _qstr(crlf(','.join(s) for s in SYMBOLS))
            + _qstr(crlf(v + ',' + v for v in DV_VOWELS)) + _qstr(crlf(DV_VOICED)) + _qstr(crlf(DV_UNVOICED))
            + struct.pack('<II', 0, 0) + struct.pack('<I', 1) + _qstr(wav_dir) + struct.pack('<IB', 1, 0)
            + _qstr(model_dir) + _qstr(export_dir) + _qstr(pitch) + _qstr(name))
    with open(path, 'wb') as f:
        f.write(b'SHARPKEYTOOLBOX' + struct.pack('<I', 1) + struct.pack('<I', len(body)) + body)


def export(seg, out, name, color=None, log=print):
    """Write a DeepVocal source bank for the converted folder seg into out: VoiceWav/ (wavs + voice.dvcfg),
    Voicedata/ (where the ToolBox puts its models) and <name>.dvtb. Returns the entries written."""
    units = read_units(seg)
    if color is not None:
        units = [u for u in units if u.group.split('@')[0] == color]
    if not units:
        raise ValueError('no articulation units in %s%s' % (seg, ' for colour %s' % color if color else ''))
    _settle_pitches(units)
    entries = plan(units)
    wav_dir = os.path.join(out, 'VoiceWav')
    os.makedirs(wav_dir, exist_ok=True)
    os.makedirs(os.path.join(out, 'Voicedata'), exist_ok=True)
    for _, u in entries.values():
        dst = os.path.join(wav_dir, u.name + '.wav')
        if not os.path.exists(dst):
            shutil.copyfile(os.path.join(seg, u.name + '.wav'), dst)
    write_dvcfg(os.path.join(wav_dir, 'voice.dvcfg'), entries)
    pitches = sorted({p for p, _ in entries}, key=lambda p: (p == '', p))
    singer = os.path.join(out, name)
    write_dvtb(os.path.join(out, name + '.dvtb'), os.path.abspath(wav_dir),
               os.path.abspath(os.path.join(out, 'Voicedata')), os.path.abspath(singer), pitches[0], name)
    cv = sorted({s for _, s in entries if '_' not in s})
    vx = sorted({s for _, s in entries if '_' in s})
    want_cv = sorted({s for s, c, _ in SYMBOLS if c in CONS or c in DV_VOWELS})
    missing = [s for s in want_cv if s not in cv]
    log('DeepVocal: %d CV + %d VX samples at %s' % (len(cv), len(vx), ', '.join(p or '(no pitch)' for p in pitches)))
    if missing:
        log('  CV the bank has no unit for: %s' % ' '.join(missing))
    log('  open %s in DeepVocal ToolBox, build the models, then export the singer' %
        os.path.join(out, name + '.dvtb'))
    return entries
