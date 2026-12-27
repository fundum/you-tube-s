"""Recap plan: which clips to use, what the narrator says, title and description.

Order of preference:
  1. plans/<identifier>.json already exists        -> use it (hand-written, or from an earlier run)
  2. GEMINI_API_KEY_1 / _2 (or GEMINI_API_KEY) set  -> ask Gemini (keys alternate daily, models fall back)
  3. ANTHROPIC_API_KEY is set                       -> ask Claude
  4. otherwise                                      -> write plans/<identifier>.prompt.txt to paste into a chatbot
"""
import datetime as dt
import json
import os
import re
import time
from pathlib import Path

from .common import ROOT, read_json, write_json
from .transcribe import compact

SCHEMA = """{
  "format": "the format you chose",
  "format_reason": "why it suits this film, under 15 words",
  "narrator": "male or female (only matters when a character narrates)",
  "title": "YouTube title, under 70 chars, ends with #Shorts",
  "hook": "ON-SCREEN TITLE, 4-8 WORDS, one or two *key* words in asterisks",
  "description": "2-3 sentences + credit line naming the film, year and that it is public domain",
  "tags": ["5-10 tags"],
  "lesson": "one-line takeaway from the film, under 18 words",
{thumb}  "segments": [
    {"mode": "original_audio", "start": 0.0, "end": 0.0},
    {"mode": "voiceover", "label": "", "text": "one or two short sentences", "clips": [[start, end], [start, end]]}
  ]
}"""

RULES = """You write vertical movie-recap Shorts (YouTube Shorts / Reels). No two of our videos may feel the same:
the film decides how its video is told. Read the transcript, choose the ONE format below that suits this film's
story best, and follow it exactly.

FORMATS
{formats}

BUILDING BLOCKS (the segments array, in playing order; the example shape below is not an order to copy)
- "original_audio": a stretch of the film's real dialogue. Start and end on sentence boundaries. 25 s at most.
- "voiceover": the narrator, in your own words: plain words, short punchy sentences, 1-2 sentences (8-30 words)
  unless the format says otherwise, present tense. React and judge like a person with opinions, don't just list
  events. Give each 1-3 clips ([start, end] in seconds, 2-4 s each unless the format says otherwise) from moments
  that match what is being said: use dialogue timestamps to locate scenes; gaps between lines are action and
  reaction shots. Clips move forward through the film mostly in order and never repeat.
- "label": at most 4 words in capitals, shown on screen with that voiceover, only where the format asks for one.

RULES
- Total length about {target} s (narration speaks ~2.6 words per second).
- Do not reveal the film's ending, so viewers comment and look the film up.
- "lesson": what we can learn from this film: a life lesson, a funny or sarcastic observation, or a quotable line,
  under 18 words. One voiceover must say it word for word, where it fits the format, in that format's voice.
  Never start it with "Moral of the story" or "Lesson of the day".
- Only say what the film shows. Never invent facts about the film, its makers or its characters, and do not copy
  long lines of dialogue into the narration.
- "hook" is the big title on screen: 4-8 words in capitals that create curiosity or tension without spoiling; wrap
  the one or two most dramatic words in *asterisks* so they light up in an accent colour.
- "title" must make people curious, not summarise the plot: a hook phrase, a twist, a question or a stake
  (e.g. "He Painted Her Portrait. Then He Killed Her #Shorts"). Never just the film's name.
{thumb_rules}
{safe}
- Every timestamp must exist in the transcript range (0 to {duration:.0f} s).{recent}
Return ONLY JSON matching this shape:
{schema}"""


def build_prompt(meta, transcript, duration, target, avoid=(), titles=()):
    from .formats import SAFE, menu, originality
    from .thumbs import THUMB_FIELDS, THUMB_RULES
    return (RULES.format(target=target, duration=duration, schema=SCHEMA.replace("{thumb}", THUMB_FIELDS),
                         formats=menu("recap", avoid), recent=originality(titles), thumb_rules=THUMB_RULES, safe=SAFE)
            + f"\n\nFILM: {meta['title']} ({meta.get('year', '')}) — public domain, from {meta['source_url']}"
            + "\n\nTRANSCRIPT (seconds):\n" + compact(transcript))


def _extract_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("No JSON in model reply")
    return json.loads(m.group(0))


def _says(text, lesson):
    norm = lambda t: re.sub(r"[^a-z0-9 ]", "", t.lower())
    return norm(lesson)[:40] in norm(text)


def add_lesson(plan, duration, before_outro=False):
    """Make sure the narrator speaks plan["lesson"]; if the model forgot, add a segment for it
    (before the last segment when the plan's format has an ending of its own)."""
    lesson = str(plan.get("lesson") or "").strip()
    plan["lesson"] = lesson
    segs = plan["segments"]
    if not lesson or any(s["mode"] == "voiceover" and _says(s["text"], lesson) for s in segs):
        return plan
    spoken = lesson
    ref = segs[-1]
    a = ref["end"] - 3 if ref["mode"] == "original_audio" else ref["clips"][-1][0]
    seg = {"mode": "voiceover", "text": spoken, "clips": [[max(0.0, a), min(duration, a + 3)]]}
    vo = [i for i, s in enumerate(segs) if s["mode"] == "voiceover"]
    own_ending = plan.get("format") not in (None, "story")
    segs.insert(vo[-1] if before_outro and vo else len(segs) - 1 if own_ending else len(segs), seg)
    return plan


def validate(plan, duration, lesson_before_outro=False):
    segs = plan.get("segments") or []
    if not segs:
        raise ValueError("Plan has no segments")
    for s in segs:
        if s["mode"] == "original_audio":
            s["start"], s["end"] = max(0.0, float(s["start"])), min(duration, float(s["end"]))
            if s["end"] - s["start"] < 1:
                raise ValueError(f"original_audio segment too short: {s}")
        elif s["mode"] == "voiceover":
            if not s.get("text", "").strip():
                raise ValueError("voiceover segment without text")
            clips = [[max(0.0, float(a)), min(duration, float(b))] for a, b in s.get("clips", [])]
            s["clips"] = [c for c in clips if c[1] - c[0] >= 0.5] or [[min(duration - 4, 60.0), min(duration, 64.0)]]
        else:
            raise ValueError(f"Unknown mode {s['mode']}")
    if sum(s["mode"] == "voiceover" for s in segs) < 3:
        raise ValueError("Plan needs at least 3 voiceover segments")
    for s in segs:                                    # keep real-dialogue stretches short
        if s["mode"] == "original_audio" and s["end"] - s["start"] > 25:
            s["end"] = s["start"] + 25
    plan.setdefault("title", "Movie recap #Shorts")
    plan.setdefault("hook", "")
    plan.setdefault("description", "")
    plan.setdefault("tags", [])
    return add_lesson(plan, duration, before_outro=lesson_before_outro)


class WeakPlan(ValueError):
    """The plan can be rendered but isn't good enough yet: asked again, and kept as a fallback so a video is
    never lost. usable: good enough to stop trying other models."""
    def __init__(self, msg, plan, seconds, usable=True):
        super().__init__(msg)
        self.plan, self.seconds, self.usable = plan, seconds, usable


def check_format(plan, kind, avoid, seconds):
    from .formats import problem
    why = problem(plan, kind, avoid)
    if why:
        raise WeakPlan(why, plan, seconds)
    return plan


def estimate_seconds(plan):
    """Rough finished length: real-dialogue stretches + narration at ~2.6 words per second."""
    total = 0.0
    for s in plan["segments"]:
        if s["mode"] == "original_audio":
            total += s["end"] - s["start"]
        else:
            total += len(s["text"].split()) / 2.6 + 0.3
    return total


def check_length(plan, target, share=0.6):
    est = estimate_seconds(plan)
    if est < target * share:
        raise WeakPlan(f"the plan is only about {est:.0f} s long but must be about {target:.0f} s: add more "
                       f"segments and make each one fuller, keeping every rule", plan, est, est >= target * 0.5)
    return plan


def _gemini_keys():
    keys = [os.environ.get(k, "").strip() for k in ("GEMINI_API_KEY_1", "GEMINI_API_KEY_2", "GEMINI_API_KEY")]
    keys = list(dict.fromkeys(k for k in keys if k))
    if len(keys) >= 2 and dt.date.today().toordinal() % 2 == 1:      # alternate the main key daily
        keys[0], keys[1] = keys[1], keys[0]
    return keys


def _discover_flash(client):
    """Live Flash models, newest first — used when the configured names are gone."""
    found = []
    try:
        for m in client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if "flash" in name and "generateContent" in actions and not any(
                    b in name for b in ("image", "tts", "audio", "live", "embedding")):
                found.append(name)
    except Exception as e:
        print(f"[plan] model discovery failed: {e}")

    def ver(n):
        m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return (float(m.group(1)) if m else 0.0, "lite" not in n, "preview" not in n and "exp" not in n)

    return sorted(set(found), key=ver, reverse=True)[:3]


def _ask_gemini(prompt, duration, cfg, check=None):
    target = float(cfg["plan"].get("target_seconds", 90))
    check = check or (lambda plan: check_length(validate(plan, duration), target))
    fallback = None                                   # the best weak plan, used if nothing better comes
    from google import genai
    from google.genai import types

    p = cfg["plan"]
    base_models = [m for m in (os.environ.get("GEMINI_MODEL") or p.get("gemini_model"),
                               os.environ.get("GEMINI_FALLBACK_MODEL") or p.get("gemini_fallback_model")) if m]
    last_err = None
    for key_no, key in enumerate(_gemini_keys(), 1):
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=180_000))
        models, discovered, i = list(base_models), False, 0
        while i < len(models):
            model, i = models[i], i + 1
            ask = prompt
            for attempt in range(3):
                try:
                    print(f"[plan] Gemini key #{key_no}, {model} (attempt {attempt + 1})")
                    resp = client.models.generate_content(
                        model=model, contents=ask,
                        config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.8,
                                                           max_output_tokens=p.get("max_tokens", 4000) * 2))
                    return check(_extract_json(resp.text or ""))
                except WeakPlan as e:
                    print(f"[plan] {e}")
                    if fallback is None or (e.usable, e.seconds) > (fallback.usable, fallback.seconds):
                        fallback = e
                    if attempt == 2:
                        break
                    ask = prompt + f"\n\nYour previous reply was not good enough: {e}. Return valid JSON only."
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:   # bad JSON: ask again
                    last_err = e
                    ask = prompt + f"\n\nYour previous reply was invalid ({e}). Return valid JSON only."
                except Exception as e:
                    last_err, msg = e, str(e)
                    print(f"[plan] Gemini failed ({model}): {msg[:300]}")
                    if any(s in msg for s in ("404", "NOT_FOUND", "not found", "API key", "PERMISSION_DENIED",
                                              "401", "403", "429", "RESOURCE_EXHAUSTED")):
                        break                                         # next model / key
                    time.sleep(10)
            if i >= len(models) and not discovered:
                discovered = True
                extra = [m for m in _discover_flash(client) if m not in models]
                if extra:
                    print(f"[plan] trying discovered models: {', '.join(extra)}")
                    models += extra
            if fallback is not None and fallback.usable:
                print(f"[plan] using the best plan so far (~{fallback.seconds:.0f} s)")
                return fallback.plan
    if fallback is not None:
        print(f"[plan] using the best plan so far (~{fallback.seconds:.0f} s)")
        return fallback.plan
    raise RuntimeError(f"All Gemini keys/models failed. Last error: {last_err}")


def _ask_claude(prompt, duration, cfg):
    import anthropic
    client = anthropic.Anthropic()
    print(f"[plan] asking {cfg['plan']['model']}")
    last_err = None
    for _ in range(2):
        msg = client.messages.create(model=cfg["plan"]["model"], max_tokens=cfg["plan"]["max_tokens"],
                                     messages=[{"role": "user", "content": prompt}])
        try:
            return validate(_extract_json(msg.content[0].text), duration)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            last_err = e
            prompt += f"\n\nYour previous reply was invalid ({e}). Return valid JSON only."
    raise RuntimeError(f"Could not get a valid plan: {last_err}")


def make_plan(meta, transcript, duration, cfg):
    ident = meta["identifier"]
    plan_path = ROOT / "plans" / f"{ident}.json"
    if plan_path.exists():
        print(f"[plan] using {plan_path.relative_to(ROOT)}")
        return validate(read_json(plan_path), duration)

    from .formats import recent, recent_titles
    from .upload import UPLOAD_LOG
    avoid, target = recent("recap", UPLOAD_LOG, cfg), float(cfg["plan"]["target_seconds"])
    print(f"[plan] formats not to repeat: {', '.join(avoid) or 'none'}")
    prompt = build_prompt(meta, transcript, duration, cfg["plan"]["target_seconds"], avoid, recent_titles(UPLOAD_LOG))
    if _gemini_keys():
        def check(p):
            p = check_length(validate(p, duration), target)
            return check_format(p, "recap", avoid, estimate_seconds(p))
        plan = _ask_gemini(prompt, duration, cfg, check=check)
    elif os.environ.get("ANTHROPIC_API_KEY"):
        plan = _ask_claude(prompt, duration, cfg)
    else:
        p = ROOT / "plans" / f"{ident}.prompt.txt"
        p.parent.mkdir(exist_ok=True)
        p.write_text(prompt, encoding="utf-8")
        raise SystemExit(
            f"No plan yet and no GEMINI_API_KEY_1 / ANTHROPIC_API_KEY.\nPrompt saved to {p.relative_to(ROOT)} — "
            f"give it to a chatbot, save the JSON reply as plans/{ident}.json, then run again.")
    write_json(plan_path, plan)
    return plan
