import { ListTree } from "lucide-react";
import { Button } from "antd";
import { useTranslation } from "react-i18next";
import { ReadOnlyPreview } from "../../../features/conversation/components/ReadOnlyPreview";
import styles from "../../../features/conversation/components/ReadOnlyExecutionContent.module.less";
import { useLayoutEffect, useRef, useState } from "react";
import { OsDrawer } from "../../../os/OsOverlay";
import { lazyWithRetry } from "../../../utils/lazyWithRetry";
import type { PushMessage } from "../types";

const Viewer = lazyWithRetry(
  () =>
    import(
      "../../../features/conversation/components/InboxExecutionViewer"
    ).then((module) => ({ default: module.InboxExecutionViewer })),
  "Conversation/InboxExecutionViewer",
);

/** Optional independent viewer; closing it returns to the existing inbox detail. */
export function InboxExecutionPreview({ item }: { item: PushMessage }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const launcher = useRef<HTMLButtonElement>(null);
  const title = useRef<HTMLSpanElement>(null);
  const closeRequested = useRef(false);
  const close = () => {
    closeRequested.current = true;
    setOpen(false);
  };
  useLayoutEffect(() => {
    if (open || !closeRequested.current) return;
    closeRequested.current = false;
    if (document.activeElement === document.body)
      launcher.current?.focus({ preventScroll: true });
  }, [open]);
  const agentId = item.metadata?.agentId;
  const runId = item.metadata?.payload?.run_id;
  if (
    item.metadata?.sourceType === "community" ||
    !agentId?.trim() ||
    typeof runId !== "string" ||
    !runId.trim()
  )
    return null;
  return (
    <>
      <Button
        ref={launcher}
        htmlType="button"
        type="text"
        icon={<ListTree size={16} aria-hidden />}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        {t("conversationViewer.openTrace", "使用新版查看执行轨迹")}
      </Button>
      {open && (
        <OsDrawer
          open
          title={
            <span ref={title} tabIndex={-1} className={styles.previewTitle}>
              {t("conversationViewer.traceTitle", "只读执行轨迹")}
            </span>
          }
          onClose={close}
          width={720}
        >
          <ReadOnlyPreview
            onRetry={() => title.current?.focus({ preventScroll: true })}
            identity={JSON.stringify([agentId, runId])}
            pending={t("conversationViewer.openingTrace", "正在打开执行轨迹")}
            onClose={close}
          >
            <Viewer target={{ kind: "inbox-run", agentId, runId }} />
          </ReadOnlyPreview>
        </OsDrawer>
      )}
    </>
  );
}
