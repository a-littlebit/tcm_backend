"""Agent 模块的业务编排：校验、调 Session、存档 payload。

阶段与冻结的判定在 :class:`~tcm_agent.session.Session` 里（与 Agent 工具共用一份）；
这里只做「HTTP 语义 → 会话语义」的翻译，以及 409/422 的映射。
"""

from __future__ import annotations

import json
import re

from tcm_agent.session import Session, SessionWriteRejected
from tcm_agent.state import FROZEN_STAGES
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import SelectedFormula, Stage

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError
from .runs import Run
from .schemas import EmrPatch, EvidencePatch, FormulaSelectionPatch, ModalityRequest

SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class AgentService:
    def __init__(self, container: Container) -> None:
        self._container = container

    # ---- 公共 ----

    def session(self, session_id: str, doctor: Doctor) -> Session:
        """唯一入口：格式 → 存在 → 归属，任何一步不过都是 422/404。

        归属不符用 404 而不是 403：403 等于承认「这个 id 真实存在但不属于你」，
        可被用来枚举别人的会话。对外表现：别人的会话在我这里压根不存在。
        """
        if not SESSION_ID.fullmatch(session_id):
            raise ApiError(
                422,
                "invalid_session_id",
                "session_id 只能由字母、数字、下划线、短横线组成，长度 1–64",
            )
        record = self._container.db.get_session(session_id)
        if record is None or record["owner_id"] != doctor.id:
            raise ApiError(404, "session_not_found", "会话不存在")
        return self._container.store.get(session_id)

    def snapshot(self, session_id: str, doctor: Doctor) -> dict:
        session = self.session(session_id, doctor)
        body = session.snapshot().model_dump()
        run = self._container.hub.active(session_id)
        body["busy"] = run is not None
        body["run"] = (
            {"run_id": run.run_id, "turn": run.turn} if run is not None else None
        )
        record = self._container.db.get_session(session_id)
        body["patient"] = self._patient_view(record["patient_id"] if record else None)
        return body

    def _translate(self, exc: SessionWriteRejected) -> ApiError:
        return ApiError(409, exc.code, exc.message)

    # ---- 目录 ----

    def search_atoms(self, query: str, top_k: int = 20) -> dict:
        """症状原子粗筛：与 Agent 的 recall_atoms 共用同一函数与 embedder。"""
        from tcm_agent.tools.recall import rank_candidates

        normalized = (query or "").strip()
        if not normalized:
            raise ApiError(422, "empty_query", "搜索需要症状原话或关键词")

        return {
            "query": normalized,
            "atoms": rank_candidates(
                normalized,
                self._container.deps.repo,
                getattr(self._container.deps, "embedder", None),
                top_k,
            ),
        }

    def catalog(self) -> dict:
        """全部 L1 原子按「轴 → 类」分组；面板选择器与舌脉录入共用这一份。"""
        atoms = self._container.deps.repo.atoms()
        grouped: dict[str, dict[str, list[dict]]] = {}
        for atom_id, record in sorted(atoms.items()):
            axis = str(record.get("axis") or "问诊")
            category = str(record.get("category") or "其他")
            grouped.setdefault(axis, {}).setdefault(category, []).append({
                "atom_id": atom_id,
                "name": record["name"],
                "definition": record.get("definition", ""),
            })
        return {
            "axes": [
                {
                    "axis": axis,
                    "categories": [
                        {"category": category, "atoms": rows}
                        for category, rows in categories.items()
                    ],
                }
                for axis, categories in grouped.items()
            ]
        }

    # ---- 对话 ----

    def start_run(self, session_id: str, text: str, doctor: Doctor) -> Run:
        session = self.session(session_id, doctor)
        content = (text or "").strip()
        if not content:
            raise ApiError(400, "empty_text", "请输入内容后再发送")
        limit = self._container.settings.max_text_chars
        if len(content) > limit:
            raise ApiError(400, "text_too_long", f"单条消息不能超过 {limit} 字")
        # 会话状态先于服务状态：忙时给出的是这一轮的信息，而不是配置问题
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")
        # 环境变量没配、用户也没自定义时，发送前就拒绝，别等模型调用才炸
        if not self._container.llm_config.available(doctor.id):
            raise ApiError(
                503,
                "llm_unavailable",
                "未配置大模型 API：请在左下角「模型设置」中填写 base_url、API Key 与模型 ID",
            )
        stage = session.values()["inference"].stage
        if stage in FROZEN_STAGES:
            raise ApiError(
                409,
                "session_frozen",
                f"会话已{'中断' if stage == Stage.HALTED else '结束'}，请新建会话",
            )

        turn = int(session.values().get("turn") or 0) + 1
        self._container.db.touch_session(session_id)   # 列表按活跃时间排序
        record = self._container.db.get_session(session_id)
        profile = self._profile(record["patient_id"] if record else None)
        return self._container.hub.start(
            session_id,
            turn,
            session.respond(content, profile=profile, user_id=doctor.id),
        )

    def _profile(self, patient_id: str | None):
        """从患者档案构造安全校验输入；没有绑定患者时返回空档案。"""
        from tcm_inference.domain.profile import PatientProfile

        if not patient_id:
            return PatientProfile()
        row = self._container.db.get_patient(patient_id)
        if not row:
            return PatientProfile()
        conditions = [str(row[k]) for k in ("past_history", "allergy") if row.get(k)]
        return PatientProfile(
            age=row.get("age"),
            sex=str(row.get("gender") or "unknown"),
            conditions=conditions,
        )

    def current_run(self, session_id: str, doctor: Doctor) -> Run | None:
        self.session(session_id, doctor)  # 只做 id/归属校验
        return self._container.hub.current(session_id)

    # ---- 医生改证据 ----

    async def patch_evidence(
        self, session_id: str, body: EvidencePatch, doctor: Doctor
    ) -> dict:
        if not body.add and not body.remove:
            raise ApiError(422, "empty_change", "add 与 remove 不能同时为空")
        session = self.session(session_id, doctor)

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
        self._container.db.touch_session(session_id)
        return self.snapshot(session_id, doctor)

    # ---- 医生选方 ----

    async def select_formula(
        self, session_id: str, body: FormulaSelectionPatch, doctor: Doctor
    ) -> dict:
        """从已出方候选里解析完整方信息，写入 selected_formula。

        校验顺序：归属 → 忙 → 阶段 → 病历锁定 → 候选。blocked 不在候选集合里，
        因此永远选不中；典籍方带「原文剂量未校订」免责声明。
        """
        session = self.session(session_id, doctor)
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")

        values = session.values()
        inference = values["inference"]
        if inference.stage != Stage.FORMULATED:
            raise ApiError(409, "stage_not_ready", "需先完成出方，再在方剂面板选方")
        if values.get("emr") is not None:
            raise ApiError(409, "emr_locked", "病历已生成，选方已锁定")

        candidates: dict[str, SelectedFormula] = {}
        result = inference.formulas
        primary = result.primary if result is not None else ()
        backup = result.backup if result is not None else ()
        for origin, items in (("primary", primary), ("backup", backup)):
            for item in items:
                candidates[item.name] = SelectedFormula(
                    name=item.name, source="guideline", origin=origin,
                    composition=tuple(item.composition), dosage=item.dosage,
                )
        for hit in inference.ancient_selected:
            candidates[hit.name] = SelectedFormula(
                name=hit.name, source="ancient", origin="ancient",
                composition=tuple(hit.composition), usage=hit.usage,
                disclaimer="原文剂量未校订，不可直接照用。",
            )

        selected = candidates.get(body.name.strip())
        if selected is None:
            raise ApiError(422, "unknown_formula", f"候选中没有这个方名：{body.name}")
        try:
            await session.apply_formula_selection(selected)
        except SessionWriteRejected as exc:
            raise self._translate(exc) from exc
        self._container.db.touch_session(session_id)
        return self.snapshot(session_id, doctor)

    # ---- 病历 ----

    async def patch_emr(
        self, session_id: str, body: EmrPatch, doctor: Doctor
    ) -> dict:
        session = self.session(session_id, doctor)
        current = session.values().get("emr")
        if current is None:
            raise ApiError(409, "emr_not_generated", "本次会话还没有病历")
        patch = body.model_dump(exclude_none=True)
        try:
            view = await session.apply_emr(current.model_copy(update=patch))
        except SessionWriteRejected as exc:
            raise self._translate(exc) from exc
        self._container.db.touch_session(session_id)
        payload = view.model_dump()
        run = self._container.hub.active(session_id)
        payload["busy"] = run is not None
        payload["run"] = (
            {"run_id": run.run_id, "turn": run.turn} if run is not None else None
        )
        payload["patient"] = self._patient_view(
            self._container.db.get_session(session_id)["patient_id"]
        )
        return payload

    # ---- 病历 ----

    async def patch_emr(
        self, session_id: str, body: EmrPatch, doctor: Doctor
    ) -> dict:
        session = self.session(session_id, doctor)
        current = session.values().get("emr")
        if current is None:
            raise ApiError(409, "emr_not_generated", "本次会话还没有病历")
        patch = body.model_dump(exclude_none=True)
        try:
            view = await session.apply_emr(current.model_copy(update=patch))
        except SessionWriteRejected as exc:
            raise self._translate(exc) from exc
        self._container.db.touch_session(session_id)
        payload = view.model_dump()
        run = self._container.hub.active(session_id)
        payload["busy"] = run is not None
        payload["run"] = (
            {"run_id": run.run_id, "turn": run.turn} if run is not None else None
        )
        payload["patient"] = self._patient_view(
            self._container.db.get_session(session_id)["patient_id"]
        )
        return payload

    # ---- 舌象 / 脉象 ----

    def _modality_evidence(
        self, body: ModalityRequest
    ) -> tuple[list[Evidence], list[str]]:
        """返回（证据, 未识别的脉象名）。脉象报告优先于 payload.atoms。"""
        from tcm_inference.contracts import ContractError, load_tongue_payload

        unmapped: list[str] = []
        if body.kind == "tongue":
            source = body.source or "tongue_model"
            try:
                evidences = load_tongue_payload(body.payload, source=source)
            except ContractError as exc:
                raise ApiError(422, "contract_invalid", str(exc)) from exc
        elif body.report is not None:
            from tcm_inference.domain.pulse_map import map_labels

            mapped = map_labels(str(body.report.get("summary") or ""))
            unmapped = mapped.unmapped
            evidences = [
                Evidence(
                    atom_id=atom_id,
                    source=body.source or "pulse_device",
                    confidence=1.0,
                )
                for atom_id in mapped.atoms
            ]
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
        return evidences, unmapped

    async def upload_modality(
        self, session_id: str, body: ModalityRequest, doctor: Doctor
    ) -> dict:
        session = self.session(session_id, doctor)
        evidences, unmapped = self._modality_evidence(body)
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")

        # 脉象报告整份留档（kind=pulse_report）；「平」脉没有原子也不影响留档
        raw = body.report if body.report is not None else body.payload
        kind = "pulse_report" if body.report is not None else body.kind
        canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        payload_id = self._container.db.save_payload(session_id, kind, canonical)

        # 结构化脉象记录：只有整份报告才算"一次测量"；手动勾原子不写。
        # upload_modality 里没有现成的 session record 变量，要显式查一次；
        # 会话没有 patient_id 时不写（pulse_record.patient_id 非空）。
        if body.report is not None:
            rec = self._container.db.get_session(session_id)
            if rec and rec.get("patient_id"):
                from ...modules.review.service import build_pulse_record
                build_pulse_record(
                    self._container, doctor, rec["patient_id"], session_id,
                    payload_id, body.report,
                    [ev.atom_id for ev in evidences], unmapped,
                )

        if evidences:
            try:
                await session.apply_modality(evidences, raw_payload_ref=payload_id)
            except SessionWriteRejected as exc:
                raise self._translate(exc) from exc

        self._container.db.touch_session(session_id)
        snapshot = self.snapshot(session_id, doctor)
        snapshot["created_evidence"] = [ev.atom_id for ev in evidences]
        snapshot["unmapped"] = unmapped
        return snapshot

    # ---- 会话集合 ----

    def create_session(
        self, doctor: Doctor, title: str = "", patient_id: str | None = None
    ) -> dict:
        """只登记归属，不预建 checkpoint：首次发消息时 ``respond`` 自己落第一份。"""
        if patient_id is not None:
            patient = self._container.db.get_patient(patient_id)
            if patient is None or patient["owner_id"] != doctor.id:
                raise ApiError(404, "patient_not_found", "患者不存在")
        record = self._container.db.create_session(
            doctor.id, title.strip(), patient_id=patient_id
        )
        return {"session_id": record["id"]}

    def _patient_view(self, patient_id: str | None) -> dict | None:
        """患者摘要；表头 join 在 API 层做，推理层不感知患者。"""
        if not patient_id:
            return None
        row = self._container.db.get_patient(patient_id)
        if row is None:
            return None
        counts = self._container.db.session_counts_by_patient(row["owner_id"])
        return {
            "id": row["id"],
            "name": row["name"],
            "gender": row["gender"],
            "age": row["age"],
            "phone": row["phone"],
            "past_history": row["past_history"],
            "allergy": row["allergy"],
            "visit_count": counts.get(row["id"], 0),
        }

    def list_sessions(self, doctor: Doctor, limit: int = 20) -> dict:
        """列表只读当前页的 checkpoint：一次 20 条 ``get_state`` 可接受，全表扫描不行。"""
        if not 1 <= limit <= 50:
            raise ApiError(422, "invalid_query", "limit 必须在 1–50 之间")
        rows = self._container.db.list_sessions(doctor.id, limit=limit)
        return {
            "sessions": [self._list_item(row) for row in rows],
            "total": self._container.db.count_sessions(doctor.id),
        }

    def _list_item(self, row: dict) -> dict:
        values = self._container.store.get(row["id"]).values()
        inference = values["inference"]
        # 只取有文本的消息：工具往返的 AIMessage content 为空，不该当「最后一句话」
        last = None
        for message in reversed(values.get("messages") or []):
            content = getattr(message, "content", "")
            if isinstance(content, str) and content.strip():
                last = content.strip()
                break
        return {
            "session_id": row["id"],
            "title": row["title"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "stage": inference.stage.value,
            "evidence_count": len(inference.active_ids()),
            "last_message": last,
            "patient": self._patient_view(row.get("patient_id")),
            "has_emr": values.get("emr") is not None,
        }
