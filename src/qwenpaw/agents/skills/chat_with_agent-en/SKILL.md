---
name: chat_with_agent
description: Use this skill when you need to consult another agent, ask for help, or involve a specific agent the user asked for.
metadata:
  builtin_skill_version: "1.5"
  qwenpaw:
    emoji: "💬"
---

# Work with another agent

- Use the requested agent. Look up unknown IDs with `list_agents()`.
- Call `chat_with_agent(to_agent, text)` for an immediate answer. Reuse its `session_id` to continue the discussion.
- Use `submit_to_agent(to_agent, text)` for independent work. Read with `get_agent_tasks([task_id])`. Use `wait_agent(task_ids)` for the whole group or `wait_agent()` for a message or completion.
- Send context with `send_message(task_id, message)`. Address the caller as `"parent"`. Request another turn with `mode="follow_up"` or redirect a running child with `mode="steer"`.
- To ask a running child and wait, use `send_message(task_id, question, mode="steer", wait=True)`.
