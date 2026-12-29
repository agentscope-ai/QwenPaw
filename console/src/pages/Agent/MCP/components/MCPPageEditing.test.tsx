import { useVoiceTranscription } from "@/pages/Settings/VoiceTranscription/useVoiceTranscription";
import {
  renderHook,
  waitFor,
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import type { MCPClientInfo } from "@/api/types";
import MCPPage from "../index";
import { connectionDraft, prepareEdit } from "./connectionValue";

let refresh: () => Promise<void>;
vi.mock("../useMCP", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../useMCP")>();
  return {
    ...actual,
    useMCP: (...args: Parameters<typeof actual.useMCP>) => {
      const workspace = actual.useMCP(...args);
      refresh = workspace.refreshClients;
      return workspace;
    },
  };
});

const confirm = vi.hoisted(() => vi.fn());
const { api, agent, t, error } = vi.hoisted(() => ({
  api: {
    listMCPClients: vi.fn(),
    updateMCPClient: vi.fn(),
    getMCPClient: vi.fn(),
    admission: vi.fn(),
    listChannelTypes: vi.fn(async () => ["console"]),
    listMCPTools: vi.fn(async () => []),
    listMCPAccessPrincipals: vi.fn(async () => []),
    getMCPPolicy: vi.fn(async () => ({
      default_effect: "deny",
      client_overrides: [],
      tool_defaults: [],
      tool_overrides: [],
      unmanaged_rules_count: 0,
    })),
  },
  agent: { selectedAgent: "a", agents: [{ id: "a", backend: "qwenpaw" }] },
  t: (key: string) => key,
  error: vi.fn(),
}));
vi.mock("@/api/request", () => ({ request: api.admission }));
vi.mock("@/api", () => ({ default: api }));
vi.mock("@/stores/agentStore", () => ({
  useAgentStore: Object.assign(() => agent, {
    getState: () => agent,
    subscribe: () => () => {},
  }),
}));
vi.mock("react-i18next", async (actual) => ({
  ...(await actual()),
  useTranslation: () => ({ t }),
}));
vi.mock("@agentscope-ai/design", async () => vi.importActual("antd"));
vi.mock("@/hooks/useAppMessage", () => {
  const feedback = { message: { destroy: vi.fn(), error }, modal: { confirm } };
  return { useAppMessage: () => feedback };
});

vi.mock("./MCPOAuthSection", () => ({ MCPOAuthSection: () => null }));

const client: MCPClientInfo = {
  key: "filesystem",
  name: "Filesystem",
  description: "",
  enabled: false,
  transport: "stdio",
  url: "",
  headers: {},
  command: "node",
  args: [],
  env: {},
  cwd: "",
  http_timeout: null,
  tools: null,
  oauth_status: null,
  access_summary: { default_effect: "deny", overrides_count: 0 },
};

vi.mock("@/plugins/PluginContext", () => ({
  usePlugins: () => ({ loading: false }),
}));
vi.mock("@/plugins/usePluginLoader", () => ({ ensureFrontendPlugin: vi.fn() }));
vi.mock("@/components/PageShell", () => ({
  CollectionPageShell: ({ children }: React.PropsWithChildren) => (
    <>{children}</>
  ),
}));
vi.mock("@/components/PageHeader", () => ({ PageHeader: () => null }));

const gate = {
  status: "active",
  available: true,
  enabled: true,
  installed: true,
  id: "qwenpaw-mcp",
  diagnostics: [],
};
const tick = () =>
  act(async () => {
    vi.advanceTimersByTime(1250);
  });
afterEach(() => {
  vi.useRealTimers();
  localStorage.removeItem("qwenpaw.mcp.view");
  window.dispatchEvent(new Event("qwenpaw:auth-changed"));
});

async function open(enabled: boolean, initial: Partial<MCPClientInfo> = {}) {
  const stored = { ...client, ...initial, enabled };
  agent.selectedAgent = "a";
  api.admission
    .mockReset()
    .mockImplementation(async (url: string) =>
      url.startsWith("/qwenpaw-mcp/management")
        ? { workspace_id: "a", plugin_id: gate.id }
        : gate,
    );
  api.listMCPClients
    .mockReset()
    .mockImplementation(async () => [{ ...stored }]);
  api.getMCPClient.mockReset().mockImplementation(async () => ({ ...stored }));
  api.updateMCPClient.mockReset().mockImplementation(async (_key, body) => {
    if (body.name === "Existing")
      throw Object.assign(
        new Error(
          JSON.stringify({
            detail:
              "MCP client name 'Existing' already exists for MCP client 'other'.",
          }),
        ),
        { status: 400 },
      );
    return { ...Object.assign(stored, body) };
  });
  let go!: ReturnType<typeof useNavigate>;
  function Host() {
    go = useNavigate();
    return (
      <Routes>
        <Route
          path="/settings/mcp"
          element={<MCPPage managementAvailable managementMounted />}
        />
        <Route path="/" element={null} />
      </Routes>
    );
  }
  render(
    <MemoryRouter initialEntries={["/", "/settings/mcp"]}>
      <Host />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByText("Filesystem"));
  const name = await screen.findByLabelText("mcp.form.name");
  vi.useFakeTimers();
  return {
    stored,
    name,
    move: (delta: number) =>
      act(async () => {
        await go(delta);
      }),
  };
}

it.each([
  "card",
  "list",
  "disabled",
  "forbidden",
  "removed",
  "superseded",
  "late grant",
  "late denial",
  "own disable",
  "no source",
])(
  "rechecks admission without dropping an authorized edit (%s)",
  async (mode) => {
    localStorage.setItem("qwenpaw.mcp.view", mode === "list" ? "list" : "card");
    const { name } = await open(true);
    fireEvent.change(name, { target: { value: "Draft" } });
    if (mode === "forbidden")
      api.admission.mockRejectedValueOnce({ status: 403 });
    if (mode === "disabled" || mode === "own disable")
      api.admission.mockResolvedValueOnce({
        ...gate,
        status: "disabled",
        enabled: false,
      });
    if (mode === "removed") api.listMCPClients.mockResolvedValue([]);
    const notify = (pluginId: string) =>
      window.dispatchEvent(
        new CustomEvent("qwenpaw:plugins-changed", {
          detail: { pluginId, reason: "enabled" },
        }),
      );
    if (mode === "removed") {
      await act(async () => refresh());
      expect(screen.queryByText(client.name)).toBeNull();
    } else if (mode.startsWith("late")) {
      let resolveCheck!: () => void;
      api.admission.mockReturnValueOnce(
        new Promise((resolve, reject) => {
          resolveCheck = () =>
            mode === "late grant" ? resolve(gate) : reject({ status: 403 });
        }),
      );
      await act(async () => {
        notify("other");
      });
      await tick();
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue("Draft");
      expect(api.updateMCPClient).not.toHaveBeenCalled();
      await act(async () => resolveCheck());
    } else if (mode === "superseded") {
      let release!: () => void;
      api.admission.mockReturnValueOnce(
        new Promise((resolve) => {
          release = () => resolve(gate);
        }),
      );
      await act(async () => {
        notify("other");
      });
      api.admission.mockResolvedValueOnce({
        ...gate,
        status: "disabled",
        enabled: false,
      });
      await act(async () => {
        notify(gate.id);
      });
      await act(async () => release());
    } else {
      await act(async () => {
        if (mode === "no source")
          window.dispatchEvent(new Event("qwenpaw:plugins-changed"));
        else notify(mode === "own disable" ? gate.id : "other");
      });
    }
    await tick();
    if (mode === "card" || mode === "list" || mode === "late grant") {
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue("Draft");
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, { name: "Draft" }],
      ]);
    } else {
      expect(screen.queryByLabelText("mcp.form.name")).toBeNull();
      expect(api.updateMCPClient).not.toHaveBeenCalled();
    }
  },
);

it.each(["debounce", "pending", "queued", "other agent"])(
  "reports a missing client once to the departing editor's agent (%s)",
  async (mode) => {
    const { name, move } = await open(false);
    let reject!: (reason: unknown) => void;
    api.updateMCPClient.mockReturnValueOnce(
      new Promise((_, fail) => {
        reject = fail;
      }),
    );
    error.mockClear();
    fireEvent.change(name, { target: { value: "Unsaved" } });
    if (mode !== "debounce") await tick();
    if (mode === "queued")
      fireEvent.change(name, { target: { value: "Next" } });
    await move(-1);
    await tick();
    expect(api.updateMCPClient).toHaveBeenCalledWith(client.key, {
      name: "Unsaved",
    });
    if (mode === "other agent") agent.selectedAgent = "b";
    await act(async () => reject({ status: 404 }));
    await tick();
    expect(api.updateMCPClient).toHaveBeenCalledTimes(1);
    expect(error.mock.calls).toEqual(
      mode === "other agent" ? [] : [["mcp.updateError"]],
    );
  },
);

it.each([
  "enable",
  "disable",
  "dismiss",
  "back",
  "retry",
  "revoke",
  "already applied",
  "leave during correction",
  "withdraw",
  "omit",
  "back off",
  "agent changed",
  "plugin denied",
  "double",
  "422 then conflict",
  "rate limited",
  "missing on read",
  "missing on write",
  "leave before denial",
  "leave before missing",
  "late policy",
  "late tools",
  "late temporary failure",
  "late replacement",
])(
  "offers an explicit decision after correcting a rejected switch edit (%s)",
  async (mode) => {
    const target =
      mode === "enable" || mode === "back" || mode === "missing on read";
    const { stored, move } = await open(!target);
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    const input = screen.getByLabelText("JSON");
    const update = (name: string) =>
      fireEvent.change(input, {
        target: { value: JSON.stringify({ ...client, name, enabled: target }) },
      });
    if (mode === "422 then conflict") {
      api.updateMCPClient.mockRejectedValueOnce(
        Object.assign(
          new Error(JSON.stringify({ detail: [{ loc: ["body", "args"] }] })),
          { status: 422 },
        ),
      );
      fireEvent.change(input, {
        target: {
          value: JSON.stringify({
            ...client,
            name: "Valid",
            args: "bad",
            enabled: target,
          }),
        },
      });
      await tick();
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, { name: "Valid", args: "bad", enabled: target }],
      ]);
      api.updateMCPClient.mockClear();
    }
    if (mode === "rate limited")
      api.updateMCPClient.mockRejectedValueOnce({ status: 429 });
    update("Existing");
    await tick();
    let finish!: () => void;
    if (mode === "leave during correction") {
      api.updateMCPClient.mockImplementationOnce(
        (_key, body) =>
          new Promise((resolve) => {
            finish = () => resolve({ ...Object.assign(stored, body) });
          }),
      );
    }
    update("Valid");
    if (mode === "leave during correction") {
      await tick();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      await move(-1);
      await act(async () => finish());
      await move(1);
    } else if (mode === "withdraw" || mode === "omit") {
      await tick();
      fireEvent.change(input, {
        target: {
          value: JSON.stringify({
            ...client,
            name: "Valid",
            enabled: mode === "omit" ? undefined : !target,
          }),
        },
      });
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await tick();
      expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      return;
    } else if (mode === "back" || mode === "back off") {
      await move(-1);
      await tick();
      await move(1);
    } else
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await tick();
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, { name: "Existing", enabled: target }],
      [client.key, { name: "Valid" }],
    ]);
    expect(stored.enabled).toBe(!target);
    const dialog = () =>
      within(
        screen
          .getByText("mcp.keepSwitch")
          .closest('[role="alert"]') as HTMLElement,
      );
    expect(dialog().getByText("mcp.switchNotApplied")).toBeVisible();
    const apply = () =>
      fireEvent.click(
        dialog().getByRole("button", {
          name: target ? "common.enable" : "common.disable",
        }),
      );
    if (mode.startsWith("late ")) {
      const read = mode === "late tools" ? api.listMCPTools : api.getMCPPolicy;
      read.mockClear().mockImplementationOnce(
        () =>
          new Promise<never>((_, reject) => {
            finish = () =>
              reject({ status: mode === "late temporary failure" ? 503 : 404 });
          }),
      );
      fireEvent.click(
        screen.getByRole("button", { name: "Valid · common.actions" }),
      );
      await tick();
      fireEvent.click(screen.getByText("mcp.tools"));
      await tick();
      expect(read).toHaveBeenCalledTimes(1);
      await move(-1);
      if (mode === "late replacement") {
        api.listMCPClients.mockResolvedValueOnce([]);
        await move(1);
        await tick();
        await move(-1);
        stored.name = "Replacement";
      }
      await move(1);
      await tick();
      if (mode === "late replacement") {
        expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
        fireEvent.click(screen.getByText("Replacement"));
        await tick();
        fireEvent.click(
          screen.getByRole("button", { name: "common.advancedSettings" }),
        );
        const json = screen.getByLabelText("JSON");
        for (const name of ["Existing", "Corrected"]) {
          fireEvent.change(json, {
            target: {
              value: JSON.stringify({ ...stored, name, enabled: target }),
            },
          });
          await tick();
        }
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        await tick();
        expect(stored.name).toBe("Corrected");
      }
      expect(dialog().getByText("mcp.switchNotApplied")).toBeVisible();
      const attempts = api.updateMCPClient.mock.calls.length;
      await act(async () => finish());
      await tick();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(attempts);
      if (mode === "late temporary failure" || mode === "late replacement") {
        apply();
        await tick();
        expect(api.updateMCPClient).toHaveBeenLastCalledWith(client.key, {
          enabled: target,
        });
        expect(stored.enabled).toBe(target);
      } else {
        expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
        expect(stored.enabled).toBe(!target);
      }
      return;
    }
    if (mode === "leave before denial" || mode === "leave before missing") {
      api.getMCPClient.mockReturnValueOnce(
        new Promise((_, reject) => {
          finish = () =>
            reject({ status: mode === "leave before denial" ? 403 : 404 });
        }),
      );
      apply();
      await move(-1);
      await act(async () => finish());
      Object.assign(stored, { name: "Replacement" });
      await move(1);
      await tick();
      expect(screen.getByText("Replacement")).toBeInTheDocument();
      expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      return;
    }
    if (mode.startsWith("missing on")) {
      const missing = { status: 404 };
      const writing = mode === "missing on write";
      (writing ? api.updateMCPClient : api.getMCPClient).mockRejectedValueOnce(
        missing,
      );
      apply();
      await tick();
      expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
      expect(screen.queryByText("Valid")).toBeNull();
      Object.assign(stored, { name: "Replacement" });
      await move(-1);
      await move(1);
      await tick();
      fireEvent.click(screen.getByText("Replacement"));
      await tick();
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue("Replacement");
      expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(writing ? 3 : 2);
      expect(stored.enabled).toBe(!target);
      return;
    }
    if (mode === "agent changed" || mode === "plugin denied") {
      api.getMCPClient.mockReturnValueOnce(
        new Promise((resolve) => {
          finish = () => resolve(stored);
        }),
      );
      apply();
      if (mode === "agent changed") agent.selectedAgent = "b";
      else {
        api.admission.mockRejectedValueOnce({ status: 403 });
        await act(async () => {
          window.dispatchEvent(
            new CustomEvent("qwenpaw:plugins-changed", {
              detail: { pluginId: "other" },
            }),
          );
        });
      }
      await act(async () => finish());
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      return;
    }
    if (mode === "dismiss") fireEvent.click(screen.getByText("mcp.keepSwitch"));
    else {
      if (mode === "retry") {
        api.getMCPClient.mockRejectedValueOnce({ status: 503 });
        apply();
        await tick();
        expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      }
      if (mode === "already applied") stored.enabled = target;
      if (mode === "revoke")
        api.getMCPClient.mockRejectedValueOnce({ status: 403 });
      if (mode === "double") {
        api.getMCPClient.mockReturnValueOnce(
          new Promise((resolve) => {
            finish = () => resolve(stored);
          }),
        );
        apply();
        apply();
        await act(async () => finish());
      } else apply();
    }
    await tick();
    expect(screen.queryByText("mcp.keepSwitch")).toBeNull();
    expect(stored.enabled).toBe(
      ["revoke", "dismiss"].includes(mode) ? !target : target,
    );
    if (["dismiss", "revoke", "already applied"].includes(mode))
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
    else
      expect(api.updateMCPClient.mock.calls.slice(2)).toEqual([
        [client.key, { enabled: target }],
      ]);
  },
);

it.each(["install", "enable", "denied", "switch"])(
  "holds an MCP edit during a real Whisper notice (%s)",
  async (mode) => {
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => {
      finish = resolve;
    });
    vi.stubGlobal("BroadcastChannel", undefined);
    Object.assign(api, {
      getAudioMode: async () => ({ audio_mode: "auto" }),
      getTranscriptionProviderType: async () => ({
        transcription_provider_type: "local_whisper",
      }),
      getTranscriptionProviders: async () => ({ providers: [] }),
      getTranscriptionModel: async () => ({ transcription_model: "demo" }),
      getLocalWhisperStatus: async () => ({
        state: mode === "install" ? "missing" : "disabled",
      }),
      enableLocalWhisper: () => pending,
      installLocalWhisper: () => pending,
    });
    try {
      const voice = renderHook(() => useVoiceTranscription());
      await waitFor(() => expect(voice.result.current.ready).toBe(true));
      let operation!: Promise<void>;
      act(() => {
        operation =
          mode === "install"
            ? voice.result.current.installLocalWhisper()
            : voice.result.current.enableLocalWhisper();
      });
      voice.unmount();
      localStorage.setItem(
        "qwenpaw.mcp.view",
        mode === "enable" ? "list" : "card",
      );
      const { name } = await open(true);
      fireEvent.change(name, { target: { value: "Draft" } });
      let decide!: () => void;
      api.admission.mockReturnValueOnce(
        new Promise((resolve, reject) => {
          decide = () =>
            mode === "denied" ? reject({ status: 403 }) : resolve(gate);
        }),
      );
      await act(async () => {
        finish();
        await operation;
      });
      await tick();
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue("Draft");
      expect(api.updateMCPClient).not.toHaveBeenCalled();
      if (mode === "switch") agent.selectedAgent = "b";
      await act(async () => decide());
      await tick();
      expect(api.updateMCPClient.mock.calls).toEqual(
        mode === "switch" || mode === "denied"
          ? []
          : [[client.key, { name: "Draft" }]],
      );
    } finally {
      agent.selectedAgent = "a";
      vi.unstubAllGlobals();
    }
  },
);

it.each([
  "HTTP",
  "SSE",
  "remote",
  "advanced",
  "pending",
  "rejected",
  "lost",
  "debounced",
])(
  "reopens the persisted MCP endpoint after a round trip (%s)",
  async (mode) => {
    const url = "https://example.invalid/mcp";
    const remote = mode === "remote";
    const localFields = {
      command: "node",
      args: ["demo.js"],
      cwd: "demo",
      env: { LANG: "en" },
    };
    const remoteFields = {
      url,
      headers: { "X-Region": "east" },
      http_timeout: 17,
    };
    const { stored, move } = await open(
      false,
      remote
        ? { transport: "streamable_http", command: "", ...remoteFields }
        : localFields,
    );
    let release!: () => void;
    const first = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.updateMCPClient.mockImplementation(async (_key, body) => {
      const initial = api.updateMCPClient.mock.calls.length === 1;
      if (initial && mode === "rejected")
        throw Object.assign(new Error("invalid"), { status: 422 });
      Object.assign(stored, body);
      Object.assign(
        stored,
        stored.transport === "stdio"
          ? { url: "", headers: {}, http_timeout: null }
          : { command: "", args: [], cwd: "", env: {} },
      );
      if (initial && mode === "pending") await first;
      if (initial && mode === "lost") throw new Error("no receipt");
      return { ...stored };
    });
    const fill = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    const select = (label: string) => fireEvent.click(screen.getByText(label));
    if (mode === "advanced") {
      select("common.advancedSettings");
      const original = (screen.getByLabelText("JSON") as HTMLTextAreaElement)
        .value;
      fill(
        "JSON",
        JSON.stringify({
          ...JSON.parse(original),
          transport: "streamable_http",
          ...remoteFields,
        }),
      );
      await tick();
      fill("JSON", original);
    } else {
      select(remote ? "Stdio" : mode === "SSE" ? "SSE" : "HTTP");
      fill(remote ? "mcp.form.command" : "mcp.form.url", remote ? "node" : url);
      if (mode !== "debounced") await tick();
      select(remote ? "HTTP" : "Stdio");
      if (mode === "SSE") fill("mcp.form.command", "new-node");
    }
    await tick();
    if (mode === "pending") {
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
      await move(-1);
      await act(async () => release());
      await tick();
    } else {
      if (mode === "advanced")
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await tick();
      await move(-1);
    }
    await move(1);
    await tick();
    fireEvent.click(screen.getByText(client.name));
    await tick();
    select("common.advancedSettings");
    const reopened = JSON.parse(
      (screen.getByLabelText("JSON") as HTMLTextAreaElement).value,
    );
    expect(reopened).toMatchObject(
      remote
        ? { transport: "streamable_http", ...remoteFields }
        : {
            transport: "stdio",
            ...localFields,
            command: mode === "SSE" ? "new-node" : "node",
          },
    );
    const calls = api.updateMCPClient.mock.calls.map((call) => call[1]);
    expect(calls).toHaveLength(
      mode === "debounced" ? 0 : mode === "rejected" ? 1 : 2,
    );
    for (const body of calls) expect(body).not.toHaveProperty("enabled");
  },
);

it("preserves empty and multiline arguments when editing a stdio port", async () => {
  const args = ["--label", "", "--message", "one\ntwo", "--port", "7777"];
  const expected = [...args.slice(0, -1), "7778"];
  const { stored, move } = await open(false, { args });
  const preview = screen.getByLabelText(/acp.args/);
  expect(preview).toHaveAttribute("readonly");
  expect(preview).toHaveValue(JSON.stringify(args));
  fireEvent.click(screen.getByText("common.advancedSettings"));
  const json = screen.getByLabelText("JSON") as HTMLTextAreaElement;
  fireEvent.change(json, {
    target: { value: json.value.replace("7777", "7778") },
  });
  fireEvent.click(screen.getByRole("button", { name: "common.close" }));
  await tick();
  expect(api.updateMCPClient.mock.calls).toEqual([
    [client.key, { args: expected }],
  ]);
  expect(stored.args).toEqual(expected);
  await move(-1);
  await move(1);
  await tick();
  fireEvent.click(screen.getByText("Filesystem"));
  await tick();
  expect(screen.getByLabelText(/acp.args/)).toHaveValue(
    JSON.stringify(expected),
  );
});

it("requires replacement of a discarded endpoint's masked bindings before writing", async () => {
  const { stored } = await open(false, { env: { DEMO: "********" } });
  fireEvent.click(screen.getByText("HTTP"));
  fireEvent.change(screen.getByLabelText("mcp.form.url"), {
    target: { value: "https://example.invalid" },
  });
  await tick();
  stored.command = "";
  stored.env = {};
  fireEvent.click(screen.getByText("Stdio"));
  await tick();
  expect(screen.getByText("mcp.maskedFieldHint")).toBeVisible();
  expect(api.updateMCPClient).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText("common.advancedSettings"));
  const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
  fireEvent.change(box, {
    target: {
      value: JSON.stringify({ ...JSON.parse(box.value), env: { LANG: "en" } }),
    },
  });
  await tick();
  expect(api.updateMCPClient.mock.calls).toEqual([
    [
      client.key,
      { transport: "streamable_http", url: "https://example.invalid" },
    ],
    [client.key, { transport: "stdio", command: "node", env: { LANG: "en" } }],
  ]);
});

it.each([
  "miss",
  "landed",
  "rejected",
  "read failed",
  "incomplete",
  "pending back",
  "back",
  "newer",
  "changed agent",
  "denied",
  "unrelated",
  "advanced",
  "missing",
])(
  "verifies the active endpoint after a failed transport write (%s)",
  async (mode) => {
    const { stored, move, name } = await open(false);
    const url = "https://example.invalid/mcp";
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.updateMCPClient.mockImplementationOnce(async (_key, body) => {
      if (mode === "pending back") await held;
      if (mode === "landed") Object.assign(stored, body, { command: "" });
      throw Object.assign(new Error("failed"), {
        status: mode === "rejected" ? 422 : 503,
      });
    });
    const select = (label: string) => fireEvent.click(screen.getByText(label));
    const change = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    select("HTTP");
    change("mcp.form.url", url);
    await tick();
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, { transport: "streamable_http", url }],
    ]);
    if (mode === "unrelated") {
      fireEvent.change(name, { target: { value: "Changed" } });
      await tick();
      expect(api.updateMCPClient.mock.calls[1]).toEqual([
        client.key,
        { name: "Changed" },
      ]);
      return;
    }
    if (mode === "read failed" || mode === "denied")
      api.getMCPClient.mockRejectedValueOnce({
        status: mode === "denied" ? 403 : 503,
      });
    if (mode === "incomplete")
      api.getMCPClient.mockResolvedValueOnce({ ...stored, args: null });
    if (mode === "missing")
      api.getMCPClient.mockResolvedValueOnce({ ...stored, key: "other" });
    if (mode === "newer" || mode === "changed agent")
      api.getMCPClient.mockImplementationOnce(async () => {
        await held;
        return { ...stored };
      });
    if (mode === "advanced") {
      select("common.advancedSettings");
      const json = screen.getByLabelText("JSON") as HTMLTextAreaElement;
      change(
        "JSON",
        JSON.stringify({
          ...JSON.parse(json.value),
          transport: "sse",
          headers: { "X-Client-Name": "demo" },
          http_timeout: 10,
        }),
      );
    } else select("SSE");
    if (mode === "back" || mode === "pending back") await move(-1);
    await tick();
    if (mode === "newer" || mode === "changed agent") {
      expect(api.getMCPClient).toHaveBeenCalled();
      if (mode === "changed agent") agent.selectedAgent = "b";
      else change("mcp.form.url", url + "/new");
    }
    await act(async () => release());
    await tick();
    if (["changed agent", "denied", "missing"].includes(mode)) {
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
      return;
    }
    if (mode === "read failed" || mode === "incomplete") {
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
      expect(screen.getByLabelText("mcp.form.url")).toHaveValue(url);
      expect(error).toHaveBeenCalledWith("mcp.loadError");
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await tick();
    }
    const expectedUrl = mode === "newer" ? url + "/new" : url;
    expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
    expect(api.updateMCPClient.mock.calls[1]).toEqual([
      client.key,
      {
        transport: "sse",
        ...(mode === "landed" ? {} : { url: expectedUrl }),
        ...(mode === "advanced"
          ? { headers: { "X-Client-Name": "demo" }, http_timeout: 10 }
          : {}),
      },
    ]);
    expect(stored).toMatchObject({ transport: "sse", url: expectedUrl });
    if (mode !== "pending back" && mode !== "back") await move(-1);
    await move(1);
    await tick();
    select(client.name);
    await tick();
    expect(screen.getByLabelText("mcp.form.url")).toHaveValue(expectedUrl);
  },
);

it.each([
  "headers",
  "timeout",
  "args",
  "env",
  "applied",
  "queued",
  "reselected",
  "back",
  "queued back",
  "reselected back",
  "repeat option",
  "repeat both",
  "other destination",
  "other transport",
  "read error",
  "denied",
  "rejected",
  "switch",
  "superseded",
  "sse",
  "withdrawn",
  "independent",
])("keeps dependent edits on the intended MCP target (%s)", async (mode) => {
  const local = mode === "args" || mode === "env";
  const old = "https://old.invalid/api",
    url = "https://new.invalid/api";
  const { stored, move } = await open(
    false,
    local
      ? { args: ["A"] }
      : {
          transport: mode === "sse" ? "sse" : "streamable_http",
          url: old,
          command: "",
        },
  );
  const target = local ? { command: "other" } : { url };
  const dependent =
    mode === "timeout"
      ? { http_timeout: 40 }
      : mode === "env"
      ? { env: { NODE_ENV: "test" } }
      : local
      ? { args: ["B"] }
      : { headers: { "X-Client-Name": "east" } };
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  api.updateMCPClient.mockImplementationOnce(async (_, body) => {
    if (mode.startsWith("queued")) await held;
    if (mode === "applied") Object.assign(stored, body);
    if (mode === "rejected")
      throw Object.assign(
        new Error(JSON.stringify({ detail: [{ loc: ["body", "url"] }] })),
        { status: 422 },
      );
    throw Object.assign(new Error("failed"), { status: 503 });
  });
  fireEvent.click(screen.getByText("common.advancedSettings"));
  const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
  const edit = (patch: object) =>
    fireEvent.change(box, {
      target: { value: JSON.stringify({ ...JSON.parse(box.value), ...patch }) },
    });
  const first =
    mode === "repeat option"
      ? dependent
      : mode === "repeat both"
      ? { ...target, ...dependent }
      : target;
  edit(first);
  await tick();
  expect(api.updateMCPClient.mock.calls).toEqual([[client.key, first]]);
  if (mode === "other transport" || mode === "other destination")
    api.getMCPClient.mockResolvedValueOnce({
      ...stored,
      ...(mode === "other transport"
        ? { transport: "sse" as const }
        : { url: old + "/another" }),
    });
  if (mode === "denied" || mode === "read error")
    api.getMCPClient.mockRejectedValueOnce({
      status: mode === "denied" ? 403 : 503,
    });
  if (mode === "switch" || mode === "superseded")
    api.getMCPClient.mockImplementationOnce(async () => {
      await held;
      return { ...stored };
    });
  if (mode.startsWith("reselected")) {
    edit({ url: url + "2" });
    edit({ url });
  } else if (mode.startsWith("repeat ")) {
    edit({ headers: {} });
    edit(dependent);
  } else if (mode === "independent") edit({ description: "Separate" });
  else if (mode === "withdrawn") edit({ url: old });
  else edit(dependent);
  if (mode.endsWith("back")) await move(-1);
  await tick();
  if (mode === "switch" || mode === "superseded") {
    expect(api.getMCPClient).toHaveBeenCalled();
    if (mode === "switch") agent.selectedAgent = "b";
    else edit({ url: url + "3" });
  }
  await act(async () => release());
  await tick();
  const calls = api.updateMCPClient.mock.calls;
  if (mode === "denied" || mode === "switch" || mode === "withdrawn") {
    expect(calls).toHaveLength(1);
    return;
  }
  if (mode === "independent") {
    expect(calls.slice(1)).toEqual([[client.key, { description: "Separate" }]]);
    return;
  }
  if (
    mode === "rejected" ||
    mode === "read error" ||
    mode.startsWith("other ")
  ) {
    expect(calls).toHaveLength(1);
    expect(JSON.parse(box.value)).toMatchObject({ ...target, ...dependent });
    if (mode === "rejected") edit({ url: url + "3" });
    else fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await tick();
  }
  const finalTarget =
    mode === "repeat option"
      ? {}
      : mode === "rejected" || mode === "superseded"
      ? { url: url + "3" }
      : target;
  const changes = mode.startsWith("reselected") ? {} : dependent;
  expect(calls.slice(1)).toEqual([
    [client.key, { ...(mode === "applied" ? {} : finalTarget), ...changes }],
  ]);
  expect(stored).toMatchObject({ ...finalTarget, ...changes });
  if (!mode.endsWith("back")) await move(-1);
  await move(1);
  await tick();
  fireEvent.click(screen.getByText(client.name));
  await tick();
  fireEvent.click(screen.getByText("common.advancedSettings"));
  expect(
    JSON.parse((screen.getByLabelText("JSON") as HTMLTextAreaElement).value),
  ).toMatchObject({ ...finalTarget, ...changes });
});

it.each(["name", "description", "tools"] as const)(
  "verifies a deliberately re-entered %s before closing",
  async (key) => {
    const { stored } = await open(false);
    confirm.mockClear();
    const value = key === "tools" ? ["read"] : "Renamed";
    const patch = { [key]: value };
    api.updateMCPClient.mockRejectedValueOnce({ status: 503 });
    fireEvent.click(screen.getByText("common.advancedSettings"));
    const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
    const set = (next: unknown) =>
      fireEvent.change(box, {
        target: {
          value: JSON.stringify({ ...JSON.parse(box.value), [key]: next }),
        },
      });
    set(value);
    await tick();
    set(key === "tools" ? [] : "Another");
    set(value);
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await tick();
    expect(api.getMCPClient).toHaveBeenCalledWith(client.key);
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, patch],
      [client.key, patch],
    ]);
    expect(stored).toMatchObject(patch);
    expect(confirm).not.toHaveBeenCalled();
  },
);

it.each([
  "pending",
  "applied",
  "denied",
  "superseded",
  "rejected",
  "read failed",
  "switch",
  "other",
] as const)("keeps the latest explicit name on back after %s", async (mode) => {
  const { stored, move, name } = await open(false);
  const change = (value: string) =>
    fireEvent.change(name, { target: { value } });
  let release!: () => void;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  api.updateMCPClient.mockImplementationOnce(async () => {
    if (mode === "pending" || mode === "switch") await wait;
    if (mode === "applied") stored.name = "Renamed";
    throw Object.assign(new Error("failed"), {
      status: mode === "rejected" ? 400 : 503,
    });
  });
  change("Renamed");
  await tick();
  if (mode === "other")
    fireEvent.change(screen.getByLabelText("mcp.form.description"), {
      target: { value: "Separate" },
    });
  else {
    change("Changed");
    change("Renamed");
  }
  if (mode === "denied" || mode === "read failed")
    api.getMCPClient.mockRejectedValue({
      status: mode === "denied" ? 403 : 503,
    });
  if (mode === "superseded") {
    api.getMCPClient.mockImplementationOnce(async () => {
      await wait;
      return { ...stored };
    });
    await tick();
    expect(api.getMCPClient).toHaveBeenCalled();
    change("Last");
  }
  await move(-1);
  if (mode === "switch") agent.selectedAgent = "b";
  await act(async () => release());
  await tick();
  const expected =
    mode === "other"
      ? { description: "Separate" }
      : mode === "superseded"
      ? { name: "Last" }
      : { name: "Renamed" };
  const stop = ["applied", "denied", "read failed", "switch"].includes(mode);
  expect(api.updateMCPClient.mock.calls.slice(1)).toEqual(
    stop ? [] : [[client.key, expected]],
  );
  if (mode === "switch") return;
  if (!stop) expect(stored).toMatchObject(expected);
  await move(1);
  await tick();
  fireEvent.click(screen.getByText(stored.name));
  await tick();
  expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
});

it.each([
  ["headers", { "X-Demo-Color": "blue" }, { "X-Demo-Color": "****" }],
  ["env", { DEMO_COLOR: "blue" }, { DEMO_COLOR: "****" }],
  ["http_timeout", "45", 45],
  ["http_timeout", "4_5", 45],
  ["http_timeout", true, 1],
  ["name", "  Renamed  ", "Renamed"],
] as const)(
  "accepts a successful %s projection without a spurious discard prompt",
  async (key, input, reply) => {
    const { stored } = await open(
      false,
      key === "env"
        ? {}
        : {
            transport: "streamable_http",
            command: "",
            url: "https://example.invalid",
          },
    );
    confirm.mockClear();
    api.updateMCPClient.mockImplementationOnce(async () => ({
      ...Object.assign(stored, { [key]: reply }),
    }));
    fireEvent.click(screen.getByText("common.advancedSettings"));
    const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
    const edit = (patch: object) =>
      fireEvent.change(box, {
        target: {
          value: JSON.stringify({ ...JSON.parse(box.value), ...patch }),
        },
      });
    edit({ [key]: input });
    await tick();
    edit({ description: "Next" });
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await tick();
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, { [key]: input }],
      [client.key, { description: "Next" }],
    ]);
    expect(stored).toMatchObject({ [key]: reply, description: "Next" });
    expect(confirm).not.toHaveBeenCalled();
  },
);

it.each(["pending", "failed", "applied"] as const)(
  "verifies a reselected switch on departure (%s)",
  async (mode) => {
    const { stored, move } = await open(false, { key: "reselect-" + mode });
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.updateMCPClient.mockImplementationOnce(async () => {
      if (mode === "pending") await held;
      if (mode === "applied") stored.enabled = true;
      throw new Error("interrupted");
    });
    fireEvent.click(screen.getByText("common.advancedSettings"));
    const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
    const set = (enabled: boolean) =>
      fireEvent.change(box, {
        target: {
          value: JSON.stringify({ ...JSON.parse(box.value), enabled }),
        },
      });
    set(true);
    await tick();
    set(false);
    set(true);
    await move(-1);
    await act(async () => release());
    await tick();
    expect(api.getMCPClient).toHaveBeenCalledWith(stored.key);
    const attempt = [stored.key, { enabled: true }];
    expect(api.updateMCPClient.mock.calls).toEqual(
      mode === "applied" ? [attempt] : [attempt, attempt],
    );
    expect(stored.enabled).toBe(true);
    await move(1);
    await tick();
    fireEvent.click(screen.getByText(stored.name));
    await tick();
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
  },
);

it.each([
  ["wrong key", { COLOR: "blue" }, { OTHER: "****" }],
  ["wrong mask", { COLOR: "blue" }, { COLOR: "*****" }],
  ["public value", { LOG_LEVEL: "info" }, { LOG_LEVEL: "****" }],
  ["missing field", { COLOR: "blue" }, undefined],
  ["lost receipt", { COLOR: "blue" }, null],
] as const)(
  "keeps a binding unconfirmed after %s and an unrelated success",
  (_, env, reply) => {
    const draft = connectionDraft({ ...client });
    const latest = { ...client, env };
    const write = prepareEdit(draft, latest, 1);
    expect(write.fields).toEqual({ env });
    write.consume(true)!(
      reply === null ? "unknown" : { ...client, env: reply },
    );
    const next = prepareEdit(draft, { ...latest, description: "Next" }, 2);
    expect(next.fields).toEqual({ description: "Next" });
    next.consume(true)!({ ...client, description: "Next" });
    expect(next.unresolved).toBe(true);
  },
);

it.each(["pending", "settled"] as const)(
  "keeps independent editing separate from a %s request on departure",
  async (stage) => {
    const { stored, move, name } = await open(false);
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.updateMCPClient.mockImplementationOnce(async () => {
      if (stage === "pending") await wait;
      throw new Error("lost");
    });
    const set = (value: string) =>
      fireEvent.change(name, { target: { value } });
    set("Renamed");
    await tick();
    set("Intermediate");
    set("Renamed");
    fireEvent.change(screen.getByLabelText("mcp.form.description"), {
      target: { value: "Separate" },
    });
    await move(-1);
    await act(async () => release());
    await tick();
    const update =
      stage === "pending"
        ? { description: "Separate" }
        : { name: "Renamed", description: "Separate" };
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, { name: "Renamed" }],
      [client.key, update],
    ]);
    expect(stored.name).toBe(stage === "pending" ? client.name : "Renamed");
    expect(stored.description).toBe("Separate");
  },
);

it.each([
  "name",
  "description",
  "tools",
  "nested",
  "back",
  "landed",
  "in flight",
  "format",
  "paste",
  "other",
  "group",
  "blank",
  "incomplete",
  "denied",
  "read error",
  "rejected",
] as const)("tracks interrupted JSON input across %s", async (mode) => {
  const { stored, move } = await open(false, { key: "gap-" + mode });
  confirm.mockClear();
  const field =
    mode === "incomplete"
      ? "tools"
      : mode === "description" || mode === "tools"
      ? mode
      : mode === "nested"
      ? "env"
      : "name";
  const value =
    field === "tools"
      ? ["reader"]
      : field === "env"
      ? { LOG_LEVEL: "debug" }
      : "Renamed";
  const initial = {
    [field]: value,
    ...(mode === "group" ? { description: "Separate" } : {}),
  };
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  api.updateMCPClient.mockImplementationOnce(async () => {
    if (mode === "in flight") await pending;
    if (mode === "landed") Object.assign(stored, initial);
    throw Object.assign(new Error("test"), {
      status: mode === "rejected" ? 400 : 503,
    });
  });
  fireEvent.click(screen.getByText("common.advancedSettings"));
  const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
  const fill = (text: string) =>
    fireEvent.change(box, { target: { value: text } });
  const text = JSON.stringify({ ...JSON.parse(box.value), ...initial });
  fill(text);
  await tick();
  const literal = JSON.stringify(
    mode === "nested" ? "debug" : mode === "other" ? "" : value,
  );
  const start = text.indexOf(
    literal,
    text.indexOf('"' + (mode === "other" ? "description" : field) + '":') + 2,
  );
  expect(start).toBeGreaterThan(0);
  const replace = (part: string) =>
    fill(text.slice(0, start) + part + text.slice(start + literal.length));
  if (mode === "format") fill(JSON.stringify(JSON.parse(text), null, 2));
  else if (mode === "blank") {
    fill("");
    fill(text);
  } else if (mode === "paste")
    fill(
      JSON.stringify({
        ...JSON.parse(text),
        description: "Next",
        tools: ["list"],
      }),
    );
  else {
    replace("");
    if (mode === "other") replace('"Next"');
    else for (let i = 1; i <= literal.length; i++) replace(literal.slice(0, i));
  }
  if (mode === "incomplete")
    api.getMCPClient.mockResolvedValue({ ...stored, tools: undefined });
  if (mode === "denied" || mode === "read error")
    api.getMCPClient.mockRejectedValue({
      status: mode === "denied" ? 403 : 503,
    });
  if (mode === "back") await move(-1);
  else fireEvent.click(screen.getByRole("button", { name: "common.close" }));
  await act(async () => release());
  await tick();
  const writes = api.updateMCPClient.mock.calls.map(([, body]) => body);
  if (
    ["denied", "read error", "format", "blank", "incomplete"].includes(mode)
  ) {
    expect(writes).toEqual([initial]);
    if (mode === "read error" || mode === "blank" || mode === "incomplete")
      expect(confirm).toHaveBeenCalledOnce();
    return;
  }
  const other = mode === "other" || mode === "paste";
  const expected = other
    ? { description: "Next", ...(mode === "paste" ? { tools: ["list"] } : {}) }
    : { [field]: value };
  expect(writes).toEqual(mode === "landed" ? [initial] : [initial, expected]);
  if (!other && mode !== "rejected")
    expect(api.getMCPClient).toHaveBeenCalledWith(stored.key);
  expect(stored).toMatchObject(expected);
  if (other || mode === "group") {
    // The other field of a lost write still requires a decision.
    expect(confirm).toHaveBeenCalledOnce();
    expect(stored).toMatchObject(
      other ? { name: client.name } : { description: "" },
    );
    await act(async () => confirm.mock.calls[0][0].onOk());
    expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
  } else expect(confirm).not.toHaveBeenCalled();
  if (mode !== "back") await move(-1);
  await move(1);
  await tick();
  fireEvent.click(screen.getByText(stored.name));
  await tick();
  fireEvent.click(screen.getByText("common.advancedSettings"));
  expect(
    JSON.parse((screen.getByLabelText("JSON") as HTMLTextAreaElement).value),
  ).toMatchObject(expected);
});

it.each([
  "correct",
  "discard",
  "rejected",
  "back",
  "applied",
  "revoke",
  "removed",
] as const)(
  "keeps a failed property through an independent save: %s",
  async (mode) => {
    const { stored, move } = await open(false, { key: "property-" + mode });
    confirm.mockClear();
    api.updateMCPClient.mockImplementationOnce(async (_, payload) => {
      if (mode === "applied") Object.assign(stored, payload);
      throw Object.assign(new Error("failed"), {
        status: mode === "rejected" ? 400 : 503,
      });
    });
    const close = async () => {
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await tick();
    };
    fireEvent.click(screen.getByText("common.advancedSettings"));
    const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
    const fill = (value: string) =>
      fireEvent.change(box, { target: { value } });
    const text = JSON.stringify({ ...JSON.parse(box.value), name: "Renamed" });
    fill(text);
    await tick();
    const pair = '"name":"Renamed"';
    for (let i = 0; i <= pair.length; i++)
      fill(text.replace(pair, pair.slice(0, i)));
    await close();
    expect(confirm).toHaveBeenCalledOnce();
    await act(async () => confirm.mock.calls[0][0].onCancel());
    fireEvent.click(screen.getByText("common.configure"));
    fireEvent.change(screen.getByLabelText("mcp.form.description"), {
      target: { value: "New" },
    });
    const reopen = async () => {
      await move(1);
      await tick();
      fireEvent.click(screen.getByText(stored.name));
      await tick();
    };
    if (["back", "revoke", "applied", "removed"].includes(mode)) {
      await move(-1);
      if (mode === "revoke")
        window.dispatchEvent(new Event("qwenpaw:auth-changed"));
      if (mode === "removed") api.listMCPClients.mockResolvedValueOnce([]);
      await move(1);
      await tick();
      if (mode === "removed") {
        await act(async () => refresh());
        await tick();
      }
      fireEvent.click(screen.getByText(stored.name));
      await tick();
      if (mode !== "back") {
        expect(screen.queryByText("common.keepEditing")).toBeNull();
        expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
        expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
        return;
      }
      fireEvent.click(screen.getByText("common.keepEditing"));
      await tick();
    } else {
      await close();
      expect(confirm).toHaveBeenCalledTimes(2);
      await act(async () => confirm.mock.calls[1][0].onCancel());
    }
    expect(api.updateMCPClient.mock.calls).toEqual([
      [stored.key, { name: "Renamed" }],
      [stored.key, { description: "New" }],
    ]);
    expect(stored).toMatchObject({ name: client.name, description: "New" });
    const name = screen.getByLabelText("mcp.form.name");
    expect(name).toHaveValue("Renamed");
    if (mode === "discard") {
      await close();
      expect(confirm).toHaveBeenCalledTimes(3);
      await act(async () => confirm.mock.calls[2][0].onOk());
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
    } else {
      fireEvent.change(name, { target: { value: "Final" } });
      await close();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(3);
      expect(api.updateMCPClient).toHaveBeenLastCalledWith(stored.key, {
        name: "Final",
      });
      expect(stored.name).toBe("Final");
    }
    await move(-1);
    await reopen();
    expect(screen.queryByText("common.keepEditing")).toBeNull();
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
    expect(screen.getByLabelText("mcp.form.description")).toHaveValue("New");
  },
);

it.each(["name", "description", "tools"] as const)(
  "resolves %s only against its own matching value",
  (field) => {
    const value = field === "tools" ? ["read"] : "First";
    const draft = connectionDraft({ ...client });
    const changed = { ...client, [field]: value };
    prepareEdit(draft, changed, 1).consume(true)!("unknown");
    const second = { ...changed, command: "next" };
    const next = prepareEdit(draft, second, 2);
    expect(next.fields).toEqual({ command: "next" });
    next.consume(true)!({ command: "next" });
    expect(next.unresolved).toBe(true);
    const later = { ...second, cwd: "folder" };
    const saved = prepareEdit(draft, later, 3);
    expect(saved.fields).toEqual({ cwd: "folder" });
    saved.consume(true)!(later);
    expect(saved.unresolved).toBe(false);
  },
);

it.each([
  "queue",
  "same",
  "both",
  "landed",
  "discard",
  "early return",
  "admission failure",
  "admission denied",
  "forbidden",
  "missing",
  "removed",
] as const)(
  "settles the last editor revision on departure: %s",
  async (mode) => {
    const { stored, name, move } = await open(false, {
      key: "departure-" + mode,
    });
    confirm.mockClear();
    const denied = [
      "admission denied",
      "forbidden",
      "missing",
      "removed",
    ].includes(mode);
    const noSecond = mode.startsWith("admission") || mode === "removed";
    const same = mode === "same";
    const second = same ? { name: "Final" } : { description: "Final" };
    let release!: () => void;
    const first = new Promise<void>((resolve) => {
      release = resolve;
    });
    api.updateMCPClient.mockImplementationOnce(async (_, body) => {
      await first;
      if (mode === "both" || denied) throw { status: 503 };
      return { ...Object.assign(stored, body) };
    });
    if (!noSecond)
      api.updateMCPClient.mockImplementationOnce(async (_, body) => {
        if (mode === "landed") Object.assign(stored, body);
        throw {
          status: mode === "forbidden" ? 403 : mode === "missing" ? 404 : 503,
        };
      });
    fireEvent.change(name, { target: { value: "Renamed" } });
    await tick();
    expect(api.updateMCPClient.mock.calls).toEqual([
      [stored.key, { name: "Renamed" }],
    ]);
    fireEvent.change(
      same ? name : screen.getByLabelText("mcp.form.description"),
      { target: { value: "Final" } },
    );
    if (mode.startsWith("admission"))
      api.admission.mockRejectedValueOnce({ status: denied ? 403 : 503 });
    await move(-1);
    if (mode === "early return" || mode === "removed") {
      if (mode === "removed") api.listMCPClients.mockResolvedValueOnce([]);
      await move(1);
      await tick();
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
    }
    await act(async () => release());
    await tick();
    const expected: [string, { name?: string; description?: string }][] = [
      [stored.key, { name: "Renamed" }],
    ];
    if (!noSecond) expected.push([stored.key, second]);
    expect(api.updateMCPClient.mock.calls).toEqual(expected);
    if (denied)
      Object.assign(stored, { name: "Replacement", description: "Other" });
    if (mode === "removed") await act(async () => refresh());
    else if (mode !== "early return") await move(1);
    await tick();
    const reopen = async () => {
      fireEvent.click(screen.getByText(stored.name));
      await tick();
    };
    await reopen();
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
    expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
      stored.description,
    );
    if (denied || mode === "landed") {
      expect(screen.queryByText("common.keepEditing")).toBeNull();
      expect(api.updateMCPClient.mock.calls).toEqual(expected);
      return;
    }
    expect(stored.description).toBe("");
    const close = async () => {
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await tick();
    };
    const resume = screen.getByText("common.keepEditing");
    if (mode === "discard") {
      await close();
      expect(confirm).toHaveBeenCalledOnce();
      await act(async () => confirm.mock.calls[0][0].onOk());
    } else {
      fireEvent.click(resume);
      await tick();
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue(
        same ? "Final" : "Renamed",
      );
      expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
        same ? "" : "Final",
      );
      expect(api.updateMCPClient.mock.calls).toEqual(expected);
      fireEvent.change(
        screen.getByLabelText(same ? "mcp.form.name" : "mcp.form.description"),
        { target: { value: "Latest" } },
      );
      if (mode === "both")
        fireEvent.change(screen.getByLabelText("mcp.form.name"), {
          target: { value: "Corrected" },
        });
      await close();
      expected.push([
        stored.key,
        same
          ? { name: "Latest" }
          : {
              description: "Latest",
              ...(mode === "both" ? { name: "Corrected" } : {}),
            },
      ]);
      expect(stored[same ? "name" : "description"]).toBe("Latest");
    }
    await move(-1);
    await move(1);
    await tick();
    await reopen();
    expect(screen.queryByText("common.keepEditing")).toBeNull();
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(stored.name);
    expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
      stored.description,
    );
    expect(api.updateMCPClient.mock.calls).toEqual(expected);
  },
);

it.each([
  "form",
  "same command",
  "enable",
  "disable",
  "admission",
  "lost",
  "absent",
  "poll",
  "present",
  "obsolete list",
  "read failure",
] as const)("scopes queued writes to the observed client: %s", async (mode) => {
  const { stored, move } = await open(mode === "disable", {
    key: "lifecycle-" + mode,
  });
  const keep = ["present", "obsolete list", "read failure"].includes(mode);
  const hold = () => {
    let release!: () => void;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    return { wait, release };
  };
  const first = hold();
  const admission = hold();
  const oldList = hold();
  api.updateMCPClient.mockImplementationOnce(async (_, body) => {
    const receipt = { ...Object.assign(stored, body) };
    await first.wait;
    if (mode === "lost") throw { status: 503 };
    return receipt;
  });
  const args = { args: ["old-option"] };
  const second =
    mode === "same command"
      ? { command: "again" }
      : ["enable", "disable", "lost"].includes(mode)
      ? { enabled: !stored.enabled }
      : args;
  const jsonEdit = (patch: object) => {
    const json = screen.getByLabelText<HTMLTextAreaElement>("JSON");
    fireEvent.change(json, {
      target: {
        value: JSON.stringify({ ...JSON.parse(json.value), ...patch }),
      },
    });
  };
  if (mode === "form")
    fireEvent.change(screen.getByLabelText("mcp.form.command"), {
      target: { value: "other" },
    });
  else {
    fireEvent.click(screen.getByText("common.advancedSettings"));
    jsonEdit({ command: "other" });
  }
  await tick();
  const original = [stored.key, { command: "other" }];
  expect(api.updateMCPClient.mock.calls).toEqual([original]);
  if (mode === "form")
    fireEvent.change(screen.getByLabelText(/acp.args/), {
      target: { value: "old-option" },
    });
  else jsonEdit(second);
  await move(-1);
  if (mode === "admission") {
    const check = vi.fn(async () => {
      await admission.wait;
      return { workspace_id: "a", plugin_id: gate.id };
    });
    api.admission.mockImplementationOnce(check);
    await act(async () => first.release());
    expect(check).toHaveBeenCalledOnce();
  }
  if (mode === "obsolete list")
    api.listMCPClients.mockImplementationOnce(async () => {
      await oldList.wait;
      return [];
    });
  else if (mode === "poll") {
    api.listMCPClients
      .mockResolvedValueOnce([{ ...stored, connection_status: "connecting" }])
      .mockResolvedValueOnce([]);
  } else if (mode === "read failure")
    api.listMCPClients.mockRejectedValueOnce({ status: 503 });
  else if (!keep) api.listMCPClients.mockResolvedValueOnce([]);
  await move(1);
  if (mode === "obsolete list") {
    await act(async () => refresh());
    await act(async () => oldList.release());
  }
  await tick();
  if (!keep) {
    expect(screen.getByText("mcp.emptyState")).toBeVisible();
    if (mode === "absent") api.listMCPClients.mockResolvedValue([]);
    else Object.assign(stored, { name: "Replacement", command: "different" });
  }
  const replacement = { ...stored };
  await act(async () => {
    first.release();
    admission.release();
  });
  await tick();
  expect(api.updateMCPClient.mock.calls).toEqual(
    keep ? [original, [stored.key, second]] : [original],
  );
  expect(stored).toEqual(keep ? { ...replacement, ...second } : replacement);
  if (!keep && mode !== "absent") {
    fireEvent.click(screen.getByText("Replacement"));
    await tick();
    expect(screen.getByLabelText("mcp.form.command")).toHaveValue("different");
    expect(screen.queryByText("common.keepEditing")).toBeNull();
  }
});
