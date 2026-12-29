import { useEffect } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { WeekdaySelector } from "./WeekdaySelector";
import { ResponsiveDetail } from "./ResponsiveDetail";
import { ActionConfirmation } from "./ActionConfirmation";
import { ConditionalSetting } from "./ConditionalSetting";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }),
}));
vi.mock("@agentscope-ai/design", async () => ({
  Popover: (await import("antd")).Popover,
}));

it("navigates without writing and respects the caller's empty selection policy", () => {
  const change = vi.fn();
  const props = { label: "Repeat", value: ["mon"], onChange: change };
  const { rerender } = render(
    <WeekdaySelector {...props} variant="inline" requireSelection />,
  );
  const monday = screen.getByRole("button", { name: "Monday" });
  fireEvent.keyDown(monday, { key: "ArrowLeft" });
  const sunday = screen.getByRole("button", { name: "Sunday" });
  expect(sunday).toHaveFocus();
  fireEvent.click(monday);
  expect(change).not.toHaveBeenCalled();
  fireEvent.click(sunday);
  expect(change).toHaveBeenCalledWith(["mon", "sun"]);
  rerender(<WeekdaySelector {...props} variant="grid" />);
  fireEvent.click(monday);
  expect(change).toHaveBeenLastCalledWith([]);
});

it("exchanges only dependent fields and keeps the switch mounted", () => {
  const section = (enabled: boolean) => (
    <ConditionalSetting
      enabled={enabled}
      header={<button>Toggle</button>}
      summary="6 hours"
    >
      <input aria-label="Interval" />
    </ConditionalSetting>
  );
  const { rerender } = render(section(false));
  expect(screen.getByText("6 hours")).toBeVisible();
  expect(screen.queryByLabelText("Interval")).toBeNull();
  const trigger = screen.getByRole("button");
  trigger.focus();
  rerender(section(true));
  expect(trigger).toHaveFocus();
  expect(screen.getByLabelText("Interval")).toBeVisible();
  expect(screen.queryByText("6 hours")).toBeNull();
});

it("mounts fresh detail on reopen and returns focus from the retry button", async () => {
  const read = vi.fn();
  function Body() {
    useEffect(() => {
      read();
    }, []);
    return <button>Retry</button>;
  }
  render(
    <ResponsiveDetail compact={false} trigger="Schedule" title="Plan">
      <Body />
    </ResponsiveDetail>,
  );
  const button = screen.getByRole("button", { name: "Schedule" });
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(button);
  const retry = await screen.findByRole("button", { name: "Retry" });
  fireEvent.keyDown(button, { key: "Tab" });
  expect(retry).toHaveFocus();
  fireEvent.keyDown(retry, { key: "Escape" });
  expect(button).toHaveFocus();
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(button);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
});

it("separates dismissal from confirmation and blocks pending actions", async () => {
  const close = vi.fn(),
    accept = vi.fn(),
    edit = vi.fn();
  const dialog = (busy: boolean) => (
    <ActionConfirmation
      title="Review"
      confirmLabel="Approve"
      onClose={close}
      busy={busy}
      onConfirm={accept}
      secondary={{ label: "Edit", onClick: edit }}
    >
      Task A
    </ActionConfirmation>
  );
  const { rerender } = render(dialog(false));
  const cancel = await screen.findByText("common.cancel");
  fireEvent.click(cancel);
  expect(close).toHaveBeenCalledTimes(1);
  expect(accept).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Approve"));
  rerender(dialog(true));
  fireEvent.click(screen.getByText("Approve"));
  fireEvent.click(screen.getByText("Edit"));
  expect(accept).toHaveBeenCalledTimes(1);
  expect(edit).not.toHaveBeenCalled();
  expect(screen.getByText("common.close")).toBeVisible();
});
