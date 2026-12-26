# Everything else: movies with no genre

Movies is made of genre rows, so a movie with no genre was only in Recently added (until newer ones pushed it out),
a library collection, or All movies. It now has a row of its own at the bottom. Status: **built**.

## What it does

- **Everything else** is a built-in row of Movies, after **Every other genre**. It holds the movies with no genre,
  newest added first, six at a time like the other rows. With no such movie there's no row.
- Its heading opens a page of all of them (`/movies/no-genre`), in any order, with a line saying what they are.
- Editors can move it or take it off in Library → Rows, where its description says what it shows. A page arranged
  before this gets it last.
- Only movies with no genre at all: one whose genres were all taken off Movies stays off, as before.
- The API returns it as a row of kind `no_genre` (`docs/api.md`).

## How it's stored

A movie with no genre also has a link in `video_values` on the kind field's internal `no_genre` value, as a video in
a set has one on `in_set`. `meta` keeps it wherever a record's kind or genres change or a video starts showing
another record (`_mark_no_genre`). `recount` rebuilds it, so `flask library check` compares it. It's never on a
record, so it isn't in backups; a restore's writes go through `meta`, which makes it again.

Looking for movies without a genre while walking all of them was the alternative. In a library where nearly every
movie has a genre, that reads the whole kind to fill a row of six.

## Reads

- The row, its next six, and the page in each order: `value_id = no_genre AND visible = 1` on the same
  `ix_video_values_*` indexes as All movies. The count is the value's `video_count`.
- A write of a kind or of genres: the record's `work_values` range, a seek on `field_values (field_id, value)`, and
  its videos' `video_values` by primary key.

## Sizes

The row is the same shelf as every other, and the page the same list as a genre's, so nothing changes by size. The
page's extra line sits under the count and wraps.

## Table scans and approvals

- None. Migration 0056 walks the `movie` value's range of `ix_video_values_added` once, at upgrade, in batches of
  1,000, checking each movie's genres by primary key: an index range, not a scan.
- `recount` also reads each movie's genres; it's already approved as reading everything.

## Tasks

- [x] `meta`: the `no_genre` link, kept by every write and by `recount`; migration 0056.
- [x] The row, its page, Library → Rows, and the API.
- [x] Tests (`tests/test_no_genre.py`), and the query plans.
