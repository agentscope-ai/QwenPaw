// @vitest-environment jsdom
import React from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { Button, Form, Input, Tooltip } from "antd";
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import {
  harnessRegistry,
  type HarnessBackendDescriptor,
  type HarnessSettingsProps,
} from "@/plugins/harnesses";
import { harnessApi } from "@/api/modules/harness";
import HarnessSettingsPage from "@/pages/SettingsCenter/HarnessSettingsPage";
import { renderWithProviders } from "@/test/common_setup";
import { AgentBackendFields } from "./AgentBackendFields";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

const owners = ["first-owner", "second-owner"];
let rows: HarnessBackendDescriptor[] = [];
let currentForm: ReturnType<typeof Form.useForm>[0];
const originalHost = Object.getOwnPropertyDescriptor(window, "QwenPaw");
const vendorFetch = vi.fn();
let vendorSettings: Record<string, React.ComponentType<HarnessSettingsProps>>;

beforeAll(async () => {
  Object.defineProperty(window, "QwenPaw", {
    configurable: true,
    value: {
      host: {
        React,
        antd: {
          Button,
          Input,
          Tooltip,
          App: {
            useApp: () => ({ message: { success: vi.fn(), error: vi.fn() } }),
          },
        },
        fetch: vendorFetch,
        useLocale: () => "en",
        useSelectedAgent: () => ({ id: "test-agent" }),
      },
    },
  });
  // Load the real plugin modules without adding their separate TS projects to
  // the Console production type-check graph. Vitest resolves the public SDK.
  const modules = import.meta.glob<{
    Settings: React.ComponentType<HarnessSettingsProps>;
  }>("../../../../../../plugins/harness/*/frontend/src/Settings.tsx");
  const [codex, qoder, claude] = await Promise.all([
    modules[
      "../../../../../../plugins/harness/codex/frontend/src/Settings.tsx"
    ](),
    modules[
      "../../../../../../plugins/harness/qoder/frontend/src/Settings.tsx"
    ](),
    modules[
      "../../../../../../plugins/harness/claude-agent/frontend/src/Settings.tsx"
    ](),
  ]);
  vendorSettings = {
    codex: codex.Settings,
    qoder: qoder.Settings,
    "claude-agent": claude.Settings,
  };
});

afterAll(() => {
  if (originalHost) Object.defineProperty(window, "QwenPaw", originalHost);
  else Reflect.deleteProperty(window, "QwenPaw");
});

function descriptor(
  id: string,
  pluginId: string,
  status: HarnessBackendDescriptor["status"] = "available",
): HarnessBackendDescriptor {
  return {
    id,
    label: id,
    plugin_id: pluginId,
    status,
    capabilities: {},
    config_fields: [],
  };
}

function BackendForm({
  backend = "qwenpaw",
  settings = {},
}: {
  backend?: string;
  settings?: Record<string, unknown>;
}) {
  const [form] = Form.useForm();
  currentForm = form;
  return (
    <Form form={form} initialValues={{ backend, backend_settings: settings }}>
      <AgentBackendFields form={form} open />
    </Form>
  );
}

describe("AgentBackendFields", () => {
  beforeEach(() => {
    vendorFetch
      .mockReset()
      .mockImplementation(
        async (path: string) =>
          new Response(
            JSON.stringify(
              path.endsWith("/login")
                ? { type: "external", loginId: "local" }
                : { installed: true, authenticated: false, account: null },
            ),
            { headers: { "Content-Type": "application/json" } },
          ),
      );
    rows = [];
    harnessRegistry.syncCatalog([]);
    owners.forEach((owner) => harnessRegistry.disposeAll(owner));
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ backends: rows }), {
          headers: { "Content-Type": "application/json" },
        }),
    );
  });

  afterEach(() => {
    owners.forEach((owner) => harnessRegistry.disposeAll(owner));
    harnessRegistry.syncCatalog([]);
    vi.restoreAllMocks();
  });

  it("offers one management link without probing absent vendors", async () => {
    renderWithProviders(<BackendForm />);

    expect(screen.getByText("agent.backend.nativeTitle")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: /harnessSettings.installedHarness/ }),
    );
    const manage = screen.getByRole("link");
    expect(manage).toHaveAccessibleName("harnessSettings.manage");
    expect(manage).toHaveAttribute("href", "/settings/harness");
    expect(manage).toHaveAttribute("target", "_blank");
    expect(screen.queryByText("Codex")).not.toBeInTheDocument();
    expect(screen.queryByText("Qoder")).not.toBeInTheDocument();
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(
      vi
        .mocked(globalThis.fetch)
        .mock.calls.every(([url]) => !String(url).includes("/harnesses/")),
    ).toBe(true);
    expect(vendorFetch).not.toHaveBeenCalled();
    expect(currentForm.getFieldValue("backend")).toBe("qwenpaw");
  });

  it.each(["missing", "disabled", "failed"] as const)(
    "keeps the identity and settings of a saved %s backend",
    async (state) => {
      if (state !== "missing") {
        rows = [descriptor("retired", "first-owner", state)];
        harnessRegistry.syncCatalog(rows);
      }
      const settings = { model: "saved-model", binary: "/saved/path" };
      renderWithProviders(
        <BackendForm backend="retired" settings={settings} />,
      );

      expect(await screen.findByRole("status")).toHaveTextContent("retired");
      expect(screen.getByRole("status")).toHaveTextContent(
        `agent.backend.states.${state}`,
      );
      expect(currentForm.getFieldValue("backend")).toBe("retired");
      expect(currentForm.getFieldValue("backend_settings")).toEqual(settings);
    },
  );

  it("renders and writes settings only for the selected active owner", async () => {
    rows = [
      descriptor("first", "first-owner"),
      descriptor("second", "second-owner"),
    ];
    harnessRegistry.syncCatalog(rows);
    const first = vi.fn(() => React.createElement("p", {}, "first settings"));
    const second = vi.fn((props: HarnessSettingsProps) =>
      React.createElement(
        "button",
        {
          onClick: () =>
            props.onChange({ ...props.value, model: "second-model" }),
        },
        "second settings",
      ),
    );
    harnessRegistry.register("first-owner", {
      backendId: "first",
      SettingsComponent: first,
    });
    harnessRegistry.register("second-owner", {
      backendId: "second",
      SettingsComponent: second,
    });

    renderWithProviders(
      <BackendForm backend="second" settings={{ preserved: true }} />,
    );
    fireEvent.click(await screen.findByText("second settings"));
    expect(screen.queryByText("first settings")).not.toBeInTheDocument();
    expect(first).not.toHaveBeenCalled();
    expect(currentForm.getFieldValue("backend_settings")).toEqual({
      preserved: true,
      model: "second-model",
    });

    act(() => {
      rows = [rows[0], descriptor("second", "second-owner", "disabled")];
      harnessRegistry.syncCatalog(rows);
    });
    expect(screen.queryByText("second settings")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "agent.backend.states.disabled",
    );
    expect(currentForm.getFieldValue("backend")).toBe("second");
  });

  it.each([
    ["chat-level", { session_handoff: true }, {}, false],
    ["an older default", { session_handoff: true }, { model: "old" }, true],
    ["Agent-only", {}, {}, true],
  ])(
    "offers the Agent model and effort only where chats cannot replace them: %s",
    async (_, managed, settings, shown) => {
      const capabilities = {
        model_selection: true,
        reasoning_effort: true,
        ...managed,
      };
      rows = [{ ...descriptor("external", "first-owner"), capabilities }];
      harnessRegistry.syncCatalog(rows);
      harnessRegistry.register("first-owner", {
        backendId: "external",
        SettingsComponent: () => null,
      });
      renderWithProviders(
        <BackendForm backend="external" settings={settings} />,
      );
      expect(
        await screen.findByRole("link", { name: "harnessSettings.manage" }),
      ).toBeVisible();
      const fields = [
        screen.queryByLabelText("agent.backend.model"),
        screen.queryByLabelText("agent.backend.reasoningEffort"),
      ];
      expect(fields.map(Boolean)).toEqual([shown, shown]);
      expect(currentForm.getFieldValue("backend_settings")).toEqual(settings);
    },
  );

  it("submits edits to both backends after switching the default there and back", async () => {
    rows = [descriptor("codex", "first-owner")];
    harnessRegistry.syncCatalog(rows);
    harnessRegistry.register("first-owner", {
      backendId: "codex",
      SettingsComponent: ({ value, onChange }) => (
        <button onClick={() => onChange({ ...value, binary: "/opt/codex" })}>
          Executable {String(value.binary)}
        </button>
      ),
    });
    renderWithProviders(<BackendForm settings={{ native: true }} />);
    const press = (name: RegExp) =>
      fireEvent.click(screen.getByRole("button", { name }));
    press(/harnessSettings.installedHarness/);
    press(/^codex$/);
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "/settings/harness?harness=codex",
    );
    press(/Executable/);
    press(/agent.backend.nativeTitle/);
    expect(screen.queryByRole("button", { name: /Executable/ })).toBeNull();
    expect(await currentForm.validateFields()).toEqual({
      backend: "qwenpaw",
      backend_settings: { native: true },
      other_backend_settings: { codex: { binary: "/opt/codex" } },
    });

    press(/harnessSettings.installedHarness/);
    press(/^codex$/);
    expect(
      screen.getByRole("button", { name: "Executable /opt/codex" }),
    ).toBeVisible();
  });

  it.each([true, false])(
    "shows the shared Claude settings and CLI account controls (signed in: %s)",
    async (signedIn) => {
      const Settings = vendorSettings["claude-agent"];
      vendorFetch.mockImplementation(
        async () =>
          new Response(
            JSON.stringify({
              installed: true,
              authenticated: signedIn,
              runtime_path: "/sdk/claude",
              runtime_source: "bundled",
              account: signedIn ? { email: "user@example.org" } : null,
              capabilities: {
                qwenpaw_mcp_projection: true,
                mcp_tool_allowlist: true,
              },
            }),
          ),
      );
      renderWithProviders(
        <Settings
          backendId="claude-agent"
          value={{}}
          onChange={vi.fn()}
          open
        />,
      );
      const path = await screen.findByText("/sdk/claude");
      expect(screen.getByText(/proprietary Claude Code CLI/)).toBeVisible();
      expect(
        screen.getByRole("link", { name: "Anthropic terms" }),
      ).toHaveAttribute(
        "href",
        "https://code.claude.com/docs/en/legal-and-compliance",
      );
      expect(path).toBeVisible();
      expect(
        screen.getByText(/Claude Code detected · Bundled with SDK/),
      ).toBeVisible();
      expect(screen.getByText("QwenPaw capabilities")).toBeVisible();
      expect(screen.getByText("Tool allowlist supported")).toBeVisible();
      expect(
        screen.getByText(signedIn ? /user@example.org/ : "Not connected"),
      ).toBeVisible();
      if (signedIn) {
        expect(
          screen.queryByRole("button", { name: "View sign-in steps" }),
        ).toBeNull();
      } else {
        fireEvent.click(
          screen.getByRole("button", { name: "View sign-in steps" }),
        );
        expect(screen.getByText(/claude auth login/)).toBeVisible();
      }
      expect(vendorFetch.mock.calls.map(([path]) => path)).toEqual([
        "/harnesses/claude-agent/status",
      ]);
    },
  );

  it.each([
    ["codex", "Codex executable", "Connect with ChatGPT"],
    ["qoder", "Qoder executable", "Connect to Qoder"],
  ])(
    "passes saved and edited %s settings to its real status and login requests",
    async (backend, binaryLabel, loginLabel) => {
      rows = [descriptor(backend, "first-owner")];
      harnessRegistry.syncCatalog(rows);
      harnessRegistry.register("first-owner", {
        backendId: backend,
        SettingsComponent: vendorSettings[backend],
      });
      vi.spyOn(window, "open").mockReturnValue(null);
      const saved = { binary: `/saved/${backend}`, model: "saved-model" };
      renderWithProviders(<BackendForm backend={backend} settings={saved} />);

      const connect = await screen.findByRole("button", { name: loginLabel });
      await waitFor(() => expect(connect).toBeEnabled());
      expect(vendorFetch).toHaveBeenCalledWith(`/harnesses/${backend}/status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: saved, device_code: false }),
        signal: expect.any(AbortSignal),
      });
      const edited = { ...saved, binary: `/custom/${backend}` };
      const binaryInput = screen.getByRole("textbox", { name: binaryLabel });
      expect(binaryInput).toBeVisible();
      fireEvent.change(binaryInput, {
        target: { value: edited.binary },
      });
      expect(currentForm.getFieldValue("backend_settings")).toEqual(edited);
      fireEvent.click(screen.getByRole("button", { name: "Detect" }));
      await waitFor(() =>
        expect(vendorFetch).toHaveBeenLastCalledWith(
          `/harnesses/${backend}/status`,
          expect.objectContaining({
            body: JSON.stringify({ settings: edited, device_code: false }),
          }),
        ),
      );
      await waitFor(() => expect(connect).toBeEnabled());
      fireEvent.click(connect);
      await waitFor(() =>
        expect(vendorFetch).toHaveBeenCalledWith(
          `/harnesses/${backend}/login`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ settings: edited, device_code: false }),
            signal: expect.any(AbortSignal),
          },
        ),
      );
    },
  );

  it("detects and connects without a device executable that was just cleared", async () => {
    const field = {
      name: "binary",
      type: "text" as const,
      label: "Binary",
      required: false,
    };
    rows = [{ ...descriptor("codex", "first-owner"), config_fields: [field] }];
    harnessRegistry.syncCatalog(rows);
    harnessRegistry.register("first-owner", {
      backendId: "codex",
      SettingsComponent: vendorSettings.codex,
    });
    vi.spyOn(harnessApi, "deviceSettings").mockResolvedValue({
      fields: [field],
      settings: { binary: "/saved/codex", other: "kept" },
    });
    const save = vi.spyOn(harnessApi, "saveDeviceSettings");
    vi.spyOn(window, "open").mockReturnValue(null);
    renderWithProviders(<HarnessSettingsPage />);

    const input = await screen.findByRole("textbox");
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.blur(input);
    const body = JSON.stringify({
      settings: { binary: null, other: "kept" },
      device_code: false,
      device_preview: true,
    });
    const sent = (action: string) =>
      waitFor(() =>
        expect(vendorFetch).toHaveBeenLastCalledWith(
          `/harnesses/codex/${action}`,
          expect.objectContaining({ body }),
        ),
      );
    fireEvent.click(screen.getByRole("button", { name: "Detect" }));
    await sent("status");
    const connect = screen.getByRole("button", {
      name: "Connect with ChatGPT",
    });
    await waitFor(() => expect(connect).toBeEnabled());
    fireEvent.click(connect);
    await sent("login");
    expect(save).not.toHaveBeenCalled();
  });
});
