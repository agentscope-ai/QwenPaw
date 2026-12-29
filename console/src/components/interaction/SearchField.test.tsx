import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { it, expect, vi } from "vitest";
import { SearchField } from "./SearchField";
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
function setup(mode: "instant" | "submit", enterOnly = false) {
  const submit = vi.fn(),
    change = vi.fn();
  function Host() {
    const [value, setValue] = useState("");
    const props =
      mode === "instant"
        ? ({ mode } as const)
        : ({ mode, enterOnly, onSubmit: submit } as const);
    return (
      <SearchField
        {...props}
        value={value}
        onChange={(v) => {
          change(v);
          setValue(v);
        }}
        placeholder="Find"
      />
    );
  }
  render(<Host />);
  return {
    user: userEvent.setup(),
    input: screen.getByLabelText("Find"),
    change,
    submit,
  };
}
it("filters immediately and leaves slash ownership with the host", async () => {
  const { input, user, change } = setup("instant");
  await user.keyboard("/");
  expect(input).not.toHaveFocus();
  await user.type(input, "ab");
  expect(change.mock.calls).toEqual([["a"], ["ab"]]);
  await user.tab();
  expect(screen.getByLabelText("tools.clearQuery")).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(input).toHaveFocus();
  expect(change.mock.calls).toEqual([["a"], ["ab"], [""]]);
});
it.each([false, true])(
  "keeps a draft until commit and clears once (enterOnly %s)",
  async (enterOnly) => {
    const { input, user, submit } = setup("submit", enterOnly);
    await user.type(input, "中文");
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
    fireEvent.keyUp(input, { key: "Enter" });
    fireEvent.keyDown(input, { key: "Escape" });
    fireEvent.compositionEnd(input);
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229, isComposing: true });
    fireEvent.keyUp(input, { key: "Enter" });
    expect(input).toHaveValue("中文");
    expect(submit).not.toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(submit.mock.calls).toEqual([["中文"]]);
    await user.click(screen.getByLabelText("tools.clearQuery"));
    expect(input).toHaveFocus();
    expect(submit.mock.calls).toEqual([["中文"], [""]]);
    await user.type(input, "a{Backspace}");
    expect(submit.mock.calls).toEqual([["中文"], [""], [""]]);
    await user.type(input, "x{Escape}");
    expect(input).toHaveValue("");
    expect(submit).toHaveBeenCalledTimes(4);
  },
);
it("uses the icon button to submit once", async () => {
  const { input, user, submit } = setup("submit");
  await user.type(input, "request");
  await user.click(screen.getByRole("button", { name: "common.search" }));
  expect(submit.mock.calls).toEqual([["request"]]);
});
