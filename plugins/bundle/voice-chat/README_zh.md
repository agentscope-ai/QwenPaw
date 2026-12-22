# Voice Chat

[English](README.md) | 中文

用全双工语音模型在当前 Console 聊天里交谈。语音模型负责听和说，工作由聊天中的智能体完成，模型、工具和审批设置与打字时相同。

- 助手说话时可以直接插话，由语音模型决定何时让出话轮。
- 交代工作后可以随时补充或纠正，新的要求会并入正在运行的这一轮。
- 随时可以挂断。已经开始的工作会继续，答复写回同一个聊天。
- 工具审批在屏幕上完成，口头说「我同意」不会批准工具。

## 启用

1. 在「模型」中启用服务商，填写密钥，添加支持全双工的语音模型。
2. 安装插件包。
3. 打开「设置 → Voice Chat」，选择语音模型并保存。
4. 在使用 QwenPaw 后端的聊天中点击输入框里的语音按钮，允许使用麦克风。建议戴耳机减少回声。

| 服务商 | 模型 | 提交要求的方式 |
| --- | --- | --- |
| 百炼（北京） | `qwen-audio-*-realtime`，例如 `qwen-audio-4.0-realtime-preview` | 委派内容与转写原文一致时直接提交，否则在屏幕上确认 |
| OpenAI，或支持 Live WebSocket 的自定义 HTTPS 网关 | `gpt-live-*`，例如 `gpt-live-1.2` | 接口不提供委派对应的转写原文，每次都在屏幕上确认 |

确认卡 30 秒后过期，再次说话也会使它失效。

## 隐私与费用

麦克风音频、最多 20 条近期消息（共 8,000 字符）和智能体的公开答复会发送给所选语音服务商。疑似包含凭据的消息不会发送，但过滤无法识别所有敏感内容。通话和通话中启动的工作由相应服务商计费。

服务商密钥只保留在服务端，由宿主和本次通话的工作进程使用。插件不保存录音。

## 限制

- 语音模型可能提前作答或说错进度，请以聊天中的结果为准。
- 连接断开后通话结束，重新呼叫即可在同一个聊天里继续。
- `/clear` 等命令、凭据和超过 2,000 字符的要求需要打字输入。

## 从源码构建

```sh
npm --prefix plugins/bundle/voice-chat/frontend ci
npm --prefix plugins/bundle/voice-chat/frontend test
python -m pip install --no-deps --only-binary=:all: --no-compile --require-hashes \
  -r plugins/bundle/voice-chat/live-requirements.txt --target plugins/bundle/voice-chat/dist/live
python scripts/pack/generate_plugin_metadata.py --only voice-chat
```

GPT-Live 依赖 AgentScope 2.0.13 和 MCP 2。它们打包在 `dist/live` 中，只由 GPT-Live 工作进程加载，宿主保持原有版本。请安装到空目录。
