import { ConversationPluginSurface } from "../components/plugins/ConversationChrome";
import { createElement, useMemo } from "react";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { useChatListSnapshot } from "../../../plugins/registry/useChatExtensions";
import type { ChatTriggerScope } from "../../../plugins/types/qwenpaw";
import type {
  ComposerTrigger,
  ComposerSuggestion,
} from "../components/composer/triggers";

// A plugin may expose lazy properties. Read each displayed field once so
// one failed candidate cannot remove the rest of the keyboard choices.
function pluginCandidate(
  candidate: ComposerSuggestion,
  entry: { pluginId: string },
): ComposerSuggestion[] {
  try {
    const { id, insertText, label, description, continueQuery } = candidate;
    if (typeof id !== "string" || typeof insertText !== "string") return [];
    const surface = { entry, field: "sender.triggers" };
    return [
      {
        id,
        insertText,
        continueQuery,
        label: createElement(ConversationPluginSurface, {
          ...surface,
          fallback: id,
          children: label,
        }),
        description:
          description == null
            ? undefined
            : createElement(ConversationPluginSurface, {
                ...surface,
                children: description,
              }),
      },
    ];
  } catch {
    return [];
  }
}

/** Registry lifetime and displayed scope also define candidate-request lifetime. */
export function useComposerTriggers(
  base: readonly ComposerTrigger[],
  scope?: ChatTriggerScope,
) {
  const entries = useChatListSnapshot()["sender.triggers"];
  const { agentId, chatId, sessionId } = scope ?? {};
  return useMemo(() => {
    const providers = base.map((provider) => ({
      provider,
      priority: Number.isFinite(provider.priority) ? provider.priority! : 0,
    }));
    if (agentId !== undefined) {
      const context: ChatTriggerScope = Object.freeze({
        agentId,
        chatId: chatId ?? null,
        sessionId: sessionId ?? null,
      });
      for (const { registrationId, pluginId, item } of entries) {
        try {
          const { trigger, position } = item;
          if (
            typeof trigger !== "string" ||
            !trigger ||
            (position !== "start" && position !== "word") ||
            typeof item.search !== "function"
          )
            continue;
          if (item.enabled && !item.enabled(context)) continue;
          const { priority } = item;
          providers.push({
            priority: Number.isFinite(priority) ? priority! : 100,
            provider: {
              id: registrationId,
              trigger,
              position,
              ...(item.acceptsQuery
                ? {
                    acceptsQuery: (query: string) => {
                      try {
                        return item.acceptsQuery!(query);
                      } catch {
                        return false;
                      }
                    },
                  }
                : {}),
              search: async (query, signal) => {
                const items = await item.search(query, signal, context);
                signal.throwIfAborted();
                const surface = { pluginId };
                return items.flatMap((candidate) =>
                  pluginCandidate(candidate, surface),
                );
              },
            },
          });
        } catch {
          continue;
        }
      }
    }
    const triggers = providers
      .map((entry, index) => ({ ...entry, index }))
      .sort((a, b) => a.priority - b.priority || a.index - b.index)
      .map(({ provider }) => provider);
    // A registry change can precede React's commit within the same input event.
    const isCurrent = () =>
      agentId === undefined ||
      chatExtensions.getListSnapshot()["sender.triggers"] === entries;
    return { triggers, isCurrent };
  }, [base, entries, agentId, chatId, sessionId]);
}
