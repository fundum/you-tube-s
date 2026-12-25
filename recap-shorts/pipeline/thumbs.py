"""Click-worthy thumbnails for full recaps (1280x720) and Shorts (1080x1920).

1. Pull a dozen candidate frames from the film around the plan's key moments.
2. Score them: a big clear face wins, then sharpness and contrast; near-black frames lose.
3. Crop around the face, punch up contrast and colour, darken the edges.
4. Draw 2-6 huge words (key word in an accent colour), a colour badge and, on full recaps, a colour frame.
Colours come from the same palettes as the on-screen title banner, so each video looks different.
"""
import re
import tempfile
from pathlib import Path

from .banner import _tokens, palette_for
from .common import ROOT, run

FONT = ROOT / "fonts" / "Montserrat-Black.ttf"
DARK_OR_WHITE = {"#FFFFFF", "#000000", "#111111"}


def _highlight(palette):
    box, _text, accent = palette
    if accent.upper() not in DARK_OR_WHITE:
        return accent
    return box if box.upper() not in DARK_OR_WHITE else "#FFE600"


def candidate_times(plan, duration, n=12):
    """Seconds in the film worth looking at: the planned thumbnail moment, clip and segment middles."""
    times = []
    t = plan.get("thumbnail_time")
    if isinstance(t, (int, float)) and 0 < t < duration:
        times += [t, t - 1.5, t + 1.5]
    spans = [(s["start"], s["end"]) for s in plan.get("segments", []) if "start" in s and "end" in s]
    spans += [tuple(c[:2]) for c in plan.get("clips", []) if len(c) >= 2]
    for a, b in spans:
        times += [a + (b - a) * f for f in (0.3, 0.6)]
    if not times:
        times = [duration * f for f in (0.15, 0.3, 0.45, 0.6, 0.75)]
    times = [x for x in times if 0.5 < x < duration - 0.5]
    step = max(1, len(times) // n)
    return times[::step][:n] or [duration / 3]


def _score(path):
    """(score, face box or None) for one frame."""
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return -1, None
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mean, std = float(grey.mean()), float(grey.std())
    if mean < 25 or mean > 235:                       # black, white or fade frames
        return -1, None
    sharp = cv2.Laplacian(grey, cv2.CV_64F).var()
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = cascade.detectMultiScale(grey, scaleFactor=1.15, minNeighbors=6,
                                     minSize=(grey.shape[1] // 14, grey.shape[1] // 14))
    face, face_bonus = None, 0.0
    if len(faces):
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
        face = (x / img.shape[1], y / img.shape[0], w / img.shape[1], h / img.shape[0])
        face_bonus = 2.0 + 6.0 * min(0.35, face[2])  # bigger face, better (up to a close-up)
    return face_bonus + min(sharp, 600) / 300 + std / 40, face


def best_frame(film, times, workdir):
    best = (-2, None, None)
    for i, t in enumerate(times):
        p = Path(workdir) / f"cand{i:02d}.png"
        try:
            run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(film), "-frames:v", "1",
                 "-vf", "scale=960:-2", str(p)])
        except Exception:
            continue
        s, face = _score(p)
        if s > best[0]:
            best = (s, p, face)
    return best[1], best[2]


def _cover(img, size, face):
    """Scale to cover `size`, cropping around the face (or the centre)."""
    from PIL import Image
    W, H = size
    k = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
    cx = (face[0] + face[2] / 2) if face else 0.5
    cy = (face[1] + face[3] / 2) if face else 0.45
    x = min(max(0, round(cx * img.width - W / 2)), img.width - W)
    y = min(max(0, round(cy * img.height - H * 0.4)), img.height - H)
    return img.crop((x, y, x + W, y + H))


def _wrap(draw, words, font, max_w):
    lines, cur = [], []
    for w in words:
        if cur and draw.textlength(" ".join(x for x, _ in cur + [w]), font=font) > max_w:
            lines.append(cur)
            cur = []
        cur.append(w)
    return lines + ([cur] if cur else [])


def design(frame, face, text, out, size, palette, badge="", border=False, max_lines=2):
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont
    W, H = size
    img = Image.open(frame).convert("RGB")
    img = _cover(img, size, face)
    img = ImageEnhance.Contrast(img).enhance(1.22)
    img = ImageEnhance.Color(img).enhance(1.3)
    img = ImageEnhance.Sharpness(img).enhance(1.4)

    # darker band at the bottom (where the words go) + soft dark edges
    band = Image.new("L", size, 0)
    d = ImageDraw.Draw(band)
    top = 0.45 if W > H else 0.5
    for y in range(H):
        d.line([(0, y), (W, y)], fill=int(220 * max(0.0, (y / H - top) / (1 - top)) ** 1.2))
    edges = Image.new("L", size, 0)
    ImageDraw.Draw(edges).rectangle([0, 0, W, H], outline=170, width=max(W, H) // 9)
    edges = edges.filter(ImageFilter.GaussianBlur(max(W, H) // 14))
    img = Image.composite(Image.new("RGB", size, "black"), img, ImageChops.lighter(band, edges))

    draw = ImageDraw.Draw(img)
    words = _tokens(text)[:6] or [("WATCH", True)]
    margin = round(W * 0.05)
    hl = _highlight(palette)
    for fs in range(round(H * (0.2 if W > H else 0.085)), 30, -4):  # biggest size that fits
        font = ImageFont.truetype(str(FONT), fs)
        lines = _wrap(draw, words, font, W - 2 * margin)
        if len(lines) <= max_lines:
            break
    lh = round(fs * 1.06)
    bottom = H - (round(H * 0.06) if W > H else round(H * 0.2))   # Shorts: clear of the like/comment bar
    y = bottom - lh * len(lines)
    stroke = max(5, fs // 11)
    for line in lines:
        widths = [draw.textlength(w, font=font) for w, _ in line]
        space = draw.textlength(" ", font=font)
        x = margin if W > H else round((W - (sum(widths) + space * (len(line) - 1))) / 2)
        for (w, acc), ww in zip(line, widths):
            draw.text((x + stroke, y + stroke), w, font=font, fill="black", stroke_width=stroke, stroke_fill="black")
            draw.text((x, y), w, font=font, fill=hl if acc else "white", stroke_width=stroke, stroke_fill="black")
            x += ww + space
        y += lh

    if badge:
        box, txt, _ = palette
        bf = ImageFont.truetype(str(FONT), round(H * (0.055 if W > H else 0.03)))
        bw = draw.textlength(badge, font=bf)
        pad = round(bf.size * 0.45)
        bx, by = margin, round(H * (0.06 if W > H else 0.1))
        draw.rounded_rectangle([bx + 6, by + 6, bx + bw + 2 * pad + 6, by + bf.size + 2 * pad + 6],
                               radius=pad, fill="black")
        draw.rounded_rectangle([bx, by, bx + bw + 2 * pad, by + bf.size + 2 * pad], radius=pad, fill=box,
                               outline="white" if box.upper() in DARK_OR_WHITE else None, width=3)
        draw.text((bx + pad, by + pad - round(bf.size * 0.08)), badge, font=bf, fill=txt)
    if border:
        bw = round(W * 0.012)
        draw.rectangle([bw // 2, bw // 2, W - bw // 2, H - bw // 2], outline=palette[0]
                       if palette[0].upper() not in DARK_OR_WHITE else hl, width=bw)
    out = Path(out)
    img.save(out, "JPEG", quality=90, optimize=True)
    if out.stat().st_size > 1_900_000:              # YouTube's limit is 2 MB
        img.save(out, "JPEG", quality=78, optimize=True)
    return out


def words_for(plan, limit=5):
    """Thumbnail words: the plan's thumbnail_text, else its on-screen hook, else its title."""
    text = plan.get("thumbnail_text") or plan.get("hook") or plan.get("title", "")
    text = re.sub(r"#\w+", "", text)
    text = re.sub(r"^\s*POV:\s*", "", text, flags=re.I)
    return " ".join(text.split()[:limit])


def make_thumbnail(film, duration, plan, out, kind, key):
    """kind: long -> 1280x720 with border; recap / edit -> 1080x1920."""
    long = kind == "long"
    size = (1280, 720) if long else (1080, 1920)
    badge = {"long": "FULL MOVIE RECAP", "recap": "EXPLAINED", "edit": "BEST SCENE"}.get(kind, "")
    with tempfile.TemporaryDirectory() as tmp:
        frame, face = best_frame(film, candidate_times(plan, duration), tmp)
        if frame is None:
            raise RuntimeError("no usable frame for the thumbnail")
        return design(frame, face, words_for(plan, 6), out, size, palette_for(key),
                      badge=badge, border=long, max_lines=2 if long else 3)
