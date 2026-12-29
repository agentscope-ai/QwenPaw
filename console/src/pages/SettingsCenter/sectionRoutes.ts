// Shared with the shell so aliases resolve without loading the settings page.
export const sectionRoutes = {
  "cron-jobs": "core.cron-jobs",
  channels: "core.channels",
  heartbeat: "core.heartbeat",
  "agent-skills": "core.skills",
  tools: "core.tools",
  mcp: "core.mcp",
  acp: "core.acp",
  import: "core.import",
  "agent-config": "core.agent-config",
  marketplace: "core.marketplace",
  agents: "core.agents",
  models: "core.models",
  "skill-pool": "core.skill-pool",
  environments: "core.environments",
  community: "core.community",
  security: "core.security",
  "offload-policy": "core.offload-policy",
  "token-usage": "core.token-usage",
  backups: "core.backups",
  debug: "core.debug",
  voice: "core.voice-transcription",
} as const;

export function settingsSection(key: keyof typeof sectionRoutes) {
  return { key, routeId: sectionRoutes[key] };
}
