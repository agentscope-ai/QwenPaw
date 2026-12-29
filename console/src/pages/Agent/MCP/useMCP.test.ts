import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";
import { harnessRegistry } from "../../../plugins/harnesses";
import type { MCPClientInfo } from "../../../api/types";

const hoisted = vi.hoisted(() => {
  const messageMock = {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
  };
  const agentState = {
    refreshAgents: vi.fn(async () => {}),
    selectedAgent: "agent-1",
    agents: [] as Array<{
      id: string;
      backend?: string;
      backend_capabilities?: { provider_mcp_discovery?: boolean };
    }>,
  };
  const apiMocks = {
    reconnectMCPClient: vi.fn(),
    getMCPClient: vi.fn(),
    listMCPClients: vi.fn(),
    createMCPClient: vi.fn(),
    updateMCPClient: vi.fn(),
    toggleMCPClient: vi.fn(),
    deleteMCPClient: vi.fn(),
    updateMCPPolicy: vi.fn(),
  };
  // A stable translation function so useCallback dependencies don't change on
  // every render and trigger an infinite loadClients loop via useEffect.
  const stableT = (k: string) => k;
  return { discover: vi.fn(), messageMock, agentState, apiMocks, stableT };
});

vi.mock("../../../api", () => ({
  __esModule: true,
  default: hoisted.apiMocks,
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: Object.assign(() => hoisted.agentState, {
    getState: () => hoisted.agentState,
  }),
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: hoisted.messageMock }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: hoisted.stableT }),
}));

vi.mock("../../../api/modules/harness", () => ({
  harnessApi: { listMCP: hoisted.discover },
}));

vi.mock("../../../features/platform-web/client", () => ({
  isPlatformWebApp: true,
}));
import { ApiError, request } from "../../../api/request";
import { useMCP } from "./useMCP";
import { enabledEdit } from "./components/connectionValue";

const { messageMock, agentState, apiMocks } = hoisted;

const savedPolicy = {
  default_effect: "deny" as const,
  client_overrides: [],
  tool_defaults: [],
  tool_overrides: [],
  unmanaged_rules_count: 0,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, reject, resolve };
}

function makeClient(overrides: Partial<MCPClientInfo> = {}): MCPClientInfo {
  return {
    key: "client-1",
    name: "Client One",
    description: "desc",
    command: "cmd",
    enabled: false,
    transport: "stdio",
    ...overrides,
  } as MCPClientInfo;
}

function grantDiscovery(backend = "external") {
  harnessRegistry.syncCatalog([
    {
      id: backend,
      label: backend,
      plugin_id: null,
      status: "available",
      capabilities: { provider_mcp_discovery: true },
      config_fields: [],
    },
  ]);
}

const discovery = {
  servers: [
    {
      name: "Provider server",
      provider_id: "external",
      transport: "stdio",
      enabled: true,
      auth_status: "unknown",
      read_only: true,
      scope: "provider",
    },
  ],
  message: "Partial discovery",
};

describe("useMCP", () => {
  it("revokes a disabled client on a denied policy read but ignores stale denials", async () => {
    const row = makeClient();
    apiMocks.listMCPClients.mockResolvedValue([row]);
    const { result, rerender } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    const { toggleEnabled } = result.current;
    const handleAccessReadError = result.current.captureAccessError();
    act(() => handleAccessReadError({ status: 500 }));
    expect(result.current.canStillEdit()).toBe(true);
    act(() => handleAccessReadError({ status: 403 }));
    expect(result.current.ready).toBe(false);
    await act(async () => {
      await toggleEnabled(row);
    });
    expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    await act(async () => {
      await result.current.refreshClients();
    });
    act(() => handleAccessReadError({ status: 403 }));
    expect(result.current.canStillEdit()).toBe(true);
    const stale = result.current.captureAccessError();
    agentState.selectedAgent = "agent-b";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => stale({ status: 403 }));
    expect(result.current.canStillEdit()).toBe(true);
  });

  it.each([true, false])(
    "blocks repeat toggles after a lost acknowledgement from %s until readback",
    async (enabled) => {
      const first = makeClient({ key: "patch-lost-" + enabled, enabled });
      const other = makeClient({ key: "two" });
      const late = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients
        .mockResolvedValueOnce([first, other])
        .mockReturnValueOnce(late.promise);
      apiMocks.toggleMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockResolvedValueOnce({ ...other, enabled: true });
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      let pending!: Promise<void>;
      await act(async () => {
        pending = result.current.refreshClients();
      });
      await act(async () => {
        await Promise.all([
          result.current.toggleEnabled(first),
          result.current.toggleEnabled(first),
        ]);
        late.resolve([first, other]);
        await pending;
      });
      expect(result.current.unconfirmed.has(first.key)).toBe(true);
      apiMocks.listMCPClients.mockRejectedValueOnce(new Error("offline"));
      await act(async () => {
        await result.current.refreshClients();
        await result.current.toggleEnabled(first);
        await result.current.toggleEnabled(other);
      });
      expect(result.current.unconfirmed.has(first.key)).toBe(true);
      expect(apiMocks.toggleMCPClient.mock.calls).toEqual([
        [first.key],
        [other.key],
      ]);
      apiMocks.listMCPClients.mockResolvedValueOnce([
        { ...first, enabled: !enabled },
        { ...other, enabled: true },
      ]);
      await act(async () => {
        await result.current.refreshClients();
      });
      expect(result.current.unconfirmed.size).toBe(0);
      expect(result.current.clients[0].enabled).toBe(!enabled);
      expect(apiMocks.toggleMCPClient).toHaveBeenCalledTimes(2);
    },
  );

  it.each([true, false])(
    "keeps the %s toggle exclusive across remount and verifies with a fresh read",
    async (enabled) => {
      const row = makeClient({ key: "patch-return-" + enabled, enabled });
      const other = makeClient({ key: "independent" });
      const toggled = { ...row, enabled: !enabled };
      const patch = deferred<MCPClientInfo>();
      const stale = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients
        .mockResolvedValueOnce([row])
        .mockResolvedValueOnce([row, other])
        .mockReturnValueOnce(stale.promise)
        .mockRejectedValueOnce(new Error("read failed"))
        .mockResolvedValueOnce([toggled, other]);
      apiMocks.toggleMCPClient.mockReturnValueOnce(patch.promise);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      let pending!: Promise<void>;
      act(() => {
        pending = old.result.current.toggleEnabled(row);
      });
      await act(async () => {
        expect(
          await old.result.current.updateClient(row.key, {
            name: "old",
            enabled,
          }),
        ).toBe(false);
      });
      old.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.pendingKeys.has(row.key)).toBe(true);
      let prior!: Promise<void>;
      act(() => {
        prior = result.current.refreshClients();
      });
      await act(async () => {
        await result.current.toggleEnabled(row);
        expect(await result.current.updateClient(row.key, { enabled })).toBe(
          false,
        );
        if (enabled) patch.resolve(toggled);
        else patch.reject(new Error("lost"));
        await pending;
      });
      await waitFor(() => expect(result.current.error).toBe("mcp.loadError"));
      await act(async () => {
        stale.resolve([row]);
        await prior;
      });
      expect(result.current.unconfirmed.has(row.key)).toBe(true);
      await act(async () => {
        await result.current.toggleEnabled(row);
        expect(await result.current.updateClient(row.key, { enabled })).toBe(
          false,
        );
        expect(
          await result.current.updateClient(other.key, { name: "Other" }),
        ).toBe(true);
        await result.current.refreshClients();
      });
      expect(result.current.pendingKeys.size).toBe(0);
      expect(result.current.unconfirmed.size).toBe(0);
      expect(result.current.clients[0].enabled).toBe(!enabled);
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [other.key, { name: "Other" }],
      ]);
      expect(apiMocks.toggleMCPClient).toHaveBeenCalledOnce();
    },
  );

  it.each([
    { enabled: false, lost: false },
    { enabled: true, lost: false },
    { enabled: false, lost: true },
    { enabled: true, lost: true },
  ])(
    "guards a JSON switch PUT across navigation ($enabled, lost=$lost)",
    async ({ enabled, lost }) => {
      const row = makeClient({
        key: "editor-return-" + enabled + "-" + lost,
        enabled,
      });
      const updated = { ...row, enabled: !enabled };
      const put = deferred<MCPClientInfo>();
      const stale = deferred<MCPClientInfo[]>();
      const fresh = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients
        .mockResolvedValueOnce([row])
        .mockResolvedValueOnce([row])
        .mockReturnValueOnce(stale.promise)
        .mockReturnValueOnce(fresh.promise)
        .mockResolvedValueOnce([updated]);
      apiMocks.updateMCPClient.mockReturnValueOnce(put.promise);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      let pending!: Promise<boolean>;
      act(() => {
        pending = old.result.current.updateClient(
          row.key,
          { enabled: enabled ? 0 : 1 },
          undefined,
          { current: enabled },
        );
      });
      expect(apiMocks.updateMCPClient).toHaveBeenCalledWith(row.key, {
        enabled: !enabled,
      });
      // The original modal must stay mounted for edits and retry.
      expect(old.result.current.pendingKeys.has(row.key)).toBe(false);
      old.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.pendingKeys.has(row.key)).toBe(true);
      let prior!: Promise<void>;
      await act(async () => {
        prior = result.current.refreshClients();
        await result.current.toggleEnabled(row);
        expect(
          await result.current.updateClient(row.key, { name: "stale" }),
        ).toBe(false);
        if (lost) put.reject(new Error("lost"));
        else put.resolve(updated);
        expect(await pending).toBe(false);
      });
      expect(result.current.unconfirmed.has(row.key)).toBe(true);
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(4);
      await act(async () => {
        stale.resolve([row]);
        await prior;
        await result.current.toggleEnabled(row);
        if (lost) fresh.reject(new Error("offline"));
        else fresh.resolve([updated]);
      });
      if (lost) {
        expect(result.current.error).toBe("mcp.loadError");
        expect(result.current.unconfirmed.has(row.key)).toBe(true);
        await act(async () => {
          await result.current.toggleEnabled(row);
          await result.current.refreshClients();
        });
      }
      expect(result.current.pendingKeys.size).toBe(0);
      expect(result.current.unconfirmed.size).toBe(0);
      expect(result.current.clients[0].enabled).toBe(!enabled);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      if (lost) apiMocks.updateMCPClient.mockResolvedValueOnce(row);
      else apiMocks.toggleMCPClient.mockResolvedValueOnce(row);
      await act(async () => {
        await result.current.toggleEnabled(updated);
      });
      if (lost) {
        expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
        expect(apiMocks.updateMCPClient).toHaveBeenLastCalledWith(row.key, {
          enabled,
        });
        expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      } else {
        expect(apiMocks.toggleMCPClient).toHaveBeenCalledExactlyOnceWith(
          row.key,
        );
        expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      }
      expect(result.current.clients[0].enabled).toBe(enabled);
    },
  );

  it.each([false, true])(
    "keeps a lost JSON intent through an early old read from %s until late commit",
    async (enabled) => {
      const row = makeClient({ key: "json-late-" + enabled, enabled });
      const target = { ...row, enabled: !enabled };
      const other = { ...row, key: "other" };
      apiMocks.listMCPClients.mockResolvedValue([row, other]);
      const write = deferred<MCPClientInfo>();
      apiMocks.updateMCPClient.mockReturnValueOnce(write.promise);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      let pending!: Promise<boolean>;
      act(() => {
        pending = old.result.current.updateClient(row.key, {
          enabled: !enabled,
        });
      });
      old.unmount();
      const replacement = renderHook(() => useMCP());
      await waitFor(() => expect(replacement.result.current.ready).toBe(true));
      await act(async () => {
        write.reject(new TypeError("offline"));
        await pending;
      });
      expect(replacement.result.current.unconfirmed.has(row.key)).toBe(true);
      replacement.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        await result.current.refreshClients();
        await result.current.toggleEnabled(row);
      });
      expect(result.current.unconfirmed).toEqual(new Set([row.key]));
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      apiMocks.getMCPClient.mockResolvedValueOnce(target);
      await act(async () => {
        await result.current.retrySwitch(row.key, !enabled);
      });
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      expect(result.current.unconfirmed.size).toBe(0);
      expect(result.current.clients[0]).toEqual(target);
    },
  );

  it.each([false, true])(
    "allows one explicit absolute retry for an uncommitted JSON edit from %s",
    async (enabled) => {
      const row = makeClient({ key: "retry-" + enabled, enabled });
      const target = { ...row, enabled: !enabled };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      apiMocks.updateMCPClient.mockRejectedValueOnce(
        new ApiError(503, "offline"),
      );
      await act(async () => {
        await old.result.current.updateClient(row.key, {
          name: "draft",
          enabled: !enabled,
        });
      });
      old.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.unconfirmed.has(row.key)).toBe(true);
      const check = deferred<MCPClientInfo>();
      apiMocks.getMCPClient
        .mockResolvedValueOnce({ ...target, key: "wrong" })
        .mockRejectedValueOnce(new Error("offline"))
        .mockReturnValueOnce(check.promise);
      apiMocks.updateMCPClient.mockResolvedValueOnce(target);
      await act(async () => {
        await result.current.retrySwitch(row.key, enabled);
        await result.current.retrySwitch(row.key, !enabled);
        await result.current.retrySwitch(row.key, !enabled);
        const retry = result.current.retrySwitch(row.key, !enabled);
        await result.current.retrySwitch(row.key, !enabled);
        expect(apiMocks.getMCPClient).toHaveBeenCalledTimes(3);
        expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
        check.resolve(row);
        await retry;
      });
      expect(apiMocks.updateMCPClient.mock.calls[1]).toEqual([
        row.key,
        { enabled: !enabled },
      ]);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      expect(result.current.unconfirmed.size).toBe(0);
      expect(result.current.clients[0]).toEqual(target);
    },
  );

  it.each(["agent", "revoked", "unmounted", "replaced", "late missing"])(
    "rechecks ownership before retrying a lost JSON intent (%s)",
    async (change) => {
      const row = makeClient({ key: "scoped-" + change });
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      apiMocks.updateMCPClient.mockRejectedValueOnce(new Error("lost"));
      await act(async () => {
        await old.result.current.updateClient(row.key, { enabled: true });
      });
      const lost = old.result.current.captureAccessError(row.key);
      old.unmount();
      const { result, rerender, unmount } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const read = deferred<MCPClientInfo>();
      apiMocks.getMCPClient.mockReturnValueOnce(read.promise);
      let retry!: Promise<void>;
      act(() => {
        retry = result.current.retrySwitch(row.key, true);
      });
      if (change === "agent") {
        agentState.selectedAgent = "agent-b";
        rerender();
        await waitFor(() => expect(result.current.ready).toBe(true));
        expect(result.current.unconfirmed.size).toBe(0);
      } else if (change === "late missing") {
        expect(apiMocks.getMCPClient).toHaveBeenCalledWith(row.key);
        act(() => lost({ status: 404 }));
        expect(result.current.retryTarget(row.key)).toBeUndefined();
      } else if (change === "unmounted") unmount();
      else if (change === "replaced") {
        apiMocks.listMCPClients
          .mockResolvedValueOnce([])
          .mockResolvedValue([{ ...row, name: "New client" }]);
        await act(async () => result.current.refreshClients());
        expect(result.current.clients).toEqual([]);
        await act(async () => result.current.refreshClients());
        expect(result.current.retryTarget(row.key)).toBeUndefined();
      }
      await act(async () => {
        if (change === "revoked") read.reject(new ApiError(403, "Forbidden"));
        else read.resolve(row);
        await retry;
      });
      if (change === "revoked") expect(result.current.ready).toBe(false);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      if (change !== "unmounted") unmount();
      agentState.selectedAgent = "agent-1";
      apiMocks.listMCPClients.mockResolvedValue([{ ...row, enabled: true }]);
      const next = renderHook(() => useMCP());
      await waitFor(() => expect(next.result.current.ready).toBe(true));
      expect(next.result.current.unconfirmed.size).toBe(0);
    },
  );

  it.each([403, 409, 422])(
    "does not retain a rejected JSON write (%s)",
    async (status) => {
      const row = makeClient();
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      apiMocks.updateMCPClient.mockRejectedValueOnce(
        new ApiError(status, "rejected"),
      );
      await act(async () => {
        await old.result.current.updateClient(row.key, { enabled: true });
      });
      old.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.unconfirmed.size).toBe(0);
    },
  );

  it.each([false, true])(
    "honors a reintroduced enabled field after a lost write from %s",
    async (initial) => {
      const desired = !initial;
      for (const gap of [{}, { enabled: null }]) {
        for (const landed of [false, true]) {
          const row = makeClient({
            key: `restore-${initial}-${landed}-${"enabled" in gap}`,
            enabled: initial,
          });
          const draft: { current: boolean | undefined } = { current: initial };
          let server = row;
          apiMocks.listMCPClients.mockResolvedValue([row]);
          apiMocks.getMCPClient.mockImplementation(async () => server);
          apiMocks.updateMCPClient
            .mockClear()
            .mockRejectedValueOnce(new TypeError("lost"))
            .mockImplementation(
              async (_: string, data: Partial<MCPClientInfo>) =>
                (server = { ...server, ...data }),
            );
          const { result, unmount } = renderHook(() => useMCP());
          await waitFor(() => expect(result.current.ready).toBe(true));
          const save = (
            changes: Parameters<typeof result.current.updateClient>[1],
          ) =>
            result.current.updateClient(
              row.key,
              changes,
              draft.current === undefined ? () => true : undefined,
              draft,
            );
          await act(async () => {
            expect(await save({ enabled: desired })).toBe(false);
            expect(
              await save({ enabled: desired ? "YES" : 0, name: "Renamed" }),
            ).toBe(true);
            expect(await save(gap)).toBe(true);
            if (landed) server = { ...server, enabled: desired };
            expect(await save({ enabled: desired ? 1 : "OFF" })).toBe(true);
          });
          expect(
            apiMocks.updateMCPClient.mock.calls.map(([, payload]) => payload),
          ).toEqual([
            { enabled: desired },
            { name: "Renamed" },
            {},
            landed ? {} : { enabled: desired },
          ]);
          expect(result.current.clients[0].enabled).toBe(desired);
          expect(draft.current).toBe(desired);
          unmount();
        }
      }
    },
  );

  it.each([false, true])(
    "keeps the filtered editor for newer input while a recovery rename from %s settles",
    async (enabled) => {
      const row = makeClient({
        key: "queue-" + enabled,
        enabled,
        name: "Demo MCP",
      });
      const renamed = { ...row, name: "Renamed" };
      const latest = {
        ...renamed,
        enabled: !enabled,
        description: "Next edit",
      };
      const draft: { current: boolean | undefined } = { current: enabled };
      const rename = deferred<MCPClientInfo>();
      const read = deferred<MCPClientInfo>();
      apiMocks.listMCPClients.mockResolvedValue([row]);
      apiMocks.getMCPClient
        .mockResolvedValueOnce(row)
        .mockReturnValueOnce(read.promise);
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockReturnValueOnce(rename.promise)
        .mockResolvedValueOnce(latest);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const { updateClient } = result.current;
      let current = true;
      let queued!: Promise<boolean>;
      await act(async () => {
        expect(
          await updateClient(row.key, { enabled: !enabled }, undefined, draft),
        ).toBe(false);
        const saving = updateClient(
          row.key,
          { name: renamed.name },
          () => current,
          draft,
        );
        await waitFor(() =>
          expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2),
        );
        current = false;
        rename.resolve(renamed);
        expect(await saving).toBe(true);
        queued = updateClient(
          row.key,
          {
            name: latest.name,
            description: latest.description,
            enabled: !enabled,
          },
          () => true,
          draft,
        );
      });
      expect(result.current.clients[0].name).toBe(row.name);
      expect(result.current.unconfirmed.has(row.key)).toBe(false);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
      await act(async () => {
        read.resolve(renamed);
        expect(await queued).toBe(true);
      });
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [row.key, { enabled: !enabled }],
        [row.key, { name: renamed.name }],
        [
          row.key,
          {
            name: latest.name,
            description: latest.description,
            enabled: !enabled,
          },
        ],
      ]);
      expect(result.current.clients[0]).toEqual(latest);
    },
  );

  it.each(["save", "discard", "agent", "denied"])(
    "preserves queued edits through a connecting poll until %s",
    async (outcome) => {
      agentState.selectedAgent = "poll-" + outcome;
      const row = makeClient({
        name: "Demo MCP",
        enabled: true,
        connection_status: "connecting",
      });
      const peer = { ...row, key: "other" };
      const active = { ...peer, connection_status: "active" };
      const renamed: MCPClientInfo = {
        ...row,
        name: "Renamed",
        connection_status: "active",
      };
      const changes = {
        name: renamed.name,
        description: "Next edit",
        enabled: false,
      };
      const saved = { ...renamed, ...changes, connection_status: "disabled" };
      const draft: { current: boolean | undefined } = { current: true };
      const put = deferred<MCPClientInfo>();
      const read = deferred<MCPClientInfo>();
      apiMocks.listMCPClients
        .mockResolvedValueOnce([row, peer])
        .mockResolvedValue([renamed, active]);
      apiMocks.getMCPClient
        .mockResolvedValueOnce(row)
        .mockReturnValueOnce(read.promise);
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockReturnValueOnce(put.promise)
        .mockResolvedValueOnce(saved);
      vi.useFakeTimers();
      try {
        const { result, rerender } = renderHook(() => useMCP());
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
        const { updateClient, releaseEditor } = result.current;
        let current = true;
        let queued!: Promise<boolean>;
        await act(async () => {
          expect(
            await updateClient(row.key, { enabled: false }, undefined, draft),
          ).toBe(false);
          const saving = updateClient(
            row.key,
            { name: renamed.name },
            () => current,
            draft,
          );
          await vi.advanceTimersByTimeAsync(0);
          expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
          current = false;
          put.resolve(renamed);
          expect(await saving).toBe(true);
          queued = updateClient(row.key, changes, () => true, draft);
        });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1000);
        });
        expect(result.current.clients[1]).toEqual(active);
        expect(result.current.clients[0].connection_status).toBe("active");
        expect(result.current.clients[0].name).toBe(row.name);
        if (outcome === "agent") {
          agentState.selectedAgent = "other-agent";
          rerender();
        }
        if (outcome === "discard") act(() => releaseEditor(row.key, draft));
        await act(async () => {
          if (outcome === "denied") read.reject(new ApiError(403, "denied"));
          else read.resolve(renamed);
          expect(await queued).toBe(outcome === "save");
        });
        if (outcome === "save") {
          expect(apiMocks.updateMCPClient).toHaveBeenLastCalledWith(
            row.key,
            changes,
          );
          expect(result.current.clients[0]).toEqual(saved);
        } else {
          expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
          if (outcome === "denied") expect(result.current.clients).toEqual([]);
          else expect(result.current.clients[0]).toEqual(renamed);
        }
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each([false, true])(
    "hands an unresolved editor back to the page after rename from %s without widening a close retry",
    async (enabled) => {
      const row = makeClient({ key: "exit-" + enabled, enabled });
      const renamed = { ...row, name: "Renamed" };
      const draft: { current: boolean | undefined } = { current: enabled };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockRejectedValueOnce(new ApiError(503, "rename failed"))
        .mockResolvedValueOnce(renamed);
      apiMocks.getMCPClient.mockResolvedValue(row);
      const { updateClient } = result.current;
      const rename = () =>
        updateClient(
          row.key,
          { name: renamed.name, enabled: !enabled },
          () => true,
          draft,
        );
      await act(async () => {
        expect(
          await updateClient(row.key, { enabled: !enabled }, undefined, draft),
        ).toBe(false);
        expect(await rename()).toBe(false);
        expect(await rename()).toBe(true);
      });
      expect(
        apiMocks.updateMCPClient.mock.calls.map(([, payload]) => payload),
      ).toEqual([
        { enabled: !enabled },
        { name: renamed.name },
        { name: renamed.name },
      ]);
      expect(result.current.unconfirmed.has(row.key)).toBe(false);
      apiMocks.listMCPClients.mockResolvedValue([renamed]);
      await act(async () => result.current.releaseEditor(row.key, draft));
      expect(result.current.retryTarget(row.key)).toBe(!enabled);
      await act(() => result.current.toggleEnabled(renamed));
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      apiMocks.getMCPClient.mockResolvedValue({
        ...renamed,
        enabled: !enabled,
      });
      await act(() => result.current.retrySwitch(row.key, !enabled));
      expect(result.current.unconfirmed.has(row.key)).toBe(false);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(3);
    },
  );

  it.each([false, true])(
    "locks a replacement card until the detached save from %s settles and verifies",
    async (enabled) => {
      const row = makeClient({ key: "detach-" + enabled, enabled });
      const draft: { current: boolean | undefined } = { current: enabled };
      const put = deferred<MCPClientInfo>();
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      apiMocks.updateMCPClient.mockReturnValueOnce(put.promise);
      let pending!: Promise<boolean>;
      act(() => {
        pending = result.current.updateClient(
          row.key,
          { enabled: !enabled },
          undefined,
          draft,
        );
      });
      expect(result.current.pendingKeys.has(row.key)).toBe(false);
      act(() => result.current.releaseEditor(row.key, draft));
      expect(result.current.pendingKeys.has(row.key)).toBe(true);
      await act(() => result.current.toggleEnabled(row));
      await act(async () => {
        put.reject(new Error("lost"));
        expect(await pending).toBe(false);
      });
      expect(result.current.pendingKeys.has(row.key)).toBe(false);
      expect(result.current.retryTarget(row.key)).toBe(!enabled);
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      apiMocks.listMCPClients.mockResolvedValue([
        { ...row, enabled: !enabled },
      ]);
      await act(() => result.current.refreshClients());
      expect(result.current.unconfirmed.has(row.key)).toBe(false);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
    },
  );

  it.each([false, true])(
    "never replays the lost switch from %s while renaming, then verifies on close",
    async (enabled) => {
      const row = makeClient({ key: "rename-" + enabled, enabled });
      const renamed = { ...row, name: "Renamed" };
      const draft: { current: boolean | undefined } = { current: enabled };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockResolvedValueOnce(renamed);
      apiMocks.getMCPClient.mockResolvedValueOnce(row);
      await act(async () => {
        const { updateClient, markUnknown, refreshClients } = result.current;
        await updateClient(row.key, { enabled: !enabled }, undefined, draft);
        expect(
          await updateClient(
            row.key,
            { enabled: !enabled, name: "Renamed" },
            () => true,
            draft,
          ),
        ).toBe(true);
        expect(draft.current).toBeUndefined();
        markUnknown(row.key);
        await refreshClients();
      });
      expect(apiMocks.updateMCPClient.mock.calls[1]).toEqual([
        row.key,
        { name: "Renamed" },
      ]);
      expect(result.current.unconfirmed.has(row.key)).toBe(true);
      apiMocks.listMCPClients.mockResolvedValueOnce([
        { ...renamed, enabled: !enabled },
      ]);
      await act(() => result.current.refreshClients());
      expect(result.current.unconfirmed.size).toBe(0);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
    },
  );

  it.each([false, true])(
    "keeps the next switch absolute after undoing an unobserved edit from %s",
    async (enabled) => {
      const row = makeClient({ key: "undo-" + enabled, enabled });
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockResolvedValueOnce(row)
        .mockResolvedValueOnce({ ...row, enabled: !enabled });
      apiMocks.getMCPClient.mockResolvedValueOnce(row);
      await act(async () => {
        const { updateClient, toggleEnabled } = result.current;
        await updateClient(row.key, { enabled: !enabled });
        expect(await updateClient(row.key, { enabled }, () => true)).toBe(true);
        await toggleEnabled(row);
      });
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [row.key, { enabled: !enabled }],
        [row.key, {}],
        [row.key, { enabled: !enabled }],
      ]);
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    },
  );

  it("does not repeat a lost explicit retry after a later matching read", async () => {
    const row = makeClient({ key: "repeat-retry" });
    apiMocks.listMCPClients.mockResolvedValue([row]);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    apiMocks.updateMCPClient
      .mockRejectedValueOnce(new Error("lost"))
      .mockRejectedValueOnce(new Error("lost again"));
    apiMocks.getMCPClient.mockResolvedValueOnce(row);
    await act(async () => {
      await result.current.updateClient(row.key, { enabled: true });
      result.current.markUnknown(row.key);
      await result.current.refreshClients();
      await result.current.retrySwitch(row.key, true);
      await result.current.refreshClients();
      await result.current.toggleEnabled(row);
    });
    expect(result.current.unconfirmed.has(row.key)).toBe(true);
    apiMocks.listMCPClients.mockResolvedValueOnce([{ ...row, enabled: true }]);
    await act(() => result.current.refreshClients());
    expect(result.current.unconfirmed.size).toBe(0);
    expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
    expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
  });

  it.each([true, false])(
    "never flips after a disconnected PUT outlives retry and a later switch from %s",
    async (initial) => {
      const row = makeClient({ key: "race-" + initial, enabled: initial });
      let server = initial;
      const read = () => ({ ...row, enabled: server });
      apiMocks.listMCPClients.mockImplementation(async () => [read()]);
      apiMocks.getMCPClient.mockImplementation(async () => read());
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new TypeError("offline"))
        .mockImplementation(async (_key, body: { enabled: boolean }) => {
          server = body.enabled;
          return read();
        });
      apiMocks.toggleMCPClient.mockImplementation(async () => {
        server = !server;
        return read();
      });
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      await act(async () => {
        expect(
          await old.result.current.updateClient(row.key, { enabled: !initial }),
        ).toBe(false);
      });
      old.unmount();
      const view = renderHook(() => useMCP());
      await waitFor(() => expect(view.result.current.ready).toBe(true));
      await act(() => view.result.current.retrySwitch(row.key, !initial));
      expect(view.result.current.clients[0].enabled).toBe(!initial);
      expect(view.result.current.unconfirmed.size).toBe(0);
      await act(() =>
        view.result.current.toggleEnabled(view.result.current.clients[0]),
      );
      expect(server).toBe(initial);
      view.unmount();

      // A later visit also cannot prove the original request has terminated.
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      server = !initial;
      expect(result.current.clients[0].enabled).toBe(initial);
      await act(() => result.current.toggleEnabled(result.current.clients[0]));
      expect(server).toBe(!initial);
      expect(result.current.clients[0].enabled).toBe(!initial);
      expect(apiMocks.updateMCPClient.mock.calls).toEqual(
        [!initial, !initial, initial, !initial].map((enabled) => [
          row.key,
          { enabled },
        ]),
      );
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
      agentState.selectedAgent = "agent-b";
      rerender();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(() => result.current.toggleEnabled(result.current.clients[0]));
      expect(apiMocks.toggleMCPClient).toHaveBeenCalledExactlyOnceWith(row.key);
    },
  );

  it.each([false, true])(
    "repairs a rejected switch by name only, never inverting or replaying it (%s)",
    async (initial) => {
      const row = makeClient({
        key: "conflict-" + initial,
        name: "OtherKey",
        enabled: initial,
      });
      const other = makeClient({ key: row.name, name: "Other" });
      const renamed = { ...row, name: "Resolved" };
      apiMocks.listMCPClients.mockResolvedValue([row, other]);
      apiMocks.toggleMCPClient.mockRejectedValueOnce(new Error("offline"));
      apiMocks.getMCPClient.mockResolvedValue(row);
      apiMocks.updateMCPClient.mockRejectedValueOnce(
        new ApiError(400, "conflict"),
      );
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      await act(() => old.result.current.toggleEnabled(row));
      expect(old.result.current.canRepairName(row.key)).toBe(false);
      await act(() => old.result.current.retrySwitch(row.key, !initial));
      await act(() => old.result.current.refreshClients());
      old.unmount();
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.canRepairName(row.key)).toBe(true);
      expect(result.current.canRepairName(other.key)).toBe(false);
      const read = deferred<MCPClientInfo>();
      apiMocks.getMCPClient
        .mockReturnValueOnce(read.promise)
        .mockResolvedValueOnce(renamed);
      apiMocks.updateMCPClient.mockResolvedValueOnce(renamed);
      await act(async () => {
        await result.current.repairName(row.key, initial, "wrong");
        const rename = result.current.repairName(
          row.key,
          !initial,
          " Resolved ",
        );
        await result.current.repairName(row.key, !initial, "duplicate");
        await result.current.retrySwitch(row.key, !initial);
        await result.current.toggleEnabled(row);
        expect(apiMocks.getMCPClient).toHaveBeenCalledTimes(2);
        read.resolve(row);
        await rename;
      });
      expect(result.current.clients).toEqual([renamed, other]);
      expect(result.current.retryTarget(row.key)).toBe(!initial);
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [row.key, { enabled: !initial }],
        [row.key, { name: renamed.name }],
      ]);
      apiMocks.getMCPClient.mockResolvedValueOnce(renamed);
      apiMocks.updateMCPClient.mockResolvedValueOnce({
        ...renamed,
        enabled: !initial,
      });
      await act(() => result.current.retrySwitch(row.key, !initial));
      expect(result.current.unconfirmed.size).toBe(0);
      expect(apiMocks.updateMCPClient).toHaveBeenLastCalledWith(row.key, {
        enabled: !initial,
      });
      expect(apiMocks.toggleMCPClient).toHaveBeenCalledExactlyOnceWith(row.key);
      // A late first request can still land. Keep absolute writes on this key only.
      apiMocks.updateMCPClient.mockResolvedValueOnce(renamed);
      await act(() => result.current.toggleEnabled(result.current.clients[0]));
      expect(apiMocks.updateMCPClient).toHaveBeenLastCalledWith(row.key, {
        enabled: initial,
      });
      apiMocks.toggleMCPClient.mockResolvedValueOnce({
        ...other,
        enabled: !other.enabled,
      });
      await act(() => result.current.toggleEnabled(other));
      expect(apiMocks.toggleMCPClient).toHaveBeenLastCalledWith(other.key);
    },
  );

  it.each(["late", "denied", "switched"])(
    "protects name recovery for a lost JSON save (%s)",
    async (mode) => {
      agentState.selectedAgent = "repair-" + mode;
      const row = makeClient({ key: "name-" + mode, enabled: false });
      const renamed = { ...row, name: "New" };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("offline"))
        .mockRejectedValueOnce(new ApiError(409, "conflict"));
      apiMocks.getMCPClient.mockResolvedValue(row);
      const old = renderHook(() => useMCP());
      await waitFor(() => expect(old.result.current.ready).toBe(true));
      await act(async () => {
        await old.result.current.updateClient(row.key, {
          enabled: true,
          description: "draft",
        });
      });
      old.unmount();
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(() => result.current.retrySwitch(row.key, true));
      expect(result.current.canRepairName(row.key)).toBe(true);
      const read = deferred<MCPClientInfo>();
      apiMocks.getMCPClient.mockReturnValueOnce(read.promise);
      let pending!: Promise<void>;
      act(() => {
        pending = result.current.repairName(row.key, true, renamed.name);
      });
      if (mode === "switched") {
        agentState.selectedAgent = "agent-b";
        rerender();
        await waitFor(() => expect(result.current.ready).toBe(true));
      }
      if (mode === "denied")
        apiMocks.updateMCPClient.mockRejectedValueOnce(
          new ApiError(403, "raw"),
        );
      if (mode === "late") {
        apiMocks.updateMCPClient.mockResolvedValueOnce(renamed);
        apiMocks.getMCPClient.mockRejectedValueOnce(new ApiError(503, "raw"));
      }
      await act(async () => {
        read.resolve(row);
        await pending;
      });
      if (mode === "late") {
        expect(messageMock.error).toHaveBeenLastCalledWith("mcp.loadError");
        expect(result.current.retryTarget(row.key)).toBe(true);
        apiMocks.getMCPClient.mockResolvedValueOnce({
          ...renamed,
          enabled: true,
        });
        await act(() => result.current.repairName(row.key, true, renamed.name));
        expect(result.current.unconfirmed.size).toBe(0);
      }
      if (mode === "denied") expect(result.current.ready).toBe(false);
      if (mode !== "late") {
        agentState.selectedAgent = "repair-" + mode;
        apiMocks.listMCPClients.mockResolvedValue([
          { ...renamed, enabled: true },
        ]);
        rerender();
        await act(() => result.current.refreshClients());
        await waitFor(() => expect(result.current.unconfirmed.size).toBe(0));
      }
      expect(apiMocks.updateMCPClient.mock.calls.slice(2)).toEqual(
        mode === "switched" ? [] : [[row.key, { name: "New" }]],
      );
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    },
  );

  it("distinguishes failed retry reads, denied reads and failed writes", async () => {
    const row = makeClient({ key: "retry-diagnostic" });
    apiMocks.listMCPClients.mockResolvedValue([row]);
    apiMocks.updateMCPClient
      .mockRejectedValueOnce(new TypeError("lost"))
      .mockRejectedValueOnce(new ApiError(409, "conflict"));
    apiMocks.getMCPClient
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(row)
      .mockRejectedValueOnce(new ApiError(403, "denied"));
    const old = renderHook(() => useMCP());
    await waitFor(() => expect(old.result.current.ready).toBe(true));
    await act(async () => {
      await old.result.current.updateClient(row.key, { enabled: true });
    });
    old.unmount();
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(() => result.current.retrySwitch(row.key, true));
    expect(messageMock.error).toHaveBeenLastCalledWith("mcp.loadError");
    expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
    await act(() => result.current.retrySwitch(row.key, true));
    expect(messageMock.error).toHaveBeenLastCalledWith("mcp.updateError");
    expect(result.current.retryTarget(row.key)).toBe(true);
    await act(() => result.current.retrySwitch(row.key, true));
    expect(result.current.ready).toBe(false);
    await act(() => result.current.toggleEnabled(row));
    expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
    expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    apiMocks.listMCPClients.mockResolvedValue([{ ...row, enabled: true }]);
    await act(() => result.current.refreshClients());
    expect(result.current.unconfirmed.size).toBe(0);
  });

  it.each(["revoked", "different agent", "return to agent"])(
    "scopes an in-flight JSON PUT to its agent and grant (%s)",
    async (scenario) => {
      const row = makeClient();
      const put = deferred<MCPClientInfo>();
      apiMocks.listMCPClients.mockResolvedValue([row]);
      apiMocks.updateMCPClient.mockReturnValueOnce(put.promise);
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      let pending!: Promise<boolean>;
      act(() => {
        pending = result.current.updateClient(row.key, { enabled: "On" });
      });
      agentState.selectedAgent = "agent-b";
      rerender();
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.pendingKeys.has(row.key)).toBe(false);
      if (scenario !== "different agent") {
        agentState.selectedAgent = "agent-1";
        rerender();
        await waitFor(() => expect(result.current.ready).toBe(true));
        expect(result.current.pendingKeys.has(row.key)).toBe(true);
        if (scenario === "revoked")
          act(() => result.current.captureAccessError()({ status: 403 }));
      }
      const count = apiMocks.listMCPClients.mock.calls.length;
      apiMocks.listMCPClients.mockResolvedValueOnce([
        { ...row, enabled: true },
      ]);
      await act(async () => {
        put.resolve({ ...row, enabled: true });
        expect(await pending).toBe(false);
      });
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(
        count + Number(scenario === "return to agent"),
      );
      if (scenario === "revoked") {
        expect(result.current.ready).toBe(false);
        expect(result.current.clients).toEqual([]);
        expect(result.current.error).toBe("mcp.accessDenied");
      } else
        expect(result.current.clients[0].enabled).toBe(
          scenario === "return to agent",
        );
      expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    },
  );

  it("does not revive a revoked replacement view when an earlier toggle settles", async () => {
    const row = makeClient();
    apiMocks.listMCPClients.mockResolvedValue([row]);
    const patch = deferred<MCPClientInfo>();
    apiMocks.toggleMCPClient.mockReturnValueOnce(patch.promise);
    const old = renderHook(() => useMCP());
    await waitFor(() => expect(old.result.current.ready).toBe(true));
    let pending!: Promise<void>;
    act(() => {
      pending = old.result.current.toggleEnabled(row);
    });
    old.unmount();
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => result.current.captureAccessError()({ status: 403 }));
    await act(async () => {
      patch.resolve({ ...row, enabled: true });
      await pending;
      await result.current.toggleEnabled(row);
    });
    expect(result.current.ready).toBe(false);
    expect(result.current.clients).toEqual([]);
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(2);
    expect(apiMocks.toggleMCPClient).toHaveBeenCalledOnce();
  });

  it.each([true, false])(
    "tracks equivalent JSON values and an explicit undo from %s",
    (original) => {
      const inputs = original
        ? [false, 0, "0", "FaLsE", "off", "N", "No", "F"]
        : [true, 1, "1", "TRUE", "On", "Y", "yes", "T"];
      for (const input of inputs) {
        const changed = enabledEdit(input, original);
        expect(changed).toBe(!original);
        expect(enabledEdit(input, !original)).toBeUndefined();
        expect(enabledEdit(original, !original)).toBe(original);
        expect(enabledEdit(input, undefined)).toBe(!original);
        expect(enabledEdit(original, undefined)).toBe(original);
      }
      for (const missing of [null, undefined]) {
        expect(enabledEdit(missing, original)).toBeUndefined();
        expect(enabledEdit(missing, undefined)).toBeUndefined();
      }
      for (const invalid of [
        "",
        " false",
        "0 ",
        "01",
        "1.0",
        "invalid",
        2,
        -1,
        0.5,
        [],
        ["true"],
        {},
      ])
        expect(enabledEdit(invalid, original)).toBeNull();
    },
  );

  it.each([true, false])(
    "normalizes the draft before both writes from %s, with or without a receipt",
    async (initial) => {
      const row = makeClient({ key: "normalize-" + initial, enabled: initial });
      const changed = { ...row, enabled: !initial };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const draft: { current: boolean | undefined } = { current: initial };
      const edit = (value: unknown) =>
        result.current.updateClient(
          row.key,
          { enabled: value },
          draft.current === undefined ? () => true : undefined,
          draft,
        );
      for (const lost of [false, true]) {
        for (const raw of initial ? [0, "Off"] : [1, "Yes"]) {
          apiMocks.updateMCPClient.mockClear();
          if (lost) {
            apiMocks.updateMCPClient.mockRejectedValueOnce(new Error("lost"));
            apiMocks.getMCPClient.mockResolvedValueOnce(changed);
          } else apiMocks.updateMCPClient.mockResolvedValueOnce(changed);
          apiMocks.updateMCPClient.mockResolvedValueOnce(row);
          await act(async () => {
            expect(await edit(raw)).toBe(!lost);
            expect(draft.current).toBe(lost ? undefined : !initial);
            expect(await edit(initial)).toBe(true);
          });
          expect(draft.current).toBe(initial);
          expect(apiMocks.updateMCPClient.mock.calls).toEqual([
            [row.key, { enabled: !initial }],
            [row.key, { enabled: initial }],
          ]);
        }
      }
      apiMocks.updateMCPClient.mockClear();
      apiMocks.updateMCPClient
        .mockResolvedValueOnce(changed)
        .mockResolvedValueOnce(changed);
      await act(async () => {
        expect(await edit("invalid")).toBe(false);
        expect(await edit(initial ? "1" : "0")).toBe(true);
        expect(await edit(initial ? "on" : "off")).toBe(true);
      });
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [row.key, {}],
        [row.key, {}],
      ]);
      expect(result.current.clients[0].enabled).toBe(!initial);
    },
  );

  it.each([true, false])(
    "requires a matching receipt or read for an edit to %s",
    async (enabled) => {
      const row = makeClient({ key: "receipt-" + enabled, enabled: !enabled });
      const changed = { ...row, enabled };
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      apiMocks.updateMCPClient
        .mockResolvedValueOnce(row)
        .mockResolvedValueOnce(undefined);
      apiMocks.getMCPClient
        .mockResolvedValueOnce(row)
        .mockResolvedValueOnce(changed);
      await act(async () => {
        expect(await result.current.updateClient(row.key, { enabled })).toBe(
          false,
        );
      });
      expect(result.current.clients[0].enabled).toBe(!enabled);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
      await act(async () => {
        expect(await result.current.updateClient(row.key, { enabled })).toBe(
          true,
        );
      });
      expect(result.current.clients[0].enabled).toBe(enabled);
      expect(apiMocks.getMCPClient).toHaveBeenCalledTimes(2);
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(2);
    },
  );

  it.each([true, false])(
    "reconciles an explicit undo to %s after a lost JSON save receipt",
    async (enabled) => {
      const original = makeClient({ key: "reconcile-" + enabled, enabled });
      const changed = { ...original, enabled: !enabled };
      apiMocks.listMCPClients.mockResolvedValue([original]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const { updateClient } = result.current;
      apiMocks.updateMCPClient
        .mockRejectedValueOnce(new Error("lost"))
        .mockResolvedValueOnce(original)
        .mockResolvedValueOnce({ ...original, name: "Renamed" });
      apiMocks.getMCPClient
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce(changed)
        .mockResolvedValueOnce(original);
      await act(async () => {
        expect(await updateClient(original.key, { enabled: !enabled })).toBe(
          false,
        );
        expect(await updateClient(original.key, { enabled }, () => true)).toBe(
          false,
        );
        expect(apiMocks.updateMCPClient).toHaveBeenCalledOnce();
        expect(await updateClient(original.key, { enabled }, () => true)).toBe(
          true,
        );
        expect(
          await updateClient(
            original.key,
            { enabled, name: "Renamed" },
            () => true,
          ),
        ).toBe(true);
      });
      expect(apiMocks.updateMCPClient.mock.calls).toEqual([
        [original.key, { enabled: !enabled }],
        [original.key, { enabled }],
        [original.key, { name: "Renamed" }],
      ]);
      expect(result.current.clients[0]).toMatchObject({
        enabled,
        name: "Renamed",
      });
    },
  );

  it.each(["edit", "agent", "denied", "wrong key"])(
    "does not write through a superseded recovery read (%s)",
    async (reason) => {
      const row = makeClient();
      apiMocks.listMCPClients.mockResolvedValue([row]);
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const read = deferred<MCPClientInfo>();
      apiMocks.getMCPClient.mockReturnValueOnce(read.promise);
      let current = true;
      const pending = result.current.updateClient(
        row.key,
        { enabled: true },
        () => current,
      );
      expect(apiMocks.getMCPClient).toHaveBeenCalledWith(row.key);
      if (reason === "edit") current = false;
      if (reason === "agent") {
        agentState.selectedAgent = "agent-b";
        rerender();
      }
      await act(async () => {
        if (reason === "denied") read.reject(new ApiError(403, "Forbidden"));
        else
          read.resolve(reason === "wrong key" ? { ...row, key: "other" } : row);
        expect(await pending).toBe(false);
      });
      expect(apiMocks.updateMCPClient).not.toHaveBeenCalled();
      if (reason === "denied")
        expect(result.current.canStillEdit()).toBe(false);
    },
  );

  it("keeps HTTP bodies out of creation errors from the real request adapter", async () => {
    apiMocks.listMCPClients.mockResolvedValue([]);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        Response.json({ detail: "private-fixture" }, { status: 500 }),
      );
    try {
      apiMocks.createMCPClient.mockImplementationOnce(() =>
        request("/mcp", { method: "POST", retries: 0 }),
      );
      await act(async () => {
        expect(
          await result.current.createClient("key", {
            name: "Demo",
            command: "demo",
          }),
        ).toBe(false);
      });
      expect(fetchMock).toHaveBeenCalledOnce();
      expect(messageMock.error).toHaveBeenCalledExactlyOnceWith(
        "mcp.createError",
      );
      expect(result.current.ready).toBe(true);
    } finally {
      fetchMock.mockRestore();
    }
  });
  it("polls a reconnect until active without remounting the cards", async () => {
    const client = makeClient({ enabled: true, connection_status: "failed" });
    const active = { ...client, connection_status: "active" };
    apiMocks.listMCPClients
      .mockResolvedValueOnce([client])
      .mockResolvedValue([active]);
    apiMocks.reconnectMCPClient.mockResolvedValue({
      ...client,
      connection_status: "connecting",
    });
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    vi.useFakeTimers();
    try {
      await act(() => result.current.reconnectClient(client.key));
      expect(result.current.loading).toBe(false);
      expect(result.current.clients[0].connection_status).toBe("connecting");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(result.current.clients).toEqual([active]);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["resolve", "reject"])(
    "ignores a late reconnect after disabling the client (%s)",
    async (outcome) => {
      const client = makeClient({ enabled: true, connection_status: "failed" });
      const disabled = makeClient({ connection_status: "disabled" });
      const pending = deferred<MCPClientInfo>();
      apiMocks.listMCPClients.mockResolvedValue([client]);
      apiMocks.reconnectMCPClient.mockReturnValue(pending.promise);
      apiMocks.toggleMCPClient.mockResolvedValue(disabled);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const reconnect = result.current.reconnectClient(client.key);
      await act(() => result.current.toggleEnabled(client));
      await act(async () => {
        if (outcome === "resolve")
          pending.resolve({ ...client, connection_status: "active" });
        else pending.reject(new Error("late error"));
        expect(await reconnect).toBeUndefined();
      });
      expect(result.current.clients).toEqual([disabled]);
      expect(messageMock.error).not.toHaveBeenCalled();
    },
  );

  it("keeps polling after a failed request until the client is active", async () => {
    const client = makeClient({
      enabled: true,
      connection_status: "connecting",
    });
    const active = { ...client, connection_status: "active" };
    apiMocks.listMCPClients
      .mockResolvedValueOnce([client])
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValue([active]);
    vi.useFakeTimers();
    try {
      const { result } = renderHook(() => useMCP());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(2);
      expect(result.current.clients).toEqual([client]);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(result.current.clients).toEqual([active]);
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("updates the saved policy summary without reloading the client list", async () => {
    const client = makeClient({
      enabled: true,
      connection_status: "connecting",
    });
    apiMocks.listMCPClients.mockResolvedValue([client]);
    const policy = {
      default_effect: "deny" as const,
      client_overrides: [],
      tool_defaults: [{ tool_name: "echo", effect: "allow" as const }],
      tool_overrides: [],
      unmanaged_rules_count: 0,
    };
    apiMocks.updateMCPPolicy.mockResolvedValue(policy);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      expect(await result.current.updatePolicy(client.key, policy)).toBe(true);
    });
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
    expect(result.current.clients).toEqual([
      {
        ...client,
        access_summary: { default_effect: "deny", overrides_count: 1 },
      },
    ]);
  });

  it.each(["failed", "inactive"] as const)(
    "follows a delayed watcher reconnect after saving a %s client's policy",
    async (status) => {
      const client = makeClient({ enabled: true, connection_status: status });
      apiMocks.listMCPClients
        .mockResolvedValueOnce([client])
        .mockResolvedValueOnce([client])
        .mockResolvedValueOnce([client])
        .mockResolvedValueOnce([{ ...client, connection_status: "connecting" }])
        .mockResolvedValue([{ ...client, connection_status: "active" }]);
      apiMocks.updateMCPPolicy.mockResolvedValue(savedPolicy);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      vi.useFakeTimers();
      try {
        await act(async () => {
          await result.current.updatePolicy(client.key, savedPolicy);
        });
        for (const expected of [status, status, "connecting", "active"]) {
          await act(async () => {
            await vi.advanceTimersByTimeAsync(1000);
          });
          expect(result.current.clients[0].connection_status).toBe(expected);
          expect(result.current.loading).toBe(false);
        }
        expect(apiMocks.reconnectMCPClient).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each(["create", "update", "enable"])(
    "follows watcher recovery after a failed connection on %s",
    async (action) => {
      const client = makeClient({ enabled: action !== "enable" });
      const failed = makeClient({ enabled: true, connection_status: "failed" });
      const connecting = { ...failed, connection_status: "connecting" };
      const active = { ...failed, connection_status: "active" };
      apiMocks.listMCPClients.mockResolvedValueOnce(
        action === "create" ? [] : [client],
      );
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      vi.useFakeTimers();
      try {
        await act(async () => {
          if (action === "create") {
            apiMocks.listMCPClients.mockResolvedValueOnce([failed]);
            await result.current.createClient(client.key, {
              name: client.name,
              command: client.command,
              enabled: true,
            });
          } else if (action === "enable") {
            apiMocks.toggleMCPClient.mockResolvedValue(failed);
            await result.current.toggleEnabled(client);
          } else {
            apiMocks.updateMCPClient.mockResolvedValue(connecting);
            await result.current.updateClient(client.key, { enabled: true });
          }
        });
        // A slow connection must retain the full recovery window.
        if (action === "update") {
          for (let i = 0; i < 4; i++)
            apiMocks.listMCPClients.mockResolvedValueOnce([connecting]);
          apiMocks.listMCPClients.mockResolvedValueOnce([failed]);
        }
        apiMocks.listMCPClients
          .mockResolvedValueOnce([failed])
          .mockResolvedValue([active]);
        const polls = action === "update" ? 7 : 2;
        for (let i = 0; i < polls; i++) {
          await act(async () => {
            await vi.advanceTimersByTimeAsync(1000);
          });
        }
        expect(result.current.clients).toEqual([active]);
        expect(apiMocks.reconnectMCPClient).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it.each(["offline", "failed", "agent switch"])(
    "limits policy checks on %s",
    async (mode) => {
      const client = makeClient({ enabled: true, connection_status: "failed" });
      apiMocks.listMCPClients.mockResolvedValue([client]);
      apiMocks.updateMCPPolicy.mockResolvedValue(savedPolicy);
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      vi.useFakeTimers();
      try {
        await act(async () => {
          await result.current.updatePolicy(client.key, savedPolicy);
        });
        if (mode === "offline")
          apiMocks.listMCPClients.mockRejectedValue(new Error("offline"));
        if (mode === "agent switch") {
          agentState.selectedAgent = "agent-2";
          await act(async () => {
            rerender();
          });
        }
        for (let i = 0; i < 6; i++) {
          await act(async () => {
            await vi.advanceTimersByTimeAsync(8000);
          });
        }
        expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(
          mode === "agent switch" ? 2 : 5,
        );
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it("rechecks a single client on open without overwriting a newer toggle", async () => {
    const client = makeClient({ enabled: true, connection_status: "failed" });
    apiMocks.listMCPClients.mockResolvedValue([client]);
    const active = { ...client, connection_status: "active" };
    const pending = deferred<MCPClientInfo>();
    apiMocks.getMCPClient
      .mockResolvedValueOnce(active)
      .mockReturnValueOnce(pending.promise);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(() => result.current.refreshConnection(client));
    expect(result.current.clients[0].connection_status).toBe("active");
    const disabled = makeClient({ connection_status: "disabled" });
    apiMocks.toggleMCPClient.mockResolvedValue(disabled);
    const refresh = result.current.refreshConnection(result.current.clients[0]);
    await act(() => result.current.toggleEnabled(client));
    await act(async () => {
      pending.resolve(client);
      await refresh;
    });
    expect(result.current.clients).toEqual([disabled]);
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
  });

  beforeEach(() => {
    agentState.selectedAgent = "agent-1";
    agentState.agents = [];
    harnessRegistry.syncCatalog([]);
    hoisted.discover.mockReset().mockResolvedValue(discovery);
    vi.clearAllMocks();
    apiMocks.reconnectMCPClient.mockReset();
    apiMocks.getMCPClient.mockReset();
    apiMocks.listMCPClients.mockReset();
    apiMocks.createMCPClient.mockReset();
    apiMocks.updateMCPClient.mockReset();
    apiMocks.toggleMCPClient.mockReset();
    apiMocks.deleteMCPClient.mockReset();
    apiMocks.updateMCPPolicy.mockReset();
    messageMock.success.mockReset();
    messageMock.error.mockReset();
    messageMock.warning.mockReset();

    apiMocks.listMCPClients.mockResolvedValue([]);
  });

  it("skips local backends and unauthorized external backends", async () => {
    agentState.agents = [
      {
        id: "agent-1",
        backend: "qwenpaw",
        backend_capabilities: { provider_mcp_discovery: true },
      },
    ];
    const { result, rerender } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    agentState.agents[0].backend = "external";
    rerender();
    await act(async () => {
      await result.current.refreshProvider();
    });
    expect(hoisted.discover).not.toHaveBeenCalled();
    expect(result.current.providerLoading).toBe(false);
    expect(result.current.providerServers).toEqual([]);
  });

  it.each([false, true])(
    "keeps confirmed toggles across a late deletion refresh (%s)",
    async (enabled) => {
      const row = makeClient({ enabled }),
        second = makeClient({ key: "two" });
      const late = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients
        .mockResolvedValueOnce([row, second])
        .mockReturnValueOnce(late.promise);
      apiMocks.toggleMCPClient.mockResolvedValueOnce({
        ...row,
        enabled: !enabled,
      });
      apiMocks.deleteMCPClient.mockResolvedValueOnce({});
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      let pending!: Promise<void>;
      await act(async () => {
        pending = result.current.deleteClient(second);
      });
      expect(result.current.loading).toBe(true);
      await act(async () => {
        await result.current.toggleEnabled(row);
      });
      await act(async () => {
        late.resolve([row]);
        await pending;
      });
      expect(result.current.clients).toEqual([{ ...row, enabled: !enabled }]);
      expect(apiMocks.toggleMCPClient).toHaveBeenCalledTimes(1);
    },
  );

  it.each(["detail", "reconnect", "toggle", "edit", "policy", "delete"])(
    "retires only the missing row and fences stale callbacks after a %s 404",
    async (step) => {
      const client = makeClient({ key: "missing-" + step, enabled: true });
      const other = makeClient({ key: "survivor" });
      const missing = { status: 404 };
      apiMocks.listMCPClients.mockResolvedValue([client, other]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const old = result.current;
      const stale = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients.mockReturnValueOnce(stale.promise);
      let refresh!: Promise<void>;
      act(() => {
        refresh = old.refreshClients();
      });
      await act(async () => {
        switch (step) {
          case "detail":
            apiMocks.getMCPClient.mockRejectedValueOnce(missing);
            await old.refreshConnection(client);
            break;
          case "reconnect":
            apiMocks.reconnectMCPClient.mockRejectedValueOnce(missing);
            await old.reconnectClient(client.key);
            break;
          case "toggle":
            apiMocks.toggleMCPClient.mockRejectedValueOnce(missing);
            await old.toggleEnabled(client);
            break;
          case "edit":
            apiMocks.updateMCPClient.mockRejectedValueOnce(missing);
            await old.updateClient(client.key, { name: "Change" });
            break;
          case "policy":
            apiMocks.updateMCPPolicy.mockRejectedValueOnce(missing);
            await old.updatePolicy(client.key, savedPolicy);
            break;
          case "delete":
            apiMocks.deleteMCPClient.mockRejectedValueOnce(missing);
            await old.deleteClient(client);
        }
      });
      await act(async () => {
        stale.resolve([client, other]);
        await refresh;
      });
      expect(result.current.clients).toEqual([other]);
      expect(result.current.unconfirmed.has(client.key)).toBe(false);
      apiMocks.listMCPClients.mockResolvedValue([
        { ...client, name: "Replacement" },
        other,
      ]);
      await act(async () => result.current.refreshClients());
      apiMocks.updateMCPPolicy.mockReset().mockResolvedValue(savedPolicy);
      await act(async () => {
        expect(await old.updatePolicy(client.key, savedPolicy)).toBe(false);
        expect(await old.updatePolicy(other.key, savedPolicy)).toBe(true);
        expect(await result.current.updatePolicy(client.key, savedPolicy)).toBe(
          true,
        );
      });
      expect(apiMocks.updateMCPPolicy.mock.calls.map(([key]) => key)).toEqual([
        other.key,
        client.key,
      ]);
    },
  );

  it("ignores an unrelated 404 and a late client error cannot retire a replacement", async () => {
    const row = makeClient({ key: "late-404", enabled: true });
    const replacement = { ...row, name: "New" };
    apiMocks.listMCPClients.mockResolvedValue([row]);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    const old = result.current;
    act(() => old.captureAccessError()({ status: 404 }));
    expect(result.current.clients).toEqual([row]);
    const detail = deferred<MCPClientInfo>();
    apiMocks.getMCPClient.mockReturnValueOnce(detail.promise);
    const reportOld = old.captureAccessError(row.key);
    const read = old.refreshConnection(row);
    apiMocks.listMCPClients
      .mockResolvedValueOnce([])
      .mockResolvedValue([replacement]);
    await act(() => old.refreshClients());
    await act(() => result.current.refreshClients());
    await act(async () => {
      detail.reject(new ApiError(404, "missing"));
      await read;
      reportOld({ status: 404 });
    });
    expect(result.current.clients).toEqual([replacement]);
    act(() => result.current.captureAccessError(row.key)({ status: 404 }));
    expect(result.current.clients).toEqual([]);
  });

  it.each(["verify", "write", "repair"])(
    "clears interrupted switch recovery on a %s 404",
    async (step) => {
      const row = makeClient({ key: "interrupted-" + step, enabled: false });
      apiMocks.listMCPClients.mockResolvedValue([row]);
      apiMocks.toggleMCPClient.mockRejectedValueOnce(new TypeError("offline"));
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(() => result.current.toggleEnabled(row));
      expect(result.current.retryTarget(row.key)).toBe(true);
      const missing = new ApiError(404, "missing");
      apiMocks.getMCPClient.mockResolvedValue(row);
      if (step === "verify")
        apiMocks.getMCPClient.mockRejectedValueOnce(missing);
      else
        apiMocks.updateMCPClient.mockRejectedValueOnce(
          step === "repair" ? new ApiError(400, "conflict") : missing,
        );
      const old = result.current;
      await act(() => old.retrySwitch(row.key, true));
      if (step === "repair") {
        expect(result.current.canRepairName(row.key)).toBe(true);
        apiMocks.updateMCPClient.mockRejectedValueOnce(missing);
        await act(() => result.current.repairName(row.key, true, "New name"));
      }
      expect(result.current.clients).toEqual([]);
      expect(result.current.retryTarget(row.key)).toBeUndefined();
      apiMocks.listMCPClients.mockResolvedValue([
        { ...row, name: "New instance" },
      ]);
      await act(() => result.current.refreshClients());
      await act(() => old.retrySwitch(row.key, true));
      await act(() => old.repairName(row.key, true, "Obsolete"));
      expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(
        step === "repair" ? 2 : step === "write" ? 1 : 0,
      );
      expect(result.current.clients[0].name).toBe("New instance");
    },
  );

  it("rejects delayed policy saves only after the client has disappeared", async () => {
    const row = makeClient({ key: "deferred-policy" });
    apiMocks.listMCPClients.mockResolvedValue([row]);
    apiMocks.updateMCPPolicy.mockResolvedValue(savedPolicy);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    const save = result.current.updatePolicy;
    await act(async () => result.current.refreshClients());
    await act(async () => {
      expect(await save(row.key, savedPolicy)).toBe(true);
    });
    apiMocks.listMCPClients
      .mockResolvedValueOnce([])
      .mockResolvedValue([{ ...row, name: "Replacement" }]);
    await act(async () => result.current.refreshClients());
    expect(result.current.clients).toEqual([]);
    await act(async () => result.current.refreshClients());
    expect(result.current.clients[0].name).toBe("Replacement");
    await act(async () => {
      expect(await save(row.key, savedPolicy)).toBe(false);
    });
    expect(apiMocks.updateMCPPolicy).toHaveBeenCalledOnce();
    await act(async () => {
      expect(await result.current.updatePolicy(row.key, savedPolicy)).toBe(
        true,
      );
    });
    expect(apiMocks.updateMCPPolicy).toHaveBeenCalledTimes(2);
  });
  it("keeps a confirmed policy when an older list arrives", async () => {
    const row = makeClient({
      access_summary: { default_effect: "ask", overrides_count: 0 },
    });
    const late = deferred<MCPClientInfo[]>();
    apiMocks.listMCPClients
      .mockResolvedValueOnce([row])
      .mockReturnValueOnce(late.promise);
    apiMocks.updateMCPPolicy.mockResolvedValueOnce(savedPolicy);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));
    let read!: Promise<void>;
    await act(async () => {
      read = result.current.refreshClients();
    });
    await act(async () => {
      await result.current.updatePolicy(row.key, savedPolicy);
    });
    await act(async () => {
      late.resolve([row]);
      await read;
    });
    expect(result.current.clients[0].access_summary?.default_effect).toBe(
      "deny",
    );
  });

  it.each([403, 500])(
    "retains only authorized policy drafts after HTTP %s",
    async (status) => {
      const row = makeClient();
      apiMocks.listMCPClients.mockResolvedValueOnce([row]);
      apiMocks.updateMCPPolicy.mockRejectedValueOnce(
        Object.assign(new Error('{"detail":"private"}'), { status }),
      );
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const before = result.current;
      await act(async () => {
        expect(await before.updatePolicy(row.key, savedPolicy)).toBe(false);
      });
      expect(before.canStillEdit()).toBe(status === 500);
      expect(result.current.clients).toEqual(status === 500 ? [row] : []);
      expect(JSON.stringify(messageMock.error.mock.calls)).not.toContain(
        "private",
      );
      if (status === 403) {
        await act(async () => {
          expect(await before.updatePolicy(row.key, savedPolicy)).toBe(false);
        });
        expect(apiMocks.updateMCPPolicy).toHaveBeenCalledOnce();
      } else
        expect(messageMock.error).toHaveBeenCalledWith("mcp.access.saveError");
    },
  );

  describe("authorized discovery", () => {
    beforeEach(() => {
      agentState.agents = ["agent-1", "agent-2"].map((id) => ({
        id,
        backend: "external",
      }));
      grantDiscovery();
    });

    it("shows provider results through managed failure and retry", async () => {
      const managed = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients.mockReturnValueOnce(managed.promise);
      const { result } = renderHook(() => useMCP());
      await waitFor(() =>
        expect(result.current.providerServers).toEqual(discovery.servers),
      );
      expect(result.current.loading).toBe(true);
      expect(result.current.providerWarning).toBe(discovery.message);
      expect(messageMock.warning).not.toHaveBeenCalled();
      await act(async () => {
        managed.reject(new Error("offline"));
      });
      expect(result.current.error).toBe("mcp.loadError");
      expect(result.current.providerServers).toEqual(discovery.servers);
      await act(async () => {
        await result.current.refreshClients();
      });
      expect(result.current.ready).toBe(true);
      expect(result.current.providerWarning).toBe(discovery.message);
      expect(hoisted.discover).toHaveBeenCalledTimes(1);
    });

    it("keeps managed clients ready through discovery failure and retry", async () => {
      const pending = deferred<typeof discovery>();
      hoisted.discover.mockReturnValueOnce(pending.promise);
      apiMocks.listMCPClients.mockResolvedValue([makeClient()]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.loading).toBe(false);
      expect(result.current.providerLoading).toBe(true);
      await act(async () => {
        pending.reject(new Error("offline"));
      });
      expect(result.current.providerError).toBe("mcp.providerLoadError");
      expect(result.current.providerLoading).toBe(false);
      expect(result.current.clients).toEqual([makeClient()]);
      expect(result.current.error).toBeNull();
      expect(messageMock.error).not.toHaveBeenCalled();
      await act(async () => {
        await result.current.refreshProvider();
      });
      expect(result.current.providerError).toBeNull();
      expect(result.current.providerServers).toEqual(discovery.servers);
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
      expect(hoisted.discover).toHaveBeenCalledTimes(2);
    });

    it("drops cached data and rejects callbacks from a previous grant", async () => {
      const { result } = renderHook(() => useMCP());
      await waitFor(() =>
        expect(result.current.providerWarning).toBe(discovery.message),
      );
      const stale = result.current.refreshProvider;
      act(() => harnessRegistry.invalidateCatalog());
      expect(result.current.providerServers).toEqual([]);
      expect(result.current.providerWarning).toBeNull();
      expect(result.current.providerLoading).toBe(false);
      const pending = deferred<typeof discovery>();
      hoisted.discover.mockReturnValueOnce(pending.promise);
      act(() => grantDiscovery());
      expect(result.current.providerServers).toEqual([]);
      expect(result.current.providerLoading).toBe(true);
      await act(async () => {
        await stale();
      });
      expect(hoisted.discover).toHaveBeenCalledTimes(2);
      await act(async () => {
        pending.resolve(discovery);
      });
      expect(result.current.providerServers).toEqual(discovery.servers);
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
    });

    it.each(["renew", "agent", "retry"])(
      "ignores late discovery after %s",
      async (change) => {
        const old = deferred<typeof discovery>();
        hoisted.discover.mockReturnValueOnce(old.promise);
        hoisted.discover.mockResolvedValueOnce({ servers: [] });
        const { result, rerender } = renderHook(() => useMCP());
        if (change === "renew") {
          act(() => harnessRegistry.invalidateCatalog());
          act(() => grantDiscovery());
        } else if (change === "agent") {
          agentState.selectedAgent = "agent-2";
          rerender();
        } else {
          await act(async () => {
            await result.current.refreshProvider();
          });
        }
        await waitFor(() => expect(result.current.providerLoading).toBe(false));
        expect(hoisted.discover).toHaveBeenCalledTimes(2);
        await act(async () => {
          old.resolve(discovery);
        });
        expect(result.current.providerServers).toEqual([]);
        expect(result.current.providerWarning).toBeNull();
        expect(result.current.providerError).toBeNull();
      },
    );

    it("revokes stale callbacks for a platform 401 from the request adapter", async () => {
      apiMocks.listMCPClients.mockResolvedValue([makeClient()]);
      const { result } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));
      const previous = result.current.updateClient;
      const fetchMock = vi
        .spyOn(globalThis, "fetch")
        .mockResolvedValue(new Response(null, { status: 401 }));
      try {
        apiMocks.listMCPClients.mockImplementationOnce(() =>
          request("/mcp", { retries: 0 }),
        );
        await act(async () => {
          await result.current.refreshClients();
        });
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(result.current.clients).toEqual([]);
        expect(result.current.error).toBe("mcp.accessDenied");
        expect(await previous("client-1", { name: "expired" })).toBe(false);
        expect(apiMocks.updateMCPClient).not.toHaveBeenCalled();
      } finally {
        fetchMock.mockRestore();
      }
    });
    it.each(["refresh", "write"])(
      "invalidates managed writes after a forbidden %s",
      async (operation) => {
        apiMocks.listMCPClients.mockResolvedValue([makeClient()]);
        const { result } = renderHook(() => useMCP());
        await waitFor(() => expect(result.current.ready).toBe(true));
        const stale = result.current.updateClient;
        const pending = deferred<void>();
        apiMocks.updateMCPClient.mockReturnValueOnce(pending.promise);
        const write = stale("client-1", { name: "Late" });
        const denied = Object.assign(new Error("Denied"), { status: 403 });
        await act(async () => {
          if (operation === "refresh") {
            apiMocks.listMCPClients.mockRejectedValueOnce(denied);
            await result.current.refreshClients();
          } else {
            apiMocks.toggleMCPClient.mockRejectedValueOnce(denied);
            await result.current.toggleEnabled(makeClient());
          }
        });
        expect(result.current.ready).toBe(false);
        expect(result.current.clients).toEqual([]);
        expect(result.current.error).toBe("mcp.accessDenied");
        expect(result.current.providerServers).toEqual(discovery.servers);
        await act(async () => {
          expect(await stale("client-1", { name: "Denied" })).toBe(false);
          await result.current.refreshClients();
        });
        expect(result.current.ready).toBe(true);
        await act(async () => {
          pending.resolve(undefined);
          expect(await write).toBe(false);
          expect(await stale("client-1", { name: "Old" })).toBe(false);
        });
        expect(result.current.clients).toEqual([makeClient()]);
        expect(apiMocks.updateMCPClient).toHaveBeenCalledTimes(1);
        expect(hoisted.discover).toHaveBeenCalledTimes(1);
      },
    );
  });

  it("mounts and calls listMCPClients, sets clients, loading true->false", async () => {
    const clients = [makeClient(), makeClient({ key: "client-2" })];
    apiMocks.listMCPClients.mockResolvedValue(clients);

    const { result } = renderHook(() => useMCP());

    await waitFor(() => {
      expect(result.current.clients).toEqual(clients);
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.ready).toBe(true);
    expect(result.current.error).toBeNull();
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
    expect(apiMocks.listMCPClients).toHaveBeenCalledWith("agent-1");
  });

  it("exposes one recoverable inline error when loadClients fails", async () => {
    apiMocks.listMCPClients.mockRejectedValue(new Error("network down"));

    const { result } = renderHook(() => useMCP());

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.ready).toBe(false);
    expect(result.current.error).toBe("mcp.loadError");
    expect(messageMock.error).not.toHaveBeenCalledWith("mcp.loadError");
  });

  it("blocks every mutation until the initial load succeeds", async () => {
    apiMocks.listMCPClients.mockRejectedValue(new Error("network down"));
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.error).toBe("mcp.loadError"));

    await act(async () => {
      expect(
        await result.current.createClient("new", {
          name: "New",
          command: "run",
        }),
      ).toBe(false);
      expect(
        await result.current.updateClient("client-1", { name: "Changed" }),
      ).toBe(false);
      await result.current.toggleEnabled(makeClient());
      await result.current.deleteClient(makeClient());
      expect(
        await result.current.updatePolicy("client-1", {
          default_effect: "allow",
          client_overrides: [],
          tool_defaults: [],
          tool_overrides: [],
          unmanaged_rules_count: 0,
        }),
      ).toBe(false);
    });

    expect(apiMocks.createMCPClient).not.toHaveBeenCalled();
    expect(apiMocks.updateMCPClient).not.toHaveBeenCalled();
    expect(apiMocks.toggleMCPClient).not.toHaveBeenCalled();
    expect(apiMocks.deleteMCPClient).not.toHaveBeenCalled();
    expect(apiMocks.updateMCPPolicy).not.toHaveBeenCalled();
  });

  it("keeps loaded clients mutable when a refresh fails", async () => {
    apiMocks.listMCPClients
      .mockResolvedValueOnce([makeClient()])
      .mockRejectedValueOnce(new Error("refresh failed"));
    apiMocks.updateMCPClient.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));

    await act(async () => {
      await result.current.refreshClients();
    });
    expect(result.current.clients).toEqual([makeClient()]);
    expect(result.current.ready).toBe(true);
    expect(result.current.error).toBe("mcp.loadError");

    await act(async () => {
      await result.current.updateClient("client-1", { name: "Renamed" });
    });
    expect(apiMocks.updateMCPClient).toHaveBeenCalledWith("client-1", {
      name: "Renamed",
    });
  });

  it.each(["resolve", "reject"] as const)(
    "ignores a late %s from the previously selected agent",
    async (settlement) => {
      const agentA = deferred<MCPClientInfo[]>();
      apiMocks.listMCPClients.mockImplementation((agentId: string) =>
        agentId === "agent-a"
          ? agentA.promise
          : Promise.resolve([makeClient({ key: "client-b", name: "Agent B" })]),
      );
      agentState.selectedAgent = "agent-a";
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() =>
        expect(apiMocks.listMCPClients).toHaveBeenCalledWith("agent-a"),
      );

      agentState.selectedAgent = "agent-b";
      rerender();
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.clients[0].name).toBe("Agent B");

      await act(async () => {
        if (settlement === "resolve") {
          agentA.resolve([makeClient({ name: "Late Agent A" })]);
          await agentA.promise;
        } else {
          agentA.reject(new Error("late Agent A failure"));
          await agentA.promise.catch(() => undefined);
        }
      });
      expect(result.current.clients[0].name).toBe("Agent B");
      expect(result.current.error).toBeNull();
      expect(apiMocks.listMCPClients).toHaveBeenCalledWith("agent-b");
    },
  );

  it("blocks stale-agent mutations while the next agent is loading", async () => {
    const agentB = deferred<MCPClientInfo[]>();
    apiMocks.listMCPClients.mockImplementation((agentId: string) =>
      agentId === "agent-b" ? agentB.promise : Promise.resolve([makeClient()]),
    );
    apiMocks.createMCPClient.mockResolvedValue(undefined);
    const { result, rerender } = renderHook(() => useMCP());
    await waitFor(() => expect(result.current.ready).toBe(true));

    agentState.selectedAgent = "agent-b";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(false));

    await act(async () => {
      expect(
        await result.current.createClient("stale", {
          name: "Stale Agent A",
          command: "run",
        }),
      ).toBe(false);
    });
    expect(apiMocks.createMCPClient).not.toHaveBeenCalled();

    await act(async () => {
      agentB.resolve([makeClient({ key: "client-b", name: "Agent B" })]);
      await agentB.promise;
    });
    expect(result.current.ready).toBe(true);
    expect(result.current.clients[0].name).toBe("Agent B");
  });

  it.each(
    (["create", "update", "toggle", "delete", "policy"] as const).flatMap(
      (operation) =>
        (["resolve", "reject"] as const).map((settlement) => ({
          operation,
          settlement,
        })),
    ),
  )(
    "ignores a late $settlement from agent A's $operation mutation",
    async ({ operation, settlement }) => {
      const pendingMutation = deferred<unknown>();
      // Each case represents a fresh workspace. An interrupted write must
      // survive remount within its own case, never block a later fixture.
      const agentA = "agent-a-" + operation + "-" + settlement;
      const agentAClient = makeClient({ name: "Agent A", enabled: false });
      const agentBClient = makeClient({ name: "Agent B", enabled: false });
      apiMocks.listMCPClients.mockImplementation((agentId: string) =>
        Promise.resolve(agentId === agentA ? [agentAClient] : [agentBClient]),
      );
      agentState.selectedAgent = agentA;
      const { result, rerender } = renderHook(() => useMCP());
      await waitFor(() => expect(result.current.ready).toBe(true));

      let mutation: Promise<unknown>;
      if (operation === "create") {
        apiMocks.createMCPClient.mockReturnValueOnce(pendingMutation.promise);
        mutation = result.current.createClient("client-2", {
          name: "Created by Agent A",
          command: "run",
        });
      } else if (operation === "update") {
        apiMocks.updateMCPClient.mockReturnValueOnce(pendingMutation.promise);
        mutation = result.current.updateClient("client-1", {
          name: "Renamed by Agent A",
        });
      } else if (operation === "toggle") {
        apiMocks.toggleMCPClient.mockReturnValueOnce(pendingMutation.promise);
        act(() => {
          mutation = result.current.toggleEnabled(agentAClient);
        });
      } else if (operation === "delete") {
        apiMocks.deleteMCPClient.mockReturnValueOnce(pendingMutation.promise);
        mutation = result.current.deleteClient(agentAClient);
      } else {
        apiMocks.updateMCPPolicy.mockReturnValueOnce(pendingMutation.promise);
        mutation = result.current.updatePolicy("client-1", {
          default_effect: "allow",
          client_overrides: [],
          tool_defaults: [],
          tool_overrides: [],
          unmanaged_rules_count: 0,
        });
      }

      const write = {
        create: apiMocks.createMCPClient,
        update: apiMocks.updateMCPClient,
        toggle: apiMocks.toggleMCPClient,
        delete: apiMocks.deleteMCPClient,
        policy: apiMocks.updateMCPPolicy,
      }[operation];
      expect(write).toHaveBeenCalledOnce();
      agentState.selectedAgent = "agent-b";
      rerender();
      await waitFor(() => expect(result.current.ready).toBe(true));
      expect(result.current.clients).toEqual([agentBClient]);
      expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(2);
      vi.clearAllMocks();

      let mutationResult: unknown;
      await act(async () => {
        if (settlement === "resolve") {
          pendingMutation.resolve(undefined);
        } else {
          pendingMutation.reject(new Error("late Agent A mutation failure"));
        }
        mutationResult = await mutation;
      });

      expect(result.current.clients).toEqual([agentBClient]);
      expect(result.current.error).toBeNull();
      expect(messageMock.success).not.toHaveBeenCalled();
      expect(messageMock.error).not.toHaveBeenCalled();
      expect(apiMocks.listMCPClients).not.toHaveBeenCalled();
      if (
        operation === "create" ||
        operation === "update" ||
        operation === "policy"
      ) {
        expect(mutationResult).toBe(false);
      }
    },
  );

  it("createClient success: calls createMCPClient with client_key + client, message.success, returns true", async () => {
    apiMocks.createMCPClient.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    let ret: boolean | undefined;
    await act(async () => {
      ret = await result.current.createClient("my-key", {
        name: "My",
        command: "run",
      });
    });

    expect(apiMocks.createMCPClient).toHaveBeenCalledWith({
      client_key: "my-key",
      client: { name: "My", command: "run" },
    });
    expect(messageMock.success).toHaveBeenCalledWith("mcp.createSuccess");
    expect(ret).toBe(true);
  });

  it("createClient failure with error.message: message.error receives error.message, returns false", async () => {
    apiMocks.createMCPClient.mockRejectedValue(new Error("dup key"));
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    let ret: boolean | undefined;
    await act(async () => {
      ret = await result.current.createClient("k", {
        name: "N",
        command: "c",
      });
    });

    expect(messageMock.error).toHaveBeenCalledWith("dup key");
    expect(ret).toBe(false);
  });

  it("createClient failure without error.message: message.error receives 'mcp.createError'", async () => {
    apiMocks.createMCPClient.mockRejectedValue({});
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    let ret: boolean | undefined;
    await act(async () => {
      ret = await result.current.createClient("k", {
        name: "N",
        command: "c",
      });
    });

    expect(messageMock.error).toHaveBeenCalledWith("mcp.createError");
    expect(ret).toBe(false);
  });

  it("updates the card silently without reloading the collection", async () => {
    apiMocks.listMCPClients.mockResolvedValue([makeClient()]);
    apiMocks.updateMCPClient.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    let ret: boolean | undefined;
    await act(async () => {
      ret = await result.current.updateClient("client-1", { name: "Renamed" });
    });

    expect(apiMocks.updateMCPClient).toHaveBeenCalledWith("client-1", {
      name: "Renamed",
    });
    expect(messageMock.success).not.toHaveBeenCalled();
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
    expect(result.current.clients[0].name).toBe("Renamed");
    expect(ret).toBe(true);
  });

  it("toggles the card without remounting the collection", async () => {
    apiMocks.listMCPClients.mockResolvedValue([makeClient({ enabled: true })]);
    apiMocks.toggleMCPClient.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.toggleEnabled(makeClient({ enabled: true }));
    });

    expect(apiMocks.toggleMCPClient).toHaveBeenCalledWith("client-1");
    expect(messageMock.success).not.toHaveBeenCalled();
    expect(apiMocks.listMCPClients).toHaveBeenCalledTimes(1);
    expect(result.current.clients[0].enabled).toBe(false);
  });

  it("deleteClient success: message.success('mcp.deleteSuccess')", async () => {
    apiMocks.deleteMCPClient.mockResolvedValue(undefined);
    const { result } = renderHook(() => useMCP());
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.deleteClient(makeClient());
    });

    expect(apiMocks.deleteMCPClient).toHaveBeenCalledWith("client-1");
    expect(messageMock.success).toHaveBeenCalledWith("mcp.deleteSuccess");
  });
});
