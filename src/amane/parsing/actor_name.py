"""演员名的纯文本处理: 拆分别名括号, 以及把名字收成落库取值.

落库语义见 ``db/repos/facet_helpers.py::clean_actor_names``.
"""

import itertools
import re

from ..utils.language import LETTER

_TRAILING_ALIAS_GROUP = re.compile(r"^(?P<name>.+?)\s*[（(]\s*(?P<aliases>[^（）()]*?)\s*[）)]$")
_ALIAS_SEPARATOR = re.compile(r"[,，、・]")
_WHITESPACE = re.compile(r"\s")

#: 无码条目在名字尾部加的站点注记: ``(無碼)`` / ``(无码)`` / ``(Uncensored)``, 全角与半角括号都认.
#: 允许重复, 归一因此幂等: 叠了两层注记的名字一次收干净.
_UNCENSORED_MARKER = re.compile(r"(?:\s*[(（]\s*(?:無碼|无码|uncensored)\s*[)）])+\s*$", re.IGNORECASE)

#: 东亚姓名的字符: 汉字与假名. 含这些字符的段按「姓 名」处理, 段内空白去掉.
#: 叠字符 ``々`` (U+3005) 与长音符 ``ー`` (U+30FC) 的类目是 Lm, 不在按句子级文本划定的汉字 / 假名区内,
#: 但它们出现在日文姓名里是常态, 因此单独列出.
_EAST_ASIAN_NAME_CHAR = re.compile(
    "[\u3005\u303b\u3040-\u30ff\u309d\u309e\u30fd\u30fe\u30fc\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9d]"
)


def strip_uncensored_marker(value: str) -> str:
    """去掉名字尾部的无码注记; 没有注记时原样返回. 叠了多层的一次去净."""
    return _UNCENSORED_MARKER.sub("", value)


def _starts_with_letter(segment: str) -> bool:
    """该段是否以字母开头; 数字与符号开头的段 (``2世``) 不当作拼音文字姓名的后半段."""
    return bool(segment) and LETTER.match(segment[0]) is not None


def _is_pinyin_segment(segment: str) -> bool:
    """该段是否完全由拼音文字构成: 有字母且不含汉字 / 假名.

    西里尔 / 希腊 / 韩文 / 泰文姓名与拉丁姓名一样用空格分隔名与姓, 因此判据是「非东亚的字母」而不是
    「拉丁字母」.
    """
    return bool(LETTER.search(segment)) and _EAST_ASIAN_NAME_CHAR.search(segment) is None


def _condense(value: str) -> str:
    """按空白切段, 只在拼音文字姓名的名与姓之间保留空格.

    东亚姓名写作「姓 名」, 空白是书写间隔, 去掉. 拼音文字姓名写作「名 姓」, 空格是分隔符, 去掉会粘连;
    判据取「前一段是拼音文字, 且后一段以字母开头」, 这样 ``Miu Aikawa 2世`` 只收掉 ``2世`` 前的空格,
    且对已经收过的结果保持不变 —— 归一是幂等的.
    """
    segments = [segment for segment in _WHITESPACE.split(value.strip()) if segment]
    if not segments:
        return ""
    parts = [segments[0]]
    for previous, segment in itertools.pairwise(segments):
        boundary = _is_pinyin_segment(previous) and _starts_with_letter(segment)
        parts.append((" " if boundary else "") + segment)
    return "".join(parts)


def normalize_actor_name(value: str) -> str:
    """演员名的落库取值: 去尾部注记, 再去掉姓名内部的空白.

    尾部括号里是别名, 由 ``split_actor_aliases`` 拆走. 只改括号前的姓名段, 括号本身与括号内的写法原样
    保留, 否则「相川 美羽 (Miu Aikawa)」会连拉丁别名一起收, 与不带括号的同一名字产出不同的展示名.

    不做 NFKC 折叠 —— 全角字符是名字本身的写法 (``公園女Ｌ``), 折叠会改掉用户看到的字面.
    """
    name = strip_uncensored_marker(value.strip())
    match = _TRAILING_ALIAS_GROUP.match(name)
    if match is None:
        return _condense(name)
    head = _condense(match.group("name"))
    return head + name[match.end("name") :]


def split_actor_aliases(name: str) -> tuple[str, list[str]]:
    """拆分 ``name(alias1, alias2)`` 形式的演员名 → ``(规范名, 别名列表)``.

    - 支持全角 ``（）`` / 半角 ``()`` 括号与 ``,`` ``，`` ``、`` ``・`` 分隔.
    - 多组括号从外向内逐个拆分 (``A（B）（C）`` → ``A`` + ``[B, C]``), 别名保源顺序.
    - 括号组为空、拆分后规范名为空、别名与最终规范名相同 → 丢弃; 括号不在尾部
      (如 ``A (B) C``) 不拆分.
    - 无括号时原样返回空别名.
    """
    canonical = (name or "").strip()
    groups: list[list[str]] = []
    while True:
        m = _TRAILING_ALIAS_GROUP.match(canonical)
        if m is None:
            break
        head = m.group("name").strip()
        inner = m.group("aliases").strip()
        if not head or not inner:
            break
        group: list[str] = []
        for alias in _ALIAS_SEPARATOR.split(inner):
            alias = alias.strip()
            if alias and alias not in group:
                group.append(alias)
        groups.append(group)
        canonical = head
    # 组从外向内提取, 反转恢复源顺序; 跨组与最终规范名重复的别名丢弃.
    aliases: list[str] = []
    for group in reversed(groups):
        for alias in group:
            if alias not in aliases:
                aliases.append(alias)
    return canonical, [a for a in aliases if a != canonical]
