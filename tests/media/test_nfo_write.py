"""测试 NFO 附属文件生成"""

import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

import pytest

from amane.db.models import Metadata
from amane.media import write_nfo

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def metadata() -> Metadata:
    return Metadata(
        number="MIDV-123",
        title="Test Title",
        actors=["Actor A", "Actor B"],
        studio="Studio X",
        release="2026-01-15",
        runtime=120,
        tags=["Drama", "Romance"],
        series="Series Y",
        scores={"javdb": 85.0},
        directors=["Director Z"],
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_has_required_fields(tmp_path: Path, metadata: Metadata):
    nfo_path = tmp_path / "MIDV-123.nfo"
    ok = await write_nfo(metadata, nfo_path)
    assert ok is True
    assert nfo_path.exists()
    content = nfo_path.read_text(encoding="utf-8")
    assert "<title>MIDV-123 Test Title</title>" in content
    assert "<num>MIDV-123</num>" in content
    assert "<actor>" in content
    assert "<name>Actor A</name>" in content
    assert "<studio>Studio X</studio>" in content
    assert "<genre>Drama</genre>" in content
    assert "<director>Director Z</director>" in content
    assert "<rating>85.00</rating>" in content
    # 项目没有影评人评分来源, 不写 <criticrating>.
    assert "<criticrating>" not in content
    # 系列使用规范嵌套: <set><name>…</name></set>
    assert "<series>Series Y</series>" in content
    assert "<set>" in content
    assert "<name>Series Y</name>" in content


@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_plot_is_plain_text(tmp_path: Path):
    """长文本按纯文本写出: 无 CDATA, HTML 转义, 非法字符剥离, 换行原样保留."""
    plot = "结尾 ]]> 之后 & <标签>\n\n第二段\x0b"
    nfo_path = tmp_path / "PLOT-1.nfo"

    assert await write_nfo(Metadata(number="PLOT-1", title="T", plot=plot), nfo_path) is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<![CDATA[" not in content
    assert "]]>" not in content
    assert "\x0b" not in content

    root = ET.fromstring(content)
    assert root.findtext("plot") == "结尾 ]]> 之后 & <标签>\n\n第二段"
    assert root.findtext("outline") == root.findtext("plot")


TITLE_CASES: list[tuple[str, str, str]] = [
    ("MIDV-123", "Test Title", "MIDV-123 Test Title"),
    # 来源标题自带番号前缀: 不再重复拼接, 番号统一为条目写法
    ("MIDV-123", "MIDV-123 Test Title", "MIDV-123 Test Title"),
    ("MIDV-123", "midv-123 Test Title", "MIDV-123 Test Title"),
    ("MIDV-123", "MIDV-123【限定】Test", "MIDV-123 【限定】Test"),
    ("MIDV-123", "MIDV-123", "MIDV-123"),
    ("MIDV-123", " MIDV-123   Test Title ", "MIDV-123 Test Title"),
    # 番号后紧跟字母数字: 不是该番号的前缀
    ("ABF-06", "ABF-062 別作品", "ABF-06 ABF-062 別作品"),
    # 清理后的标题仍要转义
    ("MIDV-123", "MIDV-123 A & B", "MIDV-123 A & B"),
]


@pytest.mark.parametrize(("number", "title", "expected"), TITLE_CASES)
@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_title_keeps_number_once(tmp_path: Path, number: str, title: str, expected: str) -> None:
    nfo_path = tmp_path / f"{number}.nfo"

    assert await write_nfo(Metadata(number=number, title=title), nfo_path) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [root.findtext(tag) for tag in ("title", "originaltitle", "sorttitle")] == [expected] * 3
