"""Download a film from the Internet Archive and check its rights metadata."""
import re
from pathlib import Path

import internetarchive as ia

from .common import ROOT, load_config, read_json, write_json
from .download import best_file, download

PD_HINTS = ("publicdomain", "/mark/1.0", "/zero/1.0")
OK_CC = ("/by/", "/by-sa/")          # CC licences that allow derivative works (ND/NC do not fit a monetised recap)
VIDEO_FORMATS = ("h.264 HD", "h.264", "MPEG4", "512Kb MPEG4", "h.264 IA")


def rights_status(meta):
    lic = (meta.get("licenseurl") or "").lower()
    if any(h in lic for h in PD_HINTS):
        return "public-domain"
    if "creativecommons" in lic and any(c in lic for c in OK_CC) and "/nc" not in lic:
        return "cc-derivatives-ok"
    if "creativecommons" in lic:
        return "cc-restricted"
    return "unknown"


def _seconds(length):
    """IA file 'length' is seconds ('5521.3') or 'HH:MM:SS'."""
    try:
        if length and ":" in str(length):
            parts = [float(p) for p in str(length).split(":")]
            return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
        return float(length or 0)
    except ValueError:
        return 0.0


def search(query, rows=15):
    q = f"({query}) AND mediatype:movies AND collection:feature_films"
    results = []
    for r in ia.search_items(q, fields=["identifier", "title", "year", "licenseurl", "downloads"],
                             params={"rows": rows}):
        results.append(r)
        if len(results) >= rows:
            break
    results.sort(key=lambda r: -int(r.get("downloads") or 0))
    for r in results:
        print(f"{r['identifier']:<45} {str(r.get('year','')):<6} {rights_status(r):<18} {r.get('title','')[:60]}")
    return results


class SkipFilm(Exception):
    """This film can't be used (no licence, no MP4, too short...) — move on to another one."""


def norm_title(title):
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", str(title or "").lower())
    t = re.sub(r"\b(the|a|an|ipod|hd|colorized|4k|60fps|full movie|movie|film)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


BAD_WORDS = ("criterion", "remaster", "restored", "restoration",       # new restorations can carry their own copyright
             "trailer", "ipod", "colorized", "4k", "60fps", "double feature", "analysis", "excerpt",
             "silent", "documentary", "cartoon", "serial", "chapter", "episode", "newsreel", "festival",
             "compilation", "collection", "nazi", "camps", "nudist", "sex", "madness", "propaganda", "war_department",
             "burlesque", "striptease", "teaserama", "pin-up", "que viva")
BAD_SUBJECTS = "documentary OR propaganda OR newsreel OR nudist OR exploitation OR compilation OR educational OR sexploitation OR burlesque OR striptease"


def _search_films(q, done_ids, seen, limit=25, rows=300, licensed=True):
    """licensed=False also returns items without a licence (they must pass the Wikipedia check later)."""
    out = []
    for r in ia.search_items(q, fields=["identifier", "title", "year", "licenseurl", "downloads", "color", "subject"],
                             sorts=["downloads desc"], params={"rows": rows}):
        if len(out) >= limit:
            break
        ident, title = r.get("identifier"), str(r.get("title", ""))
        if not ident:
            continue
        nt = norm_title(title)
        status = rights_status(r)
        if ident in done_ids or not nt or nt in seen or status == "cc-restricted":
            continue
        if status != "public-domain" and (licensed or status != "unknown"):
            continue
        if any(w in title.lower() or w in ident.lower() for w in BAD_WORDS):
            continue
        seen.add(nt)
        out.append(r)
    return out


SCIFI = ("science fiction", "sci-fi", "scifi", "outer space")
PD_ITEMS = Path(__file__).resolve().parent.parent / "cache" / "ia_pd_list_items.json"


def _pd_list_items(pd_films, years, max_age_days=30):
    """Most-downloaded Internet Archive item for each film on Wikipedia's public-domain list.
    The ~130 title searches are slow, so the result is cached for a month."""
    import json
    import time
    if PD_ITEMS.exists():
        data = json.loads(PD_ITEMS.read_text(encoding="utf-8"))
        if time.time() - data["built"] < max_age_days * 86400:
            return data["items"]
    items = []
    for f in pd_films:
        if len(f) < 3 or not f[1] or not (min(f[1]) <= years[1] and max(f[1]) >= years[0]):
            continue
        name = f[2].replace('"', "")
        q = f'mediatype:movies AND title:("{name}") AND NOT subject:({BAD_SUBJECTS})'
        try:
            for r in ia.search_items(q, fields=["identifier", "title", "year", "licenseurl", "downloads", "color",
                                                "subject"], sorts=["downloads desc"], params={"rows": 20}):
                if r.get("identifier") and norm_title(r.get("title", "")) == f[0]:
                    items.append(r)
                    break
        except Exception as e:
            print(f"[discover] lookup failed for {name}: {e}")
    PD_ITEMS.parent.mkdir(parents=True, exist_ok=True)
    PD_ITEMS.write_text(json.dumps({"built": time.time(), "items": items}), encoding="utf-8")
    print(f"[discover] found {len(items)} of Wikipedia's public-domain films on the Internet Archive")
    return items


def _subjects(r):
    s = r.get("subject") or []
    return " ".join(s if isinstance(s, list) else [s]).lower()


def discover(done_ids, done_titles, years=(1930, 1975), color="any", genres=(), ranking="imdb",
             min_votes=1000, pool=600, **_):
    """Public-domain feature films not done yet, best first.

    Uploaders set the Internet Archive's licence labels and get them wrong (The Killing, 1956, was labelled public
    domain but MGM owns it), so a film is only used when Wikipedia's sourced US public-domain list has it too.
    Ranking "imdb": every candidate is matched to IMDb and ranked by IMDb's weighted rating (rating and
    number of votes together); films IMDb doesn't know, or with fewer than `min_votes` votes, are dropped.
    Ranking "popular": Internet Archive downloads. Either way, films in `genres` (IMDb genres Horror,
    Mystery, Thriller, Film-Noir, Crime, or matching Internet Archive subject tags) come first.
    color: "prefer" = colour films first; "only" = colour only; "any" = colour and black-and-white alike.
    """
    films = f"mediatype:movies AND NOT subject:({BAD_SUBJECTS}) AND year:[{years[0]} TO {years[1]}]"
    if color == "only":
        films += " AND color:(color OR colour)"
    from . import pdlist
    pd_films = pdlist.load()
    seen = set(done_titles)
    # 1) feature films labelled public domain by the uploader, then the same anywhere else on the archive
    pd_label = f"{films} AND licenseurl:*publicdomain*"
    cands = _search_films(f"{pd_label} AND collection:feature_films", done_ids, seen, limit=pool, rows=500)
    cands += _search_films(pd_label, done_ids, seen, limit=pool, rows=500)
    # 2) every film on Wikipedia's public-domain list, looked up by name (labelled or not)
    for r in _pd_list_items(pd_films, years):
        nt = norm_title(r.get("title", ""))
        if r.get("identifier") in done_ids or nt in seen or rights_status(r) == "cc-restricted":
            continue
        if any(w in str(r.get("title", "")).lower() or w in r["identifier"].lower() for w in BAD_WORDS):
            continue
        seen.add(nt)
        cands.append(r)
    index = None
    if ranking == "imdb":
        from . import imdb
        index = imdb.load_index()
    genre_words = [g.lower() for g in genres]
    ranked = []
    for r in cands:
        subj = _subjects(r)
        is_colour = str(r.get("color", "")).lower() in ("color", "colour")
        if index is not None:
            m = imdb.lookup(index, r.get("title", ""), r.get("year", ""))
            if not m or m["votes"] < min_votes or not years[0] <= m["year"] <= years[1]:
                continue
            r["imdb"] = m
            score = imdb.weighted(m["rating"], m["votes"])
            in_genre = bool(genres) and (bool(set(m["genres"]) & imdb.THRILL) or any(g in subj for g in genre_words))
            scifi = "Sci-Fi" in m["genres"]                 # IMDb genres beat uploader tags
        else:
            score = float(r.get("downloads") or 0)
            in_genre = bool(genres) and any(g in subj for g in genre_words)
            scifi = any(w in subj for w in SCIFI)
        in_genre = in_genre and not scifi
        r["pd_listed"] = pdlist.listed(pd_films, r.get("title", ""), r.get("year", ""))
        r["needs_listing"] = rights_status(r) != "public-domain"
        if not r["pd_listed"]:
            continue                                     # only the uploader says so: never used
        ranked.append(((in_genre, color == "prefer" and is_colour, score), r))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in ranked]


def fetch(identifier, workdir, allow_unknown_rights=False, min_minutes=0, patient=True):
    """The film's file and details. patient=False: raises SlowDownload instead of waiting for a very slow server."""
    opts = load_config().get("download") or {}
    out_dir = Path(workdir) / identifier
    early = ROOT / "films" / identifier               # downloaded ahead of time (run.py prefetch)
    if early.exists():
        out_dir = early
    meta_path = out_dir / "meta.json"
    if meta_path.exists():
        meta = read_json(meta_path)
        video = out_dir / Path(meta["video_path"]).name
        if video.exists():
            meta["video_path"] = str(video)
            return meta

    item = ia.get_item(identifier)
    md = item.metadata
    if not md:
        raise SkipFilm(f"Internet Archive item not found: {identifier}")
    status = rights_status(md)
    print(f"[fetch] {md.get('title')} ({md.get('year', '?')}) — rights: {status} {md.get('licenseurl', '')}")
    if status == "cc-restricted":
        raise SkipFilm("Licence forbids derivatives or commercial use — pick another film.")
    if status == "unknown" and not allow_unknown_rights:
        raise SkipFilm(
            "No licence on this item. Many feature_films items are public domain but not all are.\n"
            "Check the film's copyright status yourself, then add it to films.txt with  !  in front "
            "(e.g.  !his_girl_friday ) to confirm.")

    files = [f for f in item.files if f.get("format") in VIDEO_FORMATS and f["name"].endswith((".mp4", ".mpeg4"))]
    if not files:
        files = [f for f in item.files if f["name"].lower().endswith(".mp4")]
    if not files:
        raise SkipFilm("No MP4 file in this item.")
    best = best_file(files, _seconds, float(opts.get("max_mb", 800)))
    length = _seconds(best.get("length"))
    if min_minutes and length and length < min_minutes * 60:
        raise SkipFilm(f"Only {length / 60:.0f} min long — not a feature film.")
    if int(best.get("size", 0) or 0) > 3e9:
        raise SkipFilm("Video file over 3 GB — too big for a CI runner.")
    print(f"[fetch] downloading {best['name']} ({int(best.get('size', 0) or 0) / 1e6:.0f} MB)")
    out_dir.mkdir(parents=True, exist_ok=True)
    video = out_dir / Path(best["name"]).name
    download(identifier, best["name"], video, int(best.get("size", 0) or 0),
             None if patient else float(opts.get("max_minutes", 25)))

    srt = [f["name"] for f in item.files if f["name"].lower().endswith(".srt")]
    meta = {
        "identifier": identifier,
        "title": md.get("title", identifier),
        "year": md.get("year") or (md.get("date") or "")[:4],
        "rights": status,
        "licenseurl": md.get("licenseurl", ""),
        "source_url": f"https://archive.org/details/{identifier}",
        "video_path": str(video),
        "srt": srt,
    }
    write_json(meta_path, meta)
    return meta
