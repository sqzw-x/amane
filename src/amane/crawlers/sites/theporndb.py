"""TPDB REST API. 端点与类型一一对应, 检索参数相同, 应答同构.

`parse` 由服务端按文件名分词, 因此检索词用番号即可; 详情字段在检索应答里已经齐备,
不必再按 id 取一次. `parse` 不查 `external_id` (纯数字番号即场景的 `external_id`),
未命中时按它重查相应端点. 指纹走 `/scenes/hash/{hash}`, 只覆盖 scene 池
(Movie / JAV 的 hash 端点回 404).
"""

import re
import unicodedata
from typing import override
from urllib.parse import urlencode

from pydantic import ValidationError

from ...enums import ActorGender, SiteName
from ...net.connectivity import ConnectivityOutcome, SkipReason
from ...net.errors import FailureReason, RequestError, parse_detail
from ...parsing.file_info import ContentType
from ...plugins.models import SourceTrait
from ..base import Crawler, CrawlerProfile
from ..models import FetchOptions, FilmActor, MediaMetadata, SearchQuery
from ..parsing import fold_number, fold_studio, is_same_number, parse_western_number
from .kin8 import movie_id as kin8_movie_id
from .theporndb_api import SceneRecord, _Link, _Media, _Performer, parse_records

_PERFORMER_GENDER: dict[str, ActorGender] = {
    "female": ActorGender.FEMALE,
    "male": ActorGender.MALE,
}

# kin8 条目的 external_id 是站内 4 位 id, 补零规则只在 sites/kin8.py::movie_id 维护;
# 他厂会用同一数字当番号, 因此该形态的命中必须同时限定片商.
_KIN8_STUDIO = fold_studio("Kin8tengoku")

#: 条目所在池 → 检索端点. 同一条目只存在于一个池, 因此按类型只发判定得了的端点.
#: censored / uncensored 的归属有真实样本; amateur / hentai / chinese / fc2 无样本, 归属待验.
_ENDPOINTS: dict[ContentType, tuple[str, ...]] = {
    ContentType.CENSORED: ("jav",),
    ContentType.AMATEUR: ("jav",),
    ContentType.HENTAI: ("jav",),
    ContentType.UNCENSORED: ("scenes",),
    ContentType.CHINESE: ("scenes",),
    ContentType.FC2: ("scenes",),
    # 同一日期号在两池各有一条同厂同日条目 (DP Diva 就是这种), 只查一池会命中错的那条.
    ContentType.WESTERN: ("movies", "scenes"),
}

#: 详情页地址的站点根; 路径段与检索端点同名.
_PAGE_BASE = "https://theporndb.net"


class ThePornDBCrawler(Crawler):
    """REST 检索后直接投影. 缺 token 时不发请求."""

    @classmethod
    def profile(cls) -> CrawlerProfile:
        return CrawlerProfile(
            name=SiteName.THEPORNDB,
            base_url="https://api.theporndb.net",
            traits=frozenset({SourceTrait.USES_FILE_HASH}),
        )

    @override
    async def check_connectivity(self) -> ConnectivityOutcome:
        """REST 根路径回 403, 不作入口; 真发一次 `/auth/user`, 它同时验证凭据与连通性."""
        token = self._token()
        if not token:
            return ConnectivityOutcome.skipped(SkipReason.MISSING_CREDENTIAL, "api_token")
        return await self.client.check(f"{self.base_url}/auth/user", headers=self._headers(token))

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """指纹优先于番号检索; 命中判据一律经 `pick_record`."""
        token = self._token()
        if not token:
            return None
        headers = self._headers(token)

        if query.file_hash:
            record = await self._fingerprint(query.file_hash, headers)
            if record is not None:
                return self._to_metadata(record, query.number)

        # 两池的候选先合并再判定: 同厂同日两边各有一条 (DP Diva 就是这种), 逐池短路会认领先查到的那条.
        # `parse` 不查 external_id, 未命中时按它重查同样端点 (纯数字番号即场景的 external_id).
        endpoints = _ENDPOINTS.get(query.content_type) if query.content_type else None
        for field in ("parse", "external_id"):
            records: list[SceneRecord] = []
            for endpoint in endpoints or ("scenes",):
                records.extend(await self._search_records(endpoint, query.number, headers, field=field))
            hit = pick_record(records, query.number, query.file_path)
            if hit is not None:
                return self._to_metadata(hit, query.number)
        return None

    async def _search(self, query: SearchQuery, options: FetchOptions | None = None) -> str | None:
        raise NotImplementedError("ThePornDBCrawler overrides fetch()")

    async def _scrape(self, url: str, options: FetchOptions | None = None) -> MediaMetadata | None:
        raise NotImplementedError("ThePornDBCrawler overrides fetch()")

    def _token(self) -> str | None:
        token = self.config.api_token if self.config else None
        return token or None

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _search_records(
        self, endpoint: str, number: str, headers: dict[str, str], *, field: str = "parse"
    ) -> list[SceneRecord]:
        """`field` 指定检索参数 (parse / external_id); 结构不符按未命中处理, 但把丢弃原因记下来."""
        query = urlencode({field: number, "per_page": _PER_PAGE})
        payload = await self.client.get_json(f"{self.base_url}/{endpoint}?{query}", headers=headers)
        outcome = parse_records(payload)
        if outcome.unreadable:
            # 整表 schema 变更与「池里真没这条」同形, 不记日志就只能靠猜.
            self.logger.warning(
                "search response unreadable",
                endpoint=endpoint,
                number=number,
                field=field,
                detail=outcome.unreadable,
            )
        elif outcome.dropped:
            self.logger.warning(
                "search response items dropped",
                endpoint=endpoint,
                number=number,
                field=field,
                dropped=len(outcome.dropped),
                detail=", ".join(dict.fromkeys(outcome.dropped)),
            )
        return outcome.records

    async def _fingerprint(self, file_hash: str, headers: dict[str, str]) -> SceneRecord | None:
        """指纹只覆盖 scene 池; Movie 与 JAV 条目的 hash 端点回 404, 此时继续按番号检索.

        404 表示「这条指纹在 scene 池里没有」, 不是来源失败: 抛出去会让整次刮削中止, 而合集与 JAV
        恰好都落在这条路径上. 其余失败照旧冒泡.
        """
        try:
            payload = await self.client.get_json(f"{self.base_url}/scenes/hash/{file_hash}", headers=headers)
        except RequestError as exc:
            if exc.reason is FailureReason.NOT_FOUND:
                return None
            raise
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return None
        try:
            return SceneRecord.model_validate(data)
        except ValidationError as exc:
            self.logger.warning("hash response does not match the read model", detail=parse_detail(exc))
            return None

    @staticmethod
    def _to_metadata(record: SceneRecord, number: str) -> MediaMetadata:
        """条目 → 元数据. `number` 用检索时的番号, 站内键另放 `external_id`, 两者不得分叉."""
        actors = [FilmActor(name=perf.name, gender=_gender_of(perf)) for perf in record.performers if perf.name]
        return MediaMetadata(
            number=number,
            title=record.title or None,
            actors=actors,
            studio=record.site.name if record.site else None,
            release=record.date or None,
            runtime=_runtime_minutes(record.duration),
            tags=[tag.name for tag in record.tags if tag.name],
            directors=[d.name for d in record.directors if d.name],
            plot=record.description or None,
            poster_urls=_poster_urls(record),
            thumb_urls=_thumb_urls(record),
            score=record.rating or None,
            score_max=_SCORE_MAX,
            external_id=record.id or None,
            source_url=_source_url(record),
            homepage_urls=_homepage_urls(record.urls),
        )


def _homepage_urls(urls: list[_Link]) -> list[str]:
    """厂商官网链接; 部分条目没有, 交给下游的通用官网源决定是否可用."""
    return [link.url for link in urls if link.url]


def pick_record(records: list[SceneRecord], number: str, file_path: str | None) -> SceneRecord | None:
    """检索结果 → 命中的条目; 确认不了返回 None, 不回退首条.

    `external_id` 与入参按同一番号判定 (欧美日期号的两种年份写法等价); 命中多条时用文件名做
    标题包含性校验, 仍不唯一即未命中. 欧美条目的 `external_id` 是站内自己的键, 与文件名番号
    不同构, 因此这类按片商 + 发布日期确认, 只认唯一命中; 同厂同日出现多条时用文件名做
    包含性校验挑出唯一一条, 仍不唯一即视为未命中.
    """
    matches = [record for record in records if record.external_id and is_same_number(record.external_id, number)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return narrow_by_title(matches, file_path)

    kin8_id = kin8_movie_id(number)
    if kin8_id is not None:
        for record in records:
            if _is_kin8_record(record, kin8_id):
                return record

    candidates = match_candidates(records, number)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        return narrow_by_title(candidates, file_path)
    return None


def match_candidates(records: list[SceneRecord], number: str) -> list[SceneRecord]:
    """按片商与发布日期筛出的同日同厂候选; 入参不是欧美日期号时为空."""
    western = parse_western_number(number)
    if western is None:
        return []
    return [
        record
        for record in records
        if record.date == western.date and fold_studio(record.site.name if record.site else "") == western.studio
    ]


def narrow_by_title(candidates: list[SceneRecord], file_path: str | None) -> SceneRecord | None:
    """用文件名消歧: 候选标题的每个词元都出现在路径里才算对上, 只取唯一一条.

    标题不从文件名提取 — 欧美标题没有可用的统一形态 — 这里只做包含性校验: 候选标题的每个词元
    都必须在路径里出现, 因此纯日期号的文件名对不上任何标题, 不会被凭空认领.
    """
    if not file_path:
        return None
    haystack = _tokens(file_path)
    verified = [c for c in candidates if _tokens(c.title) and all(t in haystack for t in _tokens(c.title))]
    return verified[0] if len(verified) == 1 else None


def _is_kin8_record(record: SceneRecord, kin8_id: str) -> bool:
    """kin8 条目的 external_id 是站内 4 位 id; 他厂会用同一个数字当番号, 因此必须同时限定片商."""
    return (
        fold_number(record.external_id) == kin8_id
        and fold_studio(record.site.name if record.site else "") == _KIN8_STUDIO
    )


def _gender_of(perf: _Performer) -> ActorGender:
    """站点把性别写在 `extra.gender`, 首字母大写; 缺省与未知取值一律 unknown."""
    raw = perf.extra.gender if perf.extra is not None else ""
    return _PERFORMER_GENDER.get(raw.casefold(), ActorGender.UNKNOWN)


def _runtime_minutes(duration: int | None) -> int | None:
    """秒 → 分钟; 缺省与 0 视为没有时长. 非法形态由 `ResponseModel` 在读数时挡掉."""
    if duration is None or duration <= 0:
        return None
    return duration // 60


def _poster_urls(record: SceneRecord) -> list[str]:
    """竖版海报优先, 退回横版封面.

    movie 池的 `posters` / `poster` 与 `background` 指向同一张横版图, 竖版封面只在 `image` (外站渲染图).
    按 full 档逐项比对而不是整组相等: 键集合差一档时整组比较会漏判, 横版背景就又被当成海报.
    """
    # 按档位 URL 集合判同源: 只比 full 档时, posters.full 为空走回退会取到 background 的另一档, 仍被当成海报.
    background_urls = _media_urls(record.background)
    is_alias = bool(background_urls) and (record.posters is None or _media_url(record.posters) in background_urls)
    posters = None if is_alias else record.posters
    poster = "" if is_alias and record.poster in background_urls else record.poster
    for candidate in (_media_url(posters), poster, record.image):
        if candidate:
            return [candidate]
    return []


def _thumb_urls(record: SceneRecord) -> list[str]:
    """横版背景图的最小尺寸; 缺这一档就不给, 别的档是同一张图的不同裁切, 不能顶替."""
    background = record.background
    url = background.small if background is not None else ""
    return [url] if url else []


def _media_urls(media: _Media | None) -> set[str]:
    """多尺寸媒体的全部非空档位, 供同源判定按值比对."""
    if media is None:
        return set()
    return {url for url in (media.full, media.large, media.medium, media.small) if url}


def _media_url(media: _Media | None) -> str:
    """海报取最大档, 缺档时逐级回退; 都没有则为空串."""
    if media is None:
        return ""
    return next((url for url in (media.full, media.large, media.medium, media.small) if url), "")


def _source_url(record: SceneRecord) -> str | None:
    """浏览器可读的详情页; 路径段取自条目所在的池, 键优先用 slug."""
    key = record.slug or record.id
    if not key:
        return None
    segment = _PAGE_SEGMENT.get(record.type.casefold(), "scenes")
    return f"{_PAGE_BASE}/{segment}/{key}"


def _tokens(text: str) -> set[str]:
    """比对用的词元: 折叠大小写与重音, 丢弃单字符噪声.

    纯数字词元要保留: 欧美合集大量带番次, 丢掉 2 与 3 会让续集互相认领.
    撇号先剔除再切分: 标题常写 `BFF's`, 文件名常写 `BFFs`, 两者必须同形.
    """
    folded = unicodedata.normalize("NFKD", text).casefold()
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return {
        token
        for token in re.split(r"[^a-z0-9]+", stripped.replace("'", "").replace("\u2019", ""))
        if token.isdigit() or len(token) > 1
    }


_PAGE_SEGMENT: dict[str, str] = {"movie": "movies", "scene": "scenes", "jav": "jav"}

#: REST 搜索端点的 per_page 上限是 25, 只取第 1 页. `parse` 是服务端模糊分词 (`Blacked.26.03.29` 会带回
#: 16 条无关结果), 命中超过 25 条时后面的页拿不到; 现有样本的 `meta.total` 均小于 25, 越界行为未验证.
_PER_PAGE = 25

#: 评分满分. 接口不声明量表, 规格里的示例值也互相矛盾; 实采非零值 (3 / 4 / 4.5 / 5) 与站点详情页对上后确认为 5 分制.
_SCORE_MAX = 5.0
