import {
  conversationActivity,
  type createActivityGate,
} from "../../conversation-host/activityGate";
import { ADVISOR_LOOP_MODE_ID } from "../../../constants/loopMode";
import { request } from "../../../api/request";
import {
  DEFAULT_LOOP_MODE,
  applyLoopModeCommand,
  type LoopModeInfo,
} from "../../../stores/loopStore";

export interface ConversationLoopSnapshot {
  selectedId: string;
  modes: readonly LoopModeInfo[];
  state: "idle" | "starting" | "running" | "awaiting_user" | "unknown";
  active?: LoopModeInfo;
  loading: boolean;
  switching: boolean;
  error?: unknown;
}
interface LoopStatus {
  state: "idle" | "running" | "awaiting_user";
  mode: LoopModeInfo | null;
}

/** Validate plugin descriptors before either the picker or slash menu uses them. */
export function isConversationLoopMode(mode: LoopModeInfo): boolean {
  return (
    typeof mode?.id === "string" &&
    Boolean(mode.id.trim()) &&
    typeof mode.name === "string" &&
    typeof mode.description === "string" &&
    typeof mode.slash_command === "string" &&
    ["builtin", "custom", "plugin"].includes(mode.source) &&
    [mode.name_i18n, mode.description_i18n].every(
      (dictionary) =>
        dictionary == null ||
        (typeof dictionary === "object" &&
          Object.values(dictionary).every(
            (value) => typeof value === "string",
          )),
    )
  );
}

/** A mode observation belongs to one visit; it never determines execution idleness. */
export function createConversationLoop(
  agentId: string,
  readStatus = (chatId: string, signal: AbortSignal) =>
    request<LoopStatus>(
      `/loops/status?${new URLSearchParams({ chat_id: chatId })}`,
      {
        headers: { "X-Agent-Id": agentId },
        signal,
      },
    ),
  dependencies: {
    gate?: ReturnType<typeof createActivityGate>;
    exit?: (chatId: string) => Promise<void>;
  } = {},
) {
  let snapshot: ConversationLoopSnapshot = {
    selectedId: "default",
    modes: [DEFAULT_LOOP_MODE],
    state: "idle",
    loading: false,
    switching: false,
  };
  let chatId: string | undefined;
  let generation = 0;
  let disposed = false;
  let current: AbortController | undefined;
  let submitting = false;
  let unconfirmedSelection: number | undefined;
  const listeners = new Set<() => void>();
  const publish = (next: Partial<ConversationLoopSnapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...next };
    listeners.forEach((listener) => listener());
  };
  const invalidate = () => {
    generation++;
    current?.abort();
    current = undefined;
  };
  const refresh = async () => {
    if (disposed || submitting || snapshot.switching) return;
    invalidate();
    if (!chatId) {
      publish({
        state: "idle",
        active: undefined,
        loading: false,
        error: undefined,
      });
      return;
    }
    const visit = generation;
    const controller = new AbortController();
    current = controller;
    publish({ loading: true, error: undefined });
    try {
      const result = await readStatus(chatId, controller.signal);
      if (disposed || generation !== visit || controller.signal.aborted) return;
      if (
        !["idle", "running", "awaiting_user"].includes(result.state) ||
        (result.state === "idle"
          ? result.mode != null
          : !result.mode || !isConversationLoopMode(result.mode))
      )
        throw new Error("Invalid loop status");
      publish({
        state: result.state,
        active: result.mode ?? undefined,
        loading: false,
      });
    } catch (error) {
      if (!disposed && generation === visit && !controller.signal.aborted)
        publish({ state: "unknown", loading: false, error });
    } finally {
      if (current === controller) current = undefined;
    }
  };
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setChat(next: string | undefined) {
      if (chatId === next) return;
      chatId = next;
      if (!submitting) {
        unconfirmedSelection = undefined;
        invalidate();
        publish({
          state: next ? "unknown" : "idle",
          active: undefined,
          loading: false,
          switching: false,
        });
      }
    },
    setModes(modes: readonly LoopModeInfo[]) {
      const unique = new Map([
        [DEFAULT_LOOP_MODE.id, DEFAULT_LOOP_MODE],
        ...modes
          .filter((mode) => mode.id)
          .map((mode) => [mode.id, mode] as const),
      ]);
      publish({
        modes: [...unique.values()],
        selectedId: unique.has(snapshot.selectedId)
          ? snapshot.selectedId
          : "default",
      });
    },
    select(id: string) {
      if (
        disposed ||
        submitting ||
        snapshot.switching ||
        snapshot.loading ||
        snapshot.state !== "idle" ||
        !snapshot.modes.some((mode) => mode.id === id)
      )
        return false;
      unconfirmedSelection = undefined;
      publish({ selectedId: id });
      return true;
    },
    begin(text: string) {
      if (disposed || submitting || snapshot.switching)
        throw new Error("Loop submission is already pending");
      const before = snapshot;
      const trimmed = text.trimStart();
      const slashInput = trimmed.startsWith("/");
      const command = trimmed.match(/^\/(\S+)/)?.[1]?.toLowerCase();
      const manual = snapshot.modes.find(
        (mode) => mode.slash_command.toLowerCase() === command,
      );
      const selected =
        snapshot.modes.find((mode) => mode.id === snapshot.selectedId) ??
        DEFAULT_LOOP_MODE;
      // An unknown observation cannot justify injecting a new mode command.
      if (
        (snapshot.loading || snapshot.state === "unknown") &&
        selected.id !== "default" &&
        !slashInput
      )
        throw new Error(
          "Loop state is not confirmed; refresh before starting the selected mode",
        );
      const active =
        snapshot.state === "running" || snapshot.state === "awaiting_user"
          ? snapshot.active
          : undefined;
      const mode =
        slashInput && !manual ? undefined : active ?? manual ?? selected;
      const prepared =
        !active && mode && mode.id !== "default"
          ? applyLoopModeCommand(text, mode)
          : text;
      invalidate();
      const visit = generation;
      unconfirmedSelection = undefined;
      submitting = true;
      publish({
        state: mode && mode.id !== "default" ? "starting" : before.state,
        active: mode?.id !== "default" ? mode : before.active,
        loading: false,
      });
      let settled = false;
      return {
        text: prepared,
        confirmReceipt() {
          // Refreshing the loop status does not acknowledge the submission.
          if (disposed || unconfirmedSelection !== visit) return;
          unconfirmedSelection = undefined;
          publish({ selectedId: "default" });
        },
        settle(outcome: "accepted" | "rejected" | "unknown") {
          if (settled || disposed || generation !== visit) return;
          settled = true;
          submitting = false;
          if (outcome === "unknown") unconfirmedSelection = visit;
          if (outcome === "rejected")
            publish({
              state: before.state,
              active: before.active,
              selectedId: before.selectedId,
            });
          else
            publish({
              state:
                outcome === "unknown"
                  ? "unknown"
                  : mode && mode.id !== "default"
                  ? "running"
                  : before.state,
              selectedId:
                outcome === "accepted" ? "default" : before.selectedId,
            });
        },
      };
    },
    async exitAdvisor(nextId: string) {
      if (
        disposed ||
        submitting ||
        snapshot.switching ||
        !chatId ||
        snapshot.state !== "awaiting_user" ||
        snapshot.active?.id !== ADVISOR_LOOP_MODE_ID ||
        !snapshot.modes.some((mode) => mode.id === nextId) ||
        nextId === ADVISOR_LOOP_MODE_ID
      )
        return false;
      const scope = { agentId, chatId };
      const gate = dependencies.gate ?? conversationActivity;
      if (gate.getOperations(scope).some((operation) => operation !== "upload"))
        return false;
      const lease = gate.begin(scope, "settings");
      if (!lease) return false;
      invalidate();
      const visit = generation;
      publish({ switching: true, loading: false, error: undefined });
      try {
        await (
          dependencies.exit ??
          ((id) =>
            request<void>("/advisor-mode/session/exit", {
              method: "POST",
              headers: { "X-Agent-Id": agentId },
              body: JSON.stringify({ chat_id: id }),
            }))
        )(scope.chatId);
        if (disposed || visit !== generation) return false;
        unconfirmedSelection = undefined;
        publish({ state: "idle", active: undefined, selectedId: nextId });
        return true;
      } catch (error) {
        if (!disposed && visit === generation)
          publish({ state: "unknown", error });
        return false;
      } finally {
        lease.release();
        if (!disposed && visit === generation) publish({ switching: false });
      }
    },
    refresh,
    dispose() {
      disposed = true;
      invalidate();
      listeners.clear();
    },
  };
}
