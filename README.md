# tcm-inference

中医辨证推理主干服务（CPU）。按「目标步骤」推进状态机：ingest → normalize → diagnose → followup → formulas → ancient，
运行期只依赖 Neo4j 与发布包（`bundle/`），不依赖原型仓库。

## 环境准备

```bash
uv sync --extra dev
```

需要 Python 3.12（`requires-python = ">=3.12,<3.13"`），uv 会自动选用。

配置全部走环境变量，参考 `.env.example`，凭据不落文件。

## 测试

```bash
uv run pytest
```

## 目录

- `src/tcm_inference/` — 服务实现（`domain/ graph/ text/ retrieval/ steps/ llm/`）
- `etl/` — 离线导入与校验脚本
- `contracts/` — 与 tongue 项目共享的契约 schema
- `tests/` — 测试
- `bundle/`、`artifacts/` — 运行期挂载点，不入库
