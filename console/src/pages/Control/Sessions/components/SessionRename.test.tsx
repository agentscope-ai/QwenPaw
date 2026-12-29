// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, it, expect, vi } from "vitest";
import { SessionRename } from "./SessionRename";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
afterEach(cleanup);
function start() {
  const props = {
    name: "Original",
    saving: false,
    cancel: vi.fn(),
    save: vi.fn(),
  };
  const { rerender } = render(<SessionRename {...props} />);
  const input = screen.getByRole<HTMLInputElement>("textbox", {
    name: "chat.contextMenu.rename",
  });
  const change = (value: string) =>
    fireEvent.change(input, { target: { value } });
  const press = (key: string) => fireEvent.keyDown(input, { key });
  const button = (name: string) =>
    screen.getByRole("button", { name: "common." + name });
  return {
    ...props,
    input,
    change,
    press,
    button,
    setSaving: (saving: boolean) =>
      rerender(<SessionRename {...props} saving={saving} />),
  };
}
it("selects only the editable name, with explicit commit and cancel", () => {
  const { input, name, button } = start();
  expect(screen.getAllByRole("textbox")).toHaveLength(1);
  expect(input).toHaveFocus();
  expect(input.selectionStart).toBe(0);
  expect(input.selectionEnd).toBe(name.length);
  expect(button("save")).toBeEnabled();
  expect(button("cancel")).toBeEnabled();
});
it.each(["", "  ", " New name "])(
  "preserves optional name %j exactly",
  (value) => {
    const { save, change, press } = start();
    change(value);
    press("Enter");
    expect(save).toHaveBeenCalledExactlyOnceWith(value);
  },
);
it("does not write on blur or Escape", () => {
  const { input, save, cancel, change, press } = start();
  change("Draft");
  fireEvent.blur(input);
  press("Escape");
  expect(save).not.toHaveBeenCalled();
  expect(cancel).toHaveBeenCalledOnce();
});
it("does not submit unchanged input", () => {
  const { save, cancel, press } = start();
  press("Enter");
  expect(save).not.toHaveBeenCalled();
  expect(cancel).toHaveBeenCalledOnce();
});
it("ignores composition Enter and Escape including keyCode 229", () => {
  const { input, save, cancel, change, press } = start();
  change("输入");
  fireEvent.compositionStart(input);
  press("Enter");
  press("Escape");
  fireEvent.compositionEnd(input);
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  expect(save).not.toHaveBeenCalled();
  expect(cancel).not.toHaveBeenCalled();
  press("Enter");
  expect(save).toHaveBeenCalledExactlyOnceWith("输入");
});
it("locks the editor during a write and keeps the failed draft for retry", () => {
  const { save, cancel, input, change, button, press, setSaving } = start();
  change("Draft");
  fireEvent.click(button("save"));
  setSaving(true);
  expect(input).toBeDisabled();
  expect(button("save")).toBeDisabled();
  expect(button("cancel")).toBeDisabled();
  press("Escape");
  press("Enter");
  expect(save).toHaveBeenCalledExactlyOnceWith("Draft");
  expect(cancel).not.toHaveBeenCalled();
  setSaving(false);
  expect(input).toHaveValue("Draft");
  expect(input).toHaveFocus();
  fireEvent.click(button("cancel"));
  expect(cancel).toHaveBeenCalledOnce();
});
