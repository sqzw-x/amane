"""按用户选择从来源 raw 算出 ``update_metadata`` 的 updates. 无 I/O."""

from ..crawlers.models import normalize_score
from .engine import RAW_TO_DB_FIELD, SCALAR_FIELD_NAMES


def _actor_names_from_raw(value: object) -> object:
    """raw 里 actors 可能是 list[str] 或 FilmActor 字典; 写入 Metadata 只用展示名."""
    if not isinstance(value, list):
        return value
    names: list[str] = []
    for item in value:
        if isinstance(item, str) and item:
            names.append(item)
        elif isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name:
                names.append(name)
    return names


def _scores_from_raw(snapshot: dict[str, object]) -> object:
    """raw 存站点原值与满分, 落库的 ``scores`` 已归一为十分制.

    满分缺失 (旧快照 / 未声明量表的来源) 时原样写入, 与聚合口径一致.
    """
    score = snapshot.get("score")
    if not isinstance(score, int | float) or isinstance(score, bool):
        return score
    score_max = snapshot.get("score_max")
    return normalize_score(float(score), score_max if isinstance(score_max, int | float) else None)


def compute_merge_updates(
    raw: dict[str, dict[str, object]], field_sources: dict[str, str], selections: dict[str, str]
) -> dict[str, object]:
    """未知来源或字段抛 ``ValueError``; 值为 ``None`` 的项跳过.

    重命名字段以 ``{source: value}`` 保留来源; 单源字段的来源并入 ``field_sources``.
    """
    updates: dict[str, object] = {}
    field_sources_updates: dict[str, str] = {}

    for field, source in selections.items():
        if source not in raw:
            raise ValueError(f"source '{source}' not found in raw data")
        if field not in raw[source]:
            raise ValueError(f"field '{field}' not found for source '{source}'")

        value = raw[source][field]
        if value is None:
            continue

        db_field = RAW_TO_DB_FIELD.get(field, field)
        merged = _actor_names_from_raw(value) if field == "actors" else value
        if field == "score":
            merged = _scores_from_raw(raw[source])
        updates[db_field] = {source: merged} if db_field != field else merged

        if field in SCALAR_FIELD_NAMES:
            field_sources_updates[field] = source

    if field_sources_updates:
        updates["field_sources"] = {**field_sources, **field_sources_updates}

    return updates
