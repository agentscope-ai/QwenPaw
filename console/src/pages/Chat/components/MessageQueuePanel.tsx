import { useState, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Input, Tooltip } from "antd";
import { IconButton } from "@agentscope-ai/design";
import {
  Paperclip,
  X,
  GripVertical as SparkDragDotLine,
  Pencil as SparkEditLine,
  Send as SparkSendLine,
  Trash2 as SparkDeleteLine,
  Pause as SparkPauseLine,
  Play as SparkPlayFill,
  Bell as SparkAlertLine,
  CircleAlert as SparkErrorCircleLine,
  Eraser as SparkClearLine,
} from "lucide-react";
import {
  isQueuePaused,
  type QueueAttachment,
  hasQueueItemContent,
  isComposerTextDraft,
  queueAttachments,
  type QueueItem,
  type QueueRunState,
} from "../../../stores/messageQueueStore";

export type { QueueItem };

interface MessageQueuePanelProps {
  items: QueueItem[];
  runState: QueueRunState;
  handoffPending: boolean;
  withdrawingIds?: ReadonlySet<string>;
  editingId?: string;
  onFinishEdit: () => void;
  onWithdraw: (id: string) => void;
  onDelete: (id: string) => void;
  onEdit: (id: string, text: string) => void;
  onUploadDraftFiles?: (id: string, files: File[]) => void;
  onRemoveDraftFile: (id: string, file: QueueAttachment) => void;
  uploadingDraftIds: ReadonlySet<string>;
  onReorder: (items: QueueItem[]) => void;
  onSendInput: (item: QueueItem) => void;
  onClear: () => void;
  onPauseResume: (action: "pause" | "resume") => void;
  /** When true, omit outer chrome/title (used inside ChatSenderTabsPanel). */
  embedded?: boolean;
}

function DraftFilePicker({
  disabled,
  onFiles,
}: {
  disabled: boolean;
  onFiles: (files: File[]) => void;
}) {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const label = t("chat.composer.attach");
  return (
    <>
      <input
        hidden
        type="file"
        multiple
        ref={input}
        aria-label={label}
        disabled={disabled}
        onChange={(event) => {
          const files = Array.from(event.currentTarget.files ?? []);
          event.currentTarget.value = "";
          if (files.length) onFiles(files);
        }}
      />
      <Tooltip title={label}>
        <IconButton
          bordered={false}
          size="small"
          iconSize={13}
          aria-label={label}
          disabled={disabled}
          loading={disabled}
          icon={<Paperclip size="1em" />}
          onClick={() => input.current?.click()}
        />
      </Tooltip>
    </>
  );
}

export default function MessageQueuePanel({
  items,
  runState,
  handoffPending,
  withdrawingIds,
  editingId,
  onFinishEdit,
  onWithdraw,
  onDelete,
  onEdit,
  onReorder,
  onUploadDraftFiles,
  onRemoveDraftFile,
  uploadingDraftIds,
  onSendInput,
  onClear,
  onPauseResume,
  embedded = false,
}: MessageQueuePanelProps) {
  const { t } = useTranslation();
  const [dragOverId, setDragOverId] = useState<string | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const dragItemRef = useRef<string | null>(null);

  function movableSource(target: number) {
    const from = items.findIndex((item) => item.id === dragItemRef.current);
    if (from < 0 || from === target || items[from].hostInput) return -1;
    // Paused host items in a mixed queue are released in display order.
    const movable = items
      .slice(Math.min(from, target), Math.max(from, target) + 1)
      .every((item) =>
        item.hostInput
          ? item.hostInput === "paused" && !item.resumeRequested
          : item.status !== "sending",
      );
    return movable ? from : -1;
  }

  function handleDragEnd() {
    setDragOverId(null);
    dragItemRef.current = null;
  }

  function handleDrop(target: number) {
    const from = movableSource(target);
    handleDragEnd();
    if (from < 0) return;
    const next = [...items];
    const [moved] = next.splice(from, 1);
    next.splice(target, 0, moved);
    onReorder(next);
  }

  if (items.length === 0) return null;

  const isPausedOrError = isQueuePaused(items, runState);
  const localItemCount = items.filter((item) => !item.hostInput).length;
  const clearLabel = t(
    localItemCount === items.length
      ? "chat.queue.clear"
      : "chat.queue.clearLocal",
  );
  const borderColor = "var(--app-border-subtle)";
  const rowBg = "var(--app-fill-faint)";
  const hoverBg = "var(--app-fill-subtle)";
  const dragOverBg = "var(--app-fill)";
  const mutedColor = "var(--app-text-tertiary)";

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 3,
        padding: embedded ? 0 : "8px 12px",
        maxHeight: 220,
        overflowY: "auto",
        borderRadius: embedded ? 0 : 8,
        background: embedded ? "transparent" : "var(--app-fill-faint)",
        border: embedded ? "none" : `1px solid ${borderColor}`,
      }}
    >
      {!embedded && (
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 4,
            position: "sticky",
            top: 0,
            zIndex: 1,
            background: "var(--app-surface)",
            paddingTop: 4,
            paddingBottom: 6,
            borderBottom: `1px solid ${borderColor}`,
          }}
        >
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12,
              fontWeight: 500,
              color: "var(--app-text-secondary)",
              userSelect: "none",
            }}
          >
            {t("chat.queue.title")} ({items.length})
            {runState === "paused" && (
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 3,
                  fontSize: 11,
                  color: "var(--app-warning-text)",
                  fontWeight: 400,
                }}
              >
                {t("chat.queue.paused")}
              </span>
            )}
            {runState === "error" && (
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 3,
                  fontSize: 11,
                  color: "var(--app-error-text)",
                  fontWeight: 400,
                }}
              >
                <SparkErrorCircleLine size="1em" style={{ fontSize: 11 }} />
                {t("chat.queue.sendFailed")}
              </span>
            )}
          </span>
          <span
            style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
          >
            <Tooltip
              title={
                isPausedOrError ? t("chat.queue.resume") : t("chat.queue.pause")
              }
              mouseEnterDelay={0.5}
            >
              <IconButton
                bordered={false}
                size="small"
                iconSize={14}
                icon={
                  isPausedOrError ? (
                    <SparkPlayFill
                      size="1em"
                      style={{ fontSize: 14, color: "var(--app-success-text)" }}
                    />
                  ) : (
                    <SparkPauseLine
                      size="1em"
                      style={{ fontSize: 14, color: "var(--app-warning-text)" }}
                    />
                  )
                }
                onClick={() =>
                  onPauseResume(isPausedOrError ? "resume" : "pause")
                }
              />
            </Tooltip>
            {localItemCount > 1 && (
              <Tooltip title={clearLabel} mouseEnterDelay={0.5}>
                <IconButton
                  bordered={false}
                  size="small"
                  iconSize={14}
                  icon={
                    <SparkClearLine
                      size="1em"
                      style={{ fontSize: 14, color: mutedColor }}
                    />
                  }
                  onClick={onClear}
                />
              </Tooltip>
            )}
          </span>
        </div>
      )}

      {/* Queue rows */}
      {items.map((item, index) => {
        const statusColor =
          item.status === "failed"
            ? "var(--app-error-text)"
            : item.status === "sending"
            ? "var(--app-accent-text)"
            : "var(--app-success-text)";
        const isHovered = hoveredId === item.id;
        const withdrawing = withdrawingIds?.has(item.id);
        const isDraft = item.status === "draft";
        const isEditing = isDraft && editingId === item.id;
        const draggable =
          !isEditing && !item.hostInput && item.status !== "sending";
        const uploading = uploadingDraftIds.has(item.id);
        const attachments = queueAttachments(item);
        const emptyDraft = isDraft && !hasQueueItemContent(item);
        const editInQueue =
          !item.hostInput && (isDraft || !isComposerTextDraft(item));
        const sendLabel = t(
          item.status === "draft" ? "chat.composer.send" : "chat.queue.sendNow",
        );
        const editLabel = t(
          editInQueue ? "chat.queue.edit" : "chat.queue.withdraw",
        );

        return (
          <div
            key={item.id}
            draggable={draggable}
            onMouseDown={(event) => {
              // Keep the editor and its buttons in place through the click.
              if (
                isEditing &&
                event.target instanceof Element &&
                event.target.closest("button")
              )
                event.preventDefault();
            }}
            onDragStart={() => {
              dragItemRef.current = draggable ? item.id : null;
            }}
            onDragOver={(event) => {
              if (movableSource(index) < 0) {
                setDragOverId(null);
                return;
              }
              event.preventDefault();
              setDragOverId(item.id);
            }}
            onDrop={() => handleDrop(index)}
            onDragEnd={handleDragEnd}
            onMouseEnter={() => setHoveredId(item.id)}
            onMouseLeave={() =>
              setHoveredId((prev) => (prev === item.id ? null : prev))
            }
            style={{
              display: "flex",
              alignItems: "center",
              gap: 4,
              padding: "4px 8px 4px 4px",
              borderRadius: 6,
              fontSize: 12,
              background:
                dragOverId === item.id
                  ? dragOverBg
                  : isHovered
                  ? hoverBg
                  : rowBg,
              cursor: draggable ? "grab" : "default",
              transition: "background 0.15s ease",
              position: "relative",
              overflow: "hidden",
            }}
          >
            {/* Status bar */}
            <div
              style={{
                position: "absolute",
                left: 0,
                top: 6,
                bottom: 6,
                width: 3,
                borderRadius: 2,
                background: statusColor,
                opacity: 0.8,
              }}
            />

            {/* Drag handle */}
            {draggable && (
              <Tooltip title={t("chat.queue.dragSort")} mouseEnterDelay={0.8}>
                <span
                  style={{
                    color: mutedColor,
                    cursor: "grab",
                    paddingLeft: 6,
                    display: "inline-flex",
                    alignItems: "center",
                    flexShrink: 0,
                  }}
                >
                  <SparkDragDotLine size="1em" style={{ fontSize: 13 }} />
                </span>
              </Tooltip>
            )}

            {/* Content: editing or display */}
            {item.quote && (
              <span
                title={item.quote.text}
                style={{
                  maxWidth: "30%",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                }}
              >
                “{item.quote.text}”
              </span>
            )}
            {isEditing ? (
              <Input.TextArea
                data-queue-editor
                autoSize={{ minRows: 1 }}
                autoFocus
                defaultValue={item.text}
                onBlur={(e) => {
                  const text = e.currentTarget.value;
                  if (text !== item.text) onEdit(item.id, text);
                  onFinishEdit();
                }}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.shiftKey) return;
                  if (e.key !== "Enter" && e.key !== "Escape") return;
                  e.preventDefault();
                  e.stopPropagation();
                  if (e.key === "Escape") e.currentTarget.value = item.text;
                  e.currentTarget.blur();
                }}
                style={{ flex: 1, fontSize: 12 }}
              />
            ) : (
              <span
                style={{
                  flex: 1,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  color:
                    item.status === "failed"
                      ? "var(--app-error-text)"
                      : item.status === "sending"
                      ? "var(--app-accent-text)"
                      : "var(--app-text)",
                  fontWeight: item.status === "sending" ? 500 : 400,
                }}
              >
                {item.text}
                {item.status === "draft" && (
                  <span style={{ marginLeft: 4, color: mutedColor }}>
                    {t("chat.queue.unsentDraft")}
                  </span>
                )}
                {item.errorMessage && (
                  <span
                    style={{
                      fontSize: 10,
                      color: "var(--app-error-text)",
                      marginLeft: 4,
                    }}
                  >
                    ({item.errorMessage})
                  </span>
                )}
              </span>
            )}

            {/* Attachment previews */}
            {(attachments?.length || 0) > 0 && (
              <span
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  minWidth: 0,
                  overflowX: "auto",
                }}
              >
                {attachments!.map((att, ai) => {
                  const isImage = att.type?.startsWith("image/");
                  return (
                    <Tooltip
                      key={ai}
                      title={att.name || att.url}
                      mouseEnterDelay={0.5}
                    >
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 3,
                          padding: "2px 5px",
                          borderRadius: 4,
                          background: "var(--app-fill-subtle)",
                          fontSize: 10,
                          color: mutedColor,
                          maxWidth: 100,
                          flexShrink: 0,
                          overflow: "hidden",
                          whiteSpace: "nowrap" as const,
                        }}
                      >
                        {isImage ? (
                          <img
                            src={att.url}
                            alt={att.name || "image"}
                            style={{
                              width: 18,
                              height: 18,
                              objectFit: "cover" as const,
                              borderRadius: 3,
                              flexShrink: 0,
                            }}
                          />
                        ) : (
                          <SparkAlertLine
                            size="1em"
                            style={{ fontSize: 12, flexShrink: 0 }}
                          />
                        )}
                        <span
                          style={{
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                          }}
                        >
                          {att.name || t("chat.queue.file")}
                        </span>
                        {isDraft && (
                          <IconButton
                            aria-label={`${t("common.delete")} ${
                              att.name || att.url
                            }`}
                            disabled={withdrawing}
                            bordered={false}
                            size="small"
                            iconSize={11}
                            icon={<X size="1em" />}
                            onClick={() => onRemoveDraftFile(item.id, att)}
                          />
                        )}
                      </span>
                    </Tooltip>
                  );
                })}
              </span>
            )}

            {/* Row action buttons — always reserve space for layout stability */}
            <span
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 2,
                flexShrink: 0,
              }}
            >
              {(item.hostInput === "pending" ||
                item.hostInput === "paused" ||
                (!item.hostInput && item.status !== "sending")) && (
                <>
                  {isDraft && onUploadDraftFiles && (
                    <DraftFilePicker
                      disabled={uploading || Boolean(withdrawing)}
                      onFiles={(files) => onUploadDraftFiles(item.id, files)}
                    />
                  )}
                  {!isEditing && (
                    <Tooltip
                      title={
                        isDraft ? sendLabel : t("chat.queue.interruptAndSend")
                      }
                    >
                      <IconButton
                        aria-label={sendLabel}
                        disabled={
                          uploading ||
                          emptyDraft ||
                          withdrawing ||
                          (!isDraft && handoffPending)
                        }
                        bordered={false}
                        size="small"
                        iconSize={13}
                        icon={<SparkSendLine size="1em" />}
                        onClick={() => onSendInput(item)}
                      />
                    </Tooltip>
                  )}
                  {!isEditing && (
                    <Tooltip title={editLabel}>
                      <IconButton
                        aria-label={editLabel}
                        disabled={withdrawing}
                        bordered={false}
                        size="small"
                        iconSize={13}
                        icon={<SparkEditLine size="1em" />}
                        onClick={() => onWithdraw(item.id)}
                      />
                    </Tooltip>
                  )}
                  <Tooltip title={t("chat.queue.delete")}>
                    <IconButton
                      aria-label={t("chat.queue.delete")}
                      disabled={withdrawing}
                      bordered={false}
                      size="small"
                      iconSize={13}
                      icon={<SparkDeleteLine size="1em" />}
                      onClick={() => onDelete(item.id)}
                    />
                  </Tooltip>
                </>
              )}
            </span>
          </div>
        );
      })}
    </div>
  );
}
