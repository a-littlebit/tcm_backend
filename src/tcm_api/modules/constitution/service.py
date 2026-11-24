"""体质接口：把累计答案交给 tree.advance，只有走完全程才落库。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError
from . import tree
from .schemas import ConstitutionAnswer


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConstitutionService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def _patient(self, patient_id: str, doctor: Doctor) -> dict:
        row = self._container.db.get_patient(patient_id)
        if row is None or row["owner_id"] != doctor.id:
            raise ApiError(404, "patient_not_found", "患者不存在")
        return row

    def answer(
        self, patient_id: str, body: ConstitutionAnswer, doctor: Doctor
    ) -> dict:
        self._patient(patient_id, doctor)
        try:
            step = tree.advance(body.answers)
        except ValueError as exc:
            # 未知题号 / 非法选项 / 走不到的题，都是"这条路不存在"
            raise ApiError(422, "invalid_path", str(exc)) from exc

        if not step.get("done"):
            return {
                "step": step["step"],
                "question": step["question"],
                "progress": {
                    "step": step["step"],
                    "answered": len(body.answers),
                    "question": step["question"],
                },
            }

        result = step["result"]
        row = self._container.db.create_constitution(
            owner_id=doctor.id,
            patient_id=patient_id,
            answers=json.dumps(body.answers, ensure_ascii=False, sort_keys=True),
            total_score=result["total_score"],
            conclusion=result["conclusion"],
            subtype=result["subtype"],
            advice_key=result["advice_key"],
            assessed_at=_now(),
        )
        return {"done": True, "result": result, "assessment_id": row["id"]}

    def list(self, patient_id: str, doctor: Doctor) -> dict:
        self._patient(patient_id, doctor)
        rows = self._container.db.list_constitutions(patient_id)
        return {
            "assessments": [
                {
                    "id": r["id"],
                    "answers": json.loads(r["answers"]),
                    "total_score": r["total_score"],
                    "conclusion": r["conclusion"],
                    "subtype": r["subtype"],
                    "advice_key": r["advice_key"],
                    "assessed_at": r["assessed_at"],
                }
                for r in rows
            ]
        }
