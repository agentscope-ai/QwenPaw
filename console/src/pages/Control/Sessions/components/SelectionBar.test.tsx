// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, it, expect, vi } from "vitest";
import { SelectionBar } from "./SelectionBar";
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, o?: { count: number }) => (o ? key + " " + o.count : key),
  }),
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const props = {
  compact: false,
  archived: true,
  batch: false,
  blocked: false,
  pending: false,
  picked: 0,
  total: 10,
  count: 0,
  outside: 0,
  sort: <button>Sort</button>,
  toggle: vi.fn(),
  review: vi.fn(),
  exit: vi.fn(),
};
it("retains the same page checkbox while replacing headings with selection actions", () => {
  const { rerender } = render(<SelectionBar {...props} />);
  const all = screen.getByRole("checkbox", { name: "sessions.page" });
  all.focus();
  fireEvent.click(all);
  expect(props.toggle).toHaveBeenCalledWith(true);
  rerender(<SelectionBar {...props} batch count={2} picked={1} outside={1} />);
  expect(all).toHaveFocus();
  expect(all).toBePartiallyChecked();
  expect(screen.queryByText("Sort")).toBeNull();
  expect(screen.getByText("sessions.outside 1")).toBeVisible();
  const restore = screen.getByRole("button", { name: "sessions.restore" });
  fireEvent.click(restore);
  expect(props.review).toHaveBeenCalledWith("restore", restore);
});
it("keeps hidden targets actionable even with no matches, and separates exit from writes", () => {
  render(
    <SelectionBar
      {...props}
      archived={false}
      batch
      count={2}
      total={0}
      outside={2}
    />,
  );
  expect(screen.getByRole("checkbox")).toBeDisabled();
  for (const [label, op] of [
    ["sessions.archive.action", "archive"],
    ["common.delete", "delete"],
  ]) {
    const button = screen.getByRole("button", { name: label });
    fireEvent.click(button);
    expect(props.review).toHaveBeenCalledWith(op, button);
  }
  fireEvent.click(
    screen.getByRole("button", { name: "sessions.cancelSelection" }),
  );
  expect(props.exit).toHaveBeenCalledOnce();
  expect(props.review).toHaveBeenCalledTimes(2);
});
it("starts mobile selection without a destructive action and limits all to loaded rows", () => {
  const { rerender } = render(<SelectionBar {...props} compact batch />);
  expect(screen.queryByRole("button", { name: "common.delete" })).toBeNull();
  const all = screen.getByRole("checkbox", { name: "sessions.loaded" });
  fireEvent.click(all);
  expect(props.toggle).toHaveBeenCalledWith(true);
  rerender(
    <SelectionBar
      {...props}
      compact
      batch
      picked={10}
      count={10}
      blocked
      pending
    />,
  );
  expect(all).toBeChecked();
  expect(all).toBeDisabled();
  for (const btn of screen.getAllByRole("button")) expect(btn).toBeDisabled();
});
