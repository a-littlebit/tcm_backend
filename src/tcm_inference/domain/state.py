from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from .evidence import Evidence


class Stage(StrEnum):
    CREATED = "created"
    NORMALIZED = "normalized"
    DIAGNOSED = "diagnosed"
    AWAITING_FOLLOWUP = "awaiting_followup"
    FORMULATED = "formulated"
    COMPLETED = "completed"
    HALTED = "halted"


class AuditEvent(BaseModel):
    step: str
    reason: str
    detail: str | None = None


class InferenceState(BaseModel):
    session_id: str
    case_id: str | None = None
    schema_version: str = "state.v1"
    knowledge_version: str = ""
    stage: Stage = Stage.CREATED
    text: str = ""
    clicked: list[str] = []
    evidence: dict[str, Evidence] = {}
    diagnosis: object | None = None
    followup: object | None = None
    formulas: object | None = None
    ancient: object | None = None
    audit: list[AuditEvent] = []

    @classmethod
    def new(cls, session_id: str) -> InferenceState:
        return cls(session_id=session_id)

    def with_evidence(self, e: Evidence) -> InferenceState:
        ev = dict(self.evidence)
        ev[e.atom_id] = e
        return self.model_copy(
            update={
                "evidence": ev,
                "stage": Stage.NORMALIZED,
                "diagnosis": None,
                "followup": None,
                "formulas": None,
                "ancient": None,
                "audit": self.audit
                + [AuditEvent(step="ingest", reason="evidence_change", detail=e.atom_id)],
            }
        )
