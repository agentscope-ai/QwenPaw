# Config & Working Directory

This page covers:

- **Directory structure** — Where files are stored and the purpose of each directory
- **Environment variables** — How to customize paths and behavior
- **Configuration files** — Complete field description for `config.json` and `agent.json`

From **v0.1.0**, QwenPaw supports **multi-agent**. Configuration is split into two layers:

1. **Global config** (`config.json`) — Model providers, agent list, global settings
2. **Agent config** (`agent.json`) — Independent config for each agent (channels, heartbeat, tools, etc.)

---

## Directory Structure

The default working directory is `~/.qwenpaw`. After running `qwenpaw init`, the complete structure looks like:

```
$QWENPAW_WORKING_DIR/                      # Default ~/.qwenpaw
├── config.json                          # Global config
├── workspaces/
│   ├── default/                         # Default agent workspace
│   │   ├── agent.json                   # Agent config
│   │   ├── chats.json                   # Conversation history
│   │   ├── jobs.json                    # Cron jobs
│   │   ├── token_usage.json             # Token usage records
│   │   ├── AGENTS.md                    # Persona file
│   │   ├── SOUL.md                      # Persona file
│   │   ├── PROFILE.md                   # Persona file
│   │   ├── BOOTSTRAP.md                 # Initial setup guide (auto-deleted after completion)
│   │   ├── MEMORY.md                    # Long-term memory
│   │   ├── MAIL_TRIAGE.md               # Automatic mail triage rules (created with mail config)
│   │   ├── CONTACTS.md                  # Mail contacts (created with mail config)
│   │   ├── credentials.yaml             # Encrypted credential store (including mail credentials)
│   │   ├── mail_access_control.json     # Mail allow/block/pending senders
│   │   ├── mail_state/                  # Mail monitor, thread, and label state
│   │   ├── drivers/mcp/qwenpawmail.yaml # Generated mail MCP driver card
│   │   ├── skills/                      # Workspace-local skills
│   │   ├── skill.json                   # Skill enabled state and config
│   │   ├── memory/                      # Daily memory files
│   │   ├── .browser-profile/            # Browser persistent profile (unified browser)
│   │   └── browser/                     # Browser user data (legacy implementation)
│   └── abc123/                          # Other agent workspace
│       └── ...
└── skill_pool/                          # Local shared skill pool
    ├── skill.json                       # Pool metadata
    └── ...

$QWENPAW_SECRET_DIR/                       # Default ~/.qwenpaw.secret
├── providers.json                       # Model provider config and API keys
└── envs.json                            # Environment variables
```

> **Path explanation:** `$QWENPAW_WORKING_DIR` and `$QWENPAW_SECRET_DIR` are environment variables, with default values of `~/.qwenpaw` and `~/.qwenpaw.secret` respectively. They can be customized via environment variables, see "Environment Variables" section below.

### Directory Explanation

**Global Directory (`~/.qwenpaw/`)**

| File / Directory | Purpose                                               |
| ---------------- | ----------------------------------------------------- |
| `config.json`    | Global config (model providers, env vars, agent list) |
| `workspaces/`    | All agent workspace directories                       |

**Agent Workspace (`~/.qwenpaw/workspaces/{agent_id}/`)**

| File / Directory           | Purpose                                                                       |
| -------------------------- | ----------------------------------------------------------------------------- |
| `agent.json`               | Agent config (channels, heartbeat, tools, skills, MCP, etc.)                  |
| `chats.json`               | Conversation history                                                          |
| `jobs.json`                | Cron job list                                                                 |
| `token_usage.json`         | Token usage records                                                           |
| `AGENTS.md`                | Persona file (see [Agent Persona](./persona))                                 |
| `SOUL.md`                  | Persona file (see [Agent Persona](./persona))                                 |
| `PROFILE.md`               | Persona file (see [Agent Persona](./persona))                                 |
| `BOOTSTRAP.md`             | Initial setup guide (auto-deleted after completion)                           |
| `MEMORY.md`                | Long-term memory (see [Memory](./memory))                                     |
| `MAIL_TRIAGE.md`           | Automatic mail triage and safety rules                                        |
| `CONTACTS.md`              | Known mail contacts and relationship context                                  |
| `credentials.yaml`         | Encrypted workspace credential store, including mail secrets                  |
| `mail_access_control.json` | Mail allowlist, blocklist, pending senders, and approved-message replay queue |
| `mail_state/`              | Mail monitor, thread index, and custom label state                            |
| `skills/`                  | Skills available in this workspace                                            |
| `skill.json`               | Skill enabled state, channel routing, and config                              |
| `memory/`                  | Daily memory files (see [Memory](./memory))                                   |
| `.browser-profile/`        | Browser persistent profile (see [Browser](./browser))                         |
| `browser/`                 | Browser user data of the legacy implementation                                |

> **Persona files:** Agent behavior and personality are defined by persona files. Running `qwenpaw init` automatically creates template files based on your chosen language (`zh` / `en` / `ru`). For detailed explanation and management, see [Agent Persona](./persona).

> **Multi-Agent:** See the [Multi-Agent](./multi-agent) documentation for details.

---

## Environment Variables

You can customize paths and behavior via environment variables:

**Path-related:**

| Variable                   | Default             | Description                                                                                                                                                                                                                                                                              |
| -------------------------- | ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `QWENPAW_WORKING_DIR`      | `~/.qwenpaw`        | Working directory root path                                                                                                                                                                                                                                                              |
| `QWENPAW_SECRET_DIR`       | `~/.qwenpaw.secret` | Sensitive data directory (stores `providers.json` and `envs.json`). Docker default is `/app/working.secret`                                                                                                                                                                              |
| `QWENPAW_KEYRING_ACCOUNT`  | _(auto)_            | OS keychain account name for the master key. Defaults to `master_key`; when `QWENPAW_WORKING_DIR`/`QWENPAW_SECRET_DIR` are set (e.g. a dev checkout) it auto-derives a per-install account so a dev install never overwrites the stable install's key. Set explicitly to name a profile. |
| `QWENPAW_CONFIG_FILE`      | `config.json`       | Config file name (relative to `QWENPAW_WORKING_DIR`)                                                                                                                                                                                                                                     |
| `QWENPAW_HEARTBEAT_FILE`   | `HEARTBEAT.md`      | Heartbeat file name (relative to agent workspace)                                                                                                                                                                                                                                        |
| `QWENPAW_JOBS_FILE`        | `jobs.json`         | Cron jobs file name (relative to agent workspace)                                                                                                                                                                                                                                        |
| `QWENPAW_CHATS_FILE`       | `chats.json`        | Conversation history file name (relative to agent workspace)                                                                                                                                                                                                                             |
| `QWENPAW_TOKEN_USAGE_FILE` | `token_usage.json`  | Token usage record file name (relative to agent workspace)                                                                                                                                                                                                                               |

**Other configuration:**

| Variable                               | Default         | Description                                                                                                                                                                                                     |
| -------------------------------------- | --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `QWENPAW_LOG_LEVEL`                    | `info`          | Log level (`debug` / `info` / `warning` / `error` / `critical`)                                                                                                                                                 |
| `QWENPAW_LOG_MAX_SIZE`                 | `5MiB`          | Maximum active log size; accepts bytes or suffixes such as `10MB` and `1GiB`                                                                                                                                    |
| `QWENPAW_LOG_MAX_BACKUPS`              | `3`             | Number of rotated log backups to retain; `0` disables backups                                                                                                                                                   |
| `QWENPAW_MEMORY_COMPACT_THRESHOLD`     | `100000`        | Character threshold to trigger memory compaction                                                                                                                                                                |
| `QWENPAW_MEMORY_COMPACT_KEEP_RECENT`   | `3`             | Number of recent messages to keep after compaction                                                                                                                                                              |
| `QWENPAW_MEMORY_COMPACT_RATIO`         | `0.7`           | Threshold ratio for triggering compaction (relative to context window size)                                                                                                                                     |
| `QWENPAW_REMOTE_IMAGE_DOWNLOAD_MAX_MB` | `50`            | Remote image download limit for `view_image` in MiB. Any positive integer is accepted; invalid/nonpositive values use the default                                                                               |
| `QWENPAW_MAX_IMAGE_PIXELS`             | unset           | Maximum inline-image pixel count (`width * height`) used for request-time proportional resizing. Unset, empty, or `0` disables resizing; invalid or negative values fail the request with a configuration error |
| `QWENPAW_CONSOLE_STATIC_DIR`           | _(auto-detect)_ | Console frontend static files path                                                                                                                                                                              |
| `QWENPAW_QUERY_ERROR_DUMP_DIR`         | _(system temp)_ | Directory for `qwenpaw_query_error_*.json` files, created as needed.                                                                                                                                            |

Each failed query writes its own dump with the exception, its traceback, the session, user, channel and model, and the request parameters. Dumps leave out the message content and the agent state; use `/dump_history` to export a conversation. After each new dump, QwenPaw keeps the newest dumps, up to 1000 files totalling at most 50 MiB.

When resizing is enabled, an image that requires resizing but cannot be processed fails the request with an explicit error. The original image is not sent as a fallback.

**LLM streaming timeouts:**

| Variable                                   | Default | Description                                                                                                                        |
| ------------------------------------------ | ------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `QWENPAW_LLM_STREAM_FIRST_CONTENT_TIMEOUT` | `30`    | Shared budget per attempt for upstream request startup and the first content-bearing chunk; `0` disables the first-content timeout |
| `QWENPAW_LLM_STREAM_IDLE_TIMEOUT`          | `30`    | Maximum cumulative upstream wait between content-bearing chunks after the first content arrives; `0` disables this idle timeout    |

The two streaming timeouts count only upstream wait time, excluding rate-limiter queueing and pauses caused by downstream consumer backpressure. A rate-limiter acquire still pending after about 10 seconds logs one warning with the model, elapsed wait, and limiter state. Empty control chunks neither switch phases nor restore a timeout budget. Environment variables are read at process startup, so restart QwenPaw after changing them.

**Security & Authentication:**

| Variable                     | Default | Description                                        |
| ---------------------------- | ------- | -------------------------------------------------- |
| `QWENPAW_AUTH_ENABLED`       | `false` | Whether to enable Web console login authentication |
| `QWENPAW_AUTH_USERNAME`      | -       | Admin username for auto-registration (optional)    |
| `QWENPAW_AUTH_PASSWORD`      | -       | Admin password for auto-registration (optional)    |
| `QWENPAW_TOOL_GUARD_ENABLED` | `true`  | Whether to enable tool guard                       |
| `QWENPAW_SKILL_SCAN_MODE`    | `warn`  | Skill scanning mode (`block` / `warn` / `off`)     |

Example — use a different working dir for this shell:

```bash
export QWENPAW_WORKING_DIR=/home/me/my_qwenpaw
qwenpaw app
```

Config, HEARTBEAT, jobs, memory, etc. will be read/written under
`/home/me/my_qwenpaw`.

---

## Configuration File Structure

Starting from **v0.1.0**, configuration is split into two layers:

1. **Global config** - `~/.qwenpaw/config.json` (providers, environment variables, agent list)
2. **Agent config** - `~/.qwenpaw/workspaces/{agent_id}/agent.json` (per-agent settings)

QwenPaw serializes agent configuration writes within its single server
process and rejects saves based on an older on-disk snapshot. Atomic file
replacement prevents partial JSON. External editors do not participate in
this lock, so changes made during the final validation-and-replace interval
are outside the strict consistency guarantee; reload before retrying a 409
conflict.

### Global config.json

Stores globally shared configuration:

```json
{
  "agents": {
    "active_agent": "default",
    "profiles": {
      "default": {
        "id": "default",
        "name": "Default Agent",
        "description": "Default workspace agent",
        "enabled": true
      },
      "abc123": {
        "id": "abc123",
        "name": "Code Assistant",
        "description": "Focuses on code review and development",
        "enabled": true
      }
    }
  },
  "last_api": {
    "host": "127.0.0.1",
    "port": 8088
  },
  "show_tool_details": true
}
```

**Global config.json field descriptions:**

| Field                 | Type           | Default             | Description                                                  |
| --------------------- | -------------- | ------------------- | ------------------------------------------------------------ |
| `agents.active_agent` | string         | `"default"`         | Currently active agent ID                                    |
| `agents.profiles`     | object         | `{}`                | Agent profile references (key is agent_id)                   |
| `last_api.host`       | string \| null | `null`              | Host address from last `qwenpaw app` start                   |
| `last_api.port`       | int \| null    | `null`              | Port from last `qwenpaw app` start                           |
| `show_tool_details`   | bool           | `true`              | Whether to show tool call/return details in channel messages |
| `user_timezone`       | string         | _(system timezone)_ | IANA timezone name (e.g., `"Asia/Shanghai"`)                 |

**`agents.profiles[agent_id]` reference fields:**

| Field           | Type   | Required | Description                                                                   |
| --------------- | ------ | -------- | ----------------------------------------------------------------------------- |
| `id`            | string | Yes      | Agent unique identifier                                                       |
| `name`          | string | Yes      | Agent display name                                                            |
| `description`   | string | No       | Agent description (used for multi-agent collaboration)                        |
| `enabled`       | bool   | Yes      | Whether to enable this agent                                                  |
| `workspace_dir` | string | No       | Workspace path (optional, defaults to `$QWENPAW_WORKING_DIR/workspaces/{id}`) |

> **Backward compatibility:** The global config.json still supports `channels`, `mcp`, `tools`, `security` and other fields for backward compatibility with older versions. In multi-agent mode, these configurations should be set in each agent's `agent.json`.
>
> **Configuration priority:** The agent's `agent.json` takes precedence over the global `config.json`. When the same field is configured in both places, the system uses the value from `agent.json`. For multi-agent mode, it's recommended to put all configurations in each agent's `agent.json`.

> **Model provider configuration** is stored in `$QWENPAW_SECRET_DIR/providers.json` (default `~/.qwenpaw.secret/providers.json`).
> **Environment variables** are stored in `$QWENPAW_SECRET_DIR/envs.json` (default `~/.qwenpaw.secret/envs.json`).

### Agent config (agent.json)

Each agent has an independent `agent.json` in its workspace directory (`~/.qwenpaw/workspaces/{agent_id}/`) that stores all of its configuration (channels, tools, heartbeat, MCP, security, etc.). This allows different agents to have completely different configurations without interfering with each other.

```json
{
  "id": "default",
  "name": "Default Agent",
  "description": "Default workspace agent",
  "workspace_dir": "",
  "channels": {
    "console": {
      "enabled": true,
      "bot_prefix": ""
    },
    "dingtalk": {
      "enabled": false,
      "bot_prefix": "",
      "client_id": "",
      "client_secret": ""
    }
  },
  "mcp": {
    "clients": {
      "filesystem": {
        "name": "Filesystem Access",
        "enabled": true,
        "command": "npx",
        "args": [
          "-y",
          "@modelcontextprotocol/server-filesystem",
          "/path/to/folder"
        ]
      }
    }
  },
  "heartbeat": {
    "enabled": false,
    "every": "30m",
    "target": "main",
    "timeoutSeconds": 300,
    "activeHours": null
  },
  "mail": {
    "is_new_account": false,
    "credential": {
      "name": "alex",
      "domain": "163.com",
      "provider": ""
    },
    "push": {
      "mode": "agent_all",
      "rules": [],
      "poll_interval_seconds": 120,
      "access_control_enabled": true
    }
  },
  "running": {
    "max_iters": 50,
    "llm_retry_enabled": true,
    "llm_max_retries": 3,
    "llm_backoff_base": 1.0,
    "llm_backoff_cap": 10.0,
    "max_input_length": 131072
  },
  "active_model": null,
  "language": "en",
  "system_prompt_files": ["AGENTS.md", "SOUL.md", "PROFILE.md"],
  "tools": {
    "builtin_tools": {}
  },
  "security": {
    "tool_guard": {
      "enabled": true,
      "shell_evasion_checks": {
        "command_substitution": false,
        "obfuscated_flags": false,
        "backslash_escaped_whitespace": false,
        "backslash_escaped_operators": false,
        "newlines": false,
        "comment_quote_desync": false,
        "quoted_newline": false
      }
    },
    "file_guard": {
      "enabled": true
    },
    "skill_scanner": {
      "mode": "warn"
    },
    "allow_no_auth_hosts": ["127.0.0.1", "::1"]
  }
}
```

> **Note:** The complete field list and descriptions are provided in the sections below. Agent configuration can be managed in the Console or by directly editing the `agent.json` file.

---

### agent.json Field Reference

#### `channels` — Messaging channel configs

Each channel has common fields (like `enabled`, `bot_prefix`, access control policies, etc.) and channel-specific fields (like DingTalk's `client_id`, `client_secret`).

**Supported channels:**

- **console** — Console (enabled by default)
- **dingtalk** — DingTalk
- **feishu** — Feishu/Lark
- **discord** — Discord
- **telegram** — Telegram
- **qq** — QQ bot
- **imessage** — iMessage (macOS only)
- **mattermost** — Mattermost
- **matrix** — Matrix
- **wecom** — WeCom (WeChat Work)
- **wechat** — WeChat Personal (iLink)
- **xiaoyi** — Huawei XiaoYi
- **mqtt** — MQTT
- **voice** — Voice

> **Complete configuration:** Common fields, channel-specific fields (like DingTalk's `client_id`, Feishu's `app_id`), and detailed configuration steps for each channel are documented in [Channels](./channels).

Management: Console (Agent → Channels) or directly edit `agent.json`.

> **Hot reload:** The system automatically detects `agent.json` changes every 2 seconds. After modifying channel config, it will auto-reload without restart.

---

#### `mcp` — MCP client configuration

MCP (Model Context Protocol) allows agents to connect to external services (like Filesystem, Git, SQLite MCP servers, etc.).

Each MCP client includes name, enabled state, transport method (stdio/HTTP/SSE), startup command or URL, and other fields.

> **Complete configuration:** Full field descriptions, config formats, examples, and usage for MCP clients are documented in [MCP](./mcp).

Management: Console (Agent → MCP) or directly edit `agent.json`.

---

#### `mail` — Mailbox configuration

Mailbox configuration is available only for the native QwenPaw backend. Prefer
**Settings → Agent management → Email Management** in the Console so QwenPaw
also creates the qwenpawmail MCP driver card and workspace files.

| Field                         | Type           | Default     | Description                                                                                                                |
| ----------------------------- | -------------- | ----------- | -------------------------------------------------------------------------------------------------------------------------- |
| `is_new_account`              | bool           | `false`     | `false` connects an existing account; `true` describes a dedicated agent mailbox awaiting registration                     |
| `credential.name`             | string         | `""`        | Mailbox local part before `@`                                                                                              |
| `credential.domain`           | string         | `"163.com"` | Mail domain                                                                                                                |
| `credential.auth_code`        | string         | `""`        | Write-only authorization code, app password, or mailbox login password; encrypted and excluded from reads and `agent.json` |
| `credential.password`         | string         | `""`        | Legacy dedicated-mailbox registration field retained for migration only; the current flow does not store it                |
| `credential.phone_number`     | string         | `""`        | Legacy dedicated-mailbox registration field retained for migration only; the current flow does not store it                |
| `credential.provider`         | string         | `""`        | Legacy enterprise custom-domain compatibility field; the current managed UI does not offer enterprise mail setup           |
| `push`                        | object \| null | `null`      | New-mail monitor config; omit or set to `null` to keep the monitor stopped                                                 |
| `push.mode`                   | string         | `"off"`     | `off` or `agent_all`; `rules_only` and `rules_then_agent` are compatibility modes for older configs                        |
| `push.rules`                  | array          | `[]`        | Deterministic new-mail rules retained for older configs                                                                    |
| `push.poll_interval_seconds`  | int            | `120`       | Polling interval after IMAP IDLE failure; runtime minimum is 10 seconds                                                    |
| `push.access_control_enabled` | bool           | `false`     | Check sender allowlist, blocklist, and pending state before automatic processing                                           |

Each `push.rules` entry has `field` (`from` / `content` / `keyword`, with
`subject` as a legacy alias), `contains`, `action` (`mark_read` / `move` /
`notify` / `wake_agent`), and `param`. The current Console focuses on **Off** and
**Wake the agent for every email**. Existing rule modes continue to load but are
not the recommended setup path for new configurations.

The public mailbox identity and automatic-processing settings are stored in
`agent.json`. `auth_code`, `password`, and `phone_number` are write-only secrets:
QwenPaw excludes them from public configuration and encrypts them in the
workspace's `credentials.yaml`. `drivers/mcp/qwenpawmail.yaml` stores only a
credential reference, which is resolved when the MCP subprocess starts. Do not
assume that a missing `auth_code` in the API or `agent.json` means no credential
is configured, and do not write credentials directly into these public files.
See [Mailbox Management and Automation](./mailbox) for setup, automation, and
provider details.

---

#### `heartbeat` — Heartbeat configuration

Heartbeat is a scheduled self-check feature that executes tasks from `HEARTBEAT.md` at regular intervals.

| Field            | Type           | Default  | Description                                                                                                  |
| ---------------- | -------------- | -------- | ------------------------------------------------------------------------------------------------------------ |
| `enabled`        | bool           | `false`  | Whether to enable heartbeat feature                                                                          |
| `every`          | string         | `"30m"`  | Run interval. Supports `Nh`, `Nm`, `Ns` combos, e.g. `"1h"`, `"30m"`, `"2h30m"`, `"90s"`                     |
| `target`         | string         | `"main"` | `"main"` = run in main session only; `"last"` = dispatch result to the last channel/user that sent a message |
| `timeoutSeconds` | int            | `300`    | Maximum execution time for one heartbeat run, in seconds. Valid range: `1`–`3600`                            |
| `activeHours`    | object \| null | `null`   | Optional time window (if set, heartbeat only runs during this period)                                        |

**`heartbeat.activeHours`** (when not null):

| Field   | Type   | Default   | Description                 |
| ------- | ------ | --------- | --------------------------- |
| `start` | string | `"08:00"` | Start time (HH:MM, 24-hour) |
| `end`   | string | `"22:00"` | End time (HH:MM, 24-hour)   |

See [Heartbeat](./heartbeat) for detailed guide.

---

#### `running` — Runtime configuration

Controls agent runtime behavior, retry strategies, context management, and memory configuration.

**Basic Runtime:**

| Field                        | Type  | Default | Description                                                                                                                                                                                                                      |
| ---------------------------- | ----- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `max_iters`                  | int   | `100`   | Maximum number of reasoning-acting iterations for ReAct agent (must be ≥ 1)                                                                                                                                                      |
| `shell_command_timeout`      | float | `60.0`  | Default timeout in seconds for `execute_shell_command`. The LLM may still override this per-call via the timeout parameter                                                                                                       |
| `shell_command_executable`   | str   | `""`    | Path to the shell used by `execute_shell_command` on Unix/macOS (e.g. `/bin/bash`, `/bin/zsh`). On Windows, supports `powershell.exe` / `pwsh.exe`. When empty, falls back to `$SHELL`, then `/bin/sh` (or `cmd.exe` on Windows) |
| `auto_continue_on_text_only` | bool  | `false` | When enabled, the agent automatically retries up to two extra reasoning passes if the model responds with text but no tools                                                                                                      |

**LLM Retry & Rate Limiting:**

| Field                   | Type  | Default | Description                                                                                           |
| ----------------------- | ----- | ------- | ----------------------------------------------------------------------------------------------------- |
| `llm_retry_enabled`     | bool  | `true`  | Whether to auto-retry transient LLM API failures such as rate limits, timeouts, and connection errors |
| `llm_max_retries`       | int   | `3`     | Maximum retry attempts for transient LLM API failures (must be ≥ 1)                                   |
| `llm_backoff_base`      | float | `1.0`   | Base delay in seconds for exponential retry backoff (must be ≥ 0.1)                                   |
| `llm_backoff_cap`       | float | `10.0`  | Maximum backoff delay cap in seconds (must be ≥ 0.5 and greater than or equal to `llm_backoff_base`)  |
| `llm_max_concurrent`    | int   | `10`    | Maximum concurrent LLM calls (shared across all agents)                                               |
| `llm_max_qpm`           | int   | `600`   | Maximum queries per minute (QPM). 0 = no limit                                                        |
| `llm_rate_limit_pause`  | float | `5.0`   | Global pause duration in seconds after receiving a 429 rate limit response                            |
| `llm_rate_limit_jitter` | float | `1.0`   | Random jitter range in seconds added to rate limit pause to avoid thundering herd                     |
| `llm_acquire_timeout`   | float | `300.0` | Maximum timeout in seconds to wait for acquiring a rate limit slot                                    |

**Context Management:**

| Field                      | Type   | Default         | Description                                                             |
| -------------------------- | ------ | --------------- | ----------------------------------------------------------------------- |
| `max_input_length`         | int    | `131072` (128K) | Maximum input length (tokens) for model context window (must be ≥ 1000) |
| `history_max_length`       | int    | `10000`         | Maximum output length (characters) for `/history` command               |
| `context_manager_backend`  | string | `"light"`       | Context manager backend type                                            |
| `memory_manager_backend`   | string | `"remelight"`   | Memory manager backend type                                             |
| `memory_backend_configs`   | object | `{}`            | Per-Agent configuration maps owned by installed memory backend plugins  |
| `light_context_config`     | object | _(see below)_   | Light context manager configuration                                     |
| `reme_light_memory_config` | object | _(see below)_   | ReMeLight memory manager configuration                                  |

**Plugin Memory Backend Configuration (`memory_backend_configs` object):**

Each key is a normalized memory backend ID and each value is that plugin's
configuration object. For example:

```json
{
  "memory_manager_backend": "example-memory",
  "memory_backend_configs": {
    "example-memory": {
      "endpoint": "https://memory.example.com",
      "api_key": "secret"
    }
  }
}
```

QwenPaw keeps these settings per Agent. When the corresponding plugin is
installed, its Pydantic schema validates and normalizes the object before it is
saved. Fields declared by the plugin as secrets are returned as `"***"` by the
running-config API, and submitting that mask preserves the existing value.
Selecting an unregistered backend is rejected instead of falling back to a
different memory store. See [Long-Term Memory](./memory) for the bundled ADBPG
and PowerContext plugin configurations.

**Light Context Configuration (`light_context_config` object):**

| Field                          | Type   | Default    | Description                                                  |
| ------------------------------ | ------ | ---------- | ------------------------------------------------------------ |
| `dialog_path`                  | string | `"dialog"` | Dialog persistence directory (relative to working dir)       |
| `token_count_estimate_divisor` | float  | `4.0`      | Divisor for byte-based token estimation (byte_len / divisor) |

**Light Context Compaction (`light_context_config.context_compact_config` object):**

| Field                     | Type  | Default | Description                                                               |
| ------------------------- | ----- | ------- | ------------------------------------------------------------------------- |
| `enabled`                 | bool  | `true`  | Whether to enable automatic context compaction                            |
| `compact_threshold_ratio` | float | `0.8`   | Threshold ratio (relative to `max_input_length`) that triggers compaction |
| `reserve_threshold_ratio` | float | `0.1`   | Ratio of recent context to preserve after compaction for continuity       |

**Decision model compaction (`light_context_config.decision_compact_config` object):**

Optional enhancement for both Scroll and native compression. Uses the agent decision model, falling back to the global
default decision model. Independent of long-term memory and the chat decision toggle; requires automatic context compaction.

| Field                      | Type  | Default | Description                                                      |
| -------------------------- | ----- | ------- | ---------------------------------------------------------------- |
| `enabled`                  | bool  | `false` | Enable relevance-based tool-result previews                      |
| `drop_threshold`           | float | `0.1`   | Maximum relevance probability for shortening a result, 0–1       |
| `preserve_recent_messages` | int   | `6`     | Recent messages to preserve; the active turn is always protected |
| `preview_chars`            | int   | `300`   | Preview characters, excluding recovery instructions              |
| `total_timeout_seconds`    | float | `30`    | Total pass timeout, greater than 0 and at most 300 seconds       |
| `max_state_tokens`         | int   | `25000` | Positive ReMe estimate for decision state                        |
| `max_request_tokens`       | int   | `30000` | Positive ReMe estimate for each complete request                 |
| `evidence_chars`           | int   | `2000`  | Positive excerpt character limit per tool result                 |
| `max_concurrency`          | int   | `4`     | Concurrent decision requests, 1–32                               |

See [Decision model compaction](./context#optional-decision-model-compaction) for recovery and fallback behavior.

**Light Tool Result Pruning (`light_context_config.tool_result_pruning_config` object):**

| Field                          | Type | Default | Description                                                                                                 |
| ------------------------------ | ---- | ------- | ----------------------------------------------------------------------------------------------------------- |
| `enabled`                      | bool | `true`  | Whether to enable tool result pruning                                                                       |
| `pruning_recent_n`             | int  | `2`     | Number of recent tool-result-bearing messages kept at the recent preview threshold before scroll compaction |
| `pruning_old_msg_max_bytes`    | int  | `3000`  | Compact preview byte threshold for tool results retained in live context after scroll compaction            |
| `pruning_recent_msg_max_bytes` | int  | `50000` | Recent/execution preview byte threshold for tool results before and shortly after entering context          |
| `offload_retention_days`       | int  | `5`     | Number of days to retain tool result files                                                                  |

**ReMeLight Memory Configuration (`reme_light_memory_config` object):**

| Field                            | Type                     | Default                          | Description                                                                                                                                                                                                                                                                                                                                      |
| -------------------------------- | ------------------------ | -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `metadata_dir`                   | string                   | `"mem_metadata"`                 | Subdirectory for ReMe persistent state                                                                                                                                                                                                                                                                                                           |
| `session_dir`                    | string                   | `"mem_session"`                  | Subdirectory for ReMe source conversation logs used by auto-memory                                                                                                                                                                                                                                                                               |
| `mem_session_dir`                | string                   | `"mem_agent"`                    | Subdirectory for ReMe internal memory-agent sessions                                                                                                                                                                                                                                                                                             |
| `resource_dir`                   | string                   | `"resource"`                     | Raw-asset directory used by Daily Paper and future knowledge workflows                                                                                                                                                                                                                                                                           |
| `daily_dir`                      | string                   | `"memory"`                       | Subdirectory for daily memory                                                                                                                                                                                                                                                                                                                    |
| `digest_dir`                     | string                   | `"digest"`                       | Subdirectory for digest memory                                                                                                                                                                                                                                                                                                                   |
| `auto_memory_inbox_push_enabled` | bool                     | `true`                           | Whether to push Auto-Memory changes and failures to the inbox                                                                                                                                                                                                                                                                                    |
| `auto_dream_inbox_push_enabled`  | bool                     | `true`                           | Whether to push Auto-Dream changes and failures to the inbox                                                                                                                                                                                                                                                                                     |
| `daily_paper_inbox_push_enabled` | bool                     | `true`                           | Whether to push Daily Paper results to the inbox                                                                                                                                                                                                                                                                                                 |
| `auto_fin_inbox_push_enabled`    | bool                     | `true`                           | Whether to push generated Auto Fin reports or failures to the inbox; successful skips are not pushed                                                                                                                                                                                                                                             |
| `auto_memory_interval`           | int \| null              | `5`                              | Auto memory every N user queries. `None` or `<= 0` disables periodic auto memory                                                                                                                                                                                                                                                                 |
| `auto_memory_include_images`     | bool                     | `false`                          | Include conversation images in Auto-Memory when the memory model has confirmed image-input support                                                                                                                                                                                                                                               |
| `auto_memory_generate_tags`      | bool                     | `false`                          | Generate entity tags after Auto-Memory saves a note; adds model calls. Applies to subsequent memory jobs without a restart                                                                                                                                                                                                                       |
| `dream_cron_enabled`             | bool                     | `true`                           | Whether to enable the scheduled dream-based memory optimization job                                                                                                                                                                                                                                                                              |
| `dream_cron`                     | string                   | `"0 23 * * *"`                   | Valid 5-field cron expression for dream-based memory optimization (required when enabled); scheduled runs start after a random delay of 0–60 seconds to avoid simultaneous calls                                                                                                                                                                 |
| `daily_paper_cron_enabled`       | bool                     | `false`                          | Whether to enable the scheduled Daily Paper job                                                                                                                                                                                                                                                                                                  |
| `daily_paper_cron`               | string                   | `"0 9 * * *"`                    | Valid 5-field cron expression for Daily Paper (required when enabled)                                                                                                                                                                                                                                                                            |
| `daily_paper_use_hf_mirror`      | bool                     | `false`                          | Whether to fetch Daily Paper information through the Hugging Face mirror                                                                                                                                                                                                                                                                         |
| `daily_paper_topics`             | string                   | `""`                             | Topics to prioritize when selecting Daily Paper papers                                                                                                                                                                                                                                                                                           |
| `auto_fin_cron_enabled`          | bool                     | `false`                          | Whether to enable the scheduled Auto Fin job                                                                                                                                                                                                                                                                                                     |
| `auto_fin_cron`                  | string                   | `"0 18 * * *"`                   | Valid 5-field cron expression for Auto Fin (required when enabled)                                                                                                                                                                                                                                                                               |
| `auto_fin_topics`                | string                   | `"gold,robotics,semiconductors"` | Comma-separated topics used to filter CLS news                                                                                                                                                                                                                                                                                                   |
| `auto_fin_window_hours`          | float                    | `24`                             | Rolling number of hours of CLS telegraph news to fetch; must be between 1 and 168                                                                                                                                                                                                                                                                |
| `memory_search_enabled`          | bool                     | `true`                           | Whether to expose the `memory_search` tool to the agent; independent from automatic memory search                                                                                                                                                                                                                                                |
| `auto_memory_search_config`      | object                   | _(see below)_                    | Auto memory search configuration                                                                                                                                                                                                                                                                                                                 |
| `embedding_model_config`         | object                   | _(see below)_                    | Embedding model configuration                                                                                                                                                                                                                                                                                                                    |
| `memory_model`                   | object \| string \| null | `null`                           | Optional model slot for memory-writing jobs (auto-memory / auto-dream / Daily Paper / Auto Fin). The canonical form is `{"provider_id": "...", "model": "..."}`; a string is always treated as a bare model name and inherits the main model's provider, including version-tagged names such as `qwen2.5:7b`. Unset uses the agent's main model. |
| `needs_reindex`                  | bool                     | `false`                          | Runtime-maintained flag indicating that the saved vector space changed and a manual index rebuild is required                                                                                                                                                                                                                                    |

Enable **Include images in auto-memory** in the Agent's memory settings to remember visual details. ReMe uses `memory_model`
when set, otherwise the Agent's main model (or the inherited global model); a chat session's temporary model selection does not change it.

When an explicit `memory_model` is configured, it can still run if the main model cannot be constructed; the main model is then omitted from the fallback chain. When both models cannot be constructed, the memory job reports an error. Unset or `null` retains the existing main-model behavior.

Image support must be recognized (`supports_image: true`); unknown capability leaves images disabled. Image jobs retain
only fallback models with confirmed image support, including the Agent's main model when used as a fallback for `memory_model`. The default ReMe
wrapper limit is **5 images per Auto-Memory invocation**, including all conversation turns submitted together.
LLM-backed memory jobs run sequentially, so a long Dream or Daily Paper job can delay Auto-Memory; memory searches remain independent.

> `rebuild_memory_index_on_start` is no longer supported. Rebuild an index only when needed from the Console or the
> maintenance API described in [Rebuilding the Memory Search Index](./memory#runtime-status-and-rebuilding-the-index).

The deprecated `inbox_push_enabled` field is accepted only for migration. Its value initializes any missing per-job
Inbox switches, then the field is excluded from serialized configuration.

**Auto Memory Search Configuration (`reme_light_memory_config.auto_memory_search_config` object):**

| Field         | Type | Default | Description                                              |
| ------------- | ---- | ------- | -------------------------------------------------------- |
| `enabled`     | bool | `false` | Whether to auto search memory on every conversation turn |
| `max_results` | int  | `2`     | Maximum results for auto memory search                   |

**Reranker Configuration (`reme_light_memory_config.reranker_config` object):**

| Field                        | Type   | Default | Description                                                                                |
| ---------------------------- | ------ | ------- | ------------------------------------------------------------------------------------------ |
| `enabled`                    | bool   | `false` | Enable reranking of memory search candidates                                               |
| `base_url`                   | string | `""`    | OpenAI-compatible reranker base URL; required when enabled                                 |
| `model_name`                 | string | `""`    | Reranker model name; required when enabled                                                 |
| `api_key`                    | string | `""`    | API key; must contain non-whitespace characters when enabled                               |
| `candidate_multiplier`       | int    | `3`     | Retrieve N × multiplier candidates before reranking to top N; at least 1                   |
| `timeout`                    | float  | `10.0`  | Per-request timeout in seconds; at least 1                                                 |
| `auto_verify_interval_hours` | int    | `0`     | Minimum hours between automatic verification attempts; `0` disables automatic verification |

The Console's manual verification runs five fixed example queries (password reset, hotel checkout, flour measurement, Mercury, and subscription cancellation). The displayed percentage is the fraction of these examples whose expected document ranks first, not an evaluation of the user's retrieval corpus. An unavailable service fails verification; incomplete relevance scores are reported separately.

Automatic verification is a ReMe service job, registered only for a configured, enabled reranker with a positive `auto_verify_interval_hours`. It follows that ReMe instance's start/close lifecycle, not an application-wide background sweep. Every 30 minutes, with scheduler jitter, the job checks the saved configuration and whether the interval has elapsed; both successful and failed attempts count toward the interval. Attempt cooldowns are process-local and reset after a restart. Setting the interval to `0` turns it off.

Successful probes append results to `reranker_history.json` in the QwenPaw working directory, under an opaque SHA-256 service fingerprint (URL, API key, model and timeout). Plaintext API keys are not stored in history. `GET /workspace/reranker/history` (under the `/api` prefix) takes no fingerprint query parameter: the server resolves the selected agent's saved configuration. Unsaved form edits neither select nor relabel that saved service's history. Historical results alone do not grant a current-session Verified badge.

**Embedding Configuration (`reme_light_memory_config.embedding_model_config` object):**

| Field                  | Type   | Default    | Description                                                                                                         |
| ---------------------- | ------ | ---------- | ------------------------------------------------------------------------------------------------------------------- |
| `backend`              | string | `"openai"` | Embedding backend type: `openai`, `dashscope`, `dashscope_multimodal`, `gemini`, `ollama`                           |
| `api_key`              | string | `""`       | API key for the embedding provider. Required for OpenAI-compatible and Gemini backends                              |
| `base_url`             | string | `""`       | Optional custom API URL for OpenAI-compatible backends. For Ollama, this is passed as the host                      |
| `model_name`           | string | `""`       | Embedding model name (e.g., `"text-embedding-3-small"`)                                                             |
| `dimensions`           | int    | `1024`     | Expected Embedding vector dimensions, used for response validation, indexes, and caches                             |
| `enable_cache`         | bool   | `true`     | Whether to enable embedding cache                                                                                   |
| `use_dimensions`       | bool   | `false`    | Whether the OpenAI backend sends the `dimensions` parameter in API requests                                         |
| `max_cache_size`       | int    | `10000`    | Maximum cache size                                                                                                  |
| `max_input_length`     | int    | `8192`     | Approximate character budget per Embedding input, not an exact token limit                                          |
| `max_batch_size`       | int    | `10`       | Maximum batch size for batch processing                                                                             |
| `health_check_timeout` | float  | `15.0`     | Per-attempt timeout in seconds for Embedding connection tests and ReMe startup health checks; must be in `(0, 300]` |

`use_dimensions` only controls whether OpenAI-compatible requests include the `dimensions` parameter. When it is
disabled, `dimensions` is still used to validate returned vectors and configure indexes and caches, so it must match
the model's actual output dimensions. Disable `use_dimensions` for OpenAI-compatible services, including some vLLM
deployments, that do not support this request parameter.

Each Embedding input is truncated separately before the request according to `max_input_length`. This is a
character-based estimate: Chinese, CJK, and other full-width characters use a more conservative weight with a safety
margin. ReMe does not invoke the model tokenizer to calculate an exact token count.

Vector retrieval is enabled only when the selected backend has the minimum runnable configuration. These conditions are aligned with AgentScope credential requirements:

| Backend                                         | Enable condition                              | Credential mapping              |
| ----------------------------------------------- | --------------------------------------------- | ------------------------------- |
| `openai` / `dashscope` / `dashscope_multimodal` | Both `model_name` and `api_key` are non-empty | `api_key`; optional `base_url`  |
| `gemini`                                        | Both `model_name` and `api_key` are non-empty | `api_key`                       |
| `ollama`                                        | `model_name` is non-empty                     | optional `host` from `base_url` |

When the enable condition is not met, ReMe still keeps keyword indexes and wikilink graph indexes, but the embedding vector index is disabled.

These settings can also be changed in the Console under **Agent → Runtime Config**. Fields read on demand, such as
auto-memory cadence and auto-search limits, apply to later turns after saving. An Embedding save is
transactional: QwenPaw persists the submitted running config, then tries to apply it to the live ReMe runtime. If the
current service fingerprint was successfully tested, the running embedding model can be replaced in place; otherwise
QwenPaw recreates the embedded ReMe application. If neither path succeeds, it rolls back the submitted fields when it
can do so without overwriting a concurrent edit and reports an error. Saving always schedules the normal Agent reload,
so no manual restart is required. An Embedding change is rejected with HTTP `409` while an index rebuild is active.

Changes to `backend`, normalized `base_url`, `model_name`, `dimensions`, or `use_dimensions` set `needs_reindex=true`.
Changing only the API key or cache/batch limits does not. A hot vector-space change clears the Embedding cache, but it
does **not** rebuild existing file vectors automatically. Vector search remains unavailable while BM25 continues to
work. Complete an explicit `scope=embedding` or `scope=all` rebuild in the Console or maintenance API; only a successful
rebuild for the still-current vector-space fingerprint clears `needs_reindex`. To abandon a change that has not yet
been rebuilt, use the Console undo action or call `POST /api/agents/{agentId}/memory/reindex/undo` to restore the
previous configuration that matches the existing vectors. See [Runtime Status and Rebuilding the Index](./memory#runtime-status-and-rebuilding-the-index).

The Console's Embedding **Enabled/Disabled** status is calculated in real time from the current unsaved form. It only
indicates whether the Backend, model name, and required credentials meet the enable conditions above; it does not prove
that the service is reachable or that the draft has been applied to the running agent. **Verified** means a real test
request succeeded. Changes affect runtime state only after the configuration is saved.

---

#### `language` & `system_prompt_files` — Persona file configuration

| Field                 | Type          | Default                                  | Description                                     |
| --------------------- | ------------- | ---------------------------------------- | ----------------------------------------------- |
| `language`            | string        | `"zh"`                                   | Agent language (`zh` / `en` / `ru`)             |
| `system_prompt_files` | array[string] | `["AGENTS.md", "SOUL.md", "PROFILE.md"]` | List of persona files loaded into system prompt |

**Persona files** define agent behavior and personality, stored in the workspace directory. You can:

- Manage persona files in the Console's **Agent → Workspace** page (edit, enable/disable, reorder)
- Directly edit the `system_prompt_files` array to control which files are loaded
- Switch language in the Console's **Agent → Runtime Config** page (overwrites existing persona files)

**Detailed explanation:** See [Agent Persona](./persona) documentation.

---

#### `user_timezone` — User timezone

| Field           | Type   | Default             | Description                                                                                                            |
| --------------- | ------ | ------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `user_timezone` | string | _(system timezone)_ | IANA timezone name (e.g. `"Asia/Shanghai"`, `"America/New_York"`). Defaults to the system timezone detected at startup |

This timezone is used for:

- Displaying the current time in the agent's system prompt
- The `get_current_time` tool
- Default timezone for new cron jobs (CLI and console)
- Heartbeat active hours evaluation

You can also change it via the Console (Agent → Runtime Config).

---

#### `active_model` — Current model in use

Specifies the model used by this agent.

| Field         | Type   | Default | Description                                         |
| ------------- | ------ | ------- | --------------------------------------------------- |
| `provider_id` | string | `""`    | Model provider ID (e.g., `"dashscope"`, `"openai"`) |
| `model`       | string | `""`    | Model name (e.g., `"qwen-max"`, `"gpt-4"`)          |

When `null`, uses the global default model. Can be configured in Console (Agent → Model Settings).

---

#### `approval_level` — Tool execution security level

| Field            | Type   | Default  | Description                                                                                     |
| ---------------- | ------ | -------- | ----------------------------------------------------------------------------------------------- |
| `approval_level` | string | `"AUTO"` | Tool execution security level: `STRICT`, `SMART`, `AUTO`, or `OFF`. See [Security](./security). |

---

#### `tools` — Tool configuration

Controls the built-in tools available to the agent. Each tool can be individually enabled/disabled, configured whether to show to users, and whether to execute asynchronously.

> **Complete configuration:** Detailed field structure, configuration examples, etc. for tools are documented in [MCP & Built-in Tools](./mcp).

Management: Console (Agent → Tool Config) or directly edit `agent.json`.

---

#### `security` — Security configuration

Contains three protection modules:

- **`tool_guard`** — Tool guard (runtime detection of dangerous commands and injection attacks)
- **`file_guard`** — File guard (protects sensitive file access)
- **`skill_scanner`** — Skill scanner (scans for malicious code before enabling skills)

Top-level field:

| Field                 | Type     | Default                | Description                                                                    |
| --------------------- | -------- | ---------------------- | ------------------------------------------------------------------------------ |
| `allow_no_auth_hosts` | string[] | `["127.0.0.1", "::1"]` | IP whitelist that bypasses web authentication. Localhost is allowed by default |

> **Complete configuration:** Detailed field descriptions, security rules, custom rule configuration, etc. for each module are documented in [Security](./security).

Management: Console (Settings → Security Config) or directly edit `agent.json`.

---

#### `state/last_dispatch.json` — Last message dispatch state

Records the last user message source, used for sending messages when heartbeat `target = "last"`.
This runtime state lives in the agent workspace and is not part of
`agent.json` configuration.

| Field        | Type   | Default | Description                                   |
| ------------ | ------ | ------- | --------------------------------------------- |
| `channel`    | string | `""`    | Channel name (e.g. `"discord"`, `"dingtalk"`) |
| `user_id`    | string | `""`    | User ID in that channel                       |
| `session_id` | string | `""`    | Session/conversation ID                       |

It is updated atomically by the system; no manual configuration is needed.

---

## Model Providers

QwenPaw needs an LLM provider to work. You can set it up in three ways:

- **`qwenpaw init`** — interactive wizard, the easiest way
- **Console UI** — in Settings → Models page
- **API** — `PUT /api/models/{id}/config` and `PUT /api/models/active`

The `qwenpaw-local` provider is registered by the optional `local-llamacpp` plugin; it is not a built-in provider. See [QwenPaw Local setup](./models#QwenPaw-Local-llamacpp-Configuration).

**Built-in providers:**

| Provider                           | ID                       | Default Base URL                                    | API Key Prefix |
| ---------------------------------- | ------------------------ | --------------------------------------------------- | -------------- |
| Ollama                             | `ollama`                 | `http://localhost:11434`                            | _(none)_       |
| LM Studio                          | `lmstudio`               | `http://localhost:1234/v1`                          | _(none)_       |
| OpenRouter                         | `openrouter`             | `https://openrouter.ai/api/v1`                      | `sk-or-v1-`    |
| ModelScope                         | `modelscope`             | `https://api-inference.modelscope.cn/v1`            | `ms`           |
| DashScope                          | `dashscope`              | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `sk`           |
| Aliyun Coding Plan (China)         | `aliyun-codingplan`      | `https://coding.dashscope.aliyuncs.com/v1`          | `sk-sp`        |
| Aliyun Coding Plan (International) | `aliyun-codingplan-intl` | `https://coding-intl.dashscope.aliyuncs.com/v1`     | `sk-sp`        |
| OpenAI                             | `openai`                 | `https://api.openai.com/v1`                         | _(any)_        |
| Azure OpenAI                       | `azure-openai`           | _(you set it)_                                      | _(any)_        |
| Anthropic                          | `anthropic`              | `https://api.anthropic.com`                         | _(any)_        |
| Google Gemini                      | `gemini`                 | `https://generativelanguage.googleapis.com`         | _(any)_        |
| DeepSeek                           | `deepseek`               | `https://api.deepseek.com`                          | `sk-`          |
| Kimi (China)                       | `kimi-cn`                | `https://api.moonshot.cn/v1`                        | _(any)_        |
| Kimi (International)               | `kimi-intl`              | `https://api.moonshot.ai/v1`                        | _(any)_        |
| MiniMax (China)                    | `minimax-cn`             | `https://api.minimax.cn/anthropic`                  | _(any)_        |
| MiniMax (International)            | `minimax`                | `https://api.minimax.io/anthropic`                  | _(any)_        |
| Zhipu (BigModel)                   | `zhipu-cn`               | `https://open.bigmodel.cn/api/paas/v4`              | _(any)_        |
| Zhipu Coding Plan (BigModel)       | `zhipu-cn-codingplan`    | `https://open.bigmodel.cn/api/coding/paas/v4`       | _(any)_        |
| Zhipu (Z.AI)                       | `zhipu-intl`             | `https://api.z.ai/api/paas/v4`                      | _(any)_        |
| Zhipu Coding Plan (Z.AI)           | `zhipu-intl-codingplan`  | `https://api.z.ai/api/coding/paas/v4`               | _(any)_        |
| OpenCode                           | `opencode`               | `https://opencode.ai/zen/v1`                        | _(any)_        |
| SiliconFlow (China)                | `siliconflow-cn`         | `https://api.siliconflow.cn/v1`                     | `sk-`          |
| SiliconFlow (International)        | `siliconflow-intl`       | `https://api.siliconflow.com/v1`                    | `sk-`          |
| Custom                             | `custom`                 | _(you set it)_                                      | _(any)_        |

For each provider you need to set:

| Setting    | Description                                      |
| ---------- | ------------------------------------------------ |
| `base_url` | API base URL (pre-filled for built-in providers) |
| `api_key`  | Your API key                                     |

Then choose which provider + model to activate:

| Setting       | Description                              |
| ------------- | ---------------------------------------- |
| `provider_id` | Which provider to use (e.g. `dashscope`) |
| `model`       | Which model to use (e.g. `qwen3-max`)    |

> **Tip:** Run `qwenpaw init` and follow the prompts — it will list available
> models for each provider so you can pick one directly.
>
> **Note:** You are responsible for ensuring the API key and base URL are valid.
> QwenPaw does not verify whether the key is correct or has sufficient quota —
> make sure the chosen provider and model are accessible.

---

## Tool Environment Variables

Some tools and MCP services need extra API keys (e.g. `TAVILY_API_KEY` for the Tavily MCP client). You can
manage them in three ways:

- **`qwenpaw init`** — prompts "Configure environment variables?" during setup
- **Console UI** — edit on the settings page
- **API** — `GET/PUT/DELETE /envs`

Set variables are auto-loaded at app startup, so all tools and child processes
can read them via `os.environ`.

> **Note:** You are responsible for ensuring the values (e.g. third-party API
> keys) are valid. QwenPaw only stores and injects them — it does not verify
> correctness.

---

## Browser

Browser settings live in the `browser` block of the global
`~/.qwenpaw/config.json` and apply to every agent:

```json
{
  "browser": {
    "experimental": true,
    "backend": "auto",
    "identity": "auto",
    "headless": "auto"
  }
}
```

Common fields:

| Field          | Type   | Default  | Description                                                                               |
| -------------- | ------ | -------- | ----------------------------------------------------------------------------------------- |
| `experimental` | bool   | `true`   | Use the new unified browser; `false` returns to the legacy one. **Requires a restart**    |
| `backend`      | string | `"auto"` | How the standalone browser is obtained: `auto` / `launch` / `managed_cdp` / `connect_cdp` |
| `identity`     | string | `"auto"` | Browser identity: `auto` / `user` / `avatar` / `guest`                                    |
| `headless`     | string | `"auto"` | `auto` runs headless in containers or without a display; `"true"` / `"false"` force it    |

Browser data is isolated per agent workspace under
`workspaces/{agent_id}/.browser-profile/` (`managed_cdp` uses `.browser-cdp/`,
and the legacy implementation uses `browser/`). The `user` identity uses your
own Chrome profile and writes to none of these.

> **Full reference:** for every field — launch arguments, viewport, proxy, idle
> reclamation — and for choosing an identity and backend, see
> [Browser](./browser). Using your own Chrome requires the
> [Chrome extension](./chrome).

---

## Skills

Skills extend the agent's capabilities. Skill files are distributed across two locations:

| Directory                                  | Purpose                                           |
| ------------------------------------------ | ------------------------------------------------- |
| `~/.qwenpaw/skill_pool/`                   | Local shared pool for built-ins and shared skills |
| `~/.qwenpaw/workspaces/{agent_id}/skills/` | Skills present in a specific agent's workspace    |

Each skill is a directory with a `SKILL.md` file (YAML front matter with `name` and `description`), and optional `references/` and `scripts/` subdirectories.

Skill enabled state and configuration are controlled by `~/.qwenpaw/workspaces/{agent_id}/skill.json`.

**Manage skills via:**

- Console (Agent → Skills) — Visual management, import, create, enable/disable
- `qwenpaw init` (choose all / none / custom during setup)
- `qwenpaw skills config` (interactive toggle)

See [Skills](./skills) for detailed documentation.

---

## Memory

QwenPaw has persistent cross-conversation memory: it automatically compresses context and saves key information to Markdown files for long-term retention.

Memory files are stored in the agent workspace:

| File / Directory                                        | Purpose                                                               |
| ------------------------------------------------------- | --------------------------------------------------------------------- |
| `~/.qwenpaw/workspaces/{agent_id}/MEMORY.md`            | Long-lived key information (decisions, preferences, persistent facts) |
| `~/.qwenpaw/workspaces/{agent_id}/memory/YYYY-MM-DD.md` | Daily logs (notes, runtime context, auto-generated summaries)         |

### Embedding Configuration

Memory search relies on vector embeddings for semantic retrieval.

Configure embeddings in `agent.json` under `running.reme_light_memory_config.embedding_model_config`, which supports backend selection and parameters such as `use_dimensions`:

> The vector-search enable condition is aligned with AgentScope credential requirements: OpenAI-compatible and Gemini backends require `model_name` plus `api_key`; Ollama only requires `model_name`. `base_url` is optional for OpenAI-compatible endpoints and is used as Ollama `host` when set. See [Embedding Models](./embedding) for full configuration details.

---

## Summary

- Everything lives under **`~/.qwenpaw`** by default; override with `QWENPAW_WORKING_DIR` (and related env vars) if needed.
- From **v0.1.0**, configuration is split into:
  - **Global config** (`~/.qwenpaw/config.json`) — providers, environment variables, agent list
  - **Agent config** (`~/.qwenpaw/workspaces/{agent_id}/agent.json`) — per-agent settings
- Daily management is primarily done through the **Console**, or by directly editing configuration files.
- Agent personality is defined by Markdown files in the workspace directory. See [Agent Persona](./persona) for details.
- LLM providers are globally configured via `qwenpaw init` or the Console.
- Config changes are **auto-reloaded** without restart (polled every 2 seconds).
- Call the Agent API: **POST** `/api/console/chat` with JSON body, SSE streaming; see [Quick start — Verify install](./quickstart#verify-install-optional) for examples.

---

## Related pages

- [Introduction](./intro) — What the project can do
- [Agent Persona](./persona) — Detailed explanation and management of persona files
- [Channels](./channels) — How to configure messaging channels
- [Heartbeat](./heartbeat) — Heartbeat configuration
- [Multi-Agent](./multi-agent) — Multi-agent setup, management, and collaboration
- [Memory](./memory) — Memory system details
- [Skills](./skills) — Skills system details
- [MCP](./mcp) — MCP client configuration
- [Mailbox Management and Automation](./mailbox) — Mail config, tools, automation, and access control
