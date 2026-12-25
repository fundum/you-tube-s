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
  "title": "YouTube title, under 70 chars, ends with #Shorts",
  "hook": "ON-SCREEN TITLE, 4-8 WORDS, one or two *key* words in asterisks",
  "description": "2-3 sentences + credit line naming the film, year and that it is public domain",
  "tags": ["5-10 tags"],
  "lesson": "one-line takeaway from the film, under 18 words",
  "segments": [
    {"mode": "original_audio", "start": 0.0, "end": 0.0},
    {"mode": "voiceover", "text": "one or two short sentences", "clips": [[start, end], [start, end]]},
    {"mode": "original_audio", "start": 0.0, "end": 0.0},
    {"mode": "voiceover", "text": "the lesson, spoken", "clips": [[start, end]]}
  ]
}"""

RULES = """You are the writer of a vertical movie-recap Short (YouTube Shorts / Reels).
Format, in this order:
1. HOOK — one "original_audio" segment of 8-20 s: the most gripping stretch of real dialogue in the film,
   chosen so a viewer instantly wants to know what is going on. Start and end on sentence boundaries.
2. RECAP — 6-12 "voiceover" segments. A deep, dramatic narrator tells the story in present tense,
   plain words, short punchy sentences, each segment 1-2 sentences (8-30 words). Build tension.
   For each, give 1-3 clips ([start, end] in seconds, 2-4 s each) from moments that match what is
   being said — use dialogue timestamps to locate scenes; non-dialogue gaps are action/reaction shots.
   Clips must move forward through the film mostly in order and never repeat.
3. CLIFFHANGER — one "original_audio" segment of 6-15 s near the climax that stops before the
   resolution, so viewers comment and look the film up. Do not reveal the ending.
4. LESSON — one last short "voiceover" segment that says the "lesson": what we can learn from this film.
   It can be a life lesson, a funny or sarcastic observation, or a quotable line, in under 18 words,
   without spoiling the ending, e.g. "Lesson of the day: if a stranger offers you a ride at midnight,
   walk." or "Moral of the story: never marry a man who keeps his late wife's portrait." Give it 1 clip.
Total length about {target} s (narration speaks ~2.6 words per second).
Write original narration in your own words; do not copy long lines from the film into narration.
"hook" is the big title shown on screen for the whole Short: 4-8 words in capitals that create curiosity
or tension without spoiling (e.g. "SHE MARRIED A *MURDERER*", "THE DEAD WILL NOT *STAY DEAD*"); wrap the
one or two most dramatic words in *asterisks* so they light up in an accent colour.
"title" must make people curious, not summarise the plot: a hook phrase, a twist, a question or a stake
(e.g. "He Painted Her Portrait. Then He Killed Her #Shorts"). Never just the film's name.
Every timestamp must exist in the transcript range (0 to {duration:.0f} s).
Return ONLY JSON matching this shape:
{schema}"""


def build_prompt(meta, transcript, duration, target):
    return (RULES.format(target=target, duration=duration, schema=SCHEMA)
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
    """Make sure the narrator speaks plan["lesson"]; if the model forgot, add a segment for it."""
    lesson = str(plan.get("lesson") or "").strip()
    plan["lesson"] = lesson
    segs = plan["segments"]
    if not lesson or any(s["mode"] == "voiceover" and _says(s["text"], lesson) for s in segs):
        return plan
    spoken = lesson if re.match(r"(?i)(lesson|moral|takeaway)", lesson) else f"Lesson of the day: {lesson}"
    ref = segs[-1]
    a = ref["end"] - 3 if ref["mode"] == "original_audio" else ref["clips"][-1][0]
    seg = {"mode": "voiceover", "text": spoken, "clips": [[max(0.0, a), min(duration, a + 3)]]}
    vo = [i for i, s in enumerate(segs) if s["mode"] == "voiceover"]
    segs.insert(vo[-1] if before_outro and vo else len(segs), seg)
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


class TooShort(ValueError):
    """The plan is valid but well under the target length (kept as a fallback, asked again)."""
    def __init__(self, msg, plan, seconds):
        super().__init__(msg)
        self.plan, self.seconds = plan, seconds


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
        raise TooShort(f"the plan is only about {est:.0f} s long but must be about {target:.0f} s: add more "
                       f"voiceover segments and make each one fuller, keeping every rule", plan, est)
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
    fallback = None                                   # the longest too-short plan, used if nothing better comes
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
                except TooShort as e:
                    print(f"[plan] {e}")
                    if fallback is None or e.seconds > fallback.seconds:
                        fallback = e
                    if attempt == 2:
                        break
                    ask = prompt + f"\n\nYour previous reply was too short: {e}. Return valid JSON only."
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
            if fallback is not None and fallback.seconds >= target * 0.5:
                print(f"[plan] using the longest plan so far (~{fallback.seconds:.0f} s)")
                return fallback.plan
    if fallback is not None:
        print(f"[plan] using the longest plan so far (~{fallback.seconds:.0f} s)")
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

    prompt = build_prompt(meta, transcript, duration, cfg["plan"]["target_seconds"])
    if _gemini_keys():
        plan = _ask_gemini(prompt, duration, cfg)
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
