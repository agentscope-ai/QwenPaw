import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";
import type { ToolInfo } from "../../../api/modules/tools";

// vi.hoisted runs before the hoisted vi.mock factories, so the shared mock
// objects are available inside them. Stable t keeps useCallback deps stable and
// avoids an infinite loadTools loop via useEffect.
const hoisted = vi.hoisted(() => {
  const messageMock = {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  };
  const apiMocks = {
    listTools: vi.fn(),
    toggleTool: vi.fn(),
    updateAsyncExecution: vi.fn(),
    updateToolConfig: vi.fn(),
  };
  const stableT = (k: string) => k;
  return { messageMock, apiMocks, stableT, selectedAgent: "agent-1" };
});

vi.mock("../../../api", () => ({
  __esModule: true,
  default: hoisted.apiMocks,
}));

vi.mock("../../../stores/agentStore", () => ({
  useAgentStore: Object.assign(
    () => ({ selectedAgent: hoisted.selectedAgent }),
    { getState: () => ({ selectedAgent: hoisted.selectedAgent }) },
  ),
}));

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: hoisted.messageMock }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: hoisted.stableT }),
}));

import { useTools } from "./useTools";

const { messageMock, apiMocks } = hoisted;

function makeTool(overrides: Partial<ToolInfo> = {}): ToolInfo {
  return {
    name: "tool-1",
    enabled: false,
    description: "test tool",
    async_execution: false,
    icon: "icon",
    ...overrides,
  };
}

function renderToolsHook() {
  return renderHook(() => useTools());
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe("useTools", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listTools.mockReset();
    apiMocks.toggleTool.mockReset();
    apiMocks.updateAsyncExecution.mockReset();
    apiMocks.updateToolConfig.mockReset();
    messageMock.success.mockReset();
    messageMock.error.mockReset();
    messageMock.info.mockReset();
    hoisted.selectedAgent = "agent-1";

    apiMocks.listTools.mockResolvedValue([]);
  });

  it("mount calls listTools; tools populated and loading true then false", async () => {
    const tools = [makeTool({ name: "a", enabled: true })];
    apiMocks.listTools.mockResolvedValue(tools);

    const { result } = renderToolsHook();

    // Initial mount triggers loadTools; loading starts true.
    expect(result.current.loading).toBe(true);
    expect(apiMocks.listTools).toHaveBeenCalledTimes(1);

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.tools).toEqual(tools);
    expect(result.current.error).toBeNull();
    expect(result.current.ready).toBe(true);
  });

  it("takes server switch values on a background refresh without local edits", async () => {
    const tool = makeTool({ enabled: true, async_execution: false });
    const updated = { ...tool, enabled: false, async_execution: true };
    apiMocks.listTools
      .mockResolvedValueOnce([tool])
      .mockResolvedValueOnce([updated]);

    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.loadTools({ background: true });
    });

    expect(result.current.tools).toEqual([updated]);
  });

  it.each([
    { field: "enabled", order: "before", start: "during" },
    { field: "enabled", order: "after", start: "during" },
    { field: "enabled", order: "before", start: "before" },
    { field: "async_execution", order: "before", start: "during" },
    { field: "async_execution", order: "after", start: "before" },
  ] as const)(
    "protects $field when the toggle starts $start and resolves $order the refresh",
    async ({ field, order, start }) => {
      const tool = makeTool();
      const otherTool = makeTool({ name: "other-tool" });
      const otherField = field === "enabled" ? "async_execution" : "enabled";
      const configValues = { api_key: "***" };
      const refresh = deferred<ToolInfo[]>();
      const toggle = deferred<ToolInfo>();
      const refreshedTools = [
        { ...tool, [otherField]: true, config_values: configValues },
        { ...otherTool, [field]: true },
      ];
      apiMocks.listTools
        .mockResolvedValueOnce([tool, otherTool])
        .mockReturnValueOnce(refresh.promise)
        .mockResolvedValueOnce(refreshedTools);
      const operation =
        field === "enabled" ? "toggleEnabled" : "toggleAsyncExecution";
      const apiCall =
        field === "enabled"
          ? apiMocks.toggleTool
          : apiMocks.updateAsyncExecution;
      apiCall.mockReturnValueOnce(toggle.promise);

      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      act(() => {
        if (start === "before") void result.current[operation](tool);
        void result.current.loadTools({ background: true });
        if (start === "during") void result.current[operation](tool);
      });

      const finishRefresh = () => {
        refresh.resolve(refreshedTools);
      };
      const finishToggle = () => {
        toggle.resolve({ ...tool, config_values: {}, [field]: true });
      };
      const steps =
        order === "before"
          ? [finishToggle, finishRefresh]
          : [finishRefresh, finishToggle];
      for (const finish of steps) {
        await act(async () => finish());
        expect(result.current.tools[0][field]).toBe(true);
      }
      expect(result.current.tools).toEqual([
        { ...refreshedTools[0], [field]: true },
        refreshedTools[1],
      ]);

      await act(async () => {
        await result.current.loadTools({ background: true });
      });
      expect(result.current.tools).toEqual(refreshedTools);
    },
  );

  it.each(["enableAll", "disableAll"] as const)(
    "%s protects only the enabled field of tools it actually toggles",
    async (operation) => {
      const enabled = operation === "enableAll";
      const target = makeTool({ name: "target", enabled: !enabled });
      const untouched = makeTool({ name: "untouched", enabled });
      const refreshed = [
        { ...target, async_execution: true },
        { ...untouched, enabled: !enabled },
      ];
      const refresh = deferred<ToolInfo[]>();
      const toggle = deferred<ToolInfo>();
      apiMocks.listTools
        .mockResolvedValueOnce([target, untouched])
        .mockReturnValueOnce(refresh.promise);
      apiMocks.toggleTool.mockReturnValueOnce(toggle.promise);

      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      act(() => {
        void result.current[operation]();
        void result.current.loadTools({ background: true });
      });
      await act(async () => refresh.resolve(refreshed));
      expect(apiMocks.toggleTool).toHaveBeenCalledExactlyOnceWith(
        "target",
        "agent-1",
      );
      const expected = [{ ...refreshed[0], enabled }, refreshed[1]];
      expect(result.current.tools).toEqual(expected);

      await act(async () => toggle.resolve({ ...target, enabled }));
      expect(result.current.tools).toEqual(expected);
    },
  );

  it("keeps the latest agent tools when an older request finishes last", async () => {
    const agentARequest = deferred<ToolInfo[]>();
    const agentBRequest = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockReturnValueOnce(agentARequest.promise)
      .mockReturnValueOnce(agentBRequest.promise);

    const { result, rerender } = renderToolsHook();
    expect(result.current.loading).toBe(true);

    hoisted.selectedAgent = "agent-2";
    rerender();
    expect(result.current.loading).toBe(true);

    const agentBTools = [makeTool({ name: "agent-b-tool" })];
    await act(async () => {
      agentBRequest.resolve(agentBTools);
      await agentBRequest.promise;
    });
    expect(result.current.tools).toEqual(agentBTools);
    expect(result.current.loading).toBe(false);

    await act(async () => {
      agentARequest.resolve([makeTool({ name: "agent-a-tool" })]);
      await agentARequest.promise;
    });
    expect(result.current.tools).toEqual(agentBTools);
    expect(result.current.loading).toBe(false);
    expect(apiMocks.listTools).toHaveBeenNthCalledWith(1, "agent-1");
    expect(apiMocks.listTools).toHaveBeenNthCalledWith(2, "agent-2");
  });

  it("keeps loading for the latest request and ignores work after unmount", async () => {
    const agentARequest = deferred<ToolInfo[]>();
    const agentBRequest = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockReturnValueOnce(agentARequest.promise)
      .mockReturnValueOnce(agentBRequest.promise);

    const { result, rerender, unmount } = renderToolsHook();
    hoisted.selectedAgent = "agent-2";
    rerender();

    await act(async () => {
      agentARequest.resolve([makeTool({ name: "agent-a-tool" })]);
      await agentARequest.promise;
    });
    expect(result.current.loading).toBe(true);
    expect(result.current.tools).toEqual([]);

    unmount();
    await act(async () => {
      agentBRequest.reject(new Error("settled after unmount"));
      await agentBRequest.promise.catch(() => undefined);
    });
    expect(messageMock.error).not.toHaveBeenCalled();
  });

  it("ignores an older agent rejection after the new agent loads", async () => {
    const agentARequest = deferred<ToolInfo[]>();
    const agentBRequest = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockReturnValueOnce(agentARequest.promise)
      .mockReturnValueOnce(agentBRequest.promise);

    const { result, rerender } = renderToolsHook();
    hoisted.selectedAgent = "agent-2";
    rerender();
    const agentBTools = [makeTool({ name: "agent-b-tool" })];
    await act(async () => {
      agentBRequest.resolve(agentBTools);
      await agentBRequest.promise;
    });

    await act(async () => {
      agentARequest.reject(new Error("late agent-a failure"));
      await agentARequest.promise.catch(() => undefined);
    });

    expect(result.current.tools).toEqual(agentBTools);
    expect(result.current.error).toBeNull();
    expect(result.current.ready).toBe(true);
    expect(messageMock.error).not.toHaveBeenCalled();
  });

  it("ignores a stale load callback without invalidating the current load", async () => {
    const agentBRequest = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockResolvedValueOnce([makeTool({ name: "agent-a-tool" })])
      .mockReturnValueOnce(agentBRequest.promise);

    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    const staleAgentALoad = result.current.loadTools;

    hoisted.selectedAgent = "agent-2";
    rerender();
    await act(async () => {
      await staleAgentALoad();
    });
    expect(apiMocks.listTools).toHaveBeenCalledTimes(2);

    const agentBTools = [makeTool({ name: "agent-b-tool" })];
    await act(async () => {
      agentBRequest.resolve(agentBTools);
      await agentBRequest.promise;
    });
    expect(result.current.tools).toEqual(agentBTools);
    expect(result.current.ready).toBe(true);
  });

  it("keeps initial load errors inline without an extra toast", async () => {
    apiMocks.listTools.mockRejectedValue(new Error("boom"));

    const { result } = renderToolsHook();

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    expect(messageMock.error).not.toHaveBeenCalled();
    expect(result.current.error).toEqual(new Error("boom"));
    expect(result.current.ready).toBe(false);
  });

  it("blocks list mutations when the loaded owner is not current", async () => {
    const enabled = makeTool({ name: "enabled", enabled: true });
    const disabled = makeTool({ name: "disabled", enabled: false });
    apiMocks.listTools.mockResolvedValue([enabled, disabled]);

    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    hoisted.selectedAgent = "agent-2";

    await act(async () => {
      await result.current.toggleEnabled(enabled);
      await result.current.toggleAsyncExecution(enabled);
      await result.current.enableAll();
      await result.current.disableAll();
    });

    expect(apiMocks.toggleTool).not.toHaveBeenCalled();
    expect(apiMocks.updateAsyncExecution).not.toHaveBeenCalled();
  });

  it("does not merge an old agent mutation into the new agent tools", async () => {
    const agentATool = makeTool({ name: "shared", enabled: false });
    const agentBTool = makeTool({ name: "shared", enabled: false });
    const oldToggle = deferred<ToolInfo>();
    apiMocks.listTools
      .mockResolvedValueOnce([agentATool])
      .mockResolvedValueOnce([agentBTool]);
    apiMocks.toggleTool.mockReturnValue(oldToggle.promise);

    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    let pendingToggle!: Promise<void>;
    act(() => {
      pendingToggle = result.current.toggleEnabled(result.current.tools[0]);
    });
    expect(result.current.tools[0].enabled).toBe(true);

    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.tools[0].enabled).toBe(false);

    await act(async () => {
      oldToggle.resolve({ ...agentATool, enabled: true });
      await pendingToggle;
    });
    expect(result.current.tools[0]).toEqual(agentBTool);
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("releases an old batch lock when the new agent finishes loading", async () => {
    const agentATool = makeTool({ name: "agent-a-tool", enabled: false });
    const agentBTool = makeTool({ name: "agent-b-tool", enabled: false });
    const oldToggle = deferred<ToolInfo>();
    apiMocks.listTools
      .mockResolvedValueOnce([agentATool])
      .mockResolvedValueOnce([agentBTool]);
    apiMocks.toggleTool.mockReturnValue(oldToggle.promise);

    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    let pendingBatch!: Promise<void>;
    act(() => {
      pendingBatch = result.current.enableAll();
    });
    expect(result.current.batchLoading).toBe(true);

    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.batchLoading).toBe(false);

    await act(async () => {
      oldToggle.resolve({ ...agentATool, enabled: true });
      await pendingBatch;
    });
    expect(result.current.tools).toEqual([agentBTool]);
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("toggleEnabled success on disabled tool flips to enabled and shows enableSuccess", async () => {
    const tool = makeTool({ name: "a", enabled: false });
    apiMocks.listTools.mockResolvedValue([tool]);
    const toggled = { ...tool, enabled: true };
    apiMocks.toggleTool.mockResolvedValue(toggled);

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.tools).toHaveLength(1);
    });

    await act(async () => {
      await result.current.toggleEnabled(result.current.tools[0]);
    });

    expect(apiMocks.toggleTool).toHaveBeenCalledWith("a", "agent-1");
    expect(messageMock.success).toHaveBeenCalledWith("tools.enableSuccess");
    expect(result.current.tools[0].enabled).toBe(true);
  });

  it("toggleEnabled failure reverts optimistic update and shows toggleError", async () => {
    const tool = makeTool({ name: "a", enabled: false });
    apiMocks.listTools.mockResolvedValue([tool]);
    apiMocks.toggleTool.mockRejectedValue(new Error("fail"));

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.tools).toHaveLength(1);
    });

    await act(async () => {
      await result.current.toggleEnabled(result.current.tools[0]);
    });

    // After rollback the tool's enabled must return to its original value.
    expect(result.current.tools[0].enabled).toBe(false);
    expect(messageMock.error).toHaveBeenCalledWith("tools.toggleError");
  });

  it("toggleAsyncExecution success shows asyncExecutionEnabled and sets async_execution true", async () => {
    const tool = makeTool({ name: "a", async_execution: false });
    apiMocks.listTools.mockResolvedValue([tool]);
    const updated = { ...tool, async_execution: true };
    apiMocks.updateAsyncExecution.mockResolvedValue(updated);

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.tools).toHaveLength(1);
    });

    await act(async () => {
      await result.current.toggleAsyncExecution(result.current.tools[0]);
    });

    expect(apiMocks.updateAsyncExecution).toHaveBeenCalledWith(
      "a",
      true,
      "agent-1",
    );
    expect(messageMock.success).toHaveBeenCalledWith(
      "tools.asyncExecutionEnabled",
    );
    expect(result.current.tools[0].async_execution).toBe(true);
  });

  it("enableAll with no disabled tools shows info('tools.allEnabled') and skips toggleTool", async () => {
    const tool = makeTool({ name: "a", enabled: true });
    apiMocks.listTools.mockResolvedValue([tool]);

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.tools).toHaveLength(1);
    });

    await act(async () => {
      await result.current.enableAll();
    });

    expect(messageMock.info).toHaveBeenCalledWith("tools.allEnabled");
    expect(apiMocks.toggleTool).not.toHaveBeenCalled();
    expect(result.current.batchLoading).toBe(false);
  });

  it("enableAll toggles all disabled tools and shows enableAllSuccess", async () => {
    const t1 = makeTool({ name: "a", enabled: false });
    const t2 = makeTool({ name: "b", enabled: false });
    apiMocks.listTools.mockResolvedValue([t1, t2]);
    apiMocks.toggleTool.mockImplementation(async (name: string) => ({
      ...makeTool({ name }),
      enabled: true,
    }));

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.tools).toHaveLength(2);
    });

    await act(async () => {
      await result.current.enableAll();
    });

    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(2);
    expect(apiMocks.toggleTool).toHaveBeenCalledWith("a", "agent-1");
    expect(apiMocks.toggleTool).toHaveBeenCalledWith("b", "agent-1");
    expect(messageMock.success).toHaveBeenCalledWith("tools.enableAllSuccess");
    expect(result.current.tools.every((t) => t.enabled)).toBe(true);
  });

  it("reloads after all requests settle when a batch only partially succeeds", async () => {
    const failed = makeTool({ name: "failed" });
    const succeeded = makeTool({ name: "succeeded", enabled: true });
    const pending = deferred<ToolInfo>();
    apiMocks.listTools
      .mockResolvedValueOnce([failed, { ...succeeded, enabled: false }])
      .mockResolvedValueOnce([failed, succeeded]);
    apiMocks.toggleTool
      .mockRejectedValueOnce(new Error("fail"))
      .mockReturnValueOnce(pending.promise);

    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    let batch!: Promise<void>;
    await act(async () => {
      batch = result.current.enableAll();
    });
    expect(apiMocks.listTools).toHaveBeenCalledTimes(1);
    expect(result.current.batchLoading).toBe(true);

    await act(async () => {
      pending.resolve(succeeded);
      await batch;
    });
    expect(apiMocks.listTools).toHaveBeenCalledTimes(2);
    expect(result.current.tools).toEqual([failed, succeeded]);
    expect(result.current.batchLoading).toBe(false);
    expect(messageMock.error).not.toHaveBeenCalled();
    expect(result.current.recovery).toMatchObject({
      total: 2,
      names: ["failed"],
      unknown: false,
    });
    expect(result.current.retryNames).toEqual(["failed"]);
  });

  it("saveToolConfig succeeds silently for autosave", async () => {
    apiMocks.updateToolConfig.mockResolvedValue({
      status: "ok",
      message: "saved",
    });

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.saveToolConfig("a", { key: "value" });
    });

    expect(apiMocks.updateToolConfig).toHaveBeenCalledWith(
      "a",
      {
        key: "value",
      },
      "agent-1",
    );
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("keeps an in-flight edit bound to its original agent", async () => {
    const { result, rerender } = renderToolsHook();
    const saveOriginal = result.current.saveToolConfig;
    let finishValidation!: () => void;
    const validation = new Promise<void>((resolve) => {
      finishValidation = resolve;
    });
    const pendingSave = (async () => {
      await validation;
      await saveOriginal("a", { key: "draft-a" });
    })();
    hoisted.selectedAgent = "agent-2";
    rerender();
    await act(async () => {
      finishValidation();
      await pendingSave;
    });
    expect(apiMocks.updateToolConfig).toHaveBeenLastCalledWith(
      "a",
      { key: "draft-a" },
      "agent-1",
    );
    await act(async () => {
      await result.current.saveToolConfig("a", { key: "draft-a" }, "agent-1");
    });
    expect(apiMocks.updateToolConfig).toHaveBeenLastCalledWith(
      "a",
      { key: "draft-a" },
      "agent-1",
    );
    hoisted.selectedAgent = "agent-1";
  });

  it("saveToolConfig failure shows message.error('tools.configSaveError') and rethrows", async () => {
    apiMocks.updateToolConfig.mockRejectedValue(new Error("save failed"));

    const { result } = renderToolsHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await expect(
        result.current.saveToolConfig("a", { key: "value" }),
      ).rejects.toThrow("save failed");
    });

    expect(messageMock.error).toHaveBeenCalledWith("tools.configSaveError");
  });
});

describe("batch safety", () => {
  const rows = ["a", "b", "c"].map((name) => makeTool({ name, enabled: true }));
  beforeEach(() => {
    hoisted.selectedAgent = "agent-1";
    messageMock.error.mockClear();
    messageMock.success.mockClear();
    apiMocks.listTools.mockReset().mockResolvedValue(rows);
    apiMocks.toggleTool.mockReset();
  });
  it.each([
    [true, 500],
    [false, 500],
    [true, 403],
    [false, 403],
  ] as const)(
    "blocks lost manual writes outside the original batch (goal %s, status %s)",
    async (enabled, status) => {
      const [a, b, c] = rows.map((tool, i) => ({
        ...tool,
        enabled: i === 2 ? enabled : !enabled,
      }));
      const changed = { ...a, enabled };
      const applied = { ...c, enabled: !enabled };
      apiMocks.listTools
        .mockResolvedValueOnce([a, b, c])
        .mockResolvedValueOnce([changed, b, c])
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce([changed, b, applied]);
      apiMocks.toggleTool
        .mockResolvedValueOnce(changed)
        .mockRejectedValueOnce({ status })
        .mockRejectedValueOnce(new Error("lost"));
      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        if (enabled) await result.current.enableAll();
        else await result.current.disableAll();
        await result.current.toggleEnabled(c);
        await result.current.toggleEnabled(c);
      });
      expect(result.current.unverified).toEqual(["c"]);
      expect(result.current.batchBlocked).toBe(true);
      expect(result.current.retryNames).toEqual([]);
      await act(async () => {
        await result.current.loadTools({ background: true });
        await result.current.toggleEnabled(c);
      });
      expect(result.current.needsRefresh).toBe(true);
      expect(result.current.unverified).toEqual(["c"]);
      await act(async () => result.current.loadTools({ background: true }));
      expect(result.current.unverified).toEqual([]);
      expect(result.current.tools).toEqual([changed, b, applied]);
      expect(result.current.recovery).toMatchObject({ total: 2, names: ["b"] });
      expect(result.current.retryNames).toEqual(status === 403 ? [] : ["b"]);
      expect(apiMocks.toggleTool.mock.calls.map(([name]) => name)).toEqual([
        "a",
        "b",
        "c",
      ]);
    },
  );
  it("coalesces same-tick manual verification while a lost switch is locked", async () => {
    const read = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockReturnValue(read.promise);
    apiMocks.toggleTool.mockRejectedValueOnce(new Error("lost"));
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => result.current.toggleEnabled(rows[0]));
    act(() => {
      void result.current.loadTools({ background: true });
      void result.current.loadTools({ background: true });
    });
    expect(apiMocks.listTools).toHaveBeenCalledTimes(2);
    expect(result.current.refreshState).toBe("retrying");
    await act(async () => read.resolve(rows));
    expect(result.current.needsRefresh).toBe(false);
    expect(result.current.refreshState).toBe("idle");
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(1);
  });

  it("keeps individual writes uncertain across stale or invalid reads even without a batch", async () => {
    const read = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockReturnValueOnce(Promise.resolve(rows))
      .mockReturnValueOnce(read.promise)
      .mockResolvedValueOnce([rows[0], rows[0]])
      .mockResolvedValueOnce(rows.map((row) => ({ ...row, enabled: false })));
    apiMocks.toggleTool.mockRejectedValue(new Error("lost"));
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => {
      void result.current.loadTools({ background: true });
    });
    await act(async () => {
      await Promise.all([
        result.current.toggleEnabled(rows[0]),
        result.current.toggleEnabled(rows[1]),
      ]);
      read.resolve(rows);
    });
    expect(result.current.recovery).toBeUndefined();
    expect(result.current.unverified).toEqual(["a", "b"]);
    await act(async () => {
      await result.current.loadTools({ background: true });
      await result.current.toggleEnabled(rows[0]);
      await result.current.disableAll();
    });
    expect(result.current.needsRefresh).toBe(true);
    expect(result.current.retryBatch).toBeUndefined();
    await act(async () => result.current.loadTools({ background: true }));
    expect(result.current.needsRefresh).toBe(false);
    expect(result.current.tools.every((row) => !row.enabled)).toBe(true);
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(2);
  });
  it("does not attach a standalone lost write or a late read to another agent", async () => {
    const read = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockReturnValueOnce(read.promise)
      .mockResolvedValueOnce([rows[0]]);
    apiMocks.toggleTool.mockRejectedValueOnce({ status: 403 });
    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => result.current.toggleEnabled(rows[0]));
    expect(result.current.needsRefresh).toBe(true);
    act(() => {
      void result.current.loadTools({ background: true });
    });
    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => read.resolve(rows));
    expect(result.current.unverified).toEqual([]);
    expect(result.current.tools).toEqual([rows[0]]);
    expect(apiMocks.toggleTool).toHaveBeenCalledExactlyOnceWith("a", "agent-1");
  });
  it("keeps an unrelated lost write locked when the batch becomes complete", async () => {
    const c = { ...rows[2], enabled: false };
    const toggle = deferred<ToolInfo>();
    apiMocks.listTools
      .mockResolvedValueOnce([rows[0], c])
      .mockResolvedValueOnce([rows[0], c]);
    apiMocks.toggleTool
      .mockRejectedValueOnce(new Error("lost"))
      .mockReturnValueOnce(toggle.promise)
      .mockRejectedValueOnce(new Error("lost"));
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => result.current.disableAll());
    await act(async () => {
      const late = result.current.toggleEnabled(rows[0]);
      await result.current.toggleEnabled(c);
      toggle.resolve({ ...rows[0], enabled: false });
      await late;
    });
    expect(result.current.recovery).toBeUndefined();
    expect(result.current.unverified).toEqual(["c"]);
    expect(result.current.needsRefresh).toBe(true);
    expect(result.current.retryBatch).toBeUndefined();
  });
  it.each([
    [false, 403],
    [false, 500],
    [true, 403],
    [true, 500],
  ] as const)(
    "only drops the manual edit from confirmed status (goal %s, error %s)",
    async (enabled, status) => {
      const initial = rows
        .slice(0, 2)
        .map((t) => ({ ...t, enabled: !enabled }));
      const changed = { ...initial[0], enabled };
      apiMocks.listTools
        .mockResolvedValueOnce(initial)
        .mockResolvedValue([changed, initial[1]]);
      apiMocks.toggleTool
        .mockResolvedValueOnce(changed)
        .mockRejectedValueOnce({ status })
        .mockRejectedValueOnce(new Error("lost"));
      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        if (enabled) await result.current.enableAll();
        else await result.current.disableAll();
      });
      expect(result.current.recovery?.names).toEqual(["b"]);
      await act(async () => {
        await result.current.toggleEnabled(changed);
      });
      expect(result.current.unverified).toEqual(["a"]);
      expect(result.current.needsRefresh).toBe(true);
      expect(result.current.retryNames).toEqual([]);
      await act(async () => {
        await result.current.toggleEnabled(initial[1]);
        await result.current.loadTools({ background: true });
      });
      expect(result.current.needsRefresh).toBe(false);
      expect(result.current.unverified).toEqual([]);
      expect(result.current.retryNames).toEqual(status === 403 ? [] : ["b"]);
      expect(apiMocks.toggleTool.mock.calls.map(([name]) => name)).toEqual([
        "a",
        "b",
        "a",
      ]);
    },
  );

  it("locks on an uncertain read and retries only confirmed failures", async () => {
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([
        { ...rows[0], enabled: false },
        rows[1],
        { ...rows[2], enabled: false },
        makeTool({ name: "new", enabled: true }),
      ]);
    apiMocks.toggleTool
      .mockResolvedValueOnce({ ...rows[0], enabled: false })
      .mockRejectedValueOnce(new Error("500"))
      .mockRejectedValueOnce(new Error("lost"))
      .mockResolvedValueOnce({ ...rows[1], enabled: false });
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.applyBatch(false, ["a", "b", "c"]);
    });
    expect(result.current.needsRefresh).toBe(true);
    expect(result.current.recovery?.names).toEqual(["b", "c"]);
    expect(result.current.retryNames).toEqual([]);
    await act(async () => {
      await result.current.toggleEnabled(rows[1]);
      await result.current.disableAll();
    });
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(3);
    await act(async () => {
      await result.current.loadTools({ background: true });
    });
    expect(result.current.retryNames).toEqual(["b"]);
    await act(async () => {
      await result.current.retryBatch?.();
    });
    expect(apiMocks.toggleTool.mock.calls.map((c) => c[0])).toEqual([
      "a",
      "b",
      "c",
      "b",
    ]);
    expect(apiMocks.listTools).toHaveBeenCalledTimes(4);
    expect(result.current.recovery).toBeUndefined();
  });
  it("rejects stale targets, duplicate submits, denied and missing retries", async () => {
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockResolvedValueOnce(rows.slice(0, 2));
    apiMocks.toggleTool
      .mockRejectedValueOnce({ status: 403 })
      .mockResolvedValueOnce(rows[1])
      .mockRejectedValueOnce({ status: 404 });
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.applyBatch(false, ["a", "b", "x"]);
    });
    expect(apiMocks.toggleTool).not.toHaveBeenCalled();
    await act(async () => {
      await Promise.all([
        result.current.disableAll(),
        result.current.disableAll(),
        result.current.toggleEnabled(rows[0]),
      ]);
    });
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(3);
    expect(result.current.retryNames).toEqual(["b"]);
    expect(result.current.recovery?.denied).toEqual(["a"]);
  });
  it("reconciles a lost receipt without reporting a failure or resending", async () => {
    apiMocks.listTools
      .mockResolvedValueOnce([rows[0]])
      .mockResolvedValueOnce([{ ...rows[0], enabled: false }]);
    apiMocks.toggleTool.mockRejectedValueOnce(new Error("private detail"));
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.disableAll();
    });
    expect(result.current.recovery).toBeUndefined();
    expect(result.current.retryBatch).toBeFalsy();
    expect(apiMocks.toggleTool).toHaveBeenCalledOnce();
    expect(messageMock.error).not.toHaveBeenCalled();
    expect(messageMock.success).toHaveBeenCalledWith("tools.batchResult");
  });

  it.each(["changed", "removed", "offline", "revoked", "agent"] as const)(
    "checks the current owner and state before retrying (%s)",
    async (mode) => {
      const pending = deferred<ToolInfo[]>();
      apiMocks.listTools
        .mockResolvedValueOnce([rows[0]])
        .mockResolvedValueOnce([rows[0]])
        .mockReturnValueOnce(pending.promise);
      apiMocks.toggleTool.mockRejectedValueOnce(new Error("lost"));
      const { result, rerender } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        await result.current.disableAll();
      });
      expect(result.current.retryNames).toEqual(["a"]);
      const retry = result.current.retryBatch!;
      act(() => {
        void retry();
        void retry();
      });
      expect(apiMocks.listTools).toHaveBeenCalledTimes(3);
      expect(apiMocks.listTools).toHaveBeenLastCalledWith("agent-1");
      expect(apiMocks.toggleTool).toHaveBeenCalledTimes(1);
      if (mode === "agent") {
        hoisted.selectedAgent = "agent-2";
        rerender();
        await waitFor(() => expect(result.current.ready).toBe(true));
      }
      await act(async () => {
        if (mode === "offline" || mode === "revoked")
          pending.reject({ status: mode === "offline" ? 503 : 403 });
        else
          pending.resolve(
            mode === "removed"
              ? []
              : [{ ...rows[0], enabled: mode === "agent" }],
          );
      });
      expect(apiMocks.toggleTool).toHaveBeenCalledExactlyOnceWith(
        "a",
        "agent-1",
      );
      expect(result.current.retryBatch).toBeFalsy();
      if (mode === "changed") {
        expect(result.current.recovery).toBeUndefined();
        expect(result.current.tools[0].enabled).toBe(false);
        expect(messageMock.success).toHaveBeenCalledWith("tools.batchResult");
      } else expect(messageMock.success).not.toHaveBeenCalled();
      if (mode === "offline" || mode === "revoked")
        expect(result.current.needsRefresh).toBe(true);
    },
  );
  it("retries only still-unmet original failures, never an added tool", async () => {
    const disabled = (i: number) => ({ ...rows[i], enabled: false });
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockResolvedValueOnce([disabled(0), rows[1], rows[2]])
      .mockResolvedValueOnce([
        rows[0],
        disabled(1),
        rows[2],
        makeTool({ name: "d", enabled: true }),
      ]);
    apiMocks.toggleTool
      .mockResolvedValueOnce(disabled(0))
      .mockRejectedValueOnce(new Error("lost"))
      .mockRejectedValueOnce(new Error("lost"))
      .mockResolvedValueOnce(disabled(2));
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.disableAll();
    });
    expect(result.current.retryNames).toEqual(["b", "c"]);
    await act(async () => {
      await result.current.retryBatch?.();
    });
    expect(apiMocks.toggleTool.mock.calls.map(([name]) => name)).toEqual([
      "a",
      "b",
      "c",
      "c",
    ]);
    expect(result.current.recovery?.names).toEqual(["a"]);
    expect(result.current.retryNames).toEqual([]);
    expect(result.current.tools.map((t) => t.enabled)).toEqual([
      true,
      false,
      false,
      true,
    ]);
  });

  it.each(["reversed", "missing"] as const)(
    "reports a confirmed tool as unresolved when later %s, without retrying it",
    async (mode) => {
      const initial = rows.slice(0, 2);
      const done = initial.map((tool) => ({ ...tool, enabled: false }));
      apiMocks.listTools
        .mockResolvedValueOnce(initial)
        .mockResolvedValueOnce(
          mode === "reversed" ? [rows[0], done[1]] : [done[1]],
        );
      apiMocks.toggleTool
        .mockResolvedValueOnce(done[0])
        .mockRejectedValueOnce(new Error("lost"));
      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        await result.current.disableAll();
      });
      expect(result.current.recovery).toMatchObject({ total: 2, names: ["a"] });
      expect(result.current.retryNames).toEqual([]);
      expect(messageMock.success).not.toHaveBeenCalled();
      expect(apiMocks.toggleTool).toHaveBeenCalledTimes(2);
    },
  );
  it("tracks manual changes against the original scope without growing the retry set", async () => {
    const first = { ...rows[0], enabled: false };
    apiMocks.listTools
      .mockResolvedValueOnce(rows.slice(0, 2))
      .mockResolvedValueOnce([first, rows[1]]);
    apiMocks.toggleTool
      .mockResolvedValueOnce(first)
      .mockRejectedValueOnce(new Error("lost"))
      .mockResolvedValueOnce(rows[0])
      .mockResolvedValueOnce({ ...rows[1], enabled: false });
    const { result } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.disableAll();
    });
    expect(result.current.recovery?.names).toEqual(["b"]);
    await act(async () => {
      await result.current.toggleEnabled(first);
    });
    expect(result.current.recovery).toMatchObject({
      total: 2,
      names: ["a", "b"],
    });
    expect(result.current.retryNames).toEqual(["b"]);
    await act(async () => {
      await result.current.retryBatch?.();
    });
    expect(result.current.recovery?.names).toEqual(["a"]);
    expect(result.current.retryNames).toEqual([]);
    expect(apiMocks.toggleTool.mock.calls.map(([name]) => name)).toEqual([
      "a",
      "b",
      "a",
      "b",
    ]);
  });

  it.each([
    [false, "after", true],
    [true, "after", true],
    [false, "before", true],
    [true, "before", true],
    [false, "after", false],
    [true, "before", false],
  ] as const)(
    "keeps an overlapping switch and its count together (enabled=%s, GET %s, success=%s)",
    async (enabled, order, succeeds) => {
      const read = deferred<ToolInfo[]>();
      const edit = deferred<ToolInfo>();
      const a = { ...rows[0], enabled };
      const b = rows[1];
      const c = rows[2];
      apiMocks.listTools
        .mockResolvedValueOnce(rows)
        .mockResolvedValueOnce([a, b, c])
        .mockReturnValueOnce(read.promise);
      if (enabled) apiMocks.toggleTool.mockRejectedValueOnce(new Error("lost"));
      else apiMocks.toggleTool.mockResolvedValueOnce(a);
      apiMocks.toggleTool
        .mockRejectedValueOnce(new Error("lost"))
        .mockRejectedValueOnce({ status: 403 })
        .mockReturnValueOnce(edit.promise);
      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        await result.current.disableAll();
      });
      act(() => {
        void result.current.loadTools({ background: true });
        void result.current.toggleEnabled(a);
      });
      const finishRead = () =>
        act(async () => read.resolve([a, { ...b, enabled: false }, c]));
      if (order === "before") {
        await finishRead();
        expect.soft(result.current.recovery?.names).toContain("a");
        expect(result.current.batchBlocked).toBe(true);
      }
      await act(async () => {
        if (succeeds) edit.resolve({ ...a, enabled: !enabled });
        else edit.reject(new Error("lost"));
      });
      if (order === "after") await finishRead();
      expect(result.current.tools.map((t) => t.enabled)).toEqual([
        succeeds ? !enabled : enabled,
        false,
        true,
      ]);
      expect(result.current.recovery?.names).toEqual(
        succeeds && enabled ? ["c"] : ["a", "c"],
      );
      expect(result.current.needsRefresh).toBe(!succeeds);
      expect(result.current.retryNames).toEqual([]);
      expect(apiMocks.toggleTool.mock.calls.map(([name]) => name)).toEqual([
        "a",
        "b",
        "c",
        "a",
      ]);
    },
  );

  it.each(["duplicate", "invalid"] as const)(
    "does not replace confirmed rows or retry on a %s snapshot",
    async (mode) => {
      const first = { ...rows[0], enabled: false };
      const invalid =
        mode === "duplicate"
          ? [rows[0], first, rows[1]]
          : [rows[0], { ...rows[1], enabled: null } as unknown as ToolInfo];
      apiMocks.listTools
        .mockResolvedValueOnce(rows.slice(0, 2))
        .mockResolvedValueOnce([first, rows[1]])
        .mockResolvedValueOnce(invalid);
      apiMocks.toggleTool
        .mockResolvedValueOnce(first)
        .mockRejectedValueOnce(new Error("lost"));
      const { result } = renderToolsHook();
      await waitFor(() => expect(result.current.ready).toBe(true));
      await act(async () => {
        await result.current.disableAll();
      });
      expect(result.current.retryNames).toEqual(["b"]);
      await act(async () => {
        await result.current.retryBatch?.();
      });
      expect(result.current.tools).toEqual([first, rows[1]]);
      expect(result.current.needsRefresh).toBe(true);
      expect(result.current.retryBatch).toBeUndefined();
      expect(apiMocks.toggleTool).toHaveBeenCalledTimes(2);
    },
  );

  it("drops a stale read and manual result together on agent change", async () => {
    const read = deferred<ToolInfo[]>(),
      edit = deferred<ToolInfo>();
    apiMocks.listTools
      .mockResolvedValueOnce(rows)
      .mockResolvedValueOnce(rows)
      .mockReturnValueOnce(read.promise)
      .mockResolvedValueOnce([rows[2]]);
    apiMocks.toggleTool
      .mockRejectedValueOnce(new Error())
      .mockRejectedValueOnce(new Error())
      .mockRejectedValueOnce(new Error())
      .mockReturnValueOnce(edit.promise);
    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      await result.current.disableAll();
    });
    act(() => {
      void result.current.loadTools({ background: true });
      void result.current.toggleEnabled(rows[0]);
    });
    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    await act(async () => {
      edit.resolve({ ...rows[0], enabled: false });
      read.resolve(rows);
    });
    expect(result.current.tools).toEqual([rows[2]]);
    expect(result.current.recovery).toBeUndefined();
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(4);
  });

  it("does not attribute a late reconciliation to a different agent", async () => {
    const pending = deferred<ToolInfo[]>();
    apiMocks.listTools
      .mockResolvedValueOnce([rows[0]])
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce([rows[1]]);
    apiMocks.toggleTool.mockRejectedValueOnce(new Error("lost"));
    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => {
      void result.current.disableAll();
    });
    await waitFor(() => expect(result.current.needsRefresh).toBe(true));
    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.tools).toEqual([rows[1]]));
    await act(async () => pending.resolve([{ ...rows[0], enabled: false }]));
    expect(result.current.tools).toEqual([rows[1]]);
    expect(result.current.recovery).toBeUndefined();
    expect(messageMock.success).not.toHaveBeenCalled();
    expect(apiMocks.toggleTool).toHaveBeenCalledExactlyOnceWith("a", "agent-1");
  });
  it("isolates a pending switch across A to B to A", async () => {
    const pending = deferred<ToolInfo>();
    apiMocks.toggleTool.mockReturnValueOnce(pending.promise);
    const { result, rerender } = renderToolsHook();
    await waitFor(() => expect(result.current.ready).toBe(true));
    act(() => {
      void result.current.toggleEnabled(rows[0]);
      void result.current.disableAll();
    });
    expect(apiMocks.toggleTool).toHaveBeenCalledTimes(1);
    hoisted.selectedAgent = "agent-2";
    rerender();
    await waitFor(() => expect(result.current.ready).toBe(true));
    hoisted.selectedAgent = "agent-1";
    rerender();
    expect(result.current.ready).toBe(false);
    expect(apiMocks.listTools).toHaveBeenCalledTimes(2);
    await act(async () => pending.resolve({ ...rows[0], enabled: false }));
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.tools).toEqual(rows);
    expect(result.current.batchBlocked).toBe(false);
  });
  it.each(["switch", "remount"])(
    "waits before reading the same agent after %s",
    async (mode) => {
      const pending = deferred<ToolInfo>();
      let server = rows[0];
      apiMocks.listTools.mockImplementation(async () => [server]);
      apiMocks.toggleTool.mockReturnValueOnce(pending.promise);
      let hook = renderToolsHook();
      await waitFor(() => expect(hook.result.current.ready).toBe(true));
      act(() => {
        void hook.result.current.disableAll();
      });
      if (mode === "switch") {
        hoisted.selectedAgent = "agent-2";
        hook.rerender();
        await waitFor(() => expect(hook.result.current.ready).toBe(true));
        hoisted.selectedAgent = "agent-1";
        hook.rerender();
      } else {
        hook.unmount();
        hook = renderToolsHook();
      }
      expect(hook.result.current.ready).toBe(false);
      await act(async () => {
        await hook.result.current.disableAll();
      });
      server = { ...rows[0], enabled: false };
      await act(async () => pending.resolve(server));
      await waitFor(() => expect(hook.result.current.ready).toBe(true));
      expect(hook.result.current.tools).toEqual([server]);
      await act(async () => {
        await hook.result.current.disableAll();
      });
      expect(apiMocks.toggleTool).toHaveBeenCalledExactlyOnceWith(
        "a",
        "agent-1",
      );
    },
  );
});
