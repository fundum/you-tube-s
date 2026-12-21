"""Automatic colourization of black-and-white clips (Zhang et al. 2016 model, OpenCV DNN, CPU).

Only the few clips used in the Short are colourized, never the whole film, and only when the whole
job fits in the time budget (colorize.budget_minutes); otherwise the Short stays black-and-white.
"""
import hashlib
import subprocess
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from .common import ROOT

MODEL_DIR = ROOT / "models" / "colorization"
# Network definition and cluster centres come from the authors' repo (github.com/richzhang/colorization,
# caffe branch); the weights file is a mirror of their original release. All three are pinned by SHA-256.
FILES = {
    "colorization_deploy_v2.prototxt": (
        "https://raw.githubusercontent.com/richzhang/colorization/caffe/colorization/models/colorization_deploy_v2.prototxt",
        "d16418cef8df4ccd703a55ae0ef3960861d5010418f77c90d0a47689998a7169"),
    "pts_in_hull.npy": (
        "https://raw.githubusercontent.com/richzhang/colorization/caffe/colorization/resources/pts_in_hull.npy",
        "b5dec01315c34f43f1c8c089e84c45ae35d1838d8e77ed0e7ca930f79ffa450e"),
    "colorization_release_v2.caffemodel": (
        "https://huggingface.co/spaces/BilalSardar/Black-N-White-To-Color/resolve/main/colorization_release_v2.caffemodel",
        "f5af1e602646328c792e1094f9876fe9cd4c09ac46fa886e5708a1abc89137b1"),
}


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_models():
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, (url, sha) in FILES.items():
        p = MODEL_DIR / name
        if p.exists() and _sha256(p) == sha:
            continue
        print(f"[color] downloading {name}")
        tmp = p.with_suffix(p.suffix + ".part")
        urllib.request.urlretrieve(url, tmp)
        if _sha256(tmp) != sha:
            tmp.unlink()
            raise RuntimeError(f"checksum mismatch for {name}")
        tmp.replace(p)


def is_black_and_white(video_path, duration, samples=16, threshold=14.0):
    """Median colour saturation of frames spread over the film (0-255 scale); low = black-and-white."""
    cap = cv2.VideoCapture(str(video_path))
    sats = []
    for t in np.linspace(duration * 0.1, duration * 0.9, samples):
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        hsv = cv2.cvtColor(cv2.resize(frame, (160, 120)), cv2.COLOR_BGR2HSV)
        sats.append(float(np.mean(hsv[:, :, 1])))
    cap.release()
    return bool(sats) and float(np.median(sats)) < threshold


class Colorizer:
    def __init__(self, saturation=1.05, chroma_every=2, smoothing=0.5, neutralize=0.6):
        ensure_models()
        self.net = cv2.dnn.readNetFromCaffe(str(MODEL_DIR / "colorization_deploy_v2.prototxt"),
                                            str(MODEL_DIR / "colorization_release_v2.caffemodel"))
        pts = np.load(MODEL_DIR / "pts_in_hull.npy").transpose().reshape(2, 313, 1, 1).astype(np.float32)
        self.net.getLayer(self.net.getLayerId("class8_ab")).blobs = [pts]
        self.net.getLayer(self.net.getLayerId("conv8_313_rh")).blobs = [np.full((1, 313), 2.606, np.float32)]
        self.saturation, self.every, self.smoothing = saturation, max(1, chroma_every), smoothing
        self.neutralize = neutralize

    def _ab(self, bgr):
        small = cv2.resize(bgr, (224, 224)).astype(np.float32) / 255.0
        L = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)[:, :, 0] - 50
        self.net.setInput(cv2.dnn.blobFromImage(L))
        ab = self.net.forward()[0].transpose(1, 2, 0)            # 56x56x2
        return ab - self.neutralize * ab.mean(axis=(0, 1))       # partial grey-world: removes the sepia cast

    def colorize_frames(self, frames):
        """Yields colourized BGR frames. Chroma is predicted every `every` frames and smoothed over time;
        a scene cut forces a fresh prediction without smoothing, so colours never bleed across shots."""
        ab_prev, thumb_prev, since = None, None, 0
        for bgr in frames:
            thumb = cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (64, 48)).astype(np.float32)
            cut = thumb_prev is None or float(np.mean(np.abs(thumb - thumb_prev))) > 28
            thumb_prev = thumb
            if cut:
                ab_prev, since = self._ab(bgr), 0
            elif since >= self.every:
                ab_prev, since = self.smoothing * ab_prev + (1 - self.smoothing) * self._ab(bgr), 0
            since += 1
            h, w = bgr.shape[:2]
            lab = cv2.cvtColor(bgr.astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB)
            lab[:, :, 1:] = cv2.resize(ab_prev, (w, h)) * self.saturation
            out = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
            yield (np.clip(out, 0, 1) * 255).astype(np.uint8)

    def measure(self, video_path, at, n=6):
        """(seconds per model call, seconds per frame for everything else) on this machine."""
        cap = cv2.VideoCapture(str(video_path))
        cap.set(cv2.CAP_PROP_POS_MSEC, at * 1000)
        frames = [f for ok, f in (cap.read() for _ in range(n)) if ok]
        cap.release()
        if not frames:
            return 1.0, 0.05
        self._ab(frames[0])                                       # warm-up
        t = time.perf_counter()
        for f in frames:
            self._ab(f)
        net = (time.perf_counter() - t) / len(frames)
        every, self.every = self.every, 10 ** 9                   # time the per-frame part alone
        t = time.perf_counter()
        for _ in self.colorize_frames(frames):
            pass
        self.every = every
        rest = max(0.0, (time.perf_counter() - t - net) / len(frames))
        return net, rest

    def plan(self, video_path, info, total_seconds, budget_seconds, choices=(2, 3, 4, 6, 8)):
        """Pick the densest chroma step that fits the budget; None if even the sparsest doesn't."""
        net, rest = self.measure(video_path, info["duration"] * 0.3)
        frames = total_seconds * (info["fps"] or 25.0)
        for every in choices:
            calls = frames / every * 1.15                          # +15 % for extra calls at scene cuts
            est = (calls * net + frames * rest) * 1.2 + 15         # +20 % and encoding overhead
            print(f"[color] every {every} frames: ~{est / 60:.1f} min (budget {budget_seconds / 60:.0f})")
            if est <= budget_seconds:
                self.every = every
                return est
        return None

    def colorize_clip(self, film, info, start, dur, out_path, deadline):
        """Colourized copy of film[start:start+dur] with its original audio. Raises TimeoutError past deadline."""
        w, h, fps = info["width"], info["height"], info["fps"] or 25.0
        reader = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                                   "-i", str(film), "-an", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                                  stdout=subprocess.PIPE)
        cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
               "-r", f"{fps:.5f}", "-i", "-"]
        if info["has_audio"]:
            cmd += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(film), "-map", "0:v", "-map", "1:a",
                    "-c:a", "aac", "-b:a", "192k"]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-shortest", str(out_path)]
        writer = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        size = w * h * 3

        def frames():
            while True:
                buf = reader.stdout.read(size)
                if len(buf) < size:
                    return
                if time.time() > deadline:
                    raise TimeoutError("colourization time budget used up")
                yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)

        try:
            for frame in self.colorize_frames(frames()):
                writer.stdin.write(frame.tobytes())
        finally:
            reader.kill()
            writer.stdin.close()
            writer.wait()
        if writer.returncode != 0:
            raise RuntimeError(f"ffmpeg failed writing {out_path}")
        return out_path
