"""Collection rules: validation and compilation to index range reads.

A rule set is `{"match": [conditions], "sort": order}`; every condition must
match. The compiler drives the query from the positive value condition with the
fewest visible videos and checks the others with primary-key probes, so a page
reads one index range in display order. With no positive condition it drives
from the whole visible library. Text `contains` is the only condition that
reads every row it's given; it's approved for searches only.
"""

from dataclasses import dataclass, field

from sqlalchemy import func, select, text

from ..models import FieldValue, LibraryStats, VideoValue
from . import meta
from .paging import DEFAULT_ORDER, ORDERS, Listing, order_named

MAX_CONDITIONS = 20
YEAR = "year"
TEXT = "text"
VALUE_OPS = {"is", "is_not", "has", "has_not"}
POSITIVE_OPS = {"is", "has"}
OP_LABELS = {
    "is": "is",
    "is_not": "is not",
    "has": "has",
    "has_not": "doesn't have",
    "between": "between",
    "contains": "contains",
}


class RuleError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


def validate(db, rules):
    """Return normalized rules or raise RuleError listing every problem."""
    errors = []
    if not isinstance(rules, dict):
        raise RuleError(["Rules must be an object."])
    match = rules.get("match", [])
    sort = rules.get("sort", DEFAULT_ORDER)
    if sort not in ORDERS:
        errors.append(f"Unknown order {sort!r}.")
    if not isinstance(match, list):
        raise RuleError(["`match` must be a list of conditions."])
    if len(match) > MAX_CONDITIONS:
        errors.append(f"At most {MAX_CONDITIONS} conditions.")
    keys = {c.get("field") for c in match if isinstance(c, dict)} - {YEAR, TEXT, None}
    fields = meta.fields_by_key(db, keys)
    normalized = []
    for position, condition in enumerate(match, start=1):
        if not isinstance(condition, dict):
            errors.append(f"Condition {position} isn't an object.")
            continue
        key, op, value = condition.get("field"), condition.get("op"), condition.get("value")
        if key == YEAR:
            if op != "between" or not _year_range(value):
                errors.append(f"Condition {position}: year needs `between` with two years.")
                continue
            low, high = sorted(int(v) for v in value)
            normalized.append({"field": YEAR, "op": "between", "value": [low, high]})
        elif key == TEXT:
            words = meta.clean_text(value or "") if isinstance(value, str) else ""
            if op != "contains" or not words:
                errors.append(f"Condition {position}: text needs `contains` with some words.")
                continue
            normalized.append({"field": TEXT, "op": "contains", "value": words})
        elif key in fields:
            f = fields[key]
            if op not in VALUE_OPS:
                errors.append(f"Condition {position}: {f.label} uses is, is not, has or doesn't have.")
                continue
            # "is" and "has" mean the same; the field's kind picks the word, so rules survive a field
            # changing from one value to several.
            positive = op in POSITIVE_OPS
            op = ("has" if positive else "has_not") if f.multi else ("is" if positive else "is_not")
            cleaned = meta.clean_values(value if isinstance(value, str) else None)
            if len(cleaned) != 1:
                errors.append(f"Condition {position}: {f.label} needs a value.")
                continue
            normalized.append({"field": key, "op": op, "value": cleaned[0]})
        else:
            errors.append(f"Condition {position}: unknown field {key!r}.")
    if errors:
        raise RuleError(errors)
    return {"match": normalized, "sort": sort}


def _year_range(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(v, int) and not isinstance(v, bool) and 1800 <= v <= 2200 for v in value)
    )


@dataclass
class Query:
    """Compiled rules. Build listings in any order, count, and check membership."""

    sort: str
    empty: bool = False
    driver: FieldValue | None = None
    positives: list = field(default_factory=list)
    negatives: list = field(default_factory=list)
    year: tuple[int, int] | None = None
    search_text: str | None = None

    @property
    def is_search(self):
        return self.search_text is not None

    def listing(self, order_name=None):
        order = order_named(order_name or self.sort)
        if self.driver is not None:
            listing = Listing(
                from_="video_values d",
                where=("d.value_id = :driver", "d.visible = 1"),
                keys=tuple(f"d.{role}" for role in order.roles) + ("d.video_id",),
                select=("d.video_id",),
                params={"driver": self.driver.id},
                descending=order.descending,
            )
            id_column = "d.video_id"
        else:
            listing = Listing(
                from_="videos d",
                where=("d.visible = 1",),
                keys=tuple(f"d.{role}" for role in order.roles) + ("d.id",),
                select=("d.id",),
                descending=order.descending,
            )
            id_column = "d.id"
        if self.empty:
            listing = listing.also("0")
        for i, value_id in enumerate(self.positives):
            listing = listing.also(value_condition(id_column, f"p{i}", exists=True), **{f"p{i}": value_id})
        for i, value_id in enumerate(self.negatives):
            listing = listing.also(value_condition(id_column, f"n{i}", exists=False), **{f"n{i}": value_id})
        if self.year is not None:
            low, high = self.year
            if order.name == "newest":
                listing = listing.also("d.year_missing = 0")
                listing = listing.also("d.year_desc BETWEEN :year_lo AND :year_hi", year_lo=-high, year_hi=-low)
            elif order.name == "oldest":
                listing = listing.also("d.year_missing = 0")
                listing = listing.also("d.year_asc BETWEEN :year_lo AND :year_hi", year_lo=low, year_hi=high)
            else:
                # Unary + keeps SQLite on the order's index; the year only filters rows it walks.
                listing = listing.also("+d.year_asc BETWEEN :year_lo AND :year_hi", year_lo=low, year_hi=high)
        if self.search_text is not None:
            listing = with_text(listing, id_column, self.search_text)
        return listing

    def id_column(self):
        return "d.video_id" if self.driver is not None else "d.id"

    def count(self, db):
        if self.empty:
            return 0
        simple = not self.positives and self.year is None and self.search_text is None
        if self.driver is not None and simple and not self.negatives:
            return self.driver.video_count
        if self.driver is None and simple:
            total = db.scalar(select(LibraryStats.visible_videos).where(LibraryStats.id == 1)) or 0
            if not self.negatives:
                return total
            excluded = db.scalar(
                select(func.count(func.distinct(VideoValue.video_id))).where(
                    VideoValue.value_id.in_(self.negatives), VideoValue.visible.is_(True)
                )
            )
            return total - excluded
        listing = self.listing("oldest" if self.year is not None else "added")
        sql = f"SELECT count(*) FROM {listing.from_} WHERE {' AND '.join(listing.where)}"
        return db.scalar(text(sql), listing.params)


def value_condition(id_column, param, *, exists):
    """SQL for "this row's video (does or doesn't) have the value `:param`": a seek on `video_values`' primary key."""
    keyword = "EXISTS" if exists else "NOT EXISTS"
    return (
        f"{keyword} (SELECT 1 FROM video_values p_{param} WHERE p_{param}.value_id = :{param} "
        f"AND p_{param}.visible = 1 AND p_{param}.video_id = {id_column})"
    )


def with_text(listing, id_column, words):
    """Add a title/description search: each typed word starts a word of either (`db.words_start`, the
    search box's rule), so "mst" finds "MST3K" but not "broomsticks". Reads every row of the listing:
    approved for searches only."""
    if listing.from_ == "videos d":
        condition = "words_start(d.title, d.description, :q)"
    else:
        condition = f"EXISTS (SELECT 1 FROM videos t WHERE t.id = {id_column} AND words_start(t.title, t.description, :q))"
    return listing.also(condition, q=words)


def compile_rules(db, rules):
    """Compile validated rules. Unknown values make positive conditions match nothing."""
    query = Query(sort=rules.get("sort", DEFAULT_ORDER))
    conditions = rules.get("match", [])
    keys = {c["field"] for c in conditions} - {YEAR, TEXT}
    fields = meta.fields_by_key(db, keys)
    positives = []
    for condition in conditions:
        key, op, value = condition["field"], condition["op"], condition["value"]
        if key == YEAR:
            low, high = value
            if query.year is not None:
                low, high = max(low, query.year[0]), min(high, query.year[1])
            if low > high:
                query.empty = True
            query.year = (low, high)
        elif key == TEXT:
            query.search_text = value if query.search_text is None else f"{query.search_text} {value}"
        else:
            # Saved rules can outlive a deleted field; it then has no values.
            found = meta.find_value(db, fields[key].id, value) if key in fields else None
            if op in POSITIVE_OPS:
                if found is None:
                    query.empty = True
                else:
                    positives.append(found)
            elif found is not None:
                query.negatives.append(found.id)
    if positives:
        positives.sort(key=lambda v: (v.video_count, v.id))
        query.driver = positives[0]
        query.positives = [v.id for v in positives[1:] if v.id != query.driver.id]
    return query


def field_rules(key, multi, value, sort=DEFAULT_ORDER):
    return {"match": [{"field": key, "op": "has" if multi else "is", "value": value}], "sort": sort}


def describe(rules, fields_by_key=None):
    """Plain-language summary of rules for display."""
    labels = fields_by_key or {}
    parts = []
    for c in rules.get("match", []):
        if c["field"] == YEAR:
            parts.append(f"year {c['value'][0]}–{c['value'][1]}")
        elif c["field"] == TEXT:
            parts.append(f"title or description contains “{c['value']}”")
        else:
            label = labels[c["field"]].label if c["field"] in labels else c["field"]
            parts.append(f"{label} {OP_LABELS[c['op']]} “{c['value']}”")
    summary = ", ".join(parts) if parts else "everything"
    return f"{summary}; {ORDERS[rules.get('sort', DEFAULT_ORDER)].label.lower()}"
