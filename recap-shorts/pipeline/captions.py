"""Word-by-word karaoke captions ("Hormozi style"): ALL CAPS, heavy sans-serif, thick outline, 2-3 words
at a time, the spoken word in yellow, a small pop-in per phrase, placed in the lower third of the picture."""
import re
from pathlib import Path

END_PUNCT = re.compile(r"[.,;:!?…]$")


def _ts(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _clean(word, upper):
    w = word.replace("{", "").replace("}", "").replace("\\", "").strip()
    w = re.sub(r"[.,;:…]+$", "", w)               # captions drop trailing commas/full stops; keep ? and !
    return w.upper() if upper else w


def _chunks(words, max_words, max_chars):
    """2-3 word phrases that end at punctuation and fit on one line."""
    out, cur = [], []
    for w in words:
        text = " ".join(x["word"] for x in cur + [w])
        if cur and (len(cur) >= max_words or len(text) > max_chars):
            out.append(cur)
            cur = []
        cur.append(w)
        if END_PUNCT.search(w["word"].strip()):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def write_ass(words, out_path, cfg, lowercase=False, y=None):
    """y = vertical centre of the captions in pixels (default: captions.position of the frame height)."""
    c, v = cfg["captions"], cfg["video"]
    W, H = v["width"], v["height"]
    y = int(y if y is not None else H * c.get("position", 0.66))
    upper = c.get("uppercase", True)
    hl = c["highlight_colour"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{c['font']},{c['size']},&H00FFFFFF,&H00FFFFFF,&H00000000,&H99000000,0,0,0,0,100,100,1,0,1,{c.get('outline', 6)},{c.get('shadow', 3)},5,70,70,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    pos = f"\\pos({W // 2},{y})"
    pop = "\\fscx82\\fscy82\\t(0,110,\\fscx100\\fscy100)" if c.get("pop", True) else ""
    lines = []
    chunks = _chunks(words, max(1, c["words_per_line"]), c.get("max_chars", 16))
    for ci, chunk in enumerate(chunks):
        toks = [_clean(w["word"], upper) for w in chunk]
        if not upper and lowercase:
            toks = [t.lower() for t in toks]
        chunk_end = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else chunk[-1]["end"] + 0.3
        chunk_end = min(chunk_end, chunk[-1]["end"] + 0.6)
        if not c["highlight"]:
            lines.append(f"Dialogue: 0,{_ts(chunk[0]['start'])},{_ts(chunk_end)},Cap,,0,0,0,,{{{pos}{pop}}}{' '.join(toks)}")
            continue
        for wi, w in enumerate(chunk):
            start = chunk[0]["start"] if wi == 0 else w["start"]
            end = chunk[wi + 1]["start"] if wi + 1 < len(chunk) else chunk_end
            if end <= start:
                continue
            text = " ".join((f"{{\\c{hl}}}{t}{{\\c&H00FFFFFF&}}" if k == wi else t) for k, t in enumerate(toks))
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{{{pos}{pop if wi == 0 else ''}}}{text}")
    Path(out_path).write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return out_path
