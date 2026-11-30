import { Button, Space } from "antd";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import { useTranslation } from "react-i18next";
import { buildAuthHeaders } from "../../api/authHeaders";
import { readFileResponse } from "../../api/fileAccess";
import type { AgentRequestContext } from "../../api/modules/agentRequestContext";
import { withAgentRequestContext } from "../../api/modules/agentRequestContext";
import { personalLibraryApi } from "../../api/modules/personalLibrary";
import { workspaceApi } from "../../api/modules/workspace";
import FilePreview, {
  getPreviewType,
  isPreviewable,
} from "../../pages/Coding/FilePreview";
import type { FileLocator } from "./fileLocator";
import styles from "./FilesWorkspace.module.less";

interface FilePreviewPaneProps {
  locator: FileLocator;
  requestContext: AgentRequestContext;
}

function authenticatedHeaders(
  context: AgentRequestContext,
): Record<string, string> {
  return (withAgentRequestContext({ headers: buildAuthHeaders() }, context)
    ?.headers ?? {}) as Record<string, string>;
}

export function fileLocatorDownloadUrl(locator: FileLocator): string | null {
  if (!locator.stableId) return null;
  if (locator.category === "artifact") {
    return `/api/console/artifacts/${encodeURIComponent(
      locator.stableId,
    )}/download`;
  }
  if (locator.category === "attachment") {
    return `/api/console/attachments/${encodeURIComponent(locator.stableId)}`;
  }
  if (locator.category === "library") {
    return personalLibraryApi.downloadUrl(locator.stableId);
  }
  return null;
}

export default function FilePreviewPane(props: FilePreviewPaneProps) {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  return (
    <ScopedFilePreview
      key={JSON.stringify([generation, props.requestContext, props.locator])}
      {...props}
    />
  );
}

function ScopedFilePreview({ locator, requestContext }: FilePreviewPaneProps) {
  const { t } = useTranslation();
  const [content, setContent] = useState("");
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [previewPath, setPreviewPath] = useState(locator.relativePath);
  const [offsets, setOffsets] = useState([0]);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const offset = offsets[offsets.length - 1];
  const binaryUrl = useMemo(() => fileLocatorDownloadUrl(locator), [locator]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailed(false);
    setContent("");
    setNextOffset(null);
    const load = async () => {
      if (locator.category === "memory") {
        if (!locator.memoryScope || !locator.memorySection)
          throw new Error("invalid_memory_locator");
        return (
          await workspaceApi.loadMemoryFile(
            locator.relativePath,
            locator.memorySection,
            locator.memoryScope,
            requestContext,
          )
        ).content;
      }
      if (locator.category === "agent_config") {
        return (
          await workspaceApi.loadFile(locator.relativePath, requestContext)
        ).content;
      }
      if (locator.category === "library") {
        if (!locator.stableId) throw new Error("missing_library_id");
        const document = await personalLibraryApi.metadata(locator.stableId);
        if (!active) return "";
        setPreviewPath(document.name || document.relative_path.split("/").pop() || document.relative_path);
        const previewType = getPreviewType(document.relative_path);
        if (previewType === "pdf" || previewType === "image") return "";
        const page = await personalLibraryApi.readText(locator.stableId, offset);
        if (active) setNextOffset(page.next_offset ?? null);
        return page.content;
      }
      if (!binaryUrl) throw new Error("missing_download_url");
      return readFileResponse(binaryUrl, requestContext, async (response) => {
        const contentType = response.headers.get("Content-Type") ?? "";
        const textFile =
          contentType.startsWith("text/") ||
          /\.(?:md|mdx|txt|csv|json|ya?ml|toml|xml|html?|css|less|scss|js|jsx|ts|tsx|py|java|go|rs|sh)$/i.test(
            locator.relativePath,
          );
        return textFile ? response.text() : "";
      });
    };
    void load()
      .then((value) => {
        if (active) setContent(value);
      })
      .catch(() => {
        if (active) setFailed(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [binaryUrl, locator, offset, requestContext]);

  const pagination = locator.category === "library" && (offsets.length > 1 || nextOffset !== null) && (
    <Space style={{ marginBottom: 12 }}>
      <Button size="small" disabled={offsets.length <= 1} onClick={() => setOffsets((current) => current.slice(0, -1))}>
        {t("files.personalLibrary.previewPrevious")}
      </Button>
      <Button size="small" disabled={nextOffset === null} onClick={() => {
        if (nextOffset !== null && nextOffset > offset) setOffsets((current) => [...current, nextOffset]);
      }}>
        {t("files.personalLibrary.previewNext")}
      </Button>
    </Space>
  );

  if (loading) return <div className={styles.empty}>加载中</div>;
  if (failed) {
    const messageKey =
      locator.category === "library"
        ? "files.personalLibrary.previewFailed"
        : "files.fileCenter.loadFailed";
    return (
      <>
        {pagination}
        <div className={styles.empty} role="alert">{t(messageKey)}</div>
      </>
    );
  }
  if (!isPreviewable(previewPath)) {
    return (
      <>
        {pagination}
        {content ? <pre className={styles.textPreview}>{content}</pre> : (
          <div className={styles.empty}>该文件暂不支持预览</div>
        )}
      </>
    );
  }
  return (
    <>
      {pagination}
      <FilePreview
        filePath={previewPath}
        content={content}
        binaryUrl={binaryUrl ?? undefined}
        binaryHeaders={authenticatedHeaders(requestContext)}
        workspaceBacked={false}
      />
    </>
  );
}
