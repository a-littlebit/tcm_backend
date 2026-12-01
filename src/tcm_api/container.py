"""进程级单例：长生命周期对象只在这里创建。

新模块（用户、病历）往这里加字段即可，不要各自去 new 连接或加载模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tcm_agent.session import SessionStore
from tcm_inference.graph.subgraph import SubgraphExplorer
from tcm_inference.steps.base import Deps

from .config import ApiSettings
from .db import AppDB
from .llm_config import LLMConfigService
from .modules.agent.runs import RunHub

_AUTO = object()


def _build_repo(core):
    """按 ``TCM_GRAPH_BACKEND`` 选知识后端。

    ``memory`` 直接读发布包，不连 Neo4j：2C2G 单机部署省掉 JVM 与导图步骤，
    代价是图预览接口不可用（子图探索需要真实图）。辨证、召回、安全都只走
    ``KnowledgeRepository`` 接口，两种实现等价。
    """
    if str(core.graph_backend).strip().lower() == "memory":
        from tcm_inference.graph.memory import InMemoryRepository

        return InMemoryRepository(core.bundle_dir)

    from tcm_inference.graph.neo4j_repo import Neo4jRepository

    return Neo4jRepository(core)



@dataclass
class Container:
    settings: ApiSettings
    deps: Deps
    store: SessionStore
    db: AppDB
    hub: RunHub
    llm: Any = None
    graph_explorer: Any = None
    llm_config: Any = None

    @classmethod
    def build(cls, settings: ApiSettings | None = None, *, llm=_AUTO) -> "Container":
        """生产装配：Neo4j + ONNX + 真实 LLM；缺 LLM 时降级为 None（接口返回 503）。"""
        settings = settings or ApiSettings()
        settings.ensure_dirs()

        from tcm_inference.bundle import load_bundle
        from tcm_inference.config import Settings
        from tcm_inference.llm.chat import LLMUnavailable, build_chat_model
        from tcm_inference.retrieval.ancient import AncientRetriever
        from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

        settings.require_jwt_secret()  # 未配置就起不来，不用随机密钥兜底

        core = Settings()
        repo = _build_repo(core)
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
            env_model=core.llm_model,
            env_base_url=core.llm_base_url,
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
        jwt_secret: str = "test-secret-at-least-32-characters-long",
        env_model: str = "",
        env_base_url: str = "",
    ) -> "Container":
        """测试装配：仓储与 LLM 都由调用方给，不碰 Neo4j / 模型。

        ``jwt_secret`` 有默认值，测试不必读环境；传空串可验证「未配置即报错」。
        """
        settings = settings or ApiSettings()
        updates: dict = {}
        if data_dir is not None:
            updates["data_dir"] = Path(data_dir)
        if jwt_secret:
            updates["jwt_secret"] = jwt_secret
        if updates:
            settings = settings.model_copy(update=updates)
        settings.ensure_dirs()
        settings.require_jwt_secret()

        deps = Deps(repo=repo, embedder=embedder, llm=llm, ancient=ancient)
        db = AppDB(settings.app_db)
        db.migrate()
        llm_config = LLMConfigService(
            db, llm, env_model=env_model, env_base_url=env_base_url
        )
        store = SessionStore(
            deps, llm, db_path=settings.session_db, llm_for=llm_config.model_for
        )
        hub = RunHub(
            ttl_seconds=settings.run_ttl_seconds,
            max_events=settings.max_buffer_events,
        )
        raw_driver = getattr(deps.repo, "driver", None)
        explorer = SubgraphExplorer(raw_driver) if raw_driver is not None else None
        return cls(settings=settings, deps=deps, store=store, db=db, hub=hub,
                   llm=llm, graph_explorer=explorer, llm_config=llm_config)

    def close(self) -> None:
        self.hub.close()
        self.store.close()
        self.db.close()
        closer = getattr(self.deps.repo, "close", None)
        if callable(closer):
            closer()
