# Metadata lookups

Since 2026-12-28 the code and tests of lookups are in the `plugin-lookups` repository, as `sanjuro_lookups`. The genres, their
list and their mappings are the core's.

Fill in what a video is (year, description, genres, director, cast, a series' poster) from online metadata
providers, OMDb first, through one framework that any provider plugs into. Lookups run by hand from a video's
metadata page and, unless turned off, in a background queue that works through videos missing metadata, pacing
itself to each provider's limits and backing off when a provider says it's had enough. Genres become a closed
list that admins keep, with mappings admins edit, so providers' and people's spellings all land on the same
names.

Status: **built** (2026-12-01), and tried against the real OMDb and TVmaze on a copy of the dev library (movies
matched in one or two requests; a series matched on TVmaze with its poster, its episodes filled from one request). Mockups: the private
canvas "Sanjuro metadata lookups".

## Decisions (maintainer, 2026-11-30)

1. **Providers are plugins behind one interface** (`sanjuro/lookups/providers/`). **OMDb and TVmaze** are
   the first two. TVmaze needs no key, and one request returns a whole series with every episode, where OMDb
   takes one request per episode. (The genres already in the dev library, `Science-Fiction`, `Espionage`,
   `Children`, `Nature`, `Supernatural`, are TVmaze's.)
2. **Lookups only fill what's empty, by themselves.** Anything that would change a value someone typed is
   offered side by side, field by field, and only applied when someone ticks it. A lookup never changes a title,
   kind, series, season or episode number by itself.
3. **Genres are a closed list, and the list and its mappings are configurable** by admins in Administration →
   Genres. Every genre written (typed, fetched, restored, set by an import rule) goes through the
   mappings: a genre on the list is kept, a mapped term becomes its genre(s) or is left out, and a term nobody
   has mapped yet waits in **Unmapped**, with the titles it came from, until an admin maps it.
4. **Kept as genres:** Supernatural, the TV ones (Reality, Talk Show, Game Show, News), and TVmaze's Food,
   Travel and DIY.
5. **Dropped:** values that aren't genres (Season 6, Flashback, Film based on a novel, Magic realist, Prison):
   mapped to "leave out".
6. **Lookups fill cast** (OMDb's four names, TVmaze's first eight) **and series posters**.
7. **Background lookups are on from the start**, and an admin can turn them off (changed 2026-12-31; they were
   off until an admin turned them on). The library's videos that have no match yet are queued once,
   and again when lookups are turned back on or an admin asks for it.
8. **Only series, movies and episodes are looked up.** Other videos (`kind = 'video'`: home videos, clips,
   anything else) are looked up only when **Look up other videos** is switched on in Administration → Metadata.
   It's off by default; while it's off they're never queued, and their Look up is unavailable too
   (maintainer, 2026-12-01). When it's on they're looked up as movies, after every movie and episode in the
   queue's order.
9. **The API key lives in the database, not in backups.** `SANJURO_OMDB_KEY` in `.env` overrides it.
10. **Approved:** the backfill walk over `works`, and the migration's genre merge (see "Table scans and
    approvals").

## Providers

A provider is a module with:

```python
class Provider:
    key = "omdb"            # stored in rows; never changes
    label = "OMDb"
    needs_key = True
    kinds = {"movie", "series", "episode"}
    pace = Pace(min_interval_s=1.0, daily_budget=900)   # defaults; the admin can lower the budget

    def search(self, client, query: Query) -> list[Candidate]: ...
    def record(self, client, ref: str) -> Record: ...          # one title by the provider's id
    def episodes(self, client, series_ref: str, season: int | None) -> list[EpisodeRef]: ...
```

- `client` is the framework's HTTP client for that provider (below): providers never open connections, sleep
  or count requests themselves. Each method says what it costs in requests, so the queue can plan.
- `Query`: title, year, kind, and for an episode the series' ref with season and episode numbers.
- `Candidate`: ref, title, year, kind, poster URL, and the ids it knows on other providers (TVmaze knows a
  show's IMDb id, so a series matched on one is matched on both without a search).
- `Record`: the normalised result: title, year, description, genres (the provider's words, mapped later),
  director, cast, runtime, spoken language (ISO 639-1), poster URL, and external ids. Every field optional.

### OMDb

- `?t=&y=&type=` (exact title), `?s=&y=&type=` (search, 10 a page), `?i=tt…&plot=full` (one title),
  `?i=tt…&Season=N` (a season's episodes: numbers, titles, IMDb ids; no plots).
- A movie: 1–2 requests (exact title, else search, then the record). A series: 1–2, plus one per season for the
  listing, **plus one per episode** for its plot. On the free tier (1,000 a day) a library of 2,000
  episodes take about three days; a patron key doesn't notice.
- Fields: `Plot` → description, `Genre`, `Director`, `Actors` (four names) → cast, `Language` (first one) →
  spoken language, `Year`, `Poster`. `"N/A"` means empty.
- Errors come back as HTTP 200 or 401 with `{"Response": "False", "Error": "…"}`: `Movie not found!` and
  `Series or episode not found!` are a clean "no match", `Request limit reached!` is throttling, `Invalid API
  key!` stops the provider until the key changes.

### TVmaze

- `/search/shows?q=`, `/shows/{id}?embed[]=episodes&embed[]=cast` (the show, all its episodes with
  summaries, and its cast, in **one request**), `/lookup/shows?imdb=tt…`.
- Series and episodes only. Summaries are HTML: stripped to text. 20 requests per 10 seconds per IP, HTTP 429
  beyond that; no daily cap.

### Later, not in this plan

TMDB (key, better posters, movies and series), and a local `.nfo` reader that's a provider like any other.

## Throttling

One HTTP client per provider (`lookups/client.py`), shared by the queue and by lookups from the editor:

- **Pacing:** at most one request per `min_interval_s` (OMDb 1 s, TVmaze 0.6 s), and no more than the daily
  budget, counted per UTC day in the provider's row. OMDb's budget defaults to 900 of its 1,000 so that lookups
  by hand still work when the queue has used its share; the admin sets it for a patron key.
- **What counts as being throttled:** HTTP 429 (with `Retry-After` honoured), OMDb's `Request limit reached!`,
  and HTTP 503. The provider is then **resting**: `blocked_until` is set and nothing is sent until then.
  - 429/503 without `Retry-After`: 1 min, doubling each time it happens again, up to 1 hour.
  - OMDb's daily limit: 1 hour, then one request to see if it's back (OMDb doesn't say when its day turns
    over; that's at most 24 probes a day).
- **Not throttling, but stops the provider:** `Invalid API key!` / 401 without the limit message →
  "key rejected"; nothing is sent until the key is changed.
- **Failures:** timeouts (10 s), connection errors and other 5xx back off the provider the same way as 429
  (1 min doubling), and put the job back with `retry_at`. A job that fails three times is "couldn't look
  up" and leaves the queue; Look up again from the editor puts it back.
- **Every response is kept** in `lookup_cache` for 30 days (keyed by provider and request), so applying a
  result, choosing among candidates or looking up the next episode of a season costs nothing.
- The state (`ok`, `resting until 14:05`, `out of today's requests`, `key rejected`, requests used today) is
  shown in Administration → Metadata and on Library → Lookups.

## Matching

- **Movies:** exact title + year; else a search with the year, then without it. Each candidate is scored on
  the folded title (`sanjuro.fold`, which ignores case, accents, punctuation and a leading "The"), the year
  (exact, ±1, missing), and the kind. **One candidate at "sure" → matched. Several close, or one unsure →
  "needs a choice"**, with up to five candidates kept on the job. None → "no match".
- **Series** are matched once, on the series' title (and the earliest year among its episodes), the same way.
  A match is stored on the series; a series in "needs a choice" holds its episodes back until it's settled.
- **Episodes** are matched through their series, by season and episode number, from the provider's episode
  list. No search.
- **Choosing by hand** in the editor or in "Needs a choice" stores the match as sure; so does pasting an IMDb
  id or URL (`tt0047478`).

## What a lookup writes

| Field | Movies | Episodes | Series |
|---|---|---|---|
| Year | if empty | if empty | (episodes') |
| Description | if empty | if empty | if empty |
| Genre | if none; mapped | the series' genres if none | (copied to its episodes) |
| Director | if empty | if empty | — |
| Cast | if empty; 4 from OMDb, 8 from TVmaze | — | — |
| Spoken language | if not set (captions use it) | — | if not set |
| Title, episode title | offered only | if it's only the file name (`S01E02`) | offered only |
| Poster | if it has neither a folder poster nor one already (and other videos) | — | if it has neither a folder poster nor a chosen one |

- **Which provider wins:** per kind, an ordered list in Administration (Movies: OMDb. Series and episodes:
  TVmaze, then OMDb). The first one with a value for a field gives it.
- **Remembering what was fetched:** `work_sources.filled` lists the fields a lookup wrote. A field someone
  edits afterwards leaves that list (the editor's save does it), so a later look-up again may refresh what the
  lookup wrote but never what a person did.
- Writes go through `library.meta` like every other edit (copies in `video_values`, counters), and a changed
  spoken language goes through `captions.edits` so the caption queue follows.
- Looking a movie or a series up by hand opens a comparison page with a tick per field, the poster, and for a
  series one tick for all its episodes (docs/plans/2026-12-01-12-00-00-lookup-review-and-posters.md).
- A poster is downloaded once into the art folder and stored as the series' (or movie's) `art_poster`, labelled "From
  TVmaze/OMDb" in the image panel; choosing a frame replaces it as today.

## The background queue

`lookup_jobs`, one row per work or series, like `caption_jobs`:

- **Order:** Look up now (moved to front) → new from a scan → being watched or on someone's list → movies →
  series → the rest. Signals only move a job up. A series' episodes wait for the series.
- **How rows get there:**
  - A scan queues the works it creates (by id, in its transaction).
  - Turning lookups on, or "Queue everything missing a match" in Administration, starts the **backfill
    walk**: works by primary key in batches of 500, each batch's sources read by `work_id IN (...)`, queuing
    every movie and episode with no match yet. Needs approval (below).
  - Look up from the editor runs at once, by hand; bulk "Look up" in Metadata's selection queues to the front.
- **The worker:** a thread in the server (started with `SANJURO_NIGHTLY`, as the caption worker), any time of
  day (it's a few requests, not a CPU job). It picks the first job whose providers aren't resting and have
  budget left, so a resting OMDb doesn't hold up TVmaze's series. When every provider it needs is resting or
  out of budget it sleeps until the earliest `blocked_until` or the next UTC day. Pause stops it.
- `bin/dev`: `flask lookups run-once`, `flask lookups status`, `flask lookups video ID` (look one up and
  print what it would write).

## Genres

### The starting list (seeded by the migration; admins change it afterwards)

Action · Adventure · Animation · Biography · Comedy · Crime · DIY · Documentary · Drama · Espionage · Family ·
Fantasy · Food · Game Show · History · Horror · Jidaigeki · Music · Musical · Mystery · News · Noir · Reality ·
Romance · Science Fiction · Sport · Supernatural · Talk Show · Thriller · Travel · War · Western

32 names: today's `CANONICAL` plus Espionage (spy series), Music (IMDb and TVmaze both have it), Supernatural, War (IMDb's, missing today), the TV ones (Game Show, News,
Reality, Talk Show) and TVmaze's Food, Travel and DIY.

### The starting mappings

Terms are matched folded (`sanjuro.fold`), so case, accents and punctuation don't matter: `Sci-Fi`, `sci fi`
and `SCI-FI` are one term. A genre's own name always maps to itself and isn't listed.

| Becomes | Terms |
|---|---|
| Science Fiction | Sci-Fi, Science-Fiction, Science fiction, SF |
| Noir | Film-Noir, Film noir, Neo-noir |
| Family | Children, Kids |
| Documentary | Nature, Docuseries |
| Animation | Anime, Animated |
| Sport | Sports, Boxing |
| Crime | Police procedural |
| Crime + Comedy | Crime comedy |
| Biography | Biopic |
| Drama | Legal, Medical |
| Reality | Reality-TV |
| Talk Show / Game Show | Talk-Show / Game-Show |
| *(leave out)* | Short, Adult, Season 6, Flashback, Film based on a novel, Magic realist, Prison |

### Configuring (Administration → Genres)

- **The list:** add a genre, rename one, merge one into another, remove one (its titles lose it; the screen
  says how many first). Renaming or merging also turns the old name into a mapping, so providers that say the
  old name keep landing in the right place. No cap: the list is shown 100 at a time, most used first.
- **Mappings:** each term maps to one or more genres, or to "leave out". Add, change or remove. Shown 100 at
  a time.
- **Unmapped:** terms that came in (from a provider, a restore or an import rule) that are neither a genre nor
  mapped, each with where it came from and how many titles have it waiting. Choosing a genre (or several)
  makes a mapping and gives those titles the genre now; "Leave out" makes a leave-out mapping and forgets
  them; "Add as a genre" adds it to the list. A title stops waiting as soon as someone sets its genres by hand.
- **Changes to many records** (merging or removing a genre, mapping a term records wait for) run in the request
  for up to 200 records, else as a background edit run (its progress page, no Undo), walking the records in
  keyset batches: `ix_work_values_value` for a genre, the `genre_waiting` primary key for a term.
- Changing a mapping applies from then on and to waiting titles; genres already stored are always on the
  list, so nothing else needs rewriting.

### How it's enforced

- **The list is the genre field's own values.** `fields` gains `closed`: a closed field's values are a
  vocabulary, kept when no title uses them (`meta` stops deleting them at `link_count` 0) and only added or
  renamed from the Genres page. So there's no separate table and no second counter: `field_values.video_count`
  is already kept in step.
- `library/genres.py`: `resolve(db, terms) -> (genre names, unmapped terms)`, reading the genre field's values
  by `(field_id, fold)` and `genre_mappings` by its key, each `IN (...)` of the terms, per write.
- `meta` resolves genre values on every write. What a person writes (the editor, bulk edit, import rules when
  saved) is refused with "Not a genre: …" if a term is unmapped; anything else (a scan applying a rule, a
  restore, a lookup, an Undo) puts it in Unmapped. The bulk editor keeps its text box: "Sci-Fi" adds Science
  Fiction.
- **The editor's chips** show the 100 most used genres, plus any of the video's own that aren't among them,
  then **More genres** when there are others, which loads the next 100 (most used first) from
  `/library/genres/chips?after=` and adds them in place (grid-rows transition). Without JavaScript it's a link
  that reloads the page with them. Every read is one range of a new index, `ix_field_values_used`
  `(field_id, video_count, id)`, walked backwards from a keyset `(video_count, id)`; the video's own genres come
  with its values, as today. Most libraries never see More genres. Genres used as often come newest first (the
  index's `id`), not by name: an index can't be read by count descending and name ascending at once.
- **Metadata's filter rail moves to the same index.** Today it reads every genre value in pages of 500 and
  sorts them by count in Python (`web/manage/metadata.py`); it reads its top `RAIL_VALUES` from
  `ix_field_values_used`, and More genres pages through it the same way. So do Arrange's genre choices (the
  100 most used) and the Movies page's genre rows, which closes the first item of
  docs/plans/2026-11-29-17-11-44-whole-set-reads.md.
- The Movies page's genre shelves (`CANONICAL` today) come from the list.
- Migration 0027 marks the genre field closed, adds `ix_field_values_used`, seeds the list (a value row per
  genre, counters 0 where new) and the mappings, then rewrites the genre field's values: each value that maps
  to genres moves its `work_values` and `video_values` to them (insert-or-ignore, so a work that had both keeps
  one), and the old value is deleted with its rows, the counters recomputed for the values touched. A value the
  migration doesn't know (the server's library may have some the dev one doesn't) goes to Unmapped with its
  works, so nothing is lost before an admin decides.

## Data

Migrations 0027 (genres, with the rewrite) and 0028 (lookups):

- `lookup_providers` (`key` PK, `enabled`, `position`, `api_key`, `daily_budget`, `day`, `used_today`,
  `blocked_until`, `block_reason`, `backoff_s`, `last_ok_at`, `last_error`): a handful of rows, read by key.
- `work_sources` (`work_id`, `provider`, `ref`, `filled` JSON, `fetched_at`), PK `(work_id, provider)`,
  without rowid; index `(provider, ref)` (which works a ref already matched: the "already in the library"
  hint on candidates).
- `series_sources` (`series_id`, `provider`, `ref`, `fetched_at`), PK `(series_id, provider)`; index
  `(provider, ref)`.
- `lookup_jobs` (`id`, `work_id` unique NULL, `series_id` unique NULL, exactly one set; `state` queued |
  choose | matched | no_match | failed; `rank`, `reason`, `attempts`, `retry_at`, `candidates` JSON,
  `finished_at`, `moved_by`). Indexes `(state, rank, id)` (Up next, Needs a choice, both in display order) and
  `(state, finished_at, id)` (Recently looked up).
- `lookup_cache` (`provider`, `key`, `body`, `fetched_at`), PK `(provider, key)`, without rowid; index
  `(fetched_at)` for pruning a range of old rows nightly.
- `lookup_status`: one row (paused, the walk's cursor, heartbeat), like `caption_status`.
- `fields.closed` (the genre field: true), and `ix_field_values_used` `(field_id, video_count, id)`.
- `genre_mappings` (`fold` PK, `field_id`, `term`, `updated_at`, `updated_by`), without rowid, index
  `(field_id, fold)`; and `genre_mapping_targets` (`fold`, `value_id`), PK `(fold, value_id)`, index
  `(value_id)` (a genre's mappings, when it's merged or removed). No targets means leave out.
- `genre_unmapped` (`fold` PK, `field_id`, `term`, `sources` JSON, `waiting`, `first_seen_at`), without rowid,
  index `(field_id, fold)`, and
  `genre_waiting` (`fold`, `work_id`), PK `(fold, work_id)`, index `(work_id)` (so deleting a work clears its
  rows), without rowid.

Reads, each with its index (to check with `EXPLAIN QUERY PLAN` as they're written):

| Read | Index |
|---|---|
| Up next / Needs a choice, 50 at a time | `ix_lookup_jobs_queue` `(state, rank, id)`, keyset |
| Recently looked up | `ix_lookup_jobs_finished` `(state, finished_at, id)` |
| A page's rows' videos and works | primary key `IN (...)` |
| The editor's sources for one work | `work_sources` PK range `work_id = ?` |
| "Already in the library" on candidates | `ix_work_sources_ref` `(provider, ref) IN (...)` |
| A series' episodes to apply its episode list to | `ix_videos_series` range `series_id = ?`, in pages |
| Provider state | `lookup_providers` PK |
| Resolving genre terms on a write | `ix_field_values_fold` `(field_id, fold)` and `genre_mappings` PK, `IN (...)` of the terms |
| The genre chips and the Genres list, 100 at a time, most used first | `ix_field_values_used` range `field_id = ?`, backwards, keyset `(video_count, id)` |
| Mappings, Unmapped in the admin, 100 at a time | `ix_genre_mappings_field` / `ix_genre_unmapped_field`, `field_id = ?`, keyset on `fold` |
| Giving waiting titles a newly mapped genre | `genre_waiting` PK range `fold = ?`, in batches |
| Renaming, merging or removing a genre | its `field_values` row, then `ix_work_values_value` and `ix_video_values_added` ranges on its id, in batches |

## Screens (mockups on the canvas)

1. **Administration → Metadata**: providers in order with their state and today's requests, the OMDb key
   (shown masked, with Test), the daily budget, the order per kind, Background lookups on/off, **Look up other
   videos** (off by default), and "Queue everything missing a match".
2. **Library → Lookups**: the state line ("Looking up · OMDb 412 of 900 today", "OMDb is resting until
   14:05", "Out of today's requests: carries on after 00:00 UTC", "Paused", "All caught up"), Pause/Resume,
   **Needs a choice** (each with its candidates as small posters; pick one, "None of these", or paste an IMDb
   id), Up next with Move to front, and Recently looked up (matched, no match, couldn't look up).
3. **A video's metadata, Look up**: a card in the side column with the match if there is one ("Matched on
   OMDb tt0047478 · filled description, genre") and **Look up…**, which opens a page of its own: a search
   prefilled with the title and year, candidates with posters. Picking one shows **Now | From OMDb** per
   field, empty ones ticked, others not; **Use the ticked fields** saves them. (As built: pages rather than a
   panel over the form, so it works the same on a phone and without JavaScript.) An episode goes straight to
   the comparison through its series, or says to look the series up first.
4. **The series editor, Look up** (not drawn): the same, for the series; applying offers "and its 26
   episodes".
5. **Genre chips** in the editor.
6. **Genres** (Administration → Genres, its own page in the sidebar): Unmapped first when there are any, each
   with chips to pick genres, Leave out and Add as a genre; then the list, most used first (add, rename,
   merge, remove); then the mappings (term, the genres it becomes as removable chips, Add a mapping).

### Sizes

- **Phone (390–430 px):** the Lookups page's rows stack (thumbnail, title, reason below); candidates are a
  horizontal row of posters that scrolls inside its box; the Current | From comparison stacks each field as two
  lines with its tick on the left; buttons and chips are 44 px tall. The admin's provider rows stack their state
  under their name. On Genres, a mapping row stacks the term above its genres; picking genres for a term
  opens the chip list below it (grid-rows transition), not a popover.
- **Tablet portrait (768–834):** the editor's side column is already stacked above the form at this width
  (`.ed` at 900 px); the Look up panel goes in that stack, full width. Comparison stays two columns.
- **Tablet landscape and desktop:** the panel sits in the side column; choosing opens the comparison over the
  form, with Apply in the save bar.
- Nothing is hover-only; Move to front is always shown, as on Captions. The comparison opening and the panel
  growing use the grid-rows transition (reduced motion: none).

## Backups and the API

- Backups gain `work_sources` and `series_sources` (by fingerprint and series title, like the rest of
  metadata), the lookup settings (never the key), the genre list and the mappings. Restore merges the list and
  the mappings in first (the backup's mapping wins for a term both have), then resolves the backup's genres
  through them; anything still unmapped goes to Unmapped.
- The API: `docs/api.md` gains `imdb_id` on a movie's and an episode's detail when there is one (for the Apple
  TV app to show or link). Nothing else changes; genre names were always strings.

## Open questions

None.

## Table scans and approvals

Approved by the maintainer (2026-11-30):

- **The backfill walk over `works`** (primary key, batches of 500, a few per turn of the worker, off the
  request path), once from the start, and again when lookups are turned back on or an admin asks for it.
- **Migration 0027's genre rewrite**: reads the genre field's values (the unique `(field_id, value)` range;
  45 rows in the dev library) and, per value merged or moved to Unmapped, its `work_values` and `video_values`
  by `value_id`. Bounded by the values' use, not a scan of either table.

Not a scan (maintainer, 2026-11-30): the genre list is never read whole. The chips and the Genres page read
100 at a time from `ix_field_values_used`, most used first, and load the rest on request.

## Tasks

- [x] `fields.closed`: `meta` keeps a closed field's unused values; `recount` doesn't delete them.
- [x] `library/genres.py`: `resolve()`; `meta` resolves on write; Unmapped and waiting titles; editor errors.
- [x] Migration 0027: `fields.closed`, `ix_field_values_used`, genre mapping tables, seed list and mappings,
      genre rewrite. Migration 0028: lookup tables.
- [x] Administration → Genres: Unmapped, the list (add, rename, merge, remove), mappings.
- [x] Genre chips (100 most used, More genres) in the video editor; the bulk editor keeps text, resolved
      through the mappings; Movies shelves, Arrange and Metadata's filter rail on `ix_field_values_used`.
- [x] `lookups/client.py`: pacing, budget, throttle detection, back-off, cache. Tests with a fake transport for
      429 + `Retry-After`, OMDb's limit message, a rejected key, timeouts.
- [x] `lookups/providers/omdb.py`, `tvmaze.py`.
- [x] `lookups/match.py`: scoring, sure vs needs a choice.
- [x] `lookups/apply.py`: fill-empty rules, `filled`, through `meta` and `captions.edits`.
- [x] Editor: Look up page, comparison, Use the ticked fields; the series editor's Look up.
- [x] Bulk Look up from Metadata's selection (More → Look up online, first in line): the ticked videos' records
      to the front of the queue.
- [x] Other videos only with Look up other videos on (off by default).
- [x] Queue, worker, backfill walk; Library → Lookups; Administration → Metadata.
- [x] CLI: `flask lookups run-once | status | video`.
- [x] Backups (matches, settings and budgets, never a key); `docs/api.md` (`imdb_id`); query-plan and
      statement-count tests for the new pages.
- [x] Try it with a real OMDb key and TVmaze, on a copy of the dev library.
- [x] Check at 390, 820 and 1280 px (headless Chrome): Library → Lookups, Administration → Metadata and → Genres,
      a video's Look up, its comparison, and the genre chips. At 390 the queue's reason goes under the title, the
      comparison stacks Now above the provider's value, and the providers' fields wrap.
- [x] Fixes after running on a server (2026-12-03): Needs a choice offered junk (Good Will Hunting only its making-of, Seven Samurai only a stray
      "Seven Samurai (1954)"), mostly without posters, and pasting an IMDb id seemed to do nothing. OMDb's year is
      the first US release (Seven Samurai 1956, Good Will Hunting 1998) and `y=` is exact, so the real film was
      filtered out: OMDb is now asked without the year, which only scores (up to 2 years apart isn't held against
      a candidate), and with it only when the search without it has nothing near. A title of single letters is
      asked as an acronym ("C H U D" as "C.H.U.D."). Candidates whose titles share nothing with the work's aren't
      offered. The queue had used OMDb's 900-a-day budget, so a pick or a pasted id was refused with only a flash
      at the top of the page: lookups by hand (made while serving a request) may now go 100 past the budget, up
      to the free key's 1,000. A video's Look up takes an IMDb id or link as its title, and Recently looked up
      links a no-match to it. Reads: unchanged.
- [x] Needs a choice, after trying it: a candidate without a poster shows "No poster / OMDb has none for this
      title" and every candidate links to its IMDb page; the IMDb field, Use and None of these sit in one band
      under the candidates (a line from tablet up, stacked on phones). A pick, an IMDb id or None of these is sent
      without reloading (`static/js/lookups.js`): the row closes (at once with reduced motion), the totals and a
      line under the panel's head change, focus goes to the next row; a refusal shows in the row's band. The
      route answers JSON to `X-Requested-With: fetch` (the totals from `lookup_status`, by key), and redirects
      as before without script. Checked at 1280, 900 and 600 px.
