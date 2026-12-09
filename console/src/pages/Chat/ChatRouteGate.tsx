import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";
import { chatApi } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import { useAgentStore } from "../../stores/agentStore";
import { CHAT_BASE_PATH, getSessionIdFromPath } from "../../utils/sessionRoute";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import { prefetchChatHistory } from "./chatRoutePrefetch";
import styles from "./ChatRouteGate.module.less";

const loadChatPage = () => import("./index");
const ChatPage = lazyWithRetry(loadChatPage, "Chat/index");
const ChatRouteNotFoundDialog = lazy(
  () => import("./components/ChatRouteNotFoundDialog"),
);

type GateState = "resolving" | "ready" | "not-found" | "error";

function ChatRouteFallback({
  children,
  onNewChat,
  role = "status",
}: {
  children: ReactNode;
  onNewChat: () => void;
  role?: "alert" | "status";
}) {
  useEffect(() => {
    window.addEventListener("qwenpaw:sidebar-new-chat", onNewChat);
    return () =>
      window.removeEventListener("qwenpaw:sidebar-new-chat", onNewChat);
  }, [onNewChat]);

  return (
    <div className={styles.gate} role={role}>
      {children}
    </div>
  );
}

export default function ChatRouteGate() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const reference = getSessionIdFromPath(location.pathname);
  const needsResolution = reference !== undefined && reference !== "new";
  const [state, setState] = useState<GateState>(
    needsResolution ? "resolving" : "ready",
  );
  const [attempt, setAttempt] = useState(0);
  const activated = useRef(!needsResolution);
  const resolutionController = useRef<AbortController | null>(null);
  const handleNewChat = useCallback(() => {
    resolutionController.current?.abort();
    sessionStorage.setItem("qwenpaw_pending_new_chat", "1");
    navigate(CHAT_BASE_PATH, { replace: true });
  }, [navigate]);

  useEffect(() => {
    if (activated.current) return;
    if (!needsResolution || !reference) {
      activated.current = true;
      setState("ready");
      return;
    }

    const controller = new AbortController();
    resolutionController.current = controller;
    const resolveRoute = async () => {
      setState("resolving");
      try {
        const currentAgentId = useAgentStore.getState().selectedAgent;
        const { agent_id: agentId, chat } = await chatApi.resolveChat(
          reference,
          {
            currentAgentId,
            signal: controller.signal,
          },
        );
        if (controller.signal.aborted) return;

        if (agentId !== currentAgentId) {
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

  if (state === "error" || state === "not-found") {
    return (
      <ChatRouteFallback onNewChat={handleNewChat} role="alert">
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
            onClick={handleNewChat}
          >
            {t("chat.newTask")}
          </button>
          {state === "error" && (
            <button
              className={styles.retry}
              type="button"
              onClick={() => setAttempt((value) => value + 1)}
            >
              {t("common.retry")}
            </button>
          )}
        </div>
        {state === "not-found" && (
          <Suspense fallback={null}>
            <ChatRouteNotFoundDialog
              key={reference}
              onNewChat={handleNewChat}
            />
          </Suspense>
        )}
      </ChatRouteFallback>
    );
  }

  if (state === "resolving") {
    return (
      <ChatRouteFallback onNewChat={handleNewChat}>
        {t("common.loading")}
      </ChatRouteFallback>
    );
  }

  return (
    <Suspense
      fallback={
        <ChatRouteFallback onNewChat={handleNewChat}>
          {t("common.loading")}
        </ChatRouteFallback>
      }
    >
      <ChatPage />
    </Suspense>
  );
}
