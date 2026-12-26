---
name: debug-on-device
description: >-
  Bisects a failure that only happens on a device you can't run (an iPhone, an iPad, a TV, another person's
  browser) by putting a temporary page of side-by-side variants on the LAN, having the person open it, and reading
  each variant's result from a log. Use when a bug reproduces on someone's device but not in a simulator or
  desktop browser, or when you'd otherwise ask them to try one change at a time.
---

# Debugging on someone else's device

Each round trip to the person's device is expensive. Make every one answer as much as possible: one page, several
variants that differ by one thing each, results reported back to you automatically.

## The tool

`scripts/serve-variants.py` (in this skill's folder) is a small web server with no dependencies:

- serves the files in a folder, with Range requests (which media players need),
- `GET /log?<name>=<event>` prints the result to its output, so you read what happened without asking,
- writes its process id to `serve.pid`, so stopping it can't kill anything else.

`variants-template.html` is a starting page: each `<video>` or `<audio>` with a `data-k` name reports
`loadedmetadata`, `canplay`, `playing` and `error` (with `MediaError` code and message) to `/log`, and shows them
on the page too.

## Steps

1. **Make a folder** for the test (on the server the device can reach, e.g. the deploy host): copy the script
   and the template in, add the files under test, and write `index.html` from the template.
2. **Design the variants.** Always include a **control** that should work and the **failing case as it is**.
   Each other variant changes one thing. Good first splits:
   - the real file vs a synthetic one (for media: `ffmpeg -f lavfi -i testsrc=size=640x480:rate=30 -f lavfi
     -i sine -t 20 -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart clip.mp4`),
   - our page's markup vs bare markup (one attribute or child at a time),
   - served by this test server vs by the app (a signed URL, see `debug-playback`),
   then halve whatever differs.
3. **Start it**: `python3 serve-variants.py --dir . --port 8099 > serve.log 2>&1 &`. Check it with `curl` from
   the host before sending the link.
4. **Send one link** (`http://<host>:8099/`) and say what to do with each variant (tap play on each) and what to
   report (which ones play). Name the variants with letters so the answer is short.
5. **Read** `grep /log serve.log` and compare with what they report.
6. **Next round**: keep the control, drop what's settled, add the next split. Usually 3–5 rounds.
7. **Clean up** when done: `kill "$(cat serve.pid)"`, delete the folder and any copies of media. Say what you
   removed.

## Pitfalls

- Over SSH, never `pkill -f <pattern>` or `kill $(pgrep -f <pattern>)` when the pattern appears in your own
  command line: it matches the remote shell and kills your session. Use `serve.pid`.
- Truncating a log another process is writing leaves zero bytes behind; `grep -a`, or start a new log file.
- Browsers cache pages and scripts: ask for a reload, or add `?r=<n>` to the link.
- The page has no sign-in. Serve only test copies, on the LAN, and only while testing.
- A variant that "looks" different (a stuck spinner, pause bars) is a result too: ask what they see, not only
  whether it played.
