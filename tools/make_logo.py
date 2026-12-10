#!/usr/bin/env python3
"""Draw the Henkan logo: a voice waveform that turns into piano keys (UTAU voice -> VOCALOID).

Dev-time only (needs Pillow: pip install pillow). Writes into assets/:
    henkan.png        512x512 app icon
    henkan_48.png     48x48 icon for the window header
    henkan.ico        Windows icon (16..256)
    banner.png        icon + wordmark, for the README

    python tools/make_logo.py
"""
import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'assets')
S = 1024                                   # drawn at 1024, scaled down with antialiasing

PINK, VIOLET, NIGHT = (255, 64, 129), (110, 60, 255), (22, 20, 38)
WHITE, KEY_BLACK = (255, 255, 255), (28, 24, 44)


def lerp(a, b, t):
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def gradient(size, c0, c1):
    """Diagonal gradient, top-left c0 -> bottom-right c1."""
    g = Image.new('RGB', (size, size))
    px = g.load()
    for y in range(size):
        for x in range(size):
            px[x, y] = lerp(c0, c1, (x + y) / (2 * (size - 1)))
    return g


def rounded_mask(size, radius):
    m = Image.new('L', (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def icon(size=S):
    k = size / S
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    bg = gradient(size, PINK, VIOLET).convert('RGBA')
    img.paste(bg, (0, 0), rounded_mask(size, int(230 * k)))

    # a soft dark panel the keys sit on
    d = ImageDraw.Draw(img)
    panel = (int(120 * k), int(250 * k), int(904 * k), int(774 * k))

    # the keys: right part of the panel, white keys with black keys between
    keys_x0, keys_x1 = int(520 * k), int(880 * k)
    top, bot = int(285 * k), int(740 * k)
    n_white = 4
    kw = (keys_x1 - keys_x0) / n_white
    shadow = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle((keys_x0 + int(10 * k), top + int(18 * k), keys_x1 + int(10 * k), bot + int(18 * k)),
                         radius=int(40 * k), fill=(20, 0, 60, 110))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18 * k)))
    d = ImageDraw.Draw(img)
    for i in range(n_white):
        x0 = keys_x0 + i * kw
        d.rounded_rectangle((x0 + 6 * k, top, x0 + kw - 6 * k, bot), radius=int(34 * k), fill=WHITE)
    bh = (bot - top) * 0.56
    for i in (1, 2, 3):
        cx = keys_x0 + i * kw
        d.rounded_rectangle((cx - kw * 0.30, top - 2 * k, cx + kw * 0.30, top + bh), radius=int(22 * k),
                            fill=KEY_BLACK)

    # the voice: a waveform from the left that grows and flows into the first key
    wave = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    wd = ImageDraw.Draw(wave)
    cy = (top + bot) / 2 + 60 * k
    x_start, x_end = 120 * k, keys_x0 + 30 * k
    n = 4000
    width = 44 * k
    r = width / 2
    for j in range(n + 1):                   # stamped dots: a smooth stroke even where the wave is steep
        t = j / n
        x = x_start + (x_end - x_start) * t
        env = math.sin(math.pi * t) ** 1.2
        y = cy - 170 * k * env * math.sin(2 * math.pi * (0.6 * t + 1.9 * t * t))
        wd.ellipse((x - r, y - r, x + r, y + r), fill=WHITE)
    glow = wave.filter(ImageFilter.GaussianBlur(14 * k))
    glow = Image.composite(Image.new('RGBA', (size, size), (255, 255, 255, 120)),
                           Image.new('RGBA', (size, size), (0, 0, 0, 0)), glow.split()[3])
    img.alpha_composite(glow)
    img.alpha_composite(wave)

    # a small spark where the voice becomes a key
    sx, sy = keys_x0 - 6 * k, top - 40 * k
    star = [(sx, sy - 70 * k), (sx + 16 * k, sy - 16 * k), (sx + 70 * k, sy), (sx + 16 * k, sy + 16 * k),
            (sx, sy + 70 * k), (sx - 16 * k, sy + 16 * k), (sx - 70 * k, sy), (sx - 16 * k, sy - 16 * k)]
    ImageDraw.Draw(img).polygon(star, fill=WHITE)
    del panel
    return img


def font(names, px):
    for n in names:
        for d in (os.path.join(os.environ.get('WINDIR', 'C:\\Windows'), 'Fonts'), ''):
            p = os.path.join(d, n) if d else n
            try:
                return ImageFont.truetype(p, px)
            except OSError:
                continue
    return ImageFont.load_default()


def banner(ic):
    h = 300
    w = 1100
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    img.alpha_composite(ic.resize((h - 40, h - 40), Image.LANCZOS), (20, 20))
    d = ImageDraw.Draw(img)
    big = font(('seguisb.ttf', 'segoeuib.ttf', 'arialbd.ttf'), 150)
    jp = font(('YuGothB.ttc', 'meiryob.ttc', 'msgothic.ttc'), 70)
    small = font(('segoeui.ttf', 'arial.ttf'), 34)
    x = h + 10
    # "Henkan" in the logo's gradient
    text_mask = Image.new('L', (w, h), 0)
    ImageDraw.Draw(text_mask).text((x, 18), 'Henkan', font=big, fill=255)
    grad = Image.new('RGBA', (w, h))
    gp = grad.load()
    for xx in range(w):
        c = lerp(PINK, VIOLET, min(1.0, max(0.0, (xx - x) / 620)))
        for yy in range(h):
            gp[xx, yy] = c + (255,)
    img.paste(grad, (0, 0), text_mask)
    bbox = d.textbbox((x, 18), 'Henkan', font=big)
    d.text((bbox[2] + 26, 72), '変換', font=jp, fill=PINK + (255,))
    d.text((x + 6, 206), 'UTAU voicebank  →  VOCALOID singer', font=small, fill=(140, 130, 170, 255))
    return img.crop(img.getbbox())


def main():
    os.makedirs(OUT, exist_ok=True)
    big = icon()
    big.resize((512, 512), Image.LANCZOS).save(os.path.join(OUT, 'henkan.png'))
    big.resize((48, 48), Image.LANCZOS).save(os.path.join(OUT, 'henkan_48.png'))
    big.resize((256, 256), Image.LANCZOS).save(
        os.path.join(OUT, 'henkan.ico'), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128),
                                               (256, 256)])
    banner(big).save(os.path.join(OUT, 'banner.png'))
    print('wrote', ', '.join(sorted(os.listdir(OUT))))


if __name__ == '__main__':
    main()
