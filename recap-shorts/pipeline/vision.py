"""Gemini looks at real film frames: it picks the thumbnail frame and finds what to zoom in on or circle.
Every function returns None on any problem, so the caller can fall back to the local image score."""
import io
import os
import random
import re

from .plan import _gemini_keys


def _preview(path):
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((512, 512))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return buf.getvalue()


def _ask(contents, cfg, temperature, good):
    """First reply for which good(text) returns something, trying every key and model; else None."""
    if not _gemini_keys():
        return None
    from google import genai
    from google.genai import types
    p = cfg["plan"]
    models = [m for m in (os.environ.get("GEMINI_MODEL") or p.get("gemini_model"), p.get("gemini_fallback_model")) if m]
    for key in _gemini_keys():
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=60_000))
        for model in models:
            try:
                r = client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(
                    temperature=temperature, max_output_tokens=4096))
                found = good(r.text or "")
                if found is not None:
                    return found
            except Exception as e:
                print(f"[thumb] {model}: {str(e)[:140]}")
    return None


def pick_frame(paths, title, hook, cfg):
    """(index of the best frame, its score 1-10) or None if Gemini can't decide."""
    from google.genai import types
    order = list(range(len(paths)))[:12]
    random.shuffle(order)                             # no "always pick #1" bias
    parts = [
        f'Story: "{title}". {hook}\n'
        f"Below are {len(order)} candidate frames from a public-domain film, numbered from 1. Pick the single best "
        "frame for the YouTube THUMBNAIL. Choose the frame that would make the most people click: a clear, "
        "recognisable subject (people's faces, a striking object, animal or scene), good exposure, strong "
        "composition, and clearly connected to the story. Score title cards, credits, black or blurry frames, gore "
        "and nudity 0.\n"
        "First write one line per frame: '<number>: <4-8 word description>, <score 1-10>'. Then a final line exactly "
        "'BEST: <number>'."]
    for n, i in enumerate(order, 1):
        parts += [f"Frame {n}:", types.Part.from_bytes(data=_preview(paths[i]), mime_type="image/jpeg")]

    def good(text):
        m = re.search(r"BEST:\s*(\d+)", text, re.I)
        if not m or not 1 <= int(m.group(1)) <= len(order):
            return None
        pick = int(m.group(1))
        line = next((x for x in text.splitlines() if re.match(rf"\W*{pick}\s*:", x)), "")
        s = re.search(r"(\d+(?:\.\d+)?)\s*(?:/\s*10)?\W*$", line.split(":", 1)[-1])
        print(f"[thumb] best frame: {line.strip()[:110]}")
        return order[pick - 1], float(s.group(1)) if s else 10.0
    return _ask(parts, cfg, 0.2, good)


def find_focus(path, title, focus, cfg, face=False):
    """Box (x0, y0, x1, y1 as 0-1 fractions) around the thing a viewer would wonder about, or None."""
    from google.genai import types
    focus = re.sub(r"(?i)^the ", "", str(focus or "")).strip()
    want = f"the {focus}" if focus else "the most intriguing object or person"
    if face:
        want = f"the clearest, most expressive human FACE ({want} if visible), tightly boxed from forehead to chin"
    prompt = (f'Story: "{title}".\nIn this film frame, find {want}: the single thing a viewer would look at and wonder '
              "about. If it is not clearly visible, choose the most intriguing clearly visible subject instead (a face, "
              'a person, a machine, an animal).\nReply with ONLY JSON: {"box_2d": [ymin, xmin, ymax, xmax], '
              '"label": "<2-4 words>"} with coordinates normalised to 0-1000. Reply {} if nothing is clear.')

    def good(text):
        m = re.search(r"\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", text)
        if not m:
            return () if "{" in text else None        # {} = nothing clear: a real answer
        y0, x0, y1, x1 = (int(v) / 1000 for v in m.groups())
        w, h = x1 - x0, y1 - y0
        if not (0.03 <= w <= 0.8 and 0.03 <= h <= 0.9) or w * h > 0.45:
            return ()
        print(f"[thumb] focus: {text.strip()[:110]!r}")
        return x0, y0, x1, y1
    return _ask([prompt, types.Part.from_bytes(data=_preview(path), mime_type="image/jpeg")], cfg, 0.1, good) or None
