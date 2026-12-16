"""DMM 来源的图片候选地址与 cid → 番号.

分类目录改写、候选顺序与 cid 形态是 DMM 详情页与 r18 dump 共用的契约; 页面解析走 TOML 数据驱动.
"""

from unittest.mock import AsyncMock

import pytest
from parsel import Selector

from amane.config.manager import SiteConfig
from amane.crawlers.http import HttpClient
from amane.crawlers.models import MediaMetadata, SearchQuery
from amane.crawlers.sites.dmm import DmmCrawler, _dmm_release_date, _extrafanart_urls, _strip_cid_prefix
from amane.crawlers.sites.dmm_cdn import image_candidates, poster_candidates


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-10-22T15:00:00Z", "2026-10-23"),
        ("2025-12-31T15:00:00+00:00", "2026-01-01"),
        ("2023-10-19T01:00:00Z", "2023-10-19"),
        ("2026-10-23T00:00:00+09:00", "2026-10-23"),
        ("2026-10-22T23:00:00+08:00", "2026-10-22"),
        ("2026-10-23T00:00:00", "2026-10-23"),
        ("2026-10-23", "2026-10-23"),
        ("", None),
        ("2026-02-30T15:00:00Z", None),
    ],
)
def test_dmm_release_date(value: str, expected: str | None) -> None:
    assert _dmm_release_date(value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "response"),
    [
        (
            "https://video.dmm.co.jp/av/content/?id=snos00420",
            {"data": {"ppvContent": {"title": "SNOS-420", "deliveryStartDate": "2026-10-22T15:00:00Z"}}},
        ),
        (
            "https://tv.dmm.co.jp/detail/?content=ssis00497",
            {"data": {"fanzaTvPlus": {"content": {"title": "SSIS-497", "startDeliveryAt": "2026-10-22T15:00:00Z"}}}},
        ),
        (
            "https://tv.dmm.com/vod/detail/?seasonId=123",
            {"data": {"video": {"titleName": "DMM TV", "startPublicAt": "2026-10-22T15:00:00Z"}}},
        ),
    ],
)
async def test_graphql_release_dates_are_normalized(url: str, response: dict[str, object]) -> None:
    client = AsyncMock(spec=HttpClient)
    client.post_json.return_value = response
    metadata = await DmmCrawler(client)._scrape(url)
    assert metadata is not None
    assert metadata.release == "2026-10-23"


@pytest.mark.parametrize(
    ("image_url", "expected"),
    [
        (
            "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295pl.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295pl.jpg",
                "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295pl.jpg",
            ],
        ),
        (
            "https://pics.dmm.co.jp/mono/movie/118abf295r/118abf295rpl.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295r/118abf295rpl.jpg",
                "https://pics.dmm.co.jp/mono/movie/118abf295r/118abf295rpl.jpg",
            ],
        ),
        (
            "https://pics.dmm.co.jp/mono/movie/japanese/n_617db0242/n_617db0242pl.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/n_617db0242/n_617db0242pl.jpg",
                "https://pics.dmm.co.jp/mono/movie/japanese/n_617db0242/n_617db0242pl.jpg",
            ],
        ),
        (
            "https://pics.dmm.co.jp/digital/video/ssis00497/ssis00497pl.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497pl.jpg",
                "https://pics.dmm.co.jp/digital/video/ssis00497/ssis00497pl.jpg",
            ],
        ),
        (
            "https://pics.dmm.co.jp/digital/amateur/ako254/ako254jp.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/digital/amateur/ako254/ako254jp.jpg",
                "https://pics.dmm.co.jp/digital/amateur/ako254/ako254jp.jpg",
            ],
        ),
        (
            "https://pics.dmm.co.jp/digital/e-book/b044appnt00019/b044appnt00019pl.jpg",
            ["https://pics.dmm.co.jp/digital/e-book/b044appnt00019/b044appnt00019pl.jpg"],
        ),
        ("https://pics.dmm.co.jp/p/ms/top/pic_packing.jpg", ["https://pics.dmm.co.jp/p/ms/top/pic_packing.jpg"]),
        # 已在高清 CDN 上的地址不重复推导.
        (
            "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295pl.jpg",
            ["https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295pl.jpg"],
        ),
        # 缩放查询串返回缩略图, 高清与标准地址都去掉.
        (
            "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497pl.jpg?w=384&h=288&t=margin&f=webp",
            ["https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497pl.jpg"],
        ),
        (
            "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295pl.jpg?w=384&h=288",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295pl.jpg",
                "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295pl.jpg",
            ],
        ),
        ("https://javdb.com/cover.jpg", ["https://javdb.com/cover.jpg"]),
        # 段数不足的异常路径仍构造高清候选, 由下载期按序回退.
        (
            "https://pics.dmm.co.jp/mono/movie/broken.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/broken.jpg",
                "https://pics.dmm.co.jp/mono/movie/broken.jpg",
            ],
        ),
    ],
)
def test_image_candidates(image_url: str, expected: list[str]) -> None:
    assert image_candidates(image_url) == expected


@pytest.mark.parametrize(
    ("cover_url", "expected"),
    [
        (
            "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295pl.jpg",
            [
                "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295ps.jpg",
                "https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295ps.jpg",
            ],
        ),
        # 已在高清 CDN 上的封面同样只换成 ps 形态.
        (
            "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497pl.jpg",
            ["https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497ps.jpg"],
        ),
        (
            "https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295pl.jpg?w=384&h=288&t=margin&f=webp",
            ["https://awsimgsrc.dmm.co.jp/pics_dig/mono/movie/118abf295/118abf295ps.jpg"],
        ),
        # 非 pl 形态 (含 ps 本身) 不给海报候选.
        ("https://pics.dmm.co.jp/mono/movie/adult/118abf295/118abf295ps.jpg", []),
        ("https://pics.dmm.co.jp/digital/video/ssis00497/ssis00497jp-1.jpg", []),
        ("", []),
    ],
)
def test_poster_candidates(cover_url: str, expected: list[str]) -> None:
    assert poster_candidates(cover_url) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        # 通販旧块: a/@href 给中等尺寸, 归一到 jp-N.
        (
            '<div id="sample-image-block"><a href="https://pics.dmm.co.jp/digital/video/118abf295/118abf295-1.jpg">'
            "<img></a></div>",
            ["https://pics.dmm.co.jp/digital/video/118abf295/118abf295jp-1.jpg"],
        ),
        # レンタル块: img/@src 给中等尺寸.
        (
            '<div id="sample-image-block"><a name="sample-image" id="sample-image1">'
            '<img src="https://pics.dmm.co.jp/digital/video/118abf295/118abf295-2.jpg"></a></div>',
            ["https://pics.dmm.co.jp/digital/video/118abf295/118abf295jp-2.jpg"],
        ),
        # 月額块: img/@src 已给高清地址并带缩放参数; 首图是封面, 跳过.
        (
            '<div id="sample-image-block">'
            '<a class="js-image-modal"><img src="https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497pl.jpg'
            '?w=384&amp;h=288&amp;t=margin&amp;f=webp"></a>'
            '<a class="js-image-modal"><img src="https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497jp-1.jpg'
            '?w=384&amp;h=288&amp;t=margin&amp;f=webp"></a></div>',
            ["https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/ssis00497/ssis00497jp-1.jpg"],
        ),
        # 高清地址给中等尺寸时同样归一到 jp-N.
        (
            '<div id="sample-image-block"><a><img src="https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/adn00431/adn00431-3.jpg"></a></div>',
            ["https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/adn00431/adn00431jp-3.jpg"],
        ),
        # 没有样品图块时不给剧照.
        ('<div id="sample-image-block"></div>', []),
        ("<html><body><p>no gallery</p></body></html>", []),
    ],
)
def test_extrafanart_urls(html: str, expected: list[str]) -> None:
    assert _extrafanart_urls(Selector(text=html)) == expected


@pytest.mark.parametrize(
    ("cid", "retail", "expected"),
    [
        # 通販 / レンタル cid 在番号前带厂商代码, 番号按原位数保留.
        ("118abf295", True, "ABF-295"),
        ("118abf295r", True, "ABF-295"),
        ("118abf007r", True, "ABF-007"),
        ("1dldss542", True, "DLDSS-542"),
        ("1sods098", True, "SODS-098"),
        ("9spone001", True, "SPONE-001"),
        ("125umd1029", True, "UMD-1029"),
        ("h_1059godr1287", True, "GODR-1287"),
        # FANZA 限定版标记与番号后缀不参与番号.
        ("d2gvh891", True, "GVH-891"),
        ("1fns264tk1", True, "FNS-264"),
        ("1sgki108v", True, "SGKI-108"),
        # 配信 cid 无厂商代码, 编号是 5 位补零.
        ("ssis00497", False, "SSIS-497"),
        ("sora00652a", False, "SORA-652"),
        ("adn00431", False, "ADN-431"),
        # 数字开头的番号只出现在配信柜台.
        ("13dsvr01968", False, "13DSVR-1968"),
        # 无法判定时返回 cid 大写.
        ("abc", True, "ABC"),
        ("118", True, "118"),
        ("", True, ""),
    ],
)
def test_cid_to_number(cid: str, retail: bool, expected: str) -> None:
    assert DmmCrawler._cid_to_number(cid, retail=retail) == expected


@pytest.mark.parametrize(
    ("content_id", "expected"),
    [
        # 数字版 cid 带站点前缀, 剥掉后才是番号段.
        ("1sgki00013", "sgki00013"),
        ("118abp313", "abp313"),
        ("13gvg00148", "gvg00148"),
        ("1stars00312", "stars00312"),
        ("h_086goul00001", "goul00001"),
        # 旁支后缀保留, 剥完仍与番号不等, 因而不算精确匹配.
        ("1sgki00013c", "sgki00013c"),
        ("118abp313dod", "abp313dod"),
        ("118abw014dod", "abw014dod"),
        ("sora00652a", "sora00652a"),
        # 纯数字标识不受影响.
        ("1234567", "1234567"),
    ],
)
def test_strip_cid_prefix(content_id: str, expected: str) -> None:
    assert _strip_cid_prefix(content_id) == expected


@pytest.mark.parametrize(
    ("urls", "expected"),
    [
        # 同番号的旁支 (c 分卷) 不能因为字典序更大就胜出.
        (
            [
                "https://video.dmm.co.jp/av/content/?id=1sgki00013",
                "https://video.dmm.co.jp/av/content/?id=1sgki00013a",
                "https://video.dmm.co.jp/av/content/?id=1sgki00013b",
                "https://video.dmm.co.jp/av/content/?id=1sgki00013c",
            ],
            "https://video.dmm.co.jp/av/content/?id=1sgki00013",
        ),
        # 特典版 (dod) 同理.
        (
            [
                "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp313dod/",
                "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp313/",
            ],
            "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp313/",
        ),
    ],
)
def test_selection_prefers_plain_cid_over_variant(urls: list[str], expected: str) -> None:
    exact_ids = frozenset({"sgki00013", "sgki013", "abp00313", "abp313"})
    chosen = max(urls, key=lambda u: DmmCrawler._selection_key(u, exact_ids))
    assert chosen == expected


def _sibling_candidate_set(urls: list[str], exact_ids: frozenset[str]) -> list[str]:
    chosen = max(urls, key=lambda u: DmmCrawler._selection_key(u, exact_ids))
    chosen_cid = DmmCrawler._url_content_id(chosen)
    found = []
    for url in urls:
        cid = DmmCrawler._url_content_id(url)
        if not cid or not chosen_cid or cid == chosen_cid:
            continue
        if cid.startswith(chosen_cid) and len(cid) == len(chosen_cid) + 1 and cid[-1].isalpha():
            found.append(cid)
    return sorted(set(found))


def test_variant_siblings_are_single_letter_suffixes() -> None:
    """只认「正片 cid + 单个字母」的分卷旁支; 特典版 dod 性质不同, 不入列."""
    urls = [
        "https://video.dmm.co.jp/av/content/?id=1sgki00013",
        "https://video.dmm.co.jp/av/content/?id=1sgki00013a",
        "https://video.dmm.co.jp/av/content/?id=1sgki00013b",
        "https://video.dmm.co.jp/av/content/?id=1sgki00013c",
        # 短番号是通販柜台, 分类优先级低于配信, 不会抢走正片.
        "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=1sgki013",
    ]
    exact_ids = frozenset({"sgki00013", "sgki013"})
    assert _sibling_candidate_set(urls, exact_ids) == ["1sgki00013a", "1sgki00013b", "1sgki00013c"]


def test_variant_siblings_exclude_deluxe_edition() -> None:
    urls = [
        "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp313/",
        "https://www.dmm.co.jp/mono/dvd/-/detail/=/cid=118abp313dod/",
    ]
    exact_ids = frozenset({"abp00313", "abp313"})
    assert _sibling_candidate_set(urls, exact_ids) == []


@pytest.mark.asyncio
async def test_variant_stills_merge_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """开关打开时把旁支的剧照并到正片之后, 重复的不再追加."""

    async def fake_search(query, options=None):
        return "https://video.dmm.co.jp/av/content/?id=1sgki00013", ["1sgki00013a", "1sgki00013b"]

    async def fake_scrape(url, options=None):
        return MediaMetadata(number="SGKI-013", title="t", extrafanart=["https://x/main-1.jpg"])

    async def fake_stills(cid):
        # 旁支返回 pl + 剧照; 与正片重复的图不再追加.
        return [f"https://x/{cid}-pl.jpg", f"https://x/{cid}.jpg", "https://x/main-1.jpg"]

    crawler = DmmCrawler(AsyncMock(spec=HttpClient), config=SiteConfig(merge_variant_stills=True))
    monkeypatch.setattr(crawler, "_search_with_siblings", fake_search)
    monkeypatch.setattr(crawler, "_scrape", fake_scrape)
    monkeypatch.setattr(crawler, "_variant_stills", fake_stills)

    result = await crawler.fetch(SearchQuery(number="SGKI-013"))
    assert result is not None
    assert result.extrafanart == [
        "https://x/main-1.jpg",
        "https://x/1sgki00013a-pl.jpg",
        "https://x/1sgki00013a.jpg",
        "https://x/1sgki00013b-pl.jpg",
        "https://x/1sgki00013b.jpg",
    ]


@pytest.mark.asyncio
async def test_variant_stills_skipped_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭: 旁支的剧照不合并, 也不多发一次请求."""

    async def fake_search(query, options=None):
        return "https://video.dmm.co.jp/av/content/?id=1sgki00013", ["1sgki00013a"]

    async def fake_scrape(url, options=None):
        return MediaMetadata(number="SGKI-013", title="t", extrafanart=["https://x/main-1.jpg"])

    async def boom(cid):
        raise AssertionError("关闭时不该请求旁支")

    crawler = DmmCrawler(AsyncMock(spec=HttpClient), config=SiteConfig())
    monkeypatch.setattr(crawler, "_search_with_siblings", fake_search)
    monkeypatch.setattr(crawler, "_scrape", fake_scrape)
    monkeypatch.setattr(crawler, "_variant_stills", boom)

    result = await crawler.fetch(SearchQuery(number="SGKI-013"))
    assert result is not None
    assert result.extrafanart == ["https://x/main-1.jpg"]
