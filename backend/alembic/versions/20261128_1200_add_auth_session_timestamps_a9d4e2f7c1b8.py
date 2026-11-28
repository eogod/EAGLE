"""add create_time/update_time to auth_session

Revision ID: a9d4e2f7c1b8
Revises: f1a2b3c4d5e6
Create Date: 2026-11-28 12:00:00.000000

AuthSession inherits Base timestamps, but the table was created without them,
so every login failed with "column auth_session.create_time does not exist".
"""

import sqlalchemy as sa

from alembic import op

revision = "a9d4e2f7c1b8"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "auth_session",
        sa.Column(
            "create_time",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column(
        "auth_session",
        sa.Column(
            "update_time",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade():
    op.drop_column("auth_session", "update_time")
    op.drop_column("auth_session", "create_time")
