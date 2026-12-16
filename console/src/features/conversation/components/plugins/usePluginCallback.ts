import { useLayoutEffect, useMemo } from "react";
import {
  chatExtensions,
  type ChatScalarSnapshot,
} from "../../../../plugins/registry/chatExtensions";
import type { ChatCardItem } from "../../../../plugins/registry/types";

type Callback<T> = (input: T) => void;

/** A retained callback belongs to one uninterrupted enabled registration. */
export function usePluginCallback<T>(
  owner: ChatCardItem | NonNullable<ChatScalarSnapshot["welcome.render"]>,
  callback: Callback<T> | undefined,
): Callback<T> {
  const enabled = !!callback;
  const handle = useMemo(() => {
    let current: Callback<T> | undefined;
    return {
      bind(next: Callback<T> | undefined) {
        current = next;
      },
      invoke(input: T) {
        if (!enabled || !current) return;
        // A registration can change synchronously before React commits.
        if ("cardName" in owner) {
          const winner = [...chatExtensions.getListSnapshot().cards]
            .reverse()
            .find(({ item }) => item.cardName === owner.cardName);
          if (winner?.item !== owner) return;
        } else if (
          chatExtensions.getScalarSnapshot()["welcome.render"] !== owner
        ) {
          return;
        }
        current(input);
      },
    };
  }, [enabled, owner]);
  useLayoutEffect(() => {
    handle.bind(callback);
    return () => handle.bind(undefined);
  }, [handle, callback]);
  return handle.invoke;
}
