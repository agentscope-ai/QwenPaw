import { useSyncExternalStore } from "react";

export type ContentWidth = "standard" | "wide" | "full";
const WIDTH_KEY = "qwenpaw_chat_width";
const CHAT_WIDE_MODE_STORAGE_KEY = "qwenpaw_chat_wide_mode";
export const CHAT_WIDE_MODE_CHANGE_EVENT = "qwenpaw:chat-wide-mode-change";

export function getChatWidth(): ContentWidth {
  try {
    const width = localStorage.getItem(WIDTH_KEY);
    if (width === "standard" || width === "wide" || width === "full") {
      return width;
    }
    return localStorage.getItem(CHAT_WIDE_MODE_STORAGE_KEY) === "true"
      ? "full"
      : "standard";
  } catch {
    return "standard";
  }
}

export function getChatWideModePreference(): boolean {
  return getChatWidth() !== "standard";
}

function subscribe(listener: () => void) {
  window.addEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, listener);
  window.addEventListener("storage", listener);
  return () => {
    window.removeEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, listener);
    window.removeEventListener("storage", listener);
  };
}

export function useChatWidth() {
  return useSyncExternalStore(
    subscribe,
    getChatWidth,
    () => "standard" as const,
  );
}

export function setChatWideModePreference(enabled: boolean): void {
  setChatWidth(enabled ? "full" : "standard");
}

export function setChatWidth(width: ContentWidth): void {
  try {
    localStorage.setItem(WIDTH_KEY, width);
    if (width !== "standard") {
      localStorage.setItem(CHAT_WIDE_MODE_STORAGE_KEY, "true");
    } else {
      localStorage.removeItem(CHAT_WIDE_MODE_STORAGE_KEY);
    }
  } catch {
    // storage unavailable
  }

  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(CHAT_WIDE_MODE_CHANGE_EVENT));
  }
}
