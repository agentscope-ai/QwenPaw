export const pairKey = (name: string, id: string) => JSON.stringify([name, id]);

export function broadcastPlan(
  names: string[],
  ids: string[],
  excluded: ReadonlySet<string>,
) {
  return [...new Set(names)].flatMap((name) =>
    [...new Set(ids)].flatMap((id) => {
      const key = pairKey(name, id);
      return excluded.has(key) ? [] : [{ name, id, key }];
    }),
  );
}

// No job ID is available when creation loses its response. Never infer a
// terminal state from a workspace's list of names. Survive route remounts,
// but keep these keys in memory only.
export const unconfirmedDeliveries = new Set<string>();

export function remainingPlan(
  pending: ReturnType<typeof broadcastPlan>,
  excluded: ReadonlySet<string>,
  workspaceOrder: string[],
) {
  const remaining = pending.filter((pair) => !excluded.has(pair.key));
  return {
    names: [...new Set(remaining.map((pair) => pair.name))],
    ids: workspaceOrder.filter((id) =>
      remaining.some((pair) => pair.id === id),
    ),
    excluded: new Set(excluded),
  };
}
