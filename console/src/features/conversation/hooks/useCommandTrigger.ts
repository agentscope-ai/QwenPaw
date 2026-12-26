import { createElement, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { request } from "../../../api/request";
import { skillApi } from "../../../api/modules/skill";
import type { SkillSpec } from "../../../api/types/skill";
import { subscribeToSkillChanges } from "../../../utils/skillChangeEvents";
import { useAgentStore } from "../../../stores/agentStore";
import type { LoopModeInfo } from "../../../stores/loopStore";
import { useBackendCapabilities } from "../../../utils/agentBackend";
import { chatExtensions } from "../../../plugins/registry/chatExtensions";
import { useChatListSnapshot } from "../../../plugins/registry/useChatExtensions";
import { ChatList } from "../../../plugins/registry/slotKeys";
import { resolveLocalized } from "../../../plugins/registry/types";
import { auditStore } from "../../../plugins/registry/audit";
import { ConversationPluginSurface } from "../components/plugins/ConversationChrome";
import { isConversationLoopMode } from "../runtime/loop";
import { createSlashTrigger } from "../components/composer/slashTrigger";

async function loadModes(agentId: string, signal: AbortSignal) {
  const modes = await request<LoopModeInfo[]>("/loops", {
    headers: { "X-Agent-Id": agentId },
    signal,
  });
  if (!Array.isArray(modes) || !modes.every(isConversationLoopMode))
    throw new Error("Invalid loop directory");
  return modes;
}

function loadSkills(agentId: string, signal: AbortSignal) {
  return skillApi.listSkills(agentId, signal);
}

// A slow source must not hide the other directory or hold its retry button.
function useCommandSource<T>(
  agentId: string | undefined,
  load: (id: string, signal: AbortSignal) => Promise<T[]>,
  revision = 0,
) {
  const [source, setSource] = useState<{
    agentId: string;
    items?: T[];
    retrying: boolean;
    retry?(): void;
  }>();
  useEffect(() => {
    setSource(undefined);
    if (agentId === undefined) return;
    const controller = new AbortController();
    let pending = false;
    let complete = false;
    const run = async (retrying: boolean) => {
      if (controller.signal.aborted || pending || complete) return;
      pending = true;
      if (retrying) setSource({ agentId, retrying: true, retry });
      try {
        const items = await load(agentId, controller.signal);
        if (controller.signal.aborted) return;
        if (!Array.isArray(items)) throw new Error("Invalid command directory");
        complete = true;
        setSource({ agentId, items, retrying: false });
      } catch {
        if (!controller.signal.aborted)
          setSource({ agentId, retrying: false, retry });
      } finally {
        pending = false;
      }
    };
    const retry = () => void run(true);
    void run(false);
    return () => controller.abort();
  }, [agentId, load, revision]);
  return source?.agentId === agentId ? source : undefined;
}

/** Catalog requests belong to the displayed agent, never the global selection. */
export function useCommandTrigger(agentId: string) {
  const { t, i18n } = useTranslation();
  const agent = useAgentStore((state) =>
    state.agents.find((row) => row.id === agentId),
  );
  const capabilities = useBackendCapabilities(agent);
  const native = agent?.backend === "qwenpaw";
  const suggestions = useChatListSnapshot()[ChatList.senderSuggestions];
  const owner = native ? agentId : undefined;
  const [skillRevision, setSkillRevision] = useState(0);
  useEffect(() => {
    if (!owner) return;
    // Market invalidates this agent's cache before notifying mounted views.
    return subscribeToSkillChanges((change) => {
      if (change?.agentId === owner) setSkillRevision((value) => value + 1);
    });
  }, [owner]);
  const skillSource = useCommandSource<SkillSpec>(
    owner,
    loadSkills,
    skillRevision,
  );
  const modeSource = useCommandSource(owner, loadModes);
  const skills = skillSource?.items;
  const modes = modeSource?.items;
  const pluginCatalog = useMemo(() => {
    const failed = new Set<string>();
    const items = native
      ? suggestions.flatMap((entry) => {
          try {
            const list = resolveLocalized(entry.item.items, i18n.language);
            if (!Array.isArray(list)) {
              failed.add(entry.pluginId);
              return [];
            }
            const registration = {
              id: entry.registrationId,
              isCurrent: () => {
                const lists = chatExtensions.getListSnapshot();
                return lists[ChatList.senderSuggestions].includes(entry);
              },
            };
            return list.flatMap((item) => {
              try {
                const { value, label } = item;
                if (typeof value !== "string" || !value.trim()) {
                  failed.add(entry.pluginId);
                  return [];
                }
                return [
                  {
                    value,
                    registration,
                    label:
                      label == null || typeof label === "string"
                        ? label
                        : createElement(ConversationPluginSurface, {
                            key: i18n.language,
                            field: ChatList.senderSuggestions,
                            entry,
                            fallback: `/${value}`,
                            children: label,
                          }),
                  },
                ];
              } catch {
                failed.add(entry.pluginId);
                return [];
              }
            });
          } catch {
            failed.add(entry.pluginId);
            return [];
          }
        })
      : [];
    return { items, failed };
  }, [native, suggestions, i18n.language]);
  useEffect(() => {
    for (const pluginId of pluginCatalog.failed)
      auditStore.record({
        kind: "chat.error",
        field: ChatList.senderSuggestions,
        pluginId,
        detail: "Invalid or unavailable command suggestions",
        timestamp: Date.now(),
      });
  }, [pluginCatalog]);
  const trigger = useMemo(
    () =>
      createSlashTrigger({
        commands: [
          { value: "new" },
          { value: "clear", description: t("chat.commands.clear.description") },
          ...(native
            ? ["compact", "skills"].map((value) => ({
                value,
                description: t(`chat.commands.${value}.description`),
              }))
            : (capabilities?.commands ?? []).map((command) => ({
                value: command.name,
                description: t(
                  `chat.commands.${command.name}.description`,
                  command.description,
                ),
              }))),
        ],
        modes: modes ?? [],
        skills: (skills ?? []).filter(
          (skill) =>
            skill.enabled &&
            (skill.channels?.length ? skill.channels : ["all"]).some(
              (channel) => channel === "all" || channel === "console",
            ),
        ),
        plugins: pluginCatalog.items,
        t,
        language: i18n.language,
      }),
    [native, capabilities, skills, modes, pluginCatalog, t, i18n.language],
  );
  const failedSources = [skillSource, modeSource].filter(
    (source) => source?.retry,
  );
  return {
    trigger,
    failed: failedSources.length > 0,
    modes,
    // Disable the shared action only when every failed source is in flight.
    retrying:
      failedSources.length > 0 &&
      failedSources.every((source) => source?.retrying),
    retry: () => {
      failedSources.forEach((source) => source?.retry?.());
    },
  };
}
