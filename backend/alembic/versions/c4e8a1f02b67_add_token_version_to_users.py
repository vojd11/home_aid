"""add token_version to users

Revision ID: c4e8a1f02b67
Revises: b7c3d9e14f20
Create Date: 2026-12-25 00:00:00.000000

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e8a1f02b67'
down_revision = 'b7c3d9e14f20'
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column that signing out raises to end a user's tokens."""
    # Idempotent: the app applies the same change on startup (app/db/init_db.py)
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0")


def downgrade() -> None:
    """Remove the column."""
    op.drop_column('users', 'token_version')
