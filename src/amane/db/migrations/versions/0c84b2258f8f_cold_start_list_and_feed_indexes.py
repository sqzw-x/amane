"""cold start list and feed indexes

Revision ID: 0c84b2258f8f
Revises: e23ae9ca4a36
Create Date: 2026-12-15 01:16:42.957160

- 列表排序键 created_at / title / release 无索引, 按其排序要扫描全表并排序.
- 单列 ``(x DESC)`` 已足够: SQLite 索引条目尾部自带 rowid 升序, 而 id 是 rowid 别名, 故 ``ORDER BY x DESC, id ASC``
  正向直接命中, 反向由 ``TEMP B-TREE FOR LAST TERM`` 兜底末列; 不必创建双列索引, 也不必保存正反两份.
- feed_items 的未读计数在 (忽略, 已读) 两个等值谓词后按 feed_id 聚合, 三列都进索引才能覆盖.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0c84b2258f8f"
down_revision: str | None = "e23ae9ca4a36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 带方向的索引 SQLite 无法反射, autogenerate 生成不出来, 须手写.
    op.execute(sa.text("CREATE INDEX ix_metadata_created_at ON metadata (created_at DESC)"))
    op.execute(sa.text("CREATE INDEX ix_metadata_title ON metadata (title DESC)"))
    op.execute(sa.text("CREATE INDEX ix_metadata_release ON metadata (release DESC)"))
    op.create_index("ix_feed_items_unread", "feed_items", ["ignored_at", "read_at", "feed_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_feed_items_unread", table_name="feed_items")
    op.drop_index("ix_metadata_release", table_name="metadata")
    op.drop_index("ix_metadata_title", table_name="metadata")
    op.drop_index("ix_metadata_created_at", table_name="metadata")
