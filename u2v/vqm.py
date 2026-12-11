"""Growl frames for VOCALOID4's GWL parameter (the DDI's VQM block).

The DBTool analyses every held sound into FRM2 frames of one kind (flags 0x00e00207-ish, 32
resonances, an ENV(386) + a resonance block + a large ENV(150)). The VQM block wants frames of
another kind, made by Yamaha's own growl analysis, which nobody outside Yamaha has; the editor
crashes on (or ignores) a growl entry made of ordinary frames. This module turns an ordinary frame
into a growl frame, layout read from VOCALOID4 banks (every growl frame of Miku V4X has it):

    FRM2 header (32 bytes): flags 0x000e2287, 0 resonances, n partials
    n partial frequencies, n amplitudes (dB, 1e4 = unused), n phases      <- kept as analysed
    f32 f0
    parameter block (554 bytes): u32 0x001fffff, 10 f32, zeros, 6 f32 (from byte 524),
                                 u32 0x08010a00, 2 zero bytes
    ENV(386): one (x, dB) point per harmonic, x = f / 22050, plus x=0 and x=1 at 3 dB below
              their neighbours                                       (exact on every Miku frame)
    ENV(386): 38 points every 600 Hz: triangle-weighted power mean of the harmonics over
              +-950 Hz, end points repeated                          (0.23 dB mean error)

The parameter block's numbers are voice-source measurements whose meaning is not known; they
move slowly and smoothly with pitch, so each is interpolated from three anchor pitches (generic
values, the median over each anchor growl's frames). No audio of any bank is copied.
"""
import struct

import numpy as np

GROWL_FLAGS = 0x000E2287
NYQUIST = 22050.0
MAX_FRAMES = 87                   # VOCALOID4 growls are 72-87 frames (0.42-0.5 s); longer ones crash
UNUSED = 1000.0                   # amplitudes above this mark unused partial slots (1e4)
MAX_HARMONICS = 76                # the most any V4 growl frame uses (Miku's are 293-521 Hz); a low voice
                                  # has ~230 below Nyquist, which the growl synthesis plays as glitches

# anchor pitch (Hz) -> parameter words (index in the block: value)
_ANCHORS = (
    (293.0, {1: 0.0784, 2: 0.0059, 3: 0.0633, 5: 0.4307, 6: -11.9889, 7: 0.0029, 10: 0.0355,
             131: 2.8224, 132: 0.0224, 133: -2.4632, 134: 1.9554, 135: 4.2615}),
    (394.0, {1: 0.0824, 2: 0.0098, 3: 0.0843, 5: 0.4925, 6: -10.741, 7: 0.0037, 10: 0.0272,
             131: 2.7419, 132: 0.0317, 133: -2.1176, 134: 5.1173, 135: 4.2055}),
    (521.0, {1: 0.0745, 2: 0.0078, 3: 0.0735, 5: 0.3034, 6: -11.3364, 7: 0.0034, 10: -0.0199,
             131: 2.8247, 132: 0.0228, 133: -1.8118, 134: 5.1633, 135: 4.0565}),
)
_CONST = {4: 1.0, 8: -0.0158, 136: 1.0}


def params(f0):
    """{word index: value} for a growl frame at pitch f0 (Hz): log-pitch interpolation between the
    anchors, held flat outside them."""
    lf = np.log([a for a, _ in _ANCHORS])
    x = float(np.clip(np.log(max(f0, 1.0)), lf[0], lf[-1]))
    out = dict(_CONST)
    for k in _ANCHORS[0][1]:
        out[k] = float(np.interp(x, lf, [v[k] for _, v in _ANCHORS]))
    return out


def param_block(f0):
    b = bytearray(554)
    struct.pack_into('<I', b, 0, 0x001FFFFF)
    for k, v in params(f0).items():
        struct.pack_into('<f', b, 4 * k, v)
    struct.pack_into('<I', b, 548, 0x08010A00)
    return bytes(b)


def env(points):
    """ENV(386) chunk from [(x, y)]."""
    data = np.asarray(points, '<f4').ravel().tobytes()
    payload = struct.pack('<HHIff', 2, 386, len(data), -20000.0, 20000.0) + b'\0' * 4 + data
    return b'ENV ' + struct.pack('<I', 8 + len(payload)) + payload


def harmonic_env(freq, amp):
    ny = np.float32(NYQUIST)                   # in float32, as Yamaha's analysis does (bit-exact)
    pts = [(0.0, amp[0] - 3.0)] + [(np.float32(f) / ny, a) for f, a in zip(freq, amp) if f < NYQUIST]
    return pts + [(1.0, pts[-1][1] - 3.0)]


def smooth_env(freq, amp, step=600.0, width=950.0):
    p = 10 ** (np.asarray(amp, float) / 10)
    xs = np.arange(1, int(NYQUIST // step) + 1) * step        # 600 .. 21600
    ys = []
    for c in xs:
        w = np.clip(1 - np.abs(freq - c) / width, 0, None)
        ys.append(10 * np.log10(np.sum(w * p) / w.sum()) if w.sum() > 0 else float(np.interp(c, freq, amp)))
    pts = [(0.0, ys[0])] + [(c / NYQUIST, y) for c, y in zip(xs, ys)]
    return pts + [(1.0, ys[-1])]


def to_growl_frame(frame, max_harmonics=MAX_HARMONICS, t=None):
    """An ordinary FRM2 frame (bytes) -> a growl FRM2 frame (bytes), keeping the lowest max_harmonics.

    t: the frame's time in seconds (f64 at +12) from the start of the growl's own SND chunk. VOCALOID reads
    the growl audio at that time: a frame left at its time inside the original held note points past the end
    of the growl sound, and the render blows up into full-scale noise."""
    if frame[:4] != b'FRM2':
        raise ValueError('not an FRM2 frame')
    n = struct.unpack_from('<I', frame, 28)[0]
    freq = np.frombuffer(frame, '<f4', n, 32).astype(float)
    amp = np.frombuffer(frame, '<f4', n, 32 + 4 * n).astype(float)
    f0 = struct.unpack_from('<f', frame, 32 + 12 * n)[0]
    used = (amp < UNUSED) & (freq > 0)
    if used.sum() < 2:
        raise ValueError('frame has no harmonics')
    fr, am = freq[used], amp[used]
    order = np.argsort(fr)
    fr, am = fr[order], am[order]
    # the DBTool writes the frame's pitch in cents from A4 (Miku's frames: Hz); growl frames carry Hz. A
    # value can pass for either (+105 cents is 467 Hz), so the reading that matches the first harmonic wins
    readings = [f0 if f0 > 0 else 0.0, 440.0 * 2 ** (f0 / 1200.0) if -6000.0 < f0 < 3000.0 else 0.0]
    miss = [abs(np.log(r / fr[0])) if r > 0 else np.inf for r in readings]
    f0 = readings[int(np.argmin(miss))] if min(miss) < 0.18 else float(fr[0])
    smooth = smooth_env(fr, am)                       # the spectral envelope still sees every harmonic
    keep = np.zeros(n, bool)
    keep[np.where(used)[0][:max_harmonics]] = True
    F = np.where(keep, freq, 0).astype('<f4')
    A = np.where(keep, amp, 1e4).astype('<f4')
    P = np.where(keep, np.frombuffer(frame, '<f4', n, 32 + 8 * n), 0).astype('<f4')
    head = bytearray(frame[:32])
    struct.pack_into('<II', head, 20, GROWL_FLAGS, 0)
    if t is not None:
        struct.pack_into('<d', head, 12, t)
    kf, ka = F[keep].astype(float), A[keep].astype(float)
    body = (bytes(head) + F.tobytes() + A.tobytes() + P.tobytes() + struct.pack('<f', f0) + param_block(f0) +
            env(harmonic_env(kf, ka)) + env(smooth))
    out = bytearray(body)
    struct.pack_into('<I', out, 4, len(out))
    return bytes(out)


def pick_frames(count, limit=MAX_FRAMES):
    """(start, stop) of the steady middle stretch of a held sound's frames, at most `limit` long."""
    if count <= limit:
        return 0, count
    start = (count - limit) // 2
    return start, start + limit
