export type ConversationVersion = "next" | "legacy";
export const conversationVersionKey = "qwenpaw_conversation_version";

// Keep first visits on legacy until parity and browser acceptance are complete.
export const initialConversationVersion: ConversationVersion = "legacy";

export function readConversationVersion(
  fallback: ConversationVersion = initialConversationVersion,
): ConversationVersion {
  try {
    const saved = localStorage.getItem(conversationVersionKey);
    return saved === "legacy" || saved === "next" ? saved : fallback;
  } catch {
    return fallback;
  }
}

let active: (() => ConversationVersion) | undefined;

/** Navigation observes the mounted host, including unsaved session choices. */
export function bindConversationVersion(read: () => ConversationVersion) {
  active = read;
  return () => {
    if (active === read) active = undefined;
  };
}

export function getConversationNavigationVersion(): ConversationVersion {
  return active?.() ?? readConversationVersion();
}
