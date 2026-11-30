"""Agent 状态与「阶段 → 可绑定工具」矩阵。

状态只有一份权威：``inference``。``messages`` 只存对话与工具往返，供模型
回忆；任何结论都不从 messages 里读，否则面板与模型会各说一套。
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from langgraph.graph.message import add_messages

from tcm_inference.domain.profile import PatientProfile
from tcm_inference.domain.state import InferenceState, Stage

from .emr import EmrDocument


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    inference: InferenceState
    # 患者档案：每轮由 API 层注入，``context`` 节点再折进 ``inference.profile``
    profile: PatientProfile | None
    turn: int
    version: int
    active_run: str | None
    emr: EmrDocument | None


# 每个阶段绑定的工具。模型只看到自己现在能用的那些，因此提示词里不需要
# 再写「本阶段可做 / 不可做」—— 工具集合本身就是约束。
STAGE_TOOLS: dict[Stage, tuple[str, ...]] = {
    Stage.CREATED: (
        "recall_atoms", "add_symptoms", "exclude_symptom", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.NORMALIZED: (
        "recall_atoms", "add_symptoms", "exclude_symptom", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.AWAITING_FOLLOWUP: (
        "recall_atoms", "add_symptoms", "exclude_symptom", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.DIAGNOSED: (
        "recall_atoms",
        "diagnose",
        "reopen_diagnosis",
        "recommend_formulas",
        "search_ancient",
        "recommend_ancient",
    ),
    Stage.FORMULATED: (
        "search_ancient", "recommend_ancient", "finish", "generate_emr",
    ),
    Stage.HALTED: (),
    Stage.COMPLETED: (),
}

# 可编辑证据的阶段：其余阶段证据锁定，补证据必须先回退。
EDITABLE_STAGES: tuple[Stage, ...] = (
    Stage.CREATED,
    Stage.NORMALIZED,
    Stage.AWAITING_FOLLOWUP,
)

FROZEN_STAGES: tuple[Stage, ...] = (Stage.HALTED, Stage.COMPLETED)


def tools_for(stage: Stage) -> tuple[str, ...]:
    return STAGE_TOOLS.get(stage, ())


def allowed_next(stage: Stage) -> list[str]:
    """当前阶段还能做什么。工具报错时回给模型，让它自己找恢复路径。"""
    return list(tools_for(stage))


def initial_state(session_id: str, knowledge_version: str = "") -> AgentState:
    return {
        "messages": [],
        "inference": InferenceState(
            session_id=session_id, knowledge_version=knowledge_version
        ),
        "profile": None,
        "turn": 0,
        "version": 0,
        "active_run": None,
        "emr": None,
    }
