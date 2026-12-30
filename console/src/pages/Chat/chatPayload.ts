import { chatExtensions } from "../../plugins/registry/chatExtensions";
import { ChatList } from "../../plugins/registry/slotKeys";
import {
  queueAttachments,
  type QueueAttachment,
  type QueueItemInput,
} from "../../stores/messageQueueStore";
import {
  attachClientMessageId,
  createClientMessageId,
} from "../../utils/clientMessageId";
import { formatBlockquote, toStoredName } from "./utils";

export const DEFAULT_USER_ID = "default";
export const DEFAULT_CHANNEL = "console";

type QueuedMessage = Pick<
  QueueItemInput,
  "text" | "quote" | "mentions" | "attachments" | "images" | "bizParams"
>;

// SDK request cards use query for text, including the selected excerpt.
export function queuedQuery({ text, quote }: QueuedMessage) {
  return quote
    ? [text, formatBlockquote(quote.text)].filter(Boolean).join("\n\n")
    : text;
}

// Preserve the structured references for request transforms on both paths.
export function queuedBizParams({ quote, mentions, bizParams }: QueuedMessage) {
  if (!quote && !mentions?.length) return bizParams;
  return {
    ...bizParams,
    ...(quote && { quote }),
    ...(mentions?.length && { mentions }),
  };
}

export function queuedContent(item: QueuedMessage) {
  const query = queuedQuery(item);
  return [
    ...(query.trim() ? [{ type: "text", text: query }] : []),
    ...buildAttachmentContentItems(queueAttachments(item)),
  ];
}

/** Encode the same file references for queued requests and their previews. */
function buildAttachmentContentItems(
  attachments?: QueueAttachment[],
): Array<{ type: string; [key: string]: unknown }> {
  return (attachments ?? []).map(({ url, type, name }) => {
    const storedUrl = toStoredName(url);
    if (type?.startsWith("image/")) {
      return { type: "image", image_url: storedUrl };
    }
    if (type?.startsWith("video/")) {
      return { type: "video", video_url: storedUrl };
    }
    if (type?.startsWith("audio/")) {
      return { type: "audio", data: storedUrl };
    }
    return { type: "file", file_url: storedUrl, file_name: name || "file" };
  });
}

/** SDK business parameters override the composer's default request fields. */
export function chatRequestOptions(
  context?: Record<string, unknown>,
  bizParams?: Record<string, unknown>,
) {
  return {
    ...(context && Object.keys(context).length
      ? { request_context: context }
      : {}),
    ...bizParams,
  };
}

/** Both foreground SDK sends and host background sends use this pipeline. */
export function applyChatPayloadTransforms(
  payload: Record<string, unknown>,
  agentId: string,
  clientMessageId?: string,
  transforms = chatExtensions.getListSnapshot()[
    ChatList.requestPayloadTransforms
  ],
  controls?: Record<string, unknown>,
): Record<string, unknown> {
  const frozen: Record<string, unknown> = {};
  for (const key of [
    "expected_session_backend",
    "expected_approval",
    "follows_chat_selection",
    "approval_level",
    "backend_controls",
    "qwenpaw_regenerate_from",
    "delivery_id",
  ]) {
    if (controls?.[key] !== undefined) frozen[key] = controls[key];
  }
  let requestBody = payload;
  for (const entry of transforms
    .slice()
    .sort((a, b) => (a.item.order ?? 100) - (b.item.order ?? 100))) {
    const next = entry.item.transform({
      payload: requestBody,
      sessionId: String(requestBody.session_id || ""),
      selectedAgent: agentId,
    });
    if (next && typeof next === "object") requestBody = next;
  }
  // Keep the receipt identity even when an extension replaces input records.
  if (clientMessageId && Array.isArray(requestBody.input)) {
    const input = [...requestBody.input] as Array<Record<string, unknown>>;
    for (let i = input.length - 1; i >= 0; i--) {
      if (input[i]?.role !== "user") continue;
      input[i] = attachClientMessageId(input[i], clientMessageId);
      requestBody = { ...requestBody, input };
      break;
    }
  }
  // Host approval/backend controls are frozen when the user submits. A
  // background handoff or a plugin replacement must not drop that policy.
  // Only the host says that a message follows its chat: an extension can
  // neither add that nor take it away.
  const named = requestBody.request_context;
  const existing: Record<string, unknown> =
    named && typeof named === "object" ? { ...named } : {};
  if (Object.keys(frozen).length || "follows_chat_selection" in existing) {
    delete existing.follows_chat_selection;
    requestBody = {
      ...requestBody,
      request_context: { ...existing, ...frozen },
    };
  }
  const context = requestBody.request_context as
    | Record<string, unknown>
    | undefined;
  if (context?.qwenpaw_regenerate_from && !context.delivery_id) {
    requestBody = {
      ...requestBody,
      request_context: { ...context, delivery_id: createClientMessageId() },
    };
  }
  return requestBody;
}

/** A payload transform may change the session. Only the original address
 * may receive a copy. Always replace any routing fields set by transforms. */
export function bindChatSubmission(
  body: Record<string, unknown>,
  sessionId: string | undefined,
  chatId: string | null | undefined,
  privateReplyId?: string,
  question?: string,
) {
  const expectedChatId = body.session_id === sessionId ? chatId : undefined;
  const destination = expectedChatId ? privateReplyId : undefined;
  return {
    ...body,
    expected_chat_id: expectedChatId,
    private_reply_id: destination,
    private_reply_question: destination ? question : undefined,
  };
}
