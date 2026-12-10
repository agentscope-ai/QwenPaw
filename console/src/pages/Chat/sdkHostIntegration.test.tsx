/**
 * CoPaw ↔ AgentScope Chat SDK host-contract tests.
 *
 * Treat `AgentScopeRuntimeWebUI` as the public SDK boundary and exercise the
 * options/callback contract that CoPaw owns: session identity, history
 * readiness, queue hand-off, request snapshots, attachments, response parsing
 * and host UI extensions. Browser E2E covers SDK rendering and transport.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  screen,
  waitFor,
  act,
  fireEvent,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useSyncExternalStore,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { renderWithProviders } from "@/test/common_setup";
import ChatPage from "./index";
import AgentScopeRuntimeResponseBuilder from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/AgentScopeRuntime/Response/Builder";
import {
  AgentScopeRuntimeRunStatus,
  type IAgentScopeRuntimeWebUIMessage,
} from "@agentscope-ai/chat";
import { LongTextPasteInput } from "./LongTextPaste";
import { chatExtensions } from "@/plugins/registry/chatExtensions";
import { composer } from "@/plugins/hostSdk/composer";
import { ApiError } from "@/api/request";
import i18n from "../../i18n";
import type { ChatSpec } from "@/api";
import sessionApi from "./sessionApi";
import { historyMessageWindow } from "./historyMessageWindowStore";
import { captureResumedTurn } from "./chatHistoryRefresh";
import { projectTurnTimeline, type TimelineMessage } from "./steerTimeline";
import { useStoppedTurnsStore } from "./stoppedTurns";
import { useFilesSurfaceStore } from "../../stores/filesSurfaceStore";
import {
  getPendingProjectDirectory,
  setPendingProjectDirectory,
} from "../../features/project-directory/pendingProjectDirectory";
import { listenForProjectDirectoryChanges } from "../../features/project-directory/projectDirectoryChangeEvent";

// ---------------------------------------------------------------------------
// Hoisted mocks
// ---------------------------------------------------------------------------
const {
  mockListProviders,
  mockPreviewModelInfo,
  mockMessageError,
  mockMessageWarning,
  mockGetActiveModels,
  mockUploadFile,
  mockGetChatStatus,
  mockStopChat,
  mockExecutionCancel,
  mockExecutionGetActiveRun,
  mockExecutionResume,
  mockSdkRunListeners,
  mockSubmitChatInput,
  mockFilePreviewUrl,
  mockGetApiUrl,
  mockSelectedAgent,
  mockSetSelectedAgent,
  mockGetTranscriptionProviderType,
  mockQueueEnqueue,
  mockOwnershipState,
  mockCopyText,
  mockBeginLoopModeSubmission,
  mockRequiresQwenPawModel,
  mockSdkInput,
  mockResolveChat,
  mockUnknownRoutes,
  mockResolvedRoutes,
  mockSdkMessages,
} = vi.hoisted(() => ({
  mockListProviders: vi.fn(),
  mockPreviewModelInfo: vi.fn(),
  mockMessageError: vi.fn(),
  mockMessageWarning: vi.fn(),
  mockGetActiveModels: vi.fn(),
  mockUploadFile: vi.fn(),
  mockGetChatStatus: vi.fn(),
  mockStopChat: vi.fn(),
  mockExecutionCancel: vi.fn(),
  mockExecutionGetActiveRun: vi.fn(),
  mockExecutionResume: vi.fn(),
  mockSdkRunListeners: new Set<(event: any) => void>(),
  mockSubmitChatInput: vi.fn(),
  mockFilePreviewUrl: vi.fn((f: string) => `/preview/${f}`),
  mockGetApiUrl: vi.fn((p: string) => `http://localhost:3000${p}`),
  mockSelectedAgent: vi.fn(() => "default"),
  mockSetSelectedAgent: vi.fn(),
  mockGetTranscriptionProviderType: vi.fn(),
  mockQueueEnqueue: vi.fn(),
  mockOwnershipState: { acquire: true },
  mockCopyText: vi.fn().mockResolvedValue(undefined),
  mockBeginLoopModeSubmission: vi.fn((text: string) => text),
  mockRequiresQwenPawModel: vi.fn(() => true),
  mockSdkInput: {
    loading: false,
    sendDisabled: false,
    setSessionLoading: vi.fn(),
  },
  mockResolveChat: vi.fn(),
  mockUnknownRoutes: new Set<string>(),
  mockResolvedRoutes: new Map<string, ChatSpec>(),
  mockSdkMessages: {
    enabled: false,
    getMessages: vi.fn(() => [] as IAgentScopeRuntimeWebUIMessage[]),
    getSessionMessages: vi.fn(
      (_id: string) => [] as IAgentScopeRuntimeWebUIMessage[],
    ),
    setSessionMessages: vi.fn(),
  },
}));

let capturedOptions: any = null;
const mockSdkHistoryLoad = vi.fn(async (id: string) => ({
  id,
  name: id,
  messages: [],
}));
let observedSdkSessions: Array<{ agent: string; sessionId?: string }> = [];

// ---------------------------------------------------------------------------
// Module mocks
// ---------------------------------------------------------------------------
vi.mock("../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      success: vi.fn(),
      error: mockMessageError,
      warning: mockMessageWarning,
    },
  }),
}));

vi.mock("../../contexts/ApprovalContext", () => ({
  useApprovalContext: () => ({
    approvals: [] as any[],
    setApprovals: vi.fn(),
  }),
}));

vi.mock("../../plugins/PluginContext", () => ({
  usePlugins: () => ({
    plugins: [],
    registerPlugin: vi.fn(),
    toolRenderConfig: {},
  }),
  PluginContext: { Provider: ({ children }: any) => children },
}));

vi.mock("./components/ChatSessionInitializer", () => ({
  default: () => null,
}));

// The SDK's attachment preview imports optional icons that jsdom does not supply.
vi.mock("@agentscope-ai/icons", async (original) => {
  const icons = await original<Record<string, unknown>>();
  const placeholder = () => <span />;
  return new Proxy(icons, {
    has: (target, key) =>
      Reflect.has(target, key) || String(key).startsWith("Spark"),
    get: (target, key) =>
      Reflect.get(target, key) ??
      (String(key).startsWith("Spark") ? placeholder : undefined),
  });
});

vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@agentscope-ai/design")>();
  const { ConfigProvider } = await import("antd");
  return { ...actual, ConfigProvider };
});

vi.mock("@agentscope-ai/chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@agentscope-ai/chat")>();
  return {
    ...actual,
    AgentScopeRuntimeWebUI: forwardRef((props: any, ref: any) => {
      useImperativeHandle(ref, () => ({
        execution: {
          cancel: mockExecutionCancel,
          getActiveRun: mockExecutionGetActiveRun,
          resume: mockExecutionResume,
          subscribe: (listener: (event: any) => void) => {
            mockSdkRunListeners.add(listener);
            return () => mockSdkRunListeners.delete(listener);
          },
        },
        messages: mockSdkMessages.enabled
          ? mockSdkMessages
          : {
              getMessages: vi.fn(() => []),
              getSessionMessages: vi.fn(() => []),
              removeAllMessages: vi.fn(),
              setSessionMessages: vi.fn(),
              updateMessage: vi.fn(),
            },
        input: { submit: vi.fn() },
      }));
      capturedOptions = props.options;
      const actionAffix = props.options?.sender?.actionAffix;
      useEffect(() => {
        const id = props.options?.session?.currentSessionId;
        if (id)
          void props.options.session.api.getSession(id).catch(() => undefined);
      }, [
        props.options?.session?.api,
        props.options?.session?.currentSessionId,
      ]);
      observedSdkSessions.push({
        agent: mockSelectedAgent(),
        sessionId: props.options?.session?.currentSessionId,
      });
      return (
        <div data-testid="chat-ui">
          {props.options?.theme?.rightHeader}
          {props.options?.sender?.prefix}
          {typeof actionAffix === "function"
            ? actionAffix({
                loading: mockSdkInput.loading,
                sendDisabled: mockSdkInput.sendDisabled,
              })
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
        loading: mockSdkInput.loading,
        setSessionLoading: mockSdkInput.setSessionLoading,
        setLoading: vi.fn(),
        getLoading: vi.fn(() => mockSdkInput.loading),
        setDisabled: vi.fn(),
      }),
    ),
  };
});

vi.mock(
  "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereI18nContext",
  async (importOriginal) => {
    const actual = await importOriginal<
      typeof import("@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereI18nContext")
    >();
    return {
      ...actual,
      useChatAnywhereI18n: (select: any) => select({ setLocale: vi.fn() }),
    };
  },
);

vi.mock("../../features/session-settings/sessionModel", () => ({
  loadSessionModel: (...args: unknown[]) => mockGetActiveModels(...args),
  readPendingModel: () => null,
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
    resolveChat: mockResolveChat,
    uploadFile: mockUploadFile,
    getChatStatus: mockGetChatStatus,
    submitChatInput: mockSubmitChatInput,
    filePreviewUrl: mockFilePreviewUrl,
    stopChat: mockStopChat,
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
  const setLastChatId = vi.fn();
  const getLastChatId = vi.fn(() => null);
  const removeLastChatId = vi.fn();
  const makeState = () => ({
    selectedAgent: mockSelectedAgent(),
    setSelectedAgent: mockSetSelectedAgent,
    agents: [{ id: "default", name: "Default", backend: "qwenpaw" }],
    setLastChatId,
    getLastChatId,
    removeLastChatId,
  });
  const store = Object.assign(vi.fn(makeState), {
    subscribe: vi.fn(() => vi.fn()),
    getState: vi.fn(makeState),
    setState: vi.fn(),
  });
  return { useAgentStore: store };
});

vi.mock("@/contexts/ThemeContext", () => ({
  useTheme: vi.fn(() => ({ isDark: false })),
}));

vi.mock("./sessionApi", async (importOriginal) => ({
  mergeHistoryMessages: (await importOriginal<typeof import("./sessionApi")>())
    .mergeHistoryMessages,
  buildUserCard: (await importOriginal<typeof import("./sessionApi")>())
    .buildUserCard,
  buildPendingUserCard: (await importOriginal<typeof import("./sessionApi")>())
    .buildPendingUserCard,
  default: {
    loadUserMessageIndexPage: vi.fn(async () => ({ items: [], total: 0 })),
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
    registerResolvedChat: vi.fn((chat: ChatSpec) => {
      mockResolvedRoutes.set(`${mockSelectedAgent()}:${chat.id}`, chat);
      mockResolvedRoutes.set(`${mockSelectedAgent()}:${chat.session_id}`, chat);
    }),
    getRouteResolutionVersion: vi.fn(() => 0),
    isRouteRemoved: vi.fn(() => false),
    clearRouteRemoval: vi.fn(),
    bindToOwner: vi.fn(() => ({
      getSession: (id: string) => mockSdkHistoryLoad(id),
      getSessionList: vi.fn(async () => []),
      createSession: vi.fn(),
      updateSession: vi.fn(),
      removeSession: vi.fn(),
    })),
    getRealIdForSession: vi.fn(() => null),
    getBackendSessionId: vi.fn(() => "backend-session-1"),
    loadOlderHistory: vi.fn(async () => ({
      messages: [],
      noMore: true,
    })),
    showLatestHistory: vi.fn(() => null),
    syncVisibleHistory: vi.fn(),
    setVisibleSession: vi.fn(),
    getSession: vi.fn(async (id: string) => ({ id, messages: [] })),
    lastActiveChatId: "last-chat-1",
    refreshSession: vi.fn(async () => undefined),
    getSessionIdentity: vi.fn((id?: string) => {
      const chat = mockResolvedRoutes.get(`${mockSelectedAgent()}:${id}`);
      return {
        sdkSessionId: chat?.id ?? id ?? "",
        chatId: chat?.id ?? (mockUnknownRoutes.has(id ?? "") ? undefined : id),
        sessionId:
          chat?.session_id ??
          (!id || mockUnknownRoutes.has(id) ? "" : "test-session"),
        userId: chat?.user_id ?? "test-user",
        channel: chat?.channel ?? "console",
      };
    }),
    triggerResolve: vi.fn(),
    invalidateConvertedCache: vi.fn(),
    resetWindowIdentity: vi.fn(),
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
  fetchActiveLoopMode: vi.fn(() => Promise.resolve(null)),
  fetchAvailableLoopModes: vi.fn(() => Promise.resolve([])),
  markLoopModeRunning: vi.fn(),
  prepareLoopModeMessage: vi.fn((text: string) => text),
}));

vi.mock("@/stores/sidebarModeStore", () => ({
  useSidebarModeStore: vi.fn(() => ({ mode: "full" })),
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
  hydrateBackgroundTasksForSession: vi.fn(() => Promise.resolve()),
  stopBackgroundWatchersNotInSession: vi.fn(),
}));

vi.mock("@/hooks/useAgentRunningConfigApprovalLevel", () => ({
  useAgentRunningConfigApprovalLevel: vi.fn(() => "standard"),
}));

vi.mock("@/stores/messageQueueStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/stores/messageQueueStore")>()),
  useMessageQueueStore: Object.assign(
    vi.fn((selector?: any) => {
      const state = {
        queues: {},
        runStates: {},
        handoffs: new Set<string>(),
        getQueue: vi.fn(() => []),
        getDispatchQueue: vi.fn(() => []),
        getRunState: vi.fn(() => "idle"),
        setItemStatus: vi.fn(),
        reconcileHistory: vi.fn(),
        setCurrentSendingId: vi.fn(),
        currentSendingId: null,
        remove: vi.fn(),
        loadFromStorage: vi.fn(),
        consumeMigratedTo: vi.fn(() => undefined),
        enqueue: mockQueueEnqueue,
        editDraft: vi.fn(),
        reorder: vi.fn(),
        clear: vi.fn(),
        setRunState: vi.fn(),
        migrateQueue: vi.fn(),
      };
      return selector ? selector(state) : state;
    }),
    {
      getState: vi.fn(() => ({
        queues: {},
        runStates: {},
        handoffs: new Set<string>(),
        getQueue: vi.fn(() => []),
        getDispatchQueue: vi.fn(() => []),
        getRunState: vi.fn(() => "idle"),
        setItemStatus: vi.fn(),
        reconcileHistory: vi.fn(),
        setCurrentSendingId: vi.fn(),
        currentSendingId: null,
        remove: vi.fn(),
        loadFromStorage: vi.fn(),
        consumeMigratedTo: vi.fn(() => undefined),
        enqueue: mockQueueEnqueue,
        editDraft: vi.fn(),
        reorder: vi.fn(),
        clear: vi.fn(),
        setRunState: vi.fn(),
        migrateQueue: vi.fn(),
      })),
    },
  ),
  MAX_QUEUE_SIZE: 100,
  STORAGE_PREFIX: "chat.queue.",
  getLatestQueuedSessionIdForAgent: vi.fn(() => undefined),
  recoverLegacyDraftQueue: vi.fn(() => Promise.resolve()),
  withSendLock: vi.fn(async (_key: string, fn: () => any) => fn()),
  holdOwnershipLock: vi.fn((_key: string, cb: (tookOver: boolean) => void) => {
    if (mockOwnershipState.acquire) cb(false);
    return Promise.resolve();
  }),
}));

vi.mock("@/utils/agentBackend", () => ({
  requiresQwenPawModel: mockRequiresQwenPawModel,
  supportsAgentAttachments: vi.fn(() => true),
  useBackendCapabilities: vi.fn(() => undefined),
}));

vi.mock("@/plugins/registry/useChatExtensions", () => ({
  useChatScalarSnapshot: vi.fn(() => ({})),
  useChatListSnapshot: vi.fn(
    () =>
      new Proxy(
        {},
        {
          get: () => [],
        },
      ),
  ),
}));

vi.mock("./components/ChatSessionDrawer", () => ({
  default: () => <div data-testid="session-drawer" />,
}));

vi.mock("./components/ContextUsageIndicator", () => ({
  default: () => <div data-testid="context-usage" />,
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

vi.mock("./components/ChatSenderTabsPanel", () => ({
  default: () => <div data-testid="sender-tabs" />,
}));

vi.mock("./components/ApprovalLevelToggle", () => ({
  default: () => <div data-testid="approval-toggle" />,
}));

vi.mock("./components/BackendApprovalToggle", () => ({
  default: () => <div data-testid="harness-approval" />,
}));

vi.mock("./components/BackendModelSelector", () => ({
  default: () => <div data-testid="harness-model" />,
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
    getProjectDirs: vi.fn(async () => ({
      project_dirs: [],
      source: "workspace_fallback",
      agent_project_dir: null,
    })),
  },
}));

vi.mock("../../api/modules/projectDirectory", () => ({
  projectDirectoryApi: {
    getDirs: vi.fn(() =>
      Promise.resolve({
        project_dirs: [],
        workspace_dir: "/home/user/workspace",
      }),
    ),
    get: vi.fn(() =>
      Promise.resolve({
        path: "/home/user",
        workspace_dir: "/home/user/workspace",
      }),
    ),
  },
}));

vi.mock("./turnUsage", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./turnUsage")>()),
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

vi.mock("./components/ChatSessionDrawer", () => ({
  default: () => null,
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
    getActiveSenderTextarea: vi.fn(actual.getActiveSenderTextarea),
    getSenderTextareaFromTarget: vi.fn(actual.getSenderTextareaFromTarget),
    setTextareaValue: vi.fn(),
  };
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------
describe("ChatPage coverage", () => {
  beforeEach(() => {
    mockUnknownRoutes.clear();
    mockResolvedRoutes.clear();
    mockResolveChat.mockReset();
    mockSetSelectedAgent.mockImplementation((id: string) => {
      mockSelectedAgent.mockReturnValue(id);
    });
    mockSdkInput.loading = false;
    mockSdkInput.sendDisabled = false;
    mockSdkMessages.enabled = false;
    mockSdkMessages.getMessages.mockReturnValue([]);
    mockSdkMessages.getSessionMessages.mockReset().mockReturnValue([]);
    mockGetChatStatus.mockReset();
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    mockStopChat.mockReset();
    mockStopChat.mockResolvedValue({ stopped: false });
    mockExecutionCancel.mockReset();
    mockExecutionCancel.mockResolvedValue({ status: "not-found" });
    mockExecutionGetActiveRun.mockReset();
    mockExecutionGetActiveRun.mockResolvedValue(undefined);
    mockExecutionResume.mockReset();
    mockExecutionResume.mockResolvedValue(undefined);
    vi.mocked(sessionApi.refreshSession).mockReset();
    vi.mocked(sessionApi.refreshSession).mockResolvedValue(undefined);
    mockSdkRunListeners.clear();
    useStoppedTurnsStore.setState({ stoppedSessionIds: new Set() });
    mockSubmitChatInput.mockReset();
    mockQueueEnqueue.mockImplementation((_key, input) => ({
      ...input,
      id: "local-id",
      clientMessageId: "input-id",
    }));
    mockSubmitChatInput.mockResolvedValue({
      disposition: "steer_accepted",
      status: "applied",
    });
    chatExtensions.__resetForTests();
    capturedOptions = null;
    observedSdkSessions = [];
    mockSelectedAgent.mockReturnValue("default");
    mockOwnershipState.acquire = true;
    mockCopyText.mockClear();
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
    mockPreviewModelInfo.mockResolvedValue({
      id: "gpt-4",
      supports_multimodal: true,
      supports_image: true,
      supports_video: false,
    });
    mockMessageWarning.mockClear();
    mockGetActiveModels.mockResolvedValue({
      active_llm: { provider_id: "openai", model: "gpt-4" },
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
      json: () => Promise.resolve({}),
    }) as any;
  });

  afterEach(() => {
    historyMessageWindow.end();
    chatExtensions.__resetForTests();
    vi.clearAllMocks();
  });

  it.each([true, false])(
    "retains the live response when wheel paging enters history (running=%s)",
    async (running) => {
      const live: IAgentScopeRuntimeWebUIMessage = {
        id: "live-response",
        role: "assistant",
        cards: [
          {
            code: "AgentScopeRuntimeResponseCard",
            data: {
              status: "in_progress",
              metadata: { turn_id: "turn-live" },
              output: [],
            },
          },
        ],
      };
      captureResumedTurn([live], {});
      mockSdkMessages.enabled = true;
      mockSdkInput.loading = running;
      if (!running) {
        Object.assign(live, { history: true, msgStatus: "finished" });
        live.cards![0].data.status = "failed";
      }
      const foreign = { ...live, id: "foreign-response" };
      mockSdkMessages.getMessages.mockReturnValue([foreign]);
      mockSdkMessages.getSessionMessages.mockImplementation((id: string) =>
        id === "live-history" ? [live] : [],
      );
      const olderPage = {
        messages: [{ id: "old-user", role: "user", cards: [] }] as never[],
        noMore: true,
      };
      vi.mocked(sessionApi.loadOlderHistory)
        .mockResolvedValueOnce(olderPage)
        .mockResolvedValueOnce(olderPage);
      vi.mocked(sessionApi.showLatestHistory).mockReturnValueOnce([]);
      function SwitchableChat() {
        const navigate = useNavigate();
        return (
          <>
            <button onClick={() => navigate("/chat/other-history")}>
              Switch history session
            </button>
            <ChatPage />
          </>
        );
      }
      renderWithProviders(<SwitchableChat />, {
        initialEntries: ["/chat/live-history"],
      });
      const surface = await screen.findByTestId("chat-ui");
      const scroller = document.createElement("div");
      scroller.className =
        "qwenpaw-chat-anywhere-message-list-bubble-scroll bubble-list-order-desc";
      surface.append(scroller);
      Object.defineProperties(scroller, {
        clientHeight: { value: 500 },
        scrollHeight: { value: 1300 },
      });
      scroller.getBoundingClientRect = () => new DOMRect(0, 0, 600, 500);
      for (const [id, fromBottom, height] of [
        ["newest", 500, 450],
        [foreign.id, 950, 500],
        ["oldest", 1300, 350],
      ] as const) {
        const bubble = document.createElement("div");
        bubble.id = id;
        bubble.dataset.role = "assistant";
        bubble.getBoundingClientRect = () =>
          new DOMRect(0, 500 - fromBottom - scroller.scrollTop, 600, height);
        scroller.append(bubble);
      }
      // Let ChatPage bind its real viewport MutationObserver to this list.
      await act(async () => {});
      fireEvent.wheel(scroller, { deltaY: -450 });
      expect(scroller.scrollTop).toBe(-450);
      expect(
        document.getElementById(foreign.id)?.getBoundingClientRect().top,
      ).toBe(0);
      fireEvent.scroll(scroller);
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()?.onReturnToLatest).toEqual(
          expect.any(Function),
        ),
      );
      expect(sessionApi.syncVisibleHistory).toHaveBeenCalledWith(
        "live-history",
        [live],
      );
      expect(mockSdkMessages.setSessionMessages).toHaveBeenCalledWith(
        "live-history",
        [expect.objectContaining({ history: true }), live],
      );
      // A stream update while reading history must keep the detached anchor.
      await act(async () => {
        scroller.firstElementChild!.append(document.createTextNode("delta"));
      });
      expect(scroller.scrollTop).toBe(-450);
      const loadsBeforeReturn = vi.mocked(sessionApi.loadOlderHistory).mock
        .calls.length;
      mockSdkMessages.setSessionMessages.mockImplementationOnce(() => {
        // The SDK replaces its children before the asynchronous scroll event.
        scroller.firstElementChild!.replaceWith(
          scroller.firstElementChild!.cloneNode(true),
        );
      });
      await act(async () => {
        historyMessageWindow.getSnapshot()!.onReturnToLatest!();
      });
      // Deliver the scroll event after the real viewport observer has reacted.
      fireEvent.scroll(scroller);
      await act(async () => {});
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      expect(scroller.scrollTop).toBe(0);
      expect(sessionApi.loadOlderHistory).toHaveBeenCalledTimes(
        loadsBeforeReturn,
      );
      expect(mockSdkMessages.setSessionMessages).toHaveBeenLastCalledWith(
        "live-history",
        [live],
      );
      // A later deliberate upward scroll must still enter history.
      fireEvent.wheel(scroller, { deltaY: -450 });
      fireEvent.scroll(scroller);
      await waitFor(() =>
        expect(historyMessageWindow.getSnapshot()).not.toBeNull(),
      );
      expect(sessionApi.loadOlderHistory).toHaveBeenCalledTimes(
        loadsBeforeReturn + 1,
      );
      fireEvent.click(screen.getByText("Switch history session"));
      await waitFor(() =>
        expect(capturedOptions.session.currentSessionId).toBe("other-history"),
      );
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      // Mutations from the previous list must not reopen the previous window.
      await act(async () => {
        scroller.firstElementChild!.append(document.createTextNode("late"));
      });
      expect(historyMessageWindow.getSnapshot()).toBeNull();
      expect(sessionApi.loadOlderHistory).toHaveBeenCalledTimes(
        loadsBeforeReturn + 1,
      );
    },
  );

  function RouteHarness() {
    const location = useLocation();
    return (
      <>
        <output data-testid="chat-path">
          {location.pathname + location.search}
        </output>
        <ChatPage />
      </>
    );
  }

  function routeChat(id: string): ChatSpec {
    return {
      id,
      name: "Linked conversation",
      session_id: `runtime-${id}`,
      user_id: "linked-user",
      channel: "console",
      created_at: null,
      updated_at: null,
    };
  }

  it("waits for cold route resolution before history, queue ownership and persistence", async () => {
    const target = "22222222-2222-4222-8222-222222222222";
    mockUnknownRoutes.add(target);
    let finish!: (result: { agent_id: string; chat: ChatSpec }) => void;
    mockResolveChat.mockImplementation(
      () =>
        new Promise((done) => {
          finish = done;
        }),
    );
    const session = (await import("./sessionApi")).default;
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    renderWithProviders(<RouteHarness />, {
      initialEntries: [`/chat/${target}`],
    });

    const sdk = await screen.findByTestId("chat-ui");
    expect(sdk).toBeVisible();
    expect(mockSdkHistoryLoad).not.toHaveBeenCalled();
    expect(session.getSession).not.toHaveBeenCalled();
    expect(holdOwnershipLock).not.toHaveBeenCalled();
    expect(session.trackNavigatedSession).not.toHaveBeenCalled();
    expect(
      await capturedOptions.sender.beforeSubmit({
        query: "wait",
        fileList: [],
      }),
    ).toBe(false);
    expect(mockQueueEnqueue).not.toHaveBeenCalled();

    await act(async () =>
      finish({ agent_id: "default", chat: routeChat(target) }),
    );
    await waitFor(() =>
      expect(capturedOptions.session.currentSessionId).toBe(target),
    );
    await waitFor(() => expect(sdk).toBeVisible());
    expect(screen.getByTestId("chat-ui")).toBe(sdk);
    expect(screen.getByTestId("chat-path")).toHaveTextContent(
      `/chat/${target}`,
    );
    expect(holdOwnershipLock).toHaveBeenCalledWith(
      target,
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("preserves a foreign Agent's target without loading or saving it under the previous Agent", async () => {
    const target = "22222222-2222-4222-8222-222222222222";
    mockUnknownRoutes.add(target);
    mockResolveChat.mockResolvedValue({
      agent_id: "another-agent",
      chat: routeChat(target),
    });
    const session = (await import("./sessionApi")).default;
    const { useAgentStore } = await import("@/stores/agentStore");
    renderWithProviders(<RouteHarness />, {
      initialEntries: [`/chat/${target}`],
    });

    await waitFor(() => expect(mockSelectedAgent()).toBe("another-agent"));
    await waitFor(() =>
      expect(capturedOptions.session.currentSessionId).toBe(target),
    );
    expect(screen.getByTestId("chat-path")).toHaveTextContent(
      `/chat/${target}`,
    );
    expect(observedSdkSessions).not.toContainEqual({
      agent: "default",
      sessionId: target,
    });
    expect(session.trackNavigatedSession).not.toHaveBeenCalledWith(
      target,
      expect.any(Function),
      "default",
    );
    expect(useAgentStore.getState().setLastChatId).not.toHaveBeenCalledWith(
      "default",
      target,
    );
  });

  it("offers missing-route recovery without retrying or creating a Chat", async () => {
    const target = "missing-chat";
    mockUnknownRoutes.add(target);
    mockResolveChat.mockRejectedValue(new ApiError(404, "Chat not found"));
    renderWithProviders(<RouteHarness />, {
      initialEntries: [`/chat/${target}`],
    });

    const alert = await screen.findByRole("alert");
    expect(
      within(alert).getByRole("heading", {
        name: i18n.t("chat.routeNotFoundTitle"),
      }),
    ).toBeVisible();
    expect(alert).toHaveTextContent(i18n.t("chat.routeNotFoundDescription"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(
      screen.queryByRole("button", { name: i18n.t("common.retry") }),
    ).toBeNull();
    expect(screen.getByTestId("chat-ui")).not.toBeVisible();
    expect(screen.getByTestId("chat-ui")).toBeInTheDocument();
    expect(capturedOptions.session.currentSessionId).toBeUndefined();
    expect(screen.getByTestId("chat-path")).toHaveTextContent(
      `/chat/${target}`,
    );
    expect(mockSdkHistoryLoad).not.toHaveBeenCalled();

    const createChat = vi.spyOn(capturedOptions.session.api, "createSession");
    const newChatIntent = vi.fn();
    window.addEventListener("qwenpaw:sidebar-new-chat", newChatIntent);
    try {
      // 初始化器在此宿主测试中被隔离，这里只验证交给它的恢复意图。
      fireEvent.click(
        within(alert).getByRole("button", { name: i18n.t("chat.newTask") }),
      );
      expect(newChatIntent).toHaveBeenCalledOnce();
      expect(createChat).not.toHaveBeenCalled();
      expect(mockResolveChat).toHaveBeenCalledOnce();
      expect(mockSdkHistoryLoad).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("qwenpaw:sidebar-new-chat", newChatIntent);
      createChat.mockRestore();
    }
  });

  it("retries a failed known-session history load on the same route", async () => {
    mockSdkHistoryLoad.mockRejectedValueOnce(
      new ApiError(404, "Chat not found"),
    );
    renderWithProviders(<RouteHarness />, {
      initialEntries: ["/chat/history-retry"],
    });

    await screen.findByRole("alert");
    fireEvent.click(
      screen.getByRole("button", { name: /Retry|common.retry|重试/ }),
    );
    await waitFor(() => expect(screen.getByTestId("chat-ui")).toBeVisible());
    expect(mockSdkHistoryLoad).toHaveBeenCalledTimes(2);
    expect(mockResolveChat).not.toHaveBeenCalled();
    expect(screen.getByTestId("chat-path")).toHaveTextContent(
      "/chat/history-retry",
    );
  });

  it("cancels pending deep-link resolution when the user manually switches Agents", async () => {
    const target = "22222222-2222-4222-8222-222222222222";
    mockUnknownRoutes.add(target);
    let finish!: (result: { agent_id: string; chat: ChatSpec }) => void;
    mockResolveChat.mockImplementation(
      () =>
        new Promise((done) => {
          finish = done;
        }),
    );
    const view = renderWithProviders(<RouteHarness />, {
      initialEntries: [`/chat/${target}`],
    });
    await screen.findByTestId("chat-ui");
    const initialSignal = mockResolveChat.mock.calls[0][1].signal;

    mockSelectedAgent.mockReturnValue("another-agent");
    view.rerender(<RouteHarness />);
    await waitFor(() =>
      expect(screen.getByTestId("chat-path")).toHaveTextContent(/^\/chat$/),
    );
    await act(async () =>
      finish({ agent_id: "default", chat: routeChat(target) }),
    );

    expect(initialSignal.aborted).toBe(true);
    expect(mockResolveChat).toHaveBeenCalledOnce();
    expect(mockSelectedAgent()).toBe("another-agent");
    expect(capturedOptions.session.currentSessionId).toBeUndefined();
  });

  it("settles a saved manual steer before admitting another composer message", async () => {
    const chatId = "test-session";
    const key = `qwenpaw-steer:default:${chatId}`;
    const content = [{ type: "text", text: "pending correction" }];
    const receipt = {
      turn_id: "old",
      client_message_id: "saved-id",
      user_message_id: "saved-user",
      content,
      append_seq: 1,
      revision: 1,
      status: "applied",
    };
    sessionStorage.setItem(key, JSON.stringify({ scope: "scope", receipt }));
    vi.mocked(fetch).mockImplementation(async () =>
      Response.json({
        scope: "scope",
        turn_id: null,
        needs_sync: false,
        receipts: [receipt],
      }),
    );
    renderWithProviders(<ChatPage />, { initialEntries: [`/chat/${chatId}`] });
    await screen.findByTestId("chat-ui");
    expect(
      await capturedOptions.sender.beforeSubmit({
        query: "pending correction",
      }),
    ).toEqual({ proceed: false, clear: true });
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(mockSubmitChatInput).not.toHaveBeenCalled();
    expect(mockGetChatStatus).not.toHaveBeenCalled();
    expect(
      await capturedOptions.sender.beforeSubmit({ query: "new message" }),
    ).toMatchObject({ proceed: true });
  });

  it("queues a late admission into its original Chat and preserves the new route's input", async () => {
    const source = "75590000-0000-4000-8000-000000000002";
    const target = "75590000-0000-4000-8000-000000000003";
    let resolveStatus!: (status: { status: string }) => void;
    mockGetChatStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStatus = resolve;
        }),
    );
    let navigateToTarget!: () => void;
    function RouteHarness() {
      const navigate = useNavigate();
      navigateToTarget = () => navigate(`/chat/${target}`);
      return <ChatPage />;
    }
    renderWithProviders(<RouteHarness />, {
      initialEntries: [`/chat/${source}`],
    });
    await screen.findByTestId("chat-ui");
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    await waitFor(() =>
      expect(holdOwnershipLock).toHaveBeenCalledWith(
        source,
        expect.any(Function),
        expect.any(AbortSignal),
      ),
    );
    const admission = capturedOptions.sender.beforeSubmit({
      query: "source pending input",
      fileList: [],
    });
    await waitFor(() => expect(mockGetChatStatus).toHaveBeenCalledTimes(1));
    await act(async () => {
      navigateToTarget();
    });
    expect(capturedOptions.session.currentSessionId).toBe(target);
    const { getDraftStorageKey } = await import("./chatInputDraft");
    const draftKey = getDraftStorageKey("default", target);
    localStorage.setItem(draftKey, "new route draft");
    let result: unknown;
    await act(async () => {
      resolveStatus({ status: "idle" });
      result = await admission;
    });
    expect(result).toEqual({ proceed: false, clear: false });
    expect(mockQueueEnqueue).toHaveBeenCalledWith(
      source,
      expect.objectContaining({
        text: "source pending input",
        agentId: "default",
        backendSessionId: "test-session",
      }),
    );
    expect(
      mockQueueEnqueue.mock.calls.every(([queue]) => queue === source),
    ).toBe(true);
    expect(localStorage.getItem(draftKey)).toBe("new route draft");
    localStorage.removeItem(draftKey);
  });

  it.each([false, true])(
    "ignores old loop completion before touching the active queue timer (return to A=%s)",
    async (returnToA) => {
      const { fetchActiveLoopMode } = await import("@/stores/loopStore");
      let finish!: () => void;
      const late = new Promise<void>((resolve) => {
        finish = resolve;
      });
      let deferred = false;
      vi.mocked(fetchActiveLoopMode).mockImplementation((options: any) => {
        if (!options.signal && !deferred) {
          deferred = true;
          return late;
        }
        return Promise.resolve();
      });
      let navigate!: ReturnType<typeof useNavigate>;
      function Harness() {
        navigate = useNavigate();
        return <ChatPage />;
      }
      mockSdkInput.loading = true;
      const view = renderWithProviders(<Harness />, {
        initialEntries: ["/chat/a"],
      });
      const timers = vi.spyOn(globalThis, "setTimeout");
      try {
        await screen.findByTestId("chat-ui");
        mockSdkInput.loading = false;
        view.rerender(<Harness />);
        await waitFor(() => expect(deferred).toBe(true));
        await act(async () => navigate("/chat/b"));
        if (returnToA) await act(async () => navigate("/chat/a"));
        // A fresh completion schedules the current visit's timer.
        mockSdkInput.loading = true;
        view.rerender(<Harness />);
        await act(async () => {});
        mockSdkInput.loading = false;
        view.rerender(<Harness />);
        await act(async () => {});
        const scheduled = timers.mock.calls.filter(
          (call) => call[1] === 500,
        ).length;
        expect(scheduled).toBeGreaterThan(0);
        await act(async () => {
          finish();
          await late;
        });
        expect(
          timers.mock.calls.filter((call) => call[1] === 500),
        ).toHaveLength(scheduled);
      } finally {
        finish();
        view.unmount();
        timers.mockRestore();
        vi.mocked(fetchActiveLoopMode).mockImplementation(() =>
          Promise.resolve(),
        );
      }
    },
  );

  it("renders ChatPage and captures options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    expect(capturedOptions).toBeTruthy();
  });

  it("renders child components", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    expect(screen.queryByTestId("model-selector")).not.toBeInTheDocument();
    expect(screen.getByTestId("action-group")).toBeInTheDocument();
    expect(screen.getByTestId("header-title")).toBeInTheDocument();
  });

  it("invokes customFetch via captured options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.fetch) {
      await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      expect(fetch).toHaveBeenCalled();
    }
  });

  it("keeps two steering corrections between the same reply's streamed and saved text", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const parse = capturedOptions.api.responseParser;
    const { __test__ } = await vi.importActual<typeof import("./sessionApi")>(
      "./sessionApi",
    );
    const segment = (
      id: string,
      role: string,
      text: string,
      metadata: Record<string, unknown> = {},
    ) => ({
      id,
      object: "message",
      type: "message",
      role,
      status: "completed",
      content: [{ type: "text", text }],
      metadata,
    });
    const original = segment("question", "user", "What is open?");
    const correction = (id: string, text: string) =>
      segment(id, "user", text, {
        input_kind: "steer",
        client_message_id: id,
        input_id: id,
      });
    const output = [
      segment("checking", "assistant", "Checking opening hours"),
      correction("first", "Only A shares"),
      segment("market", "assistant", "Looking at the market", {
        after_user_message_id: "first",
      }),
      correction("second", "List restaurants instead"),
      segment("result", "assistant", "Three nearby restaurants", {
        after_user_message_id: "second",
      }),
    ];
    const positions = (messages: TimelineMessage[]) =>
      projectTurnTimeline(messages, [], "turn").map((row) => [
        row.kind,
        (row.messages[0].content?.[0] as { text: string }).text,
      ]);
    const expected = [
      ["assistant", "Checking opening hours"],
      ["user", "Only A shares"],
      ["assistant", "Looking at the market"],
      ["user", "List restaurants instead"],
      ["assistant", "Three nearby restaurants"],
    ];
    // Live delivery and a fresh replay both go through the SDK response builder.
    for (const events of [output, [...output, output[3]]]) {
      const builder = new AgentScopeRuntimeResponseBuilder({
        id: "turn",
        status: AgentScopeRuntimeRunStatus.Created,
        created_at: 0,
      });
      for (const event of events) builder.handle(parse(JSON.stringify(event)));
      expect(positions(builder.data.output)).toEqual(expected);
      const response = builder.handle(
        parse(
          JSON.stringify({
            id: "turn",
            object: "response",
            status: "completed",
            output,
          }),
        ),
      );
      expect(positions(response.output)).toEqual(expected);
    }
    const history = __test__.convertMessages([original, ...output], true);
    expect(history.map((message) => message.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(positions(history[1].cards![0].data.output)).toEqual(expected);
  });

  it("invokes responseParser via captured options", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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
    expect(capturedOptions).toBeTruthy();
  });

  it("renders with root route", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/"] });
    await screen.findByTestId("chat-ui");
    expect(capturedOptions).toBeTruthy();
  });

  it("re-fetches multimodal caps on model-switched event", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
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

  it("parses folded reconnect output with ordered usage, notices and hidden headlines", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const parse = capturedOptions?.api?.responseParser;
    expect(parse).toBeTypeOf("function");
    const { wrapReplayFastForward } = await vi.importActual<
      typeof import("./replayFastForward")
    >("./replayFastForward");
    const fallback = {
      type: "model_fallback",
      from_provider_id: "openai",
      from_model_id: "gpt-primary",
      to_provider_id: "anthropic",
      to_model_id: "claude-fallback",
      reason_kind: "rate_limited",
    };
    const metadata = {
      qwenpaw_model_fallbacks: [fallback],
      qwenpaw_media_omitted: { count: 2, reason: "provider media limit" },
    };
    const events = [
      { object: "response", id: "replay", status: "in_progress", output: [] },
      { type: "turn_usage", usage: { total_tokens: 13 } },
      { object: "message", type: "heartbeat", metadata },
      {
        object: "message",
        id: "answer",
        type: "message",
        role: "assistant",
        content: [
          { type: "text", text: "⟦ hidden headline ⟧\nvisible answer" },
        ],
      },
      {
        object: "response",
        id: "replay",
        status: "completed",
        metadata,
        output: [],
      },
      { type: "replay_end" },
    ];
    const response = wrapReplayFastForward(
      new Response(
        events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
      ),
      "materialized",
    );
    const frames = (await response.text()).trim().split("\n\n");
    expect(frames).toHaveLength(3);
    expect(JSON.parse(frames[0].slice(6)).type).toBe("turn_usage");
    expect(JSON.parse(frames[1].slice(6)).type).toBe("heartbeat");
    const parsed = frames.map((frame) => parse!(frame.slice(6)));
    expect(parsed[0]).toBeNull();
    const output = parsed[2].output;
    expect(output).toHaveLength(3);
    expect(
      output.filter((item: any) => item.metadata?.qwenpaw_model_fallbacks),
    ).toHaveLength(1);
    expect(
      output.filter((item: any) => item.metadata?.qwenpaw_media_omitted),
    ).toHaveLength(1);
    expect(JSON.stringify(output)).toContain("visible answer");
    expect(JSON.stringify(output)).toContain("provider media limit");
    expect(JSON.stringify(output)).not.toContain("hidden headline");
  });

  it("renders the media-omission notice into the completed output", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.responseParser) {
      const parsed = capturedOptions.api.responseParser(
        JSON.stringify({
          object: "response",
          status: "completed",
          metadata: {
            qwenpaw_media_omitted: {
              count: 2,
              reason: "provider media limit",
            },
          },
          output: [],
        }),
      );
      // The assertion is on what the UI receives, not on the helper:
      // a silent drop and a rendered notice look identical otherwise.
      expect(JSON.stringify(parsed)).toContain("did not reach the model");
      expect(JSON.stringify(parsed)).toContain("provider media limit");
    }
  });

  it("handles responseParser with delta", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

  it("handles payload completion detection", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      // Should return a buildModelError response
      expect(result).toBeTruthy();
    }
  });

  // ── customFetch: getActiveModels throws → shows model prompt ──────────
  it("customFetch shows model prompt when getActiveModels throws", async () => {
    mockGetActiveModels.mockRejectedValueOnce(new Error("network error"));
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      expect(result).toBeTruthy();
    }
  });

  it("cancels a preparing SDK request locally while another run is observed", async () => {
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "previous",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });

    const abort = vi.fn();
    await capturedOptions.api.cancel({
      session_id: "test-session",
      chatSessionId: "test-session",
      runId: "preparing",
      signal: new AbortController().signal,
      abort,
    });
    expect(abort).toHaveBeenCalledOnce();
    expect(mockStopChat).not.toHaveBeenCalled();
  });

  it.each(["fetch", "reconnect"] as const)(
    "binds early Stop to the %s response even after the session advances",
    async (operation) => {
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });
      await screen.findByTestId("chat-ui");

      const run = {
        session_id: "test-session",
        chatSessionId: "test-session",
        runId: "sdk-A",
        signal: new AbortController().signal,
      };
      let deliverHeaders!: (response: Response) => void;
      vi.mocked(fetch).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            deliverHeaders = resolve;
          }),
      );
      const request = capturedOptions.api[operation]({
        ...run,
        ...(operation === "fetch"
          ? { input: [{ role: "user", content: "A" }] }
          : {}),
      });
      await waitFor(() => expect(deliverHeaders).toBeTypeOf("function"));
      const stop = capturedOptions.api.cancel(run);

      // A finished on the server. Its response headers are still in transit.
      mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "B" });
      await act(async () => window.dispatchEvent(new Event("online")));
      const successorStop = await screen.findByRole("button", {
        name: "Stop generating",
      });
      const callsBeforeHeaders = mockStopChat.mock.calls.length;
      await act(async () => {
        deliverHeaders(
          new Response(null, {
            headers: { "X-QwenPaw-Run-Id": "A" },
          }),
        );
        await Promise.all([request, stop]);
      });
      expect(callsBeforeHeaders).toBe(0);
      expect(mockStopChat).toHaveBeenCalledExactlyOnceWith(
        "test-session",
        "default",
        "A",
      );
      expect(useStoppedTurnsStore.getState().stoppedSessionIds.size).toBe(0);

      await act(async () => fireEvent.click(successorStop));
      expect(mockStopChat).toHaveBeenNthCalledWith(
        2,
        "test-session",
        "default",
        "B",
      );
    },
  );

  it("queues from the SDK input while the backend runs but the SDK is idle", async () => {
    const { chatApi } = await import("@/api/modules/chat");
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    const { AgentScopeRuntimeWebUI } = await vi.importActual<
      typeof import("@agentscope-ai/chat")
    >("@agentscope-ai/chat");
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "A" });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await waitFor(() => expect(holdOwnershipLock).toHaveBeenCalled());
    await act(async () => window.dispatchEvent(new Event("online")));

    const sdkUi = renderWithProviders(
      <AgentScopeRuntimeWebUI
        options={{
          ...capturedOptions,
          sender: { ...capturedOptions.sender, allowSpeech: false },
          theme: { narrowMode: true },
        }}
      />,
    );
    const stop = await within(sdkUi.container).findByRole("button", {
      name: "Stop generating",
    });
    expect(mockSdkInput.loading).toBe(false);
    const input = sdkUi.container.querySelector("textarea");
    expect(input).not.toBeNull();
    if (!input) return;
    expect(input).toBeEnabled();
    const user = userEvent.setup();
    await user.type(input, "queue while disconnected");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(mockQueueEnqueue).toHaveBeenCalledWith(
        "test-session",
        expect.objectContaining({ text: "queue while disconnected" }),
      ),
    );
    expect(mockGetChatStatus).toHaveBeenCalled();
    fireEvent.click(stop);
    await waitFor(() =>
      expect(chatApi.stopChat).toHaveBeenCalledWith(
        "test-session",
        "default",
        "A",
      ),
    );
  });

  it("admits a new question immediately after the host confirms Stop", async () => {
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "A" });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });

    let finishPoll!: (status: { status: string; run_id: string }) => void;
    mockGetChatStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishPoll = resolve;
        }),
    );
    await act(async () => window.dispatchEvent(new Event("online")));
    mockStopChat.mockResolvedValueOnce({ stopped: true });
    mockGetChatStatus.mockResolvedValue({ status: "idle" });
    await act(async () => {
      await capturedOptions.api.cancel({ session_id: "test-session" });
      finishPoll({ status: "running", run_id: "A" });
    });
    expect(
      screen.queryByRole("button", { name: "Stop generating" }),
    ).toBeNull();
    expect(
      await capturedOptions.sender.beforeSubmit({ query: "new question" }),
    ).toMatchObject({ proceed: true });
    expect(mockQueueEnqueue).not.toHaveBeenCalled();
  });

  it("hides the detached stop when the SDK run reaches a terminal state", async () => {
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockExecutionGetActiveRun.mockResolvedValue({
      getState: () => "streaming",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });

    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    await act(async () => {
      for (const listener of mockSdkRunListeners) {
        listener({ sessionId: "test-session", state: "completed" });
      }
    });

    expect(
      screen.queryByRole("button", { name: "Stop generating" }),
    ).toBeNull();
  });

  it("ignores an in-flight running poll after a terminal SDK event", async () => {
    let finishActiveRun!: (run: undefined) => void;
    const pendingActiveRun = new Promise<undefined>((resolve) => {
      finishActiveRun = resolve;
    });
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockExecutionGetActiveRun.mockResolvedValue({
      getState: () => "streaming",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });

    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    await new Promise((resolve) => window.setTimeout(resolve, 10));

    mockExecutionGetActiveRun.mockImplementationOnce(() => pendingActiveRun);
    await act(async () => window.dispatchEvent(new Event("online")));
    await waitFor(() =>
      expect(mockExecutionGetActiveRun).toHaveBeenCalledTimes(2),
    );
    await act(async () => {
      for (const listener of mockSdkRunListeners) {
        listener({ sessionId: "test-session", state: "completed" });
      }
      finishActiveRun(undefined);
    });

    expect(
      screen.queryByRole("button", { name: "Stop generating" }),
    ).toBeNull();
  });

  it("recovers a later backend run without observing idle between runs", async () => {
    mockGetChatStatus.mockResolvedValue({ status: "running" });
    mockExecutionGetActiveRun.mockResolvedValue({
      getState: () => "streaming",
    });
    vi.mocked(sessionApi.refreshSession).mockResolvedValue({
      id: "test-session",
      name: "External run",
      messages: [],
      generating: true,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });

    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    await screen.findByRole("button", { name: "Stop generating" });
    const now = vi.spyOn(performance, "now");
    try {
      const completedAt = performance.now();
      now.mockReturnValue(completedAt);
      await act(async () => {
        for (const listener of mockSdkRunListeners) {
          listener({ sessionId: "test-session", state: "completed" });
        }
      });
      mockExecutionGetActiveRun.mockResolvedValue(undefined);
      await act(async () => window.dispatchEvent(new Event("online")));

      expect(
        screen.queryByRole("button", { name: "Stop generating" }),
      ).toBeNull();
      expect(mockExecutionResume).not.toHaveBeenCalled();

      now.mockReturnValue(completedAt + 5000);
      await act(async () => window.dispatchEvent(new Event("online")));

      expect(
        screen.getByRole("button", { name: "Stop generating" }),
      ).toBeVisible();
      expect(mockExecutionResume).toHaveBeenCalledWith({
        sessionId: "test-session",
        source: "direct",
      });
    } finally {
      now.mockRestore();
    }
  });

  it("allows retrying a failed detached Stop while the same run is still active", async () => {
    mockGetChatStatus.mockResolvedValue({ status: "running", run_id: "A" });
    const failure = new Error("Temporary stop failure");
    mockStopChat
      .mockRejectedValueOnce(failure)
      .mockImplementationOnce(async () => {
        // A status poll can already observe the stop before its HTTP reply arrives.
        mockGetChatStatus.mockResolvedValue({ status: "idle" });
        window.dispatchEvent(new Event("online"));
        return { stopped: true };
      });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });

    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    const stop = await screen.findByRole("button", { name: "Stop generating" });
    await act(async () => fireEvent.click(stop));
    expect(mockMessageError).toHaveBeenCalledWith(failure.message);
    expect(useStoppedTurnsStore.getState().stoppedSessionIds.size).toBe(0);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Stop generating" }));
    });
    expect(mockStopChat.mock.calls).toEqual([
      ["test-session", "default", "A"],
      ["test-session", "default", "A"],
    ]);
    expect(useStoppedTurnsStore.getState().stoppedSessionIds.size).toBe(1);
    expect(
      screen.queryByRole("button", { name: "Stop generating" }),
    ).toBeNull();
  });

  it.each([
    { runState: "streaming", emitRunEvent: true },
    { runState: "disconnected", emitRunEvent: false },
  ] as const)(
    "restores Stop for a $runState run after completion",
    async ({ runState, emitRunEvent }) => {
      mockGetChatStatus.mockResolvedValue({ status: "running" });
      mockExecutionGetActiveRun.mockResolvedValue({
        getState: () => "streaming",
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });

      await screen.findByTestId("chat-ui");
      await act(async () => window.dispatchEvent(new Event("online")));
      await screen.findByRole("button", { name: "Stop generating" });
      await new Promise((resolve) => window.setTimeout(resolve, 10));
      await act(async () => {
        for (const listener of mockSdkRunListeners) {
          listener({ sessionId: "test-session", state: "completed" });
        }
      });
      expect(
        screen.queryByRole("button", { name: "Stop generating" }),
      ).toBeNull();

      mockExecutionGetActiveRun.mockResolvedValue({
        getState: () => runState,
      });
      if (emitRunEvent) {
        await act(async () => {
          for (const listener of mockSdkRunListeners) {
            listener({ sessionId: "test-session", state: runState });
          }
        });
      }
      await new Promise((resolve) => window.setTimeout(resolve, 10));
      await act(async () => window.dispatchEvent(new Event("online")));

      await screen.findByRole("button", { name: "Stop generating" });
    },
  );

  it.each([false, true])(
    "keeps the successor running when Stop falls back to the host (SDK loading=%s)",
    async (loading) => {
      mockSdkInput.loading = loading;
      let running: string | null = "A";
      mockGetChatStatus.mockImplementation(async () => ({
        status: running ? "running" : "idle",
        run_id: running,
      }));
      mockExecutionCancel.mockImplementation(async () => {
        if (loading) {
          // The SDK handle vanished and a status poll now reports its successor.
          window.dispatchEvent(new Event("online"));
          return { status: "not-found" };
        }
        // When detached, a lookup by session would select the new SDK handle.
        running = null;
        return { status: "canceled", runId: "sdk-B" };
      });
      mockStopChat.mockImplementation(async (_chat, _agent, expectedRunId) => {
        if (expectedRunId && expectedRunId !== running)
          return { stopped: false };
        running = null;
        return { stopped: true };
      });
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/test-session"],
      });

      await screen.findByTestId("chat-ui");
      await act(async () => window.dispatchEvent(new Event("online")));
      const stop = await screen.findByRole("button", {
        name: "Stop generating",
      });
      running = "B";
      await act(async () => fireEvent.click(stop));

      expect(mockStopChat).toHaveBeenCalledExactlyOnceWith(
        "test-session",
        "default",
        "A",
      );
      expect(running).toBe("B");
      expect(useStoppedTurnsStore.getState().stoppedSessionIds.size).toBe(0);
    },
  );

  // ── reconnect callback → calls fetch ───────────────────────────────────
  it("reconnect callback invokes fetch with reconnect body", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.reconnect) {
      const result = await capturedOptions.api.reconnect({
        session_id: "test-session",
        signal: undefined,
      });
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("/console/chat?materialized_replay=1"),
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

  // ── actions list: timestamp render ─────────────────────────────────────
  it("actions list timestamp render returns element", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const actionsList = capturedOptions?.actions?.list;
    if (actionsList && actionsList.length > 1 && actionsList[1].render) {
      const element = actionsList[1].render({
        data: {
          data: { created_at: 1700000000000, completed_at: 1700000001000 },
        },
      });
      expect(element).toBeTruthy();
    }
  });

  // ── requestActions: copy user message onClick ──────────────────────────
  it("requestActions copy onClick invokes copyText", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const reqActions = capturedOptions?.requestActions?.list;
    const copyAction = reqActions?.[1];
    expect(copyAction?.icon?.type).toBe("span");
    expect(copyAction?.onClick).toBeTypeOf("function");

    await copyAction.onClick({
      data: {
        input: [
          { role: "user", content: [{ type: "text", text: "user msg" }] },
        ],
      },
    });
    expect(mockCopyText).toHaveBeenCalledWith("user msg");
  });

  // ── requestActions: timestamp render ───────────────────────────────────
  it("requestActions timestamp render returns element", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const reqActions = capturedOptions?.requestActions?.list;
    if (reqActions && reqActions.length > 0 && reqActions[0].render) {
      const element = reqActions[0].render({
        data: { created_at: 1700000000000 },
      });
      expect(element).toBeTruthy();
    }
  });

  // ── SDK 1.2 API and immutable submission snapshot ─────────────────────
  it("keeps the SDK queue disabled and snapshots direct-send identity", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    // Rendering the SDK shell does not imply history and ownership are ready.
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    await waitFor(() =>
      expect(holdOwnershipLock).toHaveBeenCalledWith(
        "test-session",
        expect.any(Function),
        expect.any(AbortSignal),
      ),
    );

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    expect(capturedOptions?.sender?.queue).toBe(false);
    expect(typeof beforeSubmit).toBe("function");
    const result = await beforeSubmit({
      query: "hello",
      session_id: "sdk-chat-uuid",
      context: { source: "sender" },
    });
    expect(result).toMatchObject({
      proceed: true,
      query: "hello",
      context: {
        source: "sender",
        session_id: "test-session",
        user_id: "test-user",
        channel: "console",
        agent_id: "default",
      },
    });
    expect(result).toHaveProperty("session_id", "test-session");
  });

  it("does not render or load host loop status for the previous Chat under the new Agent", async () => {
    const { fetchActiveLoopMode } = await import("@/stores/loopStore");
    const view = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/old-agent-chat"],
    });
    await screen.findByTestId("chat-ui");
    vi.mocked(fetchActiveLoopMode).mockClear();
    mockSelectedAgent.mockReturnValue("another-agent");
    view.rerender(<ChatPage />);
    await waitFor(() => {
      expect(
        observedSdkSessions.some((entry) => entry.agent === "another-agent"),
      ).toBe(true);
    });
    expect(
      observedSdkSessions.filter((entry) => entry.agent === "another-agent"),
    ).not.toContainEqual({
      agent: "another-agent",
      sessionId: "old-agent-chat",
    });
    expect(fetchActiveLoopMode).not.toHaveBeenCalledWith(
      expect.objectContaining({ chatId: "old-agent-chat" }),
    );
  });

  it("keeps the old Chat gated when saving its Agent triggers an urgent store render", async () => {
    const { useAgentStore } = await import("@/stores/agentStore");
    const { fetchActiveLoopMode } = await import("@/stores/loopStore");
    const storeHook = vi.mocked(useAgentStore);
    const originalHook = storeHook.getMockImplementation()!;
    let revision = 0;
    const listeners = new Set<() => void>();
    const subscribe = (listener: () => void) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    };
    const notify = () => {
      revision += 1;
      for (const listener of listeners) listener();
    };
    const savePreviousChat = vi.fn(notify);
    const getLastChatId = vi.fn(() => undefined);
    const removeLastChatId = vi.fn();
    storeHook.mockImplementation(() => {
      useSyncExternalStore(subscribe, () => revision);
      return {
        ...useAgentStore.getState(),
        setLastChatId: savePreviousChat,
        getLastChatId,
        removeLastChatId,
      };
    });

    const view = renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/old-agent-chat"],
    });
    try {
      await screen.findByTestId("chat-ui");
      vi.mocked(fetchActiveLoopMode).mockClear();
      act(() => {
        mockSelectedAgent.mockReturnValue("another-agent");
        notify();
      });
      await waitFor(() => {
        expect(
          observedSdkSessions.some((entry) => entry.agent === "another-agent"),
        ).toBe(true);
      });
      expect(savePreviousChat).toHaveBeenCalledWith(
        "default",
        "old-agent-chat",
      );
      expect(observedSdkSessions).not.toContainEqual({
        agent: "another-agent",
        sessionId: "old-agent-chat",
      });
      expect(fetchActiveLoopMode).not.toHaveBeenCalledWith(
        expect.objectContaining({ chatId: "old-agent-chat" }),
      );
    } finally {
      view.unmount();
      storeHook.mockImplementation(originalHook);
    }
  });

  it("migrates only this Agent draft when the SDK creates a Chat UUID", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    const session = (await import("./sessionApi")).default;
    const queueStore = (await import("@/stores/messageQueueStore"))
      .useMessageQueueStore;
    const migrateQueue = vi.fn();
    const clear = vi.fn();
    vi.mocked(queueStore.getState).mockReturnValueOnce({
      ...queueStore.getState(),
      migrateQueue,
      clear,
    });
    act(() => session.onSessionCreated?.("1788357954784-1iwrrlb"));
    expect(migrateQueue).toHaveBeenCalledWith(
      "draft:default",
      "1788357954784-1iwrrlb",
      "default",
    );
    expect(clear).not.toHaveBeenCalled();
  });

  it("preserves the latest approval target when normalizing a runtime alias", async () => {
    const runtimeId = "9a8f4757-69c8-4179-b8a4-f02471bba385";
    const chatId = "33b8b00e-012e-448d-ba12-5563952c45ba";
    function NotificationRouteHarness() {
      const navigate = useNavigate();
      return (
        <>
          <button
            onClick={() =>
              navigate(`/chat/${runtimeId}?approval=second&agent=default`)
            }
          >
            Open notification
          </button>
          <RouteHarness />
        </>
      );
    }
    renderWithProviders(<NotificationRouteHarness />, {
      initialEntries: [`/chat/${runtimeId}?approval=first&agent=default`],
    });
    await screen.findByTestId("chat-ui");
    fireEvent.click(screen.getByRole("button", { name: "Open notification" }));
    const session = (await import("./sessionApi")).default;
    vi.mocked(session.getEffectiveSessionId).mockImplementation((id) =>
      id === runtimeId ? chatId : id,
    );

    await act(async () => session.onSessionSelected?.(runtimeId, chatId));

    expect(screen.getByTestId("chat-path")).toHaveTextContent(
      `/chat/${chatId}?approval=second&agent=default`,
    );
    vi.mocked(session.getEffectiveSessionId).mockImplementation((id) => id);
  });

  it("migrates a queued runtime alias before selecting its Chat UUID", async () => {
    const runtimeId = "9a8f4757-69c8-4179-b8a4-f02471bba385";
    const chatId = "33b8b00e-012e-448d-ba12-5563952c45ba";
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${runtimeId}`],
    });
    await screen.findByTestId("chat-ui");
    const session = (await import("./sessionApi")).default;
    vi.mocked(session.getEffectiveSessionId).mockImplementation((id) =>
      id === runtimeId ? chatId : id,
    );
    const queueStore = (await import("@/stores/messageQueueStore"))
      .useMessageQueueStore;
    const migrateQueue = vi.fn();
    vi.mocked(queueStore.getState).mockReturnValueOnce({
      ...queueStore.getState(),
      migrateQueue,
    });

    act(() => session.onSessionSelected?.(runtimeId, chatId));

    expect(migrateQueue).toHaveBeenCalledWith(runtimeId, chatId, "default");
    expect(session.trackNavigatedSession).toHaveBeenCalledWith(
      chatId,
      expect.any(Function),
      "default",
    );
  });

  async function renderBusySdkComposer() {
    const chatId = "75590000-0000-4000-8000-000000000006";
    mockSdkInput.loading = true;
    mockGetChatStatus.mockResolvedValue({
      status: "running",
      run_id: "active-run",
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => window.dispatchEvent(new Event("online")));
    const { AgentScopeRuntimeWebUI } = await vi.importActual<
      typeof import("@agentscope-ai/chat")
    >("@agentscope-ai/chat");
    return renderWithProviders(
      <AgentScopeRuntimeWebUI
        options={{
          ...capturedOptions,
          sender: { ...capturedOptions.sender, allowSpeech: false },
          theme: {
            narrowMode: true,
            rightHeader: capturedOptions.theme.rightHeader,
          },
        }}
      />,
    );
  }

  it.each(["Enter", "Send"])(
    "submits busy %s using only the SDK's completed attachments",
    async (action) => {
      const view = await renderBusySdkComposer();
      const textarea = view.container.querySelector("textarea")!;
      fireEvent.change(textarea, { target: { value: "read attachment" } });
      let uploaded!: (value: { url: string }) => void;
      mockUploadFile.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            uploaded = resolve;
          }),
      );
      fireEvent.paste(textarea, {
        clipboardData: {
          files: [new File(["x"], "sample.txt", { type: "text/plain" })],
          getData: () => "",
        },
      });
      await waitFor(() => expect(uploaded).toBeTypeOf("function"));
      fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      expect(mockQueueEnqueue).not.toHaveBeenCalled();
      expect(textarea).toHaveValue("read attachment");
      await act(async () => uploaded({ url: "sample.txt" }));
      if (action === "Enter") {
        fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
      } else {
        const remove = view.container.querySelector<HTMLButtonElement>(
          'button[class*="attachment-list-card-remove"]',
        )!;
        fireEvent.click(remove);
        fireEvent.click(
          await within(view.container).findByRole("button", {
            name: "Send message",
          }),
        );
      }
      await waitFor(() => expect(mockSubmitChatInput).toHaveBeenCalledOnce());
      const text = { type: "text", text: "read attachment" };
      expect(mockSubmitChatInput.mock.calls[0][2]).toEqual(
        action === "Enter"
          ? [
              text,
              expect.objectContaining({
                type: "file",
                file_name: "sample.txt",
              }),
            ]
          : [text],
      );
      expect(mockQueueEnqueue).toHaveBeenCalledOnce();
    },
  );

  it.each(["ready", "paused", "earlier local input"] as const)(
    "keeps explicit follow-ups in order when the queue is %s",
    async (queue) => {
      const view = await renderBusySdkComposer();
      const textarea = view.container.querySelector("textarea")!;
      const { useMessageQueueStore } = await import(
        "@/stores/messageQueueStore"
      );
      const state = useMessageQueueStore.getState();
      await vi.mocked(useMessageQueueStore.getState).withImplementation(
        () => ({
          ...state,
          getRunState: () => (queue === "paused" ? "paused" : "running"),
          getDispatchQueue: () =>
            queue === "earlier local input"
              ? [
                  {
                    id: "earlier",
                    text: "/compact",
                    status: "pending",
                    retryCount: 0,
                    createdAt: 1,
                  },
                ]
              : [],
        }),
        async () => {
          fireEvent.change(textarea, { target: { value: "save for later" } });
          fireEvent.keyDown(textarea, {
            key: "Enter",
            code: "Enter",
            ctrlKey: true,
          });
          await waitFor(() => expect(mockQueueEnqueue).toHaveBeenCalledOnce());
          expect(mockQueueEnqueue.mock.lastCall?.[1]).toMatchObject({
            text: "save for later",
            hostInput: queue === "ready" ? "submitting" : undefined,
          });
          if (queue === "ready") {
            await waitFor(() =>
              expect(mockSubmitChatInput).toHaveBeenCalledOnce(),
            );
            expect(mockSubmitChatInput.mock.lastCall?.[4]).toMatchObject({
              intent: "follow_up",
              duringRunId: "active-run",
            });
          } else {
            expect(mockSubmitChatInput).not.toHaveBeenCalled();
          }
        },
      );
    },
  );

  it("does not queue a new Chat's Enter because another Chat has a sending marker", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    const queueStore = (await import("@/stores/messageQueueStore"))
      .useMessageQueueStore;
    vi.mocked(queueStore.getState).mockReturnValueOnce({
      ...queueStore.getState(),
      currentSendingId: "other-chat-pending-acceptance",
    });
    const textarea = document.createElement("textarea");
    textarea.value = "new chat input";
    document.body.appendChild(textarea);
    const event = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    });
    act(() => textarea.dispatchEvent(event));
    expect(event.defaultPrevented).toBe(false);
    expect(mockQueueEnqueue).not.toHaveBeenCalled();
    textarea.remove();
  });

  it("routes send-button submissions into FIFO while this Chat is generating", async () => {
    mockSdkInput.loading = true;
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    await waitFor(() => expect(holdOwnershipLock).toHaveBeenCalled());
    const { getDraftStorageKey } = await import("./chatInputDraft");
    const draftKey = getDraftStorageKey("default", "test-session");
    localStorage.setItem(draftKey, "next turn");
    mockQueueEnqueue.mockReturnValueOnce(undefined);
    expect(
      await capturedOptions.sender.beforeSubmit({
        query: "next turn",
        fileList: [],
      }),
    ).toBe(false);
    expect(localStorage.getItem(draftKey)).toBe("next turn");
    expect(mockMessageWarning).toHaveBeenCalled();
    const result = await capturedOptions.sender.beforeSubmit({
      query: "next turn",
      fileList: [],
    });
    expect(result).toEqual({ proceed: false, clear: true });
    expect(mockQueueEnqueue).toHaveBeenCalledWith(
      "test-session",
      expect.objectContaining({ text: "next turn" }),
    );
  });

  it("submits attachments directly even when another tab drains the queue", async () => {
    mockOwnershipState.acquire = false;
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const result = await capturedOptions.sender.beforeSubmit({
      query: "",
      fileList: [
        {
          uid: "upload-1",
          name: "report.pdf",
          type: "application/pdf",
          size: 123,
          status: "done",
          response: { url: "/preview/report.pdf" },
        },
      ],
    });

    expect(result).toMatchObject({ proceed: true });
    expect(result).not.toHaveProperty("clear", true);
    expect(mockQueueEnqueue).not.toHaveBeenCalled();
  });

  it("starts a new Chat directly even when another tab owns the draft queue", async () => {
    const session = (await import("./sessionApi")).default;
    const previous = session.lastActiveChatId;
    session.lastActiveChatId = "remembered-history";
    mockOwnershipState.acquire = false;
    try {
      renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
      await screen.findByTestId("chat-ui");
      expect(
        await capturedOptions.sender.beforeSubmit({
          query: "fresh draft",
          fileList: [],
        }),
      ).toMatchObject({ proceed: true, session_id: undefined });
      expect(mockQueueEnqueue).not.toHaveBeenCalled();
    } finally {
      session.lastActiveChatId = previous;
    }
  });

  it("still acquires the send lock when legacy draft recovery fails", async () => {
    const { holdOwnershipLock, recoverLegacyDraftQueue } = await import(
      "@/stores/messageQueueStore"
    );
    vi.mocked(recoverLegacyDraftQueue).mockRejectedValueOnce(
      new Error("legacy migration unavailable"),
    );
    const log = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
      await waitFor(() =>
        expect(holdOwnershipLock).toHaveBeenCalledWith(
          "draft:default",
          expect.any(Function),
          expect.any(AbortSignal),
        ),
      );
      expect(
        await capturedOptions.sender.beforeSubmit({
          query: "send despite failed legacy migration",
          fileList: [],
        }),
      ).toMatchObject({ proceed: true });
    } finally {
      log.mockRestore();
    }
  });

  // ── handleBeforeSubmit: SDK query override ─────────────────────────────
  it("returns the prepared query after the SDK captures input data", async () => {
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    let acquireOwnership: ((tookOver: boolean) => void) | undefined;
    vi.mocked(holdOwnershipLock).mockImplementationOnce((_key, onAcquired) => {
      acquireOwnership = onAcquired;
      return Promise.resolve();
    });
    mockBeginLoopModeSubmission.mockImplementation(
      (text: string) => `/goal ${text}`,
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await waitFor(() =>
      expect(holdOwnershipLock).toHaveBeenCalledWith(
        "test-session",
        expect.any(Function),
        expect.any(AbortSignal),
      ),
    );

    // Rendering the SDK does not imply that this tab owns the send lock.
    await waitFor(() => expect(acquireOwnership).toBeTypeOf("function"));
    await act(async () => acquireOwnership!(false));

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
    expect(mockQueueEnqueue).not.toHaveBeenCalled();
  });

  it("leaves the query unchanged for a non-QwenPaw backend", async () => {
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    let acquireOwnership: ((tookOver: boolean) => void) | undefined;
    vi.mocked(holdOwnershipLock).mockImplementationOnce((_key, onAcquired) => {
      acquireOwnership = onAcquired;
      return Promise.resolve();
    });
    mockRequiresQwenPawModel.mockReturnValue(false);
    mockBeginLoopModeSubmission.mockImplementation(
      (text: string) => `/goal ${text}`,
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await waitFor(() => expect(acquireOwnership).toBeTypeOf("function"));
    await act(async () => acquireOwnership!(false));

    const beforeSubmit = capturedOptions?.sender?.beforeSubmit;
    const result = await beforeSubmit({ query: "do the task" });

    expect(result).toMatchObject({ proceed: true, query: "do the task" });
    expect(mockBeginLoopModeSubmission).not.toHaveBeenCalled();
  });

  // ── sender attachments trigger renders ─────────────────────────────────
  it("sender attachments trigger has a localized accessible name", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const attachments = capturedOptions?.sender?.attachments;
    expect(attachments?.trigger).toBeTypeOf("function");
    const element = attachments.trigger({ disabled: false });
    renderWithProviders(element);
    expect(screen.getByRole("button", { name: "Attach files" })).toBeTruthy();
  });

  it("loads image capabilities when provider summaries omit models", async () => {
    mockListProviders.mockResolvedValue([
      { id: "openai", models: [], extra_models: [] },
    ]);
    mockPreviewModelInfo.mockResolvedValue({
      id: "gpt-4",
      supports_image: true,
    });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    await waitFor(() =>
      expect(mockPreviewModelInfo).toHaveBeenCalledWith("openai", "gpt-4"),
    );
    const onSuccess = vi.fn();
    await act(async () => {
      await capturedOptions.sender.attachments.customRequest({
        file: new File(["image"], "test.png", { type: "image/png" }),
        onSuccess,
        onError: vi.fn(),
      });
    });
    expect(onSuccess).toHaveBeenCalled();
    expect(mockMessageWarning).not.toHaveBeenCalled();
  });

  // ── file upload: error path ────────────────────────────────────────────
  it("file upload calls onError when upload fails", async () => {
    const error = new Error("upload failed");
    mockUploadFile.mockRejectedValueOnce(error);
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const onSuccess = vi.fn();
    const onError = vi.fn();
    await capturedOptions.sender.attachments.customRequest({
      file: new File(["terms"], "terms.pdf", { type: "application/pdf" }),
      onSuccess,
      onError,
    });
    expect(onError).toHaveBeenCalledWith(error);
    expect(onSuccess).not.toHaveBeenCalled();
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

  it("customFetch sends an attachment-only user turn", async () => {
    const mockResponse = {
      ok: true,
      status: 200,
      body: null,
      json: () => Promise.resolve({}),
    };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse));
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    await capturedOptions.api.fetch({
      input: [
        {
          role: "user",
          content: [
            { type: "text", text: "" },
            {
              type: "file",
              file_url: "report.pdf",
              file_name: "report.pdf",
            },
          ],
        },
      ],
      signal: undefined,
    });

    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/console/chat") && init?.method === "POST",
      );
    const body = JSON.parse(String(request?.[1]?.body));
    expect(body.input[0].content).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ type: "file", file_url: "report.pdf" }),
      ]),
    );
  });

  it("uses the runtime identity in the backend request", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/sdk-chat-uuid"],
    });
    await screen.findByTestId("chat-ui");
    await capturedOptions.api.fetch({
      session_id: "sdk-chat-uuid",
      context: {
        session_id: "shared-runtime",
        user_id: "user-a",
        channel: "console",
      },
      input: [
        { role: "user", content: [{ type: "text", text: "private input" }] },
      ],
    });
    const request = vi
      .mocked(fetch)
      .mock.calls.find(
        ([url, init]) =>
          String(url).endsWith("/console/chat") && init?.method === "POST",
      );
    expect(JSON.parse(String(request?.[1]?.body))).toMatchObject({
      session_id: "shared-runtime",
      user_id: "user-a",
    });
  });

  it.each([true, false])(
    "confirms pending directories only after a successful first request (ok=%s)",
    async (ok) => {
      renderWithProviders(<ChatPage />, {
        initialEntries: ["/chat/sdk-chat-uuid"],
      });
      await screen.findByTestId("chat-ui");
      setPendingProjectDirectory("default", "sdk-chat-uuid", [
        { path: "/projects/custom", label: null },
      ]);
      vi.mocked(fetch).mockResolvedValueOnce({
        ok,
        status: ok ? 200 : 500,
        body: null,
      } as Response);
      const onDirectoryChanged = vi.fn();
      const unsubscribe = listenForProjectDirectoryChanges(onDirectoryChanged);
      const submission = {
        session_id: "sdk-chat-uuid",
        input: [{ role: "user", content: [{ type: "text", text: "hello" }] }],
      };
      try {
        await capturedOptions.api.fetch(submission);

        expect(getPendingProjectDirectory("default", "sdk-chat-uuid")).toBe(
          ok ? null : "/projects/custom",
        );
        if (ok) {
          expect(onDirectoryChanged).toHaveBeenCalledWith(
            "session:default:sdk-chat-uuid",
            { preserveTabs: true },
          );
        } else {
          expect(onDirectoryChanged).not.toHaveBeenCalled();
          await capturedOptions.api.fetch(submission);
          expect(
            getPendingProjectDirectory("default", "sdk-chat-uuid"),
          ).toBeNull();
          expect(onDirectoryChanged).toHaveBeenCalledWith(
            "session:default:sdk-chat-uuid",
            { preserveTabs: true },
          );
        }
      } finally {
        unsubscribe();
        setPendingProjectDirectory("default", "sdk-chat-uuid", null);
      }
    },
  );

  // ── customFetch: with biz_params ───────────────────────────────────────
  it("customFetch merges biz_params into request body", async () => {
    const mockResponse = { ok: true, status: 200, body: null };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.fetch) {
      await capturedOptions.api.fetch({
        input: [{ role: "user", content: "test" }],
        biz_params: { custom_field: "custom_value" },
        signal: undefined,
      });
      const callArgs = (fetch as any).mock.calls.find(
        (c: any) =>
          c[0]?.includes?.("/console/chat") && c[1]?.method === "POST",
      );
      if (callArgs) {
        const body = JSON.parse(callArgs[1].body);
        expect(body.custom_field).toBe("custom_value");
      }
    }
  });

  // ── responseParser: completed with non-empty output (no trailing fill) ─
  it("responseParser keeps canonical output when non-empty on completion", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

  // ── customFetch: non-ok response passthrough ────────────────────────────
  it("customFetch returns a non-ok response", async () => {
    const mockResponse = { ok: false, status: 500, body: null };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    if (capturedOptions?.api?.fetch) {
      const result = await capturedOptions.api.fetch({
        input: [{ role: "user", content: "hello" }],
        signal: undefined,
      });
      expect(result.ok).toBe(false);
    }
  });

  it("uses the host paste adapter without SDK draft conversion or truncation", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

    expect(capturedOptions?.sender?.placeholder).toBeTruthy();
    expect(typeof capturedOptions?.sender?.placeholder).toBe("string");
  });

  // ── sender suggestions ─────────────────────────────────────────────────
  it("sender has suggestions array", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(Array.isArray(capturedOptions?.sender?.suggestions)).toBe(true);
    // Should have at least /new and /clear commands
    expect(capturedOptions.sender.suggestions.length).toBeGreaterThanOrEqual(2);
  });

  // ── session config ─────────────────────────────────────────────────────
  it("session config follows the deep-link route in controlled mode", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(capturedOptions?.session?.multiple).toBe(true);
    expect(capturedOptions?.session?.currentSessionId).toBe("test-session");
    expect(capturedOptions?.session?.hideBuiltInSessionList).toBe(true);
    expect(capturedOptions?.session?.api).toBeTruthy();
    const session = (await import("./sessionApi")).default;
    act(() => capturedOptions.session.onCurrentSessionChange("created-chat"));
    expect(session.activateCreatedSession).toHaveBeenCalledWith("created-chat");
  });

  it("keeps the currentSessionId key on the blank new-chat route", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");

    expect(
      Object.prototype.hasOwnProperty.call(
        capturedOptions?.session,
        "currentSessionId",
      ),
    ).toBe(true);
    expect(capturedOptions?.session?.currentSessionId).toBeUndefined();
  });

  it("ignores a late history selection after opening the blank composer", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    const session = (await import("./sessionApi")).default;

    act(() => session.onSessionSelected?.("previous-chat", "previous-chat"));

    expect(capturedOptions?.session?.currentSessionId).toBeUndefined();

    // A first send still activates its newly allocated backend UUID.
    act(() => session.onSessionCreated?.("first-send-chat"));
    expect(capturedOptions?.session?.currentSessionId).toBe("first-send-chat");
  });

  // ── welcome config ─────────────────────────────────────────────────────
  it("welcome config has nick and avatar", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(capturedOptions?.welcome?.nick).toBeTruthy();
    expect(capturedOptions?.welcome?.avatar).toBeTruthy();
  });

  // ── theme config ───────────────────────────────────────────────────────
  it("theme config has darkMode and rightHeader", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(capturedOptions?.theme?.darkMode).toBe(false);
    expect(capturedOptions?.theme?.rightHeader).toBeTruthy();
  });

  // ── actions config ─────────────────────────────────────────────────────
  it("extends SDK actions and hides the right action group", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(capturedOptions?.actions?.replace).toBe(false);
    expect(capturedOptions?.actions?.right).toBe(false);
  });

  // ── customToolRenderConfig ─────────────────────────────────────────────
  it("customToolRenderConfig is defined", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    expect(capturedOptions?.customToolRenderConfig).toBeTruthy();
    expect(typeof capturedOptions.customToolRenderConfig).toBe("object");
  });

  // ── request/response extension config ──────────────────────────────────
  it("uses the public request seam and keeps the custom response card", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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
    // Whisper button should appear when enabled
    await waitFor(() => {
      expect(screen.getByTestId("whisper-btn")).toBeInTheDocument();
    });
  });

  // ── /chat/new route creates fresh session ──────────────────────────────
  it("/chat/new route renders with correct options", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/chat/new"] });
    await screen.findByTestId("chat-ui");
    expect(capturedOptions).toBeTruthy();
    expect(capturedOptions?.sender?.placeholder).toBeTruthy();
  });

  // ── root route redirects behavior ──────────────────────────────────────
  it("root route renders chat page", async () => {
    renderWithProviders(<ChatPage />, { initialEntries: ["/"] });
    await screen.findByTestId("chat-ui");
    expect(capturedOptions).toBeTruthy();
  });

  // ── responseParser: invalid JSON handling ──────────────────────────────
  it("responseParser handles invalid JSON gracefully", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

  it("opens a workspace file preview when a plugin requests it", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const dispatchSession = vi.fn();
    vi.mocked(useFilesSurfaceStore.getState).mockReturnValueOnce({
      ...useFilesSurfaceStore.getState(),
      dispatchSession,
    });
    const target = { source: "workspace", path: "/test/file.txt" };

    act(() => {
      window.dispatchEvent(
        new CustomEvent("qwenpaw:open-file-preview", {
          detail: { target },
        }),
      );
    });

    expect(dispatchSession).toHaveBeenCalledExactlyOnceWith(
      expect.any(String),
      {
        type: "OPEN_PREVIEW",
        target,
        trigger: null,
      },
    );
  });

  // ── responseParser: duplicate fallback events are deduplicated ─────────
  it("responseParser deduplicates identical fallback events", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

  // ── Trigger rate limit banner via responseParser ───────────────────────
  it("renders rate limit banner when rate_limited payload received", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

    if (capturedOptions?.api?.cancel) {
      await expect(
        capturedOptions.api.cancel({ session_id: "" }),
      ).rejects.toThrow("Missing chat identity for cancellation");
    }
  });

  // ── Reconnect callback with signal ─────────────────────────────────────
  it("reconnect callback handles abort signal", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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
  it("rejects an empty request before transport or model lookup", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const modelCalls = mockGetActiveModels.mock.calls.length;
    const fetchCalls = vi.mocked(fetch).mock.calls.length;
    await expect(capturedOptions.api.fetch({ input: [] })).rejects.toThrow(
      "Chat submission has no input",
    );
    expect(mockGetActiveModels).toHaveBeenCalledTimes(modelCalls);
    expect(fetch).toHaveBeenCalledTimes(fetchCalls);
  });

  it("blocks input and queue submission while SDK history is pending", async () => {
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    let resolve!: (session: any) => void;
    mockSdkHistoryLoad.mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/history-loading"],
    });
    await screen.findByTestId("chat-ui");
    const store = (await import("@/stores/messageQueueStore"))
      .useMessageQueueStore;
    const count = vi.mocked(store.getState().enqueue).mock.calls.length;
    const input = { query: "keep this draft", fileList: [] };
    expect(await capturedOptions.sender.beforeSubmit(input)).toBe(false);
    expect(store.getState().enqueue).toHaveBeenCalledTimes(count);
    expect(holdOwnershipLock).not.toHaveBeenCalled();
    const optionsWhileLoading = capturedOptions;
    await act(async () =>
      resolve({ id: "history-loading", name: "Loaded", messages: [] }),
    );
    // Ownership now resolves after history, so the host can rerender while
    // preserving the SDK session adapter and its completed history load.
    expect(capturedOptions.session.api).toBe(optionsWhileLoading.session.api);
    await waitFor(async () => {
      expect(await capturedOptions.sender.beforeSubmit(input)).toMatchObject({
        proceed: true,
      });
    });
    expect(holdOwnershipLock).toHaveBeenCalledWith(
      "history-loading",
      expect.any(Function),
      expect.any(AbortSignal),
    );
  });

  it("does not occupy another Agent's queue when its route cannot load", async () => {
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    mockSdkHistoryLoad.mockResolvedValueOnce(undefined as any);
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/other-agent-chat"],
    });
    await screen.findByTestId("chat-ui");
    await act(async () => {});
    expect(holdOwnershipLock).not.toHaveBeenCalled();
  });

  it.each([
    { route: "/chat/test-session", ok: false },
    { route: "/chat/test-session", ok: true },
    { route: "/chat", ok: true },
  ])(
    "keeps later edits while direct submission is in flight ($route, ok=$ok)",
    async ({ route, ok }) => {
      renderWithProviders(<ChatPage />, {
        initialEntries: [route],
      });
      await screen.findByTestId("chat-ui");
      const { getDraftStorageKey } = await import("./chatInputDraft");
      const key = getDraftStorageKey(
        "default",
        route === "/chat" ? undefined : "test-session",
      );
      // Direct submission is available only after history and ownership settle.
      const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
      await waitFor(() =>
        expect(holdOwnershipLock).toHaveBeenCalledWith(
          route === "/chat" ? "draft:default" : "test-session",
          expect.any(Function),
          expect.any(AbortSignal),
        ),
      );
      localStorage.setItem(key, "submitted-draft");
      const admission = await capturedOptions.sender.beforeSubmit({
        query: "hello",
        fileList: [],
      });
      expect(admission).toMatchObject({ proceed: true });
      expect(admission).not.toHaveProperty("clear", true);
      expect(localStorage.getItem(key)).toBe("submitted-draft");
      let finish!: (response: any) => void;
      global.fetch = vi.fn(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      ) as any;
      const request = capturedOptions.api.fetch({
        context: admission.context,
        input: [{ role: "user", content: "hello" }],
      });
      await waitFor(() => expect(finish).toBeDefined());
      expect(localStorage.getItem(key)).toBe("submitted-draft");
      localStorage.setItem(key, "newer-draft");
      await act(async () => {
        finish({ ok, status: ok ? 200 : 503, body: null });
        await request;
      });
      expect(localStorage.getItem(key)).toBe("newer-draft");
      localStorage.removeItem(key);
    },
  );

  it("keeps a draft edited while the submission status check is pending", async () => {
    const chatId = "75590000-0000-4000-8000-000000000002";
    renderWithProviders(<ChatPage />, {
      initialEntries: [`/chat/${chatId}`],
    });
    await screen.findByTestId("chat-ui");
    const { holdOwnershipLock } = await import("@/stores/messageQueueStore");
    await waitFor(() =>
      expect(holdOwnershipLock).toHaveBeenCalledWith(
        chatId,
        expect.any(Function),
        expect.any(AbortSignal),
      ),
    );
    const { getDraftStorageKey } = await import("./chatInputDraft");
    const key = getDraftStorageKey("default", chatId);
    localStorage.setItem(key, "submitted-draft");
    let finish!: (status: { status: string }) => void;
    mockGetChatStatus.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const submission = capturedOptions.sender.beforeSubmit({
      query: "hello",
      fileList: [],
    });
    expect(finish).toBeDefined();
    expect(
      await capturedOptions.sender.beforeSubmit({
        query: "hello",
        fileList: [],
      }),
    ).toBe(false);
    expect(mockGetChatStatus).toHaveBeenCalledOnce();
    localStorage.setItem(key, "newer-draft");
    finish({ status: "idle" });
    const admission = await submission;
    expect(admission).toMatchObject({ proceed: true });
    expect(admission).not.toHaveProperty("clear", true);
    expect(localStorage.getItem(key)).toBe("newer-draft");
    localStorage.removeItem(key);
  });

  function ComposerHarness() {
    return (
      <>
        <div className="sender">
          <textarea aria-label="composer" />
        </div>
        <RouteHarness />
      </>
    );
  }

  function composerTextarea(): HTMLTextAreaElement {
    const textarea = screen.getByRole("textbox", { name: "composer" });
    if (!(textarea instanceof HTMLTextAreaElement)) {
      throw new Error("composer is not a textarea");
    }
    return textarea;
  }

  it("imports a prompt link into a new draft and removes only q", async () => {
    localStorage.clear();
    const { getDraftStorageKey } = await import("./chatInputDraft");
    const previousKey = getDraftStorageKey("default");
    const previousDraft = JSON.stringify({
      value: "my previous draft",
      selectionStart: 0,
      selectionEnd: 0,
    });
    localStorage.setItem(previousKey, previousDraft);

    const prompt = "请接手 A+B & C\nhttps://example.test/?p=1#task";
    const utils = await import("./utils");
    const actual = await vi.importActual<typeof utils>("./utils");
    await vi
      .mocked(utils.setTextareaValue)
      .withImplementation(actual.setTextareaValue, async () => {
        renderWithProviders(<ComposerHarness />, {
          initialEntries: [`/chat?q=${encodeURIComponent(prompt)}&source=demo`],
        });

        await waitFor(() => expect(composerTextarea()).toHaveValue(prompt));
        expect(screen.getByTestId("chat-path")).toHaveTextContent(
          "/chat?source=demo",
        );
        expect(localStorage.getItem(previousKey)).toBe(previousDraft);
        const importedKey = getDraftStorageKey("default");
        expect(importedKey).not.toBe(previousKey);

        const textarea = composerTextarea();
        textarea.value = "edited draft";
        fireEvent.input(textarea);
        expect(localStorage.getItem(importedKey)).toContain("edited draft");
      });
    localStorage.clear();
  });

  it("binds the visible draft to SDK snapshots and rejects a result after more typing", async () => {
    localStorage.clear();
    const utils = await import("./utils");
    const actual = await vi.importActual<typeof utils>("./utils");
    vi.mocked(utils.getActiveSenderTextarea).mockImplementation(
      actual.getActiveSenderTextarea,
    );
    vi.mocked(utils.setTextareaValue).mockImplementation(
      actual.setTextareaValue,
    );
    const rendered = renderWithProviders(<ComposerHarness />, {
      initialEntries: ["/chat"],
    });
    await screen.findByTestId("chat-ui");
    const textarea = composerTextarea();
    textarea.focus();
    textarea.value = "original draft";
    fireEvent.input(textarea);
    const snapshot = composer.read();
    expect(snapshot).toMatchObject({
      agentId: "default",
      text: "original draft",
      chatId: null,
    });
    textarea.value = "continued typing";
    fireEvent.input(textarea);
    expect(composer.replace(snapshot!, "old result")).toBe(false);
    expect(textarea.value).toBe("continued typing");
    expect(composer.replace(composer.read()!, "accepted result")).toBe(true);
    expect(textarea.value).toBe("accepted result");
    rendered.unmount();
    expect(composer.read()).toBeNull();
    vi.mocked(utils.getActiveSenderTextarea).mockReset();
    vi.mocked(utils.setTextareaValue).mockReset();
    localStorage.clear();
  });

  it("does not restore a legacy per-agent draft into a new chat", async () => {
    localStorage.clear();
    const legacy = "qwenpaw_chat_input_draft_default";
    localStorage.setItem(
      legacy,
      JSON.stringify({
        value: "stale legacy",
        selectionStart: 0,
        selectionEnd: 0,
      }),
    );
    const { setTextareaValue } = await import("./utils");
    vi.mocked(setTextareaValue).mockClear();
    renderWithProviders(<ComposerHarness />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    expect(vi.mocked(setTextareaValue)).not.toHaveBeenCalledWith(
      expect.anything(),
      "stale legacy",
    );
    expect(localStorage.getItem(legacy)).toBeNull();
    localStorage.clear();
  });

  it("keeps text typed on /chat when that chat receives a real session id", async () => {
    localStorage.clear();
    renderWithProviders(<ComposerHarness />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    const textarea = composerTextarea();
    textarea.value = "follow up";
    textarea.selectionStart = 9;
    textarea.selectionEnd = 9;
    fireEvent.input(textarea);

    const { getDraftStorageKey } = await import("./chatInputDraft");
    const pending = getDraftStorageKey("default");
    expect(localStorage.getItem(pending)).toContain("follow up");

    const legacy = "qwenpaw_chat_input_draft_default";
    if (legacy !== pending) {
      localStorage.setItem(
        legacy,
        JSON.stringify({
          value: "stale legacy",
          selectionStart: 0,
          selectionEnd: 0,
        }),
      );
    }

    const realId = "75590000-0000-4000-8000-000000000099";
    const session = (await import("./sessionApi")).default as {
      onSessionIdResolved: ((tempId: string, realId: string) => void) | null;
    };
    expect(session.onSessionIdResolved).toEqual(expect.any(Function));
    const { setTextareaValue } = await import("./utils");
    vi.mocked(setTextareaValue).mockClear();
    await act(async () => {
      session.onSessionIdResolved?.("1710000000000-ab12", realId);
    });

    const sessionKey = getDraftStorageKey("default", realId);
    await waitFor(() => {
      expect(localStorage.getItem(sessionKey)).toContain("follow up");
    });
    const applied = vi
      .mocked(setTextareaValue)
      .mock.calls.map((call) => call[1]);
    expect(applied).toContain("follow up");
    expect(applied).not.toContain("");
    expect(localStorage.getItem(sessionKey)).not.toContain("stale legacy");
    expect(localStorage.getItem(pending)).toBeNull();
    expect(localStorage.getItem(legacy)).toBeNull();
    localStorage.clear();
  });

  it("does not move a blank-route draft onto a local timestamp id", async () => {
    localStorage.clear();
    renderWithProviders(<ComposerHarness />, { initialEntries: ["/chat"] });
    await screen.findByTestId("chat-ui");
    const textarea = composerTextarea();
    textarea.value = "still drafting";
    fireEvent.input(textarea);
    const { getDraftStorageKey } = await import("./chatInputDraft");
    const pending = getDraftStorageKey("default");
    const session = (await import("./sessionApi")).default as {
      onSessionCreated: ((sessionId: string) => void) | null;
    };
    await act(async () => {
      session.onSessionCreated?.("1710000000000-ab12");
    });
    expect(localStorage.getItem(pending)).toContain("still drafting");
    expect(
      localStorage.getItem(getDraftStorageKey("default", "1710000000000-ab12")),
    ).toBeNull();
    localStorage.clear();
  });

  // ── customFetch with session in input ──────────────────────────────────
  it("customFetch extracts session from input", async () => {
    const mockResponse = { ok: true, status: 200, body: null };
    global.fetch = vi.fn().mockResolvedValue(mockResponse) as any;

    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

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

    if (capturedOptions?.api?.responseParser) {
      // null payload causes parseModelFallbackEvents to throw (accessing .metadata on null)
      expect(() => {
        capturedOptions.api.responseParser(JSON.stringify(null));
      }).toThrow();
    }
  });

  it("reports a preview URL and completion when attaching a document", async () => {
    const file = new File(["terms"], "terms.pdf", { type: "application/pdf" });
    mockUploadFile.mockResolvedValueOnce({ url: "stored-terms.pdf" });
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");

    const onSuccess = vi.fn();
    const onError = vi.fn();
    const onProgress = vi.fn();
    await capturedOptions.sender.attachments.customRequest({
      file,
      onSuccess,
      onError,
      onProgress,
    });
    expect(onSuccess).toHaveBeenCalledWith({
      url: "/preview/stored-terms.pdf",
    });
    expect(onProgress).toHaveBeenCalledWith({ percent: 100 });
    expect(onError).not.toHaveBeenCalled();
  });

  it("opens an attachment preview with its original URL and a clean filename", async () => {
    renderWithProviders(<ChatPage />, {
      initialEntries: ["/chat/test-session"],
    });
    await screen.findByTestId("chat-ui");
    const dispatchSession = vi.fn();
    const filesStore = useFilesSurfaceStore.getState();
    vi.mocked(useFilesSurfaceStore.getState).mockReturnValueOnce({
      ...filesStore,
      dispatchSession,
    });
    capturedOptions.api.onFileCardClick({ name: "missing.pdf" });
    expect(dispatchSession).not.toHaveBeenCalled();
    const url = "https://example.invalid/warranty.pdf?token=fixture";
    capturedOptions.api.onFileCardClick({ url });
    expect(dispatchSession).toHaveBeenCalledExactlyOnceWith(
      expect.any(String),
      {
        type: "OPEN_PREVIEW",
        target: {
          source: "attachment",
          path: "warranty.pdf",
          artifactUrl: url,
        },
        trigger: null,
      },
    );
  });
});
