"""airav 只认站内写法 ``FC2-PPV-<id>``, 其余番号用原样写法.

线上实录: 管线产出的 FC2 番号不带 PPV (``FC2-<id>``), 用该写法检索站内 0 条; 换成 ``FC2-PPV-<id>`` 命中.
假出站通道按 URL 子串路由, 未声明的 URL 一律失败, 因此检索词的形态, 顺序与请求次数都被断言 — 真实响应用例
只能断言最终命中, 覆盖不到这两者.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from amane.crawlers.models import SearchQuery
from amane.crawlers.sites.airav import AiravCrawler
from amane.net.errors import RequestError

from .driven import http_client

HIT = "https://airav.io/video?hid=99-22-03696"
# 站内条目标题以番号开头, 详情链接的 hid 与番号不同形.
HIT_PAGE = """<html><body>
<div class="oneVideo"><a href="/video?hid=99-22-03696"></a><h5>FC2-PPV-3061625 人生初拍攝。</h5></div>
</body></html>"""
EMPTY_PAGE = """<html><body><div class="no-result">0</div></body></html>"""
PREFIX_HIT = "https://airav.io/video?hid=99-27-06494"
PREFIX_HIT_PAGE = """<html><body>
<div class="oneVideo"><a href="/video?hid=99-27-06494"></a><h5>caribbeancom121723-001 标题</h5></div>
</body></html>"""
WRONG_LABEL_PAGE = PREFIX_HIT_PAGE.replace("caribbeancom121723-001", "1pondo_121723-001")

Route = Callable[[str], str]


def _ok(text: str) -> Route:
    def route(_url: str) -> str:
        return text

    return route


def _fake_web(routes: dict[str, Route]) -> AsyncMock:
    """URL 含某键即走该路由; 未声明的 URL 判失败."""
    web = AsyncMock()

    async def get_text(url: str, **kwargs: object) -> str:
        for pattern, route in routes.items():
            if pattern in url:
                return route(url)
        raise RequestError(url, "no mock matched")

    web.get_text.side_effect = get_text
    return web


SEARCH_CASES: list[tuple[str, dict[str, Route], str | None, list[str]]] = [
    # 管线产出的形态: 首个检索词换成站内写法, 一次请求命中
    ("FC2-3061625", {"kw=FC2-PPV-3061625": _ok(HIT_PAGE)}, HIT, ["FC2-PPV-3061625"]),
    # 入参已是站内写法: 形态重复, 不重发同一检索词 (该形态在站内也没有)
    ("FC2-PPV-3061625", {"kw=FC2-PPV-3061625": _ok(EMPTY_PAGE)}, None, ["FC2-PPV-3061625"]),
    # 站内写法落空后退回原样写法
    (
        "FC2-3061625",
        {"kw=FC2-PPV-3061625": _ok(EMPTY_PAGE), "kw=FC2-3061625": _ok(HIT_PAGE)},
        HIT,
        ["FC2-PPV-3061625", "FC2-3061625"],
    ),
    # 非 FC2 番号只用原样写法
    ("SSIS-497", {"kw=SSIS-497": _ok(EMPTY_PAGE)}, None, ["SSIS-497"]),
    # 站内只有相近番号: 不取首条
    (
        "FC2-3061625",
        {"kw=FC2-PPV-3061625": _ok(HIT_PAGE.replace("3061625", "3061620")), "kw=FC2-3061625": _ok(EMPTY_PAGE)},
        None,
        ["FC2-PPV-3061625", "FC2-3061625"],
    ),
    # 入参自带来源名: 原样检索词命中后不再多发请求
    (
        "caribbeancom121723-001",
        {"kw=caribbeancom121723-001": _ok(PREFIX_HIT_PAGE)},
        PREFIX_HIT,
        ["caribbeancom121723-001"],
    ),
    # 原样检索词为空时改用剥除来源名后的番号
    (
        "caribbeancom_121723-001",
        {"kw=caribbeancom_121723-001": _ok(EMPTY_PAGE), "kw=121723-001": _ok(PREFIX_HIT_PAGE)},
        PREFIX_HIT,
        ["caribbeancom_121723-001", "121723-001"],
    ),
    # 裸番号匹配带来源名的候选; 入参带来源名时候选来源名不同不能命中
    ("121723-001", {"kw=121723-001": _ok(PREFIX_HIT_PAGE)}, PREFIX_HIT, ["121723-001"]),
    (
        "caribbeancom121723-001",
        {"kw=caribbeancom121723-001": _ok(WRONG_LABEL_PAGE), "kw=121723-001": _ok(WRONG_LABEL_PAGE)},
        None,
        ["caribbeancom121723-001", "121723-001"],
    ),
    # 不可识别的来源名不改写检索词
    ("HEYZO-3607", {"kw=HEYZO-3607": _ok(EMPTY_PAGE)}, None, ["HEYZO-3607"]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "routes", "expected_url", "expected_terms"), SEARCH_CASES)
async def test_search_uses_site_spelling(
    query: str, routes: dict[str, Route], expected_url: str | None, expected_terms: list[str]
) -> None:
    web = _fake_web(routes)
    crawler = AiravCrawler(client=http_client(web))
    assert await crawler._search(SearchQuery(query)) == expected_url
    assert [call.args[0] for call in web.get_text.await_args_list] == [
        f"https://airav.io/search_result?kw={quote(term)}" for term in expected_terms
    ]
