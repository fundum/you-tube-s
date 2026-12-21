"""IMDb ratings for ranking candidate films (IMDb's free datasets: datasets.imdbws.com).

The two dataset files are streamed once and boiled down to a small index of rated feature films from
1920-1985 (cache/imdb_index.json, refreshed every `max_age_days`). Films are ranked with IMDb's own
weighted-rating formula, so a film rated 8.0 by 50,000 people beats one rated 9.0 by 40 people.
"""
import csv
import gzip
import io
import json
import time
import urllib.request

from .common import ROOT

BASE = "https://datasets.imdbws.com/"
INDEX = ROOT / "cache" / "imdb_index.json"
THRILL = {"Horror", "Mystery", "Thriller", "Film-Noir", "Crime"}


def _stream(name):
    resp = urllib.request.urlopen(BASE + name, timeout=120)
    return csv.reader(io.TextIOWrapper(gzip.GzipFile(fileobj=resp), encoding="utf-8"),
                      delimiter="\t", quoting=csv.QUOTE_NONE)


def build_index(years=(1920, 1985), min_votes=200):
    from .fetch import norm_title
    print("[imdb] downloading ratings")
    ratings = {}
    rows = _stream("title.ratings.tsv.gz")
    next(rows)
    for tconst, rating, votes in rows:
        if int(votes) >= min_votes:
            ratings[tconst] = (float(rating), int(votes))
    print(f"[imdb] {len(ratings)} rated titles; scanning title list (about a minute)")
    index = {}
    rows = _stream("title.basics.tsv.gz")
    next(rows)
    for r in rows:
        tconst, ttype, primary, original, _, year = r[:6]
        if tconst not in ratings or ttype not in ("movie", "tvMovie") or not year.isdigit():
            continue
        y = int(year)
        if not years[0] <= y <= years[1]:
            continue
        rating, votes = ratings[tconst]
        entry = [y, rating, votes, r[8] if len(r) > 8 else "", tconst]
        for t in {norm_title(primary), norm_title(original)}:
            if t:
                index.setdefault(t, []).append(entry)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps({"built": time.time(), "films": index}), encoding="utf-8")
    print(f"[imdb] index ready: {len(index)} titles")
    return index


def load_index(max_age_days=30):
    """The cached index, rebuilt when missing or stale. None if IMDb can't be reached."""
    if INDEX.exists():
        data = json.loads(INDEX.read_text(encoding="utf-8"))
        if time.time() - data.get("built", 0) < max_age_days * 86400:
            return data["films"]
    try:
        return build_index()
    except Exception as e:
        print(f"[imdb] unavailable ({e}); ranking by Internet Archive popularity instead")
        if INDEX.exists():
            return json.loads(INDEX.read_text(encoding="utf-8"))["films"]
        return None


def lookup(index, title, year):
    """Best IMDb match for a title (+-1 year): dict(rating, votes, genres, id) or None."""
    from .fetch import norm_title
    try:
        y = int(str(year)[:4])
    except ValueError:
        y = None
    best = None
    for ey, rating, votes, genres, tconst in index.get(norm_title(title), []):
        if y is not None and abs(ey - y) > 1:
            continue
        if best is None or votes > best["votes"]:
            best = {"rating": rating, "votes": votes, "genres": genres.split(","), "id": tconst, "year": ey}
    return best


def weighted(rating, votes, m=2000, c=6.3):
    """IMDb Top-250 style score: pulls films with few votes towards the average."""
    return votes / (votes + m) * rating + m / (votes + m) * c
