# MCP & Built-in Tools

QwenPaw uses **MCP (Model Context Protocol)** to connect to external services and provides a suite of **built-in tools** that enable agents to access filesystems, execute commands, browse the web, and more.

---

## Concepts

QwenPaw provides two types of tools for agents:

1. **Built-in Tools**: Ready-to-use tools provided by QwenPaw core, such as file operations, command execution, and browser automation

   - Managed on the **Agent → Tools** page
   - Can be individually enabled/disabled

2. **MCP Tools**: Connect to external services via MCP protocol to extend additional capabilities
   - Configure clients on the **Settings → MCP** page
   - MCP clients register new tools with the agent

Both types can be used simultaneously without conflict.

---

## MCP

**MCP (Model Context Protocol)** allows QwenPaw to connect to external MCP servers, extending the agent's ability to access filesystems, databases, APIs, and other external resources.

### Prerequisites

For local MCP servers, you need:

- **Node.js** 18+ ([download](https://nodejs.org/))

```bash
node --version  # Check version
```

> Remote MCP servers require no local dependencies.

---

### Adding MCP Clients

1. Open the Console and go to **Settings → MCP**
2. Select **Create Client**
3. Open **JSON Import** and paste your MCP client configuration
4. Click **Create** to import

![MCP Clients list with the Create Client button in the upper right](https://img.alicdn.com/imgextra/i4/O1CN01NeffbT6Yg2D3FPfU_!!6000000007368-2-tps-1600-1000.png)

---

### Configuration Formats

QwenPaw supports three JSON formats—choose one:

#### Format 1: Standard mcpServers Format (**Recommended**)

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": [
        "-y",
        "@modelcontextprotocol/server-filesystem",
        "/path/to/folder"
      ],
      "env": {
        "API_KEY": "your-api-key"
      }
    }
  }
}
```

#### Format 2: Direct Key-Value Format

Omit the `mcpServers` wrapper:

```json
{
  "filesystem": {
    "command": "npx",
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/folder"]
  }
}
```

#### Format 3: Single Client Format

```json
{
  "key": "filesystem",
  "name": "Filesystem Access",
  "command": "npx",
  "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/folder"]
}
```

> All formats support importing multiple clients at once.

---

### Configuration Examples

#### Filesystem Access

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": [
        "-y",
        "@modelcontextprotocol/server-filesystem",
        "/Users/username/Documents"
      ]
    }
  }
}
```

#### Web Search (Tavily)

Tavily is an AI-optimized web search service that enables agents to perform real-time web searches.

```json
{
  "mcpServers": {
    "tavily": {
      "command": "npx",
      "args": ["-y", "tavily-mcp@latest"],
      "env": {
        "TAVILY_API_KEY": "tvly-xxxxxxxxxxxxx"
      }
    }
  }
}
```

> **Built-in Support**: A `tavily_search` client is automatically created at system startup. It auto-enables when the `TAVILY_API_KEY` environment variable is set. You can also directly modify the tavily mcp configuration.

This configures the Tavily **MCP client**. QwenPaw's built-in `web_search` tool can use Tavily, AnySearch, or Firecrawl; see [Web Search](#Web-Search-web_search) below for its configuration.

#### Remote MCP Service

```json
{
  "mcpServers": {
    "remote-api": {
      "transport": "streamable_http",
      "url": "https://api.example.com/mcp",
      "headers": {
        "Authorization": "Bearer your-token"
      }
    }
  }
}
```

#### Baizhi Cloud Browser (optional)

[Baizhi Cloud Browser](https://baizhibrowser.cloud/) (also known as CapyBrowser)
and Baizhi Cloud Agent Toolkit are two separate Baizhi Cloud services. This
example connects the browser-management MCP: sessions, saved profiles, human
handoff and downloads. Page navigation, clicks and reading require a compatible
CDP client available to your agent; adding this MCP does not configure one.

Import a separately named client, initially disabled:

```json
{
  "mcpServers": {
    "baizhi-cloud-browser": {
      "name": "Baizhi Cloud Browser",
      "enabled": false,
      "transport": "streamable_http",
      "url": "https://capybrowser.app.baizhi.cloud/mcp",
      "headers": {}
    }
  }
}
```

In **Agent → MCP**, edit this client and add an `Authorization` header with the
complete value `Bearer <your-browser-key>`. Enter your own key locally; do not
put it in shared JSON, a chat or an issue. Configure credentials for this
connection separately: a Toolkit application key is not automatically a browser
key. The [browser setup guide](https://capybrowser.app.baizhi.cloud/docs/installation.md)
describes the current application and platform-personal-key options.

Save, explicitly enable the client, then inspect its discovered tools and access
policy. An empty or rejected credential is not an authenticated connection.
Replace the header through the same editor to rotate credentials. Disable or
remove only this client when no longer needed, preserving other clients.

Before creating a run, read the setup guide, check authentication and pricing,
and confirm your agent has a compatible CDP client. Browser startup and runtime
are billed. Pause agent actions during human interaction, keep the same run and
resume after control is returned. End runs you create and check release and
final billing separately; viewing, waiting or disabling MCP does not stop a run
or its runtime charges. Tool inputs go to Baizhi Cloud and page activity reaches
the visited sites; review the service terms and privacy information before use.

Configuration example: [source](https://github.com/ctcbyzx/QwenPaw/blob/f79d5872937c06f1376c7ae010e2717d431140d6/website/public/docs/mcp.en.md).

Maintained by [ctcbyzx](https://github.com/ctcbyzx), a contributor to [Chaitin's public integration guides](https://github.com/chaitin/baizhi-cloud-browser). See [other browser integrations](https://github.com/ctcbyzx/baizhi-cloud-browser).

For setup help, use the [integration issue tracker](https://github.com/ctcbyzx/baizhi-cloud-browser/issues) and include the client version and a redacted error. Use the [service console](https://capybrowser.app.baizhi.cloud/) for private account or billing questions.

#### Built-in Mail MCP

When mail is configured for a native QwenPaw agent, the system creates and
enables a `qwenpawmail` MCP driver card in that agent's workspace. The card never
stores a plaintext credential: it references the encrypted record in the
workspace's `credentials.yaml`, which QwenPaw resolves into the subprocess
environment only at startup. The driver starts the `qwenpawmail-mcp` package
over stdio and also injects the state and workspace directories.
The client exposes 22 tools for reading, sending, attachments, organization,
threads, and statistics.

New driver cards use `ask` as their default access policy. You can adjust policy
by tool and call origin in **Settings → MCP**. Saving the mail configuration
again preserves the existing enabled state, tool scope, and access policy.

You do not create this client manually on the general MCP page, but a source
installation must include the mail package. Load the built-in `mailbox` Skill as
well so the agent has the account setup, contact, automation, and safety workflow.
See [Mailbox Management and Automation](./mailbox) for installation, providers,
tools, and security details.

---

### Advanced Options

#### Transport Types

MCP supports three transport protocols, usually auto-detected:

- **stdio** — Local command-line tools, requires `command` field
- **streamable_http** — Remote HTTP services, requires `url` field
- **sse** — Server-Sent Events, requires `url` and `transport: "sse"`

#### Configuration Field Descriptions

| Field         | Type     | Default   | Description                                                     |
| ------------- | -------- | --------- | --------------------------------------------------------------- |
| `name`        | string   | -         | Client name (required)                                          |
| `description` | string   | `""`      | Client description                                              |
| `enabled`     | bool     | `true`    | Whether the client is enabled                                   |
| `transport`   | string   | `"stdio"` | Transport type: `"stdio"` / `"streamable_http"` / `"sse"`       |
| `url`         | string   | `""`      | Remote MCP server URL (for HTTP/SSE transport)                  |
| `headers`     | object   | `{}`      | HTTP request headers (for HTTP/SSE transport)                   |
| `command`     | string   | `""`      | Launch command (for stdio transport, e.g., `"npx"`, `"python"`) |
| `args`        | string[] | `[]`      | Command arguments (for stdio transport)                         |
| `env`         | object   | `{}`      | Client runtime environment variables                            |
| `cwd`         | string   | `""`      | Working directory (for stdio transport)                         |

> **Tip:** `transport` is usually auto-detected based on config (has `command` → stdio, has `url` → http/sse), no need to specify manually.

---

## Built-in Tools

QwenPaw provides a set of ready-to-use built-in tools that agents can directly call to perform various tasks.

---

### Tool Management

![tool](https://img.alicdn.com/imgextra/i3/O1CN01xbqxmkOa1wB3FPfU_!!6000000006028-2-tps-1600-1000.png)

#### Enable and Disable Tools

1. Open the Console and go to **Agent → Tools**
2. View all built-in tools and their status (each tool displays as a card)
3. Use the toggle switch in the bottom-right corner of each card to individually enable or disable tools
4. Use the **Enable All** or **Disable All** buttons at the top for batch operations

**Impact of enabling tools:**

- **Enabled**: Tool is loaded into agent context and can be called in conversations
- **Disabled**: Tool is not available in agent's tool list and cannot be called

> For optimal performance, enable only the tools you need to reduce context overhead. Configuration changes are hot-reloaded automatically—except switching the Browser stable/experimental track, which requires a service restart. See [Browser](./browser).

> **Multi-Agent Support**: Each agent has independent tool configuration. After switching agents in the agent selector at the top of the Console, you'll see that agent's dedicated tool configuration. See [Multi-Agent](./multi-agent) for details.

---

### Built-in Tool List

| Type               | Tool Name                 | Description                                                   |
| ------------------ | ------------------------- | ------------------------------------------------------------- |
| File Operations    | `read_file`               | Read file contents, supports line range reading               |
| File Operations    | `write_file`              | Create or overwrite file                                      |
| File Operations    | `edit_file`               | Modify file using find-and-replace (replaces all occurrences) |
| File Operations    | `append_file`             | Append content to file end                                    |
| File Search        | `grep_search`             | Search by content, supports regex and context                 |
| File Search        | `glob_search`             | Find files by name pattern                                    |
| Web Search         | `web_search`              | Search the web with Tavily, AnySearch, or Firecrawl           |
| Web Fetch          | `web_fetch`               | Read a web page and convert it to Markdown                    |
| Command Execution  | `execute_shell_command`   | Execute shell commands, supports async execution              |
| Agent Delegation   | `delegate_external_agent` | Delegate work to an external ACP agent runner                 |
| Browser Automation | `browser`                 | Unified Browser SDK automation with async Python              |
| Screenshots        | `desktop_screenshot`      | Capture desktop or window screenshot                          |
| Image Analysis     | `view_image`              | Load image into context for model analysis                    |
| File Transfer      | `send_file_to_user`       | Send file to user, auto-detects file type                     |
| Memory Search      | `memory_search`           | Semantic search in MEMORY.md for past information             |
| Time               | `get_current_time`        | Get current time and timezone                                 |
| Time               | `set_user_timezone`       | Set user timezone preference                                  |
| Statistics         | `get_token_usage`         | Query LLM token usage statistics                              |

### Tool Details

#### Web Search (`web_search`)

Enable `web_search` under **Agent → Tools**, select a search provider, and optionally enter that provider's API key. Each agent has its own configuration. AnySearch is the default when no provider is selected.

- **AnySearch** (default): Supports keyless anonymous search with an anonymous quota. An AnySearch API key enables authenticated requests. If the anonymous quota is exhausted, the service may return an automatically registered key, which the tool attempts to save before retrying.
- **Tavily**: Keyless anonymous search works without an API key. With a Tavily API key, authenticated requests are preferred; HTTP 401, 429, or 432 falls back to anonymous search.
- **Firecrawl**: The API key is optional. Authenticated requests are preferred when a key is set; HTTP 401 triggers one keyless retry. Keyless availability and limits depend on the service.

Select the provider on the tool card, then enter its API key if needed. Keys are stored in the current agent's credential store; the **built-in tool** does not read the `TAVILY_API_KEY` environment variable from the Tavily MCP example above. If editing `agent.json` manually, the provider is stored at `tools.builtin_tools.web_search.config.provider`:

```json
{
  "tools": {
    "builtin_tools": {
      "web_search": {
        "name": "web_search",
        "enabled": true,
        "config": { "provider": "anysearch" }
      }
    }
  }
}
```

Valid `provider` values are `tavily`, `anysearch`, and `firecrawl`. Enter API keys through the Console instead of saving them in this file. `web_search` accepts `search_term`; `web_fetch` accepts `url` to read pages found in search results.

**File Operations**

- `read_file`: Read file contents
  - Specify `start_line` and `end_line` to read specific line ranges
  - Large files are automatically truncated (default 50KB), with instructions to use `start_line` to continue
  - Truncation shows total line count and next starting line number
- `edit_file`: Full-file find-and-replace for all occurrences, suitable for precise modifications
- `append_file`: Append content to file end
  - Doesn't overwrite existing content
  - Suitable for: appending logs, accumulating data, adding records
  - Auto-creates file if it doesn't exist

**File Search**

- `grep_search`: Search by content
  - `pattern`: Search string or regex pattern
  - `path`: Search path (file or directory), defaults to working directory
  - `is_regex`: Treat pattern as regex (default False)
  - `case_sensitive`: Case-sensitive matching (default True)
  - `context_lines`: Context lines before/after match (default 0, max 5)
  - `include_pattern`: Filter by filename, e.g. "\*.py"
  - `show_file`: Include file path on every output line (default True). When False, multi-file results group by file with the path shown once per file and `---` between file groups
- `glob_search`: Supports recursive patterns like `**/*.json`

**Command Execution**

- `execute_shell_command`: Execute shell commands
  - Cross-platform support (Windows uses cmd.exe, Linux/macOS use bash)
  - `command`: Command to execute
  - `timeout`: Timeout in seconds (default 60)
  - `cwd`: Working directory (optional, defaults to workspace directory)
  - Supports async execution mode (see below)

**Agent Delegation (ACP)**

**How to use:**

- Before using this feature, prepare the external agent runners you want to connect, such as `claude_code`, `codex`, `qwen_code`, or `opencode`
- Make sure each runner is already logged in or configured with the required API key, and can be launched successfully from your terminal
- Enable the `delegate_external_agent` tool on the **Agent → Tools** page
- Then describe your intent directly in chat, for example:
  - “Please use the external agent claude code to analyze the structure of the working directory”
  - “Please talk to the external agent claude code and ask it to write a self-introduction into a markdown file”
- QwenPaw will call `delegate_external_agent` when appropriate, establish a continuous conversation with the external agent, and stream progress and results back into the current chat
- After the connection is established, you can continue multi-turn conversations with that external agent through `delegate_external_agent`
- Each runner currently supports only one active session per chat; to start a new conversation, close the current session first

- `delegate_external_agent`: Use ACP (Agent Client Protocol) to open a session with an external agent runner and delegate work to it
  - Suitable for delegating code analysis, file editing, command execution, and similar tasks to an external coding agent
  - Default supported runners: `qwen_code`, `claude_code`, `codex`, `opencode`
  - Disabled by default and must be enabled explicitly in **Agent → Tools**
  - `action`: supports `start`, `message`, `respond`, and `close`
    - `start`: starts a new external agent session; when `message` is empty, a default `hi` is sent
    - `message`: sends a follow-up message to the external agent session bound to the current chat
    - `respond`: responds to a permission request raised by the external agent; `message` must contain the exact option id from the pending permission request
    - `close`: closes the external agent session bound to the current chat
  - `runner`: runner name such as `qwen_code`, `claude_code`, `codex`, or `opencode`
  - `message`: message sent to the external agent; in `respond` mode this carries the selected permission option id
  - `cwd`: working directory used by the external agent; defaults to the current workspace
  - The tool streams intermediate progress back, including text output, tool call updates, permission requests, and final results

**Permissions and Safety**

- When an external agent requests permission, the current session is suspended until an explicit response is provided
- Permission responses are strictly matched: you must choose one of the options from the current request and pass its exact id
- Some dangerous command patterns are hard-blocked
- File path access is restricted to the configured workspace where possible

**Async Execution:**

The `execute_shell_command` tool supports async execution mode:

- **Sync execution (default)**: Agent waits for command to complete
  - Suitable for: Quick commands (ls, cat), commands requiring immediate output
- **Async execution**: Command runs in background, agent continues immediately
  - Suitable for: Long-running commands (compilation, tests, downloads), tasks that shouldn't block conversation flow

When async execution is enabled, the agent automatically gains the following tools:

- `list_background_tasks` - View all running tasks and their status
- `get_task_output` - Retrieve task output (stdout and stderr)
- `cancel_task` - Cancel a running task

Configure this option on the `execute_shell_command` tool card (only this tool supports async execution).

**Browser Automation**

- `browser(code)`: Execute async Python against QwenPaw's built-in Browser SDK to drive a real browser — navigate, locate elements, act, and read visible page state. The complete SDK API is delivered to the agent automatically on first use.
  - Works with a standalone browser launched by QwenPaw, or with your own signed-in Chrome (requires the [Chrome extension](./chrome))
  - See [Browser](./browser) for identities, backends, and every setting

**Screenshots and Images**

- `desktop_screenshot`: Capture desktop or window screenshot
  - `path`: Save path (optional, defaults to workspace directory)
  - `capture_window`: macOS only, when True allows clicking to select a window
- `view_image`: After loading image, model can perform visual analysis
  - **Note**: This tool's output is not displayed in the user interface; it only loads the image into the model's context

**Memory Search**

- `memory_search`: Semantic search in memory files to find relevant past conversations and decisions
  - **Prerequisites**:
    - Enable "Memory Management" in **Agent → Runtime Config**
    - If not configured, tool calls will return an error
  - `query`: Semantic search query
  - `max_results`: Max number of results (default 5)
  - `min_score`: Minimum similarity threshold (default 0.1)
  - Search scope: MEMORY.md and memory/\*.md files in the current agent's workspace root directory

**Time Tools**

- `get_current_time`: Get current time in format `YYYY-MM-DD HH:MM:SS Timezone (Day)`
- `set_user_timezone`: Set user timezone preference
  - `timezone_name`: IANA timezone name, e.g. "Asia/Shanghai", "America/New_York", "UTC"

**Statistics Tools**

- `get_token_usage`: Query LLM token usage statistics
  - `days`: Query past N days (default 30)
  - `model_name`: Filter by model name (optional)
  - `provider_id`: Filter by provider (optional)

---

### Tool Configuration Reference

Built-in tool configurations are stored in the `tools.builtin_tools` field of `agent.json`.

**Configuration example:**

```json
{
  "tools": {
    "builtin_tools": {
      "execute_shell_command": {
        "name": "execute_shell_command",
        "enabled": true,
        "display_to_user": true,
        "async_execution": false
      },
      "read_file": {
        "name": "read_file",
        "enabled": true,
        "display_to_user": true,
        "async_execution": false
      }
    }
  }
}
```

**Configuration fields for each tool:**

| Field             | Type   | Default | Description                                                                                                                                                       |
| ----------------- | ------ | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `name`            | string | -       | Tool function name                                                                                                                                                |
| `enabled`         | bool   | `true`  | Whether the tool is enabled                                                                                                                                       |
| `display_to_user` | bool   | `true`  | Whether tool output is displayed to users. When `false`, output is for internal agent use only and not shown in channels (e.g., `view_image` defaults to `false`) |
| `async_execution` | bool   | `false` | Whether to execute the tool asynchronously (currently only `execute_shell_command` supports this)                                                                 |

> **Tip:** Tool configuration is typically managed through the Console (**Agent → Tools**) without manually editing `agent.json`.
