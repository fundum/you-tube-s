"""Second public-domain check: Wikipedia's "List of films in the public domain in the United States".

Internet Archive licences are set by uploaders, so automatic runs only use films that Wikipedia also lists (with
sources). The list is curated, not complete: a film missing from it can still be made by hand (films.txt, --film)
after you have checked its rights yourself.
"""
import json
import re
import time
import urllib.parse
import urllib.request

from .common import ROOT

PAGE = "List of films in the public domain in the United States"
CACHE = ROOT / "cache" / "wikipedia_pd_v3.json"


def _download():
    url = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "parse", "page": PAGE, "prop": "wikitext", "format": "json", "formatversion": "2"})
    req = urllib.request.Request(url, headers={"User-Agent": "recap-shorts/1.0 (public-domain film checker)"})
    return json.load(urllib.request.urlopen(req, timeout=60))["parse"]["wikitext"]


def _parse(wikitext):
    from .fetch import norm_title
    films = []
    for row in re.split(r"\n\|-", wikitext):
        m = re.search(r"^\|\s*''\[\[([^\]|]+)(?:\|([^\]]+))?\]\]''", row.strip("\n"), re.M)
        if not m:
            continue
        rest = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|\{\{efn.*?\}\}\}?", " ", row[m.end():], flags=re.S)
        years = sorted({int(y) for y in re.findall(r"\b(1[89]\d\d|20[0-2]\d)\b", rest)})
        title = m.group(2) or re.sub(r"\s*\((?:\d{4} )?film\)$", "", m.group(1))
        films.append([norm_title(title), years, title])  # any year in the row (notes may add others)
    return films


def load(max_age_days=30):
    """[(normalised title, year)] — cached for a month; empty list if Wikipedia can't be reached."""
    if CACHE.exists():
        data = json.loads(CACHE.read_text(encoding="utf-8"))
        if time.time() - data["built"] < max_age_days * 86400:
            return data["films"]
    try:
        films = _parse(_download())
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({"built": time.time(), "films": films}), encoding="utf-8")
        print(f"[pd] Wikipedia public-domain list: {len(films)} films")
        return films
    except Exception as e:
        print(f"[pd] Wikipedia list unavailable ({e})")
        return json.loads(CACHE.read_text(encoding="utf-8"))["films"] if CACHE.exists() else []


def listed(films, title, year):
    from .fetch import norm_title
    t = norm_title(title)
    try:
        y = int(str(year)[:4])
    except ValueError:
        y = None
    return any(f[0] == t and (not f[1] or y is None or any(abs(fy - y) <= 1 for fy in f[1])) for f in films)
