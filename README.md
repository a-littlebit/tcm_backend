# tcm-inference

中医脾胃辅助诊疗平台的推理后端。把「问诊 → 辨证 → 出方 → 病历」做成一条可审计的 Agent 流程，面向 **CPU / 2C2G 单进程**部署；运行期不装 torch、不依赖原型仓库、不引入 Redis 或消息队列。

仓库分三层：`tcm_inference`（辨证/出方/检索）、`tcm_agent`（会话、状态机、工具）、`tcm_api`（HTTP/SSE）。

## 架构

面向 **CPU / 2C2G** 的单进程推理服务：`tcm_inference` 做确定性计算，`tcm_agent` 负责会话状态机与工具调用，`tcm_api` 提供 HTTP/SSE。请求进入后由 `RunHub` 启动一轮，Agent 按当前 `Stage` 动态绑定工具，证据变化清空下游，辨证 → 出方 → 安全校验 → 病历逐步推进。

- **Agent**：7 个阶段、13 个工具；工具执行前做冻结 / 阶段 / 参数三重校验。
- **辨证**：按指南门槛数 `need`（还差几项判据），`need=0` 即确诊；唯一 `confirmed` 才出方，多证同时成立交医生鉴别。
- **检索**：全量原子按 RRF 融合（语义 2 : 字面 1，k=0）排序，名称档只做分层；古籍只做语义佐证，不影响指南主方。
- **安全**：红旗命中会话级冻结；方剂再查配伍、妊娠、毒性、症状/证型禁忌。

完整架构、状态机、辨证算法、召回融合、安全闸门和前后端数据流见
**[docs/architecture.md](docs/architecture.md)**。流水线、状态机、安全闸门三张图的占位也在那里。

## 快速开始

环境：仓库用 uv 管理 Python 3.12（`.venv`）。若使用 conda，先 `conda activate <env>`
（需 Python 3.12），再把下面的 `uv run python` 换成 `python`；命令语义不变。

```bash
# 1）安装
uv sync --extra dev

# 2）配置
export TCM_BUNDLE_DIR=/path/to/dist/bundle-2026.11.30.2
export TCM_ARTIFACT_DIR=./artifacts
export TCM_NEO4J_URI=bolt://localhost:7687
export TCM_NEO4J_USER=neo4j
export TCM_NEO4J_PASSWORD="${NEO4J_PASSWORD:-change-me}"

# 3）初始化：校验发布包 → 按需导图 → 按需建向量 → verify 对账（幂等）
uv run python -m tcm_inference.cli bootstrap

# 4）单次诊断
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按"
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" --json
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" --llm

# 5）舌象契约 payload
uv run python -m tcm_inference.cli diagnose --tongue-json tongue.json --json

# 6）验收
uv run python scripts/acceptance.py
```

`bootstrap` 幂等：图中 `bundle_version` 与包一致就跳过导图；向量的 `bundle_version` + `corpus_sha256` 都对得上就跳过重建。发布包缺失或校验失败时非零退出，不会进入半初始化状态。

### 启动 HTTP 服务

```bash
export TCM_API_DATA_DIR=./var
uvicorn tcm_api.app:create_app --factory --port 8000 --workers 1
curl -s localhost:8000/healthz
```

首次使用需设置 `TCM_API_JWT_SECRET`，然后注册医生账号并登录拿 token；登录后所有接口都要带 `Authorization: Bearer <token>`，会话必须先 `POST /sessions` 创建，访问别人的会话返回 404。Windows 本地可用 `./start.ps1`（双击 `start.cmd` 等价），参数见 `docs/api.md`。

大模型有两种配法：

- **服务端默认**：`TCM_LLM_MODEL` + `TCM_LLM_BASE_URL` + `TCM_LLM_API_KEY_ENV` 指向的环境变量（默认 `DASHSCOPE_API_KEY`）。三者缺一不可——尤其 `TCM_LLM_BASE_URL` 留空会让客户端静默连默认的 `api.openai.com`，最后一轮对话要等到超时才报错；
- **用户自定义**：登录后点左侧栏「模型」，填 Base URL / 模型 ID / API Key，只影响自己，下一轮生效。

两端都没配时，`POST /messages` 会在开流前返回 `503 llm_unavailable`，前端会直接弹出设置框。

## 与 tongue 的关系

两个项目**不直接交互**：没有 HTTP 调用，也不共享运行期进程。

```
tongue CLI --json  ──►  contracts/tongue_atoms.v1.json
                              │
                              ▼
              inference diagnose --tongue-json
              （present → Evidence；absent / not_assessed → 无证据）
```

- 契约由本仓库维护，tongue 存副本；`schema_version` 不匹配直接拒绝，不猜兼容。
- payload 不含 `source`，由调用方注入（默认 `tongue_model`，也支持 `doctor` 等）。
- `present` 才产生证据；`absent`（看过未见）和 `not_assessed`（没评估）都不产生阳性证据。
- 舌象作为判据明细展示，不参与档位、`need` 与排序；它的价值在「可纠 + 可追溯」。

## 测试与评测

```bash
uv run pytest          # conda 环境下对应 python -m pytest
```

- 纯单测不依赖外部服务；
- 55 例 gold 回放需要发布包，缺失时自动 skip；
- `tests/test_contracts.py::test_cli_accepts_tongue_json_end_to_end` 需要发布包、向量与 Neo4j 同时就绪，任一缺失时自动 skip。

当前基线：

- 后端 **501 passed / 5 skipped**；
- 55 例 gold：期望证型在最小 need 集合 **51/51**，档位 **51/52**；
- `scripts/acceptance.py` 检查五项：发布包完整性、图元数据与计数、向量版本、gold 回放、`src/` 不直读 `knowledge/`。

## 目录结构

```
inference/
├── src/tcm_api/             HTTP 层：装配、鉴权、Agent 路由、RunHub
├── src/tcm_agent/           Agent 会话：阶段工具矩阵、SSE 事件、checkpointer
├── src/tcm_inference/
│   ├── config.py          Settings（TCM_ 前缀环境变量）
│   ├── domain/            Evidence / State / Result（纯数据）
│   ├── graph/             repository 协议、Neo4j 实现、内存回放实现
│   ├── text/              检索打分（BGE 余弦 + 字符 2-gram BM25）
│   ├── retrieval/         ONNX bge、古籍语义召回
│   ├── steps/             ingest / diagnose / followup / formulas / ancient
│   ├── llm/               结构化原子识别、fusion 判定
│   ├── contracts.py       舌象契约 payload → Evidence
│   ├── service.py         推理编排唯一入口
│   └── cli.py             bootstrap / diagnose / version
├── etl/                   import_graph / build_vectors / verify / snapshot
├── contracts/             tongue_atoms.v1.json（与 tongue 共享的契约）
├── scripts/acceptance.py  发布包、图谱、向量、回放、静态检查统一验收
├── tests/                 单测 + 55 例 gold 回放 + 契约链路
├── docs/                  文档索引、架构、接口、离线部署、取舍（见 docs/INDEX.md）
├── bundle/                发布包挂载点（.gitignore，不入库）
└── artifacts/             向量与 ONNX 模型（.gitignore，不入库）
```

## 文档导航

完整索引见 [docs/INDEX.md](docs/INDEX.md)。当前文档：

- [docs/architecture.md](docs/architecture.md)：请求生命周期、Agent 状态机、辨证算法、召回与安全、离线三步、2C2G 预算
- [docs/api.md](docs/api.md)：接口清单、SSE 帧格式与错误码
- [docs/offline.md](docs/offline.md)：发布包格式、manifest 字段、bootstrap 幂等与失败语义
- [docs/decisions.md](docs/decisions.md)：关键取舍与支撑数字（来自原型实验）
- [docs/agent-feedback-2026-11-24.md](docs/agent-feedback-2026-11-24.md)：真实会话的 12 条反馈与核验

实施记录已归档至 `docs/archive/plans/` 与 `docs/archive/specs/`，不作为当前行为依据。

## 资产获取

网盘资产包：`tcm_inference_backend_assets_2026-11-30.zip`。百度网盘 [tcm_netdisk](https://pan.baidu.com/s/1TCW1O7FQbFr1inlm1aJPLg?pwd=sd2q)，提取码 `sd2q`。下载后解压到 `D:/workspace/src/tcm/` 根目录。
