"""Background music for the narration: royalty-free tracks downloaded on demand and cached in music/.

The default tracks are by Kevin MacLeod (incompetech.com), licensed CC BY 4.0, so every upload credits the
track it used (plan["music_credit"] is appended to the YouTube description). You can also drop your own
tracks into music/; a file named <name>.mp3 is credited from <name>.txt if that exists.
"""
import random
import urllib.parse
import urllib.request

from .common import ROOT

MUSIC_DIR = ROOT / "music"
INCOMPETECH = "https://incompetech.com/music/royalty-free/mp3-royaltyfree/{}.mp3"
CREDIT = ('Music: "{title}" by Kevin MacLeod (incompetech.com)\n'
          "Licensed under Creative Commons: By Attribution 4.0 License\n"
          "http://creativecommons.org/licenses/by/4.0/")
EXTS = (".mp3", ".wav", ".m4a", ".ogg")


def _file_for(title, folder=MUSIC_DIR):
    return folder / (title.lower().replace(" ", "_") + ".mp3")


def ensure_tracks(titles, folder=MUSIC_DIR):
    """Download any missing configured tracks. Failures are skipped: music is optional."""
    folder.mkdir(parents=True, exist_ok=True)
    for title in titles:
        f = _file_for(title, folder)
        if f.exists() and f.stat().st_size > 500_000:
            continue
        try:
            print(f"[music] downloading {title}")
            tmp = f.with_suffix(".part")
            urllib.request.urlretrieve(INCOMPETECH.format(urllib.parse.quote(title)), tmp)
            if tmp.stat().st_size < 500_000:
                raise ValueError("file too small")
            tmp.replace(f)
            f.with_suffix(".txt").write_text(CREDIT.format(title=title), encoding="utf-8")
        except Exception as e:
            print(f"[music] could not get {title}: {e}")


def pick_track(cfg, kind="recap"):
    """(path, credit) of a random track, or (None, "") when music is off or unavailable.
    Recaps use music/ (audio.music_tracks); scene edits use music/edit/ (edit.music_tracks)."""
    a = cfg["audio"] if kind == "recap" else cfg.get("edit", {})
    if not a.get("music", True):
        return None, ""
    folder = MUSIC_DIR if kind == "recap" else MUSIC_DIR / kind
    ensure_tracks(a.get("music_tracks", []), folder)
    tracks = [p for p in folder.glob("*") if p.suffix.lower() in EXTS and p.stat().st_size > 500_000]
    wanted = {_file_for(t, folder) for t in a.get("music_tracks", [])}      # this format's mood, if we have it
    tracks = [p for p in tracks if p in wanted] or tracks
    if not tracks:
        return None, ""
    track = random.choice(tracks)
    credit_file = track.with_suffix(".txt")
    credit = credit_file.read_text(encoding="utf-8").strip() if credit_file.exists() else ""
    return track, credit
