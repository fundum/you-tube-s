"""Comment on a film's Shorts with the name and link of its full movie recap.

A film's Shorts go up the day before its full recap, so the link doesn't exist yet when they are uploaded.
This runs after each `python run.py long --upload` and covers every Short that is still waiting for its comment.
Shorts come from this repo's uploads.json; full recaps and comments.json live in the RECAP_RECORDS folder.
"""
import datetime as dt

from .common import ROOT, read_json, write_json
from .fetch import norm_title
from .links import full_recap_text
from .longform import records_dir
from .upload import TOKEN_HINT, _credentials, have_credentials, post_comment, upload_only_token, warn


def _read(path, default):
    return read_json(path) if path.exists() else default


def film_titles(*done_files):
    """{archive identifier: film title} from done.txt-style files."""
    out = {}
    for f in done_files:
        for line in f.read_text(encoding="utf-8").splitlines() if f.exists() else []:
            p = line.split("\t")
            if len(p) >= 3 and p[1] == "made":
                out[p[0]] = p[2].strip()
    return out


def waiting(shorts, longs, titles, commented):
    """[(short, full recap, film title)] for Shorts without a comment whose film has a full recap.

    Films match by title, because one film can have several archive identifiers.
    """
    def key(e):
        return norm_title(titles.get(e["film"], "")) or e["film"]

    recaps = {key(e): e for e in longs if e.get("kind") == "long" and e.get("id")}       # newest wins
    return [(s, recaps[key(s)], titles.get(s["film"], s["film"])) for s in shorts
            if s.get("kind", "recap") != "long" and s.get("id") and s["id"] not in commented and key(s) in recaps]


def _already_there(yt, short_id, recap_id):
    """Id of the channel's own comment that already links this recap (textOriginal is only sent to its author)."""
    r = yt.commentThreads().list(part="snippet", videoId=short_id, maxResults=100).execute()
    for t in r.get("items", []):
        if recap_id in t["snippet"]["topLevelComment"]["snippet"].get("textOriginal", ""):
            return t["id"]
    return None


def comment_on_shorts(cfg, dry_run=False, yt=None):
    """Post the missing comments; returns how many were posted. Never raises: comments must not fail a run."""
    if not (cfg.get("links") or {}).get("enabled", True):
        return 0
    rec = records_dir()
    log_file, posted = rec / "comments.json", 0
    try:
        log = _read(log_file, {})
        todo = waiting(_read(ROOT / "uploads.json", []), _read(rec / "uploads.json", []),
                       film_titles(ROOT / "done.txt", ROOT / "edits_done.txt", rec / "long_done.txt"), log)
        print(f"[comments] {len(todo)} Short(s) waiting for a full-recap comment")
        if not todo:
            return 0
        if not dry_run and yt is None:
            if not have_credentials():
                print("[comments] skipped: no YouTube token")
                return 0
            from googleapiclient.discovery import build
            yt = build("youtube", "v3", credentials=_credentials(), cache_discovery=False)
        for short, recap, film in todo:
            text = full_recap_text(film, recap)
            if dry_run:
                print(f"[comments] would comment on https://youtube.com/shorts/{short['id']} ({short['title']}):\n{text}")
                continue
            try:
                cid = _already_there(yt, short["id"], recap["id"])
                if not cid:
                    cid = post_comment(yt, short["id"], text, cfg)
                    posted += 1
                    print(f"[comments] posted on https://youtube.com/shorts/{short['id']}: {recap['title']}")
            except Exception as e:
                if upload_only_token(e):                # every other Short would fail the same way
                    warn(TOKEN_HINT)
                    break
                warn(f"no comment on {short['id']} ({str(getattr(e, 'reason', None) or e)[:160]})")      # e.g. comments off; tried again next run
                continue
            log[short["id"]] = {"full_recap": recap["id"], "comment": cid, "date": dt.date.today().isoformat()}
            write_json(log_file, log)                   # after each one, so a crash can't cause a repeat
    except Exception as e:
        warn(f"comments step stopped ({str(e)[:160]})")
    return posted
