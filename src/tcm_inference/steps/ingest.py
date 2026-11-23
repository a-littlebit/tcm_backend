"""ingest：把文本、点选、舌脉、医生修正统一并入证据。

所有写入都走 :meth:`InferenceState.with_evidence`，因此证据一变，下游的
辨证/追问/出方/古籍结论自然失效（设计 §6.3），不需要每个调用点各写一遍。
"""

from __future__ import annotations

from ..domain.evidence import Evidence
from ..domain.state import AuditEvent, InferenceState, Stage
from .base import Deps, StepNotReady


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    """ingest 是入口步骤，任何阶段都允许追加输入。"""


def _invalidate_for_text(state: InferenceState, merged: str) -> InferenceState:
    """文本变更同样清空下游；理由沿用 ``evidence_change`` 以保持失效口径单一。"""
    had_downstream = any(
        x is not None
        for x in (state.diagnosis, state.followup, state.formulas, state.ancient)
    )
    update = {"text": merged, "stage": Stage.NORMALIZED}
    audit = state.audit
    if had_downstream:
        update.update(diagnosis=None, followup=None, formulas=None, ancient=None)
        audit = audit + [
            AuditEvent(step="ingest", reason="evidence_change", detail="text")
        ]
    return state.model_copy(update={**update, "audit": audit})


def text(state: InferenceState, text: str, deps: Deps) -> InferenceState:
    """追加一段自由文本。多轮问诊是多段补充，后一段不覆盖前一段。"""
    precheck(state, deps)
    chunk = text.strip()
    if not chunk:
        raise StepNotReady("empty_text", "自由文本为空，无法归一")
    merged = f"{state.text}\n{chunk}" if state.text.strip() else chunk
    return _invalidate_for_text(state, merged)


def clicked(state: InferenceState, ids: list[str], deps: Deps) -> InferenceState:
    """点选症状：视为患者主动提供，置信度 1.0。"""
    precheck(state, deps)
    if not ids:
        raise StepNotReady("empty_selection", "点选列表为空")
    out = state
    for atom_id in ids:
        out = out.with_evidence(
            Evidence(atom_id=atom_id, source="click", confidence=1.0)
        )
    return out


def evidence(state: InferenceState, ev: Evidence, deps: Deps) -> InferenceState:
    """舌象/脉象/医生修正等单条证据。"""
    precheck(state, deps)
    return state.with_evidence(ev)
