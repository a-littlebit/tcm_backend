"""Agent 模块的业务编排：校验、调 Session、存档 payload。

阶段与冻结的判定在 :class:`~tcm_agent.session.Session` 里（与 Agent 工具共用一份）；
这里只做「HTTP 语义 → 会话语义」的翻译，以及 409/422 的映射。
"""

from __future__ import annotations

import json
import re

from tcm_agent.session import Session, SessionWriteRejected
from tcm_inference.domain.evidence import Evidence

from ...container import Container
from ...errors import ApiError
from .runs import Run
from .schemas import EvidencePatch, ModalityRequest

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

    # ---- 医生改证据 ----

    async def patch_evidence(self, session_id: str, body: EvidencePatch) -> dict:
        if not body.add and not body.remove:
            raise ApiError(422, "empty_change", "add 与 remove 不能同时为空")
        session = self.session(session_id)

        known = self._container.deps.repo.atoms()
        for item in body.add:
            if item.atom_id not in known:
                raise ApiError(
                    422, "unknown_atom", f"知识库没有这个症状原子：{item.atom_id}"
                )
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")

        evidences = [
            Evidence(
                atom_id=item.atom_id,
                source="doctor",
                confidence=item.confidence,
                raw=item.raw,
            )
            for item in body.add
        ]
        try:
            await session.apply_evidence(
                add=evidences, remove=[item.atom_id for item in body.remove]
            )
        except SessionWriteRejected as exc:
            raise self._translate(exc) from exc
        return self.snapshot(session_id)

    # ---- 舌象 / 脉象 ----

    def _modality_evidence(self, body: ModalityRequest) -> list[Evidence]:
        from tcm_inference.contracts import ContractError, load_tongue_payload

        if body.kind == "tongue":
            source = body.source or "tongue_model"
            try:
                evidences = load_tongue_payload(body.payload, source=source)
            except ContractError as exc:
                raise ApiError(422, "contract_invalid", str(exc)) from exc
        else:
            atoms = body.payload.get("atoms")
            if not isinstance(atoms, list) or not atoms:
                raise ApiError(422, "contract_invalid", "脉象 payload 需要非空 atoms")
            evidences = []
            for item in atoms:
                atom_id = str(item.get("atom_id") or "")
                if not re.fullmatch(r"L1-P\d{3}", atom_id):
                    raise ApiError(
                        422, "contract_invalid", f"脉象原子 id 非法：{atom_id!r}"
                    )
                evidences.append(Evidence(
                    atom_id=atom_id,
                    source=body.source or "pulse_device",
                    confidence=float(item.get("confidence", 1.0)),
                ))

        if body.corrected_from:
            evidences = [
                ev.model_copy(update={"corrected_from": body.corrected_from})
                for ev in evidences
            ]
        return evidences

    async def upload_modality(self, session_id: str, body: ModalityRequest) -> dict:
        session = self.session(session_id)
        evidences = self._modality_evidence(body)
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")

        canonical = json.dumps(body.payload, ensure_ascii=False, sort_keys=True)
        payload_id = self._container.db.save_payload(session_id, body.kind, canonical)
        try:
            await session.apply_modality(evidences, raw_payload_ref=payload_id)
        except SessionWriteRejected as exc:
            raise self._translate(exc) from exc

        snapshot = self.snapshot(session_id)
        snapshot["created_evidence"] = [ev.atom_id for ev in evidences]
        return snapshot
