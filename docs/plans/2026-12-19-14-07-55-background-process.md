# Background work in its own process

Everything that runs in the background, except restores, moves out of the web server's process into a second one, in
the same container. Status: **built**, in three pull requests (the code made ready; the second process, with the
services; scans, edits and exports). A fourth, for restores, was dropped (see "Decided"). This reverses
a decision of 2026-11-30 (`2026-11-30-22-30-00-background-framework.md`: keep the work in the server's one process),
which said to revisit it if the server ever needed more than one.

## Why

Python runs one thread's code at a time in a process, so background work competes with the threads that send video.
On 2026-12-19 a bug left the nightly recommendations build in an endless loop. It kept one core busy, and:

| | Before the loop started | While it ran |
|---|---|---|
| From opening a watch page to its first video data | 0.9 s | 4.2 s |
| Sending 2 MB of video | about 0.1 s | mostly 1–4 s |

Three of the server's four cores were idle. That loop is fixed on its own; this is so the next bug, or just a long
honest job, doesn't reach playback.

What it doesn't solve: the two processes still share the disk and SQLite's single write lock. A scan reading whole
files, or a long write transaction, can still slow a page.

### The reasons for one process, again

- **More containers:** none. Both processes run in the one container, from the same image. No broker, no Celery.
- **A second SQLite writer:** there already are several. Each thread writes on a connection of its own, and SQLite
  locks by connection, so moving a writer to another process changes nothing about who waits for whom.
- **A channel for "someone pressed play":** this is the real work. See "The channel".

## What moves

| Work | Started by | When it moves |
|---|---|---|
| Featured picks, the folder watcher and the scans it starts, plugins' services (recommendations, touch-ups) and every queue | themselves | step 2 |
| Scans, background edits (bulk edits, undo, genres, adding a whole list), backup exports | a request | step 3 |

Staying in the web process: restores (see "Decided"), edits small enough to finish in their request, stills and
frames made when first asked for (ffmpeg is already a process of its own), and lookups someone makes by hand.

## The two processes

- `docker/entrypoint.sh` still makes the key and runs the migrations, then starts a small supervisor
  (`docker/supervise.py`, only the standard library, 11 MB) as the container's main process. It starts Gunicorn and `flask background run`.
- **If the background process dies** it's started again, waiting longer each time up to a minute. What it had running
  (the transcriber, ffmpeg) is killed first, so two never work on one file. Playback isn't touched. **If Gunicorn dies** the container exits, and Docker restarts it, as now.
- On `docker stop` it passes SIGTERM to both, waits, and collects what's left.
- The background process runs at a lower CPU priority (`os.nice(10)`), so playback wins when all cores are busy.
- Its services start by themselves; in one process they wait for the server's first request. A lock in the data folder
  keeps a second background process from starting.
- Both processes log to the container's log, as now; the background process's lines say so.
- Memory: about 100 MB more (87 MB for the background process, 11 MB for the supervisor, with an empty library).

**Under `bin/dev`** nothing changes: no services, and runs on threads in the dev server. The same goes for
`flask` commands and for tests (`JOB_RUNNER = "inline"`). Which way a run goes is decided in one place,
`runs.launch`.

## The channel

Step 1 made the interface (`sanjuro/channel.py`), where a message was a call in the same process; step 2 put the
socket behind it. A restore's `run` is still a call, as restores stay in the web process.

A Unix socket, `DATA_DIR/background.sock`, readable only by the server's user. The background process listens; the web
process sends one short JSON message per connection. `played`, `wake` and `clear` are handed over without waiting for
anyone to read them, as video requests send them and mustn't slow down when background work is busy. The others wait
for an answer.

| In memory today | Message |
|---|---|
| `activity.touch()`: something is playing | `played`, at most once a second |
| `background.wake(name)`: take a turn now | `wake` |
| `runs.launch(...)`: start this run | `run`, with the run's kind and id |
| `background.stuck()`: services that seem stuck | `stuck` |
| `problems.every()`: what went wrong in plugins | `problems`; **Manage** shows the later of its own and this one |
| `problems.clear(name)` | `clear` |

**Why not rows in the database:**
- Waking by row means reading a table every second, forever, for something that happens a few times a day. Playback
  would write a row every few seconds.
- **An encrypted backup's password** is only ever in memory. In a row it would be on disk, in the write-ahead log,
  and in copies of the database. Over the socket it stays in memory.

**When nobody answers** (the background process is restarting), with a one-second limit:
- **Manage** says background work isn't running, and that it's started again by itself.
- `played` and `wake` are dropped. The next media request or progress save says it again, and every service looks for
  itself sooner or later.
- `run` fails: the run is ended as failed, "Background work isn't running. Try again in a minute.", and the person
  sees it at once.

`slots` stays in memory, since every queue moves together.

**The web process keeps its own note of the last playback too** (step 2). Every play request reaches it, and its queue
pages ask `activity.quiet_for()` to say whether a queue is waiting for someone to finish watching. With `played` only
sent on, they'd show the queue as working.

**Wakes and commits:** some event handlers wake a service inside the write transaction that queues its work. If the
message arrives first, the service finds nothing and sleeps again. That could happen between threads too, so a wake
made in a write transaction is sent after it commits (`db.after_commit`), and not at all if it's rolled back.

## Runs

`runs.launch` took a function, which can't be sent to another process. Each kind registers its function instead
(`runs.work`; a kind of edit, named in its plan, with `edits.job`), and takes what it needs from the run's row:

| Run | What it needs | Where it is |
|---|---|---|
| Bulk edit, undo, genres, adding a whole list | its plan | `edit_runs.plan`, already |
| Scan | its trigger | `scan_runs.trigger`, already |
| Watcher's scan | its folders | in the message: only a count is stored |
| Export | a name for the source, perhaps a password | in the message |
| Restore | the upload | `backup_runs.file`, already |

**A run whose process died** keeps its table's one slot until its heartbeat is five minutes old. When the background
process starts it does better: every run but a restore is its own, so it marks those interrupted at once
(`runs.end_left_over`). The web process does the same for a restore, with its first request. A `flask` command's scan
or featured picks build is cut off if background work happens to restart during it.

**A message that comes late:** when background work is too busy to answer in a second, the run is ended as failed, but
the message may still arrive. So a run that has ended is never started.

## Restoring

- **Pages answering 503:** this was a flag in memory. The active backup run is read instead (`schedule.restoring`).
  `backup_runs` is kept through a restore, so the answer holds while the other tables are replaced.
- **If the process dies partway,** that row would keep every page at 503. Marking it interrupted with the web
  process's first request (above) ends that. Its heartbeat's age doesn't count: nothing can write it while
  the tables are replaced, which holds the write lock throughout. The swap writes it last, so it's fresh at the
  commit.
- The tables are replaced in one transaction, so both processes see the old library or the new one. The
  background process's `plugin_state` already notices changes made by another process.
- Between that commit and the files' move, stills can be the old ones. Pages answer 503 throughout, as now.

## Lookups' pacing

`client._pace` kept each provider's minimum interval (0.6 s and 1 s) in memory. With lookups by hand in one process
and the queue in the other, both could call at once. The last call's time moved to a small file per provider in the
plugin's folder, held with `flock` while waiting. Daily budgets and back-offs are in the database already.

## Noticing a stuck service

The recommendations loop logged nothing and showed nowhere. Now the work says it's getting on
(`background.still_working(where)`), and a service whose turn gets no further for 30 minutes is logged once and shown
on **Library → Plugins → Manage**: in its plugin's row, or under Background tasks for the core's own (featured picks,
the folder watcher). Nothing is stopped automatically.

The signal comes from the work as it finishes each part, not from a timer beside it, which would go on while the work
went round in a loop. Only a place it hasn't been this turn counts, so a loop over the same parts still shows.

| Work | Says so |
|---|---|
| Recommendations | with each person listed, then each built |
| Queues' jobs | with their progress (`Run.progress`) |
| Captions, before a model is here | with the size of the models' folder, so a stalled download shows |
| Intros & credits | also with each episode compared |
| The folder watcher | with each batch of folders |
| Lookups, More like this, Touch-ups | nothing more: a turn is one job or a small batch |

Scans, edits, backups and the featured picks' build run beside the services, not in a turn. Their heartbeat is still a
timer, so a loop in one looks alive. This signal could replace it, but the heartbeat also decides when a run is taken
for dead. Left as it is in step 3: in its own process such a loop doesn't reach playback, and its page shows that it
isn't getting on.

## Tasks

Each step is a pull request that leaves the server working, and brings the docs and comments it makes untrue up to
date (`AGENTS.md`, `docs/plugins.md`, `docker/entrypoint.sh`).

- [x] **1. Ready the code, still one process.** Register runs by kind. Put `played`, `wake`, `run` and `problems`
  behind one interface that calls straight into memory. Read restoring from the database. Pace lookups by file. Have
  long work say it's getting on, and show a service that's stuck.
- [x] **2. The second process, with the services.** The supervisor, `flask background run`, the socket. Measure
  memory, and playback while a core is kept busy (below). **Then stop and judge** whether 3 and 4 still earn their
  keep.
- [x] **3. Scans, edits and exports** go over the socket.
- **4. Restores.** Dropped: they stay in the web process (see "Decided").

Going back, at any step: an environment setting, `SANJURO_BACKGROUND=web`, runs the services and runs on threads in
the web process as before. It goes once the second process has been in use for a while.

## Tests

- The supervisor restarts a background process that's killed, stops both on SIGTERM, and exits when the web process
  does.
- Over a real socket between two processes: a wake cuts a wait short, play stops a nightly job outside the window,
  and a run starts and finishes.
- With nobody listening: pages and playback work, and a scan says why it didn't start.
- An export's password is in no table and no log line.
- A process killed during an edit, an export or a restore: an edit or export is marked interrupted when the
  background process starts again, a restore with the web process's first request, and pages answer again.
- **The point of it all:** with a service that loops forever, time to first video data and 2 MB range requests stay
  within the usual. Compared on the same machine with `SANJURO_BACKGROUND=web`, where they shouldn't.

Measured for step 2, in the container with four cores on a laptop (medians, the slowest in brackets):

| | Watch page to first video data | 2 MB of video |
|---|---|---|
| Two processes | 25 ms (46) | 62 ms (109) |
| Two processes, one service looping forever | 19 ms (36) | 46 ms (111) |
| One process, the same service looping | 145 ms (223) | 254 ms (390) |

## Reads

| Read | Index |
|---|---|
| Whether a restore is running, on each request but static files | `ix_backup_runs_active`, one seek |
| Runs to mark interrupted, when the background process starts | each run table's unique `active` index |

`SEARCH backup_runs USING INDEX ix_backup_runs_active (active=?)`, for the first: 0.05 ms (0.3 ms at the 99th
percentile) on a copy of a library of 3,000 videos, on a laptop. It isn't cached, which would serve pages for a moment
after a restore starts, and `/media` isn't left out, as videos would go on while the library is replaced.

No new tables, columns or migrations.

## Layout

One line on **Manage** for a stuck service, in the place and style of a plugin's existing problem line, so it wraps
on phones, tablets and desktops as that does; under Background tasks for the core's own. Another there when background work isn't running. No other page changes.

## Table scans and approvals

None.

## Decided

1. **One container, not two.** A second Compose service would get restarts from Docker and need no supervisor, but
   every install would have two containers to update, and older `compose.yaml` files would silently run no background
   work.
2. **Work says it's getting on, and 30 minutes without is "stuck",** for one service at a time. It's only shown.
   Stopping a service by itself would need care about what it was halfway through.
3. **A check after step 2.** Step 2 covers the services, so it would have contained this bug. Steps 3 and 4 cover
   work that's started by hand and rarer. Step 3 went ahead.
4. **Restores stay in the web process** (2026-12-20). Pages answer 503 while one runs, so moving it wouldn't make
   playback any faster. Restores are rare, and the riskiest work to move, as they replace the database under both
   processes.
