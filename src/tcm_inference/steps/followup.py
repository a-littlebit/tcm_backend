"""followup：按信息增益生成追问。

移植原型 ``agent/pipeline.py::_followup``：

- 候选的缺失项放在一起按「共享度」排序：同一项出现在多个候选判据里，
  答一次同时推进多条线，信息增益最高；
- 同分时主症优先，再按候选排名、文本长度与字典序稳定排序；
- ``asked`` 里的项不重复问；最多 5 条；
- 门槛被放宽过的候选（``gate_relaxed``）只有在没有正常候选时才参与。

与原型唯一的结构差异：新 ``Candidate`` 没有 ``gate_relaxed`` 字段，用
``getattr(..., False)`` 兼容，规则本身不变。
"""

from __future__ import annotations

from ..domain.result import Candidate, DiagnosisSnapshot
from ..domain.state import InferenceState, Stage
from .base import Deps, FollowupRequest, StepNotReady

MAX_QUESTIONS = 5

# 连线索级候选都没有时的通用问卷：保证多轮问诊不会在第 1 轮断掉。
FALLBACK_QUESTIONS = (
    "胃脘部是否胀闷或疼痛",
    "食欲与大便情况",
    "是否怕凉、口干口苦",
)


def _questions_from_candidates(
    candidates: list[Candidate],
    limit: int = MAX_QUESTIONS,
    asked: set[str] | None = None,
    explore: int = 0,
    denied: set[str] | None = None,
) -> list[str]:
    asked = asked or set()
    denied = denied or set()
    pool = list(candidates)
    normal = [c for c in pool if not getattr(c, "gate_relaxed", False)] or pool
    ranked = normal[:3]

    stats: dict[str, dict] = {}
    for i, cand in enumerate(ranked):
        for e in cand.evidence:
            if e.satisfied or e.kind not in ("primary", "secondary"):
                continue
            text = (e.text or "").strip()
            if not text or not e.matched_atoms:
                continue  # 没有对应原子的判据项问不出来，也无法判定
            if e.matched_atoms and all(a in denied for a in e.matched_atoms):
                continue  # 患者已全部否认，不再问
            if text in asked:
                continue
            st = stats.setdefault(text, {"shared": 0, "primary": 0, "rank": i})
            st["shared"] += 1
            if e.kind == "primary":
                st["primary"] += 1
            st["rank"] = min(st["rank"], i)

    if not stats:
        return [q for q in FALLBACK_QUESTIONS if q not in asked][:limit]

    order = sorted(
        stats.items(),
        key=lambda kv: (
            -kv[1]["shared"],
            -kv[1]["primary"],
            kv[1]["rank"],
            len(kv[0]),
            kv[0],
        ),
    )
    core = [text for text, _ in order[: max(limit - explore, 1)]]

    # 探索位：从 top3 之外各取一个未满足项，排在最前面。全部押在当前假设上
    # 时，初始假设错了就永远问不到真证型的判据项。
    if explore > 0:
        front: list[str] = []
        for cand in normal[3:]:
            if len(front) >= explore:
                break
            for e in cand.evidence:
                text = (e.text or "").strip()
                if (
                    e.satisfied
                    or not text
                    or not e.matched_atoms
                    or e.kind not in ("primary", "secondary")
                ):
                    continue
                if e.matched_atoms and all(a in denied for a in e.matched_atoms):
                    continue  # 患者已全部否认，不再问
                if text in asked or text in core or text in front:
                    continue
                front.append(text)
                break
        core = front + core

    return core[:limit]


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
    explore: int = 0,
) -> InferenceState:
    precheck(state, deps)
    snap = state.diagnosis
    assert isinstance(snap, DiagnosisSnapshot)

    if snap.top is None:
        # 没有证型达到疑似时退回线索级（m+s>=1），只服务追问，永不用于出方。
        candidates = [c for c in snap.candidates if c.m + c.s >= 1]
    else:
        candidates = [c for c in snap.candidates if c.tier != "excluded"]

    prev = _previous(state)
    asked_set = set(asked or ())
    if prev is not None:
        asked_set.update(prev.questions)

    questions = _questions_from_candidates(
        candidates, limit=limit, asked=asked_set, explore=explore,
        denied={aid for aid, ev in state.evidence.items()
                if ev.status == "denied_by_agent"},
    )
    request = FollowupRequest(
        questions=tuple(questions),
        round=(prev.round + 1) if prev is not None else 1,
    )
    return state.model_copy(update={
        "followup": request,
        "stage": Stage.AWAITING_FOLLOWUP,
    })
