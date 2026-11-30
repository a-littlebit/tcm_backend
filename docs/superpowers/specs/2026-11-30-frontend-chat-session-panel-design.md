# 前端三处优化：消息气泡化 / 会话页 / 面板按钮下移

日期：2026-11-30
状态：待实施
仓库：`tcm_frontend`（分支 `master`）；后端零改动
可视化草图：`tcm/.superpowers/brainstorm/1448-1796018146/content/`（session-layout.html 选 A、panel-header.html 选 A）

## 1. 目标

1. **消息气泡化**：发送瞬间看到自己的消息；agent 流式文本与工具调用都在聊天气泡里；跑完统一归位，不重复显示。
2. **会话页**：左侧导航第一项新增「会话」，登录后默认进入；左栏会话列表（按最后一条消息时间倒序），右栏对话+面板；列表头「+ 添加会话」→ 患者列表 → 患者详情「就诊」→ 回会话页并选中该会话。
3. **面板按钮**：「← 患者名」「填写疗效量表」从右上角绝对定位挪到「证据/辨证/方剂/病历/轨迹」标签行右侧；进度条不再被压。

## 2. 实现策略

三处**各自局部改**，独立提交、独立回滚，不引入共享容器重构：

| 改动 | 落点 | 风险 |
|---|---|---|
| 消息气泡化 | `ChatPanel.vue` 本地 `pending` 数组 | 中（数据流） |
| 会话页 | 新增路由 + `WorkspaceView.vue` 容忍缺省参数 | 中（路由与参数） |
| 面板按钮 | `WorkspaceView.vue` → `InferencePanel.vue` props/emits | 低（布局） |

后端零改动；`db.py` 已按 `updated_at DESC, id DESC` 返回会话列表，且每次消息写入会更新 `updated_at`。

## 3. 消息气泡化

### 3.1 现状根因

- `ChatPanel.vue:62`：消息只来自 `props.snapshot.messages`。
- `WorkspaceView.vue:143-156`：只有 `done` 事件才 `reloadSnapshot()`，所以发送瞬间用户消息不可见。
- `ChatPanel.vue:16-24`：`.live` 区用 `class="bubble"` 但**没有 role 样式**，流式文本看起来贴在背景上；工具调用以 `ToolCallRow` 单独显示，和文本分离。
- `TraceTab.vue:37-48`：渲染 `snapshot.messages` 的工具调用（运行中不会重复，保持不变）。

### 3.2 目标形态

在 `ChatPanel.vue` 内维护本地 `pending: ref<array>`（不进 store、不写后端）：

1. `Composer` 提交瞬间：插入 `{key:'pending-user-<runId>', role:'user', content:text, temp:true}`；
2. `run.status === 'streaming'` 时：维护一条 `{key:'pending-assistant-<runId>', role:'assistant', temp:true, text:run.text, tools:run.tools}`；工具卡**嵌在该气泡内部**，复用 `MessageBubble` / `ToolCallRow`；
3. 气泡上标注「生成中」，样式沿用 `MessageBubble` 的 `role` 配色，不再有裸文本贴在背景上；
4. `done` 到达后清空 `pending`，由 `snapshot.messages` 接管（key 稳定，避免整列表重绘闪烁）；
5. 错误时保留 `pending` 并显示错误行，不静默丢弃用户输入。

### 3.3 边界

- `pending` 只存在于组件内；刷新页面/Mount 切换后消失，后端快照仍是唯一持久来源。
- 不在 `run-events.js` / `run.js` 引入新事件类型；只消费现有 `run_started/turn_started/message_delta/tool_call/tool_result/done/error`。
- `TraceTab.vue` 不改：它只渲染已落库消息，运行中的工具调用不进轨迹页签。

## 4. 会话页

### 4.1 路由与导航

- `src/router/index.js`：新增 `{ path:'/sessions', name:'sessions', component: WorkspaceView }`；
  原 `/patients/:id/visit/:sid` 保留兼容。
- 已登录访问 `/login` → `/sessions`；`LoginView.vue` 的 `target` 默认 `/sessions`；根路径 `/` 重定向到 `/sessions`。
- `NavRail.vue:29-33`：`items` 第一项改 `{to:'/sessions', label:'会话'}`；原「患者」项移后；`isActive()` 同步让 `/sessions*` 高亮「会话」。

### 4.2 WorkspaceView 容忍缺省参数

- 支持两种入口：`/sessions`（可选 `?sid=`）与旧 `/patients/:id/visit/:sid`。
- `sessionId` 优先取 `route.params.sid ?? route.query.sid`；`patientId` 优先取当前会话的 `patient_id`（来自 `sessions.items`），旧路由再回退 `route.params.id`。
- 没有当前会话时右侧显示空态「选择左侧会话开始对话，或点 + 添加会话」，不再因缺 `patientId` 报错。
- `runHooks()` 的 `onDone` 仍刷新 snapshot 与列表，不额外处理参数。

### 4.3 会话列表与新建

- `SessionList.vue` 头部加「+ 添加会话」按钮（CSS `header button` 样式已存在），点击 `router.push({name:'patients'})`。
- 列表排序沿用后端 `updated_at DESC`，前端不加本地排序（避免口径分叉）。
- `PatientDetailPage.vue:220-227` 的 `startVisit()`：创建会话后改为
  `router.push({name:'sessions', query:{sid: session.id}})`，即回会话页并选中新会话；
  原 `openVisit()` 保留（旧链接可用）。

## 5. 面板按钮下移

- `WorkspaceView.vue:6-13`：删除 `.visit-tools` 里的两个按钮及 `.visit-tools {position:absolute}` 样式。
- `InferencePanel.vue`：新增 props `patientName: string`、emits `back-patient` / `open-scale`；
  在 `<el-tabs>` 头部行右侧放「← {{ patientName || '返回患者' }}」与「填写疗效量表」两个按钮（同排靠右）。
- `WorkspaceView.vue` 接线：`@back-patient="$router.push({name:'patient-detail', params:{id:patientId}})"`、
  `@open-scale="openScale"`。
- `StageBar.vue` 保持独占顶部一行，不再被按钮压住。

## 6. 测试

| 层 | 断言 |
|---|---|
| 消息 | `run-events.test.js` 增：send 后 pending user 气泡立即存在；delta 累加到 pending assistant；tool_call 出现在同一气泡内；done 后 pending 清空、正式消息接管；error 时 pending 保留 |
| 路由 | 新增路由可达；`/login` 已登录重定向 `/sessions`；`/sessions` 无 sid 时空态渲染、无异常 |
| 会话 | 点「+ 添加会话」跳 `/patients`；`startVisit()` 后跳 `/sessions?sid=<new>`；列表顺序与后端一致 |
| 面板 | 按钮在 tabs 行、不在进度条行；点击仍能返回患者与打开量表 |
| 构建 | `npm run build` 通过，`dist/index.html` 存在 |

## 7. 非目标

- 不改后端任何接口、路由或数据。
- 不引入消息持久化的本地缓存（后端快照仍是唯一真相）。
- 不改「轨迹」页签的渲染范围。
- 不调整会话列表的排序口径（沿用 `updated_at`）。
- 不动左侧导航的其他项（回溯、图谱）。
