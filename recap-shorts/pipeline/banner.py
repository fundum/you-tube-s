"""On-screen title banner: a rounded colour box with a bold all-caps hook; words wrapped in *asterisks* are
drawn in an accent colour. The colour scheme changes from video to video so the channel doesn't look samey."""
import hashlib
import re
from pathlib import Path

from .common import ROOT

# (box, text, accent): each pairing keeps strong contrast for small phone screens
PALETTES = [
    ("#FFE600", "#000000", "#E0001B"),   # yellow box, black text, red accent
    ("#E0001B", "#FFFFFF", "#FFE600"),   # red box, white text, yellow accent
    ("#00E5FF", "#000000", "#C2007A"),   # cyan box, black text, magenta accent
    ("#FFFFFF", "#000000", "#E0001B"),   # white box, black text, red accent
    ("#FF7A00", "#000000", "#FFFFFF"),   # orange box, black text, white accent
    ("#7CFF00", "#000000", "#C2007A"),   # neon-green box, black text, magenta accent
    ("#111111", "#FFFFFF", "#FFE600"),   # black box, white text, yellow accent
]


def palette_for(key):
    """Same video -> same colours; different videos -> different colours."""
    return PALETTES[int(hashlib.md5(str(key).encode()).hexdigest(), 16) % len(PALETTES)]


def _tokens(text):
    """[(word, accented)], from 'THE *DEAD* WALK' style text."""
    out, accent = [], False
    for raw in re.sub(r"\s+", " ", text.strip()).split(" "):
        start, end = raw.startswith("*"), raw.endswith("*") and len(raw) > 1
        word = raw.strip("*")
        if start:
            accent = True
        if word:
            out.append((word.upper(), accent))
        if end or (start and raw.count("*") == 2):
            accent = False
    if not any(a for _, a in out) and len(out) >= 3:        # no accent given: light up the last word
        out[-1] = (out[-1][0], True)
    return out


def label_tag(text, out, canvas_w, palette, size=58, left=None):
    """Transparent PNG canvas_w wide holding one small tag, e.g. "MISTAKE 2"; returns (path, height).
    Centred, or starting `left` pixels from the left edge."""
    from PIL import Image, ImageDraw, ImageFont
    f = ImageFont.truetype(str(ROOT / "fonts" / "Montserrat-Black.ttf"), size)
    w = ImageDraw.Draw(Image.new("RGB", (8, 8))).textlength(text, font=f)
    box_w = min(canvas_w - 40, int(w + size * 1.2))
    path, h = title_banner(text, out, canvas_w, (palette[0], palette[1], palette[1]), box_w=box_w, max_size=size,
                           max_lines=1, pad=int(size * 0.4))
    if left is not None:
        with Image.open(path) as im:
            tag, moved = im.crop(((canvas_w - box_w) // 2, 0, canvas_w, h)), Image.new("RGBA", (canvas_w, h), (0, 0, 0, 0))
        moved.paste(tag, (left, 0))
        moved.save(path)
    return path, h


def title_banner(text, out, canvas_w, palette, box_w=None, max_size=88, max_lines=2, pad=30, style="box"):
    """Transparent PNG canvas_w wide holding the centred title; returns (path, height).
    style: box (rounded colour box) | strip (colour band across the whole frame) | plain (outlined words, no box)."""
    from PIL import Image, ImageDraw, ImageFont
    box_bg, fg, accent = palette
    box_w = box_w or int(canvas_w * 0.92)
    toks = _tokens(text)
    font_path = str(ROOT / "fonts" / "Montserrat-Black.ttf")
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    for size in range(max_size, 34, -2):                     # biggest size that fits in max_lines
        f = ImageFont.truetype(font_path, size)
        space = probe.textlength(" ", font=f)
        lines, cur, cur_w = [], [], 0.0
        for word, acc in toks:
            w = probe.textlength(word, font=f)
            if cur and cur_w + space + w > box_w - 2 * pad:
                lines.append(cur)
                cur, cur_w = [], 0.0
            cur.append((word, acc, w))
            cur_w += (space if len(cur) > 1 else 0) + w
        lines.append(cur)
        if len(lines) <= max_lines:
            break
    lh = int(size * 1.13)
    box_h = lh * len(lines) + 2 * pad - int(size * 0.13)
    shadow = 10
    img = Image.new("RGBA", (canvas_w, box_h + shadow), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x0 = (canvas_w - box_w) // 2
    stroke = 0
    if style == "plain":
        stroke = max(4, size // 11)
        bright = next((c for c in (accent, box_bg) if c.upper() not in ("#FFFFFF", "#000000", "#111111", "#C2007A")), "#FFE600")
        fg, accent = "#FFFFFF", bright
    elif style == "strip":
        d.rectangle([0, 0, canvas_w, box_h - 1], fill=box_bg)
    else:
        d.rounded_rectangle([x0 + 6, shadow, x0 + box_w + 6, box_h + shadow - 1], radius=26, fill=(0, 0, 0, 150))
        d.rounded_rectangle([x0, 0, x0 + box_w, box_h - 1], radius=26, fill=box_bg)
    y = pad - int(size * 0.06)
    for line in lines:
        line_w = sum(w for _, _, w in line) + space * (len(line) - 1)
        x = (canvas_w - line_w) / 2
        for word, acc, w in line:
            d.text((x, y), word, font=f, fill=accent if acc else fg, stroke_width=stroke, stroke_fill="black")
            x += w + space
        y += lh
    img.save(out)
    return Path(out), img.height
