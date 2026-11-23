"""formulas：证据充分性闸门 + 安全校验后分首选/备选/被拦。

闸门常量与原型 ``agent/pipeline.py`` 完全一致：

- ``MIN_CONFIRMED_ATOMS = 3``：至少 3 条确证原子（confidence ≥ 0.85）；
- ``SUSPECTED_MIN_S = 1`` / ``SUSPECTED_STRONG_M = 3``：suspected 档出方
  要么有次症，要么主症足够多，不接受「2 主症 + 0 次症」。

判据本身不改，只在出方前加一道「确证证据」检查；不够就转追问，不抛错、不出方。
"""

from __future__ import annotations

from ..domain.result import DiagnosisSnapshot, SafetyReport
from ..domain.state import InferenceState, Stage
from ..safety import check_formula
from . import followup as followup_step
from .base import Deps, FollowupRequest, FormulaItem, Result, StepNotReady, symptom_hits

# 出方所需的最少「确证原子」数（confidence ≥ 0.85）。
MIN_CONFIRMED_ATOMS = 3
# suspected 档出方的补充条件：要么有次症（s≥1），要么主症足够多（m≥3）。
SUSPECTED_MIN_S = 1
SUSPECTED_STRONG_M = 3

EVIDENCE_ORDER = {"Ⅰ级": 0, "Ⅱ级": 1, "Ⅲ级": 2, "专家共识": 3, "": 4}
STRENGTH_ORDER = {"强推荐": 0, "弱推荐": 1, "": 2}


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    if state.diagnosis is None:
        raise StepNotReady("no_diagnosis", "先运行 diagnose，再出方")
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)
    if snap.top is None:
        raise StepNotReady("no_top", "没有任何证型达到疑似，先追问补充证据")


def sufficiency(state: InferenceState, deps: Deps) -> tuple[bool, int]:
    """返回 (是否充分, 确证原子数)。confirmed 档直接放行，suspected 走补充条件。

    这是出方的唯一闸门，``diagnose`` 与 ``recommend_formulas`` 共用同一口径：
    没有 ``top`` 时一律不充分（上游还没走到能出方的地方）。
    """
    snap = state.diagnosis
    if not isinstance(snap, DiagnosisSnapshot) or snap.top is None:
        return False, 0
    top = snap.top

    confirmed_atoms = {
        h.atom_id for h in symptom_hits(state, deps.repo) if h.is_confirmed
    }
    if top.tier == "confirmed":
        return True, len(confirmed_atoms)

    strong_primary = any(
        e.satisfied and set(e.satisfied_by) & confirmed_atoms
        for e in top.evidence
        if e.kind == "primary"
    )
    ok = (
        len(confirmed_atoms) >= MIN_CONFIRMED_ATOMS
        and strong_primary
        and (top.s >= SUSPECTED_MIN_S or top.m >= SUSPECTED_STRONG_M)
    )
    return ok, len(confirmed_atoms)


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


def _as_insufficient(
    state: InferenceState,
    deps: Deps,
    confirmed_count: int,
) -> InferenceState:
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)
    top = snap.top
    assert top is not None

    asked = followup_step.run(state, deps)
    request = asked.followup
    warning = (
        f"insufficient_evidence: 确证原子 {confirmed_count} 个，"
        f"需 ≥{MIN_CONFIRMED_ATOMS} 且主症中至少 1 项为确证证据"
    )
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

    sufficient, confirmed_count = sufficiency(state, deps)
    if not sufficient:
        return _as_insufficient(state, deps, confirmed_count)

    active_atoms = state.active_ids()
    primary: list[FormulaItem] = []
    backup: list[FormulaItem] = []
    blocked: list[FormulaItem] = []

    for formula in _guideline_formulas(deps, top.syndrome_id):
        report: SafetyReport = check_formula(
            formula,
            deps.repo,
            active_atoms=active_atoms,
            syndrome_id=top.syndrome_id,
            syndrome_name=top.name,
            raw_text=state.text,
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
