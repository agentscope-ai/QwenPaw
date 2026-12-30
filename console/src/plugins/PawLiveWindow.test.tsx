import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

afterEach(() => vi.unstubAllGlobals());

test("defaults to three routes, preserves the planner choice, and appends committed input", async () => {
  const page = vi.fn();
  const post = vi.fn(async () => undefined);
  const get = vi.fn(async () => ({
    models: [
      { provider_id: "demo", model: "image-model", provider_name: "Demo", model_name: "Vision", image_support: true },
      { provider_id: "local", model: "piccolo", provider_name: "Local", model_name: "Piccolo", image_support: false, model_type: "decision" },
    ],
    selected: null,
    planner_selected: { provider_id: "demo", model: "image-model" },
  }));
  let emit: (state: object) => void;
  const events = vi.fn(async function* (
    _path: string,
    { signal }: { signal: AbortSignal },
  ) {
    yield { event: "ready", data: '{"session_id":"input","display_id":1}' };
    let finish: () => void;
    signal.addEventListener("abort", () => finish(), { once: true });
    while (!signal.aborted) {
      const next = await new Promise<object | null>((resolve) => {
        finish = () => resolve(null);
        emit = resolve;
      });
      if (next) yield { event: "route", data: JSON.stringify(next) };
    }
  });
  vi.stubGlobal("QwenPaw", {
    host: { React },
    paw: { forApp: () => ({ api: { get, post, events }, ui: { registerPage: page } }) },
  });
  vi.stubGlobal("__TAURI_INTERNALS__", {
    metadata: { currentWindow: { label: "pawlive" } },
  });
  // @ts-ignore This plugin entry is loaded as JavaScript by the PawApp host.
  await import("../../../plugins/bundle/pawlive/ui/index.js");
  const Component = page.mock.calls[0][0].component;
  const { unmount } = render(<Component />);

  expect(events).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "开始" })).toBeDisabled();
  expect(await screen.findAllByRole("option", { name: "Demo / Vision" })).toHaveLength(1);
  expect(screen.queryByRole("combobox", { name: "视觉规划模型" })).toBeNull();
  const toggle = screen.getByRole("checkbox", { name: "启用视觉规划" });
  expect(toggle).not.toBeChecked();
  fireEvent.change(screen.getByRole("combobox", { name: "快速路由模型" }), {
    target: { value: JSON.stringify(["local", "piccolo"]) },
  });
  fireEvent.click(screen.getByRole("button", { name: "开始" }));
  expect(events).toHaveBeenCalledWith("/live", expect.objectContaining({
    body: { provider_id: "local", model: "piccolo", routing_mode: "three_routes" },
  }));
  expect(screen.getByRole("combobox", { name: "快速路由模型" })).toBeDisabled();
  const input = screen.getByRole("textbox", { name: "实时转写" });
  await waitFor(() => expect(input).not.toBeDisabled());
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "da" } });
  expect(post).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "打开日历" } });
  fireEvent.compositionEnd(input);
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post).toHaveBeenCalledWith(
    "/live/input/transcript",
    { text: "打开日历" },
    expect.objectContaining({ signal: expect.any(AbortSignal) }),
  );
  fireEvent.change(input, { target: { value: "打开日历，切到明天" } });
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  await act(async () => emit({ execution: { pending: {
    phase: "confirm_launch", action_id: 5, text_length: 9, proposed_app: "系统设置",
  } } }));
  expect(screen.getByText("是否需要 PawLive 在后台打开这个应用：系统设置")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "打开" }));
  await waitFor(() => expect(post).toHaveBeenLastCalledWith(
    "/live/input/launch-confirmation", { action_id: 5, confirmed: true },
    expect.objectContaining({ signal: expect.any(AbortSignal) }),
  ));
  const routing = { phase: "ready", source_tick: 3, latency_ms: 200 };
  await act(async () => emit({
    routing: { ...routing, text_length: 4, decision: { route: "local", action: { type: "switch_window", app: "日历" } } },
  }));
  expect(screen.queryByText("切到 日历")).toBeNull();
  for (const [decision, label] of [
    [{ route: "reply", text: "还没有执行" }, "还没有执行"],
    [{ route: "listen", until: "speech" }, "继续听"],
    [{ route: "local", action: { type: "scroll", direction: "down", unit: "page", count: 2 } }, "向下滚动 2 页"],
  ] as const) {
    await act(async () => emit({ routing: { ...routing, text_length: 9, decision } }));
    expect(screen.getByText(label)).toBeVisible();
  }
  const action = { type: "scroll", direction: "down", unit: "step", count: 1 };
  const receipt = {
    action_id: 7, action, dispatch: "sent", effect: "unverified", elapsed_ms: 18,
    target: { app: "Example", title: "Test fixture" },
  };
  await act(async () => emit({ execution: { recent: [receipt] } }));
  expect(screen.getByText("向下滚动 1 步 · 已发送 · 效果未确认")).toBeVisible();
  expect(toggle).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  await waitFor(() => expect(post).toHaveBeenLastCalledWith(
    "/live/input/stop", undefined, expect.objectContaining({ signal: expect.any(AbortSignal) }),
  ));
  expect(screen.getByText("向下滚动 1 步 · 已发送 · 效果未确认")).toBeVisible();
  await waitFor(() => expect(toggle).not.toBeDisabled());
  fireEvent.click(toggle);
  const planner = screen.getByRole("combobox", { name: "视觉规划模型" });
  expect(planner).toHaveValue(JSON.stringify(["demo", "image-model"]));
  expect(planner).not.toHaveTextContent("Piccolo");
  expect(screen.getByText(/任务窗口的画面和可用控件会发送给 Demo \/ Vision/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "开始" }));
  expect(events).toHaveBeenLastCalledWith("/live", expect.objectContaining({
    body: {
      provider_id: "local", model: "piccolo", routing_mode: "full",
      planner: { provider_id: "demo", model: "image-model" },
    },
  }));
  await waitFor(() => expect(screen.getByRole("textbox", { name: "实时转写" })).not.toBeDisabled());
  unmount();
  expect(events.mock.calls.every(([, options]) => options.signal.aborted)).toBe(true);
});
