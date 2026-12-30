// @vitest-environment jsdom
/**
 * SidebarSessionList render tests — regression family: session state ×
 * navigation combos (bug_insights highest-frequency cluster, ~15 bugs)
 * and cross-agent switch isolation.
 *
 * Strategy: stub VariableSizeList to render every row directly (jsdom has
 * no layout engine, so the real virtualized list renders nothing), and
 * stub the DnD wrappers as pass-throughs. Heavy hooks are mocked so the
 * row-rendering logic (VirtualRow / GroupHeaderContent / date headers)
 * executes under test.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "@/test/common_setup";

// ---- Hoisted mocks ---------------------------------------------------------

const mockSessionListData = vi.hoisted(() => vi.fn());
const mockDeleteConfirmation = vi.hoisted(() => vi.fn());
const mockActiveOwner = vi.hoisted(() => ({ generation: 1 }));
const mockScrollToItem = vi.hoisted(() => vi.fn());
const mockChatGroups = vi.hoisted(() => vi.fn());
const mockCollapsedGroups = vi.hoisted(() => vi.fn());
const mockSelectedAgent = vi.hoisted(() => ({ current: "agent-1" }));
/** Captures the latest virtual-list props so tests can assert row heights. */
const mockListProps = vi.hoisted(() => ({
  current: null as null | {
    itemCount: number;
    itemSize: (index: number) => number;
  },
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => fallback ?? key,
    i18n: { language: "en" },
  }),
}));

// react-window: render ALL rows so row logic is covered
vi.mock("react-window", () => ({
  VariableSizeList: React.forwardRef(
    (
      props: {
        outerRef?: React.Ref<HTMLDivElement>;
        itemCount: number;
        itemKey?: (index: number, data: unknown) => React.Key;
        itemSize: (index: number) => number;
        itemData: unknown;
        innerElementType?: React.ElementType;
        children: React.ComponentType<{
          index: number;
          style?: object;
          data: unknown;
        }>;
      },
      ref: React.Ref<object>,
    ) => {
      React.useImperativeHandle(ref, () => ({
        scrollTo: vi.fn(),
        scrollToItem: mockScrollToItem,
        resetAfterIndex: vi.fn(),
      }));
      mockListProps.current = {
        itemCount: props.itemCount,
        itemSize: props.itemSize,
      };
      const Row = props.children;
      const Inner = props.innerElementType ?? "div";
      const [scrolling, setScrolling] = React.useState(false);
      return (
        <div
          ref={props.outerRef}
          data-testid="virtual-list"
          onScroll={() => setScrolling(true)}
        >
          <Inner
            style={{
              height: 950,
              width: "100%",
              pointerEvents: scrolling ? "none" : undefined,
            }}
          >
            {Array.from({ length: props.itemCount }, (_, i) => (
              <Row
                key={props.itemKey?.(i, props.itemData) ?? i}
                index={i}
                data={props.itemData}
                style={{}}
              />
            ))}
          </Inner>
        </div>
      );
    },
  ),
}));

// DnD wrappers as pass-throughs
vi.mock("../components/SessionGroupDnd", () => ({
  SessionGroupDndProvider: ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  ),
  DraggableSession: ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  ),
  SessionDropZone: ({ children }: { children?: React.ReactNode }) => (
    <>{children}</>
  ),
}));

vi.mock("./useSidebarSessionListData", () => ({
  useSessionListData: (...args: unknown[]) => mockSessionListData(...args),
  getBackendId: (s: { realId?: string; id?: string }) =>
    s?.realId ?? s?.id ?? null,
}));

vi.mock("../hooks/useChatGroups", () => ({
  useChatGroups: () => mockChatGroups(),
}));

vi.mock("../hooks/useCollapsedChatGroups", () => ({
  useCollapsedChatGroups: () => mockCollapsedGroups(),
}));

vi.mock("../hooks/useRevealActiveChatGroup", () => ({
  useRevealActiveChatGroup: vi.fn(),
}));

vi.mock("../hooks/useSessionAttention", () => ({
  useSessionAttention: () => new Set<string>(),
}));

vi.mock("../components/SessionItem", () => ({
  default: ({
    name,
    sessionId,
    onClick,
    onDelete,
    onViewExecution,
  }: {
    name: string;
    sessionId: string;
    onClick: (id: string) => void;
    onDelete: (id: string) => void;
    onViewExecution?: (button: HTMLButtonElement) => void;
  }) => (
    <>
      <button
        data-testid={`session-item-${sessionId}`}
        onClick={() => onClick(sessionId)}
      >
        {name}
      </button>
      <button onClick={() => onDelete(sessionId)}>Delete {name}</button>
      {onViewExecution && (
        <button onClick={(event) => onViewExecution(event.currentTarget)}>
          Preview {name}
        </button>
      )}
    </>
  ),
}));
const mockChildContent = vi.hoisted(() => vi.fn());
vi.mock(
  "../features/conversation/components/ReadOnlyConversationViewer",
  () => ({
    ReadOnlyConversationViewer: ({
      target,
    }: {
      target: { chatId: string };
    }) => {
      mockChildContent();
      return <output data-testid="child-preview">{target.chatId}</output>;
    },
  }),
);

vi.mock("../components/SessionGroupHeader", () => ({
  default: ({
    group,
    count,
    collapsed,
    onToggle,
  }: {
    group: { id: string; name: string };
    count: number;
    collapsed: boolean;
    onToggle: () => void;
  }) => (
    <button
      type="button"
      data-testid={`group-header-${group.id}`}
      aria-expanded={!collapsed}
      onClick={onToggle}
    >
      {group.name} {count}
    </button>
  ),
}));

vi.mock("../components/SessionDateHeader", () => ({
  default: ({
    label,
    count,
    collapsed,
    onToggle,
  }: {
    label: string;
    count: number;
    collapsed?: boolean;
    onToggle?: () => void;
  }) => (
    <button
      type="button"
      data-testid="date-header"
      aria-expanded={collapsed === undefined ? undefined : !collapsed}
      onClick={onToggle}
    >
      {label} {count}
    </button>
  ),
}));

vi.mock("../utils/channel", () => ({
  getChannelLabel: (key: string) => `channel:${key}`,
}));

vi.mock("../api/modules/chat", () => ({
  chatApi: {
    resolveChat: async (id: string) => ({
      agent_id: "child-owner",
      chat: { id, source: "subagent" },
    }),
    updateChat: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock("../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    modal: { confirm: mockDeleteConfirmation },
    message: {
      success: vi.fn(),
      error: vi.fn(),
      info: vi.fn(),
      warning: vi.fn(),
    },
  }),
}));

vi.mock("../pages/Chat/sessionApi", () => ({
  default: {
    getActiveOwner: () => ({ generation: mockActiveOwner.generation }),
    isActiveOwner: (owner: typeof mockActiveOwner) =>
      owner.generation === mockActiveOwner.generation,
  },
}));

vi.mock("../stores/agentStore", () => ({
  useAgentStore: (selector?: (s: { selectedAgent: string }) => unknown) =>
    selector
      ? selector({ selectedAgent: mockSelectedAgent.current })
      : { selectedAgent: mockSelectedAgent.current },
}));

vi.mock("../stores/sessionListStore", () => ({
  useSessionListStore: (selector?: (s: { sessions: unknown[] }) => unknown) =>
    selector ? selector({ sessions: [] }) : { sessions: [] },
  syncSessionsGlobal: vi.fn(),
}));

import SidebarSessionList from "./SidebarSessionList";

// ---- Fixtures --------------------------------------------------------------

const sessionA = {
  id: "sess-a",
  name: "Alpha Chat",
  status: "idle",
  generating: false,
  archived: false,
  pinned: false,
  updatedAt: new Date().toISOString(),
  channel: "",
};

const sessionB = {
  id: "sess-b",
  name: "Beta Report",
  status: "running",
  generating: true,
  archived: false,
  pinned: false,
  updatedAt: new Date().toISOString(),
  channel: "wechat",
};

function mockData(
  sessions: unknown[],
  overrides: Record<string, unknown> = {},
) {
  // Forward the injected onSessionClick through the mocked hook so click
  // routing tests observe it.
  mockSessionListData.mockImplementation(
    (
      _store: unknown,
      _set: unknown,
      options?: { onSessionClick?: (id: string) => void },
    ) => ({
      sortedSessions: sessions,
      loading: false,
      editingSessionId: null,
      editValue: "",
      handleSessionClick: (id: string) => options?.onSessionClick?.(id),
      handleEditStart: vi.fn(),
      handleDelete: vi.fn(),
      handleArchiveToggle: vi.fn(),
      handlePinToggle: vi.fn(),
      handleEditChange: vi.fn(),
      handleEditSubmit: vi.fn(),
      handleEditCancel: vi.fn(),
      refreshSessions: vi.fn().mockResolvedValue(undefined),
      ...overrides,
    }),
  );
  mockChatGroups.mockReturnValue({
    // groupChats only emits rows for groups that exist — provide the
    // default "Uncategorized" group so unassigned sessions render.
    groups: [
      {
        id: "default",
        name: "Uncategorized",
        order: 0,
        kind: "default",
        pinned: false,
      },
    ],
    createGroup: vi.fn().mockResolvedValue({ id: "g-new" }),
    renameGroup: vi.fn(),
    pinGroup: vi.fn(),
    deleteGroup: vi.fn(),
    reorderGroups: vi.fn(),
  });
  mockCollapsedGroups.mockReturnValue({
    collapsedGroups: new Set<string>(),
    toggleGroup: vi.fn(),
    expandGroup: vi.fn(),
    initializeCollapsedGroups: vi.fn(),
  });
}

describe("SidebarSessionList", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    mockSelectedAgent.current = "agent-1";
    // The virtual list only renders once the wrapper has a measured height.
    // jsdom reports clientHeight=0, so make ResizeObserver report one
    // immediately on observe. Must be a function (constructible), not an
    // arrow fn.
    global.ResizeObserver = vi.fn().mockImplementation(function (
      this: unknown,
      cb: (entries: { contentRect: { height: number } }[]) => void,
    ) {
      return {
        observe: () => cb([{ contentRect: { height: 600 } }]),
        unobserve: vi.fn(),
        disconnect: vi.fn(),
      };
    }) as unknown as typeof ResizeObserver;
  });

  it("renders the empty state when there are no conversations", async () => {
    mockData([]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByText("No conversations")).toBeTruthy();
    });
  });
  it("allows closing a suspended child preview without reopening on late content", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "none");
    mockData([{ ...sessionA, source: "subagent", realId: "child-a" }]);
    const select = vi.fn();
    let resume!: () => void;
    const pending = new Promise<void>((resolve) => {
      resume = resolve;
    });
    mockChildContent.mockImplementation(() => {
      throw pending;
    });
    try {
      renderWithProviders(<SidebarSessionList onSessionClick={select} />);
      const trigger = await screen.findByRole("button", {
        name: "Preview Alpha Chat",
      });
      fireEvent.click(trigger);
      await waitFor(() => expect(mockChildContent).toHaveBeenCalled());
      const dialog = screen.getByRole("dialog");
      expect(dialog).toHaveTextContent("正在打开只读历史");
      dialog.focus();
      fireEvent.keyDown(dialog, { key: "Escape", keyCode: 27 });
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(trigger).toHaveFocus();
    } finally {
      mockChildContent.mockReset();
      await act(async () => {
        resume();
      });
    }
    expect(screen.queryByTestId("child-preview")).toBeNull();
    expect(select).not.toHaveBeenCalled();
  });

  it("opens a child snapshot by backend chat ID without navigating the main conversation", async () => {
    mockData([
      { ...sessionA, source: "subagent", realId: "canonical-child" },
      sessionB,
    ]);
    const groupState = mockChatGroups();
    mockChatGroups.mockReturnValue({
      ...groupState,
      groups: [
        ...groupState.groups,
        {
          id: "subagents",
          name: "Subagents",
          order: 1,
          kind: "subagents",
          pinned: false,
        },
      ],
    });
    const select = vi.fn();
    const list = () => <SidebarSessionList onSessionClick={select} />;
    const { rerender } = renderWithProviders(list());
    fireEvent.click(
      await screen.findByRole("button", { name: `Preview ${sessionA.name}` }),
    );
    await act(async () => {
      await vi.dynamicImportSettled();
    });
    expect(await screen.findByTestId("child-preview")).toHaveTextContent(
      "canonical-child",
    );
    expect(
      screen.queryByRole("button", { name: `Preview ${sessionB.name}` }),
    ).toBeNull();
    mockSelectedAgent.current = "agent-2";
    rerender(list());
    expect(screen.queryByTestId("child-preview")).toBeNull();
    mockSelectedAgent.current = "agent-1";
    rerender(list());
    expect(screen.queryByTestId("child-preview")).toBeNull();
    fireEvent.click(
      await screen.findByRole("button", { name: `Preview ${sessionA.name}` }),
    );
    expect(await screen.findByTestId("child-preview")).toHaveTextContent(
      "canonical-child",
    );
    expect(select).not.toHaveBeenCalled();
    const close = screen.getByRole("button", { name: "Close" });
    close.focus();
    fireEvent.click(close);
    expect(screen.queryByTestId("child-preview")).toBeNull();
    expect(
      screen.getByRole("button", { name: `Preview ${sessionA.name}` }),
    ).toHaveFocus();
  });

  it.each(["reorder", "remove", "move focus", "above", "below"])(
    "restores the correct focus after a child preview and %s",
    async (change) => {
      const child = { ...sessionA, source: "subagent", realId: "child-a" };
      const sibling = { ...sessionB, source: "subagent", realId: "child-b" };
      localStorage.setItem("qwenpaw_session_group_mode", "none");
      mockData([child, sibling]);
      const select = vi.fn();
      const list = () => <SidebarSessionList onSessionClick={select} />;
      const view = renderWithProviders(list());
      const preview = () =>
        screen.getByRole("button", { name: "Preview Alpha Chat" });
      fireEvent.click(
        await screen.findByRole("button", { name: "Preview Alpha Chat" }),
      );
      const close = await screen.findByRole("button", {
        name: "Close",
      });
      close.focus();
      mockData(
        change === "remove" ? [sibling] : [{ ...sibling, pinned: true }, child],
      );
      view.rerender(list());
      const history = screen.getByRole("button", {
        name: /Conversation History/,
      });
      const siblingButton = screen.getByRole("button", {
        name: "Preview Beta Report",
      });
      if (change === "above" || change === "below") {
        vi.spyOn(
          screen.getByTestId("virtual-list"),
          "getBoundingClientRect",
        ).mockReturnValue(new DOMRect(0, 82, 290, 265));
        vi.spyOn(preview(), "getBoundingClientRect").mockReturnValue(
          new DOMRect(220, change === "above" ? 40 : 426, 32, 32),
        );
      }
      if (change === "move focus") siblingButton.focus();
      fireEvent.click(close);
      expect(
        change === "remove" || change === "above" || change === "below"
          ? history
          : change === "move focus"
          ? siblingButton
          : preview(),
      ).toHaveFocus();
      expect(select).not.toHaveBeenCalled();
    },
  );

  it("renders session rows via the (stubbed) virtual list", async () => {
    mockData([sessionA, sessionB]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("virtual-list")).toBeTruthy();
    });
    expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    expect(screen.getByTestId("session-item-sess-b")).toBeTruthy();
  });

  it("deletes the named session only after confirmation in the same workspace", async () => {
    const handleDelete = vi.fn().mockResolvedValue(undefined);
    mockData([sessionA, sessionB], { handleDelete });
    renderWithProviders(<SidebarSessionList />);

    const trigger = await screen.findByRole("button", {
      name: "Delete Alpha Chat",
    });
    fireEvent.click(trigger);
    expect(handleDelete).not.toHaveBeenCalled();
    const stale = mockDeleteConfirmation.mock.calls[0][0];
    expect(stale).toMatchObject({
      autoFocusButton: "cancel",
      okText: "confirmation.deleteSession",
      okButtonProps: { danger: true },
    });

    mockActiveOwner.generation++;
    await stale.onOk();
    expect(handleDelete).not.toHaveBeenCalled();

    fireEvent.click(trigger);
    await mockDeleteConfirmation.mock.calls[1][0].onOk();
    expect(handleDelete).toHaveBeenCalledExactlyOnceWith(sessionA.id);
  });

  it("initializes older unpinned groups as collapsed", async () => {
    const initializeCollapsedGroups = vi.fn();
    mockData([sessionA, { ...sessionB, groupId: "work" }]);
    mockCollapsedGroups.mockReturnValue({
      collapsedGroups: new Set<string>(),
      toggleGroup: vi.fn(),
      expandGroup: vi.fn(),
      initializeCollapsedGroups,
    });
    mockChatGroups.mockReturnValue({
      groups: [
        {
          id: "default",
          name: "Uncategorized",
          order: 0,
          kind: "default",
          pinned: false,
        },
        {
          id: "work",
          name: "Work",
          order: 1,
          kind: "custom",
          pinned: false,
        },
        {
          id: "older",
          name: "Older",
          order: 2,
          kind: "custom",
          pinned: true,
        },
        {
          id: "archive",
          name: "Archive",
          order: 3,
          kind: "custom",
          pinned: false,
        },
      ],
      createGroup: vi.fn().mockResolvedValue({ id: "g-new" }),
      renameGroup: vi.fn(),
      pinGroup: vi.fn(),
      deleteGroup: vi.fn(),
      reorderGroups: vi.fn(),
    });
    renderWithProviders(<SidebarSessionList />);

    await waitFor(() => expect(initializeCollapsedGroups).toHaveBeenCalled());
    expect(initializeCollapsedGroups).toHaveBeenCalledWith(
      new Set(["archive"]),
    );
  });

  it("keeps the active group expanded during default initialization", async () => {
    const initializeCollapsedGroups = vi.fn();
    const now = Date.now();
    mockData([
      { ...sessionA, updatedAt: new Date(now).toISOString() },
      {
        ...sessionB,
        groupId: "work",
        updatedAt: new Date(now - 1000).toISOString(),
      },
      {
        ...sessionA,
        id: "older-active",
        groupId: "older",
        updatedAt: new Date(now - 2000).toISOString(),
      },
    ]);
    mockCollapsedGroups.mockReturnValue({
      collapsedGroups: new Set<string>(),
      toggleGroup: vi.fn(),
      expandGroup: vi.fn(),
      initializeCollapsedGroups,
    });
    mockChatGroups.mockReturnValue({
      groups: [
        {
          id: "default",
          name: "Uncategorized",
          order: 0,
          kind: "default",
          pinned: false,
        },
        {
          id: "work",
          name: "Work",
          order: 1,
          kind: "custom",
          pinned: false,
        },
        {
          id: "older",
          name: "Older",
          order: 2,
          kind: "custom",
          pinned: false,
        },
        {
          id: "archive",
          name: "Archive",
          order: 3,
          kind: "custom",
          pinned: false,
        },
      ],
      createGroup: vi.fn().mockResolvedValue({ id: "g-new" }),
      renameGroup: vi.fn(),
      pinGroup: vi.fn(),
      deleteGroup: vi.fn(),
      reorderGroups: vi.fn(),
    });

    renderWithProviders(<SidebarSessionList />, {
      initialEntries: ["/chat/older-active"],
    });

    await waitFor(() => expect(initializeCollapsedGroups).toHaveBeenCalled());
    expect(initializeCollapsedGroups).toHaveBeenCalledWith(
      new Set(["archive"]),
    );
  });

  it("renders every conversation without a load-more control", async () => {
    const sessions = Array.from({ length: 12 }, (_, index) => ({
      ...sessionA,
      id: `session-${index + 1}`,
      name: `Conversation ${index + 1}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));
    mockData(sessions);
    renderWithProviders(<SidebarSessionList />);

    await waitFor(() => {
      expect(screen.getByTestId("session-item-session-12")).toBeTruthy();
    });
    expect(screen.getByTestId("session-item-session-11")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Load more/ })).toBeNull();
  });

  it("reveals an active unpinned conversation after ten pinned ones", async () => {
    const pinnedSessions = Array.from({ length: 10 }, (_, index) => ({
      ...sessionA,
      id: `pinned-${index + 1}`,
      name: `Pinned ${index + 1}`,
      pinned: true,
      updatedAt: new Date(Date.now() - (index + 1) * 1000).toISOString(),
    }));
    const activeSession = {
      ...sessionA,
      id: "active-session",
      name: "Active conversation",
      pinned: false,
      updatedAt: new Date().toISOString(),
    };
    mockData([activeSession, ...pinnedSessions]);

    renderWithProviders(<SidebarSessionList />, {
      initialEntries: ["/chat/active-session"],
    });

    await waitFor(() => {
      expect(screen.getByTestId("session-item-active-session")).toBeTruthy();
    });
  });

  it("renders the full history around the active conversation", async () => {
    const sessions = Array.from({ length: 25 }, (_, index) => ({
      ...sessionA,
      id: `session-${index + 1}`,
      name: `Conversation ${index + 1}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));
    mockData(sessions);
    renderWithProviders(<SidebarSessionList />, {
      initialEntries: ["/chat/session-12"],
    });

    await waitFor(() => {
      expect(screen.getByTestId("session-item-session-12")).toBeTruthy();
    });
    expect(screen.getByTestId("session-item-session-21")).toBeTruthy();
    expect(screen.getByTestId("session-item-session-25")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Load more/ })).toBeNull();
  });

  it("positions the active chat after measurement and source recovery, not polling", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "source");
    const sessions = Array.from({ length: 50 }, (_, index) => ({
      ...sessionA,
      id: `session-${index}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));
    mockData(sessions);
    const ready = mockChatGroups();
    mockChatGroups.mockReturnValue({ ...ready, groups: [] });
    const view = renderWithProviders(<SidebarSessionList />, {
      initialEntries: ["/chat/session-49"],
    });
    await waitFor(() =>
      expect(mockScrollToItem).toHaveBeenCalledWith(49, "smart"),
    );

    mockChatGroups.mockReturnValue(ready);
    view.rerender(<SidebarSessionList />);
    expect(mockScrollToItem).toHaveBeenLastCalledWith(50, "smart");
    mockData([...sessions]);
    view.rerender(<SidebarSessionList />);
    expect(mockScrollToItem).toHaveBeenCalledTimes(2);
  });

  it("swaps the rendered list when switching agents", async () => {
    const agentOneSessions = Array.from({ length: 25 }, (_, index) => ({
      ...sessionA,
      id: `agent-one-${index + 1}`,
      name: `Agent one ${index + 1}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));
    const agentTwoSessions = Array.from({ length: 25 }, (_, index) => ({
      ...sessionA,
      id: `agent-two-${index + 1}`,
      name: `Agent two ${index + 1}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));

    mockData(agentOneSessions);
    const { rerender } = renderWithProviders(<SidebarSessionList />);

    await waitFor(() => {
      expect(screen.getByTestId("session-item-agent-one-25")).toBeTruthy();
    });

    mockSelectedAgent.current = "agent-2";
    mockData(agentTwoSessions);
    rerender(<SidebarSessionList />);

    await waitFor(() => {
      expect(screen.getByTestId("session-item-agent-two-25")).toBeTruthy();
      expect(screen.queryByTestId("session-item-agent-one-1")).toBeNull();
    });
  });

  it("shows all matching conversations while searching", async () => {
    const sessions = Array.from({ length: 12 }, (_, index) => ({
      ...sessionA,
      id: `session-${index + 1}`,
      name: `Conversation ${index + 1}`,
      updatedAt: new Date(Date.now() - index * 1000).toISOString(),
    }));
    mockData(sessions);
    renderWithProviders(<SidebarSessionList />);

    await waitFor(() => {
      expect(screen.getByTestId("session-item-session-11")).toBeTruthy();
    });
    fireEvent.change(screen.getByPlaceholderText("Search…"), {
      target: { value: "Conversation 1" },
    });

    await waitFor(() => {
      expect(screen.queryByTestId("session-item-session-2")).toBeNull();
    });
    expect(screen.getByTestId("session-item-session-11")).toBeTruthy();
    expect(screen.getByTestId("session-item-session-12")).toBeTruthy();
  });

  it("routes session clicks through the injected callback", async () => {
    const onSessionClick = vi.fn();
    mockData([sessionA]);
    renderWithProviders(<SidebarSessionList onSessionClick={onSessionClick} />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    fireEvent.scroll(screen.getByTestId("virtual-list"));
    await userEvent.click(screen.getByTestId("session-item-sess-a"));
    expect(onSessionClick).toHaveBeenCalledExactlyOnceWith("sess-a");
  });

  it("dispatches a DOM event when no click handler is injected", async () => {
    const received: unknown[] = [];
    const listener = (e: Event) => received.push((e as CustomEvent).detail);
    window.addEventListener("qwenpaw:sidebar-select-session", listener);
    mockData([sessionA]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("session-item-sess-a"));
    expect(received).toEqual([{ sessionId: "sess-a" }]);
    window.removeEventListener("qwenpaw:sidebar-select-session", listener);
  });

  it("creates a new chat via the injected callback", async () => {
    const onNewChat = vi.fn();
    mockData([]);
    renderWithProviders(<SidebarSessionList onNewChat={onNewChat} />);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(onNewChat).toHaveBeenCalled();
  });

  it("dispatches a new-chat DOM event when no handler is injected", async () => {
    let fired = false;
    const listener = () => {
      fired = true;
    };
    window.addEventListener("qwenpaw:sidebar-new-chat", listener);
    mockData([]);
    renderWithProviders(<SidebarSessionList />);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(fired).toBe(true);
    window.removeEventListener("qwenpaw:sidebar-new-chat", listener);
  });

  it("collapses and expands the conversation history section", async () => {
    mockData([sessionA]);
    renderWithProviders(<SidebarSessionList />);
    const historyBtn = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("Conversation History"));
    expect(historyBtn).toBeTruthy();
    fireEvent.click(historyBtn!);
    // Collapsed: search input disappears
    await waitFor(() => {
      expect(screen.queryByTestId("virtual-list")).toBeNull();
    });
    // Expand again
    fireEvent.click(historyBtn!);
    await waitFor(() => {
      expect(screen.getByTestId("virtual-list")).toBeTruthy();
    });
  });

  it("filters sessions by the search query", async () => {
    mockData([sessionA, sessionB]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    const search = screen.getByPlaceholderText("Search…");
    fireEvent.change(search, { target: { value: "beta" } });
    await waitFor(() => {
      expect(screen.queryByTestId("session-item-sess-a")).toBeNull();
      expect(screen.getByTestId("session-item-sess-b")).toBeTruthy();
    });
  });

  it("opens the new-group input and creates a group on Enter", async () => {
    const createGroup = vi.fn().mockResolvedValue({ id: "g-new" });
    // group creation lives in source mode only
    localStorage.setItem("qwenpaw_session_group_mode", "source");
    mockData([sessionA]);
    mockChatGroups.mockReturnValue({
      groups: [
        {
          id: "default",
          name: "Uncategorized",
          order: 0,
          kind: "default",
          pinned: false,
        },
      ],
      createGroup,
      renameGroup: vi.fn(),
      pinGroup: vi.fn(),
      deleteGroup: vi.fn(),
      reorderGroups: vi.fn(),
    });
    renderWithProviders(<SidebarSessionList />);
    fireEvent.click(await screen.findByRole("button", { name: "New group" }));
    const input = screen.getByPlaceholderText("Group name");
    fireEvent.change(input, { target: { value: "My Group" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    await waitFor(() => {
      expect(createGroup).toHaveBeenCalledWith("My Group");
    });
  });

  it("shows the loading spinner while the first load is in flight", async () => {
    mockData([], { loading: true });
    renderWithProviders(<SidebarSessionList />);
    // Loading state renders the Spin (no sessions yet)
    await waitFor(() => {
      expect(screen.queryByText("No conversations")).toBeNull();
    });
  });

  it("renders date sections in date mode", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    const older = {
      ...sessionA,
      id: "sess-old",
      name: "Older Chat",
      updatedAt: new Date(Date.now() - 40 * 86_400_000).toISOString(),
    };
    mockData([sessionA, older]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-old")).toBeTruthy();
    });
    // today + older buckets → two date headers, no group chrome
    expect(screen.getAllByTestId("date-header")).toHaveLength(2);
    expect(screen.queryByTestId("group-header-default")).toBeNull();
  });

  it.each(["empty", "partial"])(
    "falls back to all chats when source groups are %s and recovers",
    async (state) => {
      localStorage.setItem("qwenpaw_session_group_mode", "source");
      mockData([sessionA, { ...sessionB, source: "cron" }]);
      const initial = mockChatGroups();
      if (state === "empty") {
        mockChatGroups.mockReturnValue({ ...initial, groups: [] });
      }
      const view = renderWithProviders(<SidebarSessionList />);
      expect(await screen.findByTestId("session-item-sess-b")).toBeTruthy();
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
      expect(screen.queryByTestId("group-header-default")).toBeNull();
      expect(localStorage.getItem("qwenpaw_session_group_mode")).toBe("source");

      mockChatGroups.mockReturnValue({
        ...initial,
        groups: [
          ...initial.groups,
          { id: "cron", name: "Scheduled tasks", kind: "cron", order: 1 },
        ],
      });
      view.rerender(<SidebarSessionList />);
      expect(await screen.findByTestId("group-header-default")).toBeTruthy();
      expect(screen.getByTestId("group-header-cron")).toBeTruthy();
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
      expect(screen.getByTestId("session-item-sess-b")).toBeTruthy();
    },
  );

  it("renders group sections in source mode", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "source");
    mockData([sessionA, sessionB]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("group-header-default")).toBeTruthy();
    });
    expect(screen.queryByTestId("date-header")).toBeNull();
    expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    expect(screen.getByTestId("session-item-sess-b")).toBeTruthy();
  });

  it("renders a flat list in none mode", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "none");
    mockData([sessionA, sessionB]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    expect(screen.queryByTestId("date-header")).toBeNull();
    expect(screen.queryByTestId("group-header-default")).toBeNull();
    expect(screen.getByTestId("session-item-sess-b")).toBeTruthy();
  });

  it("cycles grouping directly without opening a menu and persists it", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    mockData([sessionA, sessionB]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getAllByTestId("date-header").length).toBeGreaterThan(0);
    });

    expect(screen.queryByText("Search conversations")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "By time" }));
    expect(localStorage.getItem("qwenpaw_session_group_mode")).toBe("source");
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "By source" }));

    await waitFor(() => {
      expect(screen.queryByTestId("date-header")).toBeNull();
    });
    expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    expect(localStorage.getItem("qwenpaw_session_group_mode")).toBe("none");
    fireEvent.click(await screen.findByRole("button", { name: "No grouping" }));
    expect(localStorage.getItem("qwenpaw_session_group_mode")).toBe("date");
  });

  it("restores the chosen grouping mode after a remount", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "none");
    mockData([sessionA]);
    const { unmount } = renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    unmount();

    mockData([sessionA]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    expect(screen.queryByTestId("date-header")).toBeNull();
    expect(screen.queryByTestId("group-header-default")).toBeNull();
  });

  describe("virtual row heights", () => {
    function conversationFixture(count: number) {
      return Array.from({ length: count }, (_, index) => ({
        ...sessionA,
        id: `session-${index + 1}`,
        name: `Conversation ${index + 1}`,
        updatedAt: new Date(Date.now() - index * 1000).toISOString(),
      }));
    }

    it("allocates 38px session rows and 36px group headers", async () => {
      localStorage.setItem("qwenpaw_session_group_mode", "source");
      mockData(conversationFixture(12));
      renderWithProviders(<SidebarSessionList />);
      await waitFor(() => {
        expect(screen.getByTestId("virtual-list")).toBeTruthy();
      });
      const list = mockListProps.current;
      expect(list).toBeTruthy();
      // rows: groupHeader(default, 12) followed by all 12 sessions;
      // session pitch includes the 2px row margin
      expect(list!.itemSize(0)).toBe(36);
      expect(list!.itemSize(1)).toBe(38);
      expect(list!.itemSize(11)).toBe(38);
    });

    it("allocates 36px date headers in date mode", async () => {
      localStorage.setItem("qwenpaw_session_group_mode", "date");
      mockData([sessionA]);
      renderWithProviders(<SidebarSessionList />);
      await waitFor(() => {
        expect(screen.getByTestId("virtual-list")).toBeTruthy();
      });
      const list = mockListProps.current!;
      // rows: dateHeader(today), session — headers share the group
      // header row height now that both are collapsible chips
      expect(list.itemSize(0)).toBe(36);
      expect(list.itemSize(1)).toBe(38);
    });

    it.each(["cron", "subagents"] as const)(
      "reserves the %s header's source spacing before a conversation",
      async (kind) => {
        localStorage.setItem("qwenpaw_session_group_mode", "source");
        mockData([{ ...sessionA, groupId: kind }]);
        mockChatGroups.mockReturnValue({
          groups: [
            {
              id: "default",
              name: "Uncategorized",
              kind: "default",
              order: 0,
              pinned: false,
            },
            { id: kind, name: kind, kind, order: 1, pinned: false },
          ],
          createGroup: vi.fn(),
          renameGroup: vi.fn(),
          pinGroup: vi.fn(),
          deleteGroup: vi.fn(),
          reorderGroups: vi.fn(),
        });
        renderWithProviders(<SidebarSessionList />);
        await waitFor(() => {
          expect(screen.getByTestId(`group-header-${kind}`)).toBeTruthy();
          expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
        });
        const list = mockListProps.current!;
        // The source chip is 32px high with 8px top / 2px bottom margins.
        expect(list.itemSize(0)).toBe(36);
        expect(list.itemSize(1)).toBe(42);
        expect(list.itemSize(2)).toBe(38);
      },
    );
  });

  it("shows empty groups in source mode", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "source");
    mockData([sessionA]);
    mockChatGroups.mockReturnValue({
      groups: [
        {
          id: "default",
          name: "Uncategorized",
          order: 0,
          kind: "default",
          pinned: false,
        },
        {
          id: "cron",
          name: "Scheduled tasks",
          order: 1,
          kind: "cron",
          pinned: false,
        },
      ],
      createGroup: vi.fn().mockResolvedValue({ id: "g-new" }),
      renameGroup: vi.fn(),
      pinGroup: vi.fn(),
      deleteGroup: vi.fn(),
      reorderGroups: vi.fn(),
    });
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("group-header-default")).toBeTruthy();
    });
    // empty groups stay visible: they are drop targets and move targets
    expect(screen.getByTestId("group-header-cron")).toBeTruthy();
    expect(mockListProps.current!.itemCount).toBe(3);
  });

  it("offers group creation only in source mode", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    mockData([sessionA]);
    const first = renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });

    // date mode: no New group entry
    expect(screen.queryByRole("button", { name: "New group" })).toBeNull();
    first.unmount();

    // source mode: the entry appears
    localStorage.setItem("qwenpaw_session_group_mode", "source");
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    });
    expect(
      await screen.findByRole("button", { name: "New group" }),
    ).toBeTruthy();
  });

  it("renders three date tiers and skips empty ones", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    const weekSession = {
      ...sessionA,
      id: "sess-week",
      name: "Week Chat",
      updatedAt: new Date(Date.now() - 3 * 86_400_000).toISOString(),
    };
    const oldSession = {
      ...sessionA,
      id: "sess-old",
      name: "Older Chat",
      updatedAt: new Date(Date.now() - 40 * 86_400_000).toISOString(),
    };
    // today + week present, month empty (must not render)
    mockData([sessionA, weekSession, oldSession]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getAllByTestId("date-header")).toHaveLength(3);
    });
    // the test i18n mock renders keys as labels; header text also
    // carries the count, so match by prefix
    expect(screen.getByText(/chat\.group\.today/)).toBeTruthy();
    expect(screen.getByText(/chat\.group\.week/)).toBeTruthy();
    expect(screen.getByText(/chat\.group\.older/)).toBeTruthy();
    expect(screen.queryByText(/chat\.group\.month/)).toBeNull();
  });

  it("floats pinned conversations to the top of their date tier", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    const pinnedOld = {
      ...sessionA,
      id: "sess-pinned-old",
      name: "Pinned Old",
      pinned: true,
      updatedAt: new Date(Date.now() - 40 * 86_400_000).toISOString(),
    };
    const plainOld = {
      ...sessionA,
      id: "sess-old",
      name: "Plain Old",
      updatedAt: new Date(Date.now() - 41 * 86_400_000).toISOString(),
    };
    mockData([pinnedOld, plainOld]);
    renderWithProviders(<SidebarSessionList />);
    await waitFor(() => {
      expect(screen.getAllByTestId("date-header")).toHaveLength(1);
    });
    const rows = Array.from(
      document.querySelectorAll("[data-testid^='session-item-']"),
    ).map((node) => node.getAttribute("data-testid"));
    expect(rows).toEqual([
      "session-item-sess-pinned-old",
      "session-item-sess-old",
    ]);
  });

  it("folds and unfolds date sections like group sections", async () => {
    localStorage.setItem("qwenpaw_session_group_mode", "date");
    const older = {
      ...sessionA,
      id: "sess-old",
      name: "Older Chat",
      updatedAt: new Date(Date.now() - 40 * 86_400_000).toISOString(),
    };
    mockData([sessionA, older]);
    renderWithProviders(<SidebarSessionList />);

    // two date sections, both expanded
    await waitFor(() => {
      expect(screen.getAllByTestId("date-header")).toHaveLength(2);
    });
    expect(screen.getByTestId("session-item-sess-old")).toBeTruthy();

    const headers = screen.getAllByTestId("date-header");
    expect(headers[0]).toHaveAttribute("aria-expanded", "true");

    // fold the "older" section (second header)
    fireEvent.click(headers[1]);
    await waitFor(() => {
      expect(screen.queryByTestId("session-item-sess-old")).toBeNull();
    });
    expect(screen.getByTestId("session-item-sess-a")).toBeTruthy();
    expect(screen.getAllByTestId("date-header")[1]).toHaveAttribute(
      "aria-expanded",
      "false",
    );

    // unfold again
    fireEvent.click(screen.getAllByTestId("date-header")[1]);
    await waitFor(() => {
      expect(screen.getByTestId("session-item-sess-old")).toBeTruthy();
    });
  });
});
