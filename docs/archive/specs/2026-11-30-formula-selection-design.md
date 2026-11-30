# 病历选方改为医生面板选择

日期：2026-11-30
状态：待实施
可视化草图：`tcm/.superpowers/brainstorm/1254-1796029231/content/formula-picker.html`（用户选 A）

## 1. 目标

把「病历用哪首方」从系统自动取 `primary[0]` 改为**医生在面板上显式选择**，并把选中方注入会话状态，供 `generate_emr` 读取。

## 2. 决策摘要

| 决策点 | 结论 |
|---|---|
| 可选范围 | 指南方（primary + backup）+ 已采纳典籍方（ancient_selected）；blocked 不可选 |
| 状态表示 | 单一字段 `selected_formula: SelectedFormula | None` |
| 写入路径 | 新 `PATCH /api/v1/sessions/{id}/formula-selection`，与 `patch_evidence` 同构 |
| 开放阶段 | 仅 `Stage.FORMULATED` 且尚未生成病历；生成后锁定 |
| 面板形式 | A 版：每首方一行单选 + 顶部已选摘要；典籍方带免责声明 |
| 工具口径 | `generate_emr` 必须先有选中方，否则报 `no_formula_selected` |

## 3. 数据模型

```python
class SelectedFormula(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    source: Literal["guideline", "ancient"]
    origin: str = ""                  # primary / backup / ancient
    composition: tuple[str, ...] = ()
    dosage: str = ""
    usage: str = ""
    disclaimer: str = ""              # 典籍方必带「原文剂量未校订...」

class InferenceState(BaseModel):
    ...
    selected_formula: SelectedFormula | None = None
```

默认值保证旧 checkpoint 无需迁移。具体类型声明是 `state.v2` 的硬约定，不能用 `object`。

**不变量**

- 选中方必然来自 `formulas.primary + formulas.backup + ancient_selected`；blocked 永不入选。
- 病历生成后（`state.emr is not None`）选中方不可再改。
- 改选不自动重生成病历；医生若要更新需重新调用 `generate_emr`（若阶段冻结则新建会话）。
- `recommend_formulas` / `recommend_ancient` 的既有逻辑与排序不改。

## 4. API

```
PATCH /api/v1/sessions/{session_id}/formula-selection
body: {"name": "<候选方名>"}
```

`AgentService.select_formula(session_id, body, doctor)`：

1. `self.session(session_id, doctor)` 校验归属；
2. 若 `hub.active(session_id)` 非空 → `409 session_busy`；
3. 阶段不是 `FORMULATED` → `409 stage_not_ready`；
4. `state.emr is not None` → `409 emr_locked`；
5. 名字解析：在 `formulas.primary/backup`（`source="guideline"`）或 `ancient_selected`（`source="ancient"`）里找到对应项；找不到 → `422 unknown_formula`；
6. 构造 `SelectedFormula`，写 `audit` 一条 `step="formula", reason="selected", detail=name`，`version + 1`；
7. 返回 snapshot。

写入复用 `SessionStore` 的新方法 `apply_formula_selection(selected)`，与 `apply_evidence()` 同样的 `_commit()` 路径（version bump + SSE state_changed 由现有机制完成）。

## 5. 面板（A 版）

`src/components/panel/FormulaTab.vue`：

- 顶部常驻「已选方：<name>（<source>/<origin>）」摘要；无选中时显示「生成病历前请先选一首方」。
- primary / backup / 已采纳典籍方每行左侧 radio，`v-model` 绑定当前选中名；点击调用新 PATCH。
- 典籍方每行下方小字「原文剂量未校订，不可直接照用」。
- blocked 区只读，不给单选框。
- `state.emr` 存在时所有 radio disabled，摘要加「已锁定」标记。
- 不改「方剂」页签其他区域的展示逻辑。

前端从 `sessions.snapshot` 读 `formulas` / `ancient_selected` / `selected_formula` / `emr`；新 API 方法放 `src/api/sessions.js`，store 里加 `selectFormula(name)`。

## 6. Agent 侧

- `render_context`：在方剂相关段追加「已选方：<name>（<source>/<origin>）」；无选中时不输出该行。
- `tools/emr.py`：
  - `generate_emr` 先 `require_stage(FORMULATED)`，再检查 `selected_formula`；
  - 空则 `raise ToolError("no_formula_selected", "请先在方剂面板选一首方再生成病历")`；
  - `_prescription()` 改用 `selected_formula.name/composition/dosage/usage`；
  - `_advice()` 对 `source == "ancient"` 追加 `disclaimer`。
- `TOOL_DESCRIPTIONS["generate_emr"]` 增加「调用前先让医生在方剂面板选方」。
- 不再读 `result.primary[0]` 作为病历处方来源。

## 7. 测试

| 层 | 断言 |
|---|---|
| 状态 | `SelectedFormula` 默认值、frozen、旧 checkpoint 读回无异常 |
| API | 阶段门禁、emr 锁定、session_busy、unknown_formula、blocked 不可选、审计与 version、病历前可改选 |
| 工具 | 无选中方时 `no_formula_selected`；指南方病历处方字段；典籍方 disclaimer 进 advice |
| 渲染 | `render_context` 有/无「已选方」行 |
| 前端 | radio 调用 PATCH、摘要文案、病历后 disabled、典籍方免责声明；`npm run build` |
| 回归 | 全量测试与 `test_repo_parity.py` 不回归 |

## 8. 非目标

- 不改出方闸门、候选排序、安全规则。
- 不做「改选自动重生成病历」。
- 不把典籍方纳入指南方的安全校验（它仍是非治疗建议）。
- 不加 Agent 端的 `select_formula` 工具。
