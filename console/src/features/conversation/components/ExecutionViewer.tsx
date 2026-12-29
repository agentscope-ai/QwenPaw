import {
  BookOpen,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  CirclePause,
  CircleX,
  Dot,
  Square,
  FilePenLine,
  Lightbulb,
  Search,
  SquareTerminal,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { ExecutionSummary } from "./ExecutionSummary";
import { toolRowSummary } from "./toolRowSummary";
import { SelectableText } from "./SelectableAnswer";
import { ExecutionTimingLabel } from "./ExecutionTimingLabel";
import { ExecutionNotices } from "./ExecutionNotices";
import { hasDuration, type ExecutionTiming } from "../domain/timing";
import {
  executionTurnTimingKey,
  type ExecutionRecord,
} from "../domain/executionRecord";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import {
  projectTurnOutcomes,
  type TurnOutcome,
  type ExecutionStatus,
} from "../domain/turnOutcomes";
import { getTranscriptTurnId } from "../domain/historyFragments";
import {
  isToolMessage,
  toolData,
  toolDisplayTitle,
  toolExecutionStatus,
  toolOffloadInstance,
  toolParameters,
  toolResultTiming,
  type ExecutionEntry,
} from "../domain/executionEntries";
import {
  Fragment,
  memo,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  projectProcessGroups,
  type ProcessGroup,
  type ProcessEntry,
} from "../domain/processGroups";
import { MessageContent, type OpenConversationFile } from "./MessageContent";
import {
  ToolMarkdownParser,
  createToolMarkdownParser,
} from "./plugins/toolMarkdownParser";
import { ConversationReadonlyMarkdown } from "./plugins/ConversationMarkdown";
import { stripScrollHeadlines } from "../../../pages/Chat/headlineFilter";
import type { HistoryRecord } from "../domain/history";
import type { ToolCallControlOwner } from "../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import styles from "./ExecutionViewer.module.less";

type ToolBackground = Pick<
  NonNullable<ToolCallControlOwner["background"]>,
  "subscribe" | "getTask"
>;
const noBackgroundSubscription = () => () => {};

function offloadStatus(task: ReturnType<ToolBackground["getTask"]>) {
  if (!task?.available) return "unknown";
  const { status, end_state, force_cancelled } = task.info;
  if (status === "offloaded") return "running";
  if (status !== "completed") return "unknown";
  if (force_cancelled || end_state === "interrupted") return "cancelled";
  if (end_state === "error") return "failed";
  return end_state === "success" ? "completed" : "unknown";
}

export interface ExecutionViewerProps<
  R extends ExecutionRecord = HistoryRecord,
> {
  records: readonly R[];
  renderTool?(
    entry: ExecutionEntry<R>,
    fallback: ReactNode,
    openFile?: OpenConversationFile,
  ): ReactNode;
  renderToolControls?(
    entry: ExecutionEntry<R>,
    showTitle: boolean,
    processOpen?: boolean,
  ): ReactNode;
  toolBackground?: ToolBackground;
  onPreviewToolFile?: (path: string, trigger: HTMLElement) => void;
  renderContent?(record: R, fallback: ReactNode): ReactNode;
  /** Optional presentation supplied by the main chat; read-only consumers omit it. */
  renderText?: (record: R, text: string, index: number) => ReactNode;
  onOpenFile?: (
    scope: R["scope"],
    ...args: Parameters<OpenConversationFile>
  ) => void;
  /** Only supplied when the source establishes the actual timing scope. */
  timingByMessage?: Readonly<Record<string, ExecutionTiming>>;
  timingByTurn?: Readonly<Record<string, ExecutionTiming>>;
  mainChatTurn?: { id?: string; status?: ExecutionStatus };
  /** Whole-timeline projection when this viewer renders only one message row. */
  turnOutcomes?: ReadonlyMap<string, TurnOutcome>;
}

// Keep serialization inside the mounted fallback. A plugin may replace it entirely.
const ToolArguments = memo(function ToolArguments({
  value,
}: {
  value: unknown;
}) {
  return (
    <pre>
      {typeof value === "string" ? value : JSON.stringify(value, null, 2) ?? ""}
    </pre>
  );
});

// Choose by syntax, not length, so appends keep the selected text node. Keep
// fenced code, GFM tables, links, math and lists on the rich renderer.
const ToolText = memo(function ToolText({ text }: { text: string }) {
  // Ignore timestamp-like prefixes, including a partially streamed last
  // line. Leave link destinations and reference definitions to Markdown.
  const syntax = text.startsWith("[")
    ? text.replace(/^\[(?=\d|$)[\d T:.Z-]*(?:\](?= |$)|$)/gm, "0")
    : text;
  if (
    !/^ |\n *\r?\n| {2}\r?\n/.test(text) &&
    !/[^\p{L}\p{N} ,.:;!%/|，。！？：、；（）\r\n-]/u.test(syntax) &&
    !/www\.|:\/\//i.test(text) &&
    !/^(?: {4}| {0,3}(?:[-|:]|\d+\.(?: |$)))/m.test(text)
  )
    return <pre className={styles.log}>{text}</pre>;
  return <ConversationReadonlyMarkdown>{text}</ConversationReadonlyMarkdown>;
});

function traceName(record: ExecutionRecord, t: TFunction): string {
  if (record.message.type === "reasoning")
    return t("chat.executionReasoning", "思考过程");
  if (isToolMessage(record)) {
    const name = toolData(record)?.name ?? record.message.name;
    const label = record.message.type.endsWith("_output")
      ? t("chat.toolOutput", "工具输出")
      : t("chat.toolInput", "工具输入");
    return typeof name === "string" && name.trim()
      ? `${name} · ${label}`
      : label;
  }
  if (record.message.name != null) return String(record.message.name);
  return String(record.message.type ?? record.message.role);
}

const statusLabels = {
  running: "执行中",
  completed: "已完成",
  failed: "执行失败",
  interrupted: "已中断",
  unknown: "执行结果待确认",
};

const stepIndicators = {
  running: Dot,
  completed: CircleCheck,
  failed: CircleX,
  interrupted: CirclePause,
  cancelled: Square,
  unknown: CircleHelp,
};

function traceStatus(
  record: ExecutionRecord,
): keyof typeof statusLabels | undefined {
  if (isToolMessage(record)) {
    // Keep ambiguous events independent. Envelope completion alone says
    // nothing about the outcome of an input without a matching result.
    return toolExecutionStatus(
      record.message.type.endsWith("_output")
        ? { result: record, resultData: toolData(record) }
        : { call: record },
    );
  }
  const status = record.message.status;
  // A saved thinking block has no independent execution result to confirm.
  if (
    status == null &&
    record.message.type === "reasoning" &&
    "runId" in record.scope
  )
    return undefined;
  if (status === "failed") return "failed";
  if (status === "cancelled" || status === "canceled") return "interrupted";
  if (status === "in_progress") return "running";
  return status === "completed" ? "completed" : "unknown";
}

function fileLabel(raw: unknown): string {
  const { file_path, path } = toolParameters(raw);
  const file = file_path ?? path;
  return typeof file === "string" ? file.split(/[\\/]/).pop() ?? "" : "";
}

function toolHeading(
  name: string,
  args: unknown,
  t: TFunction,
  completed: boolean,
): [LucideIcon, string] {
  switch (name) {
    case "read_file":
    case "write_file":
    case "edit_file":
    case "append_file": {
      const key = {
        read_file: "readFile",
        write_file: "writeFile",
        edit_file: "editFile",
        append_file: "appendFile",
      }[name];
      const file = fileLabel(args);
      return [
        name === "read_file" ? BookOpen : FilePenLine,
        t(file ? "tool." + key : "tool." + key + "Default", {
          file,
          defaultValue: name,
        }),
      ];
    }
    case "grep_search":
      return [Search, t("tool.grepSearchDefault", name)];
    case "glob_search":
      return [Search, t("tool.globSearchDefault", name)];
    case "execute_shell_command": {
      const intent = toolDisplayTitle(name, args);
      return [
        SquareTerminal,
        intent
          ? t(completed ? "tool.shellCompleted" : "tool.shell", {
              command: intent,
              defaultValue: intent,
            })
          : t(
              completed ? "tool.shellCompletedDefault" : "tool.shellDefault",
              name,
            ),
      ];
    }
    default:
      return [Wrench, name];
  }
}

function StepSummaryContent({
  icon: Icon,
  reasoning,
  label,
  status,
  timing,
  name,
  compactStatus,
  extra,
}: {
  extra?: ReactNode;
  icon: LucideIcon;
  reasoning?: boolean;
  label: string;
  name?: string;
  status?: keyof typeof statusLabels;
  timing?: ExecutionTiming;
  compactStatus?: ExecutionStatus;
}) {
  const { t } = useTranslation();
  const thinking = reasoning && compactStatus === "running";
  const Indicator = !thinking && compactStatus && stepIndicators[compactStatus];
  return (
    <>
      <Icon
        size={15}
        aria-hidden={thinking ? undefined : true}
        role={thinking ? "img" : undefined}
        data-state={thinking ? "running" : undefined}
        aria-label={
          thinking
            ? t("chat.toolStatus.running", statusLabels.running)
            : undefined
        }
      />
      <span className={styles.stepBody}>
        <span
          data-thinking={thinking || undefined}
          className={
            compactStatus === "running"
              ? `${styles.stepLabel} ${styles.activeStepLabel}`
              : styles.stepLabel
          }
          title={name && name !== label ? `${label} (${name})` : label}
        >
          {label}
        </span>
        {extra}
        {Indicator && compactStatus && (
          <Indicator
            className={styles.stepIndicator}
            data-state={compactStatus}
            size={14}
            role="img"
            aria-label={
              compactStatus === "cancelled"
                ? t("chat.executionSummary.cancelled", "已取消")
                : t(
                    `chat.toolStatus.${compactStatus}`,
                    statusLabels[compactStatus],
                  )
            }
          />
        )}
        {(status || hasDuration(timing)) && (
          <span className={styles.stepMeta}>
            {status && (
              <span className={styles.stepStatus}>
                {t("chat.toolStatus." + status, statusLabels[status])}
              </span>
            )}
            <ExecutionTimingLabel timing={timing} />
          </span>
        )}
      </span>
    </>
  );
}

function StepSummary(props: Parameters<typeof StepSummaryContent>[0]) {
  return (
    <summary data-status={props.compactStatus ?? props.status}>
      <StepSummaryContent {...props} />
    </summary>
  );
}

function TraceCard({
  record,
  timing,
  onOpenFile,
  compact = false,
}: {
  onOpenFile?: OpenConversationFile;
  record: ExecutionRecord;
  timing?: ExecutionTiming;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const status = traceStatus(record);
  const label = traceName(record, t);
  const reasoning = record.message.type === "reasoning";
  const content = expanded && (
    <MessageContent content={record.message.content} onOpenFile={onOpenFile} />
  );
  return (
    <details
      className={styles.trace}
      open={expanded}
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <StepSummary
        icon={reasoning ? Lightbulb : Wrench}
        reasoning={reasoning}
        label={label}
        status={compact ? undefined : status}
        compactStatus={compact ? status : undefined}
        timing={compact ? undefined : timing}
      />
      {expanded && compact && hasDuration(timing) && (
        <p className={styles.stepTiming}>
          <ExecutionTimingLabel timing={timing} />
        </p>
      )}
      {expanded && compact && <ExecutionNotices payload={record.message} />}
      {expanded && (reasoning || isToolMessage(record)) ? (
        <ToolSection label={label}>{content}</ToolSection>
      ) : (
        content
      )}
    </details>
  );
}

export function ToolSection({
  label,
  showLabel = false,
  children,
}: {
  label: string;
  showLabel?: boolean;
  children: ReactNode;
}) {
  const section = useRef<HTMLElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const [overflow, setOverflow] = useState(false);
  useLayoutEffect(() => {
    const area = section.current!;
    let height = area.clientHeight;
    let end = area.scrollHeight - height;
    const measure = () => {
      // Keep the last line in view across rotation, never follow new output
      // or pull a reader away from the middle of a tool result.
      const nextHeight = area.clientHeight;
      const nextEnd = area.scrollHeight - nextHeight;
      if (
        height !== nextHeight &&
        end > 0 &&
        nextEnd > end &&
        Math.abs(area.scrollTop - end) < 2 &&
        area.ownerDocument.activeElement === area
      )
        area.scrollTop = nextEnd;
      height = nextHeight;
      end = nextEnd;
      setOverflow(end > 0 || area.scrollWidth > area.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(area);
    observer.observe(content.current!);
    return () => observer.disconnect();
  }, []);
  const area = (
    <section
      ref={section}
      aria-label={label}
      data-code-scroll-root=""
      data-tool-scroll=""
      className={styles.toolSection}
      tabIndex={overflow ? 0 : undefined}
    >
      <div ref={content}>{children}</div>
    </section>
  );
  if (!showLabel) return area;
  return (
    <div className={styles.toolField}>
      <span aria-hidden="true">{label}</span>
      {area}
    </div>
  );
}

function ToolTrace<R extends ExecutionRecord>({
  initiallyExpanded = false,
  renderTool,
  entry,
  timing,
  onOpenFile,
  onExpandedChange,
  compact = false,
  toolBackground,
  onPreviewToolFile,
}: {
  onPreviewToolFile?: ExecutionViewerProps<R>["onPreviewToolFile"];
  onOpenFile?: OpenConversationFile;
  entry: ExecutionEntry<R>;
  renderTool?: ExecutionViewerProps<R>["renderTool"];
  initiallyExpanded?: boolean;
  timing?: ExecutionTiming;
  onExpandedChange: (open: boolean) => void;
  compact?: boolean;
  toolBackground?: ToolBackground;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(initiallyExpanded);
  const tool = entry.tool!;
  const receipt = toolOffloadInstance(tool.result);
  const id = tool.callData?.call_id ?? tool.resultData?.call_id;
  const name = tool.callData?.name ?? tool.resultData?.name;
  const task = useSyncExternalStore(
    toolBackground?.subscribe ?? noBackgroundSubscription,
    () => {
      if (typeof id !== "string" || typeof name !== "string") return;
      const candidate = toolBackground?.getTask(id, name);
      if (!receipt || candidate?.info.instance_id === receipt) return candidate;
    },
  );
  const status = receipt ? undefined : toolExecutionStatus(tool);
  const cancelled = [
    tool.resultData?.state,
    tool.resultData?.status,
    (tool.result ?? tool.call)?.message.status,
  ].some((value) => value === "cancelled" || value === "canceled");
  const detailTiming: ExecutionTiming | undefined =
    receipt || task
      ? task &&
        offloadStatus(task) === "completed" &&
        Number.isFinite(task.info.started_at) &&
        Number.isFinite(task.info.elapsed) &&
        task.info.elapsed >= 0
        ? { source: "server", durationMs: task.info.elapsed * 1000 }
        : undefined
      : timing;
  const parser = useMemo(
    () => (status === "completed" ? createToolMarkdownParser() : undefined),
    [status],
  );
  const label = String(
    tool.callData?.name ??
      tool.resultData?.name ??
      t("chat.executionTool", "工具"),
  );
  const result = tool.result;
  const args = tool.callData?.arguments;
  const [icon, heading] = useMemo(
    () => toolHeading(label, args, t, status === "completed"),
    [label, args, t, status],
  );
  const row = useMemo(
    () =>
      compact && onPreviewToolFile
        ? toolRowSummary(
            label,
            args,
            tool.resultData?.output,
            status === "completed",
            t,
          )
        : undefined,
    [
      compact,
      onPreviewToolFile,
      label,
      args,
      tool.resultData?.output,
      status,
      t,
    ],
  );
  const path = row?.path;
  const fallback = (
    <>
      {tool.call ? (
        <ToolSection showLabel label={t("chat.toolInput", "工具输入")}>
          <ToolArguments value={args} />
        </ToolSection>
      ) : (
        <p>{t("chat.toolInputMissing", "当前历史窗口未包含工具输入")}</p>
      )}
      {result ? (
        <ToolSection showLabel label={t("chat.toolOutput", "工具输出")}>
          <div className={styles.toolOutput}>
            <MessageContent
              content={tool.resultData?.output}
              renderText={(text, index) => (
                <SelectableText
                  messageId={result.key}
                  contentIndex={index}
                  source={text}
                >
                  <ToolMarkdownParser.Provider value={parser}>
                    <ToolText text={text} />
                  </ToolMarkdownParser.Provider>
                </SelectableText>
              )}
              onOpenFile={onOpenFile}
            />
          </div>
        </ToolSection>
      ) : (
        <p>{t("chat.toolOutputMissing", "尚未取得工具结果")}</p>
      )}
    </>
  );
  return (
    <details
      className={styles.trace}
      open={expanded}
      data-background-instance={
        task?.available ? task.info.instance_id : undefined
      }
      onToggle={(event) => {
        const open = event.currentTarget.open;
        if (open === expanded) return;
        setExpanded(open);
        onExpandedChange(open);
      }}
    >
      <StepSummary
        icon={icon}
        name={label}
        label={row?.title || heading}
        extra={
          <>
            {path && onPreviewToolFile && (
              <button
                type="button"
                className={styles.previewLink}
                aria-label={heading + " " + t("files.preview")}
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  onPreviewToolFile(path, event.currentTarget);
                }}
              >
                {t("files.preview")}
              </button>
            )}
            {row?.badge && (
              <span className={styles.toolBadge} title={row.badge}>
                {row.badge}
              </span>
            )}
          </>
        }
        status={compact ? undefined : status}
        compactStatus={
          compact
            ? receipt || task
              ? offloadStatus(task)
              : cancelled
              ? "cancelled"
              : status
            : undefined
        }
        timing={compact || receipt ? undefined : timing}
      />
      {expanded && (
        <>
          {compact && hasDuration(detailTiming) && (
            <p className={styles.stepTiming}>
              <ExecutionTimingLabel timing={detailTiming} />
            </p>
          )}
          {compact && result && <ExecutionNotices payload={result.message} />}
          {renderTool ? renderTool(entry, fallback, onOpenFile) : fallback}
        </>
      )}
    </details>
  );
}

function processSegmentTiming<R extends ExecutionRecord>(
  group: ProcessGroup<R>,
  timings: ExecutionViewerProps<R>["timingByMessage"],
): ExecutionTiming | undefined {
  const observed = (entry: ProcessEntry<R>) =>
    timings?.[entry.tool?.result?.key ?? entry.records[0].key] ??
    timings?.[entry.key];
  if (group.entries.length === 1) {
    const entry = group.entries[0];
    return toolResultTiming(entry.tool?.result) ?? observed(entry);
  }
  let first = Infinity;
  let last = -Infinity;
  for (const entry of group.entries) {
    const timing = observed(entry);
    if (
      !hasDuration(timing) ||
      timing.source !== "local-observation" ||
      timing.observingSinceMs !== undefined ||
      timing.observedFromMs === undefined ||
      !Number.isFinite(timing.observedFromMs)
    )
      return;
    first = Math.min(first, timing.observedFromMs);
    last = Math.max(last, timing.observedFromMs + timing.durationMs);
  }
  return { source: "local-observation", durationMs: last - first };
}

function ProcessSummary<R extends ExecutionRecord>({
  group,
  timing,
  renderEntry,
  renderToolControls,
  toolBackground,
}: {
  group: ProcessGroup<R>;
  timing?: ExecutionTiming;
  toolBackground?: ToolBackground;
  renderEntry: (
    entry: ProcessEntry<R>,
    size: number,
    inlineControls: boolean,
  ) => ReactNode;
  renderToolControls?: ExecutionViewerProps<R>["renderToolControls"];
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [mounted, setMounted] = useState(false);
  const steps = group.entries;
  const first = steps[0];
  const tool = first.tool;
  const instance = toolOffloadInstance(tool?.result ?? first.records[0]);
  const id = tool?.callData?.call_id;
  const name = tool?.callData?.name;
  const task = useSyncExternalStore(
    (instance && toolBackground?.subscribe) || noBackgroundSubscription,
    () => {
      if (!instance || typeof id !== "string" || typeof name !== "string")
        return;
      const candidate = toolBackground?.getTask(id, name);
      if (candidate?.info.instance_id === instance) return candidate;
    },
  );
  const status = instance
    ? offloadStatus(task)
    : tool
    ? toolExecutionStatus(tool)
    : traceStatus(first.records[0]);
  const info = task?.info;
  let summaryTiming = timing;
  if (instance) {
    summaryTiming =
      status === "completed" &&
      info &&
      Number.isFinite(info.started_at) &&
      Number.isFinite(info.elapsed) &&
      info.elapsed >= 0
        ? { source: "server", durationMs: info.elapsed * 1000 }
        : undefined;
  }
  const inbox = "runId" in first.records[0].scope;
  const attention =
    !inbox && (instance || status !== "completed") ? status : undefined;
  const inboxStatuses = inbox
    ? new Set(
        steps.map((entry) =>
          entry.tool
            ? toolExecutionStatus(entry.tool)
            : traceStatus(entry.records[0]),
        ),
      )
    : undefined;
  const inboxAttention = (
    ["running", "failed", "interrupted", "unknown"] as const
  ).filter((status) => inboxStatuses?.has(status));
  const label = tool
    ? String(
        tool.callData?.name ??
          tool.resultData?.name ??
          t("chat.executionTool", "工具"),
      )
    : traceName(first.records[0], t);
  const [icon, heading] = tool
    ? toolHeading(label, tool.callData?.arguments, t, false)
    : [
        first.records[0].message.type === "reasoning" ? Lightbulb : Wrench,
        label,
      ];
  // Only grouped, completed steps move controls into their individual rows.
  const inlineControls = expanded && steps.length > 1;
  const details = (
    <details
      className={attention ? styles.trace : styles.process}
      open={expanded}
      onToggle={(event) => {
        // A nested tool detail must not change the outer group's disclosure state.
        if (event.target !== event.currentTarget) return;
        setExpanded(event.currentTarget.open);
        if (event.currentTarget.open) setMounted(true);
      }}
    >
      <summary data-status={attention}>
        {attention ? (
          <>
            <StepSummaryContent icon={icon} label={heading} name={label} />
            <ExecutionSummary
              status={
                attention === "interrupted" &&
                ["cancelled", "canceled"].includes(
                  String(
                    tool?.resultData?.state ??
                      tool?.resultData?.status ??
                      (tool?.result ?? first.records[0]).message.status,
                  ),
                )
                  ? "cancelled"
                  : attention
              }
              timing={summaryTiming}
            />
          </>
        ) : !inbox ? (
          <ExecutionSummary
            status={status ?? "unknown"}
            timing={summaryTiming}
          />
        ) : (
          <span className={styles.processLabel}>
            {hasDuration(timing) && (
              <span>
                {timing.source === "server" && (
                  <>{t("chat.executionElapsed", "用时")} </>
                )}
                <ExecutionTimingLabel timing={timing} />
              </span>
            )}
            <span>
              {t("chat.executionProcess", "执行过程")} · {steps.length}
            </span>
            {inboxAttention.map((state) => (
              <span key={state} data-status={state}>
                {state === "failed" && inboxAttention.length > 1
                  ? t("chat.executionStepFailed", "有步骤失败")
                  : t(`chat.toolStatus.${state}`, statusLabels[state])}
              </span>
            ))}
          </span>
        )}
        {!inbox && (
          <ChevronRight
            className={styles.executionChevron}
            size={14}
            aria-hidden="true"
          />
        )}
      </summary>
      {mounted && (
        <div className={styles.processContent}>
          {steps.map((entry) =>
            renderEntry(entry, steps.length, inlineControls),
          )}
        </div>
      )}
    </details>
  );
  if (!renderToolControls) return details;
  return (
    <div className={styles.toolRow}>
      {details}
      {!inlineControls &&
        steps.map((entry) => (
          <Fragment key={entry.viewKey ?? entry.key}>
            {renderToolControls(entry, !expanded)}
          </Fragment>
        ))}
    </div>
  );
}

function TurnProcess({
  status = "unknown",
  timing,
  children,
}: {
  status?: ExecutionStatus;
  timing?: ExecutionTiming;
  children: (open: boolean, visited: boolean) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [visited, setVisited] = useState(false);
  return (
    <details
      className={styles.process}
      open={open}
      data-turn-process=""
      onToggle={(event) => {
        if (event.target !== event.currentTarget) return;
        const details = event.currentTarget;
        setOpen(details.open);
        if (details.open) setVisited(true);
        else if (details.contains(details.ownerDocument.activeElement))
          details.querySelector("summary")?.focus({ preventScroll: true });
      }}
    >
      <summary>
        <ExecutionSummary
          status={status}
          timing={timing}
          showStatusIcon={false}
        />
        <ChevronRight
          className={styles.executionChevron}
          size={14}
          aria-hidden="true"
        />
      </summary>
      <div className={styles.processContent}>{children(open, visited)}</div>
    </details>
  );
}

/** Controlled presentation only: no runtime, SDK context, or execution commands. */
export function ExecutionViewer<R extends ExecutionRecord = HistoryRecord>({
  records,
  timingByMessage,
  timingByTurn,
  mainChatTurn,
  onPreviewToolFile,
  onOpenFile,
  renderText,
  renderTool,
  renderToolControls,
  toolBackground,
  renderContent,
  turnOutcomes,
}: ExecutionViewerProps<R>) {
  const { t } = useTranslation();
  const outcomes = useMemo(
    () => turnOutcomes ?? projectTurnOutcomes(records),
    [turnOutcomes, records],
  );
  const committed = useRef<readonly ProcessGroup<R>[]>([]);
  const toolDisclosure = useRef(new Map<string, boolean>());
  const groups = useMemo(
    () => projectProcessGroups(records, committed.current),
    [records],
  );
  useLayoutEffect(() => {
    committed.current = groups;
  }, [groups]);
  const renderEntry = (
    entry: ProcessEntry<R>,
    processSize = 0,
    inlineControls = false,
    compact = false,
    processOpen?: boolean,
  ) => {
    const openFile: OpenConversationFile | undefined = onOpenFile
      ? (file, trigger) => onOpenFile(entry.records[0].scope, file, trigger)
      : undefined;
    if (entry.tool) {
      const key = entry.viewKey ?? entry.key;
      const trace = (
        <ToolTrace
          key={`tool:${key}`}
          entry={entry}
          initiallyExpanded={
            toolDisclosure.current.get(key) ?? (!compact && processSize === 1)
          }
          onExpandedChange={(open) => toolDisclosure.current.set(key, open)}
          compact={compact}
          toolBackground={compact ? toolBackground : undefined}
          onPreviewToolFile={onPreviewToolFile}
          renderTool={renderTool}
          onOpenFile={openFile}
          timing={
            toolResultTiming(entry.tool.result) ??
            timingByMessage?.[entry.tool.result?.key ?? ""] ??
            timingByMessage?.[entry.key]
          }
        />
      );
      return renderToolControls && (compact || processSize > 1) ? (
        <div key={`tool:${key}`} className={styles.toolRow}>
          {trace}
          {inlineControls && renderToolControls(entry, false, processOpen)}
        </div>
      ) : (
        trace
      );
    }
    const record = entry.records[0];
    const type = record.message.type;
    const isTextMessage =
      ["user", "assistant", "system"].includes(record.message.role) &&
      (type === undefined || type === "message");
    const content = (
      <>
        <MessageContent
          foldable={!!renderText && !("runId" in record.scope)}
          user={record.message.role === "user"}
          referenceScope={
            record.message.role === "user" ? record.scope : undefined
          }
          content={record.message.content}
          onOpenFile={openFile}
          renderText={(text, index) => {
            const visible =
              record.message.role === "assistant"
                ? stripScrollHeadlines(text)
                : text;
            return renderText ? (
              renderText(record, visible, index)
            ) : (
              <MessageContent content={visible} />
            );
          }}
        />
      </>
    );
    const instruction =
      record.message.role === "user" &&
      (record.message.metadata as Record<string, unknown> | undefined)
        ?.input_kind === "steer";
    return isTextMessage ? (
      <article
        key={record.key}
        data-role={record.message.role}
        data-conversation-anchor={instruction ? record.key : undefined}
        data-conversation-user={instruction ? record.key : undefined}
      >
        {!processSize && <ExecutionNotices payload={record.message} />}
        {instruction && (
          <small className={styles.steerLabel}>
            {t("chat.steer.inputLabel", "追加输入")}
          </small>
        )}
        {renderContent ? renderContent(record, content) : content}
      </article>
    ) : (
      <TraceCard
        key={record.key}
        record={record}
        onOpenFile={openFile}
        timing={toolResultTiming(record) ?? timingByMessage?.[record.key]}
        compact={compact}
      />
    );
  };
  if (mainChatTurn) {
    const belongs = (group: ProcessGroup<R>) =>
      mainChatTurn.id &&
      group.records.every(
        ({ message }) => getTranscriptTurnId(message) === mainChatTurn.id,
      );
    const isAssistantText = (group: ProcessGroup<R>) => {
      if (group.process || !belongs(group)) return false;
      const { role, type, content } = group.records[0].message;
      return (
        role === "assistant" &&
        (type === undefined || type === "message") &&
        (typeof content === "string"
          ? Boolean(content.trim())
          : Array.isArray(content) &&
            content.some(
              (block) =>
                block?.type === "text" &&
                typeof block.text === "string" &&
                block.text.trim(),
            ))
      );
    };
    let finalIndex = -1;
    groups.forEach((group, index) => {
      if (isAssistantText(group)) finalIndex = index;
    });
    const turnGroups = groups.some((group) => group.process && belongs(group))
      ? groups.filter((group, index) => {
          if (group.process) return belongs(group);
          const { status, content } = group.records[0].message;
          return (
            index < finalIndex &&
            isAssistantText(group) &&
            !["created", "in_progress", "failed"].includes(String(status)) &&
            (typeof content === "string" ||
              (Array.isArray(content) &&
                content.every((block) => block?.type === "text")))
          );
        })
      : [];
    const turnSet = new Set(turnGroups);
    const renderProcess = (
      members: readonly ProcessGroup<R>[],
      key: string,
      owned: boolean,
    ) => (
      <TurnProcess
        key={key}
        status={owned ? mainChatTurn.status : undefined}
        timing={
          owned && mainChatTurn.id
            ? timingByTurn?.[
                executionTurnTimingKey(records[0].scope, mainChatTurn.id)
              ]
            : undefined
        }
      >
        {(open, visited) =>
          members.flatMap((group) => {
            if (!group.process)
              return visited
                ? [renderEntry(group.entries[0], 0, false, true)]
                : [];
            const span =
              group.entries.length > 1
                ? processSegmentTiming(group, timingByMessage)
                : undefined;
            const tools = group.entries.map((entry) =>
              renderEntry(entry, group.entries.length, true, true, open),
            );
            if (hasDuration(span))
              tools.push(
                <p key={`span:${group.key}`} className={styles.stepTiming}>
                  <ExecutionTimingLabel timing={span} />
                </p>,
              );
            return tools;
          })
        }
      </TurnProcess>
    );
    return (
      <div className={styles.viewer}>
        {groups.map((group) => {
          if (turnSet.has(group))
            return group === turnGroups[0]
              ? renderProcess(turnGroups, "turn-process", true)
              : null;
          if (group.process)
            return renderProcess([group], `unowned:${group.key}`, false);
          const first = group.entries[0];
          const outcome = outcomes.get(first.records[0].key);
          return (
            <Fragment key={group.key}>
              {renderEntry(first)}
              {outcome && !turnGroups.length && (
                <p role="status">
                  {outcome === "canceled"
                    ? t("chat.executionTurnCanceled", "本轮已取消")
                    : t("chat.executionTurnFailed", "本轮执行失败")}
                </p>
              )}
            </Fragment>
          );
        })}
      </div>
    );
  }
  // Inline media can split a turn into several disclosures. Its duration
  // belongs to the entire turn, never to each individual segment.
  const timedTurns = new Set<string>();
  const turnTiming = (group: ProcessGroup<R>) => {
    if (!group.turnId || !timingByTurn) return;
    const key = executionTurnTimingKey(group.records[0].scope, group.turnId);
    if (timedTurns.has(key)) return;
    timedTurns.add(key);
    return timingByTurn[key];
  };
  return (
    <div className={styles.viewer}>
      {groups.map((group) => {
        const first = group.entries[0];
        return (
          <Fragment
            key={`${group.process ? "process" : "message"}:${group.key}`}
          >
            {group.process ? (
              <ProcessSummary
                group={group}
                timing={
                  toolOffloadInstance(first.tool?.result ?? first.records[0])
                    ? undefined
                    : turnTiming(group)
                }
                renderEntry={renderEntry}
                renderToolControls={renderToolControls}
                toolBackground={toolBackground}
              />
            ) : (
              renderEntry(first)
            )}
            {group.records.map((record) => {
              const outcome = outcomes.get(record.key);
              return (
                <Fragment key={record.key}>
                  {group.process && (
                    <ExecutionNotices payload={record.message} />
                  )}
                  {outcome && (
                    <p role="status">
                      {outcome === "canceled"
                        ? t("chat.executionTurnCanceled", "本轮已取消")
                        : t("chat.executionTurnFailed", "本轮执行失败")}
                    </p>
                  )}
                </Fragment>
              );
            })}
          </Fragment>
        );
      })}
    </div>
  );
}
