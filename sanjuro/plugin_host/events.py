"""Events the core emits for plugins, inside the write transaction of what happened.

Each enabled plugin subscribed to an event runs in its own scope and a SAVEPOINT: a failure is rolled back, logged
and shown on Plugins › Manage, and the core's write still commits.
"""

from flask import current_app

from . import problems, state
from .context import context

NAMES = {
    # A scan made videos, or found their files changed: `video_ids`.
    "videos.added",
    # A video was given a copy of another's metadata (a second copy of a file, Use metadata from…): `video_id`,
    # `source_id`. What a plugin keeps about the other is its to copy.
    "videos.copied",
    # A progress save: `video` (its row) and `first`, whether it's the first save of it, and `completed`.
    "progress.saved",
    # Added to My List or a collection: `video_id`, `series_id` or `video_ids`.
    "my_list.added",
    # The nightly featured picks were built: `movie_ids`, `series_ids`, the first few of each pool.
    "featured.built",
    # How videos' pictures are shown changed (Touch-ups' Picture shape): `video_ids`. Their pictures are drawn again.
    "videos.picture_changed",
}


def emit(db, name, **data):
    if name not in NAMES:
        raise ValueError(f"No event named {name}")
    for plugin in state.enabled_plugins():
        for subscribed in plugin.events:
            if subscribed.name != name:
                continue
            ctx = context(plugin.name)
            try:
                with db.begin_nested(), ctx.scope():
                    subscribed.handler(ctx, db, **data)
            except Exception as error:  # noqa: BLE001  (a plugin's failure never undoes the core's write)
                current_app.logger.exception("%s failed on %s", plugin.name, name)
                problems.report(plugin.name, f"failed when {name}", error)
