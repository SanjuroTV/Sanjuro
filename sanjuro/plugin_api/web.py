"""For a plugin's pages: who may open them, safe redirects, times in the viewer's zone, the API's JSON errors, and
a settings form's answer (`saved`: a form marked `data-autosave` saves itself as it's changed).

Its templates extend the core's (`layout.html`) and use its macros (`_macros.html`: `page_head`, `page_tabs`;
`_plugins.html`: `script`, `live_queue`) and classes, with no styles or scripts of their own. Render them with
`render_template` from here, not Flask's: the core's layout reads what a plugin may not (the account's profiles,
say), so it renders in the core's scope.
"""

from flask import render_template as _render_template

from .. import public_ids

from ..plugin_host.access import core_api

from ..web.api.common import error as api_error, viewer_required as api_viewer_required
from ..web.common import editor_required, episode_code, scanner_required, superuser_required, viewer_required, wants_fragment
from ..web.common import series_or_404 as _series_or_404, visible_video_or_404 as _visible_video_or_404
from ..web.times import format_local, span, window_text
from ..web.util import autosaving, local_next, safe_next, saved



def decode_ids(kind, values):
    """The ids of public ids (`video`, `series`) posted by a core page's form (the Metadata list's ticked videos)."""
    return public_ids.decode_all(kind, values)


def decode_id(kind, value):
    """The id of one public id (`video`, `series`), or None when it isn't one."""
    return public_ids.decode(kind, str(value or ""))


def encode_id(kind, number):
    """The public id pages and the API use for a video or series."""
    return public_ids.encode(kind, number)


@core_api
def video_still(video):
    """The address of a video's still (its picture in lists), for a queue's `describe`. Addresses carry public ids,
    made in the core's scope."""
    from flask import url_for

    from ..web.common import art_v

    return url_for("browse.thumb", video_id=video.id, **art_v(video.art_still))


@core_api
def series_still(series):
    """The address of a series' picture in lists."""
    from flask import url_for

    return url_for("browse.series_still", series_id=series.id)


@core_api
def edit_url(kind, number, anchor=""):
    """The address of a video's or a series' edit page in Library (`kind` "video" or "series"), with `#anchor`."""
    from flask import url_for

    url = url_for("manage.video_edit", video_id=number) if kind == "video" else url_for("manage.series_edit", series_id=number)
    return f"{url}#{anchor}" if anchor else url


@core_api
def visible_video_or_404(db, video_id):
    """The video, unless it's missing or hidden (library editors still see a hidden one): else 404."""
    return _visible_video_or_404(db, video_id)


@core_api
def series_or_404(db, series_id):
    """The series, unless it's missing or unlisted (library editors still see an unlisted one): else 404."""
    return _series_or_404(db, series_id)


@core_api
def render_template(template, **values):
    """Render one of the plugin's templates (or a core one), in the core's scope."""
    return _render_template(template, **values)


__all__ = [
    "api_error",
    "api_viewer_required",
    "autosaving",
    "decode_id",
    "decode_ids",
    "encode_id",
    "edit_url",
    "editor_required",
    "episode_code",
    "format_local",
    "local_next",
    "render_template",
    "safe_next",
    "saved",
    "scanner_required",
    "series_or_404",
    "series_still",
    "span",
    "superuser_required",
    "video_still",
    "viewer_required",
    "visible_video_or_404",
    "wants_fragment",
    "window_text",
]
