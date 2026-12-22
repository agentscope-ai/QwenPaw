export interface BackupScope {
  include_agents: boolean;
  include_global_config: boolean;
  include_secrets: boolean;
  include_skill_pool: boolean;
  /** Older backup metadata omits this field and includes conversation history. */
  include_session_history?: boolean;
}

export type BackupTrustMode = "legacy" | "foreign";

export interface BackupMeta {
  id: string;
  name: string;
  description: string;
  created_at: string;
  scope: BackupScope;
  agent_count: number;
  signature?: string | null;
  accepted_via_trust?: boolean | null;
}

export interface BackupDetail extends BackupMeta {
  workspace_stats: Record<
    string,
    { files: number; size: number; name?: string }
  >;
}

export interface CreateBackupRequest {
  name: string;
  description?: string;
  scope: BackupScope;
  agents: string[];
}

export type BackupJobStatus =
  | "pending"
  | "running"
  | "cancel_requested"
  | "completed"
  | "failed"
  | "cancelled";

export type BackupJobPhase = "preparing" | "agents" | "finalizing";

export interface BackupJobSnapshot {
  job_id: string;
  backup_id: string;
  status: BackupJobStatus;
  phase: BackupJobPhase;
  percent: number;
  current_agent: string | null;
  agent_index: number;
  total_agents: number;
  result: BackupMeta | null;
  error: string | null;
}

export type BackupProgressEvent =
  | { type: "start"; total_agents: number; percent: 0 }
  | {
      type: "agent";
      agent_id: string;
      index: number;
      total: number;
      percent: number;
    }
  | { type: "saving"; percent: number }
  | { type: "done"; meta: BackupMeta; percent: 100 }
  | { type: "error"; message: string };

export interface RestoreBackupRequest {
  include_agents: boolean;
  agent_ids: string[];
  include_global_config: boolean;
  include_secrets: boolean;
  include_skill_pool: boolean;
  default_workspace_dir?: string | null;
  mode?: "full" | "custom";
  preserve_local_protected_config?: boolean | null;
  trust_mode?: BackupTrustMode | null;
}

export interface RestoreBackupResponse {
  ok: boolean;
  preserved_local_keys: string[];
}

/**
 * Determine if a backup is a full backup.
 * A full backup must have all of:
 * - include_agents is true
 * - include_global_config is true
 * - include_skill_pool is true
 * - include_secrets is true
 */
export function isFullBackup(scope: BackupScope): boolean {
  return (
    scope.include_agents === true &&
    scope.include_global_config === true &&
    scope.include_skill_pool === true &&
    scope.include_secrets === true
  );
}

export interface DeleteBackupsResponse {
  deleted: string[];
  failed: { id: string; reason: string }[];
}

export interface BackupConflictResponse {
  detail: "backup_conflict";
  existing: BackupMeta;
  pending_token: string;
}

export interface BackupValidationDetail {
  code: string;
  message: string;
  locked_paths?: string[];
}
