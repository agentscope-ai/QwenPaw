import { useEffect, useRef, useState } from "react";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import { Button } from "@agentscope-ai/design";
import { ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import timezone from "dayjs/plugin/timezone";
import api from "../../../../api";
import type { CronJobSpecOutput as CronJob } from "../../../../api/types";
import type { TFunction } from "i18next";
import { recurringSummary } from "./editorSummary";
import { parseCron } from "./parseCron";
import styles from "../index.module.less";

dayjs.extend(utc);
dayjs.extend(timezone);

function NextRun({ id, zone }: { id: string; zone: string }) {
  const { t } = useTranslation();
  const region = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<string | null>();
  useEffect(() => {
    let current = true;
    api
      .getCronJobState(id)
      .then((state) => {
        if (!current) return;
        if (!state || typeof state !== "object" || !("next_run_at" in state)) {
          setResult(null);
          return;
        }
        const time = state.next_run_at;
        if (time === null) setResult("");
        else if (
          typeof time === "string" &&
          dayjs(time).isValid() &&
          /(?:Z|[+-]\d\d:\d\d)$/i.test(time)
        ) {
          setResult(dayjs(time).tz(zone).format("YYYY-MM-DD HH:mm:ss Z"));
        } else setResult(null);
      })
      .catch(() => {
        if (current) setResult(null);
      });
    return () => {
      current = false;
    };
  }, [attempt, id, zone]);

  return (
    <div role="status" tabIndex={-1} ref={region} className={styles.nextRun}>
      <strong>{t("cronJobs.nextRun")}</strong>
      <div>
        {result === null ? (
          <>
            {t("cronJobs.readFailed")}{" "}
            <Button
              size="small"
              onClick={() => {
                region.current?.focus();
                setResult(undefined);
                setAttempt((n) => n + 1);
              }}
            >
              {t("common.retry")}
            </Button>
          </>
        ) : result === "" ? (
          t("cronJobs.list.noNext")
        ) : (
          result ?? t("common.loading")
        )}
      </div>
    </div>
  );
}

export function scheduleLabel(job: CronJob, t: TFunction, full = false) {
  const s = job.schedule,
    zone = s.timezone || "UTC";
  if (s.type === "once") {
    const at = s.run_at ? formatTime(s.run_at, zone) : "-";
    if (!full || !s.repeat_every_days) return at;
    return [
      at,
      t("cronJobs.repeatEveryPrefix") +
        " " +
        s.repeat_every_days +
        " " +
        t("cronJobs.repeatEverySuffix"),
      s.repeat_end_type === "count"
        ? t("cronJobs.repeatCount") + " " + s.repeat_count
        : s.repeat_end_type === "until" && s.repeat_until
        ? t("cronJobs.repeatUntil") + " " + formatTime(s.repeat_until, zone)
        : t("cronJobs.repeatEndNever"),
    ].join(" · ");
  }
  if (!s.cron) return "-";
  const parts = parseCron(s.cron);
  const time = [parts.hour, parts.minute]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
  return recurringSummary(
    {
      cronType: parts.type,
      cronInterval: parts.intervalMinutes,
      cronMonthDay: parts.dayOfMonth,
      cronDaysOfWeek: parts.daysOfWeek,
      cronCustom: s.cron,
    },
    t,
    time,
  );
}
export function ScheduleSummary({
  job,
  mobile = false,
}: {
  job: CronJob;
  mobile?: boolean;
}) {
  const { t } = useTranslation();
  const schedule = job.schedule;
  const zone = schedule.timezone || "UTC";
  const label = scheduleLabel(job, t);
  const repeat = schedule.type === "once" && schedule.repeat_every_days;
  const interval = repeat
    ? t("cronJobs.repeatEveryPrefix") +
      " " +
      repeat +
      " " +
      t("cronJobs.repeatEverySuffix")
    : "";
  return (
    <ResponsiveDetail
      key={job.id}
      compact={mobile}
      title={t("cronJobs.editor.plan")}
      triggerTitle={t("cronJobs.nextRun")}
      triggerClassName={styles.cronText}
      bodyClassName={mobile ? styles.sheetDetails : styles.scheduleDetails}
      trigger={
        <>
          <span>{label}</span> <ChevronDown size={14} aria-hidden />
          <span className={styles.zone}>
            {zone}
            {interval && " · " + interval}
          </span>
        </>
      }
    >
      <div>{job.name}</div>
      <NextRun key={zone} id={job.id} zone={zone} />
      <dl className={styles.facts}>
        <dt>{t("cronJobs.scheduleTimezone")}</dt>
        <dd>{zone}</dd>
        <dt>
          {t(
            schedule.type === "once"
              ? "cronJobs.onceRunAt"
              : "cronJobs.cronType",
          )}
        </dt>
        <dd>{label}</dd>
        {schedule.type === "once" && repeat && (
          <>
            <dt>{t("cronJobs.repeatFrequency")}</dt>
            <dd>{interval}</dd>
            {schedule.repeat_end_type === "count" ? (
              <>
                <dt>{t("cronJobs.repeatCount")}</dt>
                <dd>{schedule.repeat_count}</dd>
              </>
            ) : schedule.repeat_end_type === "until" &&
              schedule.repeat_until ? (
              <>
                <dt>{t("cronJobs.repeatUntil")}</dt>
                <dd>{formatTime(schedule.repeat_until, zone)}</dd>
              </>
            ) : (
              <>
                <dt>{t("cronJobs.repeatEndType")}</dt>
                <dd>{t("cronJobs.repeatEndNever")}</dd>
              </>
            )}
          </>
        )}
      </dl>
      {schedule.type === "cron" && (
        <details>
          <summary>{t("cronJobs.cronExpression")}</summary>
          <code>{schedule.cron}</code>
          <div>{t("cronJobs.cronFormatHint")}</div>
        </details>
      )}
    </ResponsiveDetail>
  );
}

function formatTime(value: string, zone: string) {
  if (!/(?:Z|[+-]\d\d:?\d\d)$/i.test(value))
    return value.replace("T", " ").slice(0, 16);
  try {
    return dayjs(value).tz(zone).format("YYYY-MM-DD HH:mm");
  } catch {
    return value;
  }
}
