import { conversationMediaUrl } from "./mediaUrl";
import { request } from "../../../api/request";
import type { MdFileInfo } from "../../../api/types/workspace";
import type { EffectiveProjectDirectory } from "../../../api/modules/chatProjectDirectory";
import type { ProjectDirectoryInfo } from "../../../api/modules/projectDirectory";
import type { FileTarget } from "../../files-workspace/types";
import { formatFileMention } from "../../../pages/Chat/fileReferenceFormatting";

const absolute = (path: string) => /^(?:\/|[a-z]:[\\/]|\\\\)/i.test(path);

type WorkspaceScope = {
  agentId: string;
  chatId?: string;
  projectDirOverride?: string;
};

async function resolveWorkspacePath(
  target: FileTarget,
  scope: WorkspaceScope,
  signal: AbortSignal,
): Promise<string> {
  const { agentId, chatId, projectDirOverride } = scope;
  const options = {
    signal,
    headers: {
      "X-Agent-Id": agentId,
      ...(chatId ? { "X-Chat-Id": chatId } : {}),
    },
  };
  signal.throwIfAborted();
  let path = target.path;
  if (!path || path.includes("\0")) throw new Error("文件路径无效");
  if (!absolute(path)) {
    if (target.source === "workspace") {
      const relative = path.replace(/\\/g, "/");
      if (
        /^[a-z]:/i.test(relative) ||
        relative
          .split("/")
          .some((part) => !part || part === "." || part === "..")
      )
        throw new Error("无法确认相对文件路径");
      const root = target.root ?? "project";
      let directory: string | undefined;
      if (root.startsWith("project:"))
        directory = root.slice("project:".length);
      else if (root === "project" && !chatId && projectDirOverride)
        directory = projectDirOverride;
      else if (root === "project" && chatId)
        directory = (
          await request<EffectiveProjectDirectory>(
            `/chats/${encodeURIComponent(chatId)}/project-dir`,
            options,
          )
        ).project_dir;
      else {
        const info = await request<ProjectDirectoryInfo>(
          "/workspace/project-directory",
          options,
        );
        directory = root === "workspace" ? info.workspace_dir : info.path;
      }
      if (!directory || !absolute(directory))
        throw new Error("未能确认文件所在的根目录");
      path = `${directory.replace(/\\/g, "/").replace(/\/+$/, "")}/${relative}`;
    } else if (target.source === "attachment") {
      throw new Error("历史附件缺少可引用的绝对路径");
    } else {
      const endpoint =
        target.source === "profile"
          ? "/workspace/files"
          : `/workspace/memory${
              target.source === "memory" ? "" : `?section=${target.source}`
            }`;
      const files = await request<MdFileInfo[]>(endpoint, options);
      const matches = files.filter(
        (file) => file.path === path || file.filename === path,
      );
      if (matches.length !== 1 || !absolute(matches[0].path))
        throw new Error("未能唯一确认文件路径，请重新打开文件后重试");
      path = matches[0].path;
    }
  }
  signal.throwIfAborted();
  return path;
}

export async function resolveReferencePreview(
  referencePath: string,
  scope: WorkspaceScope,
  signal: AbortSignal,
) {
  const path = await resolveWorkspacePath(
    { source: "workspace", path: referencePath },
    scope,
    signal,
  );
  const url = conversationMediaUrl(path, "file");
  if (!url) throw new Error("Invalid reference path");
  return { path, url, name: path.replace(/\\/g, "/").split("/").pop() || path };
}

/** Resolve a file's provenance before serializing it into the existing input protocol. */
export async function resolveWorkspaceMention(
  source: FileTarget,
  scope: WorkspaceScope,
  signal: AbortSignal,
): Promise<string> {
  const target = { ...source };
  const path = await resolveWorkspacePath(target, scope, signal);
  signal.throwIfAborted();
  if (target.line !== undefined || target.endLine !== undefined) {
    const start = target.line;
    const end = target.endLine ?? start;
    if (
      !start ||
      !Number.isInteger(start) ||
      !end ||
      !Number.isInteger(end) ||
      start < 1 ||
      end < start ||
      /[\r\n]/.test(path)
    )
      throw new Error("文件引用行范围无效");
    return `\n${path}:${start}${end === start ? "" : `-${end}`}\n`;
  }
  return `${formatFileMention(path)} `;
}
