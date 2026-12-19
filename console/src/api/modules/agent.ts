import { request } from "../request";
import { getApiUrl } from "../config";
import { buildAuthHeaders } from "../authHeaders";
import type { DependencyUpgradeOperation } from "./plugin";
import type {
  AgentRequest,
  AgentsRunningConfig,
  EmbeddingModelConfig,
  RerankerConfig,
} from "../types";

export interface EmbeddingTestResponse {
  success: boolean;
  configured_dimensions: number;
  actual_dimensions: number | null;
  latency_ms: number;
  message: string;
}

export interface RerankerCaseResponse {
  query: string;
  scores: number[] | null;
  correct: boolean | null;
}

export interface RerankerHistoryRecord {
  ts: number;
  latency_ms: number;
  precision: number | null;
  correct_count: number;
  total: number;
}

export interface RerankerSavedConfigSnapshot {
  base_url: string;
  model_name: string;
  timeout: number;
}

export interface RerankerHistoryResponse {
  fingerprint: string;
  history: RerankerHistoryRecord[];
  saved_config?: RerankerSavedConfigSnapshot | null;
  history_error?: string | null;
}

export interface RerankerTestResponse {
  success: boolean;
  latency_ms: number;
  message: string;
  total: number;
  correct_count: number;
  incomplete_count?: number;
  precision: number | null;
  cases: RerankerCaseResponse[] | null;
  fingerprint?: string;
  history: RerankerHistoryRecord[] | null;
  history_error?: string | null;
}

export interface MemoryBackendDescriptor {
  id: string;
  label: string;
  source: string;
  available: boolean;
  metadata?: Record<string, unknown>;
}

export interface LocalWhisperStatus {
  available: boolean;
  ffmpeg_installed: boolean;
  whisper_installed: boolean;
  plugin_installed: boolean;
  plugin_enabled: boolean;
  plugin_status: "missing" | "inactive" | "registered" | "active" | "failed";
  state:
    | "missing"
    | "disabled"
    | "installing"
    | "needs_confirmation"
    | "ready"
    | "inactive"
    | "missing_dependencies"
    | "failed";
  error?: string;
  dependency_upgrade?: DependencyUpgradeOperation;
}

export type TranscriptionErrorCode =
  | "TRANSCRIPTION_DISABLED"
  | "TRANSCRIPTION_UNAVAILABLE"
  | "FILE_TOO_LARGE"
  | "UNSUPPORTED_FILE_TYPE";

export class TranscriptionError extends Error {
  status: number;
  code?: TranscriptionErrorCode;
  constructor(status: number, msg: string, code?: TranscriptionErrorCode) {
    super(`Transcription failed: ${status} ${msg}`);
    this.name = "TranscriptionError";
    this.status = status;
    this.code = code;
  }
}

// Agent API
export const agentApi = {
  agentRoot: () => request<unknown>("/agent/"),

  healthCheck: () => request<unknown>("/agent/health"),

  agentApi: (body: AgentRequest) =>
    request<unknown>("/console/chat", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getProcessStatus: () => request<unknown>("/agent/admin/status"),

  shutdownSimple: () =>
    request<void>("/agent/shutdown", {
      method: "POST",
    }),

  shutdown: () =>
    request<void>("/agent/admin/shutdown", {
      method: "POST",
    }),

  getAgentRunningConfig: () =>
    request<AgentsRunningConfig>("/workspace/running-config"),

  listMemoryBackends: () =>
    request<MemoryBackendDescriptor[]>("/agents/memory/backends"),

  updateAgentRunningConfig: (config: AgentsRunningConfig, agentId?: string) =>
    request<AgentsRunningConfig>("/workspace/running-config", {
      method: "PUT",
      body: JSON.stringify(config),
      ...(agentId ? { headers: { "X-Agent-Id": agentId } } : {}),
      timeout: 10 * 60 * 1000,
    }),

  testEmbedding: (config: EmbeddingModelConfig) =>
    request<EmbeddingTestResponse>("/workspace/embedding/test", {
      method: "POST",
      body: JSON.stringify(config),
      timeout: Math.max(30, (config.health_check_timeout ?? 15) * 2 + 5) * 1000,
    }),

  testReranker: (config: RerankerConfig) =>
    request<RerankerTestResponse>("/workspace/reranker/test", {
      method: "POST",
      body: JSON.stringify(config),
      // Mirrors reme_reranker.py::reranker_suite_deadline_seconds: five
      // sequential requests at the per-request timeout plus a fixed 10s
      // overhead for DNS validation and connection setup. A 5s client margin
      // covers transport/parse time so the browser never aborts first.
      timeout: (5 * (config.timeout ?? 10) + 10 + 5) * 1000,
    }),

  getRerankerHistory: () =>
    request<RerankerHistoryResponse>("/workspace/reranker/history", {
      timeout: 15_000,
    }),

  getAgentLanguage: () => request<{ language: string }>("/workspace/language"),

  updateAgentLanguage: (language: string) =>
    request<{ language: string; copied_files: string[] }>(
      "/workspace/language",
      {
        method: "PUT",
        body: JSON.stringify({ language }),
      },
    ),

  getAudioMode: () => request<{ audio_mode: string }>("/workspace/audio-mode"),

  updateAudioMode: (audio_mode: string) =>
    request<{ audio_mode: string }>("/workspace/audio-mode", {
      method: "PUT",
      body: JSON.stringify({ audio_mode }),
    }),

  getTranscriptionProviders: () =>
    request<{
      providers: { id: string; name: string; available: boolean }[];
      configured_provider_id: string;
    }>("/workspace/transcription-providers"),

  updateTranscriptionProvider: (provider_id: string) =>
    request<{ provider_id: string }>("/workspace/transcription-provider", {
      method: "PUT",
      body: JSON.stringify({ provider_id }),
    }),

  getTranscriptionProviderType: () =>
    request<{ transcription_provider_type: string }>(
      "/workspace/transcription-provider-type",
    ),

  updateTranscriptionProviderType: (transcription_provider_type: string) =>
    request<{ transcription_provider_type: string }>(
      "/workspace/transcription-provider-type",
      {
        method: "PUT",
        body: JSON.stringify({ transcription_provider_type }),
      },
    ),

  getTranscriptionModel: () =>
    request<{ transcription_model: string }>("/workspace/transcription-model"),

  updateTranscriptionModel: (transcription_model: string) =>
    request<{ transcription_model: string }>("/workspace/transcription-model", {
      method: "PUT",
      body: JSON.stringify({ transcription_model }),
    }),

  getLocalWhisperStatus: () =>
    request<LocalWhisperStatus>("/workspace/local-whisper-status"),

  installLocalWhisper: () =>
    request<LocalWhisperStatus>("/workspace/local-whisper-install", {
      method: "POST",
    }),

  enableLocalWhisper: () =>
    request("/plugins/local-whisper/enabled", {
      method: "POST",
      body: JSON.stringify({ enabled: true }),
    }),

  transcribeAudio: async (file: File | Blob): Promise<{ text: string }> => {
    const formData = new FormData();
    formData.append("file", file);
    const response = await fetch(getApiUrl("/workspace/transcribe"), {
      method: "POST",
      headers: buildAuthHeaders(),
      body: formData,
    });
    if (!response.ok) {
      let msg = response.statusText;
      let code: TranscriptionErrorCode | undefined;
      try {
        const body = await response.json();
        if (typeof body?.detail === "object" && body.detail !== null) {
          code = body.detail.code;
          msg = body.detail.message || msg;
        } else if (typeof body?.detail === "string") {
          msg = body.detail;
        }
      } catch {
        // response body not JSON, use status text
      }
      throw new TranscriptionError(response.status, msg, code);
    }
    return response.json();
  },
};
