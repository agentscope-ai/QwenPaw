import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { createConversationActivation } from "../runtime/activation";
import { useSteerSync } from "./useSteerSync";
afterEach(() => vi.useRealTimers());
it("bounds failed background checks, wakes on focus, and stops when its view leaves", async () => {
  vi.useFakeTimers();
  const refreshSteer = vi.fn().mockResolvedValue(undefined);
  const remove = vi.fn();
  const activation = {
    refreshSteer,
    subscribe: vi.fn(() => remove),
    getSnapshot: () => ({
      conversation: {
        execution: { connection: "disconnected", tracking: "none" },
        steer: {
          pending: { receipt: { client_message_id: "id" } },
          receipts: [],
        },
      },
    }),
  } as unknown as ReturnType<typeof createConversationActivation>;
  const view = renderHook(
    ({ enabled }) => useSteerSync(activation, enabled, "chat"),
    { initialProps: { enabled: false } },
  );
  expect(refreshSteer).not.toHaveBeenCalled();
  view.rerender({ enabled: true });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(20000);
  });
  expect(refreshSteer).toHaveBeenCalledTimes(3);
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
  });
  expect(refreshSteer).toHaveBeenCalledTimes(4);
  view.unmount();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(20000);
    window.dispatchEvent(new Event("focus"));
  });
  expect(refreshSteer).toHaveBeenCalledTimes(4);
  expect(remove).toHaveBeenCalledOnce();
});
