import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SchedulePicker } from "./SchedulePicker";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));

describe("SchedulePicker", () => {
  it("keeps the current minute when switching a schedule to hourly", () => {
    const onChange = vi.fn();
    render(<SchedulePicker value="30 18 * * *" onChange={onChange} />);

    fireEvent.click(screen.getByText("cronJobs.cronTypeHourly"));

    expect(onChange).toHaveBeenCalledWith("30 * * * *");
  });

  it("loads and edits an existing hourly schedule", () => {
    const onChange = vi.fn();
    render(<SchedulePicker value="59 * * * *" onChange={onChange} />);

    expect(
      screen.getByRole("radio", { name: "cronJobs.cronTypeHourly" }),
    ).toBeChecked();
    expect(
      screen.getByRole("spinbutton", { name: "cronJobs.cronMinuteOfHour" }),
    ).toHaveValue("59");
    expect(screen.getByText("59 * * * *", { selector: "code" })).toBeVisible();
    expect(onChange).not.toHaveBeenCalled();

    fireEvent.change(
      screen.getByRole("spinbutton", { name: "cronJobs.cronMinuteOfHour" }),
      { target: { value: "58" } },
    );

    expect(onChange).toHaveBeenCalledWith("58 * * * *");
  });

  it("edits the interval and minute of a stepped hourly expression", () => {
    const onChange = vi.fn();
    render(<SchedulePicker value="17 */6 * * *" onChange={onChange} />);
    const interval = screen.getByRole("spinbutton", {
      name: "cronJobs.cronHourInterval",
    });
    expect(interval).toHaveValue("6");
    fireEvent.change(interval, { target: { value: "3" } });
    expect(onChange).toHaveBeenCalledWith("17 */3 * * *");
    fireEvent.change(
      screen.getByRole("spinbutton", { name: "cronJobs.cronMinuteOfHour" }),
      {
        target: { value: "18" },
      },
    );
    expect(onChange).toHaveBeenLastCalledWith("18 */6 * * *");
  });

  it("preserves advanced expressions until the user explicitly changes the schedule", () => {
    const onChange = vi.fn();
    render(<SchedulePicker value="0 9 * * 0" onChange={onChange} />);
    expect((screen.getByRole("textbox") as HTMLInputElement).value).toBe(
      "0 9 * * 0",
    );
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "*/15 * * * *" },
    });
    expect(onChange).toHaveBeenCalledWith("*/15 * * * *");
  });

  it("keeps the current time when changing daily to weekly", () => {
    const onChange = vi.fn();
    render(<SchedulePicker value="30 18 * * *" onChange={onChange} />);
    fireEvent.click(screen.getByText("cronJobs.cronTypeWeekly"));
    expect(onChange).toHaveBeenCalledWith("30 18 * * mon");
  });
});
