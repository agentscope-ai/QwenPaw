import { SearchField } from "@/components/interaction/SearchField";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import { Chips } from "@/components/extensions/ExtensionFilters";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, Tooltip } from "@agentscope-ai/design";
import { Button as AntButton, Dropdown } from "antd";
import { Check, RefreshCw, Folder, ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useMarketSearch } from "./useMarketSearch";
import { useAgentStore } from "../../../stores/agentStore";
import { findActive } from "./useMarketInstall";
import type {
  InstallTarget,
  MarketInstallController,
} from "./useMarketInstall";
import type { MarketResult } from "../../../api/modules/market";
import { ResultCard, DetailDrawer, EmptyState } from "./components";
import styles from "./index.module.less";

function getCardKey(item: MarketResult) {
  return JSON.stringify([item.source, item.slug, item.version]);
}

export { InstallQueuePanel } from "./components/InstallQueuePanel";

const ProviderSelect = memo(function ProviderSelect({
  providers,
  selectedKeys,
  onSelect,
}: {
  providers: {
    key: string;
    label: string;
    available: boolean;
    reason?: string | null;
  }[];
  selectedKeys: Set<string>;
  onSelect: (keys: string[]) => void;
}) {
  const { t } = useTranslation();
  const availableKeys = useMemo(
    () => providers.filter((provider) => provider.available).map((p) => p.key),
    [providers],
  );
  const value = [...selectedKeys].filter((key) => availableKeys.includes(key));
  const all = value.length > 0 && value.length === availableKeys.length;
  const summary =
    all && value.length > 1
      ? t("market.allSources")
      : value.length === 1
      ? providers.find((p) => p.key === value[0])?.label
      : value.length
      ? t("market.sourceCount", { count: value.length })
      : t("market.chooseSource");
  const [open, setOpen] = useState(false);
  return (
    <Dropdown
      trigger={["click"]}
      open={open}
      onOpenChange={setOpen}
      autoFocus
      menu={{
        selectable: true,
        multiple: true,
        selectedKeys: value,
        items: [
          {
            key: "__all",
            label: t("market.allSources"),
            disabled: all || !availableKeys.length,
          },
          { type: "divider" },
          ...providers.map((provider) => ({
            key: provider.key,
            disabled:
              !provider.available ||
              (value.length === 1 && value[0] === provider.key),
            label: (
              <span className={styles.option}>
                {provider.available ? (
                  provider.label
                ) : (
                  <Tooltip
                    title={provider.reason || t("market.providerUnavailable")}
                  >
                    <span>{provider.label}</span>
                  </Tooltip>
                )}
                {value.includes(provider.key) && <Check size={15} />}
              </span>
            ),
          })),
        ],
        onClick: ({ key }) => {
          if (key === "__all") onSelect(availableKeys);
          else if (!value.includes(key)) onSelect([...value, key]);
          else if (value.length > 1) onSelect(value.filter((v) => v !== key));
        },
      }}
    >
      <AntButton
        className={styles.providerSelect}
        aria-expanded={open}
        aria-haspopup="menu"
        aria-label={t("market.sources") + " · " + summary}
      >
        <span title={summary}>{summary}</span>
        <ChevronDown size={14} />
      </AntButton>
    </Dropdown>
  );
});

function LoadMoreSentinel({ onVisible }: { onVisible: () => void }) {
  const { t } = useTranslation();
  const nodeRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const node = nodeRef.current;
    if (!node) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) onVisible();
      },
      { rootMargin: "200px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [onVisible]);
  return (
    <div ref={nodeRef} className={styles.sentinel}>
      {t("common.loading")}
    </div>
  );
}

/**
 * Embeddable market browser. The host page fixes the install destination:
 * Skills page saves into the current agent's workspace, Skill Pool page
 * imports into the pool.
 */
export function MarketPanel({
  installTarget,
  install,
}: {
  installTarget: InstallTarget;
  install: MarketInstallController;
}) {
  const { t } = useTranslation();
  const market = useMarketSearch();
  const searchFailed = market.globalError !== null || market.errors.length > 0;
  const refresh = useRef<HTMLButtonElement>(null);
  const retryOrigin = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const origin = retryOrigin.current;
    if (!origin || market.loading) return;
    retryOrigin.current = null;
    // The retry button disappears on success. Never steal an intervening edit.
    if (
      !searchFailed &&
      !origin.isConnected &&
      document.activeElement === document.body
    ) {
      refresh.current?.focus({ preventScroll: true });
    }
  }, [market.loading, searchFailed]);
  // Only show names from the catalog. Failure bodies may contain diagnostics.
  const failedSources = market.providers
    .filter((p) => market.errors.some((error) => error.provider === p.key))
    .map((p) => p.label);
  const agents = useAgentStore((state) => state.agents);
  const refreshAgents = useAgentStore((state) => state.refreshAgents);
  useEffect(() => {
    // Compact shells can omit the agent picker. Reuse the store's in-flight request.
    if (installTarget === "workspace" && !agents.length) {
      void refreshAgents().catch(() =>
        console.warn("Market agent names unavailable; showing IDs"),
      );
    }
  }, [installTarget, agents.length, refreshAgents]);
  const name = agents.find((a) => a.id === install.selectedAgent)?.name?.trim();
  const agentLabel =
    name &&
    agents.some(
      (a) => a.id !== install.selectedAgent && a.name?.trim() === name,
    )
      ? `${name} (${install.selectedAgent})`
      : name;
  const target =
    installTarget === "pool"
      ? t("nav.skillPool")
      : t("market.workspace", { agent: agentLabel || install.selectedAgent });
  const actionLabel =
    installTarget === "pool" ? t("market.import") : t("market.install");
  const actionWithTarget =
    installTarget === "pool"
      ? t("market.importTo", { target })
      : t("market.installTo", { target });
  const progress = (item: MarketResult) => {
    const task = findActive(
      install.queue,
      item,
      installTarget,
      install.selectedAgent,
    );
    if (!task) return;
    return task.status === "cancelling"
      ? t("market.cancelling")
      : t(`market.status.${task.status}`);
  };
  const duplicates = useMemo(() => {
    const seen = new Set<string>(),
      duplicate = new Set<string>();
    for (const item of market.results) {
      const key = JSON.stringify([item.source, item.name]);
      if (seen.has(key)) duplicate.add(key);
      seen.add(key);
    }
    return duplicate;
  }, [market.results]);
  const [detailItem, setDetailItem] = useState<MarketResult | null>(null);

  useEffect(() => {
    if (
      detailItem &&
      !market.providers.some((p) => p.key === detailItem.source)
    ) {
      setDetailItem(null);
    }
  }, [detailItem, market.providers]);

  const onInstall = useCallback(
    (item: MarketResult) => {
      install.enqueue([item], installTarget, agentLabel);
    },
    [install, installTarget, agentLabel],
  );

  const opener = useRef<HTMLElement | null>(null);
  const locating = useRef<string | null>(null);
  const restoreFocus = useCallback(() => {
    const row = locating.current
      ? Array.from(document.querySelectorAll<HTMLElement>("[data-task]")).find(
          (node) => node.dataset.task === locating.current,
        )
      : null;
    (row || opener.current)?.focus({ preventScroll: true });
    locating.current = null;
  }, []);
  // Stable callbacks for DetailDrawer
  const detailItemRef = useRef(detailItem);
  detailItemRef.current = detailItem;

  const handleDetailInstall = useCallback(() => {
    const current = detailItemRef.current;
    if (current) {
      locating.current =
        findActive(install.queue, current, installTarget, install.selectedAgent)
          ?.id ?? null;
      onInstall(current);
      setDetailItem(null);
    }
  }, [onInstall, install, installTarget]);

  const handleDetailClose = useCallback(() => {
    setDetailItem(null);
  }, []);

  const browseHintLabel = useMemo(() => {
    if (market.query.trim() || market.category) return "";
    return market.providers
      .filter(
        (p) =>
          p.available &&
          !p.supports_browse &&
          market.selectedProviderKeys.has(p.key),
      )
      .map((p) => p.label)
      .join(", ");
  }, [
    market.query,
    market.category,
    market.providers,
    market.selectedProviderKeys,
  ]);

  return (
    <div className={styles.marketPage}>
      <div className={`${styles.content} ${layout.xframe}`}>
        <div className={layout.skillTop}>
          <span className={layout.dest}>
            <Folder size={15} />
            {actionWithTarget}
          </span>
          <div className={layout.skillFilters}>
            <SearchField
              mode="instant"
              label={t("market.searchPlaceholder")}
              className={layout.skillInput}
              placeholder={t("market.searchShort")}
              value={market.query}
              onChange={market.setQuery}
            />
            <div className={`${styles.providerActions} ${layout.providerPair}`}>
              <ProviderSelect
                providers={market.providers}
                selectedKeys={market.selectedProviderKeys}
                onSelect={market.setSelectedProviders}
              />
              <AntButton
                type="default"
                ref={refresh}
                className={styles.refreshButton}
                icon={<RefreshCw size={14} />}
                onClick={market.refresh}
                disabled={market.loading}
                aria-label={t("common.refresh")}
                title={t("common.refresh")}
              />
            </div>
          </div>
        </div>
        <Chips
          labels={[
            t("market.categoryAll"),
            ...market.categories.map((c) => c.label),
          ]}
          active={
            market.categories.findIndex((c) => c.id === market.category) + 1
          }
          count={
            market.loading || searchFailed || !market.selectedProviderKeys.size
              ? null
              : market.totalCount
          }
          onChange={(i) =>
            market.setCategory(i ? market.categories[i - 1].id : "")
          }
        />
        {browseHintLabel && (
          <div className={styles.browseHint}>
            {t("market.browseHint", { providers: browseHintLabel })}
          </div>
        )}

        {searchFailed && (
          <div className={styles.errorRow} role="alert">
            <span>
              {market.globalError === null && failedSources.length
                ? t("market.sourceFailed", {
                    sources: failedSources.join(", "),
                  })
                : t("market.searchFailed")}
            </span>
            <Button
              onClick={(event) => {
                retryOrigin.current = event.currentTarget;
                market.retry();
              }}
              loading={market.loading}
            >
              {t("market.retry")}
            </Button>
          </div>
        )}

        {market.results.length === 0 && searchFailed ? null : market.loading &&
          market.results.length === 0 ? (
          <EmptyState text={t("common.loading")} />
        ) : market.providersLoaded && market.providers.length === 0 ? (
          <EmptyState text={t("market.noHubs")} />
        ) : market.results.length === 0 ? (
          <EmptyState
            text={t(
              market.selectedProviderKeys.size
                ? "market.noResults"
                : "market.chooseSource",
            )}
          />
        ) : (
          <div className={`${styles.resultsGrid} ${layout.matrix}`}>
            {market.results.map((item) => (
              <ResultCard
                key={getCardKey(item)}
                item={item}
                progress={progress(item)}
                actionLabel={actionLabel}
                actionWithTarget={actionWithTarget}
                ambiguous={duplicates.has(
                  JSON.stringify([item.source, item.name]),
                )}
                onInstall={() => onInstall(item)}
                onOpenDetail={(button) => {
                  opener.current = button;
                  setDetailItem(item);
                }}
              />
            ))}
          </div>
        )}
        {market.globalError === null &&
          (market.hasMore || (!searchFailed && market.results.length > 0)) && (
            <div className={styles.loadMoreRow}>
              {market.hasMore && market.autoLoadBlocked ? (
                <Button onClick={market.loadMore} loading={market.loading}>
                  {t("market.loadMore")}
                </Button>
              ) : market.hasMore ? (
                <LoadMoreSentinel
                  key={market.results.length}
                  onVisible={market.autoLoadMore}
                />
              ) : (
                <span className={styles.noMoreText}>
                  {t("market.noMoreResults")}
                </span>
              )}
            </div>
          )}
      </div>

      <DetailDrawer
        item={detailItem}
        actionWithTarget={actionWithTarget}
        progress={detailItem ? progress(detailItem) : undefined}
        onInstall={handleDetailInstall}
        onClose={handleDetailClose}
        onCloseFocus={restoreFocus}
      />
    </div>
  );
}
