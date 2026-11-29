"""Draw the original three-shot, CPU-only picture for the product's NPR illustration prototype.

Version 1.2 adds the optional `look` argument (npr.illustration 1.2.0 creative
binding).  A look is the whitelist block the stage request carries under
params.creative: palette recolours the existing background() top/bottom gradient,
kelvin applies a warm/cool channel shift, lens_mm/framing widen the existing
zoom/crop.  `look is None` runs the exact 1.1.0 code path, so a request without
creative data renders byte-identical frames.
"""
from math import cos, pi, sin
from random import Random

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 360, 640
FONT = ImageFont.truetype("C:/Windows/Fonts/msjh.ttc", 17)

NEUTRAL_KELVIN = 5200
KELVIN_RANGE = 2600
KELVIN_GAIN = 0.16
MAX_LOOK_ZOOM = 40
WARM_TOKENS = ("暖", "wood", "amber", "gold", "琥珀", "warm")
COOL_TOKENS = ("冷", "藍", "蓝", "blue", "cool", "noir", "teal")
CLOSE_FRAMING_TOKENS = ("特寫", "特写", "近景", "close", "tight", "macro")
LOOK_BACKGROUNDS = {}
KELVIN_LUTS = {}


def ease(position):
    position = min(1, max(0, position))
    return position * position * (3 - 2 * position)


def palette_colors(top, bottom, palette):
    """Map the creative palette text to the two background gradient colours."""
    if not isinstance(palette, str) or not palette.strip():
        return top, bottom
    text = palette.lower()
    if any(token in text for token in COOL_TOKENS):
        shift = (-20, -8, 24)
    elif any(token in text for token in WARM_TOKENS):
        shift = (22, 10, -18)
    else:
        return top, bottom
    clamp = lambda value: max(0, min(255, value))
    return tuple(clamp(a + d) for a, d in zip(top, shift)), tuple(
        clamp(a + d) for a, d in zip(bottom, shift))


def background(memory, look=None):
    im = Image.new("RGB", (WIDTH, HEIGHT))
    d = ImageDraw.Draw(im)
    rnd = Random(716)
    top, bottom = ((38, 61, 67), (116, 90, 72)) if memory else ((50, 41, 40), (154, 104, 66))
    top, bottom = palette_colors(top, bottom, (look or {}).get("palette"))
    for y in range(HEIGHT):
        row = tuple(round(a + (b - a) * y / HEIGHT) for a, b in zip(top, bottom))
        d.line((0, y, WIDTH, y), fill=row)
    d.rectangle((0, 96, 97, 449), fill="#292e31")
    d.rectangle((5, 106, 90, 433), fill="#536271" if memory else "#3e505d")
    d.polygon([(5, 179), (55, 160), (90, 200), (90, 433), (5, 433)], fill="#6f7777" if memory else "#777375")
    d.polygon([(5, 267), (52, 209), (90, 266), (90, 441), (5, 441)], fill="#43454d")
    d.line((52, 105, 52, 431), fill="#282e31", width=5)
    d.line((0, 311, 93, 311), fill="#292e31", width=4)
    d.ellipse((11, 242, 36, 260), fill="#bd9061")
    d.ellipse((18, 246, 29, 256), fill="#ffe1a2")
    d.polygon([(106, 104), (343, 125), (343, 164), (106, 134)], fill="#332d2c")
    d.line((108, 110, 342, 130), fill="#aa7652", width=4)
    d.polygon([(0, 486), (360, 441), (360, 640), (0, 640)], fill="#493831")
    d.polygon([(0, 460), (360, 412), (360, 455), (0, 510)], fill="#a8734d")
    d.line((0, 502, 360, 446), fill="#dd9a5b", width=4)
    for _ in range(900):
        x, y = rnd.randrange(WIDTH), rnd.randrange(HEIGHT)
        r, g, b = im.getpixel((x, y))
        grain = rnd.randrange(-10, 11)
        d.line((x, y, min(x + 2, WIDTH - 1), y),
               fill=tuple(max(0, min(255, value + grain)) for value in (r, g, b)))
    return im


BACKGROUNDS = {False: background(False), True: background(True)}


def background_for(memory, look):
    if not look or not isinstance(look.get("palette"), str):
        return BACKGROUNDS[memory]
    key = (memory, look["palette"])
    if key not in LOOK_BACKGROUNDS:
        LOOK_BACKGROUNDS[key] = background(memory, look)
    return LOOK_BACKGROUNDS[key]


def kelvin_lut(kelvin):
    if kelvin not in KELVIN_LUTS:
        delta = max(-1.0, min(1.0, (kelvin - NEUTRAL_KELVIN) / KELVIN_RANGE))
        gains = (1 - KELVIN_GAIN * delta, 1.0, 1 + KELVIN_GAIN * delta)
        lut = []
        for gain in gains:
            lut.extend(min(255, round(value * gain)) for value in range(256))
        KELVIN_LUTS[kelvin] = lut
    return KELVIN_LUTS[kelvin]


def apply_look(image, look):
    """Apply the creative colour/lens shift to one finished frame."""
    if not look:
        return image
    kelvin = look.get("kelvin")
    if isinstance(kelvin, int) and not isinstance(kelvin, bool) and 1000 <= kelvin <= 20000:
        image = image.point(kelvin_lut(kelvin))
    return image


def look_zoom(look):
    """Extra crop pixels for a lens/framing look (the existing zoom/crop primitive)."""
    if not look:
        return 0
    extra = 0
    lens = look.get("lens_mm")
    if isinstance(lens, int) and not isinstance(lens, bool) and 8 <= lens <= 300:
        extra += int(max(0, (lens - 35) * 0.45) + 0.5)
    framing = look.get("framing")
    if isinstance(framing, str) and any(token in framing.lower() for token in CLOSE_FRAMING_TOKENS):
        extra += 8
    return min(MAX_LOOK_ZOOM, extra)


def clock(d, angle, memory):
    x, y, radius = 245, 254, 65
    d.ellipse((x - 70, y - 64, x + 75, y + 78), fill="#433632")
    d.ellipse((x - radius, y - radius, x + radius, y + radius), fill="#be8a57", outline="#e4b87e", width=3)
    d.ellipse((x - 54, y - 54, x + 54, y + 54), fill="#cebfa8" if memory else "#ead8ae", outline="#594237", width=2)
    for tick in range(12):
        a = tick * pi / 6
        d.line((x + 44 * sin(a), y - 44 * cos(a), x + 49 * sin(a), y - 49 * cos(a)),
               fill="#5b4b42", width=2)
    d.line((x - 13, y + 29, x, y, x + 18, y - 5), fill="#483e38", width=4)
    d.line((x - 9 * sin(angle), y + 9 * cos(angle), x + 41 * sin(angle), y - 41 * cos(angle)),
           fill="#9e4739", width=2)
    d.ellipse((x - 4, y - 4, x + 4, y + 4), fill="#673d36")
    d.arc((x - 48, y - 48, x + 48, y + 48), 195, 254, fill="#fff0cf", width=3)
    d.rounded_rectangle((234, 316, 254, 325), radius=3, fill="#795641")


def child(d, t, shot):
    rise = round(14 * ease((t - 0.8) / 2.4)) if shot == 1 else round(3 * sin(t * 3))
    x, y = 112, 327 - rise
    ink, skin = "#553f3e", "#e2a780"
    d.ellipse((27, 443, 181, 472), fill="#5a4c43")
    d.polygon([(x - 30, y + 58), (x - 56, y + 129), (x + 54, y + 129), (x + 42, y + 61)],
              fill="#e1c99a", outline=ink, width=3)
    d.polygon([(x - 19, y + 56), (x + 47, y + 107), (x + 44, y + 129), (x + 19, y + 129),
               (x - 37, y + 69)], fill="#bb8341")
    d.line((x - 37, y + 102, x + 28, y + 126), fill="#efe0bc", width=3)
    if shot == 1:
        wrist = (x + 58, y + 94)
    else:
        up = ease((t - 0.03) / 0.55) * (1 - ease((t - 0.67) / 0.49))
        slide = ease((t - 1.35) / 0.8)
        wrist = (x + 65 + round(65 * up) + round(27 * slide), y + 83 - round(90 * up) + round(21 * slide))
    d.line((x + 25, y + 70, x + 47, y + 89, *wrist), fill="#f0ddab", width=16, joint="curve")
    d.ellipse((wrist[0] - 8, wrist[1] - 7, wrist[0] + 8, wrist[1] + 7), fill=skin, outline=ink)
    d.ellipse((x - 39, y - 42, x + 42, y + 42), fill=skin, outline=ink, width=3)
    d.arc((x - 36, y - 39, x + 37, y + 38), 197, 302, fill="#edbc8d", width=5)
    d.ellipse((x - 45, y - 1, x - 29, y + 16), fill="#d29a74", outline=ink, width=2)
    down = 4 * ease((t - 2) / 0.6) if shot == 3 else -3 * ease(t / 2)
    for eye in (x - 5, x + 25):
        d.ellipse((eye, y + down, eye + 7, y + 8 + down), fill="#3c2927")
    d.arc((x + 9, y + 14, x + 24, y + 25), 8, 148, fill=ink, width=2)


def tag(d, x, y, width=113, *, facing=True):
    d.rounded_rectangle((x, y, x + width, y + 39), radius=5,
                        fill="#dfb77b" if facing else "#896245", outline="#523f34", width=3)
    if facing and width >= 88:
        d.text((x + width / 2, y + 19), "六點取件", font=FONT, anchor="mm", fill="#453437")


def old_keeper(d, t):
    progress = ease((t - 0.6) / 1.05)
    wrist = (98 + round(65 * progress), 428 - round(19 * sin(pi * progress)))
    d.ellipse((19, 301, 99, 389), fill="#986c5c", outline="#473b3a", width=3)
    d.arc((21, 303, 97, 389), 174, 366, fill="#d7cdc2", width=10)
    d.polygon([(0, 480), (22, 372), (91, 377), (113, 466)], fill="#615750", outline="#3a3539", width=3)
    d.line((51, 394, 75, 418, *wrist), fill="#76665c", width=19, joint="curve")
    d.ellipse((wrist[0] - 8, wrist[1] - 7, wrist[0] + 10, wrist[1] + 8), fill="#c39a79")
    width = 24 + round(90 * abs(cos(pi * progress)))
    tag(d, 166 + (114 - width) // 2, 406, width, facing=progress >= 0.5)


def frame(shot, index, fps, look=None):
    memory = shot == 2
    t = index / fps
    image = background_for(memory, look).copy()
    d = ImageDraw.Draw(image)
    ticks = max(0, int(t + 0.4)) if shot == 3 else 0
    clock(d, (17 + ticks) * pi / 30, memory)
    if memory:
        old_keeper(d, t)
    else:
        child(d, t, shot)
        if shot == 3:
            tag(d, 163 + round(24 * ease((t - 1.35) / 0.8)), 408)
        else:
            tag(d, 163, 408, facing=False)
    zoom = round(8 * ease(t / 3.7))
    if look:
        zoom = min(WIDTH // 2 - 2, HEIGHT // 2 - 2, zoom + look_zoom(look))
    if zoom:
        image = image.crop((zoom, zoom, WIDTH - zoom, HEIGHT - zoom)).resize(
            (WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    return apply_look(image, look)
