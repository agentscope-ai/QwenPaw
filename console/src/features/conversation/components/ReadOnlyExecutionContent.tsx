import { useTranslation } from "react-i18next";
import { Copy } from "lucide-react";
import styles from "./ReadOnlyExecutionContent.module.less";
import {
  type ReactNode,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { copyText } from "../../../utils/clipboard";
import { executionCopyText } from "../domain/copyText";
import type { ExecutionRecord } from "../domain/executionRecord";
import { ReadOnlyToolSnapshot } from "./plugins/ReadOnlyToolSnapshot";
import { ConversationFileDrawer } from "./ConversationFileDrawer";
import {
  ExecutionViewer,
  ToolSection,
  type ExecutionViewerProps,
} from "./ExecutionViewer";
import type { ConversationFile } from "./MessageContent";

/** Snapshot presentation with local copy/preview only, shared by chat and inbox readers. */
export function ReadOnlyExecutionContent<R extends ExecutionRecord>(
  props: Pick<
    ExecutionViewerProps<R>,
    "records" | "timingByMessage" | "timingByTurn"
  > & {
    summary?: ReactNode;
    navigation?: ReactNode;
    notice?: ReactNode;
    diagnostic?: string;
  },
) {
  const { t } = useTranslation();
  const { diagnostic } = props;
  const [copyResult, setCopyResult] = useState<{
    records: readonly R[];
    diagnostic?: string;
    status: "copied" | "copyFailed" | "empty";
  }>();
  const matchesSnapshot = useCallback(
    (snapshot: { records: readonly R[]; diagnostic?: string }) =>
      snapshot.diagnostic === diagnostic &&
      snapshot.records.length === props.records.length &&
      snapshot.records.every(
        (record, index) => record === props.records[index],
      ),
    [diagnostic, props.records],
  );
  const copyStatus =
    copyResult && matchesSnapshot(copyResult) ? copyResult.status : undefined;
  const [copying, setCopying] = useState(false);
  const busy = useRef<{
    records: readonly R[];
    diagnostic?: string;
    controller: AbortController;
  }>();
  useLayoutEffect(() => {
    if (busy.current && !matchesSnapshot(busy.current)) {
      busy.current.controller.abort();
      busy.current = undefined;
      setCopying(false);
    }
  }, [matchesSnapshot]);
  useLayoutEffect(() => () => busy.current?.controller.abort(), []);
  const [preview, setPreview] = useState<{
    file: ConversationFile;
    trigger: HTMLElement;
  }>();
  const copy = async () => {
    if (busy.current) return;
    const records = props.records;
    const controller = new AbortController();
    busy.current = { records, diagnostic, controller };
    const finish = () => {
      if (controller.signal.aborted) return;
      busy.current = undefined;
      setCopying(false);
    };
    setCopying(true);
    setCopyResult(undefined);
    try {
      const text = [executionCopyText(records), diagnostic]
        .filter(Boolean)
        .join("\n\n");
      if (!text.trim()) {
        setCopyResult({ records, diagnostic, status: "empty" });
        return;
      }
      await copyText(text, {
        signal: controller.signal,
        onSuperseded: () => {
          finish();
          controller.abort();
        },
      });
      if (!controller.signal.aborted)
        setCopyResult({ records, diagnostic, status: "copied" });
    } catch {
      if (!controller.signal.aborted)
        setCopyResult({ records, diagnostic, status: "copyFailed" });
    } finally {
      finish();
    }
  };
  return (
    <div className={styles.snapshot}>
      <div className={styles.toolbar}>
        {props.summary && <div className={styles.summary}>{props.summary}</div>}
        <div className={styles.controls}>
          {props.navigation}
          <button
            type="button"
            disabled={!props.records.length && !diagnostic}
            aria-disabled={copying || undefined}
            aria-label={t("conversationViewer.copy", "复制当前快照")}
            title={t("conversationViewer.copy", "复制当前快照")}
            aria-busy={copying}
            onClick={() => void copy()}
          >
            <Copy size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
      {props.notice}
      {diagnostic && (
        <details>
          <summary>{t("chat.composer.stopDetails")}</summary>
          <ToolSection label={t("chat.composer.stopDetails")}>
            {diagnostic}
          </ToolSection>
        </details>
      )}
      {copyStatus && (
        <p role="status">
          {copyStatus === "empty"
            ? t("chat.copyEmpty", "暂无可复制的内容")
            : copyStatus === "copied"
            ? t("conversationViewer.copied", "已复制当前快照")
            : t(
                "conversationViewer.copyFailed",
                "复制失败，可选择文本后手动复制",
              )}
        </p>
      )}
      <ExecutionViewer
        records={props.records}
        renderTool={(entry, fallback) => (
          <>
            <ReadOnlyToolSnapshot entry={entry} />
            {fallback}
          </>
        )}
        timingByMessage={props.timingByMessage}
        timingByTurn={props.timingByTurn}
        onOpenFile={(_, file, trigger) => setPreview({ file, trigger })}
      />
      {preview && (
        <ConversationFileDrawer
          {...preview}
          onClose={() => setPreview(undefined)}
        />
      )}
    </div>
  );
}
