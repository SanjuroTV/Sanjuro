"""What the browse pages show, as plain data: cards and sections, no routes and no templates.

`web/browse/` renders these values as HTML and the API (`web/api/`, to come) returns them as JSON, so both read
the same rows the same way (docs/plans/2026-11-26-21-32-18-apple-tv.md). A value holds public ids, numbers,
strings, image URLs and nested dicts and lists of them: nothing a template could follow into the database.

`cards.py` builds every card in bulk; each other module is one page's data.
"""
