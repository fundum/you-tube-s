"""The film's original poster, for thumbnails when no frame of the film is clear enough.

Looked up on Wikidata (film title + year) and downloaded from Wikimedia Commons, and only used when Commons marks it
as public domain, so it can't cause a copyright claim.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = {"User-Agent": "recap-shorts/1.0 (public-domain film poster lookup)"}


def _get(url, tries=4):
    for n in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or n == tries - 1:
                raise
            time.sleep(min(30, int(e.headers.get("Retry-After") or 0) or 3 * 2 ** n))


def _api(host, **params):
    return json.loads(_get(f"https://{host}/w/api.php?" + urllib.parse.urlencode({"format": "json", **params})))


def find(title, year):
    """URL of a public-domain poster of this film (about 1280 px wide), or None."""
    from .fetch import norm_title
    hits = _api("www.wikidata.org", action="wbsearchentities", language="en", type="item", limit=15, search=title)["search"]
    ids = "|".join(h["id"] for h in hits)
    if not ids:
        return None
    ents = _api("www.wikidata.org", action="wbgetentities", props="claims|labels", languages="en", ids=ids)["entities"]
    for e in ents.values():
        claims = e.get("claims", {})

        def values(prop):
            return [c["mainsnak"]["datavalue"]["value"] for c in claims.get(prop, []) if "datavalue" in c["mainsnak"]]
        years = {int(v["time"][1:5]) for v in values("P577")}                     # publication date
        same = norm_title(e.get("labels", {}).get("en", {}).get("value", "")) == norm_title(title)
        if not same or not any(abs(y - int(str(year)[:4])) <= 1 for y in years):
            continue
        for name in values("P3383"):                                              # film poster
            pages = _api("commons.wikimedia.org", action="query", prop="imageinfo", iiprop="url|size|extmetadata",
                         iiurlwidth=1280, titles=f"File:{name}")["query"]["pages"]
            ii = next(iter(pages.values())).get("imageinfo", [{}])[0]
            licence = ii.get("extmetadata", {}).get("LicenseShortName", {}).get("value", "")
            if licence.lower().startswith(("public domain", "cc0", "pd")) and ii.get("width", 0) >= 400:
                print(f"[thumb] poster: {name} ({licence})")
                return ii.get("thumburl") or ii["url"]
    return None


def download(title, year, folder):
    """Path of the poster image, or None (never raises)."""
    try:
        if not title or not str(year)[:4].isdigit():
            return None
        url = find(title, year)
        if not url:
            print("[thumb] no public-domain poster found")
            return None
        out = Path(folder) / "poster.jpg"
        out.write_bytes(_get(url))
        return out
    except Exception as e:
        print(f"[thumb] poster lookup failed ({str(e)[:120]})")
        return None
