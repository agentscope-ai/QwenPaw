import { useMemoizedFn } from "ahooks";
import { useEffect, useRef, useState } from "react";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useTranslation } from "react-i18next";
import { parseErrorDetail } from "@/utils/error";
import { useAgentStore } from "@/stores/agentStore";
import { ApiError } from "@/api/request";
import { isSessionModelChangedFor } from "./sessionModelEvents";
import {
  defaultBackendView,
  isBackendDraft,
  loadBackend,
  pendingBackend,
  saveBackend,
  type SessionBackendUpdate,
  type SessionBackendView,
} from "./sessionBackend";

function refreshAgents() {
  void useAgentStore
    .getState()
    .refreshAgents()
    .catch(() => {});
}

export function useSessionBackend(
  agent: string,
  session: string,
  chat?: string | null,
  running = false,
  agentDefault = "qwenpaw",
) {
  const { message } = useAppMessage();
  const { t } = useTranslation();
  const identity = JSON.stringify([agent, session, chat, agentDefault]);
  const owner = useRef(identity);
  owner.current = identity;
  const [loaded, setLoaded] = useState<{
    key: string;
    view: SessionBackendView;
  }>();
  // The chats with a save in flight, and whether a refresh was asked for
  // meanwhile. The user can move between chats while one waits, so each is
  // tracked on its own: the ref answers at once and the state renders it. A
  // save belongs to its chat, whatever the Agent's default becomes before
  // it ends.
  const saving = JSON.stringify([agent, session, chat]);
  const writes = useRef(new Map<string, boolean>());
  const [writing, setWriting] = useState<ReadonlySet<string>>(new Set());
  const version = useRef(0);
  const ready = loaded?.key === identity || !chat;
  const readyNow = useRef(ready);
  readyNow.current = ready;
  const busy = writing.has(saving);
  // A chat opened while its own save is out is read when that save ends:
  // a later save elsewhere may have made its result too old to show.
  const shouldRead = ready ? !running : !busy;
  const view =
    loaded?.key === identity
      ? loaded.view
      : pendingBackend(agent, session) ?? defaultBackendView;
  // The chat exists, but its first message has not saved this choice yet.
  // Until it has, the choice is kept and changed here, as a new chat's is.
  const draft = !!chat && isBackendDraft(view);
  const reportError = (error: unknown) => {
    const detail = parseErrorDetail(error);
    message.error(
      detail?.code === "harness_switch_changed"
        ? t("harnessSettings.permissionChanged")
        : typeof detail === "string"
        ? detail
        : detail?.message ?? String(error),
    );
  };
  // Every read of the chat that is shown goes through its effect, so that
  // the answer to an older one never replaces the answer to a newer one.
  const sendRead = useRef<(asked?: boolean) => Promise<void> | undefined>();
  // A read sent while this chat is being saved could be answered after the
  // save, with what was there before it. So it is not sent: a save that
  // succeeds returns the view, and one that fails reads the chat then.
  const refreshSelection = useMemoizedFn(async () => {
    refreshAgents();
    if (writes.current.has(saving)) writes.current.set(saving, true);
    else await sendRead.current?.(true);
  });
  useEffect(() => {
    let active = true;
    let reads = 0;
    let failures = 0;
    let retry: ReturnType<typeof setTimeout> | undefined;
    // `asked` is true for a read that the page asked for. A listener passes
    // its event.
    const refresh = (asked?: unknown) => {
      if (writes.current.has(saving)) {
        // An event during a save is a refresh asked for meanwhile.
        if (asked) writes.current.set(saving, true);
        return;
      }
      clearTimeout(retry);
      const read = ++reads;
      const revision = version.current;
      return loadBackend(agent, session, chat)
        .then((view) => {
          if (active && read === reads && revision === version.current) {
            failures = 0;
            setLoaded({ key: identity, view });
          }
        })
        .catch((error) => {
          if (!active || read !== reads || revision !== version.current) return;
          // Such a read fails silently for a chat that is already shown.
          if (asked === true && readyNow.current) return;
          // Sending waits for this selection. Report once and keep trying.
          if (!failures++) message.error(String(error));
          if (!readyNow.current)
            retry = setTimeout(refresh, Math.min(30000, 1000 * 2 ** failures));
        });
    };
    sendRead.current = refresh;
    const onDraftReset = (event: Event) => {
      if (
        !chat &&
        isSessionModelChangedFor(event, {
          agentId: agent,
          sessionId: session,
          chatId: chat,
        })
      )
        refresh();
    };
    window.addEventListener("session-model-changed", onDraftReset);
    window.addEventListener("online", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      active = false;
      sendRead.current = undefined;
      clearTimeout(retry);
      window.removeEventListener("session-model-changed", onDraftReset);
      window.removeEventListener("online", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, [agent, session, chat, identity, saving, message]);
  // Starting a stream suppresses an automatic read, but a permission
  // refresh sent by admission must still reach this chat.
  useEffect(() => {
    if (shouldRead) void sendRead.current?.();
  }, [identity, message, shouldRead]);
  const update = useMemoizedFn(async (change: SessionBackendUpdate) => {
    if (!ready || writes.current.has(saving)) return;
    // A draft is saved synchronously in sessionStorage. Only a persisted chat
    // needs an intermediate render while waiting for the server.
    const render = () => chat && setWriting(new Set(writes.current.keys()));
    writes.current.set(saving, false);
    render();
    const revision = ++version.current;
    try {
      // The first message may have saved the choice since this view was
      // read. The chat is asked again, and is changed itself if it has.
      const current = draft ? await loadBackend(agent, session, chat) : view;
      const target = isBackendDraft(current) ? undefined : chat;
      const next = await saveBackend(agent, session, target, current, change);
      if (owner.current === identity && version.current === revision)
        setLoaded({ key: identity, view: next });
    } catch (error) {
      if (owner.current === identity && version.current === revision) {
        reportError(error);
        // The chat stays busy until what the server has is shown again. A
        // refresh asked for during a read is answered by one more read.
        const conflict = error instanceof ApiError && error.status === 409;
        if (conflict) refreshAgents();
        if (conflict || writes.current.get(saving)) {
          let next: SessionBackendView | undefined;
          do {
            writes.current.set(saving, false);
            next = await loadBackend(agent, session, chat).catch(() => next);
            if (owner.current !== identity || version.current !== revision)
              return;
          } while (writes.current.get(saving));
          if (next) setLoaded({ key: identity, view: next });
        }
      }
    } finally {
      writes.current.delete(saving);
      render();
    }
  });
  return {
    view,
    update,
    ready,
    draft,
    refreshSelection,
    busy,
  };
}
