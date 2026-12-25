"""DeepVocal and NiaoNiao export from a converted folder."""
import base64
import csv
import json
import os
import struct

import numpy as np
import pytest

from u2v import audio, dbtool_io, deepvocal, niaoniao

SR = 44100


def _tone(sec, f0=220.0, amp=0.3, noise=False):
    t = np.arange(int(sec * SR)) / SR
    if noise:
        return amp * np.random.default_rng(1).standard_normal(len(t)) * 0.3
    return amp * (np.sin(2 * np.pi * f0 * t) + 0.3 * np.sin(4 * np.pi * f0 * t))


def _unit(folder, name, phns, parts, marks):
    """parts: [(seconds, kind)] kind 'sil' | 'noise' | 'tone'; marks (begin, align, end)."""
    y = np.concatenate([np.zeros(int(s * SR)) if k == 'sil' else _tone(s, noise=(k == 'noise'))
                        for s, k in parts])
    audio.write_wav(os.path.join(folder, name + '.wav'), y, SR)
    t, segs = 0.0, []
    for p, (s, _) in zip(phns, parts):
        segs.append((p, t, t + s))
        t += s
    dbtool_io.write_seg(os.path.join(folder, name + '.seg'), segs)
    dbtool_io.write_as(os.path.join(folder, name + '.as0'),
                       dbtool_io.ArtSeg(list(phns), 0, len(y), list(marks), [True, True]))


def _stat(folder, name, ph, sec=0.8):
    y = np.concatenate([np.zeros(int(0.2 * SR)), _tone(sec), np.zeros(int(0.2 * SR))])
    audio.write_wav(os.path.join(folder, name + '.wav'), y, SR)
    dbtool_io.write_seg(os.path.join(folder, name + '.seg'),
                        [('Sil', 0, 0.2), (ph, 0.2, 0.2 + sec), ('Sil', 0.2 + sec, 0.4 + sec)], stationaries=True)
    dbtool_io.write_as(os.path.join(folder, name + '.as0'),
                       dbtool_io.ArtSeg([ph], 0, len(y), [0.22, 0.18 + sec], [True]))


@pytest.fixture
def converted(tmp_path):
    f = str(tmp_path / 'seg')
    os.makedirs(f)
    rows = [('g00_00001', 'art', 'k a'), ('g00_00002', 'art', 'a k'), ('g00_00003', 'art', 'Sil a'),
            ('g00_00004', 'art', 'a Sil'), ('g00_00005', 'art', "k' i"), ('g00_00006', 'art', 'a a'),
            ('g00_00007', 'stationary', 'a')]
    _unit(f, 'g00_00001', ['k', 'a'], [(0.06, 'noise'), (0.3, 'tone')], (0.02, 0.06, 0.17))
    _unit(f, 'g00_00002', ['a', 'k'], [(0.3, 'tone'), (0.2, 'noise')], (0.15, 0.3, 0.45))
    _unit(f, 'g00_00003', ['Sil', 'a'], [(0.1, 'sil'), (0.35, 'tone')], (0.04, 0.1, 0.25))
    _unit(f, 'g00_00004', ['a', 'Sil'], [(0.4, 'tone'), (0.15, 'sil')], (0.2, 0.4, 0.46))
    _unit(f, 'g00_00005', ["k'", 'i'], [(0.07, 'noise'), (0.3, 'tone')], (0.02, 0.07, 0.18))
    _unit(f, 'g00_00006', ['a', 'a'], [(0.3, 'tone'), (0.3, 'tone')], (0.15, 0.3, 0.45))
    _stat(f, 'g00_00007', 'a')
    with open(os.path.join(f, 'manifest.csv'), 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['file', 'kind', 'unit', 'group', 'utau_alias', 'utau_wav', 'f0_hz', 'boundary_detected',
                    'derived'])
        for name, kind, unit in rows:
            w.writerow([name, kind, unit, 'main@D#4', '', '', '220.0', 'yes', ''])
    return f


def test_deepvocal_entries(converted, tmp_path):
    out = str(tmp_path / 'dv')
    deepvocal.export(converted, out, 'Test', log=lambda *a: None)
    raw = open(os.path.join(out, 'VoiceWav', 'voice.dvcfg'), 'rb').read()
    assert raw.startswith(b'{\r\n   "') and raw.endswith(b'}\r\n')       # as the ToolBox writes it: CRLF, no BOM
    d = json.loads(raw.decode('utf-8'))
    # a_ky and a_q (くぁ) come from [a k]: the bank has no [a k'], and a VX only carries the closure
    assert set(d) == {'D#4->ka', 'D#4->a_k', 'D#4->a', 'D#4->a_-', 'D#4->ki', 'D#4->a_ky', 'D#4->a_q', 'D#4->a_a'}
    assert d['D#4->a_ky']['wavName'] == d['D#4->a_k']['wavName'] == 'g00_00002.wav'
    ka = d['D#4->ka']
    assert ka['srcType'] == 'CV' and ka['wavName'] == 'g00_00001.wav' and ka['pitch'] == 'D#4'
    assert 0 <= ka['connectPoint'] <= ka['preutterance'] < ka['vowelStart'] < ka['vowelEnd'] < ka['tailPoint']
    assert ka['startTime'] + ka['tailPoint'] < ka['endTime']
    ak = d['D#4->a_k']
    assert ak['srcType'] == 'VX' and ak['connectPoint'] < ak['tailPoint']
    assert abs(ak['startTime'] + ak['tailPoint'] - (0.3 + deepvocal.TAIL_IN_CONS)) < 1e-6   # just into the k
    assert abs(ak['endTime'] - ak['startTime'] - ak['tailPoint'] - deepvocal.TAIL_PAD) < 1e-6
    assert os.path.exists(os.path.join(out, 'VoiceWav', 'g00_00001.wav'))
    assert not os.path.exists(os.path.join(out, 'VoiceWav', 'g00_00007.wav'))    # stationaries aren't used


def test_deepvocal_project_file(converted, tmp_path):
    out = str(tmp_path / 'dv')
    deepvocal.export(converted, out, 'Test', log=lambda *a: None)
    b = open(os.path.join(out, 'Test.dvtb'), 'rb').read()
    assert b[:15] == b'SHARPKEYTOOLBOX' and struct.unpack('<II', b[15:23]) == (1, len(b) - 23)
    assert b'ka,k,a\r\n' in b and b'VoiceWav' in b and b.endswith(b'\x04\x00\x00\x00Test')
    assert b'\x03\x00\x00\x00D#4' in b


def test_niaoniao_bank(converted, tmp_path):
    out = str(tmp_path / 'nn')
    syl = niaoniao.export(converted, out, 'Test', log=lambda *a: None)
    assert syl == ['a', 'ka', 'ki']
    f = os.path.join(out, 'Test')
    lines = [base64.b64decode(x).decode() for x in open(os.path.join(f, 'inf.d'), 'rb').read().split(b'\n') if x]
    assert lines[0] == 'v1' and lines[1] == '3 0 0 0 0 0 0 0 0 0'
    rows = [ln.split() for ln in lines[2:]]
    assert all(ln.endswith('\n') for ln in lines[2:])
    assert [r[0] for r in rows] == ['a', 'ka', 'ki']
    size = os.path.getsize(os.path.join(f, 'voice.d'))
    assert int(rows[-1][1]) + int(rows[-1][2]) == size and int(rows[1][1]) == int(rows[0][2])
    for r in rows:
        n = int(r[2]) // 2
        assert 0 < int(r[3]) < int(r[4]) < n and float(r[5]) > 0
    ka = rows[1]
    assert int(ka[2]) // 2 > 0.8 * SR                       # [k a] joined onto the held a: a long syllable
    assert open(os.path.join(f, 'charactor.txt'), encoding='utf-8-sig').readline().strip() == '姓名:Test'


def test_deepvocal_n_before_consonant_uses_the_nasal_vocaloid_sings():
    """ん before k is [N k] in VOCALOID, before b [m b]: both are DeepVocal's n_k / n_b."""
    def u(phns):
        return deepvocal.Unit('x', phns, (0.05, 0.2, 0.3), 0.5, 'main@C3', 130.0)
    plan = deepvocal.plan([u(['N', 'k']), u(['m', 'b']), u(["N", "k'"]), u(['n', 'k'])])
    syms = {s for _p, s in plan}
    assert {'n_k', 'n_b', 'n_ky'} <= syms
    assert plan[('C3', 'n_k')][1].phns == ['N', 'k']          # the right nasal beats a plain [n k]


def test_deepvocal_build_log_summary():
    from u2v import deepvocal_build
    models = ('[1/3] type=CV  pitch=C3  symbol= a    >> .OK \r\n'
              '[2/3] type=VX  pitch=C3  symbol= n_o    >> .Error  >   Unvoiced part exists in continuant to vowel.\r\n'
              '[3/3] type=VX  pitch=C3  symbol= a_k    >> ..OK \r\n-------------End 2026-12-12------------\r\n')
    bank = ('Error list :\r\n\r\n1\t| type=CV  pitch=C3  symbol= -ka  Model file not exists.\r\n\r\n'
            '2\t| type=VX  pitch=C3  symbol= n_o  Model file not exists.\r\n')
    ok, failed, missing, other = deepvocal_build.summarize(models, bank)
    assert ok == 2 and [s for s, _ in failed] == ['n_o'] and missing == ['-ka', 'n_o'] and other == []


def test_niaoniao_pitch_is_the_held_vowels(converted, tmp_path):
    """NiaoNiao trusts inf.d's pitch for its grain spacing: it must be what the held part sings, not the
    [C V] unit's (the manifest says 260 Hz for [k a]; every vowel here sings 220 Hz)."""
    import csv as _csv
    p = os.path.join(converted, 'manifest.csv')
    rows = list(_csv.reader(open(p, encoding='utf-8-sig')))
    for r in rows[1:]:
        if r[2] == 'k a':
            r[6] = '260.0'
    with open(p, 'w', encoding='utf-8-sig', newline='') as fh:
        _csv.writer(fh).writerows(rows)
    out = str(tmp_path / 'nn')
    niaoniao.export(converted, out, 'Test', log=lambda *a: None)
    lines = [base64.b64decode(x).decode() for x in open(os.path.join(out, 'Test', 'inf.d'), 'rb').read().split(b'\n') if x]
    pitch = {ln.split()[0]: float(ln.split()[5]) for ln in lines[2:]}
    assert all(abs(1200 * np.log2(f / 220.0)) < 10 for f in pitch.values()), pitch
