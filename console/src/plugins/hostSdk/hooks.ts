import { useSyncExternalStore } from "react";
import {
  useLegacySessionId,
  readConversationSession,
  subscribeConversationSession,
} from "./conversationSession";
/**
 * hostSdk/hooks.ts — React hooks exposed on `window.QwenPaw.host.*`.
 *
 * Plugin components call these inside the host React tree. Session identity
 * comes from the mounted next route or, for legacy pages, the SDK context.
 */
import { useTranslation } from "react-i18next";
import { useTheme as useThemeCtx } from "../../contexts/ThemeContext";
import { useAgentStore } from "../../stores/agentStore";
import sessionApi from "../../pages/Chat/sessionApi";
import { stripRouterBasename } from "../../utils/navigationMode";
import { getSessionIdFromPath } from "../../utils/sessionRoute";
import { getPawAppIdFromPath } from "../pawapp-sdk/context";

export type HostThemeMode = "light" | "dark";

export interface HostAgentInfo {
  id: string;
}

export interface HostSessionInfo {
  id: string;
}

export function useHostTheme(): HostThemeMode {
  return useThemeCtx().isDark ? "dark" : "light";
}

export function useHostLocale(): string {
  return useTranslation().i18n.language;
}

export function useHostSelectedAgent(): HostAgentInfo {
  const id = useAgentStore((s) => s.selectedAgent) ?? "default";
  return { id };
}

/** The hook exposes the current UI session identity (canonical chat ID). */
export function useHostCurrentSession(): HostSessionInfo | null {
  const legacyId = useLegacySessionId();
  const conversation = useSyncExternalStore(
    subscribeConversationSession,
    readConversationSession,
    () => undefined,
  );
  if (conversation !== undefined)
    return conversation?.chatId ? { id: conversation.chatId } : null;
  return legacyId ? { id: legacyId } : null;
}

export function getSelectedAgentId(): string {
  return useAgentStore.getState().selectedAgent ?? "default";
}

/** Preserve the imperative API contract: the backend runtime session ID. */
export function getCurrentSessionId(): string | null {
  if (typeof window === "undefined") return null;
  const conversation = readConversationSession();
  if (conversation !== undefined) return conversation?.runtimeSessionId ?? null;
  const routeChatId = getSessionIdFromPath(
    stripRouterBasename(window.location.pathname),
  );
  if (routeChatId) {
    return sessionApi.getSessionIdentity(routeChatId).sessionId || null;
  }

  const appId = getPawAppIdFromPath(window.location.pathname);
  if (!appId || !sessionApi.lastActiveChatId) return null;
  const sessionId =
    sessionApi.getSessionIdentity(sessionApi.lastActiveChatId).sessionId || "";
  const namespace = `pawapp:${appId}`;
  return sessionId === namespace || sessionId.startsWith(`${namespace}:`)
    ? sessionId
    : null;
}
