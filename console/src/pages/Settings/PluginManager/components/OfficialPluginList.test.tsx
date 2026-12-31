// @vitest-environment jsdom
import { fireEvent, screen, within } from "@testing-library/react";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  OfficialPluginCatalogEntry,
  PluginInfo,
} from "@/api/modules/plugin";
import { renderWithProviders as render } from "@/test/common_setup";
import { OfficialPluginList } from "./OfficialPluginList";

const hoisted = vi.hoisted(() => ({
  plugins: [] as OfficialPluginCatalogEntry[],
  handleInstall: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));

vi.mock("@/hooks/useIsMobile", () => ({
  useIsMobile: () => false,
}));

vi.mock("../hooks/useOfficialPlugins", () => ({
  useOfficialPlugins: () => ({
    loading: false,
    catalogError: null,
    plugins: hoisted.plugins,
    installingId: null,
    loadCatalog: vi.fn(),
    handleInstall: hoisted.handleInstall,
  }),
}));

function makeEntry(
  version: string,
  overrides: Partial<OfficialPluginCatalogEntry> = {},
): OfficialPluginCatalogEntry {
  return {
    id: `creator-${version}`,
    plugin_id: "creator",
    name: "Creator",
    description: `Description ${version}`,
    version,
    author: "AgentScope",
    kind: "tool",
    size: `${version} MB`,
    sha256: "sha",
    install_url: `https://example.com/creator-${version}.zip`,
    installed: false,
    upgrade_available: false,
    ...overrides,
  };
}

function selectVersion(article: HTMLElement, version: string) {
  fireEvent.mouseDown(
    within(article).getByRole("combobox", {
      name: "pluginManager.catalogVersion",
    }),
  );
  fireEvent.click(screen.getByText(`v${version}`));
}

describe("OfficialPluginList", () => {
  beforeEach(() => {
    hoisted.plugins.length = 0;
    hoisted.handleInstall.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("opens with the linked category selected and clears it from the URL when choosing All", () => {
    hoisted.plugins.push(
      makeEntry("1.0.0", {
        id: "codex-1.0.0",
        plugin_id: "qwenpaw-harness-codex",
        name: "Codex Harness",
        kind: "harness",
      }),
      makeEntry("1.0.0"),
    );
    function LocationProbe() {
      return (
        <output data-testid="search-params">{useLocation().search}</output>
      );
    }
    render(
      <>
        <OfficialPluginList onInstalled={vi.fn()} />
        <LocationProbe />
      </>,
      {
        initialEntries: ["/market?tab=plugins&view=official&category=harness"],
      },
    );

    expect(
      screen.getByRole("article", { name: "Codex Harness" }),
    ).toBeVisible();
    expect(screen.queryByRole("article", { name: "Creator" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "pluginManager.kindHarness" }),
    ).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(
      screen.getByRole("button", { name: "pluginManager.marketAll" }),
    );

    expect(screen.getAllByRole("article")).toHaveLength(2);
    expect(screen.getByTestId("search-params").textContent).toBe(
      "?tab=plugins&view=official",
    );

    fireEvent.click(
      screen.getByRole("button", { name: "pluginManager.kindTool" }),
    );

    expect(screen.queryByRole("article", { name: "Codex Harness" })).toBeNull();
    expect(screen.getByTestId("search-params").textContent).toBe(
      "?tab=plugins&view=official&category=tool",
    );
  });

  it("keeps a linked category selected when it has no published entries", () => {
    hoisted.plugins.push(makeEntry("1.0.0"));
    render(<OfficialPluginList onInstalled={vi.fn()} />, {
      initialEntries: ["/market?tab=plugins&view=official&category=harness"],
    });
    expect(
      screen.getByRole("button", {
        name: "pluginManager.kindHarness",
        pressed: true,
      }),
    ).toBeVisible();
    expect(screen.getByText("harnessSettings.catalogEmpty")).toBeVisible();
    expect(screen.queryByRole("article")).toBeNull();
    fireEvent.change(
      screen.getByPlaceholderText("pluginManager.filterByName"),
      {
        target: { value: "Codex" },
      },
    );
    expect(screen.getByText("harnessSettings.catalogEmpty")).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", { name: "pluginManager.marketAll" }),
    );
    expect(screen.getByText("pluginManager.noMatchingPlugins")).toBeVisible();
  });

  it("filters Harness plugins by the linked plugin ID and keeps search editable", () => {
    hoisted.plugins.push(
      makeEntry("1.0.0", {
        id: "codex-1.0.0",
        plugin_id: "qwenpaw-harness-codex",
        name: "Codex",
      }),
      makeEntry("1.0.0", {
        id: "qoder-1.0.0",
        plugin_id: "qwenpaw-harness-qoder",
        name: "Qoder",
      }),
    );
    render(
      <OfficialPluginList
        onInstalled={vi.fn()}
        initialSearch="qwenpaw-harness-codex"
      />,
    );
    const search = screen.getByPlaceholderText("pluginManager.filterByName");
    expect(search).toHaveValue("qwenpaw-harness-codex");
    expect(screen.getByRole("article", { name: "Codex" })).toBeVisible();
    expect(screen.queryByRole("article", { name: "Qoder" })).toBeNull();

    fireEvent.change(search, { target: { value: "qOdEr" } });
    expect(screen.getByRole("article", { name: "Qoder" })).toBeVisible();
    expect(screen.queryByRole("article", { name: "Codex" })).toBeNull();
    fireEvent.change(search, { target: { value: "" } });
    expect(screen.getAllByRole("article")).toHaveLength(2);
  });

  it.each(["card", "list"])(
    "updates and uninstalls the actual installed channel in %s view",
    (view) => {
      const installed: PluginInfo = {
        id: "matrix",
        name: "Matrix",
        version: "0.1.0",
        description: "Installed locally",
        enabled: false,
        loaded: false,
        plugin_type: "channel",
      };
      const latest = makeEntry("0.1.1", {
        id: "matrix-0.1.1",
        plugin_id: "matrix",
        name: "Matrix",
        kind: "channel",
        installed: true,
        installed_version: "0.1.0",
        upgrade_available: true,
      });
      hoisted.plugins.push(
        latest,
        makeEntry("1.0.0", {
          installed: true,
          installed_version: "1.0.0",
        }),
      );
      const onUninstall = vi.fn();
      const props = {
        onInstalled: vi.fn(),
        installedPlugins: [
          installed,
          { ...installed, id: "creator", plugin_type: "tool" as const },
        ],
        onUninstall,
      };
      const { rerender } = render(<OfficialPluginList {...props} />);
      if (view === "list")
        fireEvent.click(screen.getByLabelText("skills.listView"));

      fireEvent.click(
        screen.getByRole("button", { name: /pluginManager.update/ }),
      );
      expect(hoisted.handleInstall).toHaveBeenCalledWith(latest);
      const uninstall = screen.getByRole("button", {
        name: /pluginManager.uninstall/,
      });
      fireEvent.click(uninstall);
      expect(onUninstall).toHaveBeenCalledWith(installed);

      rerender(<OfficialPluginList {...props} uninstallingId="matrix" />);
      expect(uninstall).toBeDisabled();
      expect(
        screen.getByRole("button", { name: /pluginManager.update/ }),
      ).toBeDisabled();

      rerender(<OfficialPluginList {...props} installedPlugins={[]} />);
      expect(
        screen.queryByRole("button", { name: /pluginManager.uninstall/ }),
      ).toBeNull();
    },
  );

  it("renders one card per plugin and defaults to its newest version", () => {
    hoisted.plugins.push(
      makeEntry("1.0.1"),
      makeEntry("1.1.1"),
      makeEntry("1.0.3"),
    );

    render(<OfficialPluginList onInstalled={vi.fn()} />);

    expect(screen.getAllByRole("article")).toHaveLength(1);
    expect(
      within(screen.getByRole("article", { name: "Creator" })).getByText(
        "v1.1.1",
      ),
    ).toBeInTheDocument();
  });

  it("shows the version selector for an uninstalled single version", () => {
    hoisted.plugins.push(makeEntry("1.0.0"));

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });

    expect(within(article).getByRole("combobox")).toBeInTheDocument();
    expect(within(article).getByText("v1.0.0")).toBeInTheDocument();
    expect(
      within(article).getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    ).toBeInTheDocument();
  });

  it("installs the version selected from the shared plugin card", () => {
    const oldVersion = makeEntry("1.0.1");
    hoisted.plugins.push(oldVersion, makeEntry("1.1.1"));

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });
    selectVersion(article, "1.0.1");
    fireEvent.click(
      within(article).getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    );

    expect(hoisted.handleInstall).toHaveBeenCalledWith(oldVersion);
  });

  it("keeps the selected version when switching to list view", () => {
    const oldVersion = makeEntry("1.0.1");
    hoisted.plugins.push(oldVersion, makeEntry("1.1.1"));

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    selectVersion(screen.getByRole("article", { name: "Creator" }), "1.0.1");
    fireEvent.click(screen.getByLabelText("skills.listView"));
    fireEvent.click(
      screen.getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    );

    expect(screen.queryByRole("article")).not.toBeInTheDocument();
    expect(hoisted.handleInstall).toHaveBeenCalledWith(oldVersion);
  });

  it("only shows update when the installed version is outdated", () => {
    const oldVersion = makeEntry("1.0.0", {
      installed: true,
      installed_version: "1.1.0",
    });
    const latestVersion = makeEntry("1.2.0", {
      installed: true,
      installed_version: "1.1.0",
    });
    hoisted.plugins.push(
      oldVersion,
      latestVersion,
      makeEntry("1.1.0", {
        installed: true,
        installed_version: "1.1.0",
      }),
    );
    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });

    expect(within(article).queryByRole("combobox")).not.toBeInTheDocument();
    fireEvent.click(
      within(article).getByRole("button", {
        name: /pluginManager.update/,
      }),
    );

    expect(hoisted.handleInstall).toHaveBeenCalledWith(latestVersion);
  });

  it("only shows the selector when the latest version is installed", () => {
    const oldVersion = makeEntry("1.1.0", {
      installed: true,
      installed_version: "1.2.0",
    });
    hoisted.plugins.push(
      makeEntry("1.2.0", {
        installed: true,
        installed_version: "1.2.0",
      }),
      oldVersion,
    );

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });

    expect(within(article).getByRole("combobox")).toBeInTheDocument();
    expect(within(article).queryByRole("button")).not.toBeInTheDocument();
    fireEvent.mouseDown(within(article).getByRole("combobox"));
    expect(
      document.querySelector(".ant-select-item-option-selected .lucide-check"),
    ).not.toBeNull();
    fireEvent.click(screen.getByText("v1.1.0"));
    expect(
      within(article).getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    ).toBeInTheDocument();
    fireEvent.click(
      within(article).getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    );
    expect(hoisted.handleInstall).toHaveBeenCalledWith(oldVersion);
  });

  it("shows the selector when the only catalog version is installed", () => {
    hoisted.plugins.push(
      makeEntry("1.0.0", {
        installed: true,
        installed_version: "1.0.0",
      }),
    );

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });

    expect(within(article).getByRole("combobox")).toBeInTheDocument();
    expect(within(article).queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows a catalog-external installed version as the current selection", () => {
    hoisted.plugins.push(
      makeEntry("1.0.0", {
        installed: true,
        installed_version: "1.1.0",
      }),
    );

    render(<OfficialPluginList onInstalled={vi.fn()} />);
    const article = screen.getByRole("article", { name: "Creator" });
    expect(within(article).queryByRole("button")).not.toBeInTheDocument();
    expect(within(article).getByTitle("v1.1.0")).toBeInTheDocument();
    selectVersion(article, "1.0.0");
    expect(
      within(article).getByRole("button", {
        name: /pluginManager.catalogInstall/,
      }),
    ).toBeEnabled();
  });
});
