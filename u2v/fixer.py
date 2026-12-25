"""Fixer Upper: read what the devkit made of a voice and fix what went wrong.

It reads three things:

* the converted folder (every unit's .wav, its .seg phoneme times and manifest.csv),
* the singer DB the DBTool built from it (which units made it in, and the pitch, loudness and spectrum
  the DBTool analysed for every 5.8 ms frame of every unit: see dbframes),
* the original UTAU recordings each unit was cut from,

and looks for:

=============  ==================================================================  =====================
kind           what it means                                                       fix
=============  ==================================================================  =====================
missing        the DBTool left a unit out of the DB                                rebuild
octave         the DBTool analysed a unit an octave off (it buzzes)                raise the fundamental
pitch-jumps    the DBTool's pitch jumps around inside a unit (crackles, warbles)  raise the fundamental
dropout        the DBTool heard no voice in part of a vowel (hoarse, crackles)     raise the fundamental
join           a transition's vowel edge doesn't match its held vowel (a dip or    move the mark into the
               jump where VOCALOID joins them)                                      full part / match level
blip           pitch or volume jumps inside a vowel (a hiccup in every note)       convert again / another
                                                                                    recording
mixup          the vowel sounds like another vowel than its label ([k a] sings o)  rebuild it from others
damage         the unit sounds different from the recording it came from           take the recording back
clipping       flattened peaks (distortion)                                        repair the peaks
click          a sample jump (a tick) where there should be none                   smooth it
dc             the waveform sits off zero (thumps at note starts)                  re-centre it
noise          hiss / hum in what should be silence                                quiet the silence
level          much louder or quieter than the same vowel elsewhere                match the level
short-loop     a held vowel shorter than VOCALOID likes (loops audibly)            (record longer)
=============  ==================================================================  =====================

    findings = diagnose(seg_folder, db_path)          # list[Finding]
    applied  = apply_fixes(seg_folder, findings)      # in place; the originals go to _fixer_backup/
"""
import csv
import glob
import json
import os
import re
import shutil
import struct
from collections import defaultdict
from dataclasses import asdict, dataclass, field

import numpy as np

from . import audio, dbframes, dbtool_io, phonemes as P

SR = 44100
BACKUP = '_fixer_backup'
REPORT_JSON = 'fixup.json'
REPORT_TXT = 'fixup_report.txt'

KINDS = {   # kind: (title, plain words for the report)
    'missing': ('Missing from the DB', 'the DBTool left these units out: they cannot sing'),
    'octave': ('Buzzing (octave errors)', 'the DBTool read their pitch an octave off, so they buzz'),
    'pitch-jumps': ('Unstable pitch analysis', "the DBTool's pitch jumps around inside them (crackle, warble)"),
    'dropout': ('Lost voice', 'the DBTool heard no voice in part of a vowel: it turns hoarse or crackles there'),
    'join': ('Bad joins', "a transition doesn't match the held vowel it hands over to: a jump or dip between notes"),
    'blip': ('Hiccups', 'the pitch or volume jumps inside a vowel: a blip on every note that uses it'),
    'mixup': ('Mix-ups', 'the vowel sounds like a different vowel than its label'),
    'damage': ('Quality damage', 'they sound different from the recording they were cut from'),
    'clipping': ('Clipping', 'flattened peaks: distortion'),
    'click': ('Clicks', 'a tick where the waveform jumps'),
    'dc': ('DC offset', 'the waveform sits off zero: a thump at note starts'),
    'noise': ('Noisy silence', 'hiss or hum where it should be silent'),
    'level': ('Volume jumps', 'much louder or quieter than the same vowel in other units'),
    'short-loop': ('Short held vowels', 'held notes loop audibly; only a longer recording helps'),
}
ORDER = list(KINDS)
DB_KINDS = ('missing', 'octave', 'pitch-jumps', 'dropout', 'join', 'blip')    # read from the built DB


@dataclass
class Finding:
    kind: str
    unit: str                 # "k a", "a"
    file: str = ''            # converted file (no extension), '' for DB-level findings
    severity: str = 'warn'    # 'bad' | 'warn'
    what: str = ''
    fix: str = ''             # rebuild | boost | avoid | restore | declip | declick | dc | denoise | gain | remark | ''
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------ reading the converted folder
def read_manifest(seg):
    with open(os.path.join(seg, 'manifest.csv'), encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def bank_of(seg):
    """The UTAU bank a folder was converted from (report.txt says)."""
    try:
        with open(os.path.join(seg, 'report.txt'), encoding='utf-8') as f:
            for line in f:
                if line.startswith('bank: '):
                    return line[6:].strip()
    except OSError:
        pass
    return None


def _base(p):
    """'a#1' -> 'a', 'aX1' -> 'a'."""
    return re.sub(r'(#|%s)\d+$' % dbtool_io.EVEC_STANDIN, '', p)


def _std(p):
    """Phoneme names as the DB has them: the EVEC stand-in aX1 is a#1 once built."""
    return re.sub(r'%s(\d+)$' % dbtool_io.EVEC_STANDIN, r'#\1', p)


def _segments(seg, name):
    try:
        return dbtool_io.read_seg(os.path.join(seg, name + '.seg'))[0]
    except Exception:                                   # noqa: BLE001 - validate reports broken files
        return []


def _seg_list(s):
    """read_seg's result as [(phoneme, begin, end)] whatever shape it comes in."""
    out = []
    for x in s or []:
        if isinstance(x, (tuple, list)) and len(x) >= 3:
            out.append((x[0], float(x[1]), float(x[2])))
    return out


# ------------------------------------------------------------------ reading the built DB
def _name(s):
    return re.sub(r'%(\d+)%', lambda m: chr(int(m.group(1))), s)


def db_units(db_path):
    """{('art', p1, p2[, p3]) | ('stat', p): file path} for every unit the DBTool wrote."""
    root = os.path.join(os.path.abspath(db_path), 'voice')
    out = {}
    for kind, key in (('articulation', 'art'), ('stationary', 'stat')):
        base = os.path.join(root, kind)
        for dp, _, files in os.walk(base):
            for fn in files:
                if fn.endswith('.dat'):
                    continue
                f = os.path.join(dp, fn)
                parts = [_name(x) for x in os.path.relpath(f, base).split(os.sep)]
                if key == 'art':
                    out[('art',) + tuple(p.lstrip('^') for p in parts)] = f
                else:
                    out[('stat', parts[1] if len(parts) > 2 else parts[0])] = f
    return out


def frame_pitches(path):
    """First-harmonic frequency (Hz) of every analysed frame of one DB unit file (FRM2 frames: u32 partial
    count at +28, f32 frequencies from +32). Frames without a usable value are left out."""
    try:
        b = open(path, 'rb').read()
    except OSError:
        return np.zeros(0)
    f1 = []
    for m in re.finditer(b'FRM2', b):
        i = m.start()
        if i + 36 <= len(b) and 0 < struct.unpack_from('<I', b, i + 28)[0] < 4000:
            v = struct.unpack_from('<f', b, i + 32)[0]
            if 40 < v < 2000:
                f1.append(v)
    return np.array(f1, dtype=float)


# ------------------------------------------------------------------ audio measurements
def _db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-9) if len(x) else -180.0


def clipped_runs(x, thr=0.999, min_run=3):
    """[(start, end)] runs of >= min_run samples stuck at full scale."""
    hot = np.abs(x) >= thr
    if not hot.any():
        return []
    d = np.diff(np.concatenate([[0], hot.astype(np.int8), [0]]))
    starts, ends = np.where(d == 1)[0], np.where(d == -1)[0]
    return [(int(a), int(b)) for a, b in zip(starts, ends) if b - a >= min_run]


def find_clicks(x, spans, sr=SR, snaps_anywhere=True):
    """Sample indexes of clicks. Two kinds:

    * a *snap*: sound switching on out of digital silence in one sample (a hard cut; real recordings always
      have some noise floor before a sound), looked for anywhere;
    * a *jump*: a spike in the waveform's second difference far above its surroundings, looked for only in
      spans (steady voiced stretches), so plosive bursts and fricatives are not mistaken for clicks.
    """
    out = []
    if len(x) < 64:
        return out
    d2 = np.abs(np.diff(x, 2))
    w = int(0.004 * sr)
    k2 = int(0.002 * sr)
    if snaps_anywhere:
        for c in np.where(d2 > 0.08)[0] + 1:
            if c > k2 and c + k2 < len(x) and np.abs(x[c - k2:c - 1]).max() < 0.003 \
                    and np.abs(x[c:c + k2]).mean() > 0.04:
                if not out or c - out[-1] > w:
                    out.append(int(c))
    k = np.ones(2 * w + 1) / (2 * w + 1)
    for a, b in spans:
        a, b = max(int(a * sr) + w, 2), min(int(b * sr) - w, len(d2) - 1)
        if b - a < 4 * w:
            continue
        seg = d2[a:b]
        local = np.convolve(seg, k, 'same') + 1e-6      # running mean over 8 ms: a click barely moves it
        cand = np.where((seg > 0.06) & (seg > 14 * local))[0]
        last = -10 ** 9
        for c in cand:
            if c - last > w and all(abs(a + c + 1 - o) > w for o in out):
                out.append(a + int(c) + 1)
                last = c
    return sorted(out)[:8]


def steady_spans(segs, guard=0.03):
    """Voiced, held stretches of a unit: vowel / nasal segments, minus `guard` seconds after a consonant
    (its burst and aspiration spill into the next segment) and before one."""
    out = []
    for i, (p, a, b) in enumerate(segs):
        if not (_base(p) in P.SUSTAINED or _base(p) in P.NASAL):
            continue
        prev = segs[i - 1][0] if i else 'Sil'
        nxt = segs[i + 1][0] if i + 1 < len(segs) else 'Sil'
        if not (_base(prev) in P.SUSTAINED or _base(prev) in P.NASAL):
            a += guard
        if not (_base(nxt) in P.SUSTAINED or _base(nxt) in P.NASAL):
            b -= guard
        if b - a > 0.03:
            out.append((a, b))
    return out


def noise_floor(s, sr=SR):
    """Level (dB) of the quiet part of a silent stretch: the 20th percentile of its 20 ms frames, so the
    edges (where the voice fades in or out) don't count."""
    w = int(0.02 * sr)
    if len(s) < 3 * w:
        return None
    fr = s[:len(s) // w * w].reshape(-1, w)
    return float(np.percentile(20 * np.log10(np.sqrt(np.mean(fr.astype(np.float64) ** 2, axis=1)) + 1e-9), 20))


def band_shape(x, sr=SR):
    """Average 24-band log spectrum of voiced frames, level removed (the timbre / vowel colour)."""
    if len(x) < int(0.05 * sr):
        return None
    ft = audio.Features(x, sr)
    sel = ft.voiced if ft.voiced.any() else ft.energy > ft.peak - 20
    if sel.sum() < 3:
        return None
    s = ft.spec[sel].mean(axis=0)
    return s - s.mean()


# ------------------------------------------------------------------ diagnose
class _Ctx:
    def __init__(self, seg, rows):
        self.seg, self.rows = seg, rows
        self.cache = {}

    def wav(self, name):
        if name not in self.cache:
            try:
                x, sr = audio.read_wav(os.path.join(self.seg, name + '.wav'))
                self.cache[name] = audio.resample(x, sr, SR) if sr != SR else x
            except (OSError, ValueError):
                self.cache[name] = None
        return self.cache[name]


# vowels that glide or are built from another vowel on purpose (English Q@ starts as Q): no fixed colour
GLIDING = {'aI', 'eI', 'OI', '@U', 'aU', 'oU', 'I@', 'e@', 'U@', 'Q@', 'O@', '@r'} | set(getattr(P, 'EN_RHOTIC', {}))


def _vowel_spans(segs, unit=None):
    """Vowel segments long enough to measure; only the unit's own phonemes when unit is given (the rest of
    the file is context VOCALOID never plays)."""
    own = set(unit.split()) if unit else None
    return [(p, a, b) for p, a, b in segs if _base(p) in P.VOWELS and b - a >= 0.06 and (own is None or p in own)]


def _check_audio(ctx, out, log):
    """Per-file checks: clipping, clicks, DC, noisy silence, short held vowels; collects vowel levels and
    vowel colours for the bank-wide checks."""
    levels = defaultdict(list)        # (group, vowel) -> [(dB, file, unit)]
    shapes = defaultdict(list)        # (group, vowel) -> [(shape, file, unit)]
    n = len(ctx.rows)
    for k, r in enumerate(ctx.rows):
        if k and k % 300 == 0:
            log('  listening %d/%d' % (k, n))
        name, unit, kind = r['file'], r['unit'], r['kind']
        x = ctx.wav(name)
        if x is None:
            out.append(Finding('missing', unit, name, 'bad', 'the converted file %s.wav is unreadable' % name,
                               'rebuild'))
            continue
        segs = _seg_list(_segments(ctx.seg, name))
        runs = clipped_runs(x)
        if runs:
            nclip = sum(b - a for a, b in runs)
            out.append(Finding('clipping', unit, name, 'bad' if nclip > 40 else 'warn',
                               '%d clipped samples in %d places' % (nclip, len(runs)), 'declip',
                               {'samples': nclip}))
        silent = [(a, b) for p, a, b in segs if p in P.SIL and b - a >= 0.03]
        clicks = find_clicks(x, steady_spans(segs))
        if clicks:
            out.append(Finding('click', unit, name, 'warn', '%d click(s) at %s s' % (
                len(clicks), ', '.join('%.3f' % (c / SR) for c in clicks[:4])), 'declick', {'at': clicks}))
        spans = _vowel_spans(segs, unit)
        if spans:
            body = np.concatenate([x[int(a * SR):int(b * SR)] for _p, a, b in spans])
            dc = float(np.mean(body)) if len(body) else 0.0
            if abs(dc) > 0.015:
                out.append(Finding('dc', unit, name, 'warn', 'the waveform sits %.3f off zero' % dc, 'dc',
                                   {'dc': dc}))
            vdb = _db(body)
            for p, a, b in spans:
                seg_x = x[int(a * SR):int(b * SR)]
                if _base(p) not in GLIDING:
                    levels[(r['group'], _base(p))].append((_db(seg_x), name, unit))
                if kind == 'art' and (b - a) >= 0.08 and _base(p) not in GLIDING:
                    mid = seg_x[int(0.2 * len(seg_x)):int(0.8 * len(seg_x))]
                    sh = band_shape(mid)
                    if sh is not None:
                        shapes[(r['group'], _base(p))].append((sh, name, unit))
            for a, b in silent:
                floor = noise_floor(x[int(a * SR):int(b * SR)])
                if floor is not None and floor > vdb - 38 and floor > -55:
                    out.append(Finding('noise', unit, name, 'warn',
                                       'the silence is only %.0f dB below the voice' % (vdb - floor), 'denoise',
                                       {'gap_db': round(vdb - floor, 1)}))
                    break
        if kind == 'stationary':
            st = [b - a for p, a, b in segs if p not in P.SIL]
            if st and st[0] < 0.25:
                out.append(Finding('short-loop', unit, name, 'warn',
                                   'the held part is only %.2f s; VOCALOID loops it on long notes' % st[0]))
    return levels, shapes


def _check_levels(levels, out):
    for (g, v), lst in levels.items():
        if len(lst) < 5:
            continue
        med = float(np.median([d for d, _f, _u in lst]))
        for d, name, unit in lst:
            if abs(d - med) > 6.0 and d > -60:
                out.append(Finding('level', unit, name, 'warn', '[%s] is %.0f dB %s than the bank\'s usual %s' % (
                    unit, abs(d - med), 'louder' if d > med else 'quieter', v), 'gain',
                    {'gain_db': round(float(np.clip(med - d, -9, 9)), 1)}))


def _check_mixups(shapes, out):
    """A vowel whose colour is much closer to another vowel's usual colour than to its own label's is a
    mix-up. The usual colour of each vowel is the median over all units carrying that label, so a few
    mislabelled units cannot drag it along."""
    by_group = defaultdict(dict)
    for (g, v), lst in shapes.items():
        if len(lst) >= 4:
            by_group[g][v] = np.median(np.stack([s for s, _f, _u in lst]), axis=0)
    flagged = set()
    for (g, v), lst in shapes.items():
        refs = by_group.get(g, {})
        if v not in refs or len(refs) < 3:
            continue
        own_spread = np.median([np.linalg.norm(s - refs[v]) for s, _f, _u in lst]) + 1e-6
        for s, name, unit in lst:
            d_own = np.linalg.norm(s - refs[v])
            best, d_best = min(((w, np.linalg.norm(s - r)) for w, r in refs.items() if w != v),
                               key=lambda t: t[1])
            if d_own > 2.2 * own_spread and d_best < 0.6 * d_own and (name, unit) not in flagged:
                flagged.add((name, unit))
                score = float(d_own / d_best)
                sure = score >= 1.9                      # below that: say so, but let an ear decide
                out.append(Finding('mixup', unit, name, 'bad' if sure else 'warn',
                                   'the "%s" in [%s] sounds like "%s"%s' % (
                                       v, unit, best, '' if sure else ' (maybe: listen to it)'),
                                   'avoid' if sure else '',
                                   {'label': v, 'sounds_like': best, 'score': round(score, 2)}))


def _check_damage(ctx, out, log):
    """Recorded units against the UTAU recording they were cut from: clipping or a changed timbre that the
    original does not have is damage done on the way."""
    bank = bank_of(ctx.seg)
    if not bank or not os.path.isdir(bank):
        log('  (original recordings not found: skipping the comparison with them)')
        return
    from . import oto
    try:
        entries = oto.read_bank(bank)
    except Exception as ex:                             # noqa: BLE001 - a bank that changed since converting
        log('  (could not read the bank\'s oto.ini: %s)' % ex)
        return
    idx = {}
    for e in entries:
        idx.setdefault((os.path.normcase(os.path.relpath(e.wav, bank)), e.raw_alias), e)
    src_cache = {}
    checked = 0
    for r in ctx.rows:
        if r['kind'] != 'art' or r.get('derived') or not r.get('utau_wav'):
            continue
        e = idx.get((os.path.normcase(r['utau_wav']), r['utau_alias']))
        x = ctx.wav(r['file'])
        if e is None or x is None or len(x) < int(0.05 * SR):
            continue
        if e.wav not in src_cache:
            try:
                s, sr = audio.read_wav(e.wav)
                src_cache[e.wav] = audio.resample(s, sr, SR) if sr != SR else s
            except (OSError, ValueError):
                src_cache[e.wav] = None
            if len(src_cache) > 40:
                src_cache.pop(next(iter(src_cache)))
        s = src_cache[e.wav]
        if s is None:
            continue
        lo = max(0, int((e.offset - 0.5) * SR))
        hi = min(len(s), int((e.end(len(s) / SR) + 0.5) * SR) + len(x))
        region = s[lo:hi]
        core = x[int(0.01 * SR):len(x) - int(0.01 * SR)]
        if len(region) <= len(core) or len(core) < 256:
            continue
        nfft = 1 << int(np.ceil(np.log2(len(region) + len(core))))
        c = np.fft.irfft(np.fft.rfft(region, nfft) * np.conj(np.fft.rfft(core, nfft)), nfft)[:len(region) - len(core)]
        at = int(np.argmax(c))
        ref = region[at:at + len(core)]
        if len(ref) < len(core):
            continue
        corr = float(np.dot(ref, core) / (np.linalg.norm(ref) * np.linalg.norm(core) + 1e-12))
        if corr < 0.6:
            continue                                     # not a straight cut (resampled, spliced): no verdict
        checked += 1
        made_clip = sum(b - a for a, b in clipped_runs(core))
        src_clip = sum(b - a for a, b in clipped_runs(ref))
        g = float(np.sqrt(np.mean(core ** 2) / (np.mean(ref ** 2) + 1e-12)))
        shape_x, shape_s = band_shape(core), band_shape(ref)
        tilt = 0.0
        if corr >= 0.9 and shape_x is not None and shape_s is not None:     # a straight cut: compare tone
            tilt = float(np.sqrt(np.mean((shape_x - shape_s) ** 2)) * 8.686)
        src_at = (lo + at - int(0.01 * SR)) / SR
        if made_clip > 10 and made_clip > 3 * src_clip:
            out.append(Finding('damage', r['unit'], r['file'], 'bad', 'converting clipped it (%d samples) but the '
                               'recording is clean' % made_clip, 'restore',
                               {'src': e.wav, 'src_at': src_at, 'gain': g}))
        elif tilt > 3.0:
            out.append(Finding('damage', r['unit'], r['file'], 'warn', 'its tone is %.1f dB off the recording\'s '
                               '(EQ / processing)' % tilt, 'restore', {'src': e.wav, 'src_at': src_at, 'gain': g}))
    log('  compared %d units with their original recordings' % checked)


def _check_db(ctx, db_path, out, log):
    from . import dbtool_build
    have = db_units(db_path)
    exp_art, exp_stat = dbtool_build.expected_units(ctx.seg)
    files_of = defaultdict(list)
    for r in ctx.rows:
        files_of[tuple(_std(p) for p in r['unit'].split())].append(r['file'])
    for u in sorted(exp_art):
        key = ('art',) + tuple(_std(p) for p in u)
        if key not in have:
            out.append(Finding('missing', ' '.join(key[1:]), ','.join(files_of.get(key[1:], [])[:3]), 'bad',
                               'not in the built DB', 'rebuild'))
    for p in sorted(exp_stat):
        if ('stat', _std(p)) not in have:
            out.append(Finding('missing', _std(p), ','.join(files_of.get((_std(p),), [])[:3]), 'bad',
                               'held note missing from the built DB', 'rebuild'))
    try:
        bad = dbtool_build.octave_errors(db_path, ctx.seg)
    except (OSError, KeyError, ValueError) as ex:
        log('  (pitch check skipped: %s)' % ex)
        bad = {}
    octs = set()
    for k, (ratio, files) in sorted(bad.items()):
        unit = ' '.join(k[1:])
        octs.add(unit)
        for f, f0 in files:
            out.append(Finding('octave', unit, f, 'bad', 'analysed at %.1fx its real pitch' % ratio, 'boost',
                               {'f0': f0, 'ratio': round(ratio, 2)}))
    # frame by frame: units made only of held sounds should have a steady pitch inside the DB
    fixed = dbtool_build.corrected_f0(ctx.rows)
    f0_of = {r['file']: fixed[r['file'] + '|' + r['unit']] for r in ctx.rows}
    _check_frames(ctx, have, octs, f0_of, out, log)
    jumpy_done = {(f.unit, f.file) for f in out if f.kind == 'pitch-jumps'}
    for key, path in have.items():
        phs = key[1:]
        if not all(_base(p) in P.SUSTAINED or _base(p) in P.NASAL for p in phs):
            continue
        unit = ' '.join(phs)
        if unit in octs:
            continue
        f1 = frame_pitches(path)
        if len(f1) < 12:
            continue
        med = np.median(f1)
        jumpy = float(np.mean((f1 > 1.45 * med) | (f1 < 0.69 * med)))
        if jumpy > 0.25:
            for f in files_of.get(tuple(phs), [])[:2]:
                if f0_of.get(f, 0) > 0 and (unit, f) not in jumpy_done:
                    out.append(Finding('pitch-jumps', unit, f, 'warn', '%d%% of its frames jump an octave or more'
                                       % round(100 * jumpy), 'boost', {'f0': f0_of[f], 'jumpy': round(jumpy, 2)}))


# ------------------------------------------------------------------ the DBTool's frames
GUARD = 0.03          # s kept clear of a phoneme boundary: the sound moves there on purpose
EDGE = 0.012          # ... and by octave-slip counting: the first frames past a consonant are a guess
SLIP_ST = 9.0         # a frame this far off its vowel's pitch is the analysis slipping (octave), not singing
BLIP_ST = 1.2         # one frame to the next inside a held vowel; clean banks stay under ~0.7
BLIP_DB = 4.5
SLIP_FLOOR_DB = 12.0  # octave slips only count this close to the vowel's own level
JOIN_DB = 6.0         # transition edge vs its held vowel; clean banks stay within ~3
JOIN_ST = 2.0


def _marks(seg, name, unit, cache):
    """The ArtSeg of unit in converted file name (the .as<N> whose phonemes are the unit's), or None."""
    if name not in cache:
        lst = []
        for path in sorted(glob.glob(glob.escape(os.path.join(seg, name)) + '.as*')):
            try:
                lst.append((dbtool_io.read_as(path), path))
            except Exception:                           # noqa: BLE001 - validate reports broken files
                pass
        cache[name] = lst
    want = [_std(p) for p in unit.split()]
    for a, path in cache[name]:
        if [_std(p) for p in a.phns] == want or (len(want) == 1 and [_std(p) for p in a.phns[:1]] == want):
            return a, path
    return None


def _held_parts(phs, b):
    """For each held phoneme of a unit with marks b: (index, phoneme, side, steady span, whole span,
    join span). side: 'S' a stationary, 'L' the vowel a transition leaves, 'R' the vowel it arrives at."""
    held = lambda p: _base(p) in P.SUSTAINED
    if len(phs) == 1 and len(b) == 2:
        return [(0, phs[0], 'S', (b[0] + GUARD, b[1] - GUARD), (b[0], b[1]), None)]
    if len(phs) != 2 or len(b) != 3:
        return []
    b0, al, b1 = b
    out = []
    if held(phs[0]):           # going into silence the vowel may fade on purpose: keep clear of that too
        end = al - GUARD - (0.04 if phs[1] in P.SIL else 0.0)
        out.append((0, phs[0], 'L', (b0 + 0.01, end), (b0, al - EDGE), (b0, b0 + 0.03)))
    if held(phs[1]):
        out.append((1, phs[1], 'R', (al + GUARD, b1 - 0.01), (al + EDGE, b1), (b1 - 0.03, b1)))
    return out


def _new_mark(tk, side, b, target_db, seg_lo):
    """Where to move a transition's mark so its vowel edge is at full level: the closest point (begin mark:
    earlier, end mark: earlier) whose next / previous 30 ms all sit within 3 dB of target_db. None if
    there is no such point."""
    lev = np.where(np.isfinite(tk.level), tk.level, -200.0)
    n = max(3, int(round(0.03 / dbframes.HOP)))
    if side == 'L':
        cand = [i for i in range(len(tk.t)) if seg_lo + 0.005 <= tk.t[i] < b[0] - dbframes.HOP]
        for i in reversed(cand):
            if i + n <= len(lev) and np.all(lev[i:i + n] >= target_db - 3):
                return round(float(tk.t[i]), 6)
    else:
        cand = [i for i in range(len(tk.t)) if b[1] + 0.05 <= tk.t[i] < b[2] - dbframes.HOP]
        for i in reversed(cand):
            if i - n + 1 >= 0 and np.all(lev[i - n + 1:i + 1] >= target_db - 3):
                return round(float(tk.t[i]), 6)
    return None


def _inside(tk, st, whole, unit, name, q, made, slips_ok, f0_of, out):
    """Octave slips, lost voice and hiccups inside one held vowel of one take (st: its steady frames)."""
    v = tk.voiced()[st]
    med_f0 = float(np.median(tk.f0[st][v])) if v.sum() >= 3 else 0.0
    ref_db = float(np.median(tk.level[st][v])) if v.sum() >= 3 else 0.0
    w0, w1 = whole
    # octave slips anywhere in the vowel (its attack included): the DBTool lost the pitch there. Frames
    # far under the vowel (a consonant's release, the vowel fading in) are guesses that nobody hears.
    if med_f0 and slips_ok:
        wh = tk.span(w0, w1)
        wv = wh[tk.voiced()[wh] & (tk.level[wh] > ref_db - SLIP_FLOOR_DB)]
        slips = int(np.sum(np.abs(12 * np.log2(tk.f0[wv] / med_f0)) > SLIP_ST))
        if slips >= 2 and f0_of.get(name, 0) > 0:
            out.append(Finding('pitch-jumps', unit, name, 'bad' if slips >= 4 else 'warn',
                               '%d frames of its "%s" read an octave off' % (slips, q), 'boost',
                               {'f0': f0_of[name], 'frames': slips}))
    # lost voice: unvoiced frames in the middle of a held vowel
    unv = int(np.sum(~v))
    if unv >= 3 and unv >= 0.25 * len(v):
        out.append(Finding('dropout', unit, name, 'bad', 'no voice in %d%% of its "%s" (%.0f ms)' % (
            round(100 * unv / len(v)), q, 1000 * unv * dbframes.HOP),
            'boost' if f0_of.get(name, 0) > 0 else '', {'f0': f0_of.get(name, 0), 'frames': unv}))
        return
    # hiccups: frame-to-frame steps where the vowel should simply carry on
    f, lv = tk.f0[st], tk.level[st]
    both = v[1:] & v[:-1]
    with np.errstate(invalid='ignore'):
        dst = np.abs(np.diff(12 * np.log2(np.where(f > 0, f, 1.0))))
        ddb = np.nan_to_num(np.abs(np.diff(lv)), nan=0.0, posinf=0.0)
    dst[~both | (dst >= SLIP_ST)] = 0.0             # octave slips are counted above
    full = lv > ref_db - 6                          # a vowel still swelling in or fading out may change level
    ddb[~both | ~full[1:] | ~full[:-1]] = 0.0
    p_step = float(dst.max()) if len(dst) else 0.0
    l_step = float(ddb.max()) if len(ddb) else 0.0
    if p_step >= BLIP_ST or l_step >= BLIP_DB:
        i = int(np.argmax(dst)) if p_step >= BLIP_ST else int(np.argmax(ddb))
        t_at = float(tk.t[st][i + 1])
        what = []
        if p_step >= BLIP_ST:
            what.append('the pitch steps %.1f semitones' % p_step)
        if l_step >= BLIP_DB:
            what.append('the level steps %.0f dB' % l_step)
        bad = p_step >= 2 * BLIP_ST or l_step >= 6
        joined = made.startswith('splice')
        out.append(Finding('blip', unit, name, 'bad' if bad else 'warn', '%s at %.3f s in its "%s"%s' % (
            ' and '.join(what), t_at, q, ' (where two recordings were joined: convert again with this '
            'Henkan)' if joined else ''), 'avoid' if bad and not made else '',
            {'at': round(t_at, 3), 'st': round(p_step, 2), 'db': round(l_step, 1)}))


def _even(tk, whole, level_db):
    """Is the whole vowel about as loud as its edge (so a gain moves both), not fading or swelling?"""
    wx = tk.span(*whole)
    wx = wx[tk.voiced()[wx]]
    return len(wx) >= 3 and abs(float(np.median(tk.level[wx])) - level_db) < 3


def _check_frames(ctx, have, octs, f0_of, out, log):
    """What the DBTool analysed inside every held vowel, frame by frame: octave slips, lost voice and
    hiccups, and whether each transition's vowel edge matches the held vowel VOCALOID joins it to."""
    derived = {r['file']: r.get('derived', '') for r in ctx.rows}
    files = defaultdict(list)                  # (phonemes) -> [(file, ArtSeg)]
    as_path = {}
    cache = {}
    for r in ctx.rows:
        m = _marks(ctx.seg, r['file'], r['unit'], cache)
        if m:
            key = tuple(_std(p) for p in r['unit'].split())
            files[key].append((r['file'], m[0]))
            as_path[(r['file'], key)] = m[1]
    held = defaultdict(list)                   # vowel -> [(env, level, f0)] one per take (pitch)
    read = 0
    for key, path in have.items():
        if key[0] == 'stat':
            for tk in dbframes.read_unit(path):
                prof = dbframes.held_profile([tk])
                if prof:
                    held[key[1]].append(prof)
    seen = set()
    for key, path in sorted(have.items()):
        phs = key[1:]
        unit = ' '.join(phs)
        takes = dbframes.read_unit(path)
        read += 1
        for tk, name, a in dbframes.match_take(takes, files.get(phs, [])):
            if (unit, name) in seen:
                continue
            seen.add((unit, name))
            b = a.boundaries
            segs = _seg_list(_segments(ctx.seg, name))
            made = derived.get(name, '')
            for _i, q, side, (s0, s1), (w0, w1), join in _held_parts(phs, b):
                where = '[%s] %s' % (unit, {'S': 'held', 'L': 'start', 'R': 'end'}[side])
                st = tk.span(s0, s1)
                if len(st) >= 4:
                    _inside(tk, st, (w0, w1), unit, name, q, made, unit not in octs, f0_of, out)
                elif len(tk.span(w0, w1)) < 3:
                    continue
                # the join: VOCALOID crossfades this edge with the held vowel's frames
                if join is None or not held.get(q):
                    continue
                jx = tk.span(*join)
                jx = jx[tk.voiced()[jx]]
                if len(jx) < 3:
                    continue
                e_f0 = float(np.median(tk.f0[jx]))
                _env, h_lev, h_f0 = min(held[q], key=lambda h: abs(np.log2(h[2] / e_f0)))
                d_db = float(np.median(tk.level[jx]) - h_lev)
                d_st = float(12 * np.log2(e_f0 / h_f0))
                if abs(d_db) >= JOIN_DB:
                    mark = 0 if side == 'L' else 2
                    t_new = None
                    if d_db < 0:          # the vowel has faded (or not yet swelled) at the mark: move the mark
                        seg_lo = next((s for p, s, e in segs if s <= b[0] < e), 0.0) if segs else 0.0
                        t_new = _new_mark(tk, side, b, h_lev, seg_lo)
                    if t_new is not None:
                        fix, data = 'remark', {'as': os.path.basename(as_path[(name, phs)]), 'mark': mark,
                                               'from': b[mark], 'to': t_new}
                        how = '; its %s mark moves from %.3f to %.3f s' % (('begin', '', 'end')[mark], b[mark], t_new)
                    elif _even(tk, (w0, w1), d_db + h_lev) and all(_base(p) not in P.SUSTAINED for p in phs if p != q):
                        fix, data, how = 'gain', {'gain_db': round(float(np.clip(-d_db, -9, 9)), 1)}, ''
                    else:
                        fix, data, how = '', {}, ''
                    out.append(Finding('join', unit, name, 'bad' if abs(d_db) >= 10 else 'warn',
                                       '%s is %.0f dB %s than the held "%s" it joins%s' % (
                                           where, abs(d_db), 'quieter' if d_db < 0 else 'louder', q, how),
                                       fix, dict(data, db=round(d_db, 1))))
                elif JOIN_ST <= abs(d_st) < SLIP_ST:
                    out.append(Finding('join', unit, name, 'warn', '%s is %.1f semitones %s than the held "%s" '
                                       'it joins' % (where, abs(d_st), 'higher' if d_st > 0 else 'lower', q),
                                       'avoid' if not made else '', {'st': round(d_st, 2)}))
    log('  read the analysis of %d DB units' % read)


def diagnose(seg, db_path=None, log=print, compare_source=True):
    """Every finding for a converted folder (and its built DB, if given), worst first."""
    rows = read_manifest(seg)
    ctx = _Ctx(seg, rows)
    out = []
    if db_path:
        if os.path.exists(os.path.abspath(db_path) + '.tree'):
            log('reading the built DB: %s' % db_path)
            _check_db(ctx, db_path, out, log)
        else:
            log('no built DB at %s (build first for the DB checks)' % db_path)
    log('listening to %d units' % len(rows))
    levels, shapes = _check_audio(ctx, out, log)
    _check_levels(levels, out)
    _check_mixups(shapes, out)
    if compare_source:
        _check_damage(ctx, out, log)
    out.sort(key=lambda f: (ORDER.index(f.kind), f.severity != 'bad', f.unit, f.file))
    return out


# ------------------------------------------------------------------ report
def summary(findings):
    c = defaultdict(int)
    for f in findings:
        c[f.kind] += 1
    return {k: c[k] for k in ORDER if c[k]}


def report_text(findings, seg, db_path=None):
    lines = ['Henkan Fixer Upper report', '', 'converted folder: %s' % seg]
    if db_path:
        lines.append('built DB: %s' % db_path)
    lines.append('')
    if not findings:
        lines.append('Nothing to fix. This voice is in good shape.')
        return '\n'.join(lines) + '\n'
    fixable = sum(1 for f in findings if f.fix)
    lines.append('%d finding(s), %d fixable automatically.' % (len(findings), fixable))
    by = defaultdict(list)
    for f in findings:
        by[f.kind].append(f)
    for k in ORDER:
        if k not in by:
            continue
        title, words = KINDS[k]
        lines += ['', '%s (%d): %s' % (title, len(by[k]), words)]
        for f in by[k][:60]:
            lines.append('  %s [%s] %s%s' % ('!!' if f.severity == 'bad' else '- ', f.unit,
                                             ('%s: ' % f.file) if f.file else '', f.what))
        if len(by[k]) > 60:
            lines.append('  ... and %d more' % (len(by[k]) - 60))
    return '\n'.join(lines) + '\n'


def save_report(findings, seg, db_path=None):
    with open(os.path.join(seg, REPORT_JSON), 'w', encoding='utf-8') as f:
        json.dump({'seg': seg, 'db': db_path, 'summary': summary(findings),
                   'findings': [asdict(x) for x in findings]}, f, indent=1, ensure_ascii=False)
    with open(os.path.join(seg, REPORT_TXT), 'w', encoding='utf-8') as f:
        f.write(report_text(findings, seg, db_path))


def load_report(seg):
    with open(os.path.join(seg, REPORT_JSON), encoding='utf-8') as f:
        d = json.load(f)
    return [Finding(**x) for x in d['findings']], d


# ------------------------------------------------------------------ fixing
def _backup(seg, name, ext='.wav'):
    bdir = os.path.join(seg, BACKUP)
    os.makedirs(bdir, exist_ok=True)
    dst = os.path.join(bdir, name + ext)
    if not os.path.exists(dst):
        shutil.copy2(os.path.join(seg, name + ext), dst)


def _remark(seg, name, d):
    """Move one mark of a transition (its .as<N> file): the begin or end mark, to d['to'] seconds."""
    path = os.path.join(seg, d['as'])
    a = dbtool_io.read_as(path)
    if abs(a.boundaries[d['mark']] - d['from']) > 1e-4:
        return False                                    # converted again since the check: leave it
    root, ext = os.path.splitext(d['as'])
    _backup(seg, root, ext)
    a.boundaries[d['mark']] = float(d['to'])
    dbtool_io.write_as(path, a)
    return True


def _declip(x, runs):
    """Rebuild each flattened peak as a smooth arch through its neighbours, then bring the peak under full
    scale. The original shape is lost, but a rounded peak sounds far less harsh than a flat one."""
    y = x.astype(np.float64).copy()
    for a, b in runs:
        a0, b0 = max(a - 3, 0), min(b + 3, len(y) - 1)
        n = b0 - a0
        if n < 2:
            continue
        t = np.linspace(0, 1, n + 1)
        base = y[a0] + (y[b0] - y[a0]) * t
        sign = np.sign(np.mean(y[a:b])) or 1.0
        bulge = 0.25 * (np.abs(y[a:b]).max()) * np.sin(np.pi * t)
        y[a0:b0 + 1] = base + sign * bulge
    peak = np.abs(y).max()
    if peak > 0.89:
        y *= 0.89 / peak
    return y.astype(np.float32)


def _declick(x, at, sr=SR):
    """A sound that snaps on out of digital silence gets a 1.5 ms fade-in (short enough to keep a plosive's
    attack crisp, long enough to take the digital step out); any other jump is bridged over 1.6 ms."""
    y = x.copy()
    w = int(0.0008 * sr)
    k = int(0.002 * sr)
    for c in at:
        before = float(np.abs(y[max(c - k, 0):c - 1]).mean()) if c > 2 else 0.0
        after = float(np.abs(y[c:c + k]).mean()) if c + k < len(y) else 0.0
        if after > 0 and before < 0.1 * after:
            n = min(int(0.0015 * sr), len(y) - c)
            y[c - 1:c - 1 + n] *= (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))).astype(y.dtype)
            continue
        a, b = max(c - w, 1), min(c + w, len(y) - 2)
        y[a:b] = np.linspace(y[a - 1], y[b + 1], b - a + 2)[1:-1]
    return y


def _dc(x, sr=SR):
    """One-pole high-pass at ~20 Hz, run forwards and backwards (no phase shift)."""
    a = np.exp(-2 * np.pi * 20 / sr)

    def hp(s):
        out = np.empty_like(s, dtype=np.float64)
        prev_x = prev_y = 0.0
        for i, v in enumerate(s):
            prev_y = a * (prev_y + v - prev_x)
            prev_x = v
            out[i] = prev_y
        return out
    y = x.astype(np.float64) - np.mean(x)
    if len(y) < 400000:
        y = hp(hp(y)[::-1])[::-1]
    return y.astype(np.float32)


def _denoise(x, segs, sr=SR):
    """Pull the silent stretches down (up to 18 dB), with 10 ms ramps so nothing clicks."""
    y = x.copy()
    body = [y[int(a * sr):int(b * sr)] for p, a, b in segs if p not in P.SIL]
    vdb = _db(np.concatenate(body)) if body else -20.0
    ramp = int(0.01 * sr)
    for p, a, b in segs:
        if p not in P.SIL:
            continue
        i, j = int(a * sr), int(b * sr)
        if j - i < 3 * ramp:
            continue
        cur = _db(y[i:j])
        g = 10 ** (-min(18.0, max(0.0, cur - (vdb - 45))) / 20)
        if g >= 0.99:
            continue
        env = np.full(j - i, g)
        if i > 0:
            env[:ramp] = np.linspace(1, g, ramp)
        if j < len(y):
            env[-ramp:] = np.linspace(g, 1, ramp)
        y[i:j] *= env.astype(np.float32)
    return y


def soft_limit(x, knee=0.8):
    """Peaks above knee bend smoothly toward 1.0 instead of being cut flat; the rest is untouched."""
    y = x.astype(np.float64)
    a = np.abs(y)
    hot = a > knee
    y[hot] = np.sign(y[hot]) * (knee + (1 - knee) * np.tanh((a[hot] - knee) / (1 - knee)))
    return y.astype(np.float32)


def _restore(x, d, sr=SR):
    """Put the original recording back under this unit (same place, same length, same level), keeping the
    unit's own 10 ms fades at its ends."""
    s, ssr = audio.read_wav(d['src'])
    if ssr != sr:
        s = audio.resample(s, ssr, sr)
    a = int(round(d['src_at'] * sr))
    ref = soft_limit(audio.cut(s, a, a + len(x)) * float(d.get('gain', 1.0)))
    f = min(int(0.01 * sr), len(x) // 4)
    if f > 1:
        ramp = np.linspace(0, 1, f)
        ref[:f] = x[:f] * (1 - ramp) + ref[:f] * ramp
        ref[-f:] = ref[-f:] * (1 - ramp) + x[-f:] * ramp
    return ref.astype(np.float32)


def apply_fixes(seg, findings, log=print):
    """Fix every finding that can be fixed in the converted folder itself. Returns
    {'files': n changed, 'avoid': [units to rebuild from other recordings], 'rebuild': bool}."""
    per_file = defaultdict(list)
    avoid, rebuild = set(), False
    marks = 0
    for f in findings:
        if f.fix == 'remark':
            try:
                if _remark(seg, f.file, f.data):
                    marks += 1
                    log('  moved a mark of %s [%s]: %.3f -> %.3f s' % (f.file, f.unit, f.data['from'], f.data['to']))
            except (OSError, ValueError, KeyError, IndexError, AssertionError) as ex:
                log('  could not move the mark of %s [%s]: %s' % (f.file, f.unit, ex))
        elif f.fix == 'avoid':
            avoid.add(f.unit)
        elif f.fix == 'rebuild':
            rebuild = True
        elif f.fix and f.file:
            per_file[f.file].append(f)
    order = ['restore', 'declip', 'dc', 'declick', 'denoise', 'gain', 'boost']
    changed = 0
    for name, fs in sorted(per_file.items()):
        path = os.path.join(seg, name + '.wav')
        try:
            x, sr = audio.read_wav(path)
        except (OSError, ValueError):
            continue
        if sr != SR:
            continue
        _backup(seg, name)
        segs = _seg_list(_segments(seg, name))
        done = []
        for fix in order:
            for f in [f for f in fs if f.fix == fix]:
                if fix == 'restore':
                    try:
                        x = _restore(x, f.data)
                    except (OSError, ValueError, KeyError):
                        continue
                elif fix == 'declip':
                    x = _declip(x, clipped_runs(x))
                elif fix == 'dc':
                    x = _dc(x)
                elif fix == 'declick':
                    x = _declick(x, f.data.get('at', []))
                elif fix == 'denoise':
                    x = _denoise(x, segs)
                elif fix == 'gain':
                    x = x * 10 ** (f.data.get('gain_db', 0) / 20)
                elif fix == 'boost':
                    x = audio.boost_fundamental(x, SR, f.data['f0'])
                done.append(fix)
                break                                   # one of each kind per file
        peak = float(np.abs(x).max()) if len(x) else 0.0
        if peak > 0.99:
            x = x * (0.97 / peak)
        audio.write_wav(path, x, SR)
        changed += 1
        log('  fixed %s [%s]: %s' % (name, fs[0].unit, ', '.join(done)))
    return {'files': changed + marks, 'avoid': sorted(avoid), 'rebuild': rebuild}


def restore_backup(seg, log=print):
    """Undo: put every backed-up original back."""
    bdir = os.path.join(seg, BACKUP)
    if not os.path.isdir(bdir):
        return 0
    n = 0
    for fn in os.listdir(bdir):
        shutil.copy2(os.path.join(bdir, fn), os.path.join(seg, fn))
        n += 1
    shutil.rmtree(bdir, ignore_errors=True)
    log('restored %d original file(s)' % n)
    return n
