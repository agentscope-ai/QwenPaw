import { chatApi } from "../../../api/modules/chat";

export type MediaKind = "image" | "audio" | "video" | "file";

function firstFilename(...values: unknown[]) {
  return values.find(
    (value): value is string => typeof value === "string" && !!value.trim(),
  );
}

/** Preserve raw attachment paths for plugins and workspace preview. */
export function conversationFileFields(block: Record<string, unknown>) {
  const source =
    block.source && typeof block.source === "object"
      ? (block.source as Record<string, unknown>)
      : undefined;
  // Older history can carry the stored path only in file_id.
  return {
    url: block.file_url || source?.url || block.url || block.file_id,
    name: firstFilename(
      block.file_name,
      block.fileName,
      block.filename,
      block.name,
    ),
    size: block.file_size,
  };
}

export function conversationMediaUrl(
  raw: string,
  kind: MediaKind,
): string | undefined {
  const value = raw.trim();
  if (!value) return;
  if (/^https?:\/\//i.test(value)) return value;
  if (value.startsWith("data:")) {
    if (kind !== "file" && value.startsWith(`data:${kind}/`)) return value;
    return;
  }
  let path = value;
  if (path.startsWith("file://")) {
    try {
      path = decodeURIComponent(path.slice(7));
    } catch {
      return;
    }
  } else if (/^[a-z][a-z\d+.-]*:/i.test(path) && !/^[a-z]:[\\/]/i.test(path))
    return;
  // The preview endpoint resolves absolute paths; uploaded URLs already carry one.
  // Reject isolated UTF-16 surrogates before encoding a history path. With
  // Unicode matching, valid pairs (e.g. an emoji) remain a single code point.
  if (/[\uD800-\uDFFF]/u.test(path)) return;
  if (
    path
      .replace(/\\/g, "/")
      .split("/")
      .some((segment) => segment === "." || segment === "..")
  )
    return;
  const encoded = path
    .replace(/\\/g, "/")
    .split("/")
    .map(encodeURIComponent)
    .join("/");
  return chatApi.filePreviewUrl(encoded);
}

// A structured document has bytes, not a workspace path. Keep the download
// separate from preview URLs and never navigate to a supplied MIME type.
function inlineDocumentDownload(data: string) {
  const bytes = data.replace(/[\t\n\f\r ]/g, "");
  const padding = bytes.endsWith("==") ? 2 : bytes.endsWith("=") ? 1 : 0;
  if (
    (padding ? bytes.length % 4 !== 0 : bytes.length % 4 === 1) ||
    /[^a-zA-Z0-9+/]/.test(bytes.slice(0, bytes.length - padding))
  )
    return;
  return `data:application/octet-stream;base64,${bytes}`;
}

/** Keep stored paths in history but give media renderers a usable source. */
export function conversationMediaSource(
  block: Record<string, unknown>,
  kind: MediaKind,
) {
  const source =
    block.source && typeof block.source === "object"
      ? (block.source as Record<string, unknown>)
      : undefined;
  const file = kind === "file" ? conversationFileFields(block) : undefined;
  let inlineDownload: string | undefined;
  let raw = file
    ? file.url
    : block[`${kind}_url`] ||
      (kind === "audio" ? block.data : undefined) ||
      source?.url ||
      block.url;
  if (
    source?.type === "base64" &&
    typeof source.data === "string" &&
    typeof source.media_type === "string"
  ) {
    raw = `data:${source.media_type};base64,${source.data}`;
    if (file && source.media_type.includes("/"))
      inlineDownload = inlineDocumentDownload(source.data);
  }
  // Only the audio data field can contain bare Base64. An extensionless
  // locator such as /media/voice also matches the Base64 alphabet.
  if (
    kind === "audio" &&
    !block.audio_url &&
    raw === block.data &&
    typeof raw === "string" &&
    typeof block.format === "string" &&
    /^[a-z\d]+$/i.test(block.format) &&
    /^[a-z\d+/=\s]+$/i.test(raw) &&
    !raw.includes(".")
  )
    raw = `data:audio/${block.format};base64,${raw}`;
  const url =
    typeof raw === "string" ? conversationMediaUrl(raw, kind) : undefined;
  const name = file
    ? file.name
    : firstFilename(
        block.filename,
        block.file_name,
        block.fileName,
        block.name,
      );
  return { raw, url, file, name, inlineDownload };
}
