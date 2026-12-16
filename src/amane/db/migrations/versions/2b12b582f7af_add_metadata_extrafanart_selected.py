"""add metadata extrafanart_selected

Revision ID: 2b12b582f7af
Revises: e23ae9ca4a36
Create Date: 2026-12-13 19:50:23.679008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '2b12b582f7af'
down_revision: str | None = 'e23ae9ca4a36'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """精选剧照列表; NULL 表示未设置 (沿用站点首桶 + 本地桶)."""
    op.add_column("metadata", sa.Column("extrafanart_selected", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("metadata", "extrafanart_selected")
