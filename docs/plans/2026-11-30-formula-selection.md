# 病历选方改为医生面板选择 实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 医生在方剂页签选一首方写入 `selected_formula`，`generate_emr` 必须读它，不再自动取 `primary[0]`。

**Architecture:** 新增 `SelectedFormula` 具体类型与单一状态字段；新 PATCH 端点从既有候选中解析完整方信息并写入状态/审计；前端单选调用该端点；病历工具与 `render_context` 改读该字段。后端出方逻辑不动。

**Tech Stack:** Python 3.12 / pydantic / FastAPI / Vue 3 / Vitest

**设计依据：** `docs/superpowers/specs/2026-11-30-formula-selection-design.md`

---

## 环境

```bash
cd D:/workspace/src/tcm/tcm_backend/inference
./.venv/Scripts/python.exe -m pytest -q --basetemp="/tmp/tcm-pytest-$(date +%s)"
TCM_BUNDLE_DIR=D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.2
TCM_NEO4J_PASSWORD=<环境变量 NEO4J_PASSWORD>
```
前端：`D:/workspace/src/tcm/tcm_frontend`，`npm test -- --run`、`npm run build`。
基线：后端 467 passed / 5 skipped，前端 49 passed。

---

### Task 1: 状态字段与快照透出

**Files:**
- Modify: `src/tcm_inference/domain/state.py`（`InferenceState`）
- Modify: `src/tcm_agent/view.py`（`SessionView` + `from_state`）
- Test: `tests/test_selected_formula_state.py`（新建）

**Step 1: 写失败测试**

```python
def test_selected_formula_defaults_to_none():
    s = InferenceState.new("s1")
    assert s.selected_formula is None

def test_selected_formula_is_frozen():
    from tcm_inference.domain.state import SelectedFormula
    f = SelectedFormula(name="化肝煎", source="guideline", origin="primary")
    with pytest.raises(Exception):
        f.name = "其他方"
```

**Step 2-3:** 定义 `SelectedFormula`（字段见 spec §3，`frozen=True`），`InferenceState` 加 `selected_formula: SelectedFormula | None = None`。
`SessionView` 加同名字段，`from_state()` 里 `selected_formula=inference.selected_formula`。

**Step 4:** 跑绿 + 全量。

**Step 5:** commit：`feat(state): 增加 selected_formula 字段并透出快照`

---

### Task 2: SessionStore 写入与 PATCH 端点

**Files:**
- Modify: `src/tcm_agent/session.py`（`apply_formula_selection`）
- Modify: `src/tcm_api/modules/agent/schemas.py`（`FormulaSelectionPatch`）
- Modify: `src/tcm_api/modules/agent/service.py`（`select_formula`）
- Modify: `src/tcm_api/modules/agent/router.py`（新路由）
- Test: `tests/test_api_formula_selection.py`（新建）

**Step 1: 失败测试**（用现有 API test fixture）

```python
async def test_select_formula(client, headers):
    # 先准备 FORMULATED 会话（可复用现有出方测试的 helper）
    r = await client.patch(f"/api/v1/sessions/{sid}/formula-selection",
                           json={"name": "化肝煎"}, headers=headers)
    assert r.status_code == 200
    assert r.json()["selected_formula"]["name"] == "化肝煎"
```

必须覆盖：阶段未到返回 409、已有 emr 返回 409 `emr_locked`、未知方名 422、blocked 不可选、审计与 version +1、病历前可改选。

**Step 2-3: 实现**

`SessionStore.apply_formula_selection(selected: SelectedFormula)`：
```python
    self._require_writable()
    state = self.values()["inference"]
    state = state.model_copy(update={
        "selected_formula": selected,
        "audit": state.audit + [AuditEvent(
            step="formula", reason="selected", detail=selected.name)],
    })
    self._commit(state)
    return self.snapshot()
```

`AgentService.select_formula`：
- `session = self.session(session_id, doctor)`；
- `hub.active(session_id)` → `409 session_busy`；
- `session.values()["inference"].stage != Stage.FORMULATED` → `409 stage_not_ready`；
- `session.values().get("emr") is not None` → `409 emr_locked`；
- 候选集合从 `inference.formulas.primary + .backup`（guideline）与 `ancient_selected`（ancient）构造：
  ```python
  candidates = {}
  for item in (result.primary or ()) + (result.backup or ()):
      candidates[item.name] = SelectedFormula(
          name=item.name, source="guideline",
          origin="primary" if item in (result.primary or ()) else "backup",
          composition=tuple(item.composition), dosage=item.dosage)
  for hit in inference.ancient_selected:
      candidates[hit.name] = SelectedFormula(
          name=hit.name, source="ancient", origin="ancient",
          composition=tuple(hit.composition), usage=hit.usage,
          disclaimer="原文剂量未校订，不可直接照用。")
  ```
- 名字不在 candidates → `422 unknown_formula`；
- `await session.apply_formula_selection(candidates[name])`；`db.touch_session`；返回 snapshot。

路由挂在 `/api/v1/agent` 现有 prefix 下（与 `patch_evidence` 同文件同依赖）。

**Step 4-5:** 跑绿、全量、commit：`feat(api): 新增医生选方 PATCH 端点`

---

### Task 3: Agent 侧读选中方

**Files:**
- Modify: `src/tcm_agent/prompts.py`（`render_context`、`TOOL_DESCRIPTIONS["generate_emr"]`）
- Modify: `src/tcm_agent/tools/emr.py`（`_prescription`、`_advice`、`generate_emr`）
- Test: `tests/test_generate_emr_selection.py`（新建）

**Step 1: 失败测试**

```python
def test_generate_emr_requires_selection():
    # FORMULATED 但没有 selected_formula → ToolError code == no_formula_selected
def test_prescription_uses_selected_formula():
    # selected=backup 里的方 → 病历处方是它，不是 primary[0]
def test_ancient_disclaimer_in_advice():
    # selected.source == ancient → advice 含免责声明
```

**Step 2-3: 实现**

- `render_context`：在 stage in (`DIAGNOSED`, `FORMULATED`, `COMPLETED`) 时，若 `selected_formula` 非空追加
  `【已选方】<name>（<source>/<origin>）`；空时不输出。
- `generate_emr`：
  ```python
    selected = inference.selected_formula
    if selected is None:
        raise ToolError("no_formula_selected", "请先在方剂面板选一首方再生成病历")
  ```
- `_prescription(selected)` 用 `selected.name/composition/dosage/usage`；
- `_advice(result, selected)` 在 `selected.source == "ancient"` 时把 `selected.disclaimer` 加进 points；
- `TOOL_DESCRIPTIONS["generate_emr"]` 加「调用前先让医生在方剂面板选方；未选会报错」。

**Step 4-5:** 跑绿、全量、commit：`feat(emr): 病历处方改用医生已选方`

---

### Task 4: 前端面板选方

**Files:**
- Modify: `src/api/sessions.js`（`selectFormula`）
- Modify: `src/stores/sessions.js`（action）
- Modify: `src/components/panel/FormulaTab.vue`（A 版 UI）
- Test: `src/components/panel/formula-selection.test.js`（新建）

**Step 1: 失败测试**

```js
import { selectedName, candidateList } from './formula-selection'
test('候选列表包含 primary/backup/ancient', () => { ... })
test('病历生成后候选为空', () => { ... })
```

**Step 2-3: 实现**

- `api/sessions.js` 加 `selectFormula(sessionId, name)` → `http.patch('/sessions/.../formula-selection',{name})`。
- store 加 `selectFormula(name)`：调 API 后把返回的 snapshot 写回。
- `FormulaTab.vue`：
  - props 增加 `selected`、`onSelect`、`locked` 或直接从 store 读（以现有模式为准）；
  - 顶部摘要「已选方：<name>（<source>/<origin>）」；无选中显示「生成病历前请先选一首方」；
  - primary/backup/ancient 每项加 `<el-radio>` 或原生 radio，`:disabled="locked"`，`@change` 调 store action；
  - 典籍项下方小字免责声明；blocked 区不加选择框；
  - `locked = Boolean(snapshot.emr)`。
- 保留现有「方剂」页签其余渲染与典籍参考区。

**Step 4-5:** `npm test` + `npm run build`，commit：`feat(formula): 方剂面板支持医生选方并展示已选`

---

### Task 5: 全量回归

1. 后端全量（带真包 + 真图 + 全新 `--basetemp`）→ Expected ≥467 passed。
2. `tests/test_repo_parity.py` → 18 passed。
3. 前端 `npm test -- --run`、`npm run build`。
4. 手工核对：选方 → 聊天里出现「请先在方剂面板选一首方」→ 选方后 render_context 显示已选 → 生成病历处方是所选方 → 病历后单选禁用。

## 完成标准

1. 未选方时 `generate_emr` 报 `no_formula_selected`。
2. 病历处方来自 `selected_formula`，典籍方带 disclaimer。
3. 面板仅 FORMULATED 且无病历时可选，选后 API 校验并审计。
4. 后端与前端全量绿。
