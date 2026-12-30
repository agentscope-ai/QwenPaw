import type { IAgentScopeRuntimeWebUIInputData } from "@agentscope-ai/chat";
import { create } from "zustand";
import {
  createClientMessageId,
  extractClientMessageId,
} from "../utils/clientMessageId";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type QueueItemStatus =
  | "pending"
  | "sending"
  | "failed"
  | "sent"
  | "draft";
type HostInputStatus =
  | "submitting"
  | "pending"
  | "paused"
  | "claimed"
  | "unconfirmed";

export type QueueRunState = "idle" | "running" | "paused" | "error";

/** Attachment reference (URL only, binary not stored in queue) */
export interface QueueAttachment {
  url: string;
  name?: string;
  type?: string;
  size?: number;
}

type QueueRichContent = Pick<
  IAgentScopeRuntimeWebUIInputData,
  "images" | "mentions" | "quote"
>;

/** The SDK can also supply an uploaded image outside fileList. */
export function queueAttachments(
  item: Pick<QueueItem, "attachments" | "images">,
): QueueAttachment[] | undefined {
  if (!item.images?.length) return item.attachments;
  const files = [...(item.attachments ?? [])];
  const urls = new Set(files.map((file) => file.url));
  for (const { url, name } of item.images) {
    if (urls.has(url)) continue;
    urls.add(url);
    files.push({ url, name, type: "image/*" });
  }
  return files;
}

type QueueFailure = string | { message: string; unstartedInputId: string };

export interface QueueItem extends QueueRichContent {
  id: string;
  clientMessageId?: string;
  queueLabel?: string;
  text: string;
  attachments?: QueueAttachment[];
  /** Agent ID captured at enqueue time to prevent cross-agent delivery */
  agentId?: string;
  /** Backend session_id captured at enqueue time so background sender uses
   *  the correct session even after agent switch clears the session list. */
  backendSessionId?: string;
  userId?: string;
  channel?: string;
  privateReplyId?: string;
  requestContext?: Record<string, unknown>;
  bizParams?: Record<string, unknown>;
  status: QueueItemStatus;
  hostInput?: HostInputStatus;
  /** Resume this host input when it reaches the front of a mixed queue. */
  resumeRequested?: boolean;
  /** Edits advance the revision so a stale tab cannot submit unseen changes. */
  draftRevision?: number;
  retryCount: number;
  errorMessage?: string;
  createdAt: number;
}

export function isQueuePaused(items: QueueItem[], state: QueueRunState) {
  return (
    state === "paused" ||
    state === "error" ||
    items.some((item) => item.hostInput === "paused" && !item.resumeRequested)
  );
}

/** Data required to enqueue a new item */
export interface QueueItemInput extends QueueRichContent {
  hostInput?: "submitting";
  text: string;
  attachments?: QueueAttachment[];
  /** Agent identity captured by the caller before any async admission check. */
  agentId?: string;
  /** Authoritative backend session_id captured by the caller. */
  backendSessionId?: string;
  userId?: string;
  channel?: string;
  privateReplyId?: string;
  requestContext?: Record<string, unknown>;
  bizParams?: Record<string, unknown>;
}

// The SDK textarea can restore plain text. Rich content stays in its queue editor.
export function isComposerTextDraft(item: QueueItem) {
  return !(
    item.attachments?.length ||
    item.images?.length ||
    item.mentions?.length ||
    item.quote ||
    item.retryCount
  );
}

export function hasQueueItemContent(item: QueueItemInput | QueueItem): boolean {
  return Boolean(
    item.text.trim() ||
      item.attachments?.length ||
      item.images?.length ||
      item.mentions?.length ||
      item.quote,
  );
}

/** Chat UUIDs are globally unique. Drafts have no UUID and must be Agent-scoped.
 * These keys belong only to storage/locks; never send them to the Chat API. */
export function getQueueKey(agentId: string, chatId?: string | null): string {
  return !chatId || chatId === "new"
    ? `draft:${encodeURIComponent(agentId || "default")}`
    : chatId;
}

export function isDraftQueueKey(key: string): boolean {
  return key === "new" || key.startsWith("draft:") || key.startsWith("new:");
}

/** Locate an item after a `new` queue has migrated to its backend chat id. */
export function findQueueItemSessionId(
  queues: Record<string, QueueItem[]>,
  itemId: string,
  preferredSessionId?: string,
): string | undefined {
  if (
    preferredSessionId &&
    queues[preferredSessionId]?.some((item) => item.id === itemId)
  ) {
    return preferredSessionId;
  }
  return Object.entries(queues).find(([, items]) =>
    items.some((item) => item.id === itemId),
  )?.[0];
}

// ---------------------------------------------------------------------------
// Storage helpers (localStorage; persists across browser close, sent items
// removed eagerly via remove())
// ---------------------------------------------------------------------------

export const STORAGE_PREFIX = "qwenpaw:message-queue:";

/** Shape persisted in localStorage per session */
interface PersistedQueue {
  items: QueueItem[];
  runState: QueueRunState;
}

export function getStorageKey(sessionId: string): string {
  return `${STORAGE_PREFIX}${sessionId}`;
}

/** Read main's business-parameter snapshots through the SDK 1.2 queue shape. */
function restoreQueueIdentity(item: QueueItem): QueueItem {
  const params = item.bizParams;
  if (!params) return item;
  const text = (value: unknown): string | undefined =>
    typeof value === "string" && value ? value : undefined;
  return {
    ...item,
    backendSessionId: item.backendSessionId || text(params.session_id),
    userId: item.userId || text(params.user_id),
    channel: item.channel || text(params.channel),
    requestContext:
      item.requestContext ||
      (params.request_context && typeof params.request_context === "object"
        ? (params.request_context as Record<string, unknown>)
        : undefined),
  };
}

function readQueueFromStorage(
  sessionId: string,
  migrateLegacy = true,
): PersistedQueue | null | undefined {
  try {
    const key = getStorageKey(sessionId);
    let saved = localStorage.getItem(key);
    // One-time migration from sessionStorage (older builds used sessionStorage)
    if (!saved && migrateLegacy) {
      try {
        const legacy = sessionStorage.getItem(key);
        if (legacy) {
          localStorage.setItem(key, legacy);
          sessionStorage.removeItem(key);
          saved = legacy;
        }
      } catch {
        // ignore
      }
    }
    if (saved) {
      const parsed = JSON.parse(saved);
      const savedQueue: PersistedQueue = Array.isArray(parsed)
        ? { items: parsed, runState: "idle" }
        : parsed;
      return {
        items: (savedQueue.items ?? []).map(restoreQueueIdentity),
        runState: savedQueue.runState,
      };
    }
    return null;
  } catch {
    return undefined;
  }
}

const memoryOnlyQueues = new Set<string>();

function writeQueueToStorage(
  sessionId: string,
  items: QueueItem[],
  runState: QueueRunState,
) {
  try {
    if (items.length > 0) {
      localStorage.setItem(
        getStorageKey(sessionId),
        JSON.stringify({ items, runState }),
      );
    } else {
      localStorage.removeItem(getStorageKey(sessionId));
    }
    memoryOnlyQueues.delete(sessionId);
    return true;
  } catch {
    memoryOnlyQueues.add(sessionId);
    return false;
  }
}

/** A peer may have written the queue before its notification reaches this tab. */
function queueForMutation(
  sessionId: string,
  state: Pick<MessageQueueStore, "queues" | "runStates">,
): PersistedQueue {
  const runState = state.runStates[sessionId] ?? "idle";
  const saved = memoryOnlyQueues.has(sessionId)
    ? undefined
    : readQueueFromStorage(sessionId);
  if (
    saved &&
    saved.runState !== "paused" &&
    saved.items[0]?.status === "failed"
  ) {
    return { ...saved, runState: "error" };
  }
  return (
    saved ?? {
      items: saved === null ? [] : state.queues[sessionId] ?? [],
      runState,
    }
  );
}

export function removeQueueFromStorage(sessionId: string) {
  try {
    localStorage.removeItem(getStorageKey(sessionId));
    memoryOnlyQueues.delete(sessionId);
  } catch {
    // ignore
  }
  // Also clean any legacy sessionStorage entry
  try {
    sessionStorage.removeItem(getStorageKey(sessionId));
  } catch {
    // ignore
  }
}

// ---------------------------------------------------------------------------
// Cross-tab synchronization
// ---------------------------------------------------------------------------

type BroadcastPayload = {
  type:
    | "handoff"
    | "enqueue"
    | "remove"
    | "edit"
    | "reorder"
    | "clear"
    | "setItemStatus"
    | "migrate"
    | "runState";
  sessionId: string;
  items?: QueueItem[];
  runState?: QueueRunState;
  persisted?: boolean;
  // For migrate: target session id (sessionId is the source)
  toSessionId?: string;
  sourceItems?: QueueItem[];
  sourcePersisted?: boolean;
};

let _channel: BroadcastChannel | null = null;
function getChannel(): BroadcastChannel | null {
  if (_channel) return _channel;
  if (typeof BroadcastChannel === "undefined") return null;
  try {
    _channel = new BroadcastChannel("qwenpaw:queue");
  } catch {
    _channel = null;
  }
  return _channel;
}

function broadcast(payload: BroadcastPayload) {
  const ch = getChannel();
  if (ch) {
    try {
      ch.postMessage(payload);
    } catch {
      // ignore
    }
  }
}

function publishQueue(
  type: BroadcastPayload["type"],
  sessionId: string,
  items: QueueItem[],
  runState: QueueRunState,
) {
  const persisted = writeQueueToStorage(sessionId, items, runState);
  broadcast({ type, sessionId, items, runState, persisted });
}

function recoveredRunState(
  previous: QueueRunState,
  items: QueueItem[],
): QueueRunState {
  return previous === "error" && !items.some((item) => item.status === "failed")
    ? "idle"
    : previous;
}

function commitQueueUpdate(
  state: Pick<MessageQueueStore, "queues" | "runStates">,
  type: BroadcastPayload["type"],
  sessionId: string,
  items: QueueItem[],
  runState: QueueRunState,
) {
  publishQueue(type, sessionId, items, runState);
  return {
    queues: { ...state.queues, [sessionId]: items },
    runStates:
      runState === "idle" &&
      type !== "runState" &&
      state.runStates[sessionId] === undefined
        ? state.runStates
        : { ...state.runStates, [sessionId]: runState },
  };
}

// ---------------------------------------------------------------------------
// Send lock (Web Locks API). Ensures only one tab actively sends per session.
// ---------------------------------------------------------------------------

type LockLike = { request: (...args: unknown[]) => Promise<unknown> };

function getLockManager(): LockLike | null {
  if (typeof navigator === "undefined") return null;
  const nav = navigator as Navigator & { locks?: LockLike };
  return nav.locks ?? null;
}

function sendLockName(key: string) {
  return `qwenpaw:queue-send:${key}`;
}

// Browsers without Web Locks can still order operations within the current tab.
const localLocks = new Map<string, Promise<void>>();

async function withLocalLock<T>(
  key: string,
  fn: () => Promise<T> | T,
  ifAvailable: boolean,
) {
  const previous = localLocks.get(key);
  if (previous && ifAvailable) return null;
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  localLocks.set(key, held);
  try {
    if (previous) await previous;
    return await fn();
  } finally {
    release();
    if (localLocks.get(key) === held) localLocks.delete(key);
  }
}

export async function withSendLock<T>(
  key: string,
  fn: () => Promise<T> | T,
  options: { ifAvailable: boolean } = { ifAvailable: true },
): Promise<T | null> {
  const locks = getLockManager();
  if (!locks) return withLocalLock(key, fn, options.ifAvailable);
  try {
    const result = (await locks.request(
      sendLockName(key),
      options,
      async (lock: unknown) => {
        if (!lock) return null;
        return await fn();
      },
    )) as T | null;
    return result;
  } catch {
    return null;
  }
}

/** Queue controls must not wait on a sender that is waiting for the model. */
export async function withQueueControlLock<T>(
  key: string,
  fn: () => Promise<T>,
) {
  const controlKey = `control:${key}`;
  if (typeof navigator === "undefined" || !navigator.locks)
    return withLocalLock(controlKey, fn, false);
  return navigator.locks.request(
    sendLockName(controlKey),
    { mode: "exclusive" },
    fn,
  );
}

type SendSelection = () => Promise<void>;
export type QueueHandoff =
  | { kind: "exclusive" }
  | {
      kind: "selecting";
      selected: ReadonlySet<string>;
      enqueue: (send: SendSelection) => void;
    };

/** Serialize this tab's host selections under one dispatch lock.
 * A peer or a browser-only submission holds the lock exclusively. */
export async function trackQueueHandoff(
  key: string,
  send?: SendSelection,
  hostItemId?: string,
) {
  const store = useMessageQueueStore;
  const current = store.getState().handoffs.get(key);
  const publish = (batch: QueueHandoff) =>
    store.setState(({ handoffs }) => ({
      handoffs: new Map(handoffs).set(key, batch),
    }));
  const exclusive = { kind: "exclusive" } as const;
  if (current) {
    if (
      current.kind === "selecting" &&
      send &&
      hostItemId &&
      !current.selected.has(hostItemId)
    ) {
      current.enqueue(send);
      publish({
        ...current,
        selected: new Set(current.selected).add(hostItemId),
      });
    }
    return;
  }
  const requests = send ? [send] : [];
  publish(
    send && hostItemId
      ? {
          kind: "selecting",
          selected: new Set([hostItemId]),
          enqueue: (next) => requests.push(next),
        }
      : exclusive,
  );
  const lockKey = `handoff:${key}`;
  try {
    if (send) {
      // The automatic sender may hold the dispatch lock waiting for idle.
      const sent = await withSendLock(lockKey, async () => {
        broadcast({ type: "handoff", sessionId: key });
        // Array iteration includes selections appended during an awaited send.
        for (const dispatch of requests) await dispatch();
        publish(exclusive);
        return true;
      });
      if (sent) return;
    }
    publish(exclusive);
    // A peer owns this handoff. Reflect its lifetime, including tab closure.
    // Waiting for this lock only re-enables the buttons.
    await withSendLock(lockKey, () => {}, { ifAvailable: false });
  } finally {
    store.setState(({ handoffs }) => {
      const remaining = new Map(handoffs);
      remaining.delete(key);
      return { handoffs: remaining };
    });
  }
}

/** A newly opened chat may have missed the peer's handoff notification. */
export async function syncQueueHandoff(key: string) {
  const locks = navigator.locks;
  if (!locks?.query) return;
  try {
    const { held } = await locks.query();
    if (held?.some((lock) => lock.name === sendLockName(`handoff:${key}`)))
      await trackQueueHandoff(key);
  } catch {
    // Lock inspection can be unavailable in an embedded browser.
  }
}

/**
 * Run a background queue sender only when no mounted foreground tab owns the
 * conversation. Unlike `holdOwnershipLock`, this never waits: a missing lock
 * means the foreground owner is responsible for consuming the queue and
 * rendering its stream.
 */
export async function withAvailableOwnershipLock<T>(
  sessionId: string,
  fn: () => Promise<T> | T,
  abortSignal?: AbortSignal,
): Promise<T | null> {
  if (abortSignal?.aborted) return null;
  const locks = getLockManager();
  if (!locks) {
    return await fn();
  }
  try {
    const result = (await locks.request(
      `qwenpaw:queue-owner:${sessionId}`,
      { mode: "exclusive", ifAvailable: true },
      async (lock: unknown) => {
        if (!lock || abortSignal?.aborted) return null;
        return await fn();
      },
    )) as T | null;
    return result;
  } catch {
    return null;
  }
}

/** Acquire both the foreground ownership gate and the short-lived send lock. */
export function withBackgroundSendLock<T>(
  sessionId: string,
  fn: () => Promise<T> | T,
  abortSignal?: AbortSignal,
): Promise<T | null> {
  return withAvailableOwnershipLock(
    sessionId,
    () => withSendLock(sessionId, fn),
    abortSignal,
  );
}

/**
 * Hold a persistent exclusive ownership lock for a conversation. Only one
 * tab in the entire browser holds this lock at any time per session id.
 *
 * - Calls `onAcquired(waited)` when the lock is granted. `waited` means
 *   another owner held the lock when this tab requested it.
 * - Holds the lock until `abortSignal` is aborted (e.g. on component unmount
 *   or when the queueSessionId changes).
 * - Other tabs requesting the same lock will wait; when the current owner
 *   releases (page closed, navigated away, signal aborted), one of the
 *   waiters automatically becomes the new owner.
 * - Falls back to immediate ownership when Web Locks are unavailable, so
 *   single-tab functionality is preserved.
 */
export async function holdOwnershipLock(
  sessionId: string,
  onAcquired: (waited: boolean) => void,
  abortSignal: AbortSignal,
): Promise<void> {
  if (abortSignal.aborted) return;
  const locks = getLockManager();
  if (!locks) {
    onAcquired(false);
    return;
  }

  const key = `qwenpaw:queue-owner:${sessionId}`;
  const hold = async (lock: unknown, waited: boolean) => {
    if (!lock || abortSignal.aborted) return false;
    onAcquired(waited);
    if (!abortSignal.aborted) {
      await new Promise<void>((resolve) => {
        abortSignal.addEventListener("abort", () => resolve(), { once: true });
      });
    }
    return true;
  };
  try {
    // Web Locks supports an abort signal on the waiting request only.
    const acquired = await locks.request(
      key,
      { mode: "exclusive", ifAvailable: true },
      (lock: unknown) => hold(lock, false),
    );
    if (acquired === false && !abortSignal.aborted) {
      await locks.request(
        key,
        { mode: "exclusive", signal: abortSignal },
        (lock: unknown) => hold(lock, true),
      );
    }
  } catch {
    // The caller may abort while the ownership request is still waiting.
  }
}

// ---------------------------------------------------------------------------
// Store
// ---------------------------------------------------------------------------

interface MessageQueueStore {
  handoffs: ReadonlyMap<string, QueueHandoff>;
  /** All session queues: sessionId -> items */
  queues: Record<string, QueueItem[]>;
  /** Per-session run state: sessionId -> QueueRunState (replaces global runState) */
  runStates: Record<string, QueueRunState>;
  /**
   * Marks the most recent migrate target. The Chat page uses this to skip
   * loadFromStorage right after a migration (the in-memory state is already
   * authoritative).
   */
  lastMigratedTo: string | null;

  // Actions
  enqueue: (
    sessionId: string,
    input: QueueItemInput,
    replaceDraft?: QueueItem,
  ) => QueueItem | undefined;
  remove: (sessionId: string, id: string) => void;
  editDraft: (
    sessionId: string,
    id: string,
    update: (
      draft: QueueItem,
    ) => Partial<Pick<QueueItem, "text" | "attachments">> | undefined,
  ) => void;
  reorder: (sessionId: string, items: QueueItem[]) => void;
  clear: (sessionId: string, keepHostInputs?: boolean) => void;
  setQueueLabels: (sessionId: string, labels: Record<string, string>) => void;
  clearWaiting: (
    sessionId: string,
    localIds: ReadonlySet<string>,
    clearedInputIds: ReadonlySet<string>,
  ) => void;
  /** Move all items from one session id to another (and clear the source). */
  migrateQueue: (
    fromSessionId: string,
    toSessionId: string,
    agentId?: string,
  ) => void;
  setItemStatus: (
    sessionId: string,
    id: string,
    status: QueueItemStatus,
    failure?: QueueFailure,
    hostInput?: HostInputStatus,
  ) => QueueItem | undefined;
  /** Set run state for a specific session (persists to localStorage). */
  setRunState: (sessionId: string, state: QueueRunState) => void;
  restoreHostInputs: (
    sessionId: string,
    before: QueueItem[],
    rows: QueueItem[],
  ) => void;
  pauseQueue: (sessionId: string, hostInputIds?: string[]) => void;
  resumeQueue: (sessionId: string) => void;
  updateResumedHostInputs: (
    sessionId: string,
    inputIds: Set<string>,
    status: "pending" | "unconfirmed",
  ) => void;
  /** Get run state for a specific session (defaults to "idle"). */
  getRunState: (sessionId: string) => QueueRunState;
  claimLocalInput: (
    sessionId: string,
    id: string,
    explicit?: boolean,
  ) => QueueItem | undefined;
  consumeMigratedTo: () => string | null;
  /** Get queue for a session (read-only) */
  getQueue: (sessionId: string) => QueueItem[];
  getDispatchQueue: (sessionId: string) => QueueItem[];
  /** Remove queue items confirmed by the live stream or persisted history. */
  reconcileHistory: (
    sessionId: string,
    agentId: string,
    messages: Array<{ role?: string; metadata?: unknown }>,
  ) => void;
  /** Load queue from localStorage into memory */
  loadFromStorage: (sessionId: string) => void;
  /** Install a peer snapshot atomically without writing it back. */
  applyRemoteQueue: (
    sessionId: string,
    snapshot: Partial<PersistedQueue>,
  ) => void;
}

/** Maximum number of items allowed in a single session queue */
export const MAX_QUEUE_SIZE = 50;

export const useMessageQueueStore = create<MessageQueueStore>((set, get) => ({
  handoffs: new Map(),
  queues: {},
  runStates: {},
  lastMigratedTo: null,

  enqueue: (sessionId, input, replaceDraft) => {
    const current = queueForMutation(sessionId, get());
    // Replace a withdrawn draft and assign the new submission its own identity.
    if (
      replaceDraft &&
      (!hasQueueItemContent(input) ||
        !current.items.some(
          (item) =>
            item.id === replaceDraft.id &&
            item.status === "draft" &&
            item.draftRevision === replaceDraft.draftRevision,
        ))
    )
      return;
    if (
      current.items.filter(({ status }) => status !== "draft").length >=
      MAX_QUEUE_SIZE
    ) {
      // Queue is full, reject
      return;
    }
    // Capture the current selected agent at enqueue time so that
    // background sending uses the correct X-Agent-Id even after switch.
    let agentId = input.agentId;
    try {
      if (!agentId) {
        const agentStorage =
          sessionStorage.getItem("qwenpaw-agent-storage") ||
          localStorage.getItem("qwenpaw-agent-storage");
        if (agentStorage) {
          const parsed = JSON.parse(agentStorage);
          agentId = parsed?.state?.selectedAgent || undefined;
        }
      }
    } catch {
      // ignore
    }
    // Capture backend session_id so background sender targets the correct
    // session even if the session list is cleared after agent switch.
    const backendSessionId = input.backendSessionId;
    const clientMessageId = createClientMessageId();
    const item: QueueItem = {
      id: `mq-${clientMessageId}`,
      clientMessageId,
      text: input.text,
      attachments: input.attachments,
      images: input.images,
      mentions: input.mentions,
      quote: input.quote,
      agentId,
      backendSessionId,
      userId: input.userId,
      channel: input.channel,
      privateReplyId: input.privateReplyId,
      requestContext: input.requestContext
        ? structuredClone(input.requestContext)
        : undefined,
      bizParams: input.bizParams ? structuredClone(input.bizParams) : undefined,
      status: input.hostInput ? "sending" : "pending",
      hostInput: input.hostInput,
      retryCount: 0,
      createdAt: Date.now(),
    };
    set((state) =>
      commitQueueUpdate(
        state,
        "enqueue",
        sessionId,
        replaceDraft
          ? [
              ...current.items.filter((entry) => entry.id !== replaceDraft.id),
              item,
            ]
          : [...current.items, item],
        current.runState,
      ),
    );
    return item;
  },

  remove: (sessionId: string, id: string) => {
    set((state) => {
      const { items: current, runState } = queueForMutation(sessionId, state);
      const nextItems = current.filter((it) => it.id !== id);
      return commitQueueUpdate(state, "remove", sessionId, nextItems, runState);
    });
  },

  editDraft: (sessionId, id, update) => {
    const { items, runState } = queueForMutation(sessionId, get());
    const draft = items.find(
      (item) => item.id === id && item.status === "draft",
    );
    if (!draft) return;
    const changes = update(draft);
    if (!changes) return;
    const next = {
      ...draft,
      ...changes,
      draftRevision: (draft.draftRevision ?? 0) + 1,
    };
    set((state) =>
      commitQueueUpdate(
        state,
        "edit",
        sessionId,
        items.map((item) => (item.id === id ? next : item)),
        runState,
      ),
    );
  },

  reorder: (sessionId: string, items: QueueItem[]) => {
    set((state) => {
      const { items: current, runState } = queueForMutation(sessionId, state);
      const byId = new Map(current.map((item) => [item.id, item]));
      const ordered = items.flatMap(({ id }) => {
        const item = byId.get(id);
        byId.delete(id);
        return item ? [item] : [];
      });
      const nextItems = [...ordered, ...byId.values()];
      return commitQueueUpdate(
        state,
        "reorder",
        sessionId,
        nextItems,
        runState,
      );
    });
  },

  setQueueLabels: (sessionId, labels) => {
    set((state) => {
      const { items, runState } = queueForMutation(sessionId, state);
      const next = items.map((item) => {
        if (item.status === "draft" || item.queueLabel) return item;
        const queueLabel = labels[item.clientMessageId ?? item.id];
        return typeof queueLabel === "string" ? { ...item, queueLabel } : item;
      });
      if (next.every((item, index) => item === items[index])) return state;
      return commitQueueUpdate(state, "edit", sessionId, next, runState);
    });
  },

  clearWaiting: (sessionId, localIds, clearedInputIds) => {
    set((state) => {
      const { items, runState } = queueForMutation(sessionId, state);
      const remaining = items.filter((item) => {
        if (item.hostInput)
          return !clearedInputIds.has(item.clientMessageId ?? item.id);
        return (
          !localIds.has(item.id) ||
          (item.status !== "pending" && item.status !== "failed")
        );
      });
      return commitQueueUpdate(
        state,
        "remove",
        sessionId,
        remaining,
        recoveredRunState(runState, remaining),
      );
    });
  },

  clear: (sessionId: string, keepHostInputs = false) => {
    set((state) => {
      const items = keepHostInputs
        ? queueForMutation(sessionId, state).items.filter(
            (item) => item.hostInput,
          )
        : [];
      const queues = { ...state.queues };
      if (items.length > 0) queues[sessionId] = items;
      else delete queues[sessionId];
      const runStates = { ...state.runStates };
      delete runStates[sessionId];
      publishQueue("clear", sessionId, items, "idle");
      return { queues, runStates };
    });
  },

  migrateQueue: (
    fromSessionId: string,
    toSessionId: string,
    agentId?: string,
  ) => {
    if (fromSessionId === toSessionId) return;
    set((state) => {
      const source = queueForMutation(fromSessionId, state);
      const destination = queueForMutation(toSessionId, state);
      const fromItems = source.items;
      const moving = agentId
        ? fromItems.filter((item) => (item.agentId || "default") === agentId)
        : fromItems;
      if (moving.length === 0 && (agentId || !state.runStates[fromSessionId]))
        return state;
      const movingIds = new Set(moving.map((item) => item.id));
      const remaining = fromItems.filter((item) => !movingIds.has(item.id));
      const toItems = destination.items;
      // Preserve order: existing destination items first, migrated source items appended.
      const existingIds = new Set(toItems.map((item) => item.id));
      const merged = [
        ...toItems,
        ...moving.filter((item) => !existingIds.has(item.id)),
      ];
      const queues = { ...state.queues, [toSessionId]: merged };
      if (remaining.length) queues[fromSessionId] = remaining;
      else delete queues[fromSessionId];
      // Carry over the from-session's runState to the destination if not already set.
      const runStates = { ...state.runStates };
      if (destination.runState !== "idle" || runStates[toSessionId]) {
        runStates[toSessionId] = destination.runState;
      } else if (fromItems.length || runStates[fromSessionId]) {
        runStates[toSessionId] = source.runState;
      }
      if (remaining.length) runStates[fromSessionId] = source.runState;
      else delete runStates[fromSessionId];
      const destRunState = runStates[toSessionId] ?? "idle";
      const persisted = writeQueueToStorage(toSessionId, merged, destRunState);
      const sourcePersisted = writeQueueToStorage(
        fromSessionId,
        remaining,
        runStates[fromSessionId] ?? "idle",
      );
      broadcast({
        type: "migrate",
        sessionId: fromSessionId,
        toSessionId,
        items: merged,
        sourceItems: remaining,
        runState: destRunState,
        persisted,
        sourcePersisted,
      });
      return { queues, runStates, lastMigratedTo: toSessionId };
    });
  },

  // Read the persisted order and pause state after waiting for the backend.
  // A peer may have changed them before its notification reaches this tab.
  claimLocalInput: (sessionId, id, explicit = false) => {
    const state = get();
    const { items, runState } = queueForMutation(sessionId, state);
    const item = explicit
      ? items.find((entry) => entry.id === id)
      : items.find((entry) => entry.status !== "draft");
    if (!item || item.id !== id || item.hostInput || item.status !== "pending")
      return;
    if (
      !explicit &&
      (runState === "paused" ||
        runState === "error" ||
        state.handoffs.has(sessionId))
    )
      return;
    const sending = { ...item, status: "sending" as const };
    set(
      commitQueueUpdate(
        state,
        "setItemStatus",
        sessionId,
        items.map((entry) => (entry === item ? sending : entry)),
        runState,
      ),
    );
    return sending;
  },

  setItemStatus: (
    sessionId: string,
    id: string,
    status: QueueItemStatus,
    failure?: QueueFailure,
    hostInput?: HostInputStatus,
  ) => {
    const { items, runState: previousRunState } = queueForMutation(
      sessionId,
      get(),
    );
    const current = items.find((item) => item.id === id);
    if (!current) return;
    // Only an explicit new submission can put a withdrawn draft back into dispatch.
    if (current.status === "draft")
      return status === "draft" ? current : undefined;
    if (
      status === "draft" &&
      current.status === "sending" &&
      !current.hostInput
    )
      return;

    const updated = {
      ...current,
      status,
      errorMessage: typeof failure === "string" ? failure : failure?.message,
      hostInput,
      retryCount: current.retryCount + (status === "failed" ? 1 : 0),
    };
    if (typeof failure === "object") {
      // The host settled this ID without running it. Reserve one new ID for
      // a manual retry, shared by all tabs. Ignore stale receipts.
      if (current.clientMessageId !== failure.unstartedInputId) return;
      updated.clientMessageId = createClientMessageId();
      delete updated.queueLabel;
    }
    if (status === "draft" && current.images?.length) {
      // The editor has a single removable file list.
      updated.attachments = queueAttachments(current);
      delete updated.images;
    }
    if (
      !hostInput ||
      (current.hostInput === "paused" && hostInput !== "paused")
    )
      delete updated.resumeRequested;
    const nextItems = items.map((item) => (item.id === id ? updated : item));
    let runState = previousRunState;
    if (status === "failed") runState = "error";
    else if (status === "draft")
      runState = recoveredRunState(previousRunState, nextItems);
    set((state) =>
      commitQueueUpdate(state, "setItemStatus", sessionId, nextItems, runState),
    );
    return updated;
  },

  setRunState: (sessionId: string, runState: QueueRunState) => {
    if (runState === "paused") return get().pauseQueue(sessionId);
    set((state) => {
      const { items } = queueForMutation(sessionId, state);
      return commitQueueUpdate(state, "runState", sessionId, items, runState);
    });
  },

  restoreHostInputs: (sessionId, before, rows) => {
    set((state) => {
      const { items, runState } = queueForMutation(sessionId, state);
      const key = (item: QueueItem) => item.clientMessageId ?? item.id;
      const known = new Set(before.map(key));
      const current = new Map(items.map((item) => [key(item), item]));
      const ordered: QueueItem[] = [];
      for (const row of rows) {
        const existing = current.get(key(row));
        // Retain local file details and any newer receipt. Don't resurrect
        // a withdrawal or deletion that won the race with the snapshot.
        if (existing?.hostInput) ordered.push(existing);
        else if (
          existing?.status === "failed" ||
          (existing?.status === "pending" && existing.retryCount)
        ) {
          ordered.push({
            ...existing,
            hostInput: row.hostInput,
            status: "sending",
            errorMessage: undefined,
          });
        } else if (!existing && !known.has(key(row))) ordered.push(row);
      }

      // Only replace host slots. Drafts and mixed-queue entries stay in place.
      const ids = new Set(ordered.map(key));
      let index = 0;
      const restored = items.map((item) =>
        ids.has(key(item)) ? ordered[index++] : item,
      );
      restored.push(...ordered.slice(index));
      if (restored.every((item, i) => item === items[i])) return state;
      const paused = restored.some(
        (item) => item.hostInput === "paused" && !item.resumeRequested,
      );
      return commitQueueUpdate(
        state,
        "setItemStatus",
        sessionId,
        restored,
        paused ? "paused" : recoveredRunState(runState, restored),
      );
    });
  },

  pauseQueue: (sessionId, hostInputIds = []) => {
    const paused = new Set(hostInputIds);
    set((state) => {
      const { items } = queueForMutation(sessionId, state);
      const next = items.map((item) => {
        if (item.hostInput && paused.has(item.clientMessageId ?? item.id))
          return {
            ...item,
            hostInput: "paused" as const,
            resumeRequested: false,
          };
        return item.resumeRequested
          ? { ...item, resumeRequested: false }
          : item;
      });
      return commitQueueUpdate(state, "runState", sessionId, next, "paused");
    });
  },

  resumeQueue: (sessionId) => {
    set((state) => {
      const { items } = queueForMutation(sessionId, state);
      const next = items.map((item) =>
        item.hostInput ? { ...item, resumeRequested: true } : item,
      );
      return commitQueueUpdate(state, "runState", sessionId, next, "running");
    });
  },

  updateResumedHostInputs: (sessionId, inputIds, status) => {
    set((state) => {
      const { items, runState } = queueForMutation(sessionId, state);
      if (runState === "paused" || runState === "error") return state;
      const next = items.map((item) =>
        inputIds.has(item.id) && item.hostInput === "paused"
          ? { ...item, hostInput: status, resumeRequested: false }
          : item,
      );
      return commitQueueUpdate(
        state,
        "setItemStatus",
        sessionId,
        next,
        runState,
      );
    });
  },

  getRunState: (sessionId: string): QueueRunState => {
    return get().runStates[sessionId] ?? "idle";
  },

  consumeMigratedTo: () => {
    const v = get().lastMigratedTo;
    if (v !== null) set({ lastMigratedTo: null });
    return v;
  },

  getQueue: (sessionId: string) => {
    return get().queues[sessionId] ?? [];
  },

  getDispatchQueue: (sessionId: string) =>
    get()
      .getQueue(sessionId)
      .filter((item) => item.status !== "draft"),

  reconcileHistory: (sessionId, agentId, messages) => {
    const received = new Set(
      messages
        .filter((message) => message.role === "user")
        .map((message) => extractClientMessageId(message.metadata))
        .filter(Boolean),
    );
    if (received.size === 0) return;
    const { items: current, runState: previous } = queueForMutation(
      sessionId,
      get(),
    );
    const items = current.filter(
      (item) =>
        item.status === "draft" ||
        // Host inputs need a receipt or terminal turn, not just a user echo.
        item.hostInput ||
        (item.agentId || "default") !== agentId ||
        !item.clientMessageId ||
        !received.has(item.clientMessageId),
    );
    if (items.length === current.length) return;
    const runState = recoveredRunState(previous, items);
    set((state) =>
      commitQueueUpdate(state, "setItemStatus", sessionId, items, runState),
    );
  },

  loadFromStorage: (sessionId: string) => {
    if (memoryOnlyQueues.has(sessionId)) return;
    const saved = readQueueFromStorage(sessionId);
    if (saved === undefined) return;
    if (saved) {
      set((state) => ({
        queues: { ...state.queues, [sessionId]: saved.items },
        // A failed head requires an explicit retry, including for older saves
        // that recorded its item status without recording the error run state.
        runStates: {
          ...state.runStates,
          [sessionId]:
            saved.runState === "paused"
              ? "paused"
              : saved.runState === "error" ||
                saved.items[0]?.status === "failed"
              ? "error"
              : "idle",
        },
      }));
    } else {
      // Ensure stale in-memory state is cleared so callers see an empty queue.
      set((state) => {
        if (!(sessionId in state.queues)) return state;
        const queues = { ...state.queues };
        delete queues[sessionId];
        return { queues };
      });
    }
  },

  applyRemoteQueue: (sessionId, { items, runState }) => {
    set((state) => {
      const queues = items ? { ...state.queues } : state.queues;
      if (items?.length) queues[sessionId] = items;
      else if (items) delete queues[sessionId];
      return {
        queues,
        runStates: runState
          ? { ...state.runStates, [sessionId]: runState }
          : state.runStates,
      };
    });
  },
}));

/** Recover legacy drafts before acquiring foreground ownership. A separate
 * exclusive lock serializes the shared legacy read/partition/write across tabs. */
export async function recoverLegacyDraftQueue(
  queueKey: string,
  signal?: AbortSignal,
): Promise<void> {
  if (!queueKey.startsWith("draft:")) return;
  const agentId = decodeURIComponent(queueKey.slice(6));
  const sources = ["new", `new:${agentId}`];
  if (!sources.some((key) => readQueueFromStorage(key)?.items.length)) return;
  const recover = () => {
    if (signal?.aborted) return;
    const store = useMessageQueueStore.getState();
    store.loadFromStorage(queueKey);
    for (const source of sources) {
      if (!readQueueFromStorage(source)?.items.length) continue;
      store.loadFromStorage(source);
      store.migrateQueue(source, queueKey, agentId);
    }
  };
  const locks = getLockManager();
  if (!locks) {
    recover();
    return;
  }
  try {
    await locks.request(
      "qwenpaw:queue-migrate:legacy-new",
      { mode: "exclusive", signal },
      recover,
    );
  } catch (error) {
    if (!signal?.aborted) throw error;
  }
}

// ---------------------------------------------------------------------------
// Cross-tab listeners. These mutate in-memory state only; they never re-write
// storage or re-broadcast (which would loop).
// ---------------------------------------------------------------------------

function receivePeerQueue(
  sessionId: string,
  persisted: boolean | undefined,
  items?: QueueItem[],
  runState?: QueueRunState,
) {
  const store = useMessageQueueStore.getState();
  if (persisted) {
    const latest = readQueueFromStorage(sessionId, false);
    if (latest !== undefined) {
      memoryOnlyQueues.delete(sessionId);
      store.applyRemoteQueue(
        sessionId,
        latest ?? {
          items: [],
          runState: items?.length ? "idle" : runState ?? "idle",
        },
      );
      return;
    }
  } else if (persisted === false) {
    memoryOnlyQueues.add(sessionId);
  }
  if (items || runState)
    store.applyRemoteQueue(sessionId, {
      items: items?.map(restoreQueueIdentity),
      runState,
    });
}

if (typeof window !== "undefined") {
  // BroadcastChannel: same-origin, instant updates between tabs.
  const ch = getChannel();
  if (ch) {
    ch.addEventListener("message", (event: MessageEvent<BroadcastPayload>) => {
      const data = event.data;
      if (!data || typeof data !== "object") return;
      if (data.type === "handoff") {
        void trackQueueHandoff(data.sessionId);
        return;
      }
      if (data.type === "migrate") {
        receivePeerQueue(
          data.sessionId,
          data.sourcePersisted,
          data.sourceItems ?? [],
        );
        if (data.toSessionId)
          receivePeerQueue(
            data.toSessionId,
            data.persisted,
            data.items,
            data.runState,
          );
        return;
      }
      receivePeerQueue(
        data.sessionId,
        data.persisted,
        data.items,
        data.runState,
      );
    });
  }

  // storage event: fallback for environments without BroadcastChannel, and
  // also covers the case where another tab wrote without our channel.
  window.addEventListener("storage", (event) => {
    if (!event.key || !event.key.startsWith(STORAGE_PREFIX)) return;
    const sessionId = event.key.slice(STORAGE_PREFIX.length);
    try {
      if (localStorage.getItem(event.key) === event.newValue)
        receivePeerQueue(sessionId, true);
    } catch {
      // Storage may be disabled by the browser.
    }
  });
}
