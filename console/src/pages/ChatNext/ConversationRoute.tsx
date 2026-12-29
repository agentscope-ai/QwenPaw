import {
  getDraftStorageKey,
  PREFILL_CONSUMED_PREFIX,
} from "../Chat/chatInputDraft";
import { bindConversationSession } from "../../plugins/hostSdk/conversationSession";
import {
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Button, Space } from "antd";
import { GitFork, MessageSquareWarning } from "lucide-react";
import boundary from "../Chat/ForkBoundary.module.less";
import styles from "./ConversationRoute.module.less";
import { ApiError } from "../../api/request";
import { SessionTitle } from "../Chat/components/ChatHeaderTitle/SessionTitle";
import { chatApi } from "../../api/modules/chat";
import type { ChatSpec } from "../../api/types/chat";
import { useAgentStore } from "../../stores/agentStore";
import {
  SESSION_LIST_REFRESH_EVENT,
  useSessionListStore,
} from "../../stores/sessionListStore";
import {
  CHAT_BASE_PATH,
  buildChatPath,
  getSessionIdFromPath,
} from "../../utils/sessionRoute";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import {
  ConversationVersionHost,
  type ConversationVersion,
} from "../../features/conversation-host/ConversationVersionHost";
import { initialConversationVersion } from "../../features/conversation-host/versionChoice";
import { NextChatNavigation } from "../../features/conversation-host/ConsoleRouter";
import { useConversationRoute } from "../../features/conversation-host/useConversationRoute";
import { useApprovalContext } from "../../contexts/ApprovalContext";
import {
  activePage,
  nextPage,
} from "../../features/conversation-host/chatNextModules";

const NextPage = nextPage.Page;
const LegacyPage = lazyWithRetry(
  () => import("../../features/conversation-host/LegacyConversationPage"),
  "Chat/ChatRouteGate",
);

function NextRouteContent({
  chatId,
  runtimeSessionId,
  onNewChat,
  approvalUnavailable,
  onEmptyLinkedText,
  children,
}: {
  chatId?: string;
  runtimeSessionId?: string;
  onNewChat(): void;
  approvalUnavailable: boolean;
  onEmptyLinkedText?(): void;
  children: React.ReactNode;
}) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  useLayoutEffect(() => {
    // This route already opens a fresh draft. Never replay the sidebar's
    // one-shot request when a later version switch mounts the legacy SDK.
    try {
      sessionStorage.removeItem("qwenpaw_pending_new_chat");
    } catch {
      // Storage may be unavailable. The next page needs no flag to open.
    }
  }, []);
  useLayoutEffect(
    () =>
      bindConversationSession({
        pathname,
        chatId: chatId ?? null,
        runtimeSessionId: runtimeSessionId ?? null,
      }),
    [pathname, chatId, runtimeSessionId],
  );
  useEffect(() => {
    onEmptyLinkedText?.();
  }, [onEmptyLinkedText]);
  useEffect(() => {
    if (approvalUnavailable)
      navigate("/inbox?tab=approvals", { replace: true });
  }, [approvalUnavailable, navigate]);
  useEffect(() => {
    // Load alongside identity resolution; mounting still requires its result.
    // The lazy boundary handles a failed import when the page is rendered.
    nextPage.preload();
    activePage.preload();
  }, []);
  useEffect(() => {
    window.addEventListener("qwenpaw:sidebar-new-chat", onNewChat);
    return () =>
      window.removeEventListener("qwenpaw:sidebar-new-chat", onNewChat);
  }, [onNewChat]);
  return (
    <>
      <NextChatNavigation />
      {children}
    </>
  );
}

export function ChatPage() {
  return <ConversationRoute defaultVersion={initialConversationVersion} />;
}

/** Separate product entry with mutually exclusive legacy and next pages. */
export default function ConversationRoute({
  defaultVersion,
}: {
  defaultVersion?: ConversationVersion;
}) {
  const { approvals } = useApprovalContext();
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const selectedAgent = useAgentStore((state) => state.selectedAgent);
  const previousAgent = useRef(selectedAgent);
  const synchronizedAgent = useRef<string>();
  const externalAgentChange =
    previousAgent.current !== selectedAgent &&
    synchronizedAgent.current !== selectedAgent;
  const reference = getSessionIdFromPath(location.pathname);
  const linkedText =
    location.pathname === CHAT_BASE_PATH
      ? new URLSearchParams(location.search).get("q")
      : null;
  const [acceptedDraftVisit, setAcceptedDraftVisit] = useState<string>();
  const draftVisit = linkedText?.trim() ? location.key : acceptedDraftVisit;
  const approvalRequestId = new URLSearchParams(location.search).get(
    "approval",
  );
  // Only persisted links need a resolution hint. Creation replaces the URL
  // without query parameters and must retain the draft's running activation.
  const routeAgent =
    reference && reference !== "new"
      ? new URLSearchParams(location.search).get("agent")?.trim() || undefined
      : undefined;
  const route = useConversationRoute(
    externalAgentChange ? undefined : reference,
    selectedAgent,
    routeAgent,
    reference ? undefined : draftVisit,
  );
  const target = route.target;
  const retry = route.retry;
  const owner =
    target?.kind === "chat" ? target.session.agentId : selectedAgent;
  const chatId = target?.kind === "chat" ? target.session.chatId : "";
  const text = route.chat?.meta?.prefill_text;
  const draftKey = chatId ? getDraftStorageKey(owner, chatId) : "";
  const consumedKey = `${PREFILL_CONSUMED_PREFIX}_${draftKey}`;
  const prefill =
    chatId &&
    route.chat?.id === chatId &&
    typeof text === "string" &&
    text.trim() &&
    !localStorage.getItem(consumedKey) &&
    !localStorage.getItem(draftKey)
      ? text
      : undefined;
  const sessions = useSessionListStore((state) => state.sessions);
  const listed =
    owner === selectedAgent && chatId
      ? sessions.find((session) => (session.realId ?? session.id) === chatId)
      : undefined;
  const currentChat = route.chat?.id === chatId ? route.chat : undefined;
  const parentId = currentChat?.parent_chat_id ?? listed?.parentChatId;
  const turnId = currentChat?.fork_turn_id ?? listed?.forkTurnId;
  const parent =
    parentId && owner === selectedAgent
      ? sessions.find((session) => (session.realId ?? session.id) === parentId)
      : undefined;
  const label =
    parentId && turnId
      ? t("chat.forkBoundary", {
          name: parent
            ? parent.name || t("chat.forkParent")
            : t("chat.forkParentUnavailable"),
        })
      : "";
  const forkLabel = (
    <>
      <GitFork size={16} aria-hidden />
      <span>{label}</span>
    </>
  );
  const visit = useRef({ key: location.key, agentId: selectedAgent });
  useLayoutEffect(() => {
    visit.current = { key: location.key, agentId: selectedAgent };
  }, [location.key, selectedAgent]);
  useLayoutEffect(() => {
    if (previousAgent.current === selectedAgent) return;
    previousAgent.current = selectedAgent;
    if (synchronizedAgent.current === selectedAgent) {
      synchronizedAgent.current = undefined;
      return;
    }
    const last = useAgentStore.getState().getLastChatId(selectedAgent);
    navigate(buildChatPath(last ? encodeURIComponent(last) : undefined), {
      replace: true,
    });
  }, [selectedAgent, navigate]);
  useEffect(() => {
    if (externalAgentChange || !chatId) return;
    const store = useAgentStore.getState();
    if (owner !== selectedAgent) {
      synchronizedAgent.current = owner;
      store.setSelectedAgent(owner);
    } else store.setLastChatId(owner, chatId);
  }, [owner, chatId, selectedAgent, externalAgentChange]);
  const removeLinkedText = useCallback(() => {
    const params = new URLSearchParams(location.search);
    params.delete("q");
    navigate(
      {
        pathname: location.pathname,
        search: params.toString(),
        hash: location.hash,
      },
      { replace: true, state: location.state },
    );
  }, [location, navigate]);
  const newChat = useCallback(() => {
    useAgentStore.getState().removeLastChatId(selectedAgent);
    if (reference && reference !== "new") {
      navigate(buildChatPath());
      return;
    }
    // A sidebar reset can precede the editor accepting a deep link.
    if (linkedText !== null) removeLinkedText();
    if (linkedText === null) navigate(buildChatPath(), { replace: true });
    setAcceptedDraftVisit(undefined);
    retry();
  }, [reference, selectedAgent, retry, navigate, linkedText, removeLinkedText]);
  const mounted = useRef(true);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const isCurrent = () =>
    mounted.current &&
    visit.current.key === location.key &&
    visit.current.agentId === selectedAgent;
  const acceptLinkedText = () => {
    if (!isCurrent() || linkedText === null) return;
    setAcceptedDraftVisit(draftVisit);
    removeLinkedText();
  };
  const created = (chat: ChatSpec) => {
    if (!isCurrent() || !route.adoptCreated(chat)) return;
    useAgentStore.getState().setLastChatId(selectedAgent, chat.id);
    window.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
    navigate(buildChatPath(encodeURIComponent(chat.id)), { replace: true });
  };
  const forked = (chat: ChatSpec) => {
    if (!isCurrent()) return;
    window.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
    navigate(buildChatPath(encodeURIComponent(chat.id)));
  };
  const ready = target && !externalAgentChange && owner === selectedAgent;
  const draftStorageVisit =
    typeof location.state?.nextDraftVisit === "string"
      ? location.state.nextDraftVisit
      : location.key;
  const source = useRef<{
    agent: string;
    path: string;
    key: string;
    draftVisit?: string;
  }>();
  useLayoutEffect(() => {
    if (ready && !route.error) {
      source.current = {
        agent: owner,
        path: location.pathname + location.search + location.hash,
        key: location.key,
        draftVisit: target.kind === "new" ? draftStorageVisit : undefined,
      };
    }
  }, [ready, route.error, owner, location, target, draftStorageVisit]);
  const previous = source.current;
  const switching =
    previous &&
    previous.agent === selectedAgent &&
    previous.key !== location.key &&
    reference &&
    reference !== "new";
  const destination = useSessionListStore((state) =>
    switching
      ? state.sessions.find((item) => (item.realId ?? item.id) === reference)
          ?.name
      : undefined,
  );
  const back =
    switching && previous ? (
      <Button
        onClick={() =>
          navigate(previous.path, {
            replace: true,
            state: { nextDraftVisit: previous.draftVisit },
          })
        }
      >
        {t("common.cancel")}
      </Button>
    ) : null;
  const loading = <div role="status">{t("common.loading", "加载中")}</div>;
  const pending = switching ? (
    <div className={styles.routeError}>
      <p role="status">
        {t("chat.openingConversation", { name: destination || reference })}
      </p>
      {back}
    </div>
  ) : (
    loading
  );
  return (
    <ConversationVersionHost
      scope={{ agentId: owner, chatId }}
      defaultVersion={defaultVersion}
      scopeResolved={Boolean(ready && !route.error)}
      retryScope={route.error ? retry : undefined}
    >
      {(version) =>
        version === "legacy" ? (
          <Suspense fallback={loading}>
            <LegacyPage />
          </Suspense>
        ) : (
          <NextRouteContent
            chatId={
              ready && target.kind === "chat"
                ? target.session.chatId
                : undefined
            }
            runtimeSessionId={
              ready && target.kind === "chat"
                ? target.session.runtimeSessionId
                : undefined
            }
            onEmptyLinkedText={
              linkedText !== null && !linkedText.trim()
                ? acceptLinkedText
                : undefined
            }
            onNewChat={newChat}
            approvalUnavailable={Boolean(
              approvalRequestId &&
                route.error instanceof ApiError &&
                [404, 409].includes(route.error.status),
            )}
          >
            {route.error ? (
              <div role="alert" className={styles.routeError}>
                <MessageSquareWarning
                  aria-hidden="true"
                  size={36}
                  strokeWidth={1.5}
                />
                <p>
                  {route.error instanceof ApiError && route.error.status === 404
                    ? t("chat.conversationNotFound", "会话不存在或已被删除")
                    : route.error instanceof ApiError &&
                      route.error.status === 409
                    ? t("chat.routeAmbiguous")
                    : t("chat.sessionLoadFailed")}
                </p>
                <Space wrap align="center">
                  {back}
                  <Button
                    htmlType="button"
                    autoInsertSpace={false}
                    onClick={route.retry}
                  >
                    {t("common.retry")}
                  </Button>
                  <Button
                    htmlType="button"
                    autoInsertSpace={false}
                    onClick={newChat}
                  >
                    {t("chat.newTask")}
                  </Button>
                </Space>
              </div>
            ) : ready &&
              chatId &&
              reference &&
              reference !== "new" &&
              reference !== chatId ? (
              <Navigate
                replace
                state={location.state}
                to={{
                  pathname: buildChatPath(encodeURIComponent(chatId)),
                  search: location.search,
                  hash: location.hash,
                }}
              />
            ) : ready ? (
              <Suspense fallback={loading}>
                <NextPage
                  draftVisit={draftStorageVisit}
                  initialText={
                    target.kind === "new" && linkedText?.trim()
                      ? linkedText
                      : prefill
                  }
                  onInitialTextAccepted={
                    prefill
                      ? () => {
                          if (isCurrent())
                            localStorage.setItem(consumedKey, "1");
                        }
                      : acceptLinkedText
                  }
                  approvals={approvals}
                  approvalRequestId={approvalRequestId}
                  approvalFocusKey={location.key}
                  target={target}
                  title={listed?.name ?? route.chat?.name}
                  forkSource={
                    parentId && turnId
                      ? {
                          turnId,
                          content: (
                            <div className={boundary.boundary} role="separator">
                              {parent ? (
                                <Link
                                  className={boundary.link}
                                  title={label}
                                  to={buildChatPath(
                                    encodeURIComponent(parentId),
                                  )}
                                >
                                  {forkLabel}
                                </Link>
                              ) : (
                                <span
                                  className={boundary.link}
                                  aria-disabled="true"
                                  title={label}
                                >
                                  {forkLabel}
                                </span>
                              )}
                            </div>
                          ),
                        }
                      : undefined
                  }
                  titleControls={
                    <SessionTitle
                      key={JSON.stringify([owner, chatId])}
                      heading
                      sessions={sessions}
                      currentSessionId={chatId}
                      backendId={chatId}
                      fallback={route.chat?.name || t("chat.newChat")}
                      onSelect={(session) => {
                        const id = session.realId ?? session.id;
                        if (id !== chatId && isCurrent())
                          navigate(buildChatPath(encodeURIComponent(id)));
                      }}
                      onRename={async (id, name) => {
                        if (id !== chatId || !isCurrent()) return;
                        await chatApi.updateChat(id, { name });
                        if (
                          !isCurrent() ||
                          useAgentStore.getState().selectedAgent !== owner
                        )
                          return;
                        const list = useSessionListStore.getState();
                        list.syncSessions(
                          list.sessions.map((item) =>
                            (item.realId ?? item.id) === id
                              ? { ...item, name }
                              : item,
                          ),
                        );
                        window.dispatchEvent(
                          new Event(SESSION_LIST_REFRESH_EVENT),
                        );
                      }}
                    />
                  }
                  onCreated={created}
                  onForked={forked}
                />
              </Suspense>
            ) : (
              pending
            )}
          </NextRouteContent>
        )
      }
    </ConversationVersionHost>
  );
}
