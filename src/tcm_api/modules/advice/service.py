"""调方建议编排：取会话快照与历史，交给纯规则算。"""

from __future__ import annotations

from ...container import Container
from ...deps import Doctor
from ..agent.service import AgentService
from ..scale.service import view as scale_view
from . import rules

EMPTY = {
    "formula": None, "adjustments": [], "skipped": [], "verdict": None, "cautions": [],
}


class AdviceService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def get(self, session_id: str, doctor: Doctor) -> dict:
        agent = AgentService(self._container)
        session = agent.session(session_id, doctor)     # 归属校验，404
        snapshot = session.snapshot()
        primary = snapshot.formulas.primary
        top = snapshot.diagnosis.top
        if not primary or not top:
            return EMPTY                                # 阶段不足，返回空结构

        syndrome_id = top.get("syndrome_id") or ""
        active_atoms = {
            e.atom_id for e in snapshot.evidence if e.status == "active"
        }
        try:
            formulas = self._container.deps.repo.formulas_for(syndrome_id)
        except KeyError:
            formulas = []

        formula = next((f for f in formulas if f.get("name") == primary), None)
        adjustments, skipped = rules.adjustments(formulas, primary, active_atoms)

        record = self._container.db.get_session(session_id)
        patient_id = record.get("patient_id") if record else None
        verdict = None
        if patient_id:
            verdict = self._build_verdict(
                patient_id, session_id, top.get("name") or "", True
            )

        return {
            "formula": {
                "name": primary,
                "syndrome": top.get("name") or "",
                "composition": (formula or {}).get("composition") or [],
                "dosage": (formula or {}).get("dosage") or "",
                "course": (formula or {}).get("course") or "",
                "safety_note": (formula or {}).get("safety_note") or "",
            },
            "adjustments": adjustments,
            "skipped": skipped,
            "verdict": verdict,
            "cautions": list(snapshot.formulas.warnings),
        }

    def _build_verdict(
        self, patient_id: str, session_id: str,
        current_syndrome: str, has_diagnosis: bool,
    ) -> dict | None:
        """上一次就诊比证型，上一次有量表的就诊比分。"""
        rows = self._container.db.list_sessions_by_patient(patient_id)
        index = next((i for i, r in enumerate(rows) if r["id"] == session_id), -1)
        if index < 0:
            return None
        earlier = rows[index + 1:]
        if not earlier:
            return None                                  # 首诊，无基线

        prev = earlier[0]
        prev_view = self._container.store.snapshot_of(prev["id"])
        prev_top = prev_view.diagnosis.top
        syndrome_changed = bool(has_diagnosis) and (
            prev_top is None or prev_top.get("name") != current_syndrome
        )

        delta: int | None = None
        current_scale = self._container.db.get_scale_by_session(session_id)
        if current_scale:
            for row in earlier:
                other = self._container.db.get_scale_by_session(row["id"])
                if other:
                    delta = (
                        scale_view(current_scale)["scores"]["total"]
                        - scale_view(other)["scores"]["total"]
                    )
                    break
        result = rules.verdict(delta, syndrome_changed)
        result["basis"]["prev_session_id"] = prev["id"]
        return result
