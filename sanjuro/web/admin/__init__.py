"""Library's admin pages: users, sign-up, roles, backups, updates and settings (blueprint `admin`)."""

from . import backups, browse_plugins, plugins, site, updates, users  # noqa: F401  (registers their routes)
