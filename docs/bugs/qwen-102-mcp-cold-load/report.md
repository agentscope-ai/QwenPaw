# Issue QWEN-102 `/mcp` 冷加载整页崩溃（热导航可绕开）分析报告

- BASE_SHA = TARGET_SHA = `8f61fe4ad877ad3eccddbfcdb68679accc395287`
- DELIVERY_BRANCH = `agent/qoder/qwen-102`
- 判定：**已复现**（natural，真实 Chromium 首屏直达 `/mcp`）
- Status：**root-cause-confirmed**（反事实实验去掉时序缺口后复现消失）

## Summary

MCP 插件已安装且 active 时，浏览器首屏直接打开 `/mcp`（冷加载），路由级插件加载
路径会在宿主 `installHostSdk()` 补装 host hooks 之前评估并渲染 MCP 插件 bundle，
插件渲染期调用 `sdk.host.useSelectedAgent()` 命中 `undefined`，抛
`TypeError: ... useSelectedAgent is not a function`，`/mcp` 路由内容被错误边界
替换为 “Something went wrong / Reload”；先加载 `/chat` 等路由再客户端跳转
`/mcp`（热导航）不崩。错误边界的 Reload 按钮会重新进入同一条冷加载路径，再次崩溃。

精确化二手记录的说法：崩溃范围是**路由内容区**（错误边界兜底），左侧 shell 与
sidebar 存活，并非整个 document 卸载（见 `evidence/cold-1-settled.png`）。

## Severity & Impact

- **等级：P1**。可直接触达的主要用户路径（MCP 管理页）在直接入口下损坏；
  错误边界提供的 Reload 不是有效规避（实测 2/2 再次崩溃）；可靠规避只有
  “先开别的路由再跳 `/mcp`”，成本高于正常操作。
- **影响范围**：所有安装并启用 `qwenpaw-mcp` 的实例的 `/mcp` 直接入口
  （书签、刷新、外链、地址栏直达）。实测复现率：验收组冷加载 3/3 崩溃；
  含实验组在内的全部有效冷加载 8 次中 7 次崩溃（87.5%），热导航 3/3 干净。
- **相邻风险（静态推理，未在本地执行浏览器验证）**：同一条路由级加载缝隙也
  覆盖 `PawAppAccessGate.tsx:44` / `AppCenter` 的 `loadPawApp` 冷入口，以及
  `usePluginManager.ts:60` 的 `reloadFrontendPlugin`；仓库内另有 7 个插件
  frontend 在渲染期读 host hooks（`plugins/memory/*`、`plugins/harness/*`、
  `plugins/bundle/*`），理论上同缝隙可崩，未逐一实测。
- **可恢复性 / 规避**：无数据损坏；规避＝先访问 `/chat` 等路由待宿主就绪再
  客户端跳转 `/mcp`（实测 3/3 成功）。Reload 无效。

## Evidence Package

- **EXPECTED**：首屏直达 `/mcp` 应渲染 MCP 管理界面（与热导航结果一致）。
- **ACTUAL**：路由内容区显示错误边界 “Something went wrong / An unexpected
  error occurred while rendering this page. / Reload”。
- **版本**：commit `8f61fe4ad877ad3eccddbfcdb68679accc395287`；后端
  `/api/version` = `2.3.1b3`；Vite 6.4.1 dev server；Chromium
  `148.0.7778.96`（playwright-core 驱动，Python playwright 包自带 Node driver，
  未做任何 npm install）。
- **环境**：macOS arm64；隔离实例工作目录
  `/tmp/qwenpaw-e2e-QwenPawQoder-qwen102`；后端 `127.0.0.1:7102`
  （`QWENPAW_AUTH_ENABLED=false`、`QWENPAW_DISABLE_KEYRING=1`、
  `QWENPAW_CORS_ORIGINS=http://127.0.0.1:7103,...`），Console Vite
  `127.0.0.1:7103`；secret 目录经 `provision_secret_dir.py` 搬迁并自检
  `VERIFY_OK`；MCP 插件在该隔离实例内 `POST /api/mcp-plugin/install` 后
  `status=active`、`frontend_entry=frontend/dist/index.js`。
  未触碰 `~/.qwenpaw` 与既有 8003/5175 服务。
- **FIRST_BAD / LAST_GOOD**：未知（未做 bisect；复现已稳定到可定性，且根因由
  反事实实验确认，无需首个坏提交）。
- **TIMELINE**（冷加载 run1，相对 goto 的毫秒数，见
  `evidence/repro-result.json`）：
  - t≈0 `goto /mcp`，domcontentloaded 时 `window.QwenPaw` 尚不存在
    （`probe_early.typeofUseSelectedAgent = "no-host"`）；
  - t≈5348 首个 pageerror：`TypeError: s.host.useSelectedAgent is not a
    function`，栈顶在插件 blob bundle 内、位于 React `renderWithHooks`
    （渲染期，非模块评估期）；此刻采样
    `probe_at_first_error.typeofUseSelectedAgent = "undefined"`，而
    `typeofReact = "object"`、host 已存在但只有 hostExternals 的 9 个键；
  - t≈5412 第二个同栈 pageerror（React 开发模式重试）；
  - settle 采样（≈20s 内）`typeofUseSelectedAgent = "function"`——
    `installHostSdk()` 在崩溃**之后**才跑完，故“晚采样两侧都是 function”
    不能用来证伪时序假设，判别样本是崩溃瞬间的 `undefined`。
  - 热导航组：`/chat` 上条件等待 `useSelectedAgent` 变为 function 成功
    （`host_ready_wait.ok = true`）后才客户端跳转（pushState+popstate，
    同 document），3/3 零 pageerror。
- **CORRELATION**：每次运行独立 browser context；pageerror 栈中的
  `blob:http://127.0.0.1:7103/<uuid>` 即该次运行评估的插件 bundle，与
  `usePluginLoader.ts:125-129` 的 blob import 一一对应。
- **原始证据**：`evidence/repro-result.json`（验收 3+3 全序列）、
  `evidence-experiments/experiments-result.json`（E1/E2）、
  `evidence/vitest-red.log`（回归测试红）、截图见下。

## Reproduction

验收命令（本 run 实测，exit 0）：

```
node docs/bugs/qwen-102-mcp-cold-load/repro-mcp-cold-load.mjs \
  --base-url http://127.0.0.1:7103
```

阈值核对（`summary` 原文摘录）：

```
cold_pageerror_counts: [2, 2, 2]
hot_pageerror_counts:  [0, 0, 0]
cold_typeof_useSelectedAgent_at_first_error: ["undefined","undefined","undefined"]
cold_typeof_useSelectedAgent_late:           ["function","function","function"]
hot_typeof_useSelectedAgent_late:            ["function","function","function"]
cold_first_errors: 3 × "s.host.useSelectedAgent is not a function"
reproduced: true
```

- 冷加载最小步骤：隔离实例（MCP active）→ 全新 context 首屏 `goto /mcp` →
  采集 pageerror 全序列。复现率 3/3（验收组），失败信号为首错
  `TypeError ... useSelectedAgent is not a function` + 错误边界截图。
- 对照组：首屏 `goto /chat` → 条件等待 host hooks 就绪 → 客户端跳转 `/mcp`，
  3/3 零 pageerror。
- 截图：`evidence/cold-1-settled.png`（崩溃）、`evidence/hot-1-settled.png`
  （热导航正常）。同组重复运行的其余帧已裁剪，JSON 中保留文件名记录。
- 环境搭建 caveat（已排除的干扰项）：首次 smoke 因跨域未开 CORS 导致
  `/api/auth/status` 等 `net::ERR_FAILED`、应用根本不启动（0 pageerror 但
  host 永不 install）；给隔离后端开 CORS 后应用正常启动，崩溃随即出现。
  该失败形态与本报告根因无关，已在证据中区分。

## Findings

### Root Cause（已确认，反事实实验支撑）

宿主存在**两条互不排序的插件加载路径**：

1. 启动路径：`PluginContext.tsx:88-95` 先 `installHostSdk()` 再
   `loadAllPlugins()`，但整个 initialize 被推迟到
   `requestIdleCallback`（`PluginContext.tsx:123-125`，无 rIC 时
   `setTimeout 1000`）。
2. 路由级路径：`/mcp` 的宿主页面 `pages/Agent/MCP/useMCPPlugin.ts:64-70`
   在 mount effect 里请求 `/mcp-plugin`，active 且未 mounted 时直接
   `ensureFrontendPlugin("qwenpaw-mcp")` → `usePluginLoader.ts:99-133`
   fetch bundle → blob import → 模块体 `sdk.route.wrap(...)` 注册 wrap →
   registry 通知 → 路由立即渲染被 wrap 的 `MCPManagement`。

路径 2 不等待路径 1 的 install。冷加载时路径 2 在 idle 回调之前完成评估与
首渲染，而 `install.ts:467-476` 是**条件补装**（`if (!host.useSelectedAgent)`），
host 对象虽已由 `hostExternals.ts:263-281` 附着（含 React），hooks 仍缺失；
`plugins/protocol/mcp/frontend/index.tsx:14` 渲染期第一行
`const agent = sdk.host.useSelectedAgent();` 遂抛 TypeError，路由错误边界接管。

**反事实实验 E1**（`experiment-timing.mjs`，不改产品代码）：用
`addInitScript` 钩住 `window.QwenPaw.host` 的赋值，在 hostExternals 附着 host
后立即调用**真实** `installHostSdk()`（`earlyInstall="ok"`），即只消除时序
缺口。结果冷加载 3/3 **零 pageerror** 且页面正常渲染
（`evidence-experiments/early-install-1.png`）。去掉该原因后复现消失 →
满足根因门禁。

### 假设台账

| 假设 | 支持证据 | 反证/缺口 | 验证实验 | 结果 |
|------|----------|-----------|----------|------|
| H1 插件渲染早于 installHostSdk 补装 hooks | 首错栈在 renderWithHooks；崩溃瞬间 typeof=undefined | 晚采样两侧均 function，单看晚采样会误判 | 验收 3+3 + 崩溃瞬间采样 | confirmed |
| H2 纯竞态（应非确定性） | 冷加载首错 t_ms 5348/5420/10558 有波动 | 验收 3/3 全崩 | 8 次有效冷加载 7 崩 1 不崩 | confirmed（是竞态，但冷加载路径结构性偏输：路由 effect 立即发起，install 等 idle） |
| H3 首错其实是更早的别的 pageerror（如 React 缺失） | 二手记录只提整页崩溃 | 全序列仅 2 条同栈 useSelectedAgent 错误；崩溃瞬间 typeofReact=object | 采集完整 pageerror 序列 | rejected |
| H4 模块体 getHost()/React 读取失败 | index.tsx:3-4 模块体读 host | 首错栈在渲染期而非模块评估期 | 栈定位 + E1 | rejected |
| H5 后端/插件不可用导致 | 无 | `/mcp-plugin` active、entry 200、热导航正常 | API 实测 + 对照组 | rejected |
| H6 Reload 可恢复 | 错误边界提供 Reload | — | E2：2/2 点击后再次 2 条 pageerror、边界复现 | rejected（Reload 无效） |

### Contributing Factors（非根因）

- `requestIdleCallback` 推迟 install：dev server 主线程被 Vite transform 占用，
  idle 回调进一步延后，放大冷加载输掉竞态的概率（生产 build 下概率未实测）。
- 条件补装 + 插件渲染期无守卫：host 对象“存在但残缺”的中间态对插件可见。
- 错误边界 Reload 走整页 reload，重新进入同一条冷加载路径，无恢复效果。

### Ruled Out

- 跨域/CORS 配置：只影响本次隔离环境搭建，开启后崩溃依旧，与根因无关。
- 整个 document 卸载：shell 存活，系路由级错误边界（截图）。
- 插件 bundle 损坏/版本不符：`frontend/dist/index.js` 为 git 跟踪产物，
  含 `useSelectedAgent` 调用，热导航下同一 bundle 工作正常。

## Resolution

- **临时规避**：先打开 `/chat` 等路由，待宿主就绪后客户端跳转 `/mcp`；
  不要依赖错误边界 Reload。
- **最小修复边界（留给开发者，本 issue 不改产品代码）**：在
  `usePluginLoader.ts` 的 `executePluginScript`（或 `loadFrontendPlugin` /
  `loadAllPlugins` 公共入口）评估任何 bundle 之前，await 与
  `PluginContext` 共享的同一个 install promise（单一排序门禁），使路由级
  路径与启动路径共用“host SDK 已 install”前置条件；不要把修复放在单个插件
  里加守卫（其余 7 个读 hooks 的插件同缝隙）。是否修、怎么修由人类拍板。
- **数据处理**：无数据损坏，无需存量修复。
- **回滚条件**：修复若引入启动阻塞（install 失败导致插件永不加载），以
  “install 失败仍放行加载并上报 error” 为回滚判据；发布后观测指标＝冷加载
  `/mcp` 的 pageerror 计数与错误边界出现率（可用本 repro 脚本作为探针）。

## Validation

- **原复现**：验收脚本 3/3 冷崩、3/3 热净（见 Reproduction）。
- **回归测试（红，当前提交）**：新增
  `console/src/plugins/usePluginLoader.mcpColdLoad.test.tsx`（只新增文件，
  未改既有测试）。命令与结果：

  ```
  cd console && node node_modules/vitest/vitest.mjs run \
    src/plugins/usePluginLoader.mcpColdLoad.test.tsx
  → Test Files 1 failed (1); Tests 2 failed (2)
  → TypeError: sdk.host.useSelectedAgent is not a function
    （<MCPManagement> 渲染期，与浏览器首错同因）
  → expected 'undefined' to be 'function'（host hooks 未 install）
  ```

  完整输出：`evidence/vitest-red.log`。测试钉住的是**宿主侧排序契约**
  （路由级加载 resolve 后插件必须看到已 install 的 host SDK），与上述最小
  修复边界一致；转绿属后续修复任务。
- **相邻路径**：见 Severity 中的静态推理清单（未逐一浏览器实测）。
- **定点验证边界**：仅运行该单文件 vitest 与 `pre-commit run --files <改动>`；
  未跑全量 build/format/test/tsc。

## Status

root-cause-confirmed（已复现 + 反事实确认；修复未做，回归测试红）。