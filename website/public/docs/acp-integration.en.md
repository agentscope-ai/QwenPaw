# ACP Integration

QwenPaw supports three uses of **ACP (Agent Client Protocol)**.

- **Chat Harness**. Choose a local ACP program to answer directly in chat.
- **Tool delegation**. QwenPaw manages the conversation and delegates tasks to external ACP programs.
- **ACP Server**. External clients connect to QwenPaw over ACP.

## Choose an ACP Harness in chat

1. Install an ACP v1 program that communicates over standard input and output. Sign in on the device running QwenPaw. Install and enable the **MCP** and **ACP Harness** plugins.
2. Open **Settings → Global settings → Harness → ACP** and click **Add ACP Harness**.
3. For OpenCode, enter `OpenCode` as the display name, `opencode` as the command and `acp` as the argument. Enter one argument per line. Use trusted local programs and keep credentials in the program's own authentication settings.
4. Save and click **Test connection**. This starts the program and attempts to open and close an empty session without sending a message. Success confirms session setup only.
5. Open the Harness picker in the chat composer and choose **OpenCode**. Repeat to add more instances. **Manage ACP** in the picker takes you back to this panel.

Agents on the device share the list. Edits affect chats using that instance. Add a separate instance for a different program. Deleting an instance keeps the chat history. Choose another Harness to continue. Delegation tools under **Settings → Agent configuration → ACP** have independent settings.

The generic plugin accepts text. It opens a fresh ACP session for each turn and includes prior public conversation within a size budget. Some earlier text may be omitted in long chats.

---

## QwenPaw using ACP as a Tool

In this mode, QwenPaw acts as an **ACP client / orchestrator**, connecting to **configured and enabled external ACP runners** and bringing them into the current session as delegated collaboration capabilities.

The actual entry point for this mode is the built-in tool `delegate_external_agent`. It is intended for scenarios where QwenPaw needs to collaborate with other ACP-capable external agent runtimes, such as the built-in examples `opencode`, `qwen_code`, `claude_code`, and `codex`. For more ACP-compatible agents, see the official ACP agent list and integration guide: <https://agentclientprotocol.com/get-started/agents>. In other words, QwenPaw does not directly talk to arbitrary external agents. It talks to runners that have been registered in ACP configuration, and it starts, continues, responds to, and closes delegated collaboration sessions through them.

### What this mode does

In this mode, QwenPaw uses the built-in `delegate_external_agent` tool to:

- start a session with an external ACP runner
- send follow-up messages to that runner
- respond to permission requests raised by that runner
- close the delegated session when the work is complete

Conceptually, this lets QwenPaw treat an external agent as a collaborative, tool-like capability while keeping QwenPaw as the primary orchestrator of the main conversation.

### How to configure external runners

Before using an external runner, make sure you have installed an ACP-compatible external agent and completed any required login or API key setup so it can be launched and used normally from the command line. You can refer to the official ACP agent list here: <https://agentclientprotocol.com/get-started/agents>.

![qwen](https://gw.alicdn.com/imgextra/i1/O1CN017f6aVo1tWpstPL4GK_!!6000000005910-2-tps-1226-408.png)

Once the command-line side is ready, you can configure a custom runner in QwenPaw or collaborate with one of the built-in runners directly.

Configure and enable the runner for the current agent under **Settings → ACP**. If the page reports that the MCP plugin is unavailable, follow the prompt to install, enable, or repair the official MCP plugin. A preset supplies a launch configuration; it does not install the external program.

The current ACP configuration UI supports these fields for each runner:

- `enabled`
- `command`
- `args`
- `env`
- `trusted`
- `tool_parse_mode`
- `stdio_buffer_limit_bytes`

Specifically:

- `command` and `args` define the command and arguments used to launch the external runner;
- `env` passes environment variables;
- `tool_parse_mode` and `stdio_buffer_limit_bytes` control ACP output parsing and stdio buffering behavior. In most cases, the default values are fine and do not need to be changed.

On Linux/macOS, `command` is usually the command that starts the external agent in ACP mode, such as `opencode` or `qwen`, or the command that launches the corresponding ACP plugin, such as `npx`. Put the remaining flags and arguments in `args`, such as `--acp` or `-y`. Each argument must be entered on its own line. The source code ships with these built-in runner examples: `opencode`, `qwen_code`, `claude_code`, and `codex`. You can also add custom runners on the ACP page as long as they can run via ACP and are configured correctly.

![config_mac](https://img.alicdn.com/imgextra/i1/O1CN01i25HXH81ytB3FPfU_!!6000000008078-2-tps-1600-1000.png)

On Windows, use the launcher installed for your runner. For a command script that needs `cmd`, set `command` to `cmd` and enter `/c`, the launcher name, and each argument on separate lines in `args`. A native executable can be the command itself; do not paste the whole command line into one argument.

![config_win](https://gw.alicdn.com/imgextra/i3/O1CN01BDYXdk22Zt4726sHa_!!6000000007135-2-tps-1608-792.png)

After configuration, enable the `delegate_external_agent` tool under **Settings → Tools** for the current agent.

![config](https://img.alicdn.com/imgextra/i4/O1CN01LPPRS5HqwaC3FPfU_!!6000000002400-2-tps-1600-1000.png)

You can then explicitly specify which external agent you want to collaborate with in the conversation.

![comm](https://gw.alicdn.com/imgextra/i3/O1CN01LpUJWZ1QOTniYDnrP_!!6000000001966-2-tps-1986-946.png)

### Typical workflow

A typical delegated ACP workflow looks like this:

1. Configure and enable a runner under **Settings → ACP**.
2. In a conversation, call `delegate_external_agent(action="start", runner="...", message="...")` to start a new delegated session for that runner.
3. If you want to continue the collaboration, call `delegate_external_agent(action="message", runner="...", message="...")` to send follow-up instructions to the existing runner session.
4. If the delegation pauses for approval, first let the user choose from the options shown in the UI, then call `delegate_external_agent(action="respond", runner="...", message="<exact option id>")` to resume execution. Here, `message` must be the **exact option id** returned by that permission request.
5. After the delegated work is complete, call `delegate_external_agent(action="close", runner="...")` to close the runner session.

You can pass task prompts such as "analyze the current working directory structure" or "write your self-introduction into a Markdown file" in `start` or `message`, but the underlying flow always maps to the same four actions: `start`, `message`, `respond`, and `close`.

### Supported delegated actions

The built-in delegation flow supports these action types:

| Action    | Purpose                                                            |
| --------- | ------------------------------------------------------------------ |
| `start`   | Start a new delegated ACP session                                  |
| `message` | Send a follow-up message to an existing delegated session          |
| `respond` | Reply to a pending permission request using the selected option id |
| `close`   | Close the delegated ACP session                                    |

### Permission handling

For per-request approval, turn off **Trusted** for that runner. When approval is required, delegation pauses and shows the available choices. With **Trusted** on, eligible requests may be approved without showing a prompt. Requests that hit a hard security block are cancelled in either mode.

### When to use ACP as a Tool

Use this mode when:

- you want QwenPaw to collaborate with another agent runtime
- you have a specialized ACP-compatible external runner for a certain class of tasks
- you want QwenPaw to remain the primary orchestrator while delegating part of the work outward

### ACP Tool vs MCP

ACP as a Tool and MCP solve different problems:

- **MCP** connects QwenPaw to external services and tool servers
- **ACP as a Tool** connects QwenPaw to an external **agent** runtime

If you need APIs, databases, filesystems, or service integrations, use **MCP**.
If you need agent-to-agent collaboration, use **ACP as a Tool**.

---

## QwenPaw as an ACP Server

In this mode, QwenPaw exposes itself as an [Agent Client Protocol (ACP)](https://github.com/agentclientprotocol/python-sdk) compliant agent service over stdio JSON-RPC. External clients, such as [Zed](https://zed.dev), [OpenCode](https://github.com/anomalyco/opencode), or any ACP-compatible editor, can connect to QwenPaw via the `qwenpaw acp` command and interact with it programmatically.

### Quick Start

```bash
# Start QwenPaw as an ACP agent
qwenpaw acp

# Use a specific agent profile
qwenpaw acp --agent mybot

# Use a custom workspace directory
qwenpaw acp --workspace /path/to/workspace

# Enable debug logging to stderr
qwenpaw acp --debug

# Activate goal mode for headless sessions
qwenpaw acp --agent-mode goal
```

The process communicates over stdin/stdout using the ACP JSON-RPC protocol. stderr is used for logging.

`--agent-mode code` enables Python tool orchestration for every request, including loaded and resumed sessions. It exposes `run_code` without adding a slash-command prefix or changing saved agent configuration. The worker follows the global `security.sandbox_enabled` setting, which defaults to `false`; enabling Code Mode does not enable the sandbox.

`--agent-mode MODE_ID` selects from the same workspace loop catalog as the Console (`GET /api/loops`). Built-in IDs include `default`, `goal`, and `mission`; configured custom modes use `custom:<id>` and plugin modes use `plugin:<name>`.

For example, `--agent-mode goal` adds `/goal` to the first message of each new session. If custom mode `quality` registers `/verify`, `--agent-mode custom:quality` adds `/verify`, not `/custom:quality`. Activation goes through the existing runtime slash-command registry. Unknown, disabled, or unregistered modes return a request error instead of silently falling back.

Messages that already start with a slash command are never modified and consume the first-message slot. Loaded or resumed sessions are not re-prefixed; this option does not add mode-state persistence. `--agent-mode default` leaves messages unchanged. Loop selection is separate from ACP permission settings.

Goal tokens are unlimited by default. Use `--goal-token-budget 300000` to cap each goal; `-1` and `0` both mean unlimited. This overrides the goal default only in this ACP process and does not write agent configuration. Iteration limits still apply. An explicit `create_goal(token_budget=...)` overrides the default for that goal; omitting it inherits the default.

Mode authors declare `loop_entry` on their existing `AgentMode` to select an entry command explicitly. Override `describe_loop(workspace)` for custom IDs or availability rules. HTTP and ACP collect these descriptions from registered modes; command ordering does not select the entry. Process-local `Workspace.mode_config_overrides` are read and validated by the owning mode during setup and never modify persisted agent configuration.

### Supported ACP Methods

| Method              | Description                                                  |
| ------------------- | ------------------------------------------------------------ |
| `initialize`        | Handshake that returns agent capabilities and version info   |
| `new_session`       | Create a new conversation session                            |
| `load_session`      | Load or attach to an existing session by ID                  |
| `resume_session`    | Resume a previously closed session                           |
| `list_sessions`     | List active sessions, optionally filtered by `cwd`           |
| `close_session`     | Close and clean up a session                                 |
| `prompt`            | Send a user message and stream back agent responses          |
| `set_session_model` | Switch the active LLM model, using `provider_id:model_id`    |
| `set_config_option` | Toggle session config options, such as the Tool Guard switch |
| `cancel`            | Cancel an in-progress `prompt`                               |

### Streaming Updates

During a `prompt` call, the agent streams real-time updates back to the client via `session_update` notifications:

| Update Type           | When                                        |
| --------------------- | ------------------------------------------- |
| `agent_message_chunk` | Agent text response (streaming)             |
| `agent_thought_chunk` | Agent internal reasoning or system messages |
| `tool_call`           | Tool invocation started                     |
| `tool_call_update`    | Tool execution completed with output        |

### Declared Capabilities

The agent declares the following capabilities during `initialize`:

```json
{
  "load_session": true,
  "session_capabilities": {
    "close": {},
    "list": {},
    "resume": {}
  }
}
```

### Session Config Options

When a new session is created, the agent returns config options that the client can change via `set_config_option`:

| Config ID | Type   | Category | Default   | Options                                                                                     |
| --------- | ------ | -------- | --------- | ------------------------------------------------------------------------------------------- |
| `mode`    | select | `mode`   | `default` | `default`: normal mode with Tool Guard enabled; `bypassPermissions`: skip tool guard checks |

### Configuration

The ACP agent resolves its configuration in the following order:

1. **CLI arguments**: `--agent` and `--workspace` take highest priority
2. **WORKING_DIR config**: read `agents.active_agent` from `config.json` inside `WORKING_DIR` (default `~/.qwenpaw`, or `~/.copaw` for legacy installations; overridable via the `QWENPAW_WORKING_DIR` environment variable)
3. **Defaults**: fall back to agent ID `"default"` and workspace directory `WORKING_DIR/workspaces/default/`

---

## ACP Server vs ACP Tool

| Aspect               | QwenPaw as an ACP Server                      | QwenPaw using ACP as a Tool                            |
| -------------------- | --------------------------------------------- | ------------------------------------------------------ |
| QwenPaw's role       | Server / target agent                         | Client / orchestrator                                  |
| Connection direction | External client connects to QwenPaw           | QwenPaw connects to an external runner                 |
| Main purpose         | Let editors or external clients drive QwenPaw | Let QwenPaw delegate work to another agent             |
| Typical entry point  | `qwenpaw acp`                                 | Delegation tool + ACP runner configuration             |
| Best for             | Editor integration, programmatic control      | Multi-agent collaboration, external specialist runners |

---

## Summary

ACP in QwenPaw is not just one feature. It supports both directions:

- **Expose QwenPaw outward** as an ACP server
- **Reach outward from QwenPaw** to external ACP agents as delegated tools

If you are integrating QwenPaw into another client, start with **ACP Server**.
If you want QwenPaw to coordinate with another agent runtime, use **ACP as a Tool**.
