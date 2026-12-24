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
}));

vi.mock("../../../stores/agentStore", () => {
  const useAgentStore = Object.assign(
    () => ({ selectedAgent: hoisted.agentState.selectedAgent }),
    { getState: () => hoisted.agentState, subscribe: () => () => {} },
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

  it("keeps an agent-tagged saved reranker snapshot until a successful save or reload", async () => {
    const reranker = {
      enabled: true,
      base_url: "https://example.com/v1",
      api_key: `probe-${crypto.randomUUID()}`,
      model_name: "saved-a",
      candidate_multiplier: 3,
      timeout: 10,
      auto_verify_interval_hours: 0,
    };
    const configWithReranker = (
      model_name: string,
      reranker_config_revision = `sha256:${model_name}`,
    ) =>
      makeConfig({
        reme_light_memory_config: {
          reranker_config: { ...reranker, model_name },
        } as Config["reme_light_memory_config"],
        reranker_config_revision,
      });
    apiMocks.getAgentRunningConfig.mockResolvedValue(
      configWithReranker("saved-a"),
    );
    const { result, rerender } = renderConfigHook();
    await waitFor(() =>
      expect(result.current.persistedRerankerConfig).toMatchObject({
        agentId: "agent-1",
        config: { model_name: "saved-a" },
        revision: "sha256:saved-a",
      }),
    );

    mockGetFieldsValue.mockReturnValue(configWithReranker("unsaved-b"));
    rerender();
    expect(result.current.persistedRerankerConfig?.config.model_name).toBe(
      "saved-a",
    );
    apiMocks.updateAgentRunningConfig.mockRejectedValueOnce(
      new Error("save failed"),
    );
    await act(async () => {
      await result.current.handleSave();
    });
    expect(result.current.persistedRerankerConfig?.config.model_name).toBe(
      "saved-a",
    );

    apiMocks.updateAgentRunningConfig.mockResolvedValue(
      configWithReranker("unsaved-b"),
    );
    await act(async () => {
      await result.current.handleSave();
    });
    expect(result.current.persistedRerankerConfig).toMatchObject({
      agentId: "agent-1",
      config: { model_name: "unsaved-b" },
      revision: "sha256:unsaved-b",
    });

    apiMocks.getAgentRunningConfig.mockResolvedValue(
      configWithReranker("saved-c"),
    );
    agentState.selectedAgent = "agent-2";
    rerender();
    await waitFor(() =>
      expect(result.current.persistedRerankerConfig).toMatchObject({
        agentId: "agent-2",
        config: { model_name: "saved-c" },
      }),
    );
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
      expect(result.current.error).toBe("boom");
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
