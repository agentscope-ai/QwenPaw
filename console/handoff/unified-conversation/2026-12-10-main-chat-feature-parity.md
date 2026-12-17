# main 对话页面功能保留与新版验收清单

日期：2026-12-10。基线：main / 3585145b0d047d50e2d23c985c94d006fc5ae86f。
性质：main 源码基线与持续验收清单。下方运行证据记录已执行的测试及浏览器验收；“存在测试”不等于通过，部分能力通过不等于整项通过。已列项目不可在实现中默默删减。
范围：保留当前启用能力和现有条件开关；已明确排除的新版草稿持久化、跨版本交接除外。布局和实现可变，用户行为、后端语义与插件公开契约不得无说明退化。

## 1. 功能覆盖矩阵

下表路径均相对 console/src。状态“待验证”表示整项证据尚未闭合，不代表其中所有子能力未实现；已完成的子项以文末运行证据为准。

| ID | 当前能力与源码证据 | 新版归属 | 必须验证的保留行为 | 状态 |
| --- | --- | --- | --- | --- |
| FC01 | pages/Chat/index.tsx:4963 指令建议构建 | Composer 指令提供器 | /new、/clear；QwenPaw 下 /compact、/skills；其他后端声明 commands；不硬编码成唯一命令列表 | 已通过（§197） |
| FC02 | loopSlashSuggestions.ts、stores/loopStore、LoopModeSelector | 指令提供器与模式控制 | 动态 loop/plugin 模式、描述和语言、空 slash_command 跳过、保留字冲突过滤、模式参数随请求生效 | 待验证 |
| FC03 | index.tsx:907、技能加载及 skillSuggestions | 技能建议提供器 | enabled 与 console/all channel 筛选、agent 切换刷新、名称排序、与宿主/loop 命令冲突过滤 | 待验证 |
| FC04 | sender.suggestions、plugins/registry | 插件建议 | 按现有顺序和注册生命周期加入建议，卸载生效；与内置冲突的实际语义先核对再迁移 | 已通过（§196） |
| FC05 | slashKeyboardUtils.ts、useMessageHistoryNavigation.ts、SDK sender | Composer 键盘策略 | / 菜单触发、方向键、Tab 补全、空格后的参数输入、选中与提交的区别；不被输入历史抢键 | 待验证 |
| FC06 | index.tsx:3305、handleBeforeSubmit/customFetch | 指令分派与提交 | /compact 按当前真实身份执行；/new 不等同无条件前端导航；/clear 不猜测为仅清空界面；副作用沿用真实处理链路 | 待验证 |
| FC07 | useIMEComposition、inputMessageRecall/inputMessageHistory | Editor | 中文 IME/Safari 事件顺序、换行、多行边界、历史上下翻查、回来后的当前输入、迟到查询不覆盖新编辑 | 待验证 |
| FC08 | LongTextPaste.tsx、RichFileReferenceInput.tsx、fileReferenceFormatting.ts | Editor 内容扩展 | 长文本粘贴表示与实际提交一致；富文件引用展示、序列化、删除、光标行为；不能退化为只支持纯文本 | 已通过（§184、§206、§212、§233；§238 复核） |
| FC09 | QuoteSelection.tsx、plugins/hostSdk/composer | Editor 公开操作 | 选择引用、填充/追加输入、聚焦及作用域；沿用公开接口，避免新旧页面重复绑定 | 已通过（§204） |
| FC10 | handleFileUpload、useMultimodalCapabilities、uploadLimitStore | AttachmentTray | 多附件、类型/大小限制、粘贴拖拽、进度失败、模型多模态提示；不支持后端正确禁用，不静默丢附件 | 待验证 |
| FC11 | components/WhisperSpeechButton、sender.allowSpeech | 语音输入 | Whisper 可用性与回填、错误取消、原有浏览器语音回退条件；只迁移当前支持行为 | 待验证 |
| FC12 | SessionThinking、BackendModelSelector、AdvisorModelsPill | ComposerToolbar | QwenPaw 与其他后端模型配置分支、思考配置、advisor 特殊展示、pending 设置在创建会话后正确绑定 | 待验证 |
| FC13 | LoopModeSelector、submissionBizParams、prepareLoopModeMessage | 模式与请求准备 | 模式选择、参数和请求 context、提交与运行状态对应；不能只保留按钮 | 已通过（§239） |
| FC14 | ApprovalLevelToggle、BackendApprovalToggle、ApprovalCard、ApprovalQueueOverlay | 审批与控制 | 后端能力差异、级别选择、待审批队列、允许/拒绝、作用域及插件 renderer；只读 viewer 无审批动作 | 待验证 |
| FC15 | SessionProjectDirectory、pendingProjectDirectory、FilesDrawer、TerminalDock | 页级配套面板 | 工作目录、创建前配置迁移、文件/终端开关、内部链接与产物定位、agent/chat 隔离；保持已有能力限制 | 待验证 |
| FC16 | ChatRouteGate、useChatRouteResolution、sessionSwitchStore、ChatSessionActivation | 路由与版本宿主 | 新建、已归档/跨 agent 会话解析、404/错误、预取、切换中发送互斥；新版不能绕过归属解析 | 通过（§208–216） |
| FC17 | useSteerSender、chatRunLifecycle、sdkRequestSnapshot | 新版执行核心 | 普通发送、忙碌 steer、回执、停止、断线/回放恢复、身份冻结、unknown 反馈；不扩大后端保证 | 通过（§209、218–219） |
| FC18 | sessionApi、chatHistoryRefresh、HistoryMessageWindow、ChatUserMessageNavigation | 历史服务与 Timeline | 服务端分页、长历史有界窗口、用户消息导航、返回最新、锚点、快照收敛；不按文本猜测身份 | 通过（§150、213–214、220） |
| FC19 | HostBubbles、工具卡片、MediaDownload | 消息 renderer | Markdown、代码与现有富内容、工具输入输出、媒体下载、产物、错误与停止展示、折叠和长内容性能 | 待验证 |
| FC20 | TurnForkAction、actions/requestActions、QuoteSelection | 消息操作 | 复制用户/回复内容、时间、后端支持的 fork、引用与插件动作；保留作用范围与权限条件 | 已通过（§259） |
| FC21 | turnUsage、ContextUsageIndicator、fallbackNotice、headlineFilter | 指标与反馈 | 使用量/上下文、压缩/新对话快捷入口、模型回退与媒体省略提示、限流错误及既有内容过滤 | 已通过（§221、§223；非空压缩行为仍归 FC06） |
| FC22 | bindChatSubmit、pluginSubmission、applyChatPayloadTransforms | 插件运行入口 | 程序化提交、输入操作、payload 转换、request/response 插槽、cards/tool renderer；统一版本门禁覆盖这些入口 | 待验证 |
| FC23 | ChatSenderTabsPanel、backgroundTasksStore、background watcher | 后台任务展示 | 实际启用的后台任务/审批可见性、会话过滤与清理；普通 queue 仍按关闭状态，不能因存在代码而启用 | 待验证 |
| FC24 | ComposerToolsMenu、响应式控制、chatLayoutPreference、ThemeContext | 新版布局 | 窄屏工具菜单、宽布局、主题变量、无障碍标签、国际化、焦点；不是复活旧 ui-suites 分支 | 待验证 |
| FC25 | ChatWelcome、插件 welcome/header | 欢迎与页头 | 空会话、加载中、欢迎建议、标题和插件替换；不可在历史未就绪时误显示可发送欢迎页 | 已通过（§171） |

新增/细化交互要求：

| ID | 当前基础与新增要求 | 新版归属 | 验收行为 | 状态 |
| --- | --- | --- | --- | --- |
| FC26 | 现有折叠能力 + 新增明确的耗时要求 | 执行/工具摘要 | 状态与可靠耗时在折叠时可见；文本不计时；缺失时间不编造，流更新不重置手动选择 | 已通过（§183；保留 B06） |
| FC27 | main actions/requestActions + 显示时机设计 | 消息操作栏 | 完整内容复制、精确轮次分叉；hover/focus/触屏可达，布局稳定；只读不分叉 | 已通过（§142–143、§177、§214、§240–241） |
| FC28 | 既有 / 与新增 @ 注册要求 | ComposerTrigger | 匹配范围、提供器、冲突和异步失效；确认候选不误发送，能力不足不伪造智能体路由 | 已通过（§205） |
| FC29 | RichFileReferenceInput 的 Lexical FileReferenceNode | 引用胶囊 | 查看、编辑范围、替换、删除、撤销重做；复制粘贴、焦点和跨 agent 校验；发送后只读 | 已通过（§206） |
| FC30 | fileReferenceFormatting 与真实发送格式 | 提交序列化 | 前端结构化节点映射现有协议；特殊路径和范围不误解析，失效内容不丢弃 | 已通过（§184） |

FC26–FC30 为本轮新增/细化要求，不宣称全部已存在于 main；与 FC05/FC08/FC20 合并复用测试场景，不重复建设实现。

## 2. 快捷指令专门设计

§630、§631 现场补充。默认、QA、默认三次目录的技能建议依次为 22、14、22 个，顺序符合名称排序，禁用项未出现。技能目录 503 后重试失焦已修复，鼠标和模拟触摸复验通过。只有内置模式和 all 频道样本，FC02、FC03 继续待验证。

不能把建议项等同于执行命令。拆分三项责任：
1. SuggestionProvider：收集宿主、后端、loop、skill、插件来源，应用已验证筛选与排序；提供 label/value/来源，不附带自行猜测的后端语义。
2. ComposerSuggestionController：处理弹层、焦点、键盘、补全及参数编辑；不依赖旧 SDK 的 DOM class 或 data-path-key 查找，但保留用户行为。
3. SubmissionPreparation：命令和普通文本都经过正确的 scope、版本冻结、附件和上下文准备；保留已有直接命令入口的业务效果。

已确认的来源规则：
- 宿主建议包含 /new、/clear。
- QwenPaw 建议包含 /compact、/skills；其他后端使用 capabilities.commands。
- loop 建议仅在支持的后端提供，技能名称需避让宿主/native 和 loop 名称。
- enabled 与 console/all channel 决定技能可见性。
- 插件建议在现有基础建议后接入；冲突规则不能未经核对改成“全部去重”。
- handleCompactCommand 使用 execution.execute 并显式构造当前身份；它与输入.submit 路径不同，版本门禁必须同时覆盖。
- /new 当前快捷入口经 input.submit；/clear 的最终执行语义需沿真实处理链继续核验，不因名称就替换为新前端行为。

需要验证：无可用技能、技能动态变化、跨 agent、后端切换、同名命令、带参数命令、鼠标与键盘选择、Tab 后空格、IME、忙碌/断线/切换检查期间调用、插件程序化提交。必要的命令加载失败应有局部反馈，不阻断普通输入。

## 3. 现有测试入口与缺口

可用基线（路径已静态检查，未执行）：
- pages/Chat/ChatPage.coverage.test.tsx：主页面选项与部分指令入口；部分断言仅验证不崩溃，不能替代功能回归。
- pages/Chat/loopSlashSuggestions.test.ts、slashKeyboardUtils.test.ts：来源合成/键盘纯逻辑。
- pages/Chat/RichFileReferenceInput.test.tsx、fileReferenceFormatting.test.ts、QuoteSelection.integration.test.tsx。
- pages/Chat/pluginSubmission.test.ts、submissionBizParams.test.ts。
- pages/Chat/components/WhisperSpeechButton/index.test.tsx、BackendModelSelector.test.tsx、ApprovalQueueOverlay.test.tsx。
- features/thinking/SessionThinking.test.tsx、features/project-directory/SessionProjectDirectory.test.tsx。
- features/files-workspace/FilesDrawer.test.tsx、features/terminal/TerminalDock.test.tsx。
- pages/Chat/ChatRouteGate.test.tsx、stores/sessionSwitchStore.test.ts、既有历史/执行/回执测试。

P0 继续核对 SDK 默认提供但宿主没有显式声明的能力。静态 import/测试文件存在只作为盘点线索，不能当作功能已经验证；特别是 Tab helper 是否被当前运行路径消费，应结合 SDK sender 与现有事件处理验证。

## 4. 防遗漏门槛

每个 FC 项必须补齐：当前触发条件、对应后端/插件能力、新版入口、实现位置、验证用例和结果。状态使用：待核对/待实现/待验证/已通过/受现有条件禁用/申请范围变更。
不得将未迁移功能直接标记“架构限制”或“后期优化”。任何实际功能缩减须说明原因并取得决定；当前已明确取消的草稿交接等不重复请求。
首次默认新版的启用条件：所有当前可用功能项完成行为验收，条件禁用项在新版保持相同条件。P1/P2 的最小闭环不是完整交付，更不能仅因原版可回切就豁免新版功能缺失。


## 5. 本轮交互补充

详见主方案 11.3–11.6。参考项目的具体默认折叠行为尚待对照；本期不得把建议当作已验证事实。新增触发器、胶囊和动作行为必须与既有指令及后端格式共同验收。


## FC31 新版会话首屏秒开

| ID | 新增要求 | 新版归属 | 验收行为 | 状态 |
| --- | --- | --- | --- | --- |
| FC31 | 点击会话与刷新首屏秒开 | 路由定位、历史加载、渲染、资源加载 | 优先验收真实首批历史正文可读 ≤ 1,000 ms，输入区可操作时间单独记录；按主方案补充规范分别记录切换/刷新、冷/热缓存、短/长/执行中/跨 agent 场景及 P50/P95/最大值；骨架屏不算通过 | 历史优先行为回归通过；浏览器已有 >1,000 ms 失败样本，完整矩阵未通过 |

FC31 是完整交付门槛，不以功能单测或旧版兜底豁免。性能场景及失败登记规则见主方案“首屏秒开验收补充”。

用户补充优先级：已有会话首先验收历史正文可读，输入区可操作时间单独记录；编辑器、设置和恢复连接不能阻挡历史绘制。延迟编辑器模块的行为测试已证明历史先读路径，但 FC31 的 1 秒浏览器实测仍待完成。

FC31 补充证据（实施计划 §114）：代码增强模块阻塞/加载失败时，实际历史正文与代码源码仍可读；增强成功后操作恢复。此为模块依赖及行为回归证据，不代替真实首屏计时。

FC31 补充证据（§117）：新版 Sidebar 已取消旧 SDK 历史预取依赖，直接路由由新版读取；浏览器侧栏残留加载状态已消除。开发服务热点击短会话首次有效样本为 464.1 ms（click capture → 可见正文 → 下一绘制帧），仅 1 样本，完整场景矩阵及统计仍待完成，不能据此判定秒开验收通过。

FC31 实测更新（§119）：短会话热切换 20 样本，正文 nearest-rank P50/P95/max 为 201.2/290.4/395.5 ms；编辑器可编辑为 87.2/135.3/177.3 ms。刷新诊断两次正文 1578.3、1802.8 ms，明确未通过当前环境的 1000 ms 目标。启动阶段首次鉴权已到约 1010 ms，必须继续分析初始模块依赖；不以历史 HTTP 单项时长替代完整首屏。其他场景仍待验收。

## 运行证据补充：FC21 标题过滤

2026-12-10：共享 ExecutionViewer 在助手正文渲染时复用 main 的 stripScrollHeadlines，主聊天与只读查看器共用，不修改 canonical records、用户输入或工具数据。ConversationTimeline / ExecutionViewer 标题回归修改前 10 个失败、修改后通过；关联 headlineFilter 共 56 项通过；浏览器 Greeting 历史正文无标题标记，图片保留。FC21 本项已验证，但使用量、压缩入口、回退及错误反馈不能凭本项结果一并标为通过。详见实施计划 §122。

## 运行证据补充：执行终态与步骤状态

2026-12-10：真实验收停止轮次的 qwenpaw_turn_state.status=canceled 与 reasoning.status=completed 已区分展示。主聊天/只读查看器共享投影，按可靠 scope/turn 身份去重；用户消息没有输出、纯文本无过程卡片、跨 Agent 同名 turn 均有行为回归。两个相关组件文件 42 项通过，浏览器第二轮显示“本轮已取消”，正常第三轮不误标。详见实施计划 §124–125；本项不替代全部恢复/重连验收。

## 选区引用补齐证据（实施计划 §130）

FC09/FC20 曾缺少新版 QuoteSelection 接线，现已补齐。ConversationTimeline 仅助手正文设置选区边界；ActiveConversation 接入浮层；ConversationComposer.appendQuote 经既有输入守卫追加，不走 DOM textarea 修改，也不调用发送。原版组件增加可选回调，未改变其默认行为。

新版主页面测试与现有 Composer 测试覆盖追加、胶囊保留、快捷键、作用域变化及输入守卫；原版 QuoteSelection 集成通过。浏览器验证原草稿+引用共存及输入聚焦，未发送消息。FC09 的插件公开操作及 FC20 的其他操作仍需整体核对，不能仅据此将整项标记通过。

## 插件输入 API 补齐证据（实施计划 §131）

FC09/FC22：现有公开 QwenPaw.chat.composer.read/replace/model 已绑定新版受控输入。身份字段各司其职，替换通过宿主输入状态，实际焦点回到编辑器；旧快照和编辑后撤销的异步结果不能覆盖新草稿。真实浏览器已核对 read/replace/model 与重复快照拒绝，未发送消息。外部引擎 model 依照公开契约返回 null；公开 API 没有单独 append/focus，不另造不兼容契约。完整插件展示与动作仍需按清单完成验收。

## 快捷指令验收证据与剩余范围（实施计划 §132）

| 项目 | 已检查证据 | 仍需验证 |
| --- | --- | --- |
| FC01 | native 浏览器 /new /clear /compact /skills；外部后端命令目录更新/禁用 hook 回归通过 | 外部后端真实页面与发送结果 |
| FC02 | 复用 main buildLoopSlashSuggestions；浏览器 mission/goal 可见；Loop 参数准备回归通过 | 插件自定义模式真实注册/执行 |
| FC03 | 缺省/空/all/console 可用，禁用/其他渠道排除；排序和旧 agent 迟到结果回归；修复空 channels 丢失 | 实际技能配置的动态切换浏览器验收 |
| FC04 | 现有插件建议注册/卸载回归，合成顺序与冲突规则测试 | 实际插件全流程 |
| FC05 | 浏览器方向键+Tab 补全并继续中文参数；已有输入测试覆盖候选选择、空/失败来源、过期结果 | 原生 IME、窄屏及各触发方式综合验收 |
| FC06 | 选中模式不改写 /new /clear /compact 参数；请求准备身份/设置/插件冻结回归 | 实际命令副作用、停止/断线窗口端到端验证 |

以上不替代矩阵最终验收状态，不因部分证据通过提前将整项标为完成。

## 真实命令与短历史导航（实施计划 §133）

FC06：独立验收会话中实际完成 /skills、带参数 /compact、/new、/clear 的发送/回执/回复展示及刷新持久历史。服务器确认空上下文，因此 /compact 与 /new 正确显示无内容处理，/new 不触发前端新建路由；/clear 重置上下文而保留历史。当前证据覆盖空上下文分支，未覆盖有内容压缩或 auto-memory。

FC18：同一会话用户消息目录按四条指令排列；首条定位实际可视及回到最新消息经浏览器验证。长历史、有界窗口跨页和执行中导航仍待浏览器验收。


### 窄屏目录与建议菜单验收补充（实施计划 §139）

390×844 与桌面实际浏览器确认：用户消息目录浮层不挤压正文；输入 / 的建议列表改为上方浮层后，展开/关闭不再改变历史高度。窄屏键盘 ArrowDown×2 + Tab 补全 /compact，桌面 Escape 关闭保留输入焦点。无横向溢出，验收草稿已清空、无请求发送。证据限鼠标/键盘与视口尺寸，真实触屏及软键盘未覆盖，不改变 FC31 未通过状态。


## 真实工具轨迹及耗时证据（实施计划 §146）

FC19/FC26：专用 Skills (2) 会话执行一次 execute_shell_command / pwd，折叠组显示执行过程 3 项与状态、整轮服务端 20.0s、工具本次连接“已观察 0.1s”；展开工具后实际输入和输出可读，最终文本无单独耗时。刷新保留工具配对、状态与正文，默认折叠，未保留无法由历史协议恢复的时间数字。历史字段已只读核实，限制归入 B06，未改后端。此前组件回归覆盖流更新保留手动展开、计时器清理；本次浏览器样本不扩大为并行/失败工具或运行中刷新验收。

FC20/FC27 补充（§142–143）：末轮和较早可用轮次真实分叉均成功，分支刷新保留相应历史；分支新增消息不污染原会话。历史明确 can_fork=false 的轮次隐藏入口，true/缺失能力的可操作轮次仍执行点击前检查。触屏、混合输入设备和全部插件 actions 尚未闭合。


## 非空最小上下文命令证据（实施计划 §147）

FC06：专用会话带参数 /compact 正常返回“Context is already minimal (2 message(s)) / No turns were evicted”；刷新后命令结果和之前四轮正文保留，URL 未变。源码条件已只读核对，不把此结果当作实际压缩/归档成功；Compact Complete 与非空 /new auto-memory 仍缺浏览器证据。


## 工作区与引用胶囊浏览器证据（实施计划 §148）

FC15/FC28/FC29：专用会话打开 scoped 工作区，读取既有 skill.json；@ski 返回目录与文件候选，选择文件形成胶囊。胶囊详情预览实际文件，关闭返回触发按钮；编辑 :1-2 范围后标签更新，撤销/重做恢复对应引用，删除返回输入焦点并禁用空白发送。测试草稿已清空，未发送文件内容、未改文件。文件编辑器选区插入、剪贴板跨应用、跨 agent/触屏及保存冲突仍待验证。


FC29 焦点补充（§149）：修复点击胶囊打开详情后仍留在主输入区的问题，现聚焦引用文本框。新增焦点回归先失败后通过，Composer 共 25 项通过；真实浏览器验证 Escape 放弃未保存编辑、保留原胶囊并回输入区。测试草稿已清理。


## 三页窗口与目录寻址真实证据（实施计划 §150）

FC18：专用会话 16 轮真实历史，首批 10 个 article，逐页加载为 20、30、22，跨三页后淘汰最新页并提供较新加载入口；重复 /skills 文本保留独立记录。目录包含 16 项，选择被淘汰的最后一轮恢复最新页，选择首轮实际定位至视口顶部，返回最新后 10 个不同锚点且距底部 0px。该结果不代替万级长文本/消息分片、执行中导航或 FC31 性能验收。


## 工具插件遗漏与补齐进度（实施计划 §151）

FC19/FC22：源码审计确认新版此前未消费工具 renderer 注册，并非仅缺实际插件验收。主 Timeline 现已接入 customToolRender，复制展示数据、卸载回退、插件失败回退及重注册恢复有回归；只读查看器不加载该扩展。相关三文件 55 项、应用类型和定点 lint 通过。旧 PluginSystem/内置工具卡片仍待解决其旧会话控制依赖后接入，cards 注册消费也待核对，因此整项继续待验证。


FC22 生命周期补证（§152）：消除 toolRender 双写残留，旧读取入口投影同一注册表；覆盖/卸载/批量清理/取消订阅的宿主回归先失败后通过，相关 54 项及应用类型检查通过。hostExternals 7 处既有 any lint 错误已对照 HEAD 验证，无新增。旧工具控制身份仍待完成，不扩大为完整插件兼容通过。


插件卡片补充（实施计划 §156）：新版已消费 chat.card 注册的 AgentScopeRuntimeRequestCard / AgentScopeRuntimeResponseCard，支持注册优先级、卸载/故障回退与 detached 展示数据；context.onInput 提交通过统一 owner 和版本门禁，保留已有附件校验。自动化验证覆盖只读不调用、请求/回复两种入口、附件提交、冻结拒绝与卸载后旧回调拒绝。此证据不覆盖媒体子卡片、任意 SDK cards 私有状态或真实外部插件浏览器运行，插件整体仍未验收通过。


媒体子卡片补充（§157）：新版用户消息消费 Text/Images/Videos/Audios/Files 公共注册，保持同类媒体分组、文件预览作用域、卸载恢复及单卡片失败回退。原版助手媒体不消费此注册表，新版保持相同边界；只读查看器无插件注册依赖。59 项定点回归通过，不等同于所有外部插件兼容或完整浏览器验收。


### §164 工具卡片接入证据

§629 补充。真实 send_file_to_user 输出的 TXT 文件在两版均可通过键盘打开，Escape 和关闭按钮均将焦点还给原文件按钮。新版另验 PDF、ZIP 抽屉，ZIP 只提供下载。其余媒体和设备验收范围不变。

新版展开工具时接入既有 PluginContext 的 builtin/legacy toolRenderConfig，注册覆盖/卸载与错误回退由定点测试验证，命令沿当前会话显式 owner；只读查看器不引入该渲染路径。历史轮次终态按来源/turn_id，实时终态按 response 所属消息传播，不以 call completed 代表执行完成。五文件 86 项通过，卡片文件 16 项复检通过；类型与定点静态检查通过。实际 Skills(2) 历史 pwd 已显示 Shell 内置卡片标题及输出。尚不能将此证据推广为所有外部插件、所有内置交互卡片及真实运行/转后台流程全部通过。


### FC20 核对发现：消息时间尚未迁移

当前新版 ConversationTimeline/MessageActions 没有发送/完成时间呈现，main 历史卡片仍提供 created_at/completed_at。已有耗时摘要不能替代墙钟时间；此项登记到实施计划 §170，未完成前 FC20 不得标记通过。普通文本不显示“耗时”的用户要求保持不变。

FC20 时间子项补齐（§170）：新版现已展示可信发送/回复时间，完整日期通过 time/title/aria-label 提供；真实 Skills(1) 历史时间与原版一致。实时完成时间按 response 所属记录键发布，多 response、回放、缺失字段与跨日解析已有行为回归。普通文本仍不显示耗时。完整 FC20 状态不据此单独关闭。


### FC25 欢迎与页头验收通过（§171）

浏览器：新建前端草稿显示默认欢迎语、说明和两条建议，回到 Skills(1) 后显示历史与会话标题，无欢迎残留；没有发送新任务。既有 ChatWelcome/ConversationChrome/ChatNext 定点 9 项通过（50 跳过），完整页头替换追加断言定点 1 通过（15 跳过）。覆盖原始 query、欢迎参数/附件、插件卸载及失败恢复、标题与整块页头覆盖、版本冻结拒绝、历史待加载/失败隐藏、重试空页恢复。firstHistory 的延迟模块和历史优先证据见已有运行记录。FC25 的通过不替代 FC22 任意外部插件验收或 FC31 秒开验收。

§172 补充：命令来源、Composer 建议与 loop 定点三文件 12 通过/21 跳过，验证插件同名建议按 main 语义追加且候选身份独立；浏览器实际 /com → Tab → /compact 空格 → 中文参数通过，未发送。FC01/03/04 仍待完整场景验收。

FC22 补充（§176）：新版路由提供公开 useCurrentSession/getCurrentSessionId 的只读身份来源，分别保留 canonical chat.id 与 runtime session_id 的既有返回语义；不再依赖旧 SDK Provider 或 identity cache。草稿/未解析、路由变更、过期清理和卸载回归已覆盖，三文件 34 通过，新增实际路由绑定断言定点通过。浏览器 getter 已核对真实运行会话 ID。任意实际插件全流程兼容仍待验收，此子项不能推定 FC22 整体通过。

FC20/FC27 显示子项（§177）：桌面 hover/focus、触屏常驻更多、同一组动作、展开布局稳定与 Esc 返回焦点已通过浏览器及定点回归。新增 any-pointer:coarse 规则覆盖混合设备入口逻辑，但未进行真实混合设备实测。pending/确认/错误保持操作入口可见，插件 aria-busy/alert 不随普通 hover 隐藏；只读 viewer 仍无副作用 action。完整 FC20/27 仍待剩余范围核对。

FC31 最新对照（§178）：原实现同一会话热刷新 5 次正文 P50 973.1ms、P95/max 1522.7ms，仍未达到完整门槛。尝试启动期身份预解析虽能提前 resolve，但候选 5 次 P50 1573.3ms、P95/max 2031ms，同时 messages HTTP 波动至约 991ms，无法证明净收益；候选已完全撤回，不保留试验层。此前个别 <1000ms 样本不能替代 P95、冷启动和其他场景验收。

FC28 更新（§180）：候选提供器同步抛错已与异步拒绝统一隔离，失败不崩溃、不误发；15 项候选/引用定点通过。仍存在实现缺口：当前仅支持 Composer props 提供触发器，尚未满足主方案 11.5 的插件 registry 注册/卸载契约及稳定优先级入口。此项继续待验证，不能以现有 /、@ 内置能力代替插件扩展完成。


## FC28 插件触发器与选区补充（实施计划 §181–182）

公开 chat.sender.addTrigger 已接入同一 registry；priority 稳定排序、只读冻结 scope、卸载/切换取消、异常候选渲染隔离有回归，实际页面注册/选择/注销已验证。纯选区变化导致旧菜单残留已在浏览器复现并修复：非折叠选区取消查询，选择候选核对完整范围，不改写草稿或发送。输入区相关回归与历史优先回归通过；详细静态检查结果见实施计划。本次不把 FC28 整项提前关闭。


## FC26 完整行为验收（实施计划 §183）

状态更新为已通过，范围为本期前端折叠/耗时契约：60 项显示与投影回归、补强后的 4 个并行工具与本轮计时终态场景、§146 实时工具样本及本次真实历史展开/折叠复验共同覆盖。普通文本无耗时；工具观察值与服务端整轮值明确区分；缺失/无效/断线回放不编造数字；流更新保留展开状态，结束/卸载清理定时器。

B06 保留：历史接口未返回可靠起止/耗时，重新进入后不显示无法恢复的时间数字；不以消息时间戳或整轮 finished_at 代替工具耗时。真实并行/失败执行及运行中恢复的整体场景仍归 FC17/FC19，不据此一并关闭。


## FC30 提交序列化验收（实施计划 §184）

FC30 已通过：现有 parser 原文往返、真实 Composer 到 onSubmit、主页面工作区引用到 owned transport，以及 transport 到 mock HTTP body 共 19 项定点回归通过。特殊路径、范围、代码片段和未完成引用不会因胶囊显示而被截短或丢弃；不新增后端数据格式。此结论证明前端协议保真，不证明目标文件存在或全部操作系统现场可访问，也不包含插件主动 payload 转换的外部行为。FC29 完整编辑交互与其他功能门禁不随此项关闭。


## FC29 复制粘贴与预览反馈补充（实施计划 §185）

真实浏览器验证带空格引用与两侧正文的纯文本复制/粘贴、删除、撤销重做及焦点。补齐预览失败后胶囊仍称未检查的缺口：结果按引用原文/请求序号关联，详情和折叠胶囊保留失败反馈，成功/失败只代表上次读取，不宣称发送时必定可访问。既有测试覆盖重试成功、旧结果抑制、替换引用和跨 Agent/chat 清理，31 项组件/历史回归及 1 项主页面定点通过；主页面存在尚未确定原因的间歇超时，已登记。FC29 整体仍待验证，其他未完成边界见 §185。


FC29 补充证据（§185–189）：输入引用支持上次预览失败反馈、重试和过期结果拒绝；已发送引用经共享只读 viewer 打开，无 chatId 的收件箱拒绝相对路径定位。胶囊现有文件/编辑器行引用/代码三种图标；结构化编辑器 JSON 不导入，采用安全纯文本并提示核对当前会话路径，无正文提示重试。浏览器验证三种图标及纯文本往返，未知 JSON/HTML 的拒绝与降级提示由已有 Composer 用例扩展验证。Composer 28 项及单独 firstHistory 1 项通过，类型/静态检查通过；并行 firstHistory 一次富 Markdown 等待失败已登记，不能隐去。FC29 仍待完整键盘/跨 scope 验收；FC31 冷缓存测量因资源证据不充分而未通过，不以命令成功替代缓存验证。


FC29/FC30 补充（§190）：真实键盘发现未加引号文件胶囊紧邻后文会把后文合入路径，行引用紧邻正文会丢失范围识别。新增同事务边界规范化：文件使用现有引号格式，行引用补可见换行，保留两侧文本及路径/行号。既有 host 插入用例先失败后通过，最终 Composer+格式解析 44 项通过；浏览器验证退格/前向删除、撤销重做、两侧插字和切换会话清理详情。未向后端发送验收任务，未改持久消息。完整组合引用、代码片段边界和跨 Agent 验收仍待完成，FC29 不提前关闭。


FC29/FC30 代码片段边界补充（§191）：在代码胶囊末尾追加正文曾把结束围栏与正文连在一行，现于同一编辑事务内补可见换行，保留代码语言/内容及后文。既有 Monaco 用例先失败后通过；最终相关两文件 44 项、类型/静态检查通过。浏览器验证复制文本、一次撤销和重做均与规范化结果一致，草稿已清空。该证据补充边界覆盖，不替代 FC29 整项或 FC31 验收。


FC31 依赖隔离补充（§194）：MainLayout 会话列表轮询独立异步加载，保留原轮询及错误恢复；AppBrand/memoryBackends 改为精确 API 导入。含静态重导出的 ConsoleApp 本地依赖图 196 → 142，旧版 sessionApi/API 聚合模块不再是当前页面启动的同步前置依赖（侧栏/轮询仍可异步加载，并非移除旧版能力）。相关 5 文件 52 项回归通过。最终候选正文刷新 1804.2 / 2027.1 / 998.5ms，样本有波动且不足以证明整体加速，FC31 仍未通过；不以模块数量减少代替实际性能验收。临时计时探针已移除，浏览器确认五条 assistant 历史可读、探针标记为零。

FC31 首读依赖补充（§195）：更新说明弹窗富 Markdown/数学 JS 移至按需模块，避免未打开弹窗时阻塞主应用加载。原文加载降级、代码复制、链接与公式渲染由扩展的 AppBrand 既有测试验证；相关两文件 8 项、应用类型与静态检查通过。浏览器历史正常，但网络事件被截断，不作为完整性能证据；本轮未新增有效秒开计时，FC31 仍未通过。


## §196 指令建议来源验收结论

本轮三文件 36 项回归终态 exit 0（/tmp/qwenpaw-196-command-acceptance.log）。建议生成、候选编辑和命令执行保持独立验收。

- FC04 已通过：真实页面经公开 addSuggestion(locale => items) 注册候选，重复 compact 在内置之后独立显示；点击只补全、中文参数保留、dispose 立即移除。注册/卸载及无关 registry 更新的稳定性由 hook/Composer 回归补齐。该结论不替代 FC22 的 payload/cards/工具和审批兼容。
- FC01 继续待验证：native 四个宿主命令已浏览器确认，harnessRegistry 能力更新/禁用回归通过；但既有验收缺口表要求的外部后端真实页面和发送结果尚未补齐，不用 fixture 替代。
- FC03 继续待验证：enabled/channel 默认 all、空列表、agent 迟到隔离、排序和保留字冲突测试通过，源码与 main 一致；既有表要求的实际技能配置动态切换仍未完成。

本轮仅关闭已有充分实际证据的 FC04，不因 36 项回归通过批量关闭未核验场景。未新增测试文件或产品代码，未修改后端、插件持久配置或会话历史，未发送验收命令。FC31 继续未通过。


FC01 实际外部后端验收（§197）：现有 enabled/available Codex Agent 的新页面正确显示后端 compact/review/skills/status，加上宿主 new/clear；未显示 native-only mission/goal。独立新会话实际发送只读 /status，收到 connected/模型/工作区回复，刷新后用户命令与回复保留。canonical chat LOCAL-ID-003 归属 LOCAL-ID-004，runtime sessionId 不同，后端最终 idle。返回原 default 深链后归属与历史正确、无串入。结合既有动态目录与禁用回归，FC01 标通过；不把本条扩大为 FC06 所有指令副作用或 FC17 恢复保证。刷新时确实先显示历史、输入区后加载，但未采集计时，不能用于 FC31 通过。

FC20/27 插件动作真实页面补充（§198）：公开 actions/requestActions 各生成五个与卡片对应的动作，点击末轮获取正确 agent/chat/turn；回调修改 detached 数据不改变消息正文。pending 禁止重复点击、移开焦点仍可见，失败恢复可操作并保持提示，dispose 后移除。既有组件回归扩展修复中文硬编码，英文/中文可动态切换；16 项、类型/静态检查通过。此为前端动作链路，不是后端命令失败测试，也不替代尚缺的实际混合输入设备验证。

FC03 条件核验（§198）：当前两个启用的 native Agent 技能目录为空，已询问是否允许新建独立验收 Agent 和临时技能。未收到授权，不改现有配置、不创建数据；保持待验收。

### §201–202 历史首屏补充证据

同一 Agent 两个空闲会话真实热切换各 20 次，历史正文双 RAF 首显：Skills(1) P50/P95/max 288.7/503.5/531.3 ms；Skills(2) 261.9/458.1/741.1 ms。仅当前两个已缓存场景，不能替代刷新、冷缓存、大内容、跨 Agent 或执行中矩阵。随后移除普通模式重复 thinking 请求，浏览器证实每次进入各读一次，相关 11 项回归与类型检查通过；尚无改动后全矩阵性能验收。FC31 保持待验收。详见实施计划 §201–202。

## FC09 输入公开操作与选区引用验收（§204）

FC09 已通过：选择引用/连续追加、公开输入读取替换与模型查询、焦点、作用域和互斥绑定均具备源码与行为证据。当前运行原版引用+宿主 composer 19 项、新版主页面+受控 Composer 定点 2 项通过；实际浏览器回焦/引用/公开操作沿用 §130/131 已记录证据。本项公开接口没有新增 append/focus 方法，追加由现有引用流程执行。完整插件展示、消息动作和引用胶囊分别保留 FC22/20/29 的独立范围，不能扩张本结论。

FC14/24 补充（§203）：审批宿主状态、操作、归属说明、复制与插件降级提示已中英文化。12 项审批回归与 1 项主页面 unknown 切换联动通过，语言切换不重发决定。后端未提供 canonical chat 的 B08 和真实审批环境验收未关闭。

## FC28 触发器契约验收（§205）

FC28 已通过：同 registry 的公开注册/卸载、优先级与稳定顺序、词边界与显式代码区、scope/选区/编辑失效、异步取消、候选渲染隔离及确认不发送已有实现和回归。当前四文件 51 项及公开 SDK 1 项通过，新增断言复用既有异步候选测试，验证组合输入期间 Enter/Tab 不确认或发送、结束后方向键/Tab 仅确认；实际插件注册/选择/卸载及代码/选区行为证据见 §181/182/192。原生 IME/Safari 实机事件兼容性仍按 FC05/07 验收；此结论不代表所有指令来源执行或引用胶囊均已完成。

## FC29 引用胶囊行为验收（§206）

FC29 已通过：已有 §148–149/185–186/189–191 的节点插入、预览反馈、只读渲染、不可信结构化粘贴、键盘边界与撤销重做证据；本轮实际浏览器补齐文件+行范围+代码组合复制逐字一致、单节点范围确认/撤销/重做、代码取消、跨 Agent 关闭详情和拒绝旧快照。跨 Agent 粘贴按可读文本重新解析并保持未检查状态，不自动认定资源可访问；没有尝试跨 Agent 读取文件。预览/只读查看器四个定点回归通过。原生 IME/Safari 和混合设备等其他 FC 项继续独立验收，不能把本项通过扩张为全平台或全功能交付通过。

FC31 刷新诊断（§207）：ReactDOM 入口并行化试验因未建立稳定收益而完全撤回。浏览器与独立直连历史请求均有 >1 秒样本，也有约 134–159 ms 快样本，具体慢阶段尚未确认。主方案 B11 登记环境/接口性能预算限制与最小诊断方案；不据此宣称必须改后端，也不豁免前端首屏门槛。当前仍未通过刷新秒开验收。

FC16/版本宿主补充（§208）：五文件 73 项通过，覆盖 canonical/运行 tuple 分离、显式 hint、跨 Agent 同步、A-B-A 迟到解析、创建回调失效、404/重试、冻结与双方切换等；已有归属测试增加 archived 数据形状。真实浏览器空闲新版→原版→刷新仍原版→新版，历史/身份一致、无新版残留节点、草稿空、最终偏好 next。真实 archived 样本当前为空，未擅自归档会话；执行中/归档完整实测仍保留，FC16 不整体关闭。


FC16/17 补充（§209–210、§215）：新版工具执行中切原版与原版生成中切新版均实际被拦截；停止后核对 idle 可以切换，目标页面独立读取同一 canonical 历史。原版样本只有一次用户提交、在思考阶段取消；新版样本刷新恢复后停止工具，取消状态映射缺口已修复。归档、网络异常等剩余矩阵继续未验证，不将局部证据扩张为整项通过。

FC16 收尾（§216）：自建验收会话临时归档后，新版深链可读、空闲双向切换与原版独立历史恢复实测通过；已恢复未归档状态。结合 §197/206 跨 Agent、§208 路由与门禁 73 项回归、§209/215 双向执行中拦截，按原路由宿主范围标通过。原版归档标题 New Chat 的显示差异已登记，不声称修复；FC17/24/31 保持各自未完成状态。

FC17 断流恢复补充（§218）：真实响应首块后一次性注入 reader 失败，页面保留用户消息、禁用发送并显示未确认/恢复连接；手动恢复后完成，刷新历史保留。后端 user/call/output 均 1、idle/completed，无重复执行。临时注入已清理。证据范围是客户端流读取失败，不代表物理网络或服务端重启全矩阵通过。

FC17 收尾（§219）：忙碌 steer 的真实接收、执行中刷新、applied 落盘与回执去重通过，主请求与追加指令同一 turn，工具只调用一次。现有 32 项执行/steer/transport 定点回归通过；结合 §209 停止、§218 断流恢复，按原条目范围标通过。不承诺后端未提供的断电恢复或 exactly-once，不将 §217 无效实验计为成功。

FC18 收尾（§220）：真实历史读取失败保留 10 个正文卡片，重试后无重复；30 项窗口/目录回归和 5 项页面导航定点通过。结合 §150 实际跨页窗口、§213–214 分片与复制证据，原正确性验收范围标通过。大型内容首屏耗时及完整性能矩阵继续归 FC31，不宣称秒开已通过。


FC31 行为补充（§222）：修复新版插件懒加载向整页 Suspense 传播的问题。通过现有注册 API 的页头/正文替换在等待时保留历史原文，完成后应用插件；已有插件 18 项与实际页面定点 4 项通过。此为加载隔离证据，刷新稳定 ≤1 秒仍未达成，不将该项标记通过。


FC24 补充（§225）：真实 Skills(2) 页面浅色/深色下历史、引用胶囊与输入区截图核对正常；两次各 10 个 article、空草稿、无页面横向溢出。原“跟随系统”偏好已恢复并核对。仍缺完整焦点路径、真实输入设备、200% 缩放等范围，未将 FC24 标记通过。


FC10 补充（§227）：修复本地附件丢失 file_size 与默认历史文件预览遗漏大小；多字节 File.size、实际页面请求、旧 Files 插件消费者及默认大小显示/媒体回归共 16 项通过。未知/非法大小不猜测，零字节明确显示。未实际上传文件，完整 FC10 仍待验收。


FC10 实页证据（§229）：96 字节自建文本在新专用会话 LOCAL-ID-005 完成选择/上传/发送/read_file/预览/刷新。后端 user=1、read_file 调用及输出各1、file_size=96、最终 idle；回到原 Skills(2)。未覆盖真实多附件和失败/取消/拖拽/多模态完整组合，FC10 保持待验证。


### §232 FC31 刷新可读上界补充

现有开发环境 Skills (2) 暖刷新五次，可读时间上界 1077.1/748.3/690.9/975.5/908.8 ms；四次证明 ≤1000 ms，一次未证明达标。不是精确首绘或冷启动数据，完整矩阵仍未通过。实际观察到正文已出现时模式/模型仍在加载，历史优先行为符合要求。原始记录见 artifacts/acceptance/conversation/history-refresh-232.json，方法与排除样本见实施计划 §232。


### §233 FC08 长文本附件提交证据

真实粘贴 13056 字符，选择作为附件，上传生成 28056 bytes 文件；发送一次，后端仅一条用户消息和一个文件，执行完成。刷新保留文件名/27.4 KB/首尾标记，文件预览原始字节与输入完全一致。结合 §212 的取消和插入文本路径，长文本选择分支已有实际证据；完整 FC08 富引用光标/删除等要求仍按对应验收证据核对，不因单条链路通过而整体关闭。详见实施计划 §233 与 artifacts/acceptance/conversation/long-paste-233.json。


### §235 FC24 响应式实测补充

Skills (2) 在 390/768/1440 三档宽度未出现页面横向溢出，390 工具展开可用；430×360 短视口可通过页面滚动到输入区/发送按钮。截图在工具输出检查，未归档图像文件，不代表真实手机软键盘/触摸验收。数据 artifacts/acceptance/conversation/responsive-235.json，完整限制见实施计划 §235。FC24 保持待完整验证。


### §236 FC10 多附件部分失败恢复

真实双文本附件中注入一次客户端上传失败，已成功附件保留、发送禁用；移除失败项后重选恢复，不重复上传成功项。一次提交包含 96/68 bytes 两文件，刷新保留两文件及回复。故障注入已删除、原页面恢复。详见实施计划 §236 与 artifacts/acceptance/conversation/multi-attachment-236.json。尚不覆盖取消/拖拽/多模态完整矩阵，FC10 不整体关闭。


### §237 FC10 上传取消与版本宿主接线

真实页面上传中切换被阻止；移除附件触发 abort，模拟迟到成功不复活附件，随后可切原版并切回新版。注入已清除、原会话与偏好恢复。该测试为客户端可控故障注入，无实际上传/模型请求；详见实施计划 §237、artifacts/acceptance/conversation/upload-cancel-237.json。尚未替代物理网络与多模态/拖拽验收。


### §240 FC20/27 确认焦点缺陷修复

实际触控媒体模拟下更多入口 54×44 px、复制与分叉可达；桌面键盘打开分叉确认时焦点落 BODY 的缺陷已复现并修复。现在打开聚焦取消，取消/Escape 返回桌面分叉或触控更多入口，确认在途不允许 Escape 关闭。既有测试先失败后通过，真实浏览器两种媒体条件复测通过；详细日志/范围见实施计划 §240。未实际创建新分叉，完整动作矩阵仍待闭合。


### §242 FC19 富文本实页证据

专用会话实际渲染 Python、表格、KaTeX、Mermaid；代码与图表源码复制原文正确，预览/源码切换可用，刷新完整保留。后端 user=1/tool_call=0/idle。原始数据 artifacts/acceptance/conversation/rich-render-242.json，详细范围见实施计划 §242；媒体/插件/复杂内容性能尚未全部闭合，FC19 保持待验证。


### §243 FC24 历史导航按钮主题适配

返回最新入口改用已有主题 Button，原阅读 intent/滚动逻辑保留，触控高度至少 44 px。两项既有导航回归通过，实页点击后距底部 0；当前主题尺寸/定位已核对。应用类型检查同时修复 §240 测试 mock 参数签名，最终 noEmit 与定点 lint 通过。详见实施计划 §243；不据此关闭全主题/设备或首屏性能矩阵。


FC31 阶段预算核对（§244）：当前模块预加载与身份解析并行、历史与状态并行；八组直连 resolve→history 总计 35.2–186.6 ms，不支持为减少身份定位开销增加持久身份缓存。本批未重现慢接口，但不能覆盖浏览器慢刷新，不能替代正文绘制终点或取消 §207 慢样本。完整首屏验收仍待完成。


FC31 同次刷新证据（§245）：八次热刷新七次正文可读上界低于 1 秒，一次 1599.6 ms；慢样本身份解析在 1328.2 ms 才完成，历史请求自身仅 61.3 ms，且其他接口同步延迟。请求内部排队/服务端/主线程归因未确认，不将其作为后端必须修改结论。详见 history-waterfall-245.json；仍未通过完整秒开验收。


FC10/19 图片实页补充（§248）：真实 PNG 上传、一次多模态请求、发送后预览和刷新通过；后端 user/image 各 1、无工具调用、idle。独立草稿移除后为空且发送禁用。发现新版草稿尚无图片缩略图/预览，需核对原 SDK 并补齐；完整 FC10 继续待验收。


FC10 草稿图片体验补齐（§249）：新增本地图片缩略图与键盘预览，上传完成不重建本地 URL，移除/卸载释放资源；发送协议不含 localImage。定点行为测试及实页 Enter/关闭/移除已通过，最终类型复检另行记录。完整 FC10 仍待音视频、粘贴拖拽及能力提示等剩余验收。

§249 最终类型 noEmit 及定点 lint 均通过；草稿图片预览缺口已补齐，其余 FC10 范围保持待验收。


FC10 模型能力提示补齐（§250）：保留 main 的未检测多模态与仅图片两类非阻断提示，按需查询并拒绝旧模型结果；提示位于附件区，收起工具栏不隐藏。定点 3 项、类型及 lint 通过，实页模拟查询失败验证附件保留、发送可用、移除清理。未改模型配置，完整 FC10 仍待剩余媒体/原生输入场景。


FC10 原生图片粘贴（§251）：真实 image/png 剪贴板+原生粘贴键通过，两次粘贴分别产生 1/2 个附件、均上传成功，原文字保留，移除不删文字。键盘清空后发送禁用，原剪贴板完整恢复。该子项在当前 IAB 环境通过；音视频、OS 文件拖拽及其他平台仍待验收。


FC31 优先级再次确认（§253）：进入已有会话优先让真实历史正文可读；输入区、设置、执行状态与复杂渲染独立就绪，不作为正文前置条件。已有 ChatNext.firstHistory 行为回归复验 1 项通过，覆盖编辑器/状态等待及代码/数学模块失败仍可读，安全发送未提前放行。性能完整矩阵仍未通过，不以本次单测代替 ≤1000 ms 实测。

FC31 插件边界补充（§254）：已有等待回归扩展为页头、正文、整卡、工具四类，4 项通过。展开工具插件等待时仍显示基础输入和历史正文，外层整页加载未出现；注册卸载正常，消息数据保持不变。仅测试扩展，未修改产品实现，不代表首屏秒开达标。

FC10/19 视频验收（§255）：独立视频原生上传、历史播放器解码和刷新恢复通过，但模型执行返回空说明 MODEL_EXECUTION_ERROR，未出现助手回复，后端最终 idle。音视频混合失败不能归因音频。完整媒体执行验收未通过，根因待对照；不宣称后端必须修改。该刷新可观察到历史先于输入区就绪，未计时，FC31 不变。

FC10/19 错误反馈修复（§256）：原版对照明确短视频被供应商拒绝；新版此前漏渲染已保留的 response.error，现显示纯文本错误码/说明。先失败后最终 3 项定点通过，类型/lint 通过，真实新版失败请求显示详细原因，切换后无残留。历史只保存空说明的限制登记 B12，未改后端；仍需合规时长视频成功请求，不关闭完整媒体验收。

FC10/19 音视频成功路径（§257）：5 秒视频和半秒 WAV 分别原生选择上传、各请求一次、回复标记及播放/刷新通过；两会话后端各 user=1/media=1/tool=0、completed/idle。视频颜色理解符合 fixture；音频不作语义理解声明。当前环境媒体基本路径子项通过，完整项目保留未验边界。折叠实时耗时分别 44.0/4.0 秒，刷新缺失按 B06，不是首屏耗时。

FC31 进入会话交互修复（§258）：实页捕获滚动期间 react-window 内层 pointer-events:none 导致首次点击未命中会话行；采用局部 innerElementType 取消临时屏蔽。修复前指针行为回归失败，修复后列表/拖拽 36 项及同场景实页首次点击通过。提高进入已有会话的可靠性，不代表完整首屏 1 秒门槛已通过。

FC20 已通过（§259）：复核既有完整复制、精确分叉、引用与 scope 证据，本轮补充真实页面用户/回复插件动作注册、Enter 各触发一次、会话/轮次归属、展示副本隔离与卸载；消息时间与后端字段对齐，3 项定点回归通过。未发送请求或修改持久数据，不扩大到 FC22/24/31。


### §261 FC24 语言切换与资源补齐

补齐 en/zh 各 70 个新版缺失文案，解决英文模式回退中文。实际 Skills (2) zh→en→zh 控件及时间随语言变化，恢复后 10 条消息显示文本与原值一致；偏好已恢复。既有组件测试消除对中文 fallback 的依赖，相关组件及 i18n 共 267 个不同用例在最终分组结果中通过。证据 language-261.json 与实施计划 §261。完整缩放/焦点/实体设备范围未完成，FC24 保持待验证；不改变 FC31 状态。

### §271 FC24 键盘焦点路径补充

Skills (2) 实页验证目录展开/Tab/Escape 回焦、执行过程和工具详情键盘展开收起、输入区与语音/附件焦点顺序；附件入口可见焦点边框。10 条消息保留、空输入、搜索已清理，无消息发送。证据 keyboard-focus-271.json。该子项不替代完整顺序遍历、读屏、200% 缩放及实体设备；FC24 仍待验证。

### §279 插件动作显式覆盖能力

新增仅新版消费的 actions.override/requestActions.override，可按内置 copy/fork 或插件+动作 ID 隐藏/替换；注销逐层恢复，不改变 add 排序，不复活不可用分叉。注册/渲染/只读相关最终 91 项通过，真实页面验证隐藏、替换、正确作用域、数据副本和完整恢复。详细 API 见 SDK README，证据 action-overrides-279.json。FC22 实际打包插件安装组合仍待验证；FC31 未改变。

### §343 对照实施台账补记（2026-12-15）

main 与工作树 HEAD 均为 3585145b0d047d50e2d23c985c94d006fc5ae86f。FC01–30 现有矩阵标记通过 16 项、待验证 14 项。这是累计登记状态，不表示本轮重跑全部用例。FC31 按用户要求暂停。下表指向实施台账的补充证据，不替代真实环境要求。

| 项目 | 新增核验 | 剩余范围 |
| --- | --- | --- |
| FC02、03 | §321–322 指令来源独立加载和延迟目录键盘选择。§381 仓库 OMP 实际注册描述与技能元数据，Chrome 隔离验证中日文、模式准备、空目录切换及 Tab 补全 | 已启用插件真实 HTTP 目录与执行、非空业务技能切换 |
| FC05、07 | §314、338–340、343 组合输入保护、菜单键盘及翻查。真实 Chrome 召回 /goal 带参数后恢复草稿，390px 手动 /sk 再次触发 Tab 补全，未发送。合成 /skills、@file 回归见 343-verified.log | 原生 IME、Safari 及设备输入 |
| FC06、11、15 | 仍沿用前文已核验范围 | 非空压缩及自动记忆、真实语音权限、工作区文件及终端联动 |
| FC10、19 | §317–320、334–335、341 多模态分区、解码、宽内容和折叠 | 系统拖放、真实设备与复杂长消息表现 |
| FC12、14、23 | §294–295、299、312、316、330–333 模型保存、审批队列、后台任务 | 实际 Advisor 双模型配置、审批鉴权及后台任务 |
| FC22 | §284、305、327–328、336–337、340 控件替换、请求归属、插件提交和组合 | 实际安装产物及权限组合 |
| FC24 | §303–304、308、324、338、341–342 响应式、焦点与操作显隐 | 真实缩放、触屏及辅助技术 |

### §344 FC11 转写失败、取消及恢复

新增语音错误分类、上限反馈、紧凑录音操作及快捷键提示。模拟设备核对权限失败、迟到结果、录音超限、服务错误后释放与重试，Chrome 320/390px 隔离样例核对取消、错误和重试回填。详见实施计划 §344，仍待真实麦克风、浏览器权限及服务验证。

### §345 FC23 后台任务取消与身份

合成验证工具卡片和后台任务面板共享本次访问的开始时间冲突证据，拒绝已发现复用的编号。取消前读取失败支持手动重试，发送后丢失回执禁止重发。详见实施台账 §345。未解决 B09 所述后端缺少 chat_id 的首次归属问题，未操作真实任务。

### §394 主聊天与关联模块验收补充

以下为实施计划 §346–394 的补充证据，首表的整项结论维持不变。FC01–30 仍有 14 项待验证，FC31 按用户要求暂停。

| 范围 | 已复核 | 尚缺 |
| --- | --- | --- |
| FC02、03、05、07、11 | §355–356 技能重试与指令原文，§381 OMP 注册目录，§394 插件快捷键、组合输入与弹窗隔离 | 真实插件模式和技能切换、原生 IME、Safari、真实语音设备 |
| FC10、19、24 | §347–350、363、368–371、388、392 用户附件与正文分区、大小、预览失败、键盘恢复和内嵌媒体下载触发 | 原生拖放、下载落盘、触屏与系统缩放、复杂长富内容 |
| FC12、14、15、23 | §382–383 双模型恢复，§389–391 任务与审批冲突，§394 保存目标与版本验证 | 真实配置、审批、文件终端及任务，B08/B09 仍缺唯一对话标识 |
| FC16–18、20、26、27 | §357–358、374–377、384–387、393 核对计时、身份、跳转、分叉焦点、版本路由和混合执行状态 | 保留已登记的 B06 数据限制，混合异常流本轮为合成数据 |
| FC22 | §365、367、369、385、394 公开声明、展示回调失效、媒体插件和关联模块回归 | 真实安装产物与完整组合 |

FC06 的非空压缩与自动记忆仍需受控验证。§394 两批首轮覆盖 293 个文件，工作区 2 项断言修复后定向复验，不能据此判定 T08 全部通过。

### §401 同一工作区的联合回归索引

2026-12-15，main 与开发分支 HEAD 同为 3585145b，包含未提交的前端改动。以下入口相对于 console/src。测试列使用文件简称，完整路径及文件级用例数量见 artifacts/acceptance/conversation/401-verified.json。同一文件可服务多项功能，不能按行累加，也不能据此替代业务实测。各项验收状态仍以第 1 节和专项记录为准。

| 功能 | 主要实现入口 | 本次跑过的相关测试 |
| --- | --- | --- |
| FC01 Composer 指令提供器 | `features/conversation/hooks/useCommandTrigger.ts` | ChatNext、useCommandTrigger |
| FC02 指令提供器与模式控制 | `features/conversation/components/composer/slashTrigger.ts` | loopSlashSuggestions、loopStore、useCommandTrigger |
| FC03 技能建议提供器 | `features/conversation/hooks/useCommandTrigger.ts` | skill、useCommandTrigger、useSkills |
| FC04 插件建议 | `features/conversation/components/composer/slashTrigger.ts` | chatExtensions、useCommandTrigger |
| FC05 Composer 键盘策略 | `features/conversation/components/composer/ConversationComposer.tsx` | ConversationComposer、slashKeyboardUtils |
| FC06 指令分派与提交 | `pages/ChatNext/ActiveConversation.tsx` | ChatNext、submissionSettings |
| FC07 Editor | `features/conversation/transport/inputRecall.ts` | ConversationComposer、inputMessageRecall、inputRecall |
| FC08 Editor 内容扩展 | `features/conversation/components/composer/ConversationComposer.tsx` | ConversationComposer、RichFileReferenceInput |
| FC09 Editor 公开操作 | `plugins/hostSdk/composer.ts` | ConversationComposer、composer |
| FC10 AttachmentTray | `features/conversation/runtime/attachments.ts` | ConversationComposer、ConversationSettings、attachments |
| FC11 语音输入 | `features/conversation/runtime/speech.ts` | ConversationComposer、speech |
| FC12 ComposerToolbar | `features/conversation/components/composer/ConversationSettings.tsx` | BackendConversationSettings、ConversationAdvisor、ConversationModel、modelSettings |
| FC13 模式与请求准备 | `features/conversation/runtime/loop.ts` | ChatNext、loop、loopStore |
| FC14 审批与控制 | `features/conversation/runtime/approval.ts` | ApprovalContext、ConversationApprovals、approval |
| FC15 页级配套面板 | `features/conversation/components/ConversationWorkspace.tsx` | ConversationWorkspace、FilesWorkspace.pending-diff、TerminalView |
| FC16 路由与版本宿主 | `features/conversation-host/ConversationVersionHost.tsx` | ConversationRoute、ConversationVersionHost、prepareVersionSwitch、useConversationRoute |
| FC17 新版执行核心 | `features/conversation/runtime/execution.ts` | conversation、execution、steer、stream |
| FC18 历史服务与 Timeline | `features/conversation/runtime/historyWindow.ts` | ConversationNavigation、history、historyWindow、readingPosition |
| FC19 消息 renderer | `features/conversation/components/MessageContent.tsx` | ConversationFilePreview、ConversationMarkdown.failure、ExecutionViewer |
| FC20 消息操作 | `features/conversation/components/ConversationTimeline.tsx` | ConversationTimeline、copyHistory |
| FC21 指标与反馈 | `features/conversation/components/composer/ConversationUsage.tsx` | ChatNext、ConversationSettings |
| FC22 插件运行入口 | `plugins/registry/chatExtensions.ts` | ChatNext、chatExtensions、chatSubmit、install |
| FC23 后台任务展示 | `features/conversation/runtime/backgroundTasks.ts` | ConversationBackgroundTasks、backgroundTasks |
| FC24 新版布局 | `pages/ChatNext/ActiveConversation.tsx` | ChatNext、ConversationComposer、ConversationSettings |
| FC25 欢迎与页头 | `features/conversation/components/plugins/ConversationWelcome.tsx` | ChatNext、ConversationChrome |
| FC26 执行/工具摘要 | `features/conversation/domain/processGroups.ts` | ConversationTimeline、ExecutionViewer |
| FC27 消息操作栏 | `features/conversation/components/ConversationTimeline.tsx` | ConversationTimeline、chatExtensions |
| FC28 ComposerTrigger | `features/conversation/components/composer/triggers.ts` | ConversationComposer、fileTrigger、workspaceMention |
| FC29 引用胶囊 | `features/conversation/components/composer/editor/ReferenceNode.tsx` | ConversationComposer、ConversationFilePreview、RichFileReferenceInput |
| FC30 提交序列化 | `pages/Chat/fileReferenceFormatting.ts` | ChatNext、ConversationComposer、fileReferenceFormatting |

本次重新执行 293 个文件，4580 项通过。增加 67 个文件，888 项通过，另有 2 项 main 已声明的预期失败。日志和 JSON 汇总对 it.fails 的计数不同，本记录采用终端分项结果。涉及技能市场导入返回空任务 ID 和开始请求未完成时取消，未调整原有断言。主页面、输入区与技能管理的数据读取验证不等于执行过技能安装。

仍需实测的条件包括非空技能与插件模式、真实审批和后台任务、外部插件组合、真实多设备输入及缩放。真实环境中没有子智能体或收件箱轨迹可供验证，相关只读行为有组件测试覆盖。FC31 按用户要求暂停。

### FC22 补充验证，§445 PawApp 展示扩展

PawApp 与宿主共用控件展示、触发器、消息操作注册及注销。两个合成 PawApp 在 Chrome 验证覆盖恢复、草稿保留及卸载后移除候选。独立 SDK 类型验证和联合回归通过。OpenUI 源码与 Computer Use 产物的两项模拟组合用例再次通过，缺少 OpenUI 的实际 dist/index.js，仍保留真实安装组合验收项。

### §455 FC01–FC30 逐用例索引（2026-12-16）

本次基线为 main 3585145b0 与未提交的 feat/unified-conversation-ui 工作树。重跑 §453 的 127 个文件，并补入 §401 矩阵中未覆盖的 8 个文件。135 文件 2694 项全部通过，无跳过。执行前后 366 项文件摘要一致，覆盖本次比对的 326 个非 artifacts 变更文件。仅表示测试期间输入未变化，不等于完成人工代码评审。

工作区 artifacts/acceptance/conversation/455-fc.json 记录每项的实现入口、代表性测试文件和完整用例名、运行结果及对应台账。以下列出每项的代表性用例数量，跨项复用后共 208 个不同用例。原始结果见 455-joint.json 和 455-joint-suite.log，实际集合与摘要比对见 455-joint-verified.json。测试与已登记的真实或合成场景分开判断，原通过项维持原有范围及后端限制。

| 编号 | 本次核对 | 代表用例 | 实施台账 | 剩余验证 |
| --- | --- | ---: | --- | --- |
| FC01 | 外部后端命令和四个原生命令分派 | 5 | §197 | 沿用已通过结论 |
| FC02 | 模式目录、首行本地化、重名与请求参数 | 5 | §321–322、§381 | 真实插件模式目录及执行 |
| FC03 | 技能变更、跨智能体迟到结果和来源冲突 | 5 | §381、§433 | 非空技能目录的后端切换 |
| FC04 | 建议注册、注销、顺序及损坏标签回退 | 4 | §196、§453 | 沿用已通过结论 |
| FC05 | 召回、候选选择、空结果与退出 | 7 | §343、§453–454 | 真实输入法与快捷键组合 |
| FC06 | 按当前归属提交命令与并发阻止 | 7 | §197、§221 | 非空上下文压缩和自动记忆副作用 |
| FC07 | 换行边界、输入法合成和迟到召回 | 6 | §338–340、§343、§446 | 真实中文输入法和 Safari |
| FC08 | 长文本粘贴、附件选择与编辑器内容 | 6 | §184、§206、§233 | 沿用已通过结论 |
| FC09 | 受控输入、引用和过期调用 | 4 | §204、§446 | 沿用已通过结论 |
| FC10 | 附件限制、上传、恢复与模型能力 | 16 | §236–237、§317–320 | 操作系统拖放和设备文件选择 |
| FC11 | 语音回填、取消、权限等待与浏览器回退 | 7 | §344 | 真机麦克风、转写和浏览器权限 |
| FC12 | 模型选择、保存失败和 Advisor 覆盖 | 9 | §294–295、§434–436 | 真实 Advisor 双模型配置与持久保存 |
| FC13 | 模式传入请求及历史确认后消费 | 3 | §239 | 沿用已通过结论 |
| FC14 | 审批作用域、未知结果和插件决策 | 7 | §299、§445 | B08 真实审批归属与权限 |
| FC15 | 目录锁、终端与工作区引用 | 7 | §423、§429–430 | 真实文件及终端联动 |
| FC16 | 解析、创建、版本偏好与空闲门禁 | 10 | §208–216、§402、§437 | 沿用已通过结论 |
| FC17 | 创建、发送、追加、停止、重放与未决状态 | 12 | §209、§218–219、§452 | 沿用已通过结论 |
| FC18 | 历史分页、快照、用户目录与回到最新 | 10 | §220、§440–442 | 沿用已通过结论 |
| FC19 | 工具详情、富内容、附件与异常恢复 | 12 | §317–320、§447、§450–451 | 长复杂消息与真实桌面保存 |
| FC20 | 复制、分叉、时间和引用 | 6 | §259、§426、§432 | 沿用已通过结论 |
| FC21 | 用量、上下文、模型回退与限流 | 9 | §221、§223 | 沿用已通过结论 |
| FC22 | 插件提交、工具、控件及操作覆盖 | 10 | §337、§445–446、§453–454 | 安装版 OpenUI 与 Computer Use 的真实组合 |
| FC23 | 后台任务查询、取消、输出与切换门禁 | 6 | §345、§414 | B09 真实后台任务与权限 |
| FC24 | 宽度、焦点、工具栏和触屏操作 | 8 | §343、§449–450、§454 | 真实 200% 缩放、触屏、辅助技术 |
| FC25 | 欢迎入口、插件与加载失败状态 | 3 | §171 | 沿用已通过结论 |
| FC26 | 执行整轮折叠、手动展开与计时 | 13 | §183、§447、§451–452 | 沿用已通过结论 |
| FC27 | 显隐、插件覆盖、只读快照与分叉限制 | 10 | §142–143、§214、§240–241 | 沿用已通过结论 |
| FC28 | 触发匹配、异步失效及作用域 | 9 | §205、§454 | 沿用已通过结论 |
| FC29 | 胶囊操作、选区、预览和撤销 | 8 | §206、§429 | 沿用已通过结论 |
| FC30 | 文件路径、引用解析与插入 | 12 | §184 | 沿用已通过结论 |

当前矩阵 16 项通过，14 项仍待验证。FC31 按用户要求暂停，未计入上述 30 项。真实恢复、只读轨迹、版本切换、工作区评审和首次默认新版另按 T08 执行。

### §456 FC03 强制刷新与进入会话

补充 §455 后的验证。技能页强制刷新尚未返回时进入主聊天，新版快捷指令可以先用内置和模式来源，技能等待同一智能体的刷新。桌面、390px 暗色浏览器使用合成接口验证过滤及键盘选中，原版、新版和技能管理相关定向测试见实施台账 §456。未修改真实技能目录，FC03 仍待实测。

### §462 历史、工具卡片和输入区回归更新

artifacts/acceptance/conversation/462-fc.json 保留 §455 的 208 个用例，补入 §456–461 的 34 个用例。以 462-joint.json 中的测试文件和从零开始的 assertionResults 下标区分参数化同名用例。覆盖技能刷新期间进入聊天、末页提示、工具失败和耗时、第三方历史证据不足、旧卡片状态、迟到召回与长文本选区，以及自动折行键盘导航。多项功能可共用一个用例。

462-combined.json 列出 272 个实际运行文件。自动化通过不改变真实环境门槛，保留 16 项通过、14 项待验证，FC31 按用户要求继续暂停。

### §503 联合回归索引

artifacts/acceptance/conversation/503-fc.json 中每条 assertions 是同目录 503-joint.json 对应文件 assertionResults 的零起始下标。346 条关联对应 283 项不同用例。已按实际结果复核全部索引。较 §482 补入审批、终端恢复、任务归属、表格选区、附件、语音、插件触发器、模型焦点、重连停止与创建路由的回归证据。仍为 16 项通过、14 项待验证，FC31 继续暂停。

### §532 联合回归索引

artifacts/acceptance/conversation/532-joint.json 记录 353 文件 5516 项通过。532-fc.json 以文件和零起始 assertionResults 下标关联每个用例，已逐个回读完整标题和结果。新增关联包括旧别名重新解析、只读目标校验、输入图片焦点、流式复制、长工具内容、插件异常隔离、历史回执、多附件排序、触屏切换及工具状态查询失败恢复。383 条关联共覆盖 310 个不同用例。真实验收门槛保持不变，FC01–30 仍为 16 项通过、14 项待验，FC31 暂停。

### §576 联合回归索引

artifacts/acceptance/conversation/576-joint.json 中 354 个文件、5635 项通过，无跳过。576-fc.json 记录 504 条关联，按文件与零起始 assertionResults 下标回读 419 个不同用例，逐项核对完整标题和结果。新增覆盖引用输入法、插件卸载、拖放取消、模型确认、分叉恢复、文件工作区、终端能力、SDK 多执行门禁等。关联不替代真实业务及设备验收。FC02、03、05、06、07、10、11、12、14、15、19、22、23、24 仍有缺口。原版两个文件最终格式修正后，576-final.log 相关四文件 359 项通过。

§632 补充验收。FC18 模拟两页上翻通过桌面和窄屏位置检查。消息发送 400 后可手动重发，但点击重发再次失败时编辑器失焦。503 恢复连接未携带原文。真实跨页、重发成功和焦点问题仍待验，维持原矩阵状态。

FC18 §633 已补真实跨页。六轮对话刷新后从五轮加载至六轮，三个视口锚点位移均小于 0.04px，回底位置正确。发送失败恢复仍见 §632。

§641 遇到重复三元组时拒绝访问，两个记录顺序均已复验。历史、发送、重连和停止返回 409 CHAT_IDENTITY_CONFLICT。未对历史记录做拆分或合并。

§640 特殊重复记录未通过独立历史验证。临时库中两个 chatId 的三元组完全相同时共享消息，记录排序影响运行会话查找。正常创建复用已有记录。

§639 两版真实历史隔离通过。测试对话共享 sessionId 和 console 频道，userId 与 chatId 不同。验证了侧栏往返、刷新和快速切换后的最终内容。

§638 原版执行中、新版发送在途均拒绝切换。模拟未知状态后显式确认仍需重新核对空闲。真实共享 sessionId 的两个 chatId 在新版切换时只显示各自合成历史，未验证真实非空历史。

§637 新版在浏览器主动中止请求后接回真实执行流，644 未重复发送。执行中拒绝切回原版，空闲双向切换与刷新记忆通过。真实网络中断未验。

§634 内置发送按钮在模拟 400 后保留草稿和焦点，桌面主动移焦后未被迟到响应抢回。§635 模拟故障后真实重发和恢复成功，无重复。§636 修复恢复后失焦，模拟 503 和断流复验通过，真实断网仍未验。
