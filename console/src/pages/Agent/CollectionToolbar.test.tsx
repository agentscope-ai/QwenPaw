import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { it, expect, vi } from "vitest";
import { CollectionToolbar } from "./CollectionToolbar";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

function setup(query = "", withAction = true) {
  const props = {
    query,
    counts: [3, 2, 1],
    status: "enabled",
    onStatus: vi.fn(),
    placeholder: "Find",
    onQuery: vi.fn(),
    searchRef: createRef<HTMLInputElement>(),
    action: withAction ? <button>Action</button> : undefined,
    view: "card" as const,
    onView: vi.fn(),
    matched: 1,
    onReset: vi.fn(),
  };
  render(<CollectionToolbar {...props} />);
  return {
    ...props,
    input: screen.getByRole("textbox"),
    user: userEvent.setup(),
  };
}

it("orders search, optional clear, action and view in the tab sequence", async () => {
  const { input, user, onQuery, onView, onReset, onStatus } = setup("abc");
  input.focus();
  await user.tab();
  expect(screen.getByLabelText("tools.clearQuery")).toHaveFocus();
  await user.tab();
  expect(screen.getByText("Action")).toHaveFocus();
  await user.tab();
  expect(screen.getByLabelText("skills.gridView")).toHaveFocus();
  await user.click(screen.getByLabelText("skills.listView"));
  expect(onView).toHaveBeenCalledWith("list");
  await user.click(screen.getByText("common.all"));
  expect(onStatus).toHaveBeenCalledWith("all");
  await user.click(screen.getByLabelText("tools.clearQuery"));
  expect(onQuery).toHaveBeenCalledWith("");
  expect(input).toHaveFocus();
  expect(onReset).not.toHaveBeenCalled();
  await user.click(screen.getByText("tools.clearFilters"));
  expect(onReset).toHaveBeenCalledOnce();
  expect(input).toHaveFocus();
});

it("skips missing actions and protects input and overlay shortcuts", async () => {
  const { input, user } = setup("", false);
  await user.keyboard("/");
  expect(input).toHaveFocus();
  expect(fireEvent.keyDown(input, { key: "/" })).toBe(true);
  await user.tab();
  const grid = screen.getByLabelText("skills.gridView");
  expect(grid).toHaveFocus();
  render(<div role="dialog" />);
  await user.keyboard("/");
  expect(grid).toHaveFocus();
});

it("leaves candidate cancellation to the IME and consumes search Escape", () => {
  const { input, onQuery, onReset } = setup("文");
  fireEvent.compositionStart(input);
  expect(fireEvent.keyDown(input, { key: "Escape" })).toBe(true);
  fireEvent.compositionEnd(input);
  fireEvent.keyDown(input, { key: "Escape", isComposing: true });
  expect(onQuery).not.toHaveBeenCalled();
  expect(fireEvent.keyDown(input, { key: "Escape" })).toBe(false);
  expect(onQuery).toHaveBeenCalledWith("");
  expect(onReset).not.toHaveBeenCalled();
  expect(input).toHaveFocus();
});

it("does not let a dismissed dialog block slash and Escape", async () => {
  const { user, input, onQuery } = setup("abc");
  render(
    <div hidden>
      <div role="dialog" />
    </div>,
  );
  await user.keyboard("/");
  expect(input).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(onQuery).toHaveBeenCalledWith("");
});

it("uses the selected label text color for its small count", () => {
  setup();
  const label = screen.getByText("tools.filterEnabled");
  expect(getComputedStyle(screen.getByText("2")).color).toBe(
    getComputedStyle(label).color,
  );
});
