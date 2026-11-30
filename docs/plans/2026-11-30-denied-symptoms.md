# 患者否认通道（A5）实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让 Agent 能把「患者明确说没有」记成 `denied_by_agent` 证据：不参与辨证、不再被追问、留原话与理由、前后端同口径。

**Architecture:** 在既有 `Evidence` 状态机上加一个 `denied_by_agent` 档位（沿用 `active=False` 的过滤语义），新增 `exclude_symptom` 工具写这个档位；追问候选过滤从状态取 denied 原子集合；`render_context` 与前端面板各自展示一段「不参与辨证」的文本。不引入追问历史，不改 `FollowupRequest` 契约。

**Tech Stack:** Python 3.12 / pydantic / pytest / Vue 3 + Element Plus

**设计依据：** `docs/superpowers/specs/2026-11-30-denied-symptoms-design.md`

---

## 环境约定

```bash
cd D:/workspace/src/tcm/tcm_backend/inference
./.venv/Scripts/python.exe -m pytest tests/<file> -q
# 全量（先移走 .env）
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
# 带真包/真图（可跑更多用例）
TCM_BUNDLE_DIR=D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.1
```

前端：`D:/workspace/src/tcm/tcm_frontend`，`npm run build`。

---

### Task 1: 状态加 `denied_by_agent` 与 `reason`

**Files:**
- Modify: `src/tcm_inference/domain/evidence.py:12,24-34`
- Test: `tests/test_denied_evidence_state.py`（新建）

**Step 1: 写失败测试**

```python
"""denied 证据不参与辨证，且不改既有 active 语义。"""
from tcm_inference.domain.evidence import Evidence


def test_denied_is_not_active():
    ev = Evidence(atom_id="L1-S001", source="agent",
                  status="denied_by_agent", raw="没有胃胀", reason="患者否认")
    assert ev.active is False


def test_denied_carries_raw_and_reason():
    ev = Evidence(atom_id="L1-S001", source="agent",
                  status="denied_by_agent", raw="没有胃胀", reason="患者否认")
    assert ev.raw == "没有胃胀"
    assert ev.reason == "患者否认"


def test_reason_defaults_to_empty():
    ev = Evidence(atom_id="L1-S001", source="agent")
    assert ev.reason == ""
```

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_denied_evidence_state.py -q`
Expected: FAIL（`status` literal 不接受 `denied_by_agent` / `reason` 字段不存在）

**Step 3: 实现**

`src/tcm_inference/domain/evidence.py`：

```python
EvidenceStatus = Literal[
    "active", "denied_by_agent", "removed_by_agent", "removed_by_doctor"
]
```

在 `Evidence` 里加：

```python
    reason: str = Field(default="", description="否认/撤回理由，留痕用")
```

**不要改 `active` property**——它已经是 `status == "active"`，denied 自动被排除。

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_denied_evidence_state.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_inference/domain/evidence.py tests/test_denied_evidence_state.py
git commit -m "feat(state): EvidenceStatus 加 denied_by_agent 与 reason"
```

---

### Task 2: `exclude_symptom` 工具

**Files:**
- Modify: `src/tcm_agent/tools/evidence.py`（`build_add` 之后加 `build_exclude`）
- Modify: `src/tcm_agent/tools/__init__.py`（注册）
- Modify: `src/tcm_agent/state.py`（`STAGE_TOOLS` 三个证据阶段加工具名）
- Modify: `src/tcm_agent/prompts.py`（`TOOL_DESCRIPTIONS` 加条目）
- Test: `tests/test_exclude_symptom.py`（新建）

**Step 1: 写失败测试**

```python
"""exclude_symptom：精确匹配、留痕、不参与辨证、翻供可覆盖。"""
import pytest

from tcm_agent.tools.base import ToolError
from tcm_agent.tools.evidence import build_exclude, resolve_atom


class FakeRepo:
    def __init__(self):
        self._atoms = {"L1-S001": {"name": "胃脘痞满"},
                       "L1-S002": {"name": "胃脘胀满"}}

    def atoms(self):
        return self._atoms


def _state():
    from tcm_inference.domain.state import InferenceState
    return {"inference": InferenceState(session_id="t"), "turn": 1, "version": 0}


def test_exclude_writes_denied_with_reason():
    outcome = build_exclude(FakeRepo())(
        _state(),
        type("Args", (), {"items": [type("I", (), {"atom_id": "L1-S001", "name": None,
                                                  "raw": "没有胃胀", "uncertain": False})()],
                          "reason": "患者否认"})(),
    )
    assert outcome.ok
    ev = outcome.update["inference"].evidence["L1-S001"]
    assert ev.status == "denied_by_agent"
    assert ev.raw == "没有胃胀"
    assert ev.reason == "患者否认"
    assert ev.active is False


def test_exclude_rejects_unknown_name():
    with pytest.raises(ToolError) as exc:
        build_exclude(FakeRepo())(
            _state(),
            type("Args", (), {"items": [type("I", (), {"atom_id": None, "name": "瞎编的症状",
                                                      "raw": "", "uncertain": False})()],
                              "reason": ""})(),
        )
    assert exc.value.code == "unknown_atom"


def test_denied_is_overridden_by_add_symptoms():
    from tcm_agent.tools.evidence import build_add
    repo = FakeRepo()
    Args = type("Args", (), {
        "items": [type("I", (), {"atom_id": "L1-S001", "name": None,
                                 "raw": "其实有", "uncertain": False})()]})
    out = build_exclude(repo)(_state(), type("A", (), {
        "items": [type("I", (), {"atom_id": "L1-S001", "name": None,
                                 "raw": "没有胃胀", "uncertain": False})()],
        "reason": "患者否认"})())
    st = dict(_state(), inference=out.update["inference"])
    add = build_add(repo)(st, Args())
    ev = add.update["inference"].evidence["L1-S001"]
    assert ev.status == "active"
```

（测试里的 Args 若 `SymptomItem` 校验麻烦，可直接用 `ExcludeSymptomArgs(**{...})` /
`AddSymptomsArgs(**{...})`，以跑通为准。）

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_exclude_symptom.py -q`
Expected: FAIL（没有 `build_exclude`）

**Step 3: 实现**

`src/tcm_agent/tools/evidence.py`：

```python
class ExcludeSymptomArgs(BaseModel):
    items: list[SymptomItem] = Field(min_length=1, description="患者明确否认的症状")
    reason: str = Field(default="", description="否认理由，留痕用")


def build_exclude(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: ExcludeSymptomArgs) -> ToolOutcome:
        require_tools(state, "exclude_symptom")
        require_editable(state)

        current = state["inference"]
        denied: list[str] = []
        for item in args.items:
            atom_id = resolve_atom(deps.repo, item.atom_id, item.name)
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
```

注册：`tools/__init__.py` 在 `build_add` 后加 `evidence_tools.build_exclude(deps)`。
`state.py` 的 `Stage.CREATED` / `NORMALIZED` / `AWAITING_FOLLOWUP` 三个元组各加 `"exclude_symptom"`。
`prompts.py` 的 `TOOL_DESCRIPTIONS` 加：

```python
    "exclude_symptom": (
        "记录患者明确否认的症状（如「没有胃胀」）。必须给库内精确 atom_id 或 name，"
        "拿不准先 recall_atoms。raw 填患者原话，reason 填理由。"
        "否认项不参与辨证，只用于避免重复追问与病历留痕；患者后来又说有时，"
        "直接用 add_symptoms 录入即可覆盖。"
    ),
```

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_exclude_symptom.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_agent/tools/evidence.py src/tcm_agent/tools/__init__.py \
        src/tcm_agent/state.py src/tcm_agent/prompts.py tests/test_exclude_symptom.py
git commit -m "feat(agent): 新增 exclude_symptom 工具，记录患者否认"
```

---

### Task 3: 追问候选过滤 denied

**Files:**
- Modify: `src/tcm_inference/steps/followup.py:31-100,112-140`
- Test: `tests/test_followup_denied.py`（新建）

**Step 1: 写失败测试**

```python
"""全被否认的判据项不再问；部分否认仍问；问过未答的下一轮仍可问（A12 不修）。"""
from tcm_inference.domain.evidence import Evidence
from tcm_inference.steps.followup import _questions_from_candidates


def _candidate(matched):
    ev = type("E", (), {"satisfied": False, "kind": "primary",
                        "text": "胃胀吗？", "matched_atoms": matched})()
    return type("C", (), {"evidence": [ev], "gate_relaxed": False})()


def test_all_denied_is_skipped():
    q = _questions_from_candidates([_candidate(["L1-S001", "L1-S002"])],
                                   denied={"L1-S001", "L1-S002"})
    assert "胃胀吗？" not in q


def test_partial_denied_keeps_question():
    q = _questions_from_candidates([_candidate(["L1-S001", "L1-S002"])],
                                   denied={"L1-S001"})
    assert "胃胀吗？" in q


def test_asked_but_unanswered_can_be_asked_again():
    # asked 只看上一轮是刻意行为，确保没有偷偷引入 asked_history
    q = _questions_from_candidates([_candidate(["L1-S001"])], asked=set())
    assert "胃胀吗？" in q
```

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_followup_denied.py -q`
Expected: FAIL（`_questions_from_candidates() got an unexpected keyword argument 'denied'`）

**Step 3: 实现**

`_questions_from_candidates` 加参数 `denied: set[str] | None = None`，
在两处收集 `e.matched_atoms` 的循环里加过滤：

```python
    denied = denied or set()
    ...
            if e.matched_atoms and all(a in denied for a in e.matched_atoms):
                continue  # 患者已全部否认，不再问
```

（`run` 里调用处传 `denied={aid for aid, ev in state.evidence.items()
        if ev.status == "denied_by_agent"}`。）

**注意**：`explore` 分支（约 85 行起）的第二个循环也要加同样的过滤。

**不要改** `asked_set = set(asked or ())` + `prev.questions` 这一段——A12 决定不修。

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_followup_denied.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_inference/steps/followup.py tests/test_followup_denied.py
git commit -m "feat(followup): 全被否认的判据项不再进追问候选"
```

---

### Task 4: `render_context` 输出否认段

**Files:**
- Modify: `src/tcm_agent/prompts.py`（`render_context`，约 155-170 行）
- Test: `tests/test_render_denied.py`（新建）

**Step 1: 写失败测试**

```python
def test_render_context_shows_denied_and_no_asked_history():
    from tcm_inference.domain.state import InferenceState
    from tcm_inference.domain.evidence import Evidence
    from tcm_agent.prompts import render_context

    state = InferenceState(session_id="t")
    state = state.with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        raw="没有胃胀", reason="患者否认"))
    text = render_context(state, deps)
    assert "患者否认（不参与辨证）" in text
    assert "胃脘痞满" in text
    assert "已问过" not in text
```

（`deps` 用 `tests/conftest.py` 里现成的 fixture。）

**Step 2-4: TDD**，文案固定为：

```
患者否认（不参与辨证）：胃脘痞满（没有胃胀/患者否认）
```

空时不输出；**不输出「已问过」段**。

**Step 5: 提交**

```bash
git add src/tcm_agent/prompts.py tests/test_render_denied.py
git commit -m "feat(prompts): 上下文展示患者否认项（不参与辨证）"
```

---

### Task 5: 前端证据页签加「患者否认」区

**Files:**
- Modify: `D:/workspace/src/tcm/tcm_frontend/src/components/panel/EvidenceTab.vue`
- Repo: `D:/workspace/src/tcm/tcm_frontend`（独立 git）

**Step 1: 加分组**

在 script 的 computed 里增加：

```js
const denied = computed(() => props.evidence.filter(
  (row) => row.status === 'denied_by_agent'
))
```

（`props.evidence` 是现有 prop；若实际名为 `rows`，以文件为准。）

**Step 2: 加模板区**（放在「原文摘录」区之前）：

```vue
<div v-if="denied.length" class="group denied-group">
  <h4>患者否认<span class="count">{{ denied.length }}</span></h4>
  <p class="muted small">只用于追问避重与留档，不参与辨证。</p>
  <div v-for="row in denied" :key="row.atom_id" class="row removed">
    <span class="name">{{ row.name }}</span>
    <span class="source">Agent</span>
    <span class="small">{{ row.raw }}<template v-if="row.reason"> / {{ row.reason }}</template></span>
  </div>
</div>
```

**Step 3: 样式**

复用 `.row.removed` 灰显；若 `reason` 未透出到前端视图，在后端
`src/tcm_agent/view.py` 的 `EvidenceView` 加 `reason: str = ""` 并从 `ev.reason` 赋值
（这是唯一允许的 API 字段新增，向后兼容）。

**Step 4: 构建验证**

```bash
cd D:/workspace/src/tcm/tcm_frontend && npm run build
```
Expected: `✓ built in ~7s`，无报错。

**Step 5: 提交**（前端仓库）

```bash
git add src/components/panel/EvidenceTab.vue
git commit -m "feat(evidence): 证据页签增加患者否认灰显区"
```

---

### Task 6: 全量回归与登记册同步

**Files:**
- Modify: `D:/workspace/src/tcm/tcm_experiments/docs/ISSUE_REGISTER_2026-11-29.md`
  （A5 状态 `未修` → `已修`，两分支同步：`release/prelim` 与 `feat/formula-fit-labels`）

**Step 1: 全量测试（后端，带真包与真图）**

```powershell
$env:TCM_NEO4J_PASSWORD = [Environment]::GetEnvironmentVariable('NEO4J_PASSWORD')
$env:TCM_BUNDLE_DIR = 'D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.1'
$env:PYTHONPATH = 'src;.'
mv .env .env.bak; & ./.venv/Scripts/python.exe -m pytest -q; mv .env.bak .env
```
Expected: 433+ passed，无失败。

**Step 2: 双实现一致性不受影响**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_repo_parity.py -q
```
Expected: all passed（denied 不进辨证，结果应完全不变）。

**Step 3: 登记册 A5 改 `已修`**，写清改动点与 commit 区间；同步到另一分支（参考 A18 的做法）。

**Step 4: 提交**

```bash
git commit -am "docs: A5 患者否认通道标为已修"
```

## 完成标准

1. `exclude_symptom` 可用，库外名报错，否认项 `active=False`。
2. 全被否认的判据项不再进入追问；部分否认仍问；问过未答的下一轮仍可问。
3. `render_context` 有「患者否认（不参与辨证）」段，无「已问过」段。
4. 前端「患者否认」灰显区可见，`npm run build` 通过。
5. 全量测试绿，`test_repo_parity.py` 全绿。
