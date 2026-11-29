"""``recommend_formulas`` / ``search_ancient`` / ``finish``：出方、佐证、收尾。

出方沿用后端的三段链路（指南方 → 安全校验 → 映射典籍方），Agent 不参与
选择，也不允许在闸门没通过时硬出方。``search_ancient`` 只增佐证、不改阶段。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tcm_inference.domain.state import AuditEvent, InferenceState, Stage
from tcm_inference.steps.base import Result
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


class RecommendArgs(BaseModel):
    """无参数：证型与证据都在状态里。"""


class SearchAncientArgs(BaseModel):
    keywords: str = Field(description="检索关键词，多个词用空格分隔，如「痞满 胀满 寒热错杂」")
    top_k: int = Field(default=8, ge=1, le=20, description="返回候选数上限")


MAX_SELECTED = 5


class RecommendAncientArgs(BaseModel):
    names: list[str] = Field(
        min_length=1,
        description="从本会话 search_ancient 结果里挑出的方名，逐字照抄",
    )
    note: str | None = Field(default=None, description="一句话说明挑选理由")


class FinishArgs(BaseModel):
    summary: str | None = Field(default=None, description="留给下一次复诊的一句话小结")


def atom_quotes(state: InferenceState) -> list[str]:
    """仲裁输入：当前有效证据的原始表述，去重后交给仲裁 LLM。

    不用整段对话——原话里没有寒暄与追问的上下文噪声，也不随轮次增长稀释判断。
    """
    quotes: list[str] = []
    for ev in state.active_evidence().values():
        if ev.raw:
            quotes.append(ev.raw)
    quotes.extend(state.mention_texts())
    return list(dict.fromkeys(q.strip() for q in quotes if q and q.strip()))


def _ancient_item(hit) -> dict:
    return {
        "name": hit.name,
        "source": hit.source,
        "function": hit.function,
        "composition_raw": hit.composition[0] if hit.composition else "",
        "usage": hit.usage,
    }


def _formula_view(state: InferenceState) -> dict:
    result = state.formulas
    if not isinstance(result, Result):
        return {"primary": None, "backup": [], "blocked": [], "can_prescribe": False}
    return {
        "primary": result.primary[0].name if result.primary else None,
        "syndrome": result.syndrome,
        "tier": result.tier,
        "backup": [f.name for f in result.backup],
        "blocked": [
            {"name": f.name, "reasons": list(f.blocks) or list(f.safety)}
            for f in result.blocked
        ],
        "warnings": list(result.warnings),
        "insufficient": result.insufficient,
        "can_prescribe": state.stage == Stage.FORMULATED and bool(result.primary),
    }


def _ancient_view(state: InferenceState, limit: int = 8) -> list[dict]:
    evidence = state.ancient
    merged = list(getattr(evidence, "merged", ()) or ())
    verdicts = {name: verdict for name, verdict in getattr(evidence, "verdicts", ()) or ()}
    out = []
    for hit in merged[:limit]:
        verdict = verdicts.get(hit.name)
        out.append({
            "name": hit.name,
            "source": hit.source,
            "function": hit.function,
            "direction": getattr(verdict, "direction", "unknown"),
            "relevance": getattr(verdict, "relevance", ""),
            "reasons": list(hit.reasons)[:3],
        })
    return out


def build_recommend(service, deps) -> ToolSpec:
    def handler(state: AgentState, args: RecommendArgs) -> ToolOutcome:
        require_tools(state, "recommend_formulas")
        require_stage(state, Stage.DIAGNOSED)

        current = state["inference"]
        enough, confirmed = sufficiency(current, deps)
        if not enough:
            raise ToolError(
                "insufficient_evidence",
                f"确证原子 {confirmed} 个，闸门未通过；先 reopen_diagnosis 补证据",
            )

        after = service.run_formulas(current)
        result = after.formulas
        assert isinstance(result, Result)

        view = _formula_view(after)
        if result.insufficient:  # 闸门用了同一口径，正常不会走到
            raise ToolError("insufficient_evidence", "证据不足，未出方")

        primary = view["primary"] or "（无可用指南方）"
        outcome = success(
            after,
            f"已出方：{primary}",
            stage=after.stage.value,
            formulas=view,
            note=(
                "指南指方已出。如需典籍参考，可调 search_ancient 做相似检索"
                "（仅为参考，不构成治疗建议）"
            ),
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="recommend_formulas",
        description=TOOL_DESCRIPTIONS["recommend_formulas"],
        args_model=RecommendArgs,
        handler=handler,
    )


def build_search_ancient(service, deps) -> ToolSpec:
    def handler(state: AgentState, args: SearchAncientArgs) -> ToolOutcome:
        require_tools(state, "search_ancient")
        require_stage(state, Stage.DIAGNOSED, Stage.FORMULATED)

        keywords = (args.keywords or "").strip()
        if not keywords:
            raise ToolError("empty_query", "检索需要关键词")

        current = state["inference"]
        after = service.run_ancient(current, query_text=keywords)
        merged = list(getattr(after.ancient, "merged", ()) or ())
        items = [_ancient_item(hit) for hit in merged[: args.top_k]]
        note = (
            "未接入古籍检索器，本次没有新增候选（不影响辨证与出方）"
            if after.ancient is None
            else "相似检索结果，未做专业判定；要采用请调 recommend_ancient"
        )
        outcome = success(
            after,
            f"{len(items)} 首候选" if items else "没有检索到候选",
            stage=after.stage.value,
            candidates=items,
            note=note,
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="search_ancient",
        description=TOOL_DESCRIPTIONS["search_ancient"],
        args_model=SearchAncientArgs,
        handler=handler,
    )


def build_recommend_ancient(deps) -> ToolSpec:
    def handler(state: AgentState, args: RecommendAncientArgs) -> ToolOutcome:
        require_tools(state, "recommend_ancient")
        require_stage(state, Stage.DIAGNOSED, Stage.FORMULATED)

        current = state["inference"]
        names = list(dict.fromkeys(n.strip() for n in args.names if n and n.strip()))
        if not names:
            raise ToolError("empty_selection", "至少要选一首方")
        if len(names) > MAX_SELECTED:
            raise ToolError(
                "too_many_selected",
                f"最多选 {MAX_SELECTED} 首，本次给了 {len(names)} 首",
            )
        missing = [n for n in names if n not in current.ancient_seen]
        if missing:
            raise ToolError(
                "unknown_candidate",
                f"{'、'.join(missing)} 不在本会话的检索结果里；先 search_ancient 再选",
            )

        picked = tuple(current.ancient_seen[n] for n in names)
        after = current.model_copy(update={
            "ancient_selected": picked,
            "audit": current.audit + [AuditEvent(
                step="ancient", reason="selected", detail="、".join(names)
            )],
        })
        outcome = success(
            after,
            f"已选 {len(picked)} 首典籍参考",
            stage=after.stage.value,
            selected=[_ancient_item(hit) for hit in picked],
            note=args.note,
            disclaimer=(
                "典籍方剂为按检索词相似召回的参考，不构成治疗建议；"
                "原文剂量未校订，不可直接照用。"
            ),
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="recommend_ancient",
        description=TOOL_DESCRIPTIONS["recommend_ancient"],
        args_model=RecommendAncientArgs,
        handler=handler,
    )


def build_finish(service, deps) -> ToolSpec:
    def handler(state: AgentState, args: FinishArgs) -> ToolOutcome:
        require_tools(state, "finish")
        require_stage(state, Stage.FORMULATED)

        current = state["inference"]
        after = current.model_copy(update={
            "stage": Stage.COMPLETED,
            "audit": current.audit + [AuditEvent(
                step="finish", reason="completed", detail=args.summary or None
            )],
        })
        outcome = success(
            after,
            "本次会话已结束并冻结",
            stage=after.stage.value,
            closing_note=args.summary,
            frozen=True,
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="finish",
        description=TOOL_DESCRIPTIONS["finish"],
        args_model=FinishArgs,
        handler=handler,
    )
