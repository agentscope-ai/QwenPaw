# Voice Chat

English | [中文](README_zh.md)

Talk in the current Console chat with a full-duplex voice model. The voice model listens and speaks. Your chat agent does the work, with the same model, tools, and approval settings as typed messages.

- Speak while the assistant is speaking. The voice model decides when to give way.
- Ask for work, then add to it or correct it while it runs. Later requests join the running turn.
- Hang up at any time. Work that has started continues, and the answer appears in the same chat.
- Approve tools on screen. Saying "I agree" never approves a tool.

## Set up

1. In **Models**, enable a provider, add its API key, and add a full-duplex voice model.
2. Install the plugin package.
3. In **Settings → Voice Chat**, choose the voice model and save.
4. In a chat that uses the QwenPaw backend, click the voice button in the composer and allow microphone access. Headphones reduce echo.

| Provider | Models | Requests |
| --- | --- | --- |
| DashScope (Beijing) | `qwen-audio-*-realtime`, for example `qwen-audio-4.0-realtime-preview` | Sent directly when the spoken words match the delegation. Otherwise you confirm them on screen. |
| OpenAI, or a custom HTTPS gateway that implements the Live WebSocket | `gpt-live-*`, for example `gpt-live-1.2` | You confirm the words on screen, because the API does not link a delegation to its transcript. |

A confirmation expires after 30 seconds, or when you speak again.

## Privacy and cost

Microphone audio, up to 20 recent messages (8,000 characters), and the agent's public answers go to the selected voice provider. Messages that look like they contain credentials are left out, but this filter cannot recognize every secret. Calls and the work they start are billed by your providers.

The provider key stays on the server, in the host and in the worker process of the call. Audio is not recorded.

## Limits

- The voice model can answer too early or describe progress incorrectly. The chat has the actual result.
- A lost connection ends the call. Call again to continue in the same chat.
- Commands such as `/clear`, credentials, and requests over 2,000 characters must be typed.

## Build from source

```sh
npm --prefix plugins/bundle/voice-chat/frontend ci
npm --prefix plugins/bundle/voice-chat/frontend test
python -m pip install --no-deps --only-binary=:all: --no-compile --require-hashes \
  -r plugins/bundle/voice-chat/live-requirements.txt --target plugins/bundle/voice-chat/dist/live
python scripts/pack/generate_plugin_metadata.py --only voice-chat
```

GPT-Live needs AgentScope 2.0.13 and MCP 2. They are packaged in `dist/live` and loaded only by the GPT-Live worker process, so the host keeps its own versions. Install them into an empty directory.
