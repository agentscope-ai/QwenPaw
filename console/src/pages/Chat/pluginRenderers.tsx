import React from "react";
import { PluginSlotBoundary } from "../../plugins/registry/PluginSlotBoundary";
import type { ChatListSnapshot } from "../../plugins/registry/chatExtensions";
import type {
  ChatCardItem,
  ChatToolRendererItem,
} from "../../plugins/registry/types";
import { withGenericFallback } from "../../components/Chat/ToolCards/adapters/v1Adapter";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyToolRenderer = React.FC<any>;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyCardComponent = React.ComponentType<any>;

/**
 * Cache wrapped plugin components by the plugin's original React component
 * identity so wrapper function references stay stable across host re-renders
 * and unrelated extension registry mutations.
 *
 * Keying the outer WeakMap on the original component avoids leaking memory
 * when a plugin unloads or replaces its renderer.
 */
const wrappedComponentCache = new WeakMap<
  AnyCardComponent,
  Map<string, AnyToolRenderer>
>();

export function wrapPluginComponent<Props extends object>(
  pluginId: string,
  slot: string,
  Component: React.FC<Props>,
): React.FC<Props> {
  let bySlot = wrappedComponentCache.get(Component);
  if (!bySlot) {
    bySlot = new Map();
    wrappedComponentCache.set(Component, bySlot);
  }
  const key = `${pluginId}\0${slot}`;
  const cached = bySlot.get(key);
  if (cached) {
    return cached as React.FC<Props>;
  }
  const Wrapped: React.FC<Props> = (props) => (
    <PluginSlotBoundary slot={slot} pluginId={pluginId}>
      <Component {...props} />
    </PluginSlotBoundary>
  );
  Wrapped.displayName = `PluginSlot(${pluginId}:${slot})`;
  bySlot.set(key, Wrapped);
  return Wrapped;
}

export function buildCustomToolRenderConfig(
  toolRenderConfig: Record<string, AnyToolRenderer>,
  pluginEntries: ChatListSnapshot["customToolRender"],
): Record<string, AnyToolRenderer> {
  const pluginToolRenderers: Record<string, ChatToolRendererItem["render"]> =
    {};
  for (const e of pluginEntries) {
    pluginToolRenderers[e.item.toolName] = wrapPluginComponent(
      e.pluginId,
      `customToolRender:${e.item.toolName}`,
      e.item.render,
    );
  }
  return withGenericFallback({
    ...toolRenderConfig,
    ...pluginToolRenderers,
  });
}

export function buildChatCards(
  baseCards: Record<string, AnyCardComponent>,
  pluginEntries: ChatListSnapshot["cards"],
): Record<string, AnyCardComponent> {
  const pluginCards: Record<string, ChatCardItem["render"]> = {};
  for (const e of pluginEntries) {
    pluginCards[e.item.cardName] = wrapPluginComponent(
      e.pluginId,
      `cards:${e.item.cardName}`,
      e.item.render,
    );
  }
  return {
    ...baseCards,
    ...pluginCards,
  };
}
