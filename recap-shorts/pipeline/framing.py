"""Framing: face-aware 9:16 crop, the full frame over a blurred background, or 16:9 "fit" for long videos."""
import cv2
import numpy as np

from .common import ROOT

_cascade = None


def _faces():
    global _cascade
    if _cascade is None:
        _cascade = cv2.CascadeClassifier(str(ROOT / "models" / "haarcascade_frontalface_default.xml"))
    return _cascade


def face_center_x(video_path, start, end, samples=6):
    """Median horizontal centre (0-1) of the biggest face across a clip, or 0.5 if none."""
    cap = cv2.VideoCapture(str(video_path))
    xs = []
    for t in np.linspace(start + 0.2, max(start + 0.3, end - 0.2), samples):
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        h, w = frame.shape[:2]
        scale = min(1.0, 480 / h)
        small = cv2.resize(frame, (int(w * scale), int(h * scale)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        found = _faces().detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
        if len(found):
            x, y, fw, fh = max(found, key=lambda f: f[2] * f[3])
            xs.append((x + fw / 2) / small.shape[1])
    cap.release()
    return float(np.median(xs)) if xs else 0.5


def choose_mode(info, cfg):
    mode = cfg["video"]["framing"]
    if cfg["video"]["width"] > cfg["video"]["height"]:     # landscape (long videos): always the whole picture
        return "fit"
    if mode != "auto":
        return mode
    crop_w = info["height"] * 9 / 16
    return "crop" if crop_w >= cfg["video"]["min_crop_width"] and crop_w < info["width"] else "blurfill"


def filter_for_clip(info, cfg, mode, cx=0.5, tag="0"):
    """ffmpeg filter chain turning one source clip into W x H vertical video (input label in, output out)."""
    W, H, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    sharpen = ",unsharp=5:5:0.6" if cfg["video"]["sharpen"] else ""
    if mode == "fit":           # landscape: whole picture, height-filling, blurred copy behind any side bars
        return (f"split=2[bg{tag}][fg{tag}];"
                f"[bg{tag}]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
                f"boxblur=10:2,eq=brightness=-0.18,scale={W}:{H}[bgb{tag}];"
                f"[fg{tag}]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos{sharpen}[fgs{tag}];"
                f"[bgb{tag}][fgs{tag}]overlay=(W-w)/2:(H-h)/2,fps={fps},setsar=1,format=yuv420p")
    if mode == "crop":
        cw = int(info["height"] * 9 / 16) // 2 * 2
        x = int(min(max(cx * info["width"] - cw / 2, 0), info["width"] - cw))
        return f"crop={cw}:ih:{x}:0,scale={W}:{H}:flags=lanczos{sharpen},fps={fps},setsar=1,format=yuv420p"
    # blurfill: blurred cover background + the frame slightly zoomed in the middle
    fg_w = int(W * 1.08) // 2 * 2
    return (f"split=2[bg{tag}][fg{tag}];"
            f"[bg{tag}]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
            f"boxblur=12:2,eq=brightness=-0.12,scale={W}:{H}[bgb{tag}];"
            f"[fg{tag}]scale={fg_w}:-2:flags=lanczos{sharpen}[fgs{tag}];"
            f"[bgb{tag}][fgs{tag}]overlay=(W-w)/2:(H-h)/2,fps={fps},setsar=1,format=yuv420p")
