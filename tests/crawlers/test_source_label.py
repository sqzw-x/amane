"""airav 与 iqqtv 共用的来源名解析与比对."""

from __future__ import annotations

import pytest

from amane.crawlers.sites.source_label import matches_source_number, split_source_label

_SPLIT_CASES: list[tuple[str, tuple[str | None, str]]] = [
    ("caribbeancom_051318-665", ("caribbeancom", "051318-665")),
    ("caribbeancom051318-665", ("caribbeancom", "051318-665")),
    ("caribbeancom-121723-001", ("caribbeancom", "121723-001")),
    ("_1pondo_050815_076", ("1pondo", "050815_076")),
    ("1pondo_050815_076", ("1pondo", "050815_076")),
    ("10musume_061126_01", ("10musume", "061126_01")),
    ("PACOPACOMAMA_062320_320", ("pacopacomama", "062320_320")),
    ("HEYZO-3607", (None, "HEYZO-3607")),
    ("111026_001", (None, "111026_001")),
    ("1pondo_", (None, "1pondo_")),
    ("caribbeancom", (None, "caribbeancom")),
    ("caribbeancom-abc", (None, "caribbeancom-abc")),
]


@pytest.mark.parametrize(("value", "expected"), _SPLIT_CASES)
def test_split_source_label(value: str, expected: tuple[str | None, str]) -> None:
    assert split_source_label(value) == expected


_MATCH_CASES: list[tuple[str, str, bool]] = [
    ("caribbeancom121723-001", "121723-001", True),
    ("caribbeancom_121723-001", "caribbeancom121723-001", True),
    ("_1pondo_050815_076", "050815_076", True),
    ("1pondo_050815_076", "_1pondo_050815_076", True),
    ("10musume_061126_01", "10musume_061126_01", True),
    ("pacopacomama_062320_320", "062320_320", True),
    ("HEYZO-3607", "HEYZO-3607", True),
    ("SSIS-497", "SSIS-497", True),
    ("caribbeancom121723-001", "1pondo_121723-001", False),
    ("10musume_061126_01", "pacopacomama_061126_01", False),
    ("caribbeancom121723-001", "121723_001", False),
    ("121723-001", "caribbeancom121723-001", False),
    ("111026_001", "111026-001", False),
]


@pytest.mark.parametrize(("found", "query", "expected"), _MATCH_CASES)
def test_matches_source_number(found: str, query: str, expected: bool) -> None:
    assert matches_source_number(found, query) is expected
