import type { ComponentProps } from "react";
import { DatePicker } from "antd";
import dayjs from "dayjs";

type Props = Pick<
  ComponentProps<typeof DatePicker.RangePicker>,
  "value" | "onChange" | "className" | "classNames" | "presets"
> & { maxDays?: number };

/** Inclusive report dates. The caller owns defaults and dependent filters. */
export function DateRangeControl({ maxDays, ...props }: Props) {
  return (
    <DatePicker.RangePicker
      {...props}
      allowClear={false}
      disabledDate={(current, info) => {
        if (!current || current.isAfter(dayjs(), "day")) return true;
        if (!maxDays || !info?.from) return false;
        return (
          Math.abs(
            current.startOf("day").diff(info.from.startOf("day"), "day"),
          ) >= maxDays
        );
      }}
    />
  );
}
