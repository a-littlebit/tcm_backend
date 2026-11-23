"""工具共用管道：前置条件、错误信封、注册表条目。

统一的错误信封是这个 Agent 能被长对话驱动的前提：模型每次失败都拿到
``error`` 与 ``allowed_next``，就知道下一步该做什么，而不用靠提示词记住
「这个阶段不能那样」。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel

from tcm_inference.steps.base import StepNotReady

from ..state import AgentState, EDITABLE_STAGES, FROZEN_STAGES, allowed_next, tools_for
from tcm_inference.domain.state import Stage


class ToolError(Exception):
    """工具拒绝执行。``code`` 供模型与前端识别，``reason`` 给人看。"""

    def __init__(self, code: str, reason: str, **extra: Any) -> None:
        self.code = code
        self.reason = reason
        self.extra = extra
        super().__init__(f"{code}: {reason}")


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    summary: str
    message: str
    update: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的全部契约：名称、描述、参数模型、执行函数。"""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[AgentState, Any], ToolOutcome]

    def openai_schema(self) -> dict:
        """``bind_tools`` 可直接吃 OpenAI function 格式。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_model.model_json_schema(),
            },
        }


# ---- 前置条件 ----


def stage_of(source: Any) -> Stage:
    """取阶段。接受 ``AgentState`` 或 ``InferenceState``：工具内部两种都在手边。"""
    if isinstance(source, dict):
        return source["inference"].stage
    return source.stage


def frozen_error(stage: Stage) -> ToolError:
    """冻结态的统一拒绝理由：中断与结束都不允许再改症状与结论。"""
    return ToolError(
        "session_frozen",
        f"会话已{'中断' if stage == Stage.HALTED else '结束'}，"
        "症状与结论都冻结；需要改动请新建会话",
    )


def require_not_frozen(state: AgentState) -> None:
    stage = stage_of(state)
    if stage in FROZEN_STAGES:
        raise frozen_error(stage)


def require_editable(state: AgentState) -> None:
    require_not_frozen(state)
    stage = stage_of(state)
    if stage not in EDITABLE_STAGES:
        raise ToolError(
            "stage_not_editable",
            f"当前阶段 {stage.value} 证据已锁定，要补症状先调用 reopen_diagnosis",
        )


def require_stage(state: AgentState, *stages: Stage) -> None:
    require_not_frozen(state)
    stage = stage_of(state)
    if stage not in stages:
        wanted = "、".join(s.value for s in stages)
        raise ToolError(
            "step_not_ready",
            f"当前阶段 {stage.value}，该动作只在 {wanted} 可用",
        )


def require_tools(state: AgentState, name: str) -> None:
    """工具必须在当前阶段的绑定集合里；防止模型沿用历史里的旧工具名。"""
    require_not_frozen(state)
    stage = stage_of(state)
    if name not in tools_for(stage):
        raise ToolError(
            "step_not_ready",
            f"{name} 在 {stage.value} 阶段不可用",
        )


# ---- 信封 ----


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def success(source: Any, summary: str, /, **data: Any) -> ToolOutcome:
    """成功信封。``source`` 与 ``summary`` 是位置参数，避免与业务字段重名。"""
    payload: dict[str, Any] = {"ok": True, "summary": summary}
    if data:
        payload["data"] = data
    payload["allowed_next"] = allowed_next(stage_of(source))
    return ToolOutcome(ok=True, summary=summary, message=_dumps(payload))


def failure(source: Any, exc: ToolError, /) -> ToolOutcome:
    payload: dict[str, Any] = {
        "ok": False,
        "error": exc.code,
        "reason": exc.reason,
        "allowed_next": allowed_next(stage_of(source)),
    }
    payload.update(exc.extra)
    return ToolOutcome(ok=False, summary=exc.reason, message=_dumps(payload))


def run_tool(spec: ToolSpec, state: AgentState, args: Any) -> ToolOutcome:
    """执行工具并把异常统一转成信封；后端 ``StepNotReady`` 也映射进来。"""
    try:
        return spec.handler(state, args)
    except ToolError as exc:
        return failure(state, exc)
    except StepNotReady as exc:  # 后端步骤的前置条件：code 原样透出
        return failure(state, ToolError(exc.code, exc.detail or exc.code))
