"""The database: every table, index and trigger of the core, and what a new server starts with

The tables of a plugin are its own (`migrations/` in its package). Lookups and Ratings & recommendations are recorded
as installed here, so `migrate.upgrade_installed` makes theirs right after.

Revision ID: 0001
Revises:
Create Date: 2026-12-25
"""
import secrets
import unicodedata
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = ("core",)
depends_on = None

TABLES = (
    """
CREATE TABLE permissions (
    code VARCHAR(64) NOT NULL,
    description TEXT DEFAULT '' NOT NULL,
    PRIMARY KEY (code)
)
""",
    """
CREATE TABLE roles (
    id INTEGER NOT NULL,
    name VARCHAR(64) COLLATE "NOCASE" NOT NULL,
    is_superuser BOOLEAN DEFAULT 0 NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (name)
)
""",
    """
CREATE TABLE role_permissions (
    role_id INTEGER NOT NULL,
    permission_code VARCHAR(64) NOT NULL,
    PRIMARY KEY (role_id, permission_code),
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
    FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE CASCADE
)
""",
    """
CREATE TABLE user_permissions (
    user_id INTEGER NOT NULL,
    permission_code VARCHAR(64) NOT NULL,
    granted_by INTEGER,
    granted_at DATETIME NOT NULL,
    PRIMARY KEY (user_id, permission_code),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE CASCADE,
    FOREIGN KEY (granted_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE settings (
    "key" VARCHAR(64) NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY ("key")
)
""",
    """
CREATE TABLE media_files (
    id INTEGER NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime FLOAT NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    probe JSON,
    status VARCHAR(16) NOT NULL,
    reason TEXT,
    first_seen_at DATETIME NOT NULL,
    last_seen_at DATETIME NOT NULL,
    folder_id INTEGER REFERENCES media_folders(id) ON DELETE SET NULL,
    missing_since DATETIME,
    PRIMARY KEY (id),
    UNIQUE (path)
)
""",
    """
CREATE TABLE series (
    id INTEGER NOT NULL,
    title VARCHAR(255) COLLATE "NOCASE" NOT NULL,
    sort_title VARCHAR(255) COLLATE "NOCASE" NOT NULL,
    description TEXT DEFAULT '' NOT NULL,
    poster_path TEXT,
    visible_episodes INTEGER DEFAULT '0' NOT NULL,
    listed BOOLEAN DEFAULT 0 NOT NULL,
    art_still TEXT,
    art_poster TEXT,
    fold TEXT NOT NULL DEFAULT '',
    spoken_language VARCHAR(16),
    last_watched_at DATETIME,
    visible_seconds INTEGER DEFAULT '0' NOT NULL,
    no_genre BOOLEAN DEFAULT 1 NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (title)
)
""",
    """
CREATE TABLE videos (
    id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    kind VARCHAR(16) NOT NULL,
    series_id INTEGER,
    season_no INTEGER DEFAULT '0' NOT NULL,
    episode_no INTEGER DEFAULT '0' NOT NULL,
    year INTEGER,
    description TEXT DEFAULT '' NOT NULL,
    poster_path TEXT,
    duration_s FLOAT,
    added_at DATETIME NOT NULL,
    visible BOOLEAN DEFAULT 1 NOT NULL,
    sort_title TEXT COLLATE "NOCASE" NOT NULL,
    year_missing INTEGER NOT NULL,
    year_asc INTEGER NOT NULL,
    year_desc INTEGER NOT NULL,
    art_still TEXT,
    set_id INTEGER REFERENCES collections(id) ON DELETE SET NULL,
    art_poster TEXT,
    spoken_language VARCHAR(16),
    PRIMARY KEY (id),
    UNIQUE (file_id),
    FOREIGN KEY (file_id) REFERENCES media_files(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE fields (
    id INTEGER NOT NULL,
    "key" VARCHAR(32) NOT NULL,
    label VARCHAR(64) NOT NULL,
    multi BOOLEAN DEFAULT 0 NOT NULL,
    browsable BOOLEAN DEFAULT 1 NOT NULL,
    position INTEGER DEFAULT '0' NOT NULL,
    system BOOLEAN DEFAULT 0 NOT NULL,
    closed BOOLEAN DEFAULT 0 NOT NULL,
    PRIMARY KEY (id),
    UNIQUE ("key")
)
""",
    """
CREATE TABLE field_values (
    id INTEGER NOT NULL,
    field_id INTEGER NOT NULL,
    value VARCHAR(255) COLLATE "NOCASE" NOT NULL,
    video_count INTEGER DEFAULT '0' NOT NULL,
    link_count INTEGER DEFAULT '0' NOT NULL,
    fold TEXT NOT NULL DEFAULT '',
    series_count INTEGER DEFAULT 0 NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (field_id, value),
    FOREIGN KEY (field_id) REFERENCES fields(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE video_values (
    video_id INTEGER NOT NULL,
    value_id INTEGER NOT NULL,
    visible BOOLEAN NOT NULL,
    sort_title TEXT COLLATE "NOCASE" NOT NULL,
    year_missing INTEGER NOT NULL,
    year_asc INTEGER NOT NULL,
    year_desc INTEGER NOT NULL,
    PRIMARY KEY (video_id, value_id),
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE,
    FOREIGN KEY (value_id) REFERENCES field_values(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
    """
CREATE TABLE import_rules (
    id INTEGER NOT NULL,
    "glob" TEXT NOT NULL,
    prefix TEXT NOT NULL,
    sets JSON NOT NULL,
    priority INTEGER DEFAULT '0' NOT NULL,
    created_by INTEGER,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE library_stats (
    id INTEGER NOT NULL,
    visible_videos INTEGER DEFAULT '0' NOT NULL,
    last_video_id INTEGER DEFAULT '0' NOT NULL,
    last_series_id INTEGER DEFAULT '0' NOT NULL,
    last_collection_id INTEGER DEFAULT '0' NOT NULL,
    review_videos INTEGER DEFAULT '0' NOT NULL,
    PRIMARY KEY (id)
)
""",
    """
CREATE TABLE scan_runs (
    id INTEGER NOT NULL,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    counts JSON NOT NULL,
    errors TEXT DEFAULT ('') NOT NULL,
    started_by INTEGER,
    state VARCHAR(16) DEFAULT 'finished' NOT NULL,
    active INTEGER,
    stop_requested BOOLEAN DEFAULT 0 NOT NULL,
    heartbeat_at DATETIME,
    current_path TEXT,
    error TEXT,
    video_id_before INTEGER,
    video_id_after INTEGER,
    "trigger" VARCHAR(16) DEFAULT 'manual' NOT NULL,
    folders INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT fk_scan_runs_started_by FOREIGN KEY (started_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE backup_runs (
    id INTEGER NOT NULL,
    kind VARCHAR(16) NOT NULL,
    state VARCHAR(16) NOT NULL,
    active INTEGER,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    heartbeat_at DATETIME,
    started_by INTEGER,
    steps JSON NOT NULL,
    file TEXT,
    result JSON,
    error TEXT,
    PRIMARY KEY (id),
    FOREIGN KEY (started_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE page_rows (
    id INTEGER NOT NULL,
    page VARCHAR(16) NOT NULL,
    position INTEGER NOT NULL,
    kind VARCHAR(16) NOT NULL,
    collection_id INTEGER,
    value_id INTEGER,
    builtin VARCHAR(16),
    shown BOOLEAN DEFAULT 1 NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_page_rows_kind CHECK ((kind = 'collection' AND collection_id IS NOT NULL AND value_id IS NULL AND builtin IS NULL) OR (kind = 'genre' AND value_id IS NOT NULL AND collection_id IS NULL AND builtin IS NULL) OR (kind = 'builtin' AND builtin IS NOT NULL AND collection_id IS NULL AND value_id IS NULL)),
    FOREIGN KEY (collection_id) REFERENCES collections(id) ON DELETE CASCADE,
    FOREIGN KEY (value_id) REFERENCES field_values(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE edit_runs (
    id INTEGER NOT NULL,
    state VARCHAR(16) NOT NULL,
    active INTEGER,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    heartbeat_at DATETIME,
    started_by INTEGER,
    summary TEXT NOT NULL,
    "plan" JSON NOT NULL,
    total INTEGER NOT NULL,
    done INTEGER NOT NULL,
    changed INTEGER NOT NULL,
    back TEXT,
    error TEXT,
    undone_by INTEGER,
    undo_of INTEGER,
    PRIMARY KEY (id),
    FOREIGN KEY (started_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE edit_undo (
    run_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    "before" JSON NOT NULL,
    PRIMARY KEY (run_id, video_id),
    FOREIGN KEY (run_id) REFERENCES edit_runs(id) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
    """
CREATE TABLE featured_runs (
    id INTEGER NOT NULL,
    state VARCHAR(16) NOT NULL,
    active INTEGER,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    heartbeat_at DATETIME,
    error TEXT,
    day VARCHAR(10) NOT NULL,
    counts JSON NOT NULL,
    PRIMARY KEY (id)
)
""",
    """
CREATE TABLE featured_picks (
    page VARCHAR(16) NOT NULL,
    day VARCHAR(10) NOT NULL,
    rank INTEGER NOT NULL,
    video_id INTEGER,
    series_id INTEGER,
    PRIMARY KEY (page, day, rank),
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE genre_mappings (
    fold TEXT NOT NULL,
    field_id INTEGER NOT NULL,
    term VARCHAR(255) NOT NULL,
    updated_at DATETIME NOT NULL,
    updated_by INTEGER,
    PRIMARY KEY (fold),
    FOREIGN KEY (field_id) REFERENCES fields(id) ON DELETE CASCADE,
    FOREIGN KEY (updated_by) REFERENCES users(id) ON DELETE SET NULL
) WITHOUT ROWID
""",
    """
CREATE TABLE genre_mapping_targets (
    fold TEXT NOT NULL,
    value_id INTEGER NOT NULL,
    PRIMARY KEY (fold, value_id),
    FOREIGN KEY (fold) REFERENCES genre_mappings(fold) ON DELETE CASCADE,
    FOREIGN KEY (value_id) REFERENCES field_values(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
    """
CREATE TABLE genre_unmapped (
    fold TEXT NOT NULL,
    field_id INTEGER NOT NULL,
    term VARCHAR(255) NOT NULL,
    sources JSON NOT NULL,
    waiting INTEGER DEFAULT '0' NOT NULL,
    first_seen_at DATETIME NOT NULL,
    PRIMARY KEY (fold),
    FOREIGN KEY (field_id) REFERENCES fields(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
    """
CREATE TABLE profiles (
    id INTEGER NOT NULL,
    account_id INTEGER NOT NULL,
    name VARCHAR(20) COLLATE "NOCASE" NOT NULL,
    color VARCHAR(7) NOT NULL,
    picture VARCHAR(64),
    kind VARCHAR(16) DEFAULT 'standard' NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (account_id) REFERENCES users(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE watch_progress (
    profile_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    position_s FLOAT DEFAULT '0' NOT NULL,
    completed BOOLEAN DEFAULT 0 NOT NULL,
    updated_at DATETIME NOT NULL,
    context TEXT,
    times_finished INTEGER DEFAULT '0' NOT NULL,
    last_finished_at DATETIME,
    PRIMARY KEY (profile_id, video_id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE series_resume_points (
    profile_id INTEGER NOT NULL,
    series_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    updated_at DATETIME NOT NULL,
    times_finished INTEGER DEFAULT '0' NOT NULL,
    dismissed BOOLEAN DEFAULT 0 NOT NULL,
    video_completed BOOLEAN DEFAULT 0 NOT NULL,
    PRIMARY KEY (profile_id, series_id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE set_resume_points (
    profile_id INTEGER NOT NULL,
    collection_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    updated_at DATETIME NOT NULL,
    dismissed BOOLEAN DEFAULT 0 NOT NULL,
    video_completed BOOLEAN DEFAULT 0 NOT NULL,
    PRIMARY KEY (profile_id, collection_id),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE,
    FOREIGN KEY (collection_id) REFERENCES collections(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE collections (
    id INTEGER NOT NULL,
    title VARCHAR(255) NOT NULL,
    sort_title VARCHAR(255) COLLATE "NOCASE" NOT NULL,
    description TEXT DEFAULT '' NOT NULL,
    owner_id INTEGER,
    visibility VARCHAR(16) DEFAULT 'private' NOT NULL,
    rules JSON,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    purpose VARCHAR(16),
    art_still TEXT,
    is_set BOOLEAN DEFAULT 0 NOT NULL,
    set_seconds INTEGER DEFAULT '0' NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (owner_id) REFERENCES profiles(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE sessions (
    token_hash VARCHAR(64) NOT NULL,
    user_id INTEGER NOT NULL,
    profile_id INTEGER,
    created_at DATETIME NOT NULL,
    last_seen_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    ip VARCHAR(45),
    user_agent VARCHAR(512),
    PRIMARY KEY (token_hash),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE collection_items (
    id INTEGER PRIMARY KEY,
    collection_id INTEGER NOT NULL,
    video_id INTEGER,
    series_id INTEGER,
    entry_set_id INTEGER,
    position INTEGER NOT NULL,
    added_by INTEGER,
    added_at DATETIME NOT NULL,
    CONSTRAINT ck_collection_items_one_target CHECK ((video_id IS NOT NULL) + (series_id IS NOT NULL) + (entry_set_id IS NOT NULL) = 1),
    CONSTRAINT fk_collection_items_collection FOREIGN KEY (collection_id) REFERENCES collections(id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_items_video FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_items_series FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_items_set FOREIGN KEY (entry_set_id) REFERENCES collections(id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_items_added_by FOREIGN KEY (added_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE media_folders (
    id INTEGER NOT NULL,
    path TEXT NOT NULL,
    parent_id INTEGER,
    mtime FLOAT,
    checked_at DATETIME,
    ctime FLOAT,
    PRIMARY KEY (id),
    UNIQUE (path),
    FOREIGN KEY (parent_id) REFERENCES media_folders(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE plugins (
    name VARCHAR(64) NOT NULL,
    version VARCHAR(32) NOT NULL,
    state VARCHAR(16) NOT NULL,
    access_hash VARCHAR(16),
    changed_at DATETIME NOT NULL,
    changed_by INTEGER,
    installed_at DATETIME,
    installed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (name),
    FOREIGN KEY (changed_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE profile_prefs (
    profile_id INTEGER NOT NULL,
    "key" VARCHAR(128) NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (profile_id, "key"),
    FOREIGN KEY (profile_id) REFERENCES profiles(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE subtitle_tracks (
    fingerprint VARCHAR(64) NOT NULL,
    name VARCHAR(64) NOT NULL,
    language VARCHAR(32) NOT NULL,
    generated BOOLEAN NOT NULL,
    note JSON,
    origin VARCHAR(255),
    source_mtime_ns BIGINT,
    PRIMARY KEY (fingerprint, name)
)
""",
    """
CREATE TABLE subtitle_extracted (
    fingerprint VARCHAR(64) NOT NULL,
    PRIMARY KEY (fingerprint)
)
""",
    """
CREATE TABLE queue_jobs (
    id INTEGER NOT NULL,
    queue VARCHAR(64) NOT NULL,
    subject_kind VARCHAR(64) NOT NULL,
    subject_id INTEGER NOT NULL,
    subject_part INTEGER DEFAULT '0' NOT NULL,
    state VARCHAR(16) NOT NULL,
    rank FLOAT NOT NULL,
    reason VARCHAR(32) NOT NULL,
    tier INTEGER DEFAULT '0' NOT NULL,
    weight FLOAT DEFAULT '0' NOT NULL,
    attempts INTEGER DEFAULT '0' NOT NULL,
    retry_at DATETIME,
    data JSON,
    checkpoint JSON,
    result JSON,
    done FLOAT DEFAULT '0' NOT NULL,
    "of" FLOAT DEFAULT '0' NOT NULL,
    outcome VARCHAR(64),
    detail TEXT,
    queued_at DATETIME NOT NULL,
    finished_at DATETIME,
    took_s FLOAT,
    moved_by INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT uq_queue_jobs_subject UNIQUE (queue, subject_kind, subject_id, subject_part),
    FOREIGN KEY (moved_by) REFERENCES users(id) ON DELETE SET NULL
)
""",
    """
CREATE TABLE queue_status (
    queue VARCHAR(64) NOT NULL,
    state VARCHAR(16) DEFAULT 'idle' NOT NULL,
    job_id INTEGER,
    progress_done FLOAT DEFAULT '0' NOT NULL,
    progress_of FLOAT DEFAULT '0' NOT NULL,
    progress_note TEXT,
    waiting_for VARCHAR(64),
    heartbeat_at DATETIME,
    queued INTEGER DEFAULT '0' NOT NULL,
    queued_weight FLOAT DEFAULT '0' NOT NULL,
    held INTEGER DEFAULT '0' NOT NULL,
    paused JSON,
    night VARCHAR(10),
    night_done INTEGER DEFAULT '0' NOT NULL,
    night_weight FLOAT DEFAULT '0' NOT NULL,
    last_night VARCHAR(10),
    last_night_done INTEGER DEFAULT '0' NOT NULL,
    last_night_weight FLOAT DEFAULT '0' NOT NULL,
    daily_on VARCHAR(10),
    PRIMARY KEY (queue)
)
""",
    """
CREATE TABLE queue_walks (
    queue VARCHAR(64) NOT NULL,
    walk VARCHAR(64) NOT NULL,
    "after" INTEGER DEFAULT '0' NOT NULL,
    version VARCHAR(64),
    active BOOLEAN DEFAULT '0' NOT NULL,
    done_on VARCHAR(10),
    PRIMARY KEY (queue, walk)
)
""",
    """
CREATE TABLE users (
    id INTEGER NOT NULL,
    email VARCHAR(254) COLLATE "NOCASE" NOT NULL,
    password_hash TEXT NOT NULL,
    role_id INTEGER NOT NULL,
    is_active BOOLEAN DEFAULT 1 NOT NULL,
    created_at DATETIME NOT NULL,
    last_login_at DATETIME,
    PRIMARY KEY (id),
    UNIQUE (email),
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE RESTRICT
)
""",
    """
CREATE TABLE review_groups (
    id INTEGER NOT NULL,
    kind VARCHAR(16) NOT NULL,
    name TEXT DEFAULT '' NOT NULL,
    folder TEXT DEFAULT '' NOT NULL,
    series_id INTEGER,
    videos INTEGER DEFAULT '0' NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE review_items (
    group_id INTEGER NOT NULL,
    video_id INTEGER NOT NULL,
    PRIMARY KEY (group_id, video_id),
    FOREIGN KEY (group_id) REFERENCES review_groups(id) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
)
""",
    """
CREATE TABLE genre_waiting (
    fold TEXT NOT NULL,
    video_id INTEGER NOT NULL,
    PRIMARY KEY (fold, video_id),
    FOREIGN KEY (fold) REFERENCES genre_unmapped(fold) ON DELETE CASCADE,
    FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
    """
CREATE TABLE series_genres (
    value_id INTEGER NOT NULL,
    series_id INTEGER NOT NULL,
    PRIMARY KEY (value_id, series_id),
    FOREIGN KEY (value_id) REFERENCES field_values(id) ON DELETE CASCADE,
    FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE
) WITHOUT ROWID
""",
)

INDEXES = (
    "CREATE INDEX ix_user_permissions_granted_by ON user_permissions (granted_by)",
    "CREATE INDEX ix_media_files_fingerprint ON media_files (fingerprint)",
    "CREATE INDEX ix_media_files_status_seen ON media_files (status, last_seen_at)",
    "CREATE INDEX ix_media_files_status_path ON media_files (status, path)",
    "CREATE INDEX ix_media_files_folder ON media_files (folder_id, status, last_seen_at)",
    "CREATE INDEX ix_series_listed ON series (listed, sort_title, id)",
    "CREATE INDEX ix_series_added ON series (listed, id)",
    "CREATE INDEX ix_series_fold ON series (fold)",
    "CREATE INDEX ix_series_no_genre ON series (listed, no_genre, id)",
    "CREATE INDEX ix_videos_title ON videos (visible, sort_title, id)",
    "CREATE INDEX ix_videos_newest ON videos (visible, year_missing, year_desc, sort_title, id)",
    "CREATE INDEX ix_videos_oldest ON videos (visible, year_missing, year_asc, sort_title, id)",
    "CREATE INDEX ix_videos_added ON videos (visible, id)",
    "CREATE INDEX ix_videos_series ON videos (series_id, visible, season_no, episode_no, id)",
    "CREATE INDEX ix_videos_set ON videos (set_id) WHERE set_id IS NOT NULL",
    "CREATE INDEX ix_fields_browsable ON fields (browsable, position)",
    "CREATE INDEX ix_field_values_fold ON field_values (field_id, fold)",
    "CREATE INDEX ix_field_values_used ON field_values (field_id, video_count, id)",
    "CREATE INDEX ix_field_values_series ON field_values (field_id, series_count, id)",
    "CREATE INDEX ix_video_values_added ON video_values (value_id, visible, video_id)",
    "CREATE INDEX ix_video_values_title ON video_values (value_id, visible, sort_title, video_id)",
    "CREATE INDEX ix_video_values_newest ON video_values (value_id, visible, year_missing, year_desc, sort_title, video_id)",
    "CREATE INDEX ix_video_values_oldest ON video_values (value_id, visible, year_missing, year_asc, sort_title, video_id)",
    "CREATE INDEX ix_import_rules_prefix ON import_rules (prefix)",
    "CREATE INDEX ix_import_rules_created_by ON import_rules (created_by)",
    "CREATE UNIQUE INDEX ix_scan_runs_active ON scan_runs (active)",
    "CREATE INDEX ix_scan_runs_started_by ON scan_runs (started_by)",
    "CREATE UNIQUE INDEX ix_backup_runs_active ON backup_runs (active)",
    "CREATE INDEX ix_backup_runs_started_by ON backup_runs (started_by)",
    "CREATE INDEX ix_page_rows_page ON page_rows (page, position, id)",
    "CREATE UNIQUE INDEX ix_page_rows_collection ON page_rows (collection_id, page)",
    "CREATE UNIQUE INDEX ix_page_rows_value ON page_rows (value_id, page)",
    "CREATE UNIQUE INDEX ix_page_rows_builtin ON page_rows (builtin, page)",
    "CREATE UNIQUE INDEX ix_edit_runs_active ON edit_runs (active)",
    "CREATE INDEX ix_edit_runs_started_by ON edit_runs (started_by)",
    "CREATE INDEX ix_edit_undo_video ON edit_undo (video_id)",
    "CREATE UNIQUE INDEX ix_featured_runs_active ON featured_runs (active)",
    "CREATE INDEX ix_genre_mappings_field ON genre_mappings (field_id, fold)",
    "CREATE INDEX ix_genre_mapping_targets_value ON genre_mapping_targets (value_id)",
    "CREATE INDEX ix_genre_unmapped_field ON genre_unmapped (field_id, fold)",
    "CREATE INDEX ix_profiles_account ON profiles (account_id)",
    "CREATE UNIQUE INDEX ux_profiles_name_all ON profiles (name)",
    "CREATE INDEX ix_watch_progress_recent ON watch_progress (profile_id, completed, updated_at, video_id)",
    "CREATE INDEX ix_watch_progress_history ON watch_progress (profile_id, updated_at, video_id)",
    "CREATE INDEX ix_series_resume_points_series ON series_resume_points (series_id)",
    "CREATE INDEX ix_series_resume_points_recent ON series_resume_points (profile_id, dismissed, video_completed, updated_at, series_id)",
    "CREATE INDEX ix_set_resume_points_collection ON set_resume_points (collection_id)",
    "CREATE INDEX ix_set_resume_points_recent ON set_resume_points (profile_id, dismissed, video_completed, updated_at, collection_id)",
    "CREATE INDEX ix_collections_owner ON collections (owner_id, sort_title, id)",
    "CREATE INDEX ix_collections_recent ON collections (owner_id, updated_at, id)",
    "CREATE UNIQUE INDEX ix_collections_watch_later ON collections (owner_id) WHERE purpose = 'watch_later'",
    "CREATE INDEX ix_collections_public ON collections (visibility, updated_at, id)",
    "CREATE INDEX ix_collections_sets ON collections (sort_title, id) WHERE is_set = 1 AND owner_id IS NULL",
    "CREATE INDEX ix_sessions_user_id ON sessions (user_id)",
    "CREATE INDEX ix_sessions_expires_at ON sessions (expires_at)",
    "CREATE INDEX ix_sessions_profile_id ON sessions (profile_id)",
    "CREATE INDEX ix_collection_items_position ON collection_items (collection_id, position, id)",
    "CREATE UNIQUE INDEX ix_collection_items_video ON collection_items (collection_id, video_id)",
    "CREATE UNIQUE INDEX ix_collection_items_series ON collection_items (collection_id, series_id)",
    "CREATE INDEX ix_collection_items_by_series ON collection_items (series_id)",
    "CREATE INDEX ix_collection_items_added_by ON collection_items (added_by)",
    "CREATE INDEX ix_collection_items_by_video ON collection_items (video_id)",
    "CREATE UNIQUE INDEX ix_collection_items_set ON collection_items (collection_id, entry_set_id)",
    "CREATE INDEX ix_collection_items_by_set ON collection_items (entry_set_id)",
    "CREATE INDEX ix_media_folders_parent ON media_folders (parent_id)",
    "CREATE INDEX ix_profile_prefs_key ON profile_prefs (key, profile_id)",
    "CREATE INDEX ix_queue_jobs_queue ON queue_jobs (queue, state, rank, id)",
    "CREATE INDEX ix_queue_jobs_finished ON queue_jobs (queue, state, finished_at, id)",
    "CREATE INDEX ix_queue_jobs_subject ON queue_jobs (subject_kind, subject_id, subject_part)",
    "CREATE INDEX ix_queue_jobs_moved_by ON queue_jobs (moved_by)",
    "CREATE INDEX ix_queue_jobs_failed ON queue_jobs (queue, finished_at, id) WHERE state = 'finished' AND outcome = 'failed'",
    "CREATE UNIQUE INDEX ux_review_groups_key ON review_groups (kind, name, folder)",
    "CREATE INDEX ix_review_groups_series ON review_groups (series_id) WHERE series_id IS NOT NULL",
    "CREATE INDEX ix_review_groups_list ON review_groups (kind, videos, id)",
    "CREATE INDEX ix_review_items_video ON review_items (video_id, group_id)",
    "CREATE INDEX ix_genre_waiting_video ON genre_waiting (video_id)",
    "CREATE INDEX ix_series_genres_series ON series_genres (series_id)",
)

SEARCH_INDEX = """
CREATE VIRTUAL TABLE search_index USING fts5(
    name, kind UNINDEXED, ref UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2', prefix = '1 2 3'
)
"""

# What the search index holds follows its tables, and `queue_status`' totals and a queue's jobs follow theirs.
TRIGGERS = (
    """
CREATE TRIGGER search_videos_insert AFTER INSERT ON videos WHEN NEW.visible = 1 BEGIN
    INSERT INTO search_index(rowid, name, kind, ref) VALUES (NEW.id * 8 + 4, NEW.title, NEW.kind, NEW.id);
END
""",
    """
CREATE TRIGGER search_videos_update AFTER UPDATE OF title, visible, kind ON videos
    WHEN OLD.title IS NOT NEW.title OR OLD.visible IS NOT NEW.visible OR OLD.kind IS NOT NEW.kind BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 4;
    INSERT INTO search_index(rowid, name, kind, ref) SELECT NEW.id * 8 + 4, NEW.title, NEW.kind, NEW.id WHERE NEW.visible = 1;
END
""",
    """
CREATE TRIGGER search_videos_delete AFTER DELETE ON videos BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 4;
END
""",
    """
CREATE TRIGGER search_series_insert AFTER INSERT ON series WHEN NEW.listed = 1 BEGIN
    INSERT INTO search_index(rowid, name, kind, ref) VALUES (NEW.id * 8 + 3, NEW.title, 'series', NEW.id);
END
""",
    """
CREATE TRIGGER search_series_update AFTER UPDATE OF title, listed ON series
    WHEN OLD.title IS NOT NEW.title OR OLD.listed IS NOT NEW.listed BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 3;
    INSERT INTO search_index(rowid, name, kind, ref) SELECT NEW.id * 8 + 3, NEW.title, 'series', NEW.id WHERE NEW.listed = 1;
END
""",
    """
CREATE TRIGGER search_series_delete AFTER DELETE ON series BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 3;
END
""",
    """
CREATE TRIGGER search_values_insert AFTER INSERT ON field_values
    WHEN NEW.field_id IS NOT (SELECT id FROM fields WHERE key = 'kind') AND NEW.video_count > 0 BEGIN
    INSERT INTO search_index(rowid, name, kind, ref) VALUES (NEW.id * 8 + 1, NEW.value, 'field:' || NEW.field_id, NEW.id);
END
""",
    """
CREATE TRIGGER search_values_update AFTER UPDATE OF value, video_count ON field_values
    WHEN NEW.field_id IS NOT (SELECT id FROM fields WHERE key = 'kind')
     AND (OLD.value IS NOT NEW.value OR (OLD.video_count > 0) IS NOT (NEW.video_count > 0)) BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 1;
    INSERT INTO search_index(rowid, name, kind, ref)
        SELECT NEW.id * 8 + 1, NEW.value, 'field:' || NEW.field_id, NEW.id WHERE NEW.video_count > 0;
END
""",
    """
CREATE TRIGGER search_values_delete AFTER DELETE ON field_values BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 1;
END
""",
    """
CREATE TRIGGER search_collections_insert AFTER INSERT ON collections WHEN NEW.purpose IS NULL BEGIN
    INSERT INTO search_index(rowid, name, kind, ref) VALUES (NEW.id * 8 + 2, NEW.title, CASE WHEN NEW.visibility = 'public' THEN 'collection' WHEN NEW.owner_id IS NULL THEN 'collection:hidden' ELSE 'collection:p' || NEW.owner_id END, NEW.id);
END
""",
    """
CREATE TRIGGER search_collections_update AFTER UPDATE OF title, purpose, visibility, owner_id ON collections
    WHEN OLD.title IS NOT NEW.title OR OLD.purpose IS NOT NEW.purpose
      OR OLD.visibility IS NOT NEW.visibility OR OLD.owner_id IS NOT NEW.owner_id BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 2;
    INSERT INTO search_index(rowid, name, kind, ref)
        SELECT NEW.id * 8 + 2, NEW.title, CASE WHEN NEW.visibility = 'public' THEN 'collection' WHEN NEW.owner_id IS NULL THEN 'collection:hidden' ELSE 'collection:p' || NEW.owner_id END, NEW.id WHERE NEW.purpose IS NULL;
END
""",
    """
CREATE TRIGGER search_collections_delete AFTER DELETE ON collections BEGIN
    DELETE FROM search_index WHERE rowid = OLD.id * 8 + 2;
END
""",
    """
CREATE TRIGGER queue_jobs_insert AFTER INSERT ON queue_jobs BEGIN
    UPDATE queue_status SET
      queued = queued + (CASE WHEN NEW.state IN ('queued', 'running') THEN 1 ELSE 0 END),
      queued_weight = queued_weight + (CASE WHEN NEW.state IN ('queued', 'running') THEN NEW.weight ELSE 0 END),
      held = held + (CASE WHEN NEW.state = 'held' THEN 1 ELSE 0 END)
    WHERE queue = NEW.queue;
END
""",
    """
CREATE TRIGGER queue_jobs_delete AFTER DELETE ON queue_jobs BEGIN
    UPDATE queue_status SET
      queued = queued - (CASE WHEN OLD.state IN ('queued', 'running') THEN 1 ELSE 0 END),
      queued_weight = queued_weight - (CASE WHEN OLD.state IN ('queued', 'running') THEN OLD.weight ELSE 0 END),
      held = held - (CASE WHEN OLD.state = 'held' THEN 1 ELSE 0 END)
    WHERE queue = OLD.queue;
END
""",
    """
CREATE TRIGGER queue_jobs_update AFTER UPDATE OF state, weight, queue ON queue_jobs BEGIN
    UPDATE queue_status SET
      queued = queued - (CASE WHEN OLD.state IN ('queued', 'running') THEN 1 ELSE 0 END),
      queued_weight = queued_weight - (CASE WHEN OLD.state IN ('queued', 'running') THEN OLD.weight ELSE 0 END),
      held = held - (CASE WHEN OLD.state = 'held' THEN 1 ELSE 0 END)
    WHERE queue = OLD.queue;
    UPDATE queue_status SET
      queued = queued + (CASE WHEN NEW.state IN ('queued', 'running') THEN 1 ELSE 0 END),
      queued_weight = queued_weight + (CASE WHEN NEW.state IN ('queued', 'running') THEN NEW.weight ELSE 0 END),
      held = held + (CASE WHEN NEW.state = 'held' THEN 1 ELSE 0 END)
    WHERE queue = NEW.queue;
END
""",
    """
CREATE TRIGGER queue_jobs_video_gone AFTER DELETE ON videos BEGIN
    DELETE FROM queue_jobs WHERE subject_kind = 'video' AND subject_id = OLD.id;
END
""",
    """
CREATE TRIGGER queue_jobs_series_gone AFTER DELETE ON series BEGIN
    DELETE FROM queue_jobs WHERE subject_kind = 'series' AND subject_id = OLD.id;
    DELETE FROM queue_jobs WHERE subject_kind = 'season' AND subject_id = OLD.id;
END
""",
)

# Key, label, many values, browsable, system, closed.
FIELDS = (
    ("kind", "Kind", 0, 1, 1, 0),
    ("genre", "Genre", 1, 1, 0, 1),
    ("director", "Director", 1, 1, 0, 0),
    ("cast", "Cast", 1, 1, 0, 0),
    ("writer", "Writer", 1, 1, 0, 0),
    ("country", "Country", 1, 1, 0, 0),
    ("rated", "Rated", 0, 1, 0, 0),
)

ROWS = {
    "home": ("continue", "watch_later", "for_you", "because", "movies", "series"),
    "movies": ("recent", "other_genres"),
    "series": ("recent",),
}

GENRES = (
    "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "DIY", "Documentary", "Drama",
    "Espionage", "Family", "Fantasy", "Food", "Game Show", "History", "Horror", "Jidaigeki", "Music", "Musical",
    "Mystery", "News", "Noir", "Reality", "Romance", "Science Fiction", "Sport", "Supernatural", "Talk Show",
    "Thriller", "Travel", "War", "Western",
)  # fmt: skip

# term -> the genres it becomes; () leaves it out.
MAPPINGS = {
    "Sci-Fi": ("Science Fiction",), "Science-Fiction": ("Science Fiction",), "SF": ("Science Fiction",),
    "Film-Noir": ("Noir",), "Neo-noir": ("Noir",),
    "Children": ("Family",), "Kids": ("Family",),
    "Nature": ("Documentary",), "Docuseries": ("Documentary",),
    "Anime": ("Animation",), "Animated": ("Animation",),
    "Sports": ("Sport",), "Boxing": ("Sport",),
    "Police procedural": ("Crime",), "Crime comedy": ("Crime", "Comedy"),
    "Biopic": ("Biography",),
    "Legal": ("Drama",), "Medical": ("Drama",),
    "Reality-TV": ("Reality",), "Talk-Show": ("Talk Show",), "Game-Show": ("Game Show",),
    "Short": (), "Adult": (), "Season 6": (), "Flashback": (), "Film based on a novel": (),
    "Magic realist": (), "Prison": (),
}  # fmt: skip


def fold(text):
    """As `sanjuro.fold.fold`."""
    text = unicodedata.normalize("NFKD", text or "").casefold().replace("&", "and")
    return "".join(ch for ch in text if ch.isalnum())


def upgrade():
    db = op.get_bind()
    for statement in (*TABLES, *INDEXES, SEARCH_INDEX, *TRIGGERS):
        db.exec_driver_sql(statement)
    _seed(db)


def _seed(db):
    def insert(table, **values):
        columns = ", ".join(f'"{name}"' for name in values)
        marks = ", ".join(f":{name}" for name in values)
        return db.execute(sa.text(f"INSERT INTO {table} ({columns}) VALUES ({marks})"), values).lastrowid

    now = datetime.now(UTC).replace(tzinfo=None)
    insert("permissions", code="profile.manage", description="Add, rename and delete their own account's profiles")
    roles = {name: insert("roles", name=name, is_superuser=name == "admin") for name in ("admin", "user", "anonymous")}
    insert("role_permissions", role_id=roles["user"], permission_code="profile.manage")
    insert("settings", key="signup_enabled", value="true")
    insert("settings", key="default_signup_role", value="user")
    # Made here, not on first use, so a request never has to write it from inside another write transaction.
    insert("settings", key="public_id_key", value=secrets.token_hex(32))
    insert("library_stats", id=1)
    for page, names in ROWS.items():
        for position, name in enumerate(names):
            insert("page_rows", page=page, position=position, kind="builtin", builtin=name)

    fields = {}
    for position, (key, label, many, browsable, system, closed) in enumerate(FIELDS):
        fields[key] = insert(
            "fields", key=key, label=label, multi=many, browsable=browsable, position=position, system=system, closed=closed
        )
    genre = fields["genre"]
    genres = {name: insert("field_values", field_id=genre, value=name, fold=fold(name)) for name in GENRES}
    for term, targets in MAPPINGS.items():
        insert("genre_mappings", fold=fold(term), field_id=genre, term=term, updated_at=now)
        for name in targets:
            insert("genre_mapping_targets", fold=fold(term), value_id=genres[name])

    for name in ("lookups", "ratings"):
        db.execute(
            sa.text(
                "INSERT INTO plugins (name, version, state, changed_at, installed_at)"
                " VALUES (:name, '1', 'enabled', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"name": name},
        )
    insert("settings", key="plugins_version", value="ratings")


def downgrade():
    db = op.get_bind()
    # The triggers first: dropping a table deletes its rows, which they would follow into tables already gone.
    for statement in TRIGGERS:
        db.exec_driver_sql(f"DROP TRIGGER {statement.split()[2]}")
    db.exec_driver_sql("DROP TABLE search_index")
    for statement in reversed(TABLES):
        db.exec_driver_sql(f"DROP TABLE {statement.split()[2]}")
