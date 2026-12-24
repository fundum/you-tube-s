"""Render every segment to vertical video with captions, then join, add music and normalise loudness."""
from pathlib import Path

from .captions import write_ass
from .common import ROOT, run
from .framing import choose_mode, face_center_x, filter_for_clip
from .transcribe import words_in_range
from .tts import synthesize

ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
AFMT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"


def _filter_path(p):
    """Path usable inside an ffmpeg filter option (forward slashes, escaped drive colon on Windows)."""
    return Path(p).resolve().as_posix().replace(":", r"\:")


def _subs(ass_path, cfg=None):
    if cfg is not None and not cfg["captions"].get("enabled", True):
        return "null"
    return f"subtitles='{_filter_path(ass_path)}':fontsdir='{_filter_path(ROOT / 'fonts')}'"


_COLOUR = {}          # (start, dur) -> colourized clip path, filled by _colourize_all


def _src(film, start, dur):
    """ffmpeg input args for film[start:start+dur]: the colourized copy when there is one."""
    clip = _COLOUR.get((round(start, 3), round(dur, 3)))
    if clip:
        return ["-t", f"{dur:.3f}", "-i", str(clip)]
    return ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(film)]


def _vo_ranges(seg, info):
    """Film ranges (start, dur) a voiceover segment shows; its voice must already be synthesized."""
    total = seg["_voice"][1] + 0.25                   # small breath between lines
    lengths = [b - a for a, b in seg["clips"]]
    L = sum(lengths)
    return total, [(a, min(total * ln / L, info["duration"] - a)) for (a, _), ln in zip(seg["clips"], lengths)]


def _colourize_all(film, info, plan, cfg, tmpdir):
    """Colourize every clip of a black-and-white film, or none: all-or-nothing within the time budget."""
    import time
    c = cfg.get("colorize", {})
    _COLOUR.clear()
    if not c.get("enabled", True):
        return
    from .colorize import Colorizer, is_black_and_white
    if not is_black_and_white(film, info["duration"]):
        print("[color] film is already in colour")
        return
    ranges = []
    for seg in plan["segments"]:
        if seg["mode"] == "original_audio":
            ranges.append((seg["start"], seg["end"] - seg["start"]))
        else:
            ranges += _vo_ranges(seg, info)[1]
    budget = float(c.get("budget_minutes", 10)) * 60
    start_t = time.time()
    try:
        col = Colorizer()
        est = col.plan(film, info, sum(d for _, d in ranges), budget - (time.time() - start_t))
    except Exception as e:
        print(f"[color] colourizer unavailable ({e}); keeping black-and-white")
        return
    if est is None:
        print("[color] would take longer than the budget; keeping black-and-white")
        return
    deadline = start_t + budget
    done = {}
    try:
        for i, (a, d) in enumerate(ranges):
            key = (round(a, 3), round(d, 3))
            if key not in done:
                done[key] = col.colorize_clip(film, info, a, d, tmpdir / f"colour_{i:02d}.mp4", deadline)
    except (TimeoutError, RuntimeError) as e:
        print(f"[color] stopped ({e}); keeping the whole Short black-and-white")
        return
    _COLOUR.update(done)
    print(f"[color] colourized {len(done)} clips in {(time.time() - start_t) / 60:.1f} min")


def _caption_y(info, cfg, mode):
    """Lower third of the film picture: inside the centred picture for blurfill, of the frame for crop."""
    W, H = cfg["video"]["width"], cfg["video"]["height"]
    if mode == "fit":
        return int(H * 0.84)
    if mode == "crop":
        return int(H * cfg["captions"].get("position", 0.66))
    pic_h = int(W * 1.08) // 2 * 2 * info["height"] / info["width"]        # same size as framing.blurfill
    return int((H - pic_h) / 2 + pic_h * 0.80)


def _make_banner(plan, cfg, tmpdir, key):
    """(png, y) of the on-screen title banner for this video, or None (title_banner.enabled: false)."""
    b = cfg.get("title_banner", {})
    if not b.get("enabled", True):
        return None
    import re
    text = (plan.get("hook") or re.sub(r"#\w+", "", plan.get("title", ""))).strip()
    if not text:
        return None
    from .banner import palette_for, title_banner
    W = cfg["video"]["width"]
    png, _ = title_banner(text, Path(tmpdir) / "title_banner.png", W, palette_for(key),
                          box_w=int(W * b.get("width", 0.92)), max_size=b.get("max_size", 88))
    return png, int(b.get("y", 190))


def _banner_graph(inputs, banner, d, until=None):
    """Append the banner input; return the filter turning [vs] into [vout] (only the first `until` s if set)."""
    if not banner or (until is not None and until <= 0.3):
        return "[vs]null[vout];"
    png, y = banner
    show = min(d, until) if until is not None else d
    bi = inputs.count("-i")
    inputs += ["-loop", "1", "-t", f"{show:.3f}", "-i", str(png)]
    fade = (f",fade=t=in:st=0:d=0.4:alpha=1,fade=t=out:st={max(0.0, show - 0.6):.3f}:d=0.6:alpha=1"
            if until is not None else "")
    return f"[{bi}:v]format=rgba{fade}[bn];[vs][bn]overlay=0:{y}:eof_action=pass[vout];"


def _render_original(film, info, seg, transcript, out, cfg, mode, tmp, banner=None, until=None):
    s, e = seg["start"], seg["end"]
    d = e - s
    cx = face_center_x(film, s, e) if mode == "crop" else 0.5
    ass = write_ass(words_in_range(transcript, s, e), tmp.with_suffix(".ass"), cfg, y=_caption_y(info, cfg, mode))
    vchain = filter_for_clip(info, cfg, mode, cx, "o")
    graph = f"[0:v]{vchain}[vf];[vf]{_subs(ass, cfg)}[vs];"
    inputs = _src(film, s, d)
    if info["has_audio"]:
        graph += f"[0:a]{AFMT}[aout];"
    else:
        inputs += ["-f", "lavfi", "-t", f"{d:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        graph += f"[1:a]{AFMT}[aout];"
    graph += _banner_graph(inputs, banner, d, until)
    graph = graph.rstrip(";")
    run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-t", f"{d:.3f}", *ENC, str(out)])
    return d


def _render_voiceover(film, info, seg, out, cfg, mode, tmp, banner=None, until=None):
    voice, _, words = seg["_voice"]
    total, ranges = _vo_ranges(seg, info)
    inputs, vparts, aparts = [], [], []
    for i, (a, di) in enumerate(ranges):
        inputs += _src(film, a, di)
        cx = face_center_x(film, a, a + di) if mode == "crop" else 0.5
        vparts.append(f"[{i}:v]{filter_for_clip(info, cfg, mode, cx, str(i))},trim=duration={di:.3f}[v{i}];")
        if info["has_audio"]:
            aparts.append(f"[{i}:a]{AFMT},atrim=duration={di:.3f},apad=whole_dur={di:.3f}[a{i}];")
    k = len(ranges)
    inputs += ["-i", str(voice)]
    ass = write_ass(words, tmp.with_suffix(".ass"), cfg, lowercase=True, y=_caption_y(info, cfg, mode))
    graph = "".join(vparts) + "".join(f"[v{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=0[vc];[vc]{_subs(ass, cfg)}[vs];"
    duck = cfg["audio"]["duck_original"]
    if info["has_audio"] and duck > 0:
        graph += "".join(aparts) + "".join(f"[a{i}]" for i in range(k)) + f"concat=n={k}:v=0:a=1,volume={duck}[bed];"
        graph += f"[{k}:a]{AFMT},apad[vo];[bed][vo]amix=inputs=2:duration=first:normalize=0[aout]"
    else:
        graph += f"[{k}:a]{AFMT},apad,atrim=duration={total:.3f}[aout]"
    graph += ";" + _banner_graph(inputs, banner, total, until)
    graph = graph.rstrip(";")
    run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-t", f"{total:.3f}", *ENC, str(out)])
    return total


def _merge(ranges, gap=0.05):
    """Join touching narration blocks so the music doesn't dip between consecutive voiceover segments."""
    out = []
    for a, b in ranges:
        if out and a - out[-1][1] <= gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def assemble(film, info, plan, transcript, out_path, cfg, workdir):
    tmpdir = Path(workdir) / "segments"
    tmpdir.mkdir(parents=True, exist_ok=True)
    mode = choose_mode(info, cfg)
    print(f"[assemble] framing: {mode}")
    for i, seg in enumerate(plan["segments"]):        # narration first: it fixes how long each clip runs
        if seg["mode"] == "voiceover":
            wav = tmpdir / f"seg_{i:02d}.voice.wav"
            seg["_voice"] = (wav, *synthesize(seg["text"], wav, cfg))
    _colourize_all(film, info, plan, cfg, tmpdir)
    banner = _make_banner(plan, cfg, tmpdir, Path(out_path).stem)
    show_for = cfg.get("title_banner", {}).get("seconds")       # None = the whole video (Shorts)
    parts, total, narration = [], 0.0, []
    for i, seg in enumerate(plan["segments"]):
        out = tmpdir / f"seg_{i:02d}.mp4"
        tmp = tmpdir / f"seg_{i:02d}"
        seg["_t"] = total                             # start time in the finished video (for chapters)
        until = None if show_for is None else float(show_for) - total
        if seg["mode"] == "original_audio":
            d = _render_original(film, info, seg, transcript, out, cfg, mode, tmp, banner, until)
        else:
            d = _render_voiceover(film, info, seg, out, cfg, mode, tmp, banner, until)
            narration.append((total, total + d))
        total += d
        parts.append(out)
        seg["_d"] = d
        print(f"[assemble] {i + 1}/{len(plan['segments'])} {seg['mode']:<15} {d:5.1f}s")

    listfile = tmpdir / "list.txt"
    listfile.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    joined = tmpdir / "joined.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy", str(joined)])

    from .music import pick_track
    music, credit = pick_track(cfg)
    lufs = cfg["audio"]["loudness"]
    if music and narration:
        plan["music_credit"] = credit
        print(f"[assemble] music: {music.name} (under the narration only)")
        mlufs, f = cfg["audio"].get("music_lufs", -33), 0.6   # f = fade in/out seconds at each narration block
        # 1 inside narration, 0 during real film dialogue, with short ramps at every edge
        env = "+".join(f"min(clip((t-{a:.2f})/{f},0,1),clip(({b:.2f}-t)/{f},0,1))" for a, b in _merge(narration))
        graph = (f"[1:a]{AFMT},loudnorm=I={mlufs}:TP=-6,{AFMT},volume='{env}':eval=frame[m];"
                 f"[0:a][m]amix=inputs=2:duration=first:normalize=0,loudnorm=I={lufs}:TP=-1.5:LRA=11[a]")
        run(["ffmpeg", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music), "-filter_complex", graph,
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
             "-movflags", "+faststart", str(out_path)])
    else:
        run(["ffmpeg", "-y", "-i", str(joined), "-af", f"loudnorm=I={lufs}:TP=-1.5:LRA=11", "-c:v", "copy",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(out_path)])
    print(f"[assemble] done: {out_path} ({total:.1f}s)")
    return total
