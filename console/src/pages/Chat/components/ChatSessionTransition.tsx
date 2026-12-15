import {
  useLayoutEffect,
  useRef,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Button } from "antd";
import { useTranslation } from "react-i18next";
import { ApiError } from "../../../api/request";
import type { createSdkSessionAdapter } from "../sdkSessionAdapter";
import styles from "./ChatSessionTransition.module.less";
import { useSessionSwitchStore } from "../../../stores/sessionSwitchStore";
import ChatRouteNotFoundState from "./ChatRouteNotFoundState";

function handleNewChat() {
  window.dispatchEvent(new CustomEvent("qwenpaw:sidebar-new-chat"));
}

type Props = {
  adapter: ReturnType<typeof createSdkSessionAdapter>;
  sessionId?: string;
  pending?: boolean;
  error?: unknown;
  onRetry?: () => void;
  children: ReactNode;
};

function useSessionReady({ adapter, sessionId, pending, error }: Props) {
  useSyncExternalStore(adapter.subscribe, adapter.getSnapshot);
  return !pending && !error && adapter.isReady(sessionId);
}

/** 保持 SDK 挂载，加载期间锁定旧内容，失效会话展示独立空状态。 */
export function ChatSessionTransition(props: Props) {
  const intent = useSessionSwitchStore((state) => state.intent);
  const sessionReady = useSessionReady(props);
  const ready = !intent && sessionReady;
  const failed =
    intent?.phase !== "preloading" &&
    (!!props.error || props.adapter.hasFailed(props.sessionId));
  const { t } = useTranslation();
  const routeNotFound =
    props.error instanceof ApiError && props.error.status === 404;
  const unavailable = !ready && failed && routeNotFound;
  const errorKey =
    props.error instanceof ApiError && props.error.status === 409
      ? "chat.routeAmbiguous"
      : "chat.historyLoadFailed";
  const surface = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (surface.current) surface.current.inert = !ready;
  }, [ready]);
  return (
    <div className={styles.container} aria-busy={!ready && !failed}>
      <div
        ref={surface}
        className={`${styles.surface} ${unavailable ? styles.unavailable : ""}`}
        aria-hidden={unavailable || undefined}
      >
        {props.children}
      </div>
      {unavailable ? (
        <div className={styles.notFound} role="alert">
          <ChatRouteNotFoundState onNewChat={handleNewChat} />
        </div>
      ) : !ready ? (
        <div
          className={`${styles.status} ${failed ? styles.error : ""}`}
          role={failed ? "alert" : "status"}
        >
          <span>
            {failed
              ? t(errorKey)
              : intent
              ? t("chat.openingConversation", { name: intent.targetName })
              : t("common.loading")}
          </span>
          {failed && props.onRetry && (
            <Button size="small" type="default" onClick={props.onRetry}>
              {t("common.retry")}
            </Button>
          )}
        </div>
      ) : null}
    </div>
  );
}

/** An empty message list during hydration is not a new conversation. */
export function ReadyChatWelcome(props: Props) {
  return useSessionReady(props) ? props.children : null;
}
