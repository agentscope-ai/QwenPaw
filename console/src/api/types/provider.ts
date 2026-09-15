import type { ThinkingControlSpec } from "@/features/thinking/types";
export type ModelType = "chat" | "decision";
export type ModelAvailabilityStatus =
  | "available"
  | "permission_denied"
  | "model_not_found"
  | "incompatible_api"
  | "rate_limited"
  | "transient_error"
  | "unverified";

export interface ModelInfo {
  model_type?: ModelType;
  thinking_control?: ThinkingControlSpec | null;
  released_at?: string | null;
  config_overrides?: string[];
  supports_audio?: boolean | null;
  supports_tool_calling?: boolean | null;
  recommendation_reason?: string;
  ranking_id?: string | null;
  ranking?: {
    metric: string;
    version: string;
    score: number;
    estimated: boolean;
    source: string;
  } | null;
  id: string;
  name: string;
  supports_multimodal: boolean | null;
  supports_image: boolean | null;
  supports_video: boolean | null;
  probe_source?: string | null;
  is_free?: boolean;
  is_recommended?: boolean;
  source?: "builtin" | "discovered" | "user";
  discovery_origin?: "api" | "catalog" | "both" | null;
  availability_status?: ModelAvailabilityStatus;
  max_output_length?: number | null;
  max_output_length_source?:
    | "api"
    | "catalog"
    | "adapter"
    | "user"
    | "template"
    | "unknown";
  max_output_length_updated_at?: string | null;
  template_id?: string | null;
  input_token_limit?: number | null;
  billing?: "free" | "paid" | "unknown";
  pricing?: Record<string, string>;
  capability_provenance?: Record<string, Record<string, unknown>>;
  auto_enabled?: boolean;
  requires_paid_confirmation?: boolean;
  remote_missing?: boolean;
  max_input_length: number;
  effective_max_input_length?: number | null;
  automatic_max_input_length?: number | null;
  context_length_source?: string | null;
  max_input_length_configured?: boolean;
  max_input_length_auto_detected?: number | null;
  generate_kwargs: Record<string, unknown>;
  relay_reasoning: boolean;
  thinking_enabled: boolean | null;
  thinking_budget: number | null;
  reasoning_effort: string | null;
  /** Per-model override: 'budget' or 'effort'. Falls back to provider-level. */
  thinking_param_style?: "budget" | "effort" | null;
  /** Per-model override for reasoning_effort options. */
  reasoning_effort_options?: string[] | null;
  /** Per-model override for thinking_budget [min, max] range. */
  thinking_budget_range?: [number, number] | null;
  /** Backend-derived support for agent-level thinking overrides. */
  supports_agent_thinking?: boolean | null;
}

export interface ProviderInfo {
  model_count?: number | null;
  enabled?: boolean;
  seen_model_ids?: string[];
  id: string;
  name: string;
  api_key_prefix: string;
  chat_model: string;
  /** Built-in models (for built-in providers) or all models (for custom). */
  models: ModelInfo[];
  /** User-added models (deletable). Only populated for built-in providers. */
  extra_models: ModelInfo[];
  /** Last successful model catalog fetched from the provider API. */
  discovered_models?: ModelInfo[];
  models_last_synced_at?: string | null;
  models_last_sync_error?: string | null;
  models_syncing?: boolean;
  hidden_model_ids?: string[];
  /** User-configurable realtime voice models for this Provider. */
  realtime_models: RealtimeVoiceModelConfig[];
  /** Optional runtime capability; absent when realtime voice is unsupported. */
  realtime_voice?: RealtimeVoiceCapability | null;
  is_custom: boolean;
  is_local: boolean;
  /** Whether this provider supports fetching available models from the provider's API. */
  support_model_discovery: boolean;
  discovery_support_reason?: string;
  /** Whether this provider supports checking connection to the API without model configuration. */
  support_connection_check: boolean;
  /** True when the base_url should be frozen (not editable). */
  freeze_url: boolean;
  /** True when an API key is required for this provider. */
  require_api_key: boolean;
  api_key: string;
  base_url: string;
  generate_kwargs: Record<string, unknown>;
  /** Custom HTTP headers sent with every request to this provider. */
  custom_headers?: Record<string, string>;
  /** Authentication mode: 'api_key' (x-api-key) or 'auth_token' (Authorization: Bearer). */
  auth_mode?: "api_key" | "auth_token";
  /** Whether this provider supports OAuth login. */
  supports_oauth?: boolean;
  /** Whether OAuth is currently connected. */
  oauth_connected?: boolean;
  /** Whether this provider offers a free tier. */
  is_free_tier?: boolean;
  /** Group key for same-brand providers (e.g. "aliyun"). */
  provider_group?: string;
  /** Display name for the provider group (e.g. "Aliyun"). */
  provider_group_name?: string;
  /** Variant within a group (e.g. "coding_plan_cn"). */
  provider_variant?: string;
  /** Which thinking-parameter UI to show: 'budget' or 'effort'. null = not supported. */
  thinking_param_style?: "budget" | "effort" | null;
  /** Valid reasoning_effort values for this provider. */
  reasoning_effort_options?: string[];
  /** [min, max] range for thinking_budget Slider. */
  thinking_budget_range?: [number, number];
  /** Provider-specific metadata (e.g. base_url_options for region selection). */
  meta?: Record<string, unknown>;
  /** Accepted API key prefixes. When present, validation accepts any prefix in this list. */
  api_key_prefixes?: string[];
}

/** Predefined base URL option exposed via `ProviderInfo.meta.base_url_options`. */
export interface BaseUrlOption {
  label: string;
  value: string;
}

export interface ProviderConfigRequest {
  enabled?: boolean;
  api_key?: string;
  base_url?: string;
  /** New display name. Only applied to custom providers. */
  name?: string;
  chat_model?: string;
  generate_kwargs?: Record<string, unknown>;
  custom_headers?: Record<string, string>;
  auth_mode?: "api_key" | "auth_token";
}

export type CustomChatModelName =
  | "OpenAIChatModel"
  | "OpenAIResponseModel"
  | "AnthropicChatModel";

export interface ModelSlotConfig {
  provider_id: string;
  model: string;
}

export interface ActiveModelsInfo {
  active_llm: ModelSlotConfig | null;
  default_models?: Partial<Record<ModelType, ModelSlotConfig | null>>;
  active_realtime_voice?: ModelSlotConfig;
  active_voice_router?: ModelSlotConfig;
  effective_voice_router?: ModelSlotConfig;
  effective_max_input_length?: number | null;
}

export type ActiveModelScope = "effective" | "global" | "agent";

export interface GetActiveModelsRequest {
  scope?: ActiveModelScope;
  agent_id?: string;
}

export interface ModelSlotRequest {
  provider_id: string | null;
  model: string | null;
  model_type?: ModelType;
  scope: Exclude<ActiveModelScope, "effective">;
  agent_id?: string;
  slot?: "llm" | "realtime_voice" | "voice_router";
  inherit?: boolean;
}

export interface RealtimeVoiceVadConfig {
  mode: string;
  threshold: number;
  silence_duration_ms: number;
}

export interface RealtimeVoiceModelConfig {
  id: string;
  name: string;
  region: string;
  realtime_model: string;
  endpoint: string | null;
  voice: string;
  language: string;
  vad: RealtimeVoiceVadConfig;
  continuation_grace_ms: number;
  presentation_capacity: number;
  playback_timeout_seconds: number;
  max_history_turns: number;
  max_session_seconds: number;
}

export interface RealtimeVoiceMedia {
  encoding: "pcm_s16le";
  input_sample_rate: number;
  output_sample_rate: number;
  channels: number;
}

export interface RealtimeVoiceCapability {
  regions: Array<{ id: string; label: string }>;
  vad_modes: string[];
  speech_models: Array<{ id: string; label: string }>;
  media: RealtimeVoiceMedia;
  endpoint_override: { scheme: "wss"; optional: boolean };
  supports_context_items: boolean;
  supports_manual_response: boolean;
  supports_output_cancel: boolean;
}

/* ---- Custom provider CRUD ---- */

export interface CreateCustomProviderRequest {
  id: string;
  name: string;
  default_base_url?: string;
  api_key?: string;
  api_key_prefix?: string;
  chat_model?: CustomChatModelName;
  models?: ModelInfo[];
}

export interface AddModelRequest {
  model_type?: ModelType;
  template_id?: string | null;
  id: string;
  name: string;
  is_free?: boolean;
  supports_multimodal?: boolean | null;
  supports_image?: boolean | null;
  supports_video?: boolean | null;
  probe_source?: string | null;
}

export interface ModelConfigRequest {
  model_type?: ModelType;
  thinking_control?: ThinkingControlSpec | null;
  supports_image?: boolean | null;
  supports_video?: boolean | null;
  supports_audio?: boolean | null;
  supports_tool_calling?: boolean | null;
  template_id?: string | null;
  confirm_paid?: boolean;
  max_input_length?: number | null;
  generate_kwargs?: Record<string, unknown>;
  relay_reasoning?: boolean;
  thinking_enabled?: boolean | null;
  thinking_budget?: number | null;
  reasoning_effort?: string | null;
}

export interface LocalModelConfig {
  max_context_length: number;
  port: number | null;
}

export interface LocalModelConfigRequest {
  max_context_length?: number;
  port?: number | null;
  generate_kwargs?: Record<string, unknown>;
}

/* ---- Local models ---- */

export interface LocalModelInfo {
  id: string;
  name: string;
  model_type?: ModelType;
  size_bytes: number;
  downloaded: boolean;
  source: LocalDownloadSource;
}

export type LocalDownloadSource = "huggingface" | "modelscope" | "auto";

export interface LocalServerStatus {
  available: boolean;
  installable: boolean;
  installed: boolean;
  port: number | null;
  model_name: string | null;
  message: string | null;
}

export interface LocalServerUpdateStatus {
  has_update: boolean;
}

export interface LocalDownloadProgress {
  status:
    | "idle"
    | "pending"
    | "downloading"
    | "canceling"
    | "completed"
    | "failed"
    | "cancelled";
  model_name: string | null;
  downloaded_bytes: number;
  total_bytes: number | null;
  speed_bytes_per_sec: number;
  source: LocalDownloadSource | null;
  error: string | null;
  local_path: string | null;
}

export interface LocalActionResponse {
  status: string;
  message: string;
}

export interface StartLocalServerRequest {
  model_id: string;
}

/* ---- Test Connection ---- */

export interface TestConnectionResponse {
  success: boolean;
  message: string;
  status?: ModelAvailabilityStatus;
}

export interface TestProviderRequest {
  api_key?: string;
  base_url?: string;
  chat_model?: string;
  generate_kwargs?: Record<string, unknown>;
  include_extended?: boolean;
  custom_headers?: Record<string, string>;
  auth_mode?: "api_key" | "auth_token";
}

export interface DiscoverModelsRequest {
  api_key?: string;
  base_url?: string;
  chat_model?: string;
}

export interface TestModelRequest {
  model_id: string;
}

export interface DiscoverModelsResponse {
  last_synced_at?: string | null;
  success: boolean;
  message: string;
  models: ModelInfo[];
  discovered_count: number;
  error_kind?: string | null;
}

export interface ProbeMultimodalResponse {
  supports_image: boolean | null;
  supports_video: boolean | null;
  supports_multimodal: boolean | null;
  image_message: string;
  video_message: string;
}

/* ---- OpenRouter extended model types ---- */

export interface ExtendedModelInfo extends Partial<ModelInfo> {
  id: string;
  name: string;
  provider: string;
  input_modalities: string[];
  output_modalities: string[];
  pricing: Record<string, string>;
}

export interface FilterModelsRequest {
  providers?: string[];
  input_modalities?: string[];
  output_modalities?: string[];
  max_prompt_price?: number;
  is_free?: boolean;
}

export interface SeriesResponse {
  series: string[];
}

export interface DiscoverExtendedResponse {
  success: boolean;
  models: ExtendedModelInfo[];
  providers: string[];
  total_count: number;
}

export interface FilterModelsResponse {
  success: boolean;
  models: ExtendedModelInfo[];
  total_count: number;
}

export interface ModelPoolPage {
  models: ModelInfo[];
  total: number;
  selected_count: number;
  candidate_count: number;
  families: string[];
  offset: number;
  limit: number;
}
