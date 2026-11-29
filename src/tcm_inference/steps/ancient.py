"""ancient：古籍相似检索。

``Deps.ancient`` 为 ``None`` 时记 ``skipped``，绝不伪造佐证；注入后调用其
``retrieve(...)``，失败只记 audit。检索结果写进 ``ancient``（最近一次）与
``ancient_seen``（本会话累积，按方名去重），**不做任何判定**——选哪几首由
Agent 通过 ``recommend_ancient`` 决定。
"""

from __future__ import annotations

from ..domain.result import DiagnosisSnapshot
from ..domain.state import AuditEvent, InferenceState
from .base import Deps, StepNotReady


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    snapshot = state.diagnosis
    if not isinstance(snapshot, DiagnosisSnapshot) or snapshot.top is None:
        raise StepNotReady("no_diagnosis", "先辨证，再检索典籍")


def _with_audit(state: InferenceState, reason: str, detail: str = "") -> InferenceState:
    return state.model_copy(update={
        "audit": state.audit + [
            AuditEvent(step="ancient", reason=reason, detail=detail or None)
        ],
    })


def run(
    state: InferenceState,
    deps: Deps,
    *,
    query_text: str | None = None,
) -> InferenceState:
    """检索相似典籍方。

    ``query_text`` 是 Agent 自己写的关键词；不传则退回 ``state.text``
    （仅回放与测试使用）。
    """
    precheck(state, deps)
    if deps.ancient is None:
        return _with_audit(state, "skipped", "未注入古籍检索器")

    snapshot = state.diagnosis
    assert isinstance(snapshot, DiagnosisSnapshot) and snapshot.top is not None
    top = snapshot.top
    text = state.text if query_text is None else query_text

    try:
        evidence = deps.ancient.retrieve(
            syndrome_id=top.syndrome_id,
            query_text=text,
        )
    except Exception as exc:  # 古籍是佐证，失败不得推翻辨证与出方
        return _with_audit(state, "failed", f"{type(exc).__name__}: {exc}")

    seen = dict(state.ancient_seen)
    for hit in evidence.merged:
        seen.setdefault(hit.name, hit)

    return state.model_copy(update={
        "ancient": evidence,
        "ancient_seen": seen,
        "audit": state.audit + [
            AuditEvent(step="ancient", reason="retrieved", detail=top.name)
        ],
    })
