import { create } from "zustand";
import { request } from "@/api/request";

export type LoopModeSource = "builtin" | "custom" | "plugin";
export type LoopSessionState =
  | "idle"
  | "starting"
  | "running"
  | "awaiting_user";

export interface LoopModeInfo {
  id: string;
  name: string;
  slash_command: string;
  description: string;
  source: LoopModeSource;
  /** Plugin-owned display names keyed by locale (e.g. en, zh-CN). */
  name_i18n?: Record<string, string> | null;
  /** Plugin-owned menu summaries keyed by locale. */
  description_i18n?: Record<string, string> | null;
}

interface LoopModeStatusResponse {
  state: "idle" | "running" | "awaiting_user";
  mode: LoopModeInfo | null;
  selected_mode_id?: string;
}

export const DEFAULT_LOOP_MODE: LoopModeInfo = {
  id: "default",
  name: "default",
  slash_command: "",
  description: "The standard guarded agent loop.",
  source: "builtin",
};

let catalogRequestId = 0;
let statusRequestId = 0;
let selectionRevision = 0;

interface LoopState {
  selectedModeId: string;
  pendingSelection: Promise<boolean> | null;
  availableModes: LoopModeInfo[];
  sessionState: LoopSessionState;
  activeMode: LoopModeInfo | null;
  catalogLoading: boolean;
  catalogError: boolean;
  setSelectedMode: (modeId: string) => void;
  saveSelectedMode: (
    modeId: string,
    persist: () => Promise<boolean>,
  ) => Promise<boolean>;
  setAvailableModes: (modes: LoopModeInfo[]) => void;
  setStartingMode: (mode: LoopModeInfo) => void;
  setRunningMode: () => void;
  setSessionMode: (
    mode: LoopModeInfo,
    state: "running" | "awaiting_user",
  ) => void;
  clearActiveMode: () => void;
  resetSessionMode: () => void;
  setCatalogLoading: (loading: boolean) => void;
  setCatalogError: (error: boolean) => void;
}

export const useLoopStore = create<LoopState>((set, get) => ({
  selectedModeId: DEFAULT_LOOP_MODE.id,
  pendingSelection: null,
  availableModes: [DEFAULT_LOOP_MODE],
  sessionState: "idle",
  activeMode: null,
  catalogLoading: false,
  catalogError: false,

  setSelectedMode: (modeId) => {
    selectionRevision += 1;
    set({ selectedModeId: modeId });
  },
  saveSelectedMode: (modeId, persist) => {
    // Submissions share the result of this write. A failed or superseded
    // switch must leave the draft unsent, not send it under the old mode.
    const pending: Promise<boolean> = persist()
      .then((saved) => {
        if (!saved || get().pendingSelection !== pending) return false;
        get().setSelectedMode(modeId);
        return true;
      })
      .catch(() => false)
      .finally(() => {
        if (get().pendingSelection === pending) set({ pendingSelection: null });
      });
    set({ pendingSelection: pending });
    return pending;
  },
  setAvailableModes: (modes) => {
    const normalized = normalizeModes(modes);
    const selectedModeId = normalized.some(
      (mode) => mode.id === get().selectedModeId,
    )
      ? get().selectedModeId
      : DEFAULT_LOOP_MODE.id;
    set({ availableModes: normalized, selectedModeId });
  },
  setStartingMode: (mode) =>
    set({ sessionState: "starting", activeMode: mode }),
  setRunningMode: () => {
    if (get().sessionState === "starting" && get().activeMode) {
      set({ sessionState: "running" });
    }
  },
  setSessionMode: (mode, sessionState) =>
    set({ sessionState, activeMode: mode }),
  clearActiveMode: () => {
    statusRequestId += 1;
    set({ sessionState: "idle", activeMode: null });
  },
  // Only a change of conversation or agent resets the user's choice.
  resetSessionMode: () => {
    statusRequestId += 1;
    set({
      sessionState: "idle",
      activeMode: null,
      selectedModeId: DEFAULT_LOOP_MODE.id,
      pendingSelection: null,
    });
  },
  setCatalogLoading: (loading) => set({ catalogLoading: loading }),
  setCatalogError: (error) => set({ catalogError: error }),
}));

function normalizeModes(modes: LoopModeInfo[]): LoopModeInfo[] {
  const result: LoopModeInfo[] = [];
  const seen = new Set<string>();
  const source = modes.some((mode) => mode.id === DEFAULT_LOOP_MODE.id)
    ? modes
    : [DEFAULT_LOOP_MODE, ...modes];
  source.forEach((mode) => {
    if (!mode.id || seen.has(mode.id)) return;
    seen.add(mode.id);
    result.push(mode);
  });
  return result;
}

export function getSelectedLoopMode(): LoopModeInfo {
  const state = useLoopStore.getState();
  return (
    state.availableModes.find((mode) => mode.id === state.selectedModeId) ??
    DEFAULT_LOOP_MODE
  );
}

export function applyLoopModeCommand(text: string, mode: LoopModeInfo): string {
  const command = mode.slash_command.trim();
  if (!command) return text;
  const trimmed = text.trimStart();
  const prefix = `/${command}`;
  const firstToken = trimmed.split(/\s/, 1)[0];
  if (firstToken.toLowerCase() === prefix.toLowerCase()) return text;
  return `${prefix} ${text}`;
}

export function findLoopModeForCommand(text: string): LoopModeInfo | null {
  const command = text
    .trimStart()
    .match(/^\/(\S+)/)?.[1]
    ?.toLowerCase();
  if (!command) return null;
  return (
    useLoopStore
      .getState()
      .availableModes.find(
        (mode) => mode.slash_command.toLowerCase() === command,
      ) ?? null
  );
}

export function prepareLoopModeMessage(text: string): string {
  const state = useLoopStore.getState();
  // An empty command would show usage help instead of submitting the media.
  if (state.sessionState !== "idle" || !text.trim()) return text;
  const selected = getSelectedLoopMode();
  const manual = findLoopModeForCommand(text);
  if (!manual && text.trimStart().startsWith("/")) return text;
  const mode = manual ?? selected;
  if (!mode || mode.id === DEFAULT_LOOP_MODE.id) return text;
  return applyLoopModeCommand(text, mode);
}

export function beginLoopModeSubmission(text: string): string {
  const state = useLoopStore.getState();
  const manual = findLoopModeForCommand(text);
  if (!manual && text.trimStart().startsWith("/")) return text;
  if (state.sessionState !== "idle" && state.activeMode) {
    statusRequestId += 1;
    state.setStartingMode(state.activeMode);
    return text;
  }
  const prepared = prepareLoopModeMessage(text);
  const mode = findLoopModeForCommand(prepared);
  if (mode && mode.id !== DEFAULT_LOOP_MODE.id) {
    statusRequestId += 1;
    state.setStartingMode(mode);
  }
  return prepared;
}

export function markLoopModeRunning(): void {
  useLoopStore.getState().setRunningMode();
}

export async function fetchAvailableLoopModes(
  signal?: AbortSignal,
): Promise<void> {
  const requestId = ++catalogRequestId;
  const store = useLoopStore.getState();
  store.setCatalogLoading(true);
  store.setCatalogError(false);
  try {
    const modes = await request<LoopModeInfo[]>("/loops", { signal });
    if (requestId === catalogRequestId) {
      useLoopStore.getState().setAvailableModes(modes ?? []);
    }
  } catch (error) {
    if (
      requestId === catalogRequestId &&
      (error as Error)?.name !== "AbortError"
    ) {
      useLoopStore.getState().setCatalogError(true);
    }
  } finally {
    if (requestId === catalogRequestId) {
      useLoopStore.getState().setCatalogLoading(false);
    }
  }
}

export interface LoopStatusTarget {
  chatId?: string | null;
  sessionId?: string | null;
  signal?: AbortSignal;
}

export async function fetchActiveLoopMode({
  chatId,
  sessionId,
  signal,
}: LoopStatusTarget): Promise<void> {
  const requestId = ++statusRequestId;
  const revision = selectionRevision;
  const params = new URLSearchParams();
  if (chatId) params.set("chat_id", chatId);
  if (sessionId) params.set("session_id", sessionId);
  if (params.size === 0) {
    useLoopStore.getState().clearActiveMode();
    return;
  }
  try {
    const status = await request<LoopModeStatusResponse>(
      `/loops/status?${params.toString()}`,
      { signal },
    );
    if (requestId === statusRequestId && !signal?.aborted) {
      // A status read can race a newer choice saved from the selector.
      if (revision === selectionRevision && status.selected_mode_id) {
        useLoopStore.getState().setSelectedMode(status.selected_mode_id);
      }
      if (status.state === "idle") {
        useLoopStore.getState().clearActiveMode();
      } else if (status.mode) {
        useLoopStore.getState().setSessionMode(status.mode, status.state);
      }
    }
  } catch {
    // Preserve the last known state when synchronization is unavailable.
  }
}
