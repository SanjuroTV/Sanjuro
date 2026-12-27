"""Reads of the library a plugin may make in its scope (it names the tables in its manifest), and the core's writes
it may ask for, which run in the core's scope."""

import tempfile
from pathlib import Path

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm.attributes import set_committed_value

from ..fold import fold
from ..library import art, genres, loaders, meta, subtitles
from ..library.probe import run_tool
from ..plugin_host import access
from ..plugin_host.access import core_api, core_write

__all__ = [
    "KIND_FIELD", "LANGUAGE_CHOICES", "LANGUAGE_CODES", "NO_SPEECH", "art_token", "change_series", "change_video",
    "display_shapes", "fields", "file_entry", "files_of_videos", "fingerprints_of_videos", "fold", "local_profile", "owners_of", "picture_changed",
    "picture_shape", "remove_art", "resolve_genres",
    "series_by_title", "set_spoken_language", "store_poster", "values_of", "videos_by_fingerprint", "videos_for",
    "videos_of_entries",
]

LANGUAGE_CHOICES = subtitles.LANGUAGE_CHOICES
LANGUAGE_CODES = subtitles.LANGUAGE_CODES
NO_SPEECH = subtitles.NO_SPEECH
# The field every video has, saying what it is (movie, episode, video): not one that says what it's like.
KIND_FIELD = meta.KIND_FIELD


def series_by_title(db, title):
    """The series with this title (as the library folds titles), or None."""
    return meta.series_by_title(db, title, create=False)


def videos_for(db, ids):
    """Videos in this order, with their files and series loaded in one read each and attached, so templates never
    load them one by one."""
    videos = loaders.load_videos(db, ids)
    series = {show.id: show for show in loaders.load_series(db, {v.series_id for v in videos if v.series_id})}
    for video in videos:
        if video.series_id in series:
            set_committed_value(video, "series", series[video.series_id])
    return videos


@core_api
def display_shapes(db, videos):
    """`{video_id: (width, height)}`: the size each video's picture is shown at, where a plugin corrects its file's
    own shape (`provides["display_shape"]`). Seek previews draws its frames at it."""
    from ..library import display

    return display.shapes(db, videos)


def picture_shape(probe_doc):
    """The shape a file's own header says to show its picture at, `width / height`, from its probe, or None."""
    from ..library import probe

    return probe.picture_shape(probe_doc)


@core_api
def picture_changed(db, video_ids):
    """Say that how these videos' pictures are shown has changed (a plugin corrected their shape), inside the write
    that changed it: their wide stills are deleted, their card stills are made again on their next request, and
    plugins hear `videos.picture_changed` (Seek previews makes their frames again). A still someone chose stays."""
    from .. import plugin_host
    from ..library import display, thumbs

    data_dir = current_app.config["DATA_DIR"]
    ids = list(dict.fromkeys(int(i) for i in video_ids))
    for video_id in ids:
        thumbs.wide_path(data_dir, video_id).unlink(missing_ok=True)
        marker = display.remake_marker(data_dir, video_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    if ids:
        plugin_host.emit(db, "videos.picture_changed", video_ids=ids)


def fields(db):
    """The library's fields, in their order (`fields`, a small table read whole)."""
    return meta.all_fields(db)


def fields_by_key(db, keys):
    """`{key: Field}` for these keys, those there are: a seek each on `fields.key`'s unique index."""
    return meta.fields_by_key(db, keys)


def fingerprints_of_videos(db, video_ids):
    """`{video id: its file's fingerprint}`, what a backup names a video by: primary-key reads, in chunks."""
    from ..backup.export import fingerprints_of_videos as found

    return found(db, video_ids)


def videos_by_fingerprint(db, fingerprints):
    """`{fingerprint: [(video id, visible)]}`, the videos here a backup's fingerprints name: the
    `media_files.fingerprint` index, in chunks."""
    from ..backup.restore import videos_by_fingerprint as found

    return found(db, fingerprints)


def files_of_videos(db, video_ids):
    """`{video id: (its file's fingerprint, path)}`: primary-key reads, in chunks. See `file_entry`."""
    from ..backup.export import files_of_videos as found

    return found(db, video_ids)


def file_entry(file):
    """How a backup names a video's file (`files_of_videos`): `{"fingerprint", "path"}`. The path tells files with
    the same contents apart."""
    from ..backup.export import file_entry as entry

    return entry(file)


def videos_of_entries(db, entries):
    """For each backup entry naming a file (`file_entry`), the ids of the videos here it's about: the one at its
    path among those with its fingerprint, or all of them when it has no path (an earlier backup). In order."""
    from ..backup.restore import videos_of_entries as found

    return found(db, entries)


@core_api
def owners_of(db, profile_ids):
    """`{profile id: {"email", "profile", "first"}}`: whose these profiles are, as a backup names them (the
    account's email, the profile's name, unique across a server, and whether it's the account's first).
    Primary-key reads."""
    from ..auth import profiles
    from ..models import Profile, User

    found = {}
    ids = list(dict.fromkeys(profile_ids))
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        rows = db.execute(
            select(Profile.id, Profile.name, Profile.account_id, User.email)
            .join(User, User.id == Profile.account_id)
            .where(Profile.id.in_(chunk))
        ).all()
        firsts = {account_id: profiles.first_id(db, account_id) for account_id in {r.account_id for r in rows}}
        for r in rows:
            found[r.id] = {"email": r.email, "profile": r.name, "first": firsts[r.account_id] == r.id}
    return found


@core_api
def local_profile(db, owner):
    """The profile here a backup's `{"email", "profile", "first"}` names (`owners_of`), or None when
    there's no such account. The account's first profile when the profile isn't found."""
    from ..backup.restore import local_owner

    found = local_owner(db, owner)
    return found[1] if found is not None else None


@core_write("details")
def set_spoken_language(db, owner, code):
    """Set a video's or a series' spoken language (`videos.spoken_language`, `series.spoken_language`): an ISO 639-1
    code, `NO_SPEECH`, or None for "as it would be anyway". Anything else is refused with ValueError."""
    if code is not None and code not in LANGUAGE_CODES | {NO_SPEECH}:
        raise ValueError(f"No language {code!r}")
    owner.spoken_language = code
    db.flush()


def _caller():
    """The plugin whose scope this runs in (it takes no part in the change it makes), or None for the core."""
    policy = access.current()
    return policy.name if policy is not None else None


def change_video(db, video, changes, *, source, spoken_language=None):
    """Write a video's metadata (`meta.apply_changes`: title, year, description, a field's values; genres go
    through the library's mappings), and its spoken language when given, as the core's own edits do: other plugins
    take part around it (`changing`). Returns whether anything changed."""
    return _change_video(db, video, changes, source, spoken_language, _caller())


@core_write("details")
def _change_video(db, video, changes, source, spoken_language, caller):
    from .. import plugin_host

    with plugin_host.changing(db, [video], skip=caller):
        changed = meta.apply_changes(db, video, changes, source=source) if changes else False
        if spoken_language is not None and spoken_language != video.spoken_language:
            video.spoken_language = spoken_language
            changed = True
        db.flush()
    return changed


def change_series(db, series, *, description=None, spoken_language=None):
    """Write a series' description or spoken language, with other plugins taking part (`changing`) for its
    episodes (the first 500, as a page of them)."""
    return _change_series(db, series, description, spoken_language, _caller())


@core_write("details")
def _change_series(db, series, description, spoken_language, caller):
    from sqlalchemy import select

    from .. import plugin_host
    from ..models import Video

    videos = list(db.scalars(select(Video).where(Video.series_id == series.id).limit(500))) if spoken_language else []
    with plugin_host.changing(db, videos, skip=caller):
        if description is not None:
            series.description = description
        if spoken_language is not None:
            series.spoken_language = spoken_language
        db.flush()


@core_api
def values_of(db, video_ids):
    """`{video_id: {field_key: [values]}}` (`meta.values_of`)."""
    return meta.values_of(db, video_ids)


@core_api
def resolve_genres(db, terms):
    """What these terms are as the library's genres (`names`), and those with no mapping yet (`unmapped`)."""
    return genres.resolve(db, terms)


@core_write("details")
def store_poster(db, owner, image):
    """A poster image (bytes) cropped to the library's poster shape and set on a video or a series. Returns
    `(written, old)`: whether it was, and the value it replaced, whose files go once the change commits
    (`remove_art`). ffmpeg does the cropping; an image it can't read isn't written."""
    from ..models import Video

    kind = "video" if isinstance(owner, Video) else "series"
    width, height = art.SHAPES["poster"][1][0][1:]
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "in", Path(folder) / "out.jpg"
        source.write_bytes(image)
        done = run_tool(
            ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-vf",
             f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
             "-frames:v", "1", "-q:v", "3", str(target)],
            timeout=30,
        )  # fmt: skip
        if done is None or done.returncode != 0 or not target.is_file():
            return False, None
        value = art.adopt(current_app.config["DATA_DIR"], kind, owner.id, "poster", {"": target.read_bytes()})
    if not value:
        return False, None
    if kind == "video":
        old = meta.set_poster(db, owner, value)
    else:
        old, owner.art_poster = owner.art_poster, value
    db.flush()
    return True, old


@core_write("details")
def remove_art(values):
    """Delete the files of images a committed change replaced (`store_poster`'s `old`)."""
    for value in values:
        if value:
            art.remove(current_app.config["DATA_DIR"], value)


def art_token(value):
    """The cache-busting token of an image, for its address."""
    return art.token(value)
