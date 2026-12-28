import { useLayoutEffect, useRef } from "react";
import type { PluginViewMode } from "./components/PluginViewToggle";

interface Snapshot {
  id: string;
  index: number;
  offset: number;
  search: string;
  filter: string;
  viewMode: PluginViewMode;
}
// Keep browsing context in this tab only. Never put search text in the URL.
const entries = new Map<string, Snapshot>();
export function savePluginReturn(key: string, snapshot: Snapshot) {
  entries.delete(key);
  entries.set(key, snapshot);
  if (entries.size > 20) entries.delete(entries.keys().next().value!);
}
export function getPluginReturn(key?: string, fallback?: string) {
  return (
    (key ? entries.get(key) : undefined) ??
    (fallback ? entries.get(fallback) : undefined)
  );
}
function viewport(node: HTMLElement) {
  for (let parent = node.parentElement; parent; parent = parent.parentElement) {
    if (
      parent.scrollHeight > parent.clientHeight &&
      /auto|scroll/.test(getComputedStyle(parent).overflowY)
    )
      return parent;
  }
  return document.documentElement;
}
function offset(node: HTMLElement, host: HTMLElement) {
  return (
    node.getBoundingClientRect().top -
    (host === document.documentElement ? 0 : host.getBoundingClientRect().top)
  );
}
export function usePluginReturn(
  snapshot: Snapshot | undefined,
  ready: boolean,
  refresh?: React.RefObject<HTMLButtonElement>,
) {
  const root = useRef<HTMLDivElement>(null);
  const pending = useRef(snapshot);
  useLayoutEffect(() => {
    const item = pending.current;
    const container = root.current;
    if (!item || !container) return;
    const cancel = () => {
      pending.current = undefined;
    };
    const events = ["wheel", "pointerdown", "touchstart", "keydown"] as const;
    for (const event of events) window.addEventListener(event, cancel, true);
    let frame = 0;
    if (ready)
      frame = requestAnimationFrame(() => {
        if (!pending.current) return;
        const buttons = Array.from(
          container.querySelectorAll<HTMLButtonElement>(
            "button[data-plugin-anchor]",
          ),
        );
        const target =
          buttons.find((b) => b.dataset.pluginAnchor === item.id) ??
          buttons[Math.min(item.index, buttons.length - 1)];
        if (!target) {
          const clear = container.querySelector<HTMLButtonElement>(
            "button[data-plugin-clear]",
          );
          const fallback = clear ?? refresh?.current;
          if (fallback) {
            fallback.focus();
            cancel();
          }
          return;
        }
        const host = viewport(target);
        host.scrollTop += offset(target, host) - item.offset;
        (target.disabled ? refresh?.current : target)?.focus({
          preventScroll: true,
        });
        cancel();
      });
    return () => {
      cancelAnimationFrame(frame);
      for (const event of events)
        window.removeEventListener(event, cancel, true);
    };
  }, [ready, snapshot, refresh]);
  function remember(key: string, state: Omit<Snapshot, "index" | "offset">) {
    const buttons = Array.from(
      root.current?.querySelectorAll<HTMLButtonElement>(
        "button[data-plugin-anchor]",
      ) ?? [],
    );
    const index = buttons.findIndex((b) => b.dataset.pluginAnchor === state.id);
    const target = buttons[index];
    if (target)
      savePluginReturn(key, {
        ...state,
        index,
        offset: offset(target, viewport(target)),
      });
  }
  return { root, remember };
}
