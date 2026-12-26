# Profile preferences

A profile's preferences live in one store that the core and plugins both use, and the web and the API both read
and write through one interface. A new **Preferences** page, for the profile that's watching, sets the default
subtitle language. The player starts each video from the preferences. A subtitle track picked in the player
lasts for that video only. Status: **built**.

## Decisions (maintainer, 2026-12-11)

- **One preference store, for the core and plugins.** The API reads and writes it as the web does.
- **Every profile preference is in the store and changes through one interface.** That includes
  `profiles.autoplay_next` and `profiles.history_paused`, which move out of their columns, and **Skip intros**.
  The migration's read of every row of `profiles` is approved (see Table scans and approvals).
- **Preferences are the profile's, not the account's.** Only the watching profile's preferences can be changed:
  changing another profile's means switching to it.
- **The Preferences page has one preference for now: the default subtitle language.** It changes only there.
  The page will gather more over time.
- **Subtitles on or off is a preference too, set only from the watch page.** The CC button (and the `c` key, and
  Off in the subtitles panel) turns them on or off and saves that for the profile, as **Autoplay next** does.
- **Autoplay next and Skip intros stay on the watch page alone.** Neither is on the Preferences page.
- **A video with nothing in the default language starts with subtitles off.** Turning CC on there shows the
  video's first track. The subtitles panel still offers the others. The default language never changes.
- **A subtitle track picked in the player lasts until another video is opened.** Reloading the page keeps it. The next
  video, Up next's included, starts from the preferences again.
- **The default spoken language is put off** (`docs/deferred-decisions.md`): only Safari can switch a file's audio
  track from a page.
- **The Apple TV app is removed** (`tvos/`). It wasn't really usable, and its design needs another look.
- **The API is developed as if other clients use it.** Removing the app changes nothing there: every viewer
  feature gets its endpoint, `docs/api.md` keeps up, and v1's existing endpoints keep working.

## What this replaces

Earlier the same day, a change that was never committed made the subtitles the profile's (`profiles.subtitles`,
migration `0051`, `PUT /me/subtitles`, `subtitles_choice` on the watch page) and saved whatever track the player
last showed. That broke in an ordinary case. Pick English, open a video with only German subtitles (German comes
on as the fallback), turn subtitles off and on again, and the profile saves German. This plan replaces that
change. `0051` is rewritten, since it was never committed, and `PUT /me/subtitles` and `subtitles_choice` go.

## Design

### The store (`sanjuro/prefs.py`)

- **Rows:** `profile_prefs (profile_id, key, value)`, the table plugins already use, whose primary key is
  `(profile_id, key)`. `value` is JSON. Only values that differ from the default are kept, so going back to the
  default deletes the row.
- **Keys:** `core.<name>` for the core's and `<plugin>.<name>` for a plugin's, as today. `core` is reserved and
  can't be a plugin's name.
- **Definitions:** each preference is declared once, as a `Pref(key, kind, default, label, hint, choices, page)`.
  The kinds are `switch` (true or false), `choice` (one of `choices`) and `language` (a two-letter code from
  `subtitles.LANGUAGE_CHOICES`, or one of `choices`). `page` says whether the Preferences page shows it; the
  others are set where they're used (the watch page). The core declares its own in `prefs.py`. A plugin declares
  its own in its manifest (`prefs=(Pref(...),)`, from `sanjuro.plugin_api`), named without its prefix, which the
  host adds.
- **Reading:** `prefs.of(db, profile_id)` returns every preference with its value or its default, in one
  statement (`WHERE profile_id = ?`, the primary key's leading column). It's read once per request and kept on
  `g`. A plugin's preferences are there only while the plugin is enabled.
- **Writing:** `prefs.save(db, profile_id, {key: value})` checks each value against its definition. It saves
  those that pass and returns `{key: why}` for those that don't, the shape autosave already expects
  (`web.util.saved`). An undeclared key, or one of a disabled plugin, is refused.
- **One interface:** everything that changes a profile's preference goes through `prefs.save`, always for the
  profile that's watching (`g.profile`). The web's one route is `POST /preferences`: the page's form, and the
  player's switches with `X-Fragment`, one key at a time. The API's is `PATCH /me/preferences`. The account
  form's `autoplay` action, the `subtitles` action and Skip intros' own route (`/skip-intros`) go. The API's
  `PUT /me/autoplay` and `PUT /me/skip-intros` stay, since v1 doesn't break, as shorthands that call
  `prefs.save` with their one key; `docs/api.md` points to `PATCH /me/preferences` for new clients.
- **Plugins:** `ctx.prefs.get/set` keep working for a plugin's own keys, now through the definitions, with the
  typed value instead of a string. Skip intros (`skips.intros`) is declared with `page=False`; its
  `"true"` is already valid JSON for `true`, so its rows don't change. Uninstalling a plugin deletes its keys,
  as today (`ix_profile_prefs_key`).
- **Backup:** `profile_prefs` is already in the backup (`users.json`, each profile's `prefs`), so the core's
  preferences go with it. A restore drops values that don't fit their definition, and keeps a disabled or
  missing plugin's rows as it does today. An older backup's `autoplay_next` and `history_paused` (on each
  profile, and on the account for backups from before profiles) become the store's keys.

### The preferences

| Key | Kind | Default | Set from |
| --- | --- | --- | --- |
| `core.subtitle_language` | language, or `device` | `device`: the request's `Accept-Language` | the Preferences page |
| `core.subtitles` | switch | on | the watch page: CC, `c`, Off |
| `core.autoplay_next` | switch | on | the watch page: **Autoplay next** |
| `core.history_paused` | switch | off | nothing yet: no page or endpoint sets it today; `save_progress` reads it |
| `skips.intros` | switch | off | the watch page: **Skip intros**, while Intros & credits is on |

### Picking the track (`prefs.start_subtitle`)

The server picks once, for every client: `start_subtitle(prefs, tracks, accept_languages)` returns a track's
name or `None`.

- None while `core.subtitles` is off.
- Otherwise the first track in the default subtitle language, a real one before an auto-generated one. With
  `device`, the first of the request's languages that has a track.
- When nothing matches, none. A video's tracks in other languages never come on by themselves.

The web's watch page passes it to the player as `data-start-subtitle`. The browser's own controls, without
JavaScript, use it for their `default` track. The API's watch page returns it as `start_subtitle`, beside
`default_subtitle` (the default language's track, on or off, which the panel marks Default) and `preferences`
(the profile's values, by key).

### The player (`player.js`)

- **At load** it turns on `data-start-subtitle`, unless this video already has a choice in the tab's session
  storage (below).
- **Picking a track** in the subtitles panel shows it for this video and posts nothing.
- **CC, `c` and Off** turn subtitles off or on and save `core.subtitles` through `POST /preferences`, as
  **Autoplay next** does. Turning them on shows the track picked for this video, else the default language's,
  else the video's first track. That last case is a video with nothing in the default language: it started
  with subtitles off while `core.subtitles` was on, so turning them on there saves nothing new.
- **This video's choice** is kept in `sessionStorage` (`sanjuro.viewing`: `{video, subtitle}`, one entry), so a
  reload keeps it. Opening another video replaces the entry, so it starts from the preferences. A new tab starts
  from the preferences too.
- **The subtitles panel** marks the default language's track "Default" and ends with the line "Picking a
  language here is for this video. Your default is in **Preferences**", linking to the page.
- **Old storage:** the `subs` value already saved in browsers' `localStorage` is deleted the first time a page
  loads.

### The Preferences page (`/preferences`)

A page for viewers, for the profile that's watching. Mockups were kept outside the repo (C1–C5). C1 is the page
on a desktop, C2 on a phone, C3 the account menu, and C4 and C5 the player's subtitles panel.

- **Head:** the profile's avatar and name, "Preferences", and the line "Mari's, on every device. Other profiles
  on {account} have their own." The autosave status sits beside the title.
- **One card, Languages,** with **Subtitle language**: a select, "My device's language" first, then the languages
  A–Z. Its hint: "The track that comes on when subtitles are on. Turn them on or off with **CC** while watching."
- **Plugins:** a plugin's preferences declared with `page=True` would follow, in a card with the plugin's name.
  No bundled plugin declares one.
- **Saving:** as it's changed, `data-autosave` (`autosave.js`), as the settings pages save. Without script,
  a **Save** button at the bottom.
- **Account menu:** **Preferences** is a sliders button at the right end of the menu's first line, beside the
  profile's name, so it adds no row. It's a 44 px target, labelled "Preferences" (`aria-label`, and `title` for
  a tooltip on desktops), and it's in the menu's keyboard order after the name. It names the page, not what's
  on it, since the page will gather more. The **Library** item has the same sliders icon, so one of the two
  changes: Preferences takes a gear. **Account settings** stays the account's.

### API

- `GET /api/v1/me/preferences` returns `{"preferences": [{"key", "label", "hint", "kind", "choices", "default",
  "value", "page"}]}`, everything a client needs to draw the page itself. `choices` is `[{"value", "label"}]`.
- `PATCH /api/v1/me/preferences` takes `{"values": {key: value}}`. It saves those that pass and returns
  `{"values": {...}, "errors": {key: why}}` (`200`, or `400` when none passed).
- The watch page adds `preferences` and `start_subtitle`, and keeps `autoplay_next` and `skip_intros` as they
  are, read from the store.
- `PUT /me/autoplay` and `PUT /me/skip-intros` stay and save through the store (see One interface).
- `subtitles_choice` and `PUT /me/subtitles` go: they came with the uncommitted change this plan replaces, so
  no release ever had them. `skip_intros_url` goes too: it's the web player's own route, which the API never
  needed.

## Layout

The Preferences page is a viewer's page, so the full rule applies. It uses `.button`, not the Library's
`.md-btn`, and the viewer's look (Figtree, `--e-*`).

- **Desktop (1280 px and up):** one card, at most 720 px wide and centered. Each row has its label and hint on
  the left and its select on the right, 300 px wide.
- **Tablet, landscape and portrait (768–1194 px):** the same layout. The column is as wide as the window allows,
  up to 720 px.
- **Phones (760 px and below):** the select drops under its label at full width. The bottom tab bar stays, and
  the page leaves room for it.
- **Touch:** the select is 48 px tall, and the menu's button 44 px. Nothing needs hover: the button's name is its
  `aria-label`, and the tooltip is extra.
- **The player's panel** keeps its width. The new line wraps, and its link is a 44 px target.

## Reads

| What | Statement | Index |
| --- | --- | --- |
| A profile's preferences, once per request | `profile_prefs WHERE profile_id = ?` | primary key `(profile_id, key)`, its leading column |
| Saving | `profile_prefs` by `(profile_id, key)`, insert, update or delete | primary key |
| The tracks | `subtitle_tracks WHERE fingerprint = ?`, already read | none added |

The watch page's statement count grows by one at most, the preferences read, and only if nothing earlier in the
request read them. The skips plugin's own read of its preference goes, since it's in the same read.
`test_pages_read_their_cards_in_bulk` keeps its counts.

## Table scans and approvals

- **Moving `autoplay_next` and `history_paused` into the store:** the migration reads every row of `profiles`,
  once, and writes a `profile_prefs` row for each profile whose value differs from the default. Approved by the
  maintainer on 2026-12-11, so every profile preference is in one place. `profiles` holds at most five rows per
  account. The columns are dropped in the same migration.
- Nothing else reads a whole table.

## Tasks

- [x] Remove the Apple TV app (`tvos/`) and what pointed at it: `AGENTS.md`, `README.md`, `bin/render-artwork`,
      `artwork/mark.svg`, `.gitignore`, `docs/api.md` and docstrings.
- [x] `prefs.py`: definitions, `of`, `save`, the `core` prefix reserved; the core's preferences.
- [x] Plugins: `Pref` in `plugin_api`, `prefs=` in the manifest, `ctx.prefs` through the definitions; Skip intros
      declared (`page=False`).
- [x] Rewrite migration `0051`: drop `profiles.subtitles`; move `autoplay_next` and `history_paused` into
      `profile_prefs` and drop their columns. Everything that read them (`writes.py`, the watch page,
      `auth/profiles.py`, backup and restore) reads the store.
- [x] `prefs.start_subtitle` and `prefs.default_subtitle`.
- [x] One route on the web (`POST /preferences`) for the page and the player's switches; the account form's
      `autoplay` and `subtitles` actions and Skip intros' route removed.
- [x] The watch page: `data-start-subtitle`, the native `default`, the API's `start_subtitle` and `preferences`;
      `subtitles_choice` and `skip_intros_url` removed.
- [x] `player.js`: start from the server's pick or this video's session entry; picking a track posts nothing;
      CC, `c` and Off save `core.subtitles`; Autoplay next and Skip intros post to `/preferences`; the old `subs`
      deleted from storage; the panel's line and Default mark.
- [x] The Preferences page and the account menu's button.
- [x] API: `GET` and `PATCH /me/preferences`; `PUT /me/autoplay` and `PUT /me/skip-intros` through the store;
      `PUT /me/subtitles` removed.
- [x] Backup: restore checks values against their definitions, and turns an older backup's `autoplay_next` and
      `history_paused` into the store's keys.
- [x] Docs: `docs/api.md` and `docs/plugins.md` (declaring preferences).
- [x] Tests: `start_subtitle` for each case (the German-only video, the device's language, a real track before an
      auto-generated one, off); picking a track posts nothing, CC saves on and off; the page saves and refuses,
      and only for the watching profile; a plugin's preferences come and go with the plugin; a backup carries
      them, an older backup's columns become keys; the API's `GET` and `PATCH`; the statement counts.
