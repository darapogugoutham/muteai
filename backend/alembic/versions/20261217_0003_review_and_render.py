"""Store transcript words, review confirmation, and render mode.

Revision ID: 0003_review_render
Revises: 0002_job_enqueued_at
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_review_render"
down_revision = "0002_job_enqueued_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("transcript", sa.JSON()))
    op.add_column("jobs", sa.Column("reviewed_at", sa.DateTime(timezone=True)))
    op.add_column("jobs", sa.Column("render_mode", sa.String(8)))


def downgrade() -> None:
    op.drop_column("jobs", "render_mode")
    op.drop_column("jobs", "reviewed_at")
    op.drop_column("jobs", "transcript")
