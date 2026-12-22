# PawLive · 桌面输入与 macOS 后台操作

从 QwenPaw 桌面端的应用中心打开 PawLive 独立窗口，选择快速路由模型，点击「开始」采集主显示器。首次使用时按 macOS 提示授予所需权限。在「实时转写」框末尾继续打字或粘贴。采集固定每秒一次。使用支持图片的聊天模型时，需要判断才会发送累计文字、新增片段和前后两张截图，可能产生费用。

快速路由也可以选择已启动的本地 Piccolo 或已配置的原生决策模型。决策模型根据转写和任务进度分类，简单本地动作的参数由文字提取，直接回复使用固定短句。应用名以 macOS 查找结果为准。复杂桌面任务可交给单独选择的视觉规划模型。在 QwenPaw 启动本地模型后，可在 PawLive 点击「刷新模型列表」。

默认只提供「继续听」「直接回复」和「本地动作」三条路由。本地动作包括后台打开应用、选择或切回后台窗口、切换相邻标签和滚动。说「打开应用名」时，PawLive 先查已打开的窗口，再查 macOS 应用目录。精确匹配直接打开。找不到时，路由模型会根据发给它的应用显示名和包名挑选候选，也可以从当轮主屏截图辨认应用。任何推测目标都由 macOS 核实，等你点「打开」后才启动或选窗。选窗保留系统前台，实际按键或滚动只发给已选中的后台窗口。

开始前勾选「启用视觉规划」可恢复第四条路由。可以沿用上次保存的视觉规划模型，也可以选择「仅预览」。「打开 Safari，再搜索 2048」这样的任务会先打开或选择 Safari，再进入视觉规划。桌面会话开始时会说明画面将发给哪个模型。同一应用有多个窗口时，PawLive 选择系统顺序最靠前的窗口，也可以在指令里指定窗口标题。目标缺失时，PawLive 会提示先指定应用。规划模型接收所选窗口的截图、可用控件和当前任务，逐行发出简短指令。PawLive 提前检查后续指令，按顺序操作并核验。界面变化时会重新观察。有可用控件时优先用 AX，也能凭画面点击、拖拽和滚动。

追加新文字会作废当前尚未派发的动作。点「停止」或关闭窗口结束会话。已经发出的事件可以完成，剩余操作和事件分片会在下次派发前检查当前任务版本。采集需要屏幕录制权限，切标签与定向滚动可能需要辅助功能权限。

## 用命令行跑一个测试任务

启动 QwenPaw 桌面端并安装 PawLive 0.8.0 或更新版本。从仓库根目录列出可用的快速路由模型。

```bash
.venv/bin/python scripts/verify/pawlive_run.py --list-models
```

默认传入快速路由模型和任务即可运行三路实验。需要本地操作时，用 `--window` 传入允许后台启动和操作的应用。应用名按 macOS 显示名称填写。同一应用有多个窗口时，用 `--window '应用=完整窗口标题'` 精确选择。可传多个 `--window`。下例通过 `--enable-planning` 和 `--planner` 恢复视觉规划。

```bash
.venv/bin/python scripts/verify/pawlive_run.py \
  --router dashscope/qwen3.8-max-0902 \
  --enable-planning \
  --planner dashscope/qwen3.8-omni-flash \
  --window '系统设置' \
  --task '在系统设置里调低一点屏幕亮度。' \
  --output pawlive-runs/display-test
```

macOS 已授予录屏权限后，脚本可直接启动会话。脚本按标点和语速分段追加同一条转写，默认约 4 个中文字/秒、2.7 个英文词/秒。`--speed 0.8` 放慢，`--speed 1.5` 加快。超时从录屏就绪后开始算，默认 100 秒，可用 `--timeout` 调整。按 Ctrl+C 可以停止本次测试。每次使用一个新的输出目录。省略 `--output` 时会用日期和时间创建目录。

在原命令后加 `--trace`，可在终端实时看到转写、路由结果和耗时、视觉规划逐行指令、解析拒绝原因以及动作回执。视觉规划事件只会在四路模式实际进入规划时出现。当前 PawLive 不请求模型的思考摘要，终端显示的是模型可见输出和执行进度。

0.7.9 起，脚本默认取消模型推测的打开请求。加 `--confirm-inferred-app` 后，脚本可以确认符合 `--window` 限定的候选；日志会记录候选应用和确认结果。

- `events.jsonl` 按时间记录实际提交的文字、路由决定、帧编号、规划轮次、解析通过或被拒绝的指令、选窗、执行回执和停止原因。记录模式保留中间事件。
- `summary.json` 汇总路由模式、模型结果和截图信息。`reply` 表示收到回复，也可能是模型说明做不了。`planner_done` 表示规划器报告完成，`model_done` 表示模型判断完成但存在未核验的动作。失败或超时也会尽力保存已有证据。
- `final.jpg` 保存最后一张可用截图。优先采用本次任务的授权目标窗口，缺失时用已授权的主显示器。查看摘要的 `source` 和 `after_last_action`，再通过截图确认实际任务是否成功。

测试目录是本地的，可能含任务文本、窗口标题和屏幕内容。后台只会在符合 `--window` 且唯一匹配的窗口上执行脚本任务。脚本选择的模型独立于桌面窗口保存的偏好。

## Chat 后台操作

PawLive 从 QwenPaw Chat 绑定用户授权的窗口，并可在本次请求的已授权窗口之间切换。原生进程持续采集窗口，选窗和每次动作后自动提交最近约四秒的 MP4。请为测试 Agent 选用支持视频与工具调用的普通 Qwen3.8-Omni 模型。

## 安装开发基线

在本仓库的 macOS 14 或更新版本上执行。桌面后端需要使用含 `qwenpaw.app.desktop_media` 的当前分支。构建采用本地开发签名。

首次从旧代码升级时，请完整重启共享 Python 后端。热安装会加载插件，但仍在运行的旧后端不会重读请求钩子和模型格式化代码。

```bash
npm --prefix console run build:tauri-bootstrap
bash scripts/pack-tauri/build_pawlive_macos.sh
qwenpaw plugin validate console/src-tauri/target/pawlive-plugin
qwenpaw plugin install console/src-tauri/target/pawlive-plugin
```

在测试 Agent 中启用 PawLive，关闭 Computer Use。首次调用按系统提示给 **QwenPaw PawLive** 授予屏幕录制和辅助功能权限。修改系统权限后重新发起请求。授权弹窗会显示目标窗口和视频的使用范围。

## 通用窗口与操作

- 用 `list_apps(query)` 搜索应用，用 `list_windows(app)` 找现有窗口。`launch(app)` 在后台打开应用。多个窗口匹配时，按窗口号分别授权。
- `attach(app, window)` 绑定目标并返回 `active_target`。`switch(target)` 切回本轮已授权的窗口并更新观察。`detach(target)` 释放授权。
- 视频定位的点击和拖动支持 `modifiers`。确认键盘接收窗口后，可按当前帧使用 `press_key`、`hotkey` 和 `type_text`。
- 对能确认归属的弹层，回执提供 `surface`、新控件和视频编号。`coordinate_available` 表示能否在该弹层按坐标操作。

## 跑通基线

```bash
bash tests/fixtures/pawlive/run_fixture.sh
```

打开 QwenPaw Chat，在测试应用留在后台时发出以下请求。

> 只用 PawLive，在 PawLive Fixture 的 PawLive A 窗口输入 PawLive B 测试成功，按一次加一，再告诉我计数。

验证 A 的正文和计数，B 的正文应为空且计数保持 0。重复一次，在另一应用持续打字，核对真实键盘和鼠标输入。另起一轮在准备视频时按 Chat 停止，检查 PawLive 原生进程退出。用户批准窗口访问后开始采集。Chat 请求结束后关闭采集流和原生进程。

在 Chat 中用「只用 PawLive，」开头可把本轮工具锁定为 PawLive。每次绑定和操作都自动返回当前视频及可用的 AX 控件。

- 坐标操作使用当前视频的末帧像素。支持鼠标移动、悬停、左右键或中键点击、双击、拖动和双轴滚动。缺少可操作 AX 节点的应用也可以尝试操作。运行时将事件定向派发到授权窗口的进程，应用接收情况以新观察为准。
- AX 操作使用最新控件编号，可选中菜单项和侧栏行、输入文字、设置数值并回读。应用需要暴露相关属性及动作。
- `attach(open="blank_rtf")` 可以后台打开唯一命名的 TextEdit 文稿。窗口身份、真实录屏与事件投递权限仍受检查。应用切到前台时暂停写入。


同机核心测试可以用新的空目录记录自绘控件真正收到的鼠标事件，并验证 AX 写入与滑块回读。

```bash
state="$(mktemp -d)"
bash tests/fixtures/pawlive/run_fixture.sh "$state"
python tests/fixtures/pawlive/check_fixture.py "$state" --visual
```

## 跑过的验证

- 原生双窗口夹具验证了切回、旧控件与坐标失效、窗口隔离、后台鼠标手势、Unicode 输入和 Return。原生下拉菜单用 AX 选中后会核对实际值。
- 真实 QwenPaw Chat 后台启动计算器，算出 32,663，写入一份新建的 TextEdit 文稿，并切回原计算器窗口核对。
- TextEdit 的格式栏能读到选定的字体和字号，部分后台操作后正文仍保持原样。分离式 AppKit 菜单的坐标点击可能关闭菜单而未提交选项。实际正文属性与菜单值用于验收。
- Qwen3.8-Omni Flash 请求只附当前工具视频一次。分离菜单使用约四秒的可解码片段，取片期间可以先读 AX 控件。
