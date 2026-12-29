# Skip intro and skip credits

Since 2026-12-26 its code and tests are in the `plugin-skips` repository, as `sanjuro_skips`.

An episode's opening titles and its end credits are found on the server. The player then offers **Skip intro**
while the titles play, and moves **Up next** to the start of the credits instead of the last five seconds. This
works on the web, on phones and in the Apple TV app. The times come from comparing the episodes of a season with
each other, in a background queue like the caption queue's. Library editors can correct them by hand. Status:
**built** for the web; not yet run on the server with the feature turned on. The Apple TV app is left for later
(maintainer, 2026-12-08); the API already carries what it needs. Mockups: the private canvas "Sanjuro skip intro and credits".

## Proof of concept (2026-12-07, on a low-power home server)

Four episodes each of three seasons: a 22-minute sitcom, an hour
drama with a cold open of varying length and one with a 20-second title card at a different place
in each episode. Results were checked against frames taken around each edge.

### How it finds the edges

- **Intro**: a Chromaprint fingerprint of the first 10 minutes of each episode's audio (or the first 30%), made by
  the container's own ffmpeg (`-f chromaprint -fp_format raw`, built with it). Each episode is compared with the
  others: the shift that lines up the most matching fingerprint items, then the longest run where they differ in
  at most 10 of 32 bits, bridging gaps under 3 s, at least 12 s long. An episode's intro is where **at least two
  of the other episodes agree** (starts within 5 s); the median of those.
- **Credits**, in order:
  1. The same comparison over the last 7 minutes, kept only when two or more episodes agree and the match runs to
     within 40 s of the end. This finds a theme that's the same every week.
  2. Otherwise **the dark ending**: black-frame detection on keyframes only (`-skip_frame nokey`, `blackdetect`
     on a 320 px picture), the dark stretch that runs to the end. It's tried strict (90% of the picture dark,
     gaps under 6 s merged) and loose (75%, gaps under 15 s). Of the two, the one whose length is closest to
     the season's usual (the median of the strict lengths over 20 s) wins.

### Results

| | Intro | Credits |
|---|---|---|
| Sitcom, 22 min | 4 of 4, 0:00–0:30 (1:35–2:05 after a cold open). Ends up to 3 s early | 4 of 4 from the audio, ~21:17 |
| Drama, 45–57 min | 4 of 4, 0:00–1:37, and 3:15–4:48 after a cold open | 4 of 4 from the dark ending, 52–62 s long; the audio match is wrong (end songs differ) and was rejected |
| Drama with a short title card | 4 of 4 by the vote; 1 of 3 pairs per episode was a false match on a scene | 4 of 4 from the dark ending |

- The audio edges can be off by 2–4 s where the music starts before or ends after the picture changes. In the
  sitcom, Skip intro landed on the last seconds of the titles, and Skip credits would cut 2 s off the closing
  scene. Snapping to the nearest cut didn't work: these shows dissolve, and ffmpeg's scene detection found no
  cut at all. What's built instead **compares the pictures of the two episodes that agreed best** around each
  edge (below). Checked against frames on the three seasons: the intro's end moves up to 2 s later, the credits'
  start lands where the closing sequence or the credits begin. One sitcom intro still ends about 2 s early.
- An audio match at the end only 15–20 s long is the production logos after the credits, the same in every
  episode; it's not taken for the credits (at least 25 s), and the dark ending decides.
- The strict dark test misses credits in large bright type; the loose one runs into dark scenes before the
  credits. Choosing by the season's usual length picked right in every case.

### Time on the server (4 low-power cores, `nice 19`)

| Step | 22 min episode | ~50 min episode |
|---|---|---|
| Fingerprint, first 10 min | 3–6 s | 3–8 s |
| Fingerprint, last 7 min | 3–5 s | 2–6 s |
| Dark ending, keyframes only | 4–8 s | 2–13 s |
| Comparing a season (pure arithmetic) | under 0.3 s | |
| **An episode** | **10–20 s** | **10–25 s** |

Decoding every frame instead of keyframes took 52 s for 4 minutes of 1080p, so keyframes only it is. For 2,000
episodes that's **6–14 hours for all of them once**, then seconds for each new one.

## Decisions (maintainer, 2026-12-07)

- **The backfill walk is approved**, as a background walk over the library in batches that queues what it finds
  (see Table scans and approvals).
- **Skip intros automatically** is offered: a profile setting, off by default.
- **Credits**: Up next opens at the credits' start with a 10-second countdown, and Cancel becomes **Watch
  credits**. A video counts as watched from its credits' start.
- **With captions**: both run at the same time. They share the captions' nightly window and its "while nobody's
  watching" option.
- **Movies are left out** for now.
- **Library**: its own sidebar item, **Intros & credits**.

## Design

### Detection (`sanjuro/skips/`)

- **A season is the unit of work.** Episodes are compared within their season. A season with fewer than 3
  episodes borrows the next or previous season's, so a vote is still possible; a series of one episode gets no
  intro (its credits can still come from the dark ending).
- **Fingerprints are kept** in `$DATA_DIR/skips/<fingerprint>.fp` (the file's fingerprint, as subtitles are):
  the intro and credits windows, about 32 KB an episode, 70 MB for the library. A new episode is compared with
  the season's kept fingerprints without reading their files again. Not in backups; they can be made again.
- **The matching is plain Python** (`int.bit_count()` on 32-bit items), so the server needs no NumPy. ffmpeg runs
  through `probe.run_tool` at `nice 19`.
- **Moving edges by the picture**: tiny grey pictures (32×18, 5 a second) from 3 s before to 6 s after each audio
  edge, in this episode and in the one whose match was longest, lined up by that match. The intro ends where
  they stop agreeing; the credits start where they agree for a second in a row. Near-black pictures agree with
  nothing (dark frames from any two episodes look alike). About 5 s per episode. A run's ends are also trimmed to
  where matches are dense, so a chance match just outside doesn't stretch it.
- **Checks before keeping a result**: an intro of 10 s to 3 min that starts in the first 30%; credits of 10 s to
  5 min in the last 7 minutes. Otherwise nothing is kept for that edge.
- **`flask skips check SERIES [--season N]`** runs a season in the foreground and prints the edges, for tuning
  and under `bin/dev`. Without ffmpeg's Chromaprint (Homebrew's ffmpeg may lack it), the feature says it isn't
  available, as captions do without faster-whisper.

### Data

New table `skip_marks`, one row per file that's been checked, by fingerprint, so a replaced file is checked again
and the marks don't follow it:

| Column | |
|---|---|
| `fingerprint` | primary key |
| `intro_start_s`, `intro_end_s` | REAL, NULL when none |
| `credits_start_s` | REAL, NULL when none (the credits run to the end) |
| `intro_source`, `credits_source` | `audio`, `dark`, `hand` or NULL |
| `intro_votes` | how many of the other episodes agreed |
| `checked_at`, `algorithm` | when, and which version of the detection: a new version can queue everything again |
| `edited_by`, `edited_at` | who set a mark by hand |

- **Set by hand wins**: detection never overwrites a `hand` mark. "No intro" set by hand is NULL with source
  `hand`.
- The **series** gains `skips` (NULL: as the library says, or `off`), for shows where looking is pointless (game
  shows, documentaries without titles).

### The queue

Like captions' (`caption_jobs`), with fewer reasons. New table `skip_jobs`, one row per season:

| Column | |
|---|---|
| `series_id`, `season_no` | primary key |
| `state` | `queued`, `running`, `finished` |
| `rank` | lower runs sooner: band × 10¹⁰ + seconds when queued |
| `reason` | `moved`, `watching`, `my_list`, `new`, `library` |
| `queued_at`, `finished_at`, `outcome` | `outcome`: `done`, `failed: …` |
| `episodes`, `found_intro`, `found_credits` | for Recently finished: "Intro in 7 of 8 · Credits in 8 of 8" |

Indexes: `(state, rank, series_id, season_no)` for the queue, `(state, finished_at, series_id, season_no)` for
Recently finished. Totals live in one `skip_status` row, as `caption_status` does.

| Band | What puts a season here |
|---|---|
| 0 | **Moved to front** (Library), or Find again on a video or series |
| 1 | **Someone's watching it**: the first progress save of an episode in a season that isn't done |
| 2 | **My List**: a series or episode added |
| 3 | **New**: a scan added episodes to the season, or replaced an episode's file |
| 4 | **Everything else**: the backfill (below) |

### The worker

- A `Service` (`background.py`) like the caption worker: runs when the feature is on, the queue isn't paused, no
  restore is running, and it's inside the nightly window or (if allowed) nobody's watching. Same "someone's
  watching" signal (`captions/activity.py`). It stops between episodes (each under 30 s) when someone presses play.
- **One season at a time**: fingerprint the episodes that have none, compare, snap, write `skip_marks` for each
  episode (keeping `hand` ones), finish the row.
- **With captions**: both run side by side, each at `nice 19`. The window and "while nobody's watching" are the
  captions' settings (`captions/config.py`), read by both; Intros & credits' Settings tab shows them and links to
  Captions' to change them.

### The player (web)

Mockups "Skip intro", "Credits: Up next", "Skipped automatically", "Phone".

- **Skip intro**: a white pill at the bottom right, over the picture, from the intro's start until 1 s before its
  end. It stays up for the whole intro even when the controls fade, in the same place
  (as Up next does), so a click that brings the controls back still lands on it. Pressing it seeks to the intro's end and plays.
  Key **S** (added to the shortcuts list). 44 px tall on touch.
- **Credits**: with something next and the credits known, Up next opens at the credits' start, with a 10-second
  countdown when Autoplay next is on. Its Cancel becomes **Watch credits**. Without credit marks, as today (the
  last 5 s). With nothing next, nothing changes.
- **The scrubber** shows the intro and the credits as lighter stretches of the track.
- **Skip intros automatically**: a switch in the player's settings menu under Autoplay next, the profile's (on
  the server, like Autoplay next), off by default. When on, the intro is skipped as it starts and a pill says
  "Skipped intro" with **Watch it**, for 5 s.
- **Watched**: a video counts as finished at its credits' start, or at 92% as today, whichever comes first
  (`COMPLETED_AT` in `pages/writes.py`).

### Apple TV

Left for later (maintainer, 2026-12-08). What it would do (mockup "Apple TV"):

- `AVPlayerViewController.contextualActions` shows **Skip Intro** during the intro (Apple's own button at the
  bottom right, the one the remote's select presses), and **Next Episode** from the credits' start.
- Up next's line and countdown start at the credits, as on the web; Skip intros automatically is followed too.

### API

- `GET /videos/<id>` gains `"skips": {"intro": {"start", "end"} or null, "credits": {"start"} or null}`; the
  account gains `skip_intros` (read and set like `autoplay_next`). `docs/api.md` documents both.

### Library

Mockups "Intros & credits queue", "Video: intro and credits", "Series: intros and credits".

- **Library → Intros & credits** (sidebar, under Captions; who: `scan`): the queue page, laid out like
  Captions': what it's doing now, Pause/Resume, the seasons up next with their reason and Move to front, and
  Recently finished with what was found. A **Settings** tab (admins): on or off (off until turned on); the
  shared window and "while nobody's watching", with a link to change them in Captions.
- **A video's edit page** gets an "Intro and credits" panel: intro start and end, credits start (m:ss), each
  saying where it came from ("found: 3 of 3 episodes agree", "dark ending", "set by hand"), with a link to watch
  from that point. **Save** marks them as set by hand. **Find again** drops the automatic ones and moves the
  season to the front. **No intro** / **No credits** set "none" by hand.
- **A series' edit page** gets an "Intros and credits" section: the switch to look in this series or not, and one
  table per season (episode, intro, credits, source), with Find again per season. Tablet and up, like the rest
  of that page.

### Backups

`skip_marks` go in the backup with the metadata (by fingerprint); a restore fills in what's missing, and a hand
mark in the backup replaces an automatic one here. The series' `skips` setting goes with the series. Queue rows
and fingerprints aren't backed up.

## Sizes

- **Phones** (390–430 px): the Skip intro pill and the Up next card sit above the controls, at least 44 px tall;
  the card drops its picture below 760 px, as today. Nothing needs hover. Mockup "Phone".
- **Tablets and desktops**: as drawn in the player mockups. In theater view and full screen the pill keeps its
  place at the bottom right.
- **Library pages**: the queue page and the video panel follow the full layout rule (a quick job on a phone
  too); the series table is tablet and up, like the series edit page it sits on.

## Reads

- **Watch page and API**: one primary-key read of `skip_marks` by the file's fingerprint (the file row is already
  read). The profile's switch comes with the profile.
- **Progress save**: the completion rule needs `credits_start_s`: one primary-key read, joined through the file.
- **Queue page**: `ix_skip_jobs_queue` range, 50 a page, keyset; Recently finished, a range of 20; series titles
  by primary key `IN`.
- **Series edit page**: the season's episodes are already read (`ix_videos_series`); their marks by fingerprint
  `IN (...)`, one statement.
- **Worker**: the season's episodes, a range on `ix_videos_series` (`series_id`, `visible`, `season_no`); their
  files and marks by primary key `IN`.
- **Signals**: a first progress save, an add to My List, and a scan's new or replaced episode each upsert one
  `skip_jobs` row by primary key.

## Table scans and approvals

- **Approved (maintainer, 2026-12-07): the backfill**, as a background walk that queues what it finds. Turning
  the feature on, or a new `algorithm`, finds every season once: a walk over `series` by id in keyset batches of
  200, each series' seasons a range on `ix_videos_series`, queued in band 4. A background run, read transaction
  ended after each batch; no request reads the library. After that, signals keep the queue current and nothing
  walks the library again. Recorded in the query-plan tests' allow-list with this reason.

## Tasks

- [x] `sanjuro/skips/detect.py`: fingerprints, comparison, votes, dark ending, the season length check, edges moved
  by the picture; `flask skips check`. Checked on the proof's seasons on the server.
- [x] Models and migration 0041: `skip_marks`, `skip_jobs`, `skip_status`, `series.skips`, `profiles.skip_intros`.
- [x] Queue and worker: signals (first progress save, My List and collections, a scan's new or changed episodes),
  the service, pause/resume, the captions' window; `flask skips run-once`.
- [x] Backfill: the batched walk, started when the worker first runs with the feature on, or the algorithm changes.
- [x] Player: Skip intro, S key, scrubber stretches, Up next at the credits, Watch credits, the Skip intros switch
  and its pill; the completion rule. `?t=` on the watch page, for Library's "Watch from".
- [x] API: `skips`, `skip_intros`, `PUT /me/skip-intros`; `docs/api.md`.
- [ ] Apple TV: contextual actions, Up next at the credits, the automatic switch. Later.
- [x] Library: Intros & credits queue and settings, the video's card, the series' section, the sidebar item.
- [x] Backups: marks (by fingerprint; hand-set ones replace found ones), the series' switch, the setting.
- [x] Tests (`tests/test_skips.py`, one in `test_backup.py`): comparison and votes on synthetic fingerprints, logos
  aren't credits, set-by-hand kept, the queue's bands, signals, the backfill, the worker's writes and kept
  fingerprints, the watch page and API, the completion rule, Library pages and permissions, query plans. A real
  file's fingerprints when ffmpeg has Chromaprint (skipped without).
