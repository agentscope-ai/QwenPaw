import { useRef } from "react";
import { Check, CircleAlert, LoaderCircle, RotateCw, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ComposerAttachment } from "./ConversationComposer";
import { ConversationAttachmentImage } from "./ConversationAttachmentImage";
import styles from "./ConversationComposer.module.less";

export function ConversationAttachments({
  items,
  onRemove,
  focusEditor,
  onRetry,
  disabled,
}: {
  items: readonly ComposerAttachment[];
  onRemove?(id: string): void;
  focusEditor(): void;
  onRetry?(id: string): void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const failureReason = (item: ComposerAttachment) => {
    if (item.invalidReceipt) return t("chat.attachments.invalidReceipt");
    const { size, sizeLimitMb: limit } = item;
    if (limit === undefined || size === undefined) return item.error;
    const sizeMb = (size / 1048576).toFixed(2);
    // Unit rounding must not make a rejected file look like an exact fit.
    if (Number(sizeMb) <= limit && size > limit * 1048576) {
      return t("chat.attachments.limitOverage", {
        limit,
        bytes: size - Math.floor(limit * 1048576),
      });
    }
    return t("chat.attachments.fileSizeExceeded", { limit, size: sizeMb });
  };
  const firstFailure = useRef<HTMLLIElement>(null);
  const failed = items.filter((item) => item.status === "error");
  return (
    <div className={styles.attachmentPanel} data-conversation-attachments="">
      {items.length > 1 && failed.length > 0 && (
        <button
          type="button"
          className={styles.locateFailure}
          onClick={() => {
            const row = firstFailure.current;
            if (!row) return;
            row.scrollIntoView?.({ block: "nearest" });
            (
              row.querySelector<HTMLButtonElement>(
                "button[data-action]:enabled",
              ) ?? row
            ).focus({ preventScroll: true });
          }}
        >
          {t("chat.attachments.locateFailure", { total: failed.length })}
        </button>
      )}
      <ul
        className={styles.attachments}
        aria-label={t("chat.attachments.list")}
      >
        {items.map((item) => {
          const reason = failureReason(item);
          const retry = t("chat.attachments.retry", { name: item.name });
          const remove = t("common.remove", "移除") + " " + item.name;
          return (
            <li
              ref={item === failed[0] ? firstFailure : undefined}
              tabIndex={-1}
              key={item.id}
              data-status={item.status}
            >
              <ConversationAttachmentImage item={item} />
              <div className={styles.attachmentBody}>
                <div title={item.name} dir="auto">
                  {item.name}
                </div>
                <span role={item.status === "error" ? "alert" : "status"}>
                  {item.status === "ready" ? (
                    <Check size={14} />
                  ) : item.status === "error" ? (
                    <CircleAlert size={14} />
                  ) : (
                    <LoaderCircle size={14} className={styles.uploading} />
                  )}
                  {t("chat.attachments.status." + item.status)}
                </span>
              </div>
              {item.retryable && onRetry && (
                <button
                  type="button"
                  data-action=""
                  className={styles.attachmentAction}
                  disabled={disabled}
                  title={retry}
                  aria-label={retry}
                  onClick={({ currentTarget }) => {
                    if (
                      currentTarget ===
                      currentTarget.ownerDocument.activeElement
                    )
                      currentTarget
                        .closest("li")
                        ?.focus({ preventScroll: true });
                    onRetry(item.id);
                  }}
                >
                  <RotateCw size={16} />
                </button>
              )}
              {onRemove && (
                <button
                  type="button"
                  data-action=""
                  className={styles.attachmentAction}
                  title={remove}
                  aria-label={remove}
                  onClick={({ currentTarget }) => {
                    if (
                      currentTarget ===
                      currentTarget.ownerDocument.activeElement
                    ) {
                      const row = currentTarget.closest("li");
                      const adjacent =
                        row?.nextElementSibling ?? row?.previousElementSibling;
                      if (adjacent instanceof HTMLElement) adjacent.focus();
                      else focusEditor();
                    }
                    onRemove(item.id);
                  }}
                >
                  <X size={16} />
                </button>
              )}
              {reason && <small>{reason}</small>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
