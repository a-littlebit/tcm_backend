"""Agent 模块的请求体。响应体直接用 SessionView 的 model_dump + 传输层字段。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MessageRequest(BaseModel):
    text: str = ""  # 长度在 service 里校验，为了给出 400 而不是 422


class CreateSessionRequest(BaseModel):
    title: str = ""
    patient_id: str | None = None


class EvidenceAdd(BaseModel):
    atom_id: str
    raw: str | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)


class EvidenceRemove(BaseModel):
    atom_id: str
    reason: str = ""


class EvidencePatch(BaseModel):
    add: list[EvidenceAdd] = Field(default_factory=list)
    remove: list[EvidenceRemove] = Field(default_factory=list)


class ModalityRequest(BaseModel):
    kind: Literal["tongue", "pulse"]
    payload: dict
    source: Literal["tongue_model", "pulse_device", "doctor"] | None = None
    corrected_from: str | None = None
