# HTTP 接口（Agent 模块）

面向医生端的 HTTP 层，与 `tcm_agent` 同进程。设计文档：
`D:/workspace/src/tcm/docs/superpowers/specs/2026-11-24-agent-api-design.md`。

## 启动

```bash
export TCM_BUNDLE_DIR=D:/workspace/src/tcm/dist/bundle-2026.11.23.1
export TCM_NEO4J_PASSWORD=...        # 图谱知识
export TCM_LLM_MODEL=kimi-k3.1-pro
export TCM_LLM_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
export DASHSCOPE_API_KEY=...         # Agent 工具调用必需
export TCM_API_DATA_DIR=./var        # sessions.db + app.db

uv sync --extra dev
uvicorn tcm_api.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 1
```

**必须 `--workers 1`**：进行中的轮次（`RunHub`）是进程内内存，多 worker 会让
`GET /stream` 落到另一个进程、看不到当前轮。需要多实例时先改 RunHub，不在本轮范围。

健康检查：

```bash
curl -s localhost:8000/healthz
# {"status":"ok","version":"0.1.0","bundle_version":"2026.11.23.1","llm":true}
```

`llm=false` 时 `/messages` 返回 `503 llm_unavailable`，其余接口照常可用。

## 会话

没有"建会话"接口：`session_id` 由客户端给（UUID，或 `demo-001` 这类固定值），
首次访问即懒创建一个空会话。`session_id` 只能由字母、数字、下划线、短横线组成，
长度 1–64。

建议测试用固定 id：`demo-001`、`demo-002`、`smoke-001`。同一个 id 反复跑会续用同一份
状态（阶段可能已经 `formulated`/`completed`），要重来就换一个 id。

## 1. 发一句话，收事件流

```bash
curl -N -X POST localhost:8000/api/v1/sessions/demo-001/messages \
  -H 'content-type: application/json' \
  -d '{"text":"胃脘痞满，遇冷加重，口干口苦，大便稀"}'
```

```
event: run_started
data: {"run_id": "3f2a...", "turn": 1}

event: turn_started
data: {"turn": 1}

event: tool_call
data: {"name": "recall_atoms", "args_summary": "{\"query\": \"胃脘痞满...\"}"}

event: tool_result
data: {"name": "recall_atoms", "summary": "20 个候选", "ok": true}

event: state_changed
data: {"version": 1, "stage": "normalized"}

event: message_delta
data: {"text": "我先记下这几条。"}

event: done
data: {"message_id": "..."}
```

- 一轮对话 = 一个 POST；响应体就是事件流，边跑边推。
- `run_started` 只在建立本轮的那个请求里出现，带 `run_id` 与本轮序号。
- 客户端断开**不会**终止本轮：服务端继续跑完并落状态，会话锁随之释放。

## 2. 刷新后重新挂上进行中的轮

```bash
curl -N "localhost:8000/api/v1/sessions/demo-001/stream?from=begin"
```

| `from` | 行为 |
|---|---|
| `begin`（默认） | 先补发本轮已发生的事件，再接实时 |
| `now` | 只接实时 |

没有进行中的轮时立即返回一条 `done`，前端直接渲染快照即可。可多个端同时挂同一轮。

## 3. 拉快照（面板唯一数据源）

```bash
curl -s localhost:8000/api/v1/sessions/demo-001 | jq
```

```json
{
  "session_id": "demo-001", "stage": "awaiting_followup", "version": 3,
  "busy": false, "run": null, "frozen": false, "active_run": null,
  "messages": [], "evidence": [], "other_mentions": [],
  "diagnosis": {}, "followup": {}, "formulas": {}, "ancient": []
}
```

`busy` 为真时表示有轮在跑；`run` 给出 `{run_id, turn}`，前端据此决定要不要挂
`/stream`。`SessionView` 的 12 个字段原样返回，`busy`/`run` 是传输层附加字段。

## 4. 医生增删证据

```bash
curl -X PATCH localhost:8000/api/v1/sessions/demo-001/evidence \
  -H 'content-type: application/json' \
  -d '{"add":[{"atom_id":"L1-S001","raw":"胃里堵得慌"}],
       "remove":[{"atom_id":"L1-S002","reason":"患者否认"}]}'
```

- 批量原子：一次请求要么全生效，要么整单拒绝。
- `add` 的原子必须在知识库里，否则 `422 unknown_atom`；库外症状只能由 Agent 产生。
- `remove` 可删任何来源，写 `status=removed_by_doctor`，原值保留（面板灰显）。
- 只在 `created` / `normalized` / `awaiting_followup` 可改；`diagnosed` 之后需要
  先让 Agent `reopen_diagnosis`。
- 返回最新快照。命中红旗会直接转 `halted`。

## 5. 上传舌象 / 脉象

舌象（`tongue_atoms.v1` 契约）：

```bash
curl -X POST localhost:8000/api/v1/sessions/demo-001/modality \
  -H 'content-type: application/json' \
  -d '{"kind":"tongue","payload":{
        "schema_version":"tongue_atoms.v1",
        "atoms":[{"atom_id":"L1-T001","name":"舌淡","confidence":0.92}],
        "status":{"L1-T001":"present"},
        "quality":{"level":"ok"},
        "model_versions":{"axes":"tongue-2026.11"},
        "elapsed_ms":120}}'
```

脉象（没有独立契约，直接给原子）：

```bash
curl -X POST localhost:8000/api/v1/sessions/demo-001/modality \
  -H 'content-type: application/json' \
  -d '{"kind":"pulse","payload":{"atoms":[{"atom_id":"L1-P001","confidence":0.88}]}}'
```

- 原始 payload 原样存进 `var/app.db` 的 `raw_payload` 表，证据里带
  `raw_payload_ref`；同一 `(session, kind, sha256)` 重复上传复用同一行。
- 医生修正：`"source":"doctor"` + `"corrected_from":"tongue_model"`，同一原子整条覆盖。

## 6. 症状目录

```bash
curl -s localhost:8000/api/v1/catalog/symptoms
# {"atoms":[{"atom_id":"L1-S001","name":"胃脘痞满"}, ...]}
```

只返回 `L1-S*`（问诊症状），供面板勾选。临时归属 Agent 模块，将来移到公共知识模块。

## 错误

统一形状：

```json
{"error": {"code": "session_busy", "message": "本会话还有一轮未结束", "detail": {}}}
```

| 状态 | code | 含义 |
|---|---|---|
| 400 | `empty_text` / `text_too_long` | 消息为空或超长 |
| 409 | `session_busy` | 有一轮还没结束 |
| 409 | `stage_not_editable` | 当前阶段证据已锁定 |
| 409 | `session_frozen` | 会话已中断/结束 |
| 422 | `invalid_session_id` / `invalid_query` | 路径或查询参数不合法 |
| 422 | `unknown_atom` | 原子不在知识库 |
| 422 | `contract_invalid` | 舌象/脉象 payload 不符合契约 |
| 422 | `empty_change` | 增删都为空 |
| 503 | `llm_unavailable` | 未配置大模型 |

**两条错误路径都要处理**：流开始（200 + 首帧）之前用 HTTP 状态码；流开始之后
只能收到 `event: error`，HTTP 状态不会再变。这是 SSE 的协议约束。

## 数据目录

```
var/
├── sessions.db    LangGraph checkpoint（对话与状态）
└── app.db         raw_payload + app_meta（schema_version）
```

两个库分开：前者归 LangGraph，后者归业务表；备份、迁移各自独立。
