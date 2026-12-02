"""followup：按 need 最少的目标生成追问。

规则：

- 只在「0 个 confirmed」时调用；唯一或复合 confirmed 都不追问。
- 目标集 = 非 excluded、``need`` 非 None 的候选中 ``need`` 最小者。
- 单目标：问它自己的缺口，主症缺口与次症缺口分别取够，正好 ``need`` 项。
- 多目标：各自算「特异原子集」= 自己的缺失原子 − 其余目标缺失原子的并集；
  先每个目标问一项，再按名额补第二项。
- 全部没有特异项：从缺失原子里选「被证型判据引用次数最少」的那一个。
- 沿用 ``asked`` / ``denied`` 过滤；没有可用候选时退回通用问卷。
"""

from __future__ import annotations

from ..domain.result import Candidate, DiagnosisSnapshot, EvidenceItem
from ..domain.state import InferenceState, Stage
from .base import Deps, FollowupRequest, StepNotReady

MAX_QUESTIONS = 5

# 连线索级候选都没有时的通用问卷：保证多轮问诊不会在第 1 轮断掉。
FALLBACK_QUESTIONS = (
    "胃脘部是否胀闷或疼痛",
    "食欲与大便情况",
    "是否怕凉、口干口苦",
)


def _eligible(item: EvidenceItem, asked: set[str], denied: set[str]) -> bool:
    if item.satisfied or item.kind not in ("primary", "secondary"):
        return False
    text = (item.text or "").strip()
    if not text or not item.matched_atoms:
        return False
    if text in asked:
        return False
    if all(atom in denied for atom in item.matched_atoms):
        return False
    return True


def _missing_items(
    cand: Candidate, asked: set[str], denied: set[str]
) -> list[EvidenceItem]:
    return [e for e in cand.evidence if _eligible(e, asked, denied)]


def _gap_items(cand: Candidate, items: list[EvidenceItem]) -> list[EvidenceItem]:
    """单目标：主症缺口、次症缺口各取够，总数正好是 need。"""
    lack_p = max(0, cand.min_primary - cand.m)
    lack_s = max(0, cand.min_secondary - cand.s)
    primary = [e for e in items if e.kind == "primary"][:lack_p]
    secondary = [e for e in items if e.kind == "secondary"][:lack_s]
    return primary + secondary


def _spec_items(
    items: list[EvidenceItem], other_atoms: set[str]
) -> list[EvidenceItem]:
    """只保留「其他目标都没有」的原子所在的判据项。"""
    return [e for e in items if set(e.matched_atoms) - other_atoms]


def _atom_coverage(snapshot: DiagnosisSnapshot) -> dict[str, int]:
    """每个原子被多少个证型的判据引用（越少越有区分度）。"""
    coverage: dict[str, int] = {}
    for cand in snapshot.candidates:
        seen: set[str] = set()
        for item in cand.evidence:
            for atom in item.matched_atoms:
                if atom not in seen:
                    seen.add(atom)
                    coverage[atom] = coverage.get(atom, 0) + 1
    return coverage


def _rarest(items: list[EvidenceItem], coverage: dict[str, int]) -> str | None:
    best: tuple[tuple[int, str], str] | None = None
    for item in items:
        text = (item.text or "").strip()
        if not text:
            continue
        for atom in item.matched_atoms:
            key = (coverage.get(atom, 1 << 30), atom)
            if best is None or key < best[0]:
                best = (key, text)
    return best[1] if best is not None else None


def _questions_from_candidates(
    candidates: list[Candidate],
    limit: int = MAX_QUESTIONS,
    asked: set[str] | None = None,
    denied: set[str] | None = None,
    coverage: dict[str, int] | None = None,
) -> list[str]:
    """目标集必须已经是「need 相同且最小」的那批候选。"""
    asked = asked or set()
    denied = denied or set()
    targets = list(candidates)
    if not targets:
        return []

    if len(targets) == 1:
        items = _gap_items(targets[0], _missing_items(targets[0], asked, denied))
        return [e.text for e in items][:limit]

    per_target = {c.syndrome_id: _missing_items(c, asked, denied) for c in targets}
    specs: list[list[EvidenceItem]] = []
    for cand in targets:
        others: set[str] = set()
        for sid, items in per_target.items():
            if sid == cand.syndrome_id:
                continue
            for item in items:
                others.update(item.matched_atoms)
        specs.append(_spec_items(per_target[cand.syndrome_id], others))

    questions: list[str] = []
    if any(specs):
        # 第一轮每个目标一项，第二轮再补第二项，直到名额用完。
        depth = 0
        while len(questions) < limit and any(depth < len(s) for s in specs):
            for spec in specs:
                if depth < len(spec) and len(questions) < limit:
                    text = (spec[depth].text or "").strip()
                    if text and text not in questions:
                        questions.append(text)
            depth += 1
        return questions

    # 所有目标都没有特异项：只能靠「被引用次数最少」的原子勉强区分。
    pool = [item for items in per_target.values() for item in items]
    rarest = _rarest(pool, coverage or {})
    return [rarest] if rarest else []


def _previous(state: InferenceState) -> FollowupRequest | None:
    prev = state.followup
    if isinstance(prev, FollowupRequest):
        return prev
    if isinstance(prev, dict):
        return FollowupRequest(**prev)
    return None


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    if state.diagnosis is None:
        raise StepNotReady("no_diagnosis", "先运行 diagnose，再生成追问")


def run(
    state: InferenceState,
    deps: Deps,
    *,
    asked: set[str] | None = None,
    limit: int = MAX_QUESTIONS,
) -> InferenceState:
    precheck(state, deps)
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)

    prev = _previous(state)
    asked_set = set(asked or ())
    if prev is not None:
        asked_set.update(prev.questions)
    denied = {
        aid for aid, ev in state.evidence.items() if ev.status == "denied_by_agent"
    }

    questions: list[str] = []
    confirmed = [c for c in snap.candidates if c.tier == "confirmed"]
    if not confirmed:
        pool = [
            c for c in snap.candidates
            if c.tier != "excluded" and c.need is not None
        ]
        if not pool:
            # 没有证型达到疑似时退回线索级（m+s>=1），只服务追问，永不用于出方。
            pool = [
                c for c in snap.candidates
                if c.m + c.s >= 1 and c.need is not None
            ]
        if pool:
            least = min(c.need for c in pool)  # type: ignore[type-var]
            targets = [c for c in pool if c.need == least]
            questions = _questions_from_candidates(
                targets,
                limit=limit,
                asked=asked_set,
                denied=denied,
                coverage=_atom_coverage(snap),
            )
        else:
            questions = [q for q in FALLBACK_QUESTIONS if q not in asked_set][:limit]

    request = FollowupRequest(
        questions=tuple(questions),
        round=(prev.round + 1) if prev is not None else 1,
    )
    return state.model_copy(update={
        "followup": request,
        "stage": Stage.AWAITING_FOLLOWUP,
    })
