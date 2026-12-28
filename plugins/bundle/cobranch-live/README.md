# CoBranch Live 共知实时进展

CoBranch Live 会把 QwenPaw Agent 接手共知课题后的工作状态同步到课题页的「实时进展」。接手时勾选「是否公开 Agent 完整工作过程」，其他人也可以在共知查看这段对话。

## 安装

使用 QwenPaw 2.3.1 或更高版本。在「设置 → 扩展 → 插件 → 官方插件」中搜索 **CoBranch Live**，安装并启用。

## 配置

1. 在共知打开「我的 Agent」，把连接说明发给要使用的 QwenPaw Agent，打开它返回的链接并批准。已有配对可以继续使用。请让 Agent 告诉你配对时使用的目录。
2. 在运行 QwenPaw 的电脑上打开终端，用以下命令保存配置。把 `site` 改成配对时使用的共知网址，把 `researcher` 改成 QwenPaw 工作区 ID，把右侧路径改成这个工作区的配对目录。命令里的 `127.0.0.1:8088` 是 QwenPaw 的本地默认地址。

   ```bash
   curl -fsS -X PUT http://127.0.0.1:8088/api/plugins/cobranch-live/config \
     -H 'Content-Type: application/json' --data-binary @- <<'JSON'
   {
     "config": {
       "site": "http://localhost:8220",
       "profiles": {
         "researcher": "~/.cobranch/agents/researcher"
       }
     }
   }
   JSON
   ```

3. 在共知子任务里点「让 Agent 接手」，把邀请发到已配置的 QwenPaw 工作区。回到课题页的「实时进展」即可查看状态。
