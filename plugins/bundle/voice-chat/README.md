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
| DashScope (Beijing) | `qwen-audio-*-realtime`, for example `qwen-audio-4.0-realtime-preview` | Uses the conversation since the previous delegation. A summary alone cannot start work. |
| OpenAI, or a custom HTTPS gateway that implements the Live WebSocket | `gpt-live-*`, for example `gpt-live-1.2` | Uses the transcript available at the delegation event, which can end mid-sentence. Live verification is pending. |

Version 0.15.3 requires host voice protocol 3. Update the host and plugin together, as a call does not start if either is older. No separate voice confirmation is shown. Normal chat tool approvals still apply.

## Privacy and cost

Microphone audio, up to 20 recent messages (8,000 characters), and the agent's public answers go to the selected voice provider. Messages that look like they contain credentials are left out, but this filter cannot recognize every secret. Calls and the work they start are billed by your providers.

The provider key stays on the server, in the host and in the worker process of the call. Audio is not recorded by default.

For local testing with DashScope, the user of this machine can create an empty file `plugin-data/voice-chat/test-recordings/.enabled` in the QwenPaw working directory. Each call of the default user from a browser on the same machine then saves the microphone input (WAV) and event times without any text (JSONL) in that directory. The assistant's speech is not saved. To stop, delete `.enabled`. This applies from the next call, so hang up to end a current recording. Saved files stay until you delete them.

## Limits

- The voice model can answer too early or describe progress incorrectly. The chat has the actual result.
- A lost connection ends the call. Call again to continue in the same chat.
- Commands such as `/clear`, credentials, and requests over 2,000 characters must be typed. The limit includes speaker labels and omission marks. In a long conversation the agent gets the latest part, and older utterances are marked `[omitted]`.
- Turning off the microphone keeps speech that was not delegated as a chat record only. It is no longer submitted.
- The agent reads a transcript, which can contain recognition errors. The last utterance before a delegation is the request.
- The chat shows each utterance as soon as its transcript arrives, and each reply of the voice model once it has played. They are separate messages in spoken order. The chat does not say which reply belongs to which utterance, because the providers do not either. This needs the host that comes with version 0.15.2.
- If you say something while no work is running, start work by typing, and only then the voice model delegates what you said, it is handled once the current turn ends.
- The voice model gets each public message of the agent once it is complete, not while it is being written.
- With DashScope, the results and approval progress of a turn go to its first delegation. Each later one gets a single acknowledgement once the turn has accepted it. This needs the host that comes with version 0.15.3. Rely on the app for tools that wait for approval, as the voice may not mention them.
- DashScope reports an error for a delegation that has no answer after about 120 seconds. The work continues, and its result appears in the chat.

## Build from source

```sh
npm --prefix plugins/bundle/voice-chat/frontend ci
npm --prefix plugins/bundle/voice-chat/frontend test
python -m pip install --no-deps --only-binary=:all: --no-compile --require-hashes \
  -r plugins/bundle/voice-chat/live-requirements.txt --target plugins/bundle/voice-chat/dist/live
python scripts/pack/generate_plugin_metadata.py --only voice-chat
```

GPT-Live needs AgentScope 2.0.13 and MCP 2. They are packaged in `dist/live` and loaded only by the GPT-Live worker process, so the host keeps its own versions. Install them into an empty directory.
