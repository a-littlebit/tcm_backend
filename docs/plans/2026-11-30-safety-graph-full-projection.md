# 禁忌与辨证知识全量图化 实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 把禁忌、红线、原子分组、药材属性全部投影成图的节点/边，`TCM_Meta` 只留 `bundle_version`，判定改为「图取集合 + Python 判定」。

**Architecture:** 数据层仍是 `knowledge/*.json`（人读、可 diff），导入时投影成图；仓储协议只出「数据形状」的方法，`Neo4jRepository` 用 Cypher 实现、`InMemoryRepository` 用内存索引实现，两者行为由一致性测试锁住；`safety.py` 的判定语义（分级、文案、降级）一行不改。

**Tech Stack:** Python 3.12 / Neo4j 4.2.1 / pytest / langgraph（不涉及）

**设计依据：** `docs/superpowers/specs/2026-11-30-safety-graph-full-projection-design.md`

---

## 环境与命令约定

```bash
cd D:/workspace/src/tcm/tcm_backend/inference
# 单测（不需要 Neo4j）
./.venv/Scripts/python.exe -m pytest tests/<file> -q
# 全量（先移走 .env，否则 test_missing_jwt_secret 会失败）
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
# 需要 Neo4j 的命令（密码在环境变量 NEO4J_PASSWORD，不是 .env 里那个）
$env:TCM_NEO4J_PASSWORD = [Environment]::GetEnvironmentVariable('NEO4J_PASSWORD')
$env:TCM_BUNDLE_DIR = 'D:/workspace/src/tcm/tcm_experiments/dist/bundle-<版本>'
$env:PYTHONPATH = 'src;.'
./.venv/Scripts/python.exe -m tcm_inference.cli bootstrap
```

---

### Task 1: 补 `五灵脂` 到药材表并重导发布包

**Files:**
- Modify: `D:/workspace/src/tcm/tcm_experiments/etl/build_herbs.py`（`SUPPLEMENT` 字典，约 69 行起）
- 产出: `tcm_experiments/knowledge/herb_properties.json`、`dist/bundle-2026.11.30.1/`

**Step 1: 先确认现状（应为 False）**

```bash
cd D:/workspace/src/tcm/tcm_experiments
python -c "import json;d=json.load(open('knowledge/herb_properties.json',encoding='utf-8'));print(any(h['name']=='五灵脂' for h in d['herbs']))"
```
Expected: `False`

**Step 2: 在 `SUPPLEMENT` 里补一条**

```python
    "五灵脂": {
        "flavors": ["甘", "苦"], "nature": "温", "meridians": ["肝"],
        "herb_class": "活血化瘀药",
        "function": "活血止痛，化瘀止血。",
        "needs_review": True,
        "source": "人工补录（SymMap 未收录）",
    },
```

**Step 3: 重新生成药材表**

```bash
uv run --with openpyxl python etl/build_herbs.py
python -c "import json;d=json.load(open('knowledge/herb_properties.json',encoding='utf-8'));print(len(d['herbs']), any(h['name']=='五灵脂' for h in d['herbs']))"
```
Expected: `708 True`

**Step 4: 导出新包**

```bash
python etl/export_bundle.py --out dist/bundle-2026.11.30.1 --version 2026.11.30.1
```

**Step 5: 提交**

```bash
git add knowledge/herb_properties.json etl/build_herbs.py
git commit -m "data(herbs): 补录五灵脂，十九畏 SW-09 才能在图上建边"
```

---

### Task 2: snapshot 产出禁忌规则、红线、原子组

**Files:**
- Modify: `etl/snapshot.py`（在 `# ---- 禁忌关系 ----` 段之后追加）
- Test: `tests/test_snapshot_safety.py`（新建）

**Step 1: 写失败测试**

```python
"""snapshot 必须把 safety 的规则、红线、原子组投影成节点与边。"""
from pathlib import Path

import pytest

from etl.snapshot import build
from tcm_inference.bundle import load_bundle


@pytest.fixture(scope="module")
def snap():
    import os
    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        pytest.skip("需要发布包（TCM_BUNDLE_DIR）")
    return build(load_bundle(Path(root)))


def test_taboo_rules_are_projected(snap):
    rows = snap["nodes"]["taboo_rule"]
    assert len(rows) == 24
    by_id = {r["rule_id"]: r for r in rows}
    assert by_id["TB-11"]["superseded_by"] == "pregnancy"
    assert by_id["TB-04"]["trigger_type"] == "symptom"
    assert by_id["TB-01"]["normalized"] == ["外感", "风寒", "发热"]


def test_forbidden_herbs_become_edges(snap):
    assert len(snap["edges"]["forbids"]) == 148   # 27 条指向库外名


def test_triggers_become_edges(snap):
    rows = snap["edges"]["triggered_atom"]
    assert len(rows) == 5
    assert all(r["atom_id"].startswith("L1-S") for r in rows)
    assert len(snap["edges"]["triggered_syndrome"]) == 3


def test_red_flags_and_groups_are_projected(snap):
    assert len(snap["nodes"]["red_flag"]) == 12
    assert len(snap["nodes"]["atom_group"]) >= 2
    assert snap["edges"]["groups"], "原子组必须有连边"
```

**Step 2: 跑测试确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_snapshot_safety.py -q`
Expected: FAIL（`KeyError: 'taboo_rule'`）

**Step 3: 实现投影**

在 `etl/snapshot.py` 的 `# ---- 禁忌关系 ----` 段之后追加：

```python
    # ---- 禁忌规则 / 红线 / 原子组 ----
    taboo_rows: list[dict] = []
    forbids_rows: list[dict] = []
    triggered_atom_rows: list[dict] = []
    triggered_syndrome_rows: list[dict] = []
    for rule in safety["symptom_taboo"]["rules"]:
        taboo_rows.append({
            "rule_id": rule["id"],
            "trigger_type": rule["trigger_type"],
            "normalized": rule.get("normalized") or [],
            "rationale": rule.get("rationale", ""),
            # 妊娠由 pregnancy 的独立清单取代，写在数据里而不是代码常量
            "superseded_by": "pregnancy" if rule["id"] == "TB-11" else None,
        })
        for herb in rule.get("herbs") or []:
            forbids_rows.append({"rule_id": rule["id"], "herb": herb})
        for atom_id in rule.get("l1_ids") or []:
            triggered_atom_rows.append({"rule_id": rule["id"], "atom_id": atom_id})
        for sid in rule.get("syndrome_ids") or []:
            triggered_syndrome_rows.append({"rule_id": rule["id"], "syndrome_id": sid})

    red_flag_rows = [
        {"rule_id": rf["id"], "text": rf["text"], "action": rf["action"],
         "keywords": rf.get("keywords") or [], "interrupt": bool(rf.get("interrupt", True)),
         "src": rf.get("src", "")}
        for rf in syn.get("red_flags") or []
    ]

    group_rows = []
    groups_rows = []
    for group_id, g in (syn.get("groups") or {}).items():
        group_rows.append({"group_id": group_id, "note": g.get("note", "")})
        for atom_id in g.get("atoms") or []:
            if atom_id in known_atoms:
                groups_rows.append({"group_id": group_id, "atom_id": atom_id})
```

在 `nodes = {...}` 中追加：

```python
        "taboo_rule": _rows(taboo_rows, lambda r: r["rule_id"]),
        "red_flag": _rows(red_flag_rows, lambda r: r["rule_id"]),
        "atom_group": _rows(group_rows, lambda r: r["group_id"]),
```

在 `edges = {...}` 中追加：

```python
        "forbids": _rows(forbids_rows, lambda r: (r["rule_id"], r["herb"])),
        "triggered_atom": _rows(triggered_atom_rows, lambda r: (r["rule_id"], r["atom_id"])),
        "triggered_syndrome": _rows(
            triggered_syndrome_rows, lambda r: (r["rule_id"], r["syndrome_id"])),
        "groups": _rows(groups_rows, lambda r: (r["group_id"], r["atom_id"])),
```

**Step 4: 跑测试确认通过**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_snapshot_safety.py -q`
Expected: PASS（4 passed）

**Step 5: 提交**

```bash
git add etl/snapshot.py tests/test_snapshot_safety.py
git commit -m "feat(snapshot): 禁忌规则/红线/原子组投影为节点与边"
```

---

### Task 3: snapshot 补药材属性、证型来源、指方类型

**Files:**
- Modify: `etl/snapshot.py`（`herb_rows` 循环、`syndrome_rows` 循环、`guide_rows` 循环）
- Test: `tests/test_snapshot_safety.py`（追加）

**Step 1: 追加失败测试**

```python
def test_herb_pregnancy_and_processing(snap):
    by_name = {r["name"]: r for r in snap["nodes"]["herb"]}
    assert by_name["附子"]["pregnancy"] == "caution"        # 妊娠慎用清单里有它
    assert by_name["大黄"]["pregnancy"] == "forbidden" or by_name["大黄"]["pregnancy"] == "caution"
    assert sum(1 for r in snap["nodes"]["herb"] if r.get("pregnancy") == "forbidden") == 40
    assert sum(1 for r in snap["nodes"]["herb"] if r.get("pregnancy") == "caution") == 35
    assert by_name["附子"]["processing"] == "须先煎。"      # 取自 special_processing，以数据为准


def test_syndrome_carries_sources(snap):
    row = snap["nodes"]["syndrome"][0]
    assert "sources" in row


def test_guide_formula_carries_type(snap):
    assert all("type" in r for r in snap["nodes"]["guide_formula"])
```

**Step 2: 跑测试确认失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_snapshot_safety.py -q -k "pregnancy or sources or type"`
Expected: FAIL（`KeyError: 'pregnancy'`）

**Step 3: 实现**

`herb_rows` 循环内加：

```python
    preg_forbidden = {resolution.get(h, h) for h in safety["pregnancy"]["forbidden"]["herbs"]}
    preg_caution = {resolution.get(h, h) for h in safety["pregnancy"]["caution"]["herbs"]}
    processing = safety.get("toxicity_policy", {}).get("special_processing") or {}
    ...
        row["pregnancy"] = ("forbidden" if h["name"] in preg_forbidden
                            else "caution" if h["name"] in preg_caution else None)
        row["processing"] = processing.get(h["name"])
```

`syndrome_rows` 的 dict 里加：

```python
            "sources": json.dumps(s.get("sources") or [], ensure_ascii=False),
```

`guide_rows` 的 dict 里加：

```python
            "type": f.get("type", ""),
            "modifications": json.dumps(f.get("modifications") or [], ensure_ascii=False),
            "safety_note": f.get("safety_note", ""),
            "src": f.get("src", ""),
```

**Step 4: 跑测试确认通过**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_snapshot_safety.py -q`
Expected: PASS（7 passed）

**Step 5: 提交**

```bash
git add etl/snapshot.py tests/test_snapshot_safety.py
git commit -m "feat(snapshot): 药材妊娠/炮制、证型来源、指方类型进节点"
```

---

### Task 4: import_graph 写入新节点与边，并统计未解析

**Files:**
- Modify: `etl/import_graph.py`（`NODE_TABLES`、`EDGE_QUERIES`、`import_bundle` 末尾）

**Step 1: 加 NODE_TABLES 条目**

```python
    "taboo_rule": ("TCM_TabooRule", "rule_id"),
    "red_flag": ("TCM_RedFlag", "rule_id"),
    "atom_group": ("TCM_AtomGroup", "group_id"),
```

**Step 2: 加 EDGE_QUERIES 条目**

```python
    "forbids": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        MATCH (h:TCM_Herb) WHERE h.name = row.herb OR row.herb IN coalesce(h.aliases, [])
        MERGE (r)-[:TCM_FORBIDS]->(h)
    """,
    "triggered_atom": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        MATCH (a:TCM_Atom {atom_id: row.atom_id})
        MERGE (r)-[:TCM_TRIGGERED_BY]->(a)
    """,
    "triggered_syndrome": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MERGE (r)-[:TCM_TRIGGERED_BY]->(s)
    """,
    "groups": """
        UNWIND $rows AS row
        MATCH (g:TCM_AtomGroup {group_id: row.group_id})
        MATCH (a:TCM_Atom {atom_id: row.atom_id})
        MERGE (g)-[:TCM_GROUPS]->(a)
    """,
```

**Step 3: 统计未解析的禁药名**

`import_bundle` 里建边前算一次，写进返回值：

```python
        from collections import Counter
        unresolved_forbidden = len({r["herb"] for r in snap["edges"]["forbids"]}) - db.scalar(
            "MATCH (r:TCM_TabooRule)-[:TCM_FORBIDS]->(h:TCM_Herb) "
            "RETURN count(DISTINCT h.name) AS c")
```

（放在边写完之后；数值 = 规则里出现的名字数减去真正连上的名字数，当前应为 27。）

**Step 4: 跑真图导入验证**

```powershell
$env:TCM_NEO4J_PASSWORD = [Environment]::GetEnvironmentVariable('NEO4J_PASSWORD')
$env:TCM_BUNDLE_DIR = 'D:/workspace/src/tcm/tcm_experiments/dist/bundle-2026.11.30.1'
$env:PYTHONPATH = 'src;.'
./.venv/Scripts/python.exe etl/reset_graph.py
./.venv/Scripts/python.exe -m tcm_inference.cli bootstrap
```
Expected: `bootstrap ok ... verify=ok`；随后用一条 Cypher 核对
`MATCH ()-[r:TCM_FORBIDS]->() RETURN count(r)` = 148。

**Step 5: 提交**

```bash
git add etl/import_graph.py
git commit -m "feat(etl): 写入禁忌规则/红线/原子组节点与边，并统计未解析禁药"
```

---

### Task 5: 仓储协议换血（先加新方法，保留旧方法）

**Files:**
- Modify: `src/tcm_inference/graph/repository.py`
- Modify: `src/tcm_inference/graph/neo4j_repo.py`、`src/tcm_inference/graph/memory.py`（只加空实现占位）
- Test: `tests/test_repository_protocol.py`（新建）

**Step 1: 写失败测试**

```python
"""协议面：新方法必须存在，旧方法最终要被移除。"""
from tcm_inference.graph.repository import KnowledgeRepository

NEW = {"atom_groups", "red_flags", "herb_records", "incompatible_pairs", "taboo_rules"}


def test_protocol_declares_new_methods():
    for name in NEW:
        assert hasattr(KnowledgeRepository, name), name


def test_protocol_no_longer_declares_legacy_methods():
    for name in ("meta", "l1", "herbs", "safety", "modifier_atoms"):
        assert not hasattr(KnowledgeRepository, name), name
```

**Step 2: 跑测试，确认两头都失败**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_repository_protocol.py -q`
Expected: 两个用例都 FAIL

**Step 3: 改协议（一次性删旧加新）**

```python
class KnowledgeRepository(Protocol):
    def bundle_version(self) -> str: ...
    def syndromes(self) -> list[dict]: ...
    def syndrome(self, syndrome_id: str) -> dict: ...
    def atoms(self) -> dict[str, dict]: ...
    def atom(self, atom_id: str) -> dict: ...
    def atom_groups(self) -> dict[str, list[str]]: ...
    def red_flags(self) -> list[dict]: ...
    def formulas_for(self, syndrome_id: str) -> list[dict]: ...
    def herb_records(self, names: list[str]) -> dict[str, dict]: ...
    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]: ...
    def taboo_rules(self, herb_names: list[str]) -> list[dict]: ...
    def resolve_herb(self, name: str) -> str | None: ...
```

**Step 4: 跑测试确认通过（此时实现还没跟上，全量会红，这是预期的）**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_repository_protocol.py -q`
Expected: PASS

**Step 5: 提交**

```bash
git add src/tcm_inference/graph/repository.py tests/test_repository_protocol.py
git commit -m "refactor(repo): 协议收敛为数据形状接口，弃用 meta/l1/herbs/safety"
```

---

### Task 6: Neo4jRepository 实现新方法

**Files:**
- Modify: `src/tcm_inference/graph/neo4j_repo.py`
- Test: `tests/test_neo4j_safety.py`（新建，需要 Neo4j，缺失时 skip）

**Step 1: 写失败测试**

```python
import os
import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("TCM_NEO4J_PASSWORD"), reason="需要 Neo4j"
)


@pytest.fixture(scope="module")
def repo():
    from tcm_inference.config import Settings
    from tcm_inference.graph.neo4j_repo import Neo4jRepository
    r = Neo4jRepository(Settings())
    yield r
    r.close()


def test_herb_records_resolves_alias(repo):
    recs = repo.herb_records(["丹皮", "麻黄", "不存在的药"])
    assert recs["丹皮"]["name"] == "牡丹皮"
    assert recs["麻黄"]["is_toxic"] in (True, False)
    assert "不存在的药" not in recs


def test_herb_records_carry_pregnancy_and_processing(repo):
    recs = repo.herb_records(["附子"])
    assert recs["附子"]["pregnancy"] == "caution"
    assert recs["附子"]["processing"]


def test_incompatible_pairs_only_within_formula(repo):
    pairs = repo.incompatible_pairs(["甘草", "甘遂", "当归"])
    assert [(p["a"], p["b"]) for p in pairs] == [("甘草", "甘遂")]
    assert pairs[0]["kind"] == "十八反"
    assert repo.incompatible_pairs(["甘草", "当归"]) == []


def test_taboo_rules_filtered_by_formula(repo):
    rules = repo.taboo_rules(["黄连"])
    ids = {r["rule_id"] for r in rules}
    assert "TB-10" in ids
    tb10 = next(r for r in rules if r["rule_id"] == "TB-10")
    assert tb10["trigger_type"] == "symptom"
    assert {"kind": "atom", "id": "L1-S012"} in tb10["triggers"]
    assert "黄连" in tb10["forbidden"]


def test_red_flags_and_groups(repo):
    assert len(repo.red_flags()) == 12
    groups = repo.atom_groups()
    assert "G_胃脘痞胀" in groups
    assert set(groups["G_胃脘痞胀"]) == {"L1-S001", "L1-S002"}
```

**Step 2: 跑测试确认失败（AttributeError）**

Run: `$env:TCM_NEO4J_PASSWORD=... ; ./.venv/Scripts/python.exe -m pytest tests/test_neo4j_safety.py -q`

**Step 3: 实现**

```python
HERB_RECORDS_QUERY = """
    UNWIND $names AS n
    MATCH (h:TCM_Herb)
    WHERE h.stub IS NULL AND (h.name = n OR n IN coalesce(h.aliases, []))
    RETURN n AS raw, h.name AS name, h.is_toxic AS is_toxic,
           h.toxicity_level AS toxicity_level, h.toxicity_labels AS toxicity_labels,
           h.pregnancy AS pregnancy, h.processing AS processing
"""

INCOMPATIBLE_QUERY = """
    UNWIND $names AS a_name
    MATCH (a:TCM_Herb {name: a_name})-[r:TCM_INCOMPATIBLE_WITH|TCM_ANTAGONIZES]->(b:TCM_Herb)
    WHERE b.name IN $names
    RETURN a.name AS a, b.name AS b, r.rule_id AS rule_id,
           coalesce(r.note, '') AS note, type(r) AS rel
"""

TABOO_RULES_QUERY = """
    UNWIND $names AS n
    MATCH (r:TCM_TabooRule)-[:TCM_FORBIDS]->(h:TCM_Herb {name: n})
    WITH DISTINCT r
    OPTIONAL MATCH (r)-[:TCM_TRIGGERED_BY]->(t)
    WITH r, collect(coalesce(t.atom_id, t.syndrome_id)) AS triggers
    MATCH (r)-[:TCM_FORBIDS]->(f:TCM_Herb)
    RETURN r.rule_id AS rule_id, r.trigger_type AS trigger_type,
           r.normalized AS normalized, r.rationale AS rationale,
           r.superseded_by AS superseded_by, triggers,
           collect(DISTINCT f.name) AS forbidden
"""

RED_FLAG_QUERY = """
    MATCH (r:TCM_RedFlag)
    RETURN r.rule_id AS rule_id, r.text AS text, r.action AS action,
           r.keywords AS keywords, r.interrupt AS interrupt, r.src AS src
"""

ATOM_GROUPS_QUERY = """
    MATCH (g:TCM_AtomGroup)-[:TCM_GROUPS]->(a:TCM_Atom)
    RETURN g.group_id AS group_id, a.atom_id AS atom_id
"""

FORMULAS_FOR_QUERY = """
    MATCH (s:TCM_Syndrome {syndrome_id: $sid})-[:TCM_RECOMMENDS]->(g:TCM_GuideFormula)
    WHERE coalesce(g.type, '') = '汤剂' AND coalesce(g.enabled, true)
    RETURN g {.*} AS row
"""
```

方法实现：`herb_records` 返回 `{raw: {...}}`，`incompatible_pairs` 把 `rel` 映射成
`kind`（`TCM_INCOMPATIBLE_WITH` → `十八反`，`TCM_ANTAGONIZES` → `十九畏`），
`taboo_rules` 把 `triggers` 拆成 `[{"kind": "atom"|"syndrome", "id": ...}]`
（判断依据：id 以 `L1-` 开头即 atom）。

**Step 4: 跑测试确认通过**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_neo4j_safety.py -q`
Expected: PASS（5 passed）

**Step 5: 提交**

```bash
git add src/tcm_inference/graph/neo4j_repo.py tests/test_neo4j_safety.py
git commit -m "feat(repo): Neo4j 实现批量药材、配伍禁忌、禁忌规则、红线、原子组查询"
```

---

### Task 7: InMemoryRepository 实现新方法

**Files:**
- Modify: `src/tcm_inference/graph/memory.py`
- Test: `tests/test_memory_repo_safety.py`（新建）

**Step 1: 写失败测试**（不依赖 Neo4j，读发布包）

```python
import os
from pathlib import Path

import pytest

from tcm_inference.graph.memory import InMemoryRepository


@pytest.fixture(scope="module")
def repo():
    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        pytest.skip("需要发布包（TCM_BUNDLE_DIR）")
    return InMemoryRepository(Path(root))


def test_herb_records_alias(repo):
    assert repo.herb_records(["丹皮"])["丹皮"]["name"] == "牡丹皮"


def test_incompatible_pairs(repo):
    pairs = repo.incompatible_pairs(["甘草", "甘遂"])
    assert pairs and pairs[0]["kind"] == "十八反"
    assert repo.incompatible_pairs(["甘草", "当归"]) == []


def test_taboo_rules(repo):
    tb10 = next(r for r in repo.taboo_rules(["黄连"]) if r["rule_id"] == "TB-10")
    assert tb10["triggers"] == [{"kind": "atom", "id": "L1-S012"}]


def test_red_flags_and_groups(repo):
    assert len(repo.red_flags()) == 12
    assert "G_胃脘痞胀" in repo.atom_groups()


def test_pregnancy_and_processing(repo):
    rec = repo.herb_records(["附子"])["附子"]
    assert rec["pregnancy"] == "caution"
    assert rec["processing"]
```

**Step 2: 跑测试确认失败**

Run: `$env:TCM_BUNDLE_DIR=... ; ./.venv/Scripts/python.exe -m pytest tests/test_memory_repo_safety.py -q`
Expected: FAIL（AttributeError）

**Step 3: 实现**（内存索引 + 复用 `strip_process` 的等价逻辑）

`herb_records` 用已有的 `_herb_index`（名称/别名）做解析，再从记录里取
`pregnancy`/`processing`——这两个字段要合并进 `_herb_index` 的记录（在 `__init__`
里用 `safety` 文档算一次）。`taboo_rules` 遍历规则，`forbidden ∩ names` 非空才返回。

**Step 4: 跑绿 + 提交**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_memory_repo_safety.py -q
git add src/tcm_inference/graph/memory.py tests/test_memory_repo_safety.py
git commit -m "feat(repo): 内存仓储实现同一套安全数据接口"
```

---

### Task 8: safety.py 切到新接口

**Files:**
- Modify: `src/tcm_inference/safety.py`
- Test: `tests/test_safety.py`、`tests/test_safety_trigger.py`（改 FakeRepo）

**Step 1: 先改测试的 FakeRepo（让它实现三个新方法）**

```python
class FakeRepo:
    def __init__(self, *, herbs, safety, red_flags=None, atoms=None, syndromes=None):
        ...
        self._pregnancy = safety.get("pregnancy") or {}
        self._processing = (safety.get("toxicity_policy") or {}).get("special_processing") or {}

    def herb_records(self, names):
        out = {}
        for raw in names:
            rec = self._records.get(raw) or self._records.get(self.resolve_herb(raw) or "")
            if rec is None:
                continue
            out[raw] = {
                "name": rec["name"],
                "is_toxic": bool(rec.get("is_toxic")),
                "toxicity_level": int(rec.get("toxicity_level", 0)),
                "toxicity_labels": rec.get("toxicity_labels") or [],
                "pregnancy": self._pregnancy_of(rec["name"]),
                "processing": self._processing.get(rec["name"]),
            }
        return out

    def incompatible_pairs(self, names):
        target = set(names)
        out = []
        for section, kind in (("incompatibility_18", "十八反"), ("antagonism_19", "十九畏")):
            for pair in (self._safety.get(section) or {}).get("pairs") or []:
                a = {self._canon(x) for x in pair["a"]} & target
                b = {self._canon(x) for x in pair["b"]} & target
                if a and b:
                    out.append({"a": sorted(a)[0], "b": sorted(b)[0],
                                "rule_id": pair["id"], "note": pair.get("note", ""),
                                "kind": kind})
        return out

    def taboo_rules(self, herb_names):
        ...
```

**Step 2: 跑现有 safety 测试，确认红**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_safety.py tests/test_safety_trigger.py -q`
Expected: FAIL（`AttributeError: 'FakeRepo' object has no attribute 'herb_records'` 之类）

**Step 3: 重写 `safety.py` 的取数段**

```python
def check_formula(formula, repo, *, profile=None, active_atoms=None, syndrome_id=""):
    comp = _composition_canon(repo, formula)          # 只做字面兜底，不再逐味查库
    names = list(dict.fromkeys(comp.values()))
    recs = repo.herb_records(_composition(formula))

    findings: list[tuple[str, str]] = []
    for pair in repo.incompatible_pairs(names):
        findings.append(("block", f"{pair['rule_id']} {pair['kind']}："
                                  f"{pair['a']}+{pair['b']}。{pair['note']}"))
    findings += _check_pregnancy(recs)
    findings += _check_toxicity(recs)
    findings += _check_taboo_rules(repo.taboo_rules(names), names, profile,
                                   active_atoms or set(), syndrome_id)
    return _report(findings)
```

判定语义逐条保留：`superseded_by` 非空跳过、未知 `trigger_type` 记 warn、
库外名字保留字面、分级不变。

**Step 4: 跑绿**

Run: `./.venv/Scripts/python.exe -m pytest tests/test_safety.py tests/test_safety_trigger.py tests/test_steps_flow.py -q`
Expected: PASS

**Step 5: 提交**

```bash
git add src/tcm_inference/safety.py tests/test_safety.py tests/test_safety_trigger.py
git commit -m "refactor(safety): 禁忌改为图取集合 + Python 判定，语义不变"
```

---

### Task 9: diagnose / formulas_for / 红线 切到节点

**Files:**
- Modify: `src/tcm_inference/steps/diagnose.py`（`groups`）
- Modify: `src/tcm_inference/safety.py`（`check_red_flags` 用 `repo.red_flags()`）
- Modify: `src/tcm_inference/graph/neo4j_repo.py`、`memory.py`（`formulas_for` 已在 Task 6/7 覆盖）

**Step 1: 失败测试**

```python
def test_diagnose_uses_repo_groups(monkeypatch):
    # FakeRepo.atom_groups() 返回空 dict 时，引用 group 的判据项视为不可判
    ...
```

（用现有 `tests/conftest.py` 的 FakeRepo，加 `atom_groups()` 返回 `{}`，
断言 `_ref_atoms` 对缺失 group 抛 `KeyError` 的路径有测试覆盖。）

**Step 2-4: 实现与验证**

`diagnose.py:172` 改 `groups = repo.atom_groups()`；
`safety.py:330` 改 `for rf in repo.red_flags():`。
Run: 全量测试。

**Step 5: 提交**

```bash
git add -A && git commit -m "refactor(diagnose): 原子分组与红线改读节点"
```

---

### Task 10: 删除 Meta 投影

**Files:**
- Modify: `etl/snapshot.py`（`meta_rows` 只留空）
- Modify: `src/tcm_inference/graph/memory.py`（`META_FILES` 收敛）
- Modify: `src/tcm_inference/graph/neo4j_repo.py`（`META_KEYS` 收敛为 `bundle_version`）

**Step 1: 失败测试**

```python
def test_graph_has_only_version_meta():
    # 连图：MATCH (m:TCM_Meta) RETURN collect(m.key) == ['bundle_version']
```

**Step 2-4: 实现**

`snapshot.meta_rows = []`；`META_KEYS = ("bundle_version",)`；
`memory.py` 的 `META_FILES` 删到只剩 `bundle_version`（版本从 manifest 读）。
`atoms()` 改为查节点重建（Neo4j：`MATCH (a:TCM_Atom) RETURN a {.*}`；
内存：直接读包内 l1，因为它是离线装载器）。

**Step 5: 提交**

```bash
git commit -am "refactor(etl): Meta 只保留版本号，知识全部改由图提供"
```

---

### Task 11: 双实现一致性测试

**Files:**
- Test: `tests/test_repo_parity.py`（新建，需要 Neo4j 与发布包）
- 数据: `tests/fixtures/parity_cases.json`（6~10 个方剂 + 档案组合）

**Step 1: 写测试**

```python
"""同一输入下，内存仓与图仓必须给出逐字段相同的 SafetyReport。"""
import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not (os.getenv("TCM_NEO4J_PASSWORD") and os.getenv("TCM_BUNDLE_DIR")),
    reason="需要 Neo4j 与发布包",
)

CASES = json.loads((Path(__file__).parent / "fixtures" / "parity_cases.json")
                   .read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_safety_report_matches(case):
    from tcm_inference.domain.profile import PatientProfile
    from tcm_inference.graph.memory import InMemoryRepository
    from tcm_inference.graph.neo4j_repo import Neo4jRepository
    from tcm_inference.safety import check_formula
    from tcm_inference.config import Settings

    bundle_root = Path(os.environ["TCM_BUNDLE_DIR"])
    mem = InMemoryRepository(bundle_root)
    neo = Neo4jRepository(Settings())
    try:
        kwargs = dict(
            profile=PatientProfile(**case.get("profile", {})),
            active_atoms=set(case.get("active_atoms") or []),
            syndrome_id=case.get("syndrome_id") or "",
        )
        a = check_formula({"name": case["name"],
                           "composition": case["composition"]}, mem, **kwargs)
        b = check_formula({"name": case["name"],
                           "composition": case["composition"]}, neo, **kwargs)
        assert a.action == b.action
        assert sorted(a.blocks) == sorted(b.blocks)
        assert sorted(a.reasons) == sorted(b.reasons)
    finally:
        neo.close()
```

`tests/fixtures/parity_cases.json` 至少覆盖：空白方、十八反方、十九畏方、
妊娠慎用方、大毒方、症状禁忌方、证型禁忌方、profile 禁忌方。

**Step 2: 跑测试，红的地方就是投影漏字段**

**Step 3: 修到全绿**（漏 `type`、漏 `sources`、JSON 没 `loads` 都会在这里暴露）

**Step 4: 提交**

```bash
git add tests/test_repo_parity.py tests/fixtures/parity_cases.json
git commit -m "test(repo): 内存仓与图仓的 safety 结果一致性锁"
```

---

### Task 12: 重导、对账增强、冒烟、文档

**Files:**
- Modify: `etl/verify.py`（增加 `taboo_rules` / `red_flags` / `incompatible` / `antagonizes` 计数与 `unresolved_forbidden` 打印）
- Modify: `docs/architecture.md`、`docs/api.md`（若涉及）
- Modify: `tcm_experiments/docs/ISSUE_REGISTER_2026-11-29.md`（新增 A18 条目）

**Step 1: verify 增强 + 测试（用假 db 断言新计数被读取）**
**Step 2: 清库重导**
```powershell
./.venv/Scripts/python.exe etl/reset_graph.py
./.venv/Scripts/python.exe -m tcm_inference.cli bootstrap
```
Expected：`verify=ok`，`unresolved_forbidden=27`
**Step 3: 冒烟**（与改造前同输入对比）
```powershell
./.venv/Scripts/python.exe -m tcm_inference.cli diagnose --tongue-json <样例>
```
或走进程内 `submit_clicked` → `run_diagnose` → `run_formulas`，断言仍是
`脾胃虚寒（弱）证` + `附子理中汤`。
**Step 4: 全量测试**
```bash
mv .env .env.bak && ./.venv/Scripts/python.exe -m pytest -q ; mv .env.bak .env
```
**Step 5: 提交**

```bash
git add -A && git commit -m "chore: 重导图并对账，登记册补 A18"
```

---

## 完成标准

1. `MATCH (m:TCM_Meta) RETURN m.key` 只有 `bundle_version`。
2. `tests/test_repo_parity.py` 全部通过（内存仓与图仓结果一致）。
3. 全量测试绿（预计 380+ passed）。
4. 冒烟与改造前结论一致：`脾胃虚寒（弱）证` → `附子理中汤`。
5. `verify` 输出含 `unresolved_forbidden=27`，且图内 `TCM_FORBIDS` = 148。
