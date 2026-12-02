from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from ..app.bootstrap import start_app
from ..presets.schema import annotate_preset_refs
from ..version import get_version
from .middleware import CORSPolicyMiddleware, LoggingMiddleware, TokenAuthMiddleware
from .routes import router
from .spa import mount_spa

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from fastapi.routing import APIRoute


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """进程编排在 ``amane.app.bootstrap``; 此处把 ``AppSession.runtime`` 写入 ``app.state``, 退出时 ``aclose``."""
    session = await start_app()
    app.state.runtime = session.runtime
    try:
        yield
    finally:
        await session.aclose()


def generate_operation_id(route: APIRoute) -> str:
    """使用路由函数名, 避免 FastAPI 默认的冗长 operation ID."""
    return route.name


class AmaneAPI(FastAPI):
    """在 schema 出口补引用标记, 使文档、OpenAPI 导出与客户端生成看到同一份结构."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            self.openapi_schema = get_openapi(
                title=self.title,
                version=self.version,
                openapi_version=self.openapi_version,
                description=self.description,
                routes=self.routes,
            )
            annotate_preset_refs(self.openapi_schema)
        return self.openapi_schema


def create_app() -> FastAPI:
    # 文档与 schema 都放在 /api 下, 从而复用同一道 token 校验 (中间件只拦 /api/*):
    # 它们完整暴露接口结构, 不该对匿名开放. 不再提供根级 /openapi.json 与 /redoc.
    # 顶层路径也会让 SPA catch-all 抢走, 放 /api 下顺带避开.
    app = AmaneAPI(
        title="Amane API",
        version=get_version(),
        docs_url="/api/docs",
        openapi_url="/api/docs/openapi.json",
        redoc_url=None,
        # 不用 OAuth, 关掉它默认在根级注册的 /docs/oauth2-redirect (那条不受 /api 校验).
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
        generate_unique_id_function=generate_operation_id,
    )

    app.state.exit_code = 0
    app.state.server = None
    app.include_router(router)
    mount_spa(app)  # 必须在 API 路由之后, 以免 catch-all 覆盖 API
    app.add_middleware(TokenAuthMiddleware)
    # token 关闭时不放开跨源, 见 CORSPolicyMiddleware
    app.add_middleware(CORSPolicyMiddleware)
    # 最后注册 LoggingMiddleware, 使其位于最外层, 才能记录内层自定义中间件的异常
    app.add_middleware(LoggingMiddleware)
    return app
