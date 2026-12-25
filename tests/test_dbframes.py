"""Reading the DBTool's frame analysis out of a built DB, and the Fixer Upper checks built on it: a fake DB
whose unit files hold ARTp / STAp blocks with FRM2 frames laid out as the DBTool writes them."""
import csv
import os
import shutil
import struct
import tempfile
import unittest

import numpy as np

from u2v import audio, dbframes, dbtool_io, fixer

SR = 44100
HOP = dbframes.HOP


def frame(t, f0, level_db=-14.0, voiced=True):
    """One FRM2 frame: harmonics of f0 whose power adds up to level_db below 8 kHz."""
    if not voiced:
        return b'FRM2' + struct.pack('<IIdIII', 40, 1, t, 0, 32, 0xFF7FFFFF) + b'\0' * 4
    k = np.arange(1, 41)
    f = (f0 * k).astype('<f4')
    shape = -6.0 * np.log2(k)                                  # a falling spectrum
    low = f < 8000
    shape += level_db - 10 * np.log10(np.sum(10 ** (shape[low] / 10)))
    body = f.tobytes() + shape.astype('<f4').tobytes() + np.zeros(len(k), '<f4').tobytes()
    return b'FRM2' + struct.pack('<IIdIII', 32 + len(body), 1, t, 0, 32, len(k)) + body


def block(tag, duration, regions):
    """An ARTp / STAp header, then its regions of frames: [[(f0, level, voiced)], ...], each region's
    clock starting at 0."""
    out = tag + struct.pack('<IIId', 0, 0, 1, duration) + b'EpR\0' * 4
    for reg in regions:
        for i, (f0, lv, vo) in enumerate(reg):
            out += frame(i * HOP, f0, lv, vo)
    return out


class FakeVoice:
    """A converted folder (manifest, .as0, .seg) and a built DB with stationary a and two [k a]s."""

    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.seg = os.path.join(self.dir, 'seg')
        self.db = os.path.join(self.dir, 'DB')
        os.makedirs(self.seg)
        self.rows = []

    def unit(self, name, unit, kind, b, regions, f0=200.0):
        phs = unit.split()
        dbtool_io.write_as(os.path.join(self.seg, name + '.as0'), dbtool_io.ArtSeg(
            phs, 0, int(b[-1] * SR) + 4410, list(b), [False, True] if len(phs) == 2 else [True]))
        n = int((b[-1] + 0.1) * SR)
        audio.write_wav(os.path.join(self.seg, name + '.wav'), np.zeros(n, np.float32), SR)
        segs = [(phs[0], 0.0, b[1] if len(phs) == 2 else b[-1] + 0.1)]
        if len(phs) == 2:
            segs.append((phs[1], b[1], b[-1] + 0.1))
        dbtool_io.write_seg(os.path.join(self.seg, name + '.seg'), segs)
        self.rows.append([name, kind, unit, 'main', '', '', '%.1f' % f0, 'yes', ''])
        if kind == 'stationary':
            path = os.path.join(self.db, 'voice', 'stationary', 'normal', phs[0], '0')
            data = block(b'STAp', b[-1] - b[0], regions)
        else:
            path = os.path.join(self.db, 'voice', 'articulation', *phs)
            data = block(b'ARTp', b[-1] - b[0], regions)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'ab') as fh:
            fh.write(b'ARTu' * (kind != 'stationary') + data)

    def done(self):
        with open(os.path.join(self.seg, 'manifest.csv'), 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['file', 'kind', 'unit', 'group', 'utau_alias', 'utau_wav', 'f0_hz', 'boundary_detected',
                        'derived'])
            w.writerows(self.rows)
        open(self.db + '.tree', 'w').close()

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def steady(n, f0=200.0, lv=-14.0):
    return [(f0, lv, True)] * n


def ka(cons=10, vowel=40, tail=20, f0=200.0, edit=None):
    """[k a] regions: consonant (unvoiced), vowel up to the end mark, then the rest; marks at 0, cons, end."""
    v = steady(vowel, f0)
    if edit:
        edit(v)
    regions = [[(0, 0, False)] * cons, v, steady(tail, f0)]
    b = (0.0, cons * HOP, (cons + vowel) * HOP)
    return b, regions


class TestReader(unittest.TestCase):
    def test_regions_become_one_clock(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'u')
            with open(p, 'wb') as fh:
                fh.write(b'ARTu' + block(b'ARTp', 0.2, [steady(5, 100.0), steady(3, 200.0, -20.0)]))
            tk, = dbframes.read_unit(p)
            self.assertEqual(tk.tag, 'ARTp')
            self.assertAlmostEqual(tk.duration, 0.2)
            self.assertTrue(np.allclose(np.diff(tk.t), HOP))           # no restart at the second region
            self.assertTrue(np.allclose(tk.f0, [100] * 5 + [200] * 3))
            self.assertAlmostEqual(tk.level[-1], -20.0, places=3)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_unvoiced_frames(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'u')
            with open(p, 'wb') as fh:
                fh.write(block(b'STAp', 0.1, [[(0, 0, False), (150.0, -14, True)]]))
            tk, = dbframes.read_unit(p)
            self.assertEqual(list(tk.voiced()), [False, True])
            self.assertTrue(np.isnan(tk.env[0]).all())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_takes_pair_with_files_by_length(self):
        tk = dbframes.Take('ARTp', 0.30, *[np.zeros(1)] * 4)
        tk2 = dbframes.Take('ARTp', 0.20, *[np.zeros(1)] * 4)
        a = dbtool_io.ArtSeg(['k', 'a'], 0, 1, [0.0, 0.05, 0.2], [False, True])
        b = dbtool_io.ArtSeg(['k', 'a'], 0, 1, [0.01, 0.06, 0.31], [False, True])
        got = dbframes.match_take([tk, tk2], [('f1', a), ('f2', b)])
        self.assertEqual([(t.duration, f) for t, f, _ in got], [(0.30, 'f2'), (0.20, 'f1')])


class TestChecks(unittest.TestCase):
    def check(self, edit=None, cons=10):
        v = FakeVoice()
        b, regs = ka(cons=cons, edit=edit)
        v.unit('g00_00001', 'k a', 'art', b, regs)
        v.unit('g00_00002', 'a', 'stationary', (0.02, 0.02 + 60 * HOP), [steady(70)])
        v.done()
        return v, fixer.diagnose(v.seg, v.db, log=lambda s: None, compare_source=False)

    def kinds(self, fs):
        return sorted({f.kind for f in fs if f.kind in fixer.DB_KINDS})

    def test_clean_voice_has_nothing(self):
        v, fs = self.check()
        try:
            self.assertEqual(self.kinds(fs), [])
        finally:
            v.close()

    def test_octave_slips(self):
        def slip(x):
            for i in (12, 13, 20):
                x[i] = (400.0, -14, True)
        v, fs = self.check(slip)
        try:
            f, = [f for f in fs if f.kind == 'pitch-jumps']
            self.assertEqual((f.unit, f.fix, f.data['frames']), ('k a', 'boost', 3))
        finally:
            v.close()

    def test_lost_voice(self):
        def hole(x):
            for i in range(15, 30):
                x[i] = (0, 0, False)
        v, fs = self.check(hole)
        try:
            self.assertEqual(self.kinds(fs), ['dropout'])
        finally:
            v.close()

    def test_hiccup(self):
        def step(x):
            for i in range(25, 40):
                x[i] = (200.0 * 2 ** (2.5 / 12), -14, True)
        v, fs = self.check(step)
        try:
            f, = [f for f in fs if f.kind == 'blip']
            self.assertEqual(f.severity, 'bad')
            self.assertAlmostEqual(f.data['st'], 2.5, places=1)
            self.assertAlmostEqual(f.data['at'], (10 + 25) * HOP, places=3)
        finally:
            v.close()

    def test_faded_end_moves_the_mark_and_the_fix_holds(self):
        def fade(x):                       # full for 30 frames, then 12 dB down at the end mark
            for i in range(30, 40):
                x[i] = (200.0, -14 - 1.2 * (i - 29), True)
        v, fs = self.check(fade)
        try:
            f, = [f for f in fs if f.kind == 'join']
            self.assertEqual(f.fix, 'remark')
            self.assertEqual(f.data['mark'], 2)
            self.assertLess(f.data['to'], f.data['from'])
            self.assertGreaterEqual(f.data['to'], (10 + 28) * HOP - 1e-6)
            fixer.apply_fixes(v.seg, fs, log=lambda s: None)
            a = dbtool_io.read_as(os.path.join(v.seg, 'g00_00001.as0'))
            self.assertAlmostEqual(a.boundaries[2], f.data['to'])
            self.assertTrue(os.path.exists(os.path.join(v.seg, fixer.BACKUP, 'g00_00001.as0')))
            fixer.restore_backup(v.seg, log=lambda s: None)
            a = dbtool_io.read_as(os.path.join(v.seg, 'g00_00001.as0'))
            self.assertAlmostEqual(a.boundaries[2], f.data['from'], places=5)
        finally:
            v.close()

    def test_loud_transition_gets_gain(self):
        def loud(x):
            for i in range(len(x)):
                x[i] = (200.0, -4.0, True)
        v, fs = self.check(loud)
        try:
            f, = [f for f in fs if f.kind == 'join']
            self.assertEqual(f.fix, 'gain')
            self.assertAlmostEqual(f.data['gain_db'], -9.0)
        finally:
            v.close()


class TestGlide(unittest.TestCase):
    def test_starts_at_ratio_and_lands_on_its_own_pitch(self):
        t = np.arange(int(0.4 * SR)) / SR
        x = np.sin(2 * np.pi * 200 * t).astype(np.float32)
        y, shift = audio.glide_pitch(x, SR, 2 ** (2 / 12), 0.08)
        up = np.nonzero((y[:-1] < 0) & (y[1:] >= 0))[0]           # one per period
        first = SR / np.diff(up[:3]).mean()
        self.assertAlmostEqual(12 * np.log2(first / 200), 2.0, delta=0.25)
        ft = audio.Features(y, SR)
        self.assertAlmostEqual(audio.mean_f0(ft, 0.15, 0.3), 200, delta=2)
        self.assertGreater(shift, 0.003)
        self.assertEqual(audio.glide_pitch(x, SR, 1.0)[0] is x, True)


if __name__ == '__main__':
    unittest.main()


def test_limit_keeps_peaks_under_ceiling_without_flattening():
    from u2v import audio
    sr = 44100
    t = np.arange(sr // 2) / sr
    x = 1.4 * np.sin(2 * np.pi * 220 * t) * np.minimum(1, t * 8)
    y = audio.limit(x, sr)
    assert np.abs(y).max() <= 0.97 + 1e-9
    assert (np.abs(y) >= 0.999).sum() == 0
    quiet = audio.limit(0.5 * x, sr)
    assert np.array_equal(quiet, 0.5 * x)
    # the dip is smooth: no sample-to-sample gain jump bigger than a sine's own change
    g = y[1:] / np.where(np.abs(x[1:]) > 0.3, x[1:], np.nan)
    assert np.nanmax(np.abs(np.diff(g))) < 0.01
