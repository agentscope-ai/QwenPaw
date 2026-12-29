import { readDraft, writeDraft } from "../../domain/inputDraft";
import { SettingsFeedbackTarget } from "./settingsFeedbackTarget";
import {
  ArrowUp,
  ChevronDown,
  CircleAlert,
  SlidersHorizontal,
  Square,
  Upload,
  X,
} from "lucide-react";
import { ConversationComposerControl } from "../plugins/ConversationComposerControl";
import { useComposerTriggers } from "../../hooks/useComposerTriggers";
import { bindChatComposer } from "../../../../plugins/hostSdk/composer";
import type {
  ComposerSnapshot,
  ModelSelection,
} from "../../../../plugins/types/qwenpaw";
import { Button, Modal } from "antd";
import { ConversationErrorNotice } from "../ConversationErrorNotice";
import { ConversationAttachments } from "./ConversationAttachments";
import type { ConversationAttachment } from "../../runtime/attachments";
import {
  forwardRef,
  useImperativeHandle,
  useCallback,
  useEffect,
  useLayoutEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";
import { useTranslation } from "react-i18next";
import {
  ConversationEditor,
  type ConversationEditorHandle,
} from "./editor/ConversationEditor";
import {
  ReferenceEditingContext,
  ReferencePreviewContext,
  type ReferencePreviewHandler,
} from "./editor/ReferenceNode";
import {
  PendingProjectPathError,
  applyComposerSuggestion,
  matchComposerTrigger,
  type ComposerSuggestion,
  type ComposerTrigger,
  type TriggerMatch,
} from "./triggers";
import styles from "./ConversationComposer.module.less";
import {
  conversationActivity,
  type ConversationScope,
} from "../../../conversation-host/activityGate";
import { ConversationSpeechInput } from "./ConversationSpeechInput";

export type ComposerAttachment = Omit<ConversationAttachment, "mimeType"> & {
  mimeType?: string;
};

export interface ComposerSubmission {
  text: string;
  attachmentIds: readonly string[];
}

export interface InputRecall {
  move(older: boolean): Promise<string | null | undefined>;
}

export interface ComposerActivity {
  composing: boolean;
  choosingPaste: boolean;
  editingReference: boolean;
  hasUnsentContent: boolean;
  submitting: boolean;
  uploading: boolean;
  recording: boolean;
  contentRevision: number;
}

export interface ConversationComposerProps {
  storageKey?: string;
  initialText?: string;
  onInitialTextAccepted?(): void;
  instanceRef?: Ref<ConversationComposerHandle>;
  speechScope?: ConversationScope;
  editorCopyScope?: string;
  createRecall?(signal: AbortSignal): InputRecall;
  triggers?: readonly ComposerTrigger[];
  attachments?: readonly ComposerAttachment[];
  attachmentNotice?: ReactNode;
  attachmentsBlocked?: boolean;
  attachmentControl?: ReactNode;
  disabled?: boolean;
  submitDisabled?: boolean;
  onStop?(): Promise<void>;
  stopping?: boolean;
  allowBusySubmit?: boolean;
  onQueue?: ConversationComposerProps["onSubmit"];
  toolbar?: ReactNode;
  placeholder?: string;
  /** Resolves on acceptance, not after the complete backend execution. */
  onSubmit(
    submission: ComposerSubmission,
  ): Promise<{ outcome: "accepted" | "rejected" | "unknown" }>;
  onRetryAttachment?(id: string): void;
  onRemoveAttachment?(id: string): void;
  onFiles?(files: readonly File[]): void;
  onOpenReference: ReferencePreviewHandler;
  onActivity?(state: ComposerActivity): void;
  plugin?: {
    scope: Omit<ComposerSnapshot, "text" | "revision">;
    enabled: boolean;
    model(): Promise<ModelSelection | null>;
  };
}

export interface ConversationComposerHandle {
  focus(): void;
  /** Insert serialized text at the editor selection; references use its normal capsule parser. */
  insertText(text: string): boolean;
  /** Append a formatted quote without replacing existing draft content. */
  appendQuote(blockquote: string): boolean;
}

// Scroll only the containing panel. scrollIntoView can move the transcript.
function revealControl(panel: HTMLElement, control: Element, margin = 0) {
  const box = panel.getBoundingClientRect();
  const row = control.getBoundingClientRect();
  if (!box.height || !row.height) return;
  const inset = Math.min(margin, Math.max(0, (box.height - row.height) / 2));
  if (row.top < box.top + inset || row.height > box.height) {
    panel.scrollTop += row.top - box.top - inset;
  } else if (row.bottom > box.bottom - inset) {
    panel.scrollTop += row.bottom - box.bottom + inset;
  }
}

const noTriggers: readonly ComposerTrigger[] = [];
const noAttachments: readonly ComposerAttachment[] = [];

export const ConversationComposer = forwardRef<
  ConversationComposerHandle,
  ConversationComposerProps
>(function ConversationComposer(
  {
    instanceRef,
    speechScope,
    editorCopyScope,
    createRecall,
    triggers: baseTriggers = noTriggers,
    attachments = noAttachments,
    attachmentNotice,
    attachmentsBlocked,
    attachmentControl,
    disabled,
    submitDisabled,
    onStop,
    stopping,
    allowBusySubmit,
    onQueue,
    toolbar,
    placeholder,
    onSubmit,
    onRemoveAttachment,
    onRetryAttachment,
    onFiles,
    onOpenReference,
    onActivity,
    plugin,
    storageKey,
    initialText,
    onInitialTextAccepted,
  },
  ref,
) {
  const { t } = useTranslation();
  const { triggers, isCurrent: triggersCurrent } = useComposerTriggers(
    baseTriggers,
    plugin?.enabled ? plugin.scope : undefined,
  );
  const listId = useId();
  const suggestionList = useRef<HTMLUListElement>(null);
  const toolsId = useId();
  const toolsToggle = useRef<HTMLButtonElement>(null);
  const toolsPanel = useRef<HTMLDivElement>(null);
  const hasToolbar = Boolean(toolbar);
  const [feedbackTarget, setFeedbackTarget] = useState<HTMLDivElement | null>(
    null,
  );
  const feedbackId = useId();
  const [feedbackLabels, setFeedbackLabels] = useState<Record<string, string>>(
    {},
  );
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const registerFeedback = useCallback((id: string, label: string) => {
    setFeedbackLabels((current) => ({ ...current, [id]: label }));
    return () => {
      setFeedbackLabels((current) => {
        const next = { ...current };
        delete next[id];
        return next;
      });
    };
  }, []);
  const labels = Object.values(feedbackLabels);
  const groupedFeedback = labels.length > 1;
  useLayoutEffect(() => {
    if (!groupedFeedback) setFeedbackOpen(false);
  }, [groupedFeedback]);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [speechFeedback, setSpeechFeedback] = useState<HTMLDivElement | null>(
    null,
  );
  const usageSlot = useRef<HTMLSpanElement>(null);
  const [usageTarget, setUsageTarget] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const slot = usageSlot.current;
    const controls = toolsToggle.current?.parentElement;
    if (!slot || !controls) return;
    // Moving the last tool can hide the toggle. Only the slot follows
    // the container query independently of the toolbar contents.
    const sync = () =>
      setUsageTarget(
        getComputedStyle(slot).display === "contents" ? slot : null,
      );
    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(controls);
    return () => observer.disconnect();
  }, [hasToolbar]);
  const editor = useRef<ConversationEditorHandle | null>(null);
  const [completionSpace, setCompletionSpace] = useState<number>();
  const [restored] = useState(() => readDraft(storageKey));
  const [storageFailed, setStorageFailed] = useState(!!restored.failed);
  const [value, setValue] = useState(restored.value?.text ?? initialText ?? "");
  const valueRef = useRef(value);
  const savedKey = useRef(storageKey);
  const range = useRef({
    start: restored.value?.start ?? value.length,
    end: restored.value?.end ?? value.length,
  });
  const persist = useCallback(
    (text: string, start: number, end = start) => {
      range.current = { start, end };
      if (!storageKey) return;
      if (writeDraft(storageKey, { text, start, end }, savedKey.current)) {
        savedKey.current = storageKey;
      } else setStorageFailed(true);
    },
    [storageKey],
  );
  useLayoutEffect(() => {
    if (valueRef.current || savedKey.current !== storageKey)
      persist(valueRef.current, range.current.start, range.current.end);
  }, [persist, storageKey]);
  const initialTextAccepted = useRef(false);
  useEffect(() => {
    if (initialText === undefined || initialTextAccepted.current) return;
    initialTextAccepted.current = true;
    onInitialTextAccepted?.();
  }, [initialText, onInitialTextAccepted]);
  const revision = useRef(0);
  const [cursor, setCursor] = useState(0);
  const [hasSelection, setHasSelection] = useState(false);
  const [editingReference, setEditingReference] = useState(false);
  const [acknowledgedRevision, setAcknowledgedRevision] = useState<number>();
  const [pending, setPending] = useState(false);
  const [dragging, setDragging] = useState(false);
  const sending = useRef(false);
  const speechBusy = useRef(false);
  const [recording, setRecording] = useState(false);
  const reportSpeech = useCallback((busy: boolean) => {
    speechBusy.current = busy;
    setRecording(busy);
  }, []);
  const mounted = useRef(true);
  const composing = useRef(false);
  const [composingState, setComposingState] = useState(false);
  const [error, setError] = useState<
    string | { attachment: "cannotAdd" | "readFailed" | "folderUnsupported" }
  >("");
  const canAttach = Boolean(onFiles);
  useEffect(() => {
    if (canAttach)
      setError((current) =>
        typeof current !== "string" && current.attachment === "cannotAdd"
          ? ""
          : current,
      );
  }, [canAttach]);
  const [paste, setPaste] = useState<{
    text: string;
    revision: number;
    start: number;
    end: number;
  }>();
  const insertionBlocked = useRef(false);
  insertionBlocked.current = Boolean(disabled || paste || editingReference);
  useImperativeHandle(
    instanceRef ?? ref,
    () => {
      const insert = (text: string, append = false) => {
        if (
          !text ||
          !mounted.current ||
          insertionBlocked.current ||
          sending.current ||
          composing.current ||
          speechBusy.current ||
          conversationActivity.isFrozen()
        )
          return false;
        const handle = editor.current;
        const input = handle?.resizableTextArea.textArea;
        if (!handle || !input) return false;
        const draft = valueRef.current;
        const separator =
          append && draft && !draft.endsWith("\n\n") ? "\n\n" : "";
        handle.insertText(
          separator + text,
          append ? draft.length : input.selectionStart ?? draft.length,
          append ? draft.length : input.selectionEnd ?? draft.length,
        );
        return true;
      };
      return {
        focus() {
          if (mounted.current && !insertionBlocked.current)
            editor.current?.focus();
        },
        insertText: (text: string) => insert(text),
        appendQuote: (blockquote: string) => insert(blockquote, true),
      };
    },
    [],
  );
  useEffect(() => {
    if (disabled) setPaste(undefined);
    if (disabled || !canAttach || paste || editingReference) setDragging(false);
  }, [disabled, canAttach, paste, editingReference]);
  useEffect(() => {
    if (!dragging) return;
    // A drag can finish outside the composer without a final dragleave.
    const clear = () => setDragging(false);
    window.addEventListener("dragend", clear, true);
    window.addEventListener("drop", clear, true);
    window.addEventListener("blur", clear);
    return () => {
      window.removeEventListener("dragend", clear, true);
      window.removeEventListener("drop", clear, true);
      window.removeEventListener("blur", clear);
    };
  }, [dragging]);
  const transferFiles = (
    data: DataTransfer | null,
    event: { preventDefault(): void },
  ) => {
    if (!data) return false;
    const listed = Array.from(data.files ?? []);
    const items = Array.from(data.items ?? []).filter(
      (item) => item.kind === "file",
    );
    if (
      !listed.length &&
      !items.length &&
      !Array.from(data.types ?? []).includes("Files")
    )
      return false;
    event.preventDefault();
    if (disabled || paste || editingReference) return true;
    if (!onFiles) {
      setError({ attachment: "cannotAdd" });
      return true;
    }
    // FileList and items normally describe the same batch. Never merge them.
    let files: (File | null)[];
    try {
      // Directories can also appear as zero-byte files in the FileList.
      if (items.some((item) => item.webkitGetAsEntry?.()?.isDirectory)) {
        setError({ attachment: "folderUnsupported" });
        return true;
      }
      files =
        items.length > listed.length
          ? items.map((item) => item.getAsFile())
          : listed;
    } catch {
      files = [];
    }
    if (!files.length || !files.every((file) => file != null)) {
      setError({ attachment: "readFailed" });
      return true;
    }
    setError("");
    try {
      onFiles(files);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
    return true;
  };
  const finishPaste = (choice: "text" | "file" | "cancel") => {
    if (choice === "file" && !onFiles) return;
    const captured = paste;
    setPaste(undefined);
    if (!captured || disabled || !mounted.current) return;
    if (choice === "text") {
      const unchanged = revision.current === captured.revision;
      const start = unchanged ? captured.start : valueRef.current.length;
      const end = unchanged ? captured.end : valueRef.current.length;
      editor.current?.insertText(captured.text, start, end);
    } else {
      if (choice === "file") {
        try {
          onFiles?.([
            new File([captured.text], `prompt-${Date.now()}.txt`, {
              type: "text/plain;charset=utf-8",
            }),
          ]);
        } catch (cause) {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      }
      editor.current?.focus();
    }
  };
  const [menu, setMenu] = useState<{
    value: string;
    match?: TriggerMatch;
    end: number;
    items: readonly ComposerSuggestion[];
    status?: "loading" | "empty" | "error" | "pendingPath";
  }>();
  const [choice, setChoice] = useState<{
    provider: string;
    id: string;
    insertText: string;
  }>();
  // Only a fresh query defaults to the first item. A removed keyboard choice
  // must not turn the next Enter into an unrelated completion.
  const selected = !choice
    ? 0
    : menu?.match?.provider.id === choice.provider
    ? menu.items.findIndex(
        (item) =>
          item.id === choice.id && item.insertText === choice.insertText,
      )
    : -1;
  const [dismissed, setDismissed] = useState<"explicit" | "outside">();
  const panel = useRef<HTMLDivElement>(null);
  const selectionRevision = useRef(0);
  const resumeSuggestions = (event: { target: EventTarget; type: string }) => {
    if (
      event.target instanceof Node &&
      editor.current?.resizableTextArea.textArea?.parentElement?.contains(
        event.target,
      )
    ) {
      // A click can reposition a collapsed caret without selecting text.
      if (event.type === "pointerdown") selectionRevision.current++;
      setDismissed((reason) => (reason === "outside" ? undefined : reason));
    }
  };
  const recall = useRef<{
    source: NonNullable<ConversationComposerProps["createRecall"]>;
    reader: InputRecall;
    deferred?: { older: boolean; text: string | null };
    abort: AbortController;
    draft: string;
    busy: boolean;
  }>();
  const recallSource = useRef(createRecall);
  recallSource.current = createRecall;
  const resetRecall = useCallback(() => {
    recall.current?.abort.abort();
    recall.current = undefined;
  }, []);
  useLayoutEffect(() => resetRecall, [createRecall, resetRecall]);
  useLayoutEffect(() => {
    if ((disabled || editingReference) && recall.current?.busy) resetRecall();
  }, [disabled, editingReference, resetRecall]);
  const uploading = attachments.some((item) => item.status === "uploading");
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const update = useCallback(
    (text: string, offset: number, fromRecall = false) => {
      if (!fromRecall) resetRecall();
      revision.current++;
      valueRef.current = text;
      setCompletionSpace(undefined);
      persist(text, offset);
      setValue(text);
      setCursor(offset);
      // Recalled commands and mentions stay in history navigation until edited.
      setDismissed(fromRecall ? "explicit" : undefined);
    },
    [resetRecall, persist],
  );

  // A reference dialog or IME may hold edits outside the serialized value.
  // Wait for commit or cancellation before clearing the submitted revision.
  useLayoutEffect(() => {
    if (
      acknowledgedRevision === undefined ||
      editingReference ||
      composingState
    )
      return;
    setAcknowledgedRevision(undefined);
    if (revision.current === acknowledgedRevision) update("", 0);
  }, [acknowledgedRevision, editingReference, composingState, update]);

  const pluginModel = plugin?.model;
  const pluginAgentId = plugin?.scope.agentId;
  const pluginSessionId = plugin?.scope.sessionId ?? null;
  const pluginChatId = plugin?.scope.chatId ?? null;
  const pluginEnabled = Boolean(
    plugin?.enabled &&
      !disabled &&
      !paste &&
      !editingReference &&
      !pending &&
      !recording &&
      !composingState,
  );
  useLayoutEffect(() => {
    if (!pluginEnabled || !pluginAgentId || !pluginModel) return;
    let bound = true;
    const editable = () =>
      bound &&
      mounted.current &&
      !insertionBlocked.current &&
      !sending.current &&
      !composing.current &&
      !speechBusy.current &&
      !conversationActivity.isFrozen();
    const binding = bindChatComposer({
      element: () => editor.current?.resizableTextArea.textArea ?? null,
      scope: () =>
        editable()
          ? {
              agentId: pluginAgentId,
              sessionId: pluginSessionId,
              chatId: pluginChatId,
            }
          : null,
      content: () => ({ text: valueRef.current, revision: revision.current }),
      write: (text) => {
        if (!editable()) return false;
        const launcher = document.activeElement;
        update(text, text.length);
        const appliedRevision = revision.current;
        requestAnimationFrame(() => {
          if (!editable() || revision.current !== appliedRevision) return;
          const active = document.activeElement;
          if (active !== launcher && active !== document.body) return;
          editor.current?.focus(text.length);
        });
        return true;
      },
      model: pluginModel,
    });
    return () => {
      bound = false;
      binding.dispose();
    };
  }, [
    update,
    pluginEnabled,
    pluginAgentId,
    pluginSessionId,
    pluginChatId,
    pluginModel,
  ]);

  const activityContent = useRef({ value, attachments, paste, revision: 0 });
  useLayoutEffect(() => {
    const previous = activityContent.current;
    // The file picker bypasses transferFiles. A status update for an older
    // upload must not dismiss the warning about a rejected drop.
    if (previous.attachments !== attachments) {
      setError((current) => {
        if (typeof current === "string") return current;
        const known = new Set(previous.attachments.map((item) => item.id));
        return attachments.some((item) => !known.has(item.id)) ? "" : current;
      });
    }
    if (
      previous.value !== value ||
      previous.attachments !== attachments ||
      previous.paste !== paste
    )
      activityContent.current = {
        value,
        attachments,
        paste,
        revision: previous.revision + 1,
      };
    onActivity?.({
      composing: composingState,
      choosingPaste: Boolean(paste),
      editingReference,
      contentRevision: activityContent.current.revision,
      hasUnsentContent:
        Boolean(value) || attachments.length > 0 || Boolean(paste),
      submitting: pending,
      uploading,
      recording,
    });
  }, [
    value,
    attachments,
    paste,
    pending,
    uploading,
    recording,
    composingState,
    editingReference,
    onActivity,
  ]);

  // Catalog changes can insert options while the user navigates the same query.
  useEffect(() => {
    setChoice(undefined);
  }, [value, cursor, dismissed, composingState, disabled, hasSelection]);

  useEffect(() => {
    if (disabled || dismissed || composing.current || hasSelection) {
      setMenu(undefined);
      return;
    }
    if (!triggersCurrent()) return;
    const match = matchComposerTrigger(value, cursor, triggers);
    if (!triggersCurrent()) return;
    if (!match) {
      // Provider removal is not an explicit exit. Keep Enter from sending
      // the unchanged query, without retaining plugin callbacks or labels.
      setMenu((previous) => {
        if (previous?.value !== value || previous.end !== cursor) return;
        return previous.match
          ? { value, end: cursor, items: [], status: "empty" }
          : previous;
      });
      return;
    }
    const controller = new AbortController();
    setMenu({ value, match, end: cursor, items: [], status: "loading" });
    const search = async () => {
      try {
        const items = await match.provider.search(
          match.query,
          controller.signal,
        );
        if (!controller.signal.aborted)
          setMenu({
            value,
            match,
            end: cursor,
            items,
            status: items.length ? undefined : "empty",
          });
      } catch (error) {
        if (!controller.signal.aborted)
          setMenu({
            value,
            match,
            end: cursor,
            items: [],
            status:
              error instanceof PendingProjectPathError
                ? "pendingPath"
                : "error",
          });
      }
    };
    void search();
    return () => controller.abort();
  }, [
    value,
    cursor,
    triggers,
    triggersCurrent,
    dismissed,
    composingState,
    disabled,
    hasSelection,
  ]);

  const menuVisible =
    menu &&
    !dismissed &&
    !disabled &&
    !composingState &&
    !hasSelection &&
    menu.value === value &&
    menu.end === cursor &&
    (!menu.match || triggers.includes(menu.match.provider));
  useEffect(() => {
    if (!menuVisible) return;
    const root = editor.current?.resizableTextArea.textArea?.parentElement;
    const outside = (event: Event) => {
      if (
        !(event.target instanceof Node) ||
        root?.contains(event.target) ||
        panel.current?.contains(event.target)
      )
        return;
      setDismissed("outside");
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("focusin", outside, true);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      document.removeEventListener("focusin", outside, true);
    };
  }, [menuVisible]);

  const choose = (item: ComposerSuggestion) => {
    if (
      disabled ||
      !menu?.match ||
      item.isCurrent?.() === false ||
      !triggersCurrent() ||
      !triggers.includes(menu.match.provider) ||
      valueRef.current !== menu.value ||
      editor.current?.resizableTextArea.textArea?.selectionStart !==
        menu.match.end ||
      editor.current?.resizableTextArea.textArea?.selectionEnd !==
        menu.match.end
    )
      return;
    const next = applyComposerSuggestion(valueRef.current, menu.match, item);
    update(next.value, next.cursor);
    if (menu.match.provider.trigger === "@" && item.insertText.endsWith(" "))
      setCompletionSpace(next.cursor - 1);
    setMenu(undefined);
    setDismissed(item.continueQuery ? undefined : "explicit");
    const appliedRevision = revision.current;
    requestAnimationFrame(() => {
      if (
        !mounted.current ||
        insertionBlocked.current ||
        composing.current ||
        revision.current !== appliedRevision
      )
        return;
      const textarea = editor.current?.resizableTextArea.textArea;
      const active = document.activeElement;
      if (
        !textarea ||
        (active !== document.body && !textarea.parentElement?.contains(active))
      )
        return;
      textarea.setSelectionRange(next.cursor, next.cursor);
      editor.current?.focus(next.cursor);
    });
  };

  const moveRecall = async (older: boolean) => {
    if (!createRecall || insertionBlocked.current || sending.current) return;
    if (recall.current?.source !== createRecall) resetRecall();
    if (!older && !recall.current) return;
    if (!recall.current) {
      const abort = new AbortController();
      recall.current = {
        source: createRecall,
        reader: createRecall(abort.signal),
        abort,
        draft: valueRef.current,
        busy: false,
      };
    }
    const current = recall.current;
    if (current.busy) return;
    current.busy = true;
    setError("");
    const capturedRevision = revision.current;
    const selection = selectionRevision.current;
    const isCurrent = () =>
      mounted.current &&
      current === recall.current &&
      current.source === recallSource.current &&
      !current.abort.signal.aborted &&
      revision.current === capturedRevision;
    const selectionChanged = () => {
      const input = editor.current?.resizableTextArea.textArea;
      return (
        selection !== selectionRevision.current ||
        input?.selectionStart !== input?.selectionEnd
      );
    };
    try {
      // A selection made during a read takes precedence. The reader has
      // already moved one step, so reuse it or undo it before reversing.
      const deferred = current.deferred;
      let text: string | null | undefined;
      if (deferred?.older === older) {
        text = deferred.text;
        current.deferred = undefined;
      } else {
        if (deferred) {
          const restored = await current.reader.move(older);
          if (!isCurrent() || restored === undefined) return;
          current.deferred = undefined;
          if (restored === null) {
            resetRecall();
            return;
          }
          if (selectionChanged()) return;
        }
        text = await current.reader.move(older);
      }
      if (!isCurrent() || text === undefined) return;
      if (selectionChanged()) {
        current.deferred = { older, text };
        return;
      }
      const next = text === null ? current.draft : text;
      update(next, next.length, true);
      const appliedRevision = revision.current;
      requestAnimationFrame(() => {
        if (
          !mounted.current ||
          insertionBlocked.current ||
          selectionChanged() ||
          revision.current !== appliedRevision
        )
          return;
        const input = editor.current?.resizableTextArea.textArea;
        input?.setSelectionRange(next.length, next.length);
        if (input?.parentElement?.contains(document.activeElement))
          editor.current?.focus(next.length);
      });
      if (text === null) resetRecall();
    } catch {
      if (current === recall.current && !current.abort.signal.aborted)
        setError(t("chat.composer.recallFailed"));
    } finally {
      current.busy = false;
    }
  };

  const submit = async (dispatch = onSubmit) => {
    if (
      composing.current ||
      sending.current ||
      speechBusy.current ||
      disabled ||
      paste ||
      editingReference ||
      attachmentsBlocked ||
      submitDisabled ||
      (onStop && (!allowBusySubmit || stopping)) ||
      uploading ||
      attachments.some((item) => item.status === "error")
    )
      return;
    if (!valueRef.current.trim() && !attachments.length) return;
    resetRecall();
    const capturedRevision = revision.current;
    const submission = {
      text: valueRef.current,
      attachmentIds: attachments
        .filter((item) => item.status === "ready")
        .map((item) => item.id),
    };
    sending.current = true;
    setPending(true);
    setError("");
    try {
      const result = await dispatch(submission);
      if (
        mounted.current &&
        result.outcome !== "rejected" &&
        revision.current === capturedRevision
      )
        setAcknowledgedRevision(capturedRevision);
    } catch (cause) {
      if (mounted.current)
        setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      sending.current = false;
      if (mounted.current) setPending(false);
    }
  };

  const keyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      composing.current ||
      event.nativeEvent?.isComposing ||
      (event as unknown as { isComposing?: boolean }).isComposing ||
      event.keyCode === 229
    )
      return;
    // Holding Enter to pick a suggestion must not submit it after the menu
    // closes or silently retry a rejected send. Keep Shift+Enter for newlines.
    if (event.key === "Enter" && event.repeat && !event.shiftKey) {
      event.preventDefault();
      return;
    }
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      selectionRevision.current++;
      setDismissed("explicit");
      return;
    }
    // Leave modified arrows to native text selection and navigation.
    const plainVerticalArrow =
      (event.key === "ArrowUp" || event.key === "ArrowDown") &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      !event.shiftKey;
    const caret =
      editor.current?.resizableTextArea.textArea?.selectionStart ?? cursor;
    const activeMatch =
      !dismissed &&
      triggersCurrent() &&
      editor.current?.resizableTextArea.textArea?.selectionEnd === caret &&
      matchComposerTrigger(valueRef.current, caret, triggers);
    if (
      activeMatch ||
      (!dismissed &&
        menu?.value === valueRef.current &&
        menu.end === caret &&
        !hasSelection)
    ) {
      if (event.key === "Escape") {
        event.preventDefault();
        setDismissed("explicit");
        return;
      }
      if (menu?.match && menu.items.length && plainVerticalArrow) {
        event.preventDefault();
        const down = event.key === "ArrowDown";
        const count = menu.items.length;
        const next = down
          ? (selected + 1) % count
          : selected <= 0
          ? count - 1
          : selected - 1;
        const item = menu.items[next];
        setChoice({
          provider: menu.match.provider.id,
          id: item.id,
          insertText: item.insertText,
        });
        return;
      }
      if (
        event.key === "Tab" &&
        (event.shiftKey || selected < 0 || !menu?.items.length)
      )
        return;
      if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
        event.preventDefault();
        const item = menu?.items[selected];
        if (item) choose(item);
        return;
      }
    }
    if (
      createRecall &&
      !activeMatch &&
      (recall.current || !valueRef.current.startsWith("/")) &&
      plainVerticalArrow
    ) {
      const input = editor.current?.resizableTextArea.textArea;
      const older = event.key === "ArrowUp";
      if (
        input &&
        input.selectionStart === input.selectionEnd &&
        !(
          older
            ? valueRef.current.slice(0, caret)
            : valueRef.current.slice(caret)
        ).includes("\n") &&
        !editor.current?.canMoveVertically(older ? "up" : "down")
      ) {
        void moveRecall(older);
      }
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submit(
        (event.ctrlKey || event.metaKey) && !event.altKey && onQueue
          ? onQueue
          : onSubmit,
      );
    }
  };

  const hasDraft = Boolean(value.trim() || attachments.length);
  const sendDisabled = Boolean(
    disabled ||
      paste ||
      editingReference ||
      attachmentsBlocked ||
      submitDisabled ||
      composingState ||
      pending ||
      recording ||
      uploading ||
      attachments.some((item) => item.status === "error") ||
      !hasDraft,
  );
  const showStop = onStop && (sendDisabled || !allowBusySubmit || stopping);
  const suggestionsVisible = Boolean(menuVisible && menu?.items.length);
  const activeSuggestionId =
    suggestionsVisible && menu?.items[selected]
      ? `${listId}-option-${selected}`
      : undefined;

  useLayoutEffect(() => {
    const list = suggestionList.current;
    const option = list?.children[selected];
    if (!list || !option || !activeSuggestionId) return;
    const reveal = () => revealControl(list, option);
    reveal();
    const observer = new ResizeObserver(reveal);
    observer.observe(list);
    observer.observe(option);
    return () => observer.disconnect();
  }, [activeSuggestionId, selected, menu]);

  useLayoutEffect(() => {
    const panel = toolsPanel.current;
    if (!panel) return;
    // Dialogs restore focus with preventScroll, even after a viewport resize.
    const reveal = () => {
      const active = panel.ownerDocument.activeElement;
      if (active && active !== panel && panel.contains(active))
        revealControl(panel, active, 4);
    };
    panel.addEventListener("focusin", reveal);
    const observer = new ResizeObserver(reveal);
    observer.observe(panel);
    return () => {
      panel.removeEventListener("focusin", reveal);
      observer.disconnect();
    };
  }, [hasToolbar]);

  useEffect(() => {
    if (!toolsOpen) return;
    const closeOutside = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      // Settings dialogs and dropdowns can be portalled outside the page.
      if (
        target.closest("main") &&
        !toolsPanel.current?.contains(target) &&
        !toolsToggle.current?.contains(target)
      )
        setToolsOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [toolsOpen]);

  return (
    <div
      className={styles.composer}
      onFocusCapture={resumeSuggestions}
      onBlurCapture={(event) => {
        // A late recall must not change the draft under a focused send button.
        // Keep the reader position for an explicit retry on return.
        if (
          editor.current?.resizableTextArea.textArea?.parentElement?.contains(
            event.target,
          )
        )
          selectionRevision.current++;
      }}
      onPointerDownCapture={resumeSuggestions}
      onDragOverCapture={(event) => {
        if (!Array.from(event.dataTransfer.types).includes("Files")) return;
        event.preventDefault();
        event.stopPropagation();
        const allowed = !disabled && canAttach && !paste && !editingReference;
        event.dataTransfer.dropEffect = allowed ? "copy" : "none";
        setDragging(allowed);
      }}
      onDragLeave={(event) => {
        if (
          event.relatedTarget instanceof Node &&
          event.currentTarget.contains(event.relatedTarget)
        )
          return;
        setDragging(false);
      }}
      onDropCapture={(event) => {
        setDragging(false);
        if (transferFiles(event.dataTransfer, event)) event.stopPropagation();
      }}
    >
      {dragging && !disabled && onFiles && (
        <div className={styles.dropHint} role="status">
          <Upload size={18} aria-hidden="true" />
          {t("chat.attachments.dropHere", "松开以添加附件")}
        </div>
      )}
      <Modal
        open={!!paste}
        title={t("chat.longTextPaste.title")}
        onCancel={() => finishPaste("cancel")}
        focusTriggerAfterClose={false}
        destroyOnHidden
        footer={[
          <Button key="cancel" onClick={() => finishPaste("cancel")}>
            {t("common.cancel")}
          </Button>,
          <Button
            key="file"
            disabled={!canAttach}
            onClick={() => finishPaste("file")}
          >
            {t("chat.longTextPaste.asFile")}
          </Button>,
          <Button
            key="text"
            type="primary"
            autoFocus
            onClick={() => finishPaste("text")}
          >
            {t("chat.longTextPaste.asText")}
          </Button>,
        ]}
      >
        {t("chat.longTextPaste.characters", { count: paste?.text.length ?? 0 })}
        {!canAttach && <p role="status">{t("chat.attachments.cannotAdd")}</p>}
      </Modal>
      <ReferenceEditingContext.Provider value={setEditingReference}>
        <ReferencePreviewContext.Provider value={onOpenReference}>
          <ConversationEditor
            ref={editor}
            initialRange={restored.value}
            editorCopyScope={editorCopyScope}
            completionSpace={completionSpace}
            value={value}
            disabled={disabled}
            placeholder={placeholder ?? t("chat.inputPlaceholder", "输入消息…")}
            aria-label={placeholder ?? t("chat.inputPlaceholder", "输入消息…")}
            aria-autocomplete="list"
            aria-controls={suggestionsVisible ? listId : undefined}
            aria-activedescendant={activeSuggestionId}
            onChange={(event) =>
              update(
                event.target.value,
                event.target.selectionStart ?? event.target.value.length,
              )
            }
            onSelectionChange={(start, end) => {
              if (
                valueRef.current ===
                  editor.current?.resizableTextArea.textArea?.value &&
                (range.current.start !== start || range.current.end !== end)
              )
                persist(valueRef.current, start, end);
              if (start !== end) selectionRevision.current++;
              setCursor(start);
              setHasSelection(start !== end);
            }}
            onKeyDown={keyDown}
            onCompositionStart={() => {
              composing.current = true;
              resetRecall();
              setComposingState(true);
              setMenu(undefined);
            }}
            onCompositionEnd={() => {
              composing.current = false;
              setComposingState(false);
              setCursor(
                editor.current?.resizableTextArea.textArea?.selectionStart ??
                  valueRef.current.length,
              );
            }}
            onPaste={(event) => {
              if (paste) {
                event.preventDefault();
                return;
              }
              const clipboard = event.clipboardData;
              if (transferFiles(clipboard, event) || disabled) return;
              const text = clipboard?.getData("text/plain") ?? "";
              if (!onFiles || text.length <= 10_000) return;
              event.preventDefault();
              // A pending reader must not replace the selection reserved for paste.
              if (recall.current?.busy) resetRecall();
              const input = editor.current?.resizableTextArea.textArea;
              setMenu(undefined);
              setPaste({
                text,
                revision: revision.current,
                start: input?.selectionStart ?? valueRef.current.length,
                end: input?.selectionEnd ?? valueRef.current.length,
              });
            }}
          />
        </ReferencePreviewContext.Provider>
      </ReferenceEditingContext.Provider>
      {menuVisible && menu && (
        <div
          ref={panel}
          className={styles.suggestionPanel}
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            setDismissed("explicit");
            editor.current?.focus();
          }}
        >
          <div className={styles.suggestionHeader}>
            {menu.status ? (
              <span role="status">
                {t("chat.suggestionState." + menu.status)}
              </span>
            ) : (
              <span>
                {t("chat.suggestions", "输入建议")}
                {selected >= 0 && ` · ${selected + 1}/${menu.items.length}`}
              </span>
            )}
            <button
              type="button"
              aria-label={t("chat.dismissSuggestions")}
              title={t("chat.dismissSuggestions") + " (Esc)"}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                setDismissed("explicit");
                editor.current?.focus();
              }}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
          {suggestionsVisible && (
            <ul
              ref={suggestionList}
              id={listId}
              role="listbox"
              aria-label={t("chat.suggestions", "输入建议")}
              className={styles.suggestions}
            >
              {menu.items.map((item, index) => (
                <li
                  key={item.id}
                  id={`${listId}-option-${index}`}
                  role="option"
                  aria-selected={index === selected}
                >
                  <button
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    tabIndex={-1}
                    onClick={() => choose(item)}
                  >
                    {item.label}
                    {item.description && (
                      <small
                        title={
                          typeof item.description === "string"
                            ? item.description
                            : undefined
                        }
                      >
                        {item.description}
                      </small>
                    )}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {attachments.length > 0 && (
        <ConversationAttachments
          items={attachments}
          focusEditor={() => editor.current?.focus()}
          onRemove={onRemoveAttachment}
          onRetry={onRetryAttachment}
          disabled={disabled}
        />
      )}
      {storageFailed && <div role="status">{t("chat.draftStorageFailed")}</div>}
      {attachments.length > 0 && attachmentNotice}
      {error && (
        <ConversationErrorNotice
          error={
            typeof error === "string"
              ? error
              : t(`chat.attachments.${error.attachment}`)
          }
        />
      )}
      {toolbar && (
        <div className={styles.feedback} hidden={!labels.length}>
          {groupedFeedback && (
            <button
              className={styles.feedbackSummary}
              type="button"
              aria-expanded={feedbackOpen}
              aria-controls={feedbackId}
              onClick={() => setFeedbackOpen((open) => !open)}
            >
              <CircleAlert size={15} aria-hidden="true" />
              <span>{labels.join(" · ")}</span>
              <ChevronDown size={15} aria-hidden="true" />
            </button>
          )}
          <div
            id={feedbackId}
            className={styles.feedbackRows}
            hidden={groupedFeedback && !feedbackOpen}
            ref={setFeedbackTarget}
          />
        </div>
      )}
      {speechScope && (
        <div ref={setSpeechFeedback} className={styles.speechFeedback} />
      )}
      <div className={styles.controls} data-conversation-controls>
        {attachmentControl}
        {toolbar && (
          <>
            <Button
              ref={toolsToggle}
              className={styles.toolsToggle}
              type="text"
              title={t("chat.composer.tools")}
              aria-label={t("chat.composer.tools")}
              icon={<SlidersHorizontal size={18} aria-hidden="true" />}
              aria-expanded={toolsOpen}
              aria-controls={toolsId}
              onClick={() => setToolsOpen((open) => !open)}
            />
            <div
              ref={toolsPanel}
              id={toolsId}
              className={styles.toolbar}
              data-open={toolsOpen}
              onKeyDown={(event) => {
                if (
                  !toolsOpen ||
                  event.key !== "Escape" ||
                  event.defaultPrevented ||
                  !event.currentTarget.contains(event.target as Node)
                )
                  return;
                event.stopPropagation();
                setToolsOpen(false);
                toolsToggle.current?.focus({ preventScroll: true });
              }}
            >
              <SettingsFeedbackTarget.Provider
                value={{
                  target: feedbackTarget,
                  usageTarget,
                  registerFeedback,
                  focusTools: () => {
                    const toggle = toolsToggle.current;
                    if (toggle && getComputedStyle(toggle).display !== "none")
                      toggle.focus({ preventScroll: true });
                    if (document.activeElement === document.body)
                      editor.current?.focus();
                  },
                  focusEditor: () => editor.current?.focus(),
                }}
              >
                {toolbar}
              </SettingsFeedbackTarget.Provider>
            </div>
          </>
        )}
        <div className={styles.footer}>
          {toolbar && <span ref={usageSlot} className={styles.usageSlot} />}
          {speechScope && (
            <ConversationSpeechInput
              compact
              scope={speechScope}
              feedbackTarget={speechFeedback}
              disabled={Boolean(disabled || submitDisabled || pending || paste)}
              onBusy={reportSpeech}
              onText={(text) => {
                const input = editor.current?.resizableTextArea.textArea;
                const start = input?.selectionStart ?? valueRef.current.length;
                const end = input?.selectionEnd ?? start;
                editor.current?.insertText(text, start, end);
              }}
            />
          )}
          {onStop && (
            <ConversationComposerControl
              key="stop"
              target="stop"
              label={t("chat.stop", "停止")}
              disabled={stopping}
              pending={stopping}
              onActivate={onStop}
            >
              <Button
                type={showStop ? "default" : "text"}
                className={styles.send}
                shape="circle"
                htmlType="button"
                title={t("chat.stop", "停止")}
                aria-label={t("chat.stop", "停止")}
                icon={
                  <Square size={14} fill="currentColor" aria-hidden="true" />
                }
                disabled={stopping}
                onClick={() => void onStop()}
              />
            </ConversationComposerControl>
          )}
          {!showStop && (
            <ConversationComposerControl
              key="send"
              target="send"
              label={t("chat.send", "发送")}
              disabled={sendDisabled}
              pending={pending}
              onActivate={submit}
            >
              <Button
                type="primary"
                className={styles.send}
                shape="circle"
                title={t("chat.send", "发送")}
                icon={<ArrowUp size={16} aria-hidden="true" />}
                aria-label={t("chat.send", "发送")}
                disabled={sendDisabled}
                onClick={() => {
                  editor.current?.focus();
                  void submit();
                }}
              />
            </ConversationComposerControl>
          )}
        </div>
      </div>
    </div>
  );
});
