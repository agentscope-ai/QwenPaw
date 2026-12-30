import { createElement, type ReactNode } from "react";
import { InlineMarkdown } from "../../../../components/Markdown/InlineMarkdown";
import type { LoopModeInfo } from "../../../../stores/loopStore";
import { buildLoopSlashSuggestions } from "../../../../pages/Chat/loopSlashSuggestions";
import type { ComposerTrigger } from "./triggers";

export interface SlashEntry {
  value: string;
  label?: ReactNode;
  description?: ReactNode;
  registration?: { id: string; isCurrent(): boolean };
}

/** Preserve main's command > loop > skill reservation and plugin append order. */
export function createSlashTrigger({
  commands,
  modes,
  skills,
  plugins = [],
  t,
  language,
}: {
  commands: readonly SlashEntry[];
  modes: LoopModeInfo[];
  skills: readonly { name: string }[];
  plugins?: readonly SlashEntry[];
  t: (key: string) => string;
  language: string;
}): ComposerTrigger {
  const reserved = new Set(commands.map((entry) => entry.value));
  const loopNames = new Set(
    modes.map((mode) => mode.slash_command).filter(Boolean),
  );
  const loops = buildLoopSlashSuggestions(modes, reserved, t, language);
  const skillEntries = skills
    .filter((skill) => !reserved.has(skill.name) && !loopNames.has(skill.name))
    .slice()
    .sort((a, b) => a.name.localeCompare(b.name))
    .map((skill) => ({ value: skill.name }));
  const groups: readonly (readonly SlashEntry[])[] = [
    commands,
    loops,
    skillEntries,
    plugins,
  ];
  const suggestions = groups.flatMap((entries, group) => {
    // Reserving an unrelated skill for a late loop must not renumber a choice.
    const occurrences = new Map<string, number>();
    return entries.map((entry) => {
      // Equal commands from separate plugins must not inherit each other's selection.
      const key = JSON.stringify([group, entry.registration?.id, entry.value]);
      const occurrence = occurrences.get(key) ?? 0;
      occurrences.set(key, occurrence + 1);
      return {
        value: entry.value,
        item: {
          id: `${key}:${occurrence}`,
          isCurrent: entry.registration?.isCurrent,
          label: entry.label ?? `/${entry.value}`,
          description:
            (entries === loops || entries === commands) &&
            typeof entry.description === "string" &&
            entry.description
              ? createElement(InlineMarkdown, { markdown: entry.description })
              : entry.description,
          insertText: `/${entry.value} `,
        },
      };
    });
  });
  return {
    id: "slash-commands",
    trigger: "/",
    position: "start",
    async search(query, signal) {
      signal.throwIfAborted();
      return suggestions
        .filter((entry) =>
          entry.value.toLocaleLowerCase().includes(query.toLocaleLowerCase()),
        )
        .map((entry) => entry.item);
    },
  };
}
