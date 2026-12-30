import { createContext, useContext } from "react";
import {
  createContext as createSelectorContext,
  type Context,
  useContextSelector,
} from "use-context-selector";
import { stripRouterBasename } from "../../utils/navigationMode";

interface SessionIdentity {
  currentSessionId?: string;
}

// A selector context also exposes a writable Provider, making its type
// invariant. Keep the narrower view private to the read-only selector.
const sessionSource = createContext(createSelectorContext<SessionIdentity>({}));
export const LegacySessionSource = sessionSource.Provider;

export function useLegacySessionId() {
  return useContextSelector(
    useContext(sessionSource),
    (state) => state.currentSessionId,
  );
}

export function legacySessionReader<T extends SessionIdentity>(
  source: Context<T>,
) {
  return source as unknown as Context<SessionIdentity>;
}

interface ConversationSession {
  pathname: string;
  chatId: string | null;
  runtimeSessionId: string | null;
}

let active: ConversationSession | undefined;
const listeners = new Set<() => void>();
const notify = () => listeners.forEach((listener) => listener());

/** Read-only identity owned by the mounted next route, including unresolved drafts. */
export function bindConversationSession(session: ConversationSession) {
  active = session;
  notify();
  return () => {
    if (active !== session) return;
    active = undefined;
    notify();
  };
}

export function readConversationSession() {
  if (!active) return undefined;
  if (
    typeof window === "undefined" ||
    stripRouterBasename(window.location.pathname) !== active.pathname
  )
    return null;
  return active;
}

export function subscribeConversationSession(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
