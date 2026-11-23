"""redflag：每次证据变更后检查红旗，命中即中断本次会话。

红旗优先级高于一切：命中就不再辨证、不出方。它是**系统闸门**，Agent 没有
工具能绕过或撤销——只能新建会话重来。

证据变更的三种入口（Agent 录症状、医生点选、仪器识别）都要经过这里；因此本
模块只看状态，不看调用方，也不依赖 LLM。
"""

from __future__ import annotations

from ..domain.state import AuditEvent, InferenceState, RedFlagHit, Stage
from ..safety import check_red_flags
from .base import Deps


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    """红旗检查无前置条件：任何阶段、任何证据组合都要能跑。"""


def _clear_downstream(update: dict) -> dict:
    update.update(diagnosis=None, followup=None, formulas=None, ancient=None)
    return update


def run(state: InferenceState, deps: Deps, profile: object | None = None) -> InferenceState:
    """返回带 ``red_flags`` 的新状态；有 ``interrupt=True`` 的命中即转 ``halted``。

    未中断时只更新 ``red_flags``（供面板展示提示级规则），不动阶段与下游结论。
    """
    text = state.red_flag_text()
    if not text.strip():
        return state.model_copy(update={"red_flags": []})

    flags = check_red_flags(text, deps.repo, profile)  # type: ignore[arg-type]
    hits = [RedFlagHit.from_flag(f) for f in flags]
    if not any(hit.interrupt for hit in hits):
        return state.model_copy(update={"red_flags": hits})

    update = _clear_downstream({"stage": Stage.HALTED, "red_flags": hits})
    return state.model_copy(update={
        **update,
        "audit": state.audit + [AuditEvent(
            step="redflag",
            reason="hit",
            detail=",".join(hit.rule_id for hit in hits if hit.interrupt),
        )],
    })
