"""中文索引站番号前的来源名: airav 与 iqqtv 共用同一套解析与比对."""

from ..parsing import is_same_number

_SOURCE_LABELS = ("caribbeancom", "1pondo", "10musume", "pacopacomama")


def split_source_label(number: str) -> tuple[str | None, str]:
    """番号 → (来源名, 去掉来源名的番号); 不认得的写法原样返回, 来源名为 None.

    来源名可带一个前导下划线, 与番号之间可直接相连或以 ``_`` / ``-`` 分隔.
    """
    candidate = number.removeprefix("_")
    folded = candidate.casefold()
    for label in _SOURCE_LABELS:
        if not folded.startswith(label):
            continue
        rest = candidate[len(label) :]
        if rest[:1] in ("_", "-"):
            rest = rest[1:]
        if rest[:1].isdigit():
            return label, rest
    return None, number


def matches_source_number(found: str, query: str) -> bool:
    """候选番号是否与入参同指一部; 入参带来源名时, 候选须为同一来源名."""
    found_label, found_number = split_source_label(found)
    query_label, query_number = split_source_label(query)
    if query_label is not None and found_label != query_label:
        return False
    return is_same_number(found_number, query_number)
