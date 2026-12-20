"""Centre-screen ASS captions: sentence case for film dialogue, lowercase for the narrator."""
from pathlib import Path


def _ts(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(word):
    return word.replace("{", "").replace("}", "").replace("\\", "")


def write_ass(words, out_path, cfg, lowercase=False):
    c, v = cfg["captions"], cfg["video"]
    margin_v = int(v["height"] * (1 - c.get("position", 0.5)))
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {v['width']}
PlayResY: {v['height']}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{c['font']},{c['size']},&H00FFFFFF,&H00FFFFFF,&H00101010,&H96000000,-1,-1,0,0,100,100,0,0,1,3,5,2,80,80,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    n = max(1, c["words_per_line"])
    chunks = [words[i:i + n] for i in range(0, len(words), n)]
    for ci, chunk in enumerate(chunks):
        toks = [_clean(w["word"]).lower() if lowercase else _clean(w["word"]) for w in chunk]
        chunk_end = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else chunk[-1]["end"] + 0.3
        chunk_end = min(chunk_end, chunk[-1]["end"] + 0.6)
        if not c["highlight"]:
            lines.append(f"Dialogue: 0,{_ts(chunk[0]['start'])},{_ts(chunk_end)},Cap,,0,0,0,,{' '.join(toks)}")
            continue
        for wi, w in enumerate(chunk):
            start = w["start"]
            end = chunk[wi + 1]["start"] if wi + 1 < len(chunk) else chunk_end
            text = " ".join(
                (f"{{\\c{c['highlight_colour']}}}{t}{{\\c&H00FFFFFF&}}" if k == wi else t) for k, t in enumerate(toks))
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{text}")
    Path(out_path).write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return out_path
