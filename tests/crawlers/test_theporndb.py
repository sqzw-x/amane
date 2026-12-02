"""theporndb 爬虫单元测试: 检索与指纹的命中判据、应答投影.

应答按 TPDB 上的真实字段值构造: 端点与类型一一对应, `external_id` 是站内自己的键.
"""

from typing import Any
from unittest.mock import AsyncMock

import pytest

from amane.config import SiteConfig
from amane.crawlers.http import HttpClient
from amane.crawlers.models import SearchQuery
from amane.crawlers.sites.theporndb import ThePornDBCrawler, pick_record
from amane.parsing import ContentType

_TOKEN = "test-token"
_OSHASH = "859a35d864c0184b"


def _record(
    external_id: str,
    *,
    title: str = "",
    date: str = "",
    site: str = "",
    record_type: str = "Scene",
    record_id: str = "rec-1",
    slug: str = "",
) -> dict[str, Any]:
    return {
        "id": record_id,
        "external_id": external_id,
        "title": title,
        "date": date,
        "type": record_type,
        "slug": slug,
        "site": {"name": site},
    }


_DP_DIVA_MOVIE = _record(
    "4675481",
    title="Double Penetration Galore 2",
    date="2023-10-17",
    site="DP Diva",
    record_type="Movie",
    record_id="f8ee8ee4",
    slug="dpdiva-double-penetration-galore-2",
)
_DP_DIVA_SCENE = _record(
    "petite-blonde-maria-kazi-first-ever-dp",
    title="Petite Blonde Maria Kazi First Ever DP",
    date="2023-10-17",
    site="DP Diva",
    record_id="5919a529",
)
_OTHER_STUDIO_SAME_DAY = _record(
    "20130512_flower_tucci",
    title="Flower Tucci",
    date="2023-10-17",
    site="Hustler Unlimited",
)
_JAV_MIDV = _record(
    "midv-123",
    title="Midv 123",
    date="2022-06-03",
    site="Moodyz",
    record_type="JAV",
)


PICK_CASES: list[tuple[str, list[dict[str, Any]], str | None, dict[str, Any] | None]] = [
    # 非日期号: external_id 相等即是唯一判据
    ("JUL-085", [_record("jul-085")], None, _record("jul-085")),
    # 大小写与短横线不参与比对
    ("jul 085", [_record("JUL-085")], None, _record("JUL-085")),
    # 日期号: 片商 + 发布日期唯一即命中, 同日的他厂候选不参与
    ("Dpdiva.23.10.17", [_OTHER_STUDIO_SAME_DAY, _DP_DIVA_SCENE], None, _DP_DIVA_SCENE),
    # 两池各有一条同厂同日: 片商与日期判定不了, 交由文件名消歧
    ("Dpdiva.23.10.17", [_DP_DIVA_SCENE, _DP_DIVA_MOVIE], None, None),
    # 同上, 文件名含 movie 标题的每个词元 → 只认 movie
    (
        "Dpdiva.23.10.17",
        [_DP_DIVA_SCENE, _DP_DIVA_MOVIE],
        "/欧美/DP Diva/Dpdiva.23.10.17/Dpdiva.23.10.17 Double Penetration Galore 2.mp4",
        _DP_DIVA_MOVIE,
    ),
    # 文件名只有日期号, 对不上任何标题 → 未命中, 不回退
    ("Dpdiva.23.10.17", [_DP_DIVA_SCENE, _DP_DIVA_MOVIE], "/欧美/Dpdiva.23.10.17.mp4", None),
    # 片商与日期都对不上 → 未命中
    ("Blacked.26.03.29", [_DP_DIVA_SCENE], None, None),
    # 空结果
    ("JUL-085", [], None, None),
]


@pytest.mark.parametrize(("number", "raw", "file_path", "expected"), PICK_CASES)
def test_pick_record(
    number: str, raw: list[dict[str, Any]], file_path: str | None, expected: dict[str, Any] | None
) -> None:
    from amane.crawlers.sites.theporndb_api import SceneRecord

    records = [SceneRecord.model_validate(item) for item in raw]
    hit = pick_record(records, number, file_path)
    assert (hit.model_dump() if hit is not None else None) == (
        SceneRecord.model_validate(expected).model_dump() if expected is not None else None
    )


def _crawler(web: AsyncMock) -> ThePornDBCrawler:
    return ThePornDBCrawler(client=HttpClient(web=web), config=SiteConfig(api_token=_TOKEN))


FETCH_CASES: list[tuple[str, ContentType, str, list[dict[str, Any]], dict[str, Any] | None]] = [
    # JAV 只查 /jav: 精确 external_id 命中后按 external_id / title / date / studio 投影
    ("MIDV-123", ContentType.CENSORED, "jav", [_JAV_MIDV], _JAV_MIDV),
    # 只有同号的他厂条目: 链路走通但不命中
    ("MIDV-123", ContentType.CENSORED, "jav", [_record("midv-124")], None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("number", "content_type", "endpoint", "raw", "expected"), FETCH_CASES)
async def test_fetch(
    number: str,
    content_type: ContentType,
    endpoint: str,
    raw: list[dict[str, Any]],
    expected: dict[str, Any] | None,
) -> None:
    """检索词保持番号原样; 应答已含详情字段, 命中后不再按 id 取一次."""
    web = AsyncMock()
    web.get_json.return_value = {"data": raw}
    crawler = _crawler(web)

    metadata = await crawler.fetch(SearchQuery(number=number, content_type=content_type))

    url = web.get_json.await_args.args[0]
    assert url.startswith(f"https://api.theporndb.net/{endpoint}?")
    assert "parse=" in url
    if expected is None:
        assert metadata is None
        return
    assert metadata is not None
    assert metadata.number == expected["external_id"]
    assert web.get_json.await_count == 1


@pytest.mark.asyncio
async def test_fetch_western_queries_both_pools() -> None:
    """欧美日期号要查 movie 与 scene 两池: 同厂同日两边各有一条, 只查一池会命中错的那条."""
    web = AsyncMock()
    web.get_json.side_effect = [
        {"data": [_DP_DIVA_MOVIE]},
        {"data": [_DP_DIVA_SCENE]},
    ]
    crawler = _crawler(web)

    metadata = await crawler.fetch(
        SearchQuery(
            number="Dpdiva.23.10.17",
            file_path="/欧美/DP Diva/Dpdiva.23.10.17/Dpdiva.23.10.17 Double Penetration Galore 2.mp4",
            content_type=ContentType.WESTERN,
        )
    )

    urls = [call.args[0] for call in web.get_json.await_args_list]
    assert urls == [
        "https://api.theporndb.net/movies?parse=Dpdiva.23.10.17&per_page=25",
        "https://api.theporndb.net/scenes?parse=Dpdiva.23.10.17&per_page=25",
    ]
    assert metadata is not None
    assert metadata.title == "Double Penetration Galore 2"


@pytest.mark.asyncio
async def test_fetch_without_token_skips_http() -> None:
    """无 token 立即返回 None, 不发请求."""
    web = AsyncMock()
    crawler = ThePornDBCrawler(client=HttpClient(web=web), config=SiteConfig())

    assert await crawler.fetch(SearchQuery(number="JUL-085")) is None
    assert web.get_json.await_count == 0


@pytest.mark.asyncio
async def test_fetch_by_fingerprint() -> None:
    """指纹命中走 /scenes/hash/{hash}, 命中后不再发番号检索."""
    web = AsyncMock()
    web.get_json.return_value = {"data": _DP_DIVA_SCENE}
    crawler = _crawler(web)

    metadata = await crawler.fetch(SearchQuery(number="Dpdiva.23.10.17", file_hash=_OSHASH))

    assert metadata is not None
    assert metadata.external_id == "5919a529"
    assert web.get_json.await_args.args[0] == f"https://api.theporndb.net/scenes/hash/{_OSHASH}"
    assert web.get_json.await_count == 1


_KIN8_CUTIE = _record(
    "0236",
    title="Kin8 Cutie",
    date="2010-05-27",
    site="Kin8tengoku",
    record_id="96842b9f",
)
_KIN8_SHARED_HOUSE = _record(
    "4072",
    title="KIN8 Shared House",
    date="2025-07-31",
    site="Kin8tengoku",
    record_id="kin8-shared",
)
_OTHER_SHARED_ID = _record(
    "4072",
    title="Aiden Starr and Danny Wylde",
    date="2013-02-04",
    site="Men In Pain",
    record_id="other-4072",
)


KIN8_CASES: list[tuple[str, list[dict[str, Any]], dict[str, Any] | None]] = [
    # kin8 番号带站前缀, external_id 是站内 4 位 id
    ("KIN8-0236", [_KIN8_CUTIE], _KIN8_CUTIE),
    ("KIN8TENGOKU-0236", [_KIN8_CUTIE], _KIN8_CUTIE),
    # 他厂同号: 候选里有 kin8 条目时取 kin8 条目, 只有他厂条目不回退首条
    ("KIN8-4072", [_OTHER_SHARED_ID, _KIN8_SHARED_HOUSE], _KIN8_SHARED_HOUSE),
    ("KIN8-4072", [_OTHER_SHARED_ID], None),
]


@pytest.mark.parametrize(("number", "raw", "expected"), KIN8_CASES)
def test_pick_record_kin8(number: str, raw: list[dict[str, Any]], expected: dict[str, Any] | None) -> None:
    from amane.crawlers.sites.theporndb_api import SceneRecord

    records = [SceneRecord.model_validate(item) for item in raw]
    hit = pick_record(records, number, None)
    assert (hit.model_dump() if hit is not None else None) == (
        SceneRecord.model_validate(expected).model_dump() if expected is not None else None
    )
