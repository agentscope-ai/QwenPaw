import {
  ExpansionContext,
  createExpansionState,
} from "../../components/Chat/expansionState";
import { partialPageOwner, retainReadingWindow } from "./retainReadingWindow";
import { TurnForkAction } from "./TurnForkAction";
import { TurnRegenerateAction } from "./TurnRegenerateAction";
import {
  sessionSwitch,
  useSessionSwitchStore,
} from "../../stores/sessionSwitchStore";
import { useMessageHistoryNavigation } from "./useMessageHistoryNavigation";
import {
  BOTTOM_THRESHOLD_PX,
  distanceFromBottom,
  type BottomFollowController,
} from "./bottomFollow";
import { ChatBottomFollow } from "./ChatBottomFollow";
import { ChatSessionActivation } from "./components/ChatSessionActivation";
import {
  ChatSessionTransition,
  ReadyChatWelcome,
} from "./components/ChatSessionTransition";
import { ChatWelcome } from "./components/ChatWelcome";
import { useChatRouteResolution } from "./hooks/useChatRouteResolution";
import { useAdvisorDecisionAvailability } from "./hooks/useAdvisorDecisionAvailability";
import { loadSessionModel } from "../../features/session-settings/sessionModel";
import {
  migratePendingSessionSettings,
  savePendingSessionSettings,
  withPendingSessionSettings,
} from "@/features/session-settings/pendingSessionSettings";
import { setPendingThinking } from "@/features/thinking/sessionThinkingApi";
import { SessionModelPicker } from "./ModelSelector/SessionModelPicker";
import { SessionBackendChoices } from "./ModelSelector/SessionBackendChoices";
import { useSessionBackend } from "@/features/session-settings/useSessionBackend";
import {
  previewBackend,
  draftBackendChoice,
  displayedApproval,
  matchesShown,
  needsApprovalChoice,
  shownSourceApproval,
  type HarnessChoice,
  type HarnessPreferences,
} from "@/features/session-settings/sessionBackend";
import {
  harnessMarketPath,
  harnessSettingsPath,
  installedPluginPath,
} from "@/features/harness/navigation";
import { useHarnessCatalog } from "@/plugins/harnesses";
import {
  AgentScopeRuntimeWebUI,
  useChatAnywhereSessionsState,
  IAgentScopeRuntimeWebUIOptions,
  type IAgentScopeRuntimeRequest,
  type IAgentScopeRuntimeWebUIInputData,
  type IAgentScopeRuntimeWebUISession,
  type IAgentScopeRuntimeWebUISenderActionInfo,
  type IAgentScopeRuntimeWebUISenderBeforeSubmitResult,
  type IAgentScopeRuntimeWebUIRef,
  type IAgentScopeRuntimeWebUISubmissionContext,
  type IAgentScopeRuntimeWebUITransportContext,
} from "@agentscope-ai/chat";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Alert, Button, Modal, Result, Tooltip } from "antd";
import { flushSync } from "react-dom";
import { useAppMessage } from "../../hooks/useAppMessage";
import { useIsMobile } from "../../hooks/useIsMobile";
import {
  CircleAlert as ExclamationCircleOutlined,
  Copy,
  Paperclip as SparkAttachmentLine,
  RotateCw,
  Settings as SettingOutlined,
  TriangleAlert,
  Square,
} from "lucide-react";
import { usePlugins } from "../../plugins/PluginContext";
import { bindChatSubmit } from "../../plugins/hostSdk/chatSubmit";
import { bindChatComposer, composer } from "../../plugins/hostSdk/composer";
import { enqueuePluginSubmission } from "./pluginSubmission";
import { useTranslation } from "react-i18next";
import { AnimatePresence } from "motion/react";
import { useMemoizedFn } from "ahooks";
import { useLocation, useNavigate } from "react-router-dom";
import sessionApi, {
  buildPendingUserCard,
  mergeHistoryMessages,
} from "./sessionApi";
import {
  captureLiveTurn,
  releaseRegeneration,
  type LiveTurnOwner,
  captureResumedTurn,
  confirmHistoryResponse,
  getPendingHistoryWriter,
  type PendingHistoryWriter,
  hasPendingLiveTurn,
  hasUncapturedLiveTurn,
  historyPagingId,
  userReceipt,
  historyAnchorId,
  responseTurnId,
  reconcileHistorySnapshot,
} from "./chatHistoryRefresh";
import {
  getDraftStorageKey,
  rotatePendingComposer,
  useChatInputDraft,
} from "./chatInputDraft";
import {
  discardChatQueue,
  stopBackgroundQueue,
  hasBackgroundQueue,
} from "./backgroundQueueRegistry";
import {
  attachClientMessageId,
  createClientMessageId,
} from "../../utils/clientMessageId";
import defaultConfig, { getDefaultConfig } from "./OptionsPanel/defaultConfig";
import { chatApi, type RegenerationInput } from "../../api/modules/chat";
import { ApiError } from "../../api/request";
import {
  admitHarness,
  conflictMessage,
  leavesThread,
} from "./harnessAdmission";
import { agentApi } from "../../api/modules/agent";
import { skillApi } from "../../api/modules/skill";
import { getApiUrl } from "../../api/config";
import { getConsoleAssetUrl } from "../../utils/runtimeBasePath";
import { buildAuthHeaders } from "../../api/authHeaders";
import { providerApi } from "../../api/modules/provider";
import type { SkillSpec } from "../../api/types";
import { useIsAdvisorConversation } from "./ModelSelector/AdvisorModelsPill";
import { useTheme } from "../../contexts/ThemeContext";
import { useAgentStore } from "../../stores/agentStore";
import {
  findSessionPrefillText,
  syncSessionsGlobal,
  useSessionListStore,
} from "../../stores/sessionListStore";
import {
  beginLoopModeSubmission,
  fetchActiveLoopMode,
  fetchAvailableLoopModes,
  markLoopModeRunning,
  prepareLoopModeMessage,
  useLoopStore,
} from "../../stores/loopStore";
import type { SessionCommand } from "../../api/modules/chat";
import {
  sessionCommands,
  listWaitingItems,
  localWaitingIds,
  waitingItems,
} from "./sessionCommands";
import { buildLoopSlashSuggestions } from "./loopSlashSuggestions";
import { InlineMarkdown } from "../../components/Markdown/InlineMarkdown";
import { LoopModeSelector } from "../../components/LoopInput";
import { useChatAnywhereInput } from "@agentscope-ai/chat";
import { useChatAnywhereI18n } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereI18nContext";
import styles from "./index.module.less";
import { IconButton } from "@agentscope-ai/design";
import {
  CHAT_WIDE_MODE_CHANGE_EVENT,
  getChatWideModePreference,
} from "@/utils/chatLayoutPreference";
import { toChatThemeHex } from "@/utils/chatThemeColor";
import ChatActionGroup from "./components/ChatActionGroup";
import ContextUsageIndicator from "./components/ContextUsageIndicator";
import { wrapChatResponseUsageStream } from "./turnUsage";
import { batchLiveChatDeltas } from "./liveDeltaBatch";
import { SESSION_LIST_REFRESH_EVENT } from "../../stores/sessionListStore";
import { wrapReplayFastForward } from "./replayFastForward";
import {
  clearTurnStopped,
  markTurnStopped,
  useStoppedTurnsStore,
} from "./stoppedTurns";
import { useTurnUsageStore } from "./turnUsageStore";
import ChatHeaderTitle from "./components/ChatHeaderTitle";
import {
  buildFallbackSystemMessage,
  buildMediaOmittedSystemMessage,
  mediaOmittedNoticeKey,
  modelFallbackEventKey,
  parseMediaOmittedNotice,
  parseModelFallbackEvents,
  type MediaOmittedNotice,
  type ModelFallbackEvent,
} from "./fallbackNotice";
import ChatSessionInitializer from "./components/ChatSessionInitializer";
import { ApprovalCard } from "../../components/ApprovalCard/ApprovalCard";
import { commandsApi } from "../../api/modules/commands";
import type { PendingApproval } from "../../api/modules/console";
import { useApprovalContext } from "../../contexts/ApprovalContext";
import {
  useChatScalarSnapshot,
  useChatListSnapshot,
} from "../../plugins/registry/useChatExtensions";
import { chatExtensions } from "../../plugins/registry/chatExtensions";
import { PluginSlotBoundary } from "../../plugins/registry/PluginSlotBoundary";
import {
  resolveLocalized,
  type ChatApprovalRendererItem,
  type ChatActionSpec,
  type ChatToolRendererItem,
  type ChatCardItem,
  type ChatRequestData,
  type WelcomeRenderProps,
} from "../../plugins/registry/types";
import { ChatScalar, ChatList } from "../../plugins/registry/slotKeys";
import { HostResponseCard } from "./HostBubbles";
import { HandoffPreview } from "./HandoffBoundary";
import { HistoryMessageWindowCard } from "./HistoryMessageWindow";
import { ChatUserMessageNavigation } from "./ChatUserMessageNavigation";
import {
  createHistoryMessageWindowCard,
  HISTORY_MESSAGE_WINDOW_CARD,
  historyMessageWindow,
  splitHistoryMessagesIntoTurnRows,
  olderBoundary,
  boundHistoryRows,
  type HistoryNavigationMode,
} from "./historyMessageWindowStore";
import { QuoteSelection } from "./QuoteSelection";
import { cancelSdkChatRequest, ChatRunCancellation } from "./sdkCancellation";
import {
  applyHostInputReceipt,
  awaitQueueAcceptance,
  recoverSendingQueueHead,
  refreshHostInputs,
  restoreHostQueue,
  pauseChatQueue,
  resumeChatQueue,
  submittingHostInputs,
  reconcileChatHistory,
  waitForChatIdle,
  waitForChatStatusIdle,
} from "./chatRunLifecycle";
import {
  applyChatPayloadTransforms,
  bindChatSubmission,
  queuedContent,
  queuedBizParams,
  queuedQuery,
  chatRequestOptions,
  DEFAULT_USER_ID,
  DEFAULT_CHANNEL,
} from "./chatPayload";
import {
  startAllBackgroundQueues,
  startBackgroundQueue,
} from "./backgroundQueue";
import { createSdkSessionAdapter } from "./sdkSessionAdapter";
import { migrateChatSessionPreferences } from "./chatSessionPreferences";
import {
  buildChatSubmissionContext,
  resolveChatRequestSnapshot,
} from "./sdkRequestSnapshot";
import { DownloadableAudios } from "../../components/Chat/MediaDownload";
import { withGenericFallback } from "../../components/Chat/ToolCards/adapters/v1Adapter";
import FilesDrawer from "../../features/files-workspace/FilesDrawer";
import SessionProjectDirectory from "../../features/project-directory/SessionProjectDirectory";
import TerminalDock from "../../features/terminal/TerminalDock";
import { useTerminalEnabled } from "../../features/terminal/useTerminalEnabled";
import { migrateTerminalGroup } from "../../features/terminal/terminalIdentity";
import {
  sessionFilesScopeKey,
  type FilesWorkspaceScope,
} from "../../features/files-workspace/filesWorkspaceScope";
import {
  filePathFromPreviewUrl,
  parseInternalFileLink,
  rootForFileReference,
} from "../../features/files-workspace/internalFileLinks";
import type {
  FilesDrawerEvent,
  FileTarget,
} from "../../features/files-workspace/types";
import { chatProjectDirectoryApi } from "../../api/modules/chatProjectDirectory";
import { projectDirectoryApi } from "../../api/modules/projectDirectory";
import {
  getPendingProjectDirectory,
  setPendingProjectDirectory,
} from "../../features/project-directory/pendingProjectDirectory";
import { notifyProjectDirectoryChanged } from "../../features/project-directory/projectDirectoryChangeEvent";
import {
  useFilesSurfaceStore,
  useSessionFilesDrawer,
} from "../../stores/filesSurfaceStore";
import {
  useSessionTerminalOpen,
  useTerminalSurfaceStore,
} from "../../stores/terminalSurfaceStore";
import { useCodingTabsStore } from "../../stores/codingTabsStore";
import { RichFileReferenceInputProvider } from "./RichFileReferenceInput";
import { LongTextPasteInput, LongTextPasteProvider } from "./LongTextPaste";
import type { ParsedFileReference } from "./fileReferenceFormatting";
import {
  captureMessageScrollAnchor,
  focusMessageScrollerOnClick,
  getMessageScroller,
  getUnscrollableHistoryTarget,
  isOldestLoadedMessageVisible,
  needsHistoryFill,
  preserveReverseMessageViewport,
  SCROLL_TO_LATEST_EVENT,
  scrollReverseMessageList,
} from "./messageScroll";
import { LONG_CHAT_USER_MESSAGE_ANCHORS } from "./longChatPerformance";
import { isApprovalInCurrentScope } from "./approvalScope";
import {
  buildSubmissionBizParams,
  getSubmissionSessionId,
} from "./submissionBizParams";

interface ApprovalMessageData {
  requestId: string;
  sessionId: string;
  rootSessionId?: string;
  agentId: string;
  ownerAgentId?: string;
  toolName: string;
  toolSource?: string;
  severity: string;
  findingsCount: number;
  findingsSummary: string;
  toolParams: Record<string, unknown>;
  createdAt: number;
  timeoutSeconds: number;
  // One-line rationale the agent emitted before requesting this tool call.
  reasoning?: string;
  // Approval-scope choice (console-only). When isGeneralized is true the
  // card offers Approve Pattern (similar) vs Approve Exact (exact).
  isGeneralized?: boolean;
  exactTarget?: string;
  similarTarget?: string;
  approvalBehavior?: PendingApproval["approval_behavior"];
  sourceType: string;
}

function resolveBackendChatId(chatId?: string | null): string | undefined {
  if (!chatId) return undefined;
  const identity = sessionApi.getSessionIdentity(chatId);
  if (!identity.sessionId) return undefined;
  if (identity.chatId) return identity.chatId;
  const resolved = sessionApi.getRealIdForSession(chatId);
  if (resolved) return resolved;
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(
    chatId,
  )
    ? chatId
    : undefined;
}

import WhisperSpeechButton, {
  WhisperSpeechButtonRef,
} from "./components/WhisperSpeechButton";

import {
  toDisplayUrl,
  copyText,
  extractCopyableText,
  extractTranscriptTurnId,
  buildModelError,
  normalizeContentUrls,
  extractUserMessageText,
  getActiveSenderTextarea,
  getSenderTextareaFromTarget,
  setTextareaValue,
  formatMessageTime,
  type CopyableResponse,
  type RuntimeLoadingBridgeApi,
} from "./utils";
import {
  CHAT_BASE_PATH,
  buildChatPath,
  getSessionIdFromPath,
} from "../../utils/sessionRoute";
import { useUploadLimitStore } from "../../stores/uploadLimitStore";
import ChatSenderTabsPanel from "./components/ChatSenderTabsPanel";
import ComposerAccessibilityLabels from "./components/ComposerAccessibilityLabels";
import ApprovalQueueOverlay from "./components/ApprovalQueueOverlay";
import {
  selectTasksForSession,
  useBackgroundTasksStore,
} from "../../stores/backgroundTasksStore";
import {
  hydrateBackgroundTasksForSession,
  stopBackgroundWatchersNotInSession,
} from "../../hooks/useBackgroundTaskWatcher";
import ApprovalLevelToggle from "./components/ApprovalLevelToggle";
import BackendApprovalToggle from "./components/BackendApprovalToggle";
import ComposerToolsMenu from "./components/ComposerToolsMenu";
import { useAgentRunningConfigApprovalLevel } from "../../hooks/useAgentRunningConfigApprovalLevel";
import {
  normalizeLevel,
  savedApprovalLevel,
  type ToolExecutionLevel,
} from "../../utils/approval";
import {
  useMessageQueueStore,
  getQueueKey,
  isDraftQueueKey,
  hasQueueItemContent,
  isComposerTextDraft,
  queueAttachments,
  isQueuePaused,
  recoverLegacyDraftQueue,
  type QueueItem,
  type QueueItemInput,
  type QueueAttachment,
  MAX_QUEUE_SIZE,
  findQueueItemSessionId,
  withSendLock,
  withQueueControlLock,
  trackQueueHandoff,
  syncQueueHandoff,
  holdOwnershipLock,
} from "../../stores/messageQueueStore";
import {
  requiresQwenPawModel,
  supportsAgentAttachments,
  useBackendCapabilities,
} from "../../utils/agentBackend";

type ComposerControlId = "loop" | "model" | "project-directory" | "approval";

const COMPOSER_ITEM_SELECTOR = "[data-composer-responsive-item]";

function flexChildrenWidth(element: HTMLElement | null): number {
  if (!element) return 0;
  const children = Array.from(element.children).filter(
    (child): child is HTMLElement =>
      child instanceof HTMLElement &&
      child.getBoundingClientRect().width > 0 &&
      getComputedStyle(child).display !== "none",
  );
  if (children.length === 0) return 0;
  const gap = Number.parseFloat(getComputedStyle(element).columnGap) || 0;
  return (
    children.reduce(
      (total, child) => total + child.getBoundingClientRect().width,
      0,
    ) +
    gap * (children.length - 1)
  );
}

function ComposerResponsiveItem({
  children,
  id,
}: {
  children: ReactNode;
  id: ComposerControlId;
}) {
  return (
    <span
      className={styles.composerResponsiveItem}
      data-composer-responsive-item={id}
    >
      {children}
    </span>
  );
}

/** Show the selected user input while the previous reply is stopping. */
function previewQueuedInput(
  messages: IAgentScopeRuntimeWebUIRef["messages"] | undefined,
  sessionId: string,
  item: QueueItem,
) {
  const inputId = item.clientMessageId ?? item.id;
  const card = buildPendingUserCard(queuedContent(item), inputId);
  messages?.setSessionMessages(sessionId, (current) =>
    current.some((bubble) => userReceipt(bubble) === inputId)
      ? current
      : [...current, card],
  );
  return {
    clear: () =>
      messages?.setSessionMessages(sessionId, (current) =>
        current.filter((bubble) => bubble !== card),
      ),
  };
}

/**
 * Read completed SDK uploads from the immutable beforeSubmit payload.
 * CoPaw still owns queue execution, but attachment identity must come from
 * the submission snapshot rather than from the textarea or DOM preview.
 */
function getSubmissionAttachments(
  data: IAgentScopeRuntimeWebUIInputData,
): Array<{ url: string; name?: string; type?: string; size?: number }> {
  const files = data.attachments ?? data.fileList ?? [];
  return files.flatMap((file) => {
    const response =
      file.response && typeof file.response === "object"
        ? (file.response as { url?: unknown; thumbUrl?: unknown })
        : undefined;
    const url =
      (typeof file.url === "string" && file.url) ||
      (typeof response?.url === "string" && response.url) ||
      (typeof file.thumbUrl === "string" && file.thumbUrl) ||
      (typeof response?.thumbUrl === "string" && response.thumbUrl) ||
      "";
    if (!url) return [];
    return [
      {
        url,
        name: file.name,
        type: file.type,
        size: file.size,
      },
    ];
  });
}

// ---------------------------------------------------------------------------

interface SessionInfo {
  session_id?: string;
  user_id?: string;
  channel?: string;
}

interface CommandSuggestion {
  command: string;
  value: string;
  description: string;
}

function payloadCompletesResponse(payload: unknown): boolean {
  if (!payload || typeof payload !== "object") return false;

  const record = payload as Record<string, unknown>;
  return record.object === "response" && record.status === "completed";
}

function payloadResetsContext(payload: Record<string, unknown>): boolean {
  const output = Array.isArray(payload.output) ? payload.output : [];
  return output.some((item) => {
    if (!item || typeof item !== "object") return false;
    const metadata = (item as Record<string, unknown>).metadata;
    return (
      metadata !== null &&
      typeof metadata === "object" &&
      (metadata as Record<string, unknown>).context_reset === true
    );
  });
}

function resetCurrentContextUsage(): void {
  const store = useTurnUsageStore.getState();
  const maxInputLength =
    store.snapshot?.context_usage?.max_input_length ??
    store.activeMaxInputLength ??
    131072;
  store.invalidateTurn();
  store.setSnapshot({
    usage: null,
    context_usage: {
      estimated_tokens: 0,
      max_input_length: maxInputLength,
      context_usage_ratio: 0,
    },
  });
}

function renderSuggestionLabel(command: string, description?: string) {
  return (
    <div
      className={`${styles.suggestionLabel} ${
        description ? "" : styles.suggestionLabelCompact
      }`}
    >
      <span className={styles.suggestionCommand}>{command}</span>
      {description ? (
        <span className={styles.suggestionDescription}>
          <InlineMarkdown markdown={description} />
        </span>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const ACTIVE_RUN_POLL_INTERVAL_MS = 5000;
const ACTIVE_RUN_SETTLE_MS = 1000;
const MAX_AUTO_RESUME_ATTEMPTS = 3;

function createActiveRunSync(key: string, visit: object | null) {
  return {
    key,
    visit,
    handoffRunId: null as string | null,
    runId: null as string | null,
    sawRunning: false,
    panelRevision: 0,
    resumeAttempted: false,
    awaitingHeaders: 0,
    executionRevision: 0,
    disconnected: undefined as
      | { writer: PendingHistoryWriter; revision: number; latest?: string }
      | undefined,
    recovery: { attempts: 0, notified: false },
    sawOffline: !navigator.onLine,
  };
}
// Carried by the SDK's in-memory submission snapshot, never sent on the wire.
const DIRECT_SUBMISSION = Symbol("directSubmission");
type DirectSubmission = {
  privateReplyId?: string;
  question?: string;
  switchVersion: number;
};
type DirectSubmissionContext = Record<string, unknown> & {
  [DIRECT_SUBMISSION]?: () => DirectSubmission | undefined;
};

function takeDirectSubmissionOnce(submission: DirectSubmission) {
  // The SDK clones context and reuses it for regenerate (a new submission).
  let pending: DirectSubmission | undefined = submission;
  return () => {
    const current = pending;
    pending = undefined;
    return current;
  };
}

// Stable fallback so an absent queue entry doesn't produce a fresh array
// reference on every render (which would invalidate the options memo).
const EMPTY_QUEUE: QueueItem[] = [];

// The running inbox accepts authored content. Commands, rich drafts and
// request transforms need the full request pipeline for their next turn.
function canSubmitHostInput(
  input: QueueItemInput | QueueItem,
  supportsConsoleInput: boolean,
) {
  return (
    supportsConsoleInput &&
    (!input.channel || input.channel === DEFAULT_CHANNEL) &&
    !input.text.startsWith("/") &&
    !input.images?.length &&
    !input.mentions?.length &&
    !input.quote &&
    // The expected Harness and permission go along as what the input was
    // written for: it runs as the chat is set when its turn comes.
    Object.keys(input.requestContext ?? {}).every((key) =>
      [
        "approval_level",
        "expected_session_backend",
        "expected_approval",
      ].includes(key),
    ) &&
    Object.keys(input.bizParams ?? {}).every((key) =>
      ["session_id", "user_id", "channel"].includes(key),
    ) &&
    !chatExtensions.getListSnapshot()[ChatList.requestPayloadTransforms].length
  );
}

function isSkillAvailableInConsole(skill: SkillSpec): boolean {
  if (!skill.enabled) return false;
  const channels = skill.channels?.length ? skill.channels : ["all"];
  return channels.includes("all") || channels.includes(DEFAULT_CHANNEL);
}

// ---------------------------------------------------------------------------
// Custom hooks
// ---------------------------------------------------------------------------

/** Handle IME composition events to prevent premature Enter key submission. */
function useIMEComposition(isChatActive: () => boolean) {
  const isComposingRef = useRef(false);

  useEffect(() => {
    const handleCompositionStart = () => {
      if (!isChatActive()) return;
      isComposingRef.current = true;
    };

    const handleCompositionEnd = () => {
      if (!isChatActive()) return;
      // Small delay for Safari on macOS, which fires keydown after
      // compositionend within the same event loop tick.  Keep this as
      // short as possible so fast typists who hit Space+Enter in quick
      // succession are not blocked.
      setTimeout(() => {
        isComposingRef.current = false;
      }, 50);
    };

    const suppressImeEnter = (e: KeyboardEvent) => {
      if (!isChatActive()) return;
      const target = e.target as HTMLElement;
      if (target?.tagName === "TEXTAREA" && e.key === "Enter" && !e.shiftKey) {
        // e.isComposing is the standard flag; isComposingRef covers the
        // post-compositionend grace period needed by Safari.
        if (isComposingRef.current || e.isComposing) {
          e.stopPropagation();
          e.stopImmediatePropagation();
          e.preventDefault();
          return false;
        }
      }
    };

    document.addEventListener("compositionstart", handleCompositionStart, true);
    document.addEventListener("compositionend", handleCompositionEnd, true);
    // Listen on both keydown (Safari) and keypress (legacy) in capture phase.
    document.addEventListener("keydown", suppressImeEnter, true);
    document.addEventListener("keypress", suppressImeEnter, true);

    return () => {
      document.removeEventListener(
        "compositionstart",
        handleCompositionStart,
        true,
      );
      document.removeEventListener(
        "compositionend",
        handleCompositionEnd,
        true,
      );
      document.removeEventListener("keydown", suppressImeEnter, true);
      document.removeEventListener("keypress", suppressImeEnter, true);
    };
  }, [isChatActive]);

  return isComposingRef;
}

function sortByOrder<T extends { item: { order?: number } }>(arr: T[]): T[] {
  return arr
    .slice()
    .sort((a, b) => (a.item.order ?? 100) - (b.item.order ?? 100));
}

/** Fetch and track multimodal capabilities for the active model. */
function useMultimodalCapabilities(
  refreshKey: number,
  locationPathname: string,
  _isChatActive: () => boolean,
  selectedAgent: string,
  usesQwenPawBackend: boolean,
  sessionId: string,
  chatId: string | null | undefined,
) {
  const [multimodalCaps, setMultimodalCaps] = useState<{
    supportsMultimodal: boolean;
    supportsImage: boolean;
    supportsVideo: boolean;
  }>({ supportsMultimodal: false, supportsImage: false, supportsVideo: false });

  const updateCapsIfChanged = useCallback(
    (next: {
      supportsMultimodal: boolean;
      supportsImage: boolean;
      supportsVideo: boolean;
    }) => {
      setMultimodalCaps((prev) =>
        prev.supportsMultimodal === next.supportsMultimodal &&
        prev.supportsImage === next.supportsImage &&
        prev.supportsVideo === next.supportsVideo
          ? prev
          : next,
      );
    },
    [],
  );

  const capsRevision = useRef(0);
  const fetchMultimodalCaps = useCallback(async () => {
    const revision = ++capsRevision.current;
    const noCaps = {
      supportsMultimodal: false,
      supportsImage: false,
      supportsVideo: false,
    };
    if (!usesQwenPawBackend) {
      updateCapsIfChanged(noCaps);
      return;
    }
    try {
      const activeModels = await loadSessionModel(selectedAgent, {
        sessionId,
        chatId,
      });
      if (revision !== capsRevision.current) return;
      const activeProviderId = activeModels?.active_llm?.provider_id;
      const activeModelId = activeModels?.active_llm?.model;
      if (!activeProviderId || !activeModelId) {
        updateCapsIfChanged(noCaps);
        return;
      }
      const model = await providerApi.previewModelInfo(
        activeProviderId,
        activeModelId,
      );
      if (revision !== capsRevision.current) return;
      updateCapsIfChanged({
        supportsMultimodal: Boolean(
          model?.supports_multimodal ||
            model?.supports_image ||
            model?.supports_video,
        ),
        supportsImage: model?.supports_image ?? false,
        supportsVideo: model?.supports_video ?? false,
      });
    } catch {
      if (revision === capsRevision.current) updateCapsIfChanged(noCaps);
    }
  }, [
    selectedAgent,
    sessionId,
    chatId,
    updateCapsIfChanged,
    usesQwenPawBackend,
  ]);

  // Fetch caps on mount and whenever refreshKey changes
  useEffect(() => {
    void fetchMultimodalCaps();
    return () => {
      capsRevision.current += 1;
    };
  }, [fetchMultimodalCaps, refreshKey]);

  // Re-sync caps only when navigating FROM a non-chat page back to chat.
  const prevChatPathRef = useRef(locationPathname);
  useEffect(() => {
    const prev = prevChatPathRef.current;
    prevChatPathRef.current = locationPathname;
    const wasOutsideChat = !prev.startsWith("/chat");
    const isNowInChat = locationPathname.startsWith("/chat");
    if (wasOutsideChat && isNowInChat) {
      fetchMultimodalCaps();
    }
  }, [locationPathname, fetchMultimodalCaps]);

  return { multimodalCaps, fetchMultimodalCaps };
}

function RuntimeLoadingBridge({
  bridgeRef,
  onLoadingChange,
  sessionAdapter,
  sessionId,
  agentTransition,
}: {
  bridgeRef: { current: RuntimeLoadingBridgeApi | null };
  onLoadingChange?: (loading: boolean | string) => void;
  sessionAdapter: ReturnType<typeof createSdkSessionAdapter>;
  sessionId?: string;
  agentTransition: boolean;
}) {
  // Observe readiness inside the SDK subtree. Replacing options when a load
  // settles can restart SDK loading before it commits the received history.
  useSyncExternalStore(sessionAdapter.subscribe, sessionAdapter.getSnapshot);
  const disabled = agentTransition || !sessionAdapter.isReady(sessionId);
  const { i18n } = useTranslation();
  const setSdkLocale = useChatAnywhereI18n((value) => value.setLocale);
  useEffect(() => {
    setSdkLocale?.(i18n.language.startsWith("zh") ? "cn" : "en");
  }, [i18n.language, setSdkLocale]);
  const setDisabled = useChatAnywhereInput((value) => value.setDisabled);
  const setSessionDisabled = useChatAnywhereInput(
    (value) => value.setSessionDisabled,
  );
  const { currentSessionId } = useChatAnywhereSessionsState();
  useEffect(() => {
    // Route readiness belongs to the target Chat, not the SDK's previous
    // active session while its controlled selection is still catching up.
    if (sessionId) setSessionDisabled?.(sessionId, disabled);
    else if (!currentSessionId) setDisabled?.(disabled);
  }, [sessionId, currentSessionId, disabled, setDisabled, setSessionDisabled]);
  const { loading, setLoading, getLoading, setSessionLoading } =
    useChatAnywhereInput(
      (value) =>
        ({
          loading: value.loading,
          setLoading: value.setLoading,
          getLoading: value.getLoading,
          setSessionLoading: value.setSessionLoading,
        }) as { loading: boolean | string } & RuntimeLoadingBridgeApi,
    );

  useEffect(() => {
    if (!setLoading || !getLoading) {
      bridgeRef.current = null;
      return;
    }

    bridgeRef.current = {
      setLoading,
      getLoading,
      setSessionLoading,
    };

    return () => {
      if (bridgeRef.current?.setLoading === setLoading) {
        bridgeRef.current = null;
      }
    };
  }, [getLoading, setLoading, setSessionLoading, bridgeRef]);

  useEffect(() => {
    onLoadingChange?.(loading ?? false);
  }, [loading, onLoadingChange]);

  return null;
}

const timestampStyle: React.CSSProperties = {
  fontSize: 12,
  color: "var(--app-text-quaternary)",
  whiteSpace: "nowrap",
};

/**
 * Temporary local session ids (created before the first message is sent) are
 * not real backend sessions and must never be used for URL restore, session
 * preference, or persistence.
 */
const isLocalTimestampId = (id: string | null | undefined): boolean =>
  !!id && /^\d+-[a-z0-9]+$/.test(id);

export default function ChatPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const { isDark, previewTheme = {} } = useTheme();
  const { selectedAgent, agents } = useAgentStore();
  // useLocation().pathname is already basename-relative. React Router
  // strips the basename before exposing it (Desktop `/console/chat/<id>`
  // is `/chat/<id>` here). Do not strip again: a basename of `/chat`
  // would erase the session id. Raw window.location stays in hostSdk.
  const routeChatId = useMemo(
    () => getSessionIdFromPath(location.pathname),
    [location.pathname],
  );
  const approvalRequestId = useMemo(
    () => new URLSearchParams(location.search).get("approval"),
    [location.search],
  );
  const routeAgentId = useMemo(
    () => new URLSearchParams(location.search).get("agent")?.trim(),
    [location.search],
  );
  const resolvedRouteSession = useSessionListStore(
    (state) => state.resolvedRouteSession,
  );
  const sessionList = useSessionListStore((state) => state.sessions);
  const prefillText = useMemo(
    () =>
      findSessionPrefillText(sessionList, routeChatId, resolvedRouteSession),
    [routeChatId, resolvedRouteSession, sessionList],
  );
  const prevSelectedAgentRef = useRef(selectedAgent);
  const [agentTransitionTarget, setAgentTransitionTarget] = useState<{
    agentId: string;
    chatId?: string;
  } | null>(null);
  const isAgentTransition =
    prevSelectedAgentRef.current !== selectedAgent ||
    agentTransitionTarget !== null;
  const routeResolution = useChatRouteResolution(
    isAgentTransition ? undefined : routeChatId,
    selectedAgent,
    routeAgentId || selectedAgent,
  );
  const { agentSwitchTarget, retry: retryRouteResolution } = routeResolution;
  const isSessionTransition = isAgentTransition || routeResolution.blocked;

  useEffect(() => {
    const error = routeResolution.error;
    if (
      !approvalRequestId ||
      !(error instanceof ApiError) ||
      ![404, 409].includes(error.status)
    ) {
      return;
    }
    navigate("/inbox?tab=approvals", { replace: true });
  }, [approvalRequestId, navigate, routeResolution.error]);

  const isAgentTransitionRef = useRef(isAgentTransition);
  isAgentTransitionRef.current = isAgentTransition;
  // All host consumers, including Files and loop hooks, must wait for the
  // target Agent's route. The raw URL still belongs to the previous Agent.
  const isSessionTransitionRef = useRef(isSessionTransition);
  isSessionTransitionRef.current = isSessionTransition;
  const chatId =
    isSessionTransition || routeChatId === "new" ? undefined : routeChatId;
  // The explicit /chat route is a fresh draft, even if history remembers an
  // older active Chat. Storage identity must follow the same route as the SDK.
  const queueSessionId = chatId ?? "new";
  const runCancellation = useRef(new ChatRunCancellation());
  const queueKey = getQueueKey(selectedAgent, queueSessionId);
  const transformHistorySessionRef =
    useRef<
      (
        id: string,
        session: IAgentScopeRuntimeWebUISession,
        disconnectedWriter?: PendingHistoryWriter,
        directory?: boolean,
      ) => IAgentScopeRuntimeWebUISession
    >();
  const activeRunSyncRef = useRef(createActiveRunSync("", null));
  const syncForVisit = useCallback((key: string) => {
    const state = activeRunSyncRef.current;
    if (state.key !== key || state.visit !== queueVisitRef.current)
      activeRunSyncRef.current = createActiveRunSync(
        key,
        queueVisitRef.current,
      );
    return activeRunSyncRef.current;
  }, []);
  const sdkSessionAdapter = useMemo(
    () =>
      createSdkSessionAdapter(
        sessionApi.bindToOwner(),
        (id, session) => {
          // SDK 1.2 only clears hydrated idle state when its own queue is enabled.
          // CoPaw owns the queue: clear the loaded Chat's cached connection state
          // before readiness wakes its sender. Never clear another Chat's stream.
          if (session.runId && id === queueSessionIdRef.current) {
            const state = syncForVisit(`${selectedAgent}:${id}`);
            state.runId = session.runId;
          }
          if (!session.generating) {
            runtimeLoadingBridgeRef.current?.setSessionLoading?.(id, false);
          }
        },
        (id, session) =>
          session
            ? transformHistorySessionRef.current?.(id, session) ?? session
            : session,
      ),
    [selectedAgent, syncForVisit],
  );
  const sdkSessionApi = sdkSessionAdapter.api;
  const {
    enabled: terminalEnabled,
    reason: terminalDisabledReason,
    confirmed: terminalCapabilityConfirmed,
  } = useTerminalEnabled();
  const backendChatId = resolveBackendChatId(chatId);

  const decisionScope = `${selectedAgent}:${queueSessionId}:${
    backendChatId ?? ""
  }`;
  const [decisionAvailability, setDecisionAvailability] = useState<{
    scope: string;
    configured: boolean | undefined;
  }>();
  const decisionModelConfigured =
    decisionAvailability?.scope === decisionScope
      ? decisionAvailability.configured
      : undefined;
  const handleDecisionConfiguredChange = useCallback(
    (configured: boolean | undefined) => {
      setDecisionAvailability({ scope: decisionScope, configured });
    },
    [decisionScope],
  );
  useEffect(() => {
    sessionApi.setVisibleSession(
      queueSessionId === "new" ? null : queueSessionId,
    );
    if (backendChatId)
      void sessionApi.getSession(queueSessionId).catch(() => undefined);
  }, [selectedAgent, queueSessionId, backendChatId]);

  const pendingProjectDir = backendChatId
    ? undefined
    : getPendingProjectDirectory(selectedAgent, queueSessionId) ?? undefined;
  const sessionScope = useMemo<
    Extract<FilesWorkspaceScope, { kind: "session" }>
  >(
    () => ({
      kind: "session",
      agentId: selectedAgent,
      sessionId: queueSessionId,
      chatId: backendChatId,
      projectDirOverride: pendingProjectDir,
    }),
    [backendChatId, pendingProjectDir, queueSessionId, selectedAgent, queueKey],
  );
  const currentSessionFilesScopeKey = sessionFilesScopeKey(
    selectedAgent,
    queueSessionId,
  );
  const terminalOpen = useSessionTerminalOpen(currentSessionFilesScopeKey);
  const setTerminalOpen = useCallback(
    (open: boolean) =>
      useTerminalSurfaceStore
        .getState()
        .setSessionOpen(currentSessionFilesScopeKey, open),
    [currentSessionFilesScopeKey],
  );
  const toggleTerminal = useCallback(
    () =>
      useTerminalSurfaceStore
        .getState()
        .toggleSession(currentSessionFilesScopeKey),
    [currentSessionFilesScopeKey],
  );
  useEffect(() => {
    if (terminalCapabilityConfirmed && !terminalEnabled) {
      setTerminalOpen(false);
    }
  }, [terminalCapabilityConfirmed, terminalEnabled, setTerminalOpen]);
  const filesDrawerState = useSessionFilesDrawer(currentSessionFilesScopeKey);
  const dispatchFilesDrawer = useCallback(
    (event: FilesDrawerEvent) => {
      useFilesSurfaceStore
        .getState()
        .dispatchSession(currentSessionFilesScopeKey, event);
    },
    [currentSessionFilesScopeKey],
  );
  const filesWorkspaceOpen = filesDrawerState.kind === "workspace";
  const toggleFilesWorkspace = useCallback(() => {
    const current = useFilesSurfaceStore.getState().sessionDrawers[
      currentSessionFilesScopeKey
    ] ?? { kind: "closed" as const };
    if (current.kind === "workspace") {
      dispatchFilesDrawer({ type: "CLOSE" });
      return;
    }
    if (current.kind === "preview") {
      dispatchFilesDrawer({ type: "EXPAND_WORKSPACE" });
      return;
    }
    dispatchFilesDrawer({
      type: "OPEN_WORKSPACE",
      trigger: null,
    });
  }, [currentSessionFilesScopeKey, dispatchFilesDrawer]);
  const loopAvailableModes = useLoopStore((state) => state.availableModes);

  useEffect(() => {
    const openPreview = (event: Event) => {
      const customEvent = event as CustomEvent<{
        target: FileTarget;
        trigger?: HTMLElement | null;
      }>;
      dispatchFilesDrawer({
        type: "OPEN_PREVIEW",
        target: customEvent.detail.target,
        trigger: customEvent.detail.trigger ?? null,
      });
    };
    window.addEventListener("qwenpaw:open-file-preview", openPreview);
    return () =>
      window.removeEventListener("qwenpaw:open-file-preview", openPreview);
  }, [dispatchFilesDrawer]);

  const handleInternalFileLink = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      const element = event.target;
      if (!(element instanceof Element)) return;
      const anchor = element.closest<HTMLAnchorElement>("a[href]");
      if (!anchor) return;
      const target = parseInternalFileLink(anchor.getAttribute("href") ?? "");
      if (!target) return;
      event.preventDefault();
      event.stopPropagation();
      dispatchFilesDrawer({
        type: "OPEN_PREVIEW",
        target,
        trigger: anchor,
      });
    },
    [dispatchFilesDrawer],
  );

  const [isWideMode, setIsWideMode] = useState(getChatWideModePreference);

  useEffect(() => {
    const syncWideMode = () => {
      setIsWideMode(getChatWideModePreference());
    };

    window.addEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, syncWideMode);
    return () => {
      window.removeEventListener(CHAT_WIDE_MODE_CHANGE_EVENT, syncWideMode);
    };
  }, []);

  const [showModelPrompt, setShowModelPrompt] = useState(false);
  const [rateLimitAlternatives, setRateLimitAlternatives] = useState<
    Array<{
      provider_id: string;
      provider_name: string;
      model_id: string;
      model_name: string;
    }>
  >([]);
  const selectedAgentInfo = agents.find((agent) => agent.id === selectedAgent);
  const [chatLoading, setChatLoading] = useState<boolean | string>(false);
  const agentDefault = selectedAgentInfo?.backend ?? "qwenpaw";
  const {
    view: backendView,
    update: updateBackend,
    busy: backendWriting,
    ready: backendReady,
    draft: backendDraft,
    refreshSelection,
  } = useSessionBackend(
    selectedAgent,
    queueSessionId,
    backendChatId,
    Boolean(chatLoading),
    agentDefault,
  );
  // Until its first message has saved the Harness, the server answers for the
  // chat from the Agent's default. What concerns the Harness is asked without
  // the chat until then, as it is for a new one.
  const harnessChatId = backendDraft ? undefined : backendChatId;
  const selectedAgentBackend =
    backendView.effective_harness ?? backendView.backend_id ?? agentDefault;
  const backendCatalog = useHarnessCatalog();
  const backendRow = backendCatalog.find(
    (row) => row.id === selectedAgentBackend,
  );
  const harnessName =
    (isSessionTransition ? undefined : backendRow?.label) ??
    selectedAgentBackend;
  const backendCapabilities = useBackendCapabilities({
    backend: selectedAgentBackend,
    backend_capabilities:
      selectedAgentBackend === agentDefault
        ? selectedAgentInfo?.backend_capabilities
        : undefined,
  });
  // A chat of another channel keeps the controls it always had: the server
  // saves no Harness, model or permission for it.
  const sessionControls = backendView.session_controls !== false;
  const useSessionControls =
    sessionControls && backendRow?.capabilities.session_handoff === true;
  const savePreferences = useMemoizedFn((settings: HarnessPreferences) =>
    updateBackend({
      backend_id: selectedAgentBackend,
      settings,
      preferences_only: true,
    }),
  );
  const usesQwenPawBackend = requiresQwenPawModel(selectedAgentBackend);
  const sessionIdentity = sessionApi.getSessionIdentity(chatId);
  // A chat that still has only its draft sends its first message as a full
  // request, which saves the choice.
  const supportsConsoleInput =
    usesQwenPawBackend &&
    !backendDraft &&
    sessionIdentity.channel === DEFAULT_CHANNEL;
  // What the host still holds for a chat stays in view after the chat moved
  // to another Harness: it runs as the chat is set when its turn comes.
  const restoresHostQueue =
    (usesQwenPawBackend || (backendReady && sessionControls)) &&
    !backendDraft &&
    sessionIdentity.channel === DEFAULT_CHANNEL;
  // An Advisor conversation runs two models, so its pill shows the pair.
  const advisorConversation = useIsAdvisorConversation();
  useAdvisorDecisionAvailability({
    active: usesQwenPawBackend && advisorConversation && !isSessionTransition,
    agentId: selectedAgent,
    sessionId: queueSessionId,
    chatId: backendChatId,
    onChange: handleDecisionConfiguredChange,
  });
  const approvalDefault =
    selectedAgentInfo?.backend_approval_defaults?.[selectedAgentBackend];
  const serverApproval = displayedApproval(
    backendView,
    selectedAgentBackend,
    backendCapabilities?.approval_presets ?? [],
    approvalDefault,
  );
  // Read again at each send: the older choice lives in browser storage.
  const approvalHold = useMemoizedFn(() => {
    if (!sessionControls) return undefined;
    // Whether the chat keeps its own permission. With no catalog row, a
    // permission from the server or from the Agent's defaults says that it
    // does. Until one of them answers this is not known, and a send waits.
    const kept = backendRow
      ? useSessionControls
      : serverApproval
      ? true
      : usesQwenPawBackend
      ? false
      : undefined;
    const older =
      kept !== false &&
      needsApprovalChoice(
        backendView,
        selectedAgent,
        queueSessionId,
        selectedAgentBackend,
      );
    if (!older) return undefined;
    return kept ? "choose" : "wait";
  });
  const approvalChoiceNeeded = approvalHold() === "choose";
  const effectiveApproval = approvalChoiceNeeded
    ? "unavailable"
    : serverApproval;
  const supportsAttachments = supportsAgentAttachments(
    selectedAgentBackend,
    backendCapabilities,
  );
  const { toolRenderConfig, loading: pluginsLoading } = usePlugins();
  const extScalar = useChatScalarSnapshot();
  const extLists = useChatListSnapshot();
  const [refreshKey, setRefreshKey] = useState(0);
  const retrySession = useCallback(() => {
    retryRouteResolution();
    setRefreshKey((version) => version + 1);
  }, [retryRouteResolution]);
  const chatRef = useRef<IAgentScopeRuntimeWebUIRef>(null);
  const applyRefreshedHistory = useCallback(
    (
      sessionId: string,
      session: IAgentScopeRuntimeWebUISession,
      disconnectedWriter?: PendingHistoryWriter,
      regeneration?: { owner?: LiveTurnOwner },
    ) => {
      const sdk = chatRef.current?.messages;
      if (!sdk) return;
      const previous = sdk.getSessionMessages(sessionId);
      const preparing = Boolean(
        runtimeLoadingBridgeRef.current?.getLoading?.(),
      );
      if (preparing) captureResumedTurn(previous, queueVisitRef.current);
      // The SDK allocates its request and response before invoking fetch.
      // Keep that short preparation window intact until capture is possible.
      if (hasUncapturedLiveTurn(previous, preparing)) return;
      if (regeneration) {
        if (regeneration.owner)
          releaseRegeneration(previous, regeneration.owner);
        const scroll = document.querySelector<HTMLElement>(
          '[data-history-message-window="true"]',
        );
        // Regeneration replaces a turn ID. The normal history window only
        // patches matching rows. Follow the verified snapshot directly unless
        // the reader has navigated away from the latest answer.
        if (
          !sessionApi.isBrowsingHistory(sessionId) &&
          !historyMessageWindow.getSnapshot()?.canLoadNewer &&
          !historyMessageWindow.getSnapshot()?.loading &&
          (!scroll || distanceFromBottom(scroll) <= BOTTOM_THRESHOLD_PX)
        ) {
          historyMessageWindow.end(sessionId);
          latestViewRef.current = true;
          historyLoadAbortRef.current?.abort();
        }
      }

      const sync = activeRunSyncRef.current;
      const last = session.messages[session.messages.length - 1];
      sync.disconnected = disconnectedWriter?.receipt
        ? {
            writer: disconnectedWriter,
            revision: sync.executionRevision,
            latest: last && responseTurnId(last),
          }
        : undefined;
      const history =
        transformHistorySessionRef.current?.(
          sessionId,
          session,
          disconnectedWriter,
        )?.messages ??
        reconcileHistorySnapshot(
          previous,
          session.messages,
          true,
          disconnectedWriter,
        );
      sdk.setSessionMessages(sessionId, history);
      return history;
    },
    [],
  );
  const runtimeLoadingBridgeRef = useRef<RuntimeLoadingBridgeApi | null>(null);
  const pendingFallbackEventsRef = useRef<ModelFallbackEvent[]>([]);
  const pendingFallbackEventKeysRef = useRef<Set<string>>(new Set());
  const pendingMediaOmittedRef = useRef<MediaOmittedNotice | null>(null);
  // Use sessionApi.lastActiveChatId when available to avoid "new" collision
  const queueSessionIdRef = useRef(queueSessionId);
  queueSessionIdRef.current = queueSessionId;
  const queueKeyRef = useRef(queueKey);
  queueKeyRef.current = queueKey;
  // A -> new -> A is a new visit even when its queue key is identical. Late
  // async completions from the first visit must not replace the new timer.
  const queueVisit = useMemo(
    () => ({
      expansion: createExpansionState(),
      submissions: new Set<string>(),
      withdrawals: new Map<string, "waiting" | "withdrawn" | "unavailable">(),
    }),
    [queueKey, selectedAgent],
  );
  const privateReplyRef = useRef<{
    visit: typeof queueVisit;
    channel: string;
    id: string;
  } | null>(null);
  const replyChannel =
    sessionIdentity.channel !== DEFAULT_CHANNEL
      ? sessionIdentity.channel
      : undefined;
  const queueVisitRef = useRef(queueVisit);
  queueVisitRef.current = queueVisit;
  const queueExecutionScopeRef = useRef(new AbortController());
  useEffect(() => {
    const controller = new AbortController();
    queueExecutionScopeRef.current = controller;
    return () => controller.abort();
  }, [queueSessionId, selectedAgent, queueKey]);
  const messageQueue =
    useMessageQueueStore((s) => s.queues[queueKey]) ?? EMPTY_QUEUE;
  const messageQueueRef = useRef(messageQueue);
  messageQueueRef.current = messageQueue;
  const autoSendTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const queueRunState = useMessageQueueStore((s) => s.runStates[queueKey]);
  const handoffPending = useMessageQueueStore((s) => s.handoffs.has(queueKey));
  // A preselection belongs to this visit only. Keep the live request, its
  // approvals and all model controls bound to the current Harness.
  const [preselection, setPreselection] = useState<{
    visit: typeof queueVisit;
    source: string;
    target: string;
    choice?: HarnessChoice;
  }>();
  const nextHarness =
    preselection?.visit === queueVisit ? preselection : undefined;
  const turnRunning = Boolean(chatLoading) || queueRunState === "running";
  const backendSaving = backendWriting || Boolean(nextHarness && !turnRunning);
  // Why nothing can be sent before the chat's Harness and permission are
  // known. What a preselection means is up to each way of sending.
  const selectionHold = useCallback(() => {
    const hold = !backendReady || backendSaving ? "wait" : approvalHold();
    return (
      hold &&
      t(
        hold === "choose"
          ? "harnessSettings.choosePermission"
          : "agent.backend.waitForSelection",
      )
    );
  }, [backendReady, backendSaving, approvalHold, t]);

  const sessionApprovalLevelRef = useRef<ToolExecutionLevel | null>(null);
  const [panelApprovalLevel, setPanelApprovalLevel] =
    useState<ToolExecutionLevel | null>(null);
  const backendControlsRef = useRef<Record<string, unknown>>({});
  const runningConfigApprovalLevel = useAgentRunningConfigApprovalLevel();
  const captureRequestContext = useCallback(
    (context?: Record<string, unknown>) => ({
      ...context,
      expected_session_backend: selectedAgentBackend,
      // Expected only where the chat keeps the permission. A Harness without
      // handoff is sent its controls with each message instead.
      ...(sessionControls &&
        (usesQwenPawBackend ||
          ((!backendRow || useSessionControls) && effectiveApproval) ||
          approvalHold()) && {
          expected_approval: approvalHold()
            ? "unavailable"
            : effectiveApproval ?? "inherited",
        }),
      ...(usesQwenPawBackend
        ? {
            approval_level:
              sessionApprovalLevelRef.current ?? runningConfigApprovalLevel,
          }
        : !useSessionControls &&
          Object.keys(backendControlsRef.current).length > 0
        ? { backend_controls: { ...backendControlsRef.current } }
        : {}),
    }),
    [
      sessionControls,
      backendRow,
      usesQwenPawBackend,
      useSessionControls,
      selectedAgentBackend,
      effectiveApproval,
      approvalHold,
      runningConfigApprovalLevel,
    ],
  );

  // Build SDK fileList from QueueItem.attachments
  // SDK reads file.response.url for image_url / file_url (see AgentScopeRuntimeRequestBuilder)
  const buildFileList = useCallback((attachments?: QueueAttachment[]) => {
    if (!attachments?.length) return undefined;
    return attachments.map((a) => ({
      uid: a.url,
      name: a.name ?? "file",
      url: a.url,
      thumbUrl: a.type?.startsWith("image/") ? a.url : undefined,
      status: "done" as const,
      response: { url: a.url },
      size: a.size,
      type: a.type,
    }));
  }, []);

  const [historyViewActive, setHistoryViewActive] = useState(false);
  const latestViewRef = useRef(false);
  const bottomFollowRef = useRef<BottomFollowController>();
  // The SDK can move a followed list off the bottom while it inserts a reply.
  // Only a list that is no longer followed shows where the reader went.
  const hasReaderLeftLatest = useCallback(
    (target: HTMLElement) =>
      distanceFromBottom(target) > BOTTOM_THRESHOLD_PX &&
      !bottomFollowRef.current?.isFollowing(target),
    [],
  );
  // Whether the page being loaded only fills a short window.
  const historyFillRef = useRef(false);
  const pendingLatestScrollRef = useRef<string>();
  const restoreLatestHistory = useCallback((scrollToBottom = false): void => {
    const visibleSessionId = chatIdRef.current;
    if (!visibleSessionId) return;
    if (scrollToBottom) latestViewRef.current = true;
    if (!historyMessageWindow.getSnapshot()) {
      // SDK reading is already preserved by its viewport controller. Keep
      // terminal snapshots in this outlet without changing its scroll intent.
      latestViewRef.current = true;
      return;
    }
    const historyScroll = document.querySelector<HTMLElement>(
      '[data-history-message-window="true"]',
    );
    if (
      !scrollToBottom &&
      (!historyScroll ||
        distanceFromBottom(historyScroll) > BOTTOM_THRESHOLD_PX ||
        // A window that fills itself says nothing about the reader.
        (historyMessageWindow.getSnapshot()?.loading &&
          !historyFillRef.current) ||
        (historyMessageWindow.getSnapshot()?.canLoadNewer ??
          sessionApi.isBrowsingHistory(visibleSessionId)))
    ) {
      // A queued/new run must not replace the history the reader is viewing.
      historyMessageWindow.setReturnToLatest(visibleSessionId, () =>
        restoreLatestHistory(true),
      );
      return;
    }
    latestViewRef.current = true;
    const root = chatMessagesAreaRef.current;
    const scroller = root && getMessageScroller(root);
    if (scroller?.className.includes("bubble-list-order-desc")) {
      // Both explicit return and an already-following send enter latest.
      // Release the old SDK anchor before replacing its children.
      scroller.dispatchEvent(new Event(SCROLL_TO_LATEST_EVENT));
      scroller.scrollTop = 0;
    }
    const latest = sessionApi.showLatestHistory(visibleSessionId);
    const previous =
      chatRef.current?.messages.getSessionMessages(visibleSessionId) ?? [];

    pendingLatestScrollRef.current = visibleSessionId;
    historyLoadAbortRef.current?.abort();
    // The portal and the SDK CSS visibility must change in the same commit.
    flushSync(() => {
      setHistoryViewActive(false);
      historyMessageWindow.end(visibleSessionId);
      chatRef.current?.messages.setSessionMessages(
        visibleSessionId,
        reconcileHistorySnapshot(previous, latest ?? [], false),
      );
    });
  }, []);

  /**
   * Execute one CoPaw-owned queue item through the SDK Run pipeline.
   * CoPaw keeps ordering/persistence/Web Locks; the SDK owns message creation,
   * request acceptance, SSE parsing and the mounted component lifecycle.
   */
  const executeQueuedItem = useCallback(
    async (
      item: QueueItem,
      explicitSend = false,
      beforeDispatch?: () => void,
    ): Promise<boolean> => {
      const signal = queueExecutionScopeRef.current.signal;
      const canSend = () =>
        !signal.aborted &&
        isChatActiveRef.current &&
        (explicitSend ||
          (ownsQueueRef.current &&
            !runCancellation.current.isStopping(
              `${selectedAgent}:${queueSessionId}`,
            ))) &&
        queueKeyRef.current === queueKey &&
        sdkSessionAdapter.isReady(chatIdRef.current) &&
        (item.agentId || selectedAgent) === selectedAgent;
      if (!canSend()) return false;
      const locateQueue = () =>
        findQueueItemSessionId(
          useMessageQueueStore.getState().queues,
          item.id,
          queueKey,
        );
      const initialQueueId = locateQueue();
      const execution = chatRef.current?.execution;
      if (!initialQueueId || !execution) return false;

      const agentId = item.agentId || selectedAgent;
      const runtimeSessionId =
        item.backendSessionId ||
        (queueSessionId !== "new"
          ? sessionApi.getBackendSessionId(queueSessionId)
          : undefined);
      const userId = item.userId || DEFAULT_USER_ID;
      const channel = item.channel || DEFAULT_CHANNEL;

      try {
        // SDK loading is local connection state. Stop/disconnect can clear it
        // while the backend is still producing the previous turn.
        if (
          queueSessionId !== "new" &&
          !sessionApi.isUnresolvedLocalSession(queueSessionId)
        ) {
          const idle = await waitForChatIdle(
            sessionApi.getRealIdForSession(queueSessionId) || queueSessionId,
            signal,
            agentId,
            queueKey,
          );
          if (!idle) return false;
          // A retry may already have a durable receipt. Reconcile the visible
          // history as well as the queue before creating another SDK request
          // card.
          if (canSend() && (item.retryCount > 0 || !locateQueue())) {
            const recovered = await sessionApi.refreshSession(
              queueSessionId,
              signal,
            );
            if (!canSend() || !recovered || recovered.generating) return false;
            applyRefreshedHistory(queueSessionId, recovered);
            if (!locateQueue()) return true;
          }
        }
        const store = useMessageQueueStore.getState();
        const freshQueueId = locateQueue();
        if (!canSend() || !freshQueueId) return false;
        const sending = store.claimLocalInput(
          freshQueueId,
          item.id,
          explicitSend,
        );
        if (!sending) return false;
        item = sending;
        restoreLatestHistory();
        beforeDispatch?.();
        const accepted = await awaitQueueAcceptance(
          execution.execute(
            {
              query: beginLoopModeSubmission(queuedQuery(item)),
              fileList: buildFileList(queueAttachments(item)),
              mentions: item.mentions,
              quote: item.quote,
              session_id: runtimeSessionId,
              user_id: userId,
              channel,
              agent_id: agentId,
              biz_params: queuedBizParams(item),
              context: buildChatSubmissionContext(
                {
                  ...item.requestContext,
                  [DIRECT_SUBMISSION]: takeDirectSubmissionOnce({
                    switchVersion: useSessionSwitchStore.getState().version,
                    privateReplyId: item.privateReplyId,
                    question: item.text,
                  }),
                },
                { sessionId: runtimeSessionId, userId, channel },
                agentId,
              ),
            },
            {
              source: "host-queue",
              clientRequestId: item.clientMessageId ?? item.id,
              sessionId: queueSessionId === "new" ? undefined : queueSessionId,
            },
          ),
          signal,
        );

        const currentQueueId = locateQueue();
        if (accepted.accepted) {
          if (currentQueueId) {
            useMessageQueueStore.getState().remove(currentQueueId, item.id);
          }
          return true;
        }

        if (currentQueueId) {
          useMessageQueueStore
            .getState()
            .setItemStatus(
              currentQueueId,
              item.id,
              "failed",
              accepted.error instanceof Error
                ? accepted.error.message
                : i18n.t("chat.queue.sendFailed"),
            );
        }
      } catch (error) {
        // The old SDK Run may stay disconnected indefinitely after switching
        // Agents. Release its Web Lock now; the next owner reconciles the
        // persisted sending marker against backend receipts before retrying.
        if (signal.aborted) return false;
        const currentQueueId = locateQueue();
        if (currentQueueId) {
          useMessageQueueStore
            .getState()
            .setItemStatus(
              currentQueueId,
              item.id,
              "failed",
              error instanceof Error
                ? error.message
                : i18n.t("chat.queue.sendFailed"),
            );
        }
      }
      return false;
    },
    [
      applyRefreshedHistory,
      buildFileList,
      i18n,
      queueSessionId,
      restoreLatestHistory,
      selectedAgent,
      queueKey,
      sdkSessionAdapter,
    ],
  );

  // One tab drains the shared queue. Each tab handles its own explicit sends.
  const [ownsQueue, setOwnsQueue] = useState(false);
  const pendingHandoffRefreshRef = useRef<string | null>(null);
  const ownsQueueRef = useRef(false);
  ownsQueueRef.current = ownsQueue;
  useEffect(() => {
    setOwnsQueue(false);
    void syncQueueHandoff(queueKey);
    const ctrl = new AbortController();
    let requested = false;
    const acquireWhenReady = () => {
      // A URL may still refer to a different Agent's Chat, especially after
      // a switch/reload. An unloaded or rejected session cannot own its queue.
      if (
        requested ||
        ctrl.signal.aborted ||
        isSessionTransition ||
        !sdkSessionAdapter.isReady(chatId)
      )
        return;
      requested = true;
      void recoverLegacyDraftQueue(queueKey, ctrl.signal)
        .catch((error) => {
          if (!ctrl.signal.aborted)
            console.error("Unable to recover legacy chat queue", error);
        })
        .then(() => {
          if (ctrl.signal.aborted) return;
          return holdOwnershipLock(
            queueKey,
            (tookOver) => {
              if (tookOver) pendingHandoffRefreshRef.current = queueKey;
              setOwnsQueue(true);
            },
            ctrl.signal,
          );
        })
        .catch((error) => {
          if (!ctrl.signal.aborted)
            console.error("Unable to acquire chat queue ownership", error);
        });
    };
    const unsubscribe = sdkSessionAdapter.subscribe(acquireWhenReady);
    acquireWhenReady();
    return () => {
      ctrl.abort();
      unsubscribe();
    };
  }, [chatId, queueKey, sdkSessionAdapter, isSessionTransition]);

  const syncLoopModeStatus = useCallback(() => {
    if (isSessionTransition) return Promise.resolve();
    const sessionReference =
      chatId ?? (queueSessionId !== "new" ? queueSessionId : undefined);
    const verifiedChatId = resolveBackendChatId(sessionReference);
    const backendSessionId = verifiedChatId
      ? sessionApi.getSessionIdentity(sessionReference).sessionId
      : "";
    return fetchActiveLoopMode({
      chatId: verifiedChatId,
      sessionId: backendSessionId,
    });
  }, [queueSessionId, chatId, isSessionTransition]);

  useEffect(() => {
    const controller = new AbortController();
    useLoopStore.getState().resetSessionMode();
    void fetchAvailableLoopModes(controller.signal);
    const verifiedChatId = resolveBackendChatId(chatId);
    if (verifiedChatId && !isSessionTransition) {
      void fetchActiveLoopMode({
        chatId: verifiedChatId,
        sessionId: sessionApi.getSessionIdentity(chatId).sessionId,
        signal: controller.signal,
      });
    }
    return () => controller.abort();
  }, [chatId, isSessionTransition, selectedAgent]);

  const hasQueueItems = messageQueue.length > 0;

  // Backend session id for the background-task panel (list API + store filter).
  const [bgBackendSessionId, setBgBackendSessionId] = useState("");
  // Count only this session's bg tasks so other sessions don't force empty
  // sender chrome / layout padding.
  const bgTaskCount = useBackgroundTasksStore(
    (s) => selectTasksForSession(s.tasks, bgBackendSessionId).length,
  );

  // On session load / switch: prune other sessions' watchers, then rehydrate
  // still-offloaded tools from GET /tool-calls/{session_id}.
  useEffect(() => {
    // Invalidate immediately so A→B never briefly filters/shows A's tasks.
    setBgBackendSessionId("");

    if (!queueSessionId || queueSessionId === "new" || !backendChatId) {
      stopBackgroundWatchersNotInSession("");
      return;
    }

    const controller = new AbortController();

    const resolveBackendSessionId = async (): Promise<string> => {
      // Prefer sessionApi mapping; do not trust window.currentSessionId here —
      // it can briefly still hold the previous session after a switch.
      for (let i = 0; i < 20 && !controller.signal.aborted; i++) {
        const mapped = sessionApi.getBackendSessionId(queueSessionId);
        const knownInList =
          mapped !== queueSessionId ||
          sessionApi.getRealIdForSession(queueSessionId) != null;
        if (mapped && knownInList) return mapped;
        await new Promise((r) => setTimeout(r, 250));
      }
      return sessionApi.getBackendSessionId(queueSessionId) || queueSessionId;
    };

    void (async () => {
      const backendSid = await resolveBackendSessionId();
      if (controller.signal.aborted || !backendSid) return;
      setBgBackendSessionId(backendSid);
      stopBackgroundWatchersNotInSession(backendSid);
      await hydrateBackgroundTasksForSession(backendSid, controller.signal);
    })();

    return () => {
      controller.abort();
      // Drop stale binding as soon as queueSessionId changes / unmounts.
      setBgBackendSessionId("");
    };
  }, [backendChatId, queueSessionId, queueKey]);

  const scheduleNextSend = useCallback(() => {
    if (
      pluginsLoading ||
      queueVisitRef.current !== queueVisit ||
      queueExecutionScopeRef.current.signal.aborted
    )
      return;
    if (autoSendTimerRef.current) clearTimeout(autoSendTimerRef.current);
    autoSendTimerRef.current = setTimeout(() => {
      if (
        queueVisitRef.current !== queueVisit ||
        queueExecutionScopeRef.current.signal.aborted
      )
        return;
      autoSendTimerRef.current = null;
      if (!isChatActiveRef.current) return;
      if (chatLoadingRef.current) return;
      // Only the queue owner dispatches automatically.
      if (!ownsQueueRef.current) return;
      // Respect pause/error state — read fresh from store
      const state = useMessageQueueStore.getState().getRunState(queueKey);
      if (state === "paused" || state === "error") return;
      const next = useMessageQueueStore
        .getState()
        .getDispatchQueue(queueKey)[0];
      if (
        !next ||
        (next.hostInput &&
          !(next.hostInput === "paused" && next.resumeRequested)) ||
        !["pending", "sending"].includes(next.status)
      )
        return;
      // Acquire the per-session send lock so concurrent tabs don't both fire
      // the same item. If another tab holds the lock, drop this attempt; the
      // cross-tab broadcast will refresh our queue and the next loading→idle
      // transition will retry.
      void withSendLock(queueKey, async () => {
        const signal = queueExecutionScopeRef.current.signal;
        if (queueKeyRef.current !== queueKey || signal.aborted) return;
        await recoverSendingQueueHead(
          sessionApi.getRealIdForSession(queueSessionId) || queueSessionId,
          signal,
          next.agentId || selectedAgent,
          queueKey,
          t("chat.queue.sendFailed"),
        );
        // Re-check: another tab may have already removed this item via
        // broadcast, or a session switch may have happened.
        const fresh = useMessageQueueStore
          .getState()
          .getDispatchQueue(queueKey);
        if (
          signal.aborted ||
          queueKeyRef.current !== queueKey ||
          !ownsQueueRef.current ||
          fresh.length === 0 ||
          fresh[0].status !== "pending" ||
          ["paused", "error"].includes(
            useMessageQueueStore.getState().getRunState(queueKey),
          )
        )
          return;
        const sent = await executeQueuedItem(fresh[0]);
        const head = useMessageQueueStore
          .getState()
          .getDispatchQueue(queueKey)[0];
        if (!sent && head && head.id !== fresh[0].id) scheduleNextSend();
      });
    }, 500);
  }, [
    executeQueuedItem,
    pluginsLoading,
    queueSessionId,
    queueKey,
    queueVisit,
    selectedAgent,
    t,
  ]);

  // Reload queue when switching sessions or on first mount
  const prevQueueSessionIdRef = useRef<string | null>(null);
  useEffect(() => {
    const isFirstMount = prevQueueSessionIdRef.current === null;
    const isSameSession = prevQueueSessionIdRef.current === queueKey;

    if (!isFirstMount && isSameSession) return;

    // Cancel any pending auto-send from the old session
    if (autoSendTimerRef.current) {
      clearTimeout(autoSendTimerRef.current);
      autoSendTimerRef.current = null;
    }
    prevChatLoadingRef.current = false;

    // If we just migrated "new" → queueSessionId, the in-memory store already
    // holds the authoritative items. Skip loadFromStorage which would no-op
    // (storage already has the data) but also don't double-process.
    const migratedTo = useMessageQueueStore.getState().consumeMigratedTo();
    if (migratedTo !== queueKey) {
      useMessageQueueStore.getState().loadFromStorage(queueKey);
    }

    prevQueueSessionIdRef.current = queueKey;

    // If the new session has queued items, schedule auto-send after React
    // updates messageQueueRef (next render). The 500ms delay ensures refs
    // are current and the session-switch is fully settled.
    const newQueue = useMessageQueueStore.getState().getQueue(queueKey);
    if (newQueue.length > 0) {
      scheduleNextSend();
    }
  }, [queueSessionId, scheduleNextSend, queueKey]);
  const chatLoadingRef = useRef<boolean | string>(false);
  chatLoadingRef.current = chatLoading;
  const { message } = useAppMessage();
  const prevChatLoadingRef = useRef<boolean | string>(false);
  // A stopped external stream can close before it has produced even one
  // response card. External runs do not have the native idle poll below.
  // A chat without session controls refreshes as it always did, and whether
  // it has them is not known before its Harness has been read.
  const stoppedExternalRun = useStoppedTurnsStore(
    (state) =>
      backendReady &&
      sessionControls &&
      !usesQwenPawBackend &&
      state.stoppedSessionIds.has(
        sessionApi.getBackendSessionId(queueSessionId),
      ),
  );
  useEffect(() => {
    if (
      !ownsQueue ||
      chatLoading ||
      (!stoppedExternalRun && pendingHandoffRefreshRef.current !== queueKey) ||
      queueSessionId === "new"
    )
      return;
    const controller = new AbortController();
    void withSendLock(queueKey, async () => {
      const idle = await waitForChatIdle(
        sessionApi.getRealIdForSession(queueSessionId) || queueSessionId,
        controller.signal,
        selectedAgent,
        queueKey,
      );
      if (!idle) return;
      const session = await sessionApi.refreshSession(
        queueSessionId,
        controller.signal,
      );
      if (
        !session ||
        session.generating ||
        controller.signal.aborted ||
        !ownsQueueRef.current ||
        chatLoadingRef.current ||
        queueSessionIdRef.current !== queueSessionId ||
        !isChatActiveRef.current
      )
        return;
      // Update only this Chat through the SDK's public message API. Do not
      // remount the input or write session selection while handing over.
      const stoppedWriter = stoppedExternalRun
        ? getPendingHistoryWriter(
            chatRef.current?.messages.getSessionMessages(queueSessionId) ?? [],
            queueVisit,
          )
        : undefined;
      applyRefreshedHistory(queueSessionId, session, stoppedWriter);
      pendingHandoffRefreshRef.current = null;
    }).finally(() => {
      if (!controller.signal.aborted) scheduleNextSend();
    });
    return () => controller.abort();
  }, [
    applyRefreshedHistory,
    stoppedExternalRun,
    queueVisit,
    ownsQueue,
    chatLoading,
    queueSessionId,
    selectedAgent,
    scheduleNextSend,
    queueKey,
  ]);
  useEffect(() => {
    const scheduleReadyQueue = () => {
      if (
        sdkSessionAdapter.isReady(chatIdRef.current) &&
        ownsQueueRef.current &&
        messageQueueRef.current.length > 0
      )
        scheduleNextSend();
    };
    if (!handoffPending) scheduleReadyQueue();
    return sdkSessionAdapter.subscribe(scheduleReadyQueue);
  }, [sdkSessionAdapter, scheduleNextSend, handoffPending]);
  const { approvals, setApprovals } = useApprovalContext();
  const [approvalRequests, setApprovalRequests] = useState<
    Map<string, ApprovalMessageData>
  >(new Map());
  const isMobile = useIsMobile();
  const [chatSkills, setChatSkills] = useState<SkillSpec[]>([]);
  const consoleSkills = useMemo(
    () => chatSkills.filter(isSkillAvailableInConsole),
    [chatSkills],
  );

  useEffect(() => {
    if (!usesQwenPawBackend) {
      setChatSkills([]);
      return;
    }
    let cancelled = false;
    skillApi
      .listSkills(selectedAgent)
      .then((skills) => {
        if (cancelled) return;
        const nextSkills = Array.isArray(skills) ? skills : [];
        setChatSkills(nextSkills);
      })
      .catch((error) => {
        console.warn("[ChatSkills] failed to load slash skills", {
          selectedAgent,
          error,
        });
        if (!cancelled) setChatSkills([]);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedAgent, usesQwenPawBackend]);

  const isChatActiveRef = useRef(false);
  const isChatActivePage =
    !isSessionTransition &&
    (location.pathname === "/" || location.pathname.startsWith("/chat"));
  isChatActiveRef.current = isChatActivePage;

  const isChatActive = useCallback(() => isChatActiveRef.current, []);
  const [runningVisit, setRunningVisit] = useState<object | null>(null);
  const [stoppingVisit, setStoppingVisit] = useState<object | null>(null);
  const showDetachedRunStop =
    runningVisit === queueVisit && !isSessionTransition;
  const stoppingDetachedRun = stoppingVisit === queueVisit;
  const recheckActiveRunRef = useRef<((reset?: boolean) => void) | null>(null);
  const pauseConsoleQueue = useCallback((key: string) => {
    const store = useMessageQueueStore.getState();
    store.loadFromStorage(key);
    if (store.getDispatchQueue(key).length) {
      store.setRunState(key, "paused");
    }
  }, []);

  const hasPanels = extLists[ChatList.panels].length > 0;
  const panelSelection = useMemo(() => {
    if (!hasPanels || selectionHold()) return null;
    const { expected_session_backend, expected_approval } =
      captureRequestContext();
    return {
      expected_session_backend,
      expected_approval,
      session_backend: draftBackendChoice(
        backendView,
        expected_session_backend,
      ),
    };
  }, [hasPanels, selectionHold, captureRequestContext, backendView]);
  const createPanelChat = useCallback(
    async (name: string) => {
      // The draft's picks ride on the first typed request. A panel sends
      // none, so they are stored before anything can run in the chat.
      let clearSavedDraft: (() => void) | undefined;
      const created = await sessionApi.createSession({ name }, async (id) => {
        clearSavedDraft = await savePendingSessionSettings(
          selectedAgent,
          queueSessionId,
          id,
        );
      });
      if (
        Array.isArray(created) ||
        isLocalTimestampId(created.session.id) ||
        !clearSavedDraft
      )
        throw new Error("Chat was not created");
      // The chat stays, as it does after a superseded creation in sessionApi.
      // A message typed meanwhile may have joined that creation.
      if (!isChatActiveRef.current || queueVisitRef.current !== queueVisit)
        throw new DOMException("Chat changed", "AbortError");
      clearSavedDraft();
      sessionApi.activateCreatedSession(created.session.id);
      return created.session.id;
    },
    [queueSessionId, queueVisit, selectedAgent],
  );
  const refreshPanelHistory = useCallback(async () => {
    if (queueVisitRef.current !== queueVisit) return;
    if (backendDraft) void refreshSelection();
    const sync = activeRunSyncRef.current;
    const recheck = recheckActiveRunRef.current;
    if (recheck && sync.visit === queueVisit) {
      // Share the single-flight reader of run completion, so that an older
      // snapshot never lands after a newer one.
      sync.panelRevision += 1;
      if (!chatLoadingRef.current) recheck();
      return;
    }
    // Other backends have no run to follow.
    if (chatLoadingRef.current) {
      pendingHandoffRefreshRef.current = queueKey;
      return;
    }
    const session = await sessionApi.refreshSession(queueSessionId);
    if (
      session &&
      !session.generating &&
      !chatLoadingRef.current &&
      queueVisitRef.current === queueVisit &&
      isChatActiveRef.current
    )
      applyRefreshedHistory(queueSessionId, session);
  }, [
    applyRefreshedHistory,
    backendDraft,
    refreshSelection,
    queueKey,
    queueSessionId,
    queueVisit,
  ]);
  useEffect(() => {
    const sync = activeRunSyncRef.current;
    // The run that just ended may still be settling. Do not resume it.
    if (!chatLoading && sync.visit === queueVisit && sync.panelRevision)
      recheckActiveRunRef.current?.(false);
  }, [chatLoading, queueVisit]);
  const regenerationVisit = useRef<object>();
  const notifyRecoveryExhaustedRef = useRef(() => {});
  notifyRecoveryExhaustedRef.current = () => {
    message.error(t("chat.recoveryExhausted"));
  };

  const getObservedRunId = useCallback(() => {
    const state = activeRunSyncRef.current;
    return state.key === `${selectedAgent}:${queueSessionId}`
      ? state.runId ?? undefined
      : undefined;
  }, [queueSessionId, selectedAgent]);

  const settleStoppedRun = useCallback((key: string, target: string) => {
    const state = activeRunSyncRef.current;
    if (state.key !== key) return true;
    if (
      (state.runId && state.runId !== target) ||
      (state.handoffRunId && state.handoffRunId !== target)
    )
      return false;
    state.runId = null;
    state.handoffRunId = null;
    setRunningVisit(null);
    setChatLoading(false);
    // Invalidate polls started before the acknowledgement, then refresh history.
    recheckActiveRunRef.current?.();
    return true;
  }, []);

  const stopBackendRun = useCallback(
    async (attached: boolean) => {
      if (
        !backendChatId ||
        queueVisitRef.current !== queueVisit ||
        !isChatActiveRef.current
      ) {
        return;
      }
      const target = getObservedRunId();
      setStoppingVisit(queueVisit);
      try {
        // A disconnected run can outlive the SDK's sender loading state.
        const canceled = attached
          ? await chatRef.current?.execution.cancel({
              sessionId: queueSessionId,
            })
          : undefined;
        if (canceled?.status === "failed") throw canceled.error;
        if (!canceled || canceled.status === "not-found") {
          if (!target) return;
          const stopped = await runCancellation.current.confirmStop(
            `${selectedAgent}:${queueSessionId}`,
            async () =>
              (await chatApi.stopChat(backendChatId, selectedAgent, target))
                .stopped,
          );
          if (
            stopped &&
            settleStoppedRun(`${selectedAgent}:${queueSessionId}`, target)
          ) {
            pauseConsoleQueue(queueKey);
            markTurnStopped(queueSessionId);
          } else {
            recheckActiveRunRef.current?.();
          }
          return stopped;
        }
        return true;
      } catch (error) {
        if (queueVisitRef.current === queueVisit) {
          message.error(
            error instanceof Error
              ? error.message
              : t("chat.composer.stopFailed"),
          );
          recheckActiveRunRef.current?.();
        }
      } finally {
        scheduleNextSend();
        setStoppingVisit((visit) => (visit === queueVisit ? null : visit));
      }
    },
    [
      backendChatId,
      getObservedRunId,
      settleStoppedRun,
      message,
      pauseConsoleQueue,
      queueKey,
      queueSessionId,
      queueVisit,
      selectedAgent,
      scheduleNextSend,
      t,
    ],
  );
  useEffect(() => {
    if (
      !usesQwenPawBackend ||
      !backendChatId ||
      queueSessionId === "new" ||
      isSessionTransition
    ) {
      return;
    }

    const controller = new AbortController();
    let inFlight = false;
    let recheckPending = false;
    const syncKey = `${selectedAgent}:${queueSessionId}`;
    const syncState = syncForVisit(syncKey);
    let settleUntil = 0;
    const isCurrent = (revision: number) =>
      !controller.signal.aborted &&
      activeRunSyncRef.current === syncState &&
      queueVisitRef.current === syncState.visit &&
      revision === syncState.executionRevision;
    const refreshMessages = async (
      revision: number,
      { requireIdle }: { requireIdle?: boolean } = {},
    ) => {
      const session = await sessionApi.refreshSession(
        queueSessionId,
        controller.signal,
      );
      if (
        !session ||
        (requireIdle && (session.generating || chatLoadingRef.current)) ||
        !isCurrent(revision) ||
        queueSessionIdRef.current !== queueSessionId ||
        !isChatActiveRef.current
      ) {
        return false;
      }
      // A confirmed handoff retires the old writer even while the next
      // reply is live. Reconciliation still requires its exact terminal record.
      const candidate = getPendingHistoryWriter(
        chatRef.current?.messages.getSessionMessages(queueSessionId) ?? [],
        queueVisit,
      );
      let disconnectedWriter: PendingHistoryWriter | undefined;
      if (!requireIdle && syncState.handoffRunId) {
        disconnectedWriter = candidate;
      } else if (requireIdle && candidate) {
        const activeRun = await chatRef.current?.execution.getActiveRun(
          queueSessionId,
        );
        const current = getPendingHistoryWriter(
          chatRef.current?.messages.getSessionMessages(queueSessionId) ?? [],
          queueVisit,
        );
        if (
          !isCurrent(revision) ||
          queueSessionIdRef.current !== queueSessionId ||
          !isChatActiveRef.current ||
          chatLoadingRef.current ||
          runtimeLoadingBridgeRef.current?.getLoading?.() ||
          current?.owner !== candidate.owner ||
          current.turnId !== candidate.turnId ||
          current.receipt !== candidate.receipt
        )
          return false;
        if (activeRun?.getState() === "disconnected")
          disconnectedWriter = current;
      }
      // Decide from the visible outlet after the await, before replacing
      // messages. A hidden SDK anchor does not represent the reader's intent.
      // Without a history window, a panel update stays in the live outlet. The
      // first messages of an empty chat must not open a window over it.
      // An open window is judged when a run ends, too. Otherwise the snapshot
      // marks it as detached from the latest page and it never follows again.
      // A run that lost its stream is confirmed where the reader is.
      if (
        syncState.panelRevision ||
        (historyMessageWindow.getSnapshot() &&
          (session.generating || !disconnectedWriter))
      )
        restoreLatestHistory();
      const applied = applyRefreshedHistory(
        queueSessionId,
        session,
        disconnectedWriter,
      );
      return Boolean(applied && (!requireIdle || !hasPendingLiveTurn(applied)));
    };
    let refreshIdle = false;
    const syncRun = async () => {
      if (
        inFlight ||
        syncState.awaitingHeaders ||
        // SDK replacements have no active Run. Polling would resume our own
        // stream and merge both branches before the replacement commits.
        regenerationVisit.current === queueVisit ||
        controller.signal.aborted ||
        !isChatActiveRef.current
      )
        return;
      inFlight = true;
      try {
        const requestRevision = syncState.executionRevision;
        const runStatus = await chatApi.getChatStatus(backendChatId, {
          replyChannel,
          agentId: selectedAgent,
          signal: controller.signal,
        });
        if (!isCurrent(requestRevision)) return;

        const id = runStatus.private_reply_id;
        privateReplyRef.current =
          replyChannel && id
            ? { visit: queueVisit, channel: replyChannel, id }
            : null;
        if (runStatus.status === "running") {
          // The host can advance the queue while the SDK still owns the
          // previous reader. Its recovery attempts belong to that run.
          if (
            runStatus.run_id &&
            syncState.runId &&
            runStatus.run_id !== syncState.runId
          ) {
            syncState.handoffRunId = runStatus.run_id;
            syncState.resumeAttempted = false;
            syncState.recovery = { attempts: 0, notified: false };
          }
          const handoff = Boolean(
            runStatus.run_id && runStatus.run_id === syncState.handoffRunId,
          );
          // Stop and Send Now must still target the displayed turn until
          // the successor's history has replaced it.
          if (!handoff) syncState.runId = runStatus.run_id ?? null;
          const firstRunningObservation = !syncState.sawRunning;
          const execution = chatRef.current?.execution;
          const activeRun = await execution?.getActiveRun(queueSessionId);
          if (!isCurrent(requestRevision)) return;
          // A terminal SDK event can precede backend cleanup. Without a
          // backend run ID, only defer briefly before trusting a fresh poll.
          if (!handoff && !activeRun && performance.now() < settleUntil) return;
          settleUntil = 0;
          setRunningVisit(queueVisit);
          if (
            !handoff &&
            activeRun &&
            activeRun.getState() !== "disconnected"
          ) {
            if (activeRun.getState() === "streaming") {
              syncState.recovery = { attempts: 0, notified: false };
              syncState.resumeAttempted = false;
            }
            return;
          }
          if (syncState.recovery.attempts >= MAX_AUTO_RESUME_ATTEMPTS) {
            if (!syncState.recovery.notified) {
              syncState.recovery.notified = true;
              notifyRecoveryExhaustedRef.current();
            }
            return;
          }
          if (syncState.resumeAttempted) return;
          if (!execution) return;
          if (handoff || firstRunningObservation || !activeRun) {
            if (!(await refreshMessages(requestRevision))) return;
          }
          if (!isCurrent(requestRevision)) return;
          if (handoff) syncState.runId = runStatus.run_id!;
          syncState.sawRunning = true;
          syncState.resumeAttempted = true;
          const recovery = syncState.recovery;
          recovery.attempts += 1;
          try {
            await execution.resume({
              sessionId: queueSessionId,
              ...(handoff ? { runId: runStatus.run_id! } : {}),
              source: "direct",
            });
            if (syncState.handoffRunId === runStatus.run_id)
              syncState.handoffRunId = null;
          } catch (error) {
            if (isCurrent(requestRevision) && syncState.recovery === recovery) {
              syncState.resumeAttempted = false;
            }
            throw error;
          }
          return;
        }

        settleUntil = 0;
        syncState.handoffRunId = null;
        syncState.runId = null;
        setRunningVisit(null);
        const panelRevision = syncState.panelRevision;
        if (!syncState.sawRunning && !refreshIdle && !panelRevision) return;
        if (panelRevision && chatLoadingRef.current) return;
        if (
          (await refreshMessages(requestRevision, { requireIdle: true })) &&
          isCurrent(requestRevision)
        ) {
          refreshIdle = false;
          if (syncState.panelRevision === panelRevision)
            syncState.panelRevision = 0;
          syncState.sawRunning = false;
          syncState.resumeAttempted = false;
          syncState.recovery = { attempts: 0, notified: false };
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          console.warn("Failed to synchronize active chat run", error);
        }
      } finally {
        inFlight = false;
        if (recheckPending) {
          recheckPending = false;
          void syncRun();
        }
      }
    };

    recheckActiveRunRef.current = (reset = true) => {
      if (reset) {
        syncState.executionRevision += 1;
        settleUntil = 0;
        syncState.resumeAttempted = false;
      }
      if (inFlight) recheckPending = true;
      else void syncRun();
    };

    const unsubscribeExecution = chatRef.current?.execution.subscribe(
      (event) => {
        if (
          event.sessionId !== queueSessionId ||
          !isCurrent(syncState.executionRevision)
        )
          return;
        // Any new writer transition invalidates an in-flight idle snapshot.
        syncState.executionRevision += 1;
        if (event.state === "streaming") {
          syncState.recovery = { attempts: 0, notified: false };
          syncState.resumeAttempted = false;
        } else if (event.state === "disconnected") {
          syncState.sawRunning = true;
          syncState.resumeAttempted = false;
        }
        const terminal =
          event.state === "completed" ||
          event.state === "failed" ||
          event.state === "canceled";
        settleUntil = terminal ? performance.now() + ACTIVE_RUN_SETTLE_MS : 0;
        if (!terminal) return;
        syncState.resumeAttempted = false;
        setRunningVisit((visit) => (visit === queueVisit ? null : visit));
      },
    );

    const retryWhenVisible = (event?: Event) => {
      // A channel turn can finish entirely while this page is away.
      if (document.hidden) return;
      if (event && replyChannel) refreshIdle = true;
      void syncRun();
    };
    if (replyChannel) retryWhenVisible();
    const retryTimer = window.setInterval(
      retryWhenVisible,
      ACTIVE_RUN_POLL_INTERVAL_MS,
    );
    const observeOffline = () => {
      syncState.sawOffline = true;
    };
    const retryWhenOnline = (event: Event) => {
      if (syncState.sawOffline) {
        syncState.sawOffline = false;
        syncState.recovery = { attempts: 0, notified: false };
        syncState.resumeAttempted = false;
      }
      retryWhenVisible(event);
    };
    window.addEventListener("offline", observeOffline);
    window.addEventListener("online", retryWhenOnline);
    document.addEventListener("visibilitychange", retryWhenVisible);
    return () => {
      controller.abort();
      recheckActiveRunRef.current = null;
      unsubscribeExecution?.();
      window.clearInterval(retryTimer);
      window.removeEventListener("offline", observeOffline);
      window.removeEventListener("online", retryWhenOnline);
      document.removeEventListener("visibilitychange", retryWhenVisible);
    };
  }, [
    applyRefreshedHistory,
    syncForVisit,
    replyChannel,
    restoreLatestHistory,
    backendChatId,
    isSessionTransition,
    queueSessionId,
    queueVisit,
    selectedAgent,
    usesQwenPawBackend,
  ]);

  useLayoutEffect(() => {
    sessionApi.invalidateSessionCreation();
    return () => sessionApi.invalidateSessionCreation();
  }, [chatId, selectedAgent, isChatActivePage]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Tab" || !isChatActive()) return;
      const textarea = event.target;
      if (!(textarea instanceof HTMLTextAreaElement)) return;
      if (!textarea.closest('[class*="sender"]')) return;
      if (
        !textarea.value.startsWith("/") ||
        /\s/.test(textarea.value.slice(1))
      ) {
        return;
      }

      const selectedItem =
        document.querySelector(
          '[role="menuitemcheckbox"][aria-checked="true"]',
        ) || document.querySelector('[role="menuitem"][aria-current="true"]');
      if (!(selectedItem instanceof HTMLElement)) return;

      const selectedValue = selectedItem.getAttribute("data-path-key")?.trim();
      if (!selectedValue) return;

      event.preventDefault();
      event.stopPropagation();
      setTextareaValue(textarea, `/${selectedValue} `);
      textarea.focus();
    };

    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
    };
  }, [isChatActive]);

  // Consume approvals from Context and filter by current agent and session.
  // Uses a serialized key to avoid creating a new Map (and triggering
  // re-renders of the entire Chat tree) when the filtered result is identical.
  const prevApprovalKeyRef = useRef("");

  useEffect(() => {
    const currentSessionId = chatId
      ? sessionApi.getSessionIdentity(chatId).sessionId || chatId
      : "";
    const sessionApprovals = approvals.filter((approval) =>
      isApprovalInCurrentScope(
        {
          agentId: approval.agent_id,
          ownerAgentId: approval.owner_agent_id,
          rootSessionId: approval.root_session_id,
        },
        selectedAgent,
        currentSessionId,
        isSessionTransition,
      ),
    );

    // Build a stable key from the filtered request IDs so we can skip
    // the Map rebuild when nothing changed (avoids re-render every 2.5s poll).
    const approvalKey = sessionApprovals
      .map((a) => a.request_id)
      .sort()
      .join(",");

    if (approvalKey === prevApprovalKeyRef.current) return;
    prevApprovalKeyRef.current = approvalKey;

    const newMap = new Map<string, ApprovalMessageData>();
    for (const approval of sessionApprovals) {
      newMap.set(approval.request_id, {
        requestId: approval.request_id,
        sessionId: approval.session_id,
        rootSessionId: approval.root_session_id,
        agentId: approval.agent_id,
        ownerAgentId: approval.owner_agent_id,
        toolName: approval.tool_name,
        toolSource: approval.tool_source,
        severity: approval.severity,
        findingsCount: approval.findings_count,
        findingsSummary: approval.findings_summary,
        toolParams: approval.tool_params,
        createdAt: approval.created_at,
        timeoutSeconds: approval.timeout_seconds,
        reasoning: approval.reasoning,
        isGeneralized: approval.is_generalized,
        exactTarget: approval.exact_target,
        similarTarget: approval.similar_target,
        approvalBehavior: approval.approval_behavior,
        sourceType: approval.source_type,
      });
    }

    setApprovalRequests(newMap);
  }, [approvals, chatId, isSessionTransition, selectedAgent]);

  const approvalRenderers = useMemo(() => {
    const renderers = new Map<
      string,
      { pluginId: string; item: ChatApprovalRendererItem }
    >();
    for (const entry of extLists[ChatList.approvalRenderers]) {
      renderers.set(entry.item.sourceType, entry);
    }
    return renderers;
  }, [extLists]);

  const dismissApproval = useCallback(
    (requestId: string) => {
      setApprovals((previous) =>
        previous.filter((item) => item.request_id !== requestId),
      );
      setApprovalRequests((previous) => {
        const next = new Map(previous);
        next.delete(requestId);
        return next;
      });
    },
    [setApprovals, setApprovalRequests],
  );

  const handleApprove = useCallback(
    async (requestId: string, scope?: "exact" | "similar") => {
      const request = approvalRequests.get(requestId);
      if (!request) throw new ApiError(404, "Approval request unavailable");

      const rootSessionId = request.rootSessionId || request.sessionId;
      const currentChatId = chatIdRef.current;
      const currentRootSessionId = currentChatId
        ? sessionApi.getSessionIdentity(currentChatId).sessionId ||
          currentChatId
        : "";
      if (
        !isApprovalInCurrentScope(
          {
            agentId: request.agentId,
            ownerAgentId: request.ownerAgentId,
            rootSessionId,
          },
          selectedAgentRef.current,
          currentRootSessionId,
          isSessionTransitionRef.current,
        )
      ) {
        throw new ApiError(
          409,
          "Approval request is outside the active session",
        );
      }

      await commandsApi.sendApprovalCommand(
        "approve",
        requestId,
        rootSessionId,
        undefined,
        scope,
      );
      dismissApproval(requestId);
      message.success(t("approval.approved"));
    },
    [approvalRequests, t, message, dismissApproval],
  );

  const handleDeny = useCallback(
    async (requestId: string) => {
      const request = approvalRequests.get(requestId);
      if (!request) throw new ApiError(404, "Approval request unavailable");

      // Use currentSessionId (root session) instead of request.sessionId (sub-agent session)
      const rootSessionId = request.rootSessionId || request.sessionId;
      const currentChatId = chatIdRef.current;
      const currentRootSessionId = currentChatId
        ? sessionApi.getSessionIdentity(currentChatId).sessionId ||
          currentChatId
        : "";
      if (
        !isApprovalInCurrentScope(
          {
            agentId: request.agentId,
            ownerAgentId: request.ownerAgentId,
            rootSessionId,
          },
          selectedAgentRef.current,
          currentRootSessionId,
          isSessionTransitionRef.current,
        )
      ) {
        throw new ApiError(
          409,
          "Approval request is outside the active session",
        );
      }

      await commandsApi.sendApprovalCommand("deny", requestId, rootSessionId);
      dismissApproval(requestId);
      message.success(
        t(
          request.approvalBehavior === "session_app"
            ? "approval.appDenied"
            : "approval.denied",
        ),
      );
    },
    [approvalRequests, t, message, dismissApproval],
  );

  // Use custom hooks for better separation of concerns
  const isComposingRef = useIMEComposition(isChatActive);
  const { multimodalCaps, fetchMultimodalCaps } = useMultimodalCapabilities(
    refreshKey,
    location.pathname,
    isChatActive,
    selectedAgent,
    usesQwenPawBackend,
    queueSessionId,
    backendChatId,
  );

  const { setLastChatId, getLastChatId, removeLastChatId } = useAgentStore();
  const setLastChatIdRef = useRef(setLastChatId);
  setLastChatIdRef.current = setLastChatId;
  const getLastChatIdRef = useRef(getLastChatId);
  getLastChatIdRef.current = getLastChatId;
  const removeLastChatIdRef = useRef(removeLastChatId);
  removeLastChatIdRef.current = removeLastChatId;
  const selectedAgentRef = useRef(selectedAgent);
  selectedAgentRef.current = selectedAgent;

  const lastSessionIdRef = useRef<string | null>(null);
  /** Tracks the stale auto-selected session ID that was skipped on init, so we can suppress its late-arriving onSessionSelected callback. */
  const staleAutoSelectedIdRef = useRef<string | null>(null);
  const chatIdRef = useRef(chatId);
  const navigateRef = useRef(navigate);
  const locationRef = useRef(location);
  locationRef.current = location;

  useEffect(() => {
    const handler = () => {
      void fetchMultimodalCaps();
    };
    window.addEventListener("model-switched", handler);
    return () => window.removeEventListener("model-switched", handler);
  }, [fetchMultimodalCaps]);

  const whisperSpeechRef = useRef<WhisperSpeechButtonRef>(null);
  const [whisperEnabled, setWhisperEnabled] = useState(false);
  const [whisperChecked, setWhisperChecked] = useState(false);

  // Check if Whisper transcription is configured
  useEffect(() => {
    agentApi
      .getTranscriptionProviderType()
      .then((res) => {
        setWhisperEnabled(res.transcription_provider_type !== "disabled");
      })
      .catch(() => setWhisperEnabled(false))
      .finally(() => setWhisperChecked(true));
  }, []);

  const handleWhisperTranscription = useCallback((text: string) => {
    const textarea = getActiveSenderTextarea();
    if (textarea) {
      const currentValue = textarea.value || "";
      const newValue = currentValue ? `${currentValue} ${text}` : text;
      setTextareaValue(textarea, newValue);
      textarea.focus();
    }
  }, []);

  useMessageHistoryNavigation(chatRef, isChatActive, isComposingRef, chatId);
  const linkedDraft =
    location.pathname === CHAT_BASE_PATH
      ? new URLSearchParams(location.search).get("q")
      : null;
  const {
    getSubmitScope,
    handoverComposerDraft,
    onDraftChange,
    onDraftConsumed,
  } = useChatInputDraft(
    isChatActivePage && linkedDraft === null,
    selectedAgent,
    routeChatId,
    prefillText,
  );
  const importedDraftLocation = useRef<string>();
  useEffect(() => {
    if (
      !isChatActivePage ||
      linkedDraft === null ||
      importedDraftLocation.current === location.key
    ) {
      return;
    }
    importedDraftLocation.current = location.key;
    if (linkedDraft.trim()) rotatePendingComposer(selectedAgent, linkedDraft);

    const params = new URLSearchParams(location.search);
    params.delete("q");
    navigate(
      {
        pathname: location.pathname,
        search: params.toString(),
        hash: location.hash,
      },
      { replace: true, state: location.state },
    );
  }, [isChatActivePage, linkedDraft, location, navigate, selectedAgent]);
  useEffect(() => {
    if (!isChatActivePage) return;
    const binding = bindChatComposer({
      element: getActiveSenderTextarea,
      scope: () => {
        if (
          !isChatActiveRef.current ||
          isSessionTransitionRef.current ||
          isComposingRef.current
        )
          return null;
        return {
          agentId: selectedAgent,
          sessionId:
            sessionApi.getSessionIdentity(chatIdRef.current || "").sessionId ||
            null,
          chatId: resolveBackendChatId(chatIdRef.current) || null,
        };
      },
      write: (text) => {
        const textarea = getActiveSenderTextarea();
        if (textarea) {
          setTextareaValue(textarea, text);
          textarea.focus();
        }
      },
      model: async () => {
        const result = await loadSessionModel(selectedAgent, {
          sessionId: queueSessionId,
          chatId: backendChatId,
        });
        const model = result.active_llm;
        return model
          ? { provider_id: model.provider_id, model_id: model.model }
          : null;
      },
    });
    return () => binding.dispose();
  }, [
    isChatActivePage,
    selectedAgent,
    routeChatId,
    queueSessionId,
    backendChatId,
    queueKey,
  ]);
  // ── Message Queue ───────────────────────────────────────────────────────

  // Stop background sender for THIS session when ChatPage mounts (foreground
  // takes over); start background senders for all OTHER sessions with pending
  // items. On unmount (or session switch), start bg sender for THIS session.
  useEffect(() => {
    stopBackgroundQueue(queueKey);
    // Restored work must wait for request transforms to register.
    if (pluginsLoading) return;
    startAllBackgroundQueues(queueKey);
    return () => {
      if (autoSendTimerRef.current) {
        clearTimeout(autoSendTimerRef.current);
        autoSendTimerRef.current = null;
      }
      // Only the owner tab may continue sending in the background; non-owner
      // tabs leave the queue alone for the owner (or next owner) to handle.
      if (!ownsQueueRef.current) return;
      const remaining = messageQueueRef.current;
      if (remaining.length > 0) {
        const backendSessionId =
          sessionApi.getBackendSessionId(queueKey) || queueKey;
        // Skip if no real backend session yet (e.g. "new" chat that never
        // resolved an id) — the items remain in storage to be picked up by
        // the next foreground load.
        if (
          backendSessionId &&
          !isDraftQueueKey(queueKey) &&
          !sessionApi.isUnresolvedLocalSession(queueKey)
        ) {
          // Resolve the chat UUID for status polling. queueKey may be a
          // local timestamp if the URL hasn't been replaced yet; in that
          // case sessionApi keeps the real backend UUID under realId.
          const chatIdForStatus =
            sessionApi.getRealIdForSession(queueKey) || queueKey;
          startBackgroundQueue(queueKey, backendSessionId, chatIdForStatus);
        }
      }
    };
  }, [queueSessionId, queueKey, pluginsLoading]);

  // Auto-send next queue item when:
  // 1. Response just completed (loading→idle), OR
  // 2. The queue changes while idle (including cross-tab receipt removal or
  //    resume). A head change need not pass through an empty queue.
  // Uses a delayed timer so session switches can cancel it before it fires.
  useEffect(() => {
    const wasLoading = prevChatLoadingRef.current;
    prevChatLoadingRef.current = chatLoading;

    const responseJustCompleted = wasLoading && !chatLoading;
    const itemsJustQueued = messageQueue.length > 0 && !chatLoading;

    if (responseJustCompleted) {
      void syncLoopModeStatus().finally(scheduleNextSend);
    } else if (itemsJustQueued) {
      scheduleNextSend();
    }
  }, [
    chatLoading,
    messageQueue,
    queueRunState,
    scheduleNextSend,
    syncLoopModeStatus,
  ]);

  // When this tab acquires ownership (e.g., previous owner closed), kick the
  // queue: any pending items left behind should now be sent by us.
  useEffect(() => {
    if (!ownsQueue) return;
    if (chatLoadingRef.current) return;
    const q = useMessageQueueStore.getState().getQueue(queueKey);
    if (q.length > 0) {
      scheduleNextSend();
    }
  }, [ownsQueue, queueSessionId, scheduleNextSend, queueKey]);

  // Plugin actions use the same durable queue without consuming composer drafts.
  useEffect(() => {
    if (!isChatActivePage) return;
    const binding = bindChatSubmit(async (input) => {
      if (!sessionSwitch.canSubmit())
        throw new Error(t("chat.pluginSubmission.staleConversation"));
      const hold = selectionHold();
      if (hold) throw new Error(hold);
      enqueuePluginSubmission(input, {
        active: isChatActiveRef.current && !isSessionTransitionRef.current,
        ready: sdkSessionAdapter.isReady(chatIdRef.current),
        agentId: selectedAgent,
        currentSessionId: chatIdRef.current || "",
        queueKey,
        resolveIdentity: (id) => sessionApi.getSessionIdentity(id),
        prepareQuery: (query) =>
          usesQwenPawBackend ? prepareLoopModeMessage(query) : query,
        requestContext: captureRequestContext(),
        queueFullMessage: t("chat.queue.queueFull", { max: MAX_QUEUE_SIZE }),
        staleMessage: t("chat.pluginSubmission.staleConversation"),
      });
    });
    return () => binding.dispose();
  }, [
    isChatActivePage,
    selectedAgent,
    queueKey,
    sdkSessionAdapter,
    captureRequestContext,
    selectionHold,
    usesQwenPawBackend,
    t,
  ]);

  const submitHostChatInput = useCallback(
    async (
      chatId: string,
      item: QueueItem,
      duringRunId?: string,
      intent: "auto" | "follow_up" | "steer" | "interrupt" = "auto",
    ) => {
      const store = useMessageQueueStore.getState();
      const inputId = item.clientMessageId ?? item.id;
      const agentId = item.agentId || selectedAgent;
      const written = (key: string) => {
        const value = item.requestContext?.[key];
        return typeof value === "string" ? value : undefined;
      };
      submittingHostInputs.add(item.id);
      // Another tab can read this shared row before the POST reaches the host.
      await withSendLock(
        inputId,
        async () => {
          try {
            const receipt = await chatApi.submitChatInput(
              chatId,
              inputId,
              queuedContent(item),
              agentId,
              {
                intent,
                approvalLevel: written("approval_level"),
                expectedHarness: written("expected_session_backend"),
                expectedApproval: written("expected_approval"),
                duringRunId,
              },
            );
            if (
              receipt.disposition !== "rejected" &&
              activeRunSyncRef.current.key === `${agentId}:${queueSessionId}`
            ) {
              activeRunSyncRef.current.sawRunning = true;
            }
            applyHostInputReceipt(
              queueKey,
              item.id,
              receipt,
              t("chat.queue.sendFailed"),
            );
          } catch (error) {
            // If the response was lost, look up this same input before allowing a retry.
            if (error instanceof ApiError && error.status < 500) {
              store.setItemStatus(queueKey, item.id, "failed", error.message);
            }
          }
        },
        { ifAvailable: false },
      );
      submittingHostInputs.delete(item.id);
    },
    [queueKey, queueSessionId, selectedAgent, t],
  );

  const enqueueComposerInput = useCallback(
    (
      input: QueueItemInput,
      runningChatId?: string,
      duringRunId?: string,
      intent: "auto" | "follow_up" | "steer" | "interrupt" = "auto",
    ) => {
      const store = useMessageQueueStore.getState();
      const queue = store.getDispatchQueue(queueKey);
      // An explicit follow-up must wait behind earlier local or unconfirmed work.
      const canAppend =
        intent !== "follow_up" ||
        (!isQueuePaused(queue, store.getRunState(queueKey)) &&
          queue.every(
            (item) =>
              item.hostInput === "pending" || item.hostInput === "claimed",
          ));
      // When the running reply has not identified itself yet, keep the input
      // in the browser's queue so Stop can still pause it.
      const hostChat =
        canAppend &&
        duringRunId &&
        canSubmitHostInput(input, supportsConsoleInput)
          ? runningChatId
          : undefined;
      if (!hostChat && intent === "steer") {
        message.warning(t("chat.queue.cannotSteer"));
        return false;
      }
      const item = store.enqueue(queueKey, {
        ...input,
        text:
          usesQwenPawBackend && !hostChat
            ? prepareLoopModeMessage(input.text)
            : input.text,
        hostInput: hostChat ? "submitting" : undefined,
      });
      if (!item) {
        message.warning(t("chat.queue.queueFull", { max: MAX_QUEUE_SIZE }));
        return false;
      }
      if (hostChat)
        void submitHostChatInput(hostChat, item, duringRunId, intent);
      return item;
    },
    [
      message,
      queueKey,
      submitHostChatInput,
      supportsConsoleInput,
      t,
      usesQwenPawBackend,
    ],
  );

  useEffect(() => {
    if (
      !backendChatId ||
      !restoresHostQueue ||
      !isChatActivePage ||
      isSessionTransition
    )
      return;
    const controller = new AbortController();
    const restore = () => {
      void restoreHostQueue(
        backendChatId,
        selectedAgent,
        queueKey,
        controller.signal,
      ).catch((error) => {
        if (!controller.signal.aborted)
          console.warn("Failed to load chat queue", error);
      });
    };
    restore();
    window.addEventListener("online", restore);
    return () => {
      controller.abort();
      window.removeEventListener("online", restore);
    };
  }, [
    backendChatId,
    restoresHostQueue,
    isChatActivePage,
    isSessionTransition,
    selectedAgent,
    queueKey,
  ]);

  const hasHostInputs = messageQueue.some((item) => item.hostInput);
  useEffect(() => {
    if (!backendChatId || !hasHostInputs || !ownsQueue) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      const items = useMessageQueueStore.getState().getQueue(queueKey);
      await refreshHostInputs(
        backendChatId,
        controller.signal,
        selectedAgent,
        queueKey,
        items,
        t("chat.queue.sendFailed"),
      );
      if (!controller.signal.aborted) timer = setTimeout(poll, 1000);
    };
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [backendChatId, hasHostInputs, ownsQueue, queueKey, selectedAgent, t]);

  const queueShortcutRef = useRef<KeyboardEvent | null>(null);
  useEffect(() => {
    const markQueueShortcut = (event: KeyboardEvent) => {
      queueShortcutRef.current = null;
      if (
        !isChatActive() ||
        event.key !== "Enter" ||
        event.shiftKey ||
        event.isComposing ||
        isComposingRef.current
      )
        return;
      const target = event.target;
      // The SDK captures Enter on the entire sender, including its beforeUI.
      // Let panel buttons activate normally and commit edits through onBlur.
      if (
        target instanceof HTMLElement &&
        target.closest("[data-sender-panel]")
      ) {
        event.stopPropagation();
        if (target.matches("[data-queue-editor]")) {
          event.preventDefault();
          target.blur();
        }
        return;
      }
      if (!event.ctrlKey && !event.metaKey) return;
      const input = getSenderTextareaFromTarget(target);
      if (!input) return;
      if (event.target !== input) {
        event.preventDefault();
        event.stopPropagation();
        input.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "Enter",
            code: "Enter",
            ctrlKey: true,
            bubbles: true,
            cancelable: true,
          }),
        );
        return;
      }
      queueShortcutRef.current = event;
    };
    document.addEventListener("keydown", markQueueShortcut, true);
    return () => {
      document.removeEventListener("keydown", markQueueShortcut, true);
      queueShortcutRef.current = null;
    };
  }, [isChatActive, isComposingRef]);

  const discardFailedQueueItem = useCallback(
    (id: string) => {
      if (!sessionSwitch.canSubmit()) return;
      const store = useMessageQueueStore.getState();
      const skipped = store.getQueue(queueKey).find((item) => item.id === id);
      store.remove(queueKey, id);
      const paused = store.getRunState(queueKey) === "paused";
      if (!paused) store.setRunState(queueKey, "running");
      // After skip, try to continue sending
      if (!chatLoadingRef.current && ownsQueueRef.current) {
        void withSendLock(queueKey, async () => {
          if (skipped?.retryCount) {
            const signal = queueExecutionScopeRef.current.signal;
            const idle = await waitForChatIdle(
              sessionApi.getRealIdForSession(queueSessionId) || queueSessionId,
              signal,
              selectedAgent,
              queueKey,
            );
            if (!idle || signal.aborted) return;
            const recovered = await sessionApi.refreshSession(
              queueSessionId,
              signal,
            );
            if (signal.aborted || queueSessionIdRef.current !== queueSessionId)
              return;
            if (recovered && !recovered.generating) {
              applyRefreshedHistory(queueSessionId, recovered);
            }
          }
          if (
            useMessageQueueStore.getState().getRunState(queueKey) === "paused"
          )
            return;
          const q = useMessageQueueStore.getState().getDispatchQueue(queueKey);
          if (q.length === 0) return;
          const next = q[0];
          await executeQueuedItem(next);
        });
      }
    },
    [
      applyRefreshedHistory,
      executeQueuedItem,
      queueSessionId,
      selectedAgent,
      queueKey,
    ],
  );

  const updateWaitingInput = useCallback(
    async (id: string, action: "withdraw" | "delete") => {
      const discard = action === "delete";
      const store = useMessageQueueStore.getState();
      store.loadFromStorage(queueKey);
      const item = store.getQueue(queueKey).find((entry) => entry.id === id);
      if (!item) return;
      try {
        if (!item.hostInput) {
          if (discard) {
            if (item.status === "failed") discardFailedQueueItem(id);
            else store.remove(queueKey, id);
            return true;
          }
          if (item.status === "sending") return;
          if (!store.setItemStatus(queueKey, id, "draft")) return;
        } else {
          if (!backendChatId || !["pending", "paused"].includes(item.hostInput))
            return;
          const remove = discard
            ? chatApi.deleteChatInput
            : chatApi.withdrawChatInput;
          const receipt = await remove(
            backendChatId,
            item.clientMessageId ?? id,
            item.agentId || selectedAgent,
          );
          applyHostInputReceipt(
            queueKey,
            id,
            receipt,
            t("chat.queue.sendFailed"),
          );
        }
        return true;
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          applyHostInputReceipt(
            queueKey,
            id,
            { status: "claimed", disposition: "steer_accepted" },
            t("chat.queue.sendFailed"),
          );
        } else if (queueVisitRef.current === queueVisit) {
          message.error(t("chat.queue.withdrawFailed"));
        }
      }
    },
    [
      backendChatId,
      discardFailedQueueItem,
      message,
      queueKey,
      queueVisit,
      selectedAgent,
      t,
    ],
  );

  const restoreWaitingInput = useCallback(
    async (id: string) => {
      const signal = queueExecutionScopeRef.current.signal;
      const batch = queueVisit.withdrawals;
      if (batch.has(id)) return;
      batch.set(id, "waiting");
      const withdrawn = await updateWaitingInput(id, "withdraw");
      batch.set(id, withdrawn ? "withdrawn" : "unavailable");
      // Overlapping selections share one composer update, in selection order.
      if ([...batch.values()].includes("waiting")) return;
      const accepted = [...batch].filter(
        ([, status]) => status === "withdrawn",
      );
      batch.clear();
      if (
        signal.aborted ||
        queueVisitRef.current !== queueVisit ||
        !isChatActiveRef.current
      )
        return;
      const store = useMessageQueueStore.getState();
      store.loadFromStorage(queueKey);
      const queue = store.getQueue(queueKey);
      const drafts = accepted.flatMap(([id]) => {
        const draft = queue.find(
          (item) => item.id === id && item.status === "draft",
        );
        return draft ? [draft] : [];
      });
      if (!drafts.length) return;
      const textDrafts = drafts.filter(isComposerTextDraft);
      const textarea = textDrafts.length ? getActiveSenderTextarea() : null;
      if (textarea) {
        setTextareaValue(
          textarea,
          [textarea.value, ...textDrafts.map((draft) => draft.text)]
            .filter(Boolean)
            .join("\n"),
        );
        textarea.focus();
        for (const draft of textDrafts) store.remove(queueKey, draft.id);
      }
      return drafts.find((draft) => !textarea || !isComposerTextDraft(draft));
    },
    [queueKey, queueVisit, updateWaitingInput],
  );

  const handleQueueEdit = useCallback(
    (draft: QueueItem, text: string) => {
      useMessageQueueStore
        .getState()
        .editDraft(queueKey, draft.id, (current) =>
          current.text === draft.text ? { text } : undefined,
        );
    },
    [queueKey],
  );

  const handleQueueReorder = useCallback(
    (reordered: QueueItem[]) => {
      useMessageQueueStore.getState().reorder(queueKey, reordered);
    },
    [queueKey],
  );

  const sendLocalQueueItem = useCallback(
    (item: QueueItem, target?: string) => {
      if (item.hostInput) return;
      if (pluginsLoading) {
        message.info(t("common.loading"));
        return;
      }
      const switchVersion = useSessionSwitchStore.getState().version;
      const signal = queueExecutionScopeRef.current.signal;
      const isCurrent = () =>
        sessionSwitch.canSubmit(switchVersion) &&
        !signal.aborted &&
        queueSessionIdRef.current === queueSessionId;
      const agentId = item.agentId || selectedAgent;
      const sessionId = chatIdRef.current;
      return withSendLock(item.clientMessageId ?? item.id, async () => {
        if (!isCurrent()) return;
        const store = useMessageQueueStore.getState();
        if (item.status === "draft") {
          // A draft in the queue is sent as the composer's text is: not
          // before the chat's Harness and permission are known, and not while
          // another Harness is preselected for the next turn.
          const wait = nextHarness
            ? t("harnessSettings.waitForNextTurn")
            : selectionHold();
          if (wait) {
            message.warning(wait);
            return;
          }
          const duringReply = chatLoadingRef.current || showDetachedRunStop;
          const duringRunId = duringReply ? getObservedRunId() : undefined;
          const hostChat =
            (!duringReply || duringRunId) &&
            canSubmitHostInput(item, supportsConsoleInput)
              ? backendChatId
              : undefined;
          const fresh = store.enqueue(
            queueKey,
            {
              ...item,
              channel:
                item.channel ||
                sessionApi.getSessionIdentity(sessionId).channel,
              hostInput: hostChat ? "submitting" : undefined,
            },
            item,
          );
          if (!fresh) {
            store.loadFromStorage(queueKey);
            if (store.getDispatchQueue(queueKey).length >= MAX_QUEUE_SIZE)
              message.warning(
                t("chat.queue.queueFull", { max: MAX_QUEUE_SIZE }),
              );
            return;
          }
          if (hostChat) {
            await submitHostChatInput(hostChat, fresh, duringRunId);
          } else if (!duringReply)
            await withSendLock(queueKey, () => executeQueuedItem(fresh, true), {
              ifAvailable: false,
            });
          return;
        }
        const waitingItem = () => {
          if (!isCurrent()) return;
          store.loadFromStorage(queueKey);
          return store
            .getQueue(queueKey)
            .find(
              (entry) =>
                entry.id === item.id &&
                !entry.hostInput &&
                entry.status !== "sending" &&
                entry.status !== "draft",
            );
        };
        const waiting = waitingItem();
        if (!waiting) return;
        const preview = previewQueuedInput(
          chatRef.current?.messages,
          queueSessionId,
          waiting,
        );
        try {
          if (sessionId) {
            const resolvedId =
              sessionApi.getRealIdForSession(sessionId) ?? sessionId;
            const status = waiting.retryCount
              ? await reconcileChatHistory(
                  resolvedId,
                  signal,
                  agentId,
                  queueKey,
                )
              : await chatApi.getChatStatus(resolvedId, { agentId, signal });
            if (!waitingItem()) return;
            if (waiting.retryCount && status.status !== "idle") {
              // This run may itself be the retry target. Never interrupt it on a guess.
              message.info(t("common.loading"));
              return;
            }
            if (status.status === "running") {
              if (status.run_id !== target) {
                recheckActiveRunRef.current?.();
                return;
              }
              // The selected item goes first when interrupting a local queue.
              if (
                store
                  .getDispatchQueue(queueKey)
                  .some((entry) => entry.id !== item.id)
              )
                store.setRunState(queueKey, "paused");
              await chatApi.stopChat(
                resolvedId,
                agentId,
                status.run_id ?? undefined,
              );
            }
          }
          // The queue worker can hold the dispatch lock while waiting for idle.
          // Interrupt the observed run before joining that worker.
          await withSendLock(
            queueKey,
            async () => {
              const current = waitingItem();
              if (!current) return;
              if (current.status === "failed") {
                store.setItemStatus(queueKey, current.id, "pending");
                if (store.getRunState(queueKey) === "error")
                  store.setRunState(queueKey, "running");
              }
              await executeQueuedItem(current, true, preview.clear);
            },
            { ifAvailable: false },
          );
        } catch (error) {
          if (!signal.aborted)
            store.setItemStatus(
              queueKey,
              item.id,
              "failed",
              error instanceof Error
                ? error.message
                : t("chat.queue.sendFailed"),
            );
        } finally {
          preview.clear();
        }
      });
    },
    [
      backendChatId,
      pluginsLoading,
      executeQueuedItem,
      message,
      queueSessionId,
      selectedAgent,
      queueKey,
      submitHostChatInput,
      getObservedRunId,
      showDetachedRunStop,
      t,
      supportsConsoleInput,
      nextHarness,
      selectionHold,
    ],
  );

  const handleQueueClear = useCallback(() => {
    useMessageQueueStore.getState().clear(queueKey, true);
  }, [queueKey]);

  const sendHostInputNow = useCallback(
    async (item: QueueItem, target: string) => {
      if (!backendChatId || submittingHostInputs.has(item.id)) return;
      const inputId = item.clientMessageId ?? item.id;
      const store = useMessageQueueStore.getState();
      submittingHostInputs.add(item.id);
      const preview = previewQueuedInput(
        chatRef.current?.messages,
        queueSessionId,
        item,
      );
      try {
        const receipt = await chatApi.resumeChatQueue(
          backendChatId,
          inputId,
          item.agentId || selectedAgent,
          "input",
          undefined,
          target,
        );
        const started =
          receipt.disposition === "started" &&
          (receipt.status === "claimed" || receipt.status === "completed");
        if (started) {
          if (
            store
              .getDispatchQueue(queueKey)
              .some((entry) => entry.id !== item.id)
          )
            store.setRunState(queueKey, "paused");
          store.remove(queueKey, item.id);
        } else {
          preview.clear();
          applyHostInputReceipt(
            queueKey,
            item.id,
            receipt,
            t("chat.queue.sendFailed"),
          );
        }
        if (
          activeRunSyncRef.current.key === `${selectedAgent}:${queueSessionId}`
        ) {
          if (started && receipt.run_id) {
            activeRunSyncRef.current.handoffRunId = receipt.run_id;
          }
          activeRunSyncRef.current.sawRunning = true;
          recheckActiveRunRef.current?.();
        }
      } catch (error) {
        preview.clear();
        if (error instanceof ApiError && error.status === 412) {
          recheckActiveRunRef.current?.();
          return;
        }
        message.error(
          error instanceof Error ? error.message : t("chat.queue.sendFailed"),
        );
      } finally {
        submittingHostInputs.delete(item.id);
      }
    },
    [backendChatId, message, queueKey, queueSessionId, selectedAgent, t],
  );

  const sendQueueInput = useCallback(
    (item: QueueItem) => {
      const switchVersion = useSessionSwitchStore.getState().version;
      if (!sessionSwitch.canSubmit(switchVersion)) return;
      if (item.status === "draft") {
        void sendLocalQueueItem(item);
        return;
      }
      // An empty target means the user saw no run. A peer starting one
      // while this click is in flight must not turn Send now into its Stop.
      const target = getObservedRunId() ?? "";
      void trackQueueHandoff(
        queueKey,
        async () => {
          if (
            queueVisitRef.current !== queueVisit ||
            !sessionSwitch.canSubmit(switchVersion)
          )
            return;
          if (item.hostInput) {
            await sendHostInputNow(item, target);
          } else {
            await sendLocalQueueItem(item, target);
          }
        },
        item.hostInput ? item.id : undefined,
      );
    },
    [
      queueKey,
      queueVisit,
      sendHostInputNow,
      sendLocalQueueItem,
      getObservedRunId,
    ],
  );

  const clearConsoleQueue = useCallback(
    async (stop: boolean, local = localWaitingIds(queueKey)) => {
      const target = getObservedRunId();
      const store = useMessageQueueStore.getState();
      let cleared = false;
      // Keep automatic dispatch from racing the server's cancellation.
      await trackQueueHandoff(queueKey, async () => {
        if (queueVisitRef.current !== queueVisit) return;
        try {
          const result = backendChatId
            ? await chatApi.clearChatQueue(
                backendChatId,
                selectedAgent,
                target,
                stop,
              )
            : { stopped: false, cleared_input_ids: [] };
          store.clearWaiting(
            queueKey,
            local,
            new Set(result.cleared_input_ids),
          );
          if (queueVisitRef.current === queueVisit) {
            if (
              result.stopped &&
              target &&
              settleStoppedRun(`${selectedAgent}:${queueSessionId}`, target)
            )
              markTurnStopped(queueSessionId);
            message.success(t("chat.queue.cleared"));
          }
          cleared = true;
        } catch (error) {
          if (queueVisitRef.current === queueVisit) {
            message.error(
              t(
                error instanceof ApiError && error.status === 409
                  ? "chat.steer.statusUnknown"
                  : "chat.queue.withdrawFailed",
              ),
            );
            recheckActiveRunRef.current?.();
          }
        }
      });
      return cleared;
    },
    [
      backendChatId,
      getObservedRunId,
      message,
      queueKey,
      queueSessionId,
      queueVisit,
      selectedAgent,
      settleStoppedRun,
      t,
    ],
  );

  const handleQueuePauseResume = useCallback(
    async (action: "pause" | "resume") => {
      const switchVersion = useSessionSwitchStore.getState().version;
      if (!sessionSwitch.canSubmit(switchVersion)) return;
      const errorMessage = t("chat.queue.sendFailed");
      const visible = useMessageQueueStore
        .getState()
        .getDispatchQueue(queueKey);
      try {
        const receipt = await withQueueControlLock(queueKey, async () => {
          if (!sessionSwitch.canSubmit(switchVersion)) return;
          if (action === "pause") {
            await pauseChatQueue(queueKey, backendChatId, selectedAgent);
            return;
          }
          return resumeChatQueue(
            queueKey,
            backendChatId,
            selectedAgent,
            errorMessage,
            visible,
          );
        });
        if (receipt && queueVisitRef.current === queueVisit) {
          activeRunSyncRef.current.sawRunning = true;
          recheckActiveRunRef.current?.();
        }
      } catch (error) {
        message.error(error instanceof Error ? error.message : errorMessage);
      }
    },
    [backendChatId, message, queueKey, queueVisit, selectedAgent, t],
  );

  // ── End Message Queue ───────────────────────────────────────────────────

  const onFileCardClick = useCallback(
    (fileInfo: { name?: string; size?: number; url?: string }) => {
      if (!fileInfo.url) return;
      const target: FileTarget = {
        source: "attachment",
        path:
          filePathFromPreviewUrl(fileInfo.url) ||
          fileInfo.name ||
          fileInfo.url.split("?")[0].split("/").pop() ||
          t("files.title"),
        artifactUrl: fileInfo.url,
      };
      dispatchFilesDrawer({
        type: "OPEN_PREVIEW",
        target,
        trigger: null,
      });
    },
    [dispatchFilesDrawer, t],
  );

  const openInlineFileReference = useCallback(
    async (reference: ParsedFileReference, trigger: HTMLElement) => {
      let root: FileTarget["root"] = "project";
      try {
        const agentDirectory = await projectDirectoryApi.get();
        const backendChatId = resolveBackendChatId(chatId);
        const projectDirectory = backendChatId
          ? (await chatProjectDirectoryApi.get(backendChatId, selectedAgent))
              .project_dir
          : agentDirectory.path;
        root = rootForFileReference(
          reference.path,
          projectDirectory,
          agentDirectory.workspace_dir ?? agentDirectory.path,
        );
      } catch {
        root = "project";
      }
      const target: FileTarget = {
        source: "workspace",
        path: reference.path,
        root,
        line: reference.startLine,
        endLine: reference.endLine,
      };
      dispatchFilesDrawer({
        type: reference.kind === "editor" ? "OPEN_WORKSPACE" : "OPEN_PREVIEW",
        target,
        trigger,
      });
    },
    [chatId, dispatchFilesDrawer, selectedAgent],
  );

  // Shortcut key for voice recording (Ctrl+Shift+M or Cmd+Shift+M on Mac)
  useEffect(() => {
    const handleShortcut = (e: KeyboardEvent) => {
      if (!isChatActive()) return;
      // Check for Ctrl+Shift+M (Windows/Linux) or Cmd+Shift+M (Mac)
      if (
        (e.ctrlKey || e.metaKey) &&
        e.shiftKey &&
        e.key.toLowerCase() === "m"
      ) {
        e.preventDefault();
        if (whisperEnabled) {
          whisperSpeechRef.current?.toggleRecording();
        }
      }
    };
    document.addEventListener("keydown", handleShortcut);
    return () => document.removeEventListener("keydown", handleShortcut);
  }, [isChatActive, whisperEnabled]);
  chatIdRef.current = chatId;
  navigateRef.current = navigate;

  // Route selection remains authoritative even when the SDK serves cached
  // history and emits no onSessionSelected callback. Do not persist the old
  // Agent's raw route during the transition gate (chatId is undefined then).
  useEffect(() => {
    if (!chatId) return;
    lastSessionIdRef.current = chatId;
    sessionApi.trackNavigatedSession(chatId, setLastChatId, selectedAgent);
  }, [chatId, selectedAgent, setLastChatId]);

  const handleCompactCommand = useCallback(() => {
    const execution = chatRef.current?.execution;
    if (!execution || !queueSessionId || queueSessionId === "new") return;
    const identity = sessionApi.getSessionIdentity(queueSessionId);
    execution.execute(
      {
        query: "/compact",
        session_id: identity.sessionId,
        user_id: identity.userId,
        channel: identity.channel,
        agent_id: selectedAgent,
        context: buildChatSubmissionContext(
          captureRequestContext(),
          identity,
          selectedAgent,
        ),
      },
      { sessionId: queueSessionId, source: "direct" },
    );
  }, [queueSessionId, selectedAgent, captureRequestContext]);

  const handleNewCommand = useCallback(() => {
    resetCurrentContextUsage();
    chatRef.current?.input.submit({ query: "/new" });
  }, []);

  // Tell sessionApi which session to put first in getSessionList, so the library's
  // useMount auto-selects the correct session without an extra getSession round-trip.
  // When URL has no chatId (e.g. navigating back from /settings), fall back to the
  // last actively selected session to avoid jumping to the first session on re-mount.
  // Never use a temporary local timestamp id here: it would be passed to the SDK
  // as preferredChatId and could be navigated to as a bogus URL.
  const safeLastActive = isLocalTimestampId(sessionApi.lastActiveChatId)
    ? null
    : sessionApi.lastActiveChatId;
  const safeLastStored = isLocalTimestampId(getLastChatId(selectedAgent))
    ? null
    : getLastChatId(selectedAgent);
  const effectiveChatId = isSessionTransition
    ? undefined
    : chatId || safeLastActive || safeLastStored;
  if (effectiveChatId && sessionApi.preferredChatId !== effectiveChatId) {
    sessionApi.preferredChatId = effectiveChatId;
  }

  // Register session API event callbacks for URL synchronization

  const selectedBackendRef = useRef(selectedAgentBackend);
  selectedBackendRef.current = selectedAgentBackend;
  useEffect(() => {
    const buildCurrentSessionPath = (sessionId: string) =>
      buildChatPath(sessionId);

    const buildCurrentBasePath = () => CHAT_BASE_PATH;

    const migrateSessionResources = (
      agentId: string,
      fromId: string,
      toId: string,
    ) => {
      if (fromId === toId) return;
      migratePendingSessionSettings(agentId, fromId, toId);
      migrateTerminalGroup(agentId, fromId, toId);
      migrateChatSessionPreferences(
        getQueueKey(agentId, fromId),
        toId,
        selectedBackendRef.current,
      );
      const fromScopeKey = sessionFilesScopeKey(agentId, fromId);
      const toScopeKey = sessionFilesScopeKey(agentId, toId);
      useCodingTabsStore.getState().migrateScope(fromScopeKey, toScopeKey);
      useFilesSurfaceStore.getState().migrateSession(fromScopeKey, toScopeKey);
      useTerminalSurfaceStore
        .getState()
        .migrateSession(fromScopeKey, toScopeKey);
      try {
        useMessageQueueStore
          .getState()
          .migrateQueue(getQueueKey(agentId, fromId), toId, agentId);
      } catch {
        // ignore migration errors
      }
    };

    sessionApi.onSessionIdResolved = (tempId, realId) => {
      if (!isChatActiveRef.current) return;
      const agentId = selectedAgentRef.current;
      migrateSessionResources(agentId, tempId, realId);
      // The first send stays on /chat until this id exists. Move the
      // follow-up typed there onto the new session before the route changes.
      handoverComposerDraft(agentId, realId);
      lastSessionIdRef.current = realId;
      sessionApi.trackNavigatedSession(
        realId,
        setLastChatIdRef.current,
        selectedAgentRef.current,
      );
      navigateRef.current(buildCurrentSessionPath(realId), { replace: true });
    };

    sessionApi.onSessionRemoved = (removedId) => {
      // Drop the persisted last-chat id for the current agent when it points
      // at the removed session, so agent-switch restore doesn't resurrect a
      // deleted conversation.
      const agentId = selectedAgentRef.current;
      if (getLastChatIdRef.current(agentId) === removedId) {
        removeLastChatIdRef.current(agentId);
      }
      // Same for the in-memory re-mount fallback used when the URL has no
      // chatId (e.g. navigating back from /settings).
      const lastActive = sessionApi.lastActiveChatId;
      if (
        lastActive &&
        (lastActive === removedId ||
          sessionApi.getRealIdForSession(lastActive) === removedId)
      ) {
        sessionApi.lastActiveChatId = null;
      }

      // Clean up the queue and abort any in-flight background send for the
      // removed session so stale items don't linger in storage or get sent
      // after the conversation is deleted. Navigation to a fresh chat is
      // owned by the delete handlers (via the "qwenpaw:sidebar-new-chat"
      // event), so this callback stays focused on resource cleanup and can
      // run regardless of which session is currently active.
      discardChatQueue(removedId);
      const removedScopeKey = sessionFilesScopeKey(
        selectedAgentRef.current,
        removedId,
      );
      useCodingTabsStore.getState().removeScope(removedScopeKey);
      useFilesSurfaceStore.getState().removeSession(removedScopeKey);
      useTerminalSurfaceStore.getState().removeSession(removedScopeKey);
    };

    sessionApi.onSessionSelected = (
      sessionId: string | null | undefined,
      realId: string | null,
    ) => {
      if (!isChatActiveRef.current) return;
      // `/chat` deliberately has no session. A history request started before
      // opening the blank composer must not navigate back when it completes.
      // First-send allocation navigates through onSessionCreated instead.
      if (!chatIdRef.current) return;

      // Issue #4557: When a user-initiated session switch is in progress,
      // handleSessionClick owns the navigate call. Do NOT navigate here
      // to avoid race conditions and infinite loops.
      if (sessionApi.isSessionSwitching) return;

      // If the user just created a new chat that hasn't sent its first message
      // yet, suppress the library's auto-selection of another session.
      // The pending session will enter the sidebar (and become the selected
      // session) only after triggerResolve fires onSessionIdResolved.
      if (
        sessionApi.lastActiveChatId &&
        sessionApi.isUnresolvedLocalSession(sessionApi.lastActiveChatId)
      ) {
        return;
      }

      // Update URL when session is selected and different from current
      const targetId = realId || sessionId;
      if (!targetId) return;
      const resolvedTarget = sessionApi.getEffectiveSessionId(targetId, null);
      const resolvedRouteId = chatIdRef.current
        ? sessionApi.getEffectiveSessionId(chatIdRef.current)
        : null;

      // If a preferred chatId from the URL exists and no navigation has happened yet,
      // skip the library's initial auto-selection (always first session).
      // The controlled session option applies the URL selection.
      if (
        chatIdRef.current &&
        lastSessionIdRef.current === null &&
        resolvedTarget !== resolvedRouteId
      ) {
        lastSessionIdRef.current = targetId;
        // Record the stale ID so its delayed getSession callback is also suppressed.
        staleAutoSelectedIdRef.current = targetId;
        return;
      }

      // Suppress the stale getSession callback that arrives after the correct session loads.
      if (
        staleAutoSelectedIdRef.current &&
        staleAutoSelectedIdRef.current === targetId
      ) {
        staleAutoSelectedIdRef.current = null;
        return;
      }

      // History completion is an observation, not a new selection intent.
      // A late result must not replace the route the user already selected.
      if (chatIdRef.current && resolvedRouteId !== resolvedTarget) {
        return;
      }

      // Never navigate to a temporary local timestamp id. The SDK may
      // auto-select an unresolved local session after an agent switch;
      // ignoring it keeps the URL stable until the user sends a message or
      // selects a real backend session.
      if (isLocalTimestampId(resolvedTarget)) return;

      // Auto-registered and imported Chats can leave their runtime session_id
      // in an existing URL. Canonicalizing that route must carry every
      // session-scoped host resource with it, especially an already-paused
      // message queue, before navigation switches the queue key.
      if (sessionId && realId && sessionId !== realId) {
        migrateSessionResources(selectedAgentRef.current, sessionId, realId);
      }

      if (
        resolvedTarget !== lastSessionIdRef.current &&
        targetId !== lastSessionIdRef.current
      ) {
        lastSessionIdRef.current = resolvedTarget;
        sessionApi.trackNavigatedSession(
          resolvedTarget,
          setLastChatIdRef.current,
          selectedAgentRef.current,
        );
        navigateRef.current(
          {
            pathname: buildCurrentSessionPath(resolvedTarget),
            search: locationRef.current.search,
          },
          { replace: true },
        );
      }
    };

    sessionApi.onSessionCreated = (sessionId) => {
      if (!isChatActiveRef.current) return;
      const agentId = selectedAgentRef.current;
      migratePendingSessionSettings(agentId, "new", sessionId);
      migrateTerminalGroup(agentId, "new", sessionId);
      migrateChatSessionPreferences(
        getQueueKey(agentId),
        sessionId,
        selectedBackendRef.current,
      );
      const fromScopeKey = sessionFilesScopeKey(agentId, "new");
      const toScopeKey = sessionFilesScopeKey(agentId, sessionId);
      useCodingTabsStore.getState().migrateScope(fromScopeKey, toScopeKey);
      useFilesSurfaceStore.getState().migrateSession(fromScopeKey, toScopeKey);
      useTerminalSurfaceStore
        .getState()
        .migrateSession(fromScopeKey, toScopeKey);
      try {
        useMessageQueueStore
          .getState()
          .migrateQueue(getQueueKey(agentId), sessionId, agentId);
      } catch {
        // ignore
      }
      lastSessionIdRef.current = sessionId;
      sessionApi.lastActiveChatId = sessionId;
      // Do not persist a temporary local timestamp id. It would otherwise be
      // restored on agent switch and appear as an unknown id in the URL. The
      // real backend UUID is persisted by onSessionIdResolved after the first
      // message is sent.
      if (isLocalTimestampId(sessionId)) {
        removeLastChatIdRef.current(selectedAgentRef.current);
      } else {
        setLastChatIdRef.current(selectedAgentRef.current, sessionId);
        handoverComposerDraft(agentId, sessionId);
      }
      navigateRef.current(
        isLocalTimestampId(sessionId)
          ? buildCurrentBasePath()
          : buildCurrentSessionPath(sessionId),
        { replace: true },
      );
    };

    return () => {
      sessionApi.onSessionIdResolved = null;
      sessionApi.onSessionRemoved = null;
      sessionApi.onSessionSelected = null;
      sessionApi.onSessionCreated = null;
    };
  }, [handoverComposerDraft]);

  // Setup multimodal capabilities tracking via custom hook

  // Refresh chat on Agent changes and start on a blank composer.
  // The store's Agent header changes before effects can replace the old URL.
  // Unmount the old SDK during that render so it cannot fetch the old UUID
  // using the new Agent. The effect below navigates before mounting again.
  useEffect(() => {
    const prevAgent = prevSelectedAgentRef.current;
    if (prevAgent !== selectedAgent && prevAgent !== undefined) {
      // Session ownership has already advanced: sessionApi subscribes to the
      // agent store and claims the new epoch synchronously with the change,
      // so in-flight results owned by the previous agent are stale by now.

      useTurnUsageStore.getState().invalidateTurn();
      // Block the queue sender until the new Agent owns the SDK session.
      setChatLoading(true);

      // Save current chat ID for the agent we're leaving.
      // Skip temporary local timestamp ids — they are not real backend
      // sessions and should not be restored later.
      const currentChatId = lastSessionIdRef.current;
      if (currentChatId && prevAgent && !isLocalTimestampId(currentChatId)) {
        setLastChatId(prevAgent, currentChatId);
      }

      // Deep-link resolution carries an explicit target. Manual switches
      // continue to start on a blank composer without allocating a Chat.
      const resolvedTarget = agentSwitchTarget.current;
      const targetChatId =
        resolvedTarget?.agentId === selectedAgent &&
        resolvedTarget.referenceId === routeChatId
          ? resolvedTarget.chatId
          : undefined;
      agentSwitchTarget.current = null;
      setAgentTransitionTarget({
        agentId: selectedAgent,
        chatId: targetChatId,
      });
      sessionApi.preferredChatId = targetChatId ?? null;
      sessionApi.lastActiveChatId = targetChatId ?? null;
      navigateRef.current(
        targetChatId
          ? `${buildChatPath(targetChatId)}${
              approvalRequestId
                ? `?approval=${encodeURIComponent(approvalRequestId)}`
                : ""
            }`
          : CHAT_BASE_PATH,
        { replace: true },
      );
      // Mark the current session as stale so late-arriving onSessionSelected
      // callbacks from the OLD library instance are suppressed (Bug: after
      // agent switch, old library's in-flight getSession may complete and
      // trigger onSessionSelected for the wrong session).
      staleAutoSelectedIdRef.current = lastSessionIdRef.current;
      lastSessionIdRef.current = null;

      setRefreshKey((prev) => prev + 1);
    }
    // Do not commit this ref yet. Persisting the previous Agent's Chat can
    // trigger an urgent external-store render before the target state above
    // commits; the old ref keeps every consumer gated during that window.
    if (prevAgent === undefined) {
      prevSelectedAgentRef.current = selectedAgent;
    }
  }, [
    selectedAgent,
    setLastChatId,
    getLastChatId,
    agentSwitchTarget,
    approvalRequestId,
  ]);

  useEffect(() => {
    if (
      agentTransitionTarget?.agentId === selectedAgent &&
      agentTransitionTarget.chatId === routeChatId
    ) {
      prevSelectedAgentRef.current = selectedAgent;
      setAgentTransitionTarget(null);
    }
  }, [agentTransitionTarget, routeChatId, selectedAgent]);

  const copyResponse = useCallback(
    async (response: CopyableResponse) => {
      const text = extractCopyableText(response);
      if (!text) return;

      try {
        await copyText(text);
        message.success(t("common.copied"));
      } catch {
        message.error(t("common.copyFailed"));
      }
    },
    [message, t],
  );

  const preparingForkRef = useRef<string | null>(null);
  const forkResponse = useCallback(
    async (response: CopyableResponse) => {
      const owner = sessionApi.getActiveOwner();
      const originChatId = chatIdRef.current;
      const preparationKey = `${owner.agentId}:${owner.generation}:${originChatId}`;
      if (preparingForkRef.current === preparationKey) return;
      let turnId = extractTranscriptTurnId(response);
      if (backendChatId && !turnId) {
        const prepared = sessionApi.getPreparedForkTurnId(
          backendChatId,
          (response.output || []).flatMap((item) => (item.id ? [item.id] : [])),
        );
        if (prepared) {
          preparingForkRef.current = preparationKey;
          const hide = message.loading(t("chat.forkPreparing"), 0);
          try {
            turnId = await prepared;
          } finally {
            hide();
            if (preparingForkRef.current === preparationKey)
              preparingForkRef.current = null;
          }
          if (
            !sessionApi.isActiveOwner(owner) ||
            chatIdRef.current !== originChatId
          )
            return;
        }
      }
      if (!backendChatId || !turnId) {
        message.error(t("chat.forkUnavailable"));
        return;
      }
      {
        try {
          const capability = await chatApi.forkCapability(
            backendChatId,
            turnId,
            selectedAgent,
          );
          if (!capability.can_fork) {
            message.warning(
              capability.reason === "Backend cannot fork"
                ? t("chat.forkUnsupported")
                : capability.reason ===
                  "This turn has no completed native fork boundary"
                ? t("chat.forkBoundaryMissing")
                : capability.reason || t("chat.forkUnavailable"),
            );
            return;
          }
        } catch (error) {
          message.error(error instanceof Error ? error.message : String(error));
          return;
        }
      }
      const confirmation = Modal.confirm({
        title: t("chat.forkTitle"),
        content: t("chat.forkDescription"),
        okText: t("chat.fork"),
        cancelText: t("common.cancel", "Cancel"),
        onOk: async () => {
          confirmation.update({
            cancelButtonProps: { disabled: true },
            keyboard: false,
            maskClosable: false,
          });
          try {
            const forked = await chatApi.forkChat(
              backendChatId,
              turnId,
              selectedAgent,
            );
            confirmation.destroy();
            if (!sessionApi.isActiveOwner(owner)) return;
            sessionApi.registerForkedChat(forked, owner);
            sessionApi.preferredChatId = forked.id;
            sessionApi.lastActiveChatId = forked.id;
            setLastChatId(selectedAgent, forked.id);
            navigate(buildChatPath(forked.id));
            message.success(t("chat.forkCreated"));
            void sessionApi
              .getSessionList()
              .then((sessions) => {
                if (sessionApi.isActiveOwner(owner)) {
                  syncSessionsGlobal(sessions);
                }
              })
              .catch((error) => {
                console.warn("Failed to refresh chats after fork", error);
              });
          } catch (error) {
            try {
              const sessions = await sessionApi.getSessionList();
              if (sessionApi.isActiveOwner(owner)) {
                syncSessionsGlobal(sessions);
              }
            } catch (refreshError) {
              console.warn(
                "Failed to confirm chats after fork error",
                refreshError,
              );
            }
            confirmation.update({
              cancelButtonProps: { disabled: false },
              keyboard: true,
              maskClosable: true,
            });
            message.error(
              error instanceof Error ? error.message : t("chat.forkFailed"),
            );
            throw error;
          }
        },
      });
    },
    [
      backendChatId,
      message,
      navigate,
      selectedAgent,
      setLastChatId,
      t,
      usesQwenPawBackend,
    ],
  );

  const recoverReplayOverflow = useCallback(
    (displayChatId: string, canonicalChatId: string, agentId: string) => {
      replayRecoveryRef.current?.abort();
      const controller = new AbortController();
      replayRecoveryRef.current = controller;

      void waitForChatStatusIdle(canonicalChatId, controller.signal, agentId)
        .then(async (idle) => {
          if (
            !idle ||
            controller.signal.aborted ||
            chatIdRef.current !== displayChatId ||
            selectedAgentRef.current !== agentId ||
            !ownsQueueRef.current
          ) {
            return;
          }
          const recovered = await sessionApi.refreshSession(
            displayChatId,
            controller.signal,
          );
          if (
            !recovered ||
            recovered.generating ||
            controller.signal.aborted ||
            chatIdRef.current !== displayChatId ||
            selectedAgentRef.current !== agentId ||
            !ownsQueueRef.current
          ) {
            return;
          }
          chatRef.current?.messages.setSessionMessages(
            displayChatId,
            (
              transformHistorySessionRef.current?.(displayChatId, recovered) ??
              recovered
            ).messages,
          );
        })
        .catch((error) => {
          if (controller.signal.aborted) return;
          console.error("Failed to recover chat history:", error);
          message.error(
            t("chat.historyLoadFailed", "Failed to load chat history"),
          );
        })
        .finally(() => {
          if (replayRecoveryRef.current === controller) {
            replayRecoveryRef.current = null;
          }
        });
    },
    [message, t],
  );

  const leaveForSetup = useMemoizedFn((path: string) =>
    navigate(path, {
      state: {
        fromChat: location.pathname + location.search,
        fromDraft: getDraftStorageKey(selectedAgent, routeChatId),
        fromAgent: selectedAgent,
      },
    }),
  );
  const openHarnessMarket = useMemoizedFn((plugin?: string) =>
    leaveForSetup(plugin ? installedPluginPath(plugin) : harnessMarketPath),
  );
  const pendingRegeneration = useRef<{
    context: ReturnType<typeof captureRequestContext>;
    owner?: LiveTurnOwner;
    accepted: boolean;
    chatId: string;
    original: RegenerationInput;
    actionId: string;
    identity: ReturnType<typeof sessionApi.getSessionIdentity>;
  }>();
  const regenerateTurn = useMemoizedFn(
    async (turn: string, replace: () => Promise<void>) => {
      const origin = chatIdRef.current;
      const visit = queueVisitRef.current;
      const version = useSessionSwitchStore.getState().version;
      const signal = queueExecutionScopeRef.current.signal;
      const current = () =>
        !signal.aborted &&
        queueVisitRef.current === visit &&
        sessionSwitch.canSubmit(version) &&
        chatIdRef.current === origin;
      if (
        !origin ||
        !backendChatId ||
        !backendReady ||
        backendSaving ||
        !current() ||
        chatLoadingRef.current ||
        regenerationVisit.current === visit
      )
        return;
      regenerationVisit.current = visit;
      const context = captureRequestContext();
      try {
        // Read first: the server refuses a turn that cannot be regenerated,
        // and consent to replace the thread must not be recorded for it.
        const original = await chatApi.getRegenerationInput(
          backendChatId,
          turn,
          selectedAgent,
        );
        if (!current() || chatLoadingRef.current) return;
        if (original.effective_harness !== context.expected_session_backend) {
          void refreshSelection();
          message.warning(t("chat.regenerateChanged"));
          return;
        }
        if (
          !(await admitHarness(
            backendChatId,
            selectedAgent,
            context,
            true,
            current,
            refreshSelection,
            openHarnessMarket,
            message,
          )) ||
          !current() ||
          chatLoadingRef.current
        )
          return;
        const pending: NonNullable<typeof pendingRegeneration.current> = {
          chatId: backendChatId,
          original,
          context,
          accepted: false,
          actionId: createClientMessageId(),
          identity: sessionApi.getSessionIdentity(origin),
        };
        pendingRegeneration.current = pending;
        try {
          // The SDK calls fetch synchronously. Never lend another send the override.
          const replacement = (async () => replace())();
          pendingRegeneration.current = undefined;
          await replacement;
        } finally {
          // The transport can finish before the server releases its run.
          // Retry reads only, never the user's regeneration request.
          for (let attempt = 0; current() && attempt < 3; attempt++) {
            if (
              !(await waitForChatStatusIdle(
                backendChatId,
                signal,
                selectedAgent,
              )) ||
              !current()
            )
              break;
            const history = await sessionApi.refreshSession(origin, signal);
            if (!current()) break;
            if (history && !history.generating) {
              const turns = history.messages.map(responseTurnId);
              const received = turns.includes(
                "delivery_id:" + pending.actionId,
              );
              // A failed replacement leaves the original on the active branch.
              // A shorter stale page is never evidence that the turn vanished.
              if (
                (received ||
                  (turns.includes(turn) &&
                    (!pending.accepted || attempt === 2))) &&
                applyRefreshedHistory(origin, history, undefined, pending)
              ) {
                if (pending.accepted && !received)
                  message.warning(t("chat.regenerateRefresh"));
                break;
              }
            }
            if (attempt === 2) message.warning(t("chat.regenerateRefresh"));
            else await new Promise((resolve) => setTimeout(resolve, 120));
          }
        }
      } catch (error) {
        if (current()) message.error(conflictMessage(error));
      } finally {
        if (regenerationVisit.current === visit)
          regenerationVisit.current = undefined;
      }
    },
  );

  const customFetch = useCallback(
    async (
      data: {
        input?: Array<Record<string, unknown>>;
        signal?: AbortSignal;
        submission?: IAgentScopeRuntimeWebUISubmissionContext;
        chatSessionId?: string;
        clientRequestId?: string;
        runId?: string;
      } & Partial<
        Pick<
          IAgentScopeRuntimeWebUIInputData,
          | "session_id"
          | "user_id"
          | "channel"
          | "agent_id"
          | "context"
          | "biz_params"
        >
      >,
    ): Promise<Response> => {
      const pending = pendingRegeneration.current;
      const sdkInput = data.input?.[data.input.length - 1];
      // The SDK labels handleReplace as a direct submission without a run ID.
      // Regular sends have their own submission context and must keep it.
      const isRegeneration =
        pending &&
        data.submission?.source === "direct" &&
        !data.runId &&
        !data.clientRequestId &&
        (data.chatSessionId === pending.chatId ||
          resolveBackendChatId(data.chatSessionId) === pending.chatId);
      if (isRegeneration) {
        const { original, identity, actionId } = pending;
        data = {
          ...data,
          input: [{ role: "user", type: "message", content: original.content }],
          session_id: identity.sessionId,
          user_id: identity.userId,
          channel: identity.channel,
          agent_id: selectedAgent,
          clientRequestId: actionId,
          context: {
            ...pending.context,
            qwenpaw_regenerate_from: original.client_message_id ?? {
              message_id: original.message_id,
            },
            delivery_id: actionId,
          },
        };
      }
      if (!data.input?.length) {
        throw new Error(
          "Chat submission has no input; wait for session history to load",
        );
      }
      const { [DIRECT_SUBMISSION]: takeSubmission, ...context } =
        (data.context ?? {}) as DirectSubmissionContext;
      const submission = takeSubmission?.();
      const switchVersion =
        submission?.switchVersion ?? useSessionSwitchStore.getState().version;
      const assertCurrentSubmission = () => {
        if (data.signal?.aborted || !sessionSwitch.canSubmit(switchVersion)) {
          throw new DOMException("Chat submission superseded", "AbortError");
        }
      };
      assertCurrentSubmission();
      const transportData = { ...data, context };
      pendingFallbackEventsRef.current = [];
      pendingFallbackEventKeysRef.current.clear();
      pendingMediaOmittedRef.current = null;
      // Snapshot legacy state before the first await. SDK 1.2 supplies the
      // immutable submission route in data for direct and queued sends.
      const fallbackLocalChatId =
        data.chatSessionId ||
        data.session_id ||
        chatIdRef.current ||
        sessionApi.lastActiveChatId;
      const fallbackIdentity = sessionApi.getSessionIdentity(
        fallbackLocalChatId || undefined,
      );
      const expectedChatId = resolveBackendChatId(
        fallbackLocalChatId || undefined,
      );
      const entrySnapshot = resolveChatRequestSnapshot(
        transportData,
        fallbackIdentity,
        {},
        selectedAgent,
      );
      // Every turn goes through this fetch, including the SDK's own regenerate.
      // Clear only this session: another session may still have a stopped turn.
      clearTurnStopped(entrySnapshot.sessionId);
      const syncState = activeRunSyncRef.current;
      if (
        syncState.key === `${entrySnapshot.agentId}:${fallbackLocalChatId}` &&
        syncState.visit === queueVisitRef.current
      ) {
        syncState.recovery = { attempts: 0, notified: false };
        syncState.resumeAttempted = false;
      }
      // Only a message from the queue follows its chat. Neither a caller's
      // context nor an extension says so.
      const queued = data.submission?.source === "host-queue";
      const approvalAtSubmission =
        typeof entrySnapshot.context.approval_level === "string"
          ? normalizeLevel(entrySnapshot.context.approval_level)
          : sessionApprovalLevelRef.current ?? runningConfigApprovalLevel;
      const controlsAtSubmission =
        entrySnapshot.context.backend_controls ??
        (useSessionControls ? undefined : { ...backendControlsRef.current });
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        ...buildAuthHeaders(),
      };
      if (entrySnapshot.agentId) {
        headers["X-Agent-Id"] = entrySnapshot.agentId;
      }

      const submissionVisit = queueVisitRef.current;
      const sdkMessages = fallbackLocalChatId
        ? chatRef.current?.messages.getSessionMessages(fallbackLocalChatId) ??
          []
        : [];
      const owner = captureLiveTurn(
        sdkMessages,
        sdkInput,
        data.clientRequestId || data.submission?.queueItemId,
        submissionVisit,
      );
      if (isRegeneration) pending.owner = owner;
      if (owner && fallbackLocalChatId === chatIdRef.current) {
        // A rejected model gate still leaves a local pair to navigate to.
        historyMessageWindow.setReturnToLatest(fallbackLocalChatId, () =>
          restoreLatestHistory(true),
        );
      }

      if (usesQwenPawBackend) {
        const activeModels = await loadSessionModel(entrySnapshot.agentId, {
          sessionId: fallbackLocalChatId || "new",
          chatId: expectedChatId,
        }).catch(() => null);
        assertCurrentSubmission();
        if (
          !activeModels?.active_llm?.provider_id ||
          !activeModels?.active_llm?.model
        ) {
          // A queued message runs as its chat is set by now. Another tab may
          // have moved the chat to a Harness that needs no model of ours.
          const moved =
            queued &&
            sessionControls &&
            !!expectedChatId &&
            (await chatApi
              .getChatHarness(expectedChatId, entrySnapshot.agentId)
              .then(
                (view) =>
                  !!view.effective_harness &&
                  !requiresQwenPawModel(view.effective_harness),
                () => false,
              ));
          assertCurrentSubmission();
          if (!moved) {
            setShowModelPrompt(true);
            return buildModelError();
          }
          void refreshSelection();
        }
      }

      if (
        owner &&
        queueVisitRef.current === submissionVisit &&
        fallbackLocalChatId === chatIdRef.current
      ) {
        restoreLatestHistory();
      }

      const { input = [], biz_params } = data;
      const session: SessionInfo = input[input.length - 1]?.session || {};
      const lastInput = input.slice(-1);
      const lastMsg = lastInput[0];
      const clientMessageId =
        lastMsg?.role === "user"
          ? data.clientRequestId ||
            data.submission?.queueItemId ||
            createClientMessageId()
          : undefined;
      if (owner) owner.receipt = clientMessageId;
      const rewrittenLastMsg: Record<string, unknown> | undefined = lastMsg
        ? clientMessageId
          ? attachClientMessageId(lastMsg, clientMessageId)
          : lastMsg
        : undefined;
      const rewrittenInput: Array<Record<string, unknown>> =
        rewrittenLastMsg?.content && Array.isArray(rewrittenLastMsg.content)
          ? [
              {
                ...rewrittenLastMsg,
                content: rewrittenLastMsg.content.map(normalizeContentUrls),
              },
            ]
          : rewrittenLastMsg
          ? [rewrittenLastMsg]
          : [];

      // Keep the receipt identity on the SDK's visible user card as well as
      // the wire request. Regenerate targets this identity, never text.
      if (!isRegeneration && clientMessageId && fallbackLocalChatId) {
        const api = chatRef.current?.messages;
        const users = api
          ?.getSessionMessages(fallbackLocalChatId)
          .filter((entry) => entry.role === "user");
        const user = users?.[users.length - 1];
        if (api && user) {
          api.updateMessage(
            {
              ...user,
              cards: (user.cards || []).map((card) =>
                card.code === "AgentScopeRuntimeRequestCard"
                  ? {
                      ...card,
                      data: {
                        ...card.data,
                        input: card.data.input.map(
                          (entry: Record<string, unknown>) =>
                            attachClientMessageId(entry, clientMessageId),
                        ),
                      },
                    }
                  : card,
              ),
            },
            fallbackLocalChatId,
          );
        }
      }

      const requestSnapshot = resolveChatRequestSnapshot(
        transportData,
        fallbackIdentity,
        session,
        selectedAgent,
      );
      const usageTurn = useTurnUsageStore
        .getState()
        .beginTurn(requestSnapshot.agentId, requestSnapshot.sessionId);
      let requestBody: Record<string, unknown> = {
        input: rewrittenInput,
        user_id: requestSnapshot.userId || DEFAULT_USER_ID,
        channel: requestSnapshot.channel || DEFAULT_CHANNEL,
        stream: true,
        ...chatRequestOptions(requestSnapshot.context, biz_params),
        session_id: getSubmissionSessionId(
          biz_params,
          requestSnapshot.sessionId,
        ),
      };

      requestBody = applyChatPayloadTransforms(
        requestBody,
        requestSnapshot.agentId,
        clientMessageId,
        extLists[ChatList.requestPayloadTransforms],
        {
          ...entrySnapshot.context,
          follows_chat_selection: queued || undefined,
          ...(usesQwenPawBackend
            ? { approval_level: approvalAtSubmission }
            : { backend_controls: controlsAtSubmission }),
        },
      );
      const projectSessionId =
        fallbackLocalChatId ?? String(requestBody.session_id || "new");
      const pendingRequest = withPendingSessionSettings(
        requestBody,
        requestSnapshot.agentId,
        projectSessionId,
      );
      requestBody = pendingRequest.requestBody;
      const appliedProjectDir = pendingRequest.projectDir ?? null;

      assertCurrentSubmission();
      // The SDK's ordinary sender may have no Run handle. A running status
      // during this POST belongs to us. Resuming it would abort the original
      // request before the SDK can acknowledge and consume its draft.
      const currentSync = activeRunSyncRef.current;
      const priorRunId = currentSync.runId;
      const tracksSubmission =
        currentSync.key === `${entrySnapshot.agentId}:${fallbackLocalChatId}` &&
        currentSync.visit === queueVisitRef.current;
      if (tracksSubmission) {
        currentSync.executionRevision += 1;
        currentSync.awaitingHeaders += 1;
      }
      let response: Response;
      try {
        response = await fetch(getApiUrl("/console/chat"), {
          method: "POST",
          headers,
          body: JSON.stringify(
            bindChatSubmission(
              requestBody,
              fallbackIdentity.sessionId,
              expectedChatId,
              submission?.privateReplyId,
              submission?.question,
            ),
          ),
          signal: data.signal,
        });
      } finally {
        if (tracksSubmission) currentSync.awaitingHeaders -= 1;
      }

      const runId = response.headers?.get("X-QwenPaw-Run-Id");
      const runState = activeRunSyncRef.current;
      if (
        runId &&
        runState.runId === priorRunId &&
        runState.key === `${requestSnapshot.agentId}:${fallbackLocalChatId}`
      ) {
        runState.runId = runId;
      }
      const localIdToResolve = fallbackLocalChatId;
      if (isRegeneration) pending.accepted = response.ok;
      // A chat without session controls passes every response on, as before.
      if (sessionControls && response.status === 409) {
        const conflict = new ApiError(409, await response.text());
        if (queueVisitRef.current === submissionVisit) void refreshSelection();
        const reason = conflictMessage(conflict);
        // The SDK shows nothing for a rejected send. Regeneration reports
        // its own failure.
        if (!isRegeneration) message.error(reason);
        throw new Error(reason);
      }
      // The first message has saved the chat's choice. It is read now, so that
      // the chat is no draft by the time its model can be changed.
      if (
        response.ok &&
        sessionControls &&
        backendDraft &&
        queueVisitRef.current === submissionVisit
      )
        void refreshSelection();
      if (response.ok && projectSessionId) {
        setPendingThinking(requestSnapshot.agentId, projectSessionId, null);
      }
      if (response.ok && localIdToResolve) {
        if (appliedProjectDir && projectSessionId) {
          setPendingProjectDirectory(
            requestSnapshot.agentId,
            projectSessionId,
            null,
          );
          notifyProjectDirectoryChanged(
            {
              kind: "session",
              agentId: requestSnapshot.agentId,
              sessionId: projectSessionId,
            },
            { preserveTabs: true },
          );
        }
        sessionApi.invalidateConvertedCache(
          sessionApi.getRealIdForSession(localIdToResolve) || localIdToResolve,
        );
        sessionApi.triggerResolve(localIdToResolve);
      }

      return wrapChatResponseUsageStream(
        batchLiveChatDeltas(
          wrapReplayFastForward(response, 0, () => {
            if (fallbackLocalChatId) {
              recoverReplayOverflow(
                fallbackLocalChatId,
                sessionApi.getRealIdForSession(fallbackLocalChatId) ||
                  fallbackLocalChatId,
                requestSnapshot.agentId,
              );
            }
          }),
          data.signal,
        ),
        chatRef,
        usageTurn,
        usesQwenPawBackend
          ? () => document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT))
          : undefined,
      );
    },
    [
      extLists,
      selectedAgent,
      runningConfigApprovalLevel,
      usesQwenPawBackend,
      recoverReplayOverflow,
      restoreLatestHistory,
      refreshSelection,
      backendDraft,
      sessionControls,
      useSessionControls,
      message,
    ],
  );

  const uploadAttachment = useCallback(
    async (file: File, agentId?: string) => {
      try {
        // Warn when model has no multimodal support
        if (usesQwenPawBackend && !multimodalCaps.supportsMultimodal) {
          message.warning(t("chat.attachments.multimodalWarning"));
        } else if (
          multimodalCaps.supportsImage &&
          !multimodalCaps.supportsVideo &&
          !file.type.startsWith("image/")
        ) {
          // Warn (not block) when only image is supported
          message.warning(t("chat.attachments.imageOnlyWarning"));
        }
        const sizeMb = file.size / 1024 / 1024;
        const uploadLimit = useUploadLimitStore.getState().uploadMaxSizeMb;
        if (uploadLimit !== null && sizeMb > uploadLimit) {
          throw new Error(
            t("chat.attachments.fileSizeExceeded", {
              limit: uploadLimit,
              size: sizeMb.toFixed(2),
            }),
          );
        }

        const { url } = await chatApi.uploadFile(file, agentId);
        return {
          uid: url,
          name: file.name,
          url: chatApi.filePreviewUrl(url),
          type: file.type,
          size: file.size,
        };
      } catch (error) {
        message.error(
          error instanceof Error ? error.message : t("workspace.uploadFailed"),
        );
        throw error;
      }
    },
    [message, multimodalCaps, t, usesQwenPawBackend],
  );

  const handleFileUpload = useCallback(
    async (options: {
      file: File;
      onSuccess: (body: { url?: string; thumbUrl?: string }) => void;
      onError?: (e: Error) => void;
      onProgress?: (e: { percent?: number }) => void;
    }) => {
      const { file, onSuccess, onError, onProgress } = options;
      try {
        const uploaded = await uploadAttachment(file);
        onProgress?.({ percent: 100 });
        onSuccess({ url: uploaded.url });
      } catch (error) {
        onError?.(error instanceof Error ? error : new Error(String(error)));
      }
    },
    [uploadAttachment],
  );

  const uploadDraftFiles = useCallback(
    async (id: string, files: File[]) => {
      const store = useMessageQueueStore.getState();
      const draft = store
        .getQueue(queueKey)
        .find((item) => item.id === id && item.status === "draft");
      if (!draft) return;
      // A concurrent Send sees the draft before or after this selection, never half of it.
      await withSendLock(
        draft.clientMessageId ?? id,
        async () => {
          const uploaded: QueueAttachment[] = [];
          for (const file of files) {
            store.loadFromStorage(queueKey);
            if (
              !store
                .getQueue(queueKey)
                .some((entry) => entry.id === id && entry.status === "draft")
            )
              return;
            try {
              uploaded.push(
                await uploadAttachment(file, draft.agentId || selectedAgent),
              );
            } catch {
              // uploadAttachment reports this file's error. The remaining files still belong to the draft.
            }
          }
          if (uploaded.length)
            store.editDraft(queueKey, id, (current) => ({
              attachments: [...(current.attachments ?? []), ...uploaded],
            }));
        },
        { ifAvailable: false },
      );
    },
    [queueKey, selectedAgent, uploadAttachment],
  );

  const removeDraftFile = useCallback(
    (id: string, file: QueueAttachment) => {
      useMessageQueueStore
        .getState()
        .editDraft(queueKey, id, ({ attachments = [] }) => {
          const index = attachments.findIndex(
            (entry) => entry.url === file.url && entry.name === file.name,
          );
          if (index < 0) return;
          return { attachments: attachments.filter((_, i) => i !== index) };
        });
    },
    [queueKey],
  );

  const chatMessagesAreaRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const requestedSession = pendingLatestScrollRef.current;
    if (historyViewActive || !requestedSession) return;
    pendingLatestScrollRef.current = undefined;
    if (requestedSession !== chatId) return;
    const root = chatMessagesAreaRef.current;
    const scroller = root && getMessageScroller(root);
    if (!scroller) return;
    // The SDK list is reversed; its newest edge is scrollTop zero.
    scroller.scrollTop = scroller.className.includes("bubble-list-order-desc")
      ? 0
      : scroller.scrollHeight;
  }, [chatId, historyViewActive]);
  const historyLoadRef = useRef<Promise<void> | null>(null);
  const historyLoadAbortRef = useRef<AbortController | null>(null);
  const historyLoadFailedRef = useRef(false);
  const historyLoadSessionRef = useRef(chatId);
  const replayRecoveryRef = useRef<AbortController | null>(null);
  const [historyLoadFailed, setHistoryLoadFailed] = useState(false);
  historyLoadSessionRef.current = chatId;

  useEffect(() => {
    historyLoadAbortRef.current?.abort();
    historyLoadAbortRef.current = null;
    historyLoadRef.current = null;
    historyLoadFailedRef.current = false;
    replayRecoveryRef.current?.abort();
    replayRecoveryRef.current = null;

    latestViewRef.current = false;
    historyMessageWindow.end();
    setHistoryViewActive(false);
    setHistoryLoadFailed(false);
    return () => {
      historyLoadAbortRef.current?.abort();
      replayRecoveryRef.current?.abort();
    };
  }, [chatId, selectedAgent]);

  const navigateToHistoryUserMessage = useCallback(
    (
      entry: {
        messageId: string;
        preview: string;
        createdAt: string;
        anchor: string;
      },
      mode: HistoryNavigationMode = "replace",
      fill = false,
    ) => {
      const sessionId = chatIdRef.current;
      if (!sessionId) return;
      if (mode === "append-newer" && historyLoadRef.current) return;
      if (
        mode === "append-newer" &&
        historyMessageWindow.getSnapshot()?.newerLoadFailed
      )
        return;
      const boundaryMessage =
        mode === "append-newer"
          ? (historyMessageWindow.getSnapshot()?.turnRows ?? [])
              .flat()
              .reverse()
              .find((item) => item.role === "user")
          : undefined;
      const boundaryMessageId = boundaryMessage?.id;
      const pagingId = historyPagingId(boundaryMessage);
      if (mode === "append-newer" && !pagingId) return;
      historyMessageWindow.setNewerLoadFailed(sessionId, false);
      historyLoadAbortRef.current?.abort();
      const controller = new AbortController();
      historyLoadAbortRef.current = controller;
      historyFillRef.current = fill;
      if (!historyMessageWindow.getSnapshot()) {
        sessionApi.syncVisibleHistory(
          sessionId,
          chatRef.current?.messages.getSessionMessages(sessionId) ?? [],
        );
      }
      historyMessageWindow.setLoading(sessionId, true);
      const isLatestTarget =
        historyMessageWindow.getSnapshot()?.userMessages.slice(-1)[0]
          ?.messageId === entry.messageId;
      const load = sessionApi
        .loadHistoryAtAnchor(
          sessionId,
          entry.anchor,
          mode === "append-newer" ? pagingId : entry.messageId,
          controller.signal,
          mode,
          isLatestTarget,
        )
        .then(({ messages, noMore, pendingForwardFill }) => {
          if (controller.signal.aborted || chatIdRef.current !== sessionId) {
            return;
          }
          if (mode === "append-newer" && messages.length === 0) {
            historyMessageWindow.setCanLoadNewer(sessionId, false);
            return;
          }
          // Only the latest range is known to end the transcript.
          const browsing = sessionApi.isBrowsingHistory(sessionId);
          if (mode === "replace")
            historyMessageWindow.setCanLoadNewer(sessionId, browsing);
          if (!historyMessageWindow.getSnapshot()) {
            const messagesApi = chatRef.current?.messages;
            if (messagesApi) {
              const isRunning = runtimeLoadingBridgeRef.current?.getLoading?.();
              latestViewRef.current = false;
              const session = transformHistorySessionRef.current?.(
                sessionId,
                {
                  id: sessionId,
                  name: sessionId,
                  messages,
                  historyPage: { has_more: !noMore },
                } as IAgentScopeRuntimeWebUISession,
                undefined,
                true,
              );
              if (session && historyMessageWindow.getSnapshot()) {
                if (mode === "replace")
                  historyMessageWindow.setCanLoadNewer(sessionId, browsing);
                // Keep the response card owned by the active stream mounted.
                messagesApi.setSessionMessages(
                  sessionId,
                  isRunning
                    ? [
                        ...session.messages,
                        ...messagesApi
                          .getSessionMessages(sessionId)
                          .filter(
                            (item) =>
                              !session.messages.some(
                                (kept) => kept.id === item.id,
                              ),
                          ),
                      ]
                    : session.messages,
                );
                return;
              }
              messagesApi.setSessionMessages(
                sessionId,
                mergeHistoryMessages(
                  messages,
                  messagesApi.getSessionMessages(sessionId),
                ),
              );
            }
            return;
          }
          const allTurnRows =
            mode === "append-newer"
              ? splitHistoryMessagesIntoTurnRows(
                  mergeHistoryMessages(
                    (historyMessageWindow.getSnapshot()?.turnRows ?? []).flat(),
                    messages,
                  ),
                )
              : splitHistoryMessagesIntoTurnRows(messages);
          const currentWindow = historyMessageWindow.getSnapshot();
          const protectedMessageId =
            currentWindow?.activeMessageId ?? boundaryMessageId;
          const protectedIndex = protectedMessageId
            ? allTurnRows.findIndex((row) =>
                row.some((item) => item.id === protectedMessageId),
              )
            : -1;
          const protectedRows =
            protectedIndex >= 0 ? allTurnRows.length - protectedIndex : 1;
          const turnRows = boundHistoryRows(
            allTurnRows,
            "newest",
            mode === "append-newer"
              ? Math.max(
                  splitHistoryMessagesIntoTurnRows(messages).length + 1,
                  protectedRows,
                )
              : 1,
          );

          historyMessageWindow.setTurnRows(
            sessionId,
            turnRows,
            mode === "append-newer" && currentWindow
              ? currentWindow.canLoadOlder ||
                  turnRows.length < allTurnRows.length
              : !noMore,
            pendingForwardFill,
            mode === "append-newer"
              ? currentWindow?.olderContinuation
              : undefined,
          );
        })
        .catch((error) => {
          if (
            controller.signal.aborted ||
            chatIdRef.current !== sessionId ||
            (error instanceof DOMException && error.name === "AbortError")
          ) {
            return;
          }
          if (mode === "append-newer") {
            historyMessageWindow.setNewerLoadFailed(sessionId, true);
            return;
          }
          message.error(
            t("chat.historyNavigationFailed", "Failed to locate message"),
          );
        })
        .finally(() => {
          const ownsLoad = historyLoadRef.current === load;
          if (ownsLoad) {
            historyLoadRef.current = null;
          }
          if (historyLoadAbortRef.current === controller) {
            historyLoadAbortRef.current = null;
          }
          if (ownsLoad) {
            historyMessageWindow.setLoading(sessionId, false);
          }
        });
      historyLoadRef.current = load;
    },
    [message, t],
  );

  const cancelPendingHistoryInteraction = useCallback(() => {
    historyLoadAbortRef.current?.abort();
  }, []);

  const loadOlderHistory = useCallback(
    (target: HTMLElement, accumulate = false) => {
      const sessionId = chatIdRef.current;
      if (!sessionId || historyLoadRef.current || historyLoadFailedRef.current)
        return;
      const snapshot = historyMessageWindow.getSnapshot();
      const cursor = snapshot?.olderContinuation;
      const continuation =
        cursor &&
        snapshot.turnRows.some((row) =>
          row.some((item) => item.id === cursor.id),
        )
          ? cursor.before
          : undefined;
      const user =
        snapshot && !continuation
          ? olderBoundary(snapshot.turnRows)
          : undefined;
      const beforeMessageId = historyPagingId(user);
      if (
        user &&
        !beforeMessageId &&
        (!snapshot?.canLoadOlder || (user as { history?: boolean }).history)
      )
        return;
      const messagesApi = chatRef.current?.messages;
      if (!messagesApi) return;
      // During a route switch, getMessages() can still belong to the old chat.
      const visibleHistory = messagesApi.getSessionMessages(sessionId);
      if (!snapshot) {
        sessionApi.syncVisibleHistory(sessionId, visibleHistory);
      }
      const controller = new AbortController();
      historyLoadAbortRef.current = controller;
      historyFillRef.current = accumulate;
      historyMessageWindow.setLoading(sessionId, true);
      setHistoryLoadFailed(false);
      const load = sessionApi
        .loadOlderHistory(
          sessionId,
          controller.signal,
          accumulate,
          beforeMessageId,
          ...(continuation ? [continuation] : []),
        )
        .then(({ messages, pageMessages, noMore, nextBefore }) => {
          if (
            controller.signal.aborted ||
            historyLoadSessionRef.current !== sessionId
          )
            return;
          const current = historyMessageWindow.getSnapshot();
          const prefix = pageMessages ?? messages;
          if (!prefix.length) {
            if (current)
              historyMessageWindow.setTurnRows(
                sessionId,
                current.turnRows,
                !noMore,
                current.pendingForwardFill,
                current.olderContinuation,
              );
            return;
          }
          const live = messagesApi.getSessionMessages(sessionId);
          const existing = current?.turnRows.flat() ?? live;
          const sync = activeRunSyncRef.current;
          const pending = sync.disconnected;
          const running = runtimeLoadingBridgeRef.current?.getLoading?.();
          const eligible =
            pending &&
            !running &&
            pending.revision === sync.executionRevision &&
            pending.writer.owner.visit === queueVisitRef.current;
          const merged = mergeHistoryMessages(prefix, existing, "prepend");
          const recovered =
            eligible &&
            sessionApi.confirmDisconnectedHistory(
              sessionId,
              live,
              merged,
              pending.writer,
            );
          const tail = merged[merged.length - 1];
          const newer = Boolean(
            recovered && tail && responseTurnId(tail) !== pending.latest,
          );
          if (recovered) {
            sync.disconnected = undefined;
            sync.executionRevision++;
            sync.sawRunning = false;
            sync.resumeAttempted = false;
            sync.recovery = { attempts: 0, notified: false };
          }
          const all = splitHistoryMessagesIntoTurnRows(merged);
          const boundary = current?.turnRows[0]?.[0];
          const keep = boundary
            ? all.findIndex((row) => row.some((m) => m.id === boundary.id)) + 1
            : 0;
          const turnRows = boundHistoryRows(
            all,
            "oldest",
            Math.max(keep, splitHistoryMessagesIntoTurnRows(prefix).length + 1),
          );
          const owner = partialPageOwner(prefix[0], turnRows);
          const olderContinuation =
            nextBefore && owner ? { id: owner, before: nextBefore } : undefined;
          const trimmed = turnRows.length < all.length;
          if (current) {
            historyMessageWindow.setTurnRows(
              sessionId,
              turnRows,
              !noMore,
              current.pendingForwardFill,
              olderContinuation,
            );
            if (recovered) {
              messagesApi.setSessionMessages(sessionId, [
                createHistoryMessageWindowCard(sessionId),
              ]);
              historyMessageWindow.setReturnToLatest(
                sessionId,
                newer ? () => restoreLatestHistory(true) : undefined,
              );
              historyMessageWindow.setCanLoadNewer(sessionId, newer || trimmed);
            } else if (trimmed)
              historyMessageWindow.setCanLoadNewer(sessionId, true);
            return;
          }
          const retainLive =
            !recovered &&
            (running ||
              hasPendingLiveTurn(live) ||
              live.some((m) => !(m as { history?: boolean }).history));
          const anchor = hasReaderLeftLatest(target)
            ? captureMessageScrollAnchor(target)
            : null;
          historyMessageWindow.begin({
            sessionId,
            liveVisit: queueVisitRef.current,
            turnRows,
            focusOnMount: target.contains(document.activeElement),
            initialScrollAnchor: anchor
              ? { ...anchor, id: historyAnchorId(anchor.id, live, merged) }
              : undefined,
            canLoadOlder: !noMore,
            canLoadNewer:
              trimmed || newer ? true : recovered ? false : undefined,
            olderContinuation,
            livePending: Boolean(
              running || (!recovered && hasPendingLiveTurn(live)),
            ),
            onLoadOlder: loadOlderHistory,
            onFillOlder: (scroll) => loadOlderHistory(scroll, true),
            onNavigateToUserMessage: navigateToHistoryUserMessage,
            onCancelPending: cancelPendingHistoryInteraction,
            onReturnToLatest:
              retainLive || newer
                ? () => restoreLatestHistory(true)
                : undefined,
          });
          messagesApi.setSessionMessages(sessionId, [
            createHistoryMessageWindowCard(sessionId),
            ...(retainLive ? live : []),
          ]);
          setHistoryViewActive(true);
        })
        .catch((error) => {
          if (
            controller.signal.aborted ||
            historyLoadSessionRef.current !== sessionId ||
            (error instanceof DOMException && error.name === "AbortError")
          ) {
            return;
          }
          historyLoadFailedRef.current = true;
          setHistoryLoadFailed(true);
        })
        .finally(() => {
          const ownsLoad = historyLoadRef.current === load;
          if (ownsLoad) {
            historyLoadRef.current = null;
          }
          if (historyLoadAbortRef.current === controller) {
            historyLoadAbortRef.current = null;
          }
          if (ownsLoad) historyMessageWindow.setLoading(sessionId, false);
        });
      historyLoadRef.current = load;
    },
    [
      chatId,
      cancelPendingHistoryInteraction,
      hasReaderLeftLatest,
      navigateToHistoryUserMessage,
      restoreLatestHistory,
    ],
  );

  transformHistorySessionRef.current = (
    requestedId,
    session,
    disconnectedWriter,
    directory = false,
  ) => {
    const visibleSessionId = chatIdRef.current;
    if (
      !visibleSessionId ||
      sessionApi.getEffectiveSessionId(requestedId, null) !==
        sessionApi.getEffectiveSessionId(visibleSessionId, null)
    ) {
      return session;
    }
    const previous =
      chatRef.current?.messages.getSessionMessages(visibleSessionId) ?? [];
    const messages = reconcileHistorySnapshot(
      previous,
      session.messages,
      true,
      disconnectedWriter,
    );
    if (!session.messages.length) return { ...session, messages };
    const page = (
      session as {
        historyPage?: { has_more?: boolean; next_before?: string | null };
      }
    ).historyPage;
    const current = historyMessageWindow.getSnapshot();
    const scroller =
      !current && chatMessagesAreaRef.current
        ? getMessageScroller(chatMessagesAreaRef.current)
        : null;
    const initialScrollAnchor =
      scroller && hasReaderLeftLatest(scroller)
        ? captureMessageScrollAnchor(scroller) ?? undefined
        : undefined;
    const retained =
      !directory &&
      page?.has_more &&
      initialScrollAnchor &&
      !sessionApi.isBrowsingHistory(requestedId)
        ? retainReadingWindow(previous, messages, initialScrollAnchor)
        : undefined;
    if (
      !current &&
      (latestViewRef.current || session.generating) &&
      !retained
    ) {
      setHistoryViewActive(false);
      return { ...session, messages };
    }
    const projected = {
      ...session,
      messages: [createHistoryMessageWindowCard(visibleSessionId), ...messages],
    };
    if (
      current &&
      (sessionApi.isBrowsingHistory(requestedId) ||
        current.onReturnToLatest ||
        current.initialScrollAnchor ||
        current.loading)
    ) {
      const confirmed = current.turnRows.map((row) =>
        row.map((m) =>
          confirmHistoryResponse(
            m,
            previous,
            messages,
            queueVisitRef.current,
            disconnectedWriter,
          ),
        ),
      );
      if (
        confirmed.some((row, i) =>
          row.some((m, j) => m !== current.turnRows[i][j]),
        )
      ) {
        historyMessageWindow.setTurnRows(
          visibleSessionId,
          confirmed,
          current.canLoadOlder,
          current.pendingForwardFill,
          current.olderContinuation,
        );
      }
      const tail = current.turnRows[current.turnRows.length - 1]?.slice(-1)[0];
      const last = messages[messages.length - 1];
      const advanced = Boolean(last && last.id !== tail?.id);
      if (advanced || session.generating || hasPendingLiveTurn(messages)) {
        historyMessageWindow.setCanLoadNewer(visibleSessionId, true);
        historyMessageWindow.setReturnToLatest(visibleSessionId, () =>
          restoreLatestHistory(true),
        );
      }
      return projected;
    }
    const turnRows =
      retained?.turnRows ??
      splitHistoryMessagesIntoTurnRows(directory ? session.messages : messages);
    if (!turnRows.length) return session;
    if (retained) historyLoadAbortRef.current?.abort();
    historyMessageWindow.begin({
      sessionId: visibleSessionId,
      liveVisit: queueVisitRef.current,
      turnRows,
      initialScrollAnchor,
      canLoadOlder: Boolean(page?.has_more),
      canLoadNewer: retained?.canLoadNewer,
      livePending: Boolean(session.generating || hasPendingLiveTurn(messages)),
      olderContinuation:
        retained?.partialId && page?.next_before
          ? { id: retained.partialId, before: page.next_before }
          : undefined,
      userMessages: [],
      onLoadOlder: loadOlderHistory,
      onFillOlder: (target) => loadOlderHistory(target, true),
      onNavigateToUserMessage: navigateToHistoryUserMessage,
      onCancelPending: cancelPendingHistoryInteraction,
      onReturnToLatest:
        session.generating ||
        retained?.canLoadNewer ||
        runtimeLoadingBridgeRef.current?.getLoading?.() ||
        hasPendingLiveTurn(messages)
          ? () => restoreLatestHistory(true)
          : undefined,
    });
    historyMessageWindow.setLoading(visibleSessionId, false);
    setHistoryViewActive(true);
    return projected;
  };

  const handleHistoryScroll = useCallback(
    (event: React.UIEvent<HTMLDivElement>) => {
      if (historyMessageWindow.getSnapshot()) return;
      const target = event.target;
      const oldestLoadedMessage = chatRef.current?.messages.getMessages()?.[0];
      const oldestLoadedElement = oldestLoadedMessage?.id
        ? document.getElementById(oldestLoadedMessage.id)
        : null;
      if (
        !(target instanceof HTMLElement) ||
        target.scrollHeight <= target.clientHeight ||
        !isOldestLoadedMessageVisible(target, oldestLoadedElement) ||
        historyLoadRef.current
      ) {
        return;
      }
      // Following the newest message also emits scroll events. They extend the
      // latest page. Only a reader who left it browses history.
      loadOlderHistory(target, !hasReaderLeftLatest(target));
    },
    [hasReaderLeftLatest, loadOlderHistory],
  );

  useEffect(() => {
    const root = chatMessagesAreaRef.current;
    if (!root || !chatId || isSessionTransition || historyViewActive) {
      return undefined;
    }

    let frame = 0;
    const check = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const target = getMessageScroller(root);
        if (target && needsHistoryFill(target) && !historyLoadRef.current) {
          loadOlderHistory(target, true);
        }
      });
    };
    const mutationObserver = new MutationObserver(check);
    mutationObserver.observe(root, { childList: true, subtree: true });
    const resizeObserver = new ResizeObserver(check);
    resizeObserver.observe(root);
    check();

    return () => {
      cancelAnimationFrame(frame);
      mutationObserver.disconnect();
      resizeObserver.disconnect();
    };
  }, [chatId, historyViewActive, isSessionTransition, loadOlderHistory]);

  useLayoutEffect(() => {
    const root = chatMessagesAreaRef.current;
    if (!root) return;

    let active = true;
    const measure = () => {
      if (!active) return;
      const bottom = root.querySelector<HTMLElement>(
        '[class$="-sender-content-bottom"]',
      );
      const prefix = bottom?.querySelector<HTMLElement>(
        '[class$="-sender-prefix"]',
      );
      const actions = bottom?.querySelector<HTMLElement>(
        '[class$="-sender-actions-list"]',
      );
      if (!bottom || !prefix || !actions) return;

      // Measure a non-interactive DOM copy, never the visible toolbar.
      const measurement = document.createElement("div");
      measurement.className = styles.composerMeasurement;
      measurement.setAttribute("aria-hidden", "true");
      measurement.inert = true;
      const measuredBottom = bottom.cloneNode(true) as HTMLElement;
      measuredBottom.removeAttribute("data-composer-overflow");
      measurement.append(measuredBottom);
      measuredBottom
        .querySelectorAll("[id]")
        .forEach((node) => node.removeAttribute("id"));
      measuredBottom
        .querySelectorAll<HTMLElement>(COMPOSER_ITEM_SELECTOR)
        .forEach((element) => {
          element.style.removeProperty("width");
          element.dataset.composerResizing = "false";
        });
      root.append(measurement);
      try {
        const items = Array.from(
          measuredBottom.querySelectorAll<HTMLElement>(COMPOSER_ITEM_SELECTOR),
        ).map((element, index) => {
          const id = element.dataset
            .composerResponsiveItem as ComposerControlId;
          const width = element.getBoundingClientRect().width;
          return {
            element,
            id,
            index,
            left: element.getBoundingClientRect().left,
            width,
          };
        });

        const measuredPrefix = measuredBottom.querySelector<HTMLElement>(
          '[class$="-sender-prefix"]',
        );
        const measuredActions = measuredBottom.querySelector<HTMLElement>(
          '[class$="-sender-actions-list"]',
        );
        const prefixRow = measuredPrefix?.firstElementChild;
        const prefixWidth = flexChildrenWidth(
          prefixRow instanceof HTMLElement ? prefixRow : measuredPrefix,
        );
        const actionsWidth = flexChildrenWidth(measuredActions);
        const bottomGap =
          Number.parseFloat(getComputedStyle(bottom).columnGap) || 0;
        const requiredWidth = prefixWidth + actionsWidth + bottomGap;

        const nextWidths: Partial<Record<ComposerControlId, string>> = {};
        const orderedItems = [...items].sort((left, right) => {
          const horizontal = right.left - left.left;
          return horizontal || right.index - left.index;
        });

        let reservedWidth = requiredWidth;
        // Each control reserves full widths to its left and minimum widths
        // to its right. CSS resolves the active control in the same layout
        // pass as a container resize, without a frame of stale pixel widths.
        for (const item of orderedItems) {
          const compactWidth = Number.parseFloat(
            getComputedStyle(item.element).getPropertyValue(
              "--composer-compact-width",
            ),
          );
          const resolvedCompactWidth = Number.isFinite(compactWidth)
            ? compactWidth
            : 32;
          const minimum = Math.min(resolvedCompactWidth, item.width);
          nextWidths[item.id] = `clamp(${minimum}px, calc(100cqw - ${
            reservedWidth - item.width
          }px), ${item.width}px)`;
          reservedWidth -= item.width - minimum;
        }

        // Keep the threshold independent of whether the tool tray is open.
        const availableWidth = bottom.clientWidth;
        const overflow = String(availableWidth < Math.ceil(reservedWidth));
        if (bottom.dataset.composerOverflow !== overflow) {
          const focused = document.activeElement;
          const toggle = bottom.querySelector<HTMLButtonElement>(
            `.${styles.composerToolsToggle}`,
          );
          bottom.dataset.composerOverflow = overflow;
          if (
            overflow === "true" &&
            focused instanceof HTMLElement &&
            (prefix.contains(focused) ||
              focused.closest(`.${styles.senderActionAffix}`))
          ) {
            toggle?.focus();
          } else if (overflow === "false" && focused === toggle) {
            prefix
              .querySelector<HTMLButtonElement>("button:not(:disabled)")
              ?.focus();
          }
        }

        for (const element of bottom.querySelectorAll<HTMLElement>(
          COMPOSER_ITEM_SELECTOR,
        )) {
          const id = element.dataset
            .composerResponsiveItem as ComposerControlId;
          const width = nextWidths[id];
          element.style.width = width ?? "";
          element.dataset.composerResizing = String(width !== undefined);
        }
      } finally {
        measurement.remove();
      }
    };
    const observer = new ResizeObserver(measure);
    observer.observe(root);
    const mutationObserver = new MutationObserver(measure);
    let observedBottom: HTMLElement | null = null;
    const bindBottom = () => {
      if (!active) return;
      const bottom = root.querySelector<HTMLElement>(
        '[class$="-sender-content-bottom"]',
      );
      // Measurement copies and unrelated mutations do not change the target.
      if (bottom === observedBottom) return;
      if (observedBottom) observer.unobserve(observedBottom);
      mutationObserver.disconnect();
      observedBottom = bottom;
      if (!bottom) return;
      observer.observe(bottom);
      mutationObserver.observe(bottom, {
        characterData: true,
        childList: true,
        subtree: true,
      });
      measure();
    };
    const mountObserver = new MutationObserver(bindBottom);
    mountObserver.observe(root, { childList: true, subtree: true });
    bindBottom();

    return () => {
      active = false;
      mountObserver.disconnect();
      observer.disconnect();
      mutationObserver.disconnect();
    };
  }, [i18n.language, isMobile]);

  useLayoutEffect(() => {
    const root = chatMessagesAreaRef.current;
    if (root && !historyViewActive) return preserveReverseMessageViewport(root);
  }, [queueKey, historyViewActive]);

  useEffect(() => {
    const root = chatMessagesAreaRef.current;
    if (!root) return;

    const handleMessagesWheel = (event: WheelEvent) => {
      if (
        event.target instanceof Element &&
        event.target.closest('[data-history-message-window="true"]')
      ) {
        return;
      }
      const handled = scrollReverseMessageList(
        root,
        event.target,
        event.deltaY,
        event.deltaMode,
      );
      if (handled) {
        event.preventDefault();
        return;
      }

      if (event.deltaY > 0) return;

      const oldestLoadedMessage = chatRef.current?.messages.getMessages()?.[0];
      const oldestLoadedElement = oldestLoadedMessage?.id
        ? document.getElementById(oldestLoadedMessage.id)
        : null;
      const historyTarget = getUnscrollableHistoryTarget(
        root,
        event.target,
        oldestLoadedElement,
        event.deltaY,
      );
      if (!historyTarget) return;

      event.preventDefault();
      if (historyLoadRef.current) return;
      loadOlderHistory(historyTarget);
    };

    root.addEventListener("wheel", handleMessagesWheel, {
      capture: true,
      passive: false,
    });
    return () => {
      root.removeEventListener("wheel", handleMessagesWheel, true);
    };
  }, [loadOlderHistory]);

  const setupHarness =
    location.state?.fromAgent === selectedAgent &&
    typeof location.state?.setupHarness === "string" &&
    location.state.fromDraft === getDraftStorageKey(selectedAgent, routeChatId)
      ? location.state.setupHarness
      : undefined;
  const waitingForApproval = approvalRequests.size > 0;
  const preselectionNotice = nextHarness
    ? t("harnessSettings.preselected", {
        name:
          backendCatalog.find((row) => row.id === nextHarness.target)?.label ??
          nextHarness.target,
      })
    : undefined;
  const lockReason = waitingForApproval
    ? t("harnessSettings.waitApproval")
    : preselectionNotice ??
      (turnRunning ? t("harnessSettings.waitTurn") : undefined);
  // The model and permission chosen during a reply apply from the next turn.
  // A preselected Harness was confirmed with the ones shown.
  const settingsLocked =
    !backendReady ||
    backendSaving ||
    !!nextHarness ||
    (turnRunning && !harnessChatId);
  const nativeSwitchLevel = useMemoizedFn((preset: string | null) => {
    const level = preset
      ? normalizeLevel(preset)
      : savedApprovalLevel(queueKey) ?? runningConfigApprovalLevel;
    return level === "JEV" && decisionModelConfigured === false
      ? "STRICT"
      : level;
  });
  const previewChoice = useCallback(
    async (target: string): Promise<HarnessChoice> => {
      const plan = await previewBackend(
        selectedAgent,
        harnessChatId,
        backendView,
        selectedAgentBackend,
        target,
      );
      if (target !== "qwenpaw") return plan;
      return {
        ...plan,
        nativeLevel: nativeSwitchLevel(plan.expected_switch.target_approval),
      };
    },
    [
      selectedAgent,
      harnessChatId,
      backendView,
      selectedAgentBackend,
      nativeSwitchLevel,
    ],
  );
  // Applies a choice at once. The permission that the page shows by now is
  // held to the one that was previewed.
  const selectBackend = useMemoizedFn(
    (target: string, choice?: HarnessChoice) => {
      const shown = {
        source: selectedAgentBackend,
        source_approval: shownSourceApproval(
          backendView,
          selectedAgentBackend,
          serverApproval,
          backendCatalog,
        ),
        target,
      };
      if (!choice || !matchesShown(choice, shown, nativeSwitchLevel)) {
        message.warning(t("harnessSettings.permissionChanged"));
        void refreshSelection();
        return;
      }
      void updateBackend({
        backend_id: target,
        expected_switch: choice.expected_switch,
      });
    },
  );
  // A click in the picker. During a reply it only names the next Harness, or
  // takes that back.
  const chooseBackend = useMemoizedFn(
    (target: string, choice?: HarnessChoice) => {
      const source = selectedAgentBackend;
      if (turnRunning)
        setPreselection(
          target === source
            ? undefined
            : { visit: queueVisit, source, target, choice },
        );
      else if (target !== source) selectBackend(target, choice);
    },
  );
  useEffect(() => {
    if (
      !nextHarness ||
      turnRunning ||
      waitingForApproval ||
      !backendReady ||
      backendWriting ||
      isSessionTransition ||
      !backendChatId
    )
      return;
    const controller = new AbortController();
    const { signal } = controller;
    const { visit, source, target, choice } = nextHarness;
    // Streaming can end before TaskTracker releases the server's idle guard.
    void waitForChatStatusIdle(backendChatId, signal, selectedAgent)
      .catch(() => false)
      .then((idle) => {
        if (signal.aborted || queueVisitRef.current !== visit) return;
        setPreselection(undefined);
        // Revalidate the permission captured when this choice was made.
        if (idle && source === selectedAgentBackend)
          selectBackend(target, choice);
        else message.warning(t("harnessSettings.preselectionChanged"));
      });
    return () => controller.abort();
  }, [
    nextHarness,
    turnRunning,
    waitingForApproval,
    backendReady,
    backendWriting,
    isSessionTransition,
    backendChatId,
    selectedAgent,
    selectedAgentBackend,
    selectBackend,
    message,
    t,
  ]);

  const showSenderBeforeUI =
    hasQueueItems || bgTaskCount > 0 || !!preselectionNotice;
  // The picker also carries the Harness choices. A chat without them shows
  // it only where there is a model to choose.
  const showModelPicker =
    !isSessionTransition &&
    (sessionControls ||
      usesQwenPawBackend ||
      !!backendCapabilities?.model_selection);
  const options = useMemo(() => {
    const backendCommands = backendCapabilities?.commands ?? [];
    const approvalPresets = backendCapabilities?.approval_presets ?? [];
    const i18nConfig = getDefaultConfig(t);
    const hostCommands: CommandSuggestion[] = [
      {
        command: "/new",
        value: "new",
        description: "",
      },
      {
        command: "/clear",
        value: "clear",
        description: t("chat.commands.clear.description"),
      },
    ];
    const nativeCommands: CommandSuggestion[] = usesQwenPawBackend
      ? [
          {
            command: "/compact",
            value: "compact",
            description: t("chat.commands.compact.description"),
          },
          {
            command: "/skills",
            value: "skills",
            description: t("chat.commands.skills.description"),
          },
        ]
      : backendCommands.map((item) => ({
          command: `/${item.name}`,
          value: item.name,
          description: t(
            `chat.commands.${item.name}.description`,
            item.description,
          ),
        }));
    const commandSuggestions = [...hostCommands, ...nativeCommands];
    const reservedCommands = new Set(
      commandSuggestions.map((item) => item.command.slice(1).trim()),
    );
    if (usesQwenPawBackend)
      sessionCommands.forEach((name) => reservedCommands.add(name));
    const loopCommandNames = new Set(
      loopAvailableModes.map((mode) => mode.slash_command).filter(Boolean),
    );
    // Loop/plugin modes (goal, mission, OMP, custom) share GET /loops with
    // LoopModeSelector; include them in the slash menu when the QwenPaw
    // backend is active. Empty slash_command (default mode) is skipped.
    const loopSuggestions: CommandSuggestion[] = usesQwenPawBackend
      ? buildLoopSlashSuggestions(
          loopAvailableModes,
          reservedCommands,
          t,
          i18n.language,
        )
      : [];
    const skillSuggestions: CommandSuggestion[] = consoleSkills
      .filter(
        (skill) =>
          !reservedCommands.has(skill.name) &&
          !loopCommandNames.has(skill.name),
      )
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((skill) => ({
        command: `/${skill.name}`,
        value: skill.name,
        description: "",
      }));
    const handleSessionControl = async (
      command: Exclude<SessionCommand, { text: string }>,
      running: boolean,
      local: Set<string>,
    ) => {
      switch (command.action) {
        case "stop":
          if (running) return stopBackendRun(Boolean(chatLoadingRef.current));
          message.info(t("chat.queue.noRunning"));
          return false;
        case "stop_all":
        case "cancel_all":
          return clearConsoleQueue(command.action === "stop_all", local);
        case "list": {
          const signal = queueExecutionScopeRef.current.signal;
          const items: QueueItem[] = backendChatId
            ? await listWaitingItems(
                queueKey,
                backendChatId,
                selectedAgent,
                supportsConsoleInput,
                signal,
              )
            : [];
          if (signal.aborted) return false;
          if (!items.length) message.info(t("chat.queue.emptyWaiting"));
          else
            Modal.info({
              title: t("chat.queue.waitingList"),
              content: (
                <div style={{ maxHeight: "50vh", overflow: "auto" }}>
                  {items.map((item) => (
                    <p key={item.id}>
                      <strong>#{item.queueLabel}</strong>{" "}
                      {item.text || item.attachments?.[0]?.name || "📎"}
                    </p>
                  ))}
                </div>
              ),
            });
          return true;
        }
        case "cancel":
        case "promote": {
          useMessageQueueStore.getState().loadFromStorage(queueKey);
          const item = waitingItems(queueKey).find(
            (entry) => entry.queueLabel === command.label,
          );
          if (!item) {
            message.warning(t("chat.queue.unknownNumber"));
            return false;
          }
          if (command.action === "cancel")
            return updateWaitingInput(item.id, "delete");
          sendQueueInput(item);
          return true;
        }
        default:
          message.warning(t("chat.queue.commandHelp"));
          return false;
      }
    };
    const prepareComposerSubmission = async (
      data: IAgentScopeRuntimeWebUIInputData,
      forceQueue: boolean,
      sessionCommand: boolean,
      submittedWhileRunning: boolean,
      submittedDuringRunId: string | undefined,
      switchVersion: number,
    ): Promise<boolean | IAgentScopeRuntimeWebUISenderBeforeSubmitResult> => {
      if (
        isComposingRef.current ||
        isSessionTransitionRef.current ||
        !sessionSwitch.canSubmit(switchVersion) ||
        !sdkSessionAdapter.isReady(chatIdRef.current)
      )
        return false;
      // A new chat can wait locally. Existing chats need the loaded
      // transforms to decide whether the input can steer the current run.
      if (
        pluginsLoading &&
        (queueSessionId !== "new" || submittedWhileRunning)
      ) {
        message.info(t("common.loading"));
        return false;
      }
      // Capture the original route and input before checking backend status.
      // SDK 1.2 owns submission cancellation; the host owns queued snapshots.
      const admissionVisit = queueVisitRef.current;
      const enqueueIdentity = sessionApi.getSessionIdentity(
        data.session_id ||
          chatIdRef.current ||
          (queueSessionId === "new" ? "" : queueSessionId),
      );
      const backendChatId = resolveBackendChatId(chatIdRef.current);
      const route = privateReplyRef.current;
      const privateReplyId =
        route?.visit === admissionVisit &&
        route.channel === enqueueIdentity.channel
          ? route.id
          : undefined;
      let input: Extract<SessionCommand, { text: string }> | undefined;
      if (sessionCommand) {
        const local = localWaitingIds(queueKey);
        const rich = Boolean(
          data.attachments?.length ||
            data.fileList?.length ||
            data.images?.length ||
            data.mentions?.length ||
            data.quote,
        );
        let command: SessionCommand | null;
        try {
          command = await chatApi.parseSessionCommand(data.query, rich);
        } catch {
          message.error(t("chat.queue.sendFailed"));
          return false;
        }
        if (
          !command ||
          queueVisitRef.current !== admissionVisit ||
          !sessionSwitch.canSubmit(switchVersion)
        )
          return false;
        if (
          command.action !== "follow_up" &&
          command.action !== "list" &&
          command.action !== "cancel" &&
          submittedDuringRunId !== getObservedRunId()
        ) {
          message.warning(t("chat.steer.statusUnknown"));
          return false;
        }
        if (!("text" in command)) {
          try {
            const accepted = await handleSessionControl(
              command,
              submittedWhileRunning,
              local,
            );
            return {
              proceed: false,
              clear: Boolean(
                accepted && queueVisitRef.current === admissionVisit,
              ),
            };
          } catch {
            message.error(t("chat.queue.sendFailed"));
            return false;
          }
        }
        input = command;
      }
      const val = input?.text ?? data.query.trim();
      if (input?.action === "steer" && !submittedDuringRunId) {
        message.warning(t("chat.queue.cannotSteer"));
        return false;
      }
      const files = getSubmissionAttachments(data);
      const content = {
        text: val,
        attachments: files.length ? files : undefined,
        ...structuredClone({
          images: data.images,
          mentions: data.mentions,
          quote: data.quote,
        }),
      };
      // A chat that still has only its draft is checked by its first message,
      // as a new one is.
      const harnessChatId = backendDraft ? undefined : backendChatId;
      // An input sent now would steer the running turn or wait behind it.
      // Never deliver a draft meant for the preselected Harness that way.
      if (preselectionNotice) {
        message.warning(t("harnessSettings.waitForNextTurn"));
        return false;
      }
      const hold = selectionHold();
      if (hold) {
        message.warning(hold);
        return false;
      }
      if (!harnessChatId && effectiveApproval === "unavailable") {
        message.warning(t("chat.approvalUnavailable"));
        return false;
      }
      const requestContext = captureRequestContext(data.context);
      // A chat without session controls sends as it always did, unchecked.
      if (
        sessionControls &&
        harnessChatId &&
        !leavesThread(val, files.length + (data.images?.length ?? 0)) &&
        !(await admitHarness(
          harnessChatId,
          selectedAgent,
          requestContext,
          false,
          () =>
            queueVisitRef.current === admissionVisit &&
            sessionSwitch.canSubmit(switchVersion),
          refreshSelection,
          openHarnessMarket,
          message,
        ))
      )
        return false;
      let observedRunId = submittedDuringRunId;
      let backendRunning = submittedWhileRunning;
      const queueBusy = () => {
        const store = useMessageQueueStore.getState();
        return (
          Boolean(chatLoadingRef.current) ||
          (store.getRunState(queueKey) !== "paused" &&
            store
              .getDispatchQueue(queueKey)
              .some(
                (item) => item.hostInput !== "paused" || item.resumeRequested,
              ))
        );
      };
      if (!forceQueue && !input && !submittedWhileRunning && backendChatId) {
        try {
          // A different tab may already have started the reply.
          const chat = await chatApi.getChatStatus(backendChatId, {
            agentId: selectedAgent,
          });
          backendRunning = chat.status === "running";
          observedRunId ??= chat.run_id ?? undefined;
        } catch {
          message.warning(t("chat.steer.statusUnknown"));
          return false;
        }
      }
      // A canceled switch also invalidates the original submission.
      if (!sessionSwitch.canSubmit(switchVersion)) return false;
      const sameVisit = queueVisitRef.current === admissionVisit;
      // A peer can update the shared queue before this tab receives its broadcast.
      if (forceQueue || !backendRunning)
        useMessageQueueStore.getState().loadFromStorage(queueKey);
      if (
        pluginsLoading ||
        forceQueue ||
        (input && backendChatId) ||
        backendRunning ||
        !sameVisit ||
        queueBusy()
      ) {
        if (!hasQueueItemContent(content)) return false;
        const enqueued = enqueueComposerInput(
          {
            ...content,
            agentId: selectedAgent,
            backendSessionId: enqueueIdentity.sessionId,
            userId: enqueueIdentity.userId,
            channel: enqueueIdentity.channel,
            privateReplyId,
            requestContext,
            bizParams: {
              ...data.biz_params,
              ...buildSubmissionBizParams(enqueueIdentity),
            },
          },
          sameVisit && (backendRunning || chatLoadingRef.current)
            ? backendChatId
            : undefined,
          observedRunId,
          input?.action ?? (forceQueue ? "follow_up" : "auto"),
        );
        if (!enqueued) return false;
        if (input?.action === "interrupt" && !enqueued.hostInput && sameVisit)
          sendQueueInput(enqueued);
        if (
          !sameVisit &&
          enqueueIdentity.sessionId &&
          backendChatId &&
          !hasBackgroundQueue(queueKey)
        ) {
          // Navigation cleanup ran before this item existed. Start the old
          // queue with its captured Agent/Chat identity and preserve new input.
          void startBackgroundQueue(
            queueKey,
            enqueueIdentity.sessionId,
            backendChatId,
          );
        }
        // Let the SDK clear precisely the enqueued input/attachment revision.
        return { proceed: false, clear: sameVisit };
      }

      const prepared = usesQwenPawBackend
        ? beginLoopModeSubmission(input ? val : data.query)
        : data.query;
      // beforeSubmit runs before the SDK allocates a new session. An empty
      // route therefore has no runtime identity yet; let the SDK supply the
      // new local ID instead of freezing a stale history/global identity.
      const identity = sessionApi.getSessionIdentity(
        data.session_id || chatIdRef.current || "",
      );

      return {
        proceed: true,
        query: prepared,
        session_id: identity.sessionId || undefined,
        context: buildChatSubmissionContext(
          {
            ...requestContext,
            [DIRECT_SUBMISSION]: takeDirectSubmissionOnce({
              privateReplyId,
              question: val,
              switchVersion,
            }),
          },
          identity,
          selectedAgent,
        ),
        biz_params: data.biz_params,
      };
    };

    const admitSubmission = (
      data: IAgentScopeRuntimeWebUIInputData,
    ): ReturnType<typeof prepareComposerSubmission> => {
      // The SDK snapshots input during dispatch. Browsers can run microtasks
      // between the document capture listener and the SDK's key handler.
      const token = data.query.trimStart().split(/\s/, 1)[0].toLowerCase();
      const command =
        usesQwenPawBackend &&
        sessionCommands.some((name) => token === "/" + name);
      const forceQueue =
        !command && Boolean(queueShortcutRef.current?.eventPhase);
      queueShortcutRef.current = null;
      const running = Boolean(chatLoadingRef.current || showDetachedRunStop);
      const runId = running ? getObservedRunId() : undefined;
      const switchVersion = useSessionSwitchStore.getState().version;
      const prepare = () =>
        prepareComposerSubmission(
          data,
          forceQueue,
          command,
          running,
          runId,
          switchVersion,
        );
      const execution = chatRef.current?.execution;
      if (
        command ||
        forceQueue ||
        running ||
        !navigator.locks ||
        !backendChatId ||
        !execution
      )
        return prepare();

      // Hold admission only until the SDK receives the host's response headers.
      // The next tab can then see the active run and submit directly to its inbox.
      const signal = queueExecutionScopeRef.current.signal;
      return new Promise((resolve, reject) => {
        void navigator.locks
          .request(`qwenpaw:composer:${queueKey}`, { signal }, async () => {
            if (signal.aborted) return resolve(false);
            const decision = await prepare();
            if (
              typeof decision === "boolean" ||
              !decision.proceed ||
              signal.aborted
            ) {
              resolve(signal.aborted ? false : decision);
              return;
            }
            const run = execution.execute(
              {
                ...data,
                query: decision.query ?? data.query,
                text: decision.query ?? data.text,
                session_id: decision.session_id ?? data.session_id,
                context: decision.context ?? data.context,
                biz_params: decision.biz_params ?? data.biz_params,
              },
              { source: "direct", sessionId: queueSessionId },
            );
            const result = await awaitQueueAcceptance(run, signal);
            resolve({ proceed: false, clear: result.accepted });
          })
          .catch((error) => {
            if (signal.aborted) resolve(false);
            else reject(error);
          });
      });
    };

    const handleBeforeSubmit = async (
      data: IAgentScopeRuntimeWebUIInputData,
    ) => {
      // A second Enter can arrive before the SDK clears this submitted revision.
      const revision = JSON.stringify([
        composer.read()?.revision,
        data.query,
        (data.attachments ?? data.fileList)?.map((file) => file.uid),
        data.mentions,
        data.images,
        data.quote,
      ]);
      if (queueVisit.submissions.has(revision)) return false;
      queueVisit.submissions.add(revision);
      try {
        return await admitSubmission(data);
      } finally {
        queueVisit.submissions.delete(revision);
      }
    };

    // ── Resolve plugin extension snapshots ────────────────────────────────
    const locale = i18n.language;
    const extGreeting = resolveLocalized(
      extScalar[ChatScalar.welcomeGreeting]?.value,
      locale,
    );
    const extDescription = resolveLocalized(
      extScalar[ChatScalar.welcomeDescription]?.value,
      locale,
    );
    const extAvatar = resolveLocalized(
      extScalar[ChatScalar.welcomeAvatar]?.value,
      locale,
    );
    const extNick = resolveLocalized(
      extScalar[ChatScalar.welcomeNick]?.value,
      locale,
    );
    const extPrompts = resolveLocalized(
      extScalar[ChatScalar.welcomePrompts]?.value,
      locale,
    );
    const extLeftTitle = resolveLocalized(
      extScalar[ChatScalar.headerLeftTitle]?.value,
      locale,
    );
    const extLeftLogo = resolveLocalized(
      extScalar[ChatScalar.headerLeftLogo]?.value,
      locale,
    );
    const extColorPrimary = extScalar[ChatScalar.themeColorPrimary]?.value;
    const configuredColorPrimary = toChatThemeHex(
      isDark
        ? previewTheme.dark?.accent ?? previewTheme.accent
        : previewTheme.accent,
      defaultConfig.theme.colorPrimary ?? "#FF7F16",
    );
    const colorPrimary = toChatThemeHex(
      extColorPrimary,
      configuredColorPrimary,
    );
    const extPlaceholder = resolveLocalized(
      extScalar[ChatScalar.senderPlaceholder]?.value,
      locale,
    );
    const extDisclaimer = resolveLocalized(
      extScalar[ChatScalar.senderDisclaimer]?.value,
      locale,
    );

    // Whole-section render overrides (plugin can fully replace welcome / leftHeader)
    const extWelcomeRenderEntry = extScalar[ChatScalar.welcomeRender];
    const extWelcomeRender = extWelcomeRenderEntry?.value;
    const extLeftHeaderRenderEntry =
      extScalar[ChatScalar.headerLeftHeaderRender];
    const extLeftHeaderRender = extLeftHeaderRenderEntry?.value;

    const wrappedWelcomeRender = extWelcomeRender
      ? (props: WelcomeRenderProps) => (
          <PluginSlotBoundary
            slot={ChatScalar.welcomeRender}
            pluginId={extWelcomeRenderEntry!.pluginId}
          >
            {extWelcomeRender(props)}
          </PluginSlotBoundary>
        )
      : undefined;

    const pluginRightHeader = sortByOrder(extLists[ChatList.rightHeader]).map(
      (e) => (
        <PluginSlotBoundary
          key={e.item.id}
          slot={ChatList.rightHeader}
          pluginId={e.pluginId}
        >
          {e.item.node}
        </PluginSlotBoundary>
      ),
    );
    const pluginSenderPrefix = sortByOrder(extLists[ChatList.senderPrefix]).map(
      (e) => (
        <PluginSlotBoundary
          key={e.item.id}
          slot={ChatList.senderPrefix}
          pluginId={e.pluginId}
        >
          {e.item.node}
        </PluginSlotBoundary>
      ),
    );
    const pluginSuggestions = extLists[ChatList.senderSuggestions].flatMap(
      (e) => {
        const resolved = resolveLocalized(e.item.items, locale) ?? [];
        return resolved.map((s) => ({ label: s.label, value: s.value }));
      },
    );
    const activePluginSuggestions = usesQwenPawBackend ? pluginSuggestions : [];

    const wrapActionSpec = (
      pluginId: string,
      slot: string,
      spec: ChatActionSpec,
    ) => ({
      icon: spec.icon,
      render: spec.render
        ? (ctx: { data: unknown }) => (
            <PluginSlotBoundary slot={slot} pluginId={pluginId}>
              {spec.render!(ctx)}
            </PluginSlotBoundary>
          )
        : undefined,
      onClick: spec.onClick
        ? (ctx: { data: unknown }) => {
            try {
              spec.onClick!(ctx);
            } catch (err) {
              console.error(
                `[plugin:${pluginId}] action ${spec.id} onClick threw:`,
                err,
              );
            }
          }
        : undefined,
    });

    const pluginActions = extLists[ChatList.actions].map((e) =>
      wrapActionSpec(e.pluginId, ChatList.actions, e.item.item),
    );
    const pluginRequestActions = extLists[ChatList.requestActions].map((e) =>
      wrapActionSpec(e.pluginId, ChatList.requestActions, e.item.item),
    );

    const requestRenderEntry = extScalar[ChatScalar.requestRender];
    const requestRender = requestRenderEntry?.value;
    const requestOptions: IAgentScopeRuntimeWebUIOptions["request"] = {
      render:
        requestRenderEntry && requestRender
          ? ({ data, fallback }) => {
              const fallbackNode = fallback();
              return (
                <PluginSlotBoundary
                  slot={ChatScalar.requestRender}
                  pluginId={requestRenderEntry.pluginId}
                  fallback={fallbackNode}
                >
                  {requestRender({
                    data: data as unknown as ChatRequestData,
                    fallback: () => fallbackNode,
                  })}
                </PluginSlotBoundary>
              );
            }
          : undefined,
      prepend: sortByOrder(extLists[ChatList.requestPrepend]).map((entry) => ({
        id: entry.item.id,
        order: entry.item.order,
        render: ({ data }: { data: IAgentScopeRuntimeRequest }) => (
          <PluginSlotBoundary
            slot={ChatList.requestPrepend}
            pluginId={entry.pluginId}
          >
            {entry.item.render({ data: data as unknown as ChatRequestData })}
          </PluginSlotBoundary>
        ),
      })),
      append: sortByOrder(extLists[ChatList.requestAppend]).map((entry) => ({
        id: entry.item.id,
        order: entry.item.order,
        render: ({ data }: { data: IAgentScopeRuntimeRequest }) => (
          <PluginSlotBoundary
            slot={ChatList.requestAppend}
            pluginId={entry.pluginId}
          >
            {entry.item.render({ data: data as unknown as ChatRequestData })}
          </PluginSlotBoundary>
        ),
      })),
    };

    const wrapToolFC = <Props extends object>(
      pluginId: string,
      toolName: string,
      FC: React.FC<Props>,
    ) => {
      const Wrapped: React.FC<Props> = (props) => (
        <PluginSlotBoundary
          slot={`customToolRender:${toolName}`}
          pluginId={pluginId}
        >
          <FC {...props} />
        </PluginSlotBoundary>
      );
      return Wrapped;
    };
    const pluginToolRenderers: Record<string, ChatToolRendererItem["render"]> =
      {};
    for (const e of extLists[ChatList.customToolRender]) {
      pluginToolRenderers[e.item.toolName] = wrapToolFC(
        e.pluginId,
        e.item.toolName,
        e.item.render,
      );
    }
    const mergedToolRenderers = {
      ...toolRenderConfig,
      ...pluginToolRenderers,
    };

    const pluginCards: Record<string, ChatCardItem["render"]> = {};
    for (const e of extLists[ChatList.cards]) {
      pluginCards[e.item.cardName] = wrapToolFC(
        e.pluginId,
        e.item.cardName,
        e.item.render,
      );
    }

    const baseSuggestions = [
      ...commandSuggestions,
      ...loopSuggestions,
      ...skillSuggestions,
    ].map((item) => ({
      label: renderSuggestionLabel(item.command, item.description),
      value: item.value,
    }));
    const userMessageAnchorsConfig = {
      ...defaultConfig.theme.bubbleList.userMessageAnchors,
      ...LONG_CHAT_USER_MESSAGE_ANCHORS,
      enabled: false,
    };

    // leftHeader: whole-section render wins, otherwise partial merge {logo, title}.
    const mergedLeftHeader =
      extLeftHeaderRender !== undefined ? (
        <PluginSlotBoundary
          slot={ChatScalar.headerLeftHeaderRender}
          pluginId={extLeftHeaderRenderEntry!.pluginId}
        >
          {extLeftHeaderRender}
        </PluginSlotBoundary>
      ) : (
        {
          ...defaultConfig.theme.leftHeader,
          ...(extLeftTitle !== undefined ? { title: extLeftTitle } : {}),
          ...(extLeftLogo !== undefined ? { logo: extLeftLogo } : {}),
        }
      );

    return {
      ...i18nConfig,
      theme: {
        ...defaultConfig.theme,
        darkMode: isDark,
        colorPrimary,
        bubbleList: {
          ...defaultConfig.theme.bubbleList,
          // Durable history is paged by the host in a bounded block window.
          // The SDK's simulated pager adds a fixed 300 ms delay per local
          // slice and would serialize backend cursor progress behind it.
          pagination: false,
          userMessageAnchors: userMessageAnchorsConfig,
        },
        leftHeader: mergedLeftHeader,
        rightHeader: (
          <>
            <ChatUserMessageNavigation
              sessionId={chatId}
              onNavigate={navigateToHistoryUserMessage}
              onCancel={cancelPendingHistoryInteraction}
            />
            <ChatSessionInitializer />
            <ChatSessionActivation
              sessionId={chatId}
              sdkRef={chatRef}
              adapter={sdkSessionAdapter}
            />
            <RuntimeLoadingBridge
              bridgeRef={runtimeLoadingBridgeRef}
              onLoadingChange={setChatLoading}
              sessionAdapter={sdkSessionAdapter}
              sessionId={chatId}
              agentTransition={isSessionTransition}
            />
            <ComposerAccessibilityLabels />
            <ChatHeaderTitle
              actions={
                <>
                  <ChatActionGroup
                    onToggleTerminal={toggleTerminal}
                    terminalEnabled={terminalEnabled}
                    terminalDisabledReason={terminalDisabledReason}
                    terminalOpen={terminalOpen}
                    onToggleWorkspace={toggleFilesWorkspace}
                    workspaceOpen={filesWorkspaceOpen}
                  />
                  {pluginRightHeader}
                </>
              }
            />
          </>
        ),
      },
      welcome: {
        ...i18nConfig.welcome,
        nick: extNick ?? "QwenPaw",
        avatar: extAvatar ?? getConsoleAssetUrl("qwenpaw.png"),
        ...(extGreeting !== undefined ? { greeting: extGreeting } : {}),
        ...(extDescription !== undefined
          ? { description: extDescription }
          : {}),
        ...(extPrompts !== undefined ? { prompts: extPrompts } : {}),
        // SDK uses `render` if present and ignores the other fields.
        render: (props: WelcomeRenderProps) => (
          <ReadyChatWelcome
            adapter={sdkSessionAdapter}
            sessionId={chatId}
            pending={isSessionTransition}
          >
            {wrappedWelcomeRender ? (
              wrappedWelcomeRender(props)
            ) : (
              <ChatWelcome {...props} />
            )}
          </ReadyChatWelcome>
        ),
      },
      sender: {
        ...i18nConfig?.sender,
        components: { input: LongTextPasteInput },
        beforeSubmit: handleBeforeSubmit,
        getSubmitScope,
        onDraftChange,
        onDraftConsumed,
        // Enable the SDK's busy Submit action, while host admission owns all storage.
        queue: chatLoading
          ? { enable: true, getQueueKey: () => "", maxSize: 0 }
          : false,
        allowSpeech: whisperChecked && !whisperEnabled,
        beforeUI: showSenderBeforeUI ? (
          <>
            {preselectionNotice && (
              <Alert type="info" banner message={preselectionNotice} />
            )}
            <ChatSenderTabsPanel
              bgSessionId={bgBackendSessionId}
              queueSessionId={queueKey}
              onWithdraw={restoreWaitingInput}
              onDelete={(id) => void updateWaitingInput(id, "delete")}
              onEdit={handleQueueEdit}
              onUploadDraftFiles={
                supportsAttachments ? uploadDraftFiles : undefined
              }
              onRemoveDraftFile={removeDraftFile}
              onReorder={handleQueueReorder}
              onSendInput={sendQueueInput}
              onClear={handleQueueClear}
              onStopAll={
                usesQwenPawBackend
                  ? () => void clearConsoleQueue(true)
                  : undefined
              }
              onPauseResume={handleQueuePauseResume}
            />
          </>
        ) : undefined,
        prefix: (
          <>
            {whisperEnabled ? (
              <WhisperSpeechButton
                ref={whisperSpeechRef}
                onTranscription={handleWhisperTranscription}
              />
            ) : null}
            {usesQwenPawBackend && (
              <ComposerResponsiveItem id="loop">
                <LoopModeSelector
                  compact={false}
                  chatId={backendChatId}
                  agentId={selectedAgent}
                />
              </ComposerResponsiveItem>
            )}
            {showModelPicker && (
              <ComposerResponsiveItem id="model">
                <SessionModelPicker
                  key={JSON.stringify([
                    selectedAgent,
                    queueSessionId,
                    backendChatId,
                  ])}
                  agentId={selectedAgent}
                  sessionId={queueSessionId}
                  chatId={harnessChatId}
                  backendChoices={
                    sessionControls && (
                      <SessionBackendChoices
                        catalog={backendCatalog}
                        existingChat={Boolean(harnessChatId)}
                        selected={selectedAgentBackend}
                        saving={backendSaving}
                        disabled={
                          !backendReady ||
                          waitingForApproval ||
                          (turnRunning && !harnessChatId)
                        }
                        setupHarness={setupHarness}
                        lockReason={lockReason}
                        onConfigure={(id) =>
                          leaveForSetup(harnessSettingsPath(id))
                        }
                        preview={previewChoice}
                        onSelect={chooseBackend}
                        onOpenPluginMarket={() => openHarnessMarket()}
                      />
                    )
                  }
                  locked={sessionControls && settingsLocked}
                  backendLabel={harnessName}
                  externalBackend={
                    usesQwenPawBackend
                      ? undefined
                      : {
                          backendId: selectedAgentBackend,
                          capabilities: backendCapabilities,
                          sessionControl: useSessionControls
                            ? {
                                values:
                                  backendView.settings[selectedAgentBackend] ??
                                  {},
                                save: savePreferences,
                              }
                            : undefined,
                        }
                  }
                  advisor={usesQwenPawBackend && advisorConversation}
                  onDecisionConfiguredChange={handleDecisionConfiguredChange}
                />
              </ComposerResponsiveItem>
            )}
            {pluginSenderPrefix}
          </>
        ),
        actionAffix: ({
          loading,
          sendDisabled,
        }: IAgentScopeRuntimeWebUISenderActionInfo) => (
          <>
            <ComposerToolsMenu className={styles.composerToolsToggle} />
            {((showDetachedRunStop && !loading) ||
              (loading && !sendDisabled)) && (
              <Tooltip title={t("chat.composer.stop")}>
                <Button
                  className={styles.detachedRunStop}
                  aria-label={t("chat.composer.stop")}
                  icon={<Square size="1em" />}
                  loading={stoppingDetachedRun}
                  onClick={() =>
                    backendChatId
                      ? void stopBackendRun(Boolean(loading))
                      : void chatRef.current?.execution.cancel({
                          sessionId: queueSessionId,
                        })
                  }
                />
              </Tooltip>
            )}
            <span className={styles.senderActionAffix} data-composer-actions>
              {(usesQwenPawBackend || backendCapabilities?.context_usage) && (
                <span
                  className={styles.senderContextAffix}
                  data-composer-context
                >
                  <ContextUsageIndicator
                    onCompact={handleCompactCommand}
                    onNew={handleNewCommand}
                  />
                </span>
              )}
              {/* Only where the run uses it: other Harness chats stay in
                  the workspace. */}
              {(usesQwenPawBackend || useSessionControls) &&
                !isSessionTransition && (
                  <ComposerResponsiveItem id="project-directory">
                    <SessionProjectDirectory
                      scope={sessionScope}
                      compact={false}
                      className={styles.senderProjectControl}
                    />
                  </ComposerResponsiveItem>
                )}
              {effectiveApproval === "unavailable" &&
              !(useSessionControls && approvalPresets.length) ? (
                <ComposerResponsiveItem id="approval">
                  <Button
                    size="small"
                    disabled={settingsLocked}
                    onClick={() =>
                      Modal.confirm({
                        title: t("chat.approvalUnavailable"),
                        content: t("chat.approvalResetDescription"),
                        okText: t("chat.approvalReset"),
                        cancelText: t("common.cancel"),
                        onOk: () => savePreferences({ approval_preset: null }),
                      })
                    }
                  >
                    {t("chat.approvalUnavailable")}
                  </Button>
                </ComposerResponsiveItem>
              ) : usesQwenPawBackend ? (
                <ComposerResponsiveItem id="approval">
                  <ApprovalLevelToggle
                    sessionId={queueKey}
                    sessionControl={
                      !sessionControls
                        ? undefined
                        : {
                            selected: effectiveApproval
                              ? normalizeLevel(effectiveApproval)
                              : undefined,
                            disabled: settingsLocked,
                            save: (level) =>
                              void savePreferences({ approval_preset: level }),
                          }
                    }
                    runningConfigApprovalLevel={runningConfigApprovalLevel}
                    decisionModelConfigured={decisionModelConfigured}
                    compact={false}
                    className={styles.senderApprovalControl}
                    onChange={(sessionOverride) => {
                      sessionApprovalLevelRef.current = sessionOverride;
                      setPanelApprovalLevel(sessionOverride);
                    }}
                  />
                </ComposerResponsiveItem>
              ) : approvalPresets.length > 0 ? (
                <ComposerResponsiveItem id="approval">
                  <BackendApprovalToggle
                    sessionControl={
                      useSessionControls
                        ? {
                            selected: effectiveApproval,
                            disabled: settingsLocked,
                            save: (preset) =>
                              void savePreferences({ approval_preset: preset }),
                          }
                        : undefined
                    }
                    backend={selectedAgentBackend}
                    sessionId={queueKey}
                    presets={approvalPresets}
                    compact={false}
                    onChange={(settings) => {
                      backendControlsRef.current = settings;
                    }}
                  />
                </ComposerResponsiveItem>
              ) : null}
            </span>
          </>
        ),
        ...(supportsAttachments
          ? {
              attachments: {
                multiple: true,
                trigger: function (props: { disabled?: boolean }) {
                  const uploadLimit =
                    useUploadLimitStore.getState().uploadMaxSizeMb;
                  const tooltipKey = multimodalCaps.supportsMultimodal
                    ? multimodalCaps.supportsImage &&
                      !multimodalCaps.supportsVideo
                      ? "chat.attachments.tooltipImageOnly"
                      : "chat.attachments.tooltip"
                    : "chat.attachments.tooltipNoMultimodal";
                  const tooltipTitle =
                    uploadLimit !== null
                      ? `${t(tooltipKey)}, ${t(
                          "chat.attachments.fileSizeLimit",
                          {
                            limit: uploadLimit,
                          },
                        )}`
                      : t(tooltipKey);
                  return (
                    <Tooltip title={tooltipTitle}>
                      <IconButton
                        aria-label={t("chat.composer.attach")}
                        data-composer-tool="attach"
                        disabled={props?.disabled}
                        icon={<SparkAttachmentLine size="1em" />}
                        bordered={false}
                      />
                    </Tooltip>
                  );
                },
                customRequest: handleFileUpload,
              },
            }
          : {}),
        placeholder: extPlaceholder ?? t("chat.inputPlaceholder"),
        ...(extDisclaimer !== undefined ? { disclaimer: extDisclaimer } : {}),
        suggestions: [...baseSuggestions, ...activePluginSuggestions],
      },
      session: {
        multiple: true,
        // The URL is the source of truth for the visible conversation. Passing
        // the key even when it is undefined enables the SDK's controlled
        // session mode, so `/chat` stays an empty new-chat page and the first
        // createSession call cannot be overwritten by the previous session's
        // in-flight load.
        currentSessionId: chatId,
        hideBuiltInSessionList: true,
        api: sdkSessionApi,
        onCurrentSessionChange: (id?: string) =>
          sessionApi.activateCreatedSession(id),
      },
      api: {
        ...defaultConfig.api,
        fetch: (data: Parameters<typeof customFetch>[0]) =>
          runCancellation.current.bind(
            `${data.agent_id || selectedAgent}:${
              data.chatSessionId || data.session_id
            }`,
            data.signal,
            customFetch(data),
          ),
        responseParser: (chunk: string) => {
          const payload = JSON.parse(chunk) as Record<string, unknown>;
          // CoPaw's wire enum uses "cancelled"; the SDK uses "canceled".
          // Preserve cancellation instead of fabricating a completed, empty
          // assistant reply, including unfinished tool/content statuses.
          if (payload.object === "response" && payload.status === "cancelled") {
            payload.status = "canceled";
            for (const output of Array.isArray(payload.output)
              ? payload.output
              : []) {
              if (
                ["created", "in_progress", "cancelled"].includes(output.status)
              )
                output.status = "canceled";
              for (const content of Array.isArray(output.content)
                ? output.content
                : []) {
                if (
                  ["created", "in_progress", "cancelled"].includes(
                    content.status,
                  )
                )
                  content.status = "canceled";
              }
            }
          }
          markLoopModeRunning();

          if (payloadResetsContext(payload)) {
            resetCurrentContextUsage();
          }

          for (const event of parseModelFallbackEvents(payload)) {
            const key = modelFallbackEventKey(event);
            if (pendingFallbackEventKeysRef.current.has(key)) continue;
            pendingFallbackEventKeysRef.current.add(key);
            pendingFallbackEventsRef.current.push(event);
          }

          const mediaOmitted = parseMediaOmittedNotice(payload);
          if (mediaOmitted) {
            const current = pendingMediaOmittedRef.current;
            if (
              !current ||
              mediaOmittedNoticeKey(current) !==
                mediaOmittedNoticeKey(mediaOmitted)
            ) {
              pendingMediaOmittedRef.current = mediaOmitted;
            }
          }

          if (payloadCompletesResponse(payload)) {
            const output = payload.output;
            if (!output || (Array.isArray(output) && output.length === 0)) {
              const errorMsg =
                (payload.error as { message?: string } | undefined)?.message ||
                t("chat.emptyOutputError");
              payload.output = [
                {
                  type: "message",
                  role: "assistant",
                  content: [{ type: "text", text: errorMsg }],
                },
              ];
            }
            if (pendingFallbackEventsRef.current.length > 0) {
              const fallbackMessage = buildFallbackSystemMessage(
                pendingFallbackEventsRef.current,
                (event) =>
                  t("chat.modelFallbackNotice", {
                    from: `${event.from_provider_id || ""}:${
                      event.from_model_id || ""
                    }`.replace(/^:/, ""),
                    to: `${event.to_provider_id || ""}:${
                      event.to_model_id || ""
                    }`.replace(/^:/, ""),
                    reason: event.reason_kind || "unknown",
                  }),
              );
              const output = Array.isArray(payload.output)
                ? payload.output
                : [];
              payload.output = [fallbackMessage, ...output];
              pendingFallbackEventsRef.current = [];
              pendingFallbackEventKeysRef.current.clear();
            }
            if (pendingMediaOmittedRef.current) {
              const notice = pendingMediaOmittedRef.current;
              const reason = notice.reason ? ` (${notice.reason})` : "";
              const mediaMessage = buildMediaOmittedSystemMessage(
                notice,
                t("chat.mediaOmittedNotice", {
                  count: notice.count,
                  reason,
                }),
              );
              const output = Array.isArray(payload.output)
                ? payload.output
                : [];
              payload.output = [...output, mediaMessage];
              pendingMediaOmittedRef.current = null;
            }
          }

          if (payload.type === "turn_usage") {
            return null;
          }

          if (payload.object === "message" && payload.role === "user") {
            useMessageQueueStore
              .getState()
              .reconcileHistory(queueKey, selectedAgent, [
                { role: "user", metadata: payload.metadata },
              ]);
          }

          if (payload.type === "reconnect_required") {
            console.warn(
              "Chat stream buffer overflow; history resync required",
            );
            return { object: "message", type: "heartbeat" } as ReturnType<
              NonNullable<
                NonNullable<
                  IAgentScopeRuntimeWebUIOptions["api"]
                >["responseParser"]
              >
            >;
          }

          // Replay boundary marker from the reconnect stream. The
          // fast-forward wrapper strips it at the byte level; if one
          // still slips through, map it to the SDK's heartbeat no-op —
          // returning null here would crash the response builder
          // mid-stream and drop every subsequent live token.
          if (
            payload.type === "private_reply" &&
            (payload.status === "failed" || payload.status === "unknown")
          ) {
            message.warning(
              t(
                payload.status === "unknown"
                  ? "chat.privateReplyUnknown"
                  : "chat.privateReplyFailed",
              ),
            );
          }
          if (
            payload.type === "replay_end" ||
            payload.type === "private_reply"
          ) {
            return { object: "message", type: "heartbeat" } as ReturnType<
              NonNullable<
                NonNullable<
                  IAgentScopeRuntimeWebUIOptions["api"]
                >["responseParser"]
              >
            >;
          }

          if (payload.type === "rate_limited") {
            const alts =
              (payload.alternatives as typeof rateLimitAlternatives) || [];
            setRateLimitAlternatives(alts);
            message.warning(t("chat.rateLimitHit"));
            return null;
          }

          return payload as unknown as ReturnType<
            NonNullable<
              NonNullable<
                IAgentScopeRuntimeWebUIOptions["api"]
              >["responseParser"]
            >
          >;
        },
        replaceMediaURL: (url: string) => {
          return toDisplayUrl(url);
        },
        onFileCardClick,
        async cancel(
          data: IAgentScopeRuntimeWebUITransportContext & {
            signal?: AbortSignal;
            abort?: () => void;
          },
        ) {
          const snapshot = resolveChatRequestSnapshot(
            data,
            {},
            {},
            selectedAgent,
          );
          const chatId = data.chatSessionId || data.session_id;
          if (!chatId)
            throw new Error("Missing chat identity for cancellation");
          const syncKey = `${snapshot.agentId}:${chatId}`;
          const state = activeRunSyncRef.current;
          const observed = state.key === syncKey ? state.runId : null;
          const bound = runCancellation.current.get(data.signal);
          let target: string | null | undefined;
          const stopped = await runCancellation.current
            .confirmStop(syncKey, async () => {
              target = data.signal ? await bound : observed;
              if (!target) {
                data.abort?.();
                return false;
              }
              const runId = target;
              return cancelSdkChatRequest(data, {
                resolveBackendSessionId: (sessionId) =>
                  sessionApi.getRealIdForSession(sessionId),
                stopChat: (sessionId) =>
                  chatApi.stopChat(sessionId, snapshot.agentId, runId),
                onError: (error) => {
                  console.error("Failed to stop chat:", error);
                  message.error(
                    error instanceof Error
                      ? error.message
                      : t("chat.queue.sendFailed"),
                  );
                },
              });
            })
            .finally(scheduleNextSend);
          if (stopped && target && settleStoppedRun(syncKey, target)) {
            const backendId = sessionApi.getRealIdForSession(chatId) || chatId;
            pauseConsoleQueue(getQueueKey(snapshot.agentId, backendId));
            if (chatId !== backendId)
              pauseConsoleQueue(getQueueKey(snapshot.agentId, chatId));
            markTurnStopped(data.session_id || data.chatSessionId);
          }
        },
        async reconnect(
          data: IAgentScopeRuntimeWebUITransportContext & {
            signal?: AbortSignal;
          },
        ) {
          const headers: Record<string, string> = {
            "Content-Type": "application/json",
            ...buildAuthHeaders(),
          };

          const reconnectSessionId = data.chatSessionId || data.session_id;
          if (reconnectSessionId) {
            captureResumedTurn(
              chatRef.current?.messages.getSessionMessages(
                reconnectSessionId,
              ) ?? [],
              queueVisitRef.current,
            );
          }
          const reconnectIdentity =
            sessionApi.getSessionIdentity(reconnectSessionId);
          const snapshot = resolveChatRequestSnapshot(
            data,
            reconnectIdentity,
            {},
            selectedAgent,
          );
          const syncKey = `${snapshot.agentId}:${reconnectSessionId}`;
          if (queueSessionIdRef.current === reconnectSessionId) {
            const state = syncForVisit(syncKey);
            state.sawRunning = true;
            state.resumeAttempted = true;
          }
          const syncState = activeRunSyncRef.current;
          const recovery = syncState.recovery;
          const releaseAttempt = () => {
            if (
              syncState.key === syncKey &&
              activeRunSyncRef.current === syncState &&
              queueVisitRef.current === syncState.visit &&
              syncState.recovery === recovery
            )
              syncState.resumeAttempted = false;
          };
          // Attaching to a live turn only invalidates this session's stop.
          clearTurnStopped(snapshot.sessionId);
          headers["X-Agent-Id"] = snapshot.agentId;
          const usageTurn = useTurnUsageStore
            .getState()
            .beginTurn(snapshot.agentId, snapshot.sessionId);
          const priorRunId = syncState.key === syncKey ? syncState.runId : null;
          // A queued successor may start between refreshing history and attaching.
          const query = new URLSearchParams({ materialized_replay: "1" });
          if (priorRunId) query.set("expected_run_id", priorRunId);
          let response: Response;
          try {
            response = await runCancellation.current.bind(
              syncKey,
              data.signal,
              fetch(getApiUrl(`/console/chat?${query}`), {
                method: "POST",
                headers,
                body: JSON.stringify({
                  reconnect: true,
                  session_id: snapshot.sessionId,
                  user_id: snapshot.userId,
                  channel: snapshot.channel,
                }),
                signal: data.signal,
              }),
            );
          } catch (error) {
            releaseAttempt();
            throw error;
          }
          if (!response.ok) releaseAttempt();

          const displayChatId = chatIdRef.current;
          const canonicalChatId = displayChatId
            ? sessionApi.getRealIdForSession(displayChatId) || displayChatId
            : null;

          const attachedRunId = response.headers?.get("X-QwenPaw-Run-Id");
          if (
            activeRunSyncRef.current === syncState &&
            syncState.key === syncKey &&
            syncState.runId === priorRunId
          ) {
            if (attachedRunId) syncState.runId = attachedRunId;
            else if (response.ok && priorRunId) recheckActiveRunRef.current?.();
          }
          // Fast-forward the replayed section: render the already
          // generated part instantly instead of re-animating it.
          return wrapChatResponseUsageStream(
            batchLiveChatDeltas(
              wrapReplayFastForward(response, "materialized", () => {
                if (displayChatId && canonicalChatId) {
                  recoverReplayOverflow(
                    displayChatId,
                    canonicalChatId,
                    snapshot.agentId,
                  );
                }
              }),
              data.signal,
            ),
            chatRef,
            usageTurn,
            usesQwenPawBackend
              ? () =>
                  document.dispatchEvent(new Event(SESSION_LIST_REFRESH_EVENT))
              : undefined,
          );
        },
      },
      customToolRenderConfig: withGenericFallback(mergedToolRenderers),
      request: requestOptions,
      cards: {
        // CoPaw still owns assistant Markdown/media/artifact rendering. User
        // request extensions use the SDK's public request seam above.
        AgentScopeRuntimeResponseCard: HostResponseCard,
        [HISTORY_MESSAGE_WINDOW_CARD]: HistoryMessageWindowCard,
        Audios: DownloadableAudios,
        ...pluginCards,
      },
      actions: {
        list: [
          {
            icon: (
              <span title={t("common.copy")}>
                <Copy />
              </span>
            ),
            onClick: ({ data }: { data: CopyableResponse }) => {
              void copyResponse(data);
            },
          },
          // With session controls each turn asks the server: the Harness that
          // ran it decides.
          ...(sessionControls ||
          usesQwenPawBackend ||
          (backendCapabilities?.fork_mode &&
            backendCapabilities.fork_mode !== "none")
            ? [
                {
                  key: "fork",
                  render: ({ data }: { data: CopyableResponse }) => (
                    <TurnForkAction
                      data={data}
                      chatId={backendChatId || undefined}
                      agentId={selectedAgent}
                      onFork={forkResponse}
                      title={t("chat.fork")}
                    />
                  ),
                },
              ]
            : []),
          {
            render: ({
              data,
            }: {
              data: { created_at?: number; completed_at?: number };
            }) => {
              return (
                <span style={timestampStyle}>
                  {formatMessageTime(
                    data?.completed_at ?? data?.created_at ?? 0,
                  )}
                </span>
              );
            },
          },
          ...(sessionControls && (usesQwenPawBackend || useSessionControls)
            ? [
                {
                  key: "regenerate",
                  render: ({ data }: { data: CopyableResponse }) => (
                    <TurnRegenerateAction
                      data={data}
                      title={t("chat.regenerateWith", { harness: harnessName })}
                      onRegenerate={regenerateTurn}
                    />
                  ),
                },
              ]
            : []),
          ...pluginActions,
        ],
        replace: !usesQwenPawBackend && !useSessionControls,
        right: false,
      },
      requestActions: {
        list: [
          {
            render: ({ data }: { data: { created_at?: number } }) => {
              return (
                <span style={timestampStyle}>
                  {formatMessageTime(data?.created_at ?? 0)}
                </span>
              );
            },
          },
          {
            icon: (
              <span title={t("common.copy")}>
                <Copy />
              </span>
            ),
            onClick: ({ data }: { data: { input?: unknown[] } }) => {
              const text = (data?.input || [])
                .map(extractUserMessageText)
                .join("\n")
                .trim();
              if (text) {
                void copyText(text)
                  .then(() => message.success(t("common.copied")))
                  .catch(() => message.error(t("common.copyFailed")));
              }
            },
          },
          ...pluginRequestActions,
        ],
      },
    } as unknown as IAgentScopeRuntimeWebUIOptions;
  }, [
    customFetch,
    pluginsLoading,
    cancelPendingHistoryInteraction,
    navigateToHistoryUserMessage,
    copyResponse,
    forkResponse,
    regenerateTurn,
    getSubmitScope,
    onDraftChange,
    onDraftConsumed,
    chatLoading,
    handleFileUpload,
    uploadDraftFiles,
    removeDraftFile,
    t,
    i18n.language,
    isDark,
    previewTheme,
    multimodalCaps,
    toolRenderConfig,
    extScalar,
    extLists,
    consoleSkills,
    loopAvailableModes,
    advisorConversation,
    backendChatId,
    backendDraft,
    harnessChatId,
    decisionModelConfigured,
    handleDecisionConfiguredChange,
    selectedAgent,
    selectedAgentBackend,
    backendCatalog,
    previewChoice,
    chooseBackend,
    waitingForApproval,
    turnRunning,
    queueVisit,
    lockReason,
    setupHarness,
    harnessName,
    backendReady,
    backendSaving,
    refreshSelection,
    settingsLocked,
    savePreferences,
    backendView.settings,
    useSessionControls,
    backendCapabilities,
    selectionHold,
    sessionControls,
    effectiveApproval,
    usesQwenPawBackend,
    supportsConsoleInput,
    supportsAttachments,
    runningConfigApprovalLevel,
    captureRequestContext,
    queueSessionId,
    onFileCardClick,
    whisperChecked,
    whisperEnabled,
    handleWhisperTranscription,
    isComposingRef,
    message,
    showSenderBeforeUI,
    showModelPicker,
    preselectionNotice,
    showDetachedRunStop,
    stoppingDetachedRun,
    scheduleNextSend,
    stopBackendRun,
    syncForVisit,
    settleStoppedRun,
    pauseConsoleQueue,
    updateWaitingInput,
    restoreWaitingInput,
    handleQueueEdit,
    handleQueueReorder,
    sendQueueInput,
    enqueueComposerInput,
    getObservedRunId,
    handleQueueClear,
    clearConsoleQueue,
    handleQueuePauseResume,
    handleCompactCommand,
    handleNewCommand,
    sessionScope,
    filesWorkspaceOpen,
    toggleFilesWorkspace,
    terminalOpen,
    terminalEnabled,
    terminalDisabledReason,
    toggleTerminal,
    bgBackendSessionId,
    chatId,
    sdkSessionApi,
    sdkSessionAdapter,
    isSessionTransition,
    queueKey,
    queueVisit,
    recoverReplayOverflow,
  ]);

  const filesDrawerClass =
    filesDrawerState.kind === "closed"
      ? ""
      : filesDrawerState.kind === "preview"
      ? styles.filesPreviewOpen
      : styles.filesWorkspaceOpen;

  return (
    <TerminalDock
      scope={sessionScope}
      isDark={isDark}
      open={!isSessionTransition && terminalEnabled && terminalOpen}
      setOpen={setTerminalOpen}
    >
      <div
        className={`${styles.chatPageRoot} ${filesDrawerClass}`}
        onClickCapture={handleInternalFileLink}
      >
        {/* Main chat area */}
        <div className={styles.chatMainArea}>
          {extLists[ChatList.panels].map(
            ({ pluginId, registrationId, item }) => (
              <PluginSlotBoundary
                key={registrationId}
                pluginId={pluginId}
                slot={ChatList.panels}
              >
                <item.render
                  agentId={selectedAgent}
                  chatId={backendChatId}
                  selection={panelSelection}
                  approvalLevel={
                    usesQwenPawBackend
                      ? panelApprovalLevel ?? runningConfigApprovalLevel
                      : undefined
                  }
                  createChat={createPanelChat}
                  refreshHistory={refreshPanelHistory}
                />
              </PluginSlotBoundary>
            ),
          )}
          <div
            ref={chatMessagesAreaRef}
            onClick={focusMessageScrollerOnClick}
            onScrollCapture={handleHistoryScroll}
            className={[
              styles.chatMessagesArea,
              historyViewActive && styles.historyMode,
              isWideMode && styles.wideMode,
              advisorConversation && styles.advisorComposer,
            ]
              .filter(Boolean)
              .join(" ")}
          >
            <ChatBottomFollow
              rootRef={chatMessagesAreaRef}
              controllerRef={bottomFollowRef}
              sessionId={chatId}
              disabled={historyViewActive || isSessionTransition}
            />
            {!chatLoading && backendView.delivery_notice && (
              <Alert
                banner
                className={styles.historyNotice}
                type="warning"
                message={t(
                  backendView.delivery_notice === "unknown"
                    ? "chat.harnessDeliveryUnknown"
                    : "chat.harnessDeliveryNotSent",
                )}
              />
            )}
            {historyLoadFailed && (
              <Alert
                banner
                className={styles.historyNotice}
                icon={<TriangleAlert size={16} />}
                type="error"
                message={t(
                  "chat.olderHistoryLoadFailed",
                  "Failed to load older messages",
                )}
                action={
                  <Tooltip title={t("common.retry", "Retry")}>
                    <Button
                      aria-label={t("common.retry", "Retry")}
                      icon={<RotateCw size={15} />}
                      size="small"
                      type="text"
                      onClick={() => {
                        const target = chatMessagesAreaRef.current;
                        if (!target) return;
                        historyLoadFailedRef.current = false;
                        loadOlderHistory(target);
                      }}
                    />
                  </Tooltip>
                }
              />
            )}
            <LongTextPasteProvider
              enabled={supportsAttachments}
              scopeKey={queueKey}
            >
              <RichFileReferenceInputProvider
                onOpenReference={(reference, trigger) =>
                  void openInlineFileReference(reference, trigger)
                }
              >
                <ChatSessionTransition
                  adapter={sdkSessionAdapter}
                  sessionId={chatId}
                  pending={isSessionTransition}
                  error={routeResolution.error}
                  onRetry={retrySession}
                >
                  {!isAgentTransition && (
                    <ExpansionContext.Provider value={queueVisit.expansion}>
                      <HandoffPreview
                        enabled={
                          !!backendView.needs_handoff &&
                          backendReady &&
                          !backendSaving &&
                          !isSessionTransition &&
                          sessionControls &&
                          (usesQwenPawBackend || useSessionControls)
                        }
                      >
                        <AgentScopeRuntimeWebUI
                          ref={chatRef}
                          key={refreshKey}
                          options={options}
                        />
                      </HandoffPreview>
                    </ExpansionContext.Provider>
                  )}
                </ChatSessionTransition>
              </RichFileReferenceInputProvider>
            </LongTextPasteProvider>
            <QuoteSelection
              containerRef={chatMessagesAreaRef}
              scopeKey={queueKey}
              enabled={!isSessionTransition && !isAgentTransition}
            />
          </div>

          {/* Rate-limit guidance banner */}
          {usesQwenPawBackend && rateLimitAlternatives.length > 0 && (
            <div className={styles.rateLimitBanner}>
              <span className={styles.rateLimitText}>
                {t("chat.rateLimitMessage")}
              </span>
              <div className={styles.rateLimitActions}>
                {rateLimitAlternatives.slice(0, 3).map((alt) => (
                  <Button
                    key={`${alt.provider_id}/${alt.model_id}`}
                    size="small"
                    type="default"
                    onClick={async () => {
                      try {
                        await providerApi.setActiveLlm({
                          provider_id: alt.provider_id,
                          model: alt.model_id,
                          scope: "agent",
                          agent_id: selectedAgent,
                        });
                        window.dispatchEvent(new CustomEvent("model-switched"));
                        message.success(
                          t("chat.rateLimitSwitched", {
                            model: alt.model_name,
                          }),
                        );
                        setRateLimitAlternatives([]);
                      } catch {
                        message.error(t("modelSelector.switchFailed"));
                      }
                    }}
                  >
                    {alt.model_name}
                  </Button>
                ))}
                <Button
                  size="small"
                  type="link"
                  onClick={() => setRateLimitAlternatives([])}
                >
                  {t("common.close")}
                </Button>
              </div>
            </div>
          )}

          <ApprovalQueueOverlay
            focusedRequestId={approvalRequestId}
            focusKey={location.key}
            items={Array.from(
              chatId && !isSessionTransition ? approvalRequests.values() : [],
            )}
            renderItem={(request) => {
              const renderer = approvalRenderers.get(request.sourceType);
              const CustomApprovalCard = renderer?.item.render;
              const defaultApprovalCard = (
                <ApprovalCard
                  requestId={request.requestId}
                  agentId={request.agentId}
                  toolName={request.toolName}
                  toolSource={request.toolSource}
                  severity={request.severity}
                  findingsCount={request.findingsCount}
                  findingsSummary={request.findingsSummary}
                  toolParams={request.toolParams}
                  reasoning={request.reasoning}
                  createdAt={request.createdAt}
                  timeoutSeconds={request.timeoutSeconds}
                  sessionId={request.sessionId}
                  rootSessionId={request.rootSessionId}
                  isGeneralized={request.isGeneralized}
                  exactTarget={request.exactTarget}
                  similarTarget={request.similarTarget}
                  approvalBehavior={request.approvalBehavior}
                  onApprove={(reqId, scope) => handleApprove(reqId, scope)}
                  onDeny={handleDeny}
                  onCancel={() => {
                    const routeChatId = chatIdRef.current;
                    const routeIdentity =
                      sessionApi.getSessionIdentity(routeChatId);
                    const rootSessionId =
                      request.rootSessionId || request.sessionId;
                    const resolvedChatId = resolveBackendChatId(routeChatId);

                    if (
                      !isSessionTransitionRef.current &&
                      rootSessionId &&
                      routeIdentity.sessionId === rootSessionId &&
                      resolvedChatId
                    ) {
                      console.log(
                        "[Chat] Calling stopChat with:",
                        resolvedChatId,
                      );
                      chatApi
                        .stopChat(resolvedChatId)
                        .then(() => {
                          console.log("[Chat] stopChat succeeded");
                          setApprovals((prev) =>
                            prev.filter(
                              (item) => item.root_session_id !== rootSessionId,
                            ),
                          );
                        })
                        .catch((err) => {
                          console.error("[Chat] stopChat failed:", err);
                        });
                    } else {
                      console.warn(
                        "[Chat] Ignoring stale approval cancel target",
                      );
                    }
                  }}
                />
              );
              return CustomApprovalCard ? (
                <PluginSlotBoundary
                  slot={`approval:${request.sourceType}`}
                  pluginId={renderer.pluginId}
                  fallback={defaultApprovalCard}
                >
                  <CustomApprovalCard
                    approval={request}
                    onResolved={() => dismissApproval(request.requestId)}
                  />
                </PluginSlotBoundary>
              ) : (
                defaultApprovalCard
              );
            }}
          />

          <Modal
            open={usesQwenPawBackend && showModelPrompt}
            closable={false}
            footer={null}
            width={480}
            styles={{
              content: isDark
                ? {
                    background: "var(--app-surface)",
                    boxShadow: "0 8px 32px rgba(0,0,0,0.5)",
                  }
                : undefined,
            }}
          >
            <Result
              icon={
                <ExclamationCircleOutlined
                  size="1em"
                  style={{ color: "#faad14" }}
                />
              }
              title={
                <span
                  style={{
                    color: isDark ? "rgba(255,255,255,0.88)" : undefined,
                  }}
                >
                  {t("modelConfig.promptTitle")}
                </span>
              }
              subTitle={
                <span
                  style={{
                    color: isDark ? "rgba(255,255,255,0.55)" : undefined,
                  }}
                >
                  {t("modelConfig.promptMessage")}
                </span>
              }
              extra={[
                <Button key="skip" onClick={() => setShowModelPrompt(false)}>
                  {t("modelConfig.skipButton")}
                </Button>,
                <Button
                  key="configure"
                  type="primary"
                  icon={<SettingOutlined size="1em" />}
                  onClick={() => {
                    setShowModelPrompt(false);
                    navigate("/models");
                  }}
                >
                  {t("modelConfig.configureButton")}
                </Button>,
              ]}
            />
          </Modal>
        </div>
        {/* End of main chat area */}
        <AnimatePresence initial={false} mode="popLayout">
          {!isSessionTransition && filesDrawerState.kind !== "closed" ? (
            <FilesDrawer
              key="session-files-drawer"
              state={filesDrawerState}
              dispatch={dispatchFilesDrawer}
              scope={sessionScope}
            />
          ) : null}
        </AnimatePresence>
      </div>
    </TerminalDock>
  );
}
