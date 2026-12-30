import { TriangleAlert } from "lucide-react";
import { Button } from "antd";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { providerApi } from "../../../../api/modules/provider";
import type { ModelInfo } from "../../../../api/types/provider";
import type { ThinkingView } from "../../../thinking/types";
import styles from "./ConversationComposer.module.less";

const mediaKinds = ["image", "audio", "video"] as const;

interface WarningProps {
  unavailable?: boolean;
  model?: ThinkingView;
  mimeTypes: readonly string[];
  focusEditor?(): void;
}

/** Advisory only: attachments remain available when capability is unknown. */
export function ConversationAttachmentWarning(props: WarningProps) {
  const { model, mimeTypes, unavailable } = props;
  if (!mimeTypes.length) return null;
  const key = JSON.stringify([
    model?.provider_id,
    model?.model,
    Boolean(unavailable),
  ]);
  return <CapabilityNotice key={key} {...props} />;
}

function CapabilityNotice({
  model,
  mimeTypes,
  unavailable,
  focusEditor,
}: WarningProps) {
  const { t, i18n } = useTranslation();
  const providerId = model?.provider_id;
  const modelId = model?.model;
  const kinds = mediaKinds.filter((kind) =>
    mimeTypes.some((type) => type.startsWith(kind + "/")),
  );
  const hasMedia = !unavailable && kinds.length > 0;
  const [loaded, setLoaded] = useState<{
    info?: ModelInfo;
    failedAt?: number;
  }>();
  const [attempt, setAttempt] = useState(0);
  const retryButton = useRef<HTMLButtonElement>(null);
  const retrying =
    loaded?.failedAt !== undefined && loaded.failedAt !== attempt;
  useEffect(() => {
    if (!hasMedia || !providerId || !modelId) {
      setLoaded(undefined);
      return;
    }
    let active = true;
    void providerApi.previewModelInfo(providerId, modelId).then(
      (info) => {
        if (!active) return;
        if (retryButton.current === document.activeElement) focusEditor?.();
        setLoaded({ info });
      },
      () => {
        if (active) setLoaded({ failedAt: attempt });
      },
    );
    return () => {
      active = false;
    };
  }, [providerId, modelId, hasMedia, attempt, focusEditor]);
  const messages: string[] = [];
  if (unavailable) {
    messages.push(t("chat.attachments.unsupported"));
  } else {
    if (!hasMedia || (providerId && modelId && !loaded)) return null;
    const info = loaded?.info;
    const unsupported: string[] = [];
    const unknown: string[] = [];
    for (const kind of kinds) {
      const capability = `supports_${kind}` as const;
      const supported = info?.[capability];
      if (supported === true) continue;
      (supported === false ? unsupported : unknown).push(
        t(`models.capabilities.${capability}`),
      );
    }
    const separator = i18n.language?.startsWith("zh") ? "、" : ", ";
    if (unsupported.length)
      messages.push(
        t("chat.attachments.mediaUnsupported", {
          types: unsupported.join(separator),
        }),
      );
    if (unknown.length)
      messages.push(
        t("chat.attachments.mediaUnknown", { types: unknown.join(separator) }),
      );
  }
  return messages.length ? (
    <div role="status" className={styles.attachmentNotice}>
      <TriangleAlert size={15} aria-hidden="true" />
      <span>
        {messages.join(" ")}
        {loaded?.failedAt !== undefined && (
          <Button
            ref={retryButton}
            htmlType="button"
            size="small"
            type="link"
            autoInsertSpace={false}
            aria-disabled={retrying || undefined}
            aria-busy={retrying}
            loading={retrying}
            onClick={() => {
              if (!retrying) setAttempt(attempt + 1);
            }}
          >
            {t("common.retry")}
          </Button>
        )}
      </span>
    </div>
  ) : null;
}
