---
name: debug-playback
description: >-
  Finds why a video or audio won't play in Sanjuro on some client (a crossed-out play button, a spinner, error
  code 4, AirPlay or the Apple TV app failing) by reading the server's range log, identifying the real client,
  and bisecting file, page markup and server responses with tests on the device itself. Use for any playback
  failure, especially one that happens on one device or browser and not another.
---

# Debugging playback

Follow the `debug-with-evidence` rule. Playback has three suspects; find which one before touching any:
**the file**, **the page** (markup and scripts around `<video>`), **the server** (`/media/<id>` responses).
The client's own bugs show up as "none of the three", and are found by narrowing the trigger.

## 1. Read what the server saw

The deployed access log records each request's Range and the Content-Range sent (`range="…" sent="…"`,
`docker/entrypoint.sh`). On the host: `docker compose logs --since 30m sanjuro | grep -E '/media/|/watch/'`.
Ask the person to try once, right now, so the lines are fresh. Look for:

- **No `/media/` request at all**: the page never loaded the video (script, markup, autoplay policy).
- **4xx / a redirect to `/login`**: auth. Players that don't send the cookie use the signed `?k=` URL.
- **`sent` shorter than `range`**: Apple's players (Safari on iPhone and iPad in full screen, AirPlay, the Apple
  TV app's AVPlayer) reject that ("content range mismatch"). Only open ranges (`bytes=N-`) may be cut short.
- **It reads the start of the file (the index), then `bytes=0-1` again and stops**: the player rejected the file
  or the page *before decoding anything*. Not the network, and not the file's size.
- **Reads go on into the file, then stop**: decoding or buffering; look at the codecs (step 3).

## 2. Know the client

From the log's User-Agent:

- `FxiOS`, `CriOS`, `EdgiOS`: Firefox, Chrome, Edge on iOS. All use Safari's engine and Apple's media stack.
- iOS freezes `iPhone OS 18_7` in the UA. The real version is Safari's `Version/27.2`; for other iOS browsers,
  ask (Settings → General → About).
- iPhone vs iPad: iPadOS Safari often claims to be a Mac (`Macintosh`). Ask if unsure.
- `AppleCoreMedia`: AirPlay or a native player fetching the file itself.

Simulators lag the newest iOS and decode with the Mac's hardware: a pass there doesn't clear the device.

## 3. Check the file (quick, but don't stop here)

- `ffprobe -v error -show_entries stream=codec_name,profile,level,pix_fmt,width,height,codec_tag_string -of compact <file>`:
  iOS wants H.264 or HEVC tagged `hvc1` (not `hev1`), AAC/AC-3/E-AC-3 audio, MP4/MOV (not MKV, WebM on old iOS).
- `python3 scripts/mp4-atoms.py <file>`: where `moov` sits, odd `tref`/`chap` references, extra tracks.
- `swift scripts/avplayer-check.swift <file-or-url>` (macOS): Apple's AVPlayer on the Mac plays it, or prints
  the exact CoreMedia error. A pass is strong evidence the file is fine; a URL test also checks server ranges.

An oddity in the file is a lead, not a cause, until a device test isolates it.

## 4. Bisect on the device

Use `debug-on-device`. A good first page for playback:

- **A**: a synthetic clip, bare `<video>` (control).
- **B**: the real file, bare `<video>` (file vs everything else).
- **C**: the real file from Sanjuro itself, signed URL (server vs test server).
- **D**: the real file with the watch page's markup: its attributes, `poster`, `<track>`s (page vs file).

Then split whatever differs between the last one that plays and the first that fails. For a `<track>`: with
another `srclang`, without `default`, pointing at a missing file, added by script after `loadedmetadata`.

A signed URL for a test page, made inside the container (lasts an hour; replace VIDEO_ID and the session):

```sh
docker compose exec -T sanjuro sh -c 'cd /app && SANJURO_SECRET_KEY=$(cat /data/secret_key) python -' <<'EOF'
import sqlite3, time
from sanjuro import create_app, public_ids
from sanjuro.auth import media_keys
app = create_app()
with app.app_context():
    db = sqlite3.connect("file:/data/sanjuro.db?mode=ro", uri=True)
    session = db.execute("select token_hash from sessions order by last_seen_at desc limit 1").fetchone()[0]
    print(public_ids.encode("video", VIDEO_ID), media_keys._serializer().dumps([VIDEO_ID, int(time.time()) + 3600, session]))
EOF
```

## 5. Narrowed? Search, then decide

Search the exact trigger with versions ("iOS 27.2 video track srclang MEDIA_ERR_SRC_NOT_SUPPORTED"). If it's the
platform's bug, write it up in `docs/known-issues.md` and ask whether to work around it now or wait.

## Known causes

- iOS 27: an English `<track>` on a `<video>` as it loads fails it with error 4 (`docs/known-issues.md`).
- Apple's players reject a 206 shorter than the explicit range they asked for (`web/browse/media.py` cuts only
  open ranges).
- Media errors: 1 aborted, 2 network, 3 decode, 4 "source not supported" (also used for "the system player
  refused it", whatever the reason).
