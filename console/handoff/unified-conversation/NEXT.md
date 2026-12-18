# 恢复执行清单

[交接入口](README.md) · [完整计划及台账](2026-12-10-unified-conversation-implementation-plan.md) · [功能矩阵](2026-12-10-main-chat-feature-parity.md) · [设计与限制](2026-12-10-unified-conversation-architecture-design.md)

负责人已于 2026-12-16 明确恢复开发。以下按恢复后的建议执行顺序排列。每次完成一项，记录工作树版本、前置条件、真实或合成数据、命令、结果、失败与未验项，更新矩阵并在台账续记。不要重复实现已有证据充分的能力。

最新记录见 §654–674。下一条从 §675 续记。§660 证实强持有 Playwright 句柄可造成编辑器残留，原样本仍未定因，自然复现时先抓堆。§661 已定位侧栏浮层每行 133 个监听器，折叠卸载可回收。无需重复长期流、100 次切换或同样的悬停对照。缺真实样本先跳过。FC31 暂停。BUANty 收件箱列表须显式传 agent_id，单传 X-Agent-Id 会混入其他智能体。

- [x] §671–674 已合并 upstream/main 287dde136，合并提交 4070fd43f。不要重复套用合并前备份 1587e59dd。补验三种路径下的中文组合输入、刷新、语音拒绝与迟到响应。系统输入法、实体设备和 Safari 仍待现场验证。

- [x] §666–667 后端基线 84 项通过，补验工具结果序列化、停止回退与轨迹标识截断。
- [x] §668 已确认。§669 B15 按聊天限定前台工具停止并补部分停止提示（cf681bd09）。§670 B14 保留第三方结果与有效耗时（f3fd6fe90）。

- [x] §662–663 两尺寸模拟媒体故障、技能频道排除、插件替换隐藏及恢复。§665 定向回归 23 文件 749 项通过。下文旧待验项按真实场景保留。
- [x] §664–665 复验 B12–15。B14 第三方丢状态时展示待确认，B15 共享 session 下工具取消可跨聊天，均有合成证据。
- [ ] §672 CLI 发现和迁移续聊 6 项通过。仅余 Codex 与 Qoder 的 actual_zip 两项待有现成 ZIP 后复验。不要构建。缺现场样本、实体设备或真实网络的项目继续跳过。

## 1. 从 §623 继续

- [x] 对照 [DefaultBlock](../../src/components/Chat/ToolCards/shared/DefaultBlock.tsx) 和 [MediaPreview](../../src/components/Chat/ToolCards/shared/MediaPreview.tsx) 及同目录测试。复制请求改用作用域失效，定向 ESLint 已无 `copyRequest.current` 清理警告。
- [x] 测连续复制乱序、待处理复制时卸载、流式替换内容、媒体 404 迟到、同 URL 不同媒体类型和同 URL 失败重试。模拟用例验证新内容不误报已复制、卸载后没有复制反馈计时器，键盘预览已有覆盖。
- [x] §629 真实 send_file_to_user 文件卡在两版均通过 TXT 预览和焦点返回验收。同场景前后截图保存在本机，路径见台账。
- [x] 已运行定向测试、ESLint、Prettier、应用类型检查和扩大联合回归。实际页面已展开并收起工具详情，但未保存前后截图证据。

以下命令从仓库根目录进入 console，要求已有匹配 lockfile 的依赖。使用现有本地前端和后端，交接环境为 5176 / 8004，其他工作区以其配置为准。命令仅供恢复后使用。

```sh
cd console
node ./node_modules/vitest/vitest.mjs run --maxWorkers=1 src/components/Chat/ToolCards/shared/DefaultBlock.test.tsx src/components/Chat/ToolCards/shared/MediaPreview.test.tsx
node ./node_modules/eslint/bin/eslint.js src/components/Chat/ToolCards/shared/DefaultBlock.tsx src/components/Chat/ToolCards/shared/DefaultBlock.test.tsx src/components/Chat/ToolCards/shared/MediaPreview.tsx src/components/Chat/ToolCards/shared/MediaPreview.test.tsx
node ./node_modules/prettier/bin/prettier.cjs --check src/components/Chat/ToolCards/shared/DefaultBlock.tsx src/components/Chat/ToolCards/shared/DefaultBlock.test.tsx src/components/Chat/ToolCards/shared/MediaPreview.tsx src/components/Chat/ToolCards/shared/MediaPreview.test.tsx
node ./node_modules/typescript/bin/tsc -p tsconfig.app.json --noEmit
git diff --check main
node ./node_modules/vitest/vitest.mjs run --maxWorkers=1 src/components/Chat/ToolCards src/plugins/hostSdk/install.test.ts src/features/conversation-host/LegacyConversationPage.test.tsx src/pages/ChatNext/ConversationRoute.test.tsx src/features/conversation/components/plugins/ConversationChrome.test.tsx
```

扩大覆盖时按台账 §12 跑原版十文件基线，按 §602 重新枚举变更和未跟踪的测试。若已合并，使用交接基线提交计算差异。不要用旧文件数限制范围。未获授权不运行 `npm run build` 或等效构建，不使用子代理或 Superpowers。

| 已有证据 | 结论与适用范围 |
| --- | --- |
| §602 | 当时 104 文件 2418 项通过，原版基线十文件 287 项通过，覆盖重叠，不相加 |
| §619、§622 | 合成样例检查总折叠、工具键盘操作、表格和长文件名。§622 亮色桌面 1280px、暗色 350px 无横向溢出，只验证到预览回调 |
| §622 | 并发运行十项失败、两个 worker 启动超时。单 worker 复跑 40 文件 716 项通过，原因未完全确定。该轮静态检查通过 |
| §623 | 改动前四项新测试失败，改后两文件 21 项通过。包含 100 次文件探测替换和 100 次大输出复制卸载。未覆盖真实文件服务与长期堆保留 |

恢复后的代码与验证记录见实施计划 §624。真实文件服务、焦点返回和现场截图仍待补验。

## 2. 页面完整性和视觉优先

[功能矩阵](2026-12-10-main-chat-feature-parity.md) 中 FC01–FC30 有 16 项标记通过、14 项待验证。此处按原表汇总，不是当前工作树的重新签收。FC31 单列。恢复后优先在以下待验组补齐证据。

| 待验组 | 需要的场景和通过条件 |
| --- | --- |
| FC02、FC03 | 真实插件模式、技能目录筛选及切换智能体。§602 时只有内置模式，已有建议模拟不能代替真实执行 |
| FC05、FC07、FC10、FC11、FC24 | 中文 IME、Safari、系统拖放、附件重试、麦克风允许与拒绝、触屏及浏览器原生 200% 缩放。候选确认不误发，焦点不丢失 |
| FC06、FC12、FC14、FC15、FC23 | 非空压缩、自动记忆、Advisor 双模型及其他后端、审批归属、工作区和终端、后台任务。验证保存中关闭和失败重试，未获授权不得改业务配置 |
| FC19 | 对话长短混排、表格和代码、图片与视频、音频失败、工具大输出、文件名和下载。答案可读，媒体独立，操作不重复 |
| FC22 | 真实插件组合。Computer Use 有产物证据，OpenUI 曾以源码接入，§602 时缺少 dist/index.js。核对实际安装产物，禁止绕过构建限制 |

- [ ] 以桌面和窄屏、浅色和暗色对照空态、长对话、流式、停止与重试、折叠、上翻、输入增高、长名称、插件替换与隐藏。核对溢出、遮挡、跳动、焦点、抢滚动、时间与操作同步显隐。标注浏览器、尺寸和数据来源。
- 2026-12-17 §630 已补四组视口主题、真实技能切换、长 Markdown、工具折叠、输入增高、流式和停止证据。
- [x] §631 修复并复验技能目录 503 后重试失焦。四组桌面浏览器场景均保留草稿和焦点，建议恢复到 28 项。另验触摸模拟、长附件名、消息时间与操作显隐。
- [ ] 继续补真实插件模式与替换隐藏、频道排除、分页加载、消息失败重试和实体触屏。四个插件入口加载成功不能证明替换与隐藏行为。
- [x] §632 模拟跨页后两种视口锚点位移均小于 0.4px。400 手动重发保留原文，503 恢复连接未重发正文。
- [x] §633 真实六轮对话在三个视口完成分页、锚点与回底验证。
- [x] §634 修复 §632 内置发送按钮重发失败后失焦，桌面与窄屏浅深色复验通过。
- [x] §635 模拟首次失败和断流，真实重发、恢复及刷新后三轮无重复。
- [x] §636 修复恢复连接后失焦，复验草稿、主动移焦和无重复发送。
- [x] §637 浏览器中止请求后执行中接回真实流，644 无重复发送。两版空闲双向切换、刷新记忆、新版执行中拒绝切换已验证。
- [ ] 仍缺真实网络中断证据。
- 2026-12-16 初步只读观察已打开的本机 Chrome / `localhost:5173` 浅色页面，见实施计划 §625。DevTools iPhone 16 Pro Max 模拟为 440×956，属于模拟视口。未保存截图文件；暗色及列出的交互状态均未完成验收。Console 有 runtime-status 503 和 ChatActionGroup 错误栈，原因待查。
- 继续验收时 Chrome 焦点在多个窗口间变化，旧 AX 索引误开了一个 QQ 邀请新标签，已立即关闭，未登录、加入或提交信息。详见 §626。焦点稳定前暂停会话切换操作。
- 2026-12-17 已在明确的 QwenPaw 回归会话检查长 Markdown、展开工具步骤、返回最新消息，以及历史附件预览关闭/键盘 Escape 的焦点返回，见 §627。它不是 §623 所需的工具输出文件卡。截图未落盘，暗色和其他交互矩阵仍待验。
- 同一会话在 440×956 模拟视口中长内容可换行，未见页面级横向滚动条；DevTools 的 dark media 模拟没有让应用切换暗色。Console 记录 chat resolve 404 和 ApprovalLevelToggle 错误栈。已回到原“查询红手印公司信息”会话，详见 §628。
- [ ] 复核子智能体和收件箱只读轨迹。§602 本地样本为空，勿通过会标记已读的入口证明只读。验证无发送、停止、配置写入和已读变更。B07 的服务端读取维护副作用另记。
- [x] §638 原版执行中、新版发送在途拒绝切换，状态未知二次核对，真实共享 sessionId 下新版合成历史与草稿隔离。
- [x] §639 同 sessionId、同频道、不同 userId 与 chatId 的真实非空历史在两版均通过切换及刷新验证。
- [x] §641 修复 §640 的重复三元组歧义。历史、发送、重连、停止返回 409，未迁移或合并历史记录。
- 设计 C12 已排除新增草稿持久化。侧栏回调残留仅有静态风险证据，见 §620，暂不重写或改原版初始化器。

## 3. 六项横向核查

按 [§615](2026-12-10-unified-conversation-implementation-plan.md#L6726) 逐项记录已解决、实际缺陷、需补测与理论风险。

- [ ] **SDK 隔离**。§620–622 已隔离所查运行时路径。historyMessageWindowStore、sessionApi、turnUsage、sessionListStore 仍有类型依赖。验证插件初始化及卡片实际展开，保留原版 SDK，不把导入扫描当作卸载后编译证明。
- [ ] **统一提交**。记录 Composer、插件、欢迎页、消息操作的准入、身份、参数、状态查询、派发和结算。慢插件期间 idle 变 running、重复点击或离开后，同一意图至多派发一次。保留必要异步复核。
- [ ] **Steer**。复用 §616–617。已知 A 结束且 B 启动时不得改投 B，不降级普通发送，正文、引用和附件保留。覆盖初始未知、失败及派发后断线。
- [ ] **职责边界**。检查 ActiveConversation、activation、conversation、execution 是否重复持有状态。以相同意图跨入口行为为依据，避免为拆分新增抽象。
- [ ] **流式计算**。按 §542、§615 分开测历史合并、工具投影、导航、时间线计算与 React 提交。先取 Profile，再决定是否优化。此项不恢复 FC31。
- [ ] **长期稳定性**。建议模拟持续流式 30 分钟、切换 100 次、断线恢复 20 次、附件预览及移除 100 次。记录预热、峰值和静置后的 Runtime、订阅、连接、reader、定时器、缓存、Blob URL 和堆保留路径。确认无迟到写入、重复发送或误停。

## 4. 发布门槛与明确限制

- [ ] 核对设计 B01–B15。尤其关注 B08/B09/B10 的审批、任务与轨迹关联，B14、B15 的真实插件与跨智能体复验（§669–670 已完成合成验证）。前端不能保证后端按 chatId 精确隔离所有操作。确需后端变更先登记复现、影响、前端为何无法解决及最小方案，另行确认。
- [ ] **FC31 保持暂停**。恢复须另获明确指令。目标为点击已有会话或刷新后真实历史正文可读 ≤ 1,000 ms，输入就绪单独计时。已有超时样本，B11 根因未确认，不能用骨架屏或绕开身份校验达标。
- [ ] 按当前提交范围完成 `paw-code-review`、阻塞项复验、main 保留清单和真实场景签收。只有全部门槛通过或已有明确范围裁决，才将首次默认值改为 next，并复验已有用户偏好和原版回切。
