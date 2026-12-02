"""推理服务：把六个步骤编排成会话状态机。

服务层只做三件事：构造 :class:`Deps`、按顺序调用步骤、把批量的
``case`` 适配成证据。判据、归一、出方逻辑全部留在 ``steps`` 内，这里不复制。

前置条件不满足时步骤抛 :class:`StepNotReady`（带 ``code`` 与 ``detail``），
服务层不吞异常，交由上层映射成 4xx 或提示语。
"""

from __future__ import annotations

from typing import Any

from .domain.evidence import Evidence
from .domain.result import DiagnosisSnapshot
from .domain.state import InferenceState
from .steps import ancient as ancient_step
from .steps import diagnose as diagnose_step
from .steps import followup as followup_step
from .steps import formulas as formulas_step
from .steps import ingest as ingest_step
from .steps import redflag as redflag_step
from .steps.base import Deps

# 回放用例沿用原型的 tongue/pulse；契约层用 tongue_model/pulse_device。
_MODALITY_SOURCES = {
    "tongue": "tongue_model",
    "pulse": "pulse_device",
    "tongue_model": "tongue_model",
    "pulse_device": "pulse_device",
}


def _modality_evidence(item: dict[str, Any]) -> Evidence:
    """一条多模态输入 -> 证据。来源名做兼容映射，其余字段原样透传。"""
    source = _MODALITY_SOURCES.get(str(item.get("source", "")))
    if source is None:
        raise ValueError(f"未知的多模态来源: {item.get('source')!r}")
    return Evidence(
        atom_id=item["atom_id"],
        source=source,  # type: ignore[arg-type]
        confidence=float(item.get("confidence", 1.0)),
        raw=item.get("raw"),
        model_version=item.get("model_version"),
    )


class InferenceService:
    """一次会话的步骤编排。``repo`` 是唯一必需依赖。"""

    def __init__(self, repo: Any, embedder: Any = None, llm: Any = None, ancient: Any = None):
        self.deps = Deps(repo=repo, embedder=embedder, llm=llm, ancient=ancient)

    def new_session(
        self,
        session_id: str,
        case_id: str | None = None,
        knowledge_version: str = "",
    ) -> InferenceState:
        return InferenceState(
            session_id=session_id,
            case_id=case_id,
            knowledge_version=knowledge_version or self.deps.repo.bundle_version(),
        )

    # ---- 输入 ----

    def submit_text(self, state: InferenceState, text: str) -> InferenceState:
        """追加自由文本。

        **只留痕，不抽原子**：文本到原子的映射属于 Agent 的职责
        （``recall_atoms`` + ``add_symptoms``）。程序侧不做分句、否定识别与词表匹配——
        这些在真实多轮对话里不成立，且会把模型的判断挤掉。
        """
        return ingest_step.text(state, text, self.deps)

    def submit_clicked(self, state: InferenceState, ids: list[str]) -> InferenceState:
        return ingest_step.clicked(state, ids, self.deps)

    def submit_evidence(self, state: InferenceState, evidence: Evidence) -> InferenceState:
        return ingest_step.evidence(state, evidence, self.deps)

    # ---- 推理 ----

    def run_redflag(
        self, state: InferenceState, profile: Any = None
    ) -> InferenceState:
        """红旗检查。每次证据变更后都应调用；命中即转 ``halted``。"""
        return redflag_step.run(state, self.deps, profile)

    def run_diagnose(self, state: InferenceState) -> InferenceState:
        return diagnose_step.run(state, self.deps)

    def run_followup(self, state: InferenceState) -> InferenceState:
        return followup_step.run(state, self.deps)

    def run_formulas(self, state: InferenceState) -> InferenceState:
        return formulas_step.run(state, self.deps)

    def run_ancient(self, state: InferenceState, **kwargs: Any) -> InferenceState:
        """检索典籍佐证。``query_text`` 可覆盖检索关键词（默认 ``state.text``）。"""
        return ancient_step.run(state, self.deps, **kwargs)

    # ---- 回放 ----

    def run_case(self, case: dict[str, Any]) -> InferenceState:
        """按原型的单轮链路回放一例：文本/原子/点选/多模态 -> 辨证 -> 出方。

        ``atoms`` 是文本抽取后的固定结果（离线冻结在 case 里），不是运行时解析——
        文本到原子的映射由 Agent 负责，回放只需要确定性输入。
        """
        case_id = case.get("case_id") or case.get("id")
        state = self.new_session(str(case_id or ""), case_id=case_id)

        text = (case.get("text") or "").strip()
        if text:
            state = self.submit_text(state, text)

        for item in case.get("atoms") or []:
            atom_id = item.get("id") if isinstance(item, dict) else item
            confidence = item.get("confidence", 1.0) if isinstance(item, dict) else 1.0
            state = state.with_evidence(
                Evidence(atom_id=str(atom_id), source="text", confidence=float(confidence))
            )

        clicked = list(case.get("clicked") or [])
        if clicked:
            state = self.submit_clicked(state, clicked)

        for item in case.get("modality") or []:
            state = self.submit_evidence(state, _modality_evidence(item))

        if not state.active_ids():
            return state

        state = self.run_diagnose(state)
        snapshot = state.diagnosis
        # 多证同时成立时停在辨证：不出方，等医生鉴别。
        if (
            isinstance(snapshot, DiagnosisSnapshot)
            and snapshot.top is not None
            and snapshot.composite is None
        ):
            state = self.run_formulas(state)
        return state
