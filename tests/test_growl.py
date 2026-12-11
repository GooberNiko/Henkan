"""Growl: the made growl rattles at half pitch, the growl units are written like stationaries, and the VQM
block the packer adds reads back the way VOCALOID4 banks are read."""
import csv
import io
import os
import shutil
import struct
import tempfile
import unittest

import numpy as np

from u2v import audio, dbtool_io, growl, pack

SR = 44100


def vowel(f0=130.0, dur=0.8):
    t = np.arange(int(dur * SR)) / SR
    x = sum(np.sin(2 * np.pi * f0 * h * t) / h for h in range(1, 25) if f0 * h < 8000)
    return (0.3 * x / np.abs(x).max()).astype(np.float32)


def half_vs_whole(x, f0):
    X = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    f = np.fft.rfftfreq(len(x), 1 / SR)

    def band(c):
        return X[(f > c * 0.95) & (f < c * 1.05)].max()
    return 20 * np.log10(np.mean([band(f0 * (k + 0.5)) for k in range(6)]) /
                         np.mean([band(f0 * (k + 1)) for k in range(6)]))


class TestGrowlify(unittest.TestCase):
    def test_half_pitch_rattle_same_loudness(self):
        x = vowel()
        y = growl.growlify(x, SR, 130.0)
        self.assertGreater(half_vs_whole(y, 130.0) - half_vs_whole(x, 130.0), 12)
        self.assertLess(abs(20 * np.log10(np.std(y) / np.std(x))), 1.0)
        self.assertLessEqual(np.abs(y).max(), 0.95 + 1e-6)

    def test_shift_pitch(self):
        y = growl.shift_pitch(vowel(), 12)
        _ts, f0 = audio.f0_track(y, SR, 0, len(y) / SR)
        self.assertAlmostEqual(float(np.median(f0)), 260.0, delta=6)

    def test_psola_moves_pitch_keeps_formant_and_length(self):
        t = np.arange(int(0.8 * SR)) / SR
        x = sum(np.exp(-((130.0 * h - 700) / 250) ** 2) * np.sin(2 * np.pi * 130.0 * h * t) for h in range(1, 60))
        x = (0.3 * x / np.abs(x).max()).astype(np.float32)
        y = growl.psola_shift(x, 2.0, SR, 130.0)
        self.assertEqual(len(y), len(x))
        seg = y[4410:4410 + 16384]
        Y = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        f = np.fft.rfftfreq(len(seg), 1 / SR)
        peaks = sorted(f[(f > 100) & (f < 1500)][np.argsort(Y[(f > 100) & (f < 1500)])[-3:]])
        self.assertTrue(all(abs(p / 260.0 - round(p / 260.0)) < 0.03 for p in peaks), peaks)   # harmonics of 260
        self.assertTrue(any(abs(p - 780) < 15 for p in peaks), peaks)                        # formant stays ~700


class TestAddGrowl(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        x = np.concatenate([np.zeros(int(0.2 * SR), np.float32), vowel(), np.zeros(int(0.2 * SR), np.float32)])
        audio.write_wav(os.path.join(self.d, 'g00_00001.wav'), x, SR)
        dbtool_io.write_seg(os.path.join(self.d, 'g00_00001.seg'),
                            [('Sil', 0.0, 0.25), ('a', 0.25, 0.95), ('Sil', 0.95, len(x) / SR)], stationaries=True)
        with open(os.path.join(self.d, 'manifest.csv'), 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(['file', 'kind', 'unit', 'group', 'utau_alias', 'utau_wav', 'f0_hz', 'boundary_detected',
                        'derived'])
            w.writerow(['g00_00001', 'stationary', 'a', 'main', 'a', 'a.wav', '130.0', '', ''])
        with open(os.path.join(self.d, 'dictionary.txt'), 'w', encoding='latin-1', newline='\r\n') as f:
            f.write('# written by Henkan\n\nphonetic_group(name="Vowels", voiced=true):\n\ta\n\n'
                    'phonetic_group(name="Silence", voiced=false):\n\tSil\n')

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_units_dictionary_manifest(self):
        n = growl.add_growl(self.d, log=lambda s: None)
        self.assertEqual(n, 3)
        self.assertTrue(growl.has_growl(self.d))
        d = dbtool_io.load_dictionary(os.path.join(self.d, 'dictionary.txt'))
        self.assertTrue(d.voiced[growl.GWL])
        self.assertEqual(d.groups[growl.GWL], 'Vowels')
        self.assertEqual(dbtool_io.validate_folder(self.d, d), [])
        rows = list(csv.DictReader(open(os.path.join(self.d, 'manifest.csv'), encoding='utf-8-sig')))
        hz = [float(r['f0_hz']) for r in rows if r['unit'] == growl.GWL]
        self.assertEqual(len(hz), 3)
        np.testing.assert_allclose(hz, growl.growl_pitches(130.0), rtol=0.03)   # moved up from a low voice
        for k in (1, 2, 3):                        # analysed clean; the growled copy is the same sound
            clean, rough = (audio.read_wav(os.path.join(self.d, 'gwl_%02d%s.wav' % (k, e)))[0] for e in ('', '.growl'))
            self.assertEqual(len(clean), len(rough))
            self.assertGreater(np.corrcoef(clean, rough)[0, 1], 0.5)
        # again: replaced, not doubled
        growl.add_growl(self.d, log=lambda s: None)
        rows = list(csv.DictReader(open(os.path.join(self.d, 'manifest.csv'), encoding='utf-8-sig')))
        self.assertEqual(sum(r['unit'] == growl.GWL for r in rows), 3)
        self.assertEqual(open(os.path.join(self.d, 'dictionary.txt'), encoding='latin-1').read().count('\tgwl'), 1)

    def test_apply_growl_audio(self):
        growl.add_growl(self.d, log=lambda s: None)
        db = os.path.join(self.d, 'DB')
        held = os.path.join(db, 'voice', 'stationary', 'normal', growl.GWL)
        os.makedirs(held)
        for k in (1, 2, 3):                        # the DBTool keeps the samples as they were in the WAV
            with open(os.path.join(held, '%%%d%%' % k), 'wb') as f:
                f.write(b'FRM2' + b'\x01' * 99 + growl._pcm(os.path.join(self.d, 'gwl_%02d.wav' % k))[6:] + b'end')
        self.assertEqual(growl.apply_growl_audio(self.d, db, log=lambda s: None), 3)
        for k in (1, 2, 3):
            data = open(os.path.join(held, '%%%d%%' % k), 'rb').read()
            self.assertEqual(data[:103], b'FRM2' + b'\x01' * 99)
            self.assertEqual(data[103:-3], growl._pcm(os.path.join(self.d, 'gwl_%02d.growl.wav' % k))[6:])
            self.assertTrue(data.endswith(b'end'))

    def test_bad_source(self):
        with self.assertRaises(ValueError):
            growl.add_growl(self.d, 'mp3:nope', log=lambda s: None)


class TestVQM(unittest.TestCase):
    def tree(self):
        dbv = b'\x00' * 8 + b'DBV ' + struct.pack('<IQI', 0x10, 1, 4)
        return b'PHDC-ish' + dbv + b'...stationary, articulation...' + pack._str('voice')

    def test_add_and_read_back(self):
        ents = [{'duration': 0.4179, 'hz': 130.0 * k, 'cents': -2100.0 + 700 * k, 'dynamics': 0.6, 'tempo': 90.0,
                 'epr': [1000 * k + 8 * i for i in range(5)], 'fs': 44100, 'samples': 1280, 'snd': 5000 * k}
                for k in (1, 2)]
        out = pack.add_vqm(self.tree(), ents)
        self.assertTrue(out.endswith(pack._str('voice')))
        dbv = out.find(b'\x00' * 8 + b'DBV ')
        self.assertEqual(struct.unpack_from('<I', out, dbv + 24)[0], 5)
        m = pack.DDIModel(out)
        m.ddi_data = io.BytesIO(out)
        m.ddi_data.seek(out.find(b'\xff' * 8 + b'VQM '))
        v = m.read_vqm()
        self.assertEqual(sorted(v), [0, 1])
        self.assertAlmostEqual(v[1]['pitch1'], 260.0, places=3)
        self.assertEqual(len(v[0]['epr']), 5)
        self.assertTrue(v[1]['snd'].endswith('_%08x' % 1280))
        with self.assertRaises(pack.PackError):
            pack.add_vqm(out, ents)                   # only one growl block


if __name__ == '__main__':
    unittest.main()


class TestGrowlFrames(unittest.TestCase):
    """Ordinary FRM2 frames -> the growl frame layout VOCALOID4's VQM block needs."""

    def ordinary(self, f0=130.0, n=350, cents=True):
        k = np.arange(1, n + 1)
        freq = np.where(k * f0 < 22050, k * f0, 0).astype('<f4')
        amp = np.where(freq > 0, -20 - 0.004 * freq, 1e4).astype('<f4')
        phase = np.zeros(n, '<f4')
        pitch = 1200 * np.log2(f0 / 440.0) if cents else f0
        tail = struct.pack('<f', pitch) + b'ENV ' + struct.pack('<I', 8) + b'\0' * 64
        head = bytearray(b'FRM2' + b'\0' * 28)
        struct.pack_into('<IIII', head, 16, 0, 0x80EC2207, 32, n)
        out = bytearray(bytes(head) + freq.tobytes() + amp.tobytes() + phase.tobytes() + tail)
        struct.pack_into('<I', out, 4, len(out))
        return bytes(out)

    def test_layout(self):
        from u2v import vqm
        g = vqm.to_growl_frame(self.ordinary())
        self.assertEqual(g[:4], b'FRM2')
        self.assertEqual(struct.unpack_from('<I', g, 4)[0], len(g))
        self.assertEqual(struct.unpack_from('<II', g, 20), (vqm.GROWL_FLAGS, 0))
        n = struct.unpack_from('<I', g, 28)[0]
        t = 32 + 12 * n
        self.assertAlmostEqual(struct.unpack_from('<f', g, t)[0], 130.0, delta=0.5)    # cents -> Hz
        self.assertEqual(struct.unpack_from('<I', g, t + 4)[0], 0x001FFFFF)
        self.assertEqual(struct.unpack_from('<I', g, t + 4 + 548)[0], 0x08010A00)
        e1 = t + 4 + 554
        self.assertEqual(g[e1:e1 + 4], b'ENV ')
        s1 = struct.unpack_from('<I', g, e1 + 4)[0]
        ver, typ, dlen = struct.unpack_from('<HHI', g, e1 + 8)
        self.assertEqual((ver, typ), (2, 386))
        harmonics = int(22050 // 130.0)
        self.assertEqual(dlen // 8, min(harmonics, vqm.MAX_HARMONICS) + 2)
        e2 = e1 + s1
        self.assertEqual(struct.unpack_from('<HHI', g, e2 + 8)[2] // 8, 38)
        self.assertEqual(e2 + struct.unpack_from('<I', g, e2 + 4)[0], len(g))

    def test_pitch_in_cents_that_looks_like_hz(self):
        from u2v import vqm
        n = 350
        freq = np.zeros(n, '<f4'); amp = np.full(n, 1e4, '<f4')
        freq[:40] = 467.0 * np.arange(1, 41); amp[:40] = -30.0
        tail = struct.pack('<f', 105.5) + b'\0' * 64            # +105.5 cents from A4 = 467 Hz
        body = b'\0' * 12 + struct.pack('<III', 0x80EC2207, 32, n) + freq.tobytes() + amp.tobytes() + \
            np.zeros(n, '<f4').tobytes() + tail
        f = b'FRM2' + struct.pack('<I', 8 + len(body)) + body
        g = vqm.to_growl_frame(f)
        self.assertAlmostEqual(struct.unpack_from('<f', g, 32 + 12 * n)[0], 467.0, delta=1.0)

    def test_time_restarts_at_the_growl_sound(self):
        from u2v import vqm
        f = bytearray(self.ordinary())
        struct.pack_into('<d', f, 12, 0.27)                 # its time inside the original held note
        self.assertEqual(struct.unpack_from('<d', vqm.to_growl_frame(bytes(f)), 12)[0], 0.27)
        self.assertAlmostEqual(struct.unpack_from('<d', vqm.to_growl_frame(bytes(f), t=3 * 256 / 44100.), 12)[0],
                               0.017415, places=6)

    def test_params_follow_pitch_and_clamp(self):
        from u2v import vqm
        lo, mid, hi = vqm.params(100), vqm.params(394), vqm.params(2000)
        self.assertEqual(lo, vqm.params(293))
        self.assertAlmostEqual(mid[6], -10.741, places=3)
        self.assertEqual(hi, vqm.params(521))
        self.assertEqual(lo[4], 1.0)

    def test_pick_frames(self):
        from u2v import vqm
        self.assertEqual(vqm.pick_frames(50), (0, 50))
        a, b = vqm.pick_frames(181)
        self.assertEqual(b - a, vqm.MAX_FRAMES)
        self.assertEqual(a, (181 - vqm.MAX_FRAMES) // 2)
