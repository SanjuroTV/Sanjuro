"""Library (the back office): pages for library editors and scanners (blueprint `manage`).

`index` is Library's Overview, with `scans`; the Fix up tools are `review`, `unplayable`, `videos` (one
video) and `bulk`; Organize is `metadata`, `fields` and `values`, `import_rules`,
`placement` (library collections and Arrange rows) and `seriesedit`. `shared` is what several of them use.
"""

from . import (  # noqa: F401  (registers their routes)
    bulk,
    fields,
    genres,
    import_rules,
    index,
    metadata,
    placement,
    review,
    scans,
    seriesedit,
    unplayable,
    values,
    videos,
)
