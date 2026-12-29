import { isActionCurrent } from "./plugins/actionOverride";
import { useChatListSnapshot } from "../../../plugins/registry/useChatExtensions";
import { Check, Copy, Ellipsis, GitFork, X } from "lucide-react";
import { conversationMessageTime } from "../domain/messageTime";
import { ConversationRequestCards } from "./plugins/ConversationRequestCards";
import type { WelcomeRenderProps } from "../../../plugins/registry/types";
import {
  ConversationToolControls,
  ConversationToolRenderer,
} from "./plugins/ConversationToolRenderer";
import { ToolFilePreviewContext } from "../../../components/Chat/ToolCards/shared/ToolDetailContext";
import { ToolCallControlContext } from "../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { Button } from "antd";
import { SelectableAnswer } from "./SelectableAnswer";
import { MessageContent } from "./MessageContent";
import {
  ConversationMessagePlugins,
  ConversationActionSlot,
  ConversationPluginActions,
} from "./plugins/ConversationMessagePlugins";
import {
  canCopyConversationRow,
  conversationCopyText,
} from "../domain/copyText";
import { useConversationRows } from "../hooks/useConversationRows";
import type { ConversationRow } from "../domain/conversationRows";
import {
  Fragment,
  type ReactNode,
  memo,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  type TurnOutcome,
  type ExecutionStatus,
  projectTurnOutcomes,
  projectTurnStatuses,
  projectEndedRecordKeys,
  normalizeTurnStatus,
} from "../domain/turnOutcomes";
import { useTranslation } from "react-i18next";
import { watchPendingCopy } from "../../../utils/pendingCopy";
import { copyText } from "../../../utils/clipboard";
import type { ExecutionTiming } from "../domain/timing";
import { executionTurnTimingKey } from "../domain/executionRecord";
import type { HistoryRecord } from "../domain/history";
import { ExecutionViewer, type ExecutionViewerProps } from "./ExecutionViewer";
import styles from "./ConversationTimeline.module.less";

type MessageOperation = "copy" | "checkFork" | "fork";
type CopyErrorKey =
  | "chat.copyIncomplete"
  | "chat.copyHistoryFailed"
  | "chat.copyEmpty"
  | "conversationViewer.copyFailed";

function MessageActions({
  row,
  allowBuiltinActions,
  onFork,
  checkFork,
  loadCopyText,
  timestamp,
}: {
  allowBuiltinActions: boolean;
  timestamp?: string;
  row: ConversationRow;
  loadCopyText?: (row: ConversationRow, signal: AbortSignal) => Promise<string>;
  onFork?: (row: ConversationRow) => Promise<void>;
  checkFork?: (row: ConversationRow, signal: AbortSignal) => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const lists = useChatListSnapshot();
  const date = timestamp ? new Date(timestamp) : undefined;
  const [expanded, setExpanded] = useState(false);
  const actionId = useId();
  const actionRoot = useRef<HTMLDivElement>(null);
  const actionButtons = useRef<HTMLDivElement>(null);
  const moreButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!expanded) return;
    let pressingMessage = false;
    const endPress = () => {
      pressingMessage = false;
    };
    const dismiss = (event: Event) => {
      // The clipboard helper temporarily borrows focus for DOM selection.
      if (
        event.type === "focusin" &&
        event.target instanceof HTMLTextAreaElement &&
        event.target.hasAttribute("data-clipboard-fallback")
      )
        return;
      // Collapsing a wrapped toolbar before click moves the next control
      // away from the pointer. Keyboard focus still dismisses immediately.
      if (event.type === "pointerdown") {
        pressingMessage =
          event.target instanceof Element &&
          !!event.target.closest("[data-conversation-anchor]");
      } else if (event.type === "click") {
        endPress();
      }
      if (pressingMessage) return;
      if (
        event.target instanceof Node &&
        !actionRoot.current?.contains(event.target)
      )
        setExpanded(false);
    };
    // The touch trigger disappears when the pointer layout takes over.
    const touch = window.matchMedia("(hover: none), (any-pointer: coarse)");
    const reset = () => setExpanded(false);
    // A plugin can return null without changing the registry or rerendering this row.
    const buttons = actionButtons.current;
    const observer = new MutationObserver(() => {
      if (buttons?.matches(":empty")) reset();
    });
    if (buttons) observer.observe(buttons, { childList: true });
    touch.addEventListener("change", reset);
    document.addEventListener("pointerdown", dismiss, true);
    document.addEventListener("pointercancel", endPress, true);
    document.addEventListener("keydown", endPress, true);
    document.addEventListener("click", dismiss, true);
    document.addEventListener("focusin", dismiss);
    return () => {
      observer.disconnect();
      touch.removeEventListener("change", reset);
      document.removeEventListener("pointerdown", dismiss, true);
      document.removeEventListener("pointercancel", endPress, true);
      document.removeEventListener("keydown", endPress, true);
      document.removeEventListener("click", dismiss, true);
      document.removeEventListener("focusin", dismiss);
    };
  }, [expanded]);
  const [error, setError] = useState<
    | { source: "copy"; key: CopyErrorKey }
    | { source: "checkFork" | "fork"; message: string; uncertainFork: boolean }
  >();
  const [confirming, setConfirming] = useState<ConversationRow>();
  const [pending, setPending] = useState(false);
  const forkButton = useRef<HTMLButtonElement | null>(null);
  const busy = useRef<{
    source: MessageOperation;
    controller: AbortController;
  }>();
  // Overrides can remove a trigger without removing its message. Only reads
  // are revocable. Keep tracking a confirmed fork even if its trigger goes away.
  const revokeRead = useCallback((source: "copy" | "checkFork") => {
    if (busy.current?.source === source) {
      busy.current.controller.abort();
      busy.current = undefined;
      setPending(false);
    }
    setError((current) => (current?.source === source ? undefined : current));
  }, []);
  const bindForkButton = useCallback(
    (button: HTMLButtonElement | null) => {
      forkButton.current = button;
      if (!button) {
        revokeRead("checkFork");
        setConfirming(undefined);
      }
    },
    [revokeRead],
  );
  const cancelButton = useRef<HTMLButtonElement>(null);
  const confirmationRoot = useRef<HTMLDivElement>(null);
  const hadConfirmation = useRef(false);
  useEffect(() => {
    if (pending) return;
    // A delayed check or write may finish after focus moved to the composer.
    const active = document.activeElement;
    const ownsFocus =
      active === document.body ||
      actionRoot.current?.contains(active) ||
      confirmationRoot.current?.contains(active);
    if (confirming) {
      hadConfirmation.current = true;
      if (!ownsFocus) return;
      const cancel = cancelButton.current;
      cancel?.focus();
      // The viewport can restore its reading anchor after the dialog wraps.
      const frame = requestAnimationFrame(() => {
        if (cancel && document.activeElement === cancel)
          cancel.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      });
      return () => cancelAnimationFrame(frame);
    } else if (hadConfirmation.current) {
      hadConfirmation.current = false;
      if (!ownsFocus) return;
      const trigger = moreButton.current?.getClientRects().length
        ? moreButton.current
        : forkButton.current;
      trigger?.focus();
    }
  }, [confirming, pending]);
  // A stable row key can outlive the text copied during streaming.
  const [snapshot, setSnapshot] = useState<{
    partial: boolean;
    text: string;
  }>();
  const copied =
    snapshot !== undefined &&
    snapshot.partial === row.partial &&
    snapshot.text === conversationCopyText(row);
  if (snapshot && !copied) setSnapshot(undefined);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  const copyButton = useRef<HTMLButtonElement | null>(null);
  const bindCopyButton = useCallback(
    (button: HTMLButtonElement | null) => {
      copyButton.current = button;
      if (button) return;
      revokeRead("copy");
      clearTimeout(copyTimer.current);
      setSnapshot(undefined);
    },
    [revokeRead],
  );
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearTimeout(copyTimer.current);
    };
  }, []);
  const act = async (
    source: MessageOperation,
    action: (signal: AbortSignal) => Promise<void | CopyErrorKey>,
  ) => {
    // Native disabled drops keyboard focus during clipboard and fork checks.
    if (
      pending ||
      busy.current ||
      !isActionCurrent(lists, row.kind, {
        builtin: source === "copy" ? "copy" : "fork",
      })
    )
      return;
    const controller = new AbortController();
    busy.current = { source, controller };
    clearTimeout(copyTimer.current);
    setSnapshot(undefined);
    setPending(true);
    setError(undefined);
    try {
      const key = await action(controller.signal);
      if (key && mounted.current && !controller.signal.aborted)
        setError({ source: "copy", key });
    } catch (cause) {
      if (mounted.current && !controller.signal.aborted) {
        if (source === "copy") {
          setError({ source, key: "conversationViewer.copyFailed" });
          return;
        }
        const uncertainFork = Boolean(
          cause &&
            typeof cause === "object" &&
            "code" in cause &&
            cause.code === "fork_result_unknown",
        );
        if (uncertainFork) setConfirming(undefined);
        setError({
          source,
          message: cause instanceof Error ? cause.message : String(cause),
          uncertainFork,
        });
      }
    } finally {
      if (busy.current?.controller === controller) {
        busy.current = undefined;
        if (mounted.current) setPending(false);
      }
    }
  };
  const forkError = error && error.source !== "copy" && (
    <div role="alert" className={styles.actionError}>
      {error.uncertainFork ? t("chat.forkResultUnknown") : error.message}
    </div>
  );
  const cancelFork = () => {
    if (pending) return;
    setConfirming(undefined);
    if (error?.source === "fork" && !error.uncertainFork) setError(undefined);
  };
  const copyAction = allowBuiltinActions && (
    <ConversationActionSlot row={row} target={{ builtin: "copy" }}>
      {canCopyConversationRow(row) && (
        <Button
          key={row.turnId}
          ref={bindCopyButton}
          className={styles.messageAction}
          type="text"
          icon={
            copied ? (
              <Check className={styles.copied} size={15} aria-hidden="true" />
            ) : (
              <Copy size={15} aria-hidden="true" />
            )
          }
          title={copied ? t("common.copied") : t("common.copy", "复制")}
          aria-label={t("common.copy", "复制")}
          autoInsertSpace={false}
          size="small"
          htmlType="button"
          aria-disabled={pending || undefined}
          onClick={() =>
            void act("copy", async (signal) => {
              let text: string;
              if (row.partial) {
                if (!loadCopyText) return "chat.copyIncomplete";
                const release = watchPendingCopy(() => revokeRead("copy"));
                signal.addEventListener("abort", release, { once: true });
                try {
                  text = await loadCopyText(row, signal);
                } catch {
                  if (signal.aborted) return;
                  return "chat.copyHistoryFailed";
                } finally {
                  signal.removeEventListener("abort", release);
                  release();
                }
              } else {
                text = conversationCopyText(row);
              }
              if (!mounted.current || signal.aborted) return;
              if (!text.trim()) return "chat.copyEmpty";
              await copyText(text, {
                signal,
                onSuperseded: () => revokeRead("copy"),
              });
              if (!mounted.current || signal.aborted) return;
              // For partial history the clipboard contains more than the visible row.
              setSnapshot({
                partial: row.partial,
                text: row.partial ? conversationCopyText(row) : text,
              });
              copyTimer.current = setTimeout(
                () => setSnapshot(undefined),
                1800,
              );
            })
          }
        />
      )}
    </ConversationActionSlot>
  );
  const buttons = (
    <>
      {copyAction}
      <ConversationPluginActions row={row} />
      {allowBuiltinActions &&
        onFork &&
        row.kind === "response" &&
        row.turnId && (
          // Paging can retain this row's anchor while changing its turn.
          // Rebind only the fork trigger so its old preflight is revoked.
          <ConversationActionSlot
            key={row.turnId}
            row={row}
            target={{ builtin: "fork" }}
          >
            <Button
              className={styles.messageAction}
              type="text"
              icon={<GitFork size={15} aria-hidden="true" />}
              title={t("chat.fork", "分叉")}
              aria-label={t("chat.fork", "分叉")}
              ref={bindForkButton}
              autoInsertSpace={false}
              size="small"
              htmlType="button"
              aria-disabled={pending || undefined}
              onClick={() =>
                void act("checkFork", async (signal) => {
                  await checkFork?.(row, signal);
                  if (mounted.current && !signal.aborted) {
                    setExpanded(false);
                    setConfirming(row);
                  }
                })
              }
            />
          </ConversationActionSlot>
        )}
    </>
  );
  return (
    <>
      <div ref={actionRoot} className={styles.meta}>
        {date && (
          <time
            className={styles.timestamp}
            dateTime={timestamp}
            title={date.toLocaleString(i18n.language)}
            aria-label={date.toLocaleString(i18n.language)}
          >
            {date.toLocaleTimeString(i18n.language, {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
            })}
          </time>
        )}
        <div
          className={styles.hoverActions}
          data-active={
            expanded ||
            copied ||
            pending ||
            Boolean(confirming) ||
            Boolean(error)
          }
          onKeyDown={(event) => {
            if (event.key !== "Escape" || !expanded) return;
            event.stopPropagation();
            setExpanded(false);
            moreButton.current?.focus();
          }}
        >
          <button
            ref={moreButton}
            type="button"
            className={styles.moreActions}
            aria-label={t("chat.messageActions", "消息操作")}
            title={t("chat.messageActions", "消息操作")}
            aria-expanded={expanded}
            aria-controls={actionId}
            onClick={() => setExpanded((value) => !value)}
          >
            <Ellipsis size={18} aria-hidden="true" />
          </button>
          <div
            ref={actionButtons}
            id={actionId}
            className={styles.actionButtons}
            data-expanded={expanded}
          >
            {buttons}
          </div>
        </div>
      </div>
      {copied && (
        <span role="status" className={styles.announcement}>
          {t("common.copied")}
        </span>
      )}
      {confirming && onFork && (
        <div
          ref={confirmationRoot}
          className={styles.forkConfirmation}
          role="dialog"
          aria-describedby={actionId + "-description"}
          aria-label={t("chat.forkTitle", "分叉会话")}
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            cancelFork();
          }}
        >
          <div>
            <strong>{t("chat.forkTitle")}</strong>
            <p id={actionId + "-description"}>
              {t("chat.forkDescription", "从此回复创建独立会话？")}
            </p>
            {forkError}
          </div>
          <div className={styles.forkButtons}>
            <Button
              type="primary"
              autoInsertSpace={false}
              size="small"
              htmlType="button"
              aria-disabled={pending || undefined}
              aria-busy={pending}
              onClick={() =>
                void act("fork", async () => {
                  await onFork(confirming);
                  if (mounted.current) setConfirming(undefined);
                })
              }
            >
              {t("common.confirm", "确认")}
            </Button>
            <Button
              ref={cancelButton}
              autoInsertSpace={false}
              size="small"
              htmlType="button"
              disabled={pending}
              onClick={cancelFork}
            >
              {t("common.cancel", "取消")}
            </Button>
          </div>
        </div>
      )}
      {error?.source === "copy" ? (
        <div role="alert" className={styles.copyError}>
          <span>{t(error.key)}</span>
          <Button
            type="text"
            htmlType="button"
            aria-label={t("common.close")}
            title={t("common.close")}
            icon={<X size={16} aria-hidden="true" />}
            onClick={() => {
              setError(undefined);
              const trigger = moreButton.current?.getClientRects().length
                ? moreButton.current
                : copyButton.current;
              trigger?.focus({ preventScroll: true });
            }}
          />
        </div>
      ) : (
        !confirming && forkError
      )}
    </>
  );
}

/** Interactive actions belong to main chat, outside the read-only viewer. */
export function ConversationTimeline({
  onPreviewToolFile,
  onOpenFile,
  records,
  onFork,
  checkFork,
  forkCapabilities,
  forkSource,
  onSubmit,
  loadCopyText,
  timingByMessage,
  timingByTurn,
  statusByTurn,
  endedRecordKeys,
  historyHasNewer = false,
  completedAtByRecord,
}: {
  completedAtByRecord?: Readonly<Record<string, string>>;
  historyHasNewer?: boolean;
  endedRecordKeys?: ReadonlySet<string>;
  timingByMessage?: ExecutionViewerProps["timingByMessage"];
  timingByTurn?: ExecutionViewerProps["timingByTurn"];
  statusByTurn?: Readonly<Record<string, ExecutionStatus>>;
  records: readonly HistoryRecord[];
  forkCapabilities?: Readonly<Record<string, boolean>>;
  forkSource?: { turnId: string; content: ReactNode };
  onSubmit?: WelcomeRenderProps["onSubmit"];
  loadCopyText?: (row: ConversationRow, signal: AbortSignal) => Promise<string>;
  onOpenFile?: ExecutionViewerProps["onOpenFile"];
  onPreviewToolFile?: ExecutionViewerProps["onPreviewToolFile"];
  onFork?: (row: ConversationRow) => Promise<void>;
  checkFork?: (row: ConversationRow, signal: AbortSignal) => Promise<void>;
}) {
  const rows = useConversationRows(records, historyHasNewer);
  const turnOutcomes = useMemo(() => projectTurnOutcomes(records), [records]);
  const historicalEnded = useMemo(
    () => projectEndedRecordKeys(records),
    [records],
  );
  const historicalStatuses = useMemo(
    () => projectTurnStatuses(records),
    [records],
  );
  return (
    <div className={styles.timeline}>
      {rows.map((row, index) => {
        const turnKey =
          row.turnId &&
          executionTurnTimingKey(row.records[0].scope, row.turnId);
        const historicalStatus = turnKey
          ? historicalStatuses.get(turnKey)
          : undefined;
        const liveStatus =
          turnKey && !historyHasNewer ? statusByTurn?.[turnKey] : undefined;
        const turnStatus =
          liveStatus === "unknown" && historicalStatus !== "running"
            ? historicalStatus ?? liveStatus
            : liveStatus ?? historicalStatus;
        return (
          <Fragment key={row.key}>
            <TimelineRow
              row={row}
              isLast={index === rows.length - 1}
              timestamp={conversationMessageTime(row, completedAtByRecord)}
              onSubmit={onSubmit}
              onPreviewToolFile={onPreviewToolFile}
              onOpenFile={onOpenFile}
              onFork={
                row.turnId && forkCapabilities?.[row.turnId] === false
                  ? undefined
                  : onFork
              }
              checkFork={checkFork}
              loadCopyText={loadCopyText}
              historyHasNewer={historyHasNewer}
              turnTiming={turnKey ? timingByTurn?.[turnKey] : undefined}
              turnStatus={turnStatus}
              steps={row.records.map(({ key }) => ({
                ended: historicalEnded.has(key) || !!endedRecordKeys?.has(key),
                outcome: turnOutcomes.get(key),
                timing: timingByMessage?.[key],
              }))}
            />
            {forkSource &&
              !row.partial &&
              row.kind === "response" &&
              row.turnId === forkSource.turnId &&
              rows[index + 1]?.turnId !== row.turnId &&
              forkSource.content}
          </Fragment>
        );
      })}
    </div>
  );
}

type RowProps = Omit<
  Parameters<typeof ConversationTimeline>[0],
  | "records"
  | "completedAtByRecord"
  | "forkCapabilities"
  | "forkSource"
  | "endedRecordKeys"
  | "timingByMessage"
  | "timingByTurn"
  | "statusByTurn"
> & {
  row: ConversationRow;
  isLast: boolean;
  timestamp?: string;
  turnTiming?: ExecutionTiming;
  turnStatus?: ExecutionStatus;
  steps: readonly {
    ended: boolean;
    outcome?: TurnOutcome;
    timing?: ExecutionTiming;
  }[];
};

// Each memoized row can live for the entire conversation. Keep only its
// own values so old rows never pin successive full-timeline snapshots.
function sameRow(a: RowProps, b: RowProps) {
  if (
    a.isLast !== b.isLast ||
    a.timestamp !== b.timestamp ||
    a.historyHasNewer !== b.historyHasNewer ||
    a.onSubmit !== b.onSubmit ||
    a.onOpenFile !== b.onOpenFile ||
    a.onPreviewToolFile !== b.onPreviewToolFile ||
    a.onFork !== b.onFork ||
    a.checkFork !== b.checkFork ||
    a.loadCopyText !== b.loadCopyText ||
    a.row.key !== b.row.key ||
    a.row.kind !== b.row.kind ||
    a.row.partial !== b.row.partial ||
    a.row.turnId !== b.row.turnId ||
    a.turnTiming !== b.turnTiming ||
    a.turnStatus !== b.turnStatus ||
    a.row.records.length !== b.row.records.length
  )
    return false;
  return a.row.records.every((record, index) => {
    const prev = a.steps[index];
    const next = b.steps[index];
    return (
      record === b.row.records[index] &&
      prev.ended === next.ended &&
      prev.outcome === next.outcome &&
      prev.timing === next.timing
    );
  });
}

function historicalTiming(row: ConversationRow): ExecutionTiming | undefined {
  if (row.kind !== "response" || !row.turnId) return;
  for (const { message } of row.records) {
    const metadata = message.metadata as Record<string, unknown> | undefined;
    const durationMs = metadata?.qwenpaw_turn_duration_ms;
    if (
      typeof durationMs === "number" &&
      Number.isSafeInteger(durationMs) &&
      durationMs >= 0
    )
      return { durationMs, source: "server" };
  }
}

const TimelineRow = memo(function TimelineRow({
  row,
  isLast,
  timestamp,
  onSubmit,
  onPreviewToolFile,
  onOpenFile,
  onFork,
  checkFork,
  loadCopyText,
  historyHasNewer,
  steps,
  turnStatus,
  turnTiming = historicalTiming(row),
}: RowProps) {
  const toolBackground = useContext(ToolCallControlContext)?.background;
  const record = row.records[0];
  const replyPending =
    turnStatus === undefined
      ? row.records.some(
          ({ message }, index) =>
            !steps[index].ended &&
            normalizeTurnStatus(message.status) === "running",
        )
      : turnStatus === "running" || turnStatus === "unknown";
  const timingByTurn =
    row.turnId && turnTiming
      ? { [executionTurnTimingKey(record.scope, row.turnId)]: turnTiming }
      : undefined;
  const turnOutcomes = new Map<string, TurnOutcome>();
  const timingByMessage: Record<string, ExecutionTiming> = Object.create(null);
  const ended = new Set<string>();
  steps.forEach((step, index) => {
    const key = row.records[index].key;
    if (step.ended) ended.add(key);
    if (step.outcome) turnOutcomes.set(key, step.outcome);
    if (step.timing) timingByMessage[key] = step.timing;
  });
  return (
    <section
      data-conversation-anchor={row.key}
      tabIndex={isLast ? -1 : undefined}
      data-conversation-user={row.kind === "request" ? row.key : undefined}
      className={styles.message}
      data-kind={row.kind}
      data-message-id={
        typeof record.message.id === "string" ? record.message.id : undefined
      }
    >
      <ConversationMessagePlugins
        row={row}
        onSubmit={onSubmit}
        isLast={isLast}
        actions={
          <MessageActions
            row={row}
            allowBuiltinActions={row.kind === "request" || !replyPending}
            timestamp={timestamp}
            loadCopyText={loadCopyText}
            onFork={onFork}
            checkFork={checkFork}
          />
        }
      >
        <ExecutionViewer
          onPreviewToolFile={onPreviewToolFile}
          records={row.records}
          mainChatTurn={
            row.kind === "response"
              ? { id: row.turnId, status: turnStatus }
              : undefined
          }
          toolBackground={toolBackground}
          renderContent={
            row.kind === "request"
              ? (record, fallback) => (
                  <ConversationRequestCards
                    record={record}
                    fallback={fallback}
                    onSubmit={onSubmit}
                    onOpenFile={onOpenFile}
                  />
                )
              : undefined
          }
          renderToolControls={(entry, showTitle, processOpen) => (
            <ConversationToolControls
              entry={entry}
              showTitle={showTitle}
              processOpen={processOpen}
              turnEnded={entry.records.some((record) => ended.has(record.key))}
            />
          )}
          renderTool={(entry, fallback, openFile) => (
            <ToolFilePreviewContext.Provider value={openFile}>
              <ConversationToolRenderer
                entry={entry}
                fallback={fallback}
                historyHasNewer={historyHasNewer}
                turnEnded={entry.records.some((record) =>
                  ended.has(record.key),
                )}
              />
            </ToolFilePreviewContext.Provider>
          )}
          turnOutcomes={turnOutcomes}
          renderText={(record, text, index) =>
            record.message.role === "assistant" ? (
              <SelectableAnswer
                {...record.scope}
                messageId={record.key}
                contentIndex={index}
                isStreaming={
                  record.message.status === "created" ||
                  record.message.status === "in_progress"
                }
              >
                {text}
              </SelectableAnswer>
            ) : (
              <MessageContent content={text} />
            )
          }
          onOpenFile={onOpenFile}
          timingByMessage={timingByMessage}
          timingByTurn={timingByTurn}
        />
      </ConversationMessagePlugins>
    </section>
  );
}, sameRow);
