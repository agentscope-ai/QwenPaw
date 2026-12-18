import { useCallback, useEffect, useRef, useState } from "react";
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
  previewBackend,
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
  const { message, modal } = useAppMessage();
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
  const reportError = useCallback(
    (error: unknown) => {
      const detail = parseErrorDetail(error);
      if (detail?.code === "backend_requires_new_chat") {
        modal.confirm({
          title: t("agent.backend.legacyHistory"),
          content: t("agent.backend.keepDraft"),
          okText: t("agent.backend.newWithBackend", {
            name: detail.backend_id,
          }),
          cancelText: t("common.cancel"),
          onOk: () => {
            if (
              owner.current === identity &&
              useAgentStore.getState().selectedAgent === agent
            )
              window.dispatchEvent(
                new CustomEvent("qwenpaw:sidebar-new-chat", {
                  detail: { backend: detail.backend_id },
                }),
              );
          },
        });
      } else {
        message.error(
          detail?.code === "harness_switch_changed"
            ? t("harnessSettings.permissionChanged")
            : typeof detail === "string"
            ? detail
            : detail?.message ?? String(error),
        );
      }
    },
    [agent, identity, message, modal, t],
  );
  const refreshAfterConflict = useCallback(
    async (revision: number) => {
      void useAgentStore
        .getState()
        .refreshAgents()
        .catch(() => {});
      const next = await loadBackend(agent, session, chat, agentDefault).catch(() => null);
      if (next && owner.current === identity && version.current === revision)
        setLoaded({ key: identity, view: next });
    },
    [agent, session, chat, agentDefault, identity],
  );
  useEffect(() => {
    let active = true;
    let reads = 0;
    const refresh = () => {
      if (activeWrite.current === identity) return;
      const read = ++reads;
      const revision = version.current;
      void loadBackend(agent, session, chat, agentDefault)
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
  const withSelection = useCallback(
    async <T>(operation: () => Promise<T>) => {
      if (!ready || activeWrite.current === identity) return;
      activeWrite.current = identity;
      setWriting(identity);
      const revision = ++version.current;
      try {
        const result = await operation();
        if (owner.current === identity && version.current === revision)
          return result;
      } catch (error) {
        if (owner.current === identity && version.current === revision) {
          reportError(error);
          if (error instanceof ApiError && error.status === 409)
            await refreshAfterConflict(revision);
        }
      } finally {
        if (activeWrite.current === identity) activeWrite.current = "";
        if (owner.current === identity) setWriting("");
      }
    },
    [identity, reportError, refreshAfterConflict, ready],
  );
  const update = useCallback(
    async (change: SessionBackendUpdate) => {
      const next = await withSelection(() =>
        saveBackend(agent, session, chat, view, change),
      );
      if (next) setLoaded({ key: identity, view: next });
    },
    [withSelection, identity, agent, session, chat, view],
  );
  const preview = useCallback(
    (source: string, target: string) =>
      withSelection(() => previewBackend(agent, chat, view, source, target)),
    [withSelection, agent, chat, view],
  );
  const refreshSelection = useCallback(
    () => refreshAfterConflict(version.current),
    [refreshAfterConflict],
  );
  return {
    view,
    update,
    preview,
    ready,
    refreshSelection,
    busy: writing === identity,
  };
}
