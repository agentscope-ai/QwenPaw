import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import * as React from "react";
import { Alert } from "antd";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { Button } from "@agentscope-ai/design";
import {
  act,
  render as renderRTL,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MCPClientInfo } from "../../../api/types";

const mocks = vi.hoisted(() => ({
  useMCP: vi.fn(),
  recheckVersion: vi.fn(),
  installed: false,
  runtimeFailed: false,
  lookupFailed: false,
  diagnostics: [] as string[],
  createClient: vi.fn(),
  updateClient: vi.fn(),
  updatePolicy: vi.fn(),
  toggleEnabled: vi.fn(),
  deleteClient: vi.fn(),
  refreshClients: vi.fn(),
  latestSubmit: null as null | (() => void | Promise<void>),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
vi.mock("@agentscope-ai/design", () => {
  const Input = Object.assign(
    (props: React.InputHTMLAttributes<HTMLInputElement>) => (
      <input {...props} />
    ),
    {
      TextArea: (props: React.TextareaHTMLAttributes<HTMLTextAreaElement>) => (
        <textarea {...props} />
      ),
    },
  );
  return {
    Button: ({
      children,
      onClick,
      htmlType,
      ...props
    }: React.ButtonHTMLAttributes<HTMLButtonElement> & {
      htmlType?: "button" | "submit";
    }) => (
      <button
        type={htmlType ?? "button"}
        {...props}
        onClick={(event) => {
          onClick?.(event);
        }}
        ref={() => {
          if (children === "common.create" && onClick) {
            mocks.latestSubmit = () =>
              onClick({} as React.MouseEvent<HTMLButtonElement>);
          }
        }}
      >
        {children}
      </button>
    ),
    Empty: ({ description }: { description: React.ReactNode }) => (
      <div>{description}</div>
    ),
    Input,
    Select: () => null,
    Popover: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  };
});
vi.mock("antd", () => ({
  Dropdown: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Alert: ({
    message,
    description,
    action,
  }: {
    message: React.ReactNode;
    description?: React.ReactNode;
    action?: React.ReactNode;
  }) => (
    <div role="alert">
      {message}
      {description}
      {action}
    </div>
  ),
  Segmented: ({
    options,
    onChange,
    value,
  }: {
    options: { value: string; label: React.ReactNode }[];
    onChange: (v: string) => void;
    value: string;
  }) => (
    <div>
      {options.map((opt) => (
        <button
          key={opt.value}
          aria-pressed={value === opt.value}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  ),
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Tabs: ({
    activeKey,
    items,
  }: {
    activeKey: string;
    items: Array<{ key: string; children: React.ReactNode }>;
  }) => <>{items.find((item) => item.key === activeKey)?.children}</>,
}));
vi.mock("./useMCP", () => ({ useMCP: mocks.useMCP }));
vi.mock("./useMCPPlugin", () => ({
  useMCPPlugin: () => ({
    state: {
      status: "active",
      installed: mocks.installed,
      diagnostics: mocks.runtimeFailed ? ["plugin_runtime_failed"] : [],
      update_diagnostics: mocks.diagnostics,
    },
    recheckVersion: mocks.recheckVersion,
    busy: false,
    error: mocks.lookupFailed ? "unavailable" : "",
    activate: vi.fn(),
    refresh: vi.fn(),
  }),
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({
    current,
    extra,
  }: {
    current: string;
    extra?: React.ReactNode;
  }) => (
    <header>
      <h1>{current}</h1>
      {extra}
    </header>
  ),
}));
vi.mock("@/components/interaction/Cascade", () => ({
  Cascade: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock("@/components/interaction/SharedModal", () => ({
  SharedModal: ({
    children,
    footer,
    open,
    title,
  }: {
    children: React.ReactNode;
    footer: React.ReactNode;
    open: boolean;
    title: React.ReactNode;
  }) =>
    open ? (
      <section role="dialog" aria-label={String(title)}>
        {children}
        {footer}
      </section>
    ) : null,
}));
vi.mock("./components", () => ({
  MCPClientCard: ({
    client,
    onToggle,
  }: {
    client: MCPClientInfo;
    onToggle: (client: MCPClientInfo) => void;
  }) => (
    <article>
      <span>{client.name}</span>
      <button type="button" onClick={() => onToggle(client)}>
        toggle {client.name}
      </button>
    </article>
  ),
}));

import MCPPageBase from ".";

function render(ui: React.ReactElement) {
  return renderRTL(ui, { wrapper: MemoryRouter });
}

function MCPPage() {
  return <MCPPageBase managementAvailable managementMounted />;
}

const client: MCPClientInfo = {
  key: "client-1",
  name: "Client One",
  description: "",
  command: "run",
  enabled: true,
  transport: "stdio",
} as MCPClientInfo;

function state(
  overrides: Partial<ReturnType<typeof baseState>> = {},
): ReturnType<typeof baseState> {
  return { ...baseState(), ...overrides };
}

function baseState() {
  return {
    agentId: "agent-a",
    clients: [] as MCPClientInfo[],
    providerServers: [] as {
      provider_id: string;
      name: string;
      enabled: boolean;
      transport: string;
    }[],
    providerError: null as string | null,
    refreshProvider: vi.fn(),
    loading: false,
    error: null as string | null,
    ready: true,
    createClient: mocks.createClient,
    updateClient: mocks.updateClient,
    updatePolicy: mocks.updatePolicy,
    toggleEnabled: mocks.toggleEnabled,
    deleteClient: mocks.deleteClient,
    refreshClients: mocks.refreshClients,
  };
}

describe("MCPPage load recovery", () => {
  it("keeps retry targets distinct and name correction opt-in after a rejection", async () => {
    const prefix = "Documentation-Connector-".repeat(4);
    const rows = ["A", "B"].map((key) => ({
      ...client,
      key,
      name: prefix + key,
    }));
    const retrySwitch = vi.fn();
    const repairName = vi.fn();
    mocks.useMCP.mockReturnValue({
      ...state({ clients: rows }),
      unconfirmed: new Set(["A", "B"]),
      retryTarget: () => true,
      canRepairName: () => true,
      retrySwitch,
      repairName,
    });
    const user = userEvent.setup();
    render(<MCPPage />);
    for (const { name } of rows)
      expect(
        screen.getByRole("button", {
          name: `common.retry · common.enable · ${name}`,
        }),
      ).toBeVisible();
    expect(screen.queryByRole("textbox", { name: /mcp.form.name/ })).toBeNull();
    const edit = screen.getByRole("button", {
      name: `mcp.repairName · ${prefix}B`,
    });
    expect(edit).toHaveAttribute("aria-expanded", "false");
    await user.click(edit);
    const input = screen.getByRole("textbox", { name: "mcp.form.name · B" });
    expect(input).toHaveFocus();
    await user.clear(input);
    await user.keyboard("Rename{Escape}");
    expect(edit).toHaveFocus();
    expect(edit).toHaveAttribute("aria-expanded", "false");
    expect(repairName).not.toHaveBeenCalled();
    expect(retrySwitch).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole("button", {
        name: `common.retry · common.enable · ${prefix}A`,
      }),
    );
    expect(retrySwitch).toHaveBeenCalledExactlyOnceWith("A", true);
  });

  it("discards the denied grant's draft without reopening it on renewed admission", async () => {
    mocks.useMCP.mockReturnValue(state());
    const user = userEvent.setup();
    const view = render(<MCPPage />);
    await user.click(screen.getByRole("button", { name: "mcp.create" }));
    await user.type(
      screen.getByPlaceholderText("mcp.form.keyPlaceholder"),
      "earlier",
    );
    mocks.useMCP.mockReturnValue(
      state({ ready: false, error: "mcp.accessDenied" }),
    );
    view.rerender(<MCPPage />);
    mocks.useMCP.mockReturnValue(state());
    view.rerender(<MCPPage />);
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: "mcp.create" }));
    expect(screen.getByPlaceholderText("mcp.form.keyPlaceholder")).toHaveValue(
      "",
    );
    expect(mocks.createClient).not.toHaveBeenCalled();
  });
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.refreshClients.mockResolvedValue(undefined);
    mocks.createClient.mockResolvedValue(true);
    mocks.latestSubmit = null;
  });

  it.each([
    ["/settings/mcp", "/settings/marketplace", false],
    ["/settings/mcp", "/settings/marketplace", true],
    ["/mcp", "/market", false],
    ["/mcp", "/market", true],
  ] as const)(
    "returns to the filtered client list from %s via %s (recovery %s)",
    async (from, to, failed) => {
      function Back() {
        const navigate = useNavigate();
        return <button onClick={() => navigate(-1)}>Back</button>;
      }
      mocks.installed = true;
      mocks.runtimeFailed = failed;
      mocks.useMCP.mockReturnValue(state({ clients: [client] }));
      try {
        const user = userEvent.setup();
        renderRTL(
          <MemoryRouter initialEntries={[from]}>
            <Routes>
              <Route path={from} element={<MCPPage />} />
              <Route path={to} element={<Back />} />
            </Routes>
          </MemoryRouter>,
        );
        await user.type(
          screen.getByPlaceholderText("mcp.managedSearch"),
          "One",
        );
        const link = screen.getByRole("link", { name: "nav.pluginManager" });
        expect(link).toHaveAttribute(
          "href",
          to + "?tab=plugins&view=installed&plugin=qwenpaw-mcp",
        );
        await user.click(link);
        await user.click(screen.getByRole("button", { name: "Back" }));
        expect(screen.getByPlaceholderText("mcp.managedSearch")).toHaveValue(
          "One",
        );
        expect(screen.getByRole("link")).toHaveFocus();
      } finally {
        mocks.installed = false;
        mocks.runtimeFailed = false;
      }
    },
  );

  it("consumes filters on return even if the plugin lookup fails before retry", async () => {
    function Back() {
      const navigate = useNavigate();
      return <button onClick={() => navigate(-1)}>Back</button>;
    }
    const route = () => (
      <MemoryRouter initialEntries={["/settings/mcp"]}>
        <Routes>
          <Route path="/settings/mcp" element={<MCPPage />} />
          <Route path="/settings/marketplace" element={<Back />} />
        </Routes>
      </MemoryRouter>
    );
    mocks.installed = true;
    mocks.useMCP.mockReturnValue(state({ clients: [client] }));
    try {
      const user = userEvent.setup();
      const view = renderRTL(route());
      const search = () => screen.getByPlaceholderText("mcp.managedSearch");
      await user.type(search(), "One");
      await user.click(screen.getByRole("link"));
      mocks.installed = false;
      mocks.lookupFailed = true;
      await user.click(screen.getByText("Back"));
      expect(search()).toHaveValue("One");
      expect(screen.queryByRole("link")).toBeNull();
      await user.clear(search());
      mocks.installed = true;
      mocks.lookupFailed = false;
      view.rerender(route());
      expect(screen.getByRole("link")).not.toHaveFocus();
      expect(search()).toHaveValue("");
      expect(search()).toHaveFocus();
    } finally {
      mocks.installed = false;
      mocks.lookupFailed = false;
    }
  });

  it("recovers legacy admission without exposing writes or duplicate upstream notices", async () => {
    mocks.useMCP.mockReturnValue(state());
    const retry = vi.fn();
    const v = render(
      <MCPPageBase
        managementMounted
        pluginControls={{ agentId: "agent-a", error: "admission", retry }}
      />,
    );
    expect(screen.queryByText("mcp.create")).toBeNull();
    expect(screen.queryByText("mcp.plugin.loading")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "common.retry" }));
    expect(retry).toHaveBeenCalledOnce();
    v.rerender(<MCPPageBase managementMounted />);
    expect(screen.queryByText("mcp.create")).toBeNull();
    expect(screen.queryByText("mcp.plugin.loading")).toBeNull();
    expect(screen.queryByText("common.retry")).toBeNull();
  });

  it("separates unavailable version checks from workspace admission", async () => {
    mocks.useMCP.mockReturnValue(state());
    mocks.diagnostics = ["version_check_unavailable"];
    try {
      const v = render(<MCPPage />);
      expect(screen.getByText("mcp.create")).toBeVisible();
      expect(
        screen.getByText("mcp.plugin.versionCheckUnavailable"),
      ).toBeVisible();
      await userEvent.click(
        screen.getByRole("button", { name: "common.retry" }),
      );
      expect(mocks.recheckVersion).toHaveBeenCalledOnce();
      mocks.diagnostics = [];
      v.rerender(<MCPPage />);
      expect(
        screen.queryByText("mcp.plugin.versionCheckUnavailable"),
      ).toBeNull();
    } finally {
      mocks.diagnostics = [];
    }
  });

  it("distinguishes pending admission from rejection and retry", async () => {
    mocks.useMCP.mockReturnValue(state({ clients: [client] }));
    const wrap = vi.fn();
    let agentId = "agent-a";
    const fetch = vi.fn().mockRejectedValueOnce(new Error("not-for-display"));
    const sdk = {
      host: {
        React,
        antd: { Alert, Button },
        fetch,
        useLocale: () => "en",
        useSelectedAgent: () => ({ id: agentId }),
      },
      route: { wrap },
    };
    const entry = readFileSync(
      "../plugins/protocol/mcp/frontend/dist/index.js",
      "utf8",
    );
    runInNewContext(entry, { window: { QwenPaw: sdk }, AbortController });
    const Wrapped = wrap.mock.calls[0][2](MCPPageBase);
    const view = render(<Wrapped />);
    expect(screen.getByText("mcp.plugin.loading")).toBeVisible();
    expect(screen.queryByText("mcp.plugin.active")).toBeNull();
    expect(screen.queryByText("mcp.create")).toBeNull();
    expect(await screen.findByText(/temporarily unavailable/)).toBeVisible();
    expect(screen.queryByText("not-for-display")).toBeNull();
    expect(screen.queryByText("mcp.plugin.loading")).toBeNull();
    expect(screen.queryByText("mcp.create")).toBeNull();
    fetch.mockResolvedValue({
      ok: true,
      json: async () => ({ workspace_id: "agent-a", plugin_id: "qwenpaw-mcp" }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("mcp.create")).toBeVisible();
    expect(screen.queryByText("mcp.plugin.actions")).toBeNull();
    agentId = "agent-b";
    view.rerender(<Wrapped />);
    expect(screen.queryByText("mcp.create")).toBeNull();
    expect(await screen.findByText("MCP workspace changed")).toBeVisible();
    expect(mocks.createClient).not.toHaveBeenCalled();
  });

  it.each([
    ["empty", []],
    ["populated", [client]],
  ] as const)(
    "blocks mutations after an initial failure and recovers to %s",
    async (_stateName, clients) => {
      mocks.useMCP.mockReturnValue(
        state({ ready: false, error: "mcp.loadError" }),
      );
      const user = userEvent.setup();
      const view = render(<MCPPage />);

      expect(screen.getByRole("alert")).toHaveTextContent("mcp.loadError");
      expect(screen.queryByRole("button", { name: "mcp.create" })).toBeNull();
      expect(screen.queryByText("mcp.emptyState")).toBeNull();
      expect(mocks.createClient).not.toHaveBeenCalled();
      expect(mocks.updateClient).not.toHaveBeenCalled();
      expect(mocks.toggleEnabled).not.toHaveBeenCalled();
      expect(mocks.deleteClient).not.toHaveBeenCalled();

      await user.click(screen.getByRole("button", { name: "common.retry" }));
      expect(mocks.refreshClients).toHaveBeenCalledTimes(1);
      expect(mocks.createClient).not.toHaveBeenCalled();
      expect(mocks.updateClient).not.toHaveBeenCalled();
      expect(mocks.toggleEnabled).not.toHaveBeenCalled();
      expect(mocks.deleteClient).not.toHaveBeenCalled();

      mocks.useMCP.mockReturnValue(state({ clients: [...clients] }));
      view.rerender(<MCPPage />);

      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByRole("button", { name: "mcp.create" })).toBeEnabled();
      if (clients.length) {
        expect(screen.getByText("Client One")).toBeVisible();
      } else {
        expect(screen.getByText("mcp.emptyState")).toBeVisible();
      }
    },
  );

  it("keeps stale clients and CRUD available after a refresh failure", async () => {
    mocks.useMCP.mockReturnValue(
      state({ clients: [client], error: "mcp.loadError" }),
    );
    const user = userEvent.setup();
    render(<MCPPage />);

    expect(screen.getByRole("alert")).toHaveTextContent("mcp.loadError");
    expect(screen.getByText("Client One")).toBeVisible();
    expect(screen.getByRole("button", { name: "mcp.create" })).toBeEnabled();

    await user.click(screen.getByRole("button", { name: "toggle Client One" }));
    expect(mocks.toggleEnabled).toHaveBeenCalledWith(client);
  });

  it("clears agent A's create draft before agent B becomes ready", async () => {
    mocks.useMCP.mockReturnValue(state({ agentId: "agent-a" }));
    const user = userEvent.setup();
    const view = render(<MCPPage />);

    await user.click(screen.getByRole("button", { name: "mcp.create" }));
    const agentADialog = screen.getByRole("dialog", { name: "mcp.create" });
    await user.type(
      within(agentADialog).getByPlaceholderText("mcp.form.keyPlaceholder"),
      "agent-a-client",
    );
    await user.type(
      within(agentADialog).getByPlaceholderText("mcp.form.namePlaceholder"),
      "Agent A Client",
    );
    await user.type(
      within(agentADialog).getByPlaceholderText("https://mcp.example.com/mcp"),
      "https://agent-a.example/mcp",
    );
    const staleAgentASubmit = mocks.latestSubmit;
    expect(staleAgentASubmit).not.toBeNull();

    mocks.useMCP.mockReturnValue(
      state({ agentId: "agent-b", loading: true, ready: false }),
    );
    view.rerender(<MCPPage />);
    expect(screen.queryByRole("dialog")).toBeNull();

    mocks.useMCP.mockReturnValue(state({ agentId: "agent-b" }));
    view.rerender(<MCPPage />);
    expect(screen.queryByRole("dialog")).toBeNull();

    await act(async () => {
      await staleAgentASubmit?.();
    });
    expect(mocks.createClient).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "mcp.create" }));
    const agentBDialog = screen.getByRole("dialog", { name: "mcp.create" });
    const keyInput = within(agentBDialog).getByPlaceholderText(
      "mcp.form.keyPlaceholder",
    );
    const nameInput = within(agentBDialog).getByPlaceholderText(
      "mcp.form.namePlaceholder",
    );
    const urlInput = within(agentBDialog).getByPlaceholderText(
      "https://mcp.example.com/mcp",
    );
    expect(keyInput).toHaveValue("");
    expect(nameInput).toHaveValue("");
    expect(urlInput).toHaveValue("");

    await user.type(keyInput, "agent-b-client");
    await user.type(nameInput, "Agent B Client");
    await user.type(urlInput, "https://agent-b.example/mcp");
    await user.click(
      within(agentBDialog).getByRole("button", { name: "common.create" }),
    );

    expect(mocks.createClient).toHaveBeenCalledTimes(1);
    expect(mocks.createClient).toHaveBeenCalledWith(
      "agent-b-client",
      expect.objectContaining({
        name: "Agent B Client",
        url: "https://agent-b.example/mcp",
      }),
    );
  });
});

describe("MCP section boundaries", () => {
  const providerServers = [
    {
      provider_id: "studio",
      name: "Reference",
      enabled: true,
      transport: "stdio",
    },
  ];
  it.each([
    ["enabled", false, "mcp.noneEnabled"],
    ["disabled", true, "mcp.noneDisabled"],
  ] as const)(
    "explains an empty %s filter without replacing search feedback",
    async (filter, enabled, label) => {
      mocks.useMCP.mockReturnValue(
        state({ clients: [{ ...client, enabled }] }),
      );
      const user = userEvent.setup();
      render(<MCPPage />);
      await user.click(
        screen.getByRole("button", { name: new RegExp("common." + filter) }),
      );
      expect(screen.getByText(label)).toBeVisible();
      const search = screen.getByRole("textbox", { name: "mcp.managedSearch" });
      await user.type(search, "missing");
      expect(screen.getByText("mcp.noMatches")).toBeVisible();
      expect(screen.queryByText(label)).toBeNull();
      await user.click(
        screen.getByRole("button", { name: "mcp.resetFilters" }),
      );
      expect(search).toHaveFocus();
      expect(screen.getByText(client.name)).toBeVisible();
      expect(mocks.toggleEnabled).not.toHaveBeenCalled();
    },
  );

  it("only flags past deadlines in read-only results even when the API has cleared authorization", () => {
    const clients = [0, 1].map((expires_at) => ({
      ...client,
      key: String(expires_at),
      name: "Client " + expires_at,
      transport: "sse" as const,
      oauth_status: {
        expires_at,
        authorized: !expires_at,
        scope: "",
        client_id: "",
      },
    }));
    mocks.useMCP.mockReturnValue(state({ clients }));
    render(<MCPPageBase />);
    expect(
      screen.getByText("mcp.oauth.expired").closest("article"),
    ).toHaveTextContent("Client 1");
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("keeps provider results visible and resets both managed filters by keyboard", async () => {
    const user = userEvent.setup();
    mocks.useMCP.mockReturnValue(state({ clients: [client], providerServers }));
    render(<MCPPage />);
    const search = screen.getByRole("textbox", { name: "mcp.managedSearch" });
    await user.type(search, "missing");
    await user.click(screen.getByRole("button", { name: /common.disabled/ }));
    expect(screen.getByText("mcp.noMatches")).toBeVisible();
    expect(screen.queryByText("mcp.emptyState")).toBeNull();
    expect(screen.getByText("Reference")).toBeVisible();
    expect(
      screen.getByRole("button", { name: /common.enabled/ }),
    ).toHaveTextContent("1");
    screen.getByRole("button", { name: "mcp.resetFilters" }).focus();
    await user.keyboard("{Enter}");
    expect(search).toHaveValue("");
    expect(search).toHaveFocus();
    expect(screen.getByText(client.name)).toBeVisible();
    expect(screen.getByRole("button", { name: /common.all/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
  it("keeps authorized provider rows on managed failure without offering writes", () => {
    mocks.useMCP.mockReturnValue(
      state({ ready: false, error: "mcp.loadError", providerServers }),
    );
    render(<MCPPage />);
    expect(screen.getByText("Reference")).toBeVisible();
    expect(screen.queryByText("mcp.create")).toBeNull();
    expect(screen.queryByText("mcp.emptyState")).toBeNull();
  });
  it("retries only the provider section", async () => {
    const data = state({ clients: [client], providerError: "provider error" });
    mocks.useMCP.mockReturnValue(data);
    render(<MCPPage />);
    await userEvent
      .setup()
      .click(
        within(
          screen.getByRole("region", { name: "mcp.providerSection" }),
        ).getByRole("button", { name: "common.retry" }),
      );
    expect(data.refreshProvider).toHaveBeenCalledTimes(1);
    expect(screen.getByText(client.name)).toBeVisible();
  });
  it("keeps both sections read-only when switching presentation and reloading", async () => {
    mocks.useMCP.mockReturnValue(state({ clients: [client], providerServers }));
    const user = userEvent.setup();
    const first = render(<MCPPageBase />);
    try {
      await user.click(screen.getByRole("button", { name: "skills.listView" }));
      expect(
        first.container.querySelectorAll('[data-view="list"]'),
      ).toHaveLength(2);
      expect(screen.queryByRole("switch")).toBeNull();
      first.unmount();
      render(<MCPPageBase />);
      expect(
        screen.getByRole("button", { name: "skills.listView" }),
      ).toHaveAttribute("aria-pressed", "true");
      expect(screen.queryByRole("switch")).toBeNull();
    } finally {
      localStorage.removeItem("qwenpaw.mcp.view");
    }
  });
  it("offers no creation on a read-only empty page", () => {
    mocks.useMCP.mockReturnValue(state());
    render(<MCPPageBase />);
    expect(screen.getByText("mcp.noVisibleClients")).toBeVisible();
    expect(screen.queryByText("mcp.create")).toBeNull();
  });
});

describe("MCP plugin integration", () => {
  it("only adds a retry action when workspace admission fails", async () => {
    const user = userEvent.setup();
    const wrap = vi.fn();
    const fetch = vi.fn().mockResolvedValueOnce({ ok: false });
    let agentId = "agent-a";
    const sdk = {
      host: {
        React,
        antd: { Alert, Button },
        fetch,
        useLocale: () => "en",
        useSelectedAgent: () => ({ id: agentId }),
      },
      route: { wrap },
    };
    // Exercise the shipped bundle against an isolated host registry.
    const entry = readFileSync(
      "../plugins/protocol/mcp/frontend/dist/index.js",
      "utf8",
    );
    runInNewContext(entry, { window: { QwenPaw: sdk }, AbortController });
    expect(wrap).toHaveBeenCalledWith(
      "qwenpaw-mcp",
      "core.mcp",
      expect.any(Function),
    );
    const Wrapped = wrap.mock.calls[0][2](
      ({ managementAvailable }: { managementAvailable: boolean }) => (
        <button disabled={!managementAvailable}>mcp.create</button>
      ),
    );
    mocks.useMCP.mockReturnValue(state());
    const view = render(<Wrapped />);
    const create = screen.getByRole("button", { name: "mcp.create" });
    expect(create).toBeDisabled();
    expect(await screen.findByText(/temporarily unavailable/)).toBeVisible();

    const response = {
      ok: true,
      json: async () => ({
        workspace_id: "agent-a",
        plugin_id: "qwenpaw-mcp",
      }),
    };
    fetch.mockResolvedValue(response);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(create).toBeEnabled();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getAllByRole("button")).toEqual([create]);
    expect(screen.queryByText("MCP plugin")).toBeNull();
    expect(screen.queryByText("mcp.plugin.version")).toBeNull();

    agentId = "agent-b";
    view.rerender(<Wrapped />);
    expect(create).toBeDisabled();
    expect(await screen.findByText("MCP workspace changed")).toBeVisible();
    expect(fetch.mock.calls[2][0]).toBe(
      "/qwenpaw-mcp/management?agent_id=agent-b",
    );
  });
});
