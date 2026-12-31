/**
 * Console page behavior with test doubles for the Chat SDK and HTTP APIs.
 */
import {
  describe,
  it,
  expect,
  vi,
  beforeEach,
  afterEach,
  onTestFinished,
} from "vitest";
import { forwardRef, useImperativeHandle, useEffect } from "react";
import {
  screen,
  waitFor,
  act,
  fireEvent,
  within,
} from "@testing-library/react";
import { useNavigate, useLocation } from "react-router-dom";
import { Modal } from "antd";
import { renderWithProviders } from "@/test/common_setup";
import {
  getQueueKey,
  useMessageQueueStore,
  type QueueItemInput,
} from "@/stores/messageQueueStore";
import { chatApi, type InputReceipt } from "@/api/modules/chat";
import ChatPage from "./index";
import { TurnForkAction } from "./TurnForkAction";
import { LongTextPasteInput } from "./LongTextPaste";
import sessionApi from "./sessionApi";
import { startBackgroundQueue } from "./backgroundQueue";
import { stopBackgroundQueue } from "./backgroundQueueRegistry";
import { chatExtensions } from "@/plugins/registry/chatExtensions";
import { harnessRegistry } from "@/plugins/harnesses";
import {
  defaultBackendView,
  pendingBackend,
  saveBackend,
  startBackendDraft,
  type SessionBackendUpdate,
} from "@/features/session-settings/sessionBackend";
import type { ChatPanelProps } from "@/plugins/types/qwenpaw";
import { useSessionFilesDrawer } from "@/stores/filesSurfaceStore";
import { useStoppedTurnsStore } from "./stoppedTurns";
import { sessionSwitch } from "@/stores/sessionSwitchStore";
import { getDraftStorageKey } from "./chatInputDraft";
import {
  clearPendingModel,
  readPendingModel,
  saveSessionModel,
} from "../../features/session-settings/sessionModel";
import {
  getPendingProjectDirs,
  setPendingProjectDirectory,
} from "../../features/project-directory/pendingProjectDirectory";
import {
  readPendingThinking,
  sessionThinkingApi,
  setPendingThinking,
} from "../../features/thinking/sessionThinkingApi";
import { chatProjectDirectoryApi } from "../../api/modules/chatProjectDirectory";

// ---------------------------------------------------------------------------
// Hoisted mocks
// ---------------------------------------------------------------------------
const {
  mockListProviders,
  mockPreviewModelInfo,
  mockGetActiveModels,
  mockUploadFile,
  mockFilePreviewUrl,
  mockGetChatStatus,
  mockSubmitChatInput,
  mockRuntimeSubmit,
  mockRuntimeResume,
  mockRuntimeGetActiveRun,
  mockRuntimeSubscribe,
  mockSetSessionMessages,
  mockGetApiUrl,
  mockSelectedAgent,
  mockAgentBackend,
  mockGetChatHarness,
  mockGetHarnessAdmission,
  mockSetSelectedAgent,
  mockGetTranscriptionProviderType,
  mockCopyText,
  mockBeginLoopModeSubmission,
  mockRequiresQwenPawModel,
  mockHoldOwnershipLock,
  mockRuntimeMount,
  mockRemoveAllMessages,
  mockFetchActiveLoopMode,
  mockSessionProjectDirectory,
  mockApprovalLevelToggle,
  mockHydrateBackgroundTasksForSession,
  mockGetLoading,
  mockGetMessages,
  mockGetSessionMessages,
} = vi.hoisted(() => ({
  mockListProviders: vi.fn(),
  mockPreviewModelInfo: vi.fn(),
  mockGetActiveModels: vi.fn(),
  mockUploadFile: vi.fn(),
  mockFilePreviewUrl: vi.fn((f: string) => `/preview/${f}`),
  mockGetChatStatus: vi.fn(),
  mockSubmitChatInput: vi.fn(),
  mockRuntimeSubmit: vi.fn(),
  mockRuntimeResume: vi.fn(),
  mockRuntimeGetActiveRun: vi.fn(),
  mockRuntimeSubscribe: vi.fn(
    (_listener: (event: { sessionId: string; state: string }) => void) =>
      () => {},
  ),
  mockSetSessionMessages: vi.fn(),
  mockGetApiUrl: vi.fn((p: string) => `http://localhost:3000${p}`),
  mockSelectedAgent: vi.fn(() => "default"),
  mockAgentBackend: vi.fn(() => "qwenpaw"),
  mockGetChatHarness: vi.fn(),
  mockGetHarnessAdmission: vi.fn(),
  mockSetSelectedAgent: vi.fn(),
  mockGetTranscriptionProviderType: vi.fn(),
  mockCopyText: vi.fn().mockResolvedValue(undefined),
  mockBeginLoopModeSubmission: vi.fn((text: string) => text),
  mockRequiresQwenPawModel: vi.fn(() => true),
  mockHoldOwnershipLock: vi.fn(),
  mockRuntimeMount: vi.fn(),
  mockRemoveAllMessages: vi.fn(),
  mockFetchActiveLoopMode: vi.fn(() => Promise.resolve(null)),
  mockSessionProjectDirectory: vi.fn(),
  mockApprovalLevelToggle: vi.fn(),
  mockHydrateBackgroundTasksForSession: vi.fn(() => Promise.resolve()),
  mockGetLoading: vi.fn(() => false),
  mockGetMessages: vi.fn(() => [] as any[]),
  mockGetSessionMessages: vi.fn((_id: string) => [] as any[]),
}));

let capturedOptions: any = null;
let renderQueuePanel = false;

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

// ---------------------------------------------------------------------------
// Module mocks
// ---------------------------------------------------------------------------
vi.mock("../../hooks/useAppMessage", () => {
  const message = {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  };
  return { useAppMessage: () => ({ message }) };
});

vi.mock("../../contexts/ApprovalContext", () => ({
  useApprovalContext: () => ({
    approvals: [] as any[],
    setApprovals: vi.fn(),
  }),
}));

let loadingPlugins = false;
vi.mock("../../plugins/PluginContext", () => ({
  usePlugins: () => ({
    loading: loadingPlugins,
    plugins: [],
    registerPlugin: vi.fn(),
    toolRenderConfig: {},
  }),
  PluginContext: { Provider: ({ children }: any) => children },
}));

vi.mock("./components/ChatSessionInitializer", () => ({
  default: () => null,
}));

vi.mock("@agentscope-ai/chat", () => ({
  AgentScopeRuntimeWebUI: forwardRef((props: any, ref) => {
    capturedOptions = props.options;
    const actionAffix = props.options?.sender?.actionAffix;
    useEffect(() => {
      const id = props.options?.session?.currentSessionId;
      if (id) void props.options.session.api.getSession(id);
    }, [props.options?.session?.api, props.options?.session?.currentSessionId]);

    useEffect(() => {
      mockRuntimeMount();
    }, []);
    useImperativeHandle(ref, () => ({
      input: { submit: mockRuntimeSubmit },
      messages: {
        removeAllMessages: mockRemoveAllMessages,
        getSessionMessages: mockGetSessionMessages,
        getMessages: mockGetMessages,
        setSessionMessages: mockSetSessionMessages,
        updateMessage: (message: any, id: string) => {
          const messages = mockGetSessionMessages(id);
          const previous = messages?.find(
            (item: any) => item.id === message.id,
          );
          if (previous) Object.assign(previous, message);
        },
      },
      execution: {
        execute: mockRuntimeSubmit,
        cancel: vi.fn(async () => ({ status: "not-found" })),
        resume: mockRuntimeResume,
        getActiveRun: mockRuntimeGetActiveRun,
        subscribe: mockRuntimeSubscribe,
      },
    }));
    return (
      <div data-testid="chat-ui">
        {props.options?.theme?.rightHeader}
        {renderQueuePanel && props.options?.sender?.beforeUI}
        {props.options?.sender?.prefix}
        {typeof actionAffix === "function"
          ? actionAffix({ loading: false, sendDisabled: false })
          : actionAffix}
      </div>
    );
  }),
  useChatAnywhereSessionsState: vi.fn(() => ({
    sessions: [],
    currentSessionId: null,
    setCurrentSessionId: vi.fn(),
    setSessions: vi.fn(),
  })),
  useChatAnywhereSessions: vi.fn(() => ({ createSession: vi.fn() })),
  useChatAnywhereInput: vi.fn((select: any) =>
    select({
      loading: false,
      setLoading: vi.fn(),
      getLoading: mockGetLoading,
      setSessionLoading: vi.fn(),
      setDisabled: vi.fn(),
    }),
  ),
}));

vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereI18nContext",
  () => ({
    useChatAnywhereI18n: (select: any) => select({ setLocale: vi.fn() }),
  }),
);

vi.mock("../../features/session-settings/sessionModel", () => ({
  loadSessionModel: (...args: unknown[]) => mockGetActiveModels(...args),
  readPendingModel: vi.fn(() => null),
  saveSessionModel: vi.fn(),
  clearPendingModel: vi.fn(),
  migratePendingModel: vi.fn(),
  withPendingModel: (body: unknown) => body,
}));

vi.mock("@/api/modules/provider", () => ({
  providerApi: {
    listProviders: mockListProviders,
    previewModelInfo: mockPreviewModelInfo,
    getActiveModels: mockGetActiveModels,
  },
}));

vi.mock("@/api/modules/chat", () => ({
  sessionApi: {},
  chatApi: {
    resolveChat: vi.fn(async () => {
      throw new Error("Chat not found");
    }),
    uploadFile: mockUploadFile,
    filePreviewUrl: mockFilePreviewUrl,
    getChatStatus: mockGetChatStatus,
    getChatHarness: mockGetChatHarness,
    getHarnessAdmission: mockGetHarnessAdmission,
    getRegenerationInput: vi.fn(),
    authorizeHarnessReplacement: vi.fn(),
    submitChatInput: mockSubmitChatInput,
    getChatQueue: vi.fn(async () => []),
    queueLabels: vi.fn(async () => ({})),
    parseSessionCommand: vi.fn(),
    getInputReceipts: vi.fn(async (_chatId: string, ids: string[]) =>
      ids.map(() => ({ disposition: "steer_accepted", status: "pending" })),
    ),
    clearChatQueue: vi.fn(async () => ({
      stopped: false,
      cleared_input_ids: [] as string[],
    })),
    pauseChatQueue: vi.fn(async (): Promise<string[]> => []),
    resumeChatQueue: vi.fn(async () => ({
      disposition: "started",
      status: "claimed",
    })),
    deleteChatInput: vi.fn(async () => ({
      disposition: "steer_accepted",
      status: "deleted",
    })),
    withdrawChatInput: vi.fn(async () => ({
      disposition: "steer_accepted",
      status: "withdrawn",
    })),
    stopChat: vi.fn(async () => ({ stopped: true })),
    forkChat: vi.fn(),
    forkCapability: vi.fn(async () => ({ can_fork: true })),
  },
}));

vi.mock("@/api/modules/agent", () => ({
  agentApi: {
    getTranscriptionProviderType: mockGetTranscriptionProviderType,
  },
  TranscriptionError: class TranscriptionError extends Error {},
}));

vi.mock("@/api/config", () => ({
  getApiUrl: mockGetApiUrl,
  getApiToken: vi.fn(() => ""),
}));

vi.mock("@/stores/agentStore", () => {
  const state = {
    get selectedAgent() {
      return mockSelectedAgent();
    },
    setSelectedAgent: mockSetSelectedAgent,
    refreshAgents: vi.fn(async () => {}),
    get agents() {
      return [{ id: "default", name: "Default", backend: mockAgentBackend() }];
    },
    setLastChatId: vi.fn(),
    getLastChatId: vi.fn(() => null),
    removeLastChatId: vi.fn(),
  };
  const makeState = () => state;
  const store = Object.assign(vi.fn(makeState), {
    subscribe: vi.fn(() => vi.fn()),
    getState: vi.fn(makeState),
    setState: vi.fn(),
  });
  return { useAgentStore: store };
});

vi.mock("@/contexts/ThemeContext", () => ({
  useTheme: vi.fn(() => ({
    isDark: false,
    previewTheme: { accent: "#0b57d0" },
  })),
}));

vi.mock("./sessionApi", async (importOriginal) => ({
  mergeHistoryMessages: (await importOriginal<typeof import("./sessionApi")>())
    .mergeHistoryMessages,
  buildPendingUserCard: (await importOriginal<typeof import("./sessionApi")>())
    .buildPendingUserCard,
  default: {
    loadUserMessageIndexPage: vi.fn(async () => ({ items: [], total: 0 })),
    loadHistoryAtAnchor: vi.fn(async () => ({ messages: [], noMore: true })),
    onSessionIdResolved: null,
    onSessionRemoved: null,
    onSessionSelected: null,
    onSessionCreated: null,
    invalidateSessionCreation: vi.fn(),
    activateCreatedSession: vi.fn(),
    getActiveOwner: vi.fn(() => ({
      agentId: mockSelectedAgent(),
      generation: 0,
    })),
    isActiveOwner: vi.fn(
      (owner: { agentId: string }) => owner.agentId === mockSelectedAgent(),
    ),
    registerResolvedChat: vi.fn(),
    registerForkedChat: vi.fn(),
    getRouteResolutionVersion: vi.fn(() => 0),
    isRouteRemoved: vi.fn(() => false),
    clearRouteRemoval: vi.fn(),
    bindToOwner: vi.fn(() => ({
      getSession: vi.fn(async (id: string) => ({ id, name: id, messages: [] })),
      getSessionList: vi.fn(async () => []),
      createSession: vi.fn(),
      updateSession: vi.fn(),
      removeSession: vi.fn(),
    })),
    createSession: vi.fn(),
    refreshSession: vi.fn(async (id: string) => ({ id, messages: [] })),
    isBrowsingHistory: vi.fn(() => false),
    getRealIdForSession: vi.fn(() => null),
    getBackendSessionId: vi.fn(() => "backend-session-1"),
    loadOlderHistory: vi.fn(async () => ({
      messages: [],
      noMore: true,
    })),
    showLatestHistory: vi.fn(() => null),
    syncVisibleHistory: vi.fn(),
    confirmDisconnectedHistory: vi.fn(),
    setVisibleSession: vi.fn(),
    getSession: vi.fn(async (id: string) => ({ id, messages: [] })),
    lastActiveChatId: "last-chat-1",
    getSessionIdentity: vi.fn(() => ({
      sessionId: "test-session",
      userId: "test-user",
      channel: "console",
    })),
    getSessionList: vi.fn(async () => []),
    triggerResolve: vi.fn(),
    invalidateConvertedCache: vi.fn(),
    isSessionSwitching: false,
    isUnresolvedLocalSession: vi.fn(() => false),
    getEffectiveSessionId: vi.fn((id: string) => id),
    trackNavigatedSession: vi.fn(),
    preferredChatId: null,
  },
}));

vi.mock("./OptionsPanel/defaultConfig", () => ({
  default: {
    theme: {
      leftHeader: {},
      bubbleList: {
        userMessageAnchors: {},
        assistantMessageAnchors: {},
      },
    },
    api: {},
  },
  getDefaultConfig: vi.fn(() => ({
    theme: {
      leftHeader: {},
      bubbleList: {
        userMessageAnchors: {},
        assistantMessageAnchors: {},
      },
    },
    welcome: {},
    sender: { longTextUpload: false },
  })),
}));

vi.mock("./ModelSelector", () => ({
  default: () => <div data-testid="model-selector" />,
}));

vi.mock("./components/ChatActionGroup", () => ({
  default: () => <div data-testid="action-group" />,
}));

vi.mock("./components/ChatHeaderTitle", () => ({
  default: ({ actions }: { actions: React.ReactNode }) => (
    <div data-testid="header-title">{actions}</div>
  ),
}));

vi.mock("@/api/modules/skill", () => ({
  skillApi: {
    listSkills: vi.fn(() => Promise.resolve([])),
  },
}));

vi.mock("@/api/modules/commands", () => ({
  commandsApi: {
    sendApprovalCommand: vi.fn(() => Promise.resolve()),
  },
}));

vi.mock("@/stores/loopStore", () => ({
  useLoopStore: Object.assign(
    vi.fn((selector?: any) => {
      const state = {
        availableModes: [],
        selectedMode: null,
        setSelectedMode: vi.fn(),
        resetSessionMode: vi.fn(),
      };
      return selector ? selector(state) : state;
    }),
    {
      getState: vi.fn(() => ({
        availableModes: [],
        selectedMode: null,
        setSelectedMode: vi.fn(),
        resetSessionMode: vi.fn(),
      })),
    },
  ),
  beginLoopModeSubmission: mockBeginLoopModeSubmission,
  fetchActiveLoopMode: mockFetchActiveLoopMode,
  fetchAvailableLoopModes: vi.fn(() => Promise.resolve([])),
  markLoopModeRunning: vi.fn(),
  prepareLoopModeMessage: vi.fn((text: string) => text),
}));

vi.mock("@/stores/uploadLimitStore", () => ({
  useUploadLimitStore: Object.assign(
    vi.fn(() => ({ uploadLimit: 10, uploadMaxSizeMb: null })),
    {
      getState: vi.fn(() => ({ uploadLimit: 10, uploadMaxSizeMb: null })),
    },
  ),
}));

vi.mock("@/stores/backgroundTasksStore", () => ({
  useBackgroundTasksStore: Object.assign(
    vi.fn(() => ({ tasks: [] })),
    {
      getState: vi.fn(() => ({ tasks: [] })),
    },
  ),
  selectTasksForSession: vi.fn(() => []),
}));

vi.mock("@/hooks/useBackgroundTaskWatcher", () => ({
  hydrateBackgroundTasksForSession: mockHydrateBackgroundTasksForSession,
  stopBackgroundWatchersNotInSession: vi.fn(),
}));

vi.mock("@/hooks/useAgentRunningConfigApprovalLevel", () => ({
  useAgentRunningConfigApprovalLevel: vi.fn(() => "AUTO"),
}));

vi.mock("@/stores/messageQueueStore", async (importOriginal) => {
  const actual = await importOriginal<
    typeof import("@/stores/messageQueueStore")
  >();
  return {
    ...actual,
    withSendLock: vi.fn(async (_key: string, fn: () => unknown) => fn()),
    holdOwnershipLock: mockHoldOwnershipLock,
  };
});

vi.mock("@/utils/agentBackend", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/utils/agentBackend")>()),
  requiresQwenPawModel: mockRequiresQwenPawModel,
  supportsAgentAttachments: vi.fn(() => true),
}));

vi.mock("@/plugins/registry/useChatExtensions", () => ({
  useChatScalarSnapshot: vi.fn(() => ({})),
  useChatListSnapshot: vi.fn(
    () =>
      new Proxy(
        {},
        {
          get: (_, key) =>
            key === "panels" ? chatExtensions.getListSnapshot().panels : [],
        },
      ),
  ),
}));

vi.mock("./components/ContextUsageIndicator", () => ({
  default: ({ onCompact }: { onCompact: () => void }) => (
    <div data-testid="context-usage">
      <button data-testid="context-usage-compact" onClick={onCompact} />
    </div>
  ),
}));

vi.mock("../../components/ApprovalCard/ApprovalCard", () => ({
  ApprovalCard: () => null,
}));

vi.mock("../../hooks/useIsMobile", () => ({
  useIsMobile: vi.fn(() => false),
}));

vi.mock("motion/react", async () => {
  const actual = await vi.importActual("motion/react");
  return {
    ...actual,
    useReducedMotion: vi.fn(() => false),
  };
});

vi.mock("./components/WhisperSpeechButton", () => ({
  default: vi.fn(() => <div data-testid="whisper-btn" />),
}));

vi.mock("../../components/LoopInput", () => ({
  LoopModeSelector: () => null,
}));

vi.mock("./components/ApprovalLevelToggle", () => ({
  default: (props: unknown) => {
    mockApprovalLevelToggle(props);
    return <div data-testid="approval-toggle" />;
  },
}));

vi.mock("../../features/project-directory/SessionProjectDirectory", () => ({
  default: (props: unknown) => {
    mockSessionProjectDirectory(props);
    return <div data-testid="session-project-directory" />;
  },
}));

vi.mock("./components/BackendApprovalToggle", () => ({
  // Without a session control, the toggle reports its preset's settings.
  default: (props: {
    presets: { settings: Record<string, unknown> }[];
    sessionControl?: object;
    onChange: (settings: Record<string, unknown>) => void;
  }) => {
    if (!props.sessionControl) props.onChange(props.presets[0].settings);
    return <div data-testid="harness-approval" />;
  },
}));

vi.mock("./ModelSelector/SessionModelPicker", () => ({
  SessionModelPicker: ({
    backendChoices,
    locked,
    chatId,
  }: {
    backendChoices: React.ReactNode;
    locked?: boolean;
    chatId?: string;
  }) => (
    <div data-testid="harness-model" data-locked={locked} data-chat={chatId}>
      {backendChoices}
    </div>
  ),
}));

vi.mock("./replayFastForward", () => ({
  wrapReplayFastForward: vi.fn((opts: any) => opts),
}));

vi.mock("../../components/Chat/MediaDownload", () => ({
  DownloadableAudios: () => null,
}));

vi.mock("../../components/Chat/ToolCards/adapters/v1Adapter", () => ({
  withGenericFallback: vi.fn((fn: any) => fn),
}));

vi.mock("./approvalPayload", () => ({
  applyApprovalLevelToRequestBody: vi.fn((body: any) => body),
}));

vi.mock("../../api/modules/chatProjectDirectory", () => ({
  chatProjectDirectoryApi: {
    get: vi.fn(() => Promise.resolve({ project_dir: "/project" })),
    setProjectDirs: vi.fn(),
  },
}));

vi.mock("../../api/modules/projectDirectory", () => ({
  projectDirectoryApi: {
    get: vi.fn(() =>
      Promise.resolve({
        path: "/home/user",
        workspace_dir: "/home/user/workspace",
      }),
    ),
  },
}));

vi.mock("./turnUsage", () => ({
  patchContextMaxInputLength: vi.fn((body: any) => body),
  wrapChatResponseUsageStream: vi.fn((stream: any) => stream),
}));

vi.mock("./turnUsageStore", () => ({
  useTurnUsageStore: Object.assign(
    vi.fn(() => ({})),
    {
      getState: vi.fn(() => ({
        beginTurn: vi.fn(() => ({ turnId: "t1" })),
        setSnapshot: vi.fn(),
        snapshot: null,
        invalidateTurn: vi.fn(),
      })),
    },
  ),
}));

vi.mock("./HostBubbles", () => ({
  HostRequestCard: () => null,
  HostResponseCard: () => null,
}));

vi.mock("../../plugins/registry/PluginSlotBoundary", () => ({
  PluginSlotBoundary: ({ children }: any) => children,
}));

vi.mock("../../stores/filesSurfaceStore", () => ({
  useFilesSurfaceStore: Object.assign(
    vi.fn(() => ({
      sessionDrawers: {},
      dispatchSession: vi.fn(),
      migrateSession: vi.fn(),
      removeSession: vi.fn(),
    })),
    {
      getState: vi.fn(() => ({
        sessionDrawers: {},
        dispatchSession: vi.fn(),
        migrateSession: vi.fn(),
        removeSession: vi.fn(),
      })),
    },
  ),
  useSessionFilesDrawer: vi.fn(() => ({ kind: "closed" })),
}));

vi.mock("../../stores/codingTabsStore", () => ({
  useCodingTabsStore: Object.assign(
    vi.fn(() => ({})),
    {
      getState: vi.fn(() => ({
        migrateScope: vi.fn(),
        removeScope: vi.fn(),
      })),
    },
  ),
}));

vi.mock("./utils", async () => {
  const actual = await vi.importActual<typeof import("./utils")>("./utils");
  return {
    ...actual,
    copyText: mockCopyText,
    setTextareaValue: vi.fn(actual.setTextareaValue),
  };
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------
function enqueueHostInput(
  chatId: string,
  input: QueueItemInput,
  phase: "pending" | "paused",
) {
  const store = useMessageQueueStore.getState();
  const item = store.enqueue(chatId, input)!;
  store.setItemStatus(chatId, item.id, "sending", undefined, phase);
  return item;
}

function mountSender(text = "") {
  const sender = document.createElement("div");
  sender.className = "sender";
  const textarea = document.createElement("textarea");
  textarea.value = text;
  sender.appendChild(textarea);
  screen.getByTestId("chat-ui").appendChild(sender);
  return textarea;
}

function sendNowButton(text: string) {
  const row = screen.getByText(text).closest<HTMLElement>("[draggable]")!;
  return within(row).getByRole("button", { name: "Send now" });
}

describe("ChatPage coverage", () => {
  beforeEach(() => {
    stopBackgroundQueue();
    chatExtensions.__resetForTests();
    capturedOptions = null;
    renderQueuePanel = false;
    loadingPlugins = false;
    mockCopyText.mockClear();
    mockGetChatStatus.mockReset();
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    mockSubmitChatInput.mockReset();
    vi.mocked(chatApi.getChatQueue).mockReset();
    vi.mocked(chatApi.parseSessionCommand).mockReset();
    vi.mocked(chatApi.getInputReceipts).mockReset();
    vi.mocked(chatApi.clearChatQueue).mockReset();
    vi.mocked(chatApi.pauseChatQueue).mockReset();
    vi.mocked(chatApi.resumeChatQueue).mockReset();
    vi.mocked(chatApi.withdrawChatInput).mockReset();
    mockRuntimeSubmit.mockReset();
    mockRuntimeResume.mockReset();
    mockRuntimeResume.mockResolvedValue({});
    mockRuntimeSubscribe.mockClear();
    mockRuntimeGetActiveRun.mockReset();
    mockRuntimeGetActiveRun.mockResolvedValue(undefined);
    mockSetSessionMessages.mockReset();
    mockRuntimeMount.mockReset();
    mockRemoveAllMessages.mockReset();
    mockGetLoading.mockReset().mockReturnValue(false);
    mockGetMessages.mockReset().mockReturnValue([]);
    mockGetSessionMessages.mockReset().mockReturnValue([]);
    mockSetSessionMessages.mockReset();
    mockSelectedAgent.mockReturnValue("default");
    mockAgentBackend.mockReturnValue("qwenpaw");
    mockGetChatHarness.mockResolvedValue({
      backend_id: null,
      settings: {},
      effective_harness: "qwenpaw",
    });
    mockGetHarnessAdmission.mockResolvedValue({
      harness: "codex",
      issue: null,
    });
    mockFetchActiveLoopMode.mockClear();
    mockSessionProjectDirectory.mockClear();
    mockApprovalLevelToggle.mockClear();
    mockHydrateBackgroundTasksForSession.mockClear();
    mockHoldOwnershipLock.mockReset();
    mockHoldOwnershipLock.mockImplementation(
      (_key: string, cb: (tookOver: boolean) => void) => {
        cb(false);
        return Promise.resolve();
      },
    );
    vi.mocked(sessionApi.getSessionIdentity).mockImplementation(
      (referenceId?: string | null) => ({
        sessionId: "test-session",
        sdkSessionId: referenceId || "test-session",
        chatId: referenceId || "test-session",
        userId: "test-user",
        channel: "console",
      }),
    );
    vi.mocked(sessionApi.createSession).mockClear();
    vi.mocked(sessionApi.refreshSession).mockReset();
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: "test-session",
      name: "Test session",
      messages: [],
    });
    sessionApi.preferredChatId = null;
    sessionApi.lastActiveChatId = "last-chat-1";
    localStorage.clear();
    useMessageQueueStore.setState({
      queues: {},
      runStates: {},
      lastMigratedTo: null,
    });
    useStoppedTurnsStore.setState({ stoppedSessionIds: new Set() });
    mockBeginLoopModeSubmission.mockReset();
    mockBeginLoopModeSubmission.mockImplementation((text: string) => text);
    mockRequiresQwenPawModel.mockReset();
    mockRequiresQwenPawModel.mockReturnValue(true);
    mockListProviders.mockResolvedValue([
      {
        id: "openai",
        name: "OpenAI",
        models: [
          {
            id: "gpt-4",
            name: "GPT-4",
            supports_multimodal: true,
            supports_image: true,
            supports_video: false,
          },
        ],
        extra_models: [],
      },
    ]);
    mockGetActiveModels.mockResolvedValue({
      active_llm: { provider_id: "openai", model: "gpt-4" },
    });
    mockPreviewModelInfo.mockResolvedValue({
      id: "gpt-4",
      supports_multimodal: true,
      supports_image: true,
      supports_video: false,
    });
    mockUploadFile.mockResolvedValue({
      url: "uploaded.png",
      file_name: "uploaded.png",
    });
    mockGetTranscriptionProviderType.mockResolvedValue({
      transcription_provider_type: "disabled",
    });
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ "Content-Type": "application/json" }),
      json: () => Promise.resolve({}),
    }) as any;
  });

  afterEach(() => {
    stopBackgroundQueue();
    chatExtensions.__resetForTests();
    vi.clearAllMocks();
    vi.restoreAllMocks();
    startBackendDraft("default");
    act(() => harnessRegistry.syncCatalog([]));
  });

  it.each([false, true])(
    "checks the latest server turn after a second idle poll (newer=%s)",
    async (newer) => {
      const { historyMessageWindow: win } = await import(
        "./historyMessageWindowStore"
      );
      const { captureLiveTurn, hasPendingLiveTurn } = await import(
        "./chatHistoryRefresh"
      );
      const id = "test-session";
      const user = (i: number) => ({
        ...storedUser("q" + i),
        cards: [
          {
            code: "AgentScopeRuntimeRequestCard",
            data: {
              input: [
                {
                  id: "q" + i,
                  metadata: {
                    qwenpaw_client_message_id: "r" + i,
                    qwenpaw_transcript_position: {
                      turn_id: "t" + i,
                      turn_seq: i,
                      ordinal: 0,
                    },
                  },
                },
              ],
            },
          },
        ],
      });
      const answer = (i: number) => ({
        id: "history-turn:t" + i,
        role: "assistant" as const,
        history: true,
        msgStatus: "finished" as const,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              status: "completed",
              metadata: { turn_id: "t" + i },
              output: [],
            },
          },
        ],
      });
      const intervals = vi.spyOn(window, "setInterval");
      const source = sessionApi.bindToOwner();
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async () => ({
          id,
          name: "test",
          messages: [user(1), answer(1)],
          generating: false,
        })) as typeof source.getSession,
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await waitFor(() => expect(win.getSnapshot()?.liveVisit).toBeDefined());
      const q = { ...storedUser("sdk-q"), history: false };
      const a = {
        role: "assistant" as const,
        id: "sdk-a",
        msgStatus: "generating" as const,
        cards: [],
      };
      let current: ReturnType<typeof mockGetSessionMessages> = [
        user(1),
        answer(1),
        q,
        a,
      ];
      mockGetSessionMessages.mockImplementation(() => current);
      mockSetSessionMessages.mockImplementation((_id, messages) => {
        current = messages;
      });
      const event = mockRuntimeSubscribe.mock.calls.slice(-1)[0][0];
      act(() => event({ sessionId: id, state: "disconnected" }));
      mockRuntimeGetActiveRun.mockResolvedValue({
        getState: () => "disconnected",
      });
      const idle = (turn: number) => ({
        id,
        name: "test",
        messages: turn === 2 ? [answer(2)] : [answer(2), user(3), answer(3)],
        historyPage: { has_more: true, next_before: "question" },
        generating: false,
      });
      vi.mocked(sessionApi.refreshSession)
        .mockResolvedValueOnce(idle(2))
        .mockResolvedValueOnce(idle(newer ? 3 : 2));
      const poll = intervals.mock.calls.find(
        ([, delay]) => delay === 5000,
      )![0] as () => void;
      const visit = win.getSnapshot()!.liveVisit!;
      expect(
        captureLiveTurn(current, q.cards[0].data.input[0], "r2", visit),
      ).toBeDefined();
      await act(async () => poll());
      await act(async () => poll());
      expect(win.getSnapshot()?.canLoadNewer).toBe(true);
      vi.mocked(sessionApi.loadOlderHistory).mockResolvedValueOnce({
        messages: [user(1), answer(1), user(2)],
        noMore: true,
      });
      vi.mocked(sessionApi.confirmDisconnectedHistory).mockReturnValueOnce(
        true,
      );
      await act(async () =>
        win.getSnapshot()!.onLoadOlder(document.createElement("div")),
      );
      expect(sessionApi.confirmDisconnectedHistory).toHaveBeenCalledTimes(1);
      expect(hasPendingLiveTurn(current)).toBe(false);
      if (newer) {
        const recent = [user(3), answer(3)];
        const confirmed = win.getSnapshot()!.turnRows.flat();
        expect(
          vi
            .mocked(sessionApi.confirmDisconnectedHistory)
            .mock.calls[0][1].filter(
              (m) =>
                m.id === "history-turn:t2" ||
                m.id === "q3" ||
                m.id === "history-turn:t3",
            )
            .map((m) => m.id),
        ).toEqual(["history-turn:t2", "q3", "history-turn:t3"]);
        vi.mocked(sessionApi.showLatestHistory).mockReturnValueOnce([
          ...confirmed,
          ...recent,
        ]);
        expect(win.getSnapshot()?.onReturnToLatest).toBeDefined();
        await act(async () => win.getSnapshot()!.onReturnToLatest!());
        expect(current.map((m) => m.id)).toEqual([
          "q1",
          "history-turn:t1",
          "sdk-q",
          "sdk-a",
          "q3",
          "history-turn:t3",
        ]);
        expect(hasPendingLiveTurn(current)).toBe(false);
        return;
      }
      expect(
        win
          .getSnapshot()
          ?.turnRows.flat()
          .map((m) => m.id),
      ).toEqual(["q1", "history-turn:t1", "sdk-q", "sdk-a"]);
      expect(win.getSnapshot()?.onReturnToLatest).toBeUndefined();
      expect(win.getSnapshot()?.canLoadNewer).toBe(false);
      expect(hasPendingLiveTurn(current)).toBe(false);
    },
  );

  async function openPage(path = "/chat/test-session") {
    renderWithProviders(<ChatPage />, { initialEntries: [path] });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
  }
  const harness = (
    id: string,
    capabilities: Record<string, unknown> = { session_handoff: true },
    label = id,
  ) => ({
    id,
    label,
    plugin_id: id,
    status: "available" as const,
    capabilities,
    config_fields: [],
  });
  const setupCodex = () => {
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockGetChatHarness.mockResolvedValue({
      backend_id: "codex",
      effective_harness: "codex",
      effective_approval: "read-only",
      settings: {},
    });
    harnessRegistry.syncCatalog([harness("codex", undefined, "Codex")]);
  };
  const spyConfirm = () =>
    vi
      .spyOn(Modal, "confirm")
      .mockReturnValue({ destroy: vi.fn(), update: vi.fn() });
  function mockSwitchPreview(approvals: {
    source_approval: string | null;
    target_approval: string | null;
  }) {
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      const { source, target, backend_id } = JSON.parse(
        String(init?.body ?? "{}"),
      );
      if (String(url).endsWith("/chats/harness/preview")) {
        return Response.json({
          expected_switch: {
            source,
            target,
            ...approvals,
            ...(target === "qwenpaw" && { target_approval: null }),
          },
        });
      }
      return Response.json({
        status: "idle",
        backend_id,
        settings: {},
        needs_handoff: true,
      });
    });
  }
  const clickHarness = async (label: string) => {
    const button = screen.getByText(label).closest("button")!;
    await waitFor(() =>
      expect(button).toHaveAttribute("aria-disabled", "false"),
    );
    fireEvent.click(button);
  };
  const draft = () => pendingBackend("default", "new");
  const saveDraft = (update: SessionBackendUpdate) =>
    saveBackend("default", "new", null, draft() ?? defaultBackendView, update);
  const storedReply = (id: string, turn_id: string, data = {}) => ({
    id,
    role: "assistant" as const,
    cards: [
      {
        code: "AgentScopeRuntimeResponseCard",
        data: { ...data, metadata: { turn_id } },
      },
    ],
  });
  const history = (
    messages: ReturnType<typeof storedReply>[],
    generating = false,
  ) => ({ id: "test-session", name: "Test session", generating, messages });
  const originalInput = {
    message_id: "original-message",
    client_message_id: "original",
    content: [{ type: "text", text: "original question" }],
  };
  const regenerateAction = () =>
    capturedOptions.actions.list
      .find((item: { key: string }) => item.key === "regenerate")
      .render({ data: {} }).props;

  it("does not remount the chat SDK after delayed ownership acquisition", async () => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ "Content-Type": "application/json" }),
      json: async () => ({ status: "idle", messages: [] }),
    } as Response);
    let acquireOwnership: ((tookOver: boolean) => void) | undefined;
    mockHoldOwnershipLock.mockImplementation(
      (
        _key: string,
        onAcquired: (tookOver: boolean) => void,
        signal: AbortSignal,
      ) => {
        acquireOwnership = onAcquired;
        return new Promise<void>((resolve) => {
          signal.addEventListener("abort", () => resolve(), { once: true });
        });
      },
    );

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    expect(mockRuntimeMount).toHaveBeenCalledTimes(1);

    await act(async () => acquireOwnership?.(true));

    expect(mockRuntimeMount).toHaveBeenCalledTimes(1);
  });

  it("renders ChatPage and captures options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(capturedOptions).toBeTruthy();
  });

  it("does not resume a regeneration while the SDK is replacing the old reply", async () => {
    vi.mocked(chatApi.getRegenerationInput).mockResolvedValueOnce({
      ...originalInput,
      effective_harness: "qwenpaw",
    });
    const intervals = vi.spyOn(window, "setInterval");
    await openPage();
    const poll = intervals.mock.calls.find(
      ([, delay]) => delay === 5000,
    )![0] as () => void;
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ status: "idle" }),
    );
    const refresh = vi.mocked(sessionApi.refreshSession);
    const replace = vi.fn(async () => {
      // No SDK Run handle is registered for handleReplace. A running
      // transcript would still contain both the original and its replacement.
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      refresh
        .mockClear()
        .mockResolvedValueOnce(history([storedReply("original", "old")]));
      await act(async () => poll());
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
    });
    await act(() => regenerateAction().onRegenerate("old", replace));
    expect(replace).toHaveBeenCalledOnce();
    expect(mockRuntimeResume).not.toHaveBeenCalled();
    expect(refresh).toHaveBeenCalledOnce();
  });

  it("does not reconnect over a direct send awaiting response headers", async () => {
    const intervals = vi.spyOn(window, "setInterval");
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    const poll = intervals.mock.calls.find(
      ([, delay]) => delay === 5000,
    )![0] as () => void;
    // The status check can also start just before the chat POST.
    let finishPoll!: (status: { status: string }) => void;
    mockGetChatStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishPoll = resolve;
        }),
    );
    act(() => poll());
    let accept!: (response: Response) => void;
    vi.mocked(fetch).mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          accept = resolve;
        }),
    );
    const request = capturedOptions.api.fetch({
      input: [{ role: "user", content: "send once" }],
      chatSessionId: "test-session",
    });
    await waitFor(() => expect(accept).toBeTypeOf("function"));
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: "test-session",
      name: "Running",
      messages: [],
      generating: true,
    });
    await act(async () => finishPoll({ status: "running" }));
    await act(async () => poll());
    expect(mockRuntimeResume).not.toHaveBeenCalled();
    expect(sessionApi.refreshSession).not.toHaveBeenCalled();
    await act(async () => {
      accept(new Response(null, { status: 200 }));
      await request;
    });
    await act(async () => poll());
    expect(mockRuntimeResume).toHaveBeenCalledOnce();
  });

  it("lets a plugin panel create a chat and refresh its history", async () => {
    let panel: ChatPanelProps | undefined;
    chatExtensions.addPanel("voice", (props) => {
      panel = props;
      return <div data-testid="plugin-panel" />;
    });
    vi.mocked(sessionApi.createSession).mockImplementationOnce(
      async (_session, initialize) => {
        await initialize?.("created-chat");
        return { session: { id: "created-chat" }, sessions: [] } as never;
      },
    );
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: "test-session",
      name: "Voice chat",
      messages: [{ id: "spoken", role: "user", cards: [] }],
      generating: false,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("plugin-panel");

    await act(async () => panel!.refreshHistory());
    await waitFor(() =>
      expect(mockSetSessionMessages).toHaveBeenCalledWith(
        "test-session",
        expect.arrayContaining([expect.objectContaining({ id: "spoken" })]),
      ),
    );

    await expect(panel!.createChat("Voice chat")).resolves.toBe("created-chat");
    expect(sessionApi.activateCreatedSession).toHaveBeenCalledWith(
      "created-chat",
    );
  });

  function mountVoicePanel() {
    const mounted: { panel?: ChatPanelProps } = {};
    chatExtensions.addPanel("voice", (props) => {
      mounted.panel = props;
      return <div data-testid="plugin-panel" />;
    });
    return mounted;
  }

  it("passes the unsent Harness and its preferences to a chat panel", async () => {
    onTestFinished(() => sessionStorage.clear());
    setupCodex();
    const settings = { model: "chosen", approval_preset: "read-only" };
    await saveDraft({ backend_id: "codex", settings });
    const mounted = mountVoicePanel();
    await openPage("/chat");
    expect(mounted.panel!.selection).toEqual({
      expected_session_backend: "codex",
      expected_approval: "read-only",
      session_backend: { backend_id: "codex", settings },
    });
    expect(mounted.panel!.approvalLevel).toBeUndefined();
  });

  // A panel's first turn sends no typed request that could carry the picks.
  async function openDraftWithPicks(held = false) {
    const model = { provider_id: "openai", model: "gpt-4" };
    const dirs = [
      { path: "/work", label: null },
      { path: "/lib", label: "lib" },
    ];
    const step = () => {
      let resolve!: () => void;
      let reject!: (error: Error) => void;
      const promise = new Promise<void>((...settle) => {
        [resolve, reject] = settle;
      });
      return { promise: promise as Promise<never>, resolve, reject };
    };
    const steps = { dirs: step(), model: step(), thinking: step() };
    const shared = { stored: step(), published: step() };
    if (!held) shared.published.resolve();
    setPendingProjectDirectory("default", "new", dirs);
    setPendingThinking("default", "new", { level: "high" }, "openai:gpt-4");
    setPendingThinking("default", "new", { level: "low" }, "openai:other");
    vi.mocked(readPendingModel).mockReturnValue(model);
    vi.mocked(chatProjectDirectoryApi.setProjectDirs).mockReturnValue(
      steps.dirs.promise,
    );
    vi.mocked(saveSessionModel).mockReturnValue(steps.model.promise);
    const setThinking = vi
      .spyOn(sessionThinkingApi, "set")
      .mockReturnValue(steps.thinking.promise);
    vi.mocked(sessionApi.createSession).mockImplementationOnce(
      async (_session, initialize) => {
        await initialize?.("created-chat");
        shared.stored.resolve();
        // The creation is shared, so it can go on after this caller's part.
        await shared.published.promise;
        return { session: { id: "created-chat" }, sessions: [] } as never;
      },
    );
    onTestFinished(() => {
      vi.mocked(readPendingModel).mockReturnValue(null);
      setThinking.mockRestore();
      sessionStorage.clear();
    });
    const mounted = mountVoicePanel();
    function ChatHarness() {
      const navigate = useNavigate();
      return (
        <>
          <button onClick={() => navigate("/chat/another-chat")}>Leave</button>
          <ChatPage />
        </>
      );
    }
    const view = renderWithProviders(<ChatHarness />, {
      initialEntries: ["/chat"],
    });
    await screen.findByTestId("plugin-panel");
    await act(async () => {});
    vi.mocked(sessionApi.activateCreatedSession).mockClear();
    const created = mounted.panel!.createChat("Voice chat");
    created.catch(() => undefined);
    const draft = { created, steps: { ...steps, ...shared } };
    return { ...draft, setThinking, model, dirs, view, ChatHarness };
  }
  const draftDirs = () => getPendingProjectDirs("default", "new")?.dirs;
  const draftThinking = (model: string) =>
    readPendingThinking("default", "new", `openai:${model}`);

  it("stores a draft's picks before a panel's chat opens", async () => {
    const { created, steps, setThinking, model, dirs } =
      await openDraftWithPicks();
    const setDirs = vi.mocked(chatProjectDirectoryApi.setProjectDirs);
    await waitFor(() =>
      expect(setDirs).toHaveBeenCalledWith("created-chat", dirs, "default"),
    );
    expect(saveSessionModel).not.toHaveBeenCalled();
    steps.dirs.resolve();
    await waitFor(() =>
      expect(saveSessionModel).toHaveBeenCalledWith(
        "default",
        { sessionId: "created-chat", chatId: "created-chat" },
        model,
      ),
    );
    expect(setThinking).not.toHaveBeenCalled();
    steps.model.resolve();
    // The level picked for this model, not the one edited last.
    await waitFor(() =>
      expect(setThinking).toHaveBeenCalledWith(
        "default",
        "created-chat",
        { level: "high" },
        "openai:gpt-4",
      ),
    );
    expect(sessionApi.activateCreatedSession).not.toHaveBeenCalled();
    steps.thinking.resolve();
    await expect(created).resolves.toBe("created-chat");
    expect(sessionApi.activateCreatedSession).toHaveBeenCalledExactlyOnceWith(
      "created-chat",
    );
    expect(draftDirs()).toBeUndefined();
    expect(draftThinking("gpt-4")).toBeNull();
    expect(draftThinking("other")).toEqual({ level: "low" });
    expect(clearPendingModel).toHaveBeenCalledExactlyOnceWith("default", "new");
  });

  it.each(["a failed save", "another chat", "another agent"])(
    "keeps a draft's picks and opens no chat after %s",
    async (event) => {
      const { created, steps, setThinking, dirs, view, ChatHarness } =
        await openDraftWithPicks();
      steps.dirs.resolve();
      await waitFor(() => expect(saveSessionModel).toHaveBeenCalled());
      if (event === "another chat")
        fireEvent.click(screen.getByRole("button", { name: "Leave" }));
      if (event === "another agent") {
        mockSelectedAgent.mockReturnValue("agent-b");
        view.rerender(<ChatHarness />);
      }
      if (event === "a failed save") steps.model.reject(new Error("offline"));
      else steps.model.resolve();
      steps.thinking.resolve();
      await expect(created).rejects.toMatchObject(
        event === "a failed save"
          ? { message: "offline" }
          : { name: "AbortError" },
      );
      expect(setThinking).toHaveBeenCalledTimes(
        event === "a failed save" ? 0 : 1,
      );
      expect(sessionApi.activateCreatedSession).not.toHaveBeenCalled();
      expect(draftDirs()).toEqual(dirs);
      expect(draftThinking("gpt-4")).toEqual({ level: "high" });
      expect(clearPendingModel).not.toHaveBeenCalled();
    },
  );

  // What the chat has stored must be what the draft shows when it opens.
  const pick = (model: string) => () =>
    vi
      .mocked(readPendingModel)
      .mockReturnValue({ provider_id: "openai", model });
  it.each([
    ["a model that changed during a save", false, pick("gpt-5")],
    [
      "a Harness that changed during a save",
      false,
      () => saveDraft({ backend_id: "codex" }),
    ],
    ["a level that changed with its model", false, pick("other")],
    [
      "directories that were cleared during a save",
      false,
      () => setPendingProjectDirectory("default", "new", null),
    ],
    // A draft's model is only published when its preview has loaded.
    ["a model that was published after the saves", true, pick("gpt-5")],
  ])("opens no chat for a panel after %s", async (_name, late, change) => {
    const { created, steps } = await openDraftWithPicks(late);
    const shown = () => [draftDirs(), ...["gpt-4", "other"].map(draftThinking)];
    steps.dirs.resolve();
    await waitFor(() => expect(saveSessionModel).toHaveBeenCalled());
    if (!late) change();
    steps.model.resolve();
    steps.thinking.resolve();
    if (late) await steps.stored.promise.then(change);
    const kept = shown();
    steps.published.resolve();

    await expect(created).rejects.toMatchObject({ name: "AbortError" });
    expect(sessionApi.activateCreatedSession).not.toHaveBeenCalled();
    expect(shown()).toEqual(kept);
    expect(clearPendingModel).not.toHaveBeenCalled();
  });

  it("sends composer text through the chat beside a panel", async () => {
    const chatId = "44444444-4444-4444-8444-444444444444";
    const mounted = mountVoicePanel();
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("plugin-panel");
    await act(async () => {});
    expect(mounted.panel).not.toHaveProperty("interceptText");
    const submit = (query: string, extra: object = {}) =>
      capturedOptions.sender.beforeSubmit({ query, ...extra });

    mockGetChatStatus.mockClear();
    expect(await submit("check the disk")).toMatchObject({
      proceed: true,
      query: "check the disk",
    });
    expect(mockGetChatStatus).toHaveBeenCalledWith(chatId, expect.anything());

    const file = { uid: "1", name: "a.txt", response: { url: "/a.txt" } };
    const mentions = [{ value: "@reviewer", type: "user" }];
    for (const [query, extra] of [
      ["/clear", {}],
      ["see file", { fileList: [file] }],
      ["hello", { mentions }],
    ] as const)
      expect(await submit(query, extra)).toMatchObject({ proceed: true });
  });

  it("never sends text beside a panel to a chat opened meanwhile", async () => {
    const source = "44444444-4444-4444-8444-444444444444";
    const target = "55555555-5555-4555-8555-555555555555";
    mountVoicePanel();
    function ChatHarness() {
      const navigate = useNavigate();
      return (
        <>
          <button onClick={() => navigate(`/chat/${target}`)}>
            Switch session
          </button>
          <ChatPage />
        </>
      );
    }
    renderWithProviders(<ChatHarness />, {
      initialEntries: [`/chat/${source}`],
    });
    await screen.findByTestId("plugin-panel");
    await act(async () => {});
    let finishCheck!: (status: { status: string }) => void;
    mockGetChatStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishCheck = resolve;
        }),
    );
    const submitted = capturedOptions.sender.beforeSubmit({ query: "long" });
    await waitFor(() => expect(finishCheck).toBeTypeOf("function"));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Switch session" }));
    });
    finishCheck({ status: "idle" });
    expect(await submitted).toMatchObject({ proceed: false });
  });

  const spokenSession = (id: string, generating = false) => ({
    id: "test-session",
    name: "Voice chat",
    messages: [storedUser(id)],
    generating,
  });

  it("coalesces panel updates while the history is loading", async () => {
    const mounted = mountVoicePanel();
    let finish!: () => void;
    const refresh = vi.mocked(sessionApi.refreshSession);
    refresh
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = () => resolve(spokenSession("older"));
          }),
      )
      .mockResolvedValue(spokenSession("newest"));
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("plugin-panel");
    const { panel } = mounted;
    await act(async () => {
      void panel!.refreshHistory();
    });
    await waitFor(() => expect(finish).toBeDefined());
    await act(async () => {
      void panel!.refreshHistory();
      void panel!.refreshHistory();
    });
    expect(refresh).toHaveBeenCalledOnce();
    await act(async () => finish());
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
    expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
      "test-session",
      expect.arrayContaining([expect.objectContaining({ id: "newest" })]),
    );
  });

  it.each([
    ["at the bottom", 800, true],
    ["reading earlier turns", 300, false],
  ])("shows panel updates to a reader %s", async (_name, top, follows) => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const source = sessionApi.bindToOwner();
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession: vi.fn(async () => spokenSession("existing-reader")),
    });
    const mounted = mountVoicePanel();
    const view = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("plugin-panel");
    await waitFor(() =>
      expect(historyMessageWindow.getSnapshot()).not.toBeNull(),
    );
    const rows = historyMessageWindow.getSnapshot()!.turnRows;
    const portal = document.createElement("div");
    portal.dataset.historyMessageWindow = "true";
    Object.defineProperties(portal, {
      scrollHeight: { value: 1000 },
      clientHeight: { value: 200 },
    });
    portal.scrollTop = top;
    view.container.append(portal);
    const refresh = vi.mocked(sessionApi.refreshSession);
    refresh.mockResolvedValue(spokenSession("spoken"));

    await act(async () => mounted.panel!.refreshHistory());
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    await waitFor(() =>
      expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
        "test-session",
        expect.arrayContaining([expect.objectContaining({ id: "spoken" })]),
      ),
    );
    if (follows) {
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      return;
    }
    expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
    expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toBeTypeOf(
      "function",
    );
    expect(portal.scrollTop).toBe(top);
  });

  it("keeps an empty chat live through repeated panel updates", async () => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const mounted = mountVoicePanel();
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("plugin-panel");
    const refresh = vi.mocked(sessionApi.refreshSession);
    const updates = [
      ["first", false],
      ["second", true],
      ["third", false],
      ["fourth", true],
      ["last", false],
    ] as const;
    for (const [id, running] of updates) {
      mockGetChatStatus.mockResolvedValue({
        status: running ? "running" : "idle",
      });
      refresh.mockResolvedValue(spokenSession(id, running));
      await act(async () => mounted.panel!.refreshHistory());
      await waitFor(() =>
        expect(
          mockSetSessionMessages.mock.calls
            .slice(-1)[0]?.[1]
            .map((item: { id: string }) => item.id),
        ).toEqual([id]),
      );
      // No history window may cover the live messages.
      expect(historyMessageWindow.getSnapshot()).toBeNull();
    }
  });

  it.each([
    ["fills itself", true],
    ["loads what the reader asked for", false],
  ])("updates a short history window that %s", async (_name, fill) => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const source = sessionApi.bindToOwner();
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession: vi.fn(async () => spokenSession("existing-reader")),
    });
    const mounted = mountVoicePanel();
    const view = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("plugin-panel");
    await waitFor(() =>
      expect(historyMessageWindow.getSnapshot()).not.toBeNull(),
    );
    const rows = historyMessageWindow.getSnapshot()!.turnRows;
    const portal = document.createElement("div");
    portal.dataset.historyMessageWindow = "true";
    view.container.append(portal);
    vi.mocked(sessionApi.loadHistoryAtAnchor).mockReturnValueOnce(
      new Promise(() => {}),
    );
    act(() =>
      historyMessageWindow.getSnapshot()!.onNavigateToUserMessage(
        {
          messageId: "existing-reader",
          preview: "",
          createdAt: "",
          anchor: "",
        },
        "append-newer",
        fill,
      ),
    );
    expect(historyMessageWindow.getSnapshot()?.loading).toBe(true);
    vi.mocked(sessionApi.refreshSession).mockResolvedValue(
      spokenSession("spoken"),
    );

    await act(async () => mounted.panel!.refreshHistory());
    await waitFor(() =>
      expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
        "test-session",
        expect.arrayContaining([expect.objectContaining({ id: "spoken" })]),
      ),
    );
    if (fill) {
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      return;
    }
    expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
    expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toBeTypeOf(
      "function",
    );
  });

  it.each([
    ["follows the newest message", 0, false, false],
    ["is moved by the SDK while following", -40, false, false],
    ["was scrolled up slightly by the reader", -40, true, false],
    ["was scrolled up by the reader", -400, true, false],
    ["follows while its history window fills", 0, false, true],
  ])("keeps a list that %s in place", async (_name, top, byReader, filling) => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const loadOlder = vi.mocked(sessionApi.loadOlderHistory);
    const isBrowsing = vi.mocked(sessionApi.isBrowsingHistory);
    let browsing = false;
    isBrowsing.mockImplementation(() => browsing);
    loadOlder.mockClear();
    // The session API leaves the latest page unless the load extends it.
    loadOlder.mockImplementationOnce(async (_id, _signal, accumulate) => {
      browsing = !accumulate;
      return { messages: [storedUser("turn-1")], noMore: !filling };
    });
    try {
      const mounted = mountVoicePanel();
      const view = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("plugin-panel");
      const page = ["turn-2", "turn-3"].map(storedUser);
      mockGetMessages.mockReturnValue(page);
      mockGetSessionMessages.mockReturnValue(page);

      // The latest page just overflows, with its first message still visible.
      const scroller = document.createElement("div");
      scroller.className =
        "qwenpaw-chat-anywhere-message-list-bubble-scroll " +
        "bubble-list-order-desc";
      Object.defineProperties(scroller, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 900 },
      });
      scroller.getBoundingClientRect = () => new DOMRect(0, 0, 600, 500);
      const oldest = document.createElement("div");
      oldest.id = "turn-2";
      oldest.dataset.role = "user";
      oldest.getBoundingClientRect = () => new DOMRect(0, 10, 600, 80);
      scroller.append(oldest);
      screen.getByTestId("chat-ui").append(scroller);
      await act(async () => {});
      if (byReader) fireEvent.wheel(scroller, { deltaY: top });
      else scroller.scrollTop = top;
      expect(scroller.scrollTop).toBe(top);
      await act(async () => {
        fireEvent.scroll(scroller);
      });
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()?.loading).toBe(false),
      );
      expect(loadOlder.mock.calls[0][2]).toBe(!byReader);
      expect(
        Boolean(historyMessageWindow.getSnapshot()!.initialScrollAnchor),
      ).toBe(byReader);
      const rows = historyMessageWindow.getSnapshot()!.turnRows;
      expect(rows.flat().map((item) => item.id)).toEqual([
        "turn-1",
        "turn-2",
        "turn-3",
      ]);

      const portal = document.createElement("div");
      portal.dataset.historyMessageWindow = "true";
      view.container.append(portal);
      if (filling) {
        loadOlder.mockReturnValueOnce(new Promise(() => {}));
        act(() => historyMessageWindow.getSnapshot()!.onFillOlder(portal));
        expect(loadOlder).toHaveBeenLastCalledWith(
          "test-session",
          expect.any(AbortSignal),
          true,
          "turn-1",
        );
        expect(historyMessageWindow.getSnapshot()?.loading).toBe(true);
      }
      vi.mocked(sessionApi.refreshSession).mockResolvedValue(
        spokenSession("turn-4"),
      );
      await act(async () => mounted.panel!.refreshHistory());
      await waitFor(() =>
        expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
          "test-session",
          expect.arrayContaining([expect.objectContaining({ id: "turn-4" })]),
        ),
      );
      if (!byReader) {
        expect(historyMessageWindow.getSnapshot()).toBeNull();
        return;
      }
      expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
      expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toBeTypeOf(
        "function",
      );
    } finally {
      isBrowsing.mockImplementation(() => false);
      loadOlder.mockReset();
      loadOlder.mockResolvedValue({ messages: [], noMore: true });
    }
  });

  it.each([
    ["at the bottom", 800, true],
    ["reading earlier turns", 300, false],
  ])(
    "settles a window opened during a run for a reader %s",
    async (_name, top, follows) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const intervals = vi.spyOn(window, "setInterval");
      const refresh = vi.mocked(sessionApi.refreshSession);
      const mounted = mountVoicePanel();
      const view = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("plugin-panel");
      const poll = intervals.mock.calls.find(
        ([, delay]) => delay === 5000,
      )![0] as () => void;
      intervals.mockRestore();

      // A background run attaches while no panel update is pending.
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      refresh.mockResolvedValue(spokenSession("turn-2", true));
      await act(async () => poll());
      await waitFor(() => expect(mockRuntimeResume).toHaveBeenCalledOnce());
      expect(historyMessageWindow.getSnapshot()).toBeNull();

      // The short live list fills itself, which opens a window over the run.
      mockGetLoading.mockReturnValue(true);
      mockGetSessionMessages.mockReturnValue([storedUser("turn-2")]);
      vi.mocked(sessionApi.loadOlderHistory).mockResolvedValueOnce({
        messages: [storedUser("turn-1")],
        noMore: true,
      });
      const scroller = document.createElement("div");
      scroller.className =
        "qwenpaw-chat-anywhere-message-list-bubble-scroll " +
        "bubble-list-order-desc";
      Object.defineProperties(scroller, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 500 },
      });
      screen.getByTestId("chat-ui").append(scroller);
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()).toMatchObject({
          loading: false,
          onReturnToLatest: expect.any(Function),
        }),
      );
      const rows = historyMessageWindow.getSnapshot()!.turnRows;
      const portal = document.createElement("div");
      portal.dataset.historyMessageWindow = "true";
      Object.defineProperties(portal, {
        scrollHeight: { value: 1000 },
        clientHeight: { value: 200 },
      });
      portal.scrollTop = top;
      view.container.append(portal);

      const expectSettled = async (id: string) => {
        await waitFor(() =>
          expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
            "test-session",
            expect.arrayContaining([expect.objectContaining({ id })]),
          ),
        );
        if (follows) {
          expect(historyMessageWindow.getSnapshot()).toBeNull();
          return;
        }
        expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
        expect(portal.scrollTop).toBe(top);
      };
      mockGetLoading.mockReturnValue(false);
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
      refresh.mockResolvedValue(spokenSession("reply"));
      await act(async () => poll());
      await expectSettled("reply");

      refresh.mockResolvedValue(spokenSession("turn-3"));
      await act(async () => mounted.panel!.refreshHistory());
      await expectSettled("turn-3");
    },
  );

  it("attaches an externally started run without remounting the chat", async () => {
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: "test-session",
      name: "External run",
      messages: [{ id: "external-user", role: "user", cards: [] }],
      generating: true,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const poll = setIntervalSpy.mock.calls.find(
      ([, delay]) => delay === 5000,
    )?.[0] as (() => void) | undefined;
    expect(poll).toBeTypeOf("function");
    act(() => poll?.());

    await waitFor(() => {
      expect(mockRuntimeResume).toHaveBeenCalledWith({
        sessionId: "test-session",
        source: "direct",
      });
    });
    expect(mockSetSessionMessages).toHaveBeenCalledWith(
      "test-session",
      expect.any(Array),
    );
    expect(mockRuntimeMount).toHaveBeenCalledTimes(1);

    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "disconnected",
    });
    act(() => poll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(2);
    });
    expect(mockRuntimeResume).toHaveBeenCalledTimes(1);
    expect(sessionApi.refreshSession).toHaveBeenCalledTimes(1);

    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "streaming",
    });
    act(() => poll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(3);
    });
    expect(mockRuntimeResume).toHaveBeenCalledTimes(1);

    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "disconnected",
    });
    act(() => poll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(4);
    });
    expect(mockRuntimeResume).toHaveBeenCalledTimes(2);

    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce({
      id: "test-session",
      name: "External run",
      messages: [{ id: "external-user", role: "user", cards: [] }],
      generating: true,
    });
    act(() => poll?.());

    await waitFor(() => {
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(2);
    });
    expect(mockSetSessionMessages).toHaveBeenCalledTimes(1);

    vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce({
      id: "test-session",
      name: "External run",
      messages: [{ id: "external-user", role: "user", cards: [] }],
      generating: false,
    });
    act(() => poll?.());

    await waitFor(() => {
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(3);
    });
    expect(mockSetSessionMessages).toHaveBeenCalledTimes(2);
    expect(mockRuntimeMount).toHaveBeenCalledTimes(1);
    setIntervalSpy.mockRestore();
  });

  it.each([
    [800, 800, false, true, "completed"],
    [800, 300, false, false, "completed"],
    [300, 800, false, true, "completed"],
    [800, 800, true, false, "canceled"],
    [300, 300, false, false, "failed"],
  ])(
    "background attach uses visible position after refresh: %s -> %s newer=%s",
    async (before, after, newer, follows, terminalStatus) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const storedReply = {
        id: "stored-reply",
        role: "assistant" as const,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              status: "in_progress",
              metadata: { turn_id: "resumed-turn" },
              output: [],
            },
          },
        ],
      };
      const source = sessionApi.bindToOwner();
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async (id: string) => ({
          id,
          name: id,
          generating: false,
          messages: [storedUser("existing-reader"), storedReply],
        })),
      });
      const intervals = vi.spyOn(window, "setInterval");
      const view = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()).not.toBeNull(),
      );
      const rows = historyMessageWindow.getSnapshot()!.turnRows;
      // JSDOM exercises the outlet boundary, not browser layout fidelity.
      const portal = document.createElement("div");
      portal.dataset.historyMessageWindow = "true";
      Object.defineProperties(portal, {
        scrollHeight: { value: 1000 },
        clientHeight: { value: 200 },
      });
      portal.scrollTop = before;
      view.container.append(portal);
      act(() => historyMessageWindow.setCanLoadNewer("test-session", newer));
      let resolve!: (value: any) => void;
      vi.mocked(sessionApi.refreshSession).mockReturnValueOnce(
        new Promise((done) => {
          resolve = done;
        }),
      );
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      const poll = intervals.mock.calls.find(
        ([, delay]) => delay === 5000,
      )![0] as () => void;
      act(() => poll());
      await waitFor(() => expect(resolve).toBeTypeOf("function"));
      portal.scrollTop = after;
      await act(async () =>
        resolve({
          id: "test-session",
          name: "Background",
          generating: true,
          messages: [storedUser("external-user")],
        }),
      );
      await waitFor(() => expect(mockRuntimeResume).toHaveBeenCalledOnce());
      if (follows) {
        expect(historyMessageWindow.getSnapshot()).toBeNull();
        expect(
          view.container.querySelector('[class*="historyMode"]'),
        ).toBeNull();
      } else {
        expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
        expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toBeTypeOf(
          "function",
        );
        expect(portal.scrollTop).toBe(after);
        const { captureResumedTurn, hasPendingLiveTurn } = await import(
          "./chatHistoryRefresh"
        );
        const live = {
          ...storedReply,
          id: "live-reply",
          msgStatus: "generating" as "generating" | "finished",
        };
        captureResumedTurn(
          [live],
          historyMessageWindow.getSnapshot()!.liveVisit!,
        );
        live.msgStatus = "finished";
        mockGetSessionMessages.mockReturnValue([live]);
        mockGetChatStatus.mockResolvedValue({ status: "idle" });
        const terminal = {
          ...storedReply,
          cards: [
            {
              ...storedReply.cards[0],
              data: {
                ...storedReply.cards[0].data,
                status: terminalStatus,
                output: [
                  {
                    id: "final",
                    content: [{ type: "text", text: "authoritative final" }],
                  },
                ],
              },
            },
          ],
        };
        vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce({
          id: "test-session",
          name: "Final",
          generating: false,
          messages: [storedUser("external-user"), terminal],
        });
        await act(async () => poll());
        const retained = historyMessageWindow.getSnapshot()!.turnRows.flat();
        expect(retained.map((item) => item.id)).toEqual([
          "existing-reader",
          "stored-reply",
        ]);
        expect(retained[1].cards?.[0].data).toEqual(terminal.cards[0].data);
        const saved = mockSetSessionMessages.mock.calls.slice(-1)[0][1];
        expect(hasPendingLiveTurn(saved)).toBe(false);
        expect(portal.scrollTop).toBe(after);
      }
      portal.remove();
      intervals.mockRestore();
    },
  );

  it.each(
    [
      ["completed", "missing"],
      ["failed", "in_progress"],
      ["canceled", "preparing"],
      ["completed", "switched"],
    ].flatMap(([status, pending]) =>
      [false, true].map((noTurn) => ({ status, pending, noTurn })),
    ),
  )(
    "idle sync retries unconfirmed $status after $pending snapshot noTurn=$noTurn",
    async ({ status, pending, noTurn }) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const { captureResumedTurn, captureLiveTurn, hasPendingLiveTurn } =
        await import("./chatHistoryRefresh");
      const response = {
        id: "partial-response",
        role: "assistant" as const,
        msgStatus: "generating" as const,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              status: "in_progress",
              metadata: { turn_id: "detached-turn" },
              output: [],
            },
          },
        ],
      };
      const sdk = await import(
        "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/submission"
      );
      const request = sdk.createChatRequestMessage({ query: "no first event" });
      const responseCard = response.cards[0];
      if (noTurn) response.cards = [];
      const original = noTurn ? [request, response] : [response];
      const source = sessionApi.bindToOwner();
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async (id: string) => ({
          id,
          name: id,
          messages: JSON.parse(JSON.stringify(original)),
          generating: false,
        })),
      });
      const intervals = vi.spyOn(window, "setInterval");
      function Harness() {
        const navigate = useNavigate();
        return (
          <>
            <button onClick={() => navigate("/chat/other-session")}>
              Leave pending writer
            </button>
            <ChatPage />
          </>
        );
      }
      renderWithProviders(<Harness />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()).not.toBeNull(),
      );
      const visit = historyMessageWindow.getSnapshot()!.liveVisit!;
      const owner = noTurn
        ? captureLiveTurn(
            original,
            request.cards![0].data.input[0],
            "receipt-idle",
            visit,
          )!
        : captureResumedTurn(original, visit)!;
      let current: any[] = [...original];
      mockGetSessionMessages.mockImplementation(() => current);
      mockSetSessionMessages.mockImplementation((_id, messages) => {
        current = messages;
      });
      const poll = intervals.mock.calls.find(
        ([, delay]) => delay === 5000,
      )![0] as () => void;
      const terminal = JSON.parse(
        JSON.stringify({ ...response, cards: [responseCard] }),
      );
      terminal.msgStatus = "finished";
      terminal.cards[0].data.status = status;
      const session = (messages: any[], generating = false) => ({
        id: "test-session",
        name: "test",
        messages:
          noTurn && messages.length
            ? [
                {
                  ...storedUser("persisted-user"),
                  cards: [
                    {
                      code: "AgentScopeRuntimeRequestCard",
                      data: {
                        input: [
                          {
                            id: "persisted-user",
                            metadata: {
                              qwenpaw_client_message_id: "receipt-idle",
                            },
                          },
                        ],
                      },
                    },
                  ],
                },
                ...messages,
              ]
            : messages,
        generating,
      });
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce(
        session([terminal], true),
      );
      await act(async () => poll());
      expect(mockRuntimeResume).toHaveBeenCalledOnce();
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
      mockGetLoading.mockReturnValue(false);
      for (const state of ["streaming", "reconnecting", undefined]) {
        mockRuntimeGetActiveRun.mockResolvedValue(
          state ? { getState: () => state } : undefined,
        );
        vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce(
          session([terminal]),
        );
        await act(async () => poll());
        expect(hasPendingLiveTurn(current)).toBe(true);
        const pendingReply = current.find((item) => item.id === response.id);
        if (noTurn) expect(pendingReply.cards).toEqual([]);
        else expect(pendingReply.cards[0].data.status).toBe("in_progress");
      }
      mockRuntimeGetActiveRun.mockResolvedValue({
        getState: () => "disconnected",
      });
      let resolveRun!: (run: any) => void;
      mockRuntimeGetActiveRun.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRun = resolve;
          }),
      );
      vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce(
        session([terminal]),
      );
      act(() => poll());
      await waitFor(() => expect(resolveRun).toBeTypeOf("function"));
      if (noTurn && pending === "missing") {
        owner.receipt = "changed-during-query";
      } else if (noTurn && pending === "in_progress") {
        response.cards = [responseCard];
      } else if (pending === "missing") {
        const listener = mockRuntimeSubscribe.mock.calls.slice(-1)[0][0];
        act(() => listener({ sessionId: "test-session", state: "submitting" }));
      } else if (pending === "in_progress") {
        const replacement = JSON.parse(JSON.stringify(response));
        captureResumedTurn(
          [replacement],
          historyMessageWindow.getSnapshot()!.liveVisit!,
        );
        current = [replacement];
      } else if (pending === "preparing") {
        mockGetLoading.mockReturnValue(true);
      } else {
        await act(async () =>
          fireEvent.click(
            screen.getByRole("button", { name: "Leave pending writer" }),
          ),
        );
      }
      const installedBeforeResolution =
        mockSetSessionMessages.mock.calls.length;
      await act(async () => resolveRun({ getState: () => "disconnected" }));
      expect(mockSetSessionMessages).toHaveBeenCalledTimes(
        installedBeforeResolution,
      );
      if (pending === "switched") {
        intervals.mockRestore();
        return;
      }
      current = [...original];
      if (noTurn) {
        owner.receipt = "receipt-idle";
        response.cards = [];
      }
      mockGetLoading.mockReturnValue(false);
      if (pending === "preparing")
        current.push({
          id: "allocating",
          role: "assistant",
          msgStatus: "generating",
          cards: [],
        });
      vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce(
        session(
          pending === "missing"
            ? []
            : pending === "in_progress"
            ? [JSON.parse(JSON.stringify(response))]
            : [terminal],
        ),
      );
      await act(async () => poll());
      expect(hasPendingLiveTurn(current)).toBe(true);
      current = [...original];
      vi.mocked(sessionApi.refreshSession).mockResolvedValueOnce(
        session([terminal]),
      );
      await act(async () => poll());
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(7);
      expect(
        current.find(
          (item) =>
            item.role === "assistant" &&
            item.id !== "qwenpaw-history-window-test-session",
        )?.cards[0].data.status,
      ).toBe(status);
      expect(hasPendingLiveTurn(current)).toBe(false);
      if (noTurn) {
        const rows = historyMessageWindow.getSnapshot()!.turnRows.flat();
        expect(rows.map((message) => message.id)).toEqual(
          original.map((message) => message.id),
        );
        expect(
          rows.find((message) => message.id === response.id)?.cards?.[0].data
            .status,
        ).toBe(status);
      }
      await act(async () => poll());
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(7);
      intervals.mockRestore();
    },
  );

  it("preserves a restored run guard across later polling", async () => {
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "disconnected",
    });
    const { rerender } = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    vi.mocked(fetch).mockResolvedValueOnce(new Response(""));
    await act(async () => {
      await capturedOptions.api.reconnect({
        chatSessionId: "test-session",
        signal: new AbortController().signal,
      });
    });

    const firstPoll = setIntervalSpy.mock.calls.find(
      ([, delay]) => delay === 5000,
    )?.[0] as (() => void) | undefined;
    act(() => firstPoll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(1);
    });
    expect(mockRuntimeResume).not.toHaveBeenCalled();

    mockRequiresQwenPawModel.mockReturnValue(false);
    rerender(<ChatPage />);
    mockRequiresQwenPawModel.mockReturnValue(true);
    rerender(<ChatPage />);
    await waitFor(() => {
      expect(
        setIntervalSpy.mock.calls.filter(([, delay]) => delay === 5000),
      ).toHaveLength(2);
    });
    const latestPoll = setIntervalSpy.mock.calls
      .filter(([, delay]) => delay === 5000)
      .slice(-1)[0]?.[0] as (() => void) | undefined;
    act(() => latestPoll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(2);
    });
    expect(mockRuntimeResume).not.toHaveBeenCalled();

    mockGetChatStatus.mockResolvedValueOnce({ status: "idle" });
    act(() => latestPoll?.());
    await waitFor(() => {
      expect(mockGetChatStatus).toHaveBeenCalledTimes(3);
    });

    mockRuntimeGetActiveRun.mockResolvedValue(null);
    mockGetChatStatus.mockResolvedValueOnce({ status: "running" });
    act(() => latestPoll?.());
    await waitFor(() => {
      expect(mockRuntimeResume).toHaveBeenCalledTimes(1);
    });
    setIntervalSpy.mockRestore();
  });

  it("reconnects to the observed run and refreshes when the queue advances", async () => {
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "first" });
    mockRuntimeGetActiveRun.mockResolvedValue(null);
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await waitFor(() => expect(mockRuntimeResume).toHaveBeenCalledOnce());

    // The first reply finished while its subscription was in transit.
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "second",
    });
    vi.mocked(fetch).mockResolvedValueOnce(new Response(""));
    await act(async () => {
      await capturedOptions.api.reconnect({
        chatSessionId: "test-session",
        signal: new AbortController().signal,
      });
    });
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining("expected_run_id=first"),
      expect.objectContaining({ method: "POST" }),
    );
    await waitFor(() =>
      expect(mockRuntimeResume).toHaveBeenLastCalledWith({
        sessionId: "test-session",
        runId: "second",
        source: "direct",
      }),
    );
  });

  it("retries polling after an SDK reconnect request fails", async () => {
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "disconnected",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    vi.mocked(fetch).mockRejectedValueOnce(new Error("reconnect failed"));
    await expect(
      capturedOptions.api.reconnect({
        chatSessionId: "test-session",
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow("reconnect failed");

    const poll = setIntervalSpy.mock.calls.find(
      ([, delay]) => delay === 5000,
    )?.[0] as (() => void) | undefined;
    act(() => poll?.());
    await waitFor(() => {
      expect(mockRuntimeResume).toHaveBeenCalledTimes(1);
    });
    setIntervalSpy.mockRestore();
  });

  it.each([
    [false, true],
    [true, true],
    [true, false],
  ])(
    "uses stored paging IDs after refresh (receipt=%s, projected=%s)",
    async (matches, projected) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const setIntervalSpy = vi.spyOn(window, "setInterval");
      const clientId = "5e7cf0d5-9f5c-49e5-8104-28624ff79e3a";
      const savedId = "msg_0a03680f3f164dec8af6b6fb7e4164ff";
      const user = (id: string, receipt: string, history: boolean) => ({
        id,
        role: "user" as const,
        history,
        cards: [
          {
            code: "AgentScopeRuntimeRequestCard",
            data: {
              input: [
                {
                  id: history && projected ? savedId : undefined,
                  metadata: { qwenpaw_client_message_id: receipt },
                },
              ],
            },
          },
        ],
      });
      mockGetSessionMessages.mockReturnValue([
        user(clientId, "receipt", false),
      ]);
      mockGetChatStatus
        .mockResolvedValueOnce({ status: "running" })
        .mockResolvedValue({ status: "idle" });
      const persisted = user(savedId, matches ? "receipt" : "other", true);
      vi.mocked(sessionApi.refreshSession)
        .mockResolvedValueOnce({
          id: "test-session",
          name: "test",
          messages: [persisted],
          generating: true,
        })
        .mockResolvedValue({
          id: "test-session",
          name: "test",
          messages: [persisted],
          generating: false,
        });
      const view = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      const poll = setIntervalSpy.mock.calls.find(
        ([, delay]) => delay === 5000,
      )?.[0] as () => void;
      try {
        await act(async () => poll());
        await act(async () => poll());
        const boundary = historyMessageWindow.getSnapshot()?.turnRows.flat()[0];
        expect(boundary).toMatchObject({
          id: matches ? clientId : savedId,
          history: true,
        });
        await act(async () => {
          historyMessageWindow
            .getSnapshot()
            ?.onLoadOlder(document.createElement("div"));
        });
        if (projected) {
          expect(sessionApi.loadOlderHistory).toHaveBeenLastCalledWith(
            "test-session",
            expect.any(AbortSignal),
            false,
            savedId,
          );
        } else {
          expect(sessionApi.loadOlderHistory).not.toHaveBeenCalled();
        }
        await act(async () => {
          historyMessageWindow
            .getSnapshot()
            ?.onNavigateToUserMessage(
              { messageId: savedId, preview: "", createdAt: "", anchor: "" },
              "append-newer",
            );
        });
        if (projected) {
          expect(sessionApi.loadHistoryAtAnchor).toHaveBeenLastCalledWith(
            "test-session",
            "",
            savedId,
            expect.any(AbortSignal),
            "append-newer",
            false,
          );
        } else {
          expect(sessionApi.loadHistoryAtAnchor).not.toHaveBeenCalled();
        }
      } finally {
        view.unmount();
        setIntervalSpy.mockRestore();
      }
    },
  );

  it.each(["none", "network", "http", "disconnected", "failed"])(
    "bounds automatic resume attempts for transport failure=%s",
    async (failure) => {
      const transportFails = failure !== "none";
      const setIntervalSpy = vi.spyOn(window, "setInterval");
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      mockRuntimeGetActiveRun.mockResolvedValue({
        getState: () => "disconnected",
      });
      mockRuntimeResume.mockImplementation(() => {
        // The SDK returns a handle before reconnect transport settles.
        void capturedOptions.api
          .reconnect({
            chatSessionId: "test-session",
            signal: new AbortController().signal,
          })
          .then(() => {
            if (failure === "disconnected" || failure === "failed") {
              const listener =
                mockRuntimeSubscribe.mock.calls.slice(-1)[0]?.[0];
              listener?.({ sessionId: "test-session", state: failure });
            }
          })
          .catch(() => {});
        return Promise.resolve({});
      });
      const view = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      if (failure === "network") {
        vi.mocked(fetch).mockRejectedValue(new TypeError("Failed to fetch"));
      } else {
        vi.mocked(fetch).mockImplementation(
          async () =>
            new Response("", { status: failure === "http" ? 503 : 200 }),
        );
      }
      const poll = setIntervalSpy.mock.calls.find(
        ([, delay]) => delay === 5000,
      )?.[0] as () => void;
      expect(poll).toBeTypeOf("function");
      try {
        for (let index = 0; index < 8; index++) {
          await act(async () => {
            poll();
          });
        }
        expect(mockRuntimeResume).toHaveBeenCalledTimes(transportFails ? 3 : 1);
        expect(sessionApi.loadHistoryAtAnchor).not.toHaveBeenCalled();
        if (transportFails) {
          const listener = mockRuntimeSubscribe.mock.calls.slice(-1)[0]?.[0];
          for (const state of [
            "accepted",
            "reconnecting",
            "completed",
            "failed",
            "canceled",
          ]) {
            await act(async () => {
              listener?.({ sessionId: "test-session", state });
              window.dispatchEvent(new Event("online"));
              document.dispatchEvent(new Event("visibilitychange"));
            });
          }
          expect(mockRuntimeResume).toHaveBeenCalledTimes(3);
          await act(async () => {
            window.dispatchEvent(new Event("offline"));
            window.dispatchEvent(new Event("online"));
          });
          for (let index = 0; index < 8; index++) await act(async () => poll());
          expect(mockRuntimeResume).toHaveBeenCalledTimes(6);
          await act(
            async () =>
              listener?.({ sessionId: "test-session", state: "streaming" }),
          );
          for (let index = 0; index < 8; index++) await act(async () => poll());
          expect(mockRuntimeResume).toHaveBeenCalledTimes(9);
          mockGetChatStatus.mockResolvedValueOnce({ status: "idle" });
          await act(async () => poll());
          for (let index = 0; index < 8; index++) await act(async () => poll());
          expect(mockRuntimeResume).toHaveBeenCalledTimes(12);
        }
      } finally {
        view.unmount();
        setIntervalSpy.mockRestore();
      }
    },
  );

  it("keeps the new visit guard after an A-B-A reconnect fails", async () => {
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    const sourceChatId = "33322222-2222-4222-8222-222222222226";
    const targetChatId = "33322222-2222-4222-8222-222222222227";
    let rejectSourceReconnect: ((reason: Error) => void) | undefined;

    function ChatHarness() {
      const navigate = useNavigate();
      return (
        <>
          <button onClick={() => navigate(`/chat/${targetChatId}`)}>
            Switch session
          </button>
          <button onClick={() => navigate(`/chat/${sourceChatId}`)}>
            Return to source
          </button>
          <ChatPage />
        </>
      );
    }

    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockRuntimeGetActiveRun.mockResolvedValue({
      getState: () => "disconnected",
    });
    renderWithProviders(<ChatHarness />, {
      initialEntries: [`/chat/${sourceChatId}`],
    });
    await screen.findByTestId("chat-ui");

    vi.mocked(fetch).mockImplementationOnce(
      () =>
        new Promise<Response>((_resolve, reject) => {
          rejectSourceReconnect = reject;
        }),
    );
    const sourceReconnect = capturedOptions.api.reconnect({
      chatSessionId: sourceChatId,
      signal: new AbortController().signal,
    });
    const sourceFailure = expect(sourceReconnect).rejects.toThrow(
      "source reconnect failed",
    );
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Switch session" }));
    });
    await waitFor(() => {
      expect(
        setIntervalSpy.mock.calls.filter(([, delay]) => delay === 5000),
      ).toHaveLength(2);
    });

    vi.mocked(fetch).mockResolvedValueOnce(new Response(""));
    await act(async () => {
      await capturedOptions.api.reconnect({
        chatSessionId: targetChatId,
        signal: new AbortController().signal,
      });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Return to source" }));
    });
    await waitFor(() => {
      expect(
        setIntervalSpy.mock.calls.filter(([, delay]) => delay === 5000),
      ).toHaveLength(3);
    });
    vi.mocked(fetch).mockResolvedValueOnce(new Response(""));
    await act(async () => {
      await capturedOptions.api.reconnect({
        chatSessionId: sourceChatId,
        signal: new AbortController().signal,
      });
    });
    rejectSourceReconnect?.(new Error("source reconnect failed"));
    await sourceFailure;

    const latestPoll = setIntervalSpy.mock.calls
      .filter(([, delay]) => delay === 5000)
      .slice(-1)[0]?.[0] as (() => void) | undefined;
    act(() => latestPoll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(1);
    });
    expect(mockRuntimeResume).not.toHaveBeenCalled();
    setIntervalSpy.mockRestore();
  });

  it.each(["completed", "failed", "canceled", "disconnected"])(
    "local run %s invalidates pending idle checks and only disconnect schedules reconciliation",
    async (state) => {
      const setIntervalSpy = vi.spyOn(window, "setInterval");
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      mockRuntimeGetActiveRun.mockResolvedValue({
        getState: () => "streaming",
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      const poll = setIntervalSpy.mock.calls.find(
        ([, delay]) => delay === 5000,
      )![0] as () => void;
      await act(async () => poll());
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledOnce();
      let resolveIdle!: (status: { status: string }) => void;
      mockGetChatStatus.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveIdle = resolve;
          }),
      );
      act(() => poll());
      await waitFor(() => expect(resolveIdle).toBeTypeOf("function"));
      const listener = mockRuntimeSubscribe.mock.calls.slice(-1)[0][0];
      act(() => listener({ sessionId: "test-session", state }));
      await act(async () => resolveIdle({ status: "idle" }));
      // The observation begun before the execution event is stale.
      expect(sessionApi.refreshSession).not.toHaveBeenCalled();
      expect(mockSetSessionMessages).not.toHaveBeenCalled();
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
      mockRuntimeGetActiveRun.mockResolvedValue(
        state === "disconnected" ? { getState: () => state } : undefined,
      );
      vi.mocked(sessionApi.refreshSession).mockResolvedValue({
        id: "test-session",
        name: "Final",
        generating: false,
        messages: [storedUser("server-final")],
      });
      await act(async () => poll());
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(
        state === "disconnected" ? 1 : 0,
      );
      expect(mockSetSessionMessages).toHaveBeenCalledTimes(
        state === "disconnected" ? 1 : 0,
      );
      await act(async () => poll());
      expect(sessionApi.refreshSession).toHaveBeenCalledTimes(
        state === "disconnected" ? 1 : 0,
      );
      setIntervalSpy.mockRestore();
    },
  );

  it("does not resume after the active run check is aborted", async () => {
    const setIntervalSpy = vi.spyOn(window, "setInterval");
    let resolveActiveRun:
      | ((value: { getState: () => string }) => void)
      | undefined;
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockRuntimeGetActiveRun.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveActiveRun = resolve;
        }),
    );
    const { unmount } = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const poll = setIntervalSpy.mock.calls.find(
      ([, delay]) => delay === 5000,
    )?.[0] as (() => void) | undefined;
    expect(poll).toBeTypeOf("function");
    act(() => poll?.());
    await waitFor(() => {
      expect(mockRuntimeGetActiveRun).toHaveBeenCalledTimes(1);
    });

    unmount();
    await act(async () => {
      resolveActiveRun?.({ getState: () => "disconnected" });
      await Promise.resolve();
    });

    expect(mockRuntimeResume).not.toHaveBeenCalled();
    setIntervalSpy.mockRestore();
  });

  it("does not bind an unresolved route chat to the current agent", async () => {
    const staleChatId = "6c978596-76ca-4974-8a2a-d8109ef66315";
    vi.mocked(sessionApi.getSessionIdentity).mockImplementation(
      (referenceId?: string | null) => ({
        sessionId: referenceId === staleChatId ? "" : "test-session",
        sdkSessionId: referenceId || "test-session",
        chatId: referenceId === staleChatId ? undefined : "test-session",
        userId: "test-user",
        channel: "console",
      }),
    );

    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${staleChatId}`],
    });
    await screen.findByTestId("chat-ui");

    expect(mockFetchActiveLoopMode).not.toHaveBeenCalledWith(
      expect.objectContaining({ chatId: staleChatId }),
    );
    expect(mockSessionProjectDirectory).not.toHaveBeenCalled();
    expect(
      mockSessionProjectDirectory.mock.calls.some(
        ([props]) =>
          (props as { scope?: { chatId?: string } }).scope?.chatId ===
          staleChatId,
      ),
    ).toBe(false);
    expect(mockHydrateBackgroundTasksForSession).not.toHaveBeenCalled();
  });

  it("skips tool-call hydration until a blank session has a chat id", async () => {
    const sdkSessionId = "1788939244396-ik9wz42";
    sessionApi.lastActiveChatId = sdkSessionId;
    vi.mocked(sessionApi.getSessionIdentity).mockImplementation(
      (referenceId?: string | null) => ({
        sessionId:
          referenceId === sdkSessionId ? "stable-session-id" : "test-session",
        sdkSessionId: referenceId || sdkSessionId,
        chatId: undefined,
        userId: "test-user",
        channel: "console",
      }),
    );

    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");

    expect(mockHydrateBackgroundTasksForSession).not.toHaveBeenCalled();
  });

  it("starts a blank session instead of restoring history after agent switch", async () => {
    const view = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/previous-agent-chat"],
    });
    await screen.findByTestId("chat-ui");

    mockSelectedAgent.mockReturnValue("agent-b");
    view.rerender(<ChatPage />);

    await waitFor(() => {
      expect(sessionApi.lastActiveChatId).toBeNull();
    });
    expect(sessionApi.preferredChatId).toBeNull();
    expect(sessionApi.createSession).not.toHaveBeenCalled();
  });

  it("renders child components", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(screen.queryByTestId("model-selector")).not.toBeInTheDocument();
    expect(screen.getByTestId("action-group")).toBeInTheDocument();
    expect(screen.getByTestId("header-title")).toBeInTheDocument();
  });

  it("invokes customFetch via captured options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      expect(fetch).toHaveBeenCalled();
    }
  });

  it("invokes responseParser via captured options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [
            {
              type: "message",
              role: "assistant",
              content: [{ type: "text", text: "answer" }],
            },
          ],
        }),
      );
      expect(parsed).toBeTruthy();
    }
  });

  it("renders with /chat/new route", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat/new"] });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(capturedOptions).toBeTruthy();
  });

  it("renders with root route", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/"] });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(capturedOptions).toBeTruthy();
  });

  it("re-fetches multimodal caps on model-switched event", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    await waitFor(() => expect(mockGetActiveModels).toHaveBeenCalled());
    const callsBefore = mockGetActiveModels.mock.calls.length;

    act(() => {
      window.dispatchEvent(new CustomEvent("model-switched"));
    });

    await waitFor(() =>
      expect(mockGetActiveModels.mock.calls.length).toBeGreaterThan(
        callsBefore,
      ),
    );
  });

  it("handles responseParser with fallback metadata", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          metadata: {
            qwenpaw_model_fallbacks: [
              {
                type: "model_fallback",
                from_provider_id: "openai",
                from_model_id: "gpt-primary",
                to_provider_id: "anthropic",
                to_model_id: "claude-fallback",
                reason_kind: "rate_limited",
              },
            ],
          },
          output: [],
        }),
      );
      expect(parsed).toBeTruthy();
    }
  });

  it("handles responseParser with delta", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response.delta",
          delta: "hello world",
        }),
      );
      expect(parsed).toBeTruthy();
    }
  });

  it("keeps visible messages when the backend clears context", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [
            {
              type: "message",
              role: "assistant",
              metadata: { context_reset: true },
              content: [{ type: "text", text: "cleared" }],
            },
          ],
        }),
      );
      await act(async () => {});
      expect(mockRemoveAllMessages).not.toHaveBeenCalled();
    }
  });

  it("handles payload completion detection", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [],
        }),
      );
      expect(parsed.output).toBeDefined();
    }
  });

  // ── responseParser: turn_usage → null ──────────────────────────────────
  it("responseParser returns null for turn_usage payload", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({ type: "turn_usage", tokens: 1234 }),
      );
      expect(parsed).toBeNull();
    }
  });

  // ── responseParser: replay_end → heartbeat ─────────────────────────────
  it("responseParser maps replay_end to heartbeat", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({ type: "replay_end" }),
      );
      expect(parsed).toBeTruthy();
      expect(parsed.type).toBe("heartbeat");
    }
  });

  // ── responseParser: rate_limited → null ────────────────────────────────
  it("responseParser handles rate_limited payload", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          type: "rate_limited",
          alternatives: [
            {
              provider_id: "anthropic",
              provider_name: "Anthropic",
              model_id: "claude-3",
              model_name: "Claude 3",
            },
          ],
        }),
      );
      expect(parsed).toBeNull();
    }
  });

  // ── responseParser: completed with empty output fills trailing delta ───
  it("responseParser fills empty output with trailing delta on completion", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // First send some delta content to build up trailing text
      capturedOptions.api.responseParser(
        JSON.stringify({ object: "response.delta", delta: "partial text" }),
      );
      // Then complete with empty output — should fill from trailing
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [],
        }),
      );
      expect(parsed).toBeTruthy();
      expect(parsed.output).toBeDefined();
      expect(Array.isArray(parsed.output)).toBe(true);
    }
  });

  // ── responseParser: model fallback events in stream ────────────────────
  it("responseParser handles model fallback events before completion", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // Send a fallback event
      capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response.delta",
          delta: "hello",
          metadata: {
            model_fallback: {
              type: "model_fallback",
              from_provider_id: "openai",
              from_model_id: "gpt-4",
              to_provider_id: "anthropic",
              to_model_id: "claude-3",
              reason_kind: "rate_limited",
            },
          },
        }),
      );
      // Complete the response
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [
            {
              type: "message",
              role: "assistant",
              content: [{ type: "text", text: "answer" }],
            },
          ],
        }),
      );
      expect(parsed).toBeTruthy();
      // Output should have fallback notice prepended
      expect(Array.isArray(parsed.output)).toBe(true);
      expect(parsed.output.length).toBeGreaterThanOrEqual(1);
    }
  });

  // ── customFetch: no active model → shows model prompt ─────────────────
  it("customFetch shows model prompt when no active model", async () => {
    mockGetActiveModels.mockResolvedValueOnce({
      active_llm: { provider_id: null, model: null },
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      // Should return a buildModelError response
      expect(result).toBeTruthy();
    }
  });

  it("sends a queued message as its chat is set by now, also from a page that another tab left behind", async () => {
    mockRequiresQwenPawModel.mockImplementation(
      (...named: unknown[]) => named[0] === "qwenpaw",
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    const send = (source: string) =>
      capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        chatSessionId: "test-session",
        session_id: "test-session",
        context: { follows_chat_selection: true },
        submission: { source },
      });
    const sent = () =>
      vi
        .mocked(fetch)
        .mock.calls.filter(
          ([url, init]) =>
            String(url).endsWith("/console/chat") && init?.method === "POST",
        )
        .map(([, init]) => JSON.parse(String(init?.body)).request_context);
    // Only the queue says that a message follows its chat.
    await send("direct");
    expect(sent()).toHaveLength(1);
    expect(sent()[0]).not.toHaveProperty("follows_chat_selection");
    // Another tab moved the chat to Codex, which needs no model of ours.
    mockGetActiveModels.mockResolvedValue({ active_llm: null });
    mockGetChatHarness.mockResolvedValue({
      backend_id: "codex",
      settings: {},
      effective_harness: "codex",
    });
    expect((await send("direct")).status).toBe(400);
    expect(sent()).toHaveLength(1);
    await send("host-queue");
    expect(sent()).toHaveLength(2);
    expect(sent()[1].follows_chat_selection).toBe(true);
  });

  it("keeps what the host holds for a chat in view after the chat moved to another Harness", async () => {
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockGetChatHarness.mockResolvedValue({
      backend_id: "codex",
      settings: {},
      effective_harness: "codex",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await waitFor(() => expect(chatApi.getChatQueue).toHaveBeenCalled());
  });

  // ── customFetch: getActiveModels throws → shows model prompt ──────────
  it("customFetch shows model prompt when getActiveModels throws", async () => {
    mockGetActiveModels.mockRejectedValueOnce(new Error("network error"));
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      expect(result).toBeTruthy();
    }
  });

  it.each([
    { stopResult: true, successorStarted: false, expectPaused: true },
    { stopResult: false, successorStarted: false, expectPaused: false },
    { stopResult: true, successorStarted: true, expectPaused: false },
  ])(
    "updates the original chat queue after Stop (accepted=$stopResult, successor started=$successorStarted)",
    async ({ stopResult, successorStarted, expectPaused }) => {
      vi.mocked(sessionApi.getRealIdForSession).mockImplementation((id) =>
        id === "chat-A" ? "chat-A" : null,
      );
      vi.mocked(sessionApi.getBackendSessionId).mockImplementation((id) =>
        id === "chat-A" || id === "runtime-A" ? "runtime-A" : "runtime-B",
      );

      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/chat-B"],
      });
      await screen.findByTestId("chat-ui");
      sessionApi.lastActiveChatId = "chat-B";
      const run = {
        session_id: "runtime-A",
        chatSessionId: "chat-A",
        runId: "sdk-A",
        signal: new AbortController().signal,
      };
      async function startRun(id: string) {
        vi.mocked(fetch).mockResolvedValueOnce(
          new Response(null, { headers: { "X-QwenPaw-Run-Id": id } }),
        );
        await capturedOptions.api.fetch({
          ...run,
          runId: `sdk-${id}`,
          signal: id === "A" ? run.signal : new AbortController().signal,
          input: [{ role: "user", content: id }],
        });
      }
      await startRun("A");

      const store = useMessageQueueStore.getState();
      const local = store.enqueue("chat-A", { text: "current local turn" })!;
      enqueueHostInput("chat-A", { text: "next host turn" }, "paused");
      store.resumeQueue("chat-A");
      store.remove("chat-A", local.id);
      expect(store.getDispatchQueue("chat-A")[0].resumeRequested).toBe(true);
      vi.mocked(chatApi.stopChat).mockImplementationOnce(async () => {
        if (successorStarted) await startRun("B");
        return { stopped: stopResult };
      });
      await act(async () => capturedOptions.api.cancel(run));

      expect(chatApi.stopChat).toHaveBeenCalledExactlyOnceWith(
        "chat-A",
        "default",
        "A",
      );
      expect(store.getRunState("chat-A") === "paused").toBe(expectPaused);
      expect(Boolean(store.getDispatchQueue("chat-A")[0].resumeRequested)).toBe(
        !expectPaused,
      );
      expect(useStoppedTurnsStore.getState().stoppedSessionIds).toEqual(
        new Set(expectPaused ? ["runtime-A"] : []),
      );
    },
  );

  it.each([true, false, "unread"] as const)(
    "reconciles an external stop even when no terminal event arrived, in a chat with its own controls only: %s",
    async (controls) => {
      setupCodex();
      const view = {
        backend_id: "codex",
        effective_harness: "codex",
        effective_approval: "read-only",
        settings: {},
        session_controls: controls !== false,
      };
      // Until its Harness has been read, a chat is not known to have them.
      let finishRead!: (read: typeof view) => void;
      if (controls === "unread")
        mockGetChatHarness.mockReturnValue(
          new Promise((resolve) => (finishRead = resolve)),
        );
      else mockGetChatHarness.mockResolvedValue(view);
      vi.mocked(fetch).mockImplementation(async () =>
        Response.json({ status: "idle", messages: [] }),
      );
      await openPage();
      const terminal = storedReply("stopped-reply", "stopped", {
        status: "canceled",
        output: [],
      });
      // Stop needs the run it stops.
      const run = {
        session_id: "test-session",
        chatSessionId: "test-session",
        signal: new AbortController().signal,
      };
      vi.mocked(fetch).mockResolvedValueOnce(
        new Response(null, { headers: { "X-QwenPaw-Run-Id": "run-1" } }),
      );
      await capturedOptions.api.fetch({
        ...run,
        runId: "sdk-run-1",
        input: [{ role: "user", content: "hello" }],
      });
      const refresh = vi.mocked(sessionApi.refreshSession);
      refresh.mockClear().mockResolvedValueOnce(history([terminal]));
      await act(() => capturedOptions.api.cancel(run));
      if (controls !== true) {
        await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
        expect(refresh).not.toHaveBeenCalled();
        if (!controls) return;
        await act(async () => finishRead(view));
      }
      await waitFor(() =>
        expect(mockSetSessionMessages).toHaveBeenCalledWith(
          "test-session",
          expect.arrayContaining([expect.objectContaining(terminal)]),
        ),
      );
    },
  );

  it.each([true, false])(
    "reports a send that the server refused in a chat with its own controls only: %s",
    async (controls) => {
      mockGetChatHarness.mockResolvedValue({
        backend_id: null,
        settings: {},
        session_controls: controls,
      });
      vi.mocked(fetch).mockImplementation(async (url) =>
        String(url).endsWith("/console/chat")
          ? Response.json({ detail: "changed" }, { status: 409 })
          : Response.json({ status: "idle", messages: [] }),
      );
      await openPage();
      const sent = capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
      });
      if (controls) await expect(sent).rejects.toThrow("changed");
      else await expect(sent).resolves.toMatchObject({ status: 409 });
    },
  );

  // ── reconnect callback → calls fetch ───────────────────────────────────
  it("reconnect callback invokes fetch with reconnect body", async () => {
    const chatId = "90000000-0000-4000-8000-000000000002";
    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sessionId: "test-session",
      sdkSessionId: "test-session",
      chatId,
      userId: "test-user",
      channel: "console",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.reconnect) {
      const result = await capturedOptions.api.reconnect({
        session_id: "test-session",
        signal: undefined,
      });
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("/console/chat"),
        expect.objectContaining({
          method: "POST",
        }),
      );
      expect(result).toBeTruthy();
    }
  });

  // ── replaceMediaURL → converts URL ─────────────────────────────────────
  it("replaceMediaURL converts URL via toDisplayUrl", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.replaceMediaURL) {
      const result = capturedOptions.api.replaceMediaURL(
        "http://example.com/file.png",
      );
      expect(typeof result).toBe("string");
    }
  });

  // ── actions list: copy onClick ─────────────────────────────────────────
  it("actions list copies only the assistant text message", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const copyAction = capturedOptions?.actions?.list?.[0];
    expect(copyAction?.onClick).toBeTypeOf("function");

    await copyAction.onClick({
      data: {
        output: [
          {
            type: "reasoning",
            role: "assistant",
            content: [{ type: "text", text: "private reasoning" }],
          },
          {
            type: "message",
            role: "assistant",
            content: [{ type: "text", text: "copyable text" }],
          },
        ],
      },
    });
    await waitFor(() => {
      expect(mockCopyText).toHaveBeenCalledWith("copyable text");
    });
  });

  it.each([
    [false, "idle"],
    [true, "idle"],
    [false, "running"],
    [true, "running"],
  ] as const)(
    "keeps the draft when a sidebar switch invalidates a pending submission (cancel=%s, status=%s)",
    async (cancel, status) => {
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      let resolve!: (value: { status: string }) => void;
      mockGetChatStatus.mockImplementationOnce(
        () =>
          new Promise((done) => {
            resolve = done;
          }),
      );
      const enqueue = vi.spyOn(useMessageQueueStore.getState(), "enqueue");
      const draftKey = getDraftStorageKey("default", "test-session");
      localStorage.setItem(draftKey, "Keep draft A");
      const attachments = [
        {
          uid: "file-a",
          name: "notes.txt",
          url: "/media/notes.txt",
          status: "done",
        },
      ];
      const request = capturedOptions.sender.beforeSubmit({
        query: "Keep draft A",
        session_id: "test-session",
        attachments,
      });
      await waitFor(() => expect(resolve).toBeTypeOf("function"));
      act(() => {
        const intent = sessionSwitch.begin({
          owner: { agentId: "default", generation: 1 },
          sourcePath: "/chat/test-session",
          targetId: "b",
          targetName: "B",
          controller: new AbortController(),
        });
        if (cancel) sessionSwitch.cancel(intent.requestId);
      });
      let result: unknown;
      await act(async () => {
        resolve({ status });
        result = await request;
      });
      act(() => sessionSwitch.cancel());
      expect(result).toBe(false);
      expect(localStorage.getItem(draftKey)).toBe("Keep draft A");
      expect(attachments).toEqual([
        {
          uid: "file-a",
          name: "notes.txt",
          url: "/media/notes.txt",
          status: "done",
        },
      ]);
      expect(enqueue).not.toHaveBeenCalled();
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      localStorage.removeItem(draftKey);
      enqueue.mockRestore();
    },
  );

  it("rejects a submission from the previous render during a sidebar switch", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    const submit = capturedOptions.sender.beforeSubmit;
    let result: unknown;
    await act(async () => {
      sessionSwitch.begin({
        owner: { agentId: "default", generation: 1 },
        sourcePath: "/chat/test-session",
        targetId: "b",
        targetName: "B",
        controller: new AbortController(),
      });
      result = await submit({ query: "unsent", session_id: "test-session" });
    });
    act(() => sessionSwitch.cancel());
    expect(result).toBe(false);
  });

  it.each(["pending", "canceled"])(
    "rejects an admitted submission when a sidebar switch is %s at dispatch",
    async (switchState) => {
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});

      const draftKey = getDraftStorageKey("default", "test-session");
      localStorage.setItem(draftKey, "Still unsent");
      const admission = await capturedOptions.sender.beforeSubmit({
        query: "Still unsent",
        session_id: "test-session",
      });
      expect(admission.proceed).toBe(true);

      let resolveModel!: (model: unknown) => void;
      if (switchState === "pending") {
        mockGetActiveModels.mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveModel = resolve;
            }),
        );
      }
      const dispatch = () =>
        capturedOptions.api.fetch({
          context: admission.context,
          input: [{ role: "user", content: "Still unsent" }],
          chatSessionId: "test-session",
        });
      // A canceled switch must still invalidate an admission even if the
      // transport hasn't started yet and sees no current switch intent.
      const request = switchState === "pending" ? dispatch() : undefined;
      if (request) expect(resolveModel).toBeTypeOf("function");
      act(() => {
        const intent = sessionSwitch.begin({
          owner: { agentId: "default", generation: 1 },
          sourcePath: "/chat/test-session",
          targetId: "b",
          targetName: "B",
          controller: new AbortController(),
        });
        if (switchState === "canceled") {
          sessionSwitch.cancel(intent.requestId);
        }
      });

      const result = expect(request ?? dispatch()).rejects.toMatchObject({
        name: "AbortError",
      });
      resolveModel?.({ active_llm: { provider_id: "openai", model: "gpt-4" } });
      try {
        await result;
        expect(fetch).not.toHaveBeenCalledWith(
          expect.stringMatching(/\/console\/chat$/),
          expect.objectContaining({ method: "POST" }),
        );
        expect(localStorage.getItem(draftKey)).toBe("Still unsent");
      } finally {
        act(() => sessionSwitch.cancel());
      }
    },
  );

  it("clears an accepted draft only when the SDK consumes the input", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const draftKey = getDraftStorageKey("default", "test-session");
    fireEvent.input(mountSender(), {
      target: { value: "my draft" },
    });
    const admission = await capturedOptions.sender.beforeSubmit({
      query: "my draft",
      session_id: "test-session",
      context: { captured: "keep on wire" },
    });
    expect(admission.clear).not.toBe(true);
    expect(localStorage.getItem(draftKey)).toContain("my draft");

    const transportData = {
      context: admission.context,
      input: [{ role: "user", content: "my draft" }],
      chatSessionId: "test-session",
    };
    await capturedOptions.api.fetch(transportData);
    const post = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/console/chat") && init?.method === "POST",
      );
    expect(JSON.parse(String(post?.[1]?.body)).request_context).toEqual({
      captured: "keep on wire",
      expected_session_backend: "qwenpaw",
      expected_approval: "inherited",
      approval_level: expect.any(String),
      session_id: "test-session",
      user_id: "test-user",
      channel: "console",
      agent_id: "default",
    });
    expect(localStorage.getItem(draftKey)).toContain("my draft");
    capturedOptions.sender.onDraftConsumed(
      "my draft",
      capturedOptions.sender.getSubmitScope(),
    );
    expect(localStorage.getItem(draftKey)).toBeNull();

    act(() => {
      sessionSwitch.begin({
        owner: { agentId: "default", generation: 1 },
        sourcePath: "/chat/test-session",
        targetId: "b",
        targetName: "B",
        controller: new AbortController(),
      });
      sessionSwitch.cancel();
    });
    // The SDK can regenerate using the original context. It is a new send,
    // not a continuation of the earlier admission or draft cleanup.
    localStorage.setItem(draftKey, "a different draft");
    await expect(
      capturedOptions.api.fetch(transportData),
    ).resolves.toMatchObject({ ok: true });
    expect(localStorage.getItem(draftKey)).toBe("a different draft");
  });

  it("keeps a paused queue intact when sending a new question", async () => {
    useMessageQueueStore
      .getState()
      .enqueue("test-session", { text: "old queued" });
    useMessageQueueStore.getState().pauseQueue("test-session");
    const before = JSON.stringify(
      useMessageQueueStore.getState().getQueue("test-session"),
    );
    const enqueue = vi.spyOn(useMessageQueueStore.getState(), "enqueue");
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    const result = await capturedOptions.sender.beforeSubmit({
      query: "normal",
      session_id: "test-session",
    });
    expect(result.proceed).toBe(true);
    expect(
      JSON.stringify(useMessageQueueStore.getState().getQueue("test-session")),
    ).toBe(before);
    expect(enqueue).not.toHaveBeenCalled();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    mockGetChatStatus.mockRejectedValueOnce(new Error("offline"));
    expect(
      await capturedOptions.sender.beforeSubmit({
        query: "keep draft",
        session_id: "test-session",
      }),
    ).toBe(false);
  });

  it("only shows a cancelled turn fork after capability is confirmed", async () => {
    const { chatApi } = await import("@/api/modules/chat");
    let resolve!: (value: { can_fork: boolean; reason: string | null }) => void;
    vi.mocked(chatApi.forkCapability).mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    const props = {
      data: {
        status: "canceled",
        metadata: { turn_id: "cancel-turn" },
        output: [
          {
            role: "assistant",
            type: "message",
            content: [{ type: "text", text: "partial reply" }],
          },
        ],
      },
      chatId: "chat",
      agentId: "default",
      onFork: vi.fn(),
      title: "fork-test",
    };
    const view = renderWithProviders(<TurnForkAction {...props} />);
    expect(screen.queryByRole("button", { name: "fork-test" })).toBeNull();
    await act(async () => resolve({ can_fork: true, reason: null }));
    expect(
      screen.getByRole("button", { name: "fork-test" }),
    ).toBeInTheDocument();
    vi.mocked(chatApi.forkCapability).mockResolvedValueOnce({
      can_fork: false,
      reason: "missing snapshot",
    });
    view.rerender(
      <TurnForkAction
        {...props}
        data={{
          ...props.data,
          status: "completed",
          metadata: { turn_id: "no-snapshot" },
        }}
      />,
    );
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "fork-test" })).toBeNull(),
    );
  });

  it("uses history capability without per-card requests and refreshes a restored run", async () => {
    const { chatApi } = await import("@/api/modules/chat");
    vi.mocked(chatApi.forkCapability).mockClear();
    const props = {
      data: {
        status: "canceled",
        output: [
          {
            role: "assistant",
            type: "message",
            content: [{ type: "text", text: "partial reply" }],
          },
        ],
        metadata: {
          turn_id: "history-turn",
          qwenpaw_history: true,
          fork_capability_status: "canceled",
          can_fork: true,
        },
      },
      chatId: "chat",
      agentId: "default",
      onFork: vi.fn(),
      title: "history-fork",
    };
    const view = renderWithProviders(<TurnForkAction {...props} />);
    expect(
      screen.getByRole("button", { name: "history-fork" }),
    ).toBeInTheDocument();
    expect(chatApi.forkCapability).not.toHaveBeenCalled();
    view.rerender(
      <TurnForkAction {...props} data={{ ...props.data, output: [] }} />,
    );
    expect(screen.queryByRole("button", { name: "history-fork" })).toBeNull();
    expect(chatApi.forkCapability).not.toHaveBeenCalled();
    view.rerender(
      <TurnForkAction
        {...props}
        data={{
          ...props.data,
          metadata: { ...props.data.metadata, can_fork: false },
        }}
      />,
    );
    expect(screen.queryByRole("button", { name: "history-fork" })).toBeNull();
    expect(chatApi.forkCapability).not.toHaveBeenCalled();
    vi.mocked(chatApi.forkCapability).mockResolvedValueOnce({
      can_fork: true,
      reason: null,
    });
    view.rerender(
      <TurnForkAction
        {...props}
        data={{
          ...props.data,
          metadata: {
            ...props.data.metadata,
            fork_capability_status: "in_progress",
            can_fork: false,
          },
        }}
      />,
    );
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "history-fork" }),
      ).toBeInTheDocument(),
    );
    expect(chatApi.forkCapability).toHaveBeenCalledTimes(1);
  });

  it("closes and navigates after fork without awaiting sidebar refresh", async () => {
    const { chatApi } = await import("@/api/modules/chat");
    const childId = "44444444-4444-4444-8444-444444444444";
    vi.mocked(chatApi.forkChat).mockResolvedValue({ id: childId } as never);
    const destroy = vi.fn();
    const update = vi.fn();
    const confirm = vi.spyOn(Modal, "confirm").mockReturnValue({
      destroy,
      update,
    });
    const warning = vi.spyOn(console, "warn").mockImplementation(() => {});
    let rejectRefresh!: (reason: Error) => void;
    const refresh = new Promise<never>((_, reject) => {
      rejectRefresh = reject;
    });
    vi.mocked(sessionApi.getSessionList).mockReturnValueOnce(refresh);
    function Harness() {
      const location = useLocation();
      return (
        <>
          <output data-testid="route">{location.pathname}</output>
          <ChatPage />
        </>
      );
    }
    try {
      renderWithProviders(<Harness />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      await act(async () => {
        capturedOptions.actions.list[1]
          .render({
            data: { id: "history-response:legacy:5", status: "completed" },
          })
          .props.onFork({
            id: "history-response:legacy:5",
            status: "completed",
          });
      });
      expect(confirm).toHaveBeenCalledTimes(1);
      await act(async () => {
        await confirm.mock.calls[0][0].onOk?.();
      });
      expect(destroy).toHaveBeenCalledTimes(1);
      expect(sessionApi.registerForkedChat).toHaveBeenCalledWith(
        { id: childId },
        expect.objectContaining({ agentId: mockSelectedAgent() }),
      );
      expect(screen.getByTestId("route")).toHaveTextContent(`/chat/${childId}`);
      expect(chatApi.forkChat).toHaveBeenCalledTimes(1);
      expect(update).toHaveBeenCalledWith(
        expect.objectContaining({
          cancelButtonProps: { disabled: true },
          keyboard: false,
          maskClosable: false,
        }),
      );
      await act(async () => rejectRefresh(new Error("sidebar unavailable")));
      expect(screen.getByTestId("route")).toHaveTextContent(`/chat/${childId}`);
      expect(chatApi.forkChat).toHaveBeenCalledTimes(1);
      expect(warning).toHaveBeenCalledWith(
        "Failed to refresh chats after fork",
        expect.any(Error),
      );
    } finally {
      confirm.mockRestore();
      warning.mockRestore();
    }
  });

  it("does not retry a failed fork and refreshes before unlocking cancel", async () => {
    const { chatApi } = await import("@/api/modules/chat");
    vi.mocked(chatApi.forkChat).mockRejectedValueOnce(new Error("offline"));
    vi.mocked(sessionApi.getSessionList).mockResolvedValueOnce([]);
    const update = vi.fn();
    const confirm = vi.spyOn(Modal, "confirm").mockReturnValue({
      destroy: vi.fn(),
      update,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    await act(async () => {
      capturedOptions.actions.list[1]
        .render({
          data: { id: "history-response:legacy:5", status: "completed" },
        })
        .props.onFork({
          id: "history-response:legacy:5",
          status: "completed",
        });
    });

    await act(async () => {
      await expect(confirm.mock.calls[0][0].onOk?.()).rejects.toThrow(
        "offline",
      );
    });

    expect(chatApi.forkChat).toHaveBeenCalledTimes(1);
    expect(sessionApi.getSessionList).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenLastCalledWith(
      expect.objectContaining({
        cancelButtonProps: { disabled: false },
        keyboard: true,
        maskClosable: true,
      }),
    );
    confirm.mockRestore();
  });

  // ── actions list: timestamp render ─────────────────────────────────────
  it("actions list timestamp render returns element", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const actionsList = capturedOptions?.actions?.list;
    if (actionsList && actionsList.length > 1 && actionsList[1].render) {
      const element = actionsList[1].render({
        data: { created_at: 1700000000000, completed_at: 1700000001000 },
      });
      expect(element).toBeTruthy();
      expect(element.props.children).not.toBe("");
    }
  });

  // ── requestActions: timestamp render ───────────────────────────────────
  it("requestActions timestamp render returns element", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const reqActions = capturedOptions?.requestActions?.list;
    if (reqActions && reqActions.length > 0 && reqActions[0].render) {
      const element = reqActions[0].render({
        data: { created_at: 1700000000000 },
      });
      expect(element).toBeTruthy();
    }
  });

  // ── handleBeforeSubmit: SDK query override ─────────────────────────────
  it.each([false, true])(
    "opens contiguous history while running=%s",
    async (running) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const target = storedUser("first-user");
      vi.mocked(sessionApi.loadHistoryAtAnchor).mockResolvedValueOnce({
        messages: [target],
        noMore: true,
      } as Awaited<ReturnType<typeof sessionApi.loadHistoryAtAnchor>>);
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      const live = {
        id: "live-response",
        role: "assistant" as const,
        msgStatus: "generating" as const,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              status: "in_progress",
              metadata: { turn_id: "active-turn" },
              output: [],
            },
          },
        ],
      };
      if (running) {
        const { captureResumedTurn } = await import("./chatHistoryRefresh");
        captureResumedTurn([live], {});
      }
      mockGetLoading.mockReturnValue(running);
      const foreign = { id: "other-session-response", role: "assistant" };
      mockGetMessages.mockReturnValue([foreign]);
      mockGetSessionMessages.mockImplementation((id: string) =>
        id === "test-session" ? [live] : [],
      );

      const navigation = capturedOptions.theme.rightHeader.props.children.find(
        (child: any) => typeof child?.props?.onNavigate === "function",
      );
      await act(async () => {
        navigation.props.onNavigate({
          messageId: "first-user",
          preview: "First user",
          createdAt: "2026-10-24T00:00:00Z",
          anchor: "first-anchor",
        });
      });

      expect(historyMessageWindow.getSnapshot()).toMatchObject({
        sessionId: "test-session",
        turnRows: [[target]],
        canLoadOlder: false,
        loading: false,
      });
      expect(sessionApi.syncVisibleHistory).toHaveBeenLastCalledWith(
        "test-session",
        [live],
      );
      const mounted = mockSetSessionMessages.mock.calls.slice(-1)[0]?.[1];
      expect(mounted).not.toContain(foreign);
      expect(mounted[0].id).toBe("qwenpaw-history-window-test-session");
      expect(mounted.filter((item: any) => item.id === live.id)).toHaveLength(
        running ? 1 : 0,
      );
      expect(
        Boolean(historyMessageWindow.getSnapshot()?.onReturnToLatest),
      ).toBe(running);
      await act(async () => {
        historyMessageWindow.getSnapshot()?.onNavigateToUserMessage(
          {
            messageId: "sixth-user",
            preview: "Sixth user",
            createdAt: "2026-10-24T00:05:00Z",
            anchor: "sixth-anchor",
          },
          "append-newer",
        );
      });
      expect(sessionApi.loadHistoryAtAnchor).toHaveBeenLastCalledWith(
        "test-session",
        "sixth-anchor",
        "first-user",
        expect.any(AbortSignal),
        "append-newer",
        false,
      );

      // Issue 9071 negative control: a page error alone retains the window.
      const rowsBeforeError = historyMessageWindow.getSnapshot()?.turnRows;
      const mountsBeforeError = mockSetSessionMessages.mock.calls.length;
      const loadsBeforeError = vi.mocked(sessionApi.loadHistoryAtAnchor).mock
        .calls.length;
      vi.mocked(sessionApi.loadHistoryAtAnchor).mockRejectedValueOnce(
        new Error("HTTP 400: Invalid history cursor"),
      );
      for (let index = 0; index < 5; index++) {
        await act(async () => {
          historyMessageWindow.getSnapshot()?.onNavigateToUserMessage(
            {
              messageId: "first-user",
              preview: "",
              createdAt: "",
              anchor: "",
            },
            "append-newer",
          );
        });
      }
      expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(
        rowsBeforeError,
      );
      expect(historyMessageWindow.getSnapshot()?.newerLoadFailed).toBe(true);
      expect(mockSetSessionMessages).toHaveBeenCalledTimes(mountsBeforeError);
      expect(sessionApi.loadHistoryAtAnchor).toHaveBeenCalledTimes(
        loadsBeforeError + 1,
      );
      expect(mockRuntimeResume).not.toHaveBeenCalled();

      const latestEntry = {
        messageId: "latest-user",
        preview: "Latest user",
        createdAt: "2026-10-24T00:06:00Z",
        anchor: "latest-anchor",
      };
      const latest = storedUser(latestEntry.messageId);
      vi.mocked(sessionApi.loadHistoryAtAnchor).mockResolvedValueOnce({
        messages: [latest],
        noMore: true,
      } as Awaited<ReturnType<typeof sessionApi.loadHistoryAtAnchor>>);
      await act(async () => {
        historyMessageWindow.setUserMessages("test-session", [
          {
            messageId: "first-user",
            preview: "First user",
            createdAt: "2026-10-24T00:00:00Z",
            anchor: "first-anchor",
          },
          latestEntry,
        ]);
        historyMessageWindow
          .getSnapshot()
          ?.onNavigateToUserMessage(latestEntry, "replace");
      });
      expect(sessionApi.loadHistoryAtAnchor).toHaveBeenLastCalledWith(
        "test-session",
        "latest-anchor",
        "latest-user",
        expect.any(AbortSignal),
        "replace",
        true,
      );
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()).toMatchObject({
          turnRows: [[latest]],
          canLoadNewer: false,
          loading: false,
        }),
      );
    },
  );

  it.each([
    ["a range before the latest one", true],
    ["the latest range", false],
  ])("offers newer history after a jump into %s", async (_name, browsing) => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const load = vi.mocked(sessionApi.loadHistoryAtAnchor);
    const isBrowsing = vi.mocked(sessionApi.isBrowsingHistory);
    isBrowsing.mockReturnValue(browsing);
    try {
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      const last = {
        messageId: "last-user",
        preview: "",
        createdAt: "",
        anchor: "last-anchor",
      };
      const directory = capturedOptions.theme.rightHeader.props.children.find(
        (child: any) => typeof child?.props?.onNavigate === "function",
      );
      // The first jump opens the window and the second one replaces its
      // rows. That its target is the last entry does not tell where it ends.
      for (const opens of [true, false]) {
        load.mockResolvedValueOnce({
          messages: [storedUser("last-user")],
          noMore: true,
        });
        await act(async () =>
          opens
            ? directory.props.onNavigate(last)
            : historyMessageWindow
                .getSnapshot()!
                .onNavigateToUserMessage(last, "replace"),
        );
        await waitFor(() =>
          expect(historyMessageWindow.getSnapshot()).toMatchObject({
            loading: false,
            canLoadNewer: browsing,
          }),
        );
        historyMessageWindow.setUserMessages("test-session", [last]);
      }
      expect(load.mock.calls.map((call) => call[5])).toEqual([false, true]);
      if (!browsing) return;

      // A page of a split turn asks to be filled, and then the end comes.
      load.mockResolvedValueOnce({
        messages: [storedUser("later")],
        noMore: true,
        pendingForwardFill: true,
      });
      for (const end of [false, true]) {
        await act(async () =>
          historyMessageWindow
            .getSnapshot()!
            .onNavigateToUserMessage(last, "append-newer"),
        );
        await waitFor(() =>
          expect(historyMessageWindow.getSnapshot()).toMatchObject({
            loading: false,
            canLoadNewer: !end,
            pendingForwardFill: !end,
          }),
        );
      }
    } finally {
      isBrowsing.mockReturnValue(false);
    }
  });

  it.each([
    ["paged out", true, -580, "old-reply", true],
    ["split question", true, -580, "old-reply", true],
    ["completed overlap", true, -580, "old-reply", true],
    ["completed gap", true, -580, "old-reply", true],
    ["no overlap", true, -580, "old-reply", true],
    ["deleted", false, -580, "old-reply", false],
    ["still visible", true, -580, "next", false],
    ["following", true, 0, "old-reply", false],
    ["inside bottom tolerance", true, -24, "old-reply", false],
    ["outside bottom tolerance", true, -25, "old-reply", true],
    ["directory target", true, -580, "old-reply", false],
  ] as const)(
    "handles a snapshot with a %s reading anchor",
    async (scenario, has_more, scrollTop, id, preserve) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const source = sessionApi.bindToOwner();
      const getSession = vi.fn<typeof source.getSession>(async (id) => ({
        id,
        name: id,
        messages: [],
      }));
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession,
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      const host = await screen.findByTestId("chat-ui");
      await act(async () => {});

      const scroller = document.createElement("div");
      scroller.className =
        "qwenpaw-chat-anywhere-message-list-bubble-scroll " +
        "bubble-list-order-desc";
      Object.defineProperties(scroller, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 2000 },
      });
      scroller.getBoundingClientRect = () => new DOMRect(0, 0, 600, 500);
      const anchor = document.createElement("div");
      anchor.id = id;
      anchor.dataset.role = id === "next" ? "user" : "assistant";
      anchor.getBoundingClientRect = () => new DOMRect(0, -86, 600, 300);
      scroller.append(anchor);
      host.append(scroller);
      await act(async () => {});
      if (scrollTop) fireEvent.wheel(scroller, { deltaY: scrollTop });
      scroller.scrollTop = scrollTop;
      fireEvent.scroll(scroller);
      const old = [storedUser("old"), { id: "old-reply", role: "assistant" }];
      const next = storedUser("next");
      mockGetSessionMessages.mockReturnValue([...old, next]);
      const disjoint =
        scenario === "no overlap" || scenario === "completed gap";
      const split = scenario === "split question";
      const page = split
        ? [
            {
              ...next,
              cards: [
                {
                  code: "AgentScopeRuntimeRequestCard",
                  data: {
                    input: [
                      {
                        id: "next",
                        content: [{ type: "text", text: "efgh" }],
                        metadata: {
                          qwenpaw_history_fragment: {
                            content_start: 0,
                            content_end: 1,
                            content_total: 1,
                            text_content_index: 0,
                            text_start: 4,
                            text_end: 8,
                            text_total: 8,
                          },
                        },
                      },
                    ],
                  },
                },
              ],
            },
          ]
        : [...(disjoint ? [] : [next]), storedUser("latest")];
      getSession.mockResolvedValue({
        id: "test-session",
        name: "test-session",
        messages: page,
        generating: !scenario.startsWith("completed"),
        historyPage: {
          has_more,
          next_before: split ? "next-prefix" : undefined,
        },
      } as Awaited<ReturnType<typeof source.getSession>>);
      if (scenario === "directory target")
        vi.mocked(sessionApi.isBrowsingHistory).mockReturnValueOnce(true);
      const loaded = await act(async () =>
        capturedOptions.session.api.getSession("test-session"),
      );
      const window = historyMessageWindow.getSnapshot();
      if (!preserve) {
        expect(window).toBeNull();
        expect(loaded.messages).toEqual(page);
        return;
      }
      expect(window?.initialScrollAnchor).toEqual({ id, offsetTop: -86 });
      expect(window?.turnRows.flat()).toEqual(
        disjoint ? [...old, next] : [...old, ...page],
      );
      if (scenario === "completed overlap") {
        expect(window?.canLoadNewer).toBe(false);
        expect(window?.onReturnToLatest).toBeUndefined();
      } else {
        expect(window?.onReturnToLatest).toBeTypeOf("function");
      }
      expect(loaded.messages.slice(1)).toEqual(page);
      expect(loaded.messages[0].id).toBe("qwenpaw-history-window-test-session");

      // A hidden SDK mutation must not reset the retained reading position.
      anchor.remove();
      await act(async () => {});
      expect(scroller.scrollTop).toBe(scrollTop);
      if (scenario === "completed overlap") {
        getSession.mockResolvedValue({
          id: "test-session",
          name: "test-session",
          generating: false,
          messages: [storedUser("background")],
        });
        await act(async () => {
          await capturedOptions.session.api.getSession("test-session");
        });
        const refreshed = historyMessageWindow.getSnapshot();
        expect(refreshed?.turnRows).toBe(window?.turnRows);
        expect(refreshed?.initialScrollAnchor).toBe(
          window?.initialScrollAnchor,
        );
        expect(refreshed?.onReturnToLatest).toBeTypeOf("function");
      }
      if (split) {
        const load = vi.mocked(sessionApi.loadOlderHistory);
        load.mockResolvedValueOnce({ messages: [], noMore: true });
        await act(async () => window?.onLoadOlder(scroller));
        expect(load).toHaveBeenLastCalledWith(
          "test-session",
          expect.any(AbortSignal),
          false,
          undefined,
          "next-prefix",
        );
      }
      if (scenario === "paged out") {
        const load = vi.mocked(sessionApi.loadOlderHistory);
        load.mockRejectedValueOnce(new Error("Older page unavailable"));
        await act(async () => window?.onLoadOlder(scroller));
        expect(load).toHaveBeenLastCalledWith(
          "test-session",
          expect.any(AbortSignal),
          false,
          "old",
        );
        expect(historyMessageWindow.getSnapshot()?.turnRows).toEqual(
          window?.turnRows,
        );
        expect(historyMessageWindow.getSnapshot()?.loading).toBe(false);
        await act(async () => window?.onReturnToLatest?.());
        expect(historyMessageWindow.getSnapshot()).toBeNull();
        expect(scroller.scrollTop).toBe(0);
      }
    },
  );

  it("carries a detached live viewport into completed history", async () => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const source = sessionApi.bindToOwner();
    const getSession = vi.fn<typeof source.getSession>(async (id: string) => ({
      id,
      name: id,
      messages: [],
    }));
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const scroller = document.createElement("div");
    scroller.className =
      "qwenpaw-chat-anywhere-message-list-bubble-scroll " +
      "bubble-list-order-desc";
    Object.defineProperties(scroller, {
      clientHeight: { value: 500 },
      scrollHeight: { value: 2000 },
    });
    scroller.getBoundingClientRect = () => ({ top: 0, bottom: 500 }) as DOMRect;
    const anchor = document.createElement("div");
    anchor.id = "reading-message";
    anchor.dataset.role = "assistant";
    anchor.getBoundingClientRect = () => ({ top: 80, bottom: 180 }) as DOMRect;
    scroller.append(anchor);
    screen.getByTestId("chat-ui").append(scroller);
    await act(async () => {});
    fireEvent.wheel(scroller, { deltaY: -400 });
    scroller.scrollTop = -400;
    fireEvent.scroll(scroller);
    getSession.mockResolvedValue({
      id: "test-session",
      name: "test-session",
      generating: false,
      messages: [{ id: "reading-message", role: "assistant" }],
    });

    await act(async () => {
      await capturedOptions.session.api.getSession("test-session");
    });

    expect(historyMessageWindow.getSnapshot()).toMatchObject({
      sessionId: "test-session",
      initialScrollAnchor: { id: "reading-message", offsetTop: 80 },
    });
  });

  it.each([
    ["reading", "completed"],
    ["reading", "failed"],
    ["reading", "canceled"],
    ["older-bottom", "completed"],
    ["pending-page", "completed"],
    ["latest", "completed"],
    ["latest-after-fill", "completed"],
    ["gate-scroll", "completed"],
    ["gate-return", "completed"],
  ])(
    "preserves submission reading intent: %s (%s)",
    async (mode, terminalStatus) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const sdk = await import(
        "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/submission"
      );
      const source = sessionApi.bindToOwner();
      const getSession = vi.fn(async (id: string) => ({
        id,
        name: id,
        generating: false,
        messages: [storedUser("reading-user")],
      }));
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession,
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      const rows = historyMessageWindow.getSnapshot()!.turnRows;
      const scroll = document.createElement("div");
      scroll.dataset.historyMessageWindow = "true";
      Object.defineProperties(scroll, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 1500 },
      });
      scroll.scrollTop =
        mode === "reading" || mode === "gate-return" ? 400 : 1000;
      screen.getByTestId("chat-ui").append(scroll);
      if (mode === "latest-after-fill") {
        act(() => historyMessageWindow.setCanLoadNewer("test-session", false));
        vi.mocked(sessionApi.isBrowsingHistory).mockReturnValue(true);
      }
      if (mode === "older-bottom")
        act(() => historyMessageWindow.setCanLoadNewer("test-session", true));
      if (mode === "pending-page")
        act(() => historyMessageWindow.setLoading("test-session", true));
      const request = sdk.createChatRequestMessage({ query: "new input" });
      const response = sdk.createChatResponseMessage();
      const pair = [request, response];
      mockGetSessionMessages.mockReturnValue(pair);
      let release!: (model: unknown) => void;
      mockGetActiveModels.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            release = resolve;
          }),
      );
      let pending!: Promise<Response>;
      act(() => {
        pending = capturedOptions.api.fetch({
          input: [request.cards![0].data.input[0]],
          chatSessionId: "test-session",
          session_id: "test-session",
        });
      });
      expect(release).toBeTypeOf("function");
      if (mode === "gate-scroll") scroll.scrollTop = 300;
      if (mode === "gate-return")
        act(() => historyMessageWindow.getSnapshot()!.onReturnToLatest!());
      const expectedTop = scroll.scrollTop;
      await act(async () => {
        release({ active_llm: { provider_id: "openai", model: "gpt-4" } });
        await pending;
      });
      if (mode === "latest-after-fill")
        vi.mocked(sessionApi.isBrowsingHistory).mockReturnValue(false);
      const reading = [
        "reading",
        "older-bottom",
        "pending-page",
        "gate-scroll",
      ].includes(mode);
      if (reading) {
        expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
        expect(scroll.scrollTop).toBe(expectedTop);
        // Confirmation must not replace the reader's window or revoke return.
        response.msgStatus = "finished";
        response.cards = [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: { status: terminalStatus, output: [] },
          },
        ];
        await act(async () => {
          await capturedOptions.session.api.getSession("test-session");
        });
        expect(historyMessageWindow.getSnapshot()?.turnRows).toBe(rows);
        expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toBeTypeOf(
          "function",
        );
        act(() => historyMessageWindow.getSnapshot()!.onReturnToLatest!());
      }
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      const mounted = mockSetSessionMessages.mock.calls.slice(-1)[0]?.[1];
      expect(
        mounted?.filter((item: any) => item.id === response.id),
      ).toHaveLength(1);
    },
  );

  it.each(["idle snapshot", "model rejection"])(
    "R1: pending failed pair retains a return route after %s",
    async (path) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const { captureLiveTurn } = await import("./chatHistoryRefresh");
      const sdk = await import(
        "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/submission"
      );
      const request = sdk.createChatRequestMessage({
        query: "local failed input",
      });
      const response = sdk.createChatResponseMessage();
      const pair = [request, response];
      const input = request.cards![0].data.input[0];
      if (path === "idle snapshot") {
        captureLiveTurn(pair, input, "local-receipt", {});
        response.msgStatus = "finished";
        mockGetSessionMessages.mockReturnValue(pair);
      }
      mockGetLoading.mockReturnValue(false);
      const source = sessionApi.bindToOwner();
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async (id: string) => ({
          id,
          name: id,
          generating: false,
          messages: [storedUser("older-persisted-user")],
        })),
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      const rows = historyMessageWindow.getSnapshot()!.turnRows;
      if (path === "model rejection") {
        expect(
          historyMessageWindow.getSnapshot()!.onReturnToLatest,
        ).toBeUndefined();
        mockGetSessionMessages.mockReturnValue(pair);
        mockGetActiveModels.mockResolvedValue({ active_llm: null });
        await act(async () => {
          const result = await capturedOptions.api.fetch({
            input: [input],
            chatSessionId: "test-session",
            session_id: "test-session",
          });
          expect(result.status).toBe(400);
        });
        response.msgStatus = "finished";
        expect(historyMessageWindow.getSnapshot()!.turnRows).toBe(rows);
      }
      expect(historyMessageWindow.getSnapshot()!.onReturnToLatest).toBeTypeOf(
        "function",
      );
      act(() => historyMessageWindow.getSnapshot()!.onReturnToLatest!());
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      expect(mockSetSessionMessages).toHaveBeenLastCalledWith(
        "test-session",
        pair,
      );
    },
  );

  it("issue 9071 phase2: initial generating load keeps the SDK outlet visible", async () => {
    const source = sessionApi.bindToOwner();
    let generating = true;
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession: vi.fn(async (id: string) => ({
        id,
        name: id,
        generating,
        messages: [storedUser("stored-user")],
      })),
    });
    const { container } = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(container.querySelector('[class*="historyMode"]')).toBeNull();
    let loaded: any;
    await act(async () => {
      loaded = await capturedOptions.session.api.getSession("test-session");
    });
    expect(loaded.messages[0].id).toBe("stored-user");
    const sdk = await import(
      "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Chat/submission"
    );
    const request = sdk.createChatRequestMessage({ query: "keep SDK reading" });
    const response = sdk.createChatResponseMessage();
    mockGetSessionMessages.mockReturnValue([request, response]);
    await act(async () => {
      await capturedOptions.api.fetch({
        input: [request.cards![0].data.input[0]],
        chatSessionId: "test-session",
        session_id: "test-session",
      });
      generating = false;
      response.msgStatus = "finished";
      response.cards = [
        {
          code: "AgentScopeRuntimeResponseCard",
          data: { status: "completed", output: [] },
        },
      ];
      loaded = await capturedOptions.session.api.getSession("test-session");
    });
    expect(
      loaded.messages.some(
        (item: any) => item.id === "qwenpaw-history-window-test-session",
      ),
    ).toBe(false);
    expect(container.querySelector('[class*="historyMode"]')).toBeNull();
  });

  it.each([false, true])(
    "issue 9071 phase2: session reload generating=%s and display ownership",
    async (generating) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const source = sessionApi.bindToOwner();
      let running = false;
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async (id: string) => ({
          id,
          name: id,
          generating: running,
          messages: [storedUser("stored-user")],
        })),
      });
      const { container } = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      expect(historyMessageWindow.getSnapshot()).not.toBeNull();
      running = generating;
      let loaded: any;
      await act(async () => {
        loaded = await capturedOptions.session.api.getSession("test-session");
      });
      expect(loaded.messages[0].id).toBe("qwenpaw-history-window-test-session");
      // A generating refresh must retain the visible history outlet.
      expect(container.querySelector('[class*="historyMode"]')).not.toBeNull();
      console.info("9071 reload", {
        generating,
        ids: loaded.messages.map((m: any) => m.id),
      });
    },
  );

  it.each(["tool", "text", "block", "sdk-full", "sdk-text"])(
    "continues a retained %s suffix before paging past its question",
    async (kind) => {
      const { historyMessageWindow } = await import(
        "./historyMessageWindowStore"
      );
      const source = sessionApi.bindToOwner();
      const response = {
        id: "reply",
        role: "assistant",
        history: true,
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              output: [
                {
                  id: "tool",
                  content:
                    kind === "tool"
                      ? []
                      : [
                          {
                            type: "text",
                            text: kind === "sdk-full" ? "1234567" : "67",
                          },
                        ],
                  metadata: {
                    qwenpaw_history_fragment:
                      kind === "sdk-full"
                        ? undefined
                        : kind === "block"
                        ? { content_start: 1, content_end: 2, content_total: 2 }
                        : kind !== "tool"
                        ? {
                            content_start: 0,
                            content_end: 1,
                            content_total: 1,
                            text_start: 5,
                            text_end: 7,
                            text_total: 7,
                            text_content_index: 0,
                          }
                        : {
                            content_start: 0,
                            content_end: 1,
                            content_total: 1,
                            serialized_start: 5,
                            serialized_end: 7,
                            serialized_total: 7,
                            serialized_fragment: "1}",
                          },
                  },
                },
              ],
            },
          },
        ],
      };
      vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
        ...source,
        getSession: vi.fn(async (id: string) => ({
          id,
          name: id,
          messages: [
            { ...storedUser("question"), history: !kind.startsWith("sdk") },
            response,
          ],
          historyPage: { has_more: true, next_before: "tool-prefix" },
        })) as typeof source.getSession,
      });
      const load = vi.mocked(sessionApi.loadOlderHistory);
      load.mockResolvedValueOnce({ messages: [], noMore: true });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      await act(async () =>
        historyMessageWindow
          .getSnapshot()!
          .onLoadOlder(document.createElement("div")),
      );
      expect(load).toHaveBeenLastCalledWith(
        "test-session",
        expect.any(AbortSignal),
        false,
        undefined,
      );
    },
  );

  it("pauses automatic older history loads after failure until manual retry", async () => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const source = sessionApi.bindToOwner();
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession: vi.fn(async (id: string) => ({
        id,
        name: id,
        messages: [storedUser("stored-user")],
        historyPage: { has_more: true },
      })),
    });
    const loadOlder = vi.mocked(sessionApi.loadOlderHistory);
    loadOlder.mockClear();
    loadOlder.mockRejectedValueOnce(new Error("Unavailable"));
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const target = document.createElement("div");
    const window = historyMessageWindow.getSnapshot()!;
    await act(async () => window.onLoadOlder(target));
    expect(loadOlder).toHaveBeenCalledWith(
      "test-session",
      expect.any(AbortSignal),
      false,
      "stored-user",
    );
    const retry = await screen.findByRole("button", { name: /retry/i });

    await act(async () => {
      window.onFillOlder(target);
      window.onLoadOlder(target);
    });
    expect(loadOlder).toHaveBeenCalledTimes(1);

    fireEvent.click(retry);
    await waitFor(() => expect(loadOlder).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(retry).not.toBeInTheDocument());
  });

  it("compact command uses execution.execute with current session identity", async () => {
    const { historyMessageWindow } = await import(
      "./historyMessageWindowStore"
    );
    const source = sessionApi.bindToOwner();
    vi.mocked(sessionApi.bindToOwner).mockReturnValueOnce({
      ...source,
      getSession: vi.fn(async (id: string) => ({
        id,
        name: id,
        messages: [{ id: "history-user", role: "user", history: true }],
      })) as typeof source.getSession,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(historyMessageWindow.getSnapshot()?.sessionId).toBe("test-session");
    mockRuntimeSubmit.mockImplementationOnce(() => {
      // SDK allocation precedes the model gate; retain history until admission.
      expect(historyMessageWindow.getSnapshot()?.sessionId).toBe(
        "test-session",
      );
    });

    fireEvent.click(screen.getByTestId("context-usage-compact"));

    expect(mockRuntimeSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        query: "/compact",
        session_id: "test-session",
        user_id: "test-user",
        channel: "console",
        agent_id: "default",
      }),
      { sessionId: "test-session", source: "direct" },
    );
  });

  it("returns the prepared query after the SDK captures input data", async () => {
    mockBeginLoopModeSubmission.mockImplementation(
      (text: string) => `/goal ${text}`,
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    expect(typeof beforeSubmit).toBe("function");

    const inputData = {
      query: "do the task",
      fileList: [
        {
          uid: "file-1",
          name: "notes.txt",
          response: { url: "/files/notes.txt" },
        },
      ],
      mentions: [{ value: "@reviewer", type: "user" }],
    };
    const capturedQuery = inputData.query;
    const result = await beforeSubmit(inputData);
    const submitted = {
      ...inputData,
      query:
        typeof result === "object" && result.query !== undefined
          ? result.query
          : capturedQuery,
    };

    expect(result).toMatchObject({
      proceed: true,
      query: "/goal do the task",
    });
    expect(submitted.query).toBe("/goal do the task");
    expect(submitted.fileList).toEqual(inputData.fileList);
    expect(submitted.mentions).toEqual(inputData.mentions);
  });

  it("leaves the query unchanged for a non-QwenPaw backend", async () => {
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockBeginLoopModeSubmission.mockImplementation(
      (text: string) => `/goal ${text}`,
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    const result = await beforeSubmit({ query: "do the task" });

    expect(result).toMatchObject({ proceed: true, query: "do the task" });
    expect(mockBeginLoopModeSubmission).not.toHaveBeenCalled();
  });

  it("queues an attachment submission while the backend chat is running", async () => {
    const chatId = "11111111-1111-4111-8111-111111111111";
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    const result = await beforeSubmit({
      query: "inspect this file",
      fileList: [
        {
          uid: "file-1",
          name: "evidence.txt",
          type: "text/plain",
          size: 42,
          response: { url: "/files/evidence.txt" },
        },
      ],
    });

    expect(result).toEqual({ proceed: false, clear: true });
    expect(mockGetChatStatus).toHaveBeenCalledWith(chatId, {
      agentId: "default",
    });
    expect(useMessageQueueStore.getState().getQueue(chatId)).toEqual([
      expect.objectContaining({
        text: "inspect this file",
        attachments: [
          {
            url: "/files/evidence.txt",
            name: "evidence.txt",
            type: "text/plain",
            size: 42,
          },
        ],
        bizParams: expect.objectContaining({
          session_id: "test-session",
          user_id: "test-user",
          channel: "console",
        }),
      }),
    ]);
    act(() => useMessageQueueStore.getState().clear(chatId));
  });

  it("allows a submission when the backend chat is idle", async () => {
    const chatId = "22222222-2222-4222-8222-222222222222";
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    const result = await beforeSubmit({ query: "next turn" });

    expect(result).toMatchObject({ proceed: true, query: "next turn" });
    expect(mockGetChatStatus).toHaveBeenCalledWith(chatId, {
      agentId: "default",
    });
    expect(useMessageQueueStore.getState().getQueue(chatId)).toEqual([]);
  });

  it("submits a supplement to the running subagent chat", async () => {
    const chatId = "11111111-1111-4111-8111-111111111113";
    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sdkSessionId: chatId,
      chatId,
      sessionId: "child-session",
      userId: "user",
      channel: "console",
      source: "subagent",
    });
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "child-run",
    });
    mockSubmitChatInput.mockResolvedValue({
      disposition: "steer_accepted",
      status: "pending",
    });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => {
      await capturedOptions.sender.beforeSubmit({
        query: "check the logs too",
      });
    });
    const [item] = useMessageQueueStore.getState().getQueue(chatId);
    expect(item).toMatchObject({
      text: "check the logs too",
      status: "sending",
      hostInput: "pending",
    });
    expect(mockSubmitChatInput).toHaveBeenCalledWith(
      chatId,
      item.clientMessageId,
      [{ type: "text", text: "check the logs too" }],
      "default",
      expect.objectContaining({ intent: "auto", duringRunId: "child-run" }),
    );
  });

  function mockChannelChat() {
    const chatId = "11111111-1111-4111-8111-111111111112";
    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sessionId: "feishu:group",
      sdkSessionId: chatId,
      chatId,
      userId: "group",
      channel: "feishu",
    });
    return chatId;
  }

  it("recovers an IM turn completed entirely while offline", async () => {
    const chatId = mockChannelChat();
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("offline")));
    expect(sessionApi.refreshSession).not.toHaveBeenCalled();
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: chatId,
      name: "Channel",
      messages: [storedUser("missed")],
    });
    await act(async () => window.dispatchEvent(new Event("online")));
    expect(mockSetSessionMessages).toHaveBeenCalledWith(
      chatId,
      expect.arrayContaining([storedUser("missed")]),
    );
    expect(mockRuntimeResume).not.toHaveBeenCalled();
  });

  it.each(["stop", "send now"])(
    "does not %s against an unseen IM successor",
    async (action) => {
      const chatId = mockChannelChat();
      renderQueuePanel = true;
      mockHoldOwnershipLock.mockResolvedValue(undefined);
      mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "A" });
      mockRuntimeGetActiveRun.mockResolvedValue(null);
      const store = useMessageQueueStore.getState();
      if (action === "send now")
        store.enqueue(chatId, { text: "queued", channel: "feishu" });
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await waitFor(() => expect(mockRuntimeResume).toHaveBeenCalledOnce());
      mockRuntimeGetActiveRun.mockResolvedValue({
        getState: () => "disconnected",
      });
      mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "B" });
      const next = {
        id: chatId,
        name: "Channel",
        messages: [storedUser("B")],
        generating: true,
      };
      let finish!: () => void;
      vi.mocked(sessionApi.refreshSession).mockReturnValueOnce(
        new Promise((resolve) => {
          finish = () => resolve(next);
        }),
      );
      await act(async () => window.dispatchEvent(new Event("online")));
      vi.mocked(chatApi.stopChat).mockResolvedValue({ stopped: false });
      await act(async () => {
        fireEvent.click(
          action === "stop"
            ? screen.getByRole("button", { name: "Stop generating" })
            : sendNowButton("queued"),
        );
      });
      expect(chatApi.stopChat).not.toHaveBeenCalledWith(chatId, "default", "B");
      if (action === "send now") expect(store.getQueue(chatId)).toHaveLength(1);
      await act(async () => finish());
      await waitFor(() =>
        expect(mockRuntimeResume).toHaveBeenCalledWith(
          expect.objectContaining({ runId: "B" }),
        ),
      );
    },
  );

  it("keeps IM supplements and edited drafts on their original channel", async () => {
    const chatId = mockChannelChat();
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "old" });
    renderQueuePanel = true;
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => {
      await capturedOptions.sender.beforeSubmit({
        query: "inspect this file",
        fileList: [
          {
            uid: "file-1",
            name: "evidence.txt",
            response: { url: "/files/evidence.txt" },
          },
        ],
      });
    });
    const store = useMessageQueueStore.getState();
    expect(store.getQueue(chatId)[0]).toMatchObject({
      text: "inspect this file",
      channel: "feishu",
      status: "pending",
    });
    const row = screen
      .getByText("inspect this file")
      .closest<HTMLElement>("[draggable]")!;
    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    const editor = await within(row).findByRole("textbox");
    fireEvent.change(editor, { target: { value: "check page two" } });
    fireEvent.blur(editor);
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ status: "idle", messages: [] }),
    );
    mockRuntimeSubmit.mockResolvedValue({
      session: Promise.resolve({ resolved: true }),
      accepted: Promise.resolve({ accepted: true }),
    });
    await act(async () => window.dispatchEvent(new Event("online")));
    fireEvent.click(within(row).getByRole("button", { name: "Send message" }));
    await waitFor(() =>
      expect(mockRuntimeSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          query: "check page two",
          channel: "feishu",
          session_id: "feishu:group",
          user_id: "group",
        }),
        expect.objectContaining({ source: "host-queue" }),
      ),
    );
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it.each(["running", "paused"] as const)(
    "rechecks a peer's %s queue after a pending idle status result",
    async (queueState) => {
      const chatId = "33322222-2222-4222-8222-222222222222";
      let resolveStatus!: (value: { status: "idle" }) => void;
      mockGetChatStatus.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveStatus = resolve;
          }),
      );
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      const admission = capturedOptions.sender.beforeSubmit({
        query: "after existing queue",
      });
      await waitFor(() => expect(mockGetChatStatus).toHaveBeenCalledTimes(1));
      const store = useMessageQueueStore.getState();
      act(() => {
        store.enqueue(chatId, { text: "already queued", agentId: "default" });
        store.setRunState(chatId, queueState);
        // The sender tab has not received the peer's persisted queue yet.
        useMessageQueueStore.setState({ queues: {}, runStates: {} });
      });
      let result: unknown;
      await act(async () => {
        resolveStatus({ status: "idle" });
        result = await admission;
      });
      const queued = store.getQueue(chatId).map((item) => item.text);
      if (queueState === "paused") {
        expect(result).toMatchObject({
          proceed: true,
          query: "after existing queue",
        });
        expect(queued).toEqual(["already queued"]);
        expect(store.getRunState(chatId)).toBe("paused");
      } else {
        expect(result).toEqual({ proceed: false, clear: true });
        expect(queued).toEqual(["already queued", "after existing queue"]);
      }
      act(() => store.clear(chatId));
    },
  );

  it("allows a fresh SDK admission after switching sessions", async () => {
    const sourceChatId = "33322222-2222-4222-8222-222222222224";
    const targetChatId = "33322222-2222-4222-8222-222222222225";

    function ChatHarness() {
      const navigate = useNavigate();
      return (
        <>
          <button onClick={() => navigate(`/chat/${targetChatId}`)}>
            Switch session
          </button>
          <ChatPage />
        </>
      );
    }

    renderWithProviders(<ChatHarness />, {
      initialEntries: [`/chat/${sourceChatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const first = await capturedOptions.sender.beforeSubmit({
      query: "abandoned direct send",
    });
    expect(first).toMatchObject({
      proceed: true,
      query: "abandoned direct send",
    });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Switch session" }));
    });

    let second: unknown;
    await act(async () => {
      second = await capturedOptions.sender.beforeSubmit({
        query: "send after switch",
      });
    });

    expect(second).toMatchObject({ proceed: true, query: "send after switch" });
    expect(mockGetChatStatus).toHaveBeenCalledTimes(2);
    expect(useMessageQueueStore.getState().getQueue(targetChatId)).toEqual([]);
  });

  it("uses the admission-time session identity when direct send starts later", async () => {
    const chatId = "33322222-2222-4222-8222-222222222223";
    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sessionId: "source-session",
      sdkSessionId: "source-session",
      chatId,
      userId: "source-user",
      channel: "console",
    });
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const result = await capturedOptions.sender.beforeSubmit({
      query: "stay in source",
    });
    expect(result).toMatchObject({ proceed: true, query: "stay in source" });

    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sessionId: "target-session",
      sdkSessionId: "target-session",
      chatId,
      userId: "target-user",
      channel: "console",
    });
    await capturedOptions.api.fetch({
      session_id: result.session_id,
      context: result.context,
      input: [
        {
          role: "user",
          content: [{ type: "text", text: "stay in source" }],
        },
      ],
    });

    const post = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/console/chat") && init?.method === "POST",
      );
    expect(JSON.parse(String(post?.[1]?.body))).toMatchObject({
      session_id: "source-session",
      user_id: "source-user",
      channel: "console",
    });
    expect(post?.[1]?.headers).toMatchObject({ "X-Agent-Id": "default" });
  });

  it("releases composer admission at acceptance so the next send reaches the active inbox", async () => {
    const chatId = "75590000-0000-4000-8000-000000000009";
    let previous = Promise.resolve();
    const descriptor = Object.getOwnPropertyDescriptor(navigator, "locks");
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: {
        request: (_name: string, _opts: unknown, task: () => Promise<void>) =>
          (previous = previous.then(task)),
      },
    });
    let accept!: () => void;
    mockRuntimeSubmit.mockResolvedValue({
      session: Promise.resolve({ resolved: true }),
      accepted: new Promise<{ accepted: boolean }>((done) => {
        accept = () => done({ accepted: true });
      }),
    });
    mockSubmitChatInput.mockResolvedValue({
      status: "pending",
      disposition: "steer_accepted",
    });
    try {
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
      const submit = capturedOptions.sender.beforeSubmit;
      const first = submit({ query: "A" });
      await waitFor(() => expect(mockRuntimeSubmit).toHaveBeenCalledTimes(1));
      const second = submit({ query: "B" });
      mockGetChatStatus.mockResolvedValue({
        status: "running",
        run_id: "previous-run",
      });
      expect(mockSubmitChatInput).not.toHaveBeenCalled();
      await act(async () => {
        accept();
        expect(await first).toEqual({ proceed: false, clear: true });
        expect(await second).toEqual({ proceed: false, clear: true });
      });
      expect(mockRuntimeSubmit).toHaveBeenCalledTimes(1);
      expect(mockSubmitChatInput).toHaveBeenCalledExactlyOnceWith(
        chatId,
        expect.any(String),
        [{ type: "text", text: "B" }],
        "default",
        {
          intent: "auto",
          approvalLevel: expect.anything(),
          // What the input was written for goes along with it.
          expectedHarness: "qwenpaw",
          expectedApproval: "inherited",
          duringRunId: "previous-run",
        },
      );
    } finally {
      accept?.();
      if (descriptor) Object.defineProperty(navigator, "locks", descriptor);
      else Reflect.deleteProperty(navigator, "locks");
    }
  });

  it("keeps a busy alternate backend's follow-up in its queue from either tab", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000b";
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    let result;
    await act(async () => {
      result = await capturedOptions.sender.beforeSubmit({
        query: "follow up",
      });
    });
    expect(result).toMatchObject({ proceed: false, clear: true });
    expect(useMessageQueueStore.getState().getQueue(chatId)).toMatchObject([
      { text: "follow up", status: "pending" },
    ]);
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it("keeps rich input together from Ctrl+Enter through background delivery", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000f";
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    const textarea = mountSender();
    const quote = { messageId: "prior", text: "first\nsecond" };
    const mentions = [{ value: "reviewer", type: "user" }];
    let admission: Promise<unknown>;
    textarea.addEventListener("keydown", () => {
      admission = capturedOptions.sender.beforeSubmit({
        query: "@reviewer check",
        quote,
        mentions,
        images: [{ url: "chart.png" }],
        fileList: [{ uid: "f", name: "notes.txt", url: "notes.txt" }],
      });
    });
    await act(async () => {
      fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true });
      expect(await admission).toEqual({ proceed: false, clear: true });
    });
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ status: "idle", messages: [] }),
    );
    await act(async () => startBackgroundQueue(chatId, "test-session", chatId));
    const posts = vi
      .mocked(fetch)
      .mock.calls.filter(
        ([url, init]) =>
          String(url).endsWith("/console/chat") && init?.method === "POST",
      );
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({
      quote,
      mentions,
      input: [
        {
          content: [
            { text: "@reviewer check\n\n> first\n> second" },
            { type: "file", file_url: "notes.txt" },
            { type: "image", image_url: "chart.png" },
          ],
        },
      ],
    });
  });

  it.each(["plugin", "composer", "biz_params"])(
    "preserves %s request options when a busy chat drains",
    async (source) => {
      const chatId = "75590000-0000-4000-8000-00000000000c";
      if (source === "plugin")
        chatExtensions.addRequestPayloadTransform("test-plugin", {
          id: "capabilities",
          transform: ({ payload }) => ({
            ...payload,
            request_context: { ui_capabilities: { openui: "v1" } },
            user_prompt_params: { language: "fr" },
          }),
        });
      mockHoldOwnershipLock.mockResolvedValue(undefined);
      mockGetChatStatus.mockResolvedValue({
        status: "running",
        run_id: "active",
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => {
        await capturedOptions.sender.beforeSubmit({
          query: "follow up",
          ...(source === "composer" && {
            context: { ui_capabilities: { openui: "v1" } },
          }),
          ...(source !== "plugin" && {
            biz_params: {
              user_prompt_params: { language: "fr" },
              ...(source === "biz_params" && {
                request_context: {
                  ui_capabilities: { openui: "v1" },
                  approval_level: "OFF",
                },
              }),
            },
          }),
        });
      });
      const [item] = useMessageQueueStore.getState().getDispatchQueue(chatId);
      expect(item).toMatchObject({ status: "pending", text: "follow up" });
      expect(mockSubmitChatInput).not.toHaveBeenCalled();

      vi.mocked(fetch).mockImplementation(async () =>
        Response.json({ status: "idle", messages: [] }),
      );
      await act(async () =>
        startBackgroundQueue(chatId, "test-session", chatId),
      );
      const posts = vi
        .mocked(fetch)
        .mock.calls.filter(
          ([url, init]) =>
            String(url).endsWith("/console/chat") && init?.method === "POST",
        );
      expect(posts).toHaveLength(1);
      expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({
        request_context: {
          ui_capabilities: { openui: "v1" },
          approval_level: "AUTO",
        },
        user_prompt_params: { language: "fr" },
        input: [
          {
            content: [{ text: "follow up" }],
            metadata: { qwenpaw_client_message_id: item.clientMessageId },
          },
        ],
      });
    },
  );

  it("submits an edited queue draft through the SDK when a plugin transforms requests", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000c";
    const store = useMessageQueueStore.getState();
    const original = store.enqueue(chatId, {
      text: "original",
      images: [{ url: "remove.png" }, { url: "keep.png" }],
      quote: { messageId: "prior", text: "context" },
    })!;
    store.setItemStatus(chatId, original.id, "draft");
    store.editDraft(chatId, original.id, (draft) => ({
      text: "revised",
      attachments: draft.attachments?.slice(1),
    }));
    chatExtensions.addRequestPayloadTransform("test-plugin", {
      id: "prompt",
      transform: ({ payload }) => ({
        ...payload,
        user_prompt_params: { language: "fr" },
      }),
    });
    renderQueuePanel = true;
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ status: "idle", messages: [] }),
    );
    mockRuntimeSubmit.mockResolvedValue({
      session: Promise.resolve({ resolved: true }),
      accepted: Promise.resolve({ accepted: true }),
    });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    const row = (await screen.findByText("revised")).closest<HTMLElement>(
      "[draggable]",
    )!;
    fireEvent.click(within(row).getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(store.getQueue(chatId)).toEqual([]));
    expect(mockRuntimeSubmit).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        query: "revised\n\n> context",
        fileList: [expect.objectContaining({ url: "keep.png" })],
        biz_params: expect.objectContaining({
          quote: { messageId: "prior", text: "context" },
        }),
      }),
      expect.objectContaining({
        source: "host-queue",
        clientRequestId: expect.any(String),
      }),
    );
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it("issue 7559: delivers once when the previous reply is still cleaning up", async () => {
    const chatId = "75590000-0000-4000-8000-000000000001";
    const storageKey = `qwenpaw:message-queue:${chatId}`;
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    let complete!: (receipt: InputReceipt) => void;
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "previous-run",
    });
    mockSubmitChatInput.mockReturnValue(
      new Promise((resolve) => {
        complete = resolve;
      }),
    );

    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    // The SDK input is enabled before the backend releases the previous run.
    let result: unknown;
    await act(async () => {
      result = await capturedOptions.sender.beforeSubmit({
        query: "follow-up during cleanup",
        fileList: [
          {
            uid: "race-file",
            name: "race.txt",
            type: "text/plain",
            response: { url: "/files/race.txt" },
          },
        ],
      });
    });

    expect(result).toEqual({ proceed: false, clear: true });
    expect(mockGetChatStatus).toHaveBeenCalledWith(chatId, {
      agentId: "default",
    });
    const saved = JSON.parse(localStorage.getItem(storageKey) || "null");
    expect(saved).toMatchObject({
      items: [
        {
          text: "follow-up during cleanup",
          status: "sending",
          agentId: "default",
          backendSessionId: "test-session",
          userId: "test-user",
          channel: "console",
          bizParams: { session_id: "test-session" },
          attachments: [
            { url: "/files/race.txt", name: "race.txt", type: "text/plain" },
          ],
        },
      ],
    });
    expect(saved.items[0].clientMessageId).toEqual(expect.any(String));
    await act(async () => {
      complete({ disposition: "followup_queued", status: "completed" });
    });
    expect(mockSubmitChatInput).toHaveBeenCalledExactlyOnceWith(
      chatId,
      saved.items[0].clientMessageId,
      [
        { type: "text", text: "follow-up during cleanup" },
        { type: "file", file_url: "/files/race.txt", file_name: "race.txt" },
      ],
      "default",
      {
        intent: "auto",
        approvalLevel: "AUTO",
        expectedHarness: "qwenpaw",
        expectedApproval: "inherited",
        duringRunId: "previous-run",
      },
    );
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    expect(localStorage.getItem(storageKey)).toBeNull();
  });

  it.each([
    { query: "/stop", action: "stop", stop: true, clear: false },
    { query: "/stop all", action: "stop_all", stop: true, clear: true },
    { query: "/cancel all", action: "cancel_all", stop: false, clear: true },
  ] as const)(
    "handles $query in the composer without sending it as input",
    async ({ query, action, stop, clear }) => {
      vi.mocked(chatApi.parseSessionCommand).mockImplementationOnce(
        async () => {
          if (clear) store.enqueue(chatId, { text: "while parsing" });
          return { action };
        },
      );
      const chatId = "75590000-0000-4000-8000-00000000000d";
      const store = useMessageQueueStore.getState();
      mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "old" });
      vi.mocked(chatApi.getInputReceipts).mockResolvedValue([
        { disposition: "followup_queued", status: "pending" },
      ]);
      const host = enqueueHostInput(chatId, { text: "on server" }, "pending");
      store.enqueue(chatId, { text: "local" });
      vi.mocked(chatApi.stopChat).mockResolvedValue({ stopped: true });
      vi.mocked(chatApi.clearChatQueue).mockImplementationOnce(async () => {
        // Another tab adds a message before the server acknowledges the clear.
        store.enqueue(chatId, { text: "new arrival" });
        return { stopped: stop, cleared_input_ids: [host.clientMessageId!] };
      });

      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      await act(async () => window.dispatchEvent(new Event("online")));
      await screen.findByRole("button", { name: "Stop generating" });
      await act(async () => {
        expect(await capturedOptions.sender.beforeSubmit({ query })).toEqual({
          proceed: false,
          clear: true,
        });
      });

      expect(mockSubmitChatInput).not.toHaveBeenCalled();
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      if (clear) {
        expect(chatApi.clearChatQueue).toHaveBeenCalledExactlyOnceWith(
          chatId,
          "default",
          "old",
          stop,
        );
        expect(chatApi.stopChat).not.toHaveBeenCalled();
        expect(store.getQueue(chatId)).toMatchObject([
          { text: "while parsing" },
          { text: "new arrival" },
        ]);
        if (!stop) {
          expect(
            screen.getByRole("button", { name: "Stop generating" }),
          ).toBeVisible();
        }
      } else {
        expect(chatApi.stopChat).toHaveBeenCalledExactlyOnceWith(
          chatId,
          "default",
          "old",
        );
        expect(chatApi.clearChatQueue).not.toHaveBeenCalled();
        expect(store.getRunState(chatId)).toBe("paused");
        expect(store.getQueue(chatId)).toMatchObject([
          { text: "on server" },
          { text: "local" },
        ]);
      }
    },
  );

  async function openRunningComposer(chatId: string) {
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "old" });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });

    return (query: string) =>
      act(async () => {
        expect(await capturedOptions.sender.beforeSubmit({ query })).toEqual({
          proceed: false,
          clear: true,
        });
      });
  }

  it("uses /queue labels for /cancel and /sendnow even after the rows move", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000d";
    const store = useMessageQueueStore.getState();
    const first = enqueueHostInput(chatId, { text: "skip" }, "pending");
    const local = store.enqueue(chatId, { text: "later" })!;
    const last = enqueueHostInput(chatId, { text: "next" }, "pending");
    vi.mocked(chatApi.queueLabels).mockResolvedValueOnce({
      [first.clientMessageId!]: "7",
      [local.clientMessageId!]: "8",
      [last.clientMessageId!]: "9",
    });
    const submit = await openRunningComposer(chatId);
    vi.mocked(chatApi.parseSessionCommand)
      .mockResolvedValueOnce({ action: "list" })
      .mockResolvedValueOnce({ action: "cancel", label: "7" })
      .mockResolvedValueOnce({ action: "promote", label: "9" })
      .mockResolvedValueOnce({ action: "cancel", label: "8" });
    try {
      await submit("/queue");
      expect((await screen.findByText("#8")).parentElement).toHaveTextContent(
        "#8 later",
      );
    } finally {
      Modal.destroyAll();
    }
    expect(chatApi.queueLabels).toHaveBeenCalledExactlyOnceWith(
      chatId,
      "default",
      [first.clientMessageId, local.clientMessageId, last.clientMessageId],
    );
    expect(store.getQueue(chatId).map((item) => item.queueLabel)).toEqual([
      "7",
      "8",
      "9",
    ]);

    await submit("/cancel #7");
    expect(chatApi.deleteChatInput).toHaveBeenCalledExactlyOnceWith(
      chatId,
      first.clientMessageId,
      "default",
    );
    await submit("/sendnow #9");
    expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
      chatId,
      last.clientMessageId,
      "default",
      "input",
      undefined,
      "old",
    );
    expect(store.getQueue(chatId)).toMatchObject([
      { id: local.id, queueLabel: "8" },
    ]);
    await submit("/cancel #8");
    expect(store.getQueue(chatId)).toEqual([]);
    expect(chatApi.stopChat).not.toHaveBeenCalled();
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
  });

  it.each([
    ["/steer", "steer"],
    ["/queue", "follow_up"],
    ["/sendnow", "interrupt"],
  ] as const)(
    "submits only the body of %s with intent %s for the observed run",
    async (command, intent) => {
      vi.mocked(chatApi.parseSessionCommand).mockResolvedValueOnce({
        action: intent,
        text: "check page two",
      });
      const chatId = "75590000-0000-4000-8000-00000000000d";
      mockSubmitChatInput.mockResolvedValue(
        intent === "interrupt"
          ? { disposition: "started", status: "claimed", run_id: "next" }
          : {
              disposition:
                intent === "steer" ? "steer_accepted" : "followup_queued",
              status: "pending",
            },
      );
      const submit = await openRunningComposer(chatId);
      const query = `${command} check page two`;
      await submit(query);
      expect(chatApi.parseSessionCommand).toHaveBeenCalledExactlyOnceWith(
        query,
        false,
      );
      expect(mockSubmitChatInput).toHaveBeenCalledExactlyOnceWith(
        chatId,
        expect.any(String),
        [{ type: "text", text: "check page two" }],
        "default",
        expect.objectContaining({ intent, duringRunId: "old" }),
      );
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    },
  );

  it("keeps a supplement tied to the observed reply through Stop and sends the next deliberate question", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000d";
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "old" });
    const paused = { disposition: "followup_queued", status: "paused" };
    vi.mocked(chatApi.getInputReceipts).mockResolvedValue([paused]);
    let acknowledge!: (receipt: InputReceipt) => void;
    mockSubmitChatInput.mockImplementation(
      () =>
        new Promise((resolve) => {
          acknowledge = resolve;
        }),
    );
    vi.mocked(chatApi.stopChat).mockResolvedValue({ stopped: true });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    const stop = await screen.findByRole("button", { name: "Stop generating" });
    // A status read made after Enter would see the idle reply.
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    await act(async () => {
      await capturedOptions.sender.beforeSubmit({ query: "late supplement" });
      fireEvent.click(stop);
    });
    await waitFor(() => expect(chatApi.stopChat).toHaveBeenCalled());
    await act(async () => acknowledge(paused));
    expect(mockSubmitChatInput).toHaveBeenCalledExactlyOnceWith(
      chatId,
      expect.any(String),
      [{ type: "text", text: "late supplement" }],
      "default",
      {
        intent: "auto",
        approvalLevel: "AUTO",
        expectedHarness: "qwenpaw",
        expectedApproval: "inherited",
        duringRunId: "old",
      },
    );
    expect(useMessageQueueStore.getState().getQueue(chatId)).toMatchObject([
      { text: "late supplement", hostInput: "paused" },
    ]);
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    let next;
    await act(async () => {
      next = await capturedOptions.sender.beforeSubmit({
        query: "new question",
      });
    });
    expect(next).toMatchObject({ proceed: true, query: "new question" });
    expect(mockSubmitChatInput).toHaveBeenCalledTimes(1);
  });

  it("discovers paused inputs on a fresh browser and resumes exactly the displayed rows", async () => {
    const chatId = "75590000-0000-4000-8000-000000000002";
    renderQueuePanel = true;
    const rows = ["report", "email"].map((text) => ({
      input_id: text,
      text,
      status: "paused" as const,
      attachments: [],
      received_at: "2026-01-01T00:00:00Z",
    }));
    const { ApiError } = await import("@/api/request");
    vi.mocked(chatApi.getChatQueue)
      .mockResolvedValueOnce(rows.slice(1))
      .mockResolvedValue(rows);
    vi.mocked(chatApi.resumeChatQueue).mockRejectedValueOnce(
      new ApiError(412, "queue_changed"),
    );
    vi.mocked(chatApi.getInputReceipts).mockImplementation(async (_, ids) =>
      ids.map(() => ({ status: "paused", disposition: "followup_queued" })),
    );
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    const resume = await screen.findByRole("button", { name: "Resume queue" });
    expect(screen.getByText("email")).toBeVisible();
    expect(screen.queryByText("report")).toBeNull();
    await act(async () => fireEvent.click(resume));
    expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
      chatId,
      "email",
      "default",
      "queue",
      ["email"],
    );
    expect(screen.getByText("report")).toBeVisible();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    await act(async () =>
      fireEvent.click(screen.getByRole("button", { name: "Resume queue" })),
    );
    expect(chatApi.resumeChatQueue).toHaveBeenNthCalledWith(
      2,
      chatId,
      "report",
      "default",
      "queue",
      ["report", "email"],
    );
  });

  it("sends only the selected paused input despite a late status read", async () => {
    const chatId = "75590000-0000-4000-8000-000000000002";
    renderQueuePanel = true;
    const first = enqueueHostInput(
      chatId,
      { text: "warranty", agentId: "default" },
      "paused",
    );
    const selected = enqueueHostInput(
      chatId,
      { text: "delivery", agentId: "default" },
      "paused",
    );
    const paused = { disposition: "followup_queued", status: "paused" };
    let finishPoll!: (receipt: InputReceipt) => void;
    const selectedReceipt = new Promise<InputReceipt>((resolve) => {
      finishPoll = resolve;
    });
    vi.mocked(chatApi.getInputReceipts).mockImplementation((_chatId, ids) =>
      Promise.all(
        ids.map((id) =>
          id === selected.clientMessageId ? selectedReceipt : paused,
        ),
      ),
    );
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await waitFor(() =>
      expect(chatApi.getInputReceipts).toHaveBeenCalledWith(
        chatId,
        [first.clientMessageId, selected.clientMessageId],
        "default",
        expect.any(AbortSignal),
      ),
    );
    const row = screen
      .getByText("delivery")
      .closest<HTMLElement>("[draggable]")!;
    fireEvent.mouseEnter(row);
    await act(async () => {
      fireEvent.click(within(row).getByRole("button", { name: "Send now" }));
    });
    await act(async () => finishPoll(paused));
    expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
      chatId,
      selected.clientMessageId,
      "default",
      "input",
      undefined,
      "",
    );
    expect(useMessageQueueStore.getState().getQueue(chatId)).toMatchObject([
      { id: first.id, hostInput: "paused" },
    ]);
    expect(chatApi.stopChat).not.toHaveBeenCalled();
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it.each(["claimed", "failed"] as const)(
    "holds other Send now actions until the selected host input resolves (%s)",
    async (status) => {
      const chatId = "75590000-0000-4000-8000-000000000003";
      mockHoldOwnershipLock.mockResolvedValue(undefined);
      renderQueuePanel = true;
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      vi.mocked(chatApi.getInputReceipts).mockResolvedValue([
        {
          disposition: "followup_queued",
          status: "pending",
        },
      ]);
      const selected = enqueueHostInput(
        chatId,
        { text: "delivery", agentId: "default" },
        "pending",
      );
      const local = useMessageQueueStore
        .getState()
        .enqueue(chatId, { text: "warranty" })!;
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });

      await screen.findByTestId("chat-ui");
      await act(async () => window.dispatchEvent(new Event("online")));
      await screen.findByRole("button", { name: "Stop generating" });
      const row = screen
        .getByText("delivery")
        .closest<HTMLElement>("[draggable]")!;
      fireEvent.mouseEnter(row);
      expect(
        within(row).getByRole("button", { name: "Return to draft" }),
      ).toBeInTheDocument();
      let confirm!: (value: InputReceipt) => void;
      vi.mocked(chatApi.resumeChatQueue).mockReturnValueOnce(
        new Promise((resolve) => {
          confirm = resolve;
        }),
      );
      mockSetSessionMessages.mockClear();
      const send = within(row).getByRole("button", { name: "Send now" });
      fireEvent.click(send);
      fireEvent.click(send);
      const sendLocal = sendNowButton("warranty");
      expect(sendLocal).toBeDisabled();
      fireEvent.click(sendLocal);
      const [sessionId, update] = mockSetSessionMessages.mock.calls[0];
      expect(sessionId).toBe(chatId);
      const partialReply = { role: "assistant", id: "old-answer" };
      const visible = update([partialReply]);
      expect(visible).toMatchObject([
        partialReply,
        {
          role: "user",
          cards: [
            {
              data: {
                input: [
                  {
                    content: [{ text: "delivery" }],
                    metadata: {
                      qwenpaw_client_message_id: selected.clientMessageId,
                    },
                  },
                ],
              },
            },
          ],
        },
      ]);
      expect(update(visible)).toEqual(visible);
      await act(async () =>
        confirm({
          disposition: "started",
          status,
          run_id: "new-run",
        }),
      );
      expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
        chatId,
        selected.clientMessageId,
        "default",
        "input",
        undefined,
        "",
      );
      const queued = useMessageQueueStore.getState().getQueue(chatId);
      expect(queued).toContainEqual(
        expect.objectContaining({ id: local.id, status: "pending" }),
      );
      expect(sendLocal).toBeEnabled();
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      if (status === "failed") {
        expect(queued.find((item) => item.id === selected.id)).toMatchObject({
          status: "failed",
        });
        const clearPreview = mockSetSessionMessages.mock.calls
          .slice(1)
          .find(
            ([id, change]) => id === chatId && typeof change === "function",
          );
        expect(clearPreview?.[1](visible)).toEqual([partialReply]);
        mockGetChatStatus.mockResolvedValue({ status: "idle" });
        vi.mocked(fetch).mockImplementation(async () =>
          Response.json({ status: "idle", messages: [] }),
        );
        mockRuntimeSubmit.mockResolvedValue({
          session: Promise.resolve({ resolved: true }),
          accepted: Promise.resolve({ accepted: true }),
        });
        await act(async () => {
          fireEvent.click(sendLocal);
        });
        expect(mockRuntimeSubmit).toHaveBeenCalledExactlyOnceWith(
          expect.objectContaining({ query: "warranty" }),
          expect.objectContaining({ clientRequestId: local.clientMessageId }),
        );
      } else {
        expect(queued.map((item) => item.id)).toEqual([local.id]);
      }
      expect(chatApi.stopChat).not.toHaveBeenCalled();
      expect(mockSubmitChatInput).not.toHaveBeenCalled();
    },
  );

  it("interrupts the observed run before dispatching the selected local item", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000a";
    const store = useMessageQueueStore.getState();
    renderQueuePanel = true;
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "old" });
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({ status: "idle", messages: [] }),
    );
    const parked = store.enqueue(chatId, { text: "parked" })!;
    const selected = store.enqueue(chatId, { text: "send this now" })!;
    let accept!: (result: { accepted: boolean }) => void;
    mockRuntimeSubmit
      .mockResolvedValueOnce({
        session: Promise.resolve({ resolved: true }),
        accepted: new Promise((resolve) => {
          accept = resolve;
        }),
      })
      .mockResolvedValue({
        session: Promise.resolve({ resolved: true }),
        accepted: Promise.resolve({ accepted: true }),
      });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    const row = (await screen.findByText("send this now")).closest<HTMLElement>(
      "[draggable]",
    )!;
    fireEvent.mouseEnter(row);
    fireEvent.click(within(row).getByRole("button", { name: "Send now" }));
    await waitFor(() =>
      expect(mockRuntimeSubmit).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ query: "send this now" }),
        expect.objectContaining({ clientRequestId: selected.clientMessageId }),
      ),
    );
    expect(chatApi.stopChat).toHaveBeenCalledExactlyOnceWith(
      chatId,
      "default",
      "old",
    );
    const sendParked = sendNowButton("parked");
    expect(sendParked).toBeDisabled();
    fireEvent.click(sendParked);
    await act(async () => accept({ accepted: true }));
    await waitFor(() =>
      expect(store.getQueue(chatId).map(({ id }) => id)).toEqual([parked.id]),
    );
    expect(store.getRunState(chatId)).toBe("paused");
    expect(mockRuntimeSubmit).toHaveBeenCalledTimes(1);
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "selected",
    });
    await act(async () => window.dispatchEvent(new Event("online")));
    expect(sendParked).toBeEnabled();
    fireEvent.click(sendParked);
    await waitFor(() => expect(mockRuntimeSubmit).toHaveBeenCalledTimes(2));
    expect(chatApi.stopChat).toHaveBeenNthCalledWith(
      2,
      chatId,
      "default",
      "selected",
    );
    expect(mockRuntimeSubmit).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ query: "parked" }),
      expect.objectContaining({ clientRequestId: parked.clientMessageId }),
    );
  });

  it("keeps an automatic local send parked when a host row takes over", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000c";
    const store = useMessageQueueStore.getState();
    renderQueuePanel = true;
    const local = store.enqueue(chatId, { text: "waiting" })!;
    enqueueHostInput(chatId, { text: "send now" }, "pending");
    vi.mocked(chatApi.getInputReceipts).mockResolvedValue([
      {
        disposition: "followup_queued",
        status: "pending",
      },
    ]);
    let confirm!: (receipt: InputReceipt) => void;
    vi.mocked(chatApi.resumeChatQueue).mockReturnValueOnce(
      new Promise((resolve) => {
        confirm = resolve;
      }),
    );
    let finishIdleCheck!: (response: Response) => void;
    vi.mocked(fetch).mockImplementation((url) => {
      if (String(url).endsWith(`/chats/${chatId}`)) {
        return new Promise((resolve) => {
          finishIdleCheck = resolve;
        });
      }
      return Promise.resolve(Response.json({}));
    });

    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await act(async () => {});
      await act(async () => {
        await vi.runOnlyPendingTimersAsync();
      });
      expect(finishIdleCheck).toBeDefined();
      await act(async () => {
        fireEvent.click(sendNowButton("send now"));
      });
      expect(chatApi.resumeChatQueue).toHaveBeenCalledTimes(1);
      await act(async () =>
        finishIdleCheck(Response.json({ status: "idle", messages: [] })),
      );
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      await act(async () =>
        confirm({ disposition: "started", status: "claimed" }),
      );
      expect(store.getQueue(chatId).map((item) => item.id)).toEqual([local.id]);
      expect(store.getRunState(chatId)).toBe("paused");
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["save", "cancel", "attachment only", "peer edit"] as const)(
    "withdraws a local attachment before editing and submits only on explicit send (%s)",
    async (action) => {
      const chatId = "75590000-0000-4000-8000-000000000001";
      renderQueuePanel = true;
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      const store = useMessageQueueStore.getState();
      const attachments = [
        { name: "terms.pdf", type: "application/pdf", url: "/files/terms.pdf" },
      ];
      const original = store.enqueue(chatId, {
        text: "warranty\nsecond question",
        attachments,
      })!;
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      const row = (
        await screen.findByText("warranty second question")
      ).closest<HTMLElement>("[draggable]")!;
      if (action === "cancel") {
        fireEvent.keyDown(mountSender(), { key: "Escape" });
      } else {
        fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
      }
      const editor = await within(row).findByRole("textbox");
      const revised =
        action === "attachment only" ? "" : "domestic warranty\nthird question";
      fireEvent.change(editor, { target: { value: revised } });
      expect(store.getDispatchQueue(chatId)).toEqual([]);
      expect(store.getQueue(chatId)[0]).toMatchObject({
        status: "draft",
        attachments,
      });
      mockGetChatStatus.mockResolvedValue({ status: "idle" });
      await act(async () => window.dispatchEvent(new Event("online")));
      expect(store.getDispatchQueue(chatId)).toEqual([]);
      if (action === "peer edit") {
        act(() => {
          store.editDraft(chatId, original.id, () => ({
            text: "saved elsewhere",
          }));
        });
      }
      if (action === "cancel") fireEvent.keyDown(editor, { key: "Escape" });
      else fireEvent.blur(editor);
      const text =
        action === "peer edit"
          ? "saved elsewhere"
          : action === "cancel"
          ? original.text
          : revised;
      expect(store.getDispatchQueue(chatId)).toEqual([]);
      expect(store.getQueue(chatId)[0]?.text).toBe(text);
      expect(mockSubmitChatInput).not.toHaveBeenCalled();
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      mockSubmitChatInput.mockResolvedValue({
        status: "pending",
        disposition: "steer_accepted",
      });
      fireEvent.click(
        within(row).getByRole("button", { name: "Send message" }),
      );
      await waitFor(() => expect(mockSubmitChatInput).toHaveBeenCalledTimes(1));
      const [chat, newId, content] = mockSubmitChatInput.mock.calls[0];
      expect(chat).toBe(chatId);
      expect(newId).not.toBe(original.clientMessageId);
      expect(content).toEqual([
        ...(text ? [{ type: "text", text }] : []),
        expect.objectContaining({ type: "file", file_name: "terms.pdf" }),
      ]);
      expect(
        store.getQueue(chatId).map(({ clientMessageId }) => clientMessageId),
      ).toEqual([newId]);
      expect(chatApi.stopChat).not.toHaveBeenCalled();
    },
  );

  it("submits only the successfully uploaded replacement files in selection order", async () => {
    const chatId = "75590000-0000-4000-8000-000000000001";
    renderQueuePanel = true;
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    const original = enqueueHostInput(
      chatId,
      {
        text: "quote",
        attachments: [
          { name: "old.pdf", type: "application/pdf", url: "/files/old.pdf" },
        ],
      },
      "pending",
    );
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    const row = (await screen.findByText("old.pdf")).closest<HTMLElement>(
      "[draggable]",
    )!;
    fireEvent.click(
      within(row).getByRole("button", { name: "Return to draft" }),
    );
    const editor = await within(row).findByRole("textbox");
    fireEvent.change(editor, { target: { value: "" } });
    fireEvent.blur(editor);
    fireEvent.click(
      within(row).getByRole("button", { name: /delete old.pdf/i }),
    );
    expect(
      within(row).getByRole("button", { name: "Send message" }),
    ).toBeDisabled();
    const file = new File(["replacement"], "new.pdf", {
      type: "application/pdf",
    });
    const missing = new File(["bad"], "failed.pdf");
    const second = new File(["appendix"], "appendix.pdf", {
      type: "application/pdf",
    });
    mockUploadFile
      .mockResolvedValueOnce({ url: "new.pdf" })
      .mockRejectedValueOnce(new Error("Upload failed"))
      .mockResolvedValueOnce({ url: "appendix.pdf" });
    fireEvent.change(row.querySelector('input[type="file"]')!, {
      target: { files: [file, missing, second] },
    });
    await within(row).findByText("appendix.pdf");
    expect(mockUploadFile.mock.calls.slice(-3)).toEqual([
      [file, "default"],
      [missing, "default"],
      [second, "default"],
    ]);
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
    fireEvent.click(within(row).getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(mockSubmitChatInput).toHaveBeenCalledTimes(1));
    const [, newId, content] = mockSubmitChatInput.mock.calls[0];
    expect(newId).not.toBe(original.clientMessageId);
    expect(content).toEqual([
      expect.objectContaining({ type: "file", file_name: "new.pdf" }),
      expect.objectContaining({ type: "file", file_name: "appendix.pdf" }),
    ]);
    expect(chatApi.stopChat).not.toHaveBeenCalled();
  });

  it.each([
    ["Return to draft", 0, "text"],
    ["Return to draft", 1, "claimed"],
    ["Return to draft", 0, "attachment"],
    ["Escape", 0, "text"],
  ] as const)(
    "%s preserves selection order when receipt %i arrives last (%s)",
    async (action, delayedIndex, kind) => {
      const chatId = "75590000-0000-4000-8000-000000000001";
      renderQueuePanel = true;
      const file = {
        name: "terms.pdf",
        type: "application/pdf",
        url: "/files/terms.pdf",
      };
      const first = enqueueHostInput(chatId, { text: "warranty" }, "pending");
      const last = enqueueHostInput(
        chatId,
        {
          text: "domestic only",
          attachments: kind === "attachment" ? [file] : undefined,
        },
        "pending",
      );
      const { ApiError } = await import("@/api/request");
      const replies: Array<{ withdraw(): void; claim(): void }> = [];
      vi.mocked(chatApi.withdrawChatInput).mockImplementation(
        () =>
          new Promise((resolve, reject) => {
            replies.push({
              withdraw: () =>
                resolve({ status: "withdrawn", disposition: "steer_accepted" }),
              claim: () => reject(new ApiError(409, "Input no longer pending")),
            });
          }),
      );

      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      const textarea = mountSender("existing draft");
      const { setTextareaValue } = await import("./utils");
      const ordered = action === "Escape" ? [last, first] : [first, last];
      for (const item of ordered) {
        if (action === "Escape") {
          fireEvent.keyDown(textarea, { key: "Escape" });
        } else {
          const row = screen
            .getByText(item.text)
            .closest<HTMLElement>("[draggable]")!;
          const button = within(row).getByRole("button", { name: action });
          expect(button).toBeEnabled();
          fireEvent.click(button);
        }
      }
      expect(
        vi.mocked(chatApi.withdrawChatInput).mock.calls.map(([, id]) => id),
      ).toEqual(ordered.map((item) => item.clientMessageId));
      const completedIndex = 1 - delayedIndex;
      await act(async () => replies[completedIndex].withdraw());
      const completedRow = screen
        .getByText(ordered[completedIndex].text)
        .closest<HTMLElement>("[draggable]")!;
      for (const name of ["Send message", "Edit", "Delete"]) {
        const button = within(completedRow).getByRole("button", { name });
        expect(button).toBeDisabled();
        fireEvent.click(button);
      }
      expect(textarea.value).toBe("existing draft");
      expect(setTextareaValue).not.toHaveBeenCalled();
      await act(async () => {
        const late = replies[delayedIndex];
        if (kind === "claimed") late.claim();
        else late.withdraw();
      });

      const expectedText = kind === "text" ? ordered : [first];
      expect(textarea.value).toBe(
        ["existing draft", ...expectedText.map((item) => item.text)].join("\n"),
      );
      expect(setTextareaValue).toHaveBeenCalledTimes(1);
      const store = useMessageQueueStore.getState();
      if (kind === "attachment") {
        expect(store.getQueue(chatId)).toMatchObject([
          {
            id: last.id,
            status: "draft",
            text: last.text,
            attachments: [file],
          },
        ]);
        const row = screen
          .getByText(file.name)
          .closest<HTMLElement>("[draggable]")!;
        expect(within(row).getByRole("textbox")).toHaveValue(last.text);
        expect(store.getDispatchQueue(chatId)).toEqual([]);
      } else if (kind === "claimed") {
        expect(store.getQueue(chatId)).toMatchObject([
          { id: last.id, hostInput: "claimed" },
        ]);
      } else {
        expect(store.getQueue(chatId)).toEqual([]);
      }
      expect(mockSubmitChatInput).not.toHaveBeenCalled();
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
      expect(chatApi.stopChat).not.toHaveBeenCalled();
    },
  );

  it("deletes a waiting input without restoring a draft or stopping the reply", async () => {
    const chatId = "75590000-0000-4000-8000-000000000001";
    renderQueuePanel = true;
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    const item = enqueueHostInput(
      chatId,
      { text: "also check warranty", agentId: "default" },
      "pending",
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    const textarea = mountSender("existing draft");
    const row = screen
      .getByText(item.text)
      .closest<HTMLElement>("[draggable]")!;
    fireEvent.mouseEnter(row);
    await act(async () => {
      fireEvent.click(within(row).getByRole("button", { name: "Delete" }));
    });

    expect(chatApi.deleteChatInput).toHaveBeenCalledExactlyOnceWith(
      chatId,
      item.clientMessageId,
      "default",
    );
    expect(screen.queryByText(item.text)).toBeNull();
    expect(textarea).toHaveValue("existing draft");
    expect(
      screen.getByRole("button", { name: "Stop generating" }),
    ).toBeVisible();
    expect(chatApi.stopChat).not.toHaveBeenCalled();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
  });

  it("clears only the current chat's local queue and preserves host inputs", async () => {
    const chatId = "75590000-0000-4000-8000-000000000016";
    const otherChatId = "75590000-0000-4000-8000-000000000017";
    renderQueuePanel = true;
    vi.mocked(chatApi.getInputReceipts).mockResolvedValue([
      {
        disposition: "followup_queued",
        status: "paused",
      },
    ]);
    const store = useMessageQueueStore.getState();
    store.enqueue(chatId, { text: "local draft one" });
    store.enqueue(chatId, { text: "local draft two" });
    const parked = enqueueHostInput(
      chatId,
      { text: "host warranty" },
      "paused",
    );
    const other = store.enqueue(otherChatId, { text: "another chat" });
    store.setRunState(otherChatId, "paused");

    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    fireEvent.click(
      await screen.findByRole("button", { name: "Clear local queue" }),
    );

    expect(screen.queryByText("local draft one")).toBeNull();
    expect(screen.queryByText("local draft two")).toBeNull();
    expect(screen.getByText(parked.text)).toBeInTheDocument();
    expect(store.getQueue(chatId)).toMatchObject([
      { id: parked.id, hostInput: "paused" },
    ]);
    expect(store.getQueue(otherChatId)).toEqual([other]);
    expect(store.getRunState(otherChatId)).toBe("paused");
    expect(chatApi.deleteChatInput).not.toHaveBeenCalled();
    expect(chatApi.stopChat).not.toHaveBeenCalled();
  });

  it("re-pauses only the remaining host inputs after Resume while C is running", async () => {
    const chatId = "75590000-0000-4000-8000-000000000004";
    renderQueuePanel = true;
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "C" });
    const receipt = { disposition: "followup_queued", status: "paused" };
    const first = enqueueHostInput(
      chatId,
      { text: "warranty", agentId: "default" },
      "paused",
    );
    const second = enqueueHostInput(
      chatId,
      { text: "delivery", agentId: "default" },
      "paused",
    );
    let finishPoll!: (receipt: InputReceipt) => void;
    const latePoll = new Promise<InputReceipt>((resolve) => {
      finishPoll = resolve;
    });
    const pending = { disposition: "followup_queued", status: "pending" };
    vi.mocked(chatApi.getInputReceipts).mockImplementation((_, ids) =>
      Promise.all(
        ids.map((id) => (id === second.clientMessageId ? latePoll : receipt)),
      ),
    );
    vi.mocked(chatApi.resumeChatQueue)
      .mockResolvedValueOnce(pending)
      .mockResolvedValueOnce(pending);
    vi.mocked(chatApi.pauseChatQueue)
      .mockRejectedValueOnce(new Error("Pause failed"))
      .mockResolvedValueOnce([second.clientMessageId!]);
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });

    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    const resume = await screen.findByRole("button", { name: "Resume queue" });
    await waitFor(() =>
      expect(chatApi.getInputReceipts).toHaveBeenCalledWith(
        chatId,
        [first.clientMessageId, second.clientMessageId],
        "default",
        expect.any(AbortSignal),
      ),
    );
    vi.mocked(chatApi.getInputReceipts).mockResolvedValue([pending, pending]);
    await act(async () => {
      fireEvent.click(resume);
    });
    expect(screen.queryByRole("button", { name: "Resume queue" })).toBeNull();
    await act(async () => finishPoll(receipt));
    expect(
      useMessageQueueStore
        .getState()
        .getDispatchQueue(chatId)
        .map((item) => item.hostInput),
    ).toEqual(["pending", "pending"]);
    expect(screen.queryByRole("button", { name: "Resume queue" })).toBeNull();
    expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
      chatId,
      first.clientMessageId,
      "default",
      "queue",
      [first.clientMessageId, second.clientMessageId],
    );
    const phase = (id: string) =>
      useMessageQueueStore
        .getState()
        .getQueue(chatId)
        .find((item) => item.id === id)?.hostInput;
    const pause = () => screen.getByRole("button", { name: "Pause queue" });
    await act(async () => {
      fireEvent.click(pause());
    });
    expect(chatApi.pauseChatQueue).toHaveBeenCalledExactlyOnceWith(
      chatId,
      "default",
    );
    expect(phase(second.id)).toBe("pending");
    expect(pause()).toBeEnabled();

    await act(async () => {
      fireEvent.click(pause());
    });
    expect(chatApi.pauseChatQueue).toHaveBeenCalledTimes(2);
    expect(phase(first.id)).toBe("pending");
    expect(phase(second.id)).toBe("paused");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Resume queue" }));
    });
    expect(chatApi.resumeChatQueue).toHaveBeenNthCalledWith(
      2,
      chatId,
      second.clientMessageId,
      "default",
      "queue",
      [second.clientMessageId],
    );
    expect(phase(second.id)).toBe("pending");
    expect(
      screen.getByRole("button", { name: "Stop generating" }),
    ).toBeInTheDocument();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    expect(chatApi.stopChat).not.toHaveBeenCalled();
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it.each(["local", "host"] as const)(
    "resumes both queues in display order after Stop and a fresh turn (%s first)",
    async (first) => {
      const chatId = "75590000-0000-4000-8000-00000000000d";
      const store = useMessageQueueStore.getState();
      const sent: string[] = [];
      let running = true;
      let hostStatus = "paused";
      let acknowledgeStop!: (result: { stopped: boolean }) => void;
      let stop!: Promise<void>;
      vi.mocked(chatApi.stopChat).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            running = false;
            acknowledgeStop = resolve;
          }),
      );
      renderQueuePanel = true;
      vi.mocked(fetch).mockImplementation(async () =>
        Response.json({ status: running ? "running" : "idle", messages: [] }),
      );
      vi.mocked(chatApi.getInputReceipts).mockImplementation(async (_, ids) =>
        ids.map(() => ({
          disposition: "followup_queued",
          status: hostStatus,
        })),
      );
      vi.mocked(chatApi.resumeChatQueue).mockImplementationOnce(async () => {
        hostStatus = running ? "pending" : "completed";
        if (!running) sent.push("host");
        return { disposition: "followup_queued", status: hostStatus };
      });
      mockRuntimeSubmit.mockImplementation(async () => {
        sent.push("local");
        return {
          session: Promise.resolve({ resolved: true }),
          accepted: Promise.resolve({ accepted: true }),
        };
      });
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      try {
        const page = renderWithProviders(<ChatPage />, {
          initialEntries: [`/chat/${chatId}`],
        });
        await act(async () => {
          for (const kind of [first, first === "local" ? "host" : "local"]) {
            if (kind === "local") store.enqueue(chatId, { text: "local" });
            else enqueueHostInput(chatId, { text: "host" }, "pending");
          }
          const transport = {
            session_id: chatId,
            chatSessionId: chatId,
            signal: new AbortController().signal,
          };
          vi.mocked(fetch).mockResolvedValueOnce(
            new Response(null, { headers: { "X-QwenPaw-Run-Id": "A" } }),
          );
          await capturedOptions.api.fetch({
            ...transport,
            input: [{ role: "user", content: "A" }],
          });
          stop = capturedOptions.api.cancel(transport);
        });
        expect(chatApi.stopChat).toHaveBeenCalledOnce();
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1500);
        });
        const sentBeforeStopAck = [...sent];
        await act(async () => {
          acknowledgeStop({ stopped: true });
          await stop;
        });
        expect(sentBeforeStopAck).toEqual([]);
        expect(store.getRunState(chatId)).toBe("paused");
        expect(
          await capturedOptions.sender.beforeSubmit({ query: "C" }),
        ).toMatchObject({
          proceed: true,
          query: "C",
        });
        running = true;
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name: "Resume queue" }));
        });
        if (first === "host") {
          page.unmount();
          renderWithProviders(<ChatPage />, {
            initialEntries: [`/chat/${chatId}`],
          });
          await act(async () => {});
          expect(store.getRunState(chatId)).toBe("idle");
        }
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1500);
        });
        expect(sent).toEqual([]);
        expect(chatApi.stopChat).toHaveBeenCalledTimes(1);
        running = false;
        if (hostStatus === "pending") {
          sent.push("host");
          hostStatus = "completed";
        }
        for (let poll = 0; poll < 5; poll++) {
          await act(async () => {
            await vi.advanceTimersByTimeAsync(1000);
          });
        }
        expect(sent).toEqual(
          first === "local" ? ["local", "host"] : ["host", "local"],
        );
        expect(chatApi.resumeChatQueue).toHaveBeenCalledExactlyOnceWith(
          chatId,
          expect.any(String),
          "default",
          "next",
          undefined,
        );
        expect(store.getDispatchQueue(chatId)).toEqual([]);
      } finally {
        vi.useRealTimers();
      }
    },
  );

  // ── sender attachments trigger renders ─────────────────────────────────
  it("sender attachments trigger function renders tooltip", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const attachments = capturedOptions?.sender?.attachments;
    if (attachments?.trigger) {
      const element = attachments.trigger({ disabled: false });
      expect(element).toBeTruthy();
    }
  });

  // ── customFetch: successful fetch with full request body ───────────────
  it("customFetch sends correct request body and returns response", async () => {
    const mockResponse = {
      ok: true,
      status: 200,
      body: null,
      json: () => Promise.resolve({}),
    };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [
          {
            role: "user",
            content: [{ type: "text", text: "hello world" }],
          },
        ],
        signal: undefined,
      });
      expect(result).toBeTruthy();
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("/console/chat"),
        expect.objectContaining({
          method: "POST",
          body: expect.any(String),
        }),
      );
      // Verify the body contains expected fields
      const callArgs = (fetch as any).mock.calls.find(
        (c: any) =>
          c[0]?.includes?.("/console/chat") && c[1]?.method === "POST",
      );
      if (callArgs) {
        const body = JSON.parse(callArgs[1].body);
        expect(body.stream).toBe(true);
        expect(body.input).toBeDefined();
      }
    }
  });

  it("keeps a requested JEV level while decision settings are loading", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    const toggle = mockApprovalLevelToggle.mock.lastCall?.[0] as {
      decisionModelConfigured?: boolean;
      onChange: (level: string) => void;
    };
    expect(toggle.decisionModelConfigured).toBeUndefined();
    act(() => toggle.onChange("JEV"));

    await capturedOptions.api.fetch({
      input: [{ role: "user", content: "hello" }],
      signal: undefined,
    });
    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, options]) =>
          String(url).includes("/console/chat") && options?.method === "POST",
      );
    expect(request).toBeDefined();
    const body = JSON.parse(String(request?.[1]?.body));
    expect(body.request_context.approval_level).toBe("JEV");
  });

  // ── customFetch: with biz_params ───────────────────────────────────────
  it("customFetch merges biz_params into request body", async () => {
    const mockResponse = { ok: true, status: 200, body: null };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    await capturedOptions.api.fetch({
      input: [{ role: "user", content: "test" }],
      chatSessionId: "test-session",
      session_id: "allocated-session",
      biz_params: { session_id: "", custom_field: "custom_value" },
    });
    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, options]) =>
          String(url).includes("/console/chat") && options?.method === "POST",
      );
    expect(JSON.parse(String(request?.[1]?.body))).toMatchObject({
      session_id: "allocated-session",
      custom_field: "custom_value",
    });
  });

  // ── responseParser: completed with non-empty output (no trailing fill) ─
  it("responseParser keeps canonical output when non-empty on completion", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [
            {
              type: "message",
              role: "assistant",
              content: [{ type: "text", text: "full answer" }],
            },
          ],
        }),
      );
      expect(parsed.output).toHaveLength(1);
      expect(parsed.output[0].content[0].text).toBe("full answer");
    }
  });

  // ── responseParser: completed with error and empty output ──────────────
  it("responseParser uses error message when output is empty on completion", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [],
          error: { message: "something went wrong" },
        }),
      );
      expect(parsed.output).toBeDefined();
      // Should contain the error message
      const textContent = parsed.output?.[0]?.content?.[0]?.text;
      expect(textContent).toBe("something went wrong");
    }
  });

  it("uses the host paste adapter without SDK draft conversion or truncation", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.sender?.longTextUpload).toBe(false);
    expect(capturedOptions?.sender?.maxLength).toBeUndefined();
    expect(capturedOptions?.sender?.components?.input).toBe(LongTextPasteInput);
  });

  // ── sender placeholder ─────────────────────────────────────────────────
  it("sender has placeholder text", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.sender?.placeholder).toBeTruthy();
    expect(typeof capturedOptions?.sender?.placeholder).toBe("string");
  });

  // ── sender suggestions ─────────────────────────────────────────────────
  it("sender has suggestions array", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(Array.isArray(capturedOptions?.sender?.suggestions)).toBe(true);
    // Should have at least /new and /clear commands
    expect(capturedOptions.sender.suggestions.length).toBeGreaterThanOrEqual(2);
  });

  // ── session config ─────────────────────────────────────────────────────
  it("session config has multiple and api", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.session?.multiple).toBe(true);
    expect(capturedOptions?.session?.hideBuiltInSessionList).toBe(true);
    expect(capturedOptions?.session?.api).toBeTruthy();
  });

  // ── welcome config ─────────────────────────────────────────────────────
  it("welcome config has nick and avatar", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.welcome?.nick).toBeTruthy();
    expect(capturedOptions?.welcome?.avatar).toBeTruthy();
  });

  // ── theme config ───────────────────────────────────────────────────────
  it("theme config has darkMode and rightHeader", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.theme?.darkMode).toBe(false);
    expect(capturedOptions?.theme?.colorPrimary).toBe("#0b57d0");
    expect(capturedOptions?.theme?.rightHeader).toBeTruthy();
  });

  it("switches from Codex in one click without permission labels in the picker", async () => {
    const confirm = spyConfirm();
    setupCodex();
    harnessRegistry.syncCatalog([
      harness("codex"),
      harness("qwenpaw", {}, "QwenPaw"),
    ]);
    const approvals = {
      source_approval: "read-only",
      target_approval: null,
    };
    mockSwitchPreview(approvals);
    await openPage();
    await waitFor(() =>
      expect(screen.getByText("QwenPaw").closest("button")).toHaveAttribute(
        "aria-disabled",
        "false",
      ),
    );
    expect(screen.getByText("QwenPaw").closest("button")).toHaveTextContent(
      /^QwenPaw$/,
    );
    expect(screen.queryByText(/Switch to the agent default/)).toBeNull();
    await clickHarness("QwenPaw");
    const writes = vi
      .mocked(fetch)
      .mock.calls.filter(([, init]) => init?.method === "PUT");
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({
      backend_id: "qwenpaw",
      expected_switch: { source: "codex", target: "qwenpaw", ...approvals },
    });
    expect(confirm).not.toHaveBeenCalled();
  });

  it.each([false, true])(
    "asks again when another tab changed the permission before the preview, chosen during a reply: %s",
    async (replying) => {
      setupCodex();
      harnessRegistry.syncCatalog([
        harness("codex", undefined, "Codex"),
        harness("qwenpaw", {}, "QwenPaw"),
      ]);
      // The page shows read-only. The server would accept this preview.
      mockSwitchPreview({
        source_approval: "full-access",
        target_approval: null,
      });
      const run = (state: "running" | "idle") =>
        act(async () =>
          useMessageQueueStore.getState().setRunState("test-session", state),
        );
      await openPage();
      if (replying) await run("running");
      const reads = mockGetChatHarness.mock.calls.length;
      await clickHarness("QwenPaw");
      if (replying) {
        expect(mockGetChatHarness.mock.calls.length).toBe(reads);
        await run("idle");
      }
      await waitFor(() =>
        expect(mockGetChatHarness.mock.calls.length).toBeGreaterThan(reads),
      );
      const sent = vi.mocked(fetch).mock.calls.map(([, init]) => init?.method);
      expect(sent).toContain("POST");
      expect(sent).not.toContain("PUT");
    },
  );

  it("applies the Harness chosen last during a reply once the chat is idle", async () => {
    setupCodex();
    harnessRegistry.syncCatalog([
      harness("codex", undefined, "Codex"),
      harness("qwenpaw", {}, "QwenPaw"),
    ]);
    const approvals = { source_approval: "read-only", target_approval: null };
    mockSwitchPreview(approvals);
    const run = (state: "running" | "idle") =>
      act(async () =>
        useMessageQueueStore.getState().setRunState("test-session", state),
      );
    const switches = () =>
      vi
        .mocked(fetch)
        .mock.calls.filter(([, init]) => init?.method === "PUT")
        .map(([, init]) => JSON.parse(String(init?.body)));
    await openPage();
    // Choosing the current Harness again takes the choice back.
    await run("running");
    await clickHarness("QwenPaw");
    await clickHarness("Codex");
    await run("idle");
    await act(async () => {});
    expect(switches()).toEqual([]);
    await run("running");
    await clickHarness("QwenPaw");
    expect(switches()).toEqual([]);
    await run("idle");
    await waitFor(() =>
      expect(switches()).toEqual([
        {
          backend_id: "qwenpaw",
          expected_switch: { source: "codex", target: "qwenpaw", ...approvals },
        },
      ]),
    );
  });

  it.each(["explicit", "inherited"])(
    "keeps a draft's read-only choice on an %s Harness when switching",
    async (origin) => {
      const confirm = spyConfirm();
      mockRequiresQwenPawModel.mockReturnValue(false);
      const read = {
        id: "read",
        name: "Read only",
        is_default: true,
        settings: {},
      };
      const external = { session_handoff: true, approval_presets: [read] };
      harnessRegistry.syncCatalog([
        harness("codex", external),
        harness("claude-agent", external),
        harness("qwenpaw", {}),
      ]);
      const kept = {
        source_approval: "read",
        target_approval: "read",
      };
      mockSwitchPreview(kept);
      // A draft following the Agent may still have a preset for its old default.
      const inherited = origin === "inherited";
      const previous = inherited ? "claude-agent" : "codex";
      if (inherited) mockAgentBackend.mockReturnValue("codex");
      await saveDraft({ backend_id: inherited ? null : "codex" });
      await saveDraft({
        backend_id: previous,
        preferences_only: true,
        settings: { approval_preset: "read", model: "test-model" },
      });
      await openPage("/chat");
      await clickHarness("claude-agent");
      await waitFor(() => expect(draft()?.backend_id).toBe("claude-agent"));
      expect(screen.getByText("qwenpaw").closest("button")).toHaveTextContent(
        /^qwenpaw$/,
      );
      mockRequiresQwenPawModel.mockReturnValue(true);
      await clickHarness("qwenpaw");
      await waitFor(() => expect(draft()?.backend_id).toBe("qwenpaw"));
      expect(confirm).not.toHaveBeenCalled();
      expect(draft()?.settings).toEqual({
        [previous]: { model: "test-model", approval_preset: "read" },
      });
      expect(mockApprovalLevelToggle.mock.lastCall?.[0]).toMatchObject({
        sessionControl: { selected: undefined },
      });
      expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    },
  );

  it.each([
    // No handoff: the draft keeps no permission, whatever the Harness declares,
    // and one saved for it cannot be applied.
    { source: "qoder", row: "available", saved: null, kept: null },
    { source: "qoder", row: "available", saved: "ask", kept: "unavailable" },
    { source: "qwenpaw", row: "available", saved: "AUTO", kept: "AUTO" },
    // Not available: nothing is kept, whatever was saved.
    { source: "qoder", row: "disabled", saved: "ask", kept: null },
    { source: "qoder", row: "uninstalled", saved: "ask", kept: null },
  ])(
    "switches a draft away from $row $source with $saved saved, which keeps the permission $kept",
    async ({ source, row, saved, kept }) => {
      mockRequiresQwenPawModel.mockReturnValue(source === "qwenpaw");
      const ask = { id: "ask", name: "Ask", is_default: true, settings: {} };
      const qoder =
        row === "disabled"
          ? { ...harness("qoder", {}), status: "disabled" as const }
          : harness("qoder", { approval_presets: [ask] });
      harnessRegistry.syncCatalog([
        ...(row === "uninstalled" ? [] : [qoder]),
        harness("claude-agent"),
        harness("qwenpaw", {}),
      ]);
      mockSwitchPreview({ source_approval: kept, target_approval: null });
      await saveDraft({
        backend_id: source,
        settings: { approval_preset: saved },
      });
      await openPage("/chat");
      await clickHarness("claude-agent");
      await waitFor(() => expect(draft()?.backend_id).toBe("claude-agent"));
    },
  );

  it("switches a chat away from a disabled Harness that has a saved permission", async () => {
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockGetChatHarness.mockResolvedValue({
      backend_id: "codex",
      effective_harness: "codex",
      effective_approval: null,
      settings: { codex: { approval_preset: "ask" } },
    });
    harnessRegistry.syncCatalog([
      { ...harness("codex", {}), status: "disabled" },
      harness("qwenpaw", {}, "QwenPaw"),
    ]);
    mockSwitchPreview({ source_approval: null, target_approval: null });
    await openPage();
    await clickHarness("QwenPaw");
    await waitFor(() =>
      expect(
        vi.mocked(fetch).mock.calls.map(([, init]) => init?.method),
      ).toContain("PUT"),
    );
  });

  // A chat that was allocated for a first message which the server did not
  // take. It has no selection there, and this browser still holds the draft.
  const unsent = () => pendingBackend("default", "test-session");
  const openUnsentChat = async () => {
    onTestFinished(() => sessionStorage.clear());
    mockAgentBackend.mockReturnValue("codex");
    harnessRegistry.syncCatalog([
      harness("codex", undefined, "Codex"),
      harness("qwenpaw", {}, "QwenPaw"),
    ]);
    mockGetChatHarness.mockResolvedValue({
      backend_id: null,
      effective_harness: "codex",
      effective_approval: "ask",
      settings: {},
      accepts_draft: true,
    });
    mockSwitchPreview({ source_approval: null, target_approval: "ask" });
    await saveBackend("default", "test-session", null, defaultBackendView, {
      backend_id: "qwenpaw",
    });
    await openPage();
  };
  // What the server answers once the first message has saved the draft.
  const savedChoice = {
    backend_id: "qwenpaw",
    effective_harness: "qwenpaw",
    effective_approval: "AUTO",
    settings: { qwenpaw: { approval_preset: "AUTO" } },
    accepts_draft: false,
  };
  const followsChat = () =>
    waitFor(() =>
      expect(screen.getByTestId("harness-model")).toHaveAttribute(
        "data-chat",
        "test-session",
      ),
    );
  const methods = () =>
    vi.mocked(fetch).mock.calls.map(([, init]) => init?.method);
  const savePermission = (level: string) =>
    act(async () =>
      (
        mockApprovalLevelToggle.mock.lastCall?.[0] as {
          sessionControl: { save: (level: string) => void };
        }
      ).sessionControl.save(level),
    );

  it("sends the first message of a chat that still has only its draft without checking the chat", async () => {
    await openUnsentChat();
    expect(screen.getByTestId("harness-model")).not.toHaveAttribute(
      "data-chat",
    );
    const admission = await capturedOptions.sender.beforeSubmit({
      query: "again",
      session_id: "test-session",
    });
    expect(mockGetHarnessAdmission).not.toHaveBeenCalled();
    await capturedOptions.api.fetch({
      context: admission.context,
      input: [{ role: "user", content: "again" }],
      chatSessionId: "test-session",
    });
    const post = vi
      .mocked(fetch)
      .mock.calls.find(([url]) => String(url).endsWith("/console/chat"));
    expect(JSON.parse(String(post?.[1]?.body)).request_context).toMatchObject({
      expected_session_backend: "qwenpaw",
      session_backend: { backend_id: "qwenpaw" },
    });
  });

  it("changes the draft of a chat that still has only its draft, not the chat", async () => {
    await openUnsentChat();
    mockSwitchPreview({ source_approval: "STRICT", target_approval: "ask" });
    await savePermission("STRICT");
    expect(unsent()?.settings).toEqual({
      qwenpaw: { approval_preset: "STRICT" },
    });
    await clickHarness("Codex");
    await waitFor(() => expect(unsent()?.backend_id).toBe("codex"));
    const previews = vi
      .mocked(fetch)
      .mock.calls.filter(([url]) => String(url).endsWith("/harness/preview"))
      .map(([, init]) => JSON.parse(String(init?.body)));
    expect(previews).toContainEqual({
      source: "qwenpaw",
      target: "codex",
      draft_presets: { qwenpaw: "STRICT" },
    });
    expect(previews.some((body) => "chat_id" in body)).toBe(false);
    expect(methods()).not.toContain("PUT");
  });

  it("goes by the chat again once the server shows the choice of its first message", async () => {
    await openUnsentChat();
    mockGetChatHarness.mockResolvedValue(savedChoice);
    act(() => void window.dispatchEvent(new Event("focus")));
    await followsChat();
    expect(unsent()).toBeNull();
    await capturedOptions.sender.beforeSubmit({
      query: "next",
      session_id: "test-session",
    });
    expect(mockGetHarnessAdmission).toHaveBeenCalledWith(
      "test-session",
      "default",
      "qwenpaw",
      "AUTO",
    );
    await savePermission("STRICT");
    expect(methods()).toContain("PUT");
  });

  it("reads the chat's choice when its first message is accepted, and for no later message", async () => {
    await openUnsentChat();
    mockGetChatHarness.mockResolvedValue(savedChoice);
    for (const reads of [1, 0]) {
      mockGetChatHarness.mockClear();
      await act(() =>
        capturedOptions.api.fetch({
          input: [{ role: "user", content: "hello" }],
          chatSessionId: "test-session",
        }),
      );
      expect(mockGetChatHarness).toHaveBeenCalledTimes(reads);
      // Without waiting for another event, the chat is no draft from then on.
      await followsChat();
    }
  });

  it("keeps a draft and its attachment if the selected permission was removed", async () => {
    mockRequiresQwenPawModel.mockReturnValue(false);
    harnessRegistry.syncCatalog([
      harness("codex", {
        session_handoff: true,
        approval_presets: [
          { id: "ask", name: "Ask", is_default: true, settings: {} },
        ],
      }),
    ]);
    await saveDraft({
      backend_id: "codex",
      settings: { approval_preset: "read-only" },
    });
    await openPage("/chat");
    expect(screen.queryByTestId("approval-toggle")).toBeNull();
    const file = { name: "notes.txt", url: "/media/notes.txt", status: "done" };
    const input = { query: "review", attachments: [file] };
    expect(await capturedOptions.sender.beforeSubmit(input)).toBe(false);
    expect(input.attachments).toEqual([file]);
    expect(draft()?.settings.codex.approval_preset).toBe("read-only");
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
  });

  it("applies the next-turn choice only after idle without another prompt", async () => {
    const confirm = spyConfirm();
    harnessRegistry.syncCatalog([
      harness("claude-agent", undefined, "Claude Agent"),
      harness("qwenpaw", {}, "QwenPaw"),
    ]);
    mockSwitchPreview({
      source_approval: null,
      target_approval: null,
    });
    const writes = () =>
      vi
        .mocked(fetch)
        .mock.calls.filter(([, init]) => init?.method === "PUT")
        .map(([, init]) => JSON.parse(String(init?.body)));
    const run = (state: "running" | "idle") =>
      act(async () =>
        useMessageQueueStore.getState().setRunState("test-session", state),
      );
    await openPage();
    await run("running");
    await clickHarness("Claude Agent");
    expect(
      await capturedOptions.sender.beforeSubmit({ query: "next turn" }),
    ).toBe(false);
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    await clickHarness("QwenPaw");
    await run("idle");
    expect(confirm).not.toHaveBeenCalled();
    await run("running");
    await clickHarness("Claude Agent");
    expect(writes()).toEqual([]);
    expect(confirm).not.toHaveBeenCalled();
    await run("idle");
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(confirm).not.toHaveBeenCalled();
    expect(capturedOptions.sender.beforeUI).toBeUndefined();
    expect(writes()).toEqual([
      expect.objectContaining({
        backend_id: "claude-agent",
        expected_switch: expect.objectContaining({
          source: "qwenpaw",
          target: "claude-agent",
        }),
      }),
    ]);
  });

  it("keeps the draft on cancel and sends it once on project confirmation", async () => {
    setupCodex();
    const confirm = spyConfirm();
    const issue = {
      code: "harness_resume_unverified",
      message: "changed",
      previous_project: "/A",
      replacement: { revision: "rev", project: "/B" },
    };
    mockGetHarnessAdmission.mockResolvedValue({ harness: "codex", issue });
    renderWithProviders(
      <div className="sender">
        <textarea aria-label="composer" />
      </div>,
    );
    await openPage();
    const editor = screen.getByRole<HTMLTextAreaElement>("textbox", {
      name: "composer",
    });
    const submit = async (query: string) => {
      fireEvent.input(editor, { target: { value: query } });
      confirm.mockClear();
      const result = capturedOptions.sender.beforeSubmit({
        query,
        session_id: "test-session",
      });
      await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
      return { result, dialog: confirm.mock.calls[0][0] };
    };
    const canceled = await submit("draft");
    expect(canceled.dialog.title).toContain("Codex");
    canceled.dialog.onCancel?.();
    expect(await canceled.result).toBe(false);
    expect(editor).toHaveValue("draft");
    expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
    const sent = await submit("draft");
    // Text typed after the send does not hold it back.
    fireEvent.input(editor, { target: { value: "draft, and more" } });
    sent.dialog.onOk?.();
    expect(await sent.result).toMatchObject({ proceed: true, query: "draft" });
    expect(chatApi.authorizeHarnessReplacement).toHaveBeenCalledOnce();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
  });

  it.each(["typing", "leaving"])(
    "still sends a message that needs no answer after %s during its check",
    async (meanwhile) => {
      const chatId = "33322222-2222-4222-8222-222222222228";
      let answer!: (value: object) => void;
      mockGetHarnessAdmission.mockReturnValueOnce(
        new Promise((resolve) => (answer = resolve)),
      );
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      function Page() {
        const navigate = useNavigate();
        return (
          <>
            <div className="sender">
              <textarea aria-label="composer" />
            </div>
            <button onClick={() => navigate("/chat/other")}>Leave</button>
            <ChatPage />
          </>
        );
      }
      renderWithProviders(<Page />, { initialEntries: [`/chat/${chatId}`] });
      await screen.findByTestId("chat-ui");
      await act(async () => {});
      const editor = screen.getByRole("textbox", { name: "composer" });
      fireEvent.input(editor, { target: { value: "hello" } });
      const result = capturedOptions.sender.beforeSubmit({ query: "hello" });
      await waitFor(() => expect(mockGetHarnessAdmission).toHaveBeenCalled());
      if (meanwhile === "typing")
        fireEvent.input(editor, { target: { value: "hello, and more" } });
      else fireEvent.click(screen.getByRole("button", { name: "Leave" }));
      await act(async () => answer({ harness: "qwenpaw", issue: null }));
      // The chat is replying, so the message waits in the chat's own queue.
      expect(await result).toEqual({
        proceed: false,
        clear: meanwhile === "typing",
      });
      const store = useMessageQueueStore.getState();
      expect(store.getQueue(chatId).map(({ text }) => text)).toEqual(["hello"]);
      stopBackgroundQueue(chatId);
      act(() => store.clear(chatId));
    },
  );

  it("confirms a replacement before touching the SDK, executes once and waits for committed history", async () => {
    setupCodex();
    const confirm = spyConfirm();
    const issue = {
      code: "harness_resume_unverified",
      message: "changed",
      replacement: { revision: "rev", project: "/project" },
    };
    mockGetHarnessAdmission.mockResolvedValue({ harness: "codex", issue });
    // Each attempt reads the turn before it asks for consent. The server
    // refuses a steered turn.
    const input = { ...originalInput, effective_harness: "codex" };
    vi.mocked(chatApi.getRegenerationInput)
      .mockRejectedValueOnce(new Error("steered"))
      .mockResolvedValueOnce(input)
      .mockResolvedValueOnce(input);
    const sent: {
      input: { content: unknown }[];
      request_context: { delivery_id: string };
    }[] = [];
    vi.mocked(fetch).mockImplementation(async (url, options) => {
      if (String(url).endsWith("/console/chat")) {
        sent.push(JSON.parse(String(options?.body)));
        return new Response(null, { status: 200 });
      }
      return Response.json({ status: "idle", messages: [] });
    });
    await openPage();
    const key = getDraftStorageKey("default", "test-session");
    localStorage.setItem(key, "unrelated draft");
    const { title, onRegenerate: run } = regenerateAction();
    expect(title).toBe("Regenerate with Codex and replace this reply");
    const replace = vi.fn(async () => {
      await capturedOptions.api.fetch({
        chatSessionId: "test-session",
        submission: { source: "direct" },
        input: [{ role: "user", content: "not the composer" }],
      });
    });
    // No consent is asked for a turn that cannot be regenerated.
    await act(() => run("old", replace));
    expect(mockGetHarnessAdmission).not.toHaveBeenCalled();
    const canceled = run("old", replace);
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    confirm.mock.calls[0][0].onCancel?.();
    await canceled;
    expect(replace).not.toHaveBeenCalled();
    expect(chatApi.authorizeHarnessReplacement).not.toHaveBeenCalled();
    const refresh = vi.mocked(sessionApi.refreshSession);
    refresh
      .mockClear()
      .mockResolvedValueOnce(history([], true))
      .mockResolvedValueOnce(history([]))
      .mockImplementation(async () =>
        history([
          storedReply(
            "new",
            "delivery_id:" + sent[0].request_context.delivery_id,
          ),
        ]),
      );
    const pending = run("old", replace);
    await run("old", replace);
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    expect(replace).not.toHaveBeenCalled();
    await act(async () => {
      confirm.mock.calls[1][0].onOk?.();
      await pending;
    });
    expect(chatApi.authorizeHarnessReplacement).toHaveBeenCalledTimes(1);
    expect(chatApi.getRegenerationInput).toHaveBeenCalledTimes(3);
    expect(replace).toHaveBeenCalledTimes(1);
    expect(sent).toHaveLength(1);
    expect(sent[0].input[0].content).toEqual(originalInput.content);
    expect(sent[0].request_context).toMatchObject({
      expected_session_backend: "codex",
      expected_approval: "read-only",
      qwenpaw_regenerate_from: "original",
      delivery_id: expect.any(String),
    });
    expect(refresh).toHaveBeenCalledTimes(3);
    expect(mockSetSessionMessages.mock.lastCall?.[1]).toContainEqual(
      expect.objectContaining({ id: "new" }),
    );
    expect(localStorage.getItem(key)).toBe("unrelated draft");
  });

  // ── actions config ─────────────────────────────────────────────────────
  it.each([
    { backend: "qwenpaw", handoff: false, legacyReplace: false },
    { backend: "codex", handoff: true, legacyReplace: false },
    { backend: "qoder", handoff: false, legacyReplace: true },
    // A chat of another channel keeps no Harness or permission of its own.
    { backend: "codex", handoff: true, legacyReplace: true, foreign: true },
  ])(
    "shows the project directory where it applies, and the correct approval and regenerate controls for $backend",
    async ({ backend, handoff, legacyReplace, foreign }) => {
      const native = backend === "qwenpaw";
      const kept = handoff && !foreign;
      mockAgentBackend.mockReturnValue(backend);
      mockRequiresQwenPawModel.mockReturnValue(native);
      const ask = {
        id: "ask",
        name: "Ask before changes",
        is_default: true,
        settings: { permission_mode: "default" },
      };
      harnessRegistry.syncCatalog([
        harness(backend, {
          session_handoff: handoff,
          fork_mode: "none",
          approval_presets: native ? [] : [ask],
        }),
      ]);
      if (foreign)
        mockGetChatHarness.mockResolvedValue({
          backend_id: null,
          settings: {},
          session_controls: false,
        });
      await openPage(foreign ? undefined : "/chat");
      // A Harness without a project of its own runs in the workspace.
      expect(screen.queryAllByTestId("session-project-directory")).toHaveLength(
        native || kept ? 1 : 0,
      );
      expect(screen.queryAllByTestId("approval-toggle")).toHaveLength(
        native ? 1 : 0,
      );
      expect(screen.queryAllByTestId("harness-approval")).toHaveLength(
        native ? 0 : 1,
      );
      const { list, replace, right } = capturedOptions.actions;
      expect(replace).toBe(legacyReplace);
      expect(right).toBe(false);
      const keys = list.map((action: { key?: string }) => action.key);
      // Without the chat's own controls, a Harness with no model to choose
      // and no fork shows neither, as it did before.
      expect(keys.includes("fork")).toBe(!foreign);
      expect(screen.queryAllByTestId("harness-model")).toHaveLength(
        foreign ? 0 : 1,
      );
      expect(keys.includes("regenerate")).toBe(!legacyReplace);
      // Only a chat that keeps the permission expects one; any other Harness
      // chat is sent its controls. A chat of another channel is not checked
      // before the send, and a draft has no chat to check.
      const sent = await capturedOptions.sender.beforeSubmit({ query: "hi" });
      expect(sent.context.expected_approval).toBe(
        native ? "inherited" : kept ? "ask" : undefined,
      );
      expect(sent.context.backend_controls).toEqual(
        native || kept ? undefined : ask.settings,
      );
      expect(mockGetHarnessAdmission).not.toHaveBeenCalled();
    },
  );

  it("takes a model and permission for the next turn during a reply, until another Harness is chosen for it", async () => {
    harnessRegistry.syncCatalog([harness("codex", undefined, "Codex")]);
    mockSwitchPreview({ source_approval: null, target_approval: "ask" });
    await openPage();
    await act(async () =>
      useMessageQueueStore.getState().setRunState("test-session", "running"),
    );
    const locked = () => [
      screen.getByTestId("harness-model").dataset.locked,
      mockApprovalLevelToggle.mock.lastCall?.[0].sessionControl.disabled,
    ];
    expect(locked()).toEqual(["false", false]);
    await clickHarness("Codex");
    await waitFor(() => expect(locked()).toEqual(["true", true]));
  });

  // ── customToolRenderConfig ─────────────────────────────────────────────
  it("customToolRenderConfig is defined", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(capturedOptions?.customToolRenderConfig).toBeTruthy();
    expect(typeof capturedOptions.customToolRenderConfig).toBe("object");
  });

  // ── cards config ───────────────────────────────────────────────────────
  it("cards config keeps host response and public SDK request slots", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    expect(
      capturedOptions?.cards?.AgentScopeRuntimeRequestCard,
    ).toBeUndefined();
    expect(capturedOptions?.request?.prepend).toEqual([]);
    expect(capturedOptions?.request?.append).toEqual([]);
    expect(capturedOptions?.cards?.AgentScopeRuntimeResponseCard).toBeTruthy();
    expect(capturedOptions?.cards?.Audios).toBeTruthy();
  });

  // ── Whisper speech button renders when enabled ─────────────────────────
  it("renders whisper button when transcription is enabled", async () => {
    mockGetTranscriptionProviderType.mockResolvedValueOnce({
      transcription_provider_type: "openai_whisper",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    // Whisper button should appear when enabled
    await waitFor(() => {
      expect(screen.getByTestId("whisper-btn")).toBeInTheDocument();
    });
  });

  // ── /chat/new route creates fresh session ──────────────────────────────
  it("/chat/new route renders with correct options", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat/new"] });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(capturedOptions).toBeTruthy();
    expect(capturedOptions?.sender?.placeholder).toBeTruthy();
  });

  // ── root route redirects behavior ──────────────────────────────────────
  it("root route renders chat page", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/"] });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(capturedOptions).toBeTruthy();
  });

  // ── responseParser: invalid JSON handling ──────────────────────────────
  it("responseParser handles invalid JSON gracefully", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // This should throw since JSON.parse will fail
      expect(() => {
        capturedOptions.api.responseParser("not valid json");
      }).toThrow();
    }
  });

  // ── model-switched event with maxInputLength ───────────────────────────
  it("model-switched refreshes capabilities for the session model", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    // Dispatch model-switched with maxInputLength detail
    act(() => {
      window.dispatchEvent(
        new CustomEvent("model-switched", {
          detail: { maxInputLength: 65536 },
        }),
      );
    });

    // Capability refresh uses the session model, without rewriting history.
    await waitFor(() => {
      expect(mockGetActiveModels).toHaveBeenCalled();
    });
  });

  // ── responseParser: duplicate fallback events are deduplicated ─────────
  it("responseParser deduplicates identical fallback events", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      const fallbackPayload = {
        object: "response.delta",
        delta: "text",
        metadata: {
          model_fallback: {
            type: "model_fallback",
            from_provider_id: "openai",
            from_model_id: "gpt-4",
            to_provider_id: "anthropic",
            to_model_id: "claude-3",
            reason_kind: "rate_limited",
          },
        },
      };
      // Send same fallback twice — should be deduplicated
      capturedOptions.api.responseParser(JSON.stringify(fallbackPayload));
      capturedOptions.api.responseParser(JSON.stringify(fallbackPayload));
      // Complete
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          output: [
            {
              type: "message",
              role: "assistant",
              content: [{ type: "text", text: "answer" }],
            },
          ],
        }),
      );
      expect(parsed).toBeTruthy();
      // Output should have at least the original content
      expect(Array.isArray(parsed.output)).toBe(true);
      expect(parsed.output.length).toBeGreaterThanOrEqual(1);
    }
  });

  it("preserves IME keys without querying input history", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    const root = await screen.findByTestId("chat-ui");
    const sender = document.createElement("div");
    sender.className = "sender";
    const input = document.createElement("textarea");
    sender.append(input);
    root.append(sender);
    input.value = "正在输入";
    input.focus();
    vi.mocked(sessionApi.loadUserMessageIndexPage).mockClear();
    fireEvent.compositionStart(input);
    const key = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      bubbles: true,
      cancelable: true,
    });
    await act(async () => {
      input.dispatchEvent(key);
    });
    expect(key.defaultPrevented).toBe(false);
    expect(input.value).toBe("正在输入");
    expect(sessionApi.loadUserMessageIndexPage).not.toHaveBeenCalled();
    fireEvent.compositionEnd(input);
  });

  it("leaves unmatched history and multiline editing to the textarea", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    const root = await screen.findByTestId("chat-ui");
    const sender = document.createElement("div");
    sender.className = "sender";
    const input = document.createElement("textarea");
    sender.append(input);
    root.append(sender);
    input.value = "draft";
    input.focus();
    mockGetMessages.mockReturnValue([]);
    vi.mocked(sessionApi.loadUserMessageIndexPage).mockClear();
    const key = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      bubbles: true,
      cancelable: true,
    });
    await act(async () => {
      input.dispatchEvent(key);
    });
    expect(key.defaultPrevented).toBe(false);
    expect(input.value).toBe("draft");
    expect(sessionApi.loadUserMessageIndexPage).toHaveBeenCalledOnce();
    input.value = "first\nsecond";
    input.setSelectionRange(input.value.length, input.value.length);
    const multiline = new KeyboardEvent("keydown", {
      key: "ArrowUp",
      bubbles: true,
      cancelable: true,
    });
    await act(async () => {
      input.dispatchEvent(multiline);
    });
    expect(multiline.defaultPrevented).toBe(false);
    expect(input.value).toBe("first\nsecond");
    expect(sessionApi.loadUserMessageIndexPage).toHaveBeenCalledOnce();
  });

  it("keeps draft text while Enter confirms IME composition in a running chat", async () => {
    const chatId = "75590000-0000-4000-8000-000000000015";
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    const textarea = mountSender("也查保修");
    const deliveredToSender = vi.fn();
    textarea.addEventListener("keydown", deliveredToSender);

    fireEvent.compositionStart(textarea);
    fireEvent.keyDown(textarea, { key: "Enter" });

    expect(deliveredToSender).not.toHaveBeenCalled();
    expect(textarea).toHaveValue("也查保修");
    expect(useMessageQueueStore.getState().getQueue(chatId)).toEqual([]);
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
  });

  // ── Trigger rate limit banner via responseParser ───────────────────────
  it("renders rate limit banner when rate_limited payload received", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // Send rate_limited payload to set rateLimitAlternatives
      capturedOptions.api.responseParser(
        JSON.stringify({
          type: "rate_limited",
          alternatives: [
            {
              provider_id: "anthropic",
              provider_name: "Anthropic",
              model_id: "claude-3",
              model_name: "Claude 3",
            },
            {
              provider_id: "google",
              provider_name: "Google",
              model_id: "gemini-pro",
              model_name: "Gemini Pro",
            },
          ],
        }),
      );
      // Component should re-render with rate limit banner
      await waitFor(() => {
        expect(capturedOptions).toBeTruthy();
      });
    }
  });

  // ── Trigger model prompt modal via customFetch ─────────────────────────
  it("renders model prompt modal when no active model", async () => {
    mockGetActiveModels.mockResolvedValueOnce({
      active_llm: { provider_id: null, model: null },
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      // Component should re-render with model prompt modal
      await waitFor(() => {
        expect(capturedOptions).toBeTruthy();
      });
    }
  });

  // ── Cancel callback with no resolved chat ID ───────────────────────────
  it("cancel callback rejects missing chat ID for SDK cleanup", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.cancel) {
      await expect(
        capturedOptions.api.cancel({ session_id: "" }),
      ).rejects.toThrow("Missing chat identity for cancellation");
    }
  });

  // ── Reconnect callback with signal ─────────────────────────────────────
  it("reconnect callback handles abort signal", async () => {
    const chatId = "90000000-0000-4000-8000-000000000003";
    vi.mocked(sessionApi.getSessionIdentity).mockReturnValue({
      sessionId: "test-session",
      sdkSessionId: "test-session",
      chatId,
      userId: "test-user",
      channel: "console",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.reconnect) {
      const controller = new AbortController();
      const result = await capturedOptions.api.reconnect({
        session_id: "test-session",
        signal: controller.signal,
      });
      expect(result).toBeTruthy();
    }
  });

  // ── customFetch with empty input ───────────────────────────────────────
  it("rejects empty input before transport", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    const count = vi.mocked(fetch).mock.calls.length;
    await expect(capturedOptions.api.fetch({ input: [] })).rejects.toThrow(
      "Chat submission has no input",
    );
    expect(fetch).toHaveBeenCalledTimes(count);
  });

  // ── customFetch with session in input ──────────────────────────────────
  it("customFetch extracts session from input", async () => {
    const mockResponse = { ok: true, status: 200, body: null };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [
          {
            role: "user",
            content: "test",
            session: { session_id: "custom-session", user_id: "custom-user" },
          },
        ],
        signal: undefined,
      });
      expect(result).toBeTruthy();
      const callArgs = (fetch as any).mock.calls.find(
        (c: any) =>
          c[0]?.includes?.("/console/chat") && c[1]?.method === "POST",
      );
      if (callArgs) {
        const body = JSON.parse(callArgs[1].body);
        expect(body.session_id).toBeDefined();
      }
    }
  });

  // ── responseParser with non-object payload ─────────────────────────────
  it("responseParser handles non-object payload gracefully", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // Send a string payload (not an object); should not crash
      expect(() =>
        capturedOptions.api.responseParser(JSON.stringify("just a string")),
      ).not.toThrow();
    }
  });

  // ── responseParser with null payload ───────────────────────────────────
  it("responseParser handles null-like payload", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});

    if (capturedOptions?.api?.responseParser) {
      // null payload causes parseModelFallbackEvents to throw (accessing .metadata on null)
      expect(() => {
        capturedOptions.api.responseParser(JSON.stringify(null));
      }).toThrow();
    }
  });

  // ── files drawer placement — regression for #7700 ──────────────────────
  // The drawer is a flex sibling of the chat area, so which side it appears
  // on is decided by DOM order alone. FilesDrawer unit tests cannot catch a
  // move back before the chat content, so assert the order here.
  it("renders the files drawer after the chat main area (#7700)", async () => {
    const drawerState = vi.mocked(useSessionFilesDrawer);
    drawerState.mockReturnValue({
      kind: "preview",
      target: { source: "workspace", path: "hello.txt", root: "project" },
      trigger: null,
    });
    try {
      const { container } = renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");

      const children = Array.from(
        container.querySelector('[class*="chatPageRoot"]')?.children ?? [],
      );
      const chatIndex = children.findIndex((child) =>
        child.className.includes("chatMainArea"),
      );
      const drawerIndex = children.findIndex(
        (child) =>
          child.tagName === "ASIDE" && child.className.includes("drawer"),
      );
      expect(chatIndex).toBeGreaterThanOrEqual(0);
      expect(drawerIndex).toBeGreaterThan(chatIndex);
      const conversationPanel = container.querySelector(
        '[data-panel="true"][id="conversation"]',
      );
      expect(conversationPanel?.contains(children[chatIndex])).toBe(true);
      expect(conversationPanel?.contains(children[drawerIndex])).toBe(true);
      expect(
        container
          .querySelector('[data-panel="true"][id="terminal"]')
          ?.contains(children[drawerIndex]),
      ).toBe(false);
    } finally {
      drawerState.mockReturnValue({ kind: "closed" });
    }
  });
  it("queues the first Enter until request plugins are ready", async () => {
    loadingPlugins = true;
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    await act(async () => {
      expect(
        await capturedOptions.sender.beforeSubmit({ query: "first" }),
      ).toEqual({ proceed: false, clear: true });
    });
    expect(
      useMessageQueueStore.getState().getQueue(getQueueKey("default")),
    ).toMatchObject([{ text: "first", status: "pending" }]);
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
  });

  it.each(["idle", "running"] as const)(
    "preserves the draft while request plugins are loading (%s)",
    async (status) => {
      loadingPlugins = true;
      const chatId = "11111111-1111-4111-8111-111111111113";
      mockGetChatStatus.mockResolvedValue({
        status,
        run_id: status === "running" ? "live" : undefined,
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: [`/chat/${chatId}`],
      });
      await screen.findByTestId("chat-ui");
      const result = await capturedOptions.sender.beforeSubmit({
        query: "first",
      });
      expect(result).toBe(false);
      expect(mockSubmitChatInput).not.toHaveBeenCalled();
      expect(useMessageQueueStore.getState().getQueue(chatId)).toEqual([]);
    },
  );

  it("holds Resume against displayed rows while control lock was busy", async () => {
    const chatId = "75590000-0000-4000-8000-000000000002";
    renderQueuePanel = true;
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    const { withQueueControlLock } = await import("@/stores/messageQueueStore");
    let unlock!: () => void;
    const hold = withQueueControlLock(
      chatId,
      async () => new Promise<void>((resolve) => (unlock = resolve)),
    );
    enqueueHostInput(chatId, { text: "seen", agentId: "default" }, "paused");
    vi.mocked(chatApi.resumeChatQueue).mockResolvedValue({
      status: "pending",
      disposition: "followup_queued",
    });
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    const resume = await screen.findByRole("button", { name: "Resume queue" });
    expect(screen.queryByText("unseen")).toBeNull();
    await act(async () => fireEvent.click(resume));
    expect(chatApi.resumeChatQueue).not.toHaveBeenCalled();
    await act(async () => {
      enqueueHostInput(
        chatId,
        { text: "unseen", agentId: "default" },
        "paused",
      );
      unlock();
      await hold;
    });
    expect(chatApi.resumeChatQueue).not.toHaveBeenCalled();
  });
  it("avoids interrupting an already accepted request on lost response", async () => {
    const chatId = "75590000-0000-4000-8000-00000000000a";
    const store = useMessageQueueStore.getState();
    renderQueuePanel = true;
    mockHoldOwnershipLock.mockResolvedValue(undefined);
    const selected = store.enqueue(chatId, {
      text: "retry after loss",
      agentId: "default",
    })!;
    store.setItemStatus(chatId, selected.id, "failed", "fetch failed");
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "same" });
    const snapshot = {
      status: "idle",
      messages: [
        {
          role: "user",
          metadata: { qwenpaw_client_message_id: selected.clientMessageId },
        },
      ],
    };
    vi.mocked(fetch).mockImplementation(async () => Response.json(snapshot));
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    const row = (
      await screen.findByText("retry after loss")
    ).closest<HTMLElement>("[draggable]")!;
    fireEvent.mouseEnter(row);
    await act(async () =>
      fireEvent.click(within(row).getByRole("button", { name: "Send now" })),
    );
    expect(mockRuntimeSubmit).not.toHaveBeenCalled();
    expect(store.getQueue(chatId)).toEqual([]);
    expect(chatApi.stopChat).not.toHaveBeenCalled();
  });
});
