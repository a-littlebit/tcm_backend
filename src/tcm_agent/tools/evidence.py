"""``add_symptoms`` / ``remove_symptom``：证据的写入与撤回。

三条硬规则：

1. **不抢证据**：医生点选与仪器识别的证据不被 Agent 覆盖，只提示已存在。
2. **不造原子**：``add_symptoms`` 只认精确原子名与 id，解析不出就报错，绝不自己
   造一个；库外说法走 ``record_other_mention`` 记成原文摘录，不参与辨证，但参与
   红旗扫描。
3. **删不销账**：撤回只把 ``status`` 改成 ``removed_by_agent``，原值与来源留在
   账上，面板灰显；只有 ``source=agent`` 的证据允许撤回。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.steps import redflag as redflag_step
from tcm_inference.steps.base import Deps
from tcm_inference.suggestions import suggest_next_atoms

from ..prompts import TOOL_DESCRIPTIONS
from ..state import AgentState
from .base import (
    ToolError,
    ToolOutcome,
    ToolSpec,
    require_editable,
    require_tools,
    success,
)


class SymptomItem(BaseModel):
    name: str | None = Field(
        default=None, description="症状名，须与知识库原子名逐字一致"
    )
    raw: str | None = Field(default=None, description="患者原话片段")
    uncertain: bool = Field(default=False, description="语气含糊时为 true")


class AddSymptomsArgs(BaseModel):
    items: list[SymptomItem] = Field(min_length=1, description="要录入的症状")


class ExcludeSymptomArgs(BaseModel):
    items: list[SymptomItem] = Field(min_length=1, description="患者明确否认的症状")
    reason: str = Field(default="", description="否认理由，留痕用")


class RemoveSymptomArgs(BaseModel):
    atom_id: str = Field(description="要撤回的原子 id")
    reason: str = Field(default="", description="撤回原因，写进审计")


class RecordMentionArgs(BaseModel):
    text: str = Field(min_length=1, description="患者原话里对不上知识库原子的那一句")


class ForgetMentionArgs(BaseModel):
    mention_id: str = Field(description="record_other_mention 返回的 id")


def resolve_atom(repo, atom_id: str | None, name: str | None) -> str:
    """解析成知识库原子 id。只认 id 与**精确**名称，不做任何模糊匹配。

    上游 ``recall_atoms`` 返回的就是原子名，工具描述也要求逐字照抄；既然已有
    唯一标识，下游再猜只会制造「看起来正常、其实丢了一项」的静默错误。
    """
    atoms = repo.atoms()
    if atom_id:
        if atom_id in atoms:
            return atom_id
        raise ToolError("unknown_atom", f"原子 id {atom_id} 不在知识库")
    term = (name or "").strip()
    if not term:
        raise ToolError(
            "missing_name",
            "症状项必须给 atom_id 或精确 name；库外表述请改用 record_other_mention",
        )
    for aid, rec in atoms.items():
        if rec["name"] == term:
            return aid
    raise ToolError(
        "unknown_atom",
        f"「{term}」不在库内。先 recall_atoms 确认候选名再逐字照抄；"
        "若确属库外表述，改用 record_other_mention",
    )


def _merge_one(
    state: InferenceState, repo, item: SymptomItem, turn: int
) -> tuple[InferenceState, str, str]:
    """录入一项。返回 ``(新状态, 标记, atom_id)``。"""
    raw = (item.raw or "").strip() or None
    atom_id = resolve_atom(repo, None, item.name)

    existing = state.evidence.get(atom_id)
    if existing is not None and existing.status == "denied_by_agent":
        # 患者明确否认过：Agent 不能靠重新录入把它翻回 active。
        # 医生改判走面板接口（不经过本工具）。
        return state, "denied", atom_id
    if existing is not None and existing.active and existing.source != "agent":
        # 医生点选 / 舌象 / 脉象：Agent 只能建议，不能覆盖
        return state, "skipped", atom_id

    confidence = 0.75 if item.uncertain else 1.0
    if existing is not None and existing.active:
        confidence = max(confidence, existing.confidence)
    evidence = Evidence(
        atom_id=atom_id,
        source="agent",
        confidence=confidence,
        raw=raw or (existing.raw if existing is not None else None),
    )
    return state.with_evidence(evidence), "added", atom_id


def _outcome_with_update(
    outcome: ToolOutcome, state: AgentState, inference: InferenceState
) -> ToolOutcome:
    update = {
        "inference": inference,
        "version": int(state.get("version") or 0) + 1,
    }
    return ToolOutcome(
        ok=outcome.ok, summary=outcome.summary, message=outcome.message, update=update
    )


def _modality_reminders(state: InferenceState, repo) -> list[str]:
    """舌象/脉象缺失时给 Agent 的提醒文案（只读证据，不写状态）。"""
    axes = {
        repo.atoms().get(aid, {}).get("axis")
        for aid in state.active_ids()
    }
    reminders: list[str] = []
    if "舌象" not in axes:
        reminders.append("请提醒用户录入舌象")
    if "脉象" not in axes:
        reminders.append("请提醒用户录入脉象")
    return reminders


def build_add(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: AddSymptomsArgs) -> ToolOutcome:
        require_tools(state, "add_symptoms")
        require_editable(state)
        turn = int(state.get("turn") or 0)

        current = state["inference"]
        added: list[str] = []
        skipped: list[str] = []
        denied: list[str] = []
        for item in args.items:
            current, mark, key = _merge_one(current, deps.repo, item, turn)
            if mark == "added":
                added.append(key)
            elif mark == "denied":
                denied.append(key)
            else:
                skipped.append(key)

        flagged = redflag_step.run(current, deps, current.profile)  # 每次证据变更都跑红旗
        halted = flagged.stage == Stage.HALTED

        parts = [f"录入 {len(added)} 项"]
        if denied:
            parts.append(
                f"患者已否认，未写入 {len(denied)} 项（如属误判，请医生在面板改判）"
            )
        if skipped:
            parts.append(f"已存在（非 Agent 来源，未覆盖）{len(skipped)} 项")
        if halted:
            parts.append("命中红旗，已中断")

        suggested = [] if halted else suggest_next_atoms(flagged, deps.repo, added)
        reminders = _modality_reminders(flagged, deps.repo)
        outcome = success(
            flagged,
            "，".join(parts),
            added=added,
            skipped=skipped,
            denied=denied,
            halted=halted,
            red_flags=[hit.text for hit in flagged.red_flags],
            **({"suggested_atoms": suggested} if suggested else {}),
            **({"reminders": reminders} if reminders else {}),
        )
        return _outcome_with_update(outcome, state, flagged)

    return ToolSpec(
        name="add_symptoms",
        description=TOOL_DESCRIPTIONS["add_symptoms"],
        args_model=AddSymptomsArgs,
        handler=handler,
    )


def build_exclude(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: ExcludeSymptomArgs) -> ToolOutcome:
        require_tools(state, "exclude_symptom")
        require_editable(state)

        current = state["inference"]
        denied: list[str] = []
        for item in args.items:
            atom_id = resolve_atom(deps.repo, None, item.name)
            current = current.with_evidence(Evidence(
                atom_id=atom_id,
                source="agent",
                status="denied_by_agent",
                confidence=1.0,
                raw=(item.raw or "").strip() or None,
                reason=args.reason,
            ))
            denied.append(atom_id)

        flagged = redflag_step.run(current, deps, current.profile)
        halted = flagged.stage == Stage.HALTED
        outcome = success(
            flagged,
            f"记录患者否认 {len(denied)} 项（不参与辨证）" + ("，命中红旗，已中断" if halted else ""),
            denied=denied,
            reason=args.reason,
            halted=halted,
            red_flags=[hit.text for hit in flagged.red_flags],
        )
        return _outcome_with_update(outcome, state, flagged)

    return ToolSpec(
        name="exclude_symptom",
        description=TOOL_DESCRIPTIONS["exclude_symptom"],
        args_model=ExcludeSymptomArgs,
        handler=handler,
    )


def build_remove(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: RemoveSymptomArgs) -> ToolOutcome:
        require_tools(state, "remove_symptom")
        require_editable(state)

        current = state["inference"]
        atom_id = resolve_atom(deps.repo, args.atom_id, args.atom_id)
        evidence = current.evidence.get(atom_id)
        if evidence is None or not evidence.active:
            raise ToolError("unknown_evidence", f"账上没有有效的 {atom_id}")
        if evidence.source != "agent":
            origin = "医生点选" if evidence.source in ("doctor", "click") else "仪器识别"
            raise ToolError(
                "forbidden_doctor_evidence",
                f"{atom_id} 来自{origin}，需医生在面板确认后才能撤回",
                requires_confirmation=True,
            )

        after = current.with_evidence(
            evidence.model_copy(update={"status": "removed_by_agent"})
        )
        after = redflag_step.run(after, deps, after.profile)
        name = deps.repo.atoms().get(atom_id, {}).get("name", atom_id)

        outcome = success(
            after,
            f"已撤回 {name}",
            removed=[atom_id],
            reason=args.reason,
            halted=after.stage == Stage.HALTED,
        )
        return _outcome_with_update(outcome, state, after)

    return ToolSpec(
        name="remove_symptom",
        description=TOOL_DESCRIPTIONS["remove_symptom"],
        args_model=RemoveSymptomArgs,
        handler=handler,
    )


def build_record_mention(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: RecordMentionArgs) -> ToolOutcome:
        require_tools(state, "record_other_mention")
        require_editable(state)

        text = (args.text or "").strip()
        if not text:
            raise ToolError("empty_mention", "库外表述不能为空")

        current = state["inference"]
        after = current.with_other_mention(text, turn=int(state.get("turn") or 0))
        after = redflag_step.run(after, deps, after.profile)  # 库外表述参与红旗扫描
        mention = after.other_mentions[-1]

        outcome = success(
            after,
            "已记录 1 条原文摘录",
            mention_id=mention.mention_id,
            text=mention.text,
            note="仅用于红旗校验与留档，不参与辨证",
            halted=after.stage == Stage.HALTED,
        )
        return _outcome_with_update(outcome, state, after)

    return ToolSpec(
        name="record_other_mention",
        description=TOOL_DESCRIPTIONS["record_other_mention"],
        args_model=RecordMentionArgs,
        handler=handler,
    )


def build_forget_mention(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: ForgetMentionArgs) -> ToolOutcome:
        require_tools(state, "forget_other_mention")
        require_editable(state)

        current = state["inference"]
        after = current.without_mention(args.mention_id)
        if after is current:
            raise ToolError(
                "unknown_mention",
                f"没有 id 为 {args.mention_id} 的原文摘录",
            )

        outcome = success(
            after,
            "已删除 1 条原文摘录",
            removed=args.mention_id,
            halted=after.stage == Stage.HALTED,
        )
        return _outcome_with_update(outcome, state, after)

    return ToolSpec(
        name="forget_other_mention",
        description=TOOL_DESCRIPTIONS["forget_other_mention"],
        args_model=ForgetMentionArgs,
        handler=handler,
    )
