# A linter, and datetimes in raw SQL

Two loose ends after the architecture work (commit 33f37ac). There was no linter: checking for unused imports
and undefined names took a throwaway script, and a few old ones had piled up. And every test run warned that
sqlite3's default datetime adapter is deprecated (Python 3.12). Status: **built**.

## Decisions

- **Maintainer (2026-11-27): add a linter and fix the warning.**
- **Ruff, with its default rules only** (`E4`, `E7`, `E9`, `F`): unused imports and variables, undefined names,
  redefinitions, and pycodestyle's syntax checks. Nothing about formatting or import order, so no file is
  rewritten to suit it. `line-length = 120`, though long lines aren't among the rules.
- **`bin/dev lint`** runs `ruff check` (arguments go to it); **CI runs it before the tests**. Ruff is a dev
  dependency, installed by `bin/dev setup`.
- **`F811` is off for tests**: test modules import fixtures from each other (`from .test_library_web import
  library`) and take them as arguments, which ruff reads as a redefinition. That's how the suite shares
  fixtures; moving them all into `conftest.py` wasn't worth it for this.
- **What it found** (68): 50 of those fixture imports; 11 unused imports (one in migration 0014, the rest in
  tests); unused locals in `home()` (`pages_read`, a leftover) and in one test; three lambdas assigned to names
  in tests; one f-string without placeholders; two `# noqa` comments in `backup/jobs.py` that ruff couldn't read.
  None was a bug. All fixed.
- **Datetimes in `text()` queries get SQLAlchemy's own format**: `db` registers an sqlite3 adapter writing
  `2026-11-27 00:13:14.000000`, as SQLAlchemy stores `DateTime` columns (and `date.isoformat` for dates). The
  deprecated default wrote `isoformat(" ")`, which drops the microseconds when they're zero, so a raw query
  given such a moment matched nothing stored. Only one test passed a datetime to raw SQL; no app code does yet.
- **The tests fail on that warning from now on** (`filterwarnings` in `pyproject.toml`), so a new raw query
  that bypasses the adapter can't slip in quietly.

## Tasks

- [x] `[tool.ruff]` in `pyproject.toml`, `ruff` in the dev dependencies, `bin/dev lint`, a CI step.
- [x] Every finding fixed; `bin/dev lint` passes.
- [x] The datetime and date adapters in `db.py`; the warning is an error in tests.
- [x] `test_raw_sql_compares_datetimes_as_the_orm_stores_them`: a moment with no microseconds, stored by the ORM,
  is found by a raw query (it fails without the adapter).
- [x] The full suite passes (303) with no warnings.

## Table scans and approvals

None. No queries were added or changed.
