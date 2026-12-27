from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    BigInteger,
    Integer,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .fold import fold

ADMIN_ROLE = "admin"
USER_ROLE = "user"
ANONYMOUS_ROLE = "anonymous"

# `collections.purpose` of each person's My List, and its name.
MY_LIST = "watch_later"
MY_LIST_TITLE = "My List"


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column("permission_code", ForeignKey("permissions.code", ondelete="CASCADE"), primary_key=True),
)


class Permission(Base):
    __tablename__ = "permissions"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(Text, default="")


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64, collation="NOCASE"), unique=True)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)

    permissions: Mapped[list[Permission]] = relationship(secondary=role_permissions)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    # How the account signs in, with its password. Required and unique. An account has no username: it's shown by its
    # first profile's name (`accounts.label`), and profile names are unique across the server.
    email: Mapped[str] = mapped_column(String(254, collation="NOCASE"), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    role: Mapped[Role] = relationship(lazy="joined")


class Profile(Base):
    """One person watching on an account (`auth/profiles.py`). What they watch and keep is theirs: watch history,
    resume points, My List and playlists point here; the account keeps the password, role, permissions and devices,
    and who did what in Library. Every account has at least one; the first is named after the account."""

    __tablename__ = "profiles"
    __table_args__ = (
        # The picker: an account's profiles in the order they were made (the rowid follows the key).
        Index("ix_profiles_account", "account_id"),
        # A profile's name is unique across the server (compared without case for A–Z: the column's NOCASE).
        Index("ux_profiles_name_all", "name", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(20, collation="NOCASE"))
    # `#rrggbb` from `profiles.PALETTE`: the avatar's ground when there's no picture.
    color: Mapped[str] = mapped_column(String(7))
    # The stored picture's file name under `$SANJURO_DATA_DIR/avatars/`, or NULL for the letter on the color.
    picture: Mapped[str | None] = mapped_column(String(64))
    # Always 'standard' for now; kid profiles would be another kind.
    kind: Mapped[str] = mapped_column(String(16), default="standard", server_default=text("'standard'"))
    # Their preferences (Autoplay next, subtitles, …) are in `profile_prefs`, through `sanjuro.prefs`.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserPermission(Base):
    __tablename__ = "user_permissions"
    __table_args__ = (Index("ix_user_permissions_granted_by", "granted_by"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    permission_code: Mapped[str] = mapped_column(
        ForeignKey("permissions.code", ondelete="CASCADE"), primary_key=True
    )
    granted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuthSession(Base):
    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Who's watching on this device; NULL until someone picks (Who's watching?), or after their profile goes.
    profile_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ip: Mapped[str | None] = mapped_column(String(45))
    user_agent: Mapped[str | None] = mapped_column(String(512))

    user: Mapped[User] = relationship(lazy="joined")
    profile: Mapped[Profile | None] = relationship(lazy="joined")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# Library. Every list query reads an index range that is already in display
# order; see the "Indexes" section of the library plan before adding queries.


class MediaFolder(Base):
    """A folder under the media folder, with its times when a scan last finished it. The watcher
    (`library/watch.py`) scans the folders whose times have changed since. Kept by scans, not by the migration."""

    __tablename__ = "media_folders"
    __table_args__ = (Index("ix_media_folders_parent", "parent_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Relative to the media folder, with `/`; "" for the media folder itself.
    path: Mapped[str] = mapped_column(Text, unique=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("media_folders.id", ondelete="CASCADE"))
    # NULL until a scan has finished the folder (or while a file in it is still being copied): scanned next poll.
    mtime: Mapped[float | None] = mapped_column(Float)
    # The inode's change time: a copy that keeps times (`rsync -t`) sets `mtime` back when it's done, but not this.
    ctime: Mapped[float | None] = mapped_column(Float)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)


class MediaFile(Base):
    __tablename__ = "media_files"
    __table_args__ = (
        Index("ix_media_files_status_seen", "status", "last_seen_at"),
        Index("ix_media_files_status_path", "status", "path"),
        Index("ix_media_files_folder", "folder_id", "status", "last_seen_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(Text, unique=True)
    size: Mapped[int] = mapped_column(Integer)
    mtime: Mapped[float] = mapped_column(Float)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    probe: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # When a scan first found it gone; set while `status` is "missing", else NULL (`scan.remove_expired`).
    missing_since: Mapped[datetime | None] = mapped_column(DateTime)
    # The folder it's in; set by scans (NULL on files no scan has seen since folders were recorded).
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("media_folders.id", ondelete="SET NULL"))


class SubtitleTrack(Base):
    """One subtitle track of a file, keyed by its fingerprint. The WebVTT is `subtitles/<fingerprint>.<name>`."""

    __tablename__ = "subtitle_tracks"

    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    # `en.vtt`, `en.auto.vtt`, `en.forced.vtt`, `en.2.vtt`, `und.vtt`.
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    language: Mapped[str] = mapped_column(String(32))
    generated: Mapped[bool] = mapped_column(Boolean)
    # How an auto-generated track was made (spoken language, model, when, how long). Empty for a real track.
    note: Mapped[dict | None] = mapped_column(JSON)
    # The sidecar suffix (`en.srt`) or stream index (`0`) a scan copied this from. Empty when a plugin added it.
    origin: Mapped[str | None] = mapped_column(String(255))
    # The sidecar's mtime when it was imported. Empty for a stream or a plugin's track.
    source_mtime_ns: Mapped[int | None] = mapped_column(BigInteger)


class SubtitleExtracted(Base):
    """A file whose text subtitle streams have already been pulled, including one that had none."""

    __tablename__ = "subtitle_extracted"

    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)


class Series(Base):
    __tablename__ = "series"
    __table_args__ = (
        Index("ix_series_listed", "listed", "sort_title", "id"),
        Index("ix_series_added", "listed", "id"),
        Index("ix_series_fold", "fold"),
        # Series' Everything else: listed series with no genre, newest first (`library.series_genres`).
        Index("ix_series_no_genre", "listed", "no_genre", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255, collation="NOCASE"), unique=True)
    sort_title: Mapped[str] = mapped_column(String(255, collation="NOCASE"))
    description: Mapped[str] = mapped_column(Text, default="")
    poster_path: Mapped[str | None] = mapped_column(Text)
    # A frame someone chose (see `library.art`); NULL keeps the automatic image.
    art_still: Mapped[str | None] = mapped_column(Text)
    art_poster: Mapped[str | None] = mapped_column(Text)
    visible_episodes: Mapped[int] = mapped_column(Integer, default=0)
    # The visible episodes' running time in whole seconds (`meta.episode_seconds` each), kept with the count.
    visible_seconds: Mapped[int] = mapped_column(Integer, default=0)
    listed: Mapped[bool] = mapped_column(Boolean, default=False)
    # The title folded for spotting look-alikes (`sanjuro.fold`); kept in step by an ORM event.
    fold: Mapped[str] = mapped_column(Text, default="")
    # The language its episodes speak (see `Video.spoken_language`), and when one was last started.
    spoken_language: Mapped[str | None] = mapped_column(String(16))
    last_watched_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Whether it has no genre (`library.series_genres`, worked out from its episodes): Series' Everything else.
    no_genre: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("1"))


class Video(Base):
    __tablename__ = "videos"
    __table_args__ = (
        Index("ix_videos_title", "visible", "sort_title", "id"),
        Index("ix_videos_newest", "visible", "year_missing", "year_desc", "sort_title", "id"),
        Index("ix_videos_oldest", "visible", "year_missing", "year_asc", "sort_title", "id"),
        Index("ix_videos_added", "visible", "id"),
        Index("ix_videos_series", "series_id", "visible", "season_no", "episode_no", "id"),
        Index("ix_videos_set", "set_id", sqlite_where=text("set_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("media_files.id", ondelete="CASCADE"), unique=True)
    title: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16))
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="SET NULL"))
    season_no: Mapped[int] = mapped_column(Integer, default=0)
    episode_no: Mapped[int] = mapped_column(Integer, default=0)
    year: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="")
    poster_path: Mapped[str | None] = mapped_column(Text)
    # A frame someone chose (see `library.art`); NULL keeps the automatic image.
    art_still: Mapped[str | None] = mapped_column(Text)
    # A provider's poster (`lookups.apply`), for movies and other videos.
    art_poster: Mapped[str | None] = mapped_column(Text)
    # The language spoken, an ISO 639-1 code or "none" for no speech (NULL: the series', then the audio track's
    # tag). Lookups fill it; Captions reads it.
    spoken_language: Mapped[str | None] = mapped_column(String(16))
    duration_s: Mapped[float | None] = mapped_column(Float)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_title: Mapped[str] = mapped_column(Text(collation="NOCASE"))
    year_missing: Mapped[int] = mapped_column(Integer)
    year_asc: Mapped[int] = mapped_column(Integer)
    year_desc: Mapped[int] = mapped_column(Integer)
    # The visible set it's in (`library.sets`), or NULL. Kept by `sets.settle`; `meta` moves its kind link.
    set_id: Mapped[int | None] = mapped_column(ForeignKey("collections.id", ondelete="SET NULL"))

    file: Mapped[MediaFile] = relationship(lazy="joined")
    series: Mapped[Series | None] = relationship()


class ReviewGroup(Base):
    """Something a scan (or a restore) couldn't decide, and the videos it holds: Needs review (`library/review.py`).

    `kind` is `folder` (a folder name to decide: `name` the word, `folder` its path), `series` (a guessed series:
    `series_id`, and its id again as `name`, so one unique index finds every group), or one group each of
    `changed`, `ambiguous` and `restored`. `name` and `folder` are '' where they don't apply. `videos` counts the
    group's visible videos; a group with no videos at all is deleted."""

    __tablename__ = "review_groups"
    __table_args__ = (
        Index("ux_review_groups_key", "kind", "name", "folder", unique=True),
        # For ON DELETE CASCADE when a series is deleted.
        Index("ix_review_groups_series", "series_id", sqlite_where=text("series_id IS NOT NULL")),
        Index("ix_review_groups_list", "kind", "videos", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(Text, default="")
    folder: Mapped[str] = mapped_column(Text, default="")
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    videos: Mapped[int] = mapped_column(Integer, default=0)


class ReviewItem(Base):
    """A video in a review group. A video needs review while it's in any."""

    __tablename__ = "review_items"
    __table_args__ = (
        PrimaryKeyConstraint("group_id", "video_id"),
        Index("ix_review_items_video", "video_id", "group_id"),
    )

    group_id: Mapped[int] = mapped_column(ForeignKey("review_groups.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))


class Field(Base):
    __tablename__ = "fields"
    __table_args__ = (Index("ix_fields_browsable", "browsable", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(32), unique=True)
    label: Mapped[str] = mapped_column(String(64))
    multi: Mapped[bool] = mapped_column(Boolean, default=False)
    browsable: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    system: Mapped[bool] = mapped_column(Boolean, default=False)
    # A closed field's values are a vocabulary (`library.genres`): kept when nothing uses them, and every value
    # written goes through its mappings.
    closed: Mapped[bool] = mapped_column(Boolean, default=False)


class FieldValue(Base):
    __tablename__ = "field_values"
    __table_args__ = (
        UniqueConstraint("field_id", "value"),
        Index("ix_field_values_fold", "field_id", "fold"),
        # A field's values, most used first (read backwards).
        Index("ix_field_values_used", "field_id", "video_count", "id"),
        # A genre's listed series, most first (read backwards): Series' genre rows.
        Index("ix_field_values_series", "field_id", "series_count", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    field_id: Mapped[int] = mapped_column(ForeignKey("fields.id", ondelete="CASCADE"))
    value: Mapped[str] = mapped_column(String(255, collation="NOCASE"))
    video_count: Mapped[int] = mapped_column(Integer, default=0)
    # Videos that have this value, hidden ones too; the value is deleted when none do. `video_count`: visible ones.
    link_count: Mapped[int] = mapped_column(Integer, default=0)
    # Listed series with this genre (`series_genres`); 0 for any other field's value.
    series_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # The value folded for spotting look-alikes (`sanjuro.fold`).
    fold: Mapped[str] = mapped_column(Text, default="")

    field: Mapped[Field] = relationship(lazy="joined")


class VideoValue(Base):
    __tablename__ = "video_values"
    __table_args__ = (
        PrimaryKeyConstraint("video_id", "value_id"),
        Index("ix_video_values_added", "value_id", "visible", "video_id"),
        Index("ix_video_values_title", "value_id", "visible", "sort_title", "video_id"),
        Index(
            "ix_video_values_newest", "value_id", "visible", "year_missing", "year_desc", "sort_title", "video_id"
        ),
        Index(
            "ix_video_values_oldest", "value_id", "visible", "year_missing", "year_asc", "sort_title", "video_id"
        ),
        {"sqlite_with_rowid": False},
    )

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    value_id: Mapped[int] = mapped_column(ForeignKey("field_values.id", ondelete="CASCADE"))
    visible: Mapped[bool] = mapped_column(Boolean)
    sort_title: Mapped[str] = mapped_column(Text(collation="NOCASE"))
    year_missing: Mapped[int] = mapped_column(Integer)
    year_asc: Mapped[int] = mapped_column(Integer)
    year_desc: Mapped[int] = mapped_column(Integer)


class SeriesGenre(Base):
    """A listed series' genre, worked out from its episodes by `library.series_genres`. The primary key is a genre's
    series, newest first when read backwards."""

    __tablename__ = "series_genres"
    __table_args__ = (
        PrimaryKeyConstraint("value_id", "series_id"),
        Index("ix_series_genres_series", "series_id"),
        {"sqlite_with_rowid": False},
    )

    value_id: Mapped[int] = mapped_column(ForeignKey("field_values.id", ondelete="CASCADE"))
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))


class Collection(Base):
    __tablename__ = "collections"
    __table_args__ = (
        Index("ix_collections_owner", "owner_id", "sort_title", "id"),
        Index("ix_collections_public", "visibility", "updated_at", "id"),
        Index("ix_collections_recent", "owner_id", "updated_at", "id"),
        Index(
            "ix_collections_watch_later",
            "owner_id",
            unique=True,
            sqlite_where=text("purpose = 'watch_later'"),
        ),
        Index("ix_collections_sets", "sort_title", "id", sqlite_where=text("is_set = 1 AND owner_id IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # What was typed; `title` is what people see (see below).
    stored_title: Mapped[str] = mapped_column("title", String(255))
    sort_title: Mapped[str] = mapped_column(String(255, collation="NOCASE"))
    description: Mapped[str] = mapped_column(Text, default="")
    # The profile whose playlist or My List this is; NULL for a library collection (a shelf).
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    visibility: Mapped[str] = mapped_column(String(16), default="private")
    rules: Mapped[dict | None] = mapped_column(JSON)
    # 'watch_later' for each person's My List, the one list + writes; NULL for every collection a person
    # named. The list was called Watch later first; the stored value kept that name, so no migration
    # rewrote it and older backups still restore.
    purpose: Mapped[str | None] = mapped_column(String(16))
    # A frame someone chose (see `library.art`); NULL keeps the automatic image.
    art_still: Mapped[str | None] = mapped_column(Text)
    # A set (`library.sets`): a hand-ordered library collection whose videos leave Browse → Videos.
    is_set: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    # A set's running time: its visible videos (`videos.set_id`), whole seconds each, kept by `meta`.
    set_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    owner: Mapped[Profile | None] = relationship()

    @hybrid_property
    def title(self):
        """The name shown everywhere. My List is always "My List", whatever its row says."""
        return MY_LIST_TITLE if self.purpose == MY_LIST else self.stored_title

    @title.inplace.setter
    def _title_setter(self, value):
        self.stored_title = value

    @title.inplace.expression
    @classmethod
    def _title_expression(cls):
        # In a query, the stored title: My List is never looked up by name.
        return cls.stored_title

    @property
    def is_my_list(self):
        return self.purpose == MY_LIST

    @property
    def is_smart(self):
        return self.rules is not None


class PageRow(Base):
    """One row of Home, Movies or Series, in order: a built-in row, a library collection or a genre.

    `shown` is false for a genre or built-in row taken off the page; a collection taken off a page
    has no row there. See `library.pages`.
    """

    __tablename__ = "page_rows"
    __table_args__ = (
        Index("ix_page_rows_page", "page", "position", "id"),
        Index("ix_page_rows_collection", "collection_id", "page", unique=True),
        Index("ix_page_rows_value", "value_id", "page", unique=True),
        Index("ix_page_rows_builtin", "builtin", "page", unique=True),
        CheckConstraint(
            "(kind = 'collection' AND collection_id IS NOT NULL AND value_id IS NULL AND builtin IS NULL)"
            " OR (kind = 'genre' AND value_id IS NOT NULL AND collection_id IS NULL AND builtin IS NULL)"
            " OR (kind = 'builtin' AND builtin IS NOT NULL AND collection_id IS NULL AND value_id IS NULL)",
            name="ck_page_rows_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    page: Mapped[str] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    collection_id: Mapped[int | None] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    value_id: Mapped[int | None] = mapped_column(ForeignKey("field_values.id", ondelete="CASCADE"))
    builtin: Mapped[str | None] = mapped_column(String(16))
    shown: Mapped[bool] = mapped_column(Boolean, default=True)


class CollectionItem(Base):
    """One ordered entry: a video, a series or (in My List only) a set; exactly one.

    A series entry plays that series' episodes, including ones added later. A set entry is a card that opens the
    set's page; playing the list skips it.
    """

    __tablename__ = "collection_items"
    __table_args__ = (
        CheckConstraint(
            "(video_id IS NOT NULL) + (series_id IS NOT NULL) + (entry_set_id IS NOT NULL) = 1",
            name="ck_collection_items_one_target",
        ),
        Index("ix_collection_items_set", "collection_id", "entry_set_id", unique=True),
        Index("ix_collection_items_by_set", "entry_set_id"),
        Index("ix_collection_items_position", "collection_id", "position", "id"),
        Index("ix_collection_items_video", "collection_id", "video_id", unique=True),
        Index("ix_collection_items_series", "collection_id", "series_id", unique=True),
        Index("ix_collection_items_by_series", "series_id"),
        Index("ix_collection_items_by_video", "video_id"),
        Index("ix_collection_items_added_by", "added_by"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    video_id: Mapped[int | None] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    entry_set_id: Mapped[int | None] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ImportRule(Base):
    __tablename__ = "import_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    glob: Mapped[str] = mapped_column(Text)
    prefix: Mapped[str] = mapped_column(Text, index=True)
    sets: Mapped[dict] = mapped_column(JSON)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WatchProgress(Base):
    __tablename__ = "watch_progress"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "video_id"),
        Index("ix_watch_progress_recent", "profile_id", "completed", "updated_at", "video_id"),
        Index("ix_watch_progress_history", "profile_id", "updated_at", "video_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    position_s: Mapped[float] = mapped_column(Float, default=0)
    # Finished, and not partway through again: what Resume, Continue watching and Watch history's tabs go by.
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    # How many times it's been finished, and when the last one counted (`web/pages/writes.py`). Cards say Watched from
    # the count, so the mark stays while it's watched again.
    times_finished: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Where it was opened from: the watch page's `?in=` (`series:<public id>` or `collection:<public id>`).
    context: Mapped[str | None] = mapped_column(Text)


class SeriesResumePoint(Base):
    """The episode of a series this person watched last: what the series page resumes (`library/resume.py`).

    `video_id` has no foreign key (a cascade on it would need its own index); a pointer whose video is gone,
    hidden or no longer in the series reads as nothing."""

    __tablename__ = "series_resume_points"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "series_id"),
        # For ON DELETE CASCADE when a series is deleted.
        Index("ix_series_resume_points_series", "series_id"),
        # Continue watching: this person's series, newest first, leaving out those hidden from it, those whose video is
        # unfinished apart from those finished.
        Index("ix_series_resume_points_recent", "profile_id", "dismissed", "video_completed", "updated_at", "series_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(Integer)
    # How many times they've seen the whole series: the lowest count among its visible episodes (`library/finished.py`).
    times_finished: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Hidden from Continue watching (its Remove on a next episode) until something in it is watched again.
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Whether `video_id` was finished when it was last watched (its `watch_progress.completed`), set with it.
    video_completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class SetResumePoint(Base):
    """The video of a set this person watched last: what the set's page resumes. As `SeriesResumePoint`."""

    __tablename__ = "set_resume_points"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "collection_id"),
        Index("ix_set_resume_points_collection", "collection_id"),
        Index("ix_set_resume_points_recent", "profile_id", "dismissed", "video_completed", "updated_at", "collection_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    video_completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class ScanRun(Base):
    __tablename__ = "scan_runs"
    __table_args__ = (Index("ix_scan_runs_active", "active", unique=True), Index("ix_scan_runs_started_by", "started_by"))

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    errors: Mapped[str] = mapped_column(Text, default="")
    started_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # running, stopping, finished, stopped, failed or interrupted
    state: Mapped[str] = mapped_column(String(16), default="running")
    # 1 while running or stopping, NULL otherwise; unique, so only one scan can be active.
    active: Mapped[int | None] = mapped_column(Integer)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    current_path: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    # The newest video id when the scan started and when it ended: its new videos are the ids between.
    video_id_before: Mapped[int | None] = mapped_column(Integer)
    video_id_after: Mapped[int | None] = mapped_column(Integer)
    # How it started: `manual` (someone pressed Scan), `watch` (the watcher, for changed folders) or `nightly`
    # (the scheduled full scan).
    trigger: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")
    # For a `watch` run, how many changed folders it looked at.
    folders: Mapped[int | None] = mapped_column(Integer)

    starter: Mapped[User | None] = relationship()

    @property
    def is_active(self):
        return self.active is not None


class BackupRun(Base):
    """One backup export or restore, run in a background thread like a scan.

    `active` is 1 while it runs and NULL after; unique, so only one runs at a time.
    """

    __tablename__ = "backup_runs"
    __table_args__ = (Index("ix_backup_runs_active", "active", unique=True), Index("ix_backup_runs_started_by", "started_by"))

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # export or restore
    # running, finished, failed or interrupted
    state: Mapped[str] = mapped_column(String(16), default="running")
    active: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    started_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Sections being exported or restored, then each one's progress: [{"name", "state", "detail"}].
    steps: Mapped[list] = mapped_column(JSON, default=list)
    # The zip in DATA_DIR/backups: the export written, or the upload restored.
    file: Mapped[str | None] = mapped_column(Text)
    # A restore's outcome per section (see `backup.restore`).
    result: Mapped[list | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)


class EditRun(Base):
    """One edit to many videos at once, applied in batches in a background thread.

    `active` is 1 while it runs and NULL after; unique, so only one runs at a time.
    """

    __tablename__ = "edit_runs"
    __table_args__ = (Index("ix_edit_runs_active", "active", unique=True), Index("ix_edit_runs_started_by", "started_by"))

    id: Mapped[int] = mapped_column(primary_key=True)
    # running, finished, failed or interrupted
    state: Mapped[str] = mapped_column(String(16), default="running")
    active: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    started_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # What it does, in words, for the progress page.
    summary: Mapped[str] = mapped_column(Text, default="")
    # The videos and the change (see `library.edits.Change`).
    plan: Mapped[dict] = mapped_column(JSON, default=dict)
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    # Where "Back" goes when it's done.
    back: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    # The run that undid this one, and the run this one undoes.
    undone_by: Mapped[int | None] = mapped_column(Integer)
    undo_of: Mapped[int | None] = mapped_column(Integer)


class EditUndo(Base):
    """A video's values before a bulk edit changed them: what Undo puts back."""

    __tablename__ = "edit_undo"
    __table_args__ = (
        PrimaryKeyConstraint("run_id", "video_id"),
        Index("ix_edit_undo_video", "video_id"),
        {"sqlite_with_rowid": False},
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("edit_runs.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    before: Mapped[dict] = mapped_column(JSON)


class FeaturedRun(Base):
    """One build of the featured pools (`library.featured`), nightly in the container or by `flask featured refresh`.

    `active` is 1 while it runs and NULL after; unique, so only one runs at a time.
    """

    __tablename__ = "featured_runs"
    __table_args__ = (Index("ix_featured_runs_active", "active", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # running, finished, failed or interrupted
    state: Mapped[str] = mapped_column(String(16), default="running")
    active: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    # The local day the pools are for (YYYY-MM-DD), and how many titles it looked at and picked per page.
    day: Mapped[str] = mapped_column(String(10))
    counts: Mapped[dict] = mapped_column(JSON, default=dict)


class PluginRun(Base):
    """Plugins being downloaded from the directory and installed or updated (`plugin_host.fetching`): one, or several at once.

    `active` is 1 while it runs and NULL after; unique, so only one runs at a time.
    """

    __tablename__ = "plugin_runs"
    __table_args__ = (Index("ix_plugin_runs_active", "active", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # running, finished, failed or interrupted
    state: Mapped[str] = mapped_column(String(16), default="running")
    active: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    # [{"name", "label", "version", "before": the version it replaces or None, "error": why it wasn't installed or None}]
    items: Mapped[list] = mapped_column(JSON)
    # download, install, then load (the server's processes are loading it) or restart (it has to be restarted by hand)
    step: Mapped[str] = mapped_column(String(16), default="download")


class FeaturedPick(Base):
    """One title in a page's featured pool for a day, in rank order. A page view reads the newest day's pool
    (`max(day)` for the page, then its ranks) and leaves out what the viewer has started. A few days are kept,
    so a build can rest titles it featured lately."""

    __tablename__ = "featured_picks"
    __table_args__ = (PrimaryKeyConstraint("page", "day", "rank"),)

    page: Mapped[str] = mapped_column(String(16))  # movies, series, or unstarted (Series' You haven't started)
    day: Mapped[str] = mapped_column(String(10))
    rank: Mapped[int] = mapped_column(Integer)
    video_id: Mapped[int | None] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))


class QueueJob(Base):
    """A job in one of the background queues (`sanjuro.queues`): queued, running, held for someone to decide, or
    finished lately. Every queue's jobs are here, by `queue` (`"<plugin>.<name>"`); only `queues.store` writes them.

    A job is about a subject: one of the library's (`video`, `series`, `season` with the series' id and the
    season's number as `subject_part`), or a plugin's own (`"<plugin>:<kind>"`, an integer id it gives).
    `rank` orders a queue, lower first: (tier × the queue's bands + the reason's band) × `BAND`, plus the time it was
    queued. Triggers keep `queue_status`' totals and take a deleted video's or series' jobs
    out of every queue."""

    __tablename__ = "queue_jobs"
    __table_args__ = (
        UniqueConstraint("queue", "subject_kind", "subject_id", "subject_part", name="uq_queue_jobs_subject"),
        Index("ix_queue_jobs_queue", "queue", "state", "rank", "id"),
        Index("ix_queue_jobs_finished", "queue", "state", "finished_at", "id"),
        Index("ix_queue_jobs_failed", "queue", "finished_at", "id", sqlite_where=text("state = 'finished' AND outcome = 'failed'")),
        Index("ix_queue_jobs_subject", "subject_kind", "subject_id", "subject_part"),
        Index("ix_queue_jobs_moved_by", "moved_by"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    queue: Mapped[str] = mapped_column(String(64))
    subject_kind: Mapped[str] = mapped_column(String(64))
    subject_id: Mapped[int] = mapped_column(Integer)
    subject_part: Mapped[int] = mapped_column(Integer, default=0)
    # queued, running, held or finished
    state: Mapped[str] = mapped_column(String(16))
    rank: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(32))
    tier: Mapped[int] = mapped_column(Integer, default=0)
    # How much work it is, in the queue's unit (seconds of video, episodes); 0 when the queue has none.
    weight: Mapped[float] = mapped_column(Float, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Not before this: it failed and waits to try again, or what it needs is resting.
    retry_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The plugin's own, small: what it needs to know about the job, where a stopped job picks up, what it made.
    data: Mapped[dict | None] = mapped_column(JSON)
    checkpoint: Mapped[dict | None] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON)
    # How far a stopped job had got (`done` of `of`), for the queue page.
    done: Mapped[float] = mapped_column(Float, default=0)
    of: Mapped[float] = mapped_column(Float, default=0)
    # done, failed, gone, or the plugin's own word; why.
    outcome: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(Text)
    queued_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    took_s: Mapped[float | None] = mapped_column(Float)
    moved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class QueueStatus(Base):
    """A queue's one row: what its worker is doing, its totals (kept by triggers on `queue_jobs`, so no page counts
    a queue), its pause, and tonight's and last night's work."""

    __tablename__ = "queue_status"

    queue: Mapped[str] = mapped_column(String(64), primary_key=True)
    # working, empty, resting, waiting, paused, off, libraries, unavailable, busy, window, watching
    state: Mapped[str] = mapped_column(String(16), default="idle")
    job_id: Mapped[int | None] = mapped_column(Integer)
    progress_done: Mapped[float] = mapped_column(Float, default=0)
    progress_of: Mapped[float] = mapped_column(Float, default=0)
    progress_note: Mapped[str | None] = mapped_column(Text)
    # The queue holding the heavy slot it waits for.
    waiting_for: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Queued and running jobs, their weight, and held ones.
    queued: Mapped[int] = mapped_column(Integer, default=0)
    queued_weight: Mapped[float] = mapped_column(Float, default=0)
    held: Mapped[int] = mapped_column(Integer, default=0)
    # {"by": user id, "name": the account's label then, "at": ISO time} while paused.
    paused: Mapped[dict | None] = mapped_column(JSON)
    # The night being counted (`schedule.night_of`) and the one before: jobs done and their weight.
    night: Mapped[str | None] = mapped_column(String(10))
    night_done: Mapped[int] = mapped_column(Integer, default=0)
    night_weight: Mapped[float] = mapped_column(Float, default=0)
    last_night: Mapped[str | None] = mapped_column(String(10))
    last_night_done: Mapped[int] = mapped_column(Integer, default=0)
    last_night_weight: Mapped[float] = mapped_column(Float, default=0)
    # The day its daily housekeeping last ran (server date).
    daily_on: Mapped[str | None] = mapped_column(String(10))


class QueueWalk(Base):
    """A queue's walk through a table (`queues.Walk`): where it is, the version it walks for, and when it last
    finished."""

    __tablename__ = "queue_walks"
    __table_args__ = (PrimaryKeyConstraint("queue", "walk"),)

    queue: Mapped[str] = mapped_column(String(64))
    walk: Mapped[str] = mapped_column(String(64))
    # The last id read; 0 at the start.
    after: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[str | None] = mapped_column(String(64))
    # Walking now (started and not finished).
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    # The night (`every="night"`) or day it last finished.
    done_on: Mapped[str | None] = mapped_column(String(10))


class Plugin(Base):
    """A plugin installed on this server (`sanjuro.plugin_host`); one whose code is here without a row is available
    to install. `access_hash` is the access that was approved when it was installed: a plugin that comes with
    Sanjuro is approved with the release, and one added later asks again when a new version needs more."""

    __tablename__ = "plugins"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[str] = mapped_column(String(32))
    # enabled or disabled
    state: Mapped[str] = mapped_column(String(16))
    access_hash: Mapped[str | None] = mapped_column(String(16))
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # When it was installed and by whom: nobody for one a migration installed.
    installed_at: Mapped[datetime | None] = mapped_column(DateTime)
    installed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # From its manifest, so it can be shown and uninstalled when its code is gone: its name, and its tables (JSON).
    label: Mapped[str | None] = mapped_column(String(64))
    tables: Mapped[str | None] = mapped_column(Text)
    # Why its own migrations failed at the last start; it's off while there's one.
    problem: Mapped[str | None] = mapped_column(Text)


class ProfilePref(Base):
    """A profile's preference (`sanjuro.prefs`): the core's (`core.<name>`) and plugins' (`<plugin>.<name>`), the
    value as JSON, kept only while it differs from the default. Read by profile; `ix_profile_prefs_key` lets
    uninstalling a plugin delete its keys."""

    __tablename__ = "profile_prefs"
    __table_args__ = (PrimaryKeyConstraint("profile_id", "key"), Index("ix_profile_prefs_key", "key", "profile_id"))

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(128))
    value: Mapped[str] = mapped_column(Text)


class GenreMapping(Base):
    """A term a genre may arrive as (folded, `sanjuro.fold`), and the genres it becomes: its `genre_mapping_targets`,
    none meaning it's left out (`library.genres`)."""

    __tablename__ = "genre_mappings"
    __table_args__ = (Index("ix_genre_mappings_field", "field_id", "fold"), {"sqlite_with_rowid": False})

    fold: Mapped[str] = mapped_column(Text, primary_key=True)
    # The closed field it's for (the genre field): lists of mappings begin with an equality on it.
    field_id: Mapped[int] = mapped_column(ForeignKey("fields.id", ondelete="CASCADE"))
    term: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class GenreMappingTarget(Base):
    __tablename__ = "genre_mapping_targets"
    __table_args__ = (
        PrimaryKeyConstraint("fold", "value_id"),
        Index("ix_genre_mapping_targets_value", "value_id"),
        {"sqlite_with_rowid": False},
    )

    fold: Mapped[str] = mapped_column(ForeignKey("genre_mappings.fold", ondelete="CASCADE"))
    value_id: Mapped[int] = mapped_column(ForeignKey("field_values.id", ondelete="CASCADE"))


class GenreUnmapped(Base):
    """A term that arrived as a genre that's neither a genre nor mapped, and how many records wait for it."""

    __tablename__ = "genre_unmapped"
    __table_args__ = (Index("ix_genre_unmapped_field", "field_id", "fold"), {"sqlite_with_rowid": False})

    fold: Mapped[str] = mapped_column(Text, primary_key=True)
    field_id: Mapped[int] = mapped_column(ForeignKey("fields.id", ondelete="CASCADE"))
    term: Mapped[str] = mapped_column(String(255))
    # Where it came from: "restore", "scan", "lookup:omdb", …
    sources: Mapped[list] = mapped_column(JSON, default=list)
    waiting: Mapped[int] = mapped_column(Integer, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GenreWaiting(Base):
    """A video that came with an unmapped genre term; it gets the term's genres when it's mapped."""

    __tablename__ = "genre_waiting"
    __table_args__ = (
        PrimaryKeyConstraint("fold", "video_id"),
        Index("ix_genre_waiting_video", "video_id"),
        {"sqlite_with_rowid": False},
    )

    fold: Mapped[str] = mapped_column(ForeignKey("genre_unmapped.fold", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))


# Metadata lookups (`sanjuro.lookups`)


class LibraryStats(Base):
    __tablename__ = "library_stats"

    id: Mapped[int] = mapped_column(primary_key=True)
    visible_videos: Mapped[int] = mapped_column(Integer, default=0)
    # Visible videos in any review group: Needs review's count, kept by `library.review`.
    review_videos: Mapped[int] = mapped_column(Integer, default=0)
    # The highest id ever given out, so a deleted row's id (and public id) is never reused.
    last_video_id: Mapped[int] = mapped_column(Integer, default=0)
    last_series_id: Mapped[int] = mapped_column(Integer, default=0)
    last_collection_id: Mapped[int] = mapped_column(Integer, default=0)


def _fold_value(_mapper, _connection, target):
    target.fold = fold(target.value)


def _fold_series(_mapper, _connection, target):
    target.fold = fold(target.title)


for _event in ("before_insert", "before_update"):
    event.listen(FieldValue, _event, _fold_value)
    event.listen(Series, _event, _fold_series)
