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


class EmrPatch(BaseModel):
    """病历正文局部更新：只改出现的字段，空串视为显式清空。"""

    chief_complaint: str | None = None
    present_illness: str | None = None
    diagnosis: str | None = None
    treatment_principle: str | None = None
    prescription: str | None = None
    advice: str | None = None


class EmrPatch(BaseModel):
    """病历正文局部更新：只改出现的字段，空串视为显式清空。"""

    chief_complaint: str | None = None
    present_illness: str | None = None
    diagnosis: str | None = None
    treatment_principle: str | None = None
    prescription: str | None = None
    advice: str | None = None


class ModalityRequest(BaseModel):
    kind: Literal["tongue", "pulse"]
    payload: dict = Field(default_factory=dict)
    source: Literal["tongue_model", "pulse_device", "doctor"] | None = None
    corrected_from: str | None = None
    report: dict | None = None      # 脉象仪整份报告，优先于 payload.atoms
