"""Narration audio + word timings."""
import asyncio
import re
import time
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


def _as_written(words, text):
    """The voice service returns bare words; give them back the script's capitals and punctuation, so captions read
    properly and break at the end of a sentence."""
    norm = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())
    toks, k = text.split(), 0
    for w in words:
        for j in range(k, min(k + 4, len(toks))):
            if norm(w["word"]) and norm(toks[j]) == norm(w["word"]):
                w["word"], k = toks[j].strip("*\"“”"), j + 1
                break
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


# Studio-style narration polish: cut rumble, a touch of warmth, soften harsh "s" sounds, even out the level,
# and a faint room so the synthetic voice sits in the mix instead of sounding dry and robotic.
POLISH = ("highpass=f=75,equalizer=f=180:t=q:w=1.2:g=2,equalizer=f=3200:t=q:w=1.5:g=-1.5,deesser=i=0.45,"
          "acompressor=threshold=-20dB:ratio=3:attack=6:release=90:makeup=2.5,"
          "aecho=0.9:0.6:28|47:0.10|0.06,alimiter=limit=0.95")


def synthesize(text, out_wav, cfg):
    """Writes a 48 kHz stereo WAV; returns (duration, words)."""
    out_wav = Path(out_wav)
    t = cfg["tts"]
    engine = t["engine"]
    if engine == "edge":
        mp3 = out_wav.with_suffix(".mp3")
        voices = [t["voice"]] + [v for v in [t.get("fallback_voice")] if v and v != t["voice"]]
        last = None
        for voice in voices:                        # the service drops connections now and then: retry
            for attempt in range(4):
                try:
                    words = _as_written(asyncio.run(_edge(text, mp3, voice, t["rate"], t["pitch"])), text)
                    af = ["-af", POLISH] if t.get("polish") else []
                    run(["ffmpeg", "-y", "-i", str(mp3), *af, "-ar", "48000", "-ac", "2", str(out_wav)])
                    last = None
                    break
                except Exception as e:
                    last = e
                    time.sleep(3 * (attempt + 1))
            if last is None:
                break
            print(f"[tts] {voice} unavailable ({str(last)[:120]})")
        if last is not None:                        # service unreachable: fall back so the run still finishes
            print("[tts] falling back to espeak")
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
