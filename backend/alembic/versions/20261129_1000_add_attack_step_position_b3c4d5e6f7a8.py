"""add operator position to attack_step

Revision ID: b3c4d5e6f7a8
Revises: a9d4e2f7c1b8
Create Date: 2026-11-29 10:00:00.000000

Existing rows stay NULL, which sorts after explicit positions and keeps the
old insertion-id order until an operator reorders the phase.
"""

import sqlalchemy as sa

from alembic import op

revision = "b3c4d5e6f7a8"
down_revision = "a9d4e2f7c1b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("attack_step", sa.Column("position", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("attack_step", "position")
