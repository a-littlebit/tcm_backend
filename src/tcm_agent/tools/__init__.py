"""工具注册表：把六个动作装配成「名称 → 契约」的映射。

注册表只建一次（闭包持有 :class:`InferenceService`），状态每次从
:class:`~tcm_agent.state.AgentState` 里读，所以同一份注册表可以服务所有会话。
"""

from __future__ import annotations

from tcm_inference.service import InferenceService
from tcm_inference.steps.base import Deps

from . import diagnose as diagnose_tools
from . import emr as emr_tools
from . import evidence as evidence_tools
from . import formula as formula_tools
from . import recall as recall_tools
from .base import ToolOutcome, ToolSpec, run_tool

__all__ = ["ToolOutcome", "ToolSpec", "build_registry", "run_tool"]


def build_registry(deps: Deps) -> dict[str, ToolSpec]:
    service = InferenceService(
        deps.repo, embedder=deps.embedder, llm=deps.llm, ancient=deps.ancient
    )
    specs = [
        recall_tools.build(deps),
        evidence_tools.build_add(deps),
        evidence_tools.build_exclude(deps),
        evidence_tools.build_remove(deps),
        evidence_tools.build_record_mention(deps),
        evidence_tools.build_forget_mention(deps),
        diagnose_tools.build_diagnose(service, deps),
        diagnose_tools.build_reopen(service, deps),
        formula_tools.build_recommend(service, deps),
        formula_tools.build_search_ancient(service, deps),
        formula_tools.build_recommend_ancient(deps),
        formula_tools.build_finish(service, deps),
        emr_tools.build(deps),
    ]
    return {spec.name: spec for spec in specs}
