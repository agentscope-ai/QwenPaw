import type { HarnessApprovalPreset } from "@/api/modules/harness";
import { request } from "@/api/request";
import { chatApi } from "@/api/modules/chat";
import { getQueueKey } from "@/stores/messageQueueStore";
import type { HarnessBackendDescriptor } from "@/plugins/harnesses";
import type { ToolExecutionLevel } from "@/utils/approval";

interface SessionMode {
  mode?: string | null;
  id: string;
  name: string;
}

export interface HarnessPreferences {
  session_mode?: SessionMode;
  model?: string | null;
  reasoning_effort?: string | null;
  approval_preset?: string | null;
}

export interface SessionBackendView {
  backend_id: string | null;
  effective_harness?: string;
  effective_approval?: string | null;
  delivery_notice?: "unknown" | "not_sent" | null;
  needs_handoff?: boolean;
  /** Asked for with a draft: whether a first choice can still start the chat. */
  accepts_draft?: boolean;
  /** False for a chat of another channel, which saves none of these. */
  session_controls?: boolean;
  settings: Record<string, HarnessPreferences>;
}

interface SwitchExpectation {
  source: string;
  source_approval: string | null;
  target: string;
  target_approval: string | null;
}

export interface SwitchPreview {
  session_modes?: (SessionMode & {
    description: string;
    is_default: boolean;
  })[];
  expected_switch: SwitchExpectation;
}

/** A preview as the picker showed it. The level of the built-in agent may
 * come from this browser, which the server does not know. */
export type HarnessChoice = SwitchPreview & {
  sessionMode?: SessionMode;
  nativeLevel?: ToolExecutionLevel;
};

export function previewBackend(
  agent: string,
  chat: string | null | undefined,
  view: SessionBackendView,
  source: string,
  target: string,
  discoverModes = false,
) {
  const modes = Object.entries(view.settings).flatMap(([id, prefs]) =>
    prefs.session_mode ? [[id, prefs.session_mode]] : [],
  );
  return request<SwitchPreview>("/chats/harness/preview", {
    method: "POST",
    headers: { "X-Agent-Id": agent },
    body: JSON.stringify({
      source,
      target,
      ...(discoverModes && { discover_modes: true }),
      ...(chat
        ? { chat_id: chat }
        : {
            ...(modes.length && { draft_modes: Object.fromEntries(modes) }),
            draft_presets: Object.fromEntries(
              Object.entries(view.settings).flatMap(([name, prefs]) =>
                prefs.approval_preset ? [[name, prefs.approval_preset]] : [],
              ),
            ),
          }),
    }),
  });
}

export function displayedApproval(
  view: SessionBackendView,
  backend: string,
  presets: HarnessApprovalPreset[],
  agentDefault?: string,
) {
  if (view.effective_approval !== undefined)
    return view.effective_approval ?? undefined;
  const mode = view.settings[backend]?.session_mode;
  if (mode) return mode.id;
  const explicit = view.settings[backend]?.approval_preset;
  if (explicit)
    return presets.length && !presets.some((p) => p.id === explicit)
      ? "unavailable"
      : explicit;
  return agentDefault ?? presets.find((p) => p.is_default)?.id;
}

/** The permission that a preview should name for the Harness this page shows.
 * A view from the server has it. A draft works it out as the server does: a
 * Harness that is not available keeps no permission, and one without handoff
 * cannot apply a permission that was saved for it. */
export function shownSourceApproval(
  view: SessionBackendView,
  source: string,
  displayed: string | undefined,
  catalog: HarnessBackendDescriptor[],
): string | null {
  const shown = displayed ?? null;
  // The built-in agent is always there, and needs no handoff.
  if (view.effective_approval !== undefined || source === "qwenpaw")
    return shown;
  // Nothing is known of any Harness before the catalog is read.
  if (!catalog.length) return shown;
  const row = catalog.find(({ id }) => id === source);
  if (row?.status !== "available") return null;
  if (row.capabilities.session_handoff) return shown;
  return view.settings[source]?.approval_preset ? "unavailable" : null;
}

/** Whether the preview still says what the page shows. The server compares it
 * only with the chat as it is when the switch is saved, and cannot know that
 * the user was shown something else before the preview was read. */
export function matchesShown(
  choice: HarnessChoice,
  shown: Omit<SwitchExpectation, "target_approval">,
  nativeLevel: (preset: string | null) => ToolExecutionLevel,
) {
  const { expected_switch: expected, nativeLevel: level } = choice;
  if (!expected) return false;
  return (
    expected.source === shown.source &&
    expected.source_approval === shown.source_approval &&
    expected.target === shown.target &&
    (!level || level === nativeLevel(expected.target_approval))
  );
}

export interface SessionBackendUpdate {
  backend_id: string | null;
  settings?: HarnessPreferences;
  /** Save settings for backend_id without selecting it for this chat. */
  preferences_only?: true;
  expected_switch?: SwitchExpectation;
  migrate_approval?: true;
}

export const defaultBackendView: SessionBackendView = {
  backend_id: null,
  settings: {},
};
const key = (agent: string, session: string) =>
  JSON.stringify(["qwenpaw-session-backend", agent, session]);

// The views that are this browser's draft, as opposed to a server's answer.
const drafts = new WeakSet<SessionBackendView>();

/** The view is the draft of this browser. Shown for a chat, it means that
 * the chat's first message has not saved it yet. */
export const isBackendDraft = (view: SessionBackendView) => drafts.has(view);

export function startBackendDraft(agent: string) {
  sessionStorage.removeItem(key(agent, "new"));
}

export function pendingBackend(
  agent: string,
  session: string,
): SessionBackendView | null {
  const raw = sessionStorage.getItem(key(agent, session));
  if (!raw) return null;
  try {
    const draft = JSON.parse(raw);
    if (
      draft &&
      (typeof draft.backend_id === "string" || draft.backend_id === null) &&
      draft.settings &&
      typeof draft.settings === "object" &&
      !Array.isArray(draft.settings)
    ) {
      // A cached result belongs to the previous Harness and Agent defaults.
      delete draft.effective_approval;
      drafts.add(draft);
      return draft;
    }
  } catch {
    // An interrupted or older draft can be discarded without changing the chat.
  }
  sessionStorage.removeItem(key(agent, session));
  return null;
}

export function migratePendingBackend(agent: string, from: string, to: string) {
  if (from === to) return;
  const value = sessionStorage.getItem(key(agent, from));
  if (value) {
    sessionStorage.setItem(key(agent, to), value);
    sessionStorage.removeItem(key(agent, from));
  }
}

export function withPendingBackend(
  body: Record<string, unknown>,
  agent: string,
  session: string,
) {
  const view = pendingBackend(agent, session);
  if (!view) return body;
  const context = (body.request_context ?? {}) as Record<string, unknown>;
  const target = view.backend_id ?? context.expected_session_backend;
  const settings =
    typeof target === "string" ? view.settings[target] : undefined;
  const draftSettings = Object.fromEntries(
    Object.entries(view.settings).filter(
      ([id, prefs]) => id !== target && Object.keys(prefs).length > 0,
    ),
  );
  const hasActivePreferences = Object.keys(settings ?? {}).length > 0;
  const hasOtherPreferences = Object.keys(draftSettings).length > 0;
  if (!view.backend_id && !hasActivePreferences && !hasOtherPreferences)
    return body;
  return {
    ...body,
    request_context: {
      ...context,
      session_backend: {
        backend_id: view.backend_id ?? (hasActivePreferences ? target : null),
        settings,
        ...(!view.backend_id &&
          hasActivePreferences && { preferences_only: true }),
        ...(hasOtherPreferences && { draft_settings: draftSettings }),
      },
    },
  };
}

// Older clients kept the permission in this browser, under the chat's ID or
// under the Agent's draft.
const legacyApprovalKey = (backend: string, agent: string, session: string) =>
  `harness-approval-${backend}-${getQueueKey(agent, session)}`;

/** Forget the older choice, unless another tab has replaced it since. */
function dropLegacyApproval(oldKey: string, preset: string | null) {
  if (preset && localStorage.getItem(oldKey) === preset)
    localStorage.removeItem(oldKey);
}

/** Send one change to a chat that exists. This browser's storage is left as
 * it is. */
const putBackend = (
  agent: string,
  chat: string,
  update: SessionBackendUpdate,
) =>
  request<SessionBackendView>(`/chats/${encodeURIComponent(chat)}/harness`, {
    method: "PUT",
    headers: { "X-Agent-Id": agent },
    body: JSON.stringify(update),
  });

/** Offer the older choice to the server, which adopts an equal or tighter one
 * only. The choice is dropped once the chat has saved the same permission. In
 * every other case it stays until the user chooses: see needsApprovalChoice. */
async function adoptLegacyApproval(
  agent: string,
  session: string,
  chat: string,
  view: SessionBackendView,
): Promise<SessionBackendView> {
  const backend = view.effective_harness;
  // Only a Harness whose permission the chat keeps reports one.
  if (!backend || !view.effective_approval) return view;
  const oldKey = legacyApprovalKey(backend, agent, session);
  const preset = localStorage.getItem(oldKey);
  if (!preset) return view;
  const result = view.settings[backend]?.approval_preset
    ? view
    : await putBackend(agent, chat, {
        backend_id: backend,
        settings: { approval_preset: preset },
        preferences_only: true,
        migrate_approval: true,
      }).catch(() => view);
  if (result.settings[backend]?.approval_preset === preset)
    dropLegacyApproval(oldKey, preset);
  return result;
}

/** This browser has an older choice for the chat or draft that is not the
 * permission saved for it. Nothing is sent until the user chooses one. */
export function needsApprovalChoice(
  view: SessionBackendView,
  agent: string,
  session: string,
  backend: string,
) {
  const preset = localStorage.getItem(
    legacyApprovalKey(backend, agent, session),
  );
  return !!preset && view.settings[backend]?.approval_preset !== preset;
}

export async function loadBackend(
  agent: string,
  session: string,
  chat?: string | null,
) {
  const draft = pendingBackend(agent, session);
  const stored = sessionStorage.getItem(key(agent, session));
  const saved = chat
    ? await chatApi.getChatHarness(chat, agent, !!draft)
    : null;
  if (chat && !draft && saved)
    return adoptLegacyApproval(agent, session, chat, saved);
  if (!draft || !saved) return saved ?? draft ?? defaultBackendView;
  const confirmed =
    saved.backend_id === draft.backend_id &&
    Object.entries(draft.settings).every(([backend, prefs]) =>
      Object.entries(prefs).every(([field, value]) =>
        field === "session_mode"
          ? saved.settings[backend]?.session_mode?.id === prefs.session_mode?.id
          : // The server keeps no null: a cleared level is absent from its view.
            (saved.settings[backend]?.[field as keyof HarnessPreferences] ??
              null) === value,
      ),
    );
  // The first request can allocate the chat just before its selection is
  // persisted. A chat that started some other way keeps what it has.
  if (!confirmed && saved.accepts_draft) return draft;
  // A draft stored while the server was asked is newer than its answer.
  if (sessionStorage.getItem(key(agent, session)) === stored)
    sessionStorage.removeItem(key(agent, session));
  return saved;
}

/** The older permission that a change replaces, as it is by now. */
function replacedApproval(
  agent: string,
  session: string,
  { backend_id: backend, settings }: SessionBackendUpdate,
) {
  if (!backend || !settings || !("approval_preset" in settings)) return;
  const oldKey = legacyApprovalKey(backend, agent, session);
  return [oldKey, localStorage.getItem(oldKey)] as const;
}

/** Change the draft of a chat that does not exist yet. */
function saveDraft(
  agent: string,
  session: string,
  current: SessionBackendView,
  update: SessionBackendUpdate,
): SessionBackendView {
  const { backend_id: backend, settings: changes } = update;
  const settings = { ...current.settings };
  if (backend && changes) {
    const merged = { ...settings[backend], ...changes };
    // A level cleared next to a model stays as null: left out of the first
    // message, it would be filled with the Agent's level.
    settings[backend] = Object.fromEntries(
      Object.entries(merged).filter(
        ([field, value]) =>
          value != null ||
          (value === null &&
            field === "reasoning_effort" &&
            merged.model != null),
      ),
    );
  }
  const next = {
    ...current,
    backend_id: update.preferences_only ? current.backend_id : backend,
    settings,
  };
  if (changes?.session_mode) {
    next.effective_approval = changes.session_mode.id;
  } else if (update.expected_switch) {
    next.effective_approval = update.expected_switch.target_approval;
  } else if (changes && "approval_preset" in changes) {
    delete next.effective_approval;
  }
  const replaced = replacedApproval(agent, session, update);
  // The older choice goes only once the draft that replaces it is stored.
  sessionStorage.setItem(key(agent, session), JSON.stringify(next));
  if (replaced) dropLegacyApproval(...replaced);
  drafts.add(next);
  return next;
}

export async function saveBackend(
  agent: string,
  session: string,
  chat: string | null | undefined,
  current: SessionBackendView,
  update: SessionBackendUpdate,
): Promise<SessionBackendView> {
  if (!chat) return saveDraft(agent, session, current, update);
  // Only the caller of a migration can confirm that the offer was accepted.
  if (update.migrate_approval) return putBackend(agent, chat, update);
  // Read before the request: one stored meanwhile was not replaced by it.
  const replaced = replacedApproval(agent, session, update);
  const result = await putBackend(agent, chat, update);
  if (replaced) dropLegacyApproval(...replaced);
  sessionStorage.removeItem(key(agent, session));
  // The Harness switched to may have an older choice that was never offered.
  return update.expected_switch
    ? adoptLegacyApproval(agent, session, chat, result)
    : result;
}
