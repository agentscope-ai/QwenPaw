import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Popover } from "@agentscope-ai/design";
import { Empty, Tag, Tooltip } from "antd";
import { useIsMobile } from "@/hooks/useIsMobile";
import { ChevronRight, GitBranch, GitCommitHorizontal } from "lucide-react";
import { FixedSizeList, type ListChildComponentProps } from "react-window";
import { useTranslation } from "react-i18next";
import type { CheckpointNode } from "@/api/types/checkpoints";
import type { GraphRow } from "./graphLayout";
import styles from "./index.module.less";

const ROW_HEIGHT = 58;
const TOUCH_ROW_HEIGHT = 66;
const LANE_GAP = 18;
const LANE_START = 15;
const COLORS = [
  "#3178c6",
  "#2d8a68",
  "#b26a1b",
  "#8b5fbf",
  "#c34f67",
  "#3b8793",
];

function stableColor(value: string): string {
  let hash = 0;
  for (let i = 0; i < value.length; i++)
    hash = (hash * 31 + value.charCodeAt(i)) | 0;
  return COLORS[Math.abs(hash) % COLORS.length];
}

function useElementSize<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const update = () =>
      setSize({ width: element.clientWidth, height: element.clientHeight });
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return { ref, size };
}

interface Detail {
  ref: string;
  content: ReactNode;
  dismiss: () => void;
}
interface RowData {
  compact: boolean;
  laneGap: number;
  rows: GraphRow[];
  graphWidth: number;
  selectedCommit: string | null;
  onSelect: (node: CheckpointNode, trigger: HTMLButtonElement) => void;
  detail?: Detail;
  colors: Map<string, string>;
  locale: string;
  labels: Record<string, string>;
}

function GraphLines({
  row,
  width,
  laneGap,
  compact,
  colors,
}: {
  row: GraphRow;
  width: number;
  laneGap: number;
  compact: boolean;
  colors: Map<string, string>;
}) {
  const x = (lane: number) => LANE_START + lane * laneGap;
  const height = compact ? TOUCH_ROW_HEIGHT : ROW_HEIGHT;
  const center = height / 2;
  const nodeColor = stableColor(row.node.session_key);
  return (
    <svg
      className={styles.graphSvg}
      width={width}
      height={height}
      aria-hidden="true"
    >
      {row.lanesBefore.map(
        (commit, lane) =>
          commit && (
            <line
              key={`top-${lane}`}
              x1={x(lane)}
              y1={0}
              x2={x(lane)}
              y2={center}
              stroke={colors.get(commit) ?? nodeColor}
            />
          ),
      )}
      {row.lanesAfter.map(
        (commit, lane) =>
          commit && (
            <line
              key={`bottom-${lane}`}
              x1={x(lane)}
              y1={center}
              x2={x(lane)}
              y2={height}
              stroke={colors.get(commit) ?? nodeColor}
            />
          ),
      )}
      {row.parentLane !== null && row.parentLane !== row.lane && (
        <path
          d={`M ${x(row.lane)} ${center} C ${x(row.lane)} ${center + 13}, ${x(
            row.parentLane,
          )} ${center + 13}, ${x(row.parentLane)} ${height}`}
          stroke={nodeColor}
          fill="none"
        />
      )}
      {row.node.is_head && (
        <circle
          className={styles.headHalo}
          cx={x(row.lane)}
          cy={center}
          r={9}
          fill="none"
          stroke={nodeColor}
        />
      )}
      {row.node.kind === "snap" ? (
        <rect
          className={styles.snapshotNode}
          x={x(row.lane) - 5}
          y={center - 5}
          width={10}
          height={10}
          rx={1}
          fill={nodeColor}
        />
      ) : (
        <circle
          cx={x(row.lane)}
          cy={center}
          r={row.node.kind === "pre-restore" ? 5.5 : 4.5}
          fill={
            row.node.kind === "pre-restore"
              ? "var(--checkpoint-surface)"
              : nodeColor
          }
          stroke={nodeColor}
          strokeWidth={row.node.kind === "pre-restore" ? 2.5 : 2}
        />
      )}
    </svg>
  );
}

function VirtualRow({ index, style, data }: ListChildComponentProps<RowData>) {
  const {
    compact,
    rows,
    graphWidth,
    selectedCommit,
    onSelect,
    colors,
    locale,
    labels,
  } = data;
  const { t } = useTranslation();
  const row = rows[index];
  const node = row.node;
  const title = node.query || node.name || node.subject;
  const kindLabel = labels[node.kind] ?? node.kind;
  const session = node.session_title || node.session_id || node.session_key;
  const status = node.is_head
    ? t("checkpoints.current")
    : !node.session_id
    ? t("checkpoints.readOnly")
    : "";
  const detail = data.detail?.ref === node.ref ? data.detail : undefined;
  const body = useRef<HTMLDivElement>(null);
  const trigger = (
    <button
      type="button"
      className={`${styles.graphRow} ${
        selectedCommit === node.commit ? styles.selectedRow : ""
      }`}
      style={style}
      aria-expanded={!!detail}
      aria-haspopup="dialog"
      onClick={(event) => {
        if (!detail) onSelect(node, event.currentTarget);
      }}
      onKeyDown={(event) => {
        if (!detail || compact) return;
        if (event.key === "Escape") detail.dismiss();
        if (event.key === "Tab" && !event.shiftKey) {
          const first =
            body.current?.querySelector<HTMLButtonElement>("button:enabled");
          if (first) {
            event.preventDefault();
            first.focus();
          }
        }
      }}
      aria-label={[
        title,
        kindLabel,
        node.channel,
        session,
        node.sha || node.commit.slice(0, 12),
        status,
        t("checkpoints.details"),
      ]
        .filter(Boolean)
        .join(", ")}
    >
      <div className={styles.graphCell} style={{ width: graphWidth }}>
        <GraphLines
          laneGap={data.laneGap}
          compact={compact}
          row={row}
          width={graphWidth}
          colors={colors}
        />
      </div>
      <div className={styles.messageCell}>
        <span className={styles.messageTitle}>{title}</span>
        <span className={styles.messageMeta}>
          {compact ? (
            <>
              {kindLabel} · {session}
            </>
          ) : (
            <>
              {node.channel} · {session}
            </>
          )}
        </span>
      </div>
      {!compact && (
        <div className={styles.kindCell}>
          <Tag
            bordered={false}
            className={`${styles.kindTag} ${
              styles[`kind_${node.kind.replace("-", "_")}`]
            }`}
          >
            {kindLabel}
          </Tag>
          {status && (
            <span className={styles.headTag}>
              {node.is_head && <GitBranch size={11} />}
              {status}
            </span>
          )}
        </div>
      )}
      <Tooltip title={node.commit} mouseEnterDelay={0.5}>
        <code className={styles.shaCell}>{node.sha}</code>
      </Tooltip>
      <div className={styles.timeGroup}>
        {compact && status && <span>{status}</span>}
        <time
          className={styles.timeCell}
          dateTime={new Date(node.timestamp_ms).toISOString()}
        >
          {new Intl.DateTimeFormat(locale, {
            month: "short",
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
          }).format(node.timestamp_ms)}
        </time>
      </div>
      <ChevronRight aria-hidden size={16} className={styles.arrow} />
    </button>
  );
  if (compact) return trigger;
  return (
    <Popover
      trigger="click"
      placement="bottom"
      open={!!detail}
      onOpenChange={(visible) => {
        if (!visible) detail?.dismiss();
      }}
      content={
        detail && (
          <div
            role="dialog"
            aria-label={t("checkpoints.details")}
            className={styles.popover}
            ref={body}
            onKeyDown={(event) => {
              if (event.key === "Escape") detail.dismiss();
            }}
          >
            {detail.content}
          </div>
        )
      }
    >
      {trigger}
    </Popover>
  );
}

interface CheckpointGraphProps {
  rows: GraphRow[];
  laneCount: number;
  selectedCommit: string | null;
  onSelect: (node: CheckpointNode, trigger: HTMLButtonElement) => void;
  detail?: Detail;
  emptyDescription: string;
}

export function CheckpointGraph({
  rows,
  laneCount,
  selectedCommit,
  onSelect,
  detail,
  emptyDescription,
}: CheckpointGraphProps) {
  const { t, i18n } = useTranslation();
  const { ref, size } = useElementSize<HTMLDivElement>();
  const compact = useIsMobile();
  const graphWidth = compact
    ? Math.min(58, LANE_START * 2 + (laneCount - 1) * 14)
    : Math.max(72, Math.min(224, LANE_START * 2 + laneCount * LANE_GAP));
  const colors = useMemo(
    () =>
      new Map(
        rows.map(({ node }) => [node.commit, stableColor(node.session_key)]),
      ),
    [rows],
  );
  const labels = useMemo(
    () => ({
      auto: t("checkpoints.kind.auto"),
      snap: t("checkpoints.kind.snapshot"),
      "pre-restore": t("checkpoints.kind.safety"),
      sha: t("checkpoints.kind.commit"),
    }),
    [t],
  );
  const data = useMemo<RowData>(
    () => ({
      laneGap: Math.min(
        compact ? 14 : LANE_GAP,
        (graphWidth - 2 * LANE_START) / Math.max(laneCount - 1, 1),
      ),
      compact,
      rows,
      graphWidth,
      selectedCommit,
      detail,
      onSelect,
      colors,
      locale: i18n.resolvedLanguage || "en",
      labels,
    }),
    [
      laneCount,
      compact,
      rows,
      graphWidth,
      selectedCommit,
      detail,
      onSelect,
      colors,
      i18n.resolvedLanguage,
      labels,
    ],
  );

  return (
    <div className={styles.graphPanel}>
      {!compact && rows.length > 0 && (
        <div className={styles.graphHeader}>
          <span style={{ width: graphWidth }}>
            <GitCommitHorizontal size={15} /> {t("checkpoints.graph")}
          </span>
          <span className={styles.messageHeader}>
            {t("checkpoints.checkpoint")}
          </span>
          <span>{t("checkpoints.type")}</span>
          <span>{t("checkpoints.commit")}</span>
          <span>{t("checkpoints.createdAt")}</span>
        </div>
      )}
      <div
        ref={ref}
        className={styles.graphBody}
        onScrollCapture={(event) => {
          if (!compact && event.target === ref.current?.firstElementChild)
            detail?.dismiss();
        }}
      >
        {!rows.length ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={emptyDescription}
            className={styles.emptyState}
          />
        ) : size.width > 0 && size.height > 0 ? (
          <FixedSizeList
            height={size.height}
            width={size.width}
            itemCount={rows.length}
            itemSize={compact ? TOUCH_ROW_HEIGHT : ROW_HEIGHT}
            itemData={data}
            itemKey={(index, itemData) => itemData.rows[index].node.ref}
            overscanCount={8}
          >
            {VirtualRow}
          </FixedSizeList>
        ) : null}
      </div>
    </div>
  );
}
