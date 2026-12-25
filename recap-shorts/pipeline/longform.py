"""Long-form 16:9 "full movie recap": the whole story, beginning to end, told by the narrator over the film's
own clips, with short stretches of real dialogue, background music under the narration, YouTube chapters and
a bold thumbnail. Reuses the Shorts machinery (plan JSON shape, TTS, assemble) with the `long:` config."""
import copy
import os
from pathlib import Path

from .common import ROOT, read_json, run, write_json
from .plan import _extract_json, _gemini_keys, check_length, validate
from .transcribe import compact

SCHEMA = """{
  "title": "curiosity hook | Film Name (Year) Movie Recap",
  "hook": "ON-SCREEN TITLE, 4-8 WORDS, one or two *key* words in asterisks",
  "description": "2-3 sentences + credit line naming the film, year and that it is public domain",
  "tags": ["10-15 tags"],
  "thumbnail_text": "2-4 PUNCHY WORDS",
  "lesson": "the best one-line takeaway from the film, under 18 words",
  "thumbnail_time": 0.0,
  "segments": [
    {"mode": "original_audio", "start": 0.0, "end": 0.0},
    {"mode": "voiceover", "chapter": "Intro", "text": "2-3 sentences", "clips": [[start, end], [start, end]]},
    {"mode": "voiceover", "text": "...", "clips": [[start, end]]},
    {"mode": "original_audio", "start": 0.0, "end": 0.0}
  ]
}"""

RULES = """You write and edit a long-form YouTube movie recap ("full movie explained"), 16:9.
Tell the WHOLE story of the film from beginning to end, including every twist and the ending.
Structure, in this order:
1. COLD OPEN: one "original_audio" segment of 10-20 s, the most gripping stretch of real dialogue
   (not from the ending). Start and end on sentence boundaries.
2. INTRO: one "voiceover" segment with "chapter": "Intro" that names the film and year, sets up the
   premise and makes the viewer want to stay.
3. STORY: {n_lo}-{n_hi} "voiceover" segments that follow the plot in film order. A calm, gripping narrator,
   present tense, plain words, 2-3 sentences each (25-45 words). Introduce each character clearly the first
   time (use the names the film uses). For each segment give 2-4 clips ([start, end] in seconds, 3-6 s each)
   that show what is being said; use dialogue timestamps to find scenes; gaps between lines are action and
   reaction shots. Clips move forward through the film and never repeat.
   After every 4-6 voiceovers, add one "original_audio" segment (6-20 s) of a key line of real dialogue
   from that point of the story: 6-10 of them in total.
4. ENDING: explain exactly how it ends and what it means.
5. WHAT WE CAN LEARN: one or two "voiceover" segments, the first with "chapter": "What We Can Learn",
   giving 2-3 takeaways from the film: a life lesson, a funny or sarcastic observation, a quotable line
   (e.g. "Lesson one: if your dream girl only calls when she needs money, she's not your dream girl.").
   Also put the best one in "lesson".
6. OUTRO: one short voiceover with a one-line verdict, then ask viewers to comment and subscribe for more
   classic movie recaps.
Mark the first segment of each part of the story with "chapter": "short chapter name" (7-10 chapters,
the first one "Intro"). Also write:
- "title": under 90 chars, no hashtags, in the form "<curiosity hook> | <Film> (<Year>) Movie Recap",
  where the hook is a twist, a stake or a question that makes people click, never a plot summary
  (e.g. "7 Strangers Trapped With the Dead | Night of the Living Dead (1968) Movie Recap")
- "hook": the big title shown on screen over the opening: 4-8 words in capitals that create curiosity
  (e.g. "THE DEAD WILL NOT *STAY DEAD*"); wrap the 1-2 most dramatic words in *asterisks*
- "description", "tags"
- "thumbnail_text": 2-4 punchy words in capitals that make people click (no film title)
- "thumbnail_time": seconds of a striking close-up or dramatic moment for the thumbnail
Total length about {target} s (about {words} words of narration; the narrator speaks ~2.6 words per second).
Write the narration in your own words; never copy long lines of dialogue into it.
Every timestamp must lie in the transcript range (0 to {duration:.0f} s).
Return ONLY JSON matching this shape:
{schema}"""


def long_config(cfg):
    """The normal config with the `long:` section laid over it (nested keys merge)."""
    out = copy.deepcopy(cfg)

    def merge(dst, src):
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                merge(dst[k], v)
            else:
                dst[k] = v
    merge(out, cfg.get("long", {}))
    return out


def records_dir():
    """Where long-video records live: RECAP_RECORDS (the youtube_videos repo's data folder in CI) or here."""
    d = Path(os.environ.get("RECAP_RECORDS") or ROOT)
    d.mkdir(parents=True, exist_ok=True)
    return d


def check_long(plan, duration, min_voiceovers=15):
    plan = validate(plan, duration, lesson_before_outro=True)
    n = sum(s["mode"] == "voiceover" for s in plan["segments"])
    if n < min_voiceovers:
        raise ValueError(f"only {n} voiceover segments; the full story needs at least {min_voiceovers}")
    plan["title"] = plan["title"].replace("#Shorts", "").replace("#shorts", "").strip()
    plan.setdefault("thumbnail_text", "")
    return plan


def make_long_plan(meta, transcript, duration, cfg):
    from .plan import _ask_gemini
    path = records_dir() / "plans" / f"{meta['identifier']}.long.json"
    if path.exists():
        print(f"[long] using {path}")
        return check_long(read_json(path), duration)
    target = int(cfg["plan"]["target_seconds"])
    narr = target - 120                                # ~2 minutes are real dialogue
    prompt = (RULES.format(target=target, words=int(narr * 2.6), n_lo=max(15, narr // 16), n_hi=max(20, narr // 11),
                           duration=duration, schema=SCHEMA)
              + f"\n\nFILM: {meta['title']} ({meta.get('year', '')}) — public domain, from {meta['source_url']}"
              + "\n\nTRANSCRIPT (seconds):\n" + compact(transcript))
    if not _gemini_keys():
        p = path.with_suffix(".prompt.txt")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(prompt, encoding="utf-8")
        raise SystemExit(f"No GEMINI_API_KEY_1. Prompt saved to {p}; save the JSON reply as {path} and run again.")
    plan = _ask_gemini(prompt, duration, cfg, check=lambda p: check_length(check_long(p, duration), target))
    write_json(path, plan)
    return plan


# --------------------------------------------------------------------------- chapters
def _stamp(t):
    t = int(t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def chapters(plan):
    """YouTube chapter lines from the rendered segments' start times ('' if there aren't 3 valid ones)."""
    marks = [(s["_t"], s["chapter"].strip()) for s in plan["segments"] if s.get("chapter") and "_t" in s]
    if not marks:
        return ""
    marks[0] = (0.0, marks[0][1] or "Intro")           # YouTube needs the first chapter at 0:00 (the cold open)
    kept = []
    for t, name in marks:                              # chapters must be at least 10 s long
        if not kept or t - kept[-1][0] >= 10:
            kept.append((t, name))
    return "\n".join(f"{_stamp(t)} {name}" for t, name in kept) if len(kept) >= 3 else ""


# --------------------------------------------------------------------------- thumbnail
def thumbnail(film, info, plan, out):
    """1280x720 JPEG: a dramatic frame, darkened towards the bottom-left, with 2-4 huge words on it."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    t = plan.get("thumbnail_time")
    if not isinstance(t, (int, float)) or not 0 < t < info["duration"]:
        first = next((s for s in plan["segments"] if s["mode"] == "original_audio"), None)
        t = (first["start"] + first["end"]) / 2 if first else info["duration"] * 0.3
    frame = Path(out).with_suffix(".frame.png")
    run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(film), "-frames:v", "1", "-vf",
         "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
         "eq=contrast=1.15:saturation=1.25:brightness=0.02,unsharp=5:5:0.8", str(frame)])
    img = Image.open(frame).convert("RGB")
    shade = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(shade)
    for y in range(img.height):                        # darker towards the bottom, where the words go
        d.line([(0, y), (img.width, y)], fill=int(200 * max(0.0, (y / img.height - 0.35) / 0.65)))
    img = Image.composite(Image.new("RGB", img.size, "black"), img, shade.filter(ImageFilter.GaussianBlur(8)))
    words = (plan.get("thumbnail_text") or plan["title"]).upper().split()[:6]
    font_path = str(ROOT / "fonts" / "Montserrat-Black.ttf")
    d = ImageDraw.Draw(img)
    for size in range(150, 50, -6):                    # biggest size that fits in two lines
        f = ImageFont.truetype(font_path, size)
        lines, cur = [], ""
        for w in words:
            test = f"{cur} {w}".strip()
            if d.textlength(test, font=f) <= img.width - 100:
                cur = test
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) <= 2 and all(lines):
            break
    y = img.height - 50 - int(size * 1.05) * len(lines)
    for i, line in enumerate(lines):
        d.text((50, y), line, font=f, fill="#FFE600" if i == len(lines) - 1 else "white",
               stroke_width=max(4, size // 14), stroke_fill="black")
        y += int(size * 1.05)
    img.save(out, "JPEG", quality=88)
    return out
