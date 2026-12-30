import { createPortal } from "react-dom";
import { ArrowLeftRight } from "lucide-react";
import {
  ConversationSwitchObserver,
  ConversationVersionReady,
  ConversationVersionStateContext,
  ConversationVersionSlot,
  type ConversationVersionRegistration,
} from "./useConversationVersionState";
import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Button } from "antd";
import { useOsModal } from "../../os/useOsModal";
import { useTranslation } from "react-i18next";
import { chatApi } from "../../api/modules/chat";
import {
  conversationActivity,
  type ConversationScope,
  type SwitchPermit,
} from "./activityGate";
import {
  prepareVersionSwitch,
  type LocalSwitchState,
} from "./prepareVersionSwitch";
import { ConversationPageBoundary } from "./ConversationPageBoundary";
import styles from "./ConversationVersionHost.module.less";
import {
  bindConversationVersion,
  conversationVersionKey,
  readConversationVersion,
  type ConversationVersion,
} from "./versionChoice";

export type { ConversationVersion } from "./versionChoice";
const switchReasons = {
  composing: "请先完成输入法选词，再切换对话版本。",
  running: "执行中不能切换对话版本。",
  "unresolved-submission": "执行结果尚未确认，请先核对或恢复连接。",
  uploading: "附件上传中，暂时不能切换。",
  recording: "请先结束录音。",
  "editing-attachment": "请先结束附件编辑。",
  "session-transition": "会话尚未就绪，请稍后重试。",
  busy: "本地操作尚未结束，请稍后重试。",
  "status-unavailable": "无法确认后端空闲，请稍后重试。",
  "content-changed": "待确认内容已变化，请重新确认切换。",
};
const scopeKey = (scope: ConversationScope) =>
  JSON.stringify([scope.agentId, scope.chatId]);
function VersionPage({ render }: { render(): ReactNode }) {
  return render();
}

export function ConversationVersionHost({
  scope,
  defaultVersion = "next",
  scopeResolved = true,
  retryScope,
  children,
  readStatus = async (owner, signal) =>
    (
      await chatApi.getChatStatus(owner.chatId, {
        agentId: owner.agentId,
        signal,
      })
    ).status,
  confirmDiscard,
}: {
  scope: ConversationScope;
  defaultVersion?: ConversationVersion;
  scopeResolved?: boolean;
  retryScope?: () => void;
  children: (version: ConversationVersion) => ReactNode;
  readStatus?: (
    scope: ConversationScope,
    signal: AbortSignal,
  ) => Promise<"idle" | "running">;
  confirmDiscard?: (signal: AbortSignal) => Promise<boolean>;
}) {
  const { t } = useTranslation();
  const modal = useOsModal();
  const [version, setVersion] = useState(() =>
    readConversationVersion(defaultVersion),
  );
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const switchTrigger = useRef<HTMLButtonElement>(null);
  const compactTrigger = useRef<HTMLButtonElement | null>(null);
  const bindSlot = useCallback(
    (node: HTMLDivElement | null, fallback?: HTMLButtonElement | null) => {
      compactTrigger.current = node ? fallback ?? null : null;
      setSlot(node);
    },
    [],
  );
  const [notSaved, setNotSaved] = useState(false);
  const awaitingReady = useRef<string>();
  const registered = useRef<string>();
  const failure = useRef<HTMLDivElement>(null);
  const [checkMode, setCheckMode] = useState<"switch" | "abandon">();
  const checking = checkMode !== undefined;
  const [warning, setBlocker] = useState<
    keyof typeof switchReasons | "local-running"
  >();
  const blocker = warning === "local-running" ? "running" : warning;
  const [showAbandon, setShowAbandon] = useState(false);
  const observeRunning = useCallback((local: LocalSwitchState) => {
    if (local.blocker !== "running") setBlocker(undefined);
  }, []);
  const observeAbandonment = useCallback((local: LocalSwitchState) => {
    if (local.blocker === "unresolved-submission" && local.canAbandonTracking)
      return;
    setShowAbandon(false);
    setBlocker(undefined);
    // History may settle while the dialog or the final idle check is open.
    const check = pending.current;
    if (check?.abandon && !check.committing) check.controller.abort();
  }, []);
  const [commit, setCommit] = useState<{
    version: ConversationVersion;
    permit: SwitchPermit;
  }>();
  const entry = useRef<{ key: string; read: () => LocalSwitchState }>();
  const pending = useRef<{
    controller: AbortController;
    abandon: boolean;
    committing: boolean;
  }>();
  const identity = scopeKey(scope);
  const current = useRef({ identity, version, scopeResolved });
  useLayoutEffect(() => {
    current.current = { identity, version, scopeResolved };
  }, [identity, version, scopeResolved]);
  useLayoutEffect(
    () => bindConversationVersion(() => current.current.version),
    [],
  );
  useLayoutEffect(() => {
    awaitingReady.current = undefined;
    setBlocker(undefined);
    setShowAbandon(false);
    setCheckMode(undefined);
    return () => {
      pending.current?.controller.abort();
      pending.current = undefined;
    };
  }, [identity, scopeResolved]);
  const register = useCallback<ConversationVersionRegistration>(
    (owner, read) => {
      const next = { key: scopeKey(owner), read };
      entry.current = next;
      registered.current = next.key;
      return () => {
        if (entry.current !== next) return;
        entry.current = undefined;
        // The same chat or draft key can mount a different page instance.
        // Only an accepted switch must keep its freeze through unmount.
        const check = pending.current;
        if (check && !check.committing) check.controller.abort();
      };
    },
    [],
  );
  const reportReady = useCallback((owner: ConversationScope) => {
    const key = scopeKey(owner);
    if (
      awaitingReady.current !== key ||
      current.current.identity !== key ||
      entry.current?.key !== key ||
      failure.current
    )
      return;
    awaitingReady.current = undefined;
    try {
      localStorage.setItem(conversationVersionKey, current.current.version);
      setNotSaved(false);
    } catch {
      setNotSaved(true);
    }
  }, []);
  useLayoutEffect(() => {
    if (!commit) return;
    // This commit renders no page: the outgoing page has already unmounted.
    const valid = commit.permit.isCurrent();
    commit.permit.release();
    pending.current?.controller.abort();
    pending.current = undefined;
    if (valid) {
      registered.current = undefined;
      awaitingReady.current = current.current.identity;
      setVersion(commit.version);
    }
    setCommit(undefined);
    setCheckMode(undefined);
  }, [commit]);
  const confirm = (signal: AbortSignal, abandon = false) => {
    if (!abandon && confirmDiscard) return confirmDiscard(signal);
    return new Promise<boolean>((resolve) => {
      if (signal.aborted) {
        resolve(false);
        return;
      }
      const owner = entry.current;
      const finish = (accepted: boolean) => {
        signal.removeEventListener("abort", cancel);
        dialog.destroy();
        resolve(accepted);
      };
      const cancel = () => finish(false);
      // The hook dialog may still own focus in afterClose. Wait until
      // React detaches its title before trying to focus the original page.
      const bindTitle = (node: HTMLSpanElement | null) => {
        if (node) return;
        // Confirming a discard still leaves a fallible idle check.
        // Restore only within this visit and never over a later check.
        requestAnimationFrame(() => {
          if (
            !owner ||
            entry.current !== owner ||
            (pending.current &&
              (pending.current.controller.signal !== signal ||
                pending.current.committing)) ||
            document.activeElement !== document.body
          )
            return;
          switchTrigger.current?.focus({ preventScroll: true });
          if (document.activeElement === document.body)
            compactTrigger.current?.focus({ preventScroll: true });
        });
      };
      const dialog = modal.confirm({
        // Keep the discard and cancel targets stationary from the first frame.
        transitionName: "",
        maskTransitionName: "",
        focusTriggerAfterClose: false,
        autoFocusButton: "cancel",
        title: (
          <span ref={bindTitle}>
            {t("chat.versionDiscardTitle", "切换对话版本？")}
          </span>
        ),
        content: [
          abandon
            ? t(
                "chat.versionAbandonDescription",
                "执行结果仍无法确认。切换只会放弃当前页面的本地跟踪，不会停止后端、撤销或重发请求。本次提交记录、未发送草稿和附件均不会交接；原版附件是否已移除可能无法确认。确定继续切换？",
              )
            : entry.current?.read().possibleAttachments
            ? t(
                "chat.versionDiscardPossibleAttachments",
                "原版无法确认附件是否已移除。切换将丢弃当前未发送内容，草稿和附件不会交接；即使附件已删除，本次仍需确认。",
              )
            : entry.current?.read().hasUnsentContent
            ? t(
                "chat.versionDiscardDescription",
                "未发送内容将被丢弃，两个版本不会交接草稿或附件。",
              )
            : undefined,
          entry.current?.read().hasUnsavedFiles
            ? t(
                "chat.versionUnsavedFiles",
                "工作区有未保存或待确认的文件编辑。这些内容不会交接，只保留在当前版本的内存中；刷新页面可能丢失。切换不会保存或删除文件。",
              )
            : undefined,
        ]
          .filter(Boolean)
          .join("\n\n"),
        okText: t("common.confirm", "确认"),
        cancelText: t("common.cancel", "取消"),
        onOk: () => finish(true),
        onCancel: cancel,
      });
      signal.addEventListener("abort", cancel, { once: true });
    });
  };
  const switchVersion = async (abandon = false) => {
    if (pending.current || commit) return;
    // An unresolved deep link and a new draft can share the empty chat key.
    if (!scopeResolved) {
      setBlocker("session-transition");
      return;
    }
    const controller = new AbortController();
    const check = { controller, abandon, committing: false };
    pending.current = check;
    const outgoing = version;
    const target = outgoing === "next" ? "legacy" : "next";
    setCheckMode(abandon ? "abandon" : "switch");
    setBlocker(undefined);
    setShowAbandon(false);
    const outgoingEntry = entry.current;
    const outgoingFailure = failure.current;
    // Only an initial render failure has no previous page activity to inspect.
    const unmountedTarget = outgoingFailure && registered.current !== identity;
    let lastLocal: LocalSwitchState | undefined;
    let result = await prepareVersionSwitch({
      gate: conversationActivity,
      scope,
      signal: controller.signal,
      isCurrent: () =>
        (check.committing ||
          (entry.current === outgoingEntry &&
            failure.current === outgoingFailure)) &&
        current.current.scopeResolved &&
        current.current.identity === identity &&
        current.current.version === outgoing,
      readLocal: () => {
        lastLocal =
          entry.current?.key === identity
            ? entry.current.read()
            : unmountedTarget
            ? { hasUnsentContent: false, contentRevision: 0 }
            : {
                blocker: "session-transition",
                hasUnsentContent: false,
                contentRevision: 0,
              };
        return lastLocal;
      },
      readStatus,
      confirmDiscard: confirm,
      confirmAbandon: abandon ? (signal) => confirm(signal, true) : undefined,
    });
    if (pending.current !== check || controller.signal.aborted) {
      if (pending.current === check) {
        pending.current = undefined;
        setCheckMode(undefined);
      }
      if (result.status === "ready") result.permit.release();
      return;
    }
    if (result.status === "ready") {
      const interruption = result.recheck();
      if (!interruption) {
        // The accepted commit deliberately unregisters the outgoing page.
        check.committing = true;
        setCommit({ version: target, permit: result.permit });
        return;
      }
      result.permit.release();
      if (pending.current !== check) return;
      result = interruption;
    }
    pending.current = undefined;
    controller.abort();
    setCheckMode(undefined);
    if (result.status === "blocked") {
      setShowAbandon(
        result.reason === "unresolved-submission" &&
          Boolean(scope.chatId && entry.current?.read().canAbandonTracking),
      );
      // A server refusal can outlive the local stream. Only retire a
      // warning when the page itself reported the running state.
      setBlocker(
        result.reason === "running" && lastLocal?.blocker === "running"
          ? "local-running"
          : result.reason,
      );
    }
  };
  const inline = version === "next" && slot;
  const switchLabel =
    version === "next"
      ? t("chat.switchLegacy", "切回原版")
      : t("chat.switchNext", "使用新版");
  const switchButton = (
    <Button
      ref={switchTrigger}
      type={inline ? "text" : "default"}
      size={inline ? "middle" : "small"}
      icon={
        inline ? <ArrowLeftRight size={16} aria-hidden="true" /> : undefined
      }
      title={
        inline
          ? t("chat.versionNext", "新版对话") + " · " + switchLabel
          : switchLabel
      }
      aria-label={switchLabel}
      aria-disabled={checking || undefined}
      aria-busy={checking}
      className={styles.switchButton}
      onClick={() => void switchVersion()}
    >
      {!inline && switchLabel}
    </Button>
  );
  return (
    <section
      className={styles.host}
      aria-label={t("chat.versionHost", "对话页面")}
    >
      {modal.holder}
      <div className={styles.toolbar}>
        {inline ? (
          createPortal(switchButton, inline)
        ) : (
          <>
            <span>
              {version === "next"
                ? t("chat.versionNext", "新版对话")
                : t("chat.versionLegacy", "原版对话")}
            </span>
            {switchButton}
          </>
        )}
        {notSaved && <span role="status">{t("chat.versionNotSaved")}</span>}
        {blocker && (
          <span role="alert">
            {t(`chat.versionSwitch.${blocker}`, switchReasons[blocker])}
          </span>
        )}
        {/* Legacy resolves its own route and can remain usable when the host
            lookup fails. Next already provides its own route retry. */}
        {version === "legacy" &&
          blocker === "session-transition" &&
          !scopeResolved &&
          retryScope && (
            <Button
              size="small"
              autoInsertSpace={false}
              onClick={() => {
                switchTrigger.current?.focus({ preventScroll: true });
                retryScope();
              }}
            >
              {t("common.retry")}
            </Button>
          )}
        {showAbandon && (
          <Button
            className={styles.abandon}
            size="small"
            disabled={checking}
            onClick={({ currentTarget }) => {
              // This secondary action disappears during the first idle check.
              if (currentTarget === document.activeElement) {
                switchTrigger.current?.focus({ preventScroll: true });
                if (currentTarget === document.activeElement)
                  compactTrigger.current?.focus({ preventScroll: true });
              }
              void switchVersion(true);
            }}
          >
            {t("chat.versionAbandon", "核对空闲并放弃本地跟踪后切换")}
          </Button>
        )}
      </div>
      <ConversationVersionStateContext.Provider value={register}>
        <ConversationVersionSlot.Provider value={bindSlot}>
          <div className={styles.content}>
            {commit ? (
              <div role="status">{t("common.loading", "加载中")}</div>
            ) : (
              <ConversationVersionReady.Provider value={reportReady}>
                <ConversationPageBoundary
                  key={version}
                  identity={identity}
                  fallback={(retry) => (
                    <div ref={failure} className={styles.failure} role="alert">
                      <span>{t("chat.versionMountFailed")}</span>
                      <Button
                        autoInsertSpace={false}
                        disabled={checking}
                        onClick={() => {
                          setBlocker(undefined);
                          setShowAbandon(false);
                          retry();
                        }}
                      >
                        {t("common.retry")}
                      </Button>
                    </div>
                  )}
                >
                  <ConversationSwitchObserver.Provider
                    value={
                      showAbandon || checkMode === "abandon"
                        ? observeAbandonment
                        : warning === "local-running"
                        ? observeRunning
                        : null
                    }
                  >
                    <VersionPage render={() => children(version)} />
                  </ConversationSwitchObserver.Provider>
                </ConversationPageBoundary>
              </ConversationVersionReady.Provider>
            )}
          </div>
        </ConversationVersionSlot.Provider>
      </ConversationVersionStateContext.Provider>
    </section>
  );
}
