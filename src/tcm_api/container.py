"""进程级单例：长生命周期对象只在这里创建。

新模块（用户、病历）往这里加字段即可，不要各自去 new 连接或加载模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tcm_agent.session import SessionStore
from tcm_inference.steps.base import Deps

from .config import ApiSettings
from .db import AppDB
from .modules.agent.runs import RunHub

_AUTO = object()


@dataclass
class Container:
    settings: ApiSettings
    deps: Deps
    store: SessionStore
    db: AppDB
    hub: RunHub
    llm: Any = None

    @classmethod
    def build(cls, settings: ApiSettings | None = None, *, llm=_AUTO) -> "Container":
        """生产装配：Neo4j + ONNX + 真实 LLM；缺 LLM 时降级为 None（接口返回 503）。"""
        settings = settings or ApiSettings()
        settings.ensure_dirs()

        from tcm_inference.bundle import load_bundle
        from tcm_inference.config import Settings
        from tcm_inference.graph.neo4j_repo import Neo4jRepository
        from tcm_inference.llm.chat import LLMUnavailable, build_chat_model
        from tcm_inference.retrieval.ancient import AncientRetriever
        from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

        core = Settings()
        repo = Neo4jRepository(core)
        embedder = OnnxEmbeddings(Path(core.artifact_dir) / "bge-small-zh-v1.5")
        ancient = AncientRetriever(
            load_bundle(core.bundle_dir), core.artifact_dir, embedder
        )
        if llm is _AUTO:
            try:
                llm = build_chat_model(core)
            except LLMUnavailable:
                llm = None
        return cls.build_for_tests(
            repo=repo,
            embedder=embedder,
            ancient=ancient,
            llm=llm,
            settings=settings,
        )

    @classmethod
    def build_for_tests(
        cls,
        *,
        repo: Any,
        embedder: Any = None,
        ancient: Any = None,
        llm: Any = None,
        settings: ApiSettings | None = None,
        data_dir: str | Path | None = None,
    ) -> "Container":
        """测试装配：仓储与 LLM 都由调用方给，不碰 Neo4j / 模型。"""
        settings = settings or ApiSettings()
        if data_dir is not None:
            settings = settings.model_copy(update={"data_dir": Path(data_dir)})
        settings.ensure_dirs()

        deps = Deps(repo=repo, embedder=embedder, llm=llm, ancient=ancient)
        db = AppDB(settings.app_db)
        db.migrate()
        store = SessionStore(deps, llm, db_path=settings.session_db)
        hub = RunHub(
            ttl_seconds=settings.run_ttl_seconds,
            max_events=settings.max_buffer_events,
        )
        return cls(settings=settings, deps=deps, store=store, db=db, hub=hub, llm=llm)

    def close(self) -> None:
        self.hub.close()
        self.store.close()
        self.db.close()
        closer = getattr(self.deps.repo, "close", None)
        if callable(closer):
            closer()
