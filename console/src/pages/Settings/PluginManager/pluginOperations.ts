import { create } from "zustand";
// Preserve reservations across tab changes and remounts. Reserve a batch
// before its first await so an uninstall cannot invalidate a queued item.
export const useOperations = create<{
  uninstallingId: string | null;
  updatingId: string | null;
  updatingAll: boolean;
  reserved: ReadonlySet<string>;
  catalog: ReadonlySet<string>;
  upgrades: ReadonlyMap<string, string>;
}>(() => ({
  uninstallingId: null,
  updatingId: null,
  updatingAll: false,
  reserved: new Set(),
  catalog: new Set(),
  upgrades: new Map(),
}));
const operations = useOperations.getState;
// The tracker, not the initiating view, owns an acknowledged dependency
// upgrade. Keep its reservation through a transient disconnect.
export function trackPluginUpgrade(key: string, id?: string) {
  const upgrades = new Map(operations().upgrades);
  if (id) {
    if (upgrades.get(key) === id) return;
    upgrades.set(key, id);
    invalidate(id);
  } else if (!upgrades.delete(key)) return;
  useOperations.setState({ upgrades });
}
export function upgrading(id: string) {
  return [...operations().upgrades.values()].includes(id);
}

export const revisions = new Map<string, number>();
export function invalidate(id: string) {
  revisions.set(id, (revisions.get(id) ?? 0) + 1);
}
export function reserveUpdates(ids: string[], all: boolean) {
  const current = operations();
  if (
    !ids.length ||
    current.reserved.size ||
    ids.some(
      (id) =>
        upgrading(id) ||
        id === current.uninstallingId ||
        current.catalog.has(id),
    )
  )
    return false;
  ids.forEach(invalidate);
  useOperations.setState({
    reserved: new Set(ids),
    updatingAll: all,
    updatingId: ids[0],
  });
  return true;
}
export function releaseUpdates() {
  useOperations.setState({
    reserved: new Set(),
    updatingId: null,
    updatingAll: false,
  });
}
export function canUninstall(id: string) {
  const current = operations();
  return (
    !upgrading(id) &&
    !current.uninstallingId &&
    !current.reserved.has(id) &&
    !current.catalog.has(id)
  );
}

export function reserveCatalog(id: string) {
  const current = operations();
  if (
    upgrading(id) ||
    current.reserved.has(id) ||
    current.uninstallingId === id ||
    current.catalog.has(id)
  )
    return false;
  invalidate(id);
  useOperations.setState({ catalog: new Set(current.catalog).add(id) });
  return true;
}
export function releaseCatalog(id: string) {
  const catalog = new Set(operations().catalog);
  catalog.delete(id);
  useOperations.setState({ catalog });
}
export function useCatalogBusy() {
  const { reserved, uninstallingId, catalog, upgrades } = useOperations();
  return (id: string) =>
    [...upgrades.values()].includes(id) ||
    reserved.has(id) ||
    catalog.has(id) ||
    uninstallingId === id;
}

export const MCP_ID = "qwenpaw-mcp";
export function allowsPluginSource(id: string, source: string) {
  return (id === MCP_ID) === (source === "bundled:qwenpaw-mcp");
}

export function allowsMarketInstall(entryId: string, installedId?: string) {
  return (
    installedId !== MCP_ID &&
    entryId.trim().toLowerCase().split("/").pop() !== MCP_ID
  );
}
