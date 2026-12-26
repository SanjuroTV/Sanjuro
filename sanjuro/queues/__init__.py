"""Background queues, kept and run by the core (docs/plans/2026-12-09-21-40-27-plugin-queues.md).

A queue is declared (`Queue`): what its jobs are about, why one goes before another (`Reason`), how one is done
(`process`), and how it's shown (`describe`). The core does the rest:

- `store`: the jobs (`queue_jobs`, one table for every queue), their ranks, the totals (`queue_status`, kept by
  triggers), pausing, Move to front.
- `runner`: one thread per queue, which decides each turn whether to work (the plugin is on, the queue isn't
  paused, the server can do it, no restore is running, the schedule allows it), takes the next job, runs it and
  applies what it returns; `should_stop` while it runs.
- `slots`: heavy work (whole video files, big models) takes one of the server's heavy slots, handed out in turn.
- `walks`: keyset walks through a table that queue what nothing else did (`Walk`), their cursors in `queue_walks`.
- `pages`: what the queue's page, its panel on the Overview and its line on Plugins › Manage show.

Plugins declare theirs in their manifest (`Plugin.queues`) and reach them through `ctx.queue(name)`; the host
(`plugin_host`) binds each to its plugin, its scope and its pages.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

# Ranks: (tier × bands + band) × BAND + seconds since the epoch when it was queued.
BAND = 1e10
MOVED = "moved"
# What follows from something moved to the front (the episodes of a series someone looked up): after everything already
# moved or asked for, and before all the rest. It's also what a queue's `on` returns when its own switch is off but these
# two still run.
ASKED = "asked"
FRONT = (MOVED, ASKED)
# Kinds of subject that are the library's; a plugin's own are "<plugin>:<kind>".
LIBRARY_KINDS = ("video", "series", "season")
# How a reason's pill is coloured on the page (`.cap-reason.t-<tone>`).
TONES = ("watching", "saved", "featured", "new", "plain")


@dataclass(frozen=True)
class Reason:
    """Why a job is where it is. A queue's reasons are best first; "moved" (Moved to front) comes before them all,
    and "asked" (Asked for) right after it.
    `fades_to` another reason after `after_days` in the queue (a signal that's gone stale)."""

    key: str
    label: str
    tone: str = "plain"
    fades_to: str | None = None
    after_days: int = 0


@dataclass(frozen=True)
class Weight:
    """What a job's weight counts, for the totals: `unit` "seconds" (shown as a length) or "count", and the words
    after it ("of video", "episodes"). `per_s`: how much a second of the nightly window gets through, for the
    estimate before a night has been measured (None: no estimate)."""

    unit: str = "count"
    label: str = ""
    per_s: float | None = None


@dataclass(frozen=True)
class Walk:
    """A walk through `table` by its `id`, `batch` rows at a time and `per_turn` batches a turn, queuing what
    `rows(ctx, db, ids)` returns (`Item`s) for each batch's ids. It runs in the plugin's scope, so its manifest names the table
    (`Read`) and the maintainer's approval of the scan (`Scan`, by `scan`).

    `every`: "night" (once a night), "once" (once for each `version()`), or "asked" (only after `restart_walk`).
    `before(ctx, db)` runs in a write transaction as a walk starts. `again`: it queues finished jobs again (a new
    version of the work)."""

    name: str
    table: str
    scan: str
    rows: Callable
    batch: int = 500
    per_turn: int = 4
    every: str = "once"
    version: Callable | None = None
    before: Callable | None = None
    again: bool = False


@dataclass(frozen=True)
class Shown:
    """How a job is shown: its title, an image's address, a line under it, and where it links."""

    title: str
    image: str | None = None
    note: str = ""
    link: str | None = None


@dataclass(frozen=True)
class Part:
    """A part of the queue page the plugin draws: `template` with `data(ctx, db, jobs)`'s values (`jobs`: the held
    jobs for `where="held"`). `where`: "top" (under the status) or "held" (its held jobs, before Up next)."""

    where: str
    template: str
    data: Callable


@dataclass(frozen=True)
class Queue:
    """A background queue. See `docs/plugins.md` for each field."""

    name: str
    label: str
    verb: str
    subjects: tuple
    process: Callable
    describe: Callable
    reasons: tuple = ()
    when: str = "nightly"
    heavy: bool = False
    description: str = ""
    tiers: tuple = ()
    weight: Weight = field(default_factory=Weight)
    noun: tuple = ("job", "jobs")
    ready: Callable | None = None
    lookahead: int = 1
    # A failed job is tried this many times, after these waits (the last one again if there are more attempts).
    attempts: int = 3
    backoff_s: tuple = (3600, 24 * 3600)
    # One that still fails is listed on the queue's page, and queued again this long after.
    retry_failed_days: int = 14
    keep_finished_days: int = 30
    max_s: float | None = None
    can_run: Callable | None = None
    unavailable: str = ""
    on: Callable | None = None
    off_text: str = ""
    outcome: Callable | None = None
    walks: tuple = ()
    parts: tuple = ()
    overview: bool = False
    who: str = "scan"
    daily: Callable | None = None
    caught_up: str = "Everything queued is done"
    empty_text: str = "Nothing is waiting."
    next_hint: str = "In the order they’ll run."

    @property
    def subject(self):
        return self.subjects[0]

    def bands(self):
        """`{reason key: band}`, "moved" first ("asked" shares its band: `store.rank_for`)."""
        return {MOVED: 0, **{r.key: i + 1 for i, r in enumerate(self.reasons)}}

    def reason_labels(self):
        return {MOVED: "Moved to front", ASKED: "Asked for", **{r.key: r.label for r in self.reasons}}

    def tones(self):
        return {MOVED: "moved", ASKED: "moved", **{r.key: r.tone for r in self.reasons}}


@dataclass
class Item:
    """A subject to queue, or move up: its id, why, and (for some) its kind, part, tier, weight and data."""

    id: int
    reason: str
    kind: str | None = None
    part: int = 0
    tier: int = 0
    weight: float = 0.0
    data: dict | None = None


@dataclass(frozen=True)
class Job:
    """A job as its queue's calls hand it out: a copy, not a database row."""

    id: int
    queue: str
    kind: str
    subject: int
    part: int
    state: str
    rank: float
    reason: str
    tier: int
    weight: float
    attempts: int
    retry_at: datetime | None
    data: dict | None
    checkpoint: dict | None
    result: dict | None
    done: float
    of: float
    outcome: str | None
    detail: str | None
    queued_at: datetime
    finished_at: datetime | None
    took_s: float | None
    moved_by: int | None


@dataclass(frozen=True)
class Status:
    """A queue's row, as its calls hand it out."""

    queue: str
    state: str
    job_id: int | None
    progress_done: float
    progress_of: float
    progress_note: str | None
    waiting_for: str | None
    heartbeat_at: datetime | None
    queued: int
    queued_weight: float
    held: int
    paused: dict | None
    night: str | None
    night_done: int
    night_weight: float
    last_night: str | None
    last_night_done: int
    last_night_weight: float


# What `process` returns.


@dataclass(frozen=True)
class Done:
    """Finished: `outcome` "done" (counted toward tonight's work) or the plugin's own word, a `detail`, a `result`."""

    outcome: str = "done"
    detail: str | None = None
    result: dict | None = None


@dataclass(frozen=True)
class Failed:
    """It went wrong: tried again after the queue's backoff, up to its `attempts`, then finished as failed."""

    why: str = "an error on the server"


@dataclass(frozen=True)
class Later:
    """Not now: it stays where it is, not before `until` (what it needs is resting)."""

    until: datetime
    why: str | None = None


@dataclass(frozen=True)
class Hold:
    """Someone has to decide: held with `data` until they do (the plugin finishes it, or puts it back)."""

    data: dict | None = None
    detail: str | None = None


@dataclass(frozen=True)
class Gone:
    """Its subject isn't there to work on any more."""

    detail: str | None = None


@dataclass(frozen=True)
class Stopped:
    """It was asked to stop: back at its place, to pick up from its checkpoint."""


OUTCOMES = (Done, Failed, Later, Hold, Gone, Stopped)
