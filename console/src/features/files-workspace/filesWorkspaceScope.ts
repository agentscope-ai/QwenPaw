export type FilesWorkspaceScope =
  | {
      kind: "agent";
      agentId: string;
    }
  | {
      kind: "session";
      agentId: string;
      sessionId: string;
      chatId?: string;
      projectDirOverride?: string;
    };

export function filesWorkspaceScopeKey(scope: FilesWorkspaceScope): string {
  if (scope.kind === "agent") {
    return `agent:${scope.agentId}`;
  }
  return `session:${scope.agentId}:${scope.sessionId}`;
}

export function agentFilesScopeKey(agentId: string): string {
  return filesWorkspaceScopeKey({ kind: "agent", agentId });
}

export function sessionFilesScopeKey(
  agentId: string,
  sessionId: string,
): string {
  return filesWorkspaceScopeKey({
    kind: "session",
    agentId,
    sessionId,
  });
}

/** Clipboard enrichment requires the same workspace, including draft ownership. */
export function editorCopyScopeKey(scope: FilesWorkspaceScope): string {
  return JSON.stringify(
    scope.kind === "agent"
      ? [scope.kind, scope.agentId]
      : [
          scope.kind,
          scope.agentId,
          scope.sessionId,
          scope.chatId,
          scope.projectDirOverride,
        ],
  );
}
