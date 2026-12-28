/**
 * Unit tests for InstalledPluginList, the installed-plugins pane of the plugin
 * manager page.
 *
 * Facts that shaped this suite (each one read off the source or measured):
 *
 * 1. antd renders for real here (`Alert, Badge, Button, Empty, Input, Spin,
 *    Table, Tag, Typography` all come straight from `antd`), so the search box,
 *    the two empty-state descriptions, the status tags and the update badge are
 *    the genuine article and are queried by role/label/text. No class names are
 *    asserted: the CSS-module class names are hashed.
 * 2. Mock the viewport but exercise the actual table columns and actions.
 * 3. `./PluginViewToggle` and `./PluginTypeTag` are rendered for real. The
 *    toggle is what switches `viewMode`, so stubbing it would make the table
 *    branch unreachable; it sits on top of the shared `@agentscope-ai/design`
 *    Tabs stub, which renders one `role="tab"` button per item in source order
 *    ("card" first, then "list").
 * 4. Card markup uses `<article aria-label={plugin.name}>`, so "which branch is
 *    on screen" is asserted by counting articles rather than by inspecting DOM
 *    nesting. The list branch renders no article at all.
 * 5. Both empty-state descriptions are reachable and differ: `noPlugins` when
 *    the plugin list is empty, `noMatchingPlugins` when a search filtered
 *    everything out. That distinction is a user-visible contract, so both are
 *    asserted.
 * 6. Update availability is per plugin: `updates.get(plugin.id)`. An absent
 *    entry renders no update button at all (not a disabled one), which is what
 *    the "no update for this plugin" case asserts.
 * 7. The disable rules are cross-plugin, and are asserted as written in the
 *    source: an update button is disabled when a full update run is in flight,
 *    or when a *different* plugin is updating; an uninstall button is disabled
 *    only when a different plugin is uninstalling.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import React from "react";
import type { PluginInfo, PluginUpdateInfo } from "@/api/modules/plugin";

const env = vi.hoisted(() => ({
  isMobile: false,
}));

vi.mock("react-i18next", () => {
  const t = (key: string, opts?: Record<string, unknown>) =>
    opts ? `${key}:${JSON.stringify(opts)}` : key;
  return {
    useTranslation: () => ({
      t,
      i18n: { resolvedLanguage: "en", changeLanguage: vi.fn(), language: "en" },
    }),
  };
});

vi.mock("@/hooks/useIsMobile", () => ({
  useIsMobile: () => env.isMobile,
}));

// The real ./PluginTypeTag is rendered (see note 3), and it builds its whole
// type map at module scope, including `<SparkWifiLine />` from
// @agentscope-ai/icons. The shared icons stub does not export that name, so
// without a local mock the module evaluates `jsx(undefined)` and React warns.
// This is the same local-mock approach the neighbouring PluginTypeTag and
// usePluginColumns suites already use; the shared stub is deliberately left
// untouched.
vi.mock("@agentscope-ai/icons", () => ({
  SparkWifiLine: (props: Record<string, unknown>) => (
    <span data-icon="SparkWifiLine" {...props} />
  ),
}));

import { InstalledPluginList } from "./InstalledPluginList";

function makePlugin(
  id: string,
  overrides: Partial<PluginInfo> = {},
): PluginInfo {
  return {
    id,
    name: `Plugin ${id}`,
    version: `1.${id}.0`,
    description: `Description for ${id}`,
    author: `Author ${id}`,
    enabled: true,
    loaded: true,
    plugin_type: "tool",
    ...overrides,
  } as PluginInfo;
}

function makeUpdate(version: string): PluginUpdateInfo {
  return { version, source: "market", name: "upstream" } as PluginUpdateInfo;
}

const TWO_PLUGINS = [
  makePlugin("one"),
  makePlugin("two", { loaded: false, description: "", author: undefined }),
];

function renderList(
  opts: Partial<React.ComponentProps<typeof InstalledPluginList>> = {},
) {
  const props = {
    plugins: TWO_PLUGINS,
    loading: false,
    uninstallingId: null,
    onRefresh: vi.fn(),
    onUninstall: vi.fn(),
    updates: new Map<string, PluginUpdateInfo>(),
    updatesLoading: false,
    updatingId: null,
    updatingAll: false,
    onUpdate: vi.fn(),
    onUpdateAll: vi.fn(),
    ...opts,
  } as React.ComponentProps<typeof InstalledPluginList>;
  render(<InstalledPluginList {...props} />);
  return props;
}

function searchBox(): HTMLInputElement {
  return screen.getByPlaceholderText("pluginManager.filterByName");
}

function articles(): HTMLElement[] {
  return screen.queryAllByRole("article");
}

/** The view toggle renders one tab per mode, "card" first (see note 3). */
function switchToListView() {
  const tabs = screen.getAllByRole("tab");
  expect(tabs).toHaveLength(2);
  fireEvent.click(tabs[1]);
}

function catalogUninstallButtons(): HTMLButtonElement[] {
  return screen.getAllByLabelText(/models.moreActions/) as HTMLButtonElement[];
}

async function command(trigger: HTMLElement, key: string) {
  fireEvent.click(trigger);
  const name = trigger.getAttribute("aria-label")?.split(" · ").pop();
  const menu = await screen.findByRole("menu", { name });
  fireEvent.click(within(menu).getByRole("menuitem", { name: key }));
}

async function details(trigger: HTMLElement) {
  await command(trigger, "pluginManager.marketDetails");
  const name = trigger.getAttribute("aria-label")?.split(" · ")[1];
  return within(await screen.findByRole("dialog", { name }));
}

beforeEach(() => {
  env.isMobile = false;
});

afterEach(() => {
  cleanup();
});

describe("InstalledPluginList - toolbar", () => {
  it("renders the search box and the refresh action", () => {
    const props = renderList();
    expect(searchBox().value).toBe("");
    const refresh = screen.getByRole("button", {
      name: "pluginManager.catalogRefresh",
    });
    expect(refresh).not.toBeDisabled();
    fireEvent.click(refresh);
    expect(props.onRefresh).toHaveBeenCalledTimes(1);
  });

  it("disables refresh while the catalog is loading", () => {
    renderList({ loading: true });
    expect(
      screen.getByRole("button", { name: "pluginManager.catalogRefresh" }),
    ).toBeDisabled();
  });

  it("offers the view toggle on desktop only", () => {
    renderList();
    expect(screen.getAllByRole("tab")).toHaveLength(2);
    cleanup();

    env.isMobile = true;
    renderList();
    expect(screen.queryAllByRole("tab")).toHaveLength(0);
  });

  it("hides update-all until some plugin has an update", () => {
    renderList();
    expect(screen.queryByText("pluginManager.updateAll")).toBeNull();
    cleanup();

    renderList({ updates: new Map([["one", makeUpdate("2.0.0")]]) });
    expect(screen.getByText("pluginManager.updateAll")).toBeTruthy();
  });

  it("shows hidden update targets before confirming a filtered batch", () => {
    const props = renderList({
      updates: new Map([
        ["one", makeUpdate("2.0.0")],
        ["two", makeUpdate("3.0.0")],
      ]),
    });
    fireEvent.change(searchBox(), { target: { value: "Plugin one" } });
    expect(screen.queryByText("Plugin two")).toBeNull();
    fireEvent.click(screen.getByText("pluginManager.updateAll"));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("Plugin one");
    expect(dialog).toHaveTextContent("Plugin two");
    expect(dialog).toHaveTextContent("3.0.0");
    fireEvent.click(within(dialog).getByText("common.cancel"));
    expect(props.onUpdateAll).not.toHaveBeenCalled();
  });

  it("badges update-all with the number of updatable plugins", () => {
    renderList({
      updates: new Map([
        ["one", makeUpdate("2.0.0")],
        ["two", makeUpdate("3.0.0")],
      ]),
    });
    const button = screen
      .getByText("pluginManager.updateAll")
      .closest("button") as HTMLButtonElement;
    expect(within(button).getByText("2")).toBeTruthy();
  });

  it("shows the checking-updates notice only while checking", () => {
    renderList();
    expect(screen.queryByText("pluginManager.checkingUpdates")).toBeNull();
    cleanup();

    renderList({ updatesLoading: true });
    expect(screen.getByText("pluginManager.checkingUpdates")).toBeTruthy();
  });
});

describe("InstalledPluginList - search filtering", () => {
  it("keeps every plugin while the search box is empty", () => {
    renderList();
    expect(articles()).toHaveLength(2);
  });

  it("narrows the list by name, case-insensitively", () => {
    renderList();
    fireEvent.change(searchBox(), { target: { value: "PLUGIN ONE" } });
    expect(articles()).toHaveLength(1);
    expect(within(articles()[0]).getByText("Plugin one")).toBeTruthy();
  });

  it("ignores surrounding whitespace in the keyword", () => {
    renderList();
    fireEvent.change(searchBox(), { target: { value: "   two   " } });
    expect(articles()).toHaveLength(1);
    expect(within(articles()[0]).getByText("Plugin two")).toBeTruthy();
  });

  it("restores the full list when the keyword is cleared", () => {
    renderList();
    fireEvent.change(searchBox(), { target: { value: "one" } });
    expect(articles()).toHaveLength(1);
    fireEvent.change(searchBox(), { target: { value: "" } });
    expect(articles()).toHaveLength(2);
  });
});

describe("InstalledPluginList - empty states", () => {
  it("says there are no plugins when the catalog is empty", () => {
    renderList({ plugins: [] });
    expect(screen.getByText("pluginManager.noPlugins")).toBeTruthy();
    expect(screen.queryByText("pluginManager.noMatchingPlugins")).toBeNull();
  });

  it("says nothing matched when a search filtered everything out", () => {
    renderList();
    fireEvent.change(searchBox(), { target: { value: "zzz" } });
    expect(screen.getByText("pluginManager.noMatchingPlugins")).toBeTruthy();
    expect(screen.queryByText("pluginManager.noPlugins")).toBeNull();
  });

  it("keeps showing plugins while loading instead of an empty state", () => {
    renderList({ loading: true });
    expect(screen.queryByText("pluginManager.noPlugins")).toBeNull();
    expect(screen.queryByText("pluginManager.noMatchingPlugins")).toBeNull();
    expect(articles()).toHaveLength(2);
  });
});

describe("InstalledPluginList - card content", () => {
  it("labels each card with the plugin name and shows version and author in details", async () => {
    renderList();
    const [first, second] = articles();
    expect(first.getAttribute("aria-label")).toBe("Plugin one");
    expect(within(first).queryByText(/Author one/)).toBeNull();
    const [a, b] = catalogUninstallButtons();
    const info = await details(a);
    expect(info.getByText("1.one.0").previousElementSibling).toHaveTextContent(
      "pluginManager.version",
    );
    expect(
      info.getByText("Author one").previousElementSibling,
    ).toHaveTextContent("pluginManager.author");
    expect(within(screen.getByRole("dialog")).getByText("one")).toBeTruthy();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(a).toHaveFocus();
    expect(within(first).getByText("Description for one")).toBeTruthy();
    // The second plugin has no author and no description, so both fall back.
    expect(second.getAttribute("aria-label")).toBe("Plugin two");
    expect((await details(b)).getByText("1.two.0")).toBeTruthy();
    expect(within(second).getByText("market.noDescription")).toBeTruthy();
  });

  it("distinguishes duplicate names and does not mutate on menu open", async () => {
    const props = renderList({
      plugins: TWO_PLUGINS.map((plugin) => ({ ...plugin, name: "Repeated" })),
    });
    expect(within(articles()[0]).getByText("one")).toBeTruthy();
    expect(within(articles()[1]).getByText("two")).toBeTruthy();
    expect(screen.queryByText("pluginManager.uninstall")).toBeNull();
    fireEvent.click(catalogUninstallButtons()[0]);
    expect(
      await screen.findByRole("menu", { name: "one" }),
    ).toBeInTheDocument();
    expect(props.onUninstall).not.toHaveBeenCalled();
  });

  it("reports the loaded state per plugin", () => {
    renderList();
    const [first, second] = articles();
    expect(within(first).getByRole("switch")).toBeChecked();
    expect(within(first).queryByText("pluginManager.statusLoaded")).toBeNull();
    expect(
      within(second).getByText("pluginManager.enabledNotLoaded"),
    ).toBeTruthy();
  });

  it("always offers uninstall and hands the plugin object to the handler", async () => {
    const props = renderList();
    const [first, second] = articles();
    await command(
      within(first).getByLabelText(/models.moreActions/),
      "pluginManager.uninstall",
    );
    expect(props.onUninstall).toHaveBeenCalledTimes(1);
    expect(props.onUninstall).toHaveBeenCalledWith(TWO_PLUGINS[0]);
    await command(
      within(second).getByLabelText(/models.moreActions/),
      "pluginManager.uninstall",
    );
    expect(props.onUninstall).toHaveBeenCalledTimes(2);
    expect(props.onUninstall).toHaveBeenLastCalledWith(TWO_PLUGINS[1]);
  });

  it("disables only the other uninstall buttons while one is in flight", () => {
    renderList({ uninstallingId: "one" });
    const [first, second] = articles();
    const firstButton = within(first)
      .getByLabelText(/models.moreActions/)
      .closest("button") as HTMLButtonElement;
    const secondButton = within(second)
      .getByLabelText(/models.moreActions/)
      .closest("button") as HTMLButtonElement;
    expect(firstButton).not.toBeDisabled();
    expect(secondButton).toBeDisabled();
  });

  it("falls back to the general type tag when a plugin declares none", async () => {
    // `plugin.plugin_type ?? "general"` guards against a plugin whose manifest
    // omitted the type; the detail renders the localized general type for that arm.
    renderList({
      plugins: [
        makePlugin("typed", { plugin_type: "tool" }),
        makePlugin("untyped", { plugin_type: undefined as never }),
      ],
    });
    const [typed, untyped] = articles();
    expect(
      (
        await details(within(typed).getByLabelText(/models.moreActions/))
      ).getByText('pluginManager.types.tool:{"defaultValue":"tool"}'),
    ).toBeTruthy();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(
      (
        await details(within(untyped).getByLabelText(/models.moreActions/))
      ).getByText('pluginManager.types.general:{"defaultValue":"General"}'),
    ).toBeTruthy();
  });
});

describe("InstalledPluginList - per-plugin updates", () => {
  it("renders no update button for a plugin without an update", () => {
    renderList({ updates: new Map([["one", makeUpdate("2.0.0")]]) });
    const [first, second] = articles();
    expect(within(first).getByText("pluginManager.update")).toBeTruthy();
    expect(within(second).queryByText("pluginManager.update")).toBeNull();
  });

  it("hands the plugin object to onUpdate", () => {
    const props = renderList({
      updates: new Map([["one", makeUpdate("2.0.0")]]),
    });
    fireEvent.click(within(articles()[0]).getByText("pluginManager.update"));
    expect(props.onUpdate).toHaveBeenCalledTimes(1);
    expect(props.onUpdate).toHaveBeenCalledWith(TWO_PLUGINS[0]);
  });

  it("hands update-all to onUpdateAll and disables it while checking", () => {
    const props = renderList({
      updates: new Map([["one", makeUpdate("2.0.0")]]),
      updatesLoading: true,
    });
    const all = screen
      .getByText("pluginManager.updateAll")
      .closest("button") as HTMLButtonElement;
    expect(all).toBeDisabled();
    cleanup();

    const props2 = renderList({
      updates: new Map([["one", makeUpdate("2.0.0")]]),
    });
    fireEvent.click(screen.getByText("pluginManager.updateAll"));
    expect(props2.onUpdateAll).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("2.0.0");
    fireEvent.click(within(dialog).getByText("common.confirm"));
    expect(props2.onUpdateAll).toHaveBeenCalledTimes(1);
    expect(props.onUpdateAll).not.toHaveBeenCalled();
  });

  it("disables every per-plugin update while a full update runs", () => {
    renderList({
      updates: new Map([
        ["one", makeUpdate("2.0.0")],
        ["two", makeUpdate("3.0.0")],
      ]),
      updatingAll: true,
    });
    const [first, second] = articles();
    expect(
      within(first).getByText("pluginManager.update").closest("button"),
    ).toBeDisabled();
    expect(
      within(second).getByText("pluginManager.update").closest("button"),
    ).toBeDisabled();
  });

  it("disables only the other update buttons while one plugin updates", () => {
    renderList({
      updates: new Map([
        ["one", makeUpdate("2.0.0")],
        ["two", makeUpdate("3.0.0")],
      ]),
      updatingId: "one",
    });
    const [first, second] = articles();
    expect(
      within(first).getByText("pluginManager.update").closest("button"),
    ).not.toBeDisabled();
    expect(
      within(second).getByText("pluginManager.update").closest("button"),
    ).toBeDisabled();
  });
});

describe("InstalledPluginList - view modes", () => {
  it("starts in card view on desktop", () => {
    renderList();
    expect(articles()).toHaveLength(2);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });

  it("switches to the table view and back through the toggle", () => {
    renderList();
    switchToListView();
    expect(articles()).toHaveLength(0);
    // The table renders one name cell per filtered plugin.
    expect(screen.getAllByRole("columnheader")).toHaveLength(4);
    expect(screen.getAllByRole("row")).toHaveLength(3);
    expect(
      within(screen.getAllByRole("row")[1]).getByText("Plugin one"),
    ).toBeTruthy();

    fireEvent.click(screen.getAllByRole("tab")[0]);
    expect(articles()).toHaveLength(2);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });

  it("keeps the search filter applied across the view switch", () => {
    renderList();
    fireEvent.change(searchBox(), { target: { value: "two" } });
    switchToListView();
    expect(screen.getAllByRole("row")).toHaveLength(2);
    expect(
      within(screen.getAllByRole("row")[1]).getByText("Plugin two"),
    ).toBeVisible();
  });

  it("falls back to the general type tag in the list branch too", async () => {
    renderList({
      plugins: [makePlugin("untyped2", { plugin_type: undefined as never })],
    });
    switchToListView();
    expect(articles()).toHaveLength(0);
    expect(
      (await details(catalogUninstallButtons()[0])).getByText(
        'pluginManager.types.general:{"defaultValue":"General"}',
      ),
    ).toBeTruthy();
  });

  it("still hands the plugin object to the handlers from the list branch", async () => {
    const props = renderList({
      updates: new Map([["two", makeUpdate("3.0.0")]]),
    });
    switchToListView();
    // The list branch renders its own uninstall and update buttons, so both
    // callbacks must work there too, not only in card view.
    const uninstalls = catalogUninstallButtons();
    expect(uninstalls).toHaveLength(2);
    await command(uninstalls[0], "pluginManager.uninstall");
    expect(props.onUninstall).toHaveBeenCalledTimes(1);
    expect(props.onUninstall).toHaveBeenCalledWith(TWO_PLUGINS[0]);

    // Only plugin two has an update, and only its own button exists.
    const updates = screen
      .getAllByText("pluginManager.update")
      .map((label) => label.closest("button") as HTMLButtonElement);
    expect(updates).toHaveLength(1);
    fireEvent.click(updates[0]);
    expect(props.onUpdate).toHaveBeenCalledTimes(1);
    expect(props.onUpdate).toHaveBeenCalledWith(TWO_PLUGINS[1]);
    expect(uninstalls[1]).not.toBeDisabled();
  });

  it("disables only the other list-branch uninstall button while one is in flight", () => {
    renderList({ uninstallingId: "one" });
    switchToListView();
    const [first, second] = catalogUninstallButtons();
    expect(first).not.toBeDisabled();
    expect(second).toBeDisabled();
  });

  it("stays in card view on mobile regardless of the toggle state", () => {
    env.isMobile = true;
    renderList();
    // No toggle is rendered on mobile, and the card branch is forced.
    expect(screen.queryAllByRole("tab")).toHaveLength(0);
    expect(articles()).toHaveLength(2);
    expect(screen.queryAllByRole("row")).toHaveLength(0);
  });
});
