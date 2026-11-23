"""ancient：古籍佐证（Task 13 注入）。

本轮只保证契约：``Deps.ancient`` 为 ``None`` 时记 ``skipped``，绝不伪造佐证；
注入后调用其 ``retrieve(...)``，失败只记 audit，不影响已经形成的方剂结论。
"""

from __future__ import annotations

from ..domain.state import AuditEvent, InferenceState
from .base import Deps, Result, StepNotReady


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    snapshot = state.formulas
    if not isinstance(snapshot, Result) or not snapshot.has_formula:
        raise StepNotReady("no_formulas", "先通过证据闸门并生成方剂，再检索古籍")


def _with_audit(state: InferenceState, reason: str, detail: str = "") -> InferenceState:
    return state.model_copy(update={
        "audit": state.audit + [
            AuditEvent(step="ancient", reason=reason, detail=detail or None)
        ],
    })


def run(state: InferenceState, deps: Deps) -> InferenceState:
    precheck(state, deps)
    if deps.ancient is None:
        return _with_audit(state, "skipped", "未注入古籍检索器")

    snapshot = state.formulas
    assert isinstance(snapshot, Result)
    formula_names = [f.name for f in snapshot.primary + snapshot.backup]
    try:
        evidence = deps.ancient.retrieve(
            syndrome_id=snapshot.syndrome_id,
            syndrome_name=snapshot.syndrome,
            formula_names=formula_names,
            active_atoms=frozenset(state.evidence),
            query_text=state.text,
        )
    except Exception as exc:  # 古籍是佐证，失败不得推翻辨证与出方
        return _with_audit(state, "failed", f"{type(exc).__name__}: {exc}")

    return state.model_copy(update={
        "ancient": evidence,
        "audit": state.audit + [
            AuditEvent(step="ancient", reason="retrieved", detail=snapshot.syndrome)
        ],
    })
