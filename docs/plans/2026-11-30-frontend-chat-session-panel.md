# 前端三处优化 实施计划

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 消息即时气泡化、登录后默认进「会话」页、面板按钮从进度条区下移到标签行。

**Architecture:** 三处各自局部改、独立提交：ChatPanel 用组件内 `pending` 数组承载临时气泡；新增 `/sessions` 路由复用 WorkspaceView 并让路由参数可选；按钮经 props/emits 交给 InferencePanel 放在 tabs 头部行。后端零改动。

**Tech Stack:** Vue 3 / Element Plus / Vite / Vitest

**设计依据：** `docs/superpowers/specs/2026-11-30-frontend-chat-session-panel-design.md`

---

## 环境

```bash
cd D:/workspace/src/tcm/tcm_frontend
npm test -- --run     # vitest，单次
npm run build         # 产出 dist/index.html
```
前端仓库 `master`，基线工作区干净。

---

### Task 1: 消息气泡化

**Files:**
- Modify: `src/components/chat/ChatPanel.vue`
- Test: `src/components/chat/pending.test.js`（新建，Vitest）

**Step 1: 写失败测试**

把「从 run 事件推导 pending 列表」抽成一个纯函数放在 ChatPanel 可导入的位置（例如 `src/components/chat/pending.js`），先写测试：

```js
import { describe, it, expect } from 'vitest'
import { pendingFromRun } from './pending'

describe('pending bubbles', () => {
  it('send 后立刻有 user 气泡', () => {
    expect(pendingFromRun({ runId: 'r1', text: '胃痛' }, '胃痛')).toEqual([
      { key: 'pending-user-r1', role: 'user', content: '胃痛', temp: true }
    ])
  })

  it('运行中 assistant 气泡包含文本与工具卡', () => {
    const run = { runId: 'r1', status: 'streaming', text: '我先确认一下',
                  tools: [{ name: 'recall_atoms', status: 'running' }] }
    const list = pendingFromRun(run, '胃痛')
    const assistant = list.find((m) => m.role === 'assistant')
    expect(assistant.text).toBe('我先确认一下')
    expect(assistant.tools).toHaveLength(1)
  })

  it('done 后 pending 清空；error 时保留', () => {
    expect(pendingFromRun({ runId: 'r1', status: 'done' }, '胃痛')).toEqual([])
    const list = pendingFromRun({ runId: 'r1', status: 'error', error: '失败' }, '胃痛')
    expect(list.length).toBeGreaterThan(0)
  })
})
```

**Step 2: 跑确认失败**

Run: `npm test -- --run src/components/chat/pending.test.js`
Expected: FAIL（模块不存在）

**Step 3: 实现**

- 新建 `src/components/chat/pending.js`，实现 `pendingFromRun(run, draftText)`：
  - `status === 'done'` → `[]`
  - 否则返回 user 气泡（来自 draftText）+（若有 text/tools/status==='streaming'）assistant 气泡
  - key 用 `pending-user-${runId}` / `pending-assistant-${runId}`，稳定
- `ChatPanel.vue` 从 `pending.js` 导入，`pending = computed(() => pendingFromRun(props.run, draft.value))`；
  `draft` 在 `send()` 时设为提交文本，`done` 时清空。
- 模板：`v-for` 渲染 `messages` 后接着渲染 `pending`，用 `MessageBubble`（支持传 `tools` 与 `temp` 标记）；
  **删除原 `.live` 裸文本区**（第 16-24 行）。
- `MessageBubble.vue` 增加可选 `tools` 渲染：在气泡内部用 `ToolCallRow`，与已落库消息的 `tool_calls` 用同一套组件。
- 保留 `run.error` 的错误行。

**Step 4: 跑绿**

```bash
npm test -- --run src/components/chat/pending.test.js
npm run build
```

**Step 5: 提交**（前端仓库）

```bash
git add src/components/chat/
git commit -m "feat(chat): 用户消息即时可见，agent 流式内容气泡化"
```

---

### Task 2: 会话页路由与导航

**Files:**
- Modify: `src/router/index.js`
- Modify: `src/components/shell/NavRail.vue`
- Modify: `src/components/shell/SessionList.vue`
- Modify: `src/views/WorkspaceView.vue`
- Modify: `src/views/PatientDetailPage.vue`
- Modify: `src/views/LoginView.vue`
- Test: `src/views/sessions.test.js`（新建，路由与参数解析单测）

**Step 1: 写失败测试**

```js
import { describe, it, expect } from 'vitest'
import { sessionParams } from './sessions-route'

describe('sessions route params', () => {
  it('/sessions?sid=S1 解析出 S1，无患者 id', () => {
    expect(sessionParams({ path: '/sessions', query: { sid: 'S1' }, params: {} }))
      .toEqual({ sid: 'S1', patientId: '' })
  })
  it('旧路由 params 优先', () => {
    expect(sessionParams({ path: '/patients/P1/visit/S2',
                           query: {}, params: { id: 'P1', sid: 'S2' } }))
      .toEqual({ sid: 'S2', patientId: 'P1' })
  })
})
```

**Step 2: 跑确认失败** —— 模块不存在。

**Step 3: 实现**

1. `src/views/sessions-route.js` 导出 `sessionParams(route)`：`sid = route.params.sid || route.query.sid || ''`；`patientId = route.params.id || ''`。
2. `src/router/index.js`：
   - 新增 `{ path: '/sessions', name: 'sessions', component: WorkspaceView, meta: { requiresAuth: true } }`
   - 根路径 `/` 改为重定向 `/sessions`（保留 `/patients` 路由本身）
   - 已登录访问 `/login` → `/sessions`
3. `LoginView.vue`：`target = route.query.redirect || '/sessions'`。
4. `NavRail.vue`：`items` 第一项改 `{to:'/sessions',label:'会话'}`，原患者项移到其后；`isActive()` 让 `/sessions*` 高亮会话。
5. `SessionList.vue`：头部加「+ 添加会话」按钮（现成 `header button` CSS），点击 `router.push({name:'patients'})`。
6. `WorkspaceView.vue`：
   - 引入 `sessionParams`；`patientId` 计算改为 `route.params.id || currentItem?.patient?.id || ''`
   - `onMounted`：先取 `sid`（含 query），有则 `select(sid)`；无 sid 且无 patientId 时**留空态**，不报错
   - 空态文案改成「选择左侧会话开始对话，或点 + 添加会话」
7. `PatientDetailPage.vue::startVisit()`：创建会话后 `router.push({name:'sessions', query:{sid: session.session_id || session.id}})`。

**Step 4: 跑绿 + build**

```bash
npm test -- --run src/views/sessions.test.js
npm run build
```

**Step 5: 提交**

```bash
git add src/router src/components/shell src/views
git commit -m "feat(nav): 新增会话页并设为登录默认入口"
```

---

### Task 3: 面板按钮下移

**Files:**
- Modify: `src/views/WorkspaceView.vue`
- Modify: `src/components/panel/InferencePanel.vue`
- Test: `src/components/panel/panel-header.test.js`（新建，可选；若没有组件测试框架则用 build + 手工核对）

**Step 1: 确认现状**

`WorkspaceView.vue:6-13` 的 `.visit-tools` 绝对定位在 `top:8px; right:16px`，CSS 在 291 行附近；`InferencePanel.vue:3` 是 `StageBar`，第 4 行是 `el-tabs`。

**Step 2: 实现**

- `WorkspaceView.vue`：删掉 `.visit-tools` 整个 div 与对应 CSS；给 `InferencePanel` 传
  `:patient-name="patientName"`、`@back-patient`、`@open-scale="openScale"`。
- `InferencePanel.vue`：
  - 新增 props `patientName: {type:String, default:''}` 与 emits `['back-patient','open-scale']`
  - 在 `.tabs` 容器内加 `.panel-tools` 两个按钮（「← {{ patientName || '返回患者' }}」「填写疗效量表」），
    CSS `position:absolute; top:0; right:12px` 相对 `.tabs`（给 `.tabs` 加 `position:relative` 与右侧 padding），
    这样与标签同一行、**不覆盖 StageBar**
  - `back-patient` / `open-scale` 直接 emit
- `StageBar.vue` 不改。

**Step 3: 验证**

```bash
npm run build
```
手工核对：按钮与标签同排靠右；进度条独占顶部、无重叠。

**Step 4: 提交**

```bash
git add src/views/WorkspaceView.vue src/components/panel/InferencePanel.vue
git commit -m "fix(panel): 返回患者与量表按钮下移到标签行"
```

---

### Task 4: 全量前端验证

1. `npm test -- --run` 全绿
2. `npm run build` 通过，`dist/index.html` 存在
3. 手工三流程：
   - 登录 → 落 `/sessions` → 选会话 → 发消息（用户消息立刻出现，流式内容在气泡内，跑完归并）
   - 会话列表点「+ 添加会话」→ `/patients` → 患者详情「就诊」→ 回 `/sessions?sid=...` 并选中
   - 面板右上角按钮在标签行，点击返回患者 / 打开量表正常
4. 后端无需跑测试（零改动）；若怀疑，跑一次 `inference` 的 `pytest -q` 确认 461 passed。

## 完成标准

1. `npm test` / `npm run build` 全绿。
2. 三个手工流程逐项通过。
3. 后端无提交，前端仓库三个独立 commit。
