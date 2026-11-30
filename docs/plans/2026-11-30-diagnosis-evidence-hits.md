# 辨证证据命中透出 实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 把首选证型的逐条判据命中情况同时透出到 Agent 上下文与医生端辨证页签。

**Architecture:** 不新增状态字段；`SessionView.diagnosis.evidence` 从 `DiagnosisSnapshot.top.evidence` 投影，命中原子 id 在视图层换成名称；`render_context` 与前端各加一段展示。

**Tech Stack:** Python 3.12 / pydantic / Vue 3 / Vitest

**设计：** `docs/superpowers/specs/2026-11-30-diagnosis-evidence-hits-design.md`

---

## 环境

后端 `D:/workspace/src/tcm/tcm_backend/inference`，分支 `feat/agent-tool-contract`，基线 **490 passed / 5 skipped**。
`TCM_BUNDLE_DIR=D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.2`，全量用全新 `--basetemp`，移走 `.env`。
前端 `D:/workspace/src/tcm/tcm_frontend`，分支 `main`，基线 **57 passed**。

---

### Task 1: 视图透出 evidence

**Files:**
- Modify: `src/tcm_agent/view.py`（`DiagnosisView`、`_diagnosis`）
- Test: `tests/test_diagnosis_evidence_view.py`（新建）

**Step 1: 失败测试**

```python
def test_evidence_hits_use_atom_names(fake_deps):
    view = from_state(_state_with_top_evidence(), fake_deps).diagnosis
    row = view.evidence[0]
    assert row["hit_names"] == ["胃脘隐痛"]   # 不是 L1-S004
    assert "matched_atoms" not in row
```

覆盖：satisfied / unsatisfied 两条、无 top 时 `evidence=[]`、知识库查不到的 id 原样保留。

**Step 2-3:** `DiagnosisView` 加 `evidence: list[dict] = []`；`_diagnosis()` 用 `deps.repo.atoms()` 把 `satisfied_by` 换成名称，`missing` 原样，不输出 `matched_atoms`。

**Step 4-5:** 跑绿 + 全量 + commit：`feat(view): 辨证透出首选证型判据命中`

> 注意：`tests/test_agent_contract.py`、`tests/test_api_snapshot.py` 若有精确 key 集合断言，需同步加 `evidence`。

---

### Task 2: Agent 上下文加判据命中行

**Files:**
- Modify: `src/tcm_agent/prompts.py`（`_diagnosis_lines`）
- Test: `tests/test_render_context_evidence.py`（新建，或并入 `tests/test_agent_contract.py`）

**Step 1: 失败测试**

```python
def test_context_shows_hit_and_missing_items():
    text = render_context(state, deps)
    assert "判据命中：" in text
    assert "主症 胃脘灼痛 ✓" in text
    assert "缺：胸胁胀满" in text
```

并测无 evidence 时不出现该行。

**Step 2-3:** 在「出方充分性」行之后追加「判据命中」行：
`kind` 映射主症/次症；`satisfied` → `✓（名称、名称）`；否则 `✗（缺：名称、名称）`；空列表用「无」。

**Step 4-5:** 跑绿 + 全量 + commit：`feat(agent): 上下文加入判据命中明细`

---

### Task 3: 前端辨证页签展示

**Files:**
- Modify: `src/components/panel/DiagnosisTab.vue`
- Test: `src/components/panel/diagnosis-evidence.test.js`（新建纯函数测试）

**Step 1: 失败测试**

先抽出纯函数 `evidenceRows(view)` 到 `src/components/panel/diagnosis-evidence.js`（新建）：
输入 `view.evidence`，输出 `[{ mark, kindText, text, detail }]`；空值返回 `[]`。写红。

**Step 2-3:** 实现纯函数；`DiagnosisTab.vue` 在「证据充分度」下加「判据命中」区块，复用 `.block`/`.muted`，每行 `✓/✗` + 主症/次症标签 + text + 小字 detail；空列表不渲染。

**Step 4-5:** `npm test -- --run`、`npm run build` + commit：`feat(diagnosis): 面板显示判据命中与缺失项`

---

### Task 4: 全量回归

1. 后端全量（真包 + 真图 + 全新 `--basetemp`）→ ≥490 passed。
2. `tests/test_repo_parity.py` → 18 passed。
3. 前端 `npm test -- --run`、`npm run build`。
4. 核对：无 top 时面板不出现空区块；Agent 上下文无 evidence 时不出现「判据命中」。

## 完成标准

1. 快照 `diagnosis.evidence` 含首选证型逐条判据，命中原子为名称。
2. Agent 上下文含「判据命中」行，含未命中项。
3. 前端辨证页显示 ✓/✗、主症/次症、命中/缺失名称。
4. 前后端全量绿。
