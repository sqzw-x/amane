"""normalize metadata scores to ten point scale

Revision ID: e23ae9ca4a36
Revises: 140a67ab3526
Create Date: 2026-11-30 21:50:45.792761

评分按来源量表 (5 / 10) 归一为十分制: 给存量 raw 快照补 score_max, 并按它重算 scores.
新抓取的快照由聚合写入同一口径, 因此这里只处理存量行.
"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e23ae9ca4a36"
down_revision: str | None = "140a67ab3526"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 存量站点满分. 表只在迁移里存在, 运行期满分由来源随快照写出.
_SITE_SCORE_MAX: dict[str, float] = {"dmm": 5.0, "javdb": 5.0, "javlibrary": 10.0}
_DEFAULT_SCORE_MAX = 10.0


def _site_of(key: str) -> str:
    """缓存键可能是 ``site:lang``, 取站点段查表."""
    return key.split(":", 1)[0]


def _as_scores(value: Any) -> dict[str, float]:
    """列的 JSON 读出可能是字符串或已解析的 dict."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}
    if not isinstance(value, dict):
        return {}
    return {key: float(score) for key, score in value.items() if isinstance(score, int | float)}


def _rewrite(raw: Any, scores: Any) -> tuple[str | None, str | None]:
    """返回 (新 raw, 新 scores); 无改动的一项为 None."""
    data = raw
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return None, None
    if not isinstance(data, dict):
        return None, None

    existing = _as_scores(scores)
    raw_changed = False
    # raw 里所有已知量表的站点都补齐量表; 换算同样只碰这些站点.
    for site_key, snapshot in data.items():
        if not isinstance(snapshot, dict):
            continue
        max_score = _SITE_SCORE_MAX.get(_site_of(site_key))
        if max_score is None or "score_max" in snapshot:
            continue
        snapshot["score_max"] = max_score
        raw_changed = True

    # scores 的键集与顺序是字段链的产物: 按原顺序重算, 未知量表原样保留.
    normalized: dict[str, float] = {}
    for site_key, current in existing.items():
        max_score = _SITE_SCORE_MAX.get(_site_of(site_key))
        snapshot = data.get(site_key)
        score = snapshot.get("score") if isinstance(snapshot, dict) else None
        if max_score is None or not isinstance(score, int | float) or isinstance(score, bool):
            normalized[site_key] = current
            continue
        normalized[site_key] = float(score) * _DEFAULT_SCORE_MAX / max_score

    raw_text = json.dumps(data, ensure_ascii=False) if raw_changed else None
    scores_text = json.dumps(normalized, ensure_ascii=False) if normalized != existing else None
    return raw_text, scores_text


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, raw, scores FROM metadata")).fetchall()
    for row in rows:
        new_raw, new_scores = _rewrite(row.raw, row.scores)
        if new_raw is None and new_scores is None:
            continue
        conn.execute(
            sa.text("UPDATE metadata SET raw = COALESCE(:raw, raw), scores = COALESCE(:scores, scores) WHERE id = :id"),
            {"raw": new_raw, "scores": new_scores, "id": row.id},
        )


def downgrade() -> None:
    # 归一前的原值与量表已在 raw 中, 不回退列值.
    pass
