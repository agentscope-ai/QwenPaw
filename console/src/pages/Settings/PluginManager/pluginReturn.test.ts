import { it, expect, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import {
  savePluginReturn,
  getPluginReturn,
  usePluginReturn,
} from "./pluginReturn";
const item = {
  id: "b",
  index: 1,
  offset: 30,
  search: "query",
  filter: "all",
  viewMode: "list" as const,
};
it("scopes filter and view to the originating entry", () => {
  savePluginReturn("first", item);
  expect(getPluginReturn("first")).toEqual(item);
  expect(getPluginReturn("other")).toBeUndefined();
  expect(getPluginReturn("other", "first")).toEqual(item);
  savePluginReturn("other", { ...item, search: "second" });
  expect(getPluginReturn("other", "first")?.search).toBe("second");
});
it.each([
  "restore",
  "removed",
  "interrupted",
  "empty",
  "noPlugins",
  "disabled",
])("resumes only after data arrives: %s", (mode) => {
  vi.useFakeTimers();
  const node = document.createElement("div");
  document.body.append(node);
  node.style.overflowY = "auto";
  Object.defineProperty(node, "scrollHeight", { value: 900 });
  const button = document.createElement("button");
  if (mode === "empty") button.dataset.pluginClear = "true";
  else if (mode !== "noPlugins")
    button.dataset.pluginAnchor = mode === "removed" ? "neighbor" : "b";
  button.getBoundingClientRect = () => ({ top: 150 }) as DOMRect;
  node.append(button);
  const fallback = document.createElement("button");
  if (mode === "disabled") {
    button.disabled = true;
    node.append(fallback);
  }
  const h = renderHook(
    (ready: boolean) =>
      usePluginReturn(item, ready, {
        current: mode === "disabled" ? fallback : button,
      }),
    {
      initialProps: false,
    },
  );
  try {
    Object.assign(h.result.current.root, { current: node });
    h.rerender(false);
    h.rerender(true);
    if (mode === "interrupted") window.dispatchEvent(new Event("wheel"));
    vi.advanceTimersByTime(50);
    expect(node.scrollTop).toBe(
      mode === "interrupted" || mode === "empty" || mode === "noPlugins"
        ? 0
        : 120,
    );
    if (mode === "disabled") expect(document.activeElement).toBe(fallback);
    else expect(document.activeElement === button).toBe(mode !== "interrupted");
  } finally {
    h.unmount();
    node.remove();
    vi.useRealTimers();
  }
});
