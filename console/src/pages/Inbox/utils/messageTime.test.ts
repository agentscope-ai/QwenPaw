import { describe, it, expect } from "vitest";
import { receivedTime, mailTime, eventTime, fullTime } from "./messageTime";
describe("Inbox timestamp sources", () => {
  it.each([
    "2026-02-30T12:00:00Z",
    "not-a-date",
    "2026-01-01T09:00:00",
    "2026-01-01T24:00:00Z",
    "",
    undefined,
    0,
    null,
  ])("does not use an invalid receipt or header %s", (value) => {
    expect(receivedTime(value)).toBeNull();
    expect(mailTime(value)).toBeNull();
  });
  it("preserves the instant across offsets and uses seconds", () => {
    const iso = "2025-07-01T23:15:00.000Z";
    const seconds = Date.parse(iso) / 1000;
    expect(receivedTime(seconds)?.toISOString()).toEqual(iso);
    expect(receivedTime("2025-07-01T19:15:00-04:00")?.toISOString()).toEqual(
      iso,
    );
    expect(
      mailTime("Tue, 1 Jul 2025 19:15:00 -0400 (EDT)")?.toISOString(),
    ).toEqual(iso);
    expect(mailTime("30 Feb 2026 12:00:00 +0800")).toBeNull();
    expect(fullTime(eventTime(seconds)!)).toMatch(
      /^2025\/07\/0[12] \d\d:\d\d:00 UTC.* · .+/,
    );
  });
});
