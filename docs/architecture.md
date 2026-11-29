# 架构

面向 CPU / 2C2G 的单进程推理服务。知识在离线阶段固化，在线只读 Neo4j 与内存向量；
步骤是可独立调用、可替换的纯编排，不做隐式回退。

## 1. 离线三步

`bootstrap` 把三件事串起来，顺序固定：

```
bundle/ ──► etl.import_graph ──► Neo4j（结构 + TCM_Meta: bundle_version）
        ──► etl.build_vectors ──► artifacts/vectors.npy + vectors.manifest.json
        ──► etl.verify        ──► 计数 / 知识类型非空 / 样例查询对账
```

| 步骤 | 输入 | 产物 | 幂等条件 |
|---|---|---|---|
| `import_graph` | 发布包 | `TCM_*` 节点与关系、`TCM_Meta`（仅版本号） | 图中 `bundle_version` 与包一致 |
| `build_vectors` | `corpus/corpus.jsonl` + ONNX bge | `vectors.npy`、`vectors.manifest.json` | 清单的 `bundle_version` + `corpus_sha256` 都一致 |
| `verify` | 图 + manifest | 退出码 / 计数 / `unresolved_forbidden` | 原子与证型计数一致，六类知识结构非空 |

要点：

- **知识只有一份来源**：结构、词表、判据、治法都来自发布包；运行期不再读 `knowledge/*.json`。
- **Meta 只剩版本号，知识由图提供**：`l1` / `syndromes` / `safety` / `herbs` 四份 payload
  已删除。原子、证型、指方落在节点上（嵌套结构存 JSON 文本，读取时逐字段还原），
  禁忌规则 / 红线 / 原子组落在节点与边，药材的妊娠分级与炮制要求是 `TCM_Herb` 属性。
  启动只读一条 `bundle_version`，其余按需查询，不再有「图里一份、Meta 里一份」的两份真相。
- **已知缺口：未解析禁药**。症状禁忌规则共 175 条「规则×药材」条目，其中 27 条指向
  21 个不在药材表里的名字，建不出 `TCM_FORBIDS` 边，这些禁药条目永远不会触发。
  `verify` 会打印 `unresolved_forbidden`（当前 27）让它可见，但不判失败——不进图不假装支持。
- **版本最后写**：导图先清空整库（节点/关系/约束/索引）、再建约束、写节点/边，最后写 `bundle_version`。
  中途失败不会留下“已导入”的假象。
- **古籍不再随包带索引**：`index/ancient_index.json` 已废弃（证型级粗排先验阈值未校准，
  与指南指方重复）。古籍只剩在线向量召回一路，`artifacts/vectors.npy` + `artifacts/formulas.jsonl`
  成对使用；发布包只承担离线导入。

## 2. 在线状态机

`service.py` 是唯一入口，只做三件事：构造 `Deps`、按顺序调用步骤、把批量输入适配成证据。
判据、归一、出方、安全全部留在 `steps/`，服务层不复制。

```
created
  │ ingest(text/clicked/evidence)
  ▼
normalized ──► diagnose ──► diagnosed ──► followup ──► awaiting_followup
                    │                                      │
                    │                                      ├─ formulas（证据充分）
                    │                                      ▼
                    │                                  formulated
                    │
                    └─ 无 top / 证据不足 ──► followup 只出问题，不出方
```

| 步骤 | 前提 | 产出 | 失败语义 |
|---|---|---|---|
| ingest | 任意阶段 | 合并文本/点选/舌脉/医生修正 | 空文本 `empty_text`、空点选 `empty_selection` |
| normalize | 有 text | 原子证据（规则；可注入 LLM 精排） | 无命中仍进 `normalized`，可继续追问 |
| diagnose | 有 evidence | 候选、档位、分数、缺失项 | 无证据 `no_evidence` |
| followup | 已辨证 | 按信息增益排序的问题 | 无辨证 `no_diagnosis` |
| formulas | 有 `top` | 首选/备选/拦截 + 安全原因 | 证据不足转追问，不抛错 |
| ancient | 已辨证 | 相似候选方（`merged`）+ 累积 `ancient_seen` | 检索失败只降级佐证，不推翻辨证与出方 |

`HALTED` / `COMPLETED` 预留给安全中断与上层 finalize。

古籍不再由出方自动触发：`search_ancient` 在 `diagnosed` 与 `formulated` 都可用，
只做相似检索；采用哪几首由 Agent 调 `recommend_ancient` 决定，写进
`ancient_selected` 供面板展示（未选择时面板为空）。检索结果同时累积进
`ancient_seen`，用于校验「只能从本会话检索过的方里选」。

### 失效规则

所有输入都走 `InferenceState.with_evidence`。证据一旦变化：

1. 清空 `diagnosis` / `followup` / `formulas` / `ancient`；
2. `stage` 回退到 `normalized`；
3. 追加 `AuditEvent(step="ingest", reason="evidence_change")`。

文本变更同样清空下游（复用 `evidence_change` 口径），避免用旧结论出方。每一步都从
状态重算，状态本身可跨进程持久化（存储留给上层 AgentState checkpointer）。

## 3. LangChain 边界

| 用 | 用途 |
|---|---|
| `langchain-openai` `ChatOpenAI` | 指向 DashScope 兼容端点，换厂商只改配置 |
| `with_structured_output` | 原子选择、fusion verdict 的结构化输出；带名称白名单与一次重试 |
| `ChatPromptTemplate` | prompt 与代码分离 |

**不用**：

- `GraphCypherQAChain`：LLM 生成 Cypher 不可控，知识查询全部是固定语句；
- LCEL 编排：确定性步骤由 `service.py` 顺序推进，失败语义要可审计；
- 通用 retriever：短清单是字符 2-gram + BM25 + 两路语义的定制实现。

嵌入不依赖 LangChain：`OnnxEmbeddings` 直接用 `onnxruntime` + `tokenizers`，
古籍语义路用 `numpy` 点积（向量已 L2 归一）。接口保持可替换，后续可换云端 embedding。
LLM 是唯一允许降级的能力：不可用时原子退词法、fusion 退纯映射；图与向量不降级。

## 4. 2C2G 内存预算

| 组件 | 常驻内存（估） | 说明 |
|---|---|---|
| Python + 依赖 | ~250MB | onnxruntime / langchain / neo4j-driver |
| ONNX bge-small | ~150MB | 权重 + 运行时，线程钉在 2 |
| 向量矩阵 | ~45MB | 20,989 × 512 float32，L2 已归一 |
| Neo4j | ~1.0GB | heap 512m + pagecache 256m + 开销 |
| 系统与其他 | ~300MB | |
| **合计** | **~1.75GB** | 余量小，需压测 |

调优顺序：Neo4j `heap=512m/pagecache=256m` → 若 OOM 降到 `384m/128m` → 仍不足则把
向量矩阵换 float16（减半）。不引入 Redis / 消息队列，保持单进程。

## 5. 模块边界

- `domain/`：纯数据（`Evidence` / `InferenceState` / `DiagnosisSnapshot` / `Result`），无 I/O；
- `graph/`：`KnowledgeRepository` 协议 + Neo4j 实现 + 内存回放实现；
- `text/`、`retrieval/`、`llm/`：可替换的能力模块，全部通过 `Deps` 注入；
- `steps/`：纯编排，输入状态与 `Deps`，返回新状态；
- `service.py`：唯一编排入口；`cli.py` 只做运维与调试；
- `contracts.py`：舌象契约 → `Evidence`，不反向依赖 `steps`。

未来 API 层负责鉴权、病历拼接与会话持久化，不进入 `steps/`。
