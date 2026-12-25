import { useLayoutEffect, useMemo, useReducer, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import FilesDrawer from "../../files-workspace/FilesDrawer";
import { filesDrawerReducer } from "../../files-workspace/filesDrawerState";
import type { FilesWorkspaceScope } from "../../files-workspace/filesWorkspaceScope";
import type { FileTarget } from "../../files-workspace/types";
import { conversationActivity } from "../../conversation-host/activityGate";
import { resolveWorkspaceMention } from "../transport/workspaceMention";
import styles from "./ConversationWorkspace.module.less";

export function ConversationWorkspace({
  scope,
  onInsert,
  onClose,
}: {
  scope: Extract<FilesWorkspaceScope, { kind: "session" }>;
  onInsert(text: string): boolean;
  onClose(): void;
}) {
  const { t } = useTranslation();
  const [state, dispatch] = useReducer(filesDrawerReducer, {
    kind: "workspace",
    // The responsive header owns focus restoration; the opening node can remount.
    trigger: null,
  });
  // Returning to the same directory must not revive a retired drawer.
  const owner = useMemo(
    () => ({
      agentId: scope.agentId,
      sessionId: scope.sessionId,
      chatId: scope.chatId ?? "",
      directory: scope.projectDirOverride,
    }),
    [scope.agentId, scope.sessionId, scope.chatId, scope.projectDirOverride],
  );
  const activeOwner = useRef<typeof owner>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const current = useRef<{ controller: AbortController; release(): void }>();
  const cancel = () => {
    current.current?.controller.abort();
    current.current?.release();
    current.current = undefined;
  };
  useLayoutEffect(() => {
    activeOwner.current = owner;
    setPending(false);
    setError("");
    return () => {
      activeOwner.current = undefined;
      cancel();
    };
  }, [owner]);
  const begin = (kind: "prepare" | "agent-settings") => {
    if (activeOwner.current !== owner) return null;
    const lease = conversationActivity.begin(owner, kind);
    // Activity subscribers may synchronously close the drawer.
    if (activeOwner.current === owner) return lease;
    lease?.release();
    return null;
  };
  const mention = async (target: FileTarget) => {
    if (activeOwner.current !== owner) return false;
    cancel();
    setPending(false);
    const lease = begin("prepare");
    if (activeOwner.current !== owner) return false;
    if (!lease) {
      setError(t("chat.versionSwitch.busy"));
      return false;
    }
    const operation = {
      controller: new AbortController(),
      release: lease.release,
    };
    current.current = operation;
    setError("");
    setPending(true);
    try {
      const text = await resolveWorkspaceMention(
        target,
        scope,
        operation.controller.signal,
      );
      if (current.current !== operation || operation.controller.signal.aborted)
        return false;
      if (!onInsert(text)) throw new Error(t("files.mentionUnavailable"));
      return true;
    } catch (cause) {
      if (current.current === operation && !operation.controller.signal.aborted)
        setError(cause instanceof Error ? cause.message : String(cause));
      return false;
    } finally {
      operation.release();
      if (current.current === operation) {
        current.current = undefined;
        setPending(false);
      }
    }
  };
  return (
    <>
      {pending && (
        <p className={styles.notice} role="status">
          {t("files.mentionPreparing")}
        </p>
      )}
      {error && (
        <p className={styles.notice} role="alert">
          {error}
        </p>
      )}
      {state.kind !== "closed" && (
        <FilesDrawer
          scope={scope}
          beginWorkspaceMutation={() =>
            begin("agent-settings")?.release ?? null
          }
          state={state}
          onMention={mention}
          dispatch={(event) => {
            if (activeOwner.current !== owner) return;
            if (event.type === "CLOSE") {
              activeOwner.current = undefined;
              cancel();
              onClose();
            } else dispatch(event);
          }}
        />
      )}
    </>
  );
}
