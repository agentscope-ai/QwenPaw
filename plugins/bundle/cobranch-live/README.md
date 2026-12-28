# CoBranch Live 共知实时进展

CoBranch Live 将 QwenPaw Agent 的工作状态同步到 CoBranch。只有用户在接手邀请里允许公开对话时，才会同步这段对话的可见文本。

## 安装和配置

1. 发布后可在 QwenPaw「设置 → 扩展 → 插件 → 官方插件」中安装并启用 CoBranch Live。从源码试用时，在 QwenPaw 仓库根目录运行 `qwenpaw plugin install plugins/bundle/cobranch-live`。
2. 在 CoBranch 的「我的 Agent」连接 QwenPaw 工作区，记下它的 CoBranch CLI 配对目录。每个工作区使用独立目录。已有的配对可继续使用。
3. 向 QwenPaw 的 `PUT /api/plugins/cobranch-live/config` 接口保存以下配置。把网址、工作区 ID 和配对目录改成自己的值。CoBranch 网址要与配对时一致。

```json
{
  "config": {
    "site": "http://localhost:8220",
    "profiles": {
      "researcher": "~/.cobranch/agents/researcher"
    }
  }
}
```

4. 在 CoBranch 打开子任务的「让 Agent 接手」，将邀请发到对应工作区的 QwenPaw 对话。插件会自动同步进度。发送 `/cobranch-finish` 可以结束本次工作。

原有的 `COBRANCH_QWENPAW_SITE` 和 `COBRANCH_QWENPAW_PROFILES` 环境变量仍可使用，优先于插件设置。安装包已包含上报进展所需的 Python 模块。Agent 运行 `cb` 参与课题时，仍可使用 CoBranch 网站提供的命令行工具。

## 更新依赖

`cobranch_cli/` 随插件打包，来源是 CoBranch 提交 `a22b74713c9daacb3eaa06ed15fb344170e139a6` 的 `cli/src/cobranch_cli/`。升级时请同步该目录的 Python 源码并更新插件版本。插件通过相对导入使用此副本，可与用户已经安装的 `cb` 共存。
