"""What's kept of an installed plugin for when its code is gone

`label` and `tables` (a JSON list) are written from its manifest when it's installed and at each start, so it can
still be shown and uninstalled. `problem` says why its own migrations failed; it's off while there is one.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("plugins", sa.Column("label", sa.String(64), nullable=True))
    op.add_column("plugins", sa.Column("tables", sa.Text(), nullable=True))
    op.add_column("plugins", sa.Column("problem", sa.Text(), nullable=True))


def downgrade():
    for column in ("problem", "tables", "label"):
        op.execute(f"ALTER TABLE plugins DROP COLUMN {column}")
