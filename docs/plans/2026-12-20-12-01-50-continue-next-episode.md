# Continue watching offers the next episode

Finishing an episode takes it off **Continue watching**, and nothing takes its place: someone who watches an episode
to the end and goes back to Home finds the row empty, though the series has more to watch. This puts the next
episode there instead, as the series page's **Play** already does. Status: **built** and deployed; the series page's
**Play** offering the same episode as the row is built, not yet deployed.

## Today

- **Continue watching** (`lists.continue_watching`) is this profile's `watch_progress` rows with `completed = 0`,
  newest first, at most 20 (`pages/home.py`). A video leaves it when it's finished (92%, or its credits), or through
  **Remove from Continue watching**, which forgets its progress (`history_remove`).
- Every unfinished episode is its own card: two half-watched episodes of a series are two cards.
- The series page already knows what to offer: `resume.series_resume` reads the series' resume point (the episode
  watched last) and offers it at its place when unfinished, or the next visible episode from the start. Sets do the
  same with `set_resume`.

## Proposed behavior

- **One card per series, and per set.** It's the episode watched last when that's unfinished, at its place;
  otherwise the next visible episode (or the set's next entry, as the set's page plays it: a video, or a series
  entry's first episode), from the start, with **Next episode** (**Next in
  set** for a set) under it.
- **Order:** by when the series or set was last watched, among the movies and other videos still in progress.
  Watching an episode moves its series to the front.
- **The end of a series** (its last visible episode finished) takes the card away. When a new episode arrives
  later, the card comes back, at the place the series' last viewing puts it.
- **Nothing already seen is offered as next.** The next episode is the first after the finished one that they've
  finished fewer times than it. Someone who watches the last episode and then goes back to one they skipped isn't
  offered the last one again: the series has nothing left to continue. Someone watching a series again is offered
  each next episode as before, since those were finished once fewer. At most 50 episodes ahead are looked at.
- **Movies and videos outside a set** behave as today: unfinished ones are listed, finished ones leave.
- **Remove from Continue watching** on a card that's in progress does what it does today: it forgets that episode's
  progress (and the series' resume point, if it's there), so the series leaves the row until it's watched again.
  On a **Next episode** card there's no progress to forget, so it hides the series (or set) from the row instead,
  keeping its history, its resume point and its **✓ Watched** marks. Watching any of it again brings it back.
- **Watch history** doesn't change: a next episode appears there only once it's started.
- **Older unfinished episodes** of a series that has moved on (watched episode 3 halfway, then all of episode 4) no
  longer get a card of their own. They keep their progress bar on the series page and in **Watch history**.
- The card opens the episode in its series (`?in=series:…`), so **Up next** follows the series; an unfinished
  episode keeps the context it was watched in, as now.

Not part of this: a **Next episode** card for a movie in a collection that isn't a set.

## Design

### Where the cards come from

Three ranges, each read newest first, merged by `updated_at` (then id) in `library/continuing.py`, keeping 20:

1. **Videos in progress that aren't part of a series or set**: `lists.continue_watching`, `completed = 0` on
   `ix_watch_progress_recent`, as now. Its residual check on the video (already one primary-key seek per row, for
   `visible`) adds `set_id IS NULL AND NOT (kind = 'episode' AND series_id IS NOT NULL)`: exactly the videos
   `resume.touch` gives no resume point. 21 rows, as now.
2. **Series resume points** not hidden from the row, newest first, on a new index
   `ix_series_resume_points_recent (profile_id, dismissed, video_completed, updated_at, series_id)`, in two bounded
   ranges:
   - Those whose video is unfinished, 21 rows. Each is a card, so a series partway through is never pushed out by
     finished ones, however many there are.
   - Those whose video is finished, the newest 60 (`FINISHED`), each offering its next episode if there is one. A
     finished series has no card, so these are read apart: reading on until the row was full would read every point
     of someone who has finished most of what they watched, on every visit. A series finished before 60 others
     drops off the row; its page still offers the next episode.
3. **Set resume points**, the same: `ix_set_resume_points_recent (profile_id, dismissed, video_completed,
   updated_at, collection_id)`.

For the resume points that were read, in bulk, a fixed number of statements however many there are:

- Their videos by primary key (`load_videos`), checked as `series_resume` checks them: visible, still in that series
  or set.
- This profile's progress for those videos: `profile_id = ? AND video_id IN (...)` on the primary key.
- For those finished, the next one, in two statements: the candidates, a `UNION ALL` of a range per series or set,
  up to 50 visible episodes after the finished one on `ix_videos_series` (for a set, its entries on
  `ix_collection_items_position`, from its place on `ix_collection_items_video`: a visible video, or a listed
  series' first visible episode, one seek on `ix_videos_series`), each returned with its order keys; then their
  progress, `profile_id = ? AND video_id IN (...)` on the primary key. The first of each range finished fewer times
  than the finished one is picked in Python. Nothing is sorted in SQL: an `ORDER BY` over the ranges sorts them in a
  temp B-tree on SQLite 3.46 (the server's and CI's), though not on newer ones. The plan's `SCAN (subquery-n)` lines
  read those 50 rows, not a table.

The cards themselves are read once with the rest of Home's (`Cards`), as now.

**More**: the **See all in Watch history** tile shows when more than 20 candidates were found, or a range of unfinished
ones had a 21st row.

### Which points are finished

`series_resume_points` and `set_resume_points` gain `video_completed` (boolean, not null, default false): whether
the video the point is at was finished. It changes only where that video's progress does, so it's set in the same
places:

- Saving progress (`resume.touch`, with the progress row's `completed`), and restoring history (the same).
- Removing a video from **Watch history** drops the points at it (`resume.forget`), and clearing it drops them all.

It only picks the range a point is read in: its card still comes from its progress row, read with the others, so a
point in the wrong range would still give the right card.

Migration 0061 fills it from `watch_progress`.

### Hiding a series from the row

`series_resume_points` and `set_resume_points` gain `dismissed` (boolean, not null, default false).
`POST /continue/dismiss` (`video_id`, the next episode's, and `in`, the card's) sets it on that video's series' and
set's points, and on the point of the series or set the card is for (a set's next video can be the first episode of a
series the set holds, which isn't in the set itself): a primary key write each. A video that isn't there answers 404. `resume.touch`, which every progress save calls, clears it as it moves the point, so watching
anything in the series brings it back. A backup doesn't carry it: a restore builds the points again from history,
not hidden.

The JSON API gets the same as `POST /api/v1/continue/dismiss` (`{"video": id}`), and a card in the `continue`
section gains `"next"`: `"episode"`, `"set"` or `null`.

### The series and set pages offer the same

The series page's **Play** (`resume.series_resume`) offered the episode right after the one finished last, even one
already seen: after the finale and then a skipped episode, it offered the finale again while the row offered nothing.
It now picks the next episode as the row does (`continuing.next_videos`): the first after the one finished last that
they've finished fewer times than it. With nothing left it offers starting again from the first episode, as it does
after the last one. The API's `resume.state` is `next` or `again` to match.

A set's page (`resume.set_resume`) the same: it offered the set's next entry (`contexts.collection_follow`) even
if already seen, and now picks it as the set's card does.

The row looks at most 50 videos past the one finished last, so that its reads stay bounded however many series it
shows. A page shows one series or set, so it reads on (`to_the_end`), 50 at a time on the same indexes, until it
finds one not yet seen or the series or set ends: after finishing the 2nd to the 51st of 52 episodes and then the
1st, the page offers the 52nd where the row offers nothing. Each round is the same two statements, and the rounds
are bounded by the series' or set's length; most pages need one.

They replace the one statement that read the episode or entry after (`lists.episode_after`, no longer used).

### Sizes

The only visible change is the third line under a card (`.card-note`, as **Watch history** uses), which already
works at every width: a phone, a tablet either way and a desktop show it under the title, one line, ellipsized.

## Queries

| Read or write | Statement | Index |
|---|---|---|
| Videos in progress | `profile_id = ? AND completed = 0`, newest first, `LIMIT 21` | `ix_watch_progress_recent` |
| Series watched lately | `profile_id = ? AND dismissed = 0 AND video_completed = 0`, newest first, `LIMIT 21`; and `= 1`, `LIMIT 61` | `ix_series_resume_points_recent` |
| Sets watched lately | the same | `ix_set_resume_points_recent` |
| Their videos | `id IN (...)` | primary key |
| Their progress | `profile_id = ? AND video_id IN (...)` | primary key |
| Next episodes and videos | a `UNION ALL` of ranges, each at most 50 rows, then their progress | `ix_videos_series`; `ix_collection_items_video` then `ix_collection_items_position`; the progress by primary key |
| Hide | `UPDATE … WHERE profile_id = ? AND series_id = ?` (and the set's) | primary key |

## Table scans and approvals

None in a request.

- **Migration 0061 builds the two new indexes**, which reads each resume-point table once, at upgrade, as any new
  index does. It took 0.07 seconds on a copy of the main server's library. Approved by the maintainer (2026-12-20).
- **Migration 0061 fills `video_completed`**, which reads each resume-point table once, at upgrade, with a
  primary-key seek into `watch_progress` per point. With the indexes, the migration took 0.3 seconds on the same copy.
  Approved by the maintainer (2026-12-22).

## Tasks

- [x] Migration 0061 and the models: `dismissed`, `video_completed` (filled from progress) and the two indexes on
  both resume-point tables.
- [x] `resume.touch` clears `dismissed` and sets `video_completed`; `resume.dismiss`.
- [x] `library/continuing.py`: the three ranges, the bulk reads and the merge; `lists.continue_watching` leaves out
  episodes of a series and videos in a set; Home uses it.
- [x] The card's **Next episode** / **Next in set** line, and its ⋮'s **Remove from Continue watching** posting to
  `POST /continue/dismiss`.
- [x] `POST /api/v1/continue/dismiss`, and `next` on the API's cards; `docs/api.md`.
- [x] Tests (below), and the query plans in `test_library_data.py`'s list.
- [x] The series and set pages' **Play** offer the next episode or video as the row does (`resume.series_resume`
  and `resume.set_resume` use `continuing.next_videos`); `docs/api.md`.

## Tests

- Finishing an episode puts the next one on Home, with no progress bar and **Next episode** under it; finishing the
  series' last episode takes it away, even with an earlier one left partway and then finished, and adding an episode
  after it brings it back.
- Watching a finished series again offers each next episode, and nothing after its last.
- Two unfinished episodes of a series give one card, the one watched last.
- A series watched more recently comes before a movie in progress, and the other way round.
- **Remove from Continue watching** on a **Next episode** card hides it and keeps its progress; watching an episode
  brings it back. On an unfinished episode, it forgets that episode as before.
- A set works the same way, and a series entry after the finished video offers that series' first episode, as the
  set's page does.
- **Remove from Continue watching** on a set's **Next in set** card that's a series entry's episode keeps it off;
  a video that isn't there answers 404.
- A series partway through stays on the row behind any number of finished ones.
- A next episode drops off behind more than `FINISHED` finished series, and the series page still offers it.
- The row runs as many statements for one finished series as for many.
- The cap of 20 and the tile still hold with series in the mix.
- The series page's **Play** offers what the row does: nothing after the finale and then the episode before it; after
  the finale and then the second of four, the third on both, then nothing (the first was never watched). A set's
  page the same.
- A series' or set's page reads on past 50 to the next one not seen, where the row stops.
- The three new reads use their indexes; Home's statement count doesn't grow with its cards.
