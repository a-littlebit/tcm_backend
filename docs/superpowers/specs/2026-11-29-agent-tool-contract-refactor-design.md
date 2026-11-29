# Agent 工具契约重构：典籍两步、库外表述、精确原子名、禁忌原子化

> 对应登记册：`tcm_experiments/docs/ISSUE_REGISTER_2026-11-29.md` 的 A8 / A13 / A14 / A15
> 恢复入口：`tcm_experiments/docs/TODO_BRIEF_2026-11-29.md`
> 提出时间：2026-11-29　范围：后端 inference + 前端 tcm_frontend

## 1. 目标与范围

四项改动都在同一条「Agent 读写证据/方剂」的路径上，合起来是一个契约重构：

| 项 | 一句话 |
|---|---|
| **A14** | 典籍从「出方时自动跑检索+LLM 判定」拆成「`search_ancient` 检索」与「`recommend_ancient` 由 Agent 选择」两步 |
| **A13** | 库外表述从伪原子 `L1-X-OTHER` 搬到状态字段 `other_mentions`，配 `record` / `forget` 两个工具 |
| **A8** | `add_symptoms` / `remove_symptom` 只认 `atom_id` 与精确原子名，删掉 `term_index` 兜底 |
| **A15** | 症状禁忌只读「已录入原子 + 患者档案」，不再对对话全文做子串匹配；并把此前从未生效的患者档案接通 |

**不做**：`denied`（患者否认，A5）、追问累积历史（A12）、SQLite 存储（G 段）、Neo4j 只留指方（A1 剩余两步）。

## 2. 现状与关键事实

### 2.1 证型级典籍索引已废弃（前置已完成）

`index/ancient_index.json` 已从发布包移除（9 文件），`_mapped()` 恒返回空（`retrieval/ancient.py:188`），古籍只剩在线向量召回。`llm/fusion.py` 的判定因此失去「索引候选 vs 语义召回」的区分意义。

### 2.2 伪原子漏到面板

`view.py:154` 遍历 `evidence` 时不过滤 `L1-X-OTHER`；前端 `EvidenceTab.vue` 无任何特判，按 `atom_id` 前缀分组，于是面板上会出现一行名字就是 `L1-X-OTHER` 的「问诊」证据，并带删除按钮。

### 2.3 典籍检索被方剂门挡住

```python
# steps/ancient.py:15
def precheck(state, deps=None):
    snapshot = state.formulas
    if not isinstance(snapshot, Result) or not snapshot.has_formula:
        raise StepNotReady("no_formulas", "先通过证据闸门并生成方剂，再检索古籍")
```

`search_ancient` 若从 `formulated` 挪到 `diagnosed`，必然抛 `no_formulas`。

### 2.4 前端古籍块被方剂的 `v-if` 包住

`FormulaTab.vue:3` 的 `v-if="view && (view.primary || (view.backup && view.backup.length))"` 覆盖了 `27-33` 行的古籍块。没有方剂结论时整块不渲染。

### 2.5 患者档案从未进入安全校验

```
grep PatientProfile src/ → 只有 safety.py 的定义，没有任何构造点（仅 tests/test_safety.py 构造）
steps/formulas.py:134  check_formula(..., raw_text=state.text)   ← 没传 profile
```

`check_formula` 里 `profile = profile or PatientProfile()`，于是：

| 规则类 | 条数 | 实际行为 |
|---|---|---|
| `symptom` | 9 | 4 条靠 `l1_ids`；5 条靠 `raw_text` 子串 |
| `syndrome` | 6 | 靠 `syndrome_name` 子串 |
| `history` | 6 | `blob = 空 conditions + state.text`，实际全靠对话文本 |
| `demographic` | 3 | 只看 `profile.pregnant/lactating/menstruating`，恒 False → **从未触发** |
| 妊娠禁用/慎用清单 | 整块 | `profile.pregnant` 恒 False → **从未生效** |
| 红旗 RF-06（年龄>40） | 1 | `profile.age` 恒 None → **从未生效** |

`patient` 表已有 `past_history / allergy / gender / age`，`session` 表有 `patient_id`，但这条线没接到状态层。

### 2.6 原子名唯一，`term_index` 只有一个消费方

| 版本 | 原子 | 不同名称 | 重名 |
|---|---|---|---|
| 23 证型（初赛包） | 102 | 102 | 0 |
| 26 证型（国标版） | 112 | 112 | 0 |

`grep "term_index()" src/` 只有 `tools/evidence.py:60`，即 `resolve_atom` 的第三步兜底。

## 3. A14 典籍链路拆两步

### 3.1 工具契约

| 工具 | 阶段 | 参数 | 返回 |
|---|---|---|---|
| `recommend_formulas` | `diagnosed` | 无 | `formulas` + `note`：「指南指方已出。如需典籍参考，可调 search_ancient 做相似检索（仅为参考，不构成治疗建议）」 |
| `search_ancient` | `diagnosed` / `formulated` | `keywords: str`、`top_k: int = 8`（1–20） | `candidates[{name, source, function, composition_raw, usage}]` + `note`「相似检索结果，未做专业判定」 |
| `recommend_ancient` | `diagnosed` / `formulated` | `names: list[str]`、`note: str \| None` | `selected[{name, source, function, composition_raw, usage}]` + `note`「典籍原文，剂量未校订，不可直接照用」 |

`search_ancient` 两个阶段都开，因为 `recommend_formulas` 一出方就进 `formulated`，只开 `diagnosed` 会让「出方后再查典籍」不可用。

### 3.2 检索门控

`steps/ancient.precheck` 改为只要求已辨证：

```python
snapshot = state.diagnosis
if not isinstance(snapshot, DiagnosisSnapshot) or snapshot.top is None:
    raise StepNotReady("no_diagnosis", "先辨证，再检索典籍")
```

证型名取 `snapshot.top.name`，证型 id 取 `snapshot.top.syndrome_id`。

### 3.3 状态

```python
class InferenceState(BaseModel):
    ancient: AncientEvidence | None = None            # 最近一次检索结果（不变）
    ancient_seen: dict[str, AncientHit] = {}          # 新增：本会话检索到过的全部方（名 → 详情）
    ancient_selected: tuple[AncientHit, ...] = ()     # 新增：Agent 选中的方（≤5）
```

- `ancient_seen` 累积不覆盖，`recommend_ancient` 的防幻觉查它——允许分批检索后统一选择。
- `ancient_selected` 与检索解耦：再 `search_ancient` 不冲掉已选。
- `AncientEvidence.verdicts` 删除（见 3.6）。
- `with_evidence` 清空下游时，`ancient` / `ancient_seen` / `ancient_selected` 三个一起清——证据变了，检索与选择都失效。

### 3.4 `recommend_ancient` 的行为

1. `require_tools` + `require_stage(DIAGNOSED, FORMULATED)`
2. `names` 去重后逐个查 `ancient_seen`；缺失的名字 → `ToolError("unknown_candidate", ...)`，文案说明「只能从本会话 search_ancient 的结果里选」
3. 多于 5 首 → `ToolError("too_many_selected", ...)`
4. **幂等覆盖**：`ancient_selected` 直接替换，不累加
5. 返回 `selected` 详情 + 剂量免责说明

### 3.5 删掉的东西

| 对象 | 位置 |
|---|---|
| `atom_quotes()` | `tools/formula.py:39` |
| `llm/fusion.py` 整个文件 | `src/tcm_inference/llm/` |
| `Verdict` 反序列化注册 | `session.py:63` |
| `judge` / `judge_formulas` 调用段 | `steps/ancient.py:67-103` |
| `run_ancient` 的 `quotes` / `query_text` 之外的判定参数 | `steps/ancient.py`、`service.py:100` |
| `tests/test_fusion.py` | 整个文件 |

`retrieve()` 的 `syndrome_id / syndrome_name / formula_names / active_atoms / query_text` 参数里，`formula_names` 与 `active_atoms` 已无消费方（`del` 掉），一并从签名删除。

### 3.6 展示契约

```python
class AncientView(BaseModel):
    name: str
    source: str = ""
    function: str = ""
    composition_raw: str = ""
    usage: str = ""
```

- `direction` 删除（fusion 产物）；`reasons` 删除（语义路恒为一条「功效向量相似度」，对使用者无信息量）。
- `SessionView.ancient` **只渲染 `ancient_selected`**，未选择时为空数组。
- `prompts._ancient_lines` 同步改读 `ancient_selected`（在 `formulated` 与 `completed` 两个阶段都注入，否则收尾后上下文里会丢掉已选典籍）。

## 4. A13 库外表述去伪原子

### 4.1 状态

```python
class Mention(BaseModel):
    mention_id: str          # uuid4().hex[:8]
    text: str
    turn: int = 0

class InferenceState(BaseModel):
    other_mentions: tuple[Mention, ...] = ()
```

删除：`PSEUDO_ATOM_ID`、`Evidence.mentions`、`Evidence.is_pseudo`（已是死代码）、`view.py:165` 特判、`with_mention` 的伪原子写法。

新增两个状态方法（替代 `with_mention`）：

```python
def with_other_mention(self, text: str, turn: int = 0) -> InferenceState:
    """追加一条库外表述；只碰 other_mentions 与 audit，不动阶段与下游结论。"""

def without_mention(self, mention_id: str) -> InferenceState:
    """按 id 删除；不存在时原样返回，由工具层判错。"""
```

`mention_texts()` 保留方法名（红旗、病历、上下文三处消费），内部改读 `other_mentions`。

### 4.2 工具

| 工具 | 参数 | 返回 | 阶段 |
|---|---|---|---|
| `record_other_mention` | `text: str` | `mention_id` | 证据可编辑三阶段 |
| `forget_other_mention` | `mention_id: str` | `removed`（被删的那条） | 同上 |

**不清下游结论**：库外表述不参与判据，清 `diagnosis` 只会让 Agent 白跑一次 `diagnose`。工具内只重跑 `redflag`（命中转 `halted`）。

空文本 → `ToolError("empty_mention", ...)`；重复文本允许（同一句话可能在不同轮次出现，`mention_id` 保证可定位）。

`forget_other_mention` 找不到 id → `ToolError("unknown_mention", ...)`。

### 4.3 快照与前端

- `MentionView` 加 `mention_id`。
- `_evidence()` 不再产出伪原子行，也不再返回 mentions；`from_state` 直接由 `state.other_mentions` 组装 `SessionView.other_mentions`。
- `EvidenceTab.vue` 新增只读区「原文摘录」，数据来自 `snapshot.other_mentions`。
- **不做删除按钮**：删除由 Agent 通过 `forget_other_mention` 完成；医生侧若要删，需要新增 PATCH 端点，不在本轮。

## 5. A8 只认精确原子名

### 5.1 `resolve_atom`

```python
def resolve_atom(repo, atom_id: str | None, name: str | None) -> str:
    """解析成知识库原子 id；解析不出直接抛错，不做模糊匹配。"""
    atoms = repo.atoms()
    if atom_id:
        if atom_id in atoms:
            return atom_id
        raise ToolError("unknown_atom", f"原子 id {atom_id} 不在知识库")
    term = (name or "").strip()
    if not term:
        raise ToolError("missing_name", "症状项必须给 atom_id 或精确 name；"
                                       "库外表述请改用 record_other_mention")
    for aid, rec in atoms.items():
        if rec["name"] == term:
            return aid
    raise ToolError("unknown_atom",
                    f"「{term}」不在库内。先 recall_atoms 确认候选名再逐字照抄；"
                    "若确属库外表述，改用 record_other_mention")
```

返回值从 `str | None` 变 `str`；两个调用点（`_merge_one:71`、`build_remove:158`）相应简化。

### 5.2 `add_symptoms` 的输入矩阵

| 输入 | 结果 |
|---|---|
| `atom_id` 合法 | 录入 |
| `name` 精确匹配 | 录入，`raw` 作为原文注解一起存 |
| `atom_id` 非法 | `unknown_atom` |
| `name` 不匹配 | `unknown_atom` |
| 只有 `raw` | `missing_name`，文案指向 `record_other_mention` |

`raw` 的定位从「解析兜底」改为「挂在已匹配原子上的一句原文」，用于红旗扫描与上下文展示。

### 5.3 删除 `term_index` 全链

| 删除对象 | 位置 |
|---|---|
| `KnowledgeRepository.term_index()` | `graph/repository.py` |
| `InMemoryRepository.term_index()` / `Neo4jRepository.term_index()` | 两个实现 |
| `build_term_index()` | 仓储模块 |
| `FakeRepo.term_index()` | `tests/conftest.py:192` |
| `test_term_index_colloquial` / `test_term_index` | 两个仓储测试 |

**必须保留**（易误删）：

- L1 原子的 `colloquial` 字段 —— `shortlist._lex_parts` 用它做 BM25 词面扩展
- `symptom_patterns.json` —— `shortlist._modifier_names` 用它取修饰原子常驻
- `colloquial_expansions.json` —— 变死但本轮不动（36KB，脚本可重放）

### 5.4 提示词

- `add_symptoms` 描述改为「每项给 atom_id 或**逐字照抄的** name；库外说法用 record_other_mention」
- `SYSTEM_PROMPT` 第 3 条同步（现文写「解析不出来的说法照样要录……会存成库外表述」，与新行为矛盾）

## 6. A15 接档案 + 禁忌原子化

### 6.1 档案模型

新增 `src/tcm_inference/domain/profile.py`：

```python
class PatientProfile(BaseModel):
    pregnant: bool = False
    lactating: bool = False
    menstruating: bool = False
    age: int | None = None
    sex: str = "unknown"
    conditions: list[str] = []   # 既往史 / 过敏史，医生在档案里填的原文
```

`safety.py` 改为从 domain 导入并 re-export，`from tcm_inference.safety import PatientProfile` 保持可用（测试在用）。

### 6.2 注入管道（每轮读取）

```
agent/service.py:start_run
  → session 记录的 patient_id → db.get_patient
  → PatientProfile(age, sex, conditions=[past_history, allergy] 非空项)
  → session.respond(content, profile=profile)
  → Session._payload 带上 "profile": profile（langgraph 每轮覆盖该 channel）
```

`patient` 表**不加列**。妊娠/哺乳/经期没有对应字段，由 `conditions` 文本匹配承担（见 6.3）。

`InferenceState.profile: PatientProfile = Field(default_factory=PatientProfile)`，inference 层不依赖 app.db——回放与单测无需数据库。

### 6.3 触发口径

```python
def _triggered(rule, profile, active_atoms, syndrome_id):
    t = rule["trigger_type"]
    if t == "symptom":
        return bool(set(rule.get("l1_ids") or []) & active_atoms)
    if t == "syndrome":
        return bool(syndrome_id and syndrome_id in (rule.get("syndrome_ids") or []))
    if t == "profile":
        text = " ".join(profile.conditions)
        if any(k in text for k in rule["normalized"]):
            return True
        return any(getattr(profile, attr) for kw, attr in _DEMO_KEYS.items()
                   if kw in " ".join(rule["normalized"]))
    return False
```

- `raw_text` 参数从 `_triggered` 与 `check_formula` 删除；`state.text` 不再参与任何禁忌判定。
- 未知 `trigger_type` 不静默返回 False，改为写一条 audit（`unknown_trigger_type`）。
- `check_red_flags` 仍读文本（红旗定位是「宁宽勿窄地捞警示词」，与禁忌不同），但调用方要传 `profile=state.profile`，让 **RF-06（年龄>40，`interrupt: false`）** 生效。

**`redflag_step.run` 的 5 个调用点全部要改**（现在都不传 profile，也都不传 `state.profile`）：

| 位置 | 现状 |
|---|---|
| `session.py:169` / `:208` | 轮次收尾与补算，未传 profile |
| `tools/evidence.py:122`（`add_symptoms`） | 未传 |
| `tools/evidence.py:173`（`remove_symptom`） | 未传 |
| `service.py:89` | 有 profile 形参，但上游从未传值 |

### 6.3.1 序列化白名单

`InferenceState.profile` 是新类型，checkpointer 需要登记，否则读回会话时反序列化失败：

```python
# session.py ALLOWED_MSGPACK_MODULES 新增
("tcm_inference.domain.profile", "PatientProfile"),
# 同时删除已退役的一行
("tcm_inference.llm.fusion", "Verdict"),
```

### 6.4 24 条规则的映射

| 改法 | 规则 |
|---|---|
| 保持原子触发（已有 `l1_ids`） | TB-04 食欲不振 / TB-05 腹胀 / TB-09 便溏 / TB-10 呕吐 |
| 补 `l1_ids` | TB-23 盗汗 → 原子「潮热盗汗」 |
| 补 `syndrome_ids` | TB-08 → S-05（脾胃虚寒）；TB-15 → S-07 / S-23（脾胃气虚 / 肺脾气虚） |
| 改 `trigger_type=profile` | TB-01 外感 / TB-02 实热 / TB-03 胃病 / TB-06 皮肤过敏 / TB-07 水肿 / TB-11 妊娠 / TB-12 体虚 / TB-13 高血压 / TB-14 冠心病 / TB-16 血虚 / TB-17 哺乳期 / TB-18 肝肾病 / TB-19 青光眼 / TB-20 经期 / TB-21 月经过多 / TB-22 出血 / TB-24 自汗（共 17 条） |

其中 8 条（外感/实热/水肿/体虚/血虚/月经过多/出血/自汗）本是症状概念，但 23 证型库里没有对应原子。**定案：改档案触发，本轮不动知识层**。补原子记为后续（会改发布包与召回池，属数据层变更）。

### 6.5 数据与代码必须同时改

`safety_rules.json` 的源在 `tcm_experiments/release/prelim`：

```
改 knowledge/safety_rules.json（24 条的 trigger_type / l1_ids / syndrome_ids）
  → export_bundle 出新包（2026.11.29.4）
  → 后端 bootstrap（重导图的 safety blob）
  → 生效
```

只改代码不改数据，`trigger_type` 仍是 `history`，规则会静默不触发——所以 6.3 的 audit 留痕是必须的。

## 7. 跨项契约汇总

### 7.1 工具表（9 → 11）

| 工具 | 变化 | 阶段 |
|---|---|---|
| `recall_atoms` | 不变 | `created` / `normalized` / `awaiting_followup` / `diagnosed` |
| `add_symptoms` | 严格名称；去掉库外回落 | `created` / `normalized` / `awaiting_followup` |
| `remove_symptom` | 严格名称；错误码改 `unknown_atom` | 同上 |
| `record_other_mention` | **新增** | 同上 |
| `forget_other_mention` | **新增** | 同上 |
| `diagnose` | 不变 | `created` / `normalized` / `awaiting_followup` / `diagnosed` |
| `reopen_diagnosis` | 不变 | `diagnosed` |
| `recommend_formulas` | 不再跑古籍 | `diagnosed` |
| `search_ancient` | 挪到 `diagnosed`；加 `top_k`；删判定 | `diagnosed` / `formulated` |
| `recommend_ancient` | **新增** | `diagnosed` / `formulated` |
| `generate_emr` / `finish` | 不变 | `formulated` |

### 7.2 状态字段 diff

| 字段 | 变化 |
|---|---|
| `profile` | 新增 |
| `other_mentions` | 新增 |
| `ancient_seen` | 新增 |
| `ancient_selected` | 新增 |
| `ancient.verdicts` | 删除 |
| `evidence[*].mentions` | 删除 |

`InferenceState.schema_version` 从 `state.v1` 升到 `state.v2`。旧会话不兼容（均为测试数据，关键结论已转述留档），不做迁移。

### 7.3 `docs/api.md` 同步

- 快照示例：`other_mentions` 每项加 `mention_id`；`ancient` 改为已选方（含 `composition_raw` / `usage`，无 `direction` / `reasons`）
- 工具列表与阶段表按 7.1 更新
- 新增一段说明：典籍参考由 Agent 选择，未选择时为空

## 8. 实现顺序

四项有依赖，顺序不能倒：

```
1. A14（删 fusion / 挪阶段 / 加 selected）      ← 独立，先做
2. A13（去伪原子 + record/forget）              ← A8 依赖它提供库外出口
3. A8（严格名称 + 删 term_index）
4. A15（档案管道 + 数据规则 + 重导包）
```

A15 放最后，因为它是唯一需要动 `tcm_experiments` 与重导发布包的一项，失败回滚成本最高。

## 9. 验收清单（只验逻辑，不对比指标）

### A14

- [ ] `search_ancient` 在 `diagnosed` 与 `formulated` 均可用
- [ ] 未辨证时 `search_ancient` 报 `no_diagnosis`
- [ ] `recommend_ancient` 传不在 `ancient_seen` 的名字 → `unknown_candidate`
- [ ] `recommend_ancient` 超过 5 首 → `too_many_selected`
- [ ] 重复调用 `recommend_ancient` 幂等覆盖（数量不累加）
- [ ] 再调 `search_ancient` 后 `ancient_selected` 不变
- [ ] `recommend_formulas` 返回里没有 `ancient` 字段，`note` 含 `search_ancient`
- [ ] 快照 `ancient` 只含已选方，未选择时为空数组
- [ ] 全仓无 `fusion` / `atom_quotes` 引用

### A13

- [ ] `record_other_mention` 返回 `mention_id`；同文本两次得到两个不同 id
- [ ] `forget_other_mention` 后快照里消失；未知 id → `unknown_mention`
- [ ] 空文本 → `empty_mention`
- [ ] `evidence` 中不再出现 `L1-X-OTHER`
- [ ] 库外表述命中红旗时能转 `halted`
- [ ] 录入库外表述**不**清空 `diagnosis` / `formulas`
- [ ] `mention_texts()` 返回顺序与录入顺序一致

### A8

- [ ] 精确名录入成功，`raw` 一并保存
- [ ] 写错名 → `unknown_atom`，`allowed_next` 含 `recall_atoms`
- [ ] 只给 `raw` → `missing_name`，文案含 `record_other_mention`
- [ ] `remove_symptom` 写错名 → `unknown_atom`
- [ ] 全仓无 `term_index` / `build_term_index` 调用
- [ ] `colloquial` 字段与 `symptom_patterns.json` 仍被 `shortlist` 使用

### A15

- [ ] 对话文本含「呕吐」但未录入原子 → **不**触发 TB-10
- [ ] 录入 `L1-S012`（呕吐）→ 触发 TB-10
- [ ] 档案 `conditions` 含「高血压」→ 触发 TB-13
- [ ] 对话说「我有高血压」但档案为空 → **不**触发 TB-13
- [ ] 证型 S-05 → 触发 TB-08
- [ ] 年龄 41 → RF-06 出红旗且不中断（`interrupt: false`）
- [ ] 未知 `trigger_type` → audit 有 `unknown_trigger_type`
- [ ] `check_formula` 签名中无 `raw_text`

### 全局

- [ ] `InferenceState.schema_version == "state.v2"`
- [ ] `mv .env .env.bak` 后全量 pytest 通过
- [ ] 前端 `npm run build` 成功
- [ ] 浏览器联调：录入症状 → 辨证 → 出方 → 查典籍 → 选典籍 → 面板三处（证据/原文摘录/典籍参考）正确显示

## 10. 要接受的代价

1. **古籍推荐变「泛」**：去掉 LLM 判定后是纯语义相似，Agent 的判断成为唯一质量闸门；系统不再为「这些方为什么合适」负责。
2. **禁忌覆盖率下降**：17 条靠档案，医生不填就不触发。这是用「漏报」换「不误报」，答辩口径要说明。
3. **旧会话不可读**：`schema_version` 升级，`var/sessions.db` 里的测试会话作废。
4. **多两次工具调用**：库外表述与典籍选择各多一步，token 略增；换来的是「错得看得见」。
