import { useTranslation } from "react-i18next";
import { formatCompact } from "../utils/formatNumber";
import { formatPercent } from "../utils/cacheUsage";
import type { TurnUsage } from "../utils/turnUsageSnapshot";

const DIAL_SIZE = 24;
const DIAL_CENTER = DIAL_SIZE / 2;
const CONTEXT_RADIUS = 10.5;
const CONTEXT_CIRCUMFERENCE = 2 * Math.PI * CONTEXT_RADIUS;

function contextRingColor(ratio: number): string {
  if (ratio >= 90) return "#cf1322";
  if (ratio >= 75) return "#d48806";
  return "#66756d";
}

function cacheDialColors(rate: number | null): {
  fill: string;
  text: string;
} {
  if (rate === null || rate <= 0) {
    return { fill: "rgba(102, 117, 109, 0.10)", text: "#7f8983" };
  }
  return { fill: "rgba(39, 139, 89, 0.12)", text: "#278b59" };
}

function cacheDialText(rate: number | null): string {
  if (rate === null) return "–";
  if (rate >= 100) return "100";
  return `${Math.floor(Math.max(rate, 0))}`;
}

export function FusionUsageDial({
  contextRate,
  cacheRate,
}: {
  contextRate: number;
  cacheRate: number | null;
}) {
  const context = Math.max(0, Math.min(contextRate, 100));
  const cacheColors = cacheDialColors(cacheRate);
  const cacheText = cacheDialText(cacheRate);
  return (
    <svg
      width={DIAL_SIZE}
      height={DIAL_SIZE}
      viewBox={`0 0 ${DIAL_SIZE} ${DIAL_SIZE}`}
      aria-hidden
    >
      <circle
        cx={DIAL_CENTER}
        cy={DIAL_CENTER}
        r={CONTEXT_RADIUS}
        fill="none"
        stroke="currentColor"
        strokeOpacity={0.14}
        strokeWidth={2}
      />
      <circle
        cx={DIAL_CENTER}
        cy={DIAL_CENTER}
        r={CONTEXT_RADIUS}
        fill="none"
        stroke={contextRingColor(context)}
        strokeWidth={2}
        strokeDasharray={`${CONTEXT_CIRCUMFERENCE} ${CONTEXT_CIRCUMFERENCE}`}
        strokeDashoffset={CONTEXT_CIRCUMFERENCE * (1 - context / 100)}
        strokeLinecap="round"
        transform={`rotate(-90 ${DIAL_CENTER} ${DIAL_CENTER})`}
      />
      <circle
        cx={DIAL_CENTER}
        cy={DIAL_CENTER}
        r={6.5}
        fill={cacheColors.fill}
      />
      <text
        x={DIAL_CENTER}
        y={DIAL_CENTER}
        dy="0.32em"
        fill={cacheColors.text}
        fontSize={cacheText.length > 2 ? 6.2 : 7.4}
        fontWeight={700}
        textAnchor="middle"
      >
        {cacheText}
      </text>
    </svg>
  );
}

function MetricRow({
  name,
  position,
  detail,
  value,
  valueColor,
}: {
  name: string;
  position: string;
  detail: string;
  value: string;
  valueColor?: string;
}) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1fr auto",
        gap: 12,
        alignItems: "baseline",
      }}
    >
      <div>
        <div style={{ fontWeight: 600 }}>{name}</div>
        <div style={{ opacity: 0.68, fontSize: 12, marginTop: 2 }}>
          {position} · {detail}
        </div>
      </div>
      <div
        style={{
          color: valueColor,
          fontSize: 15,
          fontWeight: 700,
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {value}
      </div>
    </div>
  );
}

export function ContextUsageMetrics({
  usage,
  estimatedTokens,
  limit,
  contextRate,
  cacheRate,
}: {
  usage?: TurnUsage | null;
  estimatedTokens?: number;
  limit?: number | null;
  contextRate: number | null;
  cacheRate: number | null;
}) {
  const { t } = useTranslation();
  return (
    <>
      <MetricRow
        name={t("chat.turnUsagePopover.contextLabel")}
        position={t("chat.turnUsagePopover.outerRing")}
        detail={`${
          estimatedTokens != null &&
          Number.isFinite(estimatedTokens) &&
          estimatedTokens >= 0
            ? formatCompact(estimatedTokens)
            : "—"
        } / ${
          limit && limit > 0 && Number.isFinite(limit)
            ? formatCompact(limit)
            : "—"
        }`}
        value={formatPercent(contextRate)}
      />
      <div
        style={{
          marginTop: 12,
          paddingTop: 12,
          borderTop: "1px solid rgba(0,0,0,0.06)",
        }}
      >
        <MetricRow
          name={t("chat.turnUsagePopover.cacheLabel")}
          position={t("chat.turnUsagePopover.centerValue")}
          detail={
            usage?.session_cache_observed
              ? t("chat.turnUsagePopover.cacheTokens", {
                  readTok: formatCompact(usage.session_cache_read_tokens || 0),
                  inputTok: formatCompact(
                    usage.session_cache_eligible_input_tokens || 0,
                  ),
                })
              : t("chat.turnUsagePopover.cacheNotReported")
          }
          value={formatPercent(cacheRate)}
          valueColor={
            cacheRate !== null && cacheRate > 0 ? "#278b59" : undefined
          }
        />
      </div>
    </>
  );
}
