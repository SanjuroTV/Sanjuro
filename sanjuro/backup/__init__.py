"""Backup & restore: a zip of everything this server knows about its library and its people, and a restore that
replaces this server's data with a backup's. Video files are never included; restored records are attached to
the files here by fingerprint.

See docs/plans/2026-12-08-17-15-00-full-backup.md.
"""

FORMAT = "sanjuro-backup"
# The zip's layout and the manifest's shape. Only this version is read; each section has a version of its own.
VERSION = 3

# (name, label, version), in the order a restore applies them: each may need the ones before it. A section's
# version goes up when its files change; a reader takes every version up to its own.
SECTIONS = [
    ("settings", "Site settings and roles", 1),
    # 2: accounts without usernames (an email, and profiles named uniquely across the server).
    ("users", "Users and profiles", 2),
    # 2: a record for each video, naming its file by path as well as by fingerprint.
    ("metadata", "Metadata", 2),
    ("thumbnails", "Thumbnails", 1),
    ("subtitles", "Subtitles", 2),
    ("import_rules", "Import rules", 1),
    ("library_collections", "Shelves and rows", 1),
    ("personal_collections", "Playlists", 1),
    ("watch_history", "Watch history", 1),
]
# Sections earlier versions wrote, which hold nothing this one restores: not read, and no reason to refuse a backup.
RETIRED = {"api_keys"}
LABELS = {name: label for name, label, _version in SECTIONS}
VERSIONS = {name: version for name, _label, version in SECTIONS}
# The oldest version of a section this server still reads, and why an older one is refused.
OLDEST = {
    "users": (2, "was made before accounts lost their usernames, and can’t be restored here"),
    "metadata": (2, "was made before each video had its own details, and can’t be restored here"),
    "subtitles": (2, "was made before subtitles were listed in the database, and can’t be restored here"),
}
NAMES = [name for name, _label, _version in SECTIONS]
