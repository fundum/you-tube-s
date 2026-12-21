"""Download a film from the Internet Archive and check its rights metadata."""
import re
from pathlib import Path

import internetarchive as ia

from .common import read_json, write_json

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


BAD_WORDS = ("trailer", "ipod", "colorized", "4k", "60fps", "double feature", "analysis", "excerpt",
             "silent", "documentary", "cartoon", "serial", "chapter", "episode", "newsreel", "festival",
             "compilation", "collection", "nazi", "camps", "nudist", "sex", "madness", "propaganda", "war_department",
             "burlesque", "striptease", "teaserama", "pin-up", "que viva")
BAD_SUBJECTS = "documentary OR propaganda OR newsreel OR nudist OR exploitation OR compilation OR educational OR sexploitation OR burlesque OR striptease"


def _search_films(q, done_ids, seen, limit=25, rows=300):
    out = []
    for r in ia.search_items(q, fields=["identifier", "title", "year", "licenseurl", "downloads", "color"],
                             sorts=["downloads desc"], params={"rows": rows}):
        if len(out) >= limit:
            break
        ident, title = r.get("identifier"), str(r.get("title", ""))
        if not ident:
            continue
        nt = norm_title(title)
        if ident in done_ids or not nt or nt in seen or rights_status(r) != "public-domain":
            continue
        if any(w in title.lower() or w in ident.lower() for w in BAD_WORDS):
            continue
        seen.add(nt)
        out.append(r)
    return out


def _any_of(words):
    return "(" + " OR ".join(f'"{w}"' if " " in w else w for w in words) + ")"


def discover(done_ids, done_titles, years=(1930, 1965), color="prefer", color_years=(1930, 1975),
             genres=(), genre_years=(1930, 1975)):
    """Most-downloaded public-domain-licensed feature films not done yet (best first).

    genres: Internet Archive subject tags to prefer (e.g. horror, mystery, thriller); those films come
    first, most popular first, then any other popular film once they run out.
    color: "prefer" = colour films first, then black-and-white; "only" = colour only; "any" = no preference.
    Colour films may be a little newer (color_years), since many 1970s colour films are public domain too.
    """
    base = f"collection:feature_films AND mediatype:movies AND licenseurl:*publicdomain* AND NOT subject:({BAD_SUBJECTS})"
    seen = set(done_titles)
    out = []
    if genres:
        out += _search_films(f"{base} AND year:[{genre_years[0]} TO {genre_years[1]}] AND subject:{_any_of(genres)} "
                             f'AND NOT subject:("science fiction" OR sci-fi OR scifi OR "outer space")',
                             done_ids, seen)
    if color in ("prefer", "only"):
        out += _search_films(f"{base} AND year:[{color_years[0]} TO {color_years[1]}] AND color:(color OR colour)",
                             done_ids, seen)
    if color != "only":
        out += _search_films(f"{base} AND year:[{years[0]} TO {years[1]}]", done_ids, seen)
    return out


def fetch(identifier, workdir, allow_unknown_rights=False, min_minutes=0):
    out_dir = Path(workdir) / identifier
    meta_path = out_dir / "meta.json"
    if meta_path.exists():
        meta = read_json(meta_path)
        if Path(meta["video_path"]).exists():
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
    rank = {fmt: i for i, fmt in enumerate(VIDEO_FORMATS)}
    best = sorted(files, key=lambda f: (rank.get(f.get("format"), 99), -int(f.get("size", 0) or 0)))[0]
    length = _seconds(best.get("length"))
    if min_minutes and length and length < min_minutes * 60:
        raise SkipFilm(f"Only {length / 60:.0f} min long — not a feature film.")
    if int(best.get("size", 0) or 0) > 3e9:
        raise SkipFilm("Video file over 3 GB — too big for a CI runner.")
    print(f"[fetch] downloading {best['name']} ({int(best.get('size', 0) or 0) / 1e6:.0f} MB)")
    out_dir.mkdir(parents=True, exist_ok=True)
    item.download(files=[best["name"]], destdir=str(out_dir), no_directory=True, verbose=False, retries=5)

    srt = [f["name"] for f in item.files if f["name"].lower().endswith(".srt")]
    meta = {
        "identifier": identifier,
        "title": md.get("title", identifier),
        "year": md.get("year") or (md.get("date") or "")[:4],
        "rights": status,
        "licenseurl": md.get("licenseurl", ""),
        "source_url": f"https://archive.org/details/{identifier}",
        "video_path": str(out_dir / best["name"]),
        "srt": srt,
    }
    write_json(meta_path, meta)
    return meta
