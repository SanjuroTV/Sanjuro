# Watched badge on series, and counting finished watches

A finished episode has a **✓ Watched** mark on its card; a series never does, even when every episode is finished.
This gives a series' card the same mark once the person has finished every episode of it in the library, keeps both
marks while something is watched again, and counts how many times each video has been finished. Status: **built**,
not yet deployed.

## Today

- An episode counts as watched when its progress is saved at 92%, or at its credits if they come first
  (`web/pages/writes.py`: `finished_at`, `save_progress`). That's stored as `watch_progress.completed`, and a card
  only reads it.
- A series has nothing like it. `series_resume_points` holds, per profile and series, only the episode watched
  last. **Watch again** on the series page means the *last* episode is finished, not all of them.
- `series.last_watched_at` is when anyone last started or finished an episode, for ordering background work.

## Proposed behavior

- A series is watched, for one profile, when it has at least one visible episode and that profile has finished
  every visible one. Hidden and missing episodes don't count.
- "Other" episodes (season 0) count like any others. Season 0 is also where an episode without a season number
  goes, so leaving it out could call a series watched with ordinary episodes left.
- A new episode takes the mark away until it's watched.
- **Watching again keeps the marks.** Today, playing a finished video again takes its mark away until it's finished
  again. Instead it keeps **✓ Watched** and shows its progress bar too, and its series keeps its mark. Removing it from
  **Watch history** takes the mark away. Five similar applications were checked: two, whose source is public, keep
  the mark during a rewatch; for the other three it couldn't be established.
- **Each finished watch is counted**, per profile and video (episodes, movies and other videos). Watched means a
  count of at least one.
- While **Watch history** is paused nothing is saved, so nothing changes.
- The mark shows wherever a series' card does: the rows on **Series** and **Home**, **All series**, **My List**,
  collections and search. A started series shows nothing new.

Not part of this: sets, a "Hide watched" filter, marking a series watched by hand, a count ("12 of 20 watched"), and
the series page's **Play**. The last must not use the new count: someone rewatching a series would be offered its
first episode after each one they finish, instead of the next.

## Design

### The count

`watch_progress.completed` does two jobs: "has finished this" and "isn't partway through it". **Resume**, **Continue
watching** and **Watch history**'s tabs need the second, so `completed` stays as it is, and `watch_progress` gains:

- `times_finished` (integer, not null, default 0): how many times this profile has finished the video. The marks read
  this in place of `completed`.
- `last_finished_at` (UTC, or null): when it last counted.

`save_progress` adds one when a save turns `completed` from false to true, the moment it already detects. That alone
would count twice for someone who reaches the credits, skips back and reaches them again. So a finish counts only
when there's none before it, or the last counted one was at least half the video's running time ago. Skipping to the
end counts, as it makes a video watched today.

- Existing history starts at 1 for what's finished now, and 0 otherwise: earlier watches were never recorded. A video
  being watched again at the time of the upgrade has no mark until it's finished.
- Removing a video from **Watch history** deletes its row, and its count with it. Nothing counts while history is
  paused.
- A backup's progress entries gain both fields; one without them restores as 1 if completed, else 0. Where two of a
  backup's files are one here, the higher count is kept, whichever entry is newer.

### The series' count

`series_resume_points` gains `times_finished` (integer, not null, default 0): the lowest `times_finished` among the
series' visible episodes, so how many times this profile has seen the whole series (maintainer, 2026-12-20). An
episode without a progress row counts as 0. The series is watched when it's above 0, so there's no separate flag.

It describes the series as it is now: a new episode takes it to 0, and watching that episode once brings it to 1,
even if the others have been seen three times.

It's worked out when something changes, as an episode's state is, and only read by pages. `started_series`
(`web/pages/cards.py`) already reads this row for every series card on a page, so the badge adds a column to that
statement and no statement of its own.

Considered instead: working it out on each page load, with one `NOT EXISTS` per series on the page. On a copy of a
real library it was fast (some 2,000 episodes, all finished: about 0.5 ms; a made-up library of 1,000 series, one page of
the 48 longest, 14,911 episodes: about 6 ms; both on a development machine, in memory). It needs no upkeep, but its
cost grows with what's been watched, and a later "Hide watched" would have to do it for every series someone has
started. A stored value makes that filter possible with an
index. It's always worked out from the episodes, never added to or subtracted from, so it can't drift by one.

### Keeping it right

One function, `refresh(db, series_id, profile_id=None)` in `library/finished.py`, sets it from its
sources, for one profile or for everyone with a row for the series. It reads the visible episodes' counts from the
newest back, and stops at the first 0. Nothing else writes the column.

| What happens | Where | Refresh |
|---|---|---|
| An episode's finish is counted, or the series' row is new | `save_progress`, after `resume.touch` | That profile, that series. Not if the episode's count was already above the series': the lowest can't have changed. Other saves don't |
| An episode is removed from **Watch history** | `resume.forget` | That profile, that series |
| **Watch history** is cleared | `resume.forget_all` | None: the rows are deleted |
| An episode is added, hidden, shown, deleted, or moved to another series | `meta.create_video`, `set_visible`, `delete_video`, `_set_series` | Everyone with a row for that series (both series, for a move) |
| Watch history is restored from a backup | `restore_watch_history` | Each series touched, once per person, after all their progress is in |
| `flask library recount` | `meta.recount` | Every row |

- Those four functions in `meta` are the ones that change `series.visible_episodes`. The refresh can't go inside
  `_add_series_episodes`, which they share: a move and a delete call it before the episode's own row has changed. It
  goes after each one's flush.
- `flask library check` gets an invariant for it, so a missed writer shows up there and `recount` fixes it.
- A backup doesn't carry it; restoring works it out again.

### What it won't do

A row exists only for a series the profile has watched something in *as that series*. If finished episodes are moved
into a series the profile has no row for, or the episode removed from history was a hidden one the row pointed at,
the series has no mark until the profile watches something in it again. **Resume** already works this way
(`2026-12-02-23-32-23-resume-points.md`).

### Cards and the API

- A series card gains `times_finished` beside `started`. It's 0 where progress isn't read (a collection
  editor's tiles).
- `_cards.html`: `series_image` draws the existing `.seen-mark` inside the picture, on posters, drawn posters and
  stills. No new styles for option A.
- A video card's `progress` gains `times_finished`. `progress_marks` draws the mark when it's above 0 and the bar when
  the video is partway through, so both can show; today it's one or the other.
- `docs/api.md`: `times_finished` on the series card and in a video's `progress`. Both are additions, and `completed`
  keeps its meaning, so existing clients keep working.

## Mockups

Kept outside the repo: **All series** in light and dark, **My List** with series and episodes together, and a phone.

- **A, the episodes' own mark ("✓ Watched")**: chosen (maintainer, 2026-12-20). One mark means one thing everywhere, and it reads without
  having to be learned.
- **B, a tick in a circle**: quieter when most of a page is watched, but easily taken for **My List**'s tick in the
  opposite corner, and it would differ from episodes unless theirs changed too.

## Layout

The mark is at the picture's top left; the **My List** button is at its top right.

- **Phones (390–430 px):** a poster card is 150 px wide; the mark takes about 76 px and the button 30, so they don't
  meet. The button always shows on touch screens, so this is the tightest case.
- **Tablets, portrait and landscape, and desktops:** the same cards, in more columns.
- The mark isn't a control, so it needs no touch target or hover.

## Reads and writes

Confirmed with `EXPLAIN QUERY PLAN`, and in the query-plan tests:

- **Cards:** `profile_id = ? AND series_id IN (...)` on `series_resume_points`' primary key. Unchanged but for the
  column.
- **Refresh, one profile:** the row by primary key; the series' visible episodes on `ix_videos_series (series_id,
  visible, season_no, episode_no, id)`, read backwards; each one's progress on `watch_progress`' primary key.
- **Refresh, everyone:** the series' rows on `ix_series_resume_points_series`, then the same for each. Bounded by one
  series' episodes times the profiles that have started it.
- An edit or a scan that changes many episodes refreshes once per episode. On a copy of a real library, the longest
  series (over 300 episodes, all finished) takes 0.2 ms for one profile and 0.9 ms for five, so under half a second even if
  every episode of it changes at once. The migration took 54 ms there. Both on a development machine.

## Table scans and approvals

All approved by the maintainer (2026-12-20). No page or request scans.

- **The migration reads every finished row of `watch_progress`**, once, at upgrade, to start its count at 1: a range per
  profile on `ix_watch_progress_recent (profile_id, completed, …)`. Without it, every existing **✓ Watched**
  mark would disappear. Approved.
- **The migration reads every row of `series_resume_points`**, once, at upgrade, in one statement. Without it, series people have already finished would have no mark until they watched one again.
  Approved.
- **`flask library recount` and `flask library check` read every row of `series_resume_points`.** Both already read
  whole tables, by hand only; this adds one, and `check`'s approval names its tables. Approved.

## Decided (maintainer, 2026-12-20)

- Mark A, kept while something is watched again.
- The reads above.
- The counts decide whether the mark shows, and nothing else for now: no page shows a number. The API carries them.

## Tasks

- [x] Models and migration 0059 (or the next free number): the three columns, filled, the counts first.
- [x] `save_progress`: the count and its rule for a second finish. Backup and restore: the two fields.
- [x] Marks read `times_finished`; mark and bar together.
- [x] `finished.refresh`, and its callers: `save_progress`, `forget`, the four in `meta`, restore, `recount`.
- [x] `flask library check`: the invariant.
- [x] Cards: `times_finished` on the series card, the mark in `series_image`; `docs/api.md`.
- [x] Tests: each row of the table above, with a second profile that mustn't change; an unfinished episode left in
  season 0; a series with no visible episodes; episodes seen 3, 1 and 2 times make 1, then 2; a new episode; watching again keeps both marks; skipping back over the credits counts once, a real
  second watch twice; a backup with and without the fields; history paused; the migration's fill; query
  plans; pages' statement counts unchanged.
- [x] Look at it at phone, tablet and desktop widths, light and dark, posters on and off.
- [x] Time the refresh on a long finished series, and the migration on a copy of a real library.
- [ ] `bin/dev lint` and the whole suite again before pushing.
