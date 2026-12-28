import type { Conversation } from "./conversations";
import type { TFunction } from "i18next";
import type dayjs from "dayjs";
import type { CronJobSpecOutput as CronJob } from "../../../../api/types";
import { getChannelLabel, CHANNEL_LABELS } from "@/utils/channel";
import { ORDERED_DAYS, type CronParts } from "./parseCron";
import { DEFAULT_FORM_VALUES } from "./constants";
export type EditorValues = CronJob & {
  runtime?: CronJob["runtime"] & { share_session?: boolean };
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

export const channelLabel = (value: string, t: TFunction) =>
  Object.prototype.hasOwnProperty.call(CHANNEL_LABELS, value)
    ? getChannelLabel(value, t)
    : value;
function plan(d: EditorValues, t: TFunction) {
  if (d.scheduleType === "once") {
    const start =
      d.onceRunAt?.format("YYYY-MM-DD HH:mm") ?? t("cronJobs.pleaseInputRunAt");
    if (!d.onceRepeatEnabled) return start;
    const end =
      d.onceRepeatEndType === "count"
        ? t("cronJobs.repeatCount") + " " + (d.onceRepeatCount ?? "—")
        : d.onceRepeatEndType === "until"
        ? t("cronJobs.repeatUntil") +
          " " +
          (d.onceRepeatUntil?.format("YYYY-MM-DD HH:mm") ?? "—")
        : t("cronJobs.repeatEndNever");
    return [
      start,
      t("cronJobs.repeatEveryPrefix") +
        " " +
        (d.onceRepeatEveryDays ?? "—") +
        " " +
        t("cronJobs.repeatEverySuffix"),
      end,
    ].join(" · ");
  }
  return recurringSummary(d, t, d.cronTime?.format("HH:mm") ?? "—");
}
export function recurringSummary(
  d: Partial<EditorValues>,
  t: TFunction,
  time: string,
) {
  switch (d.cronType) {
    case "minutes":
      return t("cronJobs.everyMinutes", { count: d.cronInterval ?? 5 });
    case "hourly":
      return t("cronJobs.editor.hourly");
    case "weekly":
      return (
        (ORDERED_DAYS.filter((day) => d.cronDaysOfWeek?.includes(day))
          .map((day) =>
            t("cronJobs.cronDay" + day[0].toUpperCase() + day.slice(1)),
          )
          .join(" / ") || t("cronJobs.selectAtLeastOneDay")) +
        " " +
        time
      );
    case "monthly":
      return (
        t("cronJobs.list.monthly", { day: d.cronMonthDay ?? 1 }) + " " + time
      );
    case "custom":
      if (d.cronCustom === "*/25 9-17 * * 1-5")
        return t("cronJobs.templates.pomodoroBreakReminder.frequency");
      return d.cronCustom || t("cronJobs.pleaseInputCron");
    default:
      return t("cronJobs.cronTypeDaily") + " " + time;
  }
}
export function editorSummary(
  d: EditorValues,
  t: TFunction,
  conversation?: string,
  manual = false,
) {
  const dispatch = d.dispatch;
  const channel = dispatch?.channel?.trim();
  const user = dispatch?.target?.user_id?.trim(),
    session = dispatch?.target?.session_id?.trim();
  const silent = d.task_type === "agent" && dispatch?.silent;
  const recipient = user && session ? conversation || session : "";
  const target =
    channel && recipient && !silent
      ? channelLabel(channel, t) + " · " + recipient
      : "";
  const warnings = [
    !d.enabled && t("cronJobs.editor.off"),
    !channel && t("cronJobs.pleaseInputChannel"),
    !recipient &&
      t(manual ? "cronJobs.editor.needIds" : "cronJobs.editor.missing"),
    silent && t("cronJobs.editor.silent"),
    d.scheduleType === "cron" &&
      d.cronType === "monthly" &&
      (d.cronMonthDay ?? 1) > 28 &&
      t("cronJobs.editor.skip"),
  ]
    .filter(Boolean)
    .join(" · ");
  const runtime = d.runtime,
    defaults = DEFAULT_FORM_VALUES.runtime;
  const advanced = [
    runtime?.share_session && t("cronJobs.runtimeShareSession"),
    runtime?.tool_safety && t("cronJobs.runtimeToolSafety"),
    runtime?.timeout_seconds != null &&
      runtime.timeout_seconds !== defaults.timeout_seconds &&
      t("cronJobs.runtimeTimeoutSeconds") + " " + runtime.timeout_seconds,
    runtime?.misfire_grace_seconds != null &&
      runtime.misfire_grace_seconds !== defaults.misfire_grace_seconds &&
      t("cronJobs.runtimeMisfireGraceSeconds") +
        " " +
        runtime.misfire_grace_seconds,
  ]
    .filter(Boolean)
    .join(" · ");
  const delivery = silent
    ? t("cronJobs.editor.silent")
    : target ||
      t(
        channel
          ? manual
            ? "cronJobs.editor.needIds"
            : "cronJobs.editor.missing"
          : "cronJobs.pleaseInputChannel",
      );
  return { warnings, delivery, target, recipient, advanced, plan: plan(d, t) };
}

export function destination(job: CronJob, chats: Conversation[], t: TFunction) {
  const { channel, target, silent } = job.dispatch ?? {};
  if (job.task_type === "agent" && silent)
    return { label: t("cronJobs.editor.silent"), silent: true };
  const matches = chats.filter(
    (c) =>
      c.channel === channel &&
      c.user_id === target?.user_id &&
      c.session_id === target?.session_id,
  );
  const chat = matches.length === 1 ? matches[0] : undefined;
  return {
    chat,
    label: [
      channel && channelLabel(channel, t),
      chat?.name?.trim() || chat?.id || target?.session_id || target?.user_id,
    ]
      .filter(Boolean)
      .join(" · "),
  };
}
