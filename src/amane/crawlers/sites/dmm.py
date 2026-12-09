"""按 URL 分类路由到 digital / mono / rental / Fanza TV / DMM TV 解析器."""

import json
import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from enum import StrEnum

from parsel import Selector
from pydantic import ValidationError

from ...enums import ActorGender, SiteName
from ...net.errors import FailureReason, SourceError, parse_detail
from ...utils.dates import normalize_calendar_date
from ..base import Crawler, CrawlerProfile
from ..http import RequestError
from ..models import FetchOptions, MediaMetadata, SearchQuery, film_actors
from ..parsing import CSSSelector, extract_all_texts, extract_text
from .dmm_api import (
    DigitalResponse,
    DmmTvResponse,
    FanzaTvResponse,
    _DigitalSampleImage,
    digital_payload,
    dmm_tv_payload,
    fanza_tv_payload,
)
from .dmm_cdn import image_candidates, poster_candidates

#: 各分类页面与接口给出的评分都是五分制.
_SCORE_MAX = 5.0


class Category(StrEnum):
    FANZA_TV = "fanza_tv"
    DMM_TV = "dmm_tv"
    DIGITAL = "digital"
    PRIME = "prime"
    MONTHLY = "monthly"
    MONO = "mono"
    RENTAL = "rental"
    OTHER = "other"


_CATEGORY_PRIORITY: dict[Category, int] = {
    Category.DIGITAL: 100,
    Category.FANZA_TV: 90,
    Category.DMM_TV: 80,
    Category.MONO: 60,
    Category.PRIME: 50,
    Category.MONTHLY: 40,
    Category.RENTAL: 30,
    Category.OTHER: 0,
}


def _strip_cid_prefix(content_id: str) -> str:
    """去掉内容标识前的站点前缀, 只留番号段.

    DMM 的内容标识不是整齐的 ``番号 + 零填充``: 数字版常带 ``1`` 前缀 (``1sgki00013``),
    有的带 ``118`` / ``13``, 月额与素人站带 ``h_086`` 一类. 不剥掉就和检索番号对不上,
    同番号的旁支 (``1sgki00013c``) 反而因为字典序更大被选中.

    只在前缀后面紧跟字母时剥离, 纯数字标识不受影响.
    """
    return re.sub(r"^(?:h_\d+|\d+)(?=[a-z])", "", content_id.lower())


def _parse_category(url: str) -> Category:
    if "tv.dmm.co.jp" in url:
        return Category.FANZA_TV
    if "tv.dmm.com" in url:
        return Category.DMM_TV
    if "/digital/" in url or "video.dmm.co.jp" in url:
        return Category.DIGITAL
    if "/prime/" in url:
        return Category.PRIME
    if "/monthly/" in url:
        return Category.MONTHLY
    if "/mono/" in url:
        return Category.MONO
    if "/rental/" in url:
        return Category.RENTAL
    return Category.OTHER


def _dmm_release_date(value: str) -> str | None:
    """DMM 配信字段的 UTC 时间戳按日本标准时间 (UTC+09:00) 取日."""
    try:
        timestamp = datetime.fromisoformat(value.strip())
        if timestamp.utcoffset() == timedelta(0):
            return timestamp.astimezone(timezone(timedelta(hours=9))).date().isoformat()
    except ValueError, OverflowError:
        pass
    return normalize_calendar_date(value)


# 样品图块三代布局的地址位置: 通販的旧块在 a/@href, 新块与月額在 img/@src, レンタル在 img/@src.
_EXTRAFANART_SELECTORS = (
    "//div[@id='sample-image-block']/a/@href",
    "//a[@name='sample-image']/img/@data-lazy",
    "//a[@name='sample-image']/img/@src",
    "//div[@id='sample-image-block']//img/@src",
)
_EXTRAFANART_NUM_RE = re.compile(r"-(?P<num>\d+)\.jpg$")


def _high_res_sample(url: str | None) -> str | None:
    """样品图地址 → 高清剧照地址; 封面与其它非剧照地址返回 None.

    页面与 GraphQL 均返回中等尺寸 (`{cid}-N.jpg`), 高清副本统一为 `{cid}jp-N.jpg`;
    已是高清地址 (月額页带缩放参数) 时归一结果不变.
    """
    if not url:
        return None
    url = url.split("?", 1)[0].split("#", 1)[0]
    match = _EXTRAFANART_NUM_RE.search(url)
    if match is None:
        return None
    stem = url[: match.start()].removesuffix("jp")
    return f"{stem}jp-{match.group('num')}.jpg"


def _extrafanart_urls(html: Selector) -> list[str]:
    """样品图块 → 高清剧照地址; 封面与其它非剧照地址跳过."""
    urls: list[str] = []
    for raw in extract_all_texts(html, *_EXTRAFANART_SELECTORS):
        url = _high_res_sample(raw)
        if url is not None:
            urls.append(url)
    return urls


def _digital_extrafanart(images: Sequence[_DigitalSampleImage]) -> list[str]:
    """GraphQL 样品图 → 高清剧照地址; 不可放大的老片缺 largeImageUrl, 回退 imageUrl 归一."""
    urls: list[str] = []
    for image in images:
        url = _high_res_sample(image.largeImageUrl or image.imageUrl)
        if url is not None:
            urls.append(url)
    return urls


class DmmCrawler(Crawler):
    @classmethod
    def profile(cls) -> CrawlerProfile:
        return CrawlerProfile(
            name=SiteName.DMM,
            base_url="https://www.dmm.co.jp",
            urls=[
                "https://api.video.dmm.co.jp",
                "https://api.tv.dmm.co.jp",
                "https://api.tv.dmm.com",
            ],
            cookies={"age_check_done": "1"},
        )

    async def _search(self, query: SearchQuery, options: FetchOptions | None = None) -> str | None:
        url, _ = await self._search_with_siblings(query, options)
        return url

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """在正片结果之上合并分卷旁支的剧照.

        正片页只放一部分剧照, 旁支各带一组 (SGKI-013 正片 15 张, 三个旁支再加 24 张).
        旁支从检索结果里取, 不额外搜索; 每个旁支多一次接口调用, 因此由
        ``scraping.site_config.dmm.merge_variant_stills`` 控制, 默认关闭.
        """
        url, siblings = await self._search_with_siblings(query, options)
        if not url:
            self.logger.warning("search miss", number=query.number)
            return None
        result = await self._scrape(url, options)
        if result is None or not siblings or not self._merges_variant_stills():
            return result

        merged = list(result.extrafanart)
        for cid in siblings:
            merged.extend(url for url in await self._variant_stills(cid) if url not in merged)
        return result.model_copy(update={"extrafanart": merged})

    def _merges_variant_stills(self) -> bool:
        return bool(self.config and self.config.merge_variant_stills)

    async def _variant_stills(self, cid: str) -> list[str]:
        """取旁支页面的剧照; 单个旁支失败只跳过它, 不影响正片结果."""
        try:
            response = await self.client.post_json("https://api.video.dmm.co.jp/graphql", json=digital_payload(cid))
            parsed = DigitalResponse.model_validate(response)
        except (RequestError, ValidationError) as e:
            self.logger.debug("variant stills failed", cid=cid, error=str(e))
            return []
        data = parsed.data.ppvContent
        if data is None:
            return []
        # 旁支的 pl 是整张跨页封面, 用它领这一组, 观看时能看出分卷的边界.
        cover = data.packageImage.largeUrl if data.packageImage else None
        stills = _digital_extrafanart(data.sampleImages)
        return ([cover] if cover else []) + stills

    async def _search_with_siblings(
        self, query: SearchQuery, options: FetchOptions | None = None
    ) -> tuple[str | None, list[str]]:
        """返回选中的详情地址与同番号旁支的内容标识.

        搜索页把「正片 + 分卷旁支」一并列出 (``1sgki00013`` 与 ``...13a`` / ``...13b`` /
        ``...13c``), 旁支各有正片页没有的整组剧照. 只认单字母后缀, 特典版 (``...313dod``)
        性质不同, 不算旁支.
        """
        number = query.number
        number_lower = number.lower()

        # 拆出前缀与数字.
        match = re.search(r"([a-z]+)-?(\d+)", number_lower)
        if not match:
            return None, []
        prefix = match.group(1)
        digits = match.group(2)

        # 数字 >=5 位且以 00 开头时去掉前导 00 (DMM cid 填充).
        if len(digits) >= 5 and digits.startswith("00"):
            digits = digits[2:]

        # 搜索变体: 五位零填充与去填充.
        number_00 = f"{prefix}{digits:0>5}"
        number_no_00 = f"{prefix}{digits}"

        search_urls = [
            f"https://www.dmm.co.jp/search/=/searchstr={number_00}/sort=ranking/",
            f"https://www.dmm.co.jp/search/=/searchstr={number_no_00}/sort=ranking/",
        ]

        all_urls: set[str] = set()
        last_error: RequestError | None = None
        any_ok = False
        for search_url in search_urls:
            try:
                text = await self.client.get_html(search_url, cookies=self.cookies)
            except RequestError as exc:
                last_error = exc
                continue
            any_ok = True
            html = Selector(text=text)
            found = self._parse_search_results(html, prefix, digits)
            all_urls.update(found)
            if all_urls:
                break

        if not all_urls:
            if not any_ok and last_error is not None:
                raise last_error
            return None, []

        # 选择键依次为分类优先级、与规范化检索番号完全相等、URL 字典序, 末位键消除 set 迭代顺序的影响.
        exact_ids = frozenset({number_00, number_no_00})
        sorted_urls = sorted(all_urls, key=lambda u: self._selection_key(u, exact_ids), reverse=True)
        if not sorted_urls:
            return None, []

        chosen = sorted_urls[0]
        chosen_cid = DmmCrawler._url_content_id(chosen)
        siblings: list[str] = []
        if chosen_cid:
            for candidate in all_urls:
                cid = DmmCrawler._url_content_id(candidate)
                if not cid or cid == chosen_cid:
                    continue
                # 只认「正片 cid + 单个字母」的分卷旁支.
                if cid.startswith(chosen_cid) and len(cid) == len(chosen_cid) + 1 and cid[-1].isalpha():
                    siblings.append(cid)
        return chosen, sorted(set(siblings))

    def _parse_search_results(self, html: Selector, prefix: str, digits: str) -> list[str]:
        # 详情 URL 嵌在 script 里, 同时试转义与非转义两种 JSON 写法.
        raw_urls = set(html.re(r'detailUrl\\":\\"(.*?)\\"'))
        if not raw_urls:
            raw_urls = set(html.re(r'"detailUrl":"(.*?)"'))

        if not raw_urls:
            return []

        n_padded = f"{prefix}{digits:0>5}"
        n_short = f"{prefix}{digits}"

        results = []
        for raw_url in raw_urls:
            try:
                url = raw_url.encode("utf-8").decode("unicode_escape")
            except UnicodeDecodeError, ValueError:
                url = raw_url
            if re.search(rf"[^a-z]{re.escape(n_padded)}[^0-9]", url) or re.search(
                rf"[^a-z]{re.escape(n_short)}[^0-9]", url
            ):
                results.append(url)

        return results

    @staticmethod
    def _selection_key(url: str, exact_ids: frozenset[str]) -> tuple[int, int, str]:
        """候选选择键, 值大者优先: 分类优先级 > 番号完全相等 > URL 字典序.

        ``exact_ids`` 为检索番号的零填充与去填充两种形态. 详情 URL 的内容标识去掉站点前缀后
        与之相等时, 优先于 ``sora00652a`` / ``118abp313dod`` 一类带后缀变体. 末位键保证同优先级
        同精确度下仍有确定结果.
        """
        priority = _CATEGORY_PRIORITY.get(_parse_category(url), 0)
        content_id = DmmCrawler._url_content_id(url)
        exact = 1 if content_id is not None and _strip_cid_prefix(content_id) in exact_ids else 0
        return (priority, exact, url)

    @staticmethod
    def _url_content_id(url: str) -> str | None:
        """从详情 URL 提取内容标识并转小写; 取 cid / id / content 查询参数."""
        match = re.search(r"(?:cid|id|content)=([^/&?]+)", url)
        return match.group(1).lower() if match else None

    async def _scrape(self, url: str, options: FetchOptions | None = None) -> MediaMetadata | None:
        category = _parse_category(url)
        match category:
            case Category.FANZA_TV:
                return await self._scrape_fanza_tv(url)
            case Category.DMM_TV:
                return await self._scrape_dmm_tv(url)
            case Category.DIGITAL:
                return await self._scrape_digital(url, self.cookies)
            case Category.MONO | Category.PRIME | Category.MONTHLY:
                return await self._scrape_mono(url, self.cookies)
            case Category.RENTAL:
                return await self._scrape_rental(url, self.cookies)
            case _:
                return None

    async def _scrape_digital(self, url: str, cookies: dict[str, str]) -> MediaMetadata | None:
        cid_match = re.search(r"(?:cid|id)=([^/&?]+)", url)
        if not cid_match:
            return None
        cid = cid_match.group(1)

        response = await self.client.post_json("https://api.video.dmm.co.jp/graphql", json=digital_payload(cid))

        try:
            resp = DigitalResponse.model_validate(response)
        except ValidationError as e:
            self.logger.debug("digital response parse failed", error=str(e))
            raise SourceError(FailureReason.PARSE_ERROR, detail=parse_detail(e)) from e

        data = resp.data.ppvContent
        if data is None or not data.title:
            return None

        runtime = int(data.duration / 60) if data.duration else None

        extrafanart = _digital_extrafanart(data.sampleImages)

        sample_movie = data.sample2DMovie
        trailer_urls = [sample_movie.highestMovieUrl] if sample_movie and sample_movie.highestMovieUrl else []

        # 素人条目只有 mediumUrl (jp.jpg), 没有 largeUrl; 这一张同时作封面与海报.
        package_image = data.packageImage
        thumb_url = (package_image.largeUrl or package_image.mediumUrl) if package_image else None
        thumb_urls = [thumb_url] if thumb_url else []
        poster_urls = [package_image.mediumUrl] if package_image and package_image.mediumUrl else []

        number = self._cid_to_number(cid, retail=False)

        return MediaMetadata(
            number=number,
            title=data.title or None,
            actors=film_actors(a.name for a in data.actresses if a.name),
            studio=data.maker.name if data.maker else None,
            publisher=data.label.name if data.label else None,
            release=_dmm_release_date(data.deliveryStartDate),
            runtime=runtime,
            tags=[g.name for g in data.genres if g.name],
            series=data.series.name if data.series else None,
            plot=data.description or None,
            thumb_urls=thumb_urls,
            poster_urls=poster_urls,
            trailer_urls=trailer_urls,
            score=resp.data.reviewSummary.average if resp.data.reviewSummary else None,
            score_max=_SCORE_MAX,
            directors=[d.name for d in data.directors if d.name],
            extrafanart=extrafanart,
            source_url=url,
            external_id=url,
        )

    # following-sibling::dd[1] 只取紧邻的 dd, 避免跨字段匹配.
    _DD_SPAN = "following-sibling::dd[1]//span[@class='content-detail__text']/text()"
    _DD_TEXT = "following-sibling::dd[1]/text()"
    # monthly 同时渲染 #multi-column / #single-column 两套相同信息; 全页 //dt 会翻倍.
    # extract_* 按选择器顺序取首个有结果者, 先 multi 再 single, 最后回退旧 table.
    _DETAIL_MULTI = "//*[@id='multi-column']"
    _DETAIL_SINGLE = "//*[@id='single-column']"

    async def _scrape_mono(self, url: str, cookies: dict[str, str]) -> MediaMetadata | None:
        text = await self.client.get_html(url, cookies=cookies)
        html = Selector(text=text)

        cid_match = re.search(r"(?:cid|id)=([^/&?]+)", url)
        number_raw = cid_match.group(1) if cid_match else ""
        # 只有 mono 柜台给通販 cid; 月額 / プレミアム 的 cid 与配信同形.
        number = self._cid_to_number(number_raw, retail=_parse_category(url) is Category.MONO)

        _dd_span = self._DD_SPAN
        _dd_text = self._DD_TEXT
        _multi = self._DETAIL_MULTI
        _single = self._DETAIL_SINGLE

        # 标题; 无 h1 时回退 JSON-LD.
        title = extract_text(html, "//h1/text()", '//h1[@id="title"]/text()', '//h1[@class="item fn bold"]/text()')
        if not title:
            json_ld_text = extract_text(html, '//script[@type="application/ld+json"]/text()')
            if json_ld_text:
                try:
                    ld = json.loads(json_ld_text)
                    title = ld.get("name", "")
                except KeyError, TypeError, ValueError:
                    pass

        release_raw = extract_text(
            html,
            f"{_multi}//dt[contains(text(),'配信開始日')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'配信開始日')]/{_dd_span}",
            f"{_multi}//dt[contains(text(),'発売日')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'発売日')]/{_dd_span}",
            "//td[contains(text(),'発売日')]/following-sibling::td/text()",
            "//th[contains(text(),'発売日')]/following-sibling::td/text()",
            "//td[contains(text(),'配信開始日')]/following-sibling::td/text()",
        )
        release = self._parse_release(release_raw)

        runtime = self._parse_runtime(
            extract_text(
                html,
                f"{_multi}//dt[contains(text(),'収録時間')]/{_dd_text}",
                f"{_single}//dt[contains(text(),'収録時間')]/{_dd_text}",
                "//td[contains(text(),'収録時間')]/following-sibling::td/text()",
                "//th[contains(text(),'収録時間')]/following-sibling::td/text()",
            )
        )

        studio = extract_text(
            html,
            f"{_multi}//dt[contains(text(),'メーカー')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'メーカー')]/{_dd_span}",
            "//td[contains(text(),'メーカー')]/following-sibling::td/a/text()",
        )
        publisher = extract_text(
            html,
            f"{_multi}//dt[contains(text(),'レーベル')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'レーベル')]/{_dd_span}",
            "//td[contains(text(),'レーベル')]/following-sibling::td/a/text()",
        )
        series = extract_text(
            html,
            f"{_multi}//dt[contains(text(),'シリーズ')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'シリーズ')]/{_dd_span}",
            "//td[contains(text(),'シリーズ')]/following-sibling::td/a/text()",
            "//th[contains(text(),'シリーズ')]/following-sibling::td/a/text()",
        )
        directors = extract_all_texts(
            html,
            f"{_multi}//dt[contains(text(),'監督')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'監督')]/{_dd_span}",
            "//td[contains(text(),'監督')]/following-sibling::td/a/text()",
            "//th[contains(text(),'監督')]/following-sibling::td/a/text()",
        )
        actors = extract_all_texts(
            html,
            f"{_multi}//dt[contains(text(),'出演者')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'出演者')]/{_dd_span}",
            "//span[@id='performer']/a/text()",
            "//td[@id='fn-visibleActor']/div/a/text()",
            "//td[contains(text(),'出演者')]/following-sibling::td/a/text()",
        )
        tags = extract_all_texts(
            html,
            f"{_multi}//dt[contains(text(),'ジャンル')]/{_dd_span}",
            f"{_single}//dt[contains(text(),'ジャンル')]/{_dd_span}",
            "//td[contains(text(),'ジャンル')]/following-sibling::td/a/text()",
        )

        # 封面: 优先 JSON-LD image, 再回退 og:image; 两者都只给标准 CDN 地址.
        cover_url = ""
        json_ld_text = extract_text(html, '//script[@type="application/ld+json"]/text()')
        if json_ld_text:
            try:
                ld = json.loads(json_ld_text)
                img = ld.get("image", "")
                cover_url = img if isinstance(img, str) else (img[0] if isinstance(img, list) and img else "")
            except KeyError, TypeError, ValueError:
                pass
        if not cover_url:
            cover_url = extract_text(html, '//meta[@property="og:image"]/@content') or ""
        cover_url = cover_url.replace("ps.jpg", "pl.jpg")

        # 页面只引用标准 CDN, 高清副本由 dmm_cdn 推导; 竖版海报取 ps 形态.
        thumb_urls = image_candidates(cover_url) if cover_url else []
        poster_urls = poster_candidates(cover_url)

        extrafanart = _extrafanart_urls(html)

        plot = "\n".join(extract_all_texts(html, CSSSelector(".wrapper-detailContents~div>p.mg-b20::text")))

        score_text = extract_text(
            html,
            "//p[contains(@class,'d-review__average')]/strong/text()",
            '//script[@type="application/ld+json"]/text()',
        )
        score = self._parse_score(score_text)
        if score is None and json_ld_text:
            try:
                ld = json.loads(json_ld_text)
                rating = ld.get("aggregateRating", {})
                if rating.get("ratingValue") is not None:
                    score = float(rating["ratingValue"])
            except KeyError, TypeError, ValueError:
                pass

        return MediaMetadata(
            number=number,
            title=title or None,
            actors=film_actors(actors),
            studio=studio or None,
            publisher=publisher or None,
            release=release,
            runtime=runtime,
            tags=tags,
            series=series or None,
            plot=plot or None,
            thumb_urls=thumb_urls,
            poster_urls=poster_urls,
            score=score,
            score_max=_SCORE_MAX,
            directors=directors,
            extrafanart=extrafanart,
            source_url=url,
            external_id=url,
        )

    async def _scrape_rental(self, url: str, cookies: dict[str, str]) -> MediaMetadata | None:
        text = await self.client.get_html(url, cookies=cookies)
        html = Selector(text=text)

        cid_match = re.search(r"(?:cid|id)=([^/&?]+)", url)
        number_raw = cid_match.group(1) if cid_match else ""
        number = self._cid_to_number(number_raw, retail=True)

        title = extract_text(html, '//h1[@id="title"]/text()', '//h1[@class="item fn bold"]/text()')
        runtime = self._parse_runtime(
            extract_text(
                html,
                "//td[contains(text(),'収録時間')]/following-sibling::td/text()",
                "//th[contains(text(),'収録時間')]/following-sibling::td/text()",
            )
        )
        studio = extract_text(html, "//td[contains(text(),'メーカー')]/following-sibling::td/a/text()")
        publisher = extract_text(html, "//td[contains(text(),'レーベル')]/following-sibling::td/a/text()")
        series = extract_text(html, "//td[contains(text(),'シリーズ')]/following-sibling::td/a/text()")
        directors = extract_all_texts(html, "//td[contains(text(),'監督')]/following-sibling::td/a/text()")
        actors = extract_all_texts(
            html, "//span[@id='performer']/a/text()", "//td[contains(text(),'出演者')]/following-sibling::td/a/text()"
        )
        tags = extract_all_texts(html, "//td[contains(text(),'ジャンル')]/following-sibling::td/a/text()")

        # 页面只引用标准 CDN, 高清副本由 dmm_cdn 推导; 竖版海报取 ps 形态.
        cover_url = extract_text(html, '//meta[@property="og:image"]/@content').replace("ps.jpg", "pl.jpg")
        thumb_urls = image_candidates(cover_url) if cover_url else []
        poster_urls = poster_candidates(cover_url)

        extrafanart = _extrafanart_urls(html)
        plot = extract_text(html, CSSSelector(".clear p::text"))
        score_text = extract_text(html, "//p[contains(@class,'d-review__average')]/strong/text()")
        score = self._parse_score(score_text)

        return MediaMetadata(
            number=number,
            title=title or None,
            actors=film_actors(actors),
            studio=studio or None,
            publisher=publisher or None,
            release=None,  # rental 页无有效发售日.
            runtime=runtime,
            tags=tags,
            series=series or None,
            plot=plot or None,
            thumb_urls=thumb_urls,
            poster_urls=poster_urls,
            score=score,
            score_max=_SCORE_MAX,
            directors=directors,
            extrafanart=extrafanart,
            source_url=url,
            external_id=url,
        )

    async def _scrape_fanza_tv(self, url: str) -> MediaMetadata | None:
        cid_match = re.search(r"content=([^&/]+)", url)
        if not cid_match:
            return None
        cid = cid_match.group(1)

        response = await self.client.post_json("https://api.tv.dmm.co.jp/graphql", json=fanza_tv_payload(cid))

        try:
            resp = FanzaTvResponse.model_validate(response)
        except ValidationError as e:
            self.logger.debug("fanza tv response parse failed", error=str(e))
            raise SourceError(FailureReason.PARSE_ERROR, detail=parse_detail(e)) from e

        plus = resp.data.fanzaTvPlus
        if plus is None:
            return None

        data = plus.content
        if data is None or not data.title:
            return None

        sample_movie = data.sampleMovie
        trailer_url = self._derive_fanza_trailer(sample_movie.url) if sample_movie else None

        play_info = data.playInfo
        runtime = int(play_info.duration / 60) if play_info and play_info.duration else None

        extrafanart = [sp.imageLarge for sp in data.samplePictures if sp.imageLarge]

        return MediaMetadata(
            number=cid,
            title=data.title,
            actors=film_actors(a.name for a in data.actresses if a.name),
            studio=data.maker.name if data.maker else None,
            publisher=data.label.name if data.label else None,
            release=_dmm_release_date(data.startDeliveryAt),
            runtime=runtime,
            tags=[g.name for g in data.genres if g.name],
            series=data.series.name if data.series else None,
            plot=data.description or None,
            poster_urls=[data.packageImage] if data.packageImage else [],
            thumb_urls=[data.packageLargeImage] if data.packageLargeImage else [],
            trailer_urls=[trailer_url] if trailer_url else [],
            score=data.reviewSummary.averagePoint if data.reviewSummary else None,
            score_max=_SCORE_MAX,
            directors=[d.name for d in data.directors if d.name],
            extrafanart=extrafanart,
            source_url=url,
            external_id=url,
        )

    async def _scrape_dmm_tv(self, url: str) -> MediaMetadata | None:
        season_match = re.search(r"seasonId=(\d+)", url)
        if not season_match:
            return None
        season_id = season_match.group(1)

        response = await self.client.post_json("https://api.tv.dmm.com/graphql", json=dmm_tv_payload(season_id))

        try:
            resp = DmmTvResponse.model_validate(response)
        except ValidationError as e:
            self.logger.debug("dmm tv response parse failed", error=str(e))
            raise SourceError(FailureReason.PARSE_ERROR, detail=parse_detail(e)) from e

        data = resp.data.video
        if data is None or not data.titleName:
            return None

        directors = [s.staffName for s in data.staffs if s.roleName == "監督"]
        studio_candidates = [
            s.staffName for s in data.staffs if s.roleName in ("制作プロダクション", "制作", "制作著作")
        ]
        studio = studio_candidates[0] if studio_candidates else None

        return MediaMetadata(
            number="",  # DMM TV 不暴露与其它分类相同的 cid.
            title=data.titleName,
            actors=film_actors((c.actorName for c in data.casts if c.actorName), gender=ActorGender.UNKNOWN),
            studio=studio,
            publisher=studio,
            release=_dmm_release_date(data.startPublicAt),
            runtime=None,
            tags=[g.name for g in data.genres if g.name],
            plot=data.description or None,
            poster_urls=[data.keyVisualImage] if data.keyVisualImage else [],
            thumb_urls=[data.packageImage] if data.packageImage else [],
            score=data.reviewSummary.averagePoint if data.reviewSummary else None,
            score_max=_SCORE_MAX,
            directors=directors,
            source_url=url,
            external_id=url,
        )

    @staticmethod
    def _strip_store_prefix(cid: str) -> str:
        """去掉通販 / レンタル cid 在番号前多出的厂商代码与限定版标记 (118abf295 / d2gvh891).

        去掉后不是字母开头时保持原样: 数字开头的番号只出现在配信柜台 (13dsvr01968), 不走这里.
        """
        cleaned = re.sub(r"^(?:d\d+|\d+)", "", cid)
        return cleaned if cleaned[:1].isalpha() else cid

    @staticmethod
    def _cid_to_number(cid: str, *, retail: bool) -> str:
        """cid → 番号; 无法判定时返回 cid 大写.

        ``retail`` 为通販 / レンタル cid: 番号前带厂商代码 (118abf295) 或限定版标记 (d2gvh891),
        番号按原位数保留 (1sods098 → SODS-098). 配信与月額柜台的 cid 无前缀, 编号是 5 位补零,
        去掉补零 (ssis00497 → SSIS-497); 数字开头的番号也只在这里出现 (13dsvr01968 → 13DSVR-1968).
        """
        cleaned = DmmCrawler._strip_store_prefix(cid) if retail else cid
        # 去掉 n_709 / h_068 一类前缀与 so/sp 等后缀, 再拆出 PREFIX-数字.
        cleaned = re.sub(r"^[a-z]_\d+", "", cleaned)
        cleaned = re.sub(r"(so|sp|tk|hd|hhb|hib)$", "", cleaned)

        match = re.match(r"(\d*[a-z]+)(0*)(\d+)", cleaned)
        if not match:
            return cid.upper()
        prefix, zeros, digits = match.groups()
        return f"{prefix.upper()}-{zeros + digits if retail else digits}"

    @staticmethod
    def _parse_runtime(text: str) -> int | None:
        if not text:
            return None
        match = re.search(r"(\d+)", text)
        return int(match.group(1)) if match else None

    @staticmethod
    def _parse_release(text: str) -> str | None:
        if not text:
            return None
        text = text.replace("/", "-")
        match = re.search(r"(\d{4}-\d{1,2}-\d{1,2})", text)
        return match.group(1) if match else None

    @staticmethod
    def _parse_score(text: str) -> float | None:
        if not text:
            return None
        text = text.replace("点", "")
        try:
            return float(text)
        except ValueError:
            return None

    @staticmethod
    def _derive_fanza_trailer(hls_url: str) -> str | None:
        # HLS playlist → litevideo 直链 MP4: 换路径并把 playlist.m3u8 换成 {cid}_sm_w.mp4.
        if not hls_url:
            return None
        mp4_url = hls_url.replace("hlsvideo", "litevideo")
        cid_match = re.search(r"/([^/]+)/playlist\.m3u8", mp4_url)
        if not cid_match:
            return None
        cid = cid_match.group(1)
        return mp4_url.replace("playlist.m3u8", f"{cid}_sm_w.mp4")
