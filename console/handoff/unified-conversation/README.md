# QwenPaw 统一对话前端交接

**2026-12-16 · 已恢复开发 · T08 未通过 · 首次访问仍走原版。**

恢复工作参照 [§629 工具文件预览复验](2026-12-10-unified-conversation-implementation-plan.md#L6859) 与 [恢复执行清单](NEXT.md)。§623 的真实工具文件焦点返回已通过，两版均保存了本机截图。之后继续验新版主聊天的完整性与视觉。首屏性能 FC31 单独暂停，侧栏独立重写暂缓。

## 工作区与文档

交接时分支为 `feat/unified-conversation-ui`，HEAD 与本地 main 同为 `3585145b0d047d50e2d23c985c94d006fc5ae86f`。**实现当时都在工作树中，仅检出这个提交拿不到新版。** 整理文档前，136 个已跟踪文件发生变化，另有 227 个未跟踪的 console 文件。该数量用于提醒遗漏风险，接手时以实际提交和工作树为准。

| 需要回答的问题                       | 入口                                                                                                                                |
| ------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| 为什么改，身份和状态由谁掌管         | [架构方案 v2.4](2026-12-10-unified-conversation-architecture-design.md)，重点看 §6–9、§11、§14 及 B01–B15                           |
| main 有哪些功能必须保留              | [FC01–FC31 行为矩阵](2026-12-10-main-chat-feature-parity.md)，含快捷指令、测试入口和证据                                            |
| 每个阶段做过什么，失败过什么         | [实施计划及历史台账](2026-12-10-unified-conversation-implementation-plan.md)，开头是收口门槛，§3–11 是 T00–T08，§615 是六项横向核查 |
| 接下来怎么验证，什么条件下能改默认版 | [NEXT.md](NEXT.md)                                                                                                                  |
| 视觉与组件规范                       | [仓库 design.md](../../../design.md)                                                                                                |

以上是仓库内交接副本。历史台账按编号检索，例如搜索 `## 619.`。早期试验可能已撤回，以后续明确裁决和当前代码为准。设计原稿的授权语句已补充阶段说明，台账补入暂停记录。本地 UUID 和已识别的特定会话、智能体标识用一致的 `LOCAL-ID-…` 代号替换。历史日志名、临时目录和样例均为来源索引，不能当作新环境已有的文件或可用身份。后续在仓库副本续记，无需访问原作者的本机文档目录。

## 目标与核心决策

旧版依赖 `@agentscope-ai/chat` 的会话模型。QwenPaw 的 `chat.id` 唯一，`sessionId` 可重复。把两者互换会使切换、提交、恢复和消息归属不得不反复做补偿判断。本期保留可回退的原版，新版由 QwenPaw 统一管理会话定位、消息、提交与执行观察。实际执行与持久历史仍以后端为准。

- 先解析路由并确认所属智能体和持久 chatId。草稿没有持久身份，创建后再绑定。异步响应必须属于当前访问。历史与实时消息只按可靠身份收敛，不能按文本相似度去重。
- 发送入口复用提交准入、身份快照、参数准备、派发和结算。追加指令锁定已知 Turn，目标改变时保留用户输入。结果不明先核对，不自动重发。
- 两版互斥挂载。双向仅空闲可切，检查后端状态及本地提交、停止、恢复等在途动作。状态不明时按门禁提供核对和适用的退出路径。切换不主动停止执行，不传递消息、草稿、附件、上传或未决提交。目标版本独立读历史。
- [版本偏好](../../src/features/conversation-host/versionChoice.ts) 的键为 `qwenpaw_conversation_version`。当前无偏好时为 `legacy`。空闲时从页面切换即可体验新版，刷新沿用选择。最终目标为首次默认 `next`，保留手动回切和已保存的偏好。
- 插件可增删替换展示、操作、输入触发器及临时转换，包括发送、停止和模型控件。宿主持有提交、停止、配置与权限。只读查看器只接收查询能力。暂不做插件持久消息改写、完整收件箱、侧边聊天、皮肤管理器或跨版本交接。

## 实现地图与阶段状态

| 阶段           | 已落地的入口                                                                                                                                                                                                                                                                            | 仍需注意                                                                      |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| T00 基线       | v2.4、功能矩阵、后端限制登记                                                                                                                                                                                                                                                            | 基线固定，若 main 前进先查新增行为                                            |
| T01 模型和读取 | [domain](../../src/features/conversation/domain)、[runtime](../../src/features/conversation/runtime) 的 historyWindow、liveProjection、conversation                                                                                                                                     | 会话身份、窗口拼接、迟到数据、滚动锚点                                        |
| T02 展示与只读 | [ExecutionViewer](../../src/features/conversation/components/ExecutionViewer.tsx)、[ReadOnlyConversationViewer](../../src/features/conversation/components/ReadOnlyConversationViewer.tsx)、[InboxExecutionViewer](../../src/features/conversation/components/InboxExecutionViewer.tsx) | 子智能体已有样例，真实收件箱轨迹仍缺数据                                      |
| T03 提交与恢复 | [activation](../../src/features/conversation/runtime/activation.ts)、[execution](../../src/features/conversation/runtime/execution.ts)、[transport](../../src/features/conversation/transport)                                                                                          | 准入复核、断线恢复、停止归属。Steer 修复见 §616–617                           |
| T04 输入       | [Composer](../../src/features/conversation/components/composer/ConversationComposer.tsx)                                                                                                                                                                                                | 保留 /、@、引用胶囊、输入召回、附件、语音、模型及模式选择。真实设备和配置待验 |
| T05 主聊天     | [ChatNext](../../src/pages/ChatNext)、[ActiveConversation](../../src/pages/ChatNext/ActiveConversation.tsx)                                                                                                                                                                             | 对照主路径和实际页面，工具详情续记见 §624；整页验收未完成                     |
| T06 版本宿主   | [conversation-host](../../src/features/conversation-host)                                                                                                                                                                                                                               | 仅管理偏好、门禁和挂载。保留原版 [Chat](../../src/pages/Chat) 和 SDK          |
| T07 插件与主题 | [hostSdk](../../src/plugins/hostSdk)、[插件注册](../../src/plugins/registry)、[共享工具卡](../../src/components/Chat/ToolCards)                                                                                                                                                         | 展示替换已有测试，真实插件组合和 SDK 完全独立仍待证实                         |
| T08 综合验收   | [执行清单](NEXT.md)、台账 §602、§615–623                                                                                                                                                                                                                                                | 保持开放，不能按测试总数认定交付                                              |

## 最近确认的视觉规则

阅读、输入、发送和停止优先。沿用暖中性色、语义色和现有 token，低频设置按需展开。按 §610–614、§618–619 核对真实页面。

1. 同轮中间说明、思考和工具归到一次总折叠，最终回答留在外面。只有一个工具也保留总折叠，内部不套重复分组，不在悬停时加回子箭头。保留详情、管理和插件操作。可靠耗时显示在摘要，单纯文本不显示耗时。
2. 用户多模态文件与正文分开。媒体播放器避免重复文件链接和下载入口，同时保留必要的失败回退。时间与复制、分叉采用相同显隐时机，键盘与触屏均要可达。
3. 输入区和模型选择要支持长名称、窄屏、插件隐藏与替换。模型配置和保存状态不能因控件卸载而丢失。视觉验收需要实际渲染，合成数据须注明。

## 提交前核对

本次整理没有暂存、提交、推送或修改开发状态。交付者应检查 `git status --short --untracked-files=all` 和 `git diff --stat main`，后者不显示未跟踪文件。尤其核对 ChatNext、features/conversation、conversation-host、新增测试、package.json 与 lockfile、本文档目录，以及 [插件前端声明和说明](../../../src/qwenpaw/plugins/frontend)。该目录的变更为 README 和两个 .d.ts，未改 Python 后端。

不要把整个 `artifacts/acceptance/conversation/` 随代码提交。里面有临时探针、日志与本地业务样本。若需附证据，单独审查脱敏。禁止未经授权提交、推送、构建、启动新服务或改后端。原版新增接入点须单独确认。
