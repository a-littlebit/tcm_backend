# 离线：发布包与 bootstrap

发布包是原型与本仓库之间**唯一的版本化契约**。本仓库不产出知识，只消费：校验包、
导图、建向量、对账。

## 1. 发布包格式

```
bundle-2026.11.23.1/
├── manifest.json
├── knowledge/
│   ├── l1_symptoms.json              # 102 个原子（含 expansion / pattern 定义位）
│   ├── syndromes.json                # 23 个证型、判据、指南方
│   ├── herb_properties.json          # 药材属性、别名、禁忌
│   ├── safety_rules.json             # 十八反/十九畏/妊娠等
│   ├── colloquial_expansions.json    # 口语扩词（运行期必需）
│   ├── symptom_patterns.json         # 修饰正则（运行期必需）
│   ├── syndrome_function_map.json    # 证型→功效/锚点
│   └── treatment_lexemes.json        # 治法词表（语义召回扩写）
└── corpus/
    └── corpus.jsonl                  # 已清洗语料（约 8.9MB / 20,989 行）
```

共 **9 个文件**。`index/ancient_index.json` 已废弃，不再产出（见 §2b）。
`corpus.jsonl` 是**向量库的元数据**（向量行序 ↔ 语料行序），发布包只是它的离线来源；
`bootstrap` 会把它发布到 `artifacts/formulas.jsonl`，此后在线只读产物目录。

`corpus_variant_corrections.json`、`pending/` 等只在原型 ETL 使用，不进包。
包本身**不入任何仓库**，部署时挂载到 `TCM_BUNDLE_DIR`。

## 2. manifest.json 字段

```json
{
  "schema_version": "tcm_bundle.v1",
  "bundle_version": "2026.11.23.1",
  "created_at": "2026-11-23T15:42:37+08:00",
  "producer": {"project": "tcm", "commit": "37b305c", "python": "3.13.14"},
  "counts": {"atoms": 102, "syndromes": 23, "corpus_docs": 20989},
  "recommended_embedding": {"model": "BAAI/bge-small-zh-v1.5", "dim": 512, "normalize": true},
  "files": [
    {"path": "knowledge/l1_symptoms.json", "bytes": 84601, "sha256": "f82f…"},
    {"path": "corpus/corpus.jsonl", "bytes": 9249115, "sha256": "57e1…"}
  ]
}
```

| 字段 | 约束 |
|---|---|
| `schema_version` | 只接受 `tcm_bundle.v1`，其他版本直接拒绝，不猜兼容 |
| `bundle_version` | `YYYY.MM.DD.N`，只增不改；内容变了必须换版本号 |
| `created_at` | 唯一允许每次不同的字段 |
| `producer` | 原型项目、commit、Python 版本，便于回溯 |
| `counts` | 至少含 `atoms` / `syndromes`，`verify` 用它和图对账 |
| `recommended_embedding` | 建向量时的模型、维度、是否归一 |
| `files[]` | 必须覆盖包内**每个**文件；`bytes` 与 `sha256` 都要对，缺一个即视为包损坏 |

`load_bundle` 还会拒绝“包内存在但 manifest 未列出”的文件，防止包被悄悄夹带内容。

## 3. 三步构建

```bash
export TCM_BUNDLE_DIR=/srv/bundles/2026.11.23.1
export TCM_ARTIFACT_DIR=./artifacts

uv run python -m tcm_inference.cli bootstrap
# 等价于：
uv run python -m etl.import_graph
uv run python -m etl.build_vectors
uv run python -m etl.verify
```

### import_graph

1. 校验包（`load_bundle`）；
2. 图中 `TCM_Meta{key:'bundle_version'}` 与包一致则跳过；
3. 否则建约束 → 清空所有 `TCM_` 前缀子图 → 批量 `UNWIND` 写节点/边；
4. 最后写 `bundle_version`。中途失败不会留下“已导入”的假象。

### build_vectors

1. 读 `corpus/corpus.jsonl`，用 `function`（空则 `name`）作为编码文本；
2. ONNX bge-small-zh-v1.5，CLS + L2 归一，float32，N×512；
3. 写 `vectors.npy` 与 `vectors.manifest.json`：

```json
{
  "bundle_version": "2026.11.23.1",
  "corpus_sha256": "57e1724e…",
  "model": "BAAI/bge-small-zh-v1.5",
  "dim": 512,
  "count": 20989,
  "dtype": "float32",
  "normalize": true
}
```

运行期用 `bundle_version` + `corpus_sha256` 判断向量是否与包同源；不一致时古籍语义路
整体 `failed`，不混用不同版本的数据。

### verify

对比图中原子/证型计数与 manifest，并跑一条
`TCM_Syndrome -[:TCM_RECOMMENDS]-> TCM_GuideFormula` 样例查询。不一致即非零退出。

## 4. bootstrap 幂等与失败语义

一次 `bootstrap` 的输出形如：

```
bootstrap ok bundle=2026.11.23.1 graph=skip vectors=skip verify=ok atoms=102 syndromes=23 herbs=… formulas=…
```

| 情况 | 行为 |
|---|---|
| 图中版本一致 | `graph=skip` |
| 图中版本不一致 / 无 Meta | 清空 `TCM_` 子图后重建，`graph=import` |
| 向量清单缺失、版本或语料哈希不一致 | 重建，`vectors=build` |
| 两者都一致 | `graph=skip vectors=skip` |
| 包缺失 / manifest 不合法 / 未列文件 / 哈希不匹配 | 打印原因并非零退出，提示原型侧导出命令 |
| Neo4j 连不上 / 认证失败 | 打印 URI 与非零退出 |
| 导图中途失败 | 非零退出；版本未写，下次重试 |
| `verify` 计数不一致 | 非零退出并给出 manifest 与图的差异 |

**不会进入半初始化状态**：包校验在任何写操作之前；导图版本最后写；向量产物与清单
同批落盘。失败后修好输入重跑即可。

## 5. 原型如何产出发布包

发布包由原型仓库（`D:/workspace/src/tcm`）产出，本仓库不含导出代码：

```bash
# 在原型仓库执行
uv run python etl/export_bundle.py --out dist/bundle-2026.11.23.1
```

导出规则：

1. **不再校验索引版本戳**：`ancient_index.json` 已废弃，导出脚本只做拷贝与哈希。
   （原先的版本戳检查是为了防止「知识改了、索引没重建」，索引退场后该风险一并消失。）
2. **原子写入**：先写临时目录，`manifest.json` 最后写，成功后整体 rename。
3. **摘要**：输出文件数、总大小、各 count、`bundle_version`。
4. **可复现**：除 `created_at` 外，同样输入产出同样哈希。
5. 目标耗时 <30 秒（只做拷贝与哈希，不重算知识）。

产出后把目录挂到推理机的 `TCM_BUNDLE_DIR`，跑一次 `bootstrap` 与
`scripts/acceptance.py` 即可验收。

## 2026-11-29 变更：古籍不再依赖离线索引，语料移出发布包

| 项 | 之前 | 现在 |
|---|---|---|
| `index/ancient_index.json` | 发布包内，在线按证型取 top12「映射方」 | **已废弃**，发布包不再包含；古籍只有在线向量召回一路 |
| 语料 | `bundle/corpus/corpus.jsonl`，在线直接读发布包 | 发布包仍是离线来源；`bootstrap` 复制到 `artifacts/formulas.jsonl`，**在线只读产物目录** |
| 向量同源校验 | `bundle_version` + `corpus_sha256` 都要对 | 以 **`corpus_sha256`** 为准；`bundle_version` 仅作旧清单兜底 |

原因：证型级粗排先验阈值未校准（S-09 抽检 95/100 被标强映射）、与指南指方重复，
且它是最难自查的一块。去掉之后古籍定位回到「按患者表述找相似方」，与产品口径一致。

发布包从 10 个文件变为 **9 个**（8 份 knowledge + corpus）。`bootstrap` 新增一步
`formulas=copy|skip`，把语料发布到产物目录。
