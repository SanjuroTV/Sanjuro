# Personal featured picks

The Movies and Series carousels show the day's featured picks, the same pool for everyone, less what the viewer
has started and what plugins say they don't want (`library/featured.py`). With Ratings & recommendations on, the
carousels start from each person's own recommendations instead, and the core fills what's left from the day's
pool. Without it, nothing changes. Status: **built**.

## Decisions (maintainer, 2026-12-09)

- **The core decides what can be featured; a plugin only offers titles.** A plugin says which titles it would put
  first for this person; the core keeps those that can make a header (the same test as the nightly build) and
  that the person hasn't started or turned down. The plugin never learns what a header needs.
- **The plugin offers what it can; the core fills the rest.** Someone with no recommendations yet (nothing rated
  or finished) gets the day's pool, as today. Someone with two that qualify gets those two, then three from the pool.
- **The carousel takes the first five that qualify. For you on Home stays whole.** The carousels are on the
  Movies and Series pages and For you is on Home, so they never share a page: leaving the carousels' titles out of
  For you would only hide someone's best matches from Home. (First decided as "For you keeps the remainder";
  changed once it was clear the two aren't on the same page.)
- **The same picks for a while are fine.** Ratings' aim is what this person is likely to like, so its picks
  don't rest or rotate as the day's pool does. They change when the recommendations are rebuilt (after a rating
  or a finished title, overnight).
- **Ratings' settings can turn it off:** a new gear page with one switch, Featured items (on by default). Off,
  it offers nothing.
- **The first plugin that offers titles wins.** Plugins are asked in name order, as everything in
  `plugin_host` is; the first enabled one whose answer isn't `None` is used and the rest aren't asked. Offering
  nothing is `[]`, which still wins (and leaves the carousel to the pool), so a plugin that's on but has
  nothing for this person doesn't hand the carousel to another one.
- **The Apple TV app isn't part of this.** It gets the same carousels through the API without any change; it'll be
  looked at again with the rest of the app.

## Design

**The core** (`library/featured.py`, `plugin_host`):

- `plugin_host.featured(db, profile_id, page)`: asks enabled plugins' `provides["featured"]` in name order and
  returns the first answer that isn't `None` (a ranked list of ids for the page: video ids for `movies`, series
  ids for `series`), or `None` when no plugin offers any.
- `featured.can_feature(db, page, ids)`: the ids of these that can make a header, the nightly build's test
  without the scoring. A movie: visible, of the movie kind, not waiting for review, with a description and a
  still (chosen, or the scan's thumbnail on disk). A series: listed, with a description and an episode shown.
  The nightly build uses the same function per batch, so the test lives in one place.
- `for_viewer(db, page, profile_id, limit)`: with a plugin's offer, the offer's titles that `can_feature`, less
  started and not wanted, in its order, up to `limit`; then the day's pool (or Recently added) as today, less
  those already taken, to fill it. Without one, unchanged.

**Ratings** (`plugins/ratings/`):

- `provides["featured"]`: with the setting on, this person's For you list (`recommend.for_you`, one range of
  `recommendations`' primary key), only the page's kind: `("video", id)` for movies, `("series", id)` for
  series. With it off, `None`. The core's `can_feature` drops videos that aren't movies.
- Settings: a gear page (`settings_page`), one switch, "Featured items: start the Movies and Series carousels
  from each person's recommendations". Kept in `ctx.settings` (`featured`, `"1"` or `"0"`; missing is on).
- Its backup section carries the setting, in a `settings.json` beside `ratings.json`. A backup without it
  (every one made before) restores as on; the section stays version 1, since an older server's `replace` reads
  only `ratings.json` and ignores the new file.

**Layout:** the settings page is one panel with one switch and Save, as Lookups' and Captions' settings are.
It's a back-office quick job, so it keeps the full web-layout rule: on a phone (390–430 px) the switch's label
wraps beside it and Save is full width under it, as on the other plugins' settings; on tablets and desktops it's
the same panel in the Library column. Nothing is reached by hover, and the switch and Save are 44 px targets. The
carousels and For you keep their layouts; only which titles they hold changes. A carousel with fewer than five
still shows fewer, as today.

**Home** is unchanged: For you and Because you liked show what they show today.

**Library's sidebar:** Ratings gets an item of its own, Ratings & recommendations, which opens its settings page
with its status (when recommendations were last built) above Featured items. The gear on Manage opens the same
page. (First built attached to Plugins › Manage; changed so the plugin can be found in the sidebar like the
others, and made a rule: `.cursor/rules/plugin-pages-in-the-sidebar.mdc`.)

## Reads

Per Movies or Series page view, with Ratings on, a fixed number of statements however many titles there are:

| What | Statement | Index |
| --- | --- | --- |
| The setting | one key of `settings` | primary key |
| The offer | `recommendations` where `profile_id = ? AND row = 0`, by rank (at most 30) | primary key `(profile_id, row, rank)` |
| Can it be featured (movies) | `videos` by `id IN (...)`; the kind on `video_values` `(video_id, value_id) IN` | primary keys |
| Can it be featured (series) | `series` by `id IN (...)` | primary key |
| Started, not wanted | as today, for the offer and the pool in one statement each | `watch_progress`, `video_ratings` / `series_ratings` primary keys |
| The pool, to fill | as today | `featured_picks` primary key |

The still check for a movie without a chosen still is a file's existence per offered title (at most 30), as the
nightly build does. Home reads nothing new.

## Tasks

- [x] `featured.can_feature`, used by the nightly build too; `plugin_host.featured`; `for_viewer` takes an offer
      and fills from the pool.
- [x] Ratings: `provides["featured"]`, the settings page and switch, the setting in its backup section.
- [x] Library's sidebar: Ratings & recommendations, opening its settings and status.
- [x] `docs/plugins.md`: the `featured` provider (what it returns, who wins, that the core checks what qualifies).
      `AGENTS.md`: Ratings' bullet says it can pick the carousels.
- [x] Tests: no plugin (unchanged picks); an offer of fewer than five that qualify (filled from the pool, no
      duplicates); an offer with titles that can't be featured, are started or are Not for me (dropped); a
      video that isn't a movie (dropped); the setting off (pool only, For you whole); two plugins offering (the
      first by name wins, `[]` included); For you unchanged on Home; a backup without the setting
      (on); statement counts for Movies and Series with Ratings, however many recommendations
      (`test_pages_read_their_cards_in_bulk`); query plans for every new statement.

## Table scans and approvals

None. Every new read is a range or an `IN` on a primary key, bounded by the offer (at most 30 ids) or the pool.
No request reads a whole table, and the nightly build is unchanged apart from calling `can_feature` per batch.
