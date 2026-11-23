# tcm-inference

中医辨证推理主干服务（CPU）。按「目标步骤」推进状态机：ingest → normalize → diagnose → followup → formulas → ancient，
运行期只依赖 Neo4j 与发布包（`bundle/`），不依赖原型仓库。

## Quickstart

```bash
uv sync --extra dev

# 配置全部走环境变量（前缀 TCM_），参考 .env.example，凭据不落文件
export TCM_BUNDLE_DIR=/path/to/dist/bundle-2026.11.23.1
export TCM_NEO4J_URI=bolt://localhost:7687
export TCM_NEO4J_USER=neo4j
export TCM_NEO4J_PASSWORD=...      # 也可直接用 NEO4J_PASSWORD 的值

# 初始化：校验发布包 → 按需导入图谱 → 按需构建向量 → verify 对账
uv run python -m tcm_inference.cli bootstrap

# 单句试跑：证型 / 档位 / 分数 / 首选方 / 追问（默认不调 LLM，加 --llm 才启用）
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按"
uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" --json

# 版本信息：state schema、bundle_version、模型名
uv run python -m tcm_inference.cli version
```

`bootstrap` 是**幂等**的：图中 `bundle_version` 与发布包一致就跳过导入，向量清单的
`bundle_version` + `corpus_sha256` 都对得上就跳过重建，第二次执行会显示 `graph=skip vectors=skip`。
发布包缺失或校验失败时非零退出并打印原因（提示先运行原型 `etl/export_bundle.py`）。

`diagnose` 依赖已导入的图谱与 `artifacts/vectors.npy`；缺任一项会给出明确提示，先跑 `bootstrap` 即可。

LLM 默认关闭思考（`TCM_LLM_DISABLE_THINKING`，默认 `true`，通过 `extra_body.enable_thinking=false` 下发）：
2C2G 上开启思考会让 completion token 膨胀（实测一次原子识别 1848 token）。

需要 Python 3.12（`requires-python = ">=3.12,<3.13"`），uv 会自动选用。

## 测试

```bash
uv run pytest
```

## 目录

- `src/tcm_inference/` — 服务实现（`domain/ graph/ text/ retrieval/ steps/ llm/`）与 `cli.py`
- `etl/` — 离线导入与校验脚本
- `contracts/` — 与 tongue 项目共享的契约 schema
- `tests/` — 测试
- `bundle/`、`artifacts/` — 运行期挂载点，不入库
