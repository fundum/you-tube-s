"""Download a film from the Internet Archive without letting a slow server hold up the day's video."""
import time
from pathlib import Path
from urllib.parse import quote


class SlowDownload(Exception):
    """The film would take too long right now. Not the film's fault: it is tried again later, never marked skipped."""


def _num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def best_file(files, seconds, max_mb=800):
    """The copy to use: the whole film (not one part of it), the sharpest one up to max_mb, else the smallest above it.
    files: Internet Archive file entries; seconds: turns their 'length' into seconds."""
    longest = max((seconds(f.get("length")) for f in files), default=0)
    whole = [f for f in files if not longest or not f.get("length") or seconds(f["length"]) >= longest * 0.9] or files
    size, height = (lambda f: _num(f.get("size"))), (lambda f: _num(f.get("height")))
    fits = [f for f in whole if size(f) <= max_mb * 1e6]
    good = [f for f in fits if height(f) >= 400 or not height(f)]
    if good:
        return max(good, key=lambda f: (height(f), size(f)))
    bigger = [f for f in whole if max_mb * 1e6 < size(f) <= 3e9 and height(f) >= 400]
    if bigger:                                        # only tiny pictures under the limit: take the lightest good one
        return min(bigger, key=size)
    return max(fits, key=lambda f: (height(f), size(f))) if fits else min(whole, key=size)


def download(identifier, name, path, size=0, max_minutes=25, grace=90):
    """Save the file at `path`, continuing a part-finished one. Raises SlowDownload when, after `grace` seconds, the
    recent speed says it needs more than max_minutes more (max_minutes None: keep going however slow)."""
    import requests
    path = Path(path)
    part = path.with_name(path.name + ".part")
    url = f"https://archive.org/download/{quote(identifier)}/{quote(name)}"
    marks, failures, begun = [], 0, time.time()
    while True:
        have = part.stat().st_size if part.exists() else 0
        if size and have >= size:
            break
        try:
            with requests.get(url, headers={"Range": f"bytes={have}-"} if have else {}, stream=True, timeout=(20, 60)) as r:
                if r.status_code == 416:              # nothing left to send, or a stale part: start again
                    part.unlink(missing_ok=True)
                    raise OSError("the part-finished file doesn't match")
                r.raise_for_status()
                if have and r.status_code != 206:     # the server ignored the range
                    have = 0
                size = size or have + int(r.headers.get("Content-Length") or 0)
                with open(part, "ab" if have else "wb") as f:
                    for chunk in r.iter_content(1 << 18):
                        f.write(chunk)
                        have += len(chunk)
                        failures, now = 0, time.time()
                        if not marks or now - marks[-1][0] >= 5:
                            marks = [m for m in marks if now - m[0] <= 90] + [(now, have)]
                            _too_slow(marks, size, begun, max_minutes, grace)
            if not size or have >= size:
                break
            raise OSError("the connection closed early")
        except (requests.RequestException, OSError) as e:
            failures += 1
            missing = getattr(getattr(e, "response", None), "status_code", 0) in (401, 403, 404)
            if failures > 6 or missing:
                raise SlowDownload(f"archive.org is not sending {name} ({str(e)[:100]})")
            if max_minutes and time.time() - begun > max_minutes * 60:
                raise SlowDownload(f"{name}: too many interruptions")
            print(f"[fetch] interrupted at {have / 1e6:.0f} MB, continuing ({str(e)[:80]})")
            marks = []
            time.sleep(min(30, 5 * failures))
    part.replace(path)
    took = max(1.0, time.time() - begun)
    print(f"[fetch] downloaded {path.stat().st_size / 1e6:.0f} MB in {took / 60:.1f} min")


def _too_slow(marks, size, begun, max_minutes, grace):
    if not max_minutes or not size or marks[-1][0] - begun < grace or marks[-1][0] - marks[0][0] < min(30, grace):
        return
    speed = (marks[-1][1] - marks[0][1]) / (marks[-1][0] - marks[0][0])
    left = (size - marks[-1][1]) / max(speed, 1.0) / 60
    if left > max_minutes:
        raise SlowDownload(f"{speed / 1e6:.2f} MB/s, about {left:.0f} more minutes")
