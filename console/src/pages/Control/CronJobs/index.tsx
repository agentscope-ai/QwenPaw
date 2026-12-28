import actionPaint from "@/styles/primaryAction.module.less";
import {
  type MouseEvent,
  useContext,
  useState,
  useEffect,
  useRef,
  useMemo,
  useCallback,
  useId,
} from "react";
import { Button, Card, Form, Table } from "@agentscope-ai/design";
import {
  Plus,
  PanelsTopLeft,
  X,
  Calendar as CalendarOutlined,
  List as UnorderedListOutlined,
} from "lucide-react";
import dayjs from "dayjs";
import { ConfigProvider, Pagination, Segmented, Spin } from "antd";
import { motion, useReducedMotion } from "motion/react";
import { SharedModal } from "@/components/interaction/SharedModal";
import timezone from "dayjs/plugin/timezone";
import utc from "dayjs/plugin/utc";
import type {
  CronDispatchTargetItem,
  CronJobExecutionRecord,
  CronJobSpecOutput,
} from "../../../api/types";
import {
  Commands,
  Identity,
  StateControl,
  type ColumnHandlers,
} from "./components/columns";
import { JobAction, type Decision } from "./components/JobAction";
import {
  requiresCronLocalProjectMapping,
  getCronLocalProjectDir,
} from "@/api/types";
import { useAgentStore } from "@/stores/agentStore";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import {
  createColumns,
  JobDrawer,
  TemplatePickerModal,
  useCronJobs,
  DEFAULT_FORM_VALUES,
} from "./components";
import {
  parseCron,
  serializeCron,
  type CronParts,
} from "./components/parseCron";
import type { EditorValues as JobFormValues } from "./components/editorSummary";
import type { Conversation } from "./components/conversations";
import { JobCalendar } from "./components/JobCalendar";
import { HistoryList } from "./components/HistoryList";
import { getCalendarDays, parseAtInTimezone } from "./calendar";
import { PageHeader } from "@/components/PageHeader";
import { ScheduleSummary } from "./components/ScheduleSummary";
import styles from "./index.module.less";

type CronJob = CronJobSpecOutput;
type OneTimeCronJob = CronJob & {
  schedule: {
    type: "once";
    run_at: string;
    timezone?: string;
    repeat_every_days?: number;
    repeat_end_type?: "never" | "until" | "count";
    repeat_until?: string;
    repeat_count?: number;
  };
};
const PAGE_SIZE = 10;
// The toolbar shares its outer width with the table (two 1px borders).
const TABLE_MIN_WIDTH = 840;
const COMPACT_ACTIONS_MAX_WIDTH = 540;
type CronViewMode = "list" | "calendar";
type ScheduleTypeFilter = "all" | "cron" | "once";
type OneTimeJobEvent = {
  job: OneTimeCronJob;
  runAtInUserTimezone: dayjs.Dayjs;
};

dayjs.extend(utc);
dayjs.extend(timezone);

function CronJobsPage() {
  const { t } = useTranslation();
  const templateSurfaceId = useId();
  const reducedMotion = useReducedMotion();
  const {
    jobs,
    loading,
    loadFailed,
    fetchJobs,
    createJob,
    updateJob,
    deleteJob,
    toggleEnabled,
    executeNow,
    identityFailed,
    identityLoading,
    retryIdentity,
    promoteImportedJob,
    pending = new Map<string, string>(),
    uncertain = new Map<string, number>(),
  } = useCronJobs();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editingJob, setEditingJob] = useState<CronJob | null>(null);
  const [saving, setSaving] = useState(false);
  const drawerSession = useRef(0);
  const drawerOpener = useRef<HTMLElement | null>(null);
  const [templateModalOpen, setTemplateModalOpen] = useState(false);
  const [viewMode, setViewMode] = useState<CronViewMode>("list");
  const activeView = useRef<HTMLButtonElement>(null);

  const toolbar = useRef<HTMLDivElement>(null);
  const [listWidth, setListWidth] = useState<number>();
  const narrowList = listWidth !== undefined && listWidth < TABLE_MIN_WIDTH + 2;
  const [page, setPage] = useState(1);
  useEffect(() => {
    if (!toolbar.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setListWidth(entry.contentRect.width);
    });
    observer.observe(toolbar.current);
    return () => observer.disconnect();
  }, []);
  const [isMobile, setIsMobile] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 768px)");
    setIsMobile(mq.matches);
    const handler = (e: MediaQueryListEvent) => setIsMobile(e.matches);
    mq.addEventListener("change", handler);
    return () => mq.removeEventListener("change", handler);
  }, []);
  const [scheduleTypeFilter, setScheduleTypeFilter] =
    useState<ScheduleTypeFilter>("all");
  // An explicit month is a civil date, independent of the timezone request.
  const [browsedMonth, setBrowsedMonth] = useState<string>();
  const [fromTemplate, setFromTemplate] = useState(false);
  const followUp = useRef<CronJob | null>(null);
  const historyOpener = useRef<HTMLElement | null>(null);
  const [historyModalOpen, setHistoryModalOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyRecords, setHistoryRecords] = useState<
    CronJobExecutionRecord[]
  >([]);
  const [historyJob, setHistoryJob] = useState<CronJob | null>(null);
  const [historyFailed, setHistoryFailed] = useState(false);
  const historyRegion = useRef<HTMLDivElement>(null);
  const historyRequest = useRef(0);
  const [userTimezone, setUserTimezone] = useState("UTC");
  const calendarMonth = useMemo(
    () =>
      browsedMonth
        ? dayjs.tz(browsedMonth, userTimezone)
        : dayjs().tz(userTimezone),
    [browsedMonth, userTimezone],
  );
  const [form] = Form.useForm<CronJob>();
  const userTimezoneRef = useRef("UTC");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [targetItems, setTargetItems] = useState<CronDispatchTargetItem[]>([]);
  const [targetChannels, setTargetChannels] = useState<string[]>(["console"]);
  const targetRequest = useRef(0);
  const [chatState, setChatState] = useState<"loading" | "ready" | "failed">(
    "ready",
  );
  const [targetsFailed, setTargetsFailed] = useState(false);
  const [targetsLoading, setTargetsLoading] = useState(false);

  const isOneTimeJob = (job: CronJob): job is OneTimeCronJob =>
    job.schedule?.type === "once" && typeof job.schedule?.run_at === "string";

  useEffect(() => {
    let current = true;
    api
      .getUserTimezone()
      .then((res) => {
        if (current && res.timezone) {
          // Reject an invalid zone before publishing it to the calendar.
          dayjs().tz(res.timezone);
          userTimezoneRef.current = res.timezone;
          setUserTimezone(res.timezone);
        }
      })
      .catch((err) => console.error("Failed to fetch user timezone:", err));
    return () => {
      current = false;
    };
  }, []);

  const loadDispatchTargets = useCallback(async (withNames = true) => {
    const request = ++targetRequest.current;
    setTargetsLoading(true);
    setTargetsFailed(false);
    setChatState(withNames ? "loading" : "ready");
    if (withNames) {
      // Routes and archive metadata arrive independently. Never offer a
      // raw session ID while its archive status is still being resolved.
      void api
        .listChats()
        .then((chats) => {
          if (request !== targetRequest.current) return;
          setConversations(
            chats.map(
              ({
                id,
                name,
                channel,
                user_id,
                session_id,
                archived,
                archived_at,
              }) => ({
                id,
                name,
                channel,
                user_id,
                session_id,
                archived: archived ?? Boolean(archived_at),
              }),
            ),
          );
          setChatState("ready");
        })
        .catch(() => {
          if (request !== targetRequest.current) return;
          setConversations([]);
          setChatState("failed");
        });
    }
    try {
      const res = await api.listCronDispatchTargets();
      if (request !== targetRequest.current) return;
      setTargetItems(res?.items || []);
      setTargetChannels(res?.channels?.length ? res.channels : ["console"]);
    } catch (error) {
      if (request !== targetRequest.current) return;
      setTargetsFailed(true);
      console.error("Failed to fetch cron dispatch targets", error);
      setTargetItems([]);
      setTargetChannels(["console"]);
    } finally {
      if (request === targetRequest.current) setTargetsLoading(false);
    }
  }, []);

  const hasJobs = jobs.length > 0;
  useEffect(() => {
    void loadDispatchTargets(hasJobs);
  }, [loadDispatchTargets, hasJobs]);

  const handleCreate = () => {
    drawerOpener.current = document.activeElement as HTMLElement;
    drawerSession.current += 1;
    setSaving(false);
    setEditingJob(null);
    form.resetFields();
    form.setFieldsValue({
      ...DEFAULT_FORM_VALUES,
      schedule: {
        ...DEFAULT_FORM_VALUES.schedule,
        timezone: userTimezoneRef.current,
      },
    });
    setDrawerOpen(true);
  };

  const handleOpenTemplateModal = () => {
    drawerOpener.current = document.activeElement as HTMLElement;
    setTemplateModalOpen(true);
  };

  const handleUseTemplate = (templateValues: Record<string, unknown>) => {
    drawerSession.current += 1;
    setSaving(false);
    setTemplateModalOpen(false);
    setFromTemplate(true);
    setEditingJob(null);
    form.resetFields();
    form.setFieldsValue({
      ...DEFAULT_FORM_VALUES,
      schedule: {
        ...DEFAULT_FORM_VALUES.schedule,
        timezone: userTimezoneRef.current,
      },
      ...templateValues,
    });
    setDrawerOpen(true);
  };

  const handleEdit = (job: CronJob) => {
    drawerOpener.current = document.activeElement as HTMLElement;
    drawerSession.current += 1;
    setSaving(false);
    setEditingJob(job);

    const formValues: JobFormValues = {
      ...job,
      request: {
        ...job.request,
        model_slot_override:
          job.request?.model_slot_override ??
          job.request?.request_context?.model_slot_override ??
          null,
        input: job.request?.input
          ? JSON.stringify(job.request.input, null, 2)
          : "",
      },
      scheduleType: job.schedule?.type || "cron",
    };

    if (job.schedule?.type === "once") {
      formValues.onceRunAt = job.schedule.run_at
        ? dayjs(job.schedule.run_at)
        : null;
      formValues.onceRepeatEnabled = Boolean(job.schedule.repeat_every_days);
      formValues.onceRepeatEveryDays = job.schedule.repeat_every_days || 1;
      formValues.onceRepeatEndType = job.schedule.repeat_end_type || "never";
      formValues.onceRepeatUntil = job.schedule.repeat_until
        ? dayjs(job.schedule.repeat_until)
        : null;
      formValues.onceRepeatCount = job.schedule.repeat_count || 2;
    } else {
      // Parse cron expression to form fields
      const cronParts = parseCron(job.schedule?.cron || "0 9 * * *");
      formValues.cronType = cronParts.type;
      formValues.cronInterval = cronParts.intervalMinutes ?? 5;
      formValues.cronMonthDay = cronParts.dayOfMonth ?? 1;

      // Set time picker value
      if (["daily", "weekly", "monthly"].includes(cronParts.type)) {
        const h = cronParts.hour ?? 9;
        const m = cronParts.minute ?? 0;
        formValues.cronTime = dayjs().hour(h).minute(m);
      }

      // Set days of week
      if (cronParts.type === "weekly" && cronParts.daysOfWeek) {
        formValues.cronDaysOfWeek = cronParts.daysOfWeek;
      }

      // Set custom cron
      if (cronParts.type === "custom" && cronParts.rawCron) {
        formValues.cronCustom = cronParts.rawCron;
      }
    }

    form.resetFields();
    form.setFieldsValue(
      formValues as Parameters<typeof form.setFieldsValue>[0],
    );
    setDrawerOpen(true);
  };

  const [decision, setDecision] = useState<Decision | null>(null);
  const [notes, setNotes] = useState(new Map<string, string>());
  const actionOpener = useRef<HTMLElement | null>(null);
  const activeDecision = useRef<Decision | null>(null);
  function note(id: string, text?: string) {
    setNotes((prev) => {
      const next = new Map(prev);
      if (text) next.set(id, text);
      else next.delete(id);
      return next;
    });
  }
  function ask(next: Decision, opener = document.activeElement as HTMLElement) {
    if (pending.has(next.job.id)) return;
    actionOpener.current = opener;
    if (next.again) next.previous = uncertain.get(next.job.id);
    activeDecision.current = next;
    setDecision(next);
  }
  function dismiss(fallback?: string) {
    activeDecision.current = null;
    setDecision(null);
    const trigger = actionOpener.current;
    requestAnimationFrame(() => {
      if (document.activeElement !== document.body) return;
      const focus = fallback
        ? document.querySelector<HTMLElement>(fallback)
        : trigger;
      (focus?.isConnected ? focus : activeView.current)?.focus();
    });
  }
  const handleToggleEnabled = async (job: CronJob) => {
    if (pending.has(job.id)) return;
    note(job.id);
    if (!(await toggleEnabled(job))) note(job.id, "rollback");
  };
  const submitting = useRef(new Set<string>());
  async function accept(current: Decision) {
    const { job, kind, again } = current;
    const id = job.id;
    if (pending.has(id) || submitting.current.has(id)) return;
    submitting.current.add(id);
    try {
      const ok =
        kind === "run"
          ? await (again ? executeNow(id, true) : executeNow(id))
          : kind === "review"
          ? await promoteImportedJob(id)
          : await deleteJob(id);
      const error =
        kind === "run"
          ? "rejected"
          : kind === "review"
          ? "reviewFailed"
          : "deleteFailed";
      note(id, ok ? undefined : error);
      if (activeDecision.current !== current) return;
      if (!ok) {
        const failed = { ...current, error };
        activeDecision.current = failed;
        setDecision(failed);
        return;
      }
      if (kind === "delete") {
        const i = filteredListJobs.findIndex((j) => j.id === id);
        const neighbour = filteredListJobs[i + 1] ?? filteredListJobs[i - 1];
        dismiss(
          neighbour
            ? '[data-job-edit="' + CSS.escape(neighbour.id) + '"]'
            : "[data-empty-action]",
        );
      } else
        dismiss(
          kind === "review"
            ? '[data-job-switch="' + CSS.escape(id) + '"]'
            : undefined,
        );
    } finally {
      submitting.current.delete(id);
    }
  }
  useEffect(() => {
    if (
      decision?.kind === "run" &&
      uncertain.has(decision.job.id) &&
      uncertain.get(decision.job.id) !== decision.previous
    )
      dismiss();
  }, [decision, uncertain]);

  const handleDrawerClose = (saved = false) => {
    drawerSession.current += 1;
    setSaving(false);
    setDrawerOpen(false);
    if (fromTemplate && !saved) setTemplateModalOpen(true);
    setFromTemplate(false);
    if (isMobile && (!fromTemplate || saved)) {
      const opener = drawerOpener.current;
      requestAnimationFrame(() => {
        if (document.activeElement === document.body) {
          (opener?.isConnected ? opener : activeView.current)?.focus();
        }
      });
    }
    setEditingJob(null);
  };

  const handleViewHistory = async (job: CronJob) => {
    if (!historyModalOpen)
      historyOpener.current = document.activeElement as HTMLElement;
    const request = ++historyRequest.current;
    setHistoryJob(job);
    setHistoryFailed(false);
    setHistoryModalOpen(true);

    setHistoryLoading(true);
    try {
      const records = await api.getCronJobHistory(job.id);
      if (request === historyRequest.current) setHistoryRecords(records || []);
    } catch (error) {
      if (request !== historyRequest.current) return;
      setHistoryFailed(true);
      console.error("Failed to fetch cron history", error);
      setHistoryRecords([]);
    } finally {
      if (request === historyRequest.current) setHistoryLoading(false);
    }
  };

  const handleSubmit = async (values: JobFormValues) => {
    const sessionId = drawerSession.current;
    let schedule: CronJob["schedule"] = values.schedule;
    if ((values.scheduleType || "cron") === "once") {
      const onceRepeatEnabled = Boolean(values.onceRepeatEnabled);
      const repeatEndType = values.onceRepeatEndType || "never";
      schedule = {
        type: "once",
        run_at: values.onceRunAt
          ? dayjs(values.onceRunAt).format("YYYY-MM-DDTHH:mm:00")
          : "",
        timezone: values.schedule?.timezone || userTimezoneRef.current,
        repeat_every_days: onceRepeatEnabled
          ? Number(values.onceRepeatEveryDays || 1)
          : undefined,
        repeat_end_type: onceRepeatEnabled ? repeatEndType : undefined,
        repeat_until:
          onceRepeatEnabled &&
          repeatEndType === "until" &&
          values.onceRepeatUntil
            ? dayjs(values.onceRepeatUntil).format("YYYY-MM-DDTHH:mm:00")
            : undefined,
        repeat_count:
          onceRepeatEnabled && repeatEndType === "count"
            ? Number(values.onceRepeatCount || 1)
            : undefined,
      };
    } else {
      const cronParts: CronParts = {
        type: values.cronType || "daily",
        intervalMinutes: values.cronInterval ?? 5,
        dayOfMonth: values.cronMonthDay ?? 1,
      };

      if (["daily", "weekly", "monthly"].includes(values.cronType || "daily")) {
        if (values.cronTime) {
          cronParts.hour = values.cronTime.hour();
          cronParts.minute = values.cronTime.minute();
        }
      }

      if (values.cronType === "weekly" && values.cronDaysOfWeek) {
        cronParts.daysOfWeek = values.cronDaysOfWeek;
      }

      if (values.cronType === "custom" && values.cronCustom) {
        cronParts.rawCron = values.cronCustom;
      }

      schedule = {
        ...values.schedule,
        type: "cron",
        cron: serializeCron(cronParts),
      };
    }

    const processedValues = {
      ...values,
      schedule,
    };
    delete processedValues.scheduleType;
    delete processedValues.onceRunAt;
    delete processedValues.onceRepeatEnabled;
    delete processedValues.onceRepeatEveryDays;
    delete processedValues.onceRepeatEndType;
    delete processedValues.onceRepeatUntil;
    delete processedValues.onceRepeatCount;
    delete processedValues.cronType;
    delete processedValues.cronTime;
    delete processedValues.cronDaysOfWeek;
    delete processedValues.cronCustom;
    delete processedValues.cronInterval;
    delete processedValues.cronMonthDay;

    if (processedValues.task_type === "text") {
      // Remove request object entirely for text tasks
      delete processedValues.request;
    } else if (processedValues.task_type === "agent") {
      // Normalize the API payload without changing the form's request draft.
      processedValues.request = processedValues.request
        ? { ...processedValues.request }
        : { input: [] };

      if (processedValues.request.model_slot_override === null) {
        delete processedValues.request.model_slot_override;
        if (processedValues.request.request_context) {
          processedValues.request.request_context = {
            ...processedValues.request.request_context,
          };
          delete processedValues.request.request_context.model_slot_override;
        }
      }

      // Parse request input JSON
      if (
        processedValues.request?.input &&
        typeof processedValues.request.input === "string"
      ) {
        try {
          processedValues.request.input = JSON.parse(
            processedValues.request.input,
          );
        } catch (error) {
          console.error("Failed to parse request.input JSON:", error);
        }
      }
    }

    let success = false;
    setSaving(true);
    try {
      if (editingJob) {
        success = await updateJob(editingJob.id, processedValues);
      } else {
        success = await createJob(processedValues);
      }
    } finally {
      if (drawerSession.current === sessionId) {
        setSaving(false);
      }
    }
    if (success && drawerSession.current === sessionId) {
      handleDrawerClose(true);
    }
    return success;
  };

  function editFromRow(event: MouseEvent<HTMLElement>, job: CronJob) {
    const { target, currentTarget } = event;
    // Portaled menus and details still bubble through the React row.
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      pending.has(job.id) ||
      !(target instanceof Element) ||
      !currentTarget.contains(target) ||
      target.closest(
        "button, a, input, label, select, textarea, summary, [role=button], [role=switch], [role=menu], [contenteditable=true]",
      ) ||
      window.getSelection()?.toString()
    )
      return;
    currentTarget
      .querySelector<HTMLElement>("[data-job-edit]")
      ?.focus({ preventScroll: true });
    handleEdit(job);
  }

  const handlers: ColumnHandlers = {
    onToggleEnabled: handleToggleEnabled,
    onExecuteNow: (job) => {
      if (uncertain.has(job.id)) void handleViewHistory(job);
      else ask({ job, kind: "run" });
    },
    onPromoteImported: (job) => ask({ job, kind: "review" }),
    onViewHistory: handleViewHistory,
    onEdit: handleEdit,
    onDelete: (id) => {
      const job = jobs.find((j) => j.id === id);
      if (job) ask({ job, kind: "delete" });
    },
    historyInMenu:
      listWidth === undefined
        ? isMobile
        : listWidth <= COMPACT_ACTIONS_MAX_WIDTH,
    pending,
    uncertain,
    notes,
    conversations,
    t,
  };
  const columns = createColumns(handlers);

  const oneTimeJobs = useMemo(() => jobs.filter(isOneTimeJob).slice(), [jobs]);

  const filteredListJobs = useMemo(() => {
    if (scheduleTypeFilter === "all") return jobs;
    return jobs.filter((job) => job.schedule?.type === scheduleTypeFilter);
  }, [jobs, scheduleTypeFilter]);

  const empty = (
    <div className={styles.emptyState} role="status">
      <CalendarOutlined size={28} aria-hidden />
      {t("cronJobs.emptyList")}
      <Button
        data-empty-action
        onClick={() => {
          if (jobs.length) {
            setPage(1);
            setScheduleTypeFilter("all");
            activeView.current?.focus();
          } else handleCreate();
        }}
      >
        {t(jobs.length ? "common.all" : "cronJobs.createJob")}
      </Button>
    </div>
  );
  const filterLabel = (label: string, count: number) => (
    <>
      {label}
      <span className={styles.count}>
        {loading || loadFailed ? "—" : count}
      </span>
    </>
  );
  const currentPage = Math.min(
    page,
    Math.ceil(filteredListJobs.length / PAGE_SIZE) || 1,
  );
  const pageStart = (currentPage - 1) * PAGE_SIZE;
  const cardJobs = isMobile
    ? filteredListJobs
    : filteredListJobs.slice(pageStart, pageStart + PAGE_SIZE);
  const pagination = {
    current: currentPage,
    pageSize: PAGE_SIZE,
    onChange: setPage,
    showSizeChanger: false,
    hideOnSinglePage: true,
  };

  const calendarLocale = useContext(ConfigProvider.ConfigContext).locale
    ?.locale;
  const calendarDays = useMemo(() => {
    // A month selected before a language change retains its original locale.
    return getCalendarDays(
      calendarMonth.locale(calendarLocale ?? dayjs.locale()),
    );
  }, [calendarMonth, calendarLocale]);

  const oneTimeJobEvents = useMemo<OneTimeJobEvent[]>(() => {
    if (calendarDays.length === 0) return [];
    const rangeStartInUserTz = calendarDays[0].startOf("day");
    const rangeEndInUserTz = calendarDays[calendarDays.length - 1].endOf("day");
    const events: OneTimeJobEvent[] = [];

    oneTimeJobs.forEach((job) => {
      const scheduleTimezone = job.schedule.timezone || "UTC";
      const baseInScheduleTz = parseAtInTimezone(
        job.schedule.run_at,
        scheduleTimezone,
      );
      const rangeStartInScheduleTz = rangeStartInUserTz.tz(scheduleTimezone);
      const rangeEndInScheduleTz = rangeEndInUserTz.tz(scheduleTimezone);
      const repeatEveryDays = job.schedule.repeat_every_days;

      if (!repeatEveryDays) {
        const runAtInUserTimezone = baseInScheduleTz.tz(userTimezone);
        if (
          !runAtInUserTimezone.isBefore(rangeStartInUserTz) &&
          !runAtInUserTimezone.isAfter(rangeEndInUserTz)
        ) {
          events.push({
            job,
            runAtInUserTimezone,
          });
        }
        return;
      }

      const countLimit =
        job.schedule.repeat_end_type === "count"
          ? job.schedule.repeat_count ?? 0
          : null;
      if (countLimit !== null && countLimit <= 0) return;

      const untilInScheduleTz =
        job.schedule.repeat_end_type === "until" && job.schedule.repeat_until
          ? parseAtInTimezone(job.schedule.repeat_until, scheduleTimezone)
          : null;

      let startIndex = 0;
      if (baseInScheduleTz.isBefore(rangeStartInScheduleTz)) {
        const diffDays = rangeStartInScheduleTz
          .startOf("day")
          .diff(baseInScheduleTz.startOf("day"), "day");
        startIndex = Math.max(0, Math.floor(diffDays / repeatEveryDays));
      }

      let index = startIndex;
      let current = baseInScheduleTz.add(index * repeatEveryDays, "day");
      while (current.isBefore(rangeStartInScheduleTz)) {
        index += 1;
        current = baseInScheduleTz.add(index * repeatEveryDays, "day");
      }

      const maxIterations = 400;
      let iterations = 0;
      while (
        !current.isAfter(rangeEndInScheduleTz) &&
        iterations < maxIterations
      ) {
        iterations += 1;
        const runNumber = index + 1;
        if (countLimit !== null && runNumber > countLimit) break;
        if (untilInScheduleTz && current.isAfter(untilInScheduleTz)) break;

        events.push({
          job,
          runAtInUserTimezone: current.tz(userTimezone),
        });
        index += 1;
        current = baseInScheduleTz.add(index * repeatEveryDays, "day");
      }
    });

    return events.sort(
      (a, b) =>
        a.runAtInUserTimezone.valueOf() - b.runAtInUserTimezone.valueOf(),
    );
  }, [calendarDays, oneTimeJobs, userTimezone]);

  const oneTimeJobsByDate = useMemo(() => {
    return oneTimeJobEvents.reduce<Record<string, OneTimeJobEvent[]>>(
      (acc, event) => {
        const dateKey = event.runAtInUserTimezone.format("YYYY-MM-DD");
        if (!acc[dateKey]) acc[dateKey] = [];
        acc[dateKey].push(event);
        return acc;
      },
      {},
    );
  }, [oneTimeJobEvents]);

  return (
    <div className={styles.cronJobsPage} data-settings-frame="">
      <PageHeader
        items={[{ title: t("cronJobs.title") }]}
        extra={
          <div className={styles.headerActions}>
            <motion.div
              layoutId={reducedMotion ? undefined : templateSurfaceId}
              style={{ borderRadius: 20 }}
            >
              <Button
                data-press
                icon={<PanelsTopLeft size={16} />}
                onClick={handleOpenTemplateModal}
              >
                {t("cronJobs.createFromTemplate")}
              </Button>
            </motion.div>
            <Button
              type="primary"
              className={actionPaint.primary}
              data-press
              icon={<Plus size={16} />}
              onClick={handleCreate}
            >
              {t("cronJobs.createJob")}
            </Button>
          </div>
        }
      />
      <div ref={toolbar} className={styles.toolbar}>
        {viewMode === "list" ? (
          <Segmented<ScheduleTypeFilter>
            aria-label={t("cronJobs.scheduleType")}
            value={scheduleTypeFilter}
            onChange={(filter) => {
              setPage(1);
              setScheduleTypeFilter(filter);
            }}
            options={[
              {
                label: filterLabel(t("common.all"), jobs.length),
                value: "all",
              },
              {
                label: filterLabel(
                  t("cronJobs.editor.recurring"),
                  jobs.filter((j) => j.schedule.type === "cron").length,
                ),
                value: "cron",
              },
              {
                label: filterLabel(
                  t("cronJobs.editor.date"),
                  oneTimeJobs.length,
                ),
                value: "once",
              },
            ]}
          />
        ) : (
          <span className={styles.calendarScope}>
            {t("cronJobs.calendarScope")}
            <span className={styles.calendarZone}>{userTimezone}</span>
          </span>
        )}
        <div
          className={styles.viewToggle}
          role="group"
          aria-label={t("cronJobs.viewMode")}
        >
          <button
            type="button"
            data-press
            className={styles.viewToggleBtn}
            ref={viewMode === "list" ? activeView : null}
            aria-pressed={viewMode === "list"}
            onClick={() => setViewMode("list")}
            title={t("cronJobs.listView")}
            aria-label={t("cronJobs.listView")}
          >
            <UnorderedListOutlined size={18} />
          </button>
          <button
            type="button"
            data-press
            className={styles.viewToggleBtn}
            ref={viewMode === "calendar" ? activeView : null}
            aria-pressed={viewMode === "calendar"}
            onClick={() => setViewMode("calendar")}
            title={t("cronJobs.calendarView")}
            aria-label={t("cronJobs.calendarView")}
          >
            <CalendarOutlined size={18} />
          </button>
        </div>
      </div>

      {loadFailed && (
        <div className={styles.emptyState} role="alert">
          {t("cronJobs.readFailed")}
          <Button
            onClick={async (event) => {
              const retry = event.currentTarget;
              const loaded = await fetchJobs();
              if (loaded && document.activeElement === retry)
                activeView.current?.focus();
            }}
            loading={loading}
          >
            {t("common.retry")}
          </Button>
        </div>
      )}
      {loadFailed && !jobs.length ? null : viewMode === "list" ? (
        isMobile || narrowList ? (
          <Spin spinning={loading}>
            <div className={styles.mobileCardList}>
              {!loading && !filteredListJobs.length && empty}
              {cardJobs.map((job) => (
                <Card
                  key={job.id}
                  className={styles.mobileJobCard}
                  onClick={(event) => editFromRow(event, job)}
                  size="small"
                  styles={{ body: { padding: 16 } }}
                >
                  <div className={styles.mobileJobHeader}>
                    <Identity job={job} h={handlers} />
                    <StateControl job={job} h={handlers} />
                  </div>
                  <div className={styles.mobileJobActions}>
                    <ScheduleSummary job={job} mobile={isMobile} />
                    <Commands job={job} h={handlers} />
                  </div>
                </Card>
              ))}
              {!isMobile && (
                <Pagination
                  {...pagination}
                  total={filteredListJobs.length}
                  size="small"
                />
              )}
            </div>
          </Spin>
        ) : (
          <Card className={styles.tableCard} styles={{ body: { padding: 0 } }}>
            <Table
              columns={columns}
              dataSource={filteredListJobs}
              loading={loading}
              rowKey="id"
              onRow={(job) => ({
                onClick: (event) => editFromRow(event, job),
                className: pending.has(job.id) ? undefined : styles.editableRow,
              })}
              locale={{ emptyText: loading ? null : empty }}
              tableLayout="fixed"
              pagination={pagination}
            />
          </Card>
        )
      ) : (
        <JobCalendar
          month={calendarMonth}
          days={calendarDays}
          events={oneTimeJobsByDate}
          zone={userTimezone}
          compact={isMobile || narrowList}
          editing={drawerOpen}
          empty={!oneTimeJobs.length}
          onMonth={(date) => setBrowsedMonth(date.format("YYYY-MM-01"))}
          onEdit={handleEdit}
        />
      )}

      {decision && (
        <JobAction
          decision={
            decision.kind === "run" && identityFailed
              ? { ...decision, error: "identityFailed" }
              : decision
          }
          chats={conversations}
          busy={
            pending.has(decision.job.id) ||
            (decision.kind === "run" && !!identityLoading)
          }
          onClose={() => dismiss()}
          onAccept={() =>
            decision.kind === "run" && identityFailed
              ? retryIdentity()
              : void accept(decision)
          }
          onEdit={() => {
            const missing =
              decision.kind === "review" &&
              requiresCronLocalProjectMapping(decision.job) &&
              !getCronLocalProjectDir(decision.job);
            activeDecision.current = null;
            setDecision(null);
            handleEdit(decision.job);
            drawerOpener.current = actionOpener.current;
            if (missing)
              requestAnimationFrame(() =>
                form.scrollToField(
                  ["request", "request_context", "project_dir"],
                  { block: "center", focus: true },
                ),
              );
          }}
        />
      )}
      <JobDrawer
        open={drawerOpen}
        editingJob={editingJob}
        form={form}
        saving={saving}
        conversations={conversations}
        targetItems={targetItems}
        targetChannels={targetChannels}
        targetsLoading={targetsLoading || chatState === "loading"}
        targetsFailed={targetsFailed || chatState === "failed"}
        onReloadTargets={loadDispatchTargets}
        fromTemplate={fromTemplate}
        onClose={() => handleDrawerClose()}
        onSubmit={handleSubmit}
      />

      <TemplatePickerModal
        open={templateModalOpen}
        editingTemplate={fromTemplate}
        surfaceId={templateSurfaceId}
        timezone={userTimezoneRef.current}
        onCancel={() => setTemplateModalOpen(false)}
        onUseTemplate={handleUseTemplate}
      />

      <SharedModal
        closeIcon={<X size={18} />}
        open={historyModalOpen}
        width={576}
        title={
          <>
            {t("cronJobs.executionHistory")}
            <div className={styles.historySub}>
              {historyJob?.name} · {userTimezone}
            </div>
          </>
        }
        afterClose={() => {
          if (followUp.current) {
            const job = followUp.current;
            followUp.current = null;
            ask(
              { job, kind: "run", again: true },
              historyOpener.current ?? document.body,
            );
            return;
          }
          if (document.activeElement === document.body) {
            const opener = historyOpener.current;
            (opener?.isConnected ? opener : activeView.current)?.focus();
          }
        }}
        footer={null}
        onCancel={() => {
          historyRequest.current++;
          setHistoryModalOpen(false);
        }}
      >
        <div
          ref={historyRegion}
          className={styles.historyList}
          tabIndex={0}
          role="region"
          aria-label={t("cronJobs.executionHistory")}
        >
          {historyJob && uncertain.has(historyJob.id) && (
            <div className={styles.checkRun}>
              {t("cronJobs.list.requestTime")}{" "}
              {dayjs(uncertain.get(historyJob.id))
                .tz(userTimezone)
                .format("YYYY-MM-DD HH:mm:ss")}{" "}
              · {t("cronJobs.list.unknown")}
              {!historyLoading && !historyFailed && (
                <div className={styles.checkActions}>
                  {historyRecords.length > 0 && (
                    <Button
                      onClick={() => {
                        followUp.current = historyJob;
                        historyRequest.current++;
                        setHistoryModalOpen(false);
                      }}
                    >
                      {t("cronJobs.list.checked")}
                    </Button>
                  )}
                  <Button
                    onClick={() => {
                      historyRegion.current?.focus();
                      void handleViewHistory(historyJob);
                    }}
                  >
                    {t("common.refresh")}
                  </Button>
                </div>
              )}
            </div>
          )}
          {historyLoading ? (
            <div className={styles.historyEmpty} role="status">
              <Spin size="small" /> {t("common.loading")}
            </div>
          ) : historyFailed && historyJob ? (
            <div className={styles.emptyState} role="alert">
              {t("cronJobs.readFailed")}
              <Button
                onClick={() => {
                  historyRegion.current?.focus();
                  void handleViewHistory(historyJob);
                }}
              >
                {t("common.retry")}
              </Button>
            </div>
          ) : historyRecords.length === 0 ? (
            <div className={styles.historyEmpty}>
              {t("cronJobs.historyEmpty")}
            </div>
          ) : (
            <HistoryList records={historyRecords} zone={userTimezone} />
          )}
        </div>
      </SharedModal>
    </div>
  );
}

export default function AgentCronJobs() {
  const { selectedAgent } = useAgentStore();
  return <CronJobsPage key={selectedAgent} />;
}
