# Try failed queue jobs again, and keep them in sight

A background job that fails once gets another chance by itself, and one that keeps failing is listed until it works.
Status: **built**.

## Why

A captions job failed on 2026-12-10 because its file was moved while it was being read. The file was fine minutes
later, but nothing tried it again, and it was found ten days later only by looking in the database.

- Captions, Intros & credits and More like this try a job once. Lookups and Seek previews ask for three attempts.
- A failed job is finished like any other. Captions leaves it alone until it's pruned after 30 days. The other queues
  queue it again only when a scan, a viewer or an edit happens to ask.
- It shows only among the queue page's 20 most recently finished jobs, and the page then says "Every video has
  captions in its spoken language".

Failures are rare: that's the only one among thousands of jobs on one server on 2026-12-20.

## Trying again

1. **Three attempts by default,** an hour and then a day apart (`Queue.attempts`, `backoff_s`). Seek previews drops
   its own setting (a day, twice) and takes the default. Lookups keeps its shorter waits, as it waits for websites.
2. **The waiting job keeps its place,** and the queue goes on with the next. Captions keeps what it had done and picks
   up there.
3. **Two weeks after the last attempt,** a job that still failed is queued again, with three new attempts. This takes
   the place of pruning it, and is part of the queue's daily housekeeping. It works for every queue, so none needs
   another walk through the library. Jobs that went well are still deleted after 30 days. A video no longer in the
   library takes its jobs with it, as now.

A new reason to run a job (someone starts the video, adds it to My List) still brings it forward, as now.

**When many fail at once,** such as when a disk isn't mounted: a queue looks at its first 50 jobs. Once those all wait
to be tried again, it rests until the first may run. So an outage costs each queue 50 attempts an hour, where today it
would mark the whole queue as failed. The other side: 50 damaged files at the front would hold the rest up, for
about a day at most.

## Keeping them in sight

On the queue's page:

- **Failed,** a section between Up next and Recently finished, only when there's something in it: each job's title, why
  it failed, when, the day it's queued again, and **Run again**. The newest 20, then "and 35 more". It uses Recently
  finished's layout, so it wraps on phones, tablets and desktops as that does.
- **Recently finished** leaves them out, so each is listed once and they don't push out the jobs that went well.
- **The status** of an empty queue says "Nothing left to do · 1 failed" in place of "Every video has captions in its
  spoken language".
- **Up next** says why a waiting job failed and when it's tried again, with the day when that isn't today (it gives
  only the time now). The status of a queue with nothing else to do says "What failed is tried again at
  14:05", not "What it needs is resting".

On **Library → Plugins → Manage**, a queue's line adds "1 failed".

Captions says "the file went missing while it was being read" when that's what happened, not ffmpeg's command line.

## How it's stored

A failed job stays `state = 'finished'`, `outcome = 'failed'`, so plugins and their jobs' states don't change.
A migration adds an index of failed jobs alone, which also finds those already there:

    CREATE INDEX ix_queue_jobs_failed ON queue_jobs (queue, finished_at, id)
    WHERE state = 'finished' AND outcome = 'failed'

It took about a millisecond to build on a copy of the main server's library, and is written only when a job fails or
is queued again.

| Read | Query plan |
|---|---|
| The newest 20 failed | `SEARCH queue_jobs USING COVERING INDEX ix_queue_jobs_failed (queue=?)` |
| The newest 20 finished that didn't fail | `SEARCH queue_jobs USING INDEX ix_queue_jobs_finished (queue=? AND state=?)`: 0.06 ms, and 0.4 ms behind 2,800 newer failures |
| How many failed, counted up to 100, then "100+" | as the newest 20 failed |
| Those older than two weeks, 500 at a time | `… (queue=? AND finished_at<?)` |

The three reads of failed jobs name the index (`INDEXED BY`). Left to choose, SQLite took `ix_queue_jobs_finished` for
the first, and would have read every finished job to find the failed ones. They spell out `'finished'` and `'failed'` rather than bind
them, so SQLite can tell that the index applies.

## Table scans and approvals

None.

## Tasks

- [x] The defaults; Seek previews' own setting goes; `docs/plugins.md`.
- [x] Migration 0060; queueing failed jobs again after two weeks (`Queue.retry_failed_days = 14`).
- [x] The queue page's Failed section, status and Up next texts; Manage's line; Captions' message.
- [x] Tests (below), and the page checked at phone, tablet and desktop widths.

## Tests

- A job that fails once runs again after an hour and succeeds. One that fails three times is listed as failed.
- While one waits, the jobs behind it run. With 50 waiting, the queue rests, and goes on when the first is due.
- A failed job is queued again after 14 days and not before. Others are still deleted after 30.
- The page shows Failed only when there's something in it, and never claims every video has captions while one failed.
- A file moved while it's being transcribed: the next attempt reads it at its new place and picks up where it was.
- The three reads use the new index.

## Left out

- **A scan queueing a failed job again when its file moved.** Each attempt looks up where the file is now, so the
  attempt an hour later finds it.
- **Running every failed job again at once.** Worth adding if an outage ever leaves many.
