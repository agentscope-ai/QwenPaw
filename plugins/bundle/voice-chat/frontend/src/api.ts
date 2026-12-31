import type { ChatPanelProps } from "@qwenpaw/plugin-sdk";

export type ChatSelection = NonNullable<ChatPanelProps["selection"]>;

async function request<T>(
  path: string,
  init?: RequestInit,
  onConflict?: () => void,
): Promise<T> {
  const response = await window.QwenPaw.host.fetch(path, init);
  if (response.status === 409) onConflict?.();
  if (!response.ok) throw new Error(`Voice Chat HTTP ${response.status}`);
  return response.json();
}

const json = { "Content-Type": "application/json" };

// A chat can stay open while its model is changed, on this page or in another
// tab. It then has to read the selection again.
const modelListeners = new Set<() => void>();
export const subscribeModel = (listener: () => void) => {
  modelListeners.add(listener);
  return () => void modelListeners.delete(listener);
};
export const refreshModel = () =>
  modelListeners.forEach((listener) => listener());

export interface VoiceModel {
  provider_id: string;
  provider_name: string;
  model: string;
  name: string;
}

export interface VoiceCapabilities {
  enabled: boolean;
  configured: boolean;
  provider_id?: string;
  provider_name?: string;
  model?: string;
  suggested_models?: Record<string, string>;
  models: VoiceModel[];
  gateway_aliases?: VoiceModel[];
}

export interface VoiceSession {
  session_id: string;
  token: string;
  input_rate: number;
}

export const voiceApi = {
  capabilities: (agentId?: string, harness?: string) =>
    request<VoiceCapabilities>(
      "/realtime-voice/capabilities" +
        (harness ? `?harness=${encodeURIComponent(harness)}` : ""),
      { headers: agentId ? { "X-Agent-Id": agentId } : {} },
    ),

  saveModel: async ({ provider_id, model }: VoiceModel) => {
    const response = await window.QwenPaw.host.fetch(
      "/plugins/voice-chat/config",
      {
        method: "PATCH",
        headers: json,
        body: JSON.stringify({ config: { provider_id, model } }),
      },
    );
    if (response.ok) refreshModel();
    return response;
  },

  /** The host refuses a model that is not, or no longer, the selected one. */
  createSession: (
    agentId: string,
    chatId: string,
    { provider_id, model }: VoiceCapabilities,
    selection?: ChatSelection,
  ) =>
    request<VoiceSession>(
      "/realtime-voice/sessions",
      {
        method: "POST",
        headers: { ...json, "X-Agent-Id": agentId },
        body: JSON.stringify({
          chat_id: chatId,
          provider_id,
          model,
          ...selection,
        }),
      },
      refreshModel,
    ),

  /** The token goes in the first frame, never in the URL. */
  openStream: ({ session_id }: VoiceSession) => {
    const url = new URL(
      window.QwenPaw.host.getApiUrl(
        `/realtime-voice/sessions/${session_id}/stream`,
      ),
      window.location.href,
    );
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    return new WebSocket(url);
  },
};
