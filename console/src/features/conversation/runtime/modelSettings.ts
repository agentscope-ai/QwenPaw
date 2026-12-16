import {
  loadSessionThinkingView,
  saveSessionModel,
  resetSessionModel,
  readPendingModel,
  type SessionModel,
} from "../../session-settings/sessionModel";
import {
  sessionThinkingApi,
  readPendingThinking,
  setPendingThinking,
} from "../../thinking/sessionThinkingApi";
import type { ThinkingPreference, ThinkingView } from "../../thinking/types";
import {
  conversationActivity,
  type createActivityGate,
} from "../../conversation-host/activityGate";

export class InvalidModelSettings extends Error {}

// Check the fields consumed by the picker and thinking controls before
// replacing a usable snapshot with an incomplete API response.
function validateView(view: ThinkingView) {
  const control = view?.control;
  if (
    (view?.model !== null && typeof view?.model !== "string") ||
    [view.provider_id, view.model_name, view.model_key].some(
      (value) => value != null && typeof value !== "string",
    ) ||
    !control ||
    !["effort", "budget", "unknown", "unsupported"].includes(control.kind) ||
    !Array.isArray(control.efforts) ||
    control.efforts.some((level) => typeof level !== "string") ||
    typeof control.supports_off !== "boolean" ||
    (control.kind === "effort" && !control.efforts.length) ||
    (control.kind === "budget" &&
      (!Number.isInteger(control.budget_min) ||
        !Number.isInteger(control.budget_max) ||
        (control.budget_min ?? 0) < 1 ||
        (control.budget_min ?? 0) > (control.budget_max ?? 0))) ||
    [view.value, view.effective].some(
      (preference) =>
        typeof preference?.level !== "string" ||
        (preference.budget_tokens != null &&
          !Number.isInteger(preference.budget_tokens)),
    )
  )
    throw new InvalidModelSettings();
}

export interface ModelSettingsScope {
  agentId: string;
  settingsId: string;
  chatId?: string;
}
export function createModelSettings(
  scope: ModelSettingsScope,
  dependencies: {
    load?: typeof loadSessionThinkingView;
    saveModel?: typeof saveSessionModel;
    resetModel?: typeof resetSessionModel;
    saveThinking?: typeof sessionThinkingApi.set;
    gate?: ReturnType<typeof createActivityGate>;
  } = {},
) {
  const target = Object.freeze({ ...scope });
  const session = { sessionId: target.settingsId, chatId: target.chatId };
  const gate = dependencies.gate ?? conversationActivity;
  const operationScope = {
    agentId: target.agentId,
    chatId: target.chatId ?? "",
  };
  const settingsPending = () =>
    gate.getOperations(operationScope).includes("settings");
  let cancelWait: (() => void) | undefined;
  const load = dependencies.load ?? loadSessionThinkingView;
  let snapshot: {
    loading: boolean;
    saving: boolean;
    view?: ThinkingView;
    error?: unknown;
  } = { loading: false, saving: false };
  let disposed = false;
  let version = 0;
  const listeners = new Set<() => void>();
  const publish = (patch: Partial<typeof snapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listener) => listener());
  };
  const read = async () => {
    const view = await load(target.agentId, session);
    validateView(view);
    return !target.chatId || readPendingModel(target.agentId, target.settingsId)
      ? {
          ...view,
          value:
            readPendingThinking(
              target.agentId,
              target.settingsId,
              view.model_key,
            ) ?? view.value,
        }
      : view;
  };
  async function refresh() {
    if (disposed || snapshot.saving) return;
    const ownVersion = ++version;
    // A departed owner retains its settings lease until the write settles.
    // Keep both built-in and plugin launchers busy through the confirming read.
    publish({ loading: true, saving: settingsPending(), error: undefined });
    if (ownVersion !== version) return;
    try {
      while (settingsPending()) {
        await new Promise<void>((resolve) => {
          const finish = () => {
            unsubscribe();
            cancelWait = undefined;
            resolve();
          };
          const unsubscribe = gate.subscribe(() => {
            if (!settingsPending()) finish();
          });
          cancelWait = finish;
        });
        if (ownVersion !== version) return;
      }
      const view = await read();
      if (ownVersion === version) publish({ view });
    } catch (error) {
      if (ownVersion === version) publish({ error });
    } finally {
      if (ownVersion === version) publish({ loading: false, saving: false });
    }
  }
  async function write(action: () => Promise<unknown>) {
    if (disposed || snapshot.saving) return false;
    if (
      gate
        .getOperations(operationScope)
        .some((operation) => operation !== "upload")
    )
      return false;
    const lease = gate.begin(operationScope, "settings");
    if (!lease) return false;
    try {
      // Gate and store subscribers can retire this page synchronously.
      if (disposed) return false;
      ++version;
      publish({ saving: true, loading: false, error: undefined });
      if (disposed) return false;
      await action();
      if (!disposed) publish({ view: await read() });
      return true;
    } catch (error) {
      publish({ error });
      return false;
    } finally {
      lease.release();
      publish({ saving: false });
    }
  }
  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh,
    selectModel(model: SessionModel) {
      const selected = { ...model };
      return write(() =>
        (dependencies.saveModel ?? saveSessionModel)(
          target.agentId,
          session,
          selected,
        ),
      );
    },
    saveThinking(preference: ThinkingPreference) {
      const view = snapshot.view;
      if (!view || snapshot.loading || snapshot.error)
        return Promise.resolve(false);
      const value = { ...preference };
      return write(async () => {
        if (!target.chatId) {
          setPendingThinking(
            target.agentId,
            target.settingsId,
            value,
            view.model_key,
          );
          return;
        }
        await (dependencies.saveThinking ?? sessionThinkingApi.set)(
          target.agentId,
          target.chatId,
          value,
          view.model_key,
        );
        setPendingThinking(
          target.agentId,
          target.settingsId,
          null,
          view.model_key,
        );
      });
    },
    reset: () =>
      write(() =>
        (dependencies.resetModel ?? resetSessionModel)(target.agentId, session),
      ),
    dispose() {
      disposed = true;
      cancelWait?.();
      ++version;
      listeners.clear();
    },
  };
}
