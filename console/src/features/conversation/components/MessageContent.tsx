import {
  Fragment,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { Button, Image } from "antd";
import { Download, FileText } from "lucide-react";
import { useTranslation } from "react-i18next";
import { UserMessageText } from "./UserMessageText";
import { ConversationReferences } from "./ConversationReferences";
import type { ExecutionSource } from "../domain/executionRecord";
import { ConversationReadonlyMarkdown } from "./plugins/ConversationMarkdown";
import { conversationMediaSource, type MediaKind } from "../transport/mediaUrl";
import { mediaFilenameFromUrl } from "../../../components/Chat/MediaDownload/utils";
import styles from "./ExecutionViewer.module.less";

export interface ConversationFile {
  url: string;
  name: string;
  path: string;
}
export type OpenConversationFile = (
  file: ConversationFile,
  trigger: HTMLElement,
) => void;

function MediaDownload({
  url,
  name,
  link,
  player,
}: {
  url: string;
  name: string;
  link: RefObject<HTMLAnchorElement>;
  player: boolean;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const pending = useRef(false);
  const download = async () => {
    if (pending.current) return;
    // Inline media already has a local download target. The desktop and
    // browser URL helper deliberately accepts HTTP(S) only.
    if (url.startsWith("data:")) {
      link.current?.click();
      return;
    }
    pending.current = true;
    setBusy(true);
    setFailed(false);
    try {
      // Local preview URLs already carry endpoint authentication. Never attach
      // global agent headers or credentials to content-provided external URLs.
      const { downloadFileFromUrl, DownloadCancelledError } = await import(
        "../../../utils/downloadFileFromUrl"
      );
      await downloadFileFromUrl(url, name).catch((cause: unknown) => {
        if (!(cause instanceof DownloadCancelledError)) throw cause;
      });
    } catch {
      setFailed(true);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  };
  return (
    <>
      <Button
        htmlType="button"
        type={player ? "text" : "default"}
        size="small"
        autoInsertSpace={false}
        title={t("common.download", "下载")}
        aria-disabled={busy}
        aria-label={`${t("common.download", "下载")} ${name}`}
        aria-busy={busy}
        onClick={() => void download()}
      >
        <Download
          className={styles.downloadIcon}
          size={16}
          aria-hidden="true"
        />
        <span className={styles.downloadLabel}>
          {t("common.download", "下载")}
        </span>
      </Button>
      {failed && (
        <span role="alert">{t("files.downloadFailed", "下载失败")}</span>
      )}
    </>
  );
}

function fileSizeLabel(bytes: unknown, language: string): string | undefined {
  if (typeof bytes !== "number" || !Number.isSafeInteger(bytes) || bytes < 0)
    return undefined;
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return `${new Intl.NumberFormat(language, {
    maximumFractionDigits: 1,
  }).format(value)} ${units[unit]}`;
}

// Inline history can omit the original name. Only suggest known media
// extensions, never a suffix supplied by an arbitrary data URL.
const inlineExtensions = new Map([
  ["application/pdf", "pdf"],
  ["text/plain", "txt"],
  ["text/csv", "csv"],
  ["audio/mpeg", "mp3"],
  ["audio/mp3", "mp3"],
  ["audio/wav", "wav"],
  ["audio/x-wav", "wav"],
  ["audio/ogg", "ogg"],
  ["audio/webm", "webm"],
  ["audio/mp4", "m4a"],
  ["audio/flac", "flac"],
  ["audio/aac", "aac"],
  ["image/jpeg", "jpg"],
  ["image/png", "png"],
  ["image/gif", "gif"],
  ["image/webp", "webp"],
  ["image/avif", "avif"],
  ["video/mp4", "mp4"],
  ["video/webm", "webm"],
  ["video/quicktime", "mov"],
  ["video/ogg", "ogv"],
]);

function mediaDisplayName(raw: string, kind: MediaKind): string {
  const value = raw.trim();
  if (/^data:/i.test(value)) {
    const mime = /^data:([^;,]+)[;,]/i.exec(value)?.[1].toLowerCase();
    const extension =
      mime &&
      (kind === "file" || mime.startsWith(kind + "/")) &&
      inlineExtensions.get(mime);
    return extension ? `${kind}.${extension}` : kind;
  }
  if (/^(?:https?:|blob:)/i.test(value))
    return mediaFilenameFromUrl(value, kind);

  // Plain filesystem paths may contain literal #, ? and percent escapes.
  let path = value;
  if (path.startsWith("file://")) {
    try {
      path = decodeURIComponent(path.slice(7));
    } catch {
      return kind;
    }
  }
  const segments = path.replace(/\\/g, "/").split("/");
  const filename = segments.pop() || kind;
  // Console uploads use uuid4().hex + "_" in the default media directory.
  return kind !== "file" && segments.pop() === "media"
    ? filename.replace(/^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}_(?=.)/, "")
    : filename;
}

// Offer line breaks without adding characters to copied file names.
function fileLabel(name: string) {
  if (!name.includes("_") || name.length > 512) return name;
  const parts = name.split("_");
  return parts.map((part, index) => (
    <Fragment key={index}>
      {part}
      {index < parts.length - 1 && (
        <>
          _<wbr />
        </>
      )}
    </Fragment>
  ));
}

function MediaBlock({
  block,
  kind,
  source,
  onOpenFile,
}: {
  source: ReturnType<typeof conversationMediaSource>;
  onOpenFile?: OpenConversationFile;
  block: Record<string, unknown>;
  kind: MediaKind;
}) {
  const { t, i18n } = useTranslation();
  const size =
    kind === "file" ? fileSizeLabel(block.file_size, i18n.language) : undefined;
  const [failedUrl, setFailedUrl] = useState<string>();
  const { raw, inlineDownload, name: explicitName } = source;
  const url = source.url ?? inlineDownload;
  const name =
    explicitName ??
    (typeof raw === "string" ? mediaDisplayName(raw, kind) : kind);
  const downloadLink = useRef<HTMLAnchorElement>(null);
  const figure = useRef<HTMLElement>(null);
  const restoreFocus = useRef<string>();
  const changePreview = (element: HTMLElement, failed: boolean) => {
    // Ant Image reports errors on the img but focuses its preview wrapper.
    const control = element.closest('[role="button"]') ?? element;
    restoreFocus.current = control === document.activeElement ? url : undefined;
    setFailedUrl(failed ? url : undefined);
  };
  useLayoutEffect(() => {
    const target = restoreFocus.current;
    restoreFocus.current = undefined;
    if (!url || target !== url || document.activeElement !== document.body)
      return;
    figure.current
      ?.querySelector<HTMLElement>(
        '[role="button"][tabindex], audio, video, button',
      )
      ?.focus({ preventScroll: true });
  }, [failedUrl, url]);
  if (!url)
    return (
      <div role="status">
        {name}: {t("preview.unavailable", "无法预览")}
      </div>
    );
  const failed = failedUrl === url;
  // Changing the Ant button type on preview failure remounts the focused control.
  const player = kind === "audio" || kind === "video";
  return (
    <figure ref={figure} className={styles.media} aria-label={name}>
      {failed ? (
        <div className={styles.previewFailure}>
          <span role="status">{t("preview.unavailable", "无法预览")}</span>
          <Button
            size="small"
            htmlType="button"
            autoInsertSpace={false}
            aria-label={`${t("common.retry", "重试")} ${name}`}
            onClick={(event) => changePreview(event.currentTarget, false)}
          >
            {t("common.retry", "重试")}
          </Button>
        </div>
      ) : (
        <>
          {kind === "image" && (
            <Image
              wrapperClassName={styles.imagePreview}
              role="button"
              tabIndex={0}
              aria-haspopup="dialog"
              aria-label={`${t("common.preview")} ${name}`}
              onKeyDown={(event) => {
                if (event.key !== "Enter" && event.key !== " ") return;
                event.preventDefault();
                event.stopPropagation();
                if (!event.repeat) event.currentTarget.click();
              }}
              src={url}
              alt={name}
              onError={(event) => changePreview(event.currentTarget, true)}
            />
          )}
          {kind === "audio" && (
            <audio
              src={url}
              controls
              tabIndex={0}
              preload="metadata"
              aria-label={name}
              onError={(event) => changePreview(event.currentTarget, true)}
            />
          )}
          {kind === "video" && (
            <video
              src={url}
              controls
              tabIndex={0}
              preload="metadata"
              aria-label={name}
              onError={(event) => changePreview(event.currentTarget, true)}
            />
          )}
        </>
      )}
      <figcaption className={kind === "file" ? styles.fileCaption : undefined}>
        {kind === "file" && (
          <FileText className={styles.fileIcon} size={19} aria-hidden="true" />
        )}
        <a
          ref={downloadLink}
          title={player ? name : undefined}
          aria-label={kind === "file" ? name : undefined}
          href={url}
          target={inlineDownload ? undefined : "_blank"}
          rel="noopener noreferrer"
          download={name}
          onClick={
            kind === "file" && !inlineDownload && onOpenFile
              ? (event) => {
                  event.preventDefault();
                  onOpenFile(
                    { url, name, path: typeof raw === "string" ? raw : name },
                    event.currentTarget,
                  );
                }
              : undefined
          }
        >
          {kind === "file" ? fileLabel(name) : name}
        </a>
        {size && <span className={styles.fileSize}>{size}</span>}
        <MediaDownload
          player={player}
          link={downloadLink}
          key={url}
          url={url}
          name={name}
        />
      </figcaption>
    </figure>
  );
}

const mediaKinds = new Set(["image", "audio", "video", "file"]);

/** Players and retry controls belong to a source, not its current position. */
function createMediaPart() {
  const counts = new Map<string, number>();
  return (block: unknown, index: number) => {
    if (!block || typeof block !== "object") return;
    const data = block as Record<string, unknown>;
    if (!mediaKinds.has(String(data.type))) return;
    const kind = data.type as MediaKind;
    const source = conversationMediaSource(data, kind);
    if (typeof source.raw !== "string" || !source.raw)
      return { key: index, kind, source };
    const id = kind + ":" + source.raw;
    const occurrence = counts.get(id) ?? 0;
    counts.set(id, occurrence + 1);
    return { key: occurrence + ":" + id, kind, source };
  };
}

type MediaPart = ReturnType<ReturnType<typeof createMediaPart>>;

/** Keep original block indexes for renderers, grouping only the resulting UI. */
export function UserMessageParts<T>({
  foldable,
  parts,
  blockOf,
  render,
}: {
  foldable?: boolean;
  parts: readonly T[];
  blockOf: (part: T) => unknown;
  render: (part: T, index: number, mediaPart?: MediaPart) => ReactNode;
}) {
  const text: ReactNode[] = [];
  const media: ReactNode[] = [];
  const getMediaPart = createMediaPart();
  parts.forEach((part, index) => {
    const block = blockOf(part);
    const data =
      block && typeof block === "object"
        ? (block as Record<string, unknown>)
        : undefined;
    const mediaPart = getMediaPart(block, index);
    if (mediaPart) {
      media.push(render(part, index, mediaPart));
      return;
    }
    const value = data?.type === "text" ? data.text : block;
    if (value == null || (typeof value === "string" && !value.trim())) return;
    text.push(render(part, index));
  });
  return (
    <>
      {text.length > 0 &&
        (foldable ? (
          <UserMessageText>{text}</UserMessageText>
        ) : (
          <div data-user-text="">{text}</div>
        ))}
      {media.length > 0 && (
        <div data-user-attachments="" className={styles.userAttachments}>
          {media}
        </div>
      )}
    </>
  );
}

/** Content rendering without SDK session state or execution commands. */
export function MessageContent({
  content,
  onOpenFile,
  renderText,
  user = false,
  foldable = false,
  referenceScope,
}: {
  content: unknown;
  user?: boolean;
  foldable?: boolean;
  referenceScope?: ExecutionSource;
  onOpenFile?: OpenConversationFile;
  renderText?: (text: string, index: number) => ReactNode;
}) {
  const blocks = Array.isArray(content) ? content : [content];
  const renderBlock = (
    block: unknown,
    index: number,
    mediaPart?: MediaPart,
  ) => {
    const data =
      block && typeof block === "object"
        ? (block as Record<string, unknown>)
        : undefined;
    const text =
      typeof block === "string"
        ? block
        : data?.type === "text" && typeof data.text === "string"
        ? data.text
        : data?.type === "refusal" && typeof data.refusal === "string"
        ? data.refusal
        : undefined;
    if (text !== undefined) {
      const body = renderText ? (
        renderText(text, index)
      ) : (
        <ConversationReadonlyMarkdown>{text}</ConversationReadonlyMarkdown>
      );
      return referenceScope && onOpenFile ? (
        <ConversationReferences
          key={index}
          content={text}
          scope={referenceScope}
          onOpenFile={onOpenFile}
        >
          {body}
        </ConversationReferences>
      ) : (
        <Fragment key={index}>{body}</Fragment>
      );
    }
    if (data && mediaPart) {
      const { key, kind, source } = mediaPart;
      return (
        <MediaBlock
          key={key}
          block={data}
          kind={kind}
          source={source}
          onOpenFile={onOpenFile}
        />
      );
    }
    return <pre key={index}>{JSON.stringify(block, null, 2) ?? ""}</pre>;
  };
  if (user)
    return (
      <UserMessageParts
        foldable={foldable}
        parts={blocks}
        blockOf={(block) => block}
        render={renderBlock}
      />
    );
  const getMediaPart = createMediaPart();
  return (
    <>
      {blocks.map((block, index) =>
        renderBlock(block, index, getMediaPart(block, index)),
      )}
    </>
  );
}
