import type { ModelSlotConfig } from "./provider";

export interface AgentRequest {
  input: unknown;
  session_id?: string | null;
  user_id?: string | null;
  channel?: string | null;
  [key: string]: unknown;
}

export interface ContextCompactConfig {
  enabled: boolean;
  compact_threshold_ratio: number;
  reserve_threshold_ratio: number;
}

export interface ToolResultPruningConfig {
  enabled: boolean;
  pruning_recent_n: number;
  pruning_old_msg_max_bytes: number;
  pruning_recent_msg_max_bytes: number;
  offload_retention_days: number;
  exempt_file_extensions: string[];
  exempt_tool_names: string[];
}

export type ContextStrategy = "native" | "scroll";

export interface ScrollConfig {
  db_filename: string;
  repl_timeout_s: number;
  history_retention_days: number;
  allow_unsandboxed: boolean;
  offload_dialog: boolean;
}

export interface VisualCompactConfig {
  enabled: boolean;
  effort: "low" | "medium" | "high";
}

export interface DecisionCompactConfig {
  enabled: boolean;
  drop_threshold: number;
  preserve_recent_messages: number;
  preview_chars: number;
  total_timeout_seconds: number;
  max_state_tokens: number;
  max_request_tokens: number;
  evidence_chars: number;
  max_concurrency: number;
}

export interface LightContextConfig {
  strategy: ContextStrategy;
  dialog_path: string;
  token_count_estimate_divisor: number;
  context_compact_config: ContextCompactConfig;
  scroll_config: ScrollConfig;
  tool_result_pruning_config: ToolResultPruningConfig;
  decision_compact_config: DecisionCompactConfig;
  visual_compact_config: VisualCompactConfig;
}

export interface AutoMemorySearchConfig {
  enabled: boolean;
  max_results: number;
}

export interface EmbeddingModelConfig {
  backend:
    | "openai"
    | "dashscope"
    | "dashscope_multimodal"
    | "gemini"
    | "ollama";
  api_key: string;
  base_url: string;
  model_name: string;
  dimensions: number;
  enable_cache: boolean;
  use_dimensions: boolean;
  max_cache_size: number;
  max_input_length: number;
  max_batch_size: number;
  health_check_timeout: number;
}

export interface ReMeLightMemoryConfig {
  needs_reindex: boolean;
  auto_memory_inbox_push_enabled: boolean;
  auto_dream_inbox_push_enabled: boolean;
  daily_paper_inbox_push_enabled: boolean;
  auto_fin_inbox_push_enabled: boolean;
  auto_memory_interval: number | null;
  auto_memory_include_images: boolean;
  auto_memory_generate_tags: boolean;
  dream_cron_enabled: boolean;
  dream_cron: string;
  daily_paper_cron_enabled: boolean;
  daily_paper_cron: string;
  daily_paper_use_hf_mirror: boolean;
  daily_paper_topics: string;
  auto_fin_cron_enabled: boolean;
  auto_fin_cron: string;
  auto_fin_topics: string;
  auto_fin_window_hours: number;
  memory_search_enabled: boolean;
  auto_memory_search_config: AutoMemorySearchConfig;
  embedding_model_config: EmbeddingModelConfig;
  reranker_config: RerankerConfig;
  memory_model?: ModelSlotConfig | null;
}

export interface RerankerConfig {
  enabled: boolean;
  api_key: string;
  base_url: string;
  model_name: string;
  candidate_multiplier: number;
  timeout: number;
  auto_verify_interval_hours: number;
}

export interface AutoTitleConfig {
  enabled: boolean;
  timeout_seconds: number;
}

export interface DoomLoopStageConfig {
  after: number;
  action: string;
  prompt: string;
}

export interface DoomLoopConfig {
  enabled: boolean;
  window_size: number;
  similarity_threshold: number;
  stages: DoomLoopStageConfig[];
}

export interface IterationGateConfig {
  enabled: boolean;
  max_iterations?: number | null;
}

export interface RubricGateConfig {
  enabled: boolean;
  use_decision_model?: boolean;
  prompt: string;
  max_interventions: number;
  in_loop_modes: boolean;
}

export type CustomGateType =
  | "iteration"
  | "doom_loop"
  | "token_budget"
  | "timeout"
  | "tool_call_budget"
  | "qualitative_rubric"
  | "completion_rubric";

export interface GateInstanceConfig {
  id: string;
  type: CustomGateType;
  enabled: boolean;
  params: Record<string, unknown>;
}

export interface CustomLoopModeConfig {
  id: string;
  name: string;
  description: string;
  slash_command: string;
  enabled: boolean;
  gates: GateInstanceConfig[];
}

export interface GoalLoopModeConfig {
  max_iterations: number;
  max_tokens: number;
}

export interface MissionLoopModeConfig {
  max_iterations: number;
  max_retries_per_story: number;
  default_verification_instructions: string;
  default_verify_command: string;
}

export interface LoopConfig {
  iteration?: IterationGateConfig;
  doom_loop: DoomLoopConfig;
  rubric?: RubricGateConfig;
  goal?: GoalLoopModeConfig;
  mission?: MissionLoopModeConfig;
  custom_modes?: CustomLoopModeConfig[];
}

export interface AgentsRunningConfig {
  max_iters: number;
  loop: LoopConfig;
  shell_command_timeout: number;
  shell_command_executable: string;
  llm_retry_enabled: boolean;
  llm_max_retries: number;
  llm_backoff_base: number;
  llm_backoff_cap: number;
  llm_max_concurrent: number;
  llm_max_qpm: number;
  llm_rate_limit_pause: number;
  llm_rate_limit_jitter: number;
  llm_acquire_timeout: number;
  history_max_length: number;
  context_manager_backend: string;
  light_context_config: LightContextConfig;
  memory_manager_backend: string;
  memory_backend_configs?: Record<string, Record<string, unknown>>;
  reme_light_memory_config: ReMeLightMemoryConfig;
  reranker_config_revision?: string | null;
  approval_level?: string;
  auto_title_config: AutoTitleConfig;
}
