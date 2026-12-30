import { useState, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Input, Tooltip } from "antd";
import { IconButton } from "@agentscope-ai/design";
import {
  Bell as SparkAlertLine,
  Paperclip,
  X,
  GripVertical as SparkDragDotLine,
  Pencil as SparkEditLine,
  Send as SparkSendLine,
  Trash2 as SparkDeleteLine,
} from "lucide-react";
import {
  type QueueAttachment,
  type QueueHandoff,
  hasQueueItemContent,
  isComposerTextDraft,
  queueAttachments,
  type QueueItem,
} from "../../../stores/messageQueueStore";

export type { QueueItem };

interface MessageQueuePanelProps {
  items: QueueItem[];
  handoff?: QueueHandoff;
  withdrawingIds?: ReadonlySet<string>;
  editingDraft?: QueueItem;
  onFinishEdit: () => void;
  onWithdraw: (id: string) => void;
  onDelete: (id: string) => void;
  onEdit: (draft: QueueItem, text: string) => void;
  onUploadDraftFiles?: (id: string, files: File[]) => void;
  onRemoveDraftFile: (id: string, file: QueueAttachment) => void;
  uploadingDraftIds: ReadonlySet<string>;
  onReorder: (items: QueueItem[]) => void;
  onSendInput: (item: QueueItem) => void;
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
  handoff,
  withdrawingIds,
  editingDraft,
  onFinishEdit,
  onWithdraw,
  onDelete,
  onEdit,
  onReorder,
  onUploadDraftFiles,
  onRemoveDraftFile,
  uploadingDraftIds,
  onSendInput,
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

  const rowBg = "var(--app-fill-faint)";
  const hoverBg = "var(--app-fill-subtle)";
  const dragOverBg = "var(--app-fill)";
  const mutedColor = "var(--app-text-tertiary)";

  return (
    <div
      role="list"
      aria-label={t("chat.queue.waitingList")}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 3,
        padding: 0,
        maxHeight: 220,
        overflowY: "auto",
        borderRadius: 0,
        background: "transparent",
        border: "none",
      }}
    >
      {/* Queue rows */}
      {items.map((item, index) => {
        const statusColor =
          item.status === "failed"
            ? "var(--app-error-text)"
            : item.status === "sending"
            ? "var(--app-accent-text)"
            : "var(--app-success-text)";
        const isHovered = hoveredId === item.id;
        const selected =
          handoff?.kind === "selecting" && handoff.selected.has(item.id);
        const busy = withdrawingIds?.has(item.id) || selected;
        const isDraft = item.status === "draft";
        const isEditing = isDraft && editingDraft?.id === item.id;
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
            role="listitem"
            aria-label={
              item.hostInput === "paused" ? t("chat.queue.paused") : undefined
            }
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
                defaultValue={editingDraft.text}
                onBlur={(e) => {
                  const text = e.currentTarget.value;
                  if (text !== editingDraft.text) onEdit(editingDraft, text);
                  onFinishEdit();
                }}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.shiftKey) return;
                  if (e.key !== "Escape") return;
                  e.preventDefault();
                  e.stopPropagation();
                  e.currentTarget.value = editingDraft.text;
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
                            disabled={busy}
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
                      disabled={uploading || Boolean(busy)}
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
                          busy ||
                          (!isDraft &&
                            handoff !== undefined &&
                            (!item.hostInput || handoff.kind === "exclusive"))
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
                        disabled={busy}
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
                      disabled={busy}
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
