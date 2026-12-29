// @vitest-environment jsdom
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { PluginInfo } from "@/api/modules/plugin";
import { InstalledPluginList } from "./InstalledPluginList";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      (
        ({
          "pluginManager.statusLoaded": "Running",
          "pluginManager.statusUnloaded": "Not loaded",
          "pluginManager.enabledNotLoaded": "Enabled, not loaded",
          "pluginManager.loadNow": "Load now",
          "pluginManager.statusError": "Error",
        }) as Record<string, string>
      )[key] ?? key,
  }),
}));

vi.mock("@/hooks/useIsMobile", () => ({ useIsMobile: () => false }));

const props = {
  loading: false,
  uninstallingId: null,
  onRefresh: vi.fn(),
  onUninstall: vi.fn(),
  updates: new Map(),
  updatesLoading: false,
  updatingId: null,
  updatingAll: false,
  onUpdate: vi.fn(),
  onUpdateAll: vi.fn(),
  enablingId: null,
  onEnable: vi.fn(),
  onRepair: vi.fn(),
  onDisable: vi.fn(),
};

function plugin(loaded: boolean, status?: string): PluginInfo {
  return {
    id: "demo",
    name: "Demo",
    version: "1.0.0",
    description: "",
    author: "",
    loaded,
    plugin_type: "general",
    enabled: true,
    ...(status === undefined ? {} : { status }),
  };
}

function expectTags(text: string, color: string, count: number) {
  if (text === "Running") {
    expect(screen.queryByText(text)).toBeNull();
    const controls = screen.getAllByRole("switch");
    expect(controls).toHaveLength(count);
    for (const control of controls) expect(control).toBeChecked();
    return;
  }
  const labels = screen.getAllByText(text);
  expect(labels).toHaveLength(count);
  for (const label of labels) {
    expect(label.closest(".ant-tag")).toHaveClass(`ant-tag-${color}`);
  }
}

describe("installed plugin status", () => {
  it("does not offer another activation before a successful readback", () => {
    const data = { ...props, plugins: [plugin(true, "active")] };
    const view = render(<InstalledPluginList {...data} loading />);
    expect(screen.getByRole("switch")).toBeDisabled();
    view.rerender(<InstalledPluginList {...data} loadError />);
    expect(screen.getByRole("switch")).toBeDisabled();
    view.rerender(<InstalledPluginList {...data} />);
    expect(screen.getByRole("switch")).toBeEnabled();
  });
  it.each(["card", "list"])(
    "blocks activation in %s while updating",
    (view) => {
      const target = {
        ...plugin(true, "active"),
        id: "qwenpaw-mcp",
        name: "MCP",
      };
      const onDisable = vi.fn();
      render(
        <InstalledPluginList
          {...props}
          plugins={[target]}
          onDisable={onDisable}
          reserved={new Set([target.id])}
          updatingId={target.id}
        />,
      );
      if (view === "list")
        fireEvent.click(screen.getByLabelText("skills.listView"));
      fireEvent.click(screen.getByRole("switch"));
      expect(onDisable).not.toHaveBeenCalled();
    },
  );
  it("filters failures and keeps updates actionable in the desktop table", () => {
    const target = plugin(true);
    const broken = { ...plugin(false, "failed"), id: "broken", name: "Broken" };
    const onUpdate = vi.fn();
    const updates = new Map([
      [target.id, { name: target.name, source: "fixture", version: "2.0" }],
    ]);
    render(
      <InstalledPluginList
        {...props}
        plugins={[target, broken]}
        updates={updates}
        onUpdate={onUpdate}
      />,
    );
    fireEvent.mouseDown(screen.getByRole("combobox"));
    fireEvent.click(screen.getByText("Error 1"));
    expect(screen.queryByText("Demo")).toBeNull();
    expect(screen.getByText("Broken")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("combobox"));
    fireEvent.click(screen.getByText("pluginManager.catalogUpgrade 1"));
    fireEvent.click(screen.getByLabelText("skills.listView"));
    const table = screen.getByRole("table");
    expect(table).toHaveTextContent("2.0");
    expect(table).not.toHaveTextContent("Broken");
    fireEvent.click(within(table).getByText("pluginManager.update"));
    expect(onUpdate).toHaveBeenCalledWith(target);
  });

  it.each([
    [true, "failed", "Error", "error"],
    [false, "failed", "Error", "error"],
    [true, "active", "Running", "success"],
    [true, undefined, "Running", "success"],
    [false, undefined, "Enabled, not loaded", "default"],
  ] as const)(
    "renders loaded=%s status=%s consistently in all views",
    (loaded, status, text, color) => {
      render(
        <InstalledPluginList {...props} plugins={[plugin(loaded, status)]} />,
      );
      expectTags(text, color, 1);
      if (status === "failed") {
        expect(screen.queryByText("Running")).not.toBeInTheDocument();
        expect(screen.queryByText("Not loaded")).not.toBeInTheDocument();
        expect(screen.queryByText("Enabled, not loaded")).toBeNull();
      }
      fireEvent.click(screen.getByLabelText("skills.listView"));
      // A plugin must have exactly one row and one action surface.
      expect(screen.getAllByText("Demo")).toHaveLength(1);
      expectTags(text, color, 1);
    },
  );

  it("loads an enabled but inactive plugin from either view without repair", () => {
    const target = plugin(false, "inactive");
    const onEnable = vi.fn();
    const onRepair = vi.fn();
    const onDisable = vi.fn();
    const local = { ...props, onEnable, onRepair, onDisable };
    render(<InstalledPluginList {...local} plugins={[target]} />);
    for (const view of ["card", "list"]) {
      if (view === "list")
        fireEvent.click(screen.getByLabelText("skills.listView"));
      expectTags("Enabled, not loaded", "default", 1);
      if (view === "list") {
        const tag = screen.getByText("Enabled, not loaded").closest(".ant-tag");
        expect(tag).toHaveStyle({ maxWidth: "100%", whiteSpace: "normal" });
      }
      expect(screen.queryByRole("switch")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Load now" }));
      expect(onEnable).toHaveBeenCalledWith(target);
    }
    expect(onEnable).toHaveBeenCalledTimes(2);
    expect(onRepair).not.toHaveBeenCalled();
    expect(onDisable).not.toHaveBeenCalled();
  });

  it("clears the red error tag when refreshed data reports active", () => {
    const { rerender } = render(
      <InstalledPluginList {...props} plugins={[plugin(true, "failed")]} />,
    );
    expectTags("Error", "error", 1);
    fireEvent.click(screen.getByLabelText("pluginManager.catalogRefresh"));
    expect(props.onRefresh).toHaveBeenCalledOnce();
    rerender(
      <InstalledPluginList {...props} plugins={[plugin(true, "active")]} />,
    );
    expectTags("Running", "success", 1);
    expect(screen.queryByText("Error")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("skills.listView"));
    expectTags("Running", "success", 1);
    expect(screen.queryByText("Error")).not.toBeInTheDocument();
  });

  it.each([
    [false, false, "inactive", "common.enable", props.onEnable],
    [true, true, "failed", "pluginManager.repair", props.onRepair],
    [true, true, "active", "common.disable", props.onDisable],
  ] as const)(
    "offers enabled=%s loaded=%s status=%s action %s",
    (enabled, loaded, status, label, action) => {
      [props.onEnable, props.onRepair, props.onDisable].forEach((handler) =>
        handler.mockClear(),
      );
      const target = { ...plugin(loaded, status), enabled };
      render(<InstalledPluginList {...props} plugins={[target]} />);
      fireEvent.click(
        status === "failed"
          ? screen.getByRole("button", { name: label })
          : screen.getByRole("switch", { name: target.name, checked: enabled }),
      );
      expect(action).toHaveBeenCalledOnce();
      expect(action).toHaveBeenCalledWith(target);
      for (const other of [
        props.onEnable,
        props.onRepair,
        props.onDisable,
      ].filter((handler) => handler !== action))
        expect(other).not.toHaveBeenCalled();
    },
  );
});
