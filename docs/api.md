# HTTP 接口（用户与 Agent 模块）

面向医生端的 HTTP 层，与 `tcm_agent` 同进程。设计背景见
[架构说明](architecture.md) 与[设计决策](decisions.md)；本文档只描述当前可用的接口。

## 启动

Windows 本地用脚本（首次运行会从 `.env.example` 生成 `.env` 并写入随机 JWT 密钥）：

```powershell
# 在 backend/inference 目录
./start.ps1                     # 单端口：API + 前端 dist（存在即托管）
./start.ps1 -Port 8010 -Reload  # 开发模式，改代码自动重载
./start.ps1 -NoWeb              # 只开 /api
./start.ps1 -BundleDir tcm_experiments/dist/bundle-2026.11.23.1
```

双击 `start.cmd` 等价于运行 `start.ps1`（用 `-ExecutionPolicy Bypass` 转调，不改系统设置）。
脚本会前置检查发布包、ONNX 模型、Neo4j 口令与端口、目标端口占用；缺发布包直接拒绝启动。

手工启动（Linux / CI）：

```bash
export TCM_BUNDLE_DIR=tcm_experiments/dist/bundle-2026.11.23.1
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

`llm=false` 表示**服务端环境变量**里没有默认模型；此时用户仍可在
`PUT /me/llm-config` 填自己的端点后正常对话，只有两端都没配才会让 `/messages`
返回 `503 llm_unavailable`。其余接口照常可用。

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

### 自定义大模型

每个用户可以填自己的 OpenAI 兼容端点，未填时回退到服务端环境变量里的默认模型。

```bash
# 看当前生效配置（api_key 只回掩码）
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/me/llm-config

# 保存：base_url / model 必填；api_key 留空表示沿用已保存的 Key
curl -X PUT localhost:8000/api/v1/me/llm-config \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1",
       "model":"qwen-plus","api_key":"sk-xxx"}'

# 清空自定义配置，回退到服务端默认
curl -X DELETE localhost:8000/api/v1/me/llm-config -H "Authorization: Bearer $TOKEN"
```

返回体：

```json
{"configured": true, "source": "custom", "base_url": "https://.../v1",
 "model": "qwen-plus", "api_key_set": true, "api_key_hint": "sk-…xxxx",
 "updated_at": "2026-12-01T05:20:00+00:00"}
```

- `source` 三态：`custom`（用户配置）/ `env`（服务端环境变量）/ `none`（都没有）。
- **明文 Key 永不出接口**，只给 `api_key_hint`；配置按登录账号隔离，只能读写自己的那一份。
- 保存时会校验 Base URL：缺了或没有 `http(s)://` 前缀直接 422，避免落库后拿别家的 Key 去连
  默认的 `api.openai.com`（表现为长时间无响应）。
- 保存后**下一轮对话生效**：会话进行中换模型不会打断当前轮。
- 两端都没配时，`POST /messages` 在开流前返回 `503 llm_unavailable`，消息内容会提示去左侧
  「模型」按钮配置。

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

## Agent 工具与阶段

Agent 只能看到当前阶段绑定的工具（`tcm_agent.state.STAGE_TOOLS`），工具自己也按
阶段复核，越界调用回 `step_not_ready`：

| 工具 | 可用阶段 | 作用 |
|---|---|---|
| `recall_atoms` | created / normalized / awaiting_followup / diagnosed | 症状原子粗筛，返回候选名与 id |
| `add_symptoms` | created / normalized / awaiting_followup | 录入症状；只认 `atom_id` 与**逐字一致**的原子名 |
| `exclude_symptom` | created / normalized / awaiting_followup | 记录患者否认，写 `status=denied_by_agent`，不参与计分 |
| `remove_symptom` | created / normalized / awaiting_followup | 撤回 Agent 自己录入的症状 |
| `record_other_mention` | created / normalized / awaiting_followup | 记一句对不上原子的原话（不参与辨证） |
| `forget_other_mention` | created / normalized / awaiting_followup | 按 `mention_id` 删掉记错的原文摘录 |
| `diagnose` | created / normalized / awaiting_followup / diagnosed | 出证型候选与追问 |
| `reopen_diagnosis` | diagnosed | 证据变了，回退辨证 |
| `recommend_formulas` | diagnosed | 指南指方 → 安全校验，返回首选/备选/被拦 |
| `search_ancient` | diagnosed / formulated | 按关键词检索相似典籍方，只出候选、不改结论 |
| `recommend_ancient` | diagnosed / formulated | 从检索结果里挑 ≤5 首作为典籍参考 |
| `finish` | formulated | 结束本次会话 |
| `generate_emr` | formulated | 生成病历 |

两个及以上证型同时 `confirmed` 时，`diagnose` 返回 `composite`（证型列表 + 鉴别项），
**不生成追问、也不进入 `formulated`**；此时调用 `recommend_formulas` 返回
`composite_suspected`，提示交医生鉴别。判定与追问问的都是 `need`（还差几项判据），
`need=0` 即 `confirmed`。

追问与否认：

- 每轮最多覆盖 `MAX_QUESTIONS`（5）个 need 最小的证型，每个证型 1 项；目标数超过 5 时
  按轮次轮转起点，不会固定饿死 `syndrome_id` 靠后的目标。
- 已否认（`denied_by_agent`）与已撤回（`removed_*`）的原子不再进入 `questions[].atom_ids`；
  一项判据只剩这类原子时直接跳过。
- `add_symptoms` 不会把已否认的原子重新写回：命中时返回 `denied` 列表并在摘要提示
  「如属误判请医生在面板改判」。医生改判走面板接口，不经过该工具。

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
data: {"name": "recall_atoms", "summary": "15 个候选", "ok": true}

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
  "messages": [],
  "evidence": [
    {"atom_id": "L1-S001", "name": "胃脘隐痛", "source": "agent",
     "confidence": 1.0, "raw": "胃里隐隐地疼", "status": "active"}
  ],
  "other_mentions": [
    {"mention_id": "9f2c1a04", "text": "心里发慌", "turn": 2}
  ],
  "diagnosis": {}, "followup": {},
  "formulas": {
    "syndrome": "寒热错杂证", "tier": "confirmed", "primary": "半夏泻心汤",
    "backup": [], "blocked": [], "can_prescribe": true, "warnings": []
  },
  "ancient": [
    {"name": "半夏泻心汤", "source": "《伤寒论》卷三", "function": "和胃降逆，开结除痞",
     "composition_raw": "半夏、黄芩、干姜、人参、炙甘草、黄连、大枣",
     "usage": "水煎服"}
  ],
  "emr": null
}
```

`busy` 为真时表示有轮在跑；`run` 给出 `{run_id, turn}`，前端据此决定要不要挂
`/stream`。`SessionView` 的 13 个字段原样返回，`busy`/`run` 是传输层附加字段。

三个字段的口径要分清：

- `evidence` 只有知识库原子（`L1-*`）。库外表述**不再**造伪原子，`atom_id`
  里不会出现 `L1-X-OTHER`。
- `other_mentions` 是库外表述的原文摘录（`mention_id` / `text` / `turn`），
  只用于红旗校验与病历留档，不参与辨证。
- `ancient` 只含 Agent 用 `recommend_ancient` 选中的方（`name` / `source` /
  `function` / `composition_raw` / `usage`）。**未选择时是空数组**，检索本身
  不写这个字段。典籍参考为按检索词相似召回的参考，不构成治疗建议；原文剂量
  未校订，不可直接照用。

## 4. 医生增删证据

```bash
curl -X PATCH localhost:8000/api/v1/sessions/$SID/evidence \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"add":[{"atom_id":"L1-S001","raw":"胃里堵得慌"}],
       "remove":[{"atom_id":"L1-S002","reason":"患者否认"}]}'
```

- 批量原子：一次请求要么全生效，要么整单拒绝。
- `add` 的原子必须在知识库里，否则 `422 unknown_atom`。库外表述不落证据、也不
  进这个接口——由 Agent 的 `record_other_mention` 记进 `other_mentions`。
- `remove` 可删任何来源，写 `status=removed_by_doctor`，原值保留（面板灰显）。
- 只在 `created` / `normalized` / `awaiting_followup` 可改；`diagnosed` 之后需要
  先让 Agent `reopen_diagnosis`。
- 返回最新快照。命中红旗会直接转 `halted`。

## 医生选方

```bash
curl -X PATCH localhost:8000/api/v1/sessions/$SID/formula-selection   -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json'   -d '{"name":"半夏泻心汤"}'
```

- 只在 `formulated`、尚未生成病历、且会话不忙时可调用。
- 候选只来自 `formulas.primary + backup + ancient_selected`；`blocked` 永远不会被选中。
- 指南方返回组成/用法；典籍方额外带「原文剂量未校订，不可直接照用」的 disclaimer。
- 返回最新快照，`selected_formula` 字段即当前选中方；改选会追加审计并递增 `version`。
- 错误：`409 stage_not_ready`（未出方）、`409 emr_locked`（病历已生成）、`409 session_busy`、`422 unknown_formula`（不在候选集合）。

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

全部 103 个原子（问诊 70 / 舌象 22 / 脉象 11），供面板的选择器与舌脉录入共用；数量以当前 bundle 的 manifest 为准。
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

## 10. 疗效量表（44 题）

```bash
# 量表定义（题目/选项/因子分组），前端渲染用
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/scales/effectiveness

# 提交作答：只发 answers，分数一律后端重算
curl -X POST localhost:8000/api/v1/sessions/$SID/scale \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"answers":{"1":1,"2":0,...,"44":2}}'
# {"scale":{"scores":{"total":67,"domains":{...},"factors":{...}}, ...}}

# 读取该就诊的量表（未提交则 null）
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sessions/$SID/scale
```

- `answers` 必须覆盖 1–44、值 0–3；缺题在 422 的 `detail.missing` 里列出题号。
- 一次就诊最多一份，重复提交覆盖答案与分数、保留首次 `created_at`。
- **冻结会话也能提交**（`completed` 后补记量表），这是冻结规则第二个例外；
  量表只写 `app.db`，不经过会话状态机。
- 无 `patient_id` 的会话 → 422 `patient_required`。

## 11. 脾胃体质自检

```bash
# 累计答案整份提交；响应给下一题或直接给结论
curl -X POST localhost:8000/api/v1/patients/$PID/constitution/answer \
  -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"answers":{"organic":"no","A":"no","C":"yes","F":"yes",
        "acc:sweat":"yes","acc:sleep":"yes","sleep":"yes","mood":"yes"}}'
# {"done":true,"result":{"total_score":6,"conclusion":"中度失调",
#                        "subtype":"脾胃虚寒","advice_key":"moderate_spleen_cold"}}

# 历次结果（倒序）
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/patients/$PID/constitution
```

- **单端点、无状态**：客户端每答一题把整份 `answers` 发上来，后端从答案推导走到哪一步；
  没有 `start` 端点，`path` 也由后端推导，客户端无法构造不存在的路径。
- `organic` 答 `yes` 直接出「疑似器质性疾病」结论，不再问核心题。
- 中途不落库，只有走完全程的那次请求写一行。
- 总分可达 1–6：`≤2` 正常、`≤5` 轻度、`6` 中度；「重度」与「湿热蕴脾」
  实测不可达，分支与文案保留（阈值属于量表定义，改动要单独评审）。

## 12. 时间轴与脉象历史

```bash
# 回溯主接口：就诊节点 + 三段趋势 + 体质摘要（一次请求）
curl -s -H "Authorization: Bearer $TOKEN" \
  "localhost:8000/api/v1/patients/$PID/timeline?limit=200"

# 结构化脉象记录
curl -s -H "Authorization: Bearer $TOKEN" \
  "localhost:8000/api/v1/patients/$PID/pulse-records?from=2026-11-01&to=2026-11-30"
```

- `timeline` 按需聚合：逐会话读 checkpoint，量表/脉象/体质从各自表读，**不建汇总表**。
- `visits` 按 `created_at` 倒序（最近在上），`trends` 按同一时间正序。
- 舌象增删只在后端算（`added`/`removed` 集合差）；首次就诊 `removed` 恒空，
  没有舌象原子的就诊不进 `trends.tongue`。
- `limit` 取 1–200；超出时只返最近 200 次并把 `truncated` 置真。
- `pulse_record` 只由 `POST /sessions/$SID/modality` 的 `report` 分支写入；
  手动勾原子不写。「平」脉也写（确实测了一次，只是没有原子）。
  整份报告仍在 `raw_payload`，用 `payload_id` 回指。

## 13. 调方建议

```bash
curl -s -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sessions/$SID/advice
```

```json
{
  "formula": {"name":"半夏泻心汤","composition":[...],"dosage":"...","course":"..."},
  "adjustments": [
    {"when":"嗳气","add":["代赭石"],"matched_atoms":["L1-S010"],"source":"atom"}
  ],
  "skipped": [{"when":"情绪抑郁","add":["郁金"],"source":"no_atoms"}],
  "verdict": {
    "kind":"continue","reason":"量表改善且证型未变，建议继服",
    "basis":{"scale_delta":6,"syndrome_changed":false,"prev_session_id":"..."}
  },
  "cautions": []
}
```

- `adjustments` 只列 `when_atoms` 命中本次有效证据的规则；没命中的不返回，
  没有原子的 7 条进 `skipped` 让医生自己判断（不做关键词猜测）。
- `verdict` 四象限：量表分升降 × 证型是否变化 → `continue` / `adjust` / `reassess`。
  首诊返回 `null`。**不做剂量建议**（知识包无剂量数据）。
- 出方之前（或该证型无指南方）返回空结构而不是 404，面板可常挂该区域。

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
| 409 | `stage_not_ready` / `emr_locked` | 未出方就选方 / 病历已生成后改选 |
| 422 | `unknown_formula` | 选方不在当前候选集合 |
| 409 | `username_taken` / `password_unchanged` | 用户名占用 / 新旧密码相同 |
| 409 | `emr_not_generated` | 编辑一份还没生成的病历 |
| 422 | `invalid_session_id` / `invalid_query` | 路径或查询参数不合法 |
| 422 | `unknown_atom` / `contract_invalid` / `empty_change` | 原子/契约/空变更 |
| 422 | `invalid_patient` | 患者姓名为空或年龄越界 |
| 422 | `patient_required` / `invalid_answers` | 会话无患者 / 量表答案缺失或越界 |
| 422 | `invalid_path` | 体质作答含未知题号、非法选项或走不到的题 |
| 422 | `invalid_limit` | `timeline` 的 limit 不在 1–200 |
| 503 | `llm_unavailable` | 未配置大模型 |
| 503 | `graph_unavailable` | 当前部署没有图谱能力（未接 Neo4j） |

**两条错误路径都要处理**：流开始（200 + 首帧）之前用 HTTP 状态码；流开始之后
只能收到 `event: error`，HTTP 状态不会再变。这是 SSE 的协议约束。

## 数据目录

```
var/
├── sessions.db    LangGraph checkpoint（对话与状态）
├── app.db         user / patient / session / raw_payload / app_meta
                   scale_attempt / constitution_assessment / pulse_record
```

两个库分开：前者归 LangGraph，后者归业务表；备份、迁移各自独立。
`app.db` 的表结构版本由 `migrations.py` 递增，当前 v4：v3 增加 `patient` 表与
`session.patient_id`，v4 增加量表、体质自检、脉象记录三张表；新模块加表沿用同一入口。

## 单端口演示（可选）

构建前端后，用 `TCM_API_WEB_DIR` 指向产物目录，`uvicorn` 会同时托管页面：

```bash
export TCM_API_WEB_DIR=tcm_frontend/dist
uvicorn tcm_api.app:create_app --factory --port 8000 --workers 1
```

非 `/api` 路径回落 `index.html`（前端路由用 history 模式）；未设置该变量时不托管。

## 舌象客户端

云端不跑舌象推理（算力不足）。推理后端只暴露能力探测：

```http
GET /api/v1/capabilities      # 免鉴权，tongue.available 恒为 false
```

舌象识别由本地客户端提供（`tcm_backend/client`，py310 + torch）：

```http
GET  /api/v1/capabilities         # 本地实现，available 由 tcm_tongue.available() 现算
POST /api/v1/tongue/analyze       # multipart file → tongue_atoms.v1 payload（含 image 指纹）
```

识别结果仍通过 `POST /api/v1/sessions/{sid}/modality`（`kind=tongue`）写入，
payload 顶层的 `image` 块是扩展键，契约校验会忽略、`save_payload` 会原样存档，
用于把一次识别追溯到具体那张照片（照片本身只留客户端本地）。
