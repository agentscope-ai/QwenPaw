import { useCallback, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { isSkillBuiltin } from "@/utils/skill";
import { useSkillFilter } from "./useSkillFilter";

export const groups = [
  "office",
  "messages",
  "agents",
  "automation",
  "system",
  "other",
] as const;
type Group = (typeof groups)[number];
type Item = {
  name: string;
  source: string;
  description?: string;
  enabled?: boolean;
  tags?: string[];
};
const catalog = new Map<string, Group>([
  ...["docx", "xlsx", "pptx", "pdf", "file_reader"].map(
    (n): [string, Group] => [n, "office"],
  ),
  ...["mailbox", "channel_message", "dingtalk_channel"].map(
    (n): [string, Group] => [n, "messages"],
  ),
  ...["chat_with_agent", "multi_agent_collaboration", "make_plan"].map(
    (n): [string, Group] => [n, "agents"],
  ),
  ["browser", "automation"],
  ["cron", "automation"],
  ["guidance", "system"],
  ["QA_source_index", "system"],
  ["make-skill", "system"],
]);
const tagGroups: Record<Group, string[]> = {
  office: ["办公", "文档", "office", "documents"],
  messages: ["通信", "频道", "communication", "channels"],
  agents: ["协作", "agents", "collaboration"],
  automation: ["自动化", "automation"],
  system: ["系统", "system"],
  other: [],
};
export function skillGroup(item: Item): Group {
  if (isSkillBuiltin(item.source)) return catalog.get(item.name) ?? "other";
  return (
    groups.find(
      (g) =>
        item.tags?.some((tag) =>
          tagGroups[g].includes(tag.trim().toLowerCase()),
        ),
    ) ?? "other"
  );
}
export function skillLabel(item: Item, t: (k: string) => string) {
  return isSkillBuiltin(item.source) && catalog.has(item.name)
    ? t("skills.catalog." + item.name)
    : item.name;
}
export function useCollection<T extends Item>(skills: T[], pool = false) {
  const { t } = useTranslation();
  const [source, setSource] = useState("all");
  const [status, setStatus] = useState("all");
  const key = pool ? "qwenpaw.skillPool.view" : "qwenpaw.skills.view";
  const [viewMode, change] = useState<"card" | "list">(() => {
    try {
      return localStorage.getItem(key) === "list" ? "list" : "card";
    } catch {
      return "card";
    }
  });
  const setViewMode = (mode: "card" | "list") => {
    change(mode);
    try {
      localStorage.setItem(key, mode);
    } catch {
      /* Storage may be disabled. */
    }
  };
  const label = useCallback((s: T) => skillLabel(s, t), [t]);
  const base = useSkillFilter(skills, label);
  const matches = useMemo(
    () =>
      base.filteredSkills.filter(
        (s) =>
          (source === "all" ||
            (source === "builtin") === isSkillBuiltin(s.source)) &&
          (status === "all" || (status === "enabled") === !!s.enabled),
      ),
    [base.filteredSkills, source, status],
  );
  const builtin = skills.filter((s) => isSkillBuiltin(s.source)).length;
  const enabled = skills.filter((s) => s.enabled).length;
  const counts = pool
    ? [skills.length, builtin, skills.length - builtin]
    : [skills.length, enabled, skills.length - enabled];
  const reset = () => {
    setSource("all");
    setStatus("all");
    base.setSearchQuery("");
    base.setSearchTags([]);
  };
  return {
    ...base,
    filteredSkills: matches,
    viewMode,
    setViewMode,
    collection: {
      pool,
      source,
      setSource,
      status,
      setStatus,
      counts,
      mixed: builtin > 0 && builtin < skills.length,
      matched: matches.length,
      reset,
    },
  };
}
export type Collection = ReturnType<typeof useCollection>["collection"];

// Keep the lock above transient toolbars, including during reconciliation.
export function useBatchGate() {
  const locked = useRef(false);
  const [busy, setBusy] = useState(false);
  function guard<T extends unknown[]>(action: (...args: T) => Promise<void>) {
    return async (...args: T) => {
      if (locked.current) return;
      locked.current = true;
      setBusy(true);
      try {
        await action(...args);
      } finally {
        locked.current = false;
        setBusy(false);
      }
    };
  }
  return { busy, guard };
}
