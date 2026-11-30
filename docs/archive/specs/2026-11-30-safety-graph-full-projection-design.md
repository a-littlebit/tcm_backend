# 禁忌与辨证知识全量图化（Meta 只留版本号）

日期：2026-11-30
状态：待实施
前置：`2026-11-29-agent-tool-contract-refactor-design.md`（A8/A13/A14/A15 已完成）

## 1. 背景：为什么要动

三个实测出来的问题，都不是「洁癖」，是可验证的坏味道：

**① 图里躺着一份没人读的数据，而判定读的是另一份。**
`TCM_INCOMPATIBLE_WITH`(88) / `TCM_ANTAGONIZES`(7) 只有 `etl/import_graph.py` 写入，
全仓无任何查询；`safety._check_pairs()` 读的是 `safety` Meta 里的 `incompatibility_18.pairs`。
同一份十八反有两份真相，改一处另一处不动。

**② 边在静默丢失。**
按包内数据核算：十八反应建 118 条、实建 104；十九畏应建 35 条、实建 24。
原因是建边语句 `MATCH (h:TCM_Herb) WHERE h.name = ...`，而 `大戟`、`藜芦`、`五灵脂`、
`砒霜` 等 11 个名字不在 706 味药材表里，匹配不到就静默不建。
今天没出事，只因为没人读边；一旦判定改读边，这些禁忌会**直接失效**。

**③ 396KB 的 Meta 里 367KB 是节点数据的副本。**
`herbs` 272KB（707 条记录，与节点 15 个字段完全重合）、`syndromes` 57KB、`l1` 38KB。
另外 `expansions` / `function_map` / `treatment_lexemes` 三个词表已无调用方（已在本轮前置提交中删除）。

## 2. 目标与非目标

**目标**

1. `TCM_Meta` 只剩一个 `bundle_version` 节点。
2. 禁忌（十八反/十九畏/妊娠/毒性/症状·证型·档案禁忌）与红线全部由图的节点、边、属性表达。
3. 辨证所需的 `l1` / `syndromes` 由节点重建，结构对下游保持逐字段兼容。
4. 仓储协议收敛到一组「数据形状」的方法，Neo4j 与内存两个实现行为一致。

**非目标**

- 不改判定语义：分级（`block` / `downgrade` / `warn`）、文案格式、未知类型的降级行为一律保持。
- 不改发布包格式：`knowledge/*.json` 仍是**导出源**，图是它的投影。人读、diff、评审仍然看 JSON。
- 不做 `artifacts` 化迁移（词表、语料已经在 artifacts 侧的部分不动）。
- 不改前端契约：`SessionView` 字段不变。

## 3. 数据模型

### 3.1 禁忌规则

```cypher
(:TCM_TabooRule {
   rule_id,            // TB-01 … TB-24
   trigger_type,       // profile | symptom | syndrome
   normalized: [],     // profile 型凭它在档案文本里匹配
   rationale,
   superseded_by       // "pregnancy" | null；取代代码里的硬编码 {"TB-11"}
})
  -[:TCM_FORBIDS]->      (:TCM_Herb)                    // 175 条里可建 148 条，27 条指向库外名
  -[:TCM_TRIGGERED_BY]-> (:TCM_Atom | :TCM_Syndrome)    // 5 原子 + 3 证型
```

### 3.2 红线

```cypher
(:TCM_RedFlag {rule_id, text, action, keywords: [], interrupt, src})
```
12 条，无连边（全局规则），`safety.check_red_flags` 改为 `red_flags()` 取。

### 3.3 原子分组

```cypher
(:TCM_AtomGroup {group_id, note})-[:TCM_GROUPS]->(:TCM_Atom)
```
`diagnose._ref_atoms` 用它把 `{"group": "G_胃脘痞胀"}` 展开成原子列表。

### 3.4 药材属性

```cypher
(:TCM_Herb {
   pregnancy: "forbidden" | "caution" | null,   // 40 + 35 条
   processing: "须先煎" | null,                  // toxicity_policy.special_processing 4 条
   ...既有毒性与性味字段不变
})
```

**不建 stub 节点。** 讨论过给库外名字造 `stub: true` 的空节点，否决：方剂来源是 23 个证型的
指南方，全量 117 味里只有 3 味库外（`五灵脂`、`北柴胡`、`枳实总黄酮提取物`），其中只有
`五灵脂` 被规则引用（十九畏 SW-09）。造节点会让 `resolve_herb` 与方剂组成归一化产生歧义，
收益远小于风险。改为**在数据层补齐**（见 §4.3），并把「规则引用了却落不到节点」的名字
计入导入统计，把静默丢变成可见数字。

### 3.5 证型与指方

- `TCM_Syndrome` 补 `sources` 属性（EMR 引用出处用，缺了会让病历里的出处静默消失）。
- `TCM_GuideFormula` 补 `type` 属性——`formulas_for()` 靠 `type == "汤剂"` 过滤，
  节点没有这个字段，走边之后丸散剂会混进指方。
- 复杂字段（`primary` / `secondary` / `sources` / `modifications`）在节点上以 **JSON 字符串**存放
  （Neo4j 属性不支持嵌套 map），重建时必须逐字段 `json.loads`，且键序与缺省值与源 JSON 一致。

### 3.6 Meta 终态

| key | 处置 |
|---|---|
| `safety` / `herbs` / `l1` / `syndromes` | 删除，全部改由图重建 |
| `bundle_version` | 保留（唯一） |

## 4. 导入侧

### 4.1 `etl/snapshot.py`

新增产出：`taboo_rule` 节点行、`forbids` / `triggered_by` 边行、`red_flag` 节点行、
`atom_group` 节点行与 `groups` 边行；`herb_row` 增 `pregnancy` / `processing`；
`syndrome_row` 增 `sources`；`guide_row` 增 `type` / `modifications` / `safety_note` / `src`；
十八反/十九畏边行增 `note` / `group`。

`meta_rows` 只留 `bundle_version`（由 `import_graph` 最后写入）。

### 4.2 `etl/import_graph.py`

新增 `NODE_TABLES` 条目与 `EDGE_QUERIES`：

```cypher
// forbids：药材名允许走别名
UNWIND $rows AS row
MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
MATCH (h:TCM_Herb) WHERE h.name = row.herb OR row.herb IN coalesce(h.aliases, [])
MERGE (r)-[:TCM_FORBIDS]->(h)

// triggered_atom / triggered_syndrome：分别按 atom_id / syndrome_id 连
UNWIND $rows AS row
MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
MATCH (a:TCM_Atom {atom_id: row.atom_id})
MERGE (r)-[:TCM_TRIGGERED_BY]->(a)
```

建边后**统计未解析数**并写入 `stats.unresolved_forbidden`，由 `verify` 打印；
数值大于 0 时不判失败（当前 27 条是已核实的死名字），但必须可见。

### 4.3 数据前置（`tcm_experiments`）

`knowledge/herb_properties.json` 增加 `五灵脂`、`醋五灵脂`（含别名与毒性字段）；
重新导出发布包。否则十九畏 SW-09「人参/红参 畏 五灵脂」会从「能触发」退化为「不触发」。

## 5. 仓储协议

```python
class KnowledgeRepository(Protocol):
    def bundle_version(self) -> str: ...
    def syndromes(self) -> list[dict]: ...
    def syndrome(self, syndrome_id: str) -> dict: ...
    def atoms(self) -> dict[str, dict]: ...          # 含 modifier 字段
    def atom(self, atom_id: str) -> dict: ...
    def atom_groups(self) -> dict[str, list[str]]: ...
    def red_flags(self) -> list[dict]: ...
    def formulas_for(self, syndrome_id: str) -> list[dict]: ...   # 走 TCM_RECOMMENDS
    def herb_records(self, names: list[str]) -> dict[str, dict]: ...
    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]: ...
    def taboo_rules(self, herb_names: list[str]) -> list[dict]: ...
    def resolve_herb(self, name: str) -> str | None: ...
```

退休：`meta()`、`l1()`、`herbs()`、`safety()`、`modifier_atoms()`。

语义约定：

- `herb_records(names)`：批量解析，返回 `{原始名: 记录}`；未收录的名字不出现（调用侧保留字面）。
  一次 UNWIND 完成「别名归一 + 取属性」，取代今天逐味 `resolve_herb`（15 味 = 15 次往返）。
- `incompatible_pairs(names)`：只返回**方内两两之间**存在的禁忌，join 由图完成。
- `taboo_rules(names)`：只返回禁用药与方有交集的规则，附带 `triggers` 与 `forbidden`。
- 三个方法合计 3 次往返（不强行合并成一条 UNION，可读性优先）。

## 6. 判定流程

`safety.check_formula` 改动，语义不变：

```
comp  = _composition(formula)
recs  = repo.herb_records(comp)
canon = {raw: recs[raw]["name"] if raw in recs else raw}
names = list(canon.values())

findings += repo.incompatible_pairs(names)                       # block
findings += 妊娠：recs[h]["pregnancy"] == forbidden → block
                   caution → downgrade
findings += 毒性：recs[h]["is_toxic"] → level >= 3 ? block : warn
                   recs[h]["processing"] 拼进文案
findings += repo.taboo_rules(names) 逐条：
              superseded_by 非空 → 跳过
              trigger 求交：atom ∈ active_atoms / syndrome == syndrome_id
                            / profile 型用 normalized 匹配档案文本
              forbidden ∩ names 非空 → downgrade（文案沿用现格式）
```

`check_red_flags` 改为 `repo.red_flags()`；`diagnose` 改为 `repo.atom_groups()`；
`formulas_for` 改为 `MATCH (s)-[:TCM_RECOMMENDS]->(g)` 后按 `g.type == "汤剂"` 过滤。

## 7. 必须保持的不变量

1. 未知 `trigger_type` → 记 `warn` 进 `SafetyReport.reasons`，不静默跳过。
2. `TB-11`（妊娠）由妊娠清单取代，不重复报告——改为读节点上的 `superseded_by`。
3. 库外药材名保留字面参与比对（`canon` 未命中时保留原名）。
4. 分级不变：十八反/十九畏 `block`，症状禁忌 `downgrade`，毒性 L3 `block`、L1/L2 `warn`。
5. 红旗 `interrupt` 语义不变，命中即 `halted`。

## 8. 测试

| 层 | 内容 | 需要 Neo4j |
|---|---|---|
| 判定语义 | 现有 12 条 safety 用例迁到新接口的 FakeRepo（三个方法用字典实现）；补 TB-11 替代、未知类型 warn、库外名保留字面 | 否 |
| 数据投影 | 24 规则节点、148 条 FORBIDS、8 条 TRIGGERED_BY、104 条十八反 + 28 条十九畏、40+35 妊娠属性、12 个红线节点、原子组节点与边；`unresolved_forbidden` = 27 | 是 |
| **双实现一致** | 同一组方剂分别用 `InMemoryRepository` 与 `Neo4jRepository` 跑 `check_formula`，断言 `SafetyReport` 逐字段相等；同一批证据跑 `diagnose`，断言 `DiagnosisSnapshot` 相等 | 是 |
| 导入对账 | `verify` 增加 `taboo_rules` / `red_flags` / `incompatible` / `antagonizes` 计数与 `unresolved_forbidden` 打印 | 是 |

双实现一致性测试是 §3.5 那条风险的唯一防线：JSON 字符串重建只要漏一个 `json.loads`
或改了一个键名，它就会红。

## 9. 迁移与回滚

1. 改代码（snapshot / import_graph / 两个仓储 / safety / diagnose / 测试）。
2. `tcm_experiments` 补 `五灵脂` 并导出新包（版本号 +1）。
3. `etl/reset_graph.py` 清库 → `cli bootstrap` → `etl/verify`。
4. 冒烟：`submit_clicked` 四个原子 → 辨证 → 出方，与改造前结果比对。
5. 回滚：本轮所有改动在单一分支；图数据可由旧包 + 旧代码重建，清库即可。

## 10. 风险

| 风险 | 影响 | 应对 |
|---|---|---|
| JSON 字符串重建结构不一致 | 辨证打分或文案悄然变化 | 双实现一致性测试；逐字段 `json.loads` |
| 补 `五灵脂` 后包版本变化 | 需要重导图 | 一次性做在导入前 |
| `formulas_for` 漏 `type` 过滤 | 丸散剂混入指方 | GuideFormula 补 `type`，测试断言只返回汤剂 |
| 27 个库外名字仍无节点 | 这些禁药条目永不触发（本就如此） | 计入 `unresolved_forbidden`，在 verify 输出可见；不进图不假装支持 |
| 一次改面过大 | 出错难定位 | 按「数据投影 → 仓储接口 → 判定切换 → 删 Meta」四步提交，每步全量测试 |

## 11. 后续（不在本轮）

- 发布包导出侧删掉 `colloquial_expansions.json` / `treatment_lexemes.json` 两个已无读者的文件。
- `ancient` 向量库与语料的元数据仍有部分以文件形式放在 artifacts，是否入图另议。
