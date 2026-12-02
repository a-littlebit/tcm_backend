"""followup：按 need 最少的目标生成追问。

规则：

- 只在「0 个 confirmed」时调用；唯一或复合 confirmed 都不追问。
- 目标集 = 非 excluded、``need`` 非 None 的候选中 ``need`` 最小者。
- 单目标：主症缺口、次症缺口分别取够，正好 ``need`` 项。
- 多目标：每个目标按「原子在目标集内的稀缺度」排序，各出第一项；覆盖度 1
  即「只属于这个目标」的特异项。
- 已否认（``denied_by_agent``）与已撤回（``removed_*``）的原子不再作为可选项；
  一项判据只剩这类原子时跳过。
- 目标数超过每轮名额时按轮次轮转起点，避免固定饿死 ``syndrome_id`` 靠后的目标。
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


def _eligible(item: EvidenceItem, asked: set[str], unavailable: set[str]) -> bool:
    """``unavailable`` = 已否认或已撤回的原子：只剩它们时这项问不出来。"""
    if item.satisfied or item.kind not in ("primary", "secondary"):
        return False
    text = (item.text or "").strip()
    if not text or not item.matched_atoms:
        return False
    if text in asked:
        return False
    if all(atom in unavailable for atom in item.matched_atoms):
        return False
    return True


def _missing_items(
    cand: Candidate, asked: set[str], unavailable: set[str]
) -> list[EvidenceItem]:
    return [e for e in cand.evidence if _eligible(e, asked, unavailable)]


def _gap_items(cand: Candidate, items: list[EvidenceItem]) -> list[EvidenceItem]:
    """单目标：主症缺口、次症缺口各取够，总数正好是 need。"""
    lack_p = max(0, cand.min_primary - cand.m)
    lack_s = max(0, cand.min_secondary - cand.s)
    primary = [e for e in items if e.kind == "primary"][:lack_p]
    secondary = [e for e in items if e.kind == "secondary"][:lack_s]
    return primary + secondary


def _atom_coverage(candidates: list[Candidate]) -> dict[str, int]:
    """每个原子被多少个「同 need 目标」引用（越少越有区分度）。

    只在目标集内统计：跨证型的全局稀有度会把话题引到目标之外，问到别人的
    判据项时目标 need 不下降，多个 suspect 时真目标会被饿死。
    """
    coverage: dict[str, int] = {}
    for cand in candidates:
        seen: set[str] = set()
        for item in cand.evidence:
            for atom in item.matched_atoms:
                if atom not in seen:
                    seen.add(atom)
                    coverage[atom] = coverage.get(atom, 0) + 1
    return coverage


def _item_key(item: EvidenceItem, coverage: dict[str, int]) -> tuple[int, str]:
    """判据项的排序键：项内最稀有原子的引用次数，再按 atom_id。"""
    return min(
        (coverage.get(atom, 1 << 30), atom) for atom in item.matched_atoms
    )


def _multi_target_questions(
    per_target: dict[str, list[EvidenceItem]],
    coverage: dict[str, int],
    limit: int,
) -> list[str]:
    """每个目标按「原子在目标集内的稀缺度」排序，再轮转取项。

    覆盖度为 1 的项就是「只属于这个目标」的特异项，天然排在最前；覆盖度更高时
    退化为「相对不共享」的项。不能把所有目标混在一起取全局最稀有——那样会永远
    不选某个目标的缺口，它的 need 一直不下降。
    """
    ranked = [
        sorted(items, key=lambda e: _item_key(e, coverage))
        for items in per_target.values()
    ]
    questions: list[str] = []
    # 每轮每个目标只问 1 项：第二项往往是多目标共享项，不会加快收敛，
    # 反而把别的证型一起推过门槛，抬高复合率。
    for items in ranked:
        if len(questions) >= limit:
            break
        if not items:
            continue
        text = (items[0].text or "").strip()
        if text and text not in questions:
            questions.append(text)
    return questions


def _questions_from_candidates(
    candidates: list[Candidate],
    limit: int = MAX_QUESTIONS,
    asked: set[str] | None = None,
    unavailable: set[str] | None = None,
    coverage: dict[str, int] | None = None,
) -> list[str]:
    """目标集必须已经是「need 相同且最小」的那批候选。"""
    asked = asked or set()
    unavailable = unavailable or set()
    targets = list(candidates)
    if not targets:
        return []

    if len(targets) == 1:
        items = _gap_items(targets[0], _missing_items(targets[0], asked, unavailable))
        return [e.text for e in items][:limit]

    per_target = {
        c.syndrome_id: _missing_items(c, asked, unavailable) for c in targets
    }
    return _multi_target_questions(per_target, coverage or {}, limit)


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
    # 否认与撤回都不再作为可选项：只剩这些原子的判据问不出来。
    unavailable = {
        aid for aid, ev in state.evidence.items() if ev.status != "active"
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
            # 目标数超过每轮名额时轮转起点，避免固定饿死 syndrome_id 靠后的目标。
            if prev is not None and len(targets) > limit:
                offset = prev.round % len(targets)
                targets = targets[offset:] + targets[:offset]
            questions = _questions_from_candidates(
                targets,
                limit=limit,
                asked=asked_set,
                unavailable=unavailable,
                coverage=_atom_coverage(targets),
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
