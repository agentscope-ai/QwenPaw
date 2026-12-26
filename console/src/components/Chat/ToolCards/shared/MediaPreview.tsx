/**
 * MediaPreview — renders image / video / audio / file preview.
 *
 * Shared by all media-related tool cards (view_image, view_video,
 * desktop_screenshot, send_file_to_user, and the default fallback).
 */

import React, { useCallback, useEffect, useId, useState } from "react";
import { ToolFilePreviewContext } from "./ToolDetailContext";
import { Audio, Video } from "@agentscope-ai/design";
import { Image, ConfigProvider, Tooltip } from "antd";
import type { Locale } from "antd/es/locale";
import { ChevronRight, FileText, FileX2, RotateCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { MediaInfo } from "./utils";
import { filePathFromPreviewUrl } from "../../../../features/files-workspace/internalFileLinks";
import { AudioDownload } from "../../MediaDownload/AudioDownload";
import styles from "./toolCards.module.less";

export interface MediaPreviewProps {
  media: MediaInfo;
  onFileOpen?: (trigger: HTMLElement) => void;
}

/** Fetch the preview URL and return the HTTP status code + detail code. */
async function fetchPreviewError(
  url: string,
  signal: AbortSignal,
): Promise<{ status: number; code: string }> {
  try {
    const res = await fetch(url, { signal });
    if (res.ok) {
      // This probe needs only the status, never the entire media payload.
      void res.body?.cancel().catch(() => {});
      return { status: 200, code: "" };
    }
    const body = await res.json().catch(() => null);
    return { status: res.status, code: body?.detail ?? "" };
  } catch {
    return { status: 0, code: "NETWORK_ERROR" };
  }
}

const MediaPreview: React.FC<MediaPreviewProps> = (props) => (
  <PreviewSource key={props.media.type + ":" + props.media.url} {...props} />
);

const PreviewSource: React.FC<MediaPreviewProps> = ({ media, onFileOpen }) => {
  const { t } = useTranslation();
  const openConversationFile = React.useContext(ToolFilePreviewContext);
  const [error, setError] = useState<string | null>(null);
  const [errorExpanded, setErrorExpanded] = useState(false);
  const errorDetailsId = useId();

  const resolveError = useCallback(
    ({ status, code }: { status: number; code: string }) => {
      const i18nKey = `preview.error.${code}`;
      const translated = t(i18nKey, { defaultValue: "" });
      if (translated) {
        setError(translated);
      } else if (status === 403) {
        setError(t("preview.error.FORBIDDEN"));
      } else if (status === 404) {
        setError(t("preview.error.NOT_FOUND"));
      } else if (code) {
        setError(t("preview.error.LOAD_FAILED_DETAIL", { detail: code }));
      } else {
        setError(t("preview.error.LOAD_FAILED"));
      }
    },
    [t],
  );

  const [mediaFailed, setMediaFailed] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  const handleMediaError = useCallback(() => setMediaFailed(true), []);
  const handleRetry = useCallback(() => {
    setError(null);
    setErrorExpanded(false);
    setMediaFailed(false);
    setRetryCount((count) => count + 1);
  }, []);

  // Files have no native error event. Other media only need diagnostics
  // after the player reports an error, even when the URL returns HTTP 200.
  useEffect(() => {
    if (!mediaFailed && (media.type !== "file" || !media.url)) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetchPreviewError(media.url, signal).then((result) => {
      if (!signal.aborted && (mediaFailed || result.status !== 200)) {
        resolveError(result);
      }
    });
    return () => controller.abort();
  }, [media.type, media.url, mediaFailed, resolveError, retryCount]);

  if (error) {
    return (
      <div className={styles.toolCallMediaPreview}>
        <div className={styles.mediaErrorCard}>
          <Tooltip
            title={t(
              errorExpanded ? "preview.hideDetails" : "preview.showDetails",
            )}
          >
            <button
              type="button"
              className={styles.mediaErrorTrigger}
              aria-expanded={errorExpanded}
              aria-controls={errorDetailsId}
              onClick={(event) => {
                event.stopPropagation();
                setErrorExpanded((expanded) => !expanded);
              }}
            >
              <FileX2
                size={24}
                strokeWidth={1.5}
                className={styles.mediaErrorIcon}
                aria-hidden="true"
              />
              <span className={styles.mediaErrorLabel}>
                <span className={styles.mediaErrorName}>
                  {media.name || t("preview.unavailable")}
                </span>
                {media.name && (
                  <span className={styles.mediaErrorStatus}>
                    {t("preview.unavailable")}
                  </span>
                )}
              </span>
              <ChevronRight
                size={14}
                strokeWidth={1.5}
                className={styles.mediaErrorChevron}
                aria-hidden="true"
              />
            </button>
          </Tooltip>
          <div
            id={errorDetailsId}
            className={styles.mediaErrorDetails}
            hidden={!errorExpanded}
          >
            {media.name && (
              <div className={styles.mediaErrorFullName}>{media.name}</div>
            )}
            <div>{error}</div>
            <button
              type="button"
              className={styles.mediaErrorRetry}
              onClick={handleRetry}
            >
              <RotateCw size={14} aria-hidden="true" />
              <span>{t("common.retry")}</span>
            </button>
          </div>
        </div>
      </div>
    );
  }

  const openFile = (event: React.MouseEvent<HTMLElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const trigger = event.currentTarget;
    if (openConversationFile) {
      openConversationFile(
        {
          name: media.name,
          path: filePathFromPreviewUrl(media.url) || media.name,
          url: media.url,
        },
        trigger,
      );
      return;
    }
    if (onFileOpen) {
      onFileOpen(trigger);
      return;
    }
    window.dispatchEvent(
      new CustomEvent("qwenpaw:open-file-preview", {
        detail: {
          target: {
            source: "attachment",
            path: filePathFromPreviewUrl(media.url) || media.name,
            artifactUrl: media.url,
          },
          trigger,
        },
      }),
    );
  };

  return (
    <div className={styles.toolCallMediaPreview}>
      {media.type === "image" && (
        <ConfigProvider locale={{ Image: { preview: "" } } as Locale}>
          <div className={styles.toolCallImage}>
            <Image
              src={media.url}
              style={{ width: "100%", objectFit: "contain" }}
              preview={{ transitionName: "" }}
              onError={handleMediaError}
            />
          </div>
        </ConfigProvider>
      )}
      {media.type === "video" && (
        <div className={styles.bubbleVideo}>
          <Video src={media.url} controls onError={handleMediaError} />
        </div>
      )}
      {media.type === "audio" && (
        <AudioDownload url={media.url} filename={media.name}>
          <div className={styles.bubbleAudio}>
            <Audio src={media.url} onError={handleMediaError} />
          </div>
        </AudioDownload>
      )}
      {media.type === "file" && (
        <button type="button" className={styles.previewFile} onClick={openFile}>
          <FileText size={18} aria-hidden="true" />
          <span>{media.name || t("files.preview")}</span>
        </button>
      )}
    </div>
  );
};

export default MediaPreview;
