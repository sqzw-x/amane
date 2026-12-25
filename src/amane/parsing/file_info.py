"""从路径或自由文本解析番号、内容类型, 以及文件相位标记.

``parse_file_info``: 有路径则解析路径 (目录段可补番号、关键词可覆盖类型);
只有字符串则按自由文本 (RSS 标题、已有番号), 未命中则 ``number is None``, 不能把原文冒充番号.
常用字段投影是同一函数的包装.

类型与文件相位分离: 类型是番号的属性, 落在番号条目上; 文件相位 (cd / 中字 / 马赛克标记 / 分辨率) 只描述这一份文件, 一律依据路径 —— cd / 中字 / 分辨率依据文件名, 马赛克标记依据文件名与目录整段词表.
"""

from __future__ import annotations

import contextlib
import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TypedDict

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


class ContentType(StrEnum):
    CENSORED = "censored"
    UNCENSORED = "uncensored"
    CHINESE = "chinese"
    WESTERN = "western"
    FC2 = "fc2"
    AMATEUR = "amateur"
    HENTAI = "hentai"


class Mosaic(StrEnum):
    """马赛克标记; 有码是条目类型, 不在此列."""

    UNCENSORED = "uncensored"
    CRACKED = "cracked"
    LEAKED = "leaked"


class MosaicNature(StrEnum):
    """马赛克性质: 展示口径的 有码 / 无码 / 破解 / 流出, 不落库.

    比 ``Mosaic`` 多一个 ``CENSORED``: 标记是这一份文件自己的证据, 性质是标记与条目类型合成后的结果.
    """

    CENSORED = "censored"
    UNCENSORED = "uncensored"
    CRACKED = "cracked"
    LEAKED = "leaked"


@dataclass(frozen=True)
class FileInfo:
    number: str | None
    content_type: ContentType
    prefix: str
    cd: int | None = None
    has_subtitle_in_name: bool = False
    has_external_subtitle: bool = False
    mosaic: Mosaic | None = None
    definition: str | None = None

    @property
    def has_subtitle(self) -> bool:
        """文件名标记与同目录外挂字幕命中任一即真; 后者由调用方经 ``parse_file_info`` 传入."""
        return self.has_subtitle_in_name or self.has_external_subtitle


class FilePhase(TypedDict):
    """MediaFile 上持久化的文件相位 (path 的投影, 不含 number/cd/类型)."""

    mosaic: Mosaic | None
    has_subtitle: bool
    definition: str | None


@dataclass(frozen=True)
class FilePhaseSummary:
    """条目级聚合: 有码 / 无码取条目类型并并上文件标记, 其余任一文件具备即为真, definition 取最高档."""

    has_subtitle: bool = False
    censored: bool = False
    uncensored: bool = False
    mosaics: tuple[Mosaic, ...] = ()
    definition: str | None = None


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_UNCENSORED_PREFIXES = (
    "BT-",
    "CT-",
    "EMP-",
    "CCDV-",
    "CWP-",
    "CWPBD-",
    "DSAM-",
    "DRC-",
    "DRG-",
    "DRGBD-",
    "GACHI-",
    "GACHIG-",
    "HEYDOUGA",
    "JAV-",
    "LAF-",
    "LAFBD-",
    "HEYZO-",
    "KTG-",
    "KP-",
    "KG-",
    "LLDV-",
    "MCDV-",
    "MKD-",
    "MKBD-",
    "MMDV-",
    "NIP-",
    "PB-",
    "PT-",
    "QE-",
    "RED-",
    "RHJ-",
    "S2M-",
    "SKY-",
    "SKYHD-",
    "SMD-",
    "SMBD-",
    "SMDV-",
    "SSDV-",
    "SSKP-",
    "TRG-",
    "TS-",
    "XXX-AV-",
    "YKB-",
    "BIRD",
    "BOUGA",
    "H4610-",
    "C0930-",
    "H0930-",
    "S2M",
    "MCB3D",
    # メルシーボークー (Merci Beaucoup) 的发行型前缀. 该社作品以完全無修正发行, 与上面按系列列出的 Blu-ray / DVD 系列同源.
    # MER 不收录: 该前缀同时是 メビウスエンターテイメント (MERCURY) 2003 年有码作品线, 且数量更多.
    "MXX-",
    "MCB-",
    "MCBD-",
)

#: 前缀内含数字的有码番号前缀 (R18-292 的 R18). 只参与类型判定, 不参与番号抽取;
#: 未收录的前缀维持分类器的默认判定, 不从形态推断类型.
_CENSORED_PREFIXES = ("R18-",)

#: 素人系标签 → 站内番号开头的数字段. 文件名常省略数字段 (ARA-423), 站内两种写法并存
#: (261ARA-423 与 MAAN-968); 数字段只用于补齐, 不参与相等判定.
SUREN_LABELS: dict[str, str] = {
    "LUXU-": "259",
    "ARA-": "261",
    "MIUM-": "300",
    "NTK-": "300",
    "MAAN-": "300",
}

_WESTERN_NAMES: dict[str, str] = {
    "vixen": "Vixen",
    "blacked": "Blacked",
    "tushy": "Tushy",
    "sexart": "SexArt",
    "x-art": "X-Art",
    "nubilefilms": "NubileFilms",
    "babes": "Babes",
    "wgp": "WhenGirlsPlay",
    "twistys": "Twistys",
    "deeper": "Deeper",
    "slayed": "Slayed",
    "tushy raw": "TushyRaw",
    "blackedraw": "BlackedRaw",
}

#: 订阅平台的命名没有统一番号: 方括号标记之后就是作品名.
_PLATFORM_TAG = re.compile(r"^\s*[\[(【]\s*(?:manyvids|hobbyporn|fansdb|onlyfans|fansly)\s*[\])】]\s*", re.IGNORECASE)
#: OnlyFans 的 ``of.YYYY.`` 前缀同样是平台标记, 不是番号.
_ONLYFANS_PREFIX = re.compile(r"^\s*of[.\-]\d{4}[.\-]", re.IGNORECASE)
_CATALOG_NUMBER = re.compile(r"[A-Z]{2,}-\d{2,}[Z]?")
#: 字母与数字同在前缀内的番号 (R18-292). 过宽回退会匹配其中的 18-292, 因此须在其之前按整段提取.
_DIGIT_PREFIX_CATALOG = re.compile(r"[A-Z]{1,4}\d{1,4}-\d{2,4}[A-Z]?")
_DMM_CONCAT = re.compile(r"([A-Z]{2,})00(\d{3})")
_TMA_NUMBER = re.compile(r"T\d{2}-?\d{3,}")
_SIX_DIGIT_CATALOG = re.compile(r"(?<!\d)\d{6}[-_]\d{2,4}(?!\d)")
#: 片商名可含 `.` (Tushy.com) 与成对括号 (21SexturyVideo(Pulse)): 两者都是站名的正常写法,
#: 截断会让检索词退化成 Com / SEXTURYVIDEO. 日期段前用非贪婪匹配, 紧邻日期的一段归片商.
_WESTERN_PROBE = re.compile(r"([A-Z0-9][A-Z0-9._()]{1,}?)[-_.]2?0?(\d{2}[-.]\d{2}[-.]\d{2})")
_WESTERN_PARSE = re.compile(r"([A-Z0-9][A-Z0-9._()-]{1,}?)[-_.]2?0?(\d{2}[-.]\d{2}[-.]\d{2})")

_ESCAPE_MARKERS = (
    "4K",
    "4KS",
    "8K",
    # 数字分辨率须逐个列出. 未被剥除时其数字片段会被番号规则当作番号
    # (120115_318-mura-1080p → MURA-1080). 匹配要求两侧为分隔符, 故 1080p60 不受影响.
    "4320P",
    "2160P",
    "1440P",
    "1080P",
    "720P",
    "576P",
    "480P",
    "HD",
    "LR",
    "VR",
    "DVD",
    "FULL",
    "HEVC",
    "H264",
    "H265",
    "X264",
    "X265",
    "AAC",
    "XXX",
    "PRT",
    # 帧率与位深同为「数字 + 字母」, 与数字分辨率同因: 不剥除时尾段会被无短横线素人规则
    # 当作整段番号 (<番号>-60FPS-98T → 60FPS-98T). 匹配同样要求两侧为分隔符.
    "10BIT",
    "12BIT",
    "16BIT",
    "60FPS",
    "30FPS",
    "24FPS",
    "120FPS",
)

_ROOT_PARTS = frozenset({"/", ".", ""})
_CD_DIR = re.compile(r"^(?:CD|PART)(\d{1,2})$", re.IGNORECASE)
_DIR_BRACKET_STRIP = "[]【】()（）"

_MOSAIC_DIR_TOKENS: dict[str, Mosaic] = {
    k.casefold(): v
    for k, v in (
        ("uncensored", Mosaic.UNCENSORED),
        ("無碼", Mosaic.UNCENSORED),
        ("无码", Mosaic.UNCENSORED),
        ("cracked", Mosaic.CRACKED),
        ("破解", Mosaic.CRACKED),
        ("leaked", Mosaic.LEAKED),
        ("流出", Mosaic.LEAKED),
    )
}
MOSAIC_VALUES: tuple[Mosaic, ...] = tuple(Mosaic)
MOSAIC_NATURE_VALUES: tuple[MosaicNature, ...] = tuple(MosaicNature)
CONTENT_TYPE_VALUES: tuple[ContentType, ...] = tuple(ContentType)

# 分辨率: 元组顺序即优先级, 同一档可有多条写法 (SD / 576P / 480P 同为 480, HD 与 720P 同为 720;
# 576P 是 PAL 标清, 与 480P 同档). 档位名沿用已有词汇, 数字写法与 K 写法共存.
# 匹配作用于 _normalize_markers 之后的 basename:
# - K/p 标记仅接受常见整数帧率后缀, 避免把域名中的数字段识别为帧率
# - HD/SD 不得是番号前缀: HD-123 / HD_123 (下划线归一成点后同形) 不命中
_DEFINITION_FPS_SUFFIX = r"(?:23|24|25|29|30|48|50|59|60|100|120|144|240)?"
_DEFINITION_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("8K", re.compile(rf"\b8K{_DEFINITION_FPS_SUFFIX}\b")),
    ("8K", re.compile(rf"\b4320P{_DEFINITION_FPS_SUFFIX}\b")),
    ("4K", re.compile(rf"\b4K{_DEFINITION_FPS_SUFFIX}\b")),
    ("4K", re.compile(rf"\b2160P{_DEFINITION_FPS_SUFFIX}\b")),
    ("1440p", re.compile(rf"\b1440P{_DEFINITION_FPS_SUFFIX}\b")),
    ("1080p", re.compile(rf"\b1080P{_DEFINITION_FPS_SUFFIX}\b")),
    ("720p", re.compile(rf"\b720P{_DEFINITION_FPS_SUFFIX}\b")),
    ("720p", re.compile(r"\bHD\b(?![.-]\d)")),
    ("480p", re.compile(rf"\b480P{_DEFINITION_FPS_SUFFIX}\b")),
    ("480p", re.compile(rf"\b576P{_DEFINITION_FPS_SUFFIX}\b")),
    ("480p", re.compile(r"\bSD\b(?![.-]\d)")),
)
DEFINITION_VALUES: tuple[str, ...] = tuple(dict.fromkeys(value for value, _ in _DEFINITION_MARKERS))

#: 旧档位名 → 现档位: 读侧 (筛选参数、角标文件名) 仍接受, 写入只落 DEFINITION_VALUES.
LEGACY_DEFINITIONS: dict[str, str] = {"SD": "480p", "HD": "720p"}

_DEFINITION_BY_CASEFOLD: dict[str, str] = {value.casefold(): value for value in DEFINITION_VALUES} | {
    alias.casefold(): value for alias, value in LEGACY_DEFINITIONS.items()
}


def canonical_definition(value: str) -> str | None:
    """大小写不敏感地归一到现档位; 未知值返回 None."""
    return _DEFINITION_BY_CASEFOLD.get(value.casefold())


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_file_info(
    path: str | Path | None = None,
    *,
    text: str | None = None,
    has_external_subtitle: bool = False,
    escape_strings: list[str] | None = None,
) -> FileInfo:
    """有路径则解析路径, 否则解析 ``text``. 两者至少要有一个.

    路径: 文件名优先, 未命中可回退父目录; 仍未命中用清理后的文件名 (不丢弃).
    目录关键词 (欧美 / 里番 / getchu) 可覆盖类型. 分集还可认直接父目录 CD/PART.
    文本: 只执行番号规则, 未命中 ``number is None`` (不能把原文当番号). 文件相位只依据该字符串
    (``Path(text).stem``, 与中字分集检测一致), 不依据目录.

    ``has_external_subtitle`` 是路径之外的输入 (库里记录的同目录字幕命中), 只并进 ``has_subtitle``,
    不参与其它相位.
    """
    if path is None and text is None:
        raise ValueError("path or text required")
    escape = escape_strings or []
    if path is not None:
        # 路径: 文件名优先识别; 目录可覆盖类型, 分集可回退父目录.
        p = Path(path)
        stem = p.stem
        dirs = _dir_names(p)
        number, content_type = _identify(stem.strip(), dirs, escape, fallback=True)
        content_type = _classify_from_path(stem, dirs) or content_type
        basename = stem.upper()
        cd = _detect_cd(basename)
        if cd is None and dirs:
            cd = _detect_cd_from_parent(dirs[-1])
        mosaic = _detect_mosaic(basename) or _detect_mosaic_from_dirs(dirs)
    else:
        # 文本: 只执行番号规则; 未命中则 number 为 None, 相位只依据该字符串.
        assert text is not None
        dirs = ()
        number, content_type = _identify(text, dirs, escape, fallback=False)
        basename = Path(text).stem.upper()
        cd = _detect_cd(basename)
        mosaic = _detect_mosaic(basename)
    return FileInfo(
        number=number,
        content_type=content_type,
        prefix=_prefix(number) if number else "",
        cd=cd,
        has_subtitle_in_name=_detect_subtitle(basename),
        has_external_subtitle=has_external_subtitle,
        mosaic=mosaic,
        definition=_detect_definition(basename),
    )


# ---------------------------------------------------------------------------
# Subtitle association
# ---------------------------------------------------------------------------

_BRACKET_TAIL = re.compile(r"[\[\(【（][^\[\]\(\)【】（）]*[\]\)】）]$")
_TAG_TAIL = re.compile(r"[ ._-](?=[A-Za-z])[A-Za-z][A-Za-z0-9_-]*$")
_HEAD_TAG = re.compile(r"^[\[\(【（][^\[\]\(\)【】（）]*[\]\)】）]")


def subtitle_stem(name: str) -> str:
    """文件名的主名, 去掉首尾标签段后的小写形式; 只用于同名比对, 不解析番号.

    ``MIDV-123.chs.srt`` / ``[字幕组] MIDV-123 [中字].srt`` 与 ``MIDV-123.mp4`` 同名.
    只剥一段且标签不含分隔符: 继续剥会把番号本身吃掉 (``FC2-PPV-1234567`` → ``fc2``);
    首部标签同理, 不剥则 ``[Group] abc`` 与 ``[Group] xyz`` 都只剩组名.
    主名剥空时不参与同名比对.
    """
    stem = Path(name).stem
    head = _HEAD_TAG.search(stem)
    if head is not None:
        stem = stem[head.end() :].strip()
    tag = _BRACKET_TAIL.search(stem) or _TAG_TAIL.search(stem)
    if tag is not None:
        stem = stem[: tag.start()].strip()
    return stem.casefold()


@dataclass(frozen=True, slots=True)
class _SubtitleKey:
    """一个候选字幕的比对键: 番号、主名与分集, 各自只解析一次."""

    name: str
    number: str | None
    stem: str
    cd: int | None


def _subtitle_key(name: str) -> _SubtitleKey:
    info = parse_file_info(text=name)
    stem = subtitle_stem(name)
    cd = info.cd
    if cd is None:
        # 语言 / 标签尾缀会挡住分集号; 原名认不出时按主名再认一次.
        cd = parse_file_info(text=stem).cd
    return _SubtitleKey(name=name, number=info.number.casefold() if info.number else None, stem=stem, cd=cd)


def _matched(video: FileInfo, video_stem: str, video_cd: int | None, sub: _SubtitleKey) -> bool:
    """番号对上, 或两侧都没有番号且主名相同; 任一成立后还要分集对得上.

    一侧有番号而另一侧没有时不比对主名: 弱番号的名字 (只有数字或汉字) 会与任意字幕错配.
    """
    if video.number is not None and sub.number is not None:
        matched = video.number.casefold() == sub.number.casefold()
    elif video.number is None and sub.number is None:
        matched = bool(video_stem) and video_stem == sub.stem
    else:
        return False
    if not matched:
        return False
    return sub.cd == video_cd or (video_cd == 1 and sub.cd is None)


def _video_cd(video: str | Path) -> int | None:
    """视频的分集: 文件名优先, 直接父目录为 CDn / PARTn 时同样可认 (与入库相位同口径)."""
    return parse_file_info(path=Path(video)).cd


def is_subtitle_of(video: str | Path, subtitle_name: str) -> bool:
    """``subtitle_name`` 是否是 ``video`` 的关联字幕; 不看语言与内容.

    番号只取自视频的文件名: 父目录补出的番号不是这一份文件能对上的. 分集例外, 见 ``_video_cd``.
    """
    info = parse_file_info(text=Path(video).name)
    return _matched(info, subtitle_stem(Path(video).name), _video_cd(video), _subtitle_key(subtitle_name))


class SubtitleIndex:
    """同层子项的索引: 一次解析后可供同层多个视频判定.

    逐视频各扫一遍同层子项是 O(视频数 × 子项数) 次解析, 平铺目录下退化为二次; 建索引后每个视频
    只解析自己. 扩展名必须只传字幕: 同名比对会剥掉尾段, 传入媒体扩展名会把同名的 ``1080p`` 正片
    当成字幕.
    """

    def __init__(self, sibling_names: Iterable[str], subtitle_extensions: Collection[str]) -> None:
        candidates = {f".{ext.lower().lstrip('.')}" for ext in subtitle_extensions}
        self._by_number: dict[str, list[_SubtitleKey]] = {}
        self._unnumbered: list[_SubtitleKey] = []
        if not candidates:
            return
        for name in sibling_names:
            if f".{name.rsplit('.', 1)[-1].casefold()}" not in candidates:
                continue
            key = _subtitle_key(name)
            if key.number is None:
                self._unnumbered.append(key)
            else:
                self._by_number.setdefault(key.number, []).append(key)

    def find(self, video: str | Path) -> list[str]:
        """与 ``video`` 关联的字幕名, 保持建索引时的顺序. 与视频同名的子项不算.

        传路径时直接父目录的 ``CDn`` / ``PARTn`` 参与分集判定, 传纯文件名时只认文件名上的标记.
        """
        name = Path(video).name
        info = parse_file_info(text=name)
        pool = self._by_number.get(info.number.casefold(), []) if info.number is not None else self._unnumbered
        stem = subtitle_stem(name)
        cd = _video_cd(video)
        return [key.name for key in pool if key.name.casefold() != name.casefold() and _matched(info, stem, cd, key)]


def has_subtitle_in_dir(video: str | Path, sibling_names: Iterable[str], subtitle_extensions: Collection[str]) -> bool:
    """``sibling_names`` 中是否有 ``video`` 的关联字幕.

    中字标记与整理时的字幕配对共用同一套判定, 后者用 ``SubtitleIndex`` 复用同一次解析.
    """
    return bool(SubtitleIndex(sibling_names, subtitle_extensions).find(video))


def extract_number(text: str, escape_strings: list[str] | None = None) -> str | None:
    """未命中返回 None, 不能把原文冒充番号."""
    return parse_file_info(text=text, escape_strings=escape_strings).number


def infer_content_type(number: str, file_path: str | None = None) -> ContentType:
    """有挂载文件按路径, 否则按番号; 未命中已知形态则欧美."""
    return parse_file_info(file_path, text=number).content_type


def detect_cd(filename: str | Path) -> int | None:
    """只解析文件名上的分集, 不依据目录."""
    return parse_file_info(text=str(filename)).cd


def split_number(number: str) -> tuple[str, str]:
    """番号 → (前缀, 去掉前缀与紧随分隔符后的剩余段)."""
    prefix = parse_file_info(text=number).prefix
    if not prefix:
        return "", ""
    upper = number.upper()
    head = prefix.upper()
    idx = 0 if upper.startswith(head) else upper.find(head)
    if idx < 0:
        return prefix, ""
    return prefix, number[idx + len(prefix) :].lstrip("-_. ")


def is_uncensored(number: str) -> bool:
    return infer_content_type(number) == ContentType.UNCENSORED


def is_amateur(number: str) -> bool:
    return infer_content_type(number) == ContentType.AMATEUR


# 站点 genre 的惯用写法, 判定要求整体相等: 含 VR 字样的其它标签 (VRっぽい / 8K VR) 不命中.
VR_TAGS = frozenset({"vr", "vr専用", "8kvr", "ハイクオリティvr", "vr専用作品", "vr作品"})


def is_vr(tags: Iterable[str]) -> bool:
    """VR 判定只依据标签. 番号里的 VR 混在厂商前缀里 (MDVR-123 是 VR, SVR-123 不是), 故不按番号判定.

    站点不给 VR 标签时判定为否: 漏标可接受, 误标不可接受. 读取侧 ``Metadata.vr`` 与列表筛选共用本函数与 ``VR_TAGS``.
    """
    return any(tag.strip().casefold() in VR_TAGS for tag in tags)


def file_phase_from_path(path: str | Path) -> FilePhase:
    """入库相位只取路径能给出的部分: 外挂字幕命中不在路径里, 由 MediaFile 各自的列承载."""
    info = parse_file_info(path)
    return FilePhase(
        mosaic=info.mosaic,
        has_subtitle=info.has_subtitle_in_name,
        definition=info.definition,
    )


def shows_uncensored(mosaic: Mosaic | None, content_type: ContentType | None) -> bool:
    """无码: 条目类型为无码 (HEYZO 等不必带文件名无码标记), 或这一份文件带无码标记.

    ``content_type`` 为 None 时只看这一份文件 (未绑定条目的文件):
    """
    return mosaic is Mosaic.UNCENSORED or content_type is ContentType.UNCENSORED


def mosaic_nature(mosaic: Mosaic | None, content_type: ContentType | None) -> MosaicNature | None:
    """马赛克性质: 标记优先, 没命中时继承条目类型的有码 / 无码, 其余类型为空."""
    if mosaic is not None:
        return MosaicNature(mosaic)
    if content_type is ContentType.CENSORED:
        return MosaicNature.CENSORED
    if content_type is ContentType.UNCENSORED:
        return MosaicNature.UNCENSORED
    return None


def max_definition(values: Iterable[str | None]) -> str | None:
    """按 DEFINITION_VALUES 顺序取最高档; 未知值忽略."""
    rank = {name: index for index, name in enumerate(DEFINITION_VALUES)}
    best: str | None = None
    best_rank = len(DEFINITION_VALUES)
    for value in values:
        if value is None:
            continue
        current = rank.get(value)
        if current is not None and current < best_rank:
            best = value
            best_rank = current
    return best


def summarize_file_phases(phases: Iterable[FilePhase], content_type: ContentType) -> FilePhaseSummary:
    """``content_type`` 是条目类型: 有码取类型为有码, 无码取类型为无码或任一文件带无码标记; 其余按「任一文件具备」聚合."""
    items = list(phases)
    mosaic_present = {phase["mosaic"] for phase in items if phase["mosaic"] is not None}
    return FilePhaseSummary(
        has_subtitle=any(phase["has_subtitle"] for phase in items),
        censored=content_type is ContentType.CENSORED,
        uncensored=content_type is ContentType.UNCENSORED or Mosaic.UNCENSORED in mosaic_present,
        mosaics=tuple(mosaic for mosaic in MOSAIC_VALUES if mosaic in mosaic_present),
        definition=max_definition(phase["definition"] for phase in items),
    )


# ---------------------------------------------------------------------------
# Identify number + type
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Prepared:
    """同一输入的三个加工阶段.

    escaped: 只去掉分辨率/用户逃逸串. 国产 MD 必须用此阶段 — 再剥尾部盘符会把 MD0165-1 的 -1 删除.
    dated: 再剥 CD/中字尾符, 日期还在. 欧美 studio.YY.MM.DD 使用此阶段.
    catalog: 再剥日期并归一 FC2. 其余番号规则使用此阶段.
    """

    escaped: str
    dated: str
    catalog: str


def _prepare(basename: str, escape_strings: list[str]) -> _Prepared:
    real_name = basename.strip() + "."
    escaped = _remove_escape_strings(real_name, escape_strings) + "."
    dated = (
        escaped.replace("-C.", ".")
        .replace(".PART", "-CD")
        .replace("-PART", "-CD")
        .replace(" EP.", ".EP")
        .replace("-CD-", "")
    )
    dated = re.sub(r"[-_ .]CD\d{1,2}", "", dated)
    dated = re.sub(r"[-_ .][A-Z0-9]\.$", "", dated)
    dated = dated.replace(" ", "-").strip("-_. ")
    catalog = re.sub(r"\d{4}[-_.]\d{1,2}[-_.]\d{1,2}", "", dated)
    catalog = re.sub(r"[-\[]\d{2}[-_.]\d{2}[-_.]\d{2}]?", "", catalog)
    catalog = (
        catalog.replace("FC2-PPV", "FC2-").replace("FC2PPV", "FC2-").replace("--", "-").replace("GACHIPPV", "GACHI")
    )
    return _Prepared(escaped=escaped, dated=dated, catalog=catalog)


def _platform_title(text: str) -> str:
    """平台命名里去掉尾部日期与分辨率, 剩下的作番号: TPDB 按作品名检索, 留着日期会一条也命中不了."""
    value = re.sub(r"\s*[\[(（【]\s*\d{2}[-_.]\d{2}[-_.]\d{2,4}\s*[\])）】]", "", text)
    value = re.sub(r"\s+\d{3,4}[pP]\b", "", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip(" -_.")


def _remove_escape_strings(filename: str, escape_strings: list[str]) -> str:
    upper = filename.upper()
    for string in escape_strings:
        if string:
            upper = upper.replace(string.upper(), "")
    for marker in _ESCAPE_MARKERS:
        upper = re.sub(rf"[-_ .\[]{marker}[-_ .\]]", "-", upper)
    return upper.replace("--", "-").strip("-_ .")


def _identify(
    stem: str,
    dirs: tuple[str, ...],
    escape: list[str],
    *,
    fallback: bool,
) -> tuple[str | None, ContentType]:
    """文件名 → 父目录 (目录不用过宽拼接) → 可选的文件名回退."""
    if found := _match(stem, escape, generic=True):
        return found
    for name in reversed(dirs):
        if found := _match(name, escape, generic=False):
            return found
    if not fallback:
        return None, ContentType.WESTERN
    return _fallback(stem, escape)


def _match(basename: str, escape_strings: list[str], *, generic: bool) -> tuple[str, ContentType] | None:
    """命中已知形态则 (番号, 类型), 否则 None. 不含文件名回退."""
    # 订阅平台命名优先: 这类文件名里的字母数字段会被更宽的规则误当成番号
    # (of.2024.xxx → OF-2024 还被判成有码), 而它们的真正身份就是作品名.
    if platform := _PLATFORM_TAG.match(basename):
        title = _platform_title(basename[platform.end() :])
        if title:
            return title, ContentType.WESTERN
    if _ONLYFANS_PREFIX.match(basename):
        title = _platform_title(_ONLYFANS_PREFIX.sub("", basename))
        if title:
            return title, ContentType.WESTERN

    t = _prepare(basename, escape_strings)
    c, escaped, dated = t.catalog, t.escaped, t.dated

    if "MYWIFE" in c and re.search(r"NO\.\d*", c):
        return f"Mywife No.{re.findall(r'NO\.(\d*)', c)[0]}", ContentType.CENSORED
    if m := re.search(r"CW3D2D?BD-?\d{2,}", c):
        return m.group(), _type_of_catalog_id(m.group())
    if m := re.search(r"MMR-?[A-Z]{2,}-?\d+[A-Z]*", c):
        number = m.group().replace("MMR-", "MMR")
        return number, _type_of_catalog_id(number)
    # 国产 MD 必须用 escaped: catalog 会删除 MD0165-1 的 -1.
    if (m := re.search(r"([^A-Z]|^)(MD[A-Z-]*\d{4,}(-\d)?)", escaped)) and "MDVR" not in escaped:
        return m.group(2), ContentType.CHINESE
    # 欧美日期号用 dated (日期尚未剥除).
    if _WESTERN_PROBE.findall(dated):
        result = _WESTERN_PARSE.findall(dated)
        if result:
            short_name = result[0][0].strip("-").lower()
            full_name: str = _WESTERN_NAMES.get(short_name) or short_name
            number = (
                full_name.lower().replace("-", "").replace(".", "") + "." + result[0][1].replace("-", ".")
            ).capitalize()
            return number, ContentType.WESTERN
    # 其余规则用 catalog.
    if m := re.search(r"XXX-AV-\d{4,}", c):
        return m.group(), ContentType.UNCENSORED
    if m := re.search(r"MKY-[A-Z]+-\d{3,}", c):
        return m.group(), ContentType.CHINESE
    if "FC2" in c:
        fc2 = c.replace("PPV", "").replace("_", "-").replace("--", "-")
        if m := re.search(r"FC2-\d{5,}", fc2):
            return m.group(), ContentType.FC2
        if m := re.search(r"FC2\d{5,}", fc2):
            return m.group().replace("FC2", "FC2-"), ContentType.FC2
    if "HEYZO" in c:
        hz = c.replace("_", "-").replace("--", "-")
        if m := re.search(r"HEYZO-\d{3,}", hz):
            return m.group(), ContentType.UNCENSORED
        if m := re.search(r"HEYZO\d{3,}", hz):
            return m.group().replace("HEYZO", "HEYZO-"), ContentType.UNCENSORED
    # heydouga 番号由系列号与作品号两段组成 (heydouga-4037-1002); 通用的字母前缀规则只取到第一段.
    if "HEYDOUGA" in c:
        hd = re.sub(r"[-_. ]+", "-", c)
        if m := re.search(r"HEYDOUGA-?(\d{2,4})-(\d{1,4})", hd):
            return f"HEYDOUGA-{m[1]}-{m[2]}", ContentType.UNCENSORED
    if m := re.search(r"(H4610|C0930|H0930)-[A-Z]+\d{3,}", c):
        return m.group(), ContentType.UNCENSORED
    # kin8 归欧美链 (theporndb 为第一源); 该类型表示路由归属, 与马赛克标记正交.
    if m := re.search(r"KIN8(TENGOKU)?-?\d{3,}", c):
        return m.group().replace("TENGOKU", "-").replace("--", "-"), ContentType.WESTERN
    if (m := re.search(r"S2M[BD]*-\d{3,}", c)) or (m := re.search(r"MCB3D[BD]*-\d{2,}", c)):
        return m.group(), ContentType.UNCENSORED
    if m := _TMA_NUMBER.search(c):
        # T28 / T38 等: DMM 连写 Txx00nnn → Txx-nnn; 已有短横线则原样.
        return re.sub(r"T(\d{2})00", r"T\1-", m.group()), ContentType.CENSORED
    if m := re.search(r"TH101-\d{3,}-\d{5,}", c):
        return m.group().lower(), ContentType.UNCENSORED
    if m := _DMM_CONCAT.search(c):
        number = f"{m[1]}-{m[2]}"
        return number, _type_of_catalog_id(number)
    # 素人形态与字母前缀番号可能同时命中; 取起点更靠前者, 避免标题描述里的素人形态抢走更靠前的标准番号.
    amateur = re.search(r"\d{2,}[A-Z]{2,}-\d{2,}[A-Z]?", c)
    catalog = _CATALOG_NUMBER.search(c)
    if amateur is not None and (catalog is None or amateur.start() < catalog.start()):
        return amateur.group(), ContentType.AMATEUR
    if catalog is not None:
        file_number = catalog.group()
        for label, digits in SUREN_LABELS.items():
            if file_number.startswith(label):
                file_number = f"{digits}{file_number}"
                break
        return file_number, _type_of_catalog_id(file_number)
    if m := _SIX_DIGIT_CATALOG.search(c):
        # 六位数字 + 短横线或下划线 + 序号 (010115-001 / 010115_001 是两部). 短于六位的数字号不命中.
        return m.group(), ContentType.UNCENSORED
    # 前缀内含数字的番号按整段提取; 类型仍由分类器查表判定, 未收录前缀维持原结果.
    if m := _DIGIT_PREFIX_CATALOG.search(c):
        return m.group(), _type_of_catalog_id(m.group())
    # 过宽回退仅对文件名 (generic); 目录匹配不进入.
    if generic and (
        (m := re.search(r"[A-Z]+-[A-Z]\d+", c))
        or (m := re.search(r"\d{2,}[-_]\d{2,}", c))
        or (m := re.search(r"\d{3,}-[A-Z]{3,}", c))
    ):
        return m.group(), _type_of_catalog_id(m.group())
    # 東京熱番号分 n / k 两系 (K1363), 两系都是无码.
    if m := re.search(r"([^A-Z]|^)([NK]\d{4})(\D|$)", c):
        return m.group(2).lower(), ContentType.UNCENSORED
    if m := re.search(r"H_\d{3,}([A-Z]{2,})(\d{2,})", c):
        number = f"{m[1]}-{m[2]}"
        return number, _type_of_catalog_id(number)
    if generic and (m := re.findall(r"([A-Z]{3,}).*?(\d{2,})", c)):
        number = f"{m[0][0]}-{m[0][1]}"
        return number, _type_of_catalog_id(number)
    if generic and (m := re.findall(r"([A-Z]{2,}).*?(\d{3,})", c)):
        number = f"{m[0][0]}-{m[0][1]}"
        return number, _type_of_catalog_id(number)
    return None


def _fallback(stem: str, escape: list[str]) -> tuple[str, ContentType]:
    """路径仍未命中: FC2/HEYZO 关键字视为该族, 否则清理后的原文 + 欧美."""
    t = _prepare(stem, escape)
    if "FC2" in t.catalog:
        return t.catalog.replace("PPV", "").replace("_", "-").replace("--", "-"), ContentType.FC2
    if "HEYZO" in t.catalog:
        return t.catalog.replace("_", "-").replace("--", "-"), ContentType.UNCENSORED
    temp_name = re.sub(r"[【(（\[].+?[]）)】]", "", t.escaped).strip("@. ")
    temp_name = unicodedata.normalize("NFC", temp_name)
    with contextlib.suppress(Exception):
        temp_name = temp_name.encode("cp932").decode("shift_jis")
    result = temp_name.strip("-_. ")
    if result.startswith("FC-"):
        return result.replace("FC-", "FC2-"), ContentType.FC2
    return result, ContentType.WESTERN


def _type_of_catalog_id(number: str) -> ContentType:
    if re.fullmatch(r"\d{6}[-_]\d{2,4}", number):
        return ContentType.UNCENSORED
    if re.match(r"n\d{4}", number) or re.search(r"[^.]+\.\d{2}\.\d{2}\.\d{2}", number):
        return ContentType.UNCENSORED
    upper = number.upper()
    if any(upper.startswith(prefix.upper()) for prefix in _UNCENSORED_PREFIXES):
        return ContentType.UNCENSORED
    if any(upper.startswith(prefix.upper()) for prefix in _CENSORED_PREFIXES):
        return ContentType.CENSORED
    if "SIRO" in upper or re.search(r"\d{3,}[A-Z]+-\d{2}", upper):
        return ContentType.AMATEUR
    if any(upper.startswith(label.upper()) for label in SUREN_LABELS):
        return ContentType.AMATEUR
    if re.search(r"([^A-Z]|^)MD[A-Z-]*\d{4,}", upper) and "MDVR" not in upper:
        return ContentType.CHINESE
    if re.search(r"MKY-[A-Z]+-\d{3,}", upper):
        return ContentType.CHINESE
    if _CATALOG_NUMBER.search(upper):
        return ContentType.CENSORED
    return ContentType.WESTERN


def _prefix(number: str) -> str:
    upper = number.upper()
    # 片商名与番号的片商段同口径: 可含 "." 与成对括号, 否则 21SexturyVideo(Pulse) 只取到半截.
    if m := re.search(r"([A-Za-z0-9-.()]{3,})[-_. ]\d{2}\.\d{2}\.\d{2}", number):
        return m[1].upper()
    if m := re.match(r"(T\d{2})", upper):
        return m[1]
    for prefix in ("FC2", "MYWIFE", "KIN8", "S2M", "TH101", "XXX-AV"):
        if upper.startswith(prefix):
            return prefix
    if m := re.search(r"(MKY-[A-Z]+)-\d{3,}", upper):
        return m[1]
    if m := re.search(r"(H4610|C0930|H0930)", upper):
        return m[1]
    # 前缀内含数字时取整段作前缀 (R18-292 → R18); 下方的通用规则只取首个字母段.
    if m := re.match(r"([A-Z]{1,4}\d{1,3})[-_. ]", upper):
        return m[1]
    if m := re.search(r"(\d*[A-Za-z]+)\d*", number):
        return m[1].upper()
    return number.upper()


# ---------------------------------------------------------------------------
# Path keywords + file phase
# ---------------------------------------------------------------------------


def _dir_names(path: Path) -> tuple[str, ...]:
    return tuple(p for p in path.parent.parts if p not in _ROOT_PARTS)


def _classify_from_path(stem: str, dir_names: tuple[str, ...]) -> ContentType | None:
    """getchu 整段相等; 里番/裏番/欧美必须段首, 避免 这里番号 / 非欧美."""
    for name in (stem, *dir_names):
        if name.lower() == "getchu":
            return ContentType.HENTAI
        if name.startswith(("里番", "裏番")):
            return ContentType.HENTAI
        if name.startswith("欧美"):
            return ContentType.WESTERN
    return None


def _detect_cd(basename: str) -> int | None:
    if m := re.search(r"[-_.]CD(\d{1,2})", basename):
        return int(m[1])
    if m := re.search(r"[-_.]PART(\d{1,2})", basename):
        return int(m[1])
    if m := re.search(r"-([AB])(?:\.|$)", basename):
        return ord(m[1]) - ord("A") + 1
    without_modifiers = basename
    while m := re.search(r"[-_.]([^-_.]+)$", without_modifiers):
        if not _is_cd_modifier(m[1]):
            break
        without_modifiers = without_modifiers[: m.start()]
    # 日期尾段的末段可以是单数字, 剥掉尾标后也不能当作分集.
    if (m := re.search(r"-([1-9])$", without_modifiers)) and not re.search(
        r"(?<!\d)\d{4}[-_.]\d{1,2}[-_.]\d{1,2}$", without_modifiers
    ):
        return int(m[1])
    return None


def _is_cd_modifier(token: str) -> bool:
    """token 是否为已识别的尾标 (中字 / 马赛克 / 分辨率 / 转码标记)."""
    return (
        token in _ESCAPE_MARKERS
        or _detect_subtitle(f"-{token}")
        or _detect_mosaic(f"-{token}") is not None
        or _detect_definition(f"-{token}") is not None
    )


def _detect_cd_from_parent(parent: str) -> int | None:
    m = _CD_DIR.fullmatch(parent.strip())
    if m is None:
        return None
    n = int(m[1])
    return n if n >= 1 else None


def _detect_subtitle(basename: str) -> bool:
    if re.search(r"-U?C(?![A-Z0-9])", basename):
        return True
    return bool(re.search(r"[字幕中文]", basename))


def _detect_mosaic(basename: str) -> Mosaic | None:
    """basename 已大写. 多标记优先级见 docs/dev/data-model.md."""
    if (
        re.search(r"破解|克破|CRACKED", basename)
        or re.search(r"-U(C)?(?![A-Z0-9])", basename)
        or re.search(r"[-_]LTX(?![A-Z0-9])", basename)
        or re.search(r"(?<![A-Z0-9])RESTORED(?![A-Z0-9])", basename)
    ):
        return Mosaic.CRACKED
    if re.search(r"流出|LEAKED", basename):
        return Mosaic.LEAKED
    if re.search(r"無碼|无码|UNCENSORED", basename):
        return Mosaic.UNCENSORED
    return None


def _detect_mosaic_from_dirs(dir_names: tuple[str, ...]) -> Mosaic | None:
    for name in reversed(dir_names):
        token = name.strip().strip(_DIR_BRACKET_STRIP).casefold()
        if token in _MOSAIC_DIR_TOKENS:
            return _MOSAIC_DIR_TOKENS[token]
    return None


def _normalize_markers(text: str) -> str:
    return re.sub(r"_|[^\x00-\x7F]", ".", text)


def _detect_definition(basename: str) -> str | None:
    normalized = _normalize_markers(basename)
    for value, pattern in _DEFINITION_MARKERS:
        if pattern.search(normalized):
            return value
    return None
