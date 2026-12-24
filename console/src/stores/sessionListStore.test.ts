import { describe, it, expect, beforeEach, vi } from "vitest";
import {
  findSessionPrefillText,
  useSessionListStore,
  syncSessionsGlobal,
  type ExtendedSession,
} from "./sessionListStore";
import { useAgentStore } from "./agentStore";

function makeSession(
  id: string,
  extra: Partial<ExtendedSession> = {},
): ExtendedSession {
  return {
    id,
    title: `title-${id}`,
    ...extra,
  } as ExtendedSession;
}

describe("sessionListStore", () => {
  beforeEach(() => {
    useSessionListStore.setState({
      sessions: [],
      loading: true,
      resolvedRouteSession: null,
      lastUpdated: 0,
      _setLibrarySessions: null,
    });
  });

  // ---------------------------------------------------------------------------
  // Initial state
  // ---------------------------------------------------------------------------

  it("starts with an empty session list and lastUpdated 0", () => {
    const state = useSessionListStore.getState();
    expect(state.sessions).toEqual([]);
    expect(state.loading).toBe(true);
    expect(state.resolvedRouteSession).toBeNull();
    expect(state.lastUpdated).toBe(0);
    expect(state._setLibrarySessions).toBeNull();
  });

  // ---------------------------------------------------------------------------
  // syncFromLibrary
  // ---------------------------------------------------------------------------

  it("syncFromLibrary stores sessions and the library setter", () => {
    const sessions = [makeSession("a"), makeSession("b")];
    const setLibrary = vi.fn();

    useSessionListStore.getState().syncFromLibrary(sessions, setLibrary);

    const state = useSessionListStore.getState();
    expect(state.sessions).toEqual(sessions);
    expect(state._setLibrarySessions).toBe(setLibrary);
    expect(state.lastUpdated).toBeGreaterThan(0);
  });

  it("syncFromLibrary updates lastUpdated on each call", () => {
    useSessionListStore.getState().syncFromLibrary([], vi.fn());
    const first = useSessionListStore.getState().lastUpdated;

    // Date.now() granularity can be ms; ensure a later timestamp.
    const orig = Date.now;
    Date.now = () => first + 5;
    try {
      useSessionListStore.getState().syncFromLibrary([], vi.fn());
    } finally {
      Date.now = orig;
    }

    expect(useSessionListStore.getState().lastUpdated).toBe(first + 5);
  });

  // ---------------------------------------------------------------------------
  // syncSessions — propagates to the library if registered
  // ---------------------------------------------------------------------------

  it("syncSessions updates the store even when no library setter is registered", () => {
    const sessions = [makeSession("a")];

    useSessionListStore.getState().syncSessions(sessions);

    const state = useSessionListStore.getState();
    expect(state.sessions).toEqual(sessions);
    expect(state.lastUpdated).toBeGreaterThan(0);
  });

  it("syncSessions propagates the new sessions to the registered library setter", () => {
    const setLibrary = vi.fn();
    useSessionListStore
      .getState()
      .syncFromLibrary([makeSession("old")], setLibrary);

    const next = [makeSession("new1"), makeSession("new2")];
    useSessionListStore.getState().syncSessions(next);

    expect(setLibrary).toHaveBeenCalledWith(next);
    expect(useSessionListStore.getState().sessions).toEqual(next);
  });

  it("syncSessions does not throw when _setLibrarySessions is null", () => {
    expect(() =>
      useSessionListStore.getState().syncSessions([makeSession("a")]),
    ).not.toThrow();
  });

  // ---------------------------------------------------------------------------
  // syncSessionsGlobal
  // ---------------------------------------------------------------------------

  it("syncSessionsGlobal delegates to the store's syncSessions", () => {
    const setLibrary = vi.fn();
    useSessionListStore.getState().syncFromLibrary([], setLibrary);

    const sessions = [makeSession("g1")];
    syncSessionsGlobal(sessions);

    expect(useSessionListStore.getState().sessions).toEqual(sessions);
    expect(setLibrary).toHaveBeenCalledWith(sessions);
  });

  // ---------------------------------------------------------------------------
  // Re-registering the library setter
  // ---------------------------------------------------------------------------

  it("calling syncFromLibrary again replaces the previous library setter", () => {
    const first = vi.fn();
    const second = vi.fn();
    useSessionListStore.getState().syncFromLibrary([], first);
    useSessionListStore.getState().syncFromLibrary([], second);

    useSessionListStore.getState().syncSessions([makeSession("x")]);

    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledWith([expect.objectContaining({ id: "x" })]);
  });

  // ---------------------------------------------------------------------------
  // Agent scoping — the shared list must not survive an agent switch
  // ---------------------------------------------------------------------------

  it("clears the shared list when the selected agent changes", () => {
    useAgentStore.setState({ selectedAgent: "agent-a" });
    syncSessionsGlobal([makeSession("chat-a")]);
    useSessionListStore.setState({
      resolvedRouteSession: makeSession("archived-a"),
      loading: false,
    });
    expect(useSessionListStore.getState().sessions).toHaveLength(1);

    useAgentStore.setState({ selectedAgent: "agent-b" });

    expect(useSessionListStore.getState().sessions).toEqual([]);
    expect(useSessionListStore.getState().loading).toBe(true);
    expect(useSessionListStore.getState().resolvedRouteSession).toBeNull();
  });

  it("keeps the list on unrelated agent-store updates", () => {
    useAgentStore.setState({ selectedAgent: "agent-a" });
    syncSessionsGlobal([makeSession("chat-a")]);

    useAgentStore.setState({ agents: [] });

    expect(useSessionListStore.getState().sessions).toHaveLength(1);
  });

  it("reads prefill text from a listed chat without a route resolution", () => {
    const sessions = [
      makeSession("chat-b", { meta: { prefill_text: "platform prompt" } }),
    ];
    expect(findSessionPrefillText(sessions, "chat-b")).toBe("platform prompt");
    expect(findSessionPrefillText(sessions, "chat-a")).toBeUndefined();
    expect(findSessionPrefillText([], "chat-b", sessions[0])).toBe(
      "platform prompt",
    );
  });
});
