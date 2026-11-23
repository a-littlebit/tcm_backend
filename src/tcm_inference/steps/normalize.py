"""normalize：自由文本 → 原子证据。

规则匹配（:func:`tcm_inference.text.matcher.from_text`）是默认路径。注入
``deps.llm`` 后先用短清单召回候选名称，再由 :func:`select_atoms` 在清单内
做结构化选择；成功时**只替换文本来源的症状证据**，点击/舌脉/医生证据保留。
LLM 不可用时回退到规则结果，行为与未注入时一致。
"""

from __future__ import annotations

from ..domain.evidence import Evidence
from ..domain.state import AuditEvent, InferenceState, Stage
from ..text.matcher import from_text
from ..text.types import SymptomHit
from .base import Deps, StepNotReady

# 只有 L1-S* 是「症状」原子；舌象/脉象（L1-T* 等）不参与带 LLM 的文本替换。
_SYMPTOM_PREFIX = "L1-S"


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    if not state.text.strip():
        raise StepNotReady("no_text", "先 ingest 自由文本，再归一")


def _keep_existing(current: Evidence | None, confidence: float) -> bool:
    """重跑归一是否应保留已有证据。

    医生修正、Agent 提取、以及**已被删除**的证据都不被文本命中覆盖：删除是
    显式动作，不能因为再跑一次归一就复活。
    """
    if current is None:
        return False
    if not current.active:
        return True
    return current.source in ("doctor", "agent") or current.confidence >= confidence


def _apply_rule_hits(state: InferenceState, hits: list[SymptomHit]) -> InferenceState:
    """规则结果落库：同一原子保留最高置信度，医生/客观证据不被降级。"""
    best: dict[str, float] = {}
    for h in hits:
        if h.confidence > best.get(h.atom_id, -1.0):
            best[h.atom_id] = h.confidence

    out = state
    for atom_id, confidence in best.items():
        if _keep_existing(out.evidence.get(atom_id), confidence):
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


def _best_confidence(hits: list[SymptomHit]) -> dict[str, float]:
    best: dict[str, float] = {}
    for h in hits:
        if h.confidence > best.get(h.atom_id, -1.0):
            best[h.atom_id] = h.confidence
    return best


def _replace_text_symptoms(
    state: InferenceState,
    llm_hits: list[SymptomHit],
    rule_hits: list[SymptomHit],
) -> InferenceState:
    """用 LLM 结果替换文本来源的症状证据，保留舌脉/点击/医生证据。

    LLM 短清单只覆盖 ``L1-S*`` 症状原子，所以规则路径命中的舌象、脉象
    （``L1-T*`` 等）必须并回结果，否则「舌淡苔白」会因接入 LLM 而丢失。
    """
    evidence = {
        atom_id: ev
        for atom_id, ev in state.evidence.items()
        if not ev.active  # 已删除的证据留痕，不能被文本重跑抹掉
        or ev.source != "text"
        or not atom_id.startswith(_SYMPTOM_PREFIX)
    }

    # 先并回规则命中的非症状原子（舌脉等），医生/客观证据仍优先。
    for atom_id, confidence in _best_confidence(rule_hits).items():
        if atom_id.startswith(_SYMPTOM_PREFIX):
            continue
        if _keep_existing(state.evidence.get(atom_id), confidence):
            continue
        evidence[atom_id] = Evidence(
            atom_id=atom_id, source="text", confidence=confidence
        )

    # 再用 LLM 结果覆盖文本症状证据；已有非文本证据不降级。
    for atom_id, confidence in _best_confidence(llm_hits).items():
        if atom_id in evidence:
            continue
        evidence[atom_id] = Evidence(
            atom_id=atom_id, source="text", confidence=confidence
        )

    return state.model_copy(update={
        "evidence": evidence,
        "stage": Stage.NORMALIZED,
        "diagnosis": None,
        "followup": None,
        "formulas": None,
        "ancient": None,
    })


def run(state: InferenceState, deps: Deps) -> InferenceState:
    precheck(state, deps)
    hits = from_text(state.text, deps.repo)

    if deps.llm is None:
        return _apply_rule_hits(state, hits)

    from ..llm.atoms import select_atoms
    from ..text.shortlist import build as build_shortlist

    shortlist = build_shortlist(state.text, deps.repo, deps.embedder)
    selected, status = select_atoms(state.text, shortlist, deps.llm)

    if status.startswith("ok"):
        by_name = {
            atom["name"]: atom_id
            for atom_id, atom in deps.repo.atoms().items()
        }
        llm_hits = [
            SymptomHit(
                atom_id=by_name[hit.name],
                name=hit.name,
                source="text",
                confidence=hit.confidence,
                raw="",
                match="llm",
            )
            for hit in selected
            if hit.name in by_name
        ]
        out = _replace_text_symptoms(state, llm_hits, hits)
    else:
        out = _apply_rule_hits(state, hits)

    return out.model_copy(update={
        "audit": out.audit + [
            AuditEvent(step="normalize", reason="llm_atoms", detail=status)
        ],
    })

