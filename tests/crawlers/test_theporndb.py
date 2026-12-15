"""theporndb 爬虫单元测试: 检索与指纹的命中判据、应答投影.

应答按 TPDB 上的真实字段值构造: 端点与类型一一对应, `external_id` 是站内自己的键.
"""

from typing import Any
from unittest.mock import AsyncMock

import pytest

from amane.config import SiteConfig
from amane.crawlers.http import HttpClient
from amane.crawlers.models import SearchQuery
from amane.crawlers.sites.theporndb import (
    ThePornDBCrawler,
    _poster_urls,
    _runtime_minutes,
    _tokens,
    narrow_by_title,
    pick_record,
)
from amane.crawlers.sites.theporndb_api import SceneRecord, parse_records
from amane.enums import ActorGender
from amane.net.errors import FailureKind, RequestError, RequestFailure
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
_APOSTROPHE = _record(
    "blacked:natural-stunner-borrows-bffs-secret-boy-toy",
    title="Natural Stunner Borrows BFF's Secret Boy-Toy",
    date="2026-03-29",
    site="Blacked",
    record_id="18034cf2",
    slug="blacked-natural-stunner-borrows-bffs-secret-boy-toy",
)
_JAV_MIDV = _record(
    "midv-123",
    title="Midv 123",
    date="2022-06-03",
    site="Moodyz",
    record_type="JAV",
)
_NUMERIC_SCENE = _record(
    "48890",
    title="Ocean's Sex Iii",
    date="2018-10-31",
    site="VirtualRealPorn",
    record_id="rec-48890",
    slug="virtualrealporn-oceans-sex-iii",
)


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
    # kin8 番号带站前缀, external_id 是站内 4 位 id
    ("KIN8-0236", [_KIN8_CUTIE], None, _KIN8_CUTIE),
    ("KIN8TENGOKU-0236", [_KIN8_CUTIE], None, _KIN8_CUTIE),
    # 他厂同号: 候选里有 kin8 条目时取 kin8 条目, 只有他厂条目不回退首条
    ("KIN8-4072", [_OTHER_SHARED_ID, _KIN8_SHARED_HOUSE], None, _KIN8_SHARED_HOUSE),
    ("KIN8-4072", [_KIN8_SHARED_HOUSE, _OTHER_SHARED_ID], None, _KIN8_SHARED_HOUSE),
    ("KIN8-4072", [_OTHER_SHARED_ID], None, None),
    # 裸数字 shared id 的两条 external_id 命中: 不依赖候选顺序, 消歧不了即未命中
    ("4072", [_KIN8_SHARED_HOUSE, _OTHER_SHARED_ID], None, None),
    ("4072", [_OTHER_SHARED_ID, _KIN8_SHARED_HOUSE], None, None),
    # 文件名对得上唯一候选的标题时命中, 两种候选顺序结果相同
    (
        "4072",
        [_KIN8_SHARED_HOUSE, _OTHER_SHARED_ID],
        "/欧美/Kin8tengoku/KIN8 Shared House.mp4",
        _KIN8_SHARED_HOUSE,
    ),
    (
        "4072",
        [_OTHER_SHARED_ID, _KIN8_SHARED_HOUSE],
        "/欧美/Kin8tengoku/KIN8 Shared House.mp4",
        _KIN8_SHARED_HOUSE,
    ),
    (
        "4072",
        [_KIN8_SHARED_HOUSE, _OTHER_SHARED_ID],
        "/欧美/Men In Pain/Aiden Starr and Danny Wylde.mp4",
        _OTHER_SHARED_ID,
    ),
    (
        "4072",
        [_OTHER_SHARED_ID, _KIN8_SHARED_HOUSE],
        "/欧美/Men In Pain/Aiden Starr and Danny Wylde.mp4",
        _OTHER_SHARED_ID,
    ),
    # 文件名只有数字, 对不上任何标题 → 未命中
    ("4072", [_KIN8_SHARED_HOUSE, _OTHER_SHARED_ID], "/欧美/4072.mp4", None),
]


def _assert_picked(hit: SceneRecord | None, expected: dict[str, Any] | None) -> None:
    assert (hit.model_dump() if hit is not None else None) == (
        SceneRecord.model_validate(expected).model_dump() if expected is not None else None
    )


@pytest.mark.parametrize(("number", "raw", "file_path", "expected"), PICK_CASES)
def test_pick_record(
    number: str, raw: list[dict[str, Any]], file_path: str | None, expected: dict[str, Any] | None
) -> None:
    records = [SceneRecord.model_validate(item) for item in raw]
    _assert_picked(pick_record(records, number, file_path), expected)


def _crawler(web: AsyncMock) -> ThePornDBCrawler:
    return ThePornDBCrawler(client=HttpClient(web=web), config=SiteConfig(api_token=_TOKEN))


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
async def test_fetch_numeric_number_falls_back_to_external_id() -> None:
    """纯数字番号是场景的 external_id: parse 两池都空后按 external_id 对同样端点重查."""
    web = AsyncMock()
    web.get_json.side_effect = [
        {"data": []},
        {"data": []},
        {"data": []},
        {"data": [_NUMERIC_SCENE]},
    ]
    crawler = _crawler(web)

    metadata = await crawler.fetch(SearchQuery(number="48890", content_type=ContentType.WESTERN))

    urls = [call.args[0] for call in web.get_json.await_args_list]
    assert urls == [
        "https://api.theporndb.net/movies?parse=48890&per_page=25",
        "https://api.theporndb.net/scenes?parse=48890&per_page=25",
        "https://api.theporndb.net/movies?external_id=48890&per_page=25",
        "https://api.theporndb.net/scenes?external_id=48890&per_page=25",
    ]
    assert metadata is not None
    # 番号保留入参写法, external_id 仍是站内键.
    assert (metadata.number, metadata.title, metadata.external_id) == ("48890", "Ocean's Sex Iii", "rec-48890")


@pytest.mark.asyncio
async def test_fetch_external_id_fallback_rejects_unmatched_record() -> None:
    """回退结果同样要过 pick_record: external_id 与番号不符的条目不算命中."""
    web = AsyncMock()
    web.get_json.side_effect = [
        {"data": []},
        {"data": []},
        {"data": []},
        {"data": [_record("48891", title="Ocean's Sex Iii", date="2018-10-31", site="VirtualRealPorn")]},
    ]
    crawler = _crawler(web)

    assert await crawler.fetch(SearchQuery(number="48890", content_type=ContentType.WESTERN)) is None


@pytest.mark.asyncio
async def test_fetch_without_token_skips_http() -> None:
    """无 token 立即返回 None, 不发请求."""
    web = AsyncMock()
    crawler = ThePornDBCrawler(client=HttpClient(web=web), config=SiteConfig())

    assert await crawler.fetch(SearchQuery(number="JUL-085")) is None
    assert web.get_json.await_count == 0


@pytest.mark.asyncio
async def test_fingerprint_other_failure_propagates() -> None:
    """404 之外的指纹失败照旧冒泡, 不吞成未命中."""
    web = AsyncMock()
    web.get_json.side_effect = RequestError(
        "https://api.theporndb.net/scenes/hash/abc",
        RequestFailure(kind=FailureKind.HTTP_STATUS, status=500, message="HTTP 500"),
    )
    crawler = _crawler(web)

    with pytest.raises(RequestError):
        await crawler.fetch(SearchQuery(number="MIDV-123", file_hash="abc"))


# --- 词元与消歧 ---

TOKEN_CASES: list[tuple[str, set[str]]] = [
    # 纯数字词元保留: 欧美合集带番次, 丢掉 2 与 3 会让续集互相认领
    ("Double Penetration Galore 2", {"double", "penetration", "galore", "2"}),
    # 重音折叠: NFKD 分解后剔除组合字符, Ménage 与 Menage 同形
    ("Ménage à Trois", {"menage", "trois"}),
    # 撇号剔除后再切分: 标题常写 BFF's, 文件名常写 BFFs, 两者必须同形
    ("Borrows BFF's Secret", {"borrows", "bffs", "secret"}),
    ("Borrows BFF’s Secret", {"borrows", "bffs", "secret"}),
]


@pytest.mark.parametrize(("text", "expected"), TOKEN_CASES)
def test_tokens(text: str, expected: set[str]) -> None:
    assert _tokens(text) == expected


NARROW_CASES: list[tuple[list[dict[str, Any]], str | None, int | None]] = [
    # 续集第 3 部不能认领第 2 部
    ([_DP_DIVA_MOVIE], "/x/Dpdiva.23.10.17 Double Penetration Galore 3.mp4", None),
    # 番次对得上才命中
    ([_DP_DIVA_MOVIE], "/x/Dpdiva.23.10.17 Double Penetration Galore 2.mp4", 0),
    # 候选标题带撇号、文件名不带时仍要命中 (真实欧美标题的常见形态)
    ([_APOSTROPHE], "/x/Blacked.26.03.29 Natural Stunner Borrows BFFs Secret Boy-Toy.mp4", 0),
    # 无文件路径时无法消歧
    ([_DP_DIVA_MOVIE], None, None),
    # 候选标题没有可用词元时不能被认领
    ([{"id": "x", "title": "..."}], "/x/anything.mp4", None),
    # 纯日期号文件名对不上任何标题, 不会凭空认领同一日期的条目
    ([_DP_DIVA_MOVIE], "/x/Dpdiva.23.10.17.mp4", None),
]


@pytest.mark.parametrize(("raw", "file_path", "expected_index"), NARROW_CASES)
def test_narrow_by_title(raw: list[dict[str, Any]], file_path: str | None, expected_index: int | None) -> None:
    candidates = [SceneRecord.model_validate(item) for item in raw]
    hit = narrow_by_title(candidates, file_path)
    assert hit is None if expected_index is None else hit is candidates[expected_index]


# --- 端点路由 ---

#: (类型, 端点前缀); WESTERN 是唯一取两池的, None 走回退端点
ENDPOINT_CASES: list[tuple[ContentType | None, list[str]]] = [
    (ContentType.CENSORED, ["/jav?parse=", "/jav?external_id="]),
    (ContentType.AMATEUR, ["/jav?parse=", "/jav?external_id="]),
    (ContentType.HENTAI, ["/jav?parse=", "/jav?external_id="]),
    (ContentType.UNCENSORED, ["/scenes?parse=", "/scenes?external_id="]),
    (ContentType.CHINESE, ["/scenes?parse=", "/scenes?external_id="]),
    (ContentType.FC2, ["/scenes?parse=", "/scenes?external_id="]),
    (
        ContentType.WESTERN,
        ["/movies?parse=", "/scenes?parse=", "/movies?external_id=", "/scenes?external_id="],
    ),
    # Handler 未填类型时的回退: 只发场景池
    (None, ["/scenes?parse=", "/scenes?external_id="]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("content_type", "expected"), ENDPOINT_CASES)
async def test_endpoint_routing(content_type: ContentType | None, expected: list[str]) -> None:
    """单池类型只发判定得了的那个端点, 不跨池试探; parse 未命中时同一端点再按 external_id 重查."""
    web = AsyncMock()
    web.get_json.return_value = {"data": []}
    crawler = _crawler(web)

    await crawler.fetch(SearchQuery(number="X-001", content_type=content_type))

    urls = [call.args[0] for call in web.get_json.await_args_list]
    assert len(urls) == len(expected)
    for url, prefix in zip(urls, expected, strict=True):
        assert prefix in url


# --- 应答解析 ---

#: (应答, 保留条数, 整表不可读的原因, 逐条丢弃的字段路径个数)
PARSE_CASES: list[tuple[object, int, str, int]] = [
    (None, 0, "payload is not an object", 0),
    ({}, 0, "data is not an array", 0),
    ({"data": {}}, 0, "data is not an array", 0),
    # 空表是合法的「池里没有」, 两个断点都不该触发
    ({"data": []}, 0, "", 0),
    # 元素不是对象属于逐条丢弃, 不是整表不可读
    ({"data": [None, 1, "x"]}, 0, "", 3),
    # 单条脏数据只跳过该条, 不毁掉整次检索; 丢弃的字段路径要能说出来
    ({"data": [{"external_id": 7}, {"external_id": "ok"}]}, 1, "", 1),
]


@pytest.mark.parametrize(("payload", "expected", "unreadable", "dropped"), PARSE_CASES)
def test_parse_records(payload: object, expected: int, unreadable: str, dropped: int) -> None:
    """整表不可读与逐条丢弃是两个断点, 各自都要能被区分出来."""
    outcome = parse_records(payload)
    assert len(outcome.records) == expected
    assert outcome.unreadable == unreadable
    assert len(outcome.dropped) == dropped


def test_projection() -> None:
    """条目 → 元数据: 站内字段逐项落到目标字段, 评分保留原值并声明满分."""
    record = SceneRecord.model_validate(
        {
            **_JAV_MIDV,
            "duration": 7260,
            "rating": 4.5,
            "description": "plot",
            "tags": [{"name": "A"}, {"name": ""}],
            "directors": [{"name": "D"}],
            "performers": [
                {"name": "F", "extra": {"gender": "Female"}},
                {"name": "M", "extra": {"gender": "Male"}},
                # 欧美条目该字段大面积空缺, 此时落 unknown
                {"name": "U"},
                {"name": ""},
            ],
            "slug": "midv-123",
            "type": "JAV",
            "background": {"small": "THUMB-S", "full": "THUMB-F"},
        }
    )

    metadata = ThePornDBCrawler._to_metadata(record, "MIDV-123")

    assert metadata.number == "MIDV-123"
    assert metadata.title == "Midv 123"
    assert metadata.studio == "Moodyz"
    assert metadata.release == "2022-06-03"
    assert metadata.runtime == 121
    assert metadata.plot == "plot"
    assert metadata.tags == ["A"]
    assert metadata.directors == ["D"]
    assert [(a.name, a.gender) for a in metadata.actors] == [
        ("F", ActorGender.FEMALE),
        ("M", ActorGender.MALE),
        ("U", ActorGender.UNKNOWN),
    ]
    assert (metadata.score, metadata.score_max) == (4.5, 5.0)
    # 缩略图只取最小档: 别的档是同一张图的裁切, 不能顶替
    assert metadata.thumb_urls == ["THUMB-S"]
    assert metadata.source_url == "https://theporndb.net/jav/midv-123"


#: 只钉分支决策; 秒→分的换算是纯算术, 由投影测试覆盖
DURATION_CASES: list[tuple[int, int | None]] = [
    (0, None),
    (-5, None),
    # 不足一分钟给 0 而不是 None: 片长确实存在
    (59, 0),
]


@pytest.mark.parametrize(("raw", "expected"), DURATION_CASES)
def test_runtime_minutes(raw: int, expected: int | None) -> None:
    record = SceneRecord.model_validate({"duration": raw})
    assert _runtime_minutes(record.duration) == expected


POSTER_CASES: list[tuple[dict[str, object], str]] = [
    # 竖版海报优先于横版封面与缩略图
    ({"posters": {"full": "F"}, "poster": "P", "image": "I"}, "F"),
    # 缺竖版时退回横版, 再退到缩略图
    ({"poster": "P", "image": "I"}, "P"),
    ({"image": "I"}, "I"),
    # 竖版缺 full 档时逐级回退
    ({"posters": {"medium": "M", "small": "S"}}, "M"),
    # movie 池的 posters 与 background 同源 (都是横版), 此时让位给真正的竖版封面
    (
        {"posters": {"full": "BG"}, "background": {"full": "BG"}, "image": "PORTRAIT"},
        "PORTRAIT",
    ),
    # 两者不同源时仍以 posters 为准
    (
        {"posters": {"full": "P"}, "background": {"full": "BG"}, "image": "PORTRAIT"},
        "P",
    ),
    # 只有 poster 指向背景图时同样算同源
    ({"poster": "BG", "background": {"full": "BG"}, "image": "PORTRAIT"}, "PORTRAIT"),
    # 键集合差一档时也要认出同源, 否则横版背景又被当成海报
    (
        {"posters": {"full": "BG", "small": "S"}, "background": {"full": "BG"}, "image": "PORTRAIT"},
        "PORTRAIT",
    ),
    # 同源且没有竖版封面时给空表, 不拿横版图冒充海报
    ({"posters": {"full": "BG"}, "background": {"full": "BG"}, "image": ""}, ""),
]


@pytest.mark.parametrize(("fields", "expected"), POSTER_CASES)
def test_poster_urls(fields: dict[str, object], expected: str) -> None:
    record = SceneRecord.model_validate(fields)
    assert _poster_urls(record) == ([expected] if expected else [])
