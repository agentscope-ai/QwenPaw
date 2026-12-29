import { parseAtInTimezone } from "../calendar";
import {
  type ComponentPropsWithoutRef,
  type MutableRefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Button, Card, Popover } from "@agentscope-ai/design";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import dayjs from "dayjs";
import type { CronJobSpecOutput } from "@/api/types";
import styles from "../index.module.less";

type Event = { job: CronJobSpecOutput; runAtInUserTimezone: dayjs.Dayjs };
type Props = {
  month: dayjs.Dayjs;
  days: dayjs.Dayjs[];
  events: Record<string, Event[]>;
  zone: string;
  compact: boolean;
  editing: boolean;
  empty: boolean;
  onMonth: (month: dayjs.Dayjs) => void;
  onEdit: (job: CronJobSpecOutput) => void;
};
const key = (date: dayjs.Dayjs) => date.format("YYYY-MM-DD");
const weekdayKeys = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const arrows = new Map([
  ["ArrowLeft", -1],
  ["ArrowRight", 1],
  ["ArrowDown", 7],
  ["ArrowUp", -7],
]);

// React removes the focused node before the parent layout effect runs.
// Capture ownership at unmount, not when the timezone request starts.
function AgendaButton({
  lostFocus,
  ...props
}: ComponentPropsWithoutRef<"button"> & {
  lostFocus: MutableRefObject<boolean>;
}) {
  const button = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const node = button.current;
    return () => {
      if (node && node === document.activeElement) lostFocus.current = true;
    };
  }, [lostFocus]);
  return <button {...props} ref={button} />;
}

export function JobCalendar({
  month,
  days,
  events,
  zone,
  compact,
  editing,
  empty,
  onMonth,
  onEdit,
}: Props) {
  const { t, i18n } = useTranslation();
  const today = dayjs().tz(zone);
  const [selected, setSelected] = useState<string>();
  const [popup, setPopup] = useState(false);
  const grid = useRef<HTMLDivElement>(null);
  const returning = useRef<string | null>(null);
  const agenda = useRef<HTMLDivElement>(null);
  const current =
    selected && days.some((day) => key(day) === selected)
      ? selected
      : key(month.isSame(today, "month") ? today : month.startOf("month"));
  const items = events[current] ?? [];
  const hasMonthEvents = days.some(
    (day) => day.month() === month.month() && events[key(day)]?.length,
  );
  const coveredByMonthHint =
    compact && !hasMonthEvents && current.startsWith(month.format("YYYY-MM-"));
  // Tab can reach the active day before the initial timezone is known.
  // Only transfer focus if that particular cell was actually removed.
  const activeDay = useRef<HTMLButtonElement | null>(null);
  const removedDay = useRef<HTMLButtonElement | null>(null);
  const trackDay = useCallback((node: HTMLButtonElement | null) => {
    if (!node && activeDay.current === document.activeElement) {
      removedDay.current = activeDay.current;
    }
    activeDay.current = node;
  }, []);
  const lostAgendaFocus = useRef(false);
  const focusRequest = useRef<string | null>(null);
  const focusDate = (value: string) =>
    grid.current
      ?.querySelector<HTMLButtonElement>('[data-day="' + value + '"]')
      ?.focus();
  // Apply keyboard focus in the same commit, never on a later API response.
  useLayoutEffect(() => {
    const requested = focusRequest.current;
    focusRequest.current = null;
    const restoreAgenda = lostAgendaFocus.current;
    lostAgendaFocus.current = false;
    const removed = removedDay.current;
    removedDay.current = null;
    if (
      requested === current ||
      (removed &&
        !removed.isConnected &&
        !editing &&
        document.activeElement === document.body)
    ) {
      focusDate(current);
    } else if (
      restoreAgenda &&
      !editing &&
      (compact || popup) &&
      document.activeElement === document.body
    ) {
      const list = agenda.current;
      const target =
        list?.querySelector<HTMLButtonElement>("button[data-job]") ??
        list?.querySelector<HTMLButtonElement>("button");
      if (target) target.focus();
      else focusDate(current);
    }
  });
  const close = () => {
    setPopup(false);
    focusDate(current);
  };
  const go = (date: dayjs.Dayjs, focus = false) => {
    setPopup(false);
    const next = key(date);
    onMonth(date);
    setSelected(next);
    if (focus) {
      if (current === next) focusDate(next);
      else focusRequest.current = next;
    }
  };
  const format = (date: dayjs.Dayjs, options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(i18n.language, {
      ...options,
      timeZone: "UTC",
    }).format(dayjs.utc(key(date)).toDate());
  useEffect(() => {
    if (compact) setPopup(false);
    if (editing || !returning.current) return;
    if (!compact) setPopup(true);
  }, [compact, editing]);
  useEffect(() => {
    if (editing || (!popup && !compact)) return;
    const frame = requestAnimationFrame(() => {
      const list = agenda.current;
      if (!list) return;
      const target = Array.from(list.querySelectorAll("button")).find(
        (b) => b.dataset.job === returning.current,
      );
      if (returning.current || !compact)
        (target ?? list.querySelector("button") ?? list).focus();
      returning.current = null;
    });
    return () => cancelAnimationFrame(frame);
  }, [editing, popup, compact, current]);
  const dayList = (
    <div
      className={styles.agenda}
      ref={agenda}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          close();
        }
      }}
    >
      <div className={styles.agendaHeader}>
        <strong>
          {format(dayjs.utc(current), {
            month: "short",
            day: "numeric",
            weekday: "short",
          })}
        </strong>
        <span>{t("cronJobs.surfaces.count", { count: items.length })}</span>
        {!compact && (
          <Button
            type="text"
            aria-label={t("common.close")}
            icon={<X size={15} />}
            onClick={close}
          />
        )}
      </div>
      {!items.length && !coveredByMonthHint && (
        <p className={styles.calendarEmptyHint}>
          {t("cronJobs.surfaces.emptyDay")}
        </p>
      )}
      {items.map(({ job, runAtInUserTimezone }) => (
        <AgendaButton
          lostFocus={lostAgendaFocus}
          className={styles.agendaItem}
          type="button"
          key={job.id + runAtInUserTimezone.valueOf()}
          data-job={job.id}
          onClick={() => {
            returning.current = job.id;
            setPopup(false);
            onEdit(job);
          }}
        >
          <time>{runAtInUserTimezone.format("HH:mm")}</time>
          <span>
            {job.name}
            {job.schedule.type === "once" && job.schedule.repeat_every_days && (
              <small>
                {t("cronJobs.repeatEveryPrefix")}{" "}
                {job.schedule.repeat_every_days}{" "}
                {t("cronJobs.repeatEverySuffix")}
                {job.schedule.repeat_end_type === "count" &&
                  " · " +
                    t("cronJobs.repeatCount") +
                    " " +
                    job.schedule.repeat_count}
                {job.schedule.repeat_end_type === "until" &&
                  job.schedule.repeat_until &&
                  " · " +
                    t("cronJobs.repeatUntil") +
                    " " +
                    parseAtInTimezone(
                      job.schedule.repeat_until,
                      job.schedule.timezone || "UTC",
                    )
                      .tz(zone)
                      .format("YYYY-MM-DD")}
              </small>
            )}
          </span>
          {!job.enabled && <small>{t("cronJobs.editor.off")}</small>}
          <ChevronRight size={14} />
        </AgendaButton>
      ))}
    </div>
  );
  return (
    <Card className={styles.calendarCard} styles={{ body: { padding: 0 } }}>
      <div className={styles.calendarHeader}>
        <Button
          type="text"
          icon={<ChevronLeft size={18} />}
          aria-label={t("cronJobs.previousMonth")}
          onClick={() => go(month.startOf("month").subtract(1, "month"))}
        />
        <strong aria-live="polite">
          {format(month, { month: "long", year: "numeric" })}
        </strong>
        <Button
          type="text"
          icon={<ChevronRight size={18} />}
          aria-label={t("cronJobs.nextMonth")}
          onClick={() => go(month.startOf("month").add(1, "month"))}
        />
        <Button onClick={() => go(today, true)}>
          {t("cronJobs.surfaces.today")}
        </Button>
      </div>
      <div ref={grid} className={styles.calendarGrid} data-compact={compact}>
        {days.slice(0, 7).map((date) => (
          <span key={date.day()}>
            {t("cronJobs.cronDay" + weekdayKeys[date.day()])}
          </span>
        ))}
        {!hasMonthEvents && (
          <div className={styles.calendarEmptyHint}>
            {t(
              empty
                ? "cronJobs.calendarEmptyHint"
                : "cronJobs.surfaces.emptyMonth",
            )}
          </div>
        )}
        {days.map((day) => {
          const k = key(day),
            list = events[k] ?? [],
            active = k === current;
          const cell = (
            <button
              type="button"
              key={k}
              ref={active ? trackDay : undefined}
              data-day={k}
              aria-pressed={active}
              aria-current={k === key(today) ? "date" : undefined}
              aria-label={
                format(day, { dateStyle: "full" }) +
                " · " +
                t("cronJobs.surfaces.count", { count: list.length })
              }
              tabIndex={active ? 0 : -1}
              className={styles.calendarCell}
              data-muted={day.month() !== month.month()}
              onClick={() => {
                // Selecting an adjacent day must not switch the visible month.
                onMonth(month);
                setSelected(k);
                if (!compact && !active) setPopup(true);
              }}
              onKeyDown={(e) => {
                const n = arrows.get(e.key);
                if (n) {
                  e.preventDefault();
                  go(day.add(n, "day"), true);
                }
              }}
            >
              <span>{day.date()}</span>
              {compact ? (
                list.length > 0 && <small>{list.length}</small>
              ) : (
                <>
                  {list.slice(0, 2).map(({ job, runAtInUserTimezone }) => (
                    <span
                      key={job.id + runAtInUserTimezone.valueOf()}
                      className={styles.chip}
                      data-off={!job.enabled}
                    >
                      <time>{runAtInUserTimezone.format("HH:mm")}</time>
                      <span>{job.name}</span>
                    </span>
                  ))}
                  {list.length > 2 && (
                    <small>
                      {t("cronJobs.calendarMoreItems", {
                        count: list.length - 2,
                      })}
                    </small>
                  )}
                </>
              )}
            </button>
          );
          return compact ? (
            cell
          ) : (
            <Popover
              key={k}
              trigger="click"
              placement="right"
              arrow={false}
              autoAdjustOverflow
              open={popup && active && !editing}
              onOpenChange={(visible) => {
                if (visible) setSelected(k);
                if (visible || active) setPopup(visible);
              }}
              content={active ? dayList : null}
            >
              {cell}
            </Popover>
          );
        })}
      </div>
      {compact && dayList}
    </Card>
  );
}
