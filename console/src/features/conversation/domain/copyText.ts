import { stripScrollHeadlines } from "../../../pages/Chat/headlineFilter";
import {
  extractCopyableText,
  extractUserMessageText,
  type CopyableContent,
} from "../../../pages/Chat/utils";
import type { ConversationRow } from "./conversationRows";
import type { ExecutionRecord } from "./executionRecord";

function visibleText({ role, type }: ExecutionRecord["message"]) {
  return role === "assistant" && (type === undefined || type === "message")
    ? stripScrollHeadlines
    : (text: string) => text;
}

function copyableMessage({ message }: ConversationRow["records"][number]) {
  // The viewer accepts plain strings alongside structured history blocks.
  // Normalize only visible text before using the original chat extractors.
  const { content, role } = message;
  const type = typeof message.type === "string" ? message.type : "message";
  const visible = visibleText(message);
  const blocks: CopyableContent[] = [];
  if (Array.isArray(content)) {
    for (const block of content) {
      if (typeof block === "string")
        blocks.push({ type: "text", text: visible(block) });
      else if (block?.type === "text" && typeof block.text === "string")
        blocks.push({ type: "text", text: visible(block.text) });
      else if (block?.type === "refusal" && typeof block.refusal === "string")
        blocks.push({ type: "refusal", refusal: visible(block.refusal) });
    }
  }
  return {
    role,
    type,
    content: typeof content === "string" ? visible(content) : blocks,
  };
}

export function canCopyConversationRow(row: ConversationRow): boolean {
  // A partial row may acquire text when the rest of the turn is loaded.
  return (
    row.partial ||
    row.records.some((record) => {
      const message = copyableMessage(record);
      return row.kind === "request"
        ? !!extractUserMessageText(message).trim()
        : !!extractCopyableText({ output: [message] });
    })
  );
}

export function conversationCopyText(row: ConversationRow): string {
  const messages = row.records.map(copyableMessage);
  return row.kind === "request"
    ? messages.map(extractUserMessageText).join("\n").trim()
    : extractCopyableText({ output: messages });
}

/** Copies only the provided snapshot; never implies that unloaded history is included. */
export function executionCopyText(records: readonly ExecutionRecord[]): string {
  return records
    .map(({ message }) => {
      const visible = visibleText(message);
      const blocks = Array.isArray(message.content)
        ? message.content
        : [message.content];
      return blocks
        .map((block) => {
          if (typeof block === "string") return visible(block);
          if (
            block &&
            typeof block === "object" &&
            typeof block.text === "string"
          )
            return visible(block.text);
          return JSON.stringify(block, null, 2) ?? "";
        })
        .join("\n");
    })
    .join("\n\n");
}
