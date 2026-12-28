import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Grid } from "antd";
import { useContext, type ComponentType } from "react";
import { Route, Routes, useLocation, useSearchParams } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "@/test/common_setup";
import { themeApi } from "@/api/modules/theme";
import { channelApi } from "@/api/modules/channel";
import * as apiRequest from "@/api/request";
import type { AgentsRunningConfig } from "@/api/types";
import { ThemeProvider, useTheme } from "@/contexts/ThemeContext";
import type { MenuItem } from "@/plugins/registry/types";
import { DEFAULT_FOCUS_ITEM_IDS, useSidebarStore } from "@/stores/sidebarStore";
import { useAgentStore } from "@/stores/agentStore";
import { settingsSearchRegistry } from "@/plugins/settingsSearch";
import { SettingsSearchNavigation } from "./SettingsSearchNavigation";
import { SettingsRuntimeConfigContext } from "./SettingsSearchRequest";

const openExternalLinkMock = vi.hoisted(() => vi.fn());
vi.mock("@/utils/openExternalLink", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/utils/openExternalLink")>()),
  openExternalLink: openExternalLinkMock,
}));

// JSDOM cannot run NumberFlow's custom-element animation lifecycle.
vi.mock("@number-flow/react", () => ({
  default: ({ value, suffix }: { value: number; suffix?: string }) => (
    <span>
      {value}
      {suffix}
    </span>
  ),
}));

// Verify editor state separately from Motion's browser-only exit lifecycle.
vi.mock("@/components/interaction/SharedModal", () => ({
  SharedModal: ({ open, onCancel, children }: import("antd").ModalProps) =>
    open ? (
      <div role="dialog">
        <button onClick={onCancel}>Close</button>
        {children}
      </div>
    ) : null,
}));

const registry = vi.hoisted(() => ({
  routes: [] as Array<{
    id: string;
    path: string;
    Component: ComponentType;
    source?: string;
  }>,
  agentMenu: [] as MenuItem[],
  settingsMenu: [] as MenuItem[],
  pluginLoading: false,
}));

vi.mock("@/plugins/registry/hooks", () => ({
  useRoutes: () => registry.routes,
  useMenuItems: (location: string) => {
    if (location === "primary.agentScoped") return registry.agentMenu;
    if (location === "primary.settings") return registry.settingsMenu;
    return [];
  },
}));

vi.mock("@/plugins/PluginContext", () => ({
  usePlugins: () => ({ loading: registry.pluginLoading }),
}));

import SettingsCenter from ".";

function LocationProbe() {
  return <output data-testid="location">{useLocation().pathname}</output>;
}

describe("SettingsCenter", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    openExternalLinkMock.mockReset();
    vi.spyOn(Grid, "useBreakpoint").mockReturnValue({ md: true });
    registry.routes = [];
    registry.agentMenu = [];
    registry.settingsMenu = [];
    registry.pluginLoading = false;
    useAgentStore.setState({
      selectedAgent: "native",
      agents: ["qwenpaw", "codex", "qoder"].map((backend) => ({
        id: backend === "qwenpaw" ? "native" : backend,
        name: `${backend} target`,
        description: "",
        workspace_dir: "",
        enabled: true,
        backend,
      })),
    });
    localStorage.removeItem("qwenpaw_chat_wide_mode");
    localStorage.removeItem("qwenpaw_tool_calls_default_expanded");
    localStorage.removeItem("qwenpaw_tool_display_mode");
    localStorage.removeItem("qwenpaw_assistant_message_display_mode");
    localStorage.removeItem("qwenpaw_show_thinking");
    localStorage.removeItem("qwenpaw-theme");
    useSidebarStore.setState({
      focusItemIds: DEFAULT_FOCUS_ITEM_IDS,
      hiddenPluginItemIds: [],
    });
  });

  it("exposes only available operational routes in search and drops them on revocation", async () => {
    const inbox = {
      id: "core.inbox",
      path: "/inbox",
      source: "core",
      Component: () => null,
    };
    registry.routes = [inbox];
    const view = () => (
      <>
        <SettingsCenter />
        <LocationProbe />
      </>
    );
    const { rerender } = renderWithProviders(view(), {
      initialEntries: ["/settings/general"],
    });
    const search = screen.getByPlaceholderText("Search settings");
    const command = "Inbox · Command approvals";
    expect(screen.queryByText(command)).toBeNull();
    await userEvent.type(search, "approvals");
    expect(screen.queryByText(command)).toBeNull();
    registry.agentMenu = [
      {
        id: inbox.id,
        route: inbox.id,
        location: "primary.agentScoped",
        label: "Inbox",
      },
    ];
    rerender(view());
    expect(screen.getByRole("button", { name: command })).toBeVisible();
    expect(screen.getByText("Inbox → Mail Access Control")).toBeVisible();
    registry.routes = [{ ...inbox, source: "other" }];
    rerender(view());
    expect(screen.queryByText(command)).toBeNull();
    registry.routes = [inbox];
    rerender(view());
    await userEvent.click(screen.getByRole("button", { name: command }));
    expect(screen.getByTestId("location")).toHaveTextContent("/inbox");
  });

  it("hides the statistics shortcut when switching to an unsupported backend", async () => {
    registry.routes = [
      {
        id: "core.agent-stats",
        path: "/agent-stats",
        source: "core",
        Component: () => null,
      },
    ];
    registry.agentMenu = [
      {
        id: "core.agent-stats",
        route: "core.agent-stats",
        location: "primary.agentScoped",
        label: "Agent Statistics",
      },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Agent Statistics",
    );
    expect(screen.getByText("Agent Statistics")).toBeVisible();
    act(() => useAgentStore.setState({ selectedAgent: "codex" }));
    expect(screen.queryByText("Agent Statistics")).toBeNull();
    act(() => useAgentStore.setState({ selectedAgent: "native" }));
    expect(screen.getByText("Agent Statistics")).toBeVisible();
  });

  it.each([
    { top: 321, height: 250, expected: 15 },
    { top: 303, height: 250, expected: 0 },
    { top: 420, height: 0, expected: 0 },
  ])(
    "only reveals a clipped current item inside the settings menu ($top, $height)",
    async ({ top, height, expected }) => {
      registry.routes = [
        {
          id: "core.token-usage",
          path: "/token-usage",
          Component: () => <div>Report contents</div>,
        },
      ];
      vi.spyOn(Element.prototype, "clientHeight", "get").mockImplementation(
        function (this: Element) {
          return this.tagName === "NAV" ? height : 0;
        },
      );
      vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
        function (this: Element) {
          return this.tagName === "NAV"
            ? new DOMRect(0, 100, 200, height)
            : new DOMRect(0, top, 150, 44);
        },
      );
      renderWithProviders(<SettingsCenter />, {
        initialEntries: ["/settings/token-usage"],
      });
      const nav = screen.getByRole("navigation");
      expect(nav.querySelector('[aria-current="page"]')).toHaveTextContent(
        /Token/i,
      );
      expect(nav.scrollTop).toBe(expected);
      // A late import capability must not undo manual navigation.
      nav.scrollTop = 72;
      act(() => useAgentStore.setState({ selectedAgent: "codex" }));
      act(() => useAgentStore.setState({ selectedAgent: "native" }));
      expect(nav.scrollTop).toBe(72);
      const search = screen.getByPlaceholderText("Search settings");
      await userEvent.type(search, "Token");
      expect(search).toHaveFocus();
      expect(nav.scrollTop).toBe(72);
      expect(screen.getByRole("main").scrollTop).toBe(0);
    },
  );

  it("opens model configuration when searching the legacy maximum-input-length name", async () => {
    registry.routes = [
      {
        id: "core.agent-config",
        path: "/agent-config",
        Component: () => <div>Runtime settings</div>,
      },
      {
        id: "core.models",
        path: "/models",
        Component: () => <div>Model settings</div>,
      },
    ];
    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      { initialEntries: ["/settings/general"] },
    );
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Max Input Length",
    );
    await userEvent.click(
      screen.getByRole("button", { name: /Max Context Length/ }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/settings/models",
    );
    expect(screen.getByText("Model settings")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("Choose an item");
  });

  it("refreshes result availability after config changes without remounting", async () => {
    vi.spyOn(apiRequest, "request").mockResolvedValue({
      memory_manager_backend: "none",
    });
    function RuntimeSettings() {
      const updateSearch = useContext(SettingsRuntimeConfigContext);
      return (
        <>
          <button
            onClick={() =>
              updateSearch("native", {
                memory_manager_backend: "remelight",
              } as AgentsRunningConfig)
            }
          >
            Enable memory
          </button>
          <button
            onClick={() =>
              updateSearch("native", {
                memory_manager_backend: "none",
              } as AgentsRunningConfig)
            }
          >
            Disable memory
          </button>
          <button
            onClick={() =>
              updateSearch("other-agent", {
                memory_manager_backend: "remelight",
              } as AgentsRunningConfig)
            }
          >
            Other agent saved
          </button>
        </>
      );
    }
    registry.routes = [
      {
        id: "core.agent-config",
        path: "/agent-config",
        Component: RuntimeSettings,
      },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/agent-config"],
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Model Name",
    );
    const result = screen.getByRole("button", { name: /^Model Name/ });
    await waitFor(() => expect(result).toBeDisabled());
    await userEvent.click(
      screen.getByRole("button", { name: "Enable memory" }),
    );
    expect(result).toBeEnabled();
    await userEvent.click(
      screen.getByRole("button", { name: "Disable memory" }),
    );
    expect(result).toBeDisabled();
    await userEvent.click(
      screen.getByRole("button", { name: "Other agent saved" }),
    );
    expect(result).toBeDisabled();
  });

  it("keeps a saved config newer than an outstanding availability request", async () => {
    let resolveRequest!: (config: AgentsRunningConfig) => void;
    vi.spyOn(apiRequest, "request").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveRequest = resolve;
        }),
    );
    function RuntimeSettings() {
      const updateSearch = useContext(SettingsRuntimeConfigContext);
      return (
        <button
          onClick={() =>
            updateSearch("native", {
              memory_manager_backend: "remelight",
            } as AgentsRunningConfig)
          }
        >
          Enable memory
        </button>
      );
    }
    registry.routes = [
      {
        id: "core.agent-config",
        path: "/agent-config",
        Component: RuntimeSettings,
      },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/agent-config"],
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Enable memory" }),
    );
    await act(async () => {
      resolveRequest({ memory_manager_backend: "none" } as AgentsRunningConfig);
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Model Name",
    );
    expect(screen.getByRole("button", { name: /^Model Name/ })).toBeEnabled();
  });

  it("opens the plugin section and requested subtab from a search result", async () => {
    function PluginProbe() {
      const location = useLocation();
      const query = new URLSearchParams(location.search);
      return (
        <output data-testid="plugin-query">
          {query.get("tab")}:{query.get("view")}
        </output>
      );
    }
    registry.routes = [
      { id: "core.marketplace", path: "/market", Component: PluginProbe },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Official Plugins",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Official Plugins" }),
    );
    expect(screen.getByTestId("plugin-query")).toHaveTextContent(
      "plugins:official",
    );
  });

  it("uses dark preset swatches when dark theme is active", async () => {
    localStorage.setItem("qwenpaw-theme", "dark");

    const { container } = renderWithProviders(
      <ThemeProvider>
        <SettingsCenter />
      </ThemeProvider>,
      { initialEntries: ["/settings/general"] },
    );

    expect(container.querySelector('[data-theme="dark"]')).not.toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Edit Custom theme" }),
    );
    await userEvent.click(
      screen.getByRole("combobox", { name: "Theme palette" }),
    );

    const swatches = Array.from(
      document.querySelectorAll<HTMLElement>('[aria-hidden="true"]'),
    ).filter((element) => element.textContent === "Aa");
    expect(swatches.length).toBeGreaterThanOrEqual(6);
    expect(
      swatches.every(
        (swatch) => swatch.style.background !== "rgb(255, 255, 255)",
      ),
    ).toBe(true);
  });

  it("flushes an edited theme when the editor closes", async () => {
    vi.spyOn(themeApi, "get").mockResolvedValue({ radius: "8px" });
    const update = vi
      .spyOn(themeApi, "update")
      .mockImplementation(async (theme) => theme);
    function ThemeProbe() {
      const { previewTheme } = useTheme();
      return <output data-testid="theme-preview">{previewTheme.radius}</output>;
    }
    renderWithProviders(
      <ThemeProvider>
        <SettingsCenter />
        <ThemeProbe />
      </ThemeProvider>,
      { initialEntries: ["/settings/general"] },
    );
    await waitFor(() =>
      expect(screen.getByTestId("theme-preview")).toHaveTextContent("8px"),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Edit Custom theme" }),
    );
    const radius = screen.getByRole("spinbutton", { name: "Corner radius" });
    await userEvent.clear(radius);
    await userEvent.type(radius, "9");
    expect(screen.getByTestId("theme-preview")).toHaveTextContent("9px");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(update).toHaveBeenCalledWith({ radius: "9px" }));
    expect(screen.getByTestId("theme-preview")).toHaveTextContent("9px");
  });

  it("does not reset a theme when the pending edit fails", async () => {
    vi.spyOn(themeApi, "get").mockResolvedValue({ radius: "8px" });
    const update = vi
      .spyOn(themeApi, "update")
      .mockRejectedValue(new Error("offline"));
    const reset = vi.spyOn(themeApi, "reset").mockResolvedValue(undefined);
    renderWithProviders(
      <ThemeProvider>
        <SettingsCenter />
      </ThemeProvider>,
      { initialEntries: ["/settings/general"] },
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Edit Custom theme" }),
    );
    const radius = screen.getByRole("spinbutton", { name: "Corner radius" });
    await userEvent.clear(radius);
    await userEvent.type(radius, "9");
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => expect(update).toHaveBeenCalledWith({ radius: "9px" }));
    expect(reset).not.toHaveBeenCalled();
    expect(radius).toHaveDisplayValue("9");
  });

  it("persists the standard and wide message widths", async () => {
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    const appearance = screen
      .getByRole("heading", { name: "Appearance & language" })
      .closest("section");
    const messageDisplay = screen
      .getByRole("heading", { name: "Message display" })
      .closest("section");
    expect(appearance).not.toBeNull();
    expect(messageDisplay).not.toBeNull();
    await waitFor(() =>
      expect(within(messageDisplay!).getByText("Message width")).toBeVisible(),
    );
    expect(within(appearance!).getByText("Desktop Mode")).toBeVisible();
    expect(
      within(appearance!).getByRole("button", { name: "Open" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("heading", { name: "Desktop app" }),
    ).not.toBeInTheDocument();
    const thinkingDisplay = within(messageDisplay!).getByText("Show thinking");
    const toolDisplay = within(messageDisplay!).getByText("Tool display");
    expect(
      thinkingDisplay.compareDocumentPosition(toolDisplay) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const standard = within(messageDisplay!).getByText("Standard");
    const wide = within(messageDisplay!).getByText("Wide");

    await userEvent.click(wide);

    expect(localStorage.getItem("qwenpaw_chat_wide_mode")).toBe("true");

    await userEvent.click(standard);

    expect(localStorage.getItem("qwenpaw_chat_wide_mode")).toBeNull();
  });

  it("offers color palettes without font controls", async () => {
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    await userEvent.click(
      screen.getByRole("button", { name: "Edit Custom theme" }),
    );
    const palette = screen.getByRole("combobox", {
      name: "Theme palette",
    });
    await userEvent.click(palette);

    const swatches = Array.from(
      document.querySelectorAll<HTMLElement>('[aria-hidden="true"]'),
    ).filter((element) => element.textContent === "Aa");
    expect(swatches.length).toBeGreaterThanOrEqual(6);
    expect(
      swatches.every(
        (swatch) => swatch.style.background === "rgb(255, 255, 255)",
      ),
    ).toBe(true);

    for (const name of [
      "QwenPaw",
      "Codex",
      "Ayu",
      "Catppuccin",
      "Dracula",
      "Everforest",
    ]) {
      expect(screen.getAllByText(name).length).toBeGreaterThan(0);
    }
    expect(screen.queryByText("Font family")).not.toBeInTheDocument();
    expect(screen.queryByText("Monospace family")).not.toBeInTheDocument();

    await userEvent.click(screen.getByText("Dracula"));

    expect(
      screen
        .getAllByText("Dracula")
        .some((element) => element.closest(".ant-select-selection-item")),
    ).toBe(true);
  });

  it("persists message display preferences", async () => {
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    await waitFor(() => expect(screen.getByText("Card view")).toBeVisible());
    const thinkingSwitch = screen.getByRole("switch", {
      name: "Show thinking",
    });
    expect(thinkingSwitch).toBeChecked();
    await userEvent.click(thinkingSwitch);
    await userEvent.click(screen.getByText("Raw parameters"));

    await userEvent.click(screen.getByText("Collapse process"));

    expect(localStorage.getItem("qwenpaw_tool_display_mode")).toBe(
      "raw-input-output",
    );
    expect(localStorage.getItem("qwenpaw_show_thinking")).toBe("false");
    const storedMode = localStorage.getItem(
      "qwenpaw_assistant_message_display_mode",
    );
    expect(storedMode).toBe("process-collapsed");
  });

  it("carries the plugin entry after a child changes only the query", async () => {
    function Child() {
      const [, setParams] = useSearchParams();
      const here = useLocation();
      return (
        <button
          data-href={here.pathname + here.search}
          onClick={() => setParams({ tab: "memory" })}
        >
          query {here.state?.pluginListEntry}
        </button>
      );
    }
    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
        <Child />
      </>,
      {
        initialEntries: [
          {
            pathname: "/settings/general",
            state: {
              settingsReturnTo: "/market?tab=plugins",
              pluginListEntry: "origin",
            },
          },
        ],
      },
    );
    await userEvent.click(screen.getByRole("button", { name: "query origin" }));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "query origin" }),
      ).toHaveAttribute("data-href", "/settings/general?tab=memory"),
    );
    await userEvent.click(screen.getByRole("button", { name: "Back to app" }));
    expect(
      screen.getByRole("button", { name: "query origin" }),
    ).toHaveAttribute("data-href", "/market?tab=plugins");
    expect(screen.getByRole("button", { name: "query origin" })).toBeVisible();
  });
  it("returns to the page that opened settings", async () => {
    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      {
        initialEntries: [
          {
            pathname: "/settings/general",
            state: { settingsReturnTo: "/files" },
          },
        ],
      },
    );

    await userEvent.click(screen.getByRole("button", { name: "Back to app" }));

    expect(screen.getByTestId("location")).toHaveTextContent("/files");
  });

  it("redirects an unknown settings page while preserving the return path", async () => {
    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      {
        initialEntries: [
          {
            pathname: "/settings/unknown-page",
            state: { settingsReturnTo: "/files" },
          },
        ],
      },
    );

    await waitFor(() => {
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/settings/general",
      );
    });
    expect(screen.getByRole("heading", { name: "General" })).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Back to app" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/files");
  });

  it("does not redirect a potential plugin deep link while plugins load", async () => {
    registry.pluginLoading = true;
    const view = renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      { initialEntries: ["/settings/plugin-account"] },
    );

    expect(screen.getByTestId("location")).toHaveTextContent(
      "/settings/plugin-account",
    );
    expect(screen.queryByRole("heading", { name: "General" })).toBeNull();

    registry.pluginLoading = false;
    view.rerender(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/settings/general",
      );
    });
  });

  it("includes scheduled tasks in agent settings", () => {
    const EmptyPage = () => null;
    registry.routes = [
      { id: "core.security", path: "/security", Component: EmptyPage },
      { id: "core.channels", path: "/channels", Component: EmptyPage },
      { id: "core.cron-jobs", path: "/cron-jobs", Component: EmptyPage },
      { id: "core.heartbeat", path: "/heartbeat", Component: EmptyPage },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    const globalGroup = screen
      .getByRole("heading", { name: "Global settings" })
      .closest("section");
    const agentGroup = screen
      .getByRole("heading", { name: "Agent configuration" })
      .closest("section");
    expect(globalGroup).not.toBeNull();
    expect(agentGroup).not.toBeNull();
    expect(within(globalGroup!).getByText("Security")).toBeVisible();
    expect(within(globalGroup!).queryByText("Channels")).toBeNull();
    expect(within(globalGroup!).queryByText("Cron Jobs")).toBeNull();
    expect(within(globalGroup!).queryByText("Heartbeat")).toBeNull();
    expect(within(agentGroup!).getByText("Channels")).toBeVisible();
    expect(within(agentGroup!).getByText("Cron Jobs")).toBeVisible();
    expect(within(agentGroup!).getByText("Heartbeat")).toBeVisible();
  });

  it("keeps sidebar customization out of General settings", async () => {
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    expect(
      screen.queryByRole("heading", { name: "Settings" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Back to app" })).toBeVisible();
    expect(screen.getByRole("heading", { name: "General" })).toBeVisible();
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: "Appearance & language" }),
      ).toBeVisible(),
    );
    expect(screen.getByText("Language")).toBeVisible();
    await waitFor(() => expect(screen.getByText("Theme")).toBeVisible());
    expect(screen.getByText("Message width")).toBeVisible();
    expect(screen.queryByText("Sidebar content")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Sidebar" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Sidebar", level: 3 }),
    ).toBeVisible();
    expect(
      screen.queryByText("Language, theme and application behavior"),
    ).not.toBeInTheDocument();
  });

  it("expands agent pages and keeps their sidebar controls", async () => {
    const EmptyPage = () => null;
    const ImportPage = () => <div>PawPort import workflow</div>;
    const agentPages = [
      ["core.channels", "/channels", "Channels"],
      ["core.heartbeat", "/heartbeat", "Heartbeat"],
      ["core.skills", "/skills", "Skills"],
      ["core.tools", "/tools", "Tools"],
      ["core.mcp", "/mcp", "MCP"],
      ["core.acp", "/acp", "ACP"],
      ["core.import", "/imports", "Import"],
      ["core.agent-config", "/agent-config", "Configuration"],
    ] as const;
    const operationalPages = [
      ["core.sessions", "/sessions"],
      ["core.cron-jobs", "/cron-jobs"],
      ["core.files", "/files"],
      ["core.agent-stats", "/agent-stats"],
      ["core.checkpoints", "/checkpoints"],
    ] as const;
    registry.routes = [
      { id: "core.marketplace", path: "/market", Component: EmptyPage },
      ...agentPages.map(([id, path]) => ({
        id,
        path,
        Component: id === "core.import" ? ImportPage : EmptyPage,
      })),
      ...operationalPages.map(([id, path]) => ({
        id,
        path,
        Component: EmptyPage,
      })),
    ];
    registry.agentMenu = [
      {
        id: "core.marketplace",
        location: "primary.agentScoped",
        label: "Marketplace",
        route: "core.marketplace",
      },
      {
        id: "core.sessions",
        location: "primary.agentScoped",
        label: "Sessions",
        route: "core.sessions",
      },
      {
        id: "core.cron-jobs",
        location: "primary.agentScoped",
        label: "Cron Jobs",
        route: "core.cron-jobs",
      },
    ];

    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      { initialEntries: ["/settings/general"] },
    );

    const agentGroup = screen
      .getByRole("heading", { name: "Agent configuration" })
      .closest("section");
    expect(agentGroup).not.toBeNull();
    for (const [, , label] of agentPages) {
      expect(
        within(agentGroup!).getByRole("button", { name: label }),
      ).toBeVisible();
    }
    expect(
      within(agentGroup!)
        .getAllByRole("button", { name: /^(ACP|Import|Configuration)$/ })
        .map((button) => button.textContent),
    ).toEqual(["ACP", "Import", "Configuration"]);
    expect(useSidebarStore.getState().focusItemIds).not.toContain(
      "core.import",
    );
    expect(screen.getByRole("button", { name: "Extension" })).toBeVisible();
    for (const label of [
      "Sessions",
      "Files",
      "Agent Statistics",
      "Checkpoints",
    ]) {
      expect(
        within(agentGroup!).queryByRole("button", { name: label }),
      ).not.toBeInTheDocument();
    }

    await userEvent.click(
      within(agentGroup!).getByRole("button", { name: "Tools" }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent("/settings/tools");

    await userEvent.click(
      within(agentGroup!).getByRole("button", { name: "Import" }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/settings/import",
    );
    expect(screen.getByText("PawPort import workflow")).toBeVisible();

    const search = screen.getByPlaceholderText("Search settings");
    await userEvent.type(search, "other AI applications");
    expect(screen.getByRole("button", { name: "Import" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "ACP" }),
    ).not.toBeInTheDocument();
    await userEvent.clear(search);

    await userEvent.click(screen.getByRole("button", { name: "General" }));
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));

    await waitFor(() =>
      expect(
        screen.getByRole("heading", { level: 3, name: "Agent configuration" }),
      ).toBeVisible(),
    );
    expect(
      screen.getByRole("button", { name: "Move Sessions" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Move Cron Jobs" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Move Marketplace" }),
    ).toBeVisible();
  });

  it.each(["codex", "qoder"])(
    "hides Import for %s while preserving the route and restoring it for QwenPaw",
    async (backend) => {
      registry.routes = [
        { id: "core.acp", path: "/acp", Component: () => null },
        { id: "core.import", path: "/imports", Component: () => null },
      ];
      renderWithProviders(
        <>
          <SettingsCenter />
          <LocationProbe />
        </>,
        { initialEntries: ["/settings/import"] },
      );

      expect(screen.getByRole("button", { name: "Import" })).toBeVisible();
      act(() => useAgentStore.setState({ selectedAgent: backend }));
      expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/settings/import",
      );

      await userEvent.type(
        screen.getByPlaceholderText("Search settings"),
        "other AI applications",
      );
      expect(screen.getByText("No matching settings")).toBeVisible();
      act(() => useAgentStore.setState({ selectedAgent: "native" }));
      expect(screen.getByRole("button", { name: "Import" })).toBeVisible();
    },
  );

  it("moves resource management pages into Global settings", () => {
    const EmptyPage = () => null;
    registry.routes = [
      { id: "core.agents", path: "/agents", Component: EmptyPage },
      { id: "core.models", path: "/models", Component: EmptyPage },
      { id: "core.skill-pool", path: "/skill-pool", Component: EmptyPage },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    expect(
      screen.queryByRole("heading", { name: "Resource management" }),
    ).not.toBeInTheDocument();
    const globalGroup = screen
      .getByRole("heading", { name: "Global settings" })
      .closest("section");
    expect(globalGroup).not.toBeNull();
    expect(within(globalGroup!).getByText("Agent Management")).toBeVisible();
    expect(within(globalGroup!).getByText("Models")).toBeVisible();
    expect(within(globalGroup!).getByText("Skill Pool")).toBeVisible();
  });

  it("reuses sidebar registry icons for matching settings routes", () => {
    const ChannelIcon = () => <svg data-testid="sidebar-channel-icon" />;
    registry.routes = [
      { id: "core.channels", path: "/channels", Component: () => null },
    ];
    registry.agentMenu = [
      {
        id: "core.channels",
        location: "primary.agentScoped",
        label: "Channels",
        route: "core.channels",
        icon: ChannelIcon,
      },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    expect(
      within(screen.getByRole("button", { name: "Channels" })).getByTestId(
        "sidebar-channel-icon",
      ),
    ).toBeVisible();
  });

  it("opens plugin settings at the original registered path", async () => {
    const PluginSettings = () => <div>Plugin configuration form</div>;
    registry.routes = [
      {
        id: "example.settings",
        path: "/example-settings",
        Component: PluginSettings,
      },
    ];
    registry.settingsMenu = [
      {
        id: "example.settings.menu",
        location: "primary.settings",
        label: "Example extension",
        route: "example.settings",
      },
    ];

    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      { initialEntries: ["/settings/general"] },
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Example extension" }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/example-settings",
    );
    expect(
      screen.queryByText("Plugin configuration form"),
    ).not.toBeInTheDocument();
  });

  it("searches late plugin registrations and locates fields at their registered route", async () => {
    Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
      {},
    ] as unknown as DOMRectList);
    const PluginSettings = () => (
      <section
        data-testid="plugin-timeout"
        data-settings-target="example.timeout"
      >
        Timeout editor
      </section>
    );
    registry.routes = [
      {
        id: "example.settings",
        path: "/example-settings",
        Component: PluginSettings,
      },
    ];
    registry.settingsMenu = [
      {
        id: "example.menu",
        label: "Example extension",
        route: "example.settings",
        location: "primary.settings",
      },
    ];
    renderWithProviders(
      <>
        <SettingsSearchNavigation />
        <LocationProbe />
        <Routes>
          <Route path="/settings/*" element={<SettingsCenter />} />
          <Route path="/example-settings" element={<PluginSettings />} />
        </Routes>
      </>,
      { initialEntries: ["/settings/general"] },
    );
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Example timeout",
    );
    expect(screen.getByText("No matching settings")).toBeVisible();
    let registration: { dispose(): void };
    act(() => {
      registration = settingsSearchRegistry.register("example", [
        {
          id: "timeout",
          routeId: "example.settings",
          label: "Request timeout",
          groupPath: ["Connection"],
          keywords: ["timeout"],
          target: { targetId: "example.timeout" },
        },
      ]);
    });
    await userEvent.click(
      screen.getByRole("button", { name: /Request timeout/ }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/example-settings",
    );
    await waitFor(() =>
      expect(screen.getByTestId("plugin-timeout")).toHaveAttribute(
        "data-search-highlight",
        "true",
      ),
    );
    act(() => registration.dispose());
  });

  it("preserves href-only plugin settings", async () => {
    registry.settingsMenu = [
      {
        id: "example.external-settings",
        location: "primary.settings",
        label: "External settings",
        href: "https://example.com/settings",
      },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    await userEvent.click(
      screen.getByRole("button", { name: "External settings" }),
    );

    expect(openExternalLinkMock).toHaveBeenCalledWith(
      "https://example.com/settings",
    );
  });

  it("shows plugin availability and removes field results when their route disappears", async () => {
    registry.routes = [
      {
        id: "example.settings",
        path: "/example-settings",
        Component: () => null,
      },
    ];
    const registration = settingsSearchRegistry.register("example", [
      {
        id: "horizon",
        routeId: "example.settings",
        label: "Recall horizon",
        groupPath: ["Recall"],
        target: { targetId: "example.horizon" },
        availability: {
          available: false,
          reason: "Memory backend is disabled",
        },
      },
    ]);
    const view = renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "horizon",
    );
    expect(
      screen.getByRole("button", { name: /Recall horizon/ }),
    ).toBeDisabled();
    expect(screen.getByText("Memory backend is disabled")).toBeVisible();
    registry.routes = [];
    view.rerender(<SettingsCenter />);
    expect(
      screen.queryByRole("button", { name: /Recall horizon/ }),
    ).not.toBeInTheDocument();
    act(() => registration.dispose());
  });

  it("allows a plugin shortcut to be selected for the sidebar", async () => {
    registry.routes = [
      {
        id: "example.settings",
        path: "/example-settings",
        Component: () => null,
      },
    ];
    registry.settingsMenu = [
      {
        id: "example.settings.menu",
        location: "primary.settings",
        label: "Example extension",
        route: "example.settings",
      },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Remove Example extension" }),
    );
    expect(useSidebarStore.getState().hiddenPluginItemIds).not.toContain(
      "example.settings.menu",
    );
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(useSidebarStore.getState().hiddenPluginItemIds).toContain(
      "example.settings.menu",
    );
    expect(screen.getAllByText("Example extension").length).toBeGreaterThan(0);
  });

  it("allows a global settings page to be added to the sidebar", async () => {
    registry.routes = [
      {
        id: "core.security",
        path: "/security",
        Component: () => null,
      },
    ];
    registry.settingsMenu = [
      {
        id: "core.security",
        location: "primary.settings",
        label: "Security",
        route: "core.security",
      },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    expect(
      screen.queryByRole("heading", { level: 3, name: "Global settings" }),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { level: 3, name: "Global settings" }),
      ).toBeVisible(),
    );
    await userEvent.click(screen.getByRole("button", { name: "Add Security" }));
    expect(useSidebarStore.getState().focusItemIds).not.toContain(
      "core.security",
    );
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(useSidebarStore.getState().focusItemIds).toContain("core.security");
  });

  it("finds nested settings and navigates to their page", async () => {
    registry.routes = [
      {
        id: "core.cron-jobs",
        path: "/cron-jobs",
        Component: () => <div>Jobs page</div>,
      },
    ];
    renderWithProviders(
      <>
        <SettingsCenter />
        <LocationProbe />
      </>,
      { initialEntries: ["/settings/cron-jobs"] },
    );
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "sidebar",
    );
    const navigation = screen.getByRole("navigation");
    expect(
      within(navigation).getByRole("button", { name: "General" }),
    ).toBeInTheDocument();
    await userEvent.click(
      within(navigation).getByRole("button", { name: "Sidebar" }),
    );
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/settings/general",
    );
    expect(
      screen.getByRole("heading", { name: "Sidebar" }),
    ).toBeInTheDocument();
  });

  it("retries the channel catalog without navigating to missing channels", async () => {
    vi.spyOn(channelApi, "listChannelSchemas")
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({});
    vi.spyOn(channelApi, "listChannelTypes").mockResolvedValue(["telegram"]);
    registry.routes = [
      { id: "core.channels", path: "/channels", Component: () => null },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    const search = screen.getByPlaceholderText("Search settings");
    await userEvent.type(search, "WeChat");
    await userEvent.click(
      await screen.findByRole("button", { name: /Retry/i }),
    );
    expect(
      await screen.findByRole("button", { name: /WeChat.*unavailable/i }),
    ).toBeDisabled();
    await userEvent.clear(search);
    await userEvent.type(search, "Telegram");
    expect(
      await screen.findByRole("button", { name: /Telegram/ }),
    ).toBeEnabled();
  });
  it("indexes custom channel labels from metadata and drops the previous agent's names", async () => {
    vi.spyOn(channelApi, "listChannelSchemas").mockResolvedValue({
      custom_bus: {
        label: "Team bus",
        description: "",
        plugin_id: "bus",
        config_fields: [],
      },
    });
    registry.routes = [
      { id: "core.channels", path: "/channels", Component: () => null },
    ];
    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });
    await userEvent.type(
      screen.getByPlaceholderText("Search settings"),
      "Team bus",
    );
    expect(
      await screen.findByRole("button", { name: /Team bus/ }),
    ).toBeVisible();
    act(() => useAgentStore.setState({ selectedAgent: "codex" }));
    expect(
      screen.queryByRole("button", { name: /Team bus/ }),
    ).not.toBeInTheDocument();
  });

  it("controls built-in and plugin shortcuts independently by section", async () => {
    registry.routes = [
      { id: "core.security", path: "/security", Component: () => null },
      {
        id: "example.settings",
        path: "/example-settings",
        Component: () => null,
      },
    ];
    registry.settingsMenu = [
      {
        id: "core.security",
        location: "primary.settings",
        label: "Security",
        route: "core.security",
      },
      {
        id: "example.settings.menu",
        location: "primary.settings",
        label: "Example extension",
        route: "example.settings",
      },
    ];

    renderWithProviders(<SettingsCenter />, {
      initialEntries: ["/settings/general"],
    });

    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.click(screen.getByRole("button", { name: "Add Security" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Remove Example extension" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(useSidebarStore.getState().focusItemIds).toContain("core.security");
    expect(useSidebarStore.getState().hiddenPluginItemIds).toContain(
      "example.settings.menu",
    );
  });
});
