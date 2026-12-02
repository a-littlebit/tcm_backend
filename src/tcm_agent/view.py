"""``SessionView``：面板唯一的数据源。

面板不做推理，只渲染这份快照。因此这里的原则是**只读、可重建**：一切字段
都从 ``AgentState`` 现算，不缓存、不依赖上一版快照。

``version`` 每次写状态 +1，用来做幂等与冲突检测；删掉的证据不销账，靠
``status`` 让面板灰显高亮。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from tcm_inference.domain.result import DiagnosisSnapshot
from tcm_inference.domain.state import SelectedFormula, Stage
from tcm_inference.steps.base import FollowupRequest, Result
from tcm_inference.steps.formulas import sufficiency

from .emr import EmrDocument
from .state import AgentState, FROZEN_STAGES


class ToolCallView(BaseModel):
    name: str
    args: str = ""
    result: str = ""
    ok: bool = True


class MessageView(BaseModel):
    role: str
    content: str = ""
    tool_calls: list[ToolCallView] = []


class EvidenceView(BaseModel):
    atom_id: str
    name: str
    source: str
    confidence: float
    raw: str | None = None
    status: str = "active"
    reason: str = ""
    raw_payload_ref: str | None = None


class MentionView(BaseModel):
    mention_id: str
    text: str
    turn: int = 0


class DiagnosisView(BaseModel):
    top: dict | None = None
    candidates: list[dict] = []
    sufficiency: str = "insufficient"
    confirmed_atoms: int = 0
    missing: list[str] = []
    evidence: list[dict] = []
    composite: dict | None = None
    red_flags: list[str] = []


class FollowupView(BaseModel):
    round: int = 0
    questions: list[dict] = []


class FormulaView(BaseModel):
    syndrome: str = ""
    tier: str = ""
    primary: str | None = None
    backup: list[str] = []
    blocked: list[dict] = []
    can_prescribe: bool = False
    warnings: list[str] = []


class AncientView(BaseModel):
    name: str
    source: str = ""
    function: str = ""
    composition_raw: str = ""
    usage: str = ""


class SessionView(BaseModel):
    session_id: str
    stage: str
    version: int = 0
    active_run: str | None = None
    frozen: bool = False
    messages: list[MessageView] = []
    evidence: list[EvidenceView] = []
    other_mentions: list[MentionView] = []
    diagnosis: DiagnosisView = Field(default_factory=DiagnosisView)
    followup: FollowupView = Field(default_factory=FollowupView)
    formulas: FormulaView = Field(default_factory=FormulaView)
    ancient: list[AncientView] = []
    selected_formula: SelectedFormula | None = None
    emr: EmrDocument | None = None


# ---- 内部 ----


def _tool_result(message: ToolMessage) -> tuple[str, bool]:
    """从工具消息里取出「摘要 + 是否成功」；解析失败就把原文当摘要。"""
    raw = message.content if isinstance(message.content, str) else str(message.content)
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return raw[:200], True
    if not isinstance(payload, dict):
        return raw[:200], True
    return str(payload.get("summary") or payload.get("reason") or ""), bool(
        payload.get("ok", True)
    )


def _messages(state: AgentState) -> list[MessageView]:
    raw = list(state.get("messages") or [])
    results: dict[str, tuple[str, bool]] = {}
    for msg in raw:
        if isinstance(msg, ToolMessage):
            results[str(msg.tool_call_id)] = _tool_result(msg)

    out: list[MessageView] = []
    for msg in raw:
        if isinstance(msg, HumanMessage):
            out.append(MessageView(role="user", content=str(msg.content)))
        elif isinstance(msg, AIMessage):
            calls = []
            for call in getattr(msg, "tool_calls", None) or []:
                summary, ok = results.get(str(call.get("id") or ""), ("", True))
                calls.append(ToolCallView(
                    name=str(call.get("name") or ""),
                    args=json.dumps(call.get("args") or {}, ensure_ascii=False),
                    result=summary,
                    ok=ok,
                ))
            text = msg.content if isinstance(msg.content, str) else str(msg.content)
            out.append(MessageView(role="assistant", content=text, tool_calls=calls))
        # ToolMessage 已折叠进对应的 tool_calls，不再单独出气泡
    return out


def _evidence(state: AgentState, repo: Any) -> list[EvidenceView]:
    atoms = repo.atoms()
    return [
        EvidenceView(
            atom_id=atom_id,
            name=atoms[atom_id]["name"] if atom_id in atoms else atom_id,
            source=ev.source,
            confidence=ev.confidence,
            raw=ev.raw,
            status=ev.status,
            reason=ev.reason,
            raw_payload_ref=ev.raw_payload_ref,
        )
        for atom_id, ev in state["inference"].evidence.items()
    ]


def _diagnosis(state: AgentState, deps: Any) -> DiagnosisView:
    inference = state["inference"]
    flags = [hit.text for hit in inference.red_flags]
    snap = inference.diagnosis
    if not isinstance(snap, DiagnosisSnapshot):
        return DiagnosisView(red_flags=flags)

    top = snap.top
    atoms = deps.repo.atoms()
    evidence = [
        {
            "kind": item.kind,
            "text": item.text,
            "satisfied": item.satisfied,
            "hit_names": [
                atoms[atom_id]["name"] if atom_id in atoms else atom_id
                for atom_id in item.satisfied_by
            ],
            "missing": list(item.missing),
            "blocked": item.blocked,
        }
        for item in top.evidence
    ] if top is not None else []
    enough, confirmed = sufficiency(inference, deps)
    return DiagnosisView(
        top=(
            {
                "syndrome_id": top.syndrome_id,
                "name": top.name,
                "tier": top.tier,
                "need": top.need,
                "m": top.m,
                "s": top.s,
            }
            if top is not None
            else None
        ),
        candidates=[
            {
                "syndrome_id": cand.syndrome_id,
                "name": cand.name,
                "tier": cand.tier,
                "need": cand.need,
                "m": cand.m,
                "s": cand.s,
                "min_primary": cand.min_primary,
                "min_secondary": cand.min_secondary,
                # 只展示判据名称，不透出 atom_id。
                "hits": [
                    item.text for item in cand.evidence
                    if item.satisfied and item.kind in ("primary", "secondary")
                ],
                "misses": [
                    item.text for item in cand.evidence
                    if not item.satisfied and not item.blocked
                    and item.kind in ("primary", "secondary")
                ],
                "blocked": [
                    item.text for item in cand.evidence
                    if item.blocked and item.kind in ("primary", "secondary")
                ],
            }
            # 已确认的证型已经在顶部展示，候选列表只留未确认的。
            for cand in [c for c in snap.candidates if c.tier != "confirmed"][:3]
        ],
        sufficiency="sufficient" if enough else "insufficient",
        confirmed_atoms=confirmed,
        missing=list(top.missing_for_confirm) if top is not None else [],
        evidence=evidence,
        composite=snap.composite.model_dump() if snap.composite is not None else None,
        red_flags=flags,
    )


def _followup(state: AgentState) -> FollowupView:
    inference = state["inference"]
    request = inference.followup
    if not isinstance(request, FollowupRequest):
        return FollowupView()

    # 问题文本 → 对应原子：面板点一下就知道问的是哪几项。
    # 同一判据文本可能出现在多个证型里，取并集，再剔除已否认/已撤回的原子，
    # 否则 Agent 会把患者明确否认过的原子重新写回 active。
    by_text: dict[str, list[str]] = {}
    snap = inference.diagnosis
    if isinstance(snap, DiagnosisSnapshot):
        for cand in snap.candidates:
            for item in cand.evidence:
                key = item.text.strip()
                bucket = by_text.setdefault(key, [])
                for atom in item.matched_atoms:
                    if atom not in bucket:
                        bucket.append(atom)
    unavailable = {
        aid for aid, ev in inference.evidence.items() if ev.status != "active"
    }

    questions = [
        {
            "id": f"q{index}",
            "text": text,
            "atom_ids": [
                atom for atom in by_text.get(text.strip(), [])
                if atom not in unavailable
            ],
        }
        for index, text in enumerate(request.questions, 1)
    ]
    return FollowupView(round=request.round, questions=questions)


def _formulas(state: AgentState) -> FormulaView:
    inference = state["inference"]
    result = inference.formulas
    if not isinstance(result, Result):
        return FormulaView()
    return FormulaView(
        syndrome=result.syndrome,
        tier=result.tier,
        primary=result.primary[0].name if result.primary else None,
        backup=[f.name for f in result.backup],
        blocked=[
            {"name": f.name, "reasons": list(f.blocks) or list(f.safety)}
            for f in result.blocked
        ],
        can_prescribe=inference.stage == Stage.FORMULATED and bool(result.primary),
        warnings=list(result.warnings),
    )


def _ancient(state: AgentState) -> list[AncientView]:
    picked = list(getattr(state["inference"], "ancient_selected", ()) or ())
    return [
        AncientView(
            name=hit.name,
            source=hit.source,
            function=hit.function,
            composition_raw=hit.composition[0] if hit.composition else "",
            usage=hit.usage,
        )
        for hit in picked
    ]


def from_state(state: AgentState, deps: Any) -> SessionView:
    inference = state["inference"]
    return SessionView(
        session_id=inference.session_id,
        stage=inference.stage.value,
        version=int(state.get("version") or 0),
        active_run=state.get("active_run"),
        frozen=inference.stage in FROZEN_STAGES,
        messages=_messages(state),
        evidence=_evidence(state, deps.repo),
        other_mentions=[
            MentionView(mention_id=m.mention_id, text=m.text, turn=m.turn)
            for m in inference.other_mentions
        ],
        diagnosis=_diagnosis(state, deps),
        followup=_followup(state),
        formulas=_formulas(state),
        ancient=_ancient(state),
        selected_formula=inference.selected_formula,
        emr=state.get("emr"),
    )
