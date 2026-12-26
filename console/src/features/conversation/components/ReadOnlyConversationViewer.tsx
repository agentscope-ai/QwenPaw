import { useTranslation } from "react-i18next";
import { useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import type { ConversationRef } from "../domain/history";
import { getTranscriptTurnId } from "../domain/historyFragments";
import { createHistoryWindow } from "../runtime/historyWindow";
import {
  conversationHistorySource,
  type ReadOnlyHistorySource,
} from "../transport/history";
import { ReadOnlyExecutionContent } from "./ReadOnlyExecutionContent";

export interface ReadOnlyConversationTarget extends ConversationRef {
  turnId?: string;
}

function HistoryContent({
  history,
  target,
}: {
  history: ReturnType<typeof createHistoryWindow>;
  target: ReadOnlyConversationTarget;
}) {
  const { t } = useTranslation();
  const snapshot = useSyncExternalStore(history.subscribe, history.getSnapshot);
  const loading = snapshot.phase === "loading";
  const refreshButton = useRef<HTMLButtonElement>(null);
  const pageButton = useRef<HTMLButtonElement>();
  useLayoutEffect(() => {
    const button = pageButton.current;
    if (!button || button.isConnected) return;
    pageButton.current = undefined;
    // The last page removes its trigger. Never replace a newer focus choice.
    if (document.activeElement === document.body)
      refreshButton.current?.focus({ preventScroll: true });
  }, [snapshot]);
  const paging = {
    "aria-disabled": loading || undefined,
    onFocus: (event: React.FocusEvent<HTMLButtonElement>) => {
      pageButton.current = event.currentTarget;
    },
    onBlur: () => {
      pageButton.current = undefined;
    },
  };
  const associated = snapshot.records.some(
    (record) => getTranscriptTurnId(record.message) !== undefined,
  );
  const precise = Boolean(target.turnId && associated);
  const records = precise
    ? snapshot.records.filter(
        (record) => getTranscriptTurnId(record.message) === target.turnId,
      )
    : snapshot.records;
  return (
    <section aria-label={t("conversationViewer.historyLabel", "只读执行历史")}>
      <ReadOnlyExecutionContent
        records={records}
        summary={
          precise
            ? t("conversationViewer.runSnapshot", "指定执行的历史快照")
            : target.turnId
            ? t(
                "conversationViewer.unlinkedSnapshot",
                "当前历史缺少执行关联，暂展示会话级历史快照",
              )
            : t("conversationViewer.chatSnapshot", "会话级历史快照")
        }
        navigation={
          <>
            <button
              type="button"
              ref={refreshButton}
              aria-disabled={loading || undefined}
              aria-busy={loading}
              onClick={() => {
                if (!loading) void history.refresh();
              }}
            >
              {snapshot.hasNewer
                ? t("conversationViewer.latestHistory", "返回最新历史")
                : t("conversationViewer.refreshHistory", "刷新历史")}
            </button>
            {snapshot.page?.has_more && (
              <button
                type="button"
                {...paging}
                disabled={!snapshot.page.next_before}
                onClick={() => {
                  if (!loading) void history.loadOlder();
                }}
              >
                {t("conversationViewer.olderHistory", "加载更早历史")}
              </button>
            )}
            {snapshot.canLoadNewer && (
              <button
                type="button"
                {...paging}
                onClick={() => {
                  if (!loading) void history.loadNewer();
                }}
              >
                {t("conversationViewer.newerHistory", "加载较新历史")}
              </button>
            )}
          </>
        }
        notice={
          <>
            {snapshot.phase === "loading" && (
              <p role="status">
                {t("conversationViewer.loadingHistory", "正在读取历史")}
              </p>
            )}
            {snapshot.phase === "error" && (
              <p role="alert">
                {records.length
                  ? t(
                      "conversationViewer.historyError",
                      "历史读取失败，可重试；已显示的快照仍可阅读。",
                    )
                  : t("conversationViewer.historyUnavailable")}
              </p>
            )}
            {snapshot.phase === "ready" && !records.length && (
              <p>
                {precise
                  ? t(
                      "conversationViewer.runOutsideWindow",
                      "当前历史窗口未包含指定执行。",
                    )
                  : t("conversationViewer.emptyHistory", "暂无历史消息")}
              </p>
            )}
          </>
        }
      />
    </section>
  );
}

function ScopedHistory({
  target,
  source,
}: {
  target: ReadOnlyConversationTarget;
  source: ReadOnlyHistorySource;
}) {
  const { t } = useTranslation();
  const [history, setHistory] =
    useState<ReturnType<typeof createHistoryWindow>>();
  useLayoutEffect(() => {
    const reader = createHistoryWindow(
      { agentId: target.agentId, chatId: target.chatId },
      source,
    );
    setHistory(reader);
    void reader.refresh();
    return () => reader.dispose();
  }, [source, target.agentId, target.chatId]);
  return history ? (
    <HistoryContent history={history} target={target} />
  ) : (
    <p role="status">
      {t("conversationViewer.loadingHistory", "正在读取历史")}
    </p>
  );
}

/** Explicit canonical target and read-only dependency: no conversation command runtime is constructed. */
export function ReadOnlyConversationViewer({
  target,
  source = conversationHistorySource,
}: {
  target: ReadOnlyConversationTarget;
  source?: ReadOnlyHistorySource;
}) {
  const { t } = useTranslation();
  if (
    !target.agentId?.trim() ||
    !target.chatId?.trim() ||
    (target.turnId !== undefined && !target.turnId?.trim())
  )
    return (
      <p role="alert">
        {t("conversationViewer.previewError", "无法打开预览。")}
      </p>
    );
  return (
    <ScopedHistory
      key={JSON.stringify([target.agentId, target.chatId, target.turnId])}
      target={target}
      source={source}
    />
  );
}
