// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { IAgentScopeRuntimeWebUIMessage } from "@agentscope-ai/chat";

const state = vi.hoisted(() => ({
  messages: [] as IAgentScopeRuntimeWebUIMessage[],
  load: vi.fn(),
}));
vi.mock("use-context-selector", () => ({
  useContextSelector: (
    _context: unknown,
    select: (value: unknown) => unknown,
  ) => select({ messages: state.messages }),
}));
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereMessagesContext",
  () => ({
    ChatAnywhereMessagesContext: {},
  }),
);
vi.mock("./sessionApi", () => ({
  default: {
    loadUserMessageIndexPage: async (...args: unknown[]) => {
      const result = await state.load(...args);
      return Array.isArray(result)
        ? { items: result, total: result.length }
        : result;
    },
  },
}));
vi.mock("./HistoryMessageWindow", () => ({
  HistoryNavigationDirectory: ({
    activeMessageId,
    items,
    onSelect,
  }: {
    activeMessageId?: string;
    items: Array<{ messageId: string }>;
    onSelect: (item: { messageId: string }) => void;
  }) => (
    <>
      {items.map((item) => (
        <button key={item.messageId} onClick={() => onSelect(item)}>
          select-{item.messageId}
        </button>
      ))}
      <output data-testid="active-user">{activeMessageId}</output>
      <output data-testid="directory-ids">
        {items.map((item) => item.messageId).join(",")}
      </output>
    </>
  ),
}));
vi.mock("antd", () => ({
  Tooltip: ({ children }: { children: React.ReactNode }) => children,
  Popover: ({
    children,
    content,
  }: {
    children: React.ReactNode;
    content: React.ReactNode;
  }) => (
    <>
      {children}
      {content}
    </>
  ),
}));
import { ChatUserMessageNavigation } from "./ChatUserMessageNavigation";
import { historyMessageWindow } from "./historyMessageWindowStore";

afterEach(() => {
  cleanup();
  historyMessageWindow.end();
  state.load.mockReset();
  state.messages = [];
});

describe("unified navigation across history and live rendering", () => {
  it.each(["sdk", "client", "server"])(
    "keeps %s bubbles navigable as server identities arrive",
    async (prefix) => {
      const entries = [0, 1, 2, 3].map((i) => ({
        messageId: `server-${i}`,
        clientMessageId: `client-${i}`,
        preview: "same input",
        createdAt: "",
        anchor: `cursor-${i}`,
      }));
      const message = (i: number): IAgentScopeRuntimeWebUIMessage => ({
        id: `${prefix}-${i}`,
        role: "user",
        cards: [
          {
            code: "AgentScopeRuntimeRequestCard",
            data: {
              input: [
                {
                  metadata: { qwenpaw_client_message_id: `client-${i}` },
                  content: [{ text: "same input" }],
                },
              ],
            },
          },
        ],
      });
      state.messages = [0, 1, 2].map(message);
      state.load.mockResolvedValue(entries.slice(0, 3));
      const props = {
        sessionId: "chat",
        onNavigate: vi.fn(),
        onCancel: vi.fn(),
      };
      const view = () => (
        <div className="qwenpaw-chat-anywhere-layout-right">
          <div className="qwenpaw-chat-anywhere-message-list-bubble-scroll">
            {state.messages.map((item, i) => (
              <div
                key={item.id}
                id={item.id}
                data-role="user"
                ref={(node) => {
                  if (node)
                    node.getBoundingClientRect = () =>
                      ({
                        top:
                          (i + 1) * 100 - (node.parentElement?.scrollTop ?? 0),
                      }) as DOMRect;
                }}
              />
            ))}
          </div>
          <ChatUserMessageNavigation {...props} />
        </div>
      );
      const { rerender, container } = render(view());
      const scroll = container.querySelector<HTMLElement>(
        ".qwenpaw-chat-anywhere-message-list-bubble-scroll",
      )!;
      Object.defineProperties(scroll, {
        scrollHeight: { configurable: true, value: 1000 },
        clientHeight: { value: 100 },
      });
      scroll.scrollTop = 900;
      fireEvent.scroll(scroll);
      const previous = await screen.findByRole("button", {
        name: "Previous user message",
      });
      const next = screen.getByRole("button", { name: "Next user message" });
      await waitFor(() =>
        expect(screen.getByTestId("active-user").textContent).toBe("server-2"),
      );
      expect(previous).not.toBeDisabled();
      expect(next).toBeDisabled();

      // Add a live bubble before its server directory entry arrives.
      let resolveIndex!: (value: typeof entries) => void;
      state.load.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveIndex = resolve;
          }),
      );
      state.messages = [...state.messages, message(3)];
      rerender(view());
      scroll.scrollTop = 900;
      fireEvent.scroll(scroll);
      await waitFor(() =>
        expect(screen.getByTestId("active-user").textContent).toBe(
          `${prefix}-3`,
        ),
      );
      await act(async () => resolveIndex(entries));
      await waitFor(() =>
        expect(screen.getByTestId("active-user").textContent).toBe("server-3"),
      );
      expect(next).toBeDisabled();
      expect(previous).not.toBeDisabled();

      for (const i of [2, 1, 0]) {
        fireEvent.click(previous);
        fireEvent.scroll(scroll);
        expect(screen.getByTestId("active-user").textContent).toBe(
          `server-${i}`,
        );
        expect(scroll.scrollTop).toBe((i + 1) * 100 - 24);
      }
      expect(previous).toBeDisabled();
      expect(next).not.toBeDisabled();
      for (const i of [1, 2, 3]) {
        fireEvent.click(next);
        fireEvent.scroll(scroll);
        expect(screen.getByTestId("active-user").textContent).toBe(
          `server-${i}`,
        );
        expect(scroll.scrollTop).toBe((i + 1) * 100 - 24);
      }
      expect(next).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: "select-server-1" }));
      fireEvent.scroll(scroll);
      expect(screen.getByTestId("active-user").textContent).toBe("server-1");
      expect(scroll.scrollTop).toBe(176);
      fireEvent.wheel(scroll);
      scroll.scrollTop = 276;
      fireEvent.scroll(scroll);
      expect(screen.getByTestId("active-user").textContent).toBe("server-2");
      expect(previous).not.toBeDisabled();
      expect(next).not.toBeDisabled();
      expect(props.onNavigate).not.toHaveBeenCalled();
      expect(state.load).toHaveBeenCalledTimes(2);
    },
  );

  it("drops a superseded user after the index refreshes", async () => {
    const entry = (messageId: string) => ({
      messageId,
      preview: "input",
      createdAt: "",
      anchor: messageId,
    });
    state.load
      .mockResolvedValueOnce({
        items: [entry("old-0"), entry("old-1"), entry("old-2"), entry("old-3")],
        total: 4,
      })
      .mockResolvedValueOnce({
        items: [entry("old-1"), entry("old-2"), entry("new-3")],
        total: 4,
      });
    const props = { sessionId: "chat", onNavigate: vi.fn(), onCancel: vi.fn() };
    const view = () => (
      <div className="qwenpaw-chat-anywhere-layout-right">
        <ChatUserMessageNavigation {...props} />
      </div>
    );
    const { rerender } = render(view());
    await waitFor(() =>
      expect(screen.getByTestId("directory-ids").textContent).toBe(
        "old-0,old-1,old-2,old-3",
      ),
    );
    state.messages = [{ id: "new-3", role: "user", cards: [] }];
    rerender(view());
    await waitFor(() =>
      expect(screen.getByTestId("directory-ids").textContent).toBe(
        "old-0,old-1,old-2,new-3",
      ),
    );
  });

  it.each([0, 1, 2, 3])(
    "shows navigation only with at least three users (%i)",
    async (count) => {
      state.load.mockResolvedValue(
        Array.from({ length: count }, (_, i) => ({
          messageId: `u-${i}`,
          preview: "input",
          createdAt: "",
          anchor: `a-${i}`,
        })),
      );
      render(
        <div className="qwenpaw-chat-anywhere-layout-right">
          <ChatUserMessageNavigation
            sessionId="chat"
            onNavigate={vi.fn()}
            onCancel={vi.fn()}
          />
        </div>,
      );
      await waitFor(() => expect(state.load).toHaveBeenCalledOnce());
      await act(async () => {});
      expect(Boolean(screen.queryByRole("navigation"))).toBe(count >= 3);
    },
  );

  it("loads the preceding index page only when crossing its boundary", async () => {
    const entry = (i: number) => ({
      messageId: `u-${i}`,
      preview: "input",
      createdAt: "",
      anchor: `a-${i}`,
    });
    state.load
      .mockResolvedValueOnce({
        items: [entry(99)],
        total: 100,
        before: "older",
      })
      .mockResolvedValueOnce({ items: [entry(97), entry(98)], total: 100 });
    const onNavigate = vi.fn();
    render(
      <div className="qwenpaw-chat-anywhere-layout-right">
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={onNavigate}
          onCancel={vi.fn()}
        />
      </div>,
    );
    const previous = await screen.findByRole("button", {
      name: "Previous user message",
    });
    expect(state.load).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("button", { name: "User message directory" })
        .textContent,
    ).toBe("99+");
    fireEvent.click(previous);
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith(entry(98)));
    expect(state.load.mock.calls[1][1]).toBe("older");
  });
  it.each(["directory", "previous", "next"])(
    "issue 9071 phase2: anchorless live navigation returns to latest via %s",
    async (route) => {
      state.load.mockResolvedValue([]);
      state.messages = [1, 2, 3].map((n) => ({
        id: `live-${n}`,
        role: "user",
        cards: [],
      }));
      const onReturnToLatest = vi.fn();
      const onNavigate = vi.fn();
      historyMessageWindow.begin({
        sessionId: "chat",
        turnRows: [],
        canLoadOlder: false,
        userMessages: [],
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
        onNavigateToUserMessage: vi.fn(),
        onCancelPending: vi.fn(),
        onReturnToLatest,
      });
      render(
        <div className="qwenpaw-chat-anywhere-layout-right">
          <div data-history-message-window="true">
            {route === "next" && <div id="live-1" data-role="user" />}
          </div>
          <ChatUserMessageNavigation
            sessionId="chat"
            onNavigate={onNavigate}
            onCancel={vi.fn()}
          />
        </div>,
      );
      if (route === "next")
        fireEvent.click(
          await screen.findByRole("button", { name: "select-live-1" }),
        );
      fireEvent.click(
        await screen.findByRole("button", {
          name:
            route === "directory"
              ? "select-live-2"
              : route === "previous"
              ? "Previous user message"
              : "Next user message",
        }),
      );
      expect(onReturnToLatest).toHaveBeenCalledOnce();
      expect(onNavigate).not.toHaveBeenCalled();
    },
  );

  it("renders a new chat before a session identity exists", () => {
    render(
      <ChatUserMessageNavigation onNavigate={vi.fn()} onCancel={vi.fn()} />,
    );
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(state.load).not.toHaveBeenCalled();
  });

  it("locates the target without eagerly loading following turns", async () => {
    const entries = Array.from({ length: 5 }, (_, i) => ({
      messageId: `user-${i}`,
      preview: "input",
      createdAt: "",
      anchor: `cursor-${i}`,
    }));
    state.load.mockResolvedValue(entries);
    const onNavigate = vi.fn();
    render(
      <div className="qwenpaw-chat-anywhere-layout-right">
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={onNavigate}
          onCancel={vi.fn()}
        />
      </div>,
    );
    const previous = await screen.findByRole("button", {
      name: "Previous user message",
    });
    fireEvent.click(previous);
    expect(onNavigate).toHaveBeenCalledWith(entries[3]);
  });

  it("retains the full count, adds live input, and does not refetch on assistant deltas", async () => {
    const entries = Array.from({ length: 17 }, (_, i) => ({
      messageId: `user-${i}`,
      preview: "input",
      createdAt: "",
      anchor: `cursor-${i}`,
    }));
    state.load.mockResolvedValue(entries);
    const props = { sessionId: "chat", onNavigate: vi.fn(), onCancel: vi.fn() };
    const view = () => (
      <div className="qwenpaw-chat-anywhere-layout-right">
        <ChatUserMessageNavigation {...props} />
      </div>
    );
    const { rerender } = render(view());
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "User message directory" })
          .textContent,
      ).toBe("17"),
    );
    state.messages = [{ id: "live-user", role: "user", cards: [] }];
    rerender(view());
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "User message directory" })
          .textContent,
      ).toBe("18"),
    );
    const calls = state.load.mock.calls.length;
    state.messages = [
      ...state.messages,
      { id: "assistant", role: "assistant", cards: [] },
    ];
    rerender(view());
    expect(state.load).toHaveBeenCalledTimes(calls);
    expect(screen.getAllByRole("navigation")).toHaveLength(1);
    act(() => historyMessageWindow.end("chat"));
    expect(
      screen.getByRole("button", { name: "User message directory" })
        .textContent,
    ).toBe("18");
  });
});
