import {
  captureResumedTurn,
  captureLiveTurn,
  responseTurnId,
  reconcileHistorySnapshot,
  preserveLiveBubbleIds,
  getPendingHistoryWriter,
  hasPendingLiveTurn,
} from "./chatHistoryRefresh";
import {
  createEmptyInputQueueState,
  enqueueInputQueueState,
  getInputQueueStorageKey,
} from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/InputQueue";
import { ChatSessionActivation } from "./components/ChatSessionActivation";
import { ChatSessionTransition } from "./components/ChatSessionTransition";
import SdkRef from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Ref";
import SdkInput from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/Input";
/**
 * Installed-SDK protocol integration, NOT browser/backend/model E2E.
 *
 * No SDK context, hook, controller or session adapter is mocked. The R5
 * renderer probe stubs visual leaves unsupported by the shared design alias. HTTP-client fixtures supply chat records; a real ReadableStream
 * drives the SDK SSE reader. The small router host reproduces CoPaw's controlled
 * currentSessionId and SDK-confirmed onSessionCreated navigation. It does not
 * mount ChatPage's queue drain/ownership effects, so pending host queue assertions
 * establish isolation, not background-drain or cross-tab acceptance.
 *
 * The unobserved loading test characterizes pinned beta
 * 1.2.0-beta.1789540479556. If an SDK upgrade clears idle loading itself,
 * its expected-true assertion fails: review removal of the host workaround.
 * Observed-path regression tests independently require loading=false.
 * Run: npm run test:run -- src/pages/Chat/sdkSessionLifecycle.integration.test.tsx
 */
import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { HostResponseCard } from "./HostBubbles";
import { preserveReverseMessageViewport } from "./messageScroll";
import { wrapReplayFastForward } from "./replayFastForward";
import { batchLiveChatDeltas } from "./liveDeltaBatch";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useContextSelector } from "use-context-selector";
import {
  useChatAnywhereInput,
  useChatAnywhereSessionsState,
} from "@agentscope-ai/chat";
import {
  ChatAnywhereMessagesContext,
  useChatAnywhereMessages,
} from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereMessagesContext";
import ComposedProvider from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/ChatAnywhere/ComposedProvider";
import useChatController from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/hooks/useChatController";
import { useChatAnywhereSessionLoader } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereSessionsContext";
import type {
  IAgentScopeRuntimeWebUIRef,
  IAgentScopeRuntimeWebUIOptions,
} from "@agentscope-ai/chat";
import api, { type ChatSpec } from "../../api";
import { useAgentStore } from "../../stores/agentStore";
import {
  syncSessionsGlobal,
  useSessionListStore,
} from "../../stores/sessionListStore";
import { ApiError } from "../../api/request";
import i18n, { i18nReady } from "../../i18n";
import { useMessageQueueStore } from "../../stores/messageQueueStore";
import { useCreateNewSession } from "./hooks/useCreateNewSession";
import { useChatRouteResolution } from "./hooks/useChatRouteResolution";
import type { StageDraft } from "./pendingDrafts";
import { getDraftStorageKey, useChatInputDraft } from "./chatInputDraft";
import { menuRegistry } from "../../plugins/registry/store";
import sessionApi from "./sessionApi";
import { createSdkSessionAdapter } from "./sdkSessionAdapter";
import { cancelSdkChatRequest } from "./sdkCancellation";
import { useChatAnywhereCommandDispatcher } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/useChatAnywhereEventEmitter";

vi.mock("@agentscope-ai/design", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ConfigProvider: (await import("antd")).ConfigProvider,
}));

vi.mock("@agentscope-ai/icons", async (importOriginal) => {
  const icons = await importOriginal<Record<string, unknown>>();
  return new Proxy(icons, {
    has: (target, key) =>
      Reflect.has(target, key) || String(key).startsWith("Spark"),
    get: (target, key) =>
      Reflect.get(target, key) ??
      (String(key).startsWith("Spark") ? () => null : undefined),
  });
});
// The shared design alias omits ConfigProvider. Stub visual leaves only;
// the SDK controller, SSE reader, message store and host renderer stay real.
vi.mock("@agentscope-ai/chat/lib/Bubble/Interrupted", () => ({
  default: () => <span>interrupted</span>,
}));
vi.mock("./AssistantMarkdown", () => ({
  AssistantMarkdown: ({ content }: { content: string }) => (
    <span>{content}</span>
  ),
}));
vi.mock("./LazyAccordion", () => ({
  default: ({ renderChildren }: { renderChildren: () => ReactNode }) => (
    <section>{renderChildren()}</section>
  ),
}));
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Reasoning",
  () => ({
    default: () => <span>reasoning</span>,
  }),
);
vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Actions",
  () => ({ default: () => null }),
);

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const AGENT = "default";

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function record(id: string, name = id): ChatSpec {
  return {
    id,
    name,
    session_id: `runtime-${id}`,
    user_id: "default",
    channel: "console",
    created_at: null,
    updated_at: null,
    status: "idle",
  };
}

type TransportData = Parameters<
  NonNullable<NonNullable<IAgentScopeRuntimeWebUIOptions["api"]>["fetch"]>
>[0];

function createFixture() {
  const records = [record(A)];
  const trace: string[] = [];
  const streams: Array<{
    data: TransportData;
    close: () => void;
    emit: (event: Record<string, unknown>) => void;
  }> = [];
  const stop = vi
    .fn<(id: string) => Promise<{ stopped: boolean }>>()
    .mockResolvedValue({ stopped: true });
  const create = vi
    .spyOn(api, "createChat")
    .mockImplementation(async (draft) => {
      const chat = {
        ...record(records.length === 1 ? B : `unexpected-${records.length}`),
        ...draft,
      };
      records.push(chat);
      trace.push(`POST:${chat.id}`);
      return chat;
    });
  vi.spyOn(api, "listChats").mockImplementation(async () => [...records]);
  const history = vi.spyOn(api, "getChat").mockImplementation(async (id) => {
    trace.push(`GET-idle:${id}`);
    return { status: "idle", messages: [] };
  });
  const transport = vi.fn(async (data: TransportData) => {
    trace.push(`SSE:${data.session_id}`);
    let close = () => {};
    let emit: (event: Record<string, unknown>) => void = () => {};
    let closed = false;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        emit = (event) =>
          controller.enqueue(
            new TextEncoder().encode(
              `data: ${
                event.type === "replay_end"
                  ? '{"type": "replay_end"}'
                  : JSON.stringify(event)
              }\n\n`,
            ),
          );
        close = () => {
          if (closed) return;
          closed = true;
          controller.close();
        };
        controller.enqueue(
          new TextEncoder().encode(
            `data: ${JSON.stringify({
              object: "response",
              id: `run-${data.session_id}`,
              status: "in_progress",
              created_at: 1,
              output: [],
            })}\n\n`,
          ),
        );
        data.signal?.addEventListener("abort", close, { once: true });
      },
      cancel() {
        closed = true;
        data.signal?.removeEventListener("abort", close);
      },
    });
    streams.push({ data, close, emit });
    return new Response(body, {
      headers: { "Content-Type": "text/event-stream" },
    });
  });
  return { records, trace, create, history, transport, streams, stop };
}

type Fixture = ReturnType<typeof createFixture>;
type Probe = {
  dispatch: ReturnType<typeof useChatAnywhereCommandDispatcher>;
  path: string;
  newChat: ReturnType<typeof useCreateNewSession>;
  navigate: ReturnType<typeof useNavigate>;
  sessions: ReturnType<typeof useChatAnywhereSessionsState>;
  input: ReturnType<typeof useInputSnapshot>;
  messages: ReturnType<typeof useChatAnywhereMessages>;
  controller: ReturnType<typeof useChatController>;
};

function useInputSnapshot() {
  return useChatAnywhereInput((state) => state);
}

function mountHost(
  fixture: Fixture,
  creationGate?: ReturnType<typeof deferred>,
  observeIdle = false,
  withRetryTransition = false,
  borrowQueueEntry = false,
  composer?: {
    beforeSubmit?: (sessionId?: string) => Promise<boolean>;
    suggestions?: { value: string; label: string }[];
  },
  diagnosticContent?: ReactNode,
  diagnosticParser?: NonNullable<
    IAgentScopeRuntimeWebUIOptions["api"]
  >["responseParser"],
) {
  let probe!: Probe;
  const sdkRef = {
    current: null as IAgentScopeRuntimeWebUIRef | null,
  };
  const loaded: Array<{ id: string; generating: boolean }> = [];
  // These are forwarding methods, not replacements for SDK/CoPaw behavior.
  const sessionMethods = {
    getSessionList: () => sessionApi.getSessionList(),
    getSession: async (id: string) => {
      const session = await sessionApi.getSession(id);
      loaded.push({ id, generating: !!session?.generating });
      return session;
    },
    createSession: async (
      draft: Parameters<typeof sessionApi.createSession>[0],
    ) => {
      const result = await sessionApi.createSession(draft);
      fixture.trace.push("host-create-resolved");
      // Hold the adapter result: no host navigation is allowed until the SDK
      // accepts creation. Never modify SDK internals to force a race.
      if (creationGate) await creationGate.promise;
      fixture.trace.push("adapter-create-return");
      return result;
    },
    updateSession: (draft: Parameters<typeof sessionApi.updateSession>[0]) =>
      sessionApi.updateSession(draft),
    removeSession: (draft: Parameters<typeof sessionApi.removeSession>[0]) =>
      sessionApi.removeSession(draft),
  };
  const observerCalls: Array<{
    id: string;
    generating: boolean;
    ready: boolean;
  }> = [];
  const adapter = createSdkSessionAdapter(
    sessionMethods,
    observeIdle
      ? (id, session) => {
          observerCalls.push({
            id,
            generating: !!session?.generating,
            ready: adapter.isReady(id),
          });
          if (session && !session.generating)
            probe?.input.setSessionLoading?.(id, false);
        }
      : undefined,
  );
  const readySnapshots: Array<{
    id: string;
    loading: boolean | string;
    sessionLoading: boolean | string | undefined;
  }> = [];
  const unsubscribe = adapter.subscribe(() => {
    const id = probe?.sessions.currentSessionId;
    if (id && adapter.isReady(id))
      readySnapshots.push({
        id,
        loading: probe.input.getLoading(),
        sessionLoading: probe.input.getSessionLoading?.(id),
      });
  });

  function ProbeView() {
    const controller = useChatController();
    const dispatch = useChatAnywhereCommandDispatcher();
    useChatAnywhereSessionLoader();
    const newChat = useCreateNewSession();
    const sessions = useChatAnywhereSessionsState();
    const input = useInputSnapshot();
    const messages = useChatAnywhereMessages();
    const navigate = useNavigate();
    const { pathname: path } = useLocation();
    useLayoutEffect(() => {
      probe = {
        dispatch,
        path,
        newChat,
        navigate,
        sessions,
        input,
        messages,
        controller,
      };
    });
    if (composer) {
      return (
        <SdkInput
          onSubmit={(data, options) => {
            fixture.trace.push("composer-submit");
            const submission = controller.handleSubmit(data, options);
            pendingSubmissions.push(
              Promise.resolve(submission).catch(() => {}),
            );
            return submission;
          }}
          onCancel={controller.handleCancel}
          queue={{
            items: [],
            isOwner: true,
            onEnqueue: controller.enqueueQueuedInput,
          }}
        />
      );
    }
    return withRetryTransition ? <div data-testid="sdk-loader-probe" /> : null;
  }

  function RouterHost() {
    const { pathname } = useLocation();
    const navigate = useNavigate();
    const [refreshKey, setRefreshKey] = useState(0);
    const currentSessionId = pathname.split("/")[2] || undefined;
    const {
      draftEditorRef,
      beginPendingDraft,
      getSubmitScope,
      handoverComposerDraft,
      onDraftChange,
      onDraftConsumed,
    } = useChatInputDraft(Boolean(composer), AGENT, currentSessionId);
    const beforeSubmit = composer?.beforeSubmit;
    useLayoutEffect(() => {
      sessionApi.invalidateSessionCreation();
      return () => sessionApi.invalidateSessionCreation();
    }, [currentSessionId]);
    useLayoutEffect(() => {
      sessionApi.onSessionCreated = (id) => {
        fixture.trace.push(`onSessionCreated:${id}`);
        sessionApi.lastActiveChatId = id;
        useAgentStore.getState().setLastChatId(AGENT, id);
        if (composer) handoverComposerDraft(AGENT, id);
        navigate(`/chat/${id}`, { replace: true });
      };
      return () => {
        sessionApi.onSessionCreated = null;
      };
    }, [handoverComposerDraft, navigate]);
    const options = useMemo<IAgentScopeRuntimeWebUIOptions>(
      () => ({
        session: {
          multiple: true,
          currentSessionId,
          api: adapter.api,
          onCurrentSessionChange: (id) => sessionApi.activateCreatedSession(id),
        },
        sender: {
          suggestions: composer?.suggestions,
          queue: borrowQueueEntry
            ? { enable: true, getQueueKey: () => "", maxSize: 0 }
            : false,
          beforeSubmit: async (_data, stage?: StageDraft) => {
            stage?.();
            return beforeSubmit ? beforeSubmit(currentSessionId) : true;
          },
          draftEditorRef,
          beginPendingDraft,
          getSubmitScope,
          onDraftChange,
          onDraftConsumed,
        },
        api: {
          fetch: fixture.transport,
          responseParser: diagnosticParser,
          cancel: async (data) => {
            await cancelSdkChatRequest(data, {
              resolveBackendSessionId: (id) =>
                sessionApi.getRealIdForSession(id),
              stopChat: fixture.stop,
            });
          },
          reconnect: (data) => fixture.transport({ ...data, input: [] }),
        },
      }),
      [
        beforeSubmit,
        draftEditorRef,
        beginPendingDraft,
        currentSessionId,
        getSubmitScope,
        onDraftChange,
        onDraftConsumed,
      ],
    );
    return (
      <ComposedProvider options={options} cards={{}}>
        <ChatSessionActivation
          sessionId={currentSessionId}
          sdkRef={sdkRef}
          adapter={adapter}
        />
        {withRetryTransition ? (
          <ChatSessionTransition
            adapter={adapter}
            sessionId={currentSessionId}
            onRetry={() => setRefreshKey((current) => current + 1)}
          >
            <ProbeView key={refreshKey} />
          </ChatSessionTransition>
        ) : (
          <ProbeView />
        )}
        {diagnosticContent}
        <SdkRef ref={sdkRef} />
      </ComposedProvider>
    );
  }

  render(
    <MemoryRouter initialEntries={[`/chat/${A}`]}>
      <RouterHost />
    </MemoryRouter>,
  );
  return {
    current: () => probe,
    loaded,
    adapter,
    observerCalls,
    readySnapshots,
    unsubscribe,
  };
}

let fixture: Fixture;
it.each(
  ["completed", "failed", "canceled"].flatMap((status) =>
    [false, true].map((zeroEvents) => ({ status, zeroEvents })),
  ),
)(
  "disconnected SDK writer accepts authoritative $status zeroEvents=$zeroEvents",
  async ({ status, zeroEvents }) => {
    const visit = {};
    let closeEmpty!: () => void;
    if (zeroEvents)
      fixture.transport.mockImplementation(async (data) => {
        expect(
          captureLiveTurn(
            host.current().messages.getSessionMessages(A),
            data.input[data.input.length - 1],
            "receipt-zero",
            visit,
          ),
        ).toBeDefined();
        return new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              closeEmpty = () => controller.close();
            },
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        );
      });
    const host = mountHost(fixture);
    await waitFor(() =>
      expect(host.loaded).toContainEqual({ id: A, generating: false }),
    );
    const handle = await act(async () =>
      host.current().dispatch("handleExecute", {
        data: { query: "partial before disconnect", fileList: [] },
        options: { sessionId: A },
      }),
    );
    await act(async () => {
      await handle.accepted;
    });
    if (!zeroEvents) {
      act(() =>
        fixture.streams[0].emit({
          object: "response",
          id: "same-run",
          status: "in_progress",
          created_at: 1,
          metadata: { turn_id: "same-turn" },
          output: [
            {
              object: "message",
              id: "answer",
              role: "assistant",
              type: "message",
              status: "in_progress",
              content: [{ type: "text", text: "partial answer" }],
            },
          ],
        }),
      );
      await waitFor(() =>
        expect(
          JSON.stringify(host.current().messages.getSessionMessages(A)),
        ).toContain("partial answer"),
      );
      expect(
        captureResumedTurn(
          host.current().messages.getSessionMessages(A),
          visit,
        ),
      ).toBeDefined();
    }
    act(() => (zeroEvents ? closeEmpty() : fixture.streams[0].close()));
    await waitFor(() => expect(handle.getState()).toBe("disconnected"));
    await waitFor(() => expect(host.current().input.getLoading()).toBe(false));
    const previous = host.current().messages.getSessionMessages(A);
    const live = previous.find((m) => m.role === "assistant")!;
    expect(live.msgStatus).toBe("generating");
    if (zeroEvents) {
      expect(live.cards).toEqual([]);
      expect(responseTurnId(live)).toBeUndefined();
    }
    const snapshot = [
      ...(zeroEvents
        ? [
            {
              id: "stored-user",
              role: "user" as const,
              history: true,
              cards: [
                {
                  code: "AgentScopeRuntimeRequestCard",
                  data: {
                    input: [
                      {
                        id: "stored-user",
                        metadata: { qwenpaw_client_message_id: "receipt-zero" },
                      },
                    ],
                  },
                },
              ],
            },
          ]
        : []),
      {
        ...live,
        id: "stored-response",
        msgStatus: "finished" as const,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: { metadata: { turn_id: "same-turn" } },
          },
        ].map((card) => ({
          ...card,
          data: {
            ...card.data,
            status,
            output: [
              {
                id: "answer",
                role: "assistant",
                type: "message",
                status: "completed",
                content: [{ type: "text", text: "complete server answer" }],
              },
            ],
          },
        })),
      },
    ];
    // Object spread also copies symbols: authoritative wire data never has owners.
    const authoritative = JSON.parse(JSON.stringify(snapshot));
    expect(
      preserveLiveBubbleIds(previous, authoritative).find(
        (message) => message.role === "assistant",
      )!.cards![0].data.status,
    ).toBe(status);
    const control = previous.map((m) =>
      m === live ? { ...m, msgStatus: "finished" as const } : m,
    );
    expect(
      reconcileHistorySnapshot(control, authoritative).find(
        (m) => m.role === "assistant",
      )!.cards![0].data.status,
    ).toBe(status);
    const scope = getPendingHistoryWriter(previous, visit);
    expect(scope).toBeDefined();
    expect(handle.getState()).toBe("disconnected");
    const installed = reconcileHistorySnapshot(
      previous,
      authoritative,
      true,
      scope,
    );
    expect(hasPendingLiveTurn(installed)).toBe(false);
    expect(reconcileHistorySnapshot(previous, installed, true, scope)).toEqual(
      installed,
    );
    expect(
      hasPendingLiveTurn(
        reconcileHistorySnapshot(previous, authoritative, false, scope),
      ),
    ).toBe(true);
    const actual = installed.find((m) => m.role === "assistant")!;
    host.unsubscribe();
    expect(actual.cards![0].data.status).toBe(status);
    expect(actual.msgStatus).toBe("finished");
    expect(actual.id).toBe(live.id);
    expect(JSON.stringify(actual.cards)).toContain("complete server answer");
    expect(JSON.stringify(actual.cards)).not.toContain("partial answer");
    expect(
      installed.filter((message) => message.role === "assistant"),
    ).toHaveLength(1);
  },
);
let pendingSubmissions: Promise<unknown>[];
let gates: Array<ReturnType<typeof deferred>>;

beforeEach(() => {
  sessionApi.resetForTests();
  useSessionListStore.setState({ sessions: [], _setLibrarySessions: null });
  useAgentStore.setState({ selectedAgent: AGENT, lastChatIdByAgent: {} });
  useMessageQueueStore.setState({ queues: {}, runStates: {} });
  localStorage.clear();
  pendingSubmissions = [];
  gates = [];
  fixture = createFixture();
  // Unexpected network requests must fail, never reach a live backend.
  vi.stubGlobal(
    "fetch",
    vi.fn(() => {
      throw new Error("Unexpected live fetch in SDK protocol test");
    }),
  );
});

afterEach(async () => {
  vi.useRealTimers();
  cleanup();
  gates.forEach((gate) => gate.resolve());
  fixture.streams.forEach((stream) => stream.close());
  await Promise.allSettled(pendingSubmissions);
  sessionApi.resetForTests();
  useMessageQueueStore.setState({ queues: {}, runStates: {} });
  useAgentStore.setState({ lastChatIdByAgent: {} });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function startA(host: ReturnType<typeof mountHost>) {
  await waitFor(() =>
    expect(host.loaded).toContainEqual({ id: A, generating: false }),
  );
  act(() => {
    pendingSubmissions.push(
      Promise.resolve(
        host.current().controller.handleSubmit({
          query: "A still streaming",
          fileList: [],
        }),
      ),
    );
  });
  await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(1));
  expect(host.current().sessions.currentSessionId).toBe(A);
  expect(host.current().input.getLoading()).toBe(true);
  expect(fixture.streams[0].data.signal?.aborted).toBe(false);
  useMessageQueueStore.getState().enqueue(A, {
    text: "A pending host message",
    agentId: AGENT,
    backendSessionId: `runtime-${A}`,
    userId: "default",
    channel: "console",
  });
  expect(host.current().controller.inputQueueEnabled).toBe(false);
  expect(host.current().controller.inputQueue).toEqual([]);
}

function mountLinkedHost(initialPath: string) {
  let probe!: Pick<Probe, "navigate" | "sessions" | "messages" | "path">;

  function LinkedProbe() {
    useChatAnywhereSessionLoader();
    const sessions = useChatAnywhereSessionsState();
    const messages = useChatAnywhereMessages();
    const visibleMessages = useContextSelector(
      ChatAnywhereMessagesContext,
      (state) => state.messages,
    );
    const navigate = useNavigate();
    const { pathname: path } = useLocation();
    useLayoutEffect(() => {
      probe = { navigate, sessions, messages, path };
    });
    return (
      <output data-testid="linked-messages">
        {JSON.stringify(visibleMessages)}
      </output>
    );
  }

  function LinkedHost() {
    const { pathname } = useLocation();
    const { selectedAgent } = useAgentStore();
    const referenceId = pathname.split("/")[2] || undefined;
    const resolution = useChatRouteResolution(referenceId, selectedAgent);
    const currentSessionId = resolution.blocked ? undefined : referenceId;
    const sdkRef = useRef<IAgentScopeRuntimeWebUIRef>(null);
    const adapter = useMemo(
      () => createSdkSessionAdapter(sessionApi.bindToOwner()),
      // SessionApi's store subscription advances ownership synchronously.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      [selectedAgent],
    );
    const options = useMemo<IAgentScopeRuntimeWebUIOptions>(
      () => ({
        session: {
          multiple: true,
          currentSessionId,
          api: adapter.api,
        },
        sender: { queue: false },
        api: { fetch: fixture.transport },
      }),
      [currentSessionId, adapter],
    );
    return (
      <ChatSessionTransition
        adapter={adapter}
        sessionId={currentSessionId}
        pending={resolution.blocked}
        error={resolution.error}
      >
        <ComposedProvider key={selectedAgent} options={options} cards={{}}>
          <ChatSessionActivation
            sessionId={currentSessionId}
            sdkRef={sdkRef}
            adapter={adapter}
          />
          <LinkedProbe />
          <SdkRef ref={sdkRef} />
        </ComposedProvider>
      </ChatSessionTransition>
    );
  }

  vi.spyOn(menuRegistry, "refresh").mockImplementation(() => {});
  render(
    <MemoryRouter initialEntries={[initialPath]}>
      <LinkedHost />
    </MemoryRouter>,
  );
  return { current: () => probe };
}

function linkedHistory(id: string) {
  return {
    status: "idle" as const,
    messages: [
      {
        id: `message-${id}`,
        role: "user",
        type: "message",
        content: `linked-history-${id}`,
        metadata: null,
      },
    ],
  };
}

describe("installed SDK activation after route ownership resolution", () => {
  it.each(["1788357954784-abc123", "9a8f4757-69c8-4179-b8a4-f02471bba385"])(
    "loads persisted history through a resolved runtime alias (%s)",
    async (alias) => {
      vi.spyOn(api, "resolveChat").mockResolvedValue({
        agent_id: AGENT,
        chat: { ...record(B), session_id: alias },
      });
      vi.mocked(api.listChats).mockResolvedValue([]);
      fixture.history.mockResolvedValue(linkedHistory(B));
      const host = mountLinkedHost(`/chat/${alias}`);

      await waitFor(() => {
        expect(screen.getByTestId("linked-messages")).toHaveTextContent(
          `linked-history-${B}`,
        );
        expect(screen.getByTestId("linked-messages")).toBeVisible();
      });
      expect(host.current().sessions.currentSessionId).toBe(alias);
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object));
      expect(fixture.create).not.toHaveBeenCalled();
    },
  );

  it.each([false, true])(
    "loads reassigned runtime history over a stale sidebar (preloaded=%s)",
    async (preloaded) => {
      const alias = "9a8f4757-69c8-4179-b8a4-f02471bba385";
      vi.mocked(api.listChats).mockResolvedValue([
        { ...record(A), session_id: alias },
      ]);
      sessionApi.preferredChatId = alias;
      await sessionApi.getSessionList();
      fixture.history.mockResolvedValue(linkedHistory(A));
      if (preloaded) await sessionApi.preloadSession(alias);
      fixture.history.mockClear();
      fixture.history.mockImplementation(async (id) => {
        if (id === A) throw new ApiError(404, "Chat not found");
        return linkedHistory(id);
      });
      vi.spyOn(api, "resolveChat").mockResolvedValue({
        agent_id: AGENT,
        chat: { ...record(B), session_id: alias },
      });
      const host = mountLinkedHost(`/chat/${alias}`);

      await waitFor(() => {
        expect(screen.getByTestId("linked-messages")).toHaveTextContent(
          `linked-history-${B}`,
        );
        expect(screen.getByTestId("linked-messages")).toBeVisible();
      });
      expect(screen.getByTestId("linked-messages")).not.toHaveTextContent(
        `linked-history-${A}`,
      );
      expect(host.current().sessions.currentSessionId).toBe(alias);
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object));
      expect(fixture.history).not.toHaveBeenCalledWith(A, expect.any(Object));
      expect(fixture.create).not.toHaveBeenCalled();
    },
  );

  it("keeps archived history when a runtime alias becomes its canonical route", async () => {
    const alias = "9a8f4757-69c8-4179-b8a4-f02471bba385";
    vi.spyOn(api, "resolveChat").mockResolvedValue({
      agent_id: AGENT,
      chat: { ...record(B), session_id: alias, archived: true },
    });
    vi.mocked(api.listChats).mockResolvedValue([]);
    fixture.history.mockResolvedValue(linkedHistory(B));
    const host = mountLinkedHost(`/chat/${alias}`);
    await waitFor(() =>
      expect(screen.getByTestId("linked-messages")).toHaveTextContent(
        `linked-history-${B}`,
      ),
    );

    await act(async () =>
      host.current().navigate(`/chat/${B}`, { replace: true }),
    );

    await waitFor(() =>
      expect(host.current().sessions.currentSessionId).toBe(B),
    );
    expect(screen.getByTestId("linked-messages")).toHaveTextContent(
      `linked-history-${B}`,
    );
    expect(fixture.history).toHaveBeenCalledOnce();
  });

  it("displays same-Agent cold-link history before its session list arrives", async () => {
    const listGate = deferred();
    const resolveGate = deferred();
    gates.push(listGate, resolveGate);
    let listReturned = false;
    vi.mocked(api.listChats).mockImplementation(async () => {
      await listGate.promise;
      listReturned = true;
      return fixture.records;
    });
    vi.spyOn(api, "resolveChat").mockImplementation(async () => {
      await resolveGate.promise;
      return { agent_id: AGENT, chat: record(B) };
    });
    fixture.history.mockResolvedValue(linkedHistory(B));
    const host = mountLinkedHost(`/chat/${B}`);

    expect(fixture.history).not.toHaveBeenCalled();
    expect(screen.getByTestId("linked-messages")).toBeVisible();
    expect(screen.getByTestId("linked-messages").parentElement).toHaveProperty(
      "inert",
      true,
    );
    await act(async () => resolveGate.resolve());
    await waitFor(() => {
      expect(screen.getByTestId("linked-messages")).toHaveTextContent(
        `linked-history-${B}`,
      );
      expect(screen.getByTestId("linked-messages")).toBeVisible();
      expect(
        screen.getByTestId("linked-messages").parentElement,
      ).toHaveProperty("inert", false);
    });
    expect(host.current().sessions.currentSessionId).toBe(B);
    expect(host.current().path).toBe(`/chat/${B}`);
    expect(listReturned).toBe(false);
    expect(fixture.create).not.toHaveBeenCalled();
  });

  it("restores visible history when an already-known Chat is archived elsewhere", async () => {
    vi.mocked(api.listChats).mockResolvedValue([record(B)]);
    await sessionApi.getSessionList();
    const resolve = vi.spyOn(api, "resolveChat").mockResolvedValue({
      agent_id: AGENT,
      chat: { ...record(B), archived: true },
    });
    fixture.history.mockResolvedValue(linkedHistory(B));
    const host = mountLinkedHost(`/chat/${B}`);
    await waitFor(() => {
      expect(screen.getByTestId("linked-messages")).toHaveTextContent(
        `linked-history-${B}`,
      );
      expect(screen.getByTestId("linked-messages")).toBeVisible();
    });
    expect(resolve).not.toHaveBeenCalled();

    vi.mocked(api.listChats).mockResolvedValue([]);
    await act(async () => {
      const list = await sessionApi.getSessionList();
      syncSessionsGlobal(list);
    });

    await waitFor(() => expect(resolve).toHaveBeenCalledOnce());
    await waitFor(() => {
      expect(screen.getByTestId("linked-messages")).toHaveTextContent(
        `linked-history-${B}`,
      );
      expect(screen.getByTestId("linked-messages")).toBeVisible();
    });
    expect(host.current().path).toBe(`/chat/${B}`);
    expect(host.current().sessions.currentSessionId).toBe(B);
    expect(fixture.create).not.toHaveBeenCalled();
  });

  it.each([false, true])(
    "shows a deletion error after sidebar polling (cold-resolved=%s)",
    async (coldResolved) => {
      vi.mocked(api.listChats).mockResolvedValue(
        coldResolved ? [] : [record(B)],
      );
      if (!coldResolved) await sessionApi.getSessionList();
      const resolve = vi.spyOn(api, "resolveChat");
      if (coldResolved) {
        resolve.mockResolvedValueOnce({ agent_id: AGENT, chat: record(B) });
      }
      resolve.mockRejectedValue(new ApiError(404, "Chat not found"));
      fixture.history.mockResolvedValue(linkedHistory(B));
      const host = mountLinkedHost(`/chat/${B}`);
      await waitFor(() => {
        expect(screen.getByTestId("linked-messages")).toHaveTextContent(
          `linked-history-${B}`,
        );
        expect(screen.getByTestId("linked-messages")).toBeVisible();
      });
      expect(resolve).toHaveBeenCalledTimes(coldResolved ? 1 : 0);

      if (coldResolved) {
        vi.mocked(api.listChats).mockResolvedValue([record(B)]);
        await act(async () => {
          syncSessionsGlobal(await sessionApi.getSessionList());
        });
      }
      vi.mocked(api.listChats).mockResolvedValue([]);
      await act(async () => {
        syncSessionsGlobal(await sessionApi.getSessionList());
      });

      await waitFor(() => expect(screen.getByRole("alert")).toBeVisible());
      expect(resolve).toHaveBeenCalledTimes(coldResolved ? 2 : 1);
      expect(screen.getByTestId("linked-messages")).not.toBeVisible();
      expect(
        screen.getByTestId("linked-messages").parentElement,
      ).toHaveProperty("inert", true);
      expect(
        screen.getByTestId("linked-messages").parentElement,
      ).toHaveAttribute("aria-hidden", "true");
      expect(
        screen.getByRole("heading", {
          name: i18n.t("chat.routeNotFoundTitle"),
        }),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: i18n.t("chat.newTask") }),
      ).toBeEnabled();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(
        screen.queryByRole("button", { name: i18n.t("common.retry") }),
      ).toBeNull();
      expect(host.current().path).toBe(`/chat/${B}`);
      expect(fixture.create).not.toHaveBeenCalled();
    },
  );

  it.each([AGENT, "linked-agent"])(
    "loads canonical history over a preloaded SDK alias (owner=%s)",
    async (owner) => {
      const aliased = { ...record(A), session_id: B };
      vi.mocked(api.listChats).mockImplementation(async () =>
        useAgentStore.getState().selectedAgent === AGENT ? [aliased] : [],
      );
      sessionApi.preferredChatId = B;
      await sessionApi.getSessionList();
      expect(sessionApi.getSessionIdentity(B)).toMatchObject({
        sdkSessionId: B,
        chatId: A,
      });
      await sessionApi.preloadSession(B);
      fixture.history.mockClear();
      const resolve = vi.spyOn(api, "resolveChat").mockResolvedValue({
        agent_id: owner,
        chat: { ...record(B), archived: true },
      });
      const historyOwners: string[] = [];
      fixture.history.mockImplementation(async (id) => {
        historyOwners.push(useAgentStore.getState().selectedAgent);
        return linkedHistory(id);
      });
      const host = mountLinkedHost(`/chat/${B}`);

      await waitFor(() => {
        expect(screen.getByTestId("linked-messages")).toHaveTextContent(
          `linked-history-${B}`,
        );
        expect(screen.getByTestId("linked-messages")).toBeVisible();
      });
      expect(resolve).toHaveBeenCalledOnce();
      expect(useAgentStore.getState().selectedAgent).toBe(owner);
      expect(historyOwners).toEqual([owner]);
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object));
      expect(fixture.history).not.toHaveBeenCalledWith(A, expect.any(Object));
      expect(host.current().path).toBe(`/chat/${B}`);
      expect(host.current().sessions.currentSessionId).toBe(B);
      expect(fixture.create).not.toHaveBeenCalled();
    },
  );

  it.each([404, 409])(
    "keeps repeated-alias history inert while resolution awaits %s",
    async (status) => {
      const alias = `runtime-${B}`;
      const gate = deferred();
      gates.push(gate);
      const resolve = vi
        .spyOn(api, "resolveChat")
        .mockResolvedValueOnce({
          agent_id: AGENT,
          chat: { ...record(B), session_id: alias },
        })
        .mockImplementationOnce(async () => {
          await gate.promise;
          throw new ApiError(status, "Unavailable Chat reference");
        });
      vi.mocked(api.listChats).mockResolvedValue([]);
      fixture.history.mockResolvedValue(linkedHistory(B));
      const host = mountLinkedHost(`/chat/${alias}`);
      await waitFor(() => {
        expect(screen.getByTestId("linked-messages")).toHaveTextContent(
          `linked-history-${B}`,
        );
        expect(screen.getByTestId("linked-messages")).toBeVisible();
      });
      await act(async () => host.current().navigate("/chat"));
      await act(async () => host.current().navigate(`/chat/${alias}`));

      expect(resolve).toHaveBeenCalledTimes(2);
      expect(screen.getByText(i18n.t("common.loading"))).toBeVisible();
      expect(screen.getByTestId("linked-messages")).toBeVisible();
      expect(
        screen.getByTestId("linked-messages").parentElement,
      ).toHaveProperty("inert", true);
      expect(fixture.history).toHaveBeenCalledOnce();
      await act(async () => gate.resolve());
      await waitFor(() => expect(screen.getByRole("alert")).toBeVisible());
      const messages = screen.getByTestId("linked-messages");
      if (status === 404) {
        expect(messages).not.toBeVisible();
        expect(messages.parentElement).toHaveAttribute("aria-hidden", "true");
        expect(
          screen.getByRole("heading", {
            name: i18n.t("chat.routeNotFoundTitle"),
          }),
        ).toBeVisible();
        expect(
          screen.getByRole("button", { name: i18n.t("chat.newTask") }),
        ).toBeEnabled();
      } else {
        expect(messages).toBeVisible();
        expect(messages.parentElement).not.toHaveAttribute("aria-hidden");
        expect(screen.getByRole("alert")).toHaveTextContent(
          i18n.t("chat.routeAmbiguous"),
        );
      }
      expect(messages.parentElement).toHaveProperty("inert", true);
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(host.current().path).toBe(`/chat/${alias}`);
      expect(fixture.create).not.toHaveBeenCalled();
    },
  );

  it("opens a foreign Agent's archived Chat with its actual SDK messages", async () => {
    vi.spyOn(api, "resolveChat").mockResolvedValue({
      agent_id: "linked-agent",
      chat: { ...record(B), archived: true },
    });
    vi.mocked(api.listChats).mockResolvedValue([]);
    const historyOwners: string[] = [];
    fixture.history.mockImplementation(async (id) => {
      historyOwners.push(useAgentStore.getState().selectedAgent);
      return linkedHistory(id);
    });
    const host = mountLinkedHost(`/chat/${B}`);

    await waitFor(() => {
      expect(screen.getByTestId("linked-messages")).toHaveTextContent(
        `linked-history-${B}`,
      );
      expect(screen.getByTestId("linked-messages")).toBeVisible();
    });
    expect(useAgentStore.getState().selectedAgent).toBe("linked-agent");
    expect(historyOwners).toEqual(["linked-agent"]);
    expect(host.current().sessions.currentSessionId).toBe(B);
    expect(host.current().path).toBe(`/chat/${B}`);
    expect(sessionApi.getSessionIdentity(B).sessionId).toBe(`runtime-${B}`);
    expect(fixture.create).not.toHaveBeenCalled();
  });

  it("restores cross-Agent back/forward navigation and ignores late history", async () => {
    const historyGate = deferred();
    gates.push(historyGate);
    vi.spyOn(api, "resolveChat").mockImplementation(async (id) => ({
      agent_id: id === A ? AGENT : "linked-agent",
      chat: record(id),
    }));
    vi.mocked(api.listChats).mockImplementation(async () => [
      record(useAgentStore.getState().selectedAgent === AGENT ? A : B),
    ]);
    fixture.history.mockImplementation(async (id) => {
      if (id === B) await historyGate.promise;
      return linkedHistory(id);
    });
    const host = mountLinkedHost(`/chat/${A}`);
    const visibleMessages = () =>
      JSON.stringify(host.current().messages.getMessages());
    await waitFor(() =>
      expect(visibleMessages()).toContain(`linked-history-${A}`),
    );

    await act(async () => host.current().navigate(`/chat/${B}`));
    await waitFor(() =>
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object)),
    );
    await act(async () => host.current().navigate(-1));
    await waitFor(() =>
      expect(visibleMessages()).toContain(`linked-history-${A}`),
    );
    await act(async () => historyGate.resolve());
    expect(host.current().path).toBe(`/chat/${A}`);
    expect(host.current().sessions.currentSessionId).toBe(A);
    expect(visibleMessages()).not.toContain(`linked-history-${B}`);

    await act(async () => host.current().navigate(1));
    await waitFor(() =>
      expect(visibleMessages()).toContain(`linked-history-${B}`),
    );
    expect(host.current().sessions.currentSessionId).toBe(B);
    expect(visibleMessages()).not.toContain(`linked-history-${A}`);
    expect(fixture.create).not.toHaveBeenCalled();
  });
});

describe("installed SDK session lifecycle with CoPaw's blank-new hook", () => {
  it.each(["/clear", "/new"])(
    "refreshes a running %s preload before the cache expires",
    async (command) => {
      const localId = "1700000000000-reset";
      fixture.records[0].session_id = localId;
      fixture.records.push(record(B));
      sessionApi.preferredChatId = localId;
      await sessionApi.getSessionList();
      fixture.history.mockResolvedValue({
        status: "running",
        messages: [
          {
            id: "reset-command",
            role: "user",
            type: "message",
            content: [{ type: "text", text: command }],
          },
        ],
      });
      const preloaded = await sessionApi.preloadSession(localId);
      expect(preloaded.realId).toBe(A);
      expect(preloaded.session.generating).toBe(true);
      expect(JSON.stringify(preloaded.session.messages)).toContain(command);

      fixture.history.mockResolvedValue({ status: "idle", messages: [] });
      const host = mountHost(fixture);
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      expect(host.current().messages.getMessages()).toEqual([]);
      for (const id of [A, localId]) {
        expect(
          localStorage.getItem(`qwenpaw_pending_user_msg_${id}`),
        ).toBeNull();
      }

      await act(async () => host.current().navigate(`/chat/${B}`));
      await waitFor(() => expect(host.adapter.isReady(B)).toBe(true));
      await act(async () => host.current().navigate(`/chat/${A}`));
      await waitFor(() => {
        expect(host.current().sessions.currentSessionId).toBe(A);
        expect(host.adapter.isReady(A)).toBe(true);
      });
      expect(host.current().messages.getMessages()).toEqual([]);
      expect(fixture.transport).not.toHaveBeenCalled();
    },
  );

  it.each(["/clear", "/new"])(
    "keeps cleared history empty after %s across navigation and remount",
    async () => {
      fixture.records.push(record(B));
      // The server projection is authoritative after reset completion.
      fixture.history.mockResolvedValue({ status: "idle", messages: [] });
      const host = mountHost(fixture);
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      expect(host.current().messages.getMessages()).toEqual([]);
      expect(localStorage.getItem(`qwenpaw_pending_user_msg_${A}`)).toBeNull();

      await act(async () => host.current().navigate(`/chat/${B}`));
      await waitFor(() => expect(host.adapter.isReady(B)).toBe(true));
      await act(async () => host.current().navigate(`/chat/${A}`));
      await waitFor(() => {
        expect(host.current().sessions.currentSessionId).toBe(A);
        expect(host.adapter.isReady(A)).toBe(true);
      });
      expect(host.current().messages.getMessages()).toEqual([]);

      cleanup();
      host.unsubscribe();
      sessionApi.resetForTests();
      const reloaded = mountHost(fixture);
      await waitFor(() => expect(reloaded.adapter.isReady(A)).toBe(true));
      expect(reloaded.current().messages.getMessages()).toEqual([]);
      expect(fixture.transport).not.toHaveBeenCalled();
    },
  );

  it("retries the real SDK loader and commits recovered history", async () => {
    await i18nReady;
    const user = userEvent.setup();
    const consoleError = vi
      .spyOn(console, "error")
      .mockImplementation(() => undefined);
    fixture.history
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("still offline"))
      .mockResolvedValueOnce({
        status: "idle",
        messages: [
          {
            id: "recovered-message",
            role: "assistant",
            type: "message",
            content: "Recovered history",
            metadata: null,
          },
        ],
      });
    const host = mountHost(fixture, undefined, false, true);

    await waitFor(() => expect(screen.getByRole("alert")).toBeVisible());
    let surface = screen.getByTestId("sdk-loader-probe").parentElement!;
    expect(surface.inert).toBe(true);
    expect(surface).toBeVisible();
    expect(host.current().sessions.currentSessionId).toBe(A);

    await user.click(
      screen.getByRole("button", { name: i18n.t("common.retry") }),
    );
    await waitFor(() => expect(fixture.history).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("alert")).toBeVisible();
    surface = screen.getByTestId("sdk-loader-probe").parentElement!;
    expect(surface.inert).toBe(true);
    expect(surface).toBeVisible();

    await user.click(
      screen.getByRole("button", { name: i18n.t("common.retry") }),
    );
    await waitFor(() =>
      expect(
        JSON.stringify(host.current().messages.getSessionMessages(A)),
      ).toContain("Recovered history"),
    );
    expect(fixture.history).toHaveBeenCalledTimes(3);
    expect(host.current().sessions.currentSessionId).toBe(A);
    expect(host.adapter.isReady(A)).toBe(true);
    expect(fixture.create).not.toHaveBeenCalled();
    expect(fixture.transport).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
    surface = screen.getByTestId("sdk-loader-probe").parentElement!;
    expect(surface.inert).toBe(false);
    await waitFor(() => expect(surface).toBeVisible());
    consoleError.mockRestore();
  });

  it("lets the original SDK clear the target while the host waits for readiness", async () => {
    const host = mountHost(fixture);
    await waitFor(() =>
      expect(host.loaded).toContainEqual({ id: A, generating: false }),
    );
    act(() =>
      host
        .current()
        .messages.setSessionMessages(A, [{ id: "visible-a", role: "user" }]),
    );
    const gate = deferred();
    gates.push(gate);
    fixture.history.mockImplementation(async () => {
      await gate.promise;
      return { status: "idle", messages: [] };
    });
    await act(async () => {
      host.current().navigate(`/chat/${B}`);
    });
    await waitFor(() =>
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object)),
    );
    expect(
      host
        .current()
        .messages.getSessionMessages(A)
        .map((message) => message.id),
    ).toEqual(["visible-a"]);
    expect(host.adapter.isReady(B)).toBe(false);
    await act(async () => {
      gate.resolve();
    });
    await waitFor(() =>
      expect(host.current().messages.getMessages()).toEqual([]),
    );
    expect(host.adapter.isReady(B)).toBe(true);
  });

  it("restores A during a pending B load, ignores late B, and can revisit B", async () => {
    const gate = deferred();
    gates.push(gate);
    fixture.records.push(record(B));
    fixture.history.mockImplementation(async (id) => {
      if (id === B) await gate.promise;
      return {
        status: "idle",
        messages: [
          {
            id: `message-${id}`,
            role: "user",
            type: "message",
            content: `history-${id}`,
            metadata: null,
          },
        ],
      };
    });
    const host = mountHost(fixture);
    const visibleMessages = () =>
      JSON.stringify(host.current().messages.getMessages());
    await waitFor(() => expect(visibleMessages()).toContain(`history-${A}`));
    await act(async () => {
      host.current().navigate(`/chat/${B}`);
    });
    await waitFor(() =>
      expect(fixture.history).toHaveBeenCalledWith(B, expect.any(Object)),
    );
    await act(async () => {
      host.current().navigate(`/chat/${A}`);
    });
    expect(visibleMessages()).toContain(`history-${A}`);
    await act(async () => {
      gate.resolve();
    });
    expect(host.current().sessions.currentSessionId).toBe(A);
    expect(visibleMessages()).toContain(`history-${A}`);
    expect(visibleMessages()).not.toContain(`history-${B}`);
    await act(async () => {
      host.current().navigate(`/chat/${B}`);
    });
    await waitFor(() => expect(visibleMessages()).toContain(`history-${B}`));
    expect(visibleMessages()).not.toContain(`history-${A}`);
  });

  it("A SSE + pending host queue → repeated blank new allocates no session and clears real context", async () => {
    const host = mountHost(fixture);
    await startA(host);
    const queue = useMessageQueueStore.getState().queues[A];
    sessionApi.lastActiveChatId = A;
    sessionApi.preferredChatId = A;
    useAgentStore.getState().setLastChatId(AGENT, A);
    for (let count = 0; count < 3; count++) {
      await act(async () => {
        await host.current().newChat();
      });
      expect(host.current().path).toBe("/chat");
      expect(host.current().sessions.currentSessionId).toBeUndefined();
      expect(host.current().messages.getMessages()).toEqual([]);
      expect(host.current().input.getLoading()).toBe(false);
    }
    await act(async () => {
      await Promise.all([
        host.current().newChat(),
        host.current().newChat(),
        host.current().newChat(),
      ]);
    });
    expect(host.current().path).toBe("/chat");
    expect(host.current().sessions.currentSessionId).toBeUndefined();
    expect(fixture.create).not.toHaveBeenCalled();
    expect(fixture.streams[0].data.signal?.aborted).toBe(true);
    expect(sessionApi.lastActiveChatId).toBeNull();
    expect(sessionApi.preferredChatId).toBeNull();
    expect(useAgentStore.getState().getLastChatId(AGENT)).toBeUndefined();
    expect(useMessageQueueStore.getState().queues[A]).toEqual(queue);
  });

  it.each([false, true])(
    "A → blank → first send activates only after the adapter returns (delayed=%s)",
    async (commitBeforeReturn) => {
      const gate = commitBeforeReturn ? deferred() : undefined;
      if (gate) gates.push(gate);
      const host = mountHost(fixture, gate);
      await startA(host);
      const queue = useMessageQueueStore.getState().queues[A];
      await act(async () => {
        await host.current().newChat();
      });
      expect(fixture.create).not.toHaveBeenCalled();
      act(() => {
        pendingSubmissions.push(
          Promise.resolve(
            host.current().controller.handleSubmit({
              query: "First B message",
              fileList: [],
            }),
          ),
        );
      });
      await waitFor(() =>
        expect(fixture.trace).toContain("host-create-resolved"),
      );
      if (gate) {
        expect(host.current().path).toBe("/chat");
        expect(fixture.trace).not.toContain(`onSessionCreated:${B}`);
        expect(fixture.trace).not.toContain("adapter-create-return");
        expect(fixture.transport).toHaveBeenCalledTimes(1);
        await act(async () => {
          gate.resolve();
        });
      }
      await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(2));
      expect(fixture.trace.indexOf(`onSessionCreated:${B}`)).toBeGreaterThan(
        fixture.trace.indexOf("adapter-create-return"),
      );
      expect(fixture.create).toHaveBeenCalledTimes(1);
      expect(fixture.records.map((chat) => chat.id)).toEqual([A, B]);
      expect(host.current().path).toBe(`/chat/${B}`);
      expect(host.current().sessions.currentSessionId).toBe(B);
      expect(
        fixture.streams[1].data.chatSessionId ??
          fixture.streams[1].data.session_id,
      ).toBe(B);
      expect(JSON.stringify(fixture.streams[1].data.input)).toContain(
        "First B message",
      );
      expect(
        JSON.stringify(host.current().messages.getSessionMessages(B)),
      ).toContain("First B message");
      expect(useMessageQueueStore.getState().queues[A]).toEqual(queue);
      expect(useMessageQueueStore.getState().queues[B] ?? []).toEqual([]);
    },
  );

  it("[pinned beta characterization: observer disabled] A → blank → A idle history retains stale loading", async () => {
    const host = mountHost(fixture);
    await startA(host);
    const queue = useMessageQueueStore.getState().queues[A];
    await act(async () => {
      await host.current().newChat();
    });
    expect(host.current().input.getLoading()).toBe(false);
    await act(async () => {
      host.current().navigate(`/chat/${A}`);
    });
    await waitFor(() =>
      expect(host.loaded.filter((load) => load.id === A)).toHaveLength(2),
    );
    expect(host.loaded[host.loaded.length - 1]).toEqual({
      id: A,
      generating: false,
    });
    expect(fixture.streams[0].data.signal?.aborted).toBe(true);
    expect(fixture.transport).toHaveBeenCalledTimes(1);
    expect(useMessageQueueStore.getState().queues[A]).toEqual(queue);
    expect(host.current().controller.inputQueueEnabled).toBe(false);
    await waitFor(() => {
      expect(
        host.current().input.getLoading(),
        "Pinned beta keeps stale loading after idle history; if fixed upstream, review the host workaround",
      ).toBe(true);
      expect(host.current().input.loading).toBe(true);
    });
  });

  it("adapter idle observer clears the real SDK session loading before publishing readiness", async () => {
    const host = mountHost(fixture, undefined, true);
    await startA(host);
    await act(async () => {
      await host.current().newChat();
    });
    host.readySnapshots.length = 0;
    await act(async () => {
      host.current().navigate(`/chat/${A}`);
    });
    await waitFor(() =>
      expect(host.loaded.filter((load) => load.id === A)).toHaveLength(2),
    );
    expect(host.observerCalls[host.observerCalls.length - 1]).toEqual({
      id: A,
      generating: false,
      ready: false,
    });
    expect(host.adapter.isReady(A)).toBe(true);
    expect(host.readySnapshots.length).toBeGreaterThan(0);
    expect(
      host.readySnapshots.every(
        (snapshot) => snapshot.sessionLoading === false,
      ),
    ).toBe(true);
    // The SDK's active getLoading() is backed by ahooks useGetState: it can
    // retain the pre-commit value here. The per-session cache is synchronous;
    // React must subsequently publish false to the public visible state.
    await waitFor(() => expect(host.current().input.loading).toBe(false));
    expect(host.current().input.getSessionLoading?.(A)).toBe(false);
    expect(useMessageQueueStore.getState().queues[A][0].status).toBe("pending");
    host.unsubscribe();
  });

  it("adapter observer preserves loading for running history and the SDK reconnects A", async () => {
    const host = mountHost(fixture, undefined, true);
    await startA(host);
    await act(async () => {
      await host.current().newChat();
    });
    fixture.history.mockResolvedValue({ status: "running", messages: [] });
    // Real host refresh invalidates the old idle cache before restoring A.
    await act(async () => {
      await sessionApi.refreshSession(A);
    });
    await act(async () => {
      host.current().navigate(`/chat/${A}`);
    });
    await waitFor(() =>
      expect(host.loaded[host.loaded.length - 1]).toEqual({
        id: A,
        generating: true,
      }),
    );
    expect(host.observerCalls[host.observerCalls.length - 1]).toEqual({
      id: A,
      generating: true,
      ready: false,
    });
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(2));
    expect(host.current().input.getLoading()).toBe(true);
    expect(host.current().input.getSessionLoading?.(A)).toBe(true);
    expect(fixture.streams[1].data.signal?.aborted).toBe(false);
    host.unsubscribe();
  });

  it("observing idle A clears only A while B's real SDK SSE remains loading", async () => {
    const host = mountHost(fixture, undefined, true);
    await startA(host);
    await act(async () => {
      await host.current().newChat();
    });
    act(() => {
      pendingSubmissions.push(
        Promise.resolve(
          host
            .current()
            .controller.handleSubmit({ query: "B streaming", fileList: [] }),
        ),
      );
    });
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(2));
    expect(host.current().sessions.currentSessionId).toBe(B);
    await act(async () => {
      await host.adapter.api.getSession(A);
    });
    expect(host.current().input.getSessionLoading?.(A)).toBe(false);
    expect(host.current().input.getSessionLoading?.(B)).toBe(true);
    expect(host.current().input.getLoading()).toBe(true);
    expect(fixture.streams[1].data.signal?.aborted).toBe(false);
    host.unsubscribe();
  });

  it("two first-send controller submissions before create returns must not persist a duplicate empty chat", async () => {
    const gate = deferred();
    gates.push(gate);
    const host = mountHost(fixture, gate, true);
    await startA(host);
    await act(async () => {
      await host.current().newChat();
    });
    act(() => {
      for (let click = 0; click < 2; click++) {
        const submission = Promise.resolve(
          host.current().controller.handleSubmit({
            query: "First B message",
            fileList: [],
          }),
        );
        // Record rejection without creating an unhandled rejection. SDK may
        // invalidate the older concurrent submit; that must not leave its Chat.
        pendingSubmissions.push(
          submission.catch((error: unknown) => {
            fixture.trace.push(`submit-rejected:${String(error)}`);
          }),
        );
      }
    });
    await waitFor(() =>
      expect(fixture.trace).toContain("host-create-resolved"),
    );
    await act(async () => {
      gate.resolve();
    });
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(2));
    expect(fixture.create, JSON.stringify(fixture.trace)).toHaveBeenCalledTimes(
      1,
    );
    expect(fixture.records.map((chat) => chat.id)).toEqual([A, B]);
    expect(
      fixture.trace.filter((event) => event === `onSessionCreated:${B}`),
    ).toHaveLength(1);
    expect(
      JSON.stringify(host.current().messages.getSessionMessages(B)),
    ).toContain("First B message");
    expect(useMessageQueueStore.getState().queues[A][0].status).toBe("pending");
  });
});

describe("composer cleanup on direct submission", () => {
  it.each([false, true])(
    "clears a selected slash command and its prefix (first send=%s)",
    async (firstSend) => {
      const host = mountHost(fixture, undefined, true, false, firstSend, {
        suggestions: [{ value: "compact", label: "/compact" }],
      });
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      if (firstSend) await act(() => host.current().newChat());
      else fixture.records.push(record(B));

      const input = screen.getByRole("textbox");
      fireEvent.input(input, { target: { value: "/co" } });
      fireEvent.click(await screen.findByText("/compact"));
      expect(input).toHaveValue("/compact ");
      const draftKey = getDraftStorageKey(AGENT, firstSend ? undefined : A);
      expect(localStorage.getItem(draftKey)).toContain("/compact ");
      fireEvent.click(
        document.querySelector('button[class*="-sender-actions-btn"]')!,
      );
      await waitFor(() => expect(fixture.streams).toHaveLength(1));
      expect(JSON.stringify(fixture.streams[0].data.input)).toContain(
        "/compact",
      );
      expect(input).toHaveValue("");
      const sentId = firstSend ? B : A;
      expect(
        localStorage.getItem(getDraftStorageKey(AGENT, sentId)),
      ).toBeNull();

      const otherId = firstSend ? A : B;
      await act(() => host.current().navigate(`/chat/${otherId}`));
      await waitFor(() => expect(host.adapter.isReady(otherId)).toBe(true));
      await act(() => host.current().navigate(`/chat/${sentId}`));
      await waitFor(() => expect(host.adapter.isReady(sentId)).toBe(true));
      expect(screen.getByRole("textbox")).toHaveValue("");
    },
  );

  it.each([
    { edits: ["你好 ", "你好"], expected: "你好" },
    { edits: ["你好 "], expected: "你好 " },
    { edits: ["下一条"], expected: "下一条" },
    { edits: ["", "你好"], expected: "你好" },
  ])("handles edits $edits during a slow send", async ({ edits, expected }) => {
    const response = deferred();
    gates.push(response);
    const transport = fixture.transport.getMockImplementation()!;
    fixture.transport.mockImplementationOnce(async (data) => {
      await response.promise;
      return transport(data);
    });
    const host = mountHost(fixture, undefined, true, false, false, {});
    await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
    const input = screen.getByRole("textbox");
    const key = getDraftStorageKey(AGENT, A);
    fireEvent.input(input, { target: { value: "你好" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
    expect(input).toHaveValue("");
    expect(localStorage.getItem(key)).toContain("你好");
    for (const value of edits) fireEvent.input(input, { target: { value } });
    expect(localStorage.getItem(key)).toContain(edits[edits.length - 1]);
    await act(async () => response.resolve());
    await waitFor(() => expect(fixture.streams).toHaveLength(1));
    expect(input).toHaveValue(expected);
    if (expected) expect(localStorage.getItem(key)).toContain(expected);
    else expect(localStorage.getItem(key)).toBeNull();
    expect(fixture.transport).toHaveBeenCalledOnce();
  });

  it.each([false, true])(
    "keeps edits while checking admission (proceed=%s)",
    async (proceed) => {
      const gate = deferred();
      gates.push(gate);
      const beforeSubmit = vi.fn(async () => {
        await gate.promise;
        return proceed;
      });
      const host = mountHost(fixture, undefined, true, false, false, {
        beforeSubmit,
      });
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      const input = screen.getByRole("textbox");
      fireEvent.input(input, { target: { value: "original" } });
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(beforeSubmit).toHaveBeenCalledOnce());
      expect(input).toHaveValue("");
      if (proceed) fireEvent.input(input, { target: { value: "next" } });
      await act(async () => gate.resolve());
      if (proceed) {
        await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
        expect(
          JSON.stringify(fixture.transport.mock.calls[0][0].input),
        ).toContain("original");
      } else {
        expect(fixture.transport).not.toHaveBeenCalled();
      }
      const expected = proceed ? "next" : "original";
      expect(input).toHaveValue(expected);
      expect(localStorage.getItem(getDraftStorageKey(AGENT, A))).toContain(
        expected,
      );
    },
  );

  it.each([true, false])(
    "restores an interrupted status check only in its session (return first=%s)",
    async (returnFirst) => {
      fixture.records.push(record(B));
      const gate = deferred();
      gates.push(gate);
      const host = mountHost(fixture, undefined, true, false, false, {
        beforeSubmit: async () => {
          await gate.promise;
          return false;
        },
      });
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      const input = screen.getByRole("textbox");
      fireEvent.input(input, { target: { value: "session A" } });
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      expect(input).toHaveValue("");
      await act(() => host.current().navigate(`/chat/${B}`));
      await waitFor(() => expect(host.adapter.isReady(B)).toBe(true));
      fireEvent.input(input, { target: { value: "session B" } });
      if (!returnFirst) await act(async () => gate.resolve());
      expect(input).toHaveValue("session B");
      await act(() => host.current().navigate(`/chat/${A}`));
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      if (returnFirst) {
        expect(input).toHaveValue("");
        await act(async () => gate.resolve());
      }
      await waitFor(() => expect(input).toHaveValue("session A"));
      expect(localStorage.getItem(getDraftStorageKey(AGENT, B))).toContain(
        "session B",
      );
      expect(fixture.transport).not.toHaveBeenCalled();
    },
  );

  it("restores the raw draft when creation fails before any bubble exists", async () => {
    const host = mountHost(fixture, undefined, true, false, true, {});
    await waitFor(() => expect(host.loaded.length).toBeGreaterThan(0));
    await act(() => host.current().newChat());
    fixture.create.mockRejectedValueOnce(new Error("offline"));
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "  preserve spaces  " } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    expect(input).toHaveValue("");
    await waitFor(() => expect(fixture.create).toHaveBeenCalledOnce());
    await waitFor(() => expect(input).toHaveValue("  preserve spaces  "));
    expect(fixture.transport).not.toHaveBeenCalled();
  });

  it("does not revive an accepted draft after cancellation", async () => {
    const host = mountHost(fixture, undefined, true, false, false, {});
    await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "sent" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    await waitFor(() => expect(fixture.streams).toHaveLength(1));
    await waitFor(() =>
      expect(localStorage.getItem(getDraftStorageKey(AGENT, A))).toBeNull(),
    );
    await act(async () => {
      await host.current().controller.handleCancel();
    });
    expect(input).toHaveValue("");
    expect(fixture.stop).toHaveBeenCalledOnce();
    expect(localStorage.getItem(getDraftStorageKey(AGENT, A))).toBeNull();
  });

  it.each(["away", "returned", "retyped"])(
    "cleans only the submitted draft after navigation (%s)",
    async (mode) => {
      const response = deferred();
      gates.push(response);
      fixture.records.push(record(B));
      const transport = fixture.transport.getMockImplementation()!;
      fixture.transport.mockImplementationOnce(async (data) => {
        await response.promise;
        return transport(data);
      });
      const host = mountHost(fixture, undefined, true, false, false, {});
      await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
      const input = screen.getByRole("textbox");
      fireEvent.input(input, { target: { value: "same text" } });
      fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
      await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
      if (mode === "retyped") {
        fireEvent.input(input, { target: { value: "" } });
        fireEvent.input(input, { target: { value: "same text" } });
      }
      const open = async (chat: string) => {
        await act(() => host.current().navigate(`/chat/${chat}`));
        await waitFor(() => expect(host.adapter.isReady(chat)).toBe(true));
      };
      await open(B);
      fireEvent.input(input, { target: { value: "same text" } });
      if (mode === "returned") await open(A);
      await act(async () => response.resolve());
      await waitFor(() => expect(fixture.streams).toHaveLength(1));
      expect(localStorage.getItem(getDraftStorageKey(AGENT, B))).toContain(
        "same text",
      );
      if (mode !== "returned") {
        expect(input).toHaveValue("same text");
        await open(A);
      }
      const saved = localStorage.getItem(getDraftStorageKey(AGENT, A));
      if (mode === "retyped") expect(saved).toContain("same text");
      else expect(saved).toBeNull();
      expect(screen.getByRole("textbox")).toHaveValue(
        mode === "retyped" ? "same text" : "",
      );
    },
  );

  it("deduplicates restored text and preserves another tab's newer draft", async () => {
    const gate = deferred();
    gates.push(gate);
    const beforeSubmit = vi.fn(async () => {
      await gate.promise;
      return true;
    });
    const host = mountHost(fixture, undefined, true, false, false, {
      beforeSubmit,
    });
    await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "this tab" } });
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    await waitFor(() => expect(beforeSubmit).toHaveBeenCalledOnce());
    expect(input).toHaveValue("");
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    expect(beforeSubmit).toHaveBeenCalledOnce();
    const key = getDraftStorageKey(AGENT, A);
    const otherDraft = JSON.stringify({
      value: "other tab",
      selectionStart: 9,
      selectionEnd: 9,
    });
    localStorage.setItem(key, otherDraft);
    await act(async () => gate.resolve());
    await waitFor(() => expect(input).toHaveValue(""));
    expect(localStorage.getItem(key)).toBe(otherDraft);
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
  });
});

describe("late first-send creation with the published SDK", () => {
  it("shows and sends one first message across rapid clicks and session creation", async () => {
    const gate = deferred();
    const response = deferred();
    gates.push(gate, response);
    const transport = fixture.transport.getMockImplementation()!;
    fixture.transport.mockImplementationOnce(async (data) => {
      await response.promise;
      return transport(data);
    });
    const beforeSubmit = vi.fn().mockResolvedValue(true);
    const host = mountHost(fixture, gate, true, false, true, { beforeSubmit });
    await waitFor(() => expect(host.loaded.length).toBeGreaterThan(0));
    await act(() => host.current().newChat());
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "First message" } });
    const send = document.querySelector<HTMLButtonElement>(
      'button[class*="-sender-actions-btn"]',
    )!;
    expect(send).toBeEnabled();
    await act(async () => {
      fireEvent.click(send);
      fireEvent.click(send);
      fireEvent.click(send);
    });
    await waitFor(() => expect(fixture.create).toHaveBeenCalledOnce());
    expect(input).toHaveValue("");
    await act(async () => gate.resolve());
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
    expect(host.current().path).toBe(`/chat/${B}`);
    expect(input).toHaveValue("");
    const sendAfterCreation = document.querySelector<HTMLButtonElement>(
      'button[class*="-sender-actions-btn"]',
    )!;
    expect(sendAfterCreation.className).toContain("-loading-button");
    // Empty input is now Stop. A repeated Enter cannot submit the old draft.
    fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
    expect(localStorage.getItem(getDraftStorageKey(AGENT, B))).toContain(
      "First message",
    );
    expect(beforeSubmit).toHaveBeenCalledOnce();
    await act(async () => response.resolve());
    await waitFor(() => expect(input).toHaveValue(""));
    expect(localStorage.getItem(getDraftStorageKey(AGENT, B))).toBeNull();
    expect(fixture.transport).toHaveBeenCalledOnce();
    expect(
      host
        .current()
        .messages.getSessionMessages(B)
        .filter((m) => m.role === "user"),
    ).toHaveLength(1);
    expect(
      fixture.trace.filter((event) => event === "composer-submit"),
    ).toHaveLength(1);
  });

  it("submits an identical draft after switching to another conversation", async () => {
    const gate = deferred();
    gates.push(gate);
    fixture.records.push(record(B));
    const beforeSubmit = vi.fn(async (sessionId?: string) => {
      if (sessionId !== A) return true;
      await gate.promise;
      return false;
    });
    const host = mountHost(fixture, undefined, true, false, false, {
      beforeSubmit,
    });
    await waitFor(() => expect(host.adapter.isReady(A)).toBe(true));

    const text = "Identical drafts";
    localStorage.setItem(
      getDraftStorageKey(AGENT, B),
      JSON.stringify({
        value: text,
        selectionStart: text.length,
        selectionEnd: text.length,
      }),
    );
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: text } });
    const clickSend = () =>
      fireEvent.click(
        document.querySelector('button[class*="-sender-actions-btn"]')!,
      );
    await act(async () => clickSend());
    expect(beforeSubmit.mock.calls).toEqual([[A]]);

    await act(() => host.current().navigate(`/chat/${B}`));
    await waitFor(() => expect(host.adapter.isReady(B)).toBe(true));
    expect(screen.getByRole("textbox")).toBe(input);
    expect(input).toHaveValue(text);
    await act(async () => clickSend());

    expect(beforeSubmit.mock.calls).toEqual([[A], [B]]);
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
    expect(fixture.transport.mock.calls[0][0].session_id).toBe(B);
  });

  it("restores a failed send and allows a manual retry", async () => {
    const host = mountHost(fixture, undefined, true, false, true, {});
    await waitFor(() => expect(host.loaded.length).toBeGreaterThan(0));
    await act(() => host.current().newChat());
    fixture.transport.mockImplementationOnce(async () => {
      throw new Error("Temporary network failure");
    });
    const input = screen.getByRole("textbox");
    fireEvent.input(input, { target: { value: "Retry this message" } });
    const send = document.querySelector<HTMLButtonElement>(
      'button[class*="-sender-actions-btn"]',
    )!;

    await act(async () => fireEvent.click(send));
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledOnce());
    await waitFor(() => expect(host.current().input.getLoading()).toBe(false));
    await waitFor(() => expect(input).toHaveValue("Retry this message"));
    expect(localStorage.getItem(getDraftStorageKey(AGENT, B))).toContain(
      "Retry this message",
    );
    await act(async () =>
      fireEvent.click(
        document.querySelector('button[class*="-sender-actions-btn"]')!,
      ),
    );
    await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(2));
    expect(
      fixture.trace.filter((event) => event === "composer-submit"),
    ).toHaveLength(2);
    expect(JSON.stringify(fixture.transport.mock.calls[1][0].input)).toContain(
      "Retry this message",
    );
  });

  it.each([false, true])(
    "does not steal selection after switching away (return to blank=%s)",
    async (backToBlank) => {
      const gate = deferred();
      gates.push(gate);
      fixture.create.mockImplementationOnce(async (draft) => {
        await gate.promise;
        const chat = { ...record(B), ...draft };
        fixture.records.push(chat);
        return chat;
      });
      const host = mountHost(fixture);
      await waitFor(() => expect(host.loaded.length).toBeGreaterThan(0));
      await act(async () => {
        await host.current().newChat();
      });
      let rejection: unknown;
      act(() => {
        pendingSubmissions.push(
          Promise.resolve(
            host
              .current()
              .controller.handleSubmit({ query: "late first", fileList: [] }),
          ).catch((error) => {
            rejection = error;
          }),
        );
      });
      await waitFor(() => expect(fixture.create).toHaveBeenCalledOnce());
      await act(async () => {
        host.current().navigate(`/chat/${A}`);
      });
      if (backToBlank)
        await act(async () => {
          await host.current().newChat();
        });
      await act(async () => {
        gate.resolve();
      });
      await waitFor(() =>
        expect(rejection).toMatchObject({ name: "AbortError" }),
      );
      expect(host.current().path).toBe(backToBlank ? "/chat" : `/chat/${A}`);
      expect(host.current().sessions.currentSessionId).toBe(
        backToBlank ? undefined : A,
      );
      expect(fixture.trace).not.toContain(`onSessionCreated:${B}`);
      expect(fixture.transport).not.toHaveBeenCalled();
    },
  );
});

describe("published SDK cancellation with CoPaw adapter", () => {
  it.each(["ui", "public"] as const)(
    "%s cancellation consumes a late SSE terminal after Stop HTTP success",
    async (mode) => {
      const host = mountHost(fixture);
      await waitFor(() =>
        expect(host.loaded).toContainEqual({ id: A, generating: false }),
      );
      const handle = await act(async () =>
        host.current().dispatch("handleExecute", {
          data: { query: "cancel me", fileList: [] },
          options: { sessionId: A },
        }),
      );
      await act(async () => {
        await handle.accepted;
      });
      let settled = false;
      const completion = handle.completion.then((result) => {
        settled = true;
        return result;
      });
      let cancellation: ReturnType<typeof handle.cancel> | undefined;
      act(() => {
        if (mode === "ui") host.current().controller.handleCancel();
        else cancellation = handle.cancel();
      });
      await waitFor(() => expect(fixture.stop).toHaveBeenCalledWith(A));
      expect(fixture.streams[0].data.signal?.aborted).toBe(false);
      expect(settled).toBe(false);
      await act(async () => {
        fixture.streams[0].emit({
          object: "response",
          id: "server-cancel-terminal",
          status: "canceled",
          created_at: 1,
          output: [],
        });
        expect((await completion).status).toBe("canceled");
        if (cancellation)
          expect((await cancellation).locallyCanceled).toBe(false);
      });
      expect(
        JSON.stringify(host.current().messages.getSessionMessages(A)),
      ).toContain("server-cancel-terminal");
      expect(host.current().input.getSessionLoading?.(A)).toBe(false);
    },
  );
});

it("leaves previous SDK queue entries untouched while sending attachments", async () => {
  const stored = JSON.stringify(
    enqueueInputQueueState(
      createEmptyInputQueueState(),
      { query: "old queued input", fileList: [] },
      { ownerTabId: "old-tab" },
    ).state,
  );
  const keys = [
    getInputQueueStorageKey(A),
    getInputQueueStorageKey(`default::${A}`),
  ];
  keys.forEach((key) => localStorage.setItem(key, stored));
  const host = mountHost(fixture);
  await waitFor(() =>
    expect(host.loaded).toContainEqual({ id: A, generating: false }),
  );
  expect(host.current().controller.inputQueueEnabled).toBe(false);
  expect(host.current().controller.inputQueue).toEqual([]);
  await act(async () => {
    const result = await host
      .current()
      .controller.enqueueQueuedInput({ query: "forced enqueue", fileList: [] });
    expect(result).toMatchObject({ ok: false, reason: "session-not-ready" });
  });
  expect(fixture.transport).not.toHaveBeenCalled();
  act(() => {
    pendingSubmissions.push(
      Promise.resolve(
        host.current().controller.handleSubmit({
          query: "ordinary attachment",
          fileList: [
            {
              uid: "f1",
              name: "probe.txt",
              status: "done",
              response: { url: "/media/probe.txt" },
              type: "text/plain",
            },
          ],
        }),
      ),
    );
  });
  await waitFor(() => expect(fixture.transport).toHaveBeenCalledTimes(1));
  expect(JSON.stringify(fixture.streams[0].data.input)).toContain(
    "/media/probe.txt",
  );
  await act(async () => {
    const result = await host.current().controller.enqueueQueuedInput({
      query: "busy forced enqueue",
      fileList: [],
    });
    expect(result).toMatchObject({ ok: false, reason: "session-not-ready" });
    fixture.streams[0].close();
    await Promise.all(pendingSubmissions);
  });
  expect(host.current().controller.inputQueue).toEqual([]);
  expect(fixture.transport).toHaveBeenCalledTimes(1);
  keys.forEach((key) => expect(localStorage.getItem(key)).toBe(stored));
  act(() => host.current().navigate(`/chat/${B}`));
  await waitFor(() => expect(host.current().path).toBe(`/chat/${B}`));
  expect(host.current().controller.inputQueue).toEqual([]);
  expect(fixture.transport).toHaveBeenCalledTimes(1);
  keys.forEach((key) => expect(localStorage.getItem(key)).toBe(stored));
  host.unsubscribe();
});

// R5 regression: real SDK publication and host rendering, not layout E2E.
// JSDOM has no layout: attach the production observer without fabricated rects.
it.each(["prefix", "snapshot", "delayed-prefix", "incomplete-prefix"] as const)(
  "requires resumed %s to retain the already visible answer",
  async (shape) => {
    const commits: Array<{ outputIds: string[]; body: string }> = [];
    const publications: string[][] = [];
    function ReplayView() {
      const messages = useContextSelector(
        ChatAnywhereMessagesContext,
        (state) => state.messages,
      );
      const root = useRef<HTMLDivElement>(null);
      useLayoutEffect(() => preserveReverseMessageViewport(root.current!), []);
      useLayoutEffect(() => {
        commits.push({
          outputIds: messages.flatMap((message) =>
            (message.cards ?? []).flatMap((card) =>
              (
                (card.data as { output?: Array<{ id: string }> }).output ?? []
              ).map((output) => output.id),
            ),
          ),
          body:
            root.current?.querySelector("[data-quote-response]")?.textContent ??
            "",
        });
      });
      return (
        <div ref={root}>
          <div className="chat-anywhere-message-list-bubble-scroll bubble-list-order-desc">
            {messages
              .filter((message) => message.role === "assistant")
              .map((message) => (
                <div key={message.id} id={message.id} data-role="assistant">
                  {message.cards?.map((card) => (
                    <HostResponseCard
                      key={card.code}
                      id={message.id}
                      data={card.data as never}
                    />
                  ))}
                </div>
              ))}
          </div>
        </div>
      );
    }
    const transport = fixture.transport.getMockImplementation()!;
    let requests = 0;
    fixture.transport.mockImplementation(async (data) => {
      const response = await transport(data);
      return ++requests === 1
        ? response
        : batchLiveChatDeltas(wrapReplayFastForward(response, "materialized"));
    });
    const host = mountHost(
      fixture,
      undefined,
      false,
      false,
      false,
      undefined,
      <ReplayView />,
      (chunk) => {
        // Read the previous event's committed SDK store before parsing the next
        // event. This does not wrap a setter, flush React or alter the payload.
        publications.push(
          host
            .current()
            .messages.getSessionMessages(A)
            .flatMap((message) =>
              (message.cards ?? []).flatMap((card) =>
                (
                  (card.data as { output?: Array<{ id: string }> }).output ?? []
                ).map((output) => output.id),
              ),
            ),
        );
        return JSON.parse(chunk);
      },
    );
    await waitFor(() =>
      expect(host.loaded).toContainEqual({ id: A, generating: false }),
    );
    const handle = await act(async () =>
      host.current().dispatch("handleExecute", {
        data: { query: "read while reconnecting", fileList: [] },
        options: { sessionId: A },
      }),
    );
    await act(async () => {
      await handle.accepted;
    });
    const reasoning = {
      object: "message",
      id: "reasoning-1",
      type: "reasoning",
      role: "assistant",
      status: "completed",
      content: [{ type: "text", text: "Reasoning already shown" }],
    };
    const answer = {
      object: "message",
      id: "answer-1",
      type: "message",
      role: "assistant",
      status: "in_progress",
      content: [{ type: "text", text: "Already visible answer" }],
    };
    const header = {
      object: "response",
      id: "same-run",
      status: "in_progress",
      created_at: 1,
    };
    act(() =>
      fixture.streams[0].emit({ ...header, output: [reasoning, answer] }),
    );
    await waitFor(() =>
      expect(screen.getByText("Already visible answer")).toBeInTheDocument(),
    );
    act(() => fixture.streams[0].close());
    await waitFor(() => expect(handle.getState()).toBe("disconnected"));
    commits.length = 0;
    publications.length = 0;
    await act(async () =>
      host.current().dispatch("handleResumeExecution", {
        sessionId: A,
        runId: handle.runId,
      }),
    );
    await waitFor(() => expect(fixture.streams).toHaveLength(2));
    const replayAnswer = {
      ...answer,
      content: [{ type: "text", text: "Already visible answer after replay" }],
    };
    if (shape === "delayed-prefix") vi.useFakeTimers();
    act(() => {
      const replay = fixture.streams[1];
      if (shape !== "snapshot") {
        // ReplayPrefix.__aiter__: empty header, ordinal messages, terminal header.
        replay.emit({ ...header, output: [] });
        replay.emit(reasoning);
        if (shape === "prefix") {
          replay.emit(replayAnswer);
          replay.emit({ ...header, output: [] });
        }
      } else replay.emit({ ...header, output: [reasoning, replayAnswer] });
      if (shape === "prefix" || shape === "snapshot")
        replay.emit({ type: "replay_end" });
    });
    if (shape === "incomplete-prefix") {
      act(() => fixture.streams[1].close());
      await waitFor(() => expect(handle.getState()).toBe("disconnected"));
      expect(screen.getByText("Already visible answer")).toBeInTheDocument();
      expect(
        commits.every((entry) => entry.body.includes("Already visible answer")),
      ).toBe(true);
      host.unsubscribe();
      return;
    }
    if (shape === "delayed-prefix") {
      // Cross the former idle-flush deadline without allowing a partial
      // replay to replace the answer. No wall-clock sleep or fake geometry.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(screen.getByText("Already visible answer")).toBeInTheDocument();
      vi.useRealTimers();
      act(() => {
        fixture.streams[1].emit(replayAnswer);
        fixture.streams[1].emit({ ...header, output: [] });
        fixture.streams[1].emit({ type: "replay_end" });
      });
    }
    await waitFor(() =>
      expect(
        screen.getByText("Already visible answer after replay"),
      ).toBeInTheDocument(),
    );
    await act(async () => {
      fixture.streams[1].emit({
        ...header,
        status: "completed",
        output: [reasoning, replayAnswer],
      });
      await handle.completion;
    });
    expect(
      screen.getByText("Already visible answer after replay"),
    ).toBeInTheDocument();
    host.unsubscribe();
    // Both SDK publication and committed host DOM must retain the answer.
    expect(
      commits
        .filter((entry) => entry.outputIds.length)
        .every((entry) => entry.body.includes("Already visible answer")),
    ).toBe(true);
    expect(
      publications
        .filter((ids) => ids.length)
        .every((ids) => ids.includes("answer-1")),
    ).toBe(true);
  },
);

it("aborts an incomplete materialized replay when switching sessions without publishing it", async () => {
  fixture.records.push(record(B));
  const transport = fixture.transport.getMockImplementation()!;
  let requests = 0;
  fixture.transport.mockImplementation(async (data) => {
    const response = await transport(data);
    return ++requests === 1
      ? response
      : batchLiveChatDeltas(
          wrapReplayFastForward(response, "materialized"),
          data.signal,
        );
  });
  const host = mountHost(fixture);
  await waitFor(() =>
    expect(host.loaded).toContainEqual({ id: A, generating: false }),
  );
  const handle = await act(async () =>
    host.current().dispatch("handleExecute", {
      data: { query: "A reading", fileList: [] },
      options: { sessionId: A },
    }),
  );
  await act(async () => {
    await handle.accepted;
  });
  const header = {
    object: "response",
    id: "same-run",
    status: "in_progress",
    created_at: 1,
  };
  act(() =>
    fixture.streams[0].emit({
      ...header,
      output: [
        {
          object: "message",
          id: "answer",
          type: "message",
          role: "assistant",
          content: [{ type: "text", text: "retained A answer" }],
        },
      ],
    }),
  );
  await waitFor(() =>
    expect(
      JSON.stringify(host.current().messages.getSessionMessages(A)),
    ).toContain("retained A answer"),
  );
  act(() => fixture.streams[0].close());
  await waitFor(() => expect(handle.getState()).toBe("disconnected"));
  await act(async () =>
    host
      .current()
      .dispatch("handleResumeExecution", { sessionId: A, runId: handle.runId }),
  );
  await waitFor(() => expect(fixture.streams).toHaveLength(2));
  act(() => {
    fixture.streams[1].emit({ ...header, output: [] });
    fixture.streams[1].emit({
      object: "message",
      id: "partial",
      type: "reasoning",
      role: "assistant",
      content: [{ type: "text", text: "uncommitted replay" }],
    });
    host.current().navigate(`/chat/${B}`);
  });
  await waitFor(() =>
    expect(fixture.streams[1].data.signal?.aborted).toBe(true),
  );
  await waitFor(() =>
    expect(host.loaded).toContainEqual({ id: B, generating: false }),
  );
  expect(host.current().sessions.currentSessionId).toBe(B);
  expect(host.current().messages.getSessionMessages(B)).toEqual([]);
  expect(
    JSON.stringify(host.current().messages.getSessionMessages(A)),
  ).toContain("retained A answer");
  expect(
    JSON.stringify(host.current().messages.getSessionMessages(A)),
  ).not.toContain("uncommitted replay");
  expect(() => fixture.streams[1].emit({ type: "replay_end" })).toThrow();
  host.unsubscribe();
});
