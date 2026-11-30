# 患者否认通道与追问历史（A5 + A12）设计

日期：2026-11-30
状态：待实施
依据：`tcm_experiments/docs/ISSUE_REGISTER_2026-11-29.md` 的 A5、A12（此前均标 `未修`）

## 1. 背景

两个独立的追问缺陷，合在同一轮做，因为它们的修法互补：

**A5 缺「患者否认」通道**：`EvidenceStatus` 只有 `active / removed_by_agent / removed_by_doctor`。
`remove` 的语义是「撤回自己录错的」，不是否认。患者说「别的倒没有」，下一轮仍可能被问同一项；
而且「为何不是脾胃湿热」在病历里没有留痕（Agent 自评 #4）。

**A12 追问只避连续两轮重复**：`FollowupRequest` 只存当前轮 `questions`，
`followup.run` 的 `asked_set` 由上一轮构造。第 1 轮问 → 第 2 轮被挡 → 第 3 轮 `prev` 换成第 2 轮，
该项又回到缺失池，**再问一遍**。Agent 侧 `render_context._questions()` 也只输出当前轮，
模型只能靠 messages 记忆。

## 2. 目标与非目标

**目标**

1. Agent 能表达「患者明确说没有」，且不污染辨证。
2. 否认过的项永不再问；问过但未答的项跨任意轮不再问。
3. 否认留痕（原话 + 理由），病历与面板可解释。
4. 前后端口径一致：与库外表述使用同一句「不参与辨证」。

**非目标**

- 不让 denied 参与任何打分、出方、古籍召回、红旗以外的计算。
- 不在前端展示「已问过（未答）」（仅模型可见）。
- 不做 `add_symptoms` 的建议原子字段——那是下一个 spec，依赖本轮 A5 提供「已排除」数据源。
- 不改 `FollowupRequest` 的公开契约（`questions` / `round`）。

## 3. 数据模型

```python
EvidenceStatus = Literal[
    "active", "denied_by_agent", "removed_by_agent", "removed_by_doctor"
]

class InferenceState(BaseModel):
    asked_history: tuple[str, ...] = ()   # 去重保序，跨轮累积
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
- 不写 `stage` 倒退逻辑之外的状态（`with_evidence()` 已清空下游结论并置 `Stage.NORMALIZED`）。
- 在 `AgentState.allowed_tools` 的证据阶段集合里加入 `exclude_symptom`；
  `prompts.TOOL_DESCRIPTIONS` 加对应描述，明确「不参与辨证，只用于避重复追问与留痕」。

## 5. 追问链路

### 5.1 `followup.run`

```
prev = _previous(state)
asked_history = dedup(state.asked_history + prev.questions)   # 追加，不覆盖
asked_set = set(asked_history)
```

输出仍写回 `state.followup`（当前轮的 `FollowupRequest`），
`asked_history` 写回 `InferenceState`。`MAX_QUESTIONS = 5` 不变。

### 5.2 候选过滤

`_questions_from_candidates` 对每条缺失项计算 `matched_atoms`：

- 若 `matched_atoms` 非空且**全部**在 `state.evidence` 里为 `denied_by_agent` → 跳过。
- 若只有部分被否认 → 保留该项（其余原子仍可能回答）。
- 已问过的项由 `asked_set` 过滤，逻辑不变，只是集合扩大到历史全集。

### 5.3 红旗

`red_flag_text()` 纳入 denied 项的 `raw`，与库外表述同口径：
「红旗覆盖面宁宽勿窄」，患者说出的原话不能因为被否认就跳过警示词扫描。

## 6. 模型可见文本

`render_context` 末尾追加两段（仅当非空）：

```
已问过（未答）：<按 asked_history 顺序，顿号连接>
患者否认（不参与辨证）：<原子名（原话/理由）>
```

文案逐字固定，测试断言整句。`_questions()` 仍只返回当前轮问题，不改为历史。

## 7. 前端

`src/components/panel/EvidenceTab.vue`：

- 新增「患者否认」灰显区，样式与 `.row.removed` 一致。
- 文案固定为：**「只用于追问避重与留档，不参与辨证。」**，与「原文摘录」的口径放在一起。
- 每行显示原子名、来源标记 `Agent`、原话（`raw`）与理由（`reason`）。
- 删除按钮只对 `status === "active"` 显示（现有逻辑已如此，不改）。
- **不新增「已问过（未答）」区**——该信息只给模型。
- API 契约不变：后端 `view.py` 已把 `status` 透出，前端按 `status === "denied_by_agent"` 分组。

## 8. 测试

| 层 | 断言 |
|---|---|
| 状态 | denied 不进 `active_ids()` / `active_evidence()`；翻供后恢复 active；重复否认幂等 |
| 工具 | 精确匹配、留 raw/reason、库外名报 `unknown_atom`、红旗命中路径 |
| 追问 | 跨 3 轮不重问；`matched_atoms` 全 denied 的缺失项不进候选；部分 denied 仍保留；`asked_history` 去重保序 |
| 判定 | denied 不改变 `DiagnosisSnapshot` 与出方结果；既有 433+ 用例不回归 |
| 渲染 | 两段文案逐字断言；空时不输出 |
| 前端 | `EvidenceTab` 否认区渲染、灰显、文案；`npm run build` 通过 |

## 9. 迁移与风险

- `InferenceState` 新增字段有默认值 `()`，旧 checkpoint 读回无需迁移。
- `Evidence.reason` 新增默认值 `""`，同理。
- 前端构建产物需重新 `npm run build` 才能看到新分区；发布包 `2026.11.30.1` 不含前端。
- 风险：denied 进入 `red_flag_text()` 会让「否认的红线症状」也触发拦截。这是既定口径
  （覆盖面宁宽勿窄），本轮不改；若临床上需要豁免，另开条目。

## 10. 后续

`add_symptoms` 成功返回增加建议原子字段：检索刚添加原子关联的证型，按
「已添加主症 / 已添加次症 / 已否认主症 / 已否认次症」排序取第一个证型，
取其未添加的主症、次症各一个返回；无则不带该字段。本轮 A5 落地后才有「已否认」数据源，
另行 brainstorming 与 spec。
