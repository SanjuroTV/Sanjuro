"""Pages for everyone who can watch (blueprint `browse`).

`home`, `movies` and `series` are the top bar's pages; `collections`, `pick` and `entries` are collections, adding
to one, and changing one's entries; `watch` is the player and the card menu; `media` serves files and images;
`about` is About Sanjuro and its licenses; `profiles` is Who's watching? and managing profiles; `shared` is what several pages use; their data comes from `web/pages/`.
"""

from .. import theme  # noqa: F401  (the theme pages are drawn in)
from . import about, account, collections, entries, history, home, media, movies, pick, preferences, profiles, search, select, series, watch  # noqa: F401  (registers their routes)
