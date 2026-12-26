"""Cross-links in Short descriptions: scene edit -> recap Short + full recap, recap Short -> full recap.

Shorts come from this repo's uploads.json. Full (long) recaps are made in another repo, so they are
read from the channel's public video feed (no login, latest 15 videos). Everything here is best effort:
if the feed can't be read, the description just goes up without the links.
"""
import re
import time
import urllib.request
from pathlib import Path

from .common import read_json
from .fetch import norm_title

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"


def channel_feed(channel_id, timeout=15):
    """[{id, title, short}] newest first; [] on any failure."""
    xml = None
    for attempt in range(5):                     # the feed answers 503/404 now and then
        try:
            req = urllib.request.Request(FEED.format(channel_id), headers={"User-Agent": "Mozilla/5.0"})
            xml = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
            break
        except Exception as e:
            err = e
            time.sleep(3 * 2 ** attempt)
    if xml is None:
        print(f"[links] channel feed not read ({err}); no full-recap link added")
        return []
    out = []
    for entry in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        vid = re.search(r"<yt:videoId>([^<]+)</yt:videoId>", entry)
        title = re.search(r"<title>([^<]*)</title>", entry)
        if vid:
            out.append({"id": vid.group(1), "title": _unescape(title.group(1) if title else ""),
                        "short": "/shorts/" in entry})
    return out


def _unescape(s):
    return (s.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
            .replace("&lt;", "<").replace("&gt;", ">"))


def _film_key(title):
    key = norm_title(title)
    return key if len(key) >= 4 else ""          # too short to match safely ("M", "Them")


def long_for(film_title, feed):
    """Newest full recap of this film (its title names the film, e.g. '<hook> | <Film> (<Year>) Movie Recap')."""
    key = _film_key(film_title)
    for v in feed:
        if not v["short"] and key and key in norm_title(v["title"]):
            return v
    return None


def recap_short_for(identifier, upload_log):
    """Newest recap Short of this film (same archive id) from uploads.json."""
    log = read_json(upload_log) if Path(upload_log).exists() else []
    for e in reversed(log):
        if e.get("kind", "recap") == "recap" and e.get("id") and e.get("film") == identifier:
            return e["id"]
    return None


def _film(meta):
    year = str(meta.get("year") or "").strip()[:4]
    return f"{meta['title']} ({year})" if year.isdigit() else meta["title"]


def full_recap_text(film, video):
    """The call-out with the full recap's name and link (Short descriptions and comments)."""
    return (f"🍿 Check out the full movie recap of {film} on our channel!\n"
            f"👉 {video['title']}: https://youtu.be/{video['id']}")


def promo(kind, meta, cfg, upload_log):
    """(description text, comment text) naming the film and pointing to its full movie recap.

    The comment is '' until the full recap of this same film is up; pipeline/comments.py adds it then.
    """
    lk = cfg.get("links") or {}
    if not lk.get("enabled", True) or kind == "long" or not lk.get("channel_id"):
        return "", ""
    film = _film(meta)
    feed = channel_feed(lk["channel_id"])
    same = long_for(meta["title"], feed)
    latest = next((v for v in feed if not v["short"]), None)
    lines = []
    if same:
        lines.append(full_recap_text(film, same))
    elif latest:
        lines.append(f"🍿 This is {film}. Check out the full movie recaps on our channel!")
        lines.append(f"👉 Latest: {latest['title']}: https://youtu.be/{latest['id']}")
    else:
        lines.append(f"🍿 This is {film}. Check out the full movie recaps on our channel!")
    if kind == "edit":
        rid = recap_short_for(meta["identifier"], upload_log)
        if rid:
            lines.append(f"🎬 {film} explained in 60 seconds: https://youtube.com/shorts/{rid}")
    text = "\n".join(lines)
    return text, (text if same else "")
