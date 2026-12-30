/** Hand workspace files to the operating system through the Tauri shell. */
import { invoke } from "@tauri-apps/api/core";
import { buildAuthHeaders } from "../api/authHeaders";
import { workspaceApi } from "../api/modules/workspace";
import type { WorkspaceRoot } from "../features/files-workspace/types";

// Keep in sync with console/src-tauri/src/workspace_item.rs.
const LAUNCHABLE_FILE_ERROR = "launchable_file";
const COMMANDS = {
  open: "open_workspace_item",
  reveal: "reveal_workspace_item",
} as const;

export type NativeFileAction = keyof typeof COMMANDS;

interface NativeWorkspaceFile {
  path: string;
  root?: WorkspaceRoot;
  chatId?: string;
  projectDirOverride?: string;
}

/** Run one native action; rejects with the shell's error. */
export async function runNativeFileAction(
  action: NativeFileAction,
  { path, root, chatId, projectDirOverride }: NativeWorkspaceFile,
): Promise<void> {
  await invoke(COMMANDS[action], {
    url: workspaceApi.getLocalFileUrl(path, root),
    headers: {
      ...buildAuthHeaders(),
      ...(chatId ? { "X-Chat-Id": chatId } : {}),
      ...(!chatId && projectDirOverride
        ? { "X-Session-Project-Dir": projectDirOverride }
        : {}),
    },
  });
}

/** The shell refused to open a file because that would run it. */
export function isLaunchableFileError(error: unknown): boolean {
  return error === LAUNCHABLE_FILE_ERROR;
}

/** Locale key naming the file manager of the current OS. */
export function revealLabelKey(userAgent = navigator.userAgent): string {
  if (/Mac/i.test(userAgent)) return "files.revealInFinder";
  if (/Windows/i.test(userAgent)) return "files.revealInExplorer";
  return "files.revealInFileManager";
}
