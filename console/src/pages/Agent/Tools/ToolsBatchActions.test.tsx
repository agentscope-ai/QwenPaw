import "@testing-library/jest-dom/vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ToolInfo } from "@/api/modules/tools";
import { ToolsBatchActions } from "./ToolsBatchActions";

vi.mock("react-i18next", async () => {
  const { default: i18next } = await import("i18next");
  const { default: en } = await import("@/locales/en.json");
  const i18n = i18next.createInstance();
  await i18n.init({
    lng: "en",
    resources: { en: { translation: en } },
    showSupportNotice: false,
  });
  return { useTranslation: () => ({ t: i18n.t }) };
});

const tools: ToolInfo[] = Array.from({ length: 43 }, (_, index) => ({
  name: `tool_${index + 1}`,
  enabled: index < 27,
  async_execution: false,
  description: "",
  icon: "",
}));
const onConfirm = vi.fn();
const defaults = {
  tools,
  visibleTools: tools,
  agentId: "agent-a",
  agentName: "Agent A",
  disabled: false,
  label: (tool: ToolInfo) => tool.name,
  onConfirm,
};

function openMenu() {
  const trigger = screen.getByRole("button", { name: "Batch management" });
  fireEvent.click(trigger);
  return trigger;
}

function chooseAction(name: RegExp) {
  openMenu();
  fireEvent.click(screen.getByRole("menuitem", { name }));
  return screen.getByRole("dialog");
}

describe("ToolsBatchActions", () => {
  beforeEach(() => onConfirm.mockClear());

  it.each([
    ["Enter", 13, /Enable all 16/, /Enable tools .*16/],
    [" ", 32, /Disable all 27/, /Disable tools .*27/],
  ] as const)(
    "consumes %j before focusing cancel",
    async (key, code, item, title) => {
      render(<ToolsBatchActions {...defaults} />);
      const trigger = openMenu();
      const target = screen.getByRole("menuitem", { name: item });
      act(() => target.focus());
      // A native default action can click the newly focused cancel button.
      const unhandled = fireEvent.keyDown(target, {
        key,
        keyCode: code,
        which: code,
      });
      expect(unhandled).toBe(false);
      const dialog = screen.getByRole("dialog", { name: title });
      const cancel = within(dialog).getByRole("button", { name: "Cancel" });
      await waitFor(() => expect(cancel).toHaveFocus());
      fireEvent.keyUp(cancel, { key, keyCode: code, which: code });
      expect(dialog).toBeVisible();
      fireEvent.keyDown(cancel, { key: "Escape", keyCode: 27, which: 27 });
      await waitFor(() => expect(trigger).toHaveFocus());
      expect(onConfirm).not.toHaveBeenCalled();
    },
  );

  it("opens the anchored menu from the keyboard and restores focus on Escape", async () => {
    render(<ToolsBatchActions {...defaults} />);
    const trigger = screen.getByRole("button", { name: "Batch management" });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "ArrowDown", keyCode: 40 });
    const menu = screen.getByRole("menu");
    expect(
      within(menu).getByText("Agent A · All tools (43)"),
    ).toBeInTheDocument();
    const enable = within(menu).getByRole("menuitem", {
      name: "Enable all 16",
    });
    const disable = within(menu).getByRole("menuitem", {
      name: "Disable all 27",
    });
    // rc-menu uses rendered bounds to identify focusable items.
    for (const item of [enable, disable]) {
      vi.spyOn(item, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, 0, 200, 32),
      );
    }
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await waitFor(() => expect(enable).toHaveFocus());
    fireEvent.keyDown(enable, { key: "ArrowDown", keyCode: 40, which: 40 });
    await waitFor(() => expect(disable).toHaveFocus());
    fireEvent.keyDown(disable, { key: "Escape", keyCode: 27 });
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("starts on Cancel and dismisses the single confirmation with Escape", async () => {
    render(<ToolsBatchActions {...defaults} />);
    const dialog = chooseAction(/^Disable all/);
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(dialog).toHaveAccessibleName("Disable tools (27)?");
    expect(
      within(dialog).getByText(/entire tool collection for Agent A/),
    ).toBeVisible();
    expect(within(dialog).getByText(/unable to use these tools/)).toBeVisible();
    expect(
      within(dialog).queryByText(/Outside the current results:/),
    ).not.toBeInTheDocument();
    expect(
      within(dialog).getByText("Review affected tools (27)", {
        selector: "summary",
      }).parentElement,
    ).not.toHaveAttribute("open");
    expect(
      within(dialog).getByRole("button", { name: "Disable (27)" }),
    ).toHaveClass("ant-btn-dangerous");
    const cancel = within(dialog).getByRole("button", { name: "Cancel" });
    await waitFor(() => expect(cancel).toHaveFocus());
    fireEvent.keyDown(cancel, { key: "Escape", keyCode: 27 });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Batch management" }),
      ).toHaveFocus(),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it.each([
    { visible: [], disableHidden: 27, enableHidden: 16 },
    { visible: [tools[0]], disableHidden: 26, enableHidden: 16 },
    { visible: [tools[42]], disableHidden: 27, enableHidden: 15 },
  ])(
    "counts and groups all targets with visible tools $visible",
    async ({ visible, disableHidden, enableHidden }) => {
      render(<ToolsBatchActions {...defaults} visibleTools={visible} />);

      for (const enabled of [false, true]) {
        const action = enabled ? "Enable" : "Disable";
        const count = enabled ? 16 : 27;
        const hiddenCount = enabled ? enableHidden : disableHidden;
        const targeted = tools.filter((tool) => tool.enabled !== enabled);
        const dialog = chooseAction(new RegExp(`^${action} all ${count}$`));
        expect(
          within(dialog).getByText(
            `Outside the current results: ${hiddenCount}.`,
          ),
        ).toBeVisible();

        const review = `Review affected tools (${count})`;
        fireEvent.click(
          within(dialog).getByText(review, { selector: "summary" }),
        );
        const list = within(dialog).getByRole("region", { name: review });
        const groups = within(list).getAllByRole("heading");
        expect(groups.map((group) => group.textContent)).toEqual(
          count === hiddenCount
            ? [`Outside current results (${hiddenCount})`]
            : [
                `Current results (${count - hiddenCount})`,
                `Outside current results (${hiddenCount})`,
              ],
        );
        const shown = targeted.filter((tool) => visible.includes(tool));
        const hidden = targeted.filter((tool) => !visible.includes(tool));
        expect(
          within(list)
            .getAllByRole("listitem")
            .map((item) => item.textContent),
        ).toEqual([...shown, ...hidden].map((tool) => tool.name));
        fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
        await waitFor(() =>
          expect(
            screen.getByRole("button", { name: "Batch management" }),
          ).toHaveFocus(),
        );
      }
      expect(onConfirm).not.toHaveBeenCalled();
    },
  );

  it.each([
    { name: "the agent changes", update: { agentId: "agent-b" } },
    { name: "changes are blocked", update: { disabled: true } },
    {
      name: "targets change without changing their count",
      update: {
        tools: tools.map((tool, index) =>
          index === 0 || index === 27
            ? { ...tool, enabled: !tool.enabled }
            : tool,
        ),
      },
    },
  ])("invalidates the confirmation when $name", async ({ update }) => {
    const { rerender } = render(<ToolsBatchActions {...defaults} />);
    const dialog = chooseAction(/^Disable all/);
    const confirm = within(dialog).getByRole("button", {
      name: "Disable (27)",
    });

    rerender(<ToolsBatchActions {...defaults} {...update} />);
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Batch management" }),
      ).toHaveFocus(),
    );
    expect(onConfirm).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    rerender(<ToolsBatchActions {...defaults} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("submits the reviewed IDs once when only filters or ordering change", () => {
    const available = tools.map((tool, index) =>
      index === 42 ? { ...tool, requires_config: true } : tool,
    );
    const { rerender } = render(
      <ToolsBatchActions {...defaults} tools={available} />,
    );
    const dialog = chooseAction(/^Enable all/);
    expect(
      within(dialog).getByText(/still need to be configured/),
    ).toBeVisible();

    rerender(
      <ToolsBatchActions
        {...defaults}
        tools={available.slice().reverse()}
        visibleTools={[]}
      />,
    );
    expect(
      within(dialog).getByText("Outside the current results: 16."),
    ).toBeVisible();
    const button = within(dialog).getByRole("button", { name: "Enable (16)" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(onConfirm).toHaveBeenCalledExactlyOnceWith(
      true,
      available.filter((tool) => !tool.enabled).map((tool) => tool.name),
    );
  });

  it.each([
    { enabled: true, action: "Enable all" },
    { enabled: false, action: "Disable all" },
  ])(
    "disables $action when there are zero changes",
    async ({ enabled, action }) => {
      render(
        <ToolsBatchActions {...defaults} tools={[{ ...tools[0], enabled }]} />,
      );
      await act(async () => {
        openMenu();
      });
      const item = screen.getByRole("menuitem", { name: `${action} 0` });
      expect(item).toHaveAttribute("aria-disabled", "true");
      fireEvent.click(item);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(onConfirm).not.toHaveBeenCalled();
    },
  );

  it.each([{ tools: [] }, { disabled: true }])(
    "offers no executable action with props $tools $disabled",
    (props) => {
      render(<ToolsBatchActions {...defaults} {...props} />);
      expect(openMenu()).toHaveAttribute("aria-disabled", "true");
      expect(screen.queryByRole("menu")).not.toBeInTheDocument();
      expect(onConfirm).not.toHaveBeenCalled();
    },
  );
});
