"""配置写入时的浏览器后端可用性检查: 只针对本次改动后生效的后端选择, 加载配置不经过这里."""

from ...config import HotSettings
from ...enums import BrowserBackendName
from ...net.backends import backend_unavailable_reason


def unavailable_browser_reasons(before: HotSettings, after: HotSettings) -> list[str]:
    """本次改动涉及的浏览器后端中, 当前环境不可用的原因; 未改动的选择不检查.

    改 ``bsk_path`` 会使正在使用 bsk 的全局后端与来源级覆盖重新检查.
    """
    old_browser = before.network.browser
    new_browser = after.network.browser
    bsk_path_changed = new_browser.bsk_path != old_browser.bsk_path
    reasons: list[str] = []

    def check(backend: BrowserBackendName | None, *, changed: bool) -> None:
        if not changed and (backend is not BrowserBackendName.BSK or not bsk_path_changed):
            return
        reason = backend_unavailable_reason(backend, bsk_path=new_browser.bsk_path)
        if reason is not None:
            reasons.append(reason)

    check(new_browser.backend, changed=new_browser.backend != old_browser.backend)
    old_sites = before.scraping.site_config
    for site, config in after.scraping.site_config.items():
        old = old_sites.get(site)
        old_override = None if old is None else old.browser_backend
        check(config.browser_backend, changed=config.browser_backend != old_override)
    return list(dict.fromkeys(reasons))
