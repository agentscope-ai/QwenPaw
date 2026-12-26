import { request } from "../request";

export interface ToolGuardRule {
  id: string;
  tools: string[];
  params: string[];
  category: string;
  severity: string;
  patterns: string[];
  exclude_patterns: string[];
  description: string;
  remediation: string;
}

export interface ToolGuardConfig {
  enabled: boolean;
  guarded_tools: string[] | null;
  denied_tools: string[];
  custom_rules: ToolGuardRule[];
  disabled_rules: string[];
  auto_denied_rules: string[];
  shell_evasion_checks: Record<string, boolean>;
}

// ── Governance builtin rule types ──────────────────────────────

export interface GovernanceBuiltinRule {
  match: string;
  action: string;
  reason: string;
  enabled: boolean;
  configurable: boolean;
}

export interface GovernanceBuiltinRulesUpdateBody {
  disabled_builtin_rules: string[];
}

// ── Sandbox switch types ──────────────────────────────

export interface SandboxSetting {
  enabled: boolean;
}

export interface SandboxStatusResponse {
  enabled: boolean;
  effective: boolean;
  reason: string | null;
}

// ── Deny Paths Protection types ──────────────────────────────

export interface DenyPathsProtectionSetting {
  enabled: boolean;
}

export interface DenyPathsProtectionResponse {
  active: boolean;
  protected_paths: string[];
  failed_paths: string[];
  platform_supported: boolean;
  message: string | null;
}

// ── File Guard types ──────────────────────────────────────────────

export interface FileGuardResponse {
  enabled: boolean;
  paths: string[];
  allow_preview_outside_workspace: boolean;
}

export interface FileGuardUpdateBody {
  enabled?: boolean;
  paths?: string[];
  allow_preview_outside_workspace?: boolean;
}

// ── Skill Scanner types ────────────────────────────────────────────

export interface SkillScannerWhitelistEntry {
  skill_name: string;
  content_hash: string;
  added_at: string;
}

export type SkillScannerMode = "block" | "warn" | "off";

export interface SkillScannerConfig {
  mode: SkillScannerMode;
  timeout: number;
  whitelist: SkillScannerWhitelistEntry[];
}

export interface BlockedSkillFinding {
  severity: string;
  title: string;
  description: string;
  file_path: string;
  line_number: number | null;
  rule_id: string;
}

export interface BlockedSkillRecord {
  skill_name: string;
  blocked_at: string;
  max_severity: string;
  findings: BlockedSkillFinding[];
  content_hash: string;
  action: "blocked" | "warned";
}

export interface SecurityScanErrorResponse {
  type: "security_scan_failed";
  detail: string;
  skill_name: string;
  max_severity: string;
  findings: BlockedSkillFinding[];
}

// ── Allow No Auth Hosts types ──────────────────────────────────────

export interface AllowNoAuthHostsResponse {
  hosts: string[];
}

export interface AllowNoAuthHostsUpdateBody {
  hosts: string[];
}

export const securityApi = {
  // ── Tool Guard ──────────────────────────────────────────────────

  getToolGuard: () => request<ToolGuardConfig>("/config/security/tool-guard"),

  updateToolGuard: (body: ToolGuardConfig) =>
    request<ToolGuardConfig>("/config/security/tool-guard", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  getBuiltinRules: () =>
    request<ToolGuardRule[]>("/config/security/tool-guard/builtin-rules"),

  // ── Governance builtin rules ─────────────────

  getGovernanceBuiltinRules: () =>
    request<GovernanceBuiltinRule[]>(
      "/config/security/governance/builtin-rules",
    ),

  updateGovernanceBuiltinRules: (body: GovernanceBuiltinRulesUpdateBody) =>
    request<GovernanceBuiltinRule[]>(
      "/config/security/governance/builtin-rules",
      {
        method: "PUT",
        body: JSON.stringify(body),
      },
    ),

  // ── Sandbox switch ───────────────────────────

  getSandbox: (enabled?: boolean) =>
    request<SandboxStatusResponse>(
      enabled !== undefined
        ? `/config/security/sandbox?enabled=${enabled}`
        : "/config/security/sandbox",
    ),

  updateSandbox: (body: SandboxSetting) =>
    request<SandboxStatusResponse>("/config/security/sandbox", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  // ── Deny Paths Protection ───────────────────────────

  getDenyPathsProtection: () =>
    request<DenyPathsProtectionResponse>(
      "/config/security/sandbox/deny-paths-protection",
    ),

  updateDenyPathsProtection: (body: DenyPathsProtectionSetting) =>
    request<DenyPathsProtectionResponse>(
      "/config/security/sandbox/deny-paths-protection",
      {
        method: "PUT",
        body: JSON.stringify(body),
      },
    ),

  // ── File Guard ─────────────────────────────────────────────────

  getFileGuard: () => request<FileGuardResponse>("/config/security/file-guard"),

  updateFileGuard: (body: FileGuardUpdateBody) =>
    request<FileGuardResponse>("/config/security/file-guard", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  // ── Skill Scanner ───────────────────────────────────────────────

  getSkillScanner: () =>
    request<SkillScannerConfig>("/config/security/skill-scanner"),

  updateSkillScanner: (body: SkillScannerConfig) =>
    request<SkillScannerConfig>("/config/security/skill-scanner", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  getBlockedHistory: () =>
    request<BlockedSkillRecord[]>(
      "/config/security/skill-scanner/blocked-history",
    ),

  clearBlockedHistory: () =>
    request<{ cleared: boolean }>(
      "/config/security/skill-scanner/blocked-history",
      { method: "DELETE" },
    ),

  removeBlockedEntry: (index: number) =>
    request<{ removed: boolean }>(
      `/config/security/skill-scanner/blocked-history/${index}`,
      { method: "DELETE" },
    ),

  addToWhitelist: (skillName: string, contentHash: string = "") =>
    request<{ whitelisted: boolean; skill_name: string }>(
      "/config/security/skill-scanner/whitelist",
      {
        method: "POST",
        body: JSON.stringify({
          skill_name: skillName,
          content_hash: contentHash,
        }),
      },
    ),

  removeFromWhitelist: (skillName: string) =>
    request<{ removed: boolean; skill_name: string }>(
      `/config/security/skill-scanner/whitelist/${encodeURIComponent(
        skillName,
      )}`,
      { method: "DELETE" },
    ),

  // ── Allow No Auth Hosts ─────────────────────────────────────────

  getAllowNoAuthHosts: () =>
    request<AllowNoAuthHostsResponse>("/config/security/allow-no-auth-hosts"),

  updateAllowNoAuthHosts: (body: AllowNoAuthHostsUpdateBody) =>
    request<AllowNoAuthHostsResponse>("/config/security/allow-no-auth-hosts", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
};
