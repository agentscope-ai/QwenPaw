import { render } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import dayjs, { type Dayjs } from "dayjs";
import { DateRangeControl } from "./DateRangeControl";
const picker = vi.hoisted(() =>
  vi.fn<
    (props: {
      disabledDate: (date: Dayjs, info: { from?: Dayjs }) => boolean;
      allowClear: boolean;
    }) => null
  >(() => null),
);
vi.mock("antd", () => ({ DatePicker: { RangePicker: picker } }));
describe("DateRangeControl", () => {
  it.each([365, undefined])(
    "counts calendar dates inclusively, maximum %s",
    (maxDays) => {
      render(<DateRangeControl maxDays={maxDays} />);
      const { disabledDate, allowClear } =
        picker.mock.calls[picker.mock.calls.length - 1][0];
      expect(allowClear).toBe(false);
      const now = dayjs().startOf("day");
      expect(disabledDate(now, {})).toBe(false);
      expect(disabledDate(now.add(1, "day"), {})).toBe(true);
      const start = now.subtract(365, "day").endOf("day");
      expect(disabledDate(start.add(1, "day"), { from: now })).toBe(false);
      expect(disabledDate(start, { from: now })).toBe(!!maxDays);
      expect(disabledDate(now, { from: start })).toBe(!!maxDays);
    },
  );
});
