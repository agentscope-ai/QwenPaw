---
name: chat_with_agent
description: 当你需要咨询其他 agent、寻求帮助，或用户明确要求某个 agent 参与时，使用本 skill。
metadata:
  builtin_skill_version: "1.5"
  qwenpaw:
    emoji: "💬"
---

# 与 Agent 协作

- 按用户指定的对象委派。目标 ID 不明确时用 `list_agents()`。
- 当场咨询用 `chat_with_agent(to_agent, text)`。多轮讨论复用返回的 `session_id`。
- 可独立交付的工作用 `submit_to_agent(to_agent, text)`。用 `get_agent_tasks([task_id])` 读结果，`wait_agent(task_ids)` 等全部完成，`wait_agent()` 等来信或任务完成。
- 补充资料用 `send_message(task_id, message)`，给委派方发送时目标填 `"parent"`。要对方继续一轮时用 `mode="follow_up"`，改变子任务当前方向用 `mode="steer"`。
- 问正在执行的子任务并等回信，用 `send_message(task_id, question, mode="steer", wait=True)`。
