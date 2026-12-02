# 架构

面向 **CPU / 2C2G 单进程**的推理服务。知识在离线阶段固化，在线只读 Neo4j 与内存向量；Agent 负责「说什么、调哪个工具」，`tcm_inference` 只做确定性计算。

![辨证推理主流水线](pictures/tcm_diagnosis_pipeline.png)

```
文本 / 点选 / 舌象 / 脉象
        │
        ▼
   Evidence（原子证据，带来源与置信度）
        │
        ▼
   diagnose：数判据 → 档位、缺几项（need）、判据命中、待补项
        │
        ├─ 证据不足 → awaiting_followup（追问清单）
        │
        ▼
   recommend_formulas：证型 → 指南方 → 安全校验
        │
        ├─ primary / backup / blocked
        │
        ▼
   search_ancient / recommend_ancient：古籍同类方佐证
        │
        ▼
   generate_emr：处方、医嘱、依据、免责声明
```

## 1. 请求生命周期

1. `POST /api/v1/sessions/{id}/messages` 进入 `AgentService.start_run()`：校验归属 → 文本长度 → `hub.active` 忙标志 → LLM 可用 → 会话是否冻结。
2. `RunHub.start()` 创建 `Run`，后台任务执行 `Session.respond()`；HTTP 层先补一条 `run_started`，再订阅事件缓冲。
3. `Session.respond()` 置忙标志，在线程池里跑 `graph.stream()`，用 `asyncio.Queue` 把图内事件桥回事件循环。
4. 图按当前 `Stage` 动态绑定工具；`context → agent → tools → agent` 循环，最多 12 轮工具调用。
5. 每轮 `state_changed` 带新的 `version` 与 `stage`；前端收到后防抖拉一次快照。
6. 结束发 `done`；`finally` 复位忙标志。图内异常转 `internal_error`，超过工具轮数转 `max_steps`。

## 2. Agent 状态机

![Agent 状态机与工具门控](pictures/tcm_agent_state_machine.png)

`Stage` 共 7 个值：

| 阶段 | 含义 | 允许的工具 |
|---|---|---|
| `created` | 新建，尚无证据 | `recall_atoms`、`add_symptoms`、`exclude_symptom`、`remove_symptom`、`record_other_mention`、`forget_other_mention`、`diagnose` |
| `normalized` | 已有证据，可继续补证或辨证 | 同上 |
| `awaiting_followup` | 证据不足，等待补充 | 同上 |
| `diagnosed` | 已辨证 | `recall_atoms`、`diagnose`、`reopen_diagnosis`、`recommend_formulas`、`search_ancient`、`recommend_ancient` |
| `formulated` | 已出方 | `search_ancient`、`recommend_ancient`、`finish`、`generate_emr` |
| `completed` | Agent 主动结束 | 无 |
| `halted` | 红旗命中，系统闸门 | 无 |

关键转移：

- 任何证据变更都会清空下游结论并回到 `normalized`；`diagnose` 在 0 个 `confirmed`
  时产出 `awaiting_followup`（带追问清单），否则留在 `diagnosed`。
- `recommend_formulas` 只在恰好一个 `confirmed` 时放行，产出 `formulated`；
  两个及以上 `confirmed` 返回 `composite_suspected`，停在 `diagnosed` 等医生鉴别。
- `finish` 写 `completed`；`completed` 与 `halted` 都是冻结态，新回合在入口直接被拒绝。
- 红旗命中直接写 `halted` 并清空 `diagnosis / followup / formulas / ancient`，不经过 Agent 判断。

工具不是「注册了就能调」：

1. `agent` 节点按 `tools_for(stage)` 绑定工具，模型看不到当前阶段之外的 schema。
2. 执行前 `_dispatch` 再查一次：`unknown_tool` → `session_frozen` → `step_not_ready` → `invalid_arguments`。冻结优先于「未绑定」，避免模型换个工具继续试。
3. 工具内部还有 `require_not_frozen` / `require_editable` / `require_stage`；失败统一回结构化信封 `{ok:false, error, reason, allowed_next}`。
4. `SessionStore._flags` 是每会话的进程内忙标志；同一会话并发回合直接返回 `session_busy`，不排队。

图结构本身很小：`context → agent → tools → agent`，`route` 只看最后一条消息有没有 `tool_calls`，有就进 `tools`，没有就 `END`。状态、消息、审计都进 LangGraph 的 SQLite checkpointer，`thread_id` 就是 `session_id`。

### 失效规则

所有输入都走 `InferenceState.with_evidence`。证据一旦变化：

1. 清空 `diagnosis` / `followup` / `formulas` / `ancient`；
2. `stage` 回退到 `normalized`；
3. 追加 `AuditEvent(step="ingest", reason="evidence_change")`。

文本变更同样清空下游，避免用旧结论出方。每一步都从状态重算，状态本身可跨进程持久化。

## 3. 辨证算法

证据统一表示成 `Evidence(atom_id, name, source, confidence, status, ...)`。`source`
取 `text / click / tongue_model / pulse_device / doctor / agent`，不同来源只影响
置信度与展示，不改变判据计数。

**核心量是 `need`：还差几项判据才能确诊。**

```text
need = max(0, min_primary - m) + max(0, min_secondary - s)
```

- `m` / `s`：命中的主症 / 次症项数，按原子去重，主症优先计数，同一原子不重复算两次。
- 只统计门槛项；舌脉不参与 `need`，只作为判据展示与医生参考。
- 因此 **`need == 0` 当且仅当 `confirmed`**，这是排序与追问共用的唯一口径。
- 判据项缺原子映射、门槛永远补不到的证型（S-09），`need = None`，排最后且不参与追问。

档位：

| 档位 | 条件 |
|---|---|
| `confirmed` | `m >= min_primary` 且 `s >= min_secondary`（门槛默认 2/2，可被证型 `gate` 覆盖） |
| `suspected` | `m + s >= 2`，且至少一项达到门槛 |
| `excluded` | 其余 |

排序：

```text
(need, tier, syndrome_id)
```

不再按分数排序。分数是构造评测集时代用来比较方案的产物，指南只规定「够 / 不够」，
不提供排序依据。`need` 相同按 `syndrome_id` 字典序，保证输出可复现；多证同时成立时
这个顺序只用于展示，**不代表主次**。

**复合证型**：两个及以上 `confirmed` 时给出 `composite`，列出全部证型与「一方独有、
尚未满足」的判据项，供医生鉴别；不排序、不追问、不出方。

**出方闸门**只有一条：

| confirmed 数量 | 行为 |
|---:|---|
| 0 | 追问 `need` 最少的目标，不出方 |
| 1 | 出方 |
| ≥2 | 疑似复合，交医生鉴别，不出方 |

判据命中会同时进入 Agent 上下文和医生端快照：每条判据给出
`kind / text / satisfied / hit_names / missing`，未命中项也展示，Agent 才能据此追问。

## 4. 召回与融合

文本输入**不在代码里做分词、否定识别或语义理解**，这是产品边界：自然语言判断归 Agent。

- Agent 先调 `recall_atoms`，按空格/逗号等符号切关键词。候选取**全部** `L1-S` 原子（约 70 个），不做预筛。
- 每个关键词各算一路语义（BGE 余弦）与一路字面（字符 2-gram BM25）；两路各出一个名次，按 `2/rank`（语义）、`1/rank`（字面）累加票数，即 RRF（`k=0`）。只对名次求和，回避了「余弦 0–1 vs BM25 归一值」以及「多关键词分数不可比」两类尺度问题。
- 排序键 `(-名称档, -票数)`：名称档（精确/顺序命中）只做第一关键字，不进融合分；同档内按票数。默认取前 15 条。
- 否定由 Agent 调 `exclude_symptom` 写入 `status=denied_by_agent` 的证据；`symptom_hits` 只取 `active` 证据，所以否定项不会被算进主症/次症。

候选为什么取全量而不预筛：工具收到的已经是 Agent 切好的短关键词，一条就是一个检索单元，
这里再做「分句 + 截断 top-k」既没有额外信息，也会把候选范围锁死在预筛结果里。
约 70 个原子的排序成本可以忽略。取舍与实测见 `decisions.md` §4。

方剂召回分两层：

1. **指南方**：按 `top.syndrome_id` 取 `type=="汤剂"` 且 `enabled` 的方，按证据等级（Ⅰ > Ⅱ > Ⅲ > 专家共识）和推荐强度（强 > 弱）排序；逐方跑安全校验，`block → blocked`、`downgrade → backup`、`ok → primary`。首选只留第一首，其余可用方进 `backup`。
2. **古籍方**：当前只走语义一路——`query_text` 编码后与 `artifacts/vectors.npy` 做点积，取 top20；索引上限 12 条、语义补位 3 条，按方名去重。原型阶段验证过「词面 + 语义 + 组成」的融合排序，正式链路只保留语义召回，避免古籍结果反向影响主方。

古籍结果**不影响** `primary/backup/blocked`，检索失败只记 audit。`ancient_selected` 是 Agent 从本会话看过的古籍方里选中的，最多 5 首，仅用于面板展示和医生选方；证据一变就清空。API 选方候选只来自 `primary + backup + ancient_selected`，`blocked` 永远不会被选中。

## 5. 安全与红旗

![红旗闸门与方剂安全校验](pictures/tcm_safety_gates.png)

安全分两道独立的门。

### 5.1 红旗闸门

- 每次证据变更后先跑 `redflag`，命中 `interrupt=True` 的规则直接 `halted` 并清空下游。
- 当前 `RF-01~RF-05、RF-07~RF-11` 为中断级；`RF-06`（仅年龄 > 40）和 `RF-12`（肠癌家族史/IBD）只提示、不中断。
- 红旗是会话级冻结，不是「这个方不能用」；医生需要新建会话。

### 5.2 方剂安全校验

`check_formula` 按代码实际顺序检查：

1. 配伍禁忌（十八反 / 十九畏）
2. 妊娠 / 哺乳禁忌
3. 毒性等级
4. 症状 / 证型禁忌

汇总规则：有 `block` 就 `block`，否则有 `downgrade` 就 `downgrade`，否则 `ok`。

- `block`：十八反/十九畏、妊娠禁用、毒性 3 级 → 该方进 `blocked`，不会出现在可开候选里。
- `downgrade`：妊娠慎用、症状/证型禁忌 → 进 `backup`。
- `warn`：毒性 1–2 级、无法识别的触发类型 → 只提示，不改变 `action`。

方剂 `block` 只拦该方，不会把整个会话置为 `halted`；只有红旗会。`SafetyReport.blocks` 收拦截理由，`reasons` 收全部命中；出方不足、无首选方等提示在 `Result.warnings`，不混进安全报告。

## 6. 前后端数据流

开发态：

```
浏览器 5173 →（Vite 代理 /api、/healthz）→ tcm_client 8765
                                              ├─ 本地舌象 → tcm_tongue
                                              └─ 其余 /api/v1/** → 本服务 8000
```

演示/生产态可以只开 8000，用 `TCM_API_WEB_DIR` 托管 `tcm_frontend/dist`；也可以由 `tcm_client` 在 8765 托管同一份 `dist`，业务请求继续反代到 8000。

SSE 事件：

| 事件 | 作用 |
|---|---|
| `run_started` | HTTP 层补发，告诉前端 `run_id/turn` |
| `turn_started` | 新的一轮开始 |
| `message_delta` | 助手文本增量 |
| `tool_call` / `tool_result` | 工具调用与结构化结果 |
| `state_changed` | 状态版本 + 阶段变化，前端据此拉快照 |
| `error` | `session_busy` / `session_frozen` / `max_steps` / `internal_error` |
| `done` | 本轮结束 |

前端以 `GET /sessions/{id}` 快照为唯一持久数据源；`state_changed` 只是「该刷新了」的信号。刷新页面时如果 `busy=true`，用 `GET /stream?from=begin` 重新挂上本轮已发生的事件。客户端断开不会终止后端本轮，服务端会跑完并落状态。

## 7. 离线三步

`bootstrap` 把三件事串起来，顺序固定：

```
bundle/ ──► etl.import_graph ──► Neo4j（结构 + TCM_Meta: bundle_version）
        ──► etl.build_vectors ──► artifacts/vectors.npy + vectors.manifest.json
        ──► etl.verify        ──► 计数 / 知识类型非空 / 样例查询对账
```

| 步骤 | 输入 | 产物 | 幂等条件 |
|---|---|---|---|
| `import_graph` | 发布包 | `TCM_*` 节点与关系、`TCM_Meta`（版本号 + 8 个知识键） | 图中 `bundle_version` 与包一致 |
| `build_vectors` | `corpus/corpus.jsonl` + ONNX bge | `vectors.npy`、`vectors.manifest.json` | 清单的 `bundle_version` + `corpus_sha256` 都一致 |
| `verify` | 图 + manifest | 退出码 / 计数 / `unresolved_forbidden` | 原子与证型计数一致，知识结构非空 |

要点：

- **知识只有一份来源**：结构、词表、判据、治法都来自发布包；运行期不再读 `knowledge/*.json`。
- **Meta 保留版本号与知识键，运行期只读版本号**：图里保留 `bundle_version` 和
  `l1 / syndromes / safety / herbs / expansions / patterns / function_map / treatment_lexemes`
  这 8 个键供验收对账；启动只读 `bundle_version`，原子、证型、指方、禁忌、药材属性都按需查节点与边。
- **发布包仍带 8 份 knowledge 文件**：它们是离线导入的输入，不是运行期读取的 Meta。
- **已知缺口：未解析禁药**。症状禁忌规则共 175 条「规则×药材」条目，其中 27 条指向 21 个不在药材表里的名字，建不出 `TCM_FORBIDS` 边，这些禁药条目永远不会触发。`verify` 会打印 `unresolved_forbidden`（当前 27）让它可见，但不判失败。
- **版本最后写**：导图先清空整库、再建约束、写节点/边，最后写 `bundle_version`；中途失败不会留下“已导入”的假象。
- **古籍不再随包带索引**：`index/ancient_index.json` 已废弃；古籍只剩在线向量召回一路，`artifacts/vectors.npy` + `artifacts/formulas.jsonl` 成对使用。

## 8. LangChain 边界

| 用 | 用途 |
|---|---|
| `langchain-openai` `ChatOpenAI` | 指向 OpenAI 兼容端点，换厂商只改配置 |
| `with_structured_output` | 原子选择、fusion verdict 的结构化输出；带名称白名单与一次重试 |
| `ChatPromptTemplate` | prompt 与代码分离 |

### 模型按用户解析

进程启动时只构造「默认模型」（来自环境变量），真正的模型对象在**每一轮的 `agent` 节点**
里按用户解析：

```
config.configurable.user_id → LLMConfigService.model_for(user_id)
  ├─ 有自定义配置 → ChatOpenAI(base_url, model, api_key)（按配置元组缓存）
  └─ 没有         → 进程默认模型
```

这样做而不是启动时给每个用户建一份，有三个原因：

- **图只有一份**：checkpointer、会话存储、工具注册表都按进程单例，模型是唯一需要按人变化的东西；
- **身份不进状态**：`user_id` 只在执行期 config 里，checkpoint 里不落身份，换 key 不影响历史快照；
- **换配置即时生效**：保存/清空都清缓存，下一轮就用新端点，不需要重启进程。

两端都没配时，`start_run` 在开流前就返回 `503 llm_unavailable`，避免用户看到空回合；
若配置在会话进行中被清空，轮内异常会翻译成 `llm_unavailable` 事件而不是 `internal_error`。

**不用**：

- `GraphCypherQAChain`：LLM 生成 Cypher 不可控，知识查询全部是固定语句；
- LCEL 编排：确定性步骤由 `service.py` 顺序推进，失败语义要可审计；
- 通用 retriever：检索打分是字符 2-gram + BM25 + BGE 余弦的定制实现，排序用 RRF 而非权重融合。

嵌入不依赖 LangChain：`OnnxEmbeddings` 直接用 `onnxruntime` + `tokenizers`，古籍语义路用 `numpy` 点积（向量已 L2 归一）。LLM 是唯一允许降级的能力：不可用时原子退词法、fusion 退纯映射；图与向量不降级。

## 9. 2C2G 内存预算

| 组件 | 常驻内存（估） | 说明 |
|---|---|---|
| Python + 依赖 | ~250MB | onnxruntime / langchain / neo4j-driver |
| ONNX bge-small | ~150MB | 权重 + 运行时，线程钉在 2 |
| 向量矩阵 | ~45MB | 20,989 × 512 float32，L2 已归一 |
| Neo4j | ~1.0GB | heap 512m + pagecache 256m + 开销 |
| 系统与其他 | ~300MB | |
| **合计** | **~1.75GB** | 余量小，需压测 |

调优顺序：Neo4j `heap=512m/pagecache=256m` → 若 OOM 降到 `384m/128m` → 仍不足则把向量矩阵换 float16（减半）。不引入 Redis / 消息队列，保持单进程。

## 10. 部署约束

- **单 worker 是硬要求**：`RunHub` 的进行中轮次、订阅队列、事件缓冲都在进程内；多 worker 会让 `GET /stream` 落到别的进程。
- **SQLite 两份**：`var/sessions.db` 给 LangGraph checkpointer，`var/app.db` 给业务表；不引入 Redis/消息队列。
- **CPU / 2C2G**：推理进程不装 torch；舌象模型在医生工位由 `tcm_client` 调 `tcm_tongue`。
- **知识包只读**：`TCM_BUNDLE_DIR` 指向 `tcm_experiments` 导出的 bundle，启动时校验 manifest、bytes、sha256 和未列出文件。
- **生产图数据库**：生产用 Neo4j；测试/回放用内存实现，二者走同一 repository 协议。

## 11. 模块边界

- `domain/`：纯数据（`Evidence` / `InferenceState` / `DiagnosisSnapshot` / `Result`），无 I/O；
- `graph/`：`KnowledgeRepository` 协议 + Neo4j 实现 + 内存回放实现；
- `text/`、`retrieval/`、`llm/`：可替换的能力模块，全部通过 `Deps` 注入；
- `steps/`：纯编排，输入状态与 `Deps`，返回新状态；
- `service.py`：唯一编排入口；`cli.py` 只做运维与调试；
- `contracts.py`：舌象契约 → `Evidence`，不反向依赖 `steps`；
- `tcm_agent/`：LangGraph 图、阶段工具矩阵、SSE 事件、checkpointer；
- `tcm_api/`：FastAPI 装配、鉴权、Agent 路由、RunHub；不把业务规则写进路由。

API 层负责鉴权、病历表头拼接与会话持久化，不进入 `steps/`。
