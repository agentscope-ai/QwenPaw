import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render } from "@testing-library/react";
import { createElement } from "react";
import type { ReactNode } from "react";
import ComposedProvider from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/ChatAnywhere/ComposedProvider";
import { useChatAnywhereMessages } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereMessagesContext";
import {
  captureResumedTurn,
  reconcileHistorySnapshot,
  hasPendingLiveTurn,
} from "./chatHistoryRefresh";
import {
  HistoryMessageWindowCard,
  HistoryNavigationDirectory,
} from "./HistoryMessageWindow";
import { ChatUserMessageNavigation } from "./ChatUserMessageNavigation";
import {
  historyMessageWindow,
  splitHistoryMessagesIntoTurnRows,
} from "./historyMessageWindowStore";
import { retainReadingWindow } from "./retainReadingWindow";
import sessionApi from "./sessionApi";

vi.mock("@agentscope-ai/chat", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@agentscope-ai/chat")>()),
  Bubble: ({ id, role, cards }: { id: string; role: string; cards?: any[] }) =>
    createElement(
      "div",
      { id, "data-role": role },
      cards
        ?.flatMap((card) => card.data?.output ?? card.data?.input ?? [])
        .map((output) =>
          createElement(
            "div",
            { key: output.id, "data-window-row": output.id },
            output.paragraphs?.map((text: string, i: number) =>
              createElement("p", { key: i }, text),
            ) ??
              output.content
                ?.map((content: { text?: string }) => content.text ?? "")
                .join(""),
          ),
        ),
    ),
}));

vi.mock("./HostBubbles", () => ({
  DeferredHistoryContent: ({ children }: { children: ReactNode }) => children,
  EagerHistoryContent: ({ children }: { children: ReactNode }) => children,
  HostRequestCard: () => null,
  HostResponseCard: () => null,
}));

function storedUser(id: string) {
  return {
    id,
    role: "user" as const,
    history: true,
    cards: [
      { code: "AgentScopeRuntimeRequestCard", data: { input: [{ id }] } },
    ],
  };
}

function rect(top: number, height = 40): DOMRect {
  return {
    bottom: top + height,
    height,
    left: 0,
    right: 100,
    top,
    width: 100,
    x: 0,
    y: top,
    toJSON: () => ({}),
  };
}

it("bounds directory rows and loads older indexes only after scrolling", () => {
  const items = Array.from({ length: 1000 }, (_, i) => ({
    messageId: `index-${i}`,
    preview: `Input ${i}`,
    createdAt: "",
    anchor: `a-${i}`,
  }));
  const loadOlder = vi.fn();
  const { container } = render(
    createElement(HistoryNavigationDirectory, {
      items,
      total: 2000,
      activeMessageId: "index-999",
      openVersion: 0,
      onSelect: vi.fn(),
      hasMore: true,
      onLoadOlder: loadOlder,
    }),
  );
  expect(container.querySelectorAll("time").length).toBeLessThanOrEqual(20);
  expect(loadOlder).not.toHaveBeenCalled();
  const list = container.querySelector<HTMLElement>(
    '[style*="overflow: auto"]',
  )!;
  Object.defineProperties(list, {
    clientHeight: { value: 360 },
    scrollHeight: { value: 33000 },
  });
  fireEvent.scroll(list, { target: { scrollTop: 0 } });
  expect(loadOlder).toHaveBeenCalledOnce();
  expect(container.querySelectorAll("time").length).toBeLessThanOrEqual(20);
});

function renderWithNavigation() {
  const current = historyMessageWindow.getSnapshot()!;
  vi.spyOn(sessionApi, "loadUserMessageIndexPage").mockResolvedValue({
    items: current.userMessages,
    total: current.userMessages.length,
    before: undefined,
  });
  return render(
    createElement(
      "div",
      {
        className:
          "qwenpaw-chat-anywhere-layout-right qwenpaw-chat-anywhere-message-list",
      },
      createElement(HistoryMessageWindowCard),
      createElement(ChatUserMessageNavigation, {
        sessionId: current.sessionId,
        onNavigate: (item) => current.onNavigateToUserMessage(item, "replace"),
        onCancel: current.onCancelPending,
      }),
    ),
  );
}

describe("history message window store", () => {
  afterEach(() => act(() => historyMessageWindow.end()));

  it("returns to the retained live stream without loading an anchor", () => {
    const onReturnToLatest = vi.fn();
    const onNavigateToUserMessage = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-live",
      turnRows: [[{ id: "old-user", role: "user" }] as never[]],
      canLoadOlder: false,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage,
      onReturnToLatest,
    });
    const view = renderWithNavigation();
    fireEvent.click(view.getByRole("button", { name: "Scroll to bottom" }));
    expect(onReturnToLatest).toHaveBeenCalledOnce();
    expect(onNavigateToUserMessage).not.toHaveBeenCalled();
  });

  it.each(["alias", "reply-only", "browsing", "failure", "cancel"])(
    "follows the published range only after a successful return (%s)",
    async (kind) => {
      const id = "chat-1";
      const cancel = vi.fn();
      const navigate = vi.fn(() => historyMessageWindow.setLoading(id, true));
      historyMessageWindow.begin({
        sessionId: id,
        turnRows: [[storedUser("old")]],
        userMessages: [
          {
            messageId: "last",
            preview: "question",
            createdAt: "",
            anchor: "q",
          },
        ],
        canLoadOlder: false,
        canLoadNewer: true,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
        onCancelPending: cancel,
        onNavigateToUserMessage: navigate,
      });
      historyMessageWindow.setLoading(id, false);
      const view = renderWithNavigation();
      const scroll = view.container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 3000 },
      });
      scroll.scrollTop = 600;
      fireEvent.scroll(scroll);
      // A real click also ends the follow that the window began with.
      const bottom = view.getByRole("button", { name: "Scroll to bottom" });
      fireEvent.pointerDown(bottom);
      fireEvent.click(bottom);
      expect(navigate).toHaveBeenCalledOnce();
      if (kind === "cancel") {
        fireEvent.wheel(scroll, { deltaY: -20 });
        expect(cancel).toHaveBeenCalledOnce();
      }
      act(() => {
        if (kind !== "failure") {
          historyMessageWindow.setCanLoadNewer(id, kind === "browsing");
          historyMessageWindow.setTurnRows(
            id,
            [
              [
                kind === "reply-only"
                  ? { role: "assistant", id: "answer", cards: [] }
                  : { ...storedUser("last"), id: "sdk-user" },
              ],
            ],
            true,
          );
        }
        historyMessageWindow.setLoading(id, false);
      });
      if (kind === "cancel" || kind === "failure")
        expect(scroll.scrollTop).toBe(600);
      else expect(scroll.scrollTop).toBeGreaterThanOrEqual(2500);
      // A range that is not the latest one can end before the transcript.
      await new Promise(requestAnimationFrame);
      expect(navigate.mock.calls.slice(1)).toEqual(
        kind === "browsing"
          ? [
              [
                expect.objectContaining({ messageId: "sdk-user" }),
                "append-newer",
                false,
              ],
            ]
          : [],
      );
    },
  );

  it.each(["end", "cancel", "directory"])(
    "reads on from the latest question until the transcript ends (%s)",
    async (kind) => {
      const id = "chat-1";
      const cancel = vi.fn();
      const navigate = vi.fn(() => historyMessageWindow.setLoading(id, true));
      historyMessageWindow.begin({
        sessionId: id,
        turnRows: [[storedUser("last")]],
        userMessages: [
          {
            messageId: "last",
            preview: "question",
            createdAt: "",
            anchor: "q",
          },
        ],
        canLoadOlder: false,
        canLoadNewer: true,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
        onCancelPending: cancel,
        onNavigateToUserMessage: navigate,
      });
      historyMessageWindow.setLoading(id, false);
      const view = renderWithNavigation();
      const scroll = view.container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 3000 },
      });
      // Every page finds the reader away from the bottom. One without rows
      // is the empty page after the last turn.
      const arrive = (rows?: object[][]) => {
        scroll.scrollTop = 600;
        act(() => {
          if (rows) historyMessageWindow.setTurnRows(id, rows as never, false);
          else historyMessageWindow.setCanLoadNewer(id, false);
          historyMessageWindow.setLoading(id, false);
        });
        return act(
          () =>
            new Promise<void>((done) => {
              requestAnimationFrame(() => done());
            }),
        );
      };
      // The turns after the latest question have no question of their own.
      const replies = (count: number) => [
        [
          storedUser("last"),
          ...Array.from({ length: count }, (_, i) => ({
            id: `reply-${i}`,
            role: "assistant",
            cards: [],
          })),
        ],
      ];
      fireEvent.click(view.getByRole("button", { name: "Scroll to bottom" }));
      await arrive(replies(1));
      expect(scroll.scrollTop).toBe(3000);
      const asked = ["last", "last"];
      if (kind === "cancel") {
        fireEvent.wheel(scroll, { deltaY: -20 });
        expect(cancel).toHaveBeenCalledOnce();
      } else if (kind === "directory") {
        // The directory stops the request and loads the range of its own
        // message. It tells the window once that message is in view, and
        // the window then asks for the one page that follows a jump.
        scroll.scrollTop = 600;
        act(() => {
          historyMessageWindow.setTurnRows(id, [[storedUser("picked")]], true);
          historyMessageWindow.setLoading(id, false);
        });
        act(() => scroll.dispatchEvent(new Event("chat-history-navigated")));
        asked.push("picked");
      } else asked.push("last");
      await arrive(
        kind === "directory"
          ? [[storedUser("picked")], [storedUser("next")]]
          : replies(2),
      );
      expect(scroll.scrollTop).toBe(kind === "end" ? 3000 : 600);
      await arrive();
      expect(scroll.scrollTop).toBe(kind === "end" ? 3000 : 600);
      expect(navigate.mock.calls).toEqual(
        asked.map((messageId) => [
          expect.objectContaining({ messageId }),
          "append-newer",
          false,
        ]),
      );
    },
  );

  it("recognizes the SDK question's paging ID at the bottom without replacing the window", () => {
    const navigate = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [[{ ...storedUser("stored"), id: "sdk-u" }]],
      userMessages: [
        {
          messageId: "stored",
          preview: "question",
          createdAt: "",
          anchor: "q",
        },
      ],
      canLoadOlder: false,
      canLoadNewer: false,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: navigate,
    });
    historyMessageWindow.setLoading("chat-1", false);
    const view = renderWithNavigation();
    const scroll = view.container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    Object.defineProperties(scroll, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 3000 },
    });
    scroll.scrollTop = 600;
    fireEvent.scroll(scroll);
    fireEvent.click(view.getByRole("button", { name: "Scroll to bottom" }));
    expect(scroll.scrollTop).toBe(3000);
    fireEvent.wheel(scroll, { deltaY: 80 });
    expect(navigate).not.toHaveBeenCalled();
    expect(view.container.querySelector("[data-history-message-window]")).toBe(
      scroll,
    );
  });

  it.each(["live", "projected", "unprojected", "nested", "stored-reply"])(
    "requires a stored paging identity for a %s UUID bubble",
    (kind) => {
      const reply = kind === "nested" || kind === "stored-reply";
      const durable = kind === "projected" || kind === "stored-reply";
      // A stored message has its place among the turns of the chat.
      const metadata = kind === "stored-reply" && {
        qwenpaw_transcript_position: { turn_id: "t1", turn_seq: 1, ordinal: 0 },
      };
      const id = "5e7cf0d5-9f5c-49e5-8104-28624ff79e3a";
      const navigate = vi.fn();
      const onReturnToLatest = vi.fn();
      const boundary = {
        ...storedUser(id),
        history: kind !== "live",
        cards: kind === "unprojected" ? [] : storedUser(id).cards,
        // An anchor can hold a follow-up without the question of its turn.
        // The reply that shows it has a display ID, which is no boundary.
        // Without a question, reading goes on from a stored message in it.
        ...(reply
          ? {
              id: "history-turn:t1",
              role: "assistant" as const,
              cards: [
                {
                  code: "AgentScopeRuntimeResponseCard",
                  data: { output: [{ id, role: "user", metadata }] },
                },
              ],
            }
          : {}),
      };
      historyMessageWindow.begin({
        sessionId: "chat-1",
        turnRows: [[boundary]],
        canLoadOlder: false,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
        onNavigateToUserMessage: navigate,
        onReturnToLatest,
      });
      historyMessageWindow.setLoading("chat-1", false);
      const { container } = render(
        createElement(
          "div",
          { className: "qwenpaw-chat-anywhere-message-list" },
          createElement(HistoryMessageWindowCard),
        ),
      );
      const scroll = container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 3000 },
      });
      scroll.scrollTop = 2500;
      fireEvent.wheel(scroll, { deltaY: 20 });
      if (durable) {
        expect(navigate).toHaveBeenCalledWith(
          expect.objectContaining({ messageId: boundary.id }),
          "append-newer",
          false,
        );
        expect(onReturnToLatest).not.toHaveBeenCalled();
      } else {
        expect(navigate).not.toHaveBeenCalled();
        expect(onReturnToLatest).toHaveBeenCalled();
      }
    },
  );

  it("groups accumulated history into stable virtual turn rows", () => {
    const messages = Array.from({ length: 12 }, (_, index) => [
      { id: `user-${index + 1}`, role: "user" },
      { id: `assistant-${index + 1}`, role: "assistant" },
    ]).flat() as never[];

    const turnRows = splitHistoryMessagesIntoTurnRows(messages);

    expect(turnRows).toHaveLength(12);
    expect(turnRows.map((turn) => turn.length)).toEqual(
      Array.from({ length: 12 }, () => 2),
    );
    expect(turnRows.map((turn) => turn[0].id)).toEqual(
      Array.from({ length: 12 }, (_, index) => `user-${index + 1}`),
    );
    const partial = [
      { id: "assistant-fragment-1", role: "assistant" },
      { id: "assistant-fragment-2", role: "assistant" },
      { id: "user-2", role: "user" },
      { id: "assistant-2", role: "assistant" },
    ] as never[];
    expect(
      splitHistoryMessagesIntoTurnRows(partial).map((turn) =>
        turn.map((message) => message.id),
      ),
    ).toEqual([
      ["assistant-fragment-1"],
      ["assistant-fragment-2"],
      ["user-2", "assistant-2"],
    ]);
  });

  it("bounds the retained window around the reading turn and leaves a newer cursor", () => {
    const previous = Array.from({ length: 40 }, (_, i) =>
      storedUser(String(i)),
    );
    const latest = [storedUser("39"), storedUser("40")];
    const retained = retainReadingWindow(previous, latest, {
      id: "12",
      offsetTop: -32,
    });
    expect(retained?.turnRows).toHaveLength(20);
    expect(retained?.turnRows[1]).toEqual([previous[12]]);
    expect(retained?.canLoadNewer).toBe(true);
  });

  it("does not resurrect a removed message inside the latest page", () => {
    const previous = ["first", "deleted", "last"].map(storedUser);
    expect(
      retainReadingWindow(previous, [previous[0], previous[2]], {
        id: "deleted",
        offsetTop: 0,
      }),
    ).toBeUndefined();
  });

  it("ignores late updates from a previous session", () => {
    const messages = [{ id: "current", role: "assistant" }] as never[];
    historyMessageWindow.begin({
      sessionId: "chat-2",
      turnRows: [messages],
      canLoadOlder: true,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
    });

    historyMessageWindow.setLoading("chat-1", false);
    historyMessageWindow.setTurnRows("chat-1", [], false);
    historyMessageWindow.end("chat-1");

    expect(historyMessageWindow.getSnapshot()).toMatchObject({
      sessionId: "chat-2",
      turnRows: [messages],
      loading: true,
      canLoadOlder: true,
    });
  });

  it("keeps the previous top message fixed while older turns are prepended", () => {
    vi.useFakeTimers();
    const clientHeight = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockReturnValue(500);
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockReturnValue(3000);
    let scrollTarget: HTMLElement | null = null;
    const bounds = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function getBounds(this: HTMLElement) {
        if (this.id === "user-6") {
          const itemTop = document.getElementById("user-1") ? 270 : 70;
          return rect(itemTop - (scrollTarget?.scrollTop ?? 0));
        }
        return this === scrollTarget ? rect(0, 500) : rect(-10000, 0);
      });
    const current = Array.from({ length: 5 }, (_, index) => [
      { id: `user-${index + 6}`, role: "user" },
      { id: `assistant-${index + 6}`, role: "assistant" },
    ]) as never[][];
    const older = Array.from({ length: 5 }, (_, index) => [
      { id: `user-${index + 1}`, role: "user" },
      { id: `assistant-${index + 1}`, role: "assistant" },
    ]) as never[][];
    const onLoadOlder = vi.fn(() =>
      historyMessageWindow.setLoading("chat-1", true),
    );
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: current,
      canLoadOlder: true,
      onLoadOlder,
      onFillOlder: vi.fn(),
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    scrollTarget = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    );
    expect(scrollTarget).not.toBeNull();
    act(() => vi.runAllTimers());
    scrollTarget!.scrollTop = 0;
    act(() => {
      fireEvent.scroll(scrollTarget!);
      vi.runAllTimers();
    });
    expect(document.getElementById("user-6")).not.toBeNull();

    act(() => fireEvent.wheel(scrollTarget!, { deltaY: -10 }));
    expect(onLoadOlder).toHaveBeenCalledOnce();

    act(() => {
      historyMessageWindow.setTurnRows("chat-1", [...older, ...current], false);
      historyMessageWindow.setLoading("chat-1", false);
      vi.runAllTimers();
    });
    act(() => vi.runAllTimers());

    const ids = historyMessageWindow
      .getSnapshot()!
      .turnRows.flat()
      .map((message) => message.id);
    expect(ids).toHaveLength(20);
    expect(ids).toHaveLength(new Set(ids).size);

    const anchor = document.getElementById("user-6");
    expect(anchor).not.toBeNull();
    expect(
      anchor!.getBoundingClientRect().top -
        scrollTarget!.getBoundingClientRect().top,
    ).toBe(70);

    bounds.mockRestore();
    clientHeight.mockRestore();
    scrollHeight.mockRestore();
    vi.useRealTimers();
  });

  it.each([
    ["prepend", ["A", "B"], 927],
    ["append", ["B", "C"], 0],
    ["both edges", ["A", "B", "C"], 927],
    ["earlier output already present", ["A", "X", "B"], 927],
  ] as const)(
    "anchors the visible output within a reply on %s",
    (_, next, shift) => {
      const page = (ids: readonly string[]) => [
        [
          {
            id: "reply",
            role: "assistant" as const,
            history: true,
            cards: [
              {
                code: "AgentScopeRuntimeResponseCard",
                data: {
                  output: ids.map((id) => ({
                    id,
                    content: [{ type: "text", text: id }],
                  })),
                },
              },
            ],
          },
        ],
      ];
      historyMessageWindow.begin({
        sessionId: "chat-1",
        turnRows: page(next.some((id) => id === "X") ? ["X", "B"] : ["B"]),
        canLoadOlder: true,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
      });
      historyMessageWindow.setLoading("chat-1", false);
      const view = renderWithNavigation();
      const scroll = view.container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      const reply = document.getElementById("reply")!;
      const b = reply.querySelector<HTMLElement>('[data-window-row="B"]')!;
      vi.spyOn(scroll, "getBoundingClientRect").mockReturnValue(rect(0, 500));
      vi.spyOn(reply, "getBoundingClientRect").mockImplementation(() =>
        rect(-scroll.scrollTop, reply.children.length * 927),
      );
      vi.spyOn(b, "getBoundingClientRect").mockImplementation(() =>
        rect(
          Array.from(reply.children).indexOf(b) * 927 - scroll.scrollTop,
          927,
        ),
      );
      const start = next.some((id) => id === "X") ? 1027 : 100;
      scroll.scrollTop = start;
      fireEvent.wheel(scroll, { deltaY: -10 });
      const before = b.getBoundingClientRect().top;
      act(() => historyMessageWindow.setTurnRows("chat-1", page(next), false));
      expect(b.getBoundingClientRect().top).toBe(before);
      expect(scroll.scrollTop).toBe(start + shift);
    },
  );

  it("keeps the same paragraph when earlier identical text is prepended", () => {
    const page = (start: number) =>
      [
        [
          {
            id: "reply",
            role: "assistant",
            cards: [
              {
                code: "AgentScopeRuntimeResponseCard",
                data: {
                  output: [
                    {
                      id: "out",
                      paragraphs: ["again", "again", "again", "again"].slice(
                        start,
                      ),
                      metadata: {
                        qwenpaw_history_fragment: {
                          content_start: 0,
                          content_end: 1,
                          content_total: 1,
                          text_start: start * 5,
                          text_end: 20,
                          text_total: 20,
                          text_content_index: 0,
                        },
                      },
                    },
                  ],
                },
              },
            ],
          },
        ],
      ] as never[][];
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: page(1),
      canLoadOlder: true,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    const scroll = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    const reply = document.getElementById("reply")!;
    const output = reply.firstElementChild!;
    vi.spyOn(scroll, "getBoundingClientRect").mockReturnValue(rect(0, 500));
    for (const element of [reply, output])
      vi.spyOn(element, "getBoundingClientRect").mockImplementation(() =>
        rect(-scroll.scrollTop, output.children.length * 300),
      );
    const original = Object.getOwnPropertyDescriptor(
      document,
      "caretRangeFromPoint",
    );
    const oldRect = Object.getOwnPropertyDescriptor(
      Range.prototype,
      "getBoundingClientRect",
    );
    try {
      Object.defineProperty(document, "caretRangeFromPoint", {
        configurable: true,
        value: () => {
          const r = document.createRange();
          r.setStart(output.children[1].firstChild!, 2);
          return r;
        },
      });
      Object.defineProperty(Range.prototype, "getBoundingClientRect", {
        configurable: true,
        value: function (this: Range) {
          return rect(
            Array.from(output.children).indexOf(
              this.startContainer.parentElement!,
            ) *
              300 +
              100 -
              scroll.scrollTop,
          );
        },
      });
      scroll.scrollTop = 300;
      fireEvent.wheel(scroll, { deltaY: -10 });
      act(() => historyMessageWindow.setTurnRows("chat-1", page(0), false));
      expect(scroll.scrollTop).toBe(600);
    } finally {
      if (original)
        Object.defineProperty(document, "caretRangeFromPoint", original);
      else Reflect.deleteProperty(document, "caretRangeFromPoint");
      if (oldRect)
        Object.defineProperty(
          Range.prototype,
          "getBoundingClientRect",
          oldRect,
        );
      else Reflect.deleteProperty(Range.prototype, "getBoundingClientRect");
    }
  });

  it.each(["assistant", "user"])(
    "holds the visible suffix when a prefix grows the same %s bubble",
    (role) => {
      const page = (start: number) =>
        [
          [
            {
              id: "split-reply",
              role,
              history: true,
              cards: [
                {
                  code:
                    role === "user"
                      ? "AgentScopeRuntimeRequestCard"
                      : "AgentScopeRuntimeResponseCard",
                  data: {
                    [role === "user" ? "input" : "output"]: [
                      {
                        id: "output",
                        metadata: {
                          qwenpaw_history_fragment: {
                            content_start: 0,
                            content_end: 1,
                            content_total: 1,
                            text_content_index: 0,
                            text_start: start,
                            text_end: 10,
                            text_total: 10,
                          },
                        },
                        content: [
                          { type: "text", text: "1234567890".slice(start) },
                        ],
                      },
                    ],
                  },
                },
              ],
            },
          ],
        ] as never[][];
      historyMessageWindow.begin({
        sessionId: "chat-1",
        turnRows: page(5),
        canLoadOlder: true,
        onLoadOlder: vi.fn(),
        onFillOlder: vi.fn(),
      });
      historyMessageWindow.setLoading("chat-1", false);
      const { container } = render(
        createElement(
          "div",
          { className: "qwenpaw-chat-anywhere-message-list" },
          createElement(HistoryMessageWindowCard),
        ),
      );
      const scroll = container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      const reply = document.getElementById("split-reply")!;
      vi.spyOn(scroll, "getBoundingClientRect").mockReturnValue(rect(0, 500));
      vi.spyOn(reply, "getBoundingClientRect").mockImplementation(() =>
        rect(20 - scroll.scrollTop, reply.textContent!.length * 100),
      );
      scroll.scrollTop = 100;
      fireEvent.wheel(scroll, { deltaY: -10 });
      const before = reply.getBoundingClientRect().bottom;
      act(() => historyMessageWindow.setTurnRows("chat-1", page(0), false));
      expect(reply.textContent).toBe("1234567890");
      expect(scroll.scrollTop).toBe(600);
      expect(reply.getBoundingClientRect().bottom).toBe(before);
    },
  );

  it("restores a detached live anchor instead of following the initial bottom", () => {
    vi.useFakeTimers();
    const clientHeight = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockReturnValue(500);
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockReturnValue(3000);
    let scrollTarget: HTMLElement | null = null;
    const bounds = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function getBounds(this: HTMLElement) {
        if (this.id === "reading-message") {
          return rect(readingTop - (scrollTarget?.scrollTop ?? 0));
        }
        if (this.hasAttribute("data-history-message-window")) {
          return rect(0, 500);
        }
        return rect(0);
      });
    let readingTop = 140;
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: Array.from({ length: 40 }, (_, index) => [
        {
          id: index === 5 ? "reading-message" : `message-${index}`,
          role: "assistant",
          cards: [],
        },
      ]) as never[][],
      canLoadOlder: false,
      initialScrollAnchor: { id: "reading-message", offsetTop: 40 },
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
    });
    historyMessageWindow.setLoading("chat-1", false);

    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    scrollTarget = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    );
    act(() => vi.runAllTimers());

    expect(scrollTarget?.scrollTop).toBe(100);

    readingTop += 1384;
    fireEvent(scrollTarget!, new Event("chat-message-window-rendered"));
    expect(scrollTarget?.scrollTop).toBe(1484);
    fireEvent.wheel(scrollTarget!, { deltaY: -50 });
    readingTop += 200;
    fireEvent(scrollTarget!, new Event("chat-message-window-rendered"));
    expect(scrollTarget?.scrollTop).toBe(1484);

    bounds.mockRestore();
    clientHeight.mockRestore();
    scrollHeight.mockRestore();
    vi.useRealTimers();
  });

  it.each([4100, 14000])(
    "holds the thumb and reading anchor on a %ipx prepend",
    (pageHeight) => {
      const turn = (seq: number) => [
        {
          id: `user-${seq}`,
          role: "user" as const,
          cards: [
            {
              code: "AgentScopeRuntimeRequestCard",
              data: {
                input: [
                  {
                    metadata: {
                      qwenpaw_transcript_position: { turn_seq: seq },
                    },
                  },
                ],
              },
            },
          ],
        },
      ];
      const onLoadOlder = vi.fn();
      const useBounds = vi
        .spyOn(HTMLElement.prototype, "getBoundingClientRect")
        .mockReturnValue(rect(-10000, 0));
      historyMessageWindow.begin({
        sessionId: "chat-reserve",
        turnRows: [turn(17), turn(22)],
        canLoadOlder: true,
        onLoadOlder,
        onFillOlder: vi.fn(),
      });
      historyMessageWindow.setLoading("chat-reserve", false);
      const { container } = render(
        createElement(
          "div",
          { className: "qwenpaw-chat-anywhere-message-list" },
          createElement(HistoryMessageWindowCard),
        ),
      );
      const scroll = container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      const page = scroll.firstElementChild as HTMLElement;
      const reserve = (side: "before" | "after") =>
        Number.parseFloat(
          page.style.getPropertyValue(`--history-space-${side}`),
        ) || 0;
      const insertedHeight = () =>
        document.getElementById("user-12") ? pageHeight : 0;
      const retainedTail = () => (document.getElementById("user-22") ? 700 : 0);
      const height = () =>
        reserve("before") +
        insertedHeight() +
        1100 +
        retainedTail() +
        reserve("after");
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { get: height },
      });
      useBounds.mockImplementation(function (this: HTMLElement) {
        if (this === scroll) return rect(0, 500);
        if (this === page) return rect(-scroll.scrollTop, height());
        if (this.id === "user-17")
          return rect(
            reserve("before") + insertedHeight() + 250 - scroll.scrollTop,
          );
        return rect(-10000, 0);
      });
      expect(reserve("before")).toBe(16 * 528);
      scroll.scrollTop = reserve("before") + 180;
      const progress = () =>
        scroll.scrollTop / (scroll.scrollHeight - scroll.clientHeight);
      const ratio = progress();
      fireEvent.wheel(scroll, { deltaY: -20 });
      expect(onLoadOlder).toHaveBeenCalledOnce();

      act(() => {
        historyMessageWindow.setCanLoadNewer("chat-reserve", true);
        historyMessageWindow.setTurnRows(
          "chat-reserve",
          [turn(12), turn(17)],
          true,
        );
      });

      expect(
        document.getElementById("user-17")!.getBoundingClientRect().top,
      ).toBe(70);
      if (pageHeight === 4100) expect(reserve("after")).toBe(700);
      expect(progress()).toBeCloseTo(ratio, 4);

      fireEvent.pointerDown(scroll);
      scroll.scrollTop = 0;
      fireEvent.scroll(scroll);
      expect(scroll.scrollTop).toBe(reserve("before"));
      expect(onLoadOlder).toHaveBeenCalledTimes(2);
      useBounds.mockRestore();
    },
  );

  it("continues an opaque tool in a tall history window and stops after assembly", () => {
    vi.useFakeTimers();
    const fill = vi.fn();
    const row = (pending: boolean) =>
      [
        [
          storedUser("question"),
          {
            id: "reply",
            role: "assistant",
            cards: [
              {
                data: {
                  output: [
                    {
                      metadata: pending
                        ? {
                            qwenpaw_history_fragment: {
                              content_start: 0,
                              content_end: 1,
                              content_total: 1,
                              serialized_start: 5,
                              serialized_end: 7,
                              serialized_total: 7,
                              serialized_fragment: "1}",
                            },
                          }
                        : {},
                      content: pending ? [] : [{ text: "FAIL" }],
                    },
                  ],
                },
              },
            ],
          },
        ],
      ] as never[][];
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: row(true),
      canLoadOlder: true,
      onLoadOlder: vi.fn(),
      onFillOlder: fill,
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    const scroll = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    Object.defineProperties(scroll, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 3000 },
    });
    act(() => vi.runAllTimers());
    expect(fill).toHaveBeenCalledExactlyOnceWith(scroll);
    act(() => historyMessageWindow.setTurnRows("chat-1", row(false), true));
    act(() => vi.runAllTimers());
    expect(fill).toHaveBeenCalledTimes(1);
    expect(document.getElementById("reply")?.textContent).toBe("FAIL");
    vi.useRealTimers();
  });

  it("uses the forward cursor to finish a tool without loading older turns", () => {
    vi.useFakeTimers();
    const fill = vi.fn();
    const navigate = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [[storedUser("boundary")]],
      canLoadOlder: true,
      canLoadNewer: true,
      pendingForwardFill: true,
      onLoadOlder: vi.fn(),
      onFillOlder: fill,
      onNavigateToUserMessage: navigate,
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    const scroll = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    Object.defineProperties(scroll, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 3000 },
    });
    act(() => vi.runAllTimers());
    expect(navigate).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ messageId: "boundary" }),
      "append-newer",
      false,
    );
    // The page found the end. A fill that is still asked for ends with it.
    act(() => historyMessageWindow.setCanLoadNewer("chat-1", false));
    act(() => vi.runAllTimers());
    expect(navigate).toHaveBeenCalledOnce();
    expect(fill).not.toHaveBeenCalled();
    vi.useRealTimers();
  });

  it("fills another page when the history viewport is not scrollable", () => {
    vi.useFakeTimers();
    const clientHeight = vi
      .spyOn(HTMLElement.prototype, "clientHeight", "get")
      .mockReturnValue(800);
    const scrollHeight = vi
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockReturnValue(800);
    const onFillOlder = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [],
      canLoadOlder: true,
      onLoadOlder: vi.fn(),
      onFillOlder,
    });
    historyMessageWindow.setLoading("chat-1", false);

    render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    act(() => vi.runAllTimers());

    expect(onFillOlder).toHaveBeenCalledTimes(1);
    clientHeight.mockRestore();
    scrollHeight.mockRestore();
    vi.useRealTimers();
  });

  it("marks a newer page that only fills the viewport", () => {
    vi.useFakeTimers();
    const heights = (["clientHeight", "scrollHeight"] as const).map((name) =>
      vi.spyOn(HTMLElement.prototype, name, "get").mockReturnValue(800),
    );
    const navigate = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [[storedUser("user-1")]],
      canLoadOlder: false,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: navigate,
    });
    historyMessageWindow.setLoading("chat-1", false);
    render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    act(() => vi.runAllTimers());

    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ messageId: "user-1" }),
      "append-newer",
      true,
    );
    heights.forEach((spy) => spy.mockRestore());
    vi.useRealTimers();
  });

  it("blocks automatic forward retries after a failed page", () => {
    const navigate = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [[{ id: "durable-user", role: "user", cards: [] }]],
      canLoadOlder: false,
      newerLoadFailed: true,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: navigate,
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        {
          className: "qwenpaw-chat-anywhere-message-list",
        },
        createElement(HistoryMessageWindowCard),
      ),
    );
    const scroll = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    Object.defineProperties(scroll, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 3000 },
    });
    scroll.scrollTop = 2500;
    for (let i = 0; i < 5; i++) fireEvent.wheel(scroll, { deltaY: 20 });
    expect(navigate).not.toHaveBeenCalled();
  });

  it.each(["older", "newer"])(
    "prefetches %s history on scroll before reaching the boundary",
    (direction) => {
      const load = vi.fn(() => historyMessageWindow.setLoading("chat-1", true));
      const userMessages = Array.from({ length: 8 }, (_, index) => ({
        messageId: `user-${index + 1}`,
        preview: "message",
        createdAt: "",
        anchor: `anchor-${index + 1}`,
      }));
      historyMessageWindow.begin({
        sessionId: "chat-1",
        turnRows: [[storedUser("user-2")]],
        canLoadOlder: true,
        userMessages,
        onLoadOlder: load,
        onFillOlder: vi.fn(),
        onNavigateToUserMessage: load,
      });
      historyMessageWindow.setLoading("chat-1", false);
      const { container } = render(
        createElement(
          "div",
          { className: "qwenpaw-chat-anywhere-message-list" },
          createElement(HistoryMessageWindowCard),
        ),
      );
      const scroll = container.querySelector<HTMLElement>(
        "[data-history-message-window]",
      )!;
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 3000 },
      });
      scroll.scrollTop = 1250;
      fireEvent.pointerDown(scroll);
      scroll.scrollTop = direction === "older" ? 900 : 1600;
      const position = scroll.scrollTop;
      act(() => {
        fireEvent.scroll(scroll);
        fireEvent.scroll(scroll);
      });
      expect(load).toHaveBeenCalledOnce();
      expect(scroll.scrollTop).toBe(position);
      if (direction === "newer") {
        expect(load).toHaveBeenCalledWith(
          expect.objectContaining({ messageId: "user-2" }),
          "append-newer",
          false,
        );
      } else {
        expect(load).toHaveBeenCalledWith(scroll);
      }
    },
  );

  it("fills one following page after a directory jump", async () => {
    const older = vi.fn();
    const newer = vi.fn(() => historyMessageWindow.setLoading("chat-1", true));
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [[storedUser("user-2")]],
      canLoadOlder: true,
      onLoadOlder: older,
      onFillOlder: older,
      onNavigateToUserMessage: newer,
    });
    historyMessageWindow.setLoading("chat-1", false);
    const { container } = render(
      createElement(
        "div",
        { className: "qwenpaw-chat-anywhere-message-list" },
        createElement(HistoryMessageWindowCard),
      ),
    );
    const scroll = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    )!;
    Object.defineProperties(scroll, {
      clientHeight: { value: 800 },
      scrollHeight: { value: 1000 },
    });
    act(() => scroll.dispatchEvent(new Event("chat-history-navigated")));
    expect(older).not.toHaveBeenCalled();
    expect(newer).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ messageId: "user-2" }),
      "append-newer",
      false,
    );
    act(() => {
      historyMessageWindow.setTurnRows(
        "chat-1",
        [
          [{ id: "user-2", role: "user" }],
          [{ id: "user-3", role: "user" }],
        ] as never[][],
        true,
      );
      historyMessageWindow.setLoading("chat-1", false);
    });
    await act(
      () =>
        new Promise<void>((resolve) => {
          requestAnimationFrame(() => resolve());
        }),
    );
    expect(newer).toHaveBeenCalledOnce();
  });

  it("loads an unloaded target with following context through an opaque anchor", async () => {
    const onNavigateToUserMessage = vi.fn();
    const onCancelPending = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [
        [
          { id: "user-2", role: "user", cards: [] },
          { id: "assistant-2", role: "assistant", cards: [] },
        ],
      ] as never[][],
      canLoadOlder: true,
      userMessages: [
        {
          messageId: "user-0",
          preview: "earlier message",
          createdAt: "2026-10-23T00:00:00Z",
          anchor: "opaque-anchor-0",
        },
        {
          messageId: "user-1",
          preview: "first message",
          createdAt: "2026-10-23T01:00:00Z",
          anchor: "opaque-anchor-1",
        },
        {
          messageId: "user-2",
          preview: "second message",
          createdAt: "2026-10-23T02:00:00Z",
          anchor: "opaque-anchor-2",
        },
      ],
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage,
      onCancelPending,
    });
    historyMessageWindow.setLoading("chat-1", false);

    const { getByLabelText } = renderWithNavigation();
    await act(async () => {});
    act(() => fireEvent.click(getByLabelText("Previous user message")));

    expect(onNavigateToUserMessage).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        messageId: "user-1",
        anchor: "opaque-anchor-1",
      }),
      "replace",
    );
    expect(onCancelPending).toHaveBeenCalledOnce();
  });

  it("lets a new wheel intent cancel an unfinished navigation", async () => {
    const onCancelPending = vi.fn();
    historyMessageWindow.begin({
      sessionId: "chat-1",
      turnRows: [
        [
          { id: "user-2", role: "user", cards: [] },
          { id: "assistant-2", role: "assistant", cards: [] },
        ],
      ] as never[][],
      canLoadOlder: true,
      userMessages: [
        {
          messageId: "user-0",
          preview: "earlier message",
          createdAt: "2026-10-23T00:00:00Z",
          anchor: "opaque-anchor-0",
        },
        {
          messageId: "user-1",
          preview: "first message",
          createdAt: "2026-10-23T01:00:00Z",
          anchor: "opaque-anchor-1",
        },
        {
          messageId: "user-2",
          preview: "second message",
          createdAt: "2026-10-23T02:00:00Z",
          anchor: "opaque-anchor-2",
        },
      ],
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
      onNavigateToUserMessage: vi.fn(),
      onCancelPending,
    });
    historyMessageWindow.setLoading("chat-1", false);

    const { container, getByLabelText } = renderWithNavigation();
    await act(async () => {});
    const window = container.querySelector<HTMLElement>(
      "[data-history-message-window]",
    );
    act(() => fireEvent.click(getByLabelText("Previous user message")));
    act(() => fireEvent.wheel(window!, { deltaY: 10 }));

    expect(onCancelPending).toHaveBeenCalledTimes(2);
  });
});

it.each([
  [false, "completed"],
  [true, "completed"],
  [false, "failed"],
  [true, "canceled"],
])(
  "projects a resumed response in real SDK context, assistant-only=%s terminal=%s",
  async (assistantOnly, status) => {
    const visit = {};
    const response = {
      id: "sdk-response",
      role: "assistant" as const,
      msgStatus: "generating" as const,
      cards: [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: {
            id: "runtime-response",
            status: "in_progress",
            metadata: { turn_id: "turn-live" },
            output: [],
          },
        },
      ],
    };
    const user = storedUser("stored-user");
    const messages = assistantOnly ? [response] : [user, response];
    captureResumedTurn(messages, visit);
    const stored = { ...response, id: "history-response", history: true };
    const rows = assistantOnly ? [[stored]] : [[user, stored]];
    historyMessageWindow.begin({
      sessionId: "chat-live",
      liveVisit: visit,
      turnRows: rows,
      canLoadOlder: false,
      onLoadOlder: vi.fn(),
      onFillOlder: vi.fn(),
    } as any);
    let sdk!: ReturnType<typeof useChatAnywhereMessages>;
    function Probe() {
      sdk = useChatAnywhereMessages();
      return null;
    }
    const tree = (currentSessionId: string) =>
      createElement(
        ComposedProvider,
        {
          options: { session: { currentSessionId } },
          cards: {},
        } as any,
        createElement(Probe),
        createElement(
          "div",
          {
            className: "qwenpaw-chat-anywhere-message-list",
          },
          createElement(HistoryMessageWindowCard),
        ),
      );
    const view = render(tree("chat-live"));
    await act(async () => {
      sdk.setSessionMessages("chat-live", messages);
    });
    const growing = {
      ...response,
      cards: [
        {
          ...response.cards[0],
          data: {
            ...response.cards[0].data,
            output: [
              {
                id: "step-1",
                type: "message",
                content: [{ type: "text", text: "live body" }],
              },
            ],
          },
        },
      ],
    };
    await act(async () => {
      sdk.setSessionMessages(
        "chat-live",
        assistantOnly ? [growing] : [user, growing],
      );
    });
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("live body");
    expect(
      view.container.querySelectorAll('[data-role="assistant"]'),
    ).toHaveLength(1);
    expect(view.container.querySelector('[id="sdk-response"]')).toBeNull();
    expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
    const steered = {
      ...growing,
      cards: [
        {
          ...growing.cards[0],
          data: {
            ...growing.cards[0].data,
            output: [
              ...growing.cards[0].data.output,
              {
                id: "steer",
                type: "message",
                content: [{ type: "text", text: "steer body" }],
              },
            ],
          },
        },
      ],
    };
    await act(async () => {
      sdk.setSessionMessages("chat-live", [steered]);
    });
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("live bodysteer body");
    expect(
      view.container.querySelectorAll('[data-role="assistant"]'),
    ).toHaveLength(1);
    // A foreign session update cannot overwrite the visible response.
    await act(async () => {
      sdk.setSessionMessages("other-session", [response]);
    });
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("live bodysteer body");
    await act(async () => view.rerender(tree("other-session")));
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("");
    await act(async () => view.rerender(tree("chat-live")));
    await act(async () => sdk.setSessionMessages("chat-live", [steered]));
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("live bodysteer body");
    // Ambiguous owners must not guess which response belongs in the slot.
    await act(async () => {
      sdk.setSessionMessages("chat-live", [
        steered,
        { ...steered, id: "duplicate" },
      ]);
    });
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("");
    const terminal = {
      ...steered,
      msgStatus: "finished" as const,
      cards: [
        { ...steered.cards[0], data: { ...steered.cards[0].data, status } },
      ],
    };
    await act(async () => {
      sdk.setSessionMessages("chat-live", [terminal]);
    });
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("live bodysteer body");
    // Same session name, new visit: old owner cannot project into the new window.
    act(() =>
      historyMessageWindow.begin({
        ...historyMessageWindow.getSnapshot()!,
        liveVisit: {},
      } as any),
    );
    expect(
      view.container.querySelector('[id="history-response"]')?.textContent,
    ).toBe("");
    const persisted = JSON.parse(JSON.stringify(terminal));
    persisted.id = "persisted-response";
    const confirmed = reconcileHistorySnapshot([terminal], [persisted]);
    expect(hasPendingLiveTurn(confirmed)).toBe(false);
    await act(async () => {
      sdk.setSessionMessages("chat-live", confirmed);
      historyMessageWindow.setTurnRows("chat-live", [confirmed], false);
    });
    expect(view.container.textContent).toContain("live bodysteer body");
    view.unmount();
    act(() => historyMessageWindow.end());
  },
);
