export interface ConversationScope {
  agentId: string;
  chatId: string;
}

export type ConversationOperation =
  | "agent-settings"
  | "settings"
  | "record"
  | "upload"
  | "prepare"
  | "create"
  | "submit"
  | "steer"
  | "approval"
  | "tool-control"
  | "stop"
  | "resume";

interface Lease {
  release(): void;
}

export interface SwitchPermit extends Lease {
  isCurrent(): boolean;
}

const scopeKey = (scope: ConversationScope) =>
  JSON.stringify([scope.agentId, scope.chatId]);

/** Local admission only. A permit does not establish backend idleness. */
export function createActivityGate() {
  const operations = new Map<string, Map<symbol, ConversationOperation>>();
  let switching: { key: string; token: symbol } | undefined;
  const listeners = new Set<() => void>();
  let revision = 0;

  const notify = () => {
    revision += 1;
    // A failing observer must not strand a lease before its owner receives it.
    for (const listener of [...listeners]) {
      if (!listeners.has(listener)) continue;
      try {
        listener();
      } catch (error) {
        console.error("Conversation activity observer failed", error);
      }
    }
  };

  const agentOperations = (agentId: string): ConversationOperation[] =>
    [...operations].flatMap(([key, active]) =>
      JSON.parse(key)[0] === agentId ? [...active.values()] : [],
    );

  return {
    getAgentOperations: agentOperations,
    hasPendingSettings(scope: ConversationScope) {
      return (
        [...(operations.get(scopeKey(scope))?.values() ?? [])].includes(
          "settings",
        ) || agentOperations(scope.agentId).includes("agent-settings")
      );
    },
    subscribe(listener: () => void) {
      const subscription = () => listener();
      listeners.add(subscription);
      return () => {
        listeners.delete(subscription);
      };
    },
    getRevision: () => revision,
    isFrozen: () => switching !== undefined,
    getOperations(scope: ConversationScope): readonly ConversationOperation[] {
      return [...(operations.get(scopeKey(scope))?.values() ?? [])];
    },
    begin(
      scope: ConversationScope,
      operation: ConversationOperation,
    ): Lease | null {
      const key = scopeKey(scope);
      // A version switch freezes new commands across the outgoing page.
      if (switching) return null;
      const activeAgent = agentOperations(scope.agentId);
      if (operation === "agent-settings") {
        if (activeAgent.some((active) => active !== "upload")) return null;
      } else if (
        activeAgent.includes("agent-settings") &&
        [
          "prepare",
          "create",
          "submit",
          "steer",
          "approval",
          "tool-control",
          "settings",
        ].includes(operation)
      )
        return null;
      const token = Symbol(operation);
      const active = operations.get(key) ?? new Map();
      active.set(token, operation);
      operations.set(key, active);
      notify();
      return {
        release() {
          const current = operations.get(key);
          if (!current?.delete(token)) return;
          if (current.size === 0) operations.delete(key);
          notify();
        },
      };
    },
    tryFreeze(scope: ConversationScope): SwitchPermit | null {
      const key = scopeKey(scope);
      if (
        switching ||
        operations.get(key)?.size ||
        agentOperations(scope.agentId).includes("agent-settings")
      )
        return null;
      const token = Symbol("switch");
      switching = { key, token };
      notify();
      return {
        isCurrent: () => switching?.token === token,
        release() {
          if (switching?.token !== token) return;
          switching = undefined;
          notify();
        },
      };
    },
  };
}

export const conversationActivity = createActivityGate();

/** Keep admission closed until the operation's promise settles. */
export function trackConversationOperation<Args extends unknown[], Result>(
  getScope: () => ConversationScope,
  operation: ConversationOperation,
  action: (...args: Args) => Promise<Result>,
): (...args: Args) => Promise<Result> {
  return async (...args) => {
    const lease = conversationActivity.begin(getScope(), operation);
    if (!lease) {
      throw new DOMException("Conversation version is switching", "AbortError");
    }
    try {
      return await action(...args);
    } finally {
      lease.release();
    }
  };
}
