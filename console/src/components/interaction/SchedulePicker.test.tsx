import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SchedulePicker } from "./SchedulePicker";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));

describe("SchedulePicker", () => {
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
it("returns from advanced without rewriting the original schedule", () => {
  const changed = vi.fn();
  render(<SchedulePicker value="05 09 * * wed,mon" onChange={changed} />);
  fireEvent.click(screen.getByText("common.advancedSettings"));
  fireEvent.click(screen.getByText("cronJobs.cronTypeWeekly"));
  expect(changed).not.toHaveBeenCalled();
  const hour = screen.getByRole("spinbutton", { name: /runtimeDesign.hour/ });
  fireEvent.keyDown(hour, { key: "ArrowUp" });
  expect(changed).toHaveBeenCalledWith("5 10 * * mon,wed");
});
it("does not replace a complex expression without confirmation", () => {
  const changed = vi.fn();
  render(<SchedulePicker value="0 */4 * * *" onChange={changed} />);
  fireEvent.click(screen.getByText("cronJobs.cronTypeDaily"));
  expect(screen.getByText("runtimeDesign.scheduleLoss")).toBeVisible();
  expect(changed).not.toHaveBeenCalled();
});
it("hands off the complete hour to minutes when typing 1435", () => {
  const changed = vi.fn();
  const { rerender } = render(
    <SchedulePicker value="0 9 * * *" onChange={changed} />,
  );
  const hour = screen.getByRole("spinbutton", { name: /runtimeDesign.hour/ });
  const minute = screen.getByRole("spinbutton", {
    name: /runtimeDesign.minute/,
  });
  hour.focus();
  for (const key of "14") fireEvent.keyDown(hour, { key });
  expect(minute).toHaveFocus();
  expect(changed).toHaveBeenCalledTimes(1);
  expect(changed).toHaveBeenLastCalledWith("0 14 * * *");
  rerender(<SchedulePicker value="0 14 * * *" onChange={changed} />);
  for (const key of "35") fireEvent.keyDown(minute, { key });
  expect(changed).toHaveBeenLastCalledWith("35 14 * * *");
});
