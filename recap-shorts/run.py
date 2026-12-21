"""Recap Shorts — public-domain film in, vertical recap Short out.

  python run.py search "night of the living dead"     find films on the Internet Archive
  python run.py prepare <identifier or "search words">  download + transcribe + write the plan prompt
  python run.py make <identifier>                     build a Short from one film
  python run.py next                                  build from the next film in films.txt
  python run.py auto --upload                         unattended: films.txt, else find a public-domain film
  python run.py local film.mp4 --title "My Film"      use a video file you own instead
Add --upload to send the result to YouTube (needs YT_* secrets and upload.enabled: true).
"""
import argparse
import os
import re
import sys
from pathlib import Path

from pipeline.common import ROOT, load_config, probe, write_json

QUEUE, DONE = ROOT / "films.txt", ROOT / "done.txt"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "short"


def build(meta, cfg, do_upload=False, force=False, strict=False):
    """strict (auto mode): raise SkipFilm for silent films or films with too little dialogue."""
    from pipeline.assemble import assemble
    from pipeline.fetch import SkipFilm
    from pipeline.plan import make_plan
    from pipeline.transcribe import transcribe

    work = ROOT / cfg["workdir"] / meta["identifier"]
    work.mkdir(parents=True, exist_ok=True)
    film = Path(meta["video_path"])
    info = probe(film)
    print(f"[info] {info['width']}x{info['height']}, {info['duration'] / 60:.0f} min, audio={info['has_audio']}")
    if not info["has_audio"]:
        if strict:
            raise SkipFilm("silent film (no audio track)")
        print("[warn] silent film: no dialogue for hooks or planning — a talkie works much better")
    model = os.environ.get("WHISPER_MODEL") or cfg["transcribe"]["model"]
    transcript = transcribe(film, ROOT / "state" / meta["identifier"] / "transcript.json", model, cfg["transcribe"]["language"])
    if strict and len(transcript) < 80:
        raise SkipFilm(f"only {len(transcript)} lines of dialogue")
    plan = make_plan(meta, transcript, info["duration"], cfg)
    out_dir = ROOT / cfg["outdir"]
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{slug(meta['identifier'])}.mp4"
    assemble(film, info, plan, transcript, out, cfg, work)
    write_json(out.with_suffix(".json"), {"title": plan["title"], "description": plan["description"],
                                          "tags": plan["tags"], "source": meta["source_url"]})
    if do_upload:
        from pipeline.upload import have_credentials, upload
        interactive = sys.stdin.isatty() and not os.environ.get("CI")
        if not cfg["upload"]["enabled"]:
            print("[upload] skipped: set upload.enabled: true in config.yaml")
        elif have_credentials() or interactive:
            upload(out, plan, meta, cfg, force=force, allow_browser=interactive)
        else:
            print("[upload] skipped: no YouTube token (run  python -m pipeline.upload auth  or set YOUTUBE_TOKEN_JSON)")
    return out


def prepare(query_or_id, cfg, rights_checked):
    """Pass 1: find + download + transcribe, and write the planning prompt (no API key needed)."""
    from pipeline.fetch import fetch, search
    from pipeline.plan import build_prompt
    from pipeline.transcribe import transcribe

    ident = query_or_id
    if " " in query_or_id:
        hits = search(query_or_id)
        if not hits:
            sys.exit(f"No Internet Archive results for: {query_or_id}")
        ident = hits[0]["identifier"]
        print(f"[prepare] picked {ident}")
    meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=rights_checked)
    info = probe(meta["video_path"])
    state = ROOT / "state" / ident
    transcript = transcribe(meta["video_path"], state / "transcript.json",
                            cfg["transcribe"]["model"], cfg["transcribe"]["language"])
    write_json(state / "meta.json", {**{k: v for k, v in meta.items() if k != "video_path"}, "info": info})
    (ROOT / "plans").mkdir(exist_ok=True)
    (ROOT / "plans" / f"{ident}.prompt.txt").write_text(
        build_prompt(meta, transcript, info["duration"], cfg["plan"]["target_seconds"]), encoding="utf-8")
    print(f"[prepare] ready: state/{ident}/ and plans/{ident}.prompt.txt")
    return ident


def read_done():
    """done.txt lines:  identifier<TAB>status<TAB>title   (older files: identifier only)."""
    ids, titles = set(), set()
    from pipeline.fetch import norm_title
    for line in DONE.read_text(encoding="utf-8").splitlines() if DONE.exists() else []:
        parts = line.split("\t")
        if parts[0].strip():
            ids.add(parts[0].strip())
        if len(parts) >= 3 and parts[1] == "made":
            titles.add(norm_title(parts[2]))
    return ids, titles


def mark_done(ident, status, title=""):
    with open(DONE, "a", encoding="utf-8") as f:
        f.write(f"{ident}\t{status}\t{title}\n")


def auto(cfg, do_upload, force):
    """Unattended run: next film from films.txt, else discover one; skip unusable films."""
    from pipeline.fetch import SkipFilm, discover, fetch
    if do_upload and cfg["upload"]["enabled"] and not force:
        from pipeline.upload import uploads_today
        if uploads_today() >= int(cfg["upload"].get("daily_limit", 2)):
            print(f"[auto] daily upload limit reached ({uploads_today()} today) — nothing to do")
            return None
    a = cfg.get("auto", {})
    done_ids, done_titles = read_done()
    ident, checked = next_in_queue()
    candidates = [(ident, checked, "films.txt")] if ident else []
    if not candidates:
        print("[auto] films.txt is empty — looking for a public-domain film on the Internet Archive")
        found = discover(done_ids, done_titles, tuple(a.get("years", (1930, 1975))), a.get("color", "any"),
                         a.get("genres", []), a.get("ranking", "imdb"), int(a.get("min_votes", 1000)))
        candidates = [(r["identifier"], False, f"{r.get('title', '')} ({r.get('year', '')})"
                       + (f", IMDb {r['imdb']['rating']} from {r['imdb']['votes']:,} votes" if r.get("imdb") else ""))
                      for r in found]
    if not candidates:
        sys.exit("[auto] no usable film found")
    for ident, checked, label in candidates[: int(a.get("max_tries", 4))]:
        print(f"[auto] trying {ident} ({label})")
        try:
            meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=checked,
                         min_minutes=a.get("min_minutes", 55))
            out = build(meta, cfg, do_upload, force, strict=True)
        except SkipFilm as e:
            print(f"[auto] skipping {ident}: {e}")
            mark_done(ident, "skipped", str(e)[:80])
            continue
        mark_done(ident, "made", meta["title"])
        return out
    sys.exit("[auto] every candidate film was unusable this run")


def next_in_queue():
    done, _ = read_done()
    for line in QUEUE.read_text().splitlines() if QUEUE.exists() else []:
        line = line.split("#")[0].strip()
        if not line:
            continue
        ident = line.lstrip("!")
        if ident not in done:
            return ident, line.startswith("!")
    return None, False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search"); s.add_argument("query")
    m = sub.add_parser("make"); m.add_argument("identifier"); m.add_argument("--rights-checked", action="store_true")
    n = sub.add_parser("next")
    au = sub.add_parser("auto", help="unattended: films.txt first, else discover a public-domain film")
    pr = sub.add_parser("prepare"); pr.add_argument("query_or_id"); pr.add_argument("--rights-checked", action="store_true")
    pr.add_argument("--config")
    l = sub.add_parser("local"); l.add_argument("video"); l.add_argument("--title", required=True)
    l.add_argument("--year", default="")
    for p in (m, n, l, au):
        p.add_argument("--upload", action="store_true")
        p.add_argument("--force", action="store_true", help="upload even if today's upload limit is reached")
        p.add_argument("--config")
    a = ap.parse_args()
    cfg = load_config(getattr(a, "config", None))

    if a.cmd == "search":
        from pipeline.fetch import search
        search(a.query)
        return
    if a.cmd == "prepare":
        prepare(a.query_or_id, cfg, a.rights_checked)
        return
    if a.cmd == "local":
        meta = {"identifier": slug(a.title), "title": a.title, "year": a.year, "rights": "owned",
                "source_url": "", "video_path": str(Path(a.video).resolve())}
        build(meta, cfg, a.upload, a.force)
        return

    if a.cmd == "auto":
        auto(cfg, a.upload, a.force)
        return

    from pipeline.fetch import SkipFilm, fetch
    if a.cmd == "make":
        ident, checked = a.identifier, a.rights_checked
    else:
        ident, checked = next_in_queue()
        if not ident:
            sys.exit("films.txt has no unprocessed films left.")
    try:
        meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=checked)
    except SkipFilm as e:
        sys.exit(str(e))
    build(meta, cfg, a.upload, a.force)
    mark_done(ident, "made", meta["title"])


if __name__ == "__main__":
    main()
