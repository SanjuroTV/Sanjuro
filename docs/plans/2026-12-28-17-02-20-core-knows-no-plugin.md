# Sanjuro knows no plugin

Sanjuro sets an API, and plugins follow it. It shouldn't know that any particular plugin exists: not its name, its
settings, its data or its tests. The plugins moved to repositories of their own (`2026-12-25-16-17-53-external-plugins.md`),
but some knowledge of them stayed behind. This removes it, and changes the API where the API caused it.

Status: **proposed**. Nothing is built.

## What Sanjuro still knows (checked 2026-12-28)

| Where | What it knows | Why it's there |
|---|---|---|
| The player | Saves **Skip intros** as `skips.intros`, a preference of Intros & credits | The button and its switch are Sanjuro's, but the preference is the plugin's |
| The watch page's data | Sets `imdb_id` to `null` before Lookups may fill it in | Plugins write straight into Sanjuro's own data |
| Restoring a backup | Reads the captions' old window, and has notes about Lookups' keys and old ratings | Backups from before plugins had parts of their own |
| Making a backup | Writes an empty `api_keys.json`, where Lookups' keys were | The same |
| Permissions | `library.scan` is described by "the caption queue" | Written when captions had the only queue |
| `app.css` | A section headed as the Captions pages' | Some of its classes are now part of the API; the rest may be unused |
| Comments and docs | Name our plugins as examples, in about twenty files of `sanjuro/`, `AGENTS.md`, `docs/plugins.md` and `docs/api.md` | They were built in |

The first two come from the API itself, so cleaning up the lines isn't enough: the next plugin would bring them back.

## Three rules

1. **What Sanjuro does is Sanjuro's; what a plugin finds out is the plugin's.** When Sanjuro draws a button and acts on
   it, its setting belongs to Sanjuro too. A plugin only supplies the data.
2. **What a plugin adds stays under its own name.** Sanjuro passes it along without looking inside, and a plugin can't
   replace anything of Sanjuro's or of another plugin's.
3. **A plugin's part of a backup is read only by that plugin.**

## Design

### Skip intros

Any plugin can already say where an intro is (`provides["segments"]`), and Sanjuro's player already offers to skip it.
Only the preference is in the wrong place.

- It becomes Sanjuro's: `core.skip_intros`, a switch, off by default, beside `core.autoplay_next`.
- The player shows its switch for an episode while an enabled plugin provides segments, whichever plugin that is. It
  looks and works as it does today.
- Intros & credits drops its preference, its part of the watch page's data and `PUT /api/v1/me/skip-intros`. Apps use
  `PATCH /api/v1/me/preferences`, as for every other preference.
- The API's watch page keeps `segments`. `skip_intros` goes: the value is in `preferences`, as `core.skip_intros`.

### What plugins add to a page

Today `page_data` merges a plugin's keys into the page's data, and even into the video's or the series' card. A plugin
can replace a key of Sanjuro's, and two plugins can collide.

Instead, what a plugin returns goes under `plugins`, by the plugin's name:

```json
{"video": {"id": "…", "title": "…"}, "plugins": {"example": {"stars": 4}}}
```

- Sanjuro reserves nothing and never reads inside `plugins`. `imdb_id` leaves the card; Lookups' part has it.
- An app that wants a plugin's data looks for that plugin's name, and finds nothing when it's off.
- A plugin's buttons under the title still get the page's data, and find their own part in it by name.
- `docs/api.md` describes `plugins` in general. What each plugin puts there is described in its own repository.

### Backups

Sanjuro only reads its own parts. The branches for the old window, keys and ratings are removed, not moved:
restoring already refuses backups made before 2026-12-25, so nothing that reaches them can be restored. The empty
`api_keys` part goes from new backups. Its name stays known, so backups that have it still restore.

### The rest

- **Permissions:** "the caption queue" becomes "background queues".
- **`app.css`:** keep the classes the API lists, under a heading that says what they are; remove what nothing uses, after
  checking Sanjuro and all six plugins.
- **Comments and docs:** say what a part of the API is for ("a plugin that knows where the intro is"), not who uses it.
  What `AGENTS.md` says about running each plugin moves to that plugin's repository. The README may still say which
  plugins exist, as a page for people choosing what to install. Older plans stay as they were.

## The plugin API becomes 2.0

Moving `page_data`'s keys and removing `skip_intros` would break plugins made for 1.x, so by the API's own rule the major
goes up. A server with 2.0 turns a 1.x plugin off, keeps its data, and says why, until it's updated.

All six plugins need a release for 2.0:

| Plugin | What changes |
|---|---|
| Intros & credits | Drops the preference, its page data and its route |
| Ratings & recommendations | Its buttons read `plugins.ratings` |
| Lookups | Its `imdb_id` is in `plugins.lookups` |
| Captions, Seek previews, Touch-ups | Only the API version they ask for |

**The other way** is 1.4: keep merging, and add `plugins` beside it. Only two or three plugins would need a release, but
Sanjuro would keep the behavior this plan is about, for plugins nobody has written. With one server and six plugins, all
ours, this is the cheapest time to break it.

## The server that runs today

- Nobody there has turned **Skip intros** on (checked 2026-12-28), so there's no preference to convert, and no migration.
- After the deploy, its six plugins are off until they're updated, so their releases come first and both happen in one
  visit. The rehearsal checks that a plugin that's off for its API can be updated from **Installed**.

## Keeping it this way

A test fails when Sanjuro's player or templates save or read a preference that isn't `core.`, and another when a
plugin's `page_data` ends up anywhere but under its name. Names in comments are left to review: a test that looks for
them would need a list of our plugins, which is what this removes.

## Table scans and approvals

None. No query is added; `core.skip_intros` is read with the profile's other preferences, by their primary key.

## Order of work

- [ ] **1. What needs no API change:** backups, the permission's text, `app.css`, comments and docs.
- [ ] **2. API 2.0:** `core.skip_intros`, `plugins` in the page data, the tests above, `docs/plugins.md` and `docs/api.md`.
      The example plugin in `tests/` follows it.
- [ ] **3. The six plugins,** a pull request and a release each, once 2 is on master. Until then a server with 1.3 keeps
      using the versions it has.
- [ ] **4. Rehearse** on a copy of the server's database, then deploy and update the six plugins when asked.

## To decide

1. **2.0, or 1.4 with both ways.** Proposed: 2.0.
2. **The README naming our plugins.** Proposed: keep it there, and nowhere else.
