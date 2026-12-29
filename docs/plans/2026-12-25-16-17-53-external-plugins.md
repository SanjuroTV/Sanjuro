# Plugins from outside

Sanjuro ships without any plugin. A new server offers a few while it's being set up; after that an admin finds them on a
page of their own, installs them while the server is up, and updates them apart from Sanjuro. This is the last layer of `2026-12-08-19-25-00-plugins.md`
("Downloading and installing from elsewhere"), and builds on two repositories started on 2026-12-14: `plugin-directory`
(a file per plugin, and a script that checks them and builds the list) and `plugin-sample` (a plugin in a repository of
its own, with a release workflow). Status: **built** (Order of work). What's decided is at the end.

## What moves

All six leave, and `sanjuro/plugins/` goes: Lookups and Ratings & recommendations, which every server has on today, and
Captions, Intros & credits, Seek previews and Touch-ups, which are in the image to be installed. An earlier draft
kept the first two in the image; the maintainer suggested on 2026-12-25 that none is, so the core and plugins are properly
apart.

Each gets its own repository (`plugin-lookups` and so on), as `plugin-sample` has: the directory finds a plugin's version by
its repository's latest release, which one shared repository couldn't give.

**The core already runs without them.** Tried on 2026-12-25 with both uninstalled and the plugins' folder emptied: setup, Home,
Movies, Series, Library, Plugins, Backup & restore and About all opened. The TV app shows rating buttons only when the
server sends a rating.

**What the core still has of theirs**, and where it goes:

| In the core | Goes |
|---|---|
| Styles only a plugin uses, in `app.css` (about 100 lines for Lookups, 40 for the others) | the plugin's own stylesheet (below) |
| `SANJURO_OMDB_KEY` in `config.py` | a general rule: `SANJURO_PLUGIN_<NAME>_<SETTING>` sets a plugin's setting; the old name is read for Lookups until its next major version |
| OMDb's and TVmaze's names, in the genre mappings (`web/manage/genres.py`) | the provider's label, given by the plugin |
| The first migration, which recorded both as installed on every new server | gone from it ("New servers" below) |
| "Bundled": found in `sanjuro/plugins/`, approved with the release | gone: an admin approves every plugin |

## What stood in the way (checked 2026-12-25)

The first three were fixed by step 1.

- **A server whose plugin's code is gone doesn't start.** With Captions installed and its folder removed,
  `flask db upgrade`, which the container runs at every start, fails: "Can't locate revision identified by
  'captions_0001'". Plugins' revisions share Alembic's one table with the core's.
- **One bad plugin stops the server.** `registry._found` raises for a plugin with another `API_VERSION`, and an import
  error isn't caught.
- **An installed plugin without code disappears.** Manage lists `registry.available()`, so it can't be seen or
  uninstalled there, while its tables stay.
- **Plugins are wired once per process.** Blueprints, services and queues are set up in `create_app`, and models join one
  shared `Base`, so new code needs new processes.
- **The approval list is in the plugin's Python.** It has to be shown before any of that code runs.
- **Captions brings libraries** (27 packages with what they need, about 230 MB installed). The others only use what Sanjuro
  has.
- **A restore leaves out plugins the server doesn't have.** With none built in, restoring onto a new server would lose
  ratings and matches unless their plugins are downloaded first.

## Design

### The package

A release carries one file, `<name>-<version>.zip`:

```
plugin.json              what it is, readable without running it
sanjuro_<name>/          the code, migrations, templates, scripts, stylesheet, licence texts
requirements.txt         only with libraries of its own: exact versions, with hashes (step 8, with Captions)
```

- `plugin.json` is written by `flask plugins pack`, never by hand: name, label, description, version, plugin API, licence,
  its tables, and every line of the approval dialog (`Plugin.access()`) with the access hash.
- When the plugin loads, its manifest must match its `plugin.json`. One that differs isn't loaded, so what was approved is
  what runs.
- **A plugin may have one stylesheet**, for its own classes, each starting with its name, using the core's colors and sizes.
  It's named in the manifest and served as its scripts are. This changes "No styles" in the first plan: the core can't
  carry the styles of plugins it doesn't know. Everything else still comes from the core's classes.
- `flask plugins check` runs the static checks of `tests/test_plugins.py` (imports, templates, styles) on any package,
  for authors and for the directory.

### Versions

- **A plugin's version** is `1.2.0`, and its tag `v1.2.0`. Releases are immutable, as the directory already asks.
- **The plugin API becomes major.minor.** An addition raises the minor; a change that breaks a plugin raises the major. A
  plugin names the lowest it needs (`api="1.2"`) and loads on the same major with that minor or a later one. Today's
  single number can't say "needs the slot added last month".
- **What the API covers** is written down in `docs/plugins.md` before the first plugin leaves, because it can't change
  freely afterwards. It includes what plugins' templates use: `layout.html`, the macros in `_macros.html` and
  `_plugins.html`, and the CSS classes (`.adm-panel`, `.cap-*`), some still named after Captions.
- Compatibility is with the plugin API, not Sanjuro's version: Sanjuro has no numbered releases.

### The directory

- An author adds `plugins/<name>.json` once, in a reviewed pull request. New releases need none.
- **A workflow builds `index.json`** when the list changes and every hour. It looks at each repository's releases, reads each
  zip's `plugin.json`, runs `flask plugins check`, and writes, for each plugin, the newest version for each API major: address, SHA-256,
  size, date, notes and its `plugin.json`, with the approval list. It also carries `blocked` and `notices`, and which plugins a new server suggests.
- Published with GitHub Pages; `SANJURO_PLUGIN_DIRECTORY` points a server elsewhere. A server makes **one conditional
  request** instead of one to GitHub per plugin, which would run into its hourly limit.
- **When a server asks**, by itself: while it's being set up, when an admin opens **Installed** or **Browse** and its
  copy is over a day old, and once a day only if a plugin from outside is installed. The page
  shows the copy it has at once and never waits. The copy is kept in the data folder, so browsing works offline, with
  the date it's from. Nothing about the server is sent.
  A switch on **Browse** turns this off; then it asks only when an admin presses **Check for updates**.

### On the server

- Code goes in `DATA_DIR/plugin-code/<name>/<version>-<hash>/`, with a file that names the version to load, apart from the plugin's data in `DATA_DIR/plugins/<name>/`. The
  registry looks there, and in the folders `SANJURO_PLUGIN_PATH` names, for working on a plugin from its own checkout under
  `bin/dev`. The previous version's code is kept until the next update.
- **Installing is a run** (`runs.py`), with progress on the page:
  1. Download, check the size and SHA-256, and unpack into a new folder (refusing links, absolute paths, `..` and
     anything over a size limit).
  2. Load it in a separate process. If that fails, nothing has changed, and the page says why.
  3. Run its migrations there, record it, and reload.
  4. Its libraries, if any, download afterwards in the background, into its own folder. Until they're here it's on but
     says it's waiting for them, as Captions already does when its libraries are missing. So 230 MB never holds up the
     setup, and a failed download is tried again.
- **Reloading, not restarting.** The web server gets gunicorn's reload signal (`HUP`): a new worker starts and the old one
  finishes what it's sending, for up to 30 seconds. Tried on 2026-12-25 with our worker settings and a small test app: an
  8-second stream arrived whole, and none of 40 requests during the reload failed. A longer stream is cut when the 30
  seconds are up and the player has to ask again; that needs testing on real players. The background process ends once
  no scan, edit or backup is running, and `docker/supervise.py` starts it again. Under `bin/dev`, the page says to
  restart.
- **Libraries are only for a plugin's own programs** (`children`), never the server's processes, so two plugins can't need
  different versions of one. This fits Captions, whose transcriber is already a program of its own. `pip` installs only
  ready-made wheels, checked against the hashes.
  Built on 2026-12-26 as a service of background work (`sanjuro/plugin_host/libraries.py`), into
  `DATA_DIR/plugin-libraries/<name>/`. The plugin says what they're for in its manifest (`libraries`), which is approved with the
  rest; its queues wait until they're here. A `requirements.txt` with anything but exact versions and hashes is refused.
- **Updating** is the same run: the plugin is turned off while its migrations run, in one transaction, then the server
  reloads. If they fail, the old version is turned back on. After they succeed there's no going back except a backup, as
  with Sanjuro. A version that needs more access asks for approval first (`reapprove`, as now).
- **Uninstalling** also deletes the code. For a plugin whose code is gone, the tables recorded when it was installed are
  dropped.

### States

Added to on, off and needs approving:

| State | When | Manage offers |
|---|---|---|
| Missing | installed, but its code isn't here | **Download again** (from step 2), **Uninstall…** |
| Not compatible | made for another plugin API | **Update** if there's one, **Uninstall…** |
| Failed | couldn't be loaded | why, **Update**, **Uninstall…** |
| Blocked | the directory blocked this version | why, **Update**, **Uninstall…** |

In each the plugin is off, its data is kept, and the server starts. Its label and tables are recorded when it's installed and at
each start, so it can be shown and uninstalled without its code. Only its own code can write its part of a backup, so **Backup &
restore** says it's not included; a restore keeps it, with its tables emptied.

### Trust

A plugin is Python running in the server. The authorizer keeps honest code to what it said, and stops nothing that means
harm. So the install dialog says, for one from outside: who publishes it, that it can do anything Sanjuro can, and that
being listed isn't a review of every release. Ours are marked **By SanjuroTV**, the name of our GitHub organization. Only admins install, and only from the
directory; a zip can be installed with `flask plugins install <file>`, for authors.

### New servers: a step in the welcome flow

After **Who can join** and before the intro, for a new library: **Add some features**. A mockup comes first, in the
welcome cards' look.

- **What it offers:** the plugins the directory suggests for new servers (its `suggested.json`), ours only, at most six, in
  its order: a box to tick, the name and one line. Nothing about which they are is in Sanjuro, so changing them needs no
  release. We start with two, Lookups and Ratings & recommendations: neither reads the video files or runs other
  programs. When there are none to suggest, there's no such step.
- **Before you install**, a step of its own for the ticked ones, says what each can do: the notable part in plain words (goes
  online, changes videos' details, reads what people watch…), and **Everything it uses**, which opens the approval list.
  Sanjuro picks what's notable from what the plugin declares, and writes the headings; the plugin adds a line to each
  (`Plugin.in_short`). **Approve and install** starts it; **Back** keeps what was ticked. **Skip for now** is on the first step.
- **Changing the library is declared** (`Plugin.writes`, plugin API 1.1). Until now a plugin could change videos' details
  or subtitles without its approval list saying so. Now it's refused.
- **Ticked to begin with:** Lookups and Ratings & recommendations, so a new server still ends up as it does today unless
  someone chooses otherwise. Lookups calls no outside service by itself until **Automatic lookups** is turned on.
- **Installing** shows progress on the same card, all of them as one run with one reload. One that fails is named and
  doesn't stop the others or the setup.
- **The first scan waits for this step**, because the background process can't reload during a scan, which can take an hour
  on a large library. The plugins themselves are small, so it's a matter of seconds. Today the scan starts when the account is
  made or **Who can join** is answered; it would start once every process has loaded the plugins, or at **Skip**.
- **Without internet**, or when the directory doesn't answer within a few seconds, it says so, and offers **Try again** and
  **Continue without**. The list is asked for as soon as the admin account exists, so it's usually here by this step.
- The intro then points to **Library → Plugins** for more.
- **A restore has no such step:** the backup says which plugins it had (Backups, below).
- **Databases of new servers:** the first migration recorded Lookups and Ratings as installed. Each leaves it as it leaves the
  image, in step 8, so a new server starts without it and the step offers it. A server that's already set up has run that
  migration, so nothing changes there. (A second migration that took the rows away again was the first idea; the maintainer
  wants no migrations that only serve old databases.)

### Pages

**Plugins** gets two tabs (`page_tabs`): **Installed** and **Browse**. Mockups come before building.

- **Installed** (Manage today) lists only what's installed. "Not installed" goes. A row with a newer version comes
  first and says so ("1.2.0 → 1.3.0") with **Update…**, whose dialog has the release notes and any new access.
  **Update all** covers those that need no new approval. **Background tasks** stays here. With nothing installed, it
  says so and leads to **Browse**.
- **Both tabs** start with how things stand with updates and **Check now**, and have the switch for checking
  automatically below their lists. The **Installed** tab has the number of updates.
- **Browse** (`/admin/plugins/browse`) lists the directory: a search box, then 24 to a page with **Previous** and **Next**,
  in alphabetical order. Each has its name, publisher, description and version, and **Install…**, **Installed** or **Not
  compatible**. One with a newer version has a badge, and is updated on **Installed**.
  Search and page are in the address, so both work without script. When the directory can't be reached and there's no copy, it
  says so and offers **Try again**.
- **Sizes:** one list at every size, a row for each plugin, with its button at the row's end. On phones **Install…** is
  under the text at full width, and dialogs are sheets. Every target is 44 px and nothing needs hover.
- `flask plugins` gains `browse`, `update [NAME]`, `pack` and `check`.

Updates are never installed by themselves: Manage and the Overview say there's one.

### Backups

A backup's manifest already has each plugin's version and state; it gains where the plugin came from. Before restoring, plugins
the backup has and this server doesn't are downloaded, at the backup's version or newer. The welcome flow's review lists them
with what they use, and **Restore** approves them. If one can't be downloaded, the review says its data will be left out before
**Restore** is pressed, with **Try again**: on a new server that now includes ratings.

## Order of work

Each step is a pull request and works by itself. Plugins stay in the image until step 8, so a server never lacks one it
can't download.

- [x] **1. Survive a plugin that's gone or broken.** Each plugin's migrations have a version table of their own. The states
      Missing, Not compatible and Failed; uninstalling without code. (Blocked comes with step 5.)
- [x] **2. Packages.** `plugin.json`, `pack`, `check`, the loader, `flask plugins install <file>`, the reload. The API as
      major.minor, and what it covers; stylesheets. Tried with `plugin-sample`: installed, replaced at once and uninstalled
      under gunicorn and the supervisor, with none of about 400 requests failing and a slow download arriving whole. A
      process that hasn't loaded the installed version yet keeps the plugin off. Reading more columns of a table now asks
      for approval again.
- [x] **3. The directory.** The index with releases, its workflow, and the server's copy. It's at `v1/index.json`, and changes
      only when what it says does. A release that's bad, or a GitHub that doesn't answer, never takes away a version already
      listed; a blocked one is replaced by the newest that isn't. `suggested.json` there names what new servers offer.
      `flask plugins browse` shows the server's copy, and `--automatic off` is the switch until **Browse** has it. A server
      asks once a day while a plugin from outside is installed; asking during the setup and from **Browse** come with those
      pages. The two repositories have Sanjuro's privacy rules, and a check that they're the same.
- [x] **4. Installed and Browse**, after mockups; installing from the page. The mockups had cards and one list with rows; the
      maintainer chose the list. Installing is a run of its own (`plugin_runs`): it downloads the file, checks its SHA-256
      and that its `plugin.json` is what the dialog showed, installs it and loads it, and **Installed** shows how far it is.
      It and a restore wait for each other. The six in the image are listed in **Browse** too, until step 8. Tried under gunicorn
      with the published list: `plugin-sample` was on in about three seconds, and none of about 570 requests failed.
- [x] **5. Updates**, `blocked` and `notices`. One run updates one plugin or several, and the server reloads once; one that
      fails doesn't stop the others, which is what the welcome step needs too. **Update all…** appears with two or more that need
      no new approval. A blocked version is turned off as soon as the server's list says so, without a restart, and on again if
      it's unblocked. Its code is still loaded at a start, as with any plugin that's off. The Overview has a **Plugins** panel
      only when there's an update or a blocked version. A run now waits up to 15 seconds for background work that's being
      started again, so a second plugin can be installed right after the first. Tried under gunicorn: two updated together in
      about four seconds, and none of about 690 requests failed.
      - [x] Updates stand out: a panel for them at the top of **Installed**, a badge, the number on the tab, **Check now** and
            the switch on both tabs, and no **Update…** in **Browse**.
- [x] **6. Restoring** a backup downloads its plugins. Both reviews (the welcome flow's and **Backup & restore**'s) list those this
      server doesn't have, ticked, with what each uses; unticking one leaves it and its data out. A backup now says each plugin's
      name and the repository it's from, and another publisher's plugin of the same name isn't downloaded for it. The restore's
      first step downloads and tries them all, before anything is replaced: if one can't be had, nothing changes and the
      uploaded backup is kept to try again. They're loaded into the web process for the restore, with their pages off until the server
      reloads right after it. Tried under gunicorn on a new server: two plugins, their pages up three seconds after
      **Restore**, and none of about 310 requests failed. A plugin that's here in an older version than the backup's still
      has to be updated first, and the message says so.
- [x] **7. The welcome step**, after its mockup: choosing, then approving. The first scan waits until the web server and background
      work both say they've loaded the plugins (`reload.everywhere`), or for two minutes. The list is asked for on **Who can join**.
      Plugins now declare what of the library they change. `suggested.json` is empty until step 8, so the step isn't shown yet.
- [x] **8. Move them out**, one pull request each, with its tests and styles:
      Touch-ups first (the smallest), then Intros & credits, Seek previews, Captions (with its libraries), Ratings &
      recommendations, and Lookups. The last two go into `suggested.json` as they're listed, and out of the first
      migration. The last one takes away `sanjuro/plugins/` and "bundled".
      - [x] **Touch-ups**: `plugin-touchups`. `bin/dev test-plugin` runs a plugin's tests on Sanjuro's test server, in its own
            **Check** and in Sanjuro's **Tests**. What the core does with a corrected file is tested here with the example plugin.
      - [x] **Intros & credits**: `plugin-skips`. **Skip intro**, **Skip intros** and counting an episode as watched from its
            credits are the core's, tested here the same way.
      - [x] **Seek previews**: `plugin-previews`. Showing the frames is the player's, so it stays in the core.
      - [x] **Captions**: `plugin-captions`. Its 27 packages are in its `requirements.txt`, no longer in the image; the server
            downloads them once it's on (about 120 MB, 280 MB unpacked).
      - [x] **Ratings & recommendations**: `plugin-ratings`, the first in `suggested.json`, so new servers now show the welcome
            step. What the core does with a plugin's rows, shelves, carousel picks and buttons under a title is tested here with
            the example plugin.
      - [x] **Lookups**: `plugin-lookups`, first in `suggested.json`. `sanjuro/plugins/` and "bundled" are gone, so an admin
            approves every plugin, and a new database has none. Plugin API 1.3 has what it needed: a setting from the server's
            environment, and names for where genres come from (`sources`).

About 4,300 lines of tests go with the six. The core's own tests that use them as examples change to the tests' example
plugin. Each plugin's own workflow runs its tests when it changes, not Sanjuro's
(2026-12-28); for a change to the plugin API, `bin/dev test-plugin` runs them by hand.

Everything is public, so a plugin's workflow checks Sanjuro out for `flask plugins pack` and `check` and to run its tests, and
the directory's does for `check`. Each plugin's repository starts with a fresh history, and with Sanjuro's privacy rules: the
`.cursor/` and `AGENTS.md` of `plugin-sample`, and the step in its **Check** workflow that fails when they differ from Sanjuro's.
Before its first push, its files and commit messages are read against them.

## Table scans and approvals

- **Reading all of `plugins`** once per process and after each change, instead of by the names whose code is
  here. It's how a plugin without code is found. One row per installed plugin: a handful, never the library. The
  alternative was keeping the installed names in a setting too, which can fall out of step. **Approved by the maintainer on
  2026-12-25.**
- **`plugin_runs`** is read by its primary key, or by the unique index on `active`; never whole.
- **Installed** and the **Overview** look for updates in the same file and in what's installed, both in memory, and read the
  `plugin.json` of each plugin that has one.
- **Browse** reads no table for the list: the index is a file, held in memory, and searched and paged there. It's one entry per
  listed plugin, with a limit of 5 MB. Installed versions come from memory.

## Decided on 2026-12-25

- No plugin ships with Sanjuro; a new server offers them in the welcome flow.
- Lookups and Ratings & recommendations are ticked to begin with there.
- The plugins' repositories, the directory and Sanjuro are public.
- A plugin may have a stylesheet of its own.
- Captions' libraries download when it's installed.
- Reading all of `plugins` is fine (above).
- Servers ask the directory for its list by themselves, with a switch that turns it off.
- Nothing is built for servers set up before this: plugins' revisions aren't moved to their own tables, and plugins that
  leave the image aren't downloaded for them.
