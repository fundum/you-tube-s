"""Video formats: the film's story decides how its video is told, so videos don't all look and sound alike.

The planner (Gemini) reads the transcript, picks the format that suits the film and follows that format's
structure, opening, ending and pacing. The formats of the last few uploads are off the menu, so the same one never
runs twice in a row. Voice, music, captions, banner and colour grade of each format are in config.yaml (formats:).
"""
import re
from pathlib import Path

from .common import merged, read_json

# fits: when to choose it | short / long: how the video is built | labels: least on-screen labels (Short, long)
RECAP = {
    "story": {
        "fits": "a suspense story whose power is simply what happens next",
        "short": """OPENING: the most gripping real dialogue in the film (original_audio, 8-20 s).
  MIDDLE: 6-12 voiceovers in film order, tension rising, 2-4 s clips.
  ENDING: real dialogue (6-15 s) near the climax that stops before the resolution, then the lesson.""",
        "long": """OPENING: gripping real dialogue (10-20 s), then the narrator names the film and sets up the premise.
  MIDDLE: the plot in film order; after every 4-6 voiceovers a key line of real dialogue.
  ENDING: how it ends and what it means, then 2-3 takeaways.""",
    },
    "mistakes": {
        "fits": "one person ruins their own life through their choices",
        "labels": (3, 5),
        "short": """OPENING: a voiceover (no dialogue first) saying who this is and how many mistakes destroyed them.
  MIDDLE: 3-5 numbered mistakes in film order. Each starts with a voiceover labelled "MISTAKE 1", "MISTAKE 2"...
  that says what they did and gives your dry opinion of it. After at least two of them add 5-10 s of real
  dialogue as proof. 2-3 s clips.
  ENDING: the last voiceover asks viewers which mistake was the worst one.""",
        "long": """OPENING: a voiceover naming the film, the person and the number of mistakes, before any dialogue.
  MIDDLE: 6-9 numbered mistakes in film order that together tell the whole plot. Each is a chapter whose first
  voiceover is labelled "MISTAKE 1", "MISTAKE 2"...: what they did, why it seemed right, what it cost, and what
  you would have done. Add real dialogue as proof after most of them.
  ENDING: how it ends, then your verdict on which mistake was the fatal one.""",
    },
    "case_file": {
        "fits": "a crime, murder, disappearance or hidden identity that has to be uncovered",
        "labels": (3, 5),
        "short": """OPENING: a voiceover that reports the crime or the mystery like a detective: who, where, what is wrong.
  MIDDLE: the file, part by part. Label the first voiceover of each part with what it is: "THE VICTIM",
  "THE SUSPECT", "THE CLUE", "THE ALIBI"... Cool, exact, short sentences. Use 2-3 stretches of real dialogue
  (5-12 s) as witness statements. 3-4 s clips.
  ENDING: a voiceover labelled "THE QUESTION" that leaves the case open.""",
        "long": """OPENING: a voiceover that reports the crime or the mystery first, then names the film and year.
  MIDDLE: go back and work the case. Chapters are parts of the file and their first voiceover is labelled:
  "THE VICTIM", "SUSPECT 1", "THE EVIDENCE", "THE LIE"... Point out what an investigator would notice and what
  does not add up. Real dialogue is witness testimony.
  ENDING: "CASE CLOSED": what really happened and how it ends, then what everyone missed.""",
    },
    "survival": {
        "fits": "people are trapped, hunted or under attack",
        "labels": (3, 5),
        "short": """OPENING: straight into the danger with no introduction: a voiceover of at most 10 words.
  MIDDLE: 8-14 very short voiceovers (5-14 words), fast 1.5-2.5 s clips. Label each new stage with the moment it is:
  "SUNSET", "THE DOOR BREAKS", "NO WAY OUT"... One or two bursts of real dialogue (4-8 s) at the worst moments.
  ENDING: cut off in the middle of the worst moment with real dialogue.""",
        "long": """OPENING: straight into the most dangerous moment, then "how did they get here?", film and year.
  MIDDLE: a timeline. Each chapter is a stage of the ordeal and its first voiceover is labelled with the moment
  ("SUNSET", "FIRST ATTACK", "THE PLAN FAILS"...). Short sentences. Keep track of who is left, what they have, and
  whether each decision helps or hurts them. Real dialogue at the breaking points.
  ENDING: who makes it, who does not, and the decision that settled it.""",
    },
    "confession": {
        "fits": "the main character carries a secret, guilt or an obsession, and we live inside their head",
        "short": """THE NARRATOR IS THE MAIN CHARACTER: every voiceover is in the first person ("I only wanted a ride.").
  OPENING: a voiceover in which they confess the worst thing first.
  MIDDLE: 6-9 voiceovers, intimate and honest, what they felt and told themselves. Long 3-6 s clips, mostly their
  face. One or two stretches of real dialogue (6-12 s).
  ENDING: what they would tell you now, in the first person.""",
        "long": """THE NARRATOR IS THE MAIN CHARACTER: every voiceover is in the first person, even if they die in the film.
  OPENING: they confess the worst thing first; the second voiceover may say which film and year this story is from.
  MIDDLE: the whole story as they lived it: what they wanted, what they told themselves, what they did not see.
  Long 4-7 s clips, mostly their face. Real dialogue where they hear something that changes them.
  ENDING: how it ended for them, and what they would tell you now.""",
    },
    "dilemma": {
        "fits": "everything turns on a hard choice where both options hurt",
        "labels": (2, 4),
        "short": """OPENING: a voiceover that asks the viewer the question directly ("Would you ...?").
  MIDDLE: the situation in 3-4 voiceovers, then one or two voiceovers labelled "CHOICE A" and one or two labelled
  "CHOICE B" with what each one costs. Then the moment of deciding as real dialogue (8-15 s). 2-4 s clips.
  ENDING: do not say what they choose; the last voiceover asks viewers to answer A or B.""",
        "long": """OPENING: a voiceover that asks the viewer the film's central question, then names the film and year.
  MIDDLE: the whole plot told as its big decisions. Each chapter is one decision; its first voiceover is labelled
  with it ("OPEN THE DOOR?", "TELL THE POLICE?"...). Say what the options were, what they chose, what it led to, and
  whether you agree. Real dialogue at the moments of deciding.
  ENDING: how it ends, then answer the question from the opening yourself.""",
    },
    "villain": {
        "fits": "an unforgettable villain, manipulator or femme fatale drives everything",
        "labels": (3, 5),
        "short": """OPENING: that character's most chilling or most charming real line (original_audio, 5-15 s).
  MIDDLE: a profile, not a plot summary. Label the first voiceover of each part: "THE MASK", "THE TARGET",
  "THE METHOD", "THE SLIP"... Say how they work on people and what you make of them. 2-4 s clips, mostly of them.
  ENDING: the real line that gives them away (original_audio, 5-12 s).""",
        "long": """OPENING: their most chilling or charming real line, then a voiceover: who they are, film and year.
  MIDDLE: the whole plot told through them. Each chapter is a side of them and its first voiceover is labelled
  ("THE MASK", "THE TARGET", "THE METHOD", "THE SLIP"...). Explain how they control people, and when you would have
  seen through them. Use their own lines as evidence.
  ENDING: how they fall or get away with it, and what made them so dangerous.""",
    },
    "banter": {
        "fits": "a comedy, a romance or a film whose fast, sharp talk is the best part",
        "voiceovers": 9,
        "short": """THE FILM'S OWN DIALOGUE DOES THE WORK.
  OPENING: its sharpest or funniest exchange (original_audio, 8-18 s).
  MIDDLE: 3-5 one-sentence voiceovers, playful and dry, each setting up the next exchange (original_audio, 6-18 s).
  ENDING: a punch line from the film, never the narrator.""",
        "long": """THE FILM'S OWN DIALOGUE DOES HALF THE WORK (ignore the narration word count).
  OPENING: its sharpest exchange, then a voiceover with the film, the year and who these two are.
  MIDDLE: 12-18 stretches of real dialogue (12-24 s), linked by 1-2 playful, dry voiceovers each that carry the
  whole plot in film order.
  ENDING: how it turns out, then the film's best closing line.""",
    },
}

EDIT = {
    "pov": ("the viewer can imagine being the person in the scene",
            'cuts of 3-15 s; "hook" is a line starting with "POV: YOU ...", max 9 words'),
    "quote": ("the scene is remembered for one line",
              'cuts of 3-15 s, ending on that line; "hook" is the line itself, copied exactly from the transcript, 5-10 words. Pick a line that shocks somebody who knows nothing about the film; not a bare statement like "HE IS DEAD"'),
    "question": ("someone has to decide something, or nobody would believe them",
                 'cuts of 3-15 s, stopping before the answer; "hook" is a question to the viewer ending in "?", max 9 words'),
    "face_off": ("two people clash: an argument, an interrogation, a threat",
                 'fast cuts of 2-6 s, 5-8 of them, going back and forth; "hook" names both sides with VS ("THE CLERK VS HIS WIFE")'),
    "slow_burn": ("the dread, silence or tenderness between the words is what works",
                  'only 1-3 long takes of 8-25 s; "hook" is 5-9 words saying who is in danger or what is wrong, without the answer ("HE HAS NO IDEA SHE KNOWS")'),
}


# Videos that break these can lose ads or be age-restricted, so every prompt carries them.
SAFE = """- Keep the title, hook, thumbnail words, description and narration suitable for advertisers: no gore, no graphic
  description of death or violence, no slurs, nothing sexual. Suggest the danger, don't describe the wound.
  The title, hook, thumbnail words and first voiceover matter most: never use words like Nazi, Hitler, suicide, rape,
  strangle, stab, corpse, torture or massacre there."""
# words that can limit the ads on a video when they are in its title, thumbnail or opening
AD_RISK = re.compile(r"\b(nazis?|hitler|holocaust|genocide|rap(?:e[ds]?|ists?)|suicid\w*|strangl\w*|stab(?:s|bed|bing)?|corpses?|"
                     r"tortur\w*|massacre\w*|slaughter\w*|behead\w*|gore|gory|porn\w*|nudes?|naked|sex\w*|terroris[tm]s?)\b", re.I)


def ad_risk(plan):
    """The first risky word in the title, hook, thumbnail words or opening narration ('' = none)."""
    first = next((s.get("text", "") for s in plan.get("segments", []) if s.get("mode") == "voiceover"), "")
    title = str(plan.get("title", "")).split("|")[0]          # the film's own name after the | can't be changed
    m = AD_RISK.search(" . ".join([title, *(str(plan.get(k) or "") for k in ("hook", "thumbnail_text")), first]).replace("*", ""))
    return m.group(0) if m else ""


# --------------------------------------------------------------------------- choosing
def recent(kind, upload_log, cfg):
    """Formats of the last uploads of this kind (older entries carry none: they were all the first format)."""
    n = int((cfg.get("formats") or {}).get("no_repeat", 2))
    log = read_json(upload_log) if Path(upload_log).exists() else []
    same = [e for e in log if e.get("kind", "recap") == kind]
    default = "pov" if kind == "edit" else "story"
    return list(dict.fromkeys(e.get("format") or default for e in same[-n:])) if n else []


def recent_titles(upload_log, n=6):
    log = read_json(upload_log) if Path(upload_log).exists() else []
    return [re.sub(r"\s*#\w+", "", e.get("title", "")) for e in log[-n:]]


def menu(kind, avoid):
    """The formats the planner may choose from, as prompt text."""
    out = []
    if kind == "edit":
        out = [f'- "{k}": choose it when {fits}. Build it with {how}.' for k, (fits, how) in EDIT.items() if k not in avoid]
    else:
        part = "long" if kind == "long" else "short"
        out = [f'"{k}": choose it when {f["fits"]}.\n  {f[part]}' for k, f in RECAP.items() if k not in avoid]
    return "\n".join(out)


def originality(titles):
    if not titles:
        return ""
    return ("\nThe channel's latest videos were: " + "; ".join(f'"{t}"' for t in titles)
            + ". Do not reuse their wording, their opening or their closing line.")


# --------------------------------------------------------------------------- checking
def problem(plan, kind, avoid=()):
    """Why a plan doesn't really follow the format it chose ('' = fine). Tidies its labels on the way."""
    fmt = plan.get("format")
    known = EDIT if kind == "edit" else RECAP
    if fmt not in known or fmt in avoid:
        return f'"format" must be one of: {", ".join(k for k in known if k not in avoid)}'
    if AD_RISK.search(str(plan.get("thumbnail_masthead") or "")):
        plan["thumbnail_masthead"] = ""
    risky = ad_risk(plan)
    if risky:
        return f'the word "{risky}" in the title, hook, thumbnail or first voiceover can limit the ads: say it in a milder way'
    words = re.findall(r"[\w'’-]+", str(plan.get("thumbnail_text") or ""))
    if not 3 <= len(words) <= 6:
        return '"thumbnail_text" must be an intriguing title of 3-5 words about what is strange in this story'
    if kind == "edit":
        return _edit_problem(plan, fmt)
    segs = plan["segments"]
    voice = [s for s in segs if s["mode"] == "voiceover"]
    for s in segs:
        label = re.sub(r"\s+", " ", str(s.get("label") or "")).strip(" *.:").upper()
        s["label"] = label if s["mode"] == "voiceover" and len(label) <= 28 else ""
    need = RECAP[fmt].get("labels", (0, 0))[kind == "long"]
    have = len({s["label"] for s in voice if s["label"]})
    if have < need:
        return f'the "{fmt}" format needs at least {need} different "label" values on voiceover segments, not {have}'
    if fmt == "confession":
        first = sum(bool(re.search(r"\b(I|I'm|I'd|I've|I'll|my|me)\b", s["text"])) for s in voice)
        if first < len(voice) * 0.6:
            return 'in the "confession" format the narrator is the main character: write the voiceovers in the first person'
    if fmt in ("mistakes", "case_file", "confession", "dilemma") and segs[0]["mode"] != "voiceover":
        return f'the "{fmt}" format opens with a voiceover, not with dialogue'
    if fmt in ("villain", "banter") and segs[0]["mode"] != "original_audio":
        return f'the "{fmt}" format opens with real dialogue (original_audio)'
    if fmt == "banter" and sum(s["mode"] == "original_audio" for s in segs) < (8 if kind == "long" else 4):
        return 'the "banter" format needs more stretches of real dialogue (original_audio)'
    return ""


def _edit_problem(plan, fmt):
    hook = plan["hook"]
    if (fmt == "pov") != hook.startswith("POV"):
        return 'only the "pov" format has a hook starting with "POV:"'
    if fmt in ("quote", "slow_burn") and len(hook.split()) < 5:
        return f'the hook of the "{fmt}" format is too short to stop a viewer: use at least 5 words'
    if fmt == "question" and not hook.endswith("?"):
        return 'the hook of the "question" format must end with "?"'
    if fmt == "face_off" and not re.search(r"\bVS\b", hook):
        return 'the hook of the "face_off" format must name both sides with VS'
    return ""


# --------------------------------------------------------------------------- styling
def styled(cfg, plan, kind):
    """The config with the look and sound of the plan's format laid over it."""
    fmt = plan.get("format")
    all_styles = cfg.get("formats") or {}
    style = dict((all_styles.get("edits") or {}).get(fmt) or {}) if kind == "edit" else dict(all_styles.get(fmt) or {})
    only_short, only_long = style.pop("short", {}), style.pop("long", {})
    pace, female = style.pop("pace", 0), style.pop("female_voice", None)
    badge = style.pop("badge", "")
    if badge:
        plan["_badge"] = badge
    out = merged(cfg, {"edit": style} if kind == "edit" else style)
    out = merged(out, {} if kind == "edit" else only_long if kind == "long" else only_short)
    if female and str(plan.get("narrator", "")).lower() == "female":
        out["tts"]["voice"] = female
    if pace:                                          # percentage points on top of the usual speaking rate
        out["tts"]["rate"] = f"{int(str(cfg['tts']['rate']).strip('%')) + int(pace):+d}%"
    if fmt:
        print(f"[format] {fmt}" + (f": {plan['format_reason']}" if plan.get("format_reason") else ""))
    return out
