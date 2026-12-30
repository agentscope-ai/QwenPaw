import { parseDocument } from "yaml";
import { caseFold } from "unicode-case-folding";
import { memoryTagYamlScalars } from "./memoryTagYaml";

export interface FrontmatterEntry {
  key: string;
  value: string;
}

export interface ParsedMarkdownFrontmatter {
  body: string;
  entries: FrontmatterEntry[];
}

const FRONTMATTER_PATTERN = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/;
// Python str.split() whitespace, including NEL and U+001C..U+001F.
const TAG_WHITESPACE =
  // eslint-disable-next-line no-control-regex
  /[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/u;

/** Split a leading YAML frontmatter block from the Markdown body. */
export function parseMarkdownFrontmatter(
  content: string,
): ParsedMarkdownFrontmatter {
  const match = FRONTMATTER_PATTERN.exec(content);
  if (!match) return { body: content, entries: [] };

  const entries: FrontmatterEntry[] = [];
  for (const line of match[1].split(/\r?\n/)) {
    const separator = line.indexOf(":");
    if (separator > 0 && !/^(?:\s|- )/.test(line)) {
      entries.push({
        key: line.slice(0, separator).trim(),
        value: line.slice(separator + 1).trim(),
      });
    } else if (entries.length && line.trim()) {
      const entry = entries[entries.length - 1];
      entry.value = [entry.value, line.trim()].filter(Boolean).join("\n");
    }
  }

  return { body: content.slice(match[0].length), entries };
}

/** Remove YAML frontmatter from the beginning of a Markdown string. */
export const stripFrontmatter = (content: string): string =>
  parseMarkdownFrontmatter(content).body;

/** Read the indexed tag list while retaining the source's display casing. */
export function parseMemoryTags(content: string): string[] {
  const block = FRONTMATTER_PATTERN.exec(content)?.[1];
  if (!block) return [];
  try {
    const document = parseDocument(block, {
      version: "1.1",
      customTags: memoryTagYamlScalars,
      intAsBigInt: true,
      uniqueKeys: false,
    });
    if (document.errors.length) return [];
    const value: unknown = document.toJS({ maxAliasCount: 50 })?.memory_tags;
    if (!Array.isArray(value)) return [];
    const seen = new Set<string>();
    const tags: string[] = [];
    for (const item of value) {
      if (typeof item !== "string" && typeof item !== "bigint") continue;
      const tag = String(item).split(TAG_WHITESPACE).filter(Boolean).join("_");
      if (!tag || [...tag].length > 64 || !/[\p{L}\p{N}]/u.test(tag)) continue;
      const key = caseFold(tag);
      if (seen.has(key)) continue;
      seen.add(key);
      tags.push(tag);
      if (tags.length === 3) break;
    }
    return tags;
  } catch {
    return [];
  }
}

/**
 * Escape single `~` characters so marked-based renderers do not treat them
 * as strikethrough delimiters. GFM strikethrough requires `~~text~~`, but
 * marked's `del` rule also accepts a single `~`, which swallows numeric
 * ranges such as `600~1500 t/s` when two of them appear in one message.
 * Fenced/indented code blocks (including inside blockquotes), inline code
 * spans, bare URLs, link destinations, existing `~~` pairs and
 * already-escaped `\~` are left untouched.
 */
export function escapeSingleTildes(content: string): string {
  if (!content.includes("~")) return content;
  let fenceChar = "";
  let fenceLength = 0;
  return content
    .split("\n")
    .map((line) => {
      // Fences may be nested in a blockquote or list item; strip those
      // markers before looking for the fence itself.
      const stripped = line.replace(/^ {0,3}(?:>\s?)+/, "").replace(/^ {0,3}[-*+]\s+/, "");
      const fence = /^ {0,3}(`{3,}|~{3,})/.exec(stripped);
      if (fence) {
        const marker = fence[1];
        if (!fenceChar) {
          fenceChar = marker[0];
          fenceLength = marker.length;
        } else if (
          marker[0] === fenceChar &&
          marker.length >= fenceLength &&
          /^ {0,3}(`{3,}|~{3,})\s*$/.test(stripped)
        ) {
          fenceChar = "";
          fenceLength = 0;
        }
        return line;
      }
      if (fenceChar) return line;
      // Indented code blocks (also inside a blockquote, where the indent
      // follows the `>` markers) are literal text, e.g. `cd ~/demo`.
      if (/^(?: {4}|\t)/.test(line) || /^ {0,3}(?:>\s?)+(?: {4}|\t)/.test(line)) {
        return line;
      }
      return escapeSingleTildesInLine(line);
    })
    .join("\n");
}

function escapeSingleTildesInLine(line: string): string {
  let result = "";
  let lastIndex = 0;
  // Inline code, bare URLs, link destinations and HTML tags keep their
  // tildes verbatim: escaping `https://example.org/~alice` would change
  // the actual link target.
  const protectedSpan =
    /(`+)[\s\S]*?\1|https?:\/\/[^\s<>()[\]]+|www\.[^\s<>()[\]]+|\]\([^)]*\)|<[^>\s][^>]*>/g;
  let match: RegExpExecArray | null;
  while ((match = protectedSpan.exec(line)) !== null) {
    result += escapeTildes(line.slice(lastIndex, match.index));
    result += match[0];
    lastIndex = match.index + match[0].length;
  }
  result += escapeTildes(line.slice(lastIndex));
  return result;
}

function escapeTildes(text: string): string {
  return text.replace(/(^|[^\\~])~(?![~])/g, "$1\\~");
}
