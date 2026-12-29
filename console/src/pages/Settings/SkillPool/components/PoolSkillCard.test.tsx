import { useRef, useState, type ComponentProps } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { useSkillReturn } from "../../../Agent/Skills/components/useSkillReturn";
import { PoolSkillListItem } from "./PoolSkillListItem";
import { PoolSkillCard } from "./PoolSkillCard";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@agentscope-ai/design", async () => {
  const { Button, Checkbox, Tooltip } = await import("antd");
  return { Button, Checkbox, Tooltip };
});

vi.mock("@/pages/CommunityFeedback/PostComposer", () => ({
  PostComposer: ({
    resourceName,
    origin,
    onClose,
  }: {
    resourceName: string;
    origin: { resource_id: string };
    onClose: () => void;
  }) => (
    <button onClick={onClose}>
      {resourceName} · {origin.resource_id}
    </button>
  ),
}));

function makeProps(
  overrides: Partial<ComponentProps<typeof PoolSkillCard>> = {},
) {
  const props = {
    skill: { name: "browser", source: "builtin" },
    isSelected: false,
    batchModeEnabled: false,
    onToggleSelect: vi.fn(),
    onDetails: vi.fn(),
    onUpdate: vi.fn(),
    onEdit: vi.fn(),
    onBroadcast: vi.fn(),
    onDelete: vi.fn(),
    onAutomationQuickAction: vi.fn(),
    ...overrides,
  };
  return props;
}
function renderCard(overrides: Parameters<typeof makeProps>[0] = {}) {
  const props = makeProps(overrides);
  return { ...render(<PoolSkillCard {...props} />), props };
}

describe("PoolSkillCard click handling", () => {
  it("moves secondary actions into the menu without switches or footer buttons", async () => {
    const user = userEvent.setup();
    const { container } = renderCard();

    expect(
      screen.queryByRole("button", { name: "skillPool.broadcast" }),
    ).not.toBeInTheDocument();
    expect(
      container.querySelector('[data-testid^="skill-automation-"]'),
    ).toBeNull();

    await user.click(
      screen.getByRole("button", { name: "common.actions · browser" }),
    );

    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent),
    ).toEqual([
      "common.edit",
      "skillPool.broadcast",
      "skillPool.autoSync",
      "skillPool.builtinAutoUpdate",
      "common.delete",
    ]);
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });

  it.each([
    ["skillPool.autoSync", "auto_sync"],
    ["skillPool.builtinAutoUpdate", "auto_update"],
  ] as const)("toggles %s without opening the card", async (label, setting) => {
    const user = userEvent.setup();
    const { props } = renderCard();

    await user.click(
      screen.getByRole("button", { name: "common.actions · browser" }),
    );
    await user.click(screen.getByRole("menuitem", { name: label }));

    expect(props.onAutomationQuickAction).toHaveBeenCalledExactlyOnceWith(
      props.skill,
      setting,
    );
    expect(props.onEdit).not.toHaveBeenCalled();
    expect(props.onToggleSelect).not.toHaveBeenCalled();
    expect(props.onDelete).not.toHaveBeenCalled();
  });

  it.each(["card", "list"])(
    "consumes the opening Enter before it can click Cancel in %s view",
    async (view) => {
      const props = makeProps();
      const Row = view === "list" ? PoolSkillListItem : PoolSkillCard;
      render(<Row {...props} />);
      const trigger = screen.getByRole("button", {
        name: "common.actions · browser",
      });
      await userEvent.click(trigger);
      const send = await screen.findByRole("menuitem", {
        name: "skillPool.broadcast",
      });
      act(() => send.focus());
      const uncancelled = fireEvent.keyDown(send, {
        key: "Enter",
        keyCode: 13,
        cancelable: true,
      });
      expect(props.onBroadcast).toHaveBeenCalledExactlyOnceWith(props.skill);
      expect(uncancelled).toBe(false);
      expect(props.onDetails).not.toHaveBeenCalled();
    },
  );

  it("broadcasts from the menu without opening skill details", async () => {
    const user = userEvent.setup();
    const { props } = renderCard();

    await user.click(
      screen.getByRole("button", { name: "common.actions · browser" }),
    );
    await user.click(
      screen.getByRole("menuitem", { name: "skillPool.broadcast" }),
    );

    expect(props.onBroadcast).toHaveBeenCalledExactlyOnceWith(props.skill);
    expect(props.onEdit).not.toHaveBeenCalled();
  });

  it("only marks the enabled setting and hides auto update for custom skills", async () => {
    const user = userEvent.setup();
    renderCard({
      skill: { name: "custom", source: "local", auto_sync: true },
    });

    await user.click(
      screen.getByRole("button", { name: "common.actions · custom" }),
    );

    expect(
      within(
        screen.getByRole("menuitem", { name: /skillPool.autoSync/ }),
      ).getByLabelText("common.enabled"),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: /skillPool.builtinAutoUpdate/ }),
    ).not.toBeInTheDocument();
  });

  it("disables menu mutations while an automation update is pending", async () => {
    const user = userEvent.setup();
    const { props } = renderCard({ automationPending: true });

    await user.click(
      screen.getByRole("button", { name: "common.actions · browser" }),
    );
    for (const item of screen.getAllByRole("menuitem")) {
      expect(item).toHaveAttribute("aria-disabled", "true");
      await user.click(item);
    }

    expect(props.onAutomationQuickAction).not.toHaveBeenCalled();
    expect(props.onBroadcast).not.toHaveBeenCalled();
    expect(props.onDelete).not.toHaveBeenCalled();
    expect(props.onEdit).not.toHaveBeenCalled();
  });

  it.each(["label", "icon"])(
    "deletes through the portalled menu %s without opening the card",
    async (target) => {
      const user = userEvent.setup();
      const { container, props } = renderCard();

      await user.click(
        screen.getByRole("button", { name: "common.actions · browser" }),
      );

      expect(props.onEdit).not.toHaveBeenCalled();
      const menuItem = await screen.findByRole("menuitem", {
        name: "common.delete",
      });
      expect(container).not.toContainElement(menuItem);
      await user.click(
        target === "icon" ? menuItem.querySelector("svg")! : menuItem,
      );

      expect(props.onDelete).toHaveBeenCalledExactlyOnceWith(props.skill);
      expect(props.onEdit).not.toHaveBeenCalled();
      expect(props.onToggleSelect).not.toHaveBeenCalled();
    },
  );

  it.each(["body", "title"])(
    "still opens the skill once when clicking its %s",
    async (target) => {
      const user = userEvent.setup();
      const { props } = renderCard();

      await user.click(
        target === "title"
          ? screen.getByRole("button", { name: "browser" })
          : screen.getByText("skills.noDescription"),
      );

      expect(props.onDetails).toHaveBeenCalledExactlyOnceWith(props.skill);
      expect(props.onEdit).not.toHaveBeenCalled();
      expect(props.onDelete).not.toHaveBeenCalled();
    },
  );

  it("selects the card in batch mode without opening skill details", async () => {
    const user = userEvent.setup();
    const { props } = renderCard({ batchModeEnabled: true });

    await user.click(screen.getByText("browser"));

    expect(props.onToggleSelect).toHaveBeenCalledExactlyOnceWith("browser");
    expect(props.onEdit).not.toHaveBeenCalled();
    expect(props.onDelete).not.toHaveBeenCalled();
    expect(props.onDetails).not.toHaveBeenCalled();
  });
  it("opens details by name and keeps editing in the menu", async () => {
    const user = userEvent.setup();
    const { props } = renderCard();
    await user.click(screen.getByRole("button", { name: "browser" }));
    expect(props.onDetails).toHaveBeenCalledExactlyOnceWith(props.skill);
    expect(props.onEdit).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole("button", { name: "common.actions · browser" }),
    );
    expect(
      screen.queryByRole("menuitem", { name: "skills.itemDetails" }),
    ).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: "common.edit" }));
    expect(props.onEdit).toHaveBeenCalledExactlyOnceWith(props.skill);
    expect(props.onDetails).toHaveBeenCalledTimes(1);
  });
  it.each([PoolSkillCard, PoolSkillListItem])(
    "names the update target and previews both versions on focus in %p",
    async (Item) => {
      const props = makeProps({
        skill: {
          name: "pptx",
          source: "builtin",
          sync_status: "outdated",
          version_text: "1.0",
          latest_version_text: "2.0",
        },
      });
      render(<Item {...props} />);
      const button = screen.getByRole("button", {
        name: "skillPool.updateNow · pptx",
      });
      fireEvent.focus(button);
      expect(await screen.findByRole("tooltip")).toHaveTextContent("1.0 → 2.0");
      fireEvent.click(button);
      expect(props.onUpdate).toHaveBeenCalledWith(props.skill, button);
      expect(props.onDetails).not.toHaveBeenCalled();
    },
  );
  it.each(["outdated", "removed", "synced"] as const)(
    "exposes only actionable status for %s",
    async (status) => {
      const user = userEvent.setup();
      const { props } = renderCard({
        skill: { name: "browser", source: "builtin", sync_status: status },
      });
      expect(
        screen.queryByRole("button", { name: "skills.noDescription" }),
      ).not.toBeInTheDocument();
      if (status === "outdated")
        await user.click(screen.getByText("skillPool.updateNow"));
      if (status === "removed")
        await user.click(screen.getByText("skillPool.statusRemoved"));
      expect(props.onUpdate).toHaveBeenCalledTimes(
        status === "outdated" ? 1 : 0,
      );
      expect(props.onDetails).toHaveBeenCalledTimes(
        status === "removed" ? 1 : 0,
      );
      expect(props.onEdit).not.toHaveBeenCalled();
      expect(
        screen.queryByText("skillPool.statusSynced"),
      ).not.toBeInTheDocument();
    },
  );
});

describe.each([PoolSkillCard, PoolSkillListItem])("pool item %p", (Item) => {
  it.each(["ready", "before autofocus"])(
    "opens feedback first only for linked resources and returns focus (%s)",
    async (timing) => {
      const user = userEvent.setup();
      const props = makeProps({
        skill: {
          name: "browser",
          source: "custom",
          installation_origin: {
            provider: "agentscope-platform",
            resource_type: "skill",
            resource_id: "demo/browser",
          },
        },
      });
      render(<Item {...props} />);
      expect(screen.queryByText("communityFeedback.reportIssue")).toBeNull();
      const trigger = screen.getByRole("button", {
        name: "common.actions · browser",
      });
      await user.click(trigger);
      const items = await screen.findAllByRole("menuitem");
      expect(screen.queryByText("skills.itemDetails")).toBeNull();
      expect(items[0]).toHaveTextContent("communityFeedback.reportIssue");
      if (timing === "ready") {
        await waitFor(() => expect(items[0]).toHaveFocus());
        await user.click(items[0]);
        await user.click(
          await screen.findByRole("button", { name: "browser · demo/browser" }),
        );
      } else {
        // jsdom does not implement inert. Check the exit guard synchronously
        // before rc-dropdown gets a chance to run its deferred autofocus.
        const menu = screen.getByRole("menu");
        fireEvent.click(items[0]);
        if (menu.isConnected) expect(menu).toHaveAttribute("inert");
        const close = screen.getByRole("button", {
          name: "browser · demo/browser",
        });
        close.focus();
        fireEvent.click(close);
      }
      expect(trigger).toHaveFocus();
      expect(props.onDetails).not.toHaveBeenCalled();
      expect(props.onEdit).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["pptx", "conflict", "skillPool.statusConflict"],
    ["pdf", "removed", "skillPool.statusRemoved"],
  ] as const)(
    "keeps %s and its warning separately operable",
    async (name, sync_status, label) => {
      const user = userEvent.setup();
      const props = makeProps({
        skill: { name, source: "builtin", sync_status },
      });
      render(<Item {...props} />);
      const title = screen.getByRole("button", { name });
      const warning = screen.getByRole("button", { name: label });
      title.focus();
      await user.tab();
      expect(warning).toHaveFocus();
      await user.keyboard("{Enter}");
      expect(props.onDetails).toHaveBeenCalledExactlyOnceWith(props.skill);
      expect(props.onUpdate).not.toHaveBeenCalled();
      await user.tab();
      expect(
        screen.getByRole("button", { name: `common.actions · ${name}` }),
      ).toHaveFocus();
    },
  );

  it("ignores selected text, then accepts a single body click", () => {
    const props = makeProps();
    render(<Item {...props} />);
    const description = screen.getByText("skills.noDescription");
    const selection = window.getSelection()!;
    selection.selectAllChildren(description);
    fireEvent.click(description);
    expect(props.onDetails).not.toHaveBeenCalled();
    selection.removeAllRanges();
    fireEvent.click(description);
    expect(props.onDetails).toHaveBeenCalledExactlyOnceWith(props.skill);
    expect(props.onToggleSelect).not.toHaveBeenCalled();
  });
  it.each(["title", "menu", "menu before autofocus"])(
    "returns to the %s after closing",
    async (path) => {
      const user = userEvent.setup();
      function Page() {
        const root = useRef<HTMLDivElement>(null);
        const [detail, setDetail] =
          useState<ComponentProps<typeof Item>["skill"]>();
        const open = useSkillReturn(root, "pool", !!detail, setDetail);
        return (
          <div ref={root}>
            <Item {...makeProps()} onDetails={open} onEdit={open} />
            {detail && (
              <button onClick={() => setDetail(undefined)}>Close</button>
            )}
          </div>
        );
      }
      render(<Page />);
      const target = screen.getByRole("button", {
        name: path === "title" ? "browser" : "common.actions · browser",
      });
      target.focus();
      await user.keyboard("{Enter}");
      if (path !== "title") {
        const item = await screen.findByRole("menuitem", {
          name: "common.edit",
        });
        if (path === "menu before autofocus") {
          // jsdom permits focus inside inert menus. Check the closing guard
          // in the same turn, before the dropdown's deferred focus callback.
          const menu = screen.getByRole("menu");
          fireEvent.click(item);
          if (menu.isConnected) expect(menu).toHaveAttribute("inert");
          const close = screen.getByText("Close");
          close.focus();
          fireEvent.click(close);
          expect(target).toHaveFocus();
          return;
        }
        await waitFor(() => expect(item).toHaveFocus());
        await user.click(item);
      }
      await user.click(screen.getByText("Close"));
      expect(target).toHaveFocus();
    },
  );
});

it.each(["view", "removed", "empty", "switch", "moved"])(
  "handles a changed collection on close: %s",
  async (scenario) => {
    const user = userEvent.setup();
    function Page({ changed }: { changed: boolean }) {
      const root = useRef<HTMLDivElement>(null);
      const [detail, setDetail] =
        useState<ComponentProps<typeof PoolSkillCard>["skill"]>();
      const open = useSkillReturn(
        root,
        changed && scenario === "switch" ? "other" : "pool",
        !!detail && !changed,
        setDetail,
      );
      const Item = changed ? PoolSkillListItem : PoolSkillCard;
      const props = makeProps();
      return (
        <div ref={root}>
          <input placeholder="Search" />
          {(!changed || scenario === "view") && (
            <Item {...props} onDetails={open} />
          )}
          {scenario !== "empty" && (
            <Item
              {...props}
              skill={{ ...props.skill, name: "next" }}
              onDetails={open}
            />
          )}
          {detail && !changed && <button>Dismiss</button>}
        </div>
      );
    }
    const { rerender } = render(<Page changed={false} />);
    await user.click(screen.getByText("browser"));
    const search = screen.getByPlaceholderText("Search");
    if (scenario === "moved") search.focus();
    else screen.getByText("Dismiss").focus();
    rerender(<Page changed />);
    const expected =
      scenario === "switch"
        ? document.body
        : scenario === "removed"
        ? screen.getByText("next")
        : scenario === "view"
        ? screen.getByText("browser")
        : search;
    expect(expected).toHaveFocus();
  },
);

it("keeps delayed autofocus out of the closing menu and permits reopening", async () => {
  const user = userEvent.setup();
  renderCard();
  const trigger = screen.getByRole("button", {
    name: "common.actions · browser",
  });
  await user.click(trigger);
  const menu = await screen.findByRole("menu");
  fireEvent.keyDown(menu, { key: "Escape", keyCode: 27 });
  expect(trigger).toHaveFocus();
  if (menu.isConnected) expect(menu).toHaveAttribute("inert");
  await user.click(trigger);
  expect(await screen.findByRole("menu")).not.toHaveAttribute("inert");
});
