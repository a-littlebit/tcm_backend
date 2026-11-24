"""``generate_emr``：把会话结论拼成电子病历正文。

不调模型：病历必须与面板结论逐字一致，且工具 handler 是同步函数，调模型会堵
事件循环。患者表头不在这里拼——那属于 API 层。
"""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel

from tcm_inference.domain.result import Result
from tcm_inference.domain.state import Stage
from tcm_inference.steps.base import Deps

from ..emr import EmrDocument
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

SOURCE_LABEL = {
    "text": "自述",
    "agent": "Agent提取",
    "click": "医生点选",
    "doctor": "医生点选",
    "tongue_model": "舌象识别",
    "pulse_device": "脉象仪",
}

ADVICE_TAIL = "服药期间忌生冷油腻；症状加重及时复诊。"


class EmrArgs(BaseModel):
    """无参数：结论全部来自会话状态。"""


def _first_user_text(state: AgentState) -> str:
    for message in state.get("messages") or []:
        if getattr(message, "type", "") == "human":
            text = str(getattr(message, "content", "") or "").strip()
            if text:
                return text
    return ""


def _present_illness(state: AgentState, deps: Deps) -> str:
    inference = state["inference"]
    atoms = deps.repo.atoms()
    buckets: dict[str, list[str]] = {}
    for atom_id, evidence in inference.active_evidence().items():
        record = atoms.get(atom_id)
        if record is None:
            continue
        axis = str(record.get("axis") or "问诊")
        buckets.setdefault(axis, []).append(str(record["name"]))
    parts = [f"{axis}：{'、'.join(names)}" for axis, names in buckets.items()]
    mentions = inference.mention_texts()
    if mentions:
        parts.append(f"另述：{'、'.join(mentions)}")
    turn = int(state.get("turn") or 0)
    if turn:
        parts.append(f"共 {turn} 轮问诊")
    return "；".join(parts) + "。" if parts else ""


def _prescription(result: Result) -> str:
    if not result.primary:
        return ""
    formula = result.primary[0]
    lines = [formula.name]
    if formula.composition:
        lines.append("组成：" + "、".join(formula.composition))
    if formula.dosage:
        lines.append("用法：" + formula.dosage)
    if formula.course:
        lines.append("疗程：" + formula.course)
    return "；".join(lines)


def _advice(result: Result) -> str:
    points = list(result.warnings)
    formula = result.primary[0] if result.primary else None
    if formula is not None:
        points.extend(formula.blocks)
    points.append(ADVICE_TAIL)
    return "；".join(dict.fromkeys(p for p in points if p))


def _syndrome(deps: Deps, syndrome_id: str) -> dict:
    try:
        return deps.repo.syndrome(syndrome_id) or {}
    except KeyError:
        return {}


def _diagnosis_text(name: str, syndrome: dict) -> str:
    """证型名 + 治法；指南的主症原文不塞进诊断栏（太长）。"""
    principle = str(syndrome.get("treatment_principle") or "").strip()
    base = name if name.endswith("证") else f"{name}证"
    return f"{base}；治法：{principle}" if principle else base


def _sources(syndrome: dict, formula) -> list[dict]:
    rows = [
        {
            "kind": "syndrome",
            "name": str(syndrome.get("name") or ""),
            "doc": str(item.get("doc") or ""),
            "clause": str(item.get("syndrome_clause") or ""),
        }
        for item in (syndrome.get("sources") or [])
        if isinstance(item, dict)
    ]
    rows.append({
        "kind": "formula",
        "name": formula.name,
        "evidence": formula.evidence_level,
        "strength": formula.strength,
    })
    return rows


def build(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: EmrArgs) -> ToolOutcome:
        require_tools(state, "generate_emr")
        require_stage(state, Stage.FORMULATED)

        inference = state["inference"]
        snapshot = inference.diagnosis
        result = inference.formulas
        if snapshot is None or snapshot.top is None:
            raise ToolError("step_not_ready", "尚未辨证，无法生成病历")
        if not isinstance(result, Result) or not result.primary:
            raise ToolError("step_not_ready", "尚未出方，无法生成病历")

        previous = state.get("emr")
        version = (previous.version + 1) if previous else 1
        generated_at = previous.generated_at if previous else datetime.now(
            timezone.utc).isoformat(timespec="seconds")

        syndrome = _syndrome(deps, snapshot.top.syndrome_id)
        formula = result.primary[0]
        doc = EmrDocument(
            chief_complaint=_first_user_text(state)[:60],
            present_illness=_present_illness(state, deps),
            diagnosis=_diagnosis_text(snapshot.top.name, syndrome),
            treatment_principle=str(syndrome.get("treatment_principle") or ""),
            prescription=_prescription(result),
            advice=_advice(result),
            sources=_sources(syndrome, formula),
            generated_at=generated_at,
            edited_at=None,
            version=version,
        )
        summary = f"已生成病历：{snapshot.top.name}／{formula.name}"
        envelope = success(state, summary, emr=doc.model_dump())
        return ToolOutcome(
            ok=True,
            summary=summary,
            message=envelope.message,
            update={"emr": doc, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="generate_emr",
        description=TOOL_DESCRIPTIONS["generate_emr"],
        args_model=EmrArgs,
        handler=handler,
    )
