"""library templates preset group

Revision ID: 87c208372b40
Revises: 5b9335c09f86
Create Date: 2026-12-01 14:51:49.654149

把散在 libraries 上的九个模板列收拢为一个 JSON 列 `templates`. 列的取值与
`amane.organize.path_templates.OutputTemplates` 一致 (保留 None 表示用默认值),
因此这里逐列搬到新结构, 不丢既有配置.
"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

from amane.organize.path_templates import VIDEO_TEMPLATE_DEFAULT

# revision identifiers, used by Alembic.
revision: str = "87c208372b40"
down_revision: str | None = "5b9335c09f86"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 旧列名 → 新结构体的键. video 列非空, 其余可空.
_TEMPLATE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("video", "video_template"),
    ("thumb", "thumb_template"),
    ("poster", "poster_template"),
    ("fanart", "fanart_template"),
    ("extrafanart", "extrafanart_template"),
    ("extrafanart_name", "extrafanart_name_template"),
    ("nfo", "nfo_template"),
    ("trailer", "trailer_template"),
    ("subtitle", "subtitle_template"),
)


def upgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        batch.add_column(sa.Column("templates", sa.JSON(), nullable=False, server_default="{}"))

    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, " + ", ".join(column for _key, column in _TEMPLATE_COLUMNS) + " FROM libraries")
    ).all()
    for row in rows:
        # 旧列可空, 且空白等价于未设置 (当时靠调用处回落默认值). 新结构体九项都拒绝空串,
        # 且缺省值即生效值, 因此空白与 NULL 一样按"未设置"跳过, 由字段默认值接管.
        content = {
            key: row[index + 1]
            for index, (key, _column) in enumerate(_TEMPLATE_COLUMNS)
            if isinstance(row[index + 1], str) and row[index + 1].strip()
        }
        conn.execute(
            sa.text("UPDATE libraries SET templates = :content WHERE id = :id"),
            {"content": json.dumps(content, ensure_ascii=False), "id": row[0]},
        )

    with op.batch_alter_table("libraries") as batch:
        batch.alter_column("templates", server_default=None)
        for _key, column in reversed(_TEMPLATE_COLUMNS):
            batch.drop_column(column)


def downgrade() -> None:
    with op.batch_alter_table("libraries") as batch:
        for _key, column in _TEMPLATE_COLUMNS:
            # SQLite 要求新增的非空列带默认值; 回填在下面按 templates 内容逐行做.
            nullable = column != "video_template"
            batch.add_column(sa.Column(column, sa.VARCHAR(), nullable=nullable, server_default=""))

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, templates FROM libraries")).all()
    for row in rows:
        content: dict[str, Any] = row[1] if isinstance(row[1], dict) else json.loads(row[1] or "{}")
        # 键存在而值为空串是用户显式保存的, 原样还原; 键不存在说明用的是默认值, 补回默认.
        # video_template 非空列不能留 NULL, 且旧版读空串会直接报"模板解析为库根目录", 因此这条必须回填.
        assignments = {
            column: (content[key] or "")
            if key in content
            else (VIDEO_TEMPLATE_DEFAULT if column == "video_template" else "")
            for key, column in _TEMPLATE_COLUMNS
        }
        sets = ", ".join(f"{column} = :{column}" for column in assignments)
        conn.execute(sa.text(f"UPDATE libraries SET {sets} WHERE id = :id"), {**assignments, "id": row[0]})

    with op.batch_alter_table("libraries") as batch:
        batch.drop_column("templates")
