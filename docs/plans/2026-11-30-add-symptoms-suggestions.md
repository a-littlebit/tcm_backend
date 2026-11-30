# `add_symptoms` 建议原子字段 实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** `add_symptoms` 成功返回增加 `suggested_atoms`（原子名数组，最多 2 条），候选来自知识图谱、按当前证据排序。

**Architecture:** 判定写在 `tcm_inference/suggestions.py` 的纯函数里，两个仓储共用；`build_add` 只在有实际新增且未命中红旗时调用它，结果作为 `success()` 的额外 data 字段返回；两个仓储的 `atom_groups()` 加缓存，使方案新增网络传输为 0。

**Tech Stack:** Python 3.12 / pytest / Neo4j 4.2.1

**设计依据：** `docs/superpowers/specs/2026-11-30-add-symptoms-suggestions-design.md`

---

## 环境约定

```bash
cd D:/workspace/src/tcm/tcm_backend/inference
./.venv/Scripts/python.exe -m pytest tests/<file> -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
带真包/真图：
```
TCM_BUNDLE_DIR=D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.1
TCM_NEO4J_PASSWORD=<环境变量 NEO4J_PASSWORD>
```
基线：**449 passed / 5 skipped**，工作区干净。

---

### Task 1: 两个仓储的 `atom_groups()` 加缓存

**Files:**
- Modify: `src/tcm_inference/graph/neo4j_repo.py`（约 234 行）
- Modify: `src/tcm_inference/graph/memory.py`
- Test: `tests/test_atom_groups_cache.py`（新建）

**Step 1: 写失败测试**

```python
"""atom_groups 必须缓存：连续调用不应重复查库。"""
def test_neo4j_atom_groups_is_cached():
    from tcm_inference.config import Settings
    from tcm_inference.graph.neo4j_repo import Neo4jRepository
    import os
    if not os.getenv("TCM_NEO4J_PASSWORD"):
        import pytest
        pytest.skip("需要 Neo4j")

    repo = Neo4jRepository(Settings())
    try:
        calls = []
        original = repo._read

        def counted(query, **params):
            if "TCM_AtomGroup" in query:
                calls.append(query)
            return original(query, **params)

        repo._read = counted
        assert repo.atom_groups() == repo.atom_groups()
        assert len(calls) == 1
    finally:
        repo.close()


def test_memory_atom_groups_is_cached():
    from pathlib import Path
    from tcm_inference.graph.memory import InMemoryRepository
    import os
    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        import pytest
        pytest.skip("需要发布包")

    repo = InMemoryRepository(Path(root))
    assert repo.atom_groups() is repo.atom_groups()
```

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_atom_groups_cache.py -q`
Expected: FAIL（第二个用例断言对象身份失败；图仓用例统计到 2 次查询）

**Step 3: 实现**

把两个仓储的 `atom_groups()` 改成 `@cached_property`：

```python
    @cached_property
    def atom_groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for row in self._read(ATOM_GROUPS_QUERY):
            out.setdefault(row["group_id"], []).append(row["atom_id"])
        return out
```

内存仓同理（原方法体不变，只加装饰器并把返回值缓存）。注意 `cached_property` 的属性访问方式变成 `repo.atom_groups`（无括号），**调用方（diagnose.py 的 `_eval_item` 等）都要同步改**——先 grep 全仓 `.atom_groups()` 再改。

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_atom_groups_cache.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_inference/graph/neo4j_repo.py src/tcm_inference/graph/memory.py \
        src/tcm_inference/steps/diagnose.py tests/test_atom_groups_cache.py
git commit -m "perf(repo): atom_groups 加缓存，避免每次追问重复查库"
```

---

### Task 2: 纯函数 `suggest_next_atoms`

**Files:**
- Create: `src/tcm_inference/suggestions.py`
- Test: `tests/test_suggestions.py`（新建）

**Step 1: 写失败测试**

```python
"""建议原子：四档排序、group 展开、去重、否认过滤。"""
from tcm_inference.suggestions import suggest_next_atoms


def _state(active=(), denied=()):
    from tcm_inference.domain.state import InferenceState
    from tcm_inference.domain.evidence import Evidence

    s = InferenceState(session_id="t")
    for aid in active:
        s = s.with_evidence(Evidence(atom_id=aid, source="agent", confidence=1.0))
    for aid in denied:
        s = s.with_evidence(Evidence(atom_id=aid, source="agent", confidence=1.0,
                                     status="denied_by_agent"))
    return s


class Repo:
    def __init__(self, syndromes, groups=None, names=None):
        self._syndromes = syndromes
        self._groups = groups or {}
        self._names = names or {a: a for a in ("A", "B", "C", "D", "E", "F")}

    @property
    def syndromes(self):
        return self._syndromes

    @property
    def atom_groups(self):
        return self._groups

    def atoms(self):
        return {aid: {"name": n} for aid, n in self._names.items()}


def _syn(sid, primary, secondary):
    return {"id": sid, "name": sid,
            "primary": [{"no": i + 1, "alternatives": [{"atom": a} for a in alts]}
                        for i, alts in enumerate(primary)],
            "secondary": [{"no": i + 1, "alternatives": [{"atom": a} for a in alts]}
                          for i, alts in enumerate(secondary)]}


def test_added_primary_wins_over_secondary():
    repo = Repo([
        _syn("S-1", [["A"]], [["B", "C"]]),
        _syn("S-2", [["D"]], [["E", "F"]]),
    ])
    assert suggest_next_atoms(_state(active=["A"]), repo, ["A"]) == ["B"]
```

七条用例都要写成**逐档精确断言**（用不同的 `syndrome_id` / 原子组合确保只有一个正确答案），不要写 `assert x == a or x == b`。

必须覆盖的 7 条：

1. 已添加主症数多者胜（次症数相同）
2. 已添加主症数相同 → 已添加次症数多者胜
3. 前两档相同 → **已否认数少者胜**（A5 定的方向）
4. 前三档相同 → 已否认次症数少者胜
5. 前三/四档相同 → `syndrome_id` 字典序小者胜
6. `group` 引用展开：候选证型识别与取原子都走 `repo.atom_groups`
7. 主次撞成同一原子只留一条；全部已添加/已否认、`added=[]` → `[]`；返回的是**名字**不是 id

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_suggestions.py -q`
Expected: FAIL（`ModuleNotFoundError: tcm_inference.suggestions`）

**Step 3: 实现**

```python
"""证据阶段的取证方向建议：纯集合运算，不判证型、不分主次。"""
from __future__ import annotations

from tcm_inference.domain.state import InferenceState


def _expand(ref: dict, groups: dict[str, list[str]]) -> list[str]:
    if "atom" in ref:
        return [ref["atom"]]
    return list(groups.get(ref["group"], ()))


def _criterion_atoms(item: dict, groups: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for ref in item.get("alternatives") or []:
        out.extend(_expand(ref, groups))
    return out


def suggest_next_atoms(
    state: InferenceState, repo, added: list[str]
) -> list[str]:
    if not added:
        return []
    groups = repo.atom_groups
    active = state.active_ids()
    denied = {aid for aid, ev in state.evidence.items()
              if ev.status == "denied_by_agent"}
    new = set(added)

    def score(syn: dict):
        a_p = s_p = d_p = d_s = 0
        for item in syn.get("primary") or []:
            atoms = set(_criterion_atoms(item, groups))
            if atoms & active: a_p += 1
            if atoms & denied: d_p += 1
        for item in syn.get("secondary") or []:
            atoms = set(_criterion_atoms(item, groups))
            if atoms & active: s_p += 1
            if atoms & denied: d_s += 1
        return (-a_p, -s_p, d_p, d_s, syn["id"])

    pool = []
    for syn in repo.syndromes:
        for item in (syn.get("primary") or []) + (syn.get("secondary") or []):
            if set(_criterion_atoms(item, groups)) & new:
                pool.append(syn)
                break
    if not pool:
        return []

    top = min(pool, key=score)
    chosen: dict[str, str] = {}
    for kind in ("primary", "secondary"):
        for item in sorted(top.get(kind) or [], key=lambda x: x.get("no", 0)):
            candidate = next(
                (aid for aid in _criterion_atoms(item, groups)
                 if aid not in active and aid not in denied),
                None,
            )
            if candidate is not None:
                chosen[kind] = candidate
                break  # 每个 kind 只取一条
    picked = [chosen[k] for k in ("primary", "secondary") if k in chosen]
    picked = list(dict.fromkeys(picked))[:2]
    atoms = repo.atoms()
    return [atoms[aid]["name"] for aid in picked if aid in atoms]
```

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_suggestions.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_inference/suggestions.py tests/test_suggestions.py
git commit -m "feat(suggestions): 证据阶段按图谱与当前证据生成取证方向建议"
```

---

### Task 3: 接入 `build_add`

**Files:**
- Modify: `src/tcm_agent/tools/evidence.py`（`build_add`，约 123-155 行）
- Test: `tests/test_add_suggestions.py`（新建）

**Step 1: 写失败测试**

```python
"""add_symptoms 成功信封：有建议才带 suggested_atoms。"""
import json


def test_suggested_atoms_present(fake_deps):
    from tcm_agent.tools.evidence import build_add, AddSymptomsArgs
    from tcm_inference.domain.state import InferenceState

    state = {"inference": InferenceState(session_id="t"), "turn": 1, "version": 0}
    out = build_add(fake_deps).handler(
        state, AddSymptomsArgs(items=[{"atom_id": "L1-S001", "raw": "胃痛"}])
    )
    data = json.loads(out.message)["data"]
    assert isinstance(data["suggested_atoms"], list)
    assert all(isinstance(x, str) for x in data["suggested_atoms"])


def test_no_suggestion_when_all_skipped(fake_deps):
    # 医生点选证据被跳过 → added 空 → 不出现该字段
    ...
    assert "suggested_atoms" not in data
```

**Step 2: 跑确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_add_suggestions.py -q`
Expected: FAIL（字段不存在）

**Step 3: 实现**

`src/tcm_agent/tools/evidence.py` 顶部 `from tcm_inference.suggestions import suggest_next_atoms`；
`build_add` 里在 `success(...)` 之前：

```python
        suggested = [] if halted else suggest_next_atoms(flagged, deps.repo, added)
        outcome = success(
            flagged, "，".join(parts),
            added=added, skipped=skipped, halted=halted,
            red_flags=[hit.text for hit in flagged.red_flags],
            **({"suggested_atoms": suggested} if suggested else {}),
        )
```

**不要改** `success()` / `ToolOutcome` / API 契约。

**Step 4: 跑绿 + 全量**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_add_suggestions.py -q
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: 提交**

```bash
git add src/tcm_agent/tools/evidence.py tests/test_add_suggestions.py
git commit -m "feat(agent): add_symptoms 返回建议继续提问的原子名"
```

---

### Task 4: 全量回归与一致性

**Step 1:** 带真包 + 真图跑全量，Expected ≥449 passed。
**Step 2:** `tests/test_repo_parity.py` 18 条全绿——建议字段不进辨证，两仓结果必须不变。
**Step 3:** 手工用 `fake_deps` 打印一次 `add_symptoms` 的 `message`，确认字段名与形状。
**Step 4:** 无需改登记册（这是增强，不是问题修复）；若要记，另开条目。

## 完成标准

1. `add_symptoms` 成功时 `message.data.suggested_atoms` 是字符串数组（最多 2 条），无候选时该键不存在。
2. 候选证型与排序严格按 spec §3。
3. `atom_groups()` 两仓均缓存，无重复查询。
4. 全量绿，`test_repo_parity.py` 绿。
