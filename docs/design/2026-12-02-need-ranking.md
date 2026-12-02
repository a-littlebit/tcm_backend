# 按 need 排序与唯一证型出方

日期：2026-12-02
状态：已实施（2026-12-02）

## 1. 背景与目标

当前排序基于加权打分（`0.40×主症 + 0.35×次症 + 0.25×舌脉`），
这套分数是为「在构造评测集上比较方案优劣」设计的，不是指南的一部分。

本次改为严格按指南门槛推进：

- **`need` = 还差几项判据才能达到 `confirmed`**；
- 追问只问 `need` 最少的候选缺什么；
- 出现唯一 `confirmed` 才出方；
- 出现多个 `confirmed` 视为疑似复合证型，交医生鉴别，不排序、不出方。

**这是确定性规则的实现，不是实验。** 验收方式是单元测试，不引入新指标，
不新增评测集，不在 55 例上比较优劣。

## 2. 核心不变量

```
need = max(0, min_primary − m) + max(0, min_secondary − s)
```

- 只统计门槛项（主症 / 次症）；舌脉不参与 `need`。
- 由此得到：**`need == 0` 当且仅当 `tier == confirmed`**。
- 门槛取证型自身的 `gate`（如 S-09 的 `min_primary=1`）。

**不可达**：若某证型「有原子映射的判据项数」少于门槛，则永远补不到
`confirmed`。这类候选 `need = None`，排在最后，不参与追问。
当前只有 S-09（次症 2 项中 1 项无原子映射，`min_secondary=2`）。
可达性按判据项数估算，不展开跨类原子去重——宁可判为可达，也不误判为不可达。

## 3. 数据结构

### `Candidate`

新增字段：

```python
need: int | None = None   # None 表示不可达
```

保留 `score` 字段但**不再参与任何排序或判定**，仅用于反序列化旧 checkpoint
与兼容旧接口；前端不再展示。

### `CompositeHint`

改为 N 元（可能 3 个以上证型同时成立）：

```python
class CompositeHint(BaseModel):
    syndrome_ids: list[str] = []
    names: list[str] = []
    discriminators: list[str] = []
    # 以下字段仅用于读取旧 checkpoint，不再写入
    primary_id: str | None = None
    primary_name: str | None = None
    secondary_id: str | None = None
    secondary_name: str | None = None
    gap: float | None = None
    tie: bool = False
```

`discriminators` = 对每一对 `confirmed`，取「一方独有且尚未满足」的判据项
（`alternatives` 与 `text` 都不同），并集去重，最多 6 条。全部为空时保持空列表。

## 4. 排序

```python
key = (
    (1, 0) if need is None else (0, need),
    tier_rank[candidate.tier],
    candidate.syndrome_id,
)
tier_rank = {"confirmed": 0, "suspected": 1, "excluded": 2}
```

- `need` 是主键，`confirmed` 必然在最前，**跨档逆序在定义上不存在**。
- `tier_rank` 只用于同 `need` 时把 `excluded` 压在 `suspected` 之后。
- 同 `need` 同档按 `syndrome_id` 字典序：稳定、唯一，证型名可能重复。
- 删除原 `gate_relaxed` 排序因子（S-09 已由「不可达」覆盖）。
- 多证成立时排序照常执行，只为保证输出可复现；**该顺序不代表主次**，面板全部展示。

`top` 仍定义为第一个非 `excluded` 的候选。

## 5. 出方闸门

| confirmed 数量 | 行为 |
|---:|---|
| 0 | 追问，不出方 |
| 1 | 出方 |
| ≥2 | 疑似复合：不出方、**不生成追问**，停在 `DIAGNOSED` 等医生介入 |

- `sufficiency()` 改为 `len(confirmed) == 1`；删除 `suspected` 出方分支与
  `MIN_CONFIRMED_ATOMS` / `SUSPECTED_MIN_S` / `SUSPECTED_STRONG_M` 三个阈值常量。
  `confirmed_atoms` 计数保留，仅用于面板显示「命中 N 项」。
- `formulas.precheck` 在多证成立时抛 `StepNotReady("composite_suspected", ...)`。
- `recommend_formulas` 工具返回 `composite_suspected` 错误信封，提示「多证同时成立，需医生鉴别」。
- `diagnose` 工具在复合时**不调用 `run_followup`**：阶段保持 `DIAGNOSED`，
  摘要写明「多个证型同时成立，不出方，需医生介入」，并返回 `composite` 供面板展示。

## 6. 追问生成

替换现有「top3 共享缺失项」逻辑，改为：

1. 只在 **0 个 `confirmed`** 时调用。目标集 = 非 `excluded`、`need` 非 `None`
   的候选中，`need` 最小的那些（此时必然 `need ≥ 1`）。
   **复合（≥2 个 `confirmed`）不进入本流程**：不生成追问，等医生介入。
2. **单目标**：返回它自己未满足、且有原子映射的判据项（主症优先，最多 5 条）。
3. **多目标**：对每个目标计算特异原子集

   ```
   spec_i = 目标 i 的缺失原子 − 其余目标缺失原子的并集
   ```

   非空则输出命中 `spec_i` 的判据文本；多个目标各自输出，去重。
4. **全部特异集为空**：从缺失原子并集中选「被证型判据引用次数最少」的原子
   （同次数按 `atom_id`），只输出该原子对应的判据文本。
5. 沿用 `asked` / `denied` 过滤与 `MAX_QUESTIONS = 5`；没有可用目标时退回
   现有 `FALLBACK_QUESTIONS`。

`Candidate.missing_for_confirm` 仍表示「该候选自己的缺口」，供面板与提示词
展示；追问选哪几条由上面的目标集决定，两者不再共用同一段拼接逻辑。

### 追问数量与原子

追问有两个不同的量，不能混：

- **项数**：一次给 Agent 几条判据；
- **原子数**：每条判据携带几个 `atom_id`（判据是「或」关系，可能 1–3 个）。

**项数**

- 单目标：输出 `need` 项，主症缺口在前、次症缺口在后。不设缓冲——多问的项
  不减少 `need`，只消耗患者耐心；患者否认时下一轮按新 `need` 继续问。
  `MAX_QUESTIONS = 5` 只作上限保险（`need` 最大为 `min_primary + min_secondary`，通常是 4）。
- 多目标：先给每个目标 1 项特异项；剩余名额（`5 − 目标数`）再按稀有度补第 2 项。
  目标数超过 5 时，取稀有度最高的 5 项，且尽量来自不同目标——被冷落的目标
  永远补不上，下一轮仍然并列。

**原子数**

- 每条判据原样携带全部候选原子（`matched_atoms`），不裁剪。
- Agent 只录患者确认的那一个；不确定时调 `recall_atoms` 让患者从候选中选，
  不要猜。全录会虚增 `m`/`s`、直接抬高档位，比少录更危险。

**项内排序**

```
主症缺口 > 次症缺口
同类型：原子稀有度（被证型判据引用次数少）> syndrome_id > 文本长度
```

稀有度同时用于「无特异项时的回退选择」，两处口径保持一致。

## 7. 视图与前端

- `DiagnosisView.top` / `candidates` 增加 `need`；`composite` 改为新结构。
- `DiagnosisTab`：
  - 候选行由「疑似 · 0.42」改为「疑似 · 缺 2 项」；`need=0` 显示「证据齐备」；
  - 复合块显示「疑似复合证型：A、B；需医生介入，暂不出方」，并列出可鉴别的判据项；
    该状态下不提供追问入口；
  - `discriminators` 为空时显示「两证判据完全重叠，追问无法区分」。
- `FormulaTab`：复合时显示「待鉴别，暂不出方」，不再显示「还没有方剂结论」。
  数据由 `InferencePanel` 从 `snapshot.diagnosis.composite` 透传，`FormulaTab`
  不额外请求接口。
- `prompts.py` 与 `tools/diagnose.py`：摘要中的「得分 0.62」改为「缺 2 项」。

## 8. 测试

后端：

- `need == 0 ⟺ tier == confirmed`：对 `(m, s)` 组合穷举断言。
- 排序：`need` 单调、同 `need` 按 `syndrome_id`、`need=None` 排最后。
- 不可达证型（S-09）的 `need` 为 `None`，且不进入追问目标集。
- 追问三态：单目标返回自身缺口；多目标返回各自特异集；全无特异项时回退到
  被引用次数最少的原子。
- ≥2 `confirmed`：`sufficiency` 为假、工具返回 `composite_suspected`、
  阶段停在 `DIAGNOSED`（既不进入 `FORMULATED`，也不进入 `AWAITING_FOLLOWUP`）、
  `followup` 为空。
- 恰好 1 个 `confirmed`：正常出方。
- 旧 `CompositeHint`（含 `primary_id`/`gap`）能反序列化。

前端：

- 候选行按 `need` 渲染文案；
- 复合提示按新结构渲染，空 `discriminators` 有兜底文案。

## 9. 回归与兼容

- 55 例回放的断言改为「期望证型属于最小 `need` 集合」，不再比较第一名。
  这是**结构性回归**，不是效果指标：`need` 相同的候选本来就无先后含义。
- `score` 与旧 `CompositeHint` 字段保留，避免历史 checkpoint 反序列化失败。
- 不涉及召回、安全、舌象、病历等其它链路。

## 10. 非目标

- 不新增实验、指标或评测集。
- 不为复合证型设计排序、置信度或自动追问：多证成立时每个都需要医生判别。
- 不调 `need` 之外的任何阈值（`min_primary` / `min_secondary` 仍是指南值）。
