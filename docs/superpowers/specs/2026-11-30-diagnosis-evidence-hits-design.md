# 辨证证据命中透出

日期：2026-11-30
状态：待实施

## 1. 目标

辨证结果不再只显示证型与置信度：把首选证型的**逐条判据命中情况**同时给 Agent 上下文和医生端面板，用于追问与解释。

## 2. 决策

| 决策点 | 结论 |
|---|---|
| 数据来源 | 直接透出 `DiagnosisSnapshot.top.evidence`，不新增状态字段 |
| 展示范围 | 仅首选证型（top） |
| 原子呈现 | 命中原子与缺失原子都显示名称，不显示 ID |
| 候选原子 | `matched_atoms` 不展示（含未真正命中的项，易误导） |

## 3. 数据契约

`SessionView.diagnosis` 增加：

```python
evidence: list[dict] = []
```

只从 `snap.top.evidence` 构造，每条：

```python
{
    "kind": "primary" | "secondary",
    "text": str,
    "satisfied": bool,
    "hit_names": list[str],   # satisfied_by 中的 id → repo.atoms()[id]["name"]
    "missing": list[str],     # EvidenceItem.missing 已是名称
}
```

无 `top` 或无 `diagnosis` 时 `evidence=[]`。知识库查不到的 id 原样保留，不显示 `undefined`。

`EvidenceItem.matched_atoms` 不进入视图。

## 4. Agent 上下文

`prompts._diagnosis_lines()` 在「出方充分性」之后追加：

```
判据命中：主症 胃脘灼痛 ✓（胃脘灼痛）；主症 两胁胀闷 ✗（缺：胸胁胀满）；次症 口苦 ✓（口苦）
```

规则：

- 遍历 `top.evidence`，保留原文顺序；
- `kind == "primary"` → 「主症」，`secondary` → 「次症」；
- `satisfied` → `✓` + 命中名列表；否则 `✗` + `缺：` + missing 列表；
- 列表为空时用「无」占位，避免出现空括号；
- 没有 top.evidence 时不输出该行。

## 5. 前端

`src/components/panel/DiagnosisTab.vue`：在「证据充分度」下方增加「判据命中」区块。

- 每行：`✓/✗` 状态标记 + 「主症/次症」小标签 + `text` 原文；
- 命中时小字显示「命中：A、B」，未命中时显示「缺：C、D」；
- 空列表不渲染该区块；
- 复用现有 `.block` / `.muted` 样式，不引入新组件。

## 6. 测试

| 层 | 断言 |
|---|---|
| 视图 | `hit_names` 为名称非 ID；`missing` 原样；无 top 时 `evidence=[]`；不含 `matched_atoms` 键 |
| 上下文 | 有 top.evidence 时出现「判据命中」行且含未命中项；无 evidence 时不出现 |
| 前端 | 判据列表渲染、✓/✗、名称显示、空态不渲染 |
| 回归 | 后端全量、`test_repo_parity.py`、前端 test + build |

## 7. 非目标

- 不改辨证算法、判据排序、结论口径。
- 不新增状态字段，不改 checkpoint 结构。
- 不展示前 3 候选或全部候选的判据。
- 不显示原子 ID。
