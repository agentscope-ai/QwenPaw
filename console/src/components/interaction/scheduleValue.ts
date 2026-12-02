const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

type PresetSchedule =
  | { mode: "hourly"; minute: number; hours: number }
  | { mode: "daily" | "weekly"; minutes: number; days: string[] };

export function readSchedule(value: string): PresetSchedule | null {
  const match =
    /^(\d{1,2})\s+(\d{1,2}|\*(?:\/\d{1,2})?)\s+\*\s+\*\s+(\*|[a-z,]+)$/.exec(
      value.trim(),
    );
  if (!match) return null;
  const [, minuteField, hour, weekday] = match;
  const minute = Number(minuteField);
  if (minute > 59) return null;
  if (hour.startsWith("*")) {
    const hours = hour === "*" ? 1 : Number(hour.slice(2));
    return weekday === "*" && hours >= 1 && hours <= 23
      ? { mode: "hourly", minute, hours }
      : null;
  }
  if (Number(hour) > 23) return null;
  const selected = weekday === "*" ? [] : weekday.split(",");
  if (selected.some((day) => !days.includes(day))) return null;
  return {
    mode: selected.length ? "weekly" : "daily",
    minutes: Number(hour) * 60 + minute,
    days: selected,
  };
}

export function writeHourlySchedule(minute: number, hours = 1) {
  const hour = hours === 1 ? "*" : `*/${hours}`;
  return `${minute} ${hour} * * *`;
}

export function writeSchedule(minutes: number, selected: string[]) {
  const ordered = days.filter((day) => selected.includes(day));
  return `${minutes % 60} ${Math.floor(minutes / 60)} * * ${
    ordered.length ? ordered.join(",") : "*"
  }`;
}

export const scheduleDays = days;
