from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from ..retrieval.ancient import AncientEvidence, AncientHit
from .evidence import PSEUDO_ATOM_ID, Evidence, Mention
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


class InferenceState(BaseModel):
    """一次会话的全部状态。

    ``diagnosis`` / ``followup`` / ``formulas`` / ``ancient`` 必须声明**具体**类型：
    字段写成 ``object`` 时 pydantic 会把它们当普通值序列化，checkpoint 读回来
    就变成 dict，下游的 ``isinstance`` 全部失效、面板也拿不到属性。
    """

    session_id: str
    case_id: str | None = None
    schema_version: str = "state.v1"
    knowledge_version: str = ""
    stage: Stage = Stage.CREATED
    text: str = ""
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
        """库外症状的原文，供红旗文本扫描。"""
        return [
            m.text
            for ev in self.evidence.values()
            if ev.atom_id == PSEUDO_ATOM_ID
            for m in ev.mentions
        ]

    def red_flag_text(self) -> str:
        """红旗扫描文本：自述 + 每条证据原始表述 + 库外提及。

        红旗是纯子串匹配，覆盖面宁宽勿窄：患者原话、Agent 摘出的原句、库外
        表述任一出现警示词都应命中。
        """
        parts = [self.text]
        for ev in self.active_evidence().values():
            if ev.raw:
                parts.append(ev.raw)
            parts.extend(m.text for m in ev.mentions)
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

    def with_mention(
        self, text: str, source: str = "agent", turn: int = 0
    ) -> InferenceState:
        """把一句库外表述并入伪原子（累积 mentions，不新增证据条目）。"""
        existing = self.evidence.get(PSEUDO_ATOM_ID)
        if existing is None:
            return self.with_evidence(Evidence(
                atom_id=PSEUDO_ATOM_ID,
                source=source,  # type: ignore[arg-type]
                confidence=1.0,
                mentions=[Mention(text=text, source=source, turn=turn)],  # type: ignore[arg-type]
            ))
        merged = existing.model_copy(update={
            "mentions": existing.mentions
            + [Mention(text=text, source=source, turn=turn)],  # type: ignore[arg-type]
        })
        return self.with_evidence(merged)
