import {
  createContext,
  useContext,
  useState,
  useSyncExternalStore,
} from "react";

// Live and historical bubbles can coexist on opposite sides of a portal.
// Only explicit toggles are shared. Layout measurements stay local.
export function createExpansionState() {
  const values = new Map<string, boolean>();
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    read: (id: string) => values.get(id),
    set(id: string, open: boolean) {
      if (values.get(id) === open) return;
      values.delete(id);
      values.set(id, open);
      // Keep only recent interactions in a long-running Chat visit.
      if (values.size > 512) values.delete(values.keys().next().value!);
      listeners.forEach((listener) => listener());
    },
  };
}

export const ExpansionContext = createContext<ReturnType<
  typeof createExpansionState
> | null>(null);
export const ResponseExpansionId = createContext<string | undefined>(undefined);
const empty = () => () => {};

export function useExpansion(
  id: string | string[] | undefined,
  initial: boolean,
) {
  const shared = useContext(ExpansionContext);
  const [local, setLocal] = useState<boolean | undefined>();
  // A step group may grow at either edge. Store one explicit choice on
  // a member that both the live and historical group can identify.
  const key = () =>
    Array.isArray(id)
      ? (shared && id.find((k) => shared.read(k) !== undefined)) ?? id[0]
      : id;
  const read = () => {
    const target = key();
    return target && shared ? shared.read(target) : local;
  };
  const open =
    useSyncExternalStore(shared?.subscribe ?? empty, read, read) ?? initial;
  const setOpen = (next: boolean) => {
    const target = key();
    if (target && shared) shared.set(target, next);
    else setLocal(next);
  };
  return [open, setOpen] as const;
}
