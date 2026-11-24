# HTTP 接口（用户与 Agent 模块）

面向医生端的 HTTP 层，与 `tcm_agent` 同进程。设计文档：

- `D:/workspace/src/tcm/docs/superpowers/specs/2026-11-24-agent-api-design.md`（Agent 接口）
- `D:/workspace/src/tcm/docs/superpowers/specs/2026-11-24-user-module-design.md`（登录与会话归属）

## 启动

Windows 本地用脚本（首次运行会从 `.env.example` 生成 `.env` 并写入随机 JWT 密钥）：

```powershell
# 在 backend/inference 目录
./start.ps1                     # 单端口：API + 前端 dist（存在即托管）
./start.ps1 -Port 8010 -Reload  # 开发模式，改代码自动重载
./start.ps1 -NoWeb              # 只开 /api
./start.ps1 -BundleDir D:/workspace/src/tcm/dist/bundle-2026.11.23.1
```

双击 `start.cmd` 等价于运行 `start.ps1`（用 `-ExecutionPolicy Bypass` 转调，不改系统设置）。
脚本会前置检查发布包、ONNX 模型、Neo4j 口令与端口、目标端口占用；缺发布包直接拒绝启动。

手工启动（Linux / CI）：

```bash
export TCM_BUNDLE_DIR=D:/workspace/src/tcm/dist/bundle-2026.11.23.1
export TCM_NEO4J_PASSWORD=...        # 图谱知识
export TCM_LLM_MODEL=kimi-k3.1-pro
export TCM_LLM_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
export DASHSCOPE_API_KEY=...         # Agent 工具调用必需
export TCM_API_DATA_DIR=./var        # sessions.db + app.db
export TCM_API_JWT_SECRET=$(python -c "import secrets;print(secrets.token_urlsafe(48))")

uv sync --extra dev
uvicorn tcm_api.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 1
```

配置项可写在本目录的 `.env`（`TCM_*` 与 `TCM_API_*` 共用一份文件），环境变量优先于 `.env`。
演示时再加 `TCM_API_WEB_DIR=../tcm_frontend/dist` 即可单端口托管页面。

两个硬要求：

- **必须 `--workers 1`**：进行中的轮次（`RunHub`）是进程内内存，多 worker 会让
  `GET /stream` 落到另一个进程、看不到当前轮。
- **必须设 `TCM_API_JWT_SECRET`**（≥16 字符）：未设置服务**启动即失败**，不用随机密钥兜底
  ——否则每次重启所有 token 静默失效，排查会很迷惑。

健康检查（无需登录）：

```bash
curl -s localhost:8000/healthz
# {"status":"ok","version":"0.1.0","bundle_version":"2026.11.23.1","llm":true}
```

`llm=false` 时 `/messages` 返回 `503 llm_unavailable`，其余接口照常可用。

## 登录

```bash
# 注册
curl -X POST localhost:8000/api/v1/auth/register \
  -H 'content-type: application/json' \
  -d '{"username":"doctor_li","password":"pass12345","display_name":"李医生"}'

# 登录，拿 token
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'content-type: application/json' \
  -d '{"username":"doctor_li","password":"pass12345"}' | jq -r .access_token)

# 当前用户
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/auth/me
```

- 用户名 `^[A-Za-z0-9_]{3,32}$`，密码至少 8 位。
- 注册**不返回 token**：注册完要显式登录。
- token 有效期 12 小时（`TCM_API_JWT_TTL_HOURS`），**没有登出接口**，过期即失效。
- 登录失败一律 `401 invalid_credentials`，不区分「用户不存在」与「密码错」。

### 改资料与密码

```bash
curl -X PATCH localhost:8000/api/v1/me \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"display_name":"李大夫"}'

curl -X POST localhost:8000/api/v1/me/password \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"old_password":"pass12345","new_password":"newpass12345"}'
```

只允许改显示名（用户名改了会与已有日志断链）。**改密码不影响已签发 token**：没有黑名单，
最长 12 小时后自然失效。

## 会话

会话必须先创建，`session_id` 由服务端生成：

```bash
SID=$(curl -s -X POST localhost:8000/api/v1/sessions \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"title":"周五门诊 1 号","patient_id":"<可选>"}' | jq -r .session_id)

# 列表（只含自己的，按活跃时间倒序）
curl -H "Authorization: Bearer $TOKEN" 'localhost:8000/api/v1/sessions?limit=20'
```

```json
{
  "sessions": [
    {"session_id":"...","title":"周五门诊 1 号","created_at":"...","updated_at":"...",
     "stage":"awaiting_followup","evidence_count":3,"last_message":"还口苦，吃不下",
     "patient":{"id":"...","name":"张三","gender":"男","age":42},
     "has_emr":false}
  ],
  "total": 1
}
```

- 访问**别人的会话返回 404**（不是 403）：对外表现是「这个会话不存在」，避免被枚举。
- `limit` 默认 20、上限 50；`total` 是自己会话总数，与 `limit` 无关。
- `stage` / `evidence_count` / `last_message` 来自会话状态，只对当前页读取。

## 1. 发一句话，收事件流

```bash
curl -N -X POST localhost:8000/api/v1/sessions/$SID/messages \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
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
curl -N "localhost:8000/api/v1/sessions/$SID/stream?from=begin" \
  -H "Authorization: Bearer $TOKEN"
```

| `from` | 行为 |
|---|---|
| `begin`（默认） | 先补发本轮已发生的事件，再接实时 |
| `now` | 只接实时 |

没有进行中的轮时立即返回一条 `done`，前端直接渲染快照即可。可多个端同时挂同一轮。

## 3. 拉快照（面板唯一数据源）

```bash
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sessions/$SID | jq
```

```json
{
  "session_id": "...", "stage": "awaiting_followup", "version": 3,
  "busy": false, "run": null, "frozen": false, "active_run": null,
  "messages": [], "evidence": [], "other_mentions": [],
  "diagnosis": {}, "followup": {}, "formulas": {}, "ancient": []
}
```

`busy` 为真时表示有轮在跑；`run` 给出 `{run_id, turn}`，前端据此决定要不要挂
`/stream`。`SessionView` 的 12 个字段原样返回，`busy`/`run` 是传输层附加字段。

## 4. 医生增删证据

```bash
curl -X PATCH localhost:8000/api/v1/sessions/$SID/evidence \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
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
curl -X POST localhost:8000/api/v1/sessions/$SID/modality \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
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
curl -X POST localhost:8000/api/v1/sessions/$SID/modality \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"kind":"pulse","payload":{"atoms":[{"atom_id":"L1-P001","confidence":0.88}]}}'
```

脉象仪整份报告（推荐：由后端把 `summary` 映射成原子，并把报告留档）：

```bash
curl -X POST localhost:8000/api/v1/sessions/$SID/modality \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"kind":"pulse","report":{"heartrate":70,"summary":"弦",
        "hand_left":{"summary":"弦","cun":"弦","guan":"平","chi":"软,细"}}}'
# {"created_evidence":["L1-P001"],"unmapped":[], ...}
```

- `report` 与 `payload.atoms` 只给一个；同时给时**以 `report` 为准**。
- `summary` 为「平/正常/平脉」映射为空集，属正常结果（`created_evidence` 为空）。
- 认不出的名称进响应的 `unmapped`，不报错。
- 原始 payload / 报告原样存进 `var/app.db` 的 `raw_payload` 表，证据里带
  `raw_payload_ref`；同一 `(session, kind, sha256)` 重复上传复用同一行。
- 医生修正：`"source":"doctor"` + `"corrected_from":"tongue_model"`，同一原子整条覆盖。

## 6. 原子目录

```bash
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/catalog/atoms
```

```json
{"axes": [
  {"axis": "问诊", "categories": [
    {"category": "脘腹", "atoms": [
      {"atom_id": "L1-S001", "name": "胃脘痞满", "definition": "胃脘部痞塞胀闷，按之柔软不痛。"}]}]},
  {"axis": "舌象", "categories": [...]},
  {"axis": "脉象", "categories": [...]}
]}
```

全部 102 个原子（问诊 69 / 舌象 22 / 脉象 11），供面板的选择器与舌脉录入共用。
旧的 `/catalog/symptoms` 已移除。

## 7. 患者

```bash
# 新建
PID=$(curl -s -X POST localhost:8000/api/v1/patients   -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"name":"张三","gender":"男","age":42,"phone":"139","past_history":"高血压","allergy":"青霉素"}'   | jq -r .patient.id)

# 列表（只含自己的，按最近会话倒序，带 visit_count）
curl -s -H "Authorization: Bearer $TOKEN" 'localhost:8000/api/v1/patients?query=张'

# 改资料（只改出现的字段）
curl -X PATCH localhost:8000/api/v1/patients/$PID   -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"phone":"138"}'
```

- 别人的患者一律 404；姓名为空或年龄越界 → 422 `invalid_patient`。
- 既往史/过敏史是患者级；现病史属本次就诊，进病历正文。

## 8. 病历

病历由 Agent 的 `generate_emr` 工具生成（只能在 `formulated` 阶段，即出方之后、
结束之前）。生成后在快照的 `emr` 字段里，表头（姓名/性别/年龄/电话/医生签字）
由接口层从患者与当前医生 join。

医生改正文：

```bash
curl -X PATCH localhost:8000/api/v1/sessions/$SID/emr   -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"advice":"饭后温服；忌生冷"}'
# {"emr":{"chief_complaint":"...","prescription":"半夏泻心汤；组成：...",
#         "generated_at":"...","edited_at":"...","version":1}, ...}
```

- 只改请求里出现的字段，空串视为显式清空。
- **冻结的会话（`completed`）也允许改病历**——这是冻结规则唯一的例外。
- 尚未生成 → 409 `emr_not_generated`。

## 9. 知识图谱预览

```bash
# 跟会话联动（种子 = 证型 + 证据原子 + 主方）
curl -s -H "Authorization: Bearer $TOKEN"   "localhost:8000/api/v1/graph/subgraph?session_id=$SID&depth=2&limit=80"

# 无 session_id 时随机取样
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/graph/subgraph
```

返回 vis.js 格式的 `{nodes, edges}`；`depth` 取 1–3、`limit` 取 10–200，越界 422。
未接 Neo4j 的部署返回 503 `graph_unavailable`。

## 错误

统一形状：

```json
{"error": {"code": "session_busy", "message": "本会话还有一轮未结束", "detail": {}}}
```

| 状态 | code | 含义 |
|---|---|---|
| 400 | `invalid_username` / `weak_password` | 用户名不合法 / 密码太短 |
| 400 | `empty_text` / `text_too_long` | 消息为空或超长 |
| 401 | `missing_bearer` / `invalid_token` / `token_expired` | 未带/无效/过期 token |
| 401 | `invalid_credentials` | 用户名或密码错（含改密码时旧密码错） |
| 404 | `session_not_found` / `patient_not_found` | 会话/患者不存在**或**不属于自己 |
| 409 | `session_busy` | 有一轮还没结束 |
| 409 | `stage_not_editable` / `session_frozen` | 阶段锁定 / 会话冻结 |
| 409 | `username_taken` / `password_unchanged` | 用户名占用 / 新旧密码相同 |
| 409 | `emr_not_generated` | 编辑一份还没生成的病历 |
| 422 | `invalid_session_id` / `invalid_query` | 路径或查询参数不合法 |
| 422 | `unknown_atom` / `contract_invalid` / `empty_change` | 原子/契约/空变更 |
| 422 | `invalid_patient` | 患者姓名为空或年龄越界 |
| 503 | `llm_unavailable` | 未配置大模型 |
| 503 | `graph_unavailable` | 当前部署没有图谱能力（未接 Neo4j） |

**两条错误路径都要处理**：流开始（200 + 首帧）之前用 HTTP 状态码；流开始之后
只能收到 `event: error`，HTTP 状态不会再变。这是 SSE 的协议约束。

## 数据目录

```
var/
├── sessions.db    LangGraph checkpoint（对话与状态）
└── app.db         user / patient / session / raw_payload / app_meta（schema_version）
```

两个库分开：前者归 LangGraph，后者归业务表；备份、迁移各自独立。
`app.db` 的表结构版本由 `migrations.py` 递增，当前 v3（v3 增加 `patient` 表与
`session.patient_id`）；新模块加表沿用同一入口。

## 单端口演示（可选）

构建前端后，用 `TCM_API_WEB_DIR` 指向产物目录，`uvicorn` 会同时托管页面：

```bash
export TCM_API_WEB_DIR=D:/workspace/src/tcm_frontend/dist
uvicorn tcm_api.app:create_app --factory --port 8000 --workers 1
```

非 `/api` 路径回落 `index.html`（前端路由用 history 模式）；未设置该变量时不托管。
