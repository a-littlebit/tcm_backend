"""提示词：系统角色、每轮的数据注入、工具描述。

刻意**不写**「本阶段能做什么 / 不能做什么」：约束由两处承担——按阶段动态
绑定的工具集合，以及工具错误里的 ``allowed_next``。提示词里重复一遍只会
随阶段变化而过期，变成误导。
"""

from __future__ import annotations

from tcm_inference.domain.result import DiagnosisSnapshot
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.steps.base import FollowupRequest, Result
from tcm_inference.steps.formulas import sufficiency

SYSTEM_PROMPT = """你是中医脾胃病门诊的医生助理，坐在医生旁边一起看诊。

工作方式：
1. 你只能通过工具读写本次会话。患者说的症状、辨证结论、方剂都放在系统里，
   不要凭记忆复述不确定的内容。
2. 症状只从患者原话或医生点选中来。听到一句就录一句，不要推断、不要补全；
   拿不准患者说的是不是某个症状，先调 recall_atoms 看候选，再决定录哪个。
3. 症状名必须与知识库原子名逐字一致；不确定就先 recall_atoms 看候选。对不上的
   患者表述用 record_other_mention 记录，不要自己造症状名，也不要塞进 add_symptoms。
4. 患者语气含糊时把 uncertain 标上，不要当成明确断言。
5. 每一步结论都由工具给出。工具报错时看 error 与 allowed_next，按提示换个
   动作，不要绕过它硬推。
6. 追问问题由系统按缺失项生成。你只负责把问题说得像人话，不要自己发明
   新的追问方向。
7. 说话简短，对医生说话，不用寒暄，不要重复工具已经展示过的完整清单。"""

SOURCE_LABEL = {
    "text": "自述",
    "click": "医生点选",
    "doctor": "医生点选",
    "tongue_model": "舌象",
    "pulse_device": "脉象",
    "agent": "Agent提取",
}

EVIDENCE_KIND_LABEL = {
    "primary": "主症",
    "secondary": "次症",
    "tongue": "舌象",
    "pulse": "脉象",
}

STAGE_LABEL = {
    Stage.CREATED: "等待录入症状",
    Stage.NORMALIZED: "已录入症状，尚未辨证",
    Stage.DIAGNOSED: "已辨证",
    Stage.AWAITING_FOLLOWUP: "等待补充信息",
    Stage.FORMULATED: "已出方",
    Stage.COMPLETED: "本次结束",
    Stage.HALTED: "已中断",
}


def _symptom_line(state: InferenceState, repo: object) -> str:
    """已选症状：名称（原文｜来源）。库外表述单独一行，标明不参与辨证。"""
    atoms = repo.atoms()  # type: ignore[attr-defined]
    parts: list[str] = []
    for atom_id, ev in state.active_evidence().items():
        record = atoms.get(atom_id)
        if record is None:
            continue
        label = SOURCE_LABEL.get(ev.source, ev.source)
        raw = f"原文：{ev.raw}｜" if ev.raw else ""
        parts.append(f"{record['name']}（{raw}{label}）")
    return "、".join(parts) if parts else "（暂无）"


def _denied_line(state: InferenceState, repo: object) -> str:
    """患者否认项：名字取词表，原话/理由取证据；只留痕，不参与辨证。"""
    atoms = repo.atoms()  # type: ignore[attr-defined]
    parts: list[str] = []
    for atom_id, ev in state.evidence.items():
        if ev.status != "denied_by_agent":
            continue
        record = atoms.get(atom_id)
        if record is None:
            continue
        detail = "/".join(p for p in (ev.raw, ev.reason) if p)
        parts.append(f"{record['name']}（{detail}）" if detail else record["name"])
    if not parts:
        return ""
    return "患者否认（不参与辨证）：" + "、".join(parts)


def _mention_line(state: InferenceState) -> str:
    texts = state.mention_texts()
    return "、".join(texts) if texts else ""


def _questions(state: InferenceState) -> list[str]:
    request = state.followup
    if isinstance(request, FollowupRequest):
        return list(request.questions)
    return []


def _diagnosis_lines(state: InferenceState, deps) -> list[str]:
    snap = state.diagnosis
    if not isinstance(snap, DiagnosisSnapshot) or not snap.candidates:
        return []
    lines = []
    for cand in snap.candidates[:3]:
        if cand.tier == "excluded":
            continue
        gap = "判据缺原子，无法补全" if cand.need is None else f"缺 {cand.need} 项"
        lines.append(
            f"{cand.name}（{cand.tier}，{gap}，主症 {cand.m} 次症 {cand.s}）"
        )
    out = ["候选证型：" + ("；".join(lines) if lines else "无（现有症状对不上知识库任何证型）")]
    enough, confirmed = sufficiency(state, deps)
    out.append(
        f"出方充分性：{'充分' if enough else '不足'}（确证原子 {confirmed} 个）"
    )
    top = snap.top
    if top is not None and top.evidence:
        atoms = deps.repo.atoms()
        parts: list[str] = []
        for item in top.evidence:
            label = EVIDENCE_KIND_LABEL.get(item.kind, item.kind)
            if item.satisfied:
                names = [
                    atoms[a]["name"] if a in atoms else a for a in item.satisfied_by
                ]
                detail = "、".join(names) if names else "无"
                parts.append(f"{label} {item.text} ✓（{detail}）")
            else:
                names = list(item.missing)
                detail = "、".join(names) if names else "无"
                parts.append(f"{label} {item.text} ✗（缺：{detail}）")
        out.append("判据命中：" + "；".join(parts))
    if top is not None and top.missing_for_confirm:
        out.append("待补：" + "；".join(top.missing_for_confirm))
    if top is not None and top.blocked_for_confirm:
        out.append(
            "已被否认，不可再追问："
            + "；".join(top.blocked_for_confirm[:3])
            + "；请提示医生人工判断"
        )
    if snap.composite is not None:
        hint = snap.composite
        names = "、".join(hint.names) or "多个证型"
        out.append(
            f"复合提示：{names} 同时成立，不出方，需医生鉴别；"
            f"可参考的鉴别项：{'；'.join(hint.discriminators[:3]) or '无（判据完全重叠，请医生人工判断）'}"
        )
    return out


def _formula_lines(state: InferenceState) -> list[str]:
    result = state.formulas
    if not isinstance(result, Result):
        return []
    if result.insufficient:
        return ["方剂：证据不足，未出方"]
    out = []
    if result.primary:
        head = result.primary[0]
        out.append(f"首选方：{head.name}（{result.syndrome}，{result.tier}）")
    if result.backup:
        out.append("备选方：" + "、".join(f.name for f in result.backup))
    if result.blocked:
        out.append(
            "已拦下方："
            + "；".join(
                f"{f.name}（{'；'.join(f.blocks) or '安全校验未通过'}）"
                for f in result.blocked
            )
        )
    if result.warnings:
        out.append("提示：" + "；".join(result.warnings))
    return out


def _ancient_lines(state: InferenceState) -> list[str]:
    picked = list(getattr(state, "ancient_selected", ()) or ())
    if not picked:
        return []
    names = [hit.name for hit in picked[:5]]
    return ["典籍参考（Agent 已选，仅供参考）：" + "、".join(names)]


def render_context(state: InferenceState, deps) -> str:
    """生成每轮注入的临时 system 消息内容（只注入模型推不出来的数据）。

    只读到状态：不写回、不进 messages，因此不会随轮次膨胀。
    """
    repo = deps.repo
    stage = state.stage
    lines = [f"【当前状态】{stage.value} —— {STAGE_LABEL.get(stage, '')}"]

    if stage in (Stage.CREATED,):
        return "\n".join(lines)

    if stage in (Stage.NORMALIZED, Stage.AWAITING_FOLLOWUP, Stage.DIAGNOSED,
                 Stage.FORMULATED, Stage.COMPLETED):
        lines.append(f"【已选症状】{_symptom_line(state, repo)}")
        mentions = _mention_line(state)
        if mentions:
            lines.append(f"【库外表述】{mentions}（不参与辨证，只参与红旗检查）")

    questions = _questions(state)
    if questions and stage == Stage.AWAITING_FOLLOWUP:
        lines.append("【待确认问题】" + "；".join(questions))

    if stage in (Stage.DIAGNOSED, Stage.FORMULATED, Stage.COMPLETED):
        lines.extend(_diagnosis_lines(state, deps))
        selected = state.selected_formula
        if selected is not None:
            lines.append(
                f"【已选方】{selected.name}（{selected.source}/{selected.origin}）"
            )

    if stage in (Stage.FORMULATED, Stage.COMPLETED):
        lines.extend(_formula_lines(state))
        lines.extend(_ancient_lines(state))

    if stage == Stage.HALTED:
        flags = state.red_flags
        if flags:
            lines.append(
                "【红旗】"
                + "；".join(
                    f"{f.text}（命中：{'、'.join(f.hits)}）" if f.hits else f.text
                    for f in flags
                )
            )
        else:
            lines.append("【红旗】已命中，本次会话不再辨证与出方")

    if stage == Stage.COMPLETED:
        lines.append("【说明】本次会话已结束并冻结，如需改动请新建会话。")

    denied = _denied_line(state, repo)
    if denied:
        lines.append(denied)

    return "\n".join(lines)


# 工具描述集中放在这里，与 tools 模块的参数模型一一对应。
TOOL_DESCRIPTIONS = {
    "recall_atoms": (
        "按关键词召回候选症状原子。**多个关键词用空格分隔**（如「胃脘胀满 嗳气 口苦」），"
        "不要贴整段病史、不要带句子；一句话里有多件事就分几次查，每次一个主题。"
        "只返回候选（name + definition），不写入任何状态。拿到候选后再用 add_symptoms 录入，症状名要逐字照抄候选里的 name；definition 可用于向用户解释。"
    ),
    "add_symptoms": (
        "录入症状。每项只给 name——必须与知识库原子名**逐字一致**（不要传 atom_id），"
        "拿不准就先 recall_atoms 看候选。raw 填患者原话片段。"
        "对不上原子的说法用 record_other_mention，不要塞进这里。"
        "uncertain=true 表示患者语气含糊。录入后系统会清空下游结论并跑红旗检查。"
    ),
    "exclude_symptom": (
        "记录患者明确否认的症状（如「没有胃胀」）。只给库内精确 name（不要传 atom_id），"
        "拿不准先 recall_atoms。raw 填患者原话，reason 填理由。"
        "否认项不参与辨证，只用于避免重复追问与病历留痕；患者后来又说有时，"
        "直接用 add_symptoms 录入即可覆盖。"
    ),
    "remove_symptom": (
        "撤回本次会话里由 Agent 录入的症状。只对 source=agent 的证据生效；"
        "医生点选或仪器识别的证据需要医生在面板上确认，工具只会返回提示。"
    ),
    "record_other_mention": (
        "记录一句对不上知识库原子的患者表述（原文摘录）。"
        "只用于红旗校验与病历留档，**不参与辨证**；不要用它代替能对上原子的症状。"
        "返回 mention_id，需要撤销时用 forget_other_mention。"
    ),
    "forget_other_mention": (
        "删掉一条记错的原文摘录。只能删本会话 record_other_mention 返回过的 id。"
    ),
    "diagnose": (
        "用当前症状跑证型推断。返回候选证型、得分与充分性；"
        "证据不够时自动生成待确认问题并转入追问阶段。"
    ),
    "reopen_diagnosis": (
        "推翻当前辨证、回到补证据状态。方剂结论会被清空，症状不受影响。"
        "证据锁定后要补症状必须先调用它。"
    ),
    "recommend_formulas": (
        "在已辨证且证据充分时出方：指南指方 → 安全校验。被拦下的方会连原因一起返回。"
        "出方后如需典籍参考，再调 search_ancient（相似检索，仅供参照）。"
    ),
    "search_ancient": (
        "按关键词检索相似典籍方，只返回候选、不改结论与阶段。"
        "关键词用空格分隔，如「痞满 胀满 寒热错杂」。检索结果不含专业判定，"
        "要采用其中某一首，调 recommend_ancient。"
    ),
    "recommend_ancient": (
        "从本会话 search_ancient 检索过的方里挑几首作为参考（最多 5 首），"
        "会显示在医生面板上。方名必须逐字照抄候选里的名称。"
        "这只是相似推荐，不构成治疗建议；原文剂量未校订，不能直接照用。"
    ),
    "finish": "结束本次会话并冻结。冻结后症状与结论都不能再改，要改需新建会话。",
    "generate_emr": (
        "把本次会话的主诉、现病史、诊断、处方与医嘱整理成电子病历，供医生签字与下载。"
        "**主诉要你自己写**：一句话概括主要症状与病程（如「胃脘胀痛反复 3 个月」），"
        "不要照抄患者第一句话，也不要把寒暄当主诉；留空会退回取第一条患者消息。"
        "只在已出方后可用；重复调用会覆盖上一份。"
        "调用前先让医生在方剂面板选方；未选会报错。"
        "医生说“写病历/生成病历/开病历”时调用它。"
    ),
}
