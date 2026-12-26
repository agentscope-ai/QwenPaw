import { createElement, type ReactNode } from "react";
import { toolCallsApi } from "../api/modules/toolCalls";
import { ToolCallControlContext } from "../components/Chat/ToolCards/shared/ToolCallControlContext";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const getInfo = vi.fn();
const getOffloadPolicy = vi.fn();
let resolvePreferred: (preferred?: string | null) => string = () =>
  "backend-sid";

vi.mock("../api/modules/toolCalls", () => ({
  toolCallsApi: {
    getInfo: (...args: unknown[]) => getInfo(...args),
    getOffloadPolicy: (...args: unknown[]) => getOffloadPolicy(...args),
  },
}));

vi.mock("../utils/resolveBackendSessionId", () => ({
  resolveBackendSessionId: (preferred?: string | null) =>
    resolvePreferred(preferred),
}));

const registerBackgroundTask = vi.fn();

vi.mock("./useBackgroundTaskWatcher", () => ({
  registerBackgroundTask: (...args: unknown[]) =>
    registerBackgroundTask(...args),
}));

vi.mock("../stores/backgroundTasksStore", () => ({
  useBackgroundTasksStore: {
    getState: () => ({ tasks: [] }),
  },
}));

import { useToolCallControl } from "./useToolCallControl";

describe("useToolCallControl", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    getInfo.mockReset();
    getOffloadPolicy.mockReset();
    registerBackgroundTask.mockReset();
    getOffloadPolicy.mockResolvedValue({ default_action: "keep_foreground" });
    resolvePreferred = (preferred?: string | null) =>
      preferred || "backend-sid";
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps killRemaining ticking after offload countdown hits zero", async () => {
    let nowMs = 0;
    vi.spyOn(performance, "now").mockImplementation(() => nowMs);

    getInfo.mockImplementation(async () => ({
      status: "running",
      offload_remaining: nowMs >= 1000 ? 0 : 1,
      kill_remaining: Math.max(0, 5 - nowMs / 1000),
    }));

    const { result } = renderHook(() =>
      useToolCallControl("backend-sid", "tc-1", true, "shell"),
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.defaultPolicy).toBe("keep_foreground");
    expect(result.current.offloadRemaining).toBe(1);
    expect(result.current.killRemaining).toBe(5);

    await act(async () => {
      nowMs += 1000;
      vi.advanceTimersByTime(1000);
    });

    // Offload window closed; kill countdown must keep ticking locally.
    expect(result.current.offloadRemaining).toBe(0);
    expect(result.current.killRemaining).not.toBeNull();
    expect(result.current.killRemaining as number).toBeLessThanOrEqual(4);

    const killAfterOffloadZero = result.current.killRemaining as number;

    await act(async () => {
      nowMs += 1000;
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });

    expect(result.current.killRemaining as number).toBeLessThan(
      killAfterOffloadZero,
    );
  });

  it("loads offload policy from settings", async () => {
    getOffloadPolicy.mockResolvedValue({ default_action: "offload" });
    getInfo.mockResolvedValue({
      status: "running",
      offload_remaining: 20,
      kill_remaining: null,
    });

    const { result } = renderHook(() =>
      useToolCallControl("backend-sid", "tc-2", true),
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.defaultPolicy).toBe("offload");
  });

  it("retries getInfo after session id becomes available", async () => {
    let mappedSid = "";
    resolvePreferred = () => mappedSid;

    getInfo.mockImplementation(async (sid: string) => {
      if (sid !== "backend-ready") return null;
      return {
        status: "running",
        offload_remaining: 12,
        kill_remaining: 40,
      };
    });

    const { result } = renderHook(() =>
      useToolCallControl("", "tc-retry", true, "shell"),
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.offloadRemaining).toBeNull();
    expect(getInfo).not.toHaveBeenCalled();

    mappedSid = "backend-ready";

    await act(async () => {
      vi.advanceTimersByTime(250);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(getInfo).toHaveBeenCalledWith("backend-ready", "tc-retry");
    expect(result.current.offloadRemaining).toBe(12);
    expect(result.current.killRemaining).toBe(40);
  });

  it("does not register foreground completions into the bg task panel", async () => {
    getInfo.mockResolvedValue({
      status: "completed",
      offload_remaining: null,
      kill_remaining: null,
      offload_reason: null,
    });

    const { rerender } = renderHook(
      ({ calling }: { calling: boolean }) =>
        useToolCallControl("backend-sid", "tc-fg", calling, "shell"),
      { initialProps: { calling: true } },
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    await act(async () => {
      rerender({ calling: false });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(registerBackgroundTask).not.toHaveBeenCalled();
  });

  it("does not auto-open the control panel before min foreground runtime", async () => {
    let nowMs = 0;
    vi.spyOn(performance, "now").mockImplementation(() => nowMs);

    getInfo.mockResolvedValue({
      status: "running",
      offload_remaining: 30,
      kill_remaining: 60,
      elapsed: 0,
    });

    const { result } = renderHook(() =>
      useToolCallControl("backend-sid", "tc-popup", true, "shell"),
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    // First second: offload already ≤ 30, but elapsed < 15 → stay closed.
    await act(async () => {
      nowMs += 1000;
      vi.advanceTimersByTime(1000);
    });
    expect(result.current.bannerVisible).toBe(false);

    // After minWait (min(15, 30*0.5)=15s) the panel may auto-open.
    await act(async () => {
      nowMs += 14000;
      vi.advanceTimersByTime(14000);
    });
    expect(result.current.bannerVisible).toBe(true);
  });

  it("registers alreadyCompleted only when offload_reason is set", async () => {
    getInfo.mockResolvedValue({
      status: "completed",
      offload_remaining: null,
      kill_remaining: null,
      offload_reason: "timeout",
    });

    const { rerender } = renderHook(
      ({ calling }: { calling: boolean }) =>
        useToolCallControl("backend-sid", "tc-bg-fast", calling, "shell"),
      { initialProps: { calling: true } },
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    await act(async () => {
      rerender({ calling: false });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(registerBackgroundTask).toHaveBeenCalledWith(
      expect.objectContaining({
        toolCallId: "tc-bg-fast",
        alreadyCompleted: true,
      }),
    );
  });
  it("uses injected API and background owner instead of legacy lookup and stores", async () => {
    resolvePreferred = () => {
      throw new Error("legacy identity must not be read");
    };
    const ownedInfo = vi.fn().mockResolvedValue({
      status: "offloaded",
      offload_remaining: null,
      kill_remaining: null,
    });
    const ownedPolicy = vi
      .fn()
      .mockResolvedValue({ default_action: "offload" });
    const register = vi.fn();
    const hasTask = vi.fn(() => false);
    const owner = {
      runtimeSessionId: "explicit-runtime",
      api: {
        ...toolCallsApi,
        getInfo: ownedInfo,
        getOffloadPolicy: ownedPolicy,
      },
      hasBackgroundTask: hasTask,
      registerBackgroundTask: register,
    };
    const { unmount } = renderHook(
      () => useToolCallControl("stale-session", "tool", true, "shell"),
      {
        wrapper: ({ children }: { children: ReactNode }) =>
          createElement(
            ToolCallControlContext.Provider,
            { value: owner },
            children,
          ),
      },
    );
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(ownedInfo).toHaveBeenCalledWith("explicit-runtime", "tool");
    expect(ownedPolicy).toHaveBeenCalled();
    expect(hasTask).toHaveBeenCalledWith("tool");
    expect(register).toHaveBeenCalledExactlyOnceWith({
      sessionId: "explicit-runtime",
      toolCallId: "tool",
      toolName: "shell",
    });
    expect(getInfo).not.toHaveBeenCalled();
    expect(getOffloadPolicy).not.toHaveBeenCalled();
    expect(registerBackgroundTask).not.toHaveBeenCalled();
    unmount();
  });

  it("stops polling without a legacy lookup when the host disables controls", async () => {
    let finish!: () => void;
    const pending = new Promise((resolve) => {
      finish = () => resolve({ status: "offloaded" });
    });
    const register = vi.fn();
    const info = vi.fn().mockReturnValue(pending);
    const owner = {
      runtimeSessionId: "owned",
      api: { ...toolCallsApi, getInfo: info },
      hasBackgroundTask: () => false,
      registerBackgroundTask: register,
    };
    let disabled = false;
    const view = renderHook(() => useToolCallControl("legacy", "tool", true), {
      wrapper: ({ children }: { children: ReactNode }) =>
        createElement(
          ToolCallControlContext.Provider,
          { value: disabled ? null : owner },
          children,
        ),
    });
    expect(info).toHaveBeenCalledWith("owned", "tool");
    const calls = info.mock.calls.length;
    disabled = true;
    view.rerender();
    await act(async () => {
      finish();
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(view.result.current.managed).toBe(false);
    expect(info).toHaveBeenCalledTimes(calls);
    expect(getInfo).not.toHaveBeenCalled();
    expect(register).not.toHaveBeenCalled();
    expect(registerBackgroundTask).not.toHaveBeenCalled();
    view.unmount();
  });

  it.each(["unmount", "session change"])(
    "discards a leave-calling confirmation that arrives after %s",
    async (change) => {
      getInfo.mockResolvedValue({
        status: "running",
        offload_remaining: null,
        kill_remaining: null,
      });
      const { rerender, unmount } = renderHook(
        ({ calling, sessionId }) =>
          useToolCallControl(sessionId, "late-tool", calling, "shell"),
        { initialProps: { calling: true, sessionId: "backend-sid" } },
      );
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      let finish!: (value: unknown) => void;
      getInfo.mockReturnValueOnce(
        new Promise((resolve) => {
          finish = resolve;
        }),
      );
      rerender({ calling: false, sessionId: "backend-sid" });
      if (change === "unmount") unmount();
      else rerender({ calling: false, sessionId: "other-session" });
      await act(async () => {
        finish({ status: "completed", offload_reason: "auto" });
        await Promise.resolve();
      });
      expect(registerBackgroundTask).not.toHaveBeenCalled();
      unmount();
    },
  );
});
