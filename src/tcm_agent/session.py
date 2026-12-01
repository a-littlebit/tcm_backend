"""会话装配：checkpointer、每会话锁、``respond`` 事件流。

一个会话 = 一个 ``thread_id`` = 一份 ``AgentState``。用户身份、会话列表、
鉴权都在 FastAPI 层，这里只认 ``session_id``。

**为什么图在同步模式下跑，却被包成异步生成器**：``SqliteSaver`` 只有同步实现
（异步版要换成 ``AsyncSqliteSaver`` + aiosqlite，且快照读取也会变成异步）。
推理链路本身全是同步的（ONNX 嵌入、Neo4j 查询、工具里的判据），放进线程池
执行反而更合适：不阻塞事件循环，checkpointer 也不必为异步重写。事件通过
``asyncio.Queue`` 桥回事件循环。
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from datetime import datetime, timezone
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError

from tcm_inference.domain.state import AuditEvent, SelectedFormula, Stage
from tcm_inference.steps import redflag as redflag_step
from tcm_inference.steps.base import Deps

from . import events
from .emr import EmrDocument
from .graph import MAX_TOOL_ROUNDS, build_graph
from .state import (
    EDITABLE_STAGES,
    FROZEN_STAGES,
    AgentState,
    initial_state,
)
from .view import SessionView, from_state

# 状态里可能出现的自有类型：显式登记，避免 msgpack 反序列化告警，
# 也避免以后 LangGraph 收紧默认值后 checkpoint 读不回来。
ALLOWED_MSGPACK_MODULES = [
    ("tcm_agent.emr", "EmrDocument"),
    ("tcm_inference.domain.state", "InferenceState"),
    ("tcm_inference.domain.state", "Stage"),
    ("tcm_inference.domain.state", "AuditEvent"),
    ("tcm_inference.domain.state", "RedFlagHit"),
    ("tcm_inference.domain.state", "SelectedFormula"),
    ("tcm_inference.domain.evidence", "Evidence"),
    ("tcm_inference.domain.evidence", "Mention"),
    ("tcm_inference.domain.profile", "PatientProfile"),
    ("tcm_inference.domain.result", "DiagnosisSnapshot"),
    ("tcm_inference.domain.result", "Candidate"),
    ("tcm_inference.domain.result", "EvidenceItem"),
    ("tcm_inference.domain.result", "CompositeHint"),
    ("tcm_inference.domain.result", "SafetyReport"),
    ("tcm_inference.steps.base", "FollowupRequest"),
    ("tcm_inference.steps.base", "Result"),
    ("tcm_inference.steps.base", "FormulaItem"),
    ("tcm_inference.retrieval.ancient", "AncientEvidence"),
    ("tcm_inference.retrieval.ancient", "AncientHit"),
]

# 一轮对话的图步数上限：agent/tools 每次往返算 2 步。
RECURSION_LIMIT = MAX_TOOL_ROUNDS * 2 + 6

_STOP = object()


def make_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_MSGPACK_MODULES)


class SessionWriteRejected(Exception):
    """会话层拒绝写入。``code`` 由 API 映射成 HTTP 状态码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class Session:
    """一个会话的读写门面。``respond`` 是唯一的写入入口。"""

    def __init__(self, session_id: str, store: "SessionStore", deps: Deps) -> None:
        self.session_id = session_id
        self._store = store
        self._deps = deps

    # ---- 读 ----

    def _graph(self):
        return self._store.graph

    @property
    def config(self) -> dict:
        return {
            "configurable": {"thread_id": self.session_id},
            "recursion_limit": RECURSION_LIMIT,
        }

    @property
    def busy(self) -> bool:
        """有回合在跑。编辑类 HTTP 操作据此返回 409 ``session_busy``。"""
        return self._store._flags[self.session_id]

    def values(self) -> AgentState:
        snapshot = self._graph().get_state(self.config)
        values = dict(snapshot.values or {})
        if values.get("inference") is None:
            return initial_state(self.session_id)
        return values  # type: ignore[return-value]

    def snapshot(self) -> SessionView:
        return from_state(self.values(), self._deps)

    # ---- 面板写入（医生改证据 / 上传舌脉） ----

    def _require_writable(
        self,
        stages: tuple[Stage, ...] = EDITABLE_STAGES,
        locked_hint: str = "证据已锁定，需医生先回退辨证",
    ) -> None:
        """写前置：不忙、不冻结、阶段在允许集合内。

        检查与提交之间没有 await，因此在事件循环里是原子的：不会出现
        「检查通过后另一个请求插进来改状态」的窗口。选方发生在 FORMULATED，
        不属于证据可编辑阶段，故调用方可传入自己的阶段集合与提示语。
        """
        if self.busy:
            raise SessionWriteRejected("session_busy", "本会话还有一轮未结束")
        stage = self.values()["inference"].stage
        if stage in FROZEN_STAGES:
            raise SessionWriteRejected(
                "session_frozen",
                f"会话已{'中断' if stage == Stage.HALTED else '结束'}，证据冻结",
            )
        if stage not in stages:
            raise SessionWriteRejected(
                "stage_not_editable", f"当前阶段 {stage.value} {locked_hint}"
            )

    def _commit(self, inference) -> int:
        version = int(self.values().get("version") or 0) + 1
        self._graph().update_state(
            self.config, {"inference": inference, "version": version}
        )
        return version

    async def apply_evidence(self, add=(), remove=(), source: str = "doctor"):
        """医生侧增删证据，返回新快照。

        ``add`` 是完整 :class:`Evidence`（来源由调用方给）；``remove`` 是原子 id 列表，
        删除写 ``status=removed_by_doctor`` 并保留原值。写完全部后跑一次红旗检查。
        """
        self._require_writable()
        state = self.values()["inference"]
        for evidence in add:
            state = state.with_evidence(evidence)
        for atom_id in remove:
            current = state.evidence.get(atom_id)
            if current is None or not current.active:
                continue  # 幂等：已删除或不存在都不报错
            state = state.with_evidence(
                current.model_copy(update={"status": "removed_by_doctor"})
            )
        state = redflag_step.run(state, self._deps, state.profile)
        self._commit(state)
        return self.snapshot()

    async def apply_formula_selection(self, selected: SelectedFormula):
        """医生选方：写入完整方信息并留痕，返回新快照。

        选方只在 FORMULATED 开放；病历生成后的锁定由 API 层检查（``emr`` 不在
        ``inference`` 里）。写入走与证据相同的 :meth:`_commit` 路径，version +1。
        """
        self._require_writable((Stage.FORMULATED,), "不可选方")
        state = self.values()["inference"]
        state = state.model_copy(update={
            "selected_formula": selected,
            "audit": state.audit + [AuditEvent(
                step="formula", reason="selected", detail=selected.name
            )],
        })
        self._commit(state)
        return self.snapshot()

    async def apply_emr(self, document: EmrDocument):
        """医生改病历并落库，返回新快照。

        守卫只有两条：不忙、已有病历。**不查阶段可编辑、不查冻结**——这是冻结
        规则唯一的例外：会话结束后不能再跑 Agent，但医生签字前改病历必须允许。
        改动这里前请先读 spec（2026-11-24-frontend-migration-design.md §5.2）。
        """
        if self.busy:
            raise SessionWriteRejected("session_busy", "本会话还有一轮未结束")
        current = self.values().get("emr")
        if current is None:
            raise SessionWriteRejected("emr_not_generated", "本次会话还没有病历")

        edited = document.model_copy(update={
            "generated_at": current.generated_at,
            "edited_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "version": current.version,
            "sources": document.sources or current.sources,
        })
        version = int(self.values().get("version") or 0) + 1
        self._graph().update_state(self.config, {"emr": edited, "version": version})
        return self.snapshot()

    async def apply_modality(self, evidences, raw_payload_ref: str):
        """舌象 / 脉象结果写入证据，并挂上原始 payload 的引用。

        同一个原子再写一次就是覆盖（:meth:`InferenceState.with_evidence` 的语义），
        因此医生修正天然覆盖模型识别值，不需要额外的「替换」逻辑。
        """
        self._require_writable()
        state = self.values()["inference"]
        for evidence in evidences:
            state = state.with_evidence(
                evidence.model_copy(update={"raw_payload_ref": raw_payload_ref})
            )
        state = redflag_step.run(state, self._deps, state.profile)
        self._commit(state)
        return self.snapshot()

    # ---- 写 ----

    async def respond(
        self, text: str, *, profile=None, user_id: str = ""
    ) -> AsyncIterator[events.Event]:
        """跑一轮对话，边跑边发事件。结束后前端拉一次快照即可对齐。

        ``user_id`` 只进本轮 config、不进状态：checkpointer 里不落身份信息，
        模型解析按它选「这个用户自己的 key」。
        """
        content = (text or "").strip()
        if not content:
            yield events.error("empty_text", "请输入内容后再发送")
            return
        # 冻结优先级最高：不让新回合进入图，否则 LLM 会反复拿到 frozen 工具信封。
        stage = self.values()["inference"].stage
        if stage in FROZEN_STAGES:
            yield events.error(
                "session_frozen",
                f"会话已{'中断' if stage == Stage.HALTED else '结束'}，请新建会话",
            )
            return
        if self.busy:
            yield events.error("session_busy", "本会话还有一轮未结束，请稍候")
            return

        self._store._flags[self.session_id] = True
        try:
            queue: asyncio.Queue = asyncio.Queue()
            loop = asyncio.get_running_loop()
            config = self._run_config(user_id)
            payload = self._payload(content, profile=profile, config=config)

            def emit(item: Any) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, item)

            def worker() -> None:
                try:
                    for mode, chunk in self._graph().stream(
                        payload, config, stream_mode=["custom", "updates"]
                    ):
                        emit((mode, chunk))
                except BaseException as exc:  # 图内异常：保留已写状态
                    emit(("exception", exc))
                finally:
                    emit(_STOP)

            runner = loop.run_in_executor(None, worker)
            message_id = ""
            try:
                while True:
                    item = await queue.get()
                    if item is _STOP:
                        break
                    mode, chunk = item
                    if mode == "exception":
                        yield _exception_event(chunk)
                        continue
                    if mode == "custom":
                        yield _custom_event(chunk)
                        continue
                    # "updates" 的形状是 {节点名: 该节点的返回}，要逐节点看
                    for node, node_update in (chunk or {}).items():
                        if node == "agent":
                            message_id = _agent_message_id(node_update) or message_id
                        changed = _state_event(node_update)
                        if changed is not None:
                            yield changed
            finally:
                await runner
            yield events.done(message_id)
        finally:
            self._store._flags[self.session_id] = False

    def _run_config(self, user_id: str = "") -> dict:
        """本轮调用配置：在会话 config 上叠加身份，不改 ``self.config``。

        ``self.config`` 还被快照读取用；身份只在执行期有效，避免状态里出现身份。
        """
        config = self.config
        if not user_id:
            return config
        return {
            **config,
            "configurable": {**config["configurable"], "user_id": user_id},
        }

    def _payload(self, content: str, profile=None, config: dict | None = None) -> dict:
        """首轮带上完整初始状态；之后只追加消息，让 checkpointer 续上。

        顺序很重要：初始状态里也有 ``messages``（空表），必须先铺初始状态、
        最后再放本轮消息，否则用户这句话会被空表覆盖掉。
        """
        run_config = config or self.config
        base: dict = {}
        if not (self._graph().get_state(run_config).values or {}):
            base = dict(initial_state(self.session_id, self._store.knowledge_version))
        body = {**base, "messages": [HumanMessage(content=content)]}
        if profile is not None:
            body["profile"] = profile      # 每轮覆盖，档案更新即时生效
        return body


def _custom_event(chunk: object) -> events.Event:
    if not isinstance(chunk, dict):
        return events.error("bad_event", str(chunk)[:200])
    kind = str(chunk.get("type") or "")
    if kind == "tool_call":
        return events.tool_call(
            str(chunk.get("name") or ""), str(chunk.get("args_summary") or "")
        )
    if kind == "tool_result":
        return events.tool_result(
            str(chunk.get("name") or ""),
            str(chunk.get("summary") or ""),
            bool(chunk.get("ok", True)),
        )
    if kind == "message_delta":
        return events.message_delta(str(chunk.get("text") or ""))
    if kind == "turn_started":
        return events.turn_started(int(chunk.get("turn") or 0))
    return events.error("bad_event", kind or "unknown")


def _exception_event(exc: BaseException) -> events.Event:
    from tcm_inference.llm.chat import LLMUnavailable

    if isinstance(exc, GraphRecursionError):
        return events.error(
            "max_steps",
            f"单轮工具调用超过 {MAX_TOOL_ROUNDS} 次，本轮已结束，请人工确认",
        )
    if isinstance(exc, LLMUnavailable):
        # 流已经开始，无法再用 HTTP 状态码；前端按这个 code 弹配置弹窗。
        return events.error("llm_unavailable", str(exc))
    # Key 错 / 模型名不存在 / 端点路径错，provider 会回 401·403·404。
    # 这属于配置问题，不该报成 internal_error，前端要能直接引导去改配置。
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status in (401, 403, 404):
        return events.error(
            "llm_unavailable",
            f"模型端点拒绝调用（HTTP {status}）：请检查模型设置里的 "
            "Base URL、模型 ID 与 API Key",
        )
    return events.error("internal_error", f"{type(exc).__name__}: {exc}")


def _agent_message_id(update: object) -> str:
    messages = (update or {}).get("messages") if isinstance(update, dict) else None
    if not messages:
        return ""
    last = messages[-1]
    return str(getattr(last, "id", "") or "")


def _state_event(update: object) -> events.Event | None:
    if not isinstance(update, dict) or "version" not in update:
        return None
    inference = update.get("inference")
    stage = str(getattr(getattr(inference, "stage", ""), "value", "") or "")
    return events.state_changed(int(update.get("version") or 0), stage)


class SessionStore:
    """进程内会话工厂：一份 checkpointer + 一份图，服务所有会话。"""

    def __init__(
        self,
        deps: Deps,
        llm: object,
        *,
        db_path: str | Path | None = None,
        registry: dict | None = None,
        llm_for=None,
    ) -> None:
        self._deps = deps
        self._llm = llm
        self.knowledge_version = str(deps.repo.bundle_version()) if deps.repo else ""
        self._flags: dict[str, bool] = {}
        self._conn = self._connect(db_path)
        self._graph = build_graph(
            deps, llm, registry=registry,
            checkpointer=SqliteSaver(self._conn, serde=make_serde()),
            llm_for=llm_for,
        )

    @staticmethod
    def _connect(db_path: str | Path | None) -> sqlite3.Connection:
        target = ":memory:" if db_path is None else str(db_path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(target, check_same_thread=False)

    @property
    def graph(self):
        return self._graph

    def _session(self, session_id: str) -> Session:
        """同一 session_id 共享一个忙标志；并发回合直接拒绝，不排队。"""
        self._flags.setdefault(session_id, False)
        return Session(session_id, self, self._deps)

    def create(self, session_id: str | None = None) -> Session:
        return self._session(session_id or uuid.uuid4().hex)

    def get(self, session_id: str) -> Session:
        return self._session(session_id)

    def snapshot_of(self, session_id: str) -> SessionView:
        """按 id 直接取快照（面板 GET 用），不必先拿 Session。"""
        return self._session(session_id).snapshot()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
