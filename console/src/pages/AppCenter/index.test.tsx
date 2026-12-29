vi.mock("../../plugins/pawapp-sdk/browserSession", () => ({
  prepareBrowserSession: vi.fn().mockResolvedValue(null),
}));
// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { Modal } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation } from "react-router-dom";

import { renderWithProviders } from "@/test/common_setup";
import AppCenterPage from "./index";

const hoisted = vi.hoisted(() => ({
  listApps: vi.fn(),
  lookup: vi.fn(),
  uninstall: vi.fn(),
  fetchMarketPlugins: vi.fn(),
  installPlugin: vi.fn(),
  loadPawApp: vi.fn(),
  reloadPawApp: vi.fn(),
  routeSnapshot: vi.fn(),
  removePluginAppState: vi.fn(),
  publishPost: vi.fn(),
  openExternal: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  // Required by src/i18n.ts, pulled in through ChunkErrorBoundary.
  initReactI18next: { type: "3rdParty", init: vi.fn() },
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));

vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ current }: { current: string }) => <div>{current}</div>,
}));

vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { loading: vi.fn(), success: vi.fn(), error: vi.fn() },
  }),
}));

vi.mock("@/api/modules/pawapp", () => ({
  pawappApi: {
    list: hoisted.listApps,
    uninstall: hoisted.uninstall,
  },
}));

vi.mock("@/api/modules/communityReport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/modules/communityReport")>()),
  lookupInstalledPluginLinks: hoisted.lookup,
}));

vi.mock("@/api/modules/community", () => ({
  communityConnectionApi: {
    status: () =>
      Promise.resolve({
        status: "connected",
        account: { id: "test-user", display_name: "Tester" },
      }),
  },
}));

vi.mock("@/api/request", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/request")>();
  return {
    ...actual,
    request: (path: string, options?: Parameters<typeof actual.request>[1]) =>
      path === "/community/posts"
        ? hoisted.publishPost(path, options)
        : actual.request(path, options),
  };
});

vi.mock("@/utils/openExternalLink", () => ({
  isDesktopTauriRuntime: () => true,
  openExternalLink: hoisted.openExternal,
}));

vi.mock("@/plugins/registry/hooks", () => ({
  useRoutes: () => hoisted.routeSnapshot(),
}));

vi.mock("@/plugins/usePluginLoader", () => ({
  checkPawAppFrontend: vi.fn().mockResolvedValue(undefined),
  loadPawApp: hoisted.loadPawApp,
  reloadPawApp: hoisted.reloadPawApp,
}));

vi.mock("@/os/osCleanup", () => ({
  removePluginAppState: hoisted.removePluginAppState,
}));

vi.mock("@/api/modules/pluginMarket", async () => {
  const actual = await vi.importActual<
    typeof import("@/api/modules/pluginMarket")
  >("@/api/modules/pluginMarket");
  return {
    ...actual,
    fetchMarketPlugins: hoisted.fetchMarketPlugins,
  };
});

vi.mock("@/api/modules/plugin", () => ({
  installPlugin: hoisted.installPlugin,
}));

function LocationProbe() {
  const location = useLocation();
  return (
    <div data-testid="location">{location.pathname + location.search}</div>
  );
}

function makeApp(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    name: id,
    version: "1.0.0",
    description: `${id} description`,
    author: "dev",
    category: "tools",
    icon: "",
    status: "active",
    home_page: null,
    entry_page: `/apps/${id}`,
    launch_scope: "page",
    dir: `/tmp/${id}`,
    settings: [],
    permissions: {},
    backends: {},
    ...overrides,
  };
}

function makeMarketApp(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    display_name: id,
    developer: "dev",
    owner: "dev",
    version: "1.0.0",
    logo_url: null,
    downloads: 1,
    view_count: 1,
    details_url: null,
    locales: { en: { description: id, category: "app" } },
    is_featured: false,
    ...overrides,
  };
}

function renderPage(initialEntries: string[] = ["/market"]) {
  return renderWithProviders(
    <>
      <AppCenterPage />
      <LocationProbe />
    </>,
    { initialEntries },
  );
}

describe("AppCenterPage", () => {
  beforeEach(() => {
    hoisted.listApps.mockReset();
    hoisted.lookup.mockReset().mockResolvedValue({ resources: [] });
    hoisted.uninstall.mockReset();
    hoisted.fetchMarketPlugins.mockReset();
    hoisted.installPlugin.mockReset();
    hoisted.loadPawApp.mockReset();
    hoisted.reloadPawApp.mockReset();
    hoisted.routeSnapshot.mockReset();
    hoisted.removePluginAppState.mockReset();
    hoisted.publishPost.mockReset();
    hoisted.openExternal.mockReset();
    hoisted.routeSnapshot.mockReturnValue([]);
    hoisted.loadPawApp.mockResolvedValue(undefined);
    hoisted.reloadPawApp.mockResolvedValue(undefined);
    hoisted.listApps.mockResolvedValue({
      apps: [makeApp("alpha-app"), makeApp("beta-app", { category: "games" })],
      total: 2,
    });
    hoisted.fetchMarketPlugins.mockResolvedValue({ plugins: [], total: 0 });
    window.history.replaceState({}, "", "/market");
  });

  it("renders installed apps by default without mounting external views", async () => {
    renderPage();

    expect(await screen.findByText("alpha-app")).toBeInTheDocument();
    expect(screen.getByText("beta-app")).toBeInTheDocument();

    // The market view must not load on the default tab.
    expect(
      screen.queryByLabelText("appCenter.searchMarket"),
    ).not.toBeInTheDocument();
    expect(hoisted.fetchMarketPlugins).not.toHaveBeenCalled();
  });

  it("shares one retry and restores feedback after partial lookup failure", async () => {
    const resource = (id: string) => ({
      local_id: id,
      origin: {
        provider: "agentscope-platform",
        resource_id: `@studio/${id}`,
        resource_type: "app",
      },
    });
    hoisted.lookup
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({
        resources: [resource("alpha-app")],
        lookup_failed_ids: ["beta-app"],
      })
      .mockResolvedValueOnce({
        resources: [resource("alpha-app"), resource("beta-app")],
      });
    // Settle the list and lookup promises before querying or reusing the retry button.
    await act(async () => {
      renderPage();
    });
    const retry = await screen.findByRole("button", {
      name: "communityFeedback.retryLookup",
    });
    expect(hoisted.lookup).toHaveBeenCalledTimes(1);
    await act(async () => {
      fireEvent.click(retry);
    });
    await screen.findByLabelText("communityFeedback.forResource");
    expect(hoisted.lookup).toHaveBeenLastCalledWith(true);
    await act(async () => {
      fireEvent.click(retry);
    });
    await waitFor(() =>
      expect(
        screen.getAllByLabelText("communityFeedback.forResource"),
      ).toHaveLength(2),
    );
    expect(retry).not.toBeInTheDocument();
    expect(hoisted.lookup).toHaveBeenCalledTimes(3);
    expect(hoisted.loadPawApp).not.toHaveBeenCalled();
  });

  it("preserves installed app provenance from the API through the local post composer", async () => {
    const origin = {
      provider: "agentscope-platform",
      resource_id: "@zhijianma/agent-kanban",
      resource_type: "app",
      installed_version: "0.1.1",
      source_url:
        "https://platform.agentscope.io/plugins/@zhijianma/agent-kanban",
    };
    hoisted.listApps.mockResolvedValue({
      apps: [
        makeApp("agent-kanban", { installation_origin: origin }),
        makeApp("local-app", { installation_origin: null }),
      ],
      total: 2,
    });
    hoisted.publishPost.mockResolvedValue({ id: "test-post" });
    renderPage();

    const feedback = await screen.findByRole("button", {
      name: "communityFeedback.forResource",
    });
    expect(
      screen.getAllByLabelText("communityFeedback.forResource"),
    ).toHaveLength(1);
    expect(screen.getByText("local-app")).toBeInTheDocument();
    fireEvent.click(feedback);

    fireEvent.change(
      await screen.findByLabelText("communityCompose.postTitle"),
      {
        target: { value: "Kanban suggestion" },
      },
    );
    fireEvent.change(screen.getByLabelText("communityCompose.body"), {
      target: { value: "Add a board filter" },
    });
    expect(hoisted.publishPost).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(
      screen.getByRole("button", { name: "communityCompose.publish" }),
    );
    await waitFor(() => expect(hoisted.publishPost).toHaveBeenCalledTimes(1));
    const [path, options] = hoisted.publishPost.mock.calls[0];
    expect(path).toBe("/community/posts");
    expect(JSON.parse(options.body)).toMatchObject({
      origins: [origin],
      account_id: "test-user",
    });
    expect(hoisted.openExternal).not.toHaveBeenCalled();
    expect(hoisted.loadPawApp).not.toHaveBeenCalled();
    expect(screen.getByTestId("location")).toHaveTextContent("/market");
  });

  it("shows the official view when visiting it directly", async () => {
    renderPage(["/market?view=official"]);

    expect(
      await screen.findByLabelText("appCenter.searchOfficial"),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(hoisted.fetchMarketPlugins).toHaveBeenCalledTimes(1),
    );
    expect(hoisted.fetchMarketPlugins.mock.calls[0][0]).toEqual(
      expect.objectContaining({ is_featured: true, page_number: 1 }),
    );
  });

  it("falls back to installed apps for unknown view values", async () => {
    renderPage(["/market?view=bogus"]);

    expect(await screen.findByText("alpha-app")).toBeInTheDocument();
    expect(hoisted.fetchMarketPlugins).not.toHaveBeenCalled();
  });

  it("enters the market view via ?view=market and mounts the market lazily", async () => {
    renderPage();
    await screen.findByText("alpha-app");

    fireEvent.click(screen.getByRole("tab", { name: /appCenter.appMarket/ }));

    expect(screen.getByTestId("location")).toHaveTextContent(
      "/market?view=market",
    );
    expect(
      await screen.findByLabelText("appCenter.searchMarket"),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(hoisted.fetchMarketPlugins).toHaveBeenCalledTimes(1),
    );
    expect(screen.queryByText("alpha-app")).not.toBeInTheDocument();
  });

  it("shows the market when visiting /market?view=market directly", async () => {
    renderPage(["/market?view=market"]);

    expect(
      await screen.findByLabelText("appCenter.searchMarket"),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(hoisted.fetchMarketPlugins).toHaveBeenCalledTimes(1),
    );
  });

  it("marks an installed app as installed in the market", async () => {
    hoisted.fetchMarketPlugins.mockResolvedValue({
      plugins: [makeMarketApp("alpha-app")],
      total: 1,
    });
    renderPage(["/market?view=market"]);

    expect(
      await screen.findByRole("button", {
        name: "appCenter.installedStatus",
      }),
    ).toBeDisabled();
    expect(screen.queryByText("appCenter.install")).not.toBeInTheDocument();
  });

  it("loads a newly installed market app without reloading", async () => {
    hoisted.fetchMarketPlugins.mockResolvedValue({
      plugins: [makeMarketApp("new-app")],
      total: 1,
    });
    hoisted.installPlugin.mockResolvedValue({
      id: "new-app",
      name: "New App",
    });
    renderPage(["/market?view=market"]);

    fireEvent.click(await screen.findByText("appCenter.install"));

    await waitFor(() =>
      expect(hoisted.loadPawApp).toHaveBeenCalledWith("new-app"),
    );
  });

  it("does not reinstall an installed market app at the same version", async () => {
    hoisted.fetchMarketPlugins.mockResolvedValue({
      plugins: [makeMarketApp("alpha-app")],
      total: 1,
    });
    renderPage(["/market?view=market"]);
    await waitFor(() => expect(hoisted.listApps).toHaveBeenCalledTimes(1));

    const installedButton = await screen.findByRole("button", {
      name: "appCenter.installedStatus",
    });
    expect(installedButton).toBeDisabled();
    fireEvent.click(installedButton);
    expect(hoisted.installPlugin).not.toHaveBeenCalled();
    expect(hoisted.loadPawApp).not.toHaveBeenCalled();
  });

  it("offers an update for an installed market app with a newer version", async () => {
    hoisted.fetchMarketPlugins.mockResolvedValue({
      plugins: [makeMarketApp("alpha-app", { version: "2.0.0" })],
      total: 1,
    });
    hoisted.installPlugin.mockResolvedValue({
      id: "alpha-app",
      name: "Alpha App",
    });
    renderPage(["/market?view=market"]);
    await waitFor(() => expect(hoisted.listApps).toHaveBeenCalledTimes(1));

    const updateButton = await screen.findByRole("button", {
      name: "appCenter.update",
    });
    expect(updateButton).toBeEnabled();
    fireEvent.click(updateButton);
    await waitFor(() => expect(hoisted.installPlugin).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(hoisted.reloadPawApp).toHaveBeenCalledWith("alpha-app"),
    );
    expect(hoisted.listApps).toHaveBeenCalledTimes(2);
  });

  it("returns to installed apps and preserves unrelated query params", async () => {
    renderPage(["/market?foo=1"]);
    await screen.findByText("alpha-app");

    fireEvent.click(screen.getByRole("tab", { name: /appCenter.appMarket/ }));
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/market?foo=1&view=market",
    );

    fireEvent.click(screen.getByRole("tab", { name: /appCenter.myApps/ }));
    expect(screen.getByTestId("location")).toHaveTextContent(
      /\/market\?foo=1$/,
    );
    expect(await screen.findByText("alpha-app")).toBeInTheDocument();
  });

  it("offers official apps and the app market when no apps are installed", async () => {
    hoisted.listApps.mockResolvedValue({ apps: [], total: 0 });
    renderPage();

    const goToOfficial = await screen.findByRole("button", {
      name: /appCenter.browseOfficialApps/,
    });
    expect(
      screen.getByRole("button", { name: /appCenter.browseMarket/ }),
    ).toBeInTheDocument();

    fireEvent.click(goToOfficial);

    expect(screen.getByTestId("location")).toHaveTextContent(
      "/market?view=official",
    );
    expect(
      await screen.findByText("appCenter.officialAppsEmpty"),
    ).toBeInTheDocument();
  });

  it("filters installed apps by search and offers to clear filters", async () => {
    renderPage();
    await screen.findByText("alpha-app");

    const searchInput = screen.getByLabelText("appCenter.search");
    fireEvent.change(searchInput, { target: { value: "alpha" } });

    expect(screen.getByText("alpha-app")).toBeInTheDocument();
    expect(screen.queryByText("beta-app")).not.toBeInTheDocument();

    fireEvent.change(searchInput, { target: { value: "no-such-app" } });
    expect(screen.queryByText("alpha-app")).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: /appCenter.clearFilters/ }),
    );
    expect(screen.getByText("alpha-app")).toBeInTheDocument();
    expect(screen.getByText("beta-app")).toBeInTheDocument();
  });

  it("recovers from a load failure via the retry button", async () => {
    hoisted.listApps
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce({ apps: [makeApp("alpha-app")], total: 1 });
    renderPage();

    const retryBtn = await screen.findByRole("button", {
      name: /common.retry/,
    });
    fireEvent.click(retryBtn);

    expect(await screen.findByText("alpha-app")).toBeInTheDocument();
  });

  it("loads an installed app on demand on card click", async () => {
    const AppPage = () => <div>Loaded PawApp</div>;
    hoisted.loadPawApp.mockImplementationOnce(async () => {
      hoisted.routeSnapshot.mockReturnValue([
        {
          id: "alpha.page",
          path: "/apps/alpha-app",
          source: "alpha-app",
          Component: AppPage,
        },
      ]);
    });
    renderPage();
    await screen.findByText("alpha-app");

    fireEvent.click(screen.getByText("alpha-app"));

    await waitFor(() =>
      expect(hoisted.loadPawApp).toHaveBeenCalledWith(
        "alpha-app",
        "/apps/alpha-app",
      ),
    );
    expect(await screen.findByText("Loaded PawApp")).toBeInTheDocument();
  });

  it("returns to the previous non-OS history entry when closing an app", async () => {
    const AppPage = () => <div>Loaded PawApp</div>;
    hoisted.loadPawApp.mockImplementationOnce(async () => {
      hoisted.routeSnapshot.mockReturnValue([
        {
          id: "alpha.page",
          path: "/apps/alpha-app",
          source: "alpha-app",
          Component: AppPage,
        },
      ]);
    });
    window.history.replaceState({}, "", "/chat");
    window.history.pushState({}, "", "/market");
    renderPage();
    await screen.findByText("alpha-app");

    fireEvent.click(screen.getByText("alpha-app"));

    expect(await screen.findByText("Loaded PawApp")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/apps/alpha-app");
    expect(window.history.state).toEqual({ pawappInline: true });
    expect(screen.getByTitle("appCenter.moreOptions")).toHaveFocus();
    const consumed = new KeyboardEvent("keydown", {
      key: "Escape",
      cancelable: true,
    });
    consumed.preventDefault();
    fireEvent(window, consumed);
    expect(screen.getByText("Loaded PawApp")).toBeInTheDocument();

    fireEvent.click(screen.getByTitle("appCenter.backToListHint"));

    await waitFor(() => expect(window.location.pathname).toBe("/market"));
    expect(await screen.findByText("alpha-app")).toBeInTheDocument();
    expect(window.history.state).toEqual({});
    expect(screen.getByRole("button", { name: "alpha-app" })).toHaveFocus();

    window.history.back();
    await waitFor(() => expect(window.location.pathname).toBe("/chat"));
    expect(screen.queryByText("Loaded PawApp")).not.toBeInTheDocument();
  });

  it("cleans the loaded PawApp runtime after uninstall", async () => {
    hoisted.uninstall.mockResolvedValue(undefined);
    hoisted.listApps
      .mockResolvedValueOnce({ apps: [makeApp("alpha-app")], total: 1 })
      .mockResolvedValueOnce({ apps: [], total: 0 });
    vi.spyOn(Modal, "confirm").mockImplementation((options) => {
      void options.onOk?.();
      return { destroy: vi.fn(), update: vi.fn() };
    });
    renderPage();
    await screen.findByText("alpha-app");

    fireEvent.click(
      screen.getByRole("button", { name: "appCenter.moreActions" }),
    );
    fireEvent.click(
      await screen.findByRole("menuitem", { name: /appCenter.uninstall/ }),
    );

    await waitFor(() =>
      expect(hoisted.uninstall).toHaveBeenCalledWith("alpha-app"),
    );
    expect(hoisted.removePluginAppState).toHaveBeenCalledWith("alpha-app");
  });

  it("restores an OS PawApp when navigating back and forward", async () => {
    hoisted.routeSnapshot.mockReturnValue([
      {
        id: "alpha.page",
        path: "/apps/alpha-app",
        source: "alpha-app",
        Component: () => <div>Loaded PawApp</div>,
      },
    ]);
    window.history.replaceState({ osApp: "core.app-center" }, "", "/os");
    renderPage();
    await screen.findByText("alpha-app");

    fireEvent.click(screen.getByText("alpha-app"));

    await waitFor(() =>
      expect(window.history.state).toEqual({
        osApp: "core.app-center",
        osPawAppId: "alpha-app",
      }),
    );
    expect(window.location.pathname).toBe("/os");
    expect(await screen.findByText("Loaded PawApp")).toBeInTheDocument();

    window.history.back();
    await waitFor(() => {
      expect(screen.getByText("alpha-app")).toBeInTheDocument();
    });

    window.history.forward();
    expect(await screen.findByText("Loaded PawApp")).toBeInTheDocument();
  });
});
