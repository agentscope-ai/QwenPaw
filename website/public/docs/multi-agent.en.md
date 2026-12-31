# Multi-Agent

QwenPaw supports **multi-agent**, allowing you to run multiple independent AI agents in a single QwenPaw instance.

> This feature was introduced in **v0.1.0**.

**This document covers two parts:**

1. **Multi-Agent Workspace** - How to create and manage multiple agents, each with its own configuration, memory, skills, and conversation history
2. **Inter-Agent Collaboration** - How to enable the collaboration skill so agents can communicate with each other to accomplish complex tasks together

---

## Part 1: Multi-Agent Workspace

### What is Multi-Agent?

Simply put, **multi-agent** lets you run multiple "personas" in one QwenPaw, where each persona:

- Has its own **personality and specialization** (configured via different persona files)
- Remembers **its own conversations** (no cross-talk)
- Uses **different skills** (one good at code, another at writing)
- Connects to **different channels** (one for DingTalk, one for Discord)

Think of it as having multiple assistants, each with their own specialty.

---

## Why Use Multi-Agent?

### Use Case 1: Functional Separation

You might need:

- A **daily assistant** - casual chat, lookup info, manage todos
- A **code assistant** - focused on code review and development
- A **writing assistant** - focused on document writing and editing

Each agent focuses on its domain without interference.

### Use Case 2: Platform Separation

You might use QwenPaw across multiple platforms:

- **DingTalk** - work-related conversations
- **Discord** - community discussions
- **Console** - personal use

Different platforms' conversations and configs stay completely isolated.

### Use Case 3: Testing vs Production

You might need:

- **Production agent** - stable config for daily work
- **Test agent** - experiment with new features without affecting production

---

## How to Use? (Recommended Method)

### Managing Agents in Console

> This is the simplest way - **no command-line required**.

#### 1. View and Switch Agents

After starting QwenPaw, you'll see the **Agent Selector** in the **top-left corner** of the console:

```
┌───────────────────────────────────┐
│  Current Agent  [Default ▼] (1)   │
└───────────────────────────────────┘
```

Click the dropdown to:

- View all agents' names and descriptions
- Switch to another agent
- See the current agent's ID

After switching, the page auto-refreshes to show the new agent's config and data.

#### 2. Create a New Agent

Go to **Settings → Agent Management** page:

1. Click "Create Agent" button
2. Fill in the information:
   - **Name**: Give the agent a name (e.g., "Code Assistant")
   - **Description**: Explain the agent's expertise and purpose (**Important**)
   - **ID**: Leave empty for auto-generation, or customize (e.g., "coder")
3. Click "OK"

After creation, the new agent appears in the list and you can immediately switch to it.

> **Important**: The **Description** field is critical! If you plan to use multi-agent collaboration, clearly describe the agent's areas of expertise and task types it excels at. For example: "Specializes in Python/JavaScript code review and refactoring optimization." Agents read this description when deciding which agent to collaborate with.

#### 3. Configure Agent-Specific Settings

After switching to an agent, you can configure it individually:

- **Channels** - Go to "Control → Channels" page to enable/configure channels
- **Skills** - Go to "Workspace → Skills" page to enable/disable skills
- **Tools** - Go to "Workspace → Tools" page to toggle built-in tools
- **Persona** - Go to "Workspace → Files" page to edit AGENTS.md and SOUL.md

These settings **only affect the current agent** and won't impact other agents.

#### 4. Edit and Delete Agents

In **Settings → Agent Management** page:

- Click "Edit" button to modify agent's name and description (after modifying description, the system will automatically update PROFILE.md)
- Click "Delete" button to remove agent (default agent cannot be deleted)

---

## Example Scenarios

### Example 1: Work-Life Separation

**Scenario**: You want to separate work and personal conversations.

**Setup**:

1. Create two agents in console:

   - `work` - work assistant
   - `personal` - personal assistant

2. For `work` agent:

   - Enable DingTalk channel
   - Enable code and document-related skills
   - Configure formal persona (AGENTS.md)

3. For `personal` agent:
   - Enable Discord or console
   - Enable entertainment and news skills
   - Configure casual persona

**Usage**: Automatically use `work` agent on DingTalk, `personal` agent on Discord.

### Example 2: Specialized Assistant Team

**Scenario**: You want assistants for different professional domains.

**Setup**:

1. Create three agents:

   - `coder` - code assistant (enable code review, file operation skills)
   - `writer` - writing assistant (enable document processing, news digest skills)
   - `planner` - task assistant (enable cron, email skills)

2. Switch to the appropriate agent as needed.

**Benefits**: Each agent focuses on its domain with precise persona and uncluttered conversation history.

### Example 3: Multi-Language Support

**Scenario**: You need both Chinese and English assistants.

**Setup**:

1. Create two agents:

   - `zh-assistant` - Chinese assistant (language: "zh")
   - `en-assistant` - English assistant (language: "en")

2. Edit their AGENTS.md and SOUL.md in corresponding languages.

**Usage**: Switch to `zh-assistant` for Chinese conversations, `en-assistant` for English.

---

## FAQ

### Q: Do I need to create multiple agents?

Not necessarily. If your use case is simple, **using only the default agent is perfectly fine**.

Consider creating multiple agents when:

- You need clear functional separation (work/life, dev/writing, etc.)
- Connecting to multiple platforms and want isolated conversation histories
- Need to test new configs without affecting your daily-use agent

### Q: Will switching agents lose my conversations?

No. Each agent's conversation history is saved independently; switching only changes which agent you're currently viewing.

### Q: Do multiple agents increase costs?

No. Agents only call the LLM when in use; idle agents don't incur any fees.

### Q: Can I use multiple agents simultaneously?

Yes. If you configure different agents for DingTalk and Discord, they can respond to their respective channels simultaneously.

### Q: How to delete an agent?

Click the delete button in the "Settings → Agent Management" page in console.

**Note**: After deletion, the workspace directory is retained (to prevent accidental data loss). To completely remove it, manually delete the `~/.qwenpaw/workspaces/{agent_id}` directory.

### Q: Can the default agent be deleted?

Not recommended. The `default` agent is the system's default fallback; deleting it may cause compatibility issues.

### Q: What can agents share?

**Globally Shared**:

- Model provider configuration (API keys, model selection)
- Environment variables (TAVILY_API_KEY, etc.)

**Independent Configuration**:

- Channel settings
- Skill enablement
- Conversation history
- Cron jobs
- Persona files

---

## Upgrading from Single-Agent

If you previously used QwenPaw **v0.0.x**, upgrading to **v0.1.0** will **automatically migrate**:

1. **Automatic Migration on First Start**

   - Old configs and data are automatically moved to the `default` agent workspace
   - No manual file operations required

2. **Verify Migration**

   - After starting QwenPaw, check the agent list in console
   - You should see an agent named "Default Agent"
   - Your old conversations and configs should still be there

3. **Backup Recommendation**
   Back up your working directory before upgrading:
   ```bash
   cp -r ~/.qwenpaw ~/.qwenpaw.backup
   ```

---

## Part 2: Inter-Agent Collaboration

Agents can communicate and collaborate with each other to handle complex tasks that a single agent cannot accomplish alone.

### What is Agent Collaboration?

**Multi-Agent Collaboration** is a built-in skill that, when enabled, allows your agents to:

- Request other agents' **specialized expertise** (e.g., ask code agent to review code, ask writing agent to polish documentation)
- Access other agents' **workspace data** (e.g., read another agent's config files)
- Seek **second opinions** or professional reviews
- Invoke specific agents when the user **explicitly requests** them

### How to Enable Collaboration?

#### Method 1: Enable in Console (Recommended)

1. Switch to the agent you want to enable collaboration for
2. Go to **Workspace → Skills** page
3. Find the **Multi-Agent Collaboration** skill
4. Check to enable it
5. Click "Save"

#### Method 2: Enable via CLI

```bash
# Enable for default agent
qwenpaw skills config

# Enable for specific agent
qwenpaw skills config --agent-id abc123

# In the interactive interface:
# - Use ↑/↓ keys to find "multi_agent_collaboration"
# - Press Space to toggle
# - Press Enter to save
```

### How is Collaboration Triggered?

Once the collaboration skill is enabled, agents will automatically initiate collaboration in the following situations:

#### Trigger Method 1: User Explicitly Requests

User directly asks for another agent in the conversation:

**Example:**

```
User: Please ask the code assistant to review this code
```

The current agent will:

1. Identify that the user wants to involve "code assistant"
2. Query the available agent list
3. Send a review request to "code assistant"
4. Wait for "code assistant" to return results
5. Integrate the results and respond to the user

#### Trigger Method 2: Agent Proactively Decides

When processing a task, if the agent determines it needs another agent's expertise, it will initiate collaboration:

**Example:**

```
User: Generate a technical document and polish it with professional language

Current agent's workflow:
1. [Generate technical document draft]
2. [Determine: polishing needs writing expertise, call writing assistant]
3. [Send draft to writing assistant]
4. [Receive polished version from writing assistant]
5. [Return final document to user]
```

### Usage Scenarios

#### Scenario 1: Cross-Domain Collaboration

```
User: Analyze my project structure and generate an architecture document

Workflow:
1. Code agent analyzes project structure
2. Code agent calls writing agent
3. Writing agent generates professional documentation
4. Code agent returns final result
```

#### Scenario 2: Professional Review

```
User: What's wrong with this code? Let the senior assistant review it too

Workflow:
1. Current agent analyzes the code first
2. Identifies user requested "senior assistant" to participate
3. Calls "senior assistant" for review
4. Combines both opinions and responds to user
```

#### Scenario 3: Data Sharing

```
User: Send me the monthly report from the finance agent

Workflow:
1. Current agent identifies need for "finance agent" data
2. Requests monthly report from finance agent
3. Receives report data
4. Formats and sends to user
```

### Benefits of Collaboration

- **Specialized Division**: Each agent focuses on its domain, leveraging respective strengths in collaboration
- **Context Isolation**: Different agents' conversation histories don't interfere, avoiding confusion
- **Flexible Composition**: Dynamically combine different agents' capabilities based on task needs
- **Scalability**: Adding new agents extends the entire system's capabilities

### Importance of Agent Description

To make inter-agent collaboration more effective, you need to provide clear description information for each agent.

#### How Do Agents Identify Each Other?

When Agent A needs to collaborate with Agent B, it first queries the available agent list. The system reads and displays each agent's:

- **Name** - The agent's display name
- **ID** (agent_id) - Unique identifier
- **Description** - The expertise and purpose description filled in by the user when creating the agent (**Important**)
- **PROFILE.md** (auto-generated) - Detailed capability description automatically generated by the system based on the agent's configuration

#### How to Write Descriptions?

**When creating an agent**, the description field should clearly state:

✅ **Good description examples**:

```
Specializes in Python/JavaScript code review, refactoring, and performance optimization
```

```
Handles document writing, content polishing, and technical writing; proficient in Chinese and English
```

```
Manages financial data analysis, report generation, and budget management
```

❌ **Bad description examples**:

```
My assistant
```

```
For testing
```

```
(empty)
```

**Key elements of a good description**:

1. Clear **areas of expertise** (e.g., "code review", "document writing")
2. Specific **skill scope** (e.g., "Python/JavaScript", "bilingual")
3. **Task types** it excels at (e.g., "refactoring", "data analysis")

#### PROFILE.md Auto-Generation

The system **automatically generates** a `PROFILE.md` file based on the agent's configuration (including name, description, skills, persona files, etc.), stored in the workspace directory:

```
~/.qwenpaw/workspaces/{agent_id}/PROFILE.md
```

You can view the auto-generated PROFILE.md in the **Workspace → Files** page.

#### View Agent Information

Use CLI to view all agents' information:

```bash
qwenpaw agents list

# Example output:
# Agent ID: code_reviewer
# Name: Code Review Assistant
# Description: Specializes in Python/JavaScript code review, refactoring, and performance optimization
# Workspace: ~/.qwenpaw/workspaces/code_reviewer
# Profile: [Auto-generated detailed capability description]
```

Agents reference both **Description** and **PROFILE.md** when making collaboration decisions.

### Important Notes

- **Skill must be enabled**: Collaboration requires explicitly enabling the "Multi-Agent Collaboration" skill
- **Write clear descriptions**: When creating agents, clearly describe their expertise and task types in the description field
- **Profile is auto-generated**: PROFILE.md is automatically generated by the system; no manual writing needed
- **Automated handling**: Once enabled, agents will automatically initiate collaboration as needed; users don't need manual operations
- **Performance consideration**: Collaboration involves multiple agents, which may require more time and API calls
- **Reasonable planning**: Recommend creating 3-5 agents based on actual needs; avoid over-complexity

---

## Advanced: CLI and API

> If you're not familiar with command-line or APIs, you can skip this section. All features are available in the console.

### Agent Collaboration CLI

When agents have the collaboration skill enabled, they automatically use these CLI commands in the background:

#### Query Available Agents

```bash
qwenpaw agents list
```

This command lists all configured agents, including:

- **Agent ID**: The agent's unique identifier
- **Name**: Agent name
- **Description**: The expertise and purpose description filled in by the user when creating the agent
- **Workspace**: Workspace path
- **Profile**: Auto-generated `PROFILE.md` file content (if exists)

**Example output**:

```
Agent ID: code_reviewer
Name: Code Review Assistant
Description: Specializes in Python/JavaScript code review, refactoring, and performance optimization
Workspace: ~/.qwenpaw/workspaces/code_reviewer
Profile: [Auto-generated detailed capability description based on config and persona files]

Agent ID: writer_bot
Name: Writing Assistant
Description: Handles document writing, content polishing, and technical writing; proficient in Chinese and English
Workspace: ~/.qwenpaw/workspaces/writer_bot
Profile: [Auto-generated detailed capability description]
```

Agents reference both **Description** and **Profile** when deciding which agent to collaborate with.

#### Communicate with Other Agents

```bash
# Initiate new conversation (real-time mode, for quick queries)
qwenpaw agents chat \
  --from-agent <current_agent> \
  --to-agent <target_agent> \
  --text "Request content"

# Multi-turn conversation (maintain context)
qwenpaw agents chat \
  --from-agent <current_agent> \
  --to-agent <target_agent> \
  --session-id "<session_id>" \
  --text "Follow-up request"

# Complex task (background mode, for data analysis, report generation, etc.)
qwenpaw agents chat --background \
  --from-agent <current_agent> \
  --to-agent <target_agent> \
  --text "Complex task request"
# Returns [TASK_ID: xxx] [SESSION: xxx]

# Check background task status (--to-agent is optional when querying)
qwenpaw agents chat --background \
  --task-id <task_id>
# Status flow: submitted → pending → running → finished
# When finished, result shows: completed (✅) or failed (❌)
```

**Background Mode Explanation**:

When tasks are complex (e.g., data analysis, batch processing, report generation), use `--background` to avoid blocking the current agent, allowing it to continue processing other work. After submission, it returns a `task_id` that can be used later to query the task status and result.

**Task Status Flow**:

- `submitted`: Task accepted, waiting to start
- `pending`: Queued for execution
- `running`: Currently executing
- `finished`: Completed (check result for `completed` or `failed`)

**Scenarios for using background mode**:

- Data analysis and statistics
- Batch file processing
- Generating detailed reports
- Calling slow external APIs
- Complex tasks with uncertain execution time

> **Note**: These commands are executed automatically by agents; users typically don't need to call them manually. See [CLI - Agents](./cli#agents) for details.

### Agent Management CLI

All multi-agent-aware CLI commands accept the `--agent-id` parameter (defaults to `default`):

```bash
# View specific agent's configuration
qwenpaw channels list --agent-id abc123
qwenpaw cron list --agent-id abc123
qwenpaw skills list --agent-id abc123

# Create cron job for specific agent
qwenpaw cron create \
  --agent-id abc123 \
  --type agent \
  --name "Check Todos" \
  --cron "0 9 * * *" \
  --channel console \
  --target-user "user1" \
  --target-session "session1" \
  --text "What are my todos?"
```

**Commands Supporting `--agent-id`**:

- `qwenpaw channels` - channel management
- `qwenpaw cron` - cron jobs
- `qwenpaw daemon` - runtime status
- `qwenpaw chats` - chat management
- `qwenpaw skills` - skill management

**Commands NOT Supporting `--agent-id`** (global operations):

- `qwenpaw init` - initialization
- `qwenpaw models` - model configuration
- `qwenpaw env` - environment variables

### REST API

#### Agent Management API

| Endpoint                        | Method | Description     |
| ------------------------------- | ------ | --------------- |
| `/api/agents`                   | GET    | List all agents |
| `/api/agents`                   | POST   | Create agent    |
| `/api/agents/{agent_id}`        | GET    | Get agent info  |
| `/api/agents/{agent_id}`        | PUT    | Update agent    |
| `/api/agents/{agent_id}`        | DELETE | Delete agent    |
| `/api/agents/{agent_id}/active` | POST   | Activate agent  |

#### Agent-Scoped API

All agent-specific APIs support the `X-Agent-Id` HTTP header:

```bash
# Get specific agent's chat list
curl -H "X-Agent-Id: abc123" http://localhost:7860/api/chats

# Create cron job for specific agent
curl -X POST http://localhost:7860/api/cron/jobs \
  -H "X-Agent-Id: abc123" \
  -H "Content-Type: application/json" \
  -d '{ ... }'
```

API endpoints supporting `X-Agent-Id`:

- `/api/chats/*` - chat management
- `/api/cron/*` - cron jobs
- `/api/config/*` - channel and heartbeat config
- `/api/skills/*` - skill management
- `/api/tools/*` - tool management
- `/api/mcp/*` - MCP client management
- `/api/agent/*` - workspace files and memory

### Configuration File Structure

If you need to directly edit configuration files:

#### Old Structure (v0.0.x)

```
~/.qwenpaw/
├── config.json          # All config
├── chats.json
├── jobs.json
├── AGENTS.md
└── ...
```

#### New Structure (v0.1.0+)

```
~/.qwenpaw/
├── config.json          # Global config (providers, agents.profiles)
└── workspaces/
    ├── default/         # Default agent workspace
    │   ├── agent.json   # Agent-specific config
    │   ├── chats.json
    │   ├── jobs.json
    │   ├── AGENTS.md
    │   └── ...
    └── abc123/          # Other agent
        └── ...
```

---

## Best Practices

### Plan Your Agent Count Wisely

✅ **Recommended**: 3-5 agents, organized by primary function or platform

❌ **Not Recommended**: Creating an agent for every small feature

Too many agents increase management complexity without proportional benefits.

### Use Clear Names

✅ **Good naming**:

- `default` - Default agent
- `work-assistant` - Work assistant
- `code-reviewer` - Code review assistant

❌ **Bad naming**:

- `abc123` - Meaningless random characters
- `test1`, `test2` - Unclear purpose

### Regular Backups

Back up important agent workspaces regularly:

```bash
# Backup specific agent
cp -r ~/.qwenpaw/workspaces/abc123 ~/backups/agent-abc123-$(date +%Y%m%d)

# Backup all agents
cp -r ~/.qwenpaw/workspaces ~/backups/workspaces-$(date +%Y%m%d)
```

---

## Part 3: In-Workspace Subagents (spawn_subagent)

> Introduced in **v1.1.10**.

Beyond collaborating with agents in **separate workspaces** (`chat_with_agent`),
QwenPaw also supports spawning ephemeral sub-tasks **within the current project**.

### Three Collaboration Modes Compared

| Mode                         | Workspace                          | History              | Best for                                           |
| ---------------------------- | ---------------------------------- | -------------------- | -------------------------------------------------- |
| `chat_with_agent`            | Target agent's own workspace       | None (text only)     | Calling a specialist agent (QA, code review, etc.) |
| `spawn_subagent(fork=False)` | Same project as parent             | None (blank session) | Clean, independent sub-tasks                       |
| `spawn_subagent(fork=True)`  | Depends on environment (see below) | Full parent history  | Context-aware side tasks that may modify files     |

### Key Characteristics

- **Ephemeral**: Subagents cannot be resumed. Each call creates a fresh session that is discarded after completion.
- **Same Agent**: The subagent runs as the same agent (same config, persona, tools), just in a separate session.
- **Always available**: `fork=True` works regardless of whether Coding Mode is enabled.

### fork=True Behavior by Environment

| Environment                              | Behavior                                                                                                         |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| Coding Mode ON + project_dir is git repo | Creates a **git worktree** under `<project_dir>/.qwenpaw/worktrees/`. Subagent works in the isolated worktree.   |
| Coding Mode OFF + workspace is git repo  | Creates a **git worktree** under `<workspace_dir>/.qwenpaw/worktrees/`. Subagent works in the isolated worktree. |
| No git repo available                    | **In-place fork**: inherits conversation context, works in the same directory as the parent. No file isolation.  |

The core guarantee of `fork=True` is **conversation context inheritance**. Git worktree isolation is an automatic bonus when the project is a git repository.

### When to Use spawn_subagent?

**Use `spawn_subagent(fork=False)` (default, most common)**:

- Sub-task needs to read/write **files in the current project**
- Sub-task is self-contained and **doesn't need conversation context**

```
"List all API endpoints under src/core"
"Run the test suite and summarize failures"
"Scan the codebase for security vulnerabilities"
```

**Use `spawn_subagent(fork=True)`**:

- Sub-task **needs the full conversation context** (e.g. based on what we just discussed)
- Sub-task **modifies files** but shouldn't affect the current working tree (requires git repo)
- Sub-task needs context but **doesn't modify files** (works anywhere)

```
"Based on our discussion, write unit tests for the parser module"
"Try an alternative implementation in a separate branch for comparison"
"Summarize what we've discussed so far into a spec document"
```

**Use `chat_with_agent` (cross-agent)**:

- You need a specialist agent with its own configuration and tools

### Usage Examples

#### Foreground (waits for result)

```
User: Analyze performance bottlenecks in src/core

Agent internally calls:
spawn_subagent(task="Analyze performance bottlenecks in src/core and report findings")
→ Returns: [SESSION: sub-ab12]
            Detailed analysis...
```

#### Background (returns immediately, poll later)

```
spawn_subagent(
    task="Scan the entire codebase for security vulnerabilities",
    background=True,
)
→ Returns: [TASK_ID: task-cd34]
            [SESSION: sub-ef56]
```

#### fork=True with git repo — Inherit History, Isolated Worktree

```
spawn_subagent(
    task="Based on our discussion, write unit tests for the parser module",
    fork=True,
)
→ [SESSION: sub-gh78]
   Tests written to src/tests/...
   [FORK_BRANCH: fork/ab12ef34]
   The forked worktree has uncommitted changes. Review and merge manually.

# If the subagent makes no file changes → worktree is cleaned up automatically
```

#### fork=True without git repo — In-place with Context

```
spawn_subagent(
    task="Based on our earlier discussion, draft the API spec",
    fork=True,
)
→ [SESSION: sub-ij90]
   API spec drafted...

# No worktree involved — subagent inherits context and works in-place
```

### Background Task Lifecycle

The host stores background tasks in `WORKING_DIR/background_tasks.sqlite3`.
Queries return the newest tasks first. Above 2,000 records, the host removes
the oldest terminal tasks and their artifacts. Running tasks stay available
even when their count temporarily exceeds the limit. After a restart the host
marks orphaned tasks as `failed` with the reason `process restarted`.

On first access the host imports `background_tasks.json` and removes the
imported file only after the transaction commits. Existing results and states
remain available. Migration grants no new permission to start a turn.
Back up your working directory before upgrading if you plan to downgrade.
JSON-only versions cannot read tasks created after the upgrade.

**States.** A task is `running` until exactly one terminal state is
written: `completed`, `failed`, `cancelled`, or `timed_out`. The first
writer wins, so a cancellation racing a completion can only produce one
outcome, and cancelling twice is idempotent. The detail endpoint keeps
its existing `status` field (`running` / `finished`); `state` carries
the precise reason. The list endpoint returns `state` only.

**Ownership.** Each record stores the session, agent, user and channel
that submitted it (`caller_*`) and the session/chat/agent it runs
against (`target_*`). List, wait, and cancel require
`caller_session_id`; detail and artifact requests also accept it as
optional for compatibility. When `caller_session_id` is supplied, a
foreign record gets 403 (existing but not owned) or 404.
`parent_task_id` forms an ownership tree: when a tool inside a running
task submits another background task, it attaches to the task that is
actually executing it, so nested work stays in one caller scope.
Cancellation and timeout cascade along that tree.

**Managing tasks from tools.**

- `get_agent_tasks()` lists tasks in this conversation, newest first. Use `state`, `parent_task_id`, `limit` and `cursor` to filter and page through tasks. Listing leaves reports pending.
- `get_agent_tasks([task_id])` reads one full result immediately. Multiple IDs return summaries.
- `wait_agent(task_ids)` waits for all specified tasks. Set `mode="any"` to wait for the first. Ordinary messages do not interrupt this wait.
- `wait_agent()` waits in the current conversation for a peer message or a delegated result. The session delivers message text. Queued follow-ups keep their own turns.
  Waits last until ready or interrupted. Optional `timeout` limits the wait in seconds. Timing out or stopping the wait leaves tasks running.
  Targeted waits return summaries and the tasks still running. A result counts as collected when a foreground read or wait delivers it to the conversation context. Checking HTTP status alone leaves the default report enabled.
- `cancel_agent_task(task_id, cascade="request_cancel")` cancels one
  task. Policies:
  - `abandon` — cancel only this task; its descendants keep running.
  - `request_cancel` (default) — cancel the task and its descendants.
  - `terminate` — cancel the task and its descendants, and wait for the
    runners to exit.

**HTTP.** The console API exposes `GET /api/console/chat/tasks` (owned,
cursor-paginated list), `GET /api/console/chat/task/{task_id}` (detail),
`POST /api/console/chat/tasks/wait`,
`GET /api/console/chat/task/{task_id}/events` (SSE state stream),
`POST /api/console/chat/task/{task_id}/cancel` (with `cascade`), and
`GET /api/console/chat/task/{task_id}/artifacts/{name}` for large
results.

**Large results.** A result above 32 KiB is written to
`WORKING_DIR/task_artifacts/<task_id>/result.json`; the record keeps a
short summary. When `caller_session_id` is supplied, the artifact is
only served to the task owner.

**Messages, results and subscriptions**

- Use `chat_with_agent` for an immediate answer. Use `submit_to_agent` to create a task you can wait for or cancel separately.
  A native Console chat reports unread delegated results when idle. An active `system:jobs` wakeup takes over that report. Passive subscriptions and unmatched rules preserve the default report.
  Private task steps remain private. A job submitted directly from Console answers in its original chat and sends a summary to Inbox.
- Use `send_message(task_id, message)` to send context. A child can address its direct caller as `"parent"`.
  The default `inject` waits for the next reasoning step. Use `mode="steer"` to redirect an active child and `mode="follow_up"` to request another turn.
  Sending normally returns a receipt. A child continuation returns its answer as context, leaving an idle parent asleep.
- Use `send_message(task_id, question, mode="steer", wait=True)` to wait for that child's next message or terminal result. Other tasks cannot end this wait. The user can steer or stop it.
  Waiting supports `steer` and `inject` to a running child. Inject still waits for the child's next reasoning step. An unsolicited message from the same task also counts.
- In the original Console chat, use `manage_subscriptions(action="sources", topic="market")` to find streams by keyword. Omit `topic` to list all sources.
  Plugins filter and aggregate events. A subscription inherits the stream's mode at creation.
  `inject` waits for the next reasoning step. `follow_up` wakes the same chat for a normal reply. Use `target="inbox"` for a receipt only.
- For example, call `manage_subscriptions(action="subscribe", source="plugin:demo-feed", topic="market.news", parameters={"symbol": "BABA"})`.
  Use the subscription ID returned on creation, in the event header or in `action="list"`. Pass `subscription_id` with `action="update"` to change its delivery or `action="unsubscribe"` to stop it.
  Enter `/subscribe` to view and remove subscriptions, `/subscribe #BABA` to filter by label or `/subscribe <ID>` for a short ID.
- Use `lifetime={"once": true}` for a single input or `expires_at` for a Unix deadline in seconds.
  The first queued match reserves the one-shot subscription. Editing it with `once` still enabled arms it again. Queued events keep their original settings.
  For a decision based on the analysis, the agent can unsubscribe before answering. Already accepted events keep their original delivery and can still trigger further replies.
  With Scroll enabled, use `recall_history` to find saved notices.

**Retention.** Terminal records older than 7 days are purged together
with their artifacts. Storage is safe for multiple processes, but live
task control (cancellation, running state) is in-process; the server
runs a single worker.

### .worktreeinclude — Auto-copy Config Files into Worktree

When a git worktree is created, files ignored by `.gitignore` (like `.env`)
are not included. Create a `.worktreeinclude` file in the project root to
specify files that should be copied into the worktree automatically:

```
# .worktreeinclude
.env
.env.local
config/local.json
```

QwenPaw copies these files into the worktree when it is created, so the
subagent can run without missing configuration.

> Note: `.worktreeinclude` only applies when a git worktree is created.

### FAQ

**Q: Can I use both spawn_subagent and chat_with_agent together?**

Yes. They are complementary:

- `spawn_subagent` — in-project file tasks (same agent, ephemeral)
- `chat_with_agent` — specialist agents in other workspaces

**Q: Does fork=True require Coding Mode?**

No. `fork=True` always works:

- With a git repo (Coding Mode or workspace): you get worktree isolation + context inheritance.
- Without a git repo: you get context inheritance only (in-place work, no file isolation).

**Q: Is the worktree cleaned up automatically?**

- **With file changes**: kept. Returns `[FORK_BRANCH]` with the branch name. Merge manually, then remove with `git worktree remove`.
- **No file changes**: automatically removed.
- **No git repo**: no worktree is created, so no cleanup needed.

**Q: What about cleanup in background=True mode?**

Background mode skips automatic cleanup. Manage manually:

```bash
git worktree list
git worktree remove .qwenpaw/worktrees/<id>
```

**Q: Can I resume a subagent session?**

No. Subagents are ephemeral by design. If you need multi-turn interaction with another agent, use `chat_with_agent` with a `session_id`.

---

## Related Pages

- [CLI Commands](./cli) - Detailed CLI reference
- [Configuration & Working Directory](./config) - Config file structure
- [Console](./console) - Web management interface
- [Skills](./skills) - Skill system
