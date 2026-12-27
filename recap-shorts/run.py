"""Recap Shorts — public-domain film in, vertical recap Short out.

  python run.py search "night of the living dead"     find films on the Internet Archive
  python run.py prepare <identifier or "search words">  download + transcribe + write the plan prompt
  python run.py make <identifier>                     build a Short from one film
  python run.py next                                  build from the next film in films.txt
  python run.py auto --upload                         unattended: films.txt, else find a public-domain film
  python run.py edit --upload                         unattended scene edit (music + cuts, no narration)
  python run.py long --upload                         unattended 16:9 full-movie recap (~10 min, chapters)
  python run.py comments [--dry-run]                  comment on each film's Shorts with its full recap's name + link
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
EDITS = ROOT / "edits_done.txt"
TRANSCRIPTS = ROOT / "transcripts"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "short"


def save_transcript(ident, transcript):
    """Compressed copy in transcripts/ (committed by CI) so the scene edit can reuse it without re-transcribing."""
    import gzip
    import json
    TRANSCRIPTS.mkdir(exist_ok=True)
    with gzip.open(TRANSCRIPTS / f"{ident}.json.gz", "wt", encoding="utf-8") as f:
        json.dump(transcript, f, separators=(",", ":"))



def add_thumbnail(film, info, plan, out, kind, meta, cfg):
    """Designed thumbnail for the upload (falls back to a plain frame if anything goes wrong)."""
    try:
        from pipeline.thumbs import make_thumbnail
        plan["_thumbnail"] = str(make_thumbnail(film, info["duration"], plan, out.with_suffix(".jpg"), kind, out.stem,
                                                meta, cfg))
        print(f"[thumb] {plan['_thumbnail']}")
    except Exception as e:
        print(f"[thumb] designed thumbnail failed ({e}); using a plain frame")

def load_transcript(ident):
    import gzip
    import json
    p = TRANSCRIPTS / f"{ident}.json.gz"
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def build(meta, cfg, do_upload=False, force=False, strict=False):
    """strict (auto mode): raise SkipFilm for silent films or films with too little dialogue."""
    from pipeline.assemble import assemble
    from pipeline.fetch import SkipFilm
    from pipeline.formats import styled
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
    save_transcript(meta["identifier"], transcript)
    plan = make_plan(meta, transcript, info["duration"], cfg)
    cfg = styled(cfg, plan, "recap")
    out_dir = ROOT / cfg["outdir"]
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{slug(meta['identifier'])}.mp4"
    assemble(film, info, plan, transcript, out, cfg, work)
    add_thumbnail(film, info, plan, out, "recap", meta, cfg)
    write_json(out.with_suffix(".json"), {"title": plan["title"], "description": plan["description"],
                                          "tags": plan["tags"], "source": meta["source_url"]})
    if do_upload:
        from pipeline.upload import have_credentials, upload
        interactive = sys.stdin.isatty() and not os.environ.get("CI")
        if not cfg["upload"]["enabled"]:
            print("[upload] skipped: set upload.enabled: true in config.yaml")
        elif have_credentials() or interactive:
            upload(out, plan, meta, cfg, force=force, allow_browser=interactive, kind="recap")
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


def recap_candidates(cfg):
    """The next films for a recap Short: films.txt first, else public-domain films not made yet."""
    from pipeline.fetch import discover
    a = cfg.get("auto", {})
    done_ids, done_titles = read_done()
    ident, checked = next_in_queue()
    candidates = [(ident, checked, "films.txt")] if ident else []
    if not candidates:
        print("[auto] films.txt is empty — looking for a public-domain film on the Internet Archive")
        found = discover(done_ids, done_titles, tuple(a.get("years", (1930, 1975))), a.get("color", "any"),
                         a.get("genres", []), a.get("ranking", "imdb"), int(a.get("min_votes", 1000)))
        candidates = [(r["identifier"], bool(r.get("needs_listing")), f"{r.get('title', '')} ({r.get('year', '')})"
                       + (f", IMDb {r['imdb']['rating']} from {r['imdb']['votes']:,} votes" if r.get("imdb") else "")
                       + (", no licence label but on Wikipedia's public-domain list" if r.get("needs_listing") else ""))
                      for r in found]
    return candidates


def auto(cfg, do_upload, force):
    """Unattended run: next film from films.txt, else discover one; skip unusable films."""
    from pipeline.download import SlowDownload
    from pipeline.fetch import SkipFilm, fetch
    if do_upload and cfg["upload"]["enabled"] and not force:
        from pipeline.upload import uploads_today
        if uploads_today("recap") >= int(cfg["upload"].get("daily_limit", 2)):
            print(f"[auto] daily upload limit reached ({uploads_today('recap')} recap today) — nothing to do")
            return None
    a = cfg.get("auto", {})
    candidates = recap_candidates(cfg)
    if not candidates:
        sys.exit("[auto] no usable film found")
    queue = [(*c, False) for c in candidates[: int(a.get("max_tries", 4))]]
    for ident, checked, label, patient in queue:      # a film that downloads too slowly goes to the back of the queue
        print(f"[auto] trying {ident} ({label})")
        try:
            meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=checked,
                         min_minutes=a.get("min_minutes", 55), patient=patient)
            out = build(meta, cfg, do_upload, force, strict=True)
        except SlowDownload as e:
            print(f"[auto] {ident} is downloading too slowly ({e})")
            if not patient:
                queue.append((ident, checked, label, True))
            continue
        except SkipFilm as e:
            print(f"[auto] skipping {ident}: {e}")
            mark_done(ident, "skipped", str(e)[:80])
            continue
        mark_done(ident, "made", meta["title"])
        return out
    sys.exit("[auto] every candidate film was unusable this run")


def read_edits():
    """(identifiers tried, normalised titles already edited) from edits_done.txt."""
    from pipeline.fetch import norm_title
    ids, titles = set(), set()
    for line in EDITS.read_text(encoding="utf-8").splitlines() if EDITS.exists() else []:
        p = line.split("\t")
        if p[0].strip():
            ids.add(p[0].strip())
        if len(p) >= 3 and p[1] == "made":
            titles.add(norm_title(p[2]))
    return ids, titles


def edit_candidates(cfg):
    """Recap films (newest first) whose transcript is saved and that have no scene edit yet, then new films."""
    from pipeline.fetch import norm_title
    done, edited = read_edits()
    made = [l.split("\t") for l in DONE.read_text(encoding="utf-8").splitlines()] if DONE.exists() else []
    out = [(p[0], True, f"recap film: {p[2]}") for p in reversed(made)
           if len(p) >= 3 and p[1] == "made" and p[0] not in done and norm_title(p[2]) not in edited
           and (TRANSCRIPTS / f"{p[0]}.json.gz").exists()]
    if out:
        return out
    from pipeline.fetch import discover
    a = cfg.get("auto", {})
    print("[edit] no recap film waiting — looking for a public-domain film")
    skipped = {p[0] for p in made if len(p) >= 2 and p[1] == "skipped"}
    found = discover(done | skipped, edited, tuple(a.get("years", (1930, 1975))), a.get("color", "any"),
                     a.get("genres", []), a.get("ranking", "imdb"), int(a.get("min_votes", 1000)))
    return [(r["identifier"], bool(r.get("needs_listing")), f"{r.get('title', '')} ({r.get('year', '')})")
            for r in found]


def edit(cfg, do_upload, force, film=None):
    """Scene edit Short: one scene with cuts, music and neon captions, no narration."""
    from pipeline.edit import make_edit_plan, render_edit
    from pipeline.formats import styled
    from pipeline.download import SlowDownload
    from pipeline.fetch import SkipFilm, fetch
    from pipeline.transcribe import transcribe
    if do_upload and cfg["upload"]["enabled"] and not force:
        from pipeline.upload import uploads_today
        if uploads_today("edit") >= int(cfg["upload"].get("daily_limit", 2)):
            print(f"[edit] daily upload limit reached ({uploads_today('edit')} edit today) — nothing to do")
            return None
    a = cfg.get("auto", {})
    from pipeline.fetch import norm_title
    candidates = [(film, True, "chosen")] if film else edit_candidates(cfg)
    queue = [(*c, False) for c in candidates[: int(a.get("max_tries", 4))]]
    for ident, checked, label, patient in queue:      # a film that downloads too slowly goes to the back of the queue
        print(f"[edit] trying {ident} ({label})")
        try:
            meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=checked,
                         min_minutes=a.get("min_minutes", 55), patient=patient)
            if not film and norm_title(meta["title"]) in read_edits()[1]:
                raise SkipFilm(f"already made a scene edit of {meta['title']}")
            info = probe(meta["video_path"])
            if not info["has_audio"]:
                raise SkipFilm("silent film (no audio track)")
            transcript = load_transcript(ident)
            if transcript is None:
                model = os.environ.get("WHISPER_MODEL") or cfg.get("edit", {}).get("whisper_model", "base")
                transcript = transcribe(meta["video_path"], ROOT / "state" / ident / "transcript.json", model,
                                        cfg["transcribe"]["language"])
                if len(transcript) < 80:
                    raise SkipFilm(f"only {len(transcript)} lines of dialogue")
                save_transcript(ident, transcript)
            plan = make_edit_plan(meta, transcript, info["duration"], cfg)
        except SlowDownload as e:
            print(f"[edit] {ident} is downloading too slowly ({e})")
            if not patient:
                queue.append((ident, checked, label, True))
            continue
        except SkipFilm as e:
            print(f"[edit] skipping {ident}: {e}")
            with open(EDITS, "a", encoding="utf-8") as f:
                f.write(f"{ident}\tskipped\t{str(e)[:80]}\n")
            continue
        out_dir = ROOT / cfg["outdir"]
        out_dir.mkdir(exist_ok=True)
        out = out_dir / f"{slug(ident)}-edit.mp4"
        work = ROOT / cfg["workdir"] / ident
        look = styled(cfg, plan, "edit")
        render_edit(meta["video_path"], info, plan, transcript, out, look, work)
        add_thumbnail(meta["video_path"], info, plan, out, "edit", meta, cfg)
        write_json(out.with_suffix(".json"), {"title": plan["title"], "description": plan["description"],
                                              "tags": plan["tags"], "hook": plan["hook"], "clips": plan["clips"],
                                              "source": meta["source_url"]})
        if do_upload and cfg["upload"]["enabled"]:
            from pipeline.upload import have_credentials, upload
            interactive = sys.stdin.isatty() and not os.environ.get("CI")
            if have_credentials() or interactive:
                upload(out, plan, meta, cfg, force=force, allow_browser=interactive, kind="edit")
            else:
                print("[upload] skipped: no YouTube token")
        with open(EDITS, "a", encoding="utf-8") as f:
            f.write(f"{ident}\tmade\t{meta['title']}\n")
        return out
    sys.exit("[edit] no usable film this run")


def prefetch(cfg):
    """Download the film of the next scene edit and the next recap now, so a slow server can't make them late.
    Only those are kept in films/ (GitHub Actions caches the folder between runs)."""
    import shutil
    from pipeline.download import SlowDownload
    from pipeline.fetch import SkipFilm, fetch
    films, keep = ROOT / "films", set()
    for find in (recap_candidates, edit_candidates):
        for ident, checked, label in find(cfg)[:2]:
            print(f"[prefetch] {ident} ({label})")
            try:
                fetch(ident, films, allow_unknown_rights=checked, min_minutes=cfg.get("auto", {}).get("min_minutes", 55),
                      patient=False)
            except (SkipFilm, SlowDownload) as e:     # the real run decides what to do with it
                print(f"[prefetch] not now: {e}")
                keep.add(ident)                       # a part-finished file is continued next time
                continue
            keep.add(ident)
            break
    for d in films.iterdir() if films.exists() else []:
        if d.is_dir() and d.name not in keep:
            shutil.rmtree(d)


def long_video(cfg, do_upload, force, film=None):
    """16:9 full-movie recap of the latest recap film (its transcript is saved), else of a new film."""
    from pipeline.download import SlowDownload
    from pipeline.fetch import SkipFilm, discover, fetch, norm_title
    from pipeline.formats import styled
    from pipeline.longform import chapters, long_config, make_long_plan, records_dir, thumbnail
    from pipeline.assemble import assemble
    from pipeline.transcribe import transcribe
    cfg = long_config(cfg)
    rec = records_dir()
    done_file = rec / "long_done.txt"
    if do_upload and cfg["upload"]["enabled"] and not force:
        from pipeline.upload import uploads_today
        if uploads_today("long") >= int(cfg["upload"].get("daily_limit", 1)):
            print(f"[long] daily upload limit reached ({uploads_today('long')} long video today) — nothing to do")
            return None
    rows = [l.split("\t") for l in done_file.read_text(encoding="utf-8").splitlines()] if done_file.exists() else []
    tried = {r[0] for r in rows if r[0]}
    made = {norm_title(r[2]) for r in rows if len(r) >= 3 and r[1] == "made"}
    a = cfg.get("auto", {})
    if film:
        candidates = [(film, True, "chosen")]
    else:
        recaps = [l.split("\t") for l in DONE.read_text(encoding="utf-8").splitlines()] if DONE.exists() else []
        candidates = [(r[0], True, f"recap film: {r[2]}") for r in reversed(recaps)
                      if len(r) >= 3 and r[1] == "made" and r[0] not in tried and norm_title(r[2]) not in made
                      and (TRANSCRIPTS / f"{r[0]}.json.gz").exists()]
        if not candidates:
            print("[long] no recap film waiting — looking for a public-domain film")
            skipped = {r[0] for r in recaps if len(r) >= 2 and r[1] == "skipped"}
            found = discover(tried | skipped, made, tuple(a.get("years", (1930, 1975))), a.get("color", "any"),
                             a.get("genres", []), a.get("ranking", "imdb"), int(a.get("min_votes", 1000)))
            candidates = [(r["identifier"], bool(r.get("needs_listing")), f"{r.get('title', '')} ({r.get('year', '')})")
                          for r in found]
    queue = [(*c, False) for c in candidates[: int(a.get("max_tries", 4))]]
    for ident, checked, label, patient in queue:      # a film that downloads too slowly goes to the back of the queue
        print(f"[long] trying {ident} ({label})")
        try:
            meta = fetch(ident, ROOT / cfg["workdir"], allow_unknown_rights=checked,
                         min_minutes=a.get("min_minutes", 55), patient=patient)
            if not film and norm_title(meta["title"]) in made:
                raise SkipFilm(f"already made a long recap of {meta['title']}")
            info = probe(meta["video_path"])
            if not info["has_audio"]:
                raise SkipFilm("silent film (no audio track)")
            transcript = load_transcript(ident)
            if transcript is None:
                model = os.environ.get("WHISPER_MODEL") or cfg["transcribe"]["model"]
                transcript = transcribe(meta["video_path"], ROOT / "state" / ident / "transcript.json", model,
                                        cfg["transcribe"]["language"])
                if len(transcript) < 80:
                    raise SkipFilm(f"only {len(transcript)} lines of dialogue")
                save_transcript(ident, transcript)
            plan = make_long_plan(meta, transcript, info["duration"], cfg)
        except SlowDownload as e:
            print(f"[long] {ident} is downloading too slowly ({e})")
            if not patient:
                queue.append((ident, checked, label, True))
            continue
        except SkipFilm as e:
            print(f"[long] skipping {ident}: {e}")
            with open(done_file, "a", encoding="utf-8") as f:
                f.write(f"{ident}\tskipped\t{str(e)[:80]}\n")
            continue
        out_dir = ROOT / cfg["outdir"]
        out_dir.mkdir(exist_ok=True)
        out = out_dir / f"{slug(ident)}-long.mp4"
        look = styled(cfg, plan, "long")
        total = assemble(meta["video_path"], info, plan, transcript, out, look, ROOT / cfg["workdir"] / ident / "long")
        ch = chapters(plan)
        if ch:
            plan["description"] = f"{plan.get('description', '').strip()}\n\n{ch}"
        add_thumbnail(meta["video_path"], info, plan, out, "long", meta, cfg)
        if not plan.get("_thumbnail"):
            plan["_thumbnail"] = str(thumbnail(meta["video_path"], info, plan, out.with_suffix(".jpg")))
        write_json(out.with_suffix(".json"), {"title": plan["title"], "description": plan["description"],
                                              "tags": plan["tags"], "minutes": round(total / 60, 1),
                                              "source": meta["source_url"]})
        print(f"[long] done: {out} ({total / 60:.1f} min)\n{ch}")
        if do_upload and cfg["upload"]["enabled"]:
            from pipeline.upload import have_credentials, upload
            interactive = sys.stdin.isatty() and not os.environ.get("CI")
            if have_credentials() or interactive:
                upload(out, plan, meta, cfg, force=force, allow_browser=interactive, kind="long")
            else:
                print("[upload] skipped: no YouTube token")
        with open(done_file, "a", encoding="utf-8") as f:
            f.write(f"{ident}\tmade\t{meta['title']}\n")
        return out
    sys.exit("[long] no usable film this run")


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
    sub.add_parser("prefetch", help="download the next films now, for the coming runs")
    s = sub.add_parser("search"); s.add_argument("query")
    m = sub.add_parser("make"); m.add_argument("identifier"); m.add_argument("--rights-checked", action="store_true")
    n = sub.add_parser("next")
    au = sub.add_parser("auto", help="unattended: films.txt first, else discover a public-domain film")
    ed = sub.add_parser("edit", help="scene edit: one scene, music + cuts, no narration")
    ed.add_argument("--film", help="Internet Archive identifier (rights checked by you)")
    lo = sub.add_parser("long", help="16:9 full-movie recap (~10 min) with chapters and music")
    lo.add_argument("--film", help="Internet Archive identifier (rights checked by you)")
    co = sub.add_parser("comments", help="comment on Shorts whose film has a full recap (also runs after long --upload)")
    co.add_argument("--dry-run", action="store_true", help="show the comments without posting")
    co.add_argument("--config")
    pr = sub.add_parser("prepare"); pr.add_argument("query_or_id"); pr.add_argument("--rights-checked", action="store_true")
    pr.add_argument("--config")
    l = sub.add_parser("local"); l.add_argument("video"); l.add_argument("--title", required=True)
    l.add_argument("--year", default="")
    for p in (m, n, l, au, ed, lo):
        p.add_argument("--upload", action="store_true")
        p.add_argument("--force", action="store_true", help="upload even if today's upload limit is reached")
        p.add_argument("--config")
    a = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):          # a Windows console can't print the emoji in titles and links
        stream.reconfigure(errors="replace")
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

    if a.cmd == "prefetch":
        prefetch(cfg)
        return
    if a.cmd == "auto":
        auto(cfg, a.upload, a.force)
        return
    if a.cmd == "edit":
        edit(cfg, a.upload, a.force, a.film)
        return
    if a.cmd == "long":
        long_video(cfg, a.upload, a.force, a.film)
        if a.upload and cfg["upload"]["enabled"]:
            from pipeline.comments import comment_on_shorts
            comment_on_shorts(cfg)
        return
    if a.cmd == "comments":
        from pipeline.comments import comment_on_shorts
        comment_on_shorts(cfg, dry_run=a.dry_run)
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
