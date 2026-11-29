# Agent 工具契约重构 实施计划

> **REQUIRED SUB-SKILL**：用 `superpowers:executing-plans` 逐步执行本计划。

**Goal:** 把典籍从「出方时自动检索+判定」拆成「检索 / 选择」两步，库外表述从伪原子搬到状态字段，症状录入只认精确原子名，症状禁忌改为只吃已录入原子与患者档案。

**Architecture:** 四项改动共享同一条「Agent 读写证据与方剂」的路径，按 A14 → A13 → A8 → A15 顺序推进。前三项只动 `tcm_backend/inference` + `tcm_frontend`；A15 额外要改 `tcm_experiments` 的 `safety_rules.json` 并重导发布包。

**Tech Stack:** Python 3.13（项目 `.venv`）、pytest、LangGraph + langchain-core、FastAPI、Vue 3 + Vite。

**设计依据：** `docs/superpowers/specs/2026-11-29-agent-tool-contract-refactor-design.md`

---

## 执行前必读

1. **跑全量测试前先移走 `.env`**，否则 `test_missing_jwt_secret_is_rejected` 会失败：
   ```bash
   mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
   ```
2. 工作目录一律 `D:\workspace\src\tcm\tcm_backend\inference`，测试命令用 `./.venv/Scripts/python.exe -m pytest`。
3. **不在正式项目里做实验**：本计划的测试只断言逻辑（阶段门控、写入语义、错误信封、安全拦截），**不跑 top1 / AUROC / 召回率**。
4. 每完成一个 Task 就 commit，不要攒。

---

# 阶段一：A14 典籍链路拆两步

## Task 1: 状态新增典籍检索与选择字段

**Files:**
- Modify: `src/tcm_inference/domain/state.py:52-73`（字段）、`:112-127`（`with_evidence`）
- Test: `tests/test_state.py`（追加）

**Step 1: 写失败测试**

追加到 `tests/test_state.py`：

```python
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState
from tcm_inference.retrieval.ancient import AncientHit


def test_evidence_change_clears_ancient_views() -> None:
    hit = AncientHit(name="半夏泻心汤", source="《伤寒论》")
    state = InferenceState.new("s").model_copy(update={
        "ancient_seen": {"半夏泻心汤": hit},
        "ancient_selected": (hit,),
    })

    after = state.with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0)
    )

    assert after.ancient_seen == {}
    assert after.ancient_selected == ()
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py::test_evidence_change_clears_ancient_views -q
```
Expected: FAIL —— `ValueError: "InferenceState" object has no field "ancient_seen"`

**Step 3: 改实现**

`src/tcm_inference/domain/state.py` 顶部：

```python
from ..retrieval.ancient import AncientEvidence, AncientHit
```

字段区（`ancient` 之后）：

```python
    ancient: AncientEvidence | None = None
    # 本会话检索到过的全部典籍方（名 → 详情），只增不覆盖；recommend_ancient 据此校验
    ancient_seen: dict[str, AncientHit] = {}
    # Agent 选中的方（≤5），与检索解耦：再检索不会冲掉它
    ancient_selected: tuple[AncientHit, ...] = ()
```

`with_evidence` 的 `update` 字典加三个键：

```python
                "ancient": None,
                "ancient_seen": {},
                "ancient_selected": (),
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_inference/domain/state.py tests/test_state.py
git commit -m "feat(state): 典籍检索与选择两个字段，证据变更时一并清空"
```

---

## Task 2: 收窄 `retrieve()` 签名，删掉 `verdicts`

**Files:**
- Modify: `src/tcm_inference/retrieval/ancient.py:66-80`（`AncientEvidence`）、`:330-345`（`retrieve`）
- Test: `tests/test_ancient_retrieval.py`

**Step 1: 写失败测试**

追加到 `tests/test_ancient_retrieval.py`：

```python
def test_retrieve_signature_only_takes_syndrome_and_query() -> None:
    """判定退役后，检索只吃 syndrome_id 与 query_text。"""
    import inspect

    params = set(inspect.signature(AncientRetriever.retrieve).parameters)
    assert params == {"self", "syndrome_id", "query_text"}
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_ancient_retrieval.py::test_retrieve_signature_only_takes_syndrome_and_query -q
```
Expected: FAIL —— 参数集合里多出 `syndrome_name`、`formula_names`、`active_atoms`

**Step 3: 改实现**

`AncientEvidence` 删掉 `verdicts` 字段与 docstring 里相关段落：

```python
class AncientEvidence(BaseModel):
    """一次古籍检索的结果。

    检索本身不做任何判定——选哪几首由 Agent 用 ``recommend_ancient`` 决定。
    """

    model_config = ConfigDict(frozen=True)

    mapped: tuple[AncientHit, ...] = ()
    semantic: tuple[AncientHit, ...] = ()
    merged: tuple[AncientHit, ...] = ()
    status: str = "ok"
    notes: tuple[str, ...] = ()
```

`retrieve` 签名改成：

```python
    def retrieve(
        self,
        *,
        syndrome_id: str = "",
        query_text: str = "",
    ) -> AncientEvidence:
```

函数体第一行删掉 `del syndrome_name, formula_names, active_atoms`。

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_ancient_retrieval.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_inference/retrieval/ancient.py tests/test_ancient_retrieval.py
git commit -m "refactor(ancient): 检索只吃 query_text，AncientEvidence 去掉 verdicts"
```

---

## Task 3: `steps/ancient` 去掉融合判定，改为累积 `ancient_seen`

**Files:**
- Modify: `src/tcm_inference/steps/ancient.py`（整文件重写）
- Modify: `src/tcm_inference/service.py:100-102`
- Test: `tests/test_ancient_step.py`（新建）

**Step 1: 写失败测试**

新建 `tests/test_ancient_step.py`：

```python
"""steps.ancient：检索、累积与门控。"""

from __future__ import annotations

import pytest

from tcm_inference.domain.result import DiagnosisSnapshot, Candidate
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.retrieval.ancient import AncientEvidence, AncientHit
from tcm_inference.steps import ancient
from tcm_inference.steps.base import Deps, StepNotReady


class FakeAncient:
    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.calls: list[dict] = []

    def retrieve(self, **kwargs) -> AncientEvidence:
        self.calls.append(kwargs)
        hits = tuple(AncientHit(name=n, source="《伤寒论》", function="和胃") for n in self.names)
        return AncientEvidence(semantic=hits, merged=hits, status="ok")


def _diagnosed() -> InferenceState:
    state = InferenceState.new("s")
    snap = DiagnosisSnapshot(
        top=Candidate(syndrome_id="S-01", name="寒热错杂证", tier="confirmed", score=1.0),
        candidates=[],
        round=1,
    )
    return state.model_copy(update={"stage": Stage.DIAGNOSED, "diagnosis": snap})


def test_precheck_requires_diagnosis() -> None:
    with pytest.raises(StepNotReady) as exc:
        ancient.run(InferenceState.new("s"), Deps(repo=object(), ancient=FakeAncient(["方-甲"])))
    assert exc.value.code == "no_diagnosis"


def test_retrieve_accumulates_seen_without_overwriting() -> None:
    deps = Deps(repo=object(), ancient=FakeAncient(["方-甲", "方-乙"]))
    state = _diagnosed()

    once = ancient.run(state, deps, query_text="痞满")
    twice = ancient.run(once, deps, query_text="胀满")

    assert list(twice.ancient_seen) == ["方-甲", "方-乙"]   # 名称去重
    assert twice.ancient_selected == ()                      # 检索不改选择
    assert twice.audit[-1].reason == "retrieved"


def test_no_ancient_dependency_is_skipped_not_failed() -> None:
    deps = Deps(repo=object(), ancient=None)
    out = ancient.run(_diagnosed(), deps, query_text="痞满")

    assert out.ancient is None
    assert out.audit[-1].reason == "skipped"
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_ancient_step.py -q
```
Expected: FAIL —— `no_diagnosis` 未定义（当前报的是 `no_formulas`）

**Step 3: 改实现**

`src/tcm_inference/steps/ancient.py` 整文件替换为：

```python
"""ancient：古籍相似检索。

``Deps.ancient`` 为 ``None`` 时记 ``skipped``，绝不伪造佐证；注入后调用其
``retrieve(...)``，失败只记 audit。检索结果写进 ``ancient``（最近一次）与
``ancient_seen``（本会话累积，按方名去重），**不做任何判定**——选哪几首由
Agent 通过 ``recommend_ancient`` 决定。
"""

from __future__ import annotations

from ..domain.result import DiagnosisSnapshot
from ..domain.state import AuditEvent, InferenceState
from .base import Deps, StepNotReady


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    snapshot = state.diagnosis
    if not isinstance(snapshot, DiagnosisSnapshot) or snapshot.top is None:
        raise StepNotReady("no_diagnosis", "先辨证，再检索典籍")


def _with_audit(state: InferenceState, reason: str, detail: str = "") -> InferenceState:
    return state.model_copy(update={
        "audit": state.audit + [
            AuditEvent(step="ancient", reason=reason, detail=detail or None)
        ],
    })


def run(
    state: InferenceState,
    deps: Deps,
    *,
    query_text: str | None = None,
) -> InferenceState:
    """检索相似典籍方。

    ``query_text`` 是 Agent 自己写的关键词；不传则退回 ``state.text``
    （仅回放与测试使用）。
    """
    precheck(state, deps)
    if deps.ancient is None:
        return _with_audit(state, "skipped", "未注入古籍检索器")

    snapshot = state.diagnosis
    assert isinstance(snapshot, DiagnosisSnapshot) and snapshot.top is not None
    top = snapshot.top
    text = state.text if query_text is None else query_text

    try:
        evidence = deps.ancient.retrieve(
            syndrome_id=top.syndrome_id,
            query_text=text,
        )
    except Exception as exc:  # 古籍是佐证，失败不得推翻辨证与出方
        return _with_audit(state, "failed", f"{type(exc).__name__}: {exc}")

    seen = dict(state.ancient_seen)
    for hit in evidence.merged:
        seen.setdefault(hit.name, hit)

    return state.model_copy(update={
        "ancient": evidence,
        "ancient_seen": seen,
        "audit": state.audit + [
            AuditEvent(step="ancient", reason="retrieved", detail=top.name)
        ],
    })
```

`src/tcm_inference/service.py` 的 `run_ancient` 注释同步：

```python
    def run_ancient(self, state: InferenceState, **kwargs: Any) -> InferenceState:
        """检索典籍佐证。``query_text`` 可覆盖检索关键词（默认 ``state.text``）。"""
        return ancient_step.run(state, self.deps, **kwargs)
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_ancient_step.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_inference/steps/ancient.py src/tcm_inference/service.py tests/test_ancient_step.py
git commit -m "refactor(ancient): 去掉融合判定，检索结果累积进 ancient_seen"
```

---

## Task 4: `recommend_formulas` 不再跑古籍

**Files:**
- Modify: `src/tcm_agent/tools/formula.py:89-133`
- Test: `tests/test_agent_tools_formula.py`（新建）

**Step 1: 写失败测试**

新建 `tests/test_agent_tools_formula.py`：

```python
"""recommend_formulas / search_ancient / recommend_ancient 的契约。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot
from tcm_inference.domain.state import Stage


def _diagnosed(**extra):
    """已辨证且有 top：``sufficiency`` 对 confirmed 档直接放行，无需补证据。"""
    state = initial_state("s1")
    snap = DiagnosisSnapshot(
        top=Candidate(syndrome_id="S-01", name="寒热错杂证", tier="confirmed", score=1.0),
        candidates=[],
        round=1,
    )
    state["inference"] = state["inference"].model_copy(
        update={"stage": Stage.DIAGNOSED, "diagnosis": snap, **extra}
    )
    return state


def test_recommend_formulas_does_not_touch_ancient(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["recommend_formulas"], _diagnosed(),
        registry["recommend_formulas"].args_model(),
    )

    payload = json.loads(out.message)
    assert out.ok, payload
    assert "ancient" not in payload["data"]
    assert "search_ancient" in payload["data"]["note"]
    assert out.update["inference"].ancient is None
```

> 注意：**不要**在 `_diagnosed()` 之后调 `with_evidence` 补证据——它会清空 `diagnosis` 并把阶段拨回 `normalized`。`tier="confirmed"` 已经能过闸门。

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: FAIL —— `assert "ancient" not in payload["data"]` 失败（当前 `success()` 里传了 `ancient=_ancient_view(after)`）

**Step 3: 改实现**

`src/tcm_agent/tools/formula.py` 的 `build_recommend.handler`：删掉这一行

```python
        # 指南方出完再做典籍佐证：两边都只作为医生的参考，不互相覆盖。
        after = service.run_ancient(after, quotes=atom_quotes(after) or None)
```

`success(...)` 的参数里删掉 `ancient=_ancient_view(after)`，加上：

```python
            note=(
                "指南指方已出。如需典籍参考，可调 search_ancient 做相似检索"
                "（仅为参考，不构成治疗建议）"
            ),
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/tools/formula.py tests/test_agent_tools_formula.py
git commit -m "refactor(tools): recommend_formulas 只出指方与安全结论"
```

---

## Task 5: `search_ancient` 挪阶段并加 `top_k`

**Files:**
- Modify: `src/tcm_agent/tools/formula.py:31-33`（Args）、`:136-174`（builder）
- Test: `tests/test_agent_tools_formula.py`（追加）

**Step 1: 写失败测试**

```python
class _FakeAncient:
    def __init__(self, names):
        self.names = names

    def retrieve(self, **kwargs):
        from tcm_inference.retrieval.ancient import AncientEvidence, AncientHit
        hits = tuple(
            AncientHit(name=n, source="《伤寒论》", function="和胃", usage="水煎服",
                       composition=("半夏 10g",))
            for n in self.names
        )
        return AncientEvidence(semantic=hits, merged=hits, status="ok")


@pytest.fixture
def ancient_deps(fake_repo):
    from tcm_inference.steps.base import Deps
    return Deps(repo=fake_repo, ancient=_FakeAncient(["方-甲", "方-乙", "方-丙"]))


def test_search_ancient_works_before_formulas(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(registry["search_ancient"], _diagnosed(), registry["search_ancient"].args_model(keywords="痞满"))

    payload = json.loads(out.message)
    assert out.ok, payload
    names = [row["name"] for row in payload["data"]["candidates"]]
    assert names == ["方-甲", "方-乙", "方-丙"]
    assert set(payload["data"]["candidates"][0]) == {
        "name", "source", "function", "composition_raw", "usage"
    }


def test_search_ancient_respects_top_k(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(
        registry["search_ancient"], _diagnosed(),
        registry["search_ancient"].args_model(keywords="痞满", top_k=2),
    )
    payload = json.loads(out.message)
    assert [row["name"] for row in payload["data"]["candidates"]] == ["方-甲", "方-乙"]
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: FAIL —— `args_model(keywords=..., top_k=2)` 报多余参数（`SearchAncientArgs` 还没有 `top_k`）

**Step 3: 改实现**

参数模型：

```python
class SearchAncientArgs(BaseModel):
    keywords: str = Field(description="检索关键词，多个词用空格分隔，如「痞满 胀满 寒热错杂」")
    top_k: int = Field(default=8, ge=1, le=20, description="返回候选数上限")
```

新增一个共用的小函数（放在 `atom_quotes` 原来的位置，`atom_quotes` 在 Task 6 删除）：

```python
def _ancient_item(hit) -> dict:
    return {
        "name": hit.name,
        "source": hit.source,
        "function": hit.function,
        "composition_raw": hit.composition[0] if hit.composition else "",
        "usage": hit.usage,
    }
```

`build_search_ancient.handler` 替换为：

```python
    def handler(state: AgentState, args: SearchAncientArgs) -> ToolOutcome:
        require_tools(state, "search_ancient")
        require_stage(state, Stage.DIAGNOSED, Stage.FORMULATED)

        keywords = (args.keywords or "").strip()
        if not keywords:
            raise ToolError("empty_query", "检索需要关键词")

        current = state["inference"]
        after = service.run_ancient(current, query_text=keywords)
        merged = list(getattr(after.ancient, "merged", ()) or ())
        items = [_ancient_item(hit) for hit in merged[: args.top_k]]
        note = (
            "未接入古籍检索器，本次没有新增候选（不影响辨证与出方）"
            if after.ancient is None
            else "相似检索结果，未做专业判定；要采用请调 recommend_ancient"
        )
        outcome = success(
            after,
            f"{len(items)} 首候选" if items else "没有检索到候选",
            stage=after.stage.value,
            candidates=items,
            note=note,
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/tools/formula.py tests/test_agent_tools_formula.py
git commit -m "feat(tools): search_ancient 支持 top_k 并在辨证后即可用"
```

---

## Task 6: 新增 `recommend_ancient`

**Files:**
- Modify: `src/tcm_agent/tools/formula.py`（新增 Args 与 builder）
- Modify: `src/tcm_agent/tools/__init__.py:26-36`
- Test: `tests/test_agent_tools_formula.py`（追加）

**Step 1: 写失败测试**

```python
def _with_seen(names=("方-甲", "方-乙")):
    from tcm_inference.retrieval.ancient import AncientHit
    seen = {n: AncientHit(name=n, source="《伤寒论》") for n in names}
    return _diagnosed(ancient_seen=seen)


def test_recommend_ancient_rejects_unseen_name(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(
        registry["recommend_ancient"], _with_seen(),
        registry["recommend_ancient"].args_model(names=["没查过的方"]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "unknown_candidate"


def test_recommend_ancient_rejects_more_than_five(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    names = [f"方-{i}" for i in range(6)]
    out = run_tool(
        registry["recommend_ancient"], _with_seen(tuple(names)),
        registry["recommend_ancient"].args_model(names=names),
    )
    assert json.loads(out.message)["error"] == "too_many_selected"


def test_recommend_ancient_is_idempotent_and_survives_new_search(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    first = run_tool(
        registry["recommend_ancient"], _with_seen(),
        registry["recommend_ancient"].args_model(names=["方-甲"]),
    )
    second = run_tool(
        registry["recommend_ancient"], first.update,
        registry["recommend_ancient"].args_model(names=["方-乙"]),
    )
    picked = second.update["inference"].ancient_selected
    assert [hit.name for hit in picked] == ["方-乙"]      # 覆盖而非累加

    searched = run_tool(
        registry["search_ancient"], second.update,
        registry["search_ancient"].args_model(keywords="痞满"),
    )
    assert [h.name for h in searched.update["inference"].ancient_selected] == ["方-乙"]
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: FAIL —— `KeyError: 'recommend_ancient'`

**Step 3: 改实现**

`src/tcm_agent/tools/formula.py` 增加：

```python
MAX_SELECTED = 5


class RecommendAncientArgs(BaseModel):
    names: list[str] = Field(
        min_length=1,
        description="从本会话 search_ancient 结果里挑出的方名，逐字照抄",
    )
    note: str | None = Field(default=None, description="一句话说明挑选理由")


def build_recommend_ancient(deps) -> ToolSpec:
    def handler(state: AgentState, args: RecommendAncientArgs) -> ToolOutcome:
        require_tools(state, "recommend_ancient")
        require_stage(state, Stage.DIAGNOSED, Stage.FORMULATED)

        current = state["inference"]
        names = list(dict.fromkeys(n.strip() for n in args.names if n and n.strip()))
        if not names:
            raise ToolError("empty_selection", "至少要选一首方")
        if len(names) > MAX_SELECTED:
            raise ToolError(
                "too_many_selected",
                f"最多选 {MAX_SELECTED} 首，本次给了 {len(names)} 首",
            )
        missing = [n for n in names if n not in current.ancient_seen]
        if missing:
            raise ToolError(
                "unknown_candidate",
                f"{'、'.join(missing)} 不在本会话的检索结果里；先 search_ancient 再选",
            )

        picked = tuple(current.ancient_seen[n] for n in names)
        after = current.model_copy(update={
            "ancient_selected": picked,
            "audit": current.audit + [AuditEvent(
                step="ancient", reason="selected", detail="、".join(names)
            )],
        })
        outcome = success(
            after,
            f"已选 {len(picked)} 首典籍参考",
            stage=after.stage.value,
            selected=[_ancient_item(hit) for hit in picked],
            note=args.note,
            disclaimer=(
                "典籍方剂为按检索词相似召回的参考，不构成治疗建议；"
                "原文剂量未校订，不可直接照用。"
            ),
        )
        return ToolOutcome(
            ok=True,
            summary=outcome.summary,
            message=outcome.message,
            update={"inference": after, "version": int(state.get("version") or 0) + 1},
        )

    return ToolSpec(
        name="recommend_ancient",
        description=TOOL_DESCRIPTIONS["recommend_ancient"],
        args_model=RecommendAncientArgs,
        handler=handler,
    )
```

`src/tcm_agent/tools/__init__.py` 的 `specs` 列表在 `formula_tools.build_search_ancient(...)` 之后插入：

```python
        formula_tools.build_recommend_ancient(deps),
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_formula.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/tools/formula.py src/tcm_agent/tools/__init__.py tests/test_agent_tools_formula.py
git commit -m "feat(tools): 新增 recommend_ancient，由 Agent 决定采用哪几首典籍方"
```

---

## Task 7: 阶段绑定与提示词

**Files:**
- Modify: `src/tcm_agent/state.py:29-47`
- Modify: `src/tcm_agent/prompts.py:131-142`（`_ancient_lines`）、`:218-225`（描述）
- Test: `tests/test_agent_stage_tools.py`（新建）

**Step 1: 写失败测试**

新建 `tests/test_agent_stage_tools.py`：

```python
from tcm_agent.state import tools_for
from tcm_inference.domain.state import Stage


def test_diagnosed_exposes_both_ancient_tools() -> None:
    tools = tools_for(Stage.DIAGNOSED)
    assert "search_ancient" in tools
    assert "recommend_ancient" in tools
    assert "recommend_formulas" in tools


def test_formulated_can_still_search_and_select() -> None:
    tools = tools_for(Stage.FORMULATED)
    assert "search_ancient" in tools
    assert "recommend_ancient" in tools


def test_evidence_tools_carry_mention_tools() -> None:
    for stage in (Stage.CREATED, Stage.NORMALIZED, Stage.AWAITING_FOLLOWUP):
        tools = tools_for(stage)
        assert "record_other_mention" in tools
        assert "forget_other_mention" in tools
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_stage_tools.py -q
```
Expected: FAIL —— `"search_ancient" not in tools`（当前只在 FORMULATED）

**Step 3: 改实现**

`src/tcm_agent/state.py`：

```python
STAGE_TOOLS: dict[Stage, tuple[str, ...]] = {
    Stage.CREATED: (
        "recall_atoms", "add_symptoms", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.NORMALIZED: (
        "recall_atoms", "add_symptoms", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.AWAITING_FOLLOWUP: (
        "recall_atoms", "add_symptoms", "remove_symptom",
        "record_other_mention", "forget_other_mention", "diagnose",
    ),
    Stage.DIAGNOSED: (
        "recall_atoms",
        "diagnose",
        "reopen_diagnosis",
        "recommend_formulas",
        "search_ancient",
        "recommend_ancient",
    ),
    Stage.FORMULATED: (
        "search_ancient", "recommend_ancient", "finish", "generate_emr",
    ),
    Stage.HALTED: (),
    Stage.COMPLETED: (),
}
```

> `record_other_mention` / `forget_other_mention` 的工具在 Task 10 才实现；此步先改阶段表，测试会因 `tools_for` 只看元组而通过。

`src/tcm_agent/prompts.py` 的 `_ancient_lines`：

```python
def _ancient_lines(state: InferenceState) -> list[str]:
    picked = list(getattr(state, "ancient_selected", ()) or ())
    if not picked:
        return []
    names = [hit.name for hit in picked[:5]]
    return ["典籍参考（Agent 已选，仅供参考）：" + "、".join(names)]
```

工具描述改这三条：

```python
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
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_stage_tools.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/state.py src/tcm_agent/prompts.py tests/test_agent_stage_tools.py
git commit -m "feat(agent): 典籍检索与选择在辨证后即可用，提示词同步"
```

---

## Task 8: 删除 fusion、`atom_quotes` 与 `Verdict` 注册

**Files:**
- Delete: `src/tcm_inference/llm/fusion.py`、`tests/test_fusion.py`
- Modify: `src/tcm_agent/session.py:63`
- Modify: `src/tcm_agent/tools/formula.py:39-49`（删 `atom_quotes`）
- Test: 全量回归

**Step 1: 先确认没有残留引用**

```bash
grep -rn "fusion\|atom_quotes\|Verdict" --include=*.py src/ tests/ scripts/
```
Expected: 只剩 `session.py:63`、`formula.py` 的 `atom_quotes` 定义、`fusion.py` 自身、`test_fusion.py`

**Step 2: 删文件与注册**

```bash
rm src/tcm_inference/llm/fusion.py tests/test_fusion.py
```

`src/tcm_agent/session.py` 的白名单里删掉：

```python
    ("tcm_inference.llm.fusion", "Verdict"),
```

`src/tcm_agent/tools/formula.py` 删掉整个 `atom_quotes` 函数。

**Step 3: 跑全量，修残留**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
Expected: 可能有旧的 `test_agent_flow` 断言 `ancient` 字段而失败；按下一条修。

若出现 `KeyError: 'ancient'` 或 `assert payload["data"]["ancient"]` 类失败，把该断言改为检查 `note` 含 `search_ancient`。

**Step 4: 复跑全量**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
Expected: PASS（skip 数不变）

**Step 5: Commit**

```bash
git add -A
git commit -m "refactor: 退役典籍融合判定（fusion/atom_quotes/Verdict）"
```

---

## Task 9: 快照与上下文的典籍字段

**Files:**
- Modify: `src/tcm_agent/view.py:82-87`（`AncientView`）、`:256-271`（`_ancient`）
- Test: `tests/test_api_snapshot.py`（追加）

**Step 1: 写失败测试**

新建 `tests/test_view_ancient.py`（直接测 `view`，不走 API，避免构造整套会话）：

```python
from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.retrieval.ancient import AncientHit


def test_ancient_view_uses_selected_only(fake_deps) -> None:
    state = initial_state("s1")
    hit = AncientHit(
        name="半夏泻心汤", source="《伤寒论》", function="和胃降逆",
        composition=("半夏 10g",), usage="水煎服",
    )
    state["inference"] = state["inference"].model_copy(update={
        "ancient_selected": (hit,),
    })

    view = from_state(state, fake_deps)

    assert [row.name for row in view.ancient] == ["半夏泻心汤"]
    assert view.ancient[0].composition_raw == "半夏 10g"
    assert view.ancient[0].usage == "水煎服"
    assert "direction" not in view.ancient[0].model_dump()


def test_empty_selection_renders_empty_ancient(fake_deps) -> None:
    view = from_state(initial_state("s1"), fake_deps)
    assert view.ancient == []
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_view_ancient.py -q
```
Expected: FAIL —— `AncientView` 没有 `composition_raw`

**Step 3: 改实现**

`view.py`：

```python
class AncientView(BaseModel):
    name: str
    source: str = ""
    function: str = ""
    composition_raw: str = ""
    usage: str = ""
```

```python
def _ancient(state: AgentState) -> list[AncientView]:
    picked = list(getattr(state["inference"], "ancient_selected", ()) or ())
    return [
        AncientView(
            name=hit.name,
            source=hit.source,
            function=hit.function,
            composition_raw=hit.composition[0] if hit.composition else "",
            usage=hit.usage,
        )
        for hit in picked
    ]
```

`view.py` 顶部删掉不再使用的 `AncientEvidence` 导入（若有）。

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_view_ancient.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/view.py tests/test_view_ancient.py
git commit -m "feat(view): 典籍区只渲染 Agent 已选的方"
```

---

## Task 10: 前端「典籍参考」区

**Files:**
- Modify: `D:\workspace\src\tcm\tcm_frontend\src\components\panel\FormulaTab.vue`

**Step 1: 改模板**

把 `<div v-if="ancient.length" class="block">…</div>` 整块从 `<template v-if="view && …">` 里**移出来**，放到 `</template>` 之后、`<p v-else …>` 之前：

```vue
    <div v-if="ancient.length" class="block ancient">
      <h4>典籍参考<span class="hint">相似推荐，非治疗建议</span></h4>
      <div v-for="item in ancient" :key="item.name" class="ancient-row">
        <p class="name">{{ item.name }}<span v-if="item.source">《{{ item.source }}》</span></p>
        <p v-if="item.function" class="muted">{{ item.function }}</p>
        <p v-if="item.composition_raw" class="muted small">组成：{{ item.composition_raw }}</p>
        <p v-if="item.usage" class="muted small">用法：{{ item.usage }}</p>
      </div>
      <p class="muted small">原文剂量未校订，不可直接照用。</p>
    </div>
```

`<script setup>` 删掉 `DIRECTION_TEXT` 与 `directionText`。

样式追加：

```css
.ancient-row {
  border-bottom: 1px dashed var(--line);
  padding: 4px 0;
}
.ancient-row .name {
  margin: 0;
}
.hint {
  margin-left: 6px;
  font-size: 10px;
  color: var(--muted);
}
```

**Step 2: 构建验证**

```bash
cd /d/workspace/src/tcm/tcm_frontend && npm run build
```
Expected: `✓ built in …`，无报错

**Step 3: Commit**

```bash
cd /d/workspace/src/tcm/tcm_frontend
git add src/components/panel/FormulaTab.vue
git commit -m "feat(panel): 典籍参考独立成区，展示组成与用法"
```

---

# 阶段二：A13 库外表述去伪原子

## Task 11: `Mention` 加 id，状态换成 `other_mentions`

**Files:**
- Modify: `src/tcm_inference/domain/evidence.py`
- Modify: `src/tcm_inference/domain/state.py:90-98`（`mention_texts`）、`:99-110`（`red_flag_text`）、`:129-145`（`with_mention`）
- Test: `tests/test_state.py`（追加）

**Step 1: 写失败测试**

```python
def test_other_mention_roundtrip() -> None:
    state = InferenceState.new("s").with_other_mention("心里发慌", turn=2)
    mention = state.other_mentions[0]

    assert mention.text == "心里发慌"
    assert mention.turn == 2
    assert len(mention.mention_id) == 8
    assert state.mention_texts() == ["心里发慌"]
    assert "L1-X-OTHER" not in state.evidence


def test_without_mention_removes_by_id() -> None:
    state = InferenceState.new("s").with_other_mention("心里发慌")
    mention_id = state.other_mentions[0].mention_id

    after = state.without_mention(mention_id)

    assert after.other_mentions == ()
    assert after.mention_texts() == []


def test_other_mention_keeps_stage_and_diagnosis() -> None:
    state = InferenceState.new("s").model_copy(update={"stage": Stage.NORMALIZED})
    after = state.with_other_mention("心里发慌")

    assert after.stage == Stage.NORMALIZED      # 不清阶段
    assert after.diagnosis is None
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py -q
```
Expected: FAIL —— `AttributeError: 'InferenceState' object has no attribute 'with_other_mention'`

**Step 3: 改实现**

`domain/evidence.py` 整体替换为：

```python
from typing import Literal

from pydantic import BaseModel, Field

Source = Literal["text", "click", "tongue_model", "pulse_device", "doctor", "agent"]
"""证据来源。

``agent`` 专指「医生端 Agent 从患者原话里提取」，与医生手点（``doctor`` /
``click``）区分开：只有 ``agent`` 来源的症状允许被 Agent 自己删除。
"""

EvidenceStatus = Literal["active", "removed_by_agent", "removed_by_doctor"]
"""证据状态。删除不销账：保留原值与来源，面板灰显，审计可回溯。"""


class Mention(BaseModel):
    """一句库外表述的原文留痕。不参与辨证，只用于红旗扫描与留档。"""

    mention_id: str
    text: str
    turn: int = 0


class Evidence(BaseModel):
    atom_id: str
    source: Source
    confidence: float = Field(ge=0, le=1)
    raw: str | None = None
    model_version: str | None = None
    corrected_from: str | None = None
    # 指向 app.db 里 raw_payload 表的主键；只有多模态识别会带
    raw_payload_ref: str | None = None
    status: EvidenceStatus = "active"

    @property
    def active(self) -> bool:
        return self.status == "active"
```

`domain/state.py`：

- 顶部 `import uuid`，导入改为 `from .evidence import Evidence, Mention`
- 字段区加：

```python
    other_mentions: tuple[Mention, ...] = ()
```

- `mention_texts` 改为：

```python
    def mention_texts(self) -> list[str]:
        """库外表述的原文，供红旗扫描与上下文展示。"""
        return [m.text for m in self.other_mentions]
```

- `red_flag_text` 里 `parts.extend(m.text for m in ev.mentions)` 改为 `parts.extend(self.mention_texts())`
- 删 `with_mention`，新增：

```python
    def with_other_mention(self, text: str, turn: int = 0) -> InferenceState:
        """追加一条库外表述。

        只碰 ``other_mentions`` 与 audit：它不参与判据，清下游结论只会让 Agent
        白跑一次 diagnose。
        """
        mention = Mention(mention_id=uuid.uuid4().hex[:8], text=text, turn=turn)
        return self.model_copy(update={
            "other_mentions": self.other_mentions + (mention,),
            "audit": self.audit + [AuditEvent(
                step="ingest", reason="other_mention", detail=mention.mention_id
            )],
        })

    def without_mention(self, mention_id: str) -> InferenceState:
        """按 id 删除；不存在时原样返回，由工具层判错。"""
        kept = tuple(m for m in self.other_mentions if m.mention_id != mention_id)
        if len(kept) == len(self.other_mentions):
            return self
        return self.model_copy(update={
            "other_mentions": kept,
            "audit": self.audit + [AuditEvent(
                step="ingest", reason="mention_forgot", detail=mention_id
            )],
        })
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_inference/domain/evidence.py src/tcm_inference/domain/state.py tests/test_state.py
git commit -m "feat(state): 库外表述改用 other_mentions 字段，Mention 带 id"
```

---

## Task 12: `record_other_mention` / `forget_other_mention`

**Files:**
- Modify: `src/tcm_agent/tools/evidence.py`
- Modify: `src/tcm_agent/tools/__init__.py`
- Modify: `src/tcm_agent/prompts.py`（`TOOL_DESCRIPTIONS`）
- Test: `tests/test_agent_tools_mention.py`（新建）

**Step 1: 写失败测试**

```python
"""record_other_mention / forget_other_mention 的契约。"""

from __future__ import annotations

import json

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.state import Stage


def test_record_returns_id_and_keeps_stage(fake_deps) -> None:
    registry = build_registry(fake_deps)
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(update={"stage": Stage.NORMALIZED})

    out = run_tool(
        registry["record_other_mention"], state,
        registry["record_other_mention"].args_model(text="心里发慌"),
    )

    payload = json.loads(out.message)
    assert out.ok, payload
    mention_id = payload["data"]["mention_id"]
    assert len(mention_id) == 8
    after = out.update["inference"]
    assert after.stage == Stage.NORMALIZED
    assert after.mention_texts() == ["心里发慌"]


def test_forget_unknown_id_is_rejected(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["forget_other_mention"], initial_state("s1"),
        registry["forget_other_mention"].args_model(mention_id="nope"),
    )
    assert json.loads(out.message)["error"] == "unknown_mention"


def test_forget_removes_recorded_mention(fake_deps) -> None:
    registry = build_registry(fake_deps)
    recorded = run_tool(
        registry["record_other_mention"], initial_state("s1"),
        registry["record_other_mention"].args_model(text="心里发慌"),
    )
    mention_id = json.loads(recorded.message)["data"]["mention_id"]

    out = run_tool(
        registry["forget_other_mention"], recorded.update,
        registry["forget_other_mention"].args_model(mention_id=mention_id),
    )

    assert out.ok
    assert out.update["inference"].other_mentions == ()
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_mention.py -q
```
Expected: FAIL —— `KeyError: 'record_other_mention'`

**Step 3: 改实现**

`src/tcm_agent/tools/evidence.py` 追加：

```python
class RecordMentionArgs(BaseModel):
    text: str = Field(min_length=1, description="患者原话里对不上知识库原子的那一句")


class ForgetMentionArgs(BaseModel):
    mention_id: str = Field(description="record_other_mention 返回的 id")


def build_record_mention(deps: Deps) -> ToolSpec:
    def handler(state: AgentState, args: RecordMentionArgs) -> ToolOutcome:
        require_tools(state, "record_other_mention")
        require_editable(state)

        text = (args.text or "").strip()
        if not text:
            raise ToolError("empty_mention", "库外表述不能为空")

        current = state["inference"]
        after = current.with_other_mention(text, turn=int(state.get("turn") or 0))
        after = redflag_step.run(after, deps)  # 库外表述参与红旗扫描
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
```

`src/tcm_agent/tools/__init__.py` 在 `evidence_tools.build_remove(deps)` 后插入：

```python
        evidence_tools.build_record_mention(deps),
        evidence_tools.build_forget_mention(deps),
```

`prompts.py` 的 `TOOL_DESCRIPTIONS` 增加：

```python
    "record_other_mention": (
        "记录一句对不上知识库原子的患者表述（原文摘录）。"
        "只用于红旗校验与病历留档，**不参与辨证**；不要用它代替能对上原子的症状。"
        "返回 mention_id，需要撤销时用 forget_other_mention。"
    ),
    "forget_other_mention": (
        "删掉一条记错的原文摘录。只能删本会话 record_other_mention 返回过的 id。"
    ),
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_mention.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_agent/tools/evidence.py src/tcm_agent/tools/__init__.py src/tcm_agent/prompts.py tests/test_agent_tools_mention.py
git commit -m "feat(tools): 库外表述改用 record/forget_other_mention"
```

---

## Task 13: 删伪原子，快照与提示词改读新字段

**Files:**
- Modify: `src/tcm_agent/view.py:18`（导入）、`:51-54`（`MentionView`）、`:150-170`（`_evidence`）、`:274-291`（`from_state`）
- Modify: `src/tcm_inference/steps/base.py:48-72`（`symptom_hits` docstring）
- Test: `tests/test_view_mention.py`（新建）

**Step 1: 写失败测试**

```python
from tcm_agent.state import initial_state
from tcm_agent.view import from_state


def test_pseudo_atom_never_appears_in_evidence(fake_deps) -> None:
    state = initial_state("s1")
    state["inference"] = state["inference"].with_other_mention("心里发慌")

    view = from_state(state, fake_deps)

    assert view.evidence == []
    assert [m.text for m in view.other_mentions] == ["心里发慌"]
    assert len(view.other_mentions[0].mention_id) == 8
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_view_mention.py -q
```
Expected: FAIL —— `view.evidence` 里出现 `atom_id == "L1-X-OTHER"`（或 `MentionView` 无 `mention_id`）

**Step 3: 改实现**

`view.py`：

```python
class MentionView(BaseModel):
    mention_id: str
    text: str
    turn: int = 0
```

`_evidence` 去掉 mentions 返回值与伪原子分支：

```python
def _evidence(state: AgentState, repo: Any) -> list[EvidenceView]:
    atoms = repo.atoms()
    return [
        EvidenceView(
            atom_id=atom_id,
            name=atoms[atom_id]["name"] if atom_id in atoms else atom_id,
            source=ev.source,
            confidence=ev.confidence,
            raw=ev.raw,
            status=ev.status,
            raw_payload_ref=ev.raw_payload_ref,
        )
        for atom_id, ev in state["inference"].evidence.items()
    ]
```

`from_state` 改为：

```python
def from_state(state: AgentState, deps: Any) -> SessionView:
    inference = state["inference"]
    return SessionView(
        ...
        evidence=_evidence(state, deps.repo),
        other_mentions=[
            MentionView(mention_id=m.mention_id, text=m.text, turn=m.turn)
            for m in inference.other_mentions
        ],
        ...
    )
```

删掉 `from tcm_inference.domain.evidence import PSEUDO_ATOM_ID` 导入。

`symptom_hits` 的 docstring 第 2 条改成：

```
    - 知识库里没有的原子（历史脏数据）：库外症状已改走 ``other_mentions``，
      判据无法给它们打分，也不能因为查不到名称而抛错。
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_view_mention.py tests/test_api_snapshot.py -q
```
Expected: PASS

**Step 5: 修掉两个断言伪原子的既有用例**

这两处会失败，必须同时改：

| 文件 | 现在断言 | 改成 |
|---|---|---|
| `tests/test_agent_contract.py:74` `test_view_reports_other_mentions` | `assert "L1-X-OTHER" in {e.atom_id for e in view.evidence}` | `assert view.evidence == []`（或按该 fixture 实际录入的原子断言），并保留 `other_mentions` 的文本断言 |
| `tests/test_agent_flow.py:261` `test_unknown_symptom_becomes_mention` | 走 `add_symptoms` 落入伪原子 | 改名为 `test_other_mention_flow`：FakeLLM 第一步改调 `tool("record_other_mention", text="心里发慌")`，断言 `other_mentions == ["心里发慌"]` 且 `"L1-X-OTHER" not in active_ids()` |

若 `test_agent_contract` 的 `store` fixture 本身是用 `add_symptoms` 造出的库外表述，把 fixture 里那一步换成 `record_other_mention`。

**Step 6: 复跑**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
Expected: PASS

**Step 7: Commit**

```bash
git add src/tcm_agent/view.py src/tcm_inference/steps/base.py tests/test_view_mention.py tests/test_agent_contract.py tests/test_agent_flow.py
git commit -m "refactor(view): 快照不再输出伪原子，other_mentions 带 id"
```

---

## Task 14: 前端「原文摘录」区

**Files:**
- Modify: `D:\workspace\src\tcm\tcm_frontend\src\components\panel\EvidenceTab.vue`
- Modify: `D:\workspace\src\tcm\tcm_frontend\src\views\WorkspaceView.vue:33-44`

**Step 1: 加 prop 与区块**

`EvidenceTab.vue` 的 `<script setup>` props 增加：

```js
  mentions: { type: Array, default: () => [] }
```

模板在证据分组之后、`unmapped` 警告之前插入：

```vue
    <div v-if="mentions.length" class="group mentions">
      <h4>原文摘录<span class="count">{{ mentions.length }}</span></h4>
      <p class="muted small">患者表述，未能对应到知识库原子；只用于红旗校验与留档，不参与辨证。</p>
      <div v-for="item in mentions" :key="item.mention_id" class="mention">
        <span>{{ item.text }}</span>
      </div>
    </div>
```

样式追加：

```css
.mentions .small {
  font-size: 10px;
  margin: 0 0 4px;
}
.mention {
  padding: 4px 0;
  border-bottom: 1px dashed var(--line);
  color: var(--muted);
}
```

`WorkspaceView.vue` 传参：

```vue
              :mentions="sessions.snapshot?.other_mentions || []"
```

**Step 2: 构建验证**

```bash
cd /d/workspace/src/tcm/tcm_frontend && npm run build
```
Expected: `✓ built in …`

**Step 3: Commit**

```bash
cd /d/workspace/src/tcm/tcm_frontend
git add src/components/panel/EvidenceTab.vue src/views/WorkspaceView.vue
git commit -m "feat(panel): 证据页新增原文摘录区"
```

---

# 阶段三：A8 只认精确原子名

## Task 15: `resolve_atom` 严格化

**Files:**
- Modify: `src/tcm_agent/tools/evidence.py:49-93`（`resolve_atom`、`_merge_one`）、`:108-149`（`build_add`）、`:152-190`（`build_remove`）
- Test: `tests/test_agent_tools_evidence.py`（新建）

**Step 1: 写失败测试**

```python
"""add_symptoms / remove_symptom 只认 id 与精确原子名。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.state import Stage


def _editable() -> dict:
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(update={"stage": Stage.NORMALIZED})
    return state


def test_exact_name_is_recorded_with_raw(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(
            items=[{"name": "胃脘隐痛", "raw": "胃里隐隐地疼"}]
        ),
    )
    payload = json.loads(out.message)
    assert out.ok, payload
    evidence = out.update["inference"].evidence["L1-S001"]
    assert evidence.raw == "胃里隐隐地疼"


def test_wrong_name_is_unknown_atom(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(items=[{"name": "胃里不得劲"}]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "unknown_atom"
    assert "recall_atoms" in payload["reason"]


def test_raw_only_is_missing_name(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(items=[{"raw": "心里发慌"}]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "missing_name"
    assert "record_other_mention" in payload["reason"]


def test_remove_wrong_name_is_unknown_atom(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["remove_symptom"], _editable(),
        registry["remove_symptom"].args_model(atom_id="胃里不得劲"),
    )
    assert json.loads(out.message)["error"] == "unknown_atom"
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_evidence.py -q
```
Expected: FAIL —— 写错名字当前会落库外表述（`ok=True`）

**Step 3: 改实现**

替换 `resolve_atom`：

```python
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
```

`_merge_one` 改为（去掉 `other` 分支）：

```python
def _merge_one(
    state: InferenceState, repo, item: SymptomItem, turn: int
) -> tuple[InferenceState, str, str]:
    """录入一项。返回 ``(新状态, 标记, atom_id)``。"""
    raw = (item.raw or "").strip() or None
    atom_id = resolve_atom(repo, item.atom_id, item.name)

    existing = state.evidence.get(atom_id)
    if existing is not None and existing.active and existing.source != "agent":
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
```

`build_add` 里删除 `others` 相关：

```python
        current = state["inference"]
        added: list[str] = []
        skipped: list[str] = []
        for item in args.items:
            current, mark, key = _merge_one(current, deps.repo, item, turn)
            (added if mark == "added" else skipped).append(key)

        flagged = redflag_step.run(current, deps)

        parts = [f"录入 {len(added)} 项"]
        if skipped:
            parts.append(f"已存在（非 Agent 来源，未覆盖）{len(skipped)} 项")
        if flagged.stage == Stage.HALTED:
            parts.append("命中红旗，已中断")

        outcome = success(
            flagged,
            "，".join(parts),
            added=added,
            skipped=skipped,
            halted=flagged.stage == Stage.HALTED,
            red_flags=[hit.text for hit in flagged.red_flags],
        )
```

`build_remove` 里：

```python
        atom_id = resolve_atom(deps.repo, args.atom_id, args.atom_id)
        evidence = current.evidence.get(atom_id)
        if evidence is None or not evidence.active:
            raise ToolError("unknown_evidence", f"账上没有有效的 {atom_id}")
```

`prompts.py` 的 `add_symptoms` 描述与 `SYSTEM_PROMPT` 第 3 条：

```python
    "add_symptoms": (
        "录入症状。每项给 atom_id（优先）或 name——name 必须与知识库原子名**逐字一致**，"
        "拿不准就先 recall_atoms 看候选。raw 填患者原话片段。"
        "对不上原子的说法用 record_other_mention，不要塞进这里。"
        "uncertain=true 表示患者语气含糊。录入后系统会清空下游结论并跑红旗检查。"
    ),
```

`SYSTEM_PROMPT` 第 3 条：

```
3. 症状名必须与知识库原子名逐字一致；不确定就先 recall_atoms 看候选。对不上的
   患者表述用 record_other_mention 记录，不要自己造症状名，也不要塞进 add_symptoms。
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_agent_tools_evidence.py -q
```
Expected: PASS

**Step 5: 全量回归**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
Expected: PASS。若 `test_agent_flow` 里还有「add_symptoms 传库外名」的用例，按 Task 13 Step 5 的口径改成 `record_other_mention`。

**Step 6: Commit**

```bash
git add src/tcm_agent/tools/evidence.py src/tcm_agent/prompts.py tests/test_agent_tools_evidence.py
git commit -m "feat(tools): 症状录入只认 id 与精确原子名，库外改走 record_other_mention"
```

---

## Task 16: 删 `term_index` 全链

**Files:**
- Modify: `src/tcm_inference/graph/repository.py:5`（docstring）、`:78-80`（协议）、`:91-140`（`build_term_index`）
- Modify: `src/tcm_inference/graph/memory.py:16`、`:112-121`
- Modify: `src/tcm_inference/graph/neo4j_repo.py:21`、`:156-165`
- Modify: `tests/conftest.py:192`、`TERM_INDEX`（`:41`）
- Delete tests: `tests/test_repository_memory.py::test_term_index_colloquial`、`tests/test_repository_neo4j.py::test_term_index`

**Step 1: 确认无调用方**

```bash
grep -rn "term_index\|build_term_index" --include=*.py src/ tests/
```
Expected: 只剩定义处、两个实现、conftest、两个仓储测试

**Step 2: 删实现与测试**

- `repository.py`：删协议方法、`build_term_index` 函数、模块 docstring 第 1 条
- `memory.py`：`from .repository import build_pattern_list`（去掉 `build_term_index`），删 `_term_index` 与 `term_index()` 方法
- `neo4j_repo.py`：同上
- `conftest.py`：删 `TERM_INDEX` 与 `FakeRepo.term_index`
- 两个仓储测试里删对应用例

**Step 3: 跑全量**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
Expected: PASS；若报 `AttributeError: term_index`，说明还有遗漏的调用点，按报错逐个删。

**Step 4: 验证保留项仍在用**

```bash
grep -rn "colloquial" src/tcm_inference/text/shortlist.py
grep -rn "pattern_list()" src/ | head
```
Expected: `shortlist._lex_parts` 仍引用 `atom["colloquial"]`；`_modifier_names` 仍调用 `repo.pattern_list()`

**Step 5: Commit**

```bash
git add -A
git commit -m "refactor(repo): 删除 term_index 全链，解析只走精确名"
```

---

# 阶段四：A15 接档案 + 禁忌原子化

## Task 17: `PatientProfile` 上移 domain，状态加 `profile`

**Files:**
- Create: `src/tcm_inference/domain/profile.py`
- Modify: `src/tcm_inference/safety.py:43-53`（删定义，改导入）
- Modify: `src/tcm_inference/domain/state.py`（字段）
- Modify: `src/tcm_agent/session.py:45-64`（msgpack）
- Test: `tests/test_state.py`（追加）

**Step 1: 写失败测试**

```python
def test_profile_defaults_and_roundtrip() -> None:
    from tcm_inference.domain.profile import PatientProfile

    state = InferenceState.new("s")
    assert state.profile.age is None
    assert state.profile.conditions == []

    after = state.model_copy(update={
        "profile": PatientProfile(age=41, conditions=["高血压"]),
    })
    dumped = after.model_dump()
    assert dumped["profile"] == {
        "pregnant": False, "lactating": False, "menstruating": False,
        "age": 41, "sex": "unknown", "conditions": ["高血压"],
    }
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py::test_profile_defaults_and_roundtrip -q
```
Expected: FAIL —— `InferenceState` 没有 `profile`

**Step 3: 改实现**

新建 `src/tcm_inference/domain/profile.py`：

```python
"""患者档案：安全校验唯一的人口学与既往史来源。

这些字段**只**来自医生填写的患者记录，绝不从对话里解析——文本到事实的
判断归 Agent，档案是结构化输入。
"""

from pydantic import BaseModel, Field


class PatientProfile(BaseModel):
    pregnant: bool = False
    lactating: bool = False
    menstruating: bool = False
    age: int | None = None
    sex: str = "unknown"
    # 既往史与过敏史原文，由医生在患者档案里填写
    conditions: list[str] = Field(default_factory=list)
```

`safety.py`：

```python
from .domain.profile import PatientProfile

__all__ = ["PatientProfile", ...]   # 保持 from tcm_inference.safety import PatientProfile 可用
```

并删掉原 dataclass 定义（`field` 若不再使用，一并从 `dataclasses` 导入里移除）。

`domain/state.py`：

```python
from pydantic import BaseModel, Field          # Field 是新增的
from .profile import PatientProfile            # 新增
...
    profile: PatientProfile = Field(default_factory=PatientProfile)
```

`schema_version` 改为 `"state.v2"`。

`session.py` 的 `ALLOWED_MSGPACK_MODULES` 增加：

```python
    ("tcm_inference.domain.profile", "PatientProfile"),
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_state.py tests/test_safety.py -q
```
Expected: PASS

**Step 5: Commit**

```bash
git add src/tcm_inference/domain/profile.py src/tcm_inference/domain/state.py src/tcm_inference/safety.py src/tcm_agent/session.py tests/test_state.py
git commit -m "feat(profile): PatientProfile 上移 domain 并进入会话状态"
```

---

## Task 18: 禁忌触发只读原子与档案

**Files:**
- Modify: `src/tcm_inference/safety.py:214-268`（`_triggered` / `_check_symptom_taboo`）、`:347-390`（`check_formula`）
- Test: `tests/test_safety_trigger.py`（新建）

**Step 1: 写失败测试**

```python
"""症状禁忌的触发口径：只认原子、证型 id 与患者档案。"""

from __future__ import annotations

from tcm_inference.domain.profile import PatientProfile
from tcm_inference.safety import _triggered


def _rule(**kw):
    base = {"id": "TB-X", "trigger_type": "symptom", "normalized": [], "herbs": []}
    base.update(kw)
    return base


def test_symptom_rule_ignores_free_text() -> None:
    rule = _rule(trigger_type="symptom", l1_ids=["L1-S012"], normalized=["呕吐"])
    assert _triggered(rule, PatientProfile(), {"L1-S012"}, "", "") is True
    assert _triggered(rule, PatientProfile(), set(), "", "") is False


def test_syndrome_rule_uses_id_not_name() -> None:
    rule = _rule(trigger_type="syndrome", syndrome_ids=["S-05"], raw_symptoms=["脾胃虚寒"])
    assert _triggered(rule, PatientProfile(), set(), "S-05", "") is True
    assert _triggered(rule, PatientProfile(), set(), "S-99", "") is False


def test_profile_rule_reads_conditions() -> None:
    rule = _rule(trigger_type="profile", normalized=["高血压"])
    assert _triggered(rule, PatientProfile(conditions=["高血压 10 年"]), set(), "", "") is True
    assert _triggered(rule, PatientProfile(), set(), "", "") is False


def test_demographic_profile_rule_uses_flags() -> None:
    rule = _rule(trigger_type="profile", normalized=["妊娠"])
    assert _triggered(rule, PatientProfile(pregnant=True), set(), "", "") is True


def test_unknown_trigger_type_returns_false() -> None:
    rule = _rule(trigger_type="history", normalized=["胃病"])
    assert _triggered(rule, PatientProfile(conditions=["胃病"]), set(), "", "") is False
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_safety_trigger.py -q
```
Expected: FAIL —— `_triggered()` 需要 `raw_text` 参数（`TypeError`）

**Step 3: 改实现**

`safety.py` 的 `_triggered` 替换为：

```python
def _triggered(
    rule: dict,
    profile: PatientProfile,
    active_atoms: set[str],
    syndrome_id: str,
) -> bool:
    """禁忌触发：只吃「已录入原子 + 证型 id + 患者档案」。

    不看患者对话原文——文本到原子的判断归 Agent，这里只做集合与字段判断。
    """
    ttype = rule["trigger_type"]

    if ttype == "symptom":
        return bool(set(rule.get("l1_ids") or []) & active_atoms)

    if ttype == "syndrome":
        return bool(syndrome_id and syndrome_id in (rule.get("syndrome_ids") or []))

    if ttype == "profile":
        text = " ".join(profile.conditions)
        if any(k in text for k in rule.get("normalized") or []):
            return True
        return any(
            getattr(profile, attr)
            for kw, attr in _DEMO_KEYS.items()
            if kw in " ".join(rule.get("normalized") or [])
        )

    return False
```

`_check_symptom_taboo`：

- 签名删 `syndrome_name` 与 `raw_text`
- 调用改为 `_triggered(rule, profile, active_atoms, syndrome_id)`
- 未知 `trigger_type` 记 audit：在 `_triggered` 返回 False 且 `ttype not in {"symptom","syndrome","profile"}` 时，向 findings 追加一条 `("warn", f"{rule['id']} 的 trigger_type={ttype} 未识别，已跳过")`

`check_formula`：

- 删 `raw_text: str = ""` 参数
- 内部与 `_check_symptom_taboo` 的传参同步删除

`steps/formulas.py:129-135`：

```python
        report: SafetyReport = check_formula(
            formula,
            deps.repo,
            profile=state.profile,
            active_atoms=active_atoms,
            syndrome_id=top.syndrome_id,
        )
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_safety_trigger.py tests/test_safety.py tests/test_steps_flow.py -q
```
Expected: PASS；`test_safety.py` 里若有 `raw_text=` 传参的用例，按新签名删除该参数

**Step 5: Commit**

```bash
git add src/tcm_inference/safety.py src/tcm_inference/steps/formulas.py tests/test_safety_trigger.py
git commit -m "feat(safety): 禁忌只认原子/证型/档案，不再读对话原文"
```

---

## Task 19: 红旗吃档案，API 每轮注入

**Files:**
- Modify: `src/tcm_agent/session.py:165-210`（`redflag_step.run` 两处）、`:214`（`respond`）、`:268-277`（`_payload`）
- Modify: `src/tcm_agent/tools/evidence.py`（三处 `redflag_step.run`）
- Modify: `src/tcm_api/modules/agent/service.py:108-125`（`start_run`）
- Test: `tests/test_api_profile_injection.py`（新建）

**Step 1: 写失败测试**

```python
"""患者档案每轮注入状态，红旗能看到年龄。"""

from __future__ import annotations

from tcm_agent.state import initial_state
from tcm_inference.domain.profile import PatientProfile


def test_payload_carries_profile(monkeypatch) -> None:
    from tcm_agent import session as session_mod

    captured = {}

    def fake_graph():
        class G:
            def get_state(self, config):
                class S:
                    values = {"messages": []}
                return S()
        return G()

    s = session_mod.Session("s1", store=None, deps=None, lock=None)  # type: ignore[arg-type]
    monkeypatch.setattr(s, "_graph", fake_graph)

    payload = s._payload("您好", profile=PatientProfile(age=41, conditions=["高血压"]))

    assert payload["profile"].age == 41
    assert payload["messages"][0].content == "您好"
```

**Step 2: 运行确认失败**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_api_profile_injection.py -q
```
Expected: FAIL —— `_payload() got an unexpected keyword argument 'profile'`

**Step 3: 改实现**

`session.py`：

```python
    def _payload(self, content: str, profile=None) -> dict:
        base: dict = {}
        if not (self._graph().get_state(self.config).values or {}):
            base = dict(initial_state(self.session_id, self._store.knowledge_version))
        body = {**base, "messages": [HumanMessage(content=content)]}
        if profile is not None:
            body["profile"] = profile      # 每轮覆盖，档案更新即时生效
        return body
```

`respond` 签名与调用：

```python
    async def respond(self, text: str, *, profile=None) -> AsyncIterator[events.Event]:
        ...
            payload = self._payload(content, profile=profile)
```

三处 `redflag_step.run(...)` 传档案：

```python
        state = redflag_step.run(state, self._deps, state["inference"].profile)
```
（`tools/evidence.py` 里是 `redflag_step.run(current, deps, current.profile)`，`build_add` / `build_remove` / `build_record_mention` 都要改）

`agent/service.py` 的 `start_run`：

```python
    def start_run(self, session_id: str, text: str, doctor: Doctor) -> Run:
        session = self.session(session_id, doctor)
        ...
        record = self._container.db.get_session(session_id)
        profile = self._profile(record["patient_id"] if record else None)
        return self._container.hub.start(session_id, turn, session.respond(content, profile=profile))

    def _profile(self, patient_id: str | None):
        """从患者档案构造安全校验输入；没有绑定患者时返回空档案。"""
        from tcm_inference.domain.profile import PatientProfile

        if not patient_id:
            return PatientProfile()
        row = self._container.db.get_patient(patient_id)
        if not row:
            return PatientProfile()
        conditions = [str(row[k]) for k in ("past_history", "allergy") if row.get(k)]
        return PatientProfile(
            age=row.get("age"),
            sex=str(row.get("gender") or "unknown"),
            conditions=conditions,
        )
```

**Step 4: 运行确认通过**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_api_profile_injection.py -q
```

**Step 5: Commit**

```bash
git add src/tcm_agent/session.py src/tcm_agent/tools/evidence.py src/tcm_api/modules/agent/service.py tests/test_api_profile_injection.py
git commit -m "feat(api): 每轮把患者档案注入状态，红旗与禁忌可见年龄与既往史"
```

---

## Task 20: 改造 `safety_rules.json` 并重导发布包

**Files:**
- Modify: `D:\workspace\src\tcm\tcm_experiments\knowledge\safety_rules.json`（分支 `release/prelim`）
- 产物：`dist/bundle-2026.11.29.4`

**Step 1: 按映射表改数据**

| 规则 | 改法 |
|---|---|
| TB-04 / 05 / 09 / 10 | 不动（已有 `l1_ids`） |
| TB-23 盗汗 | 加 `l1_ids: [<潮热盗汗的原子 id>]`，`trigger_type` 保持 `symptom` |
| TB-08 | `trigger_type` 改 `syndrome`，加 `syndrome_ids: ["S-05"]` |
| TB-15 | `trigger_type` 改 `syndrome`，加 `syndrome_ids: ["S-07", "S-23"]` |
| 其余 17 条 | `trigger_type` 改 `profile`，`normalized` 保持原关键词 |

查原子 id：

```bash
cd /d/workspace/src/tcm/tcm_experiments && python -c "
import json
atoms=json.load(open('knowledge/l1_symptoms.json',encoding='utf-8'))['symptoms']
print([a['id'] for a in atoms if a['name']=='潮热盗汗'])
"
```

**Step 2: 重导发布包**

```bash
cd /d/workspace/src/tcm/tcm_experiments
git branch --show-current   # 必须是 release/prelim
python etl/export_bundle.py --out dist/bundle-2026.11.29.4 --version 2026.11.29.4
python -c "
from pathlib import Path
from etl.export_bundle import validate
m=validate(Path('dist/bundle-2026.11.29.4')); print(m['bundle_version'], m['counts'])
"
```
Expected: 9 个文件，`counts` 与上一版一致（原子/证型数没变）

**Step 3: 后端 bootstrap 重导图**

```bash
cd /d/workspace/src/tcm/tcm_backend/inference
PYTHONPATH=src ./.venv/Scripts/python.exe -c "
from tcm_inference.bundle import load_bundle
b=load_bundle('D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.29.4')
safety=b.path('knowledge/safety_rules.json').read_text(encoding='utf-8')
import json,collections
rules=json.loads(safety)['symptom_taboo']['rules']
print(collections.Counter(r['trigger_type'] for r in rules))
"
```
Expected: `{'profile': 17, 'symptom': 5, 'syndrome': 2}`

**Step 4: 更新后端指向新包并跑全量**

```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```

**Step 5: Commit（两个仓库分别提交）**

```bash
cd /d/workspace/src/tcm/tcm_experiments
git add knowledge/safety_rules.json && git commit -m "data(safety): 24 条禁忌改为原子/证型/档案触发"

cd /d/workspace/src/tcm/tcm_backend/inference
git add -A && git commit -m "chore: 发布包升到 2026.11.29.4"
```

---

## Task 21: 文档同步与联调

**Files:**
- Modify: `docs/api.md`（快照示例、工具表）
- Modify: `docs/architecture.md`（若描述典籍判定）
- Modify: `D:\workspace\src\tcm\tcm_experiments\docs\ISSUE_REGISTER_2026-11-29.md`（A8/A13/A14/A15 标已修）

**Step 1: 扫文档残留**

```bash
grep -rn "verdicts\|relevance\|direction\|L1-X-OTHER\|term_index\|atom_quotes" docs/
```
Expected: 逐条改成新口径（`ancient` 只含已选方、库外表述走 `other_mentions`）

**Step 2: 更新 api.md**

- 快照示例里 `ancient` 改为已选方（`name/source/function/composition_raw/usage`）
- 工具表加 `record_other_mention` / `forget_other_mention` / `recommend_ancient`，`search_ancient` 阶段标 `diagnosed`/`formulated`
- 加一段：「典籍参考由 Agent 用 `recommend_ancient` 选择，未选择时为空数组；不构成治疗建议」

**Step 3: 更新登记册**

四项状态从 `未修` 改为 `已修（<commit>）`，并补一句实现要点。

**Step 4: 全量 + 前端构建 + 联调**

```bash
cd /d/workspace/src/tcm/tcm_backend/inference
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env

cd /d/workspace/src/tcm/tcm_frontend && npm run build
```

启动两个进程后手工走一遍：

1. 新建会话 → 说「胃脘隐痛，喜温喜按，食欲不振」
2. 面板「证据」页签出现三条，无 `L1-X-OTHER` 行
3. 说一句对不上原子的（如「心里发慌」）→ agent 调 `record_other_mention` → 「原文摘录」区出现
4. 辨证 → 出方 → 面板无典籍区
5. 让 agent 查典籍 → 选两首 → 面板「方剂」页签出现「典籍参考」两块，带组成与用法
6. 患者档案填「高血压」→ 再出方，禁忌里出现 TB-13 相关提示

**Step 5: Commit**

```bash
git add -A && git commit -m "docs: 同步工具契约与快照字段变更"
```

---

## 完成判据

- [ ] 全量 pytest 通过（`.env` 已移走）
- [ ] 前端 `npm run build` 成功
- [ ] `grep -rn "verdicts\|L1-X-OTHER\|term_index\|atom_quotes\|fusion" src/ docs/` 无残留（除历史说明）
- [ ] 发布包 9 文件，`safety_rules.json` 的 `trigger_type` 分布为 `profile:17 / symptom:5 / syndrome:2`
- [ ] 六个工具的行为符合 spec §9 的 28 条断言
