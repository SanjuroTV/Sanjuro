"""Background queues, kept and run by the core: a plugin declares them in its manifest (`Plugin.queues`) and reaches
each through `ctx.queue(name)`. See `docs/plugins.md` ("Background work").

- `Queue`, `Reason`, `Weight`, `Walk`, `Part`, `Shown`: declaring one.
- `ASKED`: the reason of what follows from something moved to the front, and what a queue's `on` returns when only
  those two run.
- `Item`: a subject to queue. `Job`, `Status`: what the calls hand back.
- `Done`, `Failed`, `Later`, `Hold`, `Gone`, `Stopped`: what `process(ctx, job, run)` returns.
- `reband`: for a plugin's migration, after its queue's reasons changed, moving the jobs waiting to their bands.
"""

from sqlalchemy import Integer, cast, update

from ..models import QueueJob
from ..plugin_host.access import core_api
from ..queues import (
    ASKED, BAND, MOVED, Done, Failed, Gone, Hold, Item, Job, Later, Part, Queue, Reason, Shown, Status, Stopped, Walk, Weight,
)  # fmt: skip

__all__ = [
    "ASKED", "BAND", "MOVED", "Done", "Failed", "Gone", "Hold", "Item", "Job", "Later", "Part", "Queue", "Reason", "Shown",
    "Status", "Stopped", "Walk", "Weight", "reband",
]


@core_api
def reband(bind, plugin, name, reasons):
    """Move a queue's waiting jobs (queued, running or held) to their reason's band, inside the plugin's migration
    (`op.get_bind()`), after its reasons were added to or reordered: a job's rank keeps when it was queued and its
    tier, and Moved to front stays first. `reasons`: the reason keys in the order they are now (as in its `Queue`);
    a job whose reason isn't among them is left as it is. Reads the queue's waiting jobs, by `ix_queue_jobs_queue`
    (queue, state)."""
    key = f"{plugin}.{name}"
    width = len(reasons) + 1  # "moved" is band 0
    table = QueueJob.__table__
    for band, reason in enumerate(reasons, start=1):
        for state in ("queued", "running", "held"):
            bind.execute(
                update(table)
                .where(table.c.queue == key, table.c.state == state, table.c.reason == reason)
                .values(rank=table.c.rank - cast(table.c.rank / BAND, Integer) * BAND + (table.c.tier * width + band) * BAND)
            )
