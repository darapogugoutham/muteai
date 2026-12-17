"""Add Argon2 password hash storage for user accounts.

Revision ID: 0004_password_hash
Revises: 0003_review_render
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_password_hash"
down_revision = "0003_review_render"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_hash", sa.Text()))


def downgrade() -> None:
    op.drop_column("users", "password_hash")
