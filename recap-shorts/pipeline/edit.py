"""Cinematic scene edit: one gripping scene from the film, no narration.

The scene decides the format (formats.py: POV, famous quote, question, face-off, slow burn), and the format sets the
hook, the cutting and the look (config.yaml, formats.edits): banner above the footage or words over a full-height
picture, 4:5, 1:1 or 9:16 crop, colour grade, caption glow and the music under the original dialogue.
"""
import json
import os
import random
import re
from pathlib import Path

from .common import ROOT, read_json, run, write_json
from .transcribe import compact, words_in_range

RULES = """You edit viral cinematic movie-scene Shorts (no narration: the film's own dialogue carries it).
From the transcript, choose ONE scene. If you know this film, pick its most famous, most quoted or most
talked-about scene (the one fans clip and share); otherwise the most gripping one: tense, shocking,
mysterious or darkly funny. It must be understandable without context. Then choose the ONE format that suits that scene
best, and follow it exactly; our videos must not all look the same:
{formats}
Return the scene as cuts in film order, together {lo}-{hi} s, all inside one stretch of at most 5 minutes so it plays
as one scene. Start on a strong line, cut out dead air between lines (except in a slow burn), and end on a punch line
or cliffhanger. Never reveal the film's ending.{recent}
Also write:
- "format": the format you chose; "format_reason": why it suits this scene, under 15 words
- "hook": the on-screen line, written the way the format says
- "title": under 70 characters including a trailing " #Shorts"
- "description": 1-2 sentences + a credit line naming the film, year and that it is public domain
- "tags": 5-10 tags
{thumb_rules}
{safe}
Timestamps must lie between 0 and {duration:.0f} s. Return ONLY JSON:
{{"format": "...", "format_reason": "...", "hook": "...", "title": "...", "description": "...", "tags": ["..."],
{thumb}  "clips": [[start, end], ...]}}

FILM: {title} ({year}) — public domain, from {url}

TRANSCRIPT (seconds):
{transcript}"""

GLOW = ["&H0000FFFF&", "&H00FFFF00&", "&H0014FF39&", "&H00B469FF&", "&H00008CFF&"]  # yellow cyan green pink orange


def check_plan(p, duration, lo=20, hi=58):
    clips = [[max(0.0, float(a)), min(duration, float(b))] for a, b in p.get("clips", [])]
    clips = [c for c in clips if c[1] - c[0] >= 2]
    if not clips:
        raise ValueError("no usable clips")
    clips.sort()
    total, kept = 0.0, []
    for a, b in clips:                                   # trim to the Shorts length budget
        b = min(b, a + (hi - total))
        if b - a >= 2:
            kept.append([a, b])
            total += b - a
        if total >= hi - 0.5:
            break
    if total < lo:
        raise ValueError(f"scene only {total:.0f} s long; need {lo}-{hi} s")
    if not str(p.get("hook", "")).strip():
        raise ValueError("missing hook")
    p["clips"] = kept
    p["hook"] = re.sub(r"\s+", " ", p["hook"]).strip().upper()
    p.setdefault("title", "This scene #Shorts")
    p.setdefault("description", "")
    p.setdefault("tags", [])
    return p


def _spoken(line, clips, transcript):
    """Is this line really said in these clips? (a quote on screen must be a real quote)"""
    norm = lambda t: " ".join(re.sub(r"[^a-z0-9 ]", "", t.lower().replace("-", " ")).split())
    said = " ".join(w["word"] for a, b in clips for w in words_in_range(transcript, a, b))
    return norm(line) in norm(said)


def make_edit_plan(meta, transcript, duration, cfg):
    from .formats import SAFE, menu, originality, recent, recent_titles
    from .plan import WeakPlan, _ask_gemini, _gemini_keys, check_format
    from .thumbs import THUMB_FIELDS, THUMB_RULES
    from .upload import UPLOAD_LOG
    e = cfg.get("edit", {})
    path = ROOT / "plans" / f"{meta['identifier']}.edit.json"
    if path.exists():
        print(f"[edit] using {path.relative_to(ROOT)}")
        return check_plan(read_json(path), duration, e.get("min_seconds", 20), e.get("max_seconds", 58))
    avoid = recent("edit", UPLOAD_LOG, cfg)
    print(f"[edit] formats not to repeat: {', '.join(avoid) or 'none'}")
    prompt = RULES.format(lo=e.get("min_seconds", 20) + 10, hi=e.get("max_seconds", 58) - 3, duration=duration,
                          formats=menu("edit", avoid), recent=originality(recent_titles(UPLOAD_LOG)),
                          thumb=THUMB_FIELDS, thumb_rules=THUMB_RULES, safe=SAFE,
                          title=meta["title"], year=meta.get("year", ""), url=meta["source_url"],
                          transcript=compact(transcript))
    if not _gemini_keys():
        p = ROOT / "plans" / f"{meta['identifier']}.edit.prompt.txt"
        p.parent.mkdir(exist_ok=True)
        p.write_text(prompt, encoding="utf-8")
        raise SystemExit(f"No GEMINI_API_KEY_1. Prompt saved to {p.relative_to(ROOT)}; save the JSON reply as "
                         f"plans/{meta['identifier']}.edit.json and run again.")

    def check(p):
        p = check_plan(p, duration, e.get("min_seconds", 20), e.get("max_seconds", 58))
        seconds = sum(b - a for a, b in p["clips"])
        line = p["hook"]
        p["_said"] = p.get("format") == "quote" and _spoken(line, p["clips"], transcript)
        try:
            check_format(p, "edit", avoid, seconds)
        except WeakPlan:
            _own_words(p)
            raise
        if p["format"] == "quote" and not p["_said"]:
            _own_words(p)
            raise WeakPlan("the hook is not said in your clips: copy a line exactly from the transcript", p, seconds)
        return p
    plan = _ask_gemini(prompt, duration, cfg, check=check)
    write_json(path, plan)
    return plan


# --------------------------------------------------------------------------- layout
def _font(size):
    from PIL import ImageFont
    return ImageFont.truetype(str(ROOT / "fonts" / "Montserrat-Black.ttf"), size)


def banner_png(text, out, width=1080, height=300, pad=60):
    """White banner with bold black text, auto-sized to fit in at most 3 lines."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    words = text.split()
    for size in range(78, 30, -2):
        f = _font(size)
        lines, cur = [], ""
        for w in words:
            t = f"{cur} {w}".strip()
            if d.textlength(t, font=f) <= width - 2 * pad:
                cur = t
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        lh = int(size * 1.12)
        if len(lines) <= 3 and lh * len(lines) <= height - 50:
            break
    y = (height - lh * len(lines)) // 2
    for line in lines:
        d.text(((width - d.textlength(line, font=f)) / 2, y), line, font=f, fill="black")
        y += lh
    img.save(out)
    return out


def layout(info, cfg):
    """(frame w, frame h, banner y, footage y): banner + footage block centred vertically."""
    W, H = cfg["video"]["width"], cfg["video"]["height"]
    e = cfg.get("edit", {})
    aspect = e.get("aspect", "auto")
    if aspect == "9:16" and info["height"] >= 720:       # full-height picture, the words lie over it
        return W, H, 170, 0, e.get("banner_height", 300)
    if aspect in ("auto", "9:16"):
        aspect = "4:5" if info["height"] >= 720 else "1:1"
    fw, fh = (W, W * 5 // 4) if aspect == "4:5" else (W, W)
    bh = e.get("banner_height", 300)
    top = (H - bh - fh) // 2
    return fw, fh, top, top + bh, bh


# --------------------------------------------------------------------------- captions
def _ts(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _own_words(p):
    """If this plan has to be used after all, its title must not pass off a line nobody says as a quote, or be too
    short: the thumbnail's words take its place."""
    if p.get("format") in ("quote", "slow_burn") and (len(p["hook"].split()) < 5 or not p["_said"]):
        words = str(p.get("thumbnail_text") or "").strip().upper()
        if len(words.split()) >= 3:
            p["hook"], p["_said"] = words, False


def hook_png(plan, out, cfg, key, width, height):
    """The hook in the format's style: white banner, or a colour box / outlined words on transparent."""
    style = cfg.get("edit", {}).get("banner_style", "white")
    text = f'"{plan["hook"]}"' if plan.get("format") == "quote" and plan.get("_said") else plan["hook"]
    if style == "white":
        return banner_png(text, out, width, height)
    from PIL import Image
    from .banner import palette_for, title_banner
    png, h = title_banner(text, Path(out).with_suffix(".title.png"), width, palette_for(key), max_size=92,
                          max_lines=3, style=style)
    canvas = Image.new("RGBA", (width, max(height, h)), (0, 0, 0, 0))
    with Image.open(png) as im:
        canvas.paste(im, (0, (canvas.height - h) // 2))
    canvas.save(out)
    return out


def neon_ass(words, out, cfg, y):
    """1-3 word chunks, bold italic caps; each chunk glows in the next neon colour, spoken word lit."""
    W, H = cfg["video"]["width"], cfg["video"]["height"]
    size = cfg.get("edit", {}).get("caption_size", 78)
    glow_colours = cfg.get("edit", {}).get("glow") or GLOW
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Neon,Montserrat Black,{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,-1,0,0,100,100,1,0,1,4,0,5,60,60,0,1
Style: Glow,Montserrat Black,{size},&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00000000,0,-1,0,0,100,100,1,0,1,9,0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    clean = [dict(w, word=re.sub(r"[{}\\]", "", w["word"]).strip().upper()) for w in words]
    clean = [w for w in clean if w["word"]]
    chunks, cur = [], []
    for w in clean:
        cur.append(w)
        if len(cur) >= 3 or re.search(r"[.,!?;:]$", w["word"]) or len(" ".join(x["word"] for x in cur)) > 14:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    pos = f"\\pos({W // 2},{y})"
    lines = []
    for ci, ch in enumerate(chunks):
        col = glow_colours[ci % len(glow_colours)]
        end_all = min(chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else ch[-1]["end"] + 0.4, ch[-1]["end"] + 0.7)
        toks = [re.sub(r"[.,;:]+$", "", w["word"]) for w in ch]
        for wi, w in enumerate(ch):
            st = ch[0]["start"] if wi == 0 else w["start"]
            en = ch[wi + 1]["start"] if wi + 1 < len(ch) else end_all
            if en <= st:
                continue
            lit = " ".join(f"{{\\c{col}}}{t}{{\\c&H00FFFFFF&}}" if k == wi else t for k, t in enumerate(toks))
            glow = " ".join(f"{{\\3c{col}\\alpha&H00&}}{t}" if k == wi else f"{{\\alpha&HFF&}}{t}"
                            for k, t in enumerate(toks))
            pop = "\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)" if wi == 0 else ""
            lines.append(f"Dialogue: 0,{_ts(st)},{_ts(en)},Glow,,0,0,0,,{{{pos}\\blur8{pop}}}{glow}")
            lines.append(f"Dialogue: 1,{_ts(st)},{_ts(en)},Neon,,0,0,0,,{{{pos}{pop}}}{lit}")
    Path(out).write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------------- render
def render_edit(film, info, plan, transcript, out_path, cfg, workdir):
    from .assemble import _filter_path, ENC, AFMT
    from .framing import face_center_x
    e = cfg.get("edit", {})
    tmp = Path(workdir) / "edit"
    tmp.mkdir(parents=True, exist_ok=True)
    W, H, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    fw, fh, banner_y, foot_y, bh = layout(info, cfg)
    clips = plan["clips"]

    colour = _colourize(film, info, clips, cfg, tmp)
    banner = hook_png(plan, tmp / "banner.png", cfg, Path(out_path).stem, W, bh)

    # captions: dialogue words of every clip, shifted onto the edit's timeline
    words, t0 = [], 0.0
    for a, b in clips:
        for w in words_in_range(transcript, a, b):
            words.append({"start": w["start"] + t0, "end": w["end"] + t0, "word": w["word"]})
        t0 += b - a
    total = t0
    ass = neon_ass(words, tmp / "captions.ass", cfg, foot_y + int(fh * (0.72 if fh == H else 0.84)))

    target = fw / fh
    grade = e.get("grade", "eq=contrast=1.18:saturation=1.22,unsharp=5:5:1.0")
    inputs, parts = [], []
    for i, (a, b) in enumerate(clips):
        d = b - a
        if colour.get(i):
            inputs += ["-t", f"{d:.3f}", "-i", str(colour[i])]
        else:
            inputs += ["-ss", f"{a:.3f}", "-t", f"{d:.3f}", "-i", str(film)]
        src_ratio = info["width"] / info["height"]
        if src_ratio > target:                               # crop the sides around the faces
            cw = int(info["height"] * target) // 2 * 2
            cx = face_center_x(film, a, b)
            x = int(min(max(cx * info["width"] - cw / 2, 0), info["width"] - cw))
            crop = f"crop={cw}:ih:{x}:0"
        else:
            ch = int(info["width"] / target) // 2 * 2
            crop = f"crop=iw:{ch}:0:(ih-{ch})/2"
        fade = f"afade=t=in:d=0.04,afade=t=out:st={max(0, d - 0.06):.3f}:d=0.06"
        parts.append(f"[{i}:v]{crop},scale={fw}:{fh}:flags=lanczos,{grade},fps={fps},setsar=1,format=yuv420p,"
                     f"trim=duration={d:.3f},setpts=PTS-STARTPTS[v{i}];"
                     f"[{i}:a]{AFMT},atrim=duration={d:.3f},asetpts=PTS-STARTPTS,{fade},apad=whole_dur={d:.3f}[a{i}];")
    k = len(clips)
    inputs += ["-loop", "1", "-i", str(banner)]
    graph = "".join(parts) + "".join(f"[v{i}][a{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=1[cv][ca];"
    graph += (f"color=black:s={W}x{H}:r={fps}:d={total:.3f}[bg];[bg][cv]overlay=0:{foot_y}:eof_action=pass[b1];"
              f"[b1][{k}:v]overlay=0:{banner_y}:shortest=1[b2];"
              f"[b2]subtitles='{_filter_path(ass)}':fontsdir='{_filter_path(ROOT / 'fonts')}'[vout];")

    from .music import pick_track
    track, credit = pick_track(cfg, kind="edit")
    lufs = cfg["audio"]["loudness"]
    if track:
        plan["music_credit"] = credit
        inputs += ["-stream_loop", "-1", "-i", str(track)]
        slow = e.get("music_slowdown", 0.88)
        fx = f"aresample=44100,asetrate={44100 * slow:.0f},aresample=48000," if slow and slow != 1 else ""
        fx += "aecho=0.8:0.9:60:0.35," if e.get("music_reverb", True) else ""
        graph += (f"[{k + 1}:a]{fx}{AFMT},loudnorm=I={e.get('music_lufs', -27)}:TP=-4,{AFMT},"
                  f"afade=t=in:d=0.8,afade=t=out:st={max(0, total - 1.8):.2f}:d=1.8[m];"
                  f"[ca]loudnorm=I=-16:TP=-2,{AFMT}[dlg];"
                  f"[dlg][m]amix=inputs=2:duration=first:normalize=0,loudnorm=I={lufs}:TP=-1.5:LRA=11[aout]")
        print(f"[edit] music: {track.name}")
    else:
        graph += f"[ca]loudnorm=I={lufs}:TP=-1.5:LRA=11[aout]"
    run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-t", f"{total:.3f}", *ENC, "-movflags", "+faststart", str(out_path)])
    print(f"[edit] done: {out_path} ({total:.1f}s, {k} cuts, {'colourized' if colour else 'original colour'})")
    return total


def _colourize(film, info, clips, cfg, tmp):
    """Colourized copies of the clips of a black-and-white film, all or nothing within the budget."""
    import time
    c = cfg.get("colorize", {})
    if not c.get("enabled", True):
        return {}
    try:
        from .colorize import Colorizer, is_black_and_white
        if not is_black_and_white(film, info["duration"]):
            return {}
        start = time.time()
        budget = float(c.get("budget_minutes", 10)) * 60
        col = Colorizer()
        if col.plan(film, info, sum(b - a for a, b in clips), budget) is None:
            print("[color] would take longer than the budget; keeping black-and-white")
            return {}
        out = {}
        for i, (a, b) in enumerate(clips):
            out[i] = col.colorize_clip(film, info, a, b - a, tmp / f"colour_{i:02d}.mp4", start + budget)
        print(f"[color] colourized {len(out)} clips in {(time.time() - start) / 60:.1f} min")
        return out
    except Exception as e:
        print(f"[color] skipped ({e}); keeping black-and-white")
        return {}
