// @vitest-environment jsdom
/** Legacy mapping remains available; injected ownership bypasses it completely. */
import type { ReactNode } from "react";
import { toolCallsApi } from "../../../../api/modules/toolCalls";
import { ToolCallControlContext } from "./ToolCallControlContext";
import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const defaultGetBackendSessionId = (id: string) => {
  // Mirror sessionApi: unknown ids stay unchanged; known/local map.
  if (id.startsWith("known-") || id.startsWith("local-")) {
    return `mapped:${id}`;
  }
  return id;
};
const defaultGetRealIdForSession = (id: string) =>
  id.startsWith("known-") ? `real-${id}` : null;

const getBackendSessionId = vi.fn(defaultGetBackendSessionId);
const getRealIdForSession = vi.fn(defaultGetRealIdForSession);

vi.mock("../../../../pages/Chat/sessionApi", () => ({
  default: {
    lastActiveChatId: "known-active",
    getBackendSessionId: (id: string) => getBackendSessionId(id),
    getRealIdForSession: (id: string) => getRealIdForSession(id),
  },
}));

import sessionApi from "../../../../pages/Chat/sessionApi";
import { useToolCallSessionId } from "./ToolCallSessionContext";

describe("useToolCallSessionId", () => {
  beforeEach(() => {
    // Restore the default stub behaviour: one case below swaps the
    // implementation wholesale, and mockClear() alone would leak that swap
    // into every later case (it clears call records, not implementations).
    getBackendSessionId.mockReset();
    getBackendSessionId.mockImplementation(defaultGetBackendSessionId);
    getRealIdForSession.mockReset();
    getRealIdForSession.mockImplementation(defaultGetRealIdForSession);
    sessionApi.lastActiveChatId = "known-active";
  });

  it("reports the backend id of the active chat", () => {
    const { result } = renderHook(() => useToolCallSessionId());

    expect(result.current).toBe("mapped:known-active");
  });

  it("reports the empty string when there is no active chat", () => {
    sessionApi.lastActiveChatId = null;

    const { result } = renderHook(() => useToolCallSessionId());

    expect(result.current).toBe("");
  });

  it("picks up a chat switch made between renders", () => {
    const { result, rerender } = renderHook(() => useToolCallSessionId());
    expect(result.current).toBe("mapped:known-active");

    sessionApi.lastActiveChatId = "known-second";
    rerender();

    expect(result.current).toBe("mapped:known-second");
  });

  it("reports the empty string when the active id has no backend mapping", () => {
    sessionApi.lastActiveChatId = "unmapped-1";
    getBackendSessionId.mockImplementation(() => "");

    const { result } = renderHook(() => useToolCallSessionId());

    expect(result.current).toBe("");
  });

  it("only ever asks sessionApi about the active chat id", () => {
    renderHook(() => useToolCallSessionId());

    const asked = getBackendSessionId.mock.calls.map((call) => call[0]);
    expect(asked.length).toBeGreaterThan(0);
    expect(new Set(asked)).toEqual(new Set(["known-active"]));
  });

  it("works without any React provider around it", () => {
    const { result } = renderHook(() => useToolCallSessionId());

    expect(typeof result.current).toBe("string");
    expect(result.current).not.toBe("");
  });
});

it("uses injected runtime identity, including empty identity, without consulting legacy state", () => {
  getBackendSessionId.mockClear();
  getRealIdForSession.mockClear();
  let runtimeSessionId = "explicit-runtime";
  const wrapper = ({ children }: { children: ReactNode }) => (
    <ToolCallControlContext.Provider
      value={{
        runtimeSessionId,
        api: toolCallsApi,
        hasBackgroundTask: () => false,
        registerBackgroundTask: vi.fn(),
      }}
    >
      {children}
    </ToolCallControlContext.Provider>
  );
  const { result, rerender } = renderHook(() => useToolCallSessionId(), {
    wrapper,
  });
  expect(result.current).toBe("explicit-runtime");
  runtimeSessionId = "";
  rerender();
  expect(result.current).toBe("");
  expect(getBackendSessionId).not.toHaveBeenCalled();
  expect(getRealIdForSession).not.toHaveBeenCalled();
});
