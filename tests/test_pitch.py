"""The pitch tracker reads a clean periodic sound at its period, not an octave (or two) below.

    python -I -m unittest discover -s tests -v
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from u2v import audio  # noqa: E402

SR = 44100


def formant_tone(f0, dur=0.6, formants=(785.0, 1200.0, 2600.0)):
    """A formant-synth-like vowel: a falling glottal spectrum (1/h) lifted at a few resonances."""
    t = np.arange(int(dur * SR)) / SR
    y = sum(np.sin(2 * np.pi * h * f0 * t) / h
            * (1 + sum(4 / (1 + ((h * f0 - f) / 150.0) ** 2) for f in formants))
            for h in range(1, int(4000 / f0)))
    return (0.3 * y / np.max(np.abs(y))).astype(np.float32)


class Pitch(unittest.TestCase):
    def test_no_octave_drop(self):
        for f0 in (130.8, 261.6, 523.3):
            ft = audio.Features(formant_tone(f0), SR)
            got = audio.mean_f0(ft, 0.1, 0.5)
            self.assertLess(abs(1200 * np.log2(got / f0)), 50, 'f0 %.1f read as %.1f' % (f0, got))


if __name__ == '__main__':
    unittest.main()


class TestCorrectedF0(unittest.TestCase):
    def test_harmonic_slips_undone(self):
        from u2v import dbtool_build
        rows = [{'file': 'g%02d' % i, 'unit': 'k a', 'kind': 'art', 'group': 'C3', 'f0_hz': '%.1f' % (114 + i % 3)}
                for i in range(10)]
        rows += [{'file': 'x1', 'unit': 'Sil e', 'kind': 'art', 'group': 'C3', 'f0_hz': '558.2'},   # 5th harmonic
                 {'file': 'x2', 'unit': 'I k', 'kind': 'art', 'group': 'C3', 'f0_hz': '227.9'},     # octave
                 {'file': 'x3', 'unit': 'a i', 'kind': 'art', 'group': 'C3', 'f0_hz': '150.0'},     # just sung higher
                 {'file': 'x4', 'unit': 'a', 'kind': 'stationary', 'group': 'C3', 'f0_hz': '57.4'}]  # subharmonic
        f = dbtool_build.corrected_f0(rows)
        self.assertAlmostEqual(f['x1|Sil e'], 111.6, delta=1)
        self.assertAlmostEqual(f['x2|I k'], 113.95, delta=1)
        self.assertEqual(f['x3|a i'], 150.0)
        self.assertAlmostEqual(f['x4|a'], 114.8, delta=1)
        self.assertEqual(f['g00|k a'], 114.0)
