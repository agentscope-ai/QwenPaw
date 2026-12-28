/**
 * Chat input draft persistence.
 *
 * The key helpers and `useChatInputDraft` live here so the composer contract
 * can be tested without rendering the Chat page.
 *
 * Regressions guarded here:
 * - A#82689956: drafts must be isolated per agent (the storage key carries the
 *   agent id), otherwise switching agents leaks one agent's draft into
 *   another's input box.
 * - #8351: every conversation of one agent used to share
 *   `qwenpaw_chat_input_draft_<agentId>`. A real session id is part of the
 *   key, including when no agent id is selected. That legacy entry is
 *   discarded, never copied: it has no conversation identity, so migrating
 *   it would put stale text in whichever chat opened next. Each
 *   not-yet-created composer gets
 *   `qwenpaw_chat_input_draft_<agentId>_pending_<clientSideId>`. The id lives
 *   in sessionStorage, so leaving and returning restores that composer
 *   (#4774). Starting another new chat rotates the id. The draft is handed
 *   to the real session key once an id is allocated, then the pending slot
 *   is removed.
 * - #4774: navigating away and back must restore the draft exactly (value +
 *   cursor selection), and malformed/empty stored data must never throw.
 * - #8272: sending clears only the current conversation's draft.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useLoopStore } from "../../stores/loopStore";
import { usePendingDrafts, type DraftScope } from "./pendingDrafts";
import {
  getActiveSenderTextarea,
  getSenderTextareaFromTarget,
  setTextareaValue,
} from "./utils";

export const DRAFT_STORAGE_KEY_PREFIX = "qwenpaw_chat_input_draft";
const PREFILL_CONSUMED_PREFIX = "qwenpaw_chat_prefill_consumed";

/** Sidebar sets this before navigating to /chat from another page. */
const PENDING_NEW_CHAT_FLAG = "qwenpaw_pending_new_chat";

/** sessionStorage key for the active pre-creation composer id. */
const PENDING_COMPOSER_ID_PREFIX = "qwenpaw_chat_input_pending_composer";

const PENDING_COMPOSER_ROTATED_EVENT = "qwenpaw:pending-composer-rotated";

export interface DraftState {
  draftId?: string;
  value: string;
  selectionStart: number;
  selectionEnd: number;
}

/** Pre-#8351 key. Callers must not restore this into a composer. */
export function getLegacyDraftStorageKey(agentId?: string): string {
  return agentId
    ? `${DRAFT_STORAGE_KEY_PREFIX}_${agentId}`
    : DRAFT_STORAGE_KEY_PREFIX;
}

function pendingComposerStorageKey(agentId?: string): string {
  return agentId
    ? `${PENDING_COMPOSER_ID_PREFIX}_${agentId}`
    : PENDING_COMPOSER_ID_PREFIX;
}

function pendingComposerArmedKey(agentId?: string): string {
  return `${pendingComposerStorageKey(agentId)}_armed`;
}

function createDraftId(): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random()
    .toString(36)
    .slice(2, 10)}`;
}

function isBlankDraftSession(sessionId?: string): boolean {
  return !sessionId || sessionId === "new";
}

/**
 * Sidebar sets `qwenpaw_pending_new_chat` before navigating back to `/chat`.
 * Mint once, before the composer reads storage, so the previous new chat is
 * not restored. ChatSessionInitializer still owns removing the flag.
 */
function claimFreshPendingComposer(agentId?: string): void {
  const armedKey = pendingComposerArmedKey(agentId);
  if (sessionStorage.getItem(PENDING_NEW_CHAT_FLAG) !== "1") {
    sessionStorage.removeItem(armedKey);
    return;
  }
  if (sessionStorage.getItem(armedKey) === "1") return;
  sessionStorage.setItem(armedKey, "1");
  sessionStorage.setItem(pendingComposerStorageKey(agentId), createDraftId());
}

export function getPendingComposerId(agentId?: string): string {
  claimFreshPendingComposer(agentId);
  const key = pendingComposerStorageKey(agentId);
  const existing = sessionStorage.getItem(key);
  if (existing) return existing;
  const id = createDraftId();
  sessionStorage.setItem(key, id);
  return id;
}

/** Start a different pre-creation composer, optionally with an imported draft. */
export function rotatePendingComposer(
  agentId?: string,
  initialText?: string,
): string {
  const id = createDraftId();
  if (initialText) {
    const cursor = initialText.length;
    localStorage.setItem(
      getPendingDraftStorageKey(agentId, id),
      JSON.stringify({
        value: initialText,
        selectionStart: cursor,
        selectionEnd: cursor,
      }),
    );
  }
  sessionStorage.setItem(pendingComposerStorageKey(agentId), id);
  window.dispatchEvent(
    new CustomEvent(PENDING_COMPOSER_ROTATED_EVENT, {
      detail: { agentId: agentId ?? "" },
    }),
  );
  return id;
}

function getPendingDraftStorageKey(agentId: string | undefined, id: string) {
  return `${getLegacyDraftStorageKey(agentId)}_pending_${id}`;
}

/**
 * Storage key for one conversation's draft.
 *
 * - No real session (missing, empty, or the explicit "new" route): this
 *   composer's pending slot. `/chat` and `/chat/new` share it until a new
 *   chat rotates the id. This is not the legacy per-agent key and not the
 *   old shared `__pending` slot.
 * - Real session: `qwenpaw_chat_input_draft_<agentId>_<sessionId>`.
 *   A session id is still appended when the agent id is missing.
 */
export function getDraftStorageKey(
  agentId?: string,
  sessionId?: string,
): string {
  if (isBlankDraftSession(sessionId)) {
    return getPendingDraftStorageKey(agentId, getPendingComposerId(agentId));
  }
  return `${getLegacyDraftStorageKey(agentId)}_${sessionId}`;
}

/**
 * Drop entries that have no conversation identity.
 *
 * The pre-#8351 per-agent key and the shared `__pending` slot were visible
 * to every composer of that agent. Copying either into the chat that happens
 * to open next would resurface text in an unrelated conversation, so both
 * are deleted and never migrated.
 */
export function discardLegacyDraft(agentId?: string): void {
  const legacy = getLegacyDraftStorageKey(agentId);
  const current = getDraftStorageKey(agentId);
  if (legacy !== current) localStorage.removeItem(legacy);
  const sharedPending = `${legacy}__pending`;
  if (sharedPending !== current) localStorage.removeItem(sharedPending);
}

/**
 * Move the active pre-creation draft onto a session that was just allocated.
 * Does not copy the legacy per-agent entry or any other composer's slot.
 * Drops this composer's pending slot so a later blank chat does not inherit
 * the text. Does not rotate the composer id: the route is about to become
 * the real session, and rotating here would clear the composer first.
 */
export function handoverDraftToSession(
  agentId: string | undefined,
  sessionId: string,
) {
  if (!sessionId || sessionId === "new") return;
  const fromKey = getDraftStorageKey(agentId);
  const toKey = getDraftStorageKey(agentId, sessionId);
  let moved: string | null = null;
  if (fromKey !== toKey) {
    const pending = localStorage.getItem(fromKey);
    if (pending && !localStorage.getItem(toKey)) {
      localStorage.setItem(toKey, pending);
      moved = pending;
    }
    localStorage.removeItem(fromKey);
  }
  discardLegacyDraft(agentId);
  return { fromKey, toKey, moved };
}

/**
 * Serializes a draft for persistence. Returns null when the value is empty —
 * callers must treat null as "remove the stored draft" (a leftover stale
 * draft would resurface on the next visit, regression #4774).
 */
export function serializeDraft(draft: DraftState): string | null {
  return draft.value ? JSON.stringify(draft) : null;
}

/**
 * Parses a stored draft. Returns null for missing, malformed, or empty
 * values — restore must fail soft and never throw on corrupted storage.
 */
export function parseDraft(raw: string | null): DraftState | null {
  if (!raw) return null;
  try {
    const draft = JSON.parse(raw) as DraftState;
    return draft.value ? draft : null;
  } catch {
    return null;
  }
}

export function useChatInputDraft(
  active: boolean,
  agentId?: string,
  sessionId?: string,
  prefillText?: string,
) {
  const blank = isBlankDraftSession(sessionId);
  const [, bumpPendingComposer] = useState(0);
  const storageKey = getDraftStorageKey(agentId, sessionId);
  const submitScope = useRef<DraftScope>({ storageKey, visit: 0 });
  const lastEffectStorageKey = useRef<string>();
  useLayoutEffect(() => {
    const previous = submitScope.current;
    if (previous.storageKey !== storageKey) {
      submitScope.current = { storageKey, visit: previous.visit + 1 };
    }
  }, [storageKey]);
  const getSubmitScope = useCallback(() => submitScope.current, []);
  const save = useCallback(
    (
      value: string,
      selectionStart = value.length,
      selectionEnd = selectionStart,
    ) => {
      if (!active) return;
      const scope = submitScope.current;
      // Clearing and retyping even identical text starts another draft.
      const draftId = value ? scope.draftId ?? createDraftId() : undefined;
      if (scope.draftId !== draftId) {
        submitScope.current = { ...scope, draftId };
      }
      const serialized = serializeDraft({
        value,
        selectionStart,
        selectionEnd,
        draftId,
      });
      const key = scope.handoffKey ?? scope.storageKey;
      submitScope.current.lastSaved = serialized;
      if (serialized) localStorage.setItem(key, serialized);
      else localStorage.removeItem(key);
    },
    [active],
  );
  const { invalidate, handover, pendingFor, ...submission } = usePendingDrafts(
    storageKey,
    blank ? agentId ?? "" : undefined,
    submitScope,
    save,
  );
  const onDraftChange = useCallback(
    (value: string, start?: number, end?: number) => {
      if (!active) return;
      const scope = submitScope.current;
      invalidate(scope.handoffKey ?? scope.storageKey);
      save(value, start, end);
    },
    [active, invalidate, save],
  );
  const onDraftConsumed = useCallback(
    (originalContent: string, scope: typeof submitScope.current) => {
      const key = scope.handoffKey ?? scope.storageKey;
      const saved = parseDraft(localStorage.getItem(key));
      if (
        !scope.draftId ||
        saved?.draftId !== scope.draftId ||
        saved.value !== originalContent
      )
        return;
      localStorage.removeItem(key);
      const current = submitScope.current;
      if (
        (current.handoffKey ?? current.storageKey) === key &&
        current.draftId === scope.draftId
      ) {
        submitScope.current = {
          ...current,
          draftId: undefined,
          lastSaved: null,
        };
      }
    },
    [],
  );
  const handoverComposerDraft = useCallback(
    (agentId: string, sessionId: string) => {
      const transfer = handoverDraftToSession(agentId, sessionId);
      const scope = submitScope.current;
      if (
        !transfer ||
        (scope.handoffKey ?? scope.storageKey) !== transfer.fromKey
      )
        return;
      scope.handoffKey = transfer.toKey;
      if (scope.lastSaved !== transfer.moved) scope.lastSaved = null;
      handover(transfer.fromKey, transfer.toKey, transfer.moved);
    },
    [handover],
  );

  useEffect(() => {
    const onRotated = (event: Event) => {
      const detail = (event as CustomEvent<{ agentId?: string }>).detail;
      if ((detail?.agentId ?? "") !== (agentId ?? "")) return;
      bumpPendingComposer((epoch) => epoch + 1);
    };
    const onNewChat = () => {
      if (!blank) return;
      rotatePendingComposer(agentId);
    };
    window.addEventListener(PENDING_COMPOSER_ROTATED_EVENT, onRotated);
    window.addEventListener("qwenpaw:sidebar-new-chat", onNewChat);
    return () => {
      window.removeEventListener(PENDING_COMPOSER_ROTATED_EVENT, onRotated);
      window.removeEventListener("qwenpaw:sidebar-new-chat", onNewChat);
    };
  }, [agentId, blank]);

  const restore = submission.restore;
  useEffect(() => {
    if (!active) return;
    // Ignore a pre-#8351 per-agent entry instead of restoring it (#8351).
    discardLegacyDraft(agentId);

    let restoring = false;
    const handleInput = (e: Event) => {
      if (restoring || !(e.target instanceof HTMLTextAreaElement)) return;
      const textarea = getSenderTextareaFromTarget(e.target);
      if (!textarea) return;
      onDraftChange(
        textarea.value,
        textarea.selectionStart,
        textarea.selectionEnd,
      );

      // Minimal loop mode detection: sync indicator with availableModes
      const val = textarea.value.trimStart();
      const modes = useLoopStore.getState().availableModes;
      const match = modes.find((m) => {
        if (!m.slash_command) return false;
        const prefix = `/${m.slash_command}`;
        // Match "/cmd" or "/cmd " exactly, avoid "/cmdxxx"
        return val === prefix || val.startsWith(`${prefix} `);
      });
      if (match) useLoopStore.getState().setSelectedMode(match.id);
    };

    // Read once, before the input listener, so a session switch cannot save
    // the previous conversation's text into this session's slot (#8351).
    const storedDraft = parseDraft(localStorage.getItem(storageKey));
    const existingTextarea = getActiveSenderTextarea();
    const prefillKey = `${PREFILL_CONSUMED_PREFIX}_${storageKey}`;
    const sessionChanged = lastEffectStorageKey.current !== storageKey;
    lastEffectStorageKey.current = storageKey;
    let draftToRestore = storedDraft;
    if (
      prefillText &&
      prefillText.trim() &&
      !localStorage.getItem(prefillKey)
    ) {
      // On a session change, leftover text belongs to the previous session.
      // Only the target session's own draft / edits may suppress prefill.
      // Within one session, a slow prefill must not replace user typing.
      const hasOwnText = !sessionChanged && !!existingTextarea?.value.trim();
      if (!storedDraft && !hasOwnText && !pendingFor(storageKey)) {
        onDraftChange(prefillText);
        draftToRestore = parseDraft(localStorage.getItem(storageKey));
      }
      localStorage.setItem(prefillKey, "1");
    }
    const applyStoredDraft = (textarea: HTMLTextAreaElement) => {
      const pending = pendingFor(storageKey);
      if (pending) {
        // While sending, keep the persisted value for reload or rollback.
        // Switching back must not copy a different session's input into it.
        if (textarea.value && sessionChanged) {
          restoring = true;
          try {
            setTextareaValue(textarea, "");
          } finally {
            restoring = false;
          }
        }
        if (pending.failed) restore(pending, true);
        return;
      }
      if (draftToRestore) {
        submitScope.current = {
          ...submitScope.current,
          draftId: draftToRestore.draftId,
        };
        setTextareaValue(textarea, draftToRestore.value);
        requestAnimationFrame(() => {
          textarea.selectionStart = draftToRestore.selectionStart;
          textarea.selectionEnd = draftToRestore.selectionEnd;
        });
        return;
      }
      if (textarea.value) setTextareaValue(textarea, "");
    };

    document.addEventListener("input", handleInput, true);

    // The sender textarea can already be mounted when the session changes.
    // Replace its value before the browser handles another keystroke.
    // setTextareaValue dispatches input only after the new value is in place,
    // so this save records the session's own draft (or clears an empty one).
    if (existingTextarea) applyStoredDraft(existingTextarea);

    // Restore draft on mount with polling for textarea readiness.
    let restoreAttempts = 0;
    const maxRestoreAttempts = 20;
    const restoreInterval = setInterval(() => {
      restoreAttempts++;
      const textarea = getActiveSenderTextarea();
      if (textarea) {
        clearInterval(restoreInterval);
        // A node that mounts later starts empty. Fill it from this session
        // only; do not wipe text the user already typed into it.
        if (
          textarea !== existingTextarea &&
          !textarea.value &&
          (pendingFor(storageKey) ||
            (draftToRestore &&
              parseDraft(localStorage.getItem(storageKey))?.value ===
                draftToRestore.value))
        ) {
          applyStoredDraft(textarea);
        }
      } else if (restoreAttempts >= maxRestoreAttempts) {
        clearInterval(restoreInterval);
      }
    }, 100);

    return () => {
      clearInterval(restoreInterval);
      document.removeEventListener("input", handleInput, true);

      // Input events already saved the draft. Cleanup must not overwrite it
      // with a cleared/remounted composer (including another browser tab).
    };
  }, [
    active,
    agentId,
    storageKey,
    onDraftChange,
    prefillText,
    pendingFor,
    restore,
  ]);

  return {
    ...submission,
    getSubmitScope,
    handoverComposerDraft,
    onDraftChange,
    onDraftConsumed,
  };
}
