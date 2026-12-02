import contextlib
import importlib
import os
import tempfile
import tomllib
import types
from copy import copy
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin
from urllib.parse import urlsplit

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

from ..crawlers.actor.sites.wikipedia import WIKI_LANGUAGES
from ..crawlers.site_roles import (
    ACTOR_IMAGE_SITES,
    ACTOR_PROFILE_SITES,
    FILM_METADATA_SITES,
    assert_sites_allowed,
    site_list_schema,
    site_list_value_schema,
)
from ..crawlers.sites.official import Manufacturer
from ..enums import (
    ApiType,
    BrowserBackendName,
    BrowserMode,
    DownloadableResource,
    Language,
    MetadataField,
    SiteName,
    WatermarkCorner,
    WatermarkKind,
)
from ..net.bsk import resolve_bsk_path
from ..parsing import ContentType
from ..plugins.models import PluginConfig
from ..presets import Preset, PresetRef, resolve_tree
from ..sr import SrPreset
from ..utils.model import kv

SAFE_DIRS_ALLOW_ALL: Literal["ALLOW_ALL"] = "ALLOW_ALL"

LANG_METADATA_FIELD_SET: frozenset[MetadataField] = frozenset(
    {
        MetadataField.TITLE,
        MetadataField.PLOT,
        MetadataField.ACTORS,
        MetadataField.DIRECTORS,
        MetadataField.TAGS,
        MetadataField.SERIES,
        MetadataField.PUBLISHER,
        MetadataField.STUDIO,
    }
)

# json_schema_extra 需要 JsonValue 兼容类型, 使用 list[Any] 避免 pyright invariance 问题
_SITES_WITH_API_TOKEN: list[Any] = [SiteName.THEPORNDB]
# 当前只有维基消费该字段, 因此只在该站点卡片展示; 其它来源要使用时去掉此项即可.
_SITES_WITH_LANGUAGES: list[Any] = [SiteName.WIKIPEDIA]


def _languages_schema(schema: dict[str, Any]) -> None:
    """items 是站点间共用的一份取值集合, 收窄到维基支持的词条语言; 展示由 x-visible-keys 逐站点控制."""
    schema["items"] = {"type": "string", "enum": list(WIKI_LANGUAGES)}
    schema["x-ordered"] = True
    schema["x-visible-keys"] = _SITES_WITH_LANGUAGES


#: 各内容类型默认有序路由 (资格真值 + 该类型默认字段优先级).
_DEFAULT_CONTENT_ROUTES: dict[ContentType, list[SiteName]] = {
    ContentType.CENSORED: [
        SiteName.DMM,
        SiteName.JAVDB,
        SiteName.JAVBUS,
        SiteName.OFFICIAL,
    ],
    ContentType.UNCENSORED: [
        SiteName.JAVDB,
        SiteName.JAVBUS,
        SiteName.AVSOX,
        SiteName.FREEJAVBT,
        SiteName.ONEPONDO,
        SiteName.CARIBBEANCOM,
        SiteName.TENMUSUME,
        SiteName.PACOPACOMAMA,
        SiteName.MURAMURA,
        SiteName.H4610,
        SiteName.C0930,
        SiteName.H0930,
        SiteName.HEYZO,
    ],
    ContentType.FC2: [
        SiteName.JAVDB,
        SiteName.FC2PPVDB,
        SiteName.FC2,
        SiteName.FREEJAVBT,
        SiteName.AIRAV,
    ],
    ContentType.CHINESE: [
        SiteName.IQQTV,
        SiteName.JAVDB,
        SiteName.AIRAV,
        SiteName.FREEJAVBT,
    ],
    ContentType.AMATEUR: [
        SiteName.MGSTAGE,
        SiteName.DMM,
        SiteName.JAVDB,
        SiteName.JAVBUS,
    ],
    ContentType.WESTERN: [
        SiteName.THEPORNDB,
        SiteName.JAVDB,
        SiteName.FREEJAVBT,
    ],
    ContentType.HENTAI: [
        SiteName.GETCHU,
        SiteName.DMM,
        SiteName.JAVDB,
    ],
}


class R18Config(BaseModel):
    """放 Hot: 修改 dsn 经 AppRuntime.apply_rebuild() 重建只读引擎. 未配置 dsn 时整个数据源禁用.
    定时导入不在此节, 须经 Schedule API 创建 r18_import.
    """

    dsn: str | None = None
    """超级用户连接串, 须具备 CREATEDB/CREATEROLE. 为空 = 禁用 r18 (爬虫返回 None, 导入任务报错跳过)."""

    db_name: str = "r18dev"
    """导入先灌临时库, 校验通过后原子换名为此名."""

    read_user: str = "r18dev_readonly"
    """运行时查询使用的只读角色; 导入器自动创建并授权."""

    read_password: str = "r18dev_readonly"
    """仅本机连接, 仍不应留默认值用于公网暴露的 PG."""

    read_timeout: int = Field(default=30, ge=1, le=600)
    """只读角色 statement_timeout (秒)."""

    download_url: str | None = None
    """dump 归档下载地址. 为空 = 不自动导入."""

    psql_path: str = "psql"
    """导入 dump 经由子进程 ``psql -f``; 容器须带 postgresql-client."""

    @property
    def enabled(self) -> bool:
        return bool(self.dsn)

    def admin_url(self, database: str | None = None, *, async_mode: bool = True) -> str:
        """复用 dsn 的 host/port/凭据, 只替换目标库. ``database=None`` 时连 dsn 自带库或 postgres."""
        if not self.dsn:
            raise ValueError("r18.dsn 未配置")
        url = make_url(self.dsn)
        if not async_mode:
            url = url.set(drivername="postgresql")
        elif "+" not in url.drivername:
            url = url.set(drivername="postgresql+asyncpg")
        if database is not None:
            url = url.set(database=database)
        elif not url.database:
            url = url.set(database="postgres")
        return url.render_as_string(hide_password=False)

    def read_url(self, *, async_mode: bool = True) -> str:
        """指向已导入的 db_name; 运行时查询使用."""
        if not self.dsn:
            raise ValueError("r18.dsn 未配置")
        drivername = "postgresql+asyncpg" if async_mode else "postgresql"
        return (
            make_url(self.dsn)
            .set(
                drivername=drivername,
                username=self.read_user,
                password=self.read_password,
                database=self.db_name,
            )
            .render_as_string(hide_password=False)
        )


class ColdSettings(BaseSettings):
    """仅从环境变量加载; 运行时不可更改, 须重启才生效."""

    model_config = SettingsConfigDict(env_prefix="AMANE_", env_file=(".env.dev", ".env"), env_file_encoding="utf-8")

    data_dir: Path = Path("./data")

    log_dir: Path = Path("./logs")

    safe_dirs: list[Path] | Literal["ALLOW_ALL"] | None = None
    """逗号分隔路径. 整值 ``ALLOW_ALL`` 关闭边界; 未设置时从 library 路径推导."""

    test_log: bool = False
    """AMANE_TEST_LOG=1 时启用随机日志发射器."""

    token: str | None = None
    """``off`` 显式关闭; 为空时自动生成并持久化到 data_dir/token."""

    image_token: str | None = None
    """``off`` 显式关闭; 为空时自动生成并持久化到 data_dir/image_token. 只用于资源端点."""

    trusted_origins: Annotated[list[str], NoDecode] = []
    """cookie 写请求缺少 Sec-Fetch-Site 时信任的来源 (AMANE_TRUSTED_ORIGINS, 逗号分隔).
    为空时信任开发默认 (:5173); 非空则替换开发默认."""

    cors_origins: Annotated[list[str], NoDecode] = []
    """token 关闭时允许的跨源来源 (AMANE_CORS_ORIGINS, 逗号分隔). 为空则不放开 CORS, 只服务同源页面."""

    supervised: bool = False
    """为真时挂载重启端点 (AMANE_SUPERVISED=1)."""

    update_url: str | None = None
    """覆盖 GitHub /releases/latest. 空 = 官方 API."""

    @field_validator("trusted_origins", "cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, v: object) -> list[str]:
        """逗号分隔的 ``scheme://host[:port]``; 规范化后保存, 非法值拒绝启动."""
        if v is None:
            return []
        parts = v.split(",") if isinstance(v, str) else v
        if not isinstance(parts, (list, tuple)):
            raise ValueError(f"来源列表格式无效: {v!r}")
        origins: list[str] = []
        for item in parts:
            if not isinstance(item, str) or not item.strip():
                continue
            parsed = urlsplit(item.strip())
            if (
                parsed.scheme.lower() not in {"http", "https"}
                or not parsed.netloc
                or parsed.path not in ("", "/")
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"来源须形如 scheme://host[:port]: {item!r}")
            origins.append(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        return origins

    @field_validator("update_url", mode="before")
    @classmethod
    def _empty_update_url(cls, v: object) -> object:
        if v == "":
            return None
        return v

    @field_validator("safe_dirs", mode="before")
    @classmethod
    def _parse_safe_dirs(cls, v: object) -> list[Path] | Literal["ALLOW_ALL"] | None:
        """逗号分隔路径; 整段 ``ALLOW_ALL`` 为关闭边界的哨兵 (大小写敏感, 不可混在路径列表里)."""
        if v is None:
            return None
        if isinstance(v, str):
            stripped = v.strip()
            if stripped == SAFE_DIRS_ALLOW_ALL:
                return SAFE_DIRS_ALLOW_ALL
            parts = [p.strip() for p in v.split(",") if p.strip()]
            return [Path(p) for p in parts] if parts else None
        if isinstance(v, (list, tuple)):
            paths: list[Path] = []
            for item in v:
                if isinstance(item, Path):
                    paths.append(item)
                elif isinstance(item, str):
                    paths.append(Path(item))
                else:
                    raise ValueError(f"Invalid AMANE_SAFE_DIRS item: {item!r}")
            return paths
        raise ValueError(f"Invalid AMANE_SAFE_DIRS value: {v!r}")

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.toml"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "amane.db"


_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})
"""curl 接受的代理协议; 地址必须带协议, 否则无法区分 http 与 socks."""


def _validate_proxy_url(value: str | None) -> str | None:
    """校验站点代理地址; 空白归一为未配置."""
    if value is None or not value.strip():
        return None
    parsed = urlsplit(value)
    if parsed.scheme not in _PROXY_SCHEMES or not parsed.hostname:
        raise ValueError(
            f"代理地址必须带协议, 形如 socks5://127.0.0.1:1080; 支持的协议: {', '.join(sorted(_PROXY_SCHEMES))}"
        )
    return value


class SiteConfig(BaseModel):
    base_url: str | None = None
    use_proxy: bool = True
    """``False`` 表示该站点的域名直连: 站点代理与全局代理都不使用."""
    proxy: str | None = None
    """该站点的专用代理; 留空使用 ``network.proxy``."""
    use_browser: BrowserMode = BrowserMode.AUTO
    """``auto`` 先直连, 首次命中 Cloudflare 挑战后该来源改用浏览器; 后端由 ``network.browser.backend`` 决定."""
    browser_backend: BrowserBackendName | None = Field(default=None, json_schema_extra={"x-hidden": True})
    """覆盖 ``network.browser.backend``; 仅在改用浏览器后生效, ``off`` 表示该来源禁用浏览器."""
    cookie: dict[str, str] = {}

    @field_validator("proxy")
    @classmethod
    def _validate_proxy(cls, v: str | None) -> str | None:
        return _validate_proxy_url(v)

    @field_validator("use_browser", mode="before")
    @classmethod
    def _migrate_use_browser_bool(cls, v: object) -> object:
        """旧布尔值: true → always, false → off."""
        if v is True:
            return BrowserMode.ALWAYS
        if v is False:
            return BrowserMode.OFF
        return v

    @field_validator("browser_backend")
    @classmethod
    def _override_engine_available(cls, v: BrowserBackendName | None) -> BrowserBackendName | None:
        return None if v is None else _require_browser_engine(v, strict=False)

    api_token: str | None = Field(default=None, json_schema_extra={"x-visible-keys": _SITES_WITH_API_TOKEN})
    official_routes: dict[str, Manufacturer] = Field(
        default_factory=dict, json_schema_extra={"x-visible-keys": [SiteName.OFFICIAL]}
    )
    """OfficialCrawler 的番号前缀→域名路由."""

    rate_limit: float | None = Field(default=2, ge=0.1, le=100)
    """req/s. 全局 network.rate_limits 有此站点域名时全局优先."""

    languages: list[str] = Field(
        default_factory=lambda: list(WIKI_LANGUAGES),
        json_schema_extra=_languages_schema,
        description="词条语言优先级, 依序取第一个有正文的词条",
    )
    """座位对全部来源通用 (名称不绑定维基), 当前取值集合来自维基支持的词条版本.

    只决定取哪一版维基词条正文, 不减少 Wikidata 的检索语言; 留空则回退默认优先级; 只有 WikipediaActorCrawler 读取.
    """

    @field_validator("languages")
    @classmethod
    def _supported_languages(cls, v: list[str], info: ValidationInfo) -> list[str]:
        languages = list(dict.fromkeys(v))
        if not languages:
            msg = f"{info.field_name} 至少要保留一种语言"
            raise ValueError(msg)
        unsupported = [lang for lang in languages if lang not in WIKI_LANGUAGES]
        if unsupported:
            msg = f"{info.field_name} 不支持 {', '.join(unsupported)}; 可选: {', '.join(WIKI_LANGUAGES)}"
            raise ValueError(msg)
        return languages


class ScrapingConfig(BaseModel):
    download_resources: list[DownloadableResource] = Field(
        default_factory=lambda: [r for r in DownloadableResource if r != DownloadableResource.trailer],
        description="刮削时自动下载到 Resource 目录的资源类型",
    )
    crop_poster: bool = True
    """仅有码与无码从封面自动裁切生成海报."""

    poster_ratio: float = Field(default=0.7, ge=0.3, le=1.0)
    """海报裁剪宽高比 (w/h). 从封面右侧裁剪生成海报. 默认 0.7 (贴近常见 379x538 / 高清海报)."""

    poster_crop_skip_ratio: float = Field(default=0.9, ge=0.5, le=1.0)
    """海报裁剪跳过阈值. 当 poster 候选高度已达 thumb 高度的此比例以上时, 视为候选够用, 不再从 thumb 裁剪
    (裁剪有错位风险, 非必要不做). 默认 0.9."""

    jpeg_quality: int = Field(default=95, ge=50, le=100, json_schema_extra={"x-hidden": True})

    content_routes: dict[ContentType, list[str]] = Field(
        default_factory=lambda: {ct: [str(site) for site in _DEFAULT_CONTENT_ROUTES.get(ct, [])] for ct in ContentType},
        json_schema_extra=kv(
            {
                "x-frozen-keys": True,
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=True).items()},
            }
        ),
    )
    """该类型实际请求的站点 ⊆ 此表; field_priority 只在表内重排."""

    field_priority: dict[MetadataField, list[str]] = Field(
        default_factory=dict,
        json_schema_extra=kv(
            {
                "v-default": [],
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=True).items()},
            }
        ),
    )
    """只写需要提前尝试的站点. 与该类型 content_routes 求交后前置; 不在路由中的站无效."""

    field_blacklist: dict[MetadataField, list[str]] = Field(
        default_factory=dict,
        json_schema_extra=kv(
            {
                "v-default": [],
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=False).items()},
            }
        ),
    )
    """该字段取值时跳过这些站点. 编译时从该字段链上剔除; 不在路由中的站无效."""

    field_language: dict[MetadataField, Language] = Field(
        default_factory=lambda: {f: Language.ZH_CN for f in MetadataField if f in LANG_METADATA_FIELD_SET},
        json_schema_extra={"x-frozen-keys": True},
    )

    site_config: dict[str, SiteConfig] = Field(
        default_factory=lambda: {str(site): SiteConfig() for site in SiteName},
        json_schema_extra={"x-frozen-keys": True},
    )
    """含影片站与演员站."""

    @field_validator("content_routes", mode="before")
    @classmethod
    def _complete_content_routes(cls, v: Any) -> Any:
        return _complete_frozen_dict(
            v, {ct: [str(site) for site in _DEFAULT_CONTENT_ROUTES.get(ct, [])] for ct in ContentType}
        )

    @field_validator("field_language", mode="before")
    @classmethod
    def _complete_field_language(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, {f: Language.ZH_CN for f in MetadataField if f in LANG_METADATA_FIELD_SET})

    @field_validator("site_config", mode="before")
    @classmethod
    def _complete_site_config(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, {str(site): {} for site in SiteName})

    @field_validator("field_priority")
    @classmethod
    def _film_field_priority(cls, v: dict[MetadataField, list[str]]) -> dict[MetadataField, list[str]]:
        return _validate_film_field_map(v, prefix="field_priority")

    @field_validator("field_blacklist")
    @classmethod
    def _film_field_blacklist(cls, v: dict[MetadataField, list[str]]) -> dict[MetadataField, list[str]]:
        return _validate_film_field_map(v, prefix="field_blacklist")

    @field_validator("content_routes")
    @classmethod
    def _film_content_routes(cls, v: dict[ContentType, list[str]]) -> dict[ContentType, list[str]]:
        allowed = frozenset(FILM_METADATA_SITES)
        for ct, sites in v.items():
            assert_sites_allowed(sites, allowed, field=f"content_routes.{ct}", allow_external=True)
        return v

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_fields(cls, data: Any) -> Any:
        """丢弃已移除的 skip_existing / write_nfo / debug_capture."""
        if isinstance(data, dict):
            data.pop("skip_existing", None)
            data.pop("write_nfo", None)
            data.pop("debug_capture", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_download_flags(cls, data: Any) -> Any:
        """download_thumb / download_extrafanart → download_resources."""
        if not isinstance(data, dict):
            return data
        has_legacy = "download_thumb" in data or "download_extrafanart" in data
        thumb = data.pop("download_thumb", None)
        extra = data.pop("download_extrafanart", None)
        if "download_resources" in data or not has_legacy:
            return data
        resources: list[DownloadableResource] = []
        if thumb is None or thumb:
            resources.extend(
                (
                    DownloadableResource.thumb,
                    DownloadableResource.poster,
                    DownloadableResource.trailer,
                )
            )
        if extra is None or extra:
            resources.append(DownloadableResource.extrafanart)
        data["download_resources"] = resources
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_priority(cls, data: Any) -> Any:
        """default_priority 折叠进 content_routes 顺序; 去掉空 field_priority / field_blacklist."""
        if not isinstance(data, dict):
            return data

        for key in ("field_priority", "field_blacklist"):
            mapping = data.get(key)
            if isinstance(mapping, dict):
                data[key] = {k: v for k, v in mapping.items() if v}

        default_priority = data.pop("default_priority", None)
        if default_priority is None:
            return data

        order = [_site_value(s) for s in default_priority]
        routes = data.get("content_routes")
        if not isinstance(routes, dict):
            routes = {ct: [str(s) for s in sites] for ct, sites in _DEFAULT_CONTENT_ROUTES.items()}

        data["content_routes"] = {ct: _reorder_route(eligible, order) for ct, eligible in routes.items()}
        return data


def _validate_film_field_map(v: dict[MetadataField, list[str]], *, prefix: str) -> dict[MetadataField, list[str]]:
    allowed = frozenset(FILM_METADATA_SITES)
    out: dict[MetadataField, list[str]] = {}
    for field, sites in v.items():
        if not sites:
            continue
        assert_sites_allowed(sites, allowed, field=f"{prefix}.{field}", allow_external=True)
        out[field] = sites
    return out


def _site_value(site: Any) -> str:
    return str(site)


def _complete_frozen_dict(provided: Any, defaults: dict[str, Any]) -> Any:
    """保留已知 key 的用户值, 缺的用 defaults, 未知 key 丢弃."""
    if not isinstance(provided, dict):
        return provided
    overlay = {_site_value(k): val for k, val in provided.items() if _site_value(k) in defaults}
    return {k: overlay[k] if k in overlay else copy(v) for k, v in defaults.items()}


def _reorder_route(eligible: list[Any], order: list[str]) -> list[str]:
    """未出现在 order 里的保原序接上."""
    eligible_vals = [_site_value(s) for s in eligible]
    eligible_set = set(eligible_vals)
    ordered = [s for s in order if s in eligible_set]
    leftover = [s for s in eligible_vals if s not in set(ordered)]
    return ordered + leftover


class WatermarkConfig(BaseModel):
    enabled: bool = False
    scale: float = Field(default=0.08, ge=0.03, le=0.25)
    """角标高度 = 图高 × scale."""

    corners: dict[WatermarkKind, WatermarkCorner] = Field(
        default_factory=lambda: dict.fromkeys(WatermarkKind, WatermarkCorner.TOP_LEFT),
        json_schema_extra={"x-frozen-keys": True},
    )
    """缺 key 补左上; 未知 key 丢弃."""

    @field_validator("corners", mode="before")
    @classmethod
    def _complete_corners(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, dict.fromkeys(WatermarkKind, WatermarkCorner.TOP_LEFT))


def _require_browser_engine(
    backend: BrowserBackendName, *, bsk_path: str | None = None, strict: bool = True
) -> BrowserBackendName:
    """本地引擎不在当前分发时拒绝配置, 不等到启动浏览器才报 ModuleNotFoundError."""
    if backend is BrowserBackendName.BSK:
        # 来源级覆盖看不到全局 bsk_path, 只在这一层放行, 运行期再报.
        if not strict:
            return backend
        if resolve_bsk_path(bsk_path) is None:
            raise ValueError(
                "浏览器后端 bsk 不可用: 未找到 bsk CLI, 请安装 BrowserSkill 并连接浏览器扩展, 或改用 solver"
            )
        return backend
    module = {BrowserBackendName.PATCHRIGHT: "patchright", BrowserBackendName.CAMOUFOX: "camoufox"}.get(backend)
    if module is None:
        return backend
    try:
        importlib.import_module(module)
    except ImportError as exc:
        raise ValueError(f"浏览器后端 {backend} 不可用: 当前分发未包含 {module}, 请改用 solver") from exc
    return backend


class BrowserConfig(BaseModel):
    backend: BrowserBackendName = BrowserBackendName.OFF
    bsk_path: str | None = Field(
        default=None,
        json_schema_extra={"x-widget": "PathPicker", "x-path-type": "file"},
    )
    """``bsk`` CLI 的路径; 桌面壳的 PATH 不含登录 shell 条目, 留空时从 PATH 查找."""
    timeout: int = Field(default=30000, ge=5000, le=120000)
    """页面导航默认超时 (毫秒); 单次渲染可覆盖."""
    solver_url: str = Field(default="http://127.0.0.1:8191", pattern=r"^https?://.+")
    """FlareSolverr 兼容服务地址; 仅 ``solver`` 后端使用. 服务不允许暴露到公网."""

    @model_validator(mode="after")
    def _engine_available(self) -> BrowserConfig:
        _require_browser_engine(self.backend, bsk_path=self.bsk_path)
        return self


class NetworkConfig(BaseModel):
    proxy: str | None = None
    timeout: float = Field(default=10.0, ge=5.0, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=10)
    """首次请求之外的重试次数 (``2`` → 最多发 3 次请求); 0 表示不重试. 名字为兼容既有配置保留."""
    max_clients: int = Field(default=50, ge=5, le=500, json_schema_extra={"x-hidden": True})
    browser: BrowserConfig = Field(default_factory=BrowserConfig)

    chunked_threshold: int = Field(default=2 * 1024**2, ge=512 * 1024, le=100 * 1024**2)
    """超过此大小 (字节) 启用分块并发下载."""

    chunk_size: int = Field(default=1 * 1024**2, ge=256 * 1024, le=50 * 1024**2)
    """单个分片的大小 (字节). 分片须能在 ``timeout`` 内下完, 否则每个分片都以超时告终, 重试不改变结果."""

    concurrency: int = Field(default=10, ge=1, le=50)
    """分块下载的最大并行数. 带宽受限时并发越高, 单个分片分到的带宽越低, 越容易撞上 ``timeout``."""
    rate_limits: dict[str, float] = Field(default_factory=dict)
    """优先级高于站点配置."""

    default_rate_limit: float = Field(default=5, ge=0.1, le=100)
    """优先级低于 network.rate_limits 与站点配置."""


class WorkerConfig(BaseModel):
    concurrency: int = Field(default=10, ge=1, le=64)
    poll_interval: float = Field(default=2.0, ge=0.1, le=10, json_schema_extra={"x-hidden": True})
    shutdown_timeout: float = Field(default=0, ge=0, le=120.0, json_schema_extra={"x-hidden": True})


class WatcherConfig(BaseModel):
    use_polling: bool = False
    """轮询观察器代替原生 OS 事件. NAS/NFS、Docker Desktop (macOS)、WSL2 等 inotify 不可靠时启用."""

    debounce_seconds: float = Field(default=3.0, ge=0.5, le=30.0)
    """文件变动后等待此时间再处理, 避免重复触发."""

    media_extensions: list[str] = Field(
        default_factory=lambda: [".mp4", ".mkv", ".avi", ".wmv", ".flv", ".mov", ".ts", ".iso", ".strm"]
    )


class LoggingConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    debug_capture: bool = False
    """打开时每个任务始终落盘 HTTP 响应 body; 关闭时仅任务失败才落盘."""


class SrConfig(BaseModel):
    enabled: bool = False

    max_dim_threshold: int = Field(default=1200, ge=64, le=8192)
    """最长边 max(w,h) 小于此值才超分."""

    max_bytes_threshold: int = Field(default=2 * 1024**2, ge=64 * 1024, le=64 * 1024**2)
    preset: SrPreset = SrPreset.WAIFU_PHOTO_2X
    output_format: Literal["jpg", "png", "webp"] = "jpg"
    tta: bool = Field(default=False, json_schema_extra={"x-hidden": True})


PROMPT_MAX_LENGTH = 2000
"""单条提示词长度上限, 避免超长文本撑大 TOML 与设置表单."""

PRESET_ONLY: dict[str, Any] = {"x-preset-only": True}
"""声明该字段在界面上只提供预设选择, 不提供直接填写入口.

持久化与展开不受影响: 这是界面约束, 不是类型约束.
"""

PromptText = Annotated[str, Field(max_length=PROMPT_MAX_LENGTH, json_schema_extra={"x-long": True})]
"""提示词文本框: ``x-long`` 声明多行, 顶层字段与 dict 值共用同一控制符."""


_LLM_ENDPOINT_FIELDS = ("api_key", "api_type", "base_url", "model", "rate_limit")
"""曾是 LLMConfig 的顶层字段, 现在归属 LLMEndpoint."""


class LLMEndpoint(BaseModel):
    """模型供应商: 翻译与智能体共用同一结构体, 因此同一个预设两边都能引用.

    字段全是"这个供应商 / 这个模型"的属性, 换供应商时整组一起换. `thinking` 与 `max_tokens`
    跟着模型走 —— 不同模型支持的取值不同; `api_type` 同理, 由预设显式给出.
    """

    # 声明顺序即表单顺序, 按填写顺序排: 先定协议与地址, 再给凭据, 最后选具体模型.
    # 调优项 (限速 / 思考强度 / 输出上限) 放末尾, 多数用户不必改.
    # extra=forbid: 带多余键的字典必须报错, 不能被子类联合静默判成字面量分支 ——
    # 那会把 {kind, id, model} 这样的半引用形态降级成普通值, 引用关系无声消失.
    model_config = ConfigDict(extra="forbid")

    api_type: ApiType = ApiType.CHAT
    base_url: str = "https://api.openai.com/v1"
    api_key: str | None = None
    """为空时即使 enabled 也不翻译, 智能体也不启用."""

    model: str = ""
    rate_limit: float = Field(default=2.0, ge=0.1, le=100)
    """与站点限速隔离."""

    thinking: AgentThinkingMode | None = None
    """智能体的新建会话回退默认; 翻译不使用. None 表示不传 thinking."""

    max_tokens: int = Field(default=128_000, ge=1)
    """智能体单次回复的输出上限; 翻译不使用. 超过模型上限时上游拒绝请求."""


class LLMConfig(BaseModel):
    """凭据放 Hot, 可在 UI 修改并热生效. 与 agent section 隔离."""

    @model_validator(mode="before")
    @classmethod
    def _lift_legacy_endpoint(cls, data: Any) -> Any:
        """把平铺的接入点字段收进 endpoint; 旧 TOML 读取后仍是同一份配置."""
        if not isinstance(data, dict):
            return data
        legacy = {key: data.pop(key) for key in _LLM_ENDPOINT_FIELDS if key in data}
        if not legacy:
            return data
        endpoint = data.get("endpoint")
        if isinstance(endpoint, dict):
            data["endpoint"] = {**endpoint, **legacy}
        elif endpoint is None:
            data["endpoint"] = legacy
        return data

    enabled: bool = False
    """关闭时刮削管线跳过翻译步骤."""

    translate_fields: list[MetadataField] = Field(default_factory=lambda: [MetadataField.TITLE, MetadataField.PLOT])
    """当前仅支持文本标量字段 (title/plot)."""

    system_prompt: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH, json_schema_extra={"x-long": True})
    """自定义 system 提示词的指令部分; 空白等价于未配置, 使用内置.

    可用 ``{target_lang}`` 引用目标语言名; 字段说明与输出约束由 Amane 追加, 不受此值影响.
    """

    field_prompts: dict[MetadataField, PromptText] = Field(default_factory=dict)
    """逐字段覆盖内置字段说明; 值为空白的条目等价于未配置.

    可用 ``{target_lang}`` 引用目标语言名. 未列出的字段使用内置说明.
    """

    endpoint: LLMEndpoint | PresetRef[LLMEndpoint] = Field(
        default_factory=lambda: LLMEndpoint(api_type=ApiType.CHAT, model=""), json_schema_extra=PRESET_ONLY
    )
    """模型供应商. 界面只提供预设选择: 凭据与模型成套切换, 不提供逐字段填写的入口.

    类型仍保留直接填写的那一半: 界面约束用 schema 标记表达, 不必改变持久化形态 ——
    类型若只收引用, 未选预设时的默认值就成了类型外的特例, 每个读取方都要多处理一次空值.
    """

    @field_validator("system_prompt")
    @classmethod
    def _blank_system_prompt_is_unset(cls, value: str | None) -> str | None:
        """空白提示词与未配置等价, 避免把空白串写进 TOML."""
        if value is None:
            return None
        return value.strip() or None

    @field_validator("field_prompts")
    @classmethod
    def _blank_field_prompts_are_unset(cls, value: dict[MetadataField, str]) -> dict[MetadataField, str]:
        """空白条目与缺席等价, 与可增减 key 的 dict 编码语义一致."""
        return {field: text.strip() for field, text in value.items() if text.strip()}


class AgentThinkingMode(StrEnum):
    """会话可覆盖; 全局为新建会话的回退默认."""

    OFF = "off"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


_AGENT_ENDPOINT_FIELDS = ("api_key", "api_type", "base_url", "model", "thinking", "max_tokens", "rate_limit")
"""曾是 AgentConfig 的顶层字段, 现在归属 LLMEndpoint."""


class AgentConfig(BaseModel):
    """与 llm 翻译 section 分离: 凭据/模型/限速各自独立."""

    @model_validator(mode="before")
    @classmethod
    def _lift_legacy_endpoint(cls, data: Any) -> Any:
        """把平铺的接入点字段收进 endpoint; 旧 TOML 读取后仍是同一份配置."""
        if not isinstance(data, dict):
            return data
        legacy = {key: data.pop(key) for key in _AGENT_ENDPOINT_FIELDS if key in data}
        if not legacy:
            return data
        endpoint = data.get("endpoint")
        if isinstance(endpoint, dict):
            data["endpoint"] = {**endpoint, **legacy}
        elif endpoint is None:
            data["endpoint"] = legacy
        return data

    endpoint: LLMEndpoint | PresetRef[LLMEndpoint] = Field(
        default_factory=lambda: LLMEndpoint(api_type=ApiType.RESPONSE, model="gpt-4o-mini"),
        json_schema_extra=PRESET_ONLY,
    )
    """模型供应商. 与翻译共用同一结构体, 因此同一个预设两边都能用; 界面只提供预设选择."""

    retry_initial_s: float = Field(default=1.0, ge=0.1, le=60.0)
    """请求失败后的首次退避; 此后按固定倍数递增, 且不超过 ``retry_max_s``."""

    retry_max_s: float = Field(default=60.0, ge=1.0, le=600.0)
    """单次退避上限. 重试不设次数上限, 由用户停止回合终止."""

    sql_timeout_ms: int = Field(default=5000, ge=50, le=60_000, json_schema_extra={"x-hidden": True})
    """只读 SQL 执行超时 (毫秒), 不计建连; 到期即中断语句."""

    result_cache_ttl_s: int = Field(default=3600, ge=60, le=86_400, json_schema_extra={"x-hidden": True})
    """过期后按 SQL 重新执行."""

    result_cache_max_entries: int = Field(default=64, ge=1, le=1000, json_schema_extra={"x-hidden": True})
    history_ttl_s: int = Field(default=3600, ge=60, le=86_400, json_schema_extra={"x-hidden": True})
    """逐出后可从 data_dir messages.json 装回."""

    history_max_sessions: int = Field(default=32, ge=1, le=500, json_schema_extra={"x-hidden": True})

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_fields(cls, data: Any) -> Any:
        """丢弃已移除的 enabled / max_retries."""
        if isinstance(data, dict):
            data.pop("enabled", None)
            data.pop("max_retries", None)
        return data


class MediaServerConfig(BaseModel):
    """Emby / Jellyfin 人物推送; url 与 api_key 齐备才启用."""

    kind: Literal["emby", "jellyfin"] = Field(default="jellyfin", description="媒体服务器类型")
    url: str | None = Field(default=None, description="服务器地址, 含协议、端口与可选子路径")
    api_key: str | None = Field(default=None, description="管理员 API Key")
    verify_tls: bool = Field(default=True, description="校验 HTTPS 证书; 自签名证书可关闭")

    @field_validator("url")
    @classmethod
    def _normalize_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("http://", "https://")):
            raise ValueError("media_server.url 必须以 http:// 或 https:// 开头")
        return normalized

    @field_validator("api_key")
    @classmethod
    def _normalize_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.api_key)


class ActorScrapingConfig(BaseModel):
    """资料来源顺序填空, 头像来源优先."""

    profile_sites: list[SiteName] = Field(
        default_factory=lambda: list(ACTOR_PROFILE_SITES),
        json_schema_extra=site_list_schema(ACTOR_PROFILE_SITES, ordered=True),
        description="资料来源顺序 (单源字段填空优先级); 仅演员资料来源",
    )
    image_sites: list[SiteName] = Field(
        default_factory=lambda: list(ACTOR_IMAGE_SITES),
        json_schema_extra=site_list_schema(ACTOR_IMAGE_SITES, ordered=True),
        description="头像来源顺序 (优先于资料来源附图); 仅演员头像来源",
    )
    download_images: bool = True
    auto_scrape: bool = True
    """影片刮削成功后自动入队该片演员的 ACTOR_SCRAPE; 已刮过的 Actor 跳过."""

    auto_push: bool = Field(default=False, description="演员刮削成功后自动将该演员推送到媒体服务器")
    """媒体服务器未配置时静默跳过."""

    gfriends_repo: str = Field(default="https://github.com/gfriends/gfriends", description="gFriends GitHub 仓库 URL")

    @field_validator("profile_sites")
    @classmethod
    def _actor_profile_sites(cls, v: list[SiteName]) -> list[SiteName]:
        return assert_sites_allowed(v, frozenset(ACTOR_PROFILE_SITES), field="profile_sites")

    @field_validator("image_sites")
    @classmethod
    def _actor_image_sites(cls, v: list[SiteName]) -> list[SiteName]:
        return assert_sites_allowed(v, frozenset(ACTOR_IMAGE_SITES), field="image_sites")


class SemanticConfig(BaseModel):
    """封面与剧照语义检索. 模型身份由 ``semantic/models.py`` 的清单决定, 不随配置变化."""

    auto_maintain: bool = Field(default=False, description="条目图片变化后立即增量索引; 打开时视觉模型常驻")


class FeatureTagsConfig(BaseModel):
    """功能标签: 某项功能按名称占用的用户标签, 键是功能标识, 值是标签名.

    名称只是锚点: 改名不重命名既有标签, 也不迁移已有标记, 之后的操作落在新名上.
    """

    favorite: str = Field(default="收藏", description="影片与演员收藏写入的用户标签名")

    @field_validator("favorite")
    @classmethod
    def _require_name(cls, value: str) -> str:
        """去掉首尾空白后必须非空: 空名解析不出任何标签, 也不能表达「关闭」."""
        name = value.strip()
        if not name:
            raise ValueError("功能标签名不能为空")
        return name


class HotSettings(BaseModel):
    """运行时可更新, 持久化到 TOML. extra=forbid, 未知字段须校验失败."""

    model_config = {"extra": "forbid"}

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_sections(cls, data: Any) -> Any:
        """丢弃已移除的 paths section."""
        if isinstance(data, dict):
            data.pop("paths", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_debug_capture(cls, data: Any) -> Any:
        """scraping.debug_capture → logging.debug_capture."""
        if not isinstance(data, dict):
            return data
        scraping = data.get("scraping")
        if not isinstance(scraping, dict) or "debug_capture" not in scraping:
            return data
        flag = scraping.pop("debug_capture")
        logging = data.get("logging")
        if not isinstance(logging, dict):
            logging = {}
            data["logging"] = logging
        logging.setdefault("debug_capture", flag)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_browser_timeout(cls, data: Any) -> Any:
        """network.browser_timeout → network.browser.timeout."""
        if not isinstance(data, dict):
            return data
        network = data.get("network")
        if not isinstance(network, dict) or "browser_timeout" not in network:
            return data
        timeout = network.pop("browser_timeout")
        browser = network.get("browser")
        if not isinstance(browser, dict):
            browser = {}
            network["browser"] = browser
        browser.setdefault("timeout", timeout)
        return data

    scraping: ScrapingConfig = ScrapingConfig()
    media_server: MediaServerConfig = MediaServerConfig()
    actor_scraping: ActorScrapingConfig = ActorScrapingConfig()
    agent: AgentConfig = AgentConfig()
    network: NetworkConfig = NetworkConfig()
    sr: SrConfig = SrConfig()
    semantic: SemanticConfig = SemanticConfig()
    feature_tags: FeatureTagsConfig = FeatureTagsConfig()
    watermark: WatermarkConfig = WatermarkConfig()
    llm: LLMConfig = LLMConfig()
    r18: R18Config = R18Config()
    watcher: WatcherConfig = WatcherConfig()
    worker: WorkerConfig = WorkerConfig()
    logging: LoggingConfig = LoggingConfig()
    plugins: dict[str, PluginConfig] = Field(default_factory=dict, json_schema_extra={"x-hidden": True})


def _deep_merge(
    base: dict[str, Any],
    patch: dict[str, Any],
    model: type[BaseModel] = HotSettings,
) -> dict[str, Any]:
    """合并补丁: 结构体字段按字段递归, 其余整体替换.

    递归到结构体是必须的: section 里嵌 `llm.endpoint` 时, 部分补丁会把整组换成补丁那几项,
    未提及的字段静默回落到默认值 —— 补丁 {model: "m2"} 会抹掉同组的 api_key.

    不递归普通 dict 与容器: 可增减 key 的字段 (如 field_prompts) 靠写入空值来清空,
    递归合并会把旧 key 留下来, "清空"变成 no-op.

    判定依据是**当前层** model 的字段注解, 不是字段名: 名字表既不可能穷举 (network.browser、
    scraping.site_config.<站点> 都在更深层), 也不会在新增结构体时被提醒.
    """
    result = dict(base)
    for key, value in patch.items():
        current = result.get(key)
        annotation = _field_annotation(model, key)
        if _is_ref_shape(current) or _is_ref_shape(value) or annotation is None:
            result[key] = value
        elif isinstance(current, dict) and isinstance(value, dict):
            nested = _struct_type(annotation)
            result[key] = _deep_merge(current, value, nested) if nested is not None else value
        else:
            result[key] = value
    return result


def _field_annotation(model: type[BaseModel], key: str) -> Any:
    field = model.model_fields.get(key)
    return None if field is None else field.annotation


def _struct_type(annotation: Any) -> type[BaseModel] | None:
    """注解指向的结构体类型; 联合里取第一个 BaseModel 子类."""
    args = get_args(annotation) if _is_union_annotation(annotation) else (annotation,)
    for arg in args:
        target = get_origin(arg) or arg
        if isinstance(target, type) and issubclass(target, BaseModel):
            return target
    return None


def _is_union_annotation(annotation: Any) -> bool:
    return get_origin(annotation) in (Union, types.UnionType)


def _is_ref_shape(value: object) -> bool:
    """引用形态: 只带 kind 与 id 两个键."""
    return isinstance(value, dict) and set(value) == {"kind", "id"}


class ConfigManager:
    """热重载配置. 加载优先级: TOML 文件值 > 代码默认值.

    持有两份形态: ``_raw`` 是写入磁盘的形态 (引用仍是引用), ``hot`` 是展开后的具体值.
    展开延迟到首次读取, 因为展开需要预设内容, 而预设读自数据库 —— 配置先于数据库就绪.
    ``set_presets`` 由重建流程调用: 配置或预设任一变更都经同一次重建重新展开.
    """

    def __init__(
        self,
        cold: ColdSettings,
        raw: HotSettings,
        presets: dict[str, Preset] | None = None,
    ) -> None:
        self._cold = cold
        self._raw = raw
        self._presets = presets or {}
        self._hot: HotSettings | None = None

    @property
    def cold(self) -> ColdSettings:
        return self._cold

    @property
    def hot(self) -> HotSettings:
        """展开后的具体值. 引用无法展开时在此报错, 不返回半展开的配置."""
        if self._hot is None:
            self._hot = resolve_tree(self._raw, presets=self._presets)
        return self._hot

    @property
    def raw(self) -> HotSettings:
        """含引用的形态, 与磁盘内容一致. 接口层需要展示引用本身时读它, 不要读 `hot`."""
        return self._raw.model_copy(deep=True)

    def set_presets(self, presets: dict[str, Preset]) -> None:
        """换一批预设并丢弃已展开的值; 引用失效在这里之前不会暴露, 之后一读即报错."""
        self._presets = dict(presets)
        self._hot = None

    @classmethod
    def with_cold(cls, cold: ColdSettings | None = None, presets: dict[str, Preset] | None = None) -> ConfigManager:
        """TOML 不存在时写入默认文件再加载."""
        if cold is None:
            cold = ColdSettings()

        config_path = cold.config_path

        if config_path.exists():
            with open(config_path, "rb") as f:
                toml_data = tomllib.load(f)
        else:
            toml_data = {}
            config_path.parent.mkdir(parents=True, exist_ok=True)
            default_content = HotSettings().model_dump(mode="json", exclude_none=True, exclude_defaults=True)
            cls._write_toml(config_path, default_content)

        return cls(cold=cold, raw=HotSettings(**toml_data), presets=presets)

    def update(self, patch: HotSettings | dict) -> None:
        """校验通过后持久化并交换引用. 校验失败不改动当前配置."""
        if isinstance(patch, HotSettings):
            patch = patch.model_dump(exclude_unset=True)
        if not patch:
            return

        new_raw = self._merged(patch)
        # 展开一次以校验: 引用指向的预设不存在或内容不符时, 整次写入被拒绝.
        resolve_tree(new_raw, presets=self._presets)

        self._persist(new_raw)
        self._raw = new_raw
        self._hot = None

    def preview(self, patch: HotSettings | dict) -> HotSettings:
        """校验补丁但不持久化, 也不改动当前配置."""
        if isinstance(patch, HotSettings):
            patch = patch.model_dump(exclude_unset=True)
        if not patch:
            return self._hot if self._hot is not None else self._raw.model_copy(deep=True)
        return resolve_tree(self._merged(patch), presets=self._presets)

    def _merged(self, patch: dict[str, Any]) -> HotSettings:
        """补丁合并到写入形态上, 而不是展开形态: 未提及的引用必须原样保留."""
        current = self._raw.model_dump(mode="json")
        return HotSettings(**_deep_merge(current, patch))

    def _persist(self, raw: HotSettings) -> None:
        """临时文件 + os.replace. 写的是含引用的形态, 展开值不落盘."""
        config_path = self._cold.config_path
        config_path.parent.mkdir(parents=True, exist_ok=True)

        data = raw.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        self._write_toml(config_path, data)

    @staticmethod
    def _write_toml(path: Path, data: dict[str, dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".config_", suffix=".toml.tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                tomli_w.dump(data, f)
            Path(tmp_path).replace(path)
        except BaseException:
            with contextlib.suppress(OSError):
                Path(tmp_path).unlink()
            raise
