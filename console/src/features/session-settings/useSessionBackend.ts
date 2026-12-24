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
  loadBackend,
  pendingBackend,
  saveBackend,
  type SessionBackendUpdate,
  type SessionBackendView,
} from "./sessionBackend";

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
  const [writing, setWriting] = useState("");
  const version = useRef(0);
  const activeWrite = useRef("");
  const ready = loaded?.key === identity || !chat;
  const shouldRead = !running || !ready;
  const view =
    loaded?.key === identity
      ? loaded.view
      : pendingBackend(agent, session) ?? defaultBackendView;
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
  const refreshSelection = useMemoizedFn(async () => {
    const revision = version.current;
    void useAgentStore
      .getState()
      .refreshAgents()
      .catch(() => {});
    const next = await loadBackend(agent, session, chat).catch(() => null);
    if (next && owner.current === identity && version.current === revision)
      setLoaded({ key: identity, view: next });
  });
  useEffect(() => {
    let active = true;
    let reads = 0;
    const refresh = () => {
      if (activeWrite.current === identity) return;
      const read = ++reads;
      const revision = version.current;
      void loadBackend(agent, session, chat)
        .then((view) => {
          if (active && read === reads && revision === version.current)
            setLoaded({ key: identity, view });
        })
        .catch((error) => {
          if (active && read === reads && revision === version.current)
            message.error(String(error));
        });
    };
    // The first send can create the chat while the response is streaming.
    // Load its persisted selection before allowing a next-turn choice.
    if (shouldRead) refresh();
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
      window.removeEventListener("session-model-changed", onDraftReset);
      window.removeEventListener("online", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, [agent, session, chat, agentDefault, identity, message, shouldRead]);
  const update = useMemoizedFn(async (change: SessionBackendUpdate) => {
    if (!ready || activeWrite.current === identity) return;
    activeWrite.current = identity;
    // A draft is saved synchronously in sessionStorage. Only a persisted chat
    // needs an intermediate render while waiting for the server.
    if (chat) setWriting(identity);
    const revision = ++version.current;
    try {
      const next = await saveBackend(agent, session, chat, view, change);
      if (owner.current === identity && version.current === revision)
        setLoaded({ key: identity, view: next });
    } catch (error) {
      if (owner.current === identity && version.current === revision) {
        reportError(error);
        if (error instanceof ApiError && error.status === 409)
          await refreshSelection();
      }
    } finally {
      if (activeWrite.current === identity) activeWrite.current = "";
      if (owner.current === identity) setWriting("");
    }
  });
  return {
    view,
    update,
    ready,
    refreshSelection,
    busy: writing === identity,
  };
}
