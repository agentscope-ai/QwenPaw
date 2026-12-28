import { afterEach, describe, expect, it } from "vitest";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import {
  getCalendarDays,
  getCalendarWeekLabels,
  parseAtInTimezone,
} from "./calendar";

describe("calendar layout", () => {
  afterEach(() => {
    dayjs.locale("en");
  });

  it("starts the Chinese calendar on Monday, including the prior month", () => {
    dayjs.locale("zh-cn");
    const calendarDays = getCalendarDays(dayjs("2026-08-27"));

    expect(calendarDays).toHaveLength(42);
    expect(calendarDays[0].format("YYYY-MM-DD")).toBe("2026-07-27");
    expect(getCalendarWeekLabels(calendarDays)[0]).toBe("一");
  });

  it("keeps Sunday first in English, including across a year boundary", () => {
    const days = getCalendarDays(dayjs("2027-01-01").locale("en"));
    expect(days[0].format("YYYY-MM-DD")).toBe("2026-12-27");
    expect(getCalendarWeekLabels(days)[0]).toBe("Su");
  });

  it("places 2026-08-27 under Thursday in the Chinese locale", () => {
    dayjs.locale("zh-cn");
    const targetDate = dayjs("2026-08-27");
    const calendarDays = getCalendarDays(targetDate);
    const targetColumn =
      calendarDays.findIndex((day) => day.isSame(targetDate, "day")) % 7;

    expect(getCalendarWeekLabels(calendarDays)[targetColumn]).toBe(
      targetDate.format("dd"),
    );
  });
});

it.each([
  "2030-01-02T16:30:00Z",
  "2030-01-03T01:30:00+09:00",
  "2030-01-03T00:30:00",
])("keeps the last occurrence in the calendar's time zone (%s)", (value) => {
  const until = parseAtInTimezone(value, "Asia/Shanghai");
  expect(until.format("YYYY-MM-DD HH:mm")).toBe("2030-01-03 00:30");
  expect(until.tz("America/New_York").format("YYYY-MM-DD")).toBe("2030-01-02");
});
