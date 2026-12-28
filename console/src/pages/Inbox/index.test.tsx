// @vitest-environment jsdom
/**
 * InboxPage render tests — regression family: inbox badge accuracy and
 * message lifecycle (filter/paginate/batch-select/mark-read round trips).
 * Heavy children are stubbed so the page's orchestration logic executes
 * under test.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, fireEvent, waitFor } from "@testing-library/react";
import React from "react";
import { Link } from "react-router-dom";
import { renderWithProviders } from "@/test/common_setup";

// ---- Hoisted mocks ---------------------------------------------------------

const mocks = vi.hoisted(() => ({
  inboxData: null as unknown,
  inboxOptions: null as unknown,
  pendingCount: 0,
  newArrival: false,
  approvals: [] as unknown[],
  applyApprovalSnapshot: (() => undefined) as (approvals: unknown[]) => void,
  sendApprovalCommand: vi.fn(),
  isApprovalPending: vi.fn(),
  stopChat: vi.fn(),
  getRealIdForSession: vi.fn((id: string) => id),
  getInboxTrace: vi.fn(),
  getInboxEvents: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  translate: (key: string, opts?: Record<string, unknown>) =>
    opts ? `${key}:${JSON.stringify(opts)}` : key,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: mocks.translate,
    i18n: { language: "en" },
  }),
}));

vi.mock("./hooks/useInboxData", () => ({
  useInboxData: (options: unknown) => {
    mocks.inboxOptions = options;
    return mocks.inboxData;
  },
  mapEventToPushMessage: (event: { id: string; read: boolean }) => event,
}));

vi.mock("../../api/modules/console", () => ({
  consoleApi: {
    getInboxEvents: (...args: unknown[]) => mocks.getInboxEvents(...args),
  },
}));

vi.mock("@/api/modules/community", () => ({
  communityConnectionApi: {
    status: () =>
      Promise.resolve({ status: "disconnected", sync_enabled: false }),
  },
}));

vi.mock("./hooks/useMailPendingCount", () => ({
  useMailPendingCount: () => ({
    pendingCount: mocks.pendingCount,
    refresh: vi.fn(),
    newArrival: mocks.newArrival,
    markSeen: vi.fn(),
  }),
}));

vi.mock("./hooks/useTraceViewer", () => ({
  useTraceViewer: (markRead: (id: string) => void) => ({
    detailOpen: false,
    selectedMessage: null,
    traceLoading: false,
    traceEvents: [],
    expandedTraceMap: {},
    traceContainerRef: { current: null },
    openMessageDetail: (m: { id: string; read: boolean }) => {
      if (!m.read) markRead(m.id);
    },
    closeDetail: vi.fn(),
    toggleTracePanel: vi.fn(),
    copyTraceBlock: vi.fn(),
    handleTraceScroll: vi.fn(),
  }),
}));

vi.mock("./components/MailAccessControlDrawer", () => ({
  MailAccessControlDrawer: ({ open }: { open?: boolean }) =>
    open ? <div data-testid="mail-acl-drawer" /> : null,
}));

vi.mock("./components/MailProcessingPauses", () => ({
  MailProcessingPauses: () => <div data-testid="mail-processing-pauses" />,
}));

vi.mock("./components", () => ({
  PushMessageCard: ({
    message,
    onView,
    onDelete,
    selected,
    onSelectChange,
  }: {
    message: { id: string; title: string; read: boolean };
    onView: (id: string) => void;
    onDelete: (id: string, trigger: HTMLElement) => void;
    selected?: boolean;
    onSelectChange?: (id: string, checked: boolean) => void;
  }) => (
    <div data-testid={`push-card-${message.id}`}>
      <span>{message.title}</span>
      <button
        data-testid={`view-${message.id}`}
        onClick={() => onView(message.id)}
      >
        view
      </button>
      <button
        data-testid={`del-${message.id}`}
        onClick={(e) => onDelete(message.id, e.currentTarget)}
      >
        del
      </button>

      {onSelectChange && (
        <input
          type="checkbox"
          data-testid={`sel-${message.id}`}
          checked={Boolean(selected)}
          onChange={(e) => onSelectChange(message.id, e.target.checked)}
        />
      )}
    </div>
  ),
}));

vi.mock("../../components/ApprovalCard/ApprovalCard", () => ({
  ApprovalCard: ({ requestId }: { requestId: string }) => (
    <div data-testid={`approval-card-${requestId}`} />
  ),
}));

vi.mock("../../contexts/ApprovalContext", () => ({
  useApprovalContext: () => {
    const [approvals, setApprovals] = React.useState(mocks.approvals);
    mocks.applyApprovalSnapshot = setApprovals;
    return { approvals, setApprovals };
  },
}));

vi.mock("../../hooks/useInboxWobble", () => ({
  useInboxWobble: () => [true, vi.fn()],
}));

vi.mock("../../api/modules/commands", () => ({
  commandsApi: {
    sendApprovalCommand: (...a: unknown[]) => mocks.sendApprovalCommand(...a),
    isApprovalPending: mocks.isApprovalPending,
  },
}));

vi.mock("../../api/modules/chat", () => ({
  chatApi: { stopChat: (...a: unknown[]) => mocks.stopChat(...a) },
}));

vi.mock("../Chat/sessionApi", () => ({
  default: {
    getRealIdForSession: (id: string) => mocks.getRealIdForSession(id),
  },
}));

vi.mock("../../stores/agentStore", () => ({
  useAgentStore: (selector?: (s: { agents: unknown[] }) => unknown) =>
    selector ? selector({ agents: [] }) : { agents: [] },
}));

vi.mock("react-markdown", () => ({ default: () => null }));
vi.mock("remark-gfm", () => ({ default: () => null }));
vi.mock("@/components/Markdown/externalLinkComponents", () => ({
  externalLinkMarkdownComponents: {},
}));
vi.mock("./utils/traceUtils", async () => {
  const actual = await vi.importActual<object>("./utils/traceUtils");
  return { ...actual };
});

vi.mock("lucide-react", async () => {
  const actual = await vi.importActual<object>("lucide-react");
  const make = (n: string) =>
    function Icon() {
      return <span data-testid={`icon-${n}`} />;
    };
  return {
    ...actual,
    PackageOpen: make("pkg"),
    Bell: make("bell"),
    BellRing: make("bellring"),
  };
});

vi.mock("@ant-design/icons", () => ({
  BulbOutlined: () => null,
  CopyOutlined: () => null,
  DownOutlined: () => null,
  SafetyOutlined: () => null,
  ToolOutlined: () => null,
}));

// antd: keep Tabs functional enough to switch, stub the rest
vi.mock("antd", async () => {
  const actual = await vi.importActual<Record<string, unknown>>("antd");
  const Tabs = ({
    activeKey,
    onChange,
    items = [],
  }: {
    activeKey?: string;
    onChange?: (k: string) => void;
    items?: Array<{
      key: string;
      label: React.ReactNode;
      children?: React.ReactNode;
    }>;
  }) => (
    <div>
      {items.map((item) => (
        <button
          key={item.key}
          data-testid={`inbox-tab-${item.key}`}
          data-active={item.key === activeKey}
          onClick={() => onChange?.(item.key)}
        >
          {item.label}
        </button>
      ))}
      {items.find((i) => i.key === activeKey)?.children}
    </div>
  );
  const Empty = ({ description }: { description?: React.ReactNode }) => (
    <div data-testid="inbox-empty">{description}</div>
  );
  const Pagination = ({
    current,
    onChange,
  }: {
    current?: number;
    onChange?: (p: number) => void;
  }) => (
    <button
      data-testid="inbox-next-page"
      onClick={() => onChange?.((current ?? 1) + 1)}
    >
      next
    </button>
  );
  const actualMessage = actual.message as Record<string, unknown>;
  return {
    ...actual,
    message: { ...actualMessage, warning: mocks.warn, error: mocks.error },
    Tabs,
    Empty,
    Pagination,
  };
});

import InboxPage from "./index";
import type { PushMessage } from "./types";

// ---- Fixtures --------------------------------------------------------------

function pushMsg(
  id: string,
  overrides: Partial<PushMessage> = {},
): PushMessage {
  return {
    id,
    channelType: "email",
    channelName: "Mail",
    title: `msg-${id}`,
    content: "body",
    sender: { userId: "u", username: "U" },
    createdAt: new Date(0),
    read: false,
    metadata: { sourceType: "mail", agentId: "default" },
    ...overrides,
  } as PushMessage;
}

function makeInboxData(messages: PushMessage[], summaryUnread = 0) {
  mocks.inboxData = {
    summary: {
      approvals: { total: 0, urgent: 0 },
      pushMessages: { total: messages.length, unread: summaryUnread },
      harvests: { total: 0, active: 0 },
    },
    pushMessages: messages,
    harvests: [],
    markMessageAsRead: vi.fn(),
    markAllMessagesAsRead: vi.fn().mockResolvedValue(summaryUnread),
    deleteMessages: vi.fn().mockResolvedValue([]),
    triggerHarvest: vi.fn(),
    refreshPushMessages: vi.fn(),
    pushMessagesLoading: false,
    pushMessagesError: null,
  };
  return mocks.inboxData as {
    pushMessagesLoading: boolean;
    pushMessagesError: Error | null;
    markMessageAsRead: ReturnType<typeof vi.fn>;
    markAllMessagesAsRead: ReturnType<typeof vi.fn>;
    deleteMessages: ReturnType<typeof vi.fn>;
    refreshPushMessages: ReturnType<typeof vi.fn>;
  };
}

beforeEach(() => {
  mocks.pendingCount = 0;
  mocks.newArrival = false;
  mocks.approvals = [];
  mocks.isApprovalPending.mockReset().mockResolvedValue(true);
  mocks.warn.mockClear();
  mocks.error.mockClear();
  localStorage.clear();
});

// ---- Tests -----------------------------------------------------------------

describe("InboxPage", () => {
  it.each([false, true])(
    "focuses only the requested approval when Inbox is already mounted=%s",
    async (mounted) => {
      makeInboxData([]);
      const target = {
        request_id: "target",
        created_at: Date.now() / 1000,
        timeout_seconds: 60,
      };
      mocks.approvals = [{ ...target, request_id: "other" }, target];
      const path = "/inbox?tab=approvals&approval=target";
      renderWithProviders(
        <>
          <Link to={path}>Open target</Link>
          <InboxPage />
        </>,
        { initialEntries: [mounted ? "/inbox?tab=messages" : path] },
      );
      if (mounted)
        fireEvent.click(screen.getByRole("link", { name: "Open target" }));
      const card = await screen.findByTestId("approval-card-target");
      await waitFor(() => expect(card.parentElement).toHaveFocus());
      expect(
        screen.getByTestId("approval-card-other").parentElement,
      ).not.toHaveFocus();
      expect(mocks.isApprovalPending).toHaveBeenCalledExactlyOnceWith("target");
    },
  );

  it("reports a notification whose request is no longer pending", async () => {
    makeInboxData([]);
    mocks.isApprovalPending.mockResolvedValue(false);
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?tab=approvals&approval=resolved-request"],
    });
    await waitFor(() =>
      expect(mocks.warn).toHaveBeenCalledWith("approval.unavailable"),
    );
    expect(screen.queryByTestId("approval-card-resolved-request")).toBeNull();
  });

  it("never adds a card after a stale positive deep-link check", async () => {
    makeInboxData([]);
    const target = {
      request_id: "target",
      created_at: Date.now() / 1000,
      timeout_seconds: 60,
    };
    let resolveCheck!: (pending: boolean) => void;
    mocks.isApprovalPending.mockReturnValue(
      new Promise<boolean>((resolve) => {
        resolveCheck = resolve;
      }),
    );
    mocks.approvals = [target];
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?tab=approvals&approval=target"],
    });
    expect(screen.getByTestId("approval-card-target")).toBeInTheDocument();

    act(() => mocks.applyApprovalSnapshot([]));
    await act(async () => resolveCheck(true));

    expect(
      screen.queryByTestId("approval-card-target"),
    ).not.toBeInTheDocument();
  });

  it("focuses a verified card when it arrives from polling", async () => {
    makeInboxData([]);
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?tab=approvals&approval=target"],
    });
    await act(async () => {});
    expect(
      screen.queryByTestId("approval-card-target"),
    ).not.toBeInTheDocument();

    act(() =>
      mocks.applyApprovalSnapshot([
        {
          request_id: "target",
          created_at: Date.now() / 1000,
          timeout_seconds: 60,
        },
      ]),
    );

    expect(
      screen.getByTestId("approval-card-target").parentElement,
    ).toHaveFocus();
  });

  it("opens a notification event even when it is outside the loaded list", async () => {
    const data = makeInboxData([]);
    mocks.getInboxEvents.mockResolvedValue({
      events: [{ id: "older-event", read: false }],
    });
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?tab=messages&event=older-event"],
    });
    await waitFor(() =>
      expect(data.markMessageAsRead).toHaveBeenCalledWith("older-event"),
    );
    expect(mocks.getInboxEvents).toHaveBeenCalledWith({
      event_id: "older-event",
      limit: 1,
    });
  });

  it("keeps local cards visible with an explicit retryable community source error", () => {
    makeInboxData([pushMsg("local")]);
    const data = mocks.inboxData as {
      pushMessagesError?: Error;
      refreshPushMessages: ReturnType<typeof vi.fn>;
    };
    data.pushMessagesError = new Error("community_history_unavailable");
    renderWithProviders(<InboxPage />);
    expect(screen.getByTestId("push-card-local")).toBeInTheDocument();
    expect(
      screen.getByText("communityInbox.historyUnavailable"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    expect(data.refreshPushMessages).toHaveBeenCalled();
  });

  it("does not present broken community history as an empty community inbox", () => {
    makeInboxData([]);
    (mocks.inboxData as { pushMessagesError?: Error }).pushMessagesError =
      new Error("community_history_unavailable");
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?source=community"],
    });
    expect(
      screen.getByText("communityInbox.historyUnavailable"),
    ).toBeInTheDocument();
    expect(screen.queryByText("communityInbox.empty")).not.toBeInTheDocument();
  });

  it("opens the community source from a deep link and disables the Agent filter", async () => {
    makeInboxData([]);
    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?source=community"],
    });
    await waitFor(() =>
      expect(
        screen.getByText("communityInbox.connectHint"),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByRole("combobox", { name: "inbox.filterByAgent" }),
    ).toBeDisabled();
    expect(mocks.inboxOptions).toEqual({
      sourceType: "community",
      agentId: undefined,
      page: 1,
      pageSize: 5,
      unreadOnly: false,
    });
    expect(screen.getByText("communityInbox.markAllRead")).toBeInTheDocument();
  });

  it("requests a different server page while retaining the server total", async () => {
    makeInboxData([pushMsg("m1")]);
    (
      mocks.inboxData as { summary: { pushMessages: { total: number } } }
    ).summary.pushMessages.total = 405;
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("inbox-next-page"));
    await waitFor(() =>
      expect(mocks.inboxOptions).toEqual(
        expect.objectContaining({ page: 2, pageSize: 5 }),
      ),
    );
  });

  it("selects community in an already open Inbox when an OS notification is clicked", async () => {
    localStorage.setItem("qwenpaw.inbox.activeTab", "approvals");
    makeInboxData([]);
    renderWithProviders(<InboxPage />);
    act(() =>
      window.dispatchEvent(
        new CustomEvent("qwenpaw:inbox-open", {
          detail: { tab: "messages", sourceType: "community" },
        }),
      ),
    );
    await waitFor(() =>
      expect(mocks.inboxOptions).toEqual(
        expect.objectContaining({
          sourceType: "community",
          agentId: undefined,
          page: 1,
        }),
      ),
    );
    expect(screen.getByTestId("inbox-tab-messages")).toHaveAttribute(
      "data-active",
      "true",
    );
  });

  it("renders the messages tab with push cards", async () => {
    makeInboxData([pushMsg("m1"), pushMsg("m2")]);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("push-card-m1")).toBeTruthy();
      expect(screen.getByTestId("push-card-m2")).toBeTruthy();
    });
  });

  it("toggles the unreadOnly filter and passes it to the hook", async () => {
    makeInboxData([pushMsg("m1")]);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("push-card-m1")).toBeTruthy();
    });
    // Initially unreadOnly is false
    expect(mocks.inboxOptions).toEqual(
      expect.objectContaining({ unreadOnly: false }),
    );
    // Toggle the checkbox
    const toggle = screen.getByRole("checkbox", { name: "inbox.unreadOnly" });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();
    await waitFor(() =>
      expect(mocks.inboxOptions).toEqual(
        expect.objectContaining({ unreadOnly: true, page: 1 }),
      ),
    );
  });

  it("shows the empty state when there are no messages", async () => {
    makeInboxData([]);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("inbox-empty")).toBeTruthy();
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows loading instead of an empty result during the initial fetch", () => {
    const data = makeInboxData([]);
    data.pushMessagesLoading = true;
    renderWithProviders(<InboxPage />);

    expect(screen.getByRole("status")).toHaveTextContent("common.loading");
    expect(screen.queryByTestId("inbox-empty")).toBeNull();
  });

  it("retries an empty-cache failure and renders the recovered message", async () => {
    const data = makeInboxData([]);
    data.pushMessagesError = new Error("offline");
    const { rerender } = renderWithProviders(<InboxPage />);

    expect(screen.getByRole("alert")).toHaveTextContent("inbox.loadFailed");
    expect(screen.queryByTestId("inbox-empty")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    expect(data.refreshPushMessages).toHaveBeenCalledTimes(1);

    makeInboxData([pushMsg("recovered")]);
    rerender(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("push-card-recovered")).toBeTruthy();
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps stale rows visible with a non-destructive retry affordance", () => {
    const data = makeInboxData([pushMsg("stale")]);
    data.pushMessagesError = new Error("offline");
    renderWithProviders(<InboxPage />);

    expect(screen.getByTestId("push-card-stale")).toBeTruthy();
    expect(screen.getByRole("alert")).toHaveTextContent("inbox.loadFailed");
    expect(screen.queryByTestId("inbox-empty")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));
    expect(data.refreshPushMessages).toHaveBeenCalledTimes(1);
  });

  it("persists the active tab to localStorage and restores it", async () => {
    localStorage.setItem("qwenpaw.inbox.activeTab", "approvals");
    makeInboxData([]);
    mocks.approvals = [{ request_id: "r1" }];
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("inbox-tab-approvals")).toBeTruthy();
    });
    expect(
      (screen.getByTestId("inbox-tab-approvals") as HTMLElement).dataset.active,
    ).toBe("true");
  });

  it("opens approvals from the notification link over the stored tab", () => {
    localStorage.setItem("qwenpaw.inbox.activeTab", "messages");
    makeInboxData([]);
    mocks.approvals = [{ request_id: "r1" }];

    renderWithProviders(<InboxPage />, {
      initialEntries: ["/inbox?tab=approvals"],
    });

    expect(screen.getByTestId("inbox-tab-approvals")).toHaveAttribute(
      "data-active",
      "true",
    );
    expect(screen.getByTestId("approval-card-r1")).toBeInTheDocument();
  });

  it("reopens approvals from a repeated notification link", async () => {
    makeInboxData([]);
    mocks.approvals = [{ request_id: "r1" }];
    renderWithProviders(
      <>
        <InboxPage />
        <Link to="/inbox?tab=approvals">Open pending approvals</Link>
      </>,
      { initialEntries: ["/inbox?tab=approvals"] },
    );
    fireEvent.click(screen.getByTestId("inbox-tab-messages"));
    expect(screen.getByTestId("inbox-tab-messages")).toHaveAttribute(
      "data-active",
      "true",
    );

    fireEvent.click(
      screen.getByRole("link", { name: "Open pending approvals" }),
    );

    await waitFor(() => {
      expect(screen.getByTestId("approval-card-r1")).toBeInTheDocument();
    });
  });

  it("switches tabs and writes the choice back to localStorage", async () => {
    makeInboxData([pushMsg("m1")]);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("inbox-tab-approvals")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("inbox-tab-approvals"));
    await waitFor(() => {
      expect(localStorage.getItem("qwenpaw.inbox.activeTab")).toBe("approvals");
    });
  });

  it("marks a message read when viewing it", async () => {
    const data = makeInboxData([pushMsg("m1", { read: false })]);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByTestId("view-m1")).toBeTruthy();
    });
    fireEvent.click(screen.getByTestId("view-m1"));
    expect(data.markMessageAsRead).toHaveBeenCalledWith("m1");
  });

  it("marks all read and reports the count", async () => {
    const data = makeInboxData([pushMsg("m1"), pushMsg("m2")], 2);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      expect(screen.getByText("inbox.markAllRead")).toBeTruthy();
    });
    fireEvent.click(screen.getByText("inbox.markAllRead"));
    await waitFor(() => {
      expect(data.markAllMessagesAsRead).toHaveBeenCalled();
    });
  });

  it("explains there is nothing to mark when no unread messages", async () => {
    makeInboxData([pushMsg("m1", { read: true })], 0);
    renderWithProviders(<InboxPage />);
    await waitFor(() => {
      const btn = screen.getByText("inbox.markAllRead").closest("button");
      expect(btn?.disabled).toBe(true);
    });
  });

  it("reviews a single deletion and restores focus on cancel without marking read", async () => {
    const data = makeInboxData([pushMsg("m1")]);
    renderWithProviders(<InboxPage />);
    const trigger = screen.getByTestId("del-m1");
    fireEvent.click(trigger);
    expect(screen.getByText("inbox.deleteImpact")).toBeTruthy();
    expect(screen.getByText("confirmation.deleteMessage")).toBeTruthy();
    fireEvent.click(screen.getByText("common.cancel"));
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(data.deleteMessages).not.toHaveBeenCalled();
    expect(data.markMessageAsRead).not.toHaveBeenCalled();
    fireEvent.click(trigger);
    fireEvent.click(screen.getByText("confirmation.deleteMessage"));
    expect(data.deleteMessages).toHaveBeenCalledExactlyOnceWith(["m1"]);
    expect(data.markMessageAsRead).not.toHaveBeenCalled();
  });
  it("starts with a direct check and waits for explicit confirmation", () => {
    const data = makeInboxData([pushMsg("m1")]);
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("sel-m1"));
    fireEvent.click(screen.getByText("common.delete"));
    expect(data.deleteMessages).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("confirmation.deleteMessage"));
    expect(data.deleteMessages).toHaveBeenCalledExactlyOnceWith(["m1"]);
  });
  it("waits for batch deletion and keeps failed messages selected for retry", async () => {
    const data = makeInboxData([pushMsg("m1"), pushMsg("m2")]);
    let finishDelete!: (deletedIds: string[]) => void;
    data.deleteMessages.mockReturnValueOnce(
      new Promise<string[]>((resolve) => {
        finishDelete = resolve;
      }),
    );
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("sel-m1"));
    fireEvent.click(screen.getByTestId("sel-m2"));
    fireEvent.click(screen.getByText("common.delete"));
    fireEvent.click(screen.getByText("confirmation.deleteSelectedMessages"));
    expect(
      screen
        .getByText("confirmation.deleteSelectedMessages")
        .closest("button")
        ?.getAttribute("class"),
    ).toContain("loading");
    expect(data.deleteMessages).toHaveBeenCalledWith(["m1", "m2"]);
    expect(screen.getByTestId("sel-m1")).toBeChecked();
    expect(screen.getByTestId("sel-m2")).toBeChecked();

    await act(async () => finishDelete(["m1"]));
    expect(screen.getByTestId("sel-m1")).not.toBeChecked();
    expect(screen.getByTestId("sel-m2")).toBeChecked();
    expect(screen.getByRole("alert").textContent).toContain(
      "inbox.deleteRetryHint",
    );

    await act(async () => {
      fireEvent.click(screen.getByText("inbox.retryDelete"));
    });
    expect(data.deleteMessages).toHaveBeenLastCalledWith(["m2"]);
  });

  it("dismisses a pending delete without reopening on late failure", async () => {
    const data = makeInboxData([pushMsg("m1")]);
    let finish!: (ids: string[]) => void;
    data.deleteMessages.mockReturnValueOnce(
      new Promise<string[]>((resolve) => {
        finish = resolve;
      }),
    );
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("del-m1"));
    fireEvent.click(screen.getByText("confirmation.deleteMessage"));
    fireEvent.click(screen.getByText("common.close"));
    expect(screen.queryByText("common.close")).toBeNull();
    await act(async () => finish([]));
    expect(screen.queryByText("inbox.retryDelete")).toBeNull();
    expect(data.deleteMessages).toHaveBeenCalledTimes(1);
  });
  it("ignores stale retry results after switching away and back", async () => {
    const data = makeInboxData([pushMsg("m1")]);
    let finish!: (ids: string[]) => void;
    data.deleteMessages.mockReturnValueOnce(
      new Promise<string[]>((resolve) => {
        finish = resolve;
      }),
    );
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("del-m1"));
    fireEvent.click(screen.getByText("confirmation.deleteMessage"));
    fireEvent.click(screen.getByTestId("inbox-tab-approvals"));
    fireEvent.click(screen.getByTestId("inbox-tab-messages"));
    await act(async () => finish([]));
    expect(data.deleteMessages).toHaveBeenCalledExactlyOnceWith(["m1"]);
    expect(screen.queryByText("inbox.retryDelete")).toBeNull();
    expect(screen.getByTestId("sel-m1")).not.toBeChecked();
  });
  it("clears the selection on exit, filter or tab change", () => {
    makeInboxData([pushMsg("m1")]);
    renderWithProviders(<InboxPage />);
    const select = () => fireEvent.click(screen.getByTestId("sel-m1"));
    select();
    fireEvent.click(screen.getByLabelText("inbox.exitBatch"));
    expect(screen.getByTestId("sel-m1")).not.toBeChecked();
    select();
    fireEvent.click(screen.getByText("inbox.unreadOnly"));
    expect(screen.getByTestId("sel-m1")).not.toBeChecked();
    select();
    fireEvent.click(screen.getByTestId("inbox-tab-approvals"));
    fireEvent.click(screen.getByTestId("inbox-tab-messages"));
    expect(screen.getByTestId("sel-m1")).not.toBeChecked();
  });
  it("opens the mail access control drawer", async () => {
    makeInboxData([]);
    mocks.pendingCount = 3;
    renderWithProviders(<InboxPage />);
    // The drawer entry is a button in the page header area
    const entry = screen
      .getAllByRole("button")
      .find((b) => b.textContent?.includes("inbox.mailAccessControl"));
    expect(entry).toBeTruthy();
    fireEvent.click(entry!);
    await waitFor(() => {
      expect(screen.getByTestId("mail-acl-drawer")).toBeTruthy();
    });
  });

  it("shows approval cards on the approvals tab", async () => {
    makeInboxData([]);
    mocks.approvals = [
      { request_id: "r1", root_session_id: "s1", tool_name: "bash" },
    ];
    renderWithProviders(<InboxPage />);
    fireEvent.click(screen.getByTestId("inbox-tab-approvals"));
    await waitFor(() => {
      expect(screen.getByTestId("approval-card-r1")).toBeTruthy();
    });
  });
});
