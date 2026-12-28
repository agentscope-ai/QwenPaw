import React from "react";
import { useTranslation } from "react-i18next";
import { getBrowserTitle } from "./browserTitle";
import { Globe as ChromeOutlined } from "lucide-react";
import type { ToolCallContent } from "../../shared/types";
import { ToolCardShell, DefaultBlock } from "../../shared";
import { stringifyResult } from "../../shared/utils";

/**
 * Try to extract meaningful fields from a browser tool result object.
 * Returns extracted text or null if the object doesn't have known fields.
 */
/** Unescape literal \n \t sequences that survived double-serialization. */
function unescapeLiterals(text: string): string {
  return text.replace(/\\n/g, "\n").replace(/\\t/g, "\t");
}

function extractBrowserFields(obj: Record<string, unknown>): string | null {
  const parts: string[] = [];
  if (obj.snapshot && typeof obj.snapshot === "string") {
    parts.push(unescapeLiterals(obj.snapshot));
  }
  if (obj.message && typeof obj.message === "string") {
    parts.push(obj.message);
  }
  if (obj.url && typeof obj.url === "string" && !obj.snapshot) {
    parts.push(`URL: ${obj.url}`);
  }
  return parts.length > 0 ? parts.join("\n\n") : null;
}

/**
 * Extract human-readable text from browser tool results.
 * Handles: string JSON, parsed object, MCP content blocks wrapping JSON.
 */
function formatBrowserResult(result: unknown): string {
  if (result == null) return "";

  // Case 1: result is already an object with snapshot/message/url
  if (typeof result === "object" && !Array.isArray(result)) {
    const extracted = extractBrowserFields(result as Record<string, unknown>);
    if (extracted) return extracted;
  }

  // Case 2: result is a string — try parsing as JSON
  if (typeof result === "string") {
    const trimmed = result.trim();
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        // Could be a direct object
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          const extracted = extractBrowserFields(
            parsed as Record<string, unknown>,
          );
          if (extracted) return extracted;
        }
        // Could be MCP content blocks wrapping a JSON string
        if (Array.isArray(parsed)) {
          for (const item of parsed) {
            if (item?.type === "text" && typeof item.text === "string") {
              try {
                const inner = JSON.parse(item.text);
                if (
                  inner &&
                  typeof inner === "object" &&
                  !Array.isArray(inner)
                ) {
                  const extracted = extractBrowserFields(
                    inner as Record<string, unknown>,
                  );
                  if (extracted) return extracted;
                }
              } catch {
                // text is not JSON, use it directly
              }
            }
          }
        }
      } catch {
        // not valid JSON
      }
    }
  }

  // Fallback: use stringifyResult
  return stringifyResult(result);
}

/** All tool names this card handles */
export const BROWSER_TOOL_NAMES = new Set([
  "browser_use",
  "browser_navigate",
  "navigate",
  "browser_click",
  "click",
  "browser_type",
  "type",
  "browser_snapshot",
  "snapshot",
  "browser_scroll",
  "scroll",
]);

export interface BrowserUseCardProps {
  content: ToolCallContent;
  isStreaming?: boolean;
}

const BrowserUseCard: React.FC<BrowserUseCardProps> = ({
  content,
  isStreaming,
}) => {
  const { t } = useTranslation();
  const title = getBrowserTitle(content.name, content.params || {}, t);

  if (content.status === "error") {
    return (
      <ToolCardShell
        content={content}
        isStreaming={isStreaming}
        icon={<ChromeOutlined size="1em" />}
        title={title}
      />
    );
  }

  const resultText = formatBrowserResult(content.result);

  return (
    <ToolCardShell
      content={content}
      isStreaming={isStreaming}
      icon={<ChromeOutlined size="1em" />}
      title={title}
    >
      {resultText && <DefaultBlock title="Output" content={resultText} />}
    </ToolCardShell>
  );
};

export default BrowserUseCard;
