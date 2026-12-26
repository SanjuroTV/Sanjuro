"""Cards, built in bulk: one read per table for every card on the page, however many there are.

A page collects the ids its rows returned, makes one `Cards` for all of them, then asks it for each row's cards.
See `.cursor/rules/database-efficiency.mdc` ("Read in bulk").

A video card:

    {"id": public id, "kind": "movie" | "episode" | "video", "title", "year", "duration_s",
     "episode": {"series": public id, "series_title", "series_listed", "season", "number"} or None,
     "image": {"still": URL, "wide": URL, "poster": URL or None},
     "shape": "poster" for a movie when the profile shows posters (`prefs.POSTERS`), else "still",
     "progress": {"position_s", "completed", "times_finished"} or None: `completed` is finished and not partway through
                 again, `times_finished` above 0 is watched, which stays while it's watched again,
     "saved": in My List, "series_saved": an episode's series is in My List,
     "set": {"id", "title", "saved": the set is in My List} for a video in a visible set, else None,
     "genres": [names] (only when asked for)}

A series card:

    {"id", "title", "episodes": visible episodes, "seasons": numbered seasons with one (not season 0), "saved",
     "started": this person has watched some of it (its card's picture goes straight to playing),
     "times_finished": how many times they've seen all of it, as it is now (above 0: watched; `library/finished.py`),
     "image": {"poster": URL or None, "still": URL or None, "wide": URL or None},
     "shape": "poster" when the profile shows posters (`prefs.POSTERS`), else "still"}

A poster-shaped card without a poster (`image.poster` None) is drawn on the page from its still and title. Cards
are poster-shaped only where the page asks for them (`Cards(posters=True)`: rows of movies or series alone), and a
row shows one shape (`one_shape`, `stills`): never posters beside stills.

`still` is the chosen still, else the first episode's. A My List or hand-ordered collection entry is
`{"kind": "video" | "series", "item": the entry's id, "card": its card}`.

A plugin's shelf on a title's page (`plugin_host.shelves`) is `{"plugin", "key", "title", "entries"}`, its entries
`{"kind": "video" | "series", "card"}` (`Cards.shelves`), at most `SHELF`.

A collection card:

    {"id", "title", "smart", "library": a library collection, "visibility": "public" | "private",
     "count": a hand-ordered one's entries (None for smart ones),
     "owner": someone else's profile name ("someone" when theirs wasn't found), when asked for, else None,
     "image": {"still": the chosen still's URL or None, "tiles": up to four of its first pictures' URLs}}
"""

from flask import g, url_for
from sqlalchemy import select

from ... import prefs, public_ids
from ...db import get_db
from ...library import art, collection_store, lists, loaders, meta, sets
from ...models import Profile, SeriesResumePoint, WatchProgress
from ..common import can_create_collections, videos_for

# The most cards a plugin's shelf on a title's page shows.
SHELF = 12


def _art_v(value):
    return {"v": art.token(value)} if value else {}


def detail_poster(owner, url):
    """A movie's or series' poster for its own page, whatever the Posters preference says: `url` with the poster's
    version, or None when it has none (a lookup's or chosen one, else the folder's poster.jpg)."""
    if not (owner.art_poster or owner.poster_path):
        return None
    return url + (f"?v={art.token(owner.art_poster)}" if owner.art_poster else "")


def stills(cards):
    """Show these cards as stills (a row that mixes kinds, or one about watching, like Continue watching). Returns
    them."""
    for card in cards:
        if card.get("shape") == "poster":
            card["shape"] = "still"
            card["image"]["poster"] = None
    return cards


def one_shape(cards):
    """One shape for a row: posters only when every card is one, else stills. Returns the cards."""
    cards = list(cards)
    if any(card.get("shape") != "poster" for card in cards):
        stills(cards)
    return cards


def watch_later_id(db):
    """This person's My List collection id, looked up once per request."""
    if "watch_later_id" not in g:
        g.watch_later_id = collection_store.watch_later_id(db, g.profile.id)
    return g.watch_later_id


def is_episode(video):
    return video.kind == "episode" and video.series_id is not None


def my_list_saved(videos=(), series=()):
    """`(video ids, series ids, set ids)` in this person's My List, for the cards on one shelf.

    Episodes bring their series along, and videos in a set their set, for the card's menu. One seek for the list
    per request, then one statement per card list for whatever isn't already known
    (`collection_store.saved_with_sets_in`).
    """
    if not can_create_collections() or not (videos or series):
        return set(), set(), set()
    db = get_db()
    collection_id = watch_later_id(db)
    if collection_id is None:
        return set(), set(), set()
    known_videos = g.setdefault("my_list_videos", {})
    known_series = g.setdefault("my_list_series", {})
    known_sets = g.setdefault("my_list_sets", {})
    video_ids = [video.id for video in videos]
    series_ids = [show.id for show in series] + [video.series_id for video in videos if is_episode(video)]
    set_ids = [video.set_id for video in videos if video.set_id is not None and video.kind == "video"]
    wanted_videos = [i for i in dict.fromkeys(video_ids) if i not in known_videos]
    wanted_series = [i for i in dict.fromkeys(series_ids) if i not in known_series]
    wanted_sets = [i for i in dict.fromkeys(set_ids) if i not in known_sets]
    if wanted_videos or wanted_series or wanted_sets:
        saved_videos, saved_series, saved_sets = collection_store.saved_with_sets_in(
            db, collection_id, wanted_videos, wanted_series, wanted_sets
        )
        known_videos.update((i, i in saved_videos) for i in wanted_videos)
        known_series.update((i, i in saved_series) for i in wanted_series)
        known_sets.update((i, i in saved_sets) for i in wanted_sets)
    return (
        {i for i in video_ids if known_videos[i]},
        {i for i in series_ids if known_series[i]},
        {i for i in set_ids if known_sets[i]},
    )


def started_series(series_ids):
    """`{series_id: times_finished}` for the series of these this person has a resume pointer into, and how many times
    they've seen all of each: one statement per card list, `profile_id = ? AND series_id IN (...)` on the `series_resume_points` primary key."""
    profile = g.get("profile")
    ids = list(dict.fromkeys(series_ids))
    if not ids or profile is None:
        return {}
    rows = get_db().execute(
        select(SeriesResumePoint.series_id, SeriesResumePoint.times_finished).where(
            SeriesResumePoint.profile_id == profile.id, SeriesResumePoint.series_id.in_(ids)
        )
    )
    return {series_id: times for series_id, times in rows}


def progress_of(videos):
    """`{video_id: (position_s, completed, times_finished)}` for the videos this person has started.

    One statement per card list for ids not already looked up this request:
    `profile_id = ? AND video_id IN (...)` on the `watch_progress` primary key.
    """
    profile = g.get("profile")
    if not videos or profile is None:
        return {}
    known = g.setdefault("progress_known", {})
    wanted = [video.id for video in videos if video.id not in known]
    if wanted:
        rows = get_db().execute(
            select(
                WatchProgress.video_id, WatchProgress.position_s, WatchProgress.completed, WatchProgress.times_finished
            ).where(WatchProgress.profile_id == profile.id, WatchProgress.video_id.in_(wanted))
        )
        found = {video_id: (position or 0, bool(completed), times) for video_id, position, completed, times in rows}
        known.update((video_id, found.get(video_id)) for video_id in wanted)
    return {video.id: known[video.id] for video in videos if known[video.id]}


def entry_ids(rows):
    """`(video ids, series ids, set ids)` of `lists.collection_entries` rows, for the `Cards` that draws them."""
    return (
        [row[1] for row in rows if row[1]],
        [row[2] for row in rows if row[2]],
        [row[4] for row in rows if len(row) > 4 and row[4]],
    )


class Cards:
    """The cards for these videos and series, read together.

    Videos with their series (`videos_for`), the series, their first episodes, this person's progress and My List:
    one statement each, and which of the series this person has started. Genres too when `genres` is set (movie
    cards on Movies show two). Collections with their
    covers and entry counts, and with `owners`, the profile names of the ones that are someone else's. Without
    `progress` (a collection's editor tiles), cards carry none and it isn't read; likewise without `my_list`
    (a hidden video's page, which offers no +).
    """

    def __init__(self, db, video_ids=(), series_ids=(), *, genres=False, collection_ids=(), owners=False, progress=True, my_list=True, posters=False):
        self._videos = {video.id: video for video in videos_for(db, video_ids)}
        self._series = {show.id: show for show in loaders.load_series(db, series_ids)}
        self._firsts = lists.episode_thumbs(db, list(self._series))
        self._seasons = lists.season_counts(db, list(self._series))
        videos, shows = list(self._videos.values()), list(self._series.values())
        self._progress = progress_of(videos) if progress else {}
        self._started = started_series(list(self._series)) if progress else {}
        self._saved_videos, self._saved_series, self._saved_sets = (
            my_list_saved(videos, shows) if my_list else (set(), set(), set())
        )
        self._genres = meta.genres_of(db, list(self._videos)) if genres else None
        # Posters, where the page asks for them and the watching profile shows them; movies' (a lookup's or a chosen
        # one) are on their rows.
        profile = g.get("profile")
        self._poster_mode = bool(posters and profile is not None and prefs.value(db, profile.id, prefs.POSTERS.key))
        # The sets the videos are in (`library.sets`), for "In <set>"; read with the collections, in one statement.
        collection_ids = list(collection_ids)
        set_ids = {video.set_id for video in videos if video.set_id is not None and video.kind == "video"}
        read = {c.id: c for c in loaders.load_collections(db, collection_ids + sorted(set_ids - set(collection_ids)))}
        self._sets = {i: read[i] for i in set_ids if i in read}
        self._collections = {i: read[i] for i in collection_ids if i in read}
        collections = list(self._collections.values())
        self._covers = lists.collection_covers(db, collections)
        self._counts = lists.collection_counts(db, collections)
        self._owners = None
        if owners:
            me = getattr(g.get("profile"), "id", None)
            theirs = {c.owner_id for c in collections if c.owner_id is not None and c.owner_id != me}
            found = db.execute(select(Profile.id, Profile.name).where(Profile.id.in_(theirs))).all() if theirs else []
            self._owners = dict(found)

    def video(self, video_id, *, hidden=False):
        """The card for one video, or None when it wasn't read or is hidden (unless `hidden`: the watch page
        shows a hidden video to library editors)."""
        video = self._videos.get(video_id)
        if video is None or (not video.visible and not hidden):
            return None
        ref = public_ids.encode("video", video.id)
        art_v = _art_v(video.art_still)
        seen = self._progress.get(video.id)
        card = {
            "id": ref,
            "kind": video.kind,
            "title": video.title,
            "year": video.year,
            "duration_s": video.duration_s,
            "episode": None,
            "image": {
                "still": url_for("browse.thumb", video_id=video.id, **art_v),
                "wide": url_for("browse.thumb", video_id=video.id, size="wide", **art_v),
            },
            "progress": {"position_s": seen[0], "completed": seen[1], "times_finished": seen[2]} if seen else None,
            "saved": video.id in self._saved_videos,
            "series_saved": False,
            "set": None,
        }
        card["shape"] = "still"
        card["image"]["poster"] = None
        if self._poster_mode and video.kind == "movie":
            card["shape"] = "poster"
            poster = video.art_poster
            if poster or video.poster_path:
                card["image"]["poster"] = url_for("browse.video_poster", video_id=video.id, **_art_v(poster))
        in_set = self._sets.get(video.set_id) if video.kind == "video" else None
        if in_set is not None:
            card["set"] = {
                "id": public_ids.encode("collection", in_set.id),
                "title": in_set.title,
                "saved": in_set.id in self._saved_sets,
            }
        if video.kind == "episode" and video.series is not None:
            card["episode"] = {
                "series": public_ids.encode("series", video.series_id),
                "series_title": video.series.title,
                "series_listed": bool(video.series.listed),
                "season": video.season_no,
                "number": video.episode_no,
            }
            card["series_saved"] = video.series_id in self._saved_series
        if self._genres is not None:
            card["genres"] = self._genres.get(video.id, [])
        return card

    def featured(self, video_id, *, hidden=False):
        """A video card for a showcase's carousel or a page about one video: the card, and its `description`."""
        card = self.video(video_id, hidden=hidden)
        if card is not None:
            card["description"] = self._videos[video_id].description
        return card

    def videos(self, video_ids):
        """Cards for these videos, in order, skipping any not read or hidden."""
        return [card for card in (self.video(i) for i in video_ids) if card is not None]

    def series(self, series_id):
        """The card for one series, or None when it wasn't read."""
        show = self._series.get(series_id)
        if show is None:
            return None
        if show.art_still:
            still = url_for("browse.series_still", series_id=show.id, **_art_v(show.art_still))
            wide = url_for("browse.series_still", series_id=show.id, size="wide", **_art_v(show.art_still))
        elif show.id in self._firsts:
            still = url_for("browse.thumb", video_id=self._firsts[show.id])
            wide = url_for("browse.thumb", video_id=self._firsts[show.id], size="wide")
        else:
            still = wide = None
        return {
            "id": public_ids.encode("series", show.id),
            "title": show.title,
            "episodes": show.visible_episodes,
            "seasons": self._seasons.get(show.id, 0),
            "saved": show.id in self._saved_series,
            "started": show.id in self._started,
            "times_finished": self._started.get(show.id, 0),
            "image": {
                "poster": (
                    url_for("browse.series_poster", series_id=show.id, **_art_v(show.art_poster))
                    if self._poster_mode and (show.art_poster or show.poster_path)
                    else None
                ),
                "still": still,
                "wide": wide,
            },
            "shape": "poster" if self._poster_mode else "still",
        }

    def featured_series(self, series_id):
        """A series card for a showcase's carousel: the card, and the series' `description`."""
        card = self.series(series_id)
        if card is not None:
            card["description"] = self._series[series_id].description
        return card

    def series_list(self, series_ids):
        return [card for card in (self.series(i) for i in series_ids) if card is not None]

    def shelves(self, shelves):
        """Plugins' shelves on a title's page (`plugin_host.shelves`), their items' cards read with the page's:
        `[{"plugin", "key", "title", "entries"}]`. What's hidden or unlisted since is left out, and so is a shelf
        left with nothing."""
        found = []
        for shelf in shelves:
            rows = [(None, i if kind == "video" else None, i if kind == "series" else None, 0) for kind, i in shelf["items"]]
            entries = [{"kind": e["kind"], "card": e["card"]} for e in self.entries(rows)][:SHELF]
            one_shape([entry["card"] for entry in entries])
            if entries:
                found.append({"plugin": shelf["plugin"], "key": shelf["key"], "title": shelf["title"], "entries": entries})
        return found

    def entries(self, rows):
        """Cards for a hand-ordered collection's entries, `(id, video_id, series_id, position, entry_set_id)` rows
        (`lists.collection_entries`), in order. A set's entry needs its collection read (`collection_ids`; see
        `entry_ids`).

        Hidden videos and unlisted series are left out, and so is a series with no visible episode, and a set
        that's hidden or no longer a set.
        """
        found = []
        for item_id, video_id, series_id, _position, *rest in rows:
            set_id = rest[0] if rest else None
            if set_id:
                shown = self._collections.get(set_id)
                if shown is None or not sets.active(shown):
                    continue
                found.append({"kind": "collection", "item": item_id, "card": self.collection(set_id)})
            elif video_id:
                card = self.video(video_id)
                if card is not None:
                    found.append({"kind": "video", "item": item_id, "card": card})
            elif series_id:
                show = self._series.get(series_id)
                if show is None or not show.listed or series_id not in self._firsts:
                    continue
                found.append({"kind": "series", "item": item_id, "card": self.series(series_id)})
        return found

    def collection(self, collection_id):
        """The card for one collection, or None when it wasn't read."""
        collection = self._collections.get(collection_id)
        if collection is None:
            return None
        owner = None
        me = getattr(g.get("profile"), "id", None)
        if self._owners is not None and collection.owner_id is not None and collection.owner_id != me:
            owner = self._owners.get(collection.owner_id, "someone")
        still = (
            url_for("browse.collection_thumb", collection_id=collection.id, **_art_v(collection.art_still))
            if collection.art_still
            else None
        )
        return {
            "id": public_ids.encode("collection", collection.id),
            "title": collection.title,
            "smart": collection.is_smart,
            "set": bool(collection.is_set),
            "library": collection.owner_id is None,
            "visibility": collection.visibility,
            "count": self._counts.get(collection.id),
            "owner": owner,
            "image": {
                "still": still,
                "tiles": [url_for("browse.thumb", video_id=i) for i in self._covers.get(collection.id, [])[:4]],
            },
        }

    def collections(self, collection_ids):
        return [card for card in (self.collection(i) for i in collection_ids) if card is not None]
