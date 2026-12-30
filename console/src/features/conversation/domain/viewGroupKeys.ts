interface ViewGroup {
  key: string;
  records: readonly { key: string }[];
}
/** Keep committed view identity when paging or metadata changes group boundaries. */
export function retainViewGroupKeys<T extends ViewGroup>(
  groups: T[],
  previous: readonly ViewGroup[],
): T[] {
  const prior = new Map(
    previous.flatMap((group) =>
      group.records.map((record) => [record.key, group.key] as const),
    ),
  );
  const used = new Set<string>();
  return groups.map((group) => {
    const stable = group.records
      .map((record) => prior.get(record.key))
      .find((key) => key !== undefined && !used.has(key));
    let key = stable ?? group.key;
    while (used.has(key)) key += ":split";
    used.add(key);
    return { ...group, key };
  });
}
