"""The example plugin's notes

Revision ID: example_0001
Revises:
Create Date: 2026-12-09
"""
import sqlalchemy as sa
from alembic import op

revision = "example_0001"
down_revision = None
branch_labels = ("example",)
# No `depends_on` a core revision: a plugin's migrations run only once the core's are done
# (`migrate.upgrade_installed`, `lifecycle.install`), and the core can then move back past it.
depends_on = None


def upgrade():
    op.create_table(
        "example_notes",
        sa.Column("video_id", sa.Integer, primary_key=True),
        sa.Column("text", sa.String(200), nullable=False),
    )


def downgrade():
    op.drop_table("example_notes")
