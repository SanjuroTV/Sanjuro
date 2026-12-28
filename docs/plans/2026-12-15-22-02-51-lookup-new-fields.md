# Lookups keep more: writers, countries and the certificate

Since 2026-12-28 the code is in the `plugin-lookups` repository, as `sanjuro_lookups`.

Lookups keeps more of what OMDb already sends: a title's writers, its countries and its rating certificate, as
three new fields. The titles already looked up get them from the answers Lookups still has cached, before those
are forgotten. This is the first half of **More like this** (a shelf of titles that share the most people with a
movie or series), which is planned separately and needs these values first. Status: **built**, on its branch.

## Why

OMDb's answer for a title names its writers, countries, languages and certificate, but Lookups keeps only the
director, cast, genres, plot, poster and the first language. Writers are the strongest missing link between
titles: Stephen King connects Carrie, Misery and Dolores Claiborne; the Coens connect Fargo and O Brother; and
Kurosawa's co-writers connect his films beyond the ones Mifune is in. A prototype of **More like this** found a
strong match for 81% of movies with writers and countries, against 59% without them.

The answers are already here, but not for long. Every lookup's answer is kept in `lookup_cache` for 30 days
(`client.CACHE_DAYS`). The first lookups were on 2026-12-01, so the oldest answers expire from 2026-12-31. Read
before then, filling the titles already looked up costs no requests. After that it costs one request per title.

## What the library has (measured 2026-12-15)

On a copy of a real library: nearly all the movies and about 40% of the episodes are
matched on OMDb, and every one of their full answers (`?i=<ref>&plot=full`) is still
in `lookup_cache`.

- **Joint directors are stored as one name.** Some director values name two people
  ("Ethan and Joel Coen", "Bill Hobin, Michael Ross"), and the same pair can
  appear in both orders. None came from a lookup: OMDb's directors are split at their commas, and TVmaze gives no
  directors. They were there before lookups (the JSON import, since replaced by Backup & restore, stored each
  string as one value), and a lookup never replaces a director that isn't empty. No cast value holds two people.
  On a title matched on OMDb they're replaced by OMDb's directors (**Joint names**).
- **Accented names already match.** `fold` makes "Eijirō Tōno" and "Eijiro Tono" the same.

## New fields

OMDb sends, besides what's kept now: Writer, Country, Language (all of them), Rated, Released, Runtime, Awards,
IMDb rating and votes, Metascore, box office, production company.

- **Writer** (multi, browsable). OMDb's "Writer" gives each person's role in brackets ("Stephen King (novel)",
  "Lawrence D. Cohen (screenplay)"). The bracket is dropped and each person is a value. A person listed twice in
  different roles ("Akira Kurosawa (story), Akira Kurosawa (screenplay)") is one value, matched by `fold`.
- **Country** (multi, browsable): "United States", "Japan", "Soviet Union", as OMDb writes them.
- **Rated** (single, browsable): the certificate ("PG-13", "R", "TV-14", "Not Rated"). Nothing uses it yet. A
  profile for children could later use it to filter.
- Not stored (maintainer, 2026-12-15): scores and awards (IMDb rating and votes, Metascore, "Won 3 Oscars"); the
  languages after the first, which stays the spoken language as now; Released and Runtime (the year and the file's
  length are already known); box office, production and website.

### Fields are the core's

A core migration adds `writer`, `country` and `rated` to `fields`, right after `cast`, moving later fields down
one place. They aren't `system`, so an admin can rename or hide them as they can Director (and could delete them, until
2026-12-18: see **More like this**'s plan). Without them,
`meta._set_values` refuses the keys.

- **A field with the key may already exist**, because an admin can create fields with any key. The migration
  takes it over as it is (its label, browsable setting, position and values stay) rather than failing on the
  unique key. If it holds one value (`multi` off), Lookups writes only the first value to it, since `_set_field`
  refuses several values for a single field.
- **A deleted field**: Lookups skips a key that has no field, in its proposals, in `fill_empty` and in the walk,
  rather than failing the job. This also covers restoring a backup made before these fields existed.
- Going down, the migration deletes the three fields only where it created them (it notes which in `settings`,
  `migration.0054.fields`).

## Where the values come from

- `Record` gains `writer`, `country` and `rated`, which OMDb fills for movies and episodes. TVmaze has none of
  them on its show and episode answers (its writers are on a separate crew request per episode). Episodes ask
  TVmaze first and OMDb second, and `find_episode` already reads each episode's full OMDb record. Per field, the
  first provider with a value gives it, as now.
- **`engine.WANTED` stays as it is.** Adding the new fields to it would make every series and movie lookup ask a
  further provider whenever the first lacks them. TVmaze never has them, so every series lookup would cost an OMDb
  request.
- Series are unchanged. A series has no field values of its own (only a description and a spoken language), and
  `SERIES_FIELDS` stays as it is.
- `apply.FIELDS` gains Writer, Country and Rated after Cast. `current_of` and `fetched_of` read and offer them, so
  the comparison page (**Lookup and compare**) shows the new rows. As with the other rows, they're ticked when
  the field is empty here.
- Lookups' Settings: **Writers**, **Countries** and **Certificate** switches beside **Cast**, on by default
  (`DEFAULT_FILL`). A saved setting from before has none of these keys, and `config.load` already falls back to
  `DEFAULT_FILL` for a missing key.

## Recommendations follow

Ratings builds **For you** and **Because you liked** for each profile from what that profile rated and finished,
scoring titles by their shared values. The fields' weights are the same for every profile, and
`recommend._field_weights` gives every browsable field that has no weight of its own 0.5. Without a change, the new fields would count from
the moment they fill: titles that share Rated "R" or Country "United States" would count as alike. So this
change also sets `FIELD_WEIGHTS` to writer 1.2 and country 0.4, and leaves Rated out (it says nothing about
likeness). These are the weights the **More like this** prototype used.

## Filling the titles already looked up

The matched titles won't be looked up again by themselves. A second walk in the lookups queue, **Fill new
fields**, gives them the new fields.

- **The walk**: `Walk("fill", "works", "fill", rows, every="once", version=…, again=True)`. The core's walks go by
  a table's `id`, and `work_sources` has none (its key is `(work_id, provider)`), so it walks `works` as the
  backfill does. For each batch, `rows` reads the batch's `work_sources` by `work_id IN (...)` and the queue's
  jobs for those works. It queues each work that has an OMDb match, isn't queued already and isn't held, with the
  reason **New fields** (`fill`, before **Library**: it costs nothing while the answers are kept, and they're kept
  for 30 days). `again` queues a work whose lookup job has finished. A finished job says **New fields**, with what
  it filled.
- **The queue's order**: a reason's band is its place in the reasons, so adding `fill` before **Library** moves
  **Library** and **Other video** down a band. Lookups' migration `lookups_0003` moves the jobs already waiting to
  their new bands, keeping when they were queued, through a new core call for plugin migrations,
  `plugin_api.queue.reband` (a plugin's migration can't write `queue_jobs` itself).
- **One job**: `engine.process` sees the `fill` reason. When every new field is already filled, switched off or
  deleted, and there's no Director or Cast to mend (**Joint names**), it's done without reading an answer.
  Otherwise it reads the work's OMDb answer straight from `lookup_cache` by primary key (`("omdb",
  "<URL>?i=<ref>&plot=full")`), whatever its age, since `Client._cached` refuses answers over 30 days old even
  while the row is still there. Only when the row is gone does it ask OMDb (`provider.record`), counted against
  the daily budget. A resting OMDb leaves the job waiting (`Later`), as for any lookup.
- **What it writes**: Writer, Country and Rated, only where the field exists, is empty and its switch is on, and a
  Director or Cast to mend (**Joint names**), through `apply.apply` with the provider as the source. `apply`
  records them in `work_sources.filled`, so a person's later edit is still theirs (`forget_filled`). Nothing else
  about the work changes, not even an empty field the full lookup would have filled, so a field a person cleared
  on purpose stays empty.
- **If someone moves the job up** (**Move to front**), its reason becomes "moved" and it runs as a full lookup,
  which fills the new fields too (`fill_empty`). The two ways end in the same place.
- **When it runs**: it starts by itself when the plugin is updated (the walk's `version`), in the lookups queue,
  which runs anytime. **It needs background lookups on** (Lookups → Settings): the core takes no turn of a queue
  whose `on` is false, walks included. On the deployed server, background lookups must be on before 2026-12-31,
  and the walk checked to have finished.
- **Cost**: from the cache, none. Without it, one request a title: 1,100 at the 900-a-day budget is about a day
  and a quarter.

## Joint names

Not split by the name alone (maintainer, 2026-12-16). A first version did that (cut at commas, "&" and "and"; a
one-word part takes the last part's surname). It handled the 19 joint directors here, but each review found
another name it got wrong ("Florence and the Machine", "Cher and Sammy Davis, Jr."), and a wrong split writes a
person who doesn't exist into the library with no one checking.

Instead OMDb's answer decides (maintainer, 2026-12-16):

- **OMDb's credits**: Director, Cast and Writer are all read with `omdb.people`, split at commas, with a suffix
  alone ("Jr.") kept with the name before it. Before, Director and Cast were split at every comma, so "Sammy Davis,
  Jr." would have been two values.
- **Mended by Fill new fields**: on a title matched on OMDb, a Director that has a value with a comma, "&" or
  "and" in it, or a Director or Cast that has a suffix alone as a value, is replaced by the answer's whole list
  (`apply._mixed`, `apply.fill_new`), with the provider as the source and recorded in `work_sources.filled`. Cast
  isn't replaced for a joint-looking value: OMDb names only a few actors, and "Sammy Davis, Jr." is one. Only a
  field that keeps several values is mended.
- **Left as they are**: the joint directors of titles with no OMDb match, to be fixed by hand.
  Lookups never writes a joint name, so no more come.

## Tried on a copy of a real library (2026-12-15)

On a copy of a server's database, with no network: the migration added the fields after Cast, and the
walk queued about 1,100 works (those matched on OMDb, and a few more with joint names, which it no longer queues). All
finished in 14 seconds with no requests. Most titles got writers, countries and a
certificate; OMDb has none for the rest. (The joint directors were split then; that's since been dropped,
**Joint names**.) Yojimbo and Sanjuro share Akira Kurosawa and Ryûzô Kikushima as writers; Carrie and Misery share
Stephen King. OMDb writes the United States two ways ("United States" nearly always, "USA" now and then); they're kept as
OMDb writes them.

## Reads

- **A lookup**: unchanged. The new fields come in the same answer.
- **The comparison page**: unchanged reads. `current_of` already reads the work's values (`work_values`' primary
  key) for every field it shows.
- **Fill new fields, a batch**: `works.id` in a keyset range (the walk), `work_sources` by `work_id IN (...)` (its
  primary key's leading column), and the queue's jobs by subject (the core's, keyed). Each is bounded by the
  batch's 500 works.
- **Fill new fields, a job**: `works` by primary key, `work_sources` by primary key, `lookup_cache` by primary key
  `(provider, key)`, the work's values on `work_values`' primary key, `fields` by its unique key.
- **Lookups' migration** (`lookups_0003`): the lookup queue's waiting jobs (queued, running, held), by
  `ix_queue_jobs_queue` (queue, state), once.
- **The core migration**: `fields` by key, and the fields after `cast` by position, to move them down (a handful of
  rows, read once).

## Decisions (maintainer, 2026-12-15)

- Scores and awards aren't kept.
- Languages: only the first, as the spoken language, as now. No Language field.
- Joint names aren't split by the name alone; on a matched title OMDb's directors replace them (2026-12-16; it
  was "split automatically" on 2026-12-15) (**Joint names**).
- The table scan below is approved.

## Table scans and approvals

- **Fill new fields** walks every row of `works` (about 3,000 here) by primary key, in batches of 500, in the
  background, once per version of the walk, as the approved backfill does. With each batch it reads those works'
  `work_sources`, by key. It's needed because the titles already matched won't be looked up again.
  The alternatives: wait for each title to be looked up again by hand, which never reaches most of them; or walk
  `work_sources`, which can't be done without a change to the core's walks (they go by `id`), would read about
  3,400 rows instead of 3,000.
  **Approved by the maintainer on 2026-12-15.** It's a new `Scan` in Lookups' manifest (`"fill"`, on `works`,
  dated 2026-12-15) and a new entry in the query-plan tests' allow-list.

No request reads a whole table.

## Tasks

- [x] Core migration: the `writer`, `country` and `rated` fields after `cast`, adopting a field that already has
  the key; down removes only the ones it made.
- [x] `Record.writer`, `country`, `rated`; OMDb parses them (role brackets dropped, people deduplicated by `fold`).
- [x] `apply`: the new keys in `FIELDS`, `current_of`, `fetched_of`; skip a key with no field; one value for a
  single field.
- [x] Settings: the **Writers**, **Countries** and **Certificate** switches, in `DEFAULT_FILL`.
- [x] The comparison page's new rows.
- [x] Ratings: writer 1.2 and country 0.4 in `FIELD_WEIGHTS`, Rated left out.
- [x] **Fill new fields**: the `fill` reason, the walk (a new `Scan`), its job reading `lookup_cache` directly and
  asking OMDb only for what's gone; `ready` never holding a fill job.
- [x] ~~Splitting joint names by the name alone~~: dropped. Director and Cast read with `people`; Fill new fields
  mending a joint Director or a lone suffix from the answer (**Joint names**).
- [x] A fill job reads no answer when nothing is left to fill; `lookups_0003` and `plugin_api.queue.reband` move
  the waiting jobs to their new bands.
- [x] Tests: parsing (brackets, a person in two roles, "N/A"); filling only empty fields; an edited field kept; a
  deleted field skipped; an adopted single field; the walk from the cache, from an expired row, and without the
  row; **Move to front** on a fill job; recommendations ignoring Rated; a suffix kept with its name in a credit
  ("Sammy Davis, Jr."); a fill job asking nothing when nothing is left to fill; a joint Director and a lone "Jr."
  mended from the answer, a joint-looking Cast and an unmatched title's Director left; query plans; both
  migrations down and up.
- [ ] Deploy before 2026-12-31 (background lookups are on there already), and see **Fill new fields** finish.
