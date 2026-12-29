/**
 * Models settings page — provider directory covering tab switching, search
 * filtering, cloud/local grouping, provider-group variant selection,
 * URL-param driven modal auto-open, refresh and the add-provider / default
 * LLM modals.
 *
 * The heavy child cards and modals are stubbed so the page's own data-flow
 * logic (grouping, filtering, state transitions) is what gets exercised.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";

import { renderWithProviders } from "@/test/common_setup";
import type { ProviderInfo } from "../../../api/types/provider";

const providersMock = vi.hoisted(() => ({
  providers: [] as ProviderInfo[],
  activeModels: null as unknown,
  loading: false,
  error: null as string | null,
  fetchAll: vi.fn(),
}));

vi.mock("./useProviders", () => ({
  useProviders: () => providersMock,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { changeLanguage: vi.fn(), language: "en" },
  }),
}));

// Stub the heavy children; expose data-testids for assertions.
vi.mock("./components", () => {
  return {
    LoadingState: ({
      message,
      error,
      onRetry,
    }: {
      message: string;
      error?: boolean;
      onRetry?: () => void;
    }) =>
      React.createElement(
        "div",
        { "data-testid": "loading-state" },
        String(message),
        error
          ? React.createElement(
              "button",
              { type: "button", onClick: () => onRetry?.() },
              "retry",
            )
          : null,
      ),
    ProviderCard: ({ provider }: Record<string, unknown>) =>
      React.createElement(
        "div",
        { "data-testid": `provider-card:${(provider as ProviderInfo).id}` },
        (provider as ProviderInfo).name,
      ),
    ProviderGroupCard: ({ group }: Record<string, unknown>) =>
      React.createElement(
        "div",
        {
          "data-testid": `group-card:${
            (group as { groupKey: string }).groupKey
          }`,
        },
        (group as { groupName: string }).groupName,
      ),
    CustomProviderModal: ({ open }: Record<string, unknown>) =>
      open
        ? React.createElement("div", { "data-testid": "custom-provider-modal" })
        : null,
    ModelsSection: () =>
      React.createElement("div", { "data-testid": "models-section" }),
    ProviderConfigModal: ({ provider }: Record<string, unknown>) =>
      React.createElement(
        "div",
        {
          "data-testid": `config-modal:${(provider as ProviderInfo).id}`,
        },
        `config:${(provider as ProviderInfo).name}`,
      ),
    ModelManageModal: ({ provider }: Record<string, unknown>) =>
      React.createElement(
        "div",
        {
          "data-testid": `manage-modal:${(provider as ProviderInfo).id}`,
        },
        `manage:${(provider as ProviderInfo).name}`,
      ),
  };
});

vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const antd = await import("antd");
  const original = (await importOriginal()) as Record<string, unknown>;
  return {
    ...original,
    Input: antd.Input,
    Button: antd.Button,
  };
});

vi.mock("./components/ProviderIconComponent", () => ({
  ProviderIcon: ({ providerId }: Record<string, unknown>) =>
    React.createElement("span", {
      "data-testid": `icon:${providerId}`,
    }),
}));

import ModelsPage from "./index";
import styles from "./index.module.less";

function makeProvider(overrides: Partial<ProviderInfo> = {}): ProviderInfo {
  return {
    id: "prov-1",
    name: "Provider One",
    models: [],
    extra_models: [],
    is_custom: false,
    is_local: false,
    require_api_key: true,
    api_key: "",
    base_url: "",
    generate_kwargs: {},
    chat_model: "OpenAIChatModel",
    ...overrides,
  } as ProviderInfo;
}

function setProviders(list: ProviderInfo[], active: unknown = null) {
  providersMock.providers = list;
  providersMock.activeModels = active;
  providersMock.loading = false;
  providersMock.error = null;
}

describe("ModelsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    setProviders([]);
  });

  it("keeps the unified header for the home entry", () => {
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    const header = screen
      .getAllByText("nav.models")
      .find((item) => item.closest("[data-page-header]"))!
      .closest("[data-page-header]");
    expect(header?.parentElement).not.toHaveClass(styles.settingsEntry);
    expect(screen.queryByText("nav.settings")).not.toBeInTheDocument();
  });

  it("keeps only the page title and the settings header style", () => {
    renderWithProviders(<ModelsPage />, {
      initialEntries: ["/settings/models"],
    });

    const header = screen
      .getAllByText("nav.models")
      .find((item) => item.closest("[data-page-header]"))!
      .closest("[data-page-header]");
    expect(header?.parentElement).toHaveClass(styles.settingsEntry);
    expect(screen.queryByText("nav.settings")).not.toBeInTheDocument();
    expect(screen.queryByText("models.scope.agent")).not.toBeInTheDocument();
  });

  it("shows the loading state while fetching", () => {
    providersMock.loading = true;
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(screen.getByTestId("loading-state")).toBeInTheDocument();
  });

  it("shows the error state with a retry action", () => {
    providersMock.error = "fetch broke";
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(screen.getByText("fetch broke")).toBeInTheDocument();
    fireEvent.click(screen.getByText("retry"));
    expect(providersMock.fetchAll).toHaveBeenCalled();
  });

  it("renders cloud providers into configured and available sections", () => {
    setProviders([
      makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" }),
      makeProvider({ id: "anthropic", name: "Anthropic", api_key: "" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    expect(screen.getByTestId("provider-card:openai")).toBeInTheDocument();
    // Anthropic (not configured) lives in the available grid
    expect(screen.getByTestId("icon:anthropic")).toBeInTheDocument();
  });

  it("shows guidance without a redundant go-configure button", () => {
    setProviders([
      makeProvider({ id: "only-avail", name: "Only Avail", api_key: "" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(screen.getByText("models.noConfigured")).toBeInTheDocument();
    expect(screen.queryByText("models.goConfigureBtn")).not.toBeInTheDocument();
  });

  it("switches between cloud and local tabs", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" }),
      makeProvider({
        id: "loc",
        name: "Local Thing",
        is_local: true,
        require_api_key: false,
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    // Default tab is cloud
    expect(screen.getByTestId("provider-card:openai")).toBeInTheDocument();

    const localTab = screen.getByRole("tab", {
      name: /models\.localCustomGroup/,
    });
    expect(localTab).toHaveAttribute("aria-selected", "false");
    await user.click(localTab);
    expect(screen.getByTestId("provider-card:loc")).toBeInTheDocument();
    expect(localTab).toHaveAttribute("aria-selected", "true");
    expect(localStorage.getItem("models_tab")).toBe("local");
  });

  it("moves provider tab focus without activating until Enter or Space", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({ id: "atlas", require_api_key: false }),
      makeProvider({ id: "device", is_local: true, require_api_key: false }),
    ]);
    renderWithProviders(<ModelsPage />, {
      initialEntries: ["/settings/models"],
    });
    const [cloud, local] = screen.getAllByRole("tab");
    await user.click(cloud);
    await user.keyboard("{ArrowRight}");
    expect(local).toHaveFocus();
    expect(cloud).toHaveAttribute("aria-selected", "true");
    expect(localStorage.getItem("models_tab")).toBe("cloud");
    await user.keyboard("{Enter}");
    expect(local).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("provider-card:device")).toBeInTheDocument();
    await user.keyboard("{ArrowLeft} ");
    expect(cloud).toHaveFocus();
    expect(cloud).toHaveAttribute("aria-selected", "true");
    await user.tab();
    const search = screen.getByPlaceholderText("models.searchPlaceholder");
    expect(search).toHaveFocus();
    await user.keyboard("abc{ArrowLeft}");
    expect(search).toHaveFocus();
    expect(search).toHaveValue("abc");
    expect(cloud).toHaveAttribute("aria-selected", "true");
  });

  it("restores the last-used tab from localStorage", () => {
    localStorage.setItem("models_tab", "local");
    setProviders([
      makeProvider({
        id: "loc",
        name: "Local Thing",
        is_local: true,
        require_api_key: false,
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(screen.getByTestId("provider-card:loc")).toBeInTheDocument();
  });

  it("filters providers by the search query", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" }),
      makeProvider({ id: "anthropic", name: "Anthropic", api_key: "sk-y" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    const search = screen.getByPlaceholderText("models.searchPlaceholder");
    await user.click(search);
    await user.type(search, "openai");

    await waitFor(() =>
      expect(screen.getByTestId("provider-card:openai")).toBeInTheDocument(),
    );
    expect(
      screen.queryByTestId("provider-card:anthropic"),
    ).not.toBeInTheDocument();
  });

  it("shows a search-specific empty state instead of setup guidance", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    const search = screen.getByPlaceholderText("models.searchPlaceholder");
    await user.click(search);
    await user.type(search, "missing");

    await waitFor(() =>
      expect(screen.getByText(/^models\.noSearchResults/)).toBeInTheDocument(),
    );
    expect(screen.queryByText("models.noConfigured")).not.toBeInTheDocument();
  });

  it("refreshes providers on return without a permanent refresh action", () => {
    setProviders([
      makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    expect(
      screen.queryByRole("button", { name: "common.refresh" }),
    ).not.toBeInTheDocument();
    fireEvent.focus(window);
    expect(providersMock.fetchAll).toHaveBeenCalled();
  });

  it("opens the add-provider modal", async () => {
    const user = userEvent.setup();
    setProviders([]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    await user.click(screen.getByText("models.addProvider"));
    expect(screen.getByTestId("custom-provider-modal")).toBeInTheDocument();
  });

  it("opens the provider config modal from an available item", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({ id: "only-avail", name: "Only Avail", api_key: "" }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    await user.click(screen.getByTestId("icon:only-avail"));
    await waitFor(() =>
      expect(screen.getByTestId("config-modal:only-avail")).toBeInTheDocument(),
    );
  });

  it("opens the variant selector for multi-provider groups", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({
        id: "azure-a",
        name: "Azure A",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "",
      }),
      makeProvider({
        id: "azure-b",
        name: "Azure B",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "",
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    await user.click(screen.getByTestId("icon:azure-a"));
    expect(
      await screen.findByRole("button", { name: "Azure A" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Azure B" })).toBeInTheDocument();
  });

  it("tears down the variant selector and supports reopening it", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({
        id: "azure-a",
        name: "Azure A",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "",
      }),
      makeProvider({
        id: "azure-b",
        name: "Azure B",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "",
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    const trigger = screen.getByTestId("icon:azure-a").closest("button");
    expect(trigger).not.toBeNull();

    await user.click(trigger!);
    await screen.findByRole("group", { name: /models.selectVariant/ });
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    await user.click(trigger!);
    await waitFor(() =>
      expect(screen.queryByText("Azure B")).not.toBeInTheDocument(),
    );
    await user.click(trigger!);
    await user.click(await screen.findByRole("button", { name: "Azure B" }));
    await waitFor(() =>
      expect(screen.getByTestId("config-modal:azure-b")).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(screen.queryByText("Azure B")).not.toBeInTheDocument(),
    );
  });

  it("auto-opens the config modal from the provider URL param", async () => {
    setProviders([makeProvider({ id: "openai", name: "OpenAI", api_key: "" })]);
    renderWithProviders(<ModelsPage />, {
      initialEntries: ["/models?provider=openai"],
    });

    await waitFor(() =>
      expect(screen.getByTestId("config-modal:openai")).toBeInTheDocument(),
    );
  });

  it("auto-opens the manage modal when manageModels=true", async () => {
    setProviders([makeProvider({ id: "openai", name: "OpenAI", api_key: "" })]);
    renderWithProviders(<ModelsPage />, {
      initialEntries: ["/models?provider=openai&manageModels=true"],
    });

    await waitFor(() =>
      expect(screen.getByTestId("manage-modal:openai")).toBeInTheDocument(),
    );
  });

  it("renders the chat and decision model defaults", () => {
    setProviders(
      [makeProvider({ id: "openai", name: "OpenAI", api_key: "sk-x" })],
      {
        active_llm: { provider_id: "openai", model: "gpt-x" },
        default_models: {
          chat: { provider_id: "openai", model: "gpt-x" },
          decision: null,
        },
      },
    );
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(
      screen.getByRole("button", { name: "models.defaultChatModel" }),
    ).toHaveTextContent("gpt-x");
    expect(
      screen
        .getByRole("button", { name: "models.defaultChatModel" })
        .closest("section"),
    ).toHaveTextContent("OpenAI");
    expect(
      screen.getByRole("button", { name: "models.defaultDecisionModel" }),
    ).toHaveTextContent("models.notSet");
  });

  it("groups configured cloud providers by provider_group", () => {
    setProviders([
      makeProvider({
        id: "azure-a",
        name: "Azure A",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "sk-x",
      }),
      makeProvider({
        id: "azure-b",
        name: "Azure B",
        provider_group: "azure",
        provider_group_name: "Azure",
        api_key: "",
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });

    // The whole group is pulled into configured because one variant is
    expect(screen.getByTestId("group-card:azure")).toBeInTheDocument();
  });

  it("counts saved connections independently of activation and keeps pending custom rows reachable", async () => {
    const user = userEvent.setup();
    setProviders([
      makeProvider({
        id: "pending",
        name: "Missing",
        is_custom: true,
        base_url: "",
        api_key: "",
        require_api_key: true,
      }),
      makeProvider({
        id: "off",
        name: "Disabled",
        is_custom: true,
        base_url: "https://example.invalid",
        enabled: false,
      }),
      makeProvider({ id: "qwenpaw-local", name: "Embedded", is_local: true }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    await user.click(
      screen.getByRole("tab", { name: /models.localCustomGroup/ }),
    );
    expect(screen.getByTestId("provider-card:pending")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /models.configuredGroup/ }),
    ).toHaveTextContent(
      "models.configuredGroup 2 · models.cardStatus.unconfigured 1",
    );
  });

  it("keeps an opted-in OpenCode connection reachable without counting it as configured", () => {
    setProviders([
      makeProvider({
        id: "opencode",
        name: "OpenCode",
        enabled: true,
        api_key: "",
        require_api_key: true,
      }),
      makeProvider({
        id: "configured",
        name: "Example",
        api_key: "masked",
        enabled: false,
        require_api_key: true,
      }),
    ]);
    renderWithProviders(<ModelsPage />, { initialEntries: ["/models"] });
    expect(screen.getByTestId("provider-card:opencode")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /models.configuredGroup/ }),
    ).toHaveTextContent(
      "models.configuredGroup 1 · models.cardStatus.unconfigured 1",
    );
  });
});
