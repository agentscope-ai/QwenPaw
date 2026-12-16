import { useTranslation } from "react-i18next";
import { useEffect, useState } from "react";
import type { InboxTrace } from "../../../api/modules/console";
import type { InboxExecutionRef } from "../domain/executionRecord";
import { ExecutionTimingLabel } from "./ExecutionTimingLabel";
import { inboxTraceTiming, projectInboxTrace } from "../domain/inboxTrace";
import {
  inboxTraceSource,
  type ReadOnlyInboxTraceSource,
} from "../transport/inboxTrace";
import { ReadOnlyExecutionContent } from "./ReadOnlyExecutionContent";

function ScopedInboxViewer({
  target,
  source,
}: {
  target: InboxExecutionRef;
  source: ReadOnlyInboxTraceSource;
}) {
  const { t } = useTranslation();
  const [snapshot, setSnapshot] = useState<{
    trace: InboxTrace;
    records: ReturnType<typeof projectInboxTrace>;
  }>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  const { agentId, runId } = target;
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    const load = async () => {
      try {
        const result = await source.read(
          { kind: "inbox-run", agentId, runId },
          controller.signal,
        );
        if (controller.signal.aborted) return;
        // Publish only after projection succeeds so refresh failures retain the last snapshot.
        const records = projectInboxTrace(
          { kind: "inbox-run", agentId, runId },
          result,
        );
        setSnapshot({ trace: result, records });
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => controller.abort();
  }, [agentId, runId, source, revision]);
  const trace = snapshot?.trace;
  const records = snapshot?.records ?? [];
  const diagnostic = trace?.error?.trim() ? trace.error : undefined;
  const status = trace?.status;
  const timing = trace && inboxTraceTiming(trace);
  const statusLabel =
    status === "timeout"
      ? t("conversationViewer.timeout")
      : status === "success" || status === "completed"
      ? t("chat.toolStatus.completed")
      : status === "error" || status === "failed"
      ? t("chat.toolStatus.failed")
      : status === "cancelled" || status === "canceled"
      ? t("chat.toolStatus.interrupted")
      : status === "running"
      ? t("chat.toolStatus.running")
      : status || t("chat.toolStatus.unknown");
  return (
    <section
      aria-label={t("conversationViewer.inboxLabel", "收件箱只读执行轨迹")}
    >
      <ReadOnlyExecutionContent
        records={records}
        diagnostic={diagnostic}
        summary={
          trace ? (
            <>
              <span data-trace-status={status}>
                {t("conversationViewer.traceSnapshot", { status: statusLabel })}
              </span>
              {timing && <ExecutionTimingLabel timing={timing} />}
            </>
          ) : (
            t("conversationViewer.traceTitle")
          )
        }
        navigation={
          <button
            type="button"
            aria-disabled={loading || undefined}
            aria-busy={loading}
            onClick={() => {
              if (!loading) setRevision((value) => value + 1);
            }}
          >
            {t("conversationViewer.refreshTrace", "刷新轨迹")}
          </button>
        }
        notice={
          <>
            {loading && (
              <p role="status">{t("conversationViewer.loadingTrace")}</p>
            )}
            {error && (
              <p role="alert">
                {t(
                  trace
                    ? "conversationViewer.traceError"
                    : "conversationViewer.traceUnavailable",
                )}
              </p>
            )}
            {!loading && !error && !records.length && !diagnostic && (
              <p>{t("conversationViewer.emptyTrace")}</p>
            )}
          </>
        }
      />
    </section>
  );
}

/** A run snapshot reader with no chat resolution, stream reconnect, or mutation commands. */
export function InboxExecutionViewer({
  target,
  source = inboxTraceSource,
}: {
  target: InboxExecutionRef;
  source?: ReadOnlyInboxTraceSource;
}) {
  const { t } = useTranslation();
  if (!target.agentId?.trim() || !target.runId?.trim())
    return (
      <p role="alert">
        {t("conversationViewer.previewError", "无法打开预览。")}
      </p>
    );
  return (
    <ScopedInboxViewer
      key={JSON.stringify([target.agentId, target.runId])}
      target={target}
      source={source}
    />
  );
}
