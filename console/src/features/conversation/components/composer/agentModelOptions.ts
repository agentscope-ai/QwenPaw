/** Preserve catalog order and the first entry for each selectable identity. */
export function agentModelOptions<T extends { value: string; label: string }>(
  entries: T[],
): (T & { shortLabel?: string })[] {
  const unique = new Map<string, T>();
  const counts = new Map<string, number>();
  for (const entry of entries) {
    if (unique.has(entry.value)) continue;
    unique.set(entry.value, entry);
    const label = entry.label.trim();
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return Array.from(unique.values(), (entry) => {
    const label = entry.label.trim();
    return counts.get(label) === 1
      ? entry
      : {
          ...entry,
          label: `${label} · ${entry.value}`,
          shortLabel: entry.value,
        };
  });
}
