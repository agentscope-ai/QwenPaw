async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await window.QwenPaw.host.fetch(path, init);
  if (!response.ok) throw new Error(`Voice Chat HTTP ${response.status}`);
  return response.json();
}

const json = { "Content-Type": "application/json" };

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
  models: VoiceModel[];
}

export interface VoiceSession {
  session_id: string;
  token: string;
  input_rate: number;
}

export const voiceApi = {
  capabilities: (agentId?: string) =>
    request<VoiceCapabilities>("/realtime-voice/capabilities", {
      headers: agentId ? { "X-Agent-Id": agentId } : {},
    }),

  saveModel: ({ provider_id, model }: VoiceModel) =>
    window.QwenPaw.host.fetch("/plugins/voice-chat/config", {
      method: "PUT",
      headers: json,
      body: JSON.stringify({ config: { provider_id, model } }),
    }),

  createSession: (
    agentId: string,
    chatId: string,
    { provider_id, model }: VoiceCapabilities,
  ) =>
    request<VoiceSession>("/realtime-voice/sessions", {
      method: "POST",
      headers: { ...json, "X-Agent-Id": agentId },
      body: JSON.stringify({ chat_id: chatId, provider_id, model }),
    }),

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
