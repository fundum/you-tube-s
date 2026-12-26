"""TEMPORARY (removed before merging): plan + render one video with the real Gemini, upload nothing to YouTube."""
import json, os, shutil, sys, time
from pathlib import Path
kind, film = sys.argv[1:3]
rec = Path("test_records").resolve(); rec.mkdir(exist_ok=True)
if kind == "long":
    (rec / "uploads.json").write_text(json.dumps([{"kind": "long", "title": "A Hunt for History's Darkest Monster"}] * 2))
    os.environ["RECAP_RECORDS"] = str(rec)
sys.path.insert(0, ".")
import run
from pipeline.common import ROOT, load_config, probe, write_json
from pipeline import edit as E, formats as F, longform as L
from pipeline.fetch import fetch
cfg = load_config(); t0 = time.time()
meta = fetch(film, ROOT / cfg["workdir"], allow_unknown_rights=True)
tr = run.load_transcript(film); ident = f"{film}-test"; meta = {**meta, "identifier": ident}
write_json(ROOT / "state" / ident / "transcript.json", tr)
info = probe(meta["video_path"]); print("film", info, f"{time.time() - t0:.0f}s")
if kind == "recap":
    out = run.build(meta, cfg, False); plan = json.load(open(ROOT / "plans" / f"{ident}.json", encoding="utf-8"))
elif kind == "edit":
    plan = E.make_edit_plan(meta, tr, info["duration"], cfg); out = ROOT / "output" / f"{ident}-edit.mp4"; out.parent.mkdir(exist_ok=True)
    E.render_edit(meta["video_path"], info, plan, tr, out, F.styled(cfg, plan, "edit"), ROOT / "work" / ident)
    run.add_thumbnail(meta["video_path"], info, plan, out, "edit", meta, cfg)
else:
    cfg = L.long_config(cfg); plan = L.make_long_plan(meta, tr, info["duration"], cfg); out = ROOT / "output" / f"{ident}-long.mp4"; out.parent.mkdir(exist_ok=True)
    from pipeline.assemble import assemble
    print("PLAN READY", f"{time.time() - t0:.0f}s"); assemble(meta["video_path"], info, plan, tr, out, F.styled(cfg, plan, "long"), ROOT / "work" / ident)
    run.add_thumbnail(meta["video_path"], info, plan, out, "long", meta, cfg); print(L.chapters(plan))
clean = {k: v for k, v in plan.items() if not k.startswith("_") and k not in ("segments", "tags")}
print("\n===== PLAN\n" + json.dumps(clean, indent=1, ensure_ascii=False))
for s in plan.get("segments", []):
    print(f"{s['mode'][:5]:5} [{s.get('label', '')}] <{s.get('chapter', '')}> " + (s.get("text") or f"{s['start']:.0f}-{s['end']:.0f} s real dialogue"))
print("format problem:", repr(F.problem(plan, kind, () )), "| length", round(probe(out)["duration"]), "s | thumbnail", plan.get("_thumbnail"), "| total", f"{time.time() - t0:.0f}s")
