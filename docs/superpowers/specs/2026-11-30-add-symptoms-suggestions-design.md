# `add_symptoms` 建议原子字段设计

日期：2026-11-30
状态：待实施
前置：A5 患者否认通道（`denied_by_agent`）已完成

## 1. 背景与目标

证据阶段证据少时，Agent 会自己「想」一些症状去追问，这些症状不保证来自知识图谱。
本轮让 `add_symptoms` 的成功返回里带一个**建议继续提问的原子名数组**，把追问候选拉回图谱。

**只要实现这个逻辑**：返回知识库里有的症状即可。不要求证型区分度，那属于辨证追问的口径。

## 2. 决策摘要

| 决策点 | 结论 | 理由 |
|---|---|---|
| 计算落点 | `tcm_inference/suggestions.py` 的纯函数 | 判定逻辑只写一遍，两个仓储共用；Cypher 里要解析 `alternatives` 的 JSON 字符串并写四档排序，难读难测 |
| 网络传输 | 给两个仓储的 `atom_groups()` 加 `cached_property` | `syndromes()` / `atoms()` 本来就有缓存；加这一处后**新增网络传输为 0** |
| 返回形状 | 单字段 `suggested_atoms`，值为**原子名字符串数组**，最多 2 条 | 此时未定证型、无主次之别；`add_symptoms` 本就要求原子名逐字照抄，LLM 可直接用 |
| 候选来源 | 只取判据的 `alternatives`，不取 `modifiers` | modifiers 是附加条件，单独问会问出无意义的问题 |

## 3. 数据模型与口径

### 3.1 输入

- `added: list[str]` —— 本次 `add_symptoms` **真正写入**的 atom_id（被跳过的医生证据不算）。
- `state.evidence` —— 取 active 集合与 `denied_by_agent` 集合。

### 3.2 候选证型

遍历 `repo.syndromes()`（23 条，一次查询已缓存）的 `primary` / `secondary` 判据：

1. 把每条判据的 `alternatives` 展开成 atom_id 集合：
   - `{"atom": id}` → `[id]`
   - `{"group": gid}` → `repo.atom_groups()[gid]`（已缓存）
2. 若展开集合与 `added` 有交 → 该证型进候选池（去重，按 `syndrome_id` 稳定）。
3. `added` 为空 → 直接返回 `[]`。

### 3.3 排序键

```
(已添加主症数 ↓, 已添加次症数 ↓, 已否认主症数 ↑, 已否认次症数 ↑, syndrome_id ↑)
```

计数口径：对候选证型的每条 primary/secondary 判据，展开后的原子集合——

- 与 `active` 有交 → 计入「已添加主症/次症」（一条判据只计 1）
- 与 `denied_by_agent` 有交 → 计入「已否认主症/次症」（一条判据只计 1）

「否认越少越优先」是把否认当惩罚：已被患者否掉的方向不再追问。

### 3.4 取建议原子

在排序第一的证型里：

- primary 判据按 `no` 升序，secondary 判据按 `no` 升序；
- 各自取第一个含「既不在 active、也不在 denied」的候选原子的判据；
- 在该判据的 `alternatives` 里按原顺序取第一个合格的原子（group 展开后取第一个）；
- 主、次各取一条，撞成同一个 atom_id 只留一条；
- 经 `repo.atoms()` 转成原子名后返回。

若某档没有合格原子，就只返回另一档；两档都没有 → 返回 `[]`（工具层不传该字段）。

### 3.5 边界

- 不修改任何状态、不触发辨证、不改 `stage`。
- 红旗命中（`halted=True`）时工具层不调用纯函数。
- 纯函数不做模糊匹配、不生成新症状名、不识别否定——只做集合运算与排序。

## 4. 工具层改动

`src/tcm_agent/tools/evidence.py::build_add`：

```python
        suggested = suggest_next_atoms(flagged, deps.repo, added)
        outcome = success(
            flagged, "，".join(parts),
            added=added, skipped=skipped, halted=halted,
            red_flags=[hit.text for hit in flagged.red_flags],
            **({"suggested_atoms": suggested} if suggested else {}),
        )
```

`success()` 的额外字段会落进 `message` JSON 的 `data` 对象，不改 API 契约、不改 `ToolOutcome` 结构。

## 5. 缓存改动

`src/tcm_inference/graph/neo4j_repo.py` 与 `src/tcm_inference/graph/memory.py`：

```python
    @cached_property
    def atom_groups(self) -> dict[str, list[str]]:
        ...  # 原方法体
```

两个实现行为保持一致（缺组跳过、顺序稳定），由现有 `test_repo_parity.py` 与新增单测覆盖。

## 6. 测试

| 层 | 断言 |
|---|---|
| 纯函数 | 四档排序优先级逐档验证；否认数少的证型在前；group 展开；主次去重；全部已添加/已否认时返回 `[]`；`added` 为空返回 `[]`；返回的是**名字**不是 id |
| 工具 | `added` 为空、红旗命中 → `message.data` 无 `suggested_atoms`；正常有候选 → 字段存在且为字符串数组 |
| 缓存 | `atom_groups` 连续调用两次，图仓只发生一次查询（可用计数 driver 或断言缓存命中） |
| 回归 | `add_symptoms` 既有 4 条用例、`test_repo_parity.py` 18 条不回归 |

## 7. 非目标

- 不做证型区分度计算（`missing_for_confirm` 之类）。
- 不改 `recall_atoms` / 提示词 / 前端。
- 不在 `exclude_symptom` 的返回里加建议字段。
- 不把建议写进 `InferenceState`（它是计算期产物，只随工具返回给 LLM）。
