import { request } from "../../../../api/request";
import type { EffectiveProjectDirectory } from "../../../../api/modules/chatProjectDirectory";
import type { ProjectDirectoryInfo } from "../../../../api/modules/projectDirectory";
import type { DirectoryPage } from "../../../files-workspace/types";
import { getPendingProjectDirs } from "../../../project-directory/pendingProjectDirectory";
import { formatFileMention } from "../../../../pages/Chat/fileReferenceFormatting";
import {
  PendingProjectPathError,
  type ComposerSuggestion,
  type ComposerTrigger,
} from "./triggers";

/** On-demand project-path completion; no recursive scan or ambient agent lookup. */
export function createFileTrigger(scope: {
  agentId: string;
  chatId?: string;
  settingsId: string;
}): ComposerTrigger {
  const { agentId, chatId, settingsId } = scope;
  return {
    id: "files",
    trigger: "@",
    position: "word",
    acceptsQuery: (query) => !query.startsWith(" ") && !/[\r\n]/.test(query),
    async search(query, signal) {
      const path = query.replace(/\\/g, "/").replace(/^\//, "");
      const separator = path.lastIndexOf("/");
      const directory = separator < 0 ? "" : path.slice(0, separator);
      const prefix = path.slice(separator + 1).toLocaleLowerCase();
      if (
        directory.split("/").some((part) => part === ".." || part === ".") ||
        /^[a-z]:/i.test(path)
      )
        return [];
      const pending = !chatId
        ? getPendingProjectDirs(agentId, settingsId)?.dirs[0]?.path
        : undefined;
      if (pending) {
        // Fetch rejects some paths and silently trims others. Never search
        // a different directory and then label its results with this path.
        const key = "X-Session-Project-Dir";
        let transmitted: string | null;
        try {
          transmitted = new Headers({ [key]: pending }).get(key);
        } catch {
          throw new PendingProjectPathError();
        }
        if (transmitted !== pending) throw new PendingProjectPathError();
      }
      const headers = {
        "X-Agent-Id": agentId,
        ...(chatId
          ? { "X-Chat-Id": chatId }
          : pending
          ? { "X-Session-Project-Dir": pending }
          : {}),
      };
      const readPage = (cursor?: string) => {
        const params = new URLSearchParams({
          path: directory,
          root: "project",
          limit: "200",
        });
        if (cursor) params.set("cursor", cursor);
        return request<DirectoryPage>(`/workspace/tree?${params}`, {
          headers,
          signal,
        });
      };
      const root = pending
        ? Promise.resolve(pending)
        : chatId
        ? request<EffectiveProjectDirectory>(
            `/chats/${encodeURIComponent(chatId)}/project-dir`,
            { headers, signal },
          ).then((value) => value.project_dir)
        : request<ProjectDirectoryInfo>("/workspace/project-directory", {
            headers,
            signal,
          }).then((value) => value.path);
      const [absoluteRoot, first] = await Promise.all([root, readPage()]);
      const suggestions: ComposerSuggestion[] = [];
      let page = first;
      const cursors = new Set<string>();
      for (;;) {
        if (signal.aborted) return [];
        for (const entry of page.entries) {
          if (!entry.name.toLocaleLowerCase().startsWith(prefix)) continue;
          const absolute = `${absoluteRoot
            .replace(/\\/g, "/")
            .replace(/\/$/, "")}/${entry.path.replace(/^\//, "")}`;
          suggestions.push({
            id: entry.path,
            label: entry.name + (entry.kind === "directory" ? "/" : ""),
            description: absolute,
            continueQuery: entry.kind === "directory",
            insertText:
              entry.kind === "directory"
                ? `@${entry.path}/`
                : `${formatFileMention(absolute)} `,
          });
          if (suggestions.length === 20) return suggestions;
        }
        if (!page.has_more || !page.next_cursor) return suggestions;
        if (cursors.has(page.next_cursor))
          throw new Error("Directory cursor did not advance");
        cursors.add(page.next_cursor);
        page = await readPage(page.next_cursor);
      }
    },
  };
}
