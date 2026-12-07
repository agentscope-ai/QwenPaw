# QwenPaw Web 控制台与桌面端通过 SSH 连接远程智能体

基线为 `upstream/main` 的 `09b2bb76bd53cd8c6cd7172c1d195d2a7b7f3666`。本次在本机或个人自托管 QwenPaw 的 Web 控制台实施并验收。桌面端与 Web 共用控制台和后端。用户可以把另一台机器上已有的智能体加到当前列表，与本地智能体一起切换。

SSH 始终从提供当前控制台 API 的 QwenPaw 服务发起，使用运行该服务的操作系统账号及其 SSH 环境。在笔记本上打开本机控制台，连接就从笔记本发起；用同一浏览器访问服务器 A 上的自托管控制台，连接则从 A 发起。连接弹窗应标明发起位置。所选连接的持久记录归属当前 QwenPaw 实例及有权限使用该功能的用户。托管平台与共享多用户服务的 SSH 身份委托不在首版范围内。

## 从添加到日常使用

1. 打开「智能体管理」。在右上角现有的「创建智能体」旁新增「连接远程智能体」。点击后选择或输入 SSH 主机，可修改远端 QwenPaw 的回环服务端口，默认 `8088`。
2. 当前 QwenPaw 后端建立 SSH 隧道并检查远端服务。远端启用了登录时，单独登录这台 QwenPaw。加载远端智能体列表，默认全部未勾选。用户可以一次勾选多个，重复添加同一个智能体只保留一个入口。
3. 已添加的智能体出现在管理页和左侧现有的智能体选择器中。名称旁标注来源，例如「代码审查 · devbox」。下次使用时直接选择智能体；同一服务上的其他智能体继续留在远端。
4. 选择远程智能体后，可继续它已有的会话或开始新对话。在该对话中发送消息、接收流式回复、停止生成、上传和查看附件。会话记录与上传文件由远端 QwenPaw 保存，从远端原有控制台也能看到。切换回本地智能体即可继续本地工作。
5. 管理页为远程条目提供「移除连接」。这会清除当前实例保存的该条目，远端智能体、会话和文件继续保留。同一主机上已添加的其他智能体仍可使用。SSH 中断时保留条目，提供重连，恢复后按远端状态刷新会话。

首次使用前，运行当前 QwenPaw 的系统账号应已信任目标主机的 SSH 主机密钥，并能用密钥或 SSH agent 免交互登录。SSH 使用自定义端口时，可在该账号的 SSH 主机别名中配置 `Port`。弹窗中的端口填写远端 QwenPaw 的监听端口。

首版连接已有服务，模型、技能和智能体配置继续在远端管理。远端服务未启动时提示检查服务及端口。自动安装、启动和升级远端 QwenPaw 属于后续范围。

## 实现路径

| 改动位置 | 实施要求 |
| --- | --- |
| [QwenPaw 服务](../src/qwenpaw/app) | Python 后端管理系统 OpenSSH 连接，支持服务账号已有的主机别名、密钥和 SSH agent，沿用主机密钥验证。隧道监听和远端转发目标均限回环地址。同一服务内的多个条目可复用连接，随拥有该隧道的服务退出回收进程。后端负责授权连接、列举、转发和移除操作，并验证请求来源。桌面沿用同一后端实现。 |
| [智能体管理](../console/src/pages/Settings/Agents/index.tsx)和[选择器](../console/src/components/AgentSelector/index.tsx) | 共用控制台根据后端能力与访问权限显示入口。保存所选条目的来源、远端智能体 ID 和显示名称。刷新本地列表或远端暂时不可达时保留这些条目。管理卡片提供移除连接操作，仅本地条目沿用现有的本地编辑和删除操作。 |
| [助手状态](../console/src/stores/agentStore.ts)和[会话入口](../console/src/pages/Chat/sessionApi/index.ts) | 以稳定的服务标识和原始智能体 ID 共同标识助手。把来源带入会话导航、历史、草稿和最近会话恢复，兼容已有本地记录及链接。临时隧道端口不能作为持久标识。 |
| [请求配置](../console/src/api/config.ts)、[请求处理](../console/src/api/request.ts)和[聊天接口](../console/src/api/modules/chat.ts) | 请求在发起时绑定具体服务与智能体，经当前 QwenPaw 后端的受限转发入口访问远端，向目标服务发送其原始 `X-Agent-Id`。流式响应、取消、会话解析和附件预览均须携带同一来源。远端登录过期只影响该服务，本地设置和登录继续使用本地后端。 |

远端沿用现有的[智能体列表接口](../console/src/api/modules/agents.ts)和[按工作区创建的会话管理器](../src/qwenpaw/app/workspace/service_factories.py)。首轮以两个同版本实例验证这条路径。遇到不兼容接口时，向用户说明远端版本或能力要求。先验证浏览器经当前后端到远端的流式传输和鉴权。远端登录凭据按服务隔离，避免写入 URL、日志或智能体列表。SSH 私钥留在发起连接的服务主机上。转发入口只接受已登记的服务和首版所需操作。

## 验收与交接

准备两个数据目录独立的实例。在浏览器中打开第一个实例的控制台，让它通过真实 SSH 连接第二个实例。两端各有一个 ID 为 `default` 的智能体，使用可区分的既有会话，远端另建一个不勾选的智能体。记录客户端、服务端提交及测试平台。

| 场景 | 通过条件 |
| --- | --- |
| 选择性添加 | 只添加选中的智能体，重复操作无重复条目。刷新浏览器、重启当前服务后来源和选择仍有效，重新打开即可使用。 |
| 访问范围 | 未获权限的调用者不能直接调用 API 建立隧道或转发请求。测试覆盖非可信网页来源，以及只有转发头声称来自本机的请求。 |
| 数据归属 | 新建远端会话并发送唯一标记和附件。远端原有控制台可以读到消息和附件，本地实例中没有该会话。远端已有会话也可继续。 |
| 流式回复与切换 | 在远端生成期间切回本地，本地会话不出现远端内容。返回远端并停止生成，停止指令作用在原会话。 |
| 隔离与恢复 | 两端同名同 ID 时，历史、草稿、最近会话和附件预览均归属正确。远端登录过期、SSH 断开或端口不可达时可辨认原因；本地仍可聊天。重连后可以继续远端会话，发送状态不确定时不自动重发。 |
| 移除 | 本机条目消失，远端原有控制台仍可访问该智能体及其数据。同一主机上另一个已连接条目仍可使用。 |

本次以真实浏览器、两个独立 QwenPaw 实例和 SSH 隧道完成上述验收即可交付。用远端实例自己的 Web 控制台确认对话和附件可见。交接记录实际命令、验收结果与所用环境，验证范围为 Web。

## Web 验收记录（2026-12-07，首轮）

浏览器打开实例 A 的 Web 控制台，使用独立测试密钥通过 OpenSSH 连接到实例 B。两个实例分别配置本地模拟模型，均有名为 `default` 的智能体。本轮运行在 Alibaba Cloud Linux 3、OpenSSH 8.0p1、Python 3.11 与 Chrome 上。

| 操作 | 观察结果 |
| --- | --- |
| 添加与重启 | B 的三个智能体默认均未选中。选择两个后，重复添加仍只有两个条目。刷新浏览器、重启 A 后仍可访问已添加条目。 |
| 流式回复与停止 | B 开始缓慢生成后切到 A 本地助手。本地页面保持自己的内容。返回远端会话后点击停止，B 收到携带原会话 ID 的停止请求，60 个预定输出片段在第 55 个停止。 |
| 登出与重连 | B 的登录过期后，A 的会话保持登录。重新登录 B 后恢复访问。SSH 中断、SSH 服务停止、远端 QwenPaw 停止分别显示对应的状态，A 的本地聊天仍可用。 |
| 移除与清理 | 移除其中一个条目后，对它的转发返回 403，另一个条目仍返回 200，B 上三个智能体都保留。移除最后一个条目回收转发和远端登录凭据。 |

## Web 验收记录（2026-12-07，第二轮）

本轮核对前端会话与路由、远端条目元数据、断连提示，以及 B 自己的控制台。两轮均基于 `f100e5b11` 的功能分支，在开发模式运行。

### 环境

同一台 Linux 主机（8 核、15 GB）上的两个隔离实例，数据和密钥目录分别独立：

| 角色 | 地址 | 说明 |
| --- | --- | --- |
| A（当前控制台） | `127.0.0.1:18500`，Vite `127.0.0.1:18573` 代理 `/api` | 未开登录；`QWENPAW_SSH_COMMAND` 指向测试用 `ssh -F <rtest>/ssh/ssh_config` |
| B（远端） | `127.0.0.1:18501`，验收时另起 Vite `127.0.0.1:18574` | 开启登录；只经 SSH 隧道被 A 访问 |
| SSH | 测试用 `sshd -f <rtest>/ssh/sshd_config`，端口 22622 | 仅公钥、`PermitOpen` 限 B 的回环端口，严格主机密钥校验 |
| 模型 | 两个本地 mock（`LOCAL-LLM` / `REMOTE-LLM`），回显用户文本 | 用于区分回复来自哪一端 |

`<rtest>` 为首轮验收留下的临时目录；本轮沿用其中的数据、密钥和脚本。登录凭据只存在于启动脚本的环境变量和 B 的数据目录中，不写入本文。

```bash
# 启动（每条命令在仓库根目录执行）
/usr/sbin/sshd -f <rtest>/ssh/sshd_config -E <rtest>/ssh/sshd.log
bash <rtest>/bin/start.sh                     # 两个 mock 模型 + A + B
cd console && node --max-old-space-size=2048 node_modules/vite/bin/vite.js \
  --config <rtest>/bin/vite.rtest.config.ts   # A 的控制台
# B 原生控制台核对时停掉上面的 Vite，再起指向 B 的那份
cd console && node --max-old-space-size=2048 node_modules/vite/bin/vite.js \
  --config <rtest>/bin/vite.rtest-b.config.ts
# 后端单测、前端相关用例（串行）
.venv/bin/python -m pytest tests/unit/remote_agents -q
cd console && node --max-old-space-size=4096 node_modules/vitest/vitest.mjs run \
  src/pages/Chat src/components/SessionListPollingController src/stores src/hooks \
  src/layouts src/pages/Settings/Agents src/components/AgentSelector src/utils \
  src/api src/features/remote-agents src/features/project-directory --maxWorkers=1
```

### 结果

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 远端元数据 | 通过 | 重连后 A 的 `GET /api/remote-agents` 返回该条目的 `backend`、`backend_status`、`backend_capabilities`、`description`，来自 B 的列表，不由浏览器提交。Codex 等非 QwenPaw 后端由单测 `test_added_agents_keep_the_remote_backend` 覆盖；B 上没有可安全调用的 Codex 智能体，浏览器中未验。 |
| 发送时的原始 ID | 通过 | 在远端新会话发送 `P2-REMOTE-MARK-8806`：请求走 `/api/remote-agents/services/devbox-18501/proxy/console/chat`，`X-Agent-Id: default`，`request_context` 为 `{"user_id","channel","agent_id":"default"}`，不含本机审批级别和项目目录。代理层另行剔除 `session_project_dir(s)` 并改写 `agent_id`（单测覆盖）。 |
| 链接记录来源 | 通过 | 远端会话地址为 `/chat/<id>?agent=remote%3Adevbox-18501%3Adefault`；刷新后仍是同一远端会话与选择。侧边栏切换会话、新会话首条消息后的地址都带该参数；会话搜索面板同样改用该构造，未在浏览器中点验。 |
| 旧本地链接 | 通过 | 远端被选中时直接打开 `/chat/b7db3c69-…`（A 本地会话）：在 A 解析，自动切回本地 `Default`，显示 `LOCAL-SEED`。修改前此场景发往 B 并显示“会话不可用”。 |
| 返回 | 通过 | 从上一步执行浏览器返回，回到带 `?agent=` 的远端会话，选择器同步为 `Default · devbox`。 |
| 草稿隔离 | 通过 | 本地新会话草稿 `LOCAL-DRAFT-1`、远端新会话草稿 `REMOTE-DRAFT-2`，来回切换各自恢复；存储键分别以 `default` 和 `remote:devbox-18501:default` 区分。 |
| 最近会话 | 与本地一致 | 选择器手动切换与离开再回到 `/chat` 都进入空白新会话，本地智能体行为相同（现有设计）；每个来源的最近会话 ID 分别记录。 |
| 本机能力不误用 | 通过 | 选中远端后不再请求本机的 `/loops`、`/workspace/running-config`、`/skills`、`/coding-mode`、`/workspace/project-directory(/dirs)`、`/loops/status`、`/tool-calls/*`、本机模型信息；模型、循环模式、项目目录、审批、终端和文件入口隐藏。 |
| 阻塞状态 | 通过 | 停掉测试 sshd 并结束隧道后，打开远端会话或发送 `OFFLINE-TRY-3308`：聊天页显示“Remote QwenPaw on devbox:18501 is unavailable… SSH server is unreachable.”和“Reconnect”；输入内容留在输入框，未自动重发。阻塞期间 10 秒内对远端零请求（活动运行同步与会话列表轮询暂停）。恢复 sshd 后点“Reconnect”，会话重新加载。 |
| 数据归属（B 原生控制台） | 通过 | 用 B 自身登录打开 `127.0.0.1:18574`：侧栏含 `P2-REMOTE-MARK-9154`、`P2-REMOTE-MARK-8806`、`WEB-REMOTE-MARK-4419` 等会话；`/chat/c00e0a36-…` 显示消息和附件 `p2-attach-6142.txt`，用 B 的令牌读取附件预览得到 `attachment marker P2-ATTACH-6142`。附件文件位于 B 的 `workspaces/default/media/`。 |
| A 不含远端数据 | 通过 | A 的数据目录与日志中无上述标记；A 的 `GET /api/chats`（`default`、`QwenPaw_QA_Agent_0.2`）只有 `LOCAL-SEED`；A 的 `/api/chats/resolve?chat_id=c00e0a36-…` 返回 404。 |
| 同 agent ID 与同 chat ID | 第二轮单测通过，最终复验已在浏览器通过 | 本轮在两个 `default` 助手之间核对历史、草稿和链接。`ChatRouteGate` 与 `sessionRoute` 用例覆盖同一会话 ID，双实例浏览器结果见下文。 |

### 自动化测试

- `pytest tests/unit/remote_agents`：43 通过。
- 上述 Vitest 目录串行全跑：265 个文件中 2 个失败（12 项）。原因是新代码对测试中被 mock 的 store 调用 `getState()`，以及被 mock 成非字符串的 `selectedAgent`，已修正。修正后重跑受影响子集：99 个文件、1454 项全部通过。
- `tsc -p tsconfig.app.json --noEmit` 无错误。改动文件的 ESLint 错误均为既有测试文件中的 `any`，新代码无新增错误。

### 未覆盖

- 本轮未复验：生成中切换与停止、移除连接、远端登录过期。
- 远端 Codex 智能体的真实对话，未在浏览器中验证。
- 远端会话的后台工具输出（`/tool-calls`）和循环模式不转发，远端会话中不显示；属于首版之外。
- 上传大小上限沿用本机设置提示，远端仍按自己的上限校验。

## Web 最终复验（2026-12-07）

在上述 A、B 数据目录的独立副本中，将 A 的本地会话 ID 设为 B 现有会话的 ID，保留各自原有的消息。两端的助手 ID 同为 `default`，会话 ID 同为 `c00e0a36-66b3-4f30-b91f-62f9c317c03f`。两端运行同一份待交付代码，A 通过测试用 OpenSSH 隧道访问 B。

| 操作 | 核对结果 |
| --- | --- |
| 在 A 的同一个浏览器标签页打开两条会话链接 | 带 `?agent=remote%3Adevbox-18501%3Adefault` 的链接显示 `Default · devbox`、消息 `P2-REMOTE-MARK-9154` 和附件 `p2-attach-6142.txt`。打开相同路径的无参数旧链接后，显示本地会话 `LOCAL-SAME-ID` 和原消息 `LOCAL-SEED hello`。 |
| 上传并读取新附件 | 通过 A 的远端上传入口发送 450,560 字节。经 A 转发和直接登录 B 读取的内容均与原文件逐字节一致；文件位于 B 的数据目录，A 的数据目录中没有这份文件。 |
| 在 A 移除连接后从 B 查询 | A 已拒绝通过该条目访问会话。B 自己的会话解析接口仍返回原来的远端记录。 |

自动化检查在与 A、B 分开的测试环境运行。

- 仓库根目录运行 `.venv/bin/python -m pytest tests/unit/remote_agents tests/unit/app/auth tests/unit/routers/test_terminal_router.py -q`，163 项通过。
- 在 `console/` 按第二轮列出的范围串行运行 Vitest，3,522 项中 3,521 项通过。唯一失败的断言涉及远端助手的 `enabled` 字段，长任务启动时该处仍在修改。源文件定稿后运行 `node node_modules/vitest/vitest.mjs run src/stores/agentStore.test.ts src/pages/Settings/Agents/components/RemoteAgentConnectModal.test.tsx --maxWorkers=1`，两个文件共 24 项全部通过，包括禁用状态和关闭连接弹窗的回归用例。未再次重复整组前端测试。
- 在 `console/` 运行 `node --max-old-space-size=2500 node_modules/typescript/bin/tsc -p tsconfig.app.json --noEmit`，类型检查通过。
