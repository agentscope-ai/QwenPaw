import type { ChatUserMessagePage } from "../../../api/types/chat";
import type { ConversationRef } from "../domain/history";

import type { UserMessageIndexSource } from "../transport/history";

export interface UserMessageIndexSnapshot {
  page?: ChatUserMessagePage;
  loading: boolean;
  error?: unknown;
}

/** Lightweight directory, loaded on demand independently of message bodies. */
export function createUserMessageIndex(
  scope: ConversationRef,
  source: UserMessageIndexSource,
) {
  const target = Object.freeze({ ...scope });
  let snapshot: UserMessageIndexSnapshot = { loading: false };
  let current: AbortController | undefined;
  let disposed = false;
  const cursors = new Set<string>();
  const listeners = new Set<() => void>();
  const publish = (next: UserMessageIndexSnapshot) => {
    snapshot = next;
    listeners.forEach((listener) => listener());
  };
  async function load(older: boolean) {
    if (disposed) return;
    const previous = snapshot;
    const before = older ? previous.page?.next_before : undefined;
    if (older && (current || !previous.page?.has_more || !before)) return;
    current?.abort();
    const controller = new AbortController();
    current = controller;
    // Keep the retry control mounted until the replacement page arrives.
    publish({ ...previous, loading: true });
    try {
      const page = await source.readPage(
        target,
        controller.signal,
        before ?? undefined,
      );
      if (disposed || current !== controller || controller.signal.aborted)
        return;
      if (
        older &&
        (!page.snapshot ||
          previous.page?.snapshot !== page.snapshot ||
          previous.page.migration_pending ||
          page.migration_pending)
      )
        throw new Error(
          "User-message index changed; refresh before loading more",
        );
      if (page.has_more) {
        const next = page.next_before;
        if (typeof next !== "string" || !next.trim())
          throw new Error("Missing user-message index cursor");
        if (older && cursors.has(next)) {
          // A cycle is not a final page. Keep verified rows and offer a fresh read.
          publish({
            page: { ...previous.page!, has_more: false, next_before: null },
            error: new Error("Repeated user-message index cursor"),
            loading: false,
          });
          return;
        }
      }
      // A refresh reads only the newest page. Keep verified older pages
      // and their continuation when the immutable suffix still matches.
      const prior = previous.page;
      if (
        !older &&
        page.has_more &&
        page.snapshot &&
        prior &&
        !previous.error &&
        !page.migration_pending &&
        !prior.migration_pending &&
        prior.snapshot === page.snapshot &&
        page.items.length &&
        prior.items.length > page.items.length &&
        page.items.every(
          (item, i) =>
            item.message_id ===
            prior.items[prior.items.length - page.items.length + i].message_id,
        )
      ) {
        publish({ page: prior, loading: false });
        return;
      }
      // Only server identity is used. Equal previews remain separate entries.
      const items = older
        ? [
            ...new Map(
              [...page.items, ...previous.page!.items].map((item) => [
                item.message_id,
                item,
              ]),
            ).values(),
          ]
        : page.items;
      if (!older) cursors.clear();
      if (page.has_more && page.next_before) cursors.add(page.next_before);
      publish({
        page: {
          ...page,
          items,
          total: page.total ?? (older ? previous.page?.total : undefined),
        },
        loading: false,
      });
    } catch (error) {
      if (disposed || current !== controller || controller.signal.aborted)
        return;
      publish({ ...previous, loading: false, error });
    } finally {
      if (current === controller) current = undefined;
    }
  }
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh: () => load(false),
    loadOlder: () => load(true),
    dispose() {
      disposed = true;
      current?.abort();
      listeners.clear();
    },
  };
}
