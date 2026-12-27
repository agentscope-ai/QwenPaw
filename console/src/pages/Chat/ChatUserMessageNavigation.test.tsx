// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";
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
import { MeasuredMessageWindow } from "./MeasuredMessageWindow";
import { ChatUserMessageNavigation } from "./ChatUserMessageNavigation";
import { historyMessageWindow } from "./historyMessageWindowStore";
import { useSteerStore } from "../../stores/steerStore";
import { preserveReverseMessageViewport } from "./messageScroll";

afterEach(() => {
  cleanup();
  historyMessageWindow.end();
  state.load.mockReset();
  state.messages = [];
  useSteerStore.setState({ receipts: {}, retry: {}, historySync: {} });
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

  it.each(["success", "retry", "wheel", "session"])(
    "handles previous page navigation after %s",
    async (scenario) => {
      const entry = (i: number) => ({
        messageId: `u-${i}`,
        preview: "input",
        createdAt: "",
        anchor: `a-${i}`,
      });
      let finish!: () => void;
      const older = new Promise((resolve) => {
        finish = () => resolve({ items: [entry(97), entry(98)], total: 100 });
      });
      state.load.mockResolvedValueOnce({
        items: [entry(99)],
        total: 100,
        before: "older",
      });
      if (scenario === "retry")
        state.load.mockRejectedValueOnce(new Error("offline"));
      state.load.mockReturnValueOnce(older).mockResolvedValue([]);
      const onNavigate = vi.fn();
      const view = (sessionId: string) => (
        <div className="qwenpaw-chat-anywhere-layout-right">
          <ChatUserMessageNavigation
            sessionId={sessionId}
            onNavigate={onNavigate}
            onCancel={vi.fn()}
          />
        </div>
      );
      const { container, rerender } = render(view("chat"));
      const previous = await screen.findByRole("button", {
        name: "Previous user message",
      });
      expect(state.load).toHaveBeenCalledOnce();
      expect(
        screen.getByRole("button", { name: "User message directory" })
          .textContent,
      ).toBe("99+");
      fireEvent.click(previous);
      if (scenario === "retry") {
        await waitFor(() => expect(previous).not.toBeDisabled());
        expect(onNavigate).not.toHaveBeenCalled();
        fireEvent.click(previous);
      }
      if (scenario === "wheel") fireEvent.wheel(container.firstElementChild!);
      if (scenario === "session") rerender(view("other"));
      await act(async () => {
        finish();
        await older;
      });
      if (scenario === "wheel" || scenario === "session")
        expect(onNavigate).not.toHaveBeenCalled();
      else expect(onNavigate).toHaveBeenCalledWith(entry(98));
      expect(state.load.mock.calls[1][1]).toBe("older");
    },
  );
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

it.each([
  [false, false, false],
  [true, false, false],
  [true, true, false],
  [true, false, true],
])(
  "keeps previous available at an unindexed tail, receipt=%s, assignId=%s, overlap=%s",
  async (withReceipt, assignId, overlap) => {
    const entries = [1, 2, 3].map((n) => ({
      messageId: `u-${n}`,
      preview: `input ${n}`,
      createdAt: new Date((1699999900 + n) * 1000).toISOString(),
      anchor: `a-${n}`,
    }));
    state.load.mockResolvedValue({
      items: entries,
      total: 30,
      before: "older",
    });
    state.messages = [
      ...entries.map((item) => ({
        id: item.messageId,
        role: "user",
        cards: [],
      })),
      {
        id: "response",
        role: "assistant",
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              metadata: { turn_id: "t", steer_scope: "scope" },
              output: [],
            },
          },
        ],
      },
    ] as IAgentScopeRuntimeWebUIMessage[];
    if (overlap)
      historyMessageWindow.begin({
        sessionId: "chat",
        turnRows: [[state.messages[3]]],
        canLoadOlder: false,
        userMessages: entries,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
        onNavigateToUserMessage: vi.fn(),
        onCancelPending: vi.fn(),
      });
    const props = { sessionId: "chat", onNavigate: vi.fn(), onCancel: vi.fn() };
    let fractionalOffset = 0;
    let steerId = assignId ? "client-steer" : "steer";
    const view = () => (
      <div className="qwenpaw-chat-anywhere-layout-right">
        <div className="qwenpaw-chat-anywhere-message-list-bubble-scroll">
          {[...entries.map((item) => item.messageId), steerId].map((id, i) => (
            <div
              key={i}
              id={id}
              data-role="user"
              ref={(node) => {
                if (node)
                  node.getBoundingClientRect = () =>
                    ({
                      top:
                        (i + 1) * 100 +
                        fractionalOffset -
                        (node.parentElement?.scrollTop ?? 0),
                    }) as DOMRect;
              }}
            />
          ))}
        </div>
        <ChatUserMessageNavigation {...props} />
      </div>
    );
    const { container, rerender } = render(view());
    const previous = await screen.findByRole("button", {
      name: "Previous user message",
    });
    const next = screen.getByRole("button", { name: "Next user message" });
    const receipt = {
      turn_id: "t",
      client_message_id: "client-steer",
      user_message_id: assignId ? "" : "steer",
      content: [{ type: "text", text: "correction" }],
      append_seq: 1,
      revision: 1,
      status: assignId ? "submitting" : "accepted",
      created_at: 1700000000,
    };
    if (withReceipt)
      act(() => useSteerStore.getState().merge("scope", [receipt]));
    const scroll = container.querySelector<HTMLElement>(
      ".qwenpaw-chat-anywhere-message-list-bubble-scroll",
    )!;
    Object.defineProperties(scroll, {
      scrollHeight: { value: 1000 },
      clientHeight: { value: 100 },
    });
    scroll.scrollTop = 900;
    fireEvent.scroll(scroll);
    expect(previous).not.toBeDisabled();
    expect(next).toBeDisabled();
    if (withReceipt) {
      expect(screen.getByTestId("directory-ids").textContent).toBe(
        `u-1,u-2,u-3,${steerId}`,
      );
      expect(screen.getByTestId("active-user").textContent).toBe(steerId);
      expect(
        screen.getByRole("button", { name: "User message directory" }),
      ).toHaveTextContent("31");
    }
    const calls = state.load.mock.calls.length;
    fireEvent.click(previous);
    expect(state.load.mock.calls.length).toBe(calls);
    expect(scroll.scrollTop).toBe(276);
    expect(props.onNavigate).not.toHaveBeenCalled();
    if (withReceipt) {
      expect(next).not.toBeDisabled();
      fireEvent.click(next);
      expect(scroll.scrollTop).toBe(376);
      expect(next).toBeDisabled();
      steerId = "steer";
      receipt.user_message_id = steerId;
      act(() =>
        useSteerStore
          .getState()
          .merge("scope", [{ ...receipt, status: "accepted", revision: 2 }]),
      );
      rerender(view());
      fractionalOffset = 80;
      fireEvent(
        scroll,
        new Event("chat-message-window-rendered", { bubbles: true }),
      );
      expect(scroll.scrollTop).toBe(456);
      const response = state.messages[3].cards![0].data as {
        output: unknown[];
      };
      response.output = [
        {
          id: "steer",
          role: "user",
          content: receipt.content,
          metadata: {
            input_kind: "steer",
            client_message_id: "client-steer",
            timestamp: new Date(receipt.created_at * 1000).toISOString(),
          },
        },
      ];
      act(() =>
        useSteerStore
          .getState()
          .merge("scope", [{ ...receipt, status: "applied", revision: 3 }]),
      );
      rerender(view());
      await act(async () => {});
      expect(screen.getByTestId("directory-ids").textContent).toBe(
        `u-1,u-2,u-3,${steerId}`,
      );
      expect(screen.getByTestId("active-user").textContent).toBe(steerId);
      expect(scroll.scrollTop).toBe(456);
      expect(previous).not.toBeDisabled();
      expect(next).toBeDisabled();
      fractionalOffset = 0.5;
      fireEvent.pointerDown(previous);
      fireEvent.scroll(scroll);
      fireEvent.click(previous);
      expect(screen.getByTestId("active-user").textContent).toBe("u-3");
      fireEvent.pointerDown(next);
      fireEvent.scroll(scroll);
      fireEvent.click(next);
      expect(screen.getByTestId("active-user").textContent).toBe(steerId);
      expect(next).toBeDisabled();
    } else {
      expect(next).toBeDisabled();
      fireEvent.click(previous);
      expect(scroll.scrollTop).toBe(176);
      expect(next).not.toBeDisabled();
    }
  },
);

it.each(["wheel", "keydown", "pointerdown", "touchstart"])(
  "releases navigation through %s and resumes viewport preservation",
  async (event) => {
    const entries = [1, 2, 3].map((n) => ({
      messageId: `u-${n}`,
      preview: "input",
      createdAt: "",
      anchor: "",
    }));
    state.load.mockResolvedValue(entries);
    state.messages = entries.map((item) => ({
      id: item.messageId,
      role: "user",
      cards: [],
    }));
    const callbacks: Array<() => void> = [];
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(callback: ResizeObserverCallback) {
          callbacks.push(() => callback([], this));
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const { container } = render(
      <div className="qwenpaw-chat-anywhere-layout-right">
        <div className="qwenpaw-chat-anywhere-message-list-bubble-scroll bubble-list-order-desc">
          {[3, 2, 1].map((n) => (
            <div key={n} id={`u-${n}`} data-role="user" />
          ))}
        </div>
        <textarea aria-label="composer" />
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={vi.fn()}
          onCancel={vi.fn()}
        />
      </div>,
    );
    const root = container.firstElementChild as HTMLElement;
    const scroll = root.firstElementChild as HTMLElement;
    let growth = 0;
    Object.defineProperties(scroll, {
      scrollHeight: { value: 1000 },
      clientHeight: { value: 200 },
    });
    scroll.getBoundingClientRect = () => new DOMRect(0, 0, 600, 200);
    [...scroll.children].forEach((node, index) => {
      node.getBoundingClientRect = () =>
        new DOMRect(0, -index * 100 + growth - scroll.scrollTop, 600, 100);
    });
    const dispose = preserveReverseMessageViewport(root);
    try {
      fireEvent.click(
        await screen.findByRole("button", { name: "select-u-2" }),
      );
      const pinned = scroll.scrollTop;
      fireEvent.pointerDown(
        screen.getByRole("button", { name: "Previous user message" }),
      );
      act(() => callbacks.forEach((callback) => callback()));
      expect(scroll.scrollTop).toBe(pinned);
      const target =
        event === "pointerdown" ? screen.getByRole("textbox") : scroll;
      fireEvent(target, new Event(event, { bubbles: true }));
      scroll.scrollTop = -150;
      fireEvent.scroll(scroll);
      const reading = scroll.children[0].getBoundingClientRect().top;
      growth = 40;
      act(() => callbacks.forEach((callback) => callback()));
      expect(scroll.children[0].getBoundingClientRect().top).toBe(reading);
      expect(scroll.scrollTop).toBe(-110);
    } finally {
      dispose();
      vi.unstubAllGlobals();
    }
  },
);

it.each([
  { from: 1, direction: -1, expected: 0 },
  { from: 1, direction: 1, expected: 2 },
  { from: 75, direction: -1, expected: 75 },
  { from: 75, direction: 1, expected: 76 },
  { from: 25, direction: -1, expected: 25 },
  { from: 25, direction: 1, expected: 26 },
])(
  "navigates from $from in direction $direction to $expected across index boundaries",
  async ({ from, direction, expected }) => {
    const failed = from !== 1;
    const id = failed ? "failed" : "u-1";
    const entry = (n: number) => ({
      messageId: `u-${n}`,
      preview: "input",
      createdAt: new Date((1700000000 + n) * 1000).toISOString(),
      anchor: `a-${n}`,
    });
    state.load
      .mockResolvedValueOnce({
        items: Array.from({ length: 50 }, (_, n) => entry(n + 50)),
        total: 100,
        before: "older",
      })
      .mockResolvedValueOnce({
        items: Array.from({ length: 30 }, (_, n) => entry(n + 20)),
        total: 100,
        before: "oldest",
      })
      .mockResolvedValueOnce({
        items: Array.from({ length: 20 }, (_, n) => entry(n)),
        total: 100,
      });
    const response = {
      id: "response",
      role: "assistant",
      cards: [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: {
            output: [],
            metadata: {
              turn_id: "t",
              qwenpaw_history: true,
              steer_receipts_loaded: true,
              steer_receipts: [
                {
                  turn_id: "t",
                  client_message_id: "client",
                  user_message_id: "failed",
                  append_seq: 1,
                  revision: 2,
                  status: "failed",
                  created_at: 1700000000 + from + 0.5,
                  content: [{ type: "text", text: "correction" }],
                },
              ],
            },
          },
        },
      ],
    } as IAgentScopeRuntimeWebUIMessage;
    historyMessageWindow.begin({
      sessionId: "chat",
      turnRows: [
        failed
          ? [response]
          : [
              {
                id: "u-1",
                role: "user",
                cards: [
                  {
                    code: "AgentScopeRuntimeRequestCard",
                    data: { created_at: 1700000001, input: [] },
                  },
                ],
              },
            ],
      ],
      canLoadOlder: false,
      userMessages: [],
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: vi.fn(),
      onCancelPending: vi.fn(),
    });
    const onNavigate = vi.fn();
    render(
      <div className="qwenpaw-chat-anywhere-layout-right">
        <div data-history-message-window="true">
          <div id={id} data-role="user" />
        </div>
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={onNavigate}
          onCancel={vi.fn()}
        />
      </div>,
    );
    await screen.findByRole("button", { name: "select-u-50" });
    fireEvent.click(screen.getByRole("button", { name: `select-${id}` }));
    fireEvent.click(
      screen.getByRole("button", {
        name: direction === 1 ? "Next user message" : "Previous user message",
      }),
    );
    await waitFor(() =>
      expect(onNavigate).toHaveBeenCalledWith(entry(expected)),
    );
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(state.load).toHaveBeenCalledTimes(
      from === 75 ? 1 : from === 25 ? 2 : 3,
    );
    if (from === 1) expect(state.load.mock.calls[2][1]).toBe("oldest");
    if (from !== 75) expect(state.load.mock.calls[1][1]).toBe("older");
  },
);

it.each(["order", "reveal"])(
  "handles an undated nested receipt outside the virtual window (%s)",
  async (check) => {
    const items = Array.from({ length: 20 }, (_, i) => ({
      messageId: "u-" + i,
      preview: "input",
      createdAt: "",
      anchor: "a-" + i,
    }));
    state.load.mockResolvedValue(items);
    const turnRows = items.map(
      ({ messageId }, i) =>
        [
          { id: messageId, role: "user", cards: [] },
          {
            id: "response-" + i,
            role: "assistant",
            cards: [
              {
                code: "AgentScopeRuntimeResponseCard",
                data: {
                  output: [],
                  metadata: {
                    turn_id: "t" + i,
                    qwenpaw_history: true,
                    steer_receipts_loaded: true,
                    steer_receipts:
                      i === 1
                        ? [
                            {
                              turn_id: "t1",
                              client_message_id: "c",
                              user_message_id: "failed",
                              status: "failed",
                              revision: 1,
                              append_seq: 1,
                              content: [{ type: "text", text: "fix" }],
                            },
                          ]
                        : [],
                  },
                },
              },
            ],
          },
        ] as IAgentScopeRuntimeWebUIMessage[],
    );
    const onReturnToLatest = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat",
      turnRows,
      canLoadOlder: false,
      userMessages: items,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: vi.fn(),
      onCancelPending: vi.fn(),
      onReturnToLatest,
    });
    const cards = turnRows.flat();
    const rowHeight = 240;
    const viewport = 600;
    const height = cards.length * rowHeight;
    vi.useFakeTimers({
      toFake: ["requestAnimationFrame", "cancelAnimationFrame"],
    });
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        // Rows and their nested user bubbles move with the same scroll offset.
        const row = this.closest<HTMLElement>("[data-window-row]");
        if (!row) return new DOMRect(0, 0, 600, viewport);
        const index = cards.findIndex(
          (card) => card.id === row.dataset.windowRow,
        );
        const scroll = row.closest<HTMLElement>(
          "[data-history-message-window]",
        )!;
        return new DOMRect(
          0,
          index * rowHeight - scroll.scrollTop,
          600,
          rowHeight,
        );
      });
    onTestFinished(() => {
      rect.mockRestore();
      vi.useRealTimers();
    });
    render(
      <div className="qwenpaw-chat-anywhere-layout-right">
        <div
          data-history-message-window="true"
          ref={(scroll) => {
            if (!scroll) return;
            Object.defineProperties(scroll, {
              scrollHeight: { value: height },
              clientHeight: { value: viewport },
            });
            scroll.scrollTop = height - viewport;
            const list = scroll.querySelector<HTMLElement>(
              "[data-measured-message-window]",
            )!;
            list.getBoundingClientRect = () =>
              new DOMRect(0, -scroll.scrollTop, 600, height);
          }}
        >
          <MeasuredMessageWindow
            ids={cards.map((card) => card.id)}
            estimate={rowHeight}
            initialEnd
          >
            {(i) => (
              <div>
                {cards[i].role === "user" ? (
                  <div id={cards[i].id} data-role="user" />
                ) : i === 3 ? (
                  <div id="failed" data-role="user" />
                ) : null}
              </div>
            )}
          </MeasuredMessageWindow>
        </div>
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={vi.fn()}
          onCancel={vi.fn()}
        />
      </div>,
    );
    const button = await screen.findByRole("button", { name: "select-failed" });
    if (check === "order") {
      expect(screen.getByTestId("directory-ids").textContent).toContain(
        "u-1,failed,u-2",
      );
      return;
    }
    const scroll = document.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    const checkPosition = async (id: string, index: number) => {
      // jsdom does not dispatch scroll when locate writes scrollTop.
      fireEvent.scroll(scroll);
      await act(async () => {
        await vi.runAllTimersAsync();
      });
      expect(vi.getTimerCount()).toBe(0);
      const target = document.getElementById(id);
      expect(target).toBeInTheDocument();
      expect(target!.getBoundingClientRect().top).toBe(24);
      expect(scroll.scrollTop).toBe(index * rowHeight - 24);
      expect(screen.getByTestId("active-user").textContent).toBe(id);
    };
    expect(document.getElementById("failed")).toBeNull();
    fireEvent.click(button);
    await checkPosition("failed", 3);
    for (const [direction, id, index] of [
      ["Previous", "u-1", 2],
      ["Next", "failed", 3],
      ["Next", "u-2", 4],
      ["Previous", "failed", 3],
    ] as const) {
      fireEvent.click(
        screen.getByRole("button", { name: direction + " user message" }),
      );
      await checkPosition(id, index);
    }
    expect(onReturnToLatest).not.toHaveBeenCalled();
  },
);

describe("steer navigation across history requests", () => {
  const entry = (i: number) => ({
    messageId: "u-" + i,
    preview: "msg",
    anchor: "a-" + i,
    createdAt: "",
  });
  const request = (i: number): IAgentScopeRuntimeWebUIMessage => ({
    id: "u-" + i,
    role: "user",
    cards: [],
  });
  const receipt = {
    turn_id: "t",
    client_message_id: "c",
    user_message_id: "",
    status: "submitting",
    append_seq: 1,
    revision: 1,
    content: [{ type: "text", text: "fix" }],
  };
  const response = (metadata: object): IAgentScopeRuntimeWebUIMessage =>
    ({
      id: "response",
      role: "assistant",
      cards: [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: {
            metadata: { turn_id: "t", steer_scope: "scope", ...metadata },
            output: [],
          },
        },
      ],
    }) as IAgentScopeRuntimeWebUIMessage;
  const click = (name: string) =>
    fireEvent.click(screen.getByRole("button", { name }));
  const view = (navigate: () => void, ids: string[]) => (
    <div className="qwenpaw-chat-anywhere-layout-right">
      <div data-history-message-window="true">
        {ids.map((id) => (
          <div key={id} id={id} data-role="user" />
        ))}
      </div>
      <ChatUserMessageNavigation
        sessionId="chat"
        onNavigate={navigate}
        onCancel={vi.fn()}
      />
    </div>
  );
  it.each(["refresh first", "older first"])(
    "keeps the preceding page through acknowledgement (%s)",
    async (order) => {
      state.messages = [request(99), response({})];
      useSteerStore.getState().merge("scope", [receipt]);
      const latest = {
        items: [entry(98), entry(99)],
        total: 100,
        before: "older",
      };
      let finishOlder!: () => void;
      let finishRefresh!: () => void;
      state.load
        .mockResolvedValueOnce(latest)
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishOlder = () =>
                resolve({ items: [entry(97)], total: 100, before: "more" });
            }),
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              finishRefresh = () =>
                resolve({
                  ...latest,
                  items: [entry(99), entry(100)],
                  total: 101,
                  before: "new",
                });
            }),
        );
      const navigate = vi.fn();
      render(view(navigate, ["u-98"]));
      await screen.findByRole("button", { name: "select-u-98" });
      click("Previous user message");
      const [, cursor, signal] = state.load.mock.calls[1];
      expect(cursor).toBe("older");
      act(() =>
        useSteerStore.getState().merge("scope", [
          {
            ...receipt,
            status: "accepted",
            revision: 2,
            user_message_id: "server",
          },
        ]),
      );
      expect(signal.aborted).toBe(false);
      expect(
        screen.getByRole("button", { name: "Previous user message" }),
      ).toBeDisabled();
      for (const finish of order === "refresh first"
        ? [finishRefresh, finishOlder]
        : [finishOlder, finishRefresh])
        await act(async () => {
          finish();
        });
      expect(navigate).toHaveBeenCalledExactlyOnceWith(entry(97));
      expect(screen.getByTestId("directory-ids").textContent).toBe(
        "u-97,u-98,u-99,server,u-100",
      );
    },
  );
  it("discards an outstanding page when the refreshed index replaces its boundary", async () => {
    let finish!: () => void;
    state.load
      .mockResolvedValueOnce({
        items: [entry(98), entry(99)],
        total: 100,
        before: "older",
      })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = () =>
              resolve({ items: [entry(97)], total: 100, before: "more" });
          }),
      )
      .mockResolvedValueOnce({
        items: [entry(10), entry(11), entry(12)],
        total: 3,
      });
    const navigate = vi.fn();
    const { rerender } = render(view(navigate, ["u-98"]));
    await screen.findByRole("button", { name: "select-u-98" });
    click("Previous user message");
    state.messages = [request(12)];
    rerender(view(navigate, ["u-98"]));
    await screen.findByRole("button", { name: "select-u-12" });
    await act(async () => {
      finish();
    });
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByTestId("directory-ids").textContent).toBe(
      "u-10,u-11,u-12",
    );
  });

  it("restores the owning turn after eviction and targets the nested receipt", async () => {
    const failed = { ...receipt, status: "failed", user_message_id: "failed" };
    const latest = [
      request(99),
      response({
        qwenpaw_history: true,
        steer_receipts_loaded: true,
        steer_receipts: [
          failed,
          {
            ...failed,
            client_message_id: "c2",
            user_message_id: "retry",
            append_seq: 2,
          },
        ],
      }),
    ];
    state.messages = latest;
    const items = [entry(25), entry(98), entry(99)];
    state.load.mockResolvedValue(items);
    const fill = vi.fn();
    const navigate = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat",
      turnRows: [latest],
      userMessages: items,
      canLoadOlder: true,
      onLoadOlder: vi.fn(),
      onFillOlder: fill,
    });
    historyMessageWindow.setLoading("chat", false);
    const ids = ["u-99", "failed", "retry"];
    const { rerender } = render(view(navigate, ids));
    await screen.findByRole("button", { name: "select-retry" });
    click("select-u-25");
    expect(navigate).toHaveBeenCalledWith(entry(25));
    act(() => {
      historyMessageWindow.setTurnRows("chat", [[request(25)]], true);
      rerender(view(navigate, ["u-25"]));
    });
    navigate.mockClear();
    fill.mockClear();
    click("select-retry");
    expect(navigate).toHaveBeenCalledExactlyOnceWith(entry(99));
    // A failed restore must not drain older pages or block retry.
    act(() => historyMessageWindow.setLoading("chat", true));
    act(() => historyMessageWindow.setLoading("chat", false));
    expect(fill).not.toHaveBeenCalled();
    click("select-retry");
    expect(navigate).toHaveBeenCalledTimes(2);
    act(() => {
      historyMessageWindow.setTurnRows("chat", [latest], true);
      rerender(view(navigate, [...ids, "u-100"]));
    });
    expect(screen.getByTestId("active-user").textContent).toBe("retry");
    click("Previous user message");
    expect(screen.getByTestId("active-user").textContent).toBe("failed");
    click("Next user message");
    expect(screen.getByTestId("active-user").textContent).toBe("retry");
    expect(fill).not.toHaveBeenCalled();
  });
});

it.each([
  { created_at: undefined, cancel: false },
  { created_at: 123, cancel: false },
  { created_at: 123, cancel: true },
])(
  "restores a failed follow-up from a response-only tail ($created_at, cancel=$cancel)",
  async ({ created_at, cancel }) => {
    const owner = {
      messageId: "u-99",
      anchor: "cursor99",
      preview: "owner",
      createdAt: "",
    };
    state.load
      .mockResolvedValueOnce({ items: [], before: "older", total: 1 })
      .mockResolvedValueOnce({ items: [owner], total: 1 });
    state.messages = [
      {
        id: "sdk-a",
        role: "assistant",
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              output: [
                {
                  id: "a",
                  role: "assistant",
                  metadata: { after_user_message_id: "u-99" },
                },
              ],
              metadata: {
                turn_id: "t",
                qwenpaw_history: true,
                steer_receipts_loaded: true,
                steer_receipts: [1, 2].map((i) => ({
                  turn_id: "t",
                  client_message_id: "c" + i,
                  user_message_id: "s" + i,
                  append_seq: i,
                  revision: 1,
                  status: "failed",
                  created_at,
                  content: [{ type: "text", text: "failed " + i }],
                })),
              },
            },
          },
        ],
      },
    ];
    const onNavigate = vi.fn();
    const view = (mounted: boolean) => (
      <div className="qwenpaw-chat-anywhere-layout-right">
        <div data-history-message-window="">
          <div data-role="user" id="u-25" />
          {mounted && <div data-role="user" id="s2" />}
        </div>
        <ChatUserMessageNavigation
          sessionId="chat"
          onNavigate={onNavigate}
          onCancel={vi.fn()}
        />
      </div>
    );
    const { rerender } = render(view(false));
    await act(async () => {});
    fireEvent.click(await screen.findByRole("button", { name: "select-s2" }));
    if (cancel) {
      fireEvent.wheel(
        document.querySelector("[data-history-message-window]")!,
        { deltaY: -100 },
      );
      await act(async () => {});
      expect(state.load).toHaveBeenCalledTimes(2);
      expect(onNavigate).not.toHaveBeenCalled();
      return;
    }
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith(owner));
    expect(onNavigate).toHaveBeenCalledTimes(1);
    rerender(view(true));
    expect(screen.getByTestId("active-user").textContent).toBe("s2");
  },
);
