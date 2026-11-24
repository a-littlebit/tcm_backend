"""应用装配：一行挂一个模块路由。

新模块只需要在 ``_routers()`` 里追加一项；容器、错误处理、健康检查都不必改。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from . import __version__
from .config import ApiSettings
from .container import Container
from .errors import install_handlers


def _routers() -> list:
    from .modules.agent.router import router as agent_router
    from .modules.advice.router import router as advice_router
    from .modules.auth.router import router as auth_router
    from .modules.graph.router import router as graph_router
    from .modules.ops.router import router as ops_router
    from .modules.patient.router import router as patient_router
    from .modules.review.router import router as review_router
    from .modules.constitution.router import router as constitution_router
    from .modules.scale.router import router as scale_router
    from .modules.user.router import router as user_router

    return [
        auth_router,
        user_router,
        patient_router,
        agent_router,
        graph_router,
        scale_router,
        constitution_router,
        review_router,
        advice_router,
        ops_router,
    ]


def create_app(
    settings: ApiSettings | None = None, container: Container | None = None
) -> FastAPI:
    """``container`` 为空时在 lifespan 里按环境变量装配（生产路径）；
    测试直接传入现成容器，不触发 Neo4j / 模型加载。"""
    resolved = settings or ApiSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.container is None:
            app.state.container = Container.build(resolved)
        try:
            yield
        finally:
            current = app.state.container
            if current is not None:
                current.close()
                app.state.container = None

    app = FastAPI(
        title="中医脾胃专病辅助诊疗 API",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.container = container
    install_handlers(app)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict:
        current = app.state.container
        repo = getattr(getattr(current, "deps", None), "repo", None)
        bundle = repo.bundle_version() if hasattr(repo, "bundle_version") else None
        return {
            "status": "ok",
            "version": __version__,
            "bundle_version": bundle,
            "llm": bool(getattr(current, "llm", None)),
        }

    for router in _routers():
        app.include_router(router)

    index = resolved.web_index
    if index is not None:
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles

        assets = Path(resolved.web_dir) / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            candidate = Path(resolved.web_dir) / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index)

    return app
