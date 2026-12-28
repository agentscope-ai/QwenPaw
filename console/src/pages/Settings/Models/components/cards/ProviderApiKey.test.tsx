import { syncModels } from "../../syncModels";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { renderWithProviders } from "@/test/common_setup";
import type { ProviderInfo } from "@/api/types";
import { RemoteProviderCard } from "./RemoteProviderCard";
import { ProviderGroupCard } from "./ProviderGroupCard";

const { configureProviderMock, discover } = vi.hoisted(() => ({
  configureProviderMock: vi.fn(),
  discover: vi.fn(),
}));

vi.mock("@/api/modules/provider", () => ({
  providerApi: {
    configureProvider: configureProviderMock,
    discoverModels: discover,
  },
}));

vi.mock("react-i18next", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));

beforeEach(() => {
  discover.mockReset();
  configureProviderMock.mockReset();
  configureProviderMock.mockResolvedValue({});
});

it.each([false, true])(
  "keeps credentials in provider configuration only (group=%s)",
  async (grouped) => {
    const provider: ProviderInfo = {
      api_key_prefix: "",
      api_key: "",
      chat_model: "OpenAIChatModel",
      is_custom: false,
      is_local: false,
      support_model_discovery: true,
      support_connection_check: true,
      freeze_url: false,
      generate_kwargs: {},
      id: "kilo",
      name: "Kilo",
      models: [],
      extra_models: [],
      require_api_key: grouped,
      base_url: "https://example.test",
    };
    const onOpenConfig = vi.fn();
    const onSaved = vi.fn();
    const props = { onOpenConfig, onSaved, onOpenModels: vi.fn() };
    const card = (value: ProviderInfo) =>
      grouped ? (
        <ProviderGroupCard
          {...props}
          group={{ groupKey: "test", groupName: "Test", providers: [value] }}
        />
      ) : (
        <RemoteProviderCard {...props} provider={value} />
      );
    const view = renderWithProviders(card(provider));
    fireEvent.click(screen.getByRole("button", { name: /models.moreActions/ }));
    await screen.findByRole("menuitem", { name: /models.disableBtn/ });
    expect(
      screen.queryByRole("menuitem", { name: "common.refresh" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: "models.apiKey" }),
    ).not.toBeInTheDocument();
    const configured = { ...provider, api_key: "masked-test-value" };
    view.rerender(card(configured));
    expect(screen.queryByText(configured.api_key)).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "models.configureAction" }),
    );
    expect(onOpenConfig).toHaveBeenCalledWith(configured);
    view.rerender(card({ ...configured, enabled: false }));
    expect(
      screen.queryByRole("button", { name: /models.moreActions/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "models.configureAction" }),
    ).toBeEnabled();
    expect(configureProviderMock).not.toHaveBeenCalled();
  },
);

it("localizes known provider variant labels", () => {
  const provider: ProviderInfo = {
    api_key_prefix: "",
    api_key: "secret",
    chat_model: "OpenAIChatModel",
    is_custom: false,
    is_local: false,
    support_model_discovery: true,
    support_connection_check: true,
    freeze_url: false,
    generate_kwargs: {},
    id: "coding-cn",
    name: "Coding CN",
    provider_variant: "coding_plan_cn",
    models: [],
    extra_models: [],
    require_api_key: true,
    base_url: "https://example.test",
  };

  renderWithProviders(
    <ProviderGroupCard
      group={{
        groupKey: "coding",
        groupName: "Coding",
        providers: [provider],
      }}
      onOpenConfig={vi.fn()}
      onOpenModels={vi.fn()}
      onSaved={vi.fn()}
    />,
  );

  expect(
    screen.getByText("models.providerVariants.coding_plan_cn"),
  ).toBeInTheDocument();
});

it("routes configuration only to the selected variant", async () => {
  const openConfig = vi.fn();
  const baseProvider: ProviderInfo = {
    api_key_prefix: "",
    api_key: "",
    chat_model: "OpenAIChatModel",
    is_custom: false,
    is_local: false,
    support_model_discovery: true,
    support_connection_check: true,
    freeze_url: false,
    generate_kwargs: {},
    id: "first",
    name: "First",
    models: [],
    extra_models: [],
    require_api_key: true,
    base_url: "https://example.test",
  };

  renderWithProviders(
    <ProviderGroupCard
      group={{
        groupKey: "switchable",
        groupName: "Switchable",
        providers: [
          baseProvider,
          { ...baseProvider, id: "second", name: "Second" },
        ],
      }}
      onOpenConfig={openConfig}
      onOpenModels={vi.fn()}
      onSaved={vi.fn()}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: /models.selectVariant/ }));
  fireEvent.click(await screen.findByRole("menuitem", { name: /Second/ }));
  await waitFor(() =>
    expect(screen.getByRole("group", { name: "Second" })).toBeInTheDocument(),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "models.configureAction" }),
  );
  expect(openConfig).toHaveBeenCalledWith(
    expect.objectContaining({ id: "second" }),
  );
  expect(screen.queryByLabelText("models.apiKey")).not.toBeInTheDocument();
  expect(configureProviderMock).not.toHaveBeenCalled();
});

it("retries only a configured, discoverable, user-managed provider and keeps the prior models on failure", async () => {
  const provider: ProviderInfo = {
    api_key_prefix: "",
    api_key: "",
    chat_model: "OpenAIChatModel",
    is_custom: false,
    is_local: false,
    support_connection_check: true,
    freeze_url: false,
    generate_kwargs: {},
    base_url: "https://example.invalid",
    id: "kilo",
    name: "Kilo Code",
    enabled: true,
    require_api_key: false,
    models: [],
    extra_models: [],
    support_model_discovery: true,
    models_last_sync_error: "sync failed",
  };
  const onSaved = vi.fn();
  const card = (overrides: Partial<ProviderInfo>) => (
    <RemoteProviderCard
      provider={{ ...provider, ...overrides }}
      onOpenConfig={vi.fn()}
      onOpenModels={vi.fn()}
      onSaved={onSaved}
    />
  );
  const view = renderWithProviders(card({}));
  const getRetry = () => screen.queryByRole("button", { name: /common.retry/ });
  discover
    .mockResolvedValueOnce({ success: false })
    .mockResolvedValueOnce({ success: true, discovered_count: 1 });
  fireEvent.click(getRetry()!);
  fireEvent.click(getRetry()!);
  await waitFor(() =>
    expect(getRetry()).toHaveAttribute("aria-disabled", "false"),
  );
  expect(discover).toHaveBeenCalledTimes(1);
  expect(discover).toHaveBeenCalledWith("kilo", undefined, true);
  expect(onSaved).not.toHaveBeenCalled();
  expect(
    screen.getByRole("button", { name: "models.manageModels" }),
  ).toBeEnabled();
  fireEvent.click(getRetry()!);
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  view.rerender(card({ models_syncing: true }));
  fireEvent.click(getRetry()!);
  expect(discover).toHaveBeenCalledTimes(2);
  for (const variant of [
    { enabled: false },
    { require_api_key: true },
    { id: "hub-managed" },
    { support_model_discovery: false },
    { models_last_sync_error: null },
  ]) {
    view.rerender(card(variant));
    expect(getRetry()).toBeNull();
  }
});

it("shares an in-flight discovery and releases it on rejection", async () => {
  discover
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ success: true });
  const first = syncModels("kilo");
  expect(syncModels("kilo")).toBe(first);
  await expect(first).rejects.toThrow("offline");
  await expect(syncModels("kilo")).resolves.toEqual({ success: true });
  expect(discover).toHaveBeenCalledTimes(2);
});
