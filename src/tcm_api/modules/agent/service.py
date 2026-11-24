"""Agent 模块的业务编排：校验、调 Session、存档 payload。

阶段与冻结的判定在 :class:`~tcm_agent.session.Session` 里（与 Agent 工具共用一份）；
这里只做「HTTP 语义 → 会话语义」的翻译，以及 409/422 的映射。
"""

from __future__ import annotations

import re

from tcm_agent.session import Session, SessionWriteRejected

from ...container import Container
from ...errors import ApiError
from .runs import Run

SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class AgentService:
    def __init__(self, container: Container) -> None:
        self._container = container

    # ---- 公共 ----

    def session(self, session_id: str) -> Session:
        if not SESSION_ID.fullmatch(session_id):
            raise ApiError(
                422,
                "invalid_session_id",
                "session_id 只能由字母、数字、下划线、短横线组成，长度 1–64",
            )
        return self._container.store.get(session_id)

    def snapshot(self, session_id: str) -> dict:
        session = self.session(session_id)
        body = session.snapshot().model_dump()
        run = self._container.hub.active(session_id)
        body["busy"] = run is not None
        body["run"] = (
            {"run_id": run.run_id, "turn": run.turn} if run is not None else None
        )
        return body

    def _translate(self, exc: SessionWriteRejected) -> ApiError:
        return ApiError(409, exc.code, exc.message)

    # ---- 目录 ----

    def catalog(self) -> dict:
        atoms = self._container.deps.repo.atoms()
        return {
            "atoms": [
                {"atom_id": atom_id, "name": record["name"]}
                for atom_id, record in atoms.items()
                if atom_id.startswith("L1-S")
            ]
        }

    # ---- 对话 ----

    def start_run(self, session_id: str, text: str) -> Run:
        session = self.session(session_id)
        content = (text or "").strip()
        if not content:
            raise ApiError(400, "empty_text", "请输入内容后再发送")
        limit = self._container.settings.max_text_chars
        if len(content) > limit:
            raise ApiError(400, "text_too_long", f"单条消息不能超过 {limit} 字")
        # 会话状态先于服务状态：忙时给出的是这一轮的信息，而不是配置问题
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")
        if self._container.llm is None:
            raise ApiError(503, "llm_unavailable", "服务未配置可用的大模型，暂不能对话")

        turn = int(session.values().get("turn") or 0) + 1
        return self._container.hub.start(session_id, turn, session.respond(content))

    def current_run(self, session_id: str) -> Run | None:
        self.session(session_id)  # 只做 id 校验
        return self._container.hub.current(session_id)
