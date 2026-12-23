"""media file path key

Revision ID: fba1fbdf3649
Revises: 335d6ba6c277
Create Date: 2026-12-23 21:13:08.446494

media_files.path_key 是 path 的归一化比较键 (NFC / normcase / normpath), 供 watcher
删除做 SQL 前缀查询. 存量回填走 Python 的 path_key, 与运行时写入同口径.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from amane.utils.path import path_key

# revision identifiers, used by Alembic.
revision: str = "fba1fbdf3649"
down_revision: str | None = "335d6ba6c277"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("media_files", sa.Column("path_key", sa.String(), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, path FROM media_files")).fetchall()
    if rows:
        conn.execute(
            sa.text("UPDATE media_files SET path_key = :key WHERE id = :id"),
            [{"key": path_key(str(row[1])), "id": row[0]} for row in rows],
        )
    with op.batch_alter_table("media_files") as batch:
        batch.alter_column("path_key", existing_type=sa.String(), nullable=False)
        batch.create_index(op.f("ix_media_files_path_key"), ["path_key"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("media_files") as batch:
        batch.drop_index(op.f("ix_media_files_path_key"))
        batch.drop_column("path_key")
