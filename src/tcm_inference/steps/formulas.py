"""formulas：唯一证型门槛 + 安全校验后分首选/备选/被拦。

出方条件只有一条：**恰好一个证型达到 confirmed**。

- 0 个 confirmed：证据不足，转追问（出方前置检查直接拒绝）；
- ≥2 个 confirmed：疑似复合，交医生鉴别，不出方；
- 恰好 1 个：出方。

原来的「确证原子 ≥3」「suspected 出方」等补充条件已删除：那些是为打分排序
设计的，与按指南门槛推进的口径不一致。
"""

from __future__ import annotations

from ..domain.result import DiagnosisSnapshot, SafetyReport
from ..domain.state import InferenceState, Stage
from ..safety import check_formula
from . import followup as followup_step
from .base import Deps, FollowupRequest, FormulaItem, Result, StepNotReady, symptom_hits

EVIDENCE_ORDER = {"Ⅰ级": 0, "Ⅱ级": 1, "Ⅲ级": 2, "专家共识": 3, "": 4}
STRENGTH_ORDER = {"强推荐": 0, "弱推荐": 1, "": 2}


def _confirmed(snap: DiagnosisSnapshot) -> list:
    return [c for c in snap.candidates if c.tier == "confirmed"]


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    if state.diagnosis is None:
        raise StepNotReady("no_diagnosis", "先运行 diagnose，再出方")
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)
    if snap.top is None:
        raise StepNotReady("no_top", "没有任何证型达到疑似，先追问补充证据")
    if len(_confirmed(snap)) >= 2:
        names = "、".join(c.name for c in _confirmed(snap))
        raise StepNotReady(
            "composite_suspected",
            f"{names} 同时成立，需医生鉴别，暂不出方",
        )


def sufficiency(state: InferenceState, deps: Deps) -> tuple[bool, int]:
    """返回 (是否充分, 确证原子数)。只有恰好一个 confirmed 才算充分。

    ``confirmed_atoms`` 仅用于面板显示「命中 N 项」，不再参与判断。
    """
    snap = state.diagnosis
    if not isinstance(snap, DiagnosisSnapshot) or snap.top is None:
        return False, 0

    confirmed_atoms = {
        h.atom_id for h in symptom_hits(state, deps.repo) if h.is_confirmed
    }
    return len(_confirmed(snap)) == 1, len(confirmed_atoms)


def _guideline_formulas(deps: Deps, syndrome_id: str) -> list[dict]:
    rows = [
        f for f in deps.repo.formulas_for(syndrome_id)
        if f.get("enabled", True)
    ]
    rows.sort(key=lambda f: (
        EVIDENCE_ORDER.get(f.get("evidence", ""), 4),
        STRENGTH_ORDER.get(f.get("strength", ""), 2),
    ))
    return rows


def _as_insufficient(state: InferenceState, deps: Deps) -> InferenceState:
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)
    top = snap.top
    assert top is not None

    asked = followup_step.run(state, deps)
    request = asked.followup
    gap = "判据缺原子映射，无法补全" if top.need is None else f"还缺 {top.need} 项判据"
    warning = f"insufficient_evidence: 尚无证型 confirmed，最近候选 {top.name} {gap}"
    result = Result(
        tier=top.tier,
        syndrome_id=top.syndrome_id,
        syndrome=top.name,
        followup=request if isinstance(request, FollowupRequest) else None,
        warnings=(warning,),
        insufficient=True,
    )
    return asked.model_copy(update={
        "formulas": result,
        "stage": Stage.AWAITING_FOLLOWUP,
    })


def run(state: InferenceState, deps: Deps) -> InferenceState:
    precheck(state, deps)
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)
    top = snap.top
    assert top is not None

    sufficient, _ = sufficiency(state, deps)
    if not sufficient:
        return _as_insufficient(state, deps)

    active_atoms = state.active_ids()
    primary: list[FormulaItem] = []
    backup: list[FormulaItem] = []
    blocked: list[FormulaItem] = []

    for formula in _guideline_formulas(deps, top.syndrome_id):
        report: SafetyReport = check_formula(
            formula,
            deps.repo,
            profile=state.profile,
            active_atoms=active_atoms,
            syndrome_id=top.syndrome_id,
        )
        item = FormulaItem.from_guideline(formula, report)
        if report.action == "block":
            blocked.append(item)
        elif report.action == "downgrade":
            backup.append(item)
        else:
            primary.append(item)

    # 首选只留证据等级最高的一首，其余同列备选（与原型一致）。
    if primary:
        head, rest = primary[0], primary[1:]
        for item in rest:
            backup.append(item)
        primary = [head]

    result = Result(
        tier=top.tier,
        syndrome_id=top.syndrome_id,
        syndrome=top.name,
        primary=tuple(primary),
        backup=tuple(backup),
        blocked=tuple(blocked),
        followup=None,
        warnings=(() if primary else ("no_guideline_formula",)),
    )
    return state.model_copy(update={
        "formulas": result,
        "followup": None,
        "stage": Stage.FORMULATED,
    })
