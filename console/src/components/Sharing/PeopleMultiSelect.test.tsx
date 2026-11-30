import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import PeopleMultiSelect from "./PeopleMultiSelect";

function Picker() {
  const [ids, setIds] = useState<string[]>([]);
  return (
    <PeopleMultiSelect
      people={[
        { id: "one", username: "alice", display_name: "小艾" },
        { id: "two", username: "bob", display_name: "小博" },
      ]}
      selectedIds={ids}
      onChange={setIds}
    />
  );
}

describe("PeopleMultiSelect", () => {
  it("searches by nickname, selects with keyboard, and removes a named chip", async () => {
    const user = userEvent.setup();
    render(<Picker />);
    const input = screen.getByRole("combobox", { name: "选择分享对象" });
    await user.type(input, "小艾");
    expect(await screen.findByText("alice")).toBeInTheDocument();
    expect(screen.queryByText("bob")).not.toBeInTheDocument();
    fireEvent.keyDown(input, { key: "ArrowDown", keyCode: 40 });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
    fireEvent.keyDown(input, { key: "Escape", keyCode: 27 });
    expect(
      await screen.findByRole("button", { name: "移除小艾" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "移除小艾" }));
    expect(screen.getByText("已选择 0 人")).toBeInTheDocument();
  });
});
