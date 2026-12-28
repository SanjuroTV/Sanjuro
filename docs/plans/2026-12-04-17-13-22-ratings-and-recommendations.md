# Ratings, recommendations, and the watch page's actions

Since 2026-12-28 the code and tests of ratings and recommendations are in the `plugin-ratings` repository, as
`sanjuro_ratings`. The row under the title is the core's.

The watch page's actions were five equal pills after the description: My List beside editor tools, easy to miss
under a long description. People couldn't say what they liked, so nothing could be recommended. Now one row sits
under the title (rate, My List, Save to playlist, ⋯), each person rates what they watch, and Home has a For you
row and "Because you liked" rows, built overnight from ratings and what they finish. Mockups were kept outside the repo; direction A was chosen. Status: **built**.

## Decisions (maintainer, 2026-12-04)

- **Three ratings:** Not for me, Like, Love. Choosing the one you have clears it. Private to each person.
- **Rating an episode rates its series**, never the episode. A movie or another video is rated itself.
- **Not for me** lowers recommendations, and keeps that title out of the person's featured carousel on Movies and
  Series. It still shows in Browse, search, shelves and rows.
- **Finishing counts a little:** a finished movie or video, or a series with two or more finished episodes,
  counts as a weak like. Ratings outweigh it.
- **Where:** a For you row on Home, and up to two "Because you liked X" rows. Both are built-in rows editors can
  move or hide in Rows. The Apple TV app gets them through the API (it skips row kinds it doesn't draw).
- **The row (A):** under the title: the rating pill, My List, Save to playlist, then ⋯ on the right. ⋯ holds
  Remove from the playlist it was opened from, Start over (when resumed), and under "Library", Edit details and
  Use this frame. The year, genres, cast and description move into a box under the row.
- **On a phone (760 px and below):** the ratings are icons only and Save to playlist moves into ⋯, so the row
  (about 310 px) fits without scrolling from 360 px; ⋯ opens as a sheet from the bottom. Every target is 44 px.

## The model

- `video_ratings (user_id, video_id)` and `series_ratings (user_id, series_id)`: `value` (-1 not for me, 1 like,
  2 love), `updated_at`. Primary keys lead with the user; `ix_*_recent (user_id, updated_at, …)` lists someone's
  newest; an index on the video or series serves the delete cascade.
- `recommendations (user_id, row, rank)`: `video_id` or `series_id`. Row 0 is For you; rows 1 and 2 are
  "Because you liked", whose anchor is in `recommendation_rows (user_id, row)`: `anchor_video_id` or
  `anchor_series_id`.
- `recommendation_users (user_id)`: `stale` and `built_at`. Rating something or finishing a video marks the
  person stale; Home marks someone with no row stale the first time they open it.

## How recommendations are built (`library/recommend.py`)

In the nightly featured build (04:00, and `flask featured refresh`), after the pools: everyone stale, then anyone
whose list is over a week old, a person at a time.

1. **Signals:** their newest 200 video ratings and 200 series ratings, and their newest 200 finished videos.
   Weights: love 3, like 2, not for me −3; a finished movie or video 1; a series with two finished episodes 1.
2. **What each signal is:** a video's field values; a series' first three visible episodes' values.
3. **Taste:** each value adds the signal's weight × the field's weight (director 1.5, cast 1, genre 0.8, any
   other browsable field 0.5; since 2026-12-18 other fields aren't counted), divided by `log(2 + its video count)` so Comedy weighs less than a director.
4. **Candidates:** for the 4 best values of each field that another video shares, the newest 60 visible
   videos with each. An episode stands for its series (scored as its best episode).
5. **Score:** the sum of the taste of each candidate's values. Left out: anything rated, videos started or
   finished, other copies of those (the same metadata record), series with a resume point, and anything scoring 0
   or less.
6. **For you:** the best 30. **Because you liked X:** the newest two loved (then liked) titles; each row is the
   12 candidates best matching that title's own values, not already in For you's first 12, kept when it has 4.
7. Stored in one write transaction per person, which also marks them built.

A page shows a row's first 12, dropping what has since been finished, hidden or left unlisted.

## Elsewhere

- **Featured:** the carousel leaves out what this person said is Not for me.
- **API:** `POST /api/v1/rating` (`{"video"|"series", "value": "down"|"up"|"love"|null}`); the watch payload's
  `rating` and the series page's `series.rating`; Home's `for_you` and `because` sections. `docs/api.md`.
- **Backups:** Watch history carries each person's ratings (videos by fingerprint, series by title); a restore
  keeps the newer of two and marks the person stale.

## Tasks

- [x] Migration 0036: the five tables; For you and Because you liked rows on Home after My List.
- [x] `library/ratings.py`: set, read for a page, what an episode rates.
- [x] `library/recommend.py`: the build, the store, a page's rows; in the nightly featured build.
- [x] Featured leaves out Not for me.
- [x] Watch page: the row, the ⋯ menu and sheet, the box; `rating.js`. Series page: the rating pill.
- [x] Home: the two row kinds; Rows lists them.
- [x] `POST /rate` (web), `POST /api/v1/rating`, payloads, `docs/api.md`.
- [x] Backups: ratings in Watch history.
- [x] Tests: rating and clearing, an episode rating its series, the build on a small library, Home's rows and
  their statement counts, featured, the API, backups, query plans, the migration down and up.

## Reads

- A rating: the video by primary key (and an episode's series); the rating by primary key.
- The watch and series pages: this person's rating of the one title, by primary key.
- Home: `recommendation_users` by primary key; `recommendations` and `recommendation_rows` as one range each of
  `(user_id, …)`; the cards in the page's one bulk read.
- Featured: `video_ratings` / `series_ratings` by primary key `(user_id, …) IN` the pool.
- The build: stale people on `ix_recommendation_users_stale`, old ones on `ix_recommendation_users_built`; a
  person's ratings on `ix_*_recent`, finished videos on `ix_watch_progress_recent`; values on `video_values`'
  primary key; candidates as `LIMIT 40` ranges of `ix_video_values_newest` starting with `value_id = ? AND visible
  = 1`; exclusions by primary key. Each person's reads are bounded by the limits above, whatever the library's
  size.
- Backups: ratings are read a person at a time on their primary key, within the backup's whole copy approved on
  2026-11-20.

## Layout

Phones (390 px): the row is three icon-only ratings, My List and ⋯; ⋯ is a bottom sheet with 48 px rows. Tablets
(768–1194 px) and desktops: the full row, ratings with the chosen one labelled, Save to playlist, ⋯ as a menu
under its button. The box under it is full width up to 70ch. Hover only adds a title on the rating buttons;
nothing needs it.

## Changes while building

- `recommendation_users.stale_at`: a build clears "stale" only when nothing went stale after it started, so a
  rating made while someone's rows are being built still counts that night.
- Below 640 px the row's padding and gaps tighten, so it fits on one line at 360 px (checked in headless Chromium at
  360, 390, 834 and 1280 px, ⋯ open as a sheet at 390 px; no sideways overflow).
- Candidates come from the best 4 values of each field that another video shares, not the best 12 overall: a
  film whose cast nothing else shares took all 12, and nothing but that film came back. Now loving Goodfellas and
  liking Seven Samurai gives Taxi Driver and other Kurosawa films first (0.01 s a person).
- Use this frame keeps its "…" (it opens a picker): "Use this frame for the episode…", "…for the series…".
- Viewers get ⋯ too: Save to playlist on a phone, Remove from the playlist, Start over.

## Table scans and approvals

None. No request or job reads a whole table: the nightly build starts from the stale and old people
(index ranges), never every user. Backups copy the new rating tables as part of the whole copy approved on
2026-11-20 (`2026-11-20-19-00-00-backup-restore.md`), a person at a time on their primary key.
