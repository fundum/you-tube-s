"""
Autonomous daily YouTube Shorts generator + uploader.

Pipeline:
  1. Gemini (google-genai) picks a fresh topic and writes script + metadata (strict JSON)
  2. edge-tts renders the voiceover, ffprobe measures its exact duration
  3. Unsplash supplies 12 unique portrait images (one per narration beat), Pillow crops them to 1080x1920
     and builds a 1280x720 thumbnail
  4. ffmpeg renders a 1080x1920 30fps H.264/AAC MP4
  5. YouTube Data API v3 uploads the video and sets the custom thumbnail

Usage:
  python auto_youtube.py              # full run (first run opens browser for OAuth)
  python auto_youtube.py --auth-only  # only do the one-time YouTube authorization
  python auto_youtube.py --no-upload  # generate + render, but do not upload
  python auto_youtube.py --force      # upload even if today's 2-video limit is reached
  python auto_youtube.py --scheduled  # used by Task Scheduler (never opens a browser)
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

import requests
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

# --------------------------------------------------------------------------- #
# Paths & config
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "daily_output"
LOG_FILE = BASE_DIR / "run.log"
USED_TOPICS_FILE = BASE_DIR / "used_topics.json"
CLIENT_SECRET_FILE = BASE_DIR / "client_secret.json"
TOKEN_FILE = BASE_DIR / "token.json"

load_dotenv(BASE_DIR / ".env")

GEMINI_KEYS = [os.getenv("GEMINI_API_KEY_1", "").strip(), os.getenv("GEMINI_API_KEY_2", "").strip()]
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite").strip()
UNSPLASH_ACCESS_KEY = os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
CHANNEL_NICHE = os.getenv(
    "CHANNEL_NICHE",
    "mind-blowing, little-known facts about science, space, history, nature, animals and the human body",
).strip()
TTS_VOICE = os.getenv("TTS_VOICE", "en-US-ChristopherNeural").strip()
TTS_RATE = os.getenv("TTS_RATE", "+0%").strip()
YOUTUBE_CATEGORY_ID = os.getenv("YOUTUBE_CATEGORY_ID", "27").strip()  # 27 = Education
YOUTUBE_PRIVACY = os.getenv("YOUTUBE_PRIVACY", "public").strip()
MAX_UPLOADS_PER_DAY = int(os.getenv("MAX_UPLOADS_PER_DAY", "2"))  # one per scheduled slot

GEMINI_TIMEOUT_MS = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "90")) * 1000

YOUTUBE_SCOPES =["https://www.googleapis.com/auth/youtube.upload"]
VIDEO_W, VIDEO_H, FPS = 1080, 1920, 30
THUMB_W, THUMB_H = 1280, 720
NUM_IMAGES = 12  # ~45s narration / 12 = ~3.5-4.5s per photo
MIN_IMAGES = 6  # if Unsplash rate-limits mid-run, still publish with at least this many photos
TARGET_VOICE_SECONDS = 46.0  # 12 photos x ~3.8s; short scripts get a slightly slower voice
KEN_BURNS_ZOOM = 0.15  # each photo zooms in smoothly from 1.00x to 1.15x
TAIL_SECONDS = 0.6  # short silent tail so the last word is not cut off

IS_WINDOWS = os.name == "nt"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0  # hide ffmpeg consoles under pythonw

# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #
log = logging.getLogger("auto_youtube")


def setup_logging() -> None:
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stdout is not None:  # pythonw.exe has no stdout
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def find_tool(name: str) -> str:
    """Locate ffmpeg/ffprobe: PATH, FFMPEG_DIR env var, or the winget install folder."""
    found = shutil.which(name)
    if found:
        return found
    exe = name + (".exe" if IS_WINDOWS else "")
    custom = os.getenv("FFMPEG_DIR", "").strip()
    candidates = []
    if custom:
        candidates.append(Path(custom) / exe)
    local = os.getenv("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Microsoft" / "WinGet" / "Links" / exe)
        pkgs = Path(local) / "Microsoft" / "WinGet" / "Packages"
        if pkgs.exists():
            candidates.extend(sorted(pkgs.glob(f"Gyan.FFmpeg*/**/bin/{exe}"), reverse=True))
    candidates += [Path(r"C:\ffmpeg\bin") / exe, Path(r"C:\Program Files\ffmpeg\bin") / exe]
    for c in candidates:
        if c.exists():
            return str(c)
    raise RuntimeError(
        f"{name} not found. Install it with:  winget install Gyan.FFmpeg  "
        f"(or set FFMPEG_DIR in .env to the folder containing {exe})"
    )


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd[:3])} ...\n{proc.stderr[-3000:]}")
    return proc


def load_used_topics() -> list[dict]:
    if not USED_TOPICS_FILE.exists():
        return []
    try:
        data = json.loads(USED_TOPICS_FILE.read_text(encoding="utf-8"))
        return [d if isinstance(d, dict) else {"topic": str(d)} for d in data]
    except Exception as e:
        log.warning("Could not read used_topics.json (%s); starting fresh list.", e)
        return []


def save_used_topics(items: list[dict]) -> None:
    tmp = USED_TOPICS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(USED_TOPICS_FILE)


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def clean_yt_text(text: str) -> str:
    """YouTube rejects '<' and '>' in titles/descriptions/tags."""
    text = re.sub(r"<[^>]{0,40}>", "", text)  # drop stray HTML tags first
    return text.replace("<", "").replace(">", "").strip()


# --------------------------------------------------------------------------- #
# 1. Topic + script via Gemini
# --------------------------------------------------------------------------- #
def gemini_key_order() -> list[tuple[int, str]]:
    """Alternate daily between key 1 and key 2; the other key is the backup."""
    keys = [(i + 1, k) for i, k in enumerate(GEMINI_KEYS) if k]
    if not keys:
        raise RuntimeError("No Gemini key found. Set GEMINI_API_KEY_1 / GEMINI_API_KEY_2 in .env")
    if len(keys) == 2 and dt.date.today().toordinal() % 2 == 1:
        keys.reverse()
    return keys


def discover_flash_models(client) -> list[str]:
    """If the configured model names are unavailable, find any live Flash model."""
    found = []
    try:
        for m in client.models.list():
            name = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if "flash" in name and "generateContent" in actions and not any(
                bad in name for bad in ("image", "tts", "audio", "live", "embedding", "thinking")
            ):
                found.append(name)
    except Exception as e:
        log.warning("Model discovery failed: %s", e)

    def ver(n: str):
        m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return (float(m.group(1)) if m else 0.0, "lite" not in n, "preview" not in n and "exp" not in n)

    return sorted(set(found), key=ver, reverse=True)[:3]


def build_prompt(used: list[dict], avoid_extra: list[str]) -> str:
    recent = [u.get("topic", "") for u in used][-300:] + avoid_extra
    avoid = "\n".join(f"- {t}" for t in recent if t) or "- (none yet)"
    return f"""You are a top YouTube Shorts scriptwriter for a faceless channel about {CHANNEL_NICHE}.

Pick ONE specific, surprising, high-retention topic that is NOT the same as (or a near-duplicate of) any topic below:
{avoid}

Rules:
- "script": spoken narration of 115-130 words (aim for 120, about 47 seconds; never under 110 words). Open with a scroll-stopping hook in the first sentence, keep sentences short and punchy, build curiosity, end with a satisfying payoff and a quick call to follow. Plain spoken text only: no emojis, hashtags, stage directions, or speaker labels. Facts must be accurate.
- "title": catchy, under 70 characters INCLUDING the trailing " #Shorts".
- "description": 2-3 engaging sentences followed by 3-5 relevant hashtags including #Shorts.
- "tags": 8-15 short relevant tags (no '#').
- "thumbnail_hook": a 3-4 word ALL-CAPS hook for the thumbnail.
- "visual_queries": exactly {NUM_IMAGES} DISTINCT stock-photo search queries (2-4 words each) for vertical photos. Split the script into {NUM_IMAGES} equal consecutive beats (about 3-4 seconds of narration each) and write one query per beat, in chronological order, showing what is being said at that moment. Be specific and visual, use concrete photographable subjects (e.g. "octopus on coral reef", "red blood cells closeup", "ancient roman colosseum"), never repeat or lightly reword a query, and avoid abstract words that return no photos.
- "topic": a short unique label for the topic (max 8 words).

Return ONLY strict JSON matching the schema."""


def generate_script(used: list[dict]) -> dict:
    from google import genai
    from google.genai import types
    from pydantic import BaseModel, Field

    class ShortScript(BaseModel):
        topic: str
        title: str
        script: str
        description: str
        tags: list[str]
        thumbnail_hook: str
        visual_queries: list[str] = Field(min_length=NUM_IMAGES, max_length=NUM_IMAGES)

    used_norm = {norm(u.get("topic", "")) for u in used}
    rejected: list[str] = []
    last_err: Exception | None = None

    for key_no, key in gemini_key_order():
        # Hard per-request timeout: an overloaded model can otherwise hang for many minutes
        client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS))
        models = [m for m in (GEMINI_MODEL, GEMINI_FALLBACK_MODEL) if m]
        tried_discovery = False
        i = 0
        while i < len(models):
            model = models[i]
            i += 1
            for attempt in range(2):  # busy/timeout twice -> move on to the next model
                try:
                    log.info("Gemini: key #%d, model %s (attempt %d)", key_no, model, attempt + 1)
                    resp = client.models.generate_content(
                        model=model,
                        contents=build_prompt(used, rejected),
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=ShortScript,
                            temperature=1.0,
                        ),
                    )
                    data = ShortScript(**json.loads(resp.text)).model_dump()
                    if norm(data["topic"]) in used_norm:
                        log.info("Topic '%s' already used; asking again.", data["topic"])
                        rejected.append(data["topic"])
                        continue
                    return finalize_metadata(data, model)
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    log.warning("Gemini call failed (%s): %s", model, msg[:400])
                    if "404" in msg or "NOT_FOUND" in msg or "not found" in msg.lower():
                        break  # model name not available -> next model
                    if "API key" in msg or "PERMISSION_DENIED" in msg or "401" in msg or "403" in msg:
                        break
                    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        break  # quota on this key/model -> next model/key
                    time.sleep(5)
            if i >= len(models) and not tried_discovery:
                tried_discovery = True
                extra = [m for m in discover_flash_models(client) if m not in models]
                if extra:
                    log.info("Falling back to discovered models: %s", ", ".join(extra))
                    models.extend(extra)
    raise RuntimeError(f"All Gemini keys/models failed. Last error: {last_err}")


def finalize_metadata(data: dict, model: str) -> dict:
    title = clean_yt_text(re.sub(r"\s*#shorts\s*", " ", data["title"], flags=re.I)).strip()
    suffix = " #Shorts"
    if len(title) + len(suffix) > 69:
        title = title[: 69 - len(suffix) - 3].rsplit(" ", 1)[0].rstrip(" ,:;-") + "..."
    data["title"] = title + suffix

    desc = clean_yt_text(data["description"])
    if "#shorts" not in desc.lower():
        desc += "\n\n#Shorts"
    data["description"] = desc[:4900]

    tags, total = [], 0
    for t in data["tags"] + ["shorts"]:
        t = clean_yt_text(t.replace("#", "")).strip()[:30]
        if t and t.lower() not in {x.lower() for x in tags} and total + len(t) + 3 < 480:
            tags.append(t)
            total += len(t) + 3
    data["tags"] = tags

    data["script"] = re.sub(r"\s+", " ", data["script"]).strip()
    data["thumbnail_hook"] = " ".join(data["thumbnail_hook"].upper().split()[:5])
    data["model"] = model
    log.info("Topic: %s | Title: %s | %d words", data["topic"], data["title"], len(data["script"].split()))
    return data


# --------------------------------------------------------------------------- #
# 2. Voiceover
# --------------------------------------------------------------------------- #
def make_voiceover(text: str, out_mp3: Path, rate: str = TTS_RATE) -> None:
    import edge_tts

    async def _go():
        await edge_tts.Communicate(text, TTS_VOICE, rate=rate).save(str(out_mp3))

    for attempt in range(4):
        try:
            asyncio.run(_go())
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                log.info("Voiceover saved: %s", out_mp3.name)
                return
            raise RuntimeError("edge-tts produced an empty file")
        except Exception as e:
            log.warning("edge-tts attempt %d failed: %s", attempt + 1, e)
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("edge-tts failed after retries")


def audio_duration(path: Path) -> float:
    out = run_cmd([find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                   "-of", "default=noprint_wrappers=1:nokey=1", str(path)]).stdout.strip()
    dur = float(out)
    log.info("Voiceover duration: %.2fs", dur)
    if dur > 60:
        log.warning("Voiceover is longer than 60s (%.1fs).", dur)
    return dur


# --------------------------------------------------------------------------- #
# 3. Visuals
# --------------------------------------------------------------------------- #
UNSPLASH_API = "https://api.unsplash.com"
IMG_DL_W, IMG_DL_H = 1440, 2560  # a bit larger than 1080x1920 so the 1280x720 thumbnail stays sharp


def unsplash_headers() -> dict:
    return {"Authorization": f"Client-ID {UNSPLASH_ACCESS_KEY}", "Accept-Version": "v1"}


def require_unsplash_key() -> None:
    if not UNSPLASH_ACCESS_KEY:
        raise RuntimeError(
            "No image API key. Set UNSPLASH_ACCESS_KEY in .env (create an app at https://unsplash.com/developers)"
        )


def search_unsplash(query: str) -> list[dict]:
    r = requests.get(
        f"{UNSPLASH_API}/search/photos",
        headers=unsplash_headers(),
        params={"query": query[:100], "orientation": "portrait", "per_page": 15, "content_filter": "high"},
        timeout=30,
    )
    if r.status_code == 403 and "rate limit" in r.text.lower():
        raise RuntimeError("Unsplash rate limit reached (demo apps allow 50 requests/hour)")
    r.raise_for_status()
    out = []
    for p in r.json().get("results", []):
        raw = (p.get("urls") or {}).get("raw")
        if not raw:
            continue
        sep = "&" if "?" in raw else "?"
        out.append({
            "id": f"unsplash-{p['id']}",
            "url": f"{raw}{sep}w={IMG_DL_W}&h={IMG_DL_H}&fit=crop&crop=entropy&fm=jpg&q=85",
            "download_location": (p.get("links") or {}).get("download_location"),
            "credit": ((p.get("user") or {}).get("name") or "").strip(),
        })
    return out


def track_unsplash_download(location: str | None) -> None:
    """Unsplash API guidelines require hitting download_location for every photo you use."""
    if not location:
        return
    try:
        requests.get(location, headers=unsplash_headers(), timeout=15).raise_for_status()
    except Exception as e:
        log.warning("Unsplash download tracking failed: %s", e)


def fetch_images(queries: list[str], topic: str) -> tuple[list[Path], list[str]]:
    """Return (downloaded image paths, photographer names for attribution)."""
    require_unsplash_key()
    used_ids: set[str] = set()  # Unsplash photo IDs already in this video -> never repeat a photo
    raw_paths: list[Path] = []
    credits: list[str] = []
    fallbacks = [topic, "nature landscape", "abstract light", "night sky", "ocean waves", "city at night"]
    cache: dict[str, list[dict]] = {}  # query -> results; keeps 12 photos well under 50 requests/hour

    def search_cached(q: str) -> list[dict]:
        key = q.lower().strip()
        if key not in cache:
            cache[key] = search_unsplash(q)
        return cache[key]

    for idx, query in enumerate(queries[:NUM_IMAGES]):
        words = query.split()
        attempts = [query]
        if len(words) > 2:
            attempts.append(" ".join(words[:2]))
        attempts += fallbacks
        got = None
        rate_limited = False
        for q in dict.fromkeys(attempts):
            try:
                hits = [h for h in search_cached(q) if h["id"] not in used_ids]
            except Exception as e:
                log.warning("Unsplash search '%s' failed: %s", q, e)
                if "rate limit" in str(e).lower():
                    rate_limited = True
                    break
                continue
            for hit in random.sample(hits[:6], k=min(6, len(hits))):
                try:
                    r = requests.get(hit["url"], timeout=60)
                    r.raise_for_status()
                    raw = OUT_DIR / f"raw_{idx + 1}.jpg"
                    raw.write_bytes(r.content)
                    with Image.open(raw) as test:
                        test.verify()
                    got = hit
                    log.info("Image %d: '%s' via Unsplash (%s, by %s)", idx + 1, q, hit["id"], hit["credit"])
                    break
                except Exception as e:
                    log.warning("Download failed for %s: %s", hit["id"], e)
            if got:
                break
        if rate_limited:
            if len(raw_paths) >= MIN_IMAGES:
                log.warning("Unsplash rate limit hit; continuing with the %d photos already fetched.", len(raw_paths))
                break
            raise RuntimeError(f"Unsplash rate limit reached after only {len(raw_paths)} photos")
        if not got:
            raise RuntimeError(f"Could not find an image for query '{query}'")
        track_unsplash_download(got["download_location"])
        used_ids.add(got["id"])
        raw_paths.append(OUT_DIR / f"raw_{idx + 1}.jpg")
        if got["credit"] and got["credit"] not in credits:
            credits.append(got["credit"])
    return raw_paths, credits


def prepare_frames(raw_paths: list[Path]) -> list[Path]:
    frames = []
    for i, raw in enumerate(raw_paths, 1):
        with Image.open(raw) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
        im = ImageOps.fit(im, (VIDEO_W, VIDEO_H), Image.LANCZOS, centering=(0.5, 0.45))
        out = OUT_DIR / f"frame_{i}.jpg"
        im.save(out, "JPEG", quality=95)
        frames.append(out)
    return frames


def load_font(size: int):
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for name in ("impact.ttf", "seguibl.ttf", "arialbd.ttf", "ariblk.ttf"):
        p = Path(windir) / "Fonts" / name
        if p.exists():
            return ImageFont.truetype(str(p), size)
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size=size)


def make_thumbnail(raw_image: Path, hook: str, out: Path) -> None:
    with Image.open(raw_image) as src:
        im = ImageOps.exif_transpose(src).convert("RGB")
    im = ImageOps.fit(im, (THUMB_W, THUMB_H), Image.LANCZOS, centering=(0.5, 0.4))
    im = ImageEnhance.Contrast(im).enhance(1.35)
    im = ImageEnhance.Color(im).enhance(1.3)
    im = ImageEnhance.Brightness(im).enhance(0.7)

    words = hook.upper().split() or ["WATCH", "THIS"]
    layouts = [[" ".join(words)]]
    if len(words) >= 2:
        best = min(range(1, len(words)),
                   key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
        layouts.append([" ".join(words[:best]), " ".join(words[best:])])

    draw = ImageDraw.Draw(im)
    max_w, max_h = THUMB_W - 100, THUMB_H - 100

    def measure(size: int, lines: list[str]):
        font = load_font(size)
        stroke = max(4, size // 11)
        boxes = [draw.textbbox((0, 0), ln, font=font, stroke_width=stroke) for ln in lines]
        heights = [b[3] - b[1] for b in boxes]
        gap = int(size * 0.12)
        total_h = sum(heights) + gap * (len(lines) - 1)
        return font, stroke, lines, boxes, heights, gap, total_h

    chosen = None
    for size in range(230, 50, -6):
        for lines in layouts:
            m = measure(size, lines)
            if max(b[2] - b[0] for b in m[3]) <= max_w and m[6] <= max_h:
                chosen = m
                break
        if chosen:
            break
    if not chosen:
        chosen = measure(50, layouts[-1])

    font, stroke, lines, boxes, heights, gap, total_h = chosen
    y = (THUMB_H - total_h) // 2
    for ln, box, h in zip(lines, boxes, heights):
        x = (THUMB_W - (box[2] - box[0])) // 2 - box[0]
        draw.text((x, y - box[1]), ln, font=font, fill=(255, 221, 0),
                  stroke_width=stroke, stroke_fill=(0, 0, 0))
        y += h + gap

    im.save(out, "JPEG", quality=92, optimize=True)
    if out.stat().st_size > 2 * 1024 * 1024:  # YouTube limit is 2 MB
        im.save(out, "JPEG", quality=80, optimize=True)
    log.info("Thumbnail saved: %s", out.name)


# --------------------------------------------------------------------------- #
# 4. Render
# --------------------------------------------------------------------------- #
def render_video(frames: list[Path], audio: Path, duration: float, out: Path) -> None:
    ffmpeg = find_tool("ffmpeg")
    total = duration + TAIL_SECONDS
    total_frames = int(math.ceil(total * FPS))
    n = len(frames)
    per = [total_frames // n] * n
    per[-1] += total_frames - sum(per)  # images split evenly; last absorbs rounding

    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for f in frames:
        cmd += ["-i", str(f)]
    cmd += ["-i", str(audio)]

    parts = []
    for i, frames_i in enumerate(per):
        # Ken Burns: smooth, linear slow zoom-in on every photo (pre-upscaled 2x to avoid jitter)
        z = f"1+{KEN_BURNS_ZOOM}*on/{max(1, frames_i - 1)}"
        parts.append(
            f"[{i}:v]scale={VIDEO_W * 2}:{VIDEO_H * 2}:flags=lanczos,"
            f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames_i}:s={VIDEO_W}x{VIDEO_H}:fps={FPS},setsar=1,scale=out_range=tv,format=yuv420p[v{i}]"
        )
    parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]")
    parts.append(f"[{n}:a]aresample=44100,apad=pad_dur={TAIL_SECONDS}[a]")

    cmd += [
        "-filter_complex", ";".join(parts),
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-profile:v", "high",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-movflags", "+faststart", "-t", f"{total:.3f}",
        str(out),
    ]
    log.info("Rendering video (%d images, %.2fs, ~%.1fs per photo)...", n, total, total / n)
    if not 3.0 <= total / n <= 5.0:
        log.warning("Per-photo time %.1fs is outside the 3.5-4.5s target (narration %.1fs).", total / n, duration)
    t0 = time.time()
    run_cmd(cmd)
    log.info("Video rendered in %.0fs: %s (%.1f MB)", time.time() - t0, out, out.stat().st_size / 1e6)


# --------------------------------------------------------------------------- #
# 5. YouTube
# --------------------------------------------------------------------------- #
def get_youtube(allow_browser: bool):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    # Cloud mode (GitHub Actions): credentials come from the YOUTUBE_TOKEN_JSON secret, never from disk
    token_env = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if token_env:
        try:
            creds = Credentials.from_authorized_user_info(json.loads(token_env), YOUTUBE_SCOPES)
        except Exception as e:
            raise RuntimeError(f"YOUTUBE_TOKEN_JSON is not valid token.json content: {e}") from e
        if not creds.valid:
            if not creds.refresh_token:
                raise RuntimeError("YOUTUBE_TOKEN_JSON has no refresh_token; re-run --auth-only locally and update the secret.")
            creds.refresh(Request())
            log.info("YouTube token (from YOUTUBE_TOKEN_JSON) refreshed.")
        log.info("Using YouTube credentials from YOUTUBE_TOKEN_JSON.")
        return build("youtube", "v3", credentials=creds, cache_discovery=False)

    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), YOUTUBE_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            log.info("YouTube token refreshed.")
        except Exception as e:
            log.warning("Token refresh failed (%s); re-authorization needed.", e)
            creds = None
    if not creds or not creds.valid:
        if not allow_browser:
            raise RuntimeError(
                "No valid token.json. Run  python auto_youtube.py --auth-only  once interactively."
            )
        if not CLIENT_SECRET_FILE.exists():
            raise RuntimeError(f"Missing {CLIENT_SECRET_FILE.name} in {BASE_DIR}")
        log.info("Opening browser for one-time YouTube authorization...")
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), YOUTUBE_SCOPES)
        creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
        log.info("Authorization complete.")
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_video(youtube, video: Path, thumb: Path, meta: dict) -> str:
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta["tags"],
            "categoryId": YOUTUBE_CATEGORY_ID,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": YOUTUBE_PRIVACY,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
        },
    }
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response, retries = None, 0
    log.info("Uploading '%s' as %s...", meta["title"], YOUTUBE_PRIVACY)
    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                log.info("Upload progress: %d%%", int(status.progress() * 100))
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 8:
                retries += 1
                wait = min(60, 2 ** retries) + random.random()
                log.warning("Upload HTTP %s, retrying in %.0fs", e.resp.status, wait)
                time.sleep(wait)
                continue
            raise
        except (ConnectionError, TimeoutError, OSError) as e:
            if retries < 8:
                retries += 1
                log.warning("Upload connection error (%s), retrying...", e)
                time.sleep(min(60, 2 ** retries))
                continue
            raise

    video_id = response["id"]
    log.info("Uploaded: https://youtube.com/shorts/%s", video_id)

    try:
        youtube.thumbnails().set(
            videoId=video_id, media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg")
        ).execute()
        log.info("Custom thumbnail set.")
    except HttpError as e:
        log.warning(
            "Thumbnail not set (%s). Verify your phone at studio.youtube.com > Settings > Channel > "
            "Feature eligibility to unlock custom thumbnails.", e
        )
    return video_id


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="Daily YouTube Shorts generator + uploader")
    ap.add_argument("--auth-only", action="store_true", help="only run the YouTube OAuth flow")
    ap.add_argument("--no-upload", action="store_true", help="generate and render without uploading")
    ap.add_argument("--force", action="store_true", help="upload even if today's upload limit is reached")
    ap.add_argument("--scheduled", action="store_true", help="non-interactive mode (no browser)")
    args = ap.parse_args()

    setup_logging()
    log.info("=" * 70)
    log.info("Run started (%s)", "scheduled" if args.scheduled else "manual")

    try:
        if args.auth_only:
            get_youtube(allow_browser=True)
            log.info("token.json saved. You're ready for unattended uploads.")
            return 0

        used = load_used_topics()
        today = dt.date.today().isoformat()
        uploads_today = sum(1 for u in used if u.get("date") == today and u.get("video_id"))
        if not args.force and not args.no_upload and uploads_today >= MAX_UPLOADS_PER_DAY:
            log.info("Already uploaded %d video(s) today (limit %d); skipping (use --force to override).",
                     uploads_today, MAX_UPLOADS_PER_DAY)
            return 0
        log.info("Uploads so far today: %d of %d.", uploads_today, MAX_UPLOADS_PER_DAY)

        # Fail fast on missing prerequisites before spending API quota
        find_tool("ffmpeg")
        find_tool("ffprobe")
        require_unsplash_key()
        youtube = None if args.no_upload else get_youtube(allow_browser=not args.scheduled)

        OUT_DIR.mkdir(exist_ok=True)
        for old in OUT_DIR.glob("*"):
            if old.is_file():
                old.unlink()

        meta = generate_script(used)
        (OUT_DIR / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        voice = OUT_DIR / "voiceover.mp3"
        make_voiceover(meta["script"], voice)
        duration = audio_duration(voice)
        if duration < TARGET_VOICE_SECONDS - 4:
            # Short script: slow the voice a little (max -12%) so photos stay ~3.5-4.5s each
            base = int(re.sub(r"[^\d-]", "", TTS_RATE) or 0)
            slower = max(-12, round((duration / TARGET_VOICE_SECONDS - 1) * 100))
            rate = f"{base + slower:+d}%"
            log.info("Narration is short (%.1fs); re-voicing at rate %s.", duration, rate)
            make_voiceover(meta["script"], voice, rate=rate)
            duration = audio_duration(voice)

        raws, credits = fetch_images(meta["visual_queries"], meta["topic"])
        if credits:  # attribution required by the Unsplash API guidelines
            credit_line = "Photos: " + ", ".join(credits) + " on Unsplash"
            meta["description"] = (meta["description"] + "\n\n" + credit_line)[:4900]
        (OUT_DIR / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        frames = prepare_frames(raws)
        thumb = OUT_DIR / "thumbnail.jpg"
        make_thumbnail(raws[0], meta["thumbnail_hook"], thumb)

        video = OUT_DIR / "final_short.mp4"
        render_video(frames, voice, duration, video)

        if args.no_upload:
            log.info("--no-upload set: video ready at %s", video)
            return 0

        video_id = upload_video(youtube, video, thumb, meta)
        used.append({"date": today, "topic": meta["topic"], "title": meta["title"], "video_id": video_id})
        save_used_topics(used)
        log.info("Run finished successfully.")
        return 0
    except Exception as e:
        log.error("Run failed: %s\n%s", e, traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
