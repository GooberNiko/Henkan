"""What the DBTool's analysis says about every unit of a built singer DB.

Each unit file (voice/articulation/<p1>/<p2>, voice/stationary/normal/<p>/<n>) holds one ARTp / STAp block
per recording that made it in. A block stores the whole converted .wav (SND) and, after its EpR chunk, the
DBTool's frame analysis of it: one FRM2 frame every 256 samples (5.8 ms at 44.1 kHz):

    +0   'FRM2'
    +4   u32 frame size in bytes
    +12  f64 time (s) since the start of the frame's region
    +28  u32 n partials (frames with no voice hold a value outside 1..3999)
    +32  f32[n] partial frequencies (Hz), then f32[n] partial levels (dB), then f32[n] phases

The frames come in regions back to back (an articulation: recording start .. note align mark, note align
.. end mark, end mark .. end of the recording; a region's clock starts at 0 again), so a frame's time in
the recording is the region's start plus its own time. The block's duration (f64 at +16) is end mark minus
begin mark, which ties a block to the converted file it was built from.
"""
import re
import struct
from dataclasses import dataclass

import numpy as np

HOP = 256 / 44100.0
GRID = np.geomspace(150, 6000, 40)       # where frame spectra are compared (Hz)


@dataclass
class Take:
    """One recording of a unit as the DBTool analysed it. Arrays run over frames; unvoiced frames have
    f0 0, level -inf and a NaN envelope row."""
    tag: str                 # 'ARTp' | 'STAp'
    duration: float          # end mark - begin mark (s)
    t: np.ndarray            # frame times in the recording (s)
    f0: np.ndarray           # Hz
    level: np.ndarray        # dB, partials below 8 kHz
    env: np.ndarray          # frames x len(GRID), dB

    def voiced(self):
        return self.f0 > 0

    def span(self, t0, t1):
        """Frame indices with t0 <= t <= t1."""
        return np.nonzero((self.t >= t0 - 1e-6) & (self.t <= t1 + 1e-6))[0]


def _frame(b, i):
    t = struct.unpack_from('<d', b, i + 12)[0]
    n = struct.unpack_from('<I', b, i + 28)[0]
    if not 0 < n < 4000 or i + 32 + 12 * n > len(b):
        return t, 0.0, -np.inf, None
    f = np.frombuffer(b, '<f4', n, i + 32).astype(float)
    a = np.frombuffer(b, '<f4', n, i + 32 + 4 * n).astype(float)
    ok = (f > 40) & (f < 16000) & (a > -126) & (a < 120)
    if ok.sum() < 4 or not 40 < f[0] < 2000:
        return t, 0.0, -np.inf, None
    low = ok & (f < 8000)
    lev = 10 * np.log10(np.sum(10 ** (a[low] / 10)) + 1e-12)
    env = np.interp(np.log(GRID), np.log(f[ok]), a[ok])
    return t, float(f[0]), float(lev), env


def read_unit(path):
    """[Take] of one DB unit file."""
    try:
        with open(path, 'rb') as fh:
            b = fh.read()
    except OSError:
        return []
    heads = [(m.start(), m.group().decode()) for m in re.finditer(b'ARTp|STAp', b)]
    takes = []
    for j, (h, tag) in enumerate(heads):
        end = heads[j + 1][0] if j + 1 < len(heads) else len(b)
        if h + 24 > len(b):
            continue
        dur = struct.unpack_from('<d', b, h + 16)[0]
        ts, f0, lev, env = [], [], [], []
        base, prev, last = 0.0, None, None
        for m in re.finditer(b'FRM2', b[h:end]):
            i = h + m.start()
            if i + 32 > len(b):
                continue
            t, f, lv, e = _frame(b, i)
            if prev is not None and t < prev - 1e-6:      # a new region: its clock starts again
                base = last + HOP
            prev, last = t, base + t
            ts.append(base + t)
            f0.append(f)
            lev.append(lv)
            env.append(e if e is not None else np.full(len(GRID), np.nan))
        if ts:
            takes.append(Take(tag, float(dur), np.array(ts), np.array(f0), np.array(lev), np.array(env)))
    return takes


def match_take(takes, files):
    """Pair takes with converted files: files is [(file, ArtSeg)]. A take belongs to the file whose
    begin-to-end mark length is closest to its duration (within 3 frames or 7 %; the DBTool trims a few
    frames off long stationaries). Returns [(take, file, ArtSeg)]."""
    out, used = [], set()
    for tk in takes:
        best = None
        for k, (name, a) in enumerate(files):
            if k in used:
                continue
            d = abs((a.boundaries[-1] - a.boundaries[0]) - tk.duration)
            if d < max(3 * HOP, 0.07 * tk.duration) and (best is None or d < best[0]):
                best = (d, k)
        if best is not None:
            used.add(best[1])
            out.append((tk, files[best[1]][0], files[best[1]][1]))
    return out


def held_profile(takes):
    """A stationary's usual sound: (median envelope, median level dB, median f0 Hz) over its voiced frames,
    or None."""
    env, lev, f0 = [], [], []
    for tk in takes:
        v = tk.voiced() & ~np.isnan(tk.env).any(axis=1)
        env.extend(tk.env[v])
        lev.extend(tk.level[v])
        f0.extend(tk.f0[v])
    if len(f0) < 5:
        return None
    return np.median(np.array(env), axis=0), float(np.median(lev)), float(np.median(f0))


def shape_distance(e1, e2):
    """RMS dB difference of two envelopes once their overall levels are lined up."""
    d = (e1 - np.nanmean(e1)) - (e2 - np.nanmean(e2))
    return float(np.sqrt(np.nanmean(d ** 2)))
