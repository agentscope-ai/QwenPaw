import dayjs, { type Dayjs } from "dayjs";

import utc from "dayjs/plugin/utc";
import timezone from "dayjs/plugin/timezone";

dayjs.extend(utc);
dayjs.extend(timezone);

export function getCalendarDays(calendarMonth: Dayjs): Dayjs[] {
  const monthStart = calendarMonth.startOf("month");
  const calendarStart = monthStart.startOf("week");
  return Array.from({ length: 42 }, (_, index) =>
    calendarStart.add(index, "day"),
  );
}

export function getCalendarWeekLabels(calendarDays: Dayjs[]): string[] {
  return calendarDays.slice(0, 7).map((day) => day.format("dd"));
}

export const parseAtInTimezone = (timeText: string, timezoneName: string) => {
  const hasOffset = /([zZ]|[+-]\d{2}:?\d{2})$/.test(timeText);
  if (hasOffset) {
    return dayjs(timeText).tz(timezoneName);
  }
  return dayjs.tz(timeText, timezoneName);
};
