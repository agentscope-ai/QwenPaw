import type { AgentArtifact } from "../../api/modules/artifacts";
import type { DeliveredArtifact } from "./deliveredArtifacts";

const PREFIX = "#qwenpaw-artifact-download=";
const AMBIGUOUS_PREFIX = "#qwenpaw-artifact-ambiguous=";

function safeFilename(path: string): string | null {
  try {
    const decoded = decodeURIComponent(path);
    if (/[\\\x00-\x1f]/.test(decoded)) return null;
    const segments = decoded.split("/");
    if (
      segments.some(
        (segment) => !segment || segment === "." || segment === "..",
      )
    )
      return null;
    return segments[segments.length - 1] ?? null;
  } catch {
    return null;
  }
}

/** Only turn model sandbox links into references, never into server file paths. */
export function normalizeSandboxArtifactLinks(
  markdown: string,
  delivered: DeliveredArtifact[] = [],
): string {
  return markdown
    .split(/(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)/g)
    .map((part, index) =>
      index % 2
        ? part
        : part
            .replace(
              /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/gi,
              (original, label: string, href: string) => {
                if (
                  !/(下载|download)/i.test(label) ||
                  !/\.[a-z0-9]{2,5}(?:\?|$)/i.test(href)
                )
                  return original;
                const matches = delivered.filter((item) => {
                  const stem = item.name
                    .replace(/\.[^.]+$/, "")
                    .replace(/[_-]\d{4}-\d{2}-\d{2}$/, "");
                  return stem.length >= 3 && label.includes(stem);
                });
                return matches.length === 1 && matches[0].url
                  ? `[${label}](${matches[0].url})`
                  : original;
              },
            )
            .replace(
              /(\]\(\s*)sandbox:\/mnt\/data\/([^\s)]+)(\s*\))/gi,
              (original, start: string, path: string, end: string) => {
                const name = safeFilename(path);
                return name
                  ? `${start}${PREFIX}${encodeURIComponent(name)}${end}`
                  : original;
              },
            )
            .replace(
              /(\]\(\s*)#qwenpaw-artifact-download=([^\s)]+)(\s*\))/gi,
              (original, start: string, path: string, end: string) => {
                const name = safeFilename(path);
                const urls = new Set(
                  delivered
                    .filter(
                      (item) =>
                        item.name === name || (!item.name && item.url === null),
                    )
                    .map((item) => item.url),
                );
                if (urls.has(null) || urls.size > 1)
                  return `${start}${AMBIGUOUS_PREFIX}${encodeURIComponent(
                    name!,
                  )}${end}`;
                return urls.size === 1
                  ? `${start}${[...urls][0]}${end}`
                  : original;
              },
            ),
    )
    .join("");
}

export function sandboxArtifactName(href: string): string | null {
  return href.startsWith(PREFIX)
    ? safeFilename(href.slice(PREFIX.length))
    : null;
}

export function ambiguousArtifactName(href: string): string | null {
  return href.startsWith(AMBIGUOUS_PREFIX)
    ? safeFilename(href.slice(AMBIGUOUS_PREFIX.length))
    : null;
}

export function uniqueConversationArtifact(
  artifacts: AgentArtifact[],
  name: string,
  conversationId?: string,
): AgentArtifact | null {
  if (!conversationId) return null;
  // A filename alone cannot identify a version. Never let a later output
  // change the file downloaded from an older response.
  const candidates = new Map(
    artifacts
      .filter(
        (item) =>
          item.status === "active" &&
          item.conversation_id === conversationId &&
          item.original_name === name,
      )
      .map((item) => [item.id, item]),
  );
  return candidates.size === 1 ? [...candidates.values()][0] : null;
}
