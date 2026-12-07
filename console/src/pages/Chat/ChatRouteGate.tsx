import { Suspense, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router-dom";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { useAgentStore } from "../../stores/agentStore";
import { chatRouteOwner, getSessionIdFromPath } from "../../utils/sessionRoute";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import { prefetchChatHistory } from "./chatRoutePrefetch";
import { RemoteAgentNotice } from "../../features/remote-agents/RemoteAgentNotice";
import { isRemoteAgentKey } from "../../features/remote-agents/agentKey";
import styles from "./ChatRouteGate.module.less";

const loadChatPage = () => import("./index");
const ChatPage = lazyWithRetry(loadChatPage, "Chat/index");

type GateState = "resolving" | "ready" | "not-found" | "error";

export default function ChatRouteGate() {
  const { t } = useTranslation();
  const location = useLocation();
  const reference = getSessionIdFromPath(location.pathname);
  const needsResolution = reference !== undefined && reference !== "new";
  const [state, setState] = useState<GateState>(
    needsResolution ? "resolving" : "ready",
  );
  const [attempt, setAttempt] = useState(0);
  const [failure, setFailure] = useState<unknown>(null);
  const activated = useRef(!needsResolution);
  const routeOwner = useAgentStore((store) =>
    chatRouteOwner(location.search, store.selectedAgent, store.lastLocalAgent),
  );
  const routeOwnerAgent = useAgentStore((store) =>
    store.agents.find((agent) => agent.id === routeOwner),
  );

  useEffect(() => {
    if (activated.current) return;
    if (!needsResolution || !reference) {
      activated.current = true;
      setState("ready");
      return;
    }

    const controller = new AbortController();
    const resolveRoute = async () => {
      setState("resolving");
      try {
        const { selectedAgent, lastLocalAgent } = useAgentStore.getState();
        const { agent_id: agentId, chat } = await chatApi.resolveChat(
          reference,
          {
            currentAgentId: chatRouteOwner(
              location.search,
              selectedAgent,
              lastLocalAgent,
            ),
            signal: controller.signal,
          },
        );
        if (controller.signal.aborted) return;

        if (agentId !== selectedAgent) {
          useAgentStore.getState().setSelectedAgent(agentId);
        }
        const historyPromise = prefetchChatHistory(
          chat.id,
          agentId,
          controller.signal,
        );
        if (chat.status === "running") {
          const [{ default: sessionApi }] = await Promise.all([
            import("./sessionApi"),
            loadChatPage(),
          ]);
          if (controller.signal.aborted) return;
          sessionApi.registerResolvedChat(chat, sessionApi.getActiveOwner());
          activated.current = true;
          setState("ready");
          return;
        }

        const [{ default: sessionApi }] = await Promise.all([
          import("./sessionApi"),
          loadChatPage(),
          historyPromise,
        ]);
        if (controller.signal.aborted) return;
        sessionApi.registerResolvedChat(chat, sessionApi.getActiveOwner());
        activated.current = true;
        setState("ready");
      } catch (error) {
        if (
          controller.signal.aborted ||
          (error instanceof DOMException && error.name === "AbortError")
        ) {
          return;
        }
        setFailure(error);
        setState(
          error instanceof ApiError && error.status === 404
            ? "not-found"
            : "error",
        );
      }
    };

    void resolveRoute();
    return () => controller.abort();
  }, [attempt, reference, needsResolution]);

  if (
    (state === "error" || state === "not-found") &&
    isRemoteAgentKey(routeOwner) &&
    routeOwnerAgent?.remote
  ) {
    // Say why the remote service is unreachable rather than "not found".
    return (
      <div className={styles.gate}>
        <div className={styles.error}>
          <RemoteAgentNotice
            agent={routeOwnerAgent}
            error={failure}
            onRecovered={() => setAttempt((value) => value + 1)}
          />
          <button
            className={styles.retry}
            type="button"
            onClick={() => setAttempt((value) => value + 1)}
          >
            {t("common.retry")}
          </button>
        </div>
      </div>
    );
  }

  if (state === "error" || state === "not-found") {
    return (
      <div className={styles.gate} role="alert">
        <div className={styles.error}>
          <span>
            {t(
              state === "not-found"
                ? "chat.routeNotFound"
                : "chat.sessionLoadFailed",
            )}
          </span>
          <button
            className={styles.retry}
            type="button"
            onClick={() => setAttempt((value) => value + 1)}
          >
            {t("common.retry")}
          </button>
        </div>
      </div>
    );
  }

  if (state === "resolving") {
    return (
      <div className={styles.gate} role="status">
        {t("common.loading")}
      </div>
    );
  }

  return (
    <Suspense
      fallback={
        <div className={styles.gate} role="status">
          {t("common.loading")}
        </div>
      }
    >
      <ChatPage />
    </Suspense>
  );
}
