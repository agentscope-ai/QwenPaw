import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import ComposedProvider from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/ChatAnywhere/ComposedProvider";
import {
  AgentScopeRuntimeMessageType,
  AgentScopeRuntimeRunStatus,
} from "@agentscope-ai/chat";
import {
  DeferredHistoryContent,
  EagerHistoryContent,
  HostRequestCard,
  HostResponseCard,
} from "./HostBubbles";
import { TurnForkAction } from "./TurnForkAction";
import { getApiUrl } from "../../api/config";
import { contentToRequestParts, type CopyableResponse } from "./utils";
import * as assistantMarkdown from "./AssistantMarkdown";
import { ChatScalar, ChatList } from "../../plugins/registry/slotKeys";
import {
  setAssistantMessageDisplayPreference,
  setShowThinkingPreference,
} from "../../utils/chatDisplayPreference";

const extensions = vi.hoisted(() => ({
  scalar: {} as Record<string, unknown>,
  lists: {} as Record<string, unknown[]>,
}));
vi.mock("../../plugins/registry/useChatExtensions", () => ({
  useChatScalarSnapshot: () => extensions.scalar,
  useChatListSnapshot: () =>
    new Proxy(extensions.lists, {
      get: (target, key: string) => target[key] ?? [],
    }),
}));
vi.mock("../../components/RenderableCodeBlock", () => ({
  renderableCodeComponents: {},
}));
vi.mock("../../features/files-workspace/ResponseArtifactList", () => ({
  default: () => null,
}));
vi.mock("../../components/Chat/MediaDownload", () => ({
  DownloadableAudios: () => null,
}));
vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: (key: string) => key }),
}));
// Keep the real vendor Request/Card and SDK contexts. Only visual leaves are
// stubbed: the shared test design alias omits vendor ConfigProvider internals.
vi.mock("@agentscope-ai/icons", async (importOriginal) => {
  const icons = await importOriginal<Record<string, unknown>>();
  const placeholder = () => <span />;
  return new Proxy(icons, {
    has: (target, key) =>
      Reflect.has(target, key) || String(key).startsWith("Spark"),
    get: (target, key) =>
      Reflect.get(target, key) ??
      (String(key).startsWith("Spark") ? placeholder : undefined),
  });
});
vi.mock("@agentscope-ai/chat/lib/Bubble", () => ({
  default: Object.assign(
    ({
      cards,
    }: {
      cards?: Array<{
        data:
          | { content?: string }
          | Array<{ name?: string; url?: string; src?: string }>;
      }>;
    }) => (
      <div>
        {cards?.map((card, index) => (
          <span key={index}>
            {Array.isArray(card.data)
              ? card.data.map((file) => (
                  <a key={file.url || file.src} href={file.url || file.src}>
                    {file.name}
                  </a>
                ))
              : card.data.content}
          </span>
        ))}
      </div>
    ),
    {
      Spin: () => <span>loading</span>,
      Interrupted: () => <span>interrupted</span>,
    },
  ),
}));
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Request/Actions",
  () => ({
    default: ({ data }: { data?: { created_at?: number } }) => (
      <span data-testid="request-actions" data-created-at={data?.created_at}>
        request-actions
      </span>
    ),
  }),
);
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Reasoning",
  () => ({
    default: ({ data }: { data: { content: Array<{ text?: string }> } }) => (
      <span>{data.content[0]?.text ?? "reasoning content"}</span>
    ),
  }),
);
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Tool",
  () => ({ default: () => <span>tool content</span> }),
);
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Actions",
  () => ({
    default: ({ messageId }: { messageId: string }) => (
      <span data-testid="response-actions">{messageId}</span>
    ),
  }),
);
vi.mock("./LazyAccordion", () => ({
  default: ({
    renderChildren,
    defaultOpen,
    stateKey,
  }: {
    stateKey?: string[];
    renderChildren: () => ReactNode;
    defaultOpen: boolean;
  }) => (
    <section
      data-testid="steps"
      data-state-key={JSON.stringify(stateKey)}
      data-open={String(defaultOpen)}
    >
      {renderChildren()}
    </section>
  ),
}));

function provider(children: ReactNode, fork = false) {
  return (
    <ComposedProvider
      options={{
        api: {},
        actions: fork
          ? {
              list: [
                {
                  key: "fork",
                  render: ({ data }: { data: CopyableResponse }) => (
                    <TurnForkAction
                      data={data}
                      agentId="default"
                      onFork={() => {}}
                      title="fork-action"
                    />
                  ),
                } as never,
              ],
            }
          : undefined,
        session: {
          currentSessionId: undefined,
          api: {
            getSessionList: async () => [],
            getSession: async (id) => ({ id, name: id, messages: [] }),
            createSession: async (draft) => {
              const session = {
                id: "fixture-session",
                name: draft.name || "",
                messages: [],
              };
              return { sessions: [session], session };
            },
            updateSession: async () => [],
            removeSession: async () => [],
          },
        },
      }}
      cards={{}}
    >
      {children}
    </ComposedProvider>
  );
}

beforeEach(() => {
  extensions.scalar = {};
  extensions.lists = {};
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("response rendering continuity", () => {
  let callbacks: IntersectionObserverCallback[];
  beforeEach(() => {
    callbacks = [];
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(callback: IntersectionObserverCallback) {
          callbacks.push(callback);
        }
        observe() {}
        disconnect() {}
        unobserve() {}
      },
    );
    vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
      ({ content }) => <span>{content}</span>,
    );
  });
  afterEach(() => vi.restoreAllMocks());

  function response(history: boolean, status: string, steer = false) {
    const output = [
      {
        id: "continuity-answer",
        type: "message",
        role: "assistant",
        status,
        content: [{ type: "text", text: "already rendered answer" }],
        metadata: { qwenpaw_history: history, after_user_message_id: "u1" },
      },
    ];
    if (steer)
      output.unshift({
        ...output[0],
        id: "continuity-steer",
        role: "user",
        content: [{ type: "text", text: "steer instruction" }],
      });
    return {
      id: "continuity-response",
      status,
      output,
      metadata: {
        turn_id: "continuity-turn",
        steer_scope: "continuity-scope",
        initial_user_message_id: "u1",
        qwenpaw_history: history,
        steer_receipts_loaded: true,
      },
    };
  }

  function card(data: ReturnType<typeof response>, id = "continuity-response") {
    return provider(<HostResponseCard id={id} data={data as never} />);
  }

  it.each([
    [false, "completed"],
    [true, "completed"],
    [false, "canceled"],
    [true, "canceled"],
  ] as const)(
    "keeps rendered text at terminal (steer=%s, status=%s)",
    (steer, status) => {
      const view = render(card(response(false, "in_progress", steer)));
      expect(screen.getByText("already rendered answer")).toBeInTheDocument();
      view.rerender(card(response(true, status, steer)));
      expect(screen.getByText("already rendered answer")).toBeInTheDocument();
    },
  );

  it("renders an assistant-only historical fragment when generation resumes", () => {
    const view = render(card(response(true, "completed")));
    expect(screen.queryByText("already rendered answer")).toBeNull();
    view.rerender(card(response(true, "in_progress")));
    expect(screen.getByText("already rendered answer")).toBeInTheDocument();
    view.rerender(card(response(true, "completed")));
    expect(screen.getByText("already rendered answer")).toBeInTheDocument();
  });

  it.each(["message", "turn", "unmount"])(
    "resets live rendering for a new %s identity",
    (identity) => {
      const view = render(card(response(false, "in_progress")));
      expect(screen.getByText("already rendered answer")).toBeInTheDocument();
      const saved = response(true, "completed");
      if (identity === "turn") saved.metadata.turn_id = "another-turn";
      if (identity === "unmount") view.rerender(provider(null));
      view.rerender(
        card(saved, identity === "message" ? "another-response" : undefined),
      );
      expect(screen.queryByText("already rendered answer")).toBeNull();
      act(() =>
        callbacks.forEach((callback) =>
          callback(
            [{ isIntersecting: true } as IntersectionObserverEntry],
            {} as IntersectionObserver,
          ),
        ),
      );
      expect(screen.getByText("already rendered answer")).toBeInTheDocument();
    },
  );

  it.each([false, true])("keeps cold history deferred (steer=%s)", (steer) => {
    render(card(response(true, "completed", steer)));
    expect(screen.queryByText("already rendered answer")).toBeNull();
    act(() =>
      callbacks.forEach((callback) =>
        callback(
          [{ isIntersecting: true } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        ),
      ),
    );
    expect(screen.getByText("already rendered answer")).toBeInTheDocument();
  });

  it("inherits eager history rendering from its parent", () => {
    render(
      provider(
        <EagerHistoryContent>
          <HostResponseCard
            id="continuity-response"
            data={response(true, "completed") as never}
          />
        </EagerHistoryContent>,
      ),
    );
    expect(screen.getByText("already rendered answer")).toBeInTheDocument();
    expect(callbacks).toHaveLength(0);
  });
});

describe("merged host bubbles behavior", () => {
  it("bounds mounted reasoning steps inside a large assistant response", () => {
    const output = Array.from({ length: 200 }, (_, index) => ({
      id: `reason-${index}`,
      object: "message",
      type: "reasoning",
      role: "assistant",
      status: "completed",
      content: [{ type: "text", text: `bounded-reason-${index}` }],
    }));
    const view = render(
      provider(
        <HostResponseCard
          id="bounded"
          data={
            {
              id: "bounded",
              object: "response",
              status: "completed",
              output,
            } as never
          }
        />,
      ),
    );
    expect(view.getAllByText(/^bounded-reason-/)).toHaveLength(32);
    expect(view.queryByText("bounded-reason-199")).toBeNull();
  });

  it.each(["⟦ internal summary ⟧", "<!-- ⟦ internal summary ⟧ -->"])(
    "hides historical headline %s without mutating stored content",
    (headline) => {
      vi.stubGlobal("IntersectionObserver", undefined);
      const original = `Visible reply\n\n${headline}`;
      const content = [{ type: "text" as const, text: original }];
      const markdown = vi
        .spyOn(assistantMarkdown, "AssistantMarkdown")
        .mockImplementation(({ content: text }) => <span>{text}</span>);
      try {
        setAssistantMessageDisplayPreference("expanded");
        render(
          provider(
            <HostResponseCard
              id="headline-history"
              data={{
                id: "response",
                status: AgentScopeRuntimeRunStatus.Completed,
                output: [
                  {
                    id: "reply",
                    role: "assistant",
                    type: AgentScopeRuntimeMessageType.MESSAGE,
                    status: AgentScopeRuntimeRunStatus.Completed,
                    metadata: { qwenpaw_history: true },
                    content,
                  },
                ],
              }}
            />,
          ),
        );
        expect(screen.getByText("Visible reply")).toBeInTheDocument();
        expect(screen.queryByText(/internal summary/)).toBeNull();
        expect(content[0].text).toBe(original);
      } finally {
        markdown.mockRestore();
      }
    },
  );

  it("retains the same step group and expansion key when history prepends reasoning", () => {
    setAssistantMessageDisplayPreference("result-collapsed");
    setShowThinkingPreference(true);
    const output = [
      {
        id: "reason",
        type: AgentScopeRuntimeMessageType.REASONING,
        role: "assistant",
        status: "completed",
        content: [{ type: "text", text: "earlier" }],
      },
      {
        id: "tool",
        type: AgentScopeRuntimeMessageType.FUNCTION_CALL,
        role: "assistant",
        status: "completed",
        content: [
          {
            type: "data",
            data: {
              name: "execute_shell_command",
              call_id: "T",
              arguments: "{}",
            },
          },
        ],
      },
    ];
    const card = (start: number) =>
      provider(
        <EagerHistoryContent>
          <HostResponseCard
            id="history-turn:B"
            data={
              {
                id: "B",
                metadata: { turn_id: "B", qwenpaw_history: true },
                status: "completed",
                output: output.slice(start),
              } as never
            }
          />
        </EagerHistoryContent>,
      );
    const view = render(card(1));
    const group = screen.getByTestId("steps");
    const key = group.dataset.stateKey;
    expect(key).toBeTruthy();
    view.rerender(card(0));
    expect(screen.getByText("earlier")).toBeInTheDocument();
    expect(screen.getByTestId("steps")).toBe(group);
    expect(JSON.parse(group.dataset.stateKey!)).toEqual(
      expect.arrayContaining(JSON.parse(key!)),
    );
  });

  it.each(["expanded", "result-collapsed", "process-collapsed"] as const)(
    "keeps a truncation warning visible with %s messages",
    (preference) => {
      setAssistantMessageDisplayPreference(preference);
      const markdown = vi
        .spyOn(assistantMarkdown, "AssistantMarkdown")
        .mockImplementation(({ content }) => <p>{content}</p>);
      try {
        render(
          provider(
            <HostResponseCard
              id="truncated"
              data={{
                id: "response",
                status: AgentScopeRuntimeRunStatus.Completed,
                output: [
                  {
                    id: "partial",
                    role: "assistant",
                    type: AgentScopeRuntimeMessageType.MESSAGE,
                    status: AgentScopeRuntimeRunStatus.Completed,
                    content: [{ type: "text", text: "partial answer" }],
                    metadata: {
                      metadata: {
                        qwenpaw_model_completion: {
                          finish_reason: "length",
                          truncated: true,
                        },
                      },
                    },
                  },
                ],
              }}
            />,
          ),
        );
        expect(screen.getByText("partial answer")).toBeInTheDocument();
        expect(screen.getByRole("status")).toHaveTextContent(
          "chat.outputTruncated",
        );
      } finally {
        markdown.mockRestore();
      }
    },
  );

  it("defers historical content until it approaches the viewport", () => {
    let notify: IntersectionObserverCallback | undefined;
    const disconnect = vi.fn();
    const observe = vi.fn();
    class IntersectionObserverStub {
      constructor(callback: IntersectionObserverCallback) {
        notify = callback;
      }

      disconnect = disconnect;
      observe = observe;
      unobserve = vi.fn();
      takeRecords = () => [];
      root = null;
      rootMargin = "300px 0px";
      thresholds = [0];
    }
    vi.stubGlobal("IntersectionObserver", IntersectionObserverStub);

    render(
      <DeferredHistoryContent enabled>
        <span>historical markdown</span>
      </DeferredHistoryContent>,
    );

    expect(screen.queryByText("historical markdown")).not.toBeInTheDocument();
    expect(observe).toHaveBeenCalledTimes(1);
    act(() => {
      notify?.(
        [{ isIntersecting: true } as IntersectionObserverEntry],
        {} as IntersectionObserver,
      );
    });
    expect(screen.getByText("historical markdown")).toBeInTheDocument();
    expect(disconnect).toHaveBeenCalled();
  });

  it.each([
    [undefined, AgentScopeRuntimeRunStatus.InProgress, true],
    [null, AgentScopeRuntimeRunStatus.InProgress, true],
    [undefined, AgentScopeRuntimeRunStatus.Completed, false],
    [
      AgentScopeRuntimeRunStatus.Completed,
      AgentScopeRuntimeRunStatus.InProgress,
      false,
    ],
  ])(
    "uses message status when text status is %s (message %s)",
    async (status, messageStatus, isStreaming) => {
      const markdown = vi
        .spyOn(assistantMarkdown, "AssistantMarkdown")
        .mockImplementation(() => <></>);
      try {
        setAssistantMessageDisplayPreference("expanded");
        render(
          provider(
            <HostResponseCard
              id="sdk-message"
              data={{
                id: "response",
                status: messageStatus,
                output: [
                  {
                    id: "text-message",
                    type: AgentScopeRuntimeMessageType.MESSAGE,
                    role: "assistant",
                    status: messageStatus,
                    content: [
                      { type: "text", text: "```openui-lang\nroot =", status },
                    ],
                  },
                ],
              }}
              isLast
            />,
          ),
        );
        await act(async () => {});
        const props = markdown.mock.calls[markdown.mock.calls.length - 1][0];
        expect({
          isStreaming: props.isStreaming,
          cursor: props.cursor,
        }).toEqual({
          isStreaming,
          // Preserve the existing vendor cursor behavior for users without plugins.
          cursor: false,
        });
      } finally {
        markdown.mockRestore();
      }
    },
  );

  it("delegates oversized history to the shared Markdown renderer", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    const content = Array.from(
      { length: 3000 },
      (_, index) => `## Finding ${index}\n\n${"x".repeat(32)}\n\n`,
    ).join("");
    const markdown = vi
      .spyOn(assistantMarkdown, "AssistantMarkdown")
      .mockImplementation(({ content: chunk }) => (
        <span data-testid="history-markdown-chunk">{chunk}</span>
      ));
    try {
      setAssistantMessageDisplayPreference("expanded");
      render(
        provider(
          <HostResponseCard
            id="history-message"
            data={{
              id: "history-response",
              status: AgentScopeRuntimeRunStatus.Completed,
              output: [
                {
                  id: "large-history-message",
                  type: AgentScopeRuntimeMessageType.MESSAGE,
                  role: "assistant",
                  status: AgentScopeRuntimeRunStatus.Completed,
                  metadata: { qwenpaw_history: true },
                  content: [{ type: "text", text: content }],
                },
              ],
            }}
          />,
        ),
      );

      expect(screen.getAllByTestId("history-markdown-chunk")).toHaveLength(1);
      expect(screen.getByTestId("history-markdown-chunk").textContent).toBe(
        content,
      );
    } finally {
      markdown.mockRestore();
    }
  });

  it("delegates response actions without injecting regenerate", async () => {
    setAssistantMessageDisplayPreference("expanded");
    const output = [
      {
        id: "reason",
        type: AgentScopeRuntimeMessageType.REASONING,
        role: "assistant",
        status: AgentScopeRuntimeRunStatus.Completed,
        content: [],
      },
      {
        id: "tool",
        type: AgentScopeRuntimeMessageType.FUNCTION_CALL,
        role: "assistant",
        status: AgentScopeRuntimeRunStatus.Completed,
        content: [],
      },
    ];
    render(
      provider(
        <HostResponseCard
          id="sdk-message-id"
          data={{
            id: "runtime-response-id",
            status: AgentScopeRuntimeRunStatus.Completed,
            output,
          }}
          isLast
        />,
      ),
    );
    const reasoning = screen.getByText("reasoning content");
    expect(reasoning).toBeInTheDocument();
    expect(reasoning.parentElement?.className).toContain("reasoningStep");
    expect(screen.getByText("tool content")).toBeInTheDocument();
    expect(screen.queryByTestId("steps")).not.toBeInTheDocument();
    await act(async () => {
      setShowThinkingPreference(false);
    });
    expect(screen.queryByText("reasoning content")).not.toBeInTheDocument();
    await act(async () => {
      setAssistantMessageDisplayPreference("process-collapsed");
    });
    expect(screen.getByTestId("steps")).toHaveAttribute("data-open", "false");
    expect(screen.getByTestId("response-actions")).toHaveTextContent(
      "sdk-message-id",
    );
    expect(
      screen.queryByRole("button", { name: "chat.regenerate" }),
    ).not.toBeInTheDocument();
  });

  it("renders every text block in a multi-block reasoning message", () => {
    setAssistantMessageDisplayPreference("expanded");
    render(
      provider(
        <HostResponseCard
          id="multi-reasoning"
          data={{
            id: "response",
            status: AgentScopeRuntimeRunStatus.Completed,
            output: [
              {
                id: "reasoning",
                role: "assistant",
                type: AgentScopeRuntimeMessageType.REASONING,
                status: AgentScopeRuntimeRunStatus.Completed,
                content: [
                  { type: "text", text: "reasoning first" },
                  { type: "text", text: "reasoning last" },
                ],
              },
            ],
          }}
        />,
      ),
    );
    expect(
      screen.getByText("reasoning first reasoning last"),
    ).toHaveTextContent("reasoning first reasoning last");
  });

  it("retains the original request card's content and ordered prepend/append fallback", () => {
    extensions.lists[ChatList.requestPrepend] = [
      {
        pluginId: "test",
        item: {
          id: "late",
          order: 20,
          render: () => <span>prepend-late</span>,
        },
      },
      {
        pluginId: "test",
        item: {
          id: "early",
          order: 10,
          render: () => <span>prepend-early</span>,
        },
      },
    ];
    extensions.lists[ChatList.requestAppend] = [
      {
        pluginId: "test",
        item: { id: "append", render: () => <span>append-content</span> },
      },
    ];
    extensions.scalar[ChatScalar.requestRender] = {
      pluginId: "test",
      value: ({ fallback }: { fallback: () => ReactNode }) => (
        <div data-testid="plugin-request">{fallback()}</div>
      ),
    };
    const { container } = render(
      provider(
        <HostRequestCard
          data={{
            input: [
              {
                role: "user",
                content: [{ type: "text", text: "original request content" }],
              },
            ],
          }}
        />,
      ),
    );
    expect(screen.getByTestId("plugin-request")).toBeInTheDocument();
    expect(container.textContent).toMatch(
      /prepend-early[\s\S]*prepend-late[\s\S]*original request content[\s\S]*append-content[\s\S]*request-actions/,
    );
  });
});

it.each([false, true])(
  "renders committed steer attachments (history=%s)",
  (history) => {
    vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
      ({ content }) => <span>{content}</span>,
    );
    setAssistantMessageDisplayPreference("expanded");
    const output = [
      {
        id: "a1",
        role: "assistant",
        content: [{ type: "text", text: "before steer" }],
        metadata: { after_user_message_id: "u1" },
      },
      {
        id: "s1",
        role: "user",
        content: [
          { type: "text", text: "change direction" },
          { type: "image", image_url: "/media/183b00d_image.png" },
        ],
        metadata: {
          input_kind: "steer",
          client_message_id: "c1",
          timestamp: "2026-11-27T06:37:14.385Z",
        },
      },
      {
        id: "a2",
        role: "assistant",
        content: [{ type: "text", text: "after steer" }],
        metadata: { after_user_message_id: "s1" },
      },
    ].map((m) => ({ ...m, type: "message", status: "completed" }));
    const view = render(
      provider(
        <HostResponseCard
          id="turn"
          data={
            {
              id: "r",
              status: "completed",
              output,
              metadata: { qwenpaw_history: history },
            } as never
          }
        />,
      ),
    );
    expect(view.getByLabelText("chat.steer.user").textContent).toContain(
      "change direction",
    );
    expect(
      view.getByLabelText("chat.steer.user").querySelector("a"),
    ).toHaveAttribute(
      "href",
      getApiUrl("/files/preview/media/183b00d_image.png"),
    );
    expect(output[1].content[1]).toMatchObject({
      image_url: "/media/183b00d_image.png",
    });
    expect(view.getAllByTestId("response-actions")).toHaveLength(1);
    expect(view.getByTestId("request-actions")).toHaveAttribute(
      "data-created-at",
      String(Date.parse("2026-11-27T06:37:14.385Z") / 1000),
    );
  },
);

const NOTE = { label: "a plugin's own field" };
const VOICE = { qwenpaw_voice: { interrupted: false } };

it.each([
  ["any plugin", { display_only: true, ...NOTE }, false],
  ["any plugin, first", { display_only: true, ...NOTE }, true],
  ["voice", { display_only: true, ...VOICE }, false],
  // Stored before assistant rows had the mark.
  ["legacy voice", VOICE, false],
  ["legacy voice, first", VOICE, true],
])("labels a display-only reply once (%s)", (_name, mark, first) => {
  vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
    ({ content }) => <span>{content}</span>,
  );
  setAssistantMessageDisplayPreference("expanded");
  extensions.lists[ChatList.responsePrepend] = [
    {
      pluginId: "test",
      item: {
        id: "label",
        render: ({
          data,
        }: {
          data: { output: Array<{ metadata?: Record<string, unknown> }> };
        }) => {
          const metadata = data.output[0]?.metadata;
          return metadata?.label || metadata?.qwenpaw_voice ? (
            <b>spoken-label</b>
          ) : null;
        },
      },
    },
  ];
  const row = (id: string, role: string, metadata: object) => ({
    id,
    role,
    type: "message",
    status: "completed",
    content: [{ type: "text", text: `text-${id}` }],
    metadata,
  });
  const output = [
    ...(first
      ? []
      : [
          row("a1", "assistant", { after_user_message_id: "u1" }),
          row("said", "user", { input_kind: "steer", display_only: true }),
        ]),
    row("reply", "assistant", { ...mark, after_user_message_id: "said" }),
    row("s1", "user", { input_kind: "steer", client_message_id: "c1" }),
    row("a2", "assistant", { after_user_message_id: "s1" }),
  ];
  const { container } = render(
    provider(
      <HostResponseCard
        id="turn"
        data={
          {
            id: "r",
            status: "completed",
            output,
            metadata: { qwenpaw_history: true },
          } as never
        }
      />,
    ),
  );
  expect(screen.getAllByText("spoken-label")).toHaveLength(1);
  expect(container.textContent).toMatch(
    first
      ? /spoken-label[\s\S]*text-reply[\s\S]*text-s1[\s\S]*text-a2/
      : /text-a1[\s\S]*text-said[\s\S]*spoken-label[\s\S]*text-reply[\s\S]*text-s1[\s\S]*text-a2/,
  );
  expect(container.textContent?.match(/text-reply/g)).toHaveLength(1);
});

it("keeps the actions with the agent when a display-only reply comes last", () => {
  vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
    ({ content }) => <span>{content}</span>,
  );
  setAssistantMessageDisplayPreference("expanded");
  const row = (id: string, metadata: object) => ({
    id,
    role: "assistant",
    type: "message",
    status: "completed",
    content: [{ type: "text", text: `text-${id}` }],
    metadata,
  });
  render(
    provider(
      <HostResponseCard
        id="turn"
        data={
          {
            id: "r",
            status: "completed",
            output: [
              row("a1", { after_user_message_id: "u1" }),
              row("reply", { display_only: true }),
            ],
            metadata: { qwenpaw_history: true },
          } as never
        }
      />,
    ),
  );
  const order = screen
    .getByTestId("response-actions")
    .compareDocumentPosition(screen.getByText("text-reply"));
  expect(order & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it.each([
  ["a display-only user row", ["said"], false, 1],
  ["a failed receipt", [], true, 1],
  ["a display-only user row and a failed receipt", ["said"], true, 1],
  ["a display-only user row and an empty message", ["said", "empty"], false, 1],
  ["a display-only user row and an answer", ["said", "answer"], false, 1],
  ["a display-only user row and no error", ["said"], false, 0],
])(
  "shows the error of a turn once, with only %s",
  async (_name, ids, receipt, errors) => {
    const { useSteerStore } = await import("../../stores/steerStore");
    vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
      ({ content }) => <span>{content}</span>,
    );
    const rows: Record<string, object> = {
      said: {
        role: "user",
        content: [{ type: "text", text: "spoken" }],
        metadata: { input_kind: "steer", display_only: true },
      },
      // What the recorder stores for a turn that failed before any output.
      empty: { role: "assistant", content: [] },
      answer: { role: "assistant", content: [{ type: "text", text: "half" }] },
    };
    const scope = `scope-${_name}`;
    if (receipt)
      useSteerStore.getState().merge(scope, [
        {
          turn_id: "turn",
          client_message_id: "c",
          user_message_id: "",
          content: [{ type: "text", text: "typed" }],
          status: "failed",
          revision: 1,
          append_seq: 1,
        },
      ]);
    const view = render(
      provider(
        <HostResponseCard
          id="turn"
          data={
            {
              id: "r",
              status: errors ? "failed" : "completed",
              error: errors ? { code: "500", message: "model failed" } : null,
              output: ids.map((id) => ({
                id,
                type: "message",
                status: "completed",
                ...rows[id],
              })),
              metadata: { turn_id: "turn", steer_scope: scope },
            } as never
          }
        />,
      ),
    );
    expect(view.queryAllByText("interrupted")).toHaveLength(errors);
    expect(view.queryAllByLabelText("chat.steer.user")).toHaveLength(
      Number(ids.includes("said")) + Number(receipt),
    );
  },
);

it("keeps streaming content and all attachment previews through steer receipt states", async () => {
  const { useSteerStore } = await import("../../stores/steerStore");
  vi.spyOn(assistantMarkdown, "AssistantMarkdown").mockImplementation(
    ({ content }) => <span>{content}</span>,
  );
  setAssistantMessageDisplayPreference("expanded");
  const data = {
    id: "r-stable",
    status: "in_progress",
    metadata: {
      turn_id: "t-stable",
      steer_scope: "scope-stable",
      initial_user_message_id: "u1",
    },
    output: [
      {
        id: "a-stable",
        type: "message",
        role: "assistant",
        status: "in_progress",
        content: [{ type: "text", text: "original running text" }],
        metadata: { after_user_message_id: "u1" },
      },
    ],
  };
  const content = [
    { type: "text", text: "fix next step" },
    { type: "image", image_url: "C:/media/clipboard.png" },
    { type: "file", file_url: "/media/report.pdf", file_name: "report.pdf" },
    { type: "file", file_url: "/media/report.docx", file_name: "report.docx" },
    { type: "file", file_url: "/media/report.xlsx", file_name: "report.xlsx" },
    { type: "file", file_url: "/media/archive.zip", file_name: "archive.zip" },
    { type: "audio", data: "/media/audio.mp3" },
    { type: "video", video_url: "/media/video.mp4" },
  ];
  const originalContent = structuredClone(content);
  const expectedUrls = [
    "C:/media/clipboard.png",
    "media/report.pdf",
    "media/report.docx",
    "media/report.xlsx",
    "media/archive.zip",
    "media/audio.mp3",
    "media/video.mp4",
  ].map((path) => getApiUrl(`/files/preview/${path}`));
  const chat = (response: ReactNode) =>
    provider(
      <>
        <div data-testid="previous-user">
          <HostRequestCard
            data={{
              input: [
                { role: "user", content: contentToRequestParts(content) },
              ],
            }}
          />
        </div>
        {response}
      </>,
    );
  const view = render(
    chat(<HostResponseCard id="t-stable" data={data as never} />),
  );
  const original = view.getByText("original running text");
  const previousLinks = Array.from(
    view.getByTestId("previous-user").querySelectorAll("a"),
  );
  expect(previousLinks.map((a) => a.getAttribute("href"))).toEqual(
    expectedUrls,
  );
  let steerNode: HTMLElement | undefined;
  for (const [revision, status] of [
    "submitting",
    "unknown",
    "accepted",
    "applied",
    "sync_failed",
    "failed",
  ].entries()) {
    act(() =>
      useSteerStore.getState().merge("scope-stable", [
        {
          turn_id: "t-stable",
          client_message_id: "c",
          user_message_id:
            status === "submitting" || status === "unknown" ? "" : "s1",
          content,
          status,
          revision,
          append_seq: 1,
        },
      ]),
    );
    const row = view.getByLabelText("chat.steer.user");
    if (steerNode) expect(row).toBe(steerNode);
    steerNode = row;
    for (const delta of ["first delta", "second delta"]) {
      view.rerender(
        chat(
          <HostResponseCard
            id="t-stable"
            data={
              {
                ...data,
                output: [
                  {
                    ...data.output[0],
                    content: [{ type: "text", text: delta }],
                  },
                ],
              } as never
            }
          />,
        ),
      );
      expect(view.getByLabelText("chat.steer.user")).toBe(row);
      expect(view.getByText(delta)).toBe(original);
    }
    view.rerender(
      chat(<HostResponseCard id="t-stable" data={data as never} />),
    );
    expect(
      Array.from(row.querySelectorAll("a"), (a) => a.getAttribute("href")),
    ).toEqual(expectedUrls);
    const currentLinks = Array.from(
      view.getByTestId("previous-user").querySelectorAll("a"),
    );
    expect(currentLinks.map((a) => a.getAttribute("href"))).toEqual(
      expectedUrls,
    );
    currentLinks.forEach((link, index) =>
      expect(link).toBe(previousLinks[index]),
    );
    expect(content).toEqual(originalContent);
    expect(
      useSteerStore.getState().receipts["scope-stable"][0].content,
    ).toEqual(originalContent);
    expect(view.getByText("original running text")).toBe(original);
  }
  expect(view.getByText("original running text")).toBe(original);
  expect(view.getByLabelText("chat.steer.user").textContent).toContain(
    "fix next step",
  );
  expect(view.getAllByTestId("response-actions")).toHaveLength(1);
  view.rerender(
    chat(
      <HostResponseCard
        id="t-stable"
        data={{ ...data, status: "canceled" } as never}
      />,
    ),
  );
  expect(view.queryByText("interrupted")).toBeNull();
  expect(
    view
      .getByTestId("response-actions")
      .compareDocumentPosition(view.getByLabelText("chat.steer.user")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(view.getByText("original running text")).toBe(original);
  view.rerender(
    chat(
      <HostResponseCard
        id="t-stable"
        data={
          {
            ...data,
            status: "canceled",
            metadata: { ...data.metadata, qwenpaw_history: true },
          } as never
        }
      />,
    ),
  );
  expect(view.queryByText("interrupted")).toBeNull();
  expect(view.getByText("original running text")).toBeInTheDocument();
  expect(view.getAllByTestId("response-actions")).toHaveLength(1);
  act(() => setAssistantMessageDisplayPreference("result-collapsed"));
  view.rerender(
    chat(
      <HostResponseCard
        id="t-stable"
        data={
          {
            ...data,
            status: "canceled",
            output: [
              ...data.output,
              {
                id: "cancelled-thinking",
                type: "reasoning",
                role: "assistant",
                status: "canceled",
                content: [{ type: "text", text: "partial" }],
                metadata: { after_user_message_id: "u1" },
              },
            ],
          } as never
        }
      />,
    ),
  );
  expect(view.getAllByTestId("steps")).toHaveLength(1);
  expect(view.queryByText("interrupted")).toBeNull();
});

it.each([false, true])(
  "does not leave an empty assistant before an immediate steer (placeholder=%s)",
  async (placeholder) => {
    const data = {
      id: "early-response",
      status: "in_progress",
      metadata: {
        turn_id: "early-turn",
        steer_scope: "early-scope",
        initial_user_message_id: "user1",
      },
      output: [],
    };
    const view = render(
      provider(<HostResponseCard id="early" data={data as never} />),
    );
    expect(view.getAllByText("loading")).toHaveLength(1);
    const steer = {
      id: "steer1",
      role: "user",
      type: "message",
      status: "completed",
      content: [{ type: "text", text: "immediate correction" }],
      metadata: { client_message_id: "early-client" },
    };
    const output = [
      ...(placeholder
        ? [
            {
              id: "empty-assistant",
              role: "assistant",
              type: "message",
              status: "completed",
              content: [{ type: "text", text: "" }],
              metadata: { after_user_message_id: "user1" },
            },
          ]
        : []),
      steer,
    ];
    view.rerender(
      provider(
        <HostResponseCard id="early" data={{ ...data, output } as never} />,
      ),
    );
    expect(view.getAllByText("loading")).toHaveLength(1);
    const user = view.getByLabelText("chat.steer.user");
    expect(user.parentElement?.firstElementChild).toBe(user);
    expect(view.queryByTestId("response-actions")).toBeNull();
    view.rerender(
      provider(
        <HostResponseCard
          id="early"
          data={
            {
              ...data,
              status: "completed",
              output: [
                ...output,
                {
                  id: "answer-after-steer",
                  role: "assistant",
                  type: "message",
                  status: "completed",
                  content: [{ type: "text", text: "corrected answer" }],
                  metadata: { after_user_message_id: "steer1" },
                },
              ],
            } as never
          }
        />,
      ),
    );
    expect(view.queryByText("loading")).toBeNull();
    expect(view.getByText("corrected answer")).toBeInTheDocument();
    expect(view.getAllByTestId("response-actions")).toHaveLength(1);
    expect(user.parentElement?.firstElementChild).toBe(user);
    view.rerender(
      provider(
        <HostResponseCard
          id="early"
          data={{ ...data, status: "canceled", output } as never}
        />,
      ),
    );
    expect(view.queryByText("loading")).toBeNull();
    expect(view.getAllByText("interrupted")).toHaveLength(1);
    expect(view.queryByTestId("response-actions")).toBeNull();
    expect(user.parentElement?.firstElementChild).toBe(user);
    const { useSteerStore } = await import("../../stores/steerStore");
    const retry = vi.fn();
    const pageReceipt = {
      turn_id: "early-turn",
      client_message_id: "failed-input",
      user_message_id: "failed-user",
      append_seq: 1,
      revision: 2,
      status: "failed",
      reason: "cancelled",
      content: [
        { type: "text", text: "retained failed attachment" },
        {
          type: "file",
          file_url: "/media/probe.txt",
          file_name: "probe.txt",
        },
      ],
    };
    useSteerStore.setState({
      receipts: {},
      retry: { "empty-history-scope": retry },
    });
    await act(async () =>
      view.rerender(
        provider(
          <HostResponseCard
            id="early"
            data={
              {
                ...data,
                status: "canceled",
                output: [],
                metadata: {
                  turn_id: "early-turn",
                  steer_scope: "empty-history-scope",
                  can_fork: true,
                  fork_capability_status: "canceled",
                  steer_receipts_loaded: true,
                  steer_receipts: [pageReceipt],
                  qwenpaw_history: true,
                },
              } as never
            }
          />,
          true,
        ),
      ),
    );
    expect(view.queryByRole("button", { name: "fork-action" })).toBeNull();
    expect(retry).not.toHaveBeenCalled();
    expect(view.getByLabelText("chat.steer.user").textContent).toContain(
      "retained failed attachment",
    );
    expect(view.getByRole("link", { name: "probe.txt" })).toHaveAttribute(
      "href",
      getApiUrl("/files/preview/media/probe.txt"),
    );
    expect(view.getAllByText("interrupted")).toHaveLength(1);
    expect(view.queryByTestId("response-actions")).toBeNull();
    act(() => useSteerStore.setState({ receipts: {}, retry: {} }));
  },
);
