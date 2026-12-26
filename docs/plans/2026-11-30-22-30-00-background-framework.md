# One framework for background work

The caption queue showed 0% all the way through a video. The thread that read the transcriber's output also
wrote its progress, and that thread had no app context, so it died on the first line it wrote. After that
nobody read the pipe, which would also block the child once it filled. Background work had grown in three
places, each starting its own threads: runs (`runs.py`), the featured picks' nightly build and the caption
worker. More is coming (metadata lookups), so it now has one framework, `sanjuro/background.py`.

Agreed with the maintainer (2026-11-30): keep the work in the server's one process. No Celery, broker or
separate worker: they'd add containers to a self-hosted deploy, a second SQLite writer, and a channel for the
"someone pressed play" signal that's in memory today. Revisit if the server ever needs more than one process.

## Tasks

- [x] **`start_thread(app, name, fn)`** is the only place a thread is made. It runs `fn` in the app's context,
  names the thread and logs what it raises. `test_only_the_framework_starts_threads` fails on
  `Thread(` anywhere else in `sanjuro/`.
- [x] **Runs** (`runs.launch`) start their work and heartbeat threads with it. `claim`, `end`, `beat` and the
  run tables are unchanged.
- [x] **Services**: `Service(name, step, start_delay_s, error_wait_s, setup)` and `serve(app, services)`, which
  starts them with the first request, once per process, when `NIGHTLY` is on. `step(app)` returns the seconds
  to wait. An error is logged and the loop goes on after `error_wait_s`. `wake(name)` cuts a wait short (for a
  queue that someone just moved a job to the front of). `next_at(hour, now)` is for daily services.
  `create_app` lists the services: `featured.SERVICE` (builds a missing pool, then waits for 04:00) and
  `captions.worker.SERVICE` (its `setup` puts back a job a restart interrupted).
- [x] **Children**: `run_child(command, should_stop, on_line, cwd)` reads stdout and stderr on reader threads
  that only collect lines. `on_line` runs on the caller's thread, which has the app context, every `POLL_S` and
  once more at the end. It stops the child when `should_stop()` says so, and raises `RuntimeError` with the last
  error line on failure. The caption worker's detect and transcribe use it.
- [x] Tests: threads have the app context and their errors are logged; a child's lines reach a database write;
  a child is stopped; a service keeps stepping after an error and wakes early.

For a new background feature: a one-off job a person starts is a run (a table with the run columns,
`runs.claim` + `runs.launch`); a queue or schedule is a `Service` added to `create_app`'s list; a program it
runs goes through `run_child`.

## Reads

No new queries or tables. Each service reads what it did before.

## Layout

No pages change.

## Table scans and approvals

None.
