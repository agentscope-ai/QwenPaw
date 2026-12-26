import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SkillPoolSortDropdown } from "./SkillPoolSortDropdown";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@agentscope-ai/design", async () => {
  const antd = await vi.importActual<typeof import("antd")>("antd");
  return { Button: antd.Button, Dropdown: antd.Dropdown };
});

describe("SkillPoolSortDropdown", () => {
  it("renders the active sort and reports field selections", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <SkillPoolSortDropdown
        sort={{ field: "name", direction: "asc" }}
        onChange={onChange}
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "skillPool.sortBy: skillPool.sortName (skillPool.sortAscending)",
    });
    await user.click(trigger);
    await user.click(await screen.findByText("skillPool.sortUpdated"));

    expect(onChange).toHaveBeenCalledWith("last_updated");
  });

  it("marks the active field selected and reports clicking it", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <SkillPoolSortDropdown
        sort={{ field: "name", direction: "asc" }}
        onChange={onChange}
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "skillPool.sortBy: skillPool.sortName (skillPool.sortAscending)",
    });
    await user.click(trigger);
    const menu = await screen.findByRole("menu");
    const activeItem = within(menu).getByRole("menuitem", {
      name: "skillPool.sortName",
    });
    expect(activeItem).toHaveClass("ant-dropdown-menu-item-selected");
    await user.click(activeItem);

    expect(onChange).toHaveBeenCalledWith("name");
  });

  it("renders the direction of the current sort", () => {
    render(
      <SkillPoolSortDropdown
        sort={{ field: "last_updated", direction: "desc" }}
        onChange={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("button", {
        name: "skillPool.sortBy: skillPool.sortUpdated (skillPool.sortDescending)",
      }),
    ).toBeInTheDocument();
  });
});
