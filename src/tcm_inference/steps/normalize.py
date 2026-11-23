"""normalize：自由文本 → 原子证据。

规则匹配（:func:`tcm_inference.text.matcher.from_text`）是默认路径；Task 12/13
接入 embedding/LLM 后只在这里加精排，不改下游契约。
"""

from __future__ import annotations

from ..domain.evidence import Evidence
from ..domain.state import AuditEvent, InferenceState, Stage
from ..text.matcher import from_text
from .base import Deps, StepNotReady


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    if not state.text.strip():
        raise StepNotReady("no_text", "先 ingest 自由文本，再归一")


def run(state: InferenceState, deps: Deps) -> InferenceState:
    precheck(state, deps)
    hits = from_text(state.text, deps.repo)

    # 同一原子可能被多个词命中：保留置信度最高的一条，避免后命中的模糊
    # 结果覆盖前面的精确结果。
    best: dict[str, float] = {}
    for h in hits:
        if h.confidence > best.get(h.atom_id, -1.0):
            best[h.atom_id] = h.confidence

    out = state
    for atom_id, confidence in best.items():
        current = out.evidence.get(atom_id)
        # 医生修正与更高置信度的客观证据优先，重跑归一不能把它们降级。
        if current is not None and (
            current.source == "doctor" or current.confidence >= confidence
        ):
            continue
        out = out.with_evidence(
            Evidence(atom_id=atom_id, source="text", confidence=confidence)
        )

    if not hits:
        # 无命中也要落到 normalized：流程可以继续追问，而不是卡在 created。
        out = out.model_copy(update={
            "stage": Stage.NORMALIZED,
            "audit": out.audit + [
                AuditEvent(step="normalize", reason="no_atoms", detail=state.text[:40])
            ],
        })
    return out
