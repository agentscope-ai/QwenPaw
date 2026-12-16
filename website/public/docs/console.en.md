# Console

The **Console** is QwenPaw's built-in web interface. After running `qwenpaw app`,
open `http://127.0.0.1:8088/` in your browser to enter the Console.

**In the Console, you can:**

- Chat with QwenPaw in real time
- Enable/disable/configure messaging channels
- View and manage all chat sessions
- Manage scheduled jobs and heartbeat
- Edit QwenPaw's persona and behavior files
- Enable/import skills to extend QwenPaw's capabilities
- Toggle tools on or off
- Manage MCP clients
- Modify runtime configuration
- Manage multiple agents
- Import conversations and tool settings from Codex and Qoder
- Connect mailboxes and review automatic new-mail processing
- Configure LLM providers and select models
- Manage environment variables required by tools
- Manage security options for tools and skills
- View LLM token usage statistics
- Configure how voice messages are handled

The sidebar on the left lists all features in four groups — **Chat**, **Control**,
**Workspace**, and **Settings**. Click an item to switch pages. The sections below
walk through each feature in order.

> **Not seeing the Console?** Make sure the frontend has been built. See
> [CLI](./cli).

## Reverse-proxy subpath deployment

To serve the Console and API at a path such as `https://example.com/qwenpaw/`,
set the runtime base path before starting QwenPaw:

```bash
QWENPAW_BASE_PATH=/qwenpaw qwenpaw app
```

The prefix must be an absolute URL path without a query, fragment, or control
characters. Nested prefixes such as `/apps/qwenpaw` are supported. Use decoded
path segments, not percent-encoded values such as `/apps/%71wenpaw`. Spaces
inside a name are allowed (`/my console/`), but a space immediately before
the trailing slash (`/demo /`) is invalid. Leave the prefix unset or set it to
`/` for the existing root and `/console` behavior. The same runtime setting
covers SPA routes, static assets, API requests, and WebSockets; no frontend
rebuild is required.

The Console and `qwenpaw env set` reject invalid prefixes before saving.
Saved changes take effect after restarting QwenPaw. An invalid prefix supplied
directly in the process environment prevents startup.

Configure the proxy to preserve the prefix when forwarding requests. Do not use
a path-stripping proxy directive. For example, with Caddy:

```caddyfile
example.com {
    redir /qwenpaw /qwenpaw/ 308
    handle /qwenpaw/* {
        reverse_proxy 127.0.0.1:8088
    }
}
```

Open `https://example.com/qwenpaw/`. QwenPaw redirects the prefix without a
trailing slash to this URL. You can also open the Console at `/qwenpaw/console/`
or go directly to chat at `/qwenpaw/console/chat`. Requests outside the
configured prefix return 404.

The plugin SDK includes the active prefix in `Attachment.preview_url` for local
media files. With this configuration, preview links start with
`/qwenpaw/api/files/preview/`. Use the link directly without adding the prefix again.
After you change the prefix and restart the server, the SDK uses the new prefix
when restoring these attachments from message history. The files stay in place.

Local CLI commands such as `qwenpaw chats list`, Agent tools, and Chrome Bridge
setup use the mount recorded by the standalone server for its host and port.
After you save a new prefix, even newly launched clients keep using the current
mount (including `/`) until the server restarts.

When targeting another address or connecting to an older server that did not
record its mount, set `QWENPAW_BASE_PATH` to that server's prefix. An explicit
CLI `--base-url` takes precedence, for example `http://127.0.0.1:8088/qwenpaw`.

Before switching an existing deployment to a non-root prefix, update installed
plugins while the server is still at `/`: Chrome requires `0.1.2` or later and
Voice requires `0.1.3` or later. Set the prefix, restart QwenPaw, and rerun
Chrome Bridge setup if you use it, so the native host records the new WebSocket URL.

If the deployment prefix itself ends in `/api`, keep it unchanged in
`QWENPAW_BASE_PATH`. When specifying an explicit API base for a command such as
`qwenpaw cron list`, include both segments: for a deployment at `/tenant/api`,
use `--base-url http://127.0.0.1:8088/tenant/api/api`.

Configure the whole external prefix in one place; do not split it between an
outer ASGI mount (or Uvicorn `--root-path`) and `QWENPAW_BASE_PATH`. Desktop's
private backend always starts at `/`, without changing the saved web setting.

### Build-time custom Console

For a separately built Console, `VITE_CONSOLE_BASENAME` and
`VITE_API_BASE_URL` remain available in `console/.env.production.local`.
They set the router/asset prefix and the backend URL before `/api`, respectively.
Build with `cd console && npm install && npm run build`, then point
`QWENPAW_CONSOLE_STATIC_DIR` to the absolute path of `console/dist`.

Changing these build-time variables requires rebuilding the frontend.
For example, if both are `/qwenpaw` and the backend serves
at `/`, leave `QWENPAW_BASE_PATH` unset. In the Caddy example above, change
`handle /qwenpaw/*` to `handle_path /qwenpaw/*` so the proxy strips the prefix:
`/qwenpaw/api/version` reaches the backend as `/api/version`. With the runtime
setting, keep `handle` so the backend receives `/qwenpaw/api/version` instead.
Do not combine the two modes.

---

## Chat

> Sidebar: **Chat → Chat**

This is where you talk to QwenPaw. It is the default page when the Console opens.

![Chat](https://img.alicdn.com/imgextra/i4/O1CN01AR8EW7fRoYD3FPfU_!!6000000003768-2-tps-1600-1000.png)

**Choose a model:**
Use the model selector in the chat input area to pick the model for the
current conversation. This selection is saved with the conversation and leaves
the agent default unchanged. Clear the conversation override in the selector to
inherit the agent default again.

Normal replies, manual `/compact`, `/history` context limits, and automatic
chat-title generation follow this selection. Reasoning preferences are stored
separately for each provider/model in the conversation. Image/video capability
checks and on-demand probes follow the model executing the turn, including a
configured fallback model when one is used.

**Send a message:**
Type in the input box at the bottom, then press **Enter** or click the send
button (↑). QwenPaw replies in real time.

**Quote a response:**
Select text in an assistant reply (including code), then click **Quote to follow-up**.
On touch screens, long-press to select text; keyboard users can press
**Alt+Shift+Q** after selecting. **Escape** dismisses the action.
The selected text is appended to your current draft as an editable Markdown
blockquote (`>`), with line breaks and indentation preserved. Add your question
and send normally; the quote is part of your user message. Drafts stay separate
for each conversation and agent.

**Voice input:**
The composer supports **voice input** (browser and OS microphone permission
required). Behavior matches **Voice transcription** settings (e.g. transcribe
first, then send text to the model).

**Attachments:**
You can attach **files** such as documents, images, and audio/video (follow
on-screen limits; per-file size caps apply).

**Create a new session:**
Click the **New Chat** button at the top-right of the chat page to start a new
conversation. Each session keeps separate history.

**Switch sessions:**
Click the **Chat history** button at the top-right to view and switch between
past conversations.

**Search conversations:**
Use the search field in the conversation sidebar to find a conversation by what
you discussed, even when its generated title does not contain the words you
remember. Choose a search mode next to the field:

- **Keyword**: type a word or phrase, such as `deployment timeout`. Results
  update as you type and match the literal text in conversation titles and
  user/assistant messages, ignoring letter case. Click **Load more** to see
  additional matches.
- **AI search**: describe what you remember, such as "the conversation where we
  fixed a timeout during deployment", then press **Enter** or click the search
  button. The current agent's configured model searches the saved history and
  reads relevant messages to find matching conversations. Configure a model
  first in [Models](./models); no additional embedding service is required.

Results include a matching excerpt so you can recognize the conversation before
opening it. Click a result to open that conversation, or clear the search field
to return to the normal conversation list. Search covers the current agent's
unarchived conversations; conversations managed by apps are excluded. Switch
agents to search another agent's history.
The sidebar marks results as incomplete when a history scan or AI search reaches
its limit, or some saved history cannot be read.

**Delete a session:**
In the chat history panel, click the **trash** button on the right of a session
row to delete it.

---

## Inbox

> Sidebar: **Inbox → Inbox**

Inbox is the centralized place to handle approvals and review execution results
from cron jobs, heartbeat runs, and automatic new-mail processing.

**Unread indicator:**
The Inbox entry shows an unread dot. Open Inbox regularly to avoid missing
important notifications.

**Approvals:**
Approval-required actions triggered from any agent chat in the Console channel
appear in the Inbox approval page.

![Approvals tab with no requests pending](https://img.alicdn.com/imgextra/i1/O1CN01NxxfS5sBF9D3FPfU_!!6000000002304-2-tps-1600-1000.png)

You can handle approvals from all agents in one place (approve / reject /
cancel task). Approval cards include a countdown; if no action is taken before
timeout, the request is **rejected by default**. Actions taken here stay in sync
with approval popups in chat.

**Push messages:**
For cron jobs and heartbeat, users can choose whether execution results should
be pushed to Inbox. Click a message to view execution details, including traces.

After new-mail automation is enabled for an agent, each message not blocked by
mail access control creates an event here. When processing finishes, Inbox also
shows the final summary and tool execution trace. The first monitor start only establishes the current UID
baseline; it does not process historical messages. See
[Mailbox Management](./mailbox#Automate-New-Mail) for the full pipeline.

**Mail access control:**
When mailbox access control is enabled, Inbox shows a **Mail access control**
entry and pending count. Review unknown senders per agent; approve, block, or
dismiss them; and maintain exact-address or `*@example.com` domain allowlists
and blocklists. Approving a pending sender processes every message saved in that
pending record; failed work remains in a retry queue that survives restarts.

![todo](https://img.alicdn.com/imgextra/i2/O1CN01wUx1CopuimE3FPfU_!!6000000002803-2-tps-1600-1000.png)

---

## Channels

> Sidebar: **Control → Channels**

Manage messaging channels (Console, DingTalk, Feishu, Discord, QQ, WeChat,
iMessage, etc.): enable/disable and credentials.

![Channels](https://img.alicdn.com/imgextra/i4/O1CN01koo5WKo8OnK3FPfU_!!6000000001886-2-tps-1600-1000.png)

**Enable a channel:**

1. Click the channel card you want to configure.
2. A settings panel slides out on the right. Turn on **Enable**.
3. Fill in required credentials — each channel differs; see [Channels](./channels).
4. Click **Save**. Changes take effect in seconds, no restart required.

**Disable a channel:**
Open the same panel, turn off **Enable**, then click **Save**.

> For credential setup details, see [Channels](./channels).

---

## Sessions

> Sidebar: **Control → Sessions**

View, filter, and clean up chat sessions across all channels.

![Sessions](https://img.alicdn.com/imgextra/i2/O1CN01TW0PZ6qEgIG3FPfU_!!6000000003094-2-tps-1600-1000.png)

**Find sessions:**
Use the search box to filter by user, or use the dropdown to filter by
channel. The table updates immediately.

**Rename a session:**
Click **Edit** on a row → change the name → click **Save**.

**Delete one session:**
Click **Delete** on a row → confirm.

**Batch delete:**
Select rows → click **Batch Delete** → confirm.

---

## Cron Jobs

> Sidebar: **Control → Cron Jobs**

Create and manage scheduled jobs that QwenPaw runs automatically by time.

![Cron Jobs](https://img.alicdn.com/imgextra/i1/O1CN01Y7rqloTIzaI3FPfU_!!6000000002217-2-tps-1600-1000.png)

**Create a new job:**

> If the cron job fails to be created, please refer to the **Troubleshooting Scheduled (Cron) Tasks** section in the [FAQ](https://qwenpaw.agentscope.io/docs/faq) to identify the cause.

The **simplest way to create a cron job is to chat directly with QwenPaw** and let it handle the creation for you. For example, if you want to receive a reminder to drink water on DingTalk, simply message QwenPaw on DingTalk: "Help me create a cron job to remind me to drink water every 5 minutes." Once created, you can view the new task on the Cron Jobs page in the console.

Alternatively, you can create tasks directly via the Console interface:

1. Click **+ Create Job**.
2. Fill in each section:
   - **Basic info** — Job ID (e.g. `job-001`), display name (e.g. "Daily summary"),
     and enable the job.
   - **Schedule** — Pick a schedule; if presets are not enough, enter a **cron
     expression** (five fields, e.g. `0 9 * * *` = 9:00 daily). Timezone defaults
     to the current agent's user timezone; you can change it here.
   - **Task type & content** — **Text**: send fixed text from **Message content**.
     **Agent**: fill **Request content**; on each run QwenPaw receives the text
     from `content.text` as the request.
   - **Delivery** — Target channel (Console, DingTalk, etc.), target user,
     target session id, and mode (**Stream** = token stream, **Final** = one
     complete reply).
   - **Advanced** — Optional: max concurrency, timeout, misfire grace time.
3. Click **Save**.

**Enable/disable a job:**
Toggle the switch in the row.

**Edit a job:**
**Disable** the job first, click **Edit** → change fields → **Save**.

**Run once immediately:**
Click **Execute Now** → confirm.

**Delete a job:**
**Disable** the job first, click **Delete** → confirm.

---

## Heartbeat

> Sidebar: **Control → Heartbeat**

![Heartbeat](https://img.alicdn.com/imgextra/i3/O1CN01Uxe4I3CvGVL3FPfU_!!6000000001569-2-tps-1600-1000.png)

Configure periodic "self-check" for the **currently selected agent**: on each
tick, send the contents of `HEARTBEAT.md` as a user message to QwenPaw, and
optionally deliver the reply to a chosen target.

**Common options:**

- **Enable** — Must be on for the schedule to run.
- **Interval** — Number + unit (minutes / hours).
- **Delivery target** — `main` runs in the main session only; `last` can send
  results to the channel from your last user conversation.
- **Active hours** (optional) — Only fire within a daily window to avoid night
  noise.

Click **Save** to apply. See [Heartbeat](./heartbeat) for wording and semantics.

---

## Files

> Sidebar: **Workspace → Files**

Edit files that define QwenPaw's persona and behavior — `SOUL.md`, `AGENTS.md`,
`HEARTBEAT.md`, etc. — directly in the browser.

> **Multi-agent:** Starting from **v0.1.0**, QwenPaw supports **multi-agent** mode.
> You can run multiple independent agents in one QwenPaw instance, each with its own
> workspace, configuration, memory, and history. Agents can collaborate. Use the
> switcher at the top of the Console to change the active agent. See
> [Multi-Agent](./multi-agent).

![Files](https://img.alicdn.com/imgextra/i4/O1CN01t4qBnMuxFiE3FPfU_!!6000000007331-2-tps-1600-1000.png)

**Edit files:**

1. Click a file in the list (e.g. `SOUL.md`).
2. The editor shows file content. Turn off preview if needed, then edit.
3. Click **Save** to apply, or **Reset** to discard and reload.

**View daily memory:**
If `MEMORY.md` exists, click the **▶** arrow to expand date-based entries. Click a
date to view or edit that day's memory.

**Browse memory tags:**
With ReMe Light, select **Tags** beside Workspace, Profile, Daily and Knowledge
Base to see tags and their file counts. Select a tag to browse matching files,
or click a tag in a memory file's preview to open the same list. Results are
paginated, and opening a result reuses the existing file editor.
Tag browsing searches the existing memory index, which automatically indexes
the configured daily and digest directories. A preview tag can find related
indexed memories even when the current workspace file is outside those
directories; that file will not appear unless it has been indexed. Other
memory backends do not expose the Tags tab or clickable preview tags.

**Workspace backup and restore:**
Use **Settings → Backup** to create, export, import, and restore backups.
See [Backup & Restore](./backup).

The legacy `GET /api/workspace/download` and `POST /api/workspace/upload`
endpoints, including their `/api/agents/{agentId}/workspace/...` variants,
have been removed. API clients must migrate to the `/api/backups` APIs.
Legacy workspace ZIPs are not compatible with the backup format; extract
individual files locally and upload them through Files if needed.

---

## Skills

> Sidebar: **Workspace → Skills**

Manage skills that extend QwenPaw (e.g. read PDF, create Word, fetch news). More
detail: [Skills](./skills).

![Skills](https://img.alicdn.com/imgextra/i1/O1CN01WZVqv54JHFG3FPfU_!!6000000003648-2-tps-1600-1000.png)

**Enable a skill:**
Click **Enable** at the bottom of a skill card. It takes effect immediately.

**Disable a skill:**
Click **Disable**. It also takes effect immediately.

**View skill details:**
Click a skill card for the full description.

**Edit a skill:**
Click a skill card → turn off content preview → edit → **Save**.

**Add a skill:**

The **Add Skill** dropdown at the top right is the unified entry for every way
of adding a skill:

- **Create Skill**: enter a skill name (e.g. `weather_query`) and skill content
  in Markdown (must include `name` and `description`), then click **Create**.
- **Load from Skill Pool**: pick skills to add to the current agent in the
  dialog, then click **Confirm**.
- **Upload via Zip**: choose a local skill **zip** file to import.
- **Upload via URL**: paste a skill URL (the dialog lists supported sources
  with example URLs — click one to fill it in), then click **Confirm**.
- **Browse Market**: the page switches to the embedded Skill Market; search or
  filter by category, then click **Save** on a card to install it into the
  current agent. Click **Back** (or use browser back) to return to the list.

**Sync to skill pool:**

1. Click **Sync to Skill Pool**.
2. Select skills to push to the pool.
3. Click **Confirm**.

**Delete a skill:**
Click **Delete** on the card and confirm. If the skill is enabled, it is
automatically disabled first.

---

## Tools

> Sidebar: **Workspace → Tools**

![Tools](https://img.alicdn.com/imgextra/i3/O1CN01xbqxmkOa1wB3FPfU_!!6000000006028-2-tps-1600-1000.png)

Toggle **built-in tools** by name (read files, run commands, browser, etc.). When
off, this agent cannot call that tool in chat.

Use **Enable all** / **Disable all** at the top for batch changes. Changes apply
to the **current agent** immediately.

The **browser** tool card carries one extra button that switches between the
**New (Beta)** and **Legacy (compat)** browser implementations. It is written to
the global configuration, applies to every agent, and takes effect only after a
service restart — see [Browser](./browser).

---

## MCP

> Sidebar: **Settings → MCP**

Enable/disable/delete **MCP** clients here, or create new ones.

![MCP Clients list with the Create Client button in the upper right](https://img.alicdn.com/imgextra/i4/O1CN01NeffbT6Yg2D3FPfU_!!6000000007368-2-tps-1600-1000.png)

**Create a client**
Click **Create Client** in the top-right, fill in required fields, then **Create**.
The new client appears in the list.

---

## Configuration

> Sidebar: **Workspace → Configuration**

![Runtime Config](https://img.alicdn.com/imgextra/i2/O1CN01rcV4TwJyzqK3FPfU_!!6000000007421-2-tps-1600-1000.png)

This page configures **runtime parameters for the current agent**, grouped in
cards. Click **Save** at the bottom (**Reset** reloads from the server).

- **ReAct Agent** — UI language, user timezone, max iterations, max context length, etc.
- **LLM auto-retry** — Max retries, etc.
- **LLM concurrency** — Max concurrent requests, etc.
- **Context management** — Max input length, etc.
- **Context compaction** — Compaction threshold ratio, etc.
- **Tool result compaction** — Recent tool result window, etc.
- **Long-term memory** — Select ReMeLight, disabled memory, or an installed
  memory-backend plugin. The selector is populated from the runtime registry;
  the selected plugin can add its own configuration tab. ReMeLight exposes
  Auto-Memory cadence; Auto-Dream, Daily Paper, and Auto Fin schedules and Inbox
  delivery; automatic memory search; and index maintenance.
- **Embedding model** — Embedding service, dimensions, cache, health checks, and pending-rebuild state.

Saving a backend selection or plugin-owned memory configuration schedules an
Agent reload. If a previously selected plugin is unavailable, the Console keeps
the selection visible as unavailable instead of silently changing the Agent to
another memory store.

For mechanics, see [Context](./context), [Long-term Memory](./memory), [Embedding Models](./embedding), and [Config & working directory](./config).

---

## Agent management

> Sidebar: **Settings → Agent management**

![Agent management](https://img.alicdn.com/imgextra/i4/O1CN01U7JjNUTWOWK3FPfU_!!6000000000044-2-tps-1600-1000.png)

Create, edit, enable/disable, or delete agents. The **Description** field is used
when multiple agents collaborate — write a clear role.

**Current agent** at the top-left of the Console selects which agent you operate
on; this page edits each agent's metadata (name, description, custom workspace
path, etc.). See [Multi-Agent](./multi-agent).

For a native QwenPaw agent, this page also configures **Email Management**.
Connect an existing personal mailbox or prepare a dedicated mailbox for later
registration, then keep automation off or wake the agent for every new message.
Mail access control is available when automation is on. Third-party agent
backends do not support mail configuration. See
[Mailbox Management and Automation](./mailbox) for setup and supported providers.

---

## Models

> Sidebar: **Settings → Models**

Configure LLM providers and select the default model for agents. See [Models](./models) for details on provider and model configuration.

![Global defaults and cloud providers](https://img.alicdn.com/imgextra/i3/O1CN01HJqMiEzR7MJ3FPfU_!!6000000005835-2-tps-1600-1000.png)

On this page you can:

- Configure Cloud Providers (ModelScope, DashScope, OpenAI, Anthropic, etc.)
- Connect to Ollama or LM Studio, or manage llama.cpp with the optional QwenPaw Local plugin
- Add Custom Providers by filling in API details
- Select the default model for agents

---

## Skill pool

> Sidebar: **Settings → Skill pool**

Global skill management. More detail: [Skills](./skills).

![Skill pool](https://img.alicdn.com/imgextra/i3/O1CN01bNwK3sTtDPG3FPfU_!!6000000005932-2-tps-1600-1000.png)

On this page you can:

- Broadcast skills to specific agents
- Update built-in skills to the current packaged version
- Configure built-in **Auto Update** (packaged version → Skill Pool) and
  **Auto Sync** (Skill Pool → agent workspaces) independently in skill details
- Add skills through the **Add Skill** entry: Create Skill, Upload via
  Zip, Upload via URL, or Browse Market (clicking **Save** in the market saves
  into the pool)
- Edit skills
- Delete skills

---

## Environment Variables

> Sidebar: **Settings → Environments**

Manage runtime environment variables needed by QwenPaw tools and skills (e.g.
`TAVILY_API_KEY`).

![Environment Variables](https://img.alicdn.com/imgextra/i3/O1CN01LDUTWBkhuiE3FPfU_!!6000000000511-2-tps-1600-1000.png)

**Add a variable:**

1. Click **+ Add Variable** at the bottom.
2. Enter the variable name (e.g. `TAVILY_API_KEY`) and value.
3. Click **Save**.

**Edit a variable:**
Change the **Value** field, then click **Save**.
(Variable names are read-only after save; to rename, delete and recreate.)

**Delete a variable:**
Click the **🗑** icon on a row → confirm.

**Batch delete:**
Select rows → click **Delete** in the toolbar → confirm.

> **Note:** Variable validity is your responsibility. QwenPaw only stores and loads
> values.
>
> See [Config — Environment variables](./config#environment-variables).

---

## Import

The **Import** page brings supported local Codex and Qoder conversations, memory,
Skills, MCP, plugins, and scheduled tasks into the selected QwenPaw agent.

Select a destination agent using the native QwenPaw backend, then follow
**Applications → Choose content → Import**. Plugins are not selected by default.
Afterwards, check Skill/MCP activation and review imported schedules separately.
Import endpoints allow local access only. See [Import](./import) for the
complete workflow.

---

## Tool Offload

> Sidebar: **Settings → Tool Offload**

![Settings → Tool Offload (Keep Foreground / Auto Offload to Background)](https://img.alicdn.com/imgextra/i3/O1CN01ocSEijuHpkC3FPfU_!!6000000000685-2-tps-1600-1000.png)

Configure the default action when a tool reaches its offload deadline:

- **Keep Foreground** (product default) — do not auto-offload when the offload
  countdown ends; the tool keeps running in the chat foreground until it
  finishes or hits its execution timeout.
- **Auto Offload to Background** — when the offload countdown ends, move the
  call to the background so the agent can continue other work.

---

## Security

> Sidebar: **Settings → Security**

![Security](https://img.alicdn.com/imgextra/i4/O1CN01B9x5NxvxPiC3FPfU_!!6000000005334-2-tps-1600-1000.png)

Tabs for **tool guard**, **file guard**, **skill scanner**, etc.: control
dangerous-tool parameter blocking, sensitive path access, and skill package
scanning policy.

Click **Save** after changing toggles or rules. Details: [Security](./security).

---

## Token Usage

> Sidebar: **Settings → Token Usage**

![Sample usage trends by model and token type](https://img.alicdn.com/imgextra/i1/O1CN01Y2BQWEzoc2E3FPfU_!!6000000001057-2-tps-1600-1000.png)

In **Trends**, select a date range to update the statistics. The summary shows LLM calls, prompt and completion tokens, cache-hit tokens, and the cache hit rate. Scroll down for breakdowns by model, date, and agent.

Switch to **Activity** and select a year to see daily usage on a heatmap. Both screenshots use sample data.

![Annual heatmap of daily token usage](https://img.alicdn.com/imgextra/i4/O1CN01HExoJmPAX3D3FPfU_!!6000000003481-2-tps-1600-1000.png)

**Query via chat:**
Ask e.g. "How many tokens have I used?" or "Show token usage." The agent calls
`get_token_usage` and returns stats.

> Data is stored in `~/.qwenpaw/token_usage.json`. Override the filename with
> `QWENPAW_TOKEN_USAGE_FILE`. See [Config — Environment variables](./config#environment-variables).

---

## Voice transcription

> Sidebar: **Settings → Voice transcription**

![Voice transcription](https://img.alicdn.com/imgextra/i3/O1CN01fo8QlBC5R6D3FPfU_!!6000000005925-2-tps-1600-1000.png)

Configure how **voice/audio from channels** is handled before it reaches the
model (same settings apply to voice input in chat and channel voice messages).

- **Audio mode** — **Auto**: transcribe per settings below, then send text
  (works for most models). **Native**: send audio as an attachment (only for
  models that support audio).
- **Transcription backend** — **Off**; **Whisper API**; **Local Whisper**.

**Whisper API setup:**

1. Add an OpenAI-compatible provider under [Models](#models).
2. Make sure the provider supports `audio/transcriptions` and has a valid API
   key.
3. Return here and select that provider as the Whisper API backend.

**Local Whisper setup:**

1. Install `ffmpeg` with your system package manager.
2. Install the optional Python dependency in the environment that runs QwenPaw:
   `pip install "qwenpaw[whisper]"`.
3. Restart QwenPaw, then select **Local Whisper** here.

Verify the local installation with:

```bash
ffmpeg -version
python -c "import whisper; print('openai-whisper installed')"
```

**Save** applies to newly received audio. Follow on-page help for details.

---

## Quick Reference

| Page                  | Sidebar path                   | What you can do                                |
| --------------------- | ------------------------------ | ---------------------------------------------- |
| Chat                  | Chat → Chat                    | Chat, voice, attachments, sessions             |
| Inbox                 | Inbox → Inbox                  | Approvals, results, mail events and access     |
| Channels              | Control → Channels             | Enable/disable, credentials                    |
| Sessions              | Control → Sessions             | Filter, rename, delete                         |
| Cron Jobs             | Control → Cron Jobs            | Create/edit/delete, run now                    |
| Heartbeat             | Control → Heartbeat            | Interval, delivery target, active hours        |
| Files                 | Workspace → Files              | Persona files, memory, upload/download         |
| Skills                | Workspace → Skills             | Enable/disable, create/zip/URL/market add      |
| Tools                 | Workspace → Tools              | Toggle built-in tools by name                  |
| MCP                   | Settings → MCP                 | MCP clients                                    |
| Configuration         | Workspace → Configuration      | Iterations, context, retries, compaction, etc. |
| Agent management      | Settings → Agent management    | CRUD agents, enable/disable                    |
| Models                | Settings → Models              | Providers, local models, active model          |
| Skill pool            | Settings → Skill pool          | Built-in and shared reusable skills            |
| Environment Variables | Settings → Environments        | Keys for tools/skills                          |
| Tool Offload          | Settings → Tool Offload        | Default policy: Keep Foreground / Auto Offload |
| Security              | Settings → Security            | Tool guard, skill scan, file guard             |
| Token Usage           | Settings → Token Usage         | Usage by date/model                            |
| Voice transcription   | Settings → Voice transcription | Audio mode, Whisper API/local                  |

---

## Community account connection

Under **Settings → Community & Messages**, enter your Platform account and password and select **Save and connect**. Replacement credentials are validated before changing the existing connection. Leaving the password blank reuses the saved password only for the same account. Disconnecting pauses automatic login; **Forget saved credentials** removes the stored account and password.

Credentials are encrypted in `SECRET_DIR/community_credentials.json`. They are not exported to tool process environments or exposed in general environment settings. The credential file and encryption key reside in the private directory protected by File Guard; POSIX permissions are `0600` for the file and `0700` for the directory. File Guard does not provide OS-level isolation against arbitrary code running as the same user. Keep it enabled and use an appropriate sandbox for untrusted tools.

Persist the private directory and its key when recreating Docker containers, and retain the working directory to preserve the existing connection state. Save and update community credentials through the settings page; deployment environment variables are not used for login.

Password login relies on the deployment entry point and existing QwenPaw access controls. It does not add a separate local-login requirement, backend HTTPS check, or Hub origin header requirement. Users accessing an instance through an authenticated gateway such as AgentScope Platform can use the password form directly; Docker port mapping and proxy forwarding do not disable it. Self-hosted deployments should protect instance access at the entry point and use HTTPS to protect credentials in transit. Browser authorization still requires the computer running QwenPaw.

Password submissions require `Content-Type: application/json`; plain-text and form submissions are rejected to prevent cross-site login requests that bypass CORS preflight. Keep `QWENPAW_CORS_ORIGINS` unset for a same-origin web console, or list only trusted frontend origins when cross-origin access is needed. Do not allow arbitrary origins or `*` in QwenPaw or the gateway's CORS policy. Gateway authentication alone does not prevent login CSRF when a browser automatically supplies its login cookies.

---

## Related Pages

- [Config & working directory](./config) — Config fields, providers, env vars
- [Channels](./channels) — Per-channel setup and credentials
- [Skills](./skills) — Built-in skills and custom skills
- [Mailbox Management](./mailbox) — Connect, triage, and control mail access
- [Browser](./browser) — Browser tool tracks, identities, and settings
- [Chrome extension](./chrome) — Connect QwenPaw to your own Chrome
- [Heartbeat](./heartbeat) — Heartbeat configuration
- [Context](./context) — Compaction and context
- [Security](./security) — Web login, tool guard, file guard
- [CLI](./cli) — Command-line reference
- [Multi-Agent](./multi-agent) — Multi-agent setup, management, collaboration
- [Mobile Web App](./mobile) — Platform connection, phone sign-in, and home-screen installation
