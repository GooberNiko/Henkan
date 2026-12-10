"""Fixer Upper: each check finds what it should (and not more), and each fix removes what it found."""
import csv
import os
import shutil
import struct
import tempfile
import unittest

import numpy as np

from u2v import audio, dbtool_io, fixer

SR = 44100


def tone(f0, dur, amp=0.3, formants=(700, 1200)):
    t = np.arange(int(dur * SR)) / SR
    x = np.zeros_like(t)
    for h in range(1, 30):
        f = f0 * h
        if f > 8000:
            break
        g = sum(1.0 / (1 + ((f - fm) / 120.0) ** 2) for fm in formants) + 0.02
        x += g * np.sin(2 * np.pi * f * t)
    return (amp * x / np.abs(x).max()).astype(np.float32)


VOWEL_FORMANTS = {'a': (750, 1200), 'i': (300, 2300), 'M': (350, 1400), 'e': (480, 1900), 'o': (480, 850)}


class Bank:
    """A tiny converted folder: CV units [k V] for each vowel, several takes each."""

    def __init__(self, units):
        self.dir = tempfile.mkdtemp()
        rows = []
        for k, (unit, x, segs) in enumerate(units):
            name = 'g00_%05d' % (k + 1)
            audio.write_wav(os.path.join(self.dir, name + '.wav'), x, SR)
            dbtool_io.write_seg(os.path.join(self.dir, name + '.seg'), segs)
            rows.append([name, 'art', unit, 'main', '', '', '120.0', 'yes', ''])
        with open(os.path.join(self.dir, 'manifest.csv'), 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['file', 'kind', 'unit', 'group', 'utau_alias', 'utau_wav', 'f0_hz', 'boundary_detected',
                        'derived'])
            w.writerows(rows)

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def cv(v, x=None, f0=120.0):
    body = tone(f0, 0.4, formants=VOWEL_FORMANTS[v]) if x is None else x
    sil = np.zeros(int(0.1 * SR), np.float32)
    y = np.concatenate([sil, body])
    return ('k %s' % v, y, [('k', 0.0, 0.1), (v, 0.1, len(y) / SR)])


class TestChecks(unittest.TestCase):
    def test_clipped_runs(self):
        x = np.zeros(100, np.float32)
        x[10:20] = 1.0
        x[50] = -1.0                       # a single full-scale sample is not clipping
        self.assertEqual(fixer.clipped_runs(x), [(10, 20)])

    def test_click_found_and_fixed(self):
        x = tone(120, 0.5)
        x[int(0.25 * SR):] += 0.4          # a step in the middle of a vowel
        c = fixer.find_clicks(x, [(0.0, 0.5)])
        self.assertTrue(c and abs(c[0] - int(0.25 * SR)) < 5, c)
        self.assertFalse(fixer.find_clicks(fixer._declick(x, c), [(0.0, 0.5)]))

    def test_onset_snap_gets_a_fade(self):
        x = np.zeros(int(0.3 * SR), np.float32)
        x[int(0.1 * SR):] = tone(120, 0.2) + 0.25
        c = fixer.find_clicks(x, [(0.0, 0.3)])
        self.assertTrue(c)
        y = fixer._declick(x, c)
        i = int(0.1 * SR)
        self.assertLess(abs(y[i]), 0.05)
        self.assertFalse(fixer.find_clicks(y, [(0.0, 0.3)]))

    def test_clean_vowel_has_no_clicks(self):
        self.assertEqual(fixer.find_clicks(tone(220, 0.5), [(0.0, 0.5)]), [])

    def test_noise_floor_ignores_edges(self):
        s = np.concatenate([tone(120, 0.05), np.random.default_rng(1).standard_normal(SR // 5) * 1e-4])
        self.assertLess(fixer.noise_floor(s.astype(np.float32)), -70)

    def test_soft_limit_keeps_quiet_parts(self):
        x = np.array([0.1, 0.5, 0.9, 1.6, -2.0], np.float32)
        y = fixer.soft_limit(x)
        self.assertTrue(np.allclose(y[:2], x[:2]))
        self.assertTrue(np.all(np.abs(y) < 1.0))
        self.assertTrue(np.all(np.diff(fixer.soft_limit(np.linspace(0, 3, 50))) >= 0))

    def test_declip_rounds_and_lowers_peaks(self):
        x = np.clip(tone(120, 0.3, amp=1.6), -1, 1)
        y = fixer._declip(x, fixer.clipped_runs(x))
        self.assertFalse(fixer.clipped_runs(y))
        self.assertLessEqual(np.abs(y).max(), 0.9)


class TestBank(unittest.TestCase):
    def test_mixup_and_level(self):
        units = []
        for v in 'aiMeo':
            for k in range(5):
                units.append(cv(v, f0=118 + k))
        _u, ox, osegs = cv('o')
        units.append(('k a', ox, [osegs[0], ('a',) + osegs[1][1:]]))   # labelled a, sounds like o
        loud = cv('e', x=tone(120, 0.4, amp=0.95, formants=VOWEL_FORMANTS['e']))
        units.append(loud)
        b = Bank(units)
        try:
            fs = fixer.diagnose(b.dir, log=lambda s: None, compare_source=False)
            mix = [f for f in fs if f.kind == 'mixup']
            self.assertEqual(len(mix), 1, [f.what for f in fs])
            self.assertEqual(mix[0].data['label'], 'a')
            self.assertEqual(mix[0].data['sounds_like'], 'o')
            self.assertEqual(mix[0].fix, 'avoid')
            lev = [f for f in fs if f.kind == 'level']
            self.assertEqual([f.unit for f in lev], ['k e'])
            self.assertLess(lev[0].data['gain_db'], -6)
            # fixing brings the loud one in line and keeps a backup
            fixer.apply_fixes(b.dir, fs, log=lambda s: None)
            self.assertTrue(os.path.isdir(os.path.join(b.dir, fixer.BACKUP)))
            again = fixer.diagnose(b.dir, log=lambda s: None, compare_source=False)
            self.assertFalse([f for f in again if f.kind == 'level'])
            self.assertGreaterEqual(fixer.restore_backup(b.dir, log=lambda s: None), 1)   # + snapped onsets
        finally:
            b.close()

    def test_report_and_json_roundtrip(self):
        b = Bank([cv(v) for v in 'aiMeo'])
        try:
            fs = [fixer.Finding('click', 'k a', 'g00_00001', 'warn', '1 click', 'declick', {'at': [5000]})]
            fixer.save_report(fs, b.dir)
            back, d = fixer.load_report(b.dir)
            self.assertEqual(back[0].data['at'], [5000])
            self.assertEqual(d['summary'], {'click': 1})
            self.assertIn('Clicks (1)', fixer.report_text(fs, b.dir))
            self.assertIn('Nothing to fix', fixer.report_text([], b.dir))
        finally:
            b.close()


class TestDB(unittest.TestCase):
    def test_db_units_and_frame_pitches(self):
        d = tempfile.mkdtemp()
        try:
            art = os.path.join(d, 'DB', 'voice', 'articulation', 'k', 'a')
            os.makedirs(os.path.dirname(art))
            frm = b''
            for f1 in (120.0, 121.0, 240.0):
                body = b'FRM2' + b'\0' * 24 + struct.pack('<I', 3) + struct.pack('<3f', f1, 2 * f1, 3 * f1)
                frm += body
            with open(art, 'wb') as f:
                f.write(frm)
            st = os.path.join(d, 'DB', 'voice', 'stationary', 'normal', 'a', '0')
            os.makedirs(os.path.dirname(st))
            open(st, 'wb').close()
            u = fixer.db_units(os.path.join(d, 'DB'))
            self.assertIn(('art', 'k', 'a'), u)
            self.assertIn(('stat', 'a'), u)
            self.assertEqual(list(fixer.frame_pitches(u[('art', 'k', 'a')])), [120.0, 121.0, 240.0])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
