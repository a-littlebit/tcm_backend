# tcm-inference

中医辨证推理主干服务，面向 **CPU / 2C2G** 的单进程部署。按「目标步骤」推进状态机：

```
ingest → normalize → diagnose → followup → formulas → ancient
```

运行期只依赖 **Neo4j** 与发布包（`bundle/`），不依赖原型仓库、不装 torch、不引入
Redis / 消息队列。仓库包含三层：`tcm_inference`（推理）、`tcm_agent`（医生端 Agent
会话与工具）、`tcm_api`（HTTP 接口，见 `docs/api.md`）。

## 目录结构

```
inference/
├── src/tcm_api/             HTTP 层：装配、鉴权接缝、Agent 模块路由、RunHub
├── src/tcm_agent/           Agent 会话：阶段工具矩阵、SSE 事件、checkpointer
├── src/tcm_inference/
│   ├── config.py          Settings（TCM_ 前缀环境变量）
│   ├── domain/            Evidence / State / Result（纯数据）
│   ├── graph/             repository 协议、Neo4j 实现、内存回放实现
│   ├── text/              四层匹配、短清单（BM25 + 语义）
│   ├── retrieval/         ONNX bge、古籍索引与语义召回
│   ├── steps/             ingest/normalize/diagnose/followup/formulas/ancient
│   ├── llm/               结构化原子识别、fusion 判定
│   ├── contracts.py       舌象契约 payload → Evidence
│   ├── service.py         状态机唯一入口
│   └── cli.py             bootstrap / diagnose / version
├── etl/                   import_graph / build_vectors / verify / snapshot
├── contracts/             tongue_atoms.v1.json（与 tongue 共享的契约）
├── scripts/acceptance.py  发布包、图谱、向量、回放、静态检查统一验收
├── tests/                 单测 + 55 例 gold 回放 + 契约链路
├── docs/                  文档索引、架构、接口、离线部署、取舍（见 docs/INDEX.md）
├── bundle/                发布包挂载点（.gitignore，不入库）
└── artifacts/             向量与 ONNX 模型（.gitignore，不入库）
```

## 快速开始

环境：仓库用 uv 管理 Python 3.12（`.venv`）。若使用 conda，先 `conda activate <env>`
（需 Python 3.12），再把下面的 `uv run python` 换成 `python`；命令语义不变。

```bash
# 1）安装（Python 3.12 由 uv 选用）
uv sync --extra dev

# 2）配置：全部走环境变量，凭据不落文件
export TCM_BUNDLE_DIR=/path/to/dist/bundle-2026.11.29.4
export TCM_ARTIFACT_DIR=./artifacts
export TCM_NEO4J_URI=bolt://localhost:7687
export TCM_NEO4J_USER=neo4j
# Settings 前缀是 TCM_；若密码只在 NEO4J_PASSWORD，显式转一次
export TCM_NEO4J_PASSWORD="${NEO4J_PASSWORD:-change-me}"

# 3）初始化：校验发布包 → 按需导图 → 按需建向量 → verify 对账（幂等）
uv run python -m tcm_inference.cli bootstrap
# 第二次执行应显示 graph=skip vectors=skip

# 4）单次诊断（默认不调 LLM）
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按"
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" --json
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" --llm

# 5）注入舌象契约 payload（文件或 stdin）
uv run python -m tcm_inference.cli diagnose --tongue-json tongue.json --json
cat tongue.json | uv run python -m tcm_inference.cli diagnose --tongue-json - --json

# 6）验收：任一不过退出码 1，全过打印 PASS 与各项数字
uv run python scripts/acceptance.py

# 7）版本信息
uv run python -m tcm_inference.cli version
```

`bootstrap` 幂等：图中 `bundle_version` 与包一致就跳过导图；向量的
`bundle_version` + `corpus_sha256` 都对得上就跳过重建。发布包缺失或校验失败时
非零退出并提示原型侧导出命令，不会进入半初始化状态。详见 `docs/offline.md`。

`diagnose` 至少需要 `--text` 或 `--tongue-json` 之一；两者可同时给。文本照常走
四层匹配，舌象 payload 逐条转成 `source=tongue_model` 的证据后一起参与辨证。

### 启动 HTTP 服务

```bash
export TCM_API_DATA_DIR=./var
uvicorn tcm_api.app:create_app --factory --port 8000 --workers 1
curl -s localhost:8000/healthz
```

单 worker 是硬要求（进行中的轮次是进程内内存）。首次使用需设置
`TCM_API_JWT_SECRET`（未配置会启动失败），然后注册医生账号并登录拿 token；
登录后所有接口都要带 `Authorization: Bearer <token>`，会话必须先 `POST /sessions`
创建，访问别人的会话返回 404。Windows 本地可用 `./start.ps1`（双击 `start.cmd`
等价），参数见 `docs/api.md`。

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
- `present` 才产生证据；`absent`（看过未见）和 `not_assessed`（没评估）都不产生
  阳性证据。`confidence` 原样透传，`model_versions.axes` 写入 `Evidence.model_version`。
- 舌象只占辨证权重 `.25`，单项修正很少翻转结论；它的价值在「可纠 + 可追溯」。

## 测试

```bash
uv run pytest          # conda 环境下对应 python -m pytest
```

- 纯单测不依赖外部服务；
- 55 例 gold 回放需要发布包，缺失时自动 skip；
- `tests/test_contracts.py::test_cli_accepts_tongue_json_end_to_end` 需要发布包、
  向量与 Neo4j 同时就绪，任一缺失时自动 skip。

## 文档导航

完整索引见 [docs/INDEX.md](docs/INDEX.md)。当前文档：

- [docs/architecture.md](docs/architecture.md)：离线三步、在线状态机、LangChain 边界、2C2G 内存预算
- [docs/api.md](docs/api.md)：接口清单、SSE 帧格式与错误码
- [docs/offline.md](docs/offline.md)：发布包格式、manifest 字段、bootstrap 幂等与失败语义
- [docs/decisions.md](docs/decisions.md)：关键取舍与支撑数字（来自原型实验）
- [docs/agent-feedback-2026-11-24.md](docs/agent-feedback-2026-11-24.md)：真实会话的 12 条反馈与核验

实施记录已归档至 `docs/archive/plans/` 与 `docs/archive/specs/`，不作为当前行为依据。

## 资产获取

网盘资产包：`tcm_inference_backend_assets_2026-11-30.zip`。百度网盘 [tcm_netdisk](https://pan.baidu.com/s/1TCW1O7FQbFr1inlm1aJPLg?pwd=sd2q)，提取码 `sd2q`。下载后解压到 `D:/workspace/src/tcm/` 根目录。
