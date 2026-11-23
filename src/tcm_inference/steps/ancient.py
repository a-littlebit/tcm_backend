"""ancient：古籍佐证（Task 13 注入）。

``Deps.ancient`` 为 ``None`` 时记 ``skipped``，绝不伪造佐证；注入后调用其
``retrieve(...)``，失败只记 audit，不影响已经形成的方剂结论。若同时注入
``Deps.llm``，对 ``merged`` 前 15 条做融合判定，把 ``(方名, Verdict)`` 写进
``AncientEvidence.verdicts``；判定失败只记 ``fusion_skipped``，不改已映射方。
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


def run(
    state: InferenceState,
    deps: Deps,
    *,
    query_text: str | None = None,
    quotes: list[str] | None = None,
) -> InferenceState:
    """检索古籍佐证。

    ``query_text`` 覆盖语义召回的查询文本（默认用 ``state.text``）：Agent 的
    ``search_ancient`` 传关键词，避免把整段对话反复编码。

    ``quotes`` 非空时，融合仲裁的输入改用**原子原话**而不是整段对话——原话
    只含患者自己说过的句子，比长上下文更稳定，也避免历史轮次稀释判断。
    """
    precheck(state, deps)
    if deps.ancient is None:
        return _with_audit(state, "skipped", "未注入古籍检索器")

    snapshot = state.formulas
    assert isinstance(snapshot, Result)
    formula_names = [f.name for f in snapshot.primary + snapshot.backup]
    text = state.text if query_text is None else query_text
    try:
        evidence = deps.ancient.retrieve(
            syndrome_id=snapshot.syndrome_id,
            syndrome_name=snapshot.syndrome,
            formula_names=formula_names,
            active_atoms=frozenset(state.active_ids()),
            query_text=text,
        )
    except Exception as exc:  # 古籍是佐证，失败不得推翻辨证与出方
        return _with_audit(state, "failed", f"{type(exc).__name__}: {exc}")

    audit = [
        AuditEvent(step="ancient", reason="retrieved", detail=snapshot.syndrome)
    ]

    # 融合判定只写 verdicts，不过滤 merged；失败时 mapped/merged 保持原样。
    if deps.llm is not None and evidence.merged:
        from ..llm.fusion import MAX_CANDIDATES, judge, judge_formulas

        detail = "skip"
        try:
            if quotes:
                judged = judge_formulas(
                    quotes,
                    snapshot.syndrome,
                    list(evidence.merged[:MAX_CANDIDATES]),
                    deps.llm,
                )
            else:
                judged = judge(
                    text,
                    snapshot.syndrome,
                    list(evidence.merged[:MAX_CANDIDATES]),
                    deps.llm,
                )
        except Exception as exc:  # 判定异常同样降级，不影响已检索结果
            judged = None
            detail = f"error:{type(exc).__name__}"
        else:
            detail = getattr(judged, "status", "ok")

        if judged:
            evidence = evidence.model_copy(update={
                "verdicts": tuple((hit.name, verdict) for hit, verdict in judged),
            })
            audit.append(AuditEvent(
                step="ancient", reason="fusion", detail=f"{detail}:{len(judged)}"
            ))
        else:
            audit.append(AuditEvent(
                step="ancient", reason="fusion_skipped", detail=detail
            ))

    return state.model_copy(update={
        "ancient": evidence,
        "audit": state.audit + audit,
    })
