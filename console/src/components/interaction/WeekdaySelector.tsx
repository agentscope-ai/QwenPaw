import { useTranslation } from "react-i18next";

import { scheduleDays as mondayFirst } from "./scheduleValue";
import styles from "./WeekdaySelector.module.less";

type Props = {
  label: string;
  id?: string;
  value?: readonly string[];
  onChange?: (value: string[]) => void;
  disabled?: boolean;
  requireSelection?: boolean;
  variant: "inline" | "grid";
};

/** Controlled, Monday-first selection. Callers convert to their schedule format. */
export function WeekdaySelector({
  label,
  id,
  value = [],
  onChange,
  disabled,
  requireSelection,
  variant,
}: Props) {
  const { i18n } = useTranslation();
  const locale = i18n.resolvedLanguage || i18n.language;
  const short = new Intl.DateTimeFormat(locale, {
    weekday: locale?.startsWith("zh") ? "narrow" : "short",
    timeZone: "UTC",
  });
  const full = new Intl.DateTimeFormat(locale, {
    weekday: "long",
    timeZone: "UTC",
  });
  return (
    <div
      role="group"
      className={styles[variant]}
      aria-label={label}
      onKeyDown={(e) => {
        if (!["Home", "End", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
        const buttons = Array.from(e.currentTarget.querySelectorAll("button"));
        const i = buttons.indexOf(e.target as HTMLButtonElement);
        if (i < 0) return;
        e.preventDefault();
        const n = buttons.length;
        buttons[
          e.key === "Home"
            ? 0
            : e.key === "End"
            ? n - 1
            : (i + (e.key === "ArrowLeft" ? -1 : 1) + n) % n
        ].focus();
      }}
    >
      {mondayFirst.map((day, index) => {
        const date = Date.UTC(2024, 0, 1 + index);
        const selected = value.includes(day);
        const locked = requireSelection && selected && value.length === 1;
        return (
          <button
            type="button"
            key={day}
            id={index === 0 ? id : undefined}
            disabled={disabled}
            aria-pressed={selected}
            aria-disabled={locked}
            aria-label={full.format(date)}
            title={full.format(date)}
            onClick={() => {
              if (!locked)
                onChange?.(
                  mondayFirst.filter((d) =>
                    d === day ? !selected : value.includes(d),
                  ),
                );
            }}
          >
            <span>{short.format(date)}</span>
          </button>
        );
      })}
    </div>
  );
}
