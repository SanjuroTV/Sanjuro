# Long featured titles step down

A featured slide is as tall as its taller column: the 16:9 frame or the words beside it. A long title, such as
"Операция „Ы“ и другие приключения Шурика" (39 characters), took four lines at full size, so the words ran past
the frame, the carousel grew about 50 px on that slide, and the rows below jumped whenever it came round. Status:
**built**. Mockups (private artifact): option A of the long-featured-titles canvas.

## How

- `title_size` (a template filter in `web/common.py`) names a step from the title's length: up to 24 characters
  stays full size; 25–44 is `long` (72%), 45–69 `longer` (60%), 70 or more `longest` (50%).
- The Movies and Series carousels give the title `is-<step>`; `.feature-title` multiplies its full size
  (`--title-full`) by `--title-scale`, never under 1.25rem, with a slightly looser line height when stepped down.
- Length stands in for width, so a title of unusually wide letters can still take an extra line. The description
  stays clamped (3 lines, 2 under 1020 px) as before.

## Tasks

- [x] `title_size` filter and its test.
- [x] Classes in `browse/movies.html` and `browse/series_list.html`.
- [x] CSS steps, desktop and phone.
- [x] Checked in headless Chromium at 1280, 1024, 834 and 390 px.

## Sizes

- **Desktop (1280+) and tablet landscape (1024):** words beside the frame; the 39-character title takes 2 lines
  instead of 4, and the slide stays the frame's height.
- **Tablet portrait (834):** the full size is 2rem there, so steps reach 1.25rem at most; long titles take 2–3
  lines. The words were already about as tall as the frame at this width for short titles, so the height can
  still vary a little between slides, as before.
- **Phone (390):** the full size is 1.75rem, a long title 1.26rem; the frame is above the words, Play and the
  dashes share a line as before.

## Table scans and approvals

None. Nothing reads the database; the step comes from the title already on each card.
