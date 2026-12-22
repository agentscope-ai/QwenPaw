# 统一对话改造实施计划与执行台账

日期：2026-12-10。设计依据：v2.4 与 main 功能保留清单 FC01–FC30。
开发分支：feat/unified-conversation-ui；起点 main / 3585145b0d047d50e2d23c985c94d006fc5ae86f。
交接状态（2026-12-16）：开发暂停，§623 尚未收尾，恢复顺序见 [交接说明](README.md)。暂停前实施与验收中；新版核心、页面、输入区、只读查看器及版本宿主已接入。FC 全量对照、真实插件/轨迹与性能验收仍有缺口，默认新版切换门槛尚未满足。详细证据以各阶段台账为准，未勾选总项不能视为全部未实现。
Goal：保留 main 当前对话功能，在独立新版页面实现统一前端核心和只读查看器，空闲时可切回原版。
Architecture：新版实体/提交/连接集中管理，受控展示；只读接口独立；原新版不传递消息、输入、附件或未决记录。
Tech Stack：现有 React 18、TypeScript、Zustand、Lexical、Vitest；沿用现有 API 和 SSE，依赖版本以实施时 package/lock 为准，不因方案升级依赖。
Global constraints：只改前端；原版业务实现保留；必要原版接入点先单独确认；不改后端/持久格式、不新增兼容层、不跑 npm run build/全量格式化、不使用 subagent、不新增服务进程。Python 如有必要使用 qwenpaw-codex，但本期没有后端任务。跨平台路径语义保留，文件定位不拼系统分隔符猜测。

## 当前收口门槛（2026-12-16，§622 后）

以下是剩余工作入口，不替代各 FC 的完整契约，也不授权缩减范围。

六项横向架构核查与补验见 §615，沿用既有实施顺序。

| 剩余项                                              | 当前证据与缺口                                                                                                                                                                                                   | 下一步所需条件                                                                                                  |
| --------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| 历史首屏 FC31                                       | 已并行读取历史/状态，历史独立发布；编辑器/富渲染降级回归通过。真实样本仍有 >1 秒，完整矩阵未通过                                                                                                                 | 按用户要求暂停性能优化，优先整页功能与视觉；恢复时不能绕过身份/鉴权。B11 的请求等待来源未确定，不据此要求改后端 |
| 输入区插件替换范围                                  | 已按 §284 实施发送、停止与模型入口展示替换，状态由宿主持有。§300、§305 复核配置重试、长标签、空入口和失败回退，§445 补齐 PawApp 展示入口                                                                         | 真实外部插件组合仍按 FC22 另验，不以临时插件代替                                                                |
| 实际插件模式/技能 FC02、FC03                        | /loops 当前真实模式均 builtin；临时前端建议不能冒充后端插件模式。§321–322 受控目录和键盘复验通过，当前两个可用原生智能体的实际技能目录都为空。§381 已用仓库 OMP 注册目录离线验证，专用 Agent/技能验证条件见 §198 | 可用的实际插件模式及获准的隔离 Agent/技能数据；不改现有业务 Agent                                               |
| 实际插件组合 FC22                                   | Computer Use 仓库产物已在新版合成请求中实测（§299）；§337、§445 OpenUI 源码接入 ChatNext、与 Computer Use 产物共存验证通过，OpenUI manifest 所需 dist/index.js 缺失                                              | 真实安装产物及相应授权；不以其他构建命令绕过禁止 build 的约束                                                   |
| 原生输入/设备 FC05、FC07、FC10、FC11、FC24          | 已有自动化与部分实页证据；原生 IME/Safari、设备权限、系统拖放、真实 200% 缩放未全覆盖                                                                                                                            | 对应浏览器/设备或人工验收条件；不能将脚本事件、DPR 或 CSS 缩放冒充原生验证                                      |
| 模型/审批/任务与副作用 FC06、FC12、FC14、FC15、FC23 | 非空压缩与自动记忆、Advisor 双模型、B08 审批鉴权、文件终端、B09 后台任务仍有实际场景缺口                                                                                                                         | 对应可用配置与受控数据；不临时扩大后端功能或改变业务配置                                                        |
| 富内容 FC19、整体 T08                               | 富内容已有功能证据（§317、§319–320 含宽内容、独立媒体、插件回退和下载）；长复杂消息性能、完整未提交工作区评审及全部 FC 收口仍未完成                                                                              | 按实际缺口完成验证后才能首次默认 next；原版回切不豁免缺失                                                       |

§283 时源代码核对：activation.start 同时调用 read.refresh 与 refreshStatus；historyWindow 在 readPage 返回后 publish，不等待状态或恢复。路由的 canonical 归属解析是必要边界，不能用侧栏缓存直接取代。此前 §281、§282、§283 分别只补动作生命周期、静态作用域和连续 Tab 证据，不构成整体完成。

## 1. 执行规则

- 任务状态为待核对/可实施/实施中/待验收/完成/等待决定。计划列出不代表代码已完成。
- 每项先核对已有测试和公共消费者，保留必要行为回归，最小实现后运行定向检查。
- 不用测试数量代替功能验收；FC 项是公开能力保留门槛。
- 不创建自动派发线程，不使用 subagent。依赖图仅表达先后顺序，按单代理推进。
- 原版可回切不豁免新版功能缺失；只有全部本期 FC 验收后默认新版。
- 不以业务主干正在运行作为测试数据；需要真实请求时使用受控测试会话。
- 完成一个阶段后报告证据和限制；Goal 仅在明确启用时用于已批准阶段，不代替决策。
- 本计划不授权 commit/push/PR 或外发消息。本轮文档放既有本地文档目录，不污染仓库根目录。

## 2. 任务依赖

T00 契约核对 → T01 领域与只读接入 → T02 viewer/消息渲染
T01 → T03 提交/执行核心 → T04 输入编辑与触发器
T02 + T04 → T05 新版完整页面
T00 的 F03 决策 + T03 + T05 → T06 版本宿主
T02/T04/T05 的插件验证贯穿 T07；不能等 T06 完成才接触实际插件。
T05 + T06 + T07 → T08 综合验收与默认切换。

每项可再按行为切片提交，不建设所有接口后才首次验证。T01/T02 不必等待 F03 的原版变更许可；T06 必须等待该决定。

## 3. T00：契约核对与方案收口

Goal：把仍待验证的事实与真正需要用户决定的项目分开。
Architecture：先核对现有入口和 wire 数据，不新增后端能力。
Files/modules：Chat/index.tsx、ChatRouteGate.tsx、sessionSwitchStore.ts、chatRunLifecycle.ts、chatHistoryRefresh.ts、sessionApi、插件 registry/hostSdk、RichFileReferenceInput。
Key interfaces：操作许可、状态查询、历史身份、输入/插件契约。
Checklist：

- [x] 当前 main 基线及干净工作区核对。
- [x] 创建开发分支。
- [x] 常规 beforeSubmit、插件提交、压缩命令、恢复和停止入口静态盘点。
- [x] 确认 sessionSwitchStore 不能直接视为版本切换的完整原子门禁。
- [ ] 核对原版在途操作能否通过公开入口完整观测，落实 F03 决策。
- [x] 核对实际插件消费者，按公开契约和 SDK 私有依赖分类。 见 §469。
- [x] 核对 FC26 时间字段，区分执行时间、消息时间与工具时间。 见 §567。
- [ ] 完成 R2/R3 状态规则、B03 收敛证据和只读请求副作用核对。
      Verification：只读源码与夹具核查；每项记录生产者/消费者/失败语义。不运行服务探测来猜行为。
      Exit：没有把未提供字段写成已支持能力；未知项有明确登记，受其影响的任务不提前标可实施。

### R2 推荐闭合方向（未视为用户批准的新规则）

接收状态 accepted 不倒退为 unknown；另建 executionTracking=active/settled/unresolved。
先使用可靠终态/历史对应记录对账。若只剩最新 idle 观察而无法确认对应终态，明确其不是精确完成证明。
建议将这种 tracking unresolved 纳入与 unknown 等价的显式放弃跟踪入口，但保持“不自动重发、不声称执行成功、无在途操作、重新查询 idle”的限制。这涉及门禁口径，应单独确认；不得用固定超时暗中放行。

### R3 推荐闭合方向（按代码契约验证）

creationOutcome 独立于 submit：not-started/in-flight/confirmed/unknown。
当前代码先等待 create 返回 chat.id 才发布会话；新版明确只有 confirmed 后才允许 send。
仅创建结果未知且能证明未派发执行请求时，可提供显式放弃本地创建跟踪，说明可能留下空会话；不要求查询未知 chatId，不自动再次创建。若无法证明未发送，则按提交未知处理。实际后端复合创建路径需逐一排除，不把此规则泛化。

## 4. T01：领域模型与只读数据接入

Goal：从现有历史接口构造可独立使用的消息与轨迹投影。
Architecture：normalize → entity store → selectors；读取不构造执行控制器。
Files/modules（建议新增）：features/conversation/domain、transport/history、runtime/history、react/read。
Key interfaces：ConversationRef、MessageRecord、ContentBlock、ReadOnlyConversationSource、HistoryWindow。
Checklist（前端行为证据见 §462，服务端限制见 B07）：

- [x] 可靠服务器 ID 与本地 key 分开，scope 按 chatId/agent。
- [x] 复用当前历史碎片/分页语义，明确 snapshot/cursor 覆盖边界。
- [x] 加载失败、目标不存在、迟到响应和取消有明确结果。
- [x] 未知扩展块保留可读 fallback。
      Verification：新增必要领域/历史行为用例；复用 sessionApi 与 chatHistoryRefresh 夹具，不能把 SDK Bubble 作为新公共模型。
      Exit：无发送/恢复/停止接口；同 sessionId 不同 chatId 不混淆；局部页不覆盖全实体。
      FC：16、18、19、25；只读公共基础。

## 5. T02：只读 viewer、折叠、耗时与 actions

Goal：先证明核心可脱离主页面使用，并验证真实插件 renderer。
Architecture：受控 Timeline/ContentBlock/Trace；只读 source，无完整 runtime 命令。
Files/modules：features/conversation/components、react/view；参考 HostBubbles、HistoryMessageWindow、ToolCards。
Key interfaces：ExecutionViewer、TimelineHandle、MessageActionContext、TimingProjection。
Checklist（前端证据见 §422、§463、§465，真实数据和设备验收仍归 T08）：

- [x] 明确 target，缺子执行关系不伪造；历史刷新不调用 reconnect 执行入口。
- [x] 折叠状态、锚点、流更新不重置手动选择。
- [x] 折叠摘要显示可靠耗时；文本不显示耗时；缺失时间不编造。
- [x] 复制完整可用消息、hover/focus/触屏显示；只读不提供 fork。 见 FC20、FC27、§585–587。
- [x] 至少核对一个实际工具/卡片插件的 Context 依赖，不能只写替身验证。
      Verification：渲染与键盘测试、读取请求断言；实际插件集成证据；时间/并发工具/历史缺字段用例。
      Exit：不存在副作用命令注入；已明确支持的显示路径可在独立宿主运行。
      FC：18–20、26、27，及 viewer 相关部分。

## 6. T03：提交、运行观察、恢复与消息收敛

Goal：新版统一拥有执行相关前端状态，严格遵循现有协议。
Architecture：SubmissionCoordinator、RunObservation、ConnectionController、单一合并入口。
Files/modules：features/conversation/runtime、transport/live；复用纯 stream/usage 工具时核对 SDK 依赖。
Key interfaces：submit/steer/stopConversation/refresh；LocalActivitySnapshot；冻结 scope/context。
Checklist（前端逻辑及受控传输见 §466，真实恢复仍归 T08）：

- [x] create 与 send 分离，unknown 不自动重发。
- [x] 接收结果与执行跟踪分离；R2 的未确认部分不得默认放行。见 §568，未采用扩大放弃范围的提议。
- [x] 断线/回放、已知事件去重、可靠身份收敛与不确定内容保留。
- [x] 状态、连接与 loading 分开，后台执行不等于当前连接存活。
- [x] 所有命令进入在途管理与许可检查，包含快捷命令和插件提交。见 §473–474、§594，限新版宿主管理的命令。
      Verification：夹具测试再用受控真实后端会话验证现有接口；R2/R3、B03 场景必须有结果。
      Exit：没有 SDK 第二份消息所有者；任何降级都记录实际原因。
      FC：6、13、17、18、21、22。

## 7. T04：独立 Composer 与完整输入能力

Goal：新输入区保留 main 当前能力并实现触发器/引用胶囊要求。
Architecture：Editor + trigger provider + attachment tray + submission intent；编辑不等于持久化。
Files/modules：features/conversation/components/composer；参考 RichFileReferenceInput、LongTextPaste、slashKeyboardUtils、loopSlashSuggestions、WhisperSpeechButton。
Key interfaces：ComposerTrigger、ComposerReference、编辑事务、现有 wire serializer。
Checklist（引用和提交行为见 §467，原生输入与设备另验）：

- [x] / 的全部动态来源和命令冲突规则；@ 文件引用及可支持扩展。前端来源与规则见 §381、§399、§433、§453、§599。FC02、03 实装目录和执行未关闭。
- [ ] IME、Tab、上下键、参数编辑与历史召回不冲突。
- [x] 胶囊查看、编辑、替换、删除、撤销重做；发送后只读。
- [ ] 长文本/引用/附件/语音、模型与思考、审批级别、工作目录配置。
- [x] 冻结提交内容，迟到确认不清空后来编辑。
      Verification：扩展或复用当前输入夹具，新组件必要行为测试；Windows 路径、空格、行号、胶囊粘贴和失效资源。
      Exit：不是仅纯文本能发；FC01–FC15 逐项有验收证据，未接入项明示。
      FC：1–15、28–30。

## 8. T05：完整新版主聊天

Goal：将新核心、展示、输入和 main 周边能力组装为独立 ChatNext。
Architecture：页只做路由/scope/组件组合，不回收业务状态所有权。
Files/modules：pages/ChatNext；复用 files-workspace、project-directory、terminal、thinking 等实际模块。
Key interfaces：页面 scope、onReady、消息 actions、hostSdk 的当前实现绑定。
Checklist：

- [x] route resolve/404/agent 切换与当前会话意图协调。见 FC16、§208–216、§595。
- [ ] 工具、产物、usage、fallback、fork、欢迎、任务和审批入口。
- [ ] 多后端能力判断，条件禁用保留；关闭的普通队列不启用。
- [x] 复制/分叉实际作用目标可靠，不依赖当前可见数组位置。 见 §142–143、§259、§472。
- [x] 清理监听器/URL/连接，无全局重复 handler。见 §542、§596–597，限新版页面自身管理的资源。
      Verification：功能附表全部主聊天项目对照原版；ChatPage.coverage 场景不作为简单复制代码的理由。
      Exit：独立路由视图可验收；尚未启用默认新版。
      FC：全表已存在功能的主页面组合。

## 9. T06：空闲版本切换与偏好

Goal：原新版互斥挂载，只在允许状态切换，默认和记忆符合方案。
Architecture：VersionHost 只拥有 preference/checking/mounting，不持有业务数据。
Files/modules：features/conversation-host、实际路由入口；原版最小接入见 F03 专项提案，未批准不改。
Key interfaces：acquireSwitchPermit、LocalActivitySnapshot、onReady，独立版本偏好 key。
Checklist：

- [x] 两方向执行中禁止；prepare/send/steer/stop/recovery 在途阻止。
- [x] 冻结后复查本地和后端状态；来源 scope 变化废弃检查。
- [x] unknown/accepted unresolved 的退出遵循已确认规则。 见 §464、§568–569、§587。
- [x] 输入/附件仅丢弃提示，上传先结束/取消，不转移。 见 §237、§464、§587。
- [x] 挂载失败提供外层入口；偏好成功后保存，跨标签不热切执行页。
      前端宿主与受控传输证据见 §464。真实跨页恢复仍归 T08，未在此勾选。
      Verification：竞态、直接快捷命令、插件、恢复、连续点击、初始化失败和偏好失败；原版既有测试回归。
      Exit：没有数据交接层；用户已批准的必要接入不超范围。
      FC：16、17、22、24。

## 10. T07：插件、主题与兼容矩阵收口

Goal：现有插件尽量直接用，但结论可核验。
Architecture：共用 registry，按实现消费；不模拟全 SDK Context。
Files/modules：plugins/registry/hostSdk 的已有公共接口、新版消费层。
Key interfaces：actions/requestActions、cards、tool/approval renderer、payloadTransforms、suggestions。
Checklist：

- [x] 每类至少标出实际消费者及公共/私有依赖，P0/P1 即开始核对。 见 §469。
- [x] renderer/fallback/dispose、排序和冲突不被无说明改变。公开展示接口规则见 §284、§469–470、§504、§524、§598，实际插件安装组合另验。
- [x] 临时转换不污染 canonical 实体；只读不注入副作用命令。 见 §567。
- [x] 版本/主题偏好分离；无不存在的 UI Suite 复活任务。 见 §469。
      Verification：现有 registry/hostSdk 测试 + 有代表性实际插件；无法兼容的逐项登记，不擅自削减。
      Exit：FC 插件项逐项可用/需决定，不能用“支持插件”统称。
      FC：4、9、14、19、20、22、24、25、28。

## 11. T08：综合验收、评审与默认新版

Goal：证据支持“当前功能不缺失”，且原版可回切。
Architecture：不增加新功能，只关闭已有验收缺口。
Files/modules：功能附表、定向测试、必要回归、运行配置。
Checklist：

- [x] FC01–FC30 每项关联实现、用例、结果或已批准范围决定。 见 §455，仅完成证据关联。
- [x] main 原版聊天、工具卡片及插件自动化回归。见 §462。
- [ ] 只读无副作用、两版切换和真实恢复验证。保留 B07 服务端副作用限制。
- [ ] 长历史/流式渲染性能、资源释放和键盘/触屏检查。
- [ ] paw-code-review 对实际变更做评审并关闭阻塞问题。
- [ ] 验收完成后首次默认 next；用户选择持久记忆。
      Verification：按改动选择定向检查，不 npm run build。未测/失败项目如实列出。
      Exit：只要当前已启用功能缺失且未获范围变更决定，就不能以“默认新版已交付”结束。

## 12. 定向验证命令与结果记录

以下命令列出基线范围。§576 联合回归已覆盖这十个文件。
cwd=console

- 原版门禁：node --max-old-space-size=4096 ./node_modules/vitest/vitest.mjs run src/stores/sessionSwitchStore.test.ts src/pages/Chat/ChatRouteGate.test.tsx src/pages/Chat/ChatPage.coverage.test.tsx
- 历史/执行：node --max-old-space-size=4096 ./node_modules/vitest/vitest.mjs run src/pages/Chat/chatHistoryRefresh.test.ts src/pages/Chat/chatRunLifecycle.test.ts src/pages/Chat/sdkSessionLifecycle.integration.test.tsx
- 输入/插件：node --max-old-space-size=4096 ./node_modules/vitest/vitest.mjs run src/pages/Chat/loopSlashSuggestions.test.ts src/pages/Chat/slashKeyboardUtils.test.ts src/pages/Chat/RichFileReferenceInput.test.tsx src/pages/Chat/pluginSubmission.test.ts

新增模块的测试路径在相应任务实际创建后写入台账；不能执行空 glob 后当作验证成功。
每项阈值：针对该变更的必要用例全部通过、无掩盖核心行为的 skip；实际插件/后端验证单独记录。类型检查按项目配置执行无 emit 检查，不能借此调用 build。

## 13. 已核对的原版门禁接入提案（已批准）

证据：

- sessionSwitchStore.canSubmit 只反映会话切换 intent/version，不统计 prepare/send/stop/resume 的全部在途。
- Chat/index.tsx:5033/5085 的 beforeSubmit 已检查会话门禁；插件入口 :2880/:2915 另行检查。
- :3305 的 handleCompactCommand 直接 execution.execute，恢复 :2330、停止 :2170 也是独立路径。
- 因此只在外层禁用输入框或复用 canSubmit 无法证明检查期间不会产生新副作用。

建议最小改动范围（不涉及消息模型/renderer/后端）：

1. 新增独立 activity/permit 模块，仅记录 scope、操作类型、在途计数和冻结许可，不保存消息/附件/提交内容。
2. 原版 index.tsx 在实际 prepare/submit、直接执行命令、stop、resume 入口连接同一许可；异步操作在 try/finally 中结束在途标记。不能将整个后端执行时长误当作一个永不结束的本地 HTTP 请求。
3. 原版通过一个生命周期注册提供已有 loading/执行观察及必要未发送内容/本地任务的阻塞摘要；不导出业务数据。状态来源逐项复用已有 refs，不另造第二份消息状态。
4. 新版实现相同窄契约；VersionHost 在许可内读取 fresh status，失败/取消释放许可。和 sessionSwitch intent 冲突时拒绝版本切换，不借用 targetId 制造假会话切换。
5. ChatRouteGate/路由入口增加版本分派，保留原有归属解析和错误路径。选中新版不应继续执行原版 SDK 专用注册。
6. 仅对上述入口添加回归证据，不修改原版视觉、工具行为、输入编辑器或删除 SDK。

权限记录：用户已明确回复“允许”，授权上述原版最小门禁接入。许可不扩展到原版消息/渲染/编辑器重构或后端修改。

## 14. 本轮实际进展

- [x] main 与工作区核对。
- [x] 开发分支 feat/unified-conversation-ui 已创建。
- [x] 建立 T00–T08 任务、依赖、FC 映射及验收。
- [x] 形成 F03 最小原版接入提案。
- [x] F03 最小接入改动已获用户明确许可。
- [ ] R2 推荐规则取得确认；R3/B03/插件/时间字段完成核验。
- [ ] 产品代码实现、测试与评审。

本轮技能应用：paw-requirement-dialogue 的 Architectural 分档、约束与计划交接骨架。当前为本地单代理工作，不执行 Multica issue、commit/push 或任务派发步骤。

## 15. 开发进展：首个门禁切片

已新增 features/conversation-host/activityGate.ts 及行为测试；接入原版 beforeSubmit、fetch、插件 prepare、create、cancel/reconnect 与 detached stop，快捷入口增加冻结检查。原版消息与渲染逻辑保持。

该模块只解决本地操作互斥和在途跟踪；tryFreeze 不表示后端 idle，不允许直接作为完整版本切换决策。VersionHost、运行观察接入、未决状态门禁及用户丢弃输入提示尚未实现。R2/R3 仍待收口。当前阶段状态为实施中，不是整体 T06 完成。

验证记录：门禁/原版页面/会话 API/SDK 生命周期定向测试 4 文件 295 项通过；补入插件准备阶段后，门禁/原版页面/插件提交复验 3 文件 162 项通过（与前轮重叠，不累计宣称独立测试数量）。最终 TypeScript --noEmit 通过，定向格式检查通过，git diff --check 通过。测试环境输出 getComputedStyle pseudo-elements 未实现提示，未导致失败。未运行 npm run build，未 commit/push。

## 16. 开发进展：空闲切换检查

- [x] 新增 prepareVersionSwitch：先冻结操作入口，再读取本地阻塞摘要及后端状态；返回由宿主持有和释放的许可。
- [x] 丢弃确认之后重新核对输入修订及后端状态；等待期间产生的新输入不沿用旧确认。
- [x] 状态失败、取消、路由失效均不放行；即使传输忽略 abort，也解除本地冻结。迟到结果不释放后续检查的许可。
- [x] 已就绪许可在所有者取消时失效；空 chatId 只跳过不存在的后端查询，不绕过本地未决阻塞。
- [ ] 将真实运行、上传、录音、附件编辑、会话切换及未发送内容状态接入 readLocal。
- [ ] 宿主在 scope 变化、卸载和取消时 abort 检查，在替换页面前同步检查 permit.isCurrent；挂载流程结束释放许可。
- [ ] 接入真实丢弃提示、偏好和新旧页面互斥挂载。当前没有开放产品切换入口。

unknown 显式放弃跟踪流程尚未接入；本切片保守阻止 unresolved-submission，不代表取消方案中的退出要求。R2/R3 的状态细分继续登记，不能把这个临时阻塞规则当作最终验收。

### 历史读取入口核对

- console/src/api/modules/chat.ts 的 getChat/getChatMessages 均可显式传 agentId 与 AbortSignal；新版请求必须冻结 agent/chat 归属，不能依赖随后变化的全局选择。
- src/qwenpaw/app/chats/api.py 的 messages 路由通过 wait_for_migration 显式触发 ensure_legacy_migrated。只读查看器不自动启用该选项；后台内部投影等副作用仍需继续核对，不能宣称所有 GET 都完全无写入。
- transcript_paging.py 投影保留 original_id、qwenpaw_transcript_position 与 qwenpaw_history_fragment；同一消息可能跨页且文本/序列化内容被拆片。消息身份与片段覆盖范围必须分开，不能仅用 messageId 覆盖或文本相似度去重。
- 当前原版 sessionApi 的碎片合并和 SDK 转换在同一有全局 store 副作用的模块内；新版不得直接导入该单例来复用转换。下一阶段先核对可独立提取的纯函数及既有测试，避免复制一套碎片算法。

本切片验证：conversation-host、ChatPage.coverage、sessionApi、pluginSubmission、sdkSessionLifecycle 共 6 个文件、318 项测试通过；TypeScript --noEmit、两份新增切换检查文件的 Prettier 检查及 git diff --check 通过。测试仍有 jsdom getComputedStyle pseudo-elements 提示，未导致失败。未运行 build，未提交或推送。

## 17. Goal 持续开发：T01/T02 首个可测试切片

用户已要求启动合适模式并按完整计划开发。本次启用 Goal 持续推进，仍单代理，不使用 Superpowers，不 commit/push，不运行 build；整体目标保持 active。

- [x] 将原版历史位置读取、碎片拼接原样提取到 features/conversation/domain/historyFragments.ts；原版从共享纯模块导入，保留原有行为测试。
- [x] 新版 HistoryRecord 持有 SDK 无关的后端 envelope；agent/chat 参与身份命名空间，无可靠 ID 时仅生成请求内局部键，不按文本去重。
- [x] 新版独立历史窗口：固定请求归属、取消/迟到隔离、失败保留窗口、按 opaque cursor 读取、拒绝不同 snapshot 拼接、刷新替换当前窗口。
- [x] 处理跨页相邻碎片、缺口后续补齐、覆盖片段与重复页；合并时保留已展示记录的 key。
- [x] 受控 ExecutionViewer 不接收发送/停止/恢复命令；文本 Markdown、未知块保留可读 JSON、轨迹折叠和显式耗时展示已有测试；展开状态不随同 key 更新重置。
- [ ] 实体与多个 view 的共享、窗口容量/定位/较新页返回、live 收敛仍未完成，因此 T01 尚不整体验收。
- [ ] ExecutionViewer 目前是独立展示基础，还未接入子智能体/收件箱，未完成所有媒体、actions、插件卡片、执行分组和可靠时间适配，因此 T02/FC26 不能标完成。

### 提前核对的插件与时间约束

1. ToolCards/shared/ToolCardShell.tsx 内部调用 useToolCallControl，包含 offload/kill 控制；只读 viewer 不能无条件复用整张卡片或注入运行会话上下文。需分清纯展示与有副作用的交互。
2. plugins/bundle/cloudpaw/ui/src/index.ts 的 ProposalChoiceRender 等实际工具插件消费 data.content（旧工具展示参数）；其 A2A 还有 data-message-id/DOM 扫描和 SSE 订阅，部分交互直接请求 /interaction。公开 registry 注册成功不等于新版或只读查看器自动兼容，需要分别验证 props 和页面依赖。
3. transcript_paging.py 的 metadata.finished_at 取 message_finished_at 或 turn_finished_at；不能直接将所有消息的 timestamp/finished_at 差值命名为单次工具耗时。viewer 只显示有来源标识的显式 timing；缺少可靠时间不编造，历史时间适配仍待完成。
4. history_store.py 的 snapshot 编码 snapshot_turn_seq/snapshot_event_seq，before cursor 保持其水位。前端只比较 token，不解析为实时 SSE 游标。

验证：新增历史/传输/查看器与原版 sessionApi 定向检查 6 文件 125 项通过（包含 conversation-host 路径匹配结果）；TypeScript --noEmit 通过。之后增加 snapshot 不一致与稳定 key/重复片段回归，结果另记。原版未迁移到新模型，新版入口尚未开放。

补充验证：snapshot 不一致、稳定 key、重复片段及查看器用例定向复验 2 文件 11 项通过；git diff --check 通过。整体 Goal 仍 active，下一阶段继续 T03 与 T01 收敛。

## 18. T03：独立执行协调与 SSE 接入

上一 Goal 轮为有效进展：新增历史窗口与独立查看器并完成针对性验证。本轮继续推进执行核心，未缩小整体目标。

- [x] 新版 ConversationSession 显式区分 chatId 与 runtimeSessionId/userId/channel；发送/恢复和停止/状态查询各用现有协议规定的身份。
- [x] 新版 execution transport 独立使用现有 /console/chat、materialized_replay、stop 和 status；不修改后端、不将 chatId 冒充 session_id。
- [x] 执行协调器冻结 scope 和输入，提交前核对 fresh idle；准备/提交/已接收/拒绝/未知与连接、跟踪状态分离；并发提交和版本冻结均有集中门禁。
- [x] 已接收后断线保持 accepted + unresolved；网络未知不因 idle 自动清除、不自动重发。纯预检查失败明确未派发。
- [x] 停止准备中的提交阻止后续派发；请求已派发时等待响应阶段结束再发送 stop，避免 stop 抢在新运行创建之前。stop 回执不冒充精确执行终态。
- [x] 卸载只 abort 本地连接，不主动停止后端执行；迟到响应不调用流消费者。
- [x] SSE reader 独立处理 UTF-8、CRLF、跨块及多行 data、尾部 usage；EOF/[DONE]/message completed 不当成 response 终态，reconnect_required 要求对账。
- [ ] 流事件归并、历史身份对账、create/steer、配置与插件提交管线、真实后端受控会话验证尚未完成，T03 不整体验收。
- [ ] accepted + unresolved 的显式放弃跟踪规则已发出单个确认问题；等待用户答复期间继续其他模块，不擅自放行。

### 后端限制登记：发送归属仍按运行元组

证据：src/qwenpaw/app/routers/console.py 的 post_console_chat 使用 console_channel.resolve_session_id 后调用 chat_manager.get_or_create_chat(session_id, sender_id, channel_id)。reconnect 也复用该路径；状态和 stop 使用 ChatSpec.id。
影响：前端模型可完全按 chatId 隔离，但如果同一 agent 下同一运行元组真实对应多个 ChatSpec，现有发送/恢复协议不能由前端指定其中某个 chatId。尚未证明生产数据存在该冲突，不能声称已解决或必须改后端。
登记方案（未实施）：若验证发现实际冲突且必须精准定位，后端可增加显式 chat_id 参数并校验 agent/归属/运行元组，缺省保留现有行为；前端只在已支持时使用该能力。当前不添加兼容层、不改接口，继续核对唯一性保证。

验证：独立执行/transport/SSE 初次联合检查 3 文件 19 项通过；之后补充“停止等待已派发请求”的回归，结果另记。没有启动新服务或真实用户执行。

本轮补充验证：执行协调器最终 12 项回归通过，TypeScript --noEmit 通过。SSE 增加“旧终态之后出现新 active response 不误判完成”用例，定向结果另见执行记录。停止与发送保持同 scope 顺序，原版流程未迁移；Goal 继续 active。

## 19. T01/T03：实时归并、对账与统一运行时组装

- [x] LiveProjection 按消息 ID、内容 index 更新，文本和工具参数 delta 分别合并；可靠 response ID + sequence_number 去重，不用相似文本。
- [x] 每次连接拥有独立归并状态；失效连接不更新；materialized replay 在 replay_end 前不替换可见输出，不完整/空重放保留现有内容并要求对账。
- [x] HistoryRecord 显式携带 agent/chat scope；可靠 message ID/original_id 或用户 receipt 匹配，冲突 turnId 不关联；部分历史片段不确认完整消息。
- [x] createConversationRuntime 组装历史、执行、实时消息与提交输入，read 只暴露 snapshot/subscribe/refresh/loadOlder，不包含发送或停止。
- [x] 新请求保留尚未落盘的旧输出；发送前发起的历史请求不能覆盖后来生成的输出；已收敛消息保留当前展示 key。
- [x] 只在持久用户消息精确匹配 receipt 时确认未知提交，只有显式 qwenpaw_turn_state 终态才能据此关闭执行跟踪；idle 本身仍不够，不自动重发。
- [x] 保留 response 状态/错误/时间 envelope，避免失败执行被当成普通成功结尾；不在 response 再存一份 output。
- [x] 对照当前 schemas 确认后端 cancelled 与 SDK canceled 均属于已有协议；SSE error 显式抛出，不悄悄吞掉。
- [ ] 尚未完成 create/steer、完整插件与配置管线、输入区、页面及容量/性能验收；当前仅核心组装验证，不是完整新版可交付。

协议证据：transcript_recorder.py 实时 metadata.qwenpaw_transcript_position 可能仅含 turn_id/ordinal，历史分页补充 turn_seq；不能要求实时与历史位置对象字面相同。runtime/envelope.py 为运行事件分配 sequence_number；去重范围限定 response 与当前连接归并，未把该序号当历史 snapshot 游标。

验证：实时归并/统一运行时/执行协调器联合 3 文件 22 项通过；SSE 9 项通过；TypeScript --noEmit 通过。第一版竞态夹具误用字符串作为 SSE message.content，已按当前 schemas 的数组格式修正并复验。之后保留 response envelope 的补充回归单独记录。Goal 仍 active；下一阶段继续 core 完善与 Composer/页面接入。

response envelope 补充回归已修正完整两块内容的断言，实时归并与统一运行时 2 文件 10 项最终通过；git diff --check 通过。整体阶段仍实施中。

## 20. T04：独立 Composer 与触发器接入

- [x] 新增 ConversationComposer，当前复用既有 RichFileReferenceInput 的 Lexical/胶囊/撤销基础，不改原版输入实现。
- [x] 可配置 trigger 字符和 start/word 边界；异步 provider 支持 AbortSignal，失效结果不覆盖候选；选择保留光标后的正文，不自动发送。
- [x] 候选菜单的上下键/Tab/Enter/Escape 与 IME 分开处理；移动光标后不使用旧位置候选。
- [x] Slash provider 复用 buildLoopSlashSuggestions，保持命令 > Loop > skill 保留规则，插件候选按原版末尾追加，保留 React label。
- [x] 提交冻结文本与附件 ID；确认只清空对应 revision，期间新增文字保留。返回 outcome 区分 accepted/rejected/unknown，unknown 不重新作为未发送草稿；附件消费/未知占用由提交所有者完成。
- [x] 上传中/失败附件阻止提交；文件粘贴和移除使用显式回调；输入区提供 toolbar 和 activity 摘要接入点。
- [ ] 当前 @ provider 接口已具备，真实文件搜索尚未接入；快捷指令实际执行、长文本、历史召回、语音、模型/审批/工作目录控件尚未接入。
- [ ] 现有胶囊可查看，精确编辑/替换/删除节点的独立新版编辑接口及完整无障碍关联仍未完成；不以复用旧编辑器宣称 FC28/FC29 完成。
- [ ] 尚未组装完整 ChatNext 页面、上传所有者与发送确认桥接；T04/T05 保持实施中。

验证：Composer、原有富文本输入、Loop suggestions 共 3 文件 15 项通过。包含迟到接受不清空新稿、拒绝保留、unknown 不回填、上传阻塞、旧搜索结果隔离、Windows 含空格路径胶囊及命令冲突/插件标签。类型检查结果待当前进程结束后补记。未运行 build，未变更后端或默认入口。

本轮最终 TypeScript --noEmit 与 git diff --check 通过；Goal 继续 active，完整页面和剩余输入能力尚未验收。

## 21. T05 页面首个端到端切片与创建核心

- [x] 新增 pages/ChatNext，按完整会话归属建立/销毁独立 runtime；初始历史/状态读取及正在运行时恢复连接，不挂载原版 SDK 页面。
- [x] 连接 ConversationTimeline 与 Composer；submitForComposer 在接收结果确定时返回，完整执行继续流式处理，不让输入区等待整轮结束。
- [x] 页面回归验证接收后清空对应输入、继续展示实时输出、卸载只 abort 连接、不调用 stop；未知结果不重发。
- [x] 主聊天消息操作与只读 viewer 分离；完整可用内容复制，桌面 hover/focus 显示、触屏“更多”；分叉 callback 接口已预留，实际能力查询/确认/导航尚未接入，不宣称分叉完成。
- [x] createConversationDraft 仅创建 ChatSpec，同一草稿复用在途请求；确认前不发布 chatId；unknown 不再次创建；确定拒绝允许重试；销毁后不发布迟到结果。
- [x] 既有 createChat 前端 API 增加可选明确 agent/signal，原调用语义保持；扩展原 API 测试验证，不修改后端。
- [ ] ChatNext 目前仅支持已知会话的文本主链；尚未接入新会话页面创建、附件所有者、模型等配置、实际命令执行、完整工具卡与插件、语音、引用编辑、分叉与完整滚动定位。
- [ ] 新页面尚未注册为默认产品入口；版本宿主和 FC01–FC30 全量验收仍未完成。

R3 代码事实补充：POST /chats 只生成 ChatSpec 并调用 manager.create_chat；新版创建控制器也只调用这个端点，没有派发执行。创建失败的显式放弃入口仍未实施，不能将 unknown 自动视为已拒绝或自动创建第二个会话。

验证：ChatNext/接收结果桥接 2 项通过；创建控制器与原 API 扩展检查 2 文件 41 项通过。页面首片 TypeScript --noEmit 已通过；创建接入后的类型进程结束后补记。未运行 build、未改变默认页面、未对真实后端发送测试任务。

## 22. T05 新建会话激活与快捷指令目录

- [x] activation 所有者连接草稿创建与 runtime；确认 ChatSpec 后仅使用其完整身份发起首次提交，创建在途复用、未知创建结果阻止重复创建。
- [x] 新建页确认后可采用 canonical chat 路由，不重挂输入区、不丢失提交过程中新增文字；onCreated 只发布一次确认的 ChatSpec。
- [x] 卸载后迟到的创建结果不会派发执行；原始文本在创建等待之前冻结。
- [x] 快捷指令目录按显式 agentId 加载技能和 Loop，保留主页面命令优先级、渠道过滤、插件建议；切换智能体丢弃旧响应。
- [x] 部分目录失败仍保留另一来源结果，并提示目录不完整；插件建议订阅既有注册表的安装/卸载变化。
- [ ] 目录入口不等于快捷指令完整执行验收；Loop 自动前缀、插件提交转换、原生能力与完整命令行为仍需接通。
- [ ] 输入引用编辑、附件/语音、配置与工具卡、版本宿主及完整功能对照验收仍未完成，不修改默认入口。

新建页与创建核心共 2 文件 8 项测试通过，激活实现 TypeScript --noEmit 通过。快捷目录接入后的针对性测试和类型检查进行中，结束后补记；未运行 build。

快捷目录验证完成：3 文件 14 项通过；TypeScript --noEmit、改动文件 ESLint 与 git diff --check 通过。

输入边界补充：候选加载中、空结果或失败时，Enter/Tab 不隐式派发消息；Esc 明确退出候选模式后才能按 Enter 发送。复用 Composer 原测试文件增加行为回归，验证进行中。

@ 来源核对：现有 GET /workspace/tree 为单目录分页读取，不是全项目搜索。既有 FilesDrawer 通过定位全局 sender textarea 插入引用，不能直接复用为多实例输入所有者。后续应接入显式输入回调及目录候选能力；全项目搜索不在现有接口能力内，不通过前端递归扫描伪装实现。本轮尚未接入真实 @ 文件候选，不声明 FC28/FC29 完成；目前无需后端变更。

候选键盘行为验证完成：Composer 9 项通过，覆盖真实 Lexical 编辑区的加载中/空结果/失败不误发与 Esc 后发送；改动文件 ESLint 通过。首次测试错误地向隐藏同步 textarea 发键盘事件，已修正测试目标并通过真实编辑区验证。类型检查进程仍在运行。

本轮最终 TypeScript --noEmit 和 git diff --check 通过。Goal 保持 active；未修改后端、未运行 build、未提交推送，尚不满足全量验收。

## 23. T04 独立新版编辑器与引用节点操作

- [x] Composer 切换到新版目录的 ConversationEditor；保留原版 RichFileReferenceInput 实现不变，复用已有引用解析格式与样式。
- [x] 新 ReferenceNode 以 Lexical node key 精确定位；两个同名引用的编辑/删除不会误伤另一个节点。
- [x] 详情展示完整 raw 定位，支持查看回调、编辑确认、取消和删除；编辑未提交引用不写源文件，也不修改持久消息。
- [x] 修改和删除通过编辑器事务进入撤销历史；详情键盘事件隔离，不触发消息发送；禁用状态下不能修改引用。
- [x] 节点提交仍序列化为既有纯文本格式；普通粘贴只解析纯文本，不导入外部 Lexical JSON/HTML。
- [ ] 文件目标选择器、真实读取的不可访问状态、完整无障碍焦点/候选关联、跨 scope 引用来源验证仍待实现，不宣称 FC28/FC29 完成。
- [ ] 代码片段粘贴、取消/无效编辑和重做正在扩展原 Composer 测试验证。

已有验证：新版 Composer 10 项通过（含精准节点修改、删除及撤销）；ChatNext 4 项通过。首次节点测试发现测试 DOM 缺少 Range.getBoundingClientRect，导致 Lexical 提交历史中断，已在该测试文件按生命周期补足布局接口；未以生产绕过代码掩盖。类型检查仍运行中。

补充验证：Composer 与 ChatNext 共 2 文件 16 项通过，覆盖引用取消/格式拒绝、重做以及 Monaco 行引用与代码片段粘贴。改动文件 ESLint 无错误和警告，git diff --check 通过。类型检查发现 flatMap 对不同 Lexical 节点类型的推断过窄，已显式指定 LexicalNode 并重新检查，等待当前进程结果。

下一切片核对：现有 chatApi.uploadFile 通过 buildAuthHeaders 从全局 storage 获取 agent，尚不能显式冻结页面 scope 或取消请求；新版上传所有者接入前需在原 API 增加可选 agentId/signal 并保留旧调用语义。新版不能复用原版通过 DOM 点击附件删除按钮清理输入的逻辑，应按提交快照的附件 ID 消费。该项仅前端调整，无需修改后端；本轮尚未实施附件所有者。

本轮最终 TypeScript --noEmit 通过。节点编辑切片已完成上述验证，整体 Goal 仍 active；完整附件/配置/插件/版本宿主及综合验收尚未完成。未运行 build、未改后端、未提交推送。

## 24. T04/T05 附件上传所有者与页面提交

- [x] 上传 API 增加显式 agentId/AbortSignal；保留原调用语义，扩展原 API 测试核对请求作用域。
- [x] 新增仅属于当前页面 visit 的附件所有者：上传状态、失败原因、大小校验、取消/卸载、迟到结果隔离及上传操作 lease。
- [x] 接入 ChatNext 文件选择与粘贴；上传中/失败附件不允许提交，移除不删除服务端源文件。
- [x] 以提交时附件 ID 捕获既有 image/video/audio/file 内容协议；提交结果 accepted/unknown 仅消费本次 ID，rejected 保留；期间新增的附件不清理。
- [x] 新会话确认路由时附件所有者随 activation 保持，不因草稿变正式 chatId 重建。
- [ ] 附件预览、模型多模态提示、后端能力禁用入口及完整配置控件仍待接入，不宣称 FC 附件条目全部验收。

验证：附件核心、原 API、页面与 activity gate 共 4 文件 53 项通过；TypeScript --noEmit 运行中。上传取消只取消本地请求，不能保证服务端未完成落盘；现有接口无配套删除协议，不伪造取消后远端文件已删除。该限制不要求本期改后端。

附件能力补充：按页面 agent 的既有 backend capabilities 控制上传与粘贴入口；agent 未就绪或后端不可用时不开放，已有附件在能力变更后不能绕过限制发送。页面及目录 hook 共 2 文件 9 项通过，类型检查与 ESLint 通过。

原版最小接线补充：handleFileUpload 增加 upload lease 和冻结检查，确保原版到新版切换也不能绕过正在上传的请求；仅增加活动门禁，原版上传展示/输入逻辑保持原样。复用既有 ChatPage coverage 测试，替换原来 expect(true) 的上传用例为在途阻塞与完成释放验证，并扩展既有冻结用例；相关回归进行中。

原版上传相关 7 项针对性回归通过（其余 142 项本次未运行）；新版附件核心取消前同步移除的补充回归也通过。最新差异检查通过，原版接线后的最终类型检查继续运行。Goal 保持 active；未改变默认入口、未运行 build、未修改后端、未提交推送。

## 25. T04/T05 提交准备与配置作用域

上一轮附件/原版上传门禁的最终 TypeScript --noEmit 已通过。

- [x] 执行核心增加每次提交的 preparation：持有操作 lease，准备期间可取消；即使准备回调忽略 AbortSignal，取消也能释放本地等待，不派发迟到结果。
- [x] 准备后的用户消息再次绑定原回执 ID，并校验消息结构；模型检查/插件转换失败属于发送前拒绝，不进入未知已提交状态。
- [x] 页面点击提交时冻结本地待提交配置、controls 和插件列表；新建 ChatSpec 的等待不改变这次捕获值。
- [x] 接通既有请求插件 transform 契约；复用模型/thinking/多工作目录请求格式，保留宿主审批/backend_controls 的优先级。
- [x] 保持模型继承语义：只有本地待提交覆盖进入 request_context；不将读取到的默认模型擅自写成持久会话覆盖。
- [x] 新版配置 key 属于自己的 visit；新建到 canonical 路由沿用原 key，不读取原版临时配置 key。
- [x] 接入可显式传 scope 的审批、工作目录控件；默认审批读取绑定 agent，失败时不猜测策略，保留后端默认并提供重试。
- [x] 已接受提交仅清理仍与快照一致的 thinking/目录待提交值；提交期间更新的设置保留。
- [ ] 模型/thinking 选择 UI、外部后端模型/审批控件、Advisor、Loop 提交准备及配置写入门禁仍需继续接入，不能声明完整配置功能已完成。

已发现的共享组件边界：SessionThinking 内部的 ModelSelector，以及 BackendModelSelector 仍依赖全局 selectedAgent；不能直接用于独立侧边聊天。新版将复用可显式指定 agent 的数据接口/纯逻辑，避免带入隐式全局归属。

后端限制登记：其他窗口可在前端读取已持久化模型设置后、请求到达服务端前修改该设置。现有协议若通过 session_model 强行冻结，会改变继承/持久化语义；本期保留既有继承行为。若后续要求跨窗口严格配置快照，需要后端提供不持久化的请求级有效配置或配置 revision 校验，不在本次修改后端。

当前验证：执行准备/页面行为及配置快照测试已分别通过；增加配置控件作用域和确认清理后的组合测试、最终类型检查进行中。

配置组合验证：4 文件 25 项通过；随后针对配置确认清理与作用域的 2 文件 8 项通过，TypeScript --noEmit 与改动文件 ESLint 通过。另补充宿主审批默认保护：默认配置不可得时删除插件注入的 approval_level，确保真正使用后端默认；外部后端无显式 controls 时保持宿主空 controls，不让插件替换策略。该项新增回归和最终类型检查运行中。

模型控件尚未接入，不将当前模型检查与请求参数准备等同于模型选择 UI 完成。Goal 仍 active，后端无变更，未运行 build、未提交推送。

最新回归：宿主策略保护与确认清理 7 项通过；执行核心 14 项通过，包含插件在用户消息后追加上下文时仍绑定正确回执。变更文件 lint 已通过；该最后兼容调整的类型检查仍在运行。

下一步模型控件复用入口已核实：既有 ModelSelector 提供 onPick + selectedSlot 模式，可将选择结果交给新版所有者，不走其使用全局 selectedAgent 的保存分支；不开启 advanced controls、不传旧 sessionId，并显式提供已选模型，可复用候选 UI。OAuth 与免费模型确认在 onPick 模式被跳过，必须由新版选择所有者补齐；不能只接一个 save 回调就声明主页面模型能力完整。

本轮最终 TypeScript --noEmit 通过；整体 Goal 保持 active，模型/thinking UI 与余下 FC 验收继续实施。

## 26. T04 新版模型与 thinking 控件

- [x] 新增独立 modelSettings 所有者，加载/选择/重置模型和 thinking 保存均绑定显式 agentId + settingsId + canonical chatId；迟到读取不能覆盖新设置，离页后不更新旧 UI。
- [x] 模型写入进入 settings lease；保存期间禁止启动新一轮提交或版本切换。新草稿提交入口同样检查 settings 操作，不会在模型尚未保存时创建并发送。
- [x] 接入 ConversationModel，复用 ThinkingControl 与 ModelSelector 的纯选择模式；不使用原选择器的全局智能体保存分支，不显示其 advanced agent controls。
- [x] 显式提供 selectedSlot；新版负责 OAuth、免费模型确认与最终作用域保存，避免 onPick 模式遗漏确认。
- [x] 新草稿 thinking 留在本地待提交设置，已有会话写入既有 thinking API；模型/thinking 控件支持恢复默认。
- [x] 模型保存或确认期间向 Composer 报告 busy，阻止提交；配置结果供审批控件判断 decision model 能力。
- [ ] 外部后端模型/审批选择、Advisor 特殊展示、usage 联动与模型媒体能力提示仍未完成；FC12 尚不整体验收。

验证：modelSettings、execution、Settings、ChatNext 共 4 文件 25 项通过。选择控件 OAuth/免费确认与离页迟到回调测试、类型检查及 lint 进行中。未修改原版模型/输入组件、未修改后端、未运行 build。

模型选择 UI 的 2 项回归通过，验证 OAuth 与免费确认完成前不保存、保存目标为显式会话、离页后的确认不触发写入。lint 通过。类型检查指出接口原始 provider 使用 api_key 而非候选界面的派生 has_api_key，已按原始类型修正并复查。

输入可用性补充：配置保存/确认只禁用发送，不禁用草稿编辑；单独的 submitDisabled 已接入，继续复用原 Composer 回归验证。整体配置条目仍未完成外部后端与 Advisor 分支，不提前切换默认入口。

最新验证：Composer 与 ChatNext 2 文件 18 项通过，确认配置 busy 仅阻止提交而可继续编辑草稿；模型 UI 修正后的测试和 lint 通过，前一轮类型检查通过，最终定稿类型检查运行中。

后续分支核对：BackendApprovalToggle 已支持纯 props 与回调，可按新版配置 key 复用；BackendModelSelector 的保存 API 虽可显式指定 agent，但控件本身读取全局 selectedAgent，需要新版作用域控件。该后端设置端点为 agent 级 PATCH，不是 chat 级模型覆盖；沿用现有后端限制并登记，不能承诺同一 agent 的两个侧栏会话独立持久化后端模型。

## 27. T04 外部后端配置与智能体级互斥

- [x] 新版独立 BackendConversationSettings 使用显式 agentId；不调用旧 BackendModelSelector 的全局 selectedAgent 保存路径。
- [x] 模型目录、默认模型初始化、推理强度、显式 null 重置、目录加载提示及重试接入；根据 capability 隐藏不支持的控件。
- [x] 复用 BackendApprovalToggle 的纯 props 模式，以 agentId + settingsId 隔离审批偏好，转换为宿主 backend_controls。
- [x] agent-settings lease 在同一智能体的所有会话之间互斥：设置写入与提交准备不能交错；版本切换同样拒绝。其他智能体和停止请求不受该设置锁影响。
- [x] 迟到的保存仅更新被保存智能体且后端仍匹配时的 store；不将结果写到当前全局选中的其他智能体。失败释放 lease，保留原选择并显示错误。
- [ ] 外部后端完整命令、恢复、审批交互卡片和浏览器端验收尚未完成，不将控件接入等同于完整能力验收。

验证：首轮 activityGate、execution、ConversationSettings、BackendConversationSettings 共 4 文件 27 项通过；改动源文件 lint 通过。补充默认模型/不支持推理能力、activation 与 ChatNext 回归运行中；本轮类型检查运行中。上一节最终类型检查已通过。

后端限制登记：模型/推理强度只提供 `/agents/{agentId}/backend-settings` PATCH，本次保留智能体级语义，在 UI 明示作用范围；不添加前端假会话覆盖层。跨浏览器窗口的配置修改仍不受本地 lease 约束。未来若要求同一智能体多会话配置隔离，需后端提供 chat 级覆盖或不持久化的请求级配置协议，本期不修改后端。

整体 Goal 仍 active；主路由尚未启用新版默认入口，FC01–FC30 完整验收仍待后续开发。未运行 build、未提交或推送。

本轮最终 TypeScript --noEmit 通过。补充的 BackendConversationSettings 与 ChatNext 共 2 文件 10 项通过（activation 没有独立测试文件，不能将该命令记为三个文件通过；其页面接入由 ChatNext 覆盖）。测试 mock 的 Hook 组件命名 lint 问题已修正，复查中。

测试文件 lint 复查通过；本批没有剩余运行中的验证进程。下一批继续 T04 输入能力和执行卡片，保留最终主路由/插件/只读嵌入验收清单。

## 28. T04 历史输入召回（FC05 / FC07）

- [x] 复用现有独立 InputMessageRecall 分页逻辑，不读取旧 SDK 消息状态或全局 sessionApi。
- [x] 新版输入历史请求显式携带 agentId 与 canonical chatId，用户消息索引分页后单独读取完整正文；排除 app-owned 消息。
- [x] 输入首行 ↑、末行 ↓；支持返回未发送草稿；带修饰键、选区、IME、slash 输入与候选菜单不抢键。
- [x] 召回中编辑、发送、切换来源或卸载会取消本地读取；结果按来源与编辑 revision 核验，不覆盖新输入。
- [ ] 真浏览器键盘与 IME 验收仍待执行，不把单测等同于 FC07 整体验收。

首轮验证中，分页传输、既有 InputMessageRecall 与 ChatNext 测试通过；新增 Composer 测试误将键盘事件发送给隐藏 textarea，已改为实际富文本 textbox，复查中。源文件 lint 通过，类型检查运行中。没有修改旧版输入组件或后端。

最终验证：Composer 15 项通过；同批其余 3 文件 10 项通过；TypeScript --noEmit 与本批 lint 通过。召回后在输入仍有焦点时同步富文本光标，不抢走用户已移到工具栏的焦点。未运行 build。

后续 FC07 验收还需核对服务端索引暂为空时的本地完整输入 fallback（现阶段新版仅接入服务端分页）；不能直接用可能分片的历史预览代替完整输入。整体 Goal 继续保持 active。

本地 fallback 已继续补齐：仅服务端索引为空时，取当前 agent/chat 中没有分片标记的完整用户文本；跳过助手、附件块与其他作用域消息，不用 preview。来源工厂在开始召回时读取 activation 最新快照，不因流式消息刷新而重置正在进行的翻查。补充 fallback/页面回归与最终类型检查正在运行。

fallback 补充验证：传输与 ChatNext 共 2 文件 8 项通过，最终 lint 通过；本轮最后 TypeScript 检查仍运行中。

下一批执行卡片复用边界核对：现有 ToolCardShell 调用 useToolCallSessionId（内部为全局 resolveBackendSessionId），随后接入 useToolCallControl；现有内置卡片均通过该 shell。因此只读查看器不能直接复用整个卡片组件或仅隐藏按钮，需要独立展示壳与显式作用域控制边界。可继续复用纯类型、格式化与无命令内容展示；旧页面卡片保持原样。

## 29. T03 独立工具调用展示与结果配对

- [x] 依据后端 envelope 的 plugin/function/mcp call 与 output 类型，按显式 call_id、agent/chat 和轮次边界配对；相同身份多候选时保留独立原始记录，不按工具名或相邻文本猜测。
- [x] 新增纯展示投影 executionEntries；不修改 canonical records，保留独立 call/result 来源。主 Timeline 与只读 Viewer 使用同一投影。
- [x] 独立 ToolTrace 展示折叠摘要、执行状态、输入与输出；无全局 session 读取、无控制 Hook、无网络副作用。主 Timeline 复制保留配对的输入与结果。
- [x] 工具参数消息 completed 不作为执行成功；结果错误/拒绝/中断优先于消息送达状态，缺少结果明确待确认。
- [x] 折叠保留手动展开状态，延迟挂载内容；接受可靠来源耗时映射，文本消息不显示耗时。
- [ ] 实际服务端/本地观察耗时采集、专用富内容卡片、运行组折叠、工具控制与插件渲染入口仍未完成，不能宣布工具卡片全量验收。

上一批历史输入最终 TypeScript 检查已通过。本批 Viewer/ChatNext 定向回归、类型检查与 lint 运行中。未改旧版工具卡片、未改后端、未运行 build。

本批 TypeScript --noEmit 通过；首轮 Viewer/ChatNext 2 文件 10 项通过。lint 发现 Timeline 本地复制 helper 的不必要 export 引发 Fast Refresh 提示，确认无外部使用后去除；拒绝/中断状态回归与 lint 最终复查中。

耗时证据补充：transcript_paging.py 会用 message_finished_at 或 turn_finished_at 填充相同 metadata.finished_at，当前前端无法仅据该字段证明单工具结束时间；因此未自动推导“工具耗时”。后续接入需要使用可靠的工具生命周期读接口或明确标记本次连接观察耗时，不能把轮次 fallback 当工具执行计时。

最终 Viewer 4 项回归和 lint 通过。本批验证进程均已结束。Goal 保持 active，后续继续富内容、可靠计时与插件渲染，不提前宣称 T03 或全量 FC 完成。

## 30. T03 消息媒体内容展示

- [x] 新增无 SDK 会话依赖的 MessageContent，统一文本、refusal、图片、音频、视频、文件链接及未知块回退；工具结果中的结构化内容复用该组件。
- [x] 图片支持预览，音视频使用原生播放控件且不自动播放；资源失败提供明确提示与重试，资源切换不会保留旧失败状态。
- [x] 本地资源规范化 Windows 分隔符、编码空格与 # 等路径字符；拒绝脚本协议及 URL 点路径跳转。外部 HTTP(S) URL 不调用本地凭据 URL 构造器。
- [x] 核实后端 `/files/preview/{filepath}` 使用绝对路径与全局文件安全边界，不使用 selectedAgent；上传返回绝对路径。没有虚构 agent 查询参数，也没有把本地文件转给外部资源域。
- [ ] 专用文件工作区预览回调、桌面下载流程、工具结果 JSON 字符串的类型化内容识别与专用卡片仍需补齐，当前媒体基础展示不等于完整 main 功能验收。

验证：ExecutionViewer/ChatNext 2 文件 12 项通过，改动 lint 通过；TypeScript --noEmit 运行中。未修改旧版媒体组件、未修改后端、未运行 build。

桌面下载继续补齐：媒体新增下载操作，复用 downloadFileFromUrl 的浏览器 / pywebview / Tauri 实现；下载中防重复点击，取消不报错，失败给出提示。没有调用会读全局 selectedAgent 的 buildAuthHeaders；本地预览 URL 沿用端点 token，外部 URL 无额外凭据。媒体展示首轮类型检查已通过；下载补充回归、lint 和最终类型检查进行中。

下载补充后的 Viewer 7 项回归与 lint 通过；最终 TypeScript 检查仍运行。文件工作区预览、专用工具卡片和浏览器验收继续保留未完成标记，Goal active。

## 31. T03 文件预览回调与独立抽屉

- [x] MessageContent → ExecutionViewer → Timeline → ChatNext 显式传递文件预览意图及所属 agent/chat，主页面核验作用域后打开本地预览状态；不发送旧全局预览事件。
- [x] 新增 ConversationFilePreview：图片/PDF 展示、文本读取、Markdown/CSV 纯展示复用、禁用脚本的 HTML 沙箱、失败重试和下载入口。
- [x] 读取绑定文件 URL，切换/卸载取消旧请求，迟到结果不能替换新文件；外部文件读取不附加全局认证/智能体请求头。
- [x] 旧 FilesDrawer 和 FilePreview 二进制读取分支含全局输入框/智能体依赖，未直接复用；仅复用 FilePreview 的 Markdown/CSV props 驱动分支，不修改旧文件。
- [ ] 完整文件工作区、文件树选择及向指定输入区插入引用仍未接入；文件预览不等同于该项全量验收。

上一批最终类型检查已通过。本批作用域回调/预览读取与 ChatNext 回归、lint 和类型检查运行中。未修改后端、未运行 build。

本批 3 文件 16 项回归与 lint 通过，差异空白检查通过。已核实 ActiveConversation 按 visit 重挂载，会话切换不携带预览状态。最终 TypeScript 检查仍运行中；Goal 继续 active。

## 32. T05 现有页头与输入区插件展示入口

- [x] 直接消费既有 chatExtensions registry，不建立第二套注册系统：header.leftTitle/leftLogo/leftHeader.render、header.rightHeader、sender.prefix、sender.placeholder、sender.disclaimer 接入 ChatNext。
- [x] 保留 scalar 后注册覆盖与卸载回退、list 按 order 稳定排序；列表使用 registrationId 区分跨插件相同 item.id。
- [x] 在插件实际渲染内部执行本地化函数，使异常被边界捕获；placeholder 字符串解析单独记录 audit 并回退默认。失败插件重新注册后恢复显示。
- [x] 仅主聊天挂载页头/输入扩展，ExecutionViewer 不获得这些可能带操作的节点。
- [ ] request/response 替换、工具 renderer、actions、欢迎页、code blocks、主题与程序化入口尚未整体验收；不以当前无数据节点接入宣称全部现有插件兼容。

核查：公开 request/response 数据为 Record<string, unknown>，但 main 实际传入 SDK 请求/响应卡片上下文；后续必须按真实插件字段使用建立最小公开上下文，不能把 canonical record 强转成 SDK 卡片或伪造空数据。当前接入仅涉及无需此映射的现有公开节点。

上一批文件预览最终类型检查通过。本批 registry 消费/卸载/错误恢复与 ChatNext 回归、lint 和 TypeScript 检查运行中。未修改后端、未运行 build。

首轮插件展示与 ChatNext 共 2 文件 9 项通过；测试刻意抛出 bad title 验证 ErrorBoundary，相关错误日志为该用例预期。lint 提示 Hook 与组件同文件导出不利于 Fast Refresh，已将 placeholder Hook 移入 conversation/hooks，保持组件文件只导出组件；最终 lint 和模块引用回归复查中，类型检查继续运行。

Hook 拆分后的插件展示 3 项回归通过，lint 复查无告警。类型检查仍运行。后续 request/response 插件接入需结合轮次级 Timeline 分组，避免把每个工具片段分别伪装成完整助手回复；当前未提供此伪兼容入口。Goal 保持 active。

## 33. T03 轮次回复与消息级 actions

- [x] 新增纯展示 ConversationRow 投影：普通用户输入独立成行，同一回复的文本/工具/steer 归为一行；显式不同 turn 或 agent/chat 不合并。
- [x] 主 Timeline actions 按用户输入/完整回复展示，不再给每个工具片段重复创建操作栏。复制快照包含该行已加载内容；分叉回调绑定整行和可靠 turnId，不仅传任意片段。
- [x] 通过已提交视图的成员身份保留 row key，前插历史或补充 turn metadata 不重置已存在回复的视图身份；不回写 canonical 消息。
- [x] 分片或缺少用户起点的回复标记 partial；若未提供完整内容读取器，复制明确提示当前内容不完整。提供读取器时等待成功再复制，失败不伪报成功。
- [ ] 完整复制读取器与后端分叉命令、整组执行折叠及回复级插件上下文仍待接入，本批不声明这些功能完成。

上一批插件展示最终类型检查已通过。本批分组、前插稳定身份、整行复制/部分内容提示与 ChatNext 回归，以及 lint/TypeScript 检查运行中。未改后端、未运行 build。

分组与复制定向测试 3 项通过，ChatNext 6 项通过，TypeScript --noEmit 与 lint 通过。复制测试修正了可访问按钮数量断言：折叠触屏菜单中的按钮不在可访问列表。完整已加载行直接复制点击时快照；只有 partial 行才调用可选补全读取器，避免流式复制无谓等待网络。最后该条件分支复查中。

最后复制条件回归通过，本批无剩余验证进程。整体 Goal active，继续完整复制读取、折叠与插件回复上下文；不以行分组完成替代整个主聊天迁移验收。

## 34. T03 完整历史复制读取与 main 提取语义

- [x] 主 Timeline 的 partial 内容复制接入 activation 所有的只读分页读取器；以 captured agent/chat + turnId/消息身份查找，不调用全量无界 history 响应，不更改可见 HistoryWindow。
- [x] 从最新页向前读取以确认回复尾部，再按可靠边界补齐目标；跨页要求 snapshot 一致，拒绝 migration_pending、循环游标、身份歧义及无法补全的内容。只保留目标或最旧待续行，丢弃无关较新轮次，避免累积整个会话。
- [x] activation 卸载取消待处理复制读取；组件离页后不执行迟到的剪贴板写入。
- [x] 修正此前复制语义偏差：复用 main extractCopyableText，助手回复仅复制普通 message 的 text/refusal，不包含 reasoning、工具参数/输出或装饰。先前“复制配对输入输出”的记录由本条更正。
- [x] 提取共享 isCompleteHistoryMessage，按覆盖范围与是否仍有 text/serialized 子分片判断完整性；复用到历史收敛、行 partial 判定和复制读取，已完成拼接但保留分片元数据的内容不再误判为残缺。
- [ ] 用户附件复制格式仍需与 SDK 实际表现作最终比较；最终浏览器剪贴板和长历史性能验收未完成。

验证：首轮复制读取/Timeline/ChatNext 12 项通过；补充分片覆盖后的复制/Timeline/liveProjection 13 项通过。首次 lint 指出恒真 do/while，已改为无条件 for 循环；最终游标扫描/分片/生命周期 5 项回归、lint 和类型检查运行中。前轮类型检查通过。未修改后端、未运行 build。

最终复制读取 5 项回归与 lint 通过；TypeScript 检查仍在运行。Goal active，后续继续执行过程分组折叠、可信计时及回复插件上下文。

随后轮询确认最终 TypeScript --noEmit 通过，本批没有剩余运行中的验证进程。

## 35. T03 工具观察耗时接线

- [x] 将 ExecutionTiming 移入领域类型，实时投影 → conversation snapshot → Timeline → ExecutionViewer 接通 timingByMessage，避免计时契约定义在 UI 内。
- [x] 新请求连接中，工具 output 消息首次 created/in_progress 与其首次明确终止事件之间使用 performance.now 单调时间差；记录 source=local-observation。
- [x] 参数消息完成不触发工具计时；仅终止消息、response.output 物化历史、重连/回放以及缺少终止事件的断线均不伪造耗时。重复终止事件不延长已记录值。
- [x] 工具折叠摘要显式显示“已观察 X s”，保留来源说明；普通文本不展示耗时，已完成观察值在同一视图后续历史收敛中保留。
- [ ] 运行中连续计时、整轮执行摘要计时和服务端工具计时读接口仍待接入；本批仅提供具有起止观察证据的连接观察值，不等同于实际工具执行耗时或全量 B06 解决。

验证：新增注入单调时钟的生命周期/回放/重复终止回归，以及实际卡片观察标签回归；liveProjection、conversation、Viewer、ChatNext 定向验证与 lint/TypeScript 检查运行中。无后端变更、无 build。

本批 4 文件 27 项回归、TypeScript --noEmit 与 lint 全部通过，无剩余验证进程。Goal 保持 active，执行分组折叠及其运行状态摘要继续实施。

## 36. T03 执行过程分组折叠

- [x] 按连续工具/推理过程创建折叠摘要；普通文本、最终答复和未知交互卡片保持各自位置，不默认藏进执行过程。
- [x] 摘要常显各项名称、运行/失败/中断/待确认状态与已有可靠耗时，不将并行工具时长相加成总耗时。
- [x] 首次展开才挂载详情；随后收起保留内部工具详情状态。提取并复用稳定 view group key 逻辑，前插历史、流式更新和补充身份不重置已有展开状态。
- [x] 嵌套 details 的 toggle 不改变父分组状态；单工具组首次展开直接显示其详情，多工具组保留各工具独立开合。
- [x] 工具配对同步修正 steer 用户消息边界：无新轮次证据的 steer 不重置调用身份。
- [ ] 待审批交互专用卡片、主轮次总耗时、运行中连续计时与浏览器阅读锚点验收仍未完成；不将本批折叠结构等同于完整 T03 验收。

验证：Viewer/Timeline/ChatNext 3 文件 20 项通过，分组源文件 lint 通过。steer 配对补充回归与 lint 复查进行中；TypeScript --noEmit 仍运行。没有修改旧版折叠/工具组件、后端或运行 build。

最终 Viewer 11 项回归、lint 与 TypeScript --noEmit 通过，本批没有运行中的验证进程。Goal 继续 active，下一步补齐运行摘要计时与未接入的主聊天交互能力。

## 37. T03 回复分叉接入（进行中）

- [x] 按 captured agent/chat/turn 查询能力，保留确认交互，确认后重新校验。
- [x] 新版 activation 管理分叉创建；操作门禁覆盖整个请求，不复用草稿创建回调，卸载后不导航。
- [x] 未知创建结果阻止同一访问内重复提交，明确提示核对会话列表；不将取消前端跟踪等同于取消后端创建。
- [x] 在已有创建与 Timeline 测试补充身份、并发、未知结果和确认行为回归，执行定向 lint/typecheck。

分叉实现及首轮 3 文件 17 项回归、lint 已通过。首次 TypeScript 检查指出 ES2020 不支持 Error 构造器 cause 参数，已改为 Object.assign 保留原因并重新验证；该结果未作为通过记录。Timeline 确认操作保存被点击的回复快照，卸载后不发布错误/忙碌状态。成功导航通过 onForked 独立回调，最终宿主的列表刷新与导航仍待接线。

## 38. T04 快捷指令执行链路核对

- [x] 核对 main customFetch 与后端 command_handler：普通斜杠指令沿既有 /console/chat 用户消息协议提交，不在前端伪造执行结果或将 /new 误解成新建路由。
- [x] 扩展现有 ChatNext 集成测试验证 /new、/clear、带参数 /compact、/skills 的完整输入、显式身份和 system 回复渲染。
- [ ] Loop/Advisor 控件、上下文清理控制事件与上下文用量展示仍待实现，不以普通命令链路代替整个快捷功能验收。

快捷指令首次回归 4 项失败，证实 system 普通消息被 ExecutionViewer 当作未知轨迹卡折叠，命令结果无法直接阅读。已将 system 的普通 message 纳入正文渲染，未知类型仍走原始卡片回退；ChatNext 与 Viewer 回归重新运行中。分叉创建和 Timeline 其余 11 项通过，最终 lint 已通过；类型检查仍运行。

最终 ChatNext/Viewer 21 项、分叉创建/Timeline 11 项回归以及 lint、TypeScript --noEmit 全部通过。没有后端修改或 build；全量主聊天验收尚未完成。

## 39. T03 运行中工具观察耗时

- [x] 实时投影发布新连接内真实观察起点；明确终止后固定耗时，无终止断线时移除运行计时，不生成完成值。
- [x] 折叠摘要与工具详情复用独立计时标签，仅标签刷新；普通文本不展示计时，卸载/终止清理定时器。
- [x] 扩展现有 liveProjection/Viewer 回归验证运行、终止、断线、回放及定时器清理。整轮执行耗时仍独立待办。

观察计时实现已完成；主动新连接/重连会移除旧连接未完成的计时，响应明确终止但缺少工具终止事件时也移除运行观察。新增标签复用三处原有耗时渲染，每 250ms 仅更新标签。定向 lint 通过，liveProjection/conversation/Viewer/ChatNext 与 TypeScript 检查运行中。

最终 4 文件 35 项回归、lint 与 TypeScript --noEmit 全部通过，无剩余验证进程。工作仍在 feat/unified-conversation-ui，未提交/推送、未改后端、未运行 build。Goal 保持 active，版本宿主和导航、完整插件消息/操作扩展、Loop/Advisor、只读查看器嵌入与浏览器验收仍未完成。

## 40. T06 消息展示和操作插件

- [x] 新版消费同一 request/response render、prepend/append、actions/requestActions 注册；保持 request 外围插槽、response fallback 内插槽和 render 优先语义。
- [x] 提供 input/output 真实消息展示副本及明确 conversation 作用域；不补造 SDK response id/status/时间戳，不借用私有 Context。每个插件单独取副本，临时 mutation 不影响 canonical 或相邻插件。
- [x] 渲染调用放入错误边界子组件；action 回调拒绝/异常记录审计；dispose、相同 plugin 重注册恢复和 fallback 可用。
- [x] 操作栏仅挂载一次，桌面 hover/focus 展示，触屏常显，避免 CSS 双副本导致插件副作用执行两次。只读 Viewer 不挂载主聊天 actions。
- [x] 扩展现有插件/Timeline 测试，验证排序、替换/卸载、隔离和异步点击错误；记录契约未验证项。

源码证据：main HostBubbles、SDK Request/Card、registry/types；仓库插件源码中当前未找到这些通用消息/action 槽的实际调用（检索排除了打包产物），因此以已有公开注册接口验证，不宣称全部现存插件直接兼容。工具/代码/审批/card 扩展另行实施。

消息/action 插件首轮 3 文件 21 项回归和 lint 通过，增加只读 Viewer 隔离断言后的插件 7 项通过。TypeScript 指出 registry scalar 允许 value=undefined，已改为存在可调用 value 时才使用覆盖，待最终复验。

## 41. T06 插件程序化发送入口

- [x] 复用 bindChatSubmit，仅激活的新版已确认会话绑定；校验 agentId 与 canonical chatId，沿用公开参数名 sessionId，不使用非唯一 runtimeSessionId 推断。
- [x] 插件发送使用与输入区相同的 settings/transforms 和 execution 门禁，不消费输入草稿/附件，不创建隐藏会话。接受后返回；拒绝/未知结果抛错并不重发。
- [x] 复用 ChatNext 集成测试验证真实 submitChat 入口的作用域、切换冻结、输入保留和卸载解绑。

实际消费者证据：qwenpaw-openui/frontend/src/actions.ts 调用 api.chat.submit，作用域来自 main AssistantMarkdown 的 useHostCurrentSession().id。新版没有 SDK 临时 session，向插件提供的会话入口只接受当前 canonical chatId；跨版本不交接 UI 卡片或临时 ID。代码块渲染接线另行完成。

程序化发送真实入口的作用域、版本冻结、重复发送拒绝、草稿与附件保留、卸载解绑断言均执行通过；首次测试在最后清理时重复关闭已经由卸载取消的流，已删除重复关闭并重跑。消息/action 渲染和已有 chatSubmit 入口测试通过。未指定 order 的普通插槽默认排序值从此前新版的 0 对齐 main 的 100，追加既有测试验证。最终 typecheck 和复验仍在运行。

兼容性边界：input/output 中保留消息字段，字符串正文仅在展示副本中转为 text 内容块；顶层 metadata.turn_id 来自可靠分组，conversation 提供 agentId/chatId/turnId/partial/viewKey。没有证据时不提供 SDK 聚合的 response id/status/created_at/completed_at。通用插件渲染可通过 fallback 保留默认卡，或替换整卡而隐藏默认操作；request 前后插槽仍位于替换卡外围。完整工具、代码块、审批和 skins 注册消费尚未完成。

最终 ChatNext/插件 18 项回归与 TypeScript --noEmit 通过；已有 chatSubmit 3 项、Timeline 4 项此前通过。故意抛错的插件用例产生日志符合错误边界验证预期，不是未处理测试失败。最后改动文件 lint 复查中。

下一步代码块接线证据：main AssistantMarkdown 使用全局 useHostCurrentSession/useHostSelectedAgent，不能原样用于新版；StableCodeBlocks/CodeBlockSlot 为独立 portal 身份工具，可评估复用。新版 MessageContent 目前 ReactMarkdown 仅普通文本/媒体，尚未调用 response.codeBlocks，OpenUI 尚未在新版实现端到端展示。其 sessionId 必须从当前 canonical chatId 显式传入，readonly 不挂载可能发送请求的交互插件。

最终 lint 复查通过，本批无运行中的验证进程。Goal 继续 active；未改后端、未运行 build、未提交推送。

## 42. T06 代码块插件与显式会话作用域

- [x] 新版独立 Markdown renderer 消费 response.codeBlocks；只处理 assistant 的代码块，不处理用户文本/工具输出/普通行内代码。
- [x] 显式使用 record.scope 和稳定消息/内容块/源码位置身份；复用 StableCodeBlocks portal 保留流式重解析下的交互状态，不读取全局 SDK Session Context。
- [x] 默认只读 Viewer 使用普通 Markdown；主 Timeline 通过展示回调启用代码插件，不向只读使用者传发送命令或暗中绑定 chat.submit。
- [x] 插件获 source/language/isStreaming/messageId/blockId/agentId/sessionId/fallback；sessionId 为当前 canonical chatId。流式消息未明确完成时不提前标记块完成。
- [x] 扩展现有插件与 ChatNext 回归验证注册、卸载、异常回退、稳定表单状态、作用域隔离和 submitChat 链路；OpenUI 真正浏览器/打包插件验收单独保留。

首轮插件/ChatNext/Viewer 3 文件 33 项回归、lint 和 TypeScript --noEmit 通过。增加代码 renderer 抛错回退及重注册恢复断言后定向复验中。代码块运行标志依据消息 created/in_progress；完整块也等消息完成后再结束流式状态，不凭代码围栏猜测整条消息完成。普通 Markdown 不支持的 SDK 私有 Context 没有被引入。

OpenUI 消费者源码已核对（index.tsx 注册 openui-lang 与 payload transform，OpenUIBlock.tsx 使用上述 props/host theme/locale，actions.ts 调用 chat.submit）。当前插件目录缺少渲染依赖 node_modules，本批使用公开契约探针验证宿主，从真实代码块渲染点击到 ChatNext/executionTransport 路由均通过；不能宣称 OpenUI 完整 Renderer 或生产 bundle 的浏览器验收已完成。后续整体验收需补齐该证据。

## 43. T03 默认代码卡片功能保留

- [x] 新版主聊天与只读 Markdown 默认复用 RenderableCodeBlock，保留复制、下载、高亮、Mermaid/LaTeX 预览与长代码窗口；不修改既有组件，不添加同类实现。
- [x] readonly renderer 显式隔离交互插件 Context；源码无法识别时才保留原始 pre 回退。
- [x] 在现有 Viewer/插件测试验证宿主接线、卸载回退和默认代码操作，已有 RenderableCodeBlock 内部测试负责各预览算法，不重复实现式测试。

依据：RenderableCodeBlock 仅使用主题、浏览器剪贴板/下载及本地预览，不含 SDK 会话或执行命令；其默认主题可安全复用于新版。

代码插件异常/恢复补充验证 9 项通过。随后默认代码卡片改为既有 RenderableCodeBlock：ConversationReadonlyMarkdown 显式 Context=null，主聊天保持显式 scope；MessageContent 使用 Fragment 作为内容渲染回调容器。默认代码操作接线用例及插件/ChatNext 回归重新运行中，最终 lint 已通过，TypeScript 仍运行。

默认代码卡片首轮 34 项中 33 项通过；只读代码断言仍匹配 code 的直接文本，而语法高亮将正文包在 span 内。已调整为代码卡片 textContent 断言，定向复验中（该断言调整发生在首轮用例加载后，因此首轮仍执行旧断言）。TypeScript --noEmit 与 lint 均通过。没有新增后端接口或修改既有 RenderableCodeBlock。

最终插件 9 项定向复验通过；ChatNext 12 项、Viewer 13 项此前通过，合计覆盖本批 34 项。lint、TypeScript --noEmit 均通过，无剩余验证进程。Goal 继续 active，尚不能开启验收完成的新版默认路由。未改后端、未运行 build、未提交推送。

## 44. T04 长文本粘贴

- [x] 沿用 main：附件可用且纯文本超过 10,000 字符时提供文本/文件/取消；文件剪贴板优先上传，禁用或不支持附件时不弹选择器。
- [x] 文本通过 Lexical 原生插入保留撤销和引用节点；按 revision 检测期间草稿变化，变化后追加末尾，不覆盖过期选区。
- [x] 文件复用 activation 附件上传，命名 prompt-时间戳.txt；取消、禁用和卸载不产生迟到插入或上传。
- [x] 在现有 Composer 测试扩展阈值、文本/文件/取消、草稿修订与 undo 回归；执行定向 lint/typecheck。

首轮 27 项通过、3 项失败：编辑器注册 Enter 命令时误加入历史标签参数（同时被 TypeScript 捕获），已移除；弹窗关闭断言改用 main 集成测试同样的 motion=false 配置。修正后 Composer/ChatNext 2 文件 30 项通过。待选择的粘贴文本纳入 onActivity.hasUnsentContent，避免未来版本宿主漏判未发送内容；Lexical 延迟 focus/update 校验 editor 实例和 editable，离页/禁用后不插入。最终 lint/typecheck 复验中。

## 45. T04 附件拖放入口

- [x] 输入区文件拖放复用 onFiles/activation 上传；纯文本拖放保留编辑器处理。
- [x] 禁用或不支持附件时不上传文件，并阻止浏览器文件导航；支持拖放时提供局部提示，不创建第二套上传状态。
- [x] 扩展 Composer 回归覆盖正常、禁用、不支持附件和纯文本拖放。

长文本最终 TypeScript 与 lint 通过。拖放首轮 31 项断言通过但产生 2 个未处理异常，不能算测试通过：DataTransfer mock 缺少 getData 导致 Lexical 先处理文件时抛错。已补全 mock，并把文件拖放改为捕获阶段处理，保证文件+text/plain 混合拖放不会先插入附带文本；纯文本仍不拦截。扩展断言验证上传一次且输入保持空。最终回归和类型检查运行中。

最终 Composer/ChatNext 2 文件 31 项全部通过（无未处理错误），lint 与 TypeScript --noEmit 通过。jsdom 的 getComputedStyle 伪元素提示来自 antd 弹窗测量，不影响断言。无剩余验证进程，Goal 保持 active；未改后端、未运行 build、未提交推送。

开始核对后续版本宿主：prepareVersionSwitch 已覆盖局部 blocker、contentRevision、放弃确认与 fresh idle，但产品挂载和双版本状态上报仍需接入，不能只凭 backend idle 直接切换。legacy chatId 来源还受 agent/route transition 影响，宿主必须先解决目标路由身份再互斥挂载，不能把 runtimeSessionId 当 canonical chatId。

## 46. T02 独立版本宿主

- [x] 独立 ConversationVersionHost：首次新版、记住成功切换的选择；不响应外部 storage 事件自动切换执行中的页面。存储不可用时仍能本次切换。
- [x] 页面显式注册 scope + readLocal；未上报、作用域不匹配时禁止切换；旧上报 cleanup 不删除新注册。
- [x] 复用 prepareVersionSwitch 校验 local blocker/contentRevision/fresh idle 与取消；确认待丢弃内容，无消息/草稿/附件快照或交接。
- [x] 确认后先空挂载卸载旧页面，再释放 permit，随后挂载新页面，避免新页面恢复请求被残留冻结误拒绝；迟到状态结果不得切错作用域。
- [x] 宿主交互/挂载次序回归，及已有 prepareVersionSwitch 行为回归。实际产品路由和两版报告接线后续另行验证，不提前开启新版默认路由。

源码依据：旧 ChatRouteGate 内部预加载 Chat/index + sessionApi.registerResolvedChat，仅适用于 legacy 分支。宿主不得借此把新版数据所有权重新交给 SDK。

## 47. T02 新版真实状态上报

- [x] 编辑器在 layout commit 上报单调 contentRevision，覆盖文本、附件和待选择长粘贴，不把草稿正文交给宿主。
- [x] ChatNext 报告 activation 的最新提交/连接/停止/恢复/未知结果/上传状态；从空草稿到 canonical chat 时报告作用域随实际会话变化。
- [x] 使用真实 ChatNext+版本宿主集成测试证明执行中不能切、未发送内容需确认、空闲可切且无数据交接。旧版报告和产品路由仍另行接线。

版本宿主接线发现执行状态缓存问题：曾观测 running 后，即使恢复流 terminal，旧 observation 仍会永久阻止下次提交。保留 active/unresolved/unknown 守卫，提交继续以已有 fresh status 校验为准；扩展已有 execution 回归覆盖 busy→idle 和恢复结束→新提交。验证中。

本批验证：宿主/prepareVersionSwitch/execution/Composer/ChatNext 共 5 文件 68 项通过；新增真实 ChatNext+宿主用例后 ChatNext 14 项通过，覆盖取消草稿丢弃、确认卸载及执行中禁止切换（不调用 stop）。本批定向 ESLint 与 TypeScript --noEmit 通过。真实流 terminal 后切换、确认期间修订、旧版上报及产品路由仍待接线验收，§47 不整体勾选。未运行 build、未改后端、未提交推送。

旧版接线源码核对：SDK IRef.input 仅 setDisabled/submit，InputContext 仅 loading/disabled；useAttachments 的公开 attachments.onChange 仅转发 Upload 分支，删除和手动上传不会通知。pendingFileListRef 不是当前附件权威状态，不能据此实现完整切换检查。旧版录音还包括 Whisper 与 SDK speech 两条路径。暂不接入不完整报告、不修改 SDK/后端；后续需在旧版已有组件边界补最小状态出口并覆盖所有入口。新版已有集成测试继续扩展确认期间修订与 terminal 后切换证据。

§47 补充验证通过：扩展已有 ChatNext 14 项用例，真实草稿在确认期间修订会阻止切换并要求重新确认；真实 SSE response completed 后可重新核对 idle 并切换，仍不发送 stop。定向 ESLint 通过。旧版状态出口与产品路由仍未完成，不计为 T02 整体验收。

## 48. FC31 首屏秒开（新增验收要求）

- [x] 将用户新增首屏秒开要求同步到主方案及功能附表 FC31，定义有效内容终点，区分点击和刷新、冷/热缓存。
- [ ] T02 路由首屏定位不引入旧 SDK 初始化依赖，取消过期请求，不因非必要串行工作延迟正文。
- [ ] T03/T04 首屏最近历史有界加载，折叠重内容按需渲染；输入区和正文不等待次要设置。
- [ ] T08 在记录的运行环境中实测切换与刷新，分别至少 20 次，提交 P50/P95/最大值、慢样本原因和请求/渲染证据；验收样本均须 ≤ 1 秒，超时样本需整改。
- [ ] 检查跨 agent 缓存隔离、执行状态新鲜度、长历史与冷缓存；任何后端瓶颈按既有规则登记，不自行改后端或缩小验收范围。

当前未取得浏览器首屏实测数据，不能宣称已秒开。路由独立入口仍在实施；旧版附件/录音状态出口的缺口另项继续处理。

首屏启动优化：将 activation.start 的历史读取与状态查询并行，正文显示不等待状态查询；恢复仍在完成初始核对后启动。扩展既有 ChatNext 回归验证慢状态请求时真实正文/输入区可见，及离页后的 running 结果不启动恢复。浏览器耗时验收仍未执行。

首屏并行读取验证：ChatNext 16 项通过，定向 ESLint 通过；TypeScript 检查仍在运行。FC31 门槛明确为所有验收样本 ≤ 1 秒，不以 P95 豁免慢样本。暂无浏览器秒开实测证据。

本批 TypeScript --noEmit 最终通过，无剩余验证进程；首屏实际性能验收仍待完成。

## 49. T02 独立路由定位

- [x] 路由定位仅调用现有 resolveChat，不加载旧 SDK、预读全量历史或借用 sessionApi 身份缓存。
- [x] 路由/agent/重试建立独立访问标识；旧结果与离页回包无效，切换首个 render 不继续显示旧会话。
- [x] 空会话分配本地 draftId；创建成功采用已确认 ChatSpec，更新 canonical 地址时不重复 resolve，不打断当前执行。
- [x] 验证跨 agent 定位、A→B→A、取消、失败重试与创建采用。实际路由宿主接线和旧版完整报告仍为待完成项。

独立路由定位完成模块实现与定向验证：5 项定位用例通过；将既有 ChatNext 创建用例升级为 MemoryRouter+真实定位 hook 的地址更新链路，保持原编辑器、后续草稿和连接，不重复 resolve/resume。2 文件合计 21 项通过；定向 ESLint 通过（首轮 useMemo 依赖警告已通过直接读取 visit.agentId 消除）。TypeScript 检查仍在运行。此处不是产品默认路由上线，选中 agent 同步、侧栏导航、旧版状态报告及完整功能验收仍待接入。

该轮 TypeScript --noEmit 完成且通过，无剩余验证进程；最终 MemoryRouter 集成用例修改已通过 Vitest 与 lint，后续产品接线时再统一核对类型。Goal 保持 active，FC31 浏览器实测尚未执行。

## 50. T02 宿主导航接线

- [x] 解析跨 agent 链接后同步选中 agent 时复用刚确认的身份，不重复 resolve 或卸载当前页面；显式重试仍重新查询。
- [ ] 独立路由页面组合版本宿主与两版页面，保持首次默认新版/记住选择、独立读取历史；产品入口待完整功能验收后启用。
- [ ] 侧栏新建、创建后的 canonical 地址和 agent 切换/记忆定位接线；当前页面离开后迟到动作不导航。
- [ ] 针对上述生命周期扩展回归，再进行后续旧版完整报告和产品体验验收。

跨 agent 同步首轮定位 6 项中 3 项失败：清空旧结果造成 effect 因 result 对象变化重启请求。已把请求生命周期依赖改为当前 visit 是否已有结果，避免无关对象变化重新发起请求。6 项复验通过，定向 lint 通过；ChatNext 集成复验运行中。仍未接入产品路由入口，不把模块测试当成完整导航验收。

跨 agent 同步后 ChatNext 16 项集成复验通过，无剩余测试进程。旧 SDK allowSpeech 仅 boolean，无公开录音状态回调，后续旧版报告不能假装该路径已覆盖。页面宿主/侧栏接线继续待完成，Goal 不标记完成。

已新增 pages/ChatNext/ConversationRoute.tsx 独立入口，组合定位/版本宿主/两版懒加载，接入新建事件、创建采用、分叉导航、会话列表刷新事件及 agent 最近会话恢复。新版输入引用默认使用 ActiveConversation 自有 preview 状态，不把预览存到版本宿主。首轮导航 6 项+ChatNext 16 项共 22 项通过；增加离页迟到回调与默认引用预览集成回归中。当前 builtinRoutes 仍未替换；原版分支测试使用替身，不构成真实旧版报告/恢复验收，旧版 SDK 与宿主共同处理路由仍需真实集成核对。

入口验证发现既有 lazyWithRetry 类型只接受 ComponentType<unknown> 并丢失必填 props，不能加载带 target 的 ChatNext。最小扩展其泛型签名保留页面 props，运行时 chunk 恢复/插件 override 不变，扩展原测试验证必填 props 传递。导航测试替身改为命名组件以满足 Hooks lint 规则；首轮类型检查与 lint 失败已记录，修正后复验。

## 51. FC31 历史优先显示

- [x] 按用户补充将已有会话历史正文可读设为最高优先级，分别记录历史可读与输入区就绪时间，不撤销原秒开要求。
- [x] 将编辑器模块从主历史页面的同步加载依赖中拆出，用输入区局部 Suspense 显示等待提示；插件发送在输入配置未就绪时不提前提交。
- [x] 验证输入区加载未完成时历史依旧可读、输入加载后可正常操作，已有行为测试等待真实输入就绪。
- [ ] 浏览器实测历史可读/输入区就绪及冷/热缓存，仍不可用模块测试代替秒开证据。

历史优先验证：延迟编辑器模块导入时，真实历史正文已显示，局部输入加载提示仍可见；加载期间插件提交被拒绝，释放模块后输入可用，未自动发送请求。该用例、入口 7 项、lazyWithRetry 9 项均通过。ChatNext 原行为文件首轮因一个同步测试迁移等待时漏加 async 而未能编译，已修正并定向重跑；不能把首轮整体计为通过。定向 lint 已通过，类型复验仍运行。

最终历史优先实现：Composer/Settings/FilePreview 均按需加载，输入区独立 Suspense 不遮挡消息区；preview 使用独立边界。lazyWithRetry 使用与 React.lazy 一致的组件泛型约束并保留 ComponentProps，修复 Promise.reject 和具名组件动态导入的推断问题。首轮类型复验发现这些问题和此前漏加 async 的旧快照错误，已修正。最终 4 文件 46 项通过（含 ChunkErrorBoundary 原恢复测试，故存在预期错误日志），lint 与 TypeScript --noEmit 通过，无剩余验证进程。独立入口的真实 legacy 集成、默认入口启用及 FC31 浏览器实测仍待完成；不将当前模块测试宣称为秒开验收。

## 52. T04 整轮耗时

- [x] 使用实时 AgentResponse 的明确 ISO 起止时间计算结束耗时，运行中仅显示本次连接观察时间；不合计工具时间。
- [x] 以显式 transcript turn_id 关联执行折叠摘要；实时 metadata 尚无 turn_seq 时仅提取 turn_id 分组，不改变历史 identity/排序契约。
- [x] 断线清除未完成观察计时，重放不新建本地计时；多 response/多 turn 关联不明确时不展示总耗时。
- [x] 扩展现有投影/Viewer 用例验证终态、缺失/无效时间、断线/重放、同 scope 隔离及文本无计时。

源码证据：runtime/envelope.py、runtime/backends/execution.py 明确设置响应 created_at/completed_at，schemas.py 声明 ISO 字符串；transcript_paging.py 只提供消息时间及部分 turn finished_at，无 turn 起点，历史重新进入无法可靠恢复整轮耗时，继续登记 B06，不改后端。

整轮耗时首批 4 文件 53 项通过（liveProjection/ExecutionViewer/ConversationTimeline/ChatNext），定向 lint 与 TypeScript --noEmit 通过；另行验证聚合 conversation 运行时。已覆盖四种终态、时区/无效/逆序时间、断线、重放、观察计时、多 turn 歧义、实时缺少 turn_seq、scope 隔离以及普通文本不显示耗时。原有工具计时不变，不把工具耗时相加。

聚合 conversation 运行时 4 项复验通过，本批合计 57 项，无剩余验证进程。主方案补充 B06 证据与可选后端字段方案，仅登记不实施。Goal 保持 active；默认产品路由、旧版状态报告、其余 main 功能迁移及首屏浏览器验收仍未完成。

## 53. T04 @ 文件路径补全

- [x] 复用目录分页和项目目录接口，只在 @ 查询发生时读取；显式捕获 agent/chat/settings scope、AbortSignal，不使用全项目扫描接口。
- [x] 项目内目录逐级补全、文件名前缀筛选，最多显示 20 个候选，继续输入可缩小范围；不宣称具有后端不存在的全项目模糊搜索能力。
- [x] 按确定的项目根路径插入完整引用，空格/引号路径使用可逆引号文本，仍发送普通文本；引用胶囊解析不截断路径，未闭合输入保持原文。
- [x] 接入触发器并在作用域/项目目录变化时取消旧查询；延续通用输入键盘、IME和过期候选防护，扩展已有相关测试。

@ 补全首轮 4 文件 55 项通过，lint 与 TypeScript --noEmit 通过。补充目录连续选择→带空格文件单胶囊→查看及项目 scope 变更用例；选择动作额外核对候选仍属于当前 triggers，避免目录变更后旧按钮在 effect 清理前插入旧根路径。所有文件请求仅在输入查询时发生；此能力是当前项目目录路径补全，不是全项目递归模糊搜索。

补充用例首轮 24 项中 23 项通过，失败来自在 Lexical 完成胶囊渲染前同步查询按钮；输入原文已经正确更新。已按既有富文本用例等待实际胶囊出现后再点击查看，并复验。未使用固定 sleep，未放宽路径或文本断言。

@ 补全最终 Composer/fileTrigger 24 项通过；加上此前 parser 与 ChatNext 33 项，本批相关 57 项通过。lint 通过，主体实现 TypeScript --noEmit 已通过；最后增加的回归用例经过 Vitest/lint。无剩余验证进程。产品路由尚未启用，新版其余能力、旧版完整门禁和浏览器性能验收继续待完成。

## 54. T04 语音输入

- [x] 独立语音控制器统一权限申请、录音、转写、取消、释放状态；复用现有转写接口，补可选 AbortSignal，保留原调用行为。
- [x] 配置转写服务时使用 MediaRecorder；禁用服务时按浏览器 SpeechRecognition 能力提供原生路径。两者均在离页/取消后释放资源并丢弃迟到文本。
- [x] 录音和转写取得本地活动租约并上报；版本切换不能越过权限申请/录音/转写，冻结后不能新开麦克风。
- [x] 对接编辑器原生插入和快捷键，发送与录音冲突需明确处理，维持撤销与已有草稿，不查询全局 textarea。
- [x] 扩展必要的权限迟到、取消转写、浏览器结束和资源释放行为回归，原转写 API 回归也须通过。

源码核对：旧 WhisperSpeechButton 与 SDK useSpeech 未提供完整卸载资源释放逻辑，不能直接把它们当作新版生命周期所有者。新版独立实现控制器，不修改原组件。

语音控制器 7 项及既有转写 API 文件通过，覆盖授权迟到、取消后的晚到结果、大小/时长限制、原生结果去重与冻结门禁。Composer/ChatNext/历史优先 3 文件 39 项复验通过，录音禁止发送、保留原草稿插入文本和活动上报均有行为证据。首次 5 文件 80 项中 79 项通过，预览测试的共享 Response 已改为按接口生成；随后高负载复验仍遇到冷模块导入超过默认 DOM 查询等待，已改为等待实际动态导入完成，继续验证，不将其当作浏览器性能结果。语音主体 lint、TypeScript --noEmit 通过；新增输入用例的 no-this-alias lint 已修正。

## 55. T03 历史阅读位置

- [x] 新版独立滚动容器，首次历史可读后定位最近消息，不等待输入区或执行状态。
- [x] 上翻阅读时不跟随实时追加；保持底部时随内容增长，提供回到底部入口。
- [x] 更早消息插入和折叠尺寸变化恢复稳定阅读锚点；不读取旧 SDK DOM。
- [x] 提供视图自己的 capture/restore、scrollToBottom 与已加载消息定位接口；回归验证首屏、前插、流式增长和卸载资源清理。

此步骤不等同于完整有界窗口/newer 分页或 FC31 浏览器实测；这些项目仍单独待验收。

阅读位置最终定向 3 文件 26 项通过，包含前插锚点、停止自动跟随、展开控制位置、已加载键定位和 observer 卸载清理。页面与输入、历史优先此前相关 3 文件 39 项通过；新增滚动功能后首轮 47 项中 46 项通过，失败是冷预览导入等待，已显式等待动态导入并复验通过。TypeScript --noEmit 与定向 lint 通过。未运行 npm run build，未改后端，未启用产品默认新版入口，也未声称 FC31 已达到浏览器秒开。完整窗口/newer、真实 legacy 门禁和其余 FC 功能仍按总计划继续。

## 56. T04 Loop 模式提交与状态

- [x] 复用现有 /loops 目录读取和命令格式，模式目录同时用于 slash 与选择器；不写旧全局 useLoopStore 的当前模式状态。
- [x] 新版按 activation/agent/chat 保存选择与模式观察；明确 idle/starting/running/awaiting_user/unknown，迟到 status 不覆盖新提交。
- [x] 普通输入按选定模式准备，手写模式命令不重复前缀，其他 slash 保持原文；活动模式续写不重复启动。
- [x] 主输入和插件提交走相同模式快照；拒绝恢复选择，未知结果不当作 idle，终态重新读取模式状态。
- [x] 回归跨 scope、迟到状态、提交拒绝/未知及模式命令行为；历史展示不等待模式接口。

Advisor 模型双槽配置与退出操作单独继续，不将本步骤视为 FC12/FC13 全部完成。

Loop 本批最终 4 文件 33 项通过，追加旧 canonical chat 的迟到状态用例后，控制器 11 项全部通过（相关合计 34 项）。主输入与插件提交均断言传输 payload 中的 /goal 前缀；手写命令、其他 slash、拒绝恢复、unknown、草稿转 canonical 和持久模式续写均有证据。状态请求使用明确 X-Agent-Id 与 chat_id，不传非唯一 sessionId 查找会话；不写旧全局模式状态。首次 31 项中 30 项通过，失败是输入区冷导入尚未完成的 DOM 查询，renderWithComposer 已明确等待动态模块完成；历史优先专用用例保持原有延迟导入断言，不把此测试等待当作浏览器性能指标。定向 lint、TypeScript --noEmit、git diff --check 通过，无剩余验证进程。

实现边界：模式目录由 useCommandTrigger 同时供给 slash 与模式选择器；模式观察不是执行空闲凭证，未知执行结果仍由统一 execution 阻止重发。Advisor 双模型配置、awaiting_user 时退出 Advisor、实际主路由启用及浏览器验收仍待继续，不能据本批将 FC12/FC13 标为全部完成。

## 57. T04 Advisor 双模型与退出

- [x] Advisor 选择/活动状态下展示双模型配置，复用 provider 目录与 slot 编码；替代普通单模型控件，保留默认槽与不可用的已有选项展示。
- [x] GET/POST 显式指定 agent，界面说明配置为智能体级；写入持有 agent-settings 租约，离页后不更新别的会话。
- [x] awaiting_user 的 Advisor 可退出并选择其他模式；显式 canonical chat_id，settings 租约阻止发送/版本切换；迟到结果和不确定失败不伪造成功。
- [x] 回归模型写入作用域、并发/冻结、迟到读取、退出成功和失败，保留旧组件不改。

后端证据：/advisor-mode POST 保存 agent.json；/advisor-mode/session/exit 按 chat_id 找记录并拒绝 running（409）。此为现有接口能力，本批不改后端。

Advisor 首轮 5 文件 39 项通过；补控件替换、生产退出请求契约与状态限制后，控制器/配置 3 文件 21 项通过，再补离页 GET 的 abort/迟到回归。页面已有主输入/插件模式路径和历史优先用例仍通过。TypeScript --noEmit 通过，定向 lint 的一个非 DOM ref cleanup 警告已通过去除冗余 generation 自增解决并复验无警告；git diff --check 通过。

退出模式只在 awaiting_user Advisor 显示可切换选择器；成功回执前不切换，失败保留 unknown 并显示原因，可显式读取核对，不自动重复 POST。写入中的 Advisor 配置即使离页仍持有原 agent 租约到请求结束，旧响应不覆盖新页面。配置 API 为智能体级（界面已说明），没有伪造会话级模型设置。产品路由尚未启用，完整后续功能与浏览器验收继续待完成。

## 58. T04 Steer 追加指令

- [x] 显式 agent/chat transport，提交前读取当前 turn/can_steer；client_message_id 冻结后不自动重新 POST。
- [x] 新版独立控制器维护提交/accepted/applied/failed/unknown，可靠 ID/revision 合并回执；未知请求按原 turn 查询核对，不按相同文本猜测。
- [x] 新版专用会话存储仅保留未确认追加请求（不与原版交接），刷新后优先核对；存储受限时明确保留当前页保护。
- [x] 生命周期释放、冻结/并发、迟到状态、拒绝/超时和回执收敛行为验证。
- [x] 接入主输入/插件、附件和只读消息投影，保留运行中追加提示、回执展示与手动核对；主聊天轮询不阻塞历史可读。

B07：当前 GET /chats/{chat_id}/steer 会对无活动 control 的 accepted receipt 调用 fail_steers(invocation_lost)；历史 enrichment 也会调用该路径。前端可以限制命令入口和不额外启动执行，但不能声称这些现有 GET 在后端绝无持久副作用。本期不改后端。若需要严格纯读取观察契约，应后续拆分 receipt 查询与失败归并命令，并由执行生命周期或专门的受控恢复流程负责归并；此方案仅登记，不引入新的后端修改。

Steer 本轮完成 transport、控制器及统一 runtime/activation 集成。核心首轮 6 项通过；runtime/页面相关 3 文件 29 项通过（原命令额外指定的 activation.test.ts 不存在，实际不是 4 文件，activation 行为由 ChatNext 覆盖）。补普通发送受未知 steer 阻止、回执核对后恢复及存储不可用用例后，runtime/steer 2 文件 12 项通过；连同页面 19 项共 31 项相关证据。TypeScript --noEmit、定向 lint、git diff --check 通过。

未知请求使用新版独立 sessionStorage 键，返回页面只按原 turn/client_message_id 查询；不导入旧版 pending，不自动重发。离页后已发 POST 失败也不再写存储，避免覆盖新 visit 的记录。低版本 receipt 不覆盖高 revision。请求体复制在申请操作租约前完成，避免不可序列化扩展数据导致租约遗留。主输入/插件 steer 路由、回执消息渲染、主聊天轮询及可见存储限制提示仍待下一步；不能把控制器完成计为 FC17 完成。

## 59. T04 Steer 页面与收敛验证

- [x] 所有新版主输入/插件文本共用 activation.submitInput；入场状态检查和操作租约阻止切换/重复入场，旧 submitComposer 入口已移除。
- [x] 活动轮次追加原始内容和冻结附件，不应用新的 Loop 前缀或清理尚未用于普通提交的 pending 模型设置。后端仍运行但页面未连流时，追加接受后恢复展示连接。
- [x] 回执独立显示 accepted/failed/unknown、原因、核对按钮和存储不可用提示；完整 applied 用户消息用可靠 ID 和轮内 ordinal 补到时间线，不按文本去重，历史到达后收敛为一份。
- [x] 主聊天专有轮询：1.5 秒间隔，连续失败最多 3 次；空闲且未收敛时最多 3 次后等待显式核对/窗口 focus。卸载取消调度，readonly viewer 不挂载此 hook。
- [x] 主输入/插件追加、后端运行发现与恢复、图片附件、投影顺序/去重以及轮询停止均有定向行为证据。

首批 3 文件 29 项通过；投影和轮询接入后 6 文件 50 项通过。补后端运行发现与恢复后页面/投影 24 项通过，再将图片附件加到该场景，页面 22 项通过。类型复验暴露旧 TimelineMessage 与新 Message 的必需字段差异，已去掉直接断言，仅映射含明确 user role 和 content 的完整消息；先后修复类型重叠与 optional content 问题，最终 TypeScript --noEmit 复验通过，无剩余验证进程。定向 lint 与 git diff --check 通过。以上不替代真实后端/浏览器验收，FC17 总体仍需最终验收。

## 60. T04 审批卡片接入

- [x] 核对现有审批数据与命令语义：request_id 定位审批，root_session_id 仅校验根执行会话，不等于唯一 chatId。
- [x] 新版显式 agent 审批 transport，批准/拒绝保留 exact/similar 行为，失败不自动重发。
- [ ] 主聊天审批操作接入本地操作门禁、生命周期与未知结果核对；只读查看器不获得命令。
- [ ] 接入原卡片能力与插件 renderer，审批来源关联限制可见，不阻塞历史正文。
- [ ] 定向回归与真实后端/浏览器验收。

B08：console pending_approvals 与 /approval/list 仅提供 request_id、root_session_id、owner_agent_id 等字段，没有 canonical chat_id 或完整 user_id/channel 路由。/approval/approve 和 /deny 按 request_id 查找，再核对 root_session_id；X-Agent-Id 并不替代后端的归属验证。前端不能据此保证重复 runtime sessionId 下的 chat 归属。现有 /chats/resolve 接收 chat_id，也不能反查审批归属。后续最小后端方案：审批创建时保存 root_chat_id（以及 owner_agent_id），列表返回该身份，命令可校验所选 canonical chat_id；对子智能体沿根执行传递身份。此项仅登记，不修改后端、不把同 sessionId 的审批宣称为本 chat 独占。原卡片复用和可见降级策略仍需完成，FC14 未验收。

审批 transport 首轮 3 项行为测试与定向 ESLint 通过，涵盖显式身份请求、子审批 owner 核对、缺席与归属不符、业务拒绝及网络失败不重发。TypeScript 检查中；尚未接入运行时/页面，不作为 FC14 完成证据。

审批接口本批 TypeScript --noEmit 与 git diff --check 通过，无剩余验证进程。另已确认原 ApprovalCard 的 recheck 直接调用隐式上下文 commandsApi，插件审批 renderer 只提供 onResolved，无法报告操作进行中；下一步接入需处理这些边界，不能直接包裹旧卡片即声称新版本门禁完整。未运行 build、未改后端、未启用新版默认路由。

## 61. T04 审批操作控制器

- [x] 新版单请求控制器冻结审批身份，区分 pending/submitting/approved/denied/unavailable/rejected/unknown；仅显式核对才能解除未知结果的重复操作限制。
- [x] 请求期间持有 canonical chat 本地操作租约，版本冻结拒绝新请求，卸载中止连接但不提前释放尚未结束的请求租约。该 chat 仅用于本地门禁，不声称解决 B08 归属缺口。
- [x] 核对只读查询不能与决定并发；列表缺席不解释为批准；已确认终态不能被后续核对覆盖。
- [x] 延迟结果、408/500、失败核对、明确拒绝、请求身份冻结和切换保护有行为回归。
- [ ] 页面卡片连接控制器，将 unknown 报告给版本宿主，并接入插件处理；本控制器尚未挂载到主聊天，不能计为完整页面保护。

初轮 runtime/transport/gate 共 3 文件 16 项通过。补充终态不可回退及 agent-settings 双向门禁后正在复验。控制器不自动重试决定；重新进入页面后的待审批核对和插件旧 API 无操作中信号仍需在卡片集成阶段处理。

审批控制器最终定向 2 文件 13 项通过（加上本批未变 transport 的 3 项，共 16 项相关证据），定向 ESLint、TypeScript --noEmit、git diff --check 通过。无剩余验证进程。页面卡片、插件操作与未知状态向版本宿主报告仍未接入；整体目标保持进行中。

## 62. T04 新版审批展示与页面连接

- [x] 独立新版卡片消费控制器，保留批准范围、拒绝、剩余时间、工具参数/来源、应用详情与未知状态核对；不改旧版卡片。
- [x] 路由提供现有 pending approvals，独立 Suspense 不阻塞历史；会话局部卡片保留待核对结果，不因全局轮询移除而丢失 unknown。
- [x] 页面版本报告聚合审批状态；展示 B08 来源限制，不能声称根 session 匹配等于唯一 chat 匹配。
- [ ] 扩展定向组件/路由回归，核对旧插件 renderer 边界后再计 FC14 完成。

新版审批区域已接独立 ConversationRoute 的现有 ApprovalProvider 数据，ChatNext 通过可选审批数据输入保持可复用；组件局部保留观察过的请求直到终态确认关闭，避免轮询移除丢失未知结果。同 ID 的展示字段变化会更新，不仅比较 ID 列表。审批区域独立 lazy/Suspense、有界高度并使用主题边框变量，不遮挡正文。卡片/路由/首屏定向 3 文件 10 项通过，完整 ChatNext 定向 23 项通过（jsdom 的 pseudo-element 警告不影响通过）；lint 和 diff check 通过，最终类型复验中。插件 renderer、审批深链接定位、旧卡片字段复制与视觉/浏览器验收仍待补齐；产品 builtin route 尚未启用新版。

本批最终 TypeScript --noEmit 复验通过，无剩余验证进程。未修改旧版审批卡片、未改后端、未运行 build。审批插件接入与旧卡片剩余交互继续按 FC14 补齐，不标记总体完成。

## 63. T04 审批定位、复制与真实插件核对

- [x] 独立路由保留 `?approval=` 与 location.key，贯通新版页面到复用的审批队列；请求晚于路由到达时仍能选中并聚焦对应卡片。
- [x] 新版审批卡片补充检查详情/参数复制，报告剪贴板失败，保持可手动选择文本；不改旧卡片。
- [x] 扩展现有组件与路由回归，10 项通过，定向 lint 通过；类型检查中。
- [ ] 接入真实 Computer Use 插件 renderer 与专用命令状态，不能用通用 approve/deny 替代它的 session/always/deny 语义。

实际插件证据：`plugins/bundle/computer-use/frontend/src/index.tsx` 注册 `computer_use_app_access` renderer；通过 host.fetch 请求 `/computer-use/session/pending/decision`，body 含 session_id/request_id/decision，决策包括 session、always、deny。旧 renderer props 只有 approval/onResolved，不暴露提交中/未知状态。因此仅挂载旧 renderer 不足以满足版本门禁，通用卡片也不等价。下一步核对宿主请求路径的显式身份与生命周期集成，不通过 DOM 监听或替换全局 fetch 猜测操作。该缺口属于未完成前端工作，不作为删减 FC14 的理由，新版产品默认入口继续不启用。

审批定位/复制最终 TypeScript --noEmit、git diff --check 通过，无剩余验证进程。真实插件的 host.fetch 当前仍从全局 agent store 取默认身份；仅主输入已有显式绑定，不应将其误认为审批插件命令已受统一核心管理。下一步继续处理该接口，不提交推送、不改后端。

## 64. T04 插件审批宿主请求绑定

- [x] 在现有 host.fetch 入口绑定已展示审批 request_id，冻结 agent 与 session，普通/旧版未绑定请求保持现有行为。
- [x] 插件命令共用审批门禁和 unknown 状态；原始 Response 仍交给插件解析，不改写 session/always/deny 业务请求。
- [x] 卸载后旧插件回调不可退回全局 agent 发请求；旧清理不能注销新的绑定。
- [ ] 接入 renderer/异常隔离和显式核对，保留现有插件接口；扩展既有 host.fetch 与审批行为测试。

插件 renderer 已按 sourceType 最后注册者选择，转换数据独立复制 toolParams，异常边界不回落到语义不同的通用决定；Computer Use 插件未注册/曾存在的 renderer 卸载时显示不可用，避免误用通用审批命令。绑定 host.fetch 的 JSON POST request_id 和 session_id 后显式使用 owner agent，原始业务 body/Response 保持不变。插件自行确认 onResolved 前，HTTP 2xx 仍视为未知，不猜测业务成功；核对按钮使用核心读取接口。退出绑定留下关闭标记，使旧插件回调不能退回普通请求；新绑定可重新接管同一 ID，旧 cleanup 不影响它。

初轮 host.fetch/runtime/组件 3 文件 21 项通过，lint 与 TypeScript --noEmit 通过。新增插件响应/失败回归正在验证。当前组件覆盖使用注册探针模拟真实 Computer Use 的专用请求形状，尚未运行真实插件源组件或浏览器验收；实际插件测试仍需补。任意插件绕过 host.fetch 直接调用浏览器 fetch 的请求不在该管理契约内，不声称能自动跟踪。未新增旧/新格式兼容层、未替换全局 fetch、未改后端。

新增插件响应与失败状态回归完成：runtime 7 项通过，本批相关共 23 项证据，新增测试 lint 通过；无剩余验证进程。真实 Computer Use 源组件加载、门禁与失败后恢复仍是下一步，不把探针测试写成现有插件验收完成。

## 65. T04 真实 Computer Use 源组件验证

- [x] 在现有审批组件测试中加载真实插件源组件，保留真实 React/Antd、注册入口和 host.fetch，网络层受控。
- [x] 验证插件专用决策、未知结果核对恢复、显式 owner agent 和提交期间切换门禁。
- [x] 若核心核对后插件本地失败状态仍阻挡操作，仅在确认 pending 后重建插件展示，不重发决定。
- [x] 记录真实组件验证与浏览器验收边界，不将受控网络当作后端验收。

真实插件验证先修正了测试模块加载方式（动态路径被 Vite 按服务路径解析），随后静态加载源组件复现真实恢复缺口：核心 check 返回 pending 后，插件自己仍保留 failed，导致批准按钮不恢复。仅在 check 明确返回 pending 后增加插件展示 revision，重建其局部状态与请求绑定，不自动发送决定；真实组件回归转绿。最终现有审批组件文件 5 项通过，包含真实插件失败→核心核对→用户重新选择 session→专用 POST→onResolved，并验证 owner agent 与提交期间门禁。定向 lint、diff check 通过，TypeScript 复验中。

以上测试使用真实 Computer Use 源码/React/Antd/注册入口，但 HTTP 响应受控，不能替代真实后端、浏览器或系统应用授权验收。未修改插件源码或后端。

类型复验发现静态 import 把插件独立项目加入主前端类型检查，导致插件设置页 Switch/Table 的现有独立 host 类型与主前端类型不匹配。改用 Vite import.meta.glob 精确加载同一个真实源模块，保留插件独立编译边界；没有 mock/复制该审批组件，也没有修改插件或禁用类型检查。真实源组件 5 项再次通过，lint 与 diff check 通过，最终主前端类型检查仍在运行。

本批最终 TypeScript --noEmit 通过，无剩余验证进程。真实插件组件级恢复证据已补齐；真实后端、浏览器与 FC14 整体验收仍待进行。Goal 保持 active，未启用默认新版入口、未改后端、未运行 build。

## 66. T05 只读会话历史查看入口

- [x] 明确目标 agentId/chatId/可选 turnId，仅持有 ReadOnlyHistorySource 与 history window，不创建 ConversationRuntime 或发送/停止/恢复连接。
- [x] 独立生命周期支持历史加载、分页、刷新、切换目标取消与迟到结果隔离。
- [x] 有 turn 身份则精确过滤；缺少关联时明确会话级历史降级，不把 run_id/sessionId 伪装为 chatId。
- [x] 复用 ExecutionViewer 与文件预览，保留只读界限；扩展现有 viewer 测试。
- [ ] 后续将有可靠 canonical chat 关联的子执行/收件箱入口接到此组件，独立 inbox run 事件另行适配，不能计为完整收件箱完成。

新增 ReadOnlyConversationViewer 只持有 createHistoryWindow；目标改变以明确身份重建，不跟随全局 selectedAgent，也不创建普通 ConversationRuntime。现有 ExecutionViewer 测试增加精确执行过滤、分页、无命令 UI、跨 agent 迟到数据隔离与缺少 turn 元数据的显式降级。viewer/historyWindow 共 25 项通过，lint/diff check 通过，类型检查中。文件预览复用既有只读实现，尚未验证真实子执行/收件箱页面嵌入与只读复制能力，不计为 T05 完成。

来源核对补充：cron/heartbeat 的 inbox trace meta 主要提供运行 session/user/channel 和 job/source，并不保证 canonical chatId/turnId；run_id 是独立轨迹身份。下一步应给展示投影明确的 trace 来源身份并复用 renderer，不将 run_id 填进 ConversationRef.chatId，也不因缺少 chat 关联丢弃原有轨迹事件。B07 关于现有历史 GET 的后端归并副作用仍适用，不把前端无命令接口宣称为后端零副作用。

本批只读入口最终 TypeScript --noEmit 通过，无剩余验证进程。仅完成可复用历史入口；独立 inbox trace 投影、实际入口嵌入和浏览器验收仍待完成。未改后端、未运行 build、未启用产品默认新版入口。

## 67. T05 展示身份与独立轨迹

- [x] 为共享展示投影定义会话/收件箱运行身份，canonical HistoryRecord 不改语义；不新增 sessionId/chatId 格式兼容层。
- [x] 工具配对与折叠分组按来源隔离，保留主聊天调用方具体身份类型。
- [x] 保留会话计时 key，轨迹计时使用独立 run 身份，禁止跨来源串联。
- [ ] 扩展既有 viewer 行为回归，之后接收件箱事件适配与只读入口。

展示模型新增 ExecutionRecord/InboxExecutionRef，仅供 renderer/投影使用，HistoryRecord 的 canonical chat 语义和写入路径未改。ExecutionViewer、工具配对、过程分组保留输入记录泛型，主聊天回调仍推断准确 ConversationRef；轨迹来源以 inbox-run/agentId/runId 隔离，未伪造 chatId。视图组 key 保留器仅依赖实际需要的 record.key。既有 viewer/timeline 2 文件 22 项通过，lint/TypeScript --noEmit/diff check 通过。

额外核对发现工具分组只需要可靠 turn_id，不应要求持久化后的 turn_seq；已改用现有 getTranscriptTurnId，回归覆盖未持久化 turn 元数据下相同 call_id 不跨执行配对。最后这项新增用例与 lint 正在复验。独立 inbox 事件适配、实际入口及浏览器验收仍待完成。

最后补充的 turn_id 隔离用例复验通过：viewer 17 项、定向 lint 通过，无剩余验证进程。共享展示身份层已完成该步；不将其宣称为收件箱实际入口或 T05 整体验收完成。

## 68. T05 收件箱原始轨迹适配

- [x] 把现有 inbox trace 事件转为独立 run 身份的展示记录，拆分多内容块，保留未知事件与原始字段，不改持久数据。
- [x] 工具使用明确 call/tool_use ID 配对，缺失或冲突时保持独立；重复文本/重复消息 ID 不丢失事件。
- [x] 复用主聊天 ExecutionViewer，读取接口仅 GET，显式目标与 AbortSignal，校验返回 run_id，刷新/换目标不接纳迟到数据。
- [x] 不用 trace.at 伪造工具耗时，不凭 session 元数据猜 chatId；覆盖真实协议形状与组件只读行为。

独立 inboxTrace 投影将 AgentScope text/thinking/tool_use/tool_call/tool_result 规范到共享展示类型，未知块/无内容的事件保留为可展开原始数据；仅 assistant 文本沿用既有内部 headline 过滤。记录 key 使用明确 run 身份及保存序列位置，不以重复消息 ID 或文本去重。InboxExecutionViewer 仅依赖 ReadOnlyInboxTraceSource，GET /console/inbox/traces/{run_id} 使用显式 agent/取消信号，无恢复 POST、标记已读或其他命令。刷新失败或 run_id 不匹配保留当前可读快照。

扩展既有 ExecutionViewer 文件，19 项通过，包括真实轨迹块形状、缺失调用 ID 不配对、重复保留、未知事件保留、跨目标取消/迟到隔离和返回身份检查；lint、diff check 通过，类型检查中。实际 Inbox 页面入口、文件预览入口/复制与浏览器验收仍待补齐，未将此步算作完整收件箱改造。

收件箱轨迹适配最终 TypeScript --noEmit 通过，无剩余验证进程。未改现有 Inbox 页面或后端；下一步继续实际入口及只读交互，不标记 T05 完成。

## 69. T05 只读交互与 Inbox 实际入口

- [x] 会话/收件箱共用只读内容组件，提供当前快照复制和文件预览，不传入执行/插件操作命令。
- [x] Inbox 详情添加独立新版查看入口，仅在消息自身同时提供 agentId/run_id 时展示；原轨迹保留，无全局 agent 猜测。
- [x] 新组件按需加载；复用既有测试验证复制、取消与入口行为，不改旧 Chat 页面。

Inbox 详情标题中增加可选入口，独立只读抽屉按需加载，关闭即卸载请求/查看器并返回既有详情。现有 Inbox 页面仅增加 import 与入口 7 行，未重写消息处理或原轨迹。缺少通知自身 agent/run 身份时不显示入口；不以当前选中 agent 补全。ReadOnlyExecutionContent 统一当前快照复制与预览，复制文本抽取复用既有 copyText 逻辑，不复制未加载历史，不授予分叉/发送/停止权限。

首轮 viewer、Inbox 入口、Inbox 页面与主聊天 timeline 共 4 文件 60 项通过，定向 lint、TypeScript --noEmit、diff check 通过。补充只读文件点击→懒加载预览的定向回归正在运行。这里是实际页面接线及组件级证据，浏览器/真实通知轨迹验收仍未执行；子智能体入口继续待接，不将 T05 或整体目标标记完成。

补充只读快照复制/文件预览用例通过（1 项定向，其余 19 项未重复运行），新增测试 lint 通过；jsdom pseudo-element 警告不影响结果。无剩余验证进程，未运行 build、未改后端。下一步推进子智能体只读入口与剩余主聊天能力，真实浏览器验收仍待完成。

## 70. T05 子智能体只读入口

- [x] 为侧栏 subagent 会话提供可选只读历史操作，不改变原会话点击/发送行为。
- [x] 独立抽屉先用现有 resolveChat 确认 canonical chat 与所属 agent，再挂载只读历史；不使用 parent/root session 猜执行关系。
- [x] 抽屉关闭取消解析/读取，不切换全局选中 agent，不发送 stop/resume 等命令。
- [x] 扩展既有菜单/侧栏与 viewer 测试；仅展示会话级子智能体历史，精确子执行定位仍取决于可靠 ExecutionRef。

SessionItem 增加可选只读操作回调，SidebarSessionList 仅对 source=subagent 且现有列表提供 backend ID 的条目传入，点击捕获该 ID 后按需加载独立 SubagentHistoryPreview。抽屉通过现有 resolveChat 验证目标 canonical ID/owner，再将明确目标交给只读 viewer；不依赖所选 agent，也不把父/根运行 session 当作单次执行关系。菜单/侧栏生产接线分别新增 14/28 行，原 Chat 页面未改。

首轮 3 文件 75 项中 74 项通过；唯一失败为新增侧栏测试夹具只有 default 组，子智能体行没有渲染，已补真实 subagents 分组后复验中。TypeScript --noEmit 与 diff check 通过。定向 ESLint 无错误，SidebarSessionList 原有 toggleDateGroup useMemo 依赖警告仍存在，已对照 HEAD 确认非本轮引入，未扩大修改。

侧栏修正测试夹具后 33 项全部通过，新增测试 lint 通过；加上首轮已通过菜单/viewer，本批 75 项相关行为证据均通过，无剩余验证进程。真实浏览器/真实子会话验证仍待完成；不把会话级历史入口宣称为精确单次子执行定位。未改后端、未运行 build。

## 71. 历史优先独立回归复核

- [x] 复核历史正文不依赖输入区模块及状态查询完成。
- [x] 修正既有慢状态用例对输入区同步就绪的假设，先断言正文可读，再独立等待输入区；不修改生产加载顺序。
- [x] 定向复验并记录结果；浏览器秒开实测仍单独待验收。

首次独立运行：延迟编辑器用例通过，慢状态的两种离页分支在同步查询 textbox 处失败，失败 DOM 中真实历史正文已可读。

最终两文件定向 3 项通过（21 项不匹配本次筛选而跳过），覆盖延迟编辑器、慢状态查询及离页迟到结果；补入既有 steer 测试传输，避免无关真实网络请求。定向 ESLint、git diff --check 通过。本批仅调整既有测试，未修改生产代码，不将单测执行时长当成首屏性能证据。

## 72. 会话级用量状态迁移

- [x] 提取既有纯用量解析逻辑，新旧页面共用，旧 SDK 卡片补丁及全局 store 保留在旧页面。
- [x] 新版核心接收历史元数据及尾随 turn_usage，保留 context-only 更新，独立会话隔离。
- [x] 扩展既有回归覆盖尾随事件、历史恢复及会话隔离，验证旧解析行为。
- [ ] 后续接入输入区用量展示、压缩操作与执行提示，并完成实际页面验收。

本批已接入输入区只读用量详情：上下文比例/额度、输入输出及总 tokens、模型、估算标记和已报告的会话缓存命中率。使用会话 read snapshot，不读取旧全局 store；历史用量仅在历史 records 变化时重算。尾随用量优先于可能滞后的历史刷新；回放用量在 replay_end 后发布，过期连接/卸载事件忽略。旧解析与核心定向 57 项通过，接入页面后页面/历史优先/核心 31 项通过（有重叠，不相加宣称独立用例数）。定向 lint 与 git diff --check 通过，最终类型检查仍运行。压缩操作、模型切换额度、实时缓存累计、回退/压缩提示及浏览器验收尚未完成。

本批最终 TypeScript --noEmit 通过，无剩余验证进程。未运行构建、未改后端、未启用产品默认新版入口。Goal 保持 active，后续继续完整功能迁移与实际验收。

## 73. 输入区上下文管理命令

- [x] 将 /compact 与 /new 按 main 的后端命令语义接入新版统一提交准备与身份绑定，不清空正在编辑的草稿或附带未提交附件。
- [x] 管理命令仅在已确认会话空闲时执行；点击后的新鲜状态核对若发现运行中则拒绝，不转为 steer。
- [x] 扩展既有页面回归验证命令请求、草稿保留、忙状态竞争及失败反馈。

上下文详情增加压缩/新上下文按钮，仅 native 且已有 canonical session 可用；运行、unknown、设置更新与本地提交在途时禁用。管理命令仍经 submitInput 的 prepare 租约和新鲜状态核对，requireIdle 约束阻止运行中转为 steer；不读取或清空编辑器草稿，附件 capture 使用空 ID 列表。已有页面用例扩展验证两个命令、canonical 身份、保留草稿和后端运行竞争时无 send/steer；页面及历史优先 28 项通过，lint 与 diff check 通过。最终类型检查仍运行。压缩过程/模型回退展示及实际浏览器验收尚未完成。

本批最终 TypeScript --noEmit 通过，无剩余验证进程。未执行构建、后端变更或提交推送。完整 Goal 保持 active。

## 74. 模型回退和附件省略提示

- [x] 复用既有纯元数据解析，增加无命令的展示组件；消息元数据随消息展示，响应元数据保留响应级归属，不伪造持久消息。
- [x] 新版主聊天和只读执行查看器复用，错误格式不影响正文；按事件精确字段去除同一 payload 内重复回退项。
- [x] 扩展既有查看器和页面回归，核对真实嵌套元数据及实时响应。

本批 ExecutionNotices 共用现有 fallbackNotice 纯解析器，显示模型来源/目标/原因及媒体省略数与原因。文本消息携带提示时在共享 ExecutionViewer 展示；主聊天响应元数据作为独立提示展示，不写入 history、不增加 system 消息。去重仅限同一 payload 内完整字段相同的事件，不做跨消息文本去重；响应与持久消息是独立来源，可能各自展示。四文件首次 57 项中 56 项通过，失败为只读用例未初始化 i18next 导致插值未展开；该用例改用局部实例及真实中文资源，查看器全文件 22 项复验通过。lint、diff check 通过，最终类型复验仍运行。压缩过程提示、context_reset 用量清零、完整浏览器验收仍待推进。

本批最终 TypeScript --noEmit 通过，无剩余验证进程；未构建、未改后端、未提交推送。Goal 保持 active。

## 75. 上下文重置的用量收敛

- [x] 新版按明确 context_reset 元数据重置用量，不凭 /new 提交结果推断成功；保留已知额度，不伪造默认额度。
- [x] 历史恢复和实时更新共用归并逻辑，阻止清零后回退到更早用量；后续真实用量可覆盖。
- [x] 扩展既有核心/回放测试验证清零、迟到历史及后续用量。

新增新版 domain/usage 归并器，支持直接/嵌套 metadata、历史零上下文用量与明确 context_reset。流开始以当前会话用量作为基线；清零状态整体优先于滞后历史，避免 null 通过字段 fallback 恢复旧 tokens。同一实时消息重复携带 reset 不重复清零；回放未完成仍保持原展示。核心和页面四文件 56 项通过，lint 与 diff check 通过，最终类型检查仍运行。未修改旧版重置逻辑；模型切换额度、实时累计缓存及压缩过程反馈仍在后续范围内。

最终 TypeScript --noEmit 通过，无剩余验证进程。完整 Goal 保持 active，未运行构建、未改后端、未提交推送。

## 76. 当前模型额度的展示归属

- [x] 设置组件仅发布当前作用域 ThinkingView 的有效额度；跨会话迟到结果不覆盖，Advisor/非 native 不沿用单模型额度。
- [x] 输入区按当前选择的额度重算比例，保持历史用量不变；未知额度明确未知，不回退成旧模型额度。
- [x] 扩展既有配置/页面回归并验证类型。

已接 onMaxInputLength 展示出口：undefined 表示尚无当前单模型观测（可展示历史额度），null 表示当前模型明确未提供有效额度（禁止退回旧模型额度）。配置作用域变化后忽略旧 onView 回调；Advisor 不复用单模型选择值。用量组件保持历史快照不变，仅重算展示比例，未知 tokens/额度显示 —。配置、模型、主页面及历史优先四文件 36 项通过，lint 与 diff check 通过，最终 TypeScript --noEmit 仍在运行。

本批最终 TypeScript --noEmit 通过，无剩余验证进程。完整 Goal 保持 active；未运行构建、未改后端、未提交推送。

## 77. 原版录音活动接入切换门禁

- [x] 原版宿主自有 Whisper 按 canonical 页面作用域持有 record 租约，覆盖授权等待、录音与转写；冻结时不申请麦克风。
- [x] 卸载取消请求、清理媒体轨道，拒绝迟到授权/转写向新页面写入。
- [x] 扩展现有录音测试，保留本地化行为。

核对 SDK 公开类型：sender actionAffix 提供 value/loading，attachments 接受 UploadProps.onChange，可用于后续原版状态报告；allowSpeech 仅布尔值、SenderComponents 仅 input，内置浏览器语音没有状态出口。本步骤不将原版门禁宣称为完整，也不启用默认路由。

原版 Whisper 保留原 UI/错误提示，增加显式 scope 与录音生命周期租约；页面按 queueKey 挂载作用域，转写使用已有 AbortSignal API。录音与 gate 两文件 11 项通过；原 ChatPage 的既有渲染用例扩展校验作用域，首轮因 React 调试调用的空 props 使 lastCall 断言失效，改为检查实际带 props 调用后定向 1 项通过。录音文件 lint、diff check 通过，最终类型复验仍在运行。SDK 内置浏览器语音状态、完整原版输入/附件登记和版本宿主实接仍未完成。

本批最终 TypeScript --noEmit 通过，无剩余验证进程。完整 Goal 保持 active；未构建、未修改后端、未提交推送，默认产品路由仍为原版。

## 78. 原版浏览器语音的可观测入口

- [x] 共享 ConversationSpeechInput 支持显式 browser 模式，跳过重复服务配置读取。
- [x] 原版仅替换 SDK 内置浏览器语音入口，复用当前文本插入回调与统一语音控制器；Whisper 路径保持。
- [x] 扩展原页面既有回归核对 scope/模式及不重复显示 SDK 语音；复验语音生命周期。

原版浏览器语音使用共享 ConversationSpeechInput 的显式 browser 模式及 createSpeechInput，关闭 SDK allowSpeech，复用已有 handleWhisperTranscription 插入流程；支持快捷键、录音活动租约与卸载取消。浏览器不提供识别 API 时不展示入口。语音/输入区 28 项及旧页面定向 2 项通过。首轮类型检查发现显式初始化时缺少 undefined 联合类型，已修正并复验中。共享组件 lint 通过；旧页面 lint 42 errors/18 warnings 与 HEAD 逐项按 rule/message 计数比对，均为既有问题、无新增。完整原版输入/附件状态登记仍未完成，未启用默认新版入口。

最终 TypeScript --noEmit 与 diff check 通过，无剩余验证进程。完整 Goal 保持 active，未构建、未改后端、未提交推送。

## 79. 原版输入与附件的公开接口观察

- [x] 页面私有输入观察摘要按 queueKey/refreshKey 隔离；通过 actionAffix 公开 value/loading 记录就绪、未发送文本和修订号，不读取 DOM/SDK 私有状态。
- [ ] 补齐附件摘要的可靠来源。
- [ ] 汇总执行、录音、过渡、编辑弹窗及未决提交，并注册版本宿主；当前未注册，旧版切换仍保守阻止，不启用默认路由。

实际 SDK 源码核对修正：useAttachments 的外部 onChange 仅由 Upload 控件触发，粘贴/拖拽的 uploadFile 和发送清空的 setFileList 不触发；配置中的 itemRender 只传给 showUploadList=false 的 Upload，实际 Attachments header 仅接 items/onChange。因此撤回 itemRender 方案并删除对应无效实现/测试，不以组件 mock 通过宣称 SDK 集成成立。公开 sender actionAffix 的 value/loading 则确实沿原 Sender 传递，保留这部分接线。

附件可行方向需在后续核对：优先采用宿主已有上传生命周期形成保守摘要（允许多一次丢弃确认，不能漏报），如要求精确附件删除/清空则需 SDK 提供完整受控状态出口；不得修改 node_modules 或读取私有状态。该限制属于前端 SDK，不要求后端变更。

输入观察用例覆盖挂载就绪、文本修订、loading 与卸载；旧页 actionAffix mock 补全真实公开 value 字段。最终定向复验与类型检查运行中。

输入观察最终宿主文件 6 项通过；拆分文件时曾仅大小写不同造成 macOS 模块解析失败，已将纯状态文件改名 legacyComposerState.ts，重新验证通过。旧页面接线定向 2 项此前通过；最终类型复验仍运行。无效附件 itemRender 接线已完全删除。

最终 TypeScript --noEmit、观察模块 lint 与 diff check 通过，无剩余验证进程。完整 Goal 保持 active；未构建、未改后端、未提交推送。

## 80. 原版版本状态登记

- [x] 汇总公开 SDK execution 事件/初始快照与输入 loading；断流或接受结果未知不按空闲处理。
- [x] 上传尝试保留可能存在附件的标记，缺少完整删除通知时允许额外丢弃确认，不漏报；长文本粘贴选择期间禁止切换。
- [x] 旧页面注册本地状态摘要，结合已有录音/上传/提交租约与后端新鲜状态检查；扩展回归。

这是保留旧 SDK 接口限制下的 fallback 页面适配，不为新版数据格式增加兼容层。附件标记仅在当前旧页面访问内保留，切换离开会销毁，不交接文件或草稿。

旧页已通过 useConversationVersionState 登记 canonical scope，本地摘要包括输入就绪、SDK execution 初查、loading、IME/长文本弹窗、语音、未决 steer/旧队列及停止中状态。SDK subscribe 的新事件优先于迟到 getActiveRun；异会话和卸载后事件忽略。上传尝试增加内容 revision 并保留 possibleAttachments，本次访问内不因缺失删除通知误清零；宿主确认明确说明即使已删除附件仍可能要求确认。

首次四文件 192 项中 181 项通过、11 项旧恢复测试失败：新执行观察无条件增加 getActiveRun 调用，消耗了原测试的一次性结果。改为仅挂载 ConversationVersionStateContext 时启用观察，独立原页面保持既有路径；原 ChatPage 全文件复验 151 项通过，其他三文件已通过。真实 SDK LongTextPaste 集成验证 actionAffix 的真实 value 变化与粘贴弹窗状态；不采用无效附件 itemRender。旧页面/coverage/长文本 integration 的 lint 与 HEAD 比较分别 18/42/1 项，无新增；新增模块 lint 通过。最终类型复验仍运行。unknown 显式退出、版本宿主实际浏览器交互及整体功能验收仍待完成，产品默认路由不变。

本批最终 TypeScript --noEmit、diff check 通过，无剩余验证进程。完整 Goal 保持 active，未构建、未改后端、未提交推送。

## 81. unknown 的显式放弃跟踪切换

- [x] 本地来源明确声明普通执行已结束且可放弃跟踪；审批、steer、创建未知和本地活动不进入此例外。
- [x] 独立按钮先冻结并核对 idle，再显示明确确认；确认后复核本地状态及 idle，不重发、不取消后端、不改接收结果。
- [x] 扩展宿主/门禁回归覆盖取消、状态变化、无 canonical chatId、运行中与在途请求。

门禁与宿主首批四文件 62 项通过；包含真实运行时未知提交退出及审批未知禁止退出的新版页面/历史优先两文件复验 30 项通过，TypeScript --noEmit、页面测试 lint 与 diff check 通过。确认前后各核对后端 idle；退出仅销毁本地跟踪，结果仍为 unknown，没有 stop、resume 或重发调用。真实浏览器切换验收尚未完成。

## 82. 已有会话历史优先可读（高优先级）

用户补充：点击已有会话或刷新，优先让历史消息可读。此项优先于输入区、配置及执行状态初始化完成。

- [x] 已有实现保持历史读取与执行状态查询并行，历史区域独立于输入区懒加载边界。
- [x] 扩展现有首屏回归：输入区代码与执行状态请求同时未完成时，真实历史仍可读；解除等待不清空历史、不意外发送。
- [ ] 浏览器分别测量点击已有会话与刷新，从操作开始到真实历史内容首次可读；骨架屏、加载文字和仅页面外壳不算通过。沿用 FC31 的 ≤1000ms 标准，记录网络/后端等待和前端耗时，不以单测替代实测。
- [ ] 核对冷启动路由解析与页面代码加载的串行等待，完善长历史首屏窗口；保持 canonical 身份确认与跨会话隔离，不为提速猜测 sessionId。

目前默认产品路由仍为原版；本节不宣称新版已上线或“秒开”已验收。

补强后的历史优先用例定向 1 项通过（输入区模块及状态查询同时挂起，先出现真实历史；输入区随后就绪、状态最后返回，历史持续存在且无发送）。对应 lint 与 diff check 通过。浏览器时延采样及路由加载优化仍待完成，完整 Goal 保持 active。

## 83. 新版代码与身份解析并行

- [x] 仅新版路由选中时，在身份解析期间预加载页面模块；确认身份前不挂载页面、不发历史或执行请求。
- [x] 保留现有 lazyWithRetry 的错误展示/恢复路径；预加载失败不产生未处理拒绝，不自动循环重试。
- [x] 扩展现有路由回归验证身份未返回时模块已加载但页面未挂载，旧版偏好与身份隔离保持；执行相关类型和 lint 检查。

新版 NextRouteContent 挂载时预加载页面模块，与已有身份解析并行；真实页面仍只在 canonical 所有者确认并同步后挂载。模块预加载拒绝被消费，实际挂载仍通过原 lazyWithRetry 和边界处理。没有新增缓存协议、后端请求或默认路由变更。路由/身份解析/历史优先三文件 15 项通过，TypeScript --noEmit、lint、diff check 通过；随后补充“记住原版时不加载新版模块”的同一用例，路由文件 8 项复验通过。

继续检查发现 historyWindow.loadOlder 当前会累计合并全部记录，尚无窗口上界或向新页导航；FC18/FC31 的长历史有界窗口仍是明确未完成项，不以此次加载并行优化替代。完整 Goal 保持 active。

## 84. 长历史有界窗口与双向阅读

- [x] 历史正文最多保留三页，单页沿用现有五条/后端片段限制；仅保存轻量游标用于向较新页重读，不缓存无限正文。
- [x] 跨页快照不一致、请求失败、迟到返回仍保留当前窗口；refresh 重置到最新，不能把不同快照拼接。
- [x] 主页面和只读查看器接入较新消息/返回最新；浏览旧窗口不拼接不连续的实时记录，执行跟踪不停止。
- [x] 扩展历史、运行时和页面回归；完成相关类型/lint 检查。用户消息索引导航和真实滚动性能仍另行验收。

历史窗口仅保存三页原始记录并从保留页重新合并片段；移出窗口的正文不隐含保存在合并消息中。较新页复用之前请求的 before 游标，轻量游标栈随阅读深度增长，refresh 清空。快照不一致或失败保留当前记录与游标；新 refresh 中止旧导航并拒绝迟到结果。此上界针对分页历史，不丢弃尚未确认的执行数据。

浏览旧窗口时主时间线不拼接最新实时/steer记录，执行跟踪继续；执行结束的自动历史刷新不打断旧窗口阅读。主页面提供较新页和返回最新，成功返回才滚到底；只读查看器提供较新页和返回最新历史，仅调用读取接口。当前用户消息索引跳转与真实浏览器锚点/性能仍待验收。

首批五文件 71 项通过（最初命令中 activation.test.ts 路径不存在，实际只运行五文件，不将其计入验证）；新增两项页面路径通过。片段淘汰/只读查看器两文件 35 项通过；调用方、阅读位置与主页面五文件 45 项通过。测试曾用 Array.at 导致当前 TS lib 检查失败，已改为下标，首次修复后类型通过；合并重复 refresh 入口后的最终 TypeScript --noEmit 也已通过。相关 lint 与 diff check 通过。

完整 Goal 保持 active：未修改后端、未构建、未提交推送、未启用默认新版路由；FC18 索引导航、FC31 浏览器实测及其余 main 功能对齐仍需继续。

## 85. 用户消息索引的显式作用域读取

- [x] 扩展已有 getChatUserMessages 请求参数，允许显式 agentId，保持原调用行为。
- [x] 新版只读索引源与索引状态按 canonical agentId/chatId 隔离；按需读取、分页可靠身份去重、错误保留、取消迟到与快照变化处理。
- [x] 扩展已有 API/传输测试及必要索引状态回归，检查类型和 lint。
- [ ] 后续接目录/前后用户消息导航、游标定位、取消导航与真实滚动验收；此项完成前不宣称 FC18 全部完成。

源码核对：后端索引 anchor 是目标 turn_seq + 1 的不透明 before 游标，返回索引按时间升序；消息接口可能因片段限制只返回该轮后缀，因此后续定位必须按真实身份持续读片段，并允许取消，不能假定一次请求即含用户正文。after_message_id 是“目标之后的轮次”，不能用于获取目标本身。

当前完成按需索引状态与显式传输，尚未挂入页面；不引入首屏请求。索引仅按 message_id 合并重叠项，同文本保留；快照不一致保留目录并要求刷新，重复游标终止分页，刷新替换旧目录，作用域冻结及卸载取消拒绝迟到响应。API/传输/索引三文件 44 项通过，lint、diff check、TypeScript --noEmit 均通过。导航 UI 和定位仍待接入，完整 Goal 保持 active。

## 86. 可取消的目录定位与页面接入

- [x] 窗口支持按索引 anchor 替换读取，并按真实消息身份读取缺失前缀，正文仍保留三页。
- [x] 新选择、取消、分页、返回最新及卸载均终止旧定位；错误保留可读窗口，不循环同一游标。
- [x] 目录按需读取，接前后项、目录选择与取消；主页面定位采用自有 viewport 稳定行键，不读取旧 SDK DOM。
- [x] 扩展窗口/页面/目录行为回归，检查类型和 lint。

historyWindow.seek 使用后端 anchor 替换窗口，然后按消息 id（或可靠 client_message_id）查找用户消息且确认分片前缀从 0 开始；找不到时沿 next_before 继续读取，每次发布仍保留三页。重复游标、错误、取消、新选择、分页/refresh 和卸载均结束旧意图。目录定位窗口以 anchored 标记区别最新窗口，不伪造通往最新的游标；只有确实保留较新页游标时展示较新分页按钮，始终允许返回最新。自动执行刷新在定位中也不抢占窗口。

主页面接入独立 ConversationNavigation：打开目录才发索引请求，支持目录选择、前后项、较早索引、错误重读及显式取消。按 canonical scope 重建所有者，支持 StrictMode；使用自有 viewport 行键定位，重复选择同一项也重新定位。尚未补齐随手动滚动更新当前目录项、滚动手势主动取消待定位以及实时用户消息加入目录；这些仍属于后续 FC18 验收，不能将当前目录入口视为完整通过。

历史/运行时/主页面/首屏四文件 54 项通过；目录两项通过；完整页面按需打开目录→canonical anchor→返回最新定向 1 项通过，没有 send/stop。生产及核心测试 lint、diff check、TypeScript --noEmit 已通过；新增页面用例后的最终类型复验与 lint 也通过。完整 Goal 保持 active，未构建、未改后端、未提交推送，默认路由仍未切换。

## 87. 阅读位置同步与手势取消定位

- [x] 自有 viewport 发布当前用户行的稳定键，目录按真实消息 id 同步当前位置；回复流变化不触发索引网络刷新。
- [x] 滚轮、触摸、指针和键盘交互取消待定位，并使目录拒绝迟到反馈；程序化滚动不误取消。
- [x] 扩展既有阅读位置、viewport、目录和页面回归；验证类型与 lint。

自有 request 行暴露稳定 user 标记，readingPosition 根据视口顶部之前的用户行（底部选择最后用户行）发布当前键。主页面映射真实消息 id 给目录；只在键变化时发布，目录高亮变化不重新读取索引。对当前未加载进索引的用户项不猜测位置；实时用户项合并仍待完成。

viewport 的 wheel/touchstart/pointerdown/keydown 取消定位并递增交互版本，目录同步丢弃待定位和迟到反馈。scroll 事件只更新阅读位置，避免程序化定位自我取消。等待返回最新期间发生新交互时，也不再执行迟到的强制滚底。

首批四文件 44 项通过；完整页面“定位未返回→滚轮→请求取消→迟到响应拒绝且无误导错误”定向 1 项通过。首轮类型/lint 通过；追加延迟返回最新滚动用例后的 Timeline 文件 6 项、最终 TypeScript --noEmit、lint 和 diff check 均通过。真实浏览器滚动位置及 FC31 仍未验收，实时目录项与其余 main 功能对齐继续进行。完整 Goal 保持 active；未构建、未改后端、未提交推送。

## 88. 已加载用户消息与服务端目录合并

- [x] 区分服务端 messageId、clientMessageId 与本地 rowKey，不把临时 id 冒充后端 id；只按可靠身份合并。
- [x] 当前已加载用户消息即时进入目录；选择已渲染行直接定位，未加载历史仍按真实 anchor 读取。
- [x] 保留同文本不同消息，排除 steer，流更新不触发索引请求；扩展纯投影和目录/页面回归。
- [ ] 旧窗口之外的实时目录项与实时目录持久回执统一仍需完成后验收。

新增独立 NavigationItem 区分 messageId/clientMessageId/rowKey/anchor，禁止用本地 key 假造后端 id。服务端目录与当前已加载普通用户记录按 messageId/clientMessageId 合并，steer/assistant 排除；索引项保留服务端预览及游标，补充可用本地行键。只有用户正文前缀已加载才可直接定位；后缀仍通过后端 anchor 补读。当前行直接定位不发历史请求，未加载历史沿原 seek 处理。

保留已加载记录相对已知索引邻居的顺序；完全没有身份重叠的旧窗口与最新索引之间，尚缺充分全局顺序证据，需要后续整理分组/顺序，不能宣称全部目录排序已验收。当前只投影可读窗口，旧窗口之外的实时记录仍待接入。

首批导航投影/目录/主页面三文件 36 项通过；补充分片、即时新增/后续落库、助手 delta 不请求索引后，投影/目录/历史优先三文件 8 项通过。最终 TypeScript --noEmit、lint、diff check 通过。完整 Goal 保持 active，未构建、未改后端、未提交推送、默认路由仍为原版。

## 89. 旧窗口外的实时用户导航

- [x] 核心向目录提供独立的已知用户记录，不把窗口外的实时正文拼进历史时间线。
- [x] 点击尚无服务端 anchor 的已知实时项时，以可取消读取返回最新，再按可靠身份定位；不制造持久消息 id 或游标。
- [x] 扩展核心、历史窗口和主页面回归，覆盖取消/迟到、实时落库与请求隔离；检查类型/lint。

核心复用可靠历史/实时收敛结果派生 navigationRecords（仅用户记录），主时间线在旧窗口仍只展示历史记录。目录因此可展示核心仍保留的未确认/实时用户项，不扩大全量历史正文缓存。没有 anchor 的目录项不能伪造游标：通过 history.returnToLatest 的可取消读取返回最新，再检查 rowKey/messageId/clientMessageId 及用户前缀后定位。取消/新选择/卸载使旧返回无效；只读动作不发送或停止执行。

首批历史窗口/运行时/主页面三文件 55 项通过；完整页面“阅读旧窗口→执行产生新用户→目录可见但正文不拼接→点击后定位最新”定向 1 项通过，send 仍仅原始一次，stop 零次，目录请求一次。首轮类型/lint 和 diff check 通过，新增页面用例后的最终 TypeScript --noEmit 与 lint 也通过。完整 Goal 保持 active；未构建、未改后端、未提交推送，默认路由未切换。

范围说明：navigationRecords 仅反映核心当前持有的用户记录；已从所有正文窗口淘汰且已收敛的更早消息继续依赖服务端索引，不宣称已构建独立无限缓存。目录无身份重叠时的全局顺序、折叠目录布局与浏览器交互仍待验收。后续 main 配套面板核对发现 FilesDrawer 引用按钮仍直接查找旧 SDK textarea，新版接入必须改用明确编辑器回调，不能照搬该 DOM 路径。

## 90. 文件面板与新版编辑器之间的明确接口

- [x] FilesDrawer 增加显式引用回调，完整传递 FileTarget（含 source/root/范围），不要求新版读取旧 SDK textarea；未提供回调的原版行为保持。
- [x] 新版 Composer 暴露实例级文本插入接口，沿当前 Lexical 序列化/胶囊解析路径；遵守禁用、组合输入、提交、录音、粘贴对话及版本冻结门禁，拒绝卸载后的句柄。
- [x] 扩展原 FilesDrawer 和新版 Composer 既有用例，验证引用边界和原行为。
- [ ] 后续接入新版独立工作区面板并确认路径根目录、scope、异步取消和完整预览/引用流程；本节接口完成不等于 FC15 已验收。

FilesDrawer 增加 onMention(FileTarget) 可选回调，完整保留 source/root/line/endLine 等定位信息；提供回调时不执行旧 textarea 查找。原调用未传回调继续原行为，既有桌面/平板/全屏焦点路径保持。Composer 使用 React 实例 ref 暴露 insertText，沿既有 Lexical 插入与胶囊解析路径，实时读取门禁状态；禁用后即使调用先前捕获句柄也拒绝，卸载后拒绝。新接口尚未连接新版工作区面板，不宣称 FC15 完成。

首次 FilesDrawer/Composer 两文件 44 项中 43 项通过，新增测试误以为发送 trim 末尾空格而失败；保持原文的实现符合既有契约，已改断言。Composer/主页面/历史优先三文件复验 55 项通过；原 FilesDrawer 文件本轮已通过。追加提交请求未决时拒绝实例插入的用例定向 1 项通过，最终测试 lint 与 diff check 通过；生产变更后的 TypeScript --noEmit 已通过。完整 Goal 保持 active，未构建、未改后端、未提交推送；新版独立工作区面板、根目录解析和完整浏览器流程继续开发。

## 91. 文件引用的来源与根目录解析

- [x] 新版引用解析使用明确 agent/chat 作用域及 AbortSignal；绝对路径保持，项目/额外根/工作区相对路径按可信目录解析，不折叠大小写。
- [x] Profile/记忆相对路径仅按后端文件清单确认绝对路径；缺失/歧义显式失败。行范围沿现有 editor 引用格式，普通文件沿 formatFileMention。
- [x] 行为回归覆盖 Windows/POSIX/UNC、同名不同根、信号取消、缺失根、范围与来源；类型/lint 验证。
- [ ] 随后接独立工作区面板和 Composer 实例，不以解析器通过代替 FC15 整体验收。

resolveWorkspaceMention 已实现：绝对路径保持原大小写与 Windows/UNC 写法；相对 workspace 文件按会话项目根、显式额外根、待创建目录或 Agent 工作区解析。工作区根缺失时不以项目根猜测替代。Profile/记忆文件只在清单返回唯一匹配且具备绝对路径时引用；相对历史附件若无绝对路径则明确失败。所有网络调用冻结 agent/chat headers，接收 signal 并在返回后复查取消。

普通引用调用原 formatFileMention，行范围使用已有 standalone editor 引用协议（支持范围胶囊；column 当前协议不支持，不伪造列级能力）。文件来源解析与原格式两文件 27 项通过，lint/diff check 与最终 TypeScript --noEmit 均通过。解析器还未挂入页面，不新增历史首屏请求；FC15 面板接入未完成。

本批完整 Goal 保持 active；未构建、未改后端、未提交推送，默认路由仍为原版。

## 92. 新版独立工作区面板

- [x] 新版页面使用独立布局与按需 FilesDrawer 挂载，历史首屏不等待工作区代码。
- [x] 引用解析使用明确 scope、取消控制与版本门禁；关闭/卸载/会话变化拒绝迟到写入。
- [x] 引用回调由新版控制关闭时机，成功解析后连接当前 Composer 实例；旧版默认引用行为保持。
- [x] 扩展面板、页面和历史优先测试，完成类型/lint 检查。

新版页面已通过独立 Suspense 按需挂载工作区面板，显式实例接口连接 Lexical Composer。引用准备持有版本切换门禁，使用捕获的 agent/chat/root 作用域；关闭、卸载和 scope 变化取消解析，迟到结果不写入编辑器。桌面引用成功后保持面板；平板/全屏仅在引用被输入区接受后关闭，失败保留反馈。原版未传回调的行为保持。

面板/主页面/历史优先/共享 FilesDrawer 四文件共 61 项通过，TypeScript --noEmit、定向 ESLint、diff check 通过。首次 lint 命令的 Composer 文件路径错误，已修正路径重新通过。先前验证输出遗失的进程已确认结束，未使用不可见结果作为验收证据。

范围仍有限：主页面测试中的 FilesDrawer 是替身，共享真实 FilesDrawer 另有行为测试；尚未完成真实浏览器文件浏览/预览/引用/焦点与响应式验收。项目目录控制、文件编辑未保存状态和异步修改门禁仍需继续核对，FC15 不标记完成。默认路由仍为原版，未构建、未改后端、未提交推送。

## 93. 已有对话历史优先的验收口径

- [x] 保持历史读取独立于输入区模块和执行状态核对，不以加载提示替代历史正文。
- [x] 在现有延迟输入区/状态测试中补充工作区模块不提前加载断言，并验证。
- [ ] 浏览器实测点击/刷新至真实历史可读耗时，输入区可操作时间单独记录；按 FC31 场景统计，未测不得宣称秒开。

本节沿用户最新优先级：先显示当前会话真实历史，再逐步就绪输入区及其他能力。保持 scope 确认与消息身份隔离，不能为追求首屏显示上一会话内容。网络/后端历史响应耗时保留在端到端测量内；若接口成为硬性瓶颈，登记证据和建议，不在本次直接修改后端。

扩展现有历史优先测试后，定向 1 项通过，测试文件 lint 与 diff check 通过；验证工作区模块在历史与编辑器逐步就绪期间均未加载。此证据只证明加载依赖隔离，不代表真实网络下 1 秒指标已经通过。完整 Goal 保持 active。

## 94. 项目目录的明确请求归属

- [x] 核对已接入目录控件，目录读取、浏览及保存请求使用明确 agentId，不依赖异步期间的全局 Agent。
- [x] 扩展已有 API/目录控件测试，覆盖作用域传递并验证类型/lint。
- [ ] 后续补齐目录写入生命周期门禁和真实浏览器操作验收，本节不代替 FC15 整体验收。

保持新版输入区按需加载，不把目录配置放到历史显示的前置条件中。仅扩展已有前端 API 的作用域参数，不修改后端。

源码核对确认 ConversationSettings 已渲染 SessionProjectDirectory，本节修正其请求归属而非重复开发控件。Agent 目录读取、目录浏览、新建子目录、目录列表保存/清除和会话列表写入均接受明确 agentId；该控件及新会话 loadSessionProjectDirs 调用均传入 scope.agentId。原 API 其他消费者仍可使用现有签名，不引入数据格式转换层。未涉及克隆/导入/上传等独立项目管理入口。

API、目录加载、原目录控件、新版 Settings 四文件 71 项通过；API 类型断言误加参数后已修正，复跑 15 项通过，最终 TypeScript --noEmit、定向 ESLint、diff check 通过。新回归使用真实 request/fetch 证明选中 B 时 A 的新会话默认目录请求仍发送 X-Agent-Id:A；原目录控件测试补充明确作用域参数断言。

后续生命周期门禁需覆盖修改列表、恢复默认、新建子目录，及同步 Agent 默认目录后再写会话目录的连续请求。仅 beforeChange 的同步许可不能代表整个写入结束；门禁需持续到 Promise settle，失败也释放，并避免与发送准备/版本切换交错。未完成此项，不标记 FC15 整体验收。完整 Goal 保持 active，未构建、未改后端、未提交推送。

## 95. 目录写入生命周期与版本门禁

- [x] 共享目录控件提供可选写入租约，覆盖保存、清除、新建目录，finally 释放；原调用未提供时维持行为。
- [x] 新版设置使用 Agent 设置门禁，跨 await 持有租约，拒绝冻结/准备中/过期实例的操作；按作用域重新挂载目录控件。
- [x] 扩展既有目录控件与新版设置测试，验证未决写入、失败释放和拒绝路径，完成类型/lint。

Agent 默认目录与会话目录可由一次操作连续修改，因此本轮采用已有 agent-settings 租约，避免与同 Agent 的提交准备交错；不新增后端接口。

共享 SessionProjectDirectory 的 beginMutation 可选接口在写入流程之前取得租约，拒绝时不调用确认或后端写入；正常、失败及 beforeChange 取消均由 finally 释放。保存列表（含同步 Agent 默认后再保存会话）、清除、新建子目录及旧单目录保存均经过同一边界。新版 ConversationSettings 传入 agent-settings 租约并按 scopeKey 重挂载选择器，旧句柄在准备中、换 scope、卸载后均拒绝。Agent 设置租约阻止同 Agent 提交准备及新旧版本切换。

首批目录控件/新版设置 51 项通过，补充新建、恢复默认、失败释放与拒绝路径后，连同历史优先三文件 53 项通过。生产变更 TypeScript --noEmit、定向 lint/diff check 通过，追加用例后测试 lint 通过。工作区内 FilesNavigator 也有目录管理入口，尚未传递租约；下一步需沿新版工作区接入该边界，及核对原版版本宿主内入口，不将本节描述为所有入口已覆盖。完整 Goal 保持 active；未构建、未改后端、未提交推送。

## 96. 工作区目录入口的写入保护

- [x] FilesDrawer → FilesWorkspace → FilesNavigator 明确传递目录写入租约，保留现有未保存编辑确认。
- [x] 新版工作区以当前 scope 取得 Agent 设置租约，关闭/卸载/换会话后旧控件拒绝新操作。
- [x] 扩展相关既有用例验证租约传递和拒绝行为，完成类型/lint。

本节仅覆盖目录管理，不把文件内容保存或所有工作区命令误记为已受保护。

FilesDrawer、FilesWorkspace、FilesNavigator 显式传递 beginDirectoryMutation 至目录控件 beginMutation；现有 confirmDirectoryChange 仍执行，租约覆盖等待用户确认与实际写入。新版工作区按 canonical agent/chat 取得 agent-settings 租约；关闭后旧控件不能再发起操作，已开始的写入由控件 finally 释放，面板关闭/卸载不提前释放。

工作区包装器、真实嵌套目录确认、FilesDrawer 三文件 37 项通过。真实 FilesWorkspace → FilesNavigator → SessionProjectDirectory 用例验证宿主拒绝租约时不会写后端，且保留目录草稿。新增包装器用例确认面板关闭/卸载时未决租约继续阻止切换与提交准备，直到实际释放。生产变更 TypeScript --noEmit、定向 lint、diff check 通过。

此前目录写入增加明确 agentId 后，本节真实工作区集成测试补齐第三参数断言。尚未完成：原版版本宿主内目录入口的保护、工作区文件内容编辑保存/未保存提示与切换关系、真实浏览器完整流程。没有把这些缺项归并为已验收。完整 Goal 保持 active；默认路由仍原版，未构建、未改后端、未提交推送。

## 97. 原版宿主内的目录写入门禁

- [x] 原版仅在 ConversationVersionHost 内为输入区和工作区传入目录写入租约，两个方向遵守同一门禁。
- [x] 回调检查当前会话作用域/挂载状态，使用 canonical chatId；修改选择器依赖避免 memo 保留旧回调。
- [x] 扩展现有原版页面覆盖测试，验证待写入阻止切换、释放、冻结和卸载拒绝；类型与定向检查。

保持独立原版入口行为不变，不扩展原版数据模型，不进行跨版本交接。

原版 ChatPage 在版本宿主内为输入区 SessionProjectDirectory 和 FilesDrawer 传入同一个 agent-settings 租约回调；独立原版未传入租约。回调以 canonical backendChatId 注册，不用 runtime session id 冒充 chatId；作用域变化、过渡态或卸载后拒绝旧回调。输入区 options memo 增加对应依赖，目录控件随归属重新挂载。

扩展原版既有宿主注册测试，定向 1 项通过（150 项未运行）；覆盖租约持有时拒绝切换/发送准备、冻结拒绝、卸载拒绝。TypeScript --noEmit 和 diff check 通过。原版定向 lint 仍为既有 index.tsx 18 warnings、coverage 42 errors，未新增，不宣称全绿。未构建、未改后端、未提交推送。

文件编辑核对发现：FilesWorkspace 的 onSaveFile 尚未持有活动租约，且 workspace/memory 写入仍有依赖全局 Agent 的调用；文件缓冲由 codingTabsStore 分 scope 持有，文件正文不持久化。下一步应补齐文件保存归属与异步保护，再确认版本切换对未保存缓冲的准确提示；不得把目录门禁通过当作完整工作区验收。完整 Goal 保持 active。

## 98. 工作区文件保存归属和异步保护

- [x] 文件/记忆写入显式携带所属 Agent，保留 ETag 与根目录参数。
- [x] 将本分支新增 beginDirectoryMutation 改为 beginWorkspaceMutation，复用现有租约覆盖文件保存；不保留旧命名兼容别名。
- [x] 保存前检查当前 scope 与挂载状态，拒绝失效控件；失败显示反馈并保留 dirty，finally 释放租约。
- [x] 扩展现有文件 API/工作区测试，覆盖未决、拒绝、失败及身份参数；类型/lint。

仅本轮目录/文件写入共享 Agent 设置串行保护；独立文件编辑界面未提供回调时沿既有写入流程。

本分支新增接口已统一改名 beginWorkspaceMutation，无旧名兼容别名。FilesWorkspace 文件保存取得同一个宿主写入租约：冻结/其他操作不许可时拒绝写入；关闭或切换 scope 后的旧保存控件拒绝调用；请求最终 settle 才释放。文件保存失败显示 role=alert 并重新抛出，既有编辑器失败分支不会标为已保存。Workspace 写入继续带 ETag/chat/root/project override，新增明确 agentId；memory/daily 写入也携带明确 Agent。ETag 返回仅在当前对应版本尚未改变时写回。

文件 API、工作区、宿主包装器、嵌套目录四文件 76 项通过；补充旧 memory helper Agent header 断言后 API 文件 21 项通过。TypeScript --noEmit、定向 ESLint、diff check 通过。未构建、未改后端、未提交推送。

检查 TabbedEditor 成功分支另发现待处理情形：保存请求期间继续输入，完成回调仍直接将该文件 dirty 标为 false。失败路径现已保持 dirty，但不能据此宣称成功期间并发编辑也已安全。后续需以保存内容快照核对当前缓冲后再清除 dirty，并覆盖关闭/重开/换作用域。未保存文件内容在版本切换中的提示仍待完整验收；文件正文不持久化的限制不得隐瞒。完整 Goal 保持 active。

## 99. 保存完成不得覆盖新编辑状态

- [x] 普通保存以内容快照核对当前缓冲，只有一致时清除 dirty；作用域变化或卸载后不执行旧完成回调。
- [x] Diff 保存/回退同样核对当前 diff 快照，避免旧请求完成清掉新 diff；按 scope 重置本地保存状态。
- [x] 扩展现有 TabbedEditor 测试，覆盖保存中继续编辑、换作用域、卸载与新 diff，验证类型/lint。

后端成功写入已提交快照与前端最新缓冲是否已保存分开判断，不自动重发。

TabbedEditor 普通保存完成后，仅在挂载/作用域 token 仍一致且当前同路径缓冲内容等于实际提交文本时清除 dirty。保存期间继续编辑或关闭重开为不同内容均保持 dirty。换 scope 或卸载后的完成回调不再通知当前页面；本地 saving/resolvingDiff 随作用域重置。Keep/Undo/UndoHunk 完成前同时检查当前 diff 对象仍为本次提交的快照，防止清除后来的 diff。

编辑器与工作区两文件 60 项通过；追加关闭重开场景后 pending save snapshots 定向 6 项通过（14 项跳过）。生产变更 TypeScript --noEmit 和 diff check 通过。定向 lint 无错误、1 条 activeDiff hooks 依赖警告；用 HEAD 源码经 stdin 对照确认同一条警告既有，未顺带改写。首次 lint 从根目录运行未找到配置，已在 console 目录重跑。

本节行为回归不代替真实编辑器浏览器验收，也不代表所有文件切换提示已完成。当前跨版本文件缓冲提示、工作区其他命令与版本冻结、剩余 main 功能和首屏性能仍需继续。完整 Goal 保持 active；未构建、未改后端、未提交推送。

## 100. 未保存文件的版本切换确认

- [x] 版本状态注册读取明确工作区 scope 的 dirty 文件与待确认 diff，记录独立内容修订号；不加载工作区 UI。
- [x] 即使输入区为空，只要有文件编辑也需确认；确认/状态核对期间文件编辑变化拒绝旧确认。
- [x] 对话草稿与文件缓冲分别说明：文件不迁移，正文只留在本版本内存，刷新可能丢失；不自动保存或删除。
- [x] 扩展切换准备/宿主/状态注册回归，验证作用域隔离与确认文案。

useConversationVersionState 可接收明确工作区 scopeKey，在切换检查时读取该 scope 的 dirty tabs/待确认 diffs。通过不可变记录身份维护独立 workspaceRevision，不序列化全文、不订阅全部编辑引发聊天重绘、不加载文件编辑 UI。新版传 settingsId 命名空间，原版传其现有 sessionFilesScopeKey；两者不迁移正文。

prepareVersionSwitch 同时检查对话与工作区的待确认内容，文件单独存在也触发确认；确认后、后端状态读取后均复核 workspaceRevision。宿主提示明确文件编辑只在当前版本内存中，刷新可能丢失；文件提示与草稿/附件丢弃提示分开，不声称文件已保存或被删除。

切换准备、宿主、历史优先三文件 39 项通过；真实 codingTabsStore + 页面注册回归覆盖文件单独确认、同作用域变更使旧确认失效、其他作用域编辑不影响切换，确认后原缓冲 dirty 未被清空。TypeScript --noEmit、定向 lint、diff check 通过。

完整 Goal 保持 active；仍需主页面功能对照收敛、真实浏览器文件/版本切换验收和首屏性能采样。未构建、未改后端、未提交推送，默认路由尚未切换到新版。

## 101. 新版终端入口与草稿身份

- [x] 复用 TerminalDock 稳定包裹新版内容；能力检查独立进行，xterm 沿既有 lazy 加载，禁止开关终端重挂载聊天正文/输入区。
- [x] 新版终端以 namespaced settingsId 区分版本，canonical chatId 用于后端目录；草稿显式允许创建，不依赖 ID 字符串特例。
- [x] 保留鉴权/后端能力禁用条件、主题与面板尺寸；新增页面入口回归、原终端/接口回归及历史优先验证。

复用已有 TerminalDock 和 resizable 布局代码，避免新建一套终端 UI。实际资源体积及首屏耗时仍需浏览器测量，不能靠静态 lazy 声明认定达标。

新版使用现有 TerminalDock 稳定包裹聊天，保留缩放、标签、主题和 xterm 按需加载；能力查询不阻塞历史。按钮使用原版鉴权/依赖不可用提示，能力确认禁用时清除展开状态。使用已有 terminalSurfaceStore 按新版会话命名空间保留开关选择。

TerminalScope 增加明确 allowDraftCreation，用于新版已知新会话；未确认加载态继续禁止创建。终端 group 与展开状态在同一新版草稿确认后绑定 conversation-next:canonicalChatId，不重建终端 group、不迁移跨版本数据。页面输入 settingsId 保持既有固定 visit 身份，终端单独映射正式身份，避免刷新找不到草稿期间创建的终端组。

首批终端 API/Dock/新版页面/历史优先 56 项中 54 项通过；新增输入测试直接改 DOM 不代表实际输入、旧切换文案断言未更新，各失败 1 项。已沿 textarea 公开通道输入并等待 Lexical 同步，更新文案断言。新版页面/历史优先复跑 35 项通过；追加终端组与展开状态正式绑定后，创建/开关终端定向 2 项通过。终端 API/Dock 前轮已通过，最终 TypeScript --noEmit、定向 lint、diff check 通过。

页面终端测试使用 Dock 替身核对 scope 与节点稳定；真实 TerminalDock 行为由独立既有测试覆盖。实际终端输入、拖动尺寸、断开后恢复和性能均仍待浏览器验收，不能以单元测试宣称终端全面完成。下一步 FC25 欢迎插件/建议入口和 FC23 后台任务仍需补齐。完整 Goal 保持 active；未构建、未改后端、未提交推送，默认路由尚未切换。

## 102. 新版欢迎组件的现有插件契约

- [x] 独立欢迎组件复用 main ChatWelcome 和默认文案；支持 greeting/description/avatar/prompts 与整块 render 覆盖。
- [x] 本地化错误按字段记录审计并回退，React renderer 异常沿既有 PluginSlotBoundary 隔离，卸载/重注册生效。
- [x] 扩展既有插件展示测试，验证 props、提交转发、异常回退、卸载及语言解析。
- [ ] 下一批页面集成需等待历史确认空，绑定统一提交并核对插件 fileList 契约；组件测试通过不等于 FC25 整体验收。

main 的 ChatWelcome 不消费 nick 展示字段，保持相同展示语义；不凭字段名新增 UI。

ConversationWelcome 复用 main ChatWelcome/getDefaultConfig；字段覆盖使用现有 registry 与语言解析，整块 welcome.render 收到相同 WelcomeRenderProps。onSubmit 参数原样转发，包括插件 fileList，不在展示层静默删除。插件撤销恢复字段/默认欢迎，重注册恢复先前失败 surface；本地化函数异常按准确 pluginId/field 审计，渲染异常由既有 ConversationPluginSurface 隔离。

扩展原 ConversationChrome.test.tsx 后 11 项通过；预期的 renderer 抛错由边界捕获（测试输出带该异常日志，不代表失败）。TypeScript --noEmit、定向 lint、diff check 通过。组件仍未接入主页面，FC25 不标记完成。下一步核对欢迎插件的 SDK fileList 进入核心附件模型的转换，及历史未完成时隐藏欢迎的行为。完整 Goal 保持 active；未构建、未改后端、未提交推送。

## 103. 欢迎提交接入统一状态

- [x] 按安装 SDK Input/submission.js 和 Request/Builder.js 核对 fileList，以 response.url 为已完成附件来源；原子验证后纳入本会话附件状态。
- [x] 欢迎区仅用于新会话或历史确认为空的已有会话；提交经过准备、身份、附件、执行/版本门禁，未就绪明确提示。
- [x] 欢迎插件文件参数不丢弃，失败保留可见附件，未知接受状态不自动重发。
- [x] 扩展附件/主页面/插件回归，验证历史延迟、建议与插件附件真实请求；类型/lint。

欢迎区已接入统一提交：只有新会话或历史已确认空时显示；已有会话历史未返回时不加载欢迎模块。已完成 SDK 附件按 response.url 原子导入，文件保留 size/id，音频保留 audio_url/data/format；准备或提交失败保留附件，未知接受状态不自动重发。

本轮重新验证附件与历史优先两个文件，共 5 项通过；TypeScript --noEmit、定向 ESLint、git diff --check 通过。历史测试故意阻塞历史请求、输入区模块和执行状态：历史未返回时不显示欢迎，历史返回即显示真实正文，输入区与状态仍可保持未完成；工作区和欢迎模块均未加载。此前页面与附件首轮 3 文件 40 项通过。

已有对话的优先验收仍按第 93 节执行：点击会话或刷新后，先使当前会话历史正文可读，输入区就绪独立计时。浏览器端到端 ≤1000ms 尚未实测，不能以单元测试耗时替代，也不能展示上一会话消息充当首屏。FC25 完整交互与 FC31 性能尚未验收，默认路由仍保持原版；完整 Goal 保持 active。

## 104. 后台任务归属与传输基础

- [x] 新版独立 transport 使用明确 Agent/runtimeSession/toolCall 身份；列表只接受当前会话历史或实时消息已确认的工具 ID，不以 sessionId 唯一性推断 chat 归属。
- [x] 读取支持取消；工具命令先核对返回身份，拒绝不匹配/缺少归属；不自动重发写请求。
- [x] 回归覆盖相同 session 的跨 Agent/跨 chat 工具过滤、过期/取消请求、真实请求参数。
- [x] 登记 B09：后台任务列表及工具接口无 canonical chatId，未加载历史窗口中的任务无法可靠归属；后续面板需明确限制，不能静默当作完整列表。

本批仅建立 FC23 传输基础，随后接入统一运行时与面板；不接入原版全局 watcher/store，不阻塞首屏历史，不改后端。

新增独立 createBackgroundTaskTransport：list/info/output/cancel/readStream 均使用捕获的明确 Agent 与 runtimeSession；工具 ID 由当前 chat 的历史/实时归属集合提供。列表保留 unassignedCount，不把未确认条目归给当前会话。读取支持 AbortSignal、禁止缓存，取消命令先查工具身份且 retries=0，accepted 不改为 completed。输出 SSE 复用已有严格解码器；EOF 返回 disconnected，明确 done 返回 closed，结果状态仍需另查。迟到数据与已失效归属拒绝，流 reader/响应体释放。

路由与新传输首轮三文件 19 项通过；追加输出流/取消迟到响应后，传输与共享 SSE 两文件 17 项通过。定向 ESLint 与 diff check 通过。类型检查发现根 tsconfig.json 仅含 references，直接 npx tsc --noEmit 不检查 app 项目；本轮此前该命令的成功不能视作类型证据，已改用 npx tsc --noEmit -p tsconfig.app.json，完整应用类型检查通过（覆盖当前 src，含本轮新文件与此前欢迎/历史测试变更）。后续必须使用明确项目参数或项目引用检查，不能再次用根目录空项目命令作为应用类型证据。

B09 已登记到主设计文档，给出源码位置、前端可靠关联范围及后端最小可选方案；没有修改后端。FC23 面板与运行时尚未接入，不标为完成；首屏实测、功能对齐及默认新版启用仍待完成，Goal 保持 active。

## 105. 后台任务状态与取消门禁

- [x] 新版独立运行时持有列表/查询状态，保留后台完成记录，缺失记录不推断完成。
- [x] 取消使用 canonical chat 活动租约；accepted/unknown 不自动重发，实际状态仅从查询更新；卸载取消连接但租约等待请求 settle。
- [x] 回归未决取消、冻结、卸载迟到结果、失败查询与状态收敛；应用类型与定向 lint。

本批运行时不自行开始轮询，主页面后续在历史可读之后启动；只读执行查看器不获得取消命令。

统一 conversation runtime 已持有独立 backgroundTasks 控制器，归属 ID 从未经过插件变换的 canonical history/live 记录提取；仅保留轻量 ID 证据，历史窗口驱逐不丢弃本次访问已知归属。控制器不在构造/历史读取时发起请求，需页面显式 refresh；只读 read 接口不暴露后台任务命令。

后台取消使用现有 stop 类活动租约，拒绝冻结/重复未决命令；accepted 不等于 completed，unknown 不自动重试。查询失败保留旧状态与错误，列表缺失标记 unavailable 而非 completed；明确完成才能清除，清除项不会被下一次列表立即恢复。卸载仅 abort 查询/命令连接，未决请求 settle 后释放租约，无自动后端取消。

运行时、聚合核心、历史优先三个文件 15 项通过；定向 lint 和 diff check 通过。应用类型检查 npx tsc --noEmit -p tsconfig.app.json 通过。FC23 页面入口、输出面板、轮询/焦点策略、批量操作和版本状态报告仍未完成，不能把当前核心测试当作功能验收。

## 106. 后台任务面板与按需输出

- [x] 输出观察由会话运行时持有，展开才连接，折叠/换任务/卸载取消观察；文本有界，断流可显式重试，不推断完成。
- [x] 新版独立面板提供完成过滤、取消/批量取消、清除完成、输出和来源限制提示，复用既有主题变量。
- [x] 主页面历史 ready 后加载面板；可见页面才轮询，查询与历史/输入无等待依赖；当前版本切换租约保持。
- [x] 验证运行时输出竞态、面板操作及历史优先，并运行应用类型与定向检查。

新版主页面在 history.phase=ready 后独立 lazy 加载 ConversationBackgroundTasks；后台列表未返回不影响历史、输入或恢复。面板可折叠，提供完成过滤、逐项/批量取消、清理完成记录、状态核对、按需输出及 B09 部分归属提示。仅可见页面轮询；隐藏/折叠/换输出对象/卸载取消输出连接，任务本身不停止。输出最多保留末尾 80,000 字符，断流明确提示并支持手动重读，不将连接关闭等同工具完成。

输出状态归统一会话运行时；列表与输出分开持有 AbortController，迟到数据不得回写。批量取消按实际 Promise 结果报告部分失败，不显示全部成功；accepted 与 unknown 保持待确认。完成任务清理关闭相应输出，后续刷新不立即恢复已清理项。

运行时/面板/历史优先三文件 9 项通过；主聊天既有 35 项通过（jsdom pseudo-element getComputedStyle 提示为环境限制）。应用类型检查 npx tsc --noEmit -p tsconfig.app.json、定向 lint、diff check 通过；完成耗时展示修正后的面板定向 1 项复验通过，定向 lint 无错误。

工具列表接口 \_entry_to_info 的 elapsed 始终为 now-started_at，完成后仍增长，不能称作最终耗时。面板仅在未完成任务显示“最近观测 N s”；最终耗时缺少可靠字段，按 B06 继续登记。后续需核对后台任务对新旧版本切换的完整状态报告、批量失败交互、轮询失败退避与浏览器验收，FC23 仍不标为完整完成。默认路由未切换，未改后端/构建/提交推送，Goal 保持 active。

## 107. 后台任务查询的可见性与退避

- [x] 轮询从固定 interval 改为上次查询 settle 后调度，避免慢查询期间重复唤醒；失败指数退避至 30 秒。
- [x] 页面隐藏/面板卸载取消列表与输出观察，不取消后端任务；重新可见/聚焦立即核对，避免旧请求完成恢复隐藏轮询。
- [x] 扩展既有面板与运行时测试验证时间调度、隐藏未决读取与恢复；应用类型/lint 检查。

后台面板现以查询 settle 后的 setTimeout 调度，失败间隔为 6/12/24/30 秒（上限），成功恢复 3 秒。visibility/focus 可立即核对；隐藏时取消读连接并暂停观察，恢复使用新的 generation，迟到旧请求不能重启轮询或覆盖新数据。运行时 setObserving 只管理读取；已经提交的取消命令不会因隐藏而 abort，其活动租约仍保持到请求 settle，完成时也不会重新启动隐藏页面查询。

首批面板/运行时 10 项通过；追加隐藏期间未决取消用例后运行时 8 项通过。类型检查首次报 TS2367：TypeScript 将 await 前后的 document.visibilityState 属性错误地保持为已缩窄 visible。已改为每次调用 isVisible() 读取实时值；面板 3 项复验与定向 lint 通过，最终应用类型复验 npx tsc --noEmit -p tsconfig.app.json 通过。diff check 通过。

下一步仍需后台执行与版本切换的双向状态报告：当前取消请求在途已受租约保护，但后台工具运行/状态未知的本地报告尚未纳入新旧页面门禁，不能宣称 FC23 全面验收。主功能对齐、真实浏览器验收、首屏时间采样与默认新版启用仍待完成，Goal 保持 active。

## 108. 后台执行的本地切换状态

- [x] 新版读取已归属任务：仍运行则拒绝切换，状态缺失/查询失败则报告 unknown，既有明确放弃跟踪路径仍需后端 idle 且无在途命令。
- [x] 原版将当前 session 已显示的后台运行任务及查询失败观测纳入本地门禁，不改变其后端协议。
- [x] 扩展核心/页面现有测试证明主执行 idle 不会覆盖后台 running；记录 B09 对未知归属任务的限制。

源码证据：app/chats/api.py::get_chat_status 仅调用 workspace.task_tracker.get_status(chat_id)，不读取 ToolCoordinator；两者不能混同。

新版 backgroundTasks.getSwitchState 仅基于已归属任务报告 running/unknown；主页面把该状态并入本地切换检查。查询失败或条目缺失不会允许普通切换；没有其他执行/上传/审批/steer 阻塞且主连接已断开时，保留已有“核对后端 idle 并显式放弃跟踪”流程。已知仍运行时不显示放弃入口，不自动 stop/cancel。

原版 store 增加 observationFailed 观测字段，原 watcher 在 getInfo 与 fallback list 都失败时标记 unknown，恢复查询清除。宿主从当前显示 session 的任务读取 running/unknown，不改变原版任务发送协议。B09 的旧 session-only 归属限制仍然存在，不能声称旧 store 已完成 canonical 重构。

核心/store/watcher 三文件 40 项通过；新版完整页面后台工具运行→状态查询失败→完成→切换定向 1 项通过。应用类型检查、相关定向 lint 和 diff check 通过。原版宿主测试首次因既有 codingTabsStore 替身缺 tabsByAgent/diffsByAgent 而失败，补齐真实 store 字段形状后定向 1 项通过（150 项未运行）。旧页面既有 lint 基线未在本轮宣称全绿。

后续仍须将原版 BackgroundTaskPanel 与 ChatSenderTabsPanel 的取消请求接入切换活动租约，拒绝冻结期间发起取消并持有到请求 settle；当前新增状态报告不代替该命令边界验证。完整 Goal 保持 active，FC23 与浏览器验收尚未完成。

## 109. 原版后台取消命令门禁

- [x] 原版宿主提供明确 scope 的取消回调，校验挂载/会话/任务后获取 stop 租约，finally 释放；冻结和旧回调拒绝发请求。
- [x] 单任务面板、嵌入面板及标签栏批量取消统一使用回调；独立原版入口保持现有默认行为。
- [x] 批量部分失败不再提示全部成功；扩展现有面板与宿主测试覆盖拒绝、在途租约、卸载与回调传递。

原版在版本宿主内将 onCancelTask 传给 ChatSenderTabsPanel，再传给嵌入的 BackgroundTaskPanel；两处批量入口和单任务入口使用同一回调。回调检查当前挂载/会话 token、真实 backendChatId、显示的 runtimeSession 和任务记录，获取 canonical scope 的 stop 租约；冻结、旧回调和同一任务未决重复点击均拒绝。原版不在宿主内时继续使用既有 cancelBackgroundTask。

租约由实际请求 finally 释放，卸载不提前释放，也不新增停止请求。批量 allSettled 结果存在 rejected 时显示失败反馈，不再误报全部已取消。组件两文件 61 项通过，实际原版宿主注册用例扩展后定向 1 项通过（包含冻结拒绝、错误 session、未决重复、卸载仍持有租约、settle 释放、旧回调拒绝）。

应用类型检查初次发现新增测试使用 Array.at 不符合本项目 ES2020 lib，已改为索引访问，npx tsc --noEmit -p tsconfig.app.json 复验通过。组件定向 lint 通过；原版 index 仍为既有 18 warnings，coverage 仍为既有 42 errors，无新增，不宣称该文件 lint 全绿。diff check 通过。

FC23 尚需真实浏览器后台执行与跨版本场景验收；旧 watcher 的 session-only/global-tool-id 设计限制继续按 B09 记录，不据此宣称全数据层已迁移。完整 Goal 保持 active，尚未完成完整 main 功能审计、首屏性能实测、正式代码评审或默认新版路由启用。未构建、未改后端、未提交推送。

## 110. 路由 Agent 提示参数保留

- [x] 新版 useConversationRoute 接受独立 URL Agent 提示，用于 resolveChat，不以提示替代后端确认归属。
- [x] 同一路径的提示变化使旧解析失效；保留后端确认后同步 selectedAgent 不重复挂载的行为。
- [x] 扩展既有 hook/路由测试，验证明确提示、变更竞态与真实 owner；类型/lint。

源码对照发现 main ChatPage 从 ?agent= 读取路由提示，新版尚未传入；?q= 输入链接与审批失败 inbox 回退也需随后核对。

本批同时补齐 FC14/FC16 的既有审批链接回退：仅新版激活时，带 approval 的会话解析遇到 404/409 返回 /inbox?tab=approvals；其他错误保留可重试页。不由新版宿主替原版解释解析结果。

新版 route 将 trimmed ?agent 提示传给 resolveChat 的 currentAgentId；hint 纳入访问身份，变化即撤销旧请求并隐藏旧结果。后端确认 owner 与提示不一致时仍以返回 owner 为准，同步 selectedAgent 不触发重复解析或重挂载。创建后的 adoption 也检查提示一致性，不绕过新提示。

带 approval 参数且解析返回 404/409 时，新版 NextRouteContent 返回 /inbox?tab=approvals；503 等临时错误仍保留当前链接和重试入口。回退 effect 只存在于新版分支，原版自行处理其既有路径。

hook 与路由首轮 15 项通过；补充审批回退后两文件 18 项通过，定向 lint 与 diff check 通过。应用类型检查 npx tsc --noEmit -p tsconfig.app.json 通过。下一项已确认缺口为 /chat?q=... 的输入链接，新版尚未导入该文本；本批不宣称 FC16 全部完成。

## 111. q 链接文本导入

- [x] 仅 /chat 的 q 参数初始化新版独立草稿；新链接建立新草稿身份，已有会话链接不覆盖历史会话输入。
- [x] 输入区初始值进入正常编辑/引用解析/提交路径，初始化确认后清除 q，保留其他 query/hash/state；不自动发送。
- [x] 清除 q 不重挂载或重置输入，迟到旧页面确认不能清除新链接；保留原版自己处理 q 的行为。
- [x] 扩展路由、hook 与真实输入区回归，验证文本原样、无自动发送及 URL 清理后身份稳定；类型/lint。

同批补充链接草稿切换的确认归属：版本宿主捕获当前页面注册实例，确认期间同 scope 的草稿实例更换后旧确认作废，防止相同 contentRevision 数值使新链接草稿误被丢弃。扩展现有宿主测试验证。

/chat 根路由的非空 q 建立独立 draftVisit，文本作为输入区 initialText 进入正常 Lexical/引用胶囊与提交路径。输入区接收后才删除 q，并保存 visit 身份，因此 replace URL 不重挂载输入、不丢文本；其他 query/hash/state 保留。已有会话 /chat/:id 的 q 不导入；空白 q 仅清理 URL，不新建或清空当前草稿。迟到旧页面确认受 location/Agent/挂载校验，不删除后来的 q。原版仍沿原处理链，不做跨版本数据交接。

版本宿主额外捕获 outgoing 注册实例；同 scope 新草稿替换旧实例后，旧丢弃确认不能继续提交切换，即使两者 contentRevision 都为 0。

首轮 hook/路由/真实输入区三文件 44 项通过；补充空白和旧确认后路由 14 项通过；真实 ChatNext 链接文本定向 1 项通过，确认不创建执行且 URL 参数撤销后编辑节点和文本保留。定向 lint、diff check 与 q 实现应用类型检查通过；新增宿主回归与最终类型复验结果待记录。

宿主新增实例校验首轮 11 项中 4 项失败，暴露了 commit 主动卸载会清空 entry 的正常流程；已明确 committing 阶段，进入提交前再次校验 permit，之后允许本次主动卸载，仍检查宿主身份/版本。修正后宿主 11 项全部通过，定向 lint 与 diff check 通过。最终应用类型复验 npx tsc --noEmit -p tsconfig.app.json 通过。

FC16 仍待真实浏览器路由与主页面验收。后续 FC24 核对发现新版未消费 chatLayoutPreference 宽布局偏好，需继续补齐；完整功能审计、首屏实测、正式评审与默认新版启用尚未完成，Goal 保持 active。

## 112. 新版宽布局偏好

- [x] 复用 chatLayoutPreference 的现有持久键与变更事件，不新增皮肤管理层；页面初始化与设置面板修改均生效。
- [x] 新版普通模式居中限宽，宽模式随聊天可用宽度扩展；文件/终端保持独立布局，窄屏避免固定宽度溢出。
- [x] 扩展主页面既有测试，核对偏好初始值/动态更新与输入、历史节点稳定；类型/lint，视觉宽度留待浏览器验收。

新版读取现有 qwenpaw_chat_wide_mode 偏好并订阅同一 CHAT_WIDE_MODE_CHANGE_EVENT；无需新增开关或持久层。普通模式主内容居中，max-width 960px；宽模式移除上限，左右保留响应式留白。小屏两种模式都使用 12px padding，页头允许换行，工作区仍为独立 sibling，终端仍稳定包裹布局。

扩展 ChatNext 既有测试，初始化保存的宽模式→设置改普通→改宽，实际历史 DOM/编辑器节点不重挂载且输入文本保持，定向 1 项通过（37 项未运行）。页面与测试定向 lint、diff check 通过，应用类型检查 npx tsc --noEmit -p tsconfig.app.json 通过。这是行为与静态 CSS 证据，不是浏览器像素宽度/滚动锚点/窄屏工具菜单验收；FC24 尚未完成。

## 113. 用量来源与历史优先加载核对

- [x] 核对后端累计缓存字段和前端读取路径，不增加前端重复累计或首次历史依赖请求。
- [x] 扩展已有回放用例，验证后端累计值在重复事件、重连及旧连接迟到时保持正确。
- [x] 复验历史先于编辑器、状态、后台任务就绪的既有行为；浏览器秒开指标单独验收，不以单测替代。

源码确认 `finalize_turn_usage` / `add_session_cache_usage` 已提供 `session_cache_*` 累计字段，新版直接采用快照；不复制旧 wrapper 的缺字段累计降级逻辑。本轮不新增后端或用量请求。

用量/执行核心/历史首屏三文件 30 项通过，定向 lint 通过。累计缓存值直接取后端快照，重复事件及第二次回放不累加；编辑器、状态和后台任务未就绪时历史仍可读。尚未做浏览器首屏计时。

## 114. 历史代码增强按需加载

- [x] 新版 Markdown 移除代码增强组件静态依赖，普通文本不等待公式/高亮模块；代码块加载中或导入失败保留原样源码。
- [x] 扩展既有历史优先用例，阻塞代码增强与编辑器时正文/源码均可读；插件代码卡片仍按原稳定身份渲染。
- [x] 定向组件回归、应用类型检查和 lint；浏览器真实首屏指标仍独立验收。

新版 ConversationMarkdown 对普通代码增强采用动态导入与局部 Suspense，fallback 为原样可读源码；模块导入失败保持源码，不触发页面级错误或阻断正文。增强可用后恢复共享 RenderableCodeBlock 的高亮/公式/图表及操作。插件匹配的代码块继续使用原稳定 slot，不等待默认增强模块。此改动只减少新版这一条静态依赖，其他宿主入口可能仍加载同一共享模块，不能据此声称整个应用包已减小。

历史优先和插件组件两文件 12 项通过；追加增强成功后按钮恢复断言，定向 1 项通过（10 项未运行）。测试输出 broken renderer / broken code renderer 来自既有故意抛错的插件隔离场景，测试结果通过。应用类型检查 npx tsc --noEmit -p tsconfig.app.json、定向 lint 与 diff check 通过。

FC31 尚未完成：真实点击/刷新、冷/热缓存、长历史与跨 Agent 的 1,000 ms 指标仍待浏览器实测。本轮未启用默认新版路由、未构建、未改后端、未提交推送；完整 Goal 保持 active。

## 115. 现有 OpenUI 动作接入核对

- [x] 以插件实际 actions.ts 替换主页面既有代码卡片动作测试中的手写发送，核对 canonical scope、表单序列化、冻结拒绝与草稿保留。
- [x] 核对入口的 codeBlock / requestPayload / submit 契约，不改插件公开字段名，不新增适配层。
- [x] 记录真实渲染器验证边界；定向测试与应用类型检查。

源码入口注册 openui-lang 与合并式 ui_capabilities.openui=v1 转换；新版已消费相同注册表。插件 dispatchAction 使用 chat.submit 和 openExternalLink。当前未发现插件 dist 或本地 OpenUI 依赖安装，本轮仅加载真实动作源码（类型导入由 Vite 擦除），不宣称完整第三方渲染器已通过验收，不运行构建。

真实 actions.ts 通过 import.meta.glob 加载，保留插件独立 TS 工程；主页面既有用例覆盖冻结拒绝、解冻发送、只序列化选定 Form、不消耗编辑器草稿。定向 1 项通过（37 项未运行），应用类型检查、定向 lint 通过。完整 OpenUI 渲染器/browser 验证仍未完成。

## 116. 浏览器验收入口接入

- [ ] core.chat 接入独立 ConversationRoute 版本宿主，不改变 /chat/\* 路由。
- [ ] 验收阶段首次偏好保持 legacy，已存用户选择优先；宿主已有手动切换进入 next。通过本期验收后移除临时默认覆盖，首次默认 next。
- [ ] 扩展现有宿主默认偏好回归，运行路由/宿主/内置路由定向检查，再检查现有 5176 服务真实页面。

这是开发分支的验收入口，不代表默认新版交付；不新增 URL 别名、后端 API 或第二套版本偏好持久键。

§116 浏览器首轮：本地 5176 服务真实 /chat 显示原版及使用新版入口。冷启动点击被 session-transition 拦截；临时布尔日志证明 inputReady=true、executionReady=false、isSessionTransition=false、draft=true。HMR 后 executionReady=true 且成功进入新版，作为对照。假设是 SDK ref 晚到，原父 effect 及 session adapter 事件没有再次通知；仅 ref 就绪通知修复，不豁免执行空闲检查。已移除临时日志；原页面既有用例扩展延迟 SDK ref，结果待记录。

§116 修复验证：原版 ref 改为稳定 callback，维护 sdkReady 通知原观测 effect；仍查询 SDK activeRun 并保留全部门禁。原页面既有测试扩展立即/延迟 ref 两种情况，2 项通过（150 项未运行）；宿主/路由/内置路由三文件 32 项通过。应用类型检查通过。真实浏览器 reload 后原版空白页点击使用新版成功，随后打开 Greeting，真实正文、图片和折叠执行过程可读。临时探针已删除。

浏览器验收新发现（未关闭）：

1. Greeting 正文已可读，侧栏仍显示正在打开；新版未消费 shared sessionSwitch handoff 完成信号。源码 Sidebar.handleSidebarSessionClick 仍无条件使用旧 sessionApi.preloadSession，再 navigate；这也让新版点击路径先等待旧版历史预取，必须纳入 FC31 修复，而不是仅补去除加载文字。
2. 新版大量按钮/工具区仍为原生样式，未达到完整界面验收；窄屏、焦点、主题与国际化仍需收口。
3. 首轮点击前后工具快照不是精确浏览器首屏计时，不能作为 <=1000 ms 证据。

当前入口首次默认 legacy，仅手动切换/已存 next 才进入新版。全部验收后移除 builtinRoutes 中临时默认覆盖（及不再需要的 prop），首次默认 next。§116 浏览器接线已存在，但完整路由与性能验收尚未完成。未构建、未改后端、未提交推送。

## 117. 新版侧栏直接路由与历史加载所有权

- [x] 新版侧栏点击直接导航 canonical target，由新版负责解析与历史；不创建旧 SDK 接管 intent，不调用旧 preloadSession。
- [x] 版本判断来自已挂载宿主当前选择；离开聊天时回退已保存偏好，保留验收阶段首次 legacy。
- [x] 原版预取及旧请求取消不变；扩展现有 Sidebar 渲染测试、宿主注册生命周期测试，并真实浏览器复验。

已确认因果：Sidebar 对所有版本创建 sessionSwitch handoff，而完成该 intent 的 ChatSessionActivation 只在旧 SDK 内挂载；新版历史可读后 spinner 因而不会结束。修复导航入口的数据所有权，避免新核心倒过来依赖旧 SDK 的消息缓存与接管协议。

新版 Sidebar 使用已挂载 ConversationVersionHost 的当前版本 getter；没有聊天宿主时才读取已保存偏好，验收阶段无偏好继续 legacy。版本注册的旧 cleanup 不能清除后来的 getter。新版点击取消本 sidebar 尚未完成的旧意图，直接导航已知 canonical target；不再调用旧 preloadSession 或创建 SDK handoff。路由解析/历史错误仍由新版页面呈现，快速切换由新版既有访问身份和 AbortSignal 隔离。原版预取路径保持原有流程。

Sidebar 实际渲染与宿主两文件 72 项通过，覆盖保存 next、挂载 next 覆盖旧保存值、连续点击、旧 preload 迟到不回跳、原版预取。应用类型检查通过；定向 lint 0 errors，Sidebar 两条既有 language dependency warnings；git diff --check 通过。浏览器点击另一已有会话并回到 Greeting，真实正文展示且不再产生残留“正在打开”。

首次有效性能样本：本地 localhost:5176 Vite 开发服务 / iab，短会话、热资源缓存，浏览器 capture click 到对应 chatId 正文段落与 viewport 相交且经过下一 requestAnimationFrame，464.1 ms。不是工具调用耗时，不含日志/工具返回等待。临时 Performance measure 已清除、click listener 为 once；没有持久化性能探针。最初探针仅识别 JSON anchor，不能涵盖 reply: 前缀，未获得有效测量，不纳入样本。修正为匹配已确认目标 chatId 的真实 DOM anchor 后取得该样本。

FC31 仍未通过：每场景 20 样本、P50/P95/最大值，冷刷新、长历史、运行中、跨 Agent 与输入区独立计时尚未完成。单个 464.1 ms 不足以证明完整性能目标。新版整体视觉/国际化/窄屏菜单、实际插件渲染、正式评审和首次默认 next 仍待完成。

## 118. 新版输入卡片与窄屏工具区

- [x] 输入区使用现有 --app-\* token，编辑区、建议、附件与底部操作区形成明确层次；原有行为不改。
- [x] 窄屏工具按钮展开/收起设置区，子组件保持挂载，桌面直接显示；附件入口保持键盘及屏幕阅读器可达。
- [x] 修正新版执行卡片仍使用已移除 --ant-color-border 别名的问题，版本栏按钮使用已有设计组件。
- [x] 扩展现有 Composer 用例验证折叠不卸载工具，定向回归、类型检查与浏览器桌面/窄屏检查。

输入区已增加 token 驱动的卡片、工具分隔、建议选中态、附件条目与独立底部语音/发送操作。窄屏使用现有 chat.composer.tools 多语言文案，CSS 展开/隐藏工具区但不卸载组件，桌面始终显示。附件原生 input 保持可聚焦、label/aria 名称及 change 处理，只覆盖为透明点击区域；没有改上传协议。执行 viewer 边框改用项目 --app-border；版本栏采用已有 Ant Button。

首轮 Composer/宿主 38 项中 Composer 6 项失败，原因是 Ant Button 自动双字间距改变可访问名；显式 aria-label 保持发送名称后 Composer 24 项通过，宿主首轮 14 项已通过。新增工具折叠测试首次缺 onOpenReference 必填回调，已补齐，应用类型检查复验通过；沿用 chat.composer.tools 文案后定向 1 项复验通过。定向 lint / diff check 通过。

真实浏览器桌面及 390×844 窄屏检查：输入卡片和发送/语音位于底部，工具展开可见模型、模式、目录、审批与附件；输入 / 后可见 /new、/clear、/compact、/skills、/mission、/goal，建议列表可滚动。未发送请求；验收输入已以键盘选中删除并确认发送禁用，viewport 已 reset。此轮未验证暗色、200% 缩放、完整键盘焦点路径及全部插件皮肤；页头等其他原生控件仍待收口，不能标 FC24 整体完成。

## 119. 短会话首屏性能实测

- [x] 热切换真实 DOM 可读/编辑器可编辑分开计时，20 样本。
- [x] 临时开发入口探针测量刷新，从 navigation timeOrigin 开始，测后删除。
- [x] 保存样本与统计方法，不把短会话热缓存结果扩大为完整 FC31 通过。

热切换环境：localhost:5176 Vite 开发服务，iab 桌面 1280×720，两个已有默认 Agent 短会话（1 条用户消息、2 轮含图片历史）交替各 10 次，未发送模型请求。起点为 capture click，终点为目标 chatId 的历史正文 p 与消息 viewport 相交后的下一 RAF；编辑器独立要求新标题/路由已生效、contenteditable=true 且可见。此编辑指标只代表可编辑，不代表模型/配置准备或发送就绪。百分位采用 nearest-rank。

| 样本 | 历史正文 ms | 编辑器可编辑 ms |
| ---- | ----------: | --------------: |
| 1    |       395.5 |           177.3 |
| 2    |       187.3 |            87.2 |
| 3    |       199.8 |            89.2 |
| 4    |       175.8 |            83.6 |
| 5    |       193.4 |            70.2 |
| 6    |       180.5 |            78.6 |
| 7    |       248.3 |            99.5 |
| 8    |         195 |            88.4 |
| 9    |       204.6 |            87.4 |
| 10   |       238.8 |            83.6 |
| 11   |       201.2 |            91.2 |
| 12   |       220.2 |           118.1 |
| 13   |       249.1 |           128.2 |
| 14   |       164.1 |            83.8 |
| 15   |       175.3 |            64.2 |
| 16   |       211.4 |            82.5 |
| 17   |       290.4 |           135.3 |
| 18   |       206.7 |            94.9 |
| 19   |       264.2 |              69 |
| 20   |       162.9 |            75.5 |

历史 P50=201.2 / P95=290.4 / max=395.5 ms；编辑器 P50=87.2 / P95=135.3 / max=177.3 ms。仅当前短会话热切换场景达标，冷缓存/刷新/长会话/执行中/跨 Agent 尚未验收。Performance entries 已逐次清除，click listener 为 once，无持久观测器。

浏览器 CDP Page.addScriptToEvaluateOnNewDocument 不受工具支持，未安装成功且未触发刷新；因此改用本地 main.tsx 临时探针，测完必须删除。

刷新诊断样本（热资源、同一 1 条消息会话，非最终统计）：1) 历史 1578.3 ms、编辑器 1762.1 ms；2) 历史 1802.8 ms、编辑器 1991.5 ms，均不达标。最初 Resource Timing 默认容量不足，第二次将临时 buffer 调到 10000 才取得后段请求时序；两次均从 navigation timeOrigin 计时，未剔除应用启动时间。

第二次时序（ms）：首个 auth/status 1010→1044；resolve 1200→1488；ChatNext index 1200→1217；历史 messages 1584→1688；正文可见 1802.8；编辑器可编辑 1991.5。观测共 1215 个资源条目、1154 个 src/node_modules 模块条目（包含观测期后续加载，不能当作首屏必须模块数）。结论仅为当前 Vite 开发环境存在启动阶段与串行解析/历史加载成本，不能把短历史 HTTP 的 104 ms 误说成刷新全耗时，也不能直接推导生产 bundle 是否达标。

这两个刷新样本已证实当前未通过，先停止重复同配置 20 次失败采样，转入启动依赖与请求时序优化；修复后须重采完整矩阵。未运行 build，也不以用户禁止构建为由放宽验收。临时 main.tsx 探针与 buffer 修改已全部撤销，代码无残留。

## 120. 启动检测与应用模块加载并行

- [x] main 在 initializeConsoleHost 完成后，动态加载现有 resolveBackendInfo 并立即发起检测，与 ConsoleApp 模块加载并行。
- [x] App 首次消费传入的同一 Promise；未传入则保持原入口行为，失败/重试/卸载保护不变；不新增全局鉴权缓存。
- [x] 扩展 App 既有测试验证未就绪不挂载、同一请求复用、失败重试新请求；保留 auth/gate 行为回归。
- [x] 类型/lint，后续刷新性能复测，不宣称单项优化满足 FC31。

main 在宿主配置初始化后立即动态加载 auth/gate 并开始 resolveBackendInfo，与 ConsoleApp、主题和语言模块加载并行。Promise 通过 App 初始属性传递，App 首次挂载复用该请求；失败仍不挂载应用且显示原错误页，用户重试重新检测。未传初始请求的桌面等入口保留原流程。不改 token 校验/登录逻辑，不新增长期缓存；提前 catch 仅避免等待 UI 加载期间出现未处理 rejection，原 Promise 仍交给错误 UI。

App 既有测试新增待定 Promise/不重复请求、拒绝/新请求重试；App.runtime 与 auth/gate 两文件 20 项通过。应用类型检查通过；lint 0 errors，App 三条原有 warnings（两个多导出 fast refresh、一条 i18n effect）；diff check 通过。

浏览器刷新复测同一短会话：首次 2559.0 ms / 编辑器 2692.5 ms，首 auth 501→728 ms，resolve 1438→2042 ms；该次类型检查可能尚未结束，不能断言其导致变慢，也不能剔除该样本。确认检查进程结束后两次为 1515.2/1649.2 ms（首 auth 408→493、resolve 982→1210、history 1276→1347），1038.9/1153.5 ms（首 auth 170→200、resolve 593→675、history 851→908）。可确认请求被前移，不能从少量噪声样本宣称整体性能改善幅度；刷新仍没有稳定达标。

本轮临时 main.tsx DOM 计时探针和 Resource Timing buffer 设置已删除，main 的最终 diff 只保留启动请求并行化。未运行构建，未改后端或提交推送。后续仍需收敛启动模块图、消息/插件/主题等功能验收与完整性能矩阵，Goal active。

## 121. 历史首屏启动依赖收敛

静态内部模块图显示 ConsoleApp 可达 262 个 TS/TSX 模块；SessionItem 经 Channels/components 汇总入口引用 ChannelIcon，单独移除该边会减少 21 个可达模块。此图不计第三方包、动态导入和浏览器实际调度，不能视为性能收益测量。

- [x] 将 SessionItem 的 ChannelIcon 改为直接模块导入，不改组件行为。
- [x] 运行已有会话项和侧栏列表回归，检查 diff。
- [x] 浏览器刷新重新采样；未达标继续保留 FC31 未完成状态。

SessionItem / SidebarSessionList 两文件 54 项通过，diff check 通过。浏览器同一短会话刷新两次正文 2286.2 / 1673.9 ms，编辑器 2102.7 / 1790.4 ms，仍未达标。首样本 resolve 854.8→1625.7 ms、history 1744→2248.6 ms；不能从噪声样本认定导入调整带来耗时改善。临时 main 探针已移除，继续检查解析与历史请求的串行依赖。

补充运行既有 ChatNext.firstHistory 行为回归 1 项通过：编辑器模块与执行状态仍在等待时，历史正文和代码原文可读，未准备完的插件提交保持禁止。确认当前 identity resolve 后才能确定 agentId/chatId，不能为提速跳过归属解析或混用 sessionId；后续优化须保留该约束。

## 122. 历史助手标题过滤补齐

改动方案：复用 main 的 stripScrollHeadlines，在共享 ExecutionViewer 的助手正文展示边界过滤；不修改 canonical records、用户文本或工具数据。通过现有主聊天与只读测试验证历史、未完成标题片段及数据不变，避免给输入内容误过滤。

- [x] 先复现主聊天/只读查看器中的标题泄漏。
- [x] 共享展示层接入现有过滤，原始消息与插件记录不变。
- [x] 运行关联行为测试、类型检查及定点 lint。
- [x] 浏览器核对真实 Greeting 历史展示。

修改前两个现有测试文件中新增的 10 个展示场景均复现失败；修改后 ExecutionViewer、ConversationTimeline、原 headlineFilter 三文件共 56 项通过。应用类型检查与三个改动文件的 lint 通过。首次关联测试另发现代码增强控件断言仍同步读取 lazy fallback；改为 findByRole 等待真实复制按钮，保留语言标识、复制、下载断言，未放宽产品行为。

浏览器实际进入 Greeting，两个助手回复正文与图片正常，消息区域不再出现标题标记；未发送消息或修改后端历史。本次为开发分支的展示功能补齐，未发布；整体正式评审及 FC21 其余行为验收仍未完成。

## 123. 执行摘要与耗时国际化

方案：复用当前 i18n（其他语言缺项沿用既有英文 fallback），补充中英文执行过程、工具状态/输入输出、推理及耗时文案；保留工具真实名称和未知扩展类型；不改折叠状态或时间来源语义。发送按钮补齐现有 chat.send 键。

- [x] 补充资源并接入执行摘要、详情及耗时标签。
- [x] 扩展已有查看器测试验证中英文及缺失时间不展示。
- [x] 定点测试、lint 与浏览器中文实测。

查看器与主聊天相关测试 40 项通过，定点 lint 与应用类型检查通过。浏览器最初显示 assistant，实际历史 reasoning 消息的 name=assistant 覆盖了类型标签；调整为推理类型优先，真实 Greeting 两条摘要现显示“执行过程 · 1 思考过程 · 已完成”。既有折叠测试加入 name=assistant，最终中英文定点 2 项通过。缺失耗时不展示、正文不展示耗时的既有断言保留。未新增计时器或改变时间来源；其他语言复用项目既有英文 fallback，其他新版提示国际化尚待核对。

## 124. 真实主聊天链路与标题同步

真实浏览器在默认智能体创建“新版对话验收通过”会话（chatId=LOCAL-ID-006），发送无工具的短验收文本，流式及完成回复可见；完成后切到原版、再回新版，双方独立读取同一轮历史。第一次点击切换时执行已结束，不能据此声称运行中门禁通过。第二轮请求列出 1–100，发送后立即切换，页面保持新版并提示“执行中不能切换对话版本。”；随后点击停止，输出停在 94，刷新后内容仍在且侧栏回到空闲。未删除该验收会话。

发现：侧栏与 document.title 已采用后端新标题，新版页头仍用初次 resolve/adoptCreated 的 name。方案：仅展示标题订阅宿主会话列表，严格使用当前 owner 与 canonical chatId 匹配，不使用 runtime sessionId，不重建执行 runtime 或重新请求历史。列表缺项保留已解析的名称。

- [x] 标题更新回归覆盖同一 canonical 会话更新、运行时别名不误匹配、无 remount/重复解析。
- [x] 接入现有宿主元数据展示来源，不改变身份与状态归属。
- [x] 定点测试/类型检查及真实页面复核。

标题同步：ConversationRoute 订阅现有宿主列表中当前 owner 的 canonical 标题，首次解析名称仅作列表缺项的展示后备。路由既有测试 15 项通过、lint 通过；类型检查指出测试 fixture 漏填 SDK 列表接口必需的 messages，补齐空数组，重跑应用类型检查通过。浏览器新版页头已显示后端更新的完整标题。

反向门禁：原版提交第三条短验收文本后立即点击“使用新版”，提示“本地操作尚未结束，请稍后重试。”，仍保持原版；回复“原版门禁验收完成。”后允许切到新版。实测覆盖提交在途门禁，不把它说成已经覆盖所有恢复/停止在途窗口。

新增待修复项：第二轮在原版历史标“已取消”，新版仅展示思考步骤“已完成”，缺少整轮取消提示。只读 GET 历史确认第二轮 qwenpaw_turn_state.status=canceled，而 reasoning message.status=completed；二者语义不同。应由前端区分步骤状态与轮次终态，不能把 completed 推理步骤改成 canceled，也不能要求后端新增接口。须补齐正常/失败/取消及无过程卡片的历史展示后验收；整体 Goal active。

## 125. 轮次取消/失败的共享展示

方案：从已有 qwenpaw_turn_state 读取明确轮次终态，按 source + turnId 关联到当前窗口该轮最后一条记录；无可靠 turnId 时只标注该记录，不按文本或相邻关系合并。共享 ExecutionViewer 呈现取消/失败提示，主聊天传入完整可见记录投影避免请求/回复卡片重复提示；纯文本轮次与仅用户消息的失败/取消同样可见。保留步骤 completed，不将其改为 canceled。不改后端或 canonical 数据。

- [x] 实现共享的只读轮次结果投影与展示。
- [x] 既有测试覆盖用户/回复重复元数据、只有用户消息、纯文本、步骤完成但整轮取消、正常轮次无异常提示及 scope 隔离。
- [x] 定点测试、类型检查、lint。
- [x] 用已有被停止的真实验收轮次复核。

结果：共享查看器与主聊天两文件 42 项通过；应用类型检查、定点 lint、diff check 通过。新增中英文键已检查 JSON 无重复。首次新增取消文案与旧 chat.turnCanceled 重名，被测试和浏览器捕获；最终使用 executionTurnCanceled / executionTurnFailed，保留旧文案不变。真实验收会话第二轮目前在部分输出之后显示一次“本轮已取消”，步骤摘要仍为“思考过程 · 已完成”；第三轮正常回复无取消提示。无新模型请求、无后端修改或消息数据改写。

## 126. 历史公式渲染与正文优先

方案：新版 ReactMarkdown 当前仅启用 GFM，补接仓库已有 remark-math 识别数学节点；KaTeX 通过独立按需组件加载，仅数学节点触发，等待或加载失败保持公式原文。普通代码块与交互代码插件保持原路由，不用公式排版阻塞整条历史。KaTeX trust=false，不接受公式提供的任意 HTML/链接指令。

- [x] 共用 Markdown 接入美元分隔符行内/块级数学节点及按需排版。
- [x] 扩展现有数学测试，验证新版两个实际入口、代码边界和不可信公式。
- [x] 首屏既有测试覆盖数学模块等待/失败时正文仍可读。
- [x] 定点测试、类型检查、lint。

21 项相关测试通过：既有 mathRendering 扩展至新版主聊天/只读入口，验证行内/块级数学、代码块内美元符号不被误解析、公式不能启用 javascript 链接；firstHistory 阻塞并拒绝数学排版模块仍显示正文与公式原文；代码插件流式重解析等既有用例继续通过。应用类型检查通过，首次 lint 提示未使用 node 参数，改为检查真实 AST 节点后 lint 通过。

浏览器在既有验收会话追加第四条无工具公式消息，用户内容和助手回复的 E=mc² 与定积分均完成实际排版，截图目视确认。未改后端，KaTeX 模块只由公式节点触发，不阻塞其他正文。

尚未全量对齐公式语法：原版 SDK Markdown.js 使用 @ant-design/x-markdown/plugins/Latex；源码还支持反斜杠圆括号/方括号、部分非标准美元分隔符和 align\* 转换。当前 remark-math 尚未覆盖全部这些语法，明确保留未完成项，不能把美元公式测试通过视作 FC 渲染能力全部通过。

## 127. 原版反斜杠公式分隔符

方案：在 Markdown tokenizer 边界接入原版已有的反斜杠圆括号/方括号公式，避免全文字符串替换误改代码、链接或插件代码块。保留原始源码位置与未闭合内容，沿用原版单公式 10000 字符限制，数学排版仍按需加载。

- [x] 增加语法解析与共用数学节点展示。
- [x] 既有数学测试扩展代码/转义/未闭合/多行及美元公式边界。
- [x] 交互插件状态与首屏回归、类型及 lint。

数学测试 15 项通过，覆盖反斜杠圆括号/方括号、多行公式、代码围栏与行内代码、双反斜杠转义、未闭合输入和原版 align*→aligned 行为。未闭合语法回退为普通 Markdown，不改写消息源文本；仅数学 token 的排版文本沿用原版 align* 转换。

首次解析实验因多行 token 未保留换行事件失败，第二次暴露换行后数据 token 未重新打开；按 micromark 的事件协议补全数据 token 与换行事件后通过。类型检查同时指出插件 this 类型与 remark-parse 的 Data augmentation，修正为 Plugin 类型并显式导入 parser 类型声明后应用类型检查通过。

既有 firstHistory 与 ConversationChrome 两文件 12 项通过；追加公式前缀的插件表单状态用例单独验证通过：同一 DOM 输入控件、已编辑值和单次挂载在流式补全后均保持；定点 lint 与 diff check 通过。直接运行依赖 micromark-util-character 与四个类型依赖以已有锁定版本登记，离线 package-lock-only 未升级依赖，manifest/lockfile 共增加 10 行；npm 提示现有 @ant-design/x 与 antd peer 范围不一致，未在本项调整。

剩余 Markdown 对齐项仍需整体审计；原版 Latex 的非标准/混合美元匹配与当前标准 remark-math 的行为差异尚未裁定，不将本项通过扩大为全部 Markdown 验收通过。

## 128. 侧栏与历史路由独立加载

方案：MainLayout 静态引用 Sidebar，使侧栏依赖图在路由挂载前加载。改为独立可恢复的加载边界，保留桌面折叠偏好和移动端初始占位宽度；不调整侧栏功能、身份校验或历史请求权限。侧栏自身加载失败不得遮挡已可读正文。

- [x] 将侧栏移到独立加载边界并保留布局尺寸。
- [x] 扩展现有主布局测试，验证侧栏等待期间路由可读及恢复挂载。
- [x] 定点测试、类型检查、lint 和浏览器刷新实测；未达到 1000ms 不宣称达标。

主布局现有 accessibility/settings 两文件 26 项通过，应用 TypeScript 检查、定点 lint 通过。新增回归验证侧栏暂停时对话路由仍可读，恢复后两者均显示。浏览器实际刷新后历史、侧栏和输入区均可用。

短会话“开启新的旅程”两次刷新正文可读时间为 1583.3ms / 1389.7ms，仍未满足 1000ms。计时从 navigation timeOrigin 开始，在可视范围内出现非空历史段落后的下一帧记录；临时 DEV 测量代码已删除。样本仅用于定位，不能据此宣称 P95 达标，也不能与前次少量样本断言性能提升。保持 FC31 未验收，后续继续检查路由身份解析与页面依赖启动时序。

## 129. 会话启动与页面展示依赖分离

证据：短会话浏览器采样身份解析 1091.4–1137.6ms，历史请求 1489.4–1829.2ms，正文可读 2143.7ms。身份确认后到历史发出仍有约 352ms，期间加载 ChatNext 页面依赖。

方案：保留 index 作为 activation 的唯一创建/销毁所有者，将 ActiveConversation 展示组件独立按需加载，使历史请求不等待整个展示依赖图。身份解析、版本互斥、生命周期和接口均不变，不引入跨版本缓存或交接。

- [x] 分离展示模块与会话启动入口。
- [x] 扩展已有首屏测试，验证展示模块等待期间历史已经发出；保留页面行为与切换回归。
- [x] 定点类型/lint/测试以及刷新时序验证，删除临时测量代码。

index 保留会话生命周期所有权，ActiveConversation 仅接收 activation 并负责展示。挂起展示组件时历史已发出，展示恢复后在编辑器、代码与公式增强模块及执行状态仍等待时正文可读。原有 38 项页面行为和 15 项路由测试连同首屏用例，共 54 项通过；类型检查、定点 lint 和 diff check 通过。

测试调整记录：动态引入真实展示模块时，测试环境的冷转换/模块初始化超出 findBy 的默认等待，临时扩大等待也未解决整组情况；改为在测试导入阶段加载真实模块、由 Suspense 包装器精确控制其展示就绪，不改变被验证的正文/编辑器/执行状态等待断言。显式放弃 unknown 的测试原来在宿主每次重渲染都生成新 factory 却返回同一个 runtime（可能重复 dispose），改为稳定工厂引用，继续验证未知提交只在核对 idle 后退出且不 stop/resend。产品工厂变化时重建生命周期的规则未改。

浏览器采样：测试并行期间正文可读 2546.4ms；结束测试进程后复测 1091.0ms。后者 resolve 为 493.2–653.3ms，历史请求 838.5–892.8ms，展示模块请求从 838.9ms 开始，证实历史请求不再等待展示模块。仍未满足 1000ms，也没有足量样本支撑 P95 或性能提升结论。临时测量代码已删除；继续关注身份解析完成至入口挂载的等待和主应用启动依赖。

## 130. 补齐选区引用到新版输入区

完整清单核对发现 FC09/FC20 的 QuoteSelection 未接入新版；已有输入胶囊和插件输入能力不能替代选区引用。方案：复用既有选区浮层，增加可选的输入回调（原版默认 textarea 路径不变），新版通过受控 composer handle 追加引用段落。仅助手正文允许引用，输入尚未就绪/禁用时不显示入口；追加保留草稿与胶囊，冻结/提交/IME/语音/销毁均沿用输入守卫，不发送请求。

- [x] 接入正文选区标记、浮层及新版输入追加接口。
- [x] 扩展现有主页面和输入测试，核对追加、快捷键、作用域和守卫；原版引用回归。
- [x] 定点测试、类型/lint 检查；浏览器可验证项记录真实结果。

验证：新版主页面、首屏和原版 QuoteSelection 集成共 51 项通过；Composer 24 项通过。第一次组合运行的 Composer 两项因断言固定中文“发送”而实际当前语言为英文失败，改为匹配现有中英文可访问名称后该文件 24 项通过，未调整发送/禁用行为断言。类型检查、定点 lint、diff check 通过。

新增页级用例覆盖用户/系统不可引用、助手正文追加保留原草稿、Alt+Shift+Q 追加、切换会话消失且不调用 send。既有输入用例增加引用胶囊保留与提交序列化断言，并核对追加引用在冻结、disabled、IME、提交中和销毁后的拒绝。原版浮层仍使用原有 textarea 分支，焦点恢复顺序保持先清除选区、再聚焦。

浏览器：在既有验收会话中输入自建草稿，通过 DOM Selection 选择真实助手正文并点击“引用并追问”，看到原草稿及 Markdown 引用同时保留，焦点回到输入区；本次没有发送请求，随后清空本次自建草稿并确认发送禁用。浏览器选区由开发者工具建立，不把此证据扩大为鼠标拖动/移动端长按全部验收通过；原版拖动与键盘边界由既有集成测试覆盖。

性能检查补充：新版启动入口静态内部依赖 46 个 TS/TSX 模块，外部运行依赖仅 React/Zustand；未发现需要立即剥离的重型 UI 库，不为追逐单次 1 秒样本盲目增加预取缓存。FC31 刷新与其他场景仍未达标/未完成。

## 131. 现有插件 composer 公开接口接入

证据：bindChatComposer 只有原版页面调用，新版只有 bindChatSubmit。公开 API 实际为 read/replace/model，追加可由插件基于 snapshot.text 构造替换内容，未承诺独立 append/focus API。

方案：保留公开接口，宿主内部 Binding 可读取受控内容与编辑修订；新版 composer 在可编辑期间注册，replace 经输入守卫更新受控状态并聚焦。身份采用 agentId/canonical chatId/transport sessionId 各自字段，模型查询使用当前 settingsId 与 canonical chatId，外部引擎返回 null。禁用/设置变更/提交/录音/IME/卸载使旧绑定失效；冻结期间拒绝读写，不能用相同文本掩盖编辑后撤销。

- [x] 接入绑定和受控内容版本，不改变现有插件类型契约。
- [x] 扩展现有 host composer / 新版输入测试，覆盖快照、编辑回退、身份、模型和冻结。
- [x] 原版与新版相关回归、类型和 lint。

实现：hostSdk/composer 的内部 Binding 可提供 content（受控文本+编辑修订），仍以实际挂载的输入元素和绑定对象校验生命周期；write 可返回 false，公开 replace 不再把宿主拒绝写入报告为成功。新版以 valueRef/revision 为内容来源，不依赖隐藏 textarea 的 input 事件推断 Lexical 编辑。绑定结束后延迟聚焦也失效。公开 SDK 类型未改，原版不需要适配。

73 项定点测试通过（host composer、新版 Composer、主页面、首屏），覆盖既有原版 DOM 绑定、受控修订、相同文本编辑回退、一次性/伪造快照、scope/绑定切换、禁用/冻结、异步模型失效、模型与胶囊替换、首屏及主页面行为。应用类型检查通过，定点 lint 与 diff check 通过。

浏览器直接调用实际 window.QwenPaw.chat.composer：read 返回当前 default/canonical chat 身份；replace 成功写入自建验收草稿并聚焦，再次复用同一快照返回 false；model 返回当前界面模型 qwen3.8-max-0902 / dashscope。未调用发送，已清空自建草稿并确认发送禁用。此证据证明公开接口在真实页面生效，不替代每一个现有插件端到端验收。

## 132. 快捷指令渠道筛选与交互验收

方案：按 main 的技能可用规则补齐空 channels 数组回退为 all；复用既有 scoped command catalogs 测试补充渠道组合，核对来源排序/冲突、键盘补全及模式请求准备现有回归。浏览器验证补全和参数输入，不通过执行 /clear 或 /new 改动用户历史。

- [x] 先复现空 channels 技能丢失，再最小修复。
- [x] 指令、输入及模式准备定点回归。
- [x] 浏览器菜单/补全证据及 FC01–FC06 验收差距登记。

main 的 isSkillAvailableInConsole 已用 git show 核对：空 channels 与缺省均回退 all。扩展原有跨 agent 测试后先失败，唯一缺项为 /empty-channel；修复一处筛选表达式后通过，未改 API 或原版。补充外部 harness 指令目录实时更新/禁用测试；Loop 参数保留测试补充 /new 和带参数 /compact，均不被已选模式强行改写。

指令、Loop、提交设置与 Composer 四文件 51 项通过；新增外部目录回归后 scoped command catalogs 文件 4 项通过（共 52 项不同用例）。定点 lint 和 diff check 通过。

浏览器当前 native 会话实际显示 /new、/clear、/compact、/skills、/mission、/goal；方向键两次+Tab 得到 /compact 后置空格，继续输入中文参数保持 /compact 保留关键决策，菜单关闭且未发送。已删除自建草稿。技能实际配置为空/未展示不作为全部技能场景的浏览器通过证据，插件建议注册/卸载和外部后端声明行为由定点测试验证。

FC06 的真实命令副作用仍待端到端核对；本次不能把模式准备保持文本与已有请求准备测试，扩大为 /clear、/new、/compact 的全部后端结果已验收。首屏 FC31 仍保留未通过。

本项最终应用类型检查（tsc --noEmit -p tsconfig.app.json）通过。

## 133. 专用会话快捷指令真实执行

方案：通过已有页面新建专用验收会话，先执行 /skills 验证菜单以外的请求/响应/历史链路。只在该验收会话核对上下文命令，不清理或删除用户既有会话。后端语义已只读检查：/clear 重置当前上下文；/new 可能创建后台 auto-memory，因此仅在确认空上下文时测试，不将一般新建页面等同于 /new 命令。/compact 受现有配置与上下文限制，应如实展示服务器结果。

- [x] 实际执行 /skills，确认请求结束及历史保留。
- [x] 在专用上下文核对可安全执行的上下文命令及结果。
- [x] 记录实际通过范围与未覆盖分支，不改后端配置。

真实浏览器通过“新建任务”创建专用会话 LOCAL-ID-007（标题由 /skills 自动更新为 Skills），按顺序发送 /skills、/compact 保留关键决策、/new、/clear。

- /skills 返回 No skills are currently available for this channel，未误当普通生成消息。
- /compact 带中文参数成功提交，返回 No messages to compact / Current memory is empty，未伪装压缩成功。
- 在前一结果确认上下文为空后执行 /new，返回 No messages for auto-memory / No action taken，未触发有内容时的 auto-memory 分支，URL 保持同一 canonical chat。
- /clear 返回 Context Reset / Active model context is now empty / Plan state cleared；仍显示前三条历史。

刷新后四条用户指令及四条回复均完整可读，侧栏 idle，输入为空、发送禁用，上下文用量为 0%。未改后端配置或清除用户原有会话，专用会话保留作为验收证据。本轮没有修改代码，因此没有重复执行前轮已通过的测试。

附带核对 FC18：用户消息目录按四条指令顺序展示，点击 /skills 后首条历史实际位于视口（top 265px），上一条禁用、下一条可用；点击回到最新消息后导航恢复到最后一条，回到底部入口消失。该证据为短会话，不扩大为长历史/跨分页/运行中导航通过。

剩余：有内容时压缩与 /new 自动记忆分支、执行中/断线命令窗口、其他后端真实命令仍未端到端覆盖。原有传输/模式/上下文 reset 回归不能替代这些实际分支；保持整体任务未完成。

## 134. 历史目录浮层与宿主按钮样式

方案：用户消息目录当前在正文之前直接展开整个 ol，会占用消息区高度。改为同一导航内的定位浮层，限定宽高并内部滚动，保持目录数据/定位逻辑不变；Escape 关闭并回焦触发按钮，点击外部关闭。使用现有 Antd Button 替换新版宿主页头、目录及消息操作的原生默认按钮，插件自定义渲染不做全局样式覆盖。

- [x] 目录浮层与键盘/外部关闭；宿主按钮统一。
- [x] 扩展现有目录回归，运行相关页面/操作回归。
- [x] 浏览器确认展开前后正文区域尺寸不变，窄屏边界与焦点行为（§139 补齐）。

本轮定点回归共 56 项：首轮 54 项通过，目录 aria-current 查询落到 Antd 内部 span、停止按钮中文自动加空格导致 2 项失败。改为按按钮角色验证 aria-current，宿主按钮关闭自动插空格后，相关两文件 44 项通过。历史优先与消息操作两文件在首轮已通过。目录的 Escape 回焦及外部关闭已获行为回归证据，浏览器尺寸与窄屏检查仍未完成，不宣称视觉验收通过。

## 135. 已有会话历史优先（再次确认）

遵循用户最新优先级：进入已有会话后首先绘制真实历史正文，输入区、设置、执行状态恢复及重型渲染独立就绪。首屏占位不计可读；不为展示速度提前解锁发送。沿用架构方案“已有会话的加载优先级”，不降低原 FC31 门槛。

- [x] 核对现有分阶段加载与既有 firstHistory 回归。
- [x] 确认编辑器、执行状态未就绪及代码/公式模块失败时，正文仍可读。
- [ ] 继续优化并实测刷新历史可读 ≤ 1,000 ms；上次 1,091 ms 仍未达标。
- [ ] 补齐长历史、运行中、跨 agent 和冷缓存的实测矩阵。

本轮 firstHistory 定点回归通过；没有把单测时长或骨架出现时间当作浏览器秒开证据。刷新性能优先于非必要视觉润色，整体开发与验收尚未完成。

本轮修正目录 error 条件的 unknown 类型后，应用类型检查、涉及组件定点 ESLint 与 git diff --check 均通过。

## 136. 身份解析期间并行预加载历史展示组件

方案：仅在已选择新版的 NextRouteContent 中，将 ActiveConversation 与 index 模块同时预加载。保持核心激活、历史请求及页面挂载依赖已解析的 canonical 身份；失败继续交由既有 lazy boundary 处理，不增加缓存或执行状态兼容层。旧版不预加载新版展示组件。

- [x] 扩展既有路由测试并复现，试验实现后验证通过；因优化未获浏览器证据，测试扩展随试验撤回。
- [x] 试验并行 import，路由及历史优先 16 项通过；最终撤回并行加载尝试，保留既有实现。
- [x] 浏览器同会话采样，未达到 1 秒，也未证明并行预加载收益。

§136 实测：同一 Skills 会话、Vite 开发服务、无测试并发。临时 DEV 帧探针在消息 region 内存在非空且与视口相交的 article 后下一帧打点，以 navigationStart 为起点；不是生产构建性能结论。并行预加载两次历史可读为 1529.3 / 1597.7 ms；恢复原加载顺序后的对照为 1248.5 ms。样本少且启动时刻波动，不能断言并行加载必然变慢，也不能声称优化成功，因此撤回该尝试及对应测试扩展。

对照请求时间：身份解析 578.1–675.5 ms；历史请求 744.6–796.3 ms；展示模块从 744.8 ms 开始。下一步重点核对历史响应至正文可读间约 452 ms 的展示依赖与渲染，同时保留更早启动链路作为后续分析点。临时探针和资源缓冲设置已删除，没有永久监控或后端变更。

§134 浏览器补充：桌面目录展开前后历史 region 均 top=169px、height=281.1484375px；Escape 关闭且焦点回到用户消息目录按钮。窄屏边界尚未验证，原 checklist 第三项仍不整体勾选。

## 137. 能力注册表与配置表单依赖分离

方案：ActiveConversation 静态依赖图包含 114 个本地模块；useBackendCapabilities 经 plugins/harnesses 同步加载 SchemaSettings、ConfigFields 与 @agentscope-ai/design。将仅供后端配置页的 SchemaSettings 移至独立模块并按需加载，保留 HarnessSettings 的公开接口、插件优先级、注册表实例和表单合并语义；不改后端及数据格式。使用现有 lazyWithRetry 边界恢复机制。

- [x] 拆分配置表单，保持实际插件 SettingsComponent 同步选择。
- [x] 扩展既有配置页行为回归，验证 schema 值回填与修改；运行能力指令和历史优先回归。
- [x] 检查静态依赖减少与浏览器历史可读结果，不将依赖减少等同于秒开达标。

§137 结果：SchemaSettings 原实现原样移至 plugins/HarnessSchemaSettings.tsx，由既有 lazyWithRetry + 局部 Suspense 按需加载；实际插件 SettingsComponent 分支保持原同步行为。ActiveConversation 静态依赖从 114 个本地模块降为 113 个，已不再沿该依赖图引入 ConfigFields 或 @agentscope-ai/design。

扩展 AgentBackendFields 原测试文件验证 schema 回填、编辑时保留未展示字段、外部值更新、禁用时隐藏表单且保留设置。初次失败来自全局 design-mock 的 useForm 返回空对象；该文件改用真实 Antd 表单实现后 8 项通过。加上首轮通过的历史优先 1 项、指令能力 4 项，共 13 项不同回归通过。初次类型检查读取到测试夹具错误的 string 类型，已改为接口规定的 text；最终应用类型检查、定点 ESLint、Prettier 和 diff check 通过。

浏览器刷新专用 Skills 会话后历史、输入和已有操作均显示正常，资源记录未加载 HarnessSchemaSettings/ConfigFields；首次正文可读 1278.9 ms，仍未达标。该次采样期间类型检查可能尚在运行，不以它和前轮单样本对比推断提升/退化。临时帧测量探针与资源缓冲设置已删除。没有运行 build、修改后端或提交推送。

## 138. 正文与 Markdown 解析模块分阶段显示

方案：保留 ConversationMarkdown 的公开 props 和最终渲染实现，将现有 Markdown/GFM/数学解析及插件代码块实现整体移入独立模块。轻量入口在模块加载期间显示消息原文（保留换行、自动换行、React 文本转义），富文本就绪后接替；模块加载失败时保留原文，不能用整页错误覆盖已有历史。原文包含 Markdown 标记，属于明确的临时降级，不能将这一样本扩大为全部富文本已就绪。只读查看器使用同样的文本可读边界并保留无交互插件权限。

- [x] 拆分渲染模块，最终代码插件、数学与外链实现原样保留。
- [x] 扩展既有 firstHistory 测试，卡住整个 Markdown 模块时正文仍可读；数学、消息、插件相关回归通过。
- [x] 实测首次正文可读并确认最终 Markdown 展示；精确富文本完成时间与长历史滚动矩阵仍未验收。

§138 实现：原 ConversationMarkdown 渲染实现移至 ConversationRichMarkdown，轻量入口使用局部 Suspense + 原文 fallback；原文由 React 转义并保留换行，加载失败后仍能接收新的流式文本。公开 props、主聊天插件上下文、只读无插件上下文及最终渲染实现不变。

回归：四个文件（firstHistory、mathRendering、ConversationTimeline、ConversationChrome）38 项通过；新增独立故障注入用例覆盖同一富文本模块加载失败时主聊天/只读正文保留、危险 HTML 转义及消息更新，与 ChatNext、ExecutionViewer 三文件 71 项通过，共 109 项不同用例。故障测试独立模块隔离用于覆盖 React.lazy 的拒绝缓存，未复制已有解析测试。定点 ESLint 和 diff check 已通过。

浏览器专用 Skills 会话，临时探针按视口内实际 article 文本下一帧记录：首次 2547.9 ms（历史请求 1542.1–2460.0 ms），复测 1423.0 ms（历史请求 972.6–1018.9 ms）。均未达标，不能将新加载边界当成性能验收通过。最终四条指令历史、列表、操作和输入区正常显示，两次最终距底部均为 0px。本次富文本探针检查 article p，可能匹配用户消息段落，因此不将其数值作为助手 Markdown 完成的可靠时间。长历史、阅读中异步增强、精确富文本完成仍待验证。临时探针/缓冲设置已删除，无后端或持久数据变更。

§138 最终应用类型检查（包含新增故障回归）通过，确认临时测量代码已清理。整体目标与 FC31 仍未完成。

## 139. 窄屏历史阅读与输入建议浮层

浏览器 390×844 验收：用户消息目录展开前后历史区域均 top=200px、height=392.1484375px、width=310px；浮层 left=68/right=378/top=196/bottom=418，未越出视口，无横向溢出。Escape 关闭有效。聊天工具默认收起，展开后仍保留 219px 历史空间，快捷指令可通过两次 ArrowDown + Tab 补全为 /compact，未发送。

发现：输入 / 时建议列表参与正常文档流，历史高度降至 180.1484375px。方案：建议菜单以输入容器为定位基准显示在其上方，限定视口高度并内部滚动，保留列表语义、搜索、键盘补全和触发逻辑；不改变其他控件。仅局部 CSS 变更，优先实测展开前后正文高度与菜单边界，不新增镜像测试。

- [x] 修改输入建议的浮层定位与高度边界。
- [x] 窄屏与桌面确认历史尺寸不变、菜单可见及键盘补全可用。
- [x] 清除自建草稿、恢复默认视口，记录实际验收范围。

§139 修复后：窄屏 390×844，布局过渡结束后，建议展开及补全关闭两状态下历史均 left=68/top=200/width=310/height=392.1484375px，截图确认菜单在输入区上方可见，未横向溢出；ArrowDown×2 + Tab 完成为 /compact。桌面历史展开前后均 left=312/top=169/width=928/height=281.1484375px，菜单 top=313/bottom=513，高 200px，Escape 关闭后输入焦点保留。自建草稿清空、发送禁用、默认视口已恢复；没有提交消息。

本项仅修改输入建议 CSS 定位，不新增单测、不重复运行类型检查或全量测试，使用实际布局与键盘操作验证。并非真实触屏/软键盘仿真，不能扩大为移动设备全场景验收；长输入、软键盘导致的矮视口与滚动仍待补齐。FC31 首屏性能仍未通过。

## 140. 只读入口核对与收件箱会话定位歧义

入口事实：SidebarSessionList → SubagentHistoryPreview → canonical resolve → ReadOnlyConversationViewer；Inbox → InboxExecutionPreview → InboxExecutionViewer。两个读源只提供读取方法，组件不创建执行 runtime。当前浏览器收件箱为空，主侧栏没有子会话条目，因此真实数据的入口验收仍不足，不伪造业务数据。

待判假设：ViewCronSessionButton 在轨迹 target_user_id 为空时跳过用户筛选并 find 首项，可能把共享 session_id 的不同用户会话混淆。最强反证已核对：ChatManager.create_chat 阻止完全相同三元组重复，因此撤销“完整三元组重复”假设；但 executor 支持 share_session，target_user_id 为空时请求 user_id 回退 cron，轨迹仍保存空目标用户字段；不同用户共享 session_id 的会话可形成，当前筛选无法唯一确定 canonical chat。

方案：扩展既有入口测试，使用不同 user_id/相同 session_id/channel 及空轨迹用户字段复现；只有唯一匹配才跳转，多个候选提示身份不明确，保持收件箱可继续查看只读轨迹。保留正常唯一定位、删除和读取错误行为。不修改后端，不猜测 canonical ID。

- [x] 入口复现歧义输入，确认旧实现误跳且正常身份对照通过。
- [x] 明确空目标用户按后端语义回退 cron，补唯一候选要求和中英文提示。
- [x] 定点入口回归与应用类型检查、定点 lint、diff check 通过；实际数据验收限制已记录。

§140 方案细化：明确的空 target_user_id 按 executor 已确认语义回退 cron 后精确筛选，保持此合法路径可用；元数据缺失无法推导身份时，仅唯一候选允许跳转，多候选提示歧义。首轮真实形状测试已复现误跳 /chat/another-user-chat，正常身份对照通过。

§140 证据：后端只读核对 executor.py 的 req.user_id = target_user_id or cron、share_session 与 trace.meta 的构造；manager.py 的三元组去重反证已记录。修改前两项参数化入口回归（明确空目标用户、缺失目标用户）均误跳 /chat/another-user-chat；修复后整个既有 ViewCronSessionButton 测试文件 8 项通过。空字段与缺失字段分开处理，未建立新格式兼容层或修改后端。可观察后果限当前代码与生产形状输入的入口复现，不宣称已观测到线上误跳事故。

当前浏览器收件箱显示“暂无推送消息”，未创建定时任务或注入伪业务记录；子智能体入口也缺少实际记录，端到端数据验收保持未完成。代码级只读边界已核对：两个源仅暴露 read/readPage，不向组件传入 send/stop/resume，主聊天 agent 未因预览而切换。

## 141. 只读查看器语言资源接入

方案：将子智能体历史、收件箱执行快照和复制/预览反馈接入现有 react-i18next，增加中英文资源。保留中文默认文案以符合现有初始化回退，不改变读源、canonical scope 或快照模型；复制反馈存语义状态而非固定语言字符串，以支持查看期间切换语言。入口按钮与 drawer 标题同样翻译。后台返回的未知状态保留原值，不编造状态含义。

- [x] 接入五个只读组件/入口的语言资源，保持行为不变。
- [x] 扩展现有查看器回归：切换语言后快照/复制反馈更新，读请求不重发，无执行命令。
- [x] 定点组件及入口回归、应用类型检查和定点 lint 通过，已记录仍缺少真实轨迹的限制。

§141 验证：ExecutionViewer 与既有 ViewCronSessionButton 两文件共 40 项通过。新增用例使用隔离 i18next 实例真实渲染两个只读查看器，先展示英文、执行本地复制后切换中文；验证复制反馈随语言更新、读源各调用一次且 canonical scope 不变，页面无输入框和发送/停止/批准按钮。入口测试的翻译替身补充默认文案参数支持，既有 canonical 导航与空用户歧义测试仍通过。

本项不将当前空收件箱下的组件回归扩大为真实轨迹端到端验收，也未改变 FC31 未通过状态。后台未知状态仍按原值显示；无后端、持久消息或用户语言偏好修改。

§141 定点格式检查发现测试文件格式残留，已格式化该测试文件并复检；未运行全量格式化或 build。

## 142. 专用验收会话真实消息分叉

方案：使用此前创建的 Skills 专用验收会话，通过最后一条回复的分叉操作执行已有后端检查与确认，验证新会话使用独立 canonical chat ID、历史可读、原会话保留。分叉会新建一条测试会话，不删除或清理用户会话；不改后端实现/配置。不以仅出现确认框作为成功。

- [x] 原会话空闲、目标回复和确认范围核对。
- [x] 执行分叉并验证独立 URL、可读历史及输入区。
- [x] 返回原会话验证保留，记录实际能力和失败限制。

§142 真实结果：最后一轮成功创建 Skills (1)，canonical chat LOCAL-ID-008；刷新保留四轮 8 条消息。在新分支执行 /skills 后为五轮 10 条，返回原 Skills 会话仍四轮 8 条，新增记录未写回原会话。第一轮分叉预检查被拒绝（Incomplete turn boundary），没有创建第二分支。

## 143. 尊重历史中的逐轮分叉能力

待判事实已核对：真实历史接口 turn_fork_capabilities 第一轮为 false，后三轮为 true；新版 Timeline 未接入此字段，仅凭 turnId 显示分叉。main TurnForkAction 对历史 can_fork !== true 隐藏操作。前端点击的 turnId 来自历史 qwenpaw_transcript_position，不是数组位置；后端 api.get_fork_capability 对 transcript_store.can_fork_turn 为 false 返回当前错误。

方案：有界历史窗口汇总当前页内的逐轮能力，随刷新、定位与页面淘汰更新；Timeline 隐藏服务器明确禁止的分叉。缺少历史能力的实时回复继续点击前检查，确认/创建时仍复核，不能把历史 true 当作执行许可。只读查看器不获得分叉接口。不改后端边界或历史记录。

- [x] 扩展有界窗口与消息操作测试，覆盖 false/true、淘汰和刷新。
- [x] 接入窗口能力投影与 Timeline，保留点击复核。
- [x] 真浏览器确认第一轮隐藏、可用轮次仍可分叉，继续验证较早可用轮次边界。

§143 验收结果：窗口、Timeline、ChatNext 三文件 66 项回归通过；补充刷新能力 true→false 断言后，窗口文件 16 项再次通过。应用类型检查与五个改动文件定点 ESLint 通过。能力投影随有界页淘汰，刷新以新响应覆盖，不放宽点击前和创建时的后端检查。

真实浏览器刷新原 Skills 后，第一轮只有复制、后三轮保留分叉，共 3 个分叉入口。选择第二轮 /compact 回复，确认后创建 Skills (2)，canonical chat LOCAL-ID-009；初次和刷新后均只有前两轮 4 条消息，不包含 /new、/clear。返回原会话仍 4 轮 8 条消息、3 个分叉入口。此证据覆盖末轮与较早可用轮次分叉、独立历史与刷新持久化；不声称后端拒绝的第一轮可分叉，也未修改后端限制。

用户最高优先级仍为进入已有对话时历史正文先可读。FC31 刷新 ≤1000ms 尚未达标；以上功能验收不替代性能验收，整体任务未完成。

## 144. 历史正文刷新关键路径重新测量

现存页面资源缓冲已截断，不能用于完整归因。方案：在启动入口加入临时资源缓冲和可见正文下一帧探针，使用专用 Skills 会话刷新采样，对照身份解析、历史返回和 ActiveConversation 加载；不并行运行编译任务。测完删除全部临时探针，仅保留事实记录，不凭两次样本宣称 FC31 通过。

- [x] 采集两次刷新实际正文可见时间与关键请求。
- [x] 清理入口临时探针，检查差异并记录下一优化依据。

§144 两次专用 Skills 原会话刷新，真实可见 article 非空正文下一帧时间分别 1257.5ms、1602.5ms，均未达标。第一次 resolve 540.3–647.8ms，历史请求 953.0–1170.2ms，ActiveConversation 模块本体 953.3–968.8ms。第二次 resolve 830.5–992.8ms，历史请求 1077.0–1144.1ms，ActiveConversation 本体 1077.2–1101.1ms，但其后续依赖 inputRecall/submissionSettings 到 1377ms、readingPosition 到 1454ms、approval 到 1521ms，正文到 1602.5ms。模块本体完成不代表整个静态依赖图可渲染。

结论限定：当前 Vite 开发服务中，启动前段和模块请求存在显著波动；第二次历史返回到正文可见仍约 458ms。尚未取得生产包性能证据，按约束未运行 build。下一优化应评估如何让历史阅读不等完整 ActiveConversation 依赖图，并保留阅读位置、插件渲染与错误恢复；不能仅凭拆分模块宣称收益。两次样本不足以替代既定 20 次/多场景验收。临时 main.tsx 探针与缓冲设置已删除。

## 145. 历史先读的异步布局稳定性回归

ActiveConversation 静态图约 109 个本地源码文件。终端容器包裹整个阅读与输入树，直接用懒加载 fallback 替换会带来重挂载风险；暂不执行这种改法。先扩展既有 Timeline/Viewport 集成测试，覆盖异步内容尺寸变化通过 ResizeObserver 保持当前消息偏移、底部读者继续跟随及卸载后回调失效。不新增重复测试文件，不声称 jsdom 几何模拟等价真实浏览器长 Markdown 验收。

- [x] 扩展既有观察器测试，验证阅读中增长与底部跟随。
- [x] 定点回归与格式/lint 检查，记录浏览器验证缺口。

§145 结果：扩展既有 Timeline 观察器集成测试，设置真实组件的可控 DOM 几何：读者在消息内 offset=-30px，内容前段增高 180px 后 scrollTop 从 430 调整为 610，仍保持相同 key/offset 且非底部；主动回底后，再增长 100px 正确跟随至 1280。卸载后回调保持失效。Timeline、firstHistory、readingPosition 三文件共 17 项通过，定点 Prettier/ESLint 通过。无生产逻辑修改，未重复运行类型检查或 build。

限制：这组证据证明 ResizeObserver 与阅读锚点的组件接线，以及已有异步渲染/编辑器加载隔离；不证明段落内部文字在 Markdown 排版变化后的像素位置，也不代替真实长消息浏览器验收。FC31 刷新仍未通过，不能把回归补齐记作性能改善。

## 146. 实际工具轨迹与折叠耗时验收

方案：使用自建 Skills (2) 验收会话，通过新版输入请求一次只读 pwd 查询，明确不得创建、修改或删除文件。检查工具调用/结果、折叠摘要和来源明确的耗时，完成后刷新核对历史；只对可核实的展示记证据，历史不返回时间时不要求伪造。遇到审批先核对真实命令范围，不修改全局权限。

- [x] 实际只读工具执行与完成状态可见。
- [x] 折叠/展开、工具输入输出、耗时来源和文本无耗时核对。
- [x] 刷新保留与限制登记，同步 FC19/26 证据。

§146 实际结果：Skills (2) / LOCAL-ID-009 新增一轮只读 pwd 验收。真实 execute_shell_command 输入为 {"command":"pwd","title":"Read current working directory"}，工具输出与最终答复为工作目录，无其他工具调用。完成后折叠执行组包含两段思考和一个工具，显示本轮服务端耗时 20.0s、工具“已观察 0.1s”（title 明确为本次连接观察耗时）；最终纯文本没有单独耗时。工具展开后输入/输出分别可读，关闭过程组后仍保留摘要与答复，输入清空、会话空闲。

刷新后仍有 3 个过程项、工具输入输出和 completed 状态；过程组默认折叠，时间数字不保留。只读历史 API 核对发现未返回 response created_at/completed_at 或显式 duration。工具 call/output metadata.timestamp 分别为 17:13:58.926789、17:13:59.076873 UTC，二者 finished_at 都为整轮 17:14:09 UTC；不能作为工具结束时间。B06 限制获真实样本支持：不把消息时间差或整轮结束时间当作工具耗时，不持久化本地观察来冒充后端事实。

本次实际工具执行未触发审批，因此不能证明审批操作通过；没有验证并行工具、失败工具及刷新中的执行恢复。本轮只做运行验收与文档记录，无生产代码修改、无重复测试或 build。

## 147. 非空上下文压缩指令验收

方案：在已完成 pwd 的自建 Skills (2) 中发送 /compact 保留工具验收结论，验证现有后端压缩链路、明确结果、原 canonical URL 与持久历史。仅该测试会话上下文发生正常指令变更，不清理用户会话或改后端。

- [x] 确认会话空闲并发送带参数 /compact。
- [x] 核对非空分支结果及 URL、历史保留。
- [x] 刷新验证持久结果并更新 FC06 证据。

§147 真实结果：在空闲 Skills (2) 中发送 /compact 保留工具验收结论，服务端返回“Nothing to compact / Context is already minimal (2 message(s)) / No turns were evicted”。输入清空、运行恢复空闲、canonical URL 仍为 LOCAL-ID-009；刷新后四轮 8 个正文 article 保留，工具过程仍在对应回复内。这是非空最小上下文分支，不是 Compact Complete 成功压缩分支。

后端只读核对 command_handler.py:516 附近：evicted==0、folded==0 且索引/摘要条件满足时返回该正常结果。未修改压缩阈值、保留策略或后端配置来制造成功。真实归档/压缩结果、有内容 /new 自动记忆副作用仍待独立验收，不能用本项豁免；暂无前端错误证据，不新增实现或重复单测。

## 148. 工作区与文件引用胶囊真实交互

方案：在自建 Skills (2) 空闲会话读取工作区文件面板，选择现有普通文本文件验证预览、插入引用、胶囊查看/编辑和关闭返回焦点。只编辑自建未发送草稿，不修改文件、不发送文件内容；清理自建草稿。若无合适文件，不创建业务文件来伪造数据。

- [x] 工作区打开、目录和文件读取、作用域核对。
- [x] 引用插入、查看/编辑、关闭焦点和草稿清理。
- [x] 记录可验证范围与剩余缺口。

§148 实际结果：Skills (2) 工作区面板读取 default 目录，预览现存 skill.json（空 skills 清单）；通过文件面板读取，未点击编辑/保存文件。关闭面板后输入 @ski，建议同时列出 skills/ 和 skill.json，选择文件形成胶囊且未发送。点击胶囊打开引用详情，预览读取同一文件；关闭预览焦点回到详情中的预览按钮。

将引用文本编辑为同一路径 :1-2 并保存，胶囊显示 skill.json · 1–2，焦点回输入区。ControlOrMeta+Z 恢复原 @ 文件引用，ControlOrMeta+Shift+Z 恢复范围引用。详情删除后胶囊消失、发送禁用、输入聚焦；最后清空残余空格并确认空白输入。全程未提交消息、未修改源文件或配置。

范围限制：本次插入走 @ 建议，不声称验证文件编辑器选区插入；未测试剪贴板跨应用、跨 agent 文件访问、文件保存冲突或触屏。FC15/28/29 对应子项补充真实证据，整体矩阵状态不扩大为全部通过。

## 149. 引用详情的键盘焦点

§148 浏览器已观察到点击引用胶囊后焦点仍留在主编辑器。方案：打开可编辑引用详情时聚焦引用文本框，Escape 取消后沿现有逻辑恢复主编辑器，不改序列化或持久数据；扩展既有取消/非法格式测试验证焦点、Escape 与草稿保留。

- [x] 既有测试补焦点断言并确认当前失败。
- [x] 最小焦点修复及相关回归、定点 lint。
- [x] 浏览器键盘编辑/取消验证和草稿清理。

§149 结果：新增“打开详情即聚焦引用输入”断言在修复前失败；ReferenceNode 仅增加 textarea autoFocus，原取消/保存/删除逻辑不变。既有测试扩展重开详情聚焦、Escape 丢弃未保存编辑与保留原草稿，完整 Composer 文件 25 项通过，定点 ESLint/Prettier 通过。仅 JSX 属性变更，不新增类型或公共接口，未重跑应用类型检查。

实际浏览器确认点击 skill.json 后焦点为“引用内容”textarea；将详情值改为未保存路径后 Escape，原 skill.json 胶囊保留，焦点回主输入区。最后清空自建草稿，发送禁用，未提交请求或改源文件。

验证纠正：jsdom 中“取消后回主编辑器”焦点断言失败，补 tabIndex 仍失败，不能归因于仅缺可聚焦属性；已移除该无效环境补丁，不为测试修改生产焦点逻辑。打开详情焦点与 Escape 内容语义保留自动化断言；主编辑器焦点回归由上述真实浏览器证据证明。测试输出另含既有 getComputedStyle 伪元素未实现提示，结果通过。首屏性能目标仍未满足。

## 150. 超过三页的真实短历史分页

方案：自建 Skills (1) 分支已有 5 轮，通过 UI 追加 11 次 /skills 至 16 轮，使用同文本真实指令验证身份去重而非文本去重。随后加载旧页跨过三页窗口边界、使用目录定位和返回最新，核对可读内容与 DOM 保留范围。不创建用户业务记录，不改后端/数据库，不发送长篇模型任务。生产构建许可已单独询问，收到答复前不运行 build；本项独立继续。

- [x] 核对起始会话及真实记录，补足分页样本。
- [x] 加载较早页跨窗口边界并核对同文本记录不合并。
- [x] 目录定位/返回最新与刷新核对，登记限制。

§150 真实结果：Skills (1) / LOCAL-ID-008 从 5 轮追加 11 次 /skills 至 16 轮，全部经 UI 发送、终态返回后再提交下一条。刷新首批 10 个 article；加载较早页依次 20、30、22 个 article（最后窗口仅余 1+5+5 轮，最新 5 轮被淘汰），出现“加载较新消息”。同文本没有合并，目录真实列出 16 个用户条目。

目录选择已淘汰的第 16 轮后重新读取最新窗口，共 10 个 article，最后目录项 aria-current=true；再选择第 1 轮，正文只含该轮 2 个 article，首条 top=169px 与 viewport top=169px 对齐。点击回到最新消息后恢复 10 个 article/10 个不同稳定锚点，距底部 0px。输入为空、发送禁用、会话空闲。该浏览器证据覆盖窗口淘汰与首尾目录寻址，不等价于万级长文本、分片消息、运行中分页或 1 秒性能验收。

生产构建许可仍待用户答复，未执行 build，也未新建服务进程。本轮未修改生产代码，无重复测试。

## 151. 工具 renderer 接入缺口与边界

源码核对发现：ConversationTimeline 的 ExecutionViewer 没有消费 customToolRender 或 PluginContext.toolRenderConfig；main 则合并两者。SDK Tool.tsx 实际给 renderer 传 {data}，包含配对 content 和 status。旧内置卡片控制又通过 resolveBackendSessionId 读取旧 sessionApi.lastActiveChatId，而新版不写该旧状态；不得仅接渲染而把控制命令发给旧会话。

方案：在主聊天 Timeline 显式注入工具展示渲染，ExecutionViewer 保持无全局插件依赖；先接入注册表 customToolRender，传 detached 展示数据、身份明确的 scope，失败保留通用输入输出，注册/卸载即时更新。只读查看器不注入插件 renderer。旧 PluginSystem/内置卡片接入必须同时解决其控制身份与版本门禁，作为本节未完成项，不能把注册表接入宣称完整插件兼容。

- [x] 主聊天注册表工具渲染、故障回退与临时数据隔离。
- [x] 扩展既有插件测试，覆盖替换/卸载/只读不调用。
- [ ] 旧工具卡片控制身份与生命周期核对并完成接入。

§151 首阶段：ExecutionViewer 增加显式 renderTool 展示入口；只有主 Timeline 注入 ConversationToolRenderer，读查看器不消费注册表。按 main 的后注册覆盖规则选择 customToolRender，以 structuredClone 生成配对工具 data（调用及输出），保留现有声明字段并增加 canonical conversation scope；不修改持久记录。插件异常通过现有边界回退通用输入输出，重新注册后边界重建，卸载恢复默认卡片。

现有 ConversationChrome 测试扩展真实 Timeline 接线：只读不调用、主聊天调用、插件修改展示参数不污染 canonical message、卸载回退、异常回退及重注册恢复。与 ExecutionViewer、Timeline 三文件共 55 项通过，定点 ESLint/格式/diff 检查通过。首轮类型检查仅测试 renderer 的过窄 props 注解报错，已改用公开插件支持的 Record<string, unknown>，应用类型复检进行中。

本节未完成：旧 PluginSystem 注册和内置卡片仍未接入；它们的控制能力依赖旧活动会话与环境 agent，必须完成显式身份和版本门禁后接入。注册表接口的宿主 toolRender 镜像也需核对 disposer，不能把旧表中的残留当作有效注册。另 cards 注册尚需核对消费路径。此次不是完整 FC19/FC22 验收通过。

§151 最终应用类型复检通过。旧卡片控制身份/门禁、旧注册生命周期以及 cards 消费核对仍为后续必做项；不启用默认新版或声明完整交付。

## 152. 工具 renderer 单一注册生命周期

源码确认 hostSdk.toolRender 同时写 PluginSystem 与 chatExtensions，返回 disposer 只移除后者，disposeAll 也只清后者；未来合并旧工具表会复活已卸载 renderer。方案：删除双写镜像，PluginSystem.getToolRenderConfig 在旧注册结果之上投影 chatExtensions 的有效工具列表，订阅只对工具列表引用变化转发通知。保留 builtin→legacy→注册表优先级与原旧注册 API；不新增本分支格式兼容层。

- [x] 扩展宿主现有测试复现覆盖/卸载残留。
- [x] 单一注册源修复，验证覆盖回退、批量卸载、旧路由保留和取消订阅。
- [x] 定点回归、类型/lint 检查，登记旧卡片身份仍未闭合。

§152 验证：新增宿主生命周期回归在修复前因卸载 overlay 后仍返回 overlay 而失败，修复后相关 install/chatExtensions/hostExternals 三文件 54 项通过。覆盖两个同插件注册、跨插件覆盖、提前卸载旧注册、当前注册卸载恢复下层、disposeAll 恢复 legacy、重复 dispose 不破坏下层、旧路由保留、无关欢迎字段不触发工具通知，以及取消订阅后不再通知。

应用类型检查通过。install.ts 与 install.test.ts 的 ESLint 通过；hostExternals.ts 全文件 ESLint 有 7 处既有 no-explicit-any 错误，使用 git show HEAD 原文通过 eslint --stdin 复核同样 7 处错误（行号仅因新增代码偏移），本次未新增 any，也未扩大修改清理旧接口。格式与 diff check 通过。该基线 lint 限制如实保留，不声称全部 lint 通过。

§151 的旧工具卡片控制身份和版本门禁仍未完成；此次只消除双写生命周期隐患，未擅自接入依赖旧活动会话的控制组件。生产构建许可仍待用户答复。

## 153. 已有对话历史可读优先：调整下一步实施顺序

用户再次明确：进入已有对话时，先让历史消息可读，优先级较高。沿用已有首屏验收规范，不降低 FC31 门槛。下一步优先处理正文呈现的加载依赖，§151 旧工具卡片控制接入仍必须完成，但排在这项之后。

源码核对：ChatNext/index.tsx 在 activation.start 启动历史读取后，仍以整块 ActiveConversation 的 Suspense 占位等待视图模块；ChatNext.firstHistory.test.tsx 也在释放 displayChunk 后才断言正文可见。因此现有测试证明编辑器/执行状态不阻挡正文，尚未证明主视图增强依赖不阻挡正文。§144 刷新两个样本 1257.5 / 1602.5 ms，不能宣称首屏秒开。

后续改动方案：缩小历史呈现必需的依赖范围，优先保持同一个消息视口和稳定记录身份，逐步启用输入区、工具增强及辅助操作；避免以另一套临时历史渲染器替换正文而丢失滚动位置、文本选择或折叠状态。请求与状态仍由统一 activation/runtime 管理，不重复读取历史，不绕过身份确认，也不提前放开发送。具体组件拆分须结合依赖核对后实施。

- [x] 确认优先级、现有源码阻塞点和未通过的刷新证据。
- [ ] 调整首屏呈现依赖，确保增强模块不阻挡真实历史正文。
- [ ] 扩展既有 firstHistory / 阅读位置测试，覆盖延迟增强模块、切换会话及增强就绪后的阅读连续性。
- [ ] 浏览器重测点击与刷新：以目标会话可见历史正文绘制为终点，输入区时间另记；记录失败样本，不以骨架屏或单测替代性能通过。

生产 build 许可仍未收到答复，不运行 npm run build。本节目前仅完成核对和实施顺序调整，未改生产代码，不声称完成上述优化。

§153 第一项具体改动：拆分共享 TerminalDock 的布局容器与终端操作区。布局保持同步、历史 children 的层级和实例保持不变；终端操作区首次打开才动态加载，打开后关闭保留该组件实例，继续沿用既有标签管理、按 scope 重置和终端关闭语义。改动共享终端组件，不修改原版对话页面，不引入新的协议兼容层。

- [x] 提取终端操作区并局部加载，关闭的终端不启动模块加载。
- [x] 扩展既有 TerminalDock 测试：模块延迟时历史/草稿仍在，加载完成及开关不重建聊天；保留现有标签操作和身份回归。
- [x] 运行相关定点测试及类型/lint，随后进行真实刷新测量；不预先宣称这一处拆分足以达到秒开。

§153 第一项结果：TerminalDock 保留原分栏容器，将原 Dock 操作实现原样提取到 TerminalDockContent，首次打开才动态加载；关闭后保留操作组件状态。扩展既有首项终端测试，暂停操作模块导入，证明关闭时不加载，打开等待时输入 DOM/草稿不变且不发终端 API，模块到达后聊天仍不重建。TerminalDock、ChatNext.firstHistory、ChatNext 三文件共 57 项通过；应用 TypeScript 和三个变更文件 ESLint 通过，diff check 通过。

浏览器已有 Skills (1) 16 轮会话，两次有效刷新首屏真实正文为 2047.0 / 1999.3 ms，均未达标。两次记录分别有 1180 / 1174 条资源，容量临时扩至 5000，均没有 TerminalDockContent/TerminalView 请求，证明关闭终端的按需加载路径生效；不证明总体性能改善。第一次 resolve 871.6–1039.1 ms，历史请求 1400.3–2010.0 ms；第二次 resolve 1046.6–1471.3 ms，历史 1481.6–1590.7 ms，正文至 1999.3 ms 才绘制。历史返回后的依赖等待以及历史请求启动前的链路仍需进一步缩减。终端按钮受实际环境鉴权限制不可打开，真实终端打开行为仍以已有行为测试覆盖，未通过修改鉴权强行验收。

诊断纠正：初始 Network 事件记录已截断，默认 Resource Timing 仅 250 条，均不能用于模块缺失证明；初版探针误把锚点属性当作 article 自身属性，未生成时间点，相关刷新作废。改为锚点容器内 article 后仅采用上述两次有效值。临时 resource buffer/MutationObserver 探针已从 main.tsx 完整移除。未执行 build、未改后端、未声称 FC31 通过。

## 154. 消息下载操作退出历史同步依赖

源码确认 MessageContent 同步导入 downloadFileFromUrl，后者同步引入 Tauri core/dialog 和跨桌面运行时辅助。文本历史无需下载能力，附件展示也只在用户点击下载时需要它。方案：将导入移至下载点击路径，保持统一跨平台下载实现、取消静默、失败提示和防重复点击。历史渲染、媒体地址及鉴权规则不变；扩展既有下载和 firstHistory 测试，不新增重复测试文件。

- [x] 下载模块按操作加载，保留取消和错误行为。
- [x] 既有测试验证历史可读阶段无下载模块加载，以及下载成功/取消/失败恢复。
- [x] 定点测试、类型/lint 和证据记录。

§154 结果：MessageContent 改为点击下载后动态导入统一下载工具；模块加载失败与下载失败均进入既有错误提示，DownloadCancelledError 仍静默，busy/finally 与地址/文件名保持原逻辑。firstHistory 既有用例增加模块工厂观测，确认真实正文可读时未加载下载模块；ExecutionViewer 既有下载用例增加取消、失败和再次成功验证，未新增测试文件。两文件 33 项通过，应用类型、三个变更文件 ESLint、格式及 diff check 通过。未重跑完整测试或构建。

这是同步依赖缩减证据，不是刷新性能改善证据；本节没有重新采集浏览器计时，FC31 最近有效测量仍为 §153 的 2047.0 / 1999.3 ms，继续未通过。主视图及启动链路的其他依赖拆分仍未完成，整体目标保持进行中。

## 155. 输入历史回填退出正文同步依赖

核对 useConversationRoute：后端 resolve 确认身份后才挂载新版并启动历史，保留该身份约束，不引入猜测会话身份的预取。ActiveConversation 仍同步导入仅上下键回填使用的 inputRecall 模块。方案：回填工厂在首次调用时捕获作用域/记录快照，首次 move 才动态加载实现；模块等待前后检查同一个 AbortSignal，取消后不创建读取器，不发送晚到请求，保持单读取器与原上下键语义。

- [x] 回填模块按交互加载，身份和取消贯穿模块等待。
- [x] 扩展现有首屏用例证明历史可读不加载回填模块，以及卸载期间的晚到导入不发起回填。
- [x] 运行首屏、回填及主页面既有回归和类型/lint，登记性能仍未通过。

§155 结果：ActiveConversation 的 inputRecall 改为 type-only 导入与首次 move 动态导入，工厂捕获当前 canonical scope 和记录快照，导入前/构造读取器前/执行 move 前检查 AbortSignal，同一次回填复用读取器。既有 firstHistory 用例确认正文和编辑器就绪都未请求该模块；ArrowUp 触发导入后卸载，释放模块不创建读取器；再挂载 next-chat，正常回填且读取器持有新 chatId/agentId 和有效 signal，没有发送执行请求。与 ChatNext 和 inputRecall 既有回归共 42 项通过；定点 ESLint、应用类型和 diff check 通过。

本节未采集新浏览器时延，不能从按需加载或单测推导秒开通过。§153 主视图依赖与 FC31 全矩阵仍未闭合，§151 工具卡片身份、cards 注册等原范围仍待完成。未执行 build、未改后端、未提交推送。

## 156. 注册卡片的请求/回复入口

main 将 ChatList.cards 合并进 SDK cards，后注册覆盖；SDK Bubble/Cards 给选中的组件传 code/data/id/index/isLast/context.onInput。新版未消费此列表，属于原功能缺口。先补 AgentScopeRuntimeRequestCard / AgentScopeRuntimeResponseCard 两个消息卡片入口，在现有 ConversationMessagePlugins 外层按原优先级替换，数据沿统一 detached 展示投影，组件异常回退当前主聊天渲染，卸载/重注册实时生效。只读 ExecutionViewer 不接注册表。

卡片 context.onInput.onSubmit 接当前 activation 的提交/附件准备与版本门禁，复用欢迎插件的准备代码；欢迎仍限空会话及 idle，历史卡片允许走现有 native steer 规则。不会引入 SDK 状态或在浏览期间加载未注册组件。媒体子卡片 Text/Images 等与任意 SDK 自建 cards 数据仍需单独核对，本节完成不代表全部 cards 兼容。

- [x] 请求/回复卡片注册消费、隔离与回退。
- [x] 统一提交入口与已上传附件，保留欢迎限制和卸载后拒绝旧回调。
- [x] 扩展既有插件与主页面用例，验证覆盖/卸载/错误/只读/真实提交接线。
- [x] 定点测试、类型与 lint，登记剩余能力差异。

§156 结果：ConversationMessagePlugins 消费 cards 的两个根消息入口，后注册覆盖，外层替换优先于原 request/response scalar 渲染；异常回退原主聊天显示，卸载恢复，重注册重建边界。传独立克隆的 data、稳定行 id、code/index/isLast 和带 disabled 的 context.onInput；尚未就绪时不提供提交回调。ExecutionViewer 的只读路径完全不调用卡片注册。

ActiveConversation 共用 submitPluginInput 处理欢迎与历史卡片；卡片附件支持 SDK 二维列表展开后交给现有附件 owner 校验，欢迎仍限空会话和 requireIdle。既有主页面测试扩为 welcome/card 两种：发送文本与附件进入当前 transport；版本冻结时两种都不发送；解冻恢复；卸载后旧卡片回调不发请求。插件测试覆盖请求和回复、只读隔离、展示数据突变不污染记录、覆盖卸载和错误恢复。首轮四文件 66 项通过，追加冻结门禁及修正测试参数后两文件 54 项通过（重叠回归，不累加计数）。

首轮类型检查指出新增测试漏传 readHistoryRecords 的 requestKey，已补 card-page，应用类型复检通过；定点 ESLint、Prettier 与 diff check 通过。测试中的 bad card 日志来自有意抛错的回退用例。没有额外导入 SDK 或任何具体卡片实现，不增加根消息默认渲染的静态组件依赖。

未完成：Text/Images/Videos/Audios/Files 子卡片的实际消费路径、任意 SDK 自建 cards 数据、旧工具卡片的显式控制身份仍待核对/实现；真实外部插件浏览器验收仍缺证据。已有插件若依赖 SDK 私有 context/hook 或 builder 实例，不能从上述公开字段支持推断完全兼容。FC31 最近实测仍未通过，未改变默认版本门槛。

## 157. 用户消息媒体子卡片

核对 SDK Request/Card.tsx：Text 逐段生成，Images/Videos/Audios/Files 按同类型聚合，首次出现位置决定卡片顺序；Files 的 onClick 接收 fileInfo。main HostBubbles 的助手媒体直接使用 DefaultCards / DownloadableAudios，不消费用户子卡片注册。

方案：ExecutionViewer 增加显式可选正文展示入口，只有主 Timeline 的 request 行注入子卡片投影；未注册时沿原正文，注册时按原卡片数据字段/分组调用，展示数据克隆，异常回退该组原内容。文件动作归属当前记录 scope，使用现有 URL 处理与预览入口。助手、工具、只读不注入。

- [x] 用户 Text/Images/Videos/Audios/Files 注册、分组与回退。
- [x] 已有插件测试覆盖媒体数据、作用域文件预览、隔离和卸载。
- [x] 类型/lint 与相关回归；任意私有 SDK cards 和上下文仍明确不宣称兼容。

§157 实现：新增 ConversationRequestCards 只在主聊天 request 行接入；Text/Images/Videos/Audios/Files 按 SDK 公共数据字段投影、同类媒体合并，插件获得独立克隆。Files.onClick 使用当前记录 agentId/chatId 和原 URL 解析规则打开预览，聚焦来源为当前卡片内活动元素或卡片容器；没有匹配注册时返回原正文。媒体 URL 纯逻辑移到 transport/mediaUrl.ts，由默认媒体和插件文件回调共用，避免重复规则及组件模块导出函数的 Fast Refresh 警告。未改后端或持久消息。

既有 ConversationChrome 文件新增综合媒体用例：两张图片聚合、音视频/文件字段、文本展示突变隔离、只读不调用、助手文本不替换、canonical scope 文件预览、故障仅回退对应图片组、卸载恢复原内容。最终与 ExecutionViewer/Timeline/firstHistory 四文件共 59 项通过，定点 ESLint 无错误/警告，diff check 通过；应用类型复检结果随后登记。

首轮测试 58 通过/1 失败，失败为既有代码插件卸载后等待增强按钮的 1 秒超时（已有原始代码回退仍在）；该文件单独复查 15 项通过。测试已在卸载后明确等待 vi.dynamicImportSettled，再校验代码增强按钮，不修改生产延时或增大断言超时；上述最终四文件复查通过。错误回退测试的 broken media/bad card 控制台输出为刻意抛错的验证。

该结果不构成外部插件端到端验收，也不证明首屏秒开；任意 SDK 私有 cards 格式、直接 SDK hooks 与旧工具控制身份仍未纳入通过结论。

§157 最终应用 TypeScript 检查通过。所有临时测试进程已结束，无 build、后端修改、提交或推送。

## 158. 显式归属的工具控制入口

旧 useToolCallControl 仍调用 resolveBackendSessionId，OffloadBanner 直接调用 ambient toolCallsApi 并写旧后台任务 store，不能直接挂到新版。新版 createBackgroundTaskTransport 已校验 known tool IDs + agent_id + session_id；复用此校验建立 createToolCallControls，而不再实现一套会话解析。

方案：明确的 ConversationSession 与当前聊天工具身份 predicate，查询/策略读取绑定 X-Agent-Id；取消、转后台、禁止自动转后台和延长期限统一进入 tool-control 本地门禁，门禁覆盖归属 GET 和后续 POST，所有请求不自动重试、沿同一取消信号。只扩展已有行为测试验证误归属不发命令、冻结不准入、请求在途不可切换。UI 适配、旧卡片 hook/provider 和后台任务回流是后续必做项，本节不提前接入旧卡片。

- [x] 统一工具命令入口及明确作用域、取消和本地门禁。
- [x] 扩展既有归属/并发测试，覆盖全部命令和拒绝路径。
- [x] 类型/lint 与相关行为回归，保留旧卡片 UI 接入未完成状态。

§158 结果：新增 runtime/toolControls.ts，复用 createBackgroundTaskTransport.getInfo 的严格归属验证，五种命令统一携带显式 Agent header、取消 signal、no-store 和 retries=0。tool-control lease 从归属读取前保持到 POST 返回/失败，既阻止版本冻结，也与 agent-settings 互斥；缺 canonical identity、未知 tool、错误归属或取消均拒绝发命令。策略读取同样显式指定 Agent。现有后台任务 transport 接口未增加必选方法，避免污染已接入的消费者。

扩展既有 backgroundTasks.test.ts，参数化覆盖五种命令、正确路径/请求体、归属查询和 POST 期间不能冻结、命令完成释放、错误 owner/未知 tool/取消不发 POST、版本冻结与 agent-settings 拒绝、失败不重试且释放，以及策略读取作用域。连同 activityGate 和后台任务 owner 三文件共 31 项通过，应用类型、定点 ESLint/格式和 diff check 通过。

当前入口尚未连接旧 UI，不宣称旧工具卡片已恢复：下一步需纯展示控制 context（不在主首屏引入旧 SDK 状态依赖）、useToolCallControl / OffloadBanner 消费注入 API、后台任务回流新版 owner，之后才能挂载 builtin 与 legacy PluginSystem renderers。首屏秒开与完整外部插件验收仍未完成。

## 159. 旧工具卡片的显式控制上下文

方案：新增纯 React context，仅 type-import API 和后台任务登记参数，不引入旧 SDK/sessionApi。旧 useToolCallSessionId、useToolCallControl 和 OffloadBanner 在存在 context 时消费其 runtimeSessionId/API/后台任务查询与登记；没有 provider 的原版沿现有路径。作用域切换/卸载后，leave-calling 的晚到查询也不得登记背景任务。新版 provider 将在后续连接 §158 控制入口和新版 background owner；本节先完成并验证旧消费者的注入边界，不提前挂载内置卡片。

- [x] 纯 context 与三个旧消费者注入，保留原版无 provider 行为。
- [x] 既有测试验证显式身份覆盖、API/后台任务隔离及旧请求晚到丢弃。
- [x] 定点回归、类型/lint，登记新版 provider/renderer 接入仍未完成。

§159 结果：新增 ToolCallControlContext 只运行时导入 React，其余 API/登记签名为 type-only。useToolCallSessionId 在 provider 存在时直接使用 runtimeSessionId（空值也不回落旧映射）；useToolCallControl 的 resolver/API/已登记任务判断/登记回调全部可注入，异步 effects 正确依赖注入环境；OffloadBanner 的手动和自动操作使用同一注入 API 与身份。无 provider 的旧路径保留。leave-calling 最后一次查询增加 cleanup 标识，作用域变化或卸载后不登记旧任务。

三份既有测试初轮 62 项通过，随后将晚到查询测试扩为卸载/会话切换两种，hook 文件 9 项复检通过。证据包括空注入身份不读旧映射、注入 API 不调用 ambient API、背景登记不落旧 store、横幅使用明确 runtime 而非旧传入值，以及上述晚到查询丢弃。应用类型、定点 ESLint/格式和 diff check 通过。

尚未完成新版 provider 和 builtin/legacy renderer 挂载，故本节只证明注入边界，不宣称实际旧工具卡片已经可用；下一步必须把 §158 的安全控制入口、当前 activation 的归属与新版 background owner 一并连接。首屏性能仍未通过，未执行 build、未修改后端、未提交推送。

## 160. 新版会话持有工具控制生命周期

方案：conversation runtime 复用自身 knownToolIds，持有工具控制及取消 signal，dispose 只释放前端请求不停止后端工具；activation 暴露此 owner 给主视图。展示层适配旧卡片 API 参数，校验 runtimeSessionId / known tool ID，所有方法使用 runtime 的同一个 signal；后台任务登记转为刷新新版 background owner，禁止写旧 store。主 Timeline 外包纯 context provider，无 SDK 或 builtin 静态导入。旧内置/legacy renderer 的终态语义仍需核对后才挂载。

- [x] runtime 生命周期、activation 投影和主视图 provider。
- [x] 既有 runtime/主页面测试核对真实注入、取消/冻结/陈旧 callback、后台任务回流。
- [x] 定点回归、类型/lint，保持 renderer 挂载与首屏性能未完成记录。

## 161. 优先保障进入已有会话后历史正文可读

用户补充优先级：进入已有对话先让历史消息可读。后续开发优先排除历史加载与正文渲染的阻塞，再完善工具卡片等增强功能；§160 保留未验收状态，不提前关闭。

- [x] 核对历史请求与执行状态并行，状态响应不阻塞历史发布；正文不等待输入区、代码高亮和公式增强。
- [x] 复跑既有 firstHistory 行为测试，确认当前开发改动未破坏上述契约。
- [ ] 继续缩短真实点击/刷新至首屏历史正文可读的时间，完成 ≤1000ms 实测验收。

验收终点为目标会话首屏实际历史正文可读，不是骨架、标题、空容器或加载提示出现。历史先展示基础正文，输入能力和增强渲染就绪后补齐；跨会话不得沿用旧正文冒充新会话首屏。真实刷新此前约 2 秒，仍不达标，行为测试通过不等价于性能验收通过。

§161 行为复检：ChatNext.firstHistory.test.tsx，1 文件 / 1 项通过。覆盖历史在输入区、执行状态及渲染增强未就绪时可读，且未准备好的发送入口仍被拒绝。本次未新增重复测试、未运行 build；真实首屏性能仍待优化与实测。

## 162. 身份解析期间并行加载历史展示模块

证据：NextRouteContent 只预加载 index，ActiveConversation 的动态加载直到 index 挂载才触发，形成身份解析 → index 挂载 → 展示模块加载的串行等待。将 ActiveConversation 与 index 同时预加载，保持独立失败处理，不等待展示模块才能启动历史请求；旧版不触发新版预加载，身份尚未确认不挂载页面。此调整属于 §161 首屏优先的已授权范围，不改变路由归属、历史读取或版本选择。

- [x] 并行预加载展示模块，保持懒加载错误由页面边界处理。
- [x] 扩展既有路由预加载测试：旧版不加载、解析期间已加载、身份确认前不挂载。
- [x] 路由与 firstHistory 定点回归及 lint/格式检查；真实刷新性能仍以浏览器实测为准。

§162 结果：ConversationRoute 在新版分支的 effect 中并行 import index 与 ActiveConversation，分别处理预加载拒绝，不改挂载和请求身份门禁。既有路由预加载测试增加 display 模块探针，确认旧版不加载、新版解析期间开始加载且未提前挂载；路由与 firstHistory 两文件 16 项通过，定点 ESLint/Prettier 与 diff check 通过。

浏览器开发服务实测 Skills(1) 16 轮会话刷新，临时 MutationObserver 检查 [data-conversation-anchor] article 非空正文并在下一 RAF 记时，资源 buffer 5000。两次结果 1837.7ms / 1626.4ms，均展示最新 5 轮 10 篇消息；1186 个资源。第一次 index / ActiveConversation 起始 955.4 / 955.5ms，resolve 955.7–1113.3ms，history 1492.2–1604.8ms；第二次 index / ActiveConversation 811.3 / 811.4ms，resolve 811.7–969.9ms，history 1354.5–1455.5ms。证实预加载与解析并行，仍未达到 ≤1000ms，样本不足以证明稳定提升。身份确认至历史请求仍有约 380ms，为后续优先检查点。临时探针及 buffer 设置已移除；无 build、后端变更或提交。

## 163. 完整复制不阻塞历史核心加载

进一步诊断：临时标记显示一轮 index ready 2474.5ms、activation start 2481.8ms；热缓存复测为 1101.6 / 1102.7ms，历史请求 1103.1ms 发出。主要等待位于模块就绪之前，不能据此归因于请求调度或 Suspense。第二轮历史返回 1181.1ms，正文标记 1583.2ms，后续渲染仍需进一步定位。静态 AST 检查入口依赖 47 个本地模块，外部运行时仅 React/Zustand；activation 静态 import copyHistory 带入 conversationRows/viewGroupKeys/copyText，复制并非首屏必需操作。

方案：仅在 activation.copy 调用时动态加载完整复制能力，继续沿原有请求 AbortController，卸载取消后禁止开始读取。扩展已有首屏测试确保复制模块未在历史呈现时加载，并复跑既有复制与页面测试。不引入重复历史缓存、第二个读取 owner 或路由快照交接。

- [x] 完整复制按需加载并保留失效检查。
- [x] 首屏与既有复制行为回归，定点检查。
- [x] 移除临时诊断探针，不将本轮诊断数据作为性能达标证据。

§163 结果：activation.loadCopyText 在原归属检查、AbortController 登记之后动态加载 copyHistory，加载返回后立即检查 signal，再沿原实现分页读取。已有取消测试参数化为 import 前 dispose（不发历史请求）及读取中 dispose（signal 取消且晚到响应拒绝）；firstHistory 验证复制模块不参与正文首屏。复制/首屏/主页面三文件 47 项通过，定点 ESLint/Prettier 和 diff check 通过；应用类型检查尚在运行，结果另记。主页面测试有既有 jsdom getComputedStyle pseudo-elements 提示，不影响通过结果。临时源码探针已移除，浏览器刷新确认 fc31 mark 为 0、历史 10 篇正常展示。未执行 build，无后端改动。

§163 应用 TypeScript 检查最终通过；本轮验证进程均已结束。首屏 ≤1000ms、§160 工具 owner 完整验证及总体验收仍未完成。

§160 补齐验收：当前 runtime 持有 toolControl signal/commands，activation 投影给 ActiveConversation 纯 provider；展示适配只接受 runtimeSessionId + knownToolId，释放时 abort，不调用后端 stop。扩展既有 runtime 测试验证错误身份/未知工具/冻结拒绝、不通过 read 暴露命令、显式 Agent header 和 signal、历史窗口淘汰后仍保留已知归属、后台登记刷新当前 owner、dispose 后旧查询/取消失效。主页面测试真实注册 tool renderer，折叠时不挂载、展开收到 runtime 身份，切换 canonical chat 后旧 API 失效，新卡片收到新 owner，卸载后策略读取也拒绝。四文件 66 项通过，应用 TypeScript、定点 ESLint/Prettier、diff check 通过。

本节只完成工具控制上下文，不代表 builtin/legacy 卡片已挂载；后者需以真实轮次终态处理无结果调用，且只能在展开后加载。历史首屏 ≤1000ms 与完整插件验收仍未完成。

## 164. 工具卡片使用明确轮次终态

方案：历史从同一来源/turn_id 的 qwenpaw_turn_state 读取明确终态，不能把 function_call 的 completed 当作执行结束；实时投影记录每个 response 中的消息，在 response 明确终态时标识其记录结束，多 response 分开归属，断流不冒充完成。Timeline 将该只读证据提供给工具渲染。随后展开时才懒加载 legacy/builtin 注册，继续通过纯工具 owner 使用命令，插件错误退回原始内容，保留动态覆盖/卸载。旧全局 turnEndedProvider 不引入新版。

- [x] 历史与实时工具终态证据及既有回归。
- [x] 展开时加载旧注册卡片，归属上下文和错误/卸载边界。
- [x] 首屏与卡片行为验证，登记未知终态限制。

§164 结果：历史终态按 source + turn_id 分组，单个 call 消息的 completed 不参与判定；实时投影仅在 response 明确 completed/failed/canceled/cancelled 时记录该 response 的消息键，第二个 response 重新收集归属，断流不标记结束，materialized replay 在 replay_end 才发布。记录键证据由 runtime 传给 Timeline，纯 ToolCallTurnEndedContext 供新旧工具 renderer 使用。

新增 ConversationLegacyToolRenderer 仅在展开且已有显式工具 owner 时动态加载，读取现有 PluginContext.toolRenderConfig；chatExtensions 注册优先，卸载后恢复 legacy/builtin。组件更换可恢复错误边界，缺注册/加载中/错误均退回原始输入输出。首屏测试确认未加载 legacy 模块，只读查看器仍不挂载该路径。

验证：liveProjection/runtime/ExecutionViewer/ConversationChrome/firstHistory 五文件 86 项通过；修复测试缺少 content 字段及 hook 依赖警告后，应用 TypeScript、定点 ESLint/Prettier、diff check 通过，ConversationChrome 16 项复检通过（不与前轮相加）。错误边界测试主动触发的 renderer 错误日志、既有 jsdom pseudo-element 提示不代表失败。浏览器初次使用保留页面仍显示旧代码，刷新后在 Skills(2) 的历史 pwd 调用中实际显示 Shell 内置卡片“已执行 Read current working directory”，展开显示原目录输出；本次未发送执行请求、未操作后台任务。

限制：未知终态或缺 turn_id 的历史不按文本或位置推断归属；保留原始内容，不声称所有旧记录均可恢复完整终态。任意外部插件的 SDK 私有 hooks/独立 API 行为仍需实插件验收；本节证明现有注册展示入口和内置 Shell 卡片，不代表所有插件全部兼容。真实首屏 ≤1000ms、完整 FC01–31 矩阵、正式评审及默认新版开关仍未完成。未执行 build、未改后端、未提交推送。

## 165. 根主题 Provider 使用独立包入口

已安装 @agentscope-ai/design 1.0.29 的 lib/index.js 将 ConfigProvider 原样重导出自 components/commonComponents/ConfigProvider；bailian 两套主题仅分别用同包 generateThemeByToken + 原 JSON 生成。总入口还重导出 CodeBlock、PromptsEditor、Markdown 等首屏非必需组件。方案：App 直接导入同一 Provider、同一生成器和原始主题 JSON，保留相同 Provider 树、生成参数与配置，不替换主题实现或延迟主题注入。仅改变入口，不复制主题 token；后续版本升级必须核对这些包内路径。

- [x] 验证独立入口等价性；实测无收益后撤回产品改动。
- [x] 类型/定点 lint/格式检查（已有警告如实保留）。
- [x] 浏览器复核并记录首屏结果，不以 import 减少代替秒开验收。

§165 结论：此优化尝试撤回，不保留新的包内路径依赖。候选代码的 App.runtime/firstHistory 11 项通过、应用类型检查通过；App ESLint 无错误，存在原有两个 only-export-components 和一个 i18n effect 依赖警告。浏览器 Skills(1) 刷新 1836.7 / 1777.8ms，均 1191 资源、10 篇历史，未达标且无稳定提升证据。第一轮 resolve 1013.1–1145.7ms、history 1327.7–1727.3ms；第二轮 resolve 901.9–1112.3ms、history 1224.1–1406.2ms。

进一步含 export 的静态路径追踪：UpdateTakeoverPage、Header、LanguageSwitcher、AppBrand 也引用 design 总入口；已安装包 Button/index.js 又从 ../../.. 导入 Tooltip，故仅替换根 Provider 入口无法移除总入口。当前不改第三方包、不替换这些现有控件或主题语义；不能因首屏压力默默缩减功能。临时 main.tsx 探针和入口候选均已移除。当前根启动性能仍需整体依赖治理及生产环境验收，build 仍未授权、未执行。

## 166. 工作树评审：历史窗口缺结果不能判定工具中断

评审对象为当前未提交工作树，基线 main 3585145b0d047d50e2d23c985c94d006fc5ae86f，不是对该 SHA 的交付裁决；禁止提交/新建评审 worktree 的用户范围保持不变。采用 paw-code-review 的证据门禁，最终全量评审仍未完成。

候选：historyWindow 在锚点定位或淘汰较新页后标记 hasNewer；旧卡片在 turnEnded 且当前缺 result 时判为 interrupted。但分页后的缺 result 可能仅代表未加载。方案：将现有 history.hasNewer 传至 Timeline；该情况下没有配对结果的工具先保留原始查看，不挂载会推断运行/中断的旧卡片。已有 customToolRender 的显示契约保留；已配对完整工具不被较新页存在一概禁止。

- [x] 既有插件卡片测试复现较新页未加载时的错误中断展示。
- [x] 最小接线修正并复检首屏与主页面。
- [x] 登记工作树评审范围、证据和剩余项，不提前标记全量评审通过。

§166 结果：已复现缺陷，修复前既有 legacy 卡片用例在 hasNewer=true 时仍显示 error（1 项失败、15 项跳过）。ActiveConversation 将 history.hasNewer 传给 Timeline 和工具 renderer；仅在没有自定义注册、尚有较新历史且缺配对结果时退回原始展示，避免旧适配器误推断中断。较新历史读取完成后恢复旧卡片。修复后 ConversationChrome、ChatNext、firstHistory 三文件 58 项通过，应用 TypeScript、定点 ESLint/Prettier 和 diff check 均通过。主动错误边界场景的日志不代表测试失败。

本轮仅完成该分页反例修复，整体代码评审仍未完成。历史正文先于编辑器、富渲染和工具卡片可读仍是最高优先级；真实刷新 ≤1000ms 仍未达标，不以骨架屏或单测耗时代替浏览器指标。不改后端、不运行 build、不提交推送。

## 167. 首屏诊断：注册阶段仍加载旧 SDK 展示依赖

- [x] 使用现有浏览器 CDP CPU profiler 采样刷新，不增加服务或执行 build。
- [x] 将热点映射到安装包源码及本地加载路径。
- [x] 核对插件同步接口和内置卡片注册边界，提出并验证最小延迟加载改动。
- [x] 对照真实正文可读时间验收，不将 CPU 样本等同于首屏改善。

Skills(1) 刷新 CPU 采样跨度 3856.64ms，前 2500ms 样本中 Prism/refractor languages.DFS 自耗时合计约 113.48ms，GC 约 79.915ms；(program)/(idle) 分别约 1090.729/506.434ms。调用栈包含 cshtml、pure 语言注册 → register → insertBefore → DFS；安装包对应 chunk-44FXDX2T 与全语言注册 chunk-4FABWI4D，后者由 @agentscope-ai/chat 优化入口引入。本轮没有正文首帧标记，不能把这些时间全部认定为历史首屏阻塞，也不能据此宣称首屏达标。Profiler 已停止并 disable，未改页面内容或持久浏览器设置。

包含 import/export 的 TypeScript AST 静态依赖检查发现两个明确入口：hostSdk/install → hooks → @agentscope-ai/chat；registerBuiltinCards → cards/index → ReadFileCard → shared/index → DefaultBlock / MediaPreview（后者还连接 MediaDownload）→ @agentscope-ai/chat。PluginContext 在 requestIdleCallback 中并行导入 install 与 registerBuiltinCards；注册文件静态导入完整 BUILTIN_CARD_REGISTRY。因此 §164 的展开懒渲染仅推迟新版卡片挂载，并未让全局卡片注册的展示依赖按需加载。主入口 main.tsx 的静态图不包含动态导入 App，不能将其检查结果解读为完整启动图。

下一步优先核对同步 SDK hooks 和卡片注册契约，避免通过延迟整个插件系统造成快捷指令、注册动作或渲染扩展缺失。当前未修改产品源码；首屏 ≤1000ms、完整功能及插件验收均保持未完成。

§167 实施细化：保持同步工具名注册及原有 aliases，cards/index 的导出改为各自动态 import 的稳定组件包装；包装自行提供 Suspense，加载期间显示工具名、输入和输出。v1Adapter 的 GenericToolCard 也通过同一延迟导出，防止回退路径重新带入全部展示依赖。hostSdk/hooks 改为已安装 SDK 同一 ChatAnywhereSessionsContext 导出路径，不更换上下文或返回语义。异常模块沿现有 lazyWithRetry/页面与插件错误边界处理。

- [x] 卡片导出延迟加载，注册映射及 hook 语义不变。
- [x] 既有注册/适配器/hook/首屏测试验证，类型及定点静态检查。
- [x] 检查剩余启动路径并复测浏览器，不以模块数直接宣称性能达标。

§167 结果：cards/index 的所有原有命名导出及工具名映射保留，改为稳定的延迟组件；内置卡片注册仍同步完成，Shell aliases 共用同一包装，未知工具回退走延迟 GenericToolCard。Suspense 等待期间显示原始名称/输入/结果，解析占位文本仅发生在等待组件实际渲染时，加载后不重复序列化。SDK hook 的深路径与已安装包总入口重导出为同一函数/Context，未改变返回值语义。

验证：注册、v1Adapter、host hooks、firstHistory 四文件 22 项通过，ConversationChrome 16 项通过；最终占位组件抽取后 v1Adapter 11 项复检通过（不叠加为新测试数）。应用 TypeScript 与定点 ESLint/Prettier、diff check 通过。Chrome 错误边界测试有主动抛错日志，测试结果通过。

浏览器结果：Skills(1) 两次刷新临时正文标记 3286.9ms / 2703.1ms，资源各 615（此前约 1191）。第一轮 resolve 1801.4–2009.7ms、history 2362.7–3241.5ms；第二轮 resolve 1216.4–1619.2ms、history 1727.1–2660.8ms。扩大 resource buffer 后确认未展开工具时加载了 SDK 会话 Context 独立入口，但没有旧 SDK 总入口/全语言注册 chunk/ShellCard 请求；展开 Skills(2) 历史工具后 ShellCard 才于 15244.8ms 请求，随后呈现“已执行 Read current working directory”。未发送新的工具执行请求。

资源减少说明加载边界生效，但上述刷新耗时并未达标，且接口耗时与此前差异明显，不将跨轮次数据当作稳定性能提升证据。临时 main.tsx MutationObserver 和 resource buffer 设置已撤回，浏览器重载确认 mark=0、历史 8 篇正常。当前仍需继续解决端到端首屏、完整插件和 FC01–31 验收；没有更改后端、执行 build 或提交推送。

## 168. 已选新版聊天路由的启动预加载

源码确认 activation.start 已并行 runtime.read.refresh 与 refreshStatus，不增加第二个历史读取 owner。当前路由级预加载要等待应用主图就绪；尝试在 initializeConsoleHost 完成后，与 ConsoleApp 并行读取轻量版本偏好及路由工具，仅在已选择 next 且属于 /chat 路由时预加载 index 与 ActiveConversation。不提前挂载/解析/发历史请求，旧版和非聊天路由不预加载，异常仍由实际页面 lazy 边界处理。navigationMode 必须在 host 初始化之后导入，避免冻结错误 basename。

- [x] 最小启动预加载，保留原路由级切换预加载。
- [x] 真实刷新指标、已有路由/首屏回归及定点静态检查；保留已验证的加载重叠改动。
- [x] 清理临时性能探针，记录未达标项。

§168 验证进展：启动预加载位于 initializeConsoleHost 完成之后，并行导入轻量版本选择和 navigationMode，再检查 next 与剥离 basename 后的 /chat 路径。原路由层在手动切换到新版时的预加载保留。Skills(1) 两次刷新正文标记 1355.8 / 1309.8ms，资源各 617；index/ActiveConversation 分别于 300.6 / 228.8ms 起始，早于 resolve 的 936.2 / 803.9ms。history 分别为 1110.6–1208.6ms 与 1091.8–1177.1ms。这证明应用主图与新版模块加载重叠，仍未达 ≤1000ms，样本不足以承诺稳定 P95。

浏览器空闲切换原版并刷新后，原版历史与输入区正常，resource buffer 5000 下 next index/ActiveConversation 请求为空（资源总数 1504）。随后通过入口恢复新版，未发送消息或迁移数据。移除临时源码探针并刷新后确认 mark=0、历史 10 篇正常。已有路由与 firstHistory 两文件 16 项通过，main 定点 ESLint/格式与 diff check 通过；应用类型检查仍在运行。

§168 应用 TypeScript 检查最终通过。本节验证进程已全部结束；≤1000ms 首屏目标及整体功能验收保持未完成。未执行 build、未改后端、未提交推送。

## 169. 短视口展开工具后历史和输入被裁切

启动等待核对：activation.start 已并行历史与状态；语言/上传设置为非阻塞 effect，认证和 runtime 可用性属于必要门禁，本轮不绕过它们。

响应式浏览器证据：390×844 时无横向溢出，历史高度 392.15px，展开聊天工具后仍有 219.15px；768×1024 历史 563.15px、输入框底部 947px，无横向溢出。但 390×500 且工具展开时，历史高度为 0，输入框 top=503.85/bottom=551.85，文档 scrollHeight=500，外层 hidden 导致输入不可达；折叠工具后历史也仅剩 48.15px。此为实际短视口布局反例，不代表已模拟真实手机键盘。

方案：只在新版 page 的短视口媒体查询中提供纵向滚动，子区域不再收缩到不可用高度，历史保留最小 120px。常规高度维持现有固定区域布局；不隐藏功能、不改变输入或消息状态。

- [x] 最小 CSS 修正并验证短视口展开工具与输入可达。
- [x] 390×844、768×1024 和宽屏复核，无横向溢出，恢复浏览器视口。
- [x] 定点格式/diff 检查并记录仍未完成的真实软键盘验收。

§169 修复结果：仅修改新版 index.module.less，在 max-height:640px 时 page 可纵向滚动、直接子区不收缩，messages 的 basis/min-height=120px。390×500 展开工具时历史实际高度 120px，page clientHeight=452/scrollHeight=697；点击输入区可正常滚动到输入框 top=378.85/bottom=426.85，发送按钮 top=438.85/bottom=474.85，均在视口内，未输入或发送消息。无横向溢出。

常规视口复核：390×844（工具展开）历史 219.15px/输入底部771px；768×1024 历史563.15px/输入底部947px；1440×900 历史461.15px/输入底部814px，三者文档宽度均等于视口宽度。浏览器截图已检查，临时 viewport override 已 reset。定点 Prettier/diff check 通过；这是 CSS 低影响变更，使用真实布局证据，不新增 jsdom 镜像测试。真实移动设备软键盘、完整暗色/触摸/插件布局矩阵仍未完成，不能由这组静态视口结果替代。

## 170. FC20 消息时间呈现缺口

对照矩阵发现新 Timeline/MessageActions 未呈现消息发送时间或回复完成时间。main sessionApi 在用户卡片使用 metadata.timestamp，回复卡片 completed_at 优先使用明确轮次 finished_at，其次消息 finished_at、最后历史 timestamp；原版实际浏览器显示 HH:mm:ss。新版只有独立的 execution duration，不能代替消息时间。FC20 保持待验证，不能由复制/分叉测试通过推导为整体通过。

方案：补齐可信消息时间投影与呈现，发送时间和完成时间分别取正确来源；历史无时区时间沿现有后端语义处理，实时 response 的明确时间需沿 canonical scope 保存和投影。不能用 Date.now 或本地观察耗时反推出发送/完成时间；缺失/无效不展示虚构值。普通文本仍不显示执行耗时，折叠摘要计时行为保持不变。时间呈现应支持可访问的完整日期提示，避免只显示时分秒产生跨日歧义。

- [x] 核对历史轮次终态和实时 response 时间字段的完整来源与优先级。
- [x] 最小时间投影与 Timeline 展示，保留作用域和缺失处理。
- [x] 扩展既有 Timeline/liveProjection 行为测试，覆盖跨日、无效时间、加载/实时更新，不新增重复实现。
- [x] 浏览器核对真实历史，并回填 FC20 子项证据；完整 FC20 仍需各子项闭合。

§170 前置修正：liveProjection 在 response ID 改变时只清空 responseMessages，但仍将新 envelope 合并到旧 responseEnvelope，旧 completed_at/error 等字段可能泄漏给后续响应。方案：在明确新 response ID 的边界同时重置 envelope、responseStart 和 responseTiming，消息记录、已完成记录键及独立 usage 状态保持原契约。扩展已有多 response 终态回归，先复现旧时间/错误泄漏，再验证修复。

- [x] 多 response envelope 隔离反例及最小修复。

§170 前置修正结果：已有四终态参数化测试增加跨日 created_at/completed_at/error 的第一响应，再开始字段缺省的第二响应；修复前 4 失败/20 跳过，明确暴露旧 envelope 遗留。新 response ID 边界重置 responseEnvelope、responseStart、responseTiming，保留消息记录与独立 usage 归属。修复后 liveProjection/conversation 两文件 33 项通过，定点 ESLint/Prettier/diff check 通过。未改公开类型，本轮未重复运行全应用类型检查。时间 UI 本身仍未完成。

时间来源证据：transcript_paging.py::\_message_from_row 将 message_created_at 投影为 metadata.timestamp；非 user 终态消息将 message_finished_at 或 turn_finished_at 投影为 metadata.finished_at，每个分页片段保留 qwenpaw_turn_state（可能在 nested metadata），failed/cancelled 时附带轮次 finished_at。历史旧链 utils.py::\_normalize_msg_timestamp 会把 AgentScope 无时区的进程本地时间规范到用户时区，当前主链按实际返回字段解析，不能简单把无时区值当 UTC。runtime/envelope.py 在 response 创建/终态写 UTC ISO created_at/completed_at。应分别保存响应明确时间与本地观察耗时，不用后者推算前者。

§170 时间呈现结果：新增纯 messageTime 投影，用户使用 metadata.timestamp，回复优先明确轮次终态 finished_at、实时 response 完成时间、消息 finished_at，缺失时回退可解析的消息记录 timestamp；无效日历日期或缺字段不展示、不使用当前时间。LiveSnapshot 独立保存 completedAtByRecord，经 runtime/ActiveConversation 传至 Timeline；只在明确终态写入对应 response 消息键，materialized replay 到 replay_end 才发布。完成时间与 duration 状态独立。

Timeline 使用 time/dateTime 语义元素，按当前语言显示时分秒，title 与 aria-label 提供完整本地日期；没有为普通文本添加耗时。既有多 response 参数化测试覆盖首响应/次响应不串用、EOF 不产生完成时间、回放延迟发布；Timeline 测试覆盖跨日偏移、无效日期、缺失字段、实时完成时间更新和 canonical 数据未被修改。四文件 46 项通过，追加日期可访问名称后 Timeline 12 项复检通过（不累计）。首次 TypeScript 因目标库不支持 Array.at 失败，改成普通下标；复检仍在运行。

浏览器 Skills(1) 实际呈现 01:24:29、01:24:42、01:24:43 等历史时间；time 属性为后端对应 ISO，完整日期提示为 2026/12/11。未发送消息或修改后端。实时 UI 的完整端到端时钟验收尚未单独发送新任务；本节实时证据来自实际投影行为测试，不冒充浏览器实测。FC20 仍保持待验证，复制/分叉/引用及插件动作需要按各自完整验收范围闭合。

§170 最终检查：替换 Array.at 后应用 TypeScript 通过，时间展示定点用例 1 通过/11 跳过，相关 ESLint 和 diff check 通过。本轮验证进程均已结束。首屏 ≤1000ms、完整 FC01–31 和整体架构交付验收仍未完成。

## 171. FC25 欢迎与加载状态验收

- [x] 浏览器新建草稿显示欢迎语/两条建议，返回 Skills(1) 历史后欢迎内容消失；未发送或创建后端会话。
- [x] 扩展已有 ChatNext 集成测试，覆盖历史 pending→error→重试空页，错误不误呈现欢迎发送入口。
- [x] 汇总既有欢迎原始 query、插件替换/卸载/失败恢复、页头与发送守卫回归证据，回填矩阵。

范围：本项验证实际已支持的欢迎与页头公开注册契约，不以此宣称任意外部插件全部兼容；后者属于 FC22。

§171 结果：新增既有 ChatNext 集成场景通过真实 runtime 的 history 请求经历 pending→error→刷新空页，前两态欢迎 renderer 不被调用，空页后出现且没有自动发送。初次测试因测试文件作用域使用英文而断言中文失败，已改为明确覆盖中英文文案；不是产品逻辑失败。欢迎/标题/启动状态定点三文件 9 项通过、50 项按范围跳过。既有标量标题测试补充完整 leftHeader 替换与 dispose 恢复，定点 1 项通过/15 跳过。ESLint/Prettier/diff check 通过，未改产品源码，不重复运行全应用类型检查。

FC25 证据组合：ChatWelcome 原始 query 提交测试；ConversationChrome 欢迎字段/renderer、参数和附件、卸载恢复、本地化/渲染异常恢复、标题 winner 与完整页头替换回归；ChatNext 欢迎附件真实 owned 提交和 freeze 拒绝、发送后欢迎消失；firstHistory 已有延迟模块/状态下历史优先且欢迎模块不加载；新增历史错误重试场景；浏览器真实新草稿欢迎语/建议与返回历史时正确切换。本项在该公开契约范围验收通过，任意外部插件端到端兼容仍属于 FC22，首屏性能仍属于 FC31。

## 172. 快捷指令来源与补全兼容验收

- [x] 对照 main 来源合并：原生后端插件建议追加，不擅自统一去重；非原生后端只使用声明 commands。
- [x] 真实 Lexical 输入 /com → Tab → /compact 空格 → 中文参数，未发送，最后通过全选删除清空测试输入。
- [x] 扩展既有合并测试，保留与内置同名的插件建议及独立候选身份；运行命令来源、补全与 loop 相关定点回归。
- [x] 按覆盖范围回填 FC01/03/04 子项证据，不将建议等同于命令执行。

§172 验证结果：命令来源、Composer 建议与 loop 定点三文件 12 项通过、21 项跳过；定点 ESLint 与 git diff --check 通过。同名插件建议保留追加顺序且候选 ID 独立；真实 Tab 补全和继续输入参数已验证。FC01/03/04 保持待验证，实际外部后端、技能动态配置及插件全流程尚未完成，不由局部回归推定整体通过。

## 173. 历史正文优先级确认

用户再次明确：进入已有对话，优先让历史消息可读。沿用 FC31：可读历史正文作为首要完成时间，骨架、页头和输入区出现均不能替代；编辑器、卡片增强、设置和恢复状态独立加载，不等待它们完成才绘制历史。没有可靠缓存时不得呈现其他会话内容或虚构历史。

- [x] 确认历史首屏仍为最高优先验收项，记录当前刷新未达标，不用局部 HTTP 时长替代端到端计时。
- [x] 复核既有历史优先行为回归，确认延迟辅助模块不遮挡正文。
- [ ] 继续完成 FC31 浏览器场景矩阵与 ≤1000ms 性能门槛；当前最新刷新 1355.8/1309.8ms，尚未通过。

§173 回归结果：ChatNext.firstHistory.test.tsx 定点运行退出码 0。既有场景验证编辑器模块与执行状态请求均 pending 时历史正文可读；代码/公式增强加载失败后原始内容仍可读，未提前加载下载、复制、旧工具卡、工作区或欢迎模块，未自动发送。此为行为验证，不替代浏览器 ≤1000ms 性能验收。本节没有修改产品代码。

## 174. 刷新关键路径采样

方案：临时扩大浏览器资源缓冲并观察实际历史 article 正文首次绘制；采集应用、身份解析和历史请求时序，根据证据决定最小优化，不提前读取未经确认身份的历史，不跨版本交接。采样完成移除临时代码。

- [x] 临时诊断真实刷新请求与历史正文绘制时序。
- [x] 据证据选择最小优化或登记下一步，移除探针。
- [x] 有产品变更时运行对应回归；没有变更不伪报性能改善。

§174 结果：同一 Skills(1) 页面两次刷新，正文首帧 6183ms / 1302.7ms，资源 618 / 616。第一例 App 模块开始已达 2106ms，auth/status 2279.8–2836.9ms，resolve 4262.8–4556.1ms，history 4577–6113.6ms；第二例 auth/status 186.3–242ms，resolve 718.7–834.1ms，history 886.6–1073.4ms，正文 1302.7ms。样本有显著启动与接口抖动，不解释成稳定回归或改善，也不纳入合格 P95。下一步需 CPU/渲染证据区分历史返回到正文首帧约 229ms 的具体占用；不凭 API 完成时间推断为纯 React 耗时。较慢例输入设置请求确实与历史请求并行，但较快例设置请求在正文之后，因此目前不能声称延迟设置即可消除该段等待。

本节未保留产品修改，临时 main.tsx 资源缓冲和 MutationObserver 已移除；未运行 build，未修改后端，FC31 仍未通过。

§174 CPU 补充：移除探针后通过浏览器 Profiler 采集刷新前 5 秒调用栈，自耗时样本 idle 3562.8ms、program 683.0ms、GC 81.4ms；可定位函数包括 useIsMobile.getViewportSnapshot 15.4ms、readingPosition.restore 两处栈 7.5/6.4ms。此窗口包括加载后等待，不能用占比直接归因首帧 229ms，也没有证据支持单独改这两个函数可以达标。下一轮应将 CPU 时间与正文返回/绘制标记同时对齐，避免盲目改公共视口订阅或阅读位置恢复。Profiler 已关闭，浏览器验证诊断标记 0、真实历史 article 10；git diff --check 通过。

## 175. 对齐历史首帧与 CPU 采样

- [x] 同时记录历史请求、正文首帧与 CPU 时间轴，定位实际等待。
- [x] 只根据已定位原因决定修改：当前证据未指向单一可修复热点，不作推测性优化。
- [x] 移除诊断探针，记录浏览器结果与未通过门槛。

§175 采样结果：第一次 history 6180ms 返回、6238.9ms DOM 正文出现、6263.1ms 下一帧；第二次 history 1463.2ms 返回、1659.3ms DOM 出现、1664.2ms 下一帧。通过 Performance.NavigationStart 与 Profiler 单调时间轴对齐，第二例约 201ms 窗口中含来源不明脚本自耗时 44.9ms、SidebarSessionList 栈 7.4ms、lazyInitializer 6.7ms、多个样式缓存与消息动作渲染片段，没有单一产品函数足以解释全部等待。该结果反驳“固定 230ms 的单点等待”，不能将未知脚本归因到产品代码。未保留推测性产品优化，暂时继续维持 FC31 不通过；临时探针已从源码移除。

其他源码核对发现待处理 FC22 契约缺口：hostSdk/hooks.ts 的 useHostCurrentSession 仍只订阅旧 SDK context，而新版不挂载该 provider；getCurrentSessionId 仍依赖旧 sessionApi identity cache。下一步需依据公开契约明确 canonical chat 与 runtime session 的返回语义，并以真实新页挂载/切换/草稿回归验证后修复，不能仅用旧 hook 的 mock 测试宣称兼容。

## 176. 新版插件当前会话契约

源码确认旧公开 hook 的 id 来自 SDK 当前 session 的 chat.id（chatSpecToSession），同步 getter 则返回 sessionApi 中的 runtime sessionId。保留这两个既有返回语义，明确区分，不能把 chat.id 与 runtime session_id 混用。由新版路由宿主发布只读当前会话身份；未解析/草稿返回 null，旧版卸载新版绑定后沿旧路径。绑定有独立令牌，过期清理不能移除较新绑定；路由改变时不暴露上一会话。该投影不保存消息、执行或草稿，不构成跨版本交接。

- [x] 扩展已有 host hook 测试，复现新版 canonical/runtime ID 与旧 cache 分离、草稿和退出/迟到清理。
- [x] 新版路由绑定只读身份，公开 hook/getter 使用正确字段。
- [x] 对应 hooks/route 回归、类型和静态检查；FC22 其他插件场景仍待验收。

§176 行为证据：扩展 hooks.host 原测试，修复前 1 失败/15 通过（新版期望 canonical，实际 stale-sdk），修复后三文件 hooks.host/hooks/ConversationRoute 共 34 通过；扩展实际 route 宿主的未解析→已解析→卸载身份绑定，定点 1 通过/14 跳过。已有 hooks.host 对旧 SDK 的 mock 目标同步到实际 deep hook 模块，避免针对失效 root mock 的伪验证。首次测试命令误指向不存在的 vitest.config.ts，未运行用例；改为 console 目录既有配置后获得上述真实失败/通过证据。

新版路由以只读、可订阅的身份投影供公开 hook/getter 使用，不依赖旧 sessionApi cache；切换 route 不匹配时返回 null，旧绑定的迟到清理不能清除较新绑定，卸载恢复旧路径。浏览器 Skills(1) 实际 getter 返回 runtime session fork-LOCAL-ID-010，与 canonical route LOCAL-ID-008 分离；正文 10 个 article，诊断标记 0。此为 getter 实测，hook 组件行为来自上述回归，任意外部插件全流程仍未通过。定点 ESLint/Prettier/diff check 通过，应用 TypeScript 尚在运行。

§176 类型检查首次退出 2：§171 先前新增 ChatNext 欢迎测试使用了 Testing Library getByRole 不支持的 exact 选项（1994 行）；已有正则首尾锚点保持精确匹配，删除多余选项。属于本任务早先引入的测试类型问题，修正后重新运行应用类型检查与该欢迎场景，不能将首次失败记为通过。

§176 最终检查：应用 TypeScript 复检退出 0。欢迎用例与类型检查并行时触发 15 秒测试超时，没有断言失败；等待类型检查完成后单独运行该场景，1 通过/41 跳过（用例 7.77 秒），没有提高超时或跳过断言。最终 ESLint/Prettier/diff check 通过。本轮验证进程已结束。新版历史优先性能门槛、完整插件端到端、其余 FC01–31 及全量交付仍未完成。

## 177. 消息操作栏输入方式验收

方案：沿用用户要求的桌面 hover/focus 显示、触屏常显与布局稳定。现有 CSS 仅 hover:none，混合设备主鼠标支持 hover 且有触摸指针时不匹配；将常显条件补充 any-pointer:coarse，使用同一操作栏，不新增设备探测状态。

- [x] 浏览器桌面默认隐藏、Tab 聚焦可达、悬停显示且高度稳定。
- [x] 浏览器触屏模拟 hover:none/any-pointer:coarse 时所有操作栏常显。
- [x] 补充混合输入媒体规则，检查触屏样式与布局，恢复模拟环境。
- [x] 整理 FC20/27 剩余范围，不以显示子项替代插件动作及复制/分叉全流程。

§177 进一步对照主方案发现：触屏建议为常驻“更多”入口而非全部按钮，当前实现仍缺该收纳交互，因此本项不能闭合。另一个明确缺口是异步操作反馈时指针移出会隐藏入口，插件错误也位于隐藏操作栏内。先补齐 pending/确认/错误时常显规则（内置由状态标识、插件由 aria-busy 与 alert），使用原动作实现，不增加重复按钮；触屏“更多”收纳及关闭返回焦点另列待完成。

- [x] pending/确认/错误反馈时保持入口可见，扩展既有动作回归。
- [x] 触屏常驻“更多”与关闭返回焦点，按原方案完善；已替代直接常显全部按钮的中间实现。

§177 最终实现：桌面 hover/focus 显示同一 actionButtons；触屏或 any-pointer:coarse 常驻“更多”，同一组按钮通过 CSS 展开为定位浮层，不重复注册/挂载插件动作。更多提供 aria-expanded/aria-controls；Esc 收起并聚焦触发点，pointerdown 外部收起；内置 pending/确认/错误状态及插件 aria-busy/alert 保持入口可见。操作按钮使用现有主题 token，触屏点击区至少 44×44px；新入口名称补充中英文文案。

浏览器证据：桌面默认 opacity 0 / pointer none，Tab 到复制后 1/auto；鼠标指向卡片同样显示，十张卡片高度均为 74.421875px，显隐不变。触屏模拟 hover:none、any-pointer:coarse，更多入口可用；展开/收起卡片高度均为 86.421875px，Esc 后焦点返回更多。390×844 实际截图检查菜单可见，卡片宽/scrollWidth 310、页面 scrollWidth 390，没有横向溢出；更多 54×44、复制 44×44。没有发送请求、复制或创建分叉。触屏与媒体模拟均已恢复，视口 reset。模拟器不支持将 hover 强制成 true 同时保留 coarse，因此未宣称真实混合设备实测，只确认浏览器加载了组合规则。

回归：初步 Timeline 12 通过，插件动作定点 2 通过/14 跳过；最终菜单改动后两文件定点首次 4 通过/1 失败/23 跳过，失败因 jsdom 桌面样式正确隐藏了更多，测试用可访问角色寻找触屏入口不成立。改为在该单测直接检验已挂载 disclosure 的展开/关闭状态，真实触屏可访问性由浏览器证据负责；该场景复检 1 通过/11 跳过。保留复制完整内容/部分历史补读、忙碌禁用、异步失败、插件 mutation 隔离/重复点击与单实例/只读查看器限制回归。应用 TypeScript、ESLint、Prettier、diff check 最终通过；初次 lint 调用目录错误未运行检查，已用 console 工作目录修正。所有验证进程结束。

FC20/FC27 仍保持待验证：本节闭合显示与当前菜单子项，不把真实全插件、实时消息时间和完整轮次/后端能力场景自动视为通过；FC31 性能门槛同样未完成。

## 178. 启动期会话身份预解析

方案：仅已保存新版、已有对话路由、标准后端且已明确 auth.disabled 时，在主界面模块加载期间提前执行原 resolveChat。鉴权启用/未确认、hub、原版及新建页均不预解析；不读取历史、不创建 runtime。路由 hook 单次接管相同 reference/currentAgentId 的请求与 abort 所有权；不匹配即取消并按原路径重新解析。路由已经接管启动后不再接受迟到 bootstrap 预解析，防止双请求。返回语义仍以后端 canonical ownership 为准，不能把 URL alias 当 chat.id。

- [x] 候选阶段扩展已有路由归属/迟到结果测试，覆盖鉴权边界、预解析接管和取消；候选撤回后恢复原测试。
- [x] 完成候选接入和对照，因未证明净收益而撤回；不保留额外生命周期与消息交接。
- [x] 候选回归/类型与浏览器对照完成；恢复原实现后的定点回归另行记录，不以预解析启动替代首屏验收。

§178 候选验证：候选两文件路由 23 通过，补充 popstate 接管所有权后 hook 8 通过，应用 TypeScript/ESLint/Prettier 通过。候选每次仅一个 resolve 请求且确实早于 UI 可挂载时完成；初始三例首屏 1974.4/874.1/883.1ms。关闭预解析对照也出现 1163.7/772.3ms，因此不能据先前单例声称有确定收益。

连续热刷新各 5 样本（同一 Skills(1)，修改后额外一次预热；开发环境，非冷缓存、非全场景）：

| 组别               | 历史正文首帧 ms                        | P50    | nearest-rank P95/max |
| ------------------ | -------------------------------------- | ------ | -------------------- |
| 原路径，关闭预解析 | 1160.9, 819.1, 787.4, 973.1, 1522.7    | 973.1  | 1522.7               |
| 候选，开启预解析   | 1134.2, 1464.3, 1573.3, 1640.2, 2031.0 | 1573.3 | 2031.0               |

候选组 messages HTTP 持续约 224.8/641.2/664.5/990.8/927.6ms；原路径约 219.3/112.2/56.5/82.3/442.0ms。组间 API 时间明显不稳定，不能将较差结果确定归因预解析，也不能证明正向收益。基于最小实现原则撤回本节全部候选代码及扩展测试，不保留无收益证据的状态和取消层。源码无 startupResolution/预解析入口或临时 FC31 探针残留；浏览器重新加载后 marks=0、历史 article=10。

限制登记：现有 /messages 在样本中单请求接近 1000ms，前端未请求完成前无法展示此前没有的真实正文；同时开发启动也存在明显波动。此为端到端证据，不足以断言后端缺陷或要求改接口，当前不改后端。后续性能验收需要区分生产资源表现、接口时间与前端渲染时间；生产 build 仍未获用户许可，不能擅自执行。完整 FC31 继续未通过。

§178 恢复检查：原路由两文件 23 项回归通过，Prettier/diff check 通过，所有相关进程已结束。本节最终不保留产品代码修改。

## 179. 只读快照复制反馈归属

源码检查：ReadOnlyExecutionContent 的 copyStatus 未关联 records，刷新/分页改变快照后仍显示“已复制当前快照”；异步复制也无重复点击门禁。方案：一次复制只处理点击时的记录，反馈绑定该记录快照；记录元素或顺序变化则不展示旧反馈，纯语言/布局重渲染且记录相同保持反馈。复制未结束时禁止重复触发，卸载后忽略反馈。保持只读 source/命令隔离，不添加发送、停止或分叉。

- [x] 扩展现有只读复制/预览用例复现异步旧快照与重复点击。
- [x] 最小组件修复，保留原复制/预览接口与翻译行为。
- [x] 运行只读组件及相关权限回归、静态检查，登记剩余真实数据限制。

§179 回归证据：扩展原 ExecutionViewer 的复制/预览用例，修复前 1 失败/35 跳过，失败明确为异步复制时按钮未禁用。修复后只读源/权限/作用域/复制/预览/语言定点 14 通过、22 跳过；包含历史/收件箱迟到结果、错误保留快照、只读无发送/停止/批准/分叉、代码复制下载、语言切换不重启 reader 等既有场景。CopyResult 持有点击时的记录数组，按记录对象与顺序核对当前快照，避免每次渲染提前序列化全文；记录刷新后隐藏旧反馈，纯重渲染保留反馈。单次复制忙碌禁用，卸载后不更新界面。没有新增命令端口或后台写请求。

代码核对：ReadOnlyConversationViewer 只接收 ReadOnlyHistorySource，InboxExecutionViewer 只接收 ReadOnlyInboxTraceSource；target 按 agent/chat/turn 或 agent/run key 隔离并释放读取请求，内容层没有传入主聊天 renderTool/renderContent 或插件 actions。文件预览沿已有只读入口；真实子智能体/收件箱数据不足的端到端限制仍保留，不使用合成用例冒充真实执行验收。ESLint/Prettier/diff check 已通过，应用类型检查在运行。

§179 最终检查：应用 TypeScript 通过，所有检查进程已结束；本节未新建服务、未运行 build、未改后端。此修复不改变首屏性能未通过和其余完整交付验收状态。

## 180. 输入候选提供器同步异常隔离

方案：ComposerTrigger.search 的返回类型为 Promise，但有效实现仍可能在返回前同步抛错。当前 effect 直接调用 search 后接 catch，仅保护异步拒绝，同步错误会穿出 effect。用局部 async try/catch 统一保护调用与 await，保持请求即时启动、AbortSignal 取消和迟到结果抑制；失败时仍保留候选模式的 Enter 门禁，用户明确 Escape 退出后才能发送原文，不自动发送。

- [x] 扩展现有 empty/error 参数化回归，增加同步抛错并验证不误发。
- [x] 最小调用保护，保持其他候选/引用行为。
- [x] 定点触发器、文件引用回归及静态检查。

§180 结果：既有参数化场景增加 sync-error，修复前 1 失败/25 跳过并有 1 个未捕获异常，栈指向 effect 内 provider.search。修复后 Composer/fileTrigger 两文件定点 15 通过/15 跳过，覆盖旧查询失效、空/异步失败/同步失败不误发、明确 Escape 后可发送、候选选择、胶囊编辑/删除/撤销、带空格文件与作用域取消。ESLint/Prettier/diff check 通过；未改变公开类型或其他模块，本轮未重复全应用类型检查。验证进程均结束。

FC28 对照新增未完成项：主方案 11.5 要求插件自定义触发符复用 plugin registry 注册/卸载，而当前 ComposerTrigger 仅由组件 props 注入，plugins registry/types、chatExtensions、hostSdk/composer 与公开声明未提供该触发器注册入口。因此不能仅凭内置 @/ 与 props 测试关闭 FC28。下一步必须补齐同一 registry 的公开注册生命周期、作用域只读输入及稳定优先级，不另建平行插件系统。

## 181. 插件输入触发器注册契约

方案：在既有 chatExtensions 增加 sender.triggers 列表及公开 chat.sender.addTrigger，复用 Disposable、disposeAll、订阅和 audit。公开前端 SDK 声明提供候选/触发器与只读 scope（agentId、canonical chatId、runtime sessionId）；组件统一读取注册列表，不另建 registry。priority 数值越小越优先，默认插件 100/宿主 0，同优先级保留宿主与注册顺序；插件可显式提高优先级。enabled(scope) 为能力条件；查询按已冻结的 scope 调用，scope/提供器改变或卸载触发原 AbortSignal 清理。候选仍使用既有文本插入与引用解析，不支持自动发送或虚构 agent 路由。原版没有该新增能力，不重构原版输入区。

- [x] 新增公开 SDK 类型、同一 registry 生命周期与宿主 API。
- [x] 新版 Composer 合并注册触发器与既有提供器，保持稳定优先级与只读 scope。
- [x] 扩展已有 install/Composer 测试验证注册卸载、冲突、能力条件、迟到结果与不误发。
- [x] 类型、静态检查与相关回归；补充公开使用说明和限制。

§181 验证记录：首次回归暴露 sender.triggers 未进入列表快照，修正为仅重建实际变化的列表；无关插件注册/卸载不改变触发器列表引用。useCommandTrigger 同样仅依赖快捷建议列表，避免无关扩展使查询重启。候选标签/说明复用既有插件渲染边界，渲染异常时标签退回候选 ID。

修正后 install、registry、Composer、fileTrigger 四文件 79 项通过；快捷指令和历史首屏两文件 5 项通过，共 84 项。ESLint 与 git diff --check 通过。历史首屏用例继续验证输入区、执行状态未就绪时正文可读，辅助模块不阻塞正文、不允许未准备好的插件发送。类型检查原进程句柄已失效，不能仅凭空日志认定成功，补跑确认中。

真实浏览器通过 window.QwenPaw.chat.sender.addTrigger 注册临时 # 候选：候选出现、点击只插入草稿、再次触发后 dispose 立即移除候选；最终清空测试草稿并注销注册，不发送后台请求。公开 SDK README 已补充用法、优先级、只读作用域、取消和仅新版支持的边界。此项不代表现有全部外部插件兼容验收完成。

历史优先与性能门禁保持不变：已有对话先展示真实历史正文，输入区、执行恢复、工具富渲染随后就绪；不把骨架出现算作正文可读。当前刷新 P95 样本仍超过 1000ms，FC31 未通过，不因本节功能验证而关闭。

§181 最终检查：补跑应用 TypeScript 退出码 0，确认通过；本节所有检查进程已结束。未运行 build、未修改后端、未提交或推送。

## 182. 输入候选与纯选区变化

方案与待判假设：主方案 11.5 要求候选绑定当前编辑范围。当前 Editor 只在文本改变时通知 Composer，choose 只检查 selectionStart；需验证纯选区变化是否使旧候选残留。先扩展已有 Composer 回归使用真实 contenteditable selection，确认后才修复。预计以轻量选区回调同步位置，非折叠选区关闭候选并取消请求，候选选择再次核对完整范围；不修改草稿、不触发发送、不改变跨版本协议。

- [x] 使用真实 Lexical 编辑区选区变化复现并排除自动关闭。
- [x] 若复现成立，最小化同步选区及选择守卫，保留候选点击和目录继续补全。
- [x] 定点 Composer/文件触发器/历史首屏回归、静态检查及浏览器验证。

§182 证据：真实浏览器在 /comp 候选展示时执行 Ctrl/Meta+A，镜像选区 0–5，候选仍显示；这排除了 Lexical 自动关闭的替代解释。最初 jsdom 原生 Range 模拟没有同步到 Lexical（期望 selectionStart=1、实际=2），属于测试模拟失败，不作为产品根因证据。改用已有编辑器选区事件接口后，修复前定点 1 失败/27 跳过，失败为旧候选仍存在。

实现：Editor 将 Lexical RangeSelection 经明确的 onSelectionChange(start, end) 内部回调通知输入区；Composer 同步光标和是否存在选区，非折叠选区取消候选查询，choose 同时核对 selectionStart/End；键盘候选处理也要求折叠选区。选区更新不改草稿、不调用提交。回归复用既有过期候选用例，验证关闭、AbortSignal、折叠后恢复和只插入。三文件 33 项通过，新增取消断言定点检查进行中；ESLint/diff check 通过，TypeScript 进行中。

浏览器复验同一路径：全选立即移除候选，清空后重新输入 /comp 能重新出现 /compact，点击插入 /compact 加空格；没有发送。已清空验收草稿。本项只关闭选区同步缺口，不代表 FC28 以及整个架构改造全部完成；原生 IME、胶囊内部与复杂选区的完整交互仍需按矩阵核验。

§182 检查补充：首次类型检查指出伪造 onSelect 合成事件缺少真实事件属性，因此改为明确的数字位置回调，不以 unknown 强制转换绕过。最终三文件仍 33 项通过；取消信号的新增断言定点 1 通过/27 跳过。ESLint、Prettier、diff check 通过；浏览器再次验证全选关闭菜单并清空草稿。最终类型检查尚在运行。

§182 最终检查：应用 TypeScript 退出码 0，通过；全部本节检查进程已结束。完整工作树评审及 FC31 性能门禁仍未完成，未发布、未提交推送、未运行 build。

## 183. FC26 折叠摘要与耗时验收收敛

方案：以主方案 11.3 和 FC26 行为逐项核验已有实现，不为关闭清单增加产品范围。核对 transport/runtime 时间来源、组件摘要与展开状态、历史时间缺失 B06，并运行相关既有回归。浏览器复验真实工具历史折叠、展开和正文展示；既有 §146 实际执行计时记录作为实时证据，明确不扩大为新的真实并行/失败执行。只有证据覆盖 FC26 明确行为后才更新该项，FC19/FC17/FC31 等更大范围仍独立待验收。

- [x] 核对全轮/工具独立来源、终态冻结、断线/回放、缺失时间与文本不计时。
- [x] 运行显示/状态/时间投影相关既有回归并核对覆盖范围。
- [x] 浏览器核验真实历史折叠与内容可读，更新矩阵的准确状态和限制。

§183 验证调整：当前“never sums tool durations”用例没有实际工具事件，证据不足；在同一既有参数化用例加入两个并行工具，各观察 3000ms，总和 6000ms，服务端本轮 5000ms，验证最终仍取本轮 5000ms。不增加新实现或独立重复测试。

§183 验收结果：执行显示与 liveProjection 两个实际存在的测试文件 60 项通过。最初命令还包含不存在的 processGroups.test.ts 路径，Vitest 实际仅执行上述两文件；不将该路径计为已验证。过程分组/状态保留行为由 ExecutionViewer.test.tsx 既有用例覆盖。补强并行事件后的终态参数化用例 4 项通过/20 跳过（completed/failed/canceled/cancelled），两个工具分别 3000ms，整轮保留服务端 5000ms，未误取总和 6000ms。ESLint、Prettier 和 diff check 通过。本节仅加强已有测试及文档，没有产品代码修改，因此没有重复应用类型检查；最近应用类型检查为 §182 通过。

| FC26 明确行为                  | 当前证据                                                                                                     |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| 折叠摘要显示状态和有依据的耗时 | ExecutionViewer 本轮/工具 summary 断言；§146 真实工具本轮 20.0s、工具已观察 0.1s                             |
| 文本不展示耗时                 | timingByMessage/Turn 包含纯文本时间时仍无标签的回归；实际历史最终正文无耗时                                  |
| 缺失/无效时间不编造            | invalid/unzoned/倒置时间拒绝；terminal-only、断线和回放不重建观察值；B06 历史缺失真实样本                    |
| 本轮与工具独立、终态固定       | 两个并行工具总和不替代本轮；重复终态不增时；终态/卸载释放计时器                                              |
| 流更新不重置手动选择           | earlier-page insertion and streaming updates 既有组件回归；真实页面外层折叠再展开仍保留工具展开状态          |
| 正文可读及输入输出展开         | 本次 Skills (2) 浏览器实际历史复验：外层默认折叠、最终目录正文可读；展开工具显示 pwd 输入/输出，最终恢复折叠 |

裁决：FC26 按本期前端契约验收通过，保留 B06 已登记的协议限制；不等于后端提供了历史工具精确起止时间，也不等于真实并行/失败执行或完整恢复验收通过。没有新增后台执行、没有修改后端、没有 build/提交/推送。FC17、FC19、FC31 和整体交付继续独立待验收。

## 184. FC30 引用提交协议验收

方案：核验 ReferenceNode.getTextContent/raw → Editor → Composer → activation.submitInput → transport.send 的现有文本协议；不新增后端引用数据格式。扩展已有 capsule/open、工作区引用与 transport 身份用例，精确断言特殊路径/范围、不可解析引用仍保留文本、canonical 身份与请求正文一致。无产品代码变更预期，不为引用存在性发额外阻塞请求。

- [x] 扩展既有编辑器、主页面和 HTTP 发送边界断言。
- [x] 定点运行已有路径解析与新增断言，核验失败/未知引用不静默消失。
- [x] 更新 FC30 证据与范围；FC29 编辑交互及全部输入验收独立处理。

§184 结果：Composer 与主页面定点 2 项通过/68 跳过，路径解析与 transport 两文件 17 项通过，共 19 项实际通过。ESLint、Prettier、git diff --check 通过；仅扩展既有测试，不改产品实现，不重复应用类型检查（最近 §182 通过）。

证据链：ReferenceNode.getTextContent 返回 segment.raw；编辑器从 Lexical 正文读取，Composer 仅对空白判空而不 trim 实际提交值；activation 把原文装入 type=text 内容块，transport JSON.stringify 原 payload 并冻结 runtime 路由身份。新增断言验证 Windows 带空格路径和 7–9 范围正确预览、未完成引号引用仍保留原文到 onSubmit 与 HTTP body；工作区 sample.ts 插入胶囊后经过真实 ChatNext/activation/runtime 到 transport 的 text 与输入完全一致，session 仍为 canonical 所属身份。

已有解析用例覆盖 POSIX/Windows/UNC、空格/中文/引号、冒号路径、范围及代码片段原文往返；非法/未完成引用保留普通文本，不将其无声移除。不承诺这些路径在当前操作系统或目标 Agent 一定存在；引用详情现有“尚未检查可访问性”提示保留，不把未检查路径说成有效文件。用户主动配置的 payload transform 仍可按既有插件契约转换提交，这不属于引用序列化静默丢失。

裁决：FC30 的前端协议映射与原文保留验收通过。§148/149 的真实浏览器胶囊编辑/预览证据仅支持实际已验证的交互，不冒充本次向后端发送特殊路径；本次 HTTP 边界是 mock fetch 行为证据，未新增真实发送或修改文件。FC29 的完整编辑交互、FC22 插件全量兼容与 FC31 性能继续独立待验收。

## 185. FC29 胶囊编辑与复制粘贴验收

方案：核对主方案 11.6 的编辑、焦点、复制粘贴、失效反馈、跨 scope 及发送后只读要求；先使用浏览器未发送草稿验证纯文本复制/粘贴和键盘删除。结合已有 §148/149 的查看/范围编辑/撤销重做证据与当前测试，缺少的能力单独登记，不以 FC30 序列化通过替代 FC29。

- [x] 浏览器复制引用胶囊到纯文本、重新粘贴及删除，清理未发送草稿。
- [x] 核对 scope 切换、输入与持久消息的权限隔离及失效状态。
- [x] 记录明确已验证行为与剩余实现缺口；需要修改时先维护方案再实施。

§185 发现与修复方案：真实浏览器对未存在的示例路径预览失败，关闭抽屉后详情仍称“尚未检查可访问性”，与主方案 11.6 的错误状态要求不符。将预览读取结果通过可选回调返回该胶囊，仅记录“上次预览成功/失败”；不能把网络失败断言为文件不存在，也不能保证发送时仍可访问。不增加预提交检查或阻塞历史，不改持久数据。反馈绑定当前 raw 与预览请求序号，引用编辑、重试、卸载/切换后的旧反馈无效；通用只读文件预览不传回调时不获得编辑能力。扩展已有失败/重试、过期读取及引用编辑用例验证。

- [x] 接通预览结果、胶囊局部状态和中英文提示。
- [x] 验证失败后保留引用、重试成功、引用替换/卸载后拒绝旧反馈。
- [x] 定点回归、类型检查和真实浏览器复验；FC29 其余缺口继续独立核验。

§185 进行中证据：浏览器复制“检查 @ "/workspace/project notes/example.ts" 后继续”得到完全相同纯文本，清空后粘贴恢复一个胶囊与两侧正文；删除只移除胶囊、撤销/重做有效，未发送且草稿已清空。首次真实失败预览后原实现仍称未检查，修复后详情显示上次失败、关闭详情后胶囊保留可访问错误说明及主题警告样式；引用原文未改变。

实现使用可选 onReadResult 回调，纯类型导入不增加首屏运行时依赖。组件只记录本次预览读取结果，不保证资源永久可访问，不把网络失败解释为资源不存在。引用原文/请求序号防旧结果覆盖，编辑或卸载使旧回调失效；通用预览仍只有读取能力。中英文提示已加入现有 locale。

首轮定点 6 通过/2 失败/64 跳过，失败是新增测试只匹配中文而当前测试环境为英文；修正双语断言后 7 通过/1 超时/64 跳过，主页面测试在并行模块转换中达到 15 秒。类型检查正在运行，随后单独复验主页面，不增加测试超时。其他回归覆盖失败→重试成功、旧文件返回被取消、旧引用/旧请求回调被忽略。ESLint/diff check 已通过。

§185 后续证据：应用 TypeScript 通过。主页面用例单独运行仍有超时，未证实原因；同一 15 秒门槛的诊断重跑最终 1 通过/41 跳过，测试本体 11.91 秒，含跨 Agent/chat 切换后关闭旧预览与详情。不得据此宣称超时根因已确定或完全稳定；临时诊断已移除。完整 Composer/预览/历史首屏回归首轮 30 通过/1 失败，失败为既有目录补全测试仍按二参数断言预览调用，现更新为包含新可选结果回调的契约，最终回归运行中。

剩余边界：当前结果反馈来自 fetch 读取的文件预览；浏览器原生 image/pdf 预览未回传读取确认，保持未检查而不虚报成功。外部 onOpenReference 若不提供结果回调也保持未检查。FC29 仍需继续核对键盘胶囊边界、类型标识、发送后只读引用呈现以及未知结构化粘贴降级提示，不能用本节复制粘贴和反馈修复提前关闭整项。所有示例引用草稿均清空，未提交消息、未修改源文件。

§185 最终检查：Composer/文件预览/历史首屏三文件 31 项通过；主页面预览与跨 scope 定点 1 项通过（存在前述间歇超时记录）。应用 TypeScript、ESLint、Prettier、diff check 通过。所有本节检查进程已结束，未留下诊断代码。FC29 和整体任务仍未全部完成。

## 186. 已发送消息的只读引用入口

源码核验：用户正文由 Markdown 渲染，既有 @ 文件/行范围文本没有引用查看入口，未满足主方案 11.6 的发送后可查看要求。方案：在用户消息正文下补充只读引用列表，保留原始正文的 Markdown、复制和顺序。复用 splitFileReferences 与 resolveWorkspaceMention，绝对路径直接定位，相对路径仅点击后按记录 canonical scope 查询当前会话目录；不把当前全局 Agent 当作记录来源。预览仍走已有 onOpenFile，无发送/编辑/删除能力；切换/卸载取消迟到解析。目录历史版本后端未提供，不能声称相对路径定位的是发送当时目录，入口明确依据当前会话目录。

- [x] 增加轻量只读引用入口并接入共享 ExecutionViewer，保持正文首读不等待资源查询。
- [x] 扩展既有查看器测试，覆盖绝对路径、相对作用域、迟到解析及无编辑命令。
- [x] 定点回归、类型/静态检查，登记前端支持边界；FC29 其余键盘/类型标识后续继续核验。

§186 结果：只读引用入口已接入共享 ExecutionViewer，保留原始用户 Markdown；资源解析仅在点击时发生。记录作用域或正文变化取消旧请求，失败可重试；无 chatId 的收件箱执行记录拒绝相对路径解析，绝对路径可查看，不借用当前聊天目录。相对路径使用当前会话目录的限制保留。此入口不提供持久消息编辑或文件写入能力。

验证：最终 ExecutionViewer 与 firstHistory 两文件 37 项通过；此前四文件回归 60 项通过，收件箱边界追加后定点 1 项通过/35 跳过。最终应用 TypeScript、定点 ESLint、Prettier 和 diff check 通过。首次类型检查发现 RTL 查询 exact 参数无效及 InboxRun 不具备 chatId，均已修正后复验；临时诊断日志已移除。浏览器实际发送 /skills 携带已知 skill.json 引用，刷新历史后通过键盘及原生鼠标打开只读预览，关闭返回引用焦点。最初 Playwright 点击没有触发处理事件，原因未确认，不认定为身份检查缺陷。此次增加一条真实验收消息，未改引用文件、后端或运行 build。

优先级再确认：已有对话的历史正文可读优先于输入区就绪、运行状态核对、恢复连接和富渲染增强；不得为了上述能力扩大正文的等待条件。firstHistory 本次回归继续覆盖这些依赖待定/增强失败时正文可读。接下来优先推进 FC31 首屏加载与性能验收，FC29 其余外观/交互补齐暂排其后。FC31 仍未通过，保留 §178 刷新 P95/max 1522.7ms 的失败证据，不能把骨架屏或行为测试当作秒开证明。FC29、完整功能矩阵、最终默认新版切换及整体交付均未完成。

## 187. 历史首屏请求链路重新取证

前一轮有实际进展：§186 完成只读引用边界及 37 项回归、类型检查。当前继续优先 FC31，保留其未通过状态。假设 H1：刷新时历史请求被启动或身份定位拖后；替代 H2：历史 HTTP 本身占主导。先采集带正文可见信号和 API 时间的刷新样本，不重复 §178 无收益的身份预解析改动。浏览器默认资源缓冲区可能已由开发模块占满，首次读取只有早期 auth，请扩大诊断缓冲区后重新取证，不将缺失记录当作未发请求。

- [x] 使用临时页面诊断记录首个可见历史正文与资源时间，比较启动、resolve、messages 及绘制间隔。
- [x] 根据证据决定最小改动或登记限制；不因假设直接新增缓存层，不改后端。
- [x] 清理诊断、保留真实结果，涉及代码改动时更新回归清单并验证。

§187 候选方案：有效热刷新样本正文 933.6、692.0、778.6、785.4ms；历史 HTTP 为 116、61、56、75ms，resolve 前仍有 359–571ms 启动阶段，历史完成到正文约 66–211ms。源码显示输入区 Suspense 与历史同时挂载，模块分离虽然防止等待编辑器，但不防止输入设置/编辑器的加载执行争抢首帧。候选仅调整新版：已有会话待首批历史 ready/error 提交并让出一帧后，再挂载输入区和后台任务展示；新建会话即时挂载，后续刷新不反复卸载编辑器。状态查询/恢复不延期、不绕过发送准备检查。两次 requestAnimationFrame 区分正文提交与后续增强，卸载取消回调。扩展既有 firstHistory 用例验证历史待返回时不请求编辑器，历史先读及输入最终可用；若对照无收益或造成回归则撤回。

- [x] 实施首批历史后再挂载输入区/后台展示的候选，扩展既有行为回归。
- [x] 对照真实刷新并检查类型与格式；不宣称整个性能矩阵通过。

§187 实验结果与裁决：候选的 firstHistory 定点 1 项通过，能够实现历史 ready/error 后再挂载输入。但性能取证不支持保留：

| 阶段                 | 正文首读 ms（采集顺序）           | 历史返回→正文 ms（约） | 限制                                       |
| -------------------- | --------------------------------- | ---------------------- | ------------------------------------------ |
| 原实现初始有效样本   | 933.6 / 692.0 / 778.6 / 785.4     | 104 / 210 / 66 / 211   | 开发服务热刷新，4 次诊断样本               |
| 候选与测试重叠       | 2419.8 / 1877.8 / 3863.9 / 2082.4 | 45 / 61 / 66 / 48      | 实际存在 vitest 转换进程，不用于净收益判断 |
| 候选测试结束后       | 1004.3 / 1590.9 / 1042.3 / 751.4  | 124 / 30 / 114 / 115   | 第二次 messages 本身耗时 857ms             |
| 反向对照恢复同时加载 | 1028.3 / 783.9 / 833.2 / 788.8    | 130 / 117 / 201 / 251  | 同一会话、同一探针，4 次                   |

候选部分减小历史返回后的等待，但没有证明整体首读净收益，同时将输入可用绑定在历史请求完成，慢历史会扩大输入等待。因此撤回所有候选代码与该候选专用断言，保留已有独立 Suspense 历史优先机制，不新增等待层。不能将这些分组样本拼成完整性能验收或宣称根因已确认。H1 前置等待确实存在，但没有定位到可证明净收益的单点；H2 历史 HTTP 并非每次主导，但偶发慢请求是明确的伴随因素。

诊断限制：CDP 新文档注入命令不受支持，改用临时 index.html 探针，现已从源码移除；首次采样表达式正则转义错误的两个已刷新页面没有有效结果，不纳入统计，第三页通过修正表达式读取到 692ms。探针以可见 assistant 正文出现后下一动画帧记录，不把输入框或骨架当首读，不记录消息全文。没有发送新请求执行、没有改变后端、没有 build。撤回后 firstHistory 回归正在运行，随后清理页面探针并记录最终结果。

§187 收尾：撤回后 firstHistory 定点 1 项通过，diff check 通过；index.html 无残留差异，候选 inputMounted/historySettled 和探针标识已清除。真实页面重新刷新后历史与输入正常显示，performance 探针标记数量为 0。本节不保留产品代码改动，因此不重复应用全量类型检查；最近 §186 类型检查已通过。FC31 仍未通过，下一步应围绕启动路径与尚未覆盖的冷/长/跨 Agent 场景继续取证，不再重复同一延后输入候选。

## 188. 启动依赖排除与冷缓存诊断

前一轮属于进展：§187 完成反向对照并撤回无整体净收益的候选。当前先验证旧 SDK 是否阻塞启动，再补冷缓存刷新证据，不重复延后输入或启动身份预取。TypeScript AST 追踪 ConsoleApp 的相对静态 value import，共 177 个本地 TS/TSX 模块，未发现 @agentscope-ai/chat 的 value import；该扫描不含 re-export、动态 import 或外部包内部图，因此仅排除该扫描覆盖路径，不能证明全应用不加载 SDK。实际源码主入口的旧 ChatRouteGate 为 lazy。memoryBackends 与旧 sessionApi 通过聚合 api 引入非当前功能的模块；暂不因静态数量修改，需有实际净收益证据。

- [x] 核对入口/路由及静态 SDK 引入路径，记录工具覆盖边界。
- [x] 使用浏览器支持的禁用缓存诊断能力采样冷缓存刷新；若不支持，明确记录限制，不将新标签页冒充冷缓存。
- [x] 结束时恢复缓存设置和清除临时计时探针，登记结果及 FC31 状态。

§188 诊断结果：Network.setCacheDisabled(true) 返回成功，采样正文 1323.1 / 755.9 / 672.8ms；对应 resolve 开始 907 / 464 / 385ms，messages 完成 1290 / 629 / 537ms。初次样本仍超 1 秒。资源记录发现部分 Vite deps transferSize=0，而其 decodedBodySize 有值；本地源模块多为 transferSize=300/decodedBodySize=0，不能据此解释实际线上包体或证明全冷缓存。追加 Network.enable 后捕获 141 条 responseReceived，仅覆盖部分请求，观察到本地源模块 fromDiskCache=false/fromServiceWorker=false，但证据不足以对所有依赖下结论。

裁决：记录为“请求禁用缓存的开发服务刷新诊断”，不纳入已验证冷缓存矩阵，不宣称冷启动通过；工具返回成功不替代实际缓存状态核验。缓存已显式恢复 cacheDisabled=false，Network 已 disable，源文件临时探针已移除。本轮没有产品代码改动，不重复类型/单元测试。可用的进一步方向是独立受控浏览器冷缓存环境或已授权生产包验收；当前生产 build 仍未获用户明确许可，因此不运行。FC31 保持失败/未完成，其他功能验收仍可继续推进，不将此局部限制升级为整个目标 blocked。

§188 收尾：刷新后的真实页面历史正常，探针 performance 标记为 0；index.html 无差异，git diff --check 通过。缓存设置已恢复。

## 189. 输入胶囊类型与结构化粘贴降级反馈

设计 11.6 要求类型图标与未知结构化节点的可读文本降级提示。当前 ReferenceChip 只有标签，ConversationEditor 始终取 text/plain 并拒绝导入 JSON/HTML，但缺少说明。方案：在已有胶囊增加文件/编辑器引用/代码片段图标，使用已有图标库和主题样式；对 application/x-lexical-editor 类型粘贴，仍仅解析普通文本，不信任来自剪贴板的 schema/scope/locator，明确提示已按文本粘贴、请核对引用路径。无普通文本时显示无法导入提示，不静默丢弃或导入未知对象。常规纯文本与 Monaco 已有引用粘贴保持原行为；本期不增加跨 scope 结构化数据协议或兼容层。不增加历史首屏运行时导入。

- [x] 实现类型标识与局部降级提示，复用现有中英文 locale。
- [x] 扩展既有 Monaco/引用粘贴测试，验证未知 JSON/HTML 不被导入、可读文本保留、无正文有明确提示。
- [x] 定点回归、静态与类型检查、浏览器查看；不提前关闭完整 FC29。

§189 进行中：Monaco 既有粘贴用例扩展后定点 1 项通过/27 跳过。完整 Composer 28 项通过；同批 firstHistory 在富 Markdown 解锁后的 findByText 精确正文断言失败，失败快照仍有原始正文，因此未证明历史首读行为退化。该断言依赖动态 original() 模块完成，首次断言的正则正文已通过；类型检查并行期间转换较慢是待验证的伴随因素，不认定根因。finally 拒绝尚未请求的 code/math Promise 同时产生两个未处理拒绝，属于失败后的测试清理信号，需如实保留。ESLint/diff check 已通过，类型检查仍在运行，待结束后单独复验 firstHistory，不放宽时间。

浏览器：输入 @ 文件、单独行编辑器行引用和代码片段后分别显示 file/editor/code 的 14×14 SVG 图标；真实复制得到完全相同原始协议文本，粘贴后仍为三种胶囊。真实浏览器复制剪贴板只有 text/html 与 text/plain，因此本次不会出现结构化 JSON 降级提示；未知 JSON/HTML、无正文和恢复普通粘贴的反馈由组件回归验证，不能声称浏览器已验证 JSON 降级。所有未发送草稿已清空，无后端请求执行、源文件修改或持久消息修改。

§189 最终检查：应用 TypeScript 终态 exit 0，日志为空；类型检查结束后 firstHistory 单独复验 1 项通过（10.41s 总时长、用例 1.06s），未改断言或延长超时。结合 Composer 28 项通过，本次相关 29 项各自通过；仍保留并行运行时失败及清理拒绝记录，不宣称已确定其根因。ESLint、Prettier、diff check 通过。仅输入区新增图标和本地提示，中英文 locale 已补；没有新增后端/持久化引用格式，没有加历史首屏依赖。FC29 剩余键盘边界与完整跨 scope 验收继续独立核验，FC31 和整体交付保持未完成。

## 190. 引用胶囊键盘边界与会话隔离

前一轮属于进展：§189 补齐类型图标和结构化粘贴反馈，输入 28 项与独立历史首读 1 项通过。继续核验设计 11.6 的键盘/焦点行为，不重复已完成格式序列化测试。使用真实浏览器未发送草稿，验证胶囊前后插字、左右移动、Backspace/Delete、撤销重做以及会话切换清理详情；完成后清空草稿，无后端发送。若发现问题，先登记可复现偏差与改动清单再修改。

- [x] 浏览器核验键盘删除、前后插字和撤销重做，记录实际文本。
- [x] 验证打开详情后切换会话不会保留旧引用编辑界面，返回也不串会话。
- [x] 清理验收草稿并登记结果；必要修复附已有测试的行为回归。

§190 发现与修复方案：真实浏览器把文件胶囊后的分隔空格删掉后，胶囊仍为 a.ts，隐藏输入协议文本变为“前 @ /project/a.ts后”。fileReferenceFormatting 的 FILE_MENTION_PATTERN 对未加引号路径读取连续非空白字符，因此再次解析会得到 /project/a.ts后；显示目标与复制/发送目标确实不一致，前端路径可触达，无需发送请求确认。正常有空格时路径正确，已有带引号路径 @ "/project/a.ts"后 也可被现有解析器正确分隔，是反证对照。仅修已复现的 file 引用边界：未加引号的文件节点紧邻非空白后文时，将节点 raw 转为现有 JSON 引号路径格式，保留 path、相邻文本和提交顺序。不插入隐藏空格、不修改后端格式、不重解析后文为路径。通过 Lexical 引用/相邻文本 transform 在同一编辑事务内规范化，保留撤销重做；已引用路径不重复变更。编辑器行引用/代码节点若有独立问题需另取证，不能借此扩大重构。

- [x] 扩展既有 host 插入用例，先复现紧邻后文导致引用目标不一致。
- [x] 同一编辑事务内为歧义文件路径加现有引号格式，覆盖相邻文本变更与节点插入。
- [x] 验证旧测试、浏览器删除分隔符及复制/撤销结果，登记剩余边界。

§190 后续：文件边界定点修复前 1 失败/27 跳过、修复后 1 通过/27 跳过，Composer+格式解析两文件 44 项通过，ESLint/Prettier/diff check 通过。浏览器已验证删空格自动加引号、撤销恢复原格式、重做、退格/前向删除仅移除胶囊、前后插字及会话切换清理详情。随后另取证发现编辑器行引用也有独立边界：/project/app.ts:7 胶囊后插“后”，显示仍为 app.ts·7，但协议为 /project/app.ts:7后，不再匹配现有行末范围格式。补充方案仅针对已确认行引用：同一行出现前后非空白文本时自动插入可见换行，使既有行引用协议保持独占一行，保留前后文本；不是给路径加新协议，不更改解析器。加入相邻文本的前向引用检查，扩展相同 host 插入用例先复现，再验证范围/前文与提交结果。代码片段边界仍独立待核验。

- [x] 修复已复现的行引用前后文字边界，行为测试与浏览器复验。

§190 行引用修复证据：直接运行既有解析函数，/project/app.ts:7后 得到零引用；前\n/project/app.ts:7\n后 得到 path=/project/app.ts、startLine=endLine=7。既有 host 用例追加后修复前 1 失败/27 跳过，修复后 1 通过/27 跳过，覆盖前后文、隐藏协议、可见标签与真实 onSubmit 边界（测试替身，不向后端提交）。

真实浏览器后插“后”现在得到 /project/app.ts:7\n后，一次撤销恢复原始行引用；前插“前”得到 前\n/project/app.ts:7，行号仍为 7。文件边界删除和同会话/跨会话步骤见上文；最后输入区为空，没有发送任务或修改源文件。新的行引用规范化也在同一 Lexical 事务内进行，没有新持久化格式。代码片段末尾紧邻文本、更多组合引用和跨 Agent 场景尚不能据此全部认定通过，FC29 保留待验收。

§190 最终行为回归：文件和行引用修复合并后 Composer 与现有格式解析两文件 44 项通过，ESLint、Prettier、diff check 通过。架构方案 11.6 的键盘条款同步补充文件引号和行引用可见换行规则，避免文档继续暗示可无歧义任意拼接。应用类型检查正在运行，完成后记录终态。

§190 类型检查首次失败：ReferenceNode 使用 Array.at(-1)，当前 tsconfig 的 lib 不支持，已改为对临时 split 数组 pop()，不提高运行环境要求；最终类型检查重新运行中。等待期间真实浏览器追加验证代码片段：行引用+代码胶囊后插“后”导出结尾 ```后，关闭围栏与正文粘连；界面仍称代码片段·1行，原解析器的闭合围栏后仅接受换行或文本结束。未发送、草稿已清空。该独立边界记录为下一个最小修复项，不把当前文件/行引用通过扩大成完整 FC29 通过。

§190 收尾：应用类型检查最终 exit 0（/tmp/qwenpaw-190-types-final.log），兼容性问题已解决，保留首次失败记录。文件与行引用边界工作完成；所有浏览器草稿清空，当前仍为 Skills (2) 新版。

## 191. 代码胶囊结束围栏边界

已确认入口：浏览器粘贴现有 Monaco 格式形成行引用+代码节点，在代码节点末尾粘贴正文。导出文本 closing fence 与后文同一行，原解析器不再识别代码节点，显示与序列化结构不同。方案：沿用 §190 同事务规范化，代码节点后有非换行文本时补可见换行，保留代码、语言及后文；普通文本、已有换行和末尾无文本保持原值。扩展既有 Monaco 粘贴用例期望分隔后的原文，先验证失败再修复，不新增 parser 或后端字段。

- [x] 扩展既有代码粘贴回归，验证尾部正文不会进入代码片段。
- [x] 实现结束围栏后的可见换行，浏览器核验复制/撤销。
- [x] 定点回归、类型与静态检查，清理草稿并登记结果。

§191 行为结果：原解析函数对尾部“后”返回 file/text 两段，改为“\n后”返回 file/code/text 三段；既有 Monaco 粘贴用例修复前 1 失败/27 跳过、修复后 1 通过/27 跳过。最终 Composer+格式解析两文件 44 项通过，ESLint、Prettier、diff check 通过。浏览器同一原始样本证明末尾正文另起一行、复制值与实际协议一致，一次撤销去掉追加正文与分隔、重做恢复；当前输入已清空，无后端提交。修复仅 6 行局部边界处理，不增加传输格式。类型检查正在运行。

§191 最终检查：应用 TypeScript exit 0，相关两文件 44 项行为回归、ESLint、Prettier 与 diff check 通过。架构方案已同步代码关闭围栏后分行规则。当前无运行中的本节检查、无临时探针、无验收草稿。§190–191 共修复文件路径、行引用、代码围栏三种已复现的编辑边界不一致，后端与持久消息均未更改；FC29 整项仍需综合跨 Agent/选择区等证据裁决，FC31 及整体交付未完成。

## 192. FC28/FC29 验收证据裁决

前轮实际完成 §190–191 三类胶囊边界修复及 44 项回归、类型/静态与浏览器复验。当前按主方案 11.5/11.6 完整条款汇总证据，不因已做大量测试自动判通过；缺少的真实选择区/跨 scope 验证须明确补充或保留未完成。仅在源码行为、实际测试结果和必要浏览器场景覆盖对应契约后更新矩阵状态，FC31 的失败独立保留。

- [ ] 核对触发匹配、来源优先级、异步取消、插件卸载和候选确认语义。
- [ ] 核对引用编辑/替换/范围选择与跨 scope 隔离，补最小缺失验证。
- [ ] 运行必要定点检查，逐项登记范围与限制并裁决矩阵状态。

§192 发现：真实输入 ```text\n@skill 会出现 skills/、skill.json 工作区候选，违反 11.5 的代码内不误触发要求；普通文本 example @skill 同样候选是有效对照。matchComposerTrigger 只检查空白词边界，未检查 trigger 起点是否处于代码上下文。补充方案：在匹配起点判断显式反引号行内代码与反引号/波浪号围栏，包含输入中尚未闭合的显式代码片段；关闭后恢复正常补全，转义的开反引号不当代码，空行结束未闭合行内上下文。保持 provider 顺序和接受 query 的行为，不引入 Markdown 渲染依赖，不新增插件字段。此为输入触发器的显式代码边界判断，不宣称实现完整 CommonMark 解析。

- [ ] 扩展既有 word-boundary 和候选失效测试，先复现代码内误触发。
- [ ] 增加轻量代码上下文判断，验证关闭围栏、普通文本与转义反例。
- [ ] 浏览器复验、回归与类型检查，清理草稿。

## 193. 已有会话历史首读优先（再次确认）

用户再次明确：进入已有对话时，先让历史消息可读。沿用现有授权，不重启无净收益的 §178 身份预取或 §187 延后编辑器试验。先收尾 §192 已修改代码的检查，再将 FC31 历史首读置于其余功能验收之前；FC28/FC29 未完成的综合裁决保留。

- [x] 核对当前入口：activation.start 并发读取历史与状态，历史发布不依赖状态完成；输入、富 Markdown、代码和数学增强采用独立加载边界。
- [x] 独立复验已有 firstHistory 行为测试，不与类型检查并行争用资源。
- [x] 统一设计中的计时定义，历史首读优先、输入就绪单列；保留原门槛与失败样本。
- [ ] 下一轮以实际请求瀑布和正文绘制定位剩余刷新耗时，取得对照证据再修改代码；完整矩阵未通过前不关闭 FC31。

§192 已有证据补记：修复前首个过滤条件 word 未命中测试，28 项跳过，不计有效验证；更正后边界用例 1 失败/27 跳过，修复后边界及插件用例 2 通过/26 跳过，完整 Composer+fileTrigger 两文件 32 项通过。真实浏览器确认未闭合围栏内无候选、闭合后候选恢复，只替换代码外范围，未发送请求并清空草稿。原类型检查日志为空、进程已结束但终态句柄丢失，不据此宣称通过；已启动有句柄的确认检查，完成后登记。

§192/193 检查收尾：应用 TypeScript 确认检查 exit 0（/tmp/qwenpaw-192-types-confirmed.log）；其结束后独立 firstHistory 1 项通过（/tmp/qwenpaw-193-first-history.log，总计 8.51s，用例 1.07s），git diff --check 通过。该用例验证编辑器、执行状态、富 Markdown 尚未就绪及代码/数学增强失败时历史仍可读，不是浏览器 1 秒性能计时。架构计时条款已消除历史首读与输入就绪的混合终点，未放宽任何原有性能门槛。后续刷新瀑布定位及完整 FC31 矩阵继续待完成。

## 194. 刷新关键路径分段诊断

前一轮完成设计计时终点修订及 firstHistory 复验。本轮首次刷新后 Resource Timing 没有 fetch 条目，不能据此声称没有接口请求；开发模块数量可能耗尽默认资源缓冲。方案：仅在 index.html 临时增加 resource timing 缓冲及已知验收会话正文绘制标记，刷新采集 auth/resolve/messages/正文时间，结束移除探针。标记要求已知 assistant 正文位于可见区域，下一帧登记；不将 title 或骨架当正文。先按证据区分资源、身份、历史服务与渲染开销，再决定是否有可保留的小改动。

- [x] 采集完整接口时间线与正文绘制，检查计时有效性。
- [x] 根据数据决定最小候选或登记明确限制，不重复无收益试验。
- [x] 移除探针并验证工作树，记录结果与 FC31 未完成范围。

§194 基线与候选：同一 Skills(2) 开发服务刷新三次正文 995.7 / 1142.8 / 1507.4ms；auth 起止 221–252 / 219–251 / 440–535ms，resolve 642–773 / 673–817 / 945–1196ms，messages 782–927 / 825–1057 / 1202–1351ms。没有 Vitest/tsc 并行运行。证据显示 API 本身和启动阶段均有波动，不把所有耗时归因前端。源码确认 ConsoleApp → hostExternals → memoryBackends 静态导入整个 api 聚合模块，却仅使用 agentApi.listMemoryBackends；聚合模块导入 26 类无关 API。最小候选仅改为直接导入 agentApi，保留调用时机、接口和注册行为，调整既有 hook 测试 mock 到真实依赖。浏览器比较依赖数量及时间，不能用模块减少直接宣称秒开通过。

- [x] 移除 memoryBackends 的 API 聚合依赖，复用已有注册/读取失败行为回归。
- [x] 采集候选刷新样本，核对是否真的减少初始依赖；若无改善证据不扩展重构。

§194 候选纠正：仅 memoryBackends 精确导入后，浏览器仍加载 api/index 及全部类型模块，正文 1369.4ms；没有证据证明该单点已减轻启动。使用 TypeScript 实际转译后的静态 import/export 图（覆盖重导出、忽略动态 import 与外部依赖），前后均 196 个本地模块。追踪到另一条同步路径 ConsoleApp → App → MainLayout → Header → AppBrand → api/index。AppBrand 仅调用 rootApi.getVersion。补充同等最小改动：该处直接使用 rootApi 并调整既有 AppBrand 测试 mock。不修改旧版 sessionApi 或拓展品牌组件行为；再次核验静态图与实际请求。此前 §188 的 177 模块计数未含重导出，不用于本轮前后比较。

§194 完整路径核验：移除第二处聚合导入后静态图仍 196，继续枚举确认 MainLayout → SessionListPollingController → 旧版 sessionApi → api/index 是第三条同步边。不能只移除前两处就声称图已减小。最终候选将 MainLayout 中无可见内容的列表轮询器采用已有 lazyWithRetry、独立 Suspense 和 ChunkErrorBoundary；保留轮询实现与初次加载行为，失败按已有恢复机制处理，当前页面不被其 Suspense 替换。不改旧版 sessionApi、列表协议或请求归属。扩展既有 MainLayout 可访问性测试中的独立加载用例，证明轮询模块未就绪时当前页面仍显示、解锁后轮询挂载；已有 RouteDocumentTitle 测试核验真实列表轮询行为。

§194 验证：最终三处边界调整后主应用同步本地模块 196 → 142，api/index 与旧版 sessionApi 均不再位于 ConsoleApp 静态依赖图；这只是依赖图计数，不是产物体积或全部实际网络请求减少。浏览器仍会为侧栏/轮询异步加载旧版 sessionApi，首个候选中其请求起点 1066ms 晚于 resolve 的 1034ms。最终候选正文三样本 1804.2 / 2027.1 / 998.5ms；对应 auth 600–733 / 732–857 / 240–317，resolve 1034–1265 / 1168–1302 / 642–752，messages 1289–1679 / 1328–1983 / 769–858ms。性能诊断期间没有本任务测试/类型检查并行；机器上另有较高 CPU 进程，但不能断言是波动根因，不操作其他进程。三样本不支持整体速度提升或 FC31 通过。保留候选的依据是移除非必要同步依赖、加载隔离契约以及最小代码变更，绝不称已达秒开。

相关 5 文件 52 项回归通过（MainLayout 独立加载、标题/会话列表轮询、AppBrand 版本与插件 memory registry），ESLint 通过。浏览器最后一次正文 998.5ms，列表请求 963.3–1059.9ms，五条 assistant 历史可读、标题正确、输入为空；无发送/后端修改。临时 index.html 探针已移除，待最后类型与清理确认。

§194 收尾：应用 TypeScript 检查 exit 0（/tmp/qwenpaw-194-types.log），ESLint、六个改动文件 Prettier 检查及 git diff --check 通过。index.html 与本轮开始前一致；清理后真实刷新确认 historyProbe194 不存在、计时标记零、五条 assistant 历史仍在。未运行 build、未改后端、未提交推送。依赖隔离已完成，完整刷新性能及整体功能交付仍未完成，目标保持进行中。

## 195. 更新说明富渲染退出聊天启动路径

上一轮完成列表轮询独立加载及 52 项回归、类型检查。本轮核对剩余 FC 与启动图，确认 ConsoleApp 的同步外部 Markdown/remark/rehype JS 依赖全部来自 Header → AppBrand 的更新弹窗；弹窗未打开也静态加载，违背历史首读优先。方案仅把该弹窗原有 Markdown 与代码复制组件移至 layouts/AppBrandMarkdown.tsx，打开并取得说明后动态加载；等待时保留可读原文，使用已有模块恢复边界。保持品牌、更新流程、桌面动作、链接和数学渲染行为不变，不迁移为聊天 renderer。

- [x] 将更新说明富渲染与代码复制移到按需模块，不改变内容渲染契约。
- [x] 扩展既有 AppBrand 用例，验证关闭时不请求 renderer、等待可读、加载后代码复制与链接。
- [x] 定向回归、类型/静态检查及依赖核验；不把依赖隔离直接算作 FC31 通过。

§195 证据：TypeScript 转译后静态 import/export 图确认原先唯一来自 AppBrand 的 react-markdown、remark-gfm、remark-math、rehype-katex 运行时导入已退出 ConsoleApp 同步图，katex CSS 保留。原组件代码渲染、复制以及 ExternalMarkdownLink 原样移至 AppBrandMarkdown，没有改为聊天专用格式。既有 AppBrand 第一项扩展为模块请求计数与延迟 Promise：未打开零请求，打开等待时完整原文可见，解锁后代码复制值正确、链接 href 保持、公式存在 .katex。首轮因测试匹配父/子节点而 1 失败/2 通过，更正为叶子文本后 AppBrand+MainLayout 两文件 8 项通过；不是产品失败重写实现。ESLint 与 diff check 通过，类型检查进行中。

浏览器刷新确认五条历史及输入区显示；Network 事件读取返回 155 条且 truncated=true，因此不能据此证明“未请求更新模块”或完整资源时间线，不以缺失事件作为不存在证据。Network 已 disable，没有添加文件计时探针、没有发送请求或修改消息。本轮有单元行为与静态依赖证据，但未取得新的有效秒开样本，FC31 保持未通过。

§195 收尾：应用 TypeScript exit 0（/tmp/qwenpaw-195-types.log），8 项相关回归、ESLint、Prettier 与 diff check 通过。index.html 无差异，无残留诊断改动。更新说明按需加载已经完成；主聊天完整功能矩阵、实际插件/轨迹及 FC31 完整性能矩阵继续待完成，尚不启用首次默认新版，不标记整体目标完成。

## 196. 快捷指令来源验收收口

§195 为已完成的启动依赖隔离，不替代全功能验收。本轮按 FC01/03/04 的具体展示契约重新核对 main 与新版：useCommandTrigger/createSlashTrigger 保留宿主、native/外部能力、Loop、技能、插件顺序、筛选和冲突规则；执行语义仍单列 FC06/17，不因建议显示通过而宣称真实执行通过。§172 曾缺少真实插件链路，本轮使用已安装宿主的公开 chat.sender.addSuggestion 注册临时候选，只操作未发送输入，验证语言标签、重复名称、参数、卸载与清理。外部后端能力以 registry 更新回归验证，不伪造实际后端执行。

- [x] 真实页面通过公开插件接口验证建议注册、补全、卸载，无发送。
- [x] 运行现有来源/Loop/Composer 相关回归，逐项列明证据范围。
- [x] 更新 FC01/03/04 的验收结论或保留具体缺口，其他 FC 不随之闭合。

§196 浏览器结果：先输入 /，真实菜单顺序为 new、clear、compact、skills、mission、goal；通过公开 window.QwenPaw.chat.sender.addSuggestion 注册 locale 回调后，两个插件候选按注册顺序追加，同名 compact 未覆盖原项。点击插件指令后输入为 /audit196 ，追加中文后为 /audit196 保留参数，没有发送。重新输入 /audit 可以检索；dispose 后候选立即消失，清空草稿，assistant 历史仍为 5 条。临时注册与 window 验收句柄均已删除。

验收工具纠错：首次错误地把 Localized<T> 传为 {zh,en}，实际公开类型为 T | ((locale) => T)，造成候选搜索失败；该不符合契约的样本不得当作产品兼容失败，也不添加适配层。改为函数后按上述步骤通过。main SHA 再核对仍为 3585145b0d047d50e2d23c985c94d006fc5ae86f；技能 enabled/channel 默认 all、按名称排序及保留命令过滤，与当前源码一致。当前三文件回归进程仍活跃，未提前标通过。

§196 收尾：三文件 36 项回归 exit 0，无本轮产品代码变更，因此不重复类型/格式全局检查。FC04 建议插件公开生命周期按实际页面证据标通过；FC01 外部后端真实页面/执行、FC03 实际技能动态切换尚缺证据，继续待验证。证据及具体范围写入功能矩阵，不扩大为全部插件或秒开验收通过。整体目标仍进行中。

## 197. 真实外部后端指令验收

前轮关闭 FC04，FC01 仍缺实际外部后端页面/发送结果。只读查询当前 localhost:8004 确认 Codex Agent LOCAL-ID-004 enabled=true，codex backend available，现有插件声明 compact/review/skills/status。本轮通过真实页面切换 Codex，新建独立验收会话，仅发送 /status（账户/会话状态查询），不发送 review、不修改 Agent/审批/模型配置、不授权额外权限。保留 main 既有能力条件；若服务拒绝或不可用，登记真实限制，不伪造执行结果。结束返回原默认 Agent 的 Skills(2)，不删除持久验收记录。

- [x] 核对真实 Codex 页面命令目录和 native-only 模式隔离。
- [x] 独立会话发送 /status，检查 canonical 身份、响应与历史刷新。
- [x] 清理未发送输入、返回原页面并记录 FC01 结论与限制。

§197 结果：从默认 Agent 切换现有 Codex Agent 后进入独立新草稿，/ 菜单为 new、clear、compact、review、skills、status；无 mission/goal 或 native Loop 选择器。点击 status 仅填充 /status ，再单独点击发送创建 canonical chat LOCAL-ID-003；服务回复 Codex: connected、模型与 LOCAL-ID-004 工作区。无工具执行请求、没有执行 review 或改配置。刷新后 /status 与回复完整显示，同时输入区仍显示加载提示，这是实际历史先读证据，不是秒开计时。

后端只读核验：resolve 在 current_agent_id=default 提示下仍返回真实 agent_id=LOCAL-ID-004，chat.id=LOCAL-ID-003，session_id=LOCAL-ID-011，user_id=default，channel=console，标题 Status；显式 LOCAL-ID-004 状态查询为 idle。随后直接打开原 default Skills(2) 深链，宿主自动同步默认 Agent，原五条 assistant 历史保持，无 Codex 状态回复混入，输入为空。保留独立验收会话，不删除。

FC01 的真实外部建议/发送/刷新缺口补齐，结合 §196 动态能力目录与禁用更新回归，标通过。此项不表示 Codex 所有命令语义、运行恢复或全部多后端能力已验证；FC06/17/22 等保留各自范围。本轮未改产品代码，不重复运行与本轮无变更的测试；上一轮相关 36 项结果仍为现有回归证据。整体目标与 FC31 保持未完成。

## 198. 技能验收条件与消息动作插件

只读查询当前启用的 native Agent default/kGptj2，技能目录均为空。已向用户提出一个异步确认：是否允许在应用中新建独立验收 Agent 与临时技能，不改现有 Agent 配置/后端代码。未收到答复前不创建数据，FC03 保留待验收；这不阻塞其他独立工作。

继续核验公开 actions/requestActions：临时注册只在前端记录所选消息身份、延迟/拒绝本地 Promise，验证 hover/focus 与 busy/error 可达、注册卸载，结束删除句柄和注册，不发送命令。源码发现 Action 的失败提示硬编码中文，与 FC24 国际化要求不符；最小修复使用 chat.pluginActionFailed 中英文键，扩展现有异步失败用例验证切换语言后同一错误提示更新，不增加重复测试文件。

- [x] 扩展既有插件动作失败回归，修复提示国际化。
- [x] 通过公开接口验证实际消息动作、来源身份及卸载，无后端发送。
- [x] 完成相关回归、类型/静态检查，记录 FC20/27 剩余范围。

§198 行为证据：公开 actions.add/requestActions.add 分别在五个回复/五个用户卡片上出现各一次。点击最后一轮用户动作与回复动作，回调得到 agentId=default、canonical chat=LOCAL-ID-009、同一 turnId，input/output 各一条；runtimeSessionId 与 chatId 分开。回复回调修改 detached output 副本为验收文字，实际 assistant 正文仍为原始技能提示。Promise 待定时 aria-busy=true、按钮 disabled；焦点移到页头后动作容器 opacity=1。人工拒绝该前端验收 Promise 后，aria-busy=false、按钮恢复、错误可见且 opacity=1；未调用后台命令。dispose 后十个临时按钮及错误消失，验收全局句柄删除，草稿为空。

国际化回归：既有异步失败用例追加英文/中文切换断言，修复前 1 失败/15 跳过（实际仍为中文），最小替换为 useTranslation + chat.pluginActionFailed 后整个既有文件 16 项通过；两种语言在同一已失败动作上动态更新。ESLint 与 diff check 通过，类型检查进行中。临时操作仅验证本地 callback 失败，不能称为后端执行失败验收。FC20/27 的既有复制/分叉/触屏证据与本轮插件动作证据累积保留，实际混合输入设备等剩余范围不随之宣称通过。

§198 收尾：应用 TypeScript exit 0（/tmp/qwenpaw-198-types.log），16 项行为回归、ESLint、改动文件 Prettier、diff check 通过。独立验收 Agent/技能的数据授权尚未收到，未执行相关写入；FC03 保留待验收。消息动作已有实际插件回调与展示隔离证据，FC20/27 仍不提前关闭剩余范围；FC31 和整体交付保持未完成。

## 199. 后台任务面板状态文案国际化

§198 已完成插件动作提示修复及验证；技能验收数据审批仍未收到，不开展依赖该授权的写入。本轮发现 ConversationBackgroundTasks 的归属降级、核对/错误/空态、任务状态、取消接收状态与输出断线全部有直接中文。修复仅面板与中英文 locale：显示文字采用 chat.backgroundTasks，保留原后台轮询、scope、cancel、unknown 不重发和输出上限。取消反馈存本地类型及原始服务错误，渲染时翻译，保证语言切换可更新已出现的本地提示；不翻译服务端原始错误。不改 runtime/transport。

- [x] 扩展既有按需输出/批量取消用例，先复现英文仍显示中文。
- [x] 替换面板中文常量，验证同一批量失败和 unknown 提示动态换语言，不新增请求。
- [x] 相关回归、类型/静态检查，记录 FC23/24 未完成边界。

§199 回归结果：修复前扩展用例复现英文界面仍显示中文取消失败提示。替换后原测试依赖默认英文环境但断言硬编码中文，暴露两个测试前提问题：开始时显式设置中文、按钮采用实际 locale 文案（全部取消）；最终两个既有文件 11 项通过（/tmp/qwenpaw-199-after.log）。同一批量失败、unknown/accepted 提示及归属说明随语言切换更新，取消请求仍仅两次。ESLint、改动 TSX 的 Prettier 与 diff check 通过；类型检查待完成。未改变后台任务请求、轮询或归属判定，FC23 实际任务与 B09、FC24 其余国际化/设备范围仍待验收。

## 200. 历史消息先读优先级复核

继续遵守用户最高优先级：进入已有会话时先展示目标会话历史正文，输入区与执行状态分别就绪，不能为秒开提前允许发送。架构方案的首屏验收补充已明确该口径，无需重复增加产品抽象或修改后端。此次复核既有独立行为测试，检查编辑器与状态查询悬而未决、增强渲染尚未加载或失败时正文可读；这不是性能计时或 FC31 通过证明。

- [x] 核对方案终点与当前加载隔离实现一致。
- [x] 重跑已有历史优先行为回归，记录实际结果。
- [x] 保留 FC31 未通过结论，不把骨架或单测等同秒开。

§199–200 收尾：应用 TypeScript 检查 exit 0，日志 /tmp/qwenpaw-199-types.log 无错误。历史优先既有回归 1 项通过（/tmp/qwenpaw-200-history-priority.log）：编辑器与执行状态查询未就绪时可读历史，未准备好的插件提交被拒绝，增强渲染失败保留正文。当前没有新的浏览器秒开测量；FC31 继续未通过，整体架构交付尚未完成。

## 201. 历史正文切换等待链实测

上一轮完成 §199 国际化与 §200 历史优先行为回归，属于实际进展。本轮只读检查确认 activation.start 已并行历史与状态请求，路由已在身份解析时预加载新版模块，不重复添加同类预加载。先测当前浏览器会话点击的响应链，再决定是否有必要改产品代码。浏览器不支持 Page.addScriptToEvaluateOnNewDocument，调用未生效，不反复尝试；本轮使用当前文档内临时点击/DOM 观察探针测热切换，结束清除，不宣称刷新或冷缓存达标。

- [x] 采集真实会话切换的点击、身份解析、历史响应、可见正文时间。
- [x] 根据证据决定具体优化或记录未完成条件，避免无证据改写加载层。
- [x] 清理测量探针与空草稿，保留原会话内容。

§201 结果：当前 Vite 开发服务、同一 default Agent、已加载模块/缓存、两个空闲会话，通过真实会话列表点击各采集 20 次。计时从 capture click 到新路由内新 assistant 正文节点有尺寸并与视口相交后的双 RAF；排除旧节点与标题骨架。最初探针误把 role=button 当原生 button，未采到数据，不纳入样本；修正后有效 40 次。Skills(1) 带更早页：P50 288.7/P95 503.5/max 531.3 ms；Skills(2) 五轮：P50 261.9/P95 458.1/max 741.1 ms（nearest-rank）。仅这些热切换样本达标，不等于长内容压力、跨 Agent、运行中或刷新通过。

Skills(1) 原始 ms：309,245.5,238.5,347,371.8,288.7,294.5,531.3,369.3,375.4,346,228.1,220,209.1,210.8,199.1,406.6,503.5,267.1,267。Skills(2)：350.2,221,253,361.8,259.2,435.3,252.9,356.9,317.3,343.9,247.1,216.8,200.4,294.8,219.4,458.1,741.1,426.4,261.3,261.9。最慢样本 resolve 完成 164.8、messages 请求 167.4/完成 676.6、正文 741.1 ms；同 scope 的 thinking 在 190.4 和 191.9 ms 各发一次。探针 observer/listener/global 已删除，性能缓冲恢复 250；返回 Skills(2)，五条 assistant、草稿空、无后端执行或数据改动。

## 202. 去除普通模型模式下重复 thinking 请求

§201 实测重复请求可由源码解释：ConversationModel 控制器读取 thinking，ConversationSettings 额外读取同一接口仅取 decision_model_configured，而后者已经接收 onView 且优先使用其字段。普通模式移除额外请求，复用同 scope 的 modelView；Advisor 无该单模型控件，保留独立 thinking 请求。未知值继续由 ApprovalLevelToggle 禁止选择 JEV，不改服务端默认/提交策略。不添加全局缓存或兼容层，不改后端。

- [x] 扩展现有 scope/Advisor 回归，确认普通模式不重复读、Advisor 仍读、旧 scope 不覆盖新值。
- [x] 最小修改组件读取路径，验证配置失败/重试与模型结果更新。
- [x] 相关测试、类型/静态检查与浏览器请求数核验；不宣称减少一次请求就已通过 FC31。

§202 结果：修复前扩展既有测试 2 失败/4 通过，复现普通模式重复请求与 Advisor 模式改变未独立重读。普通模式审批能力复用同 scope 模型 view，Advisor 仍单独读取，模式切回普通后在新 view 到达前保持未知，不沿用 Advisor 结果。三个相关文件最终 11 项通过（/tmp/qwenpaw-202-after.log）；应用类型检查 exit 0（/tmp/qwenpaw-202-types.log 无错误），ESLint 与 diff check 通过，两个 TSX 经过 scoped Prettier。没有后端或原版组件修改。

实际页面核验：清空 resource timing 后，从 Skills(2) 点击 Skills(1)，thinking 仅一次；再返回 Skills(2)，记录为每个 canonical chat 各一次。原 Skills(2) 五个 assistant 正文和空草稿保留。只验证请求数，未在改动后重复 40 次计时，不能宣称具体耗时提升。此前两个热切换组的有效 40 样本作为改动前基线保留；刷新、冷缓存、跨 Agent 和执行中等 FC31 门槛继续未通过。

## 203. 剩余交付核对与审批面板国际化

§202 为实际进展：去除普通模式重复 thinking 请求，回归和真实请求数均有证据。核对当前功能矩阵：FC01/04/25/26/30 已关闭，其余分项仍有各自证据缺口；不能因实现文件存在而全量关闭。当前可直接完成的实现缺口是 FC24 审批宿主文案国际化，ConversationApprovals 的状态表、审批范围说明、复制/按钮和插件失败提示目前全部硬编码中文。只补宿主中英文展示，不修改 approval runtime/transport、归属限制 B08 或插件自有文案。

- [x] 扩展既有 unknown 决定与复制测试：中英文动态更新且不会重发决定。
- [x] 文案接入 locale，复制和 fallback 反馈保存语义状态，语言变化时重新翻译。
- [x] 相关审批行为回归、类型和静态检查；保留真实 Computer Use/后端审批环境未验证的边界。

§203 结果：两个既有语言切换断言修复前失败；接入 chat.approvals 中英文后，组件与 runtime 12 项通过（/tmp/qwenpaw-203-after.log），包括原 Computer Use 源码组件集成，但并非实际后端审批。复制反馈与 unknown 状态动态更新，语言切换不增加决定/查询请求，未知结果仍禁止批准/拒绝。主页面联动原测试硬编码中文，英文实际按钮导致失败；改为当前 locale 的断言后 1 项通过、41 项未选中（/tmp/qwenpaw-203-page.log），证明 unknown 阻止版本切换且历史保留，核对后可切换。应用类型检查 exit 0；组件 ESLint、scoped Prettier 和 diff check 通过。B08 无 canonical chat 归属、实际后端/插件审批验收仍未解决，FC14/24 不据此整体关闭。

## 204. FC09 输入公开操作与选区引用验收闭合

FC09 原门槛仅为选择引用、填充/追加、聚焦、作用域与单版本绑定。§130/131 已有实际页面引用和公开 composer.read/replace/model 证据，不能把 FC22 的所有插件展示未完成重复算为 FC09 缺口。本轮核对当前源码与已有行为用例，重新验证引用与宿主快照/卸载、禁用/冻结/旧结果拒绝；若全部通过，按其原始范围闭合 FC09，其他插件能力仍独立验收。

- [x] 逐条核对 FC09 原始要求及 §130/131 的实际浏览器证据。
- [x] 运行现有引用与公开输入操作回归，不新增重复测试。
- [x] 按实际结果更新矩阵，不扩张到 FC20/22/29。

§204 结果：宿主 composer 与原版 QuoteSelection 19 项通过（/tmp/qwenpaw-204-contract.log）；新版真实受控 Composer 快照与主页面选区引用两个定点用例通过、68 项未选中（/tmp/qwenpaw-204-next.log）。核对范围：助手选区与快捷键连续追加保留当前草稿；排除用户/系统/跨消息选区；scope 改变清除浮层；公开 read/replace/model 使用原契约、伪造/复用/修改后旧快照被拒绝、禁用与切换冻结不可写、旧 Agent/旧绑定不能覆盖新输入、旧卸载不能移除新绑定。§130/131 实际页面证据包含回焦、公开 read/replace/model 与旧快照拒绝，主页面同一版本宿主互斥挂载。FC09 按原始契约标通过；没有把 FC22 全部插件展示、FC20 消息动作或 FC29 胶囊编辑借此标为通过。

## 205. FC28 输入触发器契约验收

核对主方案 11.5 与当前实现：同 registry 注册、稳定优先级、冻结 scope、候选请求取消/过期、代码与词边界、非折叠选区、空/失败查询不误发均已有实现及用例，§181/182/192 有实际插件注册/卸载、选区与代码区浏览器证据。此次补齐现有候选异步用例中的 composition 期间 Enter/Tab 与方向键优先级断言，不新增测试文件或扩展后端路由。原生 IME/Safari 设备事件序列仍属于 FC05/07 的独立未完成范围，不以合成事件声称实机通过。

- [x] 扩展既有候选异步测试：composition 中取消候选/不确认、不发送；结束后方向键/Tab 仅确认。
- [x] 运行相关输入、命令来源、文件提供器与 registry 回归，核对边界。
- [x] 根据证据更新 FC28，明示 FC05/07 和其他来源执行验收不随之关闭。

§205 结果：既有候选异步用例补充 compositionStart/End、isComposing/229、Enter/Tab 不发送及方向键后 Tab 确认，共 1 项定点通过；后续输入/文件触发/命令来源/registry 四文件 51 项通过（/tmp/qwenpaw-205-regression.log）。日志 candidate render failed 来自既有故意抛错的候选 renderer，验证隔离 fallback，测试通过；不是实际页面报错证据。另公开 SDK addTrigger 注册/dispose/plugin remove 用例 1 项通过、31 项未选中（/tmp/qwenpaw-205-public-api.log）。改动仅扩展既有测试，ESLint、scoped Prettier、diff check 通过。

FC28 逐项证据：词边界/代码区/光标尾部保留由 matchComposerTrigger 与现有边界测试覆盖；同一菜单按 priority+注册序稳定选择；实际 registry 接线由 SDK 定点与 §181 浏览器注册/卸载证明；请求绑定 provider/value/cursor/scope、abort 后迟到结果被丢弃，选区不符拒绝插入；异常 renderer 隔离、空/失败候选必须 Esc 离开才能 Enter 发送；候选确认只编辑一次且不发送；文件提供器仅输出已有引用协议，不提供未支持的 Agent 路由。§182/192 的真实页面选区及代码边界证据继续有效。本项按触发器契约标通过；FC05/07 原生 IME/Safari、FC02/03 特定来源动态执行及 FC29 胶囊完整编辑仍各自待验证，不扩张本结论。

## 206. 组合引用胶囊与跨 Agent 隔离验收

在现有专用验收会话的空草稿中组合文件、editor 行范围与 code 胶囊，验证编辑/取消、复制、撤销重做及当前 scope；切换 Agent 后旧详情与旧公开 composer 快照不得操作新输入。只使用已知验收路径与本地文本，不发送消息、不保存文件、不修改 Agent 配置。结束清空未发送内容并恢复原 Agent/会话。结构化剪贴板继续按已有安全降级协议处理，不添加新序列化格式。

- [x] 实际页面组合引用的复制、编辑及撤销/重做验证。
- [x] 切换 Agent 验证旧详情/快照隔离，并清理临时草稿。
- [x] 按发现问题补必要回归或记录证据，FC29 未覆盖项继续保留。

§206 浏览器证据：default / Skills(2) 的空草稿通过现有 composer.replace 插入正文、skill.json 文件胶囊、同文件 :1-2 行引用、JSON 代码胶囊和后文。原生全选复制的 text/plain 与原协议文本逐字一致。范围详情修改为 :2-3 后仅对应内容改变，焦点回编辑器；Command+Z 与 Command+Shift+Z 分别逐字恢复原值与修改值。代码详情临时修改后取消，原草稿逐字不变。

打开文件详情并保存公开 composer 快照，切到已有 Qoder Agent 后新输入为空，旧详情消失，旧快照 replace 返回 false。将先前剪贴板粘贴至新 Agent，实际剪贴板为 text/html+text/plain，文本与原副本相同，胶囊重新解析，打开详情仍明确显示尚未检查可访问性。未点击跨 Agent 文件预览，未声称已验证该路径可读；没有继承旧可用性。新草稿清空后通过原 canonical 深链恢复 default/Skills(2)，最终五个 assistant、草稿空、临时全局不存在。深链引发整页加载，初次读 SDK 早于加载完成失败，随后等待标题可见再核验；未将刷新后的空全局冒充旧快照跨访问验证。

FC29 证据索引：候选插入/可预览/范围编辑见 §148–149；预览失败/重试与迟到反馈隔离见 §185；发送后只读引用见 §186；类型图标/不信任结构化粘贴见 §189；边界与键盘删除/撤销重做见 §190–191；本轮补齐组合复制、确认与取消、跨 Agent 的详情/公开快照隔离。现有回归验证替换真实 path 而非 label、格式非法不保存、删除不删除文件、详情 Enter 不发送；未新增兼容格式。

§206 收尾：预览失败/重试/迟到响应、只读 snapshot 和归属意图四个既有定点测试通过、34 项未选中（/tmp/qwenpaw-206-preview.log）；与 §205 刚通过的 Composer 完整文件及 §184 协议序列化证据共同覆盖本项。未发现需改产品代码的新问题，不重复新增测试。按原 FC29 的编辑器节点行为范围标通过；测试环境的 pseudo-element getComputedStyle 提示不等同真实浏览器失败。原生 IME/Safari、混合输入设备与整体性能仍分别在 FC05/07/24/31 验收，不声称全平台验收完成。

## 207. 刷新入口 ReactDOM 串行依赖验证

上一轮 §206 完成组合引用与跨 Agent 实测，属于实际进展。本轮回到 FC31 刷新首屏。待判假设：main.tsx 的静态 react-dom/client 使鉴权检测和新版预加载等入口工作等待 ReactDOM 依赖完成；将其放入已有 Promise.all 可减少启动前置依赖。当前证据仅源码顺序，不宣称实际性能根因。反证是加载并行已足够、DOM 依赖不是关键链或更改反而延迟首屏；用同环境刷新基线/候选样本及相关 App/auth 回归区分。

- [x] 临时 index 探针采集刷新历史可读、auth/resolve/history 时序基线。
- [x] 最小入口候选改动与同口径比较，无收益则撤回候选。
- [x] 候选已完全撤回，无新启动行为保留；核对源码恢复与临时探针移除，未重复运行无变更的启动/鉴权回归，FC31 不凭小样本关闭。

§207 诊断结果（均为同一 localhost 开发环境，非冷缓存正式验收）：初始正文 4415.6/1452.7/1099.6 ms；候选 1951.6/1199.7/925.2 ms；回切原入口 2612.8/4586.5/3408.5 ms。首组首次 messages 请求 2060.9→4339.7，候选首次 800.5→1913.6，回切末次 2010.8→3355.2 ms；等待存在显著波动。样本包含 HTML/入口变更后的首次刷新，不能把各组首项差别直接视作候选收益。两次以上同类比较未能建立可重复因果结论，停止继续换序试验；候选完全撤回，不宣称 ReactDOM 静态依赖是秒开失败根因。

独立验证：同一 messages URL（limit=5&include_app_owned=false）、显式 X-Agent-Id=default、不渲染 UI，curl HTTP 200 首字节 2132.985/总计 2180.630 ms，15071 bytes；随后 urllib 连续三次 HTTP 200，总计 1192.0/158.9/133.6 ms，同样 15071 bytes。这些结果证明当前环境历史端到端请求确有超过 1 秒的样本，同时反证该短历史必然慢或 payload 过大；未区分服务端队列、磁盘/锁、宿主负载等因素。浏览器跨源资源条目的 requestStart/responseStart 为 0，无法据此分解排队与处理时间，未伪造 Server-Timing。

只读源码定位 get_chat_messages → mgr.get_chat → \_read_history_page → \_enriched_history_page（无页时 legacy snapshot fallback）；不据静态路径确定慢阶段。已在主方案新增 B11 条件性性能限制登记，建议分阶段计时并在受控负载下复测，证据明确后再决定后端最小优化，而不是直接要求重写接口。本期未改后端、未运行 build/新启服务。main 候选还原，index 临时探针完全删除且 git diff 为空；浏览器刷新后 probe/script 均不存在、五条 assistant、空草稿。FC31 继续未通过，下一步不再无证据微调同一启动顺序。

## 208. 会话路由与版本宿主验收核对

上一轮 §207 撤回无稳定收益的试验并登记独立慢请求证据；不重复同类入口换序。此次核对 FC16：当前源码已显式区分 canonical chat 与 runtime tuple，resolve 期间不挂载可发送页面，Agent 同步不重复挂载，旧请求/回调失效、双方切换冻结和未知退出有行为用例。default 的 archived=true 只读列表当前为空，不归档现有会话来制造样本；在既有解析用例使用合法 archived 字段验证该形状，真实归档样本缺口如实记录。

- [x] 扩展已有归属解析用例包含 archived ChatSpec，并运行路由/版本门禁相关回归。
- [x] 实际空闲会话双向切换及刷新记忆偏好，验证历史与输入身份，不发送任务。
- [x] 恢复新版和原会话，记录 FC16 证据与仍未完成的归档/运行条件。

§208 结果：useConversationRoute、ConversationRoute、ConversationVersionHost、prepareVersionSwitch、activityGate 五个相关文件 73 项通过（/tmp/qwenpaw-208-route.log）。既有归属解析用例增加 archived=true/archived_at，验证已归档数据仍采用 resolve 返回的 canonical identity 与真正 owner，不将 runtime session 当 chatId。当前实际 archived 列表为空，未制造或改变用户会话归档状态。

浏览器空闲 Skills(2)：新版切回原版，原版独立恢复原五轮正文；公开 composer 返回相同 agentId=default、canonical chat=LOCAL-ID-009、runtimeSessionId=fork-LOCAL-ID-012，草稿空，新版 article 数为 0。刷新后偏好仍 legacy，待旧输入控件就绪再切回新版，偏好 next、五条 assistant、同一身份且草稿空。未发送任务、未迁移草稿/消息快照。最初等待原版首个重复文本的 visible 条件超时，AX 已显示历史；后续以实际页面状态与输入就绪核验，不据选择器失败报告产品故障。

ESLint 初次从仓库根目录调用未找到 console 配置，改在 console 目录运行；此工具调用失败不算代码检查通过。FC16 保留真实归档页面和执行中条件完整实测缺口，不仅凭 73 项将整项关闭。已有跨 Agent 深链实际证据见 §197/206，unknown 审批门禁见 §203。

§208 静态检查收尾：console 工作目录的 ESLint 与改动文件 Prettier 检查 exit 0，diff check 通过。本轮仅扩展原有测试并补充实际验收证据，没有新增产品行为或后端变更。

## 209. 真实执行中的版本拦截与刷新恢复

§208 的空闲双向切换与 73 项回归已完成。本轮使用现有 default Agent 的独立新验收会话，发送一次只运行短时等待、不读写文件/网络的任务；不创建 Agent、不配置技能、不改服务配置。验证提交/运行期间禁止切换、浏览器刷新后历史与执行恢复、停止后状态核对及最终可切换。保留验收会话，不删除数据，不将局部成功扩张为所有恢复分支。

- [x] 独立会话发起一次等待任务，确认实际执行身份。
- [x] 执行中切换拦截、刷新恢复及停止流程核验。
- [x] 等待请求终态/核对后恢复原会话，记录实际结果和未验证分支。

§209 浏览器阶段记录：独立 default 会话 LOCAL-ID-013 仅发送一次等待任务。工具执行中点击切回原版显示“执行中不能切换对话版本。”，仍保持新版；刷新后同一会话的用户正文、执行过程及停止按钮恢复，没有再次点击发送。点击停止后输入恢复普通状态，展开过程显示“本轮已取消”，服务端耗时显示 14.0 s。工具标题同时显示“已完成”，尚未核对服务端工具结果，不能据此判定工具成功或取消状态映射错误。此次未验证停止后实际版本切换及后端终态，因此不关闭该节最后一项或 FC16/17。已恢复原 Skills(2) 会话，实际历史正文可读、输入为空；保留验收会话。

用户再次强调的优先级确认：已有会话进入后先让历史消息可读。主方案“首屏秒开验收补充”已明确此顺序，不另加重复机制。现有 ChatNext.firstHistory 测试明确隔离编辑器、执行状态与后台任务等待；§200 已运行通过，本轮仅核对契约，不重复运行无变更测试。后续优先解决并验收历史正文关键路径，独立记录输入就绪时间；刷新稳定 ≤ 1000 ms 仍未通过，不能用骨架、缓存热切换或局部测试代替。

## 210. 取消工具结果的展示状态修正

真实 §209 历史：工具 output 的 data.state 和 content.status 均为 cancelled，而消息外层 status=completed；后端 status=idle。当前 toolExecutionStatus 仅识别 interrupted，误把该结果展示为 completed，确认前端映射缺口。最小修正仅识别明确取消值，不从整轮取消推断所有工具都取消。

- [x] 扩展既有工具状态用例，覆盖 cancelled/canceled 与外层 completed 的冲突。
- [x] 修正映射，运行现有查看器回归与静态检查。
- [x] 核对真实历史展示并登记结果。

§210 结果：既有状态用例新增 cancelled/canceled 与外层 completed 冲突断言，修正前 1 失败（实际 completed、期望 interrupted）；映射补齐后 ExecutionViewer 原文件 36 项全部通过（/tmp/qwenpaw-210-before.log、/tmp/qwenpaw-210-after.log）。测试环境 getComputedStyle pseudo-elements 提示保留，不视为浏览器故障。ESLint、两文件 Prettier、git diff --check 通过。

真实 API 状态 idle；历史仅一条 user 和一组对应 call/output，runtime session 为 LOCAL-ID-014，与 canonical chat 不同。浏览器重新进入该会话后折叠摘要显示 execute_shell_command · 已中断，取消说明可见。停止后点击切回原版成功进入原版加载界面，再切新版成功；本轮未等待原版该会话完整渲染，不扩大为原版取消历史全链验收。最终恢复 Skills(2) 正文可读与空输入。§209 三项流程现均有证据，但反向执行中拦截、其他恢复分支继续待验收，FC16/17 不关闭。修正只改变明确取消工具的展示，不改历史数据、后端、整轮取消归因或耗时计算。

## 211. 共享查看器取消结果的渲染回归

核对现有首读链：身份确认后的 activation.start 发起历史请求；ActiveConversation 编辑器为独立 lazy 边界，历史窗口不等待设置或状态。未发现新的直接 await 阻塞，不对首屏性能作新增通过结论。补齐 §210 的共享渲染证据：扩展已有中英文折叠过程用例，使用真实后端取消结果形状，不新增测试文件。

- [x] 在原中英文折叠用例加入 cancelled 工具结果，保留原失败用例。
- [x] 验证摘要中断状态、耗时与正文可读，完成定点检查。

§211 结果：既有中英文折叠过程用例扩展为原失败与真实取消结果两类，4 项定点通过、34 项未选中（/tmp/qwenpaw-211-render.log）。验证 cancelled 内容块 + cancelled data.state + completed 外层 envelope 经历史读取、工具配对、共享查看器渲染后，折叠摘要显示已中断/Interrupted，耗时与最终正文仍显示。该用例不传发送或停止命令，覆盖只读渲染路径；不冒充真实子智能体/收件箱样本验收。ESLint、scoped Prettier 与 diff check 通过。本轮仅扩展既有测试，无额外产品行为变更。

## 212. 长文本粘贴内容完整性

- [x] 实际浏览器验证 10800 字符选择框、取消保留草稿、文本插入与撤销重做；输入序列化与预期逐字一致，最终清空草稿，不发送。
- [x] 扩展已有附件粘贴用例，验证生成文件全文，避免只用大小代替内容完整性。
- [x] 定点检查并记录仍缺少的真实上传/提交验收。

§212 结果：实际浏览器在 Skills(2) 空输入加入“保留草稿”，粘贴 10800 字符后取消保留原值；再粘贴并选择文本，DOM textContent 不包含换行，故不以其长度当提交内容；读取编辑器同步 textarea 得到 10804 字符，重做后与原草稿+完整粘贴文本逐字相等。Command+Z 恢复原草稿，Command+Shift+Z 恢复完整文本，最终全选清空，未发送或上传。原用例补 FileReader 全文核对，长文本相关 3 项通过、25 项未选中（/tmp/qwenpaw-212-paste.log），ESLint/Prettier/diff check 通过。FC08 的富引用证据可复用 FC29/30，但真实附件上传后实际提交仍未覆盖，不将 FC08 整项标通过；生成文件内容验证不冒充服务端上传验收。

## 213. 核心边界审查：跨内容块的部分历史合并

当前未提交工作树为审查对象，不伪称固定交付 SHA 或整项评审完成。只读查看器构造历史 reader，不构造 execution runtime；身份切换通过 key 重建并 abort。候选缺口：mergeContentFragments 在跨块拼接时丢弃未完成 text/serialized 标记；后端 transcript_paging 的 \_atomic_fragment 和 \_with_content_fragment 能产生相邻部分块与完整块。需实验判定，不修改后端。

- [x] 以真实分页形状复现跨块合并丢失分片标记。
- [x] 最小修复并验证后续缺失前缀到达可完整收敛。
- [x] 检查历史窗口及完整复制相关回归，记录评审范围与结果。

§213 结果：真实分页结构的最小复现修正前失败，尚缺前缀却合并为 1 条；该分支随后删除 text/serialized 标记，满足 isCompleteHistoryMessage，确认为分片完整性缺陷。修复在跨块合并前拒绝尚有 text_start/serialized_start 的片段，先补齐单块，不新增消息协议或兼容层。测试验证未完成的两个片段均不完整；前缀到达后收敛为包含 hello world 与 next block 的完整消息。文本/序列化两类定点 2 项通过（/tmp/qwenpaw-213-fragments.log）。

影响边界：新版 history.ts 和原版 sessionApi/index.ts 均调用同一函数；原版没有另改代码。历史窗口、完整复制、实时收敛三个文件 47 项通过（/tmp/qwenpaw-213-after.log，在补充序列化参数前）；原版相关分片/部分页等筛选 11 项通过、79 未选中（/tmp/qwenpaw-213-legacy.log）。最终修改文件 ESLint 与 diff check 通过，测试文件 scoped Prettier 已运行。反证检查：完整块原本可正常合并，本次继续通过；不把两个完整块的合并禁用，只保留真实缺口。未声称真实浏览器超大历史或所有评审面已完成；当前工作树审查仍在进行，固定提交评审及最终报告尚未交付。

## 214. 跨页完整复制的用户结果验证

- [x] 扩展已有分片复制用例，覆盖部分首块与完整后续块分三页到达，断言全文。
- [x] 验证缺失前缀时拒绝不完整复制，保留原记录不变。
- [x] 定点回归并记录结果；不将适配器测试冒充浏览器超大历史验收。

§214 结果：扩展既有 fully joined text fragment 用例为有/无后续完整块两个场景。三页场景依次返回后续块、首块尾部、用户请求+首块前缀，readCompleteCopyText 最终返回 answer\n\nfollowing block，而不是省略前缀的结果。另在末页仍缺前缀时确认拒绝 Complete message is unavailable，调用方 row 序列化前后相同。完整复制文件 7 项通过（/tmp/qwenpaw-214-final.log），ESLint/Prettier/diff check 通过。本轮无产品代码追加；以面向复制结果的证据补齐 §213 修复，不将适配器测试扩张为实际超大消息浏览器验收。

## 215. 原版执行期间的反向切换验收

静态审查 execution/creation/stream/conversation 路径未新增 confirmed finding；不以静态检查宣称恢复全覆盖。补齐 §209 未验证的原版运行→新版拦截。

- [x] 独立验收会话原版发送一次只等待、不读写文件的任务。
- [x] 执行中点击使用新版必须拦截，停止并核对 idle 后允许切换。
- [x] 恢复原会话/新版偏好，记录真实证据与限制。

§215 实测：新建 default 原版验收会话 LOCAL-ID-015，发送一次仅要求等待的任务。生成中点击使用新版，被提示“执行中不能切换对话版本。”，页面保持原版且停止生成按钮仍在。随后停止，原版显示已取消；再点击使用新版成功，同一 canonical 历史显示用户正文和本轮已取消。只读 API 核对 status=idle，messages 共 2 条（user/reasoning），user 仅 1 条，turn_state 均 canceled。此次在思考阶段停止，工具未实际执行，不声称工具执行期停止验收。恢复 Skills(2) 新版，等待实际历史正文可见、输入为空，保留验收会话。无代码变更，不重复运行既有门禁单测。FC16 双向执行拦截现有真实证据，但归档等剩余条件未完成，不关闭整项。

## 216. 归档验收会话的实际深链读取

插件 displayData/RegisteredContent 使用 detached clone，公开发送绑定校验 Agent/canonical chat，工具控件独立 owner；本轮静态审查未新增确定缺陷，不等同插件整项完成。归档样本只使用 §215 自建会话 LOCAL-ID-015，先读取确认 idle/未归档，再通过现有接口临时归档，结束恢复。

- [x] 核对并临时归档自建验收会话。
- [x] 新版深链读取归档历史，空闲切换原版并返回。
- [x] 恢复未归档状态、原会话及新版偏好，记录证据。

§216 结果：首次把 GET /chats/{id} 当成 ChatSpec 读取，实际是历史结构，KeyError 后未执行任何归档写入；改用源码定义的 /chats/resolve 获得元数据，确认未归档和 idle 后才归档。归档返回 canonical id 与 runtime session_id=LOCAL-ID-016，archived=true。新版深链实际显示原用户正文和取消状态，此时输入区仍为局部加载提示，历史可读未被阻塞；未采集精确首屏时间，不计 FC31 性能通过。归档状态下空闲切原版，待附件输入控件出现后确认同一历史与已取消；原版标题 New Chat、新版标题门禁验收测试，登记显示差异，未定其根因或回归归属。再切新版恢复正确标题和历史。

随后 /unarchive 返回 archived=false、archived_at=null，已恢复测试数据初始状态。原 Skills(2) 新版历史和空输入恢复，未额外发送请求。FC16 按原验收条目闭合：新建及外部后端 canonical 深链见 §197，跨 Agent 见 §197/206，归档见本节，404/错误/过期回调/预加载不提前挂载/发送互斥见 §208 的 73 项已通过记录，双向执行拦截见 §209/215，空闲切换及偏好持久见 §208。FC16 标通过，不扩张为 FC17 网络恢复全矩阵、FC24 原版标题或 FC31 性能通过。此次未改代码，不重复运行已有同版本路由回归。

## 217. 浏览器断网与恢复验收

- [x] 独立会话执行只等待任务，记录断网前身份。
- [ ] 浏览器临时 offline 后恢复 online，观察历史保留/未确认反馈及手动恢复，不再次发送。
- [x] 核对终态、用户消息数量，恢复网络与原会话；只记录真实观察，不声称全部异常矩阵。

§217 实验结果：独立 default 会话 LOCAL-ID-017 仅发送一次等待任务。CDP Network.emulateNetworkConditions offline=true 后 navigator.onLine=false，但既有执行仍更新，点击页面刷新也未观察到读取错误；未取得该 SSE/历史请求真实失败证据，故本实验不成立为断线恢复验收，不声称客户端漏报。已恢复 offline=false（online=true），未启用其他限速或请求阻断。最终 NETWORK-TEST-DONE 可见，随后停止按钮消失，工具已观察 20.2 s、整轮服务端耗时 40.0 s。只读 API status=idle、历史 6 条/user 1 条/turn_state completed，未重复提交。原 Skills(2) 历史和空输入已恢复。下一步需确认能对实际跨源 transport 请求生效的故障注入，不能继续仅切换 navigator 状态重复此试验。FC17 仍未通过。

## 218. 一次性响应流失败注入

§217 已排除仅依赖浏览器 online 标志的实验方法。本轮仅在验收页面临时包装一次 /console/chat 的真实响应流：收到真实响应及首个数据块后，使读取报错并取消该 reader；不伪造后端结果，不修改服务或持久消息。包装匹配后立即恢复 fetch，恢复请求不注入。

- [x] 在独立验收会话发起一次等待任务，确认注入触发并出现未确认反馈。
- [x] 使用页面恢复操作，核对历史和最终用户消息数量，无二次发送。
- [x] 清理临时包装/标记，恢复原会话并登记实验范围。

§218 结果：canonical LOCAL-ID-018，真实响应首块已接收后注入 reader error，标记 fired=true/chunks=1/cancelled=true，fetch 在匹配时已恢复，未拦截恢复请求。页面显示注入错误及“执行结果尚未确认，请查看历史或恢复连接。”，保留用户消息、禁用发送。点击恢复连接后出现执行中工具与停止按钮，未再次点击发送。最终 STREAM-TEST-DONE、停止按钮消失；整页刷新后同一历史与最终回复保留，输入仍加载时正文已可读。后端只读核对 idle，user=1、plugin_call=1、plugin_call_output=1、turn_state=completed，未重复提交/工具调用。

清理：恢复原 fetch，删除 **fault218/**restore218，浏览器确认两个标记 false、online=true；刷新验证后恢复 Skills(2) 历史。无后端/产品代码修改。该证据属于真实服务端执行+客户端流读取失败注入，不是物理网络断开或服务端断电，§217 的失败实验不被覆盖成成功。FC17 的断流恢复分支现有实际证据，忙碌 steer 等其他项仍须独立闭合。

## 219. 运行中 steer 与回执实测

- [x] 独立会话发起只等待任务，在运行中追加不要求工具的说明。
- [x] 检查回执及最终历史归属，主请求不重复提交，工具只调用一次。
- [x] 刷新验证记录，恢复原会话与空输入，登记真实结果。

§219 实测：独立 default 会话 LOCAL-ID-019，主请求一次，运行中追加一次“最终回复加 RECEIVED”。先显示已接收回执；工具执行中整页刷新，追加内容和待应用状态恢复，未再次点击发送。首次等待精确回复的工具超时，未据此重启/重发；下一次读取实际页面已是终态且有 STEER-TEST-DONE RECEIVED。最终刷新后追加文本只出现 1 次，回执面板为 0，展示为追加输入。API 核对 idle，只有一个主 user 与一个 input_kind=steer user，两者属于同一 turn_id；回执 status=applied/revision=2，user_message_id 对应落盘消息，plugin_call 仅 1。最终原 Skills(2) 历史及空输入已恢复。

FC17 收尾：当前执行/steer runtime 与 execution/stream transport 四文件 32 项通过（/tmp/qwenpaw-219-execution.log），覆盖输入/身份冻结、准备取消、并发发送拒绝、未知请求不会因 idle 自动重发、HTTP 不确定分类、停止等待派发、销毁不发 stop、旧回执与 revision 收敛、存储不可用降级、SSE 分块与回放溢出。结合 §209–210 实际停止/刷新恢复、§218 响应流失败及手动恢复、§219 忙碌追加/回执刷新与最终归属，按原“现有后端保证内”的 FC17 标通过。此结论不扩大为物理断网/服务端重启必然恢复，也不改变 B08/B09 等独立能力限制或 FC31 首屏性能门槛。本轮无产品代码修改。

## 220. 历史失败时保持正文可读

静态反证：\_read_history_page 对大型 legacy snapshot 使用 \_legacy_needs_page 并等待投影，再读取有界页；标准 workspace 注册 transcript_store/session 依赖，不能仅凭无 store fallback 推断生产长历史无界。未修改后端或新增未经证实的限制。

- [x] 当前已有会话一次性注入 messages 读取失败，确认已有正文保留。
- [x] 重试恢复，核对没有重复正文或发送请求。
- [x] 清理临时注入，记录 FC18 证据及仍未完成场景。

§220 浏览器证据：Skills(2) 原 10 个 article，一次性 messages fetch 抛错确实触发（fired=true），页面显示“会话加载失败，请重试。”，10 个正文卡片仍在。再点刷新，等待 ready 时才挂载的后台任务按钮可见，错误消失，article 仍 10，草稿空。没有发送执行请求。fetch 已恢复且 **historyFault220/**restore220 均删除。

FC18 收尾：历史窗口/用户目录 runtime、导航投影及目录组件四文件 30 项通过（/tmp/qwenpaw-220-history.log）；实际页的旧历史中定位 live 用户、canonical anchor、淘汰后加载较新与返回最新、避免迟到滚动覆盖新手势、稳定锚点释放观察器等 5 项定点通过（49 未选中，/tmp/qwenpaw-220-page.log）。结合 §150 的 16 轮真实跨三页淘汰/恢复、§213 分片完整性修复、§214 完整复制结果与本轮失败保留，按原服务端分页/有界窗口/导航/锚点/快照收敛范围标 FC18 通过。大型内容的真实浏览器耗时仍属于 FC31 未完成性能矩阵，不由正确性测试替代。无新增产品代码。

## 221. 恢复限流替代模型入口

对照 main Chat responseParser 与 rateLimitBanner、后端 console/channel.py 的 ModelQuotaExceededException：真实 rate_limited 事件包含 alternatives。新版 liveProjection 只转发未保留，页面无对应入口，确认 FC21 功能遗漏。仅新增新版组件，保留原版；Agent 设置写入需显式点击并使用 scope/admission，不自动重发。

- [x] 核心快照保留限流事件，新提交清理旧事件，重连不伪造历史消息。
- [x] 新版显示限流提示/最多三个候选/关闭与切换反馈，绑定 Agent 并释放设置门禁。
- [x] 扩展既有页面/核心测试验证事件接线与写入作用域，运行相关检查。

§221 实现与验证：liveProjection 保留克隆的 rate_limited 控制事件，不写入历史正文；新提交清理，重连保留，过期连接不能覆盖。独立 ConversationRateLimit 按需加载，最多三个合法候选；显式选择调用 Agent 作用域 setActiveLlm，失败保留提示，成功展示模型名称，关闭可隐藏。设置请求整个生命周期持有 agent-settings 门禁，卸载后不向新页面发出 model-switched，不自动重发。

验证：既有页面 SSE 接线、核心事件与设置选择定点 3 项通过（72 未选中，/tmp/qwenpaw-221-tests.log）；补充未决请求卸载/冻结行为后，核心投影与既有设置测试文件共 33 项通过（/tmp/qwenpaw-221-core.log）。应用 TypeScript 与本次七个相关文件 ESLint 均通过；未运行 build。测试使用替代模型 API mock，未实际修改用户模型。FC21 的本项遗漏已修复，尚不以此单项代替整个功能矩阵验收。

用户强调的首屏优先级保持：已有对话首先展示历史正文，输入区、模型配置、插件面板不作为其前置条件。本次限流组件只在收到对应事件后懒加载；刷新 ≤1 秒仍未通过，不更新 FC31 为完成。

## 222. 插件懒加载不能遮住已取得的历史正文

待判假设：ConversationPluginSurface 只有错误边界，合法插件注册的 React.lazy 组件可能向页面外层 Suspense 传播，阻塞正文。范围是公开插件契约与首屏历史优先要求，不声称当前已安装插件已出现生产故障。

- [x] 通过既有插件注册入口构造可控加载，验证页头与正文替换的挂起影响。
- [x] 若复现，仅在新版插件表面增加局部加载隔离；正文替换加载期间使用原正文，保持插件加载后替换语义。
- [x] 验证加载完成/卸载恢复与已有插件异常行为，记录测试证据。

§222 裁决与实现：通过 chatExtensions.setScalar 注册 React.lazy 页头/response.render 两种合法扩展，修复前均触发外层 Whole page loading、隐藏已取得正文（2 项失败，/tmp/qwenpaw-222-before.log）。这是公开扩展契约下可复现的历史展示缺陷，并非当前某个已安装插件故障的声明。新版 ConversationPluginSurface 增加局部 Suspense，复用已有正文/标题 fallback，附加表面为空；保留错误审计与重新注册恢复。未修改共享旧版 PluginSlotBoundary。

验证：既有插件测试整文件 18 项通过（/tmp/qwenpaw-222-after.log），涵盖懒加载等待、完成替换、卸载恢复、正文不变及原错误隔离。实际 ChatNext 组件的页头挂起、状态请求未决两种离开场景、限流接线共 4 项通过（40 未选中，/tmp/qwenpaw-222-page-final.log）。首次单独选中状态未决测试时，Vite 冷模块尚未导入导致默认 1 秒查询超时；调整为先明确等待模块导入，仍不完成状态请求再断言正文。该修改只保证行为测试与执行状态解耦，不作为秒开性能证明。相关三文件 ESLint 与应用 TypeScript 检查通过（/tmp/qwenpaw-222-lint.log、/tmp/qwenpaw-222-types.log）。FC31 仍未通过，本轮不更改浏览器时延结论。

## 223. FC21 使用量、上下文与反馈验收

- [x] 对照原矩阵核对上下文/缓存/模型回退/媒体省略/限流/内容过滤及快捷入口。
- [x] 实际浏览器读取两个已有会话并与后端历史元数据核对，恢复原页面。
- [x] 运行核心使用量收敛与页面/只读查看器反馈回归，登记未覆盖范围。

真实浏览器：Skills(2) 显示上下文 561 / 991.8K、561 tokens、估算、输入 50、输出 511、缓存 49%（10.9K/22.2K）；追加指令验收会话显示上下文 574 / 991.8K、22.8K tokens、qwen3.8-max-0902、输入 22.3K、输出 472、缓存 95%（21.1K/22.3K）。分别直接读取 default scope 的 messages?limit=5&include_app_owned=false，得到 total_tokens=561/22772，context estimated_tokens=561/574、max_input_length=991808、session_cache_hit_rate=49.0488/94.7085，与 UI 格式化结果一致。两个上下文面板均显示压缩、新对话按钮。未点击有副作用命令，未改设置或发送执行；最后回到 Skills(2)、空草稿、工具面板折叠。

自动回归：ChatNext/Timeline/ExecutionViewer 中历史使用量、压缩与新对话正确 scope 且保留草稿、实际发现 running 时拒绝上下文命令（不转 steer）、模型回退/媒体提示不伪造消息、限流入口、assistant 标题过滤且保留用户文本，共 16 项通过（78 未选中，/tmp/qwenpaw-223-feedback.log）。runtime 的历史使用量恢复、尾随使用量、旧历史不能覆盖、context_reset、replay 边界与旧连接隔离共 3 项通过（31 未选中，/tmp/qwenpaw-223-usage.log）。限流设置写入作用域/失败/卸载门禁证据见 §221。

按 FC21 原定前端指标与反馈契约标记通过。证据范围：真实历史数值与两个会话展示、既有接口形状下的前端行为测试；未人为耗尽真实模型额度或制造供应商故障。实际非空压缩及 /new 后续记忆行为仍属 FC06，不因入口测试而关闭；浏览器性能 FC31 同样未关闭。本轮无产品代码改动。

## 224. 真实上下文与插件模式验收前置核对

- [x] 只读核对当前 Agent 压缩配置及真实命令语义。
- [x] 核对当前可用模式来源，不把内置模式执行当作第三方模式验证。
- [x] 登记不能由当前数据证明的分支，保持相关矩阵未通过。

localhost:8004 /workspace/running-config（X-Agent-Id: default）实际返回 scroll、context_compact_config.enabled=true、compact_threshold_ratio=0.8、reserve_threshold_ratio=0.1；结合 §223 实际 991808 token 窗口与约 561/574 token 上下文，已有测试记录远未达到保留预算。command_handler.\_forced_context_config 只移除触发阈值，不移除 reserve；因此不能通过重复 /compact 获取真实归档证据，不为验收向共享 Agent 填充巨量输入或改变全局配置。

\_process_new 的非空分支会调用共享 memory_manager.submit_auto_memory，再持久化/清空上下文；专用 Agent 的前置授权仍待用户答复（§198），本轮未执行该分支。此为验收数据隔离需要，不是已确认后端故障，也不是必须修改后端代码的结论。FC06 保持未通过。

/api/loops 现有实际结果只有 default、mission、goal，三者 source 均为 builtin。不能把执行 mission/goal 称为插件自定义模式端到端验证，故本轮未制造重复执行。前端公开扩展与动态模式准备的既有行为证据保留，FC02 的真实插件模式缺口仍在。未修改模型、Agent、后端配置或持久消息。

## 225. 浅色与深色主题实页核对

- [x] 记录原主题选择，实际切换深色/浅色并观察消息、引用与输入区。
- [x] 核对正文数量、草稿和横向溢出，恢复原偏好。
- [x] 保留未验证的设备/焦点/语言范围，不扩大结论。

Skills(2) 当前真实页面：原主题菜单 aria-current=true 位于“跟随系统”。切换深色后 html.className=dark-mode，截图中正文、时间、引用胶囊、页头、上下文/Loop/模型/附件控件、语音和禁用发送按钮可读；切换浅色后 className 为空且同一批控件正常。两次 DOM article 均为 10、输入为空，documentElement.scrollWidth 未超过 clientWidth。最后恢复“跟随系统”，重新打开菜单确认 aria-current=true，再关闭菜单。首次在菜单自动关闭后查询选项出现 selector timeout，未将该超时当成恢复失败或重复写入；重开读取确认完成。

本轮没有提交消息、修改模型/审批/目录或后端设置，没有产品代码变更，因此未重复跑单测。证据只覆盖当前视口下两种主题及原偏好恢复，不证明 WCAG 对比度、所有组件、真实触屏/软键盘、200% 浏览器缩放或完整焦点路径；FC24 仍待完整验收，FC31 不变。

## 226. 分叉未确认错误的语言与重试语义

待判：createConversationFork 的不确定 POST 提示写死中文，MessageActions 原样显示，违反 FC24 中英界面要求。反证检查：界面未按错误语义翻译；仅改普通失败文案不足以表达“可能已创建、不可自动重复”。按当前未提交工作树评审，不声称固定 TARGET_SHA 或整体评审完成。

- [x] 使用真实分叉控制器 + 消息操作组件复现英文界面的提示语言错误。
- [x] 保留控制器不重发约束，以错误语义在展示层翻译，不增加首屏重型依赖。
- [x] 验证中英语言切换、结果未知重试、正文保留，更新现有测试并检查。

§226 结果：现有 ConversationTimeline 测试接入真实 createConversationFork，mock 现有 forkCapability 成功与 forkChat 丢失响应。修复前英文断言实际收到中文（/tmp/qwenpaw-226-before.log），明确为宿主生成提示的国际化遗漏。控制器现以 code=fork_result_unknown 保留结果未确认语义及原 cause；MessageActions 保存错误语义，在渲染时使用中英 chat.forkResultUnknown，因此切换语言无需重发请求即可更新提示。没有向消息渲染链新增运行时模块依赖，没有改变持久化、POST 重试策略或后端接口。

既有创建/分叉与消息列表两文件 20 项通过（/tmp/qwenpaw-226-after.log），包括未知结果下再次确认仍只有一次 forkChat、原正文保留、英文转中文即时显示，以及原先的 capability 重试、迟到创建/离开保护。四文件 ESLint 与应用 TypeScript 检查通过（/tmp/qwenpaw-226-lint.log、/tmp/qwenpaw-226-types.log）。本轮未实际创建或修改用户分叉记录；该行为证据使用现有 API 形状模拟响应丢失。FC24 及完整工作树评审保持未完成。

## 227. 本地上传文件的大小元数据保留

已确认契约对照：main 使用的 SDK Request/Builder.tsx 写入 file_size=file.size；新版 importUploaded 保留 size，但 add(File) 未保存该字段，capture 无法输出 file_size。已有 ConversationRequestCards 将它传给 Files 卡片的 size；属于 FC10 迁移遗漏，不涉及新后端字段。

- [x] 扩展既有附件行为测试，以多字节文本验证发送字节数，而非字符数。
- [x] add(File) 保存浏览器 File.size，保持既有图片/音频/视频协议不变。
- [x] 核对真实页面提交接线与已注册文件卡片消费者，验证相关回归。

§227 显示端补充：SDK Attachments/FileList/FileListCard.tsx 根据 size 显示文件大小，新版默认 MessageContent 的 figcaption 只有名称/下载。补齐默认文件大小显示（使用原有 file_size，不猜测缺失值）；仅接受非负安全整数字节，0 显示 0 B，KB/MB 等按 1024 换算。扩展现有媒体测试覆盖有效/缺失/非法大小。

- [x] 默认文件显示保留大小，未知值不伪造；运行媒体回归。

§227 验证：原附件回归增加多字节文件后，修复前缺少 file_size=6 而失败（/tmp/qwenpaw-227-before.log）。add 保存 File.size 后，附件 owner 四项通过（/tmp/qwenpaw-227-owner.log）；实际 ChatNext 提交流与现有 Files 插件卡片消费定点两项通过（60 未选中，/tmp/qwenpaw-227-integration.log），确认请求携带 file_size 且迟到新增附件不被前次提交清掉。

默认 MessageContent 的原显示测试在 0/2048/1536 字节三例失败（/tmp/qwenpaw-227-display-before.log）；新增局部轻量格式化，不引入 SDK/新依赖，按当前界面语言格式化数值。显示与既有媒体 URL/失败重试/下载定点十项通过（35 未选中，/tmp/qwenpaw-227-display-after.log）。五个相关文件 ESLint 通过（/tmp/qwenpaw-227-lint.log、/tmp/qwenpaw-227-display-lint.log）。无真实文件上传、后台文件写入或后端修改；未运行 build。FC10 的完整真实上传验收仍未完成，不以本轮元数据修复代替。

## 228. 附件元数据变更后的历史首读隔离

当前路径核对：ConversationRoute 的 NextRouteContent 在身份 resolve 期间预加载 index/ActiveConversation；activation.start 并行读取历史与执行状态，read 的发布独立，不把 Promise.all 完成作为正文展示门槛。未发现需要追加启动换序的证据，不重做 §187/207 已撤回的无稳定收益试验。

- [x] 扩展已有 firstHistory 单例，覆盖文件历史在编辑器、富渲染和状态请求未完成时可读。
- [x] 验证下载、完整复制、旧工具模块仍按操作加载，无提前提交。
- [x] 保持 FC31 性能实测未通过，不把行为测试耗时当浏览器首屏时间。

§228 结果：扩展原 firstHistory 单例而非新增独立实现，加入真实协议形状的用户文件记录。控制显示模块、编辑器模块、Markdown、数学/代码增强、执行状态请求的独立门槛；在编辑器/状态/富渲染尚未完成时确认正文及 report.txt / 2 KB 已可见，同时下载/完整复制/旧工具/输入历史模块未提前请求，未准备好时插件提交被拒绝。原模块失败降级、离开后迟到输入历史不覆盖新页面仍通过。最终 1 项复合行为测试通过（/tmp/qwenpaw-228-history-final.log）。只修改已有测试，未改变产品加载策略、后端或页面偏好；本测试运行时间不作为 FC31 首屏性能证据。

## 229. 本地小文本附件真实上传与发送

使用 artifacts/acceptance/conversation/attachment-229.txt 自建无敏感内容 fixture，在独立新会话通过现有页面上传，发送仅要求读取该附件并回显标记的验收输入。仅测试现有上传接口，不改 backend/模型/Agent 配置；不读取上传用户现有文件。

- [x] 实际文件选择与 ready 状态，确认文件名保留。
- [x] 发送一次，核对附件正文/大小、回复与执行终态。
- [x] 刷新核对历史与后端消息元数据，恢复原页面，保留专用测试记录。

§229 真实结果：通过 filechooser 选择 96 字节的自建 attachment-229.txt，页面显示“已上传”；只点击发送一次，创建 default Agent 专用 canonical chat LOCAL-ID-005。用户卡片显示文件名与 96 B；执行一次 read_file 后回复 QWENPAW_ATTACHMENT_229，并正确识别“你好。”。待停止按钮消失才继续，未依据文本先出现就判断执行完成。

点击已发送文件链接，只读预览显示 fixture 三行原文，无额外提交；关闭后刷新，原请求/文件链接/96 B/回复仍完整存在，输入为空。后端只读核对：messages 中 user_count=1，file_size=96，file_name=attachment-229.txt，plugin_call/read_file 与 plugin_call_output/read_file 各一条，全部六条消息 completed，/status 返回 idle。最初只筛 function_call 未匹配；补查真实 plugin_call 类型后确认次数，没有据空数组误判“未调用工具”。最后回到原 Skills(2)，专用会话与自建 fixture 保留，不删除后台媒体或用户数据。

证据范围：本地文本文件选择→上传→发送→Agent 读取→只读预览→刷新恢复与持久元数据已通过；本轮没有新增产品代码，不重复相关单测。真实多附件、上传失败/取消、拖拽/粘贴及模型多模态组合尚未完整验证，FC10 不整体关闭；截图中默认下载按钮仍是原生外观，与其他控件视觉不一致，记录为 FC24 待收口项。未修改 backend/config，未运行 build，FC31 不变。

## 230. 文件卡片下载按钮主题适配

§229 实页截图确认默认文件下载按钮使用浏览器原生边框，且与 96 B 文本挤在一起。此处是新版已有文件卡片，不改旧版或全局样式。使用当前已依赖的 antd Button，与主题/字号设置一致；figcaption 局部 flex wrap + gap 保留长文件名换行。

- [x] 替换下载按钮，保留 pending/disabled/取消错误处理与下载安全边界。
- [x] 运行已有媒体下载回归并核对真实文件卡片浅色/深色显示。
- [x] 恢复原页面和主题偏好，登记范围。

§230 结果：下载控件改用现有 antd Button，保留原下载回调、disabled 与 aria-busy；文件说明局部增加 6 px 间距与换行。既有媒体定点回归 9 项通过、36 项未选中（/tmp/qwenpaw-230-media.log），MessageContent.tsx 定点 ESLint 通过。真实附件会话浅色/深色均核对，按钮圆角 6 px、当前主题高度 32 px，文字和背景随主题变化，当前视口文件说明无水平溢出。主题恢复跟随系统，原 Skills (2) 页面已恢复且历史可读、输入为空。未实际下载至用户下载目录、未发送新请求、未修改后端；不据此关闭 FC24 全设备矩阵或 FC31。

## 231. 历史与状态并发的定点对照

待判假设：同一开发环境中，启动时并发状态核对可能明显拖慢历史读取。反证：历史单独请求与并行请求差异很小，或慢样本由其他阶段产生。只读实验，不改后端、加载顺序或用户配置。

- [x] 核对当前实际调用：路由身份 resolve 后挂载；index/ActiveConversation 在身份解析期间预加载；activation 历史与状态并行，历史发布独立。
- [x] 对同一 default / Skills (2) 会话做六组交替顺序对照，保留原始时间证据。
- [x] 核对浏览器刷新，记录测量能力与证据边界，不冒充首绘达标。

证据：artifacts/acceptance/conversation/history-status-231.json。全部 GET 200，历史响应恒为 15071 bytes。单独历史耗时 105.4/27.5/26.9/24.8/24.4/29.6 ms；并行历史 37.8/34.2/32.8/27.3/30.9/31.4 ms，状态 5.4–7.7 ms。本轮未复现 B11 秒级接口延迟，不支持为了秒开而改为先历史后状态；不以短时间暖请求推翻此前慢样本或推断生产稳定性。

浏览器随后刷新 Skills (2)，正文与输入区可见，原页面保留。navigation responseEnd=129 ms、DOMContentLoaded=290.9 ms；index/ActiveConversation 在 315.7 ms 开始、329.5/332.7 ms 结束。资源记录未包含目标 history/resolve 请求，不能拼成完整时间线。尝试通过 CDP 新文档脚本观测首绘时，该方法不受支持，未安装探针；只读 DOM evaluate 不暴露 performance，改用 Runtime.evaluate 读取已有性能记录，没有修改页面状态。没有拿到可靠的正文首次绘制时间，本次不计入 FC31 完整样本，不声明首读秒开。无产品代码改动，不重复运行已有单测。下一步需要用可用的 Network 事件与真实正文可见信号建立同一导航的时间线，而非继续凭接口耗时调整顺序。

## 232. 浏览器历史可读时间上界

§231 工具不支持新文档脚本，改用实际 reload 后立即通过 Runtime.evaluate 执行有超时的 requestAnimationFrame 检查。以 navigation time origin 为起点，检查预期历史 assistant 正文的非零矩形、与视口垂直相交、display/visibility；随后两个动画帧记录 performance.now。该值是确认可读的时间上界，不是精确首绘时间；大于阈值不能反推正文在阈值前一定不可见。小于阈值仅证明该次暖刷新样本，不代表冷启动或全矩阵。

- [x] 使用真实历史正文锚点，不以标题或骨架判成功。
- [x] 采集五次刷新，保留每次探针接入与可读上界。
- [x] 保留原页面、空输入，确认设置最终加载完毕；不留下全局探针或后台任务。

结果：历史可读上界分别 1077.1、748.3、690.9、975.5、908.8 ms；探针接入分别 307.7、172.6、127.7、262.6、272.6 ms。四个样本证明在 1 秒内可读，一个样本未证明达标。所有样本均 10 个 article；初步 882.9 ms 样本未检查视口相交，明确排除。最后一次 AX 状态显示历史正文已完整出现，而模式仍在核对、模型仍显示“选择模型”，提供历史不等待次要设置的实际证据；随后模型按钮恢复，输入为空。

原始数据：artifacts/acceptance/conversation/history-refresh-232.json。未禁用缓存，未宣称完全冷启动，未运行 build，未改产品代码。没有重复测试请求或发送模型输入。本轮不关闭 FC31；后续需补不同历史体量与真正冷资源条件的完整矩阵，且保留此前慢样本。

## 233. 长文本转附件真实闭环

使用自建文本，不读取用户已有文件；新建专用会话，仅发送一次验收请求。覆盖此前 §212 已验证取消/按文本插入但缺少的“作为附件”真实上传与提交路径。

- [x] 粘贴 13056 字符（含中文），对话框显示准确字符数，选择“作为附件”后显示已上传。
- [x] 发送一次仅要求读取附件首尾标记的请求，待执行完成。
- [x] 刷新核对历史、持久消息数量与文件字节，恢复原页面。

真实结果：生成 prompt-1796967231260.txt，UTF-8 大小 28056 bytes，消息卡片显示 27.4 KB。专用 canonical chat LOCAL-ID-020，模型通过一次 execute_shell_command 调用仅读取上传文件字节数、行数、首尾行，回复 BEGIN_QWENPAW_LONG_PASTE_233 / END_QWENPAW_LONG_PASTE_233。停止按钮消失后刷新，文件名、大小、首尾回复完整，输入为空。后端只读检查：user=1、file=1、plugin_call=1，file_size=28056，六条消息均 completed，status=idle。

独立 GET 文件预览原始字节与本地重建源文本完全相同，SHA-256 b96447eafa2be2d4435f41699b0120a6764663a149ba051bc4ac40c33d607ed8；没有只凭模型自报“通过”判定成功。原始验收摘要见 artifacts/acceptance/conversation/long-paste-233.json。回到 Skills (2)，输入为空；专用验收会话及后台上传文件保留。无产品或后端代码变更，无配置变更，未运行 build。

该轮补齐 FC08 长文本“转附件→上传→发送→刷新”实际证据；不把这条路径扩充为原生 IME、所有光标行为、多附件失败恢复或全 FC08 自动通过。FC31 不变。

## 234. 历史收敛身份隔离回归

本轮核对当前未提交工作树的 historyWindow / conversation / reconcile 路径，不宣称精确提交的完整正式评审完成。用户可见不变量：迟到读取不得覆盖新窗口；部分历史不得抹掉未确认实时输出；跨 Agent/chat/turn 的同 ID 或同文本不得误合并。historyWindow 请求 controller 与导航 intent 分别控制读取和跳转；runtime 用 live 快照引用与终态约束替换；正文身份匹配不依赖文本。

- [x] 扩展现有收敛测试，明确同 ID/同文本跨 Agent、跨执行轮次不合并。
- [x] 定点运行历史窗口、实时收敛与正在执行时历史迟到的回归。
- [x] 记录结果及评审范围，避免以局部通过代表全工作树评审完成。

§234 结果：扩展 liveProjection.test.ts 中既有 history reconciliation 用例，加入不同 Agent 的同 chat/id/text，以及同 scope 不同 turn_id/turn_seq 的同 id/text；均保留两条记录且实时记录仍属 unconfirmed。原同 chat 隔离、缺失身份不按文本去重、部分页不确认、完整历史确认保持可见 key 的断言保留。未发现需据此修改产品逻辑的证据。

定点历史窗口/收敛/流中迟到历史测试 15 项通过、37 未选中（/tmp/qwenpaw-234-reconciliation.log）；将不同轮次 fixture 明确设为 turn_seq 1/2 后，最终收敛两项通过、23 未选中（/tmp/qwenpaw-234-identity.log）。本轮没有重跑无关全套或 build，没有提交。该证据只覆盖列明的身份与并发窗口；未提交工作树的完整评审仍未完成，不生成 APPROVE 或伪造 TARGET_SHA。

## 235. 新版响应式布局实测

- [x] 同一 Skills (2) fixture 在 390×844、768×1024、1440×900 检查实际截图与 DOM 几何。
- [x] 390 宽度展开/收起聊天工具，430×360 短视口实际滚动到输入区和发送按钮。
- [x] 恢复默认视口、原会话和空输入，记录证据限制。

三档常规宽度 root scrollWidth 均等于 clientWidth，无页面水平溢出。390 宽度所有十个 article clientWidth/scrollWidth 均为 310 px，输入区 284×48 px，工具面板展开后模型/模式/审批/附件可见。768 输入区 654×48 px。1440 截图正文、完整工具栏和输入区可见；响应断点会触发侧栏动画，因此不把动画中的输入区横坐标作为稳定布局值。

430×360 初始输入区在视口下方，但 page 为可滚动容器（clientHeight=312、scrollHeight=480），历史区仍保留 120 px；真实滚轮向下后编辑区 top=238.85、bottom=286.85，截图中语音与发送按钮可见。没有把“初始不在屏内”误报为不可达。最终 viewport.reset 恢复 723×881，输入为空、没有横向溢出、工具折叠状态已恢复。未发送消息、未改产品代码或配置，不需为无代码变更重复单测。

数据见 artifacts/acceptance/conversation/responsive-235.json；截图已在本次工具输出中逐档检查，未导出本地截图文件，因此不声称满足正式评审截图归档要求。本轮是浏览器 viewport 验收，不代表真实手机触摸、软键盘或安全区域验证，FC24 完整矩阵与 FC31 仍未关闭。

## 236. 多附件部分失败、重选重试与提交

- [x] 两个自建文件同时选择，仅对 attachment-236.txt 首次上传在客户端注入失败，成功项保留且发送禁用。
- [x] 移除失败项、重选同一文件完成重试，成功项不重复上传；恢复原 fetch 并删除注入状态。
- [x] 两个附件一次提交，执行完成后刷新，核对持久消息并恢复原页面。

真实结果：文件选择器支持 multiple。attachment-229.txt 已上传，attachment-236.txt 显示上传失败和验收错误，发送禁用。当前 UI 没有独立重试按钮，本次使用移除并重选的现有恢复路径；记录为“重选重试”，不描述为原地按钮重试。尝试序列为 229、236（网络前注入失败）、236；未重新上传成功的 229。上传就绪后恢复 window.fetch、删除临时状态，再发送一次模型请求。

专用 chat LOCAL-ID-021：一条用户消息包含两个文件，分别 96/68 bytes，执行两次 read_file 后返回各自 Marker。停止按钮消失后刷新，两个文件名、大小和两条标记回复都保留，输入为空。后端只读结果与原始记录见 artifacts/acceptance/conversation/multi-attachment-236.json；最后回到 Skills (2)。测试文件与专用会话保留，不删除后台媒体。未改产品/后端配置或代码，未运行 build。

本轮补齐 FC10 多文本附件及部分失败后的重选恢复证据；不代表在途取消、拖拽/剪贴板文件或图像/音频/视频多模态矩阵全部验证，也不关闭 FC31。

## 237. 在途上传取消与切换占用释放

- [x] 从真实文件选择入口创建可控上传等待，点击切回原版被本地在途操作阻止。
- [x] 移除附件触发 AbortSignal，随后故意返回迟到成功响应，附件不复活。
- [x] 移除后可切原版，再切新版；恢复原页面与偏好，清除所有注入。

浏览器对 attachment-236.txt 的一次上传进行网络前拦截，保留 Promise，特意不因 abort 自动 reject，用于验证比普通 fetch 取消更不利的迟到完成场景。上传中页面显示文件状态，切换提示“本地操作尚未结束，请稍后重试”，没有挂载原版。移除后 signal.aborted=true；释放模拟成功响应后附件列表仍为空，未把模拟 storedName 加入提交。

随后实际切换原版并等到旧输入区出现，再切回新版，验证 upload lease 已释放且两个版本互斥挂载。恢复 window.fetch、删除 \_\_upload237；回到 Skills (2)，新版偏好恢复、输入为空。此轮没有实际上传请求或模型请求，也没有后端文件写入。结果记录 artifacts/acceptance/conversation/upload-cancel-237.json。已有 owner 取消/迟到结果测试已覆盖对应逻辑，本轮补真实页面与宿主接线证据，不改产品代码、不重复单测、不运行 build。

FC10 取消与迟到完成的页面证据已补齐；真实物理网络中断与多模态/拖拽仍需单独证据。FC31 不变。

## 238. FC08 逐项完成审计与剩余范围归类

- [x] 对照 FC08 原始整项要求，不以单条长文本路径代替富引用行为。
- [x] 核对真实记录、既有测试日志和当前测试/实现入口，确认缺口是否已被后续工作补齐。
- [x] 仅更新证据闭合的项目，其他矩阵保留，不降低首屏与默认切换门槛。

FC08 审计：

| 原始要求                     | 权威证据                                                                                                                                                    | 结论   |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ------ |
| 长文本粘贴表示与实际提交一致 | §212 实际取消/按文本插入/撤销重做逐字一致，既有三个粘贴测试通过日志仍可读取；§233 实际生成/上传/发送/刷新，28056 bytes 下载字节与源文本相同且 user=1/file=1 | 已满足 |
| 富文件引用展示与查看         | §148–149、§185–186、§206 的真实胶囊/预览/只读消息证据；FC29 已闭合                                                                                          | 已满足 |
| 序列化不丢内容               | §184 Editor raw → activation → transport 的既有 HTTP 边界断言与 POSIX/Windows/UNC 路径用例；FC30 已闭合                                                     | 已满足 |
| 删除与光标行为               | §190–191 边界键盘删除/撤销重做，§206 组合编辑后焦点恢复、复制粘贴与跨 Agent 隔离；当前 Composer 仍保留对应测试                                              | 已满足 |
| 不能退化为纯文本             | 当前独立编辑器使用引用节点、可编辑详情；§206 实页胶囊与组合行为、§233 文件附件闭环                                                                          | 已满足 |

复核 /tmp/qwenpaw-212-paste.log（3 pass/25 未选中）、/tmp/qwenpaw-206-preview.log（4 pass/34 未选中）与 artifacts/acceptance/conversation/long-paste-233.json；没有重复执行已通过且相关实现未变的测试。FC08 按原范围改为通过，保留历史阶段记录不重写。该结论不覆盖 FC07 的原生 IME/Safari、FC10 的剩余多模态/拖拽或 FC31。

剩余可执行工作：FC13 的真实模式/参数请求，FC19/20/27 的富内容与动作接线，FC24 仍缺的焦点/国际化矩阵，及当前未提交工作树的完整风险评审。外部条件项独立保留：专用 Agent/技能环境的 §198 决定、当前终端鉴权关闭、实际审批/后台任务与插件依赖、原生设备输入条件。FC31 开发暖刷新只有部分达标，冷资源与完整矩阵尚未闭合，不把环境限制自动视为通过。首次默认新版仍待原 T08 门槛满足后切换，不改变方案。

## 239. 模式选择、真实执行与请求准备验收

- [x] 核对 main 与新版共用 applyLoopModeCommand，模式通过现有 slash 前缀和原文参数进入提交，不引入新后端格式。
- [x] 新建专用会话实际选择目标模式，提交唯一简单目标，核对运行状态与结束/刷新状态。
- [x] 核对真实后端历史、scope，以及现有模式/参数冻结和页面两种提交入口回归。

实页：选择 goal 后输入固定验收目标，仅要求回复 MODE_239_DONE 并完成该测试目标，不执行文件、网络或 shell 操作。一次 POST /console/chat，canonical chat=LOCAL-ID-022，观察到 runtime session=LOCAL-ID-023；正文自动加且仅加一个 /goal。页面显示“目标 · 运行中”，后端仅使用 get_goal/update_goal 两个目标管理工具，完成后模式恢复 default。此处是 QwenPaw 专用测试会话的目标，不是本架构开发 Goal；本开发任务仍 active。

只读后端核对：user_count=1，持久输入保留完整 /goal 前缀与原文；执行 status=idle，/loops/status?chat_id=canonical 返回 state=idle、mode=null。刷新后模式仍 default，历史与回复保留、输入为空。浏览器临时请求记录器已恢复 fetch 并删除，回到 Skills (2)，无全局模型/Agent 配置变更。

模式 runtime 与 submissionSettings 既有两文件 23 项通过（/tmp/qwenpaw-239-mode-context.log）：模式选择冻结、手工命令不重复、不覆盖 /clear 等其他命令、持续模式续接、未知状态限制与恢复、迟到状态隔离、Advisor 退出门禁、pending model/thinking/project/approval 与插件转换捕获和清理。页面 composer/plugin 两条提交入口各实际通过至 transport，断言 /goal solve this 与运行中选择器状态（2 pass/42 未选中，/tmp/qwenpaw-239-page-mode.log）。测试的 request_context 断言是 mock HTTP 行为证据，不把浏览器记录器折叠显示的对象描述为逐字段真实抓包验证。

FC13 原范围（模式选择、参数/request context、提交与运行状态对应）证据闭合，标通过。动态实际插件模式目录归 FC02，真实 Advisor 双模型归 FC12，不因本轮通过一起关闭；其他后端支持分支仍由各自 FC 项保留。无产品代码修改、无 build，FC31 未变。原始真实验收数据：artifacts/acceptance/conversation/goal-mode-239.json。

## 240. 消息操作触控验收与分叉确认焦点修复

浏览器 Emulation.setTouchEmulationEnabled 确认 any-pointer:coarse=true、hover:none=true、maxTouchPoints=1；实际消息操作入口可见（54×44 px），展开后复制/分叉可用，复制得到完整回复文本。分叉确认后发现键盘焦点落在 BODY；恢复桌面媒体后用 Enter 打开同一分叉再次复现。当前 inline dialog 没有初始焦点/取消恢复处理，不能仅凭 role=dialog 认为键盘可达性已完成。

改动边界：仅 MessageActions 的确认框焦点与取消。打开后聚焦取消按钮；取消/Escape 后恢复当前可见触发器（触控为“更多”，桌面为分叉）；在途确认不允许 Escape 关闭；不改变后端分叉/未知结果幂等协议。不将其改成新的全局弹层体系。

- [x] 扩展既有分叉确认测试，先复现打开/取消焦点丢失。
- [x] 最小实现初始焦点、取消/Escape 恢复及忙碌保护。
- [x] 定点回归与真实浏览器复测，恢复设备模拟、剪贴板与原会话。

触控探针已关闭（coarse=false、hoverNone=false、touchPoints=0），剪贴板已恢复原条目，确认已取消，原页面刷新后无临时 UI 状态。该阶段未真正创建分叉。

§240 修复结果：MessageActions 增加局部 fork/cancel 引用与确认焦点生命周期；打开且非 pending 时聚焦取消，关闭后优先恢复有实际布局矩形的“更多”入口，否则恢复桌面分叉；dialog Escape 在非 pending 时取消，在 pending 时保留确认。保持既有异步 capability 检查、捕获 row 和 unknown fork 去重逻辑。确认完成导致整页卸载时不额外操作其他页面焦点。

既有分叉确认用例先在 cancel.toHaveFocus 失败（/tmp/qwenpaw-240-before.log），修复后操作栏完整文件 13 项通过（/tmp/qwenpaw-240-after.log）；进一步扩展同一用例验证 cancel、Escape、确认期间 Escape 保留 dialog/禁用取消，最终确认/unknown 两项定点通过、11 未选中（/tmp/qwenpaw-240-final.log）。两变更文件 ESLint 通过（/tmp/qwenpaw-240-lint.log），仅测试文件定点格式化，无 build。

真实浏览器复测：桌面 Enter 打开后 activeElement=取消且位于 dialog；Escape 后 dialog=0、焦点=分叉。触控媒体下打开后同样聚焦取消；点击取消后 dialog=0，焦点 aria-label=消息操作、expanded=false。结束关闭触控模拟并确认 coarse=false/maxTouchPoints=0，原 Skills(2) 刷新、未真实创建分叉或发送模型请求。复制测试使用的剪贴板已恢复。该修复覆盖 FC20/27/24 焦点缺陷，不把浏览器触控媒体模拟称作真机验收，也不据此关闭整个动作矩阵。

## 241. FC27 消息操作栏完成审计

- [x] 对照原始 FC27 的完整复制、精确轮次分叉、hover/focus/触屏可达、布局稳定、只读不分叉逐项取证。
- [x] 复用已有真实操作记录与可读取的测试日志，不重复创建测试分支或人为扩大验收范围。
- [x] 只关闭 FC27，FC20/22 的其他插件与运行契约保持原状态。

| 原始要求             | 当前证据                                                                                                                                                                                       | 裁决 |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---- |
| 完整内容复制         | §214 三页拼接复制得到完整前缀和后续块，缺前缀拒绝；7 项通过日志仍可读。§240 触控菜单实际复制完整回复文本                                                                                       | 满足 |
| 精确轮次分叉         | §142 末轮分叉与独立后续消息；§143 较早有效轮次实际分叉，只含此前两轮，刷新一致、原会话不变。后端禁止轮次隐藏，点击/确认仍查询 capability                                                       | 满足 |
| hover/focus/触屏可达 | §177 实际桌面 hover/Tab 与触控媒体；§240 实际更多、复制、分叉确认，并修复/复测桌面及触控焦点恢复                                                                                               | 满足 |
| 布局稳定             | §177 桌面显隐卡片高度均 74.421875 px，触控展开收起均 86.421875 px；390 宽度无横向溢出。§240 没有改动作栏布局样式                                                                               | 满足 |
| 只读不分叉           | ReadOnlyConversationViewer 只创建 historyWindow，通过 ReadOnlyExecutionContent/ExecutionViewer 展示；没有 onFork/执行命令口。§179 14 项只读/复制/权限定点回归，当前测试仍断言无 send/stop/fork | 满足 |

复核的实际日志：/tmp/qwenpaw-214-final.log、/tmp/qwenpaw-179-after.log、/tmp/qwenpaw-240-after.log、/tmp/qwenpaw-240-final.log。最新操作栏整文件 13 pass，补强 pending Escape 后确认/unknown 两项再次 pass；没有为了审计机械重跑相同场景。FC27 按原行为范围通过。触控验证是浏览器媒体模拟，不声称真机软键盘/硬件混合输入全面验收；这些环境限制继续保留在 FC07/24，不将它们当作本轮新通过事实。原 FC20 的时间、引用与插件组合要求仍独立待综合核对，FC31 不变。

## 242. 代码、表格、公式与 Mermaid 真实渲染

- [x] 专用新会话发送一次固定 Markdown 样例，明确只展示不执行代码/工具。
- [x] 检查 assistant 实际增强渲染、代码复制、Mermaid 预览/源码切换与复制原文。
- [x] 刷新核对完整性、后端消息数量，恢复剪贴板与原会话。

原 tab 已被自动回收，首次点击失败未产生提交；按浏览器文档列出同 browser 的标签为空后创建新隐藏 tab，恢复 Skills (2) 再开始。新 canonical chat LOCAL-ID-024，仅一次用户提交。assistant 中表格、KaTeX、Mermaid SVG 各一个，RENDER_242_END 保留。Python 复制精确得到 def greet(name): 换行加四空格缩进的 return；Mermaid 切换到源码再复制，精确保留 flowchart LR 换行两空格的节点边表达式。切回预览截图显示“输入→输出”和 E=mc²，刷新后表格/公式/图表与结束标记仍存在。

后端只读结果与数据见 artifacts/acceptance/conversation/rich-render-242.json：user=1、tool_call=0、status=idle，没有执行 Python/Mermaid 中的代码，没有文件操作。剪贴板完整条目恢复，返回 Skills (2)，输入为空。没有新增产品代码或重复测试；首次正文与增强模块隔离继续由已有 §228 回归负责，本次不把已增强 DOM 的最终状态当首绘计时。

FC19 增加实际代码/表格/公式/Mermaid 与刷新证据；媒体矩阵、现有插件富卡片和复杂内容性能仍各自待验证，不能仅据此关闭完整 FC19，FC31 不变。

## 243. 返回最新消息入口主题适配

§242 实页截图显示“回到最新消息”为浏览器原生灰色按钮；当前 ConversationViewport 确认原生 button 只有定位样式。替换为已有 antd Button，保留原点击/加载禁用/阅读 intent 保护；触控媒体至少 44 px 高。只改新版局部控件，不改历史请求、滚动 owner 或旧页。

- [x] 替换控件并保留原行为，触控命中高度使用既有主题变量。
- [x] 定点验证已有延迟返回/用户阅读交互保护回归。
- [x] 实页核对主题尺寸及点击回到底部，恢复页面与模拟。

§243 导航结果：原生按钮改为既有 antd Button，小尺寸/主题样式、htmlType=button，未改 onLatest Promise、interaction intent 与滚动 owner。原有延迟返回期间用户继续阅读、resize/稳定锚点相关两项通过（11 未选中，/tmp/qwenpaw-243-navigation.log）；ConversationViewport 定点 ESLint 通过。实页读取当前主题按钮高 32 px、圆角 6 px、absolute 定位保留；触控模拟高 44 px、宽 88 px，点击后距离底部 0。模拟已关闭，原会话保留，无新提交。数据 artifacts/acceptance/conversation/latest-button-243.json；本次未单独重测深色。

类型复核发现 §240 新增 deferred onFork mock 推断为无参数，读取 mock.calls[0][0] 引发 TS2493（/tmp/qwenpaw-243-types-before.log）。仅增加 ConversationRow 类型引用及 mock 回调签名，保留行为与断言，不靠删除参数断言规避。应用无 emit 类型复检退出 0（/tmp/qwenpaw-243-types-after.log），修改后的测试文件 ESLint 退出 0（/tmp/qwenpaw-243-test-lint.log）；首次退出 2 保留为修复前证据。没有运行 build。

## 244. 首屏身份解析预算核对

- [x] 核对 Route → activation → history 的当前调用顺序。
- [x] 对既有 Skills (2) 会话执行八组只读 resolve → 首批 messages 请求，保存分阶段耗时与身份断言。
- [x] 根据证据决定是否调整串行依赖；不把接口计时当作正文首绘。

当前 NextRouteContent 已在身份解析期间并行导入 index 与 ActiveConversation；activation.start 并行启动 history refresh 与 status，页面通过独立订阅读取历史。身份解析仍是创建目标 runtime 的前置条件，不能凭路由字符串推测 agent/session 归属。

真实直连 localhost:8004 八组 GET：resolve 7.0–73.0 ms，首批历史 28.2–113.6 ms，两项合计 35.2–186.6 ms；全部 HTTP 200，resolve 的 canonical chat 与 agent 断言通过，历史每次 15,071 bytes。完整数据 artifacts/acceptance/conversation/history-resolution-244.json。这批样本不支持以身份解析为主要瓶颈而增加持久身份缓存，也没有重现 §207 的慢历史响应；不能抹去此前慢样本。没有更改请求顺序、产品代码或后端，FC31 仍未通过。后续应捕获浏览器慢刷新当次的资源、resolve、messages 与正文绘制时间，避免拿不同时间的快接口样本解释慢首屏。

此前长标题挤占历史区域的候选尚未确认：creation.ensure 实际将占位名称截取 10 字符，单凭临时长标题观察不足以建立创建链路的因果结论；没有据此修改布局。该候选不作为已确认缺陷。

## 245. 同次刷新请求阶段与正文可读终点

- [x] 真实已有会话刷新，采集同次 navigation/resource 与可见正文双 RAF 上界。
- [x] 扩大临时 resource timing buffer，避免默认 250 条上限遗漏后续 API；结束恢复 250，无页面或产品持久变更。
- [x] 有界八组采样，保留慢样本和方法限制，不以多数通过替代完整验收。

数据 artifacts/acceptance/conversation/history-waterfall-245.json。八次历史可读上界分别 883.9、791.7、805.6、900.6、884.1、1599.6、644.7、740.1 ms。第六次 resolve 在导航后 510 ms 开始、1328.2 ms 完成；历史 1438.2–1499.5 ms，正文可读 1599.6 ms。这次历史请求开始前已经超过 1 秒，故不能只靠优化历史响应或渲染满足该样本。此前直连接口快样本不能排除浏览器慢刷新。

慢样本中 push-messages、coding-mode、project-directory 也从约 510 ms 延迟到 1294–1309 ms；frontend_plugin 与 agents 等请求亦在相近时刻完成。该共同延迟是观测事实，尚不能区分连接排队、主线程停顿或服务端共同等待。跨域 Resource Timing 未提供内部请求阶段，不能把 duration 全部当后端耗时。后续诊断须获取网络阶段与主线程证据，禁止据此直接改后端或新增身份缓存。当前模块与身份解析并行、历史与状态并行的设计保持。没有发送模型请求、修改会话或重跑功能单测。FC31 未通过。

## 246. 网络内部阶段与长任务诊断

- [x] 在既有浏览器页启用临时 CDP 网络观测及 longtask observer，不改产品代码或服务配置。
- [x] 发现批量读取事件截断后，改为单次刷新并同步排空事件；补取历史完成事件，最终样本无截断。
- [x] 保存阶段数据与测量局限，关闭 Network、断开 observer、恢复 resource buffer 为 250。

完整摘要 artifacts/acceptance/conversation/history-network-246.json。前六次诊断刷新可读上界 1374.9/866.2/923.2/1600.4/2328.5/4004.7 ms；此前网络事件截断，不能称完整瀑布。中间单次 1131 ms 事件亦截断。最终采用并发排空后未截断：resolve 在导航后 2214.3 ms 开始、2422.4 ms 结束；历史在 2430.9 ms 开始、3505.1 ms 结束，正文双 RAF 上界 3603.7 ms。

最终历史请求 CDP timing：复用连接，sendEnd=1.877 ms，receiveHeadersStart=1062.763 ms、receiveHeadersEnd=1062.987 ms（均相对 requestTime）。发送完成至响应头开始间隔 1060.886 ms，支持“等待响应阶段已经超出 1 秒”，不是只发生于 DOM 渲染或发送前建连。不能进一步直接归因后端某函数；操作系统/传输/服务端等待仍需服务端对应阶段证据。该次长任务 50/120/78 ms，不能用其合计代表所有主线程成本。身份解析启动前已有 2.2 秒，页面启动也有独立瓶颈/环境波动。

CDP 观测本身开销没有隔离，以上是诊断样本，不能当无观测基线，也不将与 §245 的差异宣称为产品退化。未改代码、不启用缓存、不放宽秒开标准、不声称必须修改后端；B11 增补阶段证据。没有发送模型请求或修改会话。

## 247. 前端启动依赖候选核对

- [x] 检查 main/ConsoleApp/App、路由注册、新版 ActiveConversation 及其展示依赖。
- [x] 区分已经存在的懒加载边界与必须保留的认证/身份门禁。
- [x] 未建立新增拆分收益证据时保持代码不变，不引入猜测缓存或跳过认证。

当前 main 在 host 初始化后并行加载应用、主题、语言与 backendInfo；新版选择下提前加载 index/ActiveConversation。builtinRoutes 中非聊天页面保持 lazy；MainLayout 的 Sidebar 与 SessionListPollingController 已 lazy。ConversationMarkdown 先提供原文 fallback，增强模块按需；ConversationToolRenderer 的旧渲染器 lazy，TerminalDockContent lazy，完整插件 UI 命名空间在插件执行前异步准备。以上是源码依赖核对，不是新优化或实测提速。

App 的 backendInfo/认证门禁是模式与授权判定，不能为首屏秒开略过；i18nReady 有既有超时兜底，尚无证据证明慢样本由语言加载触发。Sidebar 的 API 聚合依赖及全局样式仍存在，但它们的移除收益没有经过可区分实验，且可能影响旧版/全局功能，本轮不扩大修改。没有新增代码、重复跑测试或再次刷新采样。FC31 维持未通过、B11 根因未确认；下一阶段转向剩余 FC10 媒体输入等功能验收，同时保留性能门槛，不无限重复同组刷新测量。

## 248. 图片附件真实提交、预览与刷新

- [x] 使用仓库 console/public/qwenpaw.png 经原生文件选择器上传。
- [x] 独立会话仅提交一次图片理解请求，等待完成后打开图片预览，核对解码及刷新。
- [x] 另一个未提交草稿验证图片移除，恢复 Skills (2) 空输入和 10 个历史卡片。
- [x] 补齐新版草稿图片缩略图/预览，再验证移除及状态保护（§249）。

canonical chat LOCAL-ID-025，后端 user=1、image=1、tool_call=0、idle。模型回复卡通小狗描述和 IMAGE_248_DONE。发送后图片及预览图片 naturalWidth/naturalHeight 都为 288，刷新后图片和标记保留。独立草稿重新选择同图后移除，移除入口为 0、发送禁用；该次首次选择器等待超时，重新检查新草稿状态后重试成功，没有重复提交。详情 artifacts/acceptance/conversation/image-attachment-248.json。

输入体验差异：新版 ConversationComposer 附件列表只渲染 name/status/error/remove，实页没有缩略图或预览；旧版 buildFileList 为 image 设置 thumbUrl。接下来核对原 SDK 的实际预览契约并补新版缺失展示，不改持久消息、上传接口或删除服务端文件。本次不据此关闭完整 FC10/19，音视频、粘贴拖拽和能力提示仍待验证。

## 249. 草稿图片预览补齐

- [x] 核对原 SDK Attachments/FileList/ImageCard 的本地 originFileObj、thumbUrl/url 和受控预览契约。
- [x] 新版附件 owner 仅为通过大小检查的图片保存 localImage；发送 capture 仍显式组装服务端媒体字段，不序列化本地 File。
- [x] 新版输入区提供缩略图、键盘可达预览、上传完成保留资源，移除/卸载释放 object URL；已上传插件图片使用现有 mediaUrl 校验。
- [x] 扩展既有 composer 与附件 owner 测试，并完成实页验证。
- [x] 完成修改后最终类型复检及测试文件 lint。

产品变更：增加局部 ConversationAttachmentImage，使用已有 antd Image/主题 Button。资源由已挂载草稿图片组件创建及释放，不加入共享上传层或持久交接。坏图仍保留文件名、状态与移除入口；未完成附件仍禁止发送。图片预览模块只由输入区加载，不进入历史首屏依赖。

首轮定点 owner/输入区 4 pass、29 未选中，/tmp/qwenpaw-249-preview.log。补充关闭断言初次失败：DOM 为退出动画阶段，jsdom 不派发结束事件；实页关闭按钮已经正常关闭并将焦点返回预览按钮。在该测试 wrapper 设置 motion=false 后，完整打开/关闭/重新打开/上传完成保留资源/移除清理路径 1 pass、28 未选中（/tmp/qwenpaw-249-final.log），未修改产品动画或删除断言。相关产品与测试初轮 ESLint 通过。类型首次发现新测试漏传必需的 onOpenReference，已经补齐夹具，最终复检待记录；不将首次失败隐去。

实页原生上传 qwenpaw.png，Enter 打开预览，关闭按钮后 close 控件为 0、焦点回预览按钮；缩略图使用 blob URL，图片成功解码 288×288，实际显示约 46×48。移除后预览入口 0、发送禁用。没有发送模型请求，返回原 Skills (2) 并确认 10 个历史卡片。数据 artifacts/acceptance/conversation/draft-image-preview-249.json。上传中阶段由行为测试覆盖，实页操作时上传已完成，不声称观察到了实页上传中预览。

§249 最终检查：应用 tsc --noEmit -p tsconfig.app.json 退出 0（/tmp/qwenpaw-249-types-final.log），测试文件 ESLint 退出 0（/tmp/qwenpaw-249-test-lint.log）。夹具补传引用回调未改变预览测试路径，未再机械重跑；未运行 build、未提交或推送。

## 250. 附件模型能力提示补齐

- [x] 对照 main 确认 multimodalWarning/imageOnlyWarning 原有行为，新版 addFiles 缺失这两类提示。
- [x] 复用当前模型 view，仅有附件时按 provider/model 查询现有 model-info；失效响应不得覆盖当前模型提示。
- [x] 提示展示在附件列表旁，独立于可收起工具栏，不阻止上传/发送、不丢弃附件。
- [x] 定点回归、类型检查、lint 和实页失败路径验证。

新增 ConversationAttachmentWarning，沿用现有中英文及其他语言 warning 键。ConversationSettings 发布当前 scope 的模型 view，切换 scope/Advisor 时清除；ActiveConversation 按需加载提示模块，并传入 Composer 的 attachmentNotice 展示。不会为没有附件的历史页面额外查询 model-info，也不重复查询当前会话模型。查询未完成/失败/没有明确模型身份时使用“未检测到能力”的保守提示，不宣称模型一定不支持。Advisor 未提供可确认的模型 view 时同样保持未知提示，不猜测某个决策模型能力。

初稿将提示放在工具栏且移除清理断言失败（/tmp/qwenpaw-250-settings.log，8 pass/1 fail）；继续检查发现移动端收起工具栏会隐藏提示，故调整到附件区，并让提示组件明确按附件存在性控制请求与显示。最终定点 3 pass、35 未选中（/tmp/qwenpaw-250-final.log），覆盖按需请求、换模型后旧响应失效、仅图片能力提示、查询失败与移除、scope 模型 view 清除和工具栏独立显示。tsc noEmit 与六文件 ESLint 均退出 0（/tmp/qwenpaw-250-types.log、/tmp/qwenpaw-250-lint-final.log）。复用已有 WithoutMotion 测试 wrapper，清理 §249 中同配置的内联重复 wrapper。

实页当前模型真实 metadata 为 image/video/multimodal 全 true；为了验证失败降级，只在当前浏览器临时拒绝 model-info 请求。选择既有文本 fixture 后仅一次能力查询失败，提示可见、处于可折叠工具栏外、发送仍可用；移除后提示为 0、发送禁用。已恢复 fetch 并删除注入变量，返回原 Skills (2) 10 个历史卡片，没有发送模型请求或修改模型配置。数据 artifacts/acceptance/conversation/attachment-warning-250.json；不将模拟失败当真实模型不支持证据。FC10 剩余音视频、原生粘贴拖拽与限制组合验收继续保留。

## 251. 原生剪贴板图片验收

- [x] 准备确定性 16×16 PNG 测试 fixture，保存原剪贴板完整条目。
- [x] 写入 image/png 并通过原生 super+v 粘贴，核对上传、缩略图与重复粘贴数量。
- [x] 验证已有文字保留、移除不删除文字、键盘清空后禁用发送；恢复剪贴板和原会话。

fixture 为 artifacts/acceptance/conversation/clipboard-251.png，80 字节；数据 clipboard-image-251.json。首次原生粘贴生成一个 clipboard.png 已上传附件，本地图像成功解码 16×16。输入 CLIPBOARD_251_TEXT 后再次粘贴，仅新增一个，总计两张，两次均未提交模型请求；文字保持原样。依次移除后附件为 0，文字仍保留。

自动化 fill("") 没有清空富文本编辑器，稳定 AX 仍显示 CLEAR_251；不能把该调用返回成功当作用户完成删除，也未据此报告产品键盘删除故障。随后使用真实键盘全选+Backspace，编辑器只剩空段落换行，发送禁用。剪贴板完整条目已恢复并比较一致（未输出原内容）；返回 Skills (2) 并确认 10 个历史卡片。

没有产品变更或重复功能单测。该证据关闭 FC10 中本环境原生 PNG 粘贴子项，不扩大为 Safari/Windows/Linux 剪贴板、操作系统文件拖拽或音视频支持全面通过。

## 252. 音视频验收阶段记录（优先级调整后暂停）

- [x] 确定性半秒 WAV 与一秒 MP4，经原生选择器上传并仅提交一次。
- [x] 历史中两类附件持久化，浏览器 readyState=4、error=null，时长分别 0.5/1 秒，刷新保留。
- [ ] 单独视频请求对照及模型错误归因尚未执行，不将展示通过等同模型处理成功。

会话 LOCAL-ID-026 只有一条用户消息，无助手回复、无工具调用，最终 idle；本轮失败为 MODEL_EXECUTION_ERROR，后端错误 message 为空。标题 MEDIA_252_DONE 不能作为模型回复成功证据。视频单独对照的新草稿选择器等待超时，未上传、未提交；按用户最新要求优先处理历史可读。fixture 位于 artifacts/acceptance/conversation/audio-252.wav 与 video-252.mp4。本条不确认后端必须修改，不关闭 FC10/FC19。

## 253. 已有会话历史可读优先级确认

用户再次明确：进入已有对话时，先让历史消息可读，优先级较高。后续实现和验收首先保护此路径，媒体等独立体验验收保留待办。

- [x] 核对现有独立历史加载、输入区与增强渲染的异步边界。
- [x] 复验已有 ChatNext.firstHistory 行为用例：1 文件 / 1 项通过，日志 /tmp/qwenpaw-history-priority-253.log；该耗时是测试运行时间，不是页面首屏指标。
- [ ] FC31：点击与刷新分别统计首批历史正文可读时间，保持 ≤1000 ms 门槛；完整场景尚未通过。

验收终点为目标会话真实历史正文可见可读，不以骨架、标题或输入区出现替代。输入区、设置、执行状态核对、后台任务及 Markdown/代码/数学增强不得成为正文展示的前置等待；增强未就绪时保留可读原文，文件先显示名称与基础信息。认证与会话归属校验继续保留，不能为提速展示错误会话或绕过授权。安全发送仍须满足身份和执行状态要求。已有测试覆盖这些独立加载行为，不新增重复实现测试。输入区可操作时间单独记录，历史读取与恢复失败按既有恢复机制处理，不自动重发请求。

当前秒开仍未通过，B11 保留已有慢样本及归因限制；不将本次优先级确认或单测通过宣称为真实性能达标。

## 254. 历史首读插件等待边界补充

- [x] 核对工具卡片懒加载、局部 Suspense 与折叠后按需挂载逻辑。
- [x] 扩展既有参数化插件等待用例，补充整卡替换及展开工具插件。
- [x] 验证等待时历史/工具基础信息可读，加载与卸载正常，消息数据未修改；定点 4 项通过、16 项未选中，单文件 ESLint 与 Prettier check 通过。

仅补必要的公共扩展边界行为证据，不新建重复测试文件，不预设存在产品故障；如行为通过则保持产品代码不变。该验证不替代 FC31 真实首屏计时。

§254 结果：扩展 ConversationChrome.test.tsx 原有参数化用例，未新增测试文件或产品代码。真实延迟 Promise 驱动懒加载；tool 场景先展开执行过程，验证基础输入可读且外层整页 fallback 未显示，随后解析模块验证增强渲染，卸载注册验证恢复。日志 /tmp/qwenpaw-254-history-plugins.log。测试不是浏览器首屏时间测量，FC31 保持未通过。

## 255. 视频独立请求与历史恢复验收

- [x] 重查身份解析、activation.start 及工具详情依赖：历史与状态并行，工具详情展开后挂载，未发现新的可证明串行阻塞；未做猜测性性能修改。
- [x] 使用 §252 视频 fixture 经原生选择器上传，独立会话仅发送一次，无音频。
- [x] 核对播放元数据、刷新恢复、后端消息与 idle 状态；保存脱敏结构摘要。
- [ ] 媒体模型执行失败根因未确定，完整 FC10/19 不关闭。

会话 LOCAL-ID-027：后端仅一个 user 消息，内容 text+video，无助手回复、无工具记录，最终 idle。qwenpaw_turn_state.failed，错误 MODEL_EXECUTION_ERROR、message 为空。独立视频也失败，因此无法支持“仅音频或混合附件导致 §252 失败”的假设；未重发原失败会话。当前只确认失败发生于执行结果，不能凭空归因模型能力、供应商或后端某函数。

浏览器视频 duration=1、64×64、readyState=4、error=null；刷新后媒体保留、失败状态可读；该次真实观察到历史已显示且提示“输入区加载中，可先阅读历史消息”，未计时，不作秒开通过证据。新旧版视频内容构造均为 type=video/video_url=storedName，但源码一致不等于完整请求或模型环境等价。详情 artifacts/acceptance/conversation/video-255.json。

后续判别步骤：在同配置原版隔离会话以同文件请求作对照，或取得对应请求的服务端完整错误；在证据明确前不改后端、不自动重试、不关闭模型处理验收。此前技能与权限约束继续适用。

## 256. 原版视频对照与新版错误详情修复

- [x] 相同视频、相同提示与可见模型配置，原版隔离会话只请求一次；恢复新版偏好。
- [x] 原版错误明确为供应商拒绝视频过短；定位新版 response.error 已保留但展示遗漏。
- [x] 扩展已有页面测试，先复现详细错误缺失，再补 ExecutionNotices 的只读错误展示。
- [x] 验证终态未改、无自动重发、后续响应清除旧错误；最终 3 项定点、类型检查与两文件 lint 通过。
- [x] 真实新版请求验证详细错误可见，历史缺少详细错误登记为 B12。

原版会话 LOCAL-ID-001，错误显示 MODEL_EXECUTION_ERROR：The video modality input does not meet the requirements because: The video file is too short。原版使用相同 VIDEO_255_DONE 提示；后续标题变为标记不意味着助手成功回复。该对照支持测试 fixture 不符合当前供应商视频要求，不证明所有音视频失败同因。

修复方案仅把已在 live response 中保留的失败错误码/说明作为纯文本提示渲染，不改变流结束判定、不合成持久消息、不引入新兼容格式或自动重试。下轮响应以现有 response 身份更新清除旧提示。历史接口如只提供空 message，本期不凭空恢复详细信息，也不写后端补丁。

§256 验证结果：/tmp/qwenpaw-256-before.log 在详细错误文本断言失败，确认原实现缺失展示。补丁仅修改 ExecutionNotices，按 failed response 的字符串 code/message 输出纯文本 alert；未修改 execution/stream 终态。初次修改后两用例各超时 15 秒（/tmp/qwenpaw-256-after.log，首例超时后出现 act 重叠警告），当时转译耗时 24.61 秒；不能直接认定超时根因。等待已启动类型检查退出 0 后重跑，最终两文件 3 pass、87 未选中（/tmp/qwenpaw-256-final.log），覆盖失败详情、纯文本安全呈现、无重发/恢复、下轮清除，以及原有 rate-limit 和嵌套执行提示。tsc noEmit（/tmp/qwenpaw-256-types.log）与两修改文件 ESLint 均退出 0，未运行 build。

实页修复后独立会话 LOCAL-ID-002，仅一次请求，真实 alert 包含 MODEL_EXECUTION_ERROR 和 The video file is too short，停止按钮为 0；后端一条 user、无助手、idle。返回 Skills (2) 确认 10 个历史 article、旧错误为 0，偏好为新版。第一次侧栏点击没有完成导航，检查状态后二次点击成功，没有重发。摘要 artifacts/acceptance/conversation/error-notice-256.json 与 legacy-video-256.json。媒体成功请求仍需改用满足供应商要求的 fixture 验证；不以错误展示修复关闭完整 FC10/19。

## 257. 音视频成功路径真实验收

- [x] 新建 5 秒、320×240、10 fps、H264/yuv420p 橙色视频 fixture（video-257.mp4，3053 字节）。
- [x] 新版原生上传后独立请求一次，验证真实回复、播放器、刷新与后端状态。
- [x] §252 半秒 WAV 单独上传请求一次，验证回复、播放与刷新。
- [x] 返回 Skills (2) 并确认 10 个历史卡片，无服务或模型配置修改。

视频会话 LOCAL-ID-028：实际助手回复描述橙黄色纯色画面，包含 VIDEO_257_DONE。后端 user=1、video=1、工具调用=0、completed/idle。第一次等待停止按钮消失超时后，仅检查同一请求并继续等待，没有重发。浏览器 duration=5、320×240、readyState=4、error=null；键盘 Space 播放后 paused=false/currentTime≈0.1941；刷新媒体与回复均保留。实时折叠摘要显示服务端耗时 44.0 s，刷新后没有该时长，符合已登记 B06。生成标题“无法查看附件视频，无法描述其颜色”与最终回复不同，不能把标题当作模型结果；未改标题生成逻辑。

音频会话 LOCAL-ID-029：实际回复 AUDIO_257_DONE，后端 user=1、audio=1、工具调用=0、completed/idle。duration=0.5、readyState=4、error=null；原生播放按钮点击后 paused=false/currentTime≈0.093764；刷新回复/媒体保留。原生媒体按钮无法通过 DOM role locator 定位，检查 AX 后点击正确控件成功，未模拟播放。实时折叠摘要显示服务端耗时 4.0 s，刷新后不保留。

完整结构证据 artifacts/acceptance/conversation/media-roundtrip-257.json。本轮关闭 FC10/19 的音视频原生选择上传、请求传递、播放和刷新子项；音频只请求固定回复，不证明语音识别或音频语义理解。没有产品代码变更，无需重复相关单测；完整 FC10/19 的剩余边界与 FC31 仍未通过。此次音频刷新又观察到历史内容先于输入区加载完成，但未计时，不作为秒开证据。

## 258. 滚动期间侧栏第一次点击丢失

- [x] 同一实际会话页复现列表可视区外条目第一次点击未导航。
- [x] 捕获 mousedown/mouseup/click：目标会话已进入视口，但祖先内层 pointer-events:none，事件落到外层 DIV，未命中会话按钮；滚动结束后二次点击命中按钮并导航。
- [x] 最小修改列表 innerElementType，取消滚动临时屏蔽，保持现有拖拽传感器与事件处理。
- [x] 扩展既有列表测试验证滚动即点击；实页同动作复验、列表及拖拽 36 项通过。
- [x] 最终应用 tsc noEmit 退出 0（/tmp/qwenpaw-258-types.log）；两文件 lint 0 error、1 个既有 warning。

原始目标门禁验收测试，初始 y=971 在视口外；自动滚入视口后 y=460.5，点击位于 y=473。失败时所有三类事件 actualLabel=null，列表内层 style 为 height:950px;width:100%;pointer-events:none。停止滚动后的点击 actualLabel=门禁验收测试、blockedAncestors=[]，导航到 LOCAL-ID-015。不是会话路由守卫拒绝；此证据范围是当前 IAB 滚动后立即点击，未宣称所有平台普遍丢点击。探针已移除，无持久配置变更。

§258 结果：react-window 当前源码有 150 ms 滚动防抖及对应内层 pointerEvents:none；新增局部稳定 SessionListInner 使用官方 innerElementType 扩展点，仅覆盖这层为 auto，保留 style 尺寸/ref/其他属性，不改依赖包。既有列表 mock 增加滚动期间的真实外部库契约，原点击回归改为 userEvent 检查指针事件；修复前 /tmp/qwenpaw-258-before.log 因 pointer-events:none 失败，修复后相关两文件 36 项通过（/tmp/qwenpaw-258-after.log）。不新建重复测试文件。

实页修复后，同一目标原本在视口外，第一次 locator 点击自动滚入后已成功导航；mousedown/up/click 的 label 均为门禁验收测试、pointerEvents=auto。再单击 Skills (2) 成功并读取 10 个 article。事件探针已清理，无请求发送或配置变化。结构证据 artifacts/acceptance/conversation/sidebar-click-258.json。当前定位的是滚动后立即点击被屏蔽，不宣称 FC31 完整首屏或全设备测试通过。

§258 静态检查说明：SidebarSessionList 的 useMemo 缺少 toggleDateGroup 依赖警告在 HEAD 中已经存在，本轮没有修改该依赖列表，不顺手扩大修复。检查退出 0，但不称 lint 零警告。未运行 build，未提交或推送。

## 259. FC20 消息操作综合验收闭合

- [x] 实际主页面通过公开 QwenPaw.chat.actions/requestActions.add 注册、键盘触发、卸载。
- [x] 核对用户/回复各 5 个动作；各触发一次，scope/turn/role 正确，展示副本修改不影响历史正文。
- [x] 核对消息时间的源字段、UTC 标准值、本地显示与完整日期标签。
- [x] 复核完整复制、实际精确分叉和引用证据，并运行剩余时间/插件动作定点回归。
- [x] 按 FC20 原始范围标通过；FC22、FC24、FC31 保持独立未完成。

实页 Skills (2) 10 个 article，用户动作 request-259 / 回复动作 response-259 各 5 个；对最后一对各按 Enter 一次，回调同属 default、canonical chat LOCAL-ID-009、turn client:LOCAL-ID-030，roles 分别 user/assistant。回调改写其 data 副本为 LOCAL_DISPLAY_ONLY_259，正文前后逐字一致。两注册 dispose 后动作 0、article 10、标记 0，临时变量删除。中途 CUA 运行时重置，重新绑定现有 tab 后继续；没有重新注册或重复触发。

时间采样：最新用户 timestamp=2026-12-11T02:38:51.730855+00:00，DOM datetime=2026-12-11T02:38:51.730Z；回复 metadata.finished_at=2026-12-11T02:38:51+00:00，DOM datetime=.000Z。二者在当前时区显示 10:38:51，aria-label 包含完整日期。这是消息时间，不是给单条文本增加耗时。

| FC20 要求           | 证据与结论                                                                                                     |
| ------------------- | -------------------------------------------------------------------------------------------------------------- |
| 用户/回复完整复制   | §214 跨三页拼接、缺前缀拒绝；7 项日志已读取。§240 实际复制文本、操作栏 13 项日志已读取。                       |
| 消息时间            | 本轮源字段/DOM/本地显示核对；已有跨午夜、非法日期省略、完成时间更新用例通过。                                  |
| 后端支持的精确 fork | §142 末轮独立分支与新增消息隔离；§143 较早第二轮分支只含前两轮、刷新一致，明确禁用轮次隐藏，创建前后端再检查。 |
| 引用及作用域        | §130/131 实页引用及宿主快照；§204 已读取 19+2 项通过日志，覆盖引用回焦/旧 scope 拒绝/单版本绑定。              |
| 插件动作            | 本轮公开 API 实页注册/触发/卸载/数据隔离；已有异步失败/防重复/语言/只读不挂载行为回归通过。                    |

本轮两文件定点 3 pass、30 未选中（/tmp/qwenpaw-259-actions.log），没有产品代码修改或新增重复测试。结构证据 artifacts/acceptance/conversation/message-actions-259.json。全插件提交/载荷变换及复杂 renderer 仍归 FC22，设备/主题范围仍归 FC24；不把本项完成扩大为整体交付。

## 260. 深浅色窄屏历史可读性

- [x] Skills (2) 实际历史页深色桌面截图检查。
- [x] 390×844 深色与浅色截图检查历史正文、引用胶囊及输入区。
- [x] 深色 document.scrollWidth=390、innerWidth=390，无页面横向溢出；历史 article=10。
- [x] 恢复原来的“跟随系统”，按钮 aria-current=true；移除 viewport 覆盖。
- [ ] FC24 完整语言、焦点及真实设备矩阵仍待完成。

截图在浏览器工具内查看，未导出独立图片，不冒充实体设备验收。输入区保持可见；窄屏工具入口折叠，历史文件路径换行，引用胶囊清晰。没有修改会话内容、发送请求或产品代码。证据 artifacts/acceptance/conversation/theme-layout-260.json。

用户最高优先级继续是进入已有对话先让历史消息可读：输入区、配置、状态及复杂渲染不得阻塞基础历史；页面框架出现不算首屏完成。本轮是视觉检查，不计时，不关闭 FC31，也不把已有部分热加载结果写成全场景秒开通过。

## 261. 新版缺失翻译资源修复与语言验收

- [x] 使用 TypeScript AST 核对新版静态 t 调用，排除复数资源正常命中的两项误报。
- [x] 实际 i18next 英文资源复现：common.loading=Loading...，chat.composerLoading 却回退中文；新加到既有 i18n.test.ts 的回归先失败。
- [x] 补齐 en/zh 各 70 个缺失 key，覆盖历史提示、版本宿主、导航、输入、引用、语音及模型控件；不修改状态、请求或加载顺序。
- [x] 修正受影响测试依赖中文 fallback 的查询；控件使用当前翻译，安全提示保留独立英文语义断言，新国际化用例独立验证固定中英文结果。
- [x] 实页 zh→en→zh，原语言恢复 aria-current=true，10 个 article 的完整显示文本恢复后与原值逐字一致。
- [x] 相关组件首轮 194 pass/33 fail；串行定位后 223 pass/4 fail，剩余均为测试标签或模态文案断言。修正后两组件文件及完整 i18n 文件共 59 pass，结合未再改动的已通过文件共覆盖 267 个不同用例。
- [x] 本轮修改测试文件定点 lint 退出 0，无输出；修改资源及 i18n 测试 diff --check 通过。
- [ ] FC24 完整焦点、缩放和实体设备矩阵未完成；FC31 独立未完成。

首轮还出现历史优先、插件懒加载、引用填入等异步断言未就绪；相同实现串行复验通过，未改等待上限或这些产品实现，不武断认定唯一根因是并发。最终相关组件 227 项与国际化 40 项的通过证据分布在 /tmp/qwenpaw-261-components-final.log、/tmp/qwenpaw-261-final.log；未重复运行已通过且没有行为修改的文件。新翻译回归失败证据 /tmp/qwenpaw-261-before.log。

实页英文显示 Switch to original、User message directory、Conversation messages、Add attachment、Voice input 等；用户消息正文中的中文保留原样，时间按界面语言变化。无消息发送、文件上传或内容修改。结构证据 artifacts/acceptance/conversation/language-261.json。本轮不声称所有动态 key 或其他语种完整，不等同完整 FC24 关闭；未运行 build、未提交推送。

## 262. 输入候选的辅助技术关联

当前假设：候选列表支持键盘选择，但实际 contenteditable 缺少可访问名称及与选中候选的关系。源码 ContentEditable 仅 role=textbox、aria-multiline；listbox 与 option 有选中状态但没有输入关联。验证现有候选用例渲染 DOM，不假定屏幕阅读器已通过。

- [x] 在既有候选行为用例中验证输入名称、listbox 与 active option 关联，先取得失败证据。
- [x] 仅扩展编辑区 ARIA 透传与选项 ID，保留发送/IME/候选选择逻辑。
- [x] 验证 ArrowDown 更新关联，Tab 选择关闭后清理关联，运行相关定点检查。

结果：既有 provider 用例先因 textbox 无可访问名称失败（/tmp/qwenpaw-262-before.log）；修复后该文件 29 项通过（/tmp/qwenpaw-262-after.log），覆盖候选异步过期、键盘选择、IME、引用及发送防护。补充断言检查实际 contenteditable 名称、listbox ID、ArrowDown 对应 option ID、composition 与 Tab 关闭后的关联清理。未添加重复测试文件。

三文件定点 lint 退出 0，应用 tsc --noEmit -p tsconfig.app.json 退出 0，分别记录 /tmp/qwenpaw-262-lint.log、/tmp/qwenpaw-262-types.log。测试输出 candidate render failed 来自既有故障组件用例，非未处理测试失败；另有 jsdom 不实现伪元素 getComputedStyle 的提示。证据 artifacts/acceptance/conversation/composer-accessibility-262.json。没有声称原生屏幕阅读器、实体键盘/IME 或完整 FC24 已通过，也未改变 FC31 状态。

## 263. 已有历史刷新期间可读性回归

- [x] 扩展原刷新用例，覆盖多页历史刷新等待、失败保留、重试替换且不拼接旧快照。
- [x] 验证现有旧请求晚返回与卸载取消用例，确认隔离不回退。
- [x] 记录结果，不以运行时单测替代 FC31 浏览器时延验收。

方案仅增强既有行为回归，不改产品代码：historyWindow.load 在 loading/error 发布时保留原 records，成功最新页刷新才替换 pages；current controller、abort 与 disposed 条件阻止过期发布。

结果：historyWindow.test.ts 全部 18 项通过（/tmp/qwenpaw-263-history.log），单文件 lint 退出 0。增强原刷新用例，确认等待/失败期间保留同一 records/page，重试走最新页并清空错误，不拼接旧快照；既有捕获 scope、旧刷新晚返回、取消导航及卸载隔离回归同时通过。证据 artifacts/acceptance/conversation/history-refresh-263.json。本轮没有产品行为修改，不新增重复测试文件，也不声称浏览器刷新时延或 FC31 已达标。

## 264. 核心状态与身份契约阶段评审

评审对象为当前未提交工作区，不是提交 SHA 裁决，不创建提交或 detached worktree。采用 paw-code-review 的契约和生命周期检查；完整工作区评审仍未完成。

- [x] 检查发送/恢复/停止、版本切换冻结、公共 composer 与会话身份路径。
- [x] 扩展既有传输测试：插件覆盖 user_id/channel/stream 等路由字段；共享 runtimeSessionId 的两个 canonical chat 停止/查询不混淆。
- [x] 执行核心定点回归并保存审查文件哈希；不把阶段结果写成整体 APPROVE。

阶段结果：五个定点文件 68 项通过（/tmp/qwenpaw-264-core.log）；修改的传输测试单文件 lint 退出 0。测试证实运行参数的覆盖顺序，以及两个共享 runtimeSessionId 的 canonical chat 仍各自调用 stopChat/getChatStatus。未修改产品实现。文件 SHA-256 与范围见 artifacts/acceptance/conversation/core-review-264.json。

本阶段读取执行核心、传输、activity gate、切换准备、composer 与会话身份绑定；现有回归涵盖准备取消、未知结果不重发、stop 时序、冻结后的命令拒绝、过期路由及 snapshot 写入拒绝。未把这些通过结果扩大为全工作区安全结论。创建/激活生命周期、history/live 收敛及累计资源、插件集成与完整 main 对齐仍需完成评审；阶段裁决 INCOMPLETE，尚非正式交付评审报告。

## 265. 创建、激活与恢复身份阶段评审

- [x] 检查 draft ensure、activation submit/start/dispose、页面 activation key 与 history/live reconcile 真实接线。
- [x] 在原 unknown 恢复测试加入相同文本、不同回执、已完成历史的反例：不得错误确认或合并当前提交，不自动重发。
- [x] 定点执行创建与收敛回归，记录当前源码哈希及剩余评审范围。

本轮仅增强既有回归，不改产品代码。当前未提交工作区阶段评审不等于 SHA 交付裁决。

结果：creation/conversation 两文件 16 项通过（/tmp/qwenpaw-265-lifecycle.log），修改测试文件 lint 退出 0。新反例先提供相同文本、不同回执且 completed 的用户消息：当前提交仍 unknown，两条消息均保留，send 仍为一次；随后提供匹配回执才确认 accepted/settled 并收敛到一条。未修改收敛实现。

静态检查确认创建未知结果在当前 owner 内不重试；disposed 后的晚返回不能建立 runtime；activation 的 target key 包含 agent/canonical chat 及后端路由元组；开始读取时 history/status 并发，history 发布独立于 status 完成。以上静态结论与实际单测范围分开记录，不宣称全部 UI 生命周期已实测。源码哈希与证据 artifacts/acceptance/conversation/lifecycle-review-265.json。累计资源、完整插件集成、全改动 main 对齐与浏览器矩阵仍未完成，整体评审继续保持 INCOMPLETE。

## 266. 累计资源及插件隔离阶段评审

- [x] 核对历史、实时折叠、附件、后台任务与插件渲染的资源持有和释放位置。
- [x] 复验附件/后台任务取消、晚返回和 gate 释放回归：两文件 12 项通过，/tmp/qwenpaw-266-resources.log。
- [x] 复用 §262 输入区 29 项通过日志中的 object URL 回收和候选插件卸载证据，不重复执行。
- [ ] 长时间运行及多 MB 插件数据的堆/主线程实测尚未完成。

资源范围必须分别表述：历史正文最多三页，但导航 cursor、访问期间耗时/结束记录、工具归属标识并非固定数量有界；未确认实时消息在可靠历史关联之前保留。knownToolIds 在 runtime.dispose 显式清空，其他访问对象随 activation 释放；不据此声称运行中总内存有界。后台命令 dispose 后保留 lease 到真实 Promise 结束，这是防止仍在途命令被误判为空闲，不应提前释放。附件取消后晚返回不会重新插入；本地图片 object URL 随预览 effect 清理撤销。

插件展示数据 structuredClone 保证不直接修改核心消息，但当前 adapter 没有字节阈值；多 MB 数据、密集流式更新的同步成本未实测，归未验证性能范围，不能直接定级为已确认缺陷。没有通过截断消息或删除工具归属证据换取表面有界。本轮无产品代码改动。资源范围与当前文件 SHA-256：artifacts/acceptance/conversation/resource-review-266.json。整体评审保持 INCOMPLETE，FC19/22/31 的复杂渲染与长会话证据仍需补充。

## 267. 历史与实时合并候选索引

- [x] 使用合成消息测量当前同步合并开销，并保留原实现作等价对照。
- [x] 只通过 agent/chat 与消息 ID/original_id/用户回执建立候选索引；原 sameMessage 判定及歧义保留规则不变。
- [x] 覆盖重复身份、多作用域、不同轮次、片段与不完整回执的等价对照及既有回归。
- [x] 同形数据复测，记录 Node 诊断范围，不替代 FC31 浏览器指标。

基线 Node v24.22.1，完全匹配的 settled history/live：50 条中位 0.85 ms、250 条 7.61 ms、1000 条 109.12 ms。每档预热一次、采样七次。原始诊断 /tmp/qwenpaw-267-reconcile-before.json。该结果不声明生产浏览器延迟，修复目标仅消除已验证的重复全表扫描。

优化结果：保持 sameMessage 不变，索引 scope 与可靠身份键，候选位置去重但保留同一记录重复出现的歧义语义；无 live 数据时直接返回历史，避免初次历史加载建立无用索引。使用原实现与新实现作 2000 组确定性输入对照（seed=267，两个 settled 状态），输出一致。原实现只作为 /tmp 隔离对照，未添加到产品或测试中。

同形 Node 七次采样中位：50 条 0.29 ms、250 条 0.61 ms、1000 条 1.97 ms；相应基线 0.85/7.61/109.12 ms。仅代表合成同步计算；身份高度重复时仍可能退化，未承诺所有输入线性，更不代表浏览器历史秒开已通过。既有 liveProjection 用例补充别名同时命中不重复算候选、重复记录仍保持歧义；两文件 34 项通过，定点 lint 通过。结果 artifacts/acceptance/conversation/reconcile-performance-267.json。

§267 最终验证：加入无 live 快速路径后两文件再次 34 项通过（/tmp/qwenpaw-267-tests-final.log）；本轮应用 tsc --noEmit 退出 0（/tmp/qwenpaw-267-types.log）。未运行 build。

## 268. 插件提交及只读查看器边界复核

- [x] 检查主页面插件 submit 绑定、welcome/card 回调、请求配置捕获与工具卡片 owner。
- [x] 检查只读查看器只创建 history reader，并仅提供本地复制/预览等读取能力。
- [x] 在 §267 收敛实现变更后，定点复验实际 OpenUI action 导入、插件文件提交、canonical 提交与只读读取/复制路径：两文件 6 项通过、84 未选中（/tmp/qwenpaw-268-boundaries.log）。

OpenUI 测试调用仓库现有 dispatchAction 实现，校验仅提交目标 form、使用 canonical scope、切换冻结时拒绝、保留编辑草稿。welcome/card 两入口传递附件内容，卸载后的保存回调不会再次发送；host submit 拒绝其他 Agent 与 runtime alias。只读 viewer 的两项覆盖复制预览及显式目标加载/分页，不注入发送/停止命令。此为 jsdom 集成证据，不伪装为已安装 OpenUI 插件的真实浏览器验收。

源码检查还确认 settings 捕获值覆盖插件转换后的宿主配置，工具卡片命令同时检查 signal、runtimeSessionId 与已观察 toolCallId。插件自行发起的外部副作用不属于本次宿主沙箱承诺。当前文件哈希与范围 artifacts/acceptance/conversation/plugin-boundaries-268.json。本轮无产品或测试修改，整体评审及 FC22 仍未完成。

## 269. 跨响应复用消息 ID 的重放内容丢失

- [x] 同形输入通过现有 backend materialize_replay 输出两条不同 turn 的同 ID 消息，前端 replay_end 后仅剩第二条；隔离探针 /tmp/qwenpaw-269-replay.json、/tmp/qwenpaw-269-result.json。
- [x] 扩展既有 liveProjection 测试验证两条均保留、后续 delta 指向当前 owner。
- [x] 前端连接内按 response+message 分隔存储，保留原始消息 ID 供历史收敛；不改后端。
- [x] 运行相关重放与核心回归并记录结果。

结果：回归先失败（两条只剩第二条），修复后 liveProjection/conversation/historyWindow 三文件 54 项通过。按响应隔离连接内存储，内容 delta 定位最近 owner；缺少 transcript position 时显示 key 亦隔离响应。首个响应头接管先到消息，避免重复展示和重复 context reset。原始 message.id 保留，后端未改。

另复验 ChatNext.firstHistory：输入区模块与执行状态同时 pending 时历史先可读、未准备好的插件发送仍受控，1 项通过。定点 lint 通过；应用 tsc --noEmit 退出 0。产物 artifacts/acceptance/conversation/replay-identity-269.json。该证据不等于浏览器首屏 ≤1 秒验收通过，FC31 仍未完成。

## 270. 重放消息经过主聊天收敛的集成验证

- [x] 检查 conversation runtime 按 record.key 合并、reconcile 按身份和轮次关联的实际路径。
- [x] 扩展既有历史为空时保留输出用例，验证跨响应同 ID 不同轮次消息在重放和后续历史刷新后均保留。
- [x] 核对记录顺序、历史确认后的内容替换和 key 稳定性；运行定点测试与 lint。

本轮仅扩展既有行为回归证据，不预先修改产品实现。

结果：扩展既有 conversation runtime 用例，同 ID 不同 turn 的两条重放回答均经 runtime 合并保留；后续历史确认逐条替换内容，三条记录（含用户输入）的 key 保持唯一与稳定。验证仅发送一次、恢复一次。该文件 9 项通过，定点 lint 通过。本轮无产品实现修改。产物 artifacts/acceptance/conversation/replay-convergence-270.json；不等价于真实浏览器/后端完整恢复验收，T08 与 FC31 仍未完成。

## 271. FC24 实际浏览器键盘焦点补充

- [x] 已有 Skills (2) 页：目录 Enter 展开，Tab 进入上一条按钮，Escape 关闭并回目录入口。
- [x] 执行过程 Enter 展开，连续 Tab 到工具入口，Enter 显示输入/输出，再收起工具与外层。
- [x] 输入区 Tab 到语音按钮，反向两次 Tab 到附件 input；截图确认可见 label 蓝色焦点边框。
- [x] 返回最新消息、清空侧栏搜索，核对 10 个 article、空输入；没有发送、上传、执行工具或改变偏好。

证据 artifacts/acceptance/conversation/keyboard-focus-271.json。截图仅工具输出目视检查，未保存图像文件。入口通过浏览器键盘 API 定位，未宣称完成从浏览器顶部开始的完整顺序遍历。实体设备、读屏及 200% 浏览器缩放仍未完成，FC24 保持开放；本轮不改产品与测试实现。

## 272. 附件入口大小限制提示对齐 main

源码对照：原版 Chat 的 attachment trigger 包含 chat.attachments.fileSizeLimit 提示；新版 ActiveConversation 仅显示添加附件，虽 addFiles 读取最新上传限制并拦截超限文件，选择前没有对应提示。

- [x] 入口订阅既有 uploadLimitStore，复用本地化文案显示大小提示，不增加后端查询或限制。
- [x] 扩展既有附件主页面用例，验证提示随限制更新、null 时移除。
- [x] 扩展现有超限行为测试验证真实边界（等于上限允许，多一个字节拒绝且释放门禁），运行定点回归与静态检查。

结果：原用例新增提示断言先失败；添加 uploadLimitStore selector 和复用 fileSizeLimit title 后，两个定点用例通过（47 未选中）。边界为 1 MiB 与 1 MiB + 1 byte，核对后者零上传、门禁已释放；原附件发送与迟到附件保留断言均保留。lint 与应用 tsc --noEmit 均退出 0。产物 artifacts/acceptance/conversation/upload-size-272.json。本轮未改上传 API、持久格式或后端。FC10 完整矩阵仍未关闭。

## 273. 无重复身份历史页的合并快速路径

- [x] 检查实际历史读取 limit=5（轮次/碎片由后端分页契约决定）、最多三页保留及进入列表前 mergeHistoryRecords 路径。
- [x] 隔离合成记录基线：50/150/1000 条，七次中位约 0.126/0.763/15.753 ms；非浏览器耗时，不代表首屏超时根因。
- [x] 仅对可靠 identity 无重复的输入直接保留原顺序，跳过原两两比较；重复身份保留原碎片算法。
- [x] 扩展既有身份用例、运行碎片历史回归，并与原实现做确定性数据对照。
- [x] 记录同形性能与检查结果，不将本优化宣称为 FC31 通过。

结果：快速路径只检查 identity 是否重复；无身份记录不因文本相同被合并。有重复 identity 时原碎片流程保持不变。与原实现 2000 组确定性输入（seed=273，多 scope、缺 ID、重复 ID 与文本碎片）输出及输入未修改性对照通过。既有身份用例扩展顺序和输入不变断言，historyWindow/conversation 共 27 项通过，lint 通过。

同形七次采样中位 50/150/1000 条约 0.004/0.012/0.083 ms；这是 Node 合成函数计算，不代表页面首屏数据，也未识别为既有慢请求根因。重复身份分支保留原复杂度；FC31 不关闭。首历史集成测试 1 项通过：输入区和执行状态 pending 不阻塞历史可读。产物 artifacts/acceptance/conversation/history-merge-performance-273.json。

## 274. 共享变更后的原版入口定向回归

- [x] 检查原版页面、ChatRouteGate、sessionSwitchStore 既有测试范围。
- [x] 在近期国际化与共享历史变更后执行原计划三文件命令（单 worker），177 项全部通过，退出 0，23.32 秒。
- [x] 保存对应实现/测试源码 SHA-256 与日志路径，未修改产品或测试。

原版页面测试包括发送、上传、快捷命令、恢复入口、canonical scope、附件丢弃状态与门禁接线。日志包含 jsdom getComputedStyle pseudo-elements 未实现提示；不是无警告或完整浏览器验收。没有用单测替代真实版本切换、设备输入与性能矩阵。产物 artifacts/acceptance/conversation/legacy-regression-274.json，日志 /tmp/qwenpaw-274-legacy.log。整体 T08 仍未完成，不修改首次默认版本门槛。

## 275. 实际页面缩放条件与富消息键盘页签

- [x] 尝试当前 IAB 原生 super+plus，前后 innerWidth=1280、innerHeight=720、devicePixelRatio=2、visualViewport.scale=1，未观察到缩放。
- [x] 富消息验收会话中，Mermaid 预览页签 ArrowRight 选中并聚焦源码、源码可读；ArrowLeft 恢复预览和焦点。
- [x] 恢复 Skills (2)，10 个 article、空输入；未发送、上传、触发工具或修改产品。

不能把 DPR=2 或 CSS 放大当作 200% 浏览器缩放。本次快捷键未生效，不推断所有浏览器/控制渠道都不支持；200% 验收仍缺可验证的实际缩放条件。富消息页签证据不等于长复杂内容性能通过。产物 artifacts/acceptance/conversation/zoom-keyboard-275.json，FC19/24/31 保持未完成。

## 276. 实时与持久消息位置字段的实际契约复核

- [x] 只读核对 TranscriptRecorder：单请求维护 message.id→ordinal，实时与终态 output metadata 仅 turn_id/ordinal；paging 补 turn_seq 并保留 original_id。
- [x] 当前未证实同轮同 ID 被赋予不同 ordinal 的实际生产路径，不为假设情形改产品收敛规则。
- [x] 修正 §270 既有主聊天重放测试：实时省略 turn_seq，后续持久历史添加 turn_seq，检查双响应输出、内容确认、稳定唯一 key。
- [x] 运行该文件及 lint，记录真实协议覆盖范围。

结果：将实时 turn_seq 从 §270 既有用例去掉，仅持久历史添加 turn_seq 后，主聊天两响应保留、各轮内容确认、key 唯一稳定与单次 send/resume 断言全部通过。文件 9 项通过、lint 通过。没有修改产品或后端。证据 artifacts/acceptance/conversation/transcript-position-276.json，不能扩张为新的真实恢复/性能验收通过。

## 277. 实际 OpenUI Renderer 依赖与现有组件验收

- [x] 核对仓库插件入口：OpenUI codeBlock/requestPayload/submit/theme/locale，Computer Use approval.render/host.fetch；本次所读入口没有 @agentscope-ai/chat 私有 Context 导入。Chrome 为独立设置路由，不冒充对话卡片。
- [x] 按 OpenUI 既有 package-lock 安装本地测试依赖，npm ci --ignore-scripts；不运行 npm test（其脚本包含 build）、不运行 build、不修改 package/lock 或后端配置。
- [x] 直接运行现有 OpenUIBlock 组件测试与 streaming/theme 相关用例；检查实际覆盖，不冒充新版宿主完整浏览器安装验收。
- [x] 记录依赖及验证结果、剩余宿主组合缺口。

结果：按 lockfile npm ci --ignore-scripts 安装 339 个包，退出 0，package/lock 无 git 修改。直接运行 OpenUIBlock/streaming/theme 三文件，24 项通过（12.02 秒）；没有运行插件 npm test、build 或安装后端插件。覆盖真实滑块、流式输入保留、主题/字体/焦点稳定、重复提交抑制、拒绝重试、链接过滤及样式释放。

实际 Renderer 已运行，但自身测试的 host 回调仍为替身且 CSS 为现有虚拟测试样式；§268 的真实 dispatch 与新版宿主证据是另一段，不能把分段证据冒充完整组合浏览器验收。记录 artifacts/acceptance/conversation/openui-renderer-277.json；FC22 与整体 T08 继续开放。

## 278. 实际插件宿主组合前置条件与身份语义

- [x] 核对 OpenUI manifest：entry.frontend=dist/index.js，当前产物不存在；§277 的依赖安装不生成产物。未运行 build、未通过其他构建命令绕过约束、未安装后台插件。
- [x] 核对新版 RichMarkdown：代码块公开 sessionId 来自 context.chatId（canonical），OpenUI dispatchAction 原样将它交给 chat.submit。
- [x] 核对审批插件：sessionId 来自 PendingApproval.session_id，是审批后端路由标识；通过 requestId 绑定 owner.executePlugin，不作为聊天主键。

现有插件公开字段名称保留，但两个语义在宿主各自边界由明确来源构造，不新增全 SDK Context 兼容层。现有源码/组件/action 分段证据不能替代安装产物后的真实组合验证；FC22 继续开放。产物 artifacts/acceptance/conversation/plugin-host-prerequisites-278.json。尚未收到的构建许可不因自动继续而视为批准；该前置条件不阻止继续其他独立开发与验收。

## 279. 补齐显式消息动作覆盖契约

源码确认：actions/requestActions.add 仅追加；dispose 只能撤销注册。ConversationTimeline 的复制与分叉直接创建，当前不支持方案 §11.4 要求的按明确 ID 移除/替换。整卡替换不能替代单动作控制。

最小方案：新增 actions.override/pluginId,target,replacement 与 requestActions.override，target 为 {builtin: copy|fork} 或 {pluginId,id}，replacement 为 ChatActionSpec 或 null（隐藏）。保留现有 add 的顺序和重复 ID 行为；覆盖独立注册，最新目标覆盖生效，dispose/disposeAll 恢复前一层。只有当前存在的动作才应用覆盖，不从覆盖注册创造不具备能力的分叉。仅新版消费，只读 viewer 不消费；替换仍通过既有隔离、数据副本与 action 反馈路径。

- [x] registry、公开类型与 host API 同步，撤销生命周期回归。
- [x] 新版内置/插件动作消费覆盖，空动作栏无空更多入口；不改变普通注册。
- [x] 验证请求/回复隔离、覆盖优先级/撤销、不可用分叉不复活、异常 renderer 回退。
- [x] 文档说明、定点测试、类型与 lint。

结果：已实现公开 override 方法与独立 action.overrides 注册列表；仅新版按明确 target 消费。原 add 列表不变，注册/注销沿既有审计与生命周期；隐藏全部动作时 CSS 不显示空更多入口。源码类型与 SDK README 同步。初始三文件 61 项通过，补异常 renderer 回退后最终 host/timeline/viewer 三文件 91 项通过。首次类型检查的测试查询 exact 参数不合法、首次 lint 的链式换行问题均已修正；最终 tsc --noEmit、定点 lint、diff check 通过。故意抛错 renderer 会产生 jsdom 错误日志，但回退断言通过。

实页 Skills(2)：原 10 复制/3 分叉；仅隐藏回复动作后剩 5 复制/0 分叉、5 空动作栏隐藏；上层替换产生 5 个 custom-copy，点击获得 default/canonical chat/对应 turn，修改 detached output 不改最后正文。注销上层回到隐藏层，全部注销恢复 10/3、10 篇消息及空输入。临时注册与回调探针清理，无模型请求。证据 artifacts/acceptance/conversation/action-overrides-279.json。本项补齐显式动作替换/移除缺口，不等于 FC22 实际安装插件或 FC31 性能验收完成。

## 280. 输入区内置控件替换边界待确认

- [x] 核对当前公开 sender.set/addPrefix/addTrigger 与主页面 toolbar 组装。
- [x] 核对设置所有权：ConversationModel 随挂载创建/refresh/dispose controller；BackendConversationSettings 内部加载目录、选择默认模型并保存，审批/backend controls 从控件回传到提交准备。
- [x] 一次仅询问一个范围问题：本期是否包含发送、停止、模型等内置控件替换；若包含，先拆开状态/命令所有权和展示，否则仅自定义工具扩展。
- [x] 用户明确包含内置控件展示替换；提交、停止和配置状态归宿主。实施清单见 §284。

目前没有复现现有页面发送失败，本节是替换扩展的架构风险，不能把风险描述当成已确认产品缺陷。直接覆盖整个 toolbar 会卸载配置逻辑，因此不先发布这样的接口。当前输入、配置和发送行为未修改；其他独立验收仍可继续。证据 artifacts/acceptance/conversation/composer-extension-scope-280.json。

## 281. 动作覆盖异步卸载与重新注册回归

最小方案：扩展 §279 既有 Timeline 行为用例，验证覆盖动作在异步回调未结束时卸载、同插件重新注册以及旧回调拒绝后的 UI 隔离；验证失败 renderer 被同插件新注册替换后恢复。没有已确认产品缺陷，不预先增加生命周期兼容层。

- [x] 扩展既有行为测试，验证重复点击抑制、卸载恢复、旧回调不污染新注册。
- [x] 验证同插件失败 renderer 重新注册后正常显示。
- [x] 定点测试与 lint，记录结果及范围。

结果：扩展既有 Timeline 用例，1 项通过、13 项未选择；重复点击、异步卸载后同插件同 action ID 重新注册、旧拒绝不污染新按钮及失败 renderer 重新注册恢复均通过。故意抛错 renderer 仍产生预期 jsdom 错误日志。定点 lint 通过，定点格式检查发现换行后已修正；未改产品或后端、未构建。证据 artifacts/acceptance/conversation/action-lifecycle-281.json。本项不代表 FC22 安装插件组合验收完成。

## 282. SDK 会话身份与审批请求作用域静态核对

- [x] 核对真实 NextRouteContent→bindConversationSession→host hooks 路径，canonical ID 与执行 ID 分离，路径改变时旧绑定返回 null，旧清理不能移除新绑定。
- [x] 核对 PluginApproval→bindApprovalRequest→hostFetch→executePlugin 路径：冻结 agent、校验执行 session、统一在途门禁；卸载 abort 后实际 promise 结束才释放 lease。
- [x] 阅读既有 hooks/fetch/approval 用例的断言，避免把已有覆盖重复执行当作新验收。
- [x] 记录累计资源限制和实页验证边界。

静态检查未确认新的会话串用缺陷；本节未运行测试，不能称实测通过。审批 owners Map 的 retired request ID 保留至浏览器模块生命周期结束，没有淘汰上限；保留用于拒绝迟到插件回调，不能无依据添加固定超时清理。本项作为资源限制登记，不将未量化影响定级为确认阻断缺陷。实际鉴权审批组合仍受 B08 限制，整体评审未完成。证据 artifacts/acceptance/conversation/sdk-scope-inspection-282.json（含所读文件 hash）。

## 283. Chrome 连续键盘导航与验收条件复核

- [x] 核对 FC02 来源：useCommandTrigger 从后端 /loops 获取执行模式；前端 sender suggestions 注册不能替代真实插件模式验证。本次没有注入假目录或发模型请求。
- [x] 检查 Chrome 已公开能力：viewport 仅 set(width,height)/reset，没有真实页面缩放 API；未改变用户缩放或以 DPR/CSS 放大代替 200%。
- [x] 实页连续 Tab：页头→消息复制/分叉→执行折叠→引用→后台任务/上下文→模式/模型/目录/审批→附件→编辑器→语音。26 个页面控制点均有正尺寸、与视口相交且匹配 focus-visible。
- [x] 语音后焦点离开页面，BODY 激活；下一次 :focus 查询没有匹配，未盲重试。禁用终端/空输入发送未进入顺序。10 篇历史和空编辑器保持，无发送/上传/偏好改变。

产物 artifacts/acceptance/conversation/keyboard-sequence-283.json。附件 input 透明而 label 可视的样式未在本节重复验证，不用 input opacity=0 推断缺陷；已有 §271 截图证据单独保留。本节补充主聊天连续键盘链路，不代表全站导航、屏幕阅读器、真实 200% 缩放或 FC24 全部完成。FC02 仍缺实际后端插件模式。

## 284. 输入区内置控件展示替换（用户已确认）

用户授权：包含发送、停止、模型选择等内置控件展示，提交、停止、配置状态仍由 QwenPaw 统一管理；历史优先可读。

最小实现：公开 sender.renderControl(pluginId, target, renderer|null)，首批 target=send/stop/model。renderer 接收只读 label/disabled/pending、defaultControl 和宿主 activate；不暴露 runtime、可变配置对象或直接持久化接口。模型 activate 打开宿主管理的模型设置，选择、思考、OAuth 和保存仍留在宿主。插槽位于控件展示层，不能包裹并卸载配置 owner；不实现整个 toolbar 替换。沿既有 registry 最新注册优先、撤销恢复、错误/挂起回退。旧回调在替换、卸载后失效，disabled 在调用时复查。只在新版消费，只读 viewer 不消费。

- [x] 公开类型、registry、host API 与文档同步。
- [x] 发送/停止接入宿主动作，重复点击和过期回调受限。
- [x] native/backend/Advisor 模型入口接入；替换展示不停止配置加载或默认选择。
- [x] 扩展现有组件与 SDK 测试，覆盖隐藏/恢复、失败回退、状态变化和迟到调用。
- [x] 历史优先回归、定点类型/lint 与必要实页验证；未验证项如实登记。

结果：首批 send/stop/model 展示插槽已实现，native/backend/Advisor owner 保持挂载，模型配置继续由宿主管理。第一组 6 文件 77 项通过（含历史优先、隐藏模型后的加载/默认选择、发送晚编辑保护）；新增停止/失败与挂起回退/Advisor 场景 3 项通过、53 未选中。停止用例先前同步断言与 Advisor 连续点击未等待宿主 activation 的测试时序已修正；未删行为断言。应用实际类型检查 tsc -p tsconfig.app.json --noEmit、定点 lint、diff check 均通过；根 tsconfig files=[] 的检查不当作应用类型证据。故意抛错 renderer 和已有 jsdom 样式警告仍出现。

Chrome 实页公开 API 替换发送与模型入口，模型按钮打开原宿主配置；撤销恢复，旧 activate 不重新打开对话框或发送，10 篇历史和空输入保持。临时注册/探针清理，无模型请求或配置保存。公开 README 与架构说明同步。产物 artifacts/acceptance/conversation/composer-controls-284.json。没有改后端、build、commit/push；整体 T08、真实安装插件和 FC31 未完成。

## 285. 历史首屏与视觉整改（用户截图反馈）

目标：历史优先可读继续作为性能首要门槛；当前基础样式不视为最终交付。参考用户提供的折叠截图，执行过程采用轻量文字摘要和箭头，展开后才展示具体记录；最终正文不折叠。没有可靠时间不编造；没有可靠过程/最终分类不按文本位置猜测。

- [ ] 以真实页面记录首屏请求/渲染证据，确认可优化阻塞点。
- [x] 修正消息角色层级、间距、正文行宽和滚动条；保留宽布局与窄屏能力。
- [x] 执行摘要移除工具名/状态堆叠，采用耗时优先摘要、异常提示和分层展开。
- [x] 输入区降低控件视觉噪音、调整工具区层次；保留已有操作及键盘可达性。
- [ ] 同一数据的前后截图、桌面/窄屏实测与必要行为回归；不以 CSS 已写或单测通过代替视觉验收。

### 285.1 用户纠正：整轮过程合并折叠

用户明确指出 MODE_239_DONE 的两个执行过程和中间回复应一起折叠。调整展示投影：同一可靠 turn/source 内，在后续思考或工具执行之前的 assistant 文本属于过程展示，合入一个外层入口；最后执行之后的正文保持可读。用户消息、未知交互卡、不同轮次/来源隔开，不修改持久消息、不按文本相似度分类。缺少 turn 身份仍保留可见正文并登记限制。

- [x] 修改过程投影，保持过程正文原顺序和工具二级折叠。
- [x] 既有 viewer 测试覆盖中间文本、最后正文、不同轮次、未知交互卡和缺失身份；主聊天及只读复用。
- [x] 实页 MODE_239_DONE 复现验证，记录最终形态与未满足项。

结果：ExecutionViewer 48 项通过（包括新增整轮中间文本折叠的主聊天/只读场景与身份/交互卡边界）；此前 Composer 与 firstHistory 同组通过。耗时超过一分钟以分钟/秒显示，观察计时与服务端计时来源继续区分。分钟显示定点测试最初缺少真实 i18n 实例导致插值未解析，已通过局部 Provider 修复测试环境，未修改运行时 fallback 掩盖问题。

MODE_239_DONE 实页从两个入口修正为一个“执行过程 · 5”，中间文本隐藏、最终完整回复可读；展开后按原顺序显示思考、过程回复、get_goal、思考、update_goal、思考。二级记录默认收起，无发送请求。截图 artifacts/ui-comparison/conversation-285/mode-collapsed-verified.jpg 和 mode-expanded-1440.jpg。此历史缺少可靠整轮耗时，保留步骤摘要。Greeting 的 1440/768/390 截图已保存，窄屏未发现页面水平溢出。

性能仍未验收：IAB 开发服务刷新从导航到历史 article 渲染后双 RAF 为 2098.2ms；history 请求 138.4ms；auth 请求结束到 resolve 请求开始约 646.6ms。数据为单次开发环境样本，article 探针尚未检查滚动视口相交，不代表完整 FC31 矩阵或生产构建性能。启动模块依赖为候选等待因素，未完成隔离因果验证，不据此改鉴权边界。另一次点击会话探针未记录起点，结果无效、不计入性能结论。

Chrome before-1440.jpg / after-1440.jpg 的会话发生变化，不构成同数据前后比较；仅 isolated 命名的响应式截图和 MODE 修正截图有效。同数据前后视觉矩阵、首屏达标、真实插件组合等整体验收仍未完成。

本节最终应用类型检查 `tsc -p tsconfig.app.json --noEmit`、4 个变更 TS/TSX 文件定点 ESLint、diff check 通过；未 build、未改后端、未提交或推送。

## 286. 页面完整性和视觉（2026-12-15）

用户暂停 FC31 性能工作。上一轮整轮执行折叠已通过指定会话实测。按原方案保留所有入口和插件契约，沿用真实 Skills (2) 会话比较。

- [x] 页头整合目录、工作区、终端、刷新与后台任务，保留可访问名称、禁用原因、键盘收起和错误反馈。
- [x] 消息时间/操作同排，保留复制、分叉、插件动作与触屏入口。
- [x] 编辑器下方精简附件、语音、发送和窄屏工具入口，检查长内容和展开态。
- [x] 定向行为测试、应用类型、lint 与桌面/平板/手机实页核对，记录缺口。

- [x] 同一实页可见路径和胶囊重复。普通文本引用按原位置展示，保留原文复制、无预览降级及富文本渲染，验证预览/失败/会话隔离。

### 实施与验证

- 页头合并目录、后台任务、工作区、终端、刷新及版本切换。宿主仍控制切换，插槽不可用时保留原工具栏。默认标题单行省略，保留完整标题提示。
- 消息时间与操作同行，鼠标模式用户时间靠右。普通路径引用就地显示，原文仍可复制。复杂 Markdown 保留原渲染和附加预览入口，可能仍同时出现路径和胶囊。
- Skills (2) 实页检查 1440×900、768×1024、390×844，均无页面横向溢出。检查目录和任务面板、Esc、手机宽度展开工具、396 字草稿、空输入禁发、欢迎页和六个斜杠命令。未发送消息。截图见仓库 artifacts/ui-comparison/conversation-286/。
- 10 文件 196 项串行和双 worker 复跑均通过。首次双 worker 有一例第二次引用未写入，实页按按钮引用再用 Alt+Shift+Q 成功追加两份，已清空草稿。原因未确定，保留偶发失败记录。应用 tsc --noEmit、定点 ESLint 和 git diff --check 通过。
- FC31 暂停。本轮只覆盖浏览器宽度模拟，未覆盖真机输入法、真实插件组合及所有主题，未执行 build。未改后端，未提交或推送。

## 287. 执行明细层级和时间兜底

- [x] 执行明细区分思考、文件、搜索、命令和自定义工具。保留状态、异常、独立工具耗时与展开卡片，摘要不输出命令参数和文件目录。
- [x] 无效整轮耗时回退到步骤数。保留 B06，不用消息时间推算耗时。
- [x] 主对话及只读回归、样式实页核对、类型和 lint。
- [x] 实页发现内置卡重复折叠。仅在新版 legacy 渲染器已展开时复用外层开关，验证卡片内容、原始模式、独立卡片默认行为。

验证结果

- Skills (2) 的历史执行在展开后显示思考、执行命令、思考。命令下原有第二个内置卡开关已移除，点击该步骤后直接看到 Output，实测该步骤内 details 数为 0。收起整轮后仅有摘要，最终正文保留。截图 artifacts/ui-comparison/conversation-287/steps.jpg、tool.jpg（移除重复折叠前）、tool-result.jpg（最终状态）。未发送消息或运行命令工具。
- 仅 ConversationLegacyToolRenderer 提供 ToolDetailContext。独立 ToolCardShell 保留原行为。只读查看器不接入交互工具。热更新期间曾见原始输入输出降级，整页刷新后内置卡恢复，未证明所有插件热替换场景。B06 与 FC22 仍开放。
- 首次 7 文件并行 149/151，两个页面测试未在等待期内找到编辑器或正文，提前退出导致两个未请求模块的清理异常。清理只拒绝已请求模块，未放宽断言或等待。7 文件串行 151/151，最终两页面并行复验 47/47。无法认定首次超时根因已消除。定点 ESLint、应用 tsc --noEmit 和 git diff --check 通过。未 build、未改后端、未提交或推送。首屏性能验收按要求继续暂停。

## 288. 富文本排版和输入区常驻操作

- [x] 复核前端富消息渲染验收。主聊天和只读查看器使用相同 Markdown 排版，表格保留语义和对齐，宽表本地滚动，避免影响代码插件和公式。
- [x] 附件入口移出折叠工具区，窄屏工具展开后保持附件、语音、发送在同一行。保持工具挂载和配置状态。
- [x] 验证表格、代码操作、图表预览、窄屏工具开关和原有上传测试。首屏性能继续暂停。
- [x] 320px 页头孤立换行、图表操作栏超出用户气泡 21px。修正后实页复查。
- [x] 窄屏目录定位成功自动收起，失败保留重试，旧请求不能关闭重开的目录。

实页记录

- 同一真实会话「前端富消息渲染验收」，1280 桌面和 390 手机宽度下，助手表格由 66px 分别调整为 932px、304px。保留语义表格、列对齐、公式、代码和 Mermaid 预览/源码切换。附件入口不随配置面板收起，展开后操作行位置稳定。
- 320×568 下修复页头换行和用户气泡内 167px 宽代码块的工具栏裁切。宽图和长代码保留局部横向滚动。窄屏点击目录定位后 aria-expanded=false、目标可见；旧请求、失败重试由测试覆盖。恢复原视口和 Skills (2)，未发送消息或上传文件。
- 截图 artifacts/ui-comparison/conversation-288/{before,desktop,before-mobile,mobile-final,mobile-tools,small-navigated,small-jump-final}.jpg。两组测试 143 + 17 项通过，覆盖主聊天、只读、附件提交、工具区、代码块和目录。日志 artifacts/acceptance/conversation/{288-ui,288-nav}.log。应用 tsc --noEmit、变更 TS/TSX 定点 ESLint、git diff --check 通过。
- 浏览器为模拟宽度。本轮未实测真机、暗色主题、复杂宽表与外部插件组合。首屏性能继续暂停。未改后端、未 build、未提交推送。

## 289. 深色主题与复杂表格键盘验收

- [x] 查看真实深色 Skills (2) 和前端富消息渲染验收，检查桌面和 390 宽的正文、图表、公式、引用、工具面板。恢复跟随系统勾选和原会话。
- [x] 复用当前 Vite 服务和实际主聊天/只读组件，用临时本地样例测八列、长字段、链接、键盘与窄屏。测试后删除临时入口。
- [x] 按实测修正横向滚动可达性，检查宽窄切换、样例外的回归、类型和 lint。不改后端，不测首屏。

- 原实页深色主题与恢复后的截图位于 artifacts/ui-comparison/conversation-289/{dark-chat,dark-rich,dark-mobile,dark-tools,system-restored}.jpg，原「跟随系统」菜单勾选、原视口、Skills (2) 与空草稿已复核。
- 合成样例在本地 Vite 内分别引入 ConversationMarkdown 与 ConversationReadonlyMarkdown，八列两行，包含首末列链接、数字右对齐、普通与长路径。390px 窗口内滚动区 348px、内容 972px，页面横向溢出 0。Tab 到容器后右键只滚动首表 40px，再经两链接到末端 624px 并进入第二个表格。1280px 窗口下滚动区和内容均为 1058px，tabIndex 回到 -1。短路径 src/components 不换行。原真实会话两列表格在桌面和 390px 下无额外焦点或横向滚动。合成样例截图 wide-adjusted.jpg、wide-dark-final.jpg 和 wide-desktop.jpg，临时 HTML 已删除。
- 5 文件 123 项通过，覆盖表格尺寸变化、方向提示、卸载释放、Markdown 降级、公式、时间线及 i18n。日志 artifacts/acceptance/conversation/289-tables.log。应用 tsc --noEmit、定点 ESLint、git diff --check 均通过。浏览器宽度模拟不覆盖实体触控设备、Safari、读屏和真实 200% 缩放。未改后端、未发送消息、未 build、未提交推送。FC24 与整体 T08 继续开放，FC31 按用户要求暂停。

## 290. 输入候选与键盘交互

- [x] 真实 Skills (2) 复现 / 从首项向上到末项、@ 20 项均未跟随；390 宽度路径横向溢出 119px。
- [x] 候选滚动限制在列表内部，长路径可读，保留插件自定义展示。键盘选择、候选替换、空结果和失败退出应可验证，输入法与未决请求仍不意外发送。
- [x] 桌面、手机宽度复验，恢复空草稿；执行定向测试、类型及 lint，不发消息。
- [x] 真实引用详情被编辑器裁切，改为独立详情弹窗。核对预览目标、取消与编辑保存、删除、撤销。避免上一条插入的延迟光标操作干扰下一次输入。
- [x] 320×568 长草稿与工具同时展开时限制面板高度，确保候选标题、关闭和键盘选择可见。

桌面 / 从首项上移到 /goal 时列表滚动 72px，下移回首项归零。390px 下 @ 最后一项可见，横向溢出归零。320×568 长草稿和工具同时展开时可见候选标题、关闭按钮及第 20 项。真实页验证引用编辑、非法输入拦截、保存、删除和撤销，已清空测试草稿。预览目标由测试替身验证，未打开真实文件。截图见 artifacts/ui-comparison/conversation-290/ 下 small-long-final.jpg、reference-final.jpg、files-after.jpg。

修复 Lexical 尚未提交时快速修改可能丢字的问题。5 个文件 121 项测试通过，日志 artifacts/acceptance/conversation/290-final.log。定向 ESLint、两份 Less 的 Prettier、应用 tsc --noEmit 和 git diff --check 通过。未发消息、未上传、未执行 build。外部插件实装、真机输入法与 Safari 仍待验证，T08 开放，FC31 暂停。

## 291. 消息正文内的文件引用

- [x] 混合 Markdown 仅在用户正文文本内就地展示引用，保留代码、链接、编辑器行号与文件解析作用域。
- [x] 核对复制原文、分叉回归、只读查看及窄屏表现。验证前端类型、样式和组件测试。FC31 保持暂停。

混合正文沿用 Markdown 原始位置，把对应普通文本内的引用替换为胶囊，跳过链接及代码。原文不变，保留相对目录解析和取消逻辑。无法匹配完整文本范围时保留 Markdown 文本，不另附按钮。首轮只读渲染模块初始化异常已拆分模块并复验。类型检查发现按钮 value 应为字符串，已修正。

临时本地 Vite 样例使用 ExecutionViewer，320px 消息容器横向溢出 0，文件名截断且完整名称可访问。a.ts 点击核对回调，未读取真实文件。截图 artifacts/ui-comparison/conversation-291/inline.jpg，临时 HTML 已删除。4 文件 89 项通过，含 Windows 引用、原文复制、分叉确认、只读、Markdown 失败及插件回退，日志 artifacts/acceptance/conversation/291-final.log。应用 tsc --noEmit、定向 ESLint、Prettier 及 git diff --check 通过。未发消息或创建分叉，未验证外部实装插件、真机 Safari。T08 仍开放，FC31 暂停。

## 292. 空会话短屏欢迎与消息滚动

- [x] 复现 320×568 输入区就绪后欢迎页自动向下 71px，向上阅读出现无消息的“回到最新消息”遮挡快捷提示。
- [x] 空会话保留自然阅读位置，离开欢迎页后恢复消息跟随，兼容插件整页替换。
- [x] 仅收紧新版短屏默认欢迎排版，验证窄屏和桌面、提示词、历史重试及插件回退。

- [x] 新会话仅有模型上限时显示上限，避免空占位，保留已有会话管理命令和用量切换。

欢迎页从顶部阅读，不启用历史跟随或最新消息按钮。新版默认内容使用独立短屏样式，整页插件不套用此样式。实页 320×568 欢迎内容 346px、视口 346px，滚动 0。390×844 两个提示可见。568×320 横屏内容 220px、视口 121px，可手动滚至 99px，无最新消息遮挡。实页从空白进入前端富消息渲染验收，到底距离 0，手动上滚后距离 720px，点击回到最新消息后归零。从 Skills (2) 新建任务后欢迎页滚动 0。

桌面无使用记录时显示最大上下文长度 991.8K tokens，标题保留精确值 991,808。截图 artifacts/ui-comparison/conversation-292/short-final.jpg 和 desktop-final.jpg。最终 5 文件 93 项通过，见 artifacts/acceptance/conversation/292-final.log。应用 tsc --noEmit 通过，之后补了间距与文字换行，最终 ESLint、Prettier、git diff --check 通过。未实际发送快捷提示或更改模型，未改原版页面。浏览器尺寸模拟不含真机键盘、Safari 和外部插件实装。T08 未关闭，FC31 保持暂停。

## 293. 上下文用量与管理操作

- [x] 实页 Skills (2) 复现详情撑高输入框、审批控件换行、压缩和新对话按钮紧贴。
- [x] 用量改为独立浮层，区分上下文比例、本轮用量和缓存命中，保留无数据、禁用、原命令和空闲检查。
- [x] 验证桌面、短屏、Esc 和焦点、会话切换、命令回归。浏览器只查看，不执行压缩或清空，不更改后端。

仅新版改用点击浮层。用量入口保留上下文比例、本轮 token 和估算标识，可访问名称包含上下文标签。无统计仅有已知上限且无命令时仍为静态文本。上下文详情按有效上限重新计算，缓存未上报时保留未上报提示。命令共用原 owner 和禁用检查。关闭、Esc、外部点击、切换会话及收回可用数据均核对。横屏按触发器上下空间约束面板高度，内部滚动。原生 details 版本命令按钮紧贴，已改为有间距的两个按钮，手机高度 44px。

实页 Skills (2) 390×844 打开前后输入顶部 612px、消息区高 526px 均不变。568×320 浮层内容从 y=27 到 153，Tab 将内部滚动移到 158.5px，两命令均可见，Esc 返回入口。切换到 MODE_239_DONE 后浮层关闭，561 tokens 换为 36.4K，缓存从 49% 换为 65%，返回后原用量恢复。证据 artifacts/ui-comparison/conversation-293/ 下 desktop-before.jpg、desktop-open.jpg、phone-final.jpg、landscape-top.jpg、landscape-commands.jpg、mode-usage.jpg。未真实执行 /compact 或 /new。

首轮空 Popover 内容导致触发失败，已修复。jsdom 无法完成 AntD 入场动画，组件断言展开状态、内容与关闭卸载，浏览器核验可见性。连续引用曾出现第二次快捷键未追加，已防止上一帧聚焦抢占新选区，测试等待上一帧后核对选区及追加。最终三文件 88 项通过，日志 artifacts/acceptance/conversation/293-verified.log。定向 ESLint、Prettier 和 git diff --check 通过。FC06 非空清理、FC22 实装插件、FC24 真机与 T08 总验收仍开放，FC31 暂停。

应用最终 tsc -p tsconfig.app.json --noEmit 退出 0。

## 294. 新版模型与思考设置

- [x] Skills (2) 桌面模型入口展开后消息区 495px 缩到 351px。320×568 下模型列表、关闭按钮位于工具栏可视区之外。
- [x] 仅替换新版原生 QwenPaw 展示，保留宿主控制器、模型目录、授权、免费模型确认和插件入口。支持返回、关闭与重试。
- [x] 验证桌面和手机宽度搜索、输入区位置及草稿、Esc、插件和模型回归。浏览器不选择模型、不修改思考设置。

新版 QwenPaw 原生模型控件改用 OsModal，内置思考调节和可返回的模型目录。保留原版页面和共享选择器。实测发现目录反复变回正在加载。原 onPick 随父组件每次渲染变化，导致 useModelSelectorData 的依赖变化，目录加载后再触发请求。改为依赖稳定 load 函数的回调，按当前目录打开周期核对授权与确认结果，返回后不继续迟到的授权请求。对话持有配置控制器，插件仍可替换入口。

Skills (2) 桌面开启前后历史区均为 495px，编辑器顶部 594px。目录内滚动实际到达 197/197px；搜索 Qwen3.8Max 只剩一个匹配，空结果和清空后恢复均验证。320×568 目录宽 304px、高 524px，长名称换行，无横向溢出。568×320 目录内可滚区域高 148px。返回后焦点落到更换模型，Esc 后回到原入口。草稿保留后清空。截图 artifacts/ui-comparison/conversation-294/ 下 before.jpg、settings.jpg、catalog-final.jpg、mobile-final.jpg、landscape.jpg。

初次测试受 jsdom 模态框动画未完成影响，测试环境禁用动效并保留可见性断言。3 文件 73 项回归通过，日志 artifacts/acceptance/conversation/294-final.log 包含插件故意抛错的恢复场景。实页仅查看和筛选，未发送消息、实际切换模型、重设思考配置或操作真实授权。其他后端与 Advisor 弹窗未在此节改造，FC22、FC24、T08 仍开放，FC31 暂停。

最终应用 tsc --noEmit、定向 ESLint、Prettier 与 git diff --check 通过。

## 295. Advisor 与其他后端模型入口

- [x] 核对默认展开、插件隐藏后残留、后端表单挤占输入工具栏及智能体级范围提示。
- [x] 统一为默认收起的智能体设置弹窗，保留宿主加载、写入、禁用、错误重试和插件替换语义。
- [x] 定向验证两种配置、跨智能体迟到响应、隐藏与替换、失败和键盘关闭、窄屏长名称。不在真实智能体上写配置。

Advisor 和其他后端采用 AgentModelDialog 与 AgentModelField，共享新版入口样式、OsModal、可换行当前值和原生下拉，默认收起。入口隐藏或替换不卸载控制器，初始化与审批配置不依赖打开弹窗。保留智能体级范围说明，不可用的历史模型或推理强度显示禁用项，选择新值前不更改。保存时关闭面板仍由宿主持有在途操作，失败后页面可见提示，重试只重新读取。未改变默认模型的既有初始化规则。

本地 Vite 临时展示样例仅挂载上述两种展示组件，使用合成数据，不访问真实智能体配置。320×568 下两行标签均可见，Esc 后焦点回入口；568×320 横屏调整滚动留白后 Tab 到最后一项仍可见完整焦点边框。桌面样例变更选择后字段更新。截图 artifacts/ui-comparison/conversation-295/ 下 advisor-desktop-final.jpg、advisor.jpg、backend-dark-final.jpg 与 landscape-final.jpg。临时页面已删除。

定向 Vitest 首轮两文件 13 项通过。新增关闭时 Worker 写入失败用例后首轮退出动画未结束，后续用例受未消费 mock 干扰。对该用例禁用模拟环境动画后四文件 32 项通过，日志 artifacts/acceptance/conversation/295-third.log。只验证了模拟写入和展示样例，未实际启用其他后端或切换模型。外部插件实装、真机 Safari 及 T08 整体验收保持开放，FC31 暂停。

最终应用 TypeScript --noEmit、定向 ESLint、Prettier 与 git diff --check 通过。

## 296. 输入区附件和失败恢复

- [x] 核实现有上传仅有等待、成功与异常，失败恢复依赖重新选择，状态文案缺少英文资源，多附件容器无高度上限。
- [x] 失败文件由当前页面私有持有，手动重试保持 ID 和顺序，核对大小限制、版本门禁、移除及迟到结果；成功、移除和卸载后释放重试引用。
- [x] 完成附件状态、缩略图与操作排版，验证混合文件、窄屏及重试后提交。仅用测试数据与替身上传。

仅在新版增加单文件重试。复用原图预览和本页上传门禁，保留顺序，不自动提交，不伪造进度。原先失败后需重选，受限高度下列表末尾错误不可见。多文件失败入口将焦点移至首个失败项的重试或移除按钮。大小超限不重传。真实网络失败若服务器已写入但回包丢失，前端无法保证服务器文件去重。

本地 Vite 临时样例 check-attachments-296.html 挂载真实 ConversationComposer，用合成的长文件名网络失败、图片成功、文档在途、35MB 超过 25MB 上限四项，无真实上传或发送。880×800 亮色由三列改为两列，320×568 亮色重试首项后 Enter 定位到移除报告.zip，列表 scrollTop=155，页面宽 320，移除后提示消失。320×568 暗色仅核对附件区域，临时样例已删除。artifacts/ui-comparison/conversation-296/ 下 wide、mobile、retry 是第一轮，wide-final、mobile-final、locate、dark 是复验，均为 jpg。截图不是整页验收。

定向 vitest 四文件 123 项通过（attachments、ConversationComposer、ChatNext、i18n）。首轮新测试重复关闭模拟流，去除多余清理后通过。日志见 artifacts/acceptance/conversation/296-test.log。定向 ESLint、tsc -p tsconfig.app.json --noEmit 和 git diff --check 均通过。

## 297. 整页持续验收清单（与 v2.4 和工作区 design.md 配套）

首屏性能保持暂停。已有局部证据见 §286–296，以下整页复核独立记录，不能由单测替代。仅限已授权的前端范围。按用户补充要求持续执行，不照搬工具页卡片布局。§298–306 提供分场景证据，最终整页验收仍需汇总各场景并复核缺项。

- [ ] 按阅读、输入、发送、停止四条主路径检查标题、消息、输入区与模型入口的层级和对齐。参考 Codex 渐进披露、Multica 操作分组、shadcn/ui 与 AI Elements 组件组合。低频项可发现、键盘可达，精简后逐项核对 main 能力，排查重复入口、孤立计数、漂浮操作、无效留白、叠框和详情挤占答案。
- [ ] 沿用暖中性色、语义 token、品牌橙与独立成功/警告/错误语义，复用现有组件、字号、间距、焦点、图标、按钮、菜单、弹窗。新模式记录原有不足，不整套引入依赖。
- [ ] Advisor 与其他后端同规则复验长名称、插件隐藏后布局、保存中关闭和失败重试。
- [ ] 实际渲染留同场景桌面和窄屏前后证据，记录入口、视口、主题、输入方式、真实或合成数据。覆盖空态、长对话、流式、停止与重试、代码块和表格、工具详情整轮折叠、滚动定位、输入增高、键盘焦点及暗色。
- [ ] 检查横向溢出、遮挡、跳动、抢滚动。附定向测试和静态检查、可见改善、未验证项与风险。

## 298. 流式阅读与停止恢复

- [x] 以新版 ChatNext 和合成历史、流、停止响应验证贴底跟随、轻微上滚、回到底部、输入增高和停止失败重试。
- [x] 按观察结果修复阅读位置与失败展示，保留插件入口和宿主状态边界。
- [x] 桌面及窄屏对照、键盘与暗色核对、定向回归和静态检查。

本地 Vite 临时 check-298.html 使用 ChatNext、MemoryRouter、AuthStatusProvider 和真实前端 createConversationRuntime，10 轮合成历史，模拟 transport 通过 ReadableStream 分两次传入同 ID 的完整 message，第一次停止抛长请求编号错误，第二次停止发 terminal。仅模拟运行时提交，未真实发送或停止任务。无外层导航和版本宿主，不能代表完整应用所有插件组合。测试页底部有 34px 驱动按钮，截图仅截应用部分，测试页已移除。

- 390×844 第一段贴底 scrollTop 2372，上移 24px 变 2348。原 48px 容差在第二段后拉到 2492，收紧至 1px 后保持 2348，多行输入增高 80px 后仍为 2348。原悬浮回底按钮遮挡正文，改为滚动区外独立一行，有 4px 间距。点击回底后第三段仍跟随，剩余 0.5px。1280×850 与 320×568 轻微上滚后阅读位置分别保持 2161、2645。
- 原始停止异常令 390px 页面 scrollWidth 842，现为 390。停止否定回执或异常不等于终止，独立记录停止未确认，重试不重复发消息，终态后忽略迟到失败。异常详情默认收起，键盘 Enter 可展开，320px、390px 与桌面无页面横向溢出。暗色核对展开状态，重试后终态解除停止入口与提示。
- 证据 artifacts/ui-comparison/conversation-298/ 下 mobile-before、mobile-clean、desktop-before、desktop-final、tall-input、tall-final、mobile-dark、compact-error 等 jpg。artifacts/acceptance/conversation/298-test.log 五文件 127 项通过，按钮调整后 298-viewport-test.log 两文件 22 项复验通过，不重复累计。应用 tsc --noEmit、定向 ESLint、格式与 git diff --check 通过。FC31 继续暂停，§297 尚有完整宿主与真实插件、设备组合待验。

## 299. 新版审批队列与实际插件展示

- [x] 用仓库受版本管理的 Computer Use dist/index.js、正式前端宿主 SDK、合成审批与 ChatNext 核对遮挡和授权提示。无后端安装、真实决定或配置修改。
- [x] 新版独立审批队列在输入框上方布局，原版不改。保留队列切换、挂载状态、定向聚焦、详情复制和执行门禁，避免通用授权范围与专用插件矛盾。
- [x] 验证窄屏、桌面、暗色、键盘与插件移除，结合审批、插件和新版主页面定向回归。

浏览器通过临时 Vite probe-299.html、ChatNext、MemoryRouter、AuthStatusProvider、installHostExternals、installHostSdk、loadHostUiDependencies 加载受版本管理的 plugins/bundle/computer-use/dist/index.js 原样副本。SHA-256 为 4fc05ce012e2e298b7233701ea7b5b59a37d306509b6ec029aefdd04a96420ee。开放四轮合成历史、一个 computer_use_app_access 与一个通用只读文件审批，模拟前端请求，禁止写入。不执行真实决定或后端安装。临时页面和副本已删除。测试页底部 34px 驱动栏不计入截图。桌面工具栏尝试读取合成 chat 的配置会显示 Chat not found，未替换成真实业务会话，也不作为模型选择验收。

原版 ApprovalQueueOverlay 内联固定定位，在新版复用时 390×844 队列纵坐标 32–764，消息区 59–550，编辑器 699–747，文字重叠。原版不改。新版 ConversationApprovalQueue 内嵌后，消息区 59–354，队列 364–674，编辑器 699–747。1280×850 消息区 63–281，队列 291–603，编辑器 628–676，收起后队列高 40px。320×568 键盘 Shift+Tab 可达最后一项插件决定，未触发，聚焦请求切换后卡片正确，界面无横向溢出。390×844 先滚至 445，重新展开后回到 0。插件明确提供长期授权，已避免专用审批展示通用的会话内权限说明。移除专用 renderer 后仅显示缺失提示和核对，不出现通用批准。通过测试注册验证发送按钮替换及隐藏，未发送消息。

证据见 artifacts/ui-comparison/conversation-299/ 下 narrow-before、narrow-final、desktop-before、desktop-final、desktop-collapse、compact-dark-final、compact-end、missing-final、hidden 等 jpg。仓库插件在隔离页面通过 SDK 注册不等于从后端真实安装加载。FC14、FC22、T08 仍需各自未完成场景，FC31 暂停。

首轮四文件 81 项通过。加入 i18n 后，代码插件测试两个断言在 Suspense 临时文本阶段执行而失败；现等待真实动态导入完成再验证表单状态和只读边界。只读单测独立复验通过，补充插件决定在途切换队列不卸载、不放开切换门禁的用例。最终五文件 121 项通过，定向 ESLint、应用 tsc -p tsconfig.app.json --noEmit 与 git diff --check 通过。见 artifacts/acceptance/conversation/299-verified-{test,lint,tsc}.log。

## 300. 输入区配置异常和手动核对

- [x] 合成同场景复现模式和模型配置错误在桌面挤占工具栏、手机收起后不可见的问题。
- [x] 复用简短提示、按需查看原始详情、显式重读。保留插件展示控制和宿主状态，检查其他后端保存异常后配置核对、并发和迟到响应。
- [x] 验证桌面和窄屏、深色、键盘、输入草稿保持及配置恢复。仅用测试替身，避免真实配置变更。

原有工具栏在小屏默认 display:none，模式与模型读取失败时连提示和核对操作一起被隐藏。桌面原始技术信息长且影响输入区高度。复用现有 React portal 将异常提示呈现在新版输入区的独立区域，不迁移配置控制器或插件入口。保持原始详情按需展开、手动核对、正常时零占位。使用中英文短提示和主题 token。其他后端写入失败时，重试读取指定 agent 的配置，核对返回身份、后端和本地模型及推理强度是否发生变化，卸载后丢弃迟到结果。读取失败保留重试，不重复 PATCH。不改变已有首次初始化默认模型的逻辑。

本地 Vite check-300.html 仅挂载真实 ConversationComposer、ConversationLoop 和 AgentModelDialog 展示组件，使用合成状态、长错误编号、长模型名、预填草稿与本地重试回调。未写入智能体配置。1120×800 下 900px 容器截图含 16px 留白，错误态总高 293→175px；320×568 下原先收起工具时错误不可见，修复后两项可直接核对，恢复后总高 128px。Enter 展开后第一项操作 x=198、y=82 保持不变，长文本换行，详情区域内部滚动。连续键盘核对后焦点从模式重试到模型重试再回原草稿，未发送。暗色展开工具栏核对长名称、恢复和横向溢出为 0。临时样例已删除。截图保存在 artifacts/ui-comparison/conversation-300/ 下 desktop-before、desktop-final、compact-before、compact-open-before、compact-final、compact-recovered、details-final、dark-expanded 等 jpg。独立样例仅证明输入区表现，主页面和实际后端能力按整体验收记录。

第一轮八文件 124 项通过。增加键盘焦点和较新模型冲突用例后，jsdom 中 Lexical 的选区更新未同步浏览器级焦点，弹窗动画也影响可见性断言。测试改为检查编辑器真实选区，浏览器另核对 activeElement；模型用例在核对中关闭弹窗再确认外部提示可见。两个定向复验通过。最终九文件 173 项通过，含新版主页面及中英文资源。定向 ESLint、应用 tsc --noEmit 和 git diff --check 通过。见 artifacts/acceptance/conversation/300-verified-{test,lint,tsc}.log。

## 301. 执行中的会话首次恢复失败

- [x] 合成恢复请求在响应前失败，核对桌面与窄屏历史、草稿和恢复入口。
- [x] 恢复失败保留未确认状态，操作与简短提示放在一起，长错误按需展开。重试不重发、不自动停止。
- [x] 复验恢复成功、重复操作、页面离开及深色表现，记录限制。

首次恢复在响应头前失败时，旧逻辑没有进入未确认状态，导致只显示长错误、发送按钮可用且无恢复入口。新版将这类失败和缺少结束事件的断流统一标记为未确认，保留历史和当前草稿。沿用停止错误的详情展开模式和语义色，将恢复操作与说明放在一起，连接中移除重复操作。重连期间同一请求的可靠历史终态优先，迟到的失败和空响应不能覆盖确认结果。只有 idle 或无终态的空流不能证明提交完成，继续保留原有核对及显式放弃跟踪规则。

合成数据，非真实网络断开。临时 Vite 页面 check-301.html 挂载 ChatNext 和实际运行时，以 4 轮本地历史、预置草稿、长错误、模拟恢复流验证。1120×760 和 320×568 下从直接打印网络异常改为可操作的短提示。320px 下 Enter 展开原始详情时焦点保留在 summary，页面 scrollWidth 与视口同为 320px。键盘恢复时显示进行中提示，终态后恢复发送入口，最后一轮和原草稿仍可读。窄屏暗色复验通过。截图中的模式及模型状态告警源于合成会话缺少真实配置，独立于重连。样例已移除，证据见 artifacts/ui-comparison/conversation-301/ 下 desktop-before、desktop-after、compact-before、compact-after、compact-details、compact-pending、compact-recovered 和 dark-after。未操作真实执行或配置。尚需真实设备和实际网络环境验收。

首轮五文件 126 项通过。增加可靠历史终态与迟到恢复响应竞争、国际化断言及传输层复验后，六文件 129 项通过，含网络失败、HTTP 503、并发重试、离开页面取消连接、不重发及不停止。jsdom 的伪元素样式读取警告不作为视觉结论。定向 ESLint 通过。

最终应用 tsc --noEmit 和 git diff --check 通过。日志见 artifacts/acceptance/conversation/301-final-{test,lint,tsc}.log。§297 整页验收继续，FC31 暂停。

## 302. 消息操作与阅读间距

- [x] 同场景比较桌面和窄屏短问答、折叠及分叉确认。
- [x] 缩减闲置间隔，保留操作命中区与焦点。复制成功反馈，分叉确认和错误分组，不改插件权限和分叉调用。
- [x] 验证键盘、深色、无横向溢出和定向回归。

原来每条相邻消息间隔都是 16px，复制无成功反馈，分叉说明和两个按钮紧贴正文，标题仅供读屏。现在同一问答间距为 4px，下一条用户请求前为 12px，桌面内置操作命中区由 26px 高调整为 32px。复制完成后原位显示对勾及读屏反馈，1.8 秒复原，失败或再次操作清除上次成功状态。分叉确认显示标题和范围说明，按钮分组并在窄屏换行，关闭操作菜单再聚焦取消，Escape 返回入口。沿用原能力检查、终态未确认防重复创建逻辑和插件覆盖。没有时间且操作全隐藏时元数据行不占位。

本地临时 Vite check-302.html 挂载真实 ConversationTimeline 和合成三轮消息。840×640、320×568 同场景比较，六行消息总高 497→483px，第一条回复起点 y=101→94。复制成功前后各行坐标一致，焦点保留，反馈到期后标题恢复。分叉确认默认聚焦取消，Escape 返回分叉，模拟创建失败仍保留原回复，320px 下页面宽度与 scrollWidth 相同。首版窄屏说明末尾两字单独换行，精简中文后仅占一行。真实注册测试覆盖隐藏回复复制、分叉，移除时间戳后单行回复高度仅正文 24px。深色键盘展开整轮，中间文本可见，二级思考收起，最终回复常驻。使用本地剪贴板替身和模拟分叉回调，未创建真实会话，未修改系统剪贴板。该样例是消息区，未覆盖真实触控或完整主页面。临时 HTML 已删除。

证据见 artifacts/ui-comparison/conversation-302/ 下 desktop-before、desktop-after、compact-before、compact-after、fork-before、fork-final、compact-error、copy-final、hidden-final、dark-final、dark-collapsed、dark-expanded。首轮三文件 118 项通过，增加复制反馈计时与焦点回归后四文件 159 项通过。日志含预期的插件故障回退和 jsdom 伪元素警告。

定向 ESLint、应用 tsc --noEmit、git diff --check 通过。日志 artifacts/acceptance/conversation/302-final-{test,lint,tsc}.log。§297 整页复核继续，首屏性能仍暂停。

## 303. 当前主页面整页目视复核

- [x] 实际 5176 /chat 入口及已有对话，记录桌面、窄屏布局与可操作性。
- [x] 对照 design.md 和 §297，按真实可见问题调整，保留已有能力。
- [x] 复验前后布局、关键交互和定向检查。禁止真实发送和配置变更。

实际本地 Vite 5176 /chat 和 MODE_239_DONE 历史，未用合成会话。390px 时标题被 6 个常驻操作挤成 MODE_239…，320px 标题与按钮分两行。新版在标题容器宽不超过 420px 时，用已有 Ant Button、语义色和 lucide 图标将工作区、终端、刷新和版本切换合为一个可展开的工具组。每项沿用原按钮及 aria-label，窄屏展示文字，不复制命令或版本宿主。消息目录、后台任务、插件区域、停止控件仍独立。外部点击、焦点离开、选择操作及 Escape 收起。版本切换由宿主 portal 渲染，沿 DOM 监听点击和 Escape，避免绕过菜单退出。

320×568 下标题高 71→48px，历史可读区 346→369px，输入可编辑区高度 48px 未变。390×844 会话名完整显示。菜单内各按钮 190×44px。检查 568×320 横屏消息区 121px、1024×720 消息区 463px 和 1280×800 桌面并保留直接操作，测量页面无横向溢出。复核空态、整轮折叠单入口、刷新、工作区打开和返回、目录与后台任务弹层切换、版本入口 Escape，无真实版本切换、终端执行、消息发送或配置写入。附图 artifacts/ui-comparison/conversation-303/ 下 empty-desktop-before、empty-compact-after、mode-{desktop,compact,phone}-{before,after}、mode-{tablet,landscape}-{before,final}、directory-to-tools、tools-to-tasks、workspace-closed-final。中等宽度输入区仍有两行工具，后续评估保留常用操作与减少换行。实际触屏、安全区和 Safari 仍待验收。

首轮 162 项通过，1 项失败。jsdom 无容器查询布局，测试显式展示窄屏入口后 163 项通过。版本入口 Escape 改用 DOM 事件后实页发现工作区关闭焦点回到 body，原因是菜单收起早于工作区处理点击。改为检测实际可见的触发按钮并补测抽屉接收的返回目标。320px 下鼠标关闭及 Enter 关闭均回到已收起的更多对话操作，切回原版按钮 Escape 亦正常。最终八文件 163 项通过。

定向 ESLint、应用 tsc --noEmit 和 git diff --check 通过。日志见 artifacts/acceptance/conversation/303-verified-{test,lint,tsc}.log。首屏性能继续暂停。

## 304. 中等宽度输入区

- [x] 实测已有会话、空态和中等宽度工具栏尺寸，保留桌面和窄屏对照。
- [x] 依据输入区可用宽度缩短次要摘要，保留模型、审批、模式、附件、语音和发送入口。保留工具配置、插件及键盘能力。
- [x] 实页复验用量、配置入口、滚动区及定向回归，记录剩余限制。

原工具栏按浏览器 900px 判断，侧栏展开后主聊天空间更小，导致 940、1024、1200px 下默认工具栏分成两行，审批控件有时独占第二行。改为以控件区实际可用宽度为准，低于 560px 沿用原聊天工具开关，560 至 899px 复用项目目录的折叠标记，仅作用于新版项目目录。空间进一步缩小时将同时含上下文及本轮统计的入口简化为占比，完整数值保留在可访问名称与浮层；无统计时上限短标签有中英文，完整标签和精确值保留。Loop 选择器保留当前值及可访问名称，窄处用图标代替标题。模型名在临界宽度按容器缩略，仍能打开原设置。未调整配置生命周期、审批、发送和插件控制权。

5176 本地真实 /chat 和 MODE_239_DONE 已有历史，中文、默认智能体、侧栏展开。首轮发现 928px 下新会话容量文本 94px，多出一行，且只有 token 数容易与实际消耗混淆。修正后上限摘要 72px。高度 720px 下每种页面分别验证 920、927、928、935、940、950、959、960、998、1024、1077、1078、1147、1148、1200、1267、1268、1280 共 18 档，默认操作行均高 36px，页面 scrollWidth 均等于窗口宽度。前两档使用原可展开工具入口，其余宽度本场景直接显示一行。1024px 下工具栏 68→36px，历史区 463→495px。Enter 打开模型设置、Escape 回到模型按钮，键盘开关项目目录，无设置写入。详情验证上下文 0.1%、本轮 36.4K tokens、缓存 65%，未执行压缩、新对话命令。390×844 聊天工具键盘开关、附件、语音和发送入口可见。未发送消息。不同浏览器、真实触控、长插件、其他语言、放大字体及其他后端的行数未作同等验证，仍允许换行保留功能。

截图 artifacts/ui-comparison/conversation-304/ 下 medium-before、medium-final、small-before、empty-medium-before、empty-medium-final、empty-edge、edge-final、empty-before、empty-final、usage、wide-after、mobile-open、mobile-closed。完整桌面对照另见 conversation-303/mode-tablet-before.jpg。第一轮七文件 119 项，新增容量标识断言并加入国际化文件后八文件 159 项通过。日志中含插件失败回退用例与 jsdom 伪元素提示。

定向 ESLint、应用 tsc --noEmit 和 git diff --check 通过，见 artifacts/acceptance/conversation/304-final-{test,lint,tsc}.log。§297 继续复核，FC31 仍暂停。

## 305. 插件替换、隐藏和异常回退

- [x] 通过测试注册在桌面和窄屏复现长标签、控件隐藏后占位，区分独立输入区与主页面。
- [x] 保留宿主配置、发送与停止的状态归属，修复实际布局与键盘问题。
- [x] 检查恢复、草稿、失败回退和定向测试，不操作真实配置或执行。

本地 5176 临时 Vite check-305.html。合成数据和临时测试插件，通过真实 chatExtensions 注册，不构建或安装外部插件。主页面为 ChatNext 使用模拟历史、运行状态和保持连接的流；另挂载真实 ConversationComposer 和 AgentModelDialog 检查仅有模型配置的场景。未执行真实发送、停止或配置写入。合成会话没有实际模式、模型配置，主页面两条配置核对提示与控件渲染失败无关。

旧样例 320×568 下长发送按钮、语音和附件各占一行，长停止按钮在标题下另占一行。960×600 下同样多行，长标签挤占工作区。插件隐藏唯一模型入口和发送后，聊天工具按钮仍可打开空面板。新增替换控件容器，使用宿主命中区、焦点、颜色和最大宽度，保留插件传入的可访问名称，不改变控制器。样式仅隐藏空工具区和空发送区，不卸载配置。首轮复测发现父布局覆盖了模型宽度，且发送容器依然预留原文本宽度 505px，修复后宽 202px，桌面模型 224px、发送与停止各 160px。320px 下停止 90px，发送 130px，各自回到单行，实际文本仍在可访问树中。长标签使用省略号，插件应自行提供简洁名称及必要的详细提示，任意自定义浮层、固定尺寸或深层内容不保证自动适配。

深色窄屏依次操作长名称替换、隐藏、渲染抛错、重新注册，草稿保留，空操作区与入口消失。抛错恢复内置模型和发送，主页面验证停止回退。重新注册后 Enter 打开宿主模型对话框，Escape 焦点返回插件入口。截图 artifacts/ui-comparison/conversation-305/ 下 compact-before、compact-final、desktop-before、desktop-final、empty-tools-before、dark-expanded、dark-hidden、dark-fallback、main-fallback。临时样例已移除。首轮七文件 120 项通过，包含发送渲染失败后旧回调失效、恢复默认控件仅提交一次、停止在途发生渲染错误后保持禁用与不重复停止。

最终九文件 141 项通过，含插件展示组件测试，定向 ESLint、应用 tsc --noEmit 和 git diff --check 通过。日志见 artifacts/acceptance/conversation/305-verified-{test,lint,tsc}.log，包含测试预期渲染失败与 jsdom 伪元素提示。真实外部插件组合按 FC22 另验，FC31 暂停。

## 306. 只读历史和收件箱轨迹

- [x] 核对只读查看器共同样式、读取失败与已有快照保留、运行状态和计时来源。
- [x] 复用刷新和复制布局，轨迹状态本地化，按服务端轨迹时间显示总耗时，错误详情按需展开。禁用写入能力。
- [x] 桌面、窄屏、暗色及定向测试，记录合成数据限制。

原组件使用浏览器默认按钮，轨迹直接展示英文状态，初次读取失败仍可能显示读取中。现共用摘要和操作区，区分首次读取失败、快照刷新失败和执行错误。只有有效的服务端起止时间才显示轨迹总耗时，不推算单工具时长。轨迹结果与步骤状态独立，未提供步骤结果时仍显示待确认。

合成数据在 760×570、320×640 验证，见 artifacts/ui-comparison/conversation-306/ 下 desktop、phone、failure 的 before/ final 对照。窄屏 Enter 展开长错误，焦点留在摘要，文档宽度 320px。刷新失败保留原文，再试清除读取错误，暗色首次失败可恢复。证据 phone-error、refresh-error、dark-retry。临时页面已清理。未覆盖实际抽屉容器和真实任务。17 文件 386 项通过，定向 ESLint、应用 tsc --noEmit、git diff --check 通过。日志 artifacts/acceptance/conversation/306-{test,lint,tsc}.log，含 jsdom 伪元素提示。FC31 继续暂停。

## 307. 执行过程展开后的工具摘要

- [x] 在桌面、窄屏实测长名称和不同状态的工具行，保留摘要隐私边界。
- [x] 修复可复现的排版问题，验证键盘展开、耗时、状态与正文，完整标签可读。
- [x] 记录对照截图和定向回归。

合成数据挂载共享 ExecutionViewer，960×600 和 320×640，5 个工具及一段中间文字。窄屏原有三个孤立图标和一个落单箭头。收起时摘要省略长名，状态、计时和箭头保留，320px 五行各 28px。展开后完整名称占可用宽度，窄容器（≤480px）状态与耗时排在名称下面，键盘 Enter 保持摘要焦点，页面宽 320px 无横向溢出。保留工具名提示，不展示额外命令参数和目录。整轮收起后仅保留耗时、失败提示和答案。

暗色检查发现不存在的 --app-danger-text 回退深红，已改为 --app-error-text；按样例背景和文本色计算对比度 2.51→6.43，浅色 5.57。运行中使用强调文字色。证据 artifacts/ui-comparison/conversation-307/ 下 {desktop,phone}-{before,final}、phone-final-expanded、dark-{collapsed,final}、dark-file 和 dark-file-final。临时页面已移除。两轮 17 文件 386 项通过，含主时间线与只读摘要隐私及提示断言。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。日志 artifacts/acceptance/conversation/307-{test,final-test,lint,tsc}.log 含预期插件抛错及 jsdom 伪元素提示。该样例不代表真实插件和整页实机验收。FC31 继续暂停。

## 308. 横屏短视口与多行草稿

- [x] 实页核对多行输入、引用、候选与控制区在短屏的可操作性，记录桌面与窄屏。
- [x] 依据实际问题修正布局，避免遮挡选中项、抢滚动或损失功能。
- [x] 核对键盘退出、清理测试草稿、验证测试与静态检查，不发送或上传。

本地 5176 新版 /chat 及 MODE_239_DONE，实际文件建议、临时六行草稿。568×320 原先打开工具后，关闭候选按钮纵坐标 -26～4px，发送按钮 317～353px。短屏限制编辑器与工具栏高度，缩小消息区最低占用，候选列表内部滚动。修复后分别在 23～53px 和 261～297px。方向键从第一项跳至第 20 项，文件引用可插入，/ 列表可定位第 6 项 /goal。Tab 可依次访问 Loop、模型、目录、审批和语音。工具打开时短屏只显示一行，其他工具可滚动查看。候选暂时遮住部分标题和正文，用户可关闭，未移除功能。已有历史上滚后测试，打开和关闭候选、清空草稿后历史 scrollTop 均为 0。未发送、上传、执行快捷指令、读取引用文件内容或修改配置。

320×568 切至 667×375 时原先光标行在可视范围外。新增 resize 处理，仅针对聚焦且选区折叠的编辑器，按光标范围调整内部滚动。复验至 568×320，末行仍可见，无页面横向溢出。直接 Escape 前后编辑框 scrollTop 均为 86px。定位器重新聚焦再模拟按键时编辑器会被自动居中，这与直接按 Escape 的结果不同。1280×800 复验桌面布局。截图 artifacts/ui-comparison/conversation-308/ 下 {tools,landscape,desktop}-{before,verified}、{portrait,wide-phone,last,reference,slash}-verified、history-up、history-suggest、history-clean、native-escape。真实设备软键盘、Safari、安全区及满屏叠加附件或审批未验。FC31 暂停。

新增单测核对 resize 的聚焦、非折叠选区和失焦分支。首轮 130 项通过，新增测试后 308-final-test.log 有 1 次 ChatNext.test.tsx 连续引用第二次选区变空，未改变该用例或放松判定。308-verified-test.log 单进程 7 文件 131 项通过。应用 tsc --noEmit、定向 ESLint、Prettier、git diff --check 通过，见 artifacts/acceptance/conversation/308-final-{lint,tsc}.log。新增文件未跟踪，git diff --check 不覆盖未跟踪文件，已单独检查格式。

双进程原命令复跑 131/131 通过，见 308-recheck-test.log。连续引用失选的触发条件尚未确定，保留为间歇风险。

## 309. 消息选区与连续引用

- [x] 控制正文渲染切换时序，复现并区分选区丢失与输入焦点争抢。
- [x] 保留正在选择的正文，验证选区释放、其他消息、异常降级与跨会话隔离。
- [x] 定向验证连续引用、真实页面与静态检查。不改变首屏性能范围或发送行为。
- [x] 实页补验发现桌面聊天工具展开按钮与全部配置同时出现，处理开关样式优先级并核对空工具与窄屏。

§308 的偶发测试未记录 DOM 替换时刻，不能断言是唯一原因。受控测试在编辑器未挂载时选择第一条助手纯文本，再放行真实富文本模块，旧版选区由 Selected 变空（309-before.log）。首轮用 Selection.containsNode 在 jsdom 下误把其他消息也视为选中（309-first.log），改为 Range.intersectsNode。主聊天与只读路径共用渲染器加载，模块可用后只为仍有选区的源节点监听 selectionchange，释放即升级，卸载即解绑。保留富文本异常时可读原文与只读隔离，未修改原版、后端、引用提交及计时逻辑。已验证未选中的另一条消息照常显示富文本、释放选区后加粗恢复。真实本地历史 MODE_239_DONE 上鼠标引用后再次选择，Alt+Shift+Q 追加第二段，未发送，清空测试草稿。未验证流式文本本身改写时的选区延续、任意插件内部二次替换、原生 Safari。

1280×800 现有会话列表点击和直达刷新，912px 的控件行中桌面多出无效的聊天工具按钮，导致审批单独换行。加强新版控制区内开关选择器，保留窄屏容器查询和空工具条件，实页两路径均 68→36px。390×844 Enter 开合高度 36→155→36px。合成窄容器下空工具、隐藏唯一模型和正常模型开关宽度分别为 0、0、32px，最后一项键盘可用。临时页面已移除。证据 artifacts/ui-comparison/conversation-309/{list-before,list-final,reload-before,reload-final,phone,empty-tools}.jpg。

第一次七文件 171 项通过。桌面样式修复后 170 项通过，原折叠工具测试在 jsdom 默认布局找不到隐藏的按钮。增加默认隐藏断言，仿照已有标题测试在无容器查询布局的 jsdom 中显式显示窄屏按钮，保留原有挂载、输入、附件和开关行为断言。

最终 7 文件 171 项通过，含连续引用、切会话、首段选区、组件异常降级及工具开关。定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过，日志 artifacts/acceptance/conversation/309-verified-{test,lint}.log、309-final-tsc.log，含预期插件错误及 jsdom 伪元素提示。首屏性能继续暂停，整页门槛仍开放。

## 310. 流式正文选择与滚动

- [x] 用合成流式增量和实际组件核对选区、继续输出、滚动位置及引用内容。
- [x] 针对复现路径修正，限制在同一回答的可靠范围；正文改写、不同会话不误恢复旧选区。
- [x] 验证明暗、键盘和滚动恢复，记录测试与限制。

实测共享 ConversationTimeline、ConversationViewport、原有 QuoteSelection，合成记录状态 in_progress，按按钮模拟连续追加，引用输出到样例草稿，不调用真实执行服务。旧版同一段末尾增长时浏览器清空选区和浮层，多段新增会跳到底部。两项红灯见 artifacts/acceptance/conversation/310-before.log。新版在 React 提交前读取选区，只有同一 agentId、chatId、消息及内容索引的原文追加、选区两端仍为原文本节点且原位置文字未变时才恢复，保留反向选择。不搜索相似文本或改写记录。正文选区与消息区相交时，新增内容不会强制跟随，原位置已离开底部则沿用现有的回到最新消息按钮。显式返回仍然有效。

800×500 浅色鼠标正向选中「引用内容」，同段继续输出及多段增长均保留高亮和引用入口；Alt+Shift+Q 只追加该四字对应的 Markdown 引用，随后回到最新消息。320×500 暗色反向拖选并鼠标引用通过。截图 artifacts/ui-comparison/conversation-310/ 下 selected、append-{before,after}、grow-{before,after}、quoted、latest、phone-dark、phone-result。样例已清除。未验证真实后端推流时序及设备原生选择手柄。Markdown 结构重排、插件替换 DOM、消息身份更换或跨多个内容块时不保证恢复。未改原版、后端或首屏性能。

定向首轮 91 项通过，补充跨会话和编辑器选区后 6 文件 92 项通过。应用 tsc --noEmit、定向 ESLint、Prettier 和 git diff --check 通过，见 artifacts/acceptance/conversation/310-{test,tsc,final-test,final-lint}.log。日志含预期插件错误和 jsdom 提示。FC31 暂停，T08 继续。

## 311. T06 版本初始化、偏好确认与失败恢复

- [x] 先复现目标尚未就绪就覆盖偏好，补充两方向、存储拒绝及作用域变化验证。
- [x] 新版按输入区和历史就绪报告，原版仅通过已授权的门禁观察公开状态。保存失败提示保留本次选择。
- [x] 初始化失败显示宿主重试，未注册过且归属已确认的失败路径才允许按原门禁核对切回；不放行已运行页面异常后的未知状态。
- [x] 验证门禁、阻断、重试、原版和路由回归，合成失败界面与静态检查。

对照 v2.4 §8，原实现刚卸载来源即保存目标偏好，加载失败时会覆盖原选择，存储失败静默处理。两方向延迟就绪与存储提示的三条旧行为均有红灯记录。现在目标页以独立的就绪回调通知版本宿主。只接受仍在当前 agentId/chatId 的已注册页面，只记录明确切换，不在首次挂载写偏好。新版依赖输入区及已有对话的历史 ready，未创建草稿不查不存在的 chatId；原版只在已授权门禁接入处订阅输入与执行观察准备状态，要求 SDK、路由就绪，未确认提交不触发保存。原版没有新增私有 SDK 读取或编辑器改造，公开状态无法额外证明每个历史项都渲染完成。存储拒绝时保留当前页面并提示无法记住。跨标签不新增热切换监听。

外层边界保留版本按钮、提供重试并重置已拒绝的可恢复懒加载。只有从未在本次挂载注册当前 scope 且归属确认的初始化失败，才可通过常规本地冻结和服务端空闲核对返回。失去归属即释放并忽略迟到结果。已注册后页面崩溃不能将缺失的本地状态当作空闲，需先重试。该恢复方式不会交接草稿或调用停止；浏览器缓存失效模块仍可能需刷新。既有页面内历史请求失败沿用原重试，不因此保存未就绪的目标。

合成失败页使用真实版本宿主、模拟版本内容与状态接口、隔离存储拒绝。640×350 浅色与 320×450 暗色复核首次渲染失败、执行中拒绝返回、再次空闲放行、原地重试、键盘 Enter 与存储提示，见 artifacts/ui-comparison/conversation-311/{failed,blocked,recovered,dark-return,blocked-final,retry-final}.jpg。临时页已删除。另在真实 5176 直接打开 MODE_239_DONE，确认标题、整轮 5 步摘要、切回原版、发送入口正常。未模拟真实服务故障或修改真实偏好。默认版本验收开关仍保持原计划，FC31 暂停。

311-before.log 三项失败；首轮 320/321，发现旧存储失败用例误拦截 Storage.prototype 而工程有独立 localStorage mock，已改为拦截实际存储一次并校验未落盘。补充双语门禁提示后 322/323，工作区确认测试此前依赖中文 fallback，改按当前语言核对完整提示。最终九文件 323/323，覆盖连续切换、路由失效、延迟就绪、存储拒绝、初始化失败、运行中、挂载后崩溃、原版观察及 i18n，日志 artifacts/acceptance/conversation/311-verified-test.log 含预期渲染异常与 jsdom 伪元素提示。原版 Chat/index.tsx 定向 ESLint 零错误 18 个存量警告，移除本轮五行接入后通过 stdin 对照警告内容一致，见 311-legacy-{before-lint,lint}.log。

最终定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过，见 artifacts/acceptance/conversation/311-verified-{lint,tsc}.log。原版存量警告如上。§297 继续作为整体验收清单，版本恢复的合成证据仅覆盖本节，不替代主页面同场景对比。FC31 继续暂停。

## 312. 模型目录提示与 Advisor 失败核对

- [x] 复现隐藏后目录提示残留及重读期间的旧值操作。
- [x] 将目录说明收进模型面板，保持失败提示独立，核对期间禁用重复操作。
- [x] 验证长名称、失败后恢复、隐藏再恢复和静态检查。

后端目录说明从工具栏移入面板，插件隐藏时不再占行。保存失败仍有独立提示。入口 title 含完整名称。Advisor 重新核对期间显示读取状态，禁止重复重试和字段提交，读完恢复，不自动重发写入。312-before.log 两项失败，312-after.log 18/18，312-final.log 输入区 6 文件 73/73。定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过，jsdom 样式和故意抛错日志仍在。

artifacts/ui-comparison/conversation-312 中 1280,800 和 iframe320 各含 before、after、open。Chrome 浅色合成组件样例，before 重建旧提示节点，after 隐藏模型后两侧文字同排，open 以临时副本初始化展开并禁用动画，长名称及提示换行可读。直接请求 320px 窗口发生 Chrome 最小宽度裁切，已舍弃，改用 500×600 页面内固定 320×568 iframe。临时文件已清理。此项仅验证组件布局，不证明真实配置、全页交互或动画。§297 整体验收继续，FC31 暂停。

## 313. 输入建议与阅读焦点

- [x] 复现候选遮住正文、离开后迟到结果重新出现。
- [x] 离开编辑器和候选面板收起，回来恢复查询，保留显式 Esc、键盘确认和输入内容。
- [x] 定向回归与桌面、窄屏实际组件检查。

候选查询期间监听编辑器与面板外的 pointerdown 和 focusin，离开即收起并中止查询。焦点或指针回到输入区时重新匹配，显式 Escape 关闭保留，面板内关闭按钮可聚焦。候选选中文字采用 --app-nav-selected-text，调整短屏列表高度，保留横屏特例。313-before.log 旧逻辑 1 项失败，313-after.log 34/34，313-final.log 输入区及 ChatNext 7 文件 123/123，含故意抛错与 jsdom 样式警告。定向 ESLint、Prettier、应用 tsc --noEmit 及 git diff --check 通过。

Chrome 真实 ConversationComposer 和 Lexical，880×600 与 320×568 iframe 合成历史、五个 slash 候选，通过组件 textarea 同步输入并调用 DOM focus。artifacts/ui-comparison/conversation-313/1220,640-{before,after,return,final,dark}.png。before 用去掉外部事件监听的副本复现，焦点移至历史后仍显示五项，after 收起为零且保留 /，return 回到编辑器重新显示五项，final、dark 显示调整后浅色和暗色选中效果。未实际提交，未覆盖物理键盘 IME 和 Safari，FC05/07/24 仍开放。临时入口和副本已删除，FC31 暂停。

## 314. 输入法选词、历史翻查和发送

- [x] 复现选词结束后回车及发送控件的冲突，核查历史迟到风险。
- [x] 对齐原版选词结束保护，隔离编辑器事件，取消在途历史，统一发送门禁。
- [x] 检查真实编辑器下的合成事件顺序、定向测试与静态检查，保留原生平台限制。

按 main 的 useIMEComposition 保留 compositionend 后 50ms 普通 Enter 保护，只在新版编辑器捕获 keydown/keypress，Shift+Enter 保留。组合期间内置与插件按钮共享禁用状态，提交函数也检查即时状态。选词开始明确取消在途翻查。未复现历史污染，原 Lexical 在本次测试中已有临时输入引发的取消，新增显式取消避免依赖占位符时序。

314-before.log 3 项失败，确认选词结束后误发送和两类按钮未禁用。314-after.log 35/36，测试错误假设组合期没有临时零宽字符，改为对比历史返回前后编辑值并检查原草稿。314-final.log 输入区及 ChatNext 7 文件 125/125，修复测试未使用参数并增加请求初始未取消断言后 314-verified.log 36/36。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。保留 jsdom 样式与故意抛错日志。

artifacts/ui-comparison/conversation-314/ime.txt 为 Chrome 真实编辑器配合合成键盘和组合事件。选词中按钮禁用，229 与结束后即时 Enter 未提交，100ms 后普通 Enter 只触发一次本地模拟提交。未发送真实请求，临时页面已清理。极快的独立回车也可能落入原版同样的保护窗口。原生 Safari、系统中文输入法与移动软键盘仍待验证，FC05/07 保持开放，FC31 暂停。

## 315. 快捷指令目录恢复与模式说明

- [x] 验证模式帮助行内渲染、部分目录失败、重复重试和切换智能体时的迟到结果。
- [x] 复用原版受限 Markdown 展示，允许在当前会话重试失败来源，保留成功项。
- [x] 检查输入区、模式、聊天页面与双语回归，记录模拟与实装边界。

对照 main，宿主命令和模式说明复用 InlineMarkdown 限制元素，保留插件自定义节点。快捷指令部分加载失败进入输入区反馈栏，支持原地重试，已取得的技能或模式沿用，重试不触发提交，离开智能体后旧结果和回调失效。技能接口不接收 AbortSignal，仍按已离开作用域丢弃其响应。候选恢复使用最新关闭原因，避免同一轮焦点移出、返回后仍保持关闭。编辑器主动聚焦时在 Lexical 恢复选区后检查实际焦点，必要时以 preventScroll 聚焦根节点。多条反馈并存时键盘操作仍优先移至下一个可重试项。

315-before.log 3 项失败（含未消费 mock 干扰），315-after.log 7 项通过。页面回归发现焦点问题，隔离模式状态请求后仍复现，315-focused.log 定向通过。315-final.log 虽 158 项通过，Lexical 在工作区插入测试中触发 jsdom 缺少 Range.getBoundingClientRect 的未处理异常，未计为通过。沿用输入区的测试范围补齐几何模拟，保留引用测试局部坐标断言。315-complete.log 七文件 158/158 通过，无未处理错误，含插件预期失败与 jsdom 样式警告。315-complete-{lint,tsc}.log、Prettier、git diff --check 通过。

Chrome 浅色 880×600 和 320×568 iframe 对照见 artifacts/ui-comparison/conversation-315/1220,640-{failed,recovered}.png。实际 useCommandTrigger、ConversationComposer 与 SettingsFeedback，模拟模式、技能接口和提交，程序化输入 /rev 并触发键盘式重试。初次截图发现同一事件内切换焦点后候选消失，修复后两侧均由 1 项恢复到 2 项，技能两次、模式一次、发送零次，草稿仍为 /rev。两个 iframe 共用一个活动焦点，截图时右侧有焦点。无真实配置修改，临时页面已删除。实际插件模式执行及真实技能配置切换未验，FC02/03 保持开放，FC31 暂停。

## 316. 后台任务输出与面板可读性

- [x] 检查运行中任务结束后输出、已完成筛选和状态缺失，保留同场景截图。
- [x] 保留用户正在查看的结果，避免重复读取，焦点离开释放输出连接，优化任务面板信息层级。
- [x] 定向验证后台任务与主页面、检查桌面及窄屏、记录接口及测试边界。

默认过滤已完成时，正在展开的任务由运行转为完成后保留到收起，其他已完成项仍按筛选显示。列表先确认完成时终止旧流并读取最终结果，已有最终读取不再重复，失败保留可见尾部并支持主动重读；成功列表中已找不到选中任务时关闭其输出并保留待核对状态。只释放读取，不发送取消。输出截断说明仅实际截断后显示。重新分组任务标题、刷新、筛选、状态、批量操作和范围说明，移除列表内层滚动条。后台任务和消息目录都在键盘焦点离开时关闭。

316-before.log 3 项失败，316-after.log 35/35，补充最终读取失败及重试后 316-full.log 八文件 144/144，含预期插件失败日志；316-full-{tsc,lint}.log、Prettier、git diff --check 通过。Chrome 实际组件和运行状态管理，模拟列表、流与输出；880×600、320×568 iframe 及暗色对照见 artifacts/ui-comparison/conversation-316/1220,640-{before,before-done,final,final-done,final-dark-done}.png。临时页面已清理。未操作真实后台任务，现有接口仍缺 chatId，依赖当前对话工具身份归属核对，未覆盖原版 watcher 和真实执行跨版本场景，FC23 继续开放，FC31 暂停。

## 317. 主聊天与只读查看器的宽内容

- [x] 同场景检查长链接、代码块、宽表、Markdown 图片、行内及独立公式是否撑宽正文，核实复制失败路径。
- [x] 按实际测量修复溢出，保持阅读、键盘和现有代码展示能力。
- [x] 定向回归与桌面、窄屏浏览器复测，不触碰历史首屏性能。

Markdown 图片随容器等比缩小；独立 KaTeX 公式与表格复用滚动边缘检测和可聚焦区域，能放下时移除键盘停靠，宽内容显示左右边缘提示。行内公式恢复按 KaTeX 自然断点折行，避免整组移至下一行后标点单独占行。共享 RenderableCodeBlock 新增可选 copyButton，默认保留旧入口、下载和预览，原版 Chat 与 Coding 未改。新版主聊天和只读查看器使用独立 CodeCopyButton，调用现有 copyText，失败显示可重试图标、标题和无障碍标签，重复操作与过期反馈隔离。共享组件其他调用方原有复制失败反馈限制未改。

Chrome 合成 Markdown、临时本地 1150px SVG、真实富文本组件与模拟剪贴板。artifacts/ui-comparison/conversation-317/1220,640-{before,before-viewer,final,final-viewer-end}.png 含 880×616 和 320×616 视口。图片段落溢出 270/830px 均降到 0。主聊天暗色显示公式起点，浅色只读查看器滚至 76/76 和 636/636，均看到末项，表格和代码局部滚动，长链接正常换行。模拟 writeText 拒绝及 execCommand 先失败再成功，检查 155 字符长度、临时 textarea 数为 0。未写真实剪贴板，未覆盖 Safari、原生 WebView。已移除临时页面和图表。

317-before.log 公式滚动测试失败、317-after.log 55/55。317-copy-before.log 中只读缺少失败提示，主聊天仍在异步源码占位，后者改等待动态导入结束。317-full.log 153/153，修复首次 ESLint 的 ref 清理警告并增加共享默认、替换和迟到结果验证。317-final.log 155/156，国际化内置菜单初始化测试超时；待应用类型检查结束后降低并发至 2，未改测试时限和断言，317-verified.log 八文件 156/156。定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。FC19 其余富内容与插件实装仍待验，FC31 暂停。

## 318. FC10 附件能力与输入反馈

沿用 §297 统一清单，FC31 暂停。§303 实页 MODE_239_DONE 已有单入口合并五步证据。§307–317 为工具、输入、插件与富文本等分场景复核，暂不勾选整页通过。

- [x] Chrome 合成数据，真实 ConversationComposer 和模拟模型能力，880×616 浅色、320×616 暗色。artifacts/ui-comparison/conversation-318/1220,640-{before,after}.png，第一行 WAV 明确不支持时补充单行警告，第二行支持音频时消除“仅支持图片”误报。使用语义警告色，未加载整页主题提供器，按钮色不作为整页验收证据。
- [x] 模型能力只作提示，区分明确不支持和未知。查询中不提前告警，忽略迟到响应。普通文件不触发媒体查询。后端不允许附件时保留文件和正文，禁止从输入区发送，移除后恢复。语音禁用条件独立。

318-before 三条预期失败，318-after 三条通过，318-full 九文件 174/174。ESLint、Prettier、tsc --noEmit、git diff --check 通过。未实际更换模型或发送。

## 319. 用户消息文字与多模态分区

- [x] 新版主聊天和只读用户消息，文字气泡与右对齐附件分开，纯附件不留空泡。保留插件、预览、下载、时间操作及助手顺序。
- [x] 桌面和窄屏相同数据对比，回归和静态检查。

合成消息用实际 ConversationTimeline 和既有 video-257.mp4，Chrome 880×616 浅色与 320×616 暗色。artifacts/ui-comparison/conversation-319/1220,640-{before,after,inline-final,mixed-checked}.png。视频移出气泡保留播放、名称与下载。两次本地 HTTP 窄屏截图有控件但首帧未出现，同片内联后两侧均显示。图片与长文件名混排横向溢出、图片与气泡右边缘偏差均为 0px。未验证真实远端首帧、Safari 和原生触屏。临时页面已清理。

319-before 两项失败，319-full 与 319-verified 四文件 100/100。首次静态检查发现测试 DOM 类型和热更新导出问题，已收窄元素类型、改用共享 UserMessageParts 组件。319-final-static 通过 Prettier、ESLint、应用 tsc --noEmit 和 git diff --check。末次文件名换行样式补查 Prettier、git diff --check 与浏览器截图。FC31 保持暂停。

## 320. 混合消息的插件与媒体失败恢复

- [x] 附件卡片替换保留引用胶囊，未替换的附件保持先后顺序，插件异常与卸载恢复默认操作。
- [x] 已有可用 URL 的媒体预览失败保留下载和重试，非法地址不提供操作。
- [x] 桌面与窄屏合成例对比、定向回归和静态检查。FC31 暂停。

Chrome 880px 浅色和 320px 暗色，合成文件卡片和损坏的视频，artifacts/ui-comparison/conversation-320/1220,640-{before,after}.png。未替换文字重新使用引用组件，未注册的媒体不再按类型重排。可解析地址保留下载和重试，未真实下载。320-before 两项失败、一项通过，320-full 四文件 102/102，320-static 格式、ESLint、diff、类型通过。未做外部插件实装。

## 321. FC02/03 快捷指令来源独立加载

- [x] 模式和技能目录独立返回，不因慢请求阻塞另一来源，失败只重试出错目录。保留内置指令、模式、技能顺序与去重。
- [x] 复核跨智能体失效、异常数据、重复重试，浏览器合成目录与静态检查。只读 GET 本机两个启用 native 智能体技能均为空，不新建业务数据，不以合成数据代替实装验收。

321-before 2 项预期失败、7 项通过，321-full 9 文件 154 项通过。双重失败追加用例 321-retry-before 1 项失败、10 项通过，修复共用重试禁用条件后 321-retry-after 11 项通过。321-static 格式、ESLint、diff、应用类型检查通过。Chrome 实际输入组件，合成技能和模式目录，桌面阻塞技能，320px 暗色阻塞模式，demo 切 next 后仅 /next-notes 出现。证据 artifacts/ui-comparison/conversation-321/1220,640-filtered-{before,after}.png。真实非空目录切换与插件模式仍待验收。

## 322. FC05 目录更新时保留键盘选择

- [x] 已通过方向键选择候选，迟到目录插入新项后，Tab 应补全同一候选且不发送。输入变化后重置选择，不使用旧回调。
- [x] 复验建议面板、键盘、目录和输入区。

322-before 复现迟到模式导致原选中技能回到 /new。Chrome 880px 浅色、320px 暗色真实输入区与合成目录和键盘事件，artifacts/ui-comparison/conversation-322/1220,640-{before,after,tab}.png。修复后 /demo-notes 被保留，Tab 补全不提交。322-full 155/156，限流备选按钮未在等待内出现，322-rate 单例复验通过。322-static 格式、ESLint、应用类型检查和 diff 通过。临时页面已移除。

## 323. 限流提示和备选模型

- [x] 对照原版 rateLimitBanner，校验长名称、备选项缺失、失败重试、作用域和无自动重发。
- [x] 真实组件桌面和窄屏合成验收，复验 §322 测试组。无实际模型写入。

§323 Chrome 880×616 浅色和 320×616 暗色，合成事件、模拟写入拒绝后再次点击成功。artifacts/ui-comparison/conversation-323/1220,640-{before,after,failure,recovered}.png。修复长名称裁掉后续按钮、无候选仍提示切换、重复候选占用名额、错误状态跨事件残留及暗色关闭按钮对比度。去重按 provider_id 和 model_id，最多三项。保留主动点击才切换、不自动重发，临时页面已删除。未调用真实配置写入。

323-before 1 项预期失败、2 项通过。323-full 同 §322 组加空值与重复候选回归 9 文件 157/157。§322 首次限流用例未找到备选按钮，单独复验和此轮完整组都通过，未调超时或放宽原断言，首次失败原因未确定。测试后仅补关闭图标色和导入空行，浏览器复验见 failure 与 recovered。

323-static 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。另检查中英文限流提示及媒体占位符。FC31 暂停，FC02/03/05 与 T08 仍按真实数据和设备证据核对。

## 324. FC24 浏览器页面缩放

- [x] 在临时 Chrome 配置对照实际布局宽度、设备像素比和视觉视口，核对 100% 与 200% 两档。无真实改变时保持待验收。
- [ ] 用新版实际路由检查已有会话与空态，核对工具入口、标题、阅读与输入区，按可见问题补正并复验。首屏性能不在本次验收内。

100% → 200% 同窗口布局宽度 1280 → 640，DPR 1 → 2，视觉视口比例均为 1。证据在 artifacts/ui-comparison/conversation-324。发现侧栏折叠时首次进入会缺少模型与附件。新版在列表为空时复用 store 在途请求，失败可重试。已用真实历史窄视口复验模型、附件、工作目录与审批入口。修复后仍需复验实际 200% 缩放和空态。

## 325. 消息前景与工具层级

- [x] 对照 IdeaGoal 浅色实测与用户提供的 Codex 桌面截图。正文使用主题正文色，工具标签、图标、箭头默认同为次级色，悬停、键盘聚焦和展开时加深。单步状态及耗时独立，保留运行和错误语义。不改背景。
- [x] 本地浅色历史核对五步折叠、工具展开、键盘收起和聚焦，正文 14px、工具 13px、状态 12px。定向 131 项通过，含智能体列表失败后重试。
- [ ] 暗色实际交互、带耗时的真实工具与第三方插件主题回归。FC31 继续暂停。

## 326. 消息时间与操作同步、暗色工具及低高度窗口

- [x] 主聊天消息时间随操作区一起显隐。真实历史鼠标指向正文、移动到标题、Tab 进入复制及离开分叉，操作区 opacity 在 0 和 1 间切换，位置稳定。执行耗时独立。
- [x] 390px Chrome 模拟触屏，用户与助手时间初始隐藏，打开助手更多仅显示该条时间及 44px 复制、分叉，Escape 后恢复。合成插件移除唯一动作无空菜单，触屏保留时间可读，撤销后恢复联动。
- [x] 暗色实际 ExecutionViewer 加合成记录，355px 宽，整轮 8分54秒、三步耗时、失败色与长名称键盘展开。文档宽与视口一致。未据此认定真实服务端计时和插件全量通过。
- [x] 新版内置欢迎区低高度压缩头像与标题，提示按宽度排列。640×356 工具收起时两条提示同时可见，390×435 单列。无候选/附件/反馈时展开工具区可多行显示模型、目录与审批。低高度展开时欢迎区可滚动，部分提示需滚动查看。实际页面缩放修复后仍待复测。
- [x] artifacts/acceptance/conversation/326-{welcome,composer,actions}.log 各 83、75、79 项通过，包含重复套件，不累加。Prettier、git diff --check 通过。未操作后端，临时验证页面已清理。首屏性能仍暂停。

## 327. 插件提交回调和分叉确认有效期

- [x] 欢迎页、用户内容卡片、整条请求与回答卡片的回调仅在当前已挂载且有效的注册期间可用。禁用后再恢复须使用新回调。未改变插件接口，仍经宿主提交。
- [x] 分叉入口撤回时关闭确认，放弃已离开入口的能力检查结果。重新点击必须重新检查。已发出的创建请求仍由原控制器跟踪。
- [x] 先验证 4 个插件反例与 2 个分叉反例失败，修复后定向及相关范围 51 文件 615 项通过。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。浏览器合成插件计数及分叉恢复通过，未实际发消息或创建分支。证据在 artifacts/acceptance/conversation/327-\*.log。
- [ ] 本地专项评审见 代码评审/2026-12-15-QwenPaw-327-消息操作与版本切换.md，未覆盖全工作区、外部插件、原生设备等总门槛。默认入口维持验收期现状。FC31 继续暂停。

## 328. 插件附件重试与提交状态

- [x] FC10/22/25 合成插件和模拟传输复现。状态查询失败保留附件，原先重新点击插件后成功会残留上一次导入的同一文件。仅匹配本次页面中仍在输入区的插件文件，按资源地址、文件标识、名称、类型和大小逐个复用。一次请求内重复项保留，用户同名同地址本地上传不参与匹配。提交成功只移除对应 ID，草稿与原附件保留。
- [x] 折平 SDK 文件列表后再判断空输入。提交中、停止中、未决追加或普通请求结果未知时，卡片不提供提交入口，调用时再核对当前状态，避免导入未决附件。编辑与提交仍分别控制。插件自己发出的外部请求不受此约束。
- [x] 328-red、328-gate-red 各 2 项预期失败。328-green 阶段 121 项通过。328-full 首次 618/619，限流备选模型按钮未在断言时间内出现，原测试隔离通过，未证实产品限流异常。补充运行时限流事件断言并等待动态导入，保留按钮、单次发送和无额外系统消息断言。artifacts/acceptance/conversation/328-final.log 覆盖新版核心、宿主、页面、插件注册与安装，51 文件 619/619。328-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未实发或变更后端。真实外部插件、多设备及完整 T08 仍未验收。FC31 按用户要求暂停。

## 329. T05 只读轨迹身份和刷新恢复

- [x] 核对后端只读契约。定时任务 trace.meta 可不含 agent_id，心跳可为 null；有值时必须与通知目标一致，保留既有 run_id 核对。投影成功后一起更新记录和快照。归属不符、事件列表损坏、空事件或非文本错误详情均进入可重试状态，已有有效快照继续可读。
- [x] Chrome 390 宽暗色合成数据。首次成功、错误归属、空事件、成功恢复连续验证。没有独立结果的思考块不显示待确认，缺乏工具回执时仍显示待确认。无发送、停止或审批入口。
- [x] 侧栏传入后端 chatId，子会话 resolve 没有传 current_agent_id，不能做 session 别名转换。修正旧成功夹具与此契约不符的 ID。新增三例证明返回别的 chatId 或智能体为空时原本会误读，修复后拒绝读取并允许重试，成功后只读一次目标历史。
- [x] artifacts/acceptance/conversation/329-red.log、329-status-red.log、329-child-red.log 共 9 个新增反例先失败。329-green 359/360，选区测试在 Markdown 仍为纯文本时超时，改为等待动态模块就绪再保留原选区断言。329-final 361/361，329-child-final 18 文件 418/418。329-child-static 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。临时页面已清理。
- [ ] 本机 8004 只读检查，3 个启用智能体在排除应用自有会话后均无 source=subagent 记录，heartbeat/cron 通知总数为 0。未新建任务或改动通知状态，实际数据端到端验收仍缺样本。无 agent_id 的轨迹只能按运行 ID 和请求上下文定位，不能据此证明后端归属。FC31 暂停。

## 330. 消息操作前景色与 Advisor 跨会话保存

- [x] 桌面和 Chrome 390px 模拟触屏实测 MODE_239_DONE 历史。时间和复制、分叉默认色均为 rgba(20,20,19,0.58)。触屏改为行内展开，回答末尾不再被浮层遮挡。用户侧更多展开前后位置均为 (318.90,209.54)，页面无横向溢出。保留交互反馈色与执行耗时。
- [x] 合成请求复现 Advisor 同智能体新页面提前读取、读写响应归属不符三例。修正后等待前次保存释放，卸载取消等待，错误可重读，不自动重发。
- [x] artifacts/acceptance/conversation/330-regression.log 8 文件 111 项通过，330-actions.log 重跑 20 项通过，不累加。ESLint、Prettier、git diff --check、tsc --noEmit 通过。
- [ ] 真实触屏设备和真实 Advisor 双模型保存未验。未修改后端或实际配置，FC31 仍暂停。

## 331. 第三方后端模型保存确认与跨会话恢复

- [x] 核对 agents.py 的 backend-settings PATCH 会按能力忽略部分字段。新版只接受同智能体、同后端且与请求一致的返回值，保护变更后的模型与推理配置。重读缺少配置时不再当作清空。
- [x] 同智能体保存中禁用新打开的模型入口。未确认标记仅绑定当前内存中的智能体摘要，切换会话后仍可只读核对，避免重发或重新选择默认模型。摘要被替换、刷新页面或跨标签后不保留标记。
- [x] 合成接口测试覆盖错误归属、忽略字段、切换会话、旧请求保护、失败重读及默认值未确认。首轮联合检查发现改名遗漏，修复后 artifacts/acceptance/conversation/331-suite-final.log 8 文件 121 项通过，331-static-final.log 的 ESLint、Prettier、git diff --check 及 tsc --noEmit 通过。
- [ ] 未操作真实第三方模型配置，未验证真实保存与跨设备行为。FC31 仍暂停，T08 未收口。

## 332. 原生模型配置切回会话的读取顺序

- [x] 旧页面保存未结束时，返回该会话等待同一 agentId 和 chatId 的设置请求释放，再重新读取。重复刷新不重复创建等待，卸载取消订阅，其他会话独立读取。
- [x] 等待和确认读取期间，内置与插件入口保持忙碌。读取失败可重新读取，无自动重发。保存成功和失败、提前离开三例在修复前均复现。
- [x] 合成请求。artifacts/acceptance/conversation/332-suite.log 共 25 文件 300 项通过，332-static.log 的 ESLint、Prettier、git diff --check 与 tsc --noEmit 通过。未修改真实模型配置。

## 333. 主聊天设置保存与发送按钮联动

- [x] 活动管理器统一判断本会话设置和同智能体配置是否在途，主页面、提交准备与执行共用。限流切换模型释放请求后恢复发送，无需依赖提示组件仍挂载。保留授权确认等本地忙碌状态。
- [x] 主页面模拟同智能体其他会话、其他智能体、智能体级与当前会话设置的等待和恢复。修复前发送未禁用，修复后锁定范围正确，输入保留，无自动发送。限流失败与卸载回归通过。
- [x] artifacts/acceptance/conversation/333-suite.log 28 文件 372 项通过，包含上节重复套件。333-static.log 的 ESLint、Prettier、git diff --check 与 tsc --noEmit 通过。
- [ ] 本轮为模拟接口和组件验证，未真实触发限流或更改模型，未新增浏览器视觉验收。FC31 按要求暂停，T08 仍待完整验收。

## 334. 用户消息图片和文件大小排版

- [x] 在 QwenPaw 实际组件前缀下改用图片容器专属样式，长文件名保留换行，大小与单位不拆行。使用真实 ConversationTimeline 及合成图像、音频、文档在 Chrome 对比截图。桌面与 350px 视口首图右侧偏移分别从 144px、137px 降为 0，窄屏大小标签由 111px 高恢复到 22px，文档无横向溢出。
- [x] artifacts/acceptance/conversation/334-media.log 4 文件 116 项通过，334-static.log 的 ESLint、Prettier、git diff --check 与 tsc --noEmit 通过。临时验收页已删除。
- [ ] 可预览媒体下方文件名与下载常驻展示取舍待确定，普通文件入口保留。本轮未验证真实音视频播放。

## 335. 历史媒体解码状态与图片键盘预览

- [x] Chrome 实际历史读取截图所示 audio-252.wav。原文件为 0.5 秒，浏览器 duration=0.5，readyState=4，无加载错误。video-257.mp4 的 duration=5，readyState=4，无加载错误。此轮只验证加载，播放证据见 §257。
- [x] 真实图片验收会话中预览容器原先 tabIndex=-1。共享消息组件将预览入口纳入键盘顺序，增加可访问名称和焦点轮廓。Chrome 实测 Enter 和空格打开预览，Escape 关闭后焦点回到原图。
- [x] 新增键盘测试修复前失败，测试环境关闭动画并等待图片可见。artifacts/acceptance/conversation/335-final.log 的 4 文件 118 项通过，335-final-static.log 的 ESLint、Prettier、git diff --check、tsc --noEmit 通过。
- [ ] 预览成功时的文件名与下载行仍按原设计展示，等待用户选择。未验证 Safari 和真实触屏设备。未重发消息，FC31 暂停。

## 336. 请求转换的会话身份和配置边界（FC22）

- [x] 核对新版已有会话 settingsId 来自 chat.id，运行时路由仍保留 session_id、user_id、channel。提交准备捕获已确认的 chatId，草稿只绑定首次实际分配的 chatId。同智能体同 runtimeSessionId 不允许跨 chatId 复用准备结果。在模型查询和插件分发前拒绝错误归属。本次未改后端的运行路由及其限制。
- [x] 兼容性变化仅限新版。核对 console.py 对配置的持久化逻辑后，将 request_context 的 session_model、session_thinking、session_project_dir、session_project_dirs、approval_level、backend_controls 保留给宿主。插件对这些字段的注入或覆盖在最终提交前移除；无显式宿主值时沿用默认语义。依赖这些字段的现有插件需调整。插件仍可变换消息和其他上下文字段。原版接口及转换行为不变。
- [x] 原先三例失败。新增草稿首次绑定和主页面到模拟 transport 的验证。首次主页面测试发现套件默认模拟整个准备函数，新增用例已改用真实提交准备并模拟模型查询。artifacts/acceptance/conversation/336-final-suite.log 29 文件 410 项通过，336-final-static.log 的 ESLint、Prettier、git diff --check、tsc --noEmit 通过。
- [x] OpenUI 源码入口加载后通过实际 installHostSdk 注册转换，保留 ui_capabilities.openui、其他能力和 STRICT 审批。336-openui.log 1 项通过，脚本 336-openui.test.ts.txt 的执行位置为 console/src/plugins/hostSdk/openui336.test.ts，验证后移出源码。只模拟样式注入及模型查询，未真实发送。
- [ ] 发布包加载、外部插件组合和真实运行仍待验证。未修改原版、后端或实际配置。FC31 继续暂停。

## 337. OpenUI 主聊天与 Computer Use 组合验收（FC22）

- [x] 在 Vitest 隔离进程加载 OpenUI 源码入口和实际宿主 SDK。初次源码直连遇到两份 React，按插件 scripts/build.mjs 的外部依赖约定将测试进程中 React、ReactDOM 指向宿主实例，测试结束恢复。未运行构建。模拟虚拟样式注入，不据此判断发布包或视觉效果。
- [x] 337-main3.log 的 ChatNext 模拟测试使用真实提交准备、受控模型查询、模拟历史和传输。同 agent、同运行 session、不同 chatId，保留的旧卡片收到归属错误；切换冻结期间当前卡片被拒绝，解冻后仅发送一次，目标为当前 chatId，运行 session_id、OpenUI 能力和消息内容正确，未发送的用户草稿保留。
- [x] 337-combo2.log 中实际 Computer Use dist/index.js 与 OpenUI 源码共用宿主注册表。合成审批可见，流式 OpenUI 按钮点击未提交，完成时保留同一组件，提交使用正确 agentId 与 chatId。解除绑定后不再提交。无效程序由插件内部显示错误，不自动切换原文；完整轮次仍可通过回答复制操作获取原文。移除插件后恢复代码，审批按钮仍可见。未执行审批。
- [x] 调试中分别收窄了多条提示和多处复制按钮的定位范围，补齐用户轮次边界；只有助手的样本会触发不完整历史保护。验收脚本保留在 artifacts/acceptance/conversation/337-{main,combo}.test.tsx.txt，原执行位置依次为 console/src/pages/ChatNext/openui337.test.tsx 和 console/src/plugins/hostSdk/openui337.test.tsx。两项分别运行通过，临时测试已移出源码。git diff --check 通过，未改产品代码。
- [ ] 真实安装、插件发布包样式、桌面端实际权限仍待验收。FC31 继续暂停，T08 未关闭。

## 338. 紧凑工具栏键盘焦点与音频附件核对

- [x] Chrome 真实历史，模型设置打开期间从 640×355 缩至 320×355，关闭后焦点原先被工具栏裁掉约 21px。改为仅滚动工具栏使焦点可见，紧凑模式使用内侧轮廓。Tab 切至项目目录和 Shift+Tab 返回模型按钮，截图确认四边完整，无页面横向溢出。快捷指令首尾跳转可见，清空输入，未提交或保存设置。
- [x] 合成位置回归先失败后通过，见 338-red.log 和 338-final-composer.log，3 个文件 102 项通过。ESLint、tsc --noEmit、Prettier 与 git diff --check 通过，最后调整轮廓后复查格式和差异。
- [ ] 音频历史核实播放器下方仍常驻文件名链接与下载。收起方式待确认。窄屏为视口模拟，未复验真实 200% 缩放。FC31 暂停，T08 未关闭。

## 339. 新版切换期间输入法选词保护

本地专项评审，Codex，2026-12-15，INCOMPLETE。基线与复验 HEAD 均为 3585145b0d047d50e2d23c985c94d006fc5ae86f，暂存为空。本轮涉及未跟踪的新版输入、页面、宿主与测试 6 个文件及既有中英文资源 2 个文件。未覆盖完整未提交工作树。

- [x] Important，已修复。ConversationComposer.tsx:405 未报告组合输入，ActiveConversation.tsx:443 在核对空闲返回后无法识别刚开始且尚无已提交文本的选词。状态请求期间输入仍可用，发送门禁与草稿版本号均无法保护此窗口。原版已有 isComposingRef 检查，未修改原版。
- [x] 新版向宿主报告 composing，本地检查在发起请求前与响应后阻止切换。选词结束由用户重新点击，重新核对状态。沿用既有 permit 的 finally 释放路径，无新增全局监听、存储、同步网络或跨版本数据。状态请求已有超时与取消处理。
- [x] 首次试验误投隐藏 textarea，339-red.log 不计作证据。对可见 Lexical textbox 派发合成 compositionStart，暂停并恢复模拟 idle 后输入框被卸载，见 artifacts/acceptance/conversation/339-visible-red.log。修复后保留同一输入框，再次点击不查询，compositionEnd 后点击重新查 idle 并成功切换。已有草稿取消、运行、失联、路由变化、工作区变更测试一并复验。
- [x] console 下 vitest run --maxWorkers=2 定向 ChatNext、ConversationComposer、ConversationVersionHost、prepareVersionSwitch、activityGate 共 155/155 通过（339-verified.log，含预期异常路径输出）。定向 ESLint、Prettier、git diff --check、tsc -p tsconfig.app.json --noEmit 通过（339-static.log），双语 JSON 键读取正确。
- [ ] 未覆盖原生 IME、Safari 事件顺序或多视口提示截图。下载入口未改。FC31 暂停，T08 未关闭。

## 340. FC22 插件提交前的本地状态核对

- [x] 工作树 HEAD 3585145b0。ChatNext.test.tsx 模拟传输、插件和输入法事件。340-red.log 中欢迎页、消息卡片和 SDK 在组合输入未结束时均触发发送。先加组合输入检查后，340-settings-red.log 显示同一 React 提交周期内取得设置操作许可并点击插件时，欢迎页和卡片被执行层拒绝但 report.txt 已被导入。
- [x] ActiveConversation.tsx:544、568、651 统一读取编辑状态、当前 activation、版本冻结、当前 chat 操作及同 agent 配置保存。先检查再导入文件及准备模式。执行层继续独立检查。保留状态查询失败后用户主动重试的原流程，不清除其他草稿或附件。
- [x] 兼容性登记。新版 SDK 程序化提交在输入法选词及本地上传期间也返回已有 notReady 错误，不排队或自动重发。欢迎页及卡片提交被拦截时不导入插件文件。解除阻塞后用户重新操作可成功发送一次。未改变原版、后端或插件签名。
- [x] artifacts/acceptance/conversation/340-verified.log，Vitest 定向 7 文件 165/165 通过，覆盖 ChatNext、ConversationComposer、ConversationVersionHost、prepareVersionSwitch、activityGate、chatSubmit 和 attachments。命令另含未匹配的 activation.test.ts，未计入。340-static.log 定向 ESLint、Prettier、git diff --check、tsc -p tsconfig.app.json --noEmit 通过。
- [ ] 操作许可为合成场景，尚无真实外部插件和原生输入法组合实测。未改媒体展示，FC31 暂停，T08 未关闭。

## 341. 整轮折叠和窄屏工具摘要

- [x] 本地 Chrome MODE_239_DONE 真实历史，只读操作。同轮三条思考与两次工具调用收为“执行过程 · 5”，中间回复仅展开后可见。最终答案留在外面。此历史无可靠耗时，未用消息时间差补值。
- [x] 390px 下 update_goal 原先展开后从 157px 收窄至 115px，状态强制另起一行。共享 ExecutionViewer 的文字和状态按内容换行，图标和箭头留在两侧。实页 1440、768、390px 展开后均为 157×28px，页面无横向溢出。390px Space 收起同尺寸，焦点框可见。键盘操作时摘要纵坐标有变化，未由此认定全部滚动场景通过。
- [x] Vite 合成只读轨迹 320px 与 250px，长工具名、2.0 s 与 8分 54秒。首轮样例缺少主题，第二轮字号继承后两组实际均为 13px。最终直接指定 13 和 16.9px 的字号 token 并检查计算值。250px 输入长状态原来最后一个字单独换行，调整状态宽度后保持完整，整轮摘要箭头不再独占一行。320px 展开可读完整长名。样例在 artifacts/acceptance/conversation/341-sample.html.txt，已移出 console，截图仅在浏览器工具查看，未做真实缩放或设备验收。
- [x] 341-final.log 为 ExecutionViewer、ChatNext 130/130 通过，含预期模拟异常。341-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未验证真实长工具名流式刷新与原生触屏。FC31 暂停，T08 未关闭。

## 342. T22 消息操作切换焦点与设备

- [x] Chrome 模拟触屏，MODE_239_DONE 真实历史。原先用键盘打开第一条消息，Tab 到下一条再打开，旧操作和时间仍在。切回精确指针后隐藏的触发器仍为展开态，无悬停或焦点时操作栏 opacity 仍为 1。
- [x] ConversationTimeline 仅展开时监听外部 focusin、pointerdown 及触屏媒体条件变化，关闭和卸载时移除。390px 复验 Tab 到复制保持展开，继续到执行摘要后第一条收起，第二条分叉聚焦时仅第二条显示时间，Escape 回到更多。320px 下助手操作栏展开与收起高度均 44px，入口横坐标均 122px，宽 236px，无内部横向溢出。触屏转鼠标后两栏 aria-expanded=false、opacity=0，转回后两处时间均隐藏。未复制、创建分叉或写入会话。
- [x] artifacts/acceptance/conversation/342-red.log 复现焦点残留。首轮修复后 156 项通过。加入设备切换用例后，jsdom 桌面 CSS 隐藏更多导致角色定位失败，改按已挂载的 disclosure 定位。342-recheck-verified.log 中 ConversationTimeline、ConversationNavigation、ExecutionViewer、ChatNext 157/157 通过。342-recheck-static.log 中 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 本次使用浏览器模拟触屏，未验收原生混合设备。FC31 暂停，T08 未关闭。

## 343. FC05 / FC07 指令历史翻查与草稿恢复

- [x] main 与 HEAD 均为 3585145b0d047d50e2d23c985c94d006fc5ae86f。main 的 useMessageHistoryNavigation 对斜杠开头输入直接返回，新版同样会卡在召回的指令。Chrome MODE_239_DONE 实际输入 draft343，↑ 得到 /goal 带参数，↓ 仍为 /goal，无候选可关闭。
- [x] 新版 ConversationComposer 仅在历史翻查时抑制候选，活动翻查允许穿过已召回的斜杠文本。用户编辑立即退出翻查并重新匹配建议。保留多行边界、选区、组合输入和修饰键检查，未修改原版和历史接口。
- [x] 343-red.log 三例失败，含 /goal 带参数、/skills、末尾 @file。343-verified.log 的新版 Composer、useCommandTrigger、inputRecall、ChatNext 与原版 inputMessageRecall、inputMessageHistory、slashKeyboardUtils 共 7 文件 131/131 通过。343-static.log 定向 ESLint、Prettier、tsc --noEmit 与 git diff --check 通过。
- [x] 修复后 Chrome 同一历史实测 ↑ 召回，↓ 恢复 draft343，输入焦点保留。390px 再次召回，手动编辑 /sk 后仅出现 /skills，方向键和 Tab 补全保留尾部空格，输入 arg 后 ↓ 保留参数。临时输入已清理，全程未发送。
- [ ] FC05/07 原生输入法、Safari 仍待验证。FC31 暂停，T08 未关闭。

## 344. FC11 语音输入失败恢复与窄屏操作

- [x] main WhisperSpeechButton 对设备不可用、转写关闭、录音超限和其他失败有本地化提示，时长到限自动停止有提示。此前新版直接显示原始错误或浏览器错误码，时长到限无提示。
- [x] 语音状态携带失败类别、大小及已知上限，沿用现有双语文案，未知大小上限另给缩短录音建议。300 秒触发停止时保留时长提示。重试和取消清除旧反馈。共享浏览器识别入口也使用本地化错误与快捷键说明，紧凑图标仅新版启用，原版保留文字操作。
- [x] 344-red.log 五个定向反例失败。344-final.log 新版语音运行时、输入区、ChatNext、原版 WhisperSpeechButton 及转写接口共 147/147。覆盖迟到授权及结果、取消与卸载、拒绝权限后重新输入、服务错误后释放操作许可及重试、超限和快捷键。344-final-static.log 定向 ESLint、Prettier、tsc --noEmit 和差异检查通过。最后调整错误行布局后再次检查 Less 格式与 git diff --check。
- [x] Chrome 隔离样例使用真实 ConversationComposer、模拟设备及转写服务。最初仅输入区时 320px 录音操作分散三行。补上工具、附件占位与侧栏留白后，390px 所有操作一行，320px 录音状态及停止、取消、发送同排。服务关闭提示在 320px 完整显示，与发送同排；重试成功仅回填“测试文本”。未调用真实麦克风、上传音频或发送。样例移至 artifacts/acceptance/conversation/344-sample.html.txt。截图在工具中核对。
- [ ] FC11 真实设备、权限与实际转写服务仍待核验。FC31 暂停，T08 未关闭。

## 345. FC23 后台工具身份冲突与取消重试

- [x] 只读核对 tool_calls.py，列表及详情的 started_at 同源于 ctx.started_at，取消路由依赖 session_id 与 tool_call_id。345-red.log 两个模拟反例：取消前 GET 失败但界面显示结果未知，及同一编号的开始时间变化仍然发出模拟 POST。
- [x] 新版每次访问独立维护已知调用的首次有效开始时间。列表和详情发现矛盾后本次访问不再接受该编号，工具卡片与面板共用检查，冲突任务不读取新输出或发出命令。刷新后原任务不可操作，运行状态无法确认，列表冲突项计入未归属。退出时清理记录。开始时间仅作反证，不作跨会话归属凭据。
- [x] 核对阶段失败明确标为未发送，单项和批量遵循统一可取消条件。允许手动重试，POST 回执丢失仍按未知处理并阻止重复请求。无自动重发。补中英文提示。
- [x] 345-verified.log 101 项通过。首轮 345-static.log 报 TS1294，改为显式属性声明。增加真实运行时与卡片 owner 组合的合成归属反例，345-final.log 五文件 101/101，345-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。API、历史和任务数据均模拟，未操作真实后台任务。
- [ ] B09 保留。本次访问前已复用的编号、检查和写请求之间的变化及无 chat_id 的首次归属仍无法从前端彻底验证。真实后台任务与跨版本验收仍待补，FC31 暂停，T08 未关闭。

## 346. FC14 插件审批的回调有效期

- [x] 346-card-red.log 复现 4 个模拟反例。断网、408、503 后插件确认可误报成功，核对并重新提交后旧卡片能确认新请求。
- [x] 宿主仅接受成功 HTTP 响应后的插件确认，重新提交先撤销前次确认资格。插件卡片释放绑定时同步失效其回调。失败时保留未知状态，核对后可手动再操作。
- [x] 346-suite.log 三文件 19/19。346-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。仅模拟数据，未操作真实审批。
- [ ] B08 仍缺少唯一 chat 归属凭据。旧插件按 request_id 再次发起同 ID 请求的来源仍无法由回调失效机制证明。真实跨会话审批未验收。FC31 暂停，T08 未关闭。

## 347. FC19 消息媒体显示名和下载名

- [x] 只读核对 console.py 与 console/channel.py，默认 media 目录使用 uuid4().hex 加下划线前缀。347-red.log 复现本地文件名被当成 URL 截断的问题。
- [x] 新版仅对无显式文件名的本地图片、音频、视频，在父目录 media 且符合上述格式时去掉一层前缀。保留真实资源路径及普通文件的 UUID。区分原生路径中的 #、%20 与远程 URL 编码。下载按钮、链接仍保留。
- [x] 347-suite.log 合成回归 80/80，jsdom 有伪元素样式能力告警。347-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。Chrome 真实历史 AUDIO_257_DONE，桌面与窄屏截图目视核对 audio-252.wav、播放器及下载区，无页面横向溢出。未触发真实下载。
- [ ] 自定义目录不猜测前缀，手工放在 media 且同名规则的文件也可能被简写。是否收起整行待用户决定。FC31 暂停，T08 未关闭。

## 348. FC19、FC22 历史文件地址兼容

- [x] 核对 main 3585145 的 pages/Chat/utils.ts，历史文件缺少 file_url 时支持 file_id。348-red.log 复现新版原生文件卡片缺少入口、Files 插件收到 undefined 地址。
- [x] 原生消息及 Files 插件共用文件字段解析。仅在未提供有效非空地址字段时回退 file_id，保留显式非空地址，支持 fileName。音频空 audio_url 回退 data。未改持久消息或插件协议。
- [x] 348-suite.log 两文件 98/98，合成历史和插件，覆盖点击预览的原始路径及编码 URL、下载名、非法地址、插件数据和失败回退。含刻意抛错的插件日志和 jsdom 伪元素告警。348-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] files.py 的 preview_file 按文件系统路径处理，不能由不透明 ID 查询文件。若要支持此类 ID，需提供 ID 与授权路径的映射接口或历史返回可预览 file_url。未修改后端，未实测仅 file_id 的真实历史下载。FC31 仍暂停，T08 未完成。

## 349. FC19、FC22 插件文件预览回调有效期

- [x] 349-red.log 复现主聊天 Files 插件保留的旧点击回调仍调用过期预览函数。
- [x] 将原 usePluginSubmit 的有效期检查复用于文件预览。持续启用时绑定最新处理函数；停用再启用、替换再恢复、跨 chat 同消息 ID 和卸载后，旧回调不再打开预览。保留键盘触发元素供弹窗关闭后恢复焦点。
- [x] 349-suite.log 主聊天、查看器、插件合计 157/157。合成插件和历史，包含主动抛错的渲染回退用例。349-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 本次仅验证宿主传入的回调与触发元素，未实测外部插件安装组合或浏览器弹窗焦点返回。FC31 暂停，T08 未完成。

## 350. FC19、FC24 文件预览与焦点返回

- [x] Chrome 真实长文本转附件验收会话，Enter 打开文本预览。桌面宽 760，关闭按钮上 Escape 后焦点回附件链接；390px 窄屏抽屉宽 390，点关闭同样返回，页面未横向溢出。首次 Tab 到抽屉隐藏焦点哨兵，未验证完整 Tab 循环。
- [x] 350-sample.html.txt 使用实际预览抽屉与本地品牌图片的合成页面。窄屏同场景截图和可访问树确认两组同名链接和下载按钮，350-red.log 复现。图片直接复用媒体组件的下载操作，去掉重复文件行。复验保留一组，不影响音频消息入口。
- [x] 350-suite.log 预览与查看器 77/77，覆盖图片错误和重试，jsdom 伪元素样式有告警。350-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未下载真实文件，未核验外部插件抽屉焦点。FC31 暂停，T08 未完成。

## 351. T08 跨模块回归与版本默认值核对

- [x] 最初 git ls-files 不支持 --relative，过滤列表为空，停止误启动的全量 Vitest。改用工作目录相对路径并校验非空。351-files.txt 当前改动 91 个测试文件，首轮 351-regression.log 1572 通过、6 失败。运行中同时修改了路由接线及其测试，因此该轮不能作为固定代码验收。路由两文件 351-route.log 20/20。
- [x] builtinRoutes 原新增组件热更新警告已消除。页面组件移入 ConversationRoute，产品路由和导航共用 initialConversationVersion。新增用例验证验收期首次进入 legacy 与保存 next 选择，不修改用户偏好规则。T08 启用时还要同步 main.tsx 中预载判断，FC31 暂停。
- [x] 主聊天与只读公式用例首轮 5 项失败时 DOM 仍为原文，后续同文件已有成功富渲染。公式测试准备真实渲染模块、等待段落与加粗节点，不改产品渲染流程。351-math.log 包含独立加载失败用例 16/16。
- [x] 固定代码复跑 351-final.log（清单另加 builtinRoutes.test.tsx）92 文件 1582/1582。按 §12 另补 351-legacy-files.txt 的 9 文件 351-legacy.log 131/131。两组共 101 个不同文件 1713 项通过，无跳过。日志仍有 React act、ref、jsdom 环境警告及预期插件错误输出，不作为真实浏览器或设备验收。
- [x] 351-static.log 本轮五文件 Prettier、git diff --check、应用 tsc --noEmit 通过。351-source.txt 271 个 TS/TSX，用同一 ESLint 配置对照 main 与工作区，351-compare.log → 351-compare-final.log，50 错误 28 警告降为 50 错误 27 警告。与 main 数量和规则对应；原版 Chat message 依赖及 TabbedEditor activeDiff 警告行位置或依赖文本有变化。原有 lint 错误保留，不记为 lint 全绿。
- [ ] 仍有真实插件、设备、审批/任务等场景和完整工作区评审缺口，T08 未完成。未执行 build、提交、推送或修改后端。

## 352. 本地版本切换生命周期评审 · Codex · 2026-12-15 · INCOMPLETE

- [x] main 与 HEAD 同为 3585145b0d047d50e2d23c985c94d006fc5ae86f，暂存区空。评审当前未提交的版本宿主及会话路由调用链，修复范围为新增 ConversationVersionHost.tsx 与同名测试（相对 main 共 1079 行）。不作提交 SHA 裁决。
- [x] Important 已修复。ConversationVersionHost.tsx:119–125、251–269，旧页面注销时原来只清空 entry。相同 agent 下不同 /chat?q= 访问经 useConversationRoute 产生不同 draftId，ChatNext 更换 active.visit 而宿主 chatId 都为空。草稿确认或状态请求未返回时，identity 不变，不触发原 identity 清理。原 isCurrent 只能在异步操作返回时拒绝旧结果，无法及时取消旧弹窗、解除全局冻结。352-red.log 三项反例失败。
- [x] 当前注册退出时取消尚未接受的检查。正式切换已获得许可且准备卸载时继续冻结，到互斥挂载交界才释放。用两次受控状态查询验证双向切换，旧 idle 迟到不会解除第二次检查，第二次 running 拒绝切换且不写偏好。草稿替换不等待旧确认。既有卸载互斥及失败恢复用例保留。
- [x] console 下 vitest run --maxWorkers=2 src/features/conversation-host/ src/pages/ChatNext/ConversationRoute.test.tsx，352-final.log 85/85，含主动模拟挂载异常。352-static.log 首轮未使用 mock 参数已修正，352-final-static.log 定向 ESLint、Prettier、git diff --check 及应用 tsc --noEmit 通过。
- [ ] 本次模拟页面替换与 API，不覆盖真实浏览器弹窗并发导航和全部工作区。首屏性能仍暂停，启动预载默认值仍按 §351 登记，T08 未完成。

## 353. FC24 切换确认取消与浏览器导航

- [x] 真实 Chrome 从 MODE_239_DONE 进入新任务，临时输入后打开切换确认，未确认直接后退。桌面和 390px 下旧弹窗消失，原会话无旧稿，输入后发送可用，清空后禁用。仅验证不同页面导航，同 scope 更换仍以 §352 受控测试为证。
- [x] 取消焦点异常。首次 Escape 曾读到底部聊天工具，独立复测点击与 Escape 均可能停在 body。353-red.log 复现当前页取消未恢复焦点。仅原页面仍在、无新检查且焦点未被接管时返回版本按钮，窄屏按钮隐藏时返回顶栏菜单入口。
- [x] Chrome 复测 390px 点击及 Escape 回到更多对话操作，768/1440px Escape 回到切回原版，临时草稿仍在。首次快速点击取消未关闭，稳定后再点成功，未确定是否与动画或自动化时序相关。修改后复测 390px 后退后可在历史会话编辑，无遗留弹窗。清空临时内容，未发送或确认切换，已还原视口。
- [x] 353-suite.log 版本宿主与 ChatNext 七文件 147/147，含卸载替换和焦点已经移走的反例。353-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 未覆盖原生触屏、Safari 和真实跨版本执行恢复。本轮为本地浏览器交互检查，未保存对比截图。FC31 仍暂停，T08 未完成。

## 354. FC24 切换弹窗快速取消与同会话页面替换

- [x] Chrome 实际宿主合成样本 354-sample.html.txt，使用固定模拟 running，未调用实际执行接口。390px 记录切换后 329ms pointerdown、353ms click 命中 ant-modal-wrap (255,231)，359ms 才记录 antZoomIn 开始，654ms 结束。相同位置在稳定后命中取消。§353 快速取消未关闭已复现，未进入 onCancel。
- [x] 仅在版本丢弃/放弃跟踪确认中沿用 SharedModal 的空 transitionName、maskTransitionName，按钮位置从出现起稳定。复测相同坐标 287ms 命中取消，289ms 解锁。连续 5 次点击、2 次 Escape 均退出并恢复版本入口。切换同 agent/chat 的页面实例 #a → #b 后弹窗消失且冻结解除。合成确认触发 running 拦截，仍为 next。
- [x] 本地真实聊天页 390px 两次、768 和 1440px 各一次快速取消，弹窗数均归零，焦点按视口回到更多对话操作或切回原版，临时内容保留，清理后恢复视口。没有发送、确认真实切换或写业务配置。
- [x] 354-suite.log 版本宿主与路由 88/88；354-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未实测原生触控、Safari 或系统减少动画偏好。FC31 按要求暂停，T08 仍待验收。

## 355. FC02、FC03、FC05 技能目录取消与重试

- [x] 只读查询当前本地 /agents、/skills、/loops，两个已启用原生智能体技能目录均为空，模式来源均 builtin。Chrome 新版实页 / 展示 new、clear、compact、skills、mission、goal，/sk 仅剩 skills，Tab 补全 /skills 加空格，清空后发送禁用。未发送、未安装或调整技能。
- [x] 355-red.log 模拟目录请求，旧访问未传入取消信号、迟到结果正常返回且可写入缓存、异常响应直接返回三个反例失败。useCommandTrigger 将已有访问取消信号传递到 skillApi.listSkills，命中缓存前及写入前检查取消，拒绝异常目录结构。未传入信号的调用保留现有 TTL、重试和请求头规则。
- [x] 355-suite.log 六文件 323/323，覆盖新旧对话、技能管理、目录与缓存。模拟 A → B 后 A 请求取消，同 agent 新目录先返回，旧响应迟到不会覆盖，异常目录可立即重试。355-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 及 git diff --check 通过。
- [ ] 真实非空技能和插件模式仍缺样本；本次不保证其他未传入信号的并发请求顺序。FC31 继续暂停，T08 未关闭。

## 356. FC02、FC05、FC13 模式选择与斜杠原文

- [x] 对照 main 的 prepareLoopModeMessage / beginLoopModeSubmission。选中目标模式后输入单个斜杠或斜杠接空白，原版保留原文。356-red.log 新版错误注入 /goal 且误标 starting，另有异常状态、异常目录未拒绝及前例未消费 mock 污染后例，共 6 项失败。
- [x] 统一按开头斜杠判断是否允许注入所选模式，保留显式模式识别。按后端 LoopModeInfo 校验目录和已激活模式，拒绝无效状态并允许重新读取，目录重试不清空技能。隔离 mock 队列。
- [x] 356-suite.log 运行时、目录、ChatNext、原版 loopStore 与 loopSlashSuggestions 五文件 110/110。356-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 及 git diff --check 通过。Chrome 实际界面显示默认、任务、目标及六条指令，Escape 后可保留斜杠加空格，清空后发送禁用。未发送消息。
- [ ] 提交原文和失败恢复用模拟数据验证，真实插件模式仍缺。FC31 暂停，T08 未完成。

## 357. 整轮折叠耗时与重复终态

- [x] 用合成事件复现重复结束响应将本地观察值从 100 ms 延长至 780 ms，见 artifacts/acceptance/conversation/357-red.log。首次结束即停止观察，同一响应迟到的完整服务端时间仍能校准，切换响应时重置。
- [x] 357-suite.log 三文件 111/111，覆盖实时投影、会话与执行查看器。357-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 本次未发送实际请求或重验浏览器视觉。B06 历史缺少可靠起止时间仍用步骤摘要。媒体常驻下载行未调整，FC31 暂停，T08 未完成。

## 358. 整轮折叠计时文案和窄屏复验

- [x] Chrome 合成只读轨迹复现“用时 已观察”“用时 观察中”，358-red.log 同时复现英文 Elapsed Observed。仅服务端时长加用时前缀，本地保留观察状态和来源提示。
- [x] Chrome 320px 同场景前后截图在工具内检查。折叠后分别呈现“用时 8分 54秒”“已观察 8分 54秒”和更新中的“观察中”。展开第二组及长工具名，明细与最终正文分离，页面 scrollWidth 与 innerWidth 均为 320。样例 artifacts/acceptance/conversation/358-sample.html.txt 已移出 console。未实测真实 SSE、原生触摸或完整桌面布局。
- [x] 358-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。358-suite.log 首轮并行 150/151，ChatNext.firstHistory 等待 Markdown 正文精确匹配超时；未改断言、超时或首屏逻辑。358-serial.log 单 worker 和 358-repeat.log 原并行度均为 151/151。首次超时根因未确定，保留不稳定风险。
- [ ] FC31 暂停，T08 未完成。

## 359. 收件箱工具未完成状态

- [x] 核对 inbox_trace_store.py 保存会话消息及 finalize_trace 的 Unix 秒，插件 sdk.py 的工具中间块为 RUNNING。没有外层事件状态时，旧投影把 running 工具默认标为完成。359-red.log 在运行中、超时、取消和成功四种整轮状态下复现。
- [x] 修正只读收件箱投影。仍运行时保留执行中，结束后缺少工具终态显示结果待确认。明确失败和中断在折叠与展开时均可读。359-suite.log 三文件 87/87，359-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 及 git diff --check 通过。
- [ ] 使用模拟轨迹，未触发真实定时任务，也未用单条事件时间推断工具耗时。FC31 暂停，T08 未完成。

## 360. 收件箱详情切换与过期导航

- [x] 360-red.log 共四项失败。旧请求失败后的回退正文会覆盖下一条通知，关闭详情后迟到的轨迹、会话列表或异常仍触发查询、导航或错误提示。Modal 隐藏时可能保留标题组件，仅靠按钮卸载无法保证失效。
- [x] useTraceViewer 按每次打开创建失效信号，替换通知、关闭或卸载时使旧回调失效，加载新轨迹前清空旧内容。ViewCronSessionButton 查询各阶段和错误提示使用同一个信号，重新打开不沿用上一轮 loading。未改变聊天匹配规则、接口及后台执行。
- [x] 360-suite.log 收件箱 14 文件 278/278，360-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 及 git diff --check 通过。
- [ ] 旧 HTTP 请求仍可能完成。并发场景用模拟请求与 React 组件验证，未操作真实通知、未更改已读状态。FC31 暂停，T08 未完成。

## 361. 收件箱详情与会话跳转核对运行归属

- [x] 361-red.log 复现四项错配，错误 run_id 或明确不同的 agent_id 会显示另一条轨迹或继续查找 chat。现有详情、查看会话与新版只读组件共用 assertInboxTraceIdentity。详情失败使用通知正文，跳转失败保留当前页面并报告查询失败；定时任务允许省略 owner，通知缺失 agent 时沿用默认智能体。
- [x] 361-suite.log 收件箱和 ExecutionViewer 合计 15 文件 366/366，361-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 仅模拟响应。方案 B10 已补充超过 256 字符的目标用户标识在后端缩短导致定位不可靠的原因和建议，未改后端。未操作真实收件箱，FC31 暂停，T08 未完成。

## 362. T05 只读预览故障隔离

- [x] 只读 GET 核对本地 8004 的 cron、heartbeat、mail、skill_autoupdate、memory 共 0 条通知。三个启用智能体普通会话分别 32、2、0 条，归档均为 0，未找到子智能体。362-sources.log 仅保存计数，不涉及通知内容和已读写入。
- [x] 362-red.log 合成收件箱预览渲染失败向外抛出。ReadOnlyPreview 复用 ConversationPageBoundary，仅在子智能体历史、收件箱执行轨迹、只读附件预览局部显示错误，可关闭或主动重试。子智能体预览加载中提示补齐中英文。
- [x] 362-final.log 侧栏、收件箱、共享查看器和文件预览四文件 133/133，模拟渲染异常和懒加载首次拒绝，重试时保留历史正文节点。预期错误栈来自合成失败。362-final-static.log 定向 ESLint 无错误、SidebarSessionList 原有 toggleDateGroup 警告 1 条，Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未实测浏览器缓存永久拒绝模块或真实轨迹。持续加载错误时仍可能需要关闭预览。未执行真实任务，FC31 暂停，T08 未完成。

## 363. FC19 用户消息原生播放器尺寸

- [x] Chrome 访问本地真实历史 VIDEO_255_DONE 和 AUDIO_257_DONE。原 64×64 视频在 1440 和 320px 下均只显示更多菜单。320px 的音频控件原宽 201px，更多菜单贴到右缘。页面已有的本轮执行失败提示是历史运行结果，和视频播放状态分开验收。
- [x] 独立用户附件视频宽度设为 300px，受现有最大宽高限制，保留 object-fit: contain。主聊天含音视频的请求行窄屏允许使用可用消息宽度，文本仍为独立气泡。未改助手视频、下载策略、发送数据或原版页面。
- [x] 修改后同场景截图在浏览器工具内对照，真实视频 1440px 时为 300×300，320px 时为 236×236，两个视口 scrollWidth 等于 innerWidth。320px 下空格播放，蓝色焦点框、暂停、全屏、更多和进度条可见，结束时 ended=true、currentTime=1、无媒体错误。音频在 320/390px 分别为 236/260px，更多菜单完整显示。363-media.log 三文件 107/107，定向 Prettier、git diff --check 通过。
- [ ] 使用 Chrome 桌面视口模拟，未验证原生触摸或 Safari。媒体下方常驻链接和下载入口仍待确认。FC31 继续暂停，T08 未完成。

## 364. 长错误不能遮挡历史与输入

- [x] 合成执行与提交失败，实际 ConversationComposer 和 ChatNext 页面样式。390×778 下未断开的错误内容让主区域 scrollWidth 达 12022px，执行错误高 759px，把发送按钮推至 y=911。364-red.log 测试复现全部详情直接显示。
- [x] ConversationErrorNotice 用于新版提交、普通执行、文件与指令错误。100 字符以内直接显示，更长时显示摘要，详情局部滚动。保留未确认和停止流程各自的核对操作，不重发、不改传输逻辑。
- [x] Chrome 合成样例 364-sample.html.txt，已移出 console。390px 下折叠后主区域 334px 无横向溢出，展开后 End 滚动至 613px，发送按钮 y=723。1120px 下展开区域高 130px，320px 下 Enter 展开、Space 收起，重试前草稿保留，模拟成功后才清空。截图仅工具内对照，未真实发送。
- [x] 364-suite.log 100/100。增加收起文案后 364-final.log 与类型检查同时运行时 99/100，ChatNext 插件 owner 用例等待 textbox 超时。未改断言或超时，364-repeat.log 同参数复跑 100/100，保留偶发风险。364-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未验证真实服务端长错误或原生触摸。FC31 暂停，T08 未关闭。

## 365. T08 跨模块回归与独立插件声明验收

- [x] 365-files.txt 合并当前 console/src 改动的测试、§351 清单、内置路由及收件箱测试。365-suite.log 运行 vitest run --maxWorkers=2 --reporter=verbose，115 文件 2075/2075，无跳过。按日志逐文件比对，实际集合与清单一致。365-hash.txt 对 301 个 console/src 改动文件及其他选中用例共 323 个文件的 SHA-256 前后比对无变化。未覆盖仓库全部测试。日志有 jsdom、React 警告和故意抛错用例。
- [x] 公开 SDK README 新增片段独立消费时缺少 getHost 导入并使用未声明 QwenPaw。365-sdk-red.log 非 Console 路径检查共 13 个类型错误。三段示例改用公开 getHost，注册函数返回清理回调，并在旧宿主跳过无相应能力的注册。保留现有 SDK 版本。
- [x] 从 README 逐段提取到 365-trigger.ts、365-actions.ts、365-send.tsx。以本地 SDK index.d.ts 和已安装的 React 类型执行严格 tsc --noEmit，skipLibCheck=false。365-consumer.tsx 同时检查禁止改写 pending、调用未提供的 submit 和虚构内置动作。365-sdk-final.log 通过。另用仓库 check.mjs 对仅三份示例的项目独立检查，无抑制注释，365-check.log 无发现。使用本地模拟 manifest，不代表已发布 SDK 或实际安装插件验证。
- [ ] FC22 真实外部插件、FC31 暂停项与 T08 其他门槛保留。当前首次用户仍按验收期配置进入原版。未改后端、未构建、未提交。

## 366. T08 版本选择与测试告警核实

- [x] 365-suite.log 中 React.jsx 类型无效警告 36 条。365-probe-verbose.log 两处首个栈均指向 @agentscope-ai/chat/lib/DeviceAction/actionMap.js。23 个图标实例中 18 个引用测试替身缺失的 13 个导出。核对真实图标包 index.js 及声明包含对应符号后仅补测试替身。365-icons.log 收件箱与工具卡片 44/44，原 36 条警告消失。另有环境 Notification、forwardRef、act 警告，未屏蔽。探针已移出应用目录。
- [x] 版本选择去除 main.tsx 中单独写死的 legacy。启动与未挂载时导航均从 readConversationVersion 默认读取 initialConversationVersion，产品路由仍使用该常量，已挂载宿主优先自身状态。首次访问仍为 legacy，未改加载时机或偏好。§351 所述后续启用时手动同步 main.tsx 的事项已消除。
- [x] 366-red.log 新增无参读取契约在原实现下缺失、无效或不可读偏好时均为 undefined，原生产调用有显式参数，不据此宣称已有用户出现该问题。366-suite.log 七文件 107/107。366-static.log 本轮四文件 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。§365 全组运行在本节修改之前，后续两次定向复验不与全组相加。
- [ ] 无新浏览器或真实插件安装验证。FC31 仍暂停，未切换产品默认值，T08 未完成。

## 367. T08 插件缓存默认控件的动作归属

- [x] 本地未提交工作区，基线 3585145b。本轮三份前端文件均为未跟踪新增文件。ConversationComposerControl.tsx:106 原先直接把 children 给插件。缓存可发送时的 defaultControl 后，即使宿主随后禁用提交，旧按钮仍然调用旧 submit 闭包。367-red.log 确认模拟提交收到一次草稿，不据此推断真实服务收到请求。
- [x] 只为插件收到的按钮替换 onClick，经过与 activate 相同的当前状态、注册、在途和卸载检查，覆盖发送、停止、模型入口。原生回退不变。插件缓存元素可能仍显示过时外观，宿主阻止派发。
- [x] ConversationComposer.test.tsx:1938 禁用后不提交，恢复后提交一次。ChatNext.test.tsx:2810 相同 runtimeSessionId 的 A→B→A，重放第一次访问时的默认发送按钮，两次都无模拟传输且当前草稿不变，当前按钮仅向 A 发送一次。367-final.log 初版测试直接对富文本 textbox 写 value 失败，按现有用例使用 textarea 后 367-retest.log 五文件 139/139。367-static-final.log 三文件 ESLint、Prettier 和应用 tsc --noEmit 通过，git diff --check 仅覆盖已跟踪差异。
- [ ] 本地评审仍为 INCOMPLETE。以上为合成插件和模拟传输，未做真实安装或浏览器复验。未改媒体入口、后端和首次默认版本。FC31 仍暂停。

## 368. FC19 / FC24 多附件异常隔离与键盘重试

- [x] 368-red.log 合成历史中本地路径含孤立 UTF-16 代理项时，encodeURIComponent 抛出 URIError。mediaUrl.ts 在路径编码前拒绝异常字符，正文和含合法 emoji 的文件链接可同时渲染。原有链接和下载按钮的可见性未改。
- [x] 多个附件的下载、重试原本无法按文件名区分。MessageContent.tsx 使用本地化动作加文件名作为按钮可访问名称，figure 以文件名命名。368-focus-red.log 复现重试后焦点丢失。仅替换持有焦点的预览元素或重试按钮时局部恢复焦点，异步失败不抢其他附件的焦点。
- [x] Chrome 临时页面 368-sample.html.txt 使用实际组件和合成数据。首次键盘 Enter 重试 sample.mp4 失败后焦点变为 BODY。修复后分别落到 BUTTON 重试 sample.mp4 和 BUTTON 重试 notes.wav。可访问树显示坏路径单独降级，三个下载动作含各自文件名。样例已从 console 移出。
- [x] 368-final.log 新增分组名称后两项旧查询同时选中播放器和分组，限定为 audio/video 并独立断言 figure。368-retest.log 查看器、输入区、插件三文件 152/152。368-static-retest.log 三文件 ESLint、Prettier 和应用 tsc --noEmit 通过。git diff --check 仅覆盖已跟踪差异。
- [ ] 未验证系统读屏器、Safari 和原生保存对话框，不据此关闭 FC19/FC24。未改后端、未切换默认版本、FC31 仍暂停。

## 369. FC19 / FC22 历史附件的插件展示地址

- [x] 后端 app/chats/utils.py 的 \_resolve_content_url 返回本地绝对路径，原版 pages/Chat/utils.ts 转换展示地址。新版用户子卡片直接传存储路径。369-red.log 合成请求复现 Images 收到未编码本地路径、无效地址和 undefined。
- [x] MessageContent 与 ConversationRequestCards 共用 transport/mediaUrl.ts 的 conversationMediaSource。Images.url、Audios.src、Videos.src 使用预览地址，同类继续聚合。无效来源单独走默认降级；Files 保持原路径和受控打开回调，视频 poster 原样保留。未修改历史或提交结构。与原版一致，启用鉴权时预览 URL 可能含凭据，插件应仅用于本地展示，不记录或外传地址。
- [x] 369-suite.log 查看器、插件、主聊天三文件 169/169。369-static.log 本轮四文件 Prettier、ESLint、应用 tsc --noEmit 通过，git diff --check 仅含已跟踪差异。
- [x] 369-sample.html.txt 临时页面使用真实 ConversationTimeline 和两条 §257 本地验收会话的用户历史，只读。Chrome 合成 Videos / Audios 插件加载和卸载后两次检查均为视频 5 秒、音频 0.5 秒、readyState 4、error null，均在附件区且不在正文内。卸载后恢复原生文件名和下载。临时入口已移出 console。
- [ ] 未运行真实第三方插件安装、鉴权环境、原生终端或本轮手动播放。FC22 仍未关闭。未改后端和媒体操作显隐，FC31 暂停。

## 370. FC10 输入区文件粘贴、拖入与能力恢复

- [x] 370-red.log 三项反例。未提供 onFiles 时粘贴文件没有任何提示且可进入文本粘贴逻辑。文件项存在而 FileList 为空时，拖入和粘贴都未处理异常。
- [x] ConversationComposer.tsx 共用 transferFiles。识别文件传输时阻止默认文本插入，优先完整 FileList，项目数更多时改从 items 读取，不拼接两份列表。读取不全时整批不交给 onFiles，明确提示重新选择。上传阶段原有的单文件限制和重试规则不变。错误中文和英文已配置，其他语言沿用英文回退。
- [x] Chrome 370-sample.html.txt 使用实际编辑器与合成 ClipboardEvent、DragEvent。首次复现附件能力恢复后旧提示残留，改为只清除 cannotAdd，复验禁用粘贴、恢复支持、拖入和再次粘贴的文件回调累计数量依次 0、0、2、4。草稿保持，恢复即隐藏旧错误。无上传、无发送、无系统剪贴板改动，临时页面已移出 console。
- [x] 370-retest.log 输入区、附件 runtime、ChatNext 112/112。370-static-retest.log 定向 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。
- [ ] 合成事件不代替原生系统拖放、设备权限和跨浏览器验证。FC10 及 T08 保持开放，首屏优化继续暂停。

## 371. FC24 多语言消息与输入区

- [x] 扫描新版 conversation、conversation-host、ChatNext 非测试文件的 270 个直接字符串翻译键。en 两个无直接键的 count 调用均有 one/other，zh 无缺项。ja、id、ru、pt-BR 各 203 项、vi 214 项没有同名本地条目。该数字包括可正常回退的键，不代表渲染错误数量，也不覆盖动态键。
- [x] 371-red.log 对七种语言直接验证 64 个消息、工具、附件、语音、输入等键及插值参数，原先五种非中英文语言失败。补齐相应本地文案及葡萄牙语占位提示。371-direct-keys.log 复核直接键缺项降到 155 / vi 160。审批、后台任务、版本切换等仍有英文回退，未宣称完整翻译。
- [x] ExecutionViewer 原有折叠失败/中断用例拓展到七种语言，关闭英文回退。371-suite.log 首次从 i18n 模块加载资源触发全局初始化影响 21 项旧断言。改为直接加载 JSON 到隔离实例。371-final.log 三文件 142/142，371-static-final.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [x] Chrome 合成 371-sample.html.txt 以实际 ConversationComposer 与 ExecutionTimingLabel 切换 pt-BR、vi、id、ja、ru，视口 390 CSS px，主区域与页面 scrollWidth 都为 390，草稿不变。8 分 54 秒、文件名、12 MB / 10 MB 超限、重试、删除、工具与发送均正确插值。目检葡萄牙语与俄语长提示换行。已恢复视口、移出样例。
- [ ] 仅覆盖上述组件与合成数据，未验完整多语言页面、系统输入法、真实缩放或全部动态键。FC24、T08 未关闭，FC31 继续暂停。

## 372. T07 / FC24 版本切换未确认状态与窄屏提示

- [x] 372-red.log 和 Chrome 合成宿主复现阻止切换后语言切成中文，提示仍为原英文。宿主改为保留原因枚举，渲染时翻译，不重新触发状态请求。补齐五种语言各 23 个版本切换键，含草稿、未确认附件、工作区修改与放弃跟踪提示。未修改切换门禁、后端接口、偏好或默认值。
- [x] 372-sample.html.txt 独立样例，使用真实版本宿主与模拟未确认状态、模拟 idle 响应。320 CSS px 下英文放弃跟踪按钮右边界从 383.13 收回至 308.00；仅页面 scrollWidth 无法发现此裁剪。七种语言均验证切换提示更新。第一次改用所有按钮自动高度时发现普通按钮客户区高度从 23 降到 16，最终限定到放弃入口，普通按钮恢复至 23。最终英、俄语 320 宽的长按钮高度为 40、56，无内部纵向溢出，俄语 768、1440 宽均为 24。俄语确认框点取消后保留原页面并返回切换入口焦点。已恢复视口并移出临时页面。
- [x] 372-final.log 宿主、切换流程和七语种 87 键检查共 69/69，通过，含预期渲染失败日志。372-static-final.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 本节未做真实未知执行放弃或外部配置改动。审批、后台任务等其他国际化缺口继续保留。T08 未关闭，FC31 继续暂停。

## 373. T07 本地跟踪已确认时撤销失效的退出入口

- [x] 373-red.log 两个宿主反例。历史在点击放弃前已确认，原逻辑按普通切换直接卸载页面。核对首次 idle 时确认则仍弹出“结果未知”对话框。修复 prepareVersionSwitch，在两个确认前窗口取消过期意图。阻止原因变更为运行中等其他状态时保留既有拒绝规则。
- [x] 新版 ChatNext 集成用例模拟请求发出后丢失响应头。状态核对中由历史刷新返回匹配 qwenpaw_client_message_id 与终态，运行时收敛为 accepted/settled，页面保留，仅一次状态查询。对照组仍为 unknown 时，保留两次 idle 与明确确认才允许退出。两组各发送一次，无停止、无重发和恢复。使用模拟传输和原版占位页。
- [x] Chrome 合成宿主样例 373-sample.html.txt：第一次验证过期入口点击后保留当前页，但旧提示直到点击才消失。补充仅在放弃入口可见时由页面重渲染检查资格，失效即移除入口和提示。复验模拟确认到达后无需点击，页面 next、状态读取次数 0。临时页面已移出 console。
- [x] 373-expire.log 原版 ChatPage.coverage、新版 ChatNext、版本宿主、切换准备共 277/277。373-expire-static.log 五文件 ESLint、Prettier、应用 tsc --noEmit 通过，git diff --check 仅覆盖已跟踪差异。
- [ ] 未制造真实网络丢包、未执行真实放弃、未修改后端或首次偏好。未重渲染时仍依赖点击时复核；已打开确认弹窗之后的状态变化沿用现有最终检查。本轮证据不替代实际恢复验收。T08 未关闭，FC31 暂停。

## 374. 历史与实时消息的双向身份核对

- [x] 合成回归先复现 4 项失败。实时记录缺少轮次且 original_id 对应两轮历史时，执行中与结束后均可能丢掉两条历史。角色冲突、用户提交凭据冲突也会误匹配。
- [x] 保留各轮历史和未确认实时记录，拒绝角色和提交凭据冲突。相同历史位置的分片仍共用实时正文。未按文本去重。
- [x] runtime 15 文件 182 项通过，定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。证据在 artifacts/acceptance/conversation/374-{red,suite,static}.log。
- [ ] 无法唯一归属时可能暂时多显示未确认正文。未做真实断网复验。媒体常驻链接和下载入口的调整待确认。FC31 仍暂停，T08 未关闭。

## 375. 历史刷新失败时保留已确认的答案与操作目标

- [x] 复现已落库的最终答案在后续历史刷新失败后退回旧流式正文，复制内容随之退回且分叉所需 turnId 消失。见 artifacts/acceptance/conversation/375-red.log。
- [x] 使用前一次成功读取的确认状态直到新历史成功或实时流更新。保留旧请求不得覆盖新实时输出的检查。合成测试订阅每次发布，验证加载、失败、重试成功的行数、行键、复制文本、轮次归属及发送次数。
- [x] runtime、copyHistory、ConversationTimeline 共 17 文件 211 项通过。定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。见同目录 375-suite.log、375-static.log。
- [ ] 没有真实断网、系统剪贴板或真实后端分叉操作的端到端证据。FC31 暂停，媒体下载展示待确认，T08 仍在进行。

## 376. FC18 用户目录与历史跳转的身份一致性

- [x] 只读检查 transcript_schema.py，transcript_messages 的主键为 session_id 与 message_id，client_message_id 仅有普通索引。以合成数据复现目录覆盖、跨页提前命中、返回最新时定位错误，以及只加载部分目录时未落库消息覆盖历史行。失败证据见 artifacts/acceptance/conversation/376-red.log 和 376-partial-red.log。
- [x] 用户目录与两条定位路径在双方都有消息 ID 时按 ID 匹配。合并已知目录和当前记录核对提交凭据的归属，重复时保留独立的本地行。保留本地行键定位和分片起点检查。仅凭提交凭据无法唯一定位时不跳转。
- [x] 运行时、导航投影、目录组件和 ChatNext 18 个文件共 256 项通过，定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。见同目录 376-suite.log、376-static.log。
- [ ] 未在真实业务会话制造重复提交凭据。尚未读取的页中是否存在同一凭据无法由当前窗口确定。FC31 继续暂停，媒体下载展示待确认，T08 未关闭。

## 377. 新一轮执行与冲突回执核对

- [x] 合成请求复现三项失败。上一轮完成、第二轮发送断线、刷新读到 running 时错误继承 settled。两条消息共享凭据时，无论哪条排在前面，原逻辑都会将未知提交标记为已接收。见 artifacts/acceptance/conversation/377-red.log。
- [x] 新请求进入 submitting 时重置上一轮跟踪状态。历史确认仅接受当前读取范围内唯一匹配的用户消息或同一条消息的多个分片，多个分片均有明确终态时才据此确认结束。不同消息凭据冲突时保留待核对状态。
- [x] 扩展 ChatNext 与版本宿主联测，核对中收到冲突回执仍要求显式确认放弃跟踪和二次检查 idle，不重发、不停止、不恢复连接。运行时、版本宿主、ChatNext 共 20 文件 331 项通过。定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。见同目录 377-suite.log、377-static.log。
- [ ] 模拟网络和历史数据，未发真实请求或模拟真实设备断网。后端凭据缺少全局唯一保证，当前窗口外冲突无法完全排除。FC31 继续暂停，媒体下载展示未改，T08 未关闭。

## 378. 审批、后台任务及只读执行查看器多语言验收

- [x] 五套语言资源分别新增 113 个标签，覆盖授权范围、归属不明、插件不可用、执行及取消结果未确认、只读历史和轨迹快照的区别。扩展七语言回归检查，包含动态状态和插值。五种资源先失败，补齐后七种通过。
- [x] 语言与组件定向回归共 6 文件 128 项通过。定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。证据在 artifacts/acceptance/conversation/378-{red,green,suite,static}.log。
- [x] Chrome 本地 Vite，合成审批数据，320px 容器内审批区域宽 300px。逐一切换 pt-BR、ja、id、vi、ru，检查操作文字、区域名称和子元素宽度，未发现横向溢出。俄语截图中长提示换行，详情可纵向滚动。无审批提交，临时页面已移至同目录 378-sample.html.txt。
- [ ] 未进行母语审校、真实跨会话审批或后台任务操作。静态直调键剩余日、印尼、俄、巴葡各 65 项及越南语 70 项未直接匹配，含复数键等需另核实。FC31 暂停，T08 未关闭。

## 379. 主聊天目录、引用、追加指令与恢复提示本地化

- [x] 补齐日语、印尼语、俄语、巴西葡萄牙语各 78 项，越南语 92 项。包含模型设置作用范围、执行与创建结果不明、追加指令恢复、消息定位及插件提交错误等。复现并修复原版和新版共用的代码引用胶囊俄语和巴葡行数词形错误。
- [x] 新增语言检查先有 5 项缺失失败，词形检查先有 2 项失败。使用 i18next 关闭语言回退后，检查 conversation、conversation-host、ChatNext 中 270 个静态 t 调用键，七语言在 1、2、5、11、21 下均可解析。不同数量的代码引用行数样本见 artifacts/acceptance/conversation/379-audit.log。
- [x] 最终 12 文件 191 项通过，包括原版引用输入区、新版输入区、目录、追加指令和 ChatNext。定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。见同目录 379-red.log、379-plural-red.log、379-final.log 与 379-final-static.log。
- [ ] 不涵盖所有动态键、外部插件文案、服务端返回文本和母语审校。本轮未进行浏览器逐语言布局核验。首屏性能 FC31 继续暂停，媒体下载展示未修改，T08 未关闭。

## 380. 追加指令回执与恢复提示窄屏验收

- [x] Chrome 本地合成断线、待核对回执、长错误编号和文件引用草稿。使用实际 ConversationComposer、ConversationViewport、SteerReceipts 和 ChatNext 页面样式，模拟页头、恢复连接与核对成功。320×569 中文及俄语修复前历史区域宽 300px，scrollWidth 达 2238px。长错误无法展开用例先失败。
- [x] 复用 ConversationErrorNotice，折叠长错误并允许查看全文。回执与请求重复诊断只显示一次，独立刷新错误保留。核对操作使用已有按钮和图标。恢复提示允许长按钮换行。
- [x] 修复后七个语言在 320×569 下消息区域 clientWidth 和 scrollWidth 均为 300px。中文展开诊断仍无横向溢出，可内部纵向滚动。俄语模拟核对并恢复后，停止和发送按钮底部分别在 38px、547px，引用草稿保留。1280×800 恢复后消息区宽 952px，无横向溢出。临时页面移入 artifacts/acceptance/conversation/380-sample.html.txt。
- [x] 回执、追加运行时、投影及 ChatNext 共 4 文件 72 项通过。定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。证据见同目录 380-red.log、380-suite.log 和 380-static.log。
- [ ] 未操作真实执行或真实断网。FC31 保持暂停，媒体下载入口未改，T08 继续。

## 381. 跨模块联合回归与 OMP 插件目录隔离验证

- [x] 对当前工作区 console/src 下 310 个改动或新增文件及关联测试取哈希，共 332 个文件。联合回归覆盖 117 个目标文件，2124 项通过。逐文件比对实际运行与目标清单，未缺失、未多跑，结束后 332 个哈希一致。git diff --check 通过。证据见 artifacts/acceptance/conversation/381-{files.txt,hash.txt,suite.log}。本轮不代表全仓测试。
- [x] 只读复核 localhost:8004/api/loops，仍为 default、mission、goal 三个内置项。离线加载仓库 omp_workflows 插件的 register，使用内存适配器注册实际 CommandSpec 到 SlashCommandRegistry 并通过 build_loop_catalog 生成 5 项插件描述，读取随附技能 omp-roles 名称和默认启用状态。未启动工作流、调用命令处理器或更改业务配置。脚本和目录在 381-catalog.py.txt、381-catalog.json。
- [x] 本地 Vite 隔离页使用真实 useCommandTrigger、useConversationLoop、ConversationLoop 和 ConversationComposer，模拟两个智能体与网络响应。Chrome 390px 输入 / 后得到 4 个宿主命令、5 个插件命令和 1 个技能。中文 /au 唯一命中 Autopilot，摘要内联加粗，Tab 后追加 demo，本地准备结果为 /autopilot demo 和 plugin:autopilot。选择 Ralph 后普通文本 x 准备为 /ralph x 和 plugin:ralph。日语插件摘要按已有策略回退英文。切换至空目录时模式回到默认，/omp 只匹配 /compact 子串。切回后 /omp- 仅匹配 /omp-roles，补全保留尾空格且不激活模式。页面模拟本地拒绝，未向业务后端提交。已移走临时页面，见 381-sample.html.txt。
- [ ] FC02、03 仍缺实际启用插件的 HTTP 目录、执行回执及非空业务技能切换。受控适配器不验证安装、权限及后端实际筛选。未更改产品代码，FC31 继续暂停，T08 未关闭。

## 382. Advisor 目录读取失败恢复与窄屏双模型

- [x] 真实 useProviderCatalog 配合模拟 providerApi 复现目录失败显示空选项、两个字段仍可写的问题。复用现有目录请求与模型筛选，加载或失败时禁用双模型写入，保留当前值。配置和目录失败分开核对，目录失败只重读目录。补齐五种语言的目录失败提示。
- [x] Chrome 320×569 本地隔离页，俄语、两个长模型名和模拟接口。首次读取失败显示当前两个 ID，面板内外均可重试。重试后数据显示配置读取一次、目录读取两次、写入零次。两个字段宽度和内容宽度均为 247px，长名称换行。最终版本复验面板外重试后打开面板，原值和默认选项正确。临时页移至 artifacts/acceptance/conversation/382-sample.html.txt。
- [x] 定向新增回归先失败，最终输入区、模型、语言、ChatNext 8 文件 170 项通过，含保存失败重读、切换归属和隐藏替换。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见同目录 382-red.log、382-suite.log 与 382-static.log。
- [ ] 未写入业务配置或执行真实双模型请求，FC12 实际配置缺口保留。FC31 继续暂停，T08 未关闭。

## 383. 模型目录重试与关闭面板后的保存核对

- [x] 模拟授权返回后目录请求失败和模型消失，复现重试没有请求目录、返回上级仍提示错误。新版 ConversationModel 仅重读共享目录，返回或关闭清除本次选择错误，重试不重放选择或授权。
- [x] 模拟保存中 Escape 关闭后请求失败，面板外重读当前 chat 的设置，返回已生效的新模型时更新入口，保存仅一次。新增三条测试。输入区、模型选择、模型控制器、语言、ChatNext 共 16 文件 285 项通过。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/383-red.log、383-suite.log、383-static.log。
- [ ] 未执行真实 OAuth、模型写入或本轮浏览器视觉验收。FC12 真实配置缺口保留，FC31 暂停，媒体下载入口未改，T08 未关闭。

## 384. 分叉延迟响应与输入焦点

- [x] 三条回归先复现分叉权限检查完成、分叉失败和分叉完成时打断输入。新版 ConversationTimeline 仅在焦点仍在该条操作或确认区、或退回 body 时主动聚焦取消或恢复入口。错误提示和正常取消保留。
- [x] Chrome 本地隔离样例使用实际 ConversationTimeline、合成消息、普通文本框和 1.2 秒延迟回调。桌面宽 2133px，输入框与 Shift+Tab 分叉间切换，时间与操作组透明度从 0 变为 1。检查和提交期间回到输入框，返回后仍为 TEXTAREA。320px 窄屏正常打开聚焦取消，Escape 返回分叉，延迟检查期间继续输入保留光标，页面宽与 scrollWidth 均 320px。
- [x] 定向回归 3 文件 92 项通过。ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。证据见 artifacts/acceptance/conversation/384-red.log、384-suite.log、384-static.log、384-sample.html.txt。
- [ ] 未创建真实分叉，未验证真机触屏或原生输入法。媒体下载入口未改，FC31 暂停，T08 继续。

## 385. 消息操作撤销与异步反馈归属

- [x] 插件替换复制入口时，中止该次完整历史补读，清理复制反馈。新入口恢复后可立即复制，旧读取成功或失败都不能覆盖新结果。通过 activation 转发取消信号到历史请求，保留会话卸载取消。
- [x] 分叉入口撤销时释放检查占用并忽略迟到结果，清除检查失败提示。确认提交的分叉独立保留结果跟踪，隐藏按钮后仍显示未确认风险。未改变 API 或请求重发规则。
- [x] 两次定向回归分别复现 4 项、2 项失败。最终消息流、插件、历史补读、创建与新版主页面 6 文件 132 项通过。ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。证据见 artifacts/acceptance/conversation/385-red.log、385-fork-red.log、385-suite.log、385-static.log。
- [ ] 使用真实前端注册表、模拟插件与接口。已交给系统的剪贴板写入不能撤回，分叉预检只丢弃结果，不中止底层 HTTP。未执行真实分叉、系统剪贴板或本轮视觉验收。FC31 暂停，媒体下载展示未改，T08 继续。

## 386. 版本切换期间的路由归属核对

- [x] 宿主三条回归先复现两个方向未解析空 chatId 被当作新草稿、归属失效但同一键仍冻结。统一检查 scopeResolved，未解析时保留页面并显示会话未就绪，不发起丢弃确认。归属失效时取消检查、释放冻结、撤销待保存偏好，恢复后需重新发起。已确认新草稿仍可正常切换。
- [x] 补测目标页就绪前归属丢失不写偏好。挂载实际 ConversationRoute，使用 MemoryRouter、模拟旧页面上报空闲和延迟 resolveChat，验证历史深链未解析时尝试切换，响应到达后保持原版，不挂载新版。宿主、路由、主页面共 6 文件 163 项通过。首次 ESLint 测试替身未使用参数已修复，最终 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/386-red.log、386-suite.log 与 386-static.log。
- [ ] 未进行真实 SDK 与浏览器网络延迟复验。未更改原版业务页面、默认版本或后端。FC31 暂停，媒体下载入口待确认，T08 继续。

## 387. 原版已就绪但版本宿主解析失败后的恢复

- [x] Chrome 本地隔离挂载实际 ConversationRoute、ChatRouteGate 与原版 SDK，内存偏好 legacy、模拟 HTTP 与合成历史。延迟宿主解析，原版独立成功后可显示历史并输入。模拟宿主 503 后反复点击切换仍停在 2 次解析。新增路由回归先复现缺少重试按钮。
- [x] 宿主仅在原版尝试切换且归属解析失败时提供重试，复用 route.retry，成功不自动切换。验证连续失败后恢复。Chrome 复验解析次数从 2 到 3，保留草稿、原版和偏好，焦点回到使用新版。再次主动切换才确认丢弃。
- [x] 隔离暗色 320px 下工具栏标签继承黑色，补用 --app-text 后为白色 0.85，提示及重试完整，scrollWidth 320。丢弃或放弃跟踪对话框默认聚焦取消，实测草稿弹窗回车取消后原文与焦点保留。恢复视口并清理临时页面。6 文件 164 项通过，ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/387-red.log、387-suite.log、387-static.log、387-sample.html.txt。
- [ ] 请求延迟及失败由样例注入，未验证真实网络故障或物理设备。未操作实际业务偏好或发送消息。FC31 暂停，媒体下载展示未改，T08 继续。

## 388. 完整主聊天中的用户普通文件与整轮折叠

- [x] 本地挂载实际 ConversationRoute 与新版聊天，模拟历史、配置和附件。初始样例误用了收件箱原始事件块，按主聊天 reasoning、function_call、function_call_output 协议修正后，单个执行入口折叠中间文字和两项过程，展开保留二级折叠，最终表格常驻。无可靠用时的合成记录未虚构耗时。
- [x] 原先 320px 下文件名尾部单独换行，大小与下载挤在同一行。用户普通文件改用独立图标、主色文件名、次级大小与下载操作。Chrome 1033px 和 320px 明暗主题对照，文件宽度与 scrollWidth 分别为 289、248。俄语长名窄屏复验按钮透明、Tab 轮廓可见、未横向溢出。保留音视频及图片原有下载展示。临时页面移至 artifacts/acceptance/conversation/388-sample.html.txt。
- [x] 新增文件预览和下载失败重试互不干扰回归。消息渲染、预览、插件、时间线和主页面 6 文件 211 项通过，ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过，见 388-suite.log、388-static.log。最后暗色 CSS 调整后单独复验格式、diff 和浏览器。
- [ ] 未实际下载文件、未验证原生触屏或全应用侧栏布局。FC31 仍暂停，T08 未关闭。

## 389. FC23 后台任务归属冲突撤回

- [x] 源码核对 tool_calls/\_coordinator.py 使用 tool_call.name，app/routers/tool_calls.py 返回 ctx.tool_name，无 canonical chat_id。前端在已归属 ID 的基础上保留工具名与明确轮次。历史工具名或轮次冲突、接口与已知工具名冲突、开始时间变化均在本次访问内撤回该 ID 的控制权。旧列表不能恢复任务，保留其他有效任务。已在途的后端命令不会重发或撤销。
- [x] 首轮 4 项反例与第二轮 3 项输出及状态撤回反例先失败。模拟冲突时终止关联输出读取，已知未完成任务降为待核对而非完成。运行时、传输、后台面板和主聊天 25 文件 314 项通过。ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/389-red.log、389-withdraw-red.log、389-suite.log 与 389-static.log。
- [x] Chrome 实际新版路由与模拟 HTTP/SSE。第一轮验证同 ID 异名后恢复原名仍拒绝操作。第二轮正确 chunk 包络显示 sample-output-389，保持面板打开，轮询发现异名后输出自动移除，状态待核对，单项与全部取消均禁用。拦截写入数 0。样例移至 389-sample.html.txt。
- [ ] B09 仍存在。首次观测前若另一个 chat 使用同 session、同调用 ID 和同工具名且无可见矛盾，前端无法证明真实归属，也无法保证预检与实际操作之间的原子性。未实际操作后台任务或修改后端。FC31 暂停，T08 未关闭。

## 390. 审批决定的有效期

- [x] 新版内置和插件审批共用控制器，提交前读取最新截止时间，过期或时间无效时不发请求、不占用切换锁，仍可只读核对。
- [x] 模拟到期边界、异常时间和轮询缩短超时后的插件延迟请求，修复前 5 项失败，修复后 5 文件 97 项通过，ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。见 artifacts/acceptance/conversation/390-{red,suite,static}.log。
- [ ] 未操作真实审批，B08 同一 session 下无法凭审批接口确认 chatId 的限制仍在。媒体下载入口未改，FC31 暂停，T08 未关闭。

## 391. 审批请求归属冲突与只读核对

- [x] 对照 console.py 和 approval 路由，按请求 ID、所属及执行智能体、根和子会话、工具名、创建时间核对。首次重复记录不创建可操作卡片，已有卡片遇到冲突保留在途状态并禁止新决定。普通轮询恢复与旧核对结果不能解锁，须重新核对成功。提示覆盖七种语言。
- [x] 8 项失败反例修复后，审批、插件、主聊天及语言包 6 文件 114 项通过，ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/391-red.log、391-suite.log、391-static.log。
- [x] Chrome 新版路由与合成数据，390 CSS 像素宽，冲突提示和禁用按钮可见，核对仍冲突保持禁用，恢复来源后手动核对解锁，页面滚动宽度 390，拦截写入计数 0。样例见 391-sample.html.txt。
- [ ] B08 仍缺少唯一 chatId，字段完全相同时无法识别不同 chat，检查与提交之间也无后端原子保证。未操作真实审批。FC31 继续暂停，T08 未关闭。

## 392. FC19 内嵌媒体下载与键盘重试

- [x] 已有内嵌音频、视频和图片下载按钮原先进入只接收 HTTP(S) 的公共下载函数。改为同步触发已通过媒体类型校验的本地 download 链接。普通文件与远程媒体沿用原下载函数，等待时以 aria-disabled 和请求锁阻止重复请求，保留焦点。未调整媒体文件名与下载入口的显示时机。
- [x] 三个内嵌附件反例先失败，修复后 4 文件 220 项通过。静态检查 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。证据见 artifacts/acceptance/conversation/392-red.log、392-suite.log 和 392-static.log。
- [x] Chrome 隔离样例 392-sample.html.txt。修复前坏音频点击下载报错，普通文件模拟 503 后焦点为 BODY。修复后 390 CSS px 窄屏音频点击触发一次下载链接、0 次 fetch，普通文件失败后焦点保留在按钮，直接 Enter 重试后请求从 1 到 2，焦点仍在原按钮。已还原视口并移出临时入口。
- [ ] 模拟数据拦截了实际下载，未验证文件落盘、Safari 或原生桌面壳。FC31 暂停，T08 尚未关闭。

## 393. T20 混合执行状态及折叠外提示

- [x] 主聊天和只读查看器在同一折叠入口按状态去重，运行中仍可见之前的异常，失败与执行中并存时显示“执行中 · 有步骤失败”。过程记录的错误、模型回退和媒体遗漏提示在折叠外显示，展开不重复渲染同一记录的提示。保留最终回答、原有计时来源和展开状态。
- [x] 主聊天和只读查看器 2 个混合状态反例先失败，补充展开后更新状态、单个错误提示及 7 种语言文案验证。最终 6 文件 201 项通过，ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。证据见 artifacts/acceptance/conversation/393-red.log、393-final.log 和 393-final-static.log。
- [x] Chrome 390 CSS px 新版路由合成数据，修复前摘要仅显示执行中，失败提示随中间文本隐藏。修复后确认折叠时摘要、错误和最终表格可见，展开仅一份错误，中文亮色及俄语暗色页面宽度与 scrollWidth 均为 390，俄语混合状态换行。临时入口已移至 393-sample.html.txt。
- [ ] 未验证真实后端并行工具故障和重试流。本轮未改后端、未调整媒体下载入口，FC31 仍暂停，T08 未关闭。

## 394. T08 关联模块联合回归、FC11 快捷键和 FC15 保存归属

- [x] 主回归 119 文件 2210 项通过。额外覆盖原版 Chat、插件、工具卡片、布局、文件工作区和相关 API，另 174 文件 2352 项中 2350 通过。2 处失败来自 FilesWorkspace.pending-diff.test.tsx 的旧参数断言。保留路径、内容与 etag 断言并明确核对第七个参数 agent-a。未改变保存行为。
- [x] Chrome 隔离模拟语音接口。修复前，插件已消费的快捷键启动录音，输入法 229 结束录音，对话框内再次启动。新版语音快捷键跳过已消费、组合输入及弹窗内按键。空闲和录音中分别复验，三类按键均未触发启停，常规 Ctrl+Shift+M 启停各一次。未请求设备权限。样例已移出应用目录。
- [x] 语音反例先失败。更新后复验 ConversationComposer、speech、FilesWorkspace.pending-diff 和 ChatNext 共 4 文件 127 项全过，包含两条保存失败用例。定向 ESLint、Prettier、应用 tsc --noEmit、插件 SDK 独立消费与 README 样例类型检查、git diff --check 通过。
- [x] 核对 artifacts/acceptance/conversation 下 394-suite.log、394-extra-suite.log 与两份文件清单，共 293 个不同文件，无遗漏。运行中相对初始摘要变化的 3 个文件为上述输入区组件和两份测试，已定向复验。详见 394-validated.json、394-speech-red.log、394-recheck.log、394-static.log 和 394-sample.html.txt。
- [ ] 未在最后一次修改后从头重跑全部 293 个文件。日志存在 jsdom 和 React act 等警告。原生 IME、实际权限与真实外部插件组合仍待验证。FC31 继续暂停，T08 未关闭。

## 395. FC08、FC10、FC22 长文本粘贴和附件能力变化

- [x] 新版选择粘贴方式时，如果只有附件能力消失，保留已捕获文本和选择范围，禁用文件选项并提示原因，仍可取消或插入文本。输入区整体禁用时沿用原有取消规则。弹窗期间拦截输入区和弹窗冒泡的文件拖入、重复粘贴、编辑器提交与插件提交，停止操作仍可用。
- [x] 修复前两个输入区反例失败。第一次修复后主页面用例等待 Ant Design 的 ant-zoom-leave 退出动画超时，仅该用例按已有测试模式关闭动画。最终输入区、新版页面、附件、语音及原版长粘贴 5 文件 143 项通过。ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。见 artifacts/acceptance/conversation/395-red.log、395-suite.log、395-final.log、395-final-static.log。
- [x] Chrome 390 CSS px 隔离组件，使用合成 ClipboardEvent、DragEvent 和能力开关。弹窗中模拟拖入文件，关闭附件能力后文件操作禁用，保留文字操作。Enter 插入 10001 个字符与原草稿共 10005 个字符，焦点回编辑器，Cmd+Z 后恢复原 4 字草稿，页面无横向溢出，上传与发送各 0 次。样例移至 395-sample.html.txt。
- [ ] 未覆盖原生系统拖放、真实上传和输入法组合，FC10 仍待验。FC31 暂停，T08 未关闭。

## 396. FC10、FC24 附件键盘焦点与临界大小提示

- [x] 仅在当前操作按钮持有焦点时处理。重试聚焦同一附件行，移除优先选择下一行、其次上一行，最后一项移除后返回编辑器。附件行可编程聚焦，不新增 Tab 停靠点。大小超过上限但按两位小数显示会误认为未超限时，七种语言显示超出字节数。
- [x] 修复前 3 项反例失败。修复后主聊天、输入区、附件运行时及语言包等 5 文件 137 项通过，覆盖重试时重新校验限制、删除后迟到结果、跨会话重试限制。定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。见 artifacts/acceptance/conversation/396-red.log、396-suite.log 和 396-static.log。
- [x] Chrome 390 CSS px 合成上传状态。修复前重试与移除后焦点均为 BODY，1048577 字节显示 1.00 MB。修复后显示超出 1 字节，键盘重试时焦点框停留在报告.csv，依次移除后聚焦备份.txt、报告.csv 和原草稿，发送 0 次。已恢复视口并移出入口到 396-sample.html.txt。
- [ ] 未进行真实上传、原生拖放及跨设备验证。FC31 暂停，T08 未关闭。

## 397. 模型入口替换与键盘焦点

- [x] 弹窗打开期间插件替换或卸载入口，关闭后原焦点丢失。内置和扩展入口共用回退逻辑，只在焦点回到 body 且当前入口仍挂载时恢复。用户主动转移焦点的场景已加入回归。
- [x] Chrome 隔离样例使用模拟配置与临时插件，Advisor 两个替换方向关闭后均聚焦现有按钮。5 个文件 152 项测试通过，ESLint、Prettier、应用类型检查与 git diff --check 通过。证据见 artifacts/acceptance/conversation/397-final\*.log 和 397-sample.html.txt。
- [ ] 未验证真实外部插件组合或写入真实模型配置。媒体下方常驻文件名及下载入口仍待确认，FC31 暂停，T08 未关闭。

## 398. FC24 消息操作的键盘重试

- [x] Chrome 桌面隔离样例复现分叉预检等待及失败后焦点落入 BODY。复制和分叉入口等待期间使用 aria-disabled 保留焦点，状态与同步锁共同拦截重复触发。时间与操作仍共用显隐规则。
- [x] 使用合成回复与 1.2 秒延迟失败检查复验，分叉键盘激活后等待及失败均聚焦原按钮，回车可重试，Tab 移至输入框后异步失败未抢焦点。未创建分叉或写真实剪贴板。
- [x] 隔离前一个用例的模拟剪贴板记录后，消息与主页面 91 项通过，应用类型检查、ESLint、Prettier 和 git diff --check 通过。证据见 artifacts/acceptance/conversation/398-final\*.log 和 398-sample.html.txt。
- [ ] 复制等待与重复点击由组件回归覆盖，真实设备和 Safari 未复验。媒体入口待确认，FC31 继续暂停，T08 未关闭。

## 399. FC03 技能目录刷新与迟到的快捷指令

- [x] 对照 main 技能列表、技能管理页硬刷新及后端 SkillSpec，复现普通读取和强制刷新共用缓存时，旧结果覆盖新结果、清理后旧请求回填及异常刷新数据污染。两个入口统一检查名称、启用标志和渠道列表。每个目录只有最新请求可写入缓存，定向清理保留其他智能体的在途写入。
- [x] 模拟 HTTP，真实 skillApi 和 useCommandTrigger 联测。先完成刷新再返回旧列表，修复前菜单仍显示 /retired，修复后只保留新技能和内置指令。该场景按同一智能体有效缓存处理，未新增已打开菜单的后台推送或跨窗口同步。
- [x] 新版页面、输入区、技能目录和管理页 231 项，原版对话、loop 建议和快捷键 170 项通过。应用 tsc --noEmit、定向 ESLint、Prettier、git diff --check 通过。证据见 artifacts/acceptance/conversation/399-{red,menu-red,final,legacy,final-static}.log。
- [ ] 未修改真实技能配置，FC03 非空业务技能跨智能体验证仍需可用样本。FC31 暂停，媒体下载入口未变，T08 继续。

## 400. FC10、FC24 模型媒体能力查询恢复

- [x] A → B → A 快速切换期间，原 A 的不支持提示会在最新查询返回前重新出现。现按模型、提供方与附件可用状态隔离查询。请求失败显示重试，单纯缺少能力信息时仍提示未知，不循环请求。重试不重传文件、不发送消息、不改变后端禁用附件时的阻断规则。
- [x] Chrome 本地独立样例，实际输入组件和合成音频条目，首次模拟断网、重试 1.5 秒后返回支持。桌面和 320 CSS 像素查看提示与操作，窄屏 innerWidth 和 scrollWidth 均为 320，键盘重试后提示消失、草稿和附件仍在、焦点返回编辑器。组件测试另验移开焦点不抢回及重复点击只发一次。
- [x] 400-red.log 三项失败复现。400-final-suite.log 四文件 135 项通过，400-final-static.log 定向 ESLint、Prettier、应用类型检查及 git diff --check 通过。样例存放在 artifacts/acceptance/conversation/400-sample.html.txt。
- [ ] 未进行真实上传、模型切换或移动设备验收，消息下方的媒体下载入口保持原状。FC31 暂停，T08 继续。

## 401. T08 联合验收与当前环境核对

- [x] 重新全跑 §394 的 293 个不同文件，4580 项通过，含修正后的工作区文件保存归属用例。追加 67 个不同文件核对审批、模型、终端、技能、路由依赖与状态管理，888 项通过，另 2 项为 main 已标注 it.fails 的技能导入用例。两组均正常退出，未出现意外失败。日志中仍有 jsdom 和 React act 警告。
- [x] 核对 360 个文件的实际结果和选择清单，包含 console 下已修改或新建的所有 .test. 文件。三次 console/src 共 2070 个文件内容摘要一致。git diff --check 通过。证据见 artifacts/acceptance/conversation/401-verified.json、401-{suite,related}.log、401-{before,after,end}.txt，功能对照附表补齐 FC01–30 入口与测试索引。仅覆盖列出的套件。
- [x] 只读请求本地 8004，3 个启用智能体共 34 个普通会话，无归档、子智能体或收件箱样本。两个原生智能体技能均为空，各有 3 个内置模式。当前加载插件的前端入口为 challenge-arena 与 qwenpaw-harness-codex。Computer Use 与 OpenUI 未处于真实加载组合，工作区 OpenUI 仍缺 manifest 声明的 dist/index.js。仅留汇总 401-local.json。
- [ ] 评审仍未完成。上述证据不覆盖全部真实副作用、设备、恢复与插件场景。继续保留首次默认原版及手动切换。FC31 暂停，不更改媒体下载展示。

## 402. FC16、FC24 双向切换核对与键盘重试

- [x] Chrome 实际版本宿主配合合成页面及模拟状态请求，复现无草稿核对和确认丢弃后核对失败时焦点落到 BODY。等待期间通过 aria-disabled 和 aria-busy 表达状态，沿用同步锁拦截重复检查。弹窗关闭后仅在同一页面、无后续检查且焦点丢失时回到入口。放弃跟踪的辅助入口消失时先将已有键盘焦点移至主入口。
- [x] 窄屏实测初版加载图标导致按钮从 71px 加宽至 91px，改为原位等待样式，复测前、中、后均为 71×24px，视口与页面宽度均为 320 CSS px。取消不发起核对。双向依次模拟查询失败、执行中和空闲，第三次才切换。核对期间移入文本框后保持在文本框。样例页的输入初值由参数提供，不作为跨版本数据交接证据。
- [x] 修复前 3 项反例失败。调整后宿主、路由及主页面 6 文件 168 项通过，定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。证据见 artifacts/acceptance/conversation/402-{red,final,final-static}.log 和 402-sample.html.txt。
- [ ] 未对真实运行任务操作，未改变版本偏好或默认版策略。本轮为定向回归，§401 全量关联结果早于本次修改。FC31 暂停，T08 仍待完成。

## 403. T07、T08 收件箱详情和只读轨迹的请求归属

- [x] 旧详情加载中切到无运行编号的通知，原请求的 finally 因取消而跳过，新详情未清加载状态。无轨迹时现在直接结束等待并显示正文，事件容器异常也回退正文。社区通知即便附带 run_id 也不显示新版轨迹入口。展开状态沿用原有重置逻辑，详情关闭时一并卸载新版入口。
- [x] 详情、定时任务跳转和新版只读查看器复用 getInboxTrace，传入所属智能体和对应访问的 AbortSignal，禁用轨迹缓存。跳转前的列表查询支持相同取消信号，保留过期回包检查及共享 sessionId 的歧义保护。旧的单参数接口不变。
- [x] Chrome 隔离样例使用实际详情 hook 和只读抽屉，模拟已读通知和 HTTP。等待中切普通消息，原请求取消、正文可读。社区通知无新增读取。成功轨迹两处均携带 sample 归属。抽屉和详情各自关闭时取消未决读取，共 5 次读取、3 次取消、0 次写入。未进行实际已读标记。样例见 artifacts/acceptance/conversation/403-sample.html.txt。
- [x] 403-red.log 中 9 项反例失败，修复后 403-suite.log 中收件箱、聊天和控制台 API、执行查看器共 17 文件 430 项通过。403-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 当前 console.py 的 get_inbox_trace 仅按 run_id 读取，携带智能体请求头不能证明服务端按归属过滤。前端核对返回的 run_id 和存在的 meta.agent_id，缺少所有者的定时任务轨迹仍有 B10 证据限制。未修改后端，未新增真实收件箱或子智能体数据。FC31 暂停，T08 未关闭。

## 404. T05、T08 侧栏子智能体预览的访问范围

- [x] 侧栏可以在切换智能体时保持挂载，原先只记录预览 chatId，切换后仍展示旧抽屉。预览现在记录打开它的侧栏智能体，切换时卸载并取消读取，切回不自动恢复。侧栏上下文只控制预览生命周期，读取仍使用 resolveChat 返回的明确所有者，不用当前智能体或 sessionId 猜测。
- [x] 列表来源为 subagent、解析结果明确是 chat 或 cron 时拒绝读取，允许重试。可选来源缺失时沿用既有持久化 chatId 和所属智能体检查。未推断具体子执行。
- [x] Chrome 实际 SidebarSessionList 和只读抽屉，合成列表与模拟 API。首次来源冲突，历史读取为 0。重试显示 owner / child 的历史。刷新未完成时切 A → B → A，取消 1 次，两个切换点的抽屉数均为 0，主聊天导航次数为 0。样例中的 F6 仅用于替换模拟选中智能体。
- [x] 404-red.log 复现 3 项失败。404-suite.log 5 文件 268 项通过，404-static.log 应用类型检查、Prettier 与 git diff --check 通过。ESLint 无错误，保留此前 §70 已核实的 toggleDateGroup 依赖警告。样例见 artifacts/acceptance/conversation/404-sample.html.txt。
- [ ] 真实子智能体执行样本仍缺，FC31 暂停，T08 未关闭。

## 405. 新版输入提示和附件操作核对

- [x] 新版提示使用次级文字色，消除相对输入起点的 8px 偏移。默认展示 @ 文件和 / 快捷指令，已有会话增加上下键历史提示。保留插件覆盖和追加指令。核对七种语言的提示键。
- [x] Chrome 合成数据沿用 388-sample.html.txt。320、768、1440 浅色和 390 暗色提示与正文起点一致，输入区高度 48px，无页面横向溢出。320 中文单行，俄语两行。@ 触发建议失败提示，Esc 清除后 / 列出指令，清空恢复提示。此样例未验证真实文件检索成功。
- [x] 405-final-suite.log 3 文件 138 项通过。405-final-static.log 类型、ESLint、Prettier 和 git diff --check 通过。
- [ ] 媒体文件名链接和下载按钮存在重复入口。待确认正常预览时仅按需提供下载，失败与普通文件保留操作。本轮未改媒体行为。T08 未关闭，FC31 暂停。

## 406. T04、T08 文件引用的编辑和删除

- [x] 补齐 §405 合成目录返回的 project_dir 与 entries。Chrome 320×640 实际新版页面用 @ 打开目录，进入含空格的 Weekly Data，回车选中中英文长文件名。胶囊省略显示，详情保留完整路径，非法输入保存时保留原引用并提示，改为 report.csv 后焦点回到编辑区。
- [x] 修复删除唯一文件胶囊后仍残留一个尾随空格、导致输入提示消失的问题。仅处理全文为文件引用加一个空格的情况。编辑器不区分手打与自动补齐的同形空格。存在其他正文时保留空格。Chrome 复验删除后恢复提示，禁用发送，Cmd+Z 恢复原始引用，重做回到空输入。
- [x] artifacts/acceptance/conversation/406-sample.html.txt 保留合成样例，406-red.log 复现失败，406-suite.log 4 文件 145 项通过，406-static.log ESLint、Prettier、git diff --check 和应用类型检查通过。
- [ ] 此样例不证明真实文件读取与原生设备兼容性。未改媒体下载行为。T08 仍待验收，FC31 暂停。

## 407. T04、T08 文件建议的临时目录边界

- [x] 新会话临时主目录在 Headers 构造时抛错或变值则不发文件请求。按 B13 提供本地化提示，保留输入，可用 Esc 关闭。已有会话使用 chatId 查询，忽略残留的临时目录值。
- [x] 只读核对 localhost:8004 默认智能体项目目录、一个已有会话的 project-dir 和工作区树。目录存在，根页 20 条相对路径均与条目名相符。不记录实际目录及文件名。
- [x] 320×640 Chrome 实际新版页面配合模拟目录。中文临时路径显示完整提示，Esc 保留 @，普通临时目录有 2 个候选。已有会话暗色模式可选择并插入 @ /demo/项目/report.csv。样例见 artifacts/acceptance/conversation/407-sample.html.txt。
- [x] 407-red.log 复现 3 项失败，407-suite.log 4 文件 149 项通过，407-static.log 类型、ESLint、Prettier 与 git diff --check 通过。
- [ ] B13 完整支持需更新接口。未修改后端及其他工作区调用方。真实样本只验证只读接口，未新建业务会话。FC31 暂停，T08 未关闭。

## 408. T04、T05、T08 折叠、复制和时间校验

- [x] 完整加载但只有思考或工具内容的回复不提供内置空复制。普通正文到达后可复制。分叉与插件槽独立。部分历史保留补读入口，补读为空和只读快照空白均提示，不写剪贴板、不报告成功。
- [x] 整轮服务端时间通过 messageTimestamp 检查日历日期及时间范围，保留显式时区要求。拒绝被 Date 自动进位的 2 月 30 日和 24:00，未推算缺失的历史耗时。
- [x] Chrome 合成样例 artifacts/acceptance/conversation/408-sample.html.txt。?only 保留分叉，不提供助手空复制。普通样例浅色宽 780，键盘聚焦与离开时时间和复制、分叉共用容器 opacity 0 → 1 → 0。?twotools&dark 宽 390，两次读取、两段思考与中间进展收为一个入口，答案和表格始终可见。无可靠耗时仅显示步骤数。
- [x] 408-red.log 修改前 5 项失败。初次回归只读环境缺省翻译显示键名，补齐中文回退。408-final-suite.log 5 文件 253 项通过，408-final-static.log ESLint、Prettier、git diff --check、应用类型通过。
- [ ] 首次深色截图片段展开后未显示摘要，后续测量未稳定复现上滚。稳定后反复开合入口 y=220.92，scrollTop=0。刷新立即展开时 y 从 217.31 到 220.92，scrollTop 仍为 0。保留初始布局波动观察项，未修改滚动逻辑。未覆盖真实触屏设备。B06、FC31 暂停项和整体 T08 仍待验收。

## 409. T04、T08 长对话中的执行摘要定位

- [x] 新版阅读位置控制器在展开控件时忽略与已记录位置相差至多 1 CSS px 的迟到滚动事件。明显滚动、跳转及回到最新仍可接管。视口因回到最新按钮等缩小时，尽量把摘要保留在原位，底部保留 4px 焦点空间。
- [x] Chrome 合成十轮对话、60 条记录，样例 artifacts/acceptance/conversation/409-sample.html.txt。?process 移除最后答案。390 宽下原先末轮入口底边 674.0 超过视口底边 671.4，另一次观察到展开后延迟跟随 111px。修改后入口底边 667.4，视口底边 671.4，复测稳定。?short&dark 的短答案入口 y=609.9 未变。第 1、5 轮按下至展开后坐标分别稳定在 197.1、352.2。自动化定位器可能在按下前居中目标，故不将定位前后差直接判定为展开位移。
- [x] 1440 桌面下内层长思考摘要按键到展开后坐标保持 379.6。六行输入增高时消息区 scrollTop 保持 3998.33，消息区 scrollWidth/clientWidth 均为 952。主动回到最新后距底部不足 1px。以上不等同于真实硬件触控验收。
- [x] 409-red.log 两项回归修改前失败，409-suite.log 4 文件 202 项通过，409-static.log 类型检查、ESLint、Prettier 与 git diff --check 通过。
- [ ] 未将合成结果外推为所有历史和流式场景均已通过。§408 载入时约 3.6px 的微小布局波动未处理。FC31 暂停，T08 未关闭。

## 410. T05、T08 只读工具栏与收件箱抽屉焦点

- [x] Chrome 320×640 用模拟数据复现刷新轨迹、历史分页和关闭预览后焦点落在 BODY。只读刷新、分页、复制等待期间保留焦点并阻止重复触发。分页入口消失后焦点回到刷新，用户已移到别处则不接管。空快照仍禁用复制。
- [x] 410-sample.html.txt 模拟读取。?last 请求结束焦点在刷新历史，?away 已切到其他操作时保留焦点，?inbox&error 首次刷新失败后仍显示原快照，重试成功，刷新按钮始终保留焦点。按钮重复触发由定向回归验证。
- [x] ?drawer 实际 InboxExecutionPreview 抽屉与合成错误轨迹。执行失败、服务端 1 分 7 秒和可展开的错误详情均可见。展开工具输出后容器宽 320，scrollWidth 320，End 可抵达最终答案。Escape 和关闭按钮退出均回到原入口，渲染失败关闭另有回归。未新增执行命令。
- [x] 410-red.log 和 410-close-red.log 分别记录修改前 3、2 项失败。410-final-suite.log 4 文件 162 项通过，410-final-static.log ESLint、Prettier、类型检查与 git diff --check 通过。文件均在 artifacts/acceptance/conversation。
- [ ] 实际业务轨迹数据、系统设备与整体 T08 验收仍未齐备。未验证该样例读取中关闭的焦点，关闭按钮实测时读取已结束。FC31 暂停。

## 411. T05、T08 子智能体只读抽屉的键盘入口与返回

- [x] 复现菜单退场时焦点被拉回侧栏、重试完成及手动关闭后焦点丢失。仅预览动作交由抽屉管理焦点，保留其他菜单动作逻辑。重试时定位稳定的标题，失败提示与重试沿用只读样式。手动关闭后仅在没有其他焦点且原按钮仍连接时返回。会话行更换时更换按钮节点，智能体切换不主动将焦点带回旧行。
- [x] Chrome 沿用 404-sample.html.txt，真实侧栏、菜单与抽屉组件配合模拟 API。1100×800 菜单动画后焦点仍在抽屉。来源冲突时历史读取为 0。重试后显示 owner/child，焦点框只围住标题。刷新中 Escape 返回原更多操作，取消 1 个请求，主聊天导航 0 次。
- [x] 390 宽底部菜单打开预览后焦点在抽屉，重试后标题和工具栏可见。刷新中 F6 模拟切换智能体取消 1 次，抽屉卸载，未回焦旧行，导航 0 次。F6 是测试页开关，切换后焦点落在 BODY，未模拟实际智能体选择器。
- [x] artifacts/acceptance/conversation/411-red.log 七项修改前失败，411-final-suite.log 三文件 153 项通过，411-final-static.log 应用类型、Prettier、git diff --check 通过，ESLint 0 错误，保留 §70 已核实的 toggleDateGroup 依赖警告。
- [ ] 缺真实子执行与物理触控样本。首屏性能 FC31 暂停，T08 未关闭。

## 412. T08 消息插件操作本地评审与联合回归

- [x] Codex 2026-12-15，HEAD 与 main 同为 3585145b0d。console/src 有 112 个已跟踪修改、203 个未跟踪文件。本轮按 §401 后变化筛选 69 个测试文件，重点检查消息操作，非逐文件完整评审。
- [x] 点击过程中撤销、替换注册仍能触发旧回调。宿主按钮调用前核对当前注册和覆盖项，保留渲染失败回退。异步等待使用 aria-disabled 和重复触发保护，保留焦点。插件自绘内容内部事件由插件负责。
- [x] artifacts/acceptance/conversation 下 412-red.log 记录修复前 5 项失败。412-final-suite.log 联合回归 1416 项通过、1 项旧原生 disabled 断言失败。仅更新该测试的状态与焦点检查，412-recheck.log 两文件 62 项通过，未重跑全部 69 文件。412-final-static.log 三文件 ESLint、Prettier、应用类型、git diff --check 通过。
- [x] Chrome 合成样例 412-sample.html.txt，2133 宽等待与失败后焦点仍在原按钮，390 宽 Enter 重试完成，提示消失，无页面横向溢出。
- [ ] 音视频文件名与下载入口重复，建议正常时收进操作菜单，预览失败时直接提供下载，尚未调整。真实插件、设备及业务轨迹仍待验收，FC31 暂停，T08 未关闭。

## 413. T04、T08 分叉结果不明时的确认与插件操作边界

- [x] FC20、FC22、FC27 联合回归。点击捕获阶段若插件撤销内置复制或分叉入口，旧操作在读取、预检、确认提交前校验当前覆盖项，保留渲染失败时的宿主回退。已开始的分叉写入仍由原控制器跟踪。
- [x] 确认等待期间保留焦点，重复触发由在途状态拦截。分叉结果不明时收起确认，保留本地化提示。同一控制器再次检查该轮直接报告原不确定结果，不影响其他轮次。此保护不跨刷新，后端没有幂等键。
- [x] Chrome 合成数据与模拟 API，413-sample.html.txt。2133 宽确认等待时焦点仍在确认，模拟延迟后返回 503，焦点返回分叉按钮，提示核对会话列表。390 宽再次 Enter 未重开确认，写入仍为 1，提示两行完整，页面宽度无溢出。无真实写入。
- [x] artifacts/acceptance/conversation/413-red.log 修改前五项失败，413-check.log 两文件 42 项通过。抽离公用判断后 413-final-static.log 六文件 ESLint、Prettier、应用类型、git diff --check 通过。413-results.json 与 413-files.txt 文件集合一致，69 文件 1420 项通过，含 §412 更新后的断言。
- [ ] 未模拟跨刷新重复创建，未用真实网络中断创建业务分支。附件展示建议仍待确定。真实插件、设备和业务轨迹等总门槛维持开放，FC31 继续暂停。

## 414. FC23、FC24 后台任务断流与重连阅读

- [x] 只读核对 src/qwenpaw/tool_calls/\_stream.py 的 subscribe 和 routers/tool_calls.py 的输出接口。重新订阅仅接收未来片段，不提供断点回放。此前重连立即丢失旧文本，重试失败时已读内容也会消失。
- [x] 同一任务、同一展开期间保留最多 80000 个 UTF-16 代码单元的显示尾部。重连后首段以单独的省略号行分隔，七种语言提示可能存在缺口。读取到非空已关闭的最终输出后替换并解除缺口提示。切换、收起、失去归属仍清空输出，不持久化。重新读取聚焦输出，状态核对不再因原生禁用丢焦点。
- [x] Chrome 新版对话配合 414-sample.html.txt 模拟任务与 SSE，2133 和 390 宽。两次流读取分别返回第 1 行和第 12 行，重连后两段都可读，提示和操作无横向溢出。刷新焦点留在核对状态，Escape 返回后台任务按钮。
- [x] artifacts/acceptance/conversation/414-red.log 两项失败，414-check.log 两文件 21 项通过。414-suite.log 七文件 94 项通过。414-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 没有操作实际后台任务或审批，不能保证找回断线期间的片段，B08、B09 保留。没有改后端。整体 T08 继续开放，FC31 暂停。

## 415. FC14、FC22、FC24 审批插件替换和输入焦点

- [x] 新版审批插件按注册实例和核对轮次绑定。撤销注册后、React 更新前的旧绑定不再派发请求。同一函数重注册后，旧回调不能确认新决定，替换卡片也不能确认上一张卡片发出的决定。结果待核对时保留 unknown 状态。
- [x] 两个不同 chatId 复用运行会话及审批编号的模拟切换。旧视图卸载时中止请求，旧操作实际结束前仍持有原 chat 的租约。迟到响应和旧 onResolved 不解除新卡片的待核对状态，当前卡片可正常确认。
- [x] 延迟到达的审批链接仍展开目标卡片，队列外已有焦点时不抢焦点。Chrome 2133、390 宽分别通过 415-sample.html.txt 的 F6 模拟审批到达。实际编辑器内草稿、文字选区和焦点保留，窄屏手动切换上一条审批后焦点进入目标审批组。未提交消息或审批。
- [x] artifacts/acceptance/conversation/415-red.log 和 415-focus-red.log 分别复现三项及两项失败。415-switch-suite.log 六文件 112 项通过，含预期挂载失败样例。415-switch-static.log 三文件 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] B08 保留。全局 hostFetch 接收的旧插件自行延迟构造的相同 POST 若发生在新注册已接管后，仅凭相同 request_id 和 session_id 不能追溯调用者。本轮验证的是宿主绑定、在途请求和确认回调，不能证明后端真实归属。真实审批验收与 T08 继续开放，FC31 暂停。

## 416. FC19、FC24 展开长工具参数与键盘滚动

- [x] 只读核对当前启用的两个原生智能体，技能列表仍为空。仓库 OpenUI frontend 尚无 dist，未改业务配置或构建。
- [x] 实际 ExecutionViewer 配合 416-sample.html.txt 合成 48 个工具，每个包含十万字符的参数。Chrome 修改前仅展开整组、更新一次回答、收起整组再更新的累计参数读取次数为 48、96、144。修改后相同操作为 0、0、0。展开一个工具后读取 1 次，保持参数引用更新回答仍为 1。统计针对结构化参数属性读取，不代表端到端耗时或所有插件的渲染开销。
- [x] 参数序列化移入真正挂载的默认详情，未变更输入复用已格式化文本，参数对象替换会更新。默认工具输入输出分别限高，只有溢出区域加入键盘导航，展开和收起管理尺寸观察。自定义渲染器继续控制自身内容。
- [x] 390 宽下修改前参数 pre 高 36244px，修改后滚动区 338px，桌面宽 2133 时滚动区 360px。格式化后保留 100033 字符。窄屏 End 到达底部，Tab 跳过短输出直接定位下一工具，两档均无页面横向溢出。未改首屏加载策略。
- [x] artifacts/acceptance/conversation/416-red.log 初版用例的历史读取先复制了对象，无法观测格式化，改用直接执行记录后 416-baseline.log 证明折叠时两次多余读取。416-final-suite.log 四文件 184 项通过，416-final-static.log 定向 ESLint、Prettier、应用类型和 git diff --check 通过。
- [ ] 未用真实长流或设备触控验证，不覆盖所有复杂消息和插件性能。FC31 继续暂停，T08 未关闭。

## 417. FC10、FC22 插件附件预览地址与拒绝反馈

- [x] 对照 main 的 normalizeContentUrls 与 toStoredName，修复新版欢迎页和卡片插件传入 SDK 文件预览链接时，将临时查询参数带入消息的问题。导入阶段仅对当前 API 预览端点及其根相对路径转换，复用原版路径解码，保留外部链接、数据 URL 和普通路径。程序化 submitChat 仅提交文本，未改协议或原版。
- [x] 同一存储文件更换预览参数时复用此前被拒的附件。覆盖图像、音频、视频、普通文件、Windows 路径、中文和转义字符。缺少路径时报错，批量导入不部分生效。已显示明确错误或恢复提示时，插件卡片与欢迎页不再追加返回原对话的通用提示。
- [x] Chrome 新版主页面配合 417-sample.html.txt 合成插件、模拟接口和模拟凭据。桌面首次、390 宽重试均捕获 /media/周报 #1.txt，消息无模拟凭据，拒绝后仅一份可移除附件，通用错误已消失，窄屏无横向溢出。未向真实后端发送文件或消息。
- [x] artifacts/acceptance/conversation/417-red.log 三项路径用例及 417-error-red.log 两项提示用例修改前失败。417-final-suite.log 两项断言误计入同页无关告警，改为定位具体提交反馈。417-verified.log 七文件 312 项通过，417-verified-static.log 四文件 ESLint、Prettier、应用类型和 git diff --check 通过。
- [ ] 本项不处理外部链接自己携带的查询参数或插件直接修改请求的行为。原生拖放、实际插件组合仍待验收。媒体下载展示建议未修改。FC31 暂停，T08 未关闭。

## 418. 提交和停止时序、错误翻译及文件卡片窄屏复验

- [x] 前端执行核心在准备阶段仅取消本地工作。请求发出后，排队的停止等待返回，400 明确拒绝时跳过，408、503 结果不明时仍按用户操作请求停止。未知结果不自动重发。状态查询恢复仅清除对应错误。
- [x] 状态、忙碌和 HTTP 错误按页面语言显示，七种语言补齐文案。Chrome 使用 §417 合成场景，中文桌面和俄语 390 宽均显示本地化 400 错误，未向后端发送消息。测试页诊断浮层遮挡部分提示，文案通过可访问性树确认。
- [x] 修复普通文件短文件名使俄语下载按钮末字母换行。Chrome 合成数据 390 宽前后截图对比、320 宽复验，下载文字单行，页面无水平溢出。
- [x] artifacts/acceptance/conversation/418-red.log、418-suite.log、418-final-suite.log 记录初始失败、错误结构断言及额外异步等待的影响。418-verified.log 八文件 189 项通过。418-verified-static.log 定向 ESLint、Prettier、应用类型和 git diff --check 通过。
- [ ] 媒体正常预览时建议去掉常驻文件名和下载行，保留按需下载与预览失败回退，尚未变更。真实停止与恢复仍需联调。FC31 暂停，T08 未关闭。

## 419. 消息顺序、回执与拒绝后的附件恢复

- [x] 首次发送或重连时，历史已经通过当前请求唯一回执和明确终态确认的结果，不会被迟到的 HTTP 错误、网络断开和空流覆盖。已排队等待首次响应的停止请求若发现该轮已完成则跳过。有持久回执、未见终态时保留已接收与待核对状态。已结束的上一轮回执不能确认随后独立恢复的执行。
- [x] 明确被拒绝的本地输入退出消息流与用户目录，已有问答和可重试附件保留。未知提交不做相同处理。上一轮输出仍在实时投影时，新问题排在它后面，覆盖等待、拒绝及断网后的每次状态发布。
- [x] Chrome 使用 §417 合成插件与模拟 HTTP 400，桌面中文、390 像素俄语、窄屏再次点击。合成消息气泡和附件下载卡片在拒绝后消失，输入区保留一个可移除附件，原有历史文件仍在。模拟请求数只随手动点击增加，未发送真实消息。该实测覆盖拒绝恢复，连续问答顺序另用运行时测试验证。
- [x] artifacts/acceptance/conversation/419-red.log、419-resume-red.log、419-timeline-red.log、419-order-red.log 分别记录修复前的五条时序失败、上一轮串入、拒绝后重复显示及消息错序。419-verified.log 最终十文件 240 项通过。419-verified-static.log 五文件 ESLint 和 Prettier、应用类型及 git diff --check 通过。
- [ ] 真实断流恢复、真实审批和任务、原生设备与完整外部插件组合仍待验证。仓库 OpenUI 仍缺 manifest 指定的 dist/index.js。未运行构建，未变更媒体下载展示和后端，FC31 暂停，T08 未关闭。

## 420. 迟到回执、模式选择和已接收消息的本地设置

- [x] 回归复现选择 Goal 后丢失响应，历史已确认同一请求但下一轮仍选中 Goal。新版页面在本次访问内按当前请求 ID 补做已接收的设置清理，不重发，不重写输入。无关历史不会确认提交。模式控制器保留用户重新选择的模式，跨会话和卸载后的清理无效，模式状态查询自身不能作为提交回执。
- [x] 已接收后本地清理异常不会再让输入框恢复已发送内容。新增七种语言的核对提示。实际设置捕获测试检查匹配后移除原思考设置并保留后来修改的工作目录。执行结果未知且禁用切换时，省略无错误详情的重复模式提示及不可用的核对按钮，保留执行恢复和独立模式读取失败反馈。
- [x] Chrome 合成验收使用 artifacts/acceptance/conversation/420-sample.html.txt，模拟发送丢失响应、历史返回匹配回执。桌面首次请求为 /goal 整理周报，手动刷新后仍只有一次请求，手动继续输入第二条时仅发送“继续看数据”。390 宽暗色展开工具栏后模式只显示一处待确认，无禁用的模式核对按钮，菜单刷新后回到默认模式且请求数仍为 1，页面宽与滚动宽均为 390。测试页自带计数浮层，未验证真实断网或真实后端执行。
- [x] 420-red.log、420-feedback-red.log 和 420-cleanup-red.log 分别保留模式残留、重复入口和已发送文字残留的失败证据。420-final-suite.log 十一文件 285 项通过，420-final-static.log 定向 ESLint、Prettier、应用类型与 git diff --check 通过。
- [ ] 本轮未验证浏览器真实存储配额耗尽、跨设备和真实插件模式。媒体下载展示未变更，FC31 继续暂停，T08 仍未关闭。

## 421. 收件箱与主聊天附件分区、折叠和只读恢复

- [x] 根据 inbox_trace_store.append_trace_from_session_delta 的单条消息事件边界，合并同一用户事件连续的文本与媒体块交给共享展示层。相邻同 ID 的独立事件仍分开，重复附件不丢失，只有附件时没有空气泡。保持原始事件、工具和未知块，不把 runId 当 chatId。
- [x] 主聊天与只读查看器只把同轮明确的中间文本纳入执行摘要。含普通文件或其他非文本块的助手消息保持可见。普通文件统一使用图标、名称、大小和下载按钮，保留用户右侧和助手左侧布局。音频、视频及图片下的链接和下载行未变更。
- [x] 收件箱读取器在返回 Promise 前抛错与异步失败共用恢复路径。失败保留已显示快照，重试成功清除提示，不构造发送、停止或恢复连接命令。仍沿用只读渲染边界，不挂载交互式插件。
- [x] 421-red.log 的四个失败覆盖两个用户事件被拆成六条、主聊及只读文件被隐藏、同步异常导致查看器中断。421-check.log 四项复验通过。421-suite.log 八文件 292 项通过。421-static.log 定向 ESLint、Prettier、应用类型及 git diff --check 通过。
- [x] 本地 Chrome 使用 artifacts/acceptance/conversation/421-sample.html.txt 合成数据，对比桌面和 390px 窄屏前后截图。修改前文字夹在两份 PDF 中间，助手的 CSV 被隐藏。修改后两份 PDF 跟在正文下，CSV 与最终答复直接可见。展开显示中间说明与思考入口。390px 模拟读取异常后快照可读，Enter 重试成功且刷新按钮保留焦点。320px 暗色长文件名换行，页面与三个文件区滚动宽均等于可用宽。合成轨迹顶部的 1分21秒来自样本起止时间。
- [ ] 本项不代表真实收件箱、子智能体轨迹及跨设备验收。未下载真实文件，未改后端。FC31 暂停，T08 未关闭。

## 422. FC22 子智能体与收件箱的只读工具插件

- [x] 核对原有 toolRender 和 ToolCallControlContext。传统工具组件可能调用交互 API，不能直接在只读页面挂载。复用现有注册、排序、审计和注销，在宿主与 PawApp 的 toolRender 最后增加可选 renderSnapshot 配置，更新独立前端 SDK 声明和 README。原调用形式仍有效，主聊天继续使用原渲染器。
- [x] 在共享只读内容层注入快照组件，展开时才挂载，明确区分 agentId + chatId 和 agentId + runId。仅提供作用域和工具名称、状态、输入、输出的副本，隔离继承的工具控制上下文。最新注册未声明快照时不回溯旧插件。无调用记录或名称冲突时跳过。渲染挂起、异常或注销时保留内置证据。
- [x] Chrome 实测 422-sample.html.txt 合成轨迹与通过宿主 SDK 注册的模拟插件。桌面折叠时无摘要，展开显示报告摘要和原始输入输出，未出现交互组件。320px 视口下宽 720px 的插件区域可用宽 267px、tabIndex 0，页面滚动宽仍为 320px。注销后摘要和额外焦点消失，原始记录仍在。
- [x] 422-red.log 三项失败，422-check.log 首轮三项通过。422-static.log 发现宿主内部旧方法签名，改为直接引用 SDK 声明。422-final-suite.log 八文件 323 项通过，含插件冲突、错误回退和横向滚动。422-final-static.log 定向 ESLint、Prettier、应用类型及 git diff --check 通过。422-sdk/log.txt 首次类型反例把类型缩窄为常量，修正反例后 verified.txt 证明独立声明在 skipLibCheck=false 下通过新旧调用及禁止访问字段的严格类型验证。
- [ ] 只读插件为显式选择加入。未自动启用交互式工具、代码块或消息动作，未提供进程隔离。未验证外部真实插件采用本入口，未发布 SDK。真实子执行和收件箱样本仍缺，FC31 暂停，T08 保持开放。

## 423. 输入区文件引用的会话目录、取消与键盘激活

- [x] 已复现输入区相对引用绕过会话目录，直接预览 src/a.txt。输入与历史引用共用路径解析。已有会话按 agentId 和 chatId 查主目录，草稿优先使用待生效目录。保留引用原文，目录错误可重试，绝对路径不查全局目录。覆盖 Windows 空格和井号文件名、拒绝父目录跳转。
- [x] 输入区预览回调增加可选第四参数 AbortSignal。编辑、关闭、重复预览、切换会话与项目目录变化取消未决目录解析，迟到结果不能打开抽屉。补充原三项回调断言及新旧信号状态验证。
- [x] Chrome 隔离页面先复现引用胶囊 Enter 被编辑器处理为发送。胶囊在捕获阶段阻断按键传播，保留浏览器按钮默认行为。桌面 Enter 和空格均打开详情，关闭后正文 Enter 仍触发模拟提交。粘贴 @ src/a.txt，鼠标与键盘均可预览 /demo/src/a.txt，390px 宽抽屉实测页面 scrollWidth 为 390px。全为合成数据，无真实提交。
- [x] artifacts/acceptance/conversation/423-red.log、423-key-red.log 留存复现。423-key-suite.log 共 8 文件 293 项通过，423-key-static.log 对应 ESLint、Prettier 检查、git diff --check 与 tsc --noEmit 通过。423-sample.html.txt 保留样例，已清理临时页面。
- [ ] 未实测 Safari、原生 Windows 文件系统及真实插件组合。媒体文件名与下载行仍为待确认设计。FC31 暂停，T08 尚未完成。

## 424. FC02、FC03、FC05 同名模式到达与候选移除

- [x] main 3585145 的顺序和冲突规则保留。§322 只覆盖新增模式，没有覆盖迟到模式占用已有技能名。新增复现中，选中 /notes，模式 /audit 取代较早的同名技能后 /notes 在技能组中的序号变化，旧版选中 /new。建议身份改为来源组、命令值与组内同名项序号，保留重复插件建议。
- [x] 明确选择消失后不默认激活其他命令。Enter 不补全或发送，Tab 走原生焦点导航，方向键可从首尾重新选择。隐藏无效计数与活动项标记。新查询仍默认首项。
- [x] Chrome 使用真实 ChatNext 和合成目录，ArrowUp 松开时返回模式。桌面 /notes 保持高亮，Tab 后填写 week 得到 /notes week。390px 暗色下 /notes 技能被同名模式替代，Enter 保留 /，没有选中项，↑ 后第六项 /audit 高亮且滚动可见，再次 Enter 补全。未发送真实请求或修改配置。样例留存在 artifacts/acceptance/conversation/424-sample.html.txt，临时页面已移除。
- [x] 424-red.log 3 项失败、1 项通过。424-suite.log 7 个文件 248 项通过。424-static.log 对应 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 尚缺真实非空技能目录、实装自定义模式与原生跨设备核验，FC31 仍暂停，T08 未完成。

## 425. FC19、FC26 工具跨页配对与过程折叠状态

- [x] 在主聊天及只读查看器分别复现两种重建。历史窗口初始仅含结果，向前翻页补回调用时工具展开且焦点丢失。前序进度文本补齐同轮身份后进入摘要，原已展开过程被收起。
- [x] 过程按思考和工具步骤延续视图身份，避免先出现的普通文本占用折叠键。工具视图复用配对前已有的消息键，插件数据和耗时查找仍按调用、结果的原始身份。未修改消息、配对规则与执行状态。
- [x] Chrome 合成数据，桌面主聊天 2133px 与暗色只读 390px。展开摘要并手动收起工具，补回调用后外层保持展开、内层保持收起，焦点仍在工具标题，摘要显示 8分 54秒、工具 2.1 s，最终答案独立可见。Enter 重新展开能读到本月报告.csv 和 18 行，两个视口 scrollWidth 均与视口宽相等。使用样例按钮键盘模拟补页，不代表真实网络分页或真实工具耗时。
- [x] artifacts/acceptance/conversation/425-red.log 4 项失败，425-check.log 修复后 4 项通过。425-suite.log 8 文件 262 项通过。425-static.log 对应 ESLint、Prettier、git diff --check、tsc --noEmit 均通过。保留 425-sample.html.txt，临时页面已清理。
- [ ] 真实插件和业务轨迹、跨设备验收尚未完成。FC31 暂停，T08 保持开放。

## 426. 主聊天附件复制与较早历史的回答尾部

- [x] 对照 main 3585145 的 requestActions 与 extractUserMessageText，原版按换行拼接正文并去除首尾空白。新版误用只读轨迹的整段快照序列化，会带出附件路径和内嵌媒体。现按用户、助手分别复用原版提取逻辑，兼容已能渲染的字符串块，跳过无效项。完整纯附件行不显示空复制入口，保留预览和下载，仍允许插件提供独立操作。只读轨迹的显式快照复制语义未变。
- [x] 有较新页时，末尾回复即使有用户锚点、每条消息均完整，也可能缺后续回答。仅将这个未封口的回复标记为部分加载，复制沿用现有只读补页逻辑。历史不稳定或补读失败不写剪贴板，七语言提示后可手动重试。完整的前序回复和用户输入仍直接复制，最新窗口流式复制语义不变。
- [x] Chrome 桌面与 390px 暗色合成页面，剪贴板使用页面替身。混合用户消息仅复制两段正文，纯文件仍可下载。折叠与展开思考、工具均只复制示例回答，未复制参数或结果。模拟跨页快照变化时中文提示完整可读，焦点留在复制按钮。第一次键盘操作工具超时后读取页面确认错误已显示，重试复制两段完整正文，原窗口未变。未写入系统剪贴板，未下载或访问真实附件。
- [x] artifacts/acceptance/conversation/426-red.log 4 项失败，426-tail-red.log 2 项失败。426-final.log 13 文件 364 项通过，426-final-static.log 对应 ESLint、Prettier、git diff --check 与 tsc --noEmit 通过。保留 426-sample.html.txt 与 426-tail-sample.html.txt，临时页面已清理。
- [ ] 历史末条回答无法证明完整时，点击复制可能多一次补读，缺少可靠身份或快照时提示重试。未验证真实超长历史与系统剪贴板权限。媒体下方下载行未改，FC31 继续暂停，T08 未关闭。

## 427. FC17、版本切换核对期间的启动恢复

- [x] 已复现启动查询在版本切换冻结期间返回 running。原逻辑在冻结期间尝试恢复而被拒绝，解除后没有后续操作。新版仅当原访问实例仍在、没有更新的提交与跟踪时等待解除，核对最新状态，仍在运行才尝试恢复。成功切换和离开均清理等待，不让旧页面恢复。继续沿用版本宿主和执行层原有门禁。
- [x] 状态核对失败时页头刷新并行重读历史和状态，连续刷新不重复发起状态恢复。idle 不连接，running 恢复一次，离开后的迟到响应无效。没有重发提交、停止执行或迁移状态。
- [x] Chrome 真实 ChatNext 和隔离模拟接口。切换核对期间状态查询 2 次、恢复 0 次，拒绝切换后查询 3 次、恢复 1 次。暗色场景第 3 次查询失败，恢复 0 次，刷新后第 4 次查询成功并恢复 1 次。首次样例未发送 replay_end，只验证连接。补齐标记后两场景都显示回放正文、后续实时消息和停止入口。另有一次在会话就绪前操作，被会话未就绪提示阻止。模拟普通发送 0，未改业务数据。
- [x] artifacts/acceptance/conversation/427-red.log 3 失败 2 通过，427-check.log 5 通过，427-refresh-red.log 3 失败。427-suite.log 12 文件 267 项通过。427-static.log 对应 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。保留 427-sample.html.txt，临时页面已清理。
- [ ] 没有验证真实网络断流及多端同时操作。本轮仅处理新版启动查询和手动刷新，不改变原版 SDK 恢复策略。首屏性能 FC31 暂停，T08 仍开放。

## 428. 媒体下载入口核对与联合回归

- [x] 核对 MessageContent 的 MediaBlock。正常音频的文件名链接与下载按钮目标相同，但独立按钮还使用跨端保存及错误处理。建议去掉常驻行，按附件提供下载操作，键盘和触屏可达，预览失败直接显示重试和下载。普通文件仍保留文件名、预览和下载。仅记录建议，未改界面。
- [x] 新版核心、版本宿主、ChatNext、原版部分交互、媒体下载及语言资源定向回归 60 文件 1120 项通过，见 artifacts/acceptance/conversation/428-suite.log。git diff --check 通过。日志包含 jsdom 伪元素警告与故障模拟输出。
- [ ] 联合回归仅反映现有实现，未验证建议布局和真实跨端保存。FC31 暂停，T08 未关闭。

## 429. 新版附件预览抽屉的同源地址

- [x] 图片预览、文本附件下载两条新增用例均复现同源地址被重新当成存储路径，重复拼接 /api/files/preview/ 并编码查询参数。共享抽屉在向消息组件传递根相对地址前按浏览器基址解析，保留文件名、编码和查询参数。原始消息路径、外部绝对地址和下载行样式未改。
- [x] Chrome 新版主聊天合成数据，用 Enter 打开“统计 #1.csv”，独立 API 地址和同源相对地址均显示“产品体验 1280”，卡片与抽屉指向同一文件。同源场景两处解析结果均为 localhost:5176 下的单层预览地址。保留 429-sample.html.txt、429-relative.html.txt，临时页面已移除。
- [x] artifacts/acceptance/conversation/429-red.log 2 失败 4 通过，429-suite.log 8 文件 300 项通过，429-static.log 对应 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。
- [ ] 查询参数和图片地址仅组件回归验证。未触发真实系统保存或验证桌面端下载。媒体常驻下载行调整待确认，FC31 暂停，T08 未关闭。

## 430. 共享附件抽屉的故障隔离、键盘恢复与短文件布局

- [x] 主聊天引用预览渲染错误原先向页面传播。现在主聊天和只读执行查看器共用 ConversationFileDrawer，在抽屉内加载并隔离内容异常。注入渲染失败后引用详情仍保留，局部关闭返回查看按钮，重试可重新打开 PDF 嵌入元素，草稿输入框未卸载。未验证 PDF 解码。
- [x] Chrome 合成 CSV 首次读取 503，键盘重试后原焦点落到 body。修复后重试时聚焦标题，桌面和窄屏 Escape 后回到原附件链接。一次窄屏按键调用超时，复查已关闭且原链接有焦点。仅在触发器仍连接、焦点回到 body 时补偿恢复。
- [x] 暗色 390×844 下两行表格实际底部 136px，文件操作原本位于 833–865px。新版为工作区 CSV 和 Markdown 预览提供自适应高度容器，失败时使用主题按钮。窄屏暗色和桌面浅色 2133px 复验，下载按钮在 148–180px，表格下方 8px 出现附件行，页面无横向溢出。未改工作区原组件。
- [x] artifacts/acceptance/conversation/430-red.log 记录预览渲染失败。430-drawer.log 为 Ant 测试环境两个标题共用 test-id 导致的定位失败，按错误所在对话框定位并核对文件标题后通过。430-layout-suite.log 14 文件 439 项通过，430-layout-static.log 对应 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。保留 430-sample.html.txt，临时页面已清理。
- [ ] 浏览器只模拟了读取失败，模块拒绝和渲染异常为自动化测试。尚未验证真实桌面保存及设备访问，未改常驻媒体下载行。FC31 仍暂停，T08 尚未关闭。

## 431. FC05、FC24 连续选词保护与双方切换提示

- [x] 原版组合输入结束后有 50ms 的 Safari Enter 保护。第二次选词开始时旧计时器仍能提前清除标志，导致 Enter 放行且版本宿主误判为空闲。原版现清理上一轮及卸载时的计时器，使用现有 composing 提示，附件编辑仍单独判断。首次默认版本不变。
- [x] 431-red.log 复现原版误提示为附件编辑、第二次选词保护失效和 Enter 提前通过。修复后覆盖连续两次选词和 49/50ms 边界。新版另用非空“中文”草稿验证连续选词中 Enter 不提交，选词完成且等待期结束后主动 Enter 只提交一次、原文不变。
- [x] Chrome 实际 ConversationRoute、原新版页面与合成接口。431-sample.html.txt 首次缺失 /agents 正确结构，目标页失败，偏好未写。431-both.html.txt 补齐目录等模拟响应，两个方向选词时均提示“请先完成输入法选词，再切换对话版本。”结束后再次主动切换成功，内存偏好 legacy → next → legacy，拦截业务写入 0。原版阻止合成 Enter 默认行为，新版选词时允许编辑器处理，未提交。临时页面已清理。
- [x] artifacts/acceptance/conversation/431-final-suite.log 10 文件 416 项通过。431-final-static.log 对应新版输入测试 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。
- [ ] 原版两文件全量 ESLint 未通过。431-static.log 和 431-lint-delta.json 显示原版测试 42 个错误与页面 18 个警告，按文件、规则、级别、消息和数量对比 main 无新增。合成事件未覆盖设备原生 IME 或 Safari。首屏性能 FC31 暂停，T08 仍开放。

## 432. 主聊天消息复制与折叠正文一致性

- [x] 两个新增反例复现完整回复及分页补读的复制结果带有正文中隐藏的滚动标题。主聊天复制按与渲染相同的块边界应用 main 标题过滤器，覆盖助手字符串、文本块、拒绝说明及未结束的标题。标题是唯一内容且历史完整时不显示空复制按钮。保留用户原文，不修改消息记录、只读快照导出或工具数据。
- [x] Chrome 实际 ChatNext，合成历史和模拟剪贴板。同轮思考、说明和调用合并为一个“执行过程 · 2”，折叠时最终回答独立显示。展开与收起复制结果一致，包含说明、加粗及表格源文，排除标题、思考及工具输出。用户同形标记原样复制。两行操作区初始透明度 0，键盘聚焦助手复制后时间、复制和分叉所在容器透明度为 1，用户行仍为 0。切到用户行时助手复制成功反馈仍在，两行暂时均可见。
- [x] artifacts/acceptance/conversation/432-red.log 2 失败，432-suite.log 11 文件 353 项通过。432-static.log 对应定向 ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。432-sample.html.txt 保留合成样例，临时页面已移除。
- [ ] 未写入系统剪贴板，未操作真实分叉。继续沿用 main 的滚动标题语法，此次不改变解析规则。首屏性能 FC31 暂停，T08 仍开放。

## 433. FC03 技能市场通知与已打开的快捷指令菜单

- [x] 只读核对 8004 的已启用智能体，两个原生智能体均为 0 技能、3 个内置模式，另有一个 Codex 智能体。34 个普通会话，无归档和收件箱样本。已加载前端插件为 challenge-arena、qwenpaw-harness-codex。工作区 Computer Use 入口存在，OpenUI 声明的入口仍缺失。仅保留汇总 433-local.json，未创建或安装任何业务数据。
- [x] 复现市场完成工作区技能安装并清理缓存、通知后，新版已打开的菜单仍用旧目录。复用已有 subscribeToSkillChanges，按当前原生 agentId 更新技能请求，取消旧读取，拒绝迟到结果和卸载后的通知。沿用市场触发的缓存失效及现有技能筛选、失败重试与候选选择策略，不重取模式，不添加轮询。
- [x] Chrome 实际 ChatNext、合成目录和安装完成事件。在已输入 / 的状态，其他智能体通知不增加请求，同一智能体通知后 /prior 替换为 /installed，其他渠道技能未显示。模拟 503 时保留内置及 /goal，Enter 重试后出现 /restored，输入仍为 / 且焦点在编辑器。技能请求共 4 次，模式请求 1 次，模拟提交 0 次。
- [x] artifacts/acceptance/conversation/433-red.log 原先缺少第二次目录读取。433-suite.log 9 文件 317 项通过，433-static.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。433-sample.html.txt 已保留并移除临时页面。
- [ ] 仅响应同一前端窗口现有市场事件。没有实际安装技能、改动业务智能体或验证真实非空目录。FC03 仍待验收，FC31 暂停，T08 未关闭。

## 434. FC12、FC22、FC24 模型弹窗关闭时入口已隐藏

- [x] Chrome 新版主聊天模拟数据。桌面打开模型与思考设置后缩窄至 390px，或保持桌面并用测试插件移除模型入口，再按 Escape 均复现焦点落在 BODY。原版页面未变。
- [x] QwenPaw、其他后端与 Advisor 共享模型入口回焦逻辑。优先原入口或插件替换控件，丢失焦点才进入可见的聊天工具按钮，仍不可用时返回编辑器。卸载取消延后回焦，不强制展开工具栏或覆盖其他控件焦点。
- [x] Chrome 修复后复验 QwenPaw。桌面至 390px 后关闭弹窗，焦点在聊天工具，aria-expanded=false，按钮焦点环完整。桌面 2133px 隐藏模型入口后关闭，焦点和 draft 原文均在编辑器。截图核对两处均无空控件占位或发送按钮遮挡，页面滚动宽与可视宽一致。首次等待模型按钮超时，保留同页待编辑器就绪后完成。未发送消息、保存模型或改动业务配置。
- [x] artifacts/acceptance/conversation/434-red.log 两项回焦失败，用户主动移焦用例通过。434-suite.log 输入区、模型与 Advisor、页面及插件 10 文件 260 项通过，434-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。保留 434-sample.html.txt，临时页面已清理。
- [ ] 其他后端与 Advisor 以共享组件回归为证，尚未覆盖实际双模型配置与真实移动设备。FC31 保持暂停，T08 仍开放。

## 435. Advisor 配置确认与关闭后恢复

- [x] 新版校验六个模型字段和本次保存的覆盖值。仅明确的 null 表示未设置，响应不完整或覆盖值不符时保留上次已确认数据，暂停编辑，重新读取成功再开放。
- [x] Chrome 独立组件合成数据，模拟 Worker 保存延迟 3.5 秒，Escape 关闭后入口暂时禁用。响应缺少 worker_model_override，出现「模型配置待确认」。键盘重试后显示 p / A → Provider / New，记录 GET POST GET。未写入实际配置。
- [x] artifacts/acceptance/conversation/435-red.log 三项新增用例修复前失败，435-suite.log 10 文件 263 项通过，435-static.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。435-sample.html.txt 已保留，临时页面已清理。
- [ ] 未验证真实双模型保存和移动端表现。媒体下载行仍按 §428 待确认，FC31 保持暂停，T08 开放。

## 436. FC12、FC24 单独指定顾问时的 Worker 默认值

- [x] 核对 advisor_mode.\_state、resolve_worker_slot 及 WorkerModelHook。无 Worker 和子模型时不覆盖主模型。新版入口和下拉框沿用接口的主模型名称，缺失时使用现有七语 models.primaryModel。未改原版、接口或后端。仅展示智能体配置，无法证明每次请求实际使用的模型。
- [x] Chrome 隔离组件合成数据。清除 Worker 覆盖后，顾问仍为 Custom-Advisor，Worker 从 Provider / New 回到 p / Primary。桌面浅色 2133px 与暗色 390px 截图核对，提示文字、下拉箭头和模型名称可见，无横向溢出。首次暗色样例漏设主题偏好导致提示过暗，修正样例并核对 html.dark-mode 后复验通过。
- [x] artifacts/acceptance/conversation/436-red.log 两项修复前失败，436-suite.log 10 文件 265 项通过，436-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。保留 436-sample.html.txt，清理临时页面。
- [ ] 后端模式状态文本仍可能把未配置的 Worker 描述为顾问模型，原版也保留该行为。未更改实际智能体配置，真机和真实双模型执行仍待验证。FC31 暂停，T08 未关闭。

## 437. 版本切换确认框的窗口归属和键盘回焦

- [x] 两个方向都复现原全局确认框脱离所属窗口。复用 useOsModal 和宿主上下文，保留取消优先、草稿不交接及执行中禁止切换。原暗色样例底色已正常，修复后确认按钮沿用品牌橙。
- [x] 首轮 190 项通过，但 Chrome Escape 和确认后遇到运行中均复现焦点落到 BODY。改为弹窗标题节点卸载后回焦，仅限原页面且用户没有主动移焦。Chrome 2133px 暗色 Escape、390px 浅色确认后执行中被阻止均回到切换按钮。使用真实版本宿主、模拟窗口容器、草稿状态和后端运行状态，未调用真实发送或停止。
- [x] 两方向分别覆盖窗口容器、取消、运行中阻止与回焦。ChatNext 未知结果退出用真实弹窗按钮测试。artifacts/acceptance/conversation/437-red.log 两项归属失败，437-final-suite.log 7 文件 192 项通过，437-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。保留 437-sample.html.txt，临时入口已删除。
- [ ] 未验证原生桌面多窗口和真机触屏。首次默认仍依赖 T08 全部验收，FC31 按要求暂停。

## 438. FC19、FC26 工具失败、中断和部分输出

- [x] 新版展示投影保留无输出调用已明确的失败、拒绝或取消。仅参数交付完成仍待确认，后到的匹配结果按结果状态展示。消息已完成但工具仍为 running 时不显示成功。主聊天、只读和插件快照共用判定，不改变执行控制和持久化。
- [x] Chrome 实际 ChatNext 合成历史。原先报告读取失败显示待确认、部分缓存输出显示已完成。修复后摘要为「执行过程 · 3 有步骤失败 · 执行结果待确认」，展开后两个工具分别显示失败、待确认。中间文字和步骤收在一个入口，最终正文始终可读。桌面浅色、390px 暗色截图核对，操作时间与复制、分叉一起显隐，暗色页面宽和滚动宽均 390。无可靠时间的样例仅展示步骤数。
- [x] artifacts/acceptance/conversation/438-red.log 5 项复现。首轮修复后测试误选外层 summary，改为定位内层工具再断言，并修正收件箱同类断言。438-final-suite.log 7 文件 287 项通过，438-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。438-sample.html.txt 已保留，临时入口已清理。
- [ ] 未复验真实工具执行、触摸设备或真实收件箱轨迹。无服务端时间时仍按 B06 降级。FC31 继续暂停，T08 尚未关闭。

## 439. 收件箱只读轨迹入口和窄屏布局

- [x] 只读查询本地 8004 收件箱返回 0 条。Chrome 使用真实 InboxPage、通知深链接和合成数据，拦截全部写请求。修改前中文 390px 的标题被挤成多行，俄语长标题的 374px 弹窗滚动宽 1354px，两个操作超出屏幕。
- [x] 归并查看会话与只读轨迹两个入口，使用主题文字按钮、不同图标、焦点环和弹窗状态。长标题可换行，操作组可独立换行，无可用入口不占位。非社区通知详情窄屏单列，邮件主题填满剩余列。
- [x] Chrome 桌面浅色中文 820px 弹窗左右对齐。390px 中文标题单行、操作移到下方，Tab 焦点环完整。俄语暗色 390px 和 320px 弹窗宽及滚动宽分别同为 374px 和 304px。Enter 打开仅有刷新和复制的只读抽屉，合成执行用时 21.0 s，Escape 关闭回焦入口并恢复 aria-expanded=false。
- [x] artifacts/acceptance/conversation/439-final-suite.log 收件箱、共享查看器 15 文件 400 项通过。439-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。保留 439-sample.html.txt，已删除临时入口。
- [ ] 未验证真实收件箱或子智能体数据，未操作业务通知、执行任务或切换业务智能体。移动端为 Chrome 视口模拟。T08 未关闭，FC31 保持暂停。

## 440. 主聊天与子智能体历史窗口的续页校验

- [x] 续页须具备相同的快照标识，较早页拒绝丢失或循环的下一页游标，重取较新页须能接回保留窗口。在移除旧页或消耗游标之前校验，失败保留正文、原游标和分页方向。单独刷新的旧版迁移快照仍可阅读。不改变首屏请求策略。
- [x] 本地 8004 最初未在列表排除应用专属会话，读取历史时收到 404。统一使用 include_app_owned=false 后，3 个启用智能体合计 27 条会话（含归档），没有子智能体。普通空闲会话按 limit=1 只读连续四页，快照一致，游标推进，重读第一页与下一页边界一致。仅保留汇总 440-local.json。
- [x] Chrome 独立挂载子智能体抽屉，模拟跨智能体归属和循环游标。桌面浅色、390px 暗色均保留最新正文与加载更早历史按钮焦点。Enter 重试按时间顺序展示两条历史，移除错误，末页回焦刷新按钮。未创建业务数据，未发送或停止请求。
- [x] artifacts/acceptance/conversation/440-red.log 7 项修复前失败，440-suite.log 20 文件 450 项通过，440-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。440-sample.html.txt 已留存，临时入口已清理。
- [ ] 无真实子智能体数据，实际四页读取仅证明普通会话的接口行为。FC31 暂停，T08 未关闭。

## 441. 用户消息目录分页与关闭后的正文定位

- [x] 拒绝缺失游标、快照不一致及迁移中续页，循环游标停止续读并保留已验证条目，允许刷新。跨页定位按消息或本地行标识重新查找。关闭目录后忽略尚未开始的定位。
- [x] Chrome 合成数据，延迟 1.8 秒返回上一页。修复前关闭后仍跳往上一轮。修复后桌面翻页等待期间保留焦点，关闭目录后正文未跳转。窄屏暗色正常上一条定位后关闭并回焦，目录入口按 Escape 后也未跳转。
- [x] artifacts/acceptance/conversation 下 441-red.log 修复前 6 项失败，441-suite.log 20 文件 344 项通过，441-static.log 静态检查通过。441-sample.html.txt 留存，临时页面已清理。
- [ ] 自动化向忙碌的上一条按钮发送 Escape 超时，仅验证从目录入口取消。未验证真实设备与慢速业务分页。T08 未关闭，FC31 暂停。

## 442. 目录读取、失败重试与键盘焦点

- [x] 加载更早目录和重试期间保持按钮挂载与焦点，禁止重复读取。末页或重试成功移除按钮时，焦点移到更新后首条，无条目则回到目录入口。关闭面板或已移到其他条目时不抢焦点。
- [x] Chrome 合成数据，向“上一条”加载时的当前焦点直接按 Escape，关闭后未跳走，补齐 §441 的自动化缺口。首次实现通过组件引用聚焦到了旧条目，浏览器和测试均复现，改用更新后的列表。桌面与 390px 暗色模拟末页均聚焦上一轮提问，正文保持最新。暗色模拟 503 后按 Enter 重试，等待期间焦点保持、成功回到首条。
- [x] artifacts/acceptance/conversation 下 442-red.log 初始 3 项失败，442-suite.log 与 442-static.log 记录中间失败，442-final-suite.log 20 文件 348 项通过，442-final-static.log 定向 ESLint、Prettier、tsc --noEmit 与 git diff --check 通过。442-sample.html.txt 留存，临时页面已清理。
- [ ] 真机和真实慢速目录未覆盖。媒体入口方案尚未改动，FC31 暂停，T08 未关闭。

## 443. 无扩展名音频地址与内嵌音频的区分

- [x] 主聊天、只读消息与插件卡片使用同一音频解析。仅从 data 字段推断裸 Base64，audio_url、source.url 及 url 指定的无扩展名路径继续使用预览接口。即使发送内容同时带有相同的 audio_url 和 data 也优先采用显式地址。未改上传、持久消息、下载入口或后端。
- [x] artifacts/acceptance/conversation/443-red.log 复现 /media/voice 被拼成 data:audio/wav;base64,/media/voice。修复后 443-suite.log 共 8 文件 301 项通过，覆盖默认渲染、插件注册后的地址一致性、内嵌音频、本地附件及预览。443-static.log 定向 ESLint、Prettier、tsc --noEmit、git diff --check 通过。
- [x] Chrome 桌面及 390px 暗色合成消息核对，1 秒无声 WAV 显示 0:01，另一条不存在的无扩展名录音指向正确预览路径。暗色窄屏重试失败回焦，模拟下载失败显示提示且页面无横向溢出。443-sample.html.txt 留存，临时页面已清理。
- [ ] 仅提供 data 与 format 且内容既像裸 Base64 又像无扩展名路径时仍有歧义，维持历史判断。未用真实无扩展名文件做端到端成功下载，未验证真机和原生保存对话框。T08 未关闭，FC31 暂停。

## 444. T08 联合回归与插件前端入口核对

- [x] HEAD 与 main 均为 3585145b0d047d50e2d23c985c94d006fc5ae86f。console/src 的 114 个已跟踪改动、207 个新增文件与 §381 的关联测试合并去重后共 343 项，132 项新增或内容变化。改动前 119 文件 2346 项通过，343 个文件测试前后摘要一致。证据位于 artifacts/acceptance/conversation/444-\*。
- [x] 核对主聊天、原版工具注册和 SDK 入口。宿主直接注册支持控件、触发和操作覆盖，但 PawApp 只转发了旧能力及只读工具快照。缺口按 §445 处理。尚未完成全部工作区人工评审。

## 445. FC22 PawApp 注册接口与跨应用撤销

- [x] forApp(appId).ui.chat 补齐 sender.renderControl、sender.addTrigger、actions.override、requestActions.override。复用应用身份、宿主注册表与撤销机制。操作目标的归属与发起覆盖的应用分开，插件无新增执行权限。同步前端 SDK 类型与 README，未修改后端、版本号或发布包。
- [x] 445-red.log 复现缺失方法，445-suite.log 13 文件 380 项通过。445-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。445-author.ts 通过项目内 SDK 入口独立编译，skipLibCheck=false，覆盖只读参数、错误目标、额外 appId 和运行时访问的预期类型错误。配置及结果为 445-author.json 与 445-author.log。
- [x] Chrome 合成主聊天挂载两个模拟 PawApp，发送入口随输入启用，# 候选按 Tab 只写入草稿。卸载乙后恢复甲发送和回复复制。390px 视口卸载甲后内置发送与两处复制恢复，草稿保留，# 不再触发，页面无横向溢出。未点击发送。留存 445-sample.html.txt，临时页面已删除。
- [x] 445-joint-\* 改动后联合回归 127 文件 2579 项通过，逐项比对实际文件与清单一致，355 项文件哈希一致。沿用 §337 两份临时测试，445-combo.log 两项通过，临时入口已移除。验证 OpenUI 源码与 Computer Use dist/index.js、模拟审批展示、跨会话失效、冻结门禁、保留草稿和卸载。没有操作实际审批或配置。
- [ ] OpenUI 的 manifest 所需 dist/index.js 仍不存在。测试隔离 React 和样式注入，不替代实际安装产物组合或真机验收。未执行构建。FC22、T08 未关闭，FC31 暂停。

## 446. 插件输入快照双向切换隔离和过期模型查询

- [x] 共享 composer.read 在宿主检查切换期间返回 null。replace 与 model 复用快照检查，冻结时不能写入或启动查询。模型查询失败时若原快照已失效则返回 null，仍属当前草稿的错误保持抛出。未改版本偏好或提交协议。
- [x] artifacts/acceptance/conversation/446-red.log 初始 3 项失败，包括原版页面冻结后仍接受旧快照、共享接口仍可读和同 sessionId 不同 chatId 的迟到错误。Chrome 合成数据挂载原版与新版，分别在两个切换方向延迟状态，读取和写入均被拒绝。切换后可以读取，上一版快照无法写入，原版重新捕获后回填成功。没有发送消息，模拟写请求计数为 0。446-sample.html.txt 留存，临时页面已删除。
- [x] 首轮 446-suite.log 419/420，未改测试降低并行度复跑 446-recheck.log 420/420。§358 同一历史渲染断言曾超时。修订测试使实际 Markdown 模块完成加载后再断言 DOM 升级，保留先读原文、选区不丢、编辑器与执行状态仍未就绪等检查，不调超时或产品加载策略。原三 worker 446-final-suite.log 共 11 文件 420 项通过。单次复跑不证明所有调度下稳定。
- [x] 446-final-static.log 共享输入桥及新版测试的定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。原版 ChatPage.coverage.test.tsx 的 ESLint 与 main 各 42 错误、0 警告，逐项规则和消息相同，见 446-lint-delta.json。未清理无关旧错误。
- [ ] 真实插件并发回填及真机输入仍缺完整验收。T08 保持进行中，FC31 暂停。

## 447. 工具标识缺失或重复时仍按整轮折叠

- [x] 核对 schemas.py，工具调用和输出的 call_id 可缺省。已知工具类型均可进入执行过程，配对仍要求同一来源、相同边界和有效且无歧义的调用标识。空白标识不配对。中间正文只在后续执行能证明同轮时进入折叠，保留最终答案与独立交互边界。
- [x] 无法配对时分别保留原始记录，不交给需要已识别工具的渲染器。工具输入信封完成不代表工具成功，独立输出中的 error 可在收起时提示。详情复用受限高度与键盘滚动，不改变后端消息。
- [x] Chrome 合成主聊天同场景前后截图，桌面浅色和 390px 暗色均从 6 个顶层入口和 2 段中间文本变为 1 个入口与最终答案。展开可见独立输入输出和失败提示。暗色模拟 120 条输出，详情可视高度 338px，内容高 2636px，End 滚至约 2298px，收起后答案顶部约 182px，页面宽 390px 无横向溢出。
- [x] artifacts/acceptance/conversation 下 447-red.log 修复前 3 项失败。首次静态检查工具类型未收窄，补充类型守卫后 447-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。447-final-suite.log 22 文件 598 项通过。447-final-sample.html.txt 留存，临时入口清理。
- [ ] 缺少真实异常工具记录、子智能体与收件箱样本。本轮只读折叠由组件回归覆盖。缺少可靠耗时的记录仍显示过程条目数，无法配对的输入与输出分别计数。FC31 暂停，T08 未关闭。

## 448. 收件箱只读轨迹和复制内容一致性

- [x] 按现有收件箱过滤内部 hint 和 response_completed，保留用户内容、媒体和未知事件。用用户事件位置保留仅含内部提示的轮次边界，避免重复工具 ID 跨轮配对。复制快照去除助手隐藏标题，保留用户原文和结构化工具内容。
- [x] 两项新增回归修复前失败，修复后定向 23 文件 611 项通过。ESLint、Prettier、tsc --noEmit 和 git diff --check 通过。证据见 artifacts/acceptance/conversation/448-{red,suite,static}.log。
- [x] Chrome 桌面与 390px 暗色窄屏使用合成样本对比。内部提醒和结束事件消失，保留 21 秒总耗时、两步执行、工具输入输出和最终回答。刷新保留展开，窄屏无横向溢出，Esc 返回入口，Enter 可重新打开。复制仅用模拟剪贴板验证。
- [ ] 真实收件箱和子智能体样本未验。窄屏刷新后立即点击可能落空。448-click.html.txt 合成页面观察到按下在按钮，21ms 后抬起及 click 落在父弹窗外层，动画完成后点击正常。未改父弹窗动效。媒体常驻下载行仍待确认，FC31 暂停，T08 开放。

## 449. 收件箱详情打开时保持轨迹按钮位置稳定

- [x] 复用项目已有的 Modal transitionName 空字符串做法，关闭收件箱消息详情的缩放，保留遮罩淡入和只读抽屉动效。该设置作用于所有使用此弹窗的收件箱消息。
- [x] 使用 artifacts/acceptance/conversation/448-click.html.txt 同一合成页面在 Chrome 复验 §448。390px 暗色初次进入和两次刷新立即点击均打开，三次按钮顶部都为 157px。其中一次遮罩动画从 1315ms 至 1590ms，1435ms 按下、1462ms 抬起、1464ms 点击都命中按钮。Esc 后只保留详情，焦点返回入口，Enter 重新打开可见最终答案。2133px 亮色桌面同样命中按钮，两个视口的文档宽度均未超出窗口。
- [x] 449-suite.log 收件箱与执行查看器 15 个测试文件 405 项通过，含 jsdom 伪元素提示。449-static.log 对变更文件执行 ESLint、Prettier，git diff --check 和应用 tsc --noEmit 均通过。临时入口已移除。
- [ ] 以上是桌面浏览器模拟窄屏，未验证真实触屏或真实收件箱执行。媒体常驻下载行待确认，FC31 依用户要求暂停，T08 仍开放。

## 450. 消息图片预览失败和重试的键盘焦点

- [x] 主聊天合成用户消息含文本、图片、CSV。修复前聚焦图片时模拟加载失败，焦点落到 body，键盘重试后误选下载。450-red.log 复现前者。Ant Image 的失败事件来自内层 img，键盘操作在外层预览按钮。共享 MessageContent 按实际控件记录并恢复焦点，保持 URL 及当前焦点检查。
- [x] Chrome 同一样本 2133px 亮色与 390px 暗色均验证失败到重试、重试到预览、CSV 链接聚焦时图片失败不抢焦点，文档无横向溢出。窄屏确认图文分区、焦点轮廓、Enter 打开大图，从关闭控件按 Escape 后回到预览。直接向 dialog 容器发送 Escape 的自动化操作超时，改用可聚焦关闭控件验证。
- [x] artifacts/acceptance/conversation/450-sample.html.txt 使用本地合成数据和模拟图片 error 事件，临时入口已移除。450-suite.log 定向 17 文件 452 项通过，450-static.log 变更文件 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 未模拟真实网络中断和设备触摸。媒体常驻下载行未改。FC31 继续暂停，T08 仍开放。

## 451. 工具观察耗时在补齐持久位置后保持可见

- [x] 同一响应中的工具消息补齐 turn_seq 后，记录键从响应内临时标识切换到持久位置，原计时仍挂在旧键。451-red.log 复现运行中与已完成两种情况。liveProjection 随消息键更新已有观察值及运行中清理标识。角色、类型、轮次或序号冲突不转移观察值。未用物化结果发起计时或替代工具终止事件。
- [x] 新增 4 项回归，覆盖运行、已完成、轮次冲突、序号冲突，验证上次快照不变及连接结束清理。artifacts/acceptance/conversation/451-suite.log 定向 10 文件 363 项通过，451-static.log 对变更文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] 合成数据在真实 liveProjection 与 ExecutionViewer 验证。最初 451-sample.html.txt 将流式 Message.content 误写成字符串，正文未显示。按 src/qwenpaw/schemas.py 的 List[Any] 修正为 451-valid-sample.html.txt，未变更接口。Chrome 2133px 亮色与 390px 暗色折叠仅显示用时 7.0 s 和最终正文，展开可见思考入口、中间说明与 lookup 已观察 2.3 s，文档宽度不超窗口。窄屏打开工具输入输出后再次整轮折叠只剩耗时与答案。
- [ ] 无真实请求或新后端数据，未证明刷新历史可恢复耗时，B06 仍有效。FC31 暂停，T08 开放。

## 452. 交错响应的消息归属、工具计时与重复结束帧

- [x] 只读对照 src/qwenpaw/app/replay_message_state.py 的 materialize_replay。原实现重新进入已有响应时丢失本响应消息集，同 ID 正文增量可能写到另一响应，一条响应结束也会清掉其他响应的工具观察计时。旧结束帧重复还可让流读取器误报完成。452-red.log 三项新增测试修复前均失败。
- [x] SSE 读取器按有名响应和正整数序号过滤重复响应头。实时投影在改变当前响应前判重，按响应保存消息对应关系，重入时恢复，保留首个头接管先到消息及不同 ID 的迟到增量逻辑。响应结束只移除自身未完成的工具计时，连接结束仍清理全部未完成观察。
- [x] artifacts/acceptance/conversation/452-suite.log 定向 30 文件 592 项通过。追加 runtime.submit 模拟流集成用例后 452-integration.log 三文件 72 项通过，范围重合不相加。旧终态重发后新响应断流维持 unresolved，再次提交被阻止，恢复确认新终态后 settled，实际 send 替身仅一次。452-final-static.log 五文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 本轮仅前端模拟 SSE，未触发实际请求或真实跨响应断流。缺少响应 ID 或有效序号的帧仍不做猜测去重。FC31 暂停，T08 仍开放。

## 453. 当前工作区联合回归与既有插件快捷指令故障隔离

- [x] main 和开发分支 HEAD 仍为 3585145b0。复核 FC01–30、版本偏好和初始版本门槛、路由归属及主聊天命令来源。改动前沿用 §445 的 127 个测试文件，包含当前所有修改和新增的前端测试。453-joint-{files.txt,hash.txt,suite.log,verified.json} 及 453-joint.json 证实实际文件集合相符、2596 通过、无跳过，前后 358 项文件内容一致。该批次覆盖至 §452。
- [x] 当前主聊天直接执行已有 sender.suggestions 本地化提供器，任意异常可能中断宿主渲染。标签渲染异常也无局部回退。453-red.log 新增两例分别失败。按插件隔离目录异常和无效命令值，仅跳过问题项，审计记录来源。复用 ConversationPluginSurface 处理 JSX 异常与挂起，标签回退为 /命令名，保留原有排序与同名项。
- [x] 修复后 453-suite.log 涵盖主聊天、输入区、命令目录、插件注册及执行相关定向回归 17 文件 488 项通过。453-static.log 两修改文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。以上文件在 artifacts/acceptance/conversation 下。
- [x] 453-sample.html.txt 使用合成目录、错误提供器、异常或挂起的标签、无效值和正常命令。Chrome 亮色桌面历史可读，斜杠菜单显示 8 个有效入口，不含 /42，输入 /b 后 Tab 补全 /broken。390px 暗色菜单无文档横向溢出，/p 保留 /compact 和 /pending，Esc 后草稿和焦点仍在。未发送请求，临时入口已移除。
- [ ] 此项只验证已有 sender.suggestions 的兜底，未代替真实安装插件组合、原生 IME 或完整工作区评审。FC31 暂停，T08 仍开放。

## 454. 插件候选卸载后保护正在编辑的草稿

- [x] 对照 v2.4 §11.5 和 FC28。此前唯一匹配的插件卸载时会关闭建议，下一次用于确认候选的 Enter 直接提交。454-red.log 复现加载中与已显示两种误发，另有无效候选导致同批合法选项不可用。
- [x] 新版 Composer 在触发器消失、草稿与光标不变时释放旧候选和提供器，复用空提示保留键盘确认保护。Esc、关闭按钮或继续编辑可退出。正常查询的外部点击与焦点处理由可见菜单管理。插件触发器跳过无效声明和缺失字符串 ID 或插入文本的选项，忽略取消后的返回值。
- [x] artifacts/acceptance/conversation/454-suite.log 17 文件 491 项通过，含退出后 Enter 正常提交、旧搜索中止、候选只插入、注册顺序及作用域切换。454-static.log 三个变更文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] 454-sample.html.txt 合成主聊天与 # 触发器，F4 仅为样本卸载快捷键。桌面 #x 混合候选只显示合法项，卸载再 Enter 保持焦点和原文，Esc 关闭。390px 暗色 #wait 加载中卸载，迟到选项未出现，Enter 后仍显示可关闭提示，继续输入 z 后提示消失，草稿 #waitz。两场景模拟提交计数均为 0，临时入口已清理。
- [ ] 未执行真实插件热卸载、原生输入法和触屏验证。FC31 暂停，T08 仍开放。

## 455. T08 完成 FC01–FC30 实现、用例、结果关联

- [x] 以 main 3585145b0 和当前工作树为准，按 §401 的主要入口核对 §453 测试范围，补入未列入该轮的 approval、chatExtensions、useSkills、inputMessageRecall、TerminalView、loopStore、ApprovalContext、chatSubmit。135 文件 2694 项全部通过，无跳过。日志含既有环境警告和失败路径模拟。
- [x] 逐项关联实现入口、测试文件、完整用例名与通过结果，合计 208 个不同用例，更新功能附表 §455。工作区 artifacts/acceptance/conversation/455-fc.json 可逐项查阅。455-joint-{files.txt,hash.txt,suite.log,verified.json} 及 455-joint.json 覆盖计划与实跑集合比对、原始结果和 366 个文件哈希，包含比对时全部 326 个非 artifacts 变更文件。git diff --check 通过。
- [ ] 此次仅完成 T08 的证据关联。功能附表 16 项通过、14 项尚需验证，未把合成场景当成真机、真实插件或实际业务操作。T08 其余四项保留，首次默认仍为原版，FC31 继续暂停。

## 456. FC03 技能强制刷新期间打开对话

- [x] 本地评审核对 main 的 useSkills、原版 Chat、后端 skills.py 与新版 useCommandTrigger。POST /skills/refresh 会先同步工作区清单，普通 GET 不执行同步。§399 仅处理刷新先完成的情况。刷新在途时进入聊天，普通读取可能抢占写缓存权，菜单显示已停用技能。artifacts/acceptance/conversation/456-red.log 五例修复前失败。
- [x] 共享前端 skillApi 按原目录键协调。普通读取在同一目录刷新期间等候，提前发出的读取若在刷新期间返回也重新核对。离开页面只取消该读者，定向失效和刷新替换释放等待者。保留既有缓存时限、请求作用域和原版调用接口，不改后端。
- [x] 456-suite.log 八文件 457 项通过，另 2 项预期失败，核对 main 的 useSkills.paths.test.ts 第 600 和 875 行已有 it.fails。覆盖刷新失败、替换、定向清理、独立读者取消、跨智能体、读取先发后发两种次序、主聊天及原版。456-static.log 三个变更文件 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [x] 456-sample.html.txt 在 Chrome 隔离模拟 HTTP。桌面刷新中保留四个内置指令和 /goal，刷新后加入 /fresh，已停用的 /retired 和非 console 渠道的 /hidden 不出现。390px 暗色刷新前后保持 /clear 选中，Tab 仅补全。F4 仅用于样本释放刷新结果。未实际安装技能、执行命令或改变业务数据。临时页面已清理。
- [ ] 真实非空目录和插件模式尚待验证。本次仅为局部评审，FC31 暂停，T08 开放。

## 457. 只读执行查看器末页提示

- [x] artifacts/acceptance/conversation/457-red.log 复现指定执行未命中且已无更早页时仍提示加载更早历史。七种语言及组件回退文案只描述当前窗口，分页操作由已有导航提供。保留指定执行过滤、刷新和键盘焦点恢复。
- [x] 457-sample.html.txt 合成两页数据，Chrome 桌面亮色与 390px 暗色前后截图对照。末页无错误引导和其他执行正文，焦点返回刷新历史，窄屏页面宽度及滚动宽度均为 390px。临时页面已清理。
- [x] 457-suite.log 定向 16 文件 433 项通过。457-static.log 组件与测试 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过，七种语言 JSON 解析通过。
- [ ] 457-local.json 本机缺真实子智能体、收件箱轨迹与非空技能目录，合成结果不可替代实机验收。媒体文件名与下载入口仍按原样保留，待确认展示取舍。FC31 暂停，T08 开放。

## 458. 第三方工具结果与耗时

- [x] 核实 Codex adapter、Qoder event_mapper、ToolStream 与持久历史两条转换路径。外层 completed 会覆盖失败的显示。artifacts/acceptance/conversation/458-red2.log 修正测试定位后 4 项复现，458-history-red.log 追加和导入历史两种丢失路径均复现。
- [x] 共享工具状态识别明确的 is_error 和 provider_type 对应失败、拒绝和中断。终态工具的有效服务端毫秒值优先，保留观察计时回退，不影响总耗时。带第三方来源的历史缺少结果证据时显示待确认，不检查输出文本。设计登记 B14，未改后端。
- [x] Chrome 合成样本 458-sample.html.txt、458-history.html.txt 前后对比。桌面展开后 Codex 失败显示 1.7 s，整轮 7.0 s，390px 暗色 Qoder 拒绝显示执行失败及已观察 2.3 s。两种视口下历史缺少结果时折叠和展开均显示待确认，原始输出及回答可读。临时页面已清理。
- [x] 458-history-suite.log 19 文件 539 项通过，458-history-static.log 三个文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未发真实工具调用，无法恢复已丢失的历史状态和时间。真实插件、设备与轨迹等整体验收仍未完成。FC31 继续暂停，T08 开放。

## 459. 主聊天旧卡片状态与工具名归属

- [x] 核对 adaptCardForV1 的 deriveToolStatus 和新版 ConversationToolRenderer。artifacts/acceptance/conversation/459-red.log 复现 7 项，包含消息送达后失败或中断、结果待确认及同一调用 ID 出现工具名冲突。
- [x] 仅为旧卡片调整展示副本中的失败和取消状态，无法表达的未知结果和无回执的明确失败或取消回退原始详情。新版注册仍读取独立的原始副本。工具名冲突在投影层拆分，不向两类插件或只读快照传递错配数据。保留同名配对和结果未提供名字时的原有匹配。
- [x] 459-sample.html.txt 使用模拟注册卡片、真实 V1 适配器和新版主聊天组件，未连接真实工具。Chrome 桌面前后对照，失败时旧卡片由已完成变为执行失败。390px 暗色冲突样本保持一组折叠，展开后 lookup 工具输入待确认，other 工具输出失败，原始输出独立可查。页面与视口均宽 390px，临时页面已清理。
- [x] 初次静态检查发现展示副本缺少索引类型，已使用 HistoryRecord 的消息类型。459-conflict-static.log 四文件 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。459-conflict.log 20 文件 557 项通过。
- [ ] FC22 真实安装组合仍待验收。无法约束插件自定义文案或从缺字段历史恢复结果。未改原版或后端。FC31 暂停，T08 开放。

## 460. FC07、FC08 历史召回与长文本选择冲突

- [x] artifacts/acceptance/conversation/460-red.log 修复前 3 项失败。按 ↑ 发起异步历史读取后打开长文本对话框或禁用编辑器，迟到的历史会替换原草稿。选择文本时还会破坏原选区。
- [x] 新版 ConversationComposer 在保留长文本选区前或输入区禁用时取消在途召回，阻止后台启动召回及延期设置光标。保留已完成的历史导航状态。回归覆盖按原选区插入、作为附件、取消、禁用与恢复后的再次翻查。未改变提交、草稿持久化或跨版本边界。
- [x] 460-sample.html.txt 用 Chrome 实际按 ↑ 和 F4 触发合成剪贴板事件及迟到结果。桌面选择附件、390px 暗色取消，修复前均显示过期记录，修复后保留原草稿。窄屏再次翻查后选择粘贴为文本，10001 字加 6 字原稿为 10007 字，焦点在编辑器，页面宽度 390px。未使用系统剪贴板、上传或发送，临时页面已清理。
- [x] 460-suite.log 四文件 169 项通过，460-static.log 两文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未验证真实 IME、Safari、操作系统拖放或设备权限。本次合成样本不替代这些验收。FC31 暂停，T08 开放。

## 461. FC07 自动折行与历史导航

- [x] artifacts/acceptance/conversation/461-red.log 复现只看换行符时，单段多行草稿中按 ↑ 直接进入历史。新版编辑器使用折叠光标与首末段落的实际位置判断上下方是否还有可编辑行。沿用显式换行、选区、候选菜单和输入法拦截，缺少光标几何信息时仍按已有逻辑判断。
- [x] 461-sample.html.txt Chrome 合成历史与真实键盘操作，桌面两行、390px 暗色三行，修复前从结尾按一次 ↑ 均替换正文。修复后分别第 2、3 次 ↑ 进入历史，↓ 恢复原文。
- [x] 461-long.html.txt 窄屏 248 字历史，编辑区域高 128px，内容高 287px。浏览器组合键未可靠定位到开头，改用普通方向键和实际滚动位置核对。连续 ↑ 七次进入中间行后，↓ 七次仍保留历史，滚动至末行，再按 ↓ 恢复原稿。临时页面已清理。
- [x] 461-suite.log 输入区、历史召回、指令触发及新版主页面四文件 170 项通过。461-static.log 三文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] Safari、真实 IME 及不可测量光标位置的设备尚未验证。FC31 继续暂停，T08 开放。

## 462. T01 逐项核对与 T08 原版联合回归

- [x] main 与 HEAD 均为 3585145b0。§455 后 20 个文件内容变化。artifacts/acceptance/conversation/462-joint.json 主回归 135 文件 2728 项，462-legacy.json 补跑 137 文件 1882 项，均通过。两组文件无交集，逐项核对 4610 条断言结果，没有跳过。两份 \*-verified.json、462-combined.json 记录集合及校验结果。681 份文件哈希复核一致，覆盖全部 326 份非 artifacts 工作树变更。日志有测试环境提示及故障模拟，未将其描述为无警告。未运行全仓测试。
- [x] 原版 pages/Chat 91 文件 1435 项、components/Chat 37 文件 604 项、plugins 35 文件 470 项。核对 main 文件名无遗漏，已覆盖第 12 节列明的十份回归文件。新版 ChatNext、conversation、conversation-host、Inbox 各目录当前测试也均在结果中。工作树哈希核对不等于逐文件代码评审。
- [x] T01 身份与隔离。domain/history.ts 的 historyIdentity 使用可靠位置或服务器 ID，readHistoryRecords 为无身份项生成局部键，作用域独立包含 agentId 和 chatId。historyWindow.test.ts 相同文本、不同会话身份，liveProjection.test.ts 不同智能体及片段覆盖，submissionSettings.test.ts 同运行会话不同 chat 拦截，均通过。
- [x] T01 窗口。transport/history.ts 仅暴露 readPage。runtime/historyWindow.ts 按视图实例独立持有最多三页和游标。historyWindow.test.ts 验证相邻、断片补齐、淘汰重建、拒绝快照变化与无效较新页。liveProjection.test.ts 验证不以局部页确认完整回答。当前窗口保存领域记录引用，未实现跨窗口共享实体池，依照设计第 7 节在出现实际共享需求时再扩展。
- [x] T01 失败与展示。ConversationRoute.test.tsx 验证缺失会话 404 后重试，historyWindow.test.ts 验证保留已读内容、取消和迟到结果，ExecutionViewer.test.tsx 的 future 负载展开后保留字段，更新时保持展开。通过的是前端行为，未证明历史 GET 在后端不写入。
- [x] 架构文档补入 B07，包含旧数据迁移和追加回执处理。功能附表 §462 和 462-fc.json 关联 242 项不同用例，当前矩阵仍为 16 项通过、14 项需验证。
- [ ] 两版真实恢复、只读真实轨迹、插件安装组合、输入设备、长对话和工作区完整评审未据此关闭。FC31 暂停，首次默认 next 门槛未达。未改产品代码和后端。

## 463. 长对话滚动与键盘返回（2026-12-16）

- [x] 463-sample.html.txt 为合成数据，18 轮 108 条历史和模拟恢复流。修复前桌面 Enter 返回最新时活动元素退回 BODY。ConversationViewport 现在让加载中的按钮保留焦点并阻止重复点击，按钮移除且未转焦时将焦点落到末条消息，避免额外滚动。最新消息不进入 Tab 顺序。
- [x] Chrome 桌面和 390 CSS px 暗色窄屏复验。通过固定标题控件触发追加，展开摘要位置分别保持 y=515.23 和 416.58，未检测到横向溢出。Enter 后均聚焦 SECTION，距底误差小于 1 px。卸载各观察到一次中止、一次流取消、零写入。
- [x] 463-before.log 两项新增测试修复前失败。463-suite.log 三进程首次 284/285，ChatNext 首个快捷提示用例等待输入框超时。未改测试超时，463-recheck.log 两进程相同六文件 285/285，超时原因未确认。463-static.log 作用域 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 真实网络恢复、触屏、跨浏览器仍待验证。媒体下载行未改。FC31 暂停，T08 保持开放。

## 464. T06 放弃跟踪确认失效与双向切换（2026-12-16）

- [x] 464-red.log 三项回归先失败。确认框打开后收到历史终态，宿主仍冻结。没有 React 重渲染时，弹窗确认或末次 idle 核对过程中已有确定结果仍返回 ready。
- [x] ConversationVersionHost 在放弃核对期间持续观察当前页面资格，失效时中止本次检查并销毁确认框。prepareVersionSwitch 在确认后、最后一次状态核对后重新验证未决状态，避免过期确认变成普通切换。普通切换、仍然未知且明确确认的路径保留。
- [x] ChatNext 受控传输丢失响应头后，在弹窗内通过匹配请求身份确认 accepted/settled，保留输入框，无停止、重发或恢复。Chrome 合成宿主样例 464-sample.html.txt，F4 模拟历史终态后弹窗关闭，焦点返回切换按钮，状态读取一次，解除冻结，页面保留 next，主动再次点击才进入 legacy。未写入真实对话。
- [x] ConversationVersionHost.test.tsx 增加双向 StorageEvent 模拟与实际活动锁验证，prepare、create、submit、steer、stop、resume、upload 分别阻断，两方向均保持原页面实例和导航版本，全部释放后主动切换只核对一次。已有测试覆盖来源变化、重复点击、挂载失败和偏好保存失败。prepareVersionSwitch.test.ts 覆盖输入变化、拒绝、失效和冻结。原版上传与新版运行、插件提交及延迟恢复用例同批运行。
- [x] 464-final.log 六文件 331/331。464-final-static.log 五文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。Vitest 输出含 jsdom 伪元素样式限制，未据此判断视觉。
- [ ] 真实断网恢复、真实多标签页联动、原版附件移除不确定性与未决状态的全部来源仍需区分验证。未更改产品首次选择、媒体下载行或后端，FC31 暂停，T08 开放。

## 465. T02 只读快照错误详情与交互验证（2026-12-16）

- [x] 465-red.log 复现错误轨迹没有事件时无法复制。InboxExecutionViewer 只传递已验证的非空错误文本。ReadOnlyExecutionContent 复制当前记录并在末尾附上原始诊断，只有错误也可复制，空白错误归入空态。反馈同时匹配记录和诊断。读取失败提示、按钮和计时装饰不计入复制。长详情使用 ToolSection，溢出时提供有名称的滚动区和键盘焦点。
- [x] Chrome 桌面及 390 CSS px 暗色合成数据 465-sample.html.txt。修复前截图中仅含诊断时复制禁用。修复后启用，展开并 Tab 进入诊断，End 键滚动到第 40 条，内容高度 858、可视高度 160、滚动位置约 697.78，页面横向溢出 0。未改写系统剪贴板，复制内容由模拟剪贴板断言。
- [x] 465-suite.log 首次复跑新增用例缺测试语言资源，显示键名。为该测试接入中文资源后 465-final.log 16 文件 465/465，涉及收件箱、共享查看器和主时间线。465-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] 核对 SubagentHistoryPreview 先解析持久 chatId 与返回 owner，ReadOnlyConversationViewer 仅构造历史窗口，按 turnId 过滤或标记会话级降级。InboxExecutionViewer 仅读取 agentId 与 runId 对应的快照。ExecutionViewer.test.tsx 本轮覆盖分页、切换目标和迟到结果、同 ID 跨来源隔离、操作权限及刷新失败保留内容。保留 B07 的服务端读取限制。
- [x] 同组测试覆盖流式更新与前插时保持展开、计时器卸载、折叠显示整轮与工具耗时、普通文字无耗时。§463 已验证展开锚点。再次核对仓库 computer-use 的 approval.render、host.fetch 和 qwenpaw-openui 的 codeBlock、submit、requestPayload 注册。两个入口不依赖 @agentscope-ai/chat 私有 Context，含交互能力，未作为只读组件加载。快照使用 §422 的显式注册。
- [ ] 真实轨迹、真实插件安装组合和触摸设备仍待验。媒体下载行未修改，FC31 暂停，T08 开放。

## 466. T03 恢复后的状态核对与创建身份校验（2026-12-16）

- [x] 466-red.log 六项反例。初始状态为 running 的恢复流正常结束后没有复查，导致上下文命令持续禁用。命令准入时发现运行中后手动刷新也未重新请求状态。更早的异步状态成功或异常可覆盖发送前核对。466-check.log 复验六项通过。
- [x] 恢复流返回明确终态且未观察到空闲时单独复查，历史读取不等待本次状态。断开且观察仍为 running 时手动刷新可核对。发送前的状态请求撤销更早的后台读取，失败将观察改为 unknown，不沿用旧 idle。后续明确空闲才清除 busy。既有 unknown 和 unresolved 门禁保留。
- [x] Chrome 合成 466-sample.html.txt，运行中压缩禁用，F4 模拟终态并核对 idle 后压缩和新对话可用。另一次模拟查询断网出现状态未确认提示，命令禁用，手动刷新确认空闲后恢复。分别核对 2、3 次，两组各恢复 1 次、写入 0 次。未真实执行压缩或新建。
- [x] 466-id-red.log 十一项反例。创建和路由解析校验非空白字符串 chat.id、session_id 及字符串 user_id、channel，解析同时要求非空白 agent_id。分叉不得返回原 chat.id。未强制 session_id 唯一，未据其猜测持久 ID。创建响应异常时保留草稿、不查状态、不发送、不自动重新创建；路由失败允许重试，分叉结果不明避免重复 POST。
- [x] 核对 activation.submit 先等待 draft.ensure 再建立 runtime。executionTransport 发送使用执行元组、状态与停止使用持久 ID。conversation.test.ts 和 liveProjection.test.ts 覆盖未知回执、重复终态、序列去重、回放未达边界与过期连接、未确认消息保留。466-suite.log 30 文件 503/503，加入身份用例后 466-final.log 30 文件 514/514。466-final-static.log 首次格式检查提示新增测试的链式调用换行，二次格式化后 466-check-static.log 十文件 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未证明真实后端断网恢复及所有命令调用路径，未放宽 R2，更未将 idle 视为某次请求成功。未改后端或媒体下载行，FC31 暂停，T08 开放。

## 467. T04 回执到达期间保留引用编辑与输入法选词（2026-12-16）

- [x] 467-red.log 五条反例。发送后打开引用修改，尚未保存时回执会清空编辑器并卸载弹窗。被拒绝后外部写入仍可覆盖待编辑内容。输入法选词开始但尚无正文变更时也可能过早清空。
- [x] ReferenceNode 上报编辑生命周期，保存和删除先完成 Lexical 事务。ConversationComposer 将清理绑定到已提交修订号，弹窗或选词结束后才重新判断。期间拒绝插件写入、提交和附件拖入，撤销待处理的历史召回。ActiveConversation 复用附件编辑切换拦截。发送后消息继续走 ConversationReferences 只读预览，不提供编辑或删除。
- [x] Chrome 467-sample.html.txt 独立输入区合成样例。改前模拟确认后弹窗消失且草稿为空。改后桌面输入 b.ts，F4 模拟原 a.ts 回执，弹窗保留 b.ts 与焦点，保存后草稿引用 b.ts，已提交仅一次 a.ts。390 CSS px 暗色弹窗四个操作完整可见，取消后清空已接受且未变的旧草稿，焦点回编辑器。未写真实文件或发送真实消息。
- [x] 467-check.log 五项复验通过。467-suite.log 14 文件 358 项通过，467-static.log 出现一条 Hook 依赖警告。调整回调依赖并在 ChatNext 插件验收中增加打开引用期间禁止提交、关闭后允许提交的检查。467-final.log 14 文件 358/358，含撤销重做、附件按提交 ID 结算和保留后来添加的附件。467-final-static.log 五文件 ESLint 无警告、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 输入法用例为合成 composition 事件，不替代原生 IME、Safari 或真实触屏。未改未知回执的既有发送限制、媒体下载行或后端，FC31 暂停，T08 开放。

## 468. 消息引用预览取消、重试与提示

- [x] 原先查询目录时按钮失焦，切换引用后旧响应还能打开抽屉。改用可聚焦的忙碌状态并防重复请求。焦点、指针或点击移出、Escape、来源改变和卸载时取消待处理查询。失败提示与正文分行，复用错误色和次级字号。
- [x] Chrome 合成只读消息 468-sample.html.txt。1440 切换引用后旧请求取消且迟到响应未打开抽屉。768 浅色及 390 暗色首次模拟 404 后回车重试成功，关闭恢复原按钮焦点。三种宽度复查分行提示，无页面横向溢出。
- [x] artifacts/acceptance/conversation/468-red.log、468-check.log 记录四项先失败后通过，增加虚拟点击后 468-suite.log 20 文件 586 项通过，468-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。最后仅样式调整，复查格式及差异，468-final.log 查看器 140 项通过。
- [ ] INCOMPLETE。截图仅会话内查看，未持久化，未验证真实路由和移动设备。媒体下载行未改，FC31 暂停，T08 未关闭。

## 469. T07 插件消费与主题偏好核对

核对仓库 plugins 目录中 14 个声明前端入口的 manifest、可用产物和源码，以 console/src/plugins/hostSdk/install.ts 为公开入口基准。7 个入口文件存在，7 个缺失。以下“未找到”仅指库内未找到直接注册者，不推断第三方安装情况。测试探针不计为真实插件。

| 扩展                                      | 注册者、宿主消费与依赖                                                                                                                                                                                                   | 验收边界                                                                                                                              |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| FC04、09、28 建议、触发、前缀、读写、模型 | 未找到直接注册者。公开 sender、composer 由 useCommandTrigger、useComposerTriggers、ActiveConversation 和受控编辑器消费                                                                                                   | §131、196、205、454、467，真实自定义模式仍待验证。Codex 和 Qoder 注册 harness，不能当成 sender 注册样本                               |
| FC14 审批                                 | computer-use/frontend/src/index.tsx 使用公开 chat.approval.render，另依赖 host.React、antd、图标和审批请求                                                                                                               | §445 实际产物加模拟审批。插件自行请求的权限和真实决定未验，不向只读视图分发审批入口                                                   |
| FC19、22 代码块、程序化发送、请求转换     | qwenpaw-openui/frontend/src/index.tsx、actions.ts 使用公开 chat.codeBlock、submit、requestPayload.add、disposeAll 及 host.openExternalLink                                                                               | §445 源码组合通过。缺 dist/index.js，不能证明安装启动                                                                                 |
| FC19、22 工具                             | cloudpaw/ui/src/index.ts 通过旧 registerToolRender 注册 proposal_choice、manage_prd、a2a_call。ConversationToolRenderer 提供分离的 data.content。未找到公开 renderSnapshot 的库内直接注册者                              | 交互卡只在主聊天具有控制归属时挂载。只读由 ReadOnlyToolSnapshot 清空 ToolCallControlContext 并复制输入输出。旧插件独立 DOM 行为见下文 |
| FC20、22 消息操作、前后插槽、卡片         | 未找到库内直接注册者。ConversationMessagePlugins、ConversationRequestCards 适配公开 actions、requestActions、cards、request/response。旧卡片仅提供约定的输入上下文                                                       | 不提供完整 AgentScope 私有上下文。ConversationChrome.test.tsx 覆盖排序、失败回退、失效动作和隔离副本                                  |
| FC24、25 页头、欢迎、主题、控件           | 未找到直接使用公开接口的库内插件。ConversationChrome、ConversationWelcome、ConversationComposerControl、ConsoleApp 的 installThemeTokenSync 消费公开注册。CloudPaw 修改旧 Chat/OptionsPanel/defaultConfig.configProvider | 私有补丁无法保证作用于新版，迁移应使用公开 welcome 与 theme 接口。无 ui-suites 依赖                                                   |
| T02 只读复用                              | 主聊之外的查看器仅开放快照扩展。未找到实际快照注册者                                                                                                                                                                     | 宿主不传命令不等于隔离插件脚本。真实轨迹和安装组合待验                                                                                |

- [x] 新增 ConversationVersionHost.test.tsx 联合场景，真实 ThemeProvider 关闭远端同步，模拟 idle 的页面切换。深色下从原版切至新版后插件覆盖仍有效，切亮色后卸载覆盖恢复原值，qwenpaw-theme 与 qwenpaw_conversation_version 分别保留。469-suite.log 21 文件 283 项通过，含故意抛错的回退测试。469-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] CloudPaw 0.0.4 manifest 声明最高 2.1.0。源码 initA2AStreamInterceptor 监听 document.body 并每 500 ms 扫描 A2A_STREAM_START，未限定主聊天，入口产物也含该标记。若加载该插件，历史或只读内容可能触发额外 SSE 和 DOM 替换。属于源码风险，未声称当前安装可加载或实际复现。应由插件限制订阅到活动主聊天并随卸载清理，宿主不改写消息规避。未改插件或后端。
- [ ] T07 实装组合、真实只读链路和 T08 仍开放，FC31 暂停。未修改媒体下载行。

## 470. T02 / T07 只读快照禁止回落到原版工具控制

- [x] 470-red.log 三项失败。使用共享 hook 的合成快照在 chat 和 inbox-run 下传入旧会话 ID 时均能发起原版状态查询，直接渲染 OffloadBanner 也能显示控制面板。原先 undefined 意味着采用原版全局会话，清除父级 owner 不足以关闭控制。
- [x] ToolCallControlContext 保留 undefined 对应原版，增加 null 明确禁用。ReadOnlyToolSnapshot 和缺少控制归属的新版时间线明确传 null。禁用时 useToolCallSessionId 返回空值，useToolCallControl 屏蔽调用 ID、轮询和结束查询，managed 为假。OffloadBanner 在启动定时器和挂载操作前退出。
- [x] artifacts/acceptance/conversation/470-suite.log 工具卡、主聊天、查看器和插件共 43 文件 937 项通过。补加控制归属撤销时延迟返回 offloaded 的回归，模拟 30 秒后无后台任务注册。470-transition.log 四文件 107 项通过，与前一组有重合。470-static.log 新测试格式告警修复后，470-final-static.log 十文件 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 测试使用合成插件和模拟 API。未操作实际后台任务，未验证真实子智能体与收件箱轨迹。此修复只约束宿主共享组件，不拦截第三方自行发起的网络请求，§469 的 CloudPaw 风险仍在。T08 开放，FC31 暂停。

## 471. FC20 / FC24 消息操作展开状态与时间对齐

- [x] 471-red.log 两项反例。390 CSS px Chrome 模拟触屏复现展开后移除最后一个动作，再恢复时旧菜单自动展开，点时间误收起。助手侧隐藏时间占据左边空间，“更多”起点约 71 px，正文起点 16 px。
- [x] ConversationTimeline 将时间纳入同一操作区，支持外部无 pointerdown 的点击收起。只在展开时观察直接子项，移除最后一项后重置，关闭或卸载清理。触屏助手时间置于按钮之后，“更多”与正文左侧对齐。沿用只剩时间时可读的规则。
- [x] artifacts/acceptance/conversation/471-sample.html.txt 合成时间线，未使用真实会话。390 模拟触屏操作入口左边 16 px，点击时间保持展开，恢复插件后时间和复制同时收起。768 暗色 Enter 展开、Escape 收起且焦点保留。1440 桌面 Tab 切到回复复制，回复时间可见，用户操作隐藏。三种宽度均无横向溢出，截图在会话内核对，未落盘。临时入口已移除。
- [x] 471-suite.log 六文件 330 项通过，471-static.log ESLint、Prettier、git diff --check 与应用 tsc --noEmit 通过。
- [ ] 未验证真实触屏或混合设备，不代替完整页面验收。媒体下载行未动，FC31 暂停，T08 仍开放。

## 472. FC20 / FC27 分叉查询取消与发送前归属核对

- [x] 对照本地 main 与 HEAD 同为 3585145b，暂存区为空，未提交工作区含新增文件。本次仅检查分叉、复制与请求边界。472-red.log 七项失败，包含能力检查已通过但 POST 前原访问失效时仍会创建分叉。移除操作时未中止查询，字符串 false 等非布尔返回也可能放行。异常值为测试构造，未发现服务端实际返回此类值。
- [x] ConversationTimeline 将按钮取消信号经 activation 传至 creation 和 chatApi.forkCapability，单个操作撤销不影响并行检查，退出访问则撤销本次所有检查。只接受 can_fork 严格为 true，POST 前重新确认归属。已发出的写入仍跟踪到结算，失败不自动重发。未更改原版三参数调用与后端。
- [x] 472-check.log 定点 8 项通过。补充同 runtimeSessionId 不同 chatId 的反例，拒绝兄弟会话，核对正确请求中的 agent、chat、turn 和取消信号。复制以捕获的会话、轮次或可靠消息身份查询，跨页核对快照，明确失败不复制不完整内容。结合 FC20、FC27 既有真实分叉与复制记录，核销 T05 作用目标子项。
- [x] artifacts/acceptance/conversation/472-suite.log 新旧主聊天、API、请求层与运行时 10 文件 444 项通过，472-identity.log 复制历史、创建与运行时 3 文件 52 项通过，部分重叠。472-static.log 八文件 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 本次使用模拟接口，未创建真实分叉。未实测旧浏览器的 AbortSignal.any 支持。全工作区评审仍为 INCOMPLETE，T08 开放，FC31 暂停。

## 473. T03 / T06 同步通知下的创建与执行准入

- [x] artifacts/acceptance/conversation/473-red.log 六项失败。gate.begin 和草稿发布都可能同步调用订阅者，旧代码在通知后才登记创建请求，导致重复创建或关闭后仍调用传输。分叉也有同类重入窗口。分叉查询另在移除 AbortSignal.any 的测试环境下失败。
- [x] creation.ts 在通知前共享同一个创建 Promise，保持同步发起请求，通知中关闭则阻止写入。分叉先占用创建状态再申请许可，查询改用独立控制器并在结束时移除两个取消监听。473-check.log 25 项通过，追加切换冻结与释放后的恢复用例，473-suite.log 9 文件 275 项通过。
- [x] 473-exec-red.log 六项失败。同步通知中再次发送、停止或恢复可重复进入，准备时停止仍会调用准备器，idle 通知时取消仍能调用发送函数，离开后可能启动恢复。execution.ts 在申请许可的同步区间拒绝重复进入，返回时复查访问状态，发布通知后检查取消信号。473-exec-check.log 39 项通过。
- [x] 473-final.log 主聊天、创建、执行、追加、审批、版本门禁与 API 12 文件 335 项通过，包含前述定向文件。473-final-static.log 本次四文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 反例为合成订阅者与模拟传输，验证了传输函数的调用边界，未断言生产出现重复写入或执行真实命令。未实测旧版浏览器，插件独立审批 fetch 路径仍可能使用 AbortSignal.any。T08 完整评审未结束，FC31 暂停。

## 474. FC14 / FC17 审批决定与追加回执的归属

- [x] 只读核对 src/qwenpaw/app/chats/api.py 和 steer_store.py。当前追加接口以布尔值返回 can_steer，接收、应用、失败回执分别使用 accepted、applied、failed 与正整数修订号。没有变更后端。
- [x] 474-red.log 14 个反例。此前同步通知期间可重复提交审批，冲突报告或页面关闭后仍可能调用提交函数。审批控制器现在先占用请求，再申请许可，通知后重新检查归属、有效期和关闭状态。未派发的冲突保留待核对，核对后可显式重新操作。
- [x] 追加指令要求明确允许、非空范围和轮次。查询与提交统一核对服务器回执状态和正整数修订号。无效回执保留未决记录，可靠回执到达后恢复。页面在通知期间关闭时不写入未派发的标记，也不清除后来访问写入的标记。
- [x] artifacts/acceptance/conversation/474-check.log 两文件 35 项通过，474-suite.log 13 文件 247 项通过，含主聊天、审批、插件 fetch、追加指令和运行时。474-static.log 本次四文件 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 反例采用模拟传输、异常响应与同步订阅者。未操作真实审批或发送消息，未认定真实服务出现异常返回。B08 与插件全局请求归属限制仍在，完整工作区评审及 T08 开放，FC31 暂停。

## 475. 短窗口长草稿与展开工具栏

- [x] Chrome 合成会话使用真实 ConversationRoute、ChatNext 与内存偏好，模拟接口，样本见 artifacts/acceptance/conversation/475-sample.html.txt。390×390 展开工具栏后长草稿将发送按钮推到 y379–415，底部被裁掉 25px。工具展开且没有附件、反馈和建议时允许编辑区收缩，保留操作区。触控短窗口给末条正文额外留出阅读空间。
- [x] 同场景鼠标发送按钮 y331–367，模拟触控 y323–367，末条正文和更多可见。320×459 触控发送按钮 y392–436。键盘能聚焦审批模式，Shift+Tab 从目录返回长名称模型。另查看 1440×900 浅色、768×900 暗色、390×844 浅色与横屏插件隐藏，未保存成对截图。
- [x] 475-suite.log 8 文件 242 项通过。两个 Less 文件 Prettier 与 git diff --check 通过。未修改媒体下载行为。
- [ ] 无真实移动端软键盘与 Safari 验收，极矮窗口正文空间仍有限。样本不含全局侧栏。完整本地评审与 T08 仍开放，FC31 暂停。

## 476. FC19、FC22 附件名称缺失时的回退

- [x] artifacts/acceptance/conversation/476-red.log 两项回归先失败。空白名称会遮住后续有效字段，非字符串名称可能显示为对象字符串。内置媒体与文件插件现在按各自原有优先级选第一个非空字符串，媒体也识别 fileName。内置展示无有效名称时继续按 §347 从原始地址取名。
- [x] 476-suite.log 三文件 227 项通过，包含音频失败后的下载建议名、图片和视频标签、普通文件路径与 Files 插件数据。476-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 本轮使用合成数据与 jsdom，未实测系统保存框，未改变下载行显隐。完整工作区评审及 T08 待完成，FC31 暂停。

## 477. T08 版本切换通知与接受许可时的本地状态

- [x] 对照 main 3585145b0 的原版回归入口与新版共用宿主。artifacts/acceptance/conversation/477-red.log 四个反例，涉及订阅异常、重新订阅、冻结通知中的取消和页面替换。通知按当次订阅逐个处理，跳过已离开的订阅，记录观察者异常并允许其他订阅继续。页面失效后不再读取旧草稿或弹出丢弃确认。
- [x] 477-late-red.log 双向复现最后一次本地读取后、宿主接受许可前，微任务更新草稿仍发生切换。宿主接收检查结果时同步复核归属、运行状态、丢弃确认的内容与文件修订号，不增加后端请求。若无法核对，保留原页面与偏好并释放许可。未增加跨版本交接。
- [x] 477-final.log 35 文件 829 项通过，包括第 12 节原版入口、新版主聊天、宿主、运行时与设置。477-check.log 六文件 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 回归采用 jsdom、受控异步状态和订阅者。无法排除最后一次后端空闲检查后外部客户端发起执行。真实跨页恢复与整份工作区评审仍开放，首次默认版本未变。FC31 暂停。

## 478. T08 跨会话恢复、离开时的流释放与未派发停止

- [x] artifacts/acceptance/conversation/478-red.log 八项失败，478-late-red.log 一项失败。提交或恢复等待响应头时离开，排队且尚未派发的停止不再请求后端。已发出的停止仍按原方式等待回执。连接建立通知触发页面销毁时直接取消未读响应体。
- [x] SSE 读取器负责释放取消后才交付的响应，并在事件回调取消时停止处理同一数据块内的剩余帧。后台任务共用该清理逻辑。限流、重连提示和用量发布期间若观察页面已失效，则不再转发给旧页面。
- [x] 模拟 A → B → A，两个 chatId 共享 runtimeSessionId 且历史消息 ID 相同。实际运行 activation、conversation、execution，传输与历史为替身。A 延迟返回的恢复响应被取消，B 只保留自己的内容，返回 A 使用新历史，未重发或调用停止。
- [x] 478-suite.log 新旧页面相关生命周期、宿主、运行时与传输共 33 文件 643 项通过。478-static.log 八文件 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 未以真实服务复现断线和跨页恢复，前端无法撤回已派发请求，也不能消除后端重放使用运行身份而非 chatId 的限制。T08 继续，FC31 暂停。

## 479. T08 只读查看器、收件箱原始媒体和工具状态

- [x] 本地范围与分项评审见 artifacts/acceptance/conversation/479-scope.json、479-review.md。327 个代码及文档文件中，56 个相对 §462 有变化。
- [x] 479-red.log 三项反例。收件箱按 DataBlock 的媒体类型恢复独立附件展示，保留不相关的结构化数据。共享工具状态判断识别 failed，外层投递完成不再掩盖失败。479-suite.log 22 文件 651 项通过，479-static.log 静态检查通过。
- [ ] 合成回归未覆盖原生解码和真实收件箱媒体。完整评审仍为 INCOMPLETE，T08 未关闭，FC31 暂停。

## 480. FC19、T08 收件箱媒体与长工具输出浏览器复验

- [x] 复用 localhost 5176，真实 InboxExecutionPreview、OsDrawer 和 InboxExecutionViewer，内存偏好与模拟请求，未访问真实收件箱。artifacts/acceptance/conversation/480-sample.html.txt 使用本地验收音视频。合成回复最初写 1 秒，留存样例订正为实测 0.5 秒。Chrome 1440×900、768×900、390×844 下视频 5 秒、音频 0.5 秒均 readyState 4，键盘 Space 实测进度分别到 5 与 0.5 秒。短音频原生控件显示 0:00 / 0:00。工具失败折叠与展开均标明失败。320×568 暗色损坏音频可重试，重试失败仍在重试入口，Escape 回到预览按钮。
- [x] 480-long.html.txt 合成 40 次调用、1000 行日志、40 行答案表格。修复前 DOM textContent 保留换行，innerText 合成单段。仅为内置工具输出段落保留换行，Markdown 强制换行同时生成 br 与换行符，已消除重复空行。390px End 可达第 999 行。最终暗色俄语 390、768、1440px 同时展开两项，innerText 分别为 1000 和 3 行，表格含表头 41 行，未发现内容区横向溢出。收起后答案保留，内部展开状态仍保留。
- [x] 480-suite.log 17 文件 518 项通过，480-static.log 应用 tsc --noEmit、定向 ESLint、Prettier、git diff --check 通过。两个临时入口已移出 console。
- [ ] 截图在浏览器工具中目视核对，未落盘。长日志展开单次双帧观测有数百毫秒延迟，未做可靠分布测量，不认定长复杂消息性能通过。真实收件箱数据、原生设备与 T08 整体验收仍开放，FC31 继续暂停。

## 481. FC19 内置工具长文本展开与保真

- [x] Chrome 本地 Vite、合成收件箱轨迹 40 次调用、首个工具 1000 行纯文本、正文表格 40 行。表格已渲染后重复开合，从点击到首个检测到末行 innerText 的动画帧再加一帧。相同样例 390×844 八次中位数 368 → 85 ms，1440×900 六次 343 → 83 ms。样例、原始数据及哈希见 artifacts/acceptance/conversation/481-sample.html.txt 与 481-chrome.json。临时入口已清理。
- [x] 仅在内置工具输出长文本块达到 4096 字符且字符及行首符合保守纯文本规则时直接渲染。保留原文、字体、换行和滚动区域，其他块沿用现有 Markdown 和附件展示。没有改插件协议、历史或首屏路径。窄屏核对 End 到第 999 行，工具输出 scrollWidth 与 clientWidth 同为 321，桌面均为 651。表格含标题 41 行。
- [x] 481-red.log 混合输出反例，481-try.log 定向通过，481-suite.log 22 文件 630 项通过，覆盖列表、链接、代码、表格、音频、插件和收件箱。481-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 此为本地热渲染的交互样本。含 Markdown、复杂标点、持续变更的日志仍需单独验证。未以该结果关闭整个 FC19 或 T08，FC31 暂停。

## 482. 联合回归与终端局部恢复

- [x] 修复前 482-joint-suite.log 294 文件 4872 项通过。482-red.log 复现终端异步加载失败使聊天页卸载。面板和视图分别处理失败与重试，保留聊天输入和现有标签页。
- [x] 修复后 482-post.log 19 文件 447 项通过。482-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。范围和方法见 artifacts/acceptance/conversation/482-review.md。
- [ ] 真实终端网络故障、回退界面视觉与完整 T08 仍待验收。媒体常驻下载行未更改。FC31 继续暂停。

## 483. FC15 终端收起意图和列表恢复

- [x] 483-red.log 三项失败。新建完成回调重新打开已收起的面板，列表成功后遗留错误，以及手动新建成功后旧请求错误覆盖当前状态。共用自动与手动新建逻辑，完成只更新标签。列表轮询避免重叠，成功和失败均核对操作版本与取消信号。刷新成功只消除列表错误，操作失败可单独关闭。
- [x] artifacts/acceptance/conversation/483-post.log 19 文件 450 项通过，包含收起再打开后选中新建标签、没有重复创建、关闭失败刷新后仍可见及手动关闭提示。483-static.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 使用模拟终端 API 与 jsdom。未连接真实终端或验证真机视觉，FC15 和 T08 保持开放。媒体下载行不变，FC31 保持暂停。

## 484. FC12 其他后端模型写入结果未确认时保护联动字段

- [x] 推理强度与模型共同写入。保存响应丢失时按旧模型切换强度会再次写入旧模型。484-red.log 第一条反例为调用两次，未结束的测试模拟请求影响后续用例。重置每例读写模拟后，484-isolated.log 独立复现两项失败，包括同一智能体更换聊天后的可编辑状态。
- [x] 模型和强度在待核对时暂停编辑，保存入口同时检查未确认状态。保留打开弹窗和重新读取能力。核对失败继续禁用，成功后恢复服务端返回的模型与强度。未修改真实配置、后端或默认模型规则。
- [x] artifacts/acceptance/conversation/484-suite.log 7 文件 233 项通过，涵盖模型、Advisor、输入组件、页面和操作门禁。控件替换测试分布在各组件内。484-static.log ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 模拟请求与 jsdom 验证，未验真实双模型写入、原生下拉及本轮视觉。未确认状态沿用缓存智能体对象，跨整页重载以服务端重新读取为准。FC31 暂停，T08 仍开放。

## 485. FC12、FC24 弹窗内键盘重试与配置核对

- [x] Chrome 独立组件合成数据。390px 暗色与 1440px 浅色下模型保存响应丢失，按 Enter 核对再次失败时焦点均落到 BODY，窄屏核对成功后亦如此。修复共享 AgentModelDialog，在操作按钮即将禁用前暂时聚焦弹窗内容，用户未移焦时，失败返回重试按钮，成功移至第一个可用模型字段。Advisor 同时等待目录读取。
- [x] 两种视口复验，首次读取失败焦点为重试按钮，旧值 one/low 均禁用。对 button:focus 再按 Enter，恢复 two/high 且字段启用，焦点为智能体模型 SELECT。请求均为 PATCH GET GET。页面横向溢出 0，字段容器 scrollWidth 和 clientWidth 分别同为 316 和 383。截图目视核对长名称换行和焦点环，没有保存截图。保留 artifacts/acceptance/conversation/485-sample.html.txt，临时入口已清理，视口已还原。
- [x] 485-red.log 两个失败用例，485-check.log 34 项通过，涵盖用户主动移动到关闭按钮时不抢焦点。485-suite.log 7 文件 233 项通过。485-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 真实设备、真实后端模型配置及完整输入区视觉仍需独立验收。FC31 暂停，T08 开放。

## 486. FC19、FC24 收起执行过程后释放返回入口占用的高度

- [x] 复用 artifacts/acceptance/conversation/475-sample.html.txt，Chrome 合成聊天页 ?twotools&dark。390×678 时展开再收起，464px 的消息能放进 480px 高的容器，返回按钮自身占用 36px，导致 444px 可见区持续裁切时间、复制和分叉。486-red.log 回归先失败。ConversationViewport 同时检查移除按钮后能否容纳完整消息，仍保留 onLatest 历史读取入口，不改变阅读锚点或触发加载。
- [x] Chrome 同场景修复后展开为 444/682，收起为 480/480（clientHeight/scrollHeight），scrollTop 均为 0，分叉按钮底边 524.45，消息区底边 540.69。1440×722 浅色展开 481/666、收起 517/517。390×622 浅色实际溢出时收起后仍为 389/464，点击返回后 425/464，scrollTop 38.89。截图目视对照，未落盘。窄屏工具栏配合多行输入及横屏在修复前抽查，未发现页面水平溢出。临时入口已清理，视口已还原。
- [x] 486-suite.log 6 文件 304 项通过。486-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 桌面模拟视口未覆盖真机软键盘及触屏，真实长对话和完整 T08 仍开放。FC31 继续暂停。

## 487. FC19、FC24 真实对话窄屏回归与图表宽度

- [x] Chrome 390×844 真实本地受控验收会话。MODE_239_DONE 收起一条“执行过程 · 5”，展开后按顺序显示三次思考、进展及两次工具调用。历史未提供可靠耗时，仍不推算。Skills (2) 五轮十条，用户目录 Enter 定位首条 scrollTop 0，键盘返回后聚焦末条 SECTION，内容高 1083、可视 647、scrollTop 436.11。未提交新消息。自然打开已有历史仍受 B07 约束。
- [x] 前端富消息渲染验收（§242）真实页面，表格、公式、代码、Mermaid 和结束标记可见。320×622 时 250px 宽流程图带内边距占 286px，助手预览宽 235px，初始截断输出节点。共享组件保留原默认值，新版富文本在 600px 以内收紧横向留白，支持 calc-size 的浏览器允许适度缩小，保留大图独立滚动。
- [x] Chrome 修复后同场景，助手图预览 clientWidth/scrollWidth 为 235/235，两节点完整。用户气泡预览 167/211，Tab 从图表复制按钮进入，ArrowRight 后 scrollLeft 43.33，右侧输出可见。390px 用户/助手预览分别为 227/227 和 305/305，1440px 两图均保持原始 250px 宽。前后截图目视核对，未落盘，浏览器视口还原。487-check.log 6 文件 203 项通过，Prettier 与 git diff --check 通过。本轮只改两份 Less，未重跑应用类型检查。
- [ ] 不支持 calc-size 时保留原始宽度及局部滚动，未验其他浏览器和真机。五轮样本不覆盖超长对话、跨页或持续追加。T08 保持开放，FC31 暂停。

## 488. FC23、T06 后台任务从活动列表消失后的完成确认

- [x] 只读核对 src/qwenpaw/tool_calls/\_coordinator.py 的 \_finalize_completed、get、list_entries。任务标记 completed 后立即从活动列表移除，按 ID 可从完成缓存短暂读取（60 秒，最多 50 项）。routers/tool_calls.py 的 get_call 可读取此缓存。原前端只轮询活动列表，可能一直显示待核对并使切换状态保持 unknown。
- [x] 仅对当前对话已跟踪、有明确 started_at 且本次原始列表中消失的未完成项尝试一次 GET 详情。保留身份、工具名称、开始时间与取消信号校验，仅接受匹配的 completed。未确认项禁止取消，可手动核对，不逐次轮询详情。之后的空列表保留已经确认的终态和已打开输出。再次打开输出仍核对身份。未改后端。
- [x] 488-red.log 新增七项失败，488-post.log 5 文件 157 项通过，含字段冲突、手动恢复、停止观察后的迟到返回和最终输出。488-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 390px 暗色合成整页，首次详情 503，任务状态待核对、取消禁用。勾选显示已完成并按 Enter 核对，计数从 1 到 0，展开最终输出后再次核对仍保留。另一工具只显示未归属计数。样例 artifacts/acceptance/conversation/488-sample.html.txt，临时入口已清理。
- [ ] 完成缓存过期、无身份或未观测到的任务仍无法保证归属及终态。未在真实智能体执行后台任务，未实测真实任务完成后的版本切换。B09、T08 保持开放，FC31 暂停。

## 489. T06、FC23 新工具归属核对与版本切换

- [x] 489-red.log 两项回归。当前运行时保留已观察的工具 ID，记录每次成功查询开始时已知的 ID 数量。新增 ID 后，较早发起的空列表不能证明空闲。未核对时阻止切换，查询失败进入待确认，已有执行继续优先阻止切换。订阅切换状态的变化，任务终态到达时撤回过期的放弃跟踪提示。历史正文不等待后台请求。489-suite.log 11 文件 285 项通过，489-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 隔离样例。489-sample.html.txt 原版渲染字符串正文时 message.content.every 抛错，且未归属任务详情返回了错误结构。修正为内容块和相符的工具详情后使用 489-both.html.txt。首次任务列表待定时能阅读正文，切换被阻止。任务运行时阻止，详情 503 时可见待确认与显式放弃入口。按 Enter 手动核对完成后旧提示消失，再次主动切换，原版独立显示正文，内存偏好 legacy。489-idle.html.txt 去掉其他任务后的对照，两方向偏好 next → legacy → next，均有正文，拦截写入计数为零。临时入口已清理。
- [ ] B09 原版差异。489-both.html.txt 中同一 runtimeSessionId 另有一条不在当前聊天历史的 offloaded 调用。新版仅计为未归属，切回原版后原版列出 foreign 及取消入口，并阻止回到新版。没有触发取消。已请求原版业务接入点专项确认，尚未改动原版。真实后台任务与完整 T08 未验，FC31 维持暂停。

## 490. 新版审批列表移除与手动核对

- [x] 490-red.log 复现已离开待审批列表的卡片仍可提交。首次移除时锁定宿主与插件的决定入口，保留在途及未知结果，不推断已批准或已拒绝。重复空列表不打断手动核对。核对仍待处理时恢复操作，确认不可用时可关闭。七种语言区分列表移除和归属冲突。
- [x] 490-suite.log 定向 5 文件 137 项通过，覆盖审批组件、运行时、请求、语言与新版页面。490-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 仅模拟审批，未提交真实决定，未浏览器实测新增提示。B08 仍缺唯一对话标识。媒体常驻行待确认，FC31 暂停，T08 开放。

## 491. 审批核对失败后的键盘重试和窄屏展示

- [x] Chrome 合成样例 491-sample.html.txt。移除请求后按 Enter 核对，首次 503 未显示失败原因，焦点落到 BODY。491-red.log 记录回归失败。核对按钮在检查时保留焦点，阻止重复触发，终态原位转为关闭。修复后第一轮截图仍有重复 JSON 和按钮下沿被裁，复用 parseErrorDetail 提取字符串详情，焦点仍在核对按钮时只调整审批面板滚动。
- [x] Chrome 390px 暗色及 1440px 浅色。首次核对显示单份失败原因，焦点环及完整按钮可见。再次按 Enter 确认仍待处理后解除锁定。再次移除并核对为空后焦点停在关闭此审批。各三次模拟核对，拦截写入零，页面横向溢出零。窄屏第二次按键工具超时，检查页面已确认生效，未重发。临时入口已清除。
- [x] 491-final-suite.log 五文件 138 项通过，491-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未验证实际审批权限、跨设备或同根执行会话下真实聊天归属。B08 和 T08 保持开放，FC31 暂停。

## 492. FC19 已打开长对话内的富消息重复解析

- [x] React Markdown 的 ESM 导出不可直接监听（492-esm.log），改用 Vitest spy 模式保留真实解析。492-red.log 复现仅末条变化时前轮表格重复解析。仅对新版 Prose 按正文使用 React.memo，引用和代码插件继续订阅各自上下文。正文修订、插件状态变化、表单值、移除后回退均有回归证据。492-suite.log 六文件 348 项通过，492-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 本地开发服务，合成主聊天 ConversationTimeline 三轮表格共 180 行和代码。表格已显示后更新末条文字，从发起 React 更新到动画帧检测到末条新文字后再等一帧，各 20 次中位数，桌面 117 → 33 ms、窄屏 75.5 → 34 ms。两组各次完成后表格均为 180 行，目视对照窄屏最后一张表、代码、最新回复。492-sample.html.txt 与 492-chrome.json 已留存，临时入口已清理。
- [ ] 仅覆盖已挂载对话的局部刷新，不含实际后端流、持续扩大的同一张表或长日志、桌面保存。FC19 与 T08 仍开放。FC31 按要求暂停。

## 493. FC19、FC24 流式表格选区和末尾跟随

- [x] Chrome 合成 ConversationViewport + ConversationTimeline，八列 60 行，程序反向选中记录54 后逐行追加十行。390px 宽原选中单元格左边从 165 移到 445，仍被选中但已离开视口。修复后仅在原来可见、同一单元格被挤出且原选区仍匹配时调整表格内部横向滚动，scrollLeft 100 → 380，选中位置保持 (165,496)。原本不可见的选区不拉回。
- [x] 回到最新消息时 Chrome 仍保留选区，旧逻辑在随后追加时再次暂停。现保留选区，并只忽略主动跟随时已有的 Range。新选区继续暂停。窄屏 70 → 80 行距末尾 658.33 → 0.67 px（修复前后），桌面 1440px 选中后追加停在原纵向位置，主动返回后再追加距底 0.22 px。两次末尾检查选区文本仍为记录54。另修复富渲染替换时底部取整误差 1.11 px 及旧滚动事件早于尺寸回调，2 px 主动上滚仍可中止跟随。
- [x] 493-sample.html.txt、493-diagnostic.html.txt 保留本地合成样例，临时入口已移除。493-red.log、493-follow-red.log 复现问题。493-suite.log 发现零位置滚动被忽略，已限定非零底部。493-final-suite.log 中测试选取文本节点的子节点生成空选区，改成明确文字范围并断言。493-post.log 7 文件 362 项通过。493-final-static.log 应用 tsc --noEmit 通过，测试修订后 493-post-static.log 定向 ESLint、Prettier、git diff --check 通过。
- [ ] 未实测跨单元格选区、原生触摸或真实后端长流。FC19、T08 继续，FC31 暂停。

## 494. FC19、FC24 流式表格跨列选区

- [x] Chrome 合成样例 494-sample.html.txt。十一列的表格从 60 行逐行增长到 70 行，第 54 号数据的两个选中单元格原本从 x=165、249 被推到 x=445、529。按选择方向锚定仍在同一张表内的焦点单元格，原可见、更新后移出视口时才补偿。390px 正反向复测均保留 x=165、249 和 y=496，文字与方向不变。脚本模拟主动滚离选区后 scrollLeft 保持 567。1440px 桌面两个单元格全程可见，未触发补偿。临时入口已移除。
- [x] 494-red.log 两个方向复现，494-suite.log 七文件 365 项通过，494-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 选区由脚本设置，真实触控拖选、实际后端长流仍未验证。FC31 暂停，T08 开放。

## 495. FC24 短窗口输入区与工具操作

- [x] Chrome 新版路由合成目录，320×320 暗色俄语已有会话，目录缺少必要字段触发部分加载失败，提示换行。展开工具输入 /，上键选择末项。修复前页面滚动高度 351，发送按钮 y=293–329 被裁。高度不超过 360px 时收紧页内、输入区、建议与反馈间距，保留原按钮尺寸和内部滚动。修复后页面滚动高度 320，按钮 y=271–307。九行草稿保留，Tab 从模式定位模型，Enter 打开，关闭后焦点返回模型。
- [x] 640×356 中文浅色空态对照，两个欢迎入口、输入、附件、模型、审批、发送可见，九行草稿末行和 / 候选可读。320×320 中文已有会话，正常目录样例初稿误用带斜线的命令名，改成现有测试中的 goal 后重新核对，上键定位 /goal，Tab 补全保留编辑器焦点。未发送消息。495-sample.html.txt 含正常和异常目录，临时页面已清理。
- [x] 495-suite.log 九文件 249 项通过，495-static.log 两个 Less 文件编译、定向 Prettier 和 git diff --check 通过。仅样式变更，未重复应用类型检查。
- [ ] 本轮为受控视口尺寸及模拟接口，未验证真实 200% 缩放、软键盘和触摸设备。FC31 暂停，T08 继续。

## 496. FC10、FC24 附件失败与输入区的短窗口布局

- [x] Chrome 320×320 合成双附件、首项长文件名及模拟 503、九行草稿、工具展开。页面内容高度 399 → 320，发送按钮 y=350–386 → 271–307。短窗口下失败定位和列表共用一个滚动区，附件出现时给操作区留出空间，保留失败详情、重试、移除。首轮调整后 / 菜单关闭按钮顶端 y=-19，进一步压缩候选区后 y=10，向上选择 /goal 可见。
- [x] 复用错误详情解析和格式化，去掉可解析的上传错误 JSON 外壳，保留普通网络错误。496-red.log 两项反例，496-suite.log 11 文件 301 项通过，496-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过，496-css.log 两个 Less 文件编译及格式检查通过。
- [x] 496-sample.html.txt 设置合成文件输入。按键对照组未添加附件也使编辑器 scrollTop 从 155 变为 82，单独自动添加时保持 155，末行可见。试验性滚动样式已撤回。320×320 亮色和 390×844 暗色下定位失败后焦点在重试，Enter 恢复，两个附件均可移除，最后返回九行草稿。临时页面已移除。
- [ ] 未向真实服务上传或发送，未实测系统文件拖放和触屏软键盘。FC31 暂停，T08 继续。

## 497. 会话入口与附件本地标识兼容性

- [x] 修改前对照 331 个文件，497-files.txt 与 497-joint.json 的 295 个测试文件完全一致，4900 项通过。该轮仅为修改前基线。
- [x] 497-sample.html.txt 在 Chrome 隔离页模拟缺少 randomUUID。修复前已有会话与新对话在路由解析前抛错，497-red.log 两个新增用例复现。路由草稿、本地附件和插件附件复用既有 ID 生成函数，保留 chatId 与运行时 sessionId 的含义。
- [x] 修复后 Chrome 合成历史及空态均可打开，模拟双附件上传失败后按 Enter 重试、移除均可用，临时页已删除。497-post.log 10 个文件 258 项通过，497-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 未验证实际局域网设备，仍依赖 getRandomValues。未进行真实上传、发送或修复后全套复验。媒体文件名链接和下载入口仍维持现状。完整本地评审与 T08 未完成，FC31 继续暂停。

## 498. T04、T07 输入触发器与异常候选隔离

- [x] 498-red.log 复现插件优先级读取抛错导致输入区渲染失败。第一例影响后续注册清理，另用 498-candidate-red.log 独立确认一条候选标签抛错时正常项也消失。注册项的读取统一放入保护范围，候选按项读取公开字段，跳过故障项。保留原有顺序、作用域、取消机制和展示边界。
- [x] 498-suite.log 定向 12 文件 316 项通过。498-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] Chrome 498-sample.html.txt 使用合成插件、历史及技能。异常触发器与异常候选共存时，输入“请查看 #x”显示一项，Enter 后草稿为“请查看 阅读统计”。斜杠菜单显示 new、clear、compact、skills、goal、example，排除其他渠道的 hidden。上箭头和 Tab 补全 example，焦点仍在编辑器。已删除临时页。
- [ ] 只读查询 8004 上两个运行中的 QwenPaw 智能体，技能目录均为空。未改真实技能配置，非空跨智能体及实际插件组合仍待验证。FC31 暂停，T08 未完成，媒体操作未变。

## 499. T02、FC11 只读轨迹抽屉与主聊天语音快捷键

- [x] 对照 rc-drawer 组件和 Chrome 实际焦点，打开只读轨迹时焦点在外壳，内层才有 dialog 角色。旧逻辑只查祖先，Ctrl+Shift+M 误触发外部语音。499-red.log 记录真实 OsDrawer 外壳显式聚焦时反例。修复把外壳和 Tab 边界也纳入已有弹窗判断，保留抽屉外快捷键。定向覆盖空闲与录音中两种状态。
- [x] 499-sample.html.txt 使用实际 InboxExecutionPreview 和 ConversationSpeechInput，合成轨迹及模拟 SpeechRecognition，未访问真实麦克风。Chrome 修复前在抽屉内按两次，启动和停止分别计数 1 次。修复后抽屉内首次按键计数保持 0/0，Escape 后原入口恢复焦点，按键启动为 1/0。再打开抽屉按键保持 1/0，退出后按键停止为 1/1。临时页面已移除。
- [x] 499-suite.log 定向 21 文件 664 项通过，499-static.log ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 8004 只读核对三个启用智能体，普通会话列表共 34 条，归档查询 0 条，无 source=subagent。非社区推送来源查询 0 条。实际子智能体、收件箱样本和真实设备录音仍待验收，FC31 暂停，T08 继续。

## 500. T06、FC16 创建后接续与版本切换提示

- [x] 500-red.log 的 /chat?agent=A 与 /chat/new?agent=A 创建后丢失参数，多发一次 resolve。仅已有会话使用归属解析提示，创建后沿用原 activation。普通草稿、两个带参数入口均检查不重挂载，分叉仍独立解析。
- [x] Chrome 500-sample.html.txt 实际页面、模拟创建和可控流。创建 1 次、解析 0、发送 1 次，session_id 为 sample-session，与 chat.id fixture 分离。执行中切换拦截，流未取消；模拟完成后发起切换再取消，保留草稿。发现终态仍显示运行中提示。500-blocker-red.log 两个方向复现，改为仅在本地运行条件解除后清除本地提示，服务端单独拒绝不清除，不自动切换。
- [x] Chrome 复验执行中正常提示，完成后自动消失，空闲双向切换成功。500-reload-sample.html.txt 使用独立标签页 sessionStorage 模拟持久偏好，原版与新版分别刷新后均沿用选择，显示同一历史样例，两次刷新均无创建或发送。原版初次等待偏好文本超时，重新读取确认已写入且刷新成功。原版刷新有宿主和旧页面两次 resolve，新版一次。没有改用户偏好，清理了测试键与临时页。
- [x] 500-final-suite.log 定向 10 文件 289 项通过，500-final-static.log ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未使用真实后端发送，未验证跨浏览器进程持久化。FC31 暂停，T08 整体验收和默认切换仍待完成。

## 501. FC17 恢复连接期间排队的停止与工具归属

- [x] 501-red.log 模拟重连尚未打开时点击停止，历史先确认本次 requestId 终态。延迟失败、空响应均错误调用一次停止。修复后发送与恢复共用已跟踪回执的核对逻辑，终态下撤销尚未派发的停止。保留对独立后续执行的正常停止。
- [x] 501-suite.log 30 文件 587 项通过。扩展运行时集成测试后 501-integration.log 三文件 72 项通过，两组有重叠。真实运行时配模拟 transport 与历史页，同一回执已完成不停止、同文本不同回执仍停止、同回执运行中仍停止。每例仅发送一次、恢复一次，释放操作锁。501-post-static.log ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [x] 设计方案 B15 登记前台工具停止范围。只读核对 8004 三个启用智能体，分别 32、2、0 条会话，各智能体内 chat.id、session_id、运行三元组均无重复。没有真实重复样本，未触发真实发送或停止。
- [ ] 实际断线恢复及同 sessionId 多会话的工具隔离待验证。没有修改后端或首次默认偏好，FC31 暂停，T08 开放。

## 502. FC12、FC24 模型保存焦点和可读失败提示

- [x] Chrome 独立 Advisor 合成样例 502-sample.html.txt。已聚焦的 Worker SELECT 更改后禁用，保存中及完成后焦点均落在 BODY。修复共享 AgentModelDialog，保存期间临时聚焦面板，成功回到本次字段，失败转到核对按钮。主动移焦到关闭按钮时不抢回。弹窗关闭后不恢复已卸载的字段。
- [x] Chrome 顺序修改 Worker、顾问，两个字段分别回焦，标签为 Provider / New → Provider / Alternative，顺序 GET、POST worker_model、POST advisor_model。390×844 下模拟 503 暴露 ApiError 前缀和重复的 JSON。QwenPaw、其他后端、Advisor 模型和附件复用既有解析与格式化，能解析时只显示原因。桌面与窄屏目视检查模拟错误及重试焦点环，横向溢出 0，Enter 核对仅新增 GET，旧字段重新可用。临时页面已删除，视口已还原。
- [x] 502-red.log 焦点反例，502-error-red.log 三类错误文案反例。502-final-suite.log 首轮失败 14 项。重置每例 request 模拟响应后仅剩可见性时序问题，使用关闭动画的测试容器并等待提示可见。502-verified-suite.log 12 文件 283 项通过，502-verified-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 只读检查 8004 两个运行中的 QwenPaw 智能体，配置归属一致，六个模型字段齐全，Advisor 均未开启，未修改配置。双模型实际写入仍待验证。FC31 暂停，T08 未关闭。

## 503. T08 联合回归与功能用例核对

- [x] main 和 HEAD 同为 3585145b0。运行前后 332 个差异文件的路径及哈希一致。503-files.txt 预选 295 份，503-joint.json 实跑集合一致。503-verified.json 记录核对范围，10 个目录下 main 208 份、当前 259 份，另核对第 12 节 10 份，均无遗漏。Vitest 三个 worker，233.35 秒，4912 项通过，无失败或跳过。503-suite.log 保留 jsdom 伪元素、通知与故障模拟等输出。git diff --check 通过。
- [x] 503-fc.json 基于 §482 按当前文件、完整标题和同名用例出现顺序重建，复查创建会话拆分的三种 URL 均保留侧栏刷新与分叉断言。30 项共关联 283 个不同测试。单独核对每个索引与实际标题、结果。
- [x] Chrome 合成历史 503-sample.html.txt，桌面收起后只有一个执行摘要，最终回答和表格可读。窄屏展开后可见中间文字、思考与读文件步骤，用户 CSV 独立于正文，时间和操作并排。未保存前后截图，不能据此判断真实触控和全部媒体。临时页已移除，视口已恢复。
- [ ] 真实插件、设备、审批、后台任务、恢复与完整工作区评审仍待验收。媒体常驻下载入口未改。FC31 暂停，首次默认版本未改。

## 504. FC22、T07 顶部操作区与输入区插件隔离

- [x] 504-red.log 复现两处扩展排序失败。新版 ConversationPluginNodes 对排序值和节点逐项检查，保留默认值、正常排序及 JSX 错误边界，跳过异常注册项并记录插件与位置。
- [x] 504-suite.log 四文件 219 项通过，504-chrome.json 为 ConversationChrome 的 Vitest 组件复跑，共 44 项，含两处故障恢复。504-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 成功。504-review.md 记录 SDK 路径、受控操作和局部范围。
- [ ] §503 联合结果早于本次两文件修改。本次没有浏览器或实际安装组合验证。完整评审、T08 仍开放，FC31 暂停。

## 505. FC22、FC24 扩展长标签与故障项移除

- [x] Chrome 合成历史和前端扩展，505-sample.html.txt 通过实际 ChatNext 加载，禁用写请求。实测 CSS 视口宽 400 时，标题栏 clientWidth/scrollWidth 为 380/430，展开的输入工具栏前缀按钮为 350/391，截图中两处名称尾部不可见。新版限制顶部直接按钮和链接宽度，两处允许长文本换行，顶部无 class 的按钮沿用主题文字、悬停与焦点 token。
- [x] 实测 400px 浅色及暗色均为 380/380、350/350，标题栏按钮自身为 379/379。正常与排序异常扩展共存时，Tab 可到达两处按钮，输入工具栏 Enter 触发样例回执。只留异常扩展与全部卸载时标题栏均恢复 48.54px。1355px 浅色标题栏宽 952/952，扩展按钮均为 401/401。桌面和窄屏前后截图目视对比，未保存图片。浏览器视口已重置，临时入口已移除。
- [x] 505-suite.log 主聊天、输入区和插件组件 3 文件 204 项通过。两份样式 lessc、Prettier 和 git diff --check 通过。
- [ ] 仅验证合成插件直接渲染的普通按钮，未覆盖插件自定义固定宽度的嵌套布局、实际安装组合或触屏设备。FC31 继续暂停，T08 未完成。

## 506. T02、FC24 收件箱只读轨迹异常重试的键盘恢复

- [x] 核对当前入口。收件箱按通知 ID 挂载，内部按 agentId 和 runId 重建读取组件，轨迹投影检查 run_id 和可用的 meta.agent_id。子智能体入口按 chatId 挂载，解析后按 agentId、chatId 和可选 turnId 隔离。只读预览没有新增业务命令。
- [x] 506-sample.html.txt 使用真实 OsDrawer、InboxExecutionPreview、InboxExecutionViewer，模拟数据、渲染错误和语音接口，阻止非 GET 请求。修复前 Chrome 按 Enter 重试后已有消息，焦点却在 BODY。复用 ReadOnlyPreview 的 onRetry 和只读标题焦点样式，重试前聚焦不会随重试按钮消失的标题。浅色桌面和 400px 暗色均验证焦点保留在 dialog 标题，暗色可见焦点环，Tab 移到刷新轨迹。分别由标题与刷新按钮 Escape 关闭，焦点回到原入口。临时页面已清理，视口已恢复。
- [x] 506-red.log 重试丢焦点断言失败。506-suite.log 收件箱与执行查看器 15 文件 433 项通过，含过期响应隔离与身份不符的刷新。506-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 成功。
- [ ] 本次未读取真实业务通知或真实子智能体历史，未做真机和辅助技术测试。T08 仍开放，FC31 暂停。

## 507. T02、T08 收件箱定时任务与主聊天可见范围

- [x] 只读核对 8004 的三个运行中智能体，分别查询按智能体过滤的收件箱、包含和排除应用专属会话的列表。含归档，主聊天可见 27 条，应用专属 7 条，差集均含 meta.pawapp.app_id。无同智能体重复 session_id、子智能体会话或收件箱事件。507-local.json 仅保留汇总，未读取历史正文、未标记已读。
- [x] crons/executor.py 按任务实际会话、用户与渠道调用 get_or_create_chat，chats/manager.py 可复用已有条目。chats/resolver.py 排除应用专属聊天。此前唯一候选为应用专属时会切换智能体并关闭详情，跳向不可用的路由。507-red.log 合成数据复现 /chat/app-chat。ViewCronSessionButton 保留完整候选核对，避免过滤后把同一执行误归到仅剩的普通会话。唯一候选为应用专属时保持详情与当前智能体，显示说明。补齐七种语言的专属会话与歧义提示。
- [x] 507-suite.log 收件箱、chat API、会话路由及多语言 17 文件 351 项通过，含唯一应用会话、共享标识冲突、正常打开、关闭后的迟到结果。507-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未发生真实任务投递与跳转，不能据此认定实机轨迹通过。B10 的执行归属缺失仍存在。T08 开放，FC31 继续暂停。

## 508. FC16 旧链接歧义与身份响应核对

- [x] main 的 ChatSessionTransition 遇到 409 提示从侧栏选择。新版此前只显示通用加载失败，且允许与请求的持久 ID 和运行时标识均无关的结构完整响应进入页面。508-red.log 两项失败。保留服务端解析唯一性和归属决策，只接受请求引用与返回 id 或 session_id 相符的结果，仍以返回的持久 ID 挂载。404 重试样例改用真实匹配的引用。普通 409 复用七种语言的 chat.routeAmbiguous，审批失效仍返回收件箱。
- [x] 8004 元数据只读，508-local.json 保存汇总。三个运行中智能体 27 个可见持久 ID 与 27 个对应运行时引用均按目录解析。跨智能体抽查持久 ID 三次均正确定位，三个其他智能体独有的运行时引用均为 404。未读取历史、发送或切换实际智能体。
- [x] Chrome 合成 409，508-sample.html.txt。修复前 400px 提示与两个浏览器默认按钮贴左上角，修复后居中展示原因和恢复操作。浅色 Enter 重试确认唯一身份后出现历史表格，暗色桌面 Enter 新建任务进入空态。临时页面已删除，视口已复原。508-suite.log 7 文件 154 项通过，含审批 404/409、过期响应、旧版过渡及宿主切换。508-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。新样式 lessc、Prettier 通过。
- [ ] 实际目录没有重复运行时引用，冲突和错误响应仍是模拟验证。FC31 暂停，T08 保持开放。

## 509. FC16、T06 旧链接定位后固定持久会话地址

- [x] SidebarSessionList 和 MainLayout 的标题均从 pathname 提取会话 ID。此前新版唯一解析成功后消息使用持久 ID，地址仍为运行时别名，侧栏可能无法高亮，刷新或版本切换也会再次依赖别名。509-red.log 记录三个地址断言失败。
- [x] 新版只在归属同步完成且已有旧链接唯一解析成功后替换当前路由，保留 search、hash 和 state。useConversationRoute 在同次、同提示和已确认归属下接受从别名到持久 ID 的更新。新建、审批解析失败及原版直接打开不由本次替换。没有跨版本传递消息或草稿。
- [x] BrowserRouter 组件验证插件持久 ID，MemoryRouter 验证编码、返回栈、审批参数、单次挂载和重试。版本宿主使用真实切换检查和模拟页面，确认空闲检查使用 chat-A，原版挂载时地址为 /chat/chat-A。509-verified-suite.log 16 文件 329 项，509-verified-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] Chrome 合成历史 509-sample.html.txt，实际 ChatNext 与内存路由，/chat/sample-session 替换成 /chat/fixture，保留 ?agent=default&keep=yes#anchor。一次解析、一次历史读取、零写入。返回直接进入 /chat 新对话，次数未变。临时页面已删除。
- [ ] 浏览器样例未挂载完整侧栏和真实原版，未验证真实别名重用时的跨版本恢复。FC31 暂停，T08 保持开放。

## 510. 侧栏来源分组缺失与共享 sessionId 回归

- [x] Chrome 合成数据 510-sample.html.txt 挂载真实 Sidebar、ConversationRoute 和两版页面。两条记录共享 session_id，持久 ID 分别为 fixture 与 other。修复前分组为空时显示无匹配，手动切成平铺后才能看到两条。切换两版和刷新核对了选中行、历史及持久路由，未发起真实写入。
- [x] 分组不能覆盖已加载会话时复用平铺视图，保留偏好。510-red.log 两个反例，修复后空目录、部分目录和恢复分组通过。模拟 503 后 Chrome 按来源仍显示甲乙，点击乙只展示乙历史，切回原版后仍选中乙。临时页面已删除。
- [x] 510-suite.log 9 文件 227 项通过。510-static.log 应用类型、格式与 git diff --check 通过，ESLint 零错误，保留 toggleDateGroup 依赖警告一处。
- [ ] 音频文件名链接与下载入口精简为建议，尚未变更。真实同名会话及完整应用验收仍待验证，FC31 暂停，T08 未关闭。

## 511. 长侧栏当前会话定位与分组恢复

- [x] 511-red.log 预置 50 条会话时，初次测量前错误记录已定位，虚拟列表 scrollToItem 调用为零。改成挂载后按当前会话和实际布局记录定位。清空搜索和重新展开历史允许重新定位。同布局轮询不重复定位。补齐列表数据的 toggleDateGroup 依赖。
- [x] Chrome 真实 Sidebar 与 ChatNext，511-sample.html.txt 为隔离合成数据。92 条会话中直接打开末尾的阅读分析甲。改前仅顶部行可见，恢复分组后仍缺选中行。改后初始、恢复分组、历史收起再展开均可见且高亮，检查点击位置与截图未被底栏遮挡。零真实写入，测试偏好与临时入口已清理。
- [x] 511-suite.log 9 文件 228 项通过，含平铺第 49 索引、来源分组第 50 索引与轮询次数。511-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 均通过。
- [ ] 真实设备、插件与业务场景仍按总表验收，FC31 暂停，T08 保持开放。

## 512. FC19、FC24 工具输出追加期间保留选区

- [x] 512-red.log 记录正反向选区被清空。Chrome 同样复现纯文本从 160 行增至 310 行丢失 Line 30。内置工具现在按内容语法选择纯文本或 Markdown，移除按长度更换节点的规则。复用正文的追加选区保护，工具不启用引用。含空段、强调、表格和链接的内容保留富渲染。未改历史、插件或首屏调度。
- [x] 真实 ExecutionViewer 合成样例 512-sample.html.txt，脚本反向选区。Chrome 实际 390 CSS 像素下纯文本与含加粗独立段落的 Markdown 各从 160 行增加至 310、460 行，尾行 459 可读，选区偏移 597 至 590，工具输出宽度与滚动宽度均为 369。两组 scrollTop 各自稳定在 604.44 和 636.67，展开层级保留、最终回答可见。裁剪截图操作本身在不追加时也会令内部滚动归零，改用完整视口截图与 DOM 交叉验证。临时入口已移除。
- [x] 512-static.log 的测试联合类型错误已修复。512-final-suite.log 10 个文件 314 项通过。512-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 保留范围限同一输出块内、原文字节点仍存在的追加。Markdown 结构转换、跨块替换不猜测重选。真实后端长流、原生触屏拖选仍需验证，FC31 暂停，T08 未关闭。

## 513. FC05、FC07 输入建议与组合方向键

- [x] 513-red.log 与 Chrome 合成历史复现 / 后 Shift+↑ 抢占原生选区并从 /new 移到 /goal。新版候选和历史翻查共用无修饰上下键判断。回归验证 Shift、Ctrl、Meta、Alt 两方向不取消默认行为，候选高亮和列表位置不变。
- [x] 495-sample.html.txt?valid 的桌面复测，Shift+↑ 选中 /，删除后重新输入，↑ 与 Tab 得到 /goal 加空格，输入 a 后 ↓ 不覆盖。@ 目录失败时仍能选中删除。513-sample.html.txt?valid 补合成目录，窄屏 Shift+↑ 选中 @，重新输入 @ 后 ↓ 与 Tab 补全 report final.csv 胶囊，详情改为开发笔记.md 后焦点返回，删除后发送禁用。临时页已清理，未发送消息、未写真实文件。
- [x] 513-suite.log 13 文件 223 项通过，含预期故障模拟。513-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 真实 Safari、系统输入法与设备仍未覆盖。FC31 继续暂停，T08 未关闭。

## 514. FC14 新版审批配置异常与重试提交

- [x] 514-red.log 记录六项反例。新版读取 running-config 只接受 LEVELS 已知字符串，保留大小写兼容。空值、未知值、非字符串和读取失败均走审批配置待确认，清除当前组件旧覆盖，不合成 AUTO。未更改共享 normalizeLevel、原版页面或后端。
- [x] 514-sample.html.txt?valid Chrome 合成历史，未知值 future 后重试返回 STRICT。桌面键盘重试后焦点回编辑器，窄屏提示可见，恢复后聊天工具显示严格模式。隔离 fetch 拦截同一草稿两次模拟提交并返回 403，第一次 request_context 无 approval_level，第二次为 STRICT。无真实提交或配置变更，临时页已清理。
- [x] 514-suite.log 11 文件 232 项通过，含 Advisor 旧覆盖撤销、配置迟到隔离、提交设置与审批回归。514-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 未验证真实审批鉴权与审批决定，FC14 和 T08 未关闭，FC31 暂停。

## 515. FC14 新建确认后审批偏好绑定持久会话

- [x] 515-red.log 复现原生和其他后端的审批键未迁移。新版仅在本次创建确认且会话 ID 一致后复用 migrateChatSessionPreferences，继续使用 agentId 与新版命名空间。普通导航不触发，不覆盖已有目标。模型和工作目录保持原结算路径，原版及后端未改。
- [x] Chrome 515-sample.html.txt?valid 使用真实新版控件与合成请求、隔离存储。修复前新会话 SMART 首发后重开回到 STRICT。修复后创建成功而发送被模拟 403 拒绝，刷新仍显示 SMART，下一次模拟发送也是 SMART，再改 STRICT 后刷新保留。quota 参数模拟一次配额错误，首次操作未成功选中，重新隔离并确认已选后复测。临时键仍在，显示审批偏好未保存，回车重试仅写入持久键，模拟发送计数仍为 1，编辑器获焦，刷新保留 SMART。测试偏好和临时页面清理完成。
- [x] 515-final-suite.log 首版配额测试拦截原生 Storage 而项目使用本地 mock，改用实际 mock。515-verified-suite.log 14 文件 339 项通过，含 7 种语言与原版审批组件回归。515-verified-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 存储写入失败且未重试成功前不能保证刷新后保留偏好。实际外部后端与真实审批决定仍待验，FC31 暂停，T08 未关闭。

## 516. T08 联合回归与旧链接离开后返回

- [x] 修复前 516-files.txt 与 516-joint.json 对照一致，330 文件 5299 项通过，含 98 个变更测试文件和第 12 节要求。测试前后 333 个差异文件哈希一致。516-fc.json 用完整标题和同名出现次序核对 346 条映射、283 个独立用例。仍有 14 项 FC 待进一步验证。
- [x] 516-review.md 记录局部评审及修正。先解析旧链接、再离开到草稿、最后从侧栏进入持久地址时，旧结果曾被误复用。已在访问变化时清理，保留同次归属同步。首次修复引入的跨智能体查询也已纠正。516-final-route.log 10 文件 285 项通过，516-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] Chrome 真实侧栏与两版页面、合成数据 516-sample.html.txt。修复前未查询 fixture 就切到新版。修复后模拟 404 明确阻止切换，重试成功后切到新版，历史正确。无真实写入，临时入口已清理。
- [ ] 516-joint.json 为修复前基线，修复后定向复验。完整工作区评审、真实业务与设备验证尚未结束。FC31 继续暂停，T08 未关闭。

## 517. T08 只读查看器入口归属检查

- [x] 517-red.log 复现直接复用历史查看器时空 agentId 仍触发读取。chatApi.getChatMessages 此时会省略 X-Agent-Id。现于读取前拒绝空白归属、会话、轨迹和显式传入的空白 turnId。未指定 turnId 时继续支持会话级快照。空白子会话不发解析请求，不显示无效重试。
- [x] 517-final-viewers.log 4 文件 239 项通过，含重新选择有效目标、切走时取消在途刷新、移除旧快照、迟到响应隔离。517-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [ ] 本次为合成数据组件回归。jsdom 不支持伪元素样式计算，未据此判定视觉效果。实际子智能体与收件箱数据验收仍待完成。FC31 暂停，T08 未关闭。

## 518. T08 流式正文变化与消息操作反馈

- [x] 518-red.log 两项复现复制尚未完成或刚完成时追加正文仍显示旧成功提示。按可复制正文与分页完整性核对提示，保留内容未变的重绘和键盘焦点。不会自动改写剪贴板。
- [x] 518-actions.log 时间线与执行查看器 201 项通过。renderer failed 为已有插件异常测试。518-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 合成样本 518-sample.html.txt 使用模拟剪贴板。390px 初始两处操作栏透明度为 0，键盘复制后仅助手栏为 1，追加正文后恢复复制图标并保持焦点。1440px 再复制包含新增文字，时间、成功图标和分叉同排。两种宽度均未横向溢出，临时入口已清理。
- [ ] 本轮未验证真机触屏及系统剪贴板权限。FC31 暂停，T08 未关闭。

## 519. T08 输入区草稿图片失效后的键盘操作

- [x] 519-red.log 首次查询误匹配图标，指定图片名后 519-focus-red.log 确认聚焦预览时失效丢失焦点。只在预览持有焦点时将其交给原附件行，沿用重试后的焦点规则，保留其他位置的用户焦点。
- [x] Chrome 519-sample.html.txt 合成附件并触发缩略图 error，390px 亮色修复前焦点落到 BODY，修复后附件行轮廓可见，Tab 到移除。1440px 暗色移除按钮聚焦时图片失效仍保留焦点。未横向溢出，临时入口已删除。
- [x] 519-composer.log 4 文件 132 项通过，519-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 本轮未执行真实上传与设备拖放。消息媒体下载行未改。FC31 暂停，T08 未关闭。

## 520. FC19 千行工具日志再次展开的浏览器测量

- [x] Chrome 真实 ExecutionViewer，合成工具调用与千行中文日志。520-sample.html.txt 使用 rich 查询参数增加加粗标题和空行，其余日志一致。单工具组第一次打开已展开详情，早期脚本多点一次导致超时并弃样。改为浏览器逐次收起、确认输出卸载、再点击展开。从 click 捕获到检查到最后一行及预期 pre 或 strong 后的下一帧。含布局与调度时间，不是纯解析时间，也不含首屏加载。
- [x] 520-measurements.json 每组保留 11 次读数，共 44 次。390px 纯日志中位 44ms，最大 64ms，富文本中位 185ms，最大 229ms。1440px 纯日志中位 44ms，最大 81ms，富文本中位 355ms，最大 389ms。每组最后一次均保留 1000 行、tabIndex=0、输出区域水平溢出 0px。1440px 富文本按 End 到底部差 0.11px，截图可见 996 至 999 行和答案。390px 本轮只观测到 End 滚动开始。临时页面已移除。
- [ ] 桌面长富文本仍有明显延迟，下一步区分解析、布局与插件成本，保留 Markdown 语义、选区与折叠卸载行为。不能据此认定所有富内容性能达标。真实桌面保存和完整评审待验。未变更产品代码，FC31 暂停，T08 未关闭。

## 521. FC19 已完成工具的长 Markdown 日志再次展开

- [x] 每个已完成的工具仅复用最近一个符合长度范围的 Markdown 解析树，按完整源文本匹配，复制语法树后交给下游转换，继续卸载折叠的详情。范围暂取 8192 至 131072 个 UTF-16 代码单元，避免为短文和超大文档额外保留解析树。普通正文和执行中日志不启用此项。工具卸载后不保留全局缓存。
- [x] 同一 520-sample.html.txt 及 §520 测法，521-measurements.json 共 44 次。390px 富文本中位 185 → 44ms，1440px 355 → 43ms。纯文本对照为 44 → 44ms 和 44 → 46ms。各组末次均保留 1000 行，输出区域无水平溢出，富文本两种宽度 End 到底部误差均小于 1px，截图可见 999 行及答案。临时入口已删除。
- [x] 521-suite.log 4 文件 204 项通过，含隔离、边界、内容更新和卸载回归，521-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 合成日志的重复展开数据不覆盖首次解析、复杂表格与大量工具的累计内存。真实桌面保存待验证，FC19 及 T08 未关闭，FC31 继续暂停。

## 522. FC19 多工具复杂表格的解析缓存

- [x] 522-probe.mjs 在 console 下以 Node --expose-gc --experimental-strip-types --input-type=module 从 stdin 运行，加载与页面相同的 remark 解析插件。合成表格 12684 字符、6323 个节点，合成日志 55897 字符、6 个节点。522-before.log 与 522-after.log 记录各 24 个独立解析器的 heapUsed。按保留与释放后差值 held − released，表格从 43469304 字节降至 70248 字节，日志分别为 5453872 和 5460112 字节。单次 GC 前后差值有噪声，未测浏览器总内存。
- [x] 除字符上限外增加 256 节点的缓存门槛，达到上限后遇到更多节点即跳过缓存，保留实际渲染。522-red.log 合成树复现，最终换用真实 GFM 表格验证解析次数及行数。522-suite.log 4 文件 205 项通过，522-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] Chrome 522-sample.html.txt 合成数据，390 和 1440px 均核对折叠卸载与重开后 301 行含表头、末行 10 列。窄屏表格可独立横滚且可聚焦，桌面无多余焦点，页面宽度未溢出。桌面裁图仅见第 292 行，完整视口复测 End 末行 299 在容器内，最终答案可见。临时页已移除。
- [ ] 密集表格再次展开需要重新解析，未验证全部复杂消息的首次耗时、真实桌面保存及浏览器累计内存。FC19、T08 未关闭，FC31 暂停。

## 523. FC19 Chrome 连续展开多工具的渲染与资源记录

- [x] 523-sample.html.txt 挂载 ExecutionViewer，合成 24 个已完成工具。日志和表格各自独立标签页，各三轮依次展开和收起，共 144 次。计时从样本触发工具 summary.click 到命中富内容后的下一帧，不含进入对话和打开外层分组。第一轮包括首个工具按需加载模块。每次校验 1000 行和第 999 行日志，或 3000 个数据单元格及第 299 行编号，收起后等到该工具不含 section，三轮结束时均无详情 section。
- [x] 523-measurements.json 保留逐项耗时和 Performance.getMetrics 读数。日志三轮中位 114 / 34 / 33.5ms，表格 213.5 / 216 / 207ms，单次表格最高 381ms。表格不缓存密集解析树，再次展开仍有明显成本。最初在同一标签导航到表格的试跑未合并到独立标签数据。
- [x] JSHeapUsedSize 展开前、三轮完成及 React 根卸载后分别为日志 18.0 / 21.9 / 47.6 / 26.9 / 27.1 MiB，表格 19.1 / 76.7 / 72.5 / 65.0 / 65.1 MiB。表格卸载后页面实查 details、section、table、td 合计 0 个，浏览器节点计数仍为 25844。性能采集和视口已恢复，临时入口已删除。git diff --check 通过，未改产品代码。
- [ ] 浏览器未提供强制 GC，表格基线 Documents 为 4、后续为 1，样本保留输入 records。不能按这些观测推断精确存活内存、内存泄漏或无泄漏，根卸载也未覆盖真实路由切换。桌面保存及完整 FC19 仍待验，FC31 暂停，T08 未关闭。

## 524. FC22 消息前置和后置扩展的异常隔离

- [x] 524-red.log 四组失败。用户与回复的 prepend、append 在 JSX 边界外读取 order 和 render，属性读取抛错时整条消息不可用。与页头右侧、输入前缀共用排序校验，按注册列表快照读取一次，跳过坏条目并记录错误，保留其他条目的顺序。新列表可恢复，同一快照中的多条消息不重复记录。
- [x] 524-suite.log 5 文件 207 项通过，524-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。Chrome 524-sample.html.txt 新版路由、模拟接口及合成扩展，390px 亮色与 1440px 暗色分别验证排序错误、渲染属性异常、同插件重注册与卸载。正常扩展、正文、表格、两个复制按钮保持可用，卸载后扩展内容消失，页面未横向溢出。临时入口已删。
- [ ] 暗色样本中两个插件返回的相邻 small 标签文案相连，需进一步核对通用间距与现有插件布局契约。OpenUI 入口产物仍缺，CloudPaw 的版本与全局副作用限制见 §469，未加载该插件或构建产物。真实插件组合、FC22 和 T08 仍待验，FC31 暂停。

## 525. FC22 消息扩展排版和空项

- [x] 525-sample.html.txt 新版路由、合成插件和模拟接口。Chrome 390px 亮色原先两个 small 文案间距为零，连续长标签右边界分别到 1106 与 1051px，尽管页面宽度未超出仍被裁切。按插件分组，沿用 8px 列距和 4px 行距，用户侧靠右，助手侧靠左，块级卡片保留整行。保留现有插槽与替换、操作的调用顺序。
- [x] 390px 亮色和 1440px 暗色复测短标签间距均 8px。长标签窄屏分别 4 和 3 行，容器 clientWidth 与 scrollWidth 为 308/308、362/362；桌面各 2 行，802/802、944/944。仅 null 扩展和卸载后正文顶部均回到原基线，窄屏 89、289，桌面 93、269。截图目视核对，临时入口已删除。
- [x] 525-suite.log 5 文件 208 项通过，525-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 不覆盖自带强制不换行或绝对定位的外部组件，真实安装组合仍按 FC22 验收。FC31 暂停，T08 未关闭。

## 526. FC22 提交转换编码失败的确定性拒绝

- [x] 526-red.log 两项复现。循环引用和 BigInt 能通过 structuredClone，实际传输层 JSON 编码失败发生在调用 fetch 前，先前被归为 unknown，可能清空输入与附件。传输层仅标记编码失败，运行时据此判定 rejected 并提示未发送。网络异常仍保留 unknown，不自动重试。七种语言补充提示。
- [x] 526-suite.log 执行、传输、设置、附件、输入、主页面及会话共 7 文件 260 项通过，526-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。七种语言 JSON 另行验证键值和格式。
- [x] Chrome 526-sample.html.txt 新版页面合成插件与模拟接口，390px 亮色循环引用、1440px 暗色 BigInt。两次均显示未发送，保留草稿和两个已上传附件，卸载故障插件后模拟发送计数仍为零。手动重试仅发送一次并带原文和两份文件，模拟 HTTP 400 仍保留输入。临时页已删除。
- [ ] 验收样本未配置审批，页面同时显示审批配置待确认，未操作真实审批、上传或会话。真实安装组合、FC22、T08 仍待验，FC31 暂停。

## 527. FC22 插件提交隔离与历史回执归属

- [x] 527-red.log 复现插件修改后抛错污染本地消息、历史嵌套回执误确认。新版为插件准备独立副本，历史合并、定位与执行确认遵循后端外层回执优先规则。527-suite.log 首轮仍有一项失败，修正执行状态与完成时间的读取层级后验证外层运行中、内层无关完成状态和随后真实完成。
- [x] 527-final-suite.log 10 文件 423 项通过。527-final-static.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 多输入插件若改变首条输入与最后一条用户消息的位置，后端首条输入取回执与前端最后用户消息写回执可能不一致。需实测，若必须支持此类重排，建议双方约定同一条用户输入作为回执归属。未改后端，未验证真实插件。FC31 仍暂停。

## 528. 消息操作换行后切换目标

- [x] Chrome 320px 模拟触屏布局，528-sample.html.txt 使用合成消息和长按钮插件。展开用户操作后点回答的更多，原先按下时用户操作提前收起，第二个按钮上移约 70px，松开后两处均收起。两次复现。528-red.log 覆盖按下到焦点转移期间的提前收起。
- [x] 新版时间线在消息区按下时保留布局，点击时判断是否在外部，取消手势或键盘操作清除按下标记。保留外部空白按下收起、键盘移焦收起和 Escape。528-suite.log 时间线和 ChatNext 两文件 139 项通过，528-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [x] Chrome 320px 亮暗同场景截图对照均一次切换到回答，只有回答的时间和复制可见。Escape 收起，1280px 暗色桌面 Tab 聚焦回答复制时仅显示对应时间。临时页面已移除，截图在会话内核对。
- [ ] Chrome 触屏媒体模拟配合鼠标点击，未验证真机手势和实际安装插件。音频下载展示暂未变动，FC31 继续暂停。

## 529. FC19、FC22 同一消息内的多附件换序

- [x] 529-red.log 三项复现。按数组位置复用播放器导致更新时附件和原有播放器、失败提示失去对应。新版按媒体类型、原始来源及同源出现序号生成消息内展示键，文本渲染和插件仍接收原索引。独立验证用户消息、非用户内容、重复音频、移除后再加入及仅注册文本卡片时的内置音频。
- [x] 529-suite.log 时间线、只读查看器、插件和 ChatNext 共 4 文件 341 项通过，含故障模拟和 jsdom 提示。529-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。
- [x] Chrome 529-sample.html.txt 合成正常和损坏的内联 WAV。实测 CSS 视口宽 433 和 355，内容宽与视口相同。换序保留正常录音的播放器节点，损坏录音重试后焦点回到对应按钮。355 宽亮暗截图核对文件名与下载归属，临时页面已清除。未写入实际会话、未实际下载。
- [ ] 节点复用不能证明设备上的连续播放，同源同类型没有独立 ID 时仅按出现顺序区分。完全替换播放器的插件自行管理内部列表。未调整音频下载入口显隐，FC31 暂停。

## 530. T06、FC23 前台工具运行时的版本切换保护

- [x] 只读核对 tool_calls.py 的 list_calls、\_coordinator.py 的 list_entries 和 \_entry.py 的状态枚举。接口列出运行中的前台调用和转后台调用。530-red.log 复现前台工具未计入切换检查、归属撤销后缺少通知及主状态空闲时误放行。仅新版保留经过会话归属过滤的前台运行证据，不增加后台计数、取消或输出入口。转后台沿用原跟踪，失败待核对，撤销归属后不再认可其运行证据，成功复核后按新列表判断。
- [x] 530-suite.log 六文件 220 项通过，含版本宿主、主页面、运行时和传输定向验证，日志含故障模拟。530-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 530-sample.html.txt 两版实际页面，合成数据和模拟接口。主状态 idle 且前台工具 running 时切换被阻止，后台计数 0。列表 503 后显示核对与放弃本地跟踪入口，恢复后提示消失。亮色切换到原版时首次观察仍在挂载，暗色重验等待偏好写入内存后确认 next → legacy → next，双方历史正文可见，写请求计数始终为零。临时入口已清理。
- [ ] 只覆盖当前聊天已观察到且能够验证归属的工具。列表接口和会话状态非原子，无法证明两次读取间无新工具启动。真实后台任务、原版 B09 差异及整体验收仍待处理。FC31 继续暂停。

## 531. T06、FC23 工具列表核对失败后的旧空闲结果

- [x] 531-red.log 三个反例。已发现工具、查询过空列表之后再次查询失败，先前仍可直接切换。自动轮询再次开始时清空错误会让前后台工具重新显示为运行中，并撤掉显式退出入口。新版只在列表成功返回后清理错误。存在尚未撤销归属的工具时，失败后等待核对，保留没有本聊天工具证据时的行为。
- [x] 531-suite.log 六文件 221 项通过。覆盖无工具、前后台已知运行、旧空列表、重试失败、页面隐藏取消及恢复成功。531-static.log ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 两版实际页面及 531-sample.html.txt 模拟数据。空列表后 503，点击切回原版仍留在新版，显示核对与放弃跟踪选项。重试挂起及再次失败时提示保留。查询成功后退出提示撤回，仍在新版，再点击切换后原版显示历史。内存偏好 legacy，写请求计数 0。临时页面已删除。
- [ ] 配置模拟不完整，界面出现重试加载配置，未将此样例算作配置验证。未验证真实离线与 B09 后台任务。FC31 暂停。

## 532. T08 跨模块回归与功能证据复核

- [x] HEAD、main 均为 3585145b0。532-scope.json 所列 337 个变更文件运行前后哈希相同。532-coverage.json 核对第 12 节十个文件与变更测试未遗漏。与 §516 运行前对比，45 个变化文件 Prettier 通过，37 个 TS/TSX 定向 ESLint 通过，git diff --check 通过。5 个新增直接依赖声明在 main 锁文件中均已有对应包，非根包记录未变，实际安装版本一致。
- [x] 532-files.txt 范围扩至智能体选择与状态、主题、审批通知、工作区监听及模型配置等。Vitest 三个 worker，532-suite.log 和 532-joint.json 实际 353 文件与所选集合完全一致，5516 项均通过，无跳过，耗时 253.75 秒。日志含预期异常模拟与 jsdom 伪元素提示。此为定向联合回归。
- [x] 532-verified.json 验证十个目录 main 208 个和当前 260 个测试文件均纳入。532-fc.json 按文件、完整标题、同名出现次序更新 §503 的 346 条关联，补充 37 条，逐条回读实际结果，共 383 条关联、310 个不同用例。
- [ ] 532-local.json 仅存 8004 聚合计数和已加载前端插件名。三个启用智能体合计 27 条普通会话，无归档、子智能体及收件箱样本。两个原生智能体无技能，各 3 个内置模式。加载前端的插件为 challenge-arena 与 qwenpaw-harness-codex。没有实际 OpenUI 与 Computer Use 组合。仍有 14 项待验、完整评审和真实设备等缺口，维持现有首次默认值。FC31 按用户要求暂停。

## 533. FC12 其他后端确认默认模型后切换会话

- [x] 533-red.log 两项反例。清除显式模型或写入失败后只读核对返回空模型，切到同一智能体下一会话又写回了目录首选模型。只读核对 agents.py 的 update_backend_settings，空值会删除对应键。新版在成功保存或核对后对同一缓存摘要标记已确认默认值，不重新自动写入。现有首次初始化、明确选择和 Agent 级保存门禁保留。
- [x] 533-final-suite.log 六文件 171 项通过，含保存跨会话、主动重新选择模型与推理强度、Advisor、配置与版本门禁。533-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。§532 联合回归先于本节改动。
- [x] Chrome 533-sample.html.txt 合成后端和会话，实际 BackendConversationSettings 挂载。修复前窄屏清空后看到 PATCH(null) → 会话2 → PATCH(one)。修复后连续切到会话2和3只保留 PATCH(null)，入口和弹窗均显示使用智能体默认模型。显式选择 Two 才发第二次 PATCH，强度为 high。暗色桌面切换后仍为默认。临时入口已删除，未修改真实配置。
- [ ] 后端响应中初始未配置与明确清空均可能没有 model。标记仅适用于同一内存摘要，智能体列表重载、整页刷新或跨标签仍按首次加载规则处理。真实 Advisor 配置写入和 T08 完整验收未完成。FC31 继续暂停。

## 534. FC12 同名模型区分与 Advisor 双模型入口

- [x] 534-red.log 两项复现。Advisor 与外部后端均按目录顺序保留每个可选值的首项，仅在名称重复时附加标识。Advisor 保存从完整选项读取 provider_id 和 model，模型 ID 中的冒号不拆分。收起时两个名称分别省略，重名显示标识，按钮可访问名称、悬停标题和插件展示状态保留完整标签。
- [x] 534-final-suite.log 六文件 173 项通过，含同一来源重复项、同名不同 ID、保存字段和推理强度。534-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] Chrome 534-sample.html.txt 合成目录与模拟接口，修复前两个 Provider / Local 无法区分。首次修订后收起时 Worker 被截断，分开省略后亮色桌面与窄屏暗色均显示 p:local:8b → p:local:32b，实际模拟请求只更新 worker_model。一次首次访问未挂载，重新加载后恢复。首份样例仅设置弹窗暗色，改为 534-theme.html.txt 内存主题统一后复验，CSS 视口与文档均 322px，说明文字 rgba(255,255,255,0.65)，默认值在下拉框内换行。临时入口已删除。
- [ ] 无真实模型写入，仍需真实 Advisor 验证。超长标识在收起状态仍有省略，完整名称可打开查看。T08 继续，FC31 暂停。

## 535. FC12 模型保存期间智能体摘要更新

- [x] 535-red.log 复现切换聊天后改名、旧保存请求失败，新页面未提示核对。BackendConversationSettings 在请求结束时再次按智能体、后端、模型和推理强度查找当前摘要，再标记未确认。已有不同配置时忽略旧回执。
- [x] 535-suite.log 六文件 173 项通过，覆盖只读核对、无重复写入、新配置保护。535-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 模拟接口，未真实写入。标记仍随结算后摘要替换而失效。音频下载展示待确认，T08 未关闭，FC31 暂停。

## 536. FC12 恢复默认模型时校验响应形状

- [x] 536-red.log 复现模拟 PATCH 返回 backend_settings 数组时错误接受重置。新版外部后端模型保存及 GET 核对共用校验，拒绝数组、非对象、非空且非字符串的模型或推理强度。空对象仍可确认使用默认模型。
- [x] 536-suite.log 六文件 174 项通过。新增用例连续模拟三次异常核对，原模型与禁用状态保留，最后有效空对象解除锁定，整个流程一次 PATCH。536-static.log 定向 ESLint、Prettier、git diff --check 和应用 tsc --noEmit 通过。
- [ ] 使用模拟接口和 jsdom，未做真实配置保存或本轮浏览器视觉复验。未更改多模态下载入口。T08 继续，FC31 暂停。

## 537. FC19 同轮媒体隔开的多段执行仅标一次总耗时

- [x] 537-red.log 主聊天和只读查看器同一轮两段工具之间为图片，修复前两处均显示用时 5.2 s。共用查看器单次渲染按来源和 turn_id 仅首个执行摘要展示该轮耗时，后续段显示自己的步骤数。保留媒体、答案顺序和单项工具耗时。范围限于同一个 ExecutionViewer 实例。
- [x] 537-suite.log 四文件 338 项通过。537-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] 内置浏览器合成数据 537-sample.html.txt，亮色主聊天与暗色只读均依次为用时 5.2 s、图表、执行过程 · 1、答案。首样例未带 provider_type 和 metadata.timestamp，未显示工具与操作时间。537-narrow.html.txt 补齐后暗色主聊天 310px 最大内容宽度，交互前时间、复制、分叉均透明，点击第二处折叠项后同步可见，工具耗时 0.8 s，图片、答案均保留。截图目视未落盘，临时入口已移除。
- [ ] 此轮非真机窄屏，未验证跨独立查看器合并计时。未改附件入口，FC31 暂停，T08 未完成。

## 538. 追加输入的用户消息样式

- [x] 538-sample.html.txt 内置浏览器并排对比主聊天与只读快照。合成同轮两次工具、一次追加、最终答复。改前主聊天追加文本靠左且透明，普通用户气泡和只读追加文本均为 rgb(250,249,247)。主聊天改为按用户角色共享文字气泡及媒体宽度规则，保留原回复行、操作和时间归属。追加标签共用次级文字和说明字号。
- [x] 修改后亮色与暗色各复测一次，两边追加内容右对齐，暗色背景均为 rgb(26,26,26)，标签 12px、rgba(255,255,255,0.65)，追加文章无横向溢出。每侧一处用时 5.2 s、另一处执行过程 · 1，最终答案可见。目视对比未保存截图，临时入口已删除。
- [x] 538-suite.log 四文件 338 项通过，538-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 这是组件合成验收，未实际提交追加指令或测试设备。未更改附件下载显隐，T08 未关闭，FC31 暂停。

## 539. FC05–07 输入区长按回车与快捷指令误发

- [x] 539-red.log 复现选择 /clear 后自动重复的回车提交了指令。新版输入区在输入法判断后拦截非 Shift 的重复 Enter，避免选择后直接发送以及拒绝后重试，保留独立再次按键和换行。
- [x] 539-suite.log 匹配三文件 181 项通过，含选择、拒绝后保持草稿及再次主动提交。539-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] 539-sample.html.txt 内置浏览器真实输入组件与合成候选，模拟提交始终拒绝。输入 /cl 回车选中后模拟 3 次 repeat，计数 0 次提交。主动回车后再模拟 3 次 repeat，计数共 1 次提交、6 次阻止，/clear 保留。Shift+Enter 后输入 more 未追加提交。临时入口已移除。
- [ ] 未向服务端发送命令，未验证物理键盘长按、真实中文输入法和 Safari，T08 未关闭，FC31 暂停。

## 540. FC06、FC22 控件键盘重复激活

- [x] 540-red.log、540-plugin-red.log 复现内置按钮未取消重复 Enter 及插件通过按键回调触发两次。发送和停止控件捕获重复 Enter，只处理 button 或 role=button，保留模型入口、输入框及再次独立按键。提交和停止仍由宿主处理。
- [x] 540-sample.html.txt 内置浏览器独立控件，模拟回调和插件。内置与替换两种展示按发送、停止、发送，每次附加 3 次合成重复按键，各调用 3 次且各拦截 9 次。未连接真实执行，已清理临时页。
- [x] 540-suite.log 七文件 235 项通过，包括替换控件内文本输入不拦截。首次 Prettier 发现格式差异，定向格式化后 540-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 未验真实键盘长按、外部插件自设全局监听和真实后端发送/停止，FC31 暂停，T08 继续。

## 541. FC22 输入区插件错误与显式隐藏

- [x] 541-red.log 三项失败，未编译校验的插件传入 undefined、false 或字符串标签时，发送、停止消失或生成无名称空按钮。仅 null 隐藏，错误原始值在已有插件边界内触发回退。撤销后恢复前一层，保留合法组件对象支持。
- [x] 541-sample.html.txt 内置浏览器模拟错误注册，修复前仅一个空按钮，修复后 1440、768、390px 宽度分别点击发送、停止、模型，计数依次 3、6、9，文档与视口宽度一致。首次裁图偏移，按按钮实际坐标复查，三档均看到完整按钮。临时入口移除，截图未落盘。
- [x] 541-suite.log 九文件 288 项通过，541-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。541-local.json 只读核对 8004，34 条普通会话，无同智能体共享会话 ID 样本或归档。两个原生智能体均无技能，模式均为 builtin，前端加载插件仍只有 challenge-arena、qwenpaw-harness-codex。OpenUI 前端 dist 仍缺失。
- [ ] 541-review.md 仅为本地定向复核，外部真实插件组合、真实路由三档截图、全部改动评审和 T08 其余门槛未完成。FC31 暂停。

## 542. T08 长历史持续流式输出和滚动位置

- [x] 542-sample.html.txt、542-stream.json，内置浏览器、真实 ConversationRoute 与模拟请求、60 轮共 360 条历史。改前底部与回看第 22 轮各 30 个逐条确认片段，桌面和窄屏各 60 段。桌面连续离开 4 次运行中会话，4 次 abort、4 次 reader.cancel，停止 0 次，另一会话仅 1 个 article。窄屏显式停止一次，已显示第 60 段仍在，普通输入恢复。审批配置样例不完整，不作审批验收。
- [x] 542-burst.html.txt 主线程定时器 25ms 计划 3 秒，实际 6533/7220ms，排除出延迟对照。改用 542-worker.html.txt 独立 Worker 发送 120 段，计时从 Worker 发出至首个观察到 DOM 标记的动画帧；不含首屏，不等于屏幕实际绘制。每场景一次，数据见 542-worker.json。修复前 1440×900 亮色与 390×844 暗色 P95 为 2430/3225ms，末段 2528/3377ms。
- [x] 542-red.log 原因验证，尾部回复增长导致无变化的历史插件操作重绘。ConversationTimeline 按行比较记录、计时、终态、操作和上下文，ActiveConversation 稳定回调依赖，无改动传输、历史加载与消息存储。修复后同样场景两端 P95 为 21/46ms，末段 24/46ms，底部间距 0。另两次回看第 22 轮 P95 30/47ms，锚点 y 均保持 65.14/61.14px，四次均 120 项按序无缺失。窄屏回到底部并模拟停止保留第 120 段。临时入口删除，视口已恢复。
- [x] 542-final-suite.log 六文件 379 项通过，含单行内容更新和整轮、单工具独立计时刷新且详情保持展开。542-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 合成数据单轮对照，不推断真实网络、多次分布、长期内存释放、完整插件或设备验收。首屏 FC31 继续暂停，未调整附件展示或默认版本，T08 未关闭。

## 543. T08 按行记忆时释放旧的全量执行状态

- [x] 543-probe.tsx.txt 在 console/src/features/conversation/components 临时复制为 TimelineRetentionProbe.test.tsx，vitest run --pool=forks --execArgv=--expose-gc TimelineRetentionProbe.test.tsx。连续追加合成问答，保持已有记录和计时值引用，三轮 GC 后以 WeakRef 核对消息计时表、轮次计时表和终态键集合存活数量。543-before.log 36 轮 72 个 article，挂载中三类各 36 份，卸载后各 1 份。
- [x] ConversationTimeline 在进入记忆行之前只传对应记录的终态、结果和计时，避免每行持有整份旧索引。543-after.log 同条件挂载各 2 份、卸载各 1 份。543-scale.log 扩至 100 轮 200 个 article 时结果相同，卸载后 article 为零。最后一份仍可能由探针局部变量持有。此实验计数对象可达性，不测浏览器总内存。
- [x] 543-suite.log 六文件 380 项通过，新增请求状态变化而回复记录不变时的失败、取消、完成展示回归。543-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [x] 内置浏览器沿用 542-worker.html.txt 合成 60 轮，1440×900 亮色和 390×844 暗色各 120 段均有序，发出首尾间隔均 2972ms，P50/P95/最大/最后为 16/20/22/17 和 24/39/74ms，尾部间距均为 0。两次切到乙均 abort 1、cancel 1、stop 0、其他写入 0，乙仅 1 个 article。已恢复视口并删除临时入口和探针。
- [ ] 未测真实长时会话或设备进程内存，T08 仍有真实联调与审核缺口，首屏 FC31 暂停。

## 544. 执行状态与停止回执校验

- [x] 544-red.log 两项复现。状态查询和提交前检查仅接受 idle、running，其他值保留未知提示，重新核对不会自动重发。仅布尔 true 确认停止请求，异常值可重试，终态继续由执行流或历史核对。
- [x] 544-suite.log 首次复验出现三处时序失败和一次插件附件重试失败。移除额外异步等待，同步校验。544-final-suite.log 执行、会话、ChatNext、版本宿主及切换检查五文件 252 项通过。544-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [ ] 合成回执测试不能证明后端按单次执行精确停止。T08 真实场景仍待验收，FC31 继续暂停。音频附件重复下载入口待用户确认展示方案。

## 545. 无名内嵌媒体下载与旧工具卡片动态更新

- [x] 545-red.log 四项已知格式缺失扩展名，未知格式原样回退。MessageContent 对无显式名称的 data URL 仅从已知同类 MIME 选择后缀，原始地址及有名附件不变。覆盖 MPEG、WAV、JPEG、MP4 和未知格式预览失败后下载建议名。
- [x] 545-suite.log 旧工具卡片回退测试失败。§542 消息行记忆化后一处测试依赖直接更改普通对象，缺少正式上下文更新。改用 PluginProvider 和 pluginSystem 注册、覆盖、失败、恢复与卸载，阻止额外的空闲插件发现。无需重新渲染时间线触发替换。545-provider-suite.log 四文件 272 项通过，545-provider-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] 545-sample.html.txt 合成同一用户消息包含文字、1 秒有效 WAV 和无效 MP3。内置浏览器 390×844 暗色、1440×900 亮色检查，正文和附件分离，页面宽度分别 390 和 1440。窄屏键盘重试再次失败后焦点在重试按钮，拦截下载事件分别得到 audio.wav 和 audio.mp3，桌面复验失败下载得到 audio.mp3。已恢复视口、删除临时入口。
- [ ] 未实际落盘，未验证原生保存窗口及真实插件安装组合。下载行精简待确认，T08 未完成，FC31 暂停。

## 546. FC18、FC20、FC27 分页重组时的分叉目标

- [x] 546-red.log 两项反例。无位置记录和 B 同组，加载更早的 A 后，无位置记录并入 A，原行仍沿用锚点。预检未取消且确认框可能在 A 下分叉 B。分叉插槽改按 turnId 绑定，复用已有按钮卸载时的预检取消与确认清理逻辑，保留消息和执行详情。
- [x] 546-final-suite.log 六文件 262 项通过。覆盖分页时正在预检、已弹出确认、已确认提交三种情况。原预检迟到不弹框，同轮刷新不打断确认，重新核对后仅分叉 A。已提交 B 仍接收结果未知提示且不重复请求。546-final-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [ ] 合成分页数据，未实际创建分叉。已提交请求的提示仍随原消息行显示。FC31 暂停。

## 547. T08 消息行更新、模型和插件改动后的联合回归

- [x] 547-scope.json 记录 339 个变更文件，运行前后哈希一致，HEAD 与 main 同为 3585145b0。相较 §532 的 22 个变化文件通过 Prettier，19 个 TS/TSX 文件通过 ESLint，git diff --check 通过。应用 tsc --noEmit 见同版本 546-final-static.log。
- [x] 547-files.txt 包含十目录 main 208 个、当前 261 个测试文件，第 12 节指定十文件及所有变更测试均纳入。547-suite.log 与 547-joint.json 为三 worker 定向联合回归，实际 354 个文件与预选完全一致，5540 项全部通过无跳过，耗时 266.12 秒。存在 React act、forwardRef、antd 废弃属性及 jsdom 伪元素等提示，不等同无警告。
- [x] 547-fc.json 重新定位 §532 的用例并增加 39 条关联，按文件、完整标题、同名序号核对 422 条关联，337 个不同用例，结果见 547-verified.json。
- [ ] 547-local.json 只读汇总 8004 三个已启用智能体的 34 条普通会话，未见归档、同一智能体下共享 session_id、子智能体与收件箱样本。两个原生智能体均无技能，仅有 3 个内置模式。前端插件仍为 challenge-arena 和 qwenpaw-harness-codex。14 项待验未核销，T08 尚未完成。FC31 暂停。

## 548. FC05、FC06、FC07、FC29 引用输入法取消和指令焦点竞争

- [x] 548-red.log 四项复现。引用详情编辑框识别 composition 生命周期、nativeEvent.isComposing 和键码 229，输入法 Esc 保留默认行为与未保存的引用。普通 Esc 仍取消本次编辑。指令插入后的下一帧在焦点已转移、禁用、编辑引用或输入法合成中不抢焦点。
- [x] 首轮 548-suite.log 显示焦点会留在隐藏 textarea。浏览器验收另发现，在 Enter 捕获阶段转移焦点后，原候选消失，旧 Enter 可能提交指令前缀。548-focus-red.log 复现两项。Lexical 接收 Enter 前检查外部控件焦点，补全与召回直接定位可见编辑器。覆盖处理前、处理后、未移动焦点三条路径。
- [x] 548-fix-suite.log 八文件 260 项通过。548-fix-static.log 四文件 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。§547 联合回归早于本次修改。
- [x] 548-sample.html.txt 合成数据和输入法事件，提交仅更新本页计数。内置浏览器 390×844 暗色，捕获阶段转焦修复前模拟提交一次，修复后未提交、焦点在外部按钮且保留 /cl。正常选择后继续输入得到 /clear x。暗色窄屏和 1440×900 桌面亮色均保留输入法 Esc 后的草稿及焦点，窄屏普通 Esc 恢复 a.ts，桌面保存后胶囊更新为草稿.ts。已恢复视口并移除临时入口。
- [ ] 未使用原生输入法、Safari 或真实提交，相关验收仍保留。未变更音频下载行，FC31 暂停，T08 未完成。

## 549. FC09、FC22 插件替换草稿后焦点与选区

- [x] 549-red.log 复现替换后转移焦点又被抢回。插件写入按草稿修订号及触发时的焦点核对，使用可见编辑器定位文末。549-try.log 三项通过后，浏览器中同文替换已从行首改为文末，跨控件转焦仍失败。继续定位到 Lexical 同步受控值时写回浏览器选区。外部控件已聚焦时仅同步内部选区，跳过 DOM 选区写入。
- [x] 549-sample.html.txt 调用真实 composer.read / replace，合成会话、模型与提交。内置浏览器 390×844 暗色与 1440×900 亮色，替换并转焦后均保持其他输入框激活，正文与 test.ts 胶囊保留。窄屏同文替换后键入 x，桌面普通替换后键入 z，均在文末，无模拟提交。未触发真实请求。临时入口已移除，视口已还原。
- [x] 549-final-suite.log 九文件 273 项通过，549-final-static.log 三文件 ESLint、Prettier、应用 tsc --noEmit 与 git diff --check 通过。
- [ ] 未验证已安装插件组合、Safari 或原生输入法。FC31 暂停，T08 未完成。

## 550. FC19、FC24 时间戳日志展开与选区

- [x] 550-red.log 复现带方括号时间戳的普通工具输出走全量 Markdown 解析。仅在判别语法时忽略行首时间戳类前缀，输出仍为原始文本。带链接、粗体、表格、代码和列表的内容仍走富渲染。初版 550-stream-red.log 复现新时间戳未收全时选区丢失，最终版正反向选区均保留。550-final-suite.log 四文件 273 项通过，550-final-static.log ESLint、Prettier、应用 tsc --noEmit、git diff --check 通过。
- [x] 550-sample.html.txt 使用真实 ConversationTimeline 和合成失败工具输出 1500 行。第一版探针等待外层折叠卸载超时，外层保留已展开内容。改为第一次打开外层，后九次仅重新打开内层。550-timings.json 从点击到帧检测到末行后再一帧，毫秒取整。1440×900 亮色首次 91 → 40，重开中位 59 → 33。390×844 暗色首次 92 → 42，重开中位 63 → 33。前后均全文匹配，页面无横向溢出。窄屏 End 后滚动剩余 0 且焦点仍在工具区。裁剪截图与滚动读数有差异，最终用全视口确认末行 1499、回答与表格可见。临时入口已移除，视口还原。
- [ ] 仅本地开发预热后的合成日志展开，不代表所有复杂富内容、真实长流、系统保存或首屏。FC19 与 T08 继续，FC31 暂停。

## 551. FC15 工作区归属与终端能力

- [x] 551-red.log 复现五项失败。文件引用和写入按智能体、会话、聊天、目录与当前挂载校验，防止切回同一路径后旧回调干扰新请求。终端退出认证后重置权限，缺失布尔值时允许聚焦重试。
- [x] 551-feedback-red.log 复现保存目录时引用误报版本切换。补充忙碌、准备中、不可编辑提示。551-final-suite.log 共 31 文件 523 项通过，551-final-static.log 静态检查通过。
- [ ] 抽屉模拟未覆盖工作区实际引用入口。8004 终端状态 enabled 为 false，未启动真实终端。T08 继续，FC31 暂停。

## 552. FC15 从工作区直接引用当前文件

- [x] 从聊天直接进入工作区没有预览目标，原回调仅在预览页可达。552-red.log 两个失败反例。抽屉与预览共用引用成功后的窄屏关闭逻辑。编辑器仅在宿主提供回调且存在活动文件、未显示差异时显示引用按钮。沿用 fileTabTarget 还原根目录和来源，不发送未保存的缓冲区。
- [x] 552-suite.log 五文件 111 项通过，覆盖不同根目录、隐藏入口、窄屏成功和失败分支。552-static.log 应用 tsc --noEmit、格式和 git diff --check 通过。ESLint 零错误，TabbedEditor 的 activeDiff 依赖一项警告。
- [ ] 分层组件测试含模拟，未做真实文件与窄屏视觉联调。FC15、T08 仍开放，FC31 暂停。音频下载行的显示调整待确认。

## 553. FC15、FC24 文件引用与小屏编辑

- [x] 553-sample.html.txt 合成目录、文件及草稿，内存存储和模拟请求，真实工作区、标签编辑器与输入组件。初次样本未指定当前标签，目录返回缺字段，后续已修正。390 暗色预览可引用。320 英文编辑时预览按钮左边界为 -8.36px，保存按钮无名称。窄容器保留文字，收起模式图标并允许工具换行，补齐保存名称、预览和编辑的按下状态。
- [x] 553-viewport.json 记录浏览器实测。320×800 英文亮色预览按钮左边界 24.32px，中文暗色 33px，六个按钮宽度均至少 44px。英文 Enter 和中文点击均返回输入区，保留原草稿与单个 notes.md 胶囊，1440×800 中文桌面保留文件面板。临时入口移除，视口已还原。
- [x] 553-red.log 与 553-suite.log 的样本初始为预览，首次失败不能证明保存名称缺失，改为点编辑后断言。553-final-suite.log 五文件 112 项通过。553-final-static.log 应用 tsc --noEmit、格式和 git diff --check 通过，ESLint 零错误，activeDiff 依赖仍有一项警告。
- [ ] 未联调真实文件保存、终端或触屏设备。FC15、FC24、T08 未关闭，FC31 暂停。音频下载行未变。

## 554. FC10 附件重试、文件夹拖入与错误恢复

- [x] 554-red.log 五个反例。活动订阅同步卸载后，本地上传和插件附件导入终止并释放占用。重试先保留本次文件，重复重试不再建立第二个上传，移除后不复活。能识别目录项时拒绝整批文件夹混合拖入，允许普通零字节文件。
- [x] 554-retry-red.log 四个反例。重试命中新的大小限制时先更新错误再释放占用。拒绝空白或类型错误的文件标识，阻止提交，支持显式重试。554-picker-red.log 复现改用选择器后旧错误残留。新增附件时清理传输提示，旧附件状态更新不能清理。七语言提示。554-picker-suite.log 七文件 240 项通过，554-picker-static.log ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。
- [x] 554-sample.html.txt 内置浏览器 390×844 真实文件选择器事件，测试控件、真实新版输入组件及附件管理器，模拟上传。选取 attachment-229.txt、attachment-236.txt，第二次回执为空白，失败提示、发送禁用、草稿保留。Enter 重试后调用序列 229、236、236。两个均就绪，待处理 0，发送可用，焦点在第二行，页面宽 390。未发送或上传至真实服务。
- [x] 首次合成 DragEvent 未保留模拟目录标记，零字节占位文件被当作普通文件。554-picker-sample.html.txt 改用显式模拟 dataTransfer 与目录标记，提示不支持文件夹，零次上传。选择 229 文件后旧提示消失，保留草稿。已移除临时入口并恢复视口。
- [ ] 无目录标记时不能靠文件大小推断目录。系统原生拖放与设备选择未闭环，FC10、T08 仍开放。FC31 继续暂停，音频下载行不变。

## 555. T05、FC19 只读轨迹内嵌文档

- [x] 本地 8004 收件箱事件总数为 0。核对收件箱轨迹存储与前端投影，555-red.log 复现结构化 base64 PDF 无下载入口。共享附件渲染器对结构化普通文件校验编码，以固定二进制类型提供本地下载，不将下载地址作为预览路径或插件文件地址。直接传入的普通文件 data URL 和损坏编码仍不可用。无名称的 PDF、TXT、CSV 使用已知扩展名。未变更音频操作行和快照复制逻辑。
- [x] 555-suite.log 共七文件 357 项通过，555-static.log ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 通过。555-sample.html.txt 与 555-inbox.json 为合成轨迹。320 暗色键盘回车取得 Hi 两字节，1440 亮色鼠标点击取得 PDF 头五字节。附件和正文分区显示，长名称自动换行，焦点留在下载按钮，两种视口均无页面横向溢出。临时入口已清理。
- [ ] 仅拦截本地下载链接核对数据，未实测系统保存、完整 PDF 和真实收件箱运行。T08 继续，FC31 暂停。

## 556. FC12 模型配置确认、焦点与延迟初始化

- [x] 本地 GET /api/chats/thinking-default 及服务端 thinking_view 只读核对字段。556-red.log 九个反例，模型设置占用及发布期间同步卸载后不再发出写入，已发出写入仍等待完成。QwenPaw 校验模型和思考控件所需字段，配置错误时沿用已有提示与重新读取入口，保留上次有效显示并禁用旧思考设置。
- [x] 556-focus-red.log 三例。重试时在弹窗内保留焦点，核对成功回到模型操作，失败回到重试，已移至关闭按钮时不抢焦点。556-sample.html.txt 首次样本主题类被覆盖，修正隔离存储后验证 340×740 暗色 Enter 与 1440×740 亮色点击，均四次 GET、无写入、焦点在更换模型、页面横向溢出为零。
- [x] 556-init-red.log 复现提交准备、其他聊天占用、切换冻结期间丢失首次初始化。仅已发出的请求消耗一次初始化，离开页面或已有新配置时不补写，不重放结果未知的写入。556-init-sample.html.txt 在占用期间切到第二会话，解除后一次模拟 PATCH，第三会话只读目录并显示模型一。556-browser.json 为浏览器观测。临时入口已清理。
- [x] 556-init-suite.log 十文件 229 项通过，556-init-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check 均通过。
- [ ] 写入均为模拟，未修改服务端模型，真实 Advisor 双模型、已安装插件组合和 T08 仍需验收，FC31 继续暂停。

## 557. 窄屏目录与消息层级复验

- [x] 真实历史 MODE_239_DONE 在桌面与窄屏复查，同轮五步合并，最终回答独立。时间随操作显隐。未补造历史耗时。
- [x] 320×440 单条且无更早记录时移除两枚不可用按钮，预览完整可见，回车定位后焦点返回。Skills (2) 五条记录的前后按钮并排，无横向溢出。初次加载阶段一次点击落在后台任务按钮，尚未确认原因，键盘复验通过。
- [x] 557-red 先失败，557-suite 六文件 136 项通过，ESLint、应用类型和 git diff --check 通过。
- [ ] 音频文件名与下载入口精简待确认，未改变保存路径。FC31 继续暂停。

## 558. 目录点击位置稳定性

- [x] 后台任务移至目录左侧，让目录紧邻固定工具区。延迟任务组件的回归验证目录节点、右侧相邻容器和焦点保持。原顺序下断言失败，调整后六文件 146 项通过。ESLint、应用类型、git diff --check 通过。
- [x] 558-sample.html.txt 模拟网络，244×440 视口任务数从 0 到 1，原目录左边界两次从 126 移到 116.04 px，现保持 161 px。1440×900 复测保持 1004 px。真实 MODE_239_DONE 在 320×440 首次打开与刷新后直接点击均打开目录。未改后端、未发送。
- [ ] §557 误点的原始时序无法还原。合成计数不能证明 FC23 真实任务链路。FC31 继续暂停。

## 559. 后台任务取消反馈与键盘路径

- [x] 批量取消按当前任务结果显示异常，回执身份不符也能提示，查询错误独立显示。未确认的请求不会再次发出，任务结束后相应提示消失。单项取消、批量取消、清除已完成在按钮失效前将焦点转至核对状态。
- [x] 559-sample.html.txt 使用合成数据、模拟取消回执与查询失败。360×690 实测修复前全部取消后焦点落到 BODY，修复后回车进入核对状态，Esc 返回入口。1440×900 单项取消与清除已完成后焦点保留，两个场景各一次模拟取消。未操作真实任务。
- [x] 559-red 和 559-focus-red 复现，559-focus-suite 六文件 164 项通过，ESLint、应用类型、git diff --check 通过。
- [ ] FC23 的真实后台任务及 B09 归属限制仍待核验，FC31 继续暂停。

## 560. 插件异常隔离和只读入口复核

- [x] 新版展示插件不再将原始异常写入共享审计。文案抛出无法字符串化的值也能回退。原版维持既有处理。
- [x] 560-red 四项回归复现，560-suite、560-isolation、560-viewers 共 20 文件 490 项通过，静态检查通过。本地评审记录见 artifacts/acceptance/conversation/560-review.md。
- [ ] 整体评审仍为 INCOMPLETE。第三方自行记录日志、React 开发诊断不在本次保证范围。真实插件组合和只读轨迹数据仍待验收。FC31 继续暂停。

## 561. 原版 SDK 未确认回执与切换门禁

- [x] 安装的 SDK 在 markDispatched 后可带 unknown 回执进入 canceling 或 reconnecting。原版观察器优先识别在途状态，禁止把它们当成可放弃的断线记录。断开和终态仍依回执进入核对流程，不发起取消或重发。
- [x] 使用真实 ChatRunLifecycle 触发两个反例，修复前 561-red 两项失败。修复后 561-suite 八文件 222 项通过，561-page-suite 原版页面 154 项通过，含订阅到注册入口的放弃权限变化、上传、IME 保护。观察器和宿主测试文件 ESLint 与格式检查、应用类型、git diff --check 通过。
- [ ] 页面测试使用模拟 SDK 控制器与受控网络，未用真实后端执行取消、断线恢复。T06 与 T08 跨页验收保留，FC31 继续暂停。

## 562. 双向空闲切换与跳转主区域

- [x] 真实 MODE_239_DONE，1440×900 新版输入测试草稿，取消保留且焦点返回，确认后原版独立显示同一历史，输入为空。390×844 刷新保留原版，反向 Esc 保留原版草稿与焦点，确认后新版显示折叠五步与答案，无原版草稿。768×900 刷新及随后新标签页都保留新版。没有发送消息，测试结束时保持原先的新版选择。
- [x] 实页原先两个 main，已去掉 ChatNext 内层 main。原应用跳转链接在深链解析为根地址 /#main-content，回车后实际离开聊天进入 /chat。共享布局现阻止默认导航，保留主区域聚焦。真实 390、768、1440 视口回车后会话路径不变、没有新增 hash、仅一个 main 且焦点为 main-content，测试草稿仍可见，页面无水平溢出。编辑器 fill 空串后即时快照仍显示草稿，关闭测试页重新打开后验证输入为空、发送禁用。
- [x] 562-red、562-skip-red 复现，562-skip-suite 八文件 232 项，562-skip-static 静态通过，格式调整后 562-format 重验宽布局、ESLint 与格式通过。
- [ ] 覆盖空闲历史和草稿，不推断执行中恢复、跨浏览器记忆、真实上传或原生辅助设备已验证。首屏性能 FC31 仍暂停。

## 563. 输入撤销与工作区复制隔离

- [x] 真实 MODE_239_DONE 复验全选后 Backspace / Delete、撤销重做，正文、镜像输入与发送状态同步。撤销恢复文本后版本切换显示丢弃提示，取消后键盘清空。自动化 fill 空串只选中，未等同键盘删除。
- [x] 新版仅在 Monaco 复制的工作区身份、纯文本和 60 秒时间窗均匹配时补路径。身份区分 agent、草稿或设置 ID、chatId 和显式覆盖目录。其他来源沿用剪贴板原文，结构化内容不套用缓存。原版粘贴逻辑未改。
- [x] 563-red 五项失败复现。563-suite 五文件 249 项通过。563-static 类型、diff 检查通过，ESLint 无错误，TabbedEditor 的 activeDiff 依赖警告一项，main 已有同一写法。563-sample.html.txt 合成复制及粘贴事件，390px 同会话为 app.ts 第 7 行，跨会话为纯代码，1440px 跨智能体为纯代码。未写系统剪贴板、未提交。
- [ ] 当前工作区内仍以文本和时间匹配，无法验证独立应用重新复制相同文本的来源。未验原生跨应用剪贴板及设备输入。FC31 继续暂停。

## 564. 音频时长与附件下载失败恢复

- [x] AUDIO_257_DONE 实页 390×844 和 320×568 复核。原生音频时长 0.5 秒，readyState 4，无播放错误，控件整秒显示 0:00 / 0:00。已显示短文件名 audio-252.wav。未触发系统保存。
- [x] 564-red.log 复现附件下载失败后切到英文仍显示中文错误。新版 MessageContent 只记录失败状态，按当前语言显示提示。原下载接口和文件名入口不变。
- [x] 564-suite.log 四文件 261 项通过。模拟下载覆盖取消、重复点击、语言切换、重试清除和焦点。日志含预期的 renderer failed 回退测试及 jsdom 伪元素提示。564-static.log 定向 ESLint、应用类型检查与 git diff --check 通过。
- [ ] 正常媒体的文件名链接与常驻下载入口是否调整待确认。设备原生下载与完整视觉回归仍未验收。FC31 继续暂停。

## 565. 消息操作栏的备用复制与焦点

- [x] 565-red.log 复现 DOM 选区复制临时借用焦点，导致触屏操作栏和时间提前收起。复制成功和失败均可复现。
- [x] 新版操作栏仅忽略复制辅助文本框的 focusin。正常转移到外部输入框仍收起。复制失败提示按当前语言显示并支持重试，完整历史读取失败、部分加载和空内容仍有独立提示。
- [x] 565-suite.log 共 3 文件 230 项通过，565-static.log 定向 ESLint、应用类型检查与 git diff --check 通过。新增 jsdom 用例调用实际 copyText，模拟 execCommand 成败，检查焦点、展开状态、切换语言、重试和外部输入框。
- [ ] 本轮未写系统剪贴板，未做触屏真机及 Safari 验收。附件入口确认仍待回复，FC31 继续暂停。

## 566. 消息操作栏失败状态的视觉复验

- [x] 566-sample.html.txt 合成消息，模拟复制失败，未触发系统复制。390px 浅色核对同轮思考、中间文本和文件调用归入一个入口，展开时摘要位置稳定，答案表格独立。
- [x] 1440px 暗色发现复制错误占满消息宽度，离开后没有关闭途径。沿用现有关闭按钮交互，改为内容宽度提示，关闭后优先聚焦可见的更多或复制。分叉结果未知警告保持不变。
- [x] 320px 暗色、390px 浅色、1440px 暗色进行前后截图对照。320px 键盘关闭后焦点为复制，文档宽 320px。390px 关闭后聚焦输入框，操作与时间一起隐藏。566-red.log 复现缺少关闭按钮，566-suite.log 三文件 230 项通过，566-static.log 类型检查、定向 ESLint 和 git diff --check 通过。
- [ ] 390px 加载期间见 Markdown 表格源码，富内容就绪后展示为表格。FC31 继续暂停。此次为浏览器窄视口，未替代触屏真机和 Safari 验收。未调整媒体附件入口。

## 567. T07 临时转换隔离和 T00 时间来源核对

- [x] 567-red.log 使用真实 registry、captureSubmissionPreparation、执行核心和模拟 transport。插件同步返回后在微任务中修改保留的嵌套正文和扩展上下文，修改曾进入发送参数。新版在有转换插件时于准备函数返回前同步复制，保留同步转换结果、原始输入、宿主回执和正确的待发投影。原版未改。
- [x] 消息卡片及操作由 displayData 分离，内容卡片及工具渲染使用副本。ReadOnlyExecutionContent 仅提供本地复制、预览和独立 renderSnapshot，传入结构化副本并清空工具控制上下文。ConversationChrome 中子会话及收件箱两种快照用例验证输入修改隔离、无交互渲染或工具控制查询、覆盖卸载与失败后原始内容可读。此结论限宿主注入，不将插件视为沙箱，B07 服务端副作用仍保留。
- [x] T00 的 FC26 字段项补齐核对。messageTime 取有效消息时间或响应完成时间用于操作栏。liveProjection 和 responseDuration 仅以有效带时区的 created_at、completed_at 计算服务端本轮耗时。toolResultTiming 对终态工具输出核对 provider_type 与非负安全整数 duration_ms。实时观察按连接使用独立单调时钟，回放不补造。保留 §183 和 B06 限制。
- [x] 567-suite.log 八文件 467 项通过，含 ChatNext、ConversationChrome、ExecutionViewer、ConversationTimeline、执行核心及传输、提交设置和流式投影。567-static.log 定向 ESLint、应用类型及 git diff --check 通过。
- [ ] 未使用真实网络发送。真实插件安装组合、真实只读轨迹与恢复、T08 全量评审仍独立待验。FC31 继续暂停。

## 568. T03/T06 已接收但缺少终态的版本切换

- [x] 依据 v2.4 §6、§8，未知接收可按明确确认和两次 idle 放弃本地跟踪。已接收、未核实结束的请求不沿用该入口。没有批准将两种情况统一放行，保留 R2 的保守门禁。
- [x] 568-red.log 两项失败。新版确认中收到同 requestId 的运行中回执后，旧弹窗仍冻结页面。原版 SDK 已接受后断开仍可放弃。新版撤回过期确认并解除冻结，可靠终态前不提供放弃入口，终态后重新点击仍查 idle。原版只改已授权的版本门禁观察与读出，断线且无明确 unknown 时等待核对，明确 unknown 的原路径保留。
- [x] 568-suite.log 八文件 442 项通过，含 SDK 生命周期事件、ChatNext 模拟传输和历史回执、两方向活动锁、附件所有权与取消。未发实际业务请求。568-types.log 应用类型及 git diff --check 通过。568-static.log 定向 ESLint 失败，568-lint-comparison.log 复原本轮前两份原版文件并按规则、消息及源码逐项比对，原版测试 42 错误、页面 18 警告均未新增。新版和观察组件无报告项。
- [ ] 真实断网及运行中跨页恢复未验证。SDK 仅返回断开句柄且无接收事件时不能确定接收结果，保守等待后续事件。若始终缺失终态仍可能不能切换，未擅自扩大放弃入口。原版无法精确观测附件删除。FC31 暂停。

## 569. F03 原版 SDK 多执行事件隔离

- [x] 核对 SDK 的 Ref/index.js、Chat/hooks/useChatController.js、Execution/runLifecycle.js 及公开 IExecution.d.ts。subscribe 可观察多次执行，getActiveRun 仅返回最近一个匹配的未终结句柄。accepted 可等到执行结束才返回，不能用未返回推断未接收。只读核查，不改 SDK。
- [x] 569-red.log 重现另一条执行结束覆盖运行中状态，及不同 runId 的事件导致初查结果被忽略。569-ready-red.log 重现查询返回前提前就绪。原版版本观察器现在按 runId 保留执行中、未知和断线状态，初查等返回后才就绪，已收到事件的同一编号不回退。尚无会话归属的执行在确认属于其他会话时撤回，异会话终态不清理本地执行。
- [x] 569-suite.log 六文件 325 项通过，含 SDK ChatRunLifecycle、原版 ChatPage、会话生命周期集成及双向门禁；569-static.log 定向 ESLint、应用类型和 git diff --check 通过。未触发后端执行或修改原版发送逻辑。
- [ ] F03 仍不能凭公开接口枚举订阅前全部执行，只有单一活动句柄及订阅之后的事件。若要求覆盖多条订阅前已断线执行，需要 SDK 支持按会话读取未终结执行列表及各自接收状态，当前未引入依赖变更。真实多端断线恢复待验证。FC31 暂停。

## 570. F03 原版 SDK 执行查询失败与手动复核

- [x] 570-red.log 原版页面模拟 SDK getActiveRun 拒绝，错误地允许放弃本地跟踪。该异常不能证明提交结果未知。观察器现在保留未就绪状态和重查入口，其他执行的事件不清除失败标记。
- [x] 用户主动切换时，在冻结之后重查失败的本地 SDK 观察，不为放弃操作重查。重新读取页面状态并执行原有草稿、在途与后端核对。再次失败释放冻结，保留同页。570-green.log 原版页面回归通过，未发起提交、停止或恢复。
- [x] 570-suite.log 六文件 331 项通过，包括重试后仍执行中、出现草稿、取消、来源替换与过期放弃操作。570-static.log 宿主定向 ESLint、应用 tsc 和 git diff --check 通过。570-legacy-lint.log 原版两文件仍有 42 错误、18 警告，去除行列号后与 §568 诊断逐项一致。
- [ ] SDK 无命令处理器时可能直接返回 undefined，公开结果与无活动句柄相同。重试只处理可观察的失败，不宣称解决 SDK 全部可见性问题。真实断网、多端恢复与 T08 全量验收仍待完成。FC31 暂停。

## 571. FC28 文件路径中的触发符与连续补全

- [x] 571-red.log 四种文件路径未匹配。首次编辑器测试误对镜像 textarea 发键，改为可见 textbox 后 571-editor-red.log 确认目录已插入但下级选项丢失。word 提供器向前寻找有词边界的触发符，路径中间的 @ 留在查询里。start 类型保持原行为。
- [x] 571-sample.html.txt 使用真实新版页面、合成目录与模拟接口。390×844 下键盘输入 @，连续三次 Enter 选择 packages、@scope、index.ts，选项显示完整路径，生成一个可操作胶囊，镜像文本含 @ /demo/packages/@scope/index.ts，写请求计数为零。
- [x] 571-suite.log 五文件 213 项通过。首次类型检查发现新增测试缺少 onOpenReference，补齐后 571-final.log 两文件 106 项通过，571-final-static.log 定向 ESLint、Prettier、应用 tsc、git diff --check 通过。
- [ ] 合成目录不替代真实技能和插件模式配置验收。FC31 暂停。

## 572. 输入区候选卸载与确认并发

- [x] 572-red.log 复现同一批事件里卸载插件后 Enter、Tab、点击仍插入旧候选。输入区确认前核对 sender.triggers 快照，过期时跳过旧匹配回调与写入，保留草稿和退出后主动发送能力。
- [x] 572-suite.log 四文件 202 项通过，572-static.log 定向 ESLint、应用 tsc 和 git diff --check 通过。使用模拟插件和 jsdom，未做真实插件热卸载验证。
- [ ] 音频文件名链接与下载入口指向同一资源。建议取消常驻说明行，下载收进媒体操作，失败时保留重试和下载。待确认，未修改。FC31 暂停。

## 573. 分叉失败后退出确认与操作栏显示

- [x] 573-red.log 两项复现。普通分叉失败后点击取消或按 Escape，旧错误持续将时间及操作栏置于激活状态。统一退出处理，仅清除该次明确失败的分叉错误，保留未确认结果提示和在途保护。
- [x] 573-suite.log 新版时间线和 ChatNext 两文件 151 项通过。新增断言确认退出后焦点回到分叉入口、操作栏解除强制显示、未重复提交。573-static.log 两文件 ESLint、应用 tsc --noEmit、git diff --check 通过。
- [ ] 本轮为 jsdom 模拟分叉，未做实机触屏及桌面视觉复验。未改媒体入口，FC31 仍暂停。

## 574. 窄屏分叉复核失败提示与焦点可见性

- [x] 574-sample.html.txt 真实新版页面、合成对话与模拟接口。初次模拟 POST 400 走结果未确认保护，改用第二次能力复核拒绝。暗色 360×740 消息区底部 y=519，按钮 y=511–543，告警 y=555–591，不可完整阅读。574-red.log 两项回归测试确认提示不在确认区内。
- [x] 将确认中的分叉失败原因移到对话框内，焦点仍在取消按钮时按最近边缘滚动。复验 360×740 暗色点击取消、1100×860 亮色 Esc，提示和按钮均可见，无页面横向溢出。焦点回到分叉，转到输入区后时间和复制、分叉同步隐藏。模拟复核拒绝未触发创建。桌面第一次快速点击未观察到失败反馈，重置样例在弹窗稳定后复验成功。截图仅目视。
- [x] 574-suite.log 时间线与 ChatNext 两文件 151 项通过。574-static.log 定向 ESLint、应用 tsc --noEmit、git diff --check 通过。
- [ ] 窄屏采用内置浏览器，未覆盖实机触屏。未接入真实写请求。FC31 仍暂停。

## 575. FC10 拖入文件时保持阅读位置

- [x] 575-sample.html.txt 新版主聊天合成数据及 DragEvent。原拖入提示占据文档流，1100×860 亮色消息区高度 606→578，360×740 暗色 494→466，暗色 scrollTop 从 15.5 变为 43.5。575-red.log 确认拖放结束、区域外 drop、窗口失焦均可能残留提示。
- [x] 提示改为不拦截指针事件的覆盖层，沿用品牌与文字 token。仅在拖入期间监听拖放结束、drop 与窗口失焦。浏览器同场景截图复验，亮色高度 606，暗色 494，滚动位置分别稳定为 0 和 15.5，页面横向溢出 0。离开或结束后保留草稿与焦点，模拟写入为零。截图仅目视。
- [x] 575-suite.log 输入区、附件和 ChatNext 三文件 209 项通过，575-static.log 定向 ESLint、应用 tsc --noEmit、git diff --check 通过。
- [ ] 系统文件管理器拖放和实机设备仍待验。未改消息媒体下载入口，FC31 继续暂停。

## 576. T08 联合回归和功能证据更新

- [x] 576-scope.json 本次运行前后 343 个 console 变更文件哈希一致，另有 576-sdk.json 三个前端 SDK 声明和说明文件与 §547 相同。576-files.txt 包括 §547 目录及本次变更测试，覆盖第 12 节十个用例文件。运行 vitest run --maxWorkers=3，576-suite.log 和 576-joint.json 实际文件集合与预选相同，354 文件 5635 项通过，0 跳过、0 todo，386.90 秒。存在 jsdom 伪元素、React 和模拟异常日志，未跑全部 console 测试。
- [x] 576-fc.json 与 576-verified.json 保留原有 422 条关联，更新两个改名触发器用例，新增 82 条。504 条关联回读完整标题与结果，416 个不同文件和标题组合，419 个不同文件和断言下标组合。未把旧临时失败标题作为额外通过用例。
- [x] §547 后 73 个变更文件首次 Prettier 检查两文件不通过。与 main 比较确认为本分支引入。规范化括号和 JSX 空行后语法树比对通过，仅格式化原版 Chat/index.tsx 和 ChatPage.coverage.test.tsx。576-final.log 格式化后四文件 359 项通过。576-static.log 两文件 Prettier、git diff --check、应用 tsc --noEmit 通过。最终变更哈希见 576-final-scope.json。
- [ ] 62 个 TS/TSX 文件 ESLint 未全绿。原版测试 42 错误、页面 18 警告按规则、消息和数量与 main 相同，格式化前后一致。TabbedEditor 的 activeDiff 警告一项，与 main 比较引用行号从 669 移到 703。见 576-static-delta.json、576-after-lint.json。未扩大改动修复历史问题。
- [ ] 576-local.json 只读复查 8004。三个启用智能体、34 条普通会话，未发现归档或相同智能体内共享 session_id 的会话。两个原生智能体均无技能，仅有三个内置模式。已加载带前端入口的插件仍是 challenge-arena 和 qwenpaw-harness-codex。14 项待验保持开放，未启用首次默认新版，FC31 继续暂停。

## 577. FC12、FC22 外部后端模型目录异常和插件隐藏时恢复

- [x] 核对 HarnessModel 和 \_harness_http.py 的 asdict 输出。577-red.log 六种模拟异常目录，模型名称类型错误导致渲染抛错，其他样例在目录不可信时仍尝试自动初始化。仅新版其他后端设置层检查模型 ID、名称、默认标记、推理选项及默认值、响应结构与提示字段。遇到异常整批拒绝，清理过期提示，不选取部分结果进行写入，沿用现有本地化重试入口。
- [x] 577-check.log 六项复验通过，另加隐藏控件下两种异常响应。577-suite.log 模型、Advisor、设置、原版选择器与插件控件六文件 109 项通过，577-static.log 定向 ESLint、应用 tsc --noEmit 和 git diff --check 通过。
- [x] 577-sample.html.txt 实际新版 Composer 与模拟目录，360×740 暗色及 930×720 亮色键盘重试，恢复前后草稿保持，焦点回到输入框，隐藏状态下无空模型按钮。移除覆盖后窄屏恢复聊天工具，桌面显示模型一。各两次目录读取，未模拟写入。截图仅目视。
- [ ] 未发生真实配置写入，未声称真实服务曾返回异常目录。Advisor 双模型持久化、实际插件组合仍未闭环。FC31 暂停。

## 578. FC12 主模型与 Advisor 目录恢复

- [x] 578-red.log 六项异常输入回归失败，含 Advisor 损坏数组引起的两项未捕获渲染错误。授权后刷新供应商禁用或模型类型变化仍会进入切换确认。最终非聊天类型用例使用项目已定义的 decision。
- [x] 新版 useConversationCatalog 同时检查缓存展示与异步读取结果，Advisor 失败后重新读取目录，保留原始双模型选择。主模型在确认前排除已禁用供应商和非聊天模型。原版组件与接口未改。578-suite.log 十一文件 262 项通过，578-static.log 定向 ESLint、tsc --noEmit、git diff --check 通过。
- [x] 578-sample.html.txt 实际 Advisor 组件及合成接口。950×700 亮色、360×740 暗色复验目录失败时两个字段禁用，键盘重试后同名 Local 仍分别显示 p:local:8b 和 p:local:32b，焦点恢复，未横向溢出。目录两次，配置 GET 一次，无 POST。首轮暗色样例只切换 Ant 主题，说明文字偏暗，改为隔离存储同步应用主题后重新目视验证，截图未落盘。
- [ ] 未实际授权供应商或修改智能体配置。真实 Advisor 双模型持久化仍未闭环。FC31 保持暂停。

## 579. 长代码在主聊天、工具输出和独立查看器中的可读性

- [x] 579-red.log 复现原版容器通过、新版及独立滚动区失败。长代码跟随最近的聊天或工具滚动区，独立查看器通过文档捕获滚动。保留 192 行挂载上限，测试首尾往返、跨行语法和完整复制。
- [x] 高亮等待和失败时共用源码区标题、行距和内边距，长行在块内横向滚动。579-suite.log 五文件 244 项通过。拆出样式常量后 579-lint.log 定向 ESLint 零警告、Prettier 和 git diff --check 通过。
- [x] 579-sample.html.txt 为合成接口。390×844 暗色 480 行样例此前止于 field191，修复后主聊天和工具输出均目视确认 field479 和报告末尾。1160×840 亮色 80 行样例此前滚动位置从 6707 变为 3491，修复后两次采样均为 3491。页面和消息区均无横向溢出，未落盘截图。
- [ ] 工具输出 End 后外层位置在截图过程中从 185 到 491.5，原因待核。窄屏主区首次及稳定位置相差 144px，独立抽屉仅有模拟测试。FC31 暂停。音频文件名和下载入口精简待确认，未改动。

## 580. 嵌套工具滚动与焦点

- [x] 580-sample.html.txt 合成 480 行。固定尺寸下按 End，外层保持 185，内部到达 11970。局部截取时观察到 ResizeObserver 触发 restore，外层变为 491.5。独立复现从 390×844 到 844×390 后工具顶部 177.16，消息区底部仅 165，焦点完全不可见。
- [x] 主聊天以消息滚动区约束工具高度。复用现有阅读锚点在失焦或手动导航时释放，聚焦且原先处于工具末尾时适配高度变化。修复后横屏工具 69.16–161.16 位于消息区 65–165 内，截图确认 field479 和报告末尾可读。返回竖屏再 PageUp 后横屏保留 scrollTop 11652.5，不跳回末尾。
- [x] 580-red.log 两项反例，580-suite.log 三文件 240 项通过，580-static.log 定向 ESLint、Prettier、git diff --check、应用 tsc --noEmit 通过。合成页面，未覆盖真机软键盘和 Safari，截图未落盘。

## 581. 收件箱和子智能体抽屉长代码

- [x] 581-sample.html.txt 使用真实 SubagentHistoryPreview、InboxExecutionPreview 组件，合成只读接口。在 390×844 暗色和 1160×840 亮色下分别从刷新按钮按 End，两条路径均可读 field479，挂载 192 行，页面未横向溢出，未观察到写请求。收件箱显示已完成和服务端耗时 54.0 s，Escape 后焦点回到打开按钮。
- [ ] 子智能体样例使用临时启动按钮，关闭后焦点回到 body。实际焦点交还由 SidebarSessionList 承担，现有测试覆盖，未在真实侧栏路径复核。真实后端轨迹、窄屏加载时的轻微位移及 T08 其他条件仍开放，FC31 暂停。音频入口调整待确认。

## 582. 侧栏子任务抽屉关闭和焦点恢复

- [x] 582-sample.html.txt 用 55 条合成子任务、模拟请求和实际 SidebarSessionList、SessionItem、SubagentHistoryPreview 复验。普通关闭能返回原菜单。更新时另一行提前，原行从 385 移到 423，按索引挂载的按钮被删除，关闭后焦点退到 body。虚拟行改按后端会话标识或本地草稿标识、分组、日期分别提供键。触发器已卸载时回到历史标题，已有其他焦点时不覆盖。
- [x] 1160×840 亮色和 390×844 暗色重排后均回到子任务 25 的更多操作，滚动值分别保持 741.5 和 739.5。再次打开模拟移除原行后回到历史对话，打开至关闭滚动值保持 779.5 和 777.5。主聊天仍为 23，导航计数 0。F6 和 F7 仅为样例内模拟数据变化。582-red.log 两项失败，修复后 582-suite.log 三文件 68 项通过。582-static.log 定向 ESLint、Prettier、git diff --check 和应用类型检查通过。
- [ ] 验证使用模拟数据，未变更业务会话，未覆盖真实多设备同时更新。

## 583. 窄屏侧栏信息卡

- [x] 关闭预览后更多按钮聚焦引发侧栏信息卡，390 宽页面横向多出 199 像素。操作按钮聚焦时不弹会话信息，名称仍支持键盘聚焦。沿用现有移动端判定，在窄屏把信息卡放在名称下方，桌面仍靠右。
- [x] 同一 582 样例复测，窄屏信息卡横向范围 0–328，桌面 328–656。Shift+Tab 回名称可见信息卡，Tab 回更多后无可见卡片，页面横向溢出为零。截图未落盘。583-red.log 一项失败，583-suite.log 三文件 69 项通过，583-viewers.log 五文件 249 项通过，含只读执行和收件箱。583-static.log 定向 ESLint、Prettier、git diff --check 和应用类型检查通过。
- [ ] FC24 真实设备与原生缩放仍待验证，FC31 保持暂停，T08 未关闭。

## 584. FC07 历史返回与新选区

- [x] 584-sample.html.txt 使用真实输入组件与可控异步历史，F6 仅释放合成结果。修改前 ↑ 后选中草稿首字或已召回记录首字，迟到结果仍会覆盖选区。584-red.log 三例复现。
- [x] 新版输入区记录非空选区变化，历史返回及延迟设置光标前核对。暂存一条未显示的翻查结果，同向继续时复用，反向时先恢复读取位置再翻查。编辑、提交、会话来源变化和输入法开始时仍走原清理路径。反向恢复失败可重试，旧结果不覆盖新编辑。
- [x] 浏览器 390×844 暗色，选中“请”或“历”后原文和选区保留，继续 ↑ 复用返回记录且未重复读取，↓ 返回草稿。1160×840 亮色，选区在响应前已收起同样保留原文，之后可完整浏览并回到草稿。发送计数 0。截图未落盘。
- [x] 584-first.log 25 项通过。584-suite.log 新增错误路径误用模拟对象不存在的 reject，已修正。584-final.log 五文件 210 项通过，含输入法事件模拟、指令补全、反向翻查失败重试、原版历史读取器和新版聊天。清理测试中未使用的解构字段后 584-static.log 定向 ESLint、Prettier、git diff --check 和应用类型检查通过。
- [ ] 未进行原生中文 IME 和 Safari 验收。FC31 继续暂停，T08 仍开放。

## 585. FC20、FC27 复制历史与后续剪贴板操作

- [x] 585-red.log 四项反例。分页补读过程中另点完整消息、发出原生复制或剪切、补入更早记录改变轮次时，晚到结果仍写入剪贴板。现按文档内当前复制操作撤销未完成的补读，内置复制按钮随轮次重新绑定。浏览器异步拒绝旧写入后不再通过 DOM 回退覆盖较新的选择。审批复制仍沿用原权限和写入方式。
- [x] 585-sample.html.txt 真实时间线与模拟历史和剪贴板，未写入系统剪贴板。1100×800 亮色键盘操作，由旧回复切到用户消息，补读 1 次、取消 1 次、只写新消息，时间随操作栏出现，反馈结束后隐藏。390×800 暗色补入早页后原行归属改变，取消 1 次、写入 0 次。两档页面无横向溢出，截图仅目视。窄屏沿用精细指针，未冒充触屏。
- [x] 585-suite.log 四文件 109 项通过。清理测试中两个未使用的形参后 585-static.log 定向 ESLint、Prettier、应用类型检查和 git diff --check 通过。
- [ ] 无法撤回已经交给操作系统的写入。无法检测外部程序、其他页面或第三方直接调用浏览器 API 的写入。

## 586. FC20、FC27 复制时核对完整回复

- [x] 586-red.log 两项反例。接口返回记录拆分后只匹配到末尾轮次，或缺少原回复里的部分已知消息，旧实现仍复制剩余文本。补读完成后核对所选行的可靠消息身份，发现缺失时沿用现有失败提示并保留剪贴板。实时记录只有轮次和临时 ID 时仍允许同轮次落库后改变 ID。不按文本匹配。
- [x] 586-suite.log 四文件 114 项通过，包括上一节清理后的测试、历史分页、消息操作、审批与剪贴板辅助函数。覆盖补读完整、分组拆分、消息缺失和临时 ID 替换。586-static.log 定向 ESLint、Prettier、应用类型检查和 git diff --check 通过。
- [ ] 真实多设备同时刷新、原生系统剪贴板并发未复核。FC31 暂停，T08 未关闭。

## 587. T08 本地抽查与 T02、T06 证据核对

- [x] 按 FC20、FC27 与既有交互验收记录更新 T02。按 §237、§464、§568–569 更新 T06 前端门禁。接受状态未知且符合条件时允许明确放弃跟踪，已接收但没有终态继续阻止。附件不迁移。
- [x] artifacts/acceptance/conversation/587-suite.log 定向回归 13 文件 491 项通过，含模拟数据和 jsdom 伪元素提示。587-scope.json 与 587-review.md 记录范围及限制。
- [ ] T08 尚未完成，真实恢复、设备和外部插件矩阵仍开放。音频文件名链接与下载指向同一资源，保存能力需要保留，呈现调整待确认。本轮没有产品代码变更和新增截图。FC31 继续暂停。

## 588. 消息、代码块和只读快照的复制权限等待

- [x] 588-red.log 复现三项失败。消息卸载后复制权限被拒绝仍执行 DOM 备用复制，剪切后旧请求报错，以及新复制后旧请求成功仍显示已复制。操作失效时释放剪贴板观察，取消旧请求的备用复制与界面反馈。代码源变化、只读记录或诊断变化同步释放对应按钮。
- [x] 588-suite.log 四文件 264 项通过，包括模拟权限、剪切、卸载、代码与快照变化、审批和原有备用复制。日志含 jsdom 伪元素提示。588-scope.json 对照 §587 共六个前端文件变化。588-final-static.log 定向 ESLint 零警告、Prettier、git diff --check main、tsc -p tsconfig.app.json --noEmit 通过。
- [ ] 已交给操作系统的写入无法撤回。未实测系统剪贴板权限弹窗、外部程序并发或新视觉截图。首屏 FC31 继续暂停。音频下载行未改变，T08 尚未关闭。

## 589. FC22 插件控件挂起时完成宿主操作

- [x] 589-red.log 复现发送、停止和模型三类控件恢复后仍禁用。Suspense 隐藏期间会清理布局副作用但保留组件状态。保留禁止隐藏控件派发的判断，已开始的操作仍结算本次展示状态。恢复后可再次点击，失败提示可见并在重试时清除。未把提交、停止和配置状态交给插件。
- [x] 589-suite.log 六文件 280 项通过。含受控挂起、隐藏期间保存的回调、内置按钮回退、失败重试、主聊天和三类模型入口。含预期的异常渲染日志和 jsdom 伪元素提示。589-static.log 两文件 ESLint 零警告、Prettier、git diff --check main 和应用 tsc --noEmit 通过。589-scope.json 对比 §588 只变更新版控件及其测试。
- [ ] 本次为 React 组件模拟，未新增真实浏览器截图。OpenUI 产物缺失，实际外部插件组合、FC22 与 T08 仍开放。音频下载行保持不变，FC31 暂停。

## 590. FC07 历史输入返回前的光标移动

- [x] 590-red.log 五项复现。历史翻查在途时，点击编辑区、左右键、Home、End 只移动光标且不选中文字，原实现仍以历史覆盖当前草稿。现在沿用 §584 的延期结果，光标移动后暂不插入，再按 ↑ 复用已读文本，↓ 返回草稿。不拦截原生按键。
- [x] 首轮模拟仅改变隐藏 textarea，焦点同步时四项位置断言失败。最终用可见 Lexical 文本节点的 DOM Selection 检查光标，隐藏框只核对草稿值。590-caret.log 五项通过。590-final-static.log 定向 ESLint 零警告、Prettier、应用 tsc --noEmit 和 git diff --check main 通过。590-scope.json 对照 §589 仅新版输入区与测试变化。
- [x] 590-serial.log 五文件串行 221 项通过，含主聊天、输入区、指令、召回分页和传输。保留原超时及断言。
- [ ] 590-final.log 双 worker 与静态检查并行时，两项主聊天测试未及时找到输入框、工作区。串行未复现，未确认并行失败根因。未实测 Safari、原生输入法和真实设备。FC07 和 T08 保留，FC31 暂停，音频下载行未改。

## 591. 主聊天集成测试按需模块等待

- [x] §590 两个并行失败的测试时序已复现。591-before.log 与 591-after.log 对应两份合成测试副本，对输入区和工作区实际模块各增加 1250ms 模拟加载延迟。原测试在输入区开始加载约 9ms 后查询文本框，工作区查询早于导入工厂执行约 11ms。改前两项都失败，改后都通过。临时测试移出 console，保留为 591-\*.probe.tsx.txt。实验可解释同类失败，未追溯 §590 当时的精确耗时。
- [x] 591-scope.json 对照 §590 仅变更 ChatNext.test.tsx。在外层页面加载完成和实际点击工作区后，分别在 act 中等待对应模块，继续检查可见控件和引用插入。没有扩大查询超时或改变产品加载顺序。591-suite.log 五文件双 worker 221 项通过，保留 jsdom 伪元素提示。591-static.log 定向 ESLint 零警告、Prettier、git diff --check main、应用 tsc --noEmit 通过。
- [ ] 本轮无产品改动，未验证设备、真实外部插件或新增页面截图，T08 仍开放。FC31 按要求暂停。

## 592. FC19、FC24 普通文档的窄屏下载与文件名换行

- [x] 本地 5176 内置浏览器，实际只读查看器和主聊天时间线，合成数据见 592-sample.html.txt。320 宽只读英文长 PDF 名称原先最后一行仅有 f。普通文档名增加下划线后的软换行，480px 及以下显示下载图标，保留完整名称与下载路径。长名称超过 512 字符沿用原换行，避免生成过多节点。音视频和图片仍保留原有下载展示。
- [x] 屏幕截图现场对比。320 宽只读首项文件名列由 120 增至 168px，五行变三行，文件卡片可用宽度与滚动宽度均为 251px。1440 宽保留文字按钮。390 暗色 Tab 聚焦完整下载名称，Enter 模拟失败显示错误并保留焦点，页面和三个文件卡片均无横向溢出。320 主聊天中正文与附件分离，思考、工具及进度文字折叠为一个入口。展开时通过 provider_type 和终态标识的合成 650ms 显示 0.7 s，未提供整轮计时不推断总耗时。首次误用收件箱 thinking 数据格式，改用主聊天 reasoning 后复验。
- [x] 592-suite.log 三文件 241 项通过，含带连续下划线的名称、预览与下载参数。592-static.log 定向 ESLint、Prettier、应用 tsc --noEmit、git diff --check main 通过。测试页已移出 console。
- [ ] 无真实设备和系统保存验证。音频下载行仍待确认。FC19、FC24 和 T08 未全部完成。FC31 继续暂停。

## 593. FC19、FC24 长思考详情可独立滚动

- [x] 只读核对 app/chats/utils.py、runtime/envelope.py、runtime/backends/execution.py 与 inbox_trace_store.py。主聊天使用 reasoning，收件箱保留会话原始 thinking 块并在投影时转换。§592 误混两类样例造成的原始 JSON 未作为新协议处理。
- [x] 593-red.log 原工具详情用例通过，思考缺少独立滚动区域。新版 TraceCard 对思考复用 ToolSection，沿用 40dvh、360px 和可用容器高度限制。只在溢出时增加 Tab 停靠，收起后断开观察。
- [x] 593-sample.html.txt 为合成百段记录，内置浏览器现场截图对比，非真实对话。390×844 暗色主聊天时间线展开后答案顶部 y 从 3383.82 到 546.79，详情高 338。1440×900 亮色只读收件箱从 3406.82 到 592.20，详情高 360。两处按 End 后滚动位置分别为 2837 与 2814.5，可见第 100 段，答案顶部未移动，外层 y=0。桌面重新收起后答案保留。临时入口已移出 console。
- [x] 593-suite.log 三文件 249 项通过，含模拟 ResizeObserver 和 jsdom 提示。593-static.log 两文件 ESLint 零警告、Prettier、git diff --check main 和应用 tsc --noEmit 通过。
- [ ] 未在真实长流或触屏设备复验。T08 仍开放，FC31 继续暂停。

## 594. T03 快捷命令与插件提交的版本切换检查

- [x] ActiveConversation 接入的快捷指令和插件提交经过 activation 准备检查、execution 提交与跟踪。停止、恢复、追加、审批、工具控制、后台停止以及创建、附件、录音与配置各有在途登记。
- [x] ChatNext.test.tsx 新增两条受控传输回归。上下文 /compact 和插件 /skills 提交后，等待响应、执行中、消息结束但停止未确认时均禁止切换。确认停止并核对空闲后可切换。不同 chatId 共用 sessionId 不共享在途记录，插件错投被拒绝。
- [x] 594-check.log 两条定向通过。594-suite.log 含上述用例，22 文件 544 项通过，有 jsdom 提示与异常路径日志。594-static.log ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。594-scope.json 对比 §593 仅新增测试变化。
- [ ] 未发送真实命令。无法证明后端对相同 session_id、user_id、channel 的区分，也不覆盖插件自主请求。真实恢复和 T08 仍开放。音频文件名链接与下载行的精简待确认，未修改界面。FC31 暂停。

## 595. T05 新建任务与路由意图隔离

- [x] 595-red.log 复现 /chat?q=previous 在编辑器确认前点击新建仍向新草稿传入 previous。ConversationRoute 对显式新建与正常接收复用清理 q 的逻辑，保留其他查询参数、hash 和导航 state。旧回调不能改写新草稿或跳转。
- [x] 595-flag-red.log 复现从其他页进入新版后 qwenpaw_pending_new_chat 仍为 1。原版 ChatSessionInitializer 会读取并触发新建。仅 NextRouteContent 挂载时清理标记，直接进入原版仍由原版处理。未改动原版组件。
- [x] 595-final.log 8 文件 226 项通过，含路由、版本宿主、侧栏、原版路由与草稿。测试使用 MemoryRouter 和页面探针，包含异常路径提示。595-final-static.log 两文件 ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。595-scope.json 仅两处新版路由源码与测试变更。
- [ ] 未新增真实浏览器或设备复验。浏览器禁用存储时无法清理标记。真实恢复、整体 T08 仍开放。首屏 FC31 继续暂停。

## 596. T05 连接清理与文件预览

- [x] 596-red.log 四文件中六项失败。HTTP 403、503、后台输出 502 的原始错误被取消异常覆盖，拒绝提交后等待取消时连接未断开，错误 SSE 未及时释放读取锁，旧文件预览返回后仍在读取。
- [x] transport/stream.ts 为未读取的响应统一发起取消并处理拒绝，不等待底层传输完成。已经获取 reader 的流在 finally 中释放锁。runtime/execution.ts、transport/backgroundTasks.ts 与 ConversationFilePreview 复用清理逻辑。旧预览不读正文，错误与非文本预览释放未用响应。HTTP 分类、未知不重发、销毁不发 stop 保持不变。
- [x] 596-green.log 四文件 100 项通过。追加非文本预览 200/404 和不发 stop 断言后，596-suite.log 主聊天、runtime、transport 和文件预览 25 文件 505 项通过，含预期异常用例日志。本轮范围见 596-scope.json，共八个新版前端文件。596-static.log ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。
- [ ] 模拟 ReadableStream 测试，不证明服务器端连接回收时间。未新增浏览器与设备实测，全局监听和资源释放总项仍需复核。首屏 FC31 暂停，T08 继续。

## 597. T05 重复会话访问和页面资源释放

- [x] 核对 ConversationRoute 的侧栏事件、ActiveConversation 的宽屏和工具栏事件、ConversationTimeline 操作区、输入区拖放和语音、消息目录、后台任务、引用解析与 useSteerSync 的监听注册和清理。引用解析通过 AbortSignal 移除捕获监听。ChatNext 按 visit 卸载页面，activation.dispose 释放附件、草稿、分叉和运行时。ConversationAttachmentImage 在 effect 清理中回收对象地址。
- [x] ChatNext.test.tsx 增加 StrictMode 下同一 runtimeSessionId 的 A → B → A 回归。三次模拟图片上传均保持在途，离开后信号取消、租约清空，迟到响应未还原旧附件。核对预览 URL 每个只回收一次，宽屏和拖放使用对应的事件、回调和捕获参数解绑。每次 focus 只刷新当前会话的追加回执一次，卸载后不刷新，无发送及停止请求。
- [x] 597-check.log 单项通过，追加监听身份和在途检查后 597-suite.log 12 文件 439 项通过，含 jsdom 样式提示和预期异常用例日志。597-static.log ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。597-scope.json 对比 §596 仅 ChatNext.test.tsx 变化。
- [ ] 本次使用模拟上传、事件和 URL API，未重做原生系统拖放、浏览器内存采样或外部插件自注册事件验证。真实插件与设备矩阵仍归 T08，FC31 暂停。

## 598. T07 控件在点击期间被替换或隐藏

- [x] 对照原版 Chat/index.tsx 和新版 orderedPluginItems、ConversationMessagePlugins、ConversationToolRenderer。右侧页头、输入前缀和消息前后插槽按 order 升序，默认 100。actions 和 requestActions 沿注册顺序，同名工具与卡片最新注册生效。只读工具仅用当前注册的快照。新增覆盖与控件的同目标最新优先、隐藏、卸载恢复和异常回退规则见方案及 §284。
- [x] 598-red.log 三个目标六个失败断言。点击捕获阶段隐藏发送、停止、模型选择后，内置及异常回退按钮仍执行旧操作。ConversationComposerControl 用同一函数选择渲染时和点击时的注册项。只有本目标注册项仍一致才执行内置动作。补测改动其他目标不拦截当前操作。未改原版、注册接口或命令所有权。
- [x] 598-check.log 初次修复 12 项通过。598-suite.log 双 worker 与静态检查并行，主聊天 71 项失败，首两项相对路径预览超过 15 秒，后续有找不到按钮或编辑器等错误。未调整超时和断言，同一组串行 598-serial.log 与双 worker 单独复验 598-recheck.log 各 28 文件 559 项通过。598-static.log ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。598-scope.json 仅控件和测试两个文件变化。
- [ ] 并发失败未稳定复现，不能确认全部原因。本轮 jsdom 使用合成插件和真实 registry，未实测第三方安装组合、真实设备和服务端操作。T07 整体验收与 T08 仍开放，FC31 继续暂停。

## 599. T04 同名快捷指令和插件卸载

- [x] 只读核对 main:console/src/pages/Chat/index.tsx 903、4964–5026、5306、5433。保留宿主与后端指令、Loop、可用技能按名称排序和原生后端插件建议追加规则。内置保留字与模式名排除冲突技能，插件同名项保留。@ 仍按当前项目和会话按需查询，支持注册的其他触发器，不改变发送协议。
- [x] 599-red.log 五项失败。插件与内置同名时按注册身份和注册内出现顺序区分。选择时复查建议来源，阻止同一事件内已卸载插件的 Enter、Tab 和点击补全。单个建议属性读取错误只影响该条，复用原目录审计。公开触发器类型不变。
- [x] 599-ui.log 使用真实输入组件和注册表、模拟目录。两个插件同时追加 /compact，移除第一个后，原选中第一项时高亮清空且 Enter 保留 /comp；选中第二项时高亮跟随，Enter 补全 /compact 和尾空格，无自动发送。含其他目录用例共 23 项通过。
- [x] 599-static.log 一处 no-unexpected-multiline，拆开注册表读取后 599-final-static.log 定向 ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。599-final-suite.log 输入区、主页面、目录、原版模式与键盘工具、技能 API 共 12 文件 434 项通过，含预期异常回退日志。599-scope.json 对比 §598 共五个新版文件。
- [ ] 实际安装模式、业务技能、原生输入法和设备仍需验收。本次未新增浏览器截图或发送业务请求。T08 保留，FC31 暂停。

## 600. T04 历史输入召回的取消与失败重试

- [x] 只读核对 app/chats/api.py 的 user-messages 索引与原文读取，沿用 agentId、chatId、message_id。600-red.log 八项失败。模拟取消后到达的目录或空正文仍触发下一个读取，缺失消息身份会拼出错误路径，错误正文类型会先移动历史位置再抛错。
- [x] 新版 transport/inputRecall.ts 在目录与正文请求前后核对取消信号，返回共享读取器前验证消息 ID、分页游标和正文类型。空文本仍可正常跳过。拒绝无效结果后重复方向键可读原消息。输入区不展示原始接口错误，改用七种语言的重试提示。未改动原版读取器。
- [x] 600-check.log 24 项通过。追加重复游标和多语言检查后，600-suite.log 中插件注册用例的引用稳定性断言失败。原等待条件在目录未返回时也成立，改为观察到模式目录和具体技能后再比较，保留引用断言。600-final.log 九文件 277 项通过。600-static.log 定向 ESLint、Prettier、git diff --check main 和应用类型检查通过。600-scope.json 共 13 个新版实现、测试和多语言文件变更。
- [ ] 模拟输入法事件及迟到响应不证明设备和 Safari 的事件顺序，FC05、FC07 和 T08 仍开放。未触发真实发送或修改后端，FC31 继续暂停。

## 601. T08 其他后端发送准备与原生偏好隔离

- [x] 601-review.md 记录本地评审。601-red.log 模拟存储拒绝读取，复现其他后端无故依赖原生思考配置。按需读取模型键后，601-suite.log 三文件 116 项通过，格式化后 601-static.log 静态检查通过。
- [ ] 未验证实际多后端整页受限存储。音频行未改，T08 未关闭，FC31 暂停。

## 602. T08 固定工作区联合回归与只读数据核实

- [x] 602-scope.json 对比 §601 的 354 项摘要无变化。console 下取 git diff --relative --name-only --diff-filter=ACMR main 和 git ls-files --others --exclude-standard 的 src 测试文件并去重，602-files.txt 共 104 个 .test.ts/.test.tsx。vitest run --maxWorkers=2 通过 2418 项，见 602-regression.log。包含模拟插件渲染失败输出与 jsdom 伪元素提示。
- [x] 同样参数复跑 §12 十文件基线，602-main.log 287 项通过。ChatPage.coverage.test.tsx 在两组中都运行，结果不相加。未执行全仓构建或 CI。
- [x] 本地 8004 的 /api/loops 三个模式均为 builtin。qwenpaw-openui/frontend/dist/index.js 缺失。核对 console.py 后只 GET /api/console/inbox/events，限定 heartbeat、cron，排除社区查询。602-inbox.json 记录总数 0。未创建任务、标记已读或写入业务数据。
- [ ] 收件箱原有详情会对未读通知调用 markMessageAsRead，独立 InboxExecutionViewer 只传入轨迹读取源。本次没有可用轨迹，不能判定真实轨迹验收通过。真实插件、设备、恢复、视觉与完整评审仍有缺口，T08 未关闭，FC31 暂停。音频行未改。

## 603. 子智能体只读预览在加载期间可关闭

- [x] 603-red.log 记录只读历史内容挂起时，原 Suspense 边界把整个抽屉替换为侧栏文字，找不到 dialog，用户无法取消预览。侧栏立即挂载 SubagentHistoryPreview，将惰性导入缩到 ReadOnlyConversationViewer，抽屉内复用 ReadOnlyPreview。重试将焦点转到标题。关闭不取消浏览器模块加载，迟到内容不会重新挂载已关闭的预览。
- [x] SidebarSessionList.test.tsx 改为使用真实预览外壳和 OsDrawer，模拟归属查询、列表行和历史内容。覆盖挂起时 Escape 关闭、焦点回原入口、迟到不重新打开、不导航主聊天。列表重排、移除、主动转移焦点和切换智能体用例复验通过。603-suite.log 四个文件 235 项通过，动态导入报错为文件预览故障注入。603-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。603-scope.json 相比 §602 仅上述三个前端文件变化。
- [ ] 本次是 jsdom 回归，真实浏览器侧栏菜单、虚拟滚动和触屏未复核。真实子智能体轨迹、T08 仍开放。FC31 继续暂停。

## 604. 侧栏子智能体预览菜单和抽屉的浏览器验证

- [x] Chrome 扩展无法创建临时标签，使用内置浏览器。604-sample.html.txt 在已有 5176 渲染真实 SidebarSessionList、虚拟列表、SessionItem、SessionActions、OsDrawer 和历史查看器。使用隔离偏好和合成的 Alpha、Beta 两个子任务，两个 chatId 不同，sessionId 同为 same。模拟归属解析和历史，fetch 不访问业务服务。
- [x] 默认桌面视口按 Enter 打开 Alpha 更多操作，焦点到查看只读执行历史。Enter 后焦点进入加载中的抽屉。Escape 后焦点返回 Alpha 更多操作。计数 resolve=1 aborted=1 history=0 select=0。再次 Enter 打开菜单并选择预览，读到 alpha 历史，Beta 置顶，Alpha 从第一行移到第二行。Tab 后 Escape 焦点仍在第二行 Alpha 更多操作，resolve=2 aborted=1 history=1 select=0。
- [x] 390×844 暗色视口同样验证。底部菜单先聚焦关闭，Tab 到查看只读执行历史。首次取消和二次重排后关闭计数同桌面。查看了菜单、焦点和抽屉截图，焦点环可见，快照、刷新、复制及正文在视口内。视口已重置，临时标签和页面已清理。
- [ ] 本次为组件组合和合成数据，未核对真实触屏、长列表滚动出可视区、真实子任务轨迹或完整应用宿主。未修改生产代码。T08 开放，FC31 暂停。

## 605. 设计稿消息对照与虚拟列表焦点验收

- [x] 对照 Alibaba Done 的思考中、思考执行中、展开已处理及重新编辑画板。设计稿主色文字 #001121，步骤与用户时间 #7F8C99，完成图标 #14B8A6，14px/20px。605-sample.html.txt 为合成消息和耗时，内置浏览器桌面浅色及 390×844 暗色。四步仅一处用时 8分 54秒，展开思考和三个工具，最终回答保留。下一轮纯文本无摘要。桌面时间与操作随悬停或焦点出现。
- [ ] 现状展开相邻步骤约 42px，设计稿约 32px。宿主显示工具类别和逐行已完成，设计稿用青色勾和缩进。现有桌面用户时间在复制后，助手时间在复制前，设计稿时间位置均相反。样例未挂整页主题，不能将样例继承的 16px 视为整页字号。视觉调整待确认，未改消息分组、操作和音频行。
- [x] 605-list.html.txt 内置浏览器合成会话。9 条置顶后原入口在 y=426–458，列表显示 y=82–347，Escape 仍聚焦被裁剪按钮。50 条置顶后原行卸载，原逻辑正常回退。605-red.log 上下越界 2 项失败。侧栏关闭时检查滚动视口和吸顶标题，保留用户新焦点。修复后复验 9 条置顶回到可见历史对话，Beta0 仍为首行。再次打开 Beta0 后 Escape 回原入口，主会话选择次数 0。临时页面已清理。
- [x] 605-suite.log 三文件 229 项通过。605-static.log 定向 ESLint、Prettier、git diff --check main 和应用类型检查通过。605-scope.json 对比 §603 仅侧栏和测试变化。未实测吸顶分组遮挡和真实触屏。T08 保留，FC31 暂停。

## 606. 追加输入跨页收敛与折叠边界

- [x] 只读核对 app/chats/steer_store.py 和 api.py。历史回执由页内消息和轮次尾部确定，按轮查询则可返回整轮已应用消息。606-red.log 两项复现，回到最新时，先前页已核对或迟到的追加消息会拼到最新回答末尾。606-window-red.log 增加同轮其他页的回执，首轮修复仍失败。
- [x] historyWindow 汇总保留页回执，主对话在页面就绪时同步窗口。steer 按 turn_id 和 client_message_id 移除已离开窗口的历史回执，历史发起的状态查询仅补充当前页集合中的回执，保留本地待核对记录。覆盖失败刷新、刷新前后核对、同轮跨页、未决记录不自动重发。606-final.log 五文件 167 项通过。
- [x] 工具调用与返回之间有追加输入，之后有思考和最终回答时，主聊天及只读查看器均保持追加和答案可见，两段折叠仅显示一次整轮时长。606-view.log 测试默认翻译未插值，接入中文资源后 606-view-final.log 167 项通过。606-final-static.log 六文件定向 ESLint、Prettier、git diff --check main 和应用类型检查通过。606-scope.json 记录范围。
- [ ] 本次为模拟历史、回执和组件验证，未发送真实追加请求。无指定轮次的实时状态轮询和后端 B07 行为未变。未修改视觉方案。T08 保留，FC31 暂停。

## 607. 追加指令的当前轮次优先级与历史回执归属

- [x] 607-red.log 四项反例。历史已接收或缺少消息的已应用回执先进入列表时，当前新指令可能一直得不到核对。同轮历史查询漏掉新提交的第二条指令，且已接收的本地回执可能随页面移出而消失。优先核对未决提交及当前执行轮次的已接收指令。历史页仅回显已接收状态时保留实时跟踪，终态进入历史后可随页释放。
- [x] 607-green.log 首轮 53 项通过。补测实时先到、历史后到，607-order.log 复现同轮窗口外回执混入。改为按轮判断是否有历史页参与，核对时按当前跟踪的 turn_id 和 client_message_id 过滤，统一发布状态和回执。未按 sessionId 或文本去重。
- [x] 607-suite.log 实际六文件 173 项通过，含 steer、conversation、historyWindow、useSteerSync、steerProjection 和 ChatNext。额外指定的 activation.test.ts 不存在，未单独执行该文件。607-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。607-scope.json 仅新版 steer.ts 和对应测试变动。
- [ ] 模拟状态与提交接口，未向真实会话发指令。首次无目标轮次的状态发现仍按既有后端接口处理。未改后端和消息样式，T08 保留，FC31 暂停。

## 608. T03 手动重连与在途状态查询

- [x] 608-red.log 复现刷新状态晚于重连，旧查询报错或返回 idle 覆盖正在输出的状态。重连获准后取消旧查询，流结束仍核对后端，不重发或停止。608-check.log 两项定向复验通过。补测版本切换拒绝重连时保留有效查询。
- [x] 608-suite.log 运行时、传输、版本宿主与 ChatNext 共 30 文件 671 项通过。608-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。608-scope.json 相对 §607 仅新版 execution.ts 和两个测试文件变动。
- [ ] 模拟传输，真实断线恢复和 T08 尚未完成。消息视觉方案待确认，FC31 继续暂停。

## 609. T04 / FC07 焦点转到发送按钮时保持草稿

- [x] 609-red.log 模拟按 ↑ 后聚焦发送按钮，历史结果迟到，点击发送的回调收到 old message，预期 unsent draft。编辑器失焦时更新选区版本，复用已有的延迟翻查结果处理。没有改提交协议和输入历史存储。
- [x] 609-suite.log 新版输入区及 ChatNext 9 文件 346 项通过。覆盖发送内容、焦点离开再返回、再次 ↑ 复用结果不跳条、↓ 恢复原草稿。609-static.log 定向 ESLint、Prettier、git diff --check main 和应用类型检查通过。609-scope.json 相对 §608 仅 ConversationComposer.tsx 与测试变动。
- [ ] jsdom 和模拟的输入历史、发送回调。未发真实请求，原生 IME、Safari 及 T08 仍待验收。FC31 继续暂停。

## 610. 消息区视觉优先

- [x] 新版主聊天及共享执行查看器沿用主题正文 14px，工具 13px 灰蓝，完成状态改用勾并保留读屏文本。桌面用户时间在操作前，助手时间在操作后，显隐跟随操作。不改背景、执行分组、附件下载或持久化。
- [x] 610-sample.html.txt 为本地合成数据。内置浏览器桌面浅色与 390×844 暗色对比，连续步骤从 42px 到 32px。失败状态保留文字。窄屏长文件名展开时勾曾单独换行，修正后两行文件名旁显示勾，页面宽度与滚动宽度均为 390px。
- [x] 610-final.log 5 文件 356 项通过，随后仅调整长文件名样式并浏览器复验。610-static.log ESLint、Prettier、git diff --check main、应用类型检查通过。610-scope.json 仅 4 个新版组件样式和测试相关文件变动。
- [ ] 样本未挂完整页面，真实会话及全页视觉验收仍待继续。FC31 暂停。

## 611. 新版路由输入区与模型入口视觉复验

- [x] 611-sample.html.txt 使用 ConversationRoute、主题与内存路由，模拟会话、配置、插件及网络，不含主应用侧栏。对照桌面及 390px 暗色样本。顶部导航与工具增加组间距。输入区沿用主题阴影，审批入口保留状态色并去除彩色外框，窄屏 Loop 保留图标与名称提示，错误提示紧邻重试按钮。
- [x] 在 320×690 长模型和审批读取失败样本中，展开设置由三行变为两行，节约 36px。760px 检查模型全名提示。窄屏模型弹窗原先二次截断，已改为完整换行。无思考选项时名称和箭头共用一行布局，长标题两行，文本容器 scrollWidth 与 clientWidth 均为 209px。支持思考调节时保留滑块与重置。320 和 760px 验证合成插件隐藏模型控件无占位。
- [x] 611-final.log 覆盖输入区、展示插件和 ChatNext，14 文件 414 项通过。611-final-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。611-scope.json 相对 §610 仅新版页面、输入区及其测试 7 文件。
- [ ] 实际插件组合、原生触屏设备与真实多后端模型配置仍待验收。未向真实会话发消息或修改业务配置。T08 开放，FC31 暂停。

## 612. 主聊天用户音视频与相邻消息间距

- [x] 612-sample.html.txt 为合成路由数据，静音 WAV、已有 video-257.mp4、普通文档。第一次误用收件箱 data 块，在主聊天显示原始数据，按主聊天 audio 与 file/source 格式更正样本。未添加协议兼容层。
- [x] 单个用户音视频预览在鼠标设备悬停或焦点进入时展示文件名和下载图标。宽度至少 640px 的对话视口将其排在播放器旁，较窄时保留行高避免跳动。多附件、预览失败、下载中和失败保留可见操作。原生链接与下载逻辑保留。820px 浅色 WAV 首条回复 y=246.8→210.8，移入移出保持不变。740px 暗色视频 y=381.8 稳定，340px 暗色长文件名和双录音可见。680px 暗色损坏音频 Tab 到下载，保留重试按钮。
- [x] 612-suite.log 首轮普通文档 title 影响原用例且新测试引用了未定义翻译实例，分别收窄与修正。612-regression.log 复现预览失败时更换 Ant 按钮类型导致重挂、焦点丢失和原按钮下载失效。保持同一媒体类型的按钮稳定。612-fixed.log 查看器、消息流、ChatNext 共 5 文件 357 项通过。612-static.log 定向 ESLint、Prettier、git diff --check main 及应用类型检查通过。612-scope.json 相对 §611 仅 3 个前端文件。
- [ ] 浏览器为桌面指针和模拟窄屏，触屏常显规则未用真实设备验证。下载测试核对链接触发，未实测系统落盘。T08 开放，FC31 暂停。

## 613. 执行详情区分输入输出与长日志键盘验收

- [x] 内置工具详情原有滚动区 aria-label 无可见标题。613-red.log 先验证不可见，再在内置工具详情显示本地化输入与输出标签，置于可滚动内容之外，避免读屏重复。宽屏左栏，窄屏上下排列。保留工具自身耗时和失败提示、整轮折叠和最终答复，未为无总耗时的请求推算整轮耗时。
- [x] 613-sample.html.txt 为合成 ChatNext 路由，十次工具、两段进度、一次失败、220 行日志。930、340 和 370px 检查宽窄显示。370×780 暗色完整视口下 Tab 进入输出区后外层偏移 112，Page Down 后仍为 112，内部 0→292，输出区 y=282–594 在消息区 y=61–606 内。另一轮 End 内部到 4548.5，外层仍为 112。无横向溢出。
- [x] 613-suite.log 5 文件 357 项通过。613-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。613-scope.json 相对 §612 仅新版 ExecutionViewer、样式和测试。
- [ ] 浏览器裁剪截图时观测到消息视口高从 545 短暂变为 14、内容高从 1154 变为 4574，恢复后工具输出被裁剪。全视口下快速展开与键盘操作未复现，未修改滚动逻辑。真实设备极端尺寸切换待验。T08 开放，FC31 暂停。

## 614. 触屏消息操作与长插件名称排版

- [x] 614-sample.html.txt 模拟十轮 ChatNext、配置、能力检查与失败提交，未请求真实分叉。浏览器模拟触摸，350px 浅色中文、320px 暗色俄语。用与页头一致的 Ellipsis 代替每条消息下的文字描边按钮，44×44px。时间与操作同步显隐。Tab 进入复制、Escape 回消息操作，分叉确认初始焦点取消，取消后回消息操作。
- [x] 复用 528-sample.html.txt 合成插件。320px 暗色下，单个长文字按钮展开前后下一条回复 y=112→180。调整触摸布局允许普通插件按钮文字在内部换行，稳定后重复开关及切至下一行 y=112，插件按钮 88×44px。隐藏插件后入口消失，无动作时保留时间。
- [x] 614-suite.log 新断言在 jsdom 桌面隐藏元素上读到空可访问名称。改测 aria-label、title 和装饰图标属性，实际名称用浏览器角色定位核对。614-final.log 11 文件 433 项通过。后续仅调整插件布局样式，已用浏览器复验。614-static.log 定向 ESLint、Prettier、git diff --check main、应用类型检查通过。614-scope.json 相对 §613 仅新版 ConversationTimeline、样式与测试。
- [ ] 模拟触摸不覆盖真实设备。任意自定义插件、多项超宽操作及放大字号下仍可能换行。T08 开放，FC31 暂停。

## 615. T08 六项横向架构核查与补验（2026-12-16）

本地专项核查结论为 REQUEST CHANGES，验收未完成。沿用 v2.4、main 功能保留清单与既有实施顺序，当前仍优先页面完整性与视觉，FC31 继续暂停。以下勾选仅表示对应的证据已取得。缺陷与补验留在原任务内，不修改既有通过记录的验证范围。

基线为 feat/unified-conversation-ui，HEAD 与 main 同为 3585145b。对照 artifacts/acceptance/conversation/614-scope.json，131 个跟踪变更、223 个新增文件（排除 artifacts），console 哈希差异 0。本次按入口追踪，未逐文件全审。下文路径相对 console/src，R 指 features/conversation/runtime，A 指 pages/ChatNext/ActiveConversation.tsx。复跑 R 下 steer、conversation、execution 三个测试文件共 109 项通过，git diff --check main 通过。另以临时 Vitest 用例验证第 3 项，模拟传输，无真实发信，用例已清理。

### 1. SDK 依赖隔离（FC19、FC21、FC22）

- [x] 已核查。按 tsconfig.app.json 解析本地 TS/TSX 静态、字面量动态和显式类型导入，单独排除 pages/ChatNext/ConversationRoute.tsx:38 的原版 ChatRouteGate。以 R/conversation.ts、composer/ConversationComposer.tsx、ExecutionViewer.tsx 各自为根，未发现通至 @agentscope-ai/chat 的本地导入链。原版页面及 conversation-host/legacyComposerState.ts:1 的 SDK 类型仍保留。
- [ ] 实际隔离缺口。ChatNext → A → ConversationTimeline → ConversationToolRenderer → ConversationLegacyToolRenderer → plugins/PluginContext.tsx:90–91 动态加载两条分支。hostSdk/install.ts:49 → hooks.ts:13,46 直接依赖 SDK 会话 Hook。registerBuiltinCards → ToolCards/shared/DefaultBlock.tsx:14、MediaPreview.tsx:9 及 components/Chat/MediaDownload/index.tsx:13 分别使用 Markdown、Attachments、DefaultCards。屏蔽 SDK 解析将影响插件及卡片加载。另有 stores/sessionListStore.ts:13、pages/Chat 下 historyMessageWindowStore、sessionApi/index、turnUsage 的类型路径，不能据此认定运行时加载。静态扫描未覆盖任意外部插件、包内部或样式依赖。
- [ ] 补验。在独立新版入口禁止解析 SDK 及子路径，覆盖类型检查、懒加载、插件读当前会话、内置工具卡、媒体预览下载、输入与只读查看器。把原版会话读取限定在原版适配处，共享展示优先复用现有无 SDK 实现。保留原版、依赖和公开插件身份契约，复验原版可用。

### 2. 统一提交（FC06、FC13、FC17、FC20、FC22、FC25）

- [x] 已有共用链路。A:548,640,740,787,1094,1300,1419 覆盖程序化插件、欢迎页、消息提交、快捷命令及 Composer，均经 prepareSubmission、activation.submitInput、settle。R/activation.ts:239–306 捕获身份和附件、检查租约、分流普通发送与追加，普通发送经 submissionReceipt → conversation → execution，追加保留独立回执。欢迎页和指定命令要求空闲，复制与分叉不属于发送。引用 §527、§594、§608。
- [ ] 需补测。已有原生会话未跟踪活动执行、连接断开且两次均空闲时，activation:272 先查状态选路，execution:155–212 在可能异步的参数准备后再查准入。串行查询路径存在，尚无证据表明后一次可安全删除。按入口记录状态查询次数、顺序和请求身份，区分挂载、恢复、发送与终态查询。覆盖同步准备、慢插件期间 idle → running、unknown、重复点击、切换会话和迟到回执。断言同一意图至多派发一次、配置与附件归属正确、结算一次。仅对没有异步间隔且身份与状态仍有效的重复读取评估合并，保留必要复核。

### 3. Steer 目标稳定性（FC17，误投修复与剩余补验见 §616）

- [x] 已复现。复用 R/steer.test.ts 的 setup，先 refresh 得到可追加的 A，调用 submit 后让延迟的 status 返回同 scope、可追加的 B。观测到 transport.submit 恰好一次，turn_id 为 B，模拟回执使结果为 accepted。R/activation.ts:250–292 未传点击目标，R/steer.ts:266–303 直接采用查询结果。用户原本给 A 的指令可能进入 B 并按成功清空输入。§606–607 与 steer.ts:312 的回执校验覆盖派发后的归属，无法阻止此次误投。未声称真实后端发生过误投。
- [ ] 修复与回归。首次异步前冻结已知活动目标的 agentId、chatId、scope、turn_id，区分历史回执探测与活动轮次（steer.ts:132–179）。复核变更、结束、不可追加或查询失败时零派发，不降级普通发送，不自动重试，保留正文、引用、附件和等待期间的新编辑，提示用户重新确认。另测 A → A 仅发一次、初始未知目标、同 sessionId 不同 chatId、派发后断线按原身份核对。先补持久回归，再验证 Composer 和插件入口。

### 4. 职责与状态归属

- [x] A 负责展示、入口能力和参数准备，activation 负责页面访问周期、创建、准入与恢复，conversation 组合历史、实时记录、执行和回执，execution 持有请求与连接。§597 可复用访问切换证据。
- [ ] 理论风险。A 多处手动配对准备和结算，activation 与 execution 都观察执行状态，存在后续分叉风险。未确认第二份执行真源。以第 2 项的同意图跨入口测试验证，卸载后旧回调不得操作新页面，插件隐藏控件不卸载控制器。发现重复规则时优先收敛到现有所有者，不按行数拆层。

### 5. 流式计算（T08，独立于 FC31）

- [x] §542 的 360 条历史、Worker 120 段合成场景，按行优化后桌面与窄屏 P95 为 21/46ms，指标截至观察到 DOM 标记的动画帧。§543 补充旧状态释放。该证据不能说明数据计算已增量化。
- [ ] 已确认计算路径，耗时待测。R/conversation.ts:155–215,231–247 在 live 发布时重新 derive，调用窗口合并、工具关系投影和导航过滤。domain/executionEntries.ts:43,70 遍历记录。records 引用变化时 hooks/useConversationRows.ts:13–16 触发 domain/conversationRows.ts:27 再遍历。历史用量已有引用缓存。不可把每个网络片段等同一次发布或一次 React 提交。
- [ ] 补验时复用 §542，固定历史分别测纯文本、工具增量和回看，记录每次发布的各阶段次数、遍历条数、CPU 自耗时与 P95，另收 React Profiler 的行渲染与提交数据。核对顺序、展开状态和滚动锚点。取得实际热点证据再决定是否优化，不启动首屏工作。

### 6. 长期稳定性（T05、T08）

- [x] §542 四次离开均取消读取且未停止后端，§597 StrictMode A → B → A 覆盖在途上传、迟到响应、监听与预览 URL，§608 覆盖重连旧查询。核对 R/activation.ts:402、R/conversation.ts:349、hooks/useSteerSync.ts:72、composer/ConversationAttachmentImage.tsx:22 的释放入口。以上均为短程证据。
- [ ] 补测建议使用合成数据，持续流式 30 分钟、同 sessionId 不同 chatId 来回切换 100 次、断线恢复 20 次、重复展开与收起大工具输出、附件预览／重试／移除 100 次。分别在预热后、峰值、每批结束及卸载静置后记录活跃 Runtime、订阅、连接与 reader、定时器、缓存键数与字节数、Blob URL 创建和回收差额、堆保留路径。
- [ ] 通过条件为废弃访问无活跃资源或迟到写入，无重复发送、误停止或抢滚动，每个废弃预览地址只释放一次。区分当前会话、允许保留的有界缓存与废弃对象，多批静置后无随轮次持续增长的保留链。真实断线与长稳尚未验证，不据短测判定泄漏或通过。

本节仅登记前端证据和验收项，不增加跨版本交接、草稿持久化或后端变更，未改变默认版本门槛。

## 616. FC17、FC22 追加指令锁定已知执行目标

- [x] 616-red.log 复现四个失败。已知 A 后复核返回 B 或另一 scope 时仍被接受，Composer 与插件均可误投。只读核对 src/qwenpaw/app/chats/api.py:1150–1204,1213–1236，查询参数 turn_id 用于选取回执，响应顶层 turn_id 取当前执行控制器。POST 已拒绝非当前轮次，无需改动后端。
- [x] activation.submitInput 沿用首次异步前的会话快照，向 steer 传递点击时的状态。执行所有者固定 agentId、chatId，提交前比对 scope 与 turn_id。已知目标变化或结束时拒绝派发，不写未决标记，不自动重试，提示核对当前任务。未获知 Turn 的首次追加仍需实时准入。普通发送与配置路径不变。
- [x] 616-check.log 七项定向用例通过。再增加准入期间窗口重新聚焦并取得 B 的情况。输入框及程序化插件均拒绝误投，原文本与图片保留，用户再次主动提交才发给 B，图片只上传一次。包含不可追加、查询失败、显式重试与作用域变化。616-suite.log 八文件 351 项通过，含预期错误用例与 jsdom 样式提示。616-static.log 定向 ESLint、Prettier、git diff --check main、应用 tsc --noEmit 通过。616-scope.json 相对 §614 仅新版运行时、回执提示、两份测试和七种语言文件变化。
- [ ] 以上为模拟传输。真实跨轮竞态、引用与等待期间继续编辑的组合、同 runtimeSessionId 跨 chatId 的追加专项仍需补验。§615 其余门槛和 T08 保持开放，FC31 暂停。

## 617. 追加等待期间继续编辑及跨会话迟到响应

- [x] 补齐 §616 两项模拟验证。提交后、准入完成前继续编辑并加入文件引用。拒绝误投后检查新正文、app.ts 行号胶囊及原图片，用户明确再次发送才使用最新内容，无重复上传。两个 chatId 使用同一 runtimeSessionId、相同 Turn 字段，前一实例销毁后即使查询忽略取消并迟到返回，也没有提交或污染新实例的回执。新实例仅向自己的 chatId 提交一次。
- [x] 617-check.log 定向 4 项通过。整理测试夹具后 617-suite.log 两文件 121 项通过，含预期异常日志，ESLint、Prettier、git diff --check main 通过。617-scope.json 相对 §616 仅两个测试文件变化。
- [ ] 未在真实后端制造跨轮竞态。§615 其余核查、视觉与 T08 继续开放，FC31 暂停。

## 618. 执行步骤视觉核对

- [x] 618-sample.html.txt 为合成七步轨迹。桌面与 350px 截图比较，旧样式每行重复绿色勾和箭头，长文件名改变耗时位置。移除成功勾，保留读屏状态与运行、失败、未确认提示，工具耗时在行尾对齐。618-suite.log 两文件 239 项通过。中间版本悬停仍有箭头，按用户补充由 §619 取代。

## 619. 保留总折叠，简化单工具展示

- [x] 总折叠、总耗时和步骤数回退保持原有行为。子步骤不生成箭头，包括悬停、键盘聚焦及已展开状态。执行命令优先使用显式 title，缺少标题不把原始命令提升到摘要。内嵌 execute_shell_command 卡移除第二行标题、转圈和重复执行状态，保留工具管理、输入输出及插件操作。原版独立卡不受影响。
- [x] 一度误去掉单工具的总折叠，619-suite.log 46 项失败，过渡试验 619-second.log 仍有 1 项失败。按用户澄清撤回该分支及对应测试改写，恢复原分组、懒挂载与展开状态。619-corrected.log 两项新增用例把仅有参数误当执行中。补入实际运行状态的模拟输出，先核对待确认再核对执行中。
- [x] 619-sample.html.txt 使用合成历史，浏览器桌面与 350px 下见一个总折叠，展开后思考与命令各一行，悬停及 Enter 展开无子箭头，输入输出可读。临时入口已移除，视口已恢复。管理齿轮与原始展示模式由组件测试覆盖，未进行真实后台任务操作。
- [x] 619-final.log 主聊天、只读、插件与工具卡共 10 文件 430 项通过。619-static.log 定向 ESLint、Prettier、应用 tsc --noEmit 和 git diff --check main 通过。619-scope.json 对比 §617 有六个前端文件变化。T08 继续，FC31 暂停。

## 620. FC22 插件会话 Hook 独立于原版 SDK

- [x] 620-red.log 在安装公开 host 时禁止加载 SDK 主入口与旧会话 Context，复现 hooks.ts 顶层导入失败。改由原版懒加载适配页提供当前 SDK Context，沿用 Chat/ChatRouteGate 注册键，不改原版页面。Hook 订阅 ID，新版继续以路由绑定为准，命令式接口仍返回 runtimeSessionId。保留已有 use-context-selector 2.0.0 并在 console 声明直接依赖，未安装新包。
- [x] 620-check.log 五文件 135 项通过。620-suite.log 实跑七文件 197 项，包含真实 SDK Context 配合模拟路由门验证原版选择、清空、树外隔离，另指定的 PluginContext.test.tsx 不存在。620-static.log 发现 Context 写入类型不兼容，改为只在原版适配处通过受约束的只读选择器读取 ID，620-types.log 类型检查、ESLint、Prettier、git diff --check main 通过。
- [x] 620-final.log 扩展并发回归时原版懒加载未在默认查询等待内完成，339/340。路由测试显式等待动态导入结束后仍检查新版尚未加载、身份解析期间不得提前挂载。620-repeat.log 九文件 340 项通过，追加测试文件单独复验 ESLint、Prettier 和 git diff --check main。620-scope.json 记录本节范围。
- [ ] 620-imports.log 按 §615 路径复扫，排除原版 LegacyConversationPage。hostSdk/install 仅剩四条类型路径，ChatNext 还有 DefaultBlock、MediaPreview、MediaDownload 三个共享运行时依赖。尚未证明整个插件初始化链可在卸载 SDK 后运行。
- [ ] 侧栏独立重做与版本入口迁移按用户要求暂缓。useSidebarSessionListData 的刷新和删除路径调用 setSessions 后又调用 syncSessionsGlobal，SidebarSessionList 注入的 setSessions 也调用相同同步函数。ChatSessionInitializer 注册的 \_setLibrarySessions 未见卸载清理，可能保留已卸载实例。均为源码核查，未实测泄漏，未改原版接入及侧栏。FC31 继续暂停。

## 621. 共享音频下载与原版播放器分离

- [x] MediaPreview 从独立的 AudioDownload 模块取得下载行为，原版继续通过 MediaDownload/index 使用 DefaultCards.Audios 和原有导出。未改变下载鉴权、文件名、控件插入与清理。新增独立导入测试在 SDK 入口抛错时渲染原生音频和下载操作。
- [x] 621-suite.log 五文件 166 项通过，覆盖原版气泡、SDK 集成、工具媒体、下载与独立导入。621-files.log 本次四文件 ESLint、Prettier 和 git diff --check main 通过，621-static.log 应用 tsc --noEmit 通过。621-scope.json 相对 §620 四个前端文件变化。
- [ ] 621-imports.log 排除原版专属入口后，ChatNext 的本地 TS/TSX 静态与字面量动态链仍有 DefaultBlock 的 Markdown 和 MediaPreview 的文件卡引用 SDK。类型链与前述侧栏事项不变。此次只移动下载模块，无新增视觉场景，未执行真实文件下载。

## 622. 共享工具输出与文件预览隔离

- [x] 622-red.log 在禁止导入旧 SDK 时复现共享卡加载失败。DefaultBlock 默认复用只读 Markdown，MediaPreview 普通文件改用原生预览按钮，沿用预览回调及事件，原版页面宿主单独提供原有 Markdown 与 FileCard。未改变后端、侧栏、版本入口或 ChatSessionInitializer。
- [x] 新增禁止加载 SDK 的内置工具注册及实际懒加载渲染测试，覆盖命令结果标题，另测表格、文件键盘预览和原版渲染上下文边界。622-check.log 的四项失败源于加载失败前匹配到同名预览按钮，已按展开状态定位错误按钮。622-check2.log 五文件 81 项通过。
- [x] 622-sample.html.txt 为合成组件样例。浏览器实测 1280px 亮色点击、350px 暗色 Tab 与 Enter，标题和表格可读，长文件名换行、焦点环可见，触发元素均为 BUTTON，页面宽分别 1280/1280、350/350。只测到预览回调，未走真实文件服务，未做整页前后对照。
- [x] 622-static.log 本次 ESLint、Prettier、git diff --check main 和应用 tsc --noEmit 均到达 OK。622-scope.json 相对 §621 仅九个前端文件变化。622-suite.log 并发时十项失败、两个 worker 启动超时。622-serial.log 同范围单 worker 复跑 40 文件 716 项通过，未放宽超时或断言。并发失败原因未完全确定。
- [ ] 622-imports.log 排除原版专属入口后，所查新版路由、主页面、插件宿主、输入、只读查看器与运行时的本地 TS/TSX 静态及字面量动态导入未见 SDK 运行时引用。historyMessageWindowStore、sessionApi、turnUsage 和 sessionListStore 仍有类型依赖。未验证移除依赖后的编译、第三方插件全链或长时稳定性。T08 未关闭，FC31 暂停。

## 623. 暂停检查点 · 工具输出复制反馈和媒体预览请求（未完成）

- [x] 交接时对照工作树与本地测试日志。涉及 console/src/components/Chat/ToolCards/shared 下 DefaultBlock.tsx、MediaPreview.tsx 及各自的 .test.tsx。623-red.log 两文件新增四项失败，原有 17 项通过。623-check.log 修正后同范围 21 项通过。
- [x] 旧视频诊断迟到可能覆盖新预览。按媒体类型与 URL 区分预览实例，探测请求在清理时中断并忽略迟到结果。复制完成后若内容已更新，过期回调不再设置成功状态，清理反馈定时器。测试包含 100 次文件探测替换及卸载、100 次大输出复制及卸载，均为模拟环境。
- [ ] DefaultBlock.tsx 的 copyRequest.current 在 effect 清理中自增，ESLint react-hooks/exhaustive-deps 尚有一条警告。处理后补测同内容连续复制乱序、等待期间卸载、媒体请求失败与重试、真实展开收起及键盘焦点。复跑静态检查和工具卡、版本路由、插件联合回归。§622 的 716 项结果在此变更之前。
- [ ] 本节为交接补记。未做长时内存分析、整页视觉签收或默认版本切换。后续从 §624 续记，保留失败与复验记录。

## 624. 恢复 §623：复制请求失效和媒体重试（2026-12-16）

- [x] 工作树基于 `0b5f9a8b3c0337c3e43e0af74efd2e6da1a458da`，本地分支 `unified-conversation-followup`。修改范围为 DefaultBlock、MediaPreview、工具卡样式与两份同目录测试；未改后端、默认版本或发送逻辑。
- [x] DefaultBlock 将复制请求按内容作用域失效，最新请求编号仍阻止乱序结果覆盖。组件卸载或内容变化后，旧请求不会设置已复制状态。MediaPreview 错误详情增加同 URL 重试入口，文件重新探测，图片、视频和音频重新挂载后可再次加载。媒体 URL 与类型仍共同确定预览实例身份。
- [x] 新增复制完成乱序、卸载期间复制请求、同 URL 切换媒体类型、文件重试和视频重试用例。MediaPreview 测试翻译函数改为稳定引用，避免 mock 每次渲染改变 effect 依赖。
- [x] 定向两测试文件 26 项通过。扩大联合回归 40 文件 725 项通过。四个 TS/TSX 文件 ESLint 与 Prettier 检查通过，`tsc -p tsconfig.app.json --noEmit` 和 `git diff --check` 通过。未运行构建。
- [x] 浏览器中使用现有 #8887 视频回归会话，展开执行详情和 `view_video` 卡片，点击播放后进度到 100%（00:06），结束后回到播放按钮。之后将页面恢复到原先打开的会话。未发送新消息或触发工具执行。
- [ ] ZIP 工具输出的文件名按钮未打开预览抽屉，点击后页面无变化；Chrome 下载记录最新项仍为 2026-12-08，没有本轮新增下载。现场没有文件预览抽屉可验证焦点返回。前后截图也未保存为文件。真实文件服务、焦点返回与同场景截图待补。T08 仍开放，FC31 继续暂停。
- [ ] 首轮重试测试因测试 mock 每次渲染创建新翻译函数，重复触发媒体诊断并使请求次数断言失败。将测试 mock 固定为稳定函数后，重跑通过。

## 625. 恢复后主聊天页面初步观察（2026-12-16）

- [x] 只读检查当前工作树状态及 NEXT.md，未改业务配置、发送消息、触发工具或运行构建。沿用本机 Chrome 已打开的本地 QwenPaw 页面，恢复前后均为同一会话。
- [x] 页面环境为 macOS 上的 Google Chrome、本地 `localhost:5173`，浅色主题。当前历史会话已结束，含长回答、表格、列表与来源链接；输入区为空。桌面截图源分辨率为 5108×2676。Chrome DevTools iPhone 16 Pro Max 模拟视口为 440×956；该结果不是实体设备验收。窄屏下侧栏收为图标栏，长段落换行，截图中未见页面级横向滚动条；表格未逐项检查。页面只在本机可见，未保存截图文件。
- [ ] 检查期间 DevTools Console 显示 `/api/agents/.../memory/runtime-status` 请求返回 503，并有 `ChatActionGroup` 的 React Error Component Stack。未重试请求或更改后端，错误原因及是否影响当前页面交互未查明。
- [x] 首次打开 DevTools 的快捷键落在另一已打开的语雀窗口，随即关闭且未操作页面内容。之后确认当前窗口为 QwenPaw，完成视口观察后关闭设备模拟和 DevTools，并确认原会话仍在。DevTools 原有网络条件开关为启用状态，两条规则均显示 0 个受影响请求；未修改规则。
- [ ] 当前会话数据来源无法判定为真实或合成。此次仅观察已完成的历史回答，不能据此验收空态、流式、停止与重试、折叠、上翻、输入增高、插件替换隐藏、焦点或滚动行为。
- [ ] 暗色主题、Safari、200% 缩放和实体触屏均未在本次确认。未更改主题设置。整页视觉验收继续开放，FC31 仍按要求暂停。

## 626. 已有回归会话切换尝试中止（2026-12-16）

- [x] 先搜索仓库内的历史浏览器样例入口和 61x–62x 样例文件；当前检出中未找到相应可直接打开的 HTML 样例。
- [ ] 尝试点击已有“在对话中展示 Markdown”会话时，Chrome 窗口在 AX 快照与点击之间切换到了 Poke API 用量页，旧索引落在该页通知链接并打开 QQ 群邀请地址。未登录、未加入群、未提交信息；立即关闭了新开的外部标签。
- [ ] 关闭标签后 Chrome 又切至钉钉文档窗口。为避免继续误触，不再切换会话。QwenPaw 历史页此前已核实仍在本地标签组中；本次没有对它执行刷新、发送或配置操作。其余场景待窗口焦点稳定后再验。

## 627. 长 Markdown 历史与文件预览焦点（2026-12-17）

- [x] 从 Chrome 当前窗口新读取 AX 后，打开已有“在对话中展示 Markdown”会话。页面为本机 `localhost:5173`，浅色主题。会话含 12.2 KB 长文本附件卡、PR 评审长 Markdown、表格、列表、代码样式与工具步骤。来源是既有历史回归会话，是否由合成 fixture 生成无法确认。
- [x] 桌面页面截图源分辨率 5108×2676。截图中长回复的标题、列表、代码、引用块、建议提交卡和裁决均可辨认，底部输入区保持可见。工具步骤展开后思考步骤、文件读取步骤及末尾思考步骤同时可访问，回复正文仍可见。点击“回到最新消息”后按钮消失，页面落到末条回复区域；没有发送或刷新。
- [x] 打开历史文件卡预览，抽屉显示附件名和正文；点击关闭后焦点返回附件链接。随后在该链接上按 Enter 打开，按 Escape 关闭，焦点再次返回同一附件链接。验证对象是用户消息中的历史长文本附件预览，不是 §623 所需的工具输出文件预览，故 §623 真实工具文件焦点验收仍保留。
- [ ] 未保存同场景截图文件。此次不代表空态、流式、停止与重试、上翻加载、折叠滚动、暗色、Safari、200% 缩放、实体触屏或插件替换的验收。整页视觉签收、FC31 和 T08 均保持原状态。

## 628. 窄屏 Markdown 与颜色偏好模拟（2026-12-17）

- [x] 同一历史回归会话在 Chrome DevTools iPhone 16 Pro Max 440×956 模拟视口下检查。浅色页面长标题换行，12.2 KB 附件名分行，长回复标题与列表可纵向阅读，输入区仍可见。截图中未见页面级横向滚动条。视口和 DevTools 均已复原并关闭。
- [ ] 临时将 `prefers-color-scheme` 设为 dark 后，应用页面仍呈浅色。没有改 QwenPaw 的主题偏好或配置。此次只说明媒体特性模拟不能代表应用深色主题验收，真实暗色页面仍待检查。模拟已恢复为 No emulation。
- [ ] DevTools Console 记录 `/api/chats/resolve?chat_id=3d8307ba-a7e3-4e31-9085-ce13a9c91152&current_agent_id=BUANty` 返回 404，并显示 `ApprovalLevelToggle`、`ConversationSettings`、`ConversationComposer2` 错误组件栈。页面历史正文仍可读，原因及对审批等级控件的影响未查明。未重试请求、刷新会话或修改业务配置。
- [x] 已切回进入本轮前的“查询红手印公司信息”会话。未发送消息、触发工具或更改网络条件规则。截图未落盘，完整视觉矩阵仍未通过，FC31 继续暂停。

## 629. 工具文件预览复验（2026-12-17）

- [x] 基于 43a57ffad 工作树，Chrome 1300×980，前端 5173、后端 8001。默认智能体真实对话「工具预览验收」，展开执行过程及 send_file_to_user。修复前新版发出事件但没有抽屉，原版关闭后焦点落在 body。
- [x] 新版复用执行步骤所属会话的预览回调，两版共用原生按钮。TXT 在两版均显示 Focus test 43a57ffad。Enter 打开后按 Escape、鼠标打开后点击关闭，两条路径均核对 document.activeElement 等于原按钮。新版 PDF 抽屉和 ZIP 不支持预览时的下载入口也验证了关闭后焦点。未验 PDF 页内交互或 ZIP 下载。
- [x] 本机截图目录为 `~/.codex/visualizations/2026/12/17/01a281cf-2697-7e13-aa6e-415bbdd84320/preview/`，修复前见 new-0.png、legacy-open.png、legacy-escape.png、legacy-close.png，修复后见 final-\*.png。热更新时曾只显示 JSON，刷新后恢复。自动滚动中一次 ZIP 点击落在外层，滚动稳定后复验通过。
- [x] console 下运行 `vitest run ConversationChrome.test.tsx MediaPreview.test.tsx LegacyConversationPage.test.tsx SendFileCard.test.tsx ConversationRoute.test.tsx FilesDrawer.test.tsx ExecutionViewer.test.tsx`，8 文件 306 项通过。变更的 TS/TSX 定向 ESLint、Prettier 和 `tsc -p tsconfig.app.json --noEmit` 通过。仅关闭 §623 工具文件焦点检查项。

## 630. 新版快捷指令和页面视觉复验（2026-12-17）

基线 4cd7ea59f，5173 / 8001，独立无头 Chrome 159.0.8154.107。1440×900 和 440×956 均使用桌面浏览器模拟视口，通过设置中的外观菜单切换浅色和深色。下列 41 张截图保存在本机 `~/.codex/visualizations/2026/12/17/01a281cf-2697-7e13-aa6e-415bbdd84320/visual/`。测试后已切回默认智能体和浅色，关闭独立浏览器。

- [x] FC02、FC03 部分证据。真实 /api/loops 仅 default、mission、goal，默认空命令未出现，另两项有中文帮助。默认智能体 22 个技能，切至 QwenPaw_QA_Agent_0.2 后 21 个中出现 14 个，7 个禁用项都未出现。切回后恢复 22 个，两次切换后的顺序均与名称 localeCompare 一致。见 default-slash、qa-slash、default-restored。console 下 `vitest run useCommandTrigger.test.tsx loopSlashSuggestions.test.ts` 通过 27 项。
- [x] 四组空态、§629 真实工具对话折叠与展开、九行草稿均未见页面横向溢出。编辑区由 48 增至约 218 像素，保持焦点，未发送草稿。见 empty、collapsed、expanded、draft 截图。
- [x] §627 的项目分析智能体历史「在对话中展示 Markdown」含 3 个表格。滚轮上翻后两次采样位置稳定，桌面 1578、窄屏 4586，消息区无横向溢出。点击回到最新消息后分别落在 3978 和 6986，均等于滚动上限。见四张 up 截图。
- [x] 新建默认智能体对话 54b3967a-a915-4084-9d55-fbe207a7d5e6，仅发送一次虚构天气列表请求。流式期间切换尺寸和主题，浅色窄屏上翻时列表由 36 增至 40 项，滚动位置仍为 0。点击一次停止，只发出一次该 chat_id 的停止请求，页面显示本轮已取消，输入恢复。四组检查停止后状态，未重复执行停止。见 stream、stopped 截图。
- [x] 复现并于 §631 修复。独立浏览器仅对首次 GET /api/skills 模拟 503，输入 / 后保留 6 个内置建议。点击重试后仅重新请求技能接口，真实返回 200。修复前四组场景均保留 /，输入框失焦，可见建议数变为 0。浅色窄屏再次复现后确认焦点在 body，点击输入框恢复 28 项。见 failed、recovered 和 retry-reopen 截图。
- [ ] 缺少真实插件模式、频道排除及名称冲突样本。插件替换与隐藏、超长名称、时间与操作同步显隐、上翻跨页和消息失败重试未签收。技能目录重试不能替代消息重试。FC31 仍暂停。

## 631. 技能重试焦点与页面交互（2026-12-17）

基于 4cd7ea59f 工作树，在独立无头 Chrome 中访问 5173 / 8001。1440×900 和 440×956 两种视口分别切换浅色、深色。本机 20 张截图位于 `~/.codex/visualizations/2026/12/17/01a281cf-2697-7e13-aa6e-415bbdd84320/verification/`。

- [x] 先复现 §630 的 body 失焦和鼠标点击回归测试失败。仅快捷指令目录重试在请求发起前聚焦编辑器，保留其他设置的焦点策略。首次技能请求模拟 503，四组场景点击重试后真实返回 200，焦点保留，/ 光标偏移 1，建议从 6 项恢复到 28 项。另测 /br 光标偏移 2 未变。延迟放行重试时将焦点移到切回原版按钮，响应未抢焦点。440×956 模拟触摸轻触重试也恢复 28 项。
- [x] 复用 §629 的历史对话，仅在独立浏览器的历史响应中加入 209 字符的合成附件名，未上传、发送或修改服务端记录。四组均换行，页面、消息区和文件名元素无横向溢出。见 long-\*。
- [x] 四组场景悬停请求时仅请求时间和复制按钮所在行可见，聚焦回复复制按钮后仅回复时间和复制、分叉行可见，焦点移回编辑器并移开鼠标后两行隐藏。440×956 模拟触摸展开消息操作时显示时间和两个 44px 按钮，收起后时间隐藏。见 hover、focus、touch 截图。
- [x] console 下运行 `vitest run src/pages/ChatNext/ChatNext.test.tsx useCommandTrigger.test.tsx ConversationComposer.test.tsx ConversationModel.test.tsx ConversationSettings.test.tsx ConversationAdvisor.test.tsx` 通过 333 项，另跑 `vitest run ConversationChrome.test.tsx` 通过 52 项。应用 tsc --noEmit、变更源码 ESLint 和 Prettier 通过。
- [ ] /api/frontend_plugin 与 pawgit、qwenpaw-mcp、qwenpaw-creator、agent-kanban 四个前端入口均返回 200。/api/loops 仍只有内置模式。未找到实际执行聊天替换与隐藏的插件样本，组件测试不能替代真实插件组合。实体触屏、分页和消息失败重试仍待验。

## 632. 上翻位置与消息发送失败（2026-12-17）

基线 c6f644f04，5173 / 8001，playwright-core 独立无头 Chrome 159.0.8154.107，新版浅色。截图在本机 `~/.codex/visualizations/2026/12/17/01a281ef-ca83-7191-96cd-7cac89570b9c/`。浏览器拦截所有非 GET API 请求，无真实发送或配置变更。

- [x] curl GET /api/chats/{id}/messages 检查 §630 天气和 §629 文件测试会话，分别 3、26 条，has_more 均为 false。real.png 为天气会话真实单页。
- [x] 在天气会话拦截 messages 响应，合成两页各五轮。滚轮到顶后点击加载更早消息，仅一次 before=10。延迟第二页，历史样例 10 的 y 在点击前、等待中、完成后 700/1300ms 分别为 1440×900 下 120、120、120.375、120.375，440×956 下 107、107、107.234375、107.234375。scrollTop 从 0 增至 1508 / 2579。见 before、after 及 small- 同名截图。console 下 `node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/features/conversation/runtime/historyWindow.test.ts` 26 项通过。
- [x] 桌面 Enter 发送“验收草稿 632”，模拟 POST /api/console/chat 返回 400，编辑器恢复原文且聚焦。点击发送再次模拟 400，两次请求各含一次原文，草稿保留。见 first400、retry400。
- [ ] 点击重发再次失败后 1 秒焦点落到 BODY，复测仍然失焦。待补点击与主动移焦测试，再确定修复范围。
- [x] 桌面模拟 503 显示执行结果尚未确认，约 6 秒内未自动重发。点击恢复连接后第二次 POST 不含 input 或原文，另有历史 GET，模拟再次 503 后仍提示未确认。见 failure、late、restore。
- [ ] 缺真实跨页、重发成功与重连成功证据。FC31 暂停。

## 633. 真实六轮历史分页（2026-12-17）

- [x] c6f644f04，内置浏览器 localhost:5173/chat 切换新版，新建[历史分页验收633](http://localhost:5173/chat/5ef1f0ee-15cf-479c-82e3-d14fc447d675)。逐轮发送编号 01–06 并确认六次真实回复，未拦截请求。刷新后只有 02–06，上翻点击加载更早消息，01–06 顺序完整且各一次，加载按钮消失。
- [x] DOM 实测“收到02”顶部 y 加载前后及回到最新后的 scrollTop / 上限。593×772 为 299.016 → 299.039、954 / 954。1440×900 为 278.008 → 278.023、686 / 686。440×956 为 333.023 → 333.055、974 / 974。已恢复视口，保留新版测试页。本轮记录数值与会话链接，未保存截图。
- [ ] 六次均成功，未触发真实发送失败。§632 的重发失焦、重发成功与重连成功仍待处理。FC31 继续暂停。

## 634. 内置发送按钮失焦修复（2026-12-17）

- [x] c6f644f04 工作树，新增测试先在失败后焦点断言处失败。内置按钮在提交前聚焦编辑器，不在响应后夺回焦点。键盘提交和插件入口未改。
- [x] console 下 `vitest run --maxWorkers=1 ConversationComposer.test.tsx src/pages/ChatNext/ChatNext.test.tsx` 207 项通过。应用 tsc --noEmit、定向 ESLint、Prettier 和 git diff --check 无报错。
- [x] 独立 Chrome 159 在 §630 天气页拦截发送并延迟 300ms 返回 400。1440×900、440×956 浅深色各点击两次，共八次请求，每次草稿和焦点均保留。截图见 §632 目录 fixed-\*。窄屏未定位到切回原版按钮，改用桌面延迟 800ms 验证主动移焦到该按钮后焦点保持。
- [ ] 未验真实重发成功和重连成功，FC31 暂停。

## 635. 重发和结果恢复（2026-12-17）

63459255c，5173 / 8001，独立 Chrome 159.0.8154.107，1280×720。用 node -i 和 playwright-core 在[专用对话](http://localhost:5173/chat/12d64485-e19d-4c12-9bdd-5d29e8a28c54)记录 POST /api/console/chat 和 DOM。

- [x] 635 首次 route.fulfill 模拟 400，草稿及焦点保留。点击发送放行真实请求，收到635，输入清空且聚焦。
- [x] 636 route.fetch 收完真实 200 后向页面返回模拟 503。637 浏览器读取首块 922 字节后延迟 1.2 秒令页面流报错，底层继续读取。两次手动恢复均只新增一次 reconnect=true 且无 input 的 POST，显示对应真实回复。刷新后三轮正文和回复各一次。
- [ ] 两次恢复期间保留另写的草稿，但点击后焦点均为 BODY。637 断流后点击前编辑器仍聚焦。刷新后草稿为空。未验证真实断网、执行中接回流。FC31 暂停。

## 636. 恢复连接后编辑器焦点（2026-12-17）

- [x] 63459255c 工作树，§635 同一专用对话。首次按状态切换聚焦，638 在浏览器仍失焦。最终等待 resume 返回，下一帧仅在编辑器实例相同且焦点位于 BODY 时聚焦。
- [x] 1280×720 模拟 503，真实恢复请求延迟 800ms。640 保留草稿并聚焦编辑器，641 主动移焦至切回原版后仍停留在按钮。440×956 的 642 按 §635 模拟首块后断流，恢复后编辑器聚焦且保留草稿。三轮各一次带正文发送、一次无 input 重连，刷新后各一问一答。
- [x] console 下 vitest run --maxWorkers=1 ConversationComposer.test.tsx src/pages/ChatNext/ChatNext.test.tsx 共 208 项通过，定向 ESLint、Prettier、应用 tsc --noEmit 通过。
- [ ] 真实断网、执行中接回流未签收。FC31 暂停。

## 637. 执行中恢复与版本切换（2026-12-17）

- [x] 63459255c 加 §636 工作树，5173 / 8001，node -i 与 playwright-core 独立 Chrome 1280×720，沿用 §635 专用会话。页面 fetch 收到响应头后 850ms 用 AbortController 中止首个发送，手动恢复。仅模拟客户端中断，后端实际执行。
- [x] 643 恢复后看到第 13 行部分内容，随后完成 20 行，草稿643 与编辑器焦点均保留。首轮请求监听不完整，重复次数以 644 为准。
- [x] 644 全部 POST 仅两次，123ms 发送带 input，1262ms 恢复 reconnect=true 且无 input。4754、8404、9614ms 分别显示 3、12、15 个编号，10824ms 停止按钮消失。期间点击切回原版提示执行中不能切换，完成后草稿644 保留，焦点在按钮。
- [x] 刷新新版、切回原版、刷新原版、使用新版、刷新新版均保持相同 URL 和 20、15 个编号，未新增 POST。未保存截图。
- [ ] 真实断网、原版执行中拒绝切换、未知状态和请求在途保护、同 sessionId 不同 chatId 隔离未验。FC31 暂停。

## 638. 切换保护与共享会话隔离（2026-12-17）

63459255c 加 §636 工作树，5173 / 8001，node -i 与 playwright-core 独立 Chrome 1280×720，沿用 §635 专用对话。未保存截图。

- [x] 原版 645 真实发送，提交初期提示本地操作尚未结束，执行中再次尝试提示执行中不能切换。完成后模拟该聊天 status 503，提示无法确认后端空闲。放行查询后切到新版，看到完整回复。
- [x] 新版 646 在浏览器挂起发送 POST 时拒绝切换。模拟返回 503，普通切换被拒绝。点击核对空闲并放弃本地跟踪，确认后拦截到一次 status，模拟 503 仍停留新版。放行真实查询后重新确认才切回原版。646 只有一次被拦截的 POST，未送达后端。
- [x] GET /api/chats 中十条 race-test 共享同一 session_id。新版在 1c7ee0f0-0375-4ec2-9c5d-6bdc349673f7 与 ceb44050-d815-43f1-9212-c6b9a2054295 之间侧栏往返，浏览器替换 messages 响应中的正文为各自编号，8→9→8→9→8 每次只显示目标编号。拦截所有非 GET、OPTIONS API，未见写请求。8 的未发送草稿未出现在 9，切回 8 也为空。
- [x] console 下 vitest run --maxWorkers=1 ConversationVersionHost.test.tsx prepareVersionSwitch.test.ts submissionSettings.test.ts，3 文件 112 项通过。
- [ ] 未签收真实非空共享历史或真实断网。设计 C12 已排除新增草稿持久化。FC31 暂停。

## 639. 真实非空历史隔离（2026-12-17）

- [x] 63459255c 加 §636 工作树。独立 Chrome 1280×720，5173 / 8001，node -i 与 playwright-core。用户提供的页面对应 BUANty，原聊天只读。POST /api/chats 用同一新 session_id、console 频道、verify639A 和 verify639B 创建[隔离验收639A](http://localhost:5173/chat/3da133ac-27b3-45fe-a577-d0eb8f65bf81) 和[隔离验收639B](http://localhost:5173/chat/d8d3ea74-a4f3-44be-9bb6-c5851ee076fe)。首次传空 id 校验失败，改为 UUID 后成功。
- [x] 新版各发一次，真实回复回执639A 和回执639B。A 完成后 B 的 messages 为空。两轮完成后 GET /api/chats/{id}/messages 各三条记录，均只含自己的标记。两版侧栏 B→A→B、刷新 B、快速 A→B→A 后最终地址及正文正确。全程仅两次发送，无拦截或合成历史。未保存截图。
- [ ] ChatManager.create_chat 对相同 session_id、user_id、channel 复用记录，未验证三者全同但 chatId 不同的历史重复数据。未验证切换瞬间逐帧表现或真实断网。FC31 暂停。

## 640. 相同三元组重复记录（2026-12-17）

- [x] 63459255c 加 §636 工作树。用 PYTHONPATH=src:tests/unit/app/chats .venv/bin/python 在 TemporaryDirectory 中运行 JsonChatRepository、ChatManager、TranscriptCatalog 和 test_transcript_api 的测试辅助函数。未改本机业务数据。
- [x] 正常 create_chat 重复创建返回 chat-1。通过临时 repo.save 追加 chat-2，二者 session-1、user-1、console 相同，id 和 storage_id 分别为 chat-1、chat-2。追加同 session-1、console 但 user-2 的 chat-3 对照。
- [ ] \_append_turn 写入一次 marker-A，get_chat_messages 对 chat-1、chat-2 均返回 marker-A，chat-3 为空。get_or_create_chat 按三元组查找在反转记录前后分别返回 chat-1、chat-2。未调用模型或执行停止，未证明实际误发。独立历史不成立，等待确认重复数据处理策略。FC31 暂停。

## 641. 重复运行身份保护（2026-12-17）

- [x] 63459255c 工作树。§640 两种排列先复现失败。仓库按 session_id、user_id、channel 检查不同 chatId，歧义时拒绝解析。正常重复创建保留复用行为。未修改已有历史数据。
- [x] 临时库两种排列下读两个 chatId 和解析发送目标均报冲突，chats.json 字节不变，临时库恢复单条记录后仍能读到 marker-A。FastAPI ASGI 测试覆盖两个历史入口目标、发送、重连、停止，均返回 409 CHAT_IDENTITY_CONFLICT，未启动流。未重启本机业务服务。
- [x] pytest tests/unit/app/chats tests/unit/app/routers/test_console*.py tests/unit/app/routers/test_config_router*.py 首次 805 通过、2 失败、22 跳过。本机 official_channels 索引 2.3.0 与源码 2.3.1b3 不匹配，两个配置测试返回 422。临时目录以 scripts.pack.generate_plugin_metadata.build_official_channel_bundle 生成当前版本资源，隔离 PYTHONPATH 和 QWENPAW_WORKING_DIR 后原范围 807 通过、22 跳过（Windows 路径及不可用频道）。未替换本机资源。
- [x] console 下 vitest run --maxWorkers=1 ConversationComposer.test.tsx src/pages/ChatNext/ChatNext.test.tsx ConversationVersionHost.test.tsx prepareVersionSwitch.test.ts submissionSettings.test.ts，320 项通过。六个 Python 文件 Black 检查、git diff --check 通过。FC31 暂停。

## 642. 真实目录与只读轨迹取样（2026-12-17）

- [x] dee5df0d1，Python urllib.request 仅 GET localhost:8001/api，X-Agent-Id 为 BUANty。loops 仅 builtin default、mission、goal。skills 21 项均启用且 channels 为 all。frontend_plugin 下已加载且有入口的 qwenpaw-mcp、agent-kanban、pawgit、qwenpaw-creator 四个入口可读。入口文本未匹配 registerChat 或 chat. 调用，无法排除动态注册。
- [x] chats 84 项均 source=chat，无 parent_session_id 或 subagents 组。console/inbox/events 首次仅传头部，50 条含其他智能体，不能按头部认定归属。追加 ?agent_id=BUANty&limit=500 得 31/31 条，30 未读，全部缺 payload.run_id。未调用已读接口、未打开收件箱。B07 服务端维护另计。
- [ ] FC02、03、22 真实插件模式、排除、替换及隐藏和两类非空只读轨迹仍缺证据。未改配置或补写历史。

## 643. 横向核查与发布门槛（2026-12-17）

- [x] dee5df0d1，console 下 node node_modules/vitest/vitest.mjs run --maxWorkers=1 ExecutionViewer.test ConversationChrome.test useTraceViewer.test useCommandTrigger.test runtime/steer.test runtime/conversation.test runtime/execution.test ConversationTimeline.test domain/navigation.test plugins/hostSdk/install.test，10 文件 492 项通过。输出有 React 错误栈。模拟覆盖频道过滤、插件替换回退、只读快照和轨迹归属，不能证明现场无副作用。
- [x] 提交与分工静态核对。ActiveConversation 用 pluginSubmitting 防重复，欢迎页额外检查空历史，消息操作和欢迎页共用 submitPluginInput。Composer 与插件进入 activation.submitInput，按 scope 取得 prepare 租约，原生已有会话复核状态，离开后拒绝，requireIdle 阻止转追加。conversation.submit 将 payload 和 prepare 交 execution.submit。模拟覆盖准备取消、状态失败或运行中拒发、停止后不派发。Steer 目标保护沿用 §616–617。
- [ ] 仍需跨入口慢插件组合实测、SDK 实装卡片核对、分段 Profile 和长期资源采样。单测不代替持续流式与堆保留检查。
- [ ] git diff --check main 通过。沿用设计 B01–06 停止、幂等、回放、子执行、断线和时间限制。B08–10 审批、后台工具与轨迹归属及 B15 停止范围不能由 §641 推定解决。B11 随 FC31 暂停，B12–14 失败详情、路径头和第三方结果仍需复验。PATH 未找到 paw-code-review，未完成正式评审、main 保留清单或默认切换。

## 644. 慢插件与四个提交入口（2026-12-17）

- [x] dee5df0d1，console 下临时 Acceptance644.test.tsx 复用 ChatNext.test.tsx 的 setup、renderWithComposer 和实际 captureSubmissionPreparation。node node_modules/vitest/vitest.mjs run --maxWorkers=1 --silent=false Acceptance644.test.tsx，补强顺序断言后 12/12 通过，探针已删除。jsdom 真实组件、注册表和运行时，模拟传输。首次 4 失败源于 thinking 假响应缺模型字段，卡片也未处理宿主撤销 onSubmit，修正夹具后复跑。
- [x] Composer、SDK submitChat、欢迎页、消息卡片各测保持 idle、转 running、卸载。挂载各一次 status，提交后 status idle → 挂起 thinking 至少 60ms（重复点同入口并竞争 SDK）→ 同步插件变换耗时 30ms → 再查 status。四次 idle 均只发一次，目标与 session 完全一致且带插件标记。running 均保留编辑器内容，未发送。卸载在 thinking 后中止，无变换或二次查询。均无追加、恢复或停止。
- [ ] 插件变换契约同步，竞争窗口在异步准备期间。模拟发送流保持打开，未测此组合的终态结算。未安装新插件。

## 645. 流式分段与附件压力首轮（2026-12-17）

dee5df0d1，node stdin + playwright-core，Chrome 159.0.8154.107，独立 1280×720，5173 Vite 开发模块，拦截 API 和外部请求。合成 60 轮 360 条历史，每次合并一条尾记录，按帧更新 120 次。直接分别调用 reconcileConversationRecords、projectExecutionEntries、projectNavigationItems（空目录）、projectConversationRows，再用 React Profiler 包裹 ConversationTimeline。各列为 P95 毫秒，独立调用与组件内部有重复计算，不可相加。

| 场景             | 合并 | 工具 | 导航 | 行投影 | React actualDuration | 提交数 |
| ---------------- | ---: | ---: | ---: | -----: | -------------------: | -----: |
| 文本             |  0.4 |  0.1 |  1.5 |    0.2 |                  2.0 |    120 |
| 折叠工具输出增长 |  0.4 |  0.2 |  1.1 |    0.2 |                  1.4 |    120 |
| 回看第 22 轮     |  0.3 |  0.1 |  1.4 |    0.1 |                  1.4 |    120 |

- [x] CDP Profiler 间隔 200µs，按叶帧汇总 timeDeltas，三个场景 navigation.ts matches 分别约 61.1、60.6、54.4ms。回看 m126 首尾 y 均 -0.375px。React 数字是渲染耗时，不含完整浏览器绘制。
- [x] 同环境 createConversationAttachments + ConversationAttachmentImage，模拟上传首次失败、重试成功，逐次等待本地缩略图及预览大图解码，打开时移除。100 次共 200 次上传调用，Blob URL 创建/释放 100/100。第 1、25、50、75、100 次强制 GC 堆约 17.94、19.57、19.80、19.92、19.97 MB，采样峰值 53.85 MB，各批列表与 URL 均空，弱引用 File 各剩 1，卸载静置 2 秒后 0，堆 19.87 MB。
- [ ] 30 分钟独立 Runtime 流仍在采样。预跑漏 replay_end 导致重放未发布，已排除该轮。

## 646. 导航规模对照与运行时联测（2026-12-17）

- [x] dee5df0d1，沿用 §645 隔离 Chrome。将 navigationRecords 限为用户消息，5 次预热、40 次计时，另在内存副本计 matches，核对顺序。15 / 60 / 120 条用户消息在空目录时分别匹配 1120 / 71980 / 575960 次，P95 为 0.2 / 0.7 / 4.4ms，完整目录为 120 / 1830 / 7260 次，P95 为 0.1 / 0.1 / 0.2ms。60 / 120 条只保留最后 50 项时 P95 为 0.3 / 5.1ms。缺目录时为每个待插入项扫描前后记录再查位置，有三次方增长风险。常规窗口为三页、每页五轮，暂不据超大样本改算法。
- [x] §645 另轮仅在浏览器响应中插入 sameRow 和 TimelineRow 计数，三个场景各 120 次更新、14400 次行比较、120 次行渲染，DOM 消息 ID 序列逐次一致。展开工具的同一 details 保持打开 120/120，含展开及子组件更新共 124 次 Profiler 提交。另用约 256 KiB 工具文本展开、检查正文、收起 100 次，收起后采样 DOM 节点均 3633，首次和末次 GC 堆 33.72/33.87 MB，卸载后 article 归零，堆 24.73 MB。
- [x] 重新联测 node /tmp/copaw-646.uMcny0/profile.cjs，结果同目录 profile.log。Vite 内存插桩，真实 ConversationRuntime → useSyncExternalStore → ConversationNavigation + ConversationTimeline，合成 SSE、三页 15 轮 90 条历史、空目录。文本、工具参数增量、回看各 120 次发布及 120 次 React 提交。文本与回看长度均从 2 到 122，工具参数从 0 到 120，回看 m30 首尾 y 均 -0.375px。
- [x] 每次发布合并和行投影各一次，三场景分别输入 92/93/94 条。导航每次 16 条，工具投影每次两次，平均每次调用输入 46.5/47.5/48.5 条。合并 P95 均 0.3ms，工具每次调用均 0.1ms，导航均 0.2ms，行投影 0.2/0.2/0.1ms，React actualDuration 2.7/2.3/2.5ms。输入条数不表示内部循环总次数。仅覆盖上述组件。
- [ ] 上轮长期流进程结束后无法取回末段，未签收。15:23 重跑 node /tmp/copaw-646.uMcny0/soak.cjs，按分钟写同目录 soak.log，等待 end 和 idle。

## 647. 终态结算与联合回归（2026-12-17）

- [x] dee5df0d1，对照 main 5c3a05453，console 下 node --max-old-space-size=4096 node_modules/vitest/vitest.mjs run --maxWorkers=1，§12 十文件 287 项通过。按 §602 取 git diff --relative --name-only --diff-filter=ACMR main 与 git ls-files --others --exclude-standard，去重 src 下 .test.ts 与 .test.tsx，109 文件 2531 项通过。结果重叠不相加。/tmp/copaw-646.uMcny0/{baseline,changed}.log 包含文件清单，仍有 jsdom 样式不支持提示及 React 堆栈。git diff --check main 通过。
- [x] 另以 node node_modules/vitest/vitest.mjs run --maxWorkers=1 Acceptance647.test.tsx 补 §644 的完成态，4/4 通过。沿用同一套夹具和真实设置准备，挂起 thinking 期间竞争 SDK、按钮入口重复点击，同步变换 30ms 后以模拟 SSE completed 结算。四入口各仅一次原文发送，session 和变换标记正确，各一次 settings.settle("accepted")，三次 status（含挂载），无恢复、停止、追加，作用域活动清空。Composer 清空已发送正文，其他入口保留 draft647。前三个入口均只显示一次 reply647，卡片使用替换渲染器，不断言默认回复 DOM。临时探针已删除，日志同目录 settle.log。
- [ ] 上述为模拟完成响应，未验证实际插件服务和真实断网。

## 648. 30 分钟运行时稳定性及回收对照（2026-12-17）

- [x] dee5df0d1，独立 Chrome 159.0.8154.107，5173 开发模块，API 和外部请求拦截。node /tmp/copaw-646.uMcny0/soak.cjs，日志 soak.log。实际 ConversationRuntime、模拟传输及 SSE，每次重建发一次，交替使用相同 runtimeSessionId、不同 chatId 和 userId。初始加 100 次切换共 101 次发送，20 次流错误后各恢复一次，恢复不新增发送，无 stop 或探针观察到的迟到通知。
- [x] 恢复后从第 6 秒持续到第 1806 秒，约 100ms 一个文本增量。Python 复核 30 个分钟点及 end，正文长度均为 6 + 增量数，发布数为 1328 + 增量数。最终 17759 个增量，正文 17765 字符，发布 19087 次。采样均为一个运行时、一个未关闭 reader、五个监听器、零待处理探针所跟踪的业务定时器。所测集合键数稳定，序列化估算从 1038 到 36556 字节，含增长中的正文。GC 后堆预热 1.67 MB、切换后 2.33 MB、恢复后 2.41 MB、结束 2.61 MB，采样峰值 4.02 MB。
- [x] 卸载静置 5 秒后 reader 和监听器清零，堆 2.47 MB。首次严格断言未通过，单次强制 GC 后仍有一个运行时弱引用可达，七个空集合序列化为 14 字节。另跑同目录 node gc.cjs，保留 100 次切换和 20 次恢复，缩短连续流为 3 秒，gc.log 复现同一现象。再等 500ms 强制 GC 后运行时及集合均为零，后续两次和退出测试函数后三次均保持为零。
- [ ] 长轮只采到第一次 GC，未直接证明该轮最终释放。短轮未见持续保留。上述为运行时级合成验证，不覆盖完整页面长期堆、真实断网或服务端连接。FC31 暂停。

## 649. 完整 ChatNext 页面长期验证启动（2026-12-17）

- [x] dee5df0d1，独立 Chrome 159.0.8154.107，5173 Vite，node /tmp/copaw-649.iEj6gx/page.cjs 100 1800000，同目录 page.log。MemoryRouter、主题、模拟认证状态和智能体，实际挂载 ChatNext、ActiveConversation、编辑器、工具栏、导航、时间线及 Runtime。所有 API 模拟，禁用外部请求；未挂载 Console 全局侧栏和版本路由。预跑修正 API 拦截范围、认证上下文、模拟项目目录响应。正式样本只取 page.log。
- [x] 15:57 开始，固定 runtimeSessionId，交替两组 chatId/userId。模拟后端 running 触发自动接回流。每次检查对应问题、编辑器、回答增量。第 100 次切换时 101 次连接、100 次取消，单个活跃 reader 和 Runtime。弱引用仍可达三个编辑器，待静置核对。
- [x] §650–651 已补重挂载与恢复对照，§653 已核查 30 个分钟点、end 和卸载后四个 idle 点。

## 650. 页面重挂载与断流恢复（2026-12-17）

- [x] dee5df0d1，§649 同环境另跑 node /tmp/copaw-649.iEj6gx/cycles.cjs，日志 cycles.log。预热挂载并卸载一次，再做五批，每批挂载后切换 20 次，注入四次 ReadableStream.error，等待页面显示恢复连接按钮并点击，检查恢复后连续两个字符显示。含预热共 106 次挂载或切换启动接流、20 次手动恢复，106 次取消，0 次普通发送及停止。无真实网络故障。
- [x] 每批卸载静置 1.5 秒后多轮 GC，编辑器和运行时弱引用可达数、已跟踪集合、定时器、URL、reader、article 均归零，文档元素稳定 46 个。预热及各批卸载堆依次 51.85、55.19、55.60、55.77、55.89、56.05 MB。探针保留弱引用包装对象，不能将差值直接归因于页面。

## 651. 页面卸载后的堆保留路径对照（2026-12-17）

- [x] dee5df0d1，§649 同环境，依次在 /tmp/copaw-649.iEj6gx 运行 node control.cjs、node heap.cjs、node one.cjs。每轮去掉弱引用、集合注入和 reader 计数，预热后 20 批，每批 20 次切换及 4 次断流恢复。卸载后 CDP 强制 GC，再用 Memory.getDOMCounters 和 Runtime.getHeapUsage 取样。三轮各 22 个采样点（含预热、末次静置），均为 2 个 document、94 个节点、141 个 JS 事件监听器。此处为浏览器计数，与 §650 的 document.querySelectorAll 不同。
- [x] control.log 第 1/10/20 批 JS usedSize 32.82/33.81/34.08 MB。heap.log 另在第 3/10/20 批用 HeapProfiler.takeHeapSnapshot 做内存内汇总，第 10→20 批增加 10 个 FiberRootNode、320 个 Set，抽样反向路径 pendingUpdatersLaneMap → FiberRootNode → helpersByRoot，可在 Vite /@react-refresh 找到该 Map。另增加 1772 个 Blink ResourceData，约 0.52 MB。此轮有 5 个模拟请求失败记录，无 pageerror，未作为功能正确性证据。
- [x] one.log 改为同一个根节点 render(null) 卸载，再挂载完整页面，并在页面 fetch 内模拟 API。第 1/10/20 批 JS usedSize 32.80/33.73/33.94 MB，embedderHeapUsedSize 2.39/2.50/2.53 MB。第 10→20 批增长前列为指令、字节码和性能计时对象，未再见上述两组对象位居前列。两项条件同时改变，不能精确拆分各自影响。未见事件监听器或 DOM 计数随批次增长；不据此断言无任何内存泄漏。

## 652. 原版聊天、卡片和插件目录扩大回归（2026-12-17）

- [x] dee5df0d1，console 下 git ls-files src/pages/Chat src/components/Chat src/plugins，筛出 164 个 .test.ts 或 .test.tsx。扣除 §647 两份日志清单已覆盖的 26 个，剩余 138 个用 node --max-old-space-size=4096 node_modules/vitest/vitest.mjs run --maxWorkers=1 加文件列表运行，138 文件 1946 项全通过。日志 /tmp/copaw-649.iEj6gx/legacy.log，含 jsdom 堆栈。
- [ ] 目录测试覆盖不等于 FC 真实场景全部通过。versionChoice.ts 首次仍为 legacy，未构建或改默认值。

## 653. 完整 ChatNext 页面持续流及卸载回收（2026-12-17）

- [x] §649 正式轮 dee5df0d1，Chrome 159.0.8154.107，1280×720。/tmp/copaw-649.iEj6gx/page.log 进程正常退出，Python 逐项复核第 7→1807 秒、30 个分钟点、end 及四次 idle。100 次切换后持续增量 30 分钟。末轮共 17645 个 x（含切换后确认显示的首字符），加 start 正文长 17650。各分钟及结束时运行时长度与期望相符，回答 DOM 均可读到完整预期文本。没有 pageerror 或请求失败记录。
- [x] 30 个分钟点各为一个 Runtime、一个编辑器、一个 reader、两个定时器、231 个文档元素。所测集合及订阅数量稳定，切换时短暂可达的旧编辑器首分钟已释放。GC 后 JS 堆 59.20–59.68 MB，流结束时 59.42 MB，全程采样峰值 113.25 MB。101 次启动接流，切换取消 100 次，卸载再取消 1 次。普通发送、停止、观察到的迟到发布均为 0。
- [x] root.unmount 后约 5、5.5、6、11 秒强制 GC，四次采样均无可达的被测 Runtime、编辑器、所跟踪集合、reader、定时器、Blob URL 或 article。发布数保持 22417，文档元素均 46，堆依次 57.37、55.95、55.97、55.96 MB，末次与 §650 多批卸载的 56.05 MB 接近。
- [ ] 本轮通过范围为开发环境 ChatNext 页面及模拟流。未覆盖 Console 外壳、实际插件组合、真实断网或无强制 GC 时的释放时延。§651 开发环境保留路径仍应与实际页面实例区分。FC31 暂停。

## 654. Console 全局外壳长期测试启动（2026-12-17）

- [x] dee5df0d1，Chrome 159.0.8154.107 独立上下文 1440×900，node /tmp/copaw-654.cIroNZ/shell.cjs 100 1800000，日志同目录 shell.log。localhost:5173/chat/c0 由真实 main.tsx 加载 ConsoleApp、侧栏和版本路由，仅隔离上下文选 next。模拟认证状态、智能体、配置、列表、历史、running 状态与 SSE。禁止业务 API 出网；外部图片及版本响应模拟。页面内插桩记录弱引用、订阅和 reader 等，未修改项目源码。
- [x] 预跑 trial 的 Playwright 等待条件返回 DOM 节点，卸载仍可达 5 个编辑器。trial2 改为布尔值、补全模拟频道等响应，10 次切换后编辑器归零。预跑不作验收结论。
- [x] 正式轮预热后通过 history.pushState 和 popstate 进入 /skills，外壳保留，5.5 秒后记录 reference。侧栏点击返回，交替点击相同 session_id、不同 chatId/userId 的两个模拟聊天共 100 次，每次等待正确 URL、问题、编辑器和回答增量。第 20 秒同一侧栏分组仍在，累计 102 次接流、101 次取消，一个运行时、编辑器及 reader。
- [x] §655–656 完成外壳多批对照，§659 已核对 30 个分钟点、end 和离开路由后四次 idle。

## 655. Console 外壳重挂载及侧栏悬停对照（2026-12-17）

- [x] dee5df0d1，§654 同环境，/tmp/copaw-654.cIroNZ 下分别运行 node cycle.cjs、node native.cjs、node hover.cjs，日志同名 .log。先从聊天切到技能页，保留同一侧栏，再做五批，每批通过侧栏返回、切换 20 次、离开到技能页。cycle 每批卸载 5.5 秒后 Runtime、编辑器、reader、被测集合均归零，外壳保留 4 个计时器。累计接流和取消各 106 次，发送、停止、迟到通知均 0。第 1–5 批堆为 84.74、85.67、86.04、86.49、86.74 MB，含探针包装对象。
- [x] CDP Memory.getDOMCounters 的 document/节点/JS 监听器在 cycle 首次悬停点击后从 4/1325/404 变为 5/1379/670，后五批一致。native 用 DOM click 避开鼠标移动，全程与额外静置 30 秒均为 4/1325/404。hover 在技能页不打开聊天，单独悬停第一条移开后为 5/1353/537，第二条后为 5/1379/670，再交替两次且静置 15 秒仍相同。两条记录足以复现增量，不能外推到任意多条。
- [ ] 另跑 node heap.cjs 去除集合和编辑器等弱引用采集，比较第 1、5 批堆快照，增量前列为指令与字节码。该轮部分采样有 953 个监听器，另一些为 670，未确定短时波动原因。未据此认定所有全局资源完全释放。

## 656. Console 全局外壳带草稿恢复（2026-12-17）

- [x] dee5df0d1，§654 环境。/tmp/copaw-654.cIroNZ 下 node recovery.cjs，模拟 ReadableStream.error，点击恢复连接 20 次，每次等待回答显示 startxx 并检查编辑器仍有 QA654 draft。首次离开聊天页 6.5 秒后仍有一个编辑器弱引用可达，Runtime 和 reader 已归零。
- [x] node mark.cjs 加编辑器标记寻找保留路径，采堆前已经归零。node batches.cjs 同一外壳连续五批各 20 次，100 次均保留草稿，启动接流 5 次、手动恢复 100 次、离开取消 5 次，普通发送、停止和迟到通知均 0。五批卸载后 6.5 秒、9.5 秒及最终静置的 Runtime、编辑器、reader 均为零，外壳留 4 个计时器。同名 .log 存本机。
- [ ] 首次编辑器残留未复现，未定位持有者。属于合成传输验证，未断开用户网络。

## 657. 侧栏监听器规模对照及新版 SDK 隔离（2026-12-17）

- [x] dee5df0d1，沿用 §654 环境，/tmp/copaw-654.cIroNZ 运行 node many.cjs。模拟 14 条记录，技能页初始 440 个 JS 监听器，逐条悬停并移开后 2302 个，平均每条新增 133。重复一轮静置后仍为 2302，折叠分组后降至 397。针对挂载行的常驻成本，未据此认定无界泄漏。
- [x] 120 条记录时 virtual.cjs 向下滚动已触底，排除该次跨窗口证据。改用 node up.cjs 向上滚动，九个窗口分别悬停八条不同记录，合计 72 条。首屏 1537 个监听器，中间七屏均 1697，末屏 1696，再滚动静置后 866，折叠后 397。与 SidebarSessionList 的虚拟行卸载行为一致，未改侧栏。
- [x] node sdk3.cjs，真实 Console 入口和插件加载器，模拟 frontend_plugin 列表、入口脚本与历史工具结果。在 Playwright 请求层禁止 @agentscope-ai/chat 的 Vite 主模块与子路径。模拟插件加载一次，c0、c1 分别确认问题、输入相应草稿、展开执行过程并断言看到 QA654_RESULT，两次公开 host.getCurrentSessionId() 返回 shared，离开后 null。新版路径未请求被拦模块。最后单独导入 LegacyConversationPage 做阳性对照，主模块及 ChatAnywhereSessionsContext 两个请求被拦，符合预期。日志 sdk3.log。首轮 sdk.cjs 对回答节点的等待超时，sdk2.cjs 改看实际页面后在 sdk3 增加上述断言。
- [ ] 仅证明所测浏览器运行路径。未删除 SDK、未证明卸载后的编译，也不代表现场安装插件组合、媒体下载或只读查看器全部已验。

## 658. 屏蔽原版 SDK 后的媒体与只读路径（2026-12-17）

- [x] dee5df0d1，§657 同一浏览器拦截策略，/tmp/copaw-654.cIroNZ 下 node image.cjs，日志 image.log。真实 Console 新版消息行，模拟历史内提供空白 PNG 与 probe.txt。点击后大图 naturalWidth 为 300，Escape 后可见预览归零。通过下载按钮收到 probe.txt，Playwright 校验内容等于 QA654 FILE BODY，测试下载已删除。
- [x] 转到技能页后在同一文档独立挂载 ReadOnlyConversationViewer 与 InboxExecutionViewer，使用实际默认传输和模拟 API。首次与点击刷新后都显示 QA654 CHILD 与 QA654 INBOX。记录到 GET /chats/child/messages 和 GET /console/inbox/traces/r 各两次，以及全局推送和列表 GET。未观察到写请求，查看器无编辑器，未进入可能标记已读的收件箱详情。该轮没有 SDK 拦截命中或 pageerror。
- [ ] 仅验证查看器组件及当前浏览器路径，未验证真实样本、完整入口归属或移除依赖后的类型编译。

## 659. Console 外壳下持续流与离开聊天页后的回收（2026-12-17）

- [x] §654 正式轮 dee5df0d1，/tmp/copaw-654.cIroNZ/shell.log 正常退出。Python 核对第 20→1820 秒、30 个分钟点、end 与离开后五个采样点。全程同一侧栏分组 DOM 节点仍连接。最后一轮共 17682 个 x（含切换时的确认字符），连同 start 正文长 17687。每个分钟点和 end 均验证回答 DOM 含全部预期文本，运行时长度正确。
- [x] 分钟点均为 657 个页面元素、6 个被测计时器、各一个编辑器、Runtime 和 reader。强制 GC 后堆 86.15–88.12 MB，结束 86.39 MB，含切换的采样峰值 138.13 MB。累计 102 次接流（预热、从技能页返回及 100 次切换），离开后取消共 102 次。无普通发送、误停、身份错配或迟到通知。
- [x] 保留外壳并转到 /skills，约 3 秒的 left 和随后四次 idle 均为 0 个可达被测 Runtime、编辑器、reader、消息 article、Blob URL 和被测集合，外壳计时器恢复到基线 4 个，发布数保持 22469。四次 idle 堆 84.88、84.88、84.70、84.70 MB。末次高于首次访问技能页的 79.84 MB。鼠标仍在侧栏项，CDP 计 1381 个节点及 683 个监听器，与 §655 hover1 采样一致，不能把全部堆差归因于悬停。
- [ ] 结论限定为开发环境真实外壳、模拟 API、强制 GC 下的聊天页回收。日志每行最多 900 字符，长行只解析 cache 前的完整字段，不能逐项核实流中全部集合明细；离开后空集合日志完整。未见 pageerror 或失败请求，控制台有 forwardRef、findDOMNode、useForm、Tooltip 警告。§655、656 所述偶发残留未定因。未测真实断网、生产构建或现场插件组合。FC31 暂停。

## 660. 编辑器强引用阳性对照（2026-12-17）

- [x] dee5df0d1，§654 隔离环境与模拟 API。在 /tmp/copaw-654.cIroNZ 执行 node trace.cjs editor，见 editor.log。复用 batches.cjs，四批各恢复 20 次，逐次核对 startxx 与草稿。离开后 6.5 秒编辑器计数 0、1、0、0，仅第二批故意保留 editor.elementHandle()。
- [x] 第二批快照标记节点路径为 GC roots → Global handles → DevTools console → 编辑器 div。dispose 后再等 3 秒计数归零。最终接流 84、取消 4、计时器 4，Runtime、reader、发送、停止、迟到通知和身份错误均 0。
- [ ] 证明自动化句柄足以制造同样现象。§656 首次样本无快照，不能回溯归因。今后自然复现时先采堆，等待条件只返回布尔值。

## 661. 侧栏会话信息浮层监听器与销毁（2026-12-17）

- [x] dee5df0d1，§654 环境，/tmp/copaw-654.cIroNZ 下 node trace.cjs、node listeners.cjs、node portal.cjs，分别见 trace.log、weak.log、portal.log。SessionItem/index.tsx:462 已设置 destroyOnHidden。首次悬停时 React preparePortalMount → listenToAllSupportedEvents 在浮层容器注册 130 个事件监听器。CDP 计容器 131 个（click 有额外监听），图标 IMG 有 load、error 两个，浮层显示时另有 transitionend、animationend，隐藏后这两个消失。两行移开后 404 → 537 → 670，重复第一行仍 670。
- [x] 14 行样本移开 3.2 秒强制 GC 后容器、浮层、图片均已脱离 DOM，分别留 131、0、2 个监听器。标记堆快照显示会话行 React Fiber 的 memoizedState 可达容器，行 onMouseEnter 闭包的 popupEle 可达浮层及图片。折叠 3.2 秒后三个弱引用全部清空，监听器 397。独立 trace 轮两行重复悬停后 708，折叠后等待 50 ms 首次采样已为 397。14 行轮首次多出的 2 个全局计数未归因。
- [x] 结合 §657 虚拟滚动，所测增量随已触发且仍挂载的行保留，行卸载后可回收。未见同一行反复触发导致持续累加。未修改业务代码。

- [x] 补测 node focus.cjs（focus.log）。在技能页交替对两行调用 focus、blur 共六次，焦点及浮层标题逐次匹配。监听器从 440 到 575、708，后四次均 708，折叠后 397。仅程序聚焦，未验完整键盘遍历。

## 662. 混合媒体与损坏音频重试（2026-12-17）

- [x] dee5df0d1，§654 独立 Chrome，模拟 API 并沿用 §657 SDK 拦截。/tmp/copaw-654.cIroNZ 下 ffmpeg 生成 320×180、2 秒纯色 WebM。node media.cjs check.cjs 见 check2.log。真实新版消息同一行含 PNG、视频、损坏 WAV 和 TXT。1440×850、360×850 下视频静音播放超过 0.1 秒后点击音频重试，收到一次新音频错误并恢复重试按钮。原视频节点均播至 2 秒，页面与两条 article 横向溢出均 0。
- [x] 窄屏通过 QwenPaw.chat.request.render 替换用户消息后媒体控件消失，dispose 后恢复视频、音频重试及附件链接。首轮 check.log 在第二个宽度重复绑定错误探针，已改为单次绑定后复跑。未测真实编码样本或实体移动设备。

## 663. 技能频道与插件隐藏、替换及恢复（2026-12-17）

- [x] dee5df0d1，沿用 §662 外壳与拦截，/tmp/copaw-654.cIroNZ 下 node skills.cjs matrix.cjs，见 matrix.log。1440×850、360×850 输入 /qa662，七个模拟技能精确出现未设频道、空数组、all、console、dingtalk+console 五项，仅 dingtalk 和已禁用 console 均未出现。下键、回车选入 /qa662-1，未发送。
- [x] 两尺寸通过公开 QwenPaw.chat 分别对 requestActions、actions 的内置 copy 注册 null 并 dispose，主区域复制按钮计数均 2→1→2→1→2。分别替换 request、response 后匹配新正文，注销恢复 Question c0、start。草稿 QA draft 保留，普通发送、停止均 0。此处为浏览器注入合成注册，不代表现场插件组合、真实技能执行或真实频道配置。

## 664. B12–B15 转换与归属复验（2026-12-17）

- [x] dee5df0d1，/tmp/copaw-654.cIroNZ 下 mapping.log、scope.log。仓库根 .venv/bin/python -B stdin，临时 HOME 与 QWENPAW_WORKING_DIR，内存合成对象，无落盘会话或真实取消。B12 stamp_console_turn 对匹配的 console 用户消息分别传 ValueError("QA664")、ValueError()，均保存失败码，message 分别为 QA664、空串。此处使用 str(error)，未能确定 §256 真实异常进入此处前的内容。
- [x] B13 同目录 node skills.cjs paths.cjs 见 paths.log，隔离 Chrome 直接调用 createFileTrigger.search，记录模拟 fetch。临时路径 /中文、首或尾空格均抛 PendingProjectPathError，零请求。Windows 盘符含内部空格和百分号、POSIX 内部空格均原样传头，各一次 tree。已有 c0 时即使暂存中文路径，project-dir 与 tree 均仅用 chatId 定位，未带临时路径头，返回一个候选。未实测 Windows 文件系统。
- [x] B14 模拟 failed/0ms 与 interrupted/45ms，均带 is_error。HarnessSessionBridge.\_output_block 仅返回 type/id/name/output；\_history_messages → Msg.model_validate → agentscope_msg_to_message 两例均变为外层 completed、内部 state=running，状态、耗时及错误标志丢失。与设计限制一致，无法凭前端还原。
- [x] B15 调用实际 ToolCoordinator.cancel_running_for_session，用合成 \_entries 及 AsyncMock.cancel 记录目标。同智能体同 session 的不同用户/聊天 0、1 和根匹配的子工具 4 均收到 force=True；其他智能体、其他 session、已转后台均排除，空 session 或 agent 返回 0。console.py 按 session 与 agent 取消工具，再按 chatId 停主执行。确认匹配范围风险，无真实误停证据。
- [ ] B14、B15 如需修复须先确认后端方案，见设计同号条目。没有更改业务代码。

## 665. 第三方历史显示与定向联合回归（2026-12-17）

- [x] dee5df0d1，§654 隔离外壳，/tmp/copaw-654.cIroNZ 下 node history.cjs，见 history.log。按 §664 转换后的关键字段模拟 codex 历史，外层 completed、内部 running 显示“执行结果待确认”，显式 interrupted 对照显示“已中断”。两条均展开看到 QA654_RESULT，保留各自草稿。没有调用真实第三方服务。
- [x] console 下 node node_modules/vitest/vitest.mjs run --maxWorkers=1 --reporter=verbose 加各组测试路径。上述临时目录各日志的 ✓ 行保留文件与用例名。reg663.log 为 ChatNext、会话运行时、只读、插件、时间线、命令和文件触发等 10 文件 579 项。包含 Composer 与插件换轮拒投、保留编辑器、未知回执按原身份核对。activation 经 conversation 测试覆盖，无独立 activation.test.ts。
- [x] scope665.log 为审批、后台任务、执行传输及 Steer 10 文件 104 项，含过滤其他根和所有者、拒绝歧义审批与错误归属工具操作。inbox665.log 为 Inbox 页面与 useTraceViewer 2 文件 49 项，cron665.log 为 ViewCronSessionButton 1 文件 17 项。四组不重叠，共 23 文件 749 项通过。仅前端模拟回归，B08–10 服务端归属限制仍按设计保留。
- [ ] 缺现场样本的项目跳过。FC31 继续暂停，未构建、未改默认值。

## 666. B14 序列化与 B15 停止入口对照（2026-12-17）

- [x] dee5df0d1，临时目录 /tmp/copaw-654.cIroNZ，HOME 指向该目录、QWENPAW_WORKING_DIR 指向其 qa 子目录，PYTHONPATH=src。根目录 .venv/bin/python -B stdin，见 probe666.log。仅内存合成对象，未连接真实会话。HarnessSessionBridge.\_msg_dump → Msg.model_validate → agentscope_msg_to_message 接受 success、error、denied、interrupted、running，直接写 failed 校验失败。块顶层 duration_ms、provider_type 被剔除；消息 metadata 可保留。Qoder \_raw_history_items 将缺失 is_error 转为 False，字符串 "false" 转为 True，需先消除该歧义。
- [x] 实际 post_console_chat_stop 和 ChatManager.get_chat_id_by_session，仓库、工具取消与任务停止用模拟对象。两个 console 用户 a、b 共享 shared，b 更新较晚。传 a 停主任务 a，传 shared 停 b，两次工具匹配参数完全相同。主任务返回 False、模拟工具取消数 1 时响应均为 stopped=True。未知 ID 不取消工具，仍向 tracker 传原 ID。结合 §664，主任务寻址与前台工具筛选需分别处理。
- [x] 同环境 .venv/bin/python -B -m pytest -q -p no:cacheprovider，tests/unit 下 harnesses/test_session、test_session_gap_paths，tool_calls/test_coordinator_completion，app/routers/test_console_chat_stop、test_tool_calls_router、test_tool_calls_stream_headers，6 文件 51 项通过，base666.log。当前行为基线，不证明已修复。

## 667. 工具块元数据、审批及轨迹边界（2026-12-17）

- [x] dee5df0d1，§666 环境，meta667.log。工具结果块 metadata 内 provider_type=commandExecution、duration_ms=0 经 Msg JSON 序列化仍在，历史转换生成的 data 仅有 call_id、name、output、state。优先采用块内白名单，避免按全局 call_id 关联。
- [x] B08–10 补验。console.py 审批列表可见 root_session_id、owner_agent_id、request_id，未给出持久聊天归属。tool_calls.py 的 list_calls 仍按 session 取列表。内存调用 \_bounded_trace_meta，257 字符用户 ID 被压缩到 256，直接传该 256 字符短 ID 输出完全相同。不能依据此值唯一还原原用户。未访问真实收件箱。
- [x] 同 §666 pytest 参数，tests/unit 下 portability/test_qoder_sessions、test_codex_rollout_reader，app/test_approval_scope、app/approvals/test_approval_races、runtime/test_approval_commands，5 文件 33 项通过，scope667.log。两批共 84 项，不计入 §665 前端数字。

## 668. B14、B15 已确认修复方案（2026-12-17）

用户已确认按 B15、B14 顺序实施。以下勾选表示已完成代码和对应隔离验证，未验实机与插件环境见 §669–670。FC31 暂停。

### B15 限定停止目标

- [x] app/routers/console.py 以当前 workspace 的 ChatSpec.id 为准。兼容 agents/tools/agent_management.py 现有以 session 代传 chat_id 的调用，仅对唯一匹配保留回退。共享 session 存在多个候选时先返回 409，工具和主任务均不触发；不改变 ChatManager 其他调用方的最近更新策略。无候选维持现有按原键查询 tracker 的行为，不扩大工具范围。
- [x] 在服务端解析 chat.id 后绑定本次执行，经 Console 通道、runtime/runtime.py、hooks.py、builder.py 到 tool_calls/\_middleware.py、\_coordinator.py、\_context.py。直属归属为 (agent_id, chat_id)，根归属为 (root_agent_id, root_chat_id)。根从已解析的顶层执行继承，多级子调用保持原根；跨代理由服务端验证父子关系，不信任前端提交的根 ID。无法证明根归属时留空。其他通道新增字段可空，保留现有 session 标识供日志及审批使用。
- [x] Console 使用按聊天取消的独立入口，仅匹配直属或根二元组一致且 RUNNING 的工具，排除已转后台、其他聊天和缺归属的候选。保持先通知 cancel_event 再取消任务、最后按 chatId 停主执行。保留 stopped 原语义，建议在可能相关工具因缺归属被跳过时额外返回 tool_scope_incomplete=true 并记审计日志；新版接收该标记提示“部分工具归属不明，未停止”，继续按执行状态核实。原版可忽略新增字段。若要求完全不改前端，可仅保留服务端日志，但用户无法识别部分停止。
- [x] 覆盖共享 session 不同用户/频道、跨智能体、根与多级子工具、后台化、归属缺失、唯一旧调用、歧义零副作用、主任务与工具分别停止。影响两版共用停止接口、子智能体级联取消及运行时上下文。旧执行可能无法精确取消工具，建议待在途任务结束再切换。不改后台任务控制、审批、历史或同聊天跨轮次停止协议（B01）。

### B14 保留明确的工具结果与耗时

- [x] runtime/backends/session.py 在 \_output_block 和 \_history_messages 共用同一套结果映射。仅处理结构化工具结果，明确中断写 interrupted，拒绝写 denied，失败或布尔 is_error=true 写 error，明确成功或布尔 is_error=false 写 success。冲突时优先中断、拒绝和失败；未知不补成功。外层 completed 仅代表消息传递完成。portability/providers/qoder_sessions.py 保留缺失与布尔值区别，非布尔忽略。Codex 导入只保留源数据确有的结构化字段，不解析命令输出。核对实时适配器同一语义。
- [x] 工具块自身 metadata 保存受限的来源类型和耗时，仅接受有可信 provider_type 的非负安全整数毫秒，保留 0，排除 bool、负数、浮点和溢出。app/chats/utils.py 在第三方工具结果分支按块白名单回传，保留现有 state 与输出截断逻辑。沿用 executionEntries.ts 已支持的字段，无全局关联表、数据库迁移或额外接口。
- [x] 实测追加、导入、序列化后重读和页面重开。覆盖错误、拒绝、中断、0ms、非法值、旧记录、同名工具和跨轮复用 ID。两版共享历史、只读轨迹和第三方导入需回归；原版核对兼容性，不承诺新增展示。旧历史已丢信息不回填，原生工具不改。回退后旧读取器可忽略新增 metadata，已写入的合法 state 仍保留。

## 669. B15 按聊天停止前台工具（2026-12-17）

- [x] 用户已确认 §668。dee5df0d1 工作树，先独立完成 B15。Console 使用解析后的 chat.id 绑定工具归属，通过 AgentRequest 和现有 HookContext.request 传给 builder，合并外部参数后重新绑定，未重复扩展 HookContext。前台跨智能体流式请求通过活跃父工具随机标记向同一协调器核实根二元组，不接受客户端指定根聊天。没有可验证的父工具时不推断外部根。插件原 session 取消入口保留。
- [x] 旧 session 回退要求唯一，歧义 409；只取消明确匹配的直属或根前台工具，缺归属疑似匹配时记录并返回 tool_scope_incomplete，新版七种语言提示，保持 stopped 含义。覆盖同 session 不同聊天、其他智能体、子工具、后台化、伪造参数、过期标记和未知归属。未修改 B01 的跨轮协议。
- [x] §666 隔离环境，.venv/bin/python -B -m pytest -q -p no:cacheprovider，tests/unit 下 `app/chats/test_manager`、`app/routers/test_console_chat_{stop,reconnect,task,task_timeout}`、`tool_calls/test_coordinator_completion`、`agents/tools/test_agent_management`、`runtime/test_builder_helpers`，8 文件 235 项通过。/tmp/copaw-654.cIroNZ/b15.log。
- [x] console 下 node node_modules/vitest/vitest.mjs run --maxWorkers=1，ChatNext、transport/execution、runtime/execution、conversationLocales 共 4 文件 156 项通过；tsc -p tsconfig.app.json --noEmit、定向 ESLint 无诊断，git diff --check main 通过。日志 front669.log、types669.log、lint669.log。jsdom 有样式模拟警告。
- [ ] 未操作真实会话、跨进程部署或实体设备。根委托需要同一活跃协调器，缺证据时只按可证实归属处理。未构建或提交。

## 670. B14 第三方工具结果与耗时（2026-12-17 至 18）

- [x] §669 独立验收后开始。dee5df0d1 工作树。runtime/backends/tool_result.py 统一映射追加和导入结果。明确中断、拒绝、失败优先，外层完成与正文均不判成功。Qoder 实时、SDK 历史与本地导入只认布尔 is_error。Codex 导入保留显式 status 和耗时。按当前块 metadata 存取可信来源和非负安全整数毫秒，第三方历史读取只附加这两个字段。没有数据库迁移，旧记录不回填。
- [x] §666 隔离环境。项目虚拟环境缺 qoder_agent_sdk，PYTHONPATH 额外使用本机 uv 缓存内匹配 requirements 的 1.0.9，未安装依赖。修正测试读取时漏传 console 频道后，改业务代码前 red670sel.log 四项失败，含追加重读、导入和 Qoder 缺失或非法布尔。修复后均通过。
- [x] /tmp/copaw-654.cIroNZ/final670.log，pytest 同 §666，tests/unit 下 `agents/test_response_completion_integrity`、`runtime/backends/test_harness_runtime`、`app/chats/test_{msg_block_conversion,utils,attachment_history}`、`harnesses/test_session{,_gap_paths}`、`portability/test_{codex_rollout_reader,qoder_sessions,qoder_plugin_adapter}`，以及 plugins/harness/{codex,qoder}/tests 下各自 `test_*_harness.py`。301 项通过，覆盖数据库重读、复用 ID、冲突状态、零耗时与非法值、原生消息不附加耗时、截断及插件事件。
- [ ] 上述命令使用 -k 'not actual_zip and not migrated_session and not discovery_accounts' 排除 8 项。先前 red670core.log 中 Codex 缺 CLI、插件 ZIP，迁移续聊模拟 CodexProcess 缺 pid 导致依赖进程启动失败。对应 Qoder 三类场景也未签收。未构建或改动打包流程。
- [x] 隔离 Chrome + 模拟 API，实际 \_history_messages → Msg.model_validate → agentscope_msg_to_message 的 JSON 经 stdin 交给 node roundtrip.cjs。两会话分别刷新、展开，确认输出 QA654_RESULT 和各自草稿。roundtrip.log 中 failed/0ms 显示执行失败及 0.0 s，interrupted/2456ms 显示已中断及 2.5 s。未访问真实供应商。

- [x] 2026-12-18，console 下 node node_modules/vitest/vitest.mjs run --maxWorkers=1 src/features/conversation/components/{ExecutionViewer,ConversationTimeline}.test.tsx src/pages/Chat，路径同时匹配 ChatNext，96 文件 1800 项通过，view670.log。与 §669 有重叠，不相加。含故意抛错的渲染器与 jsdom 样式警告。
- [x] B15 同组后端最终复跑 235 项通过，b15final.log。node partial669.cjs 模拟部分停止，确认提示、保留草稿、仅向 c0 停止一次，零发送，离开后 reader、Runtime、编辑器归零，见 partial669.log。定向 Prettier、Flake8 F/E9、git diff --check main 通过。Black 79 行宽检查仅采纳本次修改相关的格式差异，未批量重排既有代码。

## 671. 合并上游 main 与留存验证（2026-12-18）

- [x] 用户确认优先合并。当前 unified-conversation-followup，HEAD dee5df0d1。git fetch --no-tags upstream main，git merge --no-commit --no-ff upstream/main，MERGE_HEAD 287dde136（比本地 main 5c3a05453 多 8 个提交）。442 个文件进入合并暂存区，未提交。保留合并前 39 文件备份 stash 1587e59dd；未跟踪 tool_result.py 始终在工作树，内容哈希 83b0b5ade。勿再次套用 stash。
- [x] 唯一 Git 冲突为 test_console_chat_reconnect.py 的导入，两边均保留。恢复未暂存改动时手动对齐七个重叠文件，保留 B15 归属参数和上游 CancelledError 处理。首次恢复把新增测试插到相同断言处造成收集错误，已移回文件末尾。记录前核对合并前后未暂存变更行集合（忽略前导缩进）一致，未合并索引条目 0。
- [x] 合并前用 Vite 内存加载 5c3a05453 的原版页面、SDK 生命周期及提交保护测试，198 通过、9 失败。main 的取消、视频和 TTL 选测 10 通过、21 失败。另将取消用例在内存改为 B15 按聊天停止，6 项失败，单工具和双工具分别记录 [0,0]、[0,1,0,1]，串行超时。日志 /tmp/copaw-654.cIroNZ 下 main672.log、main673.log、chat673.log。未写入项目测试源码。
- [x] 合并后 §669 后端组加 test_response_completion_integrity、test_react_agent_media_strip、test_model_capability_cache，465 项通过；按聊天停止的 6 项内存对照另全部通过（mergedpy.log、mergedchat.log）。console 下 Vitest --maxWorkers=1 覆盖 chat-submit-guard-plugin、ChatPage.coverage、sdkSessionLifecycle.integration、ChatNext、runtime/execution、conversationLocales，6 文件 370 项通过，tsc -p tsconfig.app.json --noEmit 成功（mergedfront.log、mergedtypes.log）。未实机验证 Windows 或桌面 PATH。

- [x] 补测 app/test_base_path、cli/test_cli_api_base_path、harnesses/test_session 与 test_session_gap_paths、portability/test_codex_rollout_reader 与 test_qoder_sessions、app/chats/test_msg_block_conversion，218 项通过（more671.log）。另跑上游变更中的其余 14 个前端文件 213 项通过，vite.config.test.ts 仅读配置与转换样例 HTML，11 项通过（upstream671.log、config671.log）。git diff --check main、git diff --check upstream/main、git diff --cached --check 通过。

## 672. 插件环境补验（2026-12-18）

- [x] §671 同工作树。在 /tmp/copaw-654.cIroNZ 使用 uv pip install --no-build --no-deps --target sdk671 临时加载 PyPI 预编译 openai-codex 和 openai-codex-cli-bin 0.144.4，未修改项目依赖。配合 §670 Qoder SDK 1.0.9 缓存，临时 HOME、工作区及密钥目录。禁用测试期间依赖联网和构建。此前缩小 Codex 子进程模拟范围的探针遇到依赖缺失，结果不计入通过数。
- [x] .venv/bin/python -B -m pytest -q -p no:cacheprovider plugins/harness/{codex/tests/test_codex_harness,qoder/tests/test_qoder_harness}.py -k 'discovery_accounts or migrated_session'。原始测试未打补丁，6 通过、19 未选（vendor671.log）。两类 CLI 随包文件发现、模拟账号及模型、console 与空频道下两轮续聊及重开绑定通过。插件传输为测试夹具，不代表真实供应商。
- [ ] dist/plugins/harness 不存在，两个 actual_zip 测试暂缓，未构建。FC31 暂停。

## 673. 推送已有提交与多路径输入法验收（2026-12-18）

- [x] git push origin HEAD:refs/heads/unified-conversation-followup，git ls-remote 复核远端 dee5df0d1d2db1935eff40683f67004a4bd09b84。仅包含已有提交。§671 合并仍待提交，B14、B15 和交接文档保留本地。
- [x] 当前工作树含 MERGE_HEAD 287dde136。沿用 §654 独立 Chrome、真实 Console 外壳、全模拟 API。/tmp/copaw-654.cIroNZ 下 node ime673.cjs 分别不传参数、传 /qa673、/qa673/console，见 ime673.log、mount673.log、alias673.log。通过拦截导航响应注入挂载路径，三种路径均从 c0 切 c1，刷新后仍在正确前缀且显示 Question c1。
- [x] 每条路径均在 1440×850、360×850 用 CDP imeSetComposition 和 insertText 连续组合 ni、hao，每次组合中派发 isComposing、229 的 Enter，结束后紧接普通 Enter。共 12 次尾随 Enter 被拦截，六组编辑器内容均为“你好”，焦点保留，普通发送和停止均 0。仅模拟键盘事件，未验证系统候选框与 Safari。
- [x] console 下 Vitest --maxWorkers=1，conversation-host、speech、attachments、steer、useSteerSync、SteerReceipts、hostSdk/chatSubmit，共 11 文件 192 项通过，见 host673.log。

## 674. 合并后语音输入与已验收改动提交（2026-12-18）

- [x] 当前工作树，§673 同环境，node voice674.cjs，见 mic674.log。独立 Chrome 使用虚拟音频设备和隔离上下文的 microphone 权限，未访问物理麦克风。拒绝授权时提示无法访问麦克风并保留 draft674。改为允许后取消录音，草稿不变且无转写请求。再次录音结束后提交 2026 字节，模拟返回 QA674，草稿为 draft674QA674。第三次录音结束后切到 c1，再返回迟到文本，600ms 后新编辑器仍为空。三条轨道均 ended，无普通发送或停止。初次探针的 audioCapture 权限名不适用于该命令，已修正。
- [x] 用户随后明确授权提交已验证改动和 main 合并。合并提交 4070fd43f（父提交 dee5df0d1、287dde136），B15 cf681bd09，B14 f3fd6fe90。§671、673 的待提交状态已更新，不再恢复合并前的备份。FC31 暂停，未构建。

## 675. 远端核验与首次偏好回归（2026-12-18）

- [x] git push origin HEAD:refs/heads/unified-conversation-followup 后，git ls-remote 核实远端与本地均为 2e8056bfaa2268d05469da2b01973677497cb716。已包含 §674 所列合并、B15、B14 及截至 §674 的交接文档。
- [x] 2e8056bfa，§673 环境，独立 Chrome 新上下文不预设版本，/tmp/copaw-654.cIroNZ 下 node version675.cjs，见 version675c.log。首次原版（偏好键为空）→ 使用新版 → 刷新仍 next → 切回原版 → 刷新仍 legacy。五次均为 /chat/c0 并显示 Question c0，三个采样点的发送、接流、停止均为 0，未改用户偏好。
- [x] 首轮未等原版加载完成且工具列表结构错误，第二轮未模拟原版 GET /chats/c0。补齐两版历史与工具列表响应后以正文为等待条件复验。仅验证模拟空闲会话，发布门槛和默认值不变。FC31 暂停。

## 676. B15 部分停止提示布局（2026-12-18）

- [x] 2e8056bfa，沿用 §673 真实外壳、全模拟 API，Chrome 159.0.8154.108。/tmp/copaw-654.cIroNZ 下 node scope676.cjs <宽度> <主题>，日志 <宽度>-<主题>-676.log。高度 850，light、dark 各测两宽度。360 下提示横向范围 66–350，1440 下 380–1332，均在视口内，页面无横向溢出。
- [x] 每组仅停止 c0 一次，原页草稿保留，普通发送 0。离开后 reader、Runtime、编辑器均归零。只核对 DOM 和几何边界，未签收实体触屏或真实工具。

## 677. 共享 session 下迟到的停止响应（2026-12-18）

- [x] 同版本及隔离环境，1440×900。node race677.cjs 在 c0 停止，切至 c1 并填入草稿后才返回部分停止。c1 未出现旧提示，草稿未变，普通发送 0。切回 c0 为空。node keys677.cjs 改为逐键输入并等 800 ms，另加参数 control 跳过停止。两组切回后等 1500 ms 均为空，与 §638、C12 一致。见 race677.log、keys677.log、control677.log。
- [ ] 离开 3 秒后 reader、Runtime 均归零，编辑器弱引用存活数分别 2、1、1。脚本使用 Playwright 编辑器操作，未取堆，不能据此判定泄漏。按 §660 保留自然复现取堆项。

## 678. 合并后重新枚举回归范围（2026-12-18）

- [x] unified-conversation-followup 2e8056bfa，console 下按 §602 以 upstream/main 287dde136 为基线，合并未跟踪测试后去重，/tmp/copaw-654.cIroNZ/files678.txt 共 108 个文件。已启动 node node_modules/vitest/vitest.mjs run --maxWorkers=1，结果另记。

## 679. §677 编辑器弱引用复查（2026-12-18）

- [x] 同版本，沿用 §677 隔离外壳、全模拟 API，Chrome 159.0.8154.108。临时脚本 retain679.cjs 截取范围包含重复声明，未启动浏览器。修正后 node heap679.cjs 及追加 control，见 heap679.log、compare679.log。每次挂载标记编辑器，未刻意持有 ElementHandle。
- [x] 两组离开 3 秒均有一个弱引用可解引用，立即取堆均未找到 qa654marker 属性边，取堆后再等 4 秒两组均为 0。reader 和 Runtime 均为 0。快照可触发 GC，未定位先前保留路径，不据此推断泄漏或具体原因。

## 680. B10 两种只读查看器切换智能体（2026-12-18）

- [x] 同版本同环境，node viewer680.cjs，见 viewer680.log。屏蔽原版 SDK，独立挂载两种真实查看器，保持 chatId=child、runId=r，只换 agentId。挂起 old 的两个 GET，new 正文显示后逆序放回旧响应。两处均只见 new。刷新返回 503 时分别提示失败并保留快照，再次刷新提示消失。
- [x] 两条路径各四次 GET，X-Agent-Id 顺序 old/new/new/new，轨迹请求 no-store。观察期无写请求或编辑器。未打开收件箱详情，不能证明实际服务端归属、已读或 B07 维护行为。

## 681. 后端变更文件回归（2026-12-18）

- [x] 2e8056bfa，§666 隔离环境及 §670 缓存 SDK。git diff --name-only --diff-filter=ACMR upstream/main -- tests/unit 选 test\_\*.py，.venv/bin/python -B -m pytest -q -p no:cacheprovider，10 文件 318 项通过。见 /tmp/copaw-654.cIroNZ/files681.txt、py681.log。未运行 actual_zip。

## 682. §678 结果及原版基线（2026-12-18）

- [x] 同版本，run678.log 108 文件 2486 项通过。console 下按 §12 十文件加 --maxWorkers=1，base682.txt、base682.log 为 295 项通过。两组有重叠，未相加。日志含 jsdom 伪元素及 React 异常栈。

## 683. 静态检查（2026-12-18）

- [x] 同版本，NEXT §1 的 tsc -p tsconfig.app.json --noEmit、DefaultBlock 和 MediaPreview 源码与测试的 ESLint、Prettier 全通过。见 types683.log、lint683.log、fmt683.log。git diff --check main 和 upstream/main 均通过。

## 684. FC17 已知执行轮次（2026-12-18）

- [x] 同版本，§677 隔离 Chrome 1440×900，真实外壳、模拟 API，node steer684.cjs 分别传 switch、fail、ok、drop，见对应 \*-684.log。已知 A 后连续 Enter 两次。改为 B 或查状态 503 均零追加，保留 draft684。正常与 POST 后模拟断线均仅向 c0 的 A 追加一次，按 turn_id=A 核对到已接收。均无普通发送或停止。

## 685. FC17 初始未知与核对失败（2026-12-18）

- [x] 同环境，node unknown685.cjs 分别传 ok、fail、drop，见 \*-685.log。初始查询均 503。恢复后仅向 A 追加一次，持续失败时零追加并保留正文。模拟 POST 已收但响应断开且核对 503，显示待确认，恢复后按 A 查到已接收，POST 仍为一次。无普通发送或停止。仅文本，引用和附件见 §617。
- [ ] §684–685 部分离开 3 秒样本有一个 Runtime 和编辑器弱引用存活，继续查堆。

## 686. 取堆定位 React DOM 选区引用（2026-12-18）

- [x] 2e8056bfa，§685 环境。/tmp/copaw-654.cIroNZ 下 node hold686.cjs drop、fail，见 hold686.log、fail686.log。核对恢复组离开时归零。持续失败组离开 3 秒和脚本第 31 秒均存活一个编辑器及一个 Runtime。两次快照的非弱引用路径分别经过 React DOM activeElement$1 和 activeElementInst$1，后者经 Fiber ref、LexicalEditor、props、activation 到 runtime。reader、所测订阅数、迟到发布均为 0。

## 687. 焦点控制与重复卸载（2026-12-18）

- [x] 同环境，node cycle687.cjs fail、draft、blur，各五轮，见 \*-687.log。模拟路由离开，失败后仍聚焦和仅键入不提交两组每轮均存活 1 个 Runtime、1 个编辑器。离开前主动 blur 组每轮为 0、1。在技能页聚焦并移出已有输入框后三组均为 0、0。未见逐轮累积。react-dom.development.js 的 focusout 清理两项选区引用。

## 688. 浏览器后退对照（2026-12-18）

- [x] 同环境，node back688.cjs draft，见 back688.log。从技能页点入模拟运行中聊天，键入后浏览器 goBack，3.5 秒后 Runtime、编辑器为 1、1。第二次先 Tab 再后退为 0、1。技能页输入框聚焦并移出后均释放。零发送、零停止。

## 689. 上游合并保留清单（2026-12-18）

- [x] Python stdin 读取 git diff --name-only 和 git show。main 5c3a05453 至 upstream/main 287dde136 的 198 个路径中，188 个在 HEAD 与上游无差异，10 个重叠。App 的 index.html 重定向、SessionActions 焦点恢复及 SessionItem 测试、AppBrand 与 Chat 资源路径、agent_management 部署路径及测试、reconnect 测试八文件的上游新增非空行逐行存在（忽略首尾空白）。en、zh 各四个记忆索引键值相同。对应行为证据见 §671、673、681–683。此为合并增量核对，不证明全部 FC 行为一致。

## 690. SDK 类型解析负对照（2026-12-18）

- [x] console 下 node /tmp/copaw-654.cIroNZ/types690.cjs，见 types690.log。按 tsconfig.app.json 选 vite-env、ChatNext/index 及两个只读查看器为根，TypeScript Compiler API 仅取诊断。正常 3841 文件、90 个 SDK 文件、零错误。仅在内存 CompilerHost 屏蔽 SDK 路径后 3731 文件、SDK 为 0，47 条诊断，直接 TS2307 位于 historyMessageWindowStore、sessionApi/index、turnUsage、sessionListStore。证实有类型依赖，未卸载、未构建。运行时证据另见 §657–658、680。

## 691. 空闲后退与最小方案（2026-12-18）

- [x] node idle691.cjs draft，见 idle691.log。改为空闲、正常查询，无流式恢复。复现 §688 数量变化。首次后退抓到 §686 相同选区引用，Tab 对照取堆未找到标记，最终均释放。不能倒推 §660 原样本同因。
- [ ] 待确认方案：仅在新版编辑器卸载前、焦点仍在本编辑器内时触发失焦，避免 React DOM 持有上一页编辑器与运行时。不移动其他控件焦点，不写草稿或改 SDK。先验证卸载时机及正常重渲染不失焦，再验空闲、执行中、组合输入、主动移焦和后退快照。当前只观察到最后一组残留，未见无界增长，未改业务代码。

## 692. 审批、工具、收件箱及插件事件（2026-12-18）

- [x] 2e8056bfa，沿用 §681 环境和 pytest 参数。tests/unit 下 `app/{inbox,approvals,routers/test_tool_calls_router.py,routers/test_tool_calls_stream_headers.py,test_approval_scope.py,test_community_inbox_isolation.py}`、`runtime/test_approval_command*.py`、`plugins/test_sdk_{channel_approvals,approval_event_bridge}.py`、`security/tool_guard/test_approval.py` 共 219 项通过，见 /tmp/copaw-654.cIroNZ/scope692.log。

## 693. B08、B09 与 B15 的范围对照（2026-12-18）

- [x] 同版本，隔离 Python stdin，probe693.log。实际 ApprovalService 和 ToolCoordinator 内存注入同 owner/session 下两条不同用户审批、两个不同 chat_id 的 offloaded 条目。get_approval_list 返回两项，不含 user_id/channel/chat_id。list_calls 返回两项，get_call 详情也未给 chat_id/root_chat。按 a 执行 cancel_running_for_chat 返回 (0, False)，两个后台取消标记均未置位。未调用审批写接口或真实工具。B15 不补齐 B08、B09 协议。

## 694. 补充回归选取（2026-12-18）

- [x] console 下选新版、原版、收件箱、Chat 与审批组件、hostSdk、通知及相关 utils/stores/hooks/contexts 测试，排除 files678.txt、base682.txt，另选 166 文件存 files694.txt。Vitest --maxWorkers=1，结果另记。

## 695. B12 失败说明清空位置（2026-12-18）

- [x] §681 隔离 Python stdin，probe695.log。分别新建临时 SQLite，TranscriptRecorder.start 后传 AgentResponse(Failed) 的 MODEL_EXECUTION_ERROR 与合成说明。observe → \_normalized_error 固定将 message 写为空串。直接 finish("failed", error=同一字典) 对照保留说明。关闭重开后 transcript_turns.error_json 和 get_page 用户消息的 qwenpaw_turn_state 一致。workspace.py 的异常兜底 finish_failed 也显式传空说明。§664 的 stamp_console_turn 为另一条路径。

## 696. B10 轨迹读取副作用（2026-12-18）

- [x] 同环境，probe696.log。临时目录重定向 \_TRACE_DIR 和 \_INBOX_PATH，合成两个 agent 各一条未读 cron 事件和成功轨迹。直接调用 Console get_inbox_trace 依次读取 a、b、a、missing，正文对应，缺失 404。前后三个文件字节及 mtime_ns 完全一致，两条仍未读。未进入详情，未覆盖鉴权中间件、真实事件或 B07 历史维护。

## 697. 历史、迁移与执行结算（2026-12-18）

- [x] 同 §681 pytest，files697.txt 的 17 文件涵盖历史附件、解析、投影、迁移维护、失败结算、Steer、transcript、console_turn_state 等。history697.log 264 项通过，5 项 Windows 专属路径用例在 macOS 跳过。

## 698. B12 重读结果接入新版（2026-12-18）

- [x] §695 两份 get_page 消息经 model_dump_json 写入 probe698.log。node read698.cjs，§677 真实外壳加模拟 API，见 read698.log。分别切入并刷新，四次均显示“本轮执行失败”，未展示错误码或合成说明，普通发送、停止和重连均为 0。turnOutcomes.ts 仅投影终态，ExecutionNotices 的顶层 error 与历史嵌套字段不同。
- [ ] 保持现有失败摘要约定。如要恢复详情，需先确认安全可展示字段，后端两条结算路径仅保存受控说明，前端再按轮读取并避免重复展示，补脱敏、历史兼容和刷新测试。不可直接落盘原始异常。未修改业务代码。

## 699. 原生 200% 缩放（2026-12-18）

- [x] 2e8056bfa。独立无头 Chrome 159.0.8154.108，临时空白用户目录，真实 localhost:5173 外壳、全模拟 API。/tmp/copaw-654.cIroNZ 下 node zoom699.cjs 确认浏览器设置的 zoomLevel。node native699.cjs light、dark，见 \*-699.log。用 chrome://settings/appearance 从 100% 切换到 200%，最后还原。CSS 视口 1440×873 → 720×436，DPR 1 → 2。两组页面均无横向溢出，822 字符草稿保持聚焦。停止按钮中心命中，各向 c0 停止一次，部分停止提示位于视口内，零普通发送。

## 700. 长输入裁剪与命中（2026-12-18）

- [x] §699 相同两组，node bounds700.cjs，见 \*-700.log。按祖先 overflow 裁剪，长编辑器可见纵向区间 240–368，提示 65–98，中心命中各自元素。键盘到末尾追加 END700，光标底边约 359。短输入后编辑器 320–368。首条历史在回底状态仅局部可见，另测上翻。

## 701. 缩放下恢复与上翻（2026-12-18）

- [x] recover701.cjs 首次从页面直接引用闭包 ctl 失败。改为在模拟流内提供 drop，node retry701.cjs light、dark，见 \*-retry701.log。断流后恢复按钮可点，重连中草稿 822 字符，点击停止后再上翻，首条历史可见部分 108–132。模拟追加一个流片段后仍在原位，向下滚动回到答案。每组初始及恢复共两次接流，停止一次，普通发送 0。模拟停止响应未结束流，不能据此判断服务端停止效果。

## 702. 恢复结算焦点（2026-12-18）

- [x] 同环境，node finish702.cjs light 或 dark 后加 stay，见 _-stay-702.log。恢复流未结束时焦点在 BODY，completed 并关闭流后回到编辑器。首次 moved 未实际移焦，排除。node focus702.cjs light 或 dark 后加 moved，见 _-focus702.log，明确确认“展开侧边栏”按钮先获得焦点，结算后仍保留。四组草稿 822 字符，零发送、零停止。

## 703. 缩放下的工具卡、SDK 与补充回归（2026-12-18）

- [x] §699 环境，沿用 §657 插件与历史，node tool703.cjs light、dark，见 \*-tool703.log。两组宿主会话 shared，Enter 展开并检查结果与原草稿、Space 收起，焦点始终在 summary，页面宽与视口均 720。离开后会话 null。只在最后主动导入原版的阳性对照中命中 SDK 主模块与 Context 拦截。Playwright 直接截图有局部裁剪，另取整页视口。
- [x] §694 extra694.log 166 文件 2306 项全部通过，含 React 异常栈与 jsdom 伪元素提示。三份清单去重后 283 个测试文件，§678 与 §682 重叠 ChatPage.coverage.test.tsx，测试项不相加。

## 704. 工具卡完整视口留证（2026-12-18）

- [x] 2e8056bfa，§703 两组各运行 node screen704.cjs light 或 dark，改用 CDP Page.captureScreenshot，临时目录 /tmp/copaw-654.cIroNZ 下 \*-screen704.log、{light,dark}-{closed,open}704.png。物理画面 1440×873。抽查浅色收起和暗色展开，工具输入缺失提示符合合成历史，输出需继续向下滚动。发现键盘焦点轮廓左边被截。

## 705. 工具输出可达性与焦点轮廓（2026-12-18）

- [x] 同环境，node result705.cjs light、dark，见 _-result705.log、_-result705.png。展开后向下滚动至 QA654_RESULT，两组正文 y=187–209，中心命中，返回 summary 后 Space 收起，焦点未丢。200% 下 summary 和裁剪祖先左边均为 80，outline 宽 2、偏移 2。node normal705.cjs light 的 100% 对照两左边均为 380，轮廓同样外扩 4 CSS px。
- [ ] 最小方案待确认。只调整 ExecutionViewer.module.less 中该执行过程 summary 的 focus-visible 轮廓位置，在裁剪边缘内绘制，避免修改滚动容器。复验两主题两缩放下文字、焦点四边、Enter 和 Space。业务文件未改。

## 706. 六项横向核查与待办划分（2026-12-18）

- [x] git diff dee5df0d1 HEAD 限定 conversation、conversation-host、ChatNext、plugins/hostSdk。除测试外仅 ActiveConversation 和 runtime、transport 的 execution 文件增加部分停止返回、展示和清理。§644、647 的慢准备及完成态证据仍适用。SDK 运行路径与类型边界分别见 §657–658、680、690、703。
- [x] 四入口复核。Composer 带编辑器附件，SDK 核 agentId/sessionId 后仅传正文，欢迎页与消息操作共用 submitPluginInput 并导入已上传文件，欢迎页另查空态且 requireIdle。共享 prepareSubmission 与 activation.submitInput，按 agentId/chatId 取得 prepare 租约，原生已有会话按 tracking/connection 判断是否需刷新状态，未知拒绝。普通提交用准备后的正文，追加使用原始正文、捕获附件和先前轮次。activation 结算附件，入口结算设置。conversation 组织派发和刷新，execution 持有执行连接及停止状态。入口防重复与作用域租约分工不同，未发现需合并的重复执行状态。
- [x] Steer 见 §616–617、684–685。流式分段见 §645–646。附件 100 次、断线恢复 20 次、切换 100 次、持续流 30 分钟见 §645、648、650、653、659。侧栏和编辑器保留分别见 §661、686–691。未重复长期压测，未恢复 FC31。
- [ ] B01–06 保留会话级停止、未知不自动重发、回放与持久化边界、会话级只读及可信计时约束。B07–10 见 §680、692–697。B11 暂停，B12 见 §695、698，B13 见 §664，B14–15 见 §669–670、676–677、693。真实跨代理、插件及现场签收仍缺。PATH 和仓库内未找到 paw-code-review，正式评审未完成，默认仍为 legacy。

## 707. 补充配置和插件回归（2026-12-18）

- [x] 2e8056bfa，console 下 git ls-files src 选插件、工作区、项目目录、会话设置、终端、思考、Advisor、技能、上传、Loop 等，排除 §678、682、694 清单。/tmp/copaw-654.cIroNZ/files707.txt，node node_modules/vitest/vitest.mjs run --maxWorkers=1，run707.log 共 94 文件，1208 通过、2 个预期失败。useSkills.paths.test.ts 空任务 ID 和启动未完成时取消为已有 it.fails，与 upstream/main 无差异，未改。

## 708. 附件回执（2026-12-18）

- [x] 同版本，沿用 §677 独立 Chrome、真实外壳、全模拟 API。临时目录 node attach708.cjs 360 dark，文件选择器提交 68 字节 PNG，文件名含中文、空格、#、%。503 后第一次重试收到空 URL，提示文件标识无效，再次重试成功，见 attach708.log。

## 709. 移除、迟到与拖放（2026-12-18）

- [x] node files709.cjs <宽度> <主题>，见 \*-files709.log。1440、360，高 850，light、dark。四组重复 §708 并键盘预览，Escape 返回预览按钮。再次上传中移除，signal 已取消，迟到成功未恢复附件。合成 drop 和 paste 各一份文本并移除。每组仅六次模拟上传，草稿不变，最终 Blob URL、普通发送及停止为 0，页面无横向溢出。未用系统剪贴板或真实文件服务。

## 710. 空态与键盘（2026-12-18）

- [x] empty710.cjs 首轮临时目录响应缺字段、默认模式多带斜线，排除。补齐目录、思考与模式响应后 node welcome710.cjs，参数同 §709。四组 /chat 空态、长输入无页面横向溢出，清空再输入 /、下键、Tab 得到 /clear 和尾随空格，保持聚焦，未发写请求。见 \*-welcome710.log。

## 711. Advisor 双模型（2026-12-18）

- [x] node advisor711.cjs、save711.cjs，模拟 awaiting_user 的 Advisor 和模型目录，真实页面显示主模型与 Worker。首次重新打开过早读取 select 得到空列表，改为等控件可见后复核。

## 712. 保存中关闭及失败重试（2026-12-18）

- [x] node review712.cjs <宽度> <主题>，360 另加 close，见 \*-712.log。四组第一次保存挂起，字段禁用、焦点在弹窗内。桌面保持打开，503 后焦点到重试；窄屏先 Escape 关闭，失败后从外部重试。重读后再次选择 Plus，挂起中关闭后返回成功。重新打开均为默认顾问与 dash:plus Worker，草稿保留，每组两次模拟写入，未改变真实配置。

## 713. 模拟插件入口组合注册（2026-12-18）

- [x] 2e8056bfa，/tmp/copaw-654.cIroNZ 下 node plugin713.cjs <宽度> <主题>，见 \*-plugin713.log。Chrome 159.0.8154.108，1440、360 × 850，light、dark，真实外壳，全模拟 API。沿用 §657 SDK 拦截，模拟入口脚本同时替换请求、响应正文及隐藏两类复制按钮。首次进入和刷新后每个文档均加载一次，先释放隐藏注册时正文仍被替换，复制按钮始终为 0。再释放正文注册后原问题与回答恢复，草稿未变。不能用此顺序单独证明隐藏生效。

## 714. 反向释放插件注册（2026-12-18）

- [x] 同环境 node reverse714.cjs，见 \*-reverse714.log。先释放两处正文替换，再依次释放请求、响应的复制隐藏。四组首次进入及刷新均 0→1→2，页面宽度等于视口，draft713 保留。两种顺序合计 16 次采样均无普通发送或停止。仅合成入口，真实插件组合待验。

## 715. Advisor 回执身份校验（2026-12-18）

- [x] 同四组，node wrong715.cjs，见 \*-wrong715.log。首次模拟保存成功响应，360 返回其他 agent_id 及正确 Worker 覆盖，1440 返回正确智能体但覆盖仍为 null。四组均显示模型配置待确认并聚焦重试。重读后用户再次选择，关闭后放回正确响应，再打开均为 dash:plus。各两次模拟 POST，草稿不变。

## 716. 共享 session 下同名附件迟到（2026-12-18）

- [x] 同四组，node late716.cjs，见 \*-late716.log。挂起 c0 上传，通过模拟路由历史事件切至 c1，上传同名图片成功后再放回前次 503。旧请求 signal 已取消，c1 仅一项已上传，无旧错误，草稿 new716 未变。移除后 URL 为 0，普通发送、停止均为 0。

## 717. 非空历史下的快捷指令派发（2026-12-18）

- [x] 同四组，node commands717.cjs，见 \*-commands717.log。共享 session 的 c0、c1 已有不同问题。分别输入 /compact 保留决定、/skills，关闭候选后快速按两次 Enter，模拟请求延时 400 ms 再回 completed。逐项解析八个请求，均为对应 u0、u1 和原文，每条仅一次，无重连或停止。未执行真实压缩、记忆或技能服务。
- [ ] 后续从 §718 续记。§691、705 方案未授权，保持业务代码不变。真实插件与后端、设备和网络、actual_zip、正式评审仍按 NEXT 保留。FC31 暂停。

## 718. 已确认修复范围与首轮验证（2026-12-18）

- [x] 2e8056bfa 工作树，用户确认优先处理 §691、705。仅改新版编辑器、对应测试及执行过程样式。B12 保持摘要，未改协议。
- [x] /tmp/copaw-654.cIroNZ/red718.log 复现卸载前未失焦。首版 layout cleanup 通过单测，但 node idle691.cjs draft 的 idle691-718.log 仍见 React DOM 选区持有 Runtime。撤掉该实现，改在路由卸载前处理。

## 719. 执行过程焦点（2026-12-18）

- [x] ExecutionViewer.module.less 仅为 process 的直接 summary 增加行内留白，轮廓向内偏移自身宽度。§705 脚本 result705、normal705，见 \*719.log，2px 轮廓偏移 -2px，结果中心可命中。重跑复用了临时目录中的同名结果截图，原始裁剪对照仍见 §704。

## 720. 编辑器历史导航焦点（2026-12-18）

- [x] ConversationEditor 在 popstate 捕获阶段核对路径，仅失焦当前有焦点的编辑器。监听随组件清理。补重渲染、同路径、不同路径、其他按钮及不误发断言。console 下 Vitest run --maxWorkers=1 ConversationComposer.test.tsx ExecutionViewer.test.tsx ConversationTimeline.test.tsx ChatNext.test.tsx，final720.log 四文件 450 项通过。首轮静态检查路径被合并为一个参数，改用数组后 ESLint、Prettier、tsc -p tsconfig.app.json --noEmit 全通过。
- [x] §688、691 同环境，独立 Chrome 真实外壳、模拟 API。idle720.log、running720.log 两组直接后退及先 Tab 后退，首次采样 Runtime、reader 均归零，编辑器弱引用仍可见一个，空闲组堆快照不再找到标记。ime720.log 两宽度中文组合输入均为“你好”，零发送、停止。验证范围限历史导航。

## 721. 焦点轮廓截图复验（2026-12-18）

- [x] node screen721.cjs <主题> <缩放>，light、dark 与原生 100%、200% 组合。四组 Enter 展开、Space 收起均保持焦点，页面宽度与视口一致。见 _-721.log、_-closed721.png、\*-open721.png。浅色 100% 截图左边完整。

## 722. 不转移焦点的回收对照（2026-12-18）

- [x] node gc722.cjs draft，见 gc722.log。执行中后退，不再操作其他输入框，三次 CDP 强制 GC 后 Runtime、编辑器及 reader 均为零，堆快照未找到标记。未推断自然回收时间。未构建、提交或推送，FC31 仍暂停。

## 723. FC31 恢复验收

用户已授权恢复。2e8056bfa 含 §718–722 工作树修改。仅做隔离测量与交接，优化另行确认。

- [x] 校准身份、可见正文绘制与输入信号，核验缓存。
- [x] 分组采样切换与刷新，补规模、导航、故障及两版对照。
- [x] 保存逐样本、瀑布与轨迹，分析超时，更新矩阵和 NEXT。

## 724. FC31 测量口径和基线（2026-12-19）

- Apple M2 Pro，macOS 15.5，Node 22.23.4，独立无头 Chrome 159.0.8154.108，1440×900。localhost:5173 已运行的 Vite 开发外壳，预置版本，隔离浏览器上下文，fetch 合成 API，auth disabled，CDP 阻断真实 API 与外部请求。未改系统网络或真实数据。已有 console/dist 和 dist-tauri 分别早至 12-09、12-03，不能代表本工作树。无现场样本，未构建。
- 本机 /tmp/copaw-654.cIroNZ，node fc.cjs 模式 版本。base、off、extra、more、trace、diag 默认 next，compare 分别传 legacy 和 next。脚本在校准中迭代，原始 JSONL 按组名加 723 保存。诊断组 d 对应 diag，tr 对应 trace。trace723.json 为 CDP 轨迹，water723.json 为 626 条资源记录，API 瀑布在各行 api。临时文件可能清理，逐次摘要见 [CSV](fc31/723-samples.csv)。
- 短基线 3 轮，每轮一问一答，3 个侧栏会话共用 session_id，user_id、chat.id 和正文标记独立。新版 limit=5，原版按其详情接口返回 6 条。捕获 click 或从 navigationStart 计时，核对 resolve、对应历史请求、路径、目标正文 DOM 和 Chrome Element Timing renderTime。只标记目标历史文本，空历史标记欢迎语。frame 为额外命中检测，长代码可使首行滚出，不能代替 paint。输入单列为正文 DOM 出现后首次帧检测可编辑且可命中，空态取欢迎绘制与输入较晚者。该输入值为保守观测，不代表允许发送。按最近秩计算 P50/P95/最大，单位 ms。
- base 首访 704，输入 656.4。20 次 A/B 切换 85.1/106.9/116.1，输入 68.4/84.4/101.7。20 次热刷新 396/424/556，输入 397.3/450.3/548.5。20 次禁用缓存刷新 496/544/580，输入 514.7/542/572.2。均无超时。off 禁用 HTTP 缓存后同页切换另 20 次 77.3/90.1/115.5，输入 68.2/74.7/106.4，模块仍驻留。未用 page.route 测冷热。热刷新每次 transferSize=0 且 decodedBodySize>0 共 100 条，合计传输 157500 B，禁用后 0 条、26419513 B。首次访问仅指全新浏览器上下文，Vite 服务已运行。
- base 热/冷分段中位数依次为起点到 resolve 231.7/321.1，resolve 0.5/0.5，至 messages 发起 20.2/28.6，messages 0.5/0.5，响应至正文 DOM 131/136.6，DOM 至绘制 9.4/10.2。各段独立统计。§188 的 1323.1 ms 未在该组重现，测量环境和缓存证据不同，不据此关闭 B11。

## 725. 场景补测和超时

- extra 热刷新 1、5、20、50 轮分别 476、352、388、416。more 100/500 轮 492/408，按总数和游标生成最近页，点击加载更早分别请求 before=195/995，正文增至序号 190–199、990–999。extra 首次漏 snapshot，未合入旧页，补稳定 snapshot 后复验见 moreerr。侧栏 API 返回 100/500/1000 条分别 384/392/396，仅量首屏。
- more 空态 428，图片、WebM、无效音频重试和 PDF 入口 516，约 1.05 MB 工具 JSON 加 2000 行代码 384，执行中历史 424 且模拟 reconnect 返回 start 和 replay_end。未实测媒体服务。extra 大工具另一次 816，输入 1128.7，正文达标但输入滞后。extra 媒体和空态首轮缺绘制信号，保留未核验记录，已由 more 补测。
- more 直接链接 384，后退 96.5。30 ms 间隔程序点击 A→B→A、A→B→C→A，末次点击至 A 绘制 80、77.1，抽样路径与正文匹配，非逐帧证明。extra 从 default resolve 至 other，历史请求 X-Agent-Id=other 且显示 BODYotherc0，396。仅覆盖合成跨身份解析。
- extra 每个 API 加 180 ms 为 736。单独延迟 thinking 1100 ms 为 356。延迟 messages 1100 ms 为 **1420**（#14），延迟 resolve 1100 ms 为 **1464**（#15）。off #22 仅对该页面资源模拟 60 ms、下行 3500000 B/s、上行 500000 B/s，禁用缓存，**7592**，输入 10683.2，resolve 7466.3 才开始。模拟 fetch 不经过 CDP 限速。以上超时均保留，FC31 未通过。
- d 仅诊断，Playwright route 插桩 historyWindow.ts 与 React 提交钩子，缓存失效。首次钩子缺 renderers 导致启动失败，弃用 diag723，修正后 d723 四次转换开始到合并发布 0–0.4，发布至含正文的提交 176.3–257，包含等待及其他工作。#4 千条侧栏 **1588**，resolve 已到 1358.4，不能归因于侧栏。部分诊断与原版预跑重叠，不能用于横比。tr 单次录制冷刷新 740。

## 726. 两版对照与优化建议（待确认）

同一 compare 脚本，独立浏览器，先原版后新版。相同的三轮数据源，各版本沿用自身历史接口和分页。CSV 的 compare 为原版，next 为新版。逐行记录相对毫秒，resolve 和 history 取目标最后一次请求，空白表示缺数据或不适用。within、over 分别表示按时和超时，unverified 不签收。legacy、old 为原版预跑，保留缺信号及超时样本。原版切换可先请求历史或复用数据，无法按新版 resolve 后取历史的链路核验，表内仅供观察。

| 场景          | 原版正文          | 新版正文       | 原版输入             | 新版输入          |
| ------------- | ----------------- | -------------- | -------------------- | ----------------- |
| 首访各 1      | 1692              | 680            | 1661.5               | 632.9             |
| 切换各 20     | 390.9/411.7/428.1 | 84.5/107.1/131 | 326.1/356.8/357.2    | 67/86.9/109.8     |
| 热刷新各 20   | 1168/1324/1364    | 392/468/492    | 1146.1/1290.6/1346.1 | 395.8/459.3/484.2 |
| 禁用缓存各 20 | 1436/1672/1904    | 500/540/648    | 1410.3/1646/1886.5   | 506.2/550.3/638   |

原版 #1、#22–61 全部超过 1 秒，新版此组无超时。此结果限开发环境。以下按证据和预期收益排序，均未实施。

1. 优先核对匹配版本的发布包启动瀑布。开发环境前三大模块合计约 10 MB，弱网绝大部分时间花在 resolve 前。若发布包也存在相同依赖，再按实际引用拆出非聊天路由、非首屏图标和插件，逐一对照冷启动传输与正文绘制。开发模块大小不能直接折算生产收益。
2. 对发布至提交之间的等待做 React Profiler 归因。先查首屏同步工作和挂起依赖，再决定是否推迟非必要组件。短页转换合并收益很小，不优先改。保留输入与流恢复限制。
3. 采集真实 resolve、messages 分段及排队时长。单接口已超过 1 秒时，前端无法独立保证门槛。仅在证实服务侧瓶颈后评估索引或缩减首批响应，保留 canonical 身份校验。§178 的预解析及 §187 的输入延后不直接重做。

## 727. FC31 优化实施清单

已确认按 §726 执行。没有对应产物时先用隔离开发外壳验证，保持不构建、不提交、不推送。

- [x] 复查启动依赖与历史尝试，定位实际提交开销。
- [x] 验证小范围候选的资源、正文和输入收益，仅保留有证据的改动。
- [x] 回归、差异检查，更新交接。

## 728. 首屏归因与快捷设置延后加载（2026-12-19）

- [x] 仍在 §724 环境与工作树。/tmp/copaw-654.cIroNZ 下 node profile727.cjs profile 的 prof727 记录 React DevTools 提交钩子。4 次 messages 返回到正文 DOM 分别 173、67、131、68 ms，期间 5–7 次提交，根节点 actualDuration 逐次四舍五入后合计 12、6、13、5 ms。该指标只估计已提交树的渲染工作，未含全部挂起、调度、布局和副作用。cpu727.py 读取 §725 轨迹 500–730 ms 片段，含约 55 ms idle。没有证据把整个等待归为 React 同步计算。
- [x] 复查 §165、194。仅替换主题入口仍有多处设计库引用，未引入包内私有路径。侧栏在弹层未打开时就加载了快捷设置面板、样式、头像选择器。改为 lazyWithRetry，在首次显示时加载。PlatformAccess 仍有独立使用方。未改路由、权限、身份、历史和流恢复。
- [x] red727 确认原版首次渲染已执行面板模块，red728 确认首个候选面板异常会影响侧栏。fault727 人为阻断首次导入，12 秒观察期内原侧栏落入恢复界面，正文仍在。最终按 TerminalBoundary 先例复用 ConversationPageBoundary，仅在弹层挂起或显示重试。fault728b 实测阻断首次请求后侧栏仍在，切换到 c1 并核验目标绘制，再开面板第二次请求成功。Esc 返回触发按钮，重开不重新请求。首轮键盘探针误选模型及用量按钮，调整为带标题、标签和展开状态的设置触发器后复验。 retry728 另验同一弹层点击重试，第二次请求成功，未刷新页面。

## 729. 资源、正文及输入对照

[227 条逐次记录](fc31/727-samples.csv)，原始组名后加 727，汇总脚本 summary727.py。node fc.cjs compare next 对应 before（修改前）、after（首版候选）、final（局部重试版）。node fc.cjs off 对应 weak（首版候选）和 finaloff（最终版）。均沿用 §724 起止点。下表为 P50/P95/最大值，单位 ms。每次首次访问单列，其余各 20 次。

| 场景         | 改前正文         | 最终正文         | 改前输入          | 最终输入          |
| ------------ | ---------------- | ---------------- | ----------------- | ----------------- |
| 首次访问     | 748              | 696              | 691.3             | 645.6             |
| 切换         | 87.2/105.5/124.9 | 86.6/103.2/113.8 | 70.9/93.6/102.2   | 67.9/85.8/106     |
| 热刷新       | 392/508/556      | 388/420/504      | 400.9/499.1/549   | 388.9/434.5/494.4 |
| 禁用缓存刷新 | 496/524/544      | 504/524/560      | 498.1/561.9/565.4 | 508.6/583.1/620   |

- 最终版禁用 HTTP 缓存同页切换正文 87.7/114.7/124.9，输入 69/98.4/100.1。热刷新缓存命中 100，传输 157500 → 156000 B。禁用后命中 0，传输 26419513 → 26307652 B。两组首屏采样资源数均从 626 降到 621。保留按需加载以减少未打开面板时的请求。冷刷新正文及输入中位数略升，改前部分热样本与键盘探针重叠，不能声称稳定提速。
- 超时仅两条，均为 §725 同条件弱网。weak #22 正文 7724，输入 10784.8。finaloff #22 正文 8084，输入 10649.7，resolve 7548 才开始，messages 7559.4 返回，DOM 8076.3。5 个请求的节省无法解决开发资源整体传输问题。FC31 未通过。无匹配构建和真实 API 数据，不能据此修改真实后端或归因 B11。
- [x] pass729 记录 Vitest run --maxWorkers=1，Sidebar.render、SidebarSettingsPanel、ChunkErrorBoundary（含 readiness）、ChunkRecoverySuspense、lazyWithRetry、ChatNext.firstHistory、TerminalDock.recovery 共 8 文件 109 项通过。test728、test729 中 jsdom 对重试后面板的 toBeVisible 失败，改为核验触发器仍展开、面板挂载且弹层未标为隐藏、重试按钮卸载。真实 Chrome 另由 visible729 核对第二次请求后“外观”可见及 Esc 还原焦点。应用 tsc --noEmit 与 Prettier 通过。ESLint 无错误，Sidebar 两处既有 language 依赖警告。git diff --check main 和 upstream/main 通过。未构建、提交、推送。

## 730. 生产包验收计划

用户确认按计划继续，验收无问题才提交。保留现有工作树，隔离构建，不推送。

- [x] 从当前源码制作生产包，验证构建检查与压缩资源。
- [x] 隔离静态服务和模拟 API，复测常规、扩展场景和弱网，排查启动依赖。
- [x] 记录门槛与结论，仅在全部通过时提交。 验收未通过，未提交。

## 731. 隔离生产构建和首屏复测（2026-12-19）

- [x] 2e8056bfa 含工作树 §718–722、727–729。复制当前 console 源码与依赖到 /tmp/copaw-730.f5uIIP/console，排除 .env.local 和旧产物，清空 TOKEN、API 基址、basename。首次缺仓库外层 SDK 及 computer-use locale，补齐同一工作树对应源文件，npm run build:prod 通过。diff -qr 核对 console/src 一致。Node 22.23.4、npm 10.9.9、Vite 6.4.1。retry.log 记录 import.meta 在 IIFE 中为空、design 重导出循环等警告。Monaco 样式、预压缩 899 个资源、初始包预算通过。manifest SHA-256 fc610c7366cda7eeccaafb2405308f15ff7c918c07ed2858e3f6a1758bf7b5f1。
- [x] 延用 §724 的设备、Chrome、身份、输入和绘制口径。/tmp/copaw-654.cIroNZ 的 prod730.cjs，OUTPUT 指向上述临时目录，分别运行 compare next、off next、extra next、trace next、compare legacy。仅回环静态服务，HTML no-store，assets 协商 Brotli 与一年 immutable。无真实后端。trace730.json、water730.json、offnextnetwork.json 及分组 JSONL 为本机临时证据。[逐次结果](fc31/730-samples.csv) 使用各组内编号，nearest-rank，单位 ms。
- [x] 入口静态预算仅覆盖 3 个资源，未压缩 0.156 MiB、Brotli 0.049 MiB。实际新版首次访问采样期共 372 条资源记录，含异步模块与绘制后的加载，244 条 Brotli，快捷设置未加载。每次热刷新命中 367 条，传输 201262 B，禁用缓存命中 0 条，传输 1724760 B。原版走同一产物的 legacy 分支，切换可复用历史或先取历史，20 次切换仅作速度参考，标 unverified。

| 场景          | 新版正文        | 新版输入          | 原版正文          | 原版输入          |
| ------------- | --------------- | ----------------- | ----------------- | ----------------- |
| 首次各 1      | 364             | 403.9             | **1036**          | 1007.1            |
| 切换各 20     | 77.3/91.3/122.1 | 59.4/69.3/100     | 262.4/293.6/327.5 | 238.8/258/266.4   |
| 热刷新各 20   | 184/192/208     | 209.4/224/249.6   | 660/684/688       | 638/663/665.1     |
| 禁用缓存各 20 | 256/284/292     | 253.8/271.7/284.3 | 740/772/856       | 715.1/758.2/827.9 |

- [x] off 同页禁缓存切换 20 次 73/89.7/109.8，输入 61.3/73.5/90.4。extra 各 1 次，1/5/20/50/100/500 轮 208/192/196/192/192/188，后两项再翻一页。100/500/1000 条侧栏 332/324/320。媒体 208，大工具和代码 200，执行中历史和重连 200。跨智能体 192，历史请求头 other。空态 280，直接链接 196，后退 78.2，两种快切最终目标 67.9/58.5。
- [ ] extra #14 messages、#15 resolve 单独注入 1100 ms，正文 **1256、1272**。thinking 同延时 192，每 API 180 ms 为 672。人为延迟已超过预算，不能推定现场接口存在相同延迟。off #22 弱网冷刷新 **2992**，输入 4452.6。延用 §725 的 CDP 60 ms、下行 3500000 B/s、上行 500000 B/s。resolve 2347.5 才开始，messages 2492.4 返回。第 1 秒 assets 已发起 176 个加载、仅完成 69 个。主 i18n 加载起点 190，请求实际发出 1366，完成 1463。中文资源 1472/2187/2291，ActiveConversation 2192/2463/2546。HTTP/1.1 排队值得优先验证。

## 732. 生产包弱网对照与快切录帧

- [x] 同机同包同限速。h2730.cjs 仅在独立测试上下文访问临时自签证书回环服务，核实资源 nextHopProtocol=h2。#22–24 正文 772、768、768，输入 1022.8、1018.9、1019.4。最后一次第 1 秒内完成全部 367 个 assets。HTTP/1.1 对照仅完成 69 个。两组包含 TLS 和本地服务实现差异，不保证部署效果。
- [x] priority730.cjs 仅在模拟 HTTP/1.1 响应添加 Link，优先预加载 i18n、中文、版本和路由模块，未修改产物。#2–4 正文 **2952、2864、2924**，输入 4407.9、4310.8、4409.5。最后一次两份语言相关资源已在 196 ms 内完成，但首秒仅完成 73 个 assets。单独预加载语言资源不足，未落地。优先检查部署链路能否复用 HTTP/2，再评估合并高频共同依赖与推迟无关模块。不能靠放宽超时或绕过 resolve 达标。
- [ ] extra 两次快切最终正文均为正确目标，但间隔采样发现路径变化时仍有上一会话内容。rapid730.cjs 20 轮 50 次程序点击，286 个有命中正文的动画帧回调中 47 次身份不一致。回调不等于绘制，继续用 CDP Page.startScreencast 每帧 PNG 复核。仅探针为地址加固定色标，为实际正文元素按身份加背景色。五轮交替 A→B→A 与 A→B→C→A，间隔 30 ms。film730.cjs 97 个可读标记帧中 6 帧错配，mouse730.cjs 真实浏览器鼠标事件另 96 帧中 9 帧错配。不是发生概率估算。见 /tmp/copaw-730.f5uIIP 下 film2.log、mismatch.png、mouse.log、mouse.png。例图中地址 /chat/c0，标题 QA654Chat1，正文 BODYc1X1–X5。未观察到跨智能体泄露，未验证旧输入是否可发送。
- [ ] Sidebar 新版分支直接 navigate，当前 BrowserRouter 默认通过 startTransition 更新位置。优先验证地址先变化、旧 React 树仍在显示这一假设。建议先加回归，再仅对新版切换隔离旧正文与输入，保留身份解析、草稿及回退行为，复测两种快切、键盘、后退、跨身份和弱网。未确认前不改业务代码。FC31 未通过，未提交、未推送。

## 733. 已确认处理快切与弱网

- [x] 仅在新版聊天挂载时关闭浏览器路由的过渡调度，验证输入、旧正文与回退隔离，保留原版和其他页面行为。
- [x] 隔离试验合并小资源，检查生产包体预算、弱网和懒加载边界，仅保留通过验证的方案。
- [x] 复跑测试、生产构建和录帧，归档。验收无问题才提交，不推送。 仍有两项超时，未提交。

## 734. 新版浏览器导航隔离（2026-12-19 至 20）

- [x] 2e8056bfa 工作树。ConsoleRouter 保留原 BrowserRouter 和 basename，只有 NextRouteContent 挂载时将 useTransitions 置为 false。旧页面不再因过渡调度保留在新地址下。原版、显示其他路由时和独立桌面 MemoryRouter 沿用既有行为。未改 resolve、历史合并或发送权限。
- [x] ConversationRoute.test.tsx 在下一次 resolve 挂起时同步检查旧目标已经卸载。/tmp/copaw-730.f5uIIP 下 red733 修复前失败，green733 修复后 28 项通过。suite733 的 App.runtime、conversation-host、Sidebar.render、ConversationRoute、ChatNext.firstHistory 等 9 文件 224 项通过。ESLint 无错误，App 三处原有警告。
- [x] §731 同机，/tmp/copaw-654.cIroNZ 下 editor733.cjs 对旧产物 dist730 复验。control733.log 236 个动画帧回调有 22 次地址与旧正文或编辑器身份不一致。首个路由修复实验包 dist733 的 244 次中为 0，鼠标快切录帧也未见错配。前后均能输入，未发送，B 不含 A 草稿；后退 A 未恢复该未发送文本，未新增草稿持久化。

## 735. 生产分包候选取舍

- [x] 仅在临时目录对生产构建比较。min733.log 的 Rollup 32 KiB 小块合并引入 12 条循环警告，新版首屏额外加载 chat-vendor，弱网 2448 ms，弃用。dist734 直接按静态依赖分组在 markdown-vendor 初始化前访问变量，真实外壳失败。dist735 先分配 Markdown 和 i18n 共享依赖后无循环，弱网正文 1316、1272、1300 ms。仅诊断响应头提前加载新版模块后降至 768、760、772 ms，说明版本选择和路由工具不能被并入大外壳；未硬编码预加载新版。
- [x] dist736、738 尝试截断 UI 库重导出遍历均产生循环，736 实际启动报错，弃用。dist737 保留原有 vendor 分类，入口依赖保持自动拆分，导航、鉴权、主题、UI、外壳、会话与输入相关的静态依赖按顺序只分配一次，保留动态边界。HTTP/1.1 弱网 796、804、792 ms，无循环警告。采用此方案，代价为首次传输量增加。未改桌面构建策略。

## 736. 最终生产构建及快切复验（2026-12-20）

- [x] §731 同一隔离目录下同步当前 console/src、vite.config.ts、scripts/startup-chunks.ts，npm run build:prod。production739.log 记录构建通过，Monaco 检查、677 项预压缩、初始包预算 0.150 MiB 原始、0.046 MiB Brotli。保留 IIFE import.meta、混用静态和动态导入及大块提示，未出现循环块警告。构建后外层脚本误用 zsh 只读变量 status，已单独复核两项检查及目录差异。dist739 与候选 dist737 逐文件一致，manifest SHA-256 5f65315147464147aeb9c07e3fd6208894a09a855ef7a27db2fb51fbe217d34c。构建、启动分组和初始预算测试 3 文件 21 项通过。
- [x] 最终产物 /tmp/copaw-730.f5uIIP/dist739，证据在同级 739 子目录。沿用 §732 的 film730.cjs 和 mouse730.cjs，各五轮，路径序列符合预期。程序点击 94 帧、浏览器鼠标 102 帧可读取标记，错误正文均为 0。editor733.cjs 实际输入草稿后切换、后退并快切十轮，239 个帧回调无旧正文或旧编辑器错配，零发送。后退不恢复未发送文本与原版测试包 dist730 相同，未改变该行为。

## 737. FC31 最终复测与剩余门槛

[逐次记录](fc31/739-samples.csv)。沿用 §724、731 的隔离数据和最近秩统计，Chrome 159.0.8154.108，1440×900。API 全为合成数据，无真实服务签收。基础样本 3 轮，时间为 ms。compare 用 prod730.cjs compare next，off 用 off739.cjs off，h2 用 http2739.cjs off。首次访问正文 312，输入 342.3。

| 新版场景                | 次数 | 正文 P50/P95/最大 | 输入 P50/P95/最大    |
| ----------------------- | ---: | ----------------- | -------------------- |
| 切换                    |   20 | 74.9/87.8/104.5   | 54/65/84             |
| 热刷新                  |   20 | 168/184/240       | 160.3/169.6/221.7    |
| 禁用缓存刷新            |   20 | 176/208/216       | 200.8/217.1/224.8    |
| 禁用缓存同页切换        |   20 | 74.6/89.6/102.6   | 54.9/65.4/83         |
| HTTP/1.1 弱网禁缓存刷新 |   20 | 792/804/808       | 1070.7/1081.4/1086.3 |
| HTTP/2 弱网禁缓存刷新   |    3 | 788/804/804       | 967.9/974.3/974.3    |

- [x] §731 同样 60 ms、下行 3500000 B/s、上行 500000 B/s。新版首次访问采样期资源 372 → 47，禁缓存传输 1724760 → 1946091 B，增加 221331 B。热刷新命中 42 条，传输 201262 B。未请求 chat-vendor、editor-vendor 或 SidebarSettingsPanel。HTTP/1.1 最后一次 next-display 加载起点由 2192 提前到 257，完成由 2546 提前到 484。见 739/http1last.json、trace730.json。弱网正文达标，HTTP/1.1 输入仍超过 1 秒，按独立指标记录。
- [x] extra 各一次，1/5/20/50/100/500 轮 212/172/176/172/180/172，100/500/1000 条侧栏 248/260/252，媒体 216，工具代码 180，执行中 164，跨身份 184，空态 200，直接链接 172，后退 54.5，快切最后一次点击 47 和 58.8。每个 API 延迟 180 ms 为 688，thinking 单独延迟 1100 ms 为 176。
- [ ] extra #14 模拟 messages 延迟 1100 ms，124.1 发起、1227.9 完成、正文 **1256**。#15 模拟 resolve 延迟 1100 ms，64.5 发起、1168.8 完成、正文 **1212**。必要响应返回前已超过门槛。不能使用旧数据或跳过校验，不能据此认定真实后端超时。FC31 保持未通过，按用户条件不提交、不推送。
- [x] 同包 legacy 首次 840，热刷新 540/564/652，禁缓存刷新 612/644/668，切换观察值 239.4/262.1/273.7。原版先取历史或复用缓存，20 条切换仍标 unverified。生产快捷设置 Enter、Esc、焦点返回与重开正常。首轮仅阻断一次未出现重试按钮，改为在首次打开期间持续阻断，retry2.log 记录两次请求失败，恢复网络并点重试后第三次加载成功。
- [x] git diff --check main 和 git diff --check upstream/main 通过。待获取真实慢接口样本后分解后端耗时；继续保留身份校验和原门槛。

## 738. FC31 必需请求延迟及故障恢复诊断

2e8056bfa 工作树。沿用 §737 门槛。不接入用户数据和真实服务。临时证据目录 /tmp/copaw-738.3Urb3m。

- [x] 在临时 HOME 和工作目录用 .venv/bin/python measure.py，使用合成配置、真实 JsonChatRepository 和 SQLite TranscriptStore，直接调用 resolve_chat、get_chat_messages 并序列化。每轮一条 2500 字符消息，取最新 5 条。results.jsonl 每组 20 次。下表为最近秩 P50/P95/最大值，单位 ms，不含 HTTP、鉴权中间件和浏览器。

| 智能体 × 每个会话数，目标轮数 | resolve             | messages          | 串行合计            |
| ----------------------------- | ------------------- | ----------------- | ------------------- |
| 1 × 5，5                      | 0.43/0.51/1.43      | 4.35/4.67/4.92    | 4.81/5.35/6.10      |
| 1 × 1000，500                 | 5.12/5.53/6.95      | 39.32/92.97/93.35 | 44.55/98.00/98.50   |
| 10 × 1000，5                  | 55.42/113.19/121.58 | 38.24/47.35/95.93 | 95.44/153.91/161.42 |

- [x] compare.py 交替对照，每组各 20 次，ab.jsonl。messages 每次调用 get_chat 7 次，含初查、steer 和 5 轮分叉能力查询。仅在临时脚本中复用同一请求第一次读取的对象，静态数据每对响应序列化一致。上表三组 messages P50 分别从 5.09、40.41、38.37 降至 3.07、9.97、8.12 ms。尚未验证并发删除、归属变化，未改后端。若获准优化，先测这些边界，避免跨请求缓存。
- [x] 在 /tmp/copaw-654.cIroNZ 以 BUILD 指向 dist739、OUTPUT 指向证据目录，node /tmp/copaw-738.3Urb3m/fault.cjs fault。Chrome 模拟 A→B，resolve、messages 分别延迟 1100 ms，点击后 700 ms 采样均未出现旧正文，1550 ms 采样均有 B 正文。分别返回 503 一次场景，恢复接口后 resolve 可点重试并看到 B，messages 只显示请重试，无重试按钮，见 fault.log。
- [ ] 新版首屏历史失败增加当前会话重试入口并验证切换隔离，待确认。两条强制延迟均超过 1000 ms，继续保留 §737 失败结论，未提交。

## 739. FC31 已确认的重试与重复读取修复

- [x] 首屏历史错误提示内增加重试，复用 activation.refresh。原有刷新功能保留。原测试找不到提示内重试按钮，修复后空历史恢复欢迎页，重试期间切换到另一智能体的同名会话，迟到响应不覆盖新正文，未发送消息。
- [x] 复用请求内的会话信息计算分叉能力。原测试 5 轮调用 get_chat 7 次，现为 2 次。回执处理可能写入状态，保留二次查询，读取到会话删除、用户、频道、会话标识或应用归属变化时返回 503。独立分叉能力接口仍单独校验，无跨请求缓存。
- [x] 2e8056bfa 工作树，临时证据 /tmp/copaw-738.3Urb3m。pytest -q tests/unit/app/chats/ -rs 通过 667，跳过 5 个 Windows 专项。Vitest ChatNext 及运行时定向测试 4 文件 156 项通过，保留 jsdom 样式及异常场景日志。两份前端文件 Prettier 通过。
- [x] 用 §738 measure.py 重跑，每组 20 次，fixed.jsonl。按 §738 表顺序，messages P50/P95/最大值为 3.18/3.79/3.95、15.11/26.60/68.01、13.63/18.10/27.19 ms。resolve 加 messages 分别为 3.62/4.26/5.31、20.24/31.88/73.11、71.62/128.10/138.84 ms。单智能体 1000 条会话 500 轮 messages 中位数下降 61.6%。此为隔离函数计时，未测真实部署。
- [x] [后端逐次对照](fc31/740-backend.csv)。page 和 enrich 为 messages 的子阶段。首屏重试只在未取得历史页时显示，翻页失败保留原位置，继续使用加载更早消息入口，已覆盖回归。
- [x] 复测耗时，核对两条分支差异，保持原门槛和提交条件。见 §740。

## 740. FC31 重试恢复与性能复测

- [x] §731 同环境在临时目录更新两份前端源码后 npm run build:prod 通过，初始包 0.150 MiB，Brotli 0.046 MiB。保留 import.meta、动静态导入和大块提示。日志 /tmp/copaw-738.3Urb3m/buildfinal，浏览器原始记录在同级 final 目录。Chrome 159.0.8154.108，沿用 §737 HTTP/1.1 模拟 API 和计时口径。浏览器未接入 §739 的后端，不能合并两组耗时。
- [x] fault.cjs 分别延迟 resolve、messages 1100 ms 以及分别注入 503。A→B 后 700 ms 采样无 A 正文。两项 503 均有重试入口，恢复接口点击后回到 B，四组后续采样均有目标正文。此处只判断恢复与隔离。
- [ ] extra #14 messages 从 110.3 到 1213.6 ms，正文 1260 ms。#15 resolve 从 81.3 到 1184.8 ms，正文 1224 ms。两项注入耗时超过 1000 ms，FC31 仍未全部通过，未提交、未推送。
- [x] prod730.cjs extra next、compare next 和 off739.cjs off next [逐次记录](fc31/740-samples.csv) 共 127 条，125 条达标。热刷新命中 42 条，禁用缓存命中 0 条。每组 20 次，单位 ms，P50/P95/最大值。git diff --check main 和 git diff --check upstream/main 通过。

| 场景                    | 正文            | 输入                 |
| ----------------------- | --------------- | -------------------- |
| 切换                    | 73.3/90.9/103.7 | 53.3/68.4/85.5       |
| 热刷新                  | 172/184/240     | 155.4/171.1/220.8    |
| 禁缓存刷新              | 180/212/220     | 202.1/209/209.7      |
| 禁缓存切换              | 73.6/87.2/92.3  | 52.2/63.3/76.2       |
| HTTP/1.1 弱网禁缓存刷新 | 796/808/812     | 1072.2/1088.3/1097.3 |

## 741. 功能分支推送与下一步

- [x] 用户授权按判断推送功能分支。代码和回归测试提交 35ea290dc，origin/unified-conversation-followup 从 2e8056bfa 快进，git ls-remote 已验证。保留 §740 两条失败，未合入 main，未切换默认版本。
- [x] 复核 §672，当前 dist 中没有两种 harness 对应的 ZIP。未构建插件或改动用户环境。
- [ ] 优先补 FC31 端到端证据。隔离生产包连接临时后端，使用合成会话和独立数据目录，实测 resolve、messages 和目标正文绘制，复查 1000 条目录、500 轮、跨智能体切换与冷、热刷新。分开记录故障注入、隔离实测和真实部署，保留 1 秒标准。
- [ ] 发布前继续核对审批、任务和工具操作归属，待有真实插件产物和设备后补验。保持 legacy 默认。

## 742. 隔离联测与发布复核

- [x] a529c76ff 工作区干净，§740 临时包 index.html 存在，console/src 递归比较一致。
- [x] 回环联测、逐次计时及缓存核验。[逐次记录](fc31/742-samples.csv) 以点击捕获或 navigationStart 为零，单位 ms。resolve、messages 为 Resource Timing 起止，dom 为正文插入，paint 为目标正文 Element Timing，post_messages 为响应结束到绘制。input 为正文插入后首次检测到可见编辑区，未实发。hits 为当前文档累计零传输且有解码内容的资源数。热刷新每次 42，禁缓存每次 0。
- [x] /tmp/copaw742.vYjxQU 下 server.py 与 run.cjs compare next，沿用 §740 包及独立 Chrome 159。FastAPI 回环适配器调用项目 resolve_chat、get_chat_messages，临时 JSON 每智能体 1000 条，两个 SQLite 目标各 500 轮单条用户消息。侧栏为共用模拟千条目录，外围 API 模拟，未覆盖完整服务中间件。前测修正脚本 c0 解析和虚拟列表目标排序后重跑。服务日志含前测共 193 次 GET 均 200，正式逐条核对两项非零传输、messages 智能体头、目标末条和绘制顺序。快切为脚本点击 A→B→A，间隔设为 35 ms，仅计最后点击，不保证中途 B 已完成解析。未逐帧检查闪现。
- [x] 首访正文 464，输入 448.5。其余每组 20 次，最近秩 P50/P95/最大，81 条无超时。临时服务已停。联测 HOME 和业务数据隔离，但项目启动的依赖锁默认按系统账户目录定位，可能触碰共享锁文件。后续启动须另设 QWENPAW_DEPENDENCY_STATE_DIR。

| 场景         | 正文              | 输入              |
| ------------ | ----------------- | ----------------- |
| 跨智能体切换 | 159/174.7/199.8   | 126.6/142.6/165.9 |
| 热刷新       | 256/288/292       | 224.6/256.4/267.4 |
| 禁缓存刷新   | 288/304/340       | 261.2/275.6/308.1 |
| 快切返回     | 103.6/158.5/171.1 | 68.6/124.4/135.6  |

## 743. 归属范围评审及默认入口判断

- [x] 对照本地 main 5c3a05453、upstream/main 287dde136。重点检查新增 conversation/transport 的 approval、backgroundTasks 及 routers/console.py 前台停止。审批要求唯一匹配，决定请求携带所有者、根会话和请求 ID。后台取消前重新获取详情并检查调用名和启动时间。前台停止按解析出的聊天限定，跳过无法证明归属的工具。范围内未发现新增阻断缺陷或新增同步文件 IO、平台路径问题。保留 B08 及后台接口缺少聊天 ID 的限制，客户端复查与执行之间的同 ID 替换仍需真实并发验证。
- [x] console 下 vitest run 归属相关 runtime、transport、组件和 ChatNext.test.tsx 共 9 文件 246 通过。pytest -q -p no:cacheprovider tests/unit/app/routers/test_console_chat_stop.py tests/unit/tool_calls/test_coordinator_completion.py 首次依赖锁被沙箱拦截，指定临时锁和工作目录后 43 通过。日志 ts、py2 同 §742。
- [ ] dist/plugins/harness 缺失，未构建。无指定独立实体设备和真实部署。main 差异 595 文件，以上仅为定向评审，未完成全量功能签收。未找到语雀插件或 CLI，未使用真实用户登录会话，尚未归档。
- [x] versionChoice.ts 首访仍为 legacy。§740 两项 1100 ms 注入失败及现场门槛保留，暂不切换。

## 744. 归属竞态与回归计划

- [x] 同 ID 并发对照 12 组，6 组漏停，6 组不同 ID 对照正常。见[归属问题及修复设计](tool-call-ownership.md)。该结果修订 §743 的范围判断。FC17/23 与 B15 新增发布阻断，不能据此认定已误停或真实进程残留。
- [x] 静态核对审批服务的两条创建路径均生成独立 UUID。前端 runtime/approval 覆盖切换中拒绝新决定、卸载后迟到响应，execution 覆盖断开不误发停止和恢复时旧回执。审批与工具执行使用不同身份，不能把工具 ID 重复结论推及审批。真实插件审批、重连仍待现场补验。
- [x] 只在 /tmp/copaw744.72FhlT 运行合成探针。HOME、QWENPAW_DEPENDENCY_STATE_DIR、QWENPAW_WORKING_DIR、QWENPAW_SECRET_DIR 分别指向临时目录及其 locks、work、secret。PYTHONPATH=src .venv/bin/python 分别执行 ownership.py、finish.py。首次试跑的 handler 参数名不匹配，修正临时脚本后重跑。未修改业务代码、构建插件、切换版本、提交或推送。

## 745. 对照 main 与回归

- [x] git merge-base --is-ancestor 分别确认本地 main 5c3a05453、upstream/main 287dde136 均为 HEAD a529c76ff 祖先，未拉取远端。git diff 3585145b0 main 在 console/src/pages/Chat 内仅 4 个文件，涉及旧版草稿变更、消费与跨标签页保护，chatInputDraft.ts 和上游一致，index.tsx 保留回调。C12 排除新版草稿持久化和跨版本传递。
- [x] main 到 upstream/main 同目录 7 个文件，涉及头像、页头、附件预览挂载路径。当前 utils.ts、defaultConfig.ts、ChatHeaderTitle 与上游一致。新版 ConversationWelcome 在 §742 生产包使用 ./qwenpaw.png，默认构建依赖服务端注入 base href。SessionActions 保留上游焦点保护并允许抽屉接管。后端核对上传路径规范化、审批注释及中间件父任务取消，按原始 ID 回查的风险纳入 §744。
- [ ] 仅核对上述增量，非 595 文件逐行审结。dist/plugins/harness 仍缺失，未连接外部插件、用户会话或实体设备。语雀归档仍受 §743 条件限制。

- [x] 后端两批对话相关单测共 1108 通过，5 项 Windows 专属跳过。临时目录 back、more。不是全仓后端套件。命令沿用 §744 隔离变量，另设 PYTHONDONTWRITEBYTECODE=1。

```sh
.venv/bin/python -m pytest -p no:cacheprovider -q tests/unit/app/{approvals,chats,test_approval_scope.py,routers/test_console*.py,routers/test_tool_calls*.py} tests/unit/tool_calls tests/unit/runtime/test_approval*.py
.venv/bin/python -m pytest -p no:cacheprovider -q -rs tests/unit/plugins/test_sdk_{approval_event_bridge,conversations,session_saved,chat_model_override,channel_approvals}.py tests/unit/runtime/test_{runtime_malformed_tool_call,conversation_model_settings,reme_command_approval,builder_helpers}.py tests/unit/agents/{utils/test_tool_call_coerce,tools/test_agent_management}.py tests/unit/services/test_session_thinking.py tests/unit/security/tool_guard/test_approval.py
```

- [x] console 下 npm run test:run -- --maxWorkers=5，780 文件通过，11017 项通过，2 项预期失败，退出码 0，397.69 秒。日志 front 有 jsdom 伪元素未实现及组件异常输出。套件不包含 §744 临时探针，不能抵消 6 组漏停。
- [x] git diff --check main 及 upstream/main 通过。业务修复等待确认，暂不切默认。

## 746. 已确认工具执行实例隔离方案

- [x] 先验证重复 ID、自然完成与停止的失败用例。
- [x] 协调器按实例注册及回收，模型 ID 保持原样，父任务与内部操作限定归属。
- [x] 接口和新版操作绑定已核实的实例，歧义拒绝，验证旧版兼容。
- [x] 回归并更新矩阵和交接，不切换默认、不提交或推送。

- [x] 用户确认 §744 的[实例隔离设计](tool-call-ownership.md)，基于 a529c76ff 的工作树实施。pytest -k concurrent_tool_ownership 修改前 6 失败、6 通过，修改后 12 通过。三种归属组合、同 ID 与不同 ID、并发与先完成两种顺序均覆盖。模型协议调用 ID 保持不变，活动表、完成缓存用独立实例 ID。按聊天或会话停止直接作用于已核实的条目，父任务取消时中间件保留本次执行对象。
- [x] 工具内 TaskStop 和工具斜杠命令限定到当前智能体、运行会话与聊天。不明确的 ID 不执行。完成通知曾只按运行会话分发，hintred 复现另一智能体可取到结果。改用三项归属后，测试确认另一智能体和另一聊天均取不到，目标仅能读取一次。

## 747. API 与新版控制绑定

- [x] 列表按请求提供的智能体与聊天过滤。详情、输出、流、转后台、取消、调整截止时间校验作用域及可选实例 ID。旧版只有唯一匹配时才执行，多候选返回 409，不匹配返回 404。完成记录仅在原有短期缓存内参与冲突判断。新版从列表或详情锁定实例，后续请求携带该实例，不以调用 ID 重选。旧后端未返回实例时仍沿用旧校验，不提供同等保证。
- [x] 先后修正两处测试预期。原延长接口为 202，新增测试初写成 200。旧运行时测试期望裸路径，现改为断言已核实的聊天与实例参数。未改变 HTTP 成功状态。

## 748. 实例隔离回归与回环联测

- [x] 沿用 §744 临时目录和隔离变量。PYTHONPATH=src .venv/bin/python $HOME/joint.py 启动回环随机端口，joint.cjs 在 Node 中转译工作树 backgroundTasks.ts，以 fetch 代替通用请求包装层，连接实际 FastAPI 工具路由及协调器。合成处理器只等待事件。三个任务共用 session=shared 和调用 ID x。one/A、one/B、two/A 分别只见本聊天任务，未指定归属的旧请求 409，取消 one/B 返回 202，后续查询状态依次 running、completed、running，目标输出流已关闭。日志 joint748，临时服务已关闭。未覆盖真实浏览器登录、插件、子进程或生产部署。
- [x] 后端相关回归 finalpy 共 1449 通过，5 个 Windows 专属路径测试在 macOS 跳过。前端列表过滤调整后 target748 单独复跑 4 文件 174 通过。Prettier、ESLint、tsc -p tsconfig.app.json --noEmit、Black py311、Flake8 通过。Git 对照 main、upstream/main 无空白错误。

```sh
.venv/bin/python -m pytest -p no:cacheprovider -q -rs tests/unit/app/{approvals,chats,test_approval_scope.py,routers/test_console*.py,routers/test_tool_calls*.py,mail/test_f1_exploration.py} tests/unit/tool_calls tests/unit/runtime/test_approval*.py tests/unit/plugins/test_sdk_{approval_event_bridge,conversations,session_saved,chat_model_override,channel_approvals}.py tests/unit/runtime/test_{runtime_malformed_tool_call,conversation_model_settings,reme_command_approval,builder_helpers}.py tests/unit/agents/{utils/test_tool_call_coerce,tools/test_agent_management,test_tool_result_pruning_middleware,test_response_completion_integrity}.py tests/unit/services/test_session_thinking.py tests/unit/security/tool_guard/test_approval.py tests/unit/agents/test_{reasoning_fallback_bridge,react_agent_*}.py
```

- [x] 前端全套 npm run test:run -- --maxWorkers=5。front748 启动后改了列表过滤，日志显示旧地址与新断言不符，1 项失败。固定工作树重启 finalfront，780 文件全部通过，11019 项通过、2 项预期失败，退出码 0，386.57 秒。保留 jsdom 未实现导航和预期组件错误日志。未提交、未推送，首访仍为 legacy。

## 749. FC23 子进程与剩余验收计划

基于 dcd96a768，保持 legacy，仅使用临时隔离数据。

- [x] 同 ID 前后台并存、旧请求、取消与重新读取。
- [x] 单独核验结果展示，核对 main 差异、插件、设备和 FC31 条件。
- [x] 同步矩阵与 NEXT，检查两条基线。

HOME=/tmp/copaw749.wSuWTk，QWENPAW_DEPENDENCY_STATE_DIR、QWENPAW_WORKING_DIR、QWENPAW_SECRET_DIR 分别指向其下 deps、work、secrets。临时脚本与日志 probe.py、log、ui 仅本机保留。

- PYTHONPATH=src .venv/bin/python $HOME/probe.py。HTTPX 每次新建 ASGI 客户端，实际 FastAPI 路由与协调器，合成工具各启动一个 Python 子进程等待标准输入。首次未配置硬超时，转后台被拒 409，探针补 default_timeout_secs=120 后重跑通过。one/A、shared、x 唯一时旧请求转后台 202，再启动同 ID 前台，旧取消与输出均 409，两进程存活。指定前台实例取消 202，探针在处理器 finally 中终止并回收该进程（-9）。新请求订阅返回 done，旧输出仍 409。后台收到 ONLY_BG 后正常退出（0），两实例输出分别为 success 与 interrupted，标记只在后台出现。未验证网络断线续传或供应商进程清理。
- console 下 node_modules/.bin/vitest run src/features/conversation/{runtime/backgroundTasks,transport/backgroundTasks,components/ConversationBackgroundTasks}.test.\* 共 3 文件 56 通过。模拟输出展开、断线重连保留焦点、完成筛选、部分失败。main 的 ChatSenderTabsPanel 在 allSettled 后统一提示成功，新版 ConversationBackgroundTasks 保留批量取消与清除已完成入口，区分部分失败和不确定回执。未启用普通队列。
- [ ] 未发现指定的隔离插件部署、实体设备或 FC31 测试地址。仓库检出的插件压缩样本是项目文件测试夹具，PATH 无 adb、idevice_id。未构建插件或访问用户服务。真实插件审批、设备、端到端结果展示、其余 main 对照和真实部署冷暖切换及刷新仍待验。§740 两条注入超时保留，§742 隔离数据不计入部署。

## 750. 用户指定 Chrome 本机实测

- [x] dcd96a768 工作树，运行实例构建提交未核实。localhost:5173，QwenPaw 2.3.2b1 新版，macOS Chrome 1561×1161。当前真实空闲会话，两个历史表格分别 13、6 行，无页面横向溢出。后台任务 0，显示已完成仍为空，清除禁用，已还原筛选并收起。未切换会话或发送消息。
- [x] 两次探索后正常缓存刷新 [20 次](fc31/750-samples.csv)。从发起 reload 到轮询 main 内历史表格出现，中位数 2497、P95 3167、最大 3323 ms。编辑区有高度且非禁用非只读分别 2496.5、3167、3323 ms。记录首次检查和最后一次无表格的返回时刻。包含自动化往返，未输入验证。全部超过 1 秒，需定位。
- [ ] 缺 navigationStart 到正文绘制的性能轨迹、请求瀑布、浏览器版本与冷缓存、切换等分组。不能归因或签收。未操作有新结果的会话、插件或网络。

## 751. BUANty 专用会话刷新与切换

- [x] dcd96a768 工作树，沿用 §750 本机 Chrome，用户授权新建 FC751 和 FC752，不打开其他历史。Vite 开发服务，运行提交未知。FC751 一问一答、一行表格。正常缓存 reload 至 main、用户正文特征、答复表格、编辑元素出现。时间包含浏览器控制往返，Vite connected 为日志时间，编辑元素未试输。[逐次数据](fc31/751-samples.csv) 最后一列为独立采集的切换序列，奇数到 FC751，偶数到 FC752。
- [x] 20 次刷新，main 中位 1278.5 ms，用户正文中位/P95/最大 1942.5/2447/2554 ms，回复表格 2185.5/2767/3047 ms，编辑元素 2144.5/2805/3083 ms。20 次切换至目标用户正文 512/1320/2316 ms，第 13–15 次超时。目标出现时未见另一会话正文。保留 §740 注入失败。
- [ ] 先定位外壳出现前的开销。main.tsx 在挂载前等待 ConsoleApp、主题和国际化，ConsoleApp 同步引入 App、插件宿主和注册表。日志见真实插件注册，不能据此归因。建议隔离开发与构建版本对照，测模块加载、翻译就绪、挂载、resolve、历史请求和绘制，按证据拆分非首屏依赖。未取得真实请求瀑布或精确绘制，冷缓存、跨智能体等仍待验证。

## 752. 真实 shell 转后台与取消

- [x] 专用 FC752 先后执行 sleep 60 与 sleep 90 后输出不同标记。运行中刷新后能展开工具，手动转后台。首项自然完成，显示已完成后可读 FC752_OK。第二项单项取消明确回执已接受，约 10 秒看见已取消和 exit code -1。未用全部取消。回复结束时曾遇面板收起，需复核。未更改网络，刷新恢复不等于断网重连。
- [ ] 两次刷新后显示已完成并主动核对均无记录。第二次从取消点击到复查约 21.6 秒、28.5 秒，未达 60 秒缓存期限。协调器 list_entries 仅列活动项，runtime/backgroundTasks.ts 仅从已跟踪未完成任务补查，刷新后失去候选。建议确认刷新恢复范围，再测试按实例和完整归属恢复短期结果，兼顾清除语义，不放宽旧 ID 歧义保护。未验证插件审批或移动设备。

## 753. FC31 开发服务与生产构建对照

- [x] dcd96a768，仅临时目录复制受跟踪的 console，复用依赖，分别运行 Vite 6.4.1 开发中间件（关闭 HMR）和 vite build + npm run precompress（677 个资源，静态服务协商 Brotli）。未构建插件。HOME=/tmp/fc753.2pZ8gT，依赖、工作、密钥目录分别为其下 deps、work、secret，独立 Vite 缓存和回环随机端口。未访问真实会话。临时服务已停。开发依赖优化提示 diff 未解析，构建有 import.meta 和静动态混合导入警告，两版正文均成功。预跑发现模拟工具列表结构错误，修正为 items 后重测，以下仅用 final.ndjson。
- [x] macOS Chrome 158，2560×1161。两版同一隔离 FastAPI 解析与历史路由，两个智能体各 1000 条聊天元数据，当前智能体下合成一问一答表格或 500 轮纯文本，独立 SQLite，首次请求 limit=5。辅助接口和侧栏列表模拟，无真实插件。336 次解析及历史请求均 200。每组首次打开单列为 0，随后 20 次刷新。正常缓存和资源 no-store 分端口，后者不清除浏览器其他缓存，也不代表完全冷启动。
- [x] [逐次记录](fc31/753-samples.csv) 使用导航时间原点，浏览器动画帧中检查目标正文矩形进入视口，下一帧为绘制近似值，非像素级时间。editor 为编辑元素出现，未试输。接口计时含读取副本和 JSON 解析。[每组最慢刷新瀑布节选](fc31/753-waterfall.csv) 含主入口、接口、解码至少 300000 字节的资源和主线程长任务。完整本机记录在临时目录。下表单位 ms，P95 取第 19 个有序值。

| 版本 | 资源   | 会话 | 首次进入 | 正文 P50 |  P95 | 最大 | 超过 1 秒 | 编辑元素 P50 |
| ---- | ------ | ---- | -------: | -------: | ---: | ---: | --------: | -----------: |
| 开发 | 正常   | 短   |     2222 |    877.5 | 1038 | 1316 |         3 |          800 |
| 开发 | 正常   | 长   |      903 |      899 | 1022 | 1076 |         3 |          866 |
| 开发 | 不复用 | 短   |     1119 |     1163 | 1356 | 1815 |        20 |       1090.5 |
| 开发 | 不复用 | 长   |     1183 |     1146 | 1362 | 1395 |        20 |       1073.5 |
| 生产 | 正常   | 短   |      847 |    301.5 |  358 |  399 |         0 |        264.5 |
| 生产 | 正常   | 长   |      322 |    338.5 |  387 |  392 |         0 |          291 |
| 生产 | 不复用 | 短   |      447 |      514 |  573 |  581 |         0 |        486.5 |
| 生产 | 不复用 | 长   |      666 |    502.5 |  564 |  600 |         0 |          481 |

开发正常缓存短第 1、9、18 次与长第 8、13、14 次超时，不复用两组均超时。短不复用第 12 次最慢，718 ms 见 main，866 ms 历史解析完，1815 ms 正文下一帧。短不复用中位数对照，main 出现前已完成资源开发 405 项、20584 KiB，生产 29 项、1613 KiB；main 600 对 261 ms，历史解析完成到正文下一帧 377.5 对 122.5 ms。生产历史接口中位 24–37 ms。主要差异在启动与响应后的前端工作，未证明单一组件阻塞。不同于 §751 的外部计时，不能直接相减。

- [ ] 建议先用生产资源、相同插件和完整接口在独立环境复测。仅当实测仍慢，再分别验证开发依赖预构建、推迟非首屏控件和插件初始化，保持身份与审批门禁。未做业务变更。§740 两条注入失败、§751 切换慢样本、真实部署冷启动及其他场景仍待验。

## 754. 生产构建、完整后端与真实插件隔离联测

- [x] dcd96a768，使用 §753 生产包副本，在临时 index.html 增加测量脚本。完整 qwenpaw.app.\_app.app 生命周期、原生静态服务与 API，Uvicorn 本机端口。包装层记录采样、设置页面 CSP 和独立 no-store 端口。进程归属日志改用临时目录。HOME=/private/tmp/fc754.rHIPVy，QWENPAW_DEPENDENCY_STATE_DIR、QWENPAW_WORKING_DIR、QWENPAW_SECRET_DIR 分别为其下 deps、work、secret。沙箱限制写入、禁止出站，外部模型发现回退静态信息。未构建插件、未使用真实会话或模型。仅复制现有插件程序，确认 Chrome 注册 agent-kanban 0.1.1、pawgit 0.4.2、qwenpaw-creator 2.0.3、qwenpaw-mcp 1.0.0。没有验证外部服务或审批。
- [x] Chrome 158，2560×1217，macOS。合成 1000 条聊天元数据，TranscriptCatalog 存一问一答表格和 500 轮纯文本。每组 0 为首次进入该组合，1–20 为刷新。正文位于屏内后的下一动画帧近似首次可读。编辑区仅检查元素出现，未试输。界面有英文 Switch to original，初始中文选择器未匹配。缺失的插件列表时间表示采样截止前无该项完成记录。[逐次证据](fc31/754-samples.csv)，单位 ms。

| 资源   | 会话 | 组合首条 | 刷新 P50 | P95 | 最大 | 编辑元素 P50 |
| ------ | ---- | -------: | -------: | --: | ---: | -----------: |
| 正常   | 短   |     1344 |    443.5 | 559 |  571 |        423.5 |
| 正常   | 长   |      704 |    452.5 | 516 |  630 |        432.5 |
| 不复用 | 长   |      885 |    650.5 | 806 |  942 |        641.5 |
| 不复用 | 短   |      584 |      641 | 730 |  758 |        634.5 |

- [x] 80 次刷新无超时。首个请求超时，HTML 约 375 ms，main 751 ms，历史请求 883–1245 ms，正文 1344 ms，编辑区 1432 ms。插件列表 1312–1325 ms，不能据此把早期延迟归因于前端插件。完整后端直出静态资源传输量不同于 §753 的 Brotli 服务，不能将两个实验的差值视为插件耗时。

## 755. 后端重启与会话切换

- [x] 重启独立实例后首次正文 1288 ms，HTML 346 ms，其中 Server-Timing 响应头前 331.57 ms，主区域 664 ms，历史请求 961–1082 ms。再次打开 960 ms。后端保持运行，换独立回环源额外记录 8 次首访，627–999 ms。跨端口浏览器控制中断，未形成完整分组。保留所有样本。两个后端实例均已关闭。
- [x] 切换探针初版未识别 div 的 button 角色，修正后用捕获阶段点击至目标正文下一帧计时。长短交替 20 次，P50 182、P95 342、最大 402 ms。切换时 main 与编辑框可能复用，不表示目标输入已经就绪。CSV 的 switch 和 origin 分别为切换和补充首访，restart 为重启后两次进入。
- [ ] 两次后端进程首次请求均超时。保留 §740、§751、§752 记录，FC31 未签收。未扩展到真实用户部署、跨智能体、运行中与大工具输出场景。

## 756. 首次请求路由开销与最小方案

- [x] [两次超时瀑布](fc31/755-waterfall.csv) 收录导航、接口、大资源和主线程长任务。独立进程 cProfile 分析首个 GET /chat/c2，FastAPI effective_candidates 构造 862 个 from_api_route 上下文与 1792 次 create_model_field，占该次采样主要时间。分析器自身有开销，不将该时长用于验收。
- [x] 相同隔离环境，完整 lifespan，核心就绪后等 5 秒。另起 6 个进程用 HTTPX ASGITransport 读同一 HTML，交替对照。无分析器时普通首次 322.3、312.7、286.5 ms。仅在临时探针中用 GET 作用域遍历 route.matches 至 FULL，不派发业务请求，耗时 511.5、620.6、492.7 ms，随后首次 HTML 为 49.4、14.0、15.3 ms。全部 200。首次脚本检查了过时的采样标签导致断言失败，修正后六组重跑。试验只证明成本可前移，未证明总启动更快或首屏达标。
- [ ] 待确认后先在隔离实例验证路由注册稳定后一次性预热，避开事件循环同步阻塞，不改变路由顺序、鉴权、就绪门禁或插件生命周期。记录启动至可用、首请求与抢先到达的请求。若端到端仍超时，继续拆分会话列表与历史请求竞争。按设计需逐次达标后再推进其他 FC。未修改业务代码。

## 757. 已确认路由预热方案

- [x] 测试匹配边界、事件循环、异常与请求语义。
- [x] 仅在后台启动完成后预热一次，不增加服务就绪等待。
- [x] 对比启动、抢先请求和完整插件浏览器首访，核对 FC31 门槛。

基于 dcd96a768，沿用 §754 四目录隔离、生产包和插件。启动任务完成就绪报告与延后加载后，在工作线程按顺序匹配 GET /chat，遇完整匹配即止，不派发请求，不读取会话。失败记警告，取消时等待工作线程退出。预热仍有 CPU 开销，就绪后立即打开可能早于预热。

最初三项测试在缺少函数时失败，补实现后 102 通过。增加关停测试及扩展路由、生命周期回归，189 通过。Black py311 行宽 79 通过，Flake8 仅原有两处 E501（原 296、681 行）。未调整无关行。

同一临时环境，§756 三个普通进程的服务、核心智能体、后台启动完成中位数分别 370、2703、5006 ms，修改后三个分别 296、2439、4853 ms。报告时点未等待预热，样本少不推断启动提速。ASGI 首次 HTML 从 322、313、287 ms 降至 22、17、22 ms。另测提前访问 256 ms 返回 200。修改前额外对照 386 ms。

## 758. 路由预热后 Chrome 实测

- [x] [逐次记录](fc31/758-samples.csv) 与 [首访瀑布](fc31/758-waterfall.csv)。沿用 §754 指标。首次进程浏览器连接中断前已保存一条，另起隔离进程完整复跑。每组 0 为进入，刷新 1–20。切换为点击捕获到目标正文进入视口的下一帧，编辑元素可能复用。实际插件均注册。单位 ms。

| 场景     | 样本 |   P50 | P95 | 最大 |
| -------- | ---: | ----: | --: | ---: |
| 正常短   |   20 | 329.5 | 461 |  524 |
| 正常长   |   20 |   320 | 474 |  537 |
| 不复用短 |   20 |   536 | 632 |  635 |
| 不复用长 |   20 |   538 | 668 |  680 |
| 长短切换 |   20 |   177 | 333 |  433 |

- [ ] 两次后端首次访问均超时，正文 1953、1303 ms，HTML 服务端响应头前仅 37、17 ms。resolve 服务端 493、353 ms，历史响应到正文 287、277 ms。首条记录与回归测试在相近时间运行，未剔除。

## 759. 首访延迟分段复核

- [x] 四次独立 ASGI 进程重放首屏并发请求。普通两组在定位期间全代 GC 166、177 ms，resolve 196、205 ms。仅在探针中先执行一次回收耗时 182、210 ms，resolve 19、20 ms。未修改应用回收策略。
- [ ] 第三个完整进程浏览器实测首访正文 1158 ms，刷新 419 ms。首访 HTML 服务端 16 ms，主区域 438 ms，resolve 435–472 ms，历史 678–732 ms，正文可见 1149 ms，编辑元素 1148 ms。此期间没有全代回收。临时原始记录 check759.ndjson、run759.log。GC 不能解释全部超时，不能据此全局强制回收。
- [ ] FC31 未通过。建议在隔离前端拆分 resolve 完成到历史发起、历史响应到正文首次提交与绘制的时序。先做对照再决定是否提早加载历史和延后非首屏控件，保留身份、审批及发送门禁。§740 注入、§751 切换和 §752 后台问题保留。未转入其他 FC，未提交或推送。

## 760. 已确认首屏优化计划

- [x] 隔离生产包分段记录解析、历史读取、首次提交及正文可见。
- [x] 针对实测等待改动新版启动路径，在隔离副本验证身份、重试、切换和旧版边界。
- [ ] 基于完整后端、插件与合成历史复测，FC31 达标后再推进其余 FC。

## 761. 复用已预载的新版页面

- [x] 仅临时诊断包加 performance.mark。短会话首访，基线身份确认 667、页面 780、历史解析 836、首次提交 1072、正文下一帧 1113 ms。试验组分别 650、685、819、836、845 ms。历史请求由 783 提前至 690 ms。试验组表格出现 955，全部检测项下一帧 1057 ms。单组对照仅用于定位，保留基线超时。
- [x] 仅新版两层页面复用已完成的模块加载，按挂载固定组件，未就绪或插件覆盖仍走 lazyWithRetry。未提前读取未确认身份的历史，保留 legacy 默认、审批、发送门禁和原有预载时点。dcd96a768 加本地路由预热、[前端预载逻辑](../../src/features/conversation-host/chatNextModules.ts)。隔离副本首次类型检查缺少仓库外层 SDK 路径，补齐只读源码引用后 tsconfig.app 类型检查通过。Vite 生产构建、首包预算、Monaco CSS、四文件 Prettier 通过。ChatNext、conversation-host 和 lazyWithRetry 共 10 文件 259 项通过，含预载同步渲染和插件接管。
- [x] 正式包移除源代码计时点，临时 HTML 保留测量脚本，沿用 §754 环境、Chrome 158、2560×1217、回环、四个已有插件包、完整后端与四目录隔离。每组 20 次，单位 ms，P95 用最近秩。正文屏内后下一帧近似绘制，编辑元素仅检测出现。进程首访依次短 769、长 617、短 733、大代码 749、短 835。独立端口首次进入与重复刷新分列。[逐条数据](fc31/761-samples.csv) 中 baseline/trial 为临时诊断包，final1–4 为正式包，另见 §763。

| 场景               | 正文 P50 | P95 | 最大 | 编辑元素最大 |
| ------------------ | -------: | --: | ---: | -----------: |
| 短刷新             |    321.5 | 452 |  454 |          466 |
| 长刷新             |      329 | 477 |  487 |          430 |
| 短 no-store        |      441 | 470 |  572 |          600 |
| 长 no-store        |      448 | 513 |  555 |          681 |
| 短长切换           |      175 | 303 |  320 |           83 |
| 大代码刷新         |      274 | 383 |  391 |          489 |
| 运行中刷新         |    230.5 | 284 |  314 |          351 |
| 大代码 no-store    |      384 | 478 |  523 |          538 |
| 运行中 no-store    |      378 | 400 |  413 |          442 |
| 大代码与运行中切换 |      212 | 284 |  285 |           72 |

## 762. 第二个隔离智能体

- [x] 首轮 c3 与默认目录同名，出现多会话匹配提示，未发历史请求。保留 conflict 行，15009 是探针截止时间，未把它计作成功样本。改用唯一 ID 后检查每次目标正文。
- [x] 400 行 Python 代码和合成工具输出，历史响应解码 565222 字节，测代码后正文，未要求语法高亮完成。界面显示 Result unconfirmed，不能据此签收工具结果。运行中使用真实 TaskTracker 挂接等待事件，确认 Stop 可见，无实际模型流。两组刷新各 40 次、交替切换 20 次，见 §761。已释放等待任务和独立进程。

## 763. 跨智能体直达及同步条件

- [x] [跨智能体记录](fc31/763-cross.csv)。两个独立源各交替直达 20 次，正反各 10 次，校验前后 agent 与目标正文。普通缓存 P50/P95/最大 297/547/653，no-store 406/579/585 ms。按整页导航计时，未替代页内跨智能体点击。两次试输均未发送，重开后输入框为空，未逐次测可操作时间。
- [ ] FC31 隔离正文 160 次刷新、40 次页内切换、40 次跨智能体直达和 5 次独立进程首访均在 1 秒内。保留 §740 两条注入失败、§751 的慢样本和 §752 问题。真实部署及可操作时间未签收，尚未转入其他 FC。未改用户会话、服务、网络、默认版本，未提交推送。
- [ ] 用户选择保存并关闭 5173 标签后再同步。原 Chrome 连接仍在，仅交付已通过 git apply --check 的补丁，断开后同步四文件并核对。隔离服务与测试标签已关闭。

## 764. 同步与验收清单

- [x] 5173 仅剩 FC752 专用测试标签，关闭并确认断开后同步，四个源文件与隔离版逐字节一致。
- [x] 工作区回归 10 文件 259 项通过。四文件反向补丁校验通过，已移除临时补丁。
- [x] 复核 FC31 隔离性能，继续 FC23 的独立验证。未将隔离数据算入真实部署。

## 765. 页内切换与输入验证

- [x] 沿用 §754 完整后端、插件与隔离配置。计时从点击下拉选项或 navigationStart 开始，核验 agent、URL、屏内目标正文和富文本试输 fg764 的首次回显。正式采样逐次用 Chrome 快捷键清空并确认，未发送。[逐条毫秒记录](fc31/765-input.csv)。
- [x] 保留诊断 0–3 行，探针同步读取或脚本清空失败，5 秒截止不能用于判断输入就绪。4–45 行全选后插入有重试，第 4 行正文 747、编辑器出现 885、第二次插入 1044、回显 1055，超过 1 秒，首次可输入时间不确定。未修改业务代码。改为聚焦后保留原生光标，下一帧尝试输入并记录 input 事件与 DOM 回显。46–108 行 63 次正文和回显均在 1 秒内，其中 4 次重试。三个进入样本正文 742、789、380，回显 851、894、339。页内切换两个方向各 10 次，均恢复正确目标。

| 原生光标组，各 20 次 | 正文 P50 / P95 / 最大 | 回显 P50 / P95 / 最大 |
| -------------------- | --------------------- | --------------------- |
| 短历史 no-store 刷新 | 450.5 / 523 / 618     | 510 / 563 / 629       |
| 普通缓存大代码刷新   | 248 / 283 / 291       | 319.5 / 474 / 488     |
| 页内跨智能体         | 304 / 399 / 399       | 171.5 / 313 / 325     |

- [ ] 隔离生产包性能复测达标。§740 两条 1100 ms 故障注入、§751 开发环境慢样本和 §765 诊断慢样本保留。未向用户环境部署，真实部署仍未签收。临时标签和后端均关闭。

## 766. FC23 取消后的查询范围

- [x] 隔离 ASGI 实际工具路由、ToolCoordinator 和两个可控 Python 子进程。首次探针参数名有误，修正后转后台与取消均 202，两子进程回收。活动列表归零，原实例详情立即与 22 秒后均 200 interrupted，62 秒后 404。错误 chat 或 agent 为 404，同 ID 重用时旧客户端与失效实例取消均 409，新任务仍运行，精确取消成功。前端传输、运行时、面板 56 项通过。
- [ ] §752 刷新后丢失候选。建议仅为同标签页短期保留已确认的 agent、会话、运行会话、工具名与实例标识，恢复时核对历史归属和实例详情，拒绝歧义、过期和跨归属项。清除同步移除候选，不存输出，不扩大后端列表范围。待确认后再修改业务代码。

## 767. 已确认 FC23 恢复方案

- [x] 新增回归初次 11 项失败，修复并补测后五文件 106 项通过。工作区 14 文件 356 项通过，含前述用例，类型检查、生产构建通过。确认 5173 断开后同步四文件并比对一致。
- [x] sessionStorage 按 agent、chat、运行会话、用户与频道隔离，只存工具 ID、名称、实例 ID 和过期时间。每作用域最多 16 条，最近确认后 60 秒内有效，读取时清理。刷新后要求当前历史有归属证据，服务端原实例详情为已完成后台任务。冲突、过期、已清除和无实例旧记录不恢复，不缓存命令、输出或权限。
- [x] 同步后验收及后续项如下。

## 768. FC23 取消后刷新

- [x] 完整隔离后端、Chrome、生产包与已有插件，新增合成历史和可控 Python 等待子进程。首次探针未设终止期限，转后台被拒绝。补设后，因历史缺少 data 包装，界面拒绝控制未确认归属的任务。按实例终止并重新生成符合消息契约的样本。
- [x] 正常样本显示单个后台任务。单项取消 202，子进程回收。勾选显示已完成后刷新并核对，仍可见 Cancelled，展开原实例输出 200 且内容为用户取消。清除后再刷新并核对，已完成列表保持为空。未更改用户会话或运行配置。§752 的同标签刷新问题通过。缓存过期、跨设备恢复不在此次修复范围。插件审批及实体设备仍待验证。

## 769. FC03 实际技能接口与 FC02、05、07 键盘补验

- [x] 仅在隔离目录配置技能样本。正式 /api/skills 返回默认智能体七项，QA 三项。Chrome 中默认仅展示 fc769-a、fc769-z、pawgit-tool 三个技能，console 与 all 可用，禁用和 telegram 不出现，clear、goal 保留宿主和模式定义。切换 QA 出现 guidance、pawgit-tool、QA_source_index，返回默认恢复原目录。正式频道变更接口把 fc769-other 切至 console 后按 a、other、z 排列，切回 telegram 再刷新即消失。结合 §630–631，FC03 通过。
- [x] Chrome 下方向键选 /mission，Tab 补全和参数输入不提交，/pawgit-tool 补全，Escape 保留 /go，↑ 召回 FC753Question，↓ 恢复 d 草稿或空输入。四文件 163 项通过。未发消息。动态插件模式提交、原生 IME 与 Safari 待验。

## 770. 独立回归

- [x] 重新隔离 HOME、QWENPAW_DEPENDENCY_STATE_DIR、QWENPAW_WORKING_DIR、QWENPAW_SECRET_DIR。工作区 conversation、conversation-host、ChatNext、pluginSubmission、MediaDownload、hostSdk 共 66 文件 1434 项通过。未修改业务配置或已有会话。

## 771. 插件组合与媒体

- [x] FC22、FC23、FC14 隔离副本加载 Chrome 0.1.2 和 Computer Use 1.0.2 的现有 dist/index.js。两条插件路由注册和一个审批渲染器注册成功，复用 ConversationApprovals 测试覆盖失败、状态核对和会话决策，22 项通过。审批网络为模拟，无真实授权。OpenUI 0.1.0 声明的 dist/index.js 仍缺失，未构建插件。真实插件端到端审批保留待验。
- [x] FC19、FC24 用隔离 Chrome 挂载 MessageContent，合成长中文文件名、内联 WAV 和普通文档。首次临时 Vite 缺少路径映射且 React 加载重复，修正临时环境后，280、358、720 px 三档内容宽度的六个 figure 均无水平溢出，下载按钮宽 44 px，与文件名无重叠。三个音频按钮各点一次，分别触发一次带完整文件名的下载链接。已在浏览器保存前拦截，未写入用户下载目录。未验证系统保存和实体触屏，未改媒体业务代码。测试页及临时 Vite 均已关闭。

## 772. FC23 迟到详情

- [x] 新增过期、离开页面、归属撤销后详情迟到，以及 503 后重试仍保留活动列表四项回归。恢复测试文件共 21 项通过，和 §770 计数部分重合。未新增后端接口或扩大权限范围。
- [x] tsconfig.app 类型检查、改动前端文件 ESLint、恢复测试 Prettier 通过。

## 773. FC02 实际插件目录与命令执行

- [x] 在临时 HOME、工作、密钥及依赖目录运行完整 ASGI 与独立 Vite，后端沙箱禁止对外连接。仅在隔离工作目录加载现有 OMP Workflows 0.1.1，未构建插件。真实 /api/loops 返回 default、mission、goal 和 ultraqa、ralph、ultrawork、autopilot、team 五项插件模式。Chrome 英文输入 / 显示两个内置模式命令、五个带说明插件命令及 omp-roles 技能，未为 default 生成空命令。
- [x] /ral 经 Tab 补全后输入 help，发送 /ralph help，收到插件的 Ralph 用法，刷新仍可见。再通过选择器选择 Ralph，仅输入 help，第二次同样得到 /ralph help 与用法。两次 /api/console/chat 均 200。没有运行工作流或调用外部模型。
- [x] 390×844 同源内嵌页面下显示五个中文插件说明，/ra 以子串匹配三项，默认选 UltraQA，/ral 唯一命中 Ralph。Tab 补全带尾空格，焦点留在编辑器。页面 scrollWidth 和 clientWidth 都为 390，聊天工具内可见模式选择器。OMP 国际化单测 7 项通过。结合 §381、424 的冲突和参数回归，FC02 通过。FC05、FC24 尚需原生输入法、设备等现场验证。已关闭测试页与两个临时服务。

## 774. 剩余十二项复核计划

- [x] 核对 dcd96a768 工作区与 §749–773，保留未提交成果及 legacy 默认。
- [x] 先查 FC22 产物、FC14/23 审批与设备边界，不构建插件或操作实际授权。
- [x] 隔离复核 FC06/10/12/15/19 的命令、文件、模型与终端，区分真实子进程和模拟依赖。
- [x] 复跑 FC05/07/11/24 及关联组件，逐项登记现场缺口并核对两个 main 基线。

## 775. 隔离验证与现场边界

- [x] 单独设置 HOME、依赖状态、工作、密钥目录。后端单测禁止对外连接，集成仅放行本机回环。未开用户浏览器或使用 5173。仓库 plugins/bundle/qwenpaw-openui 和 dist/local-macos-0e7a2ec57/source 对应副本均无声明的 dist/index.js。未构建。没有可用于本轮的真实插件授权、原生输入或设备操作条件。
- [x] Vitest 30 文件 772 项通过，含 ChatNext、Composer、输入召回、附件、语音、设置、审批、后台任务、工作区、媒体和插件。jsdom 有伪元素样式等告警，不据此判断原生布局。后端单测 438 项通过，含命令、Advisor、审批服务与 SDK 事件桥、OpenUI、工作区和终端。真实 PTY 覆盖工作目录、Unicode、缩放、中断和清理。与历史回归有重合。
- [x] tests/integration 下 test_conversation_commands、test_workspace_files 共 21 项通过。真实服务与本地模拟模型下，非空对话 /compact、/new 完成，另一个对话连续压缩两次再 /clear，历史消息和 ID 前缀保留。工作区文件写入读回通过。test_console、test_console_header、test_messages_files、test_active_model_scopes 按 upload or files_preview or active_model_scopes 筛选，14 通过、9 未选，包括上传上限与超限、预览 GET/HEAD、模型作用域。
- [x] FastAPI TestClient 仅替换智能体解析，对 fc12a、fc12b 分别 POST /api/advisor-mode，两个槽位各用对应智能体 ID 作 provider_id，模型名分别为 advisor、worker。立即 GET 和重启 Python 进程后 GET 均逐字段匹配。使用真实 agent.json，未启用模式或调用供应商。
- [ ] 现场条件逐项见功能矩阵 §775。FC01–30 维持 18 项通过，12 项待验。FC31 单列。

## 776. 隔离页面验收计划

- [x] FC15 在临时认证后端和独立 Chrome 核对目录选择、文件预览、终端 cwd、写入回读和切换隔离。
- [x] 逐项检查其余 11 项的可测部分，保留原生环境和供应商限制。
- [x] 清理临时进程，核对两个 main 基线，更新矩阵与 NEXT。

## 777. FC15 页面联动通过

- [x] 当前工作树 Vite 生产版输出到临时目录，独立 HOME、工作、密钥、备份、依赖锁目录。完整后端只放行回环，127.0.0.1:49376，临时账号启用认证，仅专用无头 Chrome 的本地存储选择 next。未用已有会话。
- [x] 两个新任务分别指定 FC776-A/B 主目录。A 抽屉预览 alpha.txt，终端 pwd 与主目录一致，cat 读到 alpha776。终端写 proof.txt，重开抽屉预览 fromPTY776。B 列表只有 beta.txt，终端读出 beta776。各用 /history 创建聊天，直达重载后两者分别恢复对应目录、终端输出。切换内置 QA 智能体时列表回到其工作区、无打开文件，pwd 指向 QA 工作区。
- [x] B 从抽屉引用 beta.txt 到输入区。Monaco 保存“页面保存776”，磁盘和原终端 cat 同步。切换智能体返回后重开仍一致。再次编辑为 local776，外部写 external776，保存返回 409，磁盘保留外部值，编辑器保留本地值。消息附件点击 beta.txt 打开上传时的 beta776 快照，未被后续同名文件改写。结合 §423、429–430、552–553 和 §775，FC15 通过。

## 778. 其余十一项

- [x] FC10/19 两个文本附件同时上传、长中文 WAV 单独上传、合成 paste/drop 各一份，五次 console/upload 均 200。模型明确提示不支持音频。前三份随 /history 发送，刷新后音频时长 0.1 秒，readyState 4。初次自动点击有超时，滚至可视区并先悬停音频后，三个消息下载按钮均在 Chrome 临时下载区保存原名文件，逐字节相同。未操作系统文件选择器或用户下载目录。
- [x] FC19 仅在第二个测试页替换历史响应正文，120 组表格和 Python 代码块及末尾标记齐全，1280/390 px 页面无横向溢出。390 px 每帧定位每隔四个代码块的目标，30 次最大间隔 17.9 ms。合成样本不代表真实并行失败与运行中恢复，后者仍待验。
- [x] FC05/07 输入 /go 后 Tab 补全 /goal 和尾空格，Chrome 合成输入提交中文，Shift+Enter 输入第二行后上键保留两行。FC24 模拟触摸 390×844，点击工具菜单显示模式、模型、目录和审批，三附件宽度 144、149、260 px，均未溢出，下载按钮宽 44 px。原生 IME、Safari、触屏、200% 缩放及辅助技术仍缺。
- [x] FC06 在 B 的同一 URL 发送 /compact、/clear、/new，分别返回无可压缩消息、上下文重置、无自动记忆消息，重载仍能查看记录。非空真实模型副作用待验。FC12 仅在临时后端配置两个合成槽位，切换 Advisor 显示 fc776-advisor → fc776-worker，切回默认恢复 Kilo Auto。未调用供应商。
- [x] FC11 临时页模拟拒绝采集和浏览器识别，显示 Could not access microphone。FC14 展开审批菜单未决策，FC23 后台接口 200，面板零项且显示空状态。真实麦克风、审批、设备仍缺。FC22 沿用 §775 缺产物结论，不构建插件。
- [x] Chrome 和后端退出，49376 不再监听。未改业务代码，未提交推送。

## 779. 隔离执行计划

- [x] FC19 核对并发时间窗、失败结果归属、运行中刷新与完成后历史。
- [x] FC06 用非空输入分别核对压缩、摘要读回、自动记忆任务和上下文变化。
- [x] 复核其他现场条件，记录证据边界，清理本轮资源并检查两个 main 基线。

## 780. FC19 并行调用和刷新对照

- [x] dcd96a768 工作树临时生产构建，独立 HOME、工作、密钥、备份、依赖目录。认证后端 127.0.0.1:49379 只放行回环，临时 Chrome 独立选择 next。52682 本地 OpenAI 兼容模拟模型提供 SSE，未模拟后端、历史、工具执行或页面。
- [x] 同一 delta 发两个 execute_shell_command 头，index 0/1、不同 ID、初始 arguments 为空，后续按索引各发完整 JSON。两个真实进程均在 1797904985 开始，A 在 1797904997 完成，B 在 1797904991 以 7 退出。运行中重载能恢复 Stop 和运行状态。后续模型请求为两次调用、两个结果，但历史为三条 plugin_call 和两个输出，call7791 先多出空参数输入再出现完整输入。页面显示四项和 Result unconfirmed，刷新后仍在。另一个新聊天不刷新也复现，两个样本均出现。
- [x] 对照组按 index 顺序分别发送头和参数。两进程均在 1797905122 开始，分别在 1797905131、1797905127结束。运行中刷新和完成后重载均为两项。两种分片下 exit 7 的正文包含错误及 stderr，但 state=success，页面显示 Completed。shell.py 的非零退出分支写入错误文本后与正常分支共用 ToolResultState.SUCCESS。此处需区分工具执行完成与命令失败，不应从文本猜状态。
- [x] 明确错误对照：一项运行 10 秒，另一项缺少必填 command。刷新看到 Running 和 Failed，结束及再次重载为 Completed 和 Failed，历史为 success/error，归属正确。
- [ ] FC19 不通过。建议先在流事件到历史转换处定位空输入产生点，按同一执行实例聚合，保留重复 ID 保护。另评估结构化命令退出码和展示契约。尚未改业务代码。

## 781. FC06 非空压缩、刷新与记忆写入

- [x] 四轮长文本约占 32%，首次 /compact 归档 6 条降至 8%。模拟模型未按标题返回，页面明确摘要不可用。自动记忆状态 completed，但日志 done without note，无日记产生。
- [x] 再输入两轮至 24%，模拟模型按五个标题返回摘要，归档 4 条降至 8%，/compact_str 读回 CONTINUATION779。真实 daily_write 写入 FC779note16.md。接着 /new 触发 new 队列并完成，/history 活动消息、估算和摘要均为 0。按 limit=100 回查最初 8 个消息 ID 及前缀顺序保留。独立非空聊天执行 /new，实际新建 FC779note21.md。
- [x] 另一聊天三轮输入，延迟摘要响应 5 秒。执行 /compact 后刷新，恢复运行并完成，只持久化一条命令和一条结果。归档 4 条，24% 降至 8%，再次重载 /compact_str 可读，/clear 后 /history 消息、估算及摘要均为 0。第三份日记 FC779note34.md 与前两份各 296 字节，均读回 MEMORY779。
- [ ] 隔离功能链路通过。摘要和 daily_write 指令由本地模型桩生成，未验证供应商自主摘要和记忆决策，保留现场缺口。

## 782. FC23 与 FC24 鼠标操作

- [x] Chrome 1280×720，启动 48 秒 shell，展开工具管理。按钮位于 y≈555 时，指针按下命中 Move to background 的 span，松开后 click 命中参数区 div，未发 offload。首次样本前台自然完成。另一次连续两次点击未发请求，将按钮滚至 y≈470 后点击正确命中并返回 202，取消返回 202。
- [x] 独立聊天用 Enter 转后台返回 202，刷新后恢复一条 Running。单项取消返回 202，刷新后用空格勾选 Show completed，看到 Cancelled。直接点复选框也可用。点击标签文字则在 mousedown 后焦点转到 MAIN，面板卸载，未触发 change。
- [ ] 建议检查工具面板按下到松开之间的滚动定位，以及 ConversationBackgroundTasks 的 focusin 外部关闭逻辑。保留键盘可用性和真实外部点击关闭行为。未实施修改。真实插件、设备和权限仍待验。

## 783. 其他可验项和清理

- [x] FC10 仅中断第一份上传，A 失败、B 成功，发送禁用。重试 A 后两份通过 /history 提交，各显示一次，大小 8 和 7 字节。FC11 模拟浏览器识别回填中文，切换新任务后迟到的最终结果未写入。未调用麦克风。
- [x] FC05/07/24 在 390×844 下 /go 经 Tab 补全，Chrome 合成候选取消后保留 /goal 和尾空格，无提交。无障碍树含编辑器、附件、语音和发送名称。键盘打开工具菜单并 Esc 返回触发按钮，页面宽 390。未替代原生 IME、Safari、触屏、缩放和辅助技术。
- [x] FC12、14、22 仍无实际双模型、插件审批条件，仓库 OpenUI dist/index.js 缺失，未构建。前端 16 文件 573 项通过，覆盖输入、语音、附件、Advisor、审批、插件扩展、工具卡、后台恢复及时间线。后端命令、压缩、记忆载荷和工具路由 90 项通过。单测未覆盖上述全部现场复现。
- [x] 临时 Chrome、模拟模型与后端已退出，两端口无监听。仅更新交接文档，未提交推送。

## 784. 四项修复计划

- [x] 先复现并行分片、非零退出、转后台指针错位、已完成标签失焦。
- [x] 在单轮模型事件、shell 结果和对应两个控件内修复，保留执行实例保护。
- [x] 隔离生产页面逐项复验、关联回归、剩余条件复核及清理。

## 785. FC19 并行历史

- [x] 本地 SSE 同一分片两个工具头，后续独立参数。单轮内保留交错调用，结束统一关闭。真实 shell 分别退出 0 和 7。运行中重载显示两项及部分失败，结束再重载显示 Completed、Failed。无刷新对照也通过。

## 786. FC23 首次点击

- [x] 首版只同步滚动仍失败。1280×720 下按钮初始 y=554.73，浏览器滚入可见区后按下 y=451.73，最新消息行消失令视口从 459 增至 495，scrollTop 从 121 降至 85，松开落在 div。新增布局断言先失败，按住期间保留该行后通过。

## 787. FC24 已完成标签

- [x] 阻止标签文字按下时焦点移出面板。点击文字显示和隐藏已完成项，面板持续可见，保留复选框原生操作。

## 788. FC23 主动取消回归

- [x] 首版将用户取消也标为 Failed。宿主与沙箱新增用例先失败，依据工具上下文区分用户中断与非零退出后通过。

## 789. 最终复验与剩余条件

- [x] 隔离 HOME、工作区、认证目录和 Chrome，生产构建，后端仅允许回环。首次按下、120 ms 后松开和 click 同命中转后台文字，POST 202。刷新恢复一条运行任务，取消 202，再刷新点击标签显示 Cancelled，再点隐藏。并行历史两条 plugin_call 和两条输出，call7840 对应 success，call7841 对应 error。结合 §778 签收 FC19。
- [x] 前端 588 通过，类型、定点 lint、构建通过。后端并发构建期间 memory-True 资源守卫一次未触发，独立复跑通过，最终扩大回归 531 通过，1 项 Windows 专用跳过。临时浏览器、模型和后端关闭，49384、56758 无监听。
- [ ] FC05/07/24 原生输入、Safari、触屏、缩放与辅助技术，FC10/11 系统附件及麦克风，FC06/12 真实模型，FC14/23 实际审批和设备，FC22 OpenUI 声明入口 dist/index.js 仍缺。FC31 部署待验，保留慢样本。未构建插件，未提交推送。
