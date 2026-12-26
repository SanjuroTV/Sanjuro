# Repair genre tables a draft of 0027 made

A backup on a server failed: `no such column: m.field_id`, listing the genre mappings. That server's
`genre_mappings` and `genre_unmapped` had no `field_id` column and no `ix_genre_*_field` index, though it was at
revision 0031. `bin/deploy` copies the working tree, so a draft of migration 0027 had been deployed before the
genres commit; Alembic recorded 0027 as done and the final version never ran there. Every other table matched the
models. Status: **built**.

## Tasks

- [x] Migration 0032: where `field_id` is missing, add it (in place, nullable at the SQLite level, referencing
  `fields`), fill it with the genre field's id, create the index. A database 0027 made in full is left alone.
- [x] Tests: the draft shape is repaired with its mapping targets kept and the index used; a full database is
  unchanged.

## Why in place

Rebuilding the tables would drop them inside the migration's transaction, where foreign keys are on, and
cascade-delete their `genre_mapping_targets` and `genre_waiting` rows. `ALTER TABLE … ADD COLUMN` can't add a
REFERENCES column with a non-NULL default, so the repaired column is nullable; the app always writes it.

## Table scans and approvals

- **Migration 0032 updates every row of `genre_mappings` and `genre_unmapped`**, once, at upgrade, and only on a
  database with the draft shape. Approved by the maintainer (2026-12-02). Both tables hold only the genre list's
  mappings and the terms waiting for one (a few dozen rows), and filling the new column has to touch
  each row; the alternative, re-seeding the mappings, would lose ones an admin edited.
