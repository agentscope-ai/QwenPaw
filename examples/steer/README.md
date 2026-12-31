# Steer 离线示例

在仓库根目录用已装好项目依赖的 Python 环境运行。

```sh
python examples/steer/run.py market
python examples/steer/run.py all
python examples/steer/run.py all --compare 6528d6f3d --trace /tmp/steer.json
```

[入口](run.py)为每个版本创建临时工作区。可选的 `--compare` 用 `git archive` 读取本机可信提交的源码，不切换分支。`--trace` 保存运行步骤、聊天文字、工具结果和格式化前后的消息。

[测试宿主](host.py)在进程内调用 Console 和工具接口。行情由[示例插件](demo-feed/feed.py)生成，[脚本](roles.py)按收到的上下文和工具结果选择下一步。无需启动服务或接入模型。示例验证投递和执行，无法评价真实模型的理解能力。

## 沿着一条消息看

`market` 在同一个聊天订阅两个标的。插件声明 `market.news` 默认采用 `follow_up`。用户希望先记录 TSLA，助手为这条订阅选 `inject`。

1. TSLA 更新到达。会话等待下一次推理，用户没有看到新气泡。
2. BABA 订单到达。原助手继续一轮，同时看见两份带来源的资料。
3. 助手使用两条消息自带的订阅 ID，在同一步退订 BABA 并把 TSLA 的模式改成 `follow_up`。TSLA 沿用原监听。
4. 用户收到 BABA 分析。退订影响未来事件，稍后追问时仍能回顾两条消息。

## 委派中追问和改稿

```sh
python examples/steer/run.py ppt --compare 6528d6f3d --trace /tmp/ppt.json
```

两版使用同样三条用户消息。脚本控制同事的工作节奏，真实工具负责传话、等待和保存文件。[示例工具](demo-office/office.py)写入并读回分页 Markdown 幻灯片。示例不生成 PowerPoint 文件，BABA 报价为虚构数据。

1. 用户要求并行制作 PPT 和查询股价。主助手调用 `wait_agent([slides_id, quote_id])` 等两份结果。
2. 用户在原会话追问进度。Console 的 `steer` 中断本次等待。主助手调用 `send_message(slides_id, question, mode="steer", wait=True)`，只等制稿任务的下一条消息或完成结果。制稿同事读回两页初稿，向 `parent` 发送 `inject`。工具返回 `Message received.`，进度作为带来源的消息进入同一步上下文。主助手先答复进度。
3. 用户要求改成英文 10 页。主助手向原任务发 `steer`，再次等待两个任务。脚本确认报价已完成、制稿仍在运行，再放行改稿。主助手收齐后只答复一次。示例核对任务 ID、领取记录及文件内容。`contexts.ppt.control.deck` 保留实际读回的终稿。

在 v2，用户的追问等到 `wait_agent_tasks` 返回才被处理。本例指定首次等待 3 秒，直接使用返回的运行状态。主助手没有给执行中任务发 `steer` 的工具，脚本选择取消旧稿任务，重新委派英文版。报价任务继续运行。此处比较两种可行的工具调用流程，不代表真实模型必然选择这些步骤。

将命令中的 `ppt` 换成以下名称可单独验证不同顺序和中断。使用 `--compare` 时，v2 运行常规 `ppt`。

- `ppt-quote-first` 在进度询问期间让报价先完成，再允许制稿同事回信。主助手等到制稿进度才回答。用户紧接着发改稿要求。定向等待不会领取报价。若用户较晚再发消息，空闲期间未领取的报价仍可触发默认汇报。
- `ppt-reject` 使用不存在的任务 ID。发送失败，主助手直接看到错误。
- `ppt-complete` 制稿同事直接交付中文稿，主助手从工具拿到完成摘要。
- `ppt-steer` 用户再次补充消息，要求停止等待。主助手读到中断标记和新要求，两项任务继续。
- `ppt-stop` 用户停止主回合。脚本记录两项任务的运行状态和实际执行情况。

后四个场景记录到进度询问结束，随后取消仍在运行的示例任务，回收临时工作区。

## 其他场景

- `incident` 只接收支付服务变红的事件。重复发布同一事件只得到一次答复。
- `background` 通过 `submit_to_agent` 交给同事统计构建日志。主会话结束本轮后仍能收到默认完成汇报，无需手动订阅。
- `release` 并行委派 R42 测试和文档检查。用户只提一次要求。主助手在同一步提交两项工作，调用 `wait_agent(task_ids)`。两名同事在主助手开始等待后用 `send_message("parent", …)` 传回开工进度。两条消息都用默认的 `inject`。测试先完成，文档随后完成。主助手收齐结果再推理一次，给出发布结论。

[场景与断言](cases.py)同时覆盖原会话历史、通知和监听回收。对照 v2 时，外部消息使用原有的 `inject`，由用户追问触发处理。委派沿用该版本的回报路径。v2 的发布示例在主回合结束后放行两名同事，验证其默认汇报。两版的等待策略不同。

## 在等待中操作

```sh
python examples/steer/run.py release --trace /tmp/release.json
python examples/steer/run.py release-steer --trace /tmp/steer.json
python examples/steer/run.py release-stop --trace /tmp/stop.json
python examples/steer/run.py release-timeout --trace /tmp/timeout.json
```

`all` 包含上面的五个常规场景。以下三个变体验证用户干预和短等待，可单独运行。使用 `--compare` 时，对照组为 v2 的常规 `release`。

- `release-steer` 在测试完成、文档仍在运行时，向当前 Run 发送 Console `steer`。用户要求先说文档问题。主助手收到等待中断标记和任务快照，在下一次推理读到用户更正，只继续等待文档，最后按新顺序回答。
- `release-stop` 在两项任务都已开工时调用 Console Stop。脚本在主回合停止后读取两项任务的状态，同时检查它们的执行仍在继续。记录截至这个时刻，随后回收临时工作区。
- `release-timeout` 显式传入 `timeout=1`。脚本等测试完成后才进入计时，保证超时快照包含测试结果和文档运行状态。第二次只等文档。1 秒是本例指定的时限。

脚本通过等待入口和任务完成信号安排顺序。控制操作经过进程内 Console 接口，命中正在等待的 Run。等待、队列、任务状态和工具回执均取自运行时。

## 对照用户记录和模型输入

```sh
python examples/steer/run.py market --trace /tmp/market.json
```

每个版本的 `contexts.market` 提供同一聊天的几种视图。其他场景用各自名称。

- `transcript` 是 Console 保存的完整对话文字，排除工具卡片。`chat` 截到最后一次答复之前，Stop 示例截到用户停止时。`control` 保存用户更正或停止的回执。更正示例的 `control.settled` 是从 Console 再次查询到的已应用回执，停止示例的 `control.tasks` 记录停止后的任务状态。
- `steps` 按脚本收到请求的顺序记录主助手和同事。每步的 `context` 是 SDK 消息转换为宿主对象后的非系统消息，`hints` 单列带角色的资料，`formatted` 是将该步消息交给 AgentScope OpenAIChatFormatter 后得到的非系统消息。可以检查同一条新闻第一次出现在哪一步，下一步有没有重复。
- `tokens` 分别估算系统消息、非系统历史、工具定义和整份输入。历史包含工具调用和结果。终端汇总主助手各步输入，排除标题生成和同事的输入。逐步记录中保留同事的调用。

所有计数使用工作树的分词器和紧凑 JSON。它们用于比较上下文构成，未计入缓存、生成、供应商模板或网络开销。不同版本启用的工具和实际完成的动作有差异。比较同一场景时，先核对步骤和工具清单。工具 ID、路径和执行顺序会影响数字，测试只断言行为。
