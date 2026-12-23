import React from "react";
import { Button, Popover, Space } from "antd";
import { useTranslation } from "react-i18next";
import {
  ContextUsageMetrics,
  FusionUsageDial,
} from "../../../../components/ContextUsageMetrics";
import { cacheHitRate, formatPercent } from "../../../../utils/cacheUsage";
import { useTurnUsageStore } from "../../turnUsageStore";
import type { ContextUsage, TurnUsage } from "../../turnUsage";

function cacheRateFromUsage(usage: TurnUsage | null): number | null {
  if (!usage?.session_cache_observed) return null;
  return (
    usage.session_cache_hit_rate ??
    cacheHitRate(
      usage.session_cache_read_tokens || 0,
      usage.session_cache_eligible_input_tokens || 0,
    )
  );
}

function PopoverBody({
  usage,
  context,
  onCompact,
  onNew,
}: {
  usage: TurnUsage | null;
  context: ContextUsage;
  onCompact: () => void;
  onNew: () => void;
}) {
  const { t } = useTranslation();
  const contextRate = Math.max(
    0,
    Math.min(Number(context.context_usage_ratio) || 0, 100),
  );
  const cacheRate = cacheRateFromUsage(usage);
  return (
    <div style={{ width: 260, fontSize: 13, lineHeight: 1.5 }}>
      <ContextUsageMetrics
        usage={usage}
        estimatedTokens={context.estimated_tokens}
        limit={context.max_input_length}
        contextRate={contextRate}
        cacheRate={cacheRate}
      />
      <div
        style={{
          marginTop: 12,
          paddingTop: 12,
          borderTop: "1px solid rgba(0,0,0,0.06)",
        }}
      >
        <div style={{ fontSize: 12, opacity: 0.65, marginBottom: 8 }}>
          {t("chat.turnUsagePopover.manageContext")}
        </div>
        <Space size={8}>
          <Button size="small" onClick={onCompact}>
            {t("chat.turnUsagePopover.compact")}
          </Button>
          <Button size="small" onClick={onNew}>
            {t("chat.turnUsagePopover.new")}
          </Button>
        </Space>
      </div>
    </div>
  );
}

const ContextUsageIndicator: React.FC<{
  onCompact: () => void;
  onNew: () => void;
}> = ({ onCompact, onNew }) => {
  const { t } = useTranslation();
  const snapshot = useTurnUsageStore((state) => state.snapshot);

  const activeMax = useTurnUsageStore((state) => state.activeMaxInputLength);
  const maxInputLength = activeMax ?? snapshot?.context_usage?.max_input_length;
  if (!maxInputLength) return null;
  const estimatedTokens = snapshot?.context_usage?.estimated_tokens ?? 0;
  const context = {
    estimated_tokens: estimatedTokens,
    max_input_length: maxInputLength,
    context_usage_ratio: Math.min(
      100,
      (estimatedTokens / maxInputLength) * 100,
    ),
  };

  const contextRate = Math.max(
    0,
    Math.min(Number(context.context_usage_ratio) || 0, 100),
  );
  const cacheRate = cacheRateFromUsage(snapshot?.usage ?? null);

  return (
    <Popover
      trigger={["hover", "click"]}
      mouseEnterDelay={0.15}
      content={
        <PopoverBody
          usage={snapshot?.usage ?? null}
          context={context}
          onCompact={onCompact}
          onNew={onNew}
        />
      }
    >
      <button
        type="button"
        data-composer-value={formatPercent(contextRate)}
        aria-label={t("chat.turnUsagePopover.ariaLabel", {
          contextRate: formatPercent(contextRate),
          cacheRate: formatPercent(cacheRate),
        })}
        style={{
          display: "grid",
          width: 32,
          height: 32,
          padding: 4,
          placeItems: "center",
          flex: "none",
          cursor: "pointer",
          color: "inherit",
          background: "transparent",
          border: 0,
          borderRadius: 9,
        }}
      >
        <FusionUsageDial contextRate={contextRate} cacheRate={cacheRate} />
      </button>
    </Popover>
  );
};

export default ContextUsageIndicator;
