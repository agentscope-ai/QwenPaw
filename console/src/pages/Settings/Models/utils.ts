import type { TFunction } from "i18next";
import type { ProviderInfo } from "../../../api/types/provider";

/** Determine if a provider has valid credentials configured. */
export function getIsConfigured(provider: ProviderInfo): boolean {
  if (provider.enabled === false) return false;
  if (provider.id === "openai-chatgpt") return !!provider.oauth_connected;
  if (provider.id === "qwenpaw-local") return true;
  if (provider.is_custom && provider.base_url) return true;
  if (provider.require_api_key === false) return true;
  if (provider.require_api_key && provider.api_key) return true;
  return false;
}

export function countConfiguredProviders(providers: ProviderInfo[]): number {
  return providers.filter(getIsConfigured).length;
}

export interface ProviderGroup {
  groupKey: string;
  groupName: string;
  providers: ProviderInfo[];
}

/**
 * Split providers into grouped (same brand) and ungrouped lists.
 */
export function groupProviders(providers: ProviderInfo[]): {
  grouped: ProviderGroup[];
  ungrouped: ProviderInfo[];
} {
  const groupMap = new Map<string, ProviderGroup>();
  const ungrouped: ProviderInfo[] = [];

  for (const p of providers) {
    if (p.provider_group) {
      const existing = groupMap.get(p.provider_group);
      if (existing) {
        existing.providers.push(p);
      } else {
        groupMap.set(p.provider_group, {
          groupKey: p.provider_group,
          groupName: p.provider_group_name || p.provider_group,
          providers: [p],
        });
      }
    } else {
      ungrouped.push(p);
    }
  }

  const grouped: ProviderGroup[] = [];
  for (const g of groupMap.values()) {
    if (g.providers.length >= 2) {
      grouped.push(g);
    } else {
      ungrouped.push(...g.providers);
    }
  }

  return { grouped, ungrouped };
}

const KNOWN_VARIANTS = new Set([
  "dashscope",
  "chatgpt",
  "chat_completions",
  "responses",
  "open_platform",
  "open_platform_cn",
  "open_platform_intl",
  "coding_plan",
  "coding_plan_cn",
  "coding_plan_intl",
  "token_plan",
  "token_plan_intl",
  "china",
  "international",
]);

export function variantLabel(p: ProviderInfo, t: TFunction) {
  const key = p.id === "openai-chatgpt" ? "chatgpt" : p.provider_variant;
  return key && KNOWN_VARIANTS.has(key)
    ? t(`models.providerVariants.${key}`)
    : key || p.name;
}

export function matchesConnection(
  p: ProviderInfo,
  query: string,
  t: TFunction,
) {
  const term = query.trim().toLowerCase();
  return (
    !term ||
    [
      p.name,
      p.provider_group_name,
      p.provider_variant,
      variantLabel(p, t),
    ].some((value) => value?.toLowerCase().includes(term))
  );
}
