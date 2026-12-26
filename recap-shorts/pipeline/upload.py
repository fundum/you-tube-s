"""YouTube upload (Data API v3), same flow as fundum/you-tube-s.

One-time setup on your own computer (sign in with the channel's Google account):
    1. Google Cloud Console > enable "YouTube Data API v3" > OAuth client ID, type "Desktop app"
       > download it as client_secret.json into this folder.
    2. python -m pipeline.upload auth
       Opens the browser, saves token.json and prints its content.

Where credentials come from, in order:
    YOUTUBE_TOKEN_JSON  env var / CI secret holding the content of token.json   (cloud runs)
    token.json          next to run.py                                          (local runs)
    YT_CLIENT_ID + YT_CLIENT_SECRET + YT_REFRESH_TOKEN env vars                 (older setup)
    browser sign-in     with client_secret.json, only when interactive

At most upload.daily_limit videos go up per day (counted in uploads.json); pass --force to override.
"""
import datetime as dt
import json
import os
import random
import sys
import time
from pathlib import Path

from .common import ROOT, read_json, run, write_json

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
# A new sign-in also asks for youtube.force-ssl, which posting comments needs. Saved tokens are used
# with the scopes they were granted, so an older upload-only token keeps working (just no comments).
AUTH_SCOPES = SCOPES + ["https://www.googleapis.com/auth/youtube.force-ssl"]
CLIENT_SECRET_FILE = ROOT / "client_secret.json"
TOKEN_FILE = ROOT / "token.json"
UPLOAD_LOG = Path(os.environ.get("RECAP_RECORDS") or ROOT) / "uploads.json"   # RECAP_RECORDS: another repo's folder


def have_credentials():
    return bool(os.environ.get("YOUTUBE_TOKEN_JSON", "").strip() or TOKEN_FILE.exists()
                or all(os.environ.get(k) for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")))


def _credentials(allow_browser=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_env = os.environ.get("YOUTUBE_TOKEN_JSON", "").strip()
    if token_env:                                   # cloud: never touch the disk
        try:
            creds = Credentials.from_authorized_user_info(json.loads(token_env))
        except Exception as e:
            raise RuntimeError(f"YOUTUBE_TOKEN_JSON is not valid token.json content: {e}") from e
        if not creds.valid:
            if not creds.refresh_token:
                raise RuntimeError("YOUTUBE_TOKEN_JSON has no refresh_token; re-run "
                                   "`python -m pipeline.upload auth` and update the secret.")
            creds.refresh(Request())
        return creds

    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    elif all(os.environ.get(k) for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN")):
        creds = Credentials(None, refresh_token=os.environ["YT_REFRESH_TOKEN"],
                            client_id=os.environ["YT_CLIENT_ID"], client_secret=os.environ["YT_CLIENT_SECRET"],
                            token_uri="https://oauth2.googleapis.com/token", scopes=SCOPES)
    if creds and not creds.valid and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            print(f"[upload] token refresh failed ({e}); re-authorization needed")
            creds = None
    if not creds or not creds.valid:
        if not allow_browser:
            raise RuntimeError("No valid YouTube token. Run  python -m pipeline.upload auth  once on your computer.")
        if not CLIENT_SECRET_FILE.exists():
            raise RuntimeError(f"Missing {CLIENT_SECRET_FILE.name} in {ROOT}")
        from google_auth_oauthlib.flow import InstalledAppFlow

        print("[upload] opening browser for one-time YouTube authorization...")
        flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), AUTH_SCOPES)
        creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not os.environ.get("YT_REFRESH_TOKEN") or TOKEN_FILE.exists():
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _today():
    return dt.date.today().isoformat()


def uploads_today(kind="recap"):
    """Uploads of this kind today (entries from before kinds existed count as recaps)."""
    log = read_json(UPLOAD_LOG) if UPLOAD_LOG.exists() else []
    return sum(1 for e in log if e.get("date") == _today() and e.get("kind", "recap") == kind)


def _record(video_id, title, identifier, kind="recap", fmt=""):
    log = read_json(UPLOAD_LOG) if UPLOAD_LOG.exists() else []
    log.append({"date": _today(), "time": dt.datetime.now().strftime("%H:%M"), "id": video_id, "kind": kind,
                "format": fmt, "title": title, "film": identifier, "url": (f"https://youtu.be/{video_id}" if kind == "long" else f"https://youtube.com/shorts/{video_id}")})
    write_json(UPLOAD_LOG, log)


def _thumbnail(video_path, plan):
    """JPEG from early in the first recap segment (the hook's end), under YouTube's 2 MB limit."""
    out = Path(video_path).with_suffix(".jpg")
    first = (plan.get("segments") or [{"mode": "edit"}])[0]
    t = max(1.0, (first["end"] - first["start"]) * 0.8) if first["mode"] == "original_audio" else 2.0
    run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video_path), "-frames:v", "1", "-q:v", "3", str(out)])
    return out


def upload_only_token(error):
    """True when YouTube refused because the token was never granted youtube.force-ssl."""
    return "insufficient" in str(error).lower()


def warn(message):
    """Print a problem; in GitHub Actions it also shows on the run's summary page."""
    message = " ".join(message.split())             # a GitHub annotation is one line
    print(f"::warning title=YouTube comments::{message}" if os.environ.get("GITHUB_ACTIONS") else f"[upload] {message}")


TOKEN_HINT = ("The YouTube token only allows uploads, so comments can't be posted: run  python -m pipeline.upload auth  "
              "once and update the YOUTUBE_TOKEN_JSON secret.")


def post_comment(yt, video_id, text, cfg):
    """Post a comment on a video as the channel; returns the comment's id."""
    r = yt.commentThreads().insert(part="snippet", body={"snippet": {
        "channelId": (cfg.get("links") or {}).get("channel_id", ""), "videoId": video_id,
        "topLevelComment": {"snippet": {"textOriginal": text[:9000]}}}}).execute()
    return r["id"]


def _comment(yt, video_id, text, cfg):
    """Comment on the new video (best effort: needs a token with youtube.force-ssl)."""
    try:
        post_comment(yt, video_id, text, cfg)
        print("[upload] comment posted")
    except Exception as e:
        warn(TOKEN_HINT if upload_only_token(e) else f"comment not posted ({str(e)[:160]})")


def upload(video_path, plan, meta, cfg, force=False, allow_browser=False, kind="recap"):
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    up = cfg["upload"]
    limit = int(up.get("daily_limit", 2))
    if not force and uploads_today(kind) >= limit:
        print(f"[upload] already uploaded {uploads_today(kind)} {kind} today (limit {limit}); skipping — use --force")
        return None

    yt = build("youtube", "v3", credentials=_credentials(allow_browser), cache_discovery=False)
    title = plan["title"]
    if kind != "long" and "#shorts" not in title.lower():
        title = f"{title[:88]} #Shorts"
    title = title.replace("<", "").replace(">", "")[:100]          # YouTube rejects < and >
    desc = plan.get("description", "")
    credit = f"Source: {meta['title']} ({meta.get('year', '')}), {meta['rights'].replace('-', ' ')}, {meta['source_url']}"
    if meta["source_url"] and meta["source_url"] not in desc:
        desc = f"{desc}\n\n{credit}".strip()
    if plan.get("music_credit") and plan["music_credit"] not in desc:
        desc = f"{desc}\n\n{plan['music_credit']}"
    try:
        from .links import promo
        links, comment = promo(kind, meta, cfg, UPLOAD_LOG)
        if links:
            print(f"[upload] description links:\n{links}")
    except Exception as e:                          # links are a bonus, never block an upload
        print(f"[upload] links skipped ({e})")
        links = comment = ""
    if plan.get("lesson"):
        lesson = plan["lesson"].strip()
        desc = f"💡 What we can learn from this movie: {lesson}\n\n{desc}"
    if links:
        desc = f"{links}\n\n{desc}"
    desc = desc.replace("<", "").replace(">", "")[:4900]
    tags = [t.replace("<", "").replace(">", "") for t in plan.get("tags", [])][:15]
    body = {
        "snippet": {"title": title, "description": desc, "tags": tags, "categoryId": up["category_id"],
                    "defaultLanguage": "en", "defaultAudioLanguage": "en"},
        "status": {"privacyStatus": up["privacy"], "selfDeclaredMadeForKids": False, "embeddable": True},
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    print(f"[upload] uploading '{title}' as {up['privacy']}...")
    resp, retries = None, 0
    while resp is None:
        try:
            status, resp = req.next_chunk()
            if status:
                print(f"[upload] {int(status.progress() * 100)}%")
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 8:
                retries += 1
                wait = min(60, 2 ** retries) + random.random()
                print(f"[upload] HTTP {e.resp.status}, retrying in {wait:.0f}s")
                time.sleep(wait)
                continue
            raise
        except (ConnectionError, TimeoutError, OSError) as e:
            if retries < 8:
                retries += 1
                print(f"[upload] connection error ({e}), retrying...")
                time.sleep(min(60, 2 ** retries))
                continue
            raise

    vid = resp["id"]
    print(f"[upload] {'https://youtu.be/' if kind == 'long' else 'https://youtube.com/shorts/'}{vid} ({up['privacy']})")
    _record(vid, title, meta["identifier"], kind, plan.get("format") or "")
    if comment:
        _comment(yt, vid, comment, cfg)

    if up.get("thumbnail", True):
        try:
            thumb = Path(plan["_thumbnail"]) if plan.get("_thumbnail") else _thumbnail(video_path, plan)
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg")).execute()
            print("[upload] custom thumbnail set")
        except Exception as e:
            print(f"[upload] thumbnail not set ({e}). Verify your phone at studio.youtube.com > Settings > "
                  "Channel > Feature eligibility to unlock custom thumbnails.")
    return vid


if __name__ == "__main__" and len(sys.argv) >= 2 and sys.argv[1] == "auth":
    if len(sys.argv) >= 3:
        CLIENT_SECRET_FILE = Path(sys.argv[2]).resolve()
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()                         # force a fresh sign-in
    for k in ("YOUTUBE_TOKEN_JSON", "YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        os.environ.pop(k, None)
    c = _credentials(allow_browser=True)
    print(f"\ntoken.json saved. For CI, store this whole line as the secret YOUTUBE_TOKEN_JSON:\n\n{c.to_json()}\n")
