import { useEffect, useState } from "react";
import { Button } from "antd";
import { useTranslation } from "react-i18next";
import FilePreview, { getPreviewType } from "../../../pages/Coding/FilePreview";
import { discardResponseBody } from "../transport/stream";
import { MessageContent, type ConversationFile } from "./MessageContent";

export type FilePreviewReadResult = "loaded" | "failed";

/** Artifact preview only: no global sender lookup, workspace writes or commands. */
export function ConversationFilePreview({
  onRetry,
  file,
  onReadResult,
}: {
  onRetry?(): void;
  file: ConversationFile;
  onReadResult?(result: FilePreviewReadResult): void;
}) {
  const { t } = useTranslation();
  const kind = getPreviewType(file.name);
  // MessageContent treats relative sources as stored paths. The drawer
  // already has a resolved endpoint, including any encoded query parameters.
  const mediaUrl =
    file.url.startsWith("/") && !file.url.startsWith("//")
      ? new URL(file.url, document.baseURI).href
      : file.url;
  const [revision, setRevision] = useState(0);
  const [loaded, setLoaded] = useState<{
    url: string;
    text?: string;
    error?: boolean;
  }>();
  useEffect(() => {
    if (kind === "image" || kind === "pdf") return;
    const controller = new AbortController();
    setLoaded(undefined);
    void fetch(file.url, { signal: controller.signal })
      .then(async (response) => {
        if (controller.signal.aborted || !response.ok) {
          discardResponseBody(response);
          if (controller.signal.aborted) return;
          throw new Error(String(response.status));
        }
        const textual =
          kind !== "none" ||
          /^(text\/|application\/(json|xml|yaml))/i.test(
            response.headers.get("Content-Type") ?? "",
          ) ||
          /\.(txt|log|json|ya?ml|toml|xml|css|less|scss|[cm]?js|jsx|ts|tsx|py|java|go|rs|sh)$/i.test(
            file.name,
          );
        const text = textual ? await response.text() : undefined;
        if (!textual) discardResponseBody(response);
        if (!controller.signal.aborted) {
          setLoaded({ url: file.url, text });
          onReadResult?.("loaded");
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setLoaded({ url: file.url, error: true });
          onReadResult?.("failed");
        }
      });
    return () => controller.abort();
  }, [file.url, file.name, kind, revision, onReadResult]);
  const current = loaded?.url === file.url ? loaded : undefined;
  return (
    <>
      {kind === "image" ? (
        <MessageContent
          content={{ type: "image", image_url: mediaUrl, filename: file.name }}
        />
      ) : kind === "pdf" ? (
        <embed
          src={file.url}
          type="application/pdf"
          title={file.name}
          width="100%"
          height="600"
        />
      ) : !current ? (
        <p role="status">{t("common.loading", "加载中")}</p>
      ) : current.error ? (
        <div role="alert" style={{ color: "var(--app-error-text)" }}>
          <p>{t("files.loadFailed", "加载失败")}</p>
          <Button
            size="small"
            htmlType="button"
            autoInsertSpace={false}
            onClick={() => {
              onRetry?.();
              setRevision((value) => value + 1);
            }}
          >
            {t("common.retry", "重试")}
          </Button>
        </div>
      ) : current.text === undefined ? (
        <p>{t("preview.unavailable", "无法预览")}</p>
      ) : kind === "markdown" || kind === "csv" ? (
        // The workspace preview fills its parent. Give it an auto-height
        // container so short files do not push downloads below the drawer.
        <div>
          <FilePreview
            filePath={file.name}
            content={current.text}
            workspaceBacked={false}
          />
        </div>
      ) : kind === "html" ? (
        <iframe
          title={file.name}
          srcDoc={current.text}
          sandbox=""
          width="100%"
          height="600"
        />
      ) : (
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
          {current.text}
        </pre>
      )}
      {kind !== "image" && (
        <MessageContent
          content={{ type: "file", file_url: mediaUrl, filename: file.name }}
        />
      )}
    </>
  );
}
