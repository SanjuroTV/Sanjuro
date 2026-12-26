"""Library's admin pages: users, sign-up, roles, backups and settings (blueprint `admin`)."""

from . import backups, plugins, site, users  # noqa: F401  (registers their routes)
