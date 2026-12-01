"""add library subtitle source directory

Revision ID: 6ffa31b351c4
Revises: e23ae9ca4a36
Create Date: 2026-12-01 17:52:21.697418
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6ffa31b351c4"
down_revision: str | None = "e23ae9ca4a36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("libraries", sa.Column("subtitle_source_dir", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("libraries") as batch_op:
        batch_op.drop_column("subtitle_source_dir")
