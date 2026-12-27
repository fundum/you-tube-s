# Recap Shorts

Public-domain film from the Internet Archive in, vertical recap Short out:
hook (real dialogue) → narrated fast-cut recap → cliffhanger, with centre captions and 9:16 framing.

## Steps
1. **fetch** – downloads the film, refuses items whose licence blocks derivatives, asks you to confirm unlicensed ones
2. **transcribe** – faster-whisper dialogue + word timings
3. **plan** – Claude picks the hook, writes the narration, chooses clips, writes title/description
   (`plans/<id>.json`; without `ANTHROPIC_API_KEY` it saves a prompt you can paste into Claude)
4. **tts** – edge-tts narrator with word timings (`espeak` offline fallback)
5. **framing** – face-aware 9:16 crop for HD films, blurred-background fill for low-res ones
6. **assemble** – per-segment render, ducked film audio, highlighted captions, optional music, -14 LUFS
7. **upload** – YouTube Data API, private by default; resumable with retries, custom thumbnail,
   at most `upload.daily_limit` per day (logged in `uploads.json`, `--force` overrides)

## YouTube setup (once)
1. Google Cloud Console → enable **YouTube Data API v3** → OAuth client ID, type **Desktop app** →
   download it as `client_secret.json` into this folder.
2. `python -m pipeline.upload auth` → sign in with the channel's Google account.
   It saves `token.json` (used by local runs) and prints its content. Allow every permission it asks for:
   without "manage your YouTube account" (`youtube.force-ssl`) videos upload but comments can't be posted.
3. For CI, store that printed JSON as the secret/variable `YOUTUBE_TOKEN_JSON`.
4. Set `upload.enabled: true` (and `privacy` when you are ready) in `config.yaml`.

## Use
```
pip install -r requirements.txt          # plus ffmpeg
python run.py search "his girl friday"
python run.py make <identifier> --rights-checked
python run.py next --upload              # next film in films.txt
python run.py local my_footage.mp4 --title "My Film"
```
Settings are in `config.yaml`. Each format names its own music tracks; tracks in `music/` are used when those are missing.

## Fully automatic on GitHub Actions
`.github/workflows/recap.yml` runs twice a day (and on demand from the Actions tab):
`python run.py auto --upload` takes the next film in `films.txt`, or, when that is empty, the most popular
public-domain-licensed talkie (1930–1965, feature length) on the Internet Archive not made yet. Gemini writes
the plan, the Short is rendered and uploaded, and `done.txt`, `uploads.json` and `plans/` are committed back.
The next films are downloaded ahead of time (`python run.py prefetch`), and a film that archive.org sends too slowly is
put off while another is tried (`download:` in `config.yaml`).
Films that turn out unusable (silent, too short, no MP4) are marked `skipped` and the next one is tried.

Repository secrets (Settings → Secrets and variables → Actions):
| Secret | |
|---|---|
| `GEMINI_API_KEY_1` | required — https://aistudio.google.com/api-keys |
| `GEMINI_API_KEY_2` | optional — second key, alternates daily and acts as backup |
| `YOUTUBE_TOKEN_JSON` | required — whole content of `token.json` from `python -m pipeline.upload auth` |

The same `YOUTUBE_TOKEN_JSON` used by other upload workflows on the channel works here, but a token made for
uploads only can't post comments; make a new one with the `auth` command above and update it in both repositories.

## Every video gets its own format
The film's story decides how its video is told (`pipeline/formats.py`; look and sound under `formats:` in `config.yaml`).
Recaps: story, mistakes, case_file, survival, confession, dilemma, villain, banter.
Scene edits: pov, quote, question, face_off, slow_burn.
Each has its own structure, opening, ending, voice, pace, music, captions, colour and title. The formats of the last
`formats.no_repeat` uploads of the same kind are off the menu. The format is saved with each upload in `uploads.json`.

## Thumbnails
Gemini picks the words, one of four styles (curiosity, face, editorial, magazine), the best film frame and what to
circle; `pipeline/thumbs.py` draws it. When no frame scores `thumbnail.min_score`, the film's poster is used instead,
but only a public-domain or CC0 one from Wikimedia Commons (`pipeline/poster.py`). If Gemini can't be reached,
sharpness and face detection choose the frame.

## Full-recap comments on Shorts
A film's Shorts go up the day before its full recap (made in `fundum/youtube_videos`). After each
`python run.py long --upload`, every Short whose film now has a full recap gets a comment with that recap's name
and link. Posted comments are logged in `comments.json` next to the long-video records, so none is repeated.
`python run.py comments --dry-run` shows what would be posted.
To block a film, add a line `identifier<TAB>skipped<TAB>reason` to `done.txt`.

## Notes
Automatic runs only choose films that are also on Wikipedia's sourced list of US public-domain films
(`pipeline/pdlist.py`). Films you add to `films.txt` yourself are not checked against it.
Prefer talkies (silent films have no dialogue to hook with). Check copyright yourself — not
everything on archive.org is public domain. Review each Short before making it public.
