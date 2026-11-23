"""步骤契约的共用类型：依赖注入、不可变结果、未就绪异常。

步骤是纯编排：只读 :class:`Deps`，只通过返回值产生新的
:class:`~tcm_inference.domain.state.InferenceState`，不在内部持有状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..domain.result import SafetyReport, Tier


class StepNotReady(Exception):
    """步骤前置条件不满足。``code`` 供上层映射到 HTTP 4xx / 提示语。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Deps:
    """一次推理的依赖集合。

    ``repo`` 是唯一必需项；``embedder`` / ``llm`` / ``ancient`` 分别由 Task 12/13
    注入，本轮允许为 ``None``。``clock`` 预留给 audit 计时。
    """

    repo: Any
    embedder: Any = None
    llm: Any = None
    ancient: Any = None
    clock: Any = None


class FollowupRequest(BaseModel):
    """待回答的追问。``round`` 从 1 开始，由 followup 步骤维护。"""

    model_config = ConfigDict(frozen=True)

    questions: tuple[str, ...] = ()
    round: int = 1


class FormulaItem(BaseModel):
    """一首方及其安全结论。保留指南方字段，便于医生端直接展示。"""

    model_config = ConfigDict(frozen=True)

    name: str
    composition: tuple[str, ...] = ()
    dosage: str = ""
    course: str = ""
    evidence_level: str = ""
    strength: str = ""
    safety: tuple[str, ...] = ()
    blocks: tuple[str, ...] = ()

    @classmethod
    def from_guideline(cls, formula: dict, report: SafetyReport) -> FormulaItem:
        return cls(
            name=formula.get("name", ""),
            composition=tuple(formula.get("composition") or ()),
            dosage=formula.get("dosage", ""),
            course=formula.get("course", ""),
            evidence_level=formula.get("evidence", ""),
            strength=formula.get("strength", ""),
            safety=tuple(report.reasons),
            blocks=tuple(report.blocks),
        )


class Result(BaseModel):
    """不可变结果快照。

    本轮用作出方快照写入 ``state.formulas``：证据不足时 ``insufficient=True``、
    三方列表为空；``followup`` / ``ancient`` 是快照形成时的关联信息，
    finalize 阶段（Task 14）可直接复用而无需重算。
    """

    model_config = ConfigDict(frozen=True)

    tier: Tier
    syndrome_id: str = ""
    syndrome: str = ""
    primary: tuple[FormulaItem, ...] = ()
    backup: tuple[FormulaItem, ...] = ()
    blocked: tuple[FormulaItem, ...] = ()
    followup: FollowupRequest | None = None
    ancient: Any = None
    warnings: tuple[str, ...] = ()
    insufficient: bool = False

    @property
    def has_formula(self) -> bool:
        return bool(self.primary or self.backup)


def symptom_hits(state: Any, repo: Any) -> list:
    """把状态里的证据转成下游算法使用的 :class:`SymptomHit`。

    证据只存 ``atom_id``，名称与来源细节在进入判据时补齐；这样状态可以
    跨进程持久化，不依赖内存里的匹配结果。
    """
    from ..text.types import SymptomHit

    hits = []
    for ev in state.evidence.values():
        hits.append(SymptomHit(
            atom_id=ev.atom_id,
            name=repo.atom(ev.atom_id)["name"],
            source=ev.source,
            confidence=ev.confidence,
            raw=ev.raw or "",
        ))
    return hits
