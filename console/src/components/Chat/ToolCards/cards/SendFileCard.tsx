import React from "react";
import { useTranslation } from "react-i18next";
import { Send } from "lucide-react";
import { Alert } from "antd";
import type { ToolCallContent } from "../shared/types";
import { ToolCardShell, MediaPreview } from "../shared";
import { shortFileName, getMediaInfo } from "../shared/utils";
import {
  filePathFromPreviewUrl,
  parseInternalFileLink,
} from "../../../../features/files-workspace/internalFileLinks";
import { artifactDeliveryReference } from "../../../../features/files-workspace/artifactDelivery";

export interface SendFileCardProps {
  content: ToolCallContent;
  isStreaming?: boolean;
}

const SendFileCard: React.FC<SendFileCardProps> = ({
  content,
  isStreaming,
}) => {
  const { t } = useTranslation();
  const params = content.params || {};
  const filePath = (params.file_path ||
    params.image_path ||
    params.video_path ||
    params.audio_path ||
    params.path ||
    "") as string;
  const file = shortFileName(filePath);
  const title = file ? t("tool.sendFile", { file }) : t("tool.sendFileDefault");
  const referenceStatus =
    content.artifactReferenceStatus === "ambiguous" ||
    artifactDeliveryReference(content.result).status === "ambiguous"
      ? "ambiguous"
      : content.artifactReferenceStatus;

  if (content.status === "error" && !referenceStatus) {
    return (
      <ToolCardShell
        content={content}
        isStreaming={isStreaming}
        icon={<Send size={15} />}
        title={title}
      />
    );
  }

  if (referenceStatus) {
    return (
      <ToolCardShell
        content={content}
        isStreaming={isStreaming}
        icon={<Send size={15} />}
        title={title}
        defaultExpanded
      >
        <Alert
          type="warning"
          showIcon
          message={
            referenceStatus === "ambiguous"
              ? t("preview.error.AMBIGUOUS_ARTIFACT", {
                  defaultValue:
                    "文件引用对应多个产物版本，无法安全预览或下载。请在产物列表中选择对应文件。",
                })
              : t("preview.error.ARTIFACT_UNAVAILABLE", {
                  defaultValue: "文件登记无法恢复，请从产物面板确认原件。",
                })
          }
          description={file || undefined}
        />
      </ToolCardShell>
    );
  }

  const media = getMediaInfo(content);
  const workspaceTarget = parseInternalFileLink(filePath);
  const target = media
    ? {
        source: "attachment" as const,
        path:
          filePathFromPreviewUrl(media.url) || filePath || media.name || file,
        artifactUrl: media.url,
      }
    : workspaceTarget;

  return (
    <ToolCardShell
      content={content}
      isStreaming={isStreaming}
      icon={<Send size={15} />}
      title={title}
      defaultExpanded={Boolean(media)}
    >
      {media && (
        <MediaPreview
          media={media}
          onFileOpen={
            target
              ? (trigger) => {
                  window.dispatchEvent(
                    new CustomEvent("qwenpaw:open-file-preview", {
                      detail: { target, trigger },
                    }),
                  );
                }
              : undefined
          }
        />
      )}
    </ToolCardShell>
  );
};

export default SendFileCard;
