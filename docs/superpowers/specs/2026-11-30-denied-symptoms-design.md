# 患者否认通道（A5）设计

日期：2026-11-30
状态：待实施
依据：`tcm_experiments/docs/ISSUE_REGISTER_2026-11-29.md` 的 A5（此前标 `未修`）

## 1. 背景

`EvidenceStatus` 只有 `active / removed_by_agent / removed_by_doctor`。
`remove` 的语义是「撤回自己录错的」，**不是否认**。患者说「别的倒没有」，下一轮仍可能被问同一项；
而且「为何不是脾胃湿热」在病历里没有留痕（Agent 自评 #4）。

登记册里的 A5 为此定了 `denied_by_agent` 方案（不参与判据、只抑制追问、留痕、支持翻供），
但一直因「前端面板口径要一起改」而暂缓。

**A12（追问跨轮重复）本轮不修。** 决定依据：患者没回答可能是因为问题太多没回过来，
此时再问一次是合理的；「要不要再问、怎么问」属于对话话术，交给 LLM 判断，
系统只负责记录「已确认」与「已否认」两类**确定性事实**。
因此不引入 `asked_history`，不改 `asked` 集合的来源，也不在 `render_context` 输出历史问题。

## 2. 目标与非目标

**目标**

1. Agent 能表达「患者明确说没有」，且不污染辨证。
2. 否认过的项不再进追问候选池。
3. 否认留痕（原话 + 理由），病历与面板可解释。
4. 前后端口径一致：与库外表述使用同一句「不参与辨证」。

**非目标**

- 不记录追问历史、不跨轮去重「问过但没答」的项——话术由 LLM 负责。
- 不让 denied 参与任何打分、出方、古籍召回、红旗以外的计算。
- 不做 `add_symptoms` 的建议原子字段——那是下一个 spec，依赖本轮提供「已否认」数据源。
- 不改 `FollowupRequest` 的公开契约（`questions` / `round`）。

## 3. 数据模型

```python
EvidenceStatus = Literal[
    "active", "denied_by_agent", "removed_by_agent", "removed_by_doctor"
]
```

`Evidence` 增加 `reason: str = ""`（原话继续放 `raw`）。

**不变量**

- `Evidence.active` 为 `False` 当且仅当 `status != "active"`。既有 `active_evidence()` /
  `active_ids()` 自动过滤 denied，无需改动。
- `denied` 与 `removed_*` 的区别在语义而非结构：`denied` 是「患者说没有」，
  `removed` 是「Agent 录错撤回」。两者都不参与辨证，但文案分开。
- 翻供：`add_symptoms` 按 `atom_id` 覆盖，`denied` 直接变 `active`；不额外写分支。
- 重复否认：按 `atom_id` 覆盖，只更新 `raw` / `reason`，保持幂等。

## 4. 工具：`exclude_symptom`

```python
class ExcludeSymptomArgs(BaseModel):
    items: list[SymptomItem] = Field(min_length=1)
    reason: str = Field(default="", description="否认理由，留痕用")
```

- 解析复用 `resolve_atom()`（**只认精确 id / 名称，不造原子**）；库外说法报 `unknown_atom`
  并提示改用 `record_other_mention`。
- 写 `Evidence(status="denied_by_agent", source="agent", raw=..., reason=..., confidence=1.0)`。
- 与 `add_symptoms` 一样，每次变更跑红旗扫描；命中则 `halted`。
- `with_evidence()` 已清空下游结论并置 `Stage.NORMALIZED`，本工具不额外写状态倒退逻辑。
- 在 `AgentState.allowed_tools` 的证据阶段集合里加入 `exclude_symptom`；
  `prompts.TOOL_DESCRIPTIONS` 加对应描述，明确「不参与辨证，只用于避重复追问与留痕」。

## 5. 追问过滤

`_questions_from_candidates` 对每条缺失项计算 `matched_atoms`：

- 若 `matched_atoms` 非空且**全部**在 `state.evidence` 里为 `denied_by_agent` → 跳过。
- 若只有部分被否认 → 保留该项（其余原子仍可能回答）。
- 现有 `asked_set` 逻辑（只看上一轮）**保持不变**：问过未答的项下一轮仍可能被问，
  这是刻意选择，不是遗漏。

## 6. 红旗

`red_flag_text()` 纳入 denied 项的 `raw`，与库外表述同口径：
「红旗覆盖面宁宽勿窄」，患者说出的原话不能因为被否认就跳过警示词扫描。

## 7. 模型可见文本

`render_context` 末尾追加一段（仅当非空）：

```
患者否认（不参与辨证）：<原子名（原话/理由）>
```

文案逐字固定，测试断言整句。**不输出「已问过」清单**；`_questions()` 仍只返回当前轮问题。

## 8. 前端

`src/components/panel/EvidenceTab.vue`：

- 新增「患者否认」灰显区，样式与 `.row.removed` 一致。
- 文案固定为：**「只用于追问避重与留档，不参与辨证。」**，与「原文摘录」的口径放在一起。
- 每行显示原子名、来源标记 `Agent`、原话（`raw`）与理由（`reason`）。
- 删除按钮只对 `status === "active"` 显示（现有逻辑已如此，不改）。
- **不新增「已问过（未答）」区**。
- API 契约不变：后端 `view.py` 已把 `status` 透出，前端按 `status === "denied_by_agent"` 分组。

## 9. 测试

| 层 | 断言 |
|---|---|
| 状态 | denied 不进 `active_ids()` / `active_evidence()`；翻供后恢复 active；重复否认幂等 |
| 工具 | 精确匹配、留 raw/reason、库外名报 `unknown_atom`、红旗命中路径 |
| 追问 | `matched_atoms` 全 denied 的缺失项不进候选；部分 denied 仍保留；问过未答的项下一轮仍可问 |
| 判定 | denied 不改变 `DiagnosisSnapshot` 与出方结果；既有 433+ 用例不回归 |
| 渲染 | denied 文案逐字断言；空时不输出；无「已问过」段 |
| 前端 | `EvidenceTab` 否认区渲染、灰显、文案；`npm run build` 通过 |

## 10. 迁移与风险

- `Evidence.reason` 新增默认值 `""`，旧 checkpoint 读回无需迁移。
- 前端构建产物需重新 `npm run build` 才能看到新分区；发布包 `2026.11.30.1` 不含前端。
- 风险：denied 进入 `red_flag_text()` 会让「否认的红线症状」也触发拦截。这是既定口径
  （覆盖面宁宽勿窄），本轮不改；若临床上需要豁免，另开条目。
- 登记册 A12 应同步标记为**不修（话术交 LLM）**，避免以后又被当成待办捡起来。

## 11. 后续

`add_symptoms` 成功返回增加建议原子字段：检索刚添加原子关联的证型，按
「已添加主症 / 已添加次症 / 已否认主症 / 已否认次症」排序取第一个证型，
取其未添加的主症、次症各一个返回；无则不带该字段。本轮 A5 落地后才有「已否认」数据源，
另行 brainstorming 与 spec。
