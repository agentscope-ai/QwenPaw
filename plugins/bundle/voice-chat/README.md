# Voice Chat

English | [中文](README_zh.md)

Talk in the current Console chat with a full-duplex voice model. The voice model listens and speaks. Your chat agent does the work, with the same model, tools, and approval settings as typed messages.

- Speak while the assistant is speaking. The voice model decides when to give way.
- Ask for work, then add to it or correct it while it runs. Later requests join the running turn.
- Type in the chat's own composer during a call. Typed text goes to your chat agent as usual: it starts work, or joins the running turn. The answer appears in the chat. If typing starts new work during the call, the voice model gets its public answers too. It decides whether to speak about them, so not every answer is read aloud.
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

Version 0.16.5 works with the host that came with version 0.16.4 (voice protocol 3) and needs no host update from there. That host needs version 0.16.4 or newer of the plugin. An older host cannot load this version. With an older plugin, the host reports voice as disabled, so the voice button is hidden and the microphone is not opened. To get it back, update the plugin. API callers find the cause in `reason` of `/realtime-voice/capabilities`, and `/realtime-voice/sessions` answers 409 with the same text. No separate voice confirmation is shown. Normal chat tool approvals still apply.

## Privacy and cost

Microphone audio, up to 20 recent messages (8,000 characters), and the agent's public answers go to the selected voice provider. Messages that look like they contain credentials are left out, but this filter cannot recognize every secret. Calls and the work they start are billed by your providers.

The provider key stays on the server, in the host and in the worker process of the call. Audio is not recorded by default.

For local testing with DashScope, the user of this machine can create an empty file `plugin-data/voice-chat/test-recordings/.enabled` in the QwenPaw working directory. Each call of the default user from a browser on the same machine then saves the microphone input (WAV) and event times without any text (JSONL) in that directory. The assistant's speech is not saved. To stop, delete `.enabled`. This applies from the next call, so hang up to end a current recording. Saved files stay until you delete them.

## Limits

- The voice model can answer too early or describe progress incorrectly. The chat has the actual result.
- A lost connection ends the call. Call again to continue in the same chat.
- Commands such as `/clear`, credentials, and requests over 2,000 characters must be typed. The limit includes speaker labels and omission marks. In a long conversation the agent gets the latest part, and older utterances are marked `[omitted]`.
- Turning off the microphone keeps what you said before, but was not delegated yet, as a chat record only. It is no longer submitted. Typed text is not affected.
- The agent reads a transcript, which can contain recognition errors. The last utterance before a delegation is the request.
- The chat shows each utterance as soon as its transcript arrives, and each reply of the voice model once it has played. They are separate messages in spoken order. The chat does not say which reply belongs to which utterance, because the providers do not either.
- If you say something while no work is running, start work by typing, and only then the voice model delegates what you said, it is handled once the current turn ends.
- Results and approval progress go to the latest delegation that the running turn has accepted. That includes a message which the turn began before it and completes after it. Later delegations get no acknowledgement. Rely on the app for tools that wait for approval, as the voice may not mention them.
- Answers to typed messages have no delegation. They are sent unchanged as text of the session: with a null `delegation_id` for GPT-Live, and without one for DashScope. DashScope records such text as user input, so its voice model may not mention it, or may take it for the user's words.
- DashScope reports an error for a delegation that has no answer after about 120 seconds, which includes one that a later delegation replaced. The work continues, and its result appears in the chat.

### Differences from Codex V3

Which delegation is active, and which results are sent for it, follows V3 (`FramelessBidi`) of Codex rust-v0.180.0-alpha.5. These parts differ:

- **No streaming.** Codex can append a message to its delegation while it is being written. Here the voice model gets each public message once it is complete. Neither provider adapter has a confirmed equivalent of the incremental context of V3. When a DashScope result was replayed in two parts under the same delegation ID, both were received and written, but the voice stopped after part of the content. The same result in one piece was spoken normally. The host also checks a complete message for credentials before anything is sent.
- **Messages during a switch.** In Codex, a new delegation drops the open streams of the previous one, and a message that was not streamed goes to the delegation that is active when it is complete. Here only complete messages exist, so all of them follow that second rule. A new delegation is active once the running turn has accepted it. One that is still queued or was refused changes nothing.
- **Work from before the call.** Without a delegation, only the answers to messages typed during the call are sent, not those of a turn that was already running.
- **No guarantee of speech.** As in V3, a result is context for the voice model, which decides whether and how to speak about it. The plugin neither forces nor repeats it, and has no other text-to-speech.

## Build from source

```sh
npm --prefix plugins/bundle/voice-chat/frontend ci
npm --prefix plugins/bundle/voice-chat/frontend test
python scripts/pack/generate_plugin_metadata.py --only voice-chat
```

The plugin has no Python dependencies of its own. Both voice models implement `RealtimeModelBase` of the host's AgentScope. `plugin.py` runs in the host and only computes the playback state of a call and which delegation an answer belongs to. `worker.py` has the full-duplex WebSocket session and the call handling that they share, `live.py` what only DashScope needs, and `gpt_live.py` what only GPT-Live needs. A `dist/live` directory left from an earlier build is neither used nor packaged.
