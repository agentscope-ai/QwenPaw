import { FileText } from "lucide-react";
import { Button, Image } from "antd";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { conversationMediaUrl } from "../../transport/mediaUrl";
import type { ComposerAttachment } from "./ConversationComposer";

/** Preview resources live only as long as their draft attachment is mounted. */
export function ConversationAttachmentImage({
  item,
}: {
  item: ComposerAttachment;
}) {
  const { t } = useTranslation();
  const [localUrl, setLocalUrl] = useState<string>();
  const [visible, setVisible] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!item.localImage) return;
    const url = URL.createObjectURL(item.localImage);
    setLocalUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [item.localImage]);
  const url =
    localUrl ??
    (item.status === "ready" &&
    item.mimeType?.startsWith("image/") &&
    item.storedName
      ? conversationMediaUrl(item.storedName, "image")
      : undefined);
  if (!url || failed)
    return (
      <FileText
        aria-hidden
        size={22}
        style={{
          marginInline: 6,
          color: "var(--app-text-secondary)",
          flexShrink: 0,
        }}
      />
    );
  return (
    <Button
      htmlType="button"
      type="text"
      style={{
        width: 48,
        height: 48,
        padding: 0,
        flexShrink: 0,
        overflow: "hidden",
      }}
      aria-label={`${t("common.preview", "预览")} ${item.name}`}
      onClick={() => setVisible(true)}
    >
      <Image
        src={url}
        alt={item.name}
        width={48}
        height={48}
        style={{ objectFit: "cover" }}
        onError={({ currentTarget }) => {
          // The preview trigger disappears when the thumbnail falls back to an icon.
          const trigger = currentTarget.closest("button");
          if (trigger?.contains(currentTarget.ownerDocument.activeElement))
            trigger.closest("li")?.focus({ preventScroll: true });
          setVisible(false);
          setFailed(true);
        }}
        preview={{ visible, onVisibleChange: setVisible }}
      />
    </Button>
  );
}
