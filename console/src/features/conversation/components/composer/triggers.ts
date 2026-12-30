import type { ChatTriggerCandidate } from "../../../../plugins/types/qwenpaw";
export type ComposerSuggestion = ChatTriggerCandidate & {
  /** Host check for individual suggestions from a shared provider. */
  isCurrent?(): boolean;
};

export class PendingProjectPathError extends Error {
  constructor() {
    super("Pending project path cannot be sent as a header");
  }
}

export interface ComposerTrigger {
  priority?: number;
  id: string;
  trigger: string;
  position: "start" | "word";
  acceptsQuery?(query: string): boolean;
  search(
    query: string,
    signal: AbortSignal,
  ): Promise<readonly ComposerSuggestion[]>;
}

export interface TriggerMatch {
  provider: ComposerTrigger;
  query: string;
  start: number;
  end: number;
}

/** Explicit code delimiters also apply while the user is still typing them. */
function isCodeContext(prefix: string): boolean {
  let fence: { marker: string; size: number } | undefined;
  let inline = 0;
  for (const line of prefix.split(/\r?\n/)) {
    const block = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      if (
        block &&
        block[1][0] === fence.marker &&
        block[1].length >= fence.size &&
        !block[2].trim()
      )
        fence = undefined;
      continue;
    }
    if (block && (block[1][0] === "~" || !block[2].includes("`"))) {
      fence = { marker: block[1][0], size: block[1].length };
      inline = 0;
      continue;
    }
    if (!line.trim()) inline = 0;
    for (const run of line.matchAll(/`+/g)) {
      if (inline === run[0].length) inline = 0;
      else if (!inline) {
        const escapes = line.slice(0, run.index).match(/\\+$/)?.[0].length ?? 0;
        if (escapes % 2 === 0) inline = run[0].length;
      }
    }
  }
  return Boolean(fence || inline);
}

/** Trigger priority is explicit provider order; whitespace ends a query. */
export function matchComposerTrigger(
  value: string,
  cursor: number,
  providers: readonly ComposerTrigger[],
): TriggerMatch | undefined {
  const before = value.slice(0, cursor);
  for (const provider of providers) {
    if (!provider.trigger) continue;
    let start = before.lastIndexOf(provider.trigger);
    // Embedded markers (e.g. @packages/@scope/) belong to the query.
    // Only a marker at a word boundary can start a new completion.
    if (provider.position === "word") {
      while (start > 0 && !/\s/.test(before[start - 1]))
        start = before.lastIndexOf(provider.trigger, start - 1);
    }
    if (start < 0 || (provider.position === "start" && start !== 0)) continue;
    if (isCodeContext(before.slice(0, start))) continue;
    const query = before.slice(start + provider.trigger.length);
    if (
      provider.acceptsQuery ? !provider.acceptsQuery(query) : /\s/.test(query)
    )
      continue;
    return { provider, query, start, end: cursor };
  }
  return undefined;
}

export function applyComposerSuggestion(
  value: string,
  match: TriggerMatch,
  item: ComposerSuggestion,
) {
  return {
    value:
      value.slice(0, match.start) + item.insertText + value.slice(match.end),
    cursor: match.start + item.insertText.length,
  };
}
