import { WeekdaySelector } from "./WeekdaySelector";
import { useRef, useState } from "react";
import { Input, Segmented } from "antd";
import { Clock3 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SharedModal } from "./SharedModal";
import { readSchedule, writeSchedule } from "./scheduleValue";
import styles from "./SchedulePicker.module.less";

const pad = (value: number) => String(value).padStart(2, "0");
function ClockPart({
  label,
  value,
  max,
  disabled,
  commit,
}: {
  label: string;
  value: number;
  max: number;
  disabled?: boolean;
  commit: (value: number) => void;
}) {
  const [digit, setDigit] = useState("");
  const typedAt = useRef(0);
  const pending = useRef("");
  function stage(next: string) {
    pending.current = next;
    setDigit(next);
  }
  function type(input: string, field: HTMLInputElement) {
    if (!/^\d{1,2}$/.test(input)) return;
    const next =
      (Date.now() - typedAt.current < 1200 && input.length === 1
        ? pending.current
        : "") + input;
    typedAt.current = Date.now();
    if (+next > max) {
      stage("");
      return;
    }
    if (next.length === 1 && +next * 10 <= max) {
      stage(next);
      return;
    }
    stage("");
    if (+next !== value) commit(+next);
    const sibling = field.parentElement?.querySelectorAll("input")[1];
    if (max === 23) sibling?.focus();
  }
  return (
    <input
      type="text"
      inputMode="numeric"
      autoComplete="off"
      role="spinbutton"
      disabled={disabled}
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={max}
      aria-valuenow={digit ? +digit : value}
      value={pad(digit ? +digit : value)}
      onFocus={(e) => e.currentTarget.select()}
      onClick={(e) => e.currentTarget.select()}
      onBlur={() => {
        if (pending.current && +pending.current !== value)
          commit(+pending.current);
        stage("");
      }}
      onChange={(e) => type(e.target.value, e.currentTarget)}
      onKeyDown={(e) => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        const field = e.currentTarget;
        if (/^\d$/.test(e.key)) {
          e.preventDefault();
          type(e.key, field);
          return;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          stage("");
          return;
        }
        if (e.key === "Enter") {
          e.preventDefault();
          field.blur();
          return;
        }
        if (["ArrowLeft", "ArrowRight", ":"].includes(e.key)) {
          e.preventDefault();
          const parts = field.parentElement?.querySelectorAll("input");
          parts?.[e.key === "ArrowLeft" ? 0 : 1]?.focus();
          return;
        }
        if (e.key === "ArrowUp" || e.key === "ArrowDown") {
          e.preventDefault();
          stage("");
          commit(
            ((digit ? +digit : value) +
              (e.key === "ArrowUp" ? 1 : max) +
              max +
              1) %
              (max + 1),
          );
        }
        if (e.key === "Backspace" || e.key === "Delete") {
          e.preventDefault();
          stage("");
          commit(0);
        }
      }}
    />
  );
}

export function SchedulePicker({
  value = "0 9 * * *",
  onChange,
  disabled,
  id,
}: {
  value?: string;
  onChange?: (value: string) => void;
  disabled?: boolean;
  id?: string;
}) {
  const { t } = useTranslation();
  const [advanced, setAdvanced] = useState(false);
  const [replacement, setReplacement] = useState<{
    from: string;
    to: string;
  }>();
  const parsed = readSchedule(value);
  const minutes = parsed?.minutes ?? 540;
  const days = parsed?.days ?? [];
  const simple = days.length ? "weekly" : "daily";
  const mode = advanced || !parsed ? "custom" : simple;
  const label = t("cronJobs.cronTime");
  return (
    <div id={id} className={styles.picker}>
      <Segmented
        value={mode}
        disabled={disabled}
        aria-label={t("cronJobs.repeatFrequency")}
        options={[
          { value: "daily", label: t("cronJobs.cronTypeDaily") },
          { value: "weekly", label: t("cronJobs.cronTypeWeekly") },
          { value: "custom", label: t("common.advancedSettings") },
        ]}
        onChange={(next) => {
          if (next === "custom") {
            setAdvanced(true);
            return;
          }
          const to = writeSchedule(
            minutes,
            next === "weekly" ? (days.length ? days : ["mon"]) : [],
          );
          if (!parsed) {
            setReplacement({ from: value, to });
            return;
          }
          setAdvanced(false);
          if (next !== simple) onChange?.(to);
        }}
      />
      {mode === "custom" ? (
        <div className={styles.expression}>
          <Input
            value={value}
            disabled={disabled}
            aria-label={t("cronJobs.cronExpression")}
            onChange={(e) => onChange?.(e.target.value)}
          />
          <small>{t("runtimeDesign.cronFields")}</small>
        </div>
      ) : (
        <>
          <div className={styles.time}>
            <Clock3 size={15} aria-hidden />
            <ClockPart
              label={label + " · " + t("runtimeDesign.hour")}
              disabled={disabled}
              value={Math.floor(minutes / 60)}
              max={23}
              commit={(h) =>
                onChange?.(writeSchedule(h * 60 + (minutes % 60), days))
              }
            />
            <span aria-hidden>:</span>
            <ClockPart
              label={label + " · " + t("runtimeDesign.minute")}
              disabled={disabled}
              value={minutes % 60}
              max={59}
              commit={(m) =>
                onChange?.(writeSchedule(minutes - (minutes % 60) + m, days))
              }
            />
          </div>
          {mode === "weekly" && (
            <WeekdaySelector
              label={t("cronJobs.repeatFrequency")}
              variant="inline"
              requireSelection
              disabled={disabled}
              value={days}
              onChange={(next) => onChange?.(writeSchedule(minutes, next))}
            />
          )}
        </>
      )}
      <SharedModal
        open={!!replacement && replacement.from === value && !disabled}
        title={t("runtimeDesign.replaceSchedule")}
        onCancel={() => setReplacement(undefined)}
        onOk={() => {
          if (replacement && replacement.from === value && !disabled) {
            onChange?.(replacement.to);
            setAdvanced(false);
          }
          setReplacement(undefined);
        }}
      >
        <p>{t("runtimeDesign.scheduleLoss")}</p>
        <code>
          {value} → {replacement?.to}
        </code>
      </SharedModal>
    </div>
  );
}
