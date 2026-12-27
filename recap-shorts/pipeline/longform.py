"""Long-form 16:9 "full movie recap": the whole story, beginning to end, told by the narrator over the film's
own clips, with short stretches of real dialogue, background music under the narration, YouTube chapters and
a bold thumbnail. Reuses the Shorts machinery (plan JSON shape, TTS, assemble) with the `long:` config."""
import os
from pathlib import Path

from .common import ROOT, merged, read_json, run, write_json
from .formats import RECAP, SAFE, menu, originality, recent, recent_titles
from .plan import _gemini_keys, check_format, check_length, estimate_seconds, validate
from .thumbs import THUMB_FIELDS, THUMB_RULES
from .transcribe import compact

SCHEMA = """{
  "format": "the format you chose",
  "format_reason": "why it suits this film, under 15 words",
  "narrator": "male or female (only matters when a character narrates)",
  "title": "curiosity hook | Film Name (Year) Movie Recap",
  "hook": "ON-SCREEN TITLE, 4-8 WORDS, one or two *key* words in asterisks",
  "description": "2-3 sentences + credit line naming the film, year and that it is public domain",
  "tags": ["10-15 tags"],
{thumb}  "lesson": "the best one-line takeaway from the film, under 18 words",
  "thumbnail_time": 0.0,
  "segments": [
    {"mode": "original_audio", "start": 0.0, "end": 0.0},
    {"mode": "voiceover", "chapter": "chapter name", "label": "", "text": "2-3 sentences", "clips": [[start, end], [start, end]]},
    {"mode": "voiceover", "label": "", "text": "...", "clips": [[start, end]]},
    {"mode": "original_audio", "start": 0.0, "end": 0.0}
  ]
}"""

RULES = """You write and edit long-form YouTube movie recaps ("full movie explained"), 16:9.
Tell the WHOLE story of the film, including every twist and the ending. No two of our videos may feel the same: the
film decides how its video is told. Read the transcript, choose the ONE format below that suits this film's story
best, and follow it exactly.

FORMATS
{formats}

BUILDING BLOCKS (the segments array, in playing order; the example shape below is not an order to copy)
- "original_audio": 6-20 s of the film's real dialogue. Start and end on sentence boundaries. Unless the format says
  otherwise use 6-10 of them, spread through the video.
- "voiceover": the narrator, {n_lo}-{n_hi} of them unless the format says otherwise: plain words, present tense, 2-3
  sentences each (25-45 words). Introduce each character clearly the first time (use the names the film uses). React
  and judge like a person with opinions: say what is clever, foolish, cruel or funny, don't just list events. Give each
  2-4 clips ([start, end] in seconds, 3-6 s each unless the format says otherwise) that show what is being said; use
  dialogue timestamps to find scenes; gaps between lines are action and reaction shots. Clips move forward through the
  film (an opening may jump ahead) and never repeat.
- "label": at most 4 words in capitals, shown on screen with that voiceover, only where the format asks for one.
- "chapter": a short chapter name on the first voiceover of each part of the video: 7-10 chapters, named to suit the
  format.

RULES
- Total length about {target} s (about {words} words of narration; the narrator speaks ~2.6 words per second).
- "lesson": the best takeaway from the film: a life lesson, a funny or sarcastic observation, or a quotable line,
  under 18 words. One voiceover near the end must say it word for word, in the format's voice.
- Last voiceover: a one-line verdict, one specific question about THIS film for the comments, and an invitation to
  subscribe in fresh words. Never call the film a "masterpiece" or a "classic that shows".
- Only say what the film shows. Never invent facts about the film, its makers or its characters, and never copy long
  lines of dialogue into the narration.
{safe}
- Every timestamp must lie in the transcript range (0 to {duration:.0f} s).{recent}
Also write:
- "title": under 90 chars, no hashtags, in the form "<curiosity hook> | <Film> (<Year>) Movie Recap",
  where the hook is a twist, a stake or a question that makes people click, never a plot summary
  (e.g. "7 Strangers Trapped With the Dead | Night of the Living Dead (1968) Movie Recap")
- "hook": the big title shown on screen over the opening: 4-8 words in capitals that create curiosity
  (e.g. "THE DEAD WILL NOT *STAY DEAD*"); wrap the 1-2 most dramatic words in *asterisks*
- "description", "tags"
{thumb_rules}
- "thumbnail_time": seconds of a striking close-up or dramatic moment for the thumbnail
Return ONLY JSON matching this shape:
{schema}"""


def long_config(cfg):
    """The normal config with the `long:` section laid over it (nested keys merge)."""
    return merged(cfg, cfg.get("long", {}))


def records_dir():
    """Where long-video records live: RECAP_RECORDS (the youtube_videos repo's data folder in CI) or here."""
    d = Path(os.environ.get("RECAP_RECORDS") or ROOT)
    d.mkdir(parents=True, exist_ok=True)
    return d


def check_long(plan, duration):
    plan = validate(plan, duration, lesson_before_outro=True)
    min_voiceovers = RECAP.get(plan.get("format"), {}).get("voiceovers", 15)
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
    log = records_dir() / "uploads.json"
    avoid = recent("long", log, cfg)
    print(f"[long] formats not to repeat: {', '.join(avoid) or 'none'}")
    prompt = (RULES.format(target=target, words=int(narr * 2.6), n_lo=max(15, narr // 16), n_hi=max(20, narr // 11),
                           duration=duration, schema=SCHEMA.replace("{thumb}", THUMB_FIELDS), formats=menu("long", avoid),
                           recent=originality(recent_titles(log)), thumb_rules=THUMB_RULES, safe=SAFE)
              + f"\n\nFILM: {meta['title']} ({meta.get('year', '')}) — public domain, from {meta['source_url']}"
              + "\n\nTRANSCRIPT (seconds):\n" + compact(transcript))
    if not _gemini_keys():
        p = path.with_suffix(".prompt.txt")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(prompt, encoding="utf-8")
        raise SystemExit(f"No GEMINI_API_KEY_1. Prompt saved to {p}; save the JSON reply as {path} and run again.")

    def check(p):
        p = check_length(check_long(p, duration), target)
        return check_format(p, "long", avoid, estimate_seconds(p))
    plan = _ask_gemini(prompt, duration, cfg, check=check)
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
    words = (plan.get("thumbnail_text") or plan["title"]).replace("*", "").upper().split()[:14]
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
