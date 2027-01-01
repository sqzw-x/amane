"""配置写入时的浏览器后端可用性判断: 只检查本次改动后生效的后端选择."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from amane.api.support.browser_validation import unavailable_browser_reasons
from amane.config import HotSettings
from amane.net import backends

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(
            lambda tmp: (
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
            ),
            None,
            id="unchanged-unavailable",
        ),
        pytest.param(
            lambda tmp: (
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
                {"network": {"browser": {"backend": "off"}}},
            ),
            None,
            id="switching-to-off-allowed",
        ),
        pytest.param(
            lambda tmp: (
                {"network": {"browser": {"backend": "off"}}},
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
            ),
            "未找到 bsk CLI",
            id="changed-global-bsk-missing",
        ),
        pytest.param(
            lambda tmp: (
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "bsk")}}},
                {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
            ),
            "未找到 bsk CLI",
            id="changed-bsk-path-rechecks-selected-bsk",
        ),
        pytest.param(
            lambda tmp: (
                {},
                {"scraping": {"site_config": {"javbus": {"browser_backend": "patchright"}}}},
            ),
            "未包含 patchright",
            id="changed-site-override-module-missing",
        ),
        pytest.param(
            lambda tmp: (
                {
                    "network": {"browser": {"backend": "off", "bsk_path": str(tmp / "bsk")}},
                    "scraping": {"site_config": {"javbus": {"browser_backend": "bsk"}}},
                },
                {
                    "network": {"browser": {"backend": "off", "bsk_path": str(tmp / "absent")}},
                    "scraping": {"site_config": {"javbus": {"browser_backend": "bsk"}}},
                },
            ),
            "未找到 bsk CLI",
            id="changed-bsk-path-rechecks-unchanged-site-override",
        ),
        pytest.param(
            lambda tmp: (
                {"scraping": {"site_config": {"javbus": {"browser_backend": "bsk"}}}},
                {},
            ),
            None,
            id="clearing-site-override-allowed",
        ),
    ],
)
def test_unavailable_browser_reasons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], tuple[dict[str, object], dict[str, object]]],
    expected: str | None,
) -> None:
    monkeypatch.setattr(backends, "module_available", lambda module: False)
    monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)
    (tmp_path / "bsk").write_text("", encoding="utf-8")
    before, after = build(tmp_path)

    reasons = unavailable_browser_reasons(HotSettings.model_validate(before), HotSettings.model_validate(after))

    if expected is None:
        assert reasons == []
    else:
        assert len(reasons) == 1
        assert expected in reasons[0]
