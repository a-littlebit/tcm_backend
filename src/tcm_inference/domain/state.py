from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..retrieval.ancient import AncientEvidence, AncientHit
from .evidence import Evidence, Mention
from .profile import PatientProfile
from .result import DiagnosisSnapshot, FollowupRequest, Result


class Stage(StrEnum):
    CREATED = "created"
    NORMALIZED = "normalized"
    DIAGNOSED = "diagnosed"
    AWAITING_FOLLOWUP = "awaiting_followup"
    FORMULATED = "formulated"
    COMPLETED = "completed"
    HALTED = "halted"


class AuditEvent(BaseModel):
    step: str
    reason: str
    detail: str | None = None


class RedFlagHit(BaseModel):
    """命中红旗的留痕，写进状态供面板与提示词展示。

    与 :class:`tcm_inference.safety.RedFlag` 同构；这里是可持久化的 pydantic
    镜像（状态要进 checkpointer，不保存计算期数据类）。
    """

    rule_id: str
    text: str
    action: str = ""
    interrupt: bool = True
    hits: list[str] = []

    @classmethod
    def from_flag(cls, flag: object) -> RedFlagHit:
        return cls(
            rule_id=str(getattr(flag, "rule_id", "")),
            text=str(getattr(flag, "text", "")),
            action=str(getattr(flag, "action", "")),
            interrupt=bool(getattr(flag, "interrupt", True)),
            hits=[str(h) for h in getattr(flag, "hits", ()) or ()],
        )


class SelectedFormula(BaseModel):
    """医生在方剂面板选中的方：出病历的唯一处方来源。

    ``source`` 区分指南方与典籍方；``origin`` 标明候选来源；典籍方的
    ``disclaimer`` 必带「原文剂量未校订」提示。
    """

    model_config = ConfigDict(frozen=True)

    name: str
    source: Literal["guideline", "ancient"]
    origin: str = ""                  # primary / backup / ancient
    composition: tuple[str, ...] = ()
    dosage: str = ""
    usage: str = ""
    disclaimer: str = ""


class InferenceState(BaseModel):
    """一次会话的全部状态。

    ``diagnosis`` / ``followup`` / ``formulas`` / ``ancient`` 必须声明**具体**类型：
    字段写成 ``object`` 时 pydantic 会把它们当普通值序列化，checkpoint 读回来
    就变成 dict，下游的 ``isinstance`` 全部失效、面板也拿不到属性。
    """

    session_id: str
    case_id: str | None = None
    schema_version: str = "state.v2"
    knowledge_version: str = ""
    stage: Stage = Stage.CREATED
    text: str = ""
    # 患者档案（人口学与既往史）。只由 API 层每轮注入，本层不读数据库。
    profile: PatientProfile = Field(default_factory=PatientProfile)
    clicked: list[str] = []
    evidence: dict[str, Evidence] = {}
    diagnosis: DiagnosisSnapshot | None = None
    followup: FollowupRequest | None = None
    formulas: Result | None = None
    ancient: AncientEvidence | None = None
    # 本会话检索到过的全部典籍方（名 → 详情），只增不覆盖；recommend_ancient 据此校验
    ancient_seen: dict[str, AncientHit] = {}
    # Agent 选中的方（≤5），与检索解耦：再检索不会冲掉它
    ancient_selected: tuple[AncientHit, ...] = ()
    # 医生在方剂面板选中的方；病历生成后不可再改
    selected_formula: SelectedFormula | None = None
    # 对不上知识库原子的患者原话，只参与红旗扫描与留档
    other_mentions: tuple[Mention, ...] = ()
    red_flags: list[RedFlagHit] = []
    audit: list[AuditEvent] = []

    @classmethod
    def new(cls, session_id: str) -> InferenceState:
        return cls(session_id=session_id)

    # ---- 证据读取 ----
    #
    # 删除的证据不销账，``evidence`` 里仍保留原值；所有算法入口都必须经
    # 下面三个方法取「当前有效」视图，否则删掉的症状会继续参与辨证。

    def active_evidence(self) -> dict[str, Evidence]:
        return {aid: ev for aid, ev in self.evidence.items() if ev.active}

    def active_ids(self) -> set[str]:
        return {aid for aid, ev in self.evidence.items() if ev.active}

    def mention_texts(self) -> list[str]:
        """库外表述的原文，供红旗扫描与上下文展示。"""
        return [m.text for m in self.other_mentions]

    def red_flag_text(self) -> str:
        """红旗扫描文本：自述 + 每条证据原始表述 + 库外提及。

        红旗是纯子串匹配，覆盖面宁宽勿窄：患者原话、Agent 摘出的原句、库外
        表述任一出现警示词都应命中。
        """
        parts = [self.text]
        # 否认项的原话也是患者说出来的，红旗覆盖面宁宽勿窄；撤回项（录错）不算。
        for ev in self.evidence.values():
            if ev.status in ("active", "denied_by_agent") and ev.raw:
                parts.append(ev.raw)
        parts.extend(self.mention_texts())
        return "\n".join(p for p in parts if p and p.strip())

    def with_evidence(self, e: Evidence) -> InferenceState:
        ev = dict(self.evidence)
        ev[e.atom_id] = e
        return self.model_copy(
            update={
                "evidence": ev,
                "stage": Stage.NORMALIZED,
                "diagnosis": None,
                "followup": None,
                "formulas": None,
                "ancient": None,
                "ancient_seen": {},
                "ancient_selected": (),
                "red_flags": [],
                "audit": self.audit
                + [AuditEvent(step="ingest", reason="evidence_change", detail=e.atom_id)],
            }
        )

    def with_other_mention(self, text: str, turn: int = 0) -> InferenceState:
        """追加一条库外表述。

        只碰 ``other_mentions`` 与 audit：它不参与判据，清下游结论只会让 Agent
        白跑一次 diagnose。
        """
        mention = Mention(mention_id=uuid.uuid4().hex[:8], text=text, turn=turn)
        return self.model_copy(update={
            "other_mentions": self.other_mentions + (mention,),
            "audit": self.audit + [AuditEvent(
                step="ingest", reason="other_mention", detail=mention.mention_id
            )],
        })

    def without_mention(self, mention_id: str) -> InferenceState:
        """按 id 删除；不存在时原样返回，由工具层判错。"""
        kept = tuple(m for m in self.other_mentions if m.mention_id != mention_id)
        if len(kept) == len(self.other_mentions):
            return self
        return self.model_copy(update={
            "other_mentions": kept,
            "audit": self.audit + [AuditEvent(
                step="ingest", reason="mention_forgot", detail=mention_id
            )],
        })
