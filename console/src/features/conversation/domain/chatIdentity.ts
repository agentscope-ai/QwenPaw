import type { ChatSpec } from "../../../api/types/chat";

/** Keep the persisted key and execution tuple distinct, even for shared sessions. */
export function hasChatIdentity(chat: ChatSpec | null | undefined): boolean {
  return (
    typeof chat?.id === "string" &&
    chat.id.trim().length > 0 &&
    typeof chat.session_id === "string" &&
    chat.session_id.trim().length > 0 &&
    typeof chat.user_id === "string" &&
    typeof chat.channel === "string"
  );
}
