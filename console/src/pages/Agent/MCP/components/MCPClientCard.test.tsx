import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { useMCP } from "../useMCP";
import { useLayoutEffect, useState, type ComponentProps } from "react";
import { MCPConnectionDialog } from "./MCPConnectionDialog";
import type { MCPClientInfo } from "@/api/types";
import { MCPClientCard } from "./MCPClientCard";
import {
  connectionDraft,
  prepareEdit,
  rejectedFields,
} from "./connectionValue";

const confirm = vi.hoisted(() => vi.fn());
async function discardUnconfirmedEdit() {
  await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
  expect(confirm.mock.calls[0][0].cancelText).toBe("common.keepEditing");
  await act(async () => confirm.mock.calls[0][0].onOk());
}
const { api, agent, t, error } = vi.hoisted(() => ({
  api: {
    listMCPClients: vi.fn(),
    updateMCPClient: vi.fn(),
    getMCPClient: vi.fn(),
    admission: vi.fn(),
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
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t }),
}));
vi.mock("@agentscope-ai/design", async () => vi.importActual("antd"));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: { destroy: vi.fn(), error },
    modal: { confirm },
  }),
}));
vi.mock("@/components/interaction/ServiceCard", () => ({
  ServiceCard: ({
    onConfigure,
    disabled,
    actions,
  }: {
    onConfigure: () => void;
    disabled?: boolean;
    actions?: React.ReactNode;
  }) => (
    <div>
      <button disabled={disabled} onClick={onConfigure}>
        Configure connection
      </button>
      {actions}
    </div>
  ),
}));
vi.mock("./MCPAccessModal", () => ({ MCPAccessModal: () => null }));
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

function TestHost({
  onUpdate,
  onEditorExit,
  editorFlush,
  hidden,
  ...card
}: Omit<ComponentProps<typeof MCPClientCard>, "onConfigure"> &
  Omit<ComponentProps<typeof MCPConnectionDialog>, "afterClose"> & {
    hidden?: boolean;
  }) {
  const [key, setKey] = useState<string | null>(null);
  // Mirror MCPPage: verification can unmount the editor before afterClose.
  const editing =
    key === card.client.key && !card.readOnly && !card.unconfirmed;
  useLayoutEffect(() => {
    if (!editing) setKey(null);
  }, [editing]);
  return (
    <>
      {!hidden && <MCPClientCard {...card} onConfigure={setKey} />}
      {editing && (
        <MCPConnectionDialog
          client={card.client}
          onUpdate={onUpdate}
          canStillEdit={card.canStillEdit}
          onEditorExit={onEditorExit}
          editorFlush={editorFlush}
          afterClose={() => setKey(null)}
        />
      )}
    </>
  );
}

describe("MCP connection draft dismissal", () => {
  it("can discard invalid JSON and reopen the saved connection", async () => {
    const onUpdate = vi.fn().mockResolvedValue(true);
    render(
      <TestHost
        client={client}
        onToggle={vi.fn()}
        onDelete={vi.fn()}
        onUpdate={onUpdate}
        onUpdatePolicy={vi.fn().mockResolvedValue(true)}
      />,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    fireEvent.change(screen.getByRole("textbox", { name: "JSON" }), {
      target: { value: "{" },
    });
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
    expect(onUpdate).not.toHaveBeenCalled();
    await act(async () => confirm.mock.calls[0][0].onCancel());
    expect(screen.getByRole("textbox", { name: "JSON" })).toHaveValue("{");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    await act(async () => confirm.mock.calls[1][0].onOk());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(
      screen.getByRole("button", { name: "Configure connection" }),
    );
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(client.name);
    expect(screen.getByLabelText("mcp.form.command")).toHaveValue(
      client.command,
    );
    expect(onUpdate).not.toHaveBeenCalled();
  });
});

function Workspace({
  writable = true,
  filter,
}: {
  writable?: boolean;
  filter?: "name" | "status";
}) {
  const workspace = useMCP();
  const row = workspace.clients[0];
  return writable && row ? (
    <TestHost
      client={row}
      hidden={
        filter === "name"
          ? row.name !== client.name
          : filter === "status" && !row.enabled
      }
      onToggle={vi.fn()}
      onDelete={vi.fn()}
      canStillEdit={workspace.canStillEdit}
      onUpdate={workspace.updateClient}
      onEditorExit={workspace.releaseEditor}
      editorFlush={workspace.editorFlush}
      onUpdatePolicy={workspace.updatePolicy}
      unconfirmed={workspace.unconfirmed.has(row.key)}
      readOnly={workspace.pendingKeys.has(row.key)}
    />
  ) : null;
}

describe("MCP editor navigation", () => {
  async function edit(
    enabled = false,
    agentId = "a",
    filter?: "name" | "status",
  ) {
    agent.selectedAgent = agentId;
    api.listMCPClients.mockReset().mockResolvedValue([{ ...client, enabled }]);
    api.admission
      .mockReset()
      .mockResolvedValue({ plugin_id: "qwenpaw-mcp", workspace_id: agentId });
    api.updateMCPClient.mockReset();
    error.mockClear();
    let go!: ReturnType<typeof useNavigate>;
    function Page({ writable }: { writable: boolean }) {
      go = useNavigate();
      return (
        <Routes>
          <Route path="/general" element={<div>General</div>} />
          <Route
            path="/mcp"
            element={<Workspace filter={filter} writable={writable} />}
          />
        </Routes>
      );
    }
    const app = (writable: boolean) => (
      <MemoryRouter initialEntries={["/general", "/mcp"]}>
        <Page writable={writable} />
      </MemoryRouter>
    );
    const view = render(app(true));
    fireEvent.click(await screen.findByText("Configure connection"));
    fireEvent.change(screen.getByLabelText("mcp.form.name"), {
      target: { value: "Renamed" },
    });
    expect(api.updateMCPClient).not.toHaveBeenCalled();
    return {
      back: () =>
        act(async () => {
          go(-1);
        }),
      forward: () =>
        act(async () => {
          go(1);
        }),
      revoke: () => view.rerender(app(false)),
    };
  }
  it("flushes once on Back and refreshes a Forward made before the rename settles", async () => {
    const { back, forward } = await edit();
    let finish!: (row: MCPClientInfo) => void;
    api.updateMCPClient.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    await back();
    expect(api.updateMCPClient).toHaveBeenCalledOnce();
    const [key, body] = api.updateMCPClient.mock.calls[0];
    expect(key).toBe(client.key);
    expect(body.name).toBe("Renamed");
    expect(body).toEqual({ name: "Renamed" });
    expect(body).not.toHaveProperty("enabled");
    await forward();
    expect(await screen.findByText("Configure connection")).toBeDisabled();
    const saved = { ...client, name: "Renamed" };
    api.listMCPClients.mockResolvedValue([saved]);
    await act(async () => finish(saved));
    fireEvent.click(await screen.findByText("Configure connection"));
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(saved.name);
    expect(api.updateMCPClient).toHaveBeenCalledOnce();
  });
  it("reports a failed departure save once and allows a fresh edit", async () => {
    const { back, forward } = await edit();
    api.updateMCPClient.mockRejectedValueOnce(new Error("unavailable"));
    await back();
    expect(error).toHaveBeenCalledWith("mcp.updateError");
    await forward();
    fireEvent.click(await screen.findByText("Configure connection"));
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(client.name);
    expect(api.updateMCPClient).toHaveBeenCalledOnce();
    api.updateMCPClient.mockResolvedValueOnce({ ...client, name: "Retry" });
    fireEvent.change(screen.getByLabelText("mcp.form.name"), {
      target: { value: "Retry" },
    });
    await back();
    expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
    expect(api.updateMCPClient).toHaveBeenLastCalledWith(
      client.key,
      expect.objectContaining({ name: "Retry" }),
    );
  });

  it.each(["agent", "permission"])(
    "drops a pending draft after losing its %s",
    async (change) => {
      const { back, revoke } = await edit();
      if (change === "agent") agent.selectedAgent = "b";
      else revoke();
      await back();
      expect(api.updateMCPClient).not.toHaveBeenCalled();
    },
  );

  async function holdSave() {
    let finish!: (row: MCPClientInfo) => void;
    let fail!: (reason: Error) => void;
    const receipt = new Promise<MCPClientInfo>((resolve, reject) => {
      finish = resolve;
      fail = reject;
    });
    await act(async () => {
      await new Promise<void>((started) => {
        api.updateMCPClient.mockImplementationOnce(() => {
          started();
          return receipt;
        });
      });
    });
    expect(api.updateMCPClient).toHaveBeenCalledOnce();
    return { finish, fail };
  }

  // Hold the first receipt and queue more than one revision.
  async function queued(enabled = false, toggle = false) {
    const navigation = await edit(enabled);
    const { finish, fail } = await holdSave();
    const name = screen.getByLabelText("mcp.form.name");
    fireEvent.change(name, { target: { value: "Intermediate" } });
    fireEvent.change(name, { target: { value: toggle ? "Renamed" : "Final" } });
    if (toggle) {
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const json = screen.getByRole("textbox", {
        name: "JSON",
      }) as HTMLTextAreaElement;
      fireEvent.change(json, {
        target: {
          value: JSON.stringify({
            ...JSON.parse(json.value),
            enabled: !enabled,
          }),
        },
      });
    }
    await navigation.back();
    expect(api.updateMCPClient).toHaveBeenCalledOnce();
    return {
      ...navigation,
      finish: () => finish({ ...client, enabled, name: "Renamed" }),
      fail,
    };
  }
  it.each([
    { enabled: false, toggle: false, early: true },
    { enabled: true, toggle: true, early: false },
    { enabled: false, toggle: true, early: true },
  ])(
    "hands off only the last edit on Back ($enabled, toggle=$toggle, early=$early)",
    async ({ enabled, toggle, early }) => {
      const { finish, forward } = await queued(enabled, toggle);
      if (early) await forward();
      const changes = toggle ? { enabled: !enabled } : { name: "Final" };
      const saved = { ...client, enabled, name: "Renamed", ...changes };
      api.listMCPClients.mockResolvedValue([saved]);
      api.updateMCPClient.mockResolvedValueOnce(saved);
      await act(async () => finish());
      if (!early) await forward();
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      expect(api.updateMCPClient).toHaveBeenLastCalledWith(client.key, changes);
      fireEvent.click(await screen.findByText("Configure connection"));
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue(saved.name);
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const json = screen.getByRole("textbox", {
        name: "JSON",
      }) as HTMLTextAreaElement;
      expect(JSON.parse(json.value).enabled).toBe(saved.enabled);
    },
  );
  it.each(["agent", "auth", "denied", "different workspace", "refused"])(
    "does not hand off after %s",
    async (reason) => {
      const { finish, fail } = await queued();
      if (reason === "agent") agent.selectedAgent = "b";
      if (reason === "auth")
        window.dispatchEvent(new Event("qwenpaw:auth-changed"));
      if (reason === "denied")
        api.admission.mockRejectedValueOnce({ status: 403 });
      if (reason === "different workspace")
        api.admission.mockResolvedValueOnce({
          plugin_id: "qwenpaw-mcp",
          workspace_id: "b",
        });
      await act(async () => {
        if (reason === "refused")
          fail(Object.assign(new Error("Forbidden"), { status: 403 }));
        else finish();
      });
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
      if (
        reason === "denied" ||
        reason === "refused" ||
        reason === "different workspace"
      )
        expect(error).toHaveBeenCalledWith("mcp.accessDenied");
    },
  );
  it.each([400, 500, undefined])(
    "does not replay the earlier failed rename (%s)",
    async (status) => {
      const { fail } = await queued(false, true);
      api.updateMCPClient.mockResolvedValueOnce({ ...client, enabled: true });
      await act(async () =>
        fail(Object.assign(new Error("Failed"), { status })),
      );
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      expect(api.updateMCPClient).toHaveBeenLastCalledWith(client.key, {
        enabled: true,
      });
      expect(error).toHaveBeenCalledWith("mcp.updateError");
    },
  );

  it.each([false, true])(
    "only sends an explicit reversal after a lost switch receipt (undo=%s)",
    async (undo) => {
      const { back, forward } = await edit();
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
      const first = { ...JSON.parse(box.value), enabled: true };
      fireEvent.change(box, { target: { value: JSON.stringify(first) } });
      const { fail } = await holdSave();
      const last = { ...first, name: "Final", enabled: undo ? false : 1 };
      fireEvent.change(box, { target: { value: JSON.stringify(last) } });
      await back();
      api.updateMCPClient.mockResolvedValueOnce({
        ...client,
        name: "Final",
        enabled: !undo,
      });
      await act(async () => fail(new Error("lost")));
      expect(api.updateMCPClient.mock.calls[0][1].enabled).toBe(true);
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
      expect(api.updateMCPClient).toHaveBeenLastCalledWith(
        client.key,
        undo ? { name: "Final", enabled: false } : { name: "Final" },
      );
      api.listMCPClients.mockResolvedValue([
        { ...client, name: "Final", enabled: !undo },
      ]);
      await forward();
      expect(
        await screen.findByText("Configure connection"),
      ).not.toBeDisabled();
    },
  );

  // The first PUT has landed, but its response was lost. Keep the next
  // detail read open to exercise both the debounce and the read boundary.
  async function recovering(initial: boolean, agentId: string) {
    const navigation = await edit(initial, agentId);
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
    const stored = { ...client, enabled: !initial };
    function change(fields: Partial<MCPClientInfo>) {
      fireEvent.change(box, {
        target: { value: JSON.stringify({ ...stored, ...fields }) },
      });
    }
    change({});
    const { fail } = await holdSave();
    await act(async () => fail(new Error("lost")));
    expect(api.updateMCPClient).toHaveBeenCalledWith(client.key, {
      enabled: !initial,
    });
    error.mockClear();
    let release!: (c: MCPClientInfo) => void;
    let reject!: (e: Error) => void;
    const response = new Promise<MCPClientInfo>((resolve, fail) => {
      release = resolve;
      reject = fail;
    });
    let start!: () => void;
    const reading = new Promise<void>((resolve) => {
      start = resolve;
    });
    api.getMCPClient
      .mockReset()
      .mockResolvedValue(stored)
      .mockImplementationOnce(() => {
        start();
        return response;
      });
    api.listMCPClients.mockResolvedValue([stored]);
    api.updateMCPClient.mockImplementation(async (_key, body) =>
      Object.assign(stored, body),
    );
    change({ name: "Pending" });
    return {
      ...navigation,
      change,
      stored,
      waitForRead: () =>
        act(async () => {
          await reading;
        }),
      finish: () => act(async () => release(stored)),
      failRead: () => act(async () => reject(new Error("read failed"))),
    };
  }

  it.each([
    { initial: false, back: "stay", name: "Pending" },
    { initial: true, back: "stay", name: client.name },
    { initial: true, back: "debounce", name: "Pending" },
    { initial: false, back: "reading", name: "Final" },
  ])(
    "keeps unsent fields through verification ($initial, $back, $name)",
    async ({ initial, back, name }) => {
      const job = await recovering(initial, back + name);
      const changes = {
        ...(name !== client.name ? { name } : {}),
        ...(back === "debounce" ? {} : { description: "Updated" }),
      };
      if (back !== "debounce") {
        await job.waitForRead();
        job.change({ name, description: "Updated" });
      }
      if (back !== "stay") {
        await job.back();
        await job.forward();
      }
      expect(api.updateMCPClient).toHaveBeenCalledOnce();
      await job.finish();
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, { enabled: !initial }],
        [client.key, changes],
      ]);
      if (back === "stay") {
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      fireEvent.click(await screen.findByText("Configure connection"));
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue(name);
      expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
        changes.description ?? "",
      );
      expect(api.updateMCPClient).toHaveBeenCalledTimes(2);
    },
  );
  it.each(["agent", "denied", "read failure"])(
    "stops a departing recovery edit after %s",
    async (reason) => {
      const job = await recovering(false, reason);
      await job.back();
      await job.waitForRead();
      if (reason === "agent") agent.selectedAgent = "other";
      if (reason === "denied")
        api.admission.mockRejectedValueOnce({ status: 403 });
      try {
        if (reason === "read failure") await job.failRead();
        else await job.finish();
        expect(api.updateMCPClient).toHaveBeenCalledOnce();
        if (reason !== "agent")
          expect(error).toHaveBeenCalledWith(
            reason === "denied" ? "mcp.accessDenied" : "mcp.loadError",
          );
      } finally {
        agent.selectedAgent = "a";
      }
    },
  );

  it.each([
    ["lost", "close", false, true],
    ["lost", "back", false, false],
    ["lost", "close", true, false],
    ["lost", "back", true, true],
    ["success", "close", false, true],
    ["success", "back", true, true],
    ["refused", "close", false, true],
    ["refused", "back", true, true],
    ["lost", "agent", false, true],
    ["lost", "revoked", true, true],
    ["lost", "retry", false, false],
    ["refused", "retry", true, false],
    ["lost", "retry", true, false],
    ["lost", "unrelated", true, true],
    ["refused", "unrelated", true, true],
  ] as const)(
    "tracks a dispatched rename after %s (%s, switch=%s, description=%s)",
    async (result, action, toggle, withDescription) => {
      const navigation = await edit(false, [result, action, toggle].join("-"));
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
      function change(name: string, description = "") {
        fireEvent.change(box, {
          target: {
            value: JSON.stringify({
              ...client,
              name,
              description,
              enabled: toggle,
            }),
          },
        });
      }
      if (toggle) change("Renamed");
      const { finish, fail } = await holdSave();
      const first = { name: "Renamed", ...(toggle ? { enabled: true } : {}) };
      expect(api.updateMCPClient.mock.calls).toEqual([[client.key, first]]);
      const stored = { ...client, ...(result === "refused" ? {} : first) };
      api.listMCPClients.mockImplementation(async () => [{ ...stored }]);
      api.getMCPClient.mockImplementation(async () => ({ ...stored }));
      api.updateMCPClient.mockImplementation(async (_key, body) => ({
        ...Object.assign(stored, body),
      }));
      await act(async () => {
        if (result === "success") finish({ ...stored });
        else
          fail(
            Object.assign(
              new Error("Failed"),
              result === "refused" ? { status: 400 } : {},
            ),
          );
      });
      const unchanged = action === "unrelated";
      if (action !== "retry") {
        if (!unchanged) change("Intermediate");
        change(
          unchanged ? "Renamed" : client.name,
          withDescription ? "Updated" : "",
        );
      }
      if (action === "agent" || action === "revoked") {
        if (action === "agent") agent.selectedAgent = "other";
        else navigation.revoke();
        try {
          await navigation.back();
          expect(api.updateMCPClient).toHaveBeenCalledOnce();
        } finally {
          agent.selectedAgent = "a";
        }
        return;
      }
      if (action === "back") {
        await navigation.back();
        await navigation.forward();
      } else {
        confirm.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        if (unchanged && result === "refused") await discardUnconfirmedEdit();
        else expect(confirm).not.toHaveBeenCalled();
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      const expectedName =
        action === "retry" || (unchanged && result !== "refused")
          ? "Renamed"
          : client.name;
      const second = {
        ...(!unchanged && (result !== "refused" || action === "retry")
          ? { name: expectedName }
          : {}),
        ...(action === "retry" && result === "refused" && toggle
          ? { enabled: true }
          : {}),
        ...(withDescription ? { description: "Updated" } : {}),
      };
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, first],
        [client.key, second],
      ]);
      fireEvent.click(await screen.findByText("Configure connection"));
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue(expectedName);
      expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
        withDescription ? "Updated" : "",
      );
    },
  );

  it.each([
    "close",
    "back",
    "stay",
    "command close",
    "command back",
    "undo name",
    "undo description",
    "unknown",
    "pending back",
    "toggle",
  ])(
    "keeps the other rejected edits when correcting a duplicate name (%s)",
    async (action) => {
      const navigation = await edit(false, "correction-" + action);
      const stored = { ...client };
      const first = {
        name: "Renamed",
        description: "Retained",
        ...(action === "toggle" ? { enabled: true } : {}),
      };
      const name = action === "undo name" ? client.name : "Valid";
      const description =
        action === "undo description" ? "" : first.description;
      const change = (fields: Partial<MCPClientInfo>) => {
        for (const [field, value] of Object.entries(fields))
          fireEvent.change(screen.getByLabelText("mcp.form." + field), {
            target: { value },
          });
      };
      change({ description: first.description });
      if (action === "toggle") {
        fireEvent.click(
          screen.getByRole("button", { name: "common.advancedSettings" }),
        );
        fireEvent.change(screen.getByLabelText("JSON"), {
          target: { value: JSON.stringify({ ...client, ...first }) },
        });
      }
      const { fail } = await holdSave();
      expect(api.updateMCPClient.mock.calls).toEqual([[client.key, first]]);
      api.listMCPClients.mockImplementation(async () => [{ ...stored }]);
      api.getMCPClient.mockImplementation(async () => ({ ...stored }));
      let sent!: () => void;
      const second = new Promise<void>((resolve) => {
        sent = resolve;
      });
      api.updateMCPClient.mockImplementation(async (_key, body) => {
        sent();
        return { ...Object.assign(stored, body) };
      });
      const refuse = () =>
        act(async () =>
          fail(
            Object.assign(new Error("name already exists"), { status: 400 }),
          ),
        );
      if (action === "unknown") {
        Object.assign(stored, first);
        await act(async () => fail(new Error("lost")));
      } else if (action !== "pending back") await refuse();
      const independent = action.startsWith("command ");
      if (independent) {
        change({ command: "other" });
        await act(async () => {
          await second;
        });
        expect(stored.command).toBe("other");
      }
      if (action === "toggle") {
        fireEvent.change(screen.getByLabelText("JSON"), {
          target: { value: JSON.stringify({ ...client, ...first, name }) },
        });
      } else {
        change({ name });
        if (!description) change({ description });
      }
      if (
        action === "back" ||
        action === "pending back" ||
        action === "command back"
      ) {
        await navigation.back();
        if (action === "pending back") await refuse();
        await navigation.forward();
      } else {
        if (action === "stay")
          await act(async () => {
            await second;
          });
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, first],
        ...(independent ? [[client.key, { command: "other" }]] : []),
        [
          client.key,
          {
            ...(name === client.name ? {} : { name }),
            ...(action !== "unknown" && description ? { description } : {}),
          },
        ],
      ]);
      fireEvent.click(await screen.findByText("Configure connection"));
      expect(screen.getByLabelText("mcp.form.name")).toHaveValue(name);
      expect(screen.getByLabelText("mcp.form.description")).toHaveValue(
        description,
      );
    },
  );

  it.each(["close", "back"])(
    "does not reload the driver for an unsent reversal on %s",
    async (action) => {
      const { back } = await edit(true, "unsent-" + action);
      fireEvent.change(screen.getByLabelText("mcp.form.name"), {
        target: { value: client.name },
      });
      if (action === "back") await back();
      else {
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      expect(api.updateMCPClient).not.toHaveBeenCalled();
    },
  );

  it.each(["name", "status"] as const)(
    "keeps the edited session when a collection update removes the %s match",
    async (filter) => {
      await edit(true, "filtered-" + filter, filter);
      const updated = {
        ...client,
        name: "Renamed",
        enabled: filter !== "status",
      };
      if (filter === "status") {
        fireEvent.click(
          screen.getByRole("button", { name: "common.advancedSettings" }),
        );
        fireEvent.change(screen.getByLabelText("JSON"), {
          target: { value: JSON.stringify(updated) },
        });
      }
      const { finish } = await holdSave();
      if (filter === "status")
        fireEvent.change(screen.getByLabelText("JSON"), {
          target: {
            value: JSON.stringify({ ...updated, description: "next" }),
          },
        });
      else
        fireEvent.change(screen.getByLabelText("mcp.form.description"), {
          target: { value: "next" },
        });
      api.updateMCPClient.mockResolvedValueOnce({
        ...updated,
        description: "next",
      });
      await act(async () => finish(updated));
      expect(screen.queryByText("Configure connection")).toBeNull();
      expect(screen.getByRole("dialog")).toBeVisible();
      expect(api.updateMCPClient.mock.calls).toEqual([
        [
          client.key,
          {
            name: updated.name,
            ...(filter === "status" ? { enabled: false } : {}),
          },
        ],
        [client.key, { description: "next" }],
      ]);
    },
  );

  it.each([
    ["close", true],
    ["back", false],
    ["pending back", true],
    ["intermediate", false],
    ["revert", true],
    ["already applied", false],
    ["revoked", true],
    ["unknown", false],
  ] as const)(
    "retains only an explicit switch when correcting a validation failure (%s)",
    async (action, initial) => {
      const navigation = await edit(initial, "validation-switch-" + action);
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const box = screen.getByLabelText("JSON");
      const first = { name: "Renamed", enabled: !initial, args: "bad" };
      const change = (changes: Record<string, unknown>) =>
        fireEvent.change(box, {
          target: {
            value: JSON.stringify({ ...client, ...first, ...changes }),
          },
        });
      change({});
      const { fail } = await holdSave();
      const stored = {
        ...client,
        enabled: action === "already applied" ? !initial : initial,
      };
      api.getMCPClient.mockImplementation(async () => ({ ...stored }));
      api.updateMCPClient.mockImplementation(async (_key, body) => ({
        ...Object.assign(stored, body),
      }));
      const reject = () =>
        act(async () =>
          fail(
            action === "unknown"
              ? new Error("lost")
              : Object.assign(
                  new Error(
                    JSON.stringify({ detail: [{ loc: ["body", "args", 0] }] }),
                  ),
                  { status: 422 },
                ),
          ),
        );
      if (action !== "pending back") await reject();
      const intermediate = action === "intermediate";
      if (intermediate) {
        change({ command: "other" });
        await waitFor(
          () => expect(api.updateMCPClient).toHaveBeenCalledTimes(2),
          { timeout: 2500 },
        );
      }
      change({
        args: ["fixed"],
        ...(action === "revert" ? { enabled: initial } : {}),
        ...(intermediate ? { command: "other" } : {}),
      });
      if (action === "revoked") await act(async () => navigation.revoke());
      else if (action.endsWith("back")) {
        await navigation.back();
        if (action === "pending back") await reject();
      } else {
        confirm.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        if (action === "unknown") await discardUnconfirmedEdit();
        else expect(confirm).not.toHaveBeenCalled();
        await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      }
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, first],
        ...(intermediate ? [[client.key, { command: "other" }]] : []),
        ...(action === "revoked"
          ? []
          : [
              [
                client.key,
                {
                  ...(action === "unknown" ? {} : { name: "Renamed" }),
                  args: ["fixed"],
                  ...(["unknown", "revert", "already applied"].includes(action)
                    ? {}
                    : { enabled: !initial }),
                },
              ],
            ]),
      ]);
    },
  );

  it.each([
    "close",
    "back",
    "undo",
    "valid",
    "unrelated",
    "unlocated",
    "unrelated unlocated",
  ])("keeps the rename when correcting rejected JSON (%s)", async (action) => {
    const navigation = await edit(false, "validation-" + action);
    fireEvent.click(
      screen.getByRole("button", { name: "common.advancedSettings" }),
    );
    const box = screen.getByLabelText("JSON");
    const stored = { ...client };
    const valid = action === "valid";
    const independent = action.startsWith("unrelated");
    const args = action === "undo" ? [] : ["foo"];
    const first = {
      name: "Renamed",
      args: valid ? args : action === "back" ? [42] : "foo",
    };
    const change = (changes: Record<string, unknown>) =>
      fireEvent.change(box, {
        target: {
          value: JSON.stringify({ ...client, ...first, ...changes }),
        },
      });
    change({});
    const { finish, fail } = await holdSave();
    api.listMCPClients.mockImplementation(async () => [{ ...stored }]);
    api.updateMCPClient.mockImplementation(async (_key, body) => ({
      ...Object.assign(stored, body),
    }));
    if (valid)
      await act(async () => finish({ ...Object.assign(stored, first) }));
    else {
      const body = JSON.stringify({
        detail: [
          { loc: action === "back" ? ["body", "args", 0] : ["body", "args"] },
        ],
      });
      const reason = action.endsWith("unlocated")
        ? "Invalid request"
        : body + " - " + body;
      await act(async () =>
        fail(Object.assign(new Error(reason), { status: 422 })),
      );
      if (independent) {
        confirm.mockClear();
        change({ command: "other" });
        fireEvent.click(screen.getByRole("button", { name: "common.close" }));
        await waitFor(() => expect(confirm).toHaveBeenCalledOnce());
        expect(api.updateMCPClient.mock.calls).toEqual([
          [client.key, first],
          [client.key, { command: "other" }],
        ]);
        await act(async () => confirm.mock.calls[0][0].onCancel());
        expect(screen.getByLabelText("JSON")).toBe(box);
      }
      change({
        args,
        ...(independent ? { command: "other" } : {}),
      });
    }
    if (action === "back") {
      await navigation.back();
      await navigation.forward();
    } else {
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    }
    expect(api.updateMCPClient.mock.calls).toEqual([
      [client.key, first],
      ...(independent ? [[client.key, { command: "other" }]] : []),
      ...(valid
        ? []
        : [
            [
              client.key,
              { name: first.name, ...(args.length ? { args } : {}) },
            ],
          ]),
    ]);
    fireEvent.click(await screen.findByText("Configure connection"));
    expect(screen.getByLabelText("mcp.form.name")).toHaveValue(first.name);
    expect(stored.args).toEqual(args);
  });

  it.each([true, false])(
    "uses the verified switch state without an empty PUT from %s",
    async (initial) => {
      const job = await recovering(initial, "verified-" + initial);
      job.change({ name: client.name });
      fireEvent.click(screen.getByRole("button", { name: "common.close" }));
      await job.waitForRead();
      await job.finish();
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(api.updateMCPClient.mock.calls).toEqual([
        [client.key, { enabled: !initial }],
      ]);
      expect(api.getMCPClient).toHaveBeenCalledOnce();
      fireEvent.click(screen.getByText("Configure connection"));
      fireEvent.click(
        screen.getByRole("button", { name: "common.advancedSettings" }),
      );
      const box = screen.getByLabelText("JSON") as HTMLTextAreaElement;
      expect(JSON.parse(box.value)).toMatchObject({
        name: client.name,
        enabled: !initial,
      });
    },
  );
});

describe("MCP partial edits", () => {
  it.each([
    { detail: [{ loc: ["body", "env", "PORT"] }], invalid: "env" },
    {
      detail:
        "MCP client name 'Duplicate' conflicts with existing MCP client key 'other'.",
      invalid: "name",
    },
    {
      detail:
        "MCP client name 'Duplicate' already exists for MCP client 'other'.",
      invalid: "name",
    },
  ])(
    "does not resend the rejected $invalid when correcting another field",
    ({ detail, invalid }) => {
      const draft = connectionDraft({ ...client });
      const first = {
        ...client,
        name: "Duplicate",
        env: { PORT: "abc" },
        description: "Keep",
      };
      const reason = new Error("Rejected - " + JSON.stringify({ detail }));
      prepareEdit(draft, first, 1).consume(true)!(
        "rejected",
        rejectedFields(reason),
      );
      const next = prepareEdit(
        draft,
        { ...first, description: "New", extension: true },
        2,
      );
      expect(next.unresolved).toBe(true);
      expect(next.fields).toEqual({
        description: "New",
        extension: true,
        ...(invalid === "name" ? { env: first.env } : { name: first.name }),
      });
    },
  );

  it.each(["unknown", "rejected"] as const)(
    "keeps distinct field outcomes across an independent %s write",
    (result) => {
      const draft = connectionDraft({ ...client });
      const first = { ...client, name: "Duplicate", description: "Keep" };
      prepareEdit(draft, first, 1).consume(true)!("rejected");
      const next = { ...first, command: "other" };
      const command = prepareEdit(draft, next, 2);
      expect(command.fields).toEqual({ command: "other" });
      command.consume(true)!(result);
      const later = { ...next, cwd: "new" };
      const directory = prepareEdit(draft, later, 3);
      expect(directory.fields).toEqual({ cwd: "new" });
      directory.consume(true)!(later);
      const corrected = { ...later, name: "Valid" };
      const correction = prepareEdit(draft, corrected, 4);
      expect(correction.fields).toEqual({ name: "Valid", description: "Keep" });
      correction.consume(true)!(corrected);
      expect(
        prepareEdit(draft, { ...corrected, command: client.command }, 5).fields,
      ).toEqual(result === "unknown" ? { command: client.command } : {});
    },
  );

  it("ignores a superseded receipt and only confirms matching fields", () => {
    const draft = connectionDraft({ ...client });
    const first = { ...client, name: "First" };
    const late = prepareEdit(draft, first, 1).consume(true)!;
    const latest = { ...first, name: "Final", description: "Pending" };
    prepareEdit(draft, latest, 2).consume(true)!({
      ...latest,
      description: "",
    });
    late(first);
    expect(
      prepareEdit(draft, { ...latest, name: "First", description: "" }, 3)
        .fields,
    ).toEqual({ name: "First", description: "" });
  });
});

it("keeps shared HTTP and SSE fields through repeated transport family changes", () => {
  const local = { ...client, args: ["test"], cwd: "demo", env: { LANG: "en" } };
  const apiFields = {
    url: "https://example.invalid",
    headers: { "X-Region": "east" },
    http_timeout: 15,
  };
  const draft = connectionDraft(local);
  const remote = { ...local, ...apiFields, transport: "sse" };
  const first = prepareEdit(draft, remote, 1);
  expect(first.fields).toEqual({ transport: "sse", ...apiFields });
  first.consume(true)!(remote);
  const http = { ...remote, transport: "streamable_http" };
  const second = prepareEdit(draft, http, 2);
  expect(second.fields).toEqual({ transport: "streamable_http" });
  second.consume(true)!(http);
  const third = prepareEdit(draft, { ...http, ...local }, 3);
  expect(third.fields).toEqual({
    transport: "stdio",
    command: "node",
    args: ["test"],
    cwd: "demo",
    env: { LANG: "en" },
  });
  third.consume(true)!(local);
  const last = prepareEdit(draft, { ...remote, description: "edited" }, 4);
  expect(last.fields).toEqual({
    transport: "sse",
    ...apiFields,
    description: "edited",
  });
  last.consume(true)!({ ...remote, description: "edited" });
  expect(
    prepareEdit(draft, { ...remote, description: "edited" }, 5).fields,
  ).toEqual({});
});

it("keeps the endpoint on cancel and discards it without a write on confirmation", async () => {
  const stored = { ...client };
  agent.selectedAgent = "a";
  api.listMCPClients.mockReset().mockResolvedValue([stored]);
  api.updateMCPClient.mockReset();
  api.getMCPClient.mockReset();
  render(<Workspace />);
  fireEvent.click(await screen.findByText("Configure connection"));
  confirm.mockClear();
  api.updateMCPClient.mockRejectedValueOnce({ status: 503 });
  api.getMCPClient
    .mockRejectedValueOnce({ status: 503 })
    .mockRejectedValueOnce({ status: 503 });
  const close = () =>
    fireEvent.click(screen.getByRole("button", { name: "common.close" }));
  fireEvent.click(screen.getByText("HTTP"));
  const url = "https://example.invalid/api";
  fireEvent.change(screen.getByLabelText("mcp.form.url"), {
    target: { value: url },
  });
  close();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  await act(async () => confirm.mock.calls[0][0].onCancel());
  fireEvent.click(screen.getByText("SSE"));
  close();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
  await act(async () => confirm.mock.calls[1][0].onCancel());
  expect(screen.getByLabelText("mcp.form.url")).toHaveValue(url);
  close();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(3));
  await act(async () => confirm.mock.calls[2][0].onOk());
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.queryByLabelText("mcp.form.url")).toBeNull();
  expect(api.updateMCPClient).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText("Configure connection"));
  expect(screen.getByLabelText("mcp.form.command")).toHaveValue(client.command);
});
