"""index linked media files only

Revision ID: 335d6ba6c277
Revises: 0c84b2258f8f
Create Date: 2026-12-15 10:51:39.308378
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "335d6ba6c277"
down_revision: str | None = "0c84b2258f8f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("ix_media_files_metadata_id", table_name="media_files")
    op.create_index(
        "ix_media_files_metadata_id", "media_files", ["metadata_id"], sqlite_where=sa.text("metadata_id IS NOT NULL")
    )


def downgrade() -> None:
    op.drop_index("ix_media_files_metadata_id", table_name="media_files")
    op.create_index("ix_media_files_metadata_id", "media_files", ["metadata_id"])
