"""Click-worthy thumbnails for full recaps (1280x720) and Shorts (1080x1920), made from real frames of the film.

1. The planner (Gemini) writes the words and picks the style that fits the story (THUMB_RULES below).
2. A dozen candidate frames come from the plan's key moments; Gemini picks the best one (vision.py), or a local
   score (face, sharpness, contrast) does when Gemini can't be reached.
3. No clear frame? The film's original poster is used instead (poster.py, public-domain posters only).
4. Gemini finds what to zoom in on or circle, and the chosen style is drawn:
   curiosity  giant words, yellow key word, red circle and arrow, yellow year badge
   face       the same, zoomed in tight on a face, no arrow
   editorial  tilted photo print on cream paper, serif headline, year in dark red
   magazine   big masthead word, the person cut out and popping out of a coloured box
"""
import hashlib
import math
import os
import random
import re
import tempfile
from pathlib import Path

from .common import ROOT, run

THUMB_RULES = """- "thumbnail_options": five different thumbnail titles, each built on another strange fact, secret or danger in the
  story. "thumbnail_text": the one of them most people would click, in ALL CAPS. Use as many words as it needs (the
  lettering shrinks to fit), but no word that adds nothing. Title and thumbnail are a CURIOSITY PAIR: together
  they raise one burning question that only the video answers. The thumbnail never repeats the title; it adds the
  surprising, emotional or "wait, what?" part (no year; the year gets its own badge). A short question or exclamation
  works well. Wrap the ONE most striking word in asterisks for yellow emphasis, e.g. title "He Stole a Dead Man's
  Car" -> thumbnail "SHE *KNOWS*"; title "She Married a Stranger" -> "CHECK THE *CLOCK*". Say what
  is strange in THIS story: a person and the impossible, wrong or secret thing about them ("HE *SOLVED* HIS OWN MURDER",
  "SHE *KNOWS* HIM"). Never a mood that fits any film ("EVIL LIVES HERE", "BOUND BY MURDER", "DARK SECRETS"). Honest:
  never promise something the video does not show.
- "thumbnail_style": the thumbnail look that fits THIS story best:
  "curiosity" = an odd object, a clue, a mystery or a threat (giant words + red circle);
  "face" = the story is about a person and their emotion (tight close-up of a face);
  "editorial" = calm, nostalgic, romantic or sad story (vintage photo print, serif headline);
  "magazine" = the story centres on ONE character who is surely clearly filmed (magazine cover: bold masthead word,
  the person popping out of a coloured frame).
- "thumbnail_masthead": ONE bold word for a magazine-cover masthead (a name or the theme, e.g. "KILLER", "KITTY",
  "GUILTY"); max 10 letters.
- "thumbnail_focus": 1-4 words naming the single most intriguing THING a viewer would see in the footage and wonder
  about (e.g. "the clock tower", "the woman's knife", "the car"); the thumbnail circles it in red."""
THUMB_FIELDS = """  "thumbnail_options": ["...", "...", "...", "...", "..."], "thumbnail_text": "THE MOST *CLICKABLE* ONE",
  "thumbnail_style": "curiosity, face, editorial or magazine",
  "thumbnail_masthead": "ONE WORD",
  "thumbnail_focus": "the thing to circle",
"""

BLACK = ROOT / "fonts" / "Montserrat-Black.ttf"
SERIF = ROOT / "fonts" / "PlayfairDisplay-Variable.ttf"
STYLES = ("curiosity", "face", "editorial", "magazine")
BADGE, RED, YELLOW, WHITE = (255, 200, 60), (235, 30, 35), (255, 224, 0), (255, 255, 255)
ACCENTS = [(170, 30, 32), (28, 70, 110), (32, 92, 62), (92, 44, 112), (150, 78, 20)]


# --------------------------------------------------------------------------- choosing the picture
def candidate_times(plan, duration, n=12):
    """Seconds in the film worth looking at: the planned thumbnail moment, clip and segment middles."""
    times = []
    t = plan.get("thumbnail_time")
    if isinstance(t, (int, float)) and 0 < t < duration:
        times += [t, t - 1.5, t + 1.5]
    spans = [(s["start"], s["end"]) for s in plan.get("segments", []) if "start" in s and "end" in s]
    spans += [tuple(c[:2]) for s in plan.get("segments", []) for c in s.get("clips", [])[:1]]
    spans += [tuple(c[:2]) for c in plan.get("clips", []) if len(c) >= 2]
    few = len(spans) * 2 < n
    for a, b in spans:
        times += [a + (b - a) * f for f in ((0.15, 0.4, 0.65, 0.9) if few else (0.3, 0.6))]
    if not times:
        times = [duration * f for f in (0.15, 0.3, 0.45, 0.6, 0.75)]
    times = [x for x in times if 0.5 < x < duration - 0.5]
    if len(times) <= n:
        return times or [duration / 3]
    keep = times[:3] if isinstance(t, (int, float)) else []
    rest = times[len(keep):]
    return keep + [rest[int(i * len(rest) / (n - len(keep)))] for i in range(n - len(keep))]


def _score(path):
    """(score, face box as x0, y0, x1, y1 fractions or None) for one frame, without Gemini."""
    import cv2
    img = cv2.imread(str(path))
    if img is None:
        return -1, None
    k = 960 / img.shape[1]
    grey = cv2.cvtColor(cv2.resize(img, None, fx=k, fy=k), cv2.COLOR_BGR2GRAY)
    mean, std = float(grey.mean()), float(grey.std())
    if mean < 25 or mean > 235:                       # black, white or fade frames
        return -1, None
    sharp = cv2.Laplacian(grey, cv2.CV_64F).var()
    cascade = cv2.CascadeClassifier(str(ROOT / "models" / "haarcascade_frontalface_default.xml"))
    faces = cascade.detectMultiScale(grey, scaleFactor=1.15, minNeighbors=6,
                                     minSize=(grey.shape[1] // 14, grey.shape[1] // 14))
    face, face_bonus = None, 0.0
    if len(faces):
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
        H, W = grey.shape
        face = (x / W, y / H, (x + w) / W, (y + h) / H)
        face_bonus = 2.0 + 6.0 * min(0.35, w / W)     # bigger face, better (up to a close-up)
    return face_bonus + min(sharp, 600) / 300 + std / 40, face


def frames(film, times, folder):
    import cv2
    out = []
    for i, t in enumerate(times):
        p = Path(folder) / f"cand{i:02d}.png"
        try:
            run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(film), "-frames:v", "1", str(p)])
            if p.exists():
                cv2.imwrite(str(p), _trim(cv2.imread(str(p))))
                out.append(p)
        except Exception:
            continue
    return out


def choose(cands, story, hook, cfg):
    """(frame or None, face box, is it clear enough to use?)"""
    if not cands:
        return None, None, False
    from .vision import pick_frame
    try:
        picked = pick_frame(cands, story, hook, cfg)
    except Exception as e:
        print(f"[thumb] Gemini could not look at the frames ({str(e)[:120]})")
        picked = None
    if picked:
        i, score = picked
        return cands[i], _score(cands[i])[1], score >= float((cfg.get("thumbnail") or {}).get("min_score", 6))
    scored = [(*_score(c), c) for c in cands]
    s, face, best = max(scored, key=lambda x: x[0])
    return best, face, s >= 2.0


class _PixelShuffle:
    """The network's last step, 16 channels -> a 4x bigger picture. OpenCV's own version cannot be built from this model
    ("blocksize is required"), so it is supplied here."""
    def __init__(self, params, blobs):
        pass

    def getMemoryShapes(self, inputs):
        n, c, h, w = inputs[0]
        r = int(round(c ** 0.5))
        return [[n, 1, h * r, w * r]]

    def forward(self, inputs):
        n, c, h, w = inputs[0].shape
        r = int(round(c ** 0.5))
        return [inputs[0].reshape(n, r, r, h, w).transpose(0, 3, 1, 4, 2).reshape(n, 1, h * r, w * r)]


def _upscale(y):
    """A grey picture (uint8), 4x bigger, by FSRCNN."""
    import cv2
    import numpy as np
    cv2.dnn_registerLayer("DepthToSpace", _PixelShuffle)
    try:
        net = cv2.dnn.readNetFromTensorflow(str(ROOT / "models" / "FSRCNN_x4.pb"))
        net.setInput(cv2.dnn.blobFromImage(y, 1 / 255.0))
        big = net.forward().reshape(y.shape[0] * 4, y.shape[1] * 4)
    finally:
        cv2.dnn_unregisterLayer("DepthToSpace")
    return (np.clip(big, 0, 1) * 255).astype("uint8")


def _trim(img):
    """Without the film's own black borders (old films are often scanned with them)."""
    import cv2
    grey = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    h, w = grey.shape

    def edge(lines, limit):                           # how many lines from this side are black
        n = 0
        while n < limit and lines[n] < 14:
            n += 1
        return n + 3 if n else 0
    rows, cols = grey.max(axis=1) * 0.5 + grey.mean(axis=1) * 0.5, grey.max(axis=0) * 0.5 + grey.mean(axis=0) * 0.5
    a, b = edge(rows, h // 7), edge(rows[::-1], h // 7)
    c, d = edge(cols, w // 7), edge(cols[::-1], w // 7)
    return img[a:h - b, c:w - d].copy()


def hd(path, target):
    """The frame cleaned up and, when it is small, upscaled 4x with a small neural net (FSRCNN)."""
    from PIL import Image
    try:
        import cv2
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        h, w = img.shape[:2]
        need = max(target[0] / w, target[1] / h) * 1.6                # room to zoom in on the subject
        img = cv2.fastNlMeansDenoisingColored(img, None, 4, 4, 7, 21)
        if need > 1.15 and max(w, h) <= 1600:
            if max(w, h) > 1000:
                k = 1000 / max(w, h)
                img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            y, cr, cb = cv2.split(cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb))
            big = _upscale(y)
            size = (big.shape[1], big.shape[0])
            img = cv2.cvtColor(cv2.merge([big] + [cv2.resize(c, size, interpolation=cv2.INTER_CUBIC) for c in (cr, cb)]),
                               cv2.COLOR_YCrCb2BGR)
        light, a, b = cv2.split(cv2.cvtColor(img, cv2.COLOR_BGR2LAB))
        light = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(light)
        img = cv2.cvtColor(cv2.merge((light, a, b)), cv2.COLOR_LAB2BGR)
        img = cv2.addWeighted(img, 1.3, cv2.GaussianBlur(img, (0, 0), 2.0), -0.3, 0)
        return Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    except Exception as e:
        print(f"[thumb] HD clean-up skipped ({str(e)[:120]})")
        return Image.open(path).convert("RGB")


def cutout(img):
    """The main person cut out (RGBA), or None when the mask looks unreliable: a bad cut-out is worse than none."""
    try:
        # kept next to the Whisper model, so the GitHub runs cache it with that
        os.environ.setdefault("U2NET_HOME", str(Path.home() / ".cache" / "huggingface" / "u2net"))
        import cv2
        import numpy as np
        from rembg import new_session, remove
        rgba = remove(img.convert("RGB"), session=new_session("u2net_human_seg"), post_process_mask=True)
        alpha = np.asarray(rgba.split()[3]) > 128
        parts = cv2.connectedComponentsWithStats(alpha.astype("uint8"))[2][1:]
        big = sum(1 for s in parts if s[cv2.CC_STAT_AREA] > alpha.size * 0.01)
        if not 0.06 <= alpha.mean() <= 0.70 or big > 3:
            print(f"[thumb] cut-out rejected (covers {alpha.mean():.0%}, {big} pieces)")
            return None
        if alpha[:3].any(axis=0).mean() > 0.04:       # the head runs out of the picture: it would end in a flat edge
            print("[thumb] cut-out rejected (cut off at the top)")
            return None
        return rgba
    except Exception as e:
        print(f"[thumb] no cut-out ({str(e)[:120]})")
        return None


# --------------------------------------------------------------------------- drawing helpers
def _font(size):
    from PIL import ImageFont
    return ImageFont.truetype(str(BLACK), size)


def _serif(size):
    from PIL import ImageFont
    font = ImageFont.truetype(str(SERIF), size)
    try:
        font.set_variation_by_name("Black")
    except Exception:
        pass
    return font


def _lines(d, text, font, max_w):
    """'*starred*' text wrapped into lines of (word, emphasised) pairs."""
    toks = [(w.strip("*"), w.startswith("*") or w.endswith("*")) for w in text.split() if w.strip("*")]
    if toks and not any(e for _, e in toks):          # nothing marked: emphasise the last word
        toks[-1] = (toks[-1][0], True)
    out, cur = [], []
    for tok in toks:
        if cur and d.textlength(" ".join(t for t, _ in cur + [tok]), font=font) > max_w:
            out.append(cur)
            cur = []
        cur.append(tok)
    return out + ([cur] if cur else [])


def _fit(d, text, make, start, max_w, max_lines, smallest=34):
    """Biggest font whose wrapped lines fit: (font, size, lines)."""
    size = start
    while True:
        font = make(size)
        lines = _lines(d, text, font, max_w)
        wide = max((d.textlength(" ".join(w for w, _ in ln), font=font) for ln in lines), default=0)
        if (len(lines) <= max_lines and wide <= max_w) or size <= smallest:
            return font, size, lines
        size = int(size * 0.92)


def _rows(text, usual):
    """(lines allowed, size factor): longer titles get more, smaller lines, so the words take the same space."""
    n = len(text.split())
    rows = usual + (n > 5) + (n > 8)
    return rows, usual / rows


def _draw_line(d, x, y, line, font, colour, key_colour, stroke=0, shadow=0):
    for word, key in line:
        if shadow:
            d.text((x + shadow, y + shadow), word, font=font, fill="black", stroke_width=stroke, stroke_fill="black")
        d.text((x, y), word, font=font, fill=key_colour if key else colour, stroke_width=stroke, stroke_fill="black")
        x += d.textlength(word + " ", font=font)


def _width(d, line, font):
    return d.textlength(" ".join(w for w, _ in line), font=font)


def _badge(d, text, font, x, y, centre=False):
    """Yellow rounded badge (the film's year); returns its height."""
    bx = d.textbbox((0, 0), text, font=font)
    pad = int((bx[3] - bx[1]) * 0.32)
    w, h = bx[2] - bx[0] + 2 * pad, bx[3] - bx[1] + 2 * pad
    x = int(x - w / 2) if centre else x
    d.rounded_rectangle([x + 6, y + 6, x + w + 6, y + h + 6], radius=pad, fill="black")
    d.rounded_rectangle([x, y, x + w, y + h], radius=pad, fill=BADGE)
    d.text((x + pad - bx[0], y + pad - bx[1]), text, font=font, fill=(15, 12, 8))
    return h


def _tag(d, text, W, H, size):
    """Small dark tag in the top right corner, e.g. CASE FILE (YouTube's duration stamp sits bottom right)."""
    if not text:
        return
    font = _font(size)
    bx = d.textbbox((0, 0), text, font=font)
    pad = int(size * 0.45)
    w, h = bx[2] - bx[0] + 2 * pad, bx[3] - bx[1] + 2 * pad
    x1, y0 = W - int(W * 0.025), int(H * 0.04)
    d.rounded_rectangle([x1 - w, y0, x1, y0 + h], radius=pad, fill=(18, 14, 10), outline=BADGE, width=max(2, size // 9))
    d.text((x1 - w + pad - bx[0], y0 + pad - bx[1]), text, font=font, fill=BADGE)


def _crop_to(img, size, focus, target, span, room=False):
    """Crop and scale to `size` with the focus box centred at `target` (fractions), zooming in at most 2x so it spans
    about `span` of the width. Returns the image and the box in output pixels (or None).
    room: the words need the space beside the subject, so the target counts more than filling the canvas."""
    from PIL import Image, ImageDraw, ImageFilter
    W, H = size
    w, h = img.size
    k = max(W / w, H / h)
    if focus:
        k *= min(2.0, max(1.0, span * W / max(1.0, (focus[2] - focus[0]) * w * k)))
        cx, cy = (focus[0] + focus[2]) / 2 * w * k, (focus[1] + focus[3]) / 2 * h * k
    else:
        cx, cy = w * k / 2, h * k * 0.42
    sw, sh = max(W, round(w * k)), max(H, round(h * k))
    left = int(min(max(cx - target[0] * W, 0), sw - W))
    top = int(min(max(cy - target[1] * H, 0), sh - H))
    big = img.resize((sw, sh), Image.LANCZOS)
    if room and focus:                                # the subject sits too far left / too high: push the picture over
        left, top = min(left, int(cx - (target[0] - 0.04) * W)), min(top, int(cy - (target[1] - 0.04) * H))
    out = big.crop((max(0, left), max(0, top), left + W, top + H))
    if left < 0 or top < 0:                           # the gap is filled with a dark blur of the picture itself
        back = big.resize((W, H)).filter(ImageFilter.GaussianBlur(min(W, H) // 12)).point(lambda v: int(v * 0.35))
        soft = Image.new("L", out.size, 255)
        sd, f = ImageDraw.Draw(soft), int(min(W, H) * 0.16)
        for i in range(f):
            v = int(255 * i / f)
            if left < 0:
                sd.line([(i, i if top < 0 else 0), (i, out.height)], fill=v)
            if top < 0:
                sd.line([(i if left < 0 else 0, i), (out.width, i)], fill=v)
        back.paste(out, (max(0, -left), max(0, -top)), soft)
        out = back
    box = (focus[0] * sw - left, focus[1] * sh - top, focus[2] * sw - left, focus[3] * sh - top) if focus else None
    return out, box


def _paper(size, base=(246, 241, 232), edge=(228, 218, 200)):
    from PIL import Image, ImageFilter
    paper = Image.new("RGB", size, base)
    grad = Image.linear_gradient("L").rotate(90).resize(size)
    paper = Image.composite(Image.new("RGB", size, edge), paper, grad.point(lambda v: int(v * 0.5)))
    noise = Image.effect_noise(size, 22).convert("RGB")
    return Image.blend(paper, noise, 0.05).filter(ImageFilter.GaussianBlur(0.6))


def _print(photo, border, angle, lip=3):
    """The picture as a white-bordered, slightly tilted photo print with a soft shadow: (print, shadow)."""
    from PIL import Image, ImageFilter, ImageOps
    p = ImageOps.expand(photo, border=border, fill=(250, 247, 240))
    p = ImageOps.expand(p, border=(0, 0, 0, border * lip), fill=(250, 247, 240)) if lip else p
    rot = p.convert("RGBA").rotate(angle, resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rot.size, (0, 0, 0, 0))
    shadow.putalpha(rot.split()[3].point(lambda a: int(a * 0.45)))
    return rot, shadow.filter(ImageFilter.GaussianBlur(15))


def _ring(d, box, W, H, width):
    """Red ring around the box (black edge for contrast): centre x, centre y, radius."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    r = min(max(x1 - x0, y1 - y0) / 2 * 1.25 + width, min(W, H) * (0.40 if W > H else 0.36))
    for extra, colour in ((width // 2 + 3, "black"), (0, RED)):
        e = extra / 2
        d.ellipse([cx - r - e, cy - r - e, cx + r + e, cy + r + e], outline=colour, width=width + extra)
    return cx, cy, r


def _arrow(d, start, end, width):
    (x0, y0), (x1, y1) = start, end
    ang = math.atan2(y1 - y0, x1 - x0)
    head = width * 2.6
    bx, by = x1 - head * math.cos(ang), y1 - head * math.sin(ang)
    side = [(bx + head * 0.75 * math.cos(ang + s * math.pi / 2), by + head * 0.75 * math.sin(ang + s * math.pi / 2))
            for s in (1, -1)]
    for extra, colour in ((6, "black"), (0, RED)):
        d.line([(x0, y0), (bx, by)], fill=colour, width=width + extra)
        d.polygon([(x1 + extra * math.cos(ang), y1 + extra * math.sin(ang)), *side], fill=colour)


# --------------------------------------------------------------------------- the styles
def _punch(img):
    """Auto-contrast, richer colour, slight warmth, sharpening and a vignette."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
    W, H = img.size
    img = ImageOps.autocontrast(img, cutoff=1)
    img = ImageEnhance.Color(ImageEnhance.Contrast(img).enhance(1.22)).enhance(1.35)
    warm = ImageOps.colorize(ImageOps.grayscale(img), black=(10, 6, 2), white=(255, 236, 200))
    img = ImageEnhance.Brightness(Image.blend(img, warm, 0.16)).enhance(1.05)
    img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=110, threshold=3))
    vign = Image.new("L", img.size, 0)
    ImageDraw.Draw(vign).ellipse([-W * 0.2, -H * 0.2, W * 1.2, H * 1.2], fill=255)
    return Image.composite(img, Image.new("RGB", img.size, "black"), vign.filter(ImageFilter.GaussianBlur(min(W, H) // 5)))


def _left_fade(img, share=0.62):
    from PIL import Image, ImageDraw
    W, H = img.size
    fade = Image.new("L", img.size, 0)
    fd = ImageDraw.Draw(fade)
    for x in range(W):
        fd.line([(x, 0), (x, H)], fill=int(240 * max(0.0, 1 - x / (W * share)) ** 1.3))
    return Image.composite(Image.new("RGB", img.size, "black"), img, fade)


def _words_left(d, t, W, H):
    """Year badge + giant outlined words in the left half: (right edge, middle y) for the arrow to start from."""
    margin = int(W * 0.05)
    font, fs, lines = _fit(d, t["text"], _font, int(H * 0.2 * _rows(t["text"], 3)[1]), int(W * 0.5), _rows(t["text"], 3)[0])
    lh = int(fs * 1.05)
    y = top = max(int(H * 0.30), (H - lh * len(lines)) // 2 + int(H * 0.08))
    if t["year"]:
        yf = _font(int(H * 0.11))
        _badge(d, t["year"], yf, margin, y - int(H * 0.215))
    for line in lines:
        _draw_line(d, margin, y, line, font, WHITE, YELLOW, stroke=max(4, fs // 12), shadow=max(4, fs // 14))
        y += lh
    return margin + max(_width(d, ln, font) for ln in lines), top + lh * len(lines) / 2


def _header_box(d, t, W, H, y0, key=(230, 20, 180), max_lines=3, start=0.105):
    """White box with the words (vertical layouts); returns its bottom."""
    margin, pad = int(W * 0.06), int(W * 0.035)
    rows, k = _rows(t["text"], max_lines)
    font, fs, lines = _fit(d, t["text"], _font, int(W * start * k), W - 2 * margin - 2 * pad, rows)
    lh = int(fs * 1.15)
    bottom = y0 + lh * len(lines) + 2 * pad
    d.rectangle([margin + 10, y0 + 10, W - margin + 10, bottom + 10], fill="black")
    d.rectangle([margin, y0, W - margin, bottom], fill="white")
    y = y0 + pad
    for line in lines:
        _draw_line(d, (W - _width(d, line, font)) / 2, y, line, font, (16, 16, 16), key)
        y += lh
    return bottom


def draw_photo(src, focus, circle, t, size):
    """curiosity / face"""
    from PIL import ImageDraw
    W, H = size
    face = t["style"] == "face"
    if W > H:
        img, box = _crop_to(src, size, focus, (0.75, 0.50) if face else (0.76, 0.52), 0.34 if face else 0.26, room=True)
        img = _left_fade(_punch(img))
        d = ImageDraw.Draw(img)
        if box and circle:
            ring = max(8, int(H * 0.018))
            cx, cy, r = _ring(d, box, W, H, ring)
        right, mid = _words_left(d, t, W, H)
        if box and circle and not face:
            sx, dist = right + W * 0.025, math.hypot(cx - right - W * 0.025, cy - mid)
            if cx > sx and dist - r > W * 0.08:       # room for an arrow from the words to the ring
                k = (r + ring * 1.5) / dist
                _arrow(d, (sx, mid), (cx - (cx - sx) * k, cy - (cy - mid) * k), max(8, int(H * 0.02)))
        _tag(d, t["tag"], W, H, int(H * 0.04))
        return img
    img, box = _crop_to(src, size, focus, (0.5, 0.54), 0.6 if face else 0.5, room=True)
    img = _punch(img)
    d = ImageDraw.Draw(img)
    if box and circle:
        _ring(d, box, W, H, max(10, int(W * 0.018)))
    _header_box(d, t, W, H, int(H * 0.11))
    if t["year"]:
        _badge(d, t["year"], _font(int(W * 0.12)), W / 2, int(H * 0.76), centre=True)
    _tag(d, t["tag"], W, H, int(W * 0.034))
    return img


def draw_editorial(src, focus, circle, t, size):
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps
    W, H = size
    wide = W > H
    canvas = _paper(size, (236, 224, 198), (214, 196, 160)).convert("RGBA")
    d = ImageDraw.Draw(canvas)
    ink, red = (34, 26, 18), (150, 40, 30)
    margin = int(W * (0.06 if wide else 0.08))
    y = int(H * (0.12 if wide else 0.08))
    if t["year"]:
        yf = _serif(int(H * (0.085 if wide else 0.05)))
        d.text((margin, y), t["year"], font=yf, fill=red)
        y = d.textbbox((margin, y), t["year"], font=yf)[3] + int(H * 0.02)
        d.line([(margin, y), (margin + int(W * (0.12 if wide else 0.2)), y)], fill=red, width=max(4, W // 250))
        y += int(H * 0.035)
    rows, k = _rows(t["text"], 4 if wide else 3)
    title = " ".join(w.capitalize() if w[:1] != "*" else "*" + w[1:].capitalize() for w in t["text"].split())
    font, fs, lines = _fit(d, title, _serif, int(H * (0.13 if wide else 0.06) * k),
                           int(W * 0.38) if wide else W - 2 * margin, rows)
    for line in lines:
        _draw_line(d, margin, y, line, font, ink, red)
        y += int(fs * 1.12)
    if wide:
        pw, ph = int(W * 0.46), int(H * 0.66)
    else:
        top = y + int(H * 0.03)
        pw, ph = int(W * 0.80), max(int(H * 0.3), min(int(H * 0.5), int(H * 0.86) - top))
    photo, _ = _crop_to(src, (pw, ph), focus, (0.5, 0.45), 0.4 if wide else 0.5)
    photo = ImageEnhance.Color(ImageOps.autocontrast(photo, cutoff=1)).enhance(0.85)
    sepia = ImageOps.colorize(ImageOps.grayscale(photo), black=(30, 20, 10), white=(250, 238, 214))
    rot, shadow = _print(Image.blend(photo, sepia, 0.35), int(W * (0.014 if wide else 0.022)),
                         random.Random(t["key"]).uniform(-4.5, -2.0))
    x0, y0 = (W - rot.width - int(W * 0.04), (H - rot.height) // 2) if wide else ((W - rot.width) // 2, top)
    canvas.alpha_composite(shadow, (x0 + 12, y0 + 16))
    canvas.alpha_composite(rot, (x0, y0))
    d = ImageDraw.Draw(canvas)
    d.text((margin, H - int(H * (0.11 if wide else 0.05))), t["tag"], font=_font(int(min(W, H) * 0.034)), fill=(110, 90, 60))
    return canvas.convert("RGB")


def draw_magazine(src, focus, circle, t, size):
    from PIL import Image, ImageDraw, ImageEnhance
    W, H = size
    wide = W > H
    accent = ACCENTS[int(hashlib.md5(t["key"].encode()).hexdigest(), 16) % len(ACCENTS)]
    dark = tuple(int(c * 0.75) for c in accent)
    canvas = _paper(size).convert("RGBA")
    d = ImageDraw.Draw(canvas)

    def grade(im):
        return ImageEnhance.Color(ImageEnhance.Contrast(im).enhance(1.12)).enhance(1.15)
    bx0, bx1, by1 = (int(W * 0.47), int(W * 0.96), H + 40) if wide else (int(W * 0.07), int(W * 0.93), int(H * 0.79))
    by0 = int(H * (0.36 if wide else 0.27))
    d.rounded_rectangle([bx0 + 8, by0 + 10, bx1 + 8, by1 + 8], radius=int(min(W, H) * 0.05), fill=(60, 50, 40, 255))
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(min(W, H) * 0.05), fill=accent)
    bcx, top = (bx0 + bx1) // 2, int(H * (0.045 if wide else 0.07))
    mast, size_ = t["masthead"], int(H * (0.30 if wide else 0.13))
    mast_bottom = top + int(H * 0.1)
    if mast:                                          # before the person, so the head overlaps it
        while size_ > 30 and d.textlength(mast, font=_serif(size_)) > (bx1 - bx0) * 1.02:
            size_ = int(size_ * 0.92)
        mb = d.textbbox((0, 0), mast, font=_serif(size_))
        d.text((bcx - (mb[2] - mb[0]) // 2 - mb[0], top - mb[1]), mast, font=_serif(size_), fill=dark)
        mast_bottom = top + mb[3] - mb[1]
    work = src.copy()
    work.thumbnail((1600, 1600))
    cut = cutout(work)
    if cut is not None:
        sb = cut.split()[3].getbbox()
        subj = cut.crop(sb)
        head_top = mast_bottom - int(H * (0.10 if wide else 0.045))
        bottom = H if wide else by1
        k = (bottom - head_top) / subj.height
        if wide and focus:                            # size from the face: about a fifth of the height
            k = min(max(k, H * 0.20 / max(1.0, (focus[3] - focus[1]) * work.height)), k * 1.25)
        k = min(k, (bx1 - bx0) * 1.15 / subj.width)
        subj = subj.resize((max(1, int(subj.width * k)), max(1, int(subj.height * k))), Image.LANCZOS)
        rgb = grade(subj.convert("RGB"))
        rgb.putalpha(subj.split()[3])
        x = bcx - subj.width // 2
        if focus:
            x = int(bcx - ((focus[0] + focus[2]) / 2 * work.width - sb[0]) * k)
        x = max(int(W * 0.40) if wide else 0, min(x, W - subj.width)) if subj.width < W else (W - subj.width) // 2
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        layer.paste(rgb, (x, max(head_top, bottom - subj.height)), rgb)
        canvas.alpha_composite(layer)
    else:                                             # no clean cut-out: the photo inside the box
        m = int(min(W, H) * 0.04)
        pw, ph = bx1 - bx0 - 2 * m, min(by1, H) - by0 - 2 * m
        photo = grade(_crop_to(src, (pw, ph), focus, (0.5, 0.45), 0.5)[0])
        mask = Image.new("L", photo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw, ph], radius=m, fill=255)
        canvas.paste(photo, (bx0 + m, by0 + m), mask)
    d = ImageDraw.Draw(canvas)
    if not wide:
        _header_box(d, t, W, H, int(H * 0.81), key=accent, max_lines=2, start=0.085)
        if t["year"]:
            _badge(d, t["year"], _font(int(W * 0.055)), int(W * 0.07), int(H * 0.025))
        return canvas.convert("RGB")
    margin = int(W * 0.05)
    if t["year"]:
        _badge(d, t["year"], _font(int(H * 0.075)), margin, int(H * 0.22))
    font, fs, lines = _fit(d, t["text"], _font, int(H * 0.13 * _rows(t["text"], 3)[1]), int(W * 0.38), _rows(t["text"], 3)[0])
    y = int(H * 0.40)
    for line in lines:
        _draw_line(d, margin, y, line, font, (24, 20, 16), accent)
        y += int(fs * 1.08)
    d.text((margin, H - int(H * 0.10)), t["tag"], font=_font(int(H * 0.034)), fill=(110, 90, 60))
    return canvas.convert("RGB")


def draw_poster(poster, t, size):
    """The film's poster as a print over a dark blur of itself, with the same words and badge as the photo styles."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
    W, H = size
    wide = W > H
    back = _crop_to(poster, size, None, (0.5, 0.5), 1)[0].filter(ImageFilter.GaussianBlur(min(W, H) // 22))
    back = ImageEnhance.Brightness(back).enhance(0.42)
    art = poster.copy()
    art.thumbnail((int(W * 0.42), int(H * 0.86)) if wide else (int(W * 0.80), int(H * 0.52)), Image.LANCZOS)
    k = min((int(W * 0.42) if wide else int(W * 0.80)) / art.width, (int(H * 0.86) if wide else int(H * 0.52)) / art.height)
    if k > 1.02:
        art = art.resize((int(art.width * k), int(art.height * k)), Image.LANCZOS)
    rot, shadow = _print(art, max(8, int(min(W, H) * 0.012)), 2.5 if wide else -2, lip=0)
    canvas = back.convert("RGBA")
    x0 = W - rot.width - int(W * 0.05) if wide else (W - rot.width) // 2
    y0 = (H - rot.height) // 2 if wide else int(H * 0.30)
    canvas.alpha_composite(shadow, (x0 + 12, max(0, y0 + 12)))
    canvas.alpha_composite(rot, (x0, max(0, y0)))
    img = canvas.convert("RGB")
    d = ImageDraw.Draw(img)
    if wide:
        _words_left(d, t, W, H)
    else:
        _header_box(d, t, W, H, int(H * 0.11))
        if t["year"]:
            _badge(d, t["year"], _font(int(W * 0.11)), W / 2, int(H * 0.81), centre=True)
    if not wide:
        _tag(d, t["tag"], W, H, int(W * 0.034))
    return img


# --------------------------------------------------------------------------- putting it together
def _spec(plan, meta, kind, key):
    text = str(plan.get("thumbnail_text") or plan.get("hook") or plan.get("title", ""))
    text = re.sub(r"#\w+", "", re.sub(r"^\s*POV:\s*", "", text, flags=re.I))
    mast = re.sub(r"[^A-Z0-9' -]", "", str(plan.get("thumbnail_masthead") or "").upper()).split()
    style = str(plan.get("thumbnail_style") or "").strip().lower()
    year = str(meta.get("year") or "").strip()[:4]
    return {"text": " ".join(text.upper().split()[:14]) or "*WATCH*", "style": style if style in STYLES else "curiosity",
            "masthead": mast[0][:10] if mast else "", "year": year if year.isdigit() else "", "key": str(key),
            "tag": plan.get("_badge") or {"long": "FULL MOVIE RECAP", "recap": "EXPLAINED", "edit": "BEST SCENE"}.get(kind, "")}


def make_thumbnail(film, duration, plan, out, kind, key, meta, cfg):
    """kind: long -> 1280x720; recap / edit -> 1080x1920."""
    from PIL import Image
    size = (1280, 720) if kind == "long" else (1080, 1920)
    t = _spec(plan, meta, kind, key)
    story = re.sub(r"#\w+", "", plan.get("title", "")).strip()
    with tempfile.TemporaryDirectory() as tmp:
        frame, face, clear = choose(frames(film, candidate_times(plan, duration), tmp), story, plan.get("hook", ""), cfg)
        img = None
        if not clear and (cfg.get("thumbnail") or {}).get("poster", True):
            from .poster import download
            print("[thumb] no clear frame; looking for the film's poster")
            poster = download(meta.get("title"), meta.get("year"), tmp)
            if poster:
                with Image.open(poster) as im:
                    img = draw_poster(im.convert("RGB"), t, size)
        if img is None:
            if frame is None:
                raise RuntimeError("no usable frame or poster for the thumbnail")
            focus, circle = face, False
            try:
                from .vision import find_focus
                found = find_focus(frame, story, plan.get("thumbnail_focus"), cfg, face=t["style"] in ("face", "magazine"))
                focus, circle = (found, True) if found else (face, False)
            except Exception as e:
                print(f"[thumb] no focus found ({str(e)[:120]})")
            print(f"[thumb] style: {t['style']}")
            draw = {"editorial": draw_editorial, "magazine": draw_magazine}.get(t["style"], draw_photo)
            img = draw(hd(frame, size), focus, circle, t, size)
    out = Path(out)
    for quality in (92, 84, 76, 66, 55):              # YouTube's limit is 2 MB
        img.save(out, "JPEG", quality=quality, optimize=True)
        if out.stat().st_size <= 1_950_000:
            break
    return out
