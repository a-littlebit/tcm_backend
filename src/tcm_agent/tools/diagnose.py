"""``diagnose`` / ``reopen_diagnosis``：辨证与回退。

``diagnose`` 不是「跑一次判据」那么简单，它同时决定会话往哪走：证据够就走
``diagnosed``，不够就把系统生成的追问带上、转 ``awaiting_followup``。这条
判断用的是与出方同一把闸门（``sufficiency``），否则会出现「判为已辨证、却
永远出不了方」的死角。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tcm_inference.domain.result import DiagnosisSnapshot
from tcm_inference.domain.state import Stage
from tcm_inference.steps.base import FollowupRequest, symptom_hits
from tcm_inference.steps.formulas import sufficiency

from ..prompts import TOOL_DESCRIPTIONS
from ..state import AgentState
from .base import (
    ToolError,
    ToolOutcome,
    ToolSpec,
    require_stage,
    require_tools,
    success,
)


class DiagnoseArgs(BaseModel):
    """无参数：证据全在状态里，不需要模型复述一遍。"""


class ReopenArgs(BaseModel):
    reason: str = Field(default="", description="为什么推翻当前辨证")


def _top_lines(snapshot: DiagnosisSnapshot) -> list[dict]:
    return [
        {
            "syndrome_id": cand.syndrome_id,
            "name": cand.name,
            "tier": cand.tier,
            "score": cand.score,
            "m": cand.m,
            "s": cand.s,
            "missing_for_confirm": cand.missing_for_confirm,
        }
        for cand in snapshot.candidates[:3]
    ]


def _questions(state) -> list[str]:
    request = state.followup
    return list(request.questions) if isinstance(request, FollowupRequest) else []


def build_diagnose(service, deps) -> ToolSpec:
    def handler(state: AgentState, args: DiagnoseArgs) -> ToolOutcome:
        require_tools(state, "diagnose")
        require_stage(
            state,
            Stage.CREATED,
            Stage.NORMALIZED,
            Stage.AWAITING_FOLLOWUP,
            Stage.DIAGNOSED,
        )

        current = state["inference"]
        if not symptom_hits(current, deps.repo):
            raise ToolError(
                "no_evidence",
                "还没有可用的症状原子，先 add_symptoms 录入症状再辨证",
            )

        diagnosed = service.run_diagnose(current)
        snapshot = diagnosed.diagnosis
        assert isinstance(snapshot, DiagnosisSnapshot)
        enough, confirmed = sufficiency(diagnosed, deps)

        if snapshot.top is None or not enough:
            after = service.run_followup(diagnosed)  # -> awaiting_followup
            reason = (
                "没有证型达到疑似档" if snapshot.top is None
                else f"确证原子 {confirmed} 个，尚不足以出方"
            )
            outcome = success(
                after,
                f"证据不足（{reason}），转追问",
                stage=after.stage.value,
                sufficient=False,
                confirmed_atoms=confirmed,
                candidates=_top_lines(snapshot),
                questions=_questions(after),
            )
        else:
            after = diagnosed
            outcome = success(
                after,
                f"辨证完成：{snapshot.top.name}（{snapshot.top.tier}，得分 {snapshot.top.score:.2f}）",
                stage=after.stage.value,
                sufficient=True,
                confirmed_atoms=confirmed,
                candidates=_top_lines(snapshot),
                composite=(
                    snapshot.composite.model_dump()
                    if snapshot.composite is not None
                    else None
                ),
            )

        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="diagnose",
        description=TOOL_DESCRIPTIONS["diagnose"],
        args_model=DiagnoseArgs,
        handler=handler,
    )


def build_reopen(service, deps) -> ToolSpec:
    def handler(state: AgentState, args: ReopenArgs) -> ToolOutcome:
        require_tools(state, "reopen_diagnosis")
        require_stage(state, Stage.DIAGNOSED)

        current = state["inference"]
        cleared = current.model_copy(update={
            "formulas": None,
            "ancient": None,
            "followup": None,  # 清掉旧问题，重算的追问才有鉴别力
        })
        after = service.run_followup(cleared)  # -> awaiting_followup，不新增证据

        outcome = success(
            after,
            "已推翻当前辨证，回到补证据状态",
            stage=after.stage.value,
            reason=args.reason,
            questions=_questions(after),
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="reopen_diagnosis",
        description=TOOL_DESCRIPTIONS["reopen_diagnosis"],
        args_model=ReopenArgs,
        handler=handler,
    )
