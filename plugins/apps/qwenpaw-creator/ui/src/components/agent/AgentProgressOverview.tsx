import {
  memo,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { message } from "antd";
import {
  ArrowUpRight,
  ChevronDown,
  Film,
  Layers3,
  ScanEye,
  AlertCircle,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { useWorkGraphStore } from "@/store/workGraphStore";
import { useCreatorTaskViewStore } from "@/store/creatorTaskViewStore";
import { useProjectSnapshotStore } from "@/store/projectSnapshotStore";
import { useFileProjectReviewStore } from "@/store/fileProjectReviewStore";
import { useExecutionAuthorizationStore } from "@/store/executionAuthorizationStore";
import { useAgentDockUiStore } from "@/store/agentDockUiStore";
import { navigateToLocator } from "@/routing/locators";
import { navigate } from "@/routing/navigation";
import {
  buildAgentProgressModel,
  type AgentProgressGroup,
  type AgentProgressItem,
  type AgentProgressPhase,
} from "@/lib/agentProgressModel";
import { reviewPendingUnits } from "./FileProjectReviewPanel";
import AgentActivityIndicator from "./AgentActivityIndicator";
import { WorkGraphManualHoldNotice } from "./WorkGraphPanel";

type ProgressFilter = "all" | AgentProgressPhase;
const filters: ProgressFilter[] = [
  "all",
  "running",
  "attention",
  "preparing",
  "completed",
];

const OVERVIEW_MIN_HEIGHT = 96;
const FEED_MIN_HEIGHT = 120;
const OVERVIEW_KEYBOARD_STEP = 16;

function overviewHeightBounds(section: HTMLElement) {
  const dock = section.closest<HTMLElement>("[data-agent-dock]");
  if (!dock || !dock.clientHeight) {
    return { min: OVERVIEW_MIN_HEIGHT, max: Number.POSITIVE_INFINITY };
  }
  // Only the dock's flex-growing children (the conversation feed) can give up
  // space, so the ceiling is the current height plus that slack.
  let slack = 0;
  for (const child of Array.from(dock.children)) {
    if (child === section) continue;
    if (Number.parseFloat(getComputedStyle(child).flexGrow) > 0) {
      slack += child.getBoundingClientRect().height;
    }
  }
  const max = section.getBoundingClientRect().height + slack - FEED_MIN_HEIGHT;
  return { min: OVERVIEW_MIN_HEIGHT, max: Math.max(OVERVIEW_MIN_HEIGHT, max) };
}

function clampOverviewHeight(
  height: number,
  bounds: { min: number; max: number },
) {
  return Math.round(Math.min(bounds.max, Math.max(bounds.min, height)));
}

function OperationRow({
  item,
  groupLabel,
  projectId,
}: {
  item: AgentProgressItem;
  groupLabel: string;
  projectId: string;
}) {
  const { t } = useTranslation();
  const dispatch = useWorkGraphStore((state) => state.dispatchNode);
  const dispatching = useWorkGraphStore((state) =>
    Boolean(item.node ? state.dispatching[item.node.id] : false),
  );
  const label = item.label.startsWith(`${groupLabel} · `)
    ? item.label.slice(groupLabel.length + 3)
    : item.label;
  const node = item.node;
  return (
    <li
      className="agent-overview-operation"
      data-phase={item.phase}
      data-node-id={node?.id}
    >
      <AgentActivityIndicator
        phase={item.phase === "preparing" ? "waiting" : item.phase}
      />
      <div className="agent-operation-copy flex-wrap">
        <div className="flex min-w-0 flex-1 items-center gap-[7px]">
          {item.locator ? (
            <button
              type="button"
              className="agent-operation-link"
              onClick={() => {
                navigateToLocator(projectId, item.locator!, {
                  description: t("progressOverview.title"),
                  ...(item.locator?.field ? { focusField: true } : {}),
                });
              }}
              title={t("progressOverview.viewObject", { name: label })}
            >
              {label}
              <ArrowUpRight aria-hidden />
            </button>
          ) : (
            <span className="agent-operation-label">{label}</span>
          )}
          <span className="agent-operation-status">
            {item.statusLabel}
            {item.progressPercent != null && item.progressPercent > 0
              ? ` · ${item.progressPercent}%`
              : ""}
          </span>
        </div>
        {item.errorText && (
          <div
            data-progress-error
            className="flex w-full min-w-0 items-center gap-1.5"
          >
            <span
              className="min-w-0 flex-1 truncate text-[11px] text-[var(--color-danger)]"
              title={item.errorText}
            >
              {item.errorText}
            </span>
            {item.errorHint === "modelConfig" ? (
              <button
                type="button"
                className="agent-work-action shrink-0"
                onClick={() => navigate("/")}
              >
                {t("progressOverview.openModelConfig")}
              </button>
            ) : node?.dispatchable ? (
              <button
                type="button"
                className="agent-work-action shrink-0"
                disabled={dispatching}
                onClick={() =>
                  void dispatch(projectId, node.id).catch(() =>
                    message.error(t("agentActivity.failureHint")),
                  )
                }
              >
                {t("progressOverview.retry")}
              </button>
            ) : null}
          </div>
        )}
      </div>
    </li>
  );
}

function WorkGroupCard({
  group,
  filter,
  projectId,
}: {
  group: AgentProgressGroup;
  filter: ProgressFilter;
  projectId: string;
}) {
  const { t } = useTranslation();
  const matching = group.items.filter(
    (item) => filter === "all" || item.phase === filter,
  );
  if (!matching.length) return null;
  const phase = group.counts.running
    ? "running"
    : group.counts.attention
    ? "attention"
    : group.counts.preparing
    ? "preparing"
    : "completed";
  const Icon =
    group.kind === "timeline"
      ? Film
      : group.kind === "source"
      ? ScanEye
      : Layers3;
  return (
    <article className="agent-overview-group" data-phase={phase}>
      <div className="agent-work-group-heading">
        <span className="agent-work-group-icon" aria-hidden>
          <Icon />
        </span>
        {group.locator ? (
          <button
            className="agent-work-group-name"
            type="button"
            onClick={() => {
              navigateToLocator(projectId, group.locator!, {
                description: t("progressOverview.title"),
              });
            }}
            title={t("progressOverview.viewObject", { name: group.label })}
          >
            {group.label}
          </button>
        ) : (
          <span className="agent-work-group-name">{group.label}</span>
        )}
        <span className="agent-work-group-count">
          {group.counts.completed}
          <span> / {group.counts.total}</span>
        </span>
      </div>
      <div
        className="agent-work-completion"
        aria-label={t("progressOverview.completedOf", {
          done: group.counts.completed,
          total: group.counts.total,
        })}
      >
        {(["completed", "running", "attention", "preparing"] as const).map(
          (phase) =>
            group.counts[phase] > 0 && (
              <span
                key={phase}
                data-phase={phase}
                style={{ flexGrow: group.counts[phase] }}
              />
            ),
        )}
      </div>
      <ul className="agent-work-operations">
        {matching.map((item) => (
          <OperationRow
            key={item.id}
            item={item}
            groupLabel={group.label}
            projectId={projectId}
          />
        ))}
      </ul>
    </article>
  );
}

function AgentProgressOverview({ projectId }: { projectId: string }) {
  const { t, i18n } = useTranslation();
  const [filter, setFilter] = useState<ProgressFilter>("all");
  const [expanded, setExpanded] = useState(true);
  const detailsId = useId();
  const sectionRef = useRef<HTMLElement | null>(null);
  const overviewHeight = useAgentDockUiStore((state) => state.overviewHeight);
  const setOverviewHeight = useAgentDockUiStore(
    (state) => state.setOverviewHeight,
  );
  const beginOverviewResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    const section = sectionRef.current;
    if (!section || event.button !== 0) return;
    event.preventDefault();
    const startY = event.clientY;
    const startHeight = section.getBoundingClientRect().height;
    const bounds = overviewHeightBounds(section);
    const onMove = (moveEvent: PointerEvent) => {
      setOverviewHeight(
        clampOverviewHeight(startHeight + (moveEvent.clientY - startY), bounds),
      );
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };
  const nudgeOverviewHeight = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const section = sectionRef.current;
    if (!section) return;
    const direction =
      event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (!direction) return;
    event.preventDefault();
    setOverviewHeight(
      clampOverviewHeight(
        section.getBoundingClientRect().height +
          direction * OVERVIEW_KEYBOARD_STEP,
        overviewHeightBounds(section),
      ),
    );
  };
  const resized = expanded && overviewHeight != null;
  const sectionStyle = resized
    ? ({ "--agent-overview-height": `${overviewHeight}px` } as CSSProperties)
    : undefined;
  const graph = useWorkGraphStore((state) =>
    state.projectId === projectId ? state.graph : null,
  );
  const taskState = useCreatorTaskViewStore();
  const project = useProjectSnapshotStore((state) =>
    state.projectId === projectId ? state.project : null,
  );
  const projectGeneration = useProjectSnapshotStore((state) =>
    state.projectId === projectId ? state.generation : null,
  );
  useEffect(() => {
    if (projectGeneration === null) return;
    const current = useWorkGraphStore.getState();
    if (
      current.projectId === projectId &&
      current.graph &&
      current.graph.generation >= projectGeneration
    )
      return;
    // Project edits can create the first production nodes without a Task
    // event. An empty graph cannot activate the existing work-graph poll,
    // so refresh once per observed Project publication to discover them.
    // The store fences overlapping requests and project switches; graph
    // responses themselves must not trigger another refresh loop.
    void current.refresh(projectId);
  }, [projectId, projectGeneration]);
  const pendingReviewUnits = useFileProjectReviewStore((state) =>
    state.projectId === projectId
      ? state.reviews.reduce(
          (count, review) =>
            count +
            (review.status === "PENDING" ? reviewPendingUnits(review) : 0),
          0,
        )
      : 0,
  );
  const pendingAuthorizations = useExecutionAuthorizationStore((state) =>
    state.projectId === projectId
      ? state.items.filter((item) => item.status === "PENDING").length
      : 0,
  );
  const model = useMemo(
    () =>
      buildAgentProgressModel({
        projectId,
        graph,
        project,
        runs: taskState.projectId === projectId ? taskState.runs : [],
        tasks: taskState.projectId === projectId ? taskState.tasks : [],
      }),
    [
      projectId,
      graph,
      project,
      taskState.projectId,
      taskState.runs,
      taskState.tasks,
      i18n.language,
    ],
  );
  useEffect(() => {
    setFilter("all");
  }, [projectId]);
  const reviewing = Math.max(
    graph?.counts?.waiting_review ?? 0,
    pendingReviewUnits,
  );
  const groups = model.groups.filter(
    (group) =>
      filter === "all" || group.items.some((item) => item.phase === filter),
  );
  const runningGroups = model.groups.filter(
    (group) => group.counts.running > 0,
  ).length;
  const activeItems = model.groups
    .flatMap((group) => group.items)
    .filter((item) => item.phase === "running")
    .sort(
      (left, right) =>
        Number(right.source === "run") - Number(left.source === "run"),
    );
  const subtitle = pendingAuthorizations
    ? t("agent.productionConfirmPending", { count: pendingAuthorizations })
    : runningGroups > 1
    ? t("progressOverview.parallelGroups", { count: runningGroups })
    : model.counts.running
    ? t("progressOverview.runningOperations", {
        count: model.counts.running,
      })
    : reviewing
    ? t("agentActivity.needsReview", { count: reviewing })
    : model.counts.attention
    ? t("agentActivity.needsAttention", {
        count: model.counts.attention,
      })
    : model.counts.completed
    ? t("progressOverview.retained", {
        count: model.counts.completed,
      })
    : model.counts.preparing
    ? t("progressOverview.upcoming", {
        count: model.counts.preparing,
      })
    : t("progressOverview.ready");
  const stats = () => (
    <div
      className="agent-progress-metrics"
      aria-label={t("progressOverview.filters")}
    >
      {filters.map((value) => (
        <button
          key={value}
          type="button"
          data-filter={value}
          aria-pressed={filter === value}
          aria-label={`${t(`progressOverview.${value}`)} ${
            value === "all" ? model.counts.total : model.counts[value]
          }`}
          onClick={() => setFilter(value)}
        >
          <strong>
            {value === "all" ? model.counts.total : model.counts[value]}
          </strong>
          <span>{t(`progressOverview.${value}`)}</span>
        </button>
      ))}
    </div>
  );
  const reviewNotice = reviewing > 0 && (
    <p className="agent-overview-review">
      <AlertCircle aria-hidden />
      {t("agentActivity.needsReview", { count: reviewing })}
      <span>{t("progressOverview.reviewBelow")}</span>
    </p>
  );
  const overview = (
    <section
      ref={sectionRef}
      data-agent-progress-overview
      data-expanded={expanded}
      data-resized={resized || undefined}
      style={sectionStyle}
      className="agent-progress-overview"
      aria-label={t("progressOverview.title")}
    >
      <button
        type="button"
        className="agent-progress-header"
        aria-expanded={expanded}
        aria-controls={detailsId}
        aria-label={t(
          expanded ? "progressOverview.collapse" : "progressOverview.expand",
        )}
        onClick={() => setExpanded((value) => !value)}
      >
        <span className="agent-progress-emblem" aria-hidden>
          <AgentActivityIndicator
            phase={
              model.counts.running
                ? "running"
                : reviewing || pendingAuthorizations || model.counts.attention
                ? "attention"
                : model.counts.total &&
                  model.counts.completed === model.counts.total
                ? "completed"
                : "waiting"
            }
          />
        </span>
        <span className="agent-progress-heading">
          <span className="agent-progress-title">
            {t("progressOverview.title")}
          </span>
          <small>{subtitle}</small>
        </span>
        <ChevronDown className="agent-progress-chevron" aria-hidden />
      </button>
      {activeItems.length > 0 && (
        <div
          data-agent-active-work
          className="shrink-0 border-t border-[var(--color-border)] bg-[var(--color-accent-soft)] px-3 py-1.5"
          role="status"
          aria-label={t("progressOverview.activeWork")}
        >
          {activeItems.slice(0, 2).map((item) => (
            <div
              key={item.id}
              className="flex min-w-0 items-center gap-1.5 text-[11px] leading-5 text-[var(--color-text-primary)]"
            >
              <AgentActivityIndicator phase="running" />
              <span
                className="truncate"
                title={`${item.label} · ${item.statusLabel}`}
              >
                {item.label} · {item.statusLabel}
              </span>
            </div>
          ))}
        </div>
      )}
      {expanded && (
        <div id={detailsId} className="agent-progress-body">
          {stats()}
          {/* The budget is a hard fuse: once it trips, every further dispatch
              fails with a non-retryable 422.  Show the water level up front
              instead of only inside the rejection message. */}
          {graph && graph.mediaCallBudget > 0 && (
            <p
              data-agent-media-budget
              data-warn={String(
                graph.mediaCalls >= graph.mediaCallBudget * 0.9,
              )}
              className="agent-progress-budget"
              title={t("workGraph.mediaCallBudgetTitle")}
            >
              {t("workGraph.mediaCalls", {
                used: graph.mediaCalls,
                budget: graph.mediaCallBudget,
              })}
            </p>
          )}
          <div className="agent-progress-details" tabIndex={0}>
            {pendingAuthorizations > 0 && (
              <p className="agent-overview-review">
                <AlertCircle aria-hidden />
                {t("agent.productionConfirmPending", {
                  count: pendingAuthorizations,
                })}
                <span>{t("progressOverview.confirmBelow")}</span>
              </p>
            )}
            {reviewNotice}
            <div className="agent-progress-groups">
              {groups.map((group) => (
                <WorkGroupCard
                  key={group.id}
                  group={group}
                  filter={filter}
                  projectId={projectId}
                />
              ))}
            </div>
            {!groups.length && (
              <p className="agent-progress-empty">
                {t(
                  model.counts.total
                    ? "progressOverview.emptyFilter"
                    : "progressOverview.empty",
                )}
              </p>
            )}
          </div>
          <div
            data-agent-overview-resize
            role="separator"
            aria-orientation="horizontal"
            aria-label={t("progressOverview.dragHeight")}
            tabIndex={0}
            title={t("progressOverview.dragHeight")}
            className="agent-progress-resize"
            onPointerDown={beginOverviewResize}
            onKeyDown={nudgeOverviewHeight}
            onDoubleClick={() => setOverviewHeight(null)}
          />
        </div>
      )}
    </section>
  );
  return (
    <>
      <WorkGraphManualHoldNotice projectId={projectId} />
      {overview}
    </>
  );
}

export default memo(AgentProgressOverview);
