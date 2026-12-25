import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ModalFuncProps } from "antd";

const hoisted = vi.hoisted(() => ({
  getToolConfig: vi.fn().mockResolvedValue({}),
  confirm: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
}));

vi.mock("../../../api", () => ({
  default: {
    getToolConfig: hoisted.getToolConfig,
  },
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      destroy: vi.fn(),
      error: hoisted.error,
      warning: hoisted.warning,
    },
    modal: { confirm: hoisted.confirm },
  }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, params?: { field?: string }) =>
      key === "channels.requiredField" ? `Enter ${params?.field}` : key,
  }),
}));

// The design package's ESM build loses antd Form's static methods (useForm /
// useWatch) under Vitest's CJS interop. Bridge the components the modal uses
// to the real antd implementations; everything else stays as-is.
vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const antd = await import("antd");
  const original = (await importOriginal()) as Record<string, unknown>;
  return {
    ...original,
    Form: antd.Form,
    Modal: antd.Modal,
    Input: antd.Input,
    InputNumber: antd.InputNumber,
    Select: antd.Select,
  };
});

import type { ToolInfo } from "../../../api/modules/tools";
import { WebSearchConfigModal } from "./WebSearchConfigModal";

const tool: ToolInfo = {
  name: "web_search",
  enabled: true,
  async_execution: false,
  description: "Search the web",
  icon: "🔎",
  config_fields: [],
  config_values: {},
};

function renderModal(onSave = vi.fn(), onClose = vi.fn()) {
  return render(
    <WebSearchConfigModal
      tool={tool}
      visible
      onClose={onClose}
      onSave={onSave}
    />,
  );
}

// antd Modal renders in a portal attached to document.body, so the modal
// content is not inside the render() container — query globally.
function passwordInput(): HTMLInputElement | null {
  return document.querySelector('input[type="password"]');
}

// The selected option is rendered as .ant-select-selection-item with the
// option text; the combobox itself carries no readable text.
function selectedProvider(): string {
  return (
    document.querySelector(".ant-select-selection-item")?.textContent ?? ""
  );
}

async function switchProvider(provider: string) {
  fireEvent.mouseDown(screen.getByRole("combobox"));
  await waitFor(() => {
    expect(screen.getByTitle(provider)).toBeInTheDocument();
  });
  fireEvent.click(screen.getByTitle(provider));
}

describe("WebSearchConfigModal", () => {
  beforeEach(() => {
    hoisted.getToolConfig.mockReset();
    hoisted.getToolConfig.mockResolvedValue({});
  });
  it("fetches saved config on open and backfills provider + masked key", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({
      provider: "anysearch",
      api_key: "***masked***",
    });
    renderModal();

    await waitFor(() => {
      expect(hoisted.getToolConfig).toHaveBeenCalledWith("web_search");
    });
    expect(selectedProvider()).toBe("anysearch");
    expect(passwordInput()).toHaveValue("***masked***");
  });

  it.each(["anysearch", "tavily"])(
    "does not autosave after loading saved %s configuration",
    async (provider) => {
      vi.useFakeTimers();
      try {
        hoisted.getToolConfig.mockResolvedValue({
          provider,
          api_key: "***masked***",
        });
        const onSave = vi.fn().mockResolvedValue(undefined);
        await act(async () => {
          renderModal(onSave);
        });
        expect(selectedProvider()).toBe(provider);
        expect(passwordInput()).toHaveValue("***masked***");

        await act(async () => {
          await vi.advanceTimersByTimeAsync(1000);
        });
        expect(onSave).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it("shows the optional api_key field and tavily hint while provider is tavily", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({ provider: "tavily" });
    renderModal();

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });
    expect(passwordInput()).not.toBeNull();
    expect(
      screen.getAllByText(
        (_, el) =>
          el?.textContent?.includes("tools.webSearchTavilyKeyHintBefore") ??
          false,
      ).length,
    ).toBeGreaterThan(0);
    const link = screen.getByRole("link", { name: "tavily.com" });
    expect(link).toHaveAttribute("href", "https://tavily.com");
    expect(link).toHaveAttribute("target", "_blank");
    expect(
      screen.queryByRole("link", { name: "anysearch.com" }),
    ).not.toBeInTheDocument();
  });

  it("defaults to anysearch with the api_key field, quota hint and register link", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({});
    renderModal();

    await waitFor(() => {
      expect(selectedProvider()).toBe("anysearch");
    });

    expect(passwordInput()).not.toBeNull();
    // Typography.Text splits the hint into before/link/after children, so
    // match on the combined textContent instead of a single text node. The
    // matcher also hits ancestor elements, hence getAllByText.
    expect(
      screen.getAllByText(
        (_, el) =>
          el?.textContent?.includes("tools.webSearchQuotaHintBefore") ?? false,
      ).length,
    ).toBeGreaterThan(0);
    const link = screen.getByRole("link", { name: "anysearch.com" });
    expect(link).toHaveAttribute("href", "https://anysearch.com");
    expect(link).toHaveAttribute("target", "_blank");
    expect(
      screen.queryByRole("link", { name: "tavily.com" }),
    ).not.toBeInTheDocument();
  });

  it("lists firecrawl and loads its credential slot when selected", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({ provider: "tavily" })
      .mockResolvedValueOnce({ provider: "firecrawl" });
    renderModal();

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });

    await switchProvider("firecrawl");

    expect(passwordInput()).not.toBeNull();
    await waitFor(() => {
      expect(hoisted.getToolConfig).toHaveBeenLastCalledWith("web_search", {
        provider: "firecrawl",
      });
    });
    const link = await screen.findByRole("link", { name: "firecrawl.dev" });
    expect(link).toHaveAttribute("href", "https://firecrawl.dev");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.parentElement).toHaveTextContent(
      "tools.webSearchFirecrawlKeyHintBeforefirecrawl.devtools.webSearchFirecrawlKeyHintAfter",
    );
    expect(screen.queryByRole("link", { name: "tavily.com" })).toBeNull();
  });

  it("re-fetches with the selected provider when switching inside the modal", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({ provider: "tavily" });
    renderModal();

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });

    await switchProvider("anysearch");

    await waitFor(() => {
      expect(hoisted.getToolConfig).toHaveBeenLastCalledWith("web_search", {
        provider: "anysearch",
      });
    });
  });

  it("refills the api_key from the switched provider's credential slot", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({ provider: "tavily" }) // open: saved config
      .mockResolvedValueOnce({
        // switch to anysearch: its own credential slot
        provider: "anysearch",
        api_key: "***as_sk_restored***",
      });
    renderModal();

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });

    await switchProvider("anysearch");

    await waitFor(() => {
      expect(passwordInput()).toHaveValue("***as_sk_restored***");
    });
  });

  it("saves the submitted values through onSave", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({ provider: "tavily" });
    const onSave = vi.fn().mockResolvedValue(undefined);
    renderModal(onSave);

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });

    await switchProvider("anysearch");

    // Switching provider triggers a credential re-fetch; the OK button stays
    // disabled until loadingConfig clears. Wait before typing as the fetched
    // credential is allowed to refill the field while loading.
    await waitFor(() => expect(passwordInput()).not.toBeDisabled());
    fireEvent.change(passwordInput()!, { target: { value: "as_sk_new" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith({
        provider: "anysearch",
        api_key: "as_sk_new",
      });
    });
  });

  it("saves a tavily api_key into the tavily credential slot", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({ provider: "tavily" });
    const onSave = vi.fn().mockResolvedValue(undefined);
    renderModal(onSave);

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });
    await waitFor(() => expect(passwordInput()).not.toBeNull());
    await waitFor(() => expect(passwordInput()).not.toBeDisabled());
    fireEvent.change(passwordInput()!, { target: { value: "tvly-new" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith({
        provider: "tavily",
        api_key: "tvly-new",
      });
    });
  });
});

describe("WebSearchConfigModal provider-slot isolation", () => {
  beforeEach(() => {
    hoisted.getToolConfig.mockReset();
    hoisted.getToolConfig.mockResolvedValue({});
  });

  it("loads the tavily credential slot when switching back from anysearch", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({ provider: "tavily" }) // open: saved config
      .mockResolvedValueOnce({
        // switch to anysearch: its own credential slot
        provider: "anysearch",
        api_key: "***as_sk_restored***",
      })
      .mockResolvedValueOnce({
        // switch back to tavily: its own credential slot
        provider: "tavily",
        api_key: "***tvly_restored***",
      });
    const onSave = vi.fn().mockResolvedValue(undefined);
    renderModal(onSave);

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });

    await switchProvider("anysearch");
    await waitFor(() => {
      expect(passwordInput()).toHaveValue("***as_sk_restored***");
    });

    await switchProvider("tavily");
    await waitFor(() => {
      expect(passwordInput()).toHaveValue("***tvly_restored***");
    });
    await waitFor(() => {
      expect(hoisted.getToolConfig).toHaveBeenLastCalledWith("web_search", {
        provider: "tavily",
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith({
        provider: "tavily",
        api_key: "***tvly_restored***",
      });
    });
  });
});

describe("WebSearchConfigModal failed provider switch", () => {
  beforeEach(() => {
    hoisted.getToolConfig.mockReset();
    hoisted.getToolConfig.mockResolvedValue({});
  });

  it("does not save when the firecrawl slot fails to load", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({
        provider: "anysearch",
        api_key: "as-private-draft",
      })
      .mockRejectedValueOnce(new Error("network"));
    const onSave = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <WebSearchConfigModal
        tool={tool}
        visible
        onClose={onClose}
        onSave={onSave}
      />,
    );

    await waitFor(() => {
      expect(passwordInput()).toHaveValue("as-private-draft");
    });

    await switchProvider("firecrawl");

    await waitFor(() => {
      expect(
        screen.getByText("tools.webSearchConfigLoadError"),
      ).toBeInTheDocument();
    });

    expect(screen.queryByRole("link", { name: "firecrawl.dev" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(onClose).toHaveBeenCalled();
    });
    expect(onSave).not.toHaveBeenCalled();
  });

  it("does not save the previous provider key when the new slot fails to load", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({
        provider: "tavily",
        api_key: "tvly-private-draft",
      })
      .mockRejectedValueOnce(new Error("network"));
    const onSave = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <WebSearchConfigModal
        tool={tool}
        visible
        onClose={onClose}
        onSave={onSave}
      />,
    );

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });
    await waitFor(() => {
      expect(passwordInput()).toHaveValue("tvly-private-draft");
    });

    await switchProvider("anysearch");

    await waitFor(() => {
      expect(
        screen.getByText("tools.webSearchConfigLoadError"),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => {
      expect(onClose).toHaveBeenCalled();
    });
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe("WebSearchConfigModal initial-load failure", () => {
  beforeEach(() => {
    hoisted.getToolConfig.mockReset();
    hoisted.getToolConfig.mockResolvedValue({});
  });

  it("allows switching after initial failure and saves only a loaded provider", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    hoisted.getToolConfig
      .mockRejectedValueOnce(new Error("credential unavailable"))
      .mockRejectedValueOnce(new Error("second provider unavailable"))
      .mockResolvedValueOnce({ provider: "tavily", api_key: "***saved***" });

    renderModal(onSave);
    await screen.findByText("tools.webSearchConfigLoadError");
    expect(screen.getByRole("combobox")).toBeEnabled();
    expect(passwordInput()).toBeDisabled();
    expect(selectedProvider()).toBe("");
    await switchProvider("firecrawl");
    await screen.findByText("tools.webSearchConfigLoadError");
    expect(passwordInput()).toBeDisabled();
    expect(onSave).not.toHaveBeenCalled();

    await switchProvider("tavily");
    await waitFor(() => expect(passwordInput()).toHaveValue("***saved***"));
    expect(screen.queryByText("tools.webSearchConfigLoadError")).toBeNull();
    expect(hoisted.getToolConfig.mock.calls).toEqual([
      ["web_search"],
      ["web_search", { provider: "firecrawl" }],
      ["web_search", { provider: "tavily" }],
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave).toHaveBeenCalledWith({
      provider: "tavily",
      api_key: "***saved***",
    });
  });

  it("retries the saved-config request instead of forcing the default slot", async () => {
    const onSave = vi.fn().mockResolvedValue(undefined);
    hoisted.getToolConfig
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({
        provider: "tavily",
        api_key: "***tvly_restored***",
      });

    render(
      <WebSearchConfigModal
        tool={tool}
        visible
        onClose={vi.fn()}
        onSave={onSave}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByText("tools.webSearchConfigLoadError"),
      ).toBeInTheDocument();
    });
    expect(hoisted.getToolConfig).toHaveBeenCalledWith("web_search");
    expect(hoisted.getToolConfig).not.toHaveBeenCalledWith("web_search", {
      provider: "anysearch",
    });

    fireEvent.click(screen.getByRole("button", { name: "common.retry" }));

    await waitFor(() => {
      expect(selectedProvider()).toBe("tavily");
    });
    expect(passwordInput()).toHaveValue("***tvly_restored***");
    // Retry must call the initial saved-config endpoint again (no provider).
    expect(
      hoisted.getToolConfig.mock.calls.filter(
        (args) => args.length === 1 && args[0] === "web_search",
      ),
    ).toHaveLength(2);
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe("WebSearchConfigModal close behavior", () => {
  beforeEach(() => {
    hoisted.getToolConfig.mockReset();
    hoisted.getToolConfig.mockResolvedValue({});
    hoisted.confirm.mockReset();
  });

  it("closes without saving or confirming while a provider slot is loading", async () => {
    hoisted.getToolConfig
      .mockResolvedValueOnce({
        provider: "tavily",
        api_key: "***tvly_saved***",
      })
      .mockImplementationOnce(() => new Promise(() => {}));
    const onSave = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    renderModal(onSave, onClose);

    await waitFor(() => expect(passwordInput()).not.toBeDisabled());
    await switchProvider("anysearch");
    await waitFor(() => expect(passwordInput()).toBeDisabled());

    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    expect(onClose).toHaveBeenCalledOnce();
    expect(onSave).not.toHaveBeenCalled();
    expect(hoisted.confirm).not.toHaveBeenCalled();
  });

  it("lets users keep or discard edits after a loaded configuration fails to save", async () => {
    const onSave = vi.fn().mockRejectedValue(new Error("offline"));
    const onClose = vi.fn();
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const view = renderModal(onSave, onClose);

    await waitFor(() => expect(passwordInput()).not.toBeDisabled());
    fireEvent.change(passwordInput()!, { target: { value: "tvly-new" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
    expect(onClose).not.toHaveBeenCalled();
    const keepEditing = hoisted.confirm.mock.calls[0][0] as ModalFuncProps;
    await act(async () => {
      keepEditing.onCancel?.();
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(passwordInput()).toHaveValue("tvly-new");

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledTimes(2));
    const discardEdits = hoisted.confirm.mock.calls[1][0] as ModalFuncProps;
    await act(async () => {
      discardEdits.onOk?.();
    });
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());

    view.unmount();
    await act(async () => {});
    expect(onSave).toHaveBeenCalledTimes(2);
    error.mockRestore();
  });
});

describe("plugin search autosave", () => {
  const identity = { provider: "example", provider_plugin_id: "offline" };
  const detail = {
    ...identity,
    values: { provider: "en" },
    configured_secrets: ["token"],
    config_fields: [
      { name: "provider", label: "Language", type: "text" },
      { name: "token", label: "Token", type: "password" },
    ],
  };
  beforeEach(() => {
    hoisted.confirm.mockReset();
    hoisted.getToolConfig.mockReset().mockResolvedValue(detail);
  });
  it("keeps the saved plugin label while its catalogue catches up", async () => {
    const provider = {
      id: "example",
      plugin_id: "offline",
      label: "Example (Plugin)",
      status: "available" as const,
    };
    const save = vi.fn();
    const modal = (backends: ToolInfo["web_search_backends"]) => (
      <WebSearchConfigModal
        visible
        tool={{
          ...tool,
          web_search_current: provider,
          web_search_backends: backends,
        }}
        onClose={vi.fn()}
        onSave={save}
      />
    );
    const view = render(modal([]));
    await screen.findByDisplayValue("en");
    expect(selectedProvider()).toBe("Exampletools.searchPlugin");
    view.rerender(
      modal([provider, { ...provider, id: "second", plugin_id: "second" }]),
    );
    await waitFor(() =>
      expect(selectedProvider()).toContain("offline / example"),
    );
    expect(save).not.toHaveBeenCalled();
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      provider: "second",
      provider_plugin_id: "second",
    });
    await switchProvider("second");
    expect(await screen.findByDisplayValue("en")).toBeVisible();
    expect(
      document.querySelector(".ant-select-selection-item"),
    ).toHaveTextContent("Example · second");
    expect(document.querySelector(".ant-select-selection-item")).toBeVisible();
    expect(hoisted.getToolConfig).toHaveBeenLastCalledWith("web_search", {
      provider: "second",
      provider_plugin_id: "second",
    });
  });

  it.each([undefined, "Access token"])(
    "validates a required plugin field with label %s",
    async (label) => {
      hoisted.getToolConfig.mockResolvedValueOnce({
        ...detail,
        configured_secrets: [],
        config_fields: [
          detail.config_fields[0],
          { name: "token", type: "text", required: true, label },
        ],
      });
      const save = vi.fn().mockResolvedValue(undefined);
      renderModal(save);
      const input = await screen.findByLabelText(label ?? "token");
      fireEvent.change(screen.getByDisplayValue("en"), {
        target: { value: "zh" },
      });
      await waitFor(
        () =>
          expect(screen.getByText("Enter " + (label ?? "token"))).toBeVisible(),
        { timeout: 2500 },
      );
      expect(save).not.toHaveBeenCalled();
      fireEvent.change(input, { target: { value: "ok" } });
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      await waitFor(() =>
        expect(save).toHaveBeenCalledWith({
          ...identity,
          values: { provider: "zh", token: "ok" },
          secret_changes: {},
        }),
      );
    },
  );

  it("deletes only the edited optional password and keeps the required one", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      configured_secrets: ["token", "other"],
      config_fields: [
        { ...detail.config_fields[1], help: "Optional for anonymous access" },
        { name: "other", label: "Other", type: "password", required: true },
      ],
    });
    const save = vi.fn().mockResolvedValue(undefined);
    renderModal(save);
    const token = await screen.findByLabelText("Token");
    expect(token).toHaveValue("***");
    expect(screen.queryByText("tools.configured")).toBeNull();
    expect(screen.queryByRole("button", { name: /common.clear/ })).toBeNull();
    expect(screen.getByText("Optional for anonymous access")).toBeVisible();
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(token, { target: { value: "" } });
    await waitFor(
      () =>
        expect(save).toHaveBeenCalledWith({
          ...identity,
          values: {},
          secret_changes: { token: "" },
        }),
      { timeout: 2500 },
    );
    expect(token).toHaveValue("");
    expect(screen.getByLabelText("Other")).toHaveAttribute(
      "placeholder",
      "***",
    );
    expect(save).toHaveBeenCalledOnce();
  });

  it("only replaces the display mask, preserving stars typed in a new key", async () => {
    const user = userEvent.setup();
    const save = vi.fn().mockResolvedValue(undefined);
    renderModal(save);
    const input = await screen.findByLabelText("Token");
    await user.type(input, "***sample");
    expect(input).toHaveValue("***sample");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({
        ...identity,
        values: {},
        secret_changes: { token: "***sample" },
      }),
    );
  });

  it.each(["firecrawl-search", "other-search"])(
    "renders the help and HTTPS links supplied by %s",
    async (id) => {
      hoisted.getToolConfig.mockResolvedValueOnce({
        provider: id,
        provider_plugin_id: id,
        configured_secrets: ["api_key"],
        values: {},
        config_fields: [
          {
            name: "api_key",
            label: "Key",
            type: "password",
            required: false,
            help: "Get a key at https://example.org/keys or https://docs.example.org for help.",
          },
        ],
      });
      renderModal();
      const link = await screen.findByRole("link", {
        name: "example.org/keys",
      });
      expect(screen.getByLabelText("tools.webSearchApiKeyLabel")).toHaveValue(
        "***",
      );
      expect(screen.getByText(/Get a key at/)).toBeVisible();
      expect(link).toHaveAttribute("href", "https://example.org/keys");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
      expect(link).toHaveAttribute("target", "_blank");
      expect(
        screen.getByRole("link", { name: "docs.example.org" }),
      ).toHaveAttribute("href", "https://docs.example.org/");
      expect(screen.getAllByRole("link")).toHaveLength(2);
    },
  );

  it("keeps unsafe and invalid help text inert", async () => {
    const help =
      "<b>text</b> javascript:alert(1) http://example.org https:// https://user@example.org";
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      config_fields: [{ ...detail.config_fields[0], help }],
    });
    renderModal();
    expect(await screen.findByText(help)).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
  });

  it.each(["builtin", "plugin"])(
    "flushes a pending %s edit once on unmount",
    async (kind) => {
      if (kind === "builtin")
        hoisted.getToolConfig.mockResolvedValueOnce({ provider: "tavily" });
      const save = vi.fn().mockResolvedValue(undefined);
      const view = renderModal(save);
      await waitFor(() => expect(passwordInput()).toBeEnabled());
      fireEvent.change(passwordInput()!, { target: { value: "draft" } });
      view.unmount();
      await waitFor(() => expect(save).toHaveBeenCalledOnce());
      expect(save).toHaveBeenCalledWith(
        kind === "builtin"
          ? { provider: "tavily", api_key: "draft" }
          : { ...identity, values: {}, secret_changes: { token: "draft" } },
      );
    },
  );

  it.each([
    "Reload search settings",
    "Search provider changed",
    "Invalid search identity",
  ])("blocks stale writes after %s until explicit reload", async (reason) => {
    const conflict = Object.assign(
      new Error(reason + " - " + JSON.stringify({ detail: reason })),
      { status: 409 },
    );
    const save = vi
      .fn()
      .mockRejectedValueOnce(conflict)
      .mockResolvedValue(undefined);
    const close = vi.fn();
    renderModal(save, close);
    await screen.findByDisplayValue("en");
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    await screen.findByText("tools.searchChanged", {}, { timeout: 2500 });
    expect(passwordInput()).toHaveValue("draft");
    fireEvent.change(screen.getByDisplayValue("en"), {
      target: { value: "zh" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
    await act(async () => {
      hoisted.confirm.mock.calls[0][0].onCancel();
    });
    expect(close).not.toHaveBeenCalled();
    expect(save).toHaveBeenCalledOnce();
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      values: { provider: "fr" },
    });
    fireEvent.click(screen.getByRole("button", { name: "tools.searchReload" }));
    const input = await screen.findByDisplayValue("fr");
    expect(passwordInput()).toHaveValue("***");
    expect(hoisted.getToolConfig).toHaveBeenLastCalledWith(
      "web_search",
      identity,
    );
    fireEvent.change(input, { target: { value: "it" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(save).toHaveBeenCalledTimes(2);
    expect(save.mock.calls[1][0]).toEqual({
      ...identity,
      values: { provider: "it" },
      secret_changes: {},
    });
  });

  it("directs users to reopen a changed form after leaving without replaying credentials", async () => {
    hoisted.error.mockReset();
    const save = vi
      .fn()
      .mockRejectedValue(
        Object.assign(
          new Error('Conflict - {"detail":"Reload search settings"}'),
          { status: 409 },
        ),
      );
    const view = renderModal(save);
    await screen.findByDisplayValue("en");
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    view.unmount();
    await waitFor(() =>
      expect(hoisted.error).toHaveBeenCalledWith("tools.searchChanged"),
    );
    expect(save).toHaveBeenCalledOnce();
  });

  it("pauses queued edits and closing until an unknown result is reviewed", async () => {
    let reject!: (reason: Error) => void;
    const pending = new Promise<void>((_, fail) => {
      reject = fail;
    });
    const save = vi
      .fn()
      .mockReturnValueOnce(pending)
      .mockResolvedValue(undefined);
    const close = vi.fn();
    renderModal(save, close);
    const input = await screen.findByDisplayValue("en");
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    await waitFor(() => expect(save).toHaveBeenCalledOnce(), { timeout: 2500 });
    fireEvent.change(input, { target: { value: "zh" } });
    reject(new TypeError("Failed to fetch"));
    await screen.findByText("tools.searchUnconfirmed");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
    await act(async () => {
      hoisted.confirm.mock.calls[0][0].onCancel();
    });
    expect(close).not.toHaveBeenCalled();
    expect(save).toHaveBeenCalledOnce();
    expect(passwordInput()).toHaveValue("draft");
    expect(input).toHaveValue("zh");
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      values: { provider: "fr" },
    });
    fireEvent.click(screen.getByRole("button", { name: "tools.searchReload" }));
    const fresh = await screen.findByDisplayValue("fr");
    expect(hoisted.getToolConfig).toHaveBeenLastCalledWith("web_search");
    expect(passwordInput()).toHaveValue("***");
    fireEvent.change(fresh, { target: { value: "it" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(save.mock.calls[1][0]).toEqual({
      ...identity,
      values: { provider: "it" },
      secret_changes: {},
    });
  });

  it("does not offer blind replay after a lost response on navigation", async () => {
    hoisted.error.mockReset();
    const save = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const view = renderModal(save);
    await screen.findByDisplayValue("en");
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    view.unmount();
    await waitFor(() =>
      expect(hoisted.error).toHaveBeenCalledWith("tools.searchUnconfirmed"),
    );
    expect(save).toHaveBeenCalledOnce();
  });

  it.each(["503", "409", "partial"])(
    "offers repeatable retry after leaving with %s",
    async (failure) => {
      hoisted.error.mockReset();
      hoisted.warning.mockReset();
      const log = vi.spyOn(console, "error").mockImplementation(() => {});
      try {
        const partial = failure === "partial";
        const error = Object.assign(
          new Error(
            partial
              ? 'Conflict - {"detail":{"settings_saved":true,"selection_saved":false}}'
              : "server detail",
          ),
          { status: failure === "503" ? 503 : 409 },
        );
        const save = vi
          .fn()
          .mockRejectedValueOnce(error)
          .mockRejectedValueOnce(
            Object.assign(new Error("offline"), { status: 503 }),
          )
          .mockResolvedValue(undefined);
        const view = renderModal(save);
        fireEvent.change(await screen.findByDisplayValue("en"), {
          target: { value: "zh" },
        });
        fireEvent.change(passwordInput()!, { target: { value: "draft" } });
        view.unmount();
        for (let i = 0; i < 2; i++) {
          await waitFor(() =>
            expect(hoisted.error).toHaveBeenCalledTimes(i + 1),
          );
          const toast = render(hoisted.error.mock.calls[i][0].content);
          fireEvent.click(toast.getByRole("button", { name: "common.retry" }));
          toast.unmount();
        }
        await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
        expect(hoisted.confirm).not.toHaveBeenCalled();
        if (partial)
          expect(hoisted.warning).toHaveBeenCalledWith("tools.searchPartial");
        else expect(hoisted.warning).not.toHaveBeenCalled();
        const payload = {
          ...identity,
          values: { provider: "zh" },
          secret_changes: { token: "draft" },
        };
        expect(save.mock.calls[0][0]).toEqual(payload);
        const retry = partial
          ? { ...identity, values: {}, secret_changes: {} }
          : payload;
        expect(save.mock.calls[1][0]).toEqual(retry);
        expect(save.mock.calls[2][0]).toEqual(retry);
        expect(log.mock.calls.flat().map(String).join(" ")).not.toContain(
          "server detail",
        );
      } finally {
        log.mockRestore();
      }
    },
  );

  it("restores the default after clearing an optional number with another edit", async () => {
    hoisted.getToolConfig.mockResolvedValueOnce({
      ...detail,
      values: { provider: "en", limit: 8 },
      config_fields: [
        ...detail.config_fields,
        { name: "limit", label: "Limit", type: "number", default: 5 },
      ],
    });
    const save = vi.fn().mockResolvedValue(undefined);
    renderModal(save);
    const input = await screen.findByRole("spinbutton");
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.change(screen.getByDisplayValue("en"), {
      target: { value: "zh" },
    });
    await waitFor(
      () =>
        expect(save).toHaveBeenCalledWith({
          ...identity,
          values: { limit: null, provider: "zh" },
          secret_changes: {},
        }),
      { timeout: 2500 },
    );
    await waitFor(() => expect(input).toHaveDisplayValue("5"));
    expect(save).toHaveBeenCalledOnce();
  });

  it.each(["plugin", "builtin", "rejected"])(
    "waits for an active %s write before rereading the same provider",
    async (kind) => {
      const builtin = kind === "builtin";
      let finish!: () => void;
      const pending = new Promise<void>((resolve) => {
        finish = resolve;
      });
      let current = "first";
      const save = vi
        .fn()
        .mockImplementationOnce(async () => {
          await pending;
          if (kind === "rejected")
            throw Object.assign(new Error("offline"), { status: 503 });
          current = "updated";
        })
        .mockResolvedValue(undefined);
      hoisted.getToolConfig.mockImplementation(async (_, query) =>
        query?.provider === "tavily"
          ? { provider: "tavily", api_key: "second" }
          : builtin
          ? { provider: "anysearch", api_key: current }
          : { ...detail, values: { provider: current } },
      );
      const close = vi.fn();
      render(
        <WebSearchConfigModal
          visible
          tool={{
            ...tool,
            web_search_backends: [
              {
                id: "example",
                plugin_id: "offline",
                label: "Example",
                status: "available",
              },
              {
                id: "anysearch",
                plugin_id: null,
                label: "AnySearch",
                status: "available",
              },
              {
                id: "tavily",
                plugin_id: null,
                label: "Tavily",
                status: "available",
              },
            ],
          }}
          onClose={close}
          onSave={save}
        />,
      );
      fireEvent.change(await screen.findByDisplayValue("first"), {
        target: { value: "updated" },
      });
      await waitFor(() => expect(save).toHaveBeenCalledOnce(), {
        timeout: 2500,
      });
      await switchProvider("Tavily");
      await screen.findByDisplayValue("second");
      await switchProvider(builtin ? "AnySearch" : "offline / example");
      expect(hoisted.getToolConfig).toHaveBeenCalledTimes(2);
      expect(screen.queryByDisplayValue("first")).toBeNull();
      await act(async () => {
        finish();
        await pending;
      });
      await screen.findByDisplayValue(
        kind === "rejected" ? "first" : "updated",
      );
      expect(hoisted.getToolConfig).toHaveBeenCalledTimes(3);
      if (!builtin)
        fireEvent.change(passwordInput()!, { target: { value: "draft" } });
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      await waitFor(() => expect(close).toHaveBeenCalledOnce());
      expect(save.mock.calls[1][0]).toEqual(
        builtin
          ? { provider: "anysearch", api_key: "updated" }
          : { ...identity, values: {}, secret_changes: { token: "draft" } },
      );
    },
  );

  it("keeps a draft when unrelated providers change", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const provider = {
      id: "example",
      plugin_id: "offline",
      label: "Example",
      status: "available" as const,
    };
    const modal = (backends: ToolInfo["web_search_backends"]) => (
      <WebSearchConfigModal
        visible
        tool={{ ...tool, web_search_backends: backends }}
        onClose={vi.fn()}
        onSave={save}
      />
    );
    const view = render(modal([provider]));
    const input = await screen.findByDisplayValue("en");
    fireEvent.change(input, { target: { value: "zh" } });
    view.rerender(
      modal([
        { ...provider, label: "Renamed" },
        { ...provider, id: "other" },
      ]),
    );
    expect(input).toHaveValue("zh");
    await waitFor(
      () =>
        expect(save).toHaveBeenCalledWith({
          ...identity,
          values: { provider: "zh" },
          secret_changes: {},
        }),
      { timeout: 2500 },
    );
    expect(hoisted.getToolConfig).toHaveBeenCalledTimes(1);
  });
  it.each([true, false])(
    "keeps the first password configured for queued edits (required=%s)",
    async (required) => {
      hoisted.getToolConfig.mockResolvedValueOnce({
        ...detail,
        configured_secrets: [],
        config_fields: [
          detail.config_fields[0],
          { ...detail.config_fields[1], required },
        ],
      });
      let release!: () => void;
      const pending = new Promise<void>((resolve) => {
        release = resolve;
      });
      const save = vi
        .fn()
        .mockReturnValueOnce(pending)
        .mockResolvedValue(undefined);
      renderModal(save);
      const input = await screen.findByDisplayValue("en");
      fireEvent.change(passwordInput()!, { target: { value: "draft" } });
      await waitFor(() => expect(save).toHaveBeenCalledOnce(), {
        timeout: 2500,
      });
      fireEvent.change(input, { target: { value: "zh" } });
      await act(async () => {
        release();
        await pending;
      });
      await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
      expect(save.mock.calls[0][0]).toEqual({
        ...identity,
        values: {},
        secret_changes: { token: "draft" },
      });
      expect(save.mock.calls[1][0]).toEqual({
        ...identity,
        values: { provider: "zh" },
        secret_changes: {},
      });
      await waitFor(() =>
        expect(passwordInput()).toHaveValue(required ? "" : "***"),
      );
      if (required)
        expect(passwordInput()).toHaveAttribute("placeholder", "***");
      expect(screen.queryByText("Token is required")).toBeNull();
    },
  );

  it("retains edits made during a write", async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const save = vi
      .fn()
      .mockReturnValueOnce(pending)
      .mockResolvedValue(undefined);
    renderModal(save);
    const input = await screen.findByDisplayValue("en");
    fireEvent.change(input, { target: { value: "zh" } });
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1), {
      timeout: 2500,
    });
    expect(save.mock.calls[0][0]).toEqual({
      ...identity,
      values: { provider: "zh" },
      secret_changes: {},
    });
    fireEvent.change(input, { target: { value: "fr" } });
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    release();
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][0]).toEqual({
      ...identity,
      values: { provider: "fr" },
      secret_changes: { token: "draft" },
    });
    await waitFor(() => expect(passwordInput()).toHaveValue("***"));
  });
  it.each([503, 409])(
    "keeps the draft when closing fails with %i",
    async (status) => {
      const save = vi
        .fn()
        .mockRejectedValueOnce({ status })
        .mockResolvedValue(undefined);
      const close = vi.fn();
      renderModal(save, close);
      fireEvent.change(await screen.findByDisplayValue("en"), {
        target: { value: "zh" },
      });
      fireEvent.change(passwordInput()!, { target: { value: "draft" } });
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
      expect(close).not.toHaveBeenCalled();
      expect(screen.getByText("tools.searchConflict")).toBeInTheDocument();
      await act(async () => {
        hoisted.confirm.mock.calls[0][0].onCancel();
      });
      expect(screen.getByDisplayValue("zh")).toBeInTheDocument();
      expect(passwordInput()).toHaveValue("draft");
      expect(hoisted.getToolConfig).toHaveBeenCalledOnce();
      fireEvent.click(screen.getByRole("button", { name: "Close" }));
      await waitFor(() => expect(close).toHaveBeenCalledOnce());
      expect(save).toHaveBeenCalledTimes(2);
      expect(save.mock.calls[1][0]).toEqual({
        ...identity,
        values: { provider: "zh" },
        secret_changes: { token: "draft" },
      });
    },
  );

  it("retries only selection after the settings were saved", async () => {
    const partial = Object.assign(
      new Error(
        'Conflict - {"detail":{"settings_saved": true,"selection_saved":false}}',
      ),
      { status: 409 },
    );
    const save = vi
      .fn()
      .mockRejectedValueOnce(partial)
      .mockResolvedValue(undefined);
    const close = vi.fn();
    renderModal(save, close);
    fireEvent.change(await screen.findByDisplayValue("en"), {
      target: { value: "zh" },
    });
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
    expect(close).not.toHaveBeenCalled();
    expect(screen.getByText("tools.searchPartial")).toBeInTheDocument();
    await act(async () => {
      hoisted.confirm.mock.calls[0][0].onCancel();
    });
    expect(screen.getByDisplayValue("zh")).toBeInTheDocument();
    expect(passwordInput()).toHaveValue("***");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    expect(save.mock.calls[1][0]).toEqual({
      ...identity,
      values: {},
      secret_changes: {},
    });
  });

  it("does not retry a stale password after explicit discard", async () => {
    const save = vi.fn().mockRejectedValue({ status: 409 });
    const close = vi.fn();
    const view = renderModal(save, close);
    await screen.findByDisplayValue("en");
    fireEvent.change(passwordInput()!, { target: { value: "draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(hoisted.confirm).toHaveBeenCalledOnce());
    await act(async () => {
      hoisted.confirm.mock.calls[0][0].onOk();
    });
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    view.unmount();
    await act(async () => {});
    expect(save).toHaveBeenCalledTimes(1);
    expect(hoisted.getToolConfig).toHaveBeenCalledOnce();
  });
});
