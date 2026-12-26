// Claim shared static imports in startup order. Dynamic imports retain their
// own boundaries, including the legacy chat SDK and optional plugin UI.
const roots = [
  ["/src/features/conversation-host/versionChoice.ts", "navigation"],
  ["/src/utils/navigationMode.ts", "navigation"],
  ["/src/auth/gate.ts", "auth"],
  ["/src/i18n.ts", "language"],
  ["/src/contexts/ThemeContext.tsx", "theme"],
  ["/node_modules/antd/es/index.js", "ui"],
  ["/src/ConsoleApp.tsx", "shell"],
  ["/src/pages/ChatNext/index.tsx", "next-runtime"],
  ["/src/pages/ChatNext/ActiveConversation.tsx", "next-display"],
  ["/src/layouts/Sidebar.tsx", "sessions"],
  [
    "/src/features/conversation/components/composer/ConversationComposer.tsx",
    "composer",
  ],
  [
    "/src/features/conversation/components/composer/ConversationSettings.tsx",
    "controls",
  ],
] as const;

interface ChunkGraph {
  getModuleIds(): Iterable<string>;
  getModuleInfo(id: string): {
    isEntry: boolean;
    isExternal: boolean;
    importedIds: readonly string[];
  } | null;
}

type Vendor = (id: string) => string | undefined;

function groupImports(graph: ChunkGraph, vendor: Vendor) {
  const groups = new Map<string, string | undefined>();
  function visit(id: string, group?: string) {
    if (groups.has(id)) return;
    const info = graph.getModuleInfo(id);
    if (!info || info.isExternal) return;
    groups.set(id, group);
    for (const dependency of info.importedIds) visit(dependency, group);
  }

  // Leave the bootstrap graph to Rollup. Text vendor dependencies must
  // precede their consumers to avoid circular imports during evaluation.
  const ids = Array.from(graph.getModuleIds());
  for (const id of ids) {
    if (graph.getModuleInfo(id)?.isEntry) visit(id);
  }
  for (const id of ids) {
    const name = vendor(id);
    if (name === "markdown-vendor" || name === "i18n-vendor") visit(id, name);
  }
  for (const [suffix, group] of roots) {
    const root = ids.find((id) => id.replaceAll("\\", "/").endsWith(suffix));
    if (root) visit(root, group);
  }
  return groups;
}

export function withStartupChunks(vendor: Vendor, desktop: boolean) {
  // Desktop uses automatic splitting for its independent bootstrap.
  if (desktop) return undefined;
  let current: ChunkGraph | undefined;
  let groups: ReturnType<typeof groupImports>;
  return (id: string, graph: ChunkGraph) => {
    if (current !== graph) {
      groups = groupImports(graph, vendor);
      current = graph;
    }
    return vendor(id) ?? groups.get(id);
  };
}
