import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import type { AgentsRunningConfig } from "../../../api/types";
import { SettingsRuntimeConfigContext } from "../../SettingsCenter/SettingsSearchRequest";

// vi.hoisted runs before the hoisted vi.mock factories, so the shared mock
// objects are available inside them.
const hoisted = vi.hoisted(() => {
  const mockSetFieldsValue = vi.fn();
  const mockValidateFields = vi.fn();
  const mockGetFieldsValue = vi.fn();
  const mockFormInstance = {
    setFieldsValue: mockSetFieldsValue,
    validateFields: mockValidateFields,
    getFieldsValue: mockGetFieldsValue,
  };
  const messageMock = {
    success: vi.fn(),
    error: vi.fn(),
    destroy: vi.fn(),
  };
  const apiMocks = {
    listAgents: vi.fn(),
    getAgentRunningConfig: vi.fn(),
    getAgentLanguage: vi.fn(),
    getUserTimezone: vi.fn(),
    updateAgentRunningConfig: vi.fn(),
    updateAgentLanguage: vi.fn(),
    updateUserTimezone: vi.fn(),
  };
  const modalConfirmMock = vi.fn();
  // A stable translation function so useCallback dependencies don't change on
  // every render and trigger an infinite fetchConfig loop via useEffect.
  const stableT = (k: string) => k;
  const observe = new Set<(a: unknown, b: unknown) => void>();
  const agentState = { selectedAgent: "agent-1" };
  return {
    mockSetFieldsValue,
    mockValidateFields,
    mockGetFieldsValue,
    mockFormInstance,
    messageMock,
    apiMocks,
    modalConfirmMock,
    stableT,
    agentState,
    observe,
  };
});

vi.mock("@agentscope-ai/design", async () => {
  const React = await import("react");
  const passThrough = ({ children, ...props }: Record<string, unknown>) =>
    React.createElement("div", props, children as React.ReactNode);
  const Modal = Object.assign(passThrough, {
    confirm: hoisted.modalConfirmMock,
    info: vi.fn(),
    warning: vi.fn(),
    error: vi.fn(),
  });
  const Form = Object.assign(passThrough, {
    Item: passThrough,
    useForm: () => [hoisted.mockFormInstance],
  });
  return { __esModule: true, Modal, Form };
});

vi.mock("../../../api", () => ({
  __esModule: true,
  default: hoisted.apiMocks,
  agentsApi: hoisted.apiMocks,
}));

vi.mock("../../../stores/agentStore", () => {
  const useAgentStore = Object.assign(
    () => ({ selectedAgent: hoisted.agentState.selectedAgent }),
    {
      getState: () => hoisted.agentState,
      subscribe: (listener: (a: unknown, b: unknown) => void) => {
        hoisted.observe.add(listener);
        return () => hoisted.observe.delete(listener);
      },
    },
  );
  return { useAgentStore };
});

vi.mock("../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: hoisted.messageMock }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: hoisted.stableT }),
}));

import { useAgentConfig } from "./useAgentConfig";

const {
  mockSetFieldsValue,
  mockValidateFields,
  mockGetFieldsValue,
  apiMocks,
  messageMock,
  modalConfirmMock,
  agentState,
} = hoisted;

type Config = AgentsRunningConfig;

function makeConfig(overrides: Partial<Config> = {}): Config {
  return {
    max_iters: 10,
    loop: {
      doom_loop: {
        enabled: true,
        window_size: 3,
        similarity_threshold: 1.0,
        stages: [],
      },
    },
    shell_command_timeout: 60,
    shell_command_executable: "",
    llm_retry_enabled: true,
    llm_max_retries: 3,
    llm_backoff_base: 1,
    llm_backoff_cap: 10,
    llm_max_concurrent: 5,
    llm_max_qpm: 60,
    llm_rate_limit_pause: 1,
    llm_rate_limit_jitter: 0,
    llm_acquire_timeout: 30,
    history_max_length: 100,
    context_manager_backend: "light",
    light_context_config: {
      max_input_length: 1000,
    } as unknown as Config["light_context_config"],
    memory_manager_backend: "remelight",
    memory_backend_configs: {},
    reme_light_memory_config:
      {} as unknown as Config["reme_light_memory_config"],
    approval_level: "AUTO",
    auto_title_config: { enabled: true, timeout_seconds: 30 },
    ...overrides,
  };
}

function renderConfigHook(onConfigLoaded?: (config: Config) => void) {
  return renderHook(() => useAgentConfig(onConfigLoaded));
}

describe("useAgentConfig", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.listAgents.mockImplementation(async () => ({
      agents: ["agent-1", "agent-2"].map((id) => ({
        id,
        workspace_dir: "/" + id,
      })),
    }));
    mockSetFieldsValue.mockReset();
    mockValidateFields.mockReset();
    mockGetFieldsValue.mockReset();
    apiMocks.getAgentRunningConfig.mockReset();
    apiMocks.getAgentLanguage.mockReset();
    apiMocks.getUserTimezone.mockReset();
    apiMocks.updateAgentRunningConfig.mockReset();
    apiMocks.updateAgentLanguage.mockReset();
    apiMocks.updateUserTimezone.mockReset();
    messageMock.success.mockReset();
    messageMock.error.mockReset();
    modalConfirmMock.mockReset();
    agentState.selectedAgent = "agent-1";

    apiMocks.getAgentRunningConfig.mockResolvedValue(makeConfig());
    apiMocks.getAgentLanguage.mockResolvedValue({ language: "en" });
    apiMocks.getUserTimezone.mockResolvedValue({ timezone: "UTC" });
    mockValidateFields.mockResolvedValue(makeConfig());
    mockGetFieldsValue.mockReturnValue(makeConfig());
  });

  function gate() {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    return { pending, release };
  }

  async function openAgent(id: string) {
    agentState.selectedAgent = id;
    const view = renderConfigHook();
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    return view;
  }

  it.each([
    "navigate",
    "replace",
    "retry",
    "unknown",
    "changed",
    "deleted",
    "retry-conflict",
  ])("isolates a rejected draft on %s", async (mode) => {
    const id = "draft-" + mode;
    let workspace = "/old";
    apiMocks.listAgents.mockImplementation(async () => ({
      agents: [{ id, workspace_dir: workspace }],
    }));
    let stored = 7;
    apiMocks.getAgentRunningConfig.mockImplementation(async () =>
      makeConfig({ history_max_length: stored }),
    );
    apiMocks.updateAgentRunningConfig.mockImplementation(
      async (config: Config, owner: string) => {
        expect(owner).toBe(id);
        if (config.history_max_length === 12) throw Error("422");
        stored = config.history_max_length;
        return config;
      },
    );
    const a = await openAgent(id);
    mockGetFieldsValue.mockReturnValue({ history_max_length: 12 });
    await act(async () => {
      a.result.current.scheduleSave();
      await a.result.current.flushSave();
    });
    expect(a.result.current.formState).toBe("failed");
    a.unmount();
    const b = await openAgent("other");
    b.unmount();
    if (mode === "replace") {
      workspace = "/new";
      stored = 31;
    }
    if (mode === "changed") stored = 31;
    if (mode === "deleted") {
      for (const callback of hoisted.observe)
        callback(
          { agents: [] },
          { agents: [{ id, workspace_dir: workspace }] },
        );
    }
    const back = await openAgent(id);
    const fields = mockSetFieldsValue.mock.lastCall?.[0];
    if (["replace", "changed", "deleted"].includes(mode)) {
      expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
      expect(fields.history_max_length).toBe(stored);
      expect(back.result.current.formState).toBe("idle");
      return;
    }
    expect(fields.history_max_length).toBe(12);
    expect(back.result.current.formState).toBe("failed");
    if (mode === "retry-conflict") {
      stored = 55;
      await act(async () => {
        await back.result.current.flushSave();
      });
      expect(stored).toBe(55);
      expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
      expect(back.result.current.error).toBe("runtimeDesign.draftConflict");
      await act(async () => {
        await back.result.current.fetchConfig();
      });
      expect(back.result.current.formState).toBe("idle");
      expect(mockSetFieldsValue.mock.lastCall?.[0].history_max_length).toBe(55);
      expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
      return;
    }
    if (mode !== "navigate") {
      workspace = mode === "retry" ? "/new" : "";
      await act(async () => {
        await back.result.current.flushSave();
      });
      expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
      expect(stored).toBe(7);
      return;
    }
    await act(async () => {
      expect(await back.result.current.navigate()).toBe(true);
      expect(await back.result.current.navigate()).toBe(true);
    });
    expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
    expect(back.result.current.formState).toBe("failed");
    mockGetFieldsValue.mockReturnValue({ history_max_length: 9 });
    await act(async () => {
      back.result.current.scheduleSave();
      await back.result.current.flushSave();
    });
    expect(stored).toBe(9);
    expect(back.result.current.formState).toBe("saved");
    expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(2);
  });

  it.each([false, true])(
    "queues Paris behind Tokyo and ignores superseded retries (reject=%s)",
    async (reject) => {
      const tokyo = gate();
      let stored = "UTC";
      apiMocks.getUserTimezone.mockImplementation(async () => ({
        timezone: stored,
      }));
      apiMocks.updateUserTimezone.mockImplementation(async (value: string) => {
        if (value === "Asia/Tokyo") {
          await tokyo.pending;
          if (reject) throw Error("offline");
        }
        stored = value;
        return { timezone: value };
      });
      const a = await openAgent("agent-1");
      let old!: Promise<boolean>;
      act(() => {
        a.result.current.handleTimezoneChange("Asia/Tokyo");
        old = a.result.current.flushTimezone();
      });
      a.unmount();
      const b = await openAgent("agent-2");
      let latest!: Promise<boolean>;
      await act(async () => {
        b.result.current.handleTimezoneChange("Europe/Paris");
        latest = b.result.current.flushTimezone();
        void b.result.current.flushTimezone();
      });
      const before = apiMocks.updateUserTimezone.mock.calls.slice();
      const during = b.result.current.timezoneState;
      await act(async () => {
        tokyo.release();
        await old;
        expect(await latest).toBe(true);
        await a.result.current.flushTimezone();
      });
      expect(before).toEqual([["Asia/Tokyo"]]);
      expect(during).toBe("saving");
      expect(apiMocks.updateUserTimezone.mock.calls).toEqual([
        ["Asia/Tokyo"],
        ["Europe/Paris"],
      ]);
      expect(stored).toBe("Europe/Paris");
      expect(b.result.current.timezoneState).toBe("saved");
      b.unmount();
      const read = await openAgent("agent-1");
      expect(read.result.current.timezone).toBe("Europe/Paris");
    },
  );

  it("rejects a detached retry after another agent saved the global timezone", async () => {
    apiMocks.updateUserTimezone
      .mockRejectedValueOnce(Error("offline"))
      .mockResolvedValue({ timezone: "Europe/Paris" });
    const a = await openAgent("agent-1");
    act(() => a.result.current.handleTimezoneChange("Asia/Tokyo"));
    await act(async () => {
      expect(await a.result.current.flushTimezone()).toBe(false);
    });
    const retry = a.result.current.flushTimezone;
    a.unmount();
    const b = await openAgent("agent-2");
    expect(b.result.current.timezoneState).toBe("failed");
    expect(b.result.current.timezone).toBe("Asia/Tokyo");
    act(() => b.result.current.handleTimezoneChange("Europe/Paris"));
    await act(async () => {
      await b.result.current.flushTimezone();
      await retry();
    });
    expect(apiMocks.updateUserTimezone.mock.calls).toEqual([
      ["Asia/Tokyo"],
      ["Europe/Paris"],
    ]);
    expect(b.result.current.timezoneState).toBe("saved");
    expect(messageMock.error).not.toHaveBeenCalled();
  });

  it("drains an edit queued during a PUT before reopening the form", async () => {
    let stored = makeConfig();
    const first = gate();
    const second = gate();
    apiMocks.getAgentRunningConfig.mockImplementation(async () => stored);
    apiMocks.updateAgentRunningConfig.mockImplementation(
      async (config: Config) => {
        await (config.history_max_length === 120 ? first : second).pending;
        stored = config;
        return config;
      },
    );
    const a = await openAgent("agent-1");
    mockGetFieldsValue.mockReturnValue({ history_max_length: 120 });
    await act(async () => {
      a.result.current.scheduleSave();
      void a.result.current.flushSave();
    });
    mockGetFieldsValue.mockReturnValue({ history_max_length: 140 });
    act(() => a.result.current.scheduleSave());
    a.unmount();
    const back = renderConfigHook();
    await act(async () => {
      first.release();
    });
    expect(back.result.current.loading).toBe(true);
    expect(stored.history_max_length).toBe(120);
    await act(async () => {
      second.release();
    });
    await waitFor(() => expect(back.result.current.loading).toBe(false));
    expect(
      apiMocks.updateAgentRunningConfig.mock.calls.map(([v, id]) => [
        id,
        v.history_max_length,
      ]),
    ).toEqual([
      ["agent-1", 120],
      ["agent-1", 140],
    ]);
    expect(mockSetFieldsValue.mock.lastCall?.[0].history_max_length).toBe(140);
  });

  it("drops a superseded timezone before dispatch and ignores the stale GET", async () => {
    const first = gate();
    const read = gate();
    let zone = "UTC";
    apiMocks.getUserTimezone.mockImplementation(async () => ({
      timezone: zone,
    }));
    apiMocks.updateUserTimezone.mockImplementation(async (value: string) => {
      await first.pending;
      zone = value;
      return { timezone: zone };
    });
    const a = await openAgent("agent-1");
    act(() => {
      a.result.current.handleTimezoneChange("Asia/Tokyo");
      void a.result.current.flushTimezone();
    });
    a.unmount();
    const b = await openAgent("agent-2");
    act(() => {
      b.result.current.handleTimezoneChange("Europe/London");
      void b.result.current.flushTimezone();
    });
    b.unmount();
    const c = await openAgent("agent-1");
    act(() => {
      c.result.current.handleTimezoneChange("Europe/Paris");
      void c.result.current.flushTimezone();
    });
    c.unmount();
    apiMocks.getUserTimezone.mockImplementationOnce(async () => {
      await read.pending;
      return { timezone: "UTC" };
    });
    const back = renderConfigHook();
    await act(async () => {
      first.release();
      await c.result.current.flushTimezone();
      read.release();
    });
    await waitFor(() => expect(back.result.current.loading).toBe(false));
    expect(apiMocks.updateUserTimezone.mock.calls).toEqual([
      ["Asia/Tokyo"],
      ["Europe/Paris"],
    ]);
    expect(zone).toBe("Europe/Paris");
    expect(back.result.current.timezone).toBe(zone);
  });

  it.each(["late write", "late read", "failed draft", "same field"])(
    "reopens only the owning agent with a reconciled baseline: %s",
    async (mode) => {
      const write = gate();
      const stale = gate();
      const store: Record<string, Config> = {
        "agent-1": makeConfig(),
        "agent-2": makeConfig({ history_max_length: 200 }),
      };
      const reads: number[] = [];
      apiMocks.getAgentRunningConfig.mockImplementation(async () => {
        const snapshot = store[agentState.selectedAgent];
        reads.push(snapshot.history_max_length);
        if (reads.length === 3 && mode === "late read") await stale.pending;
        return snapshot;
      });
      apiMocks.updateAgentRunningConfig.mockImplementation(
        async (config: Config, id: string) => {
          if (apiMocks.updateAgentRunningConfig.mock.calls.length === 1) {
            await write.pending;
            if (mode === "failed draft") throw Error("offline");
          }
          store[id] = config;
          return config;
        },
      );
      const a = await openAgent("agent-1");
      mockGetFieldsValue.mockReturnValue({ history_max_length: 120 });
      let first!: Promise<unknown>;
      await act(async () => {
        first = a.result.current.handleSave(true).catch(() => false);
      });
      a.unmount();
      const b = await openAgent("agent-2");
      expect(mockSetFieldsValue.mock.lastCall?.[0].history_max_length).toBe(
        200,
      );
      b.unmount();
      agentState.selectedAgent = "agent-1";
      const back = renderConfigHook();
      await act(async () => {
        await Promise.resolve();
      });
      const waiting = back.result.current.loading;
      await act(async () => {
        write.release();
        await first;
        stale.release();
      });
      await waitFor(() => expect(back.result.current.loading).toBe(false));
      expect(waiting).toBe(true);
      const fields = mockSetFieldsValue.mock.lastCall?.[0];
      expect(fields.history_max_length).toBe(120);
      expect(reads.slice(0, 3)).toEqual([100, 200, 100]);
      const history = mode === "same field" ? 140 : 120;
      if (mode === "failed draft") {
        expect(back.result.current.formState).toBe("failed");
        expect(store["agent-1"].history_max_length).toBe(100);
        mockGetFieldsValue.mockReturnValue(fields);
        await act(async () => {
          await Promise.all([
            back.result.current.flushSave(),
            back.result.current.flushSave(),
          ]);
        });
        expect(back.result.current.formState).toBe("saved");
      }
      mockGetFieldsValue.mockReturnValue({
        ...fields,
        history_max_length: history,
        llm_max_retries: 4,
      });
      await act(async () => {
        await back.result.current.handleSave(true);
      });
      expect(
        apiMocks.updateAgentRunningConfig.mock.calls.map(([v, id]) => [
          id,
          v.history_max_length,
          v.llm_max_retries,
        ]),
      ).toEqual([
        ["agent-1", 120, 3],
        ...(mode === "failed draft" ? [["agent-1", 120, 3]] : []),
        ["agent-1", history, 4],
      ]);
      expect(store["agent-2"]).toEqual(makeConfig({ history_max_length: 200 }));
      back.unmount();
      await openAgent("agent-1");
      expect(mockSetFieldsValue.mock.lastCall?.[0]).toMatchObject({
        history_max_length: history,
        llm_max_retries: 4,
      });
    },
  );

  it("ignores a previous agent's confirmation and late save", async () => {
    const loaded = vi.fn();
    const { result } = renderConfigHook(loaded);
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => result.current.handleLanguageChange("zh"));
    const confirm = modalConfirmMock.mock.calls[0][0];
    expect(apiMocks.updateAgentLanguage).not.toHaveBeenCalled();
    let complete!: (value: Config) => void;
    apiMocks.updateAgentRunningConfig.mockReturnValue(
      new Promise((resolve) => {
        complete = resolve;
      }),
    );
    loaded.mockClear();
    await act(async () => {
      const saving = result.current.handleSave(true);
      await Promise.resolve();
      agentState.selectedAgent = "agent-2";
      await confirm.onOk();
      complete(makeConfig());
      await saving;
    });
    expect(apiMocks.updateAgentLanguage).not.toHaveBeenCalled();
    expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledWith(
      expect.anything(),
      "agent-1",
    );
    expect(loaded).not.toHaveBeenCalled();
  });

  it("keeps the timezone draft after a failure and retries the same value", async () => {
    const { result } = renderConfigHook();
    await waitFor(() => expect(result.current.loading).toBe(false));
    apiMocks.updateUserTimezone
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ timezone: "Asia/Tokyo" });
    act(() => result.current.handleTimezoneChange("Asia/Tokyo"));
    expect(result.current.timezoneState).toBe("draft");
    await act(async () => {
      expect(await result.current.flushTimezone()).toBe(false);
    });
    expect(result.current.timezoneState).toBe("failed");
    expect(result.current.timezone).toBe("Asia/Tokyo");
    await act(async () => {
      expect(await result.current.flushTimezone()).toBe(true);
    });
    expect(result.current.timezoneState).toBe("saved");
    expect(apiMocks.updateUserTimezone.mock.calls).toEqual([
      ["Asia/Tokyo"],
      ["Asia/Tokyo"],
    ]);
  });

  it("initial loading=true, then loading=false after fetchConfig", async () => {
    let result: ReturnType<typeof renderConfigHook>;
    act(() => {
      result = renderConfigHook();
    });
    expect(result!.result.current.loading).toBe(true);

    await waitFor(() => {
      expect(result!.result.current.loading).toBe(false);
    });
  });

  it("fetchConfig sets language from api.getAgentLanguage", async () => {
    apiMocks.getAgentLanguage.mockResolvedValue({ language: "fr" });
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.language).toBe("fr");
    });
  });

  it("fetchConfig sets timezone; falls back to UTC when response is empty", async () => {
    apiMocks.getUserTimezone.mockResolvedValue({ timezone: "" });
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.timezone).toBe("UTC");
    });
  });

  it("fetchConfig defaults approval_level to AUTO when missing", async () => {
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      makeConfig({ approval_level: undefined }),
    );
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.approvalLevel).toBe("AUTO");
    });
  });

  it("fetchConfig uppercases an existing lowercased approval_level", async () => {
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      makeConfig({ approval_level: "strict" }),
    );
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.approvalLevel).toBe("STRICT");
    });
  });

  it("fetchConfig sets error on failure", async () => {
    apiMocks.getAgentRunningConfig.mockRejectedValue(new Error("boom"));
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.error).toBe("agentConfig.loadFailed");
    });
    expect(result.current.loading).toBe(false);
  });

  it("ignores a stale config response after switching away and back", async () => {
    let resolveDisabledAgent!: (config: Config) => void;
    const disabledAgentConfig = new Promise<Config>((resolve) => {
      resolveDisabledAgent = resolve;
    });
    const currentAgentConfig = makeConfig({ history_max_length: 300 });

    const view = renderConfigHook();
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    mockSetFieldsValue.mockClear();

    apiMocks.getAgentRunningConfig
      .mockImplementationOnce(() => disabledAgentConfig)
      .mockResolvedValueOnce(currentAgentConfig);

    agentState.selectedAgent = "agent-2";
    view.rerender();
    await waitFor(() =>
      expect(apiMocks.getAgentRunningConfig).toHaveBeenCalledTimes(2),
    );

    agentState.selectedAgent = "agent-1";
    view.rerender();
    await waitFor(() =>
      expect(apiMocks.getAgentRunningConfig).toHaveBeenCalledTimes(3),
    );
    await waitFor(() =>
      expect(mockSetFieldsValue).toHaveBeenCalledWith(
        expect.objectContaining({ history_max_length: 300 }),
      ),
    );

    await act(async () => {
      resolveDisabledAgent(makeConfig({ history_max_length: 200 }));
      await disabledAgentConfig;
    });

    expect(mockSetFieldsValue).not.toHaveBeenCalledWith(
      expect.objectContaining({ history_max_length: 200 }),
    );
    expect(view.result.current.loading).toBe(false);
  });

  it("falls back context_manager_backend to 'light' when not in MAPPINGS", async () => {
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      makeConfig({ context_manager_backend: "unknown-backend" }),
    );
    renderConfigHook();
    await waitFor(() => {
      expect(mockSetFieldsValue).toHaveBeenCalled();
    });
    const callArg = mockSetFieldsValue.mock.calls[0][0] as {
      context_manager_backend: string;
    };
    expect(callArg.context_manager_backend).toBe("light");
  });

  it("preserves an unavailable plugin backend for diagnostics", async () => {
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      makeConfig({ memory_manager_backend: "nope" }),
    );
    renderConfigHook();
    await waitFor(() => {
      expect(mockSetFieldsValue).toHaveBeenCalled();
    });
    const callArg = mockSetFieldsValue.mock.calls[0][0] as {
      memory_manager_backend: string;
    };
    expect(callArg.memory_manager_backend).toBe("nope");
  });

  it("handleSave calls updateAgentRunningConfig and message.success on success", async () => {
    apiMocks.updateAgentRunningConfig.mockResolvedValue(makeConfig());
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleSave();
    });

    expect(apiMocks.updateAgentRunningConfig).toHaveBeenCalledTimes(1);
    expect(messageMock.success).toHaveBeenCalledWith("agentConfig.saveSuccess");
  });

  it("reports the server config after save", async () => {
    const onConfigLoaded = vi.fn();
    const savedConfig = makeConfig({
      reme_light_memory_config: {
        needs_reindex: true,
      } as Config["reme_light_memory_config"],
    });
    apiMocks.updateAgentRunningConfig.mockResolvedValue(savedConfig);
    const { result } = renderConfigHook(onConfigLoaded);
    await waitFor(() => expect(result.current.loading).toBe(false));
    onConfigLoaded.mockClear();

    await act(async () => {
      await result.current.handleSave();
    });

    expect(onConfigLoaded).toHaveBeenCalledWith(savedConfig);
  });

  it.each([
    [undefined, true, 0.8, 0.1],
    [{ enabled: false, compact_threshold_ratio: 0.65 }, false, 0.65, 0.1],
    [{ enabled: null, reserve_threshold_ratio: 0.17 }, true, 0.8, 0.17],
  ] as const)(
    "fills only missing compression fields for %j without saving",
    async (compact, enabled, trigger, reserve) => {
      const config = makeConfig();
      const light = {
        ...config.light_context_config,
        context_compact_config: compact,
      };
      apiMocks.getAgentRunningConfig.mockResolvedValue({
        ...config,
        light_context_config: light as Config["light_context_config"],
      });
      const { result } = renderHook(() => useAgentConfig());
      await waitFor(() => expect(result.current.loading).toBe(false));
      expect(mockSetFieldsValue).toHaveBeenCalledWith(
        expect.objectContaining({
          light_context_config: expect.objectContaining({
            context_compact_config: {
              enabled,
              compact_threshold_ratio: trigger,
              reserve_threshold_ratio: reserve,
            },
          }),
        }),
      );
      expect(light.context_compact_config).toBe(compact);
      expect(apiMocks.updateAgentRunningConfig).not.toHaveBeenCalled();
    },
  );

  it("updates settings search only after a successful config load or save", async () => {
    const updateSearch = vi.fn();
    const loadedConfig = makeConfig({ memory_manager_backend: "none" });
    const savedConfig = makeConfig({ memory_manager_backend: "remelight" });
    apiMocks.getAgentRunningConfig.mockResolvedValue(loadedConfig);
    apiMocks.updateAgentRunningConfig.mockResolvedValue(savedConfig);
    const { result } = renderHook(() => useAgentConfig(), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <SettingsRuntimeConfigContext.Provider value={updateSearch}>
          {children}
        </SettingsRuntimeConfigContext.Provider>
      ),
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(updateSearch).toHaveBeenCalledWith("agent-1", loadedConfig);

    updateSearch.mockClear();
    await act(async () => {
      await result.current.handleSave(true);
    });
    expect(updateSearch).toHaveBeenCalledExactlyOnceWith(
      "agent-1",
      savedConfig,
    );

    updateSearch.mockClear();
    apiMocks.updateAgentRunningConfig.mockRejectedValue(
      new Error("save failed"),
    );
    await act(async () => {
      await expect(result.current.handleSave(true)).rejects.toThrow(
        "save failed",
      );
    });
    expect(updateSearch).not.toHaveBeenCalled();
  });

  it("handleSave persists configToSave containing approval_level", async () => {
    apiMocks.updateAgentRunningConfig.mockResolvedValue(makeConfig());
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    act(() => {
      result.current.setApprovalLevel("STRICT");
    });

    await act(async () => {
      await result.current.handleSave();
    });

    const saved = apiMocks.updateAgentRunningConfig.mock.calls[0][0] as Config;
    expect(saved.approval_level).toBe("STRICT");
  });

  it("handleSave syncs legacy max_iters from loop.iteration.max_iterations", async () => {
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      makeConfig({ max_iters: 100 }),
    );
    const loaded = makeConfig({ max_iters: 100 });
    const formWithoutMaxIters: Partial<Config> = { ...loaded };
    delete formWithoutMaxIters.max_iters;
    mockGetFieldsValue.mockReturnValue({
      ...formWithoutMaxIters,
      loop: {
        ...loaded.loop,
        iteration: {
          enabled: true,
          max_iterations: 99,
        },
      },
    });
    apiMocks.updateAgentRunningConfig.mockResolvedValue(makeConfig());
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleSave();
    });

    const saved = apiMocks.updateAgentRunningConfig.mock.calls[0][0] as Config;
    expect(saved.loop.iteration?.max_iterations).toBe(99);
    expect(saved.max_iters).toBe(99);
  });

  it("handleSave includes unmounted custom loop template values", async () => {
    const customMode = {
      id: "quality",
      name: "Quality",
      description: "Review before stopping.",
      slash_command: "quality",
      enabled: true,
      gates: [
        {
          id: "rubric-1",
          type: "completion_rubric" as const,
          enabled: true,
          params: {
            prompt: "Every explicit requirement is complete.",
            completion_signal: "DONE",
          },
        },
      ],
    };
    mockValidateFields.mockResolvedValue({
      loop: { custom_modes: [{ name: "Quality" }] },
    });
    mockGetFieldsValue.mockReturnValue(
      makeConfig({
        loop: {
          doom_loop: {
            enabled: true,
            window_size: 3,
            similarity_threshold: 1,
            stages: [],
          },
          custom_modes: [customMode],
        },
      }),
    );
    apiMocks.updateAgentRunningConfig.mockResolvedValue(makeConfig());
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleSave();
    });

    expect(mockValidateFields).toHaveBeenCalledTimes(1);
    expect(mockGetFieldsValue).toHaveBeenCalledWith(true);
    const saved = apiMocks.updateAgentRunningConfig.mock.calls[0][0] as Config;
    expect(saved.loop.custom_modes).toEqual([customMode]);
  });

  it("handleSave calls message.error when update fails", async () => {
    apiMocks.updateAgentRunningConfig.mockRejectedValue(
      new Error("save failed"),
    );
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleSave();
    });

    expect(messageMock.error).toHaveBeenCalledWith("save failed");
  });

  it("timezone selection updates immediately and saves after inactivity", async () => {
    apiMocks.updateUserTimezone.mockResolvedValue({
      timezone: "Asia/Shanghai",
    });
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleTimezoneChange("Asia/Shanghai");
    });

    expect(result.current.timezone).toBe("Asia/Shanghai");
    expect(apiMocks.updateUserTimezone).not.toHaveBeenCalled();
    await waitFor(
      () => {
        expect(apiMocks.updateUserTimezone).toHaveBeenCalledWith(
          "Asia/Shanghai",
        );
      },
      { timeout: 2000 },
    );
  });

  it("coalesces rapid timezone picks and flushes the last choice on leaving", async () => {
    apiMocks.updateUserTimezone.mockResolvedValue({ timezone: "Asia/Tokyo" });
    const { result, unmount } = renderConfigHook();
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => {
      result.current.handleTimezoneChange("Asia/Shanghai");
    });
    act(() => {
      result.current.handleTimezoneChange("Asia/Tokyo");
    });
    expect(result.current.timezone).toBe("Asia/Tokyo");
    expect(apiMocks.updateUserTimezone).not.toHaveBeenCalled();
    unmount();
    await waitFor(() =>
      expect(apiMocks.updateUserTimezone).toHaveBeenCalledExactlyOnceWith(
        "Asia/Tokyo",
      ),
    );
  });

  it("handleTimezoneChange does nothing when value equals current timezone", async () => {
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.timezone).toBe("UTC");
    });

    await act(async () => {
      await result.current.handleTimezoneChange("UTC");
    });

    expect(apiMocks.updateUserTimezone).not.toHaveBeenCalled();
    expect(messageMock.success).not.toHaveBeenCalled();
  });

  it("handleLanguageChange opens Modal.confirm when value differs", async () => {
    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.language).toBe("en");
    });

    act(() => {
      result.current.handleLanguageChange("zh");
    });

    expect(modalConfirmMock).toHaveBeenCalledTimes(1);
    const options = modalConfirmMock.mock.calls[0][0] as { title: string };
    expect(options.title).toBe("agentConfig.languageConfirmTitle");
  });

  // -------------------------------------------------------------------------
  // #5137 — config lost when Collapse is not rendered
  // When a Collapse panel is collapsed (unrendered), form.getFieldsValue()
  // only returns currently registered fields. The deep-merge logic in
  // handleSave must preserve the original nested values from collapsed panels
  // so they are not lost on save.
  // -------------------------------------------------------------------------
  it("handleSave preserves collapsed (unrendered) nested config via deep merge (#5137)", async () => {
    const originalConfig = makeConfig({
      reme_light_memory_config: {
        needs_reindex: false,
        embedding_model: "text-embedding-v3",
        search_top_k: 5,
      } as unknown as Config["reme_light_memory_config"],
      light_context_config: {
        strategy: "scroll",
        context_compact_config: {
          enabled: true,
          compact_threshold_ratio: 0.8,
          reserve_threshold_ratio: 0.1,
        },
        scroll_config: {
          history_retention_days: 14,
        },
      } as unknown as Config["light_context_config"],
      memory_backend_configs: {
        adbpg: {
          auto_search_enabled: true,
          auto_save_enabled: true,
          search_top_k: 10,
        },
      },
    });

    apiMocks.getAgentRunningConfig.mockResolvedValue(originalConfig);
    apiMocks.updateAgentRunningConfig.mockResolvedValue(originalConfig);

    // Simulate: only light_context_config.strategy is rendered (other panels collapsed).
    // getFieldsValue(true) returns partial nested objects.
    mockGetFieldsValue.mockReturnValue({
      light_context_config: {
        strategy: "native",
        // context_compact_config and scroll_config are MISSING because their
        // Collapse panels are collapsed (unrendered).
      },
      reme_light_memory_config: {
        // Only needs_reindex is rendered; embedding_model and search_top_k are
        // inside a collapsed sub-panel.
        needs_reindex: true,
      },
      // The plugin config is entirely inside a collapsed panel.
    });

    const { result } = renderConfigHook();
    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });

    await act(async () => {
      await result.current.handleSave();
    });

    const saved = apiMocks.updateAgentRunningConfig.mock.calls[0][0] as Config;

    // The rendered field should be updated
    expect(saved.light_context_config!.strategy).toBe("native");

    // The collapsed (unrendered) nested fields must be preserved from original
    expect(saved.light_context_config!.context_compact_config.enabled).toBe(
      true,
    );
    expect(
      saved.light_context_config!.context_compact_config
        .compact_threshold_ratio,
    ).toBe(0.8);
    expect(
      saved.light_context_config!.scroll_config.history_retention_days,
    ).toBe(14);

    // reme_light_memory_config: rendered field updated, collapsed fields preserved
    expect(saved.reme_light_memory_config!.needs_reindex).toBe(true);
    expect(
      (
        saved.reme_light_memory_config as Config["reme_light_memory_config"] & {
          embedding_model: string;
        }
      ).embedding_model,
    ).toBe("text-embedding-v3");
    expect(
      (
        saved.reme_light_memory_config as Config["reme_light_memory_config"] & {
          search_top_k: number;
        }
      ).search_top_k,
    ).toBe(5);

    // Plugin config: entirely collapsed — original values fully preserved.
    expect(saved.memory_backend_configs?.adbpg.auto_search_enabled).toBe(true);
    expect(saved.memory_backend_configs?.adbpg.auto_save_enabled).toBe(true);
    expect(saved.memory_backend_configs?.adbpg.search_top_k).toBe(10);
  });
});
