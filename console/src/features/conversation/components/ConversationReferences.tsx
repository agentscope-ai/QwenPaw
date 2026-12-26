import { FileText } from "lucide-react";
import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  compactFileReferenceLabel,
  splitFileReferences,
} from "../../../pages/Chat/fileReferenceFormatting";
import {
  executionSourceKey,
  type ExecutionSource,
} from "../domain/executionRecord";
import type { OpenConversationFile } from "./MessageContent";
import { MessageReferences } from "./plugins/messageReferences";
import styles from "./ExecutionViewer.module.less";

/** Read-only file intents; resolving a relative path is an explicit reader action. */
export function ConversationReferences({
  content,
  scope,
  onOpenFile,
  children,
}: {
  content: string;
  children: ReactNode;
  scope: ExecutionSource;
  onOpenFile?: OpenConversationFile;
}) {
  const { t } = useTranslation();
  const parts = useMemo(() => splitFileReferences(content), [content]);
  // Keep Markdown syntax intact when a reference occurs in a rich text block.
  const inline = parts.every(
    (part) =>
      part.reference || /^[\p{L}\p{N}\p{Zs}/，。！？、]+$/u.test(part.text),
  );
  const sourceKey = executionSourceKey(scope);
  const request = useRef<AbortController>();
  const [pending, setPending] = useState<number>();
  const [error, setError] = useState(false);
  useLayoutEffect(() => {
    setPending(undefined);
    setError(false);
    return () => {
      request.current?.abort();
      request.current = undefined;
    };
  }, [content, sourceKey]);
  if (!onOpenFile || !parts.some((part) => part.reference)) return children;
  const cancel = () => {
    request.current?.abort();
    request.current = undefined;
    setPending(undefined);
  };
  const open = async (index: number, trigger: HTMLElement) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    // A delayed directory lookup must not open a drawer over a newer action.
    const cancelOutside = (event: Event) => {
      if (event.target instanceof Node && trigger.contains(event.target))
        return;
      cancel();
    };
    // Assistive activation may dispatch click without focus or pointer events.
    for (const type of ["focusin", "pointerdown", "click"])
      trigger.ownerDocument.addEventListener(type, cancelOutside, {
        capture: true,
        signal: controller.signal,
      });
    setPending(index);
    setError(false);
    try {
      const reference = parts[index].reference!;
      if (
        !("chatId" in scope) &&
        !/^(?:\/|[a-z]:[\\/]|\\\\)/i.test(reference.path)
      )
        throw new Error("No conversation directory for this execution");
      const { resolveReferencePreview } = await import(
        "../transport/workspaceMention"
      );
      const file = await resolveReferencePreview(
        reference.path,
        {
          agentId: scope.agentId,
          chatId: "chatId" in scope ? scope.chatId : undefined,
        },
        controller.signal,
      );
      if (!controller.signal.aborted && trigger.isConnected)
        onOpenFile(file, trigger);
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (request.current === controller) cancel();
    }
  };
  const render = (index: number) => {
    const part = parts[index];
    if (!part?.reference) return null;
    return (
      <button
        key={index}
        className={styles.referenceChip}
        type="button"
        aria-disabled={pending === index || undefined}
        onKeyDown={(event) => {
          if (event.key !== "Escape" || !request.current) return;
          event.preventDefault();
          event.stopPropagation();
          cancel();
        }}
        aria-busy={pending === index}
        title={`${part.text}\n${t("chat.referenceCurrentDirectory")}`}
        onClick={(event) => void open(index, event.currentTarget)}
      >
        <FileText size={14} aria-hidden="true" />
        <span>{compactFileReferenceLabel(part.reference)}</span>
      </button>
    );
  };
  return (
    <div
      className={styles.references}
      role="group"
      aria-label={t("chat.messageReferences")}
    >
      {inline ? (
        parts.map((part, index) => (part.reference ? render(index) : part.text))
      ) : (
        <MessageReferences.Provider value={{ parts, render }}>
          {children}
        </MessageReferences.Provider>
      )}
      {error && <span role="alert">{t("files.loadFailed")}</span>}
    </div>
  );
}
