"""The Metadata list's filters: read from the URL and compiled to one index range.

Filters are a view (a kind), field values, a year range or "no year", a folder, a series, a scan's new videos,
a Needs review group and words in the title or description. Every value must match.

The listing is driven by the narrowest index range it can start from; the rest are checks on the
rows that range returns:
- a series: `ix_videos_series (series_id, visible, season_no, episode_no, id)`, in episode order
- a folder: the unique `media_files.path` index, in path order
- a scan's new videos: `ix_videos_added (visible, id)`, the id range the scan recorded, newest first
- a Needs review group: its `review_items` primary-key range `(group_id, video_id)`, oldest first, playable only
- otherwise the rules compiler: the value with the fewest videos, or the whole visible library, in the
  chosen order. "No year" is an equality on `year_missing`, which follows `visible` in the year indexes,
  so it forces a year order.
Text is the approved search scan over the rows of that range.
"""

from dataclasses import dataclass, field, replace

from sqlalchemy import select, text

from .. import public_ids
from ..models import ReviewGroup, ScanRun, Series
from . import lists, meta, review, rules
from .paging import ORDERS, Listing, listing_sql

VIEWS = {
    "all": ("Everything", None),
    "movies": ("Movies", "movie"),
    "episodes": ("Episodes", "episode"),
    "other": ("Other videos", "video"),
    # Other videos in visible sets (`library.sets`): their kind link is on the internal `in_set` value.
    "sets": ("In sets", meta.IN_SET),
}
SORTS = ("title", "title_desc", "newest", "oldest", "added")
DEFAULT_SORT = "title"
# What a fixed order is called when a series, folder, scan or Needs review group drives the list.
FIXED_ORDERS = {"series": "Season and episode", "folder": "Path", "scan": "Newest added", "review": "Order imported"}
MAX_VALUES = 8


@dataclass
class Filters:
    view: str = "all"
    values: list = field(default_factory=list)  # [(field_key, value)]
    year: tuple | None = None
    no_year: bool = False
    folder: str = ""
    series_id: int | None = None
    series_title: str = ""
    season: int | None = None  # only with a series
    text: str = ""
    sort: str = DEFAULT_SORT
    scan_id: int | None = None
    scan_range: tuple | None = None  # (after id, up to id): the videos that scan added
    review_id: int | None = None  # a Needs review group (`review_groups.id`)
    review_label: str = ""

    @property
    def kind(self):
        return VIEWS[self.view][1]

    def args(self, **changes):
        """Query arguments for this list, with `changes` applied: for links and hidden form fields."""
        state = {
            "view": self.view,
            "f": [f"{key}:{value}" for key, value in self.values],
            "year": f"{self.year[0]}-{self.year[1]}" if self.year else "",
            "noyear": "1" if self.no_year else "",
            "folder": self.folder,
            "series": public_ids.encode("series", self.series_id) if self.series_id else "",
            "season": str(self.season) if self.season is not None and self.series_id else "",
            "q": self.text,
            "sort": self.sort,
            "scan": str(self.scan_id) if self.scan_id else "",
            "review": str(self.review_id) if self.review_id else "",
        }
        state.update(changes)
        return {key: value for key, value in state.items() if value not in ("", None, [], "all")}

    def without_value(self, key, value):
        return self.args(f=[f"{k}:{v}" for k, v in self.values if (k, v) != (key, value)])

    def with_value(self, key, value):
        if (key, value) in self.values:
            return self.without_value(key, value)
        return self.args(f=[f"{k}:{v}" for k, v in self.values] + [f"{key}:{value}"])

    def chips(self, fields):
        """`[(label, args without it)]` for every active filter but the view."""
        found = []
        for key, value in self.values:
            label = fields[key].label if key in fields else key
            found.append((f"{label}: {value}", self.without_value(key, value)))
        if self.year:
            found.append((f"{self.year[0]}–{self.year[1]}", self.args(year="")))
        if self.no_year:
            found.append(("No year", self.args(noyear="")))
        if self.series_id:
            found.append((f"Series: {self.series_title}", self.args(series="", season="")))
        if self.series_id and self.season is not None:
            found.append((f"Season {self.season}", self.args(season="")))
        if self.folder:
            found.append((f"Folder: {self.folder}", self.args(folder="")))
        if self.text:
            found.append((f"“{self.text}”", self.args(q="")))
        if self.scan_id:
            found.append((f"From scan #{self.scan_id}", self.args(scan="")))
        if self.review_id:
            found.append((f"Needs review: {self.review_label}", self.args(review="")))
        return found


def _year(raw):
    low, sep, high = (raw or "").partition("-")
    try:
        low, high = int(low), int(high if sep else low)
    except ValueError:
        return None
    if not (1800 <= low <= 2200 and 1800 <= high <= 2200):
        return None
    return (low, high) if low <= high else (high, low)


def parse(db, args):
    """Filters from request arguments. Anything malformed or unknown is dropped, never an error.

    A rail search form sends `field` and `value`; they're added like any other value.
    """
    view = args.get("view", "all")
    filters = Filters(view=view if view in VIEWS else "all")
    raw = list(args.getlist("f"))
    if args.get("field") and meta.clean_text(args.get("value", "")):
        raw.append(f"{args.get('field')}:{args.get('value')}")
    pairs = []
    for item in raw:
        key, _, value = item.partition(":")
        value = meta.clean_text(value)
        if key and value and (key, value) not in pairs:
            pairs.append((key, value))
    fields = meta.fields_by_key(db, {key for key, _value in pairs})
    filters.values = [(k, v) for k, v in pairs if k in fields and k != meta.KIND_FIELD][:MAX_VALUES]
    filters.year = _year(args.get("year"))
    if filters.year is None and (args.get("year_from") or args.get("year_to")):
        # The rail's two year boxes; either one alone means that single year.
        low, high = args.get("year_from") or args.get("year_to"), args.get("year_to") or args.get("year_from")
        filters.year = _year(f"{low.strip()}-{high.strip()}")
    filters.no_year = args.get("noyear") == "1"
    folder = (args.get("folder") or "").strip().strip("/")
    filters.folder = f"{folder}/" if folder else ""
    series = None
    series_id = public_ids.decode("series", args.get("series") or "")
    if series_id is not None:
        series = db.get(Series, series_id)
    elif meta.clean_text(args.get("series_title", "")):
        # The rail's series box: the unique title index, one seek.
        series = db.scalar(select(Series).where(Series.title == meta.clean_text(args.get("series_title"))))
    if series is not None:
        filters.series_id, filters.series_title = series.id, series.title
        season = (args.get("season") or "").strip()
        filters.season = int(season) if season.isdigit() else None
    filters.text = meta.clean_text(args.get("q", ""))[:200]
    scan = (args.get("scan") or "").strip()
    if scan.isdigit():
        # The run's recorded id range: one primary-key seek. Runs from before it was recorded have none.
        run = db.get(ScanRun, int(scan))
        if run is not None and run.video_id_before is not None and run.video_id_after is not None:
            filters.scan_id, filters.scan_range = run.id, (run.video_id_before, run.video_id_after)
    group_id = (args.get("review") or "").strip()
    if group_id.isdigit():
        # The group by primary key, and a guessed series' title by its own.
        group = db.get(ReviewGroup, int(group_id))
        if group is not None:
            filters.review_id = group.id
            filters.review_label = review.label(group, review.series_titles(db, [group]))
    sort = args.get("sort", DEFAULT_SORT)
    filters.sort = sort if sort in SORTS else DEFAULT_SORT
    return filters


@dataclass
class Found:
    """A compiled list: its listing, the column holding video ids, and how it's ordered."""

    listing: Listing
    id_column: str
    query: rules.Query
    fixed_order: str | None  # a FIXED_ORDERS key when the driver decides the order
    simple: bool  # the listing is the rules compiler's own, so `query.count` applies


def _conditions(db, filters):
    keys = {key for key, _value in filters.values}
    fields = meta.fields_by_key(db, keys | {meta.KIND_FIELD})
    match = []
    if filters.kind and meta.KIND_FIELD in fields:
        match.append({"field": meta.KIND_FIELD, "op": "is", "value": filters.kind})
    for key, value in filters.values:
        match.append({"field": key, "op": "has" if fields[key].multi else "is", "value": value})
    if filters.year:
        match.append({"field": rules.YEAR, "op": "between", "value": list(filters.year)})
    if filters.text:
        match.append({"field": rules.TEXT, "op": "contains", "value": filters.text})
    return match


# A row's video is in the Needs review group: one seek on the `review_items` primary key.
_IN_GROUP = "EXISTS (SELECT 1 FROM review_items ri WHERE ri.group_id = :review_group AND ri.video_id = {id_column})"


def _residuals(listing, query, filters, id_column):
    """Every condition as a check on the rows of a listing some other index drives."""
    value_ids = ([query.driver.id] if query.driver is not None else []) + list(query.positives)
    for i, value_id in enumerate(value_ids):
        listing = listing.also(rules.value_condition(id_column, f"r{i}", exists=True), **{f"r{i}": value_id})
    for i, value_id in enumerate(query.negatives):
        listing = listing.also(rules.value_condition(id_column, f"x{i}", exists=False), **{f"x{i}": value_id})
    if query.empty:
        listing = listing.also("0")
    if query.year is not None:
        listing = listing.also("+d.year_asc BETWEEN :year_lo AND :year_hi", year_lo=query.year[0], year_hi=query.year[1])
        listing = listing.also("+d.year_missing = 0")
    if filters.no_year:
        listing = listing.also("+d.year_missing = 1")
    if filters.review_id is not None and id_column == "d.id":
        listing = listing.also(_IN_GROUP.format(id_column=id_column), review_group=filters.review_id)
    if filters.scan_range is not None and id_column == "d.id":
        listing = listing.also("+d.id > :scan_lo AND +d.id <= :scan_hi", scan_lo=filters.scan_range[0], scan_hi=filters.scan_range[1])
    if query.search_text is not None:
        listing = rules.with_text(listing, id_column, query.search_text)
    return listing


def compile_filters(db, filters):
    query = rules.compile_rules(db, {"match": _conditions(db, filters), "sort": filters.sort})
    if filters.series_id is not None:
        listing = _residuals(lists.series_episodes(filters.series_id, filters.season), query, filters, "d.id")
        return Found(listing, "d.id", query, "series", False)
    if filters.folder:
        listing = _residuals(lists.folder(filters.folder), query, filters, "d.id")
        return Found(listing, "d.id", query, "folder", False)
    if filters.scan_range is not None:
        # A scan adds few videos: its id range is narrower than anything but a series or a folder.
        unbounded = replace(filters, scan_range=None)
        listing = _residuals(lists.added_between(*filters.scan_range), query, unbounded, "d.id")
        return Found(listing, "d.id", query, "scan", False)
    if filters.review_id is not None:
        # A group's videos: its range of `review_items`, narrower than anything but a series, a folder or a scan.
        unbounded = replace(filters, review_id=None)
        listing = _residuals(lists.review_group(filters.review_id), query, unbounded, "d.id")
        return Found(listing, "d.id", query, "review", False)
    sort = filters.sort
    if filters.no_year and sort not in ("newest", "oldest"):
        sort = "newest"
    listing = query.listing(sort)
    id_column = query.id_column()
    simple = True
    if filters.no_year:
        listing = listing.also("0" if query.year is not None else "d.year_missing = 1")
        simple = False
    return Found(listing, id_column, query, None, simple)


def count(db, found):
    """How many videos match: a stored total or the counted range (see `rules.Query.count`)."""
    if found.simple:
        return found.query.count(db)
    sql, params = count_sql(found.listing)
    return db.scalar(text(sql), params)


def count_sql(listing):
    """Count a listing's rows by walking it in its own order, so it reads the same index range a page does.

    (A bare `count(*)` lets SQLite pick any index, and on small tables it may pick none.)
    """
    sql, params = listing_sql(listing, comparison=None, ascending=not listing.descending, limit=None)
    return f"SELECT count(*) FROM ({sql} LIMIT -1)", params


def sort_label(found, filters):
    if found.fixed_order:
        return FIXED_ORDERS[found.fixed_order]
    return ORDERS[filters.sort].label


def key_of(db, found, video_id):
    """The listing's sort key for one video, for previous/next: one seek. None if it isn't in the list."""
    listing = found.listing.also(f"{found.id_column} = :_current", _current=video_id)
    sql = f"SELECT {', '.join(listing.keys)} FROM {listing.from_} WHERE {' AND '.join(listing.where)} LIMIT 1"
    row = db.execute(text(sql), listing.params).first()
    return list(row) if row is not None else None
