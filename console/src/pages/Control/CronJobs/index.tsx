import {
  useState,
  useEffect,
  useRef,
  useMemo,
  useCallback,
  useId,
} from "react";
import {
  Button,
  Card,
  Dropdown,
  Form,
  Modal,
  Popover,
  Table,
} from "@agentscope-ai/design";
import {
  Plus,
  PanelsTopLeft,
  X,
  Calendar as CalendarOutlined,
  ChevronLeft as LeftOutlined,
  Ellipsis as MoreOutlined,
  ChevronRight as RightOutlined,
  List as UnorderedListOutlined,
} from "lucide-react";
import dayjs from "dayjs";
import { Segmented, Spin } from "antd";
import { motion, useReducedMotion } from "motion/react";
import { SharedModal } from "@/components/interaction/SharedModal";
import timezone from "dayjs/plugin/timezone";
import utc from "dayjs/plugin/utc";
import type {
  CronDispatchTargetItem,
  CronJobExecutionRecord,
  CronJobSpecOutput,
} from "../../../api/types";
import { requiresCronImportReview } from "../../../api/types";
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
import { getCalendarDays } from "./calendar";
import { PageHeader } from "@/components/PageHeader";
import styles from "./index.module.less";

type CronJob = CronJobSpecOutput;
type JobFormValues = CronJob & {
  scheduleType?: "once" | "cron";
  onceRunAt?: dayjs.Dayjs | null;
  onceRepeatEnabled?: boolean;
  onceRepeatEveryDays?: number;
  onceRepeatEndType?: "never" | "until" | "count";
  onceRepeatUntil?: dayjs.Dayjs | null;
  onceRepeatCount?: number;
  cronType?: CronParts["type"];
  cronTime?: dayjs.Dayjs;
  cronDaysOfWeek?: string[];
  cronCustom?: string;
  cronInterval?: number;
  cronMonthDay?: number;
};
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
type CronViewMode = "list" | "calendar";
type ScheduleTypeFilter = "all" | "cron" | "once";
type OneTimeJobEvent = {
  job: OneTimeCronJob;
  runAtInUserTimezone: dayjs.Dayjs;
};

dayjs.extend(utc);
dayjs.extend(timezone);

function CronJobsPage() {
  const { t, i18n } = useTranslation();
  const templateSurfaceId = useId();
  const reducedMotion = useReducedMotion();
  const {
    jobs,
    loading,
    createJob,
    updateJob,
    deleteJob,
    toggleEnabled,
    executeNow,
    promoteImportedJob,
    promotingJobIds,
  } = useCronJobs();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editingJob, setEditingJob] = useState<CronJob | null>(null);
  const [saving, setSaving] = useState(false);
  const drawerSession = useRef(0);
  const [templateModalOpen, setTemplateModalOpen] = useState(false);
  const [viewMode, setViewMode] = useState<CronViewMode>("list");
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
  const [calendarMonth, setCalendarMonth] = useState(dayjs());
  const [activePopoverDate, setActivePopoverDate] = useState<string | null>(
    null,
  );
  const [historyModalOpen, setHistoryModalOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyRecords, setHistoryRecords] = useState<
    CronJobExecutionRecord[]
  >([]);
  const [historyJobName, setHistoryJobName] = useState("");
  const [expandedHistoryErrors, setExpandedHistoryErrors] = useState<
    Set<string>
  >(new Set());
  const [userTimezone, setUserTimezone] = useState("UTC");
  const [form] = Form.useForm<CronJob>();
  const userTimezoneRef = useRef("UTC");
  const [targetItems, setTargetItems] = useState<CronDispatchTargetItem[]>([]);
  const [targetChannels, setTargetChannels] = useState<string[]>(["console"]);
  const [targetsLoading, setTargetsLoading] = useState(false);
  const [targetsError, setTargetsError] = useState(false);
  const [targetsLoaded, setTargetsLoaded] = useState(false);

  const isOneTimeJob = (job: CronJob): job is OneTimeCronJob =>
    job.schedule?.type === "once" && typeof job.schedule?.run_at === "string";

  useEffect(() => {
    api
      .getUserTimezone()
      .then((res) => {
        if (res.timezone) {
          userTimezoneRef.current = res.timezone;
          setUserTimezone(res.timezone);
          setCalendarMonth(dayjs().tz(res.timezone));
        }
      })
      .catch((err) => console.error("Failed to fetch user timezone:", err));
  }, []);

  const loadDispatchTargets = useCallback(async () => {
    setTargetsLoading(true);
    try {
      const res = await api.listCronDispatchTargets();
      setTargetsError(false);
      setTargetsLoaded(true);
      setTargetItems(res?.items || []);
      setTargetChannels(res?.channels?.length ? res.channels : ["console"]);
    } catch (error) {
      console.error("Failed to fetch cron dispatch targets", error);
      setTargetsError(true);
      setTargetItems([]);
      setTargetChannels(["console"]);
    } finally {
      setTargetsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDispatchTargets();
  }, [loadDispatchTargets]);

  const handleCreate = () => {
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
    setTemplateModalOpen(true);
  };

  const handleUseTemplate = (templateValues: Record<string, unknown>) => {
    drawerSession.current += 1;
    setSaving(false);
    setTemplateModalOpen(false);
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

  const formatSchedule = (job: CronJob) => {
    if (job.schedule?.type === "once") {
      return job.schedule?.run_at
        ? dayjs(job.schedule.run_at).format("YYYY-MM-DD HH:mm")
        : "-";
    }
    const cron = job.schedule?.cron || "-";
    const parts = parseCron(cron);
    switch (parts.type) {
      case "minutes":
        return t("cronJobs.everyMinutes", { count: parts.intervalMinutes });
      case "monthly":
        return `${t("cronJobs.cronTypeMonthly")} · ${
          parts.dayOfMonth
        } · ${String(parts.hour).padStart(2, "0")}:${String(
          parts.minute,
        ).padStart(2, "0")}`;
      case "hourly":
        return t("cronJobs.cronTypeHourly");
      case "daily":
        return `${t("cronJobs.cronTypeDaily")} ${String(parts.hour).padStart(
          2,
          "0",
        )}:${String(parts.minute).padStart(2, "0")}`;
      case "weekly": {
        const dayNames = (parts.daysOfWeek || [])
          .map((d) => {
            const dayMap: Record<string, string> = {
              mon: t("cronJobs.cronDayMon"),
              tue: t("cronJobs.cronDayTue"),
              wed: t("cronJobs.cronDayWed"),
              thu: t("cronJobs.cronDayThu"),
              fri: t("cronJobs.cronDayFri"),
              sat: t("cronJobs.cronDaySat"),
              sun: t("cronJobs.cronDaySun"),
            };
            return dayMap[d] || d;
          })
          .join(",");
        return `${t("cronJobs.cronTypeWeekly")} ${dayNames}`;
      }
      default:
        return cron;
    }
  };

  const handleEdit = (job: CronJob) => {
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

  const handleDelete = (jobId: string) => {
    Modal.confirm({
      title: t("cronJobs.confirmDelete"),
      content: t("cronJobs.deleteConfirm"),
      okText: t("confirmation.deleteJob"),
      okType: "danger",
      autoFocusButton: "cancel",
      cancelText: t("cronJobs.cancelText"),
      onOk: async () => {
        await deleteJob(jobId);
      },
    });
  };

  const handleToggleEnabled = async (job: CronJob) => {
    await toggleEnabled(job);
  };

  const handleExecuteNow = async (job: CronJob) => {
    Modal.confirm({
      title: t("cronJobs.executeNowTitle"),
      content: t("cronJobs.executeNowContent", { name: job.name }),
      okText: t("cronJobs.executeNowConfirm"),
      okType: "primary",
      cancelText: t("cronJobs.cancelText"),
      onOk: async () => {
        await executeNow(job.id);
      },
    });
  };

  const handlePromoteImported = (job: CronJob) => {
    Modal.confirm({
      title: t("cronJobs.importReviewTitle"),
      content: t("cronJobs.importReviewContent", { name: job.name }),
      okText: t("cronJobs.importReviewApprove"),
      okType: "primary",
      cancelText: t("cronJobs.cancelText"),
      onOk: async () => {
        await promoteImportedJob(job.id);
      },
    });
  };

  const handleDrawerClose = () => {
    drawerSession.current += 1;
    setSaving(false);
    setDrawerOpen(false);
    setEditingJob(null);
  };

  const handleViewHistory = async (job: CronJob) => {
    setHistoryJobName(job.name);
    setHistoryModalOpen(true);
    setExpandedHistoryErrors(new Set());
    setHistoryLoading(true);
    try {
      const records = await api.getCronJobHistory(job.id);
      setHistoryRecords(records || []);
    } catch (error) {
      console.error("Failed to fetch cron history", error);
      setHistoryRecords([]);
    } finally {
      setHistoryLoading(false);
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
      handleDrawerClose();
    }
    return success;
  };

  const columns = createColumns({
    onToggleEnabled: handleToggleEnabled,
    onExecuteNow: handleExecuteNow,
    onPromoteImported: handlePromoteImported,
    onViewHistory: handleViewHistory,
    onEdit: handleEdit,
    onDelete: handleDelete,
    promotingJobIds,
    t,
  });

  const HISTORY_ERROR_PREVIEW_LINES = 4;
  const HISTORY_ERROR_PREVIEW_CHARS = 280;

  const shouldShowErrorToggle = (errorText: string) => {
    const lineCount = errorText.split("\n").length;
    return (
      lineCount > HISTORY_ERROR_PREVIEW_LINES ||
      errorText.length > HISTORY_ERROR_PREVIEW_CHARS
    );
  };

  const toggleHistoryError = (recordKey: string) => {
    setExpandedHistoryErrors((prev) => {
      const next = new Set(prev);
      if (next.has(recordKey)) {
        next.delete(recordKey);
      } else {
        next.add(recordKey);
      }
      return next;
    });
  };

  const parseAtInTimezone = (timeText: string, timezoneName: string) => {
    const hasOffset = /([zZ]|[+-]\d{2}:?\d{2})$/.test(timeText);
    if (hasOffset) {
      return dayjs(timeText).tz(timezoneName);
    }
    return dayjs.tz(timeText, timezoneName);
  };

  const oneTimeJobs = useMemo(() => jobs.filter(isOneTimeJob).slice(), [jobs]);

  const filteredListJobs = useMemo(() => {
    if (scheduleTypeFilter === "all") return jobs;
    return jobs.filter((job) => job.schedule?.type === scheduleTypeFilter);
  }, [jobs, scheduleTypeFilter]);

  const calendarDays = useMemo(() => {
    return getCalendarDays(calendarMonth);
  }, [calendarMonth]);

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
    <div className={styles.cronJobsPage}>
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
              data-press
              icon={<Plus size={16} />}
              onClick={handleCreate}
            >
              {t("cronJobs.createJob")}
            </Button>
          </div>
        }
      />
      <div className={styles.toolbar}>
        {viewMode === "list" ? (
          <Segmented<ScheduleTypeFilter>
            aria-label={t("cronJobs.scheduleType")}
            value={scheduleTypeFilter}
            onChange={setScheduleTypeFilter}
            options={[
              { label: t("cronJobs.scheduleFilterAll"), value: "all" },
              { label: t("cronJobs.scheduleTypeRecurring"), value: "cron" },
              { label: t("cronJobs.scheduleTypeOnce"), value: "once" },
            ]}
          />
        ) : (
          <span className={styles.calendarScope}>
            {t("cronJobs.calendarScope")}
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
            aria-pressed={viewMode === "calendar"}
            onClick={() => setViewMode("calendar")}
            title={t("cronJobs.calendarView")}
            aria-label={t("cronJobs.calendarView")}
          >
            <CalendarOutlined size={18} />
          </button>
        </div>
      </div>

      {viewMode === "list" ? (
        isMobile ? (
          <Spin spinning={loading}>
            <div className={styles.mobileCardList}>
              {!loading && filteredListJobs.length === 0 && (
                <div className={styles.emptyState} role="status">
                  <CalendarOutlined size={28} aria-hidden />
                  <span>{t("cronJobs.emptyList")}</span>
                </div>
              )}
              {filteredListJobs.map((job) => (
                <Card
                  key={job.id}
                  className={styles.mobileJobCard}
                  size="small"
                  styles={{ body: { padding: 16 } }}
                >
                  <div className={styles.mobileJobHeader}>
                    <button
                      className={styles.mobileJobName}
                      onClick={() => handleEdit(job)}
                    >
                      {job.name}
                    </button>
                    <span
                      className={`${styles.mobileJobStatus} ${
                        requiresCronImportReview(job)
                          ? styles.importReview
                          : job.enabled
                          ? styles.enabled
                          : ""
                      }`}
                    >
                      <span
                        className={`${styles.statusDot} ${
                          job.enabled ? styles.enabled : styles.disabled
                        }`}
                      />
                      {requiresCronImportReview(job)
                        ? t("cronJobs.importReviewBadge")
                        : job.enabled
                        ? t("common.enabled")
                        : t("common.disabled")}
                    </span>
                  </div>
                  <div className={styles.mobileJobSchedule}>
                    {formatSchedule(job)}
                  </div>
                  <div className={styles.mobileJobActions}>
                    {requiresCronImportReview(job) && (
                      <Button
                        size="small"
                        type="primary"
                        className={styles.mobileActionBtn}
                        loading={promotingJobIds.has(job.id)}
                        onClick={() => handlePromoteImported(job)}
                      >
                        {t("cronJobs.importReviewApprove")}
                      </Button>
                    )}
                    <Button
                      size="small"
                      className={styles.mobileActionBtn}
                      disabled={requiresCronImportReview(job)}
                      onClick={() => toggleEnabled(job)}
                    >
                      {job.enabled ? t("cronJobs.disable") : t("common.enable")}
                    </Button>
                    <Button
                      size="small"
                      className={styles.mobileActionBtn}
                      disabled={requiresCronImportReview(job)}
                      onClick={() => executeNow(job.id as string)}
                    >
                      {t("cronJobs.executeNow")}
                    </Button>
                    <Button
                      size="small"
                      className={styles.mobileActionBtn}
                      onClick={() => handleViewHistory(job)}
                    >
                      {t("cronJobs.executionHistory")}
                    </Button>
                    <Dropdown
                      menu={{
                        items: [
                          {
                            key: "edit",
                            label: t("cronJobs.edit"),
                            onClick: () => handleEdit(job),
                          },
                          {
                            key: "delete",
                            label: t("cronJobs.delete"),
                            danger: true,
                            onClick: () => handleDelete(job.id as string),
                          },
                        ],
                      }}
                      placement="bottomRight"
                    >
                      <Button
                        type="text"
                        size="small"
                        aria-label={`${job.name} · ${t("cronJobs.action")}`}
                        className={styles.mobileMoreBtn}
                        icon={<MoreOutlined size="1em" />}
                      />
                    </Dropdown>
                  </div>
                </Card>
              ))}
            </div>
          </Spin>
        ) : (
          <Card className={styles.tableCard} styles={{ body: { padding: 0 } }}>
            <Table
              columns={columns}
              dataSource={filteredListJobs}
              loading={loading}
              rowKey="id"
              locale={{ emptyText: t("cronJobs.emptyList") }}
              scroll={{ x: 680 }}
              pagination={{
                pageSize: 10,
                showSizeChanger: false,
                hideOnSinglePage: true,
              }}
            />
          </Card>
        )
      ) : (
        <Card className={styles.calendarCard} styles={{ body: { padding: 0 } }}>
          <div className={styles.calendarHeader}>
            <Button
              type="text"
              icon={<LeftOutlined size={18} />}
              aria-label={t("cronJobs.previousMonth")}
              data-press
              onClick={() =>
                setCalendarMonth((prev) => prev.subtract(1, "month"))
              }
            />
            <div className={styles.calendarTitle}>
              {new Intl.DateTimeFormat(i18n.language, {
                year: "numeric",
                month: "long",
                timeZone: userTimezone,
              }).format(calendarMonth.toDate())}
            </div>
            <Button
              type="text"
              icon={<RightOutlined size={18} />}
              aria-label={t("cronJobs.nextMonth")}
              data-press
              onClick={() => setCalendarMonth((prev) => prev.add(1, "month"))}
            />
          </div>

          {oneTimeJobs.length === 0 && (
            <div className={styles.calendarEmptyHint}>
              {t("cronJobs.calendarEmptyHint")}
            </div>
          )}

          <div className={styles.calendarWeekHeader}>
            {["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(
              (day, index) => (
                <div key={index} className={styles.calendarWeekCell}>
                  {t(`cronJobs.cronDay${day}`)}
                </div>
              ),
            )}
          </div>
          <div className={styles.calendarGrid}>
            {calendarDays.map((day) => {
              const dateKey = day.format("YYYY-MM-DD");
              const dayEvents = oneTimeJobsByDate[dateKey] || [];
              const isCurrentMonth = day.month() === calendarMonth.month();
              const isToday = day.isSame(dayjs().tz(userTimezone), "day");
              const visibleEvents = dayEvents.slice(0, 3);
              const hiddenCount = Math.max(dayEvents.length - 3, 0);
              const popoverContent = (
                <div className={styles.dayJobPopover}>
                  <div className={styles.dayJobPopoverHeader}>
                    <span className={styles.dayJobPopoverDay}>
                      {day.format("D")}
                    </span>
                    <span className={styles.dayJobPopoverWeek}>
                      {new Intl.DateTimeFormat(i18n.language, {
                        weekday: "long",
                        timeZone: userTimezone,
                      }).format(day.toDate())}
                    </span>
                  </div>
                  <div className={styles.dayJobList}>
                    {dayEvents.map(({ job, runAtInUserTimezone }) => (
                      <button
                        type="button"
                        key={job.id}
                        className={`${styles.dayJobItem} ${
                          job.enabled ? "" : styles.dayJobItemDisabled
                        }`}
                        onClick={() => {
                          setActivePopoverDate(null);
                          handleEdit(job);
                        }}
                      >
                        <span className={styles.dayJobItemTime}>
                          {runAtInUserTimezone.format("HH:mm")}
                        </span>
                        <span className={styles.dayJobItemName}>
                          {job.name}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              );
              return (
                <div
                  key={dateKey}
                  className={`${styles.calendarCell} ${
                    !isCurrentMonth ? styles.calendarCellMuted : ""
                  } ${isToday ? styles.calendarCellToday : ""}`}
                >
                  <div className={styles.calendarCellDate}>{day.date()}</div>
                  <div className={styles.calendarEvents}>
                    {visibleEvents.map(({ job, runAtInUserTimezone }) => (
                      <button
                        type="button"
                        key={job.id}
                        className={`${styles.calendarEvent} ${
                          job.enabled ? "" : styles.calendarEventDisabled
                        }`}
                        title={`${runAtInUserTimezone.format("HH:mm")} ${
                          job.name
                        }`}
                        onClick={() => handleEdit(job)}
                      >
                        <span className={styles.calendarEventDot} />
                        <span className={styles.calendarEventText}>
                          {runAtInUserTimezone.format("HH:mm")} {job.name}
                        </span>
                      </button>
                    ))}
                    {hiddenCount > 0 && (
                      <Popover
                        trigger="click"
                        placement="rightTop"
                        open={activePopoverDate === dateKey}
                        onOpenChange={(open) =>
                          setActivePopoverDate(open ? dateKey : null)
                        }
                        classNames={{ root: styles.dayJobPopoverOverlay }}
                        content={popoverContent}
                      >
                        <button className={styles.calendarMoreBtn}>
                          {t("cronJobs.calendarMoreItems", {
                            count: hiddenCount,
                          })}
                        </button>
                      </Popover>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      <JobDrawer
        open={drawerOpen}
        editingJob={editingJob}
        form={form}
        saving={saving}
        targetItems={targetItems}
        targetChannels={targetChannels}
        targetsLoading={targetsLoading}
        targetsError={targetsError}
        targetsLoaded={targetsLoaded}
        onReloadTargets={loadDispatchTargets}
        onClose={handleDrawerClose}
        onSubmit={handleSubmit}
      />

      <TemplatePickerModal
        open={templateModalOpen}
        surfaceId={templateSurfaceId}
        timezone={userTimezoneRef.current}
        onCancel={() => setTemplateModalOpen(false)}
        onUseTemplate={handleUseTemplate}
      />

      <SharedModal
        closeIcon={<X size={18} />}
        open={historyModalOpen}
        title={t("cronJobs.historyTitle", { name: historyJobName })}
        footer={null}
        onCancel={() => setHistoryModalOpen(false)}
      >
        <div className={styles.historyList}>
          {historyLoading ? (
            <div className={styles.historyEmpty}>{t("common.loading")}</div>
          ) : historyRecords.length === 0 ? (
            <div className={styles.historyEmpty}>
              {t("cronJobs.historyEmpty")}
            </div>
          ) : (
            historyRecords.map((record, index) => (
              <div
                key={`${record.run_at}-${index}`}
                className={styles.historyItem}
              >
                <div className={styles.historyItemMain}>
                  <span className={styles.historyItemTime}>
                    {dayjs(record.run_at)
                      .tz(userTimezone)
                      .format("YYYY-MM-DD HH:mm:ss")}
                  </span>
                  <span
                    className={`${styles.historyItemStatus} ${
                      record.status === "success"
                        ? styles.historyItemStatusSuccess
                        : styles.historyItemStatusError
                    }`}
                  >
                    {record.status === "success"
                      ? t("cronJobs.historyStatusSuccess")
                      : record.status === "running"
                      ? t("cronJobs.historyStatusRunning")
                      : record.status === "cancelled"
                      ? t("cronJobs.historyStatusCancelled")
                      : t("cronJobs.historyStatusFailed")}
                  </span>
                </div>
                <div className={styles.historyItemMeta}>
                  {record.trigger === "manual"
                    ? t("cronJobs.historyTriggerManual")
                    : t("cronJobs.historyTriggerScheduled")}
                </div>
                {record.error &&
                  (() => {
                    const recordKey = `${record.run_at}-${index}`;
                    const expanded = expandedHistoryErrors.has(recordKey);
                    const showToggle = shouldShowErrorToggle(record.error);
                    return (
                      <div>
                        <div
                          className={`${styles.historyItemError} ${
                            !expanded && showToggle
                              ? styles.historyItemErrorCollapsed
                              : ""
                          }`}
                        >
                          {record.error}
                        </div>
                        {showToggle && (
                          <button
                            type="button"
                            className={styles.historyItemErrorToggle}
                            onClick={() => toggleHistoryError(recordKey)}
                          >
                            {expanded
                              ? t("cronJobs.historyCollapse")
                              : t("cronJobs.historyExpand")}
                          </button>
                        )}
                      </div>
                    );
                  })()}
              </div>
            ))
          )}
        </div>
      </SharedModal>
    </div>
  );
}

export default CronJobsPage;
