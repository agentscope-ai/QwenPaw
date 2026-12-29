import type { TFunction } from "i18next";
import { matchesSettingsSearch } from "./settingsSearch";

// Search indexes task names only. No workspace data, permissions or counts
// are fetched here. The destination still owns all object-level checks.
const neighbors: Record<string, string[]> = {
  "cron-jobs": [
    "settingsCenter.related.automation",
    "settingsCenter.related.taskResults",
  ],
  heartbeat: ["settingsCenter.related.automation"],
  channels: ["cronJobs.editor.delivery", "channels.pendingApprovals"],
  "agent-skills": ["nav.skillPool"],
  "skill-pool": ["agent.initialSkills"],
  models: ["models.primaryModel", "models.addProviderTitle"],
  "offload-policy": ["tools.asyncExecution"],
  "token-usage": ["nav.agentStats"],
  backups: ["settingsCenter.related.dataRecovery", "checkpoints.nav"],
};

export function matchesRelatedSetting(
  page: string,
  query: string,
  t: TFunction,
) {
  return (neighbors[page] ?? []).some(
    (key) =>
      matchesSettingsSearch(query, t(key)) ||
      matchesSettingsSearch(query, t(key, { lng: "en" })),
  );
}

const destinations = [
  {
    id: "messages",
    route: "core.inbox",
    path: "/inbox",
    query: "?tab=messages",
    labels: ["nav.inbox", "inbox.tabPushMessages"],
    keywords: [
      "settingsCenter.related.taskResults",
      "cronJobs.editor.delivery",
      "cronJobs.saveResultToInbox",
    ],
  },
  {
    id: "approvals",
    route: "core.inbox",
    path: "/inbox",
    query: "?tab=approvals",
    labels: ["nav.inbox", "settingsCenter.related.commandApprovals"],
    keywords: ["inbox.tabApprovals"],
  },
  {
    // Mail ACL is a separate drawer, not the command approval tab.
    id: "mail",
    route: "core.inbox",
    path: "/inbox",
    query: "?tab=messages",
    labels: ["nav.inbox", "inbox.mailAccessControl"],
    keywords: [
      "settingsCenter.related.senderApprovals",
      "inbox.pendingSenders",
    ],
  },
  {
    id: "stats",
    route: "core.agent-stats",
    path: "/agent-stats",
    labels: ["nav.agentStats"],
    keywords: ["nav.tokenUsage"],
  },
  {
    id: "checkpoints",
    route: "core.checkpoints",
    path: "/checkpoints",
    labels: ["checkpoints.title"],
    keywords: [
      "checkpoints.nav",
      "settingsCenter.related.dataRecovery",
      "backup.restore",
    ],
  },
  {
    id: "files",
    route: "core.files",
    path: "/files",
    labels: ["nav.files"],
    keywords: ["agentConfig.projectDirectoryTitle"],
  },
];

export function relatedTasks(query: string, t: TFunction) {
  if (!query.trim()) return [];
  const matched = destinations.flatMap((item) => {
    const separator = item.id === "mail" ? " → " : " · ";
    const label = item.labels.map((key) => t(key)).join(separator);
    const names = [...item.labels, ...item.keywords];
    const terms = names.flatMap((key) => [t(key), t(key, { lng: "en" })]);
    if (!matchesSettingsSearch(query, terms.join(" "))) return [];
    return [
      {
        key: "task-" + item.id,
        routeId: item.route,
        path: item.path,
        label,
        legacyPath: item.path + (item.query ?? ""),
      },
    ];
  });
  // A broad Inbox query can match both the messages tab and the mail
  // drawer inside it. Offer the tab only once for that destination.
  return matched.filter(
    (item, i) =>
      matched.findIndex((entry) => entry.legacyPath === item.legacyPath) === i,
  );
}
