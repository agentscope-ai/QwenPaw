import type { TFunction } from "i18next";
import { getBrowserTitle } from "../../../components/Chat/ToolCards/cards/deprecated/browserTitle";
import { resultText, toolParameters } from "../domain/executionEntries";

function excerpt(raw: unknown, length = 120) {
  if (typeof raw !== "string") return "";
  const text = raw.trim().replace(/\s+/g, " ");
  // Never surface a partial credential in the heading or tooltip.
  if (
    /(?:authorization|bearer|password|passwd|api[_-]?key|secret|token|cookie|private.key|--?p\s|https?:\/\/[^/\s]+@|sk-[\w-]{10,})/i.test(
      text,
    )
  )
    return "";
  if (text.length <= length) return text;
  const half = Math.floor((length - 3) / 2);
  return text.slice(0, half) + " … " + text.slice(-half);
}

function lines(text: unknown) {
  return typeof text === "string" && text ? text.split("\n").length : 0;
}

export function toolRowSummary(
  name: string,
  args: unknown,
  output: unknown,
  completed: boolean,
  t: TFunction,
): { title?: string; badge?: string; path?: string } {
  const p = toolParameters(args);
  const path =
    p.file_path || p.path || p.image_path || p.video_path || p.audio_path;
  const file = typeof path === "string" ? path.split(/[\\/]/).pop() : "";
  switch (name) {
    case "shell":
    case "bash":
    case "terminal":
    case "run_command":
    case "execute_shell_command":
    case "run_shell_command": {
      const command = excerpt(p.title) || excerpt(p.command || p.cmd);
      const key = completed ? "tool.shellCompleted" : "tool.shell";
      return { title: command ? t(key, { command }) : t(key + "Default") };
    }
    case "grep_search":
    case "glob_search": {
      const grep = name === "grep_search";
      const key = grep ? "tool.grepSearch" : "tool.globSearch";
      const pattern = excerpt(p.pattern);
      const text = completed ? resultText(output) : "";
      const count = text.trim().startsWith("No matches found")
        ? 0
        : lines(text);
      return {
        title: pattern ? t(key, { pattern }) : t(key + "Default"),
        badge: count
          ? t(grep ? "tool.lineBadge.matches" : "tool.lineBadge.files", {
              count,
            })
          : undefined,
      };
    }
    case "memory_search": {
      const query = excerpt(p.query || p.text);
      const limit = p.limit ?? p.max_results;
      return {
        title: [
          query
            ? t("tool.memorySearch", { query })
            : t("tool.memorySearchDefault"),
          Number.isFinite(limit) && "limit=" + limit,
          Number.isFinite(p.min_score) && "min_score=" + p.min_score,
        ]
          .filter(Boolean)
          .join(" · "),
      };
    }
    case "run_tool_batch":
      return {
        title: t("tool.runToolBatch", { workflow: file || "workflow" }),
      };
    case "get_current_time":
    case "set_user_timezone":
      return {
        title:
          name === "get_current_time"
            ? t("tool.getCurrentTime")
            : t("tool.setTimezone", { timezone: excerpt(p.timezone_name) }),
        badge: completed ? excerpt(resultText(output), 80) : undefined,
      };
    case "read_file":
    case "write_file":
    case "append_file":
    case "edit_file": {
      if (!completed) return {};
      const count = lines(
        name === "read_file" ? resultText(output) : p.content,
      );
      const badge =
        name === "edit_file"
          ? [
              typeof p.new_text === "string" &&
                t("tool.lineBadge.addLines", { count: lines(p.new_text) }),
              typeof p.old_text === "string" &&
                t("tool.lineBadge.delLines", { count: lines(p.old_text) }),
            ]
              .filter(Boolean)
              .join(" ")
          : count
          ? t("tool.lineBadge.lines", { count })
          : undefined;
      return {
        badge,
        path:
          file &&
          typeof path === "string" &&
          !/^(?:[a-z]+:\/\/|\/\/)|[\r\n\0]/i.test(path)
            ? path
            : undefined,
      };
    }
    case "browser_use": {
      const params = Object.fromEntries(
        Object.entries(p).map(([key, value]) => [
          key,
          typeof value === "string"
            ? excerpt(value)
            : typeof value === "number" || typeof value === "boolean"
            ? value
            : undefined,
        ]),
      );
      return { title: getBrowserTitle(name, params, t) };
    }
    case "desktop_screenshot":
      return { title: t("tool.desktopScreenshot") };
    case "get_token_usage":
      return { title: t("tool.getTokenUsage") };
    case "list_agents":
      return { title: t("tool.listAgents") };
    case "run_code":
      return { title: t("codingMode.runCode") };
    case "delegate_external_agent": {
      const runner = excerpt(p.runner);
      return {
        title: runner
          ? t("tool.delegateExternalAgent", { runner })
          : t("tool.delegateExternalAgentDefault"),
      };
    }
    case "chat_with_agent":
    case "submit_to_agent":
    case "check_agent_task": {
      const agent = excerpt(p.agent_id || p.to_agent);
      const taskId = excerpt(p.task_id);
      if (name === "check_agent_task")
        return {
          title: agent
            ? t(taskId ? "tool.checkAgentTask" : "tool.checkAgentTaskAgent", {
                agent,
                taskId,
              })
            : t("tool.checkAgentTaskDefault"),
        };
      if (name === "chat_with_agent")
        return {
          title: agent
            ? t("tool.chatWithAgent", { agent })
            : t("tool.chatWithAgentDefault"),
        };
      const task = excerpt(p.text, 20);
      const id =
        completed &&
        excerpt(resultText(output).match(/\[TASK_ID:\s*(.+?)\]/)?.[1]);
      return {
        title: agent
          ? t("tool.submitToAgent", { agent, task: task && " " + task })
          : t("tool.submitToAgentDefault"),
        badge: completed
          ? id
            ? t("tool.inlineResult.taskId", { id })
            : t("tool.inlineResult.submitted")
          : undefined,
      };
    }
    case "send_file_to_user":
    case "view_image":
    case "view_video": {
      const key =
        name === "view_image"
          ? "tool.viewImage"
          : name === "view_video"
          ? "tool.viewVideo"
          : "tool.sendFile";
      return { title: file ? t(key, { file }) : t(key + "Default") };
    }
    default:
      return { title: t("tool.execute", { tool: name }) };
  }
}
