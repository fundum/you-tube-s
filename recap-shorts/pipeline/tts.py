"""Narration audio + word timings."""
import asyncio
from pathlib import Path

from .common import audio_duration, run


async def _edge(text, mp3_path, voice, rate, pitch):
    import edge_tts

    words = []
    comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    with open(mp3_path, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append({"start": start, "end": start + chunk["duration"] / 1e7, "word": chunk["text"]})
    return words


def _spread_words(text, duration):
    """Approximate word timings by character length (used by the offline engine)."""
    toks = text.split()
    total = sum(len(t) + 2 for t in toks)
    t, out = 0.0, []
    for tok in toks:
        d = duration * (len(tok) + 2) / total
        out.append({"start": t, "end": t + d * 0.9, "word": tok})
        t += d
    return out


def synthesize(text, out_wav, cfg):
    """Writes a 48 kHz stereo WAV; returns (duration, words)."""
    out_wav = Path(out_wav)
    t = cfg["tts"]
    engine = t["engine"]
    if engine == "edge":
        mp3 = out_wav.with_suffix(".mp3")
        try:
            words = asyncio.run(_edge(text, mp3, t["voice"], t["rate"], t["pitch"]))
            run(["ffmpeg", "-y", "-i", str(mp3), "-ar", "48000", "-ac", "2", str(out_wav)])
        except Exception as e:                      # service unreachable: fall back so the run still finishes
            print(f"[tts] edge-tts failed ({e}); falling back to espeak")
            engine = "espeak"
    if engine != "edge":
        raw = out_wav.with_suffix(".raw.wav")
        run(["espeak-ng", "-v", "en-us+m3", "-s", "165", "-p", "35", "-w", str(raw), text])
        run(["ffmpeg", "-y", "-i", str(raw), "-af", "lowpass=6000,volume=1.6", "-ar", "48000", "-ac", "2", str(out_wav)])
        words = None
    dur = audio_duration(out_wav)
    if not words:
        words = _spread_words(text, dur)
    return dur, words
