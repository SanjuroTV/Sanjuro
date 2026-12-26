# Reviewing a series lookup, and posters for movies

Looking a series up by hand applied the picked title straight away, so nobody saw what it would write or could
keep a field out of it. Movies already had a comparison page with a tick per field. And only series kept a
poster from a lookup, though OMDb has one for every movie.

## What changes

- **A series gets the movie's comparison page.** Picking a candidate (or pasting an IMDb id) on Look up the
  series opens "Use from TVmaze/OMDb": description, spoken language and poster, now beside what the provider
  has. Empty ones are ticked; ones with something are left alone unless ticked, and ticking replaces. The title
  is never changed here, as before.
- **One checkbox for every episode:** "Look up its N episodes too", ticked. Ticked, the series' episodes are
  queued and each fills only its empty fields in the background (Library → Lookups), as before. Unticked, the
  series is matched and its episodes are left as they are. N is `series.visible_episodes`, a column already on
  the row.
- **A Poster row with a tick on both comparison pages** (movies, other videos and series; not episodes, whose
  images are wide stills, not posters). Now shows the chosen poster, or says there's a folder `poster.jpg`, or
  Empty. Always offered: Administration → Metadata → "Posters" only decides whether it starts ticked (when
  there's neither) and whether the background queue fills posters.
- **Movies and other videos keep a poster.** `works.art_poster`, like `series.art_poster`: the provider's image
  cropped to 400×600 and stored once in the art folder. The background queue fills it when a movie has neither
  a folder poster nor one already. Nothing shows it yet except the video's editor, which shows it under the
  still with "Remove"; where movie posters appear on cards and in the Apple TV app is decided separately.
  `work_sources.filled` gets "poster", so the editor can say which provider it came from.
- **Cards show stills only, for now.** A series card used to become a poster card when the series had a
  poster (`poster.jpg` or a chosen one). With lookups filling posters, rows mixed tall posters and wide stills.
  Posters are collected but not shown: the card's `image.poster` is always null (web and API) until a design
  gives a row one shape. The Image panel still shows and changes a series' poster.
- **No backfill:** movies matched before this change get a poster when looked up again by hand.
- Administration → Metadata's "Series posters" becomes "Posters" (movies, other videos and series).
- Backups carry a record's poster like its chosen still (`art_poster` beside `art_still`); a restore fills one
  in, never replaces.

## Sizes

The comparison table already stacks on phones (Now above the provider's value); the poster row uses the same
cells with a 2:3 image 72 px wide, so it fits a phone's column and keeps the 44 px rows on tablets and desktops.
The episodes checkbox is a full-width row with a 44 px target. The editor's poster sits under the still in the
side column: an image beside its label and Remove, wrapping on narrow screens.

## Tasks

- [x] Migration 0029: `works.art_poster`.
- [x] `lookups.apply`: series proposals and `apply_series_fields`; posters for works and series.
- [x] Series comparison page and apply; candidates and the IMDb box open it.
- [x] Poster row on the movie comparison page.
- [x] Queue: movies and other videos fetch a poster when matched.
- [x] Editor: the poster under the still, Remove.
- [x] Backups: records carry `art_poster`.
- [x] Tests.

## Table scans and approvals

None. The new reads are by primary key (the series, the work, its `work_sources` range) and the episode count is
a column of the series row.
