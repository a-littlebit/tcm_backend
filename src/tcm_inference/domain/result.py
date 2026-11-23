"""辨证与安全层的结果契约。

只定义数据结构，不含业务逻辑；步骤函数负责填充。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

Tier = Literal["confirmed", "suspected", "excluded"]
EvidenceKind = Literal["primary", "secondary", "tongue", "pulse"]
SafetyAction = Literal["ok", "downgrade", "block"]


class EvidenceItem(BaseModel):
    """证型判据中的一项，对应指南的一个编号项。"""

    kind: EvidenceKind
    text: str
    satisfied: bool
    matched_atoms: list[str] = []
    satisfied_by: list[str] = []
    missing: list[str] = []


class Candidate(BaseModel):
    """一个证型候选及其档位、得分与判据明细。"""

    syndrome_id: str
    name: str
    tier: Tier
    score: float
    m: int
    s: int
    t_ratio: float
    evidence: list[EvidenceItem] = []
    missing_for_confirm: list[str] = []


class CompositeHint(BaseModel):
    """两个证型同时成立且得分接近时的提示。

    ``tie=True`` 表示得分完全持平，现有证据无法区分，应追问而不是硬选。
    ``discriminators`` 是「只属于其中一方、且尚未满足」的判据项。
    """

    primary_id: str
    primary_name: str
    secondary_id: str
    secondary_name: str
    gap: float
    tie: bool
    discriminators: list[str] = []


class DiagnosisSnapshot(BaseModel):
    """一次辨证的完整快照。``top`` 是第一个非 excluded 的候选。"""

    candidates: list[Candidate] = []
    top: Candidate | None = None
    composite: CompositeHint | None = None

    @model_validator(mode="after")
    def _fill_top(self) -> DiagnosisSnapshot:
        if self.top is None:
            for c in self.candidates:
                if c.tier != "excluded":
                    self.top = c
                    break
        return self


class SafetyReport(BaseModel):
    """方剂安全校验结论。

    ``blocks`` 是导致拦截的规则说明，``reasons`` 覆盖全部命中（含 warn/downgrade），
    供医生端展示；患者端只依据 ``action`` 决定是否出方。
    """

    action: SafetyAction = "ok"
    reasons: list[str] = []
    blocks: list[str] = []

    @property
    def passed(self) -> bool:
        return self.action == "ok"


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
    def from_guideline(cls, formula: dict, report: SafetyReport) -> "FormulaItem":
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

    用作出方快照写入 ``state.formulas``：证据不足时 ``insufficient=True``、
    三方列表为空；``followup`` / ``ancient`` 是快照形成时的关联信息，
    finalize 阶段可直接复用而无需重算。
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
