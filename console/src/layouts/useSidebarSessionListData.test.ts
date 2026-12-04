/**
 * Regression tests for cross-agent ownership in the shared session-list CRUD
 * handlers: a delete started under agent A must not mutate the view after the
 * user switches to agent B, while same-agent CRUD keeps working.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, renderHook, act, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import React from "react";
import { App } from "antd";
import { MemoryRouter } from "react-router-dom";
import type { ChatSpec } from "../api";
import api from "../api";
import { chatApi } from "../api/modules/chat";
import { ApiError } from "../api/request";
import { useChatRouteResolution } from "../pages/Chat/hooks/useChatRouteResolution";
import sessionApi from "../pages/Chat/sessionApi";
import { useAgentStore } from "../stores/agentStore";
import {
  sessionSwitch,
  useSessionSwitchStore,
} from "../stores/sessionSwitchStore";
import {
  SESSION_LIST_REFRESH_EVENT,
  useSessionListStore,
} from "../stores/sessionListStore";
import { useMessageQueueStore } from "../stores/messageQueueStore";
import { SessionListPollingController } from "../components/SessionListPollingController";
import {
  useSessionListData,
  getBackendId,
  formatCreatedAt,
  type ExtendedChatSession,
} from "./useSidebarSessionListData";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const A_CHAT = "33333333-aaaa-4aaa-8aaa-333333333333";

const makeSession = (id: string): ExtendedChatSession =>
  ({ id, name: id, messages: [] }) as unknown as ExtendedChatSession;

function makeChat(id: string, sessionId = `runtime-${id}`): ChatSpec {
  return {
    id,
    name: id,
    session_id: sessionId,
    user_id: "default",
    channel: "console",
    created_at: null,
    updated_at: null,
  };
}

function wrapper({ children }: { children: ReactNode }) {
  return React.createElement(
    App,
    null,
    React.createElement(MemoryRouter, null, children),
  );
}

function renderListData(sessions: ExtendedChatSession[]) {
  const setSessions = vi.fn();
  const hook = renderHook(
    () =>
      useSessionListData(sessions, setSessions, {
        currentSessionId: A_CHAT,
        onSessionClick: vi.fn(),
      }),
    { wrapper },
  );
  return { hook, setSessions };
}

beforeEach(() => {
  sessionApi.resetForTests();
  useAgentStore.setState({ selectedAgent: "agent-a", lastChatIdByAgent: {} });
  useSessionListStore.setState({
    sessions: [],
    loading: true,
    lastUpdated: 0,
    _setLibrarySessions: null,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  sessionApi.resetForTests();
});

describe("useSessionListData cross-agent ownership", () => {
  it("a delete finishing after an agent switch does not mutate the new view", async () => {
    sessionApi.setActiveAgent("agent-a");
    const onSessionRemoved = vi.fn();
    sessionApi.onSessionRemoved = onSessionRemoved;
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

    const dDelete = deferred<Awaited<ReturnType<typeof chatApi.deleteChat>>>();
    vi.spyOn(chatApi, "deleteChat").mockReturnValue(dDelete.promise);
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);

    const { hook, setSessions } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleDelete(A_CHAT);
    });

    // The user switches to agent B while the backend delete is in flight.
    sessionApi.setActiveAgent("agent-b");
    useSessionListStore.setState({ sessions: [makeSession("chat-b")] });

    dDelete.resolve({} as Awaited<ReturnType<typeof chatApi.deleteChat>>);
    await act(async () => {
      await new Promise((res) => setTimeout(res, 0));
    });

    // The late completion must not touch B's view or callbacks.
    expect(onSessionRemoved).not.toHaveBeenCalled();
    expect(setSessions).not.toHaveBeenCalled();
    expect(useSessionListStore.getState().sessions.map((s) => s.id)).toEqual([
      "chat-b",
    ]);
    expect(newChatListener).not.toHaveBeenCalled();
    expect(listSpy).not.toHaveBeenCalled();

    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("a same-agent delete still refreshes the list and fires callbacks", async () => {
    sessionApi.setActiveAgent("agent-a");
    const onSessionRemoved = vi.fn();
    sessionApi.onSessionRemoved = onSessionRemoved;

    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(api, "listChats").mockResolvedValue([] as unknown as ChatSpec[]);

    const { hook, setSessions } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      hook.result.current.handleDelete(A_CHAT);
      await new Promise((res) => setTimeout(res, 0));
    });

    expect(onSessionRemoved).toHaveBeenCalledWith(A_CHAT);
    expect(setSessions).toHaveBeenCalled();
  });

  it("keeps the conversation unchanged when backend deletion fails", async () => {
    sessionApi.setActiveAgent("agent-a");
    const onSessionRemoved = vi.fn();
    sessionApi.onSessionRemoved = onSessionRemoved;
    vi.spyOn(chatApi, "deleteChat").mockRejectedValue(
      new Error("delete failed"),
    );
    const listSpy = vi.spyOn(api, "listChats");
    const { hook, setSessions } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handleDelete(A_CHAT);
    });

    expect(onSessionRemoved).not.toHaveBeenCalled();
    expect(setSessions).not.toHaveBeenCalled();
    expect(listSpy).not.toHaveBeenCalled();
  });

  it("updates the backend when a conversation is pinned within its group", async () => {
    sessionApi.setActiveAgent("agent-a");
    const updateSpy = vi
      .spyOn(chatApi, "updateChat")
      .mockResolvedValue({} as Awaited<ReturnType<typeof chatApi.updateChat>>);
    const listSpy = vi
      .spyOn(api, "listChats")
      .mockResolvedValue([] as unknown as ChatSpec[]);
    const { hook } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handlePinToggle(A_CHAT, true);
    });

    expect(updateSpy).toHaveBeenCalledWith(A_CHAT, { pinned: true });
    expect(listSpy).toHaveBeenCalledOnce();
  });

  it("refetches the list immediately when the selected agent changes", async () => {
    sessionApi.setActiveAgent("agent-a");
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);

    render(React.createElement(SessionListPollingController));
    await waitFor(() => expect(listSpy).toHaveBeenCalledTimes(1));

    act(() => {
      useAgentStore.setState({ selectedAgent: "agent-b" });
    });

    await waitFor(() => expect(listSpy).toHaveBeenCalledTimes(2));
  });
});

// ---------------------------------------------------------------------------
// switchingSessionId lifecycle — regression for #5354
// (a stuck switchingSessionId kept the session list in a "switching" state
// forever, blocking further interaction; the flag must always clear)
// ---------------------------------------------------------------------------
describe("useSessionListData switchingSessionId lifecycle (#5354)", () => {
  const OTHER_CHAT = "44444444-bbbb-4bbb-8bbb-444444444444";

  function renderWithCurrent(currentSessionId: string | undefined) {
    const onSessionClick = vi.fn((targetId: string) => {
      if (targetId === currentSessionId) {
        sessionSwitch.cancel();
        return;
      }
      sessionSwitch.begin({
        owner: sessionApi.getActiveOwner(),
        sourcePath: `/chat/${currentSessionId}`,
        targetId,
        targetName: targetId,
        controller: new AbortController(),
      });
    });
    const setSessions = vi.fn();
    const hook = renderHook(
      ({ current }: { current: string | undefined }) =>
        useSessionListData(
          [makeSession(A_CHAT), makeSession(OTHER_CHAT)],
          setSessions,
          {
            currentSessionId: current,
            onSessionClick,
          },
        ),
      { wrapper, initialProps: { current: currentSessionId } },
    );
    return { hook, onSessionClick };
  }

  it("sets switchingSessionId on click and notifies the parent", async () => {
    sessionApi.setActiveAgent("agent-a");
    const { hook, onSessionClick } = renderWithCurrent(A_CHAT);

    await act(async () => {
      hook.result.current.handleSessionClick(OTHER_CHAT);
    });

    expect(hook.result.current.switchingSessionId).toBe(OTHER_CHAT);
    expect(onSessionClick).toHaveBeenCalledWith(OTHER_CHAT);
  });

  it("does not enter switching state when clicking the already-active session", async () => {
    sessionApi.setActiveAgent("agent-a");
    const { hook, onSessionClick } = renderWithCurrent(A_CHAT);

    await act(async () => {
      hook.result.current.handleSessionClick(A_CHAT);
    });

    expect(hook.result.current.switchingSessionId).toBeNull();
    expect(onSessionClick).not.toHaveBeenCalled();
  });

  it("路由变化后继续保留提示，直到当前意图确认接管", async () => {
    sessionApi.setActiveAgent("agent-a");
    const { hook } = renderWithCurrent(A_CHAT);

    await act(async () => {
      hook.result.current.handleSessionClick(OTHER_CHAT);
    });
    expect(hook.result.current.switchingSessionId).toBe(OTHER_CHAT);

    hook.rerender({ current: OTHER_CHAT });
    expect(hook.result.current.switchingSessionId).toBe(OTHER_CHAT);
    act(() =>
      sessionSwitch.complete(
        useSessionSwitchStore.getState().intent!.requestId,
      ),
    );
    expect(hook.result.current.switchingSessionId).toBeNull();
  });

  it("无身份完成事件不能清理提示，点回当前项交由父级取消", async () => {
    sessionApi.setActiveAgent("agent-a");
    const { hook, onSessionClick } = renderWithCurrent(A_CHAT);
    act(() => hook.result.current.handleSessionClick(OTHER_CHAT));
    act(() => window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done")));
    expect(hook.result.current.switchingSessionId).toBe(OTHER_CHAT);
    act(() => hook.result.current.handleSessionClick(A_CHAT));
    expect(onSessionClick).toHaveBeenLastCalledWith(A_CHAT);
    expect(hook.result.current.switchingSessionId).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Pure helpers: getBackendId / formatCreatedAt
// ---------------------------------------------------------------------------
describe("getBackendId", () => {
  it("prefers realId over the (possibly local) id", () => {
    const s = {
      id: "1724000000000-abc123",
      realId: "real-uuid",
    } as ExtendedChatSession;
    expect(getBackendId(s)).toBe("real-uuid");
  });

  it("returns null for local timestamp ids without realId", () => {
    const s = { id: "1724000000000-abc123" } as ExtendedChatSession;
    expect(getBackendId(s)).toBeNull();
  });

  it("returns the id itself for backend uuids", () => {
    const s = makeSession(A_CHAT);
    expect(getBackendId(s)).toBe(A_CHAT);
  });
});

describe("formatCreatedAt", () => {
  const pad = (n: number) => String(n).padStart(2, "0");
  const localFormat = (d: Date) =>
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(
      d.getHours(),
    )}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;

  it("formats an ISO timestamp in local time", () => {
    const raw = "2026-08-31T07:04:05Z";
    expect(formatCreatedAt(raw)).toBe(localFormat(new Date(raw)));
  });

  it("returns empty string for null/undefined/empty input", () => {
    expect(formatCreatedAt(null)).toBe("");
    expect(formatCreatedAt(undefined)).toBe("");
    expect(formatCreatedAt("")).toBe("");
  });

  it("returns empty string for unparseable dates", () => {
    expect(formatCreatedAt("not-a-date")).toBe("");
  });
});

// ---------------------------------------------------------------------------
// List shaping: filtering local-only ids, hiding archived, sorting by time
// ---------------------------------------------------------------------------
describe("useSessionListData list shaping", () => {
  it("drops local-format ids without realId, hides archived, sorts newest first", () => {
    sessionApi.setActiveAgent("agent-a");
    const old = {
      ...makeSession("old-uuid"),
      updatedAt: "2026-08-31T10:00:00Z",
    };
    const fresh = {
      ...makeSession("new-uuid"),
      updatedAt: "2026-08-31T12:00:00Z",
    };
    const archived = {
      ...makeSession("arch-uuid"),
      updatedAt: "2026-08-31T23:00:00Z",
      archived: true,
    };
    const localOnly = { id: "1724000000000-zzz999" } as ExtendedChatSession;
    const localWithReal = {
      id: "1724000000001-yyy888",
      realId: "real-uuid",
      updatedAt: "2026-08-31T09:00:00Z",
    } as unknown as ExtendedChatSession;
    const timeless = makeSession("timeless-uuid");

    const { hook } = renderListData([
      old,
      fresh,
      archived,
      localOnly,
      localWithReal,
      timeless,
    ]);

    expect(hook.result.current.sortedSessions.map((s) => s.id)).toEqual([
      "new-uuid",
      "old-uuid",
      "1724000000001-yyy888",
      "timeless-uuid",
    ]);
  });
});

// ---------------------------------------------------------------------------
// Rename flow: start → change → submit/cancel
// ---------------------------------------------------------------------------
describe("useSessionListData rename flow", () => {
  beforeEach(() => {
    sessionApi.setActiveAgent("agent-a");
  });

  it("submits a rename to the backend and refreshes the list", async () => {
    const updateSpy = vi
      .spyOn(chatApi, "updateChat")
      .mockResolvedValue({} as Awaited<ReturnType<typeof chatApi.updateChat>>);
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const { hook } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleEditStart(A_CHAT, "Old Name");
    });
    expect(hook.result.current.editingSessionId).toBe(A_CHAT);
    expect(hook.result.current.editValue).toBe("Old Name");

    act(() => {
      hook.result.current.handleEditChange("  New Name  ");
    });

    await act(async () => {
      await hook.result.current.handleEditSubmit();
    });

    expect(updateSpy).toHaveBeenCalledWith(A_CHAT, { name: "New Name" });
    expect(listSpy).toHaveBeenCalled();
    expect(hook.result.current.editingSessionId).toBeNull();
    expect(hook.result.current.editValue).toBe("");
  });

  it("skips the backend call when the new name is blank", async () => {
    const updateSpy = vi.spyOn(chatApi, "updateChat");
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const { hook } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleEditStart(A_CHAT, "Old Name");
      hook.result.current.handleEditChange("   ");
    });
    await act(async () => {
      await hook.result.current.handleEditSubmit();
    });

    expect(updateSpy).not.toHaveBeenCalled();
    expect(hook.result.current.editingSessionId).toBeNull();
  });

  it("cancelling a rename clears the edit state without backend calls", () => {
    const updateSpy = vi.spyOn(chatApi, "updateChat");
    const { hook } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleEditStart(A_CHAT, "Old Name");
      hook.result.current.handleEditCancel();
    });

    expect(updateSpy).not.toHaveBeenCalled();
    expect(hook.result.current.editingSessionId).toBeNull();
    expect(hook.result.current.editValue).toBe("");
  });

  it("does nothing on submit when no rename is in progress", async () => {
    const updateSpy = vi.spyOn(chatApi, "updateChat");
    const { hook } = renderListData([makeSession(A_CHAT)]);
    await act(async () => {
      await hook.result.current.handleEditSubmit();
    });
    expect(updateSpy).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Archive toggle: archive/unarchive, current-session navigation, error path
// ---------------------------------------------------------------------------
describe("useSessionListData archive toggle", () => {
  beforeEach(() => {
    sessionApi.setActiveAgent("agent-a");
  });

  it("archives an active chat, shows feedback and refreshes", async () => {
    const archiveSpy = vi
      .spyOn(chatApi, "archiveChat")
      .mockResolvedValue({} as Awaited<ReturnType<typeof chatApi.archiveChat>>);
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const { hook } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handleArchiveToggle(A_CHAT);
    });

    expect(archiveSpy).toHaveBeenCalledWith(A_CHAT);
  });

  it("unarchives an archived chat instead", async () => {
    const unarchiveSpy = vi
      .spyOn(chatApi, "unarchiveChat")
      .mockResolvedValue(
        {} as Awaited<ReturnType<typeof chatApi.unarchiveChat>>,
      );
    const archiveSpy = vi.spyOn(chatApi, "archiveChat");
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const archived = { ...makeSession(A_CHAT), archived: true };
    const { hook } = renderListData([archived]);

    await act(async () => {
      await hook.result.current.handleArchiveToggle(A_CHAT);
    });

    expect(unarchiveSpy).toHaveBeenCalledWith(A_CHAT);
    expect(archiveSpy).not.toHaveBeenCalled();
  });

  it("navigates to a new chat when the current session gets archived", async () => {
    vi.spyOn(chatApi, "archiveChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.archiveChat>>,
    );
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);
    const { hook } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handleArchiveToggle(A_CHAT);
    });

    expect(newChatListener).toHaveBeenCalled();
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("reports an error when the archive call fails", async () => {
    vi.spyOn(chatApi, "archiveChat").mockRejectedValue(new Error("boom"));
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { hook } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handleArchiveToggle(A_CHAT);
    });

    expect(consoleSpy).toHaveBeenCalled();
    consoleSpy.mockRestore();
  });

  it("does nothing for a session without a backend id", async () => {
    const archiveSpy = vi.spyOn(chatApi, "archiveChat");
    const localOnly = { id: "1724000000000-zzz999" } as ExtendedChatSession;
    const { hook } = renderListData([localOnly]);

    await act(async () => {
      await hook.result.current.handleArchiveToggle("1724000000000-zzz999");
    });

    expect(archiveSpy).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Pin toggle error path
// ---------------------------------------------------------------------------
describe("useSessionListData pin toggle failure", () => {
  it("reports an error and keeps going when pinning fails", async () => {
    sessionApi.setActiveAgent("agent-a");
    vi.spyOn(chatApi, "updateChat").mockRejectedValue(new Error("nope"));
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const { hook } = renderListData([makeSession(A_CHAT)]);

    await act(async () => {
      await hook.result.current.handlePinToggle(A_CHAT, true);
    });

    expect(consoleSpy).toHaveBeenCalled();
    expect(hook.result.current.editingSessionId).toBeNull();
    consoleSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Delete extras: dual-key message-queue cleanup + current-session navigation
// ---------------------------------------------------------------------------
describe("useSessionListData delete extras", () => {
  beforeEach(() => {
    sessionApi.setActiveAgent("agent-a");
  });

  it("clears approval level and message queue under both ids, then navigates when the current chat is gone", async () => {
    const REAL = "55555555-cccc-4ccc-8ccc-555555555555";
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const lsSpy = vi.spyOn(window.localStorage, "removeItem");
    const clearSpy = vi.spyOn(useMessageQueueStore.getState(), "clear");
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

    const withReal = {
      ...makeSession(A_CHAT),
      realId: REAL,
    } as ExtendedChatSession;
    sessionApi.registerResolvedChat(
      makeChat(REAL, A_CHAT),
      sessionApi.getActiveOwner(),
    );
    const { hook } = renderListData([withReal]);

    await act(async () => {
      hook.result.current.handleDelete(A_CHAT);
      await new Promise((res) => setTimeout(res, 0));
    });

    expect(chatApi.deleteChat).toHaveBeenCalledWith(REAL);
    expect(lsSpy).toHaveBeenCalledWith(`approval_level-${A_CHAT}`);
    expect(clearSpy).toHaveBeenCalledWith(A_CHAT);
    expect(clearSpy).toHaveBeenCalledWith(REAL);
    expect(newChatListener).toHaveBeenCalled();
    expect(sessionApi.isRouteRemoved(A_CHAT)).toBe(true);
    expect(sessionApi.isRouteRemoved(REAL)).toBe(true);

    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
    lsSpy.mockRestore();
    clearSpy.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Context menu: items reflect session state and delegate to handlers
// ---------------------------------------------------------------------------
describe("useSessionListData context menu", () => {
  beforeEach(() => {
    sessionApi.setActiveAgent("agent-a");
  });

  const mouseEvent = () =>
    ({
      clientX: 10,
      clientY: 20,
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
    }) as unknown as React.MouseEvent;

  it("opens the menu and builds the full item set for the target session", () => {
    const { hook } = renderListData([makeSession(A_CHAT)]);

    expect(hook.result.current.contextMenuItems).toEqual([]);

    act(() => {
      hook.result.current.handleItemContextMenu(A_CHAT, mouseEvent());
    });

    expect(hook.result.current.contextMenu.visible).toBe(true);
    expect(hook.result.current.contextMenu.x).toBe(10);
    expect(hook.result.current.contextMenu.y).toBe(20);
    expect(hook.result.current.contextMenuItems.map((i) => i.key)).toEqual([
      "open",
      "rename",
      "pin",
      "archive",
      "divider-1",
      "delete",
    ]);
  });

  it("offers Unpin/Unarchive labels for pinned/archived sessions", () => {
    const pinned = {
      ...makeSession(A_CHAT),
      pinned: true,
      archived: true,
    } as ExtendedChatSession;
    const { hook } = renderListData([pinned]);

    act(() => {
      hook.result.current.handleItemContextMenu(A_CHAT, mouseEvent());
    });

    const pin = hook.result.current.contextMenuItems.find(
      (i) => i.key === "pin",
    );
    const archive = hook.result.current.contextMenuItems.find(
      (i) => i.key === "archive",
    );
    // t() falls back to the default string when i18next is not initialized
    expect(pin?.label).toBe("Unpin");
    expect(archive?.label).toBe("Unarchive");
  });

  it("menu actions delegate to the underlying handlers", async () => {
    const onSessionClick = vi.fn();
    const setSessions = vi.fn();
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    const updateSpy = vi
      .spyOn(chatApi, "updateChat")
      .mockResolvedValue({} as Awaited<ReturnType<typeof chatApi.updateChat>>);

    const hook = renderHook(
      () =>
        useSessionListData([makeSession(A_CHAT)], setSessions, {
          currentSessionId: undefined,
          onSessionClick,
        }),
      { wrapper },
    );

    act(() => {
      hook.result.current.handleItemContextMenu(A_CHAT, mouseEvent());
    });

    const item = (key: string) =>
      hook.result.current.contextMenuItems.find((i) => i.key === key);

    // Open → notifies parent (and since it is not current, enters switching)
    act(() => {
      item("open")?.onClick?.();
    });
    expect(onSessionClick).toHaveBeenCalledWith(A_CHAT);

    // Rename → enters edit mode prefilled with the session name
    act(() => {
      item("rename")?.onClick?.();
    });
    expect(hook.result.current.editingSessionId).toBe(A_CHAT);
    expect(hook.result.current.editValue).toBe(A_CHAT);

    // Pin → backend update with the inverted pinned flag
    await act(async () => {
      await item("pin")?.onClick?.();
    });
    expect(updateSpy).toHaveBeenCalledWith(A_CHAT, { pinned: true });
  });

  it("falls back to 'New Chat' when renaming a session without a name", () => {
    const nameless = {
      ...makeSession(A_CHAT),
      name: "",
    } as ExtendedChatSession;
    const { hook } = renderListData([nameless]);

    act(() => {
      hook.result.current.handleItemContextMenu(A_CHAT, mouseEvent());
    });
    act(() => {
      hook.result.current.contextMenuItems
        .find((i) => i.key === "rename")
        ?.onClick?.();
    });

    expect(hook.result.current.editValue).toBe("New Chat");
  });
});

// ---------------------------------------------------------------------------
// Layout polling: cadence, no-op skip, switch pause, errors and cleanup
// ---------------------------------------------------------------------------
describe("SessionListPollingController", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    sessionApi.setActiveAgent("agent-a");
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function renderActive(setSessions: (s: unknown[]) => void) {
    useSessionListStore.setState({ _setLibrarySessions: setSessions });
    return render(React.createElement(SessionListPollingController));
  }

  it("keeps one polling chain while the sidebar list mounts and unmounts", async () => {
    const list = vi.spyOn(api, "listChats").mockResolvedValue([]);
    renderActive(vi.fn());
    await act(() => vi.advanceTimersByTimeAsync(0));
    const { hook } = renderListData([]);

    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(list).toHaveBeenCalledTimes(2);
    hook.unmount();
    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(list).toHaveBeenCalledTimes(3);
  });

  it("drops a previous agent's pending list without clearing current loading", async () => {
    const previous = deferred<ChatSpec[]>();
    const current = deferred<ChatSpec[]>();
    vi.spyOn(api, "listChats")
      .mockReturnValueOnce(previous.promise)
      .mockReturnValueOnce(current.promise);
    const setSessions = vi.fn();
    renderActive(setSessions);

    act(() => useAgentStore.setState({ selectedAgent: "agent-b" }));
    await act(async () => previous.resolve([makeChat("old-chat")]));
    expect(useSessionListStore.getState().sessions).toEqual([]);
    expect(useSessionListStore.getState().loading).toBe(true);
    expect(setSessions).not.toHaveBeenCalled();

    await act(async () => current.resolve([makeChat("current-chat")]));
    expect(useSessionListStore.getState().sessions[0]?.id).toBe("current-chat");
    expect(useSessionListStore.getState().loading).toBe(false);
  });

  it("fetches on activation, skips identical updates, applies changed lists", async () => {
    const listSpy = vi
      .spyOn(api, "listChats")
      .mockResolvedValue([makeSession("s1")] as unknown as ChatSpec[]);
    const setSessions = vi.fn();
    renderActive(setSessions);

    // Initial fetch settles
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(setSessions).toHaveBeenCalledTimes(1);
    expect(
      setSessions.mock.calls[0][0].map((s: ExtendedChatSession) => s.id),
    ).toEqual(["s1"]);

    // Next poll returns the same list → no redundant state update
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(listSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(setSessions).toHaveBeenCalledTimes(1);

    // A changed list is applied
    listSpy.mockResolvedValue([makeSession("s2")] as unknown as ChatSpec[]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(setSessions).toHaveBeenCalledTimes(2);
    expect(
      setSessions.mock.calls[1][0].map((s: ExtendedChatSession) => s.id),
    ).toEqual(["s2"]);
  });

  it("pauses polling while a session switch is in flight", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const setSessions = vi.fn();
    renderActive(setSessions);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const callsAfterInitial = listSpy.mock.calls.length;

    sessionApi.isSessionSwitching = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(listSpy.mock.calls.length).toBe(callsAfterInitial);
    sessionApi.isSessionSwitching = false;
  });

  it("coalesces completion events into one refresh after an in-flight request", async () => {
    const pending = deferred<ExtendedChatSession[]>();
    const completed = {
      ...makeSession("s1"),
      lastFinishedAt: "2026-11-09T10:00:00Z",
    };
    const listSpy = vi
      .spyOn(sessionApi, "getSessionList")
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValue([completed]);
    renderActive(vi.fn());

    act(() => {
      for (let i = 0; i < 3; i++) {
        document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
      }
    });
    expect(listSpy).toHaveBeenCalledTimes(1);

    await act(async () => pending.resolve([makeSession("s1")]));

    expect(listSpy).toHaveBeenCalledTimes(2);
    expect(useSessionListStore.getState().sessions[0]?.lastFinishedAt).toBe(
      completed.lastFinishedAt,
    );
  });

  it.each([false, true])(
    "refreshes queued completion metadata immediately after switching (hidden: %s)",
    async (hidden) => {
      vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
      const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
      renderActive(vi.fn());
      await act(() => vi.advanceTimersByTimeAsync(0));

      sessionApi.startNewSwitch();
      listSpy.mockResolvedValue([
        { ...makeChat("s1"), last_finished_at: "2026-11-09T10:00:00Z" },
      ]);
      act(() => {
        document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
        document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
      });
      expect(listSpy).toHaveBeenCalledTimes(1);

      await act(async () => {
        sessionApi.finishSessionSwitch();
        window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
      });

      expect(listSpy).toHaveBeenCalledTimes(2);
      expect(useSessionListStore.getState().sessions[0]?.lastFinishedAt).toBe(
        "2026-11-09T10:00:00Z",
      );
      await act(async () => {
        window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
      });
      expect(listSpy).toHaveBeenCalledTimes(2);
    },
  );

  it.each(["before", "after"])(
    "preserves a queued refresh when switching finishes %s the in-flight request",
    async (switchFinishes) => {
      const pending = deferred<ExtendedChatSession[]>();
      const completed = {
        ...makeSession("s1"),
        lastFinishedAt: "2026-11-09T10:00:00Z",
      };
      const listSpy = vi
        .spyOn(sessionApi, "getSessionList")
        .mockReturnValueOnce(pending.promise)
        .mockResolvedValue([completed]);
      renderActive(vi.fn());

      sessionApi.startNewSwitch();
      act(() => {
        document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
      });
      if (switchFinishes === "before") {
        act(() => {
          sessionApi.finishSessionSwitch();
          window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
        });
        expect(listSpy).toHaveBeenCalledTimes(1);
      }

      await act(async () => pending.resolve([makeSession("s1")]));

      if (switchFinishes === "after") {
        expect(listSpy).toHaveBeenCalledTimes(1);
        await act(async () => {
          sessionApi.finishSessionSwitch();
          window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
        });
      }
      expect(listSpy).toHaveBeenCalledTimes(2);
      expect(useSessionListStore.getState().sessions[0]?.lastFinishedAt).toBe(
        completed.lastFinishedAt,
      );
    },
  );

  it("does not refresh after switching without a queued completion event", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    renderActive(vi.fn());
    await act(() => vi.advanceTimersByTimeAsync(0));

    sessionApi.startNewSwitch();
    await act(async () => {
      sessionApi.finishSessionSwitch();
      window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
    });

    expect(listSpy).toHaveBeenCalledTimes(1);
  });

  it("discards a queued refresh when the controller unmounts during switching", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const controller = renderActive(vi.fn());
    await act(() => vi.advanceTimersByTimeAsync(0));

    sessionApi.startNewSwitch();
    act(() => {
      document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT));
    });
    controller.unmount();
    await act(async () => {
      sessionApi.finishSessionSwitch();
      window.dispatchEvent(new Event("qwenpaw:sidebar-switch-done"));
    });

    expect(listSpy).toHaveBeenCalledTimes(1);
  });

  it("waits ten seconds before refreshing an idle session list", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    renderActive(vi.fn());

    await act(() => vi.advanceTimersByTimeAsync(0));
    const initialCalls = listSpy.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(9999));
    expect(listSpy).toHaveBeenCalledTimes(initialCalls);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(listSpy).toHaveBeenCalledTimes(initialCalls + 1);
  });

  it("refreshes hidden tabs every thirty seconds and immediately when visible", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    renderActive(vi.fn());

    await act(() => vi.advanceTimersByTimeAsync(0));
    const initialCalls = listSpy.mock.calls.length;
    hidden.mockReturnValue(true);
    await act(() => vi.advanceTimersByTimeAsync(29999));
    expect(listSpy).toHaveBeenCalledTimes(initialCalls);
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(listSpy).toHaveBeenCalledTimes(initialCalls + 1);

    hidden.mockReturnValue(false);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(listSpy).toHaveBeenCalledTimes(initialCalls + 2);
  });

  it("refreshes completion metadata for the active archived Chat", async () => {
    vi.spyOn(api, "listChats").mockResolvedValue([]);
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const archived = { ...makeChat(A_CHAT), archived: true };
    const resolve = vi.spyOn(api, "resolveChat").mockResolvedValue({
      agent_id: "agent-a",
      chat: archived,
    });
    sessionApi.registerResolvedChat(archived, sessionApi.getActiveOwner());
    sessionApi.setVisibleSession(A_CHAT);
    renderActive(vi.fn());
    await act(() => vi.advanceTimersByTimeAsync(0));

    resolve.mockResolvedValue({
      agent_id: "agent-a",
      chat: { ...archived, last_finished_at: "2026-11-09T10:00:00Z" },
    });
    await act(() => vi.advanceTimersByTimeAsync(30000));

    expect(useSessionListStore.getState().sessions).toEqual([]);
    expect(
      useSessionListStore.getState().resolvedRouteSession?.lastFinishedAt,
    ).toBe("2026-11-09T10:00:00Z");
    expect(resolve).toHaveBeenCalledTimes(2);
  });

  it("does not overlap a slow session refresh", async () => {
    const pending = deferred<ExtendedChatSession[]>();
    const listSpy = vi
      .spyOn(sessionApi, "getSessionList")
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValue([]);
    renderActive(vi.fn());

    await act(() => vi.advanceTimersByTimeAsync(30000));
    expect(listSpy).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve([]));
    await act(() => vi.advanceTimersByTimeAsync(10000));
    expect(listSpy).toHaveBeenCalledTimes(2);
  });

  it("keeps polling after a failed fetch and reports the initial failure", async () => {
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    const listSpy = vi
      .spyOn(api, "listChats")
      .mockRejectedValue(new Error("down"));
    const setSessions = vi.fn();
    renderActive(setSessions);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(consoleSpy).toHaveBeenCalled();
    expect(useSessionListStore.getState().loading).toBe(false);

    // Polling errors are swallowed silently and polling continues
    consoleSpy.mockClear();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(consoleSpy).not.toHaveBeenCalled();

    // Recovery: next poll succeeds and updates the list
    listSpy.mockResolvedValue([makeSession("s1")] as unknown as ChatSpec[]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(setSessions).toHaveBeenCalledTimes(1);
    consoleSpy.mockRestore();
  });

  it("does not start polling from the sidebar hook", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const setSessions = vi.fn();
    renderHook(
      () =>
        useSessionListData([], setSessions, {
          currentSessionId: undefined,
          onSessionClick: vi.fn(),
        }),
      { wrapper },
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(listSpy).not.toHaveBeenCalled();
    expect(setSessions).not.toHaveBeenCalled();
  });

  it("stops polling after the controller unmounts", async () => {
    const listSpy = vi.spyOn(api, "listChats").mockResolvedValue([]);
    const setSessions = vi.fn();
    const controller = renderActive(setSessions);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    controller.unmount();
    const callsAfterUnmount = listSpy.mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(listSpy.mock.calls.length).toBe(callsAfterUnmount);
  });
});

// ---------------------------------------------------------------------------
// Owner guards on the refetch paths + remaining sort/delete edges
// ---------------------------------------------------------------------------
describe("useSessionListData owner guards and misc edges", () => {
  beforeEach(() => {
    sessionApi.setActiveAgent("agent-a");
  });

  it("refreshSessions drops a list fetched after an agent switch", async () => {
    const dList = deferred<ChatSpec[]>();
    const listSpy = vi.spyOn(api, "listChats").mockReturnValue(dList.promise);
    const { hook, setSessions } = renderListData([]);

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.refreshSessions();
    });
    sessionApi.setActiveAgent("agent-b");
    dList.resolve([makeSession("late")] as unknown as ChatSpec[]);
    await act(async () => {
      await pending;
    });

    expect(listSpy).toHaveBeenCalled();
    expect(setSessions).not.toHaveBeenCalled();
  });

  it("refreshSessions reports a fetch failure", async () => {
    const consoleSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(api, "listChats").mockRejectedValue(new Error("down"));
    const { hook } = renderListData([]);

    await act(async () => {
      await hook.result.current.refreshSessions();
    });

    expect(consoleSpy).toHaveBeenCalledWith(
      "useSessionListData: failed to fetch sessions",
      expect.any(Error),
    );
    consoleSpy.mockRestore();
  });

  it("sorts sessions with a timestamp ahead of sessions without any", () => {
    const withTime = {
      ...makeSession("has-time"),
      updatedAt: "2026-01-02T00:00:00Z",
    } as ExtendedChatSession;
    const noTime = makeSession("no-time");

    // Both comparison directions so each empty-time branch is exercised.
    const asc = renderListData([noTime, withTime]);
    expect(asc.hook.result.current.sortedSessions.map((s) => s.id)).toEqual([
      "has-time",
      "no-time",
    ]);

    const desc = renderListData([withTime, noTime]);
    expect(desc.hook.result.current.sortedSessions.map((s) => s.id)).toEqual([
      "has-time",
      "no-time",
    ]);
  });

  it("skips post-delete republish when the owner switches during the fresh fetch", async () => {
    const onSessionRemoved = vi.fn();
    sessionApi.onSessionRemoved = onSessionRemoved;
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    const dList = deferred<ChatSpec[]>();
    const listSpy = vi.spyOn(api, "listChats").mockReturnValue(dList.promise);
    const { hook, setSessions } = renderListData([makeSession(A_CHAT)]);

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.handleDelete(A_CHAT);
    });
    // The first ownership check passes, then the user switches mid-refetch.
    await act(async () => {
      await new Promise((res) => setTimeout(res, 0));
    });
    expect(onSessionRemoved).toHaveBeenCalled();

    sessionApi.setActiveAgent("agent-b");
    dList.resolve([makeSession("leftover")] as unknown as ChatSpec[]);
    await act(async () => {
      await pending;
    });

    expect(listSpy).toHaveBeenCalled();
    expect(setSessions).not.toHaveBeenCalled();
  });

  it("does not navigate away when the current chat survives deletion of another chat", async () => {
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(api, "listChats").mockResolvedValue([
      makeSession(A_CHAT),
    ] as unknown as ChatSpec[]);
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

    const { hook } = renderListData([
      makeSession(A_CHAT),
      makeSession("other-chat"),
    ]);

    await act(async () => {
      hook.result.current.handleDelete("other-chat");
      await new Promise((res) => setTimeout(res, 0));
    });

    expect(newChatListener).not.toHaveBeenCalled();
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("leaves the deleted route before refreshing the session list", async () => {
    const order: string[] = [];
    vi.spyOn(chatApi, "deleteChat").mockImplementation(async () => {
      order.push("delete");
      return {} as Awaited<ReturnType<typeof chatApi.deleteChat>>;
    });
    vi.spyOn(sessionApi, "getSessionList").mockImplementation(async () => {
      order.push("refresh");
      return [] as Awaited<ReturnType<typeof sessionApi.getSessionList>>;
    });
    const newChatListener = vi.fn(() => order.push("new-chat"));
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

    const { hook } = renderListData([makeSession(A_CHAT)]);
    await act(async () => {
      await hook.result.current.handleDelete(A_CHAT);
    });

    expect(order).toEqual(["delete", "new-chat", "refresh"]);
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("reports 404 and allows retry when revisiting a chat deleted from another route", async () => {
    const deletedChat = makeChat("44444444-bbbb-4bbb-8bbb-444444444444");
    const currentChat = makeChat(A_CHAT);
    const list = vi
      .spyOn(api, "listChats")
      .mockResolvedValue([currentChat, deletedChat]);
    const resolve = vi
      .spyOn(api, "resolveChat")
      .mockRejectedValue(new ApiError(404, "Chat not found"));
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue({
      success: true,
      chat_id: deletedChat.id,
    });
    const sessions =
      (await sessionApi.getSessionList()) as ExtendedChatSession[];
    const setSessions = vi.fn();
    const hook = renderHook(
      ({ current }: { current: string }) => ({
        data: useSessionListData(sessions, setSessions, {
          currentSessionId: current,
          onSessionClick: vi.fn(),
        }),
        route: useChatRouteResolution(current, "agent-a"),
      }),
      { wrapper, initialProps: { current: A_CHAT } },
    );

    expect(hook.result.current.route.blocked).toBe(false);
    list.mockResolvedValue([currentChat]);
    await act(async () => {
      await hook.result.current.data.handleDelete(deletedChat.id);
    });
    expect(resolve).not.toHaveBeenCalled();

    hook.rerender({ current: deletedChat.id });
    await act(async () => {});

    expect(hook.result.current.route.error).toMatchObject({ status: 404 });
    expect(resolve).toHaveBeenCalledOnce();
    expect(hook.result.current.route.blocked).toBe(true);

    await act(async () => hook.result.current.route.retry());

    expect(resolve).toHaveBeenCalledTimes(2);
    expect(hook.result.current.route.error).toMatchObject({ status: 404 });
  });

  it.each(["canonical", "resolved-runtime", "ambiguous-runtime"] as const)(
    "keeps the current %s route when another chat shares its reference",
    async (reference) => {
      const runtimeId = reference === "canonical" ? A_CHAT : "runtime-shared";
      const deletedChat = makeChat(
        "44444444-bbbb-4bbb-8bbb-444444444444",
        runtimeId,
      );
      const currentChat = makeChat(
        A_CHAT,
        reference === "canonical" ? `runtime-${A_CHAT}` : runtimeId,
      );
      const list = vi
        .spyOn(api, "listChats")
        .mockResolvedValue([currentChat, deletedChat]);
      const sessions =
        (await sessionApi.getSessionList()) as ExtendedChatSession[];
      if (reference === "resolved-runtime") {
        sessionApi.registerResolvedChat(
          currentChat,
          sessionApi.getActiveOwner(),
        );
      }
      const currentRoute = reference === "canonical" ? A_CHAT : runtimeId;
      expect(sessionApi.getSessionIdentity(currentRoute).chatId).toBe(
        reference === "ambiguous-runtime" ? undefined : A_CHAT,
      );
      vi.spyOn(chatApi, "deleteChat").mockResolvedValue({
        success: true,
        chat_id: deletedChat.id,
      });
      const newChatListener = vi.fn();
      window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

      try {
        const hook = renderHook(
          () =>
            useSessionListData(sessions, vi.fn(), {
              currentSessionId: currentRoute,
              onSessionClick: vi.fn(),
            }),
          { wrapper },
        );
        list.mockResolvedValue([currentChat]);
        await act(async () => {
          await hook.result.current.handleDelete(deletedChat.id);
        });

        expect(newChatListener).not.toHaveBeenCalled();
        expect(sessionApi.isRouteRemoved(currentRoute)).toBe(false);
      } finally {
        window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
      }
    },
  );

  it("matches the current chat by realId when deciding post-delete navigation", async () => {
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    // The fresh list only knows the session by a different id whose realId
    // equals the URL chatId — the chat still exists, so no navigation.
    const freshWithRealId = {
      ...makeSession("fresh-id"),
      realId: A_CHAT,
    } as ExtendedChatSession;
    vi.spyOn(sessionApi, "getSessionList").mockResolvedValue([
      freshWithRealId,
    ] as Awaited<ReturnType<typeof sessionApi.getSessionList>>);
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

    const { hook } = renderListData([makeSession("other-chat")]);

    await act(async () => {
      hook.result.current.handleDelete("other-chat");
      await new Promise((res) => setTimeout(res, 0));
    });

    expect(newChatListener).not.toHaveBeenCalled();
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("navigates when the current route uses the runtime session alias", async () => {
    const runtimeId = `runtime-${A_CHAT}`;
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(sessionApi, "getSessionList").mockResolvedValue([]);
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);
    const session = {
      ...makeSession(A_CHAT),
      realId: A_CHAT,
      sessionId: runtimeId,
    } as ExtendedChatSession;
    sessionApi.registerResolvedChat(
      makeChat(A_CHAT, runtimeId),
      sessionApi.getActiveOwner(),
    );
    const setSessions = vi.fn();
    const hook = renderHook(
      () =>
        useSessionListData([session], setSessions, {
          currentSessionId: runtimeId,
          onSessionClick: vi.fn(),
        }),
      { wrapper },
    );

    await act(async () => {
      await hook.result.current.handleDelete(A_CHAT);
    });

    expect(newChatListener).toHaveBeenCalled();
    expect(sessionApi.isRouteRemoved(runtimeId)).toBe(true);
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it.each(["unchanged", "route", "identity", "owner"] as const)(
    "handles a %s route after polling clears identity during deletion",
    async (change) => {
      const runtimeId = `runtime-${A_CHAT}`;
      const nextChatId = "44444444-bbbb-4bbb-8bbb-444444444444";
      const chat = makeChat(A_CHAT, runtimeId);
      const list = vi.spyOn(api, "listChats").mockResolvedValue([chat]);
      const sessions =
        (await sessionApi.getSessionList()) as ExtendedChatSession[];
      sessionApi.registerResolvedChat(chat, sessionApi.getActiveOwner());
      expect(sessionApi.getSessionIdentity(runtimeId).chatId).toBe(A_CHAT);

      const pendingDelete =
        deferred<Awaited<ReturnType<typeof chatApi.deleteChat>>>();
      vi.spyOn(chatApi, "deleteChat").mockReturnValue(pendingDelete.promise);
      const newChatListener = vi.fn();
      window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);

      try {
        const hook = renderHook(
          ({ current }: { current: string }) =>
            useSessionListData(sessions, vi.fn(), {
              currentSessionId: current,
              onSessionClick: vi.fn(),
            }),
          { wrapper, initialProps: { current: runtimeId } },
        );
        let pending!: unknown;
        act(() => {
          pending = hook.result.current.handleDelete(A_CHAT);
        });

        // Publish a real list refresh before the DELETE response arrives.
        list.mockResolvedValue([]);
        await act(async () => {
          await hook.result.current.refreshSessions();
        });
        expect(sessionApi.getSessionIdentity(runtimeId).chatId).toBeUndefined();
        expect(newChatListener).not.toHaveBeenCalled();

        if (change === "route") {
          hook.rerender({ current: `runtime-${nextChatId}` });
        } else if (change === "identity") {
          act(() => {
            sessionApi.registerResolvedChat(
              makeChat(nextChatId, runtimeId),
              sessionApi.getActiveOwner(),
            );
          });
          expect(sessionApi.getSessionIdentity(runtimeId).chatId).toBe(
            nextChatId,
          );
        } else if (change === "owner") {
          act(() => {
            sessionApi.setActiveAgent("agent-b");
          });
        }

        pendingDelete.resolve({ success: true, chat_id: A_CHAT });
        await act(async () => {
          await pending;
        });

        expect(newChatListener).toHaveBeenCalledTimes(
          change === "unchanged" ? 1 : 0,
        );
        expect(sessionApi.isRouteRemoved(runtimeId)).toBe(
          change === "unchanged",
        );
        expect(sessionApi.isRouteRemoved(A_CHAT)).toBe(change !== "owner");
        expect(sessionApi.isRouteRemoved(`runtime-${nextChatId}`)).toBe(false);
      } finally {
        window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
      }
    },
  );

  it("does not leave a session selected while deletion was pending", async () => {
    const nextSessionId = "44444444-bbbb-4bbb-8bbb-444444444444";
    const pendingDelete =
      deferred<Awaited<ReturnType<typeof chatApi.deleteChat>>>();
    vi.spyOn(chatApi, "deleteChat").mockReturnValue(pendingDelete.promise);
    vi.spyOn(sessionApi, "getSessionList").mockResolvedValue([]);
    const newChatListener = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatListener);
    const sessions = [makeSession(A_CHAT), makeSession(nextSessionId)];
    const setSessions = vi.fn();
    const hook = renderHook(
      ({ current }: { current: string }) =>
        useSessionListData(sessions, setSessions, {
          currentSessionId: current,
          onSessionClick: vi.fn(),
        }),
      { wrapper, initialProps: { current: A_CHAT } },
    );

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.handleDelete(A_CHAT);
    });
    hook.rerender({ current: nextSessionId });
    pendingDelete.resolve({} as Awaited<ReturnType<typeof chatApi.deleteChat>>);
    await act(async () => {
      await pending;
    });

    expect(newChatListener).not.toHaveBeenCalled();
    window.removeEventListener("qwenpaw:sidebar-new-chat", newChatListener);
  });

  it("does not globally remove a runtime alias shared by another Chat", async () => {
    const sharedRuntimeId = "runtime-shared";
    const nextSessionId = "44444444-bbbb-4bbb-8bbb-444444444444";
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(sessionApi, "getSessionList").mockResolvedValue([]);
    const sessions = [
      {
        ...makeSession(A_CHAT),
        realId: A_CHAT,
        sessionId: sharedRuntimeId,
      },
      {
        ...makeSession(nextSessionId),
        realId: nextSessionId,
        sessionId: sharedRuntimeId,
      },
    ] as ExtendedChatSession[];
    const { hook } = renderListData(sessions);

    await act(async () => {
      await hook.result.current.handleDelete(nextSessionId);
    });

    expect(sessionApi.isRouteRemoved(sharedRuntimeId)).toBe(false);
    expect(sessionApi.isRouteRemoved(nextSessionId)).toBe(true);
  });

  it("handleEditSubmit skips the refetch when the owner changed mid-rename", async () => {
    const dUpdate = deferred<Awaited<ReturnType<typeof chatApi.updateChat>>>();
    const updateSpy = vi
      .spyOn(chatApi, "updateChat")
      .mockReturnValue(dUpdate.promise);
    const listSpy = vi.spyOn(api, "listChats");
    const { hook } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleEditStart(A_CHAT, "Old");
      hook.result.current.handleEditChange("New");
    });

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.handleEditSubmit();
    });
    sessionApi.setActiveAgent("agent-b");
    dUpdate.resolve({} as Awaited<ReturnType<typeof chatApi.updateChat>>);
    await act(async () => {
      await pending;
    });

    expect(updateSpy).toHaveBeenCalledWith(A_CHAT, { name: "New" });
    expect(listSpy).not.toHaveBeenCalled();
  });

  it("handleArchiveToggle skips feedback and refetch after an owner switch", async () => {
    const dArchive =
      deferred<Awaited<ReturnType<typeof chatApi.archiveChat>>>();
    vi.spyOn(chatApi, "archiveChat").mockReturnValue(dArchive.promise);
    const listSpy = vi.spyOn(api, "listChats");
    const { hook } = renderListData([makeSession(A_CHAT)]);

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.handleArchiveToggle(A_CHAT);
    });
    sessionApi.setActiveAgent("agent-b");
    dArchive.resolve({} as Awaited<ReturnType<typeof chatApi.archiveChat>>);
    await act(async () => {
      await pending;
    });

    expect(listSpy).not.toHaveBeenCalled();
  });

  it("handlePinToggle ignores sessions without a backend id", async () => {
    const updateSpy = vi.spyOn(chatApi, "updateChat");
    const localOnly = { id: "1724000000000-abc123" } as ExtendedChatSession;
    const { hook } = renderListData([localOnly]);

    await act(async () => {
      await hook.result.current.handlePinToggle("1724000000000-abc123", true);
    });

    expect(updateSpy).not.toHaveBeenCalled();
  });

  it("handlePinToggle skips the refetch when the owner changed mid-update", async () => {
    const dUpdate = deferred<Awaited<ReturnType<typeof chatApi.updateChat>>>();
    vi.spyOn(chatApi, "updateChat").mockReturnValue(dUpdate.promise);
    const listSpy = vi.spyOn(api, "listChats");
    const { hook } = renderListData([makeSession(A_CHAT)]);

    let pending!: unknown;
    act(() => {
      pending = hook.result.current.handlePinToggle(A_CHAT, true);
    });
    sessionApi.setActiveAgent("agent-b");
    dUpdate.resolve({} as Awaited<ReturnType<typeof chatApi.updateChat>>);
    await act(async () => {
      await pending;
    });

    expect(listSpy).not.toHaveBeenCalled();
  });

  it("context menu archive and delete items invoke their handlers", async () => {
    vi.spyOn(chatApi, "archiveChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.archiveChat>>,
    );
    vi.spyOn(chatApi, "deleteChat").mockResolvedValue(
      {} as Awaited<ReturnType<typeof chatApi.deleteChat>>,
    );
    vi.spyOn(api, "listChats").mockResolvedValue([]);

    const mouseEvent = () =>
      ({
        clientX: 1,
        clientY: 2,
        preventDefault: vi.fn(),
        stopPropagation: vi.fn(),
      }) as unknown as React.MouseEvent;

    const { hook } = renderListData([makeSession(A_CHAT)]);

    act(() => {
      hook.result.current.handleItemContextMenu(A_CHAT, mouseEvent());
    });

    const item = (key: string) =>
      hook.result.current.contextMenuItems.find((i) => i.key === key);

    await act(async () => {
      await item("archive")?.onClick?.();
    });
    expect(chatApi.archiveChat).toHaveBeenCalledWith(A_CHAT);

    await act(async () => {
      await item("delete")?.onClick?.();
      await new Promise((res) => setTimeout(res, 0));
    });
    expect(chatApi.deleteChat).toHaveBeenCalledWith(A_CHAT);
  });
});
