import type { TFunction } from "i18next";
import type { HarnessApprovalPreset } from "@/api/modules/harness";
import { request } from "@/api/request";
import { chatApi } from "@/api/modules/chat";

// Shared modes are for switching only. Labels belong to the plugin's preset.
export function approvalText(
  t: TFunction,
  backend: string,
  preset: HarnessApprovalPreset,
) {
  const key = `harnessSettings.permissions.${backend}.${preset.id}`;
  return {
    name: t(`${key}.name`, { defaultValue: preset.name }),
    description: t(`${key}.description`, {
      defaultValue: preset.description ?? "",
    }),
  };
}

// Display only. Never use this result for authorization or save it as a preference.
export function previewApproval(
  agent: string,
  backend: string,
  chat?: string,
  projectDir?: string | null,
  model?: string | null,
) {
  return request<{ mode: string | null }>("/chats/harness/approval-preview", {
    method: "POST",
    headers: { "X-Agent-Id": agent },
    body: JSON.stringify({
      backend,
      chat_id: chat,
      ...(!chat && { project_dir: projectDir, model }),
    }),
  });
}

export interface HarnessPreferences {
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
  settings: Record<string, HarnessPreferences>;
}

interface SwitchExpectation {
  source: string;
  source_approval: string | null;
  target: string;
  target_approval: string | null;
}

export interface SwitchPreview {
  expected_switch: SwitchExpectation;
}

export function previewBackend(
  agent: string,
  chat: string | null | undefined,
  view: SessionBackendView,
  source: string,
  target: string,
) {
  return request<SwitchPreview>("/chats/harness/preview", {
    method: "POST",
    headers: { "X-Agent-Id": agent },
    body: JSON.stringify({
      source,
      target,
      ...(chat
        ? { chat_id: chat }
        : {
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
  const explicit = view.settings[backend]?.approval_preset;
  if (explicit)
    return presets.length && !presets.some((p) => p.id === explicit)
      ? "unavailable"
      : explicit;
  return agentDefault ?? presets.find((p) => p.is_default)?.id;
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
  // Older clients saved the preset against the Console session, not the
  // backend chat ID. The server only adopts an equal or tighter choice.
  if (chat && !draft && saved?.effective_harness && saved.effective_approval) {
    const backend = saved.effective_harness;
    const oldKey = `harness-approval-${backend}-${session}`;
    const preset = localStorage.getItem(oldKey);
    if (preset && saved.effective_approval !== "unavailable") {
      const result = saved.settings[backend]?.approval_preset
        ? saved
        : await saveBackend(agent, session, chat, saved, {
            backend_id: backend,
            settings: { approval_preset: preset },
            preferences_only: true,
            migrate_approval: true,
          }).catch((error) => {
            // A removed preset cannot be replaced by a more permissive default.
            if (error?.status === 422)
              return { ...saved, effective_approval: "unavailable" };
            throw error;
          });
      if (
        result.effective_approval === "unavailable" ||
        result.effective_approval === "inherited" ||
        result.effective_approval?.startsWith("custom:")
      )
        return { ...result, effective_approval: "unavailable" };
      if (localStorage.getItem(oldKey) === preset)
        localStorage.removeItem(oldKey);
      return result;
    }
  }
  if (!draft || !saved) return saved ?? draft ?? defaultBackendView;
  const confirmed =
    saved.backend_id === draft.backend_id &&
    Object.entries(draft.settings).every(([backend, prefs]) =>
      Object.entries(prefs).every(
        ([field, value]) =>
          saved.settings[backend]?.[field as keyof HarnessPreferences] ===
          value,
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

export async function saveBackend(
  agent: string,
  session: string,
  chat: string | null | undefined,
  current: SessionBackendView,
  update: SessionBackendUpdate,
) {
  const { backend_id: backend, settings: changes } = update;
  const settings = { ...current.settings };
  const changesApproval = !!changes && "approval_preset" in changes;
  if (backend && changes) {
    const merged = { ...settings[backend], ...changes };
    settings[backend] = Object.fromEntries(
      Object.entries(merged).filter(([, value]) => value != null),
    );
  }
  const next = {
    ...current,
    backend_id: update.preferences_only ? current.backend_id : backend,
    settings,
  };
  if (!chat) {
    if (update.expected_switch) {
      next.effective_approval = update.expected_switch.target_approval;
    } else if (changesApproval) {
      delete next.effective_approval;
    }
    sessionStorage.setItem(key(agent, session), JSON.stringify(next));
    return next;
  }
  const result = await request<SessionBackendView>(
    `/chats/${encodeURIComponent(chat)}/harness`,
    {
      method: "PUT",
      headers: { "X-Agent-Id": agent },
      body: JSON.stringify(update),
    },
  );
  if (update.migrate_approval) return result;
  if (backend && changesApproval)
    localStorage.removeItem(`harness-approval-${backend}-${session}`);
  sessionStorage.removeItem(key(agent, session));
  return result;
}
