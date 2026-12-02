"""功能标签的取值解析与收藏态查询.

``HotSettings.feature_tags`` 保存「功能标识 → 用户标签名」的映射. 端点按名称取标签行, 再交给
repository 写入或查询, 因此调用方不读配置, 也不缓存名称: 改名后下一次调用即落在新名上.
"""

from collections.abc import Sequence

from ...config.manager import HotSettings
from ...db.repo_types import UserTagScope
from ...db.repository import Repository


async def favorite_tag_id(repo: Repository, hot: HotSettings, *, scope: UserTagScope = "metadata") -> int | None:
    """收藏功能占用的标签 id; 标签尚未建立时为空 (无人收藏)."""
    tag = await repo.find_user_tag(hot.feature_tags.favorite)
    return tag.id if tag is not None else None


async def favorited_ids(
    repo: Repository,
    hot: HotSettings,
    ids: Sequence[int],
    *,
    scope: UserTagScope = "metadata",
) -> set[int]:
    """这批条目中已收藏的 id; 供列表与详情填 ``is_favorite``."""
    tag_id = await favorite_tag_id(repo, hot, scope=scope)
    if tag_id is None:
        return set()
    return await repo.list_user_tag_marked_ids(user_tag_id=tag_id, entity_ids=ids, scope=scope)
