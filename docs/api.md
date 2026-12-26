# Sanjuro API, version 1

The JSON API under `/api/v1/`, for clients other than the web. It returns what the web's browse pages show, read
the same way (`sanjuro/web/pages/`), so a page and its endpoint always agree. Watching only: no editing, no
administration, no sign-up.

## Signing in

- `GET /api/v1/server`, no sign-in: `{"app": "sanjuro", "api": 1, "outage": null, "setup": false}`. Anything else at an address
  isn't Sanjuro. While an admin has taken the server offline, `outage` is `{"message", "since"}` (the message may
  be empty), and it still answers. `setup` is true on a new server until it has been set up
  in a browser, at its address; the rest of the API answers `503 setup` until then.
- `POST /api/v1/session` with `{"identifier": email, "password"}` (JSON or a form): `{"token", "user": {"name",
  "email", "username"}, "profile"}`. An account signs in with its email, nothing else. `name` is how the account is
  shown, its first profile's name (profile names are unique across the server); `username` is the same, kept for
  older clients. Wrong credentials are `401 invalid`, missing ones `400 missing`.
  Ten tries a minute per address, then `429`. `profile` is who's watching with this token (see Profiles): the
  account's profile when it has only one, else `null`.
- Send the token on every other request as `Authorization: Bearer <token>`. It's a session like a browser's: it
  lasts while it's used (30 days idle by default), shows among your account's devices, and ends on sign-out,
  "sign out everywhere", or a password reset. The API ignores cookies and needs no CSRF token.
- `DELETE /api/v1/session` ends the token's session: `204`.
- The same token signs in the web's media, subtitle and image URLs that the data names (`/media/<id>`,
  `/subtitles/<id>/<name>`, `/thumb/<id>`…). A player that can't send headers can send it as the
  `sanjuro_session` cookie instead.

## Profiles

An account has one to five profiles, the people watching on it. What someone watches and keeps (resume points,
history, My List, playlists, preferences) is their profile's. A token is on one profile at a time; until it is, every
endpoint but these, signing in and out, and `/server` answers `409 profile_required`.

- `GET /api/v1/profiles`: `{"profiles": [{"id", "name", "color", "picture"}], "current"}`, the account's profiles in
  the order they were made (the first is the account's own), and the id of the one this token is on, or `null`.
  `color` is `#rrggbb`; `picture` is an image path to fetch with the token (a 512 px square JPEG), or `null` for
  the profile's first letter on its color.
- `PUT /api/v1/session/profile` with `{"profile": id}`: `{"profile"}`, and this token watches as it from now on.
  Another account's profile is a `404`. Picking again switches.

Profiles are added, renamed and deleted on the web. A token whose profile is deleted goes back to having none.

## Preferences

A profile's preferences, the core's and enabled plugins', are kept in one place and changed one way. Only the
profile watching can change its own.

- `GET /api/v1/me/preferences`: `{"preferences": [{"key", "label", "hint", "kind", "choices", "default", "value",
  "page", "plugin"}]}`. `kind` is `switch` (`true` or `false`), `choice` (one of `choices`, `[{"value",
  "label"}]`) or `language` (one of `choices` too: a two-letter code, or `device` for the device's own languages, from `Accept-Language`). `page`: the
  web shows it on its Preferences page; the others are changed where they're used (the player). `plugin`: the
  plugin it belongs to, or `null` for the core's. Keys today: `core.subtitle_language` (on the page),
  `core.subtitles` (subtitles on or off: the player's CC), `core.autoplay_next`, `core.history_paused`,
  `core.posters` (on the page, on by default: movie and series cards as posters), `core.theme` (on the page: `system`, the
  default, for the device's own setting, `light` or `dark`), and with
  Intros & credits on, `skips.intros`. Keys you don't know: ignore them.
- `PATCH /api/v1/me/preferences` with `{"values": {key: value}}`: `{"values", "errors"}`, the values saved and why
  each other was refused (`{key: why}`). `400` when none was saved. A key of a plugin that's off is refused.
- A language picked in the player is for that video only: don't save it. Turning subtitles on or off is
  `core.subtitles`.

## About

Sanjuro's version, and the licenses of what it's made with. For every account, with or without a profile picked.

- `GET /api/v1/about`: `{"name", "version", "license"}`.
- `GET /api/v1/about/license`: `{"license", "text"}`, Sanjuro's own license in full.
- `GET /api/v1/about/core-licenses`: `{"families": [{"key", "label", "count"}], "software": [item]}`. Each item has its
  group's key in `family`.
- `GET /api/v1/about/plugin-licenses`: `{"plugins": [{"name", "label", "version", "license", "license_url",
  "with_sanjuro", "uses": [item]}]}`, the installed plugins that say anything about licenses. `with_sanjuro`: it came
  with Sanjuro, under the same license.
- An item is `{"owner", "key", "name", "version", "license", "what", "about", "url", "license_url"}`: `what` it's for,
  `about` the credit to show. `owner` is `core`, or the plugin's `name`. Any but `owner`, `key`, `name` and `license`
  can be empty.
- `GET /api/v1/about/license-text/<owner>/<key>`: `{"name", "license", "url", "license_url", "text"}`, one item's license
  in full; without `/<key>`, the plugin's own. Fetch one when it's opened: some are over 300 KB. `text` is empty when the
  software came without a copy; `404` for what isn't listed.

## Errors

`{"error": code, "message"}` with the status: `400 bad_request` or `missing`, `401 signed_out` (no token, or
one that has ended: sign in again), `403 no_access` (the account can't watch, or can't keep a My List), `404`,
`409 profile_required` (pick a profile first), `429`, `503 restoring` (a backup is being restored: try again
after `Retry-After` seconds; everyone is signed out when it's done), `503 outage` (an admin has taken the server
offline; `message` is theirs, or a default when they left none: show it, and try again after `Retry-After` seconds.
Admins' tokens still get answers, and signing in still works), `503 setup` (a new server that isn't set up yet). A private collection, a hidden video or an unlisted series is a `404`, as on the web.

## Paging

A list or row that continues has `next`, a cursor: pass it back as `?after=` to the same list (or the row's
`more` endpoint) for what follows. `null` at the end. A cursor that doesn't fit its list is a `404`.

## Cards

Every list holds cards. Ids are public ids, the ones in the web's URLs; image values are paths on the server.

**Video** (a movie, an episode, or another video):

```json
{"id": "37fq", "kind": "movie", "title": "Seven Samurai", "year": 1954, "duration_s": 12420.0,
 "episode": null,
 "image": {"still": "/thumb/37fq", "wide": "/thumb/37fq?size=wide", "poster": "/thumb/37fq/poster?v=1a2b3c4d"},
 "shape": "poster",
 "progress": {"position_s": 60.0, "completed": false, "times_finished": 0},
 "saved": true, "series_saved": false, "set": null}
```

`episode` is `{"series", "series_title", "series_listed", "season", "number"}` for an episode, `progress` is
`null` when not started (`completed`: finished, and not partway through again; `times_finished`: how many times it's
been finished, above 0 being watched, which stays true while it's watched again), `saved` says it's in My List, `series_saved` that an episode's series is. `set` is
`{"id", "title", "saved"}` for a video (kind `video`) in a visible set, else `null` (`saved`: the set is in My
List, so a + can offer the set or the video, as an episode's offers its series): a set is a library collection whose
videos leave the Videos lists (Home's Videos row among them), so they're reached through the set. Movie rows on
Movies add `"genres": [...]`; a carousel's cards and a video's own page add `"description"`; a row in
Continue watching adds `"context"`, the `in` it opens in, and `"next"`: `"episode"` or `"set"` when the card is the episode
or set video after one they finished, to play from the start (`progress` is then usually `null`; show "Next episode" or
"Next in set"), else `null`.

`shape` is `"poster"` or `"still"`: how the web shows the card. It's `"poster"` only for a movie, when the profile
shows posters (`core.posters`, below) and the row holds movies and series alone; a row never mixes the two, and
**Continue watching**, **My List**, collections' rows and smart collections' rows are always `"still"`, and so
are a carousel's cards, a video's or series' own card on its page, and **Up next**. `image.poster`
is the poster's address when `shape` is `"poster"` and the movie has one, else `null`; a poster-shaped card
without one is drawn from `still` and the title.

**Series**: `{"id", "title", "episodes", "seasons" (numbered seasons with a visible episode; season 0 isn't one), "saved", "started", "times_finished", "image": {"poster", "still", "wide"}}`. `times_finished` is how many times this person has seen the whole series as it is now, the lowest count among its episodes: above 0, the web marks it Watched, and a new episode takes it back to 0. `started` says this person has watched some of it: the web's card picture then opens the episode to resume or play next, while its title still opens the series page. Any image may be
`null`; `still` is the chosen one, else the first episode's. A series card has `shape` too, as a video's: `poster`
is set only when `shape` is `"poster"` and the series has one.

**Collection**: `{"id", "title", "smart", "set", "library", "visibility": "public" | "private", "count", "owner",
"image": {"still", "tiles"}}`. `set` is true for a set (above). `count` is a hand-ordered collection's number of entries (`null` for smart ones),
`owner` someone else's profile name (`null` for yours and the library's), `tiles` up to four pictures of its first
entries.

**Entry** (My List, a hand-ordered collection): `{"kind": "video" | "series" | "collection", "item", "card"}`. A
`collection` entry is a video set in My List, its card a collection card; it opens the set, and playing My List skips it.

## Pages

| Request | Returns |
|---|---|
| `GET /home` | `{"sections": [...], "finding"}` in the library editors' order. Each has `kind`: `continue` (`cards`, `more`: History has more; unfinished movies and videos, and one card per series or set watched lately: the episode watched last while unfinished, else the next one), `watch_later` (My List: `entries`, `collection`, `limit`), `collection` (a library collection's row: `collection` `{"id", "title", "smart", "remove_from"}`, `cards`), `movies` (`cards`), `videos` (`sets`: collection cards for the visible sets, A–Z, at most 12, shown on a line of their own before the videos; `cards`), `series` (series `cards`), and plugins' rows, each with `plugin` (its name), `title`, `anchor` (`{"kind": "video" \| "series", "id", "title"}` the row is about, or null) and `entries` (My List's shape without `item`, at most 12): Ratings & recommendations' `for_you` (what was picked overnight for this person from what they rate and finish) and `because` (up to two, each like the `anchor` they loved or liked). Videos is there with only sets when every video is in one. Kinds you don't know: show a plugin's row by its `title` and `entries`, and skip the rest. `finding` says why Movies or Series is empty for now, `null` otherwise: while the library's first full scan runs, or the first since a restore, `matching` (it's looking for the files of videos that have none, as after a restore) or `looking`. |
| `GET /movies` | `{"showcase": {"featured", "rows", "more", "more_at"}, "finding"}`; `showcase` is `null` with no movies, and `finding` then says why there may be none yet, as on `/home`. `featured` is the day's picks the viewer hasn't started, and can be empty. A row: `{"title", "kind": "collection" \| "all" \| "genre" \| "no_genre", "genre", "order", "collection_id", "collection", "context", "next", "cards"}`. `no_genre` is Everything else: the movies with no genre, which no genre row can show; it's last unless the editors moved it, and absent when every movie has a genre. |
| `GET /movies/more?order=&genre=&no_genre=&after=` | A Recently added, genre or (`no_genre=1`) Everything else row's next six: `{"cards", "next", "context"}`. |
| `GET /movies/collections/<id>/more?after=` | A library collection row's next six. |
| `GET /movies/rows?after=<showcase.more>` | `{"rows", "next"}`: the next six genre rows. |
| `GET /movies/all?order=&after=` | `{"order", "cards", "next"}`. `order`: `newest` (default), `oldest`, `title`, `title_desc`, `added`. |
| `GET /movies/genre/<genre>?order=&after=` | The same, for one genre. |
| `GET /movies/no-genre?order=&after=` | The same, for the movies with no genre (Everything else). |
| `GET /series` | `{"showcase": {"featured", "rows", "more", "more_at"}, "finding"}`, `showcase` `null` and `finding` as on `/movies`. `featured` as on `/movies`. A row: `{"title", "kind": "added" \| "collection" \| "genre" \| "no_genre" \| "unstarted", "genre", "collection_id", "collection", "n", "next", "cards"}`: `genre` is a genre row's name, `no_genre` is Everything else, the series with no genre, and `unstarted` is You haven't started, up to 12 series picked at random each day that this person hasn't started (its `next` is always `null`). A series' genres are those at least half its visible episodes have, else those the most have. `more` is the cursor further genre rows load from, and `more_at` how many rows come before the place they go. |
| `GET /series/more?genre=&no_genre=&after=` | A Recently added, genre or (`no_genre=1`) Everything else row's next six series. |
| `GET /series/rows?after=<showcase.more>` | `{"rows", "next"}`: the next six genre rows. |
| `GET /series/genre/<genre>?after=` | `{"order": "added", "cards", "next"}`: every series with this genre, newest first. |
| `GET /series/no-genre?after=` | The same, for the series with no genre (Everything else). |
| `GET /series/collections/<id>/more?after=` | A library collection row's next six series. |
| `GET /series/all?order=&after=` | `{"order", "cards", "next"}`. `order`: `title` (default), `title_desc`, `added`. |
| `GET /series/<id>?season=` | `{"series", "resume", "seasons", "episodes", "rows", "more"}`. `series` is `{"id", "title", "description", "listed", "saved", "rating", "image", "years", "seasons", "episodes", "seconds", "facts", "poster"}`: `poster` the series' poster for its page, whatever
`core.posters` says (`null` without one), `rating` as a video's (below; there while Ratings & recommendations is on), `image` a series card's, `years` `[first, last]` from its first and last episodes' years (`null` when neither has one), `seasons` the numbered seasons, `episodes` and `seconds` its visible episodes and their running time, `facts` as a video's (below), from its first episode, leaving out fields that differ per episode (director, writer); its genres are the series' own, those whose rows it's in on Series (at least half its visible episodes have each, else those the most have). `resume` is what Play opens, `{"card", "position_s", "play", "state"}`: `state` `resume` (at `position_s`), `next` (the first episode after the one they finished that they haven't seen this time round, as Continue watching offers), `start` (its first episode: not started) or `again` (its first episode: nothing after the one they finished is left to see); `play` is true for all but `resume`. `null` only when it has no episodes. `seasons` lists `{"number", "title"}`; `episodes` is `{"season", "cards", "next"}`: `?season=`'s first 25 episodes (a `404` when it has none), else the resume episode's season, else the first; `next` continues at `/series/<id>/seasons/<n>`. `rows` and `more` are the older shape, a row per season, six seasons at a time: a season row is `{"title", "season", "next", "cards"}`. `shelves` are what plugins show after the seasons, as a video's (below); none for an unlisted series. |
| `GET /series/<id>/seasons/<n>?after=` | `{"season", "cards", "next"}`: a season's episodes, 25 at a time. |
| `GET /series/<id>/seasons?after=<more>` | `{"rows", "next"}`: the next six seasons. |
| `GET /series/<id>/seasons/<n>/more?after=` | A season row's next six episodes. |
| `GET /collections?sort=&after=` | `{"mine": {"cards", "next"} or null, "public"}`: yours (`sort`: `recent` or `title`), then others' public ones. With `after`, the next page of yours. |
| `GET /collections/<id>?after=` | `{"collection": {"id", "title", "description", "smart", "library", "my_list", "visibility", "image": {"wide"}, "remove_from"}, "next", ...}`, then a smart collection's `cards`, `count`, `unit` and `summary` (its rules in words), or a hand-ordered one's `entries`. Without `after`, `resume` is a visible set's video to resume or play next, as on a series (`{"card", "position_s", "play"}`, `play`: start the next one from the beginning), or `null` (not a set, not started, or nothing after the video finished last is left to see: the next is the first they haven't seen this time round, as Continue watching offers). |
| `GET /videos/<id>?in=` | The watch page: `{"video", "facts", "context", "up_next", "up_next_more", "previous", "start", "autoplay_next", "preferences", "segments", "previews", "subtitles", "start_subtitle", "default_subtitle", "chapters", "remove_from", "shelves"}`, plus keys enabled plugins add (Intros & credits: `skip_intros`; Ratings & recommendations: `rating`; ignore ones you don’t know). See below. |
| `GET /videos/<id>/up-next?in=&after=` | `{"cards", "next"}`: Up next's next 25 cards, from `up_next_more` and then each page's `next`, in the same `in`. A `404` when the cursor doesn't fit or the video it continues from has left the context. |

`GET /videos/<id>?in=series:<id>` (or `collection:<id>`, a card's `context`) is a video as it's watched there.
Without `in`, an episode is watched in its series and a video in a set in that set:

- `video`: its card, with `description`, `detail_poster` (a movie's poster for its page, whatever `core.posters`
  says; `null` without one and for other kinds), `imdb_id` (when a metadata lookup matched it on OMDb, else `null`),
  `playable` (whether the file plays in a browser; only library editors
  see one that doesn't) and `media`: `{"container", "video_codec", "audio_codecs", "width", "height",
  "display_width", "display_height"}`, what the scan found in the file, with ffprobe's names
  (`"mov,mp4,m4a,3gp,3g2,mj2"`, `"h264"`, `["aac"]`). `width` and `height` are the stored frame's size;
  `display_width` and `display_height` the size its picture is shown at (`null` when the scan didn't say). A plugin
  may correct a file's shape (Touch-ups' Picture shape): `/media/<id>` then sends the file with a header that says
  so, and `display_*` give the corrected size. Whether a player can play it depends on the device and its
  software, so the server doesn't say: a client asks its own player or judges from `media`. `null` for a file that
  doesn't play.
- `facts`: `[{"key", "label", "values"}]`, the fields shown about it (director, cast…).
- `context`: `{"kind", "label", "param", "id"}` or `null`. Without `in`, an episode is watched in its series.
- `up_next`: up to ten cards that follow it there; `up_next_more`: a cursor for the ones after them
  (`/videos/<id>/up-next`), or `null` when nothing follows; `previous`: the id before it, or `null`.
- `start`: where to resume, in seconds (0 when not started or finished).
- `subtitles`: `[{"name", "label", "srclang", "auto"}]`, real tracks by name, then auto-generated ones
  (`"auto": true`, labelled "English (auto-generated)", named `en.auto.vtt`; a real English track is `en.vtt`).
  Each is WebVTT at `/subtitles/<video id>/<name>`. Show that a track is auto-generated wherever tracks are listed.
- `start_subtitle`: the name of the track to turn on, or `null`. The server picks it from the profile's
  preferences: none while `core.subtitles` is off; else the first track in `core.subtitle_language`, a real one
  before an auto-generated one (with `device`, the first of the request's `Accept-Language` languages that has
  one); none when nothing is in that language. Tracks in other languages never come on by themselves.
- `default_subtitle`: the track in the default language, on or off (`null` when there's none): mark it Default,
  and turn it on when the viewer turns subtitles on, else the video's first track.
- `preferences`: the profile's preferences, `{key: value}` (see Preferences).
- `segments`: `[{"kind": "intro" | "credits", "start", "end"}]`, in seconds and in order: where an enabled plugin
  (Intros & credits) found the episode's opening titles and end credits, or a library editor set them. A
  credits' `end` is `null`: they run to the end. Offer Skip intro from an intro's `start` until a second before
  its `end`, and seek to `end`; with `skip_intros` (the profile's choice, there while Intros & credits is on) skip
  it by itself, once, and offer to watch it. From the credits' `start`, Up next opens with a 10-second countdown
  (when `autoplay_next` is on), and Cancel reads Watch credits. A video counts as watched from the credits'
  `start`, or 92% of the way through, whichever comes first. `[]` for a video not checked yet, for movies, and
  while no plugin provides them. Kinds you don't know: ignore them.
- `previews`: small frames of the video to show while someone scrubs, from an enabled plugin (Seek previews), or
  `null` when there are none yet. `{"width", "height", "every", "columns", "rows", "count", "sheets"}`: `count`
  frames of `width` × `height` px, one every `every` seconds from 0, kept `columns` × `rows` to a sheet (a JPEG of
  `columns × width` by `rows × height`, the last one padded). Frame `i` stands for `i × every` seconds and is at
  column `i % columns`, row `i // columns % rows` of sheet `i // (columns × rows)`; `sheets` are their image paths,
  fetched with the token. For a time `t`, show frame `min(count - 1, round(t / every))`. A sheet's path changes
  when it's made again, so it can be kept.
- `chapters`: `[{"start", "title"}]`, start in seconds, from the file. `[]` when it has fewer than two, so one
  chapter and none look the same.
- `remove_from`: the hand-ordered collection it was opened from, `{"id", "title"}`, when you may take it out.
- `shelves`: what enabled plugins show under the details, each `{"plugin", "key", "title", "entries"}`, `entries`
  as My List's without `item` (at most 12). Ratings & recommendations' `more_like_this` (**More like this**: the
  titles most like it, best first; only with three or more). For a movie or another video, never an episode (its
  series has the shelf); `[]` when there's none. Show a shelf you don't know by its `title` and `entries`.
- `rating`: this person's rating, `{"value": "down" | "up" | "love" | null, "of": "video" | "series", "title"}`. An
  episode is never rated itself: `of` is `series` and `title` the series', and rating it rates the series. `null`
  for a hidden video.

The video itself is `/media/<id>`, with Range requests. A range with an end is sent whole; an open one (`bytes=N-`) gets at most 2 MB, and the player asks for the next. A file a plugin corrects (Touch-ups) is sent with its corrected header in place of its own, so its length can differ from the file's on disk; its ETag changes with the correction.

## What watching changes

| Request | Body | Returns |
|---|---|---|
| `POST /my-list` | `{"video": id}`, `{"series": id}` or `{"collection": id}` (a visible video set), and `"saved": true \| false` (leave it out to turn it over) | `{"saved"}`: what it is now. A save goes first. |
| `POST /rating` | `{"video": id}` or `{"series": id}`, and `"value": "down" \| "up" \| "love" \| null` (Not for me, Like, Love; `null` clears it) | `{"value", "of", "title"}`. A video that's an episode rates its series (`of` says which). Ratings are private; they shape the person's `for_you` and `because` rows, built overnight, and Not for me keeps a title out of their featured carousel. From the Ratings & recommendations plugin: 404 while it's off. |
| `POST /videos/<id>/progress` | `{"position": seconds, "in": the context's param}` | `204`. As the web player: once 10 seconds have played (seeks don't count), then as it plays, on pause, on leaving, and at the end. Past 92% it counts as watched. Nothing is kept while the person's history is paused. |
| `POST /continue/dismiss` | `{"video": id, "in": context}`: a `continue` card whose `next` is set, and its `context` (send it: a set's next video can be an episode of a series the set holds) | `204`. Its series (or set) leaves Continue watching, keeping its history and marks, until something in it is watched again. `404` for a video you can't see. |
| `PATCH /me/preferences` | `{"values": {key: value}}` | `{"values", "errors"}`: see Preferences. |
| `PUT /me/autoplay` | `{"on": true \| false}` | `{"autoplay_next"}`: play the next item when one ends, on every device, for the profile watching. Shorthand for `PATCH /me/preferences` with `core.autoplay_next`. |
| `PUT /me/skip-intros` | `{"on": true \| false}` | `{"skip_intros"}`: skip an episode's intro by itself, on every device, for the profile watching. Shorthand for `PATCH /me/preferences` with `skips.intros`. Intros & credits' (a plugin): `404` while it's off or not installed. |
