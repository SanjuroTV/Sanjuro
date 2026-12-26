"""Installing a plugin from the directory, as a run (`runs`)

One row per try; `active` is 1 while it runs, unique, so one runs at a time.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-25
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "plugin_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("active", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("step", sa.String(16), nullable=False),
    )
    op.create_index("ix_plugin_runs_active", "plugin_runs", ["active"], unique=True)


def downgrade():
    op.drop_table("plugin_runs")
