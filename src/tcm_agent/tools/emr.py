"""``generate_emr``：把会话结论拼成电子病历正文。

不调模型：病历必须与面板结论逐字一致，且工具 handler 是同步函数，调模型会堵
事件循环。患者表头不在这里拼——那属于 API 层。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from tcm_inference.domain.result import Result
from tcm_inference.domain.state import SelectedFormula, Stage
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

# 开场白不是主诉。首句落在这些词上时不能直接抄进病历。
_GREETINGS = frozenset({
    "你好", "您好", "医生好", "医生你好", "医生您好", "在吗", "在么",
    "hi", "hello", "哈喽", "喂", "谢谢",
})
_PUNCT = re.compile(r"[\s，,。.！!？?~～、；;：:]+")


class EmrArgs(BaseModel):
    """主诉由 Agent 概括，其余字段全部来自会话状态。"""

    chief_complaint: str | None = Field(
        default=None,
        description=(
            "主诉，一句话：主要症状 + 病程，如「胃脘胀痛反复 3 个月，加重 1 周」。"
            "要概括，不要照抄患者原话、不要把寒暄当主诉。留空则退回取第一条患者消息。"
        ),
    )


def _first_user_text(state: AgentState) -> str:
    for message in state.get("messages") or []:
        if getattr(message, "type", "") == "human":
            text = str(getattr(message, "content", "") or "").strip()
            if text:
                return text
    return ""


def _looks_like_complaint(text: str) -> bool:
    core = _PUNCT.sub("", text or "")
    return len(core) >= 4 and core.lower() not in _GREETINGS


def _complaint_fallback(state: AgentState, deps: Deps) -> str:
    """没有主诉时的兜底：先用首句，首句是寒暄时退回用证据原子拼一句。

    「你好」生成出来的主诉没有意义，而空着在病历上更糟；用已录入的前两个
    原子名拼一句，至少与现病史同源。
    """
    first = _first_user_text(state)
    if _looks_like_complaint(first):
        return first[:60]
    atoms = deps.repo.atoms()
    names: list[str] = []
    for atom_id in state["inference"].active_evidence():
        record = atoms.get(atom_id)
        if record:
            names.append(str(record["name"]))
        if len(names) == 2:
            break
    return "、".join(names)


def _chief_complaint(state: AgentState, deps: Deps, given: str | None) -> str:
    """主诉优先级：Agent 概括 > 首句（须像主诉）> 证据原子拼接。"""
    text = (given or "").strip()
    return text[:60] if text else _complaint_fallback(state, deps)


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


def _prescription(selected: SelectedFormula) -> str:
    lines = [selected.name]
    if selected.composition:
        lines.append("组成：" + "、".join(selected.composition))
    if selected.dosage:
        lines.append("用法：" + selected.dosage)
    if selected.usage:
        lines.append("服法：" + selected.usage)
    return "；".join(lines)


def _advice(result: Result, selected: SelectedFormula) -> str:
    points = list(result.warnings)
    formula = result.primary[0] if result.primary else None
    if formula is not None:
        points.extend(formula.blocks)
    if selected.source == "ancient" and selected.disclaimer:
        points.append(selected.disclaimer)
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


def _sources(syndrome: dict, selected: SelectedFormula) -> list[dict]:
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
        "name": selected.name,
        "evidence": getattr(selected, "evidence_level", ""),
        "strength": getattr(selected, "strength", ""),
    })
    return rows


def build(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: EmrArgs) -> ToolOutcome:
        require_tools(state, "generate_emr")
        require_stage(state, Stage.FORMULATED)

        inference = state["inference"]
        selected = inference.selected_formula
        if selected is None:
            raise ToolError(
                "no_formula_selected", "请先在方剂面板选一首方再生成病历"
            )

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
        doc = EmrDocument(
            chief_complaint=_chief_complaint(state, deps, args.chief_complaint),
            present_illness=_present_illness(state, deps),
            diagnosis=_diagnosis_text(snapshot.top.name, syndrome),
            treatment_principle=str(syndrome.get("treatment_principle") or ""),
            prescription=_prescription(selected),
            advice=_advice(result, selected),
            sources=_sources(syndrome, selected),
            generated_at=generated_at,
            edited_at=None,
            version=version,
        )
        summary = f"已生成病历：{snapshot.top.name}／{selected.name}"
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
