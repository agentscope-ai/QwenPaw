import { draftKey } from "../../features/conversation/domain/inputDraft";
import { ExecutionIssue } from "../../features/conversation/runtime/executionIssue";
import {
  Ellipsis,
  FolderOpen,
  Paperclip,
  RefreshCw,
  SquareTerminal,
} from "lucide-react";
import type { ThinkingView } from "../../features/thinking/types";
import { ConversationFileDrawer } from "../../features/conversation/components/ConversationFileDrawer";
import type { FilePreviewReadResult } from "../../features/conversation/components/ConversationFilePreview";
import { createToolCardOwner } from "../../features/conversation/components/plugins/toolControlOwner";
import { ToolCallControlContext } from "../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { Button } from "antd";
import { chatApi, type ConsoleQueueInput } from "../../api/modules/chat";
import { loadSessionModel } from "../../features/session-settings/sessionModel";
import { QuoteSelection } from "../Chat/QuoteSelection";
import {
  useSessionTerminalOpen,
  useTerminalSurfaceStore,
} from "../../stores/terminalSurfaceStore";
import TerminalDock from "../../features/terminal/TerminalDock";
import { migrateTerminalGroup } from "../../features/terminal/terminalIdentity";
import { useTerminalEnabled } from "../../features/terminal/useTerminalEnabled";
import { useTheme } from "../../contexts/ThemeContext";
import { useChatWidth } from "../../utils/chatLayoutPreference";
import type { WelcomeRenderProps } from "../../plugins/registry/types";
import { useSteerSync } from "../../features/conversation/hooks/useSteerSync";
import type { ApprovalActivity } from "../../features/conversation/components/ConversationApprovals";
import { SteerReceipts } from "../../features/conversation/components/SteerReceipts";
import { useConversationLoop } from "../../features/conversation/hooks/useConversationLoop";
import { SettingsFeedback } from "../../features/conversation/components/composer/SettingsFeedback";
import { ConversationLoop } from "../../features/conversation/components/composer/ConversationLoop";
import {
  ConversationViewport,
  HistoryButton,
  type TimelineHandle,
} from "../../features/conversation/components/ConversationViewport";
import { ConversationErrorNotice } from "../../features/conversation/components/ConversationErrorNotice";
import { ConversationNavigation } from "../../features/conversation/components/ConversationNavigation";
import {
  navigationRowKey,
  type NavigationItem,
} from "../../features/conversation/domain/navigation";
import { conversationActivity } from "../../features/conversation-host/activityGate";
import { useFileTrigger } from "../../features/conversation/hooks/useFileTrigger";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import { ConversationUsage } from "../../features/conversation/components/composer/ConversationUsage";
import { ExecutionNotices } from "../../features/conversation/components/ExecutionNotices";
import {
  ConversationVersionSlot,
  useConversationVersionState,
} from "../../features/conversation-host/useConversationVersionState";
import { bindChatSubmit } from "../../plugins/hostSdk/chatSubmit";
import { useConversationPlaceholder } from "../../features/conversation/hooks/useConversationPlaceholder";
import {
  ConversationPluginHeader,
  ConversationPluginNodes,
  ConversationPluginDisclaimer,
} from "../../features/conversation/components/plugins/ConversationChrome";
import type { ConversationFile } from "../../features/conversation/components/MessageContent";
import type { createInputRecall } from "../../features/conversation/transport/inputRecall";
import {
  Suspense,
  type ComponentProps,
  useCallback,
  useContext,
  useId,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import { captureSubmissionPreparation } from "../../features/conversation/runtime/submissionSettings";
import type { createConversationActivation } from "../../features/conversation/runtime/activation";
import type { ChatNextProps } from "./index";
import { ConversationTimeline } from "../../features/conversation/components/ConversationTimeline";
import type {
  ConversationComposerHandle,
  ComposerActivity,
} from "../../features/conversation/components/composer/ConversationComposer";
import styles from "./index.module.less";
import recoveryStyles from "../../features/conversation/components/ConversationErrorNotice.module.less";
import { useAgentStore } from "../../stores/agentStore";
import {
  supportsAgentAttachments,
  useBackendCapabilities,
} from "../../utils/agentBackend";
import { useUploadLimitStore } from "../../stores/uploadLimitStore";
import { useCommandTrigger } from "../../features/conversation/hooks/useCommandTrigger";
import { getPendingProjectDirectory } from "../../features/project-directory/pendingProjectDirectory";
import { listenForProjectDirectoryChanges } from "../../features/project-directory/projectDirectoryChangeEvent";
import {
  editorCopyScopeKey,
  sessionFilesScopeKey,
} from "../../features/files-workspace/filesWorkspaceScope";

const INLINE_HEADER_WIDTH = 560;
const noSubscription = () => () => {};
const ConversationAttachmentWarning = lazyWithRetry(() =>
  import(
    "../../features/conversation/components/composer/ConversationAttachmentWarning"
  ).then((module) => ({ default: module.ConversationAttachmentWarning })),
);

const ConversationRateLimit = lazyWithRetry(() =>
  import("../../features/conversation/components/ConversationRateLimit").then(
    (module) => ({ default: module.ConversationRateLimit }),
  ),
);

const ConversationBackgroundTasks = lazyWithRetry(
  () =>
    import(
      "../../features/conversation/components/ConversationBackgroundTasks"
    ).then((module) => ({ default: module.ConversationBackgroundTasks })),
  "Conversation/BackgroundTasks",
);
const ConversationWorkspace = lazyWithRetry(
  () =>
    import("../../features/conversation/components/ConversationWorkspace").then(
      (module) => ({ default: module.ConversationWorkspace }),
    ),
  "Conversation/Workspace",
);
const ConversationWelcome = lazyWithRetry(
  () =>
    import(
      "../../features/conversation/components/plugins/ConversationWelcome"
    ).then((module) => ({ default: module.ConversationWelcome })),
  "Conversation/Welcome",
);

const ConversationSettings = lazyWithRetry(
  () =>
    import(
      "../../features/conversation/components/composer/ConversationSettings"
    ).then((module) => ({ default: module.ConversationSettings })),
  "Conversation/ConversationSettings",
);
const ConversationApprovals = lazyWithRetry(
  () =>
    import("../../features/conversation/components/ConversationApprovals").then(
      (module) => ({ default: module.ConversationApprovals }),
    ),
  "Conversation/ConversationApprovals",
);
const ConversationComposer = lazyWithRetry(
  () =>
    import(
      "../../features/conversation/components/composer/ConversationComposer"
    ).then((module) => ({ default: module.ConversationComposer })),
  "Conversation/ConversationComposer",
);

type Activation = ReturnType<typeof createConversationActivation>;

export default function ActiveConversation({
  initialText,
  draftVisit,
  onInitialTextAccepted,
  activation,
  agentId,
  title,
  titleControls,
  triggers,
  toolbar,
  onOpenReference,
  onCreated,
  onForked,
  approvals,
  approvalRequestId,
  approvalFocusKey,
}: Omit<ChatNextProps, "target" | "createRuntime" | "createDraft"> & {
  activation: Activation;
  agentId: string;
}) {
  const { t } = useTranslation();
  const { isDark } = useTheme();
  const width = useChatWidth();
  const versionSlot = useContext(ConversationVersionSlot);
  const toolsId = useId();
  const toolsRoot = useRef<HTMLDivElement>(null);
  const toolsTrigger = useRef<HTMLButtonElement>(null);
  const versionMount = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!versionSlot) return;
    versionSlot(versionMount.current, toolsTrigger.current);
    return () => versionSlot(null);
  }, [versionSlot]);
  const [toolsOpen, setToolsOpen] = useState(false);
  const header = useRef<HTMLElement>(null);
  const [directorySlot, setDirectorySlot] = useState<HTMLDivElement | null>(
    null,
  );
  const [taskSlot, setTaskSlot] = useState<HTMLDivElement | null>(null);
  const [inlineTools, setInlineTools] = useState(false);
  useLayoutEffect(() => {
    const node = header.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setInlineTools(entry.contentRect.width >= INLINE_HEADER_WIDTH);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    if (!toolsOpen) return;
    const root = toolsRoot.current;
    const close = () => {
      setToolsOpen(false);
      toolsTrigger.current?.focus();
    };
    const select = (event: MouseEvent) => {
      const button =
        event.target instanceof Element &&
        event.target.closest("button:enabled");
      if (button && button !== toolsTrigger.current) close();
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      close();
    };
    const dismiss = (event: Event) => {
      if (
        event.target instanceof Node &&
        !toolsRoot.current?.contains(event.target)
      )
        setToolsOpen(false);
    };

    root?.addEventListener("keydown", escape);
    root?.addEventListener("click", select);
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);

    return () => {
      root?.removeEventListener("keydown", escape);
      root?.removeEventListener("click", select);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [toolsOpen, inlineTools]);
  const terminal = useTerminalEnabled();
  const timeline = useRef<TimelineHandle>(null);
  const quoteContainer = useRef<HTMLDivElement>(null);
  const [composerReady, setComposerReady] = useState(false);
  const composerHandle = useRef<ConversationComposerHandle>(null);
  const focusComposer = useCallback(() => composerHandle.current?.focus(), []);
  const workspaceButton = useRef<HTMLButtonElement>(null);
  const [workspaceSource, setWorkspaceSource] = useState<"inline" | "menu">();
  const workspaceFocusReturn = useRef<typeof workspaceSource>();
  const closeWorkspace = () => {
    workspaceFocusReturn.current = workspaceSource;
    setWorkspaceSource(undefined);
  };
  useLayoutEffect(() => {
    const source = workspaceFocusReturn.current;
    if (workspaceSource || !source) return;
    if (source === "inline" && header.current) {
      // Closing the split can restore the inline button before ResizeObserver fires.
      const inline =
        header.current.getBoundingClientRect().width >= INLINE_HEADER_WIDTH;
      if (inline !== inlineTools) {
        setInlineTools(inline);
        return;
      }
    }
    workspaceFocusReturn.current = undefined;
    const target =
      source === "inline" && inlineTools ? workspaceButton : toolsTrigger;
    target.current?.focus({ preventScroll: true });
  }, [workspaceSource, inlineTools]);
  const [, setProjectRevision] = useState(0);
  const [activeUserKey, setActiveUserKey] = useState<string>();
  const [interactionVersion, setInteractionVersion] = useState(0);
  const [locateKey, setLocateKey] = useState<{ key: string }>();
  const pendingTarget = useRef<NavigationItem>();
  useLayoutEffect(() => {
    if (locateKey) timeline.current?.locate(locateKey.key);
  }, [locateKey]);
  const placeholder = useConversationPlaceholder();
  const agent = useAgentStore((store) =>
    store.agents.find((row) => row.id === agentId),
  );
  // The collapsed sidebar does not mount AgentSelector on first load.
  const needsAgents = useAgentStore((store) => store.agents.length === 0);
  const refreshAgents = useAgentStore((store) => store.refreshAgents);
  const [agentAttempt, setAgentAttempt] = useState(0);
  const [agentLoadFailed, setAgentLoadFailed] = useState(false);
  useEffect(() => {
    if (!needsAgents) return;
    let active = true;
    setAgentLoadFailed(false);
    void refreshAgents().catch(() => {
      if (active) setAgentLoadFailed(true);
    });
    return () => {
      active = false;
    };
  }, [needsAgents, refreshAgents, agentAttempt]);
  const capabilities = useBackendCapabilities(agent);
  const attachmentsSupported = Boolean(
    agent && supportsAgentAttachments(agent.backend, capabilities),
  );
  const uploadLimit = useUploadLimitStore((store) => store.uploadMaxSizeMb);
  const attachmentTitle =
    uploadLimit === null
      ? undefined
      : t("chat.attachments.fileSizeLimit", { limit: uploadLimit });
  const [modelBusy, setModelBusy] = useState(false);
  const [attachmentModel, setAttachmentModel] = useState<ThinkingView>();
  const [maxInputLength, setMaxInputLength] = useState<number | null>();
  const approvalActivity = useRef<ApprovalActivity>({
    running: false,
    unknown: false,
  });
  const reportApproval = useCallback((activity: ApprovalActivity) => {
    approvalActivity.current = activity;
  }, []);
  const [controls, setControls] = useState<Record<string, unknown>>();
  const [fileError, setFileError] = useState("");
  const [commandError, setCommandError] = useState("");
  const [preview, setPreview] = useState<{
    file: ConversationFile;
    trigger: HTMLElement;
    onReadResult?: (result: FilePreviewReadResult) => void;
  }>();
  const addFiles = (files: readonly File[]) => {
    setFileError("");
    if (!attachmentsSupported) return;
    try {
      for (const file of files)
        activation.addFile(
          file,
          useUploadLimitStore.getState().uploadMaxSizeMb,
        );
    } catch (error) {
      setFileError(error instanceof Error ? error.message : String(error));
    }
  };
  const commands = useCommandTrigger(agentId);
  const state = useSyncExternalStore(
    activation.subscribe,
    activation.getSnapshot,
  );
  const queueChatId =
    agent?.backend === "qwenpaw" && state.session?.channel === "console"
      ? state.session.chatId
      : undefined;
  const [queueOpen, setQueueOpen] = useState(false);
  const [queueItems, setQueueItems] = useState<ConsoleQueueInput[]>([]);
  const [queueError, setQueueError] = useState(false);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueRevision, refreshQueue] = useState(0);
  const [queueMutating, setQueueMutating] = useState(false);
  const queuePanelId = useId();
  useEffect(() => {
    if (!queueChatId || !queueOpen) return;
    const abort = new AbortController();
    let reading = false;
    let needsSync = false;
    let previousIds: string[] | undefined;
    const refresh = async () => {
      if (reading || document.hidden) return;
      reading = true;
      try {
        const items = await chatApi.getChatQueue(
          queueChatId,
          agentId,
          abort.signal,
        );
        if (abort.signal.aborted) return;
        const ids = items.map((item) => item.input_id);
        needsSync ||= previousIds?.some((id) => !ids.includes(id)) ?? false;
        const run = activation.getSnapshot().conversation?.execution;
        if (needsSync && run?.connection === "disconnected" && !run.stopping) {
          needsSync = false;
          void activation.resume();
        }
        previousIds = ids;
        setQueueItems(items);
        setQueueError(false);
      } catch {
        if (!abort.signal.aborted) setQueueError(true);
      } finally {
        reading = false;
        if (!abort.signal.aborted) setQueueLoading(false);
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 2500);
    return () => {
      abort.abort();
      window.clearInterval(timer);
    };
  }, [activation, agentId, queueChatId, queueOpen, queueRevision]);
  const mutateQueue = async (operation: () => Promise<unknown>) => {
    if (queueMutating || !queueChatId) return;
    const lease = conversationActivity.begin(
      { agentId, chatId: queueChatId },
      "prepare",
    );
    if (!lease) return;
    setQueueMutating(true);
    try {
      await operation();
      refreshQueue((current) => current + 1);
    } catch {
      setQueueError(true);
    } finally {
      lease.release();
      setQueueMutating(false);
    }
  };
  // Invalidate stale abandonment prompts when a task settles, without
  // rerendering the page for every output chunk or list poll.
  useSyncExternalStore(
    state.backgroundTasks?.subscribe ?? noSubscription,
    () => state.backgroundTasks?.getSwitchState(),
  );
  const settingsPending = useSyncExternalStore(
    conversationActivity.subscribe,
    () =>
      conversationActivity.hasPendingSettings({
        agentId,
        chatId: state.session?.chatId ?? "",
      }),
  );
  const settingsBusy = modelBusy || settingsPending;
  const attachmentsBlocked =
    state.attachments.length > 0 && !attachmentsSupported;
  const toolCardOwner = useMemo(
    () =>
      state.toolControl && state.backgroundTasks
        ? createToolCardOwner(state.toolControl, state.backgroundTasks)
        : undefined,
    [state.toolControl, state.backgroundTasks],
  );
  const readPluginModel = useCallback(async () => {
    if (agent?.backend !== "qwenpaw") return null;
    const result = await loadSessionModel(agentId, {
      sessionId: state.settingsId,
      chatId: state.session?.chatId,
    });
    return result.active_llm
      ? {
          provider_id: result.active_llm.provider_id,
          model_id: result.active_llm.model,
        }
      : null;
  }, [agent?.backend, agentId, state.settingsId, state.session?.chatId]);
  const [terminalIdentity, setTerminalIdentity] = useState(state.settingsId);
  const terminalScopeKey = sessionFilesScopeKey(agentId, terminalIdentity);
  const terminalOpen = useSessionTerminalOpen(terminalScopeKey);
  const setTerminalOpen = useCallback(
    (open: boolean) => {
      useTerminalSurfaceStore.getState().setSessionOpen(terminalScopeKey, open);
    },
    [terminalScopeKey],
  );
  useEffect(() => {
    if (terminal.confirmed && !terminal.enabled) setTerminalOpen(false);
  }, [terminal.confirmed, terminal.enabled, setTerminalOpen]);

  useLayoutEffect(() => {
    if (!state.session) return;
    const canonical = `conversation-next:${state.session.chatId}`;
    if (terminalIdentity === canonical) return;
    migrateTerminalGroup(agentId, terminalIdentity, canonical);
    useTerminalSurfaceStore
      .getState()
      .migrateSession(
        sessionFilesScopeKey(agentId, terminalIdentity),
        sessionFilesScopeKey(agentId, canonical),
      );
    setTerminalIdentity(canonical);
  }, [agentId, terminalIdentity, state.session]);
  useLayoutEffect(
    () =>
      listenForProjectDirectoryChanges((key) => {
        if (key === sessionFilesScopeKey(agentId, state.settingsId))
          setProjectRevision((value) => value + 1);
      }),
    [agentId, state.settingsId],
  );
  const loop = useConversationLoop({
    agentId,
    native: agent?.backend === "qwenpaw",
    chatId: state.session?.chatId,
    modes: commands.modes,
    connection: state.conversation?.execution.connection,
    tracking: state.conversation?.execution.tracking,
  });
  useSteerSync(activation, agent?.backend === "qwenpaw", state.session?.chatId);
  const files = useFileTrigger(
    agentId,
    state.settingsId,
    state.session?.chatId,
  );
  const referenceLookup = useRef<AbortController>();
  // The file trigger changes identity when the effective project changes.
  useLayoutEffect(() => () => referenceLookup.current?.abort(), [files]);
  const inputTriggers = useMemo(
    () => triggers ?? [commands.trigger, files],
    [triggers, commands.trigger, files],
  );
  const editorActivity = useRef<ComposerActivity>({
    composing: false,
    choosingPaste: false,
    editingReference: false,
    hasUnsentContent: false,
    submitting: false,
    uploading: false,
    recording: false,
    contentRevision: 0,
  });
  const editorReady = useRef(false);
  const pluginSubmitting = useRef(false);
  useLayoutEffect(
    () => () => {
      editorReady.current = false;
    },
    [],
  );
  const reportEditor = useCallback((next: ComposerActivity) => {
    editorReady.current = true;
    setComposerReady(true);
    editorActivity.current = next;
  }, []);
  useConversationVersionState(
    { agentId, chatId: state.session?.chatId ?? "" },
    () => {
      const current = activation.getSnapshot();
      const execution = current.conversation?.execution;
      const background = current.backgroundTasks?.getSwitchState();
      const editor = editorActivity.current;
      const unresolved =
        background === "unknown" ||
        approvalActivity.current.unknown ||
        Boolean(current.conversation?.steer.pending) ||
        current.creation?.outcome === "unknown" ||
        execution?.tracking === "unresolved" ||
        execution?.submission?.outcome === "unknown";
      const running =
        background === "running" ||
        approvalActivity.current.running ||
        current.submitting ||
        current.conversation?.steer.submitting ||
        editor.submitting ||
        editor.recording ||
        current.creation?.outcome === "creating" ||
        execution?.tracking === "active" ||
        execution?.stopping ||
        (execution && execution.connection !== "disconnected");
      const uploading = current.attachments.some(
        (item) => item.status === "uploading",
      );
      return {
        blocker: editor.editingReference
          ? "editing-attachment"
          : editor.composing
          ? "composing"
          : background === "checking"
          ? "session-transition"
          : unresolved
          ? "unresolved-submission"
          : running
          ? "running"
          : uploading
          ? "uploading"
          : undefined,
        hasUnsentContent:
          editor.hasUnsentContent || current.attachments.length > 0,
        contentRevision: editor.contentRevision,
        canAbandonTracking: Boolean(
          current.session &&
            unresolved &&
            !running &&
            !uploading &&
            !approvalActivity.current.unknown &&
            !current.conversation?.steer.pending &&
            current.creation?.outcome !== "unknown" &&
            !(
              execution?.submission?.outcome === "accepted" &&
              execution.tracking === "unresolved"
            ) &&
            execution?.connection === "disconnected",
        ),
      };
    },
    sessionFilesScopeKey(agentId, state.settingsId),
    composerReady &&
      (!state.session || state.conversation?.history.phase === "ready"),
  );
  const recallChatId = state.session?.chatId;
  const inputHint =
    placeholder ??
    (triggers
      ? undefined
      : recallChatId
      ? t("chat.composer.historyHint")
      : t("chat.composer.draftHint"));
  const recallFactory = useMemo(
    () =>
      recallChatId
        ? (signal: AbortSignal) => {
            const records = activation.getSnapshot().conversation?.records;
            let reader:
              | Promise<ReturnType<typeof createInputRecall>>
              | undefined;
            return {
              async move(older: boolean) {
                signal.throwIfAborted();
                reader ??= import(
                  "../../features/conversation/transport/inputRecall"
                ).then(({ createInputRecall }) => {
                  signal.throwIfAborted();
                  return createInputRecall(
                    { agentId, chatId: recallChatId },
                    signal,
                    records,
                  );
                });
                const recall = await reader;
                signal.throwIfAborted();
                return recall.move(older);
              },
            };
          }
        : undefined,
    [activation, agentId, recallChatId],
  );
  // An unknown send can be acknowledged by history after the input transaction
  // ends. Keep only this visit's settings cleanup, never replay the input.
  const [cleanupFailed, setCleanupFailed] = useState(false);
  const [pendingReceipt, setPendingReceipt] = useState<{
    requestId: string;
    confirm: () => void;
  }>();
  const submissionReceipt = state.conversation?.execution.submission;
  useLayoutEffect(() => {
    if (!pendingReceipt) return;
    const matches = pendingReceipt.requestId === submissionReceipt?.requestId;
    if (matches && submissionReceipt?.outcome === "unknown") return;
    setPendingReceipt(undefined);
    if (matches && submissionReceipt?.outcome === "accepted")
      pendingReceipt.confirm();
  }, [pendingReceipt, submissionReceipt]);
  const prepareSubmission = useCallback(
    (text: string) => {
      if (!agent)
        throw new Error(
          t("chat.agentLoading", "智能体信息尚未就绪，请稍后重试。"),
        );
      const settings = captureSubmissionPreparation({
        agentId,
        chatId: state.session?.chatId ?? null,
        settingsId: state.settingsId,
        native: agent.backend === "qwenpaw",
        controls,
      });
      if (agent.backend === "qwenpaw" && !loop.owner)
        throw new Error(t("chat.pluginSubmission.notReady"));
      const mode = loop.owner?.begin(text);
      const acknowledgeSettings = () => {
        // A local storage failure cannot reject an already accepted message.
        try {
          settings.settle("accepted");
          setCleanupFailed(false);
        } catch {
          setCleanupFailed(true);
        }
      };
      return {
        prepare: settings.prepare,
        text: mode?.text ?? text,
        settle(outcome: "accepted" | "rejected" | "unknown", steered = false) {
          if (!steered && outcome === "accepted") acknowledgeSettings();
          mode?.settle(steered ? "rejected" : outcome);
          if (!steered && outcome === "unknown") {
            const receipt =
              activation.getSnapshot().conversation?.execution.submission;
            if (receipt)
              setPendingReceipt({
                requestId: receipt.requestId,
                confirm() {
                  mode?.confirmReceipt();
                  acknowledgeSettings();
                },
              });
          }
          if (
            outcome !== "unknown" &&
            activation.getSnapshot().conversation?.execution.connection ===
              "disconnected"
          )
            void loop.owner?.refresh();
        },
      };
    },
    [
      agent,
      agentId,
      state.session?.chatId,
      state.settingsId,
      controls,
      loop.owner,
      activation,
      t,
    ],
  );
  const canSubmitPluginInput = useCallback(() => {
    const editor = editorActivity.current;
    const current = activation.getSnapshot();
    const scope = { agentId, chatId: current.session?.chatId ?? "" };
    // A plugin can submit before React commits a new disabled state.
    // Check live operations before importing files or starting a loop.
    return (
      editorReady.current &&
      !current.inputBlocked &&
      !settingsBusy &&
      !editor.composing &&
      !editor.choosingPaste &&
      !editor.editingReference &&
      !editor.recording &&
      !editor.submitting &&
      !editor.uploading &&
      !conversationActivity.isFrozen() &&
      !conversationActivity.hasPendingSettings(scope) &&
      conversationActivity.getOperations(scope).length === 0
    );
  }, [activation, agentId, settingsBusy]);
  useLayoutEffect(() => {
    if (!recallChatId) return;
    const binding = bindChatSubmit(async (input) => {
      if (input.agentId !== agentId || input.sessionId !== recallChatId)
        throw new Error(t("chat.pluginSubmission.staleConversation"));
      if (!canSubmitPluginInput())
        throw new Error(t("chat.pluginSubmission.notReady"));
      const preparation = prepareSubmission(input.query);
      const result = await activation.submitInput(
        input.query,
        [],
        agent?.backend === "qwenpaw",
        preparation,
      );
      preparation.settle(result.outcome, result.steered);
      if (result.outcome !== "accepted")
        throw new Error(
          result.outcome === "unknown"
            ? t(
                "chat.executionUnconfirmed",
                "执行结果尚未确认，请查看历史或恢复连接。",
              )
            : t("chat.pluginSubmission.notReady"),
        );
    });
    return () => binding.dispose();
  }, [
    activation,
    agentId,
    agent?.backend,
    recallChatId,
    canSubmitPluginInput,
    prepareSubmission,
    t,
  ]);
  const snapshot = state.conversation;
  const navigationRecords = state.conversation?.navigationRecords;
  useLayoutEffect(() => {
    // The history store can commit before the async seek returns its key.
    if (!pendingTarget.current || !navigationRecords) return;
    const key = navigationRowKey(pendingTarget.current, navigationRecords);
    if (key) timeline.current?.locate(key);
  }, [navigationRecords]);
  const activeUserId = snapshot?.records.find(
    (record) => record.key === activeUserKey,
  )?.message.id;
  const notifiedCreation = useRef<string>();
  useLayoutEffect(() => {
    if (
      state.creation?.outcome !== "confirmed" ||
      !state.session ||
      !onCreated ||
      notifiedCreation.current === state.creation.chat.id
    )
      return;
    notifiedCreation.current = state.creation.chat.id;
    onCreated(state.creation.chat);
  }, [state.creation, state.session, onCreated]);
  const run = snapshot?.execution;
  const unresolved =
    run?.tracking === "unresolved" || run?.submission?.outcome === "unknown";
  const busy = Boolean(
    run &&
      (run.tracking === "active" ||
        run.connection !== "disconnected" ||
        run.stopping),
  );
  const issue = state.error ?? run?.error;
  const error =
    issue instanceof ExecutionIssue
      ? t(`chat.executionIssue.${issue.reason}`, { status: issue.status })
      : issue;
  const stopError = run?.stopFailure?.error;
  const canShowWelcome = useCallback(() => {
    const current = activation.getSnapshot();
    if (current.submitting) return false;
    if (!current.session)
      return (
        current.creation?.outcome === "idle" ||
        current.creation?.outcome === "rejected"
      );
    const conversation = current.conversation;
    return (
      conversation?.history.phase === "ready" &&
      conversation.records.length === 0 &&
      !conversation.history.page?.has_more &&
      !conversation.history.hasNewer &&
      conversation.execution.tracking !== "active"
    );
  }, [activation]);
  const submitPluginInput = useCallback(
    (
      input: Parameters<WelcomeRenderProps["onSubmit"]>[0],
      requireWelcome: boolean,
    ) => {
      if (pluginSubmitting.current) return;
      pluginSubmitting.current = true;
      setCommandError("");
      void (async () => {
        try {
          if ((requireWelcome && !canShowWelcome()) || !canSubmitPluginInput())
            throw new Error(t("chat.pluginSubmission.notReady"));
          if (!Array.isArray(input.fileList ?? []))
            throw new Error("Invalid plugin attachment list");
          const files = (input.fileList ?? []).flat();
          if (files.length && !attachmentsSupported)
            throw new Error(
              t(
                "chat.attachments.unsupported",
                "当前智能体不支持附件，请移除附件后重试。",
              ),
            );
          if (!input.query.trim() && !files.length) return;
          const ids = activation.importUploadedFiles(files);
          const preparation = prepareSubmission(input.query);
          const result = await activation.submitInput(
            input.query,
            ids,
            agent?.backend === "qwenpaw",
            { ...preparation, requireIdle: requireWelcome },
          );
          preparation.settle(result.outcome, result.steered);
          if (result.outcome === "accepted") return;
          // The page already presents execution errors and recovery actions.
          const latest = activation.getSnapshot();
          const execution = latest.conversation?.execution;
          if (
            latest.error !== undefined ||
            execution?.error !== undefined ||
            latest.creation?.outcome === "unknown" ||
            execution?.tracking === "unresolved" ||
            execution?.submission?.outcome === "unknown"
          )
            return;
          setCommandError(
            result.outcome === "unknown"
              ? t(
                  "chat.executionUnconfirmed",
                  "提交结果尚未确认，请先核对，不要重复发送。",
                )
              : t("chat.pluginSubmission.notReady"),
          );
        } catch (cause) {
          setCommandError(
            cause instanceof Error ? cause.message : String(cause),
          );
        } finally {
          pluginSubmitting.current = false;
        }
      })();
    },
    [
      activation,
      agent?.backend,
      attachmentsSupported,
      canShowWelcome,
      canSubmitPluginInput,
      prepareSubmission,
      t,
    ],
  );
  type TimelineProps = ComponentProps<typeof ConversationTimeline>;
  const submitFromMessage = useCallback<NonNullable<TimelineProps["onSubmit"]>>(
    (input) => submitPluginInput(input, false),
    [submitPluginInput],
  );
  const forkMessage = useCallback<NonNullable<TimelineProps["onFork"]>>(
    async (row) => {
      if (onForked) onForked(await activation.fork(row));
    },
    [activation, onForked],
  );
  const previewPath = useCallback(
    async (
      path: string,
      trigger: HTMLElement,
      onReadResult?: (result: FilePreviewReadResult) => void,
      signal?: AbortSignal,
    ) => {
      referenceLookup.current?.abort();
      const controller = new AbortController();
      referenceLookup.current = controller;
      const cancel = () => controller.abort();
      signal?.addEventListener("abort", cancel, { once: true });
      try {
        const { resolveReferencePreview } = await import(
          "../../features/conversation/transport/workspaceMention"
        );
        const file = await resolveReferencePreview(
          path,
          {
            agentId,
            chatId: state.session?.chatId,
            projectDirOverride: state.session
              ? undefined
              : getPendingProjectDirectory(agentId, state.settingsId) ??
                undefined,
          },
          controller.signal,
        );
        if (!controller.signal.aborted && trigger.isConnected)
          setPreview({ file, trigger, onReadResult });
      } catch {
        if (!controller.signal.aborted) onReadResult?.("failed");
      } finally {
        signal?.removeEventListener("abort", cancel);
        if (referenceLookup.current === controller)
          referenceLookup.current = undefined;
      }
    },
    [agentId, state.session, state.settingsId],
  );
  const previewToolFile = useCallback(
    (path: string, trigger: HTMLElement) => {
      setFileError("");
      void previewPath(path.replace(/^(?:\.\/)+/, ""), trigger, (result) => {
        if (result === "failed")
          setFileError(t("conversationViewer.previewError"));
      });
    },
    [previewPath, t],
  );
  const openMessageFile = useCallback<NonNullable<TimelineProps["onOpenFile"]>>(
    (scope, file, trigger) => {
      if (scope.agentId === agentId && scope.chatId === state.session?.chatId) {
        referenceLookup.current?.abort();
        setPreview({ file, trigger });
      }
    },
    [agentId, state.session?.chatId],
  );
  const workspaceScope = {
    kind: "session" as const,
    agentId,
    sessionId: state.settingsId,
    chatId: state.session?.chatId,
    projectDirOverride: state.session
      ? undefined
      : getPendingProjectDirectory(agentId, state.settingsId) ?? undefined,
  };
  const showWelcome = canShowWelcome();
  const submitDisabled = settingsBusy || state.inputBlocked;
  const workspaceShortcut = (
    <Button
      ref={workspaceButton}
      type="text"
      className={styles.headerTool}
      aria-label={t("files.workspace", "文件工作区")}
      icon={<FolderOpen size={16} aria-hidden="true" />}
      title={t("files.workspace", "文件工作区")}
      autoInsertSpace={false}
      htmlType="button"
      aria-expanded={Boolean(workspaceSource)}
      onClick={() => {
        if (workspaceSource) closeWorkspace();
        else setWorkspaceSource(inlineTools ? "inline" : "menu");
      }}
    />
  );
  const more = (
    <div className={styles.toolsRoot} ref={toolsRoot}>
      <Button
        ref={toolsTrigger}
        type="text"
        htmlType="button"
        className={styles.toolsTrigger}
        icon={<Ellipsis size={18} aria-hidden="true" />}
        aria-label={t("chat.conversationTools")}
        title={t("chat.conversationTools")}
        aria-expanded={toolsOpen}
        aria-controls={toolsId}
        onClick={() => setToolsOpen(!toolsOpen)}
      />
      <div
        className={styles.headerTools}
        id={toolsId}
        data-open={toolsOpen}
        role="group"
        aria-label={t("chat.conversationTools")}
      >
        <Button
          type="text"
          className={styles.headerTool}
          aria-label={t("terminal.title", "终端")}
          icon={<SquareTerminal size={16} aria-hidden="true" />}
          autoInsertSpace={false}
          htmlType="button"
          disabled={!terminal.enabled}
          aria-expanded={terminal.enabled && terminalOpen}
          title={
            terminal.enabled
              ? t("terminal.title", "终端")
              : t(
                  terminal.reason === "dependency_missing"
                    ? "terminal.dependencyMissing"
                    : terminal.reason
                    ? "terminal.unavailable"
                    : "terminal.authRequired",
                )
          }
          onClick={() => setTerminalOpen(!terminalOpen)}
        />
        {!inlineTools && workspaceShortcut}
        {!inlineTools && (
          <div className={styles.taskSlot} ref={setDirectorySlot} />
        )}
        <div ref={setTaskSlot} className={styles.taskSlot} />
        {snapshot && (
          <Button
            type="text"
            className={styles.headerTool}
            aria-label={t("common.refresh", "刷新")}
            icon={<RefreshCw size={17} aria-hidden="true" />}
            title={t("common.refresh", "刷新")}
            autoInsertSpace={false}
            htmlType="button"
            onClick={() => void activation.refresh()}
          />
        )}
      </div>
    </div>
  );
  return (
    <TerminalDock
      scope={{
        kind: "session",
        agentId,
        sessionId: terminalIdentity,
        chatId: state.session?.chatId,
        allowDraftCreation:
          !state.session &&
          (state.creation?.outcome === "idle" ||
            state.creation?.outcome === "rejected"),
        projectDirOverride: state.session
          ? undefined
          : getPendingProjectDirectory(agentId, state.settingsId) ?? undefined,
      }}
      isDark={isDark}
      open={terminal.enabled && terminalOpen}
      setOpen={setTerminalOpen}
    >
      <div className={styles.shell} ref={quoteContainer}>
        <QuoteSelection
          containerRef={quoteContainer}
          scopeKey={JSON.stringify([agentId, state.settingsId])}
          enabled={
            composerReady &&
            !unresolved &&
            state.creation?.outcome !== "unknown"
          }
          onQuote={(text) => {
            const composer = composerHandle.current;
            if (!composer?.appendQuote(text)) return false;
            requestAnimationFrame(() => {
              // A second selection can already own focus by the next frame.
              if (
                composerHandle.current !== composer ||
                window.getSelection()?.isCollapsed === false
              )
                return;
              composer.focus();
            });
            return true;
          }}
        />
        <div
          className={styles.page}
          data-wide={width !== "standard"}
          data-width={width}
        >
          {preview && (
            <ConversationFileDrawer
              {...preview}
              onClose={() => setPreview(undefined)}
            />
          )}
          <header ref={header}>
            <div className={styles.identity}>
              <ConversationPluginHeader
                controls={titleControls}
                title={title ?? t("chat.newChat", "新对话")}
              />
            </div>
            <ConversationPluginNodes field="header.rightHeader" />
            {(snapshot?.history.phase === "ready" ||
              state.creation?.outcome === "confirmed") &&
              state.backgroundTasks && (
                <Suspense fallback={null}>
                  <ConversationBackgroundTasks
                    owner={state.backgroundTasks}
                    menuSlot={taskSlot}
                    moreTrigger={toolsTrigger}
                    onLocateTool={(instanceId) =>
                      timeline.current?.locateTool(instanceId) ?? false
                    }
                  />
                </Suspense>
              )}
            {inlineTools && (
              <div className={styles.shortcuts}>{workspaceShortcut}</div>
            )}
            {versionSlot && (
              <div ref={versionMount} className={styles.versionSlot} />
            )}
            {more}
          </header>
          {snapshot?.rateLimit &&
            state.session &&
            agent?.backend === "qwenpaw" && (
              <Suspense fallback={<p role="alert">{t("chat.rateLimitHit")}</p>}>
                <ConversationRateLimit
                  event={snapshot.rateLimit}
                  scope={state.session}
                  disabled={busy || settingsBusy}
                />
              </Suspense>
            )}
          {snapshot?.history.phase === "error" && (
            <div role="alert" className={styles.historyFailure}>
              <span>
                {snapshot.history.page
                  ? t("chat.historyLoadFailed")
                  : t("chat.historyUnavailable")}
              </span>
              {!snapshot.history.page && (
                <button
                  type="button"
                  className={recoveryStyles.textAction}
                  onClick={() => void activation.refresh()}
                >
                  {t("chat.historyReload")}
                </button>
              )}
            </div>
          )}
          {run?.toolScopeIncomplete && (
            <div role="alert" className={styles.stopFailure}>
              {t("chat.composer.toolScopeIncomplete")}
            </div>
          )}
          {run?.stopFailure && (
            <div role="alert" className={styles.stopFailure}>
              {t("chat.composer.stopUnconfirmed")}
              {stopError != null && (
                <details>
                  <summary>{t("chat.composer.stopDetails")}</summary>
                  {stopError instanceof Error
                    ? stopError.message
                    : String(stopError)}
                </details>
              )}
            </div>
          )}
          {!unresolved && error !== undefined && (
            <ConversationErrorNotice error={error} />
          )}
          {state.creation?.outcome === "unknown" && (
            <div role="status">
              {t(
                "chat.creationUnconfirmed",
                "会话创建结果尚未确认，可能已创建空会话；请先核对会话列表。",
              )}
            </div>
          )}
          {unresolved && (
            <div className={styles.recovery}>
              <div>
                <span role="status">
                  {run?.connection === "connecting"
                    ? t("chat.reconnectingExecution")
                    : t("chat.executionUnconfirmed")}
                </span>
                {error != null && (
                  <details>
                    <summary>{t("chat.composer.stopDetails")}</summary>
                    <div>
                      {error instanceof Error ? error.message : String(error)}
                    </div>
                  </details>
                )}
              </div>
              {!busy && (
                <Button
                  size="small"
                  htmlType="button"
                  onClick={async () => {
                    const composer = composerHandle.current;
                    await activation.resume();
                    requestAnimationFrame(() => {
                      if (
                        composerHandle.current === composer &&
                        document.activeElement === document.body
                      ) {
                        composer?.focus();
                      }
                    });
                  }}
                >
                  {t("chat.reconnect")}
                </Button>
              )}
            </div>
          )}
          <ConversationViewport
            directory={
              state.session &&
              snapshot &&
              (snapshot.records.length > 0 ||
                snapshot.history.page?.has_more ||
                snapshot.history.hasNewer) && (
                <ConversationNavigation
                  menuSlot={inlineTools ? null : directorySlot}
                  moreTrigger={toolsTrigger}
                  incomplete={Boolean(
                    snapshot.history.page?.has_more ||
                      snapshot.history.hasNewer,
                  )}
                  scope={state.session}
                  records={snapshot?.navigationRecords}
                  receipts={
                    snapshot.history.hasNewer
                      ? undefined
                      : snapshot.steer.receipts
                  }
                  activeRowKey={activeUserKey}
                  activeMessageId={
                    typeof activeUserId === "string" ? activeUserId : undefined
                  }
                  interactionVersion={interactionVersion}
                  onCancel={() => {
                    pendingTarget.current = undefined;
                    activation.cancelNavigation();
                  }}
                  onNavigate={async (item) => {
                    activation.cancelNavigation(true);
                    setLocateKey(undefined);
                    if (item.rowKey && timeline.current?.locate(item.rowKey)) {
                      setLocateKey({ key: item.rowKey });
                      return true;
                    }
                    if (item.rowKey?.startsWith("steer:")) return false;
                    pendingTarget.current = item;
                    const key =
                      item.messageId && item.anchor
                        ? await activation.seek(
                            {
                              message_id: item.messageId,
                              client_message_id: item.clientMessageId,
                              anchor: item.anchor,
                              preview: item.preview,
                              created_at: "",
                            },
                            item.nearby,
                          )
                        : await activation.locateLatest(item);
                    if (pendingTarget.current !== item) return false;
                    pendingTarget.current = undefined;
                    if (!key) return false;
                    setLocateKey({ key });
                    return true;
                  }}
                />
              )
            }
            fillTarget={locateKey?.key}
            onOlder={
              snapshot?.history.phase === "ready" &&
              snapshot.history.page?.has_more
                ? activation.loadOlder
                : undefined
            }
            onNewer={
              snapshot?.history.phase === "ready" &&
              snapshot.history.canLoadNewer
                ? activation.loadNewer
                : undefined
            }
            ref={timeline}
            welcome={showWelcome}
            onActiveUser={setActiveUserKey}
            onInteraction={() => {
              pendingTarget.current = undefined;
              activation.cancelNavigation();
              setLocateKey(undefined);
              setInteractionVersion((version) => version + 1);
            }}
            className={styles.messages}
            loading={snapshot?.history.phase === "loading"}
            history={snapshot?.history}
            onLatest={
              snapshot?.history.hasNewer ? activation.refresh : undefined
            }
          >
            {showWelcome && (
              <Suspense fallback={null}>
                <div className={styles.welcome}>
                  <ConversationWelcome
                    onSubmit={(input) => submitPluginInput(input, true)}
                  />
                </div>
              </Suspense>
            )}
            {!snapshot?.history.hasNewer && (
              <ExecutionNotices payload={snapshot?.response} />
            )}
            {snapshot?.history.page?.has_more && (
              <HistoryButton
                direction="older"
                history={snapshot.history}
                onClick={() => void activation.loadOlder()}
              />
            )}
            <ToolCallControlContext.Provider value={toolCardOwner ?? null}>
              <ConversationTimeline
                onSubmit={
                  composerReady && !submitDisabled
                    ? submitFromMessage
                    : undefined
                }
                forkCapabilities={snapshot?.history.forkCapabilities}
                timingByMessage={snapshot?.timingByMessage}
                timingByTurn={snapshot?.timingByTurn}
                statusByTurn={snapshot?.statusByTurn}
                endedRecordKeys={snapshot?.endedRecordKeys}
                completedAtByRecord={snapshot?.completedAtByRecord}
                historyHasNewer={snapshot?.history.hasNewer}
                loadCopyText={activation.loadCopyText}
                checkFork={activation.checkFork}
                onFork={onForked ? forkMessage : undefined}
                records={snapshot?.records ?? []}
                onOpenFile={openMessageFile}
                onPreviewToolFile={previewToolFile}
              />
            </ToolCallControlContext.Provider>
            {snapshot?.history.newerNeedsRelocate && (
              <p role="status">
                {t(
                  "chat.historyRelocate",
                  "历史位置已失效，请从目录重新定位，或回到最新消息。",
                )}
              </p>
            )}
            {snapshot?.history.canLoadNewer && (
              <HistoryButton
                direction="newer"
                history={snapshot.history}
                onClick={() => void activation.loadNewer()}
              />
            )}
            {snapshot && !snapshot.history.hasNewer && (
              <SteerReceipts
                state={snapshot.steer}
                records={snapshot.records}
                onRefresh={() => {
                  void activation.refreshSteer();
                }}
              />
            )}
          </ConversationViewport>
          {state.session && approvals && (
            <Suspense fallback={null}>
              <ConversationApprovals
                key={JSON.stringify([
                  state.session.agentId,
                  state.session.chatId,
                ])}
                session={state.session}
                approvals={approvals}
                focusedRequestId={approvalRequestId}
                focusKey={approvalFocusKey}
                onActivity={reportApproval}
              />
            </Suspense>
          )}
          {needsAgents && agentLoadFailed && (
            <div role="alert">
              {t("agent.loadFailed")}
              <button
                type="button"
                onClick={() => setAgentAttempt((attempt) => attempt + 1)}
              >
                {t("common.retry")}
              </button>
            </div>
          )}
          {fileError && <ConversationErrorNotice error={fileError} />}
          {commandError && <ConversationErrorNotice error={commandError} />}
          {cleanupFailed && (
            <ConversationErrorNotice error={t("chat.receiptCleanupFailed")} />
          )}
          <Suspense
            fallback={
              <div role="status">
                {t("chat.composerLoading", "输入区加载中，可先阅读历史消息")}
              </div>
            }
          >
            {queueChatId && (
              <section
                className={styles.messageQueue}
                aria-label={t("chat.queue.title")}
              >
                <Button
                  type="text"
                  size="small"
                  aria-expanded={queueOpen}
                  aria-controls={queuePanelId}
                  onClick={() => setQueueOpen(!queueOpen)}
                >
                  {t("chat.queue.title")}
                </Button>
                {queueOpen && (
                  <div id={queuePanelId}>
                    {queueError ? (
                      <p role="alert">{t("chat.queue.readFailed")}</p>
                    ) : queueLoading ? (
                      <p role="status">{t("common.loading")}</p>
                    ) : queueItems.length === 0 ? (
                      <p>{t("chat.queue.emptyWaiting")}</p>
                    ) : null}
                    {queueItems.length > 0 && (
                      <ol aria-label={t("chat.queue.waitingList")}>
                        {queueItems.map((item) => (
                          <li key={item.input_id}>
                            <span dir="auto">
                              {item.text ||
                                item.attachments
                                  .map(
                                    (file) => file.name || t("chat.queue.file"),
                                  )
                                  .join(", ")}
                            </span>
                            {item.status === "paused" && (
                              <span>{t("chat.queue.paused")}</span>
                            )}
                            <Button
                              size="small"
                              type="text"
                              disabled={queueMutating}
                              onClick={() =>
                                void mutateQueue(() =>
                                  chatApi.deleteChatInput(
                                    queueChatId,
                                    item.input_id,
                                    agentId,
                                  ),
                                )
                              }
                            >
                              {t("chat.queue.delete")}
                            </Button>
                          </li>
                        ))}
                      </ol>
                    )}
                    {queueItems[0]?.status === "paused" && (
                      <Button
                        size="small"
                        disabled={queueMutating}
                        onClick={() =>
                          void mutateQueue(() =>
                            chatApi.resumeChatQueue(
                              queueChatId,
                              queueItems[0].input_id,
                              agentId,
                              "queue",
                              queueItems.map((item) => item.input_id),
                            ),
                          )
                        }
                      >
                        {t("chat.queue.resume")}
                      </Button>
                    )}
                  </div>
                )}
              </section>
            )}
            <ConversationComposer
              editorCopyScope={editorCopyScopeKey(workspaceScope)}
              storageKey={
                draftVisit
                  ? draftKey(agentId, state.session?.chatId ?? "", draftVisit)
                  : undefined
              }
              initialText={initialText}
              onInitialTextAccepted={onInitialTextAccepted}
              instanceRef={composerHandle}
              plugin={{
                scope: {
                  agentId,
                  sessionId: state.session?.runtimeSessionId ?? null,
                  chatId: state.session?.chatId ?? null,
                },
                enabled: !settingsBusy && !state.submitting,
                model: readPluginModel,
              }}
              speechScope={{ agentId, chatId: state.session?.chatId ?? "" }}
              onActivity={reportEditor}
              placeholder={
                busy && agent?.backend === "qwenpaw"
                  ? t("chat.steer.inputPlaceholder", "追加本轮执行指令…")
                  : inputHint
              }
              createRecall={recallFactory}
              attachmentsBlocked={attachmentsBlocked}
              submitDisabled={submitDisabled}
              onStop={
                busy
                  ? async () => {
                      await activation.stop();
                    }
                  : undefined
              }
              stopping={run?.stopping}
              allowBusySubmit={agent?.backend === "qwenpaw"}
              attachments={state.attachments}
              attachmentNotice={
                attachmentsBlocked ||
                (agent?.backend === "qwenpaw" &&
                  state.attachments.length > 0) ? (
                  <Suspense fallback={null}>
                    <ConversationAttachmentWarning
                      unavailable={attachmentsBlocked}
                      model={attachmentModel}
                      focusEditor={focusComposer}
                      mimeTypes={state.attachments.map((item) => item.mimeType)}
                    />
                  </Suspense>
                ) : undefined
              }
              onFiles={attachmentsSupported ? addFiles : undefined}
              onRemoveAttachment={activation.removeAttachment}
              onRetryAttachment={
                attachmentsSupported
                  ? (id) => {
                      setFileError("");
                      try {
                        activation.retryAttachment(
                          id,
                          useUploadLimitStore.getState().uploadMaxSizeMb,
                        );
                      } catch (error) {
                        setFileError(
                          error instanceof Error
                            ? error.message
                            : String(error),
                        );
                      }
                    }
                  : undefined
              }
              triggers={inputTriggers}
              attachmentControl={
                attachmentsSupported && (
                  <label className={styles.attachFile} title={attachmentTitle}>
                    <Paperclip size={16} aria-hidden="true" />
                    <input
                      aria-label={t("chat.attachments.add", "添加附件")}
                      title={attachmentTitle}
                      type="file"
                      multiple
                      disabled={
                        unresolved || state.creation?.outcome === "unknown"
                      }
                      onChange={(event) => {
                        addFiles(Array.from(event.currentTarget.files ?? []));
                        event.currentTarget.value = "";
                      }}
                    />
                  </label>
                )
              }
              toolbar={
                <>
                  {toolbar}
                  {commands.failed && (
                    <SettingsFeedback
                      label={t("chat.commandCatalogFailed")}
                      retryLabel={t("common.retry")}
                      disabled={commands.retrying}
                      focusEditorOnRetry
                      onRetry={commands.retry}
                    />
                  )}
                  <ConversationPluginNodes field="sender.prefix" />
                  {agent?.backend === "qwenpaw" && (
                    <ConversationLoop
                      snapshot={loop.snapshot}
                      disabled={state.submitting || Boolean(busy || unresolved)}
                      onSelect={(id) => {
                        if (!conversationActivity.isFrozen())
                          loop.owner?.select(id);
                      }}
                      onExitAdvisor={(id) => {
                        void loop.owner?.exitAdvisor(id);
                      }}
                      onRefresh={() => {
                        void loop.owner?.refresh();
                      }}
                    />
                  )}
                  <ConversationSettings
                    usage={
                      snapshot &&
                      snapshot.records.length > 0 && (
                        <ConversationUsage
                          compact
                          maxInputLength={maxInputLength}
                          snapshot={snapshot?.usage}
                          disabled={
                            settingsBusy ||
                            state.submitting ||
                            busy ||
                            unresolved ||
                            run?.observation !== "idle"
                          }
                          onCommand={
                            agent?.backend === "qwenpaw" && state.session
                              ? (command) => {
                                  if (conversationActivity.isFrozen()) return;
                                  setCommandError("");
                                  void (async () => {
                                    try {
                                      const preparation =
                                        prepareSubmission(command);
                                      const result =
                                        await activation.submitInput(
                                          command,
                                          [],
                                          true,
                                          { ...preparation, requireIdle: true },
                                        );
                                      preparation.settle(
                                        result.outcome,
                                        result.steered,
                                      );
                                      if (result.outcome === "rejected")
                                        setCommandError(
                                          t(
                                            "chat.contextCommandRejected",
                                            "上下文管理命令未发送，请确认会话空闲后重试。",
                                          ),
                                        );
                                    } catch (cause) {
                                      setCommandError(
                                        cause instanceof Error
                                          ? cause.message
                                          : String(cause),
                                      );
                                    }
                                  })();
                                }
                              : undefined
                          }
                        />
                      )
                    }
                    advisor={
                      loop.snapshot.selectedId === "advisor" ||
                      (loop.snapshot.state !== "idle" &&
                        loop.snapshot.active?.id === "advisor")
                    }
                    agentId={agentId}
                    settingsId={state.settingsId}
                    chatId={state.session?.chatId}
                    created={
                      state.creation?.outcome === "confirmed" &&
                      state.creation.chat.id === state.session?.chatId
                    }
                    native={agent?.backend === "qwenpaw"}
                    backendId={agent?.backend}
                    capabilities={capabilities}
                    preparing={state.submitting}
                    onControls={setControls}
                    onMaxInputLength={setMaxInputLength}
                    onModelView={setAttachmentModel}
                    onBusy={setModelBusy}
                  />
                </>
              }
              onOpenReference={
                onOpenReference ??
                ((reference, trigger, onReadResult, signal) =>
                  previewPath(reference.path, trigger, onReadResult, signal))
              }
              disabled={unresolved || state.creation?.outcome === "unknown"}
              onQueue={
                queueChatId
                  ? async ({ text, attachmentIds }) => {
                      if (attachmentIds.length && !attachmentsSupported)
                        return { outcome: "rejected" };
                      const approval = controls?.approval_level;
                      const result = await activation.enqueueInput(
                        text,
                        attachmentIds,
                        typeof approval === "string" ? approval : undefined,
                      );
                      if (result.outcome === "accepted") {
                        setQueueOpen(true);
                        refreshQueue((current) => current + 1);
                      }
                      return result;
                    }
                  : undefined
              }
              onSubmit={async ({ text, attachmentIds }) => {
                if (attachmentIds.length && !attachmentsSupported)
                  return Promise.reject(
                    new Error(
                      t(
                        "chat.attachments.unsupported",
                        "当前智能体不支持附件，请移除附件后重试。",
                      ),
                    ),
                  );
                const submission = prepareSubmission(text);
                const result = await activation.submitInput(
                  text,
                  attachmentIds,
                  agent?.backend === "qwenpaw",
                  submission,
                );
                submission.settle(result.outcome, result.steered);
                return result;
              }}
            />
          </Suspense>
          <ConversationPluginDisclaimer />
        </div>
        {workspaceSource && (
          <Suspense
            fallback={<p role="status">{t("common.loading", "加载中")}</p>}
          >
            <ConversationWorkspace
              key={JSON.stringify([
                agentId,
                state.settingsId,
                state.session?.chatId,
              ])}
              scope={workspaceScope}
              onClose={closeWorkspace}
              onInsert={(text) => {
                const inserted =
                  composerHandle.current?.insertText(text) ?? false;
                if (inserted)
                  requestAnimationFrame(() => composerHandle.current?.focus());
                return inserted;
              }}
            />
          </Suspense>
        )}
      </div>
    </TerminalDock>
  );
}
