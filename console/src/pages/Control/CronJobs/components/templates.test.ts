import { describe, it, expect, vi, afterEach } from "vitest";
import dayjs from "dayjs";
import { CRON_TEMPLATES, isFutureStart } from "./templates";

describe("CRON_TEMPLATES", () => {
  it("is an array with 10 items", () => {
    expect(Array.isArray(CRON_TEMPLATES)).toBe(true);
    expect(CRON_TEMPLATES).toHaveLength(10);
  });

  it("every template has all required fields", () => {
    const requiredFields = [
      "id",
      "category",
      "titleKey",
      "descriptionKey",
      "frequencyKey",
      "source",
      "tags",
      "showInCalendarRecommended",
      "toFormValues",
    ] as const;

    for (const template of CRON_TEMPLATES) {
      for (const field of requiredFields) {
        expect(
          template,
          `template "${template.id}" missing field "${field}"`,
        ).toHaveProperty(field);
      }
    }
  });

  it('every template\'s source is "builtin"', () => {
    for (const template of CRON_TEMPLATES) {
      expect(template.source, `template "${template.id}" source`).toBe(
        "builtin",
      );
    }
  });

  it("toFormValues('UTC') on a cron template returns scheduleType 'cron' and schedule.timezone 'UTC'", () => {
    // CRON_TEMPLATES[0] = daily_tech_news_brief, category: "cron"
    const cronTemplate = CRON_TEMPLATES[0];
    expect(cronTemplate.category).toBe("cron");

    const values = cronTemplate.toFormValues("UTC") as Record<string, unknown>;
    expect(values.scheduleType).toBe("cron");
    expect((values.schedule as Record<string, unknown>).timezone).toBe("UTC");
  });

  it("toFormValues('America/New_York') on an once template returns scheduleType 'once' and schedule.timezone 'America/New_York'", () => {
    // CRON_TEMPLATES[4] = once_text_birthday_reminder, category: "once"
    const onceTemplate = CRON_TEMPLATES[4];
    expect(onceTemplate.category).toBe("once");

    const values = onceTemplate.toFormValues("America/New_York") as Record<
      string,
      unknown
    >;
    expect(values.scheduleType).toBe("once");
    expect((values.schedule as Record<string, unknown>).timezone).toBe(
      "America/New_York",
    );
  });

  it("agent-type template has task_type 'agent' and a request object; text-type has a different task_type and a text string", () => {
    // CRON_TEMPLATES[0] = daily_tech_news_brief, agent type
    const agentValues = CRON_TEMPLATES[0].toFormValues("UTC") as Record<
      string,
      unknown
    >;
    expect(agentValues.task_type).toBe("agent");
    expect(agentValues.request).toBeDefined();
    expect(typeof agentValues.request).toBe("object");

    // CRON_TEMPLATES[2] = pomodoro_break_reminder, text type
    const textValues = CRON_TEMPLATES[2].toFormValues("UTC") as Record<
      string,
      unknown
    >;
    expect(textValues.task_type).not.toBe("agent");
    expect(typeof textValues.text).toBe("string");
  });
});
describe("template wall time", () => {
  afterEach(() => vi.useRealTimers());
  it("uses actual local dates across year boundaries and keeps counts", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T12:30:00Z"));
    for (const template of CRON_TEMPLATES.slice(4, 6)) {
      expect(template.toFormValues("Asia/Shanghai").onceRunAt).toBeNull();
    }
    for (const template of CRON_TEMPLATES.slice(6, 8)) {
      const east = template.toFormValues("Asia/Shanghai");
      const west = template.toFormValues("America/New_York");
      expect(dayjs(east.onceRunAt as dayjs.Dayjs).format("YYYY-MM-DD")).toBe(
        "2027-01-01",
      );
      expect(dayjs(west.onceRunAt as dayjs.Dayjs).format("YYYY-MM-DD")).toBe(
        "2026-12-31",
      );
      expect(east).toMatchObject({
        onceRepeatCount: 14,
        onceRepeatEveryDays: 1,
        onceRepeatEndType: "count",
      });
    }
  });
  it("selects the next Friday separately for each time and uses a calendar-month cutoff", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-25T00:30:00Z"));
    const [meeting, summary] = CRON_TEMPLATES.slice(8).map((x) =>
      x.toFormValues("Asia/Shanghai"),
    );
    expect((meeting.onceRunAt as dayjs.Dayjs).format("YYYY-MM-DD HH:mm")).toBe(
      "2026-12-25 08:45",
    );
    expect((summary.onceRunAt as dayjs.Dayjs).format("YYYY-MM-DD HH:mm")).toBe(
      "2027-01-01 08:30",
    );
    expect(
      (summary.onceRepeatUntil as dayjs.Dayjs).format("YYYY-MM-DD HH:mm"),
    ).toBe("2027-02-28 23:59");
    expect(summary).toMatchObject({
      onceRepeatEveryDays: 7,
      onceRepeatEndType: "until",
    });
  });
  it("rejects past and skipped wall times in the chosen zone", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-03-01T06:00:00Z"));
    const time = dayjs.utc("2026-03-01T09:00");
    expect(isFutureStart(time, "Asia/Shanghai")).toBe(false);
    expect(isFutureStart(time, "America/New_York")).toBe(true);
    expect(
      isFutureStart(dayjs.utc("2026-03-08T02:30"), "America/New_York"),
    ).toBe(false);
  });
  it("keeps the hourly minute list, weekday restriction and template metadata", () => {
    expect(CRON_TEMPLATES[2].toFormValues("UTC")).toMatchObject({
      cronType: "custom",
      cronCustom: "*/25 9-17 * * 1-5",
      meta: { template_id: "pomodoro_break_reminder" },
    });
  });
});
