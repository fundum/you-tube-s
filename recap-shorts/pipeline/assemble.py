"""Render every segment to vertical video with captions, then join, add music and normalise loudness."""
import random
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


def _subs(ass_path):
    return f"subtitles='{_filter_path(ass_path)}':fontsdir='{_filter_path(ROOT / 'fonts')}'"


def _render_original(film, info, seg, transcript, out, cfg, mode, tmp):
    s, e = seg["start"], seg["end"]
    d = e - s
    cx = face_center_x(film, s, e) if mode == "crop" else 0.5
    ass = write_ass(words_in_range(transcript, s, e), tmp.with_suffix(".ass"), cfg, lowercase=False)
    vchain = filter_for_clip(info, cfg, mode, cx, "o")
    graph = f"[0:v]{vchain}[vf];[vf]{_subs(ass)}[vout];"
    inputs = ["-ss", f"{s:.3f}", "-t", f"{d:.3f}", "-i", str(film)]
    if info["has_audio"]:
        graph += f"[0:a]{AFMT}[aout]"
    else:
        inputs += ["-f", "lavfi", "-t", f"{d:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        graph += f"[1:a]{AFMT}[aout]"
    run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-t", f"{d:.3f}", *ENC, str(out)])
    return d


def _render_voiceover(film, info, seg, out, cfg, mode, tmp):
    voice = tmp.with_suffix(".voice.wav")
    vdur, words = synthesize(seg["text"], voice, cfg)
    total = vdur + 0.25                               # small breath between lines
    clips = seg["clips"]
    lengths = [b - a for a, b in clips]
    L = sum(lengths)
    inputs, vparts, aparts = [], [], []
    for i, ((a, _), ln) in enumerate(zip(clips, lengths)):
        di = min(total * ln / L, info["duration"] - a)
        inputs += ["-ss", f"{a:.3f}", "-t", f"{di:.3f}", "-i", str(film)]
        cx = face_center_x(film, a, a + di) if mode == "crop" else 0.5
        vparts.append(f"[{i}:v]{filter_for_clip(info, cfg, mode, cx, str(i))},trim=duration={di:.3f}[v{i}];")
        if info["has_audio"]:
            aparts.append(f"[{i}:a]{AFMT},atrim=duration={di:.3f},apad=whole_dur={di:.3f}[a{i}];")
    k = len(clips)
    inputs += ["-i", str(voice)]
    ass = write_ass(words, tmp.with_suffix(".ass"), cfg, lowercase=True)
    graph = "".join(vparts) + "".join(f"[v{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=0[vc];[vc]{_subs(ass)}[vout];"
    duck = cfg["audio"]["duck_original"]
    if info["has_audio"] and duck > 0:
        graph += "".join(aparts) + "".join(f"[a{i}]" for i in range(k)) + f"concat=n={k}:v=0:a=1,volume={duck}[bed];"
        graph += f"[{k}:a]{AFMT},apad[vo];[bed][vo]amix=inputs=2:duration=first:normalize=0[aout]"
    else:
        graph += f"[{k}:a]{AFMT},apad,atrim=duration={total:.3f}[aout]"
    run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
         "-t", f"{total:.3f}", *ENC, str(out)])
    return total


def assemble(film, info, plan, transcript, out_path, cfg, workdir):
    tmpdir = Path(workdir) / "segments"
    tmpdir.mkdir(parents=True, exist_ok=True)
    mode = choose_mode(info, cfg)
    print(f"[assemble] framing: {mode}")
    parts, total = [], 0.0
    for i, seg in enumerate(plan["segments"]):
        out = tmpdir / f"seg_{i:02d}.mp4"
        tmp = tmpdir / f"seg_{i:02d}"
        if seg["mode"] == "original_audio":
            d = _render_original(film, info, seg, transcript, out, cfg, mode, tmp)
        else:
            d = _render_voiceover(film, info, seg, out, cfg, mode, tmp)
        total += d
        parts.append(out)
        print(f"[assemble] {i + 1}/{len(plan['segments'])} {seg['mode']:<15} {d:5.1f}s")

    listfile = tmpdir / "list.txt"
    listfile.write_text("".join(f"file '{Path(p).resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    joined = tmpdir / "joined.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy", str(joined)])

    tracks = [p for p in (ROOT / "music").glob("*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]
    lufs = cfg["audio"]["loudness"]
    if tracks:
        music = random.choice(tracks)
        mv = cfg["audio"]["music_volume"]
        graph = (f"[1:a]{AFMT},volume={mv},afade=t=out:st={max(0, total - 2):.2f}:d=2[m];"
                 f"[0:a][m]amix=inputs=2:duration=first:normalize=0,loudnorm=I={lufs}:TP=-1.5:LRA=11[a]")
        run(["ffmpeg", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music), "-filter_complex", graph,
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
             "-movflags", "+faststart", str(out_path)])
    else:
        run(["ffmpeg", "-y", "-i", str(joined), "-af", f"loudnorm=I={lufs}:TP=-1.5:LRA=11", "-c:v", "copy",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(out_path)])
    print(f"[assemble] done: {out_path} ({total:.1f}s)")
    return total
