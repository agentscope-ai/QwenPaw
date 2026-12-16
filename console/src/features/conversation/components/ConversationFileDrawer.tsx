import { useRef } from "react";
import { useTranslation } from "react-i18next";
import { OsDrawer } from "../../../os/OsOverlay";
import { lazyWithRetry } from "../../../utils/lazyWithRetry";
import type { FilePreviewReadResult } from "./ConversationFilePreview";
import type { ConversationFile } from "./MessageContent";
import { ReadOnlyPreview } from "./ReadOnlyPreview";

const FilePreview = lazyWithRetry(
  () =>
    import("./ConversationFilePreview").then((module) => ({
      default: module.ConversationFilePreview,
    })),
  "Conversation/ConversationFilePreview",
);

/** Keep loading and recovery inside the drawer, above any reference dialog. */
export function ConversationFileDrawer({
  file,
  trigger,
  onReadResult,
  onClose,
}: {
  file: ConversationFile;
  trigger: HTMLElement;
  onReadResult?(result: FilePreviewReadResult): void;
  onClose(): void;
}) {
  const { t } = useTranslation();
  const title = useRef<HTMLSpanElement>(null);
  // Both retry buttons disappear on success. Keep Escape and Tab in the drawer.
  const focusTitle = () => title.current?.focus({ preventScroll: true });
  const close = () => {
    onClose();
    requestAnimationFrame(() => {
      if (trigger.isConnected && document.activeElement === document.body)
        trigger.focus({ preventScroll: true });
    });
  };
  return (
    <OsDrawer
      open
      title={
        <span ref={title} tabIndex={-1}>
          {file.name}
        </span>
      }
      width="min(760px, 100vw)"
      onClose={close}
    >
      <ReadOnlyPreview
        onRetry={focusTitle}
        identity={file.url}
        pending={t("conversationViewer.openingFile", "正在打开文件")}
        onClose={close}
      >
        <FilePreview
          onRetry={focusTitle}
          key={file.url}
          file={file}
          onReadResult={onReadResult}
        />
      </ReadOnlyPreview>
    </OsDrawer>
  );
}
