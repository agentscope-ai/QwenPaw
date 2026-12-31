# Voice Chat

English | [中文](README_zh.md)

Talk in the current Console chat with a full-duplex voice model. The voice model listens and speaks. Your chat agent does the work, with the same model, tools, and approval settings as typed messages.

- Speak while the assistant is speaking. The voice model can pause, continue or answer the new question. Use Stop speaking to clear queued audio.
- Ask for work, then add to it or correct it while it runs. QwenPaw can take follow-ups in the current turn.
- Type in the chat composer to start work or add to a running turn. Typing leaves playback on. You can read the answer in chat even if the provider does not speak it.
- Hang up at any time. Work that has started continues, and the answer appears in the same chat.
- Approve tools on screen. Saying "I agree" never approves a tool.

## Set up

1. Install the plugin. If you haven't set up a provider yet, enable DashScope (Beijing) or OpenAI in **Models** and enter its API key. The plugin suggests the example models below without adding them to your text chat models.
2. Choose a provider and voice model in **Settings → Voice Chat** and save. The first click on the voice button in chat also opens this form if you haven't made a choice yet. All agents share this setting. Your text chat models stay the same.
3. In chat, click the voice button and allow microphone access. Saving never starts a call. The first call checks whether your account can use the model. Headphones reduce echo.

The voice button appears only when the chat or new chat draft uses the built-in QwenPaw Harness. Switching to another Harness ends the call and hides the button. Your voice model selection stays saved. Switch back to QwenPaw to call again.

Once set up, click the voice button to call directly. To switch models, open the plugin settings or hover over the voice button and select **Change voice model**. For other supported models, including GPT-Live on a custom gateway, add the model in **Models** first.

If your custom HTTPS gateway offers GPT-Live under an alias such as `voice-prod`, add it in **Models**. Check **Use a GPT-Live alias from a custom gateway**, select the gateway and alias, and save. The list can include chat-only models. Confirm that the gateway accepts WebSocket connections at its base URL plus `/live/sessions` and supports Bearer authentication.

| Provider | Models | Requests |
| --- | --- | --- |
| DashScope (Beijing) | `qwen-audio-*-realtime`, for example `qwen-audio-4.0-realtime-preview` | Uses the conversation since the previous delegation. A summary alone cannot start work. |
| OpenAI, or a custom HTTPS gateway that implements the Live WebSocket | `gpt-live-*`, for example `gpt-live-1.2`, or an alias on a custom gateway | Uses the transcript available at the delegation event, which can end mid-sentence. Live verification is pending. |

Voice Chat 0.17.3 uses the host’s session registry for the current chat. Upgrade the host and plugin together. The private worker protocol is version 4. It carries the V3 delegation, transcript and playback events in a single format. Tool approvals use the chat’s existing settings.

## Privacy and cost

Microphone audio and the agent's public answers go to the selected voice provider. At the start of a call the provider also receives context from the current chat. This may include text QwenPaw adds for the agent, such as first-run setup instructions, generated mission instructions with local project paths, and local paths or transcripts of uploaded media. QwenPaw checks each message and transcript entry with its existing credential detector and skips matches. Credentials split across messages or utterances may reach the provider. Microphone audio goes directly to the provider, so avoid saying passwords or keys aloud. Calls and the work they start are billed by your providers.

By default a call resumes with up to 10 recent task messages and 10 speech entries, each limited to 1,200 UTF-16 code units. Task messages keep the end and speech keeps the beginning. User corrections made while a tool is running keep their place in the task history. The agent’s private messages, and text that a stop or an error cut off, are left out. Replies stored by earlier versions have no mark for text that was cut off, so it can still be sent. Speech from cleared or other chats is excluded. A delegated question with the same message ID in both histories appears once in speech. Older records without a shared ID can still overlap.

The plugin assembles task messages with their original roles, then prior speech. If you turn on the Scroll summary, the current chat’s valid one comes first. The last 128 items share an estimated 8,192 tokens allocated from newest to oldest. Earlier context can be dropped. GPT-Live uses `session.input`. DashScope receives the items as JSON in `session.instructions`. Starting a call requires no new summarization request.

In plugin configuration, `realtime_continuity_enabled` controls task messages and speech, and is on by default. `realtime_memory_summary_enabled` controls the summary, and is off by default. Set it to `true` to send the summary. A model writes it from the whole chat, so it can repeat private or unfinished text, also from older replies, and the filters above cannot recognize that. Set `realtime_continuity_max_items` from 1 to 20 and `realtime_continuity_max_text_length` from 100 to 4,000. Switching the voice model preserves these settings. If you disable the provider or remove the selected model, the active call ends at the next availability check.

The provider key stays on the server, in the host and in the worker process of the call. QwenPaw streams microphone audio to the selected provider without saving an audio recording. The chat retains text transcripts.

## Limits

- The voice model can answer too early or describe progress incorrectly. The chat has the actual result.
- A lost connection ends the call. Call again to continue in the same chat.
- The host sends queued audio once, in order. At 256 queued inputs it skips new audio until there is room, so some words may be missing. One extra slot is reserved for muting. Repeated mutes while that slot is full mark the same boundary. The browser also limits its backlog to about one second.
- The call ends if the worker does not acknowledge an upload within 20 seconds. Hanging up waits up to 5 seconds for queued input, then drops the rest. An answer produced during an upload stall may appear only in the chat.
- If the host spends 5 seconds trying to send a message to the browser, it starts ending the call. It keeps any final transcript in the chat and ignores new requests for work. It never retries the blocked message or counts unconfirmed audio as played.
- Once the host saves the final transcript, the worker waits up to 1.5 seconds for GPT-Live to confirm the end of the session. If no confirmation arrives, the worker closes the connection anyway.
- Type commands such as `/clear` in chat. Voice delegation rejects commands and suspected credentials. The current request has a budget of 4,096 UTF-8 bytes after XML escaping. The accompanying transcript delta is kept separately. Older combinations share 2,000 characters between request and transcript and keep up to 40 background entries or 4,000 characters.
- **Stop speaking** drops the audio that has already arrived, and nothing else. DashScope sends continuous audio without a response ID and has no event to cancel it. If it is still sending the rest of the stopped reply, you hear that rest, and may have to stop it again. Captions follow the audio by their times. A piece of caption without times, or one that covers both sides of the stop, cannot be split, so its words can be shown with the wrong part or left out. GPT-Live is also told to stop, but does not confirm it.
- **Speaking during playback** keeps the microphone live. The voice model decides whether to pause, continue, or answer the new question. The plugin keeps playing incoming audio as your transcript arrives. Use **Stop speaking** to clear queued audio immediately.
- Turning off the microphone keeps what you said before, but was not delegated yet, in the chat. It remains background for the next delegation or hang-up and is marked as no request. Typed text is not affected. Speech counts as said before the mute if its transcript, or with DashScope a delegation that names it, arrived before the microphone was on again, or if it ends no later than such speech. Words that are first reported after that cannot be told from new speech, because neither provider says where a mute is in the session's time, so they can still be submitted.
- The agent reads a transcript, which can contain recognition errors. With DashScope, the request is the utterance that the delegation was matched to, in your own words. The agent also gets the conversation of both speakers since the previous delegation, with your additions, limits, and corrections. Without a reliable match, and always with GPT-Live, that conversation is the request itself.
- The chat shows each utterance as soon as its transcript arrives, and each reply of the voice model once it has played. They are separate messages in spoken order. The chat does not say which reply belongs to which utterance, because the providers do not either.
- Spoken requests use the same session and approval policy as Console. During a call, a spoken or typed follow-up that can join the current turn interrupts an unfinished model reply. The agent reads the combined input and answers again in that turn. Running tools finish first. Completed public messages stay in chat. A follow-up that cannot join waits for its own turn.
- If you delete a waiting request or withdraw it to edit, the call omits the displayed request from the background it attaches to subsequent handoffs. Earlier speech outside that queue entry and follow-ups that failed for other reasons remain in spoken order. Removing a queue entry keeps the original transcript in chat. A later voice call may receive that history.
- Hanging up detaches the voice listener. Work already accepted by Console continues under the session’s execution and stop controls.
- The voice model gets each public message of a turn once, as soon as it is complete, for the delegation that is active then. Speaking again, stopping the playback, or typing does not end a delegation. Only a newer delegation or the end of the turn does. The host withholds cancelled and failed messages and checks the full text for credentials before shortening messages over 2,000 characters by omitting the middle.
- An answer without an active delegation, such as one to a typed message, goes to GPT-Live as context of the session. DashScope would take text without a delegation for something you said, so it does not get it.
- Approval progress goes to the latest delegation that the running turn has accepted. Later delegations get no acknowledgement. Rely on the app for tools that wait for approval, as the voice may not mention them.
- A delegation is active also while its request is still waiting. If that request is refused or dropped, it only keeps the rest of the turn that was running when it arrived.
- DashScope reports an error for a delegation that has no answer after about 120 seconds, which includes one that a later delegation replaced. The work continues, and its result appears in the chat.

### Differences from Codex V3

Delegation and delivery follow Codex Core V3 (rust-v0.180.0-alpha.5, `FramelessBidi`, `client_managed_handoffs` off). Automatic playback follows the desktop WebRTC track. The following differences and limitations apply.

- **Request text.** Codex takes the request from the `input_transcript` of the delegation. DashScope sends a snapshot instead. If its latest speech ends at exactly the same time as the latest transcript that arrived, and nothing was said or typed after that, this one utterance is the request. The words are those of the transcript, never those of the snapshot or its summary. If the snapshot is older, has no such time, or ends with typed text, the whole transcript since the previous delegation takes its place, as in V3 without an `input_transcript`. GPT-Live names no utterance, so it always works that way. V3 can name several utterances of one turn, and this match only one.
- **Message phases only if marked.** Codex marks a public message as commentary, partial answer, or final answer, and V3 can choose the channel by that. Here a mark in the top-level `phase` of a public message is kept from its start until it is complete, and a mark on the complete message wins. A message marked `commentary` is sent as progress of its delegation (`session.thinking.append` for DashScope). One marked `partial_answer` or `final_answer`, or not marked, is sent as a result (`session.commentary.append`). QwenPaw and AgentScope do not set this field today, so every public message without a header is a result, also one that only says what comes next. Codex types the phase, but what the host passes on here is untyped. The plugin therefore has a safety boundary of its own, which is not a claim about Core: a message with any other phase, such as `analysis`, or one that begins with `[ANALYSIS]`, whatever its phase, stays in the chat only. For the rest, as in Codex, a channel header at the very start of the text sets the phase, except in a partial answer, which is sent as it is: `[COMMENTARY]` and `[FINAL]` are removed and choose the channel. If no text is left, nothing is sent. Nothing else in the text is interpreted.
- **Complete messages.** Codex V3 can append context while a public message is still being written. QwenPaw checks the complete text for credentials before sending it to the plugin. In tests, DashScope acknowledged and wrote two `session.commentary.append` events for one delegation but stopped speaking partway through the split result. The plugin sends each complete public message once and ignores provider receipts.
- **Messages during a switch.** A new delegation becomes active as soon as its event arrives. Codex then drops the previous delegation’s open streams. QwenPaw routes each message to the delegation active when the message finishes, even if it started under an earlier one. The request must still pass all checks before work begins. Replayed events and events for speech from before a mute leave the active delegation unchanged.
- **End of a turn.** Codex clears the active delegation whenever a turn is complete. Here the end of a turn does not clear a delegation whose request can still reach a later turn, for example while its transcript has not arrived. The answers of that later turn would otherwise lose their delegation. A request that is dropped while no turn runs, which V3 does not know, gives up its delegation at once. An earlier one that still waits is then active again.
- **Work from before the call.** The answers of a turn that was already running stay in the chat until there is a delegation.
- **Answers without a delegation.** Codex sends them as text of the session. Only GPT-Live has an equivalent, a null `delegation_id`.
- **Task history during a call.** As in desktop V3, when an utterance ends and the pending transcript exceeds 4,096 bytes, the completed prefix goes directly into task history. An open utterance and everything after it stay pending. This starts no inference and adds no chat bubbles. Typing into the background chat sees the committed parts only. A voice delegation carries the remaining transcript. Hanging up flushes only the undelivered tail. This tail is marked as background only. Scroll saves and compacts this history as part of normal task processing. The live service manages its own context window.
- **Provider differences.** Neither provider repeats the request in a delegation. If the user has said nothing new since a chunk was committed, the plugin uses the last utterance as the request, or typed text after a mute. The committed transcript is excluded from the delta. GPT-Live lacks per-utterance completion events. The plugin reuses the existing gap between input words and the end of each output audio segment to close transcript entries. These boundaries can differ from V3’s explicit turn endings.
- **When events are handled.** The host follows live chat events and sends completed public replies to the voice model as they become available. Once a second it also checks for new approvals, resumed runs and pending reads or writes.
- **Audio and captions.** Desktop plays a remote track. Here the provider streams PCM over WebSocket. The plugin plays it in order and uses audio and caption times to place words in the chat. The provider can continue a sentence or start a fresh reply while you speak. Playback never waits for a new caption or an exact text match.
- **Captions across a handoff.** One spoken phrase can span a handoff. It stays together in chat. Only the remaining transcript enters the agent context later. Repeated questions with distinct inputs remain separate.
- **Transcript order.** DashScope can send the first words of a reply before the user transcript. When both have start times, the plugin uses that clock to order pending entries between speakers. It preserves the order within each speaker’s stream and leaves committed history untouched. Ties and missing times retain arrival order.
- **No guarantee of speech.** As in V3, a result is context for the voice model, which decides whether and how to speak about it. The plugin neither forces nor repeats it, and has no other text-to-speech.

## Build from source

```sh
npm --prefix plugins/bundle/voice-chat/frontend ci
npm --prefix plugins/bundle/voice-chat/frontend test
python scripts/pack/generate_plugin_metadata.py --only voice-chat
```

The plugin has no Python dependencies of its own. Both voice models implement `RealtimeModelBase` of the host's AgentScope. `plugin.py` runs in the host and assembles startup context and delegation transcripts, tracks playback and determines which delegation an answer belongs to. `live_model.py` has the full-duplex WebSocket session and the events that they share, and `worker.py` the handling of the call. `live.py` has what only DashScope needs, and `gpt_live.py` what only GPT-Live needs. A `dist/live` directory left from an earlier build is neither used nor packaged.
