"""Dialogue transcript with word timestamps (faster-whisper, CPU)."""
from pathlib import Path

from .common import read_json, write_json


def _load_audio(video_path, sr=16000):
    """16 kHz mono float32 via ffmpeg — avoids faster-whisper's PyAV decoder, which breaks on new PyAV."""
    import subprocess

    import numpy as np
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video_path), "-vn", "-ac", "1",
                          "-ar", str(sr), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def transcribe(video_path, out_path, model_size="small", language="en"):
    out_path = Path(out_path)
    if out_path.exists():
        return read_json(out_path)
    from faster_whisper import WhisperModel

    print(f"[transcribe] whisper {model_size} on {Path(video_path).name} (CPU, can take a while)")
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(_load_audio(video_path), language=language, word_timestamps=True,
                                   vad_filter=True, beam_size=1)
    data = []
    for s in segments:
        data.append({
            "start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip(),
            "words": [{"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word.strip()}
                      for w in (s.words or []) if w.word.strip()],
        })
    write_json(out_path, data)
    print(f"[transcribe] {len(data)} lines")
    return data


def words_in_range(transcript, start, end):
    """Words fully inside [start, end], times made relative to start."""
    out = []
    for seg in transcript:
        if seg["end"] < start or seg["start"] > end:
            continue
        for w in seg["words"]:
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.05:
                out.append({"start": max(0.0, w["start"] - start), "end": min(end, w["end"]) - start,
                            "word": w["word"]})
    return out


def compact(transcript, max_chars=60000):
    """Timestamped lines for the planning prompt."""
    lines = [f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in transcript]
    text = "\n".join(lines)
    if len(text) > max_chars:            # very long films: keep every other line
        text = "\n".join(lines[::2])[:max_chars]
    return text
