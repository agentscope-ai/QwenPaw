import type { TFunction } from "i18next";
import type { HarnessApprovalPreset } from "@/api/modules/harness";
import { request } from "@/api/request";
import { chatApi } from "@/api/modules/chat";

// "ask" is a plugin-local ID. The declared mode distinguishes asking
// before every change from asking only for elevated access.
export function approvalText(t: TFunction, preset: HarnessApprovalPreset) {
  if (!preset.mode) return preset;
  const key = `harnessSettings.permissions.${preset.mode}`;
  return {
    name: t(`${key}.name`, { defaultValue: preset.name }),
    description: t(`${key}.description`, {
      defaultValue: preset.description ?? "",
    }),
  };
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
  approval_mode?: string | null;
  delivery_notice?: "unknown" | "not_sent" | null;
  needs_handoff?: boolean;
  settings: Record<string, HarnessPreferences>;
}

interface SwitchExpectation {
  source: string;
  source_approval: string | null;
  chat_mode: string | null;
  target: string;
  target_approval: string | null;
}

interface SwitchPreview {
  expected_switch: SwitchExpectation;
  reset: boolean;
  requires_confirmation: boolean;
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
            chat_mode: view.approval_mode,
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
  if (explicit) return explicit;
  // Never infer a different plugin's permissions from a local draft.
  if (view.approval_mode) return "unavailable";
  return agentDefault ?? presets.find((p) => p.is_default)?.id;
}

export type SessionBackendUpdate =
  | {
      backend_id: string | null;
      settings?: HarnessPreferences;
      preferences_only?: false;
      expected_switch?: SwitchExpectation;
    }
  | {
      backend_id: string;
      settings: HarnessPreferences;
      preferences_only: true;
      approvalMode?: string | null;
    };

export const defaultBackendView: SessionBackendView = {
  backend_id: null,
  settings: {},
};
const key = (agent: string, session: string) =>
  JSON.stringify(["qwenpaw-session-backend", agent, session]);

export function startBackendDraft(agent: string, backend?: string) {
  if (backend) {
    sessionStorage.setItem(
      key(agent, "new"),
      JSON.stringify({ backend_id: backend, settings: {} }),
    );
  } else {
    sessionStorage.removeItem(key(agent, "new"));
  }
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
  agentDefault = "qwenpaw",
) {
  const draft = pendingBackend(agent, session);
  const saved = chat ? await chatApi.getChatHarness(chat, agent) : null;
  if (draft && saved && saved.backend_id === draft.backend_id) {
    const confirmed = Object.entries(draft.settings).every(([backend, prefs]) =>
      Object.entries(prefs).every(
        ([field, value]) =>
          saved.settings[backend]?.[field as keyof HarnessPreferences] ===
          value,
      ),
    );
    if (confirmed) {
      sessionStorage.removeItem(key(agent, session));
      return saved;
    }
  }
  // The first request can allocate the chat just before its selection is persisted.
  if (!draft || saved?.backend_id) return saved ?? defaultBackendView;
  const active = draft.backend_id ?? agentDefault;
  if (draft.approval_mode && !draft.settings[active]?.approval_preset) {
    // Ask the host to map the previous Harness's restriction. The target
    // preview can include a reset that the user has not approved.
    const plan = await previewBackend(agent, null, draft, active, active);
    return {
      ...draft,
      effective_approval: plan.expected_switch.source_approval,
    };
  }
  return draft;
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
  if (changes && "approval_preset" in changes) {
    for (const [id, values] of Object.entries(settings)) {
      settings[id] = { ...values };
      delete settings[id].approval_preset;
    }
  }
  if (backend && changes) {
    const merged = { ...settings[backend], ...changes };
    settings[backend] = Object.fromEntries(
      Object.entries(merged).filter(([, value]) => value != null),
    );
  }
  const next = {
    ...current,
    ...(changes && "approval_preset" in changes
      ? {
          approval_mode:
            (update.preferences_only && update.approvalMode) || null,
        }
      : {}),
    backend_id: update.preferences_only ? current.backend_id : backend,
    settings,
  };
  if (!chat) {
    if (!update.preferences_only && update.expected_switch) {
      next.effective_approval = update.expected_switch.target_approval;
    } else if (changes && "approval_preset" in changes) {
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
      body: JSON.stringify({
        backend_id: backend,
        settings: changes,
        preferences_only: update.preferences_only,
        expected_switch: !update.preferences_only
          ? update.expected_switch
          : undefined,
      }),
    },
  );
  sessionStorage.removeItem(key(agent, session));
  return result;
}
