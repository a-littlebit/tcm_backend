"""量表业务：校验归属、重算分数、写 app.db。

量表是冻结规则的第二个"例外"，但**不是 `_require_writable` 的例外**：
它压根不写 checkpoint，所以守卫只有「属于自己 + 有患者 + 不忙」。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError
from . import definition, scoring
from .schemas import ScaleSubmission


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def view(row: dict) -> dict:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "patient_id": row["patient_id"],
        "scale_id": row["scale_id"],
        "scale_version": row["scale_version"],
        "answers": json.loads(row["answers"]),
        "scores": json.loads(row["scores"]),
        "filled_at": row["filled_at"],
        "created_at": row["created_at"],
    }


class ScaleService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def _session_record(self, session_id: str, doctor: Doctor) -> dict:
        record = self._container.db.get_session(session_id)
        if record is None or record["owner_id"] != doctor.id:
            raise ApiError(404, "session_not_found", "会话不存在")
        return record

    def submit(self, session_id: str, body: ScaleSubmission, doctor: Doctor) -> dict:
        record = self._session_record(session_id, doctor)
        if not record.get("patient_id"):
            raise ApiError(422, "patient_required", "该会话没有关联患者，无法登记疗效量表")
        # 不查冻结：会话 completed 后医生仍要补记量表
        if self._container.hub.active(session_id) is not None:
            raise ApiError(409, "session_busy", "本会话还有一轮未结束")

        try:
            missing = scoring.validate(body.answers)
        except ValueError as exc:
            raise ApiError(422, "invalid_answers", str(exc)) from exc
        if missing:
            raise ApiError(
                422, "invalid_answers", f"还有 {len(missing)} 题未作答",
                {"missing": missing},
            )

        scores = scoring.score(body.answers)
        row = self._container.db.upsert_scale(
            owner_id=doctor.id,
            patient_id=record["patient_id"],
            session_id=session_id,
            scale_id=definition.SCALE_ID,
            scale_version=definition.SCALE_VERSION,
            answers=json.dumps(body.answers, ensure_ascii=False, sort_keys=True),
            scores=json.dumps(scores, ensure_ascii=False, sort_keys=True),
            filled_at=_now(),
        )
        return {"scale": view(row)}

    def get(self, session_id: str, doctor: Doctor) -> dict:
        self._session_record(session_id, doctor)
        row = self._container.db.get_scale_by_session(session_id)
        return {"scale": view(row) if row else None}
