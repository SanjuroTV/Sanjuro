# Writing a plugin

A plugin adds a feature to Sanjuro without the core knowing about it: its own tables, its work, its pages in
Library, and its part of a backup. An admin installs it in Library → Plugins → Manage → Browse, approving everything it
says it uses, and can turn it off or uninstall it there. The design and its decisions are in
`docs/plans/2026-12-08-19-25-00-plugins.md`; `tests/plugins/example/` is a small plugin that uses every part.

## The package

```
sanjuro_<name>/                in a repository of its own
  __init__.py                  PLUGIN = Plugin(...)
  models.py                    its tables, on `plugin_api.models.Base`
  migrations/<name>_0001_*.py  its migrations, with a version table of their own
  templates/<name>/...         its pages, extending the core's `layout.html`
  static/js/...                 its own scripts, named in the manifest's `scripts`
  static/css/...                its own stylesheet, named in the manifest's `stylesheet`
requirements.txt               beside the package: the Python packages its own programs use, if any
```

- **Import only `sanjuro.plugin_api`** from Sanjuro, never another plugin. Not `sqlite3`, `subprocess`,
  `threading`, `socket`, `urllib`, `requests`, nor Flask's `render_template`: the API has what a plugin needs.
- `Plugin.api` is the lowest plugin API it works with, as major.minor (`"1.2"`). It loads on that major with that minor or
  a later one ("What the plugin API covers", below).
- A plugin that can't be used (its code is gone, it doesn't import, it's for another plugin API, a table or an address of
  its is already taken, its migrations fail) is off, and Manage says why. The server starts without it and its data stays.
  Uninstalling it without its code drops the tables in its manifest's `tables` and `dropped`, as last recorded.

## Working on one, and releasing it

- **Run it from its checkout:** `SANJURO_PLUGIN_PATH=../plugin-example bin/dev run` finds the `sanjuro_<name>` package in that
  folder (several folders, with `:` between them). It's used before an installed plugin of the same name. Install it on
  Manage.
- **Check it:** `flask plugins check <folder or file>` reads its files, without running them: what it imports, and what its
  templates, scripts and stylesheet hold.
- **Test it:** `bin/dev test-plugin <folder>` runs the tests in its `tests/` on Sanjuro's own test server, with the plugin found
  there. They import it as `sanjuro_<name>`, and Sanjuro's fixtures and helpers from `tests`; its `tests/conftest.py` holds
  `from tests.conftest import *`. Unlike the plugin, its tests can import anything of Sanjuro.
- **Make its file:** `flask plugins pack <folder>` checks it, installs and uninstalls it in an empty library, and writes
  `dist/<name>-<version>.zip` with `plugin.json`, made from its manifest: what it is and what it uses, readable without
  running it. `--tag v1.2.0` refuses when that isn't the plugin's version. The version is one to three numbers. A `LICENSE`
  beside the package goes in it.
- **Try the file:** `flask plugins install dist/example-1.2.0.zip` installs it, or replaces the version that's installed, and the
  running server loads it. Its code goes in `DATA_DIR/plugin-code/<name>/`. A plugin whose manifest isn't what its
  `plugin.json` says isn't loaded. While another version is put in, the plugin is off; if its migrations fail, the
  one before comes back.

**Being listed:** servers read which plugins there are from one published list, built by the `plugin-directory` repository from
each plugin's GitHub releases; its README says how a plugin gets on it. Admins find it in **Browse** and install it
there: the server downloads the release, and refuses it unless its SHA-256 is the list's and its `plugin.json` is what the
dialog showed. `flask plugins browse` shows this server's copy of the list.

**A new version:** a newer release is offered at the top of **Installed**, with its release notes and whatever it uses beyond
what was approved; `flask plugins update [name]` does the same. **Browse** marks it with a badge, and both tabs have
**Check now** and the switch for checking automatically. Of notes GitHub wrote, only what changed is shown (the titles of
the pull requests, so write those for the people who'll update), with a link to the full changelog. A plugin that's off
stays off. It's off while its migrations run, and if they fail the version before comes back; after they succeed, only a backup goes back. The list can also block a version,
which turns it off on every server that has it, and say something beside some versions (a notice).

**Restoring a backup** that has a plugin the server doesn't downloads the newest version on the list, when that isn't older than the
backup's, and gives its part to `backup.replace`. So a version has to be able to load the sections earlier versions wrote. `SANJURO_PLUGIN_DIRECTORY` names another list, by its address.

## Bringing Python packages

A plugin's own programs (`children`) can use Python packages the server doesn't have. The plugin's pages and handlers can't: they
run in the server, where two plugins could need different versions of one.

- `requirements.txt`, beside the package, names every package they need, and what those need in turn, each as an exact version
  with its files' sha256 hashes (`numpy==2.1.0 --hash=sha256:… --hash=sha256:…`). Nothing else is allowed in it: no options,
  addresses or other files. `pip-compile --generate-hashes requirements.in` (pip-tools), run with the Python of Sanjuro's image,
  writes one. Only ready-made wheels are used, so each package needs one for every kind of server (x86-64 and ARM).
- `libraries` in the manifest says what they're for, with their size ("to turn speech into text, about 230 MB"). It's an access,
  approved when the plugin is installed. From plugin API 1.2.
- The server downloads them from pypi.org once the plugin is on, in the background, into `DATA_DIR/plugin-libraries/<name>/`.
  Until they're here the plugin's queues wait, Manage says so, and `run_child` raises RuntimeError for its programs;
  `ctx.has_libraries` says whether they are. A download that fails is tried again by itself. A new version that asks for the
  same ones has them at once.
- Under `bin/dev` nothing downloads them by itself: `flask plugins libraries <name>` does. It also checks their licenses: each has
  to be known to Sanjuro (`KNOWN` in `sanjuro/licenses.py`), come with its text, and be needed by one of the plugin's `components`.

## The manifest (`plugin_api.Plugin`)

Everything a plugin does is in its manifest. The install dialog lists it, grouped by kind, and the server holds the
plugin to it.

| Field | What it is |
|---|---|
| `tables` | Its own tables. Its migrations make them; it reads and writes them. |
| `reads` | `Read(table, why, columns=())`: core tables (or columns) it reads. Never passwords, sessions, API tokens, `settings` or `plugins`. |
| `writes` | `Write(what, why)`: what of the library it changes, through `plugin_api`: `details` (videos’ and series’ titles, descriptions, fields, posters and spoken language: `set_spoken_language`, `change_video`, `change_series`, `store_poster`, `remove_art`) or `subtitles` (`add_track`, `remove_track`). Without it those raise `AccessDenied`. From plugin API 1.1. |
| `in_short` | `{kind: line}`: a line, up to 200 characters, for each notable thing it does, shown before it’s installed on a new server. The kinds are `online` (it has `hosts` or `libraries`), `details` and `subtitles` (`writes`), `watching` (it reads what people watch), `people` (it reads accounts or profiles), `files` (`media`) and `programs` (`programs`, `children`). Sanjuro shows every kind it uses, under its own heading; one without a line gets the approval list’s words. Not access: changing it doesn’t need approving again. |
| `scans` | `Scan(id, table, why, approved)`: a table scan the maintainer approved, in background work only. |
| `events` | `Event(name, handler, why)`: `videos.added`, `videos.copied` (`video_id`, `source_id`: the video was given a copy of the other's metadata, so copy what the plugin keeps about it), `progress.saved`, `my_list.added`, `featured.built`, `videos.picture_changed` (`video_ids`: how their pictures are shown changed, `picture_changed` below). `handler(ctx, db, **data)` runs inside the core's write, in a SAVEPOINT. |
| `changes` | `Change(before, after, why)`: when the core changes videos' details (edit pages, lookups, restores). `before(ctx, db, videos)` runs first; `after(ctx, db, videos, before, form)` once the change is made, with the edit page's form when there is one. |
| `queues` | `Queue(...)`: its background queues, which the core keeps and runs (below, "Background work"). |
| `services` | `Service(name, step, ...)`: background loops that aren't a queue of jobs; `step(app)` returns seconds to wait. Skipped while the plugin is off. Work done job by job is a queue. |
| `nightly` | In words, that a service follows the nightly schedule (a queue says so itself, `Queue.when`). |
| `dropped` | Tables an earlier version kept, which its migrations may still read and drop. |
| `programs`, `children`, `media` | Programs it runs (through `run_tool` or `run_child`); its own modules run as programs (`python -m <package>.<module>`, through `run_child`; they may use `subprocess` and the like, being separate processes); that it reads the video files (`ctx.media`). |
| `libraries` | What the Python packages its programs use are for, in words with their size ("Bringing Python packages", above). From plugin API 1.2. |
| `hosts` | `(host, why)` for each outside host it calls. |
| `license`, `license_url` | Its own license, by SPDX name (`Apache-2.0`), and where to read it. A `LICENSE` file in its package is shown in full. An admin sees in the install dialog and on Manage when a plugin doesn't say. |
| `components` | `Component(name, what, license, url, license_url, about, text, package)`: what it uses that others made: software, models, a provider's data. `about` is the credit it asks for. With `package`, a Python package's name, its version, page and license text are read from what's installed (or from the packages the plugin brings), and the packages it needs in turn are added; give `text` too when the package comes without a copy of its license. Otherwise give `url`, and `license_url` or `text`. About → **Plugin licenses** shows it all while the plugin is installed. Not access: changing it doesn't need approving again. |
| `actions` | `Action(place, label, endpoint, who, fills, icon, description)`: a link or button in a core page: `series` (a series' ⋯ menu and edit page; `fills=("description",)` also offers it where a series has none), `metadata_bulk` (the Metadata list's More menu, posting the ticked videos to `endpoint`), `fix_up` (the Overview's Fix up list). |
| `scripts` | Its own scripts, paths under `static/` (`"js/example.js"`), served at `/plugins/<name>/static/…` while it's on; nothing else there is served. A page puts one in with `{{ script('<name>', 'js/…') }}` from `_plugins.html`. |
| `stylesheet` | Its own stylesheet, a path under `static/` (`"css/example.css"`), on every page while it's on, after the core's. Each rule names one of its own classes, which start with the plugin's name (`.example-poster`); it uses the core's colors and sizes (`var(--…)`), and loads nothing (no `@import`, fonts or images). Prefer the core's classes, which already work at every size. |
| `sources` | `{source: name}`: what people call where its changes come from (`{"example:site": "Example Site"}`, for the `source` it passes `change_video`), shown beside the genres waiting for a mapping. From plugin API 1.3. Not access: changing it doesn't need approving again. |
| `nav` | `NavItem(key, label, endpoint, who, views)`: its item in Library's Plugins group. `who`: `edit`, `scan`, `manage` or `admin`. |
| `settings_page` | The endpoint of its settings: the gear on Manage. Installing, turning on and off and uninstalling are Manage's, so a settings page has no Uninstall of its own. It must also be its `NavItem`'s endpoint or one of its `views`: a plugin with any Library page has a sidebar item, and one whose only page is its settings opens them from there (`.cursor/rules/plugin-pages-in-the-sidebar.mdc`). |
| `status` | `status(ctx, db)` → `(line, warning)`: Manage's line about it, from a read or two by key. |
| `slots` | `Slot(name, template, data, why)`: a part of a core page: `video_edit`, `series_edit` (panels), `video_form` (fields inside a video's edit form, saved through `changes`), `video_file` (in a video's File card, after the file's details; its controls name the edit form, `form="video-form"`, and are saved through `changes` too), `library_overview` (a panel on Library's Overview), `watch_bar`, `series_bar` (buttons under a video's or a series' title, beside My List; they get the page's data as `page`, with what its `page_data` returned at `page["plugins"]["<name>"]`, and `video` or `series`). |
| `rows` | `Row(page, key, label, hint, build, after)`: a row of `home`, which library editors place with the core's rows (Arrange rows); until they do, it follows the core row `after`. `build(ctx, db, profile_id)` returns its sections for the person watching, `[{"title", "anchor": (kind, id) or None, "items": [(kind, id)]}]`; the core makes the cards, drops what's since been finished or hidden, and shows a shelf. The API's Home section has `kind` (the key), `plugin`, `title`, `anchor` and `entries`. |
| `page_data` | `{"watch": fn(ctx, db, video) -> dict, "series": fn(ctx, db, series) -> dict}`: what it adds to the watch or series page's data (web and API), found there at `plugins.<name>`. The core passes it along and reads nothing in it, so say in the plugin's own README what's there. Before plugin API 1.4 it was merged into the page's own keys. |
| `shelves` | `Shelf(page, key, title, items, why)`: a shelf under a title's details, on `watch` (a movie's or another video's page, never an episode's) or `series`. `items(ctx, db, subject, profile_id)`, with the page's `Video` or `Series`, returns what it shows, best first, `[(kind, id)]` ("video" or "series"), with what that person shouldn't see already left out; nothing for no shelf. The core reads the cards with the page's (one read per table, however many), leaves out what's hidden or unlisted, shows at most 12, and puts it in the API's `shelves` (`{"plugin", "key", "title", "entries"}`). |
| `provides` | `{"segments": fn(ctx, db, videos) -> {video_id: [{"kind", "start", "end"}]}}`: parts of a video, in seconds (`kind`: `intro`, which the player offers to skip, or skips by itself for a profile with `core.skip_intros` on, or `credits`, where an episode counts as watched and the next one is offered). `{"not_wanted": fn(ctx, db, profile_id, kind, ids) -> {id}}`: what that person doesn't want offered (the featured carousels leave it out). `{"featured": fn(ctx, db, profile_id, page) -> [id] or None}`: what to put first in that person's Movies (`page` "movies", video ids) or Series ("series", series ids) carousel, best first. The core keeps those that can make a header and that the person hasn't started or turned down, and fills the rest from the day's featured picks. Plugins are asked in name order; the first answer that isn't None wins, `[]` included. `{"previews": fn(ctx, db, videos) -> {video_id: description}}`: small frames of a video for the player's bar, kept as sheets (`{"width", "height", "every", "columns", "rows", "count", "sheets"}`, docs/api.md); the watch page's and the API's `previews`, the first plugin's in name order. `{"media_header": fn(ctx, db, video) -> {"path", "start", "length", "size", "mtime", "tag"} or None}`: a replacement for part of the video's file, which `/media/<id>` sends in place of the file's bytes `start` to `start + length` while the file is still `size` bytes and last changed at `mtime` (`tag` goes in the ETag); `path` must be a file in the plugin's own folder (`ctx.files`), or the answer is ignored; the first plugin's in name order. `{"display_shape": fn(ctx, db, videos) -> {video_id: (width, height)}}`: the size a video's picture is shown at when the plugin corrects its file's own; stills and the frame picker are drawn at it, and the API's `display_width` and `display_height` say it. |
| `blueprint`, `api_blueprint` | Functions returning its Blueprints. The core mounts the first at `/plugins/<name>/` (a prefix on the blueprint itself is not used); the API one sits under `/api/v1/`. Its routes answer 404 while it's off. A route that repeats one the server already has is refused. |
| `redirects` | `(path, endpoint)`: an old address that redirects to one of its pages while it's on. Refused when that path is already a page. |
| `backup` | `BackupSection(version, export, replace, what, remade="")`: its part of every backup. `remade` names what it leaves out because it makes it again after a restore ("pictures of each video"). |
| `permissions` | Not supported yet: they're listed when an admin approves the plugin, but can't be given to a role or checked. |
| `prefs` | `Pref(name, kind, default, label, hint, choices, page)`: its profile preferences, named without its prefix (stored as `<name>.<pref>`). `kind`: `switch`, `choice` (one of `choices`) or `language`. They're kept with the core's in `profile_prefs` (JSON, only while not the default), listed by `GET /api/v1/me/preferences`, changed through the core's one route (`POST /preferences`, `PATCH /api/v1/me/preferences`) for the profile watching, and with `page=True` shown on the Preferences page in a card of its own. While it's off they aren't offered or changed; uninstalling deletes them. |

## Reaching the server: `context(name)`

- `ctx.read()`, `ctx.write()`: a session, or a write transaction, in the plugin's scope. SQLite refuses anything the
  manifest doesn't name; the refusal is shown on Manage.
- `ctx.settings.get/set/many`: its own settings (`plugin.<name>.<key>`). One the server is given as
  `SANJURO_PLUGIN_<NAME>_<KEY>` (in capitals, `_` for anything else) is read instead of the saved one; `ctx.settings.given(key)` is
  that, or None, so a settings page can say so. From plugin API 1.3. `ctx.prefs.get/set`: a profile's
  preferences, those its manifest declares (`<name>.<key>`), typed; `set` raises ValueError for a value that
  doesn't fit. `ctx.user_id`, `ctx.profile_id`: who's asking.
- `ctx.files`: its folder, `DATA_DIR/plugins/<name>/`. `ctx.media`: the video files, read-only.
- `ctx.has_libraries`: whether the Python packages it brings are here.
- `run_tool(command)`, `run_child(command, …)`: a program its manifest names, or its own module run as a program.
- `fetch(url, timeout)`: an `https` GET to a host its manifest names (`hosts`), `(status, headers, body)`.
- `ctx.queue(name)`: one of its queues (below).
- `ctx.wake(service)`: cut one of its services' wait short. Inside a write transaction it's woken after the commit.
- `plugin_api.schedule`: `load(db)`, `decide(...)`, `quiet_for()`, `restoring(db)`, so a service starts and stops
  with the others. `restoring` comes from memory; its `db` isn't used. Services' turns and queues already wait
  during any outage (a restore, or one an admin switched on), so a turn needn't check.
- `plugin_api.web`: `decode_ids`, `decode_id`, `encode_id` (public ids), `editor_required`, `scanner_required`,
  `superuser_required`, `viewer_required`, `visible_video_or_404`, `series_or_404`, `wants_fragment`,
  `render_template`, `safe_next`, `local_next`, `format_local`, `window_text`, `span`, and the API's `api_error`,
  `api_viewer_required`.
- `plugin_api.library`: reads of the library in its scope (`series_by_title`, `videos_for`, `values_of`,
  `resolve_genres`, `fold`, `fields`), the spoken languages; for its part of a backup,
  `files_of_videos` and `file_entry` (how it names a file) and `videos_of_entries` (the videos here such entries
  are about), and whose profiles are (`owners_of`, `local_profile`, as the
  core's backup names people); and the core's writes:
  `set_spoken_language`, `change_video`, `change_series`, `store_poster` (then `remove_art` once committed), for a plugin
  whose manifest says it changes `details` (`writes`). The
  writes let other plugins take part (`changing`), but not the one making them. `display_shapes` (what plugins'
  `display_shape` say), `picture_shape` (the shape a file's probe says), and `picture_changed(db, video_ids)`, to say
  that how videos' pictures are shown changed: their stills are drawn again and plugins hear
  `videos.picture_changed`.
- `plugin_api.subtitles`: a file's subtitle tracks. `add_track` stores the WebVTT and whether it is auto-generated; `remove_track` removes one; `tracks_for`, `real_languages` and `track_info` read the catalog. A plugin does not choose the file's path.

## Background work: queues

Services and queues run in a process of their own, beside the web server's (under `bin/dev`, and with
`SANJURO_BACKGROUND=web`, there's only one). So do scans and edits to many videos, and with them what a plugin does
on their events and changes (`videos.added`, `changes`); on one video's edit, or a progress save, that's in the web
server's. So nothing kept in a module's variables is shared between a plugin's pages, its handlers and its background
work: use its tables, settings or files, and `ctx.wake` to have a service look again.

A plugin doesn't run its own queue. It declares one (`plugin_api.Queue`, in `Plugin.queues`) and the core keeps the
jobs (`queue_jobs`, every queue's), runs a thread per queue, follows the server's schedule, hands out heavy slots,
walks the library for backfills, and draws the queue's page, its line on Manage and its panel on the Overview
(docs/plans/2026-12-09-21-40-27-plugin-queues.md). `tests/plugins/example/` has one.

- **What a job is about** (`subjects`): one of the library's (`video`, `series`, `season` with the season's number
  as `part`, `work`) or its own (`"<name>:<kind>"`, an integer id it gives). A deleted video, series or work leaves
  every queue by itself.
- **Order**: `reasons` (`Reason(key, label, tone, fades_to, after_days)`), best first; "moved" (Move to front) comes
  before them all, then "asked", for what follows from something moved (a series' episodes). `tiers` put some jobs after every job of the tier before. A reason's
  band is its place in the list: a version that adds or reorders reasons moves the jobs already waiting with
  `plugin_api.queue.reband` in a migration. A job queued again only moves up. `weight` (`Weight("seconds", "of
  video", per_s)`) is what the totals and estimates count.
- **When**: `when="nightly"` (the server's window, and "while nobody's watching") or `"anytime"`; `heavy=True` for
  work that reads whole videos or runs a big model: heavy queues take turns. `can_run()` (and `unavailable`) when the
  server lacks a program; `on(ctx, db)` (and `off_text`) for a switch of its own: true, false, or
  `plugin_api.queue.ASKED` when only those two run, without the queue's walks.
- **Doing one**: `process(ctx, job, run)` returns `Done(outcome, detail, result)`, `Failed(why)` (tried again after
  `backoff_s`, up to `attempts`: by default an hour and then a day later; after that it's listed on the queue's page,
  and queued again after `retry_failed_days`, two weeks), `Later(until, why)`, `Hold(data)` (someone decides; its page part, and
  `ctx.queue(...).finish` or `again`), `Gone()` or `Stopped()` (back at its place). `run.should_stop()`,
  `run.progress(done, of)`, `run.checkpoint(data)` (where a stopped job picks up), `run.still_running(db)`. An
  exception counts as `Failed`, shown on Manage. `ready(ctx, db, jobs)` holds jobs back (`{id: until or False}`)
  within `lookahead`.
- **Saying it's getting on**: a job, or a service's turn, that gets no further for half an hour is logged and shown
  on Manage as perhaps stuck. `run.progress` says it has; so does `plugin_api.still_working(where)`, for a service,
  or a part of a job with no progress to show. Call it as each part is finished, never from a timer. Only a new
  `where` counts (say, `("built", profile_id)`), so a loop over the same parts still shows.
- **Showing it**: `describe(ctx, db, jobs)` → `{job id: Shown(title, image, note, link)}`, in bulk;
  `outcome(ctx, job)` → `(text, is a problem)`; `parts` (`Part("top" | "held", template, data)`) for what only it
  knows. Its page is `<name>.queue` (`/plugins/<name>/queue`): name it in its sidebar item.
- **Walks**: `Walk(name, table, scan, rows, batch, per_turn, every, version, before, again)` goes through a table by
  `id`; `rows(ctx, db, ids)` returns the `Item`s to queue. Its `scan` is an approved `Scan` of that table.
- **Its calls** (`ctx.queue(name)`): `enqueue(db, items, again=False)`, `to_front`, `again`, `finish`, `forget`,
  `retier`, `jobs_for`, `job`, `status`, `state`, `restart_walk`, `walking`, `wake`. Jobs and the status come back as
  copies; every call runs in the core's scope.

## Pages

- Its own pages are mounted at `/plugins/<name>/`. Write the rest of the path: `/` is the main page and
  `/settings` is its settings. A route written as `/admin/users` is served at `/plugins/<name>/admin/users`,
  so it cannot take a core page.
- Extend `layout.html` and use the core's macros (`page_head`, `page_tabs`, `progress`; from `_plugins.html`,
  `script` for its own scripts and, for a queue page's live parts, `live_queue`) and classes; what those lack goes in its `stylesheet`. No
  `<style>`, `style=`, inline `<script>` or outside addresses, in templates or scripts. A script works with the
  page's markup (data attributes) and the plugin's own routes, sending the page's CSRF token with a POST. The page must work on phones, tablets and desktops
  (`.cursor/rules/web-layout-all-platforms.mdc`).
- Times shown are in the viewer's zone (`| local`, `format_local`).
- **A settings page saves itself.** Mark its form `data-autosave` (the core's `autosave.js` does the rest) and put
  its Save button in `<noscript>`. The form's handler saves what's valid and answers with
  `plugin_api.web.saved(to, errors, fields, message)`: `errors` by field name, for what it refused and why;
  `fields` for what to show in a field instead of what was typed (a key shown masked). To the page's script that's
  JSON; to a form posted without script, flash messages and a redirect to `to`. A button that does something else
  (Test, Add) has a `name` other than `action=save` and posts the page as before. A control inside
  `data-autosave-ignore` doesn't save and isn't sent. A line that describes a switch can follow it as it saves:
  `<span data-when-on>` and `<span data-when-off>` inside its `.cap-switch-row`.

## Data

- Read in bulk and by key (`.cursor/rules/database-efficiency.mdc`): no table scans without the maintainer's
  approval, no query per card.
- Write to core tables only through the core functions the API offers.
- Its migrations change only its own tables; uninstalling runs them all down.

## What the plugin API covers

`API_VERSION` is major.minor. Within a major, what's listed here keeps working as it does; an addition raises the minor. A
change that would break a plugin raises the major, and plugins made for the one before are off until they have a new
version. Anything not listed can change at any time.

- **Python:** what `sanjuro.plugin_api` and its modules (`models`, `queue`, `schedule`, `library`, `subtitles`, `web`) offer, as
  this page describes it. Of `models`, the tables and columns a plugin can name in `Read`.
- **The manifest:** every field above, what's passed to its functions and what they return, and the names of events, slots, places
  for actions, and pages for rows and shelves.
- **Migrations:** Alembic, with `op` limited to the plugin's own tables.
- **Templates:** the blocks `title` and `main` of `layout.html`; the filters `local`, `duration`, `running_time`, `episode_code` and
  `public_id`; the functions `url_for`, `can` and `plugin_enabled`; and these macros:
  - `_macros.html`: `csrf`, `page_head`, `page_tabs`, `progress`
  - `_plugins.html`: `script`, `live_queue`
- **Pages it can link to**, with `url_for`: `browse.home`, `browse.watch` (`video_id`, and `t`, the second to start at),
  `browse.video_poster` (`video_id`), `browse.series_poster` (`series_id`), `manage.video_edit` (`video_id`), `manage.series_edit`
  (`series_id`), `manage.metadata_list`, `manage.genres_page` and `admin.plugins_page`.
- **Page behavior:** `data-autosave`, `data-autosave-ignore`, `data-when-on`, `data-when-off`, `data-open-dialog`, `data-close-dialog`,
  `data-disclosure`.
- **Classes:**
  - pages and panels: `library`, `adm`, `adm-panel`, `adm-head`, `adm-sub`, `md` (with `library`, a page of an editor's) with `md-crumbs`, `md-head`, `md-actions` and `md-savebar`, `cap-list` and `cap-empty` (a panel that is a list, and the line in one with nothing), `pl` (with `library` and `adm`, on a settings page), `admin-end`, `se-panel` and `se-row-end` (a panel on a series' edit page, and its row of buttons), `sr-only`
  - buttons and links: `md-btn` (with `primary`, `small`, `ghost`, `danger`), `md-link`, `cap-icon` (one that is only an icon)
  - forms: `inp`, `fld`, `fld-head`, `fld-row`, `lbl`, `hint`, `seg`, `md-check`, `md-select`, `md-errors`, `md-collapse` (a `details` that opens to its fields), `cap-default` (the button Enter presses, unseen), `cap-settings`,
    `cap-field`, `cap-switch`, `cap-switch-row`, `cap-muted`; for a choice shown as cards, `admin-choices`, `us-cards` and `us-pick`
  - the row under a video's or a series' title (the watch_bar and series_bar slots): `watch-actions`, which draws its buttons as pills, and a pressed one filled
  - a video's edit page: `ed-side` (the cards beside the form) with `ed-img` (its image) and `ed-card`
  - lists and tables: `md-table`, `md-scroll`, `md-muted`, `md-mono`, `md-sub`, `md-notice`, `bk-list`
  - how something stands: `adm-status` with `adm-stat`, `adm-k` and `adm-s` (a label and its value), `cap-state` with `cap-dot` (and `is-on` or `is-warn`), `cap-blank` (where a picture would be)
- **Colors:** `--ink`, `--muted`, `--line`, `--surface`, `--soft`, `--soft-2`, `--tint` (quiet backgrounds), `--adm-line`, `--adm-muted`, `--adm-warn`; on the pages people watch from, `--e-ink`, `--e-soft` (a quiet background) and `--act` (set it on a button of the row under a title, to color it).

`tests/test_plugins.py` checks that all of the names under Templates, Pages it can link to, Page behavior, Classes and Colors are there.
