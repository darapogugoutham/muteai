"""Record when an uploaded job is enqueued.

Revision ID: 0002_job_enqueued_at
Revises: 0001_initial_schema
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_job_enqueued_at"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("enqueued_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("jobs", "enqueued_at")
