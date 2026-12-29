import { act, renderHook, waitFor } from "@testing-library/react";
import type { PropsWithChildren } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api } from "@/api";
import type { RerankerTestResponse } from "@/api/modules/agent";
import type { RerankerConfig } from "@/api/types/agent";
import { useAgentStore } from "@/stores/agentStore";
import { useRerankerVerificationStore } from "@/stores/rerankerVerificationStore";
import { MemoryMaintenanceContext } from "../memoryMaintenanceContext";
import { getRerankerConfigKey, isRerankerConfigured } from "./rerankerUtils";
import { useRerankerVerification } from "./useRerankerVerification";

const enabledConfig: RerankerConfig = {
  enabled: true,
  api_key: `probe-${crypto.randomUUID().replace(/-/g, "")}`,
  base_url: "https://api.siliconflow.cn/v1",
  model_name: "BAAI/bge-reranker-v2-m3",
  candidate_multiplier: 3,
  timeout: 10,
  auto_verify_interval_hours: 0,
};
const disabledConfig = { ...enabledConfig, enabled: false };
const fingerprint = `sha256:${"a".repeat(64)}`;
const historyRecord = {
  ts: 1_700_000_000_000,
  latency_ms: 120,
  precision: 0.8,
  correct_count: 4,
  total: 5,
};
const probeResponse: RerankerTestResponse = {
  success: true,
  latency_ms: 320,
  message: "ok",
  total: 5,
  correct_count: 5,
  precision: 1,
  cases: null,
  fingerprint,
  history: [historyRecord],
};

function renderVerificationHook(config = enabledConfig) {
  return renderHook(
    ({ currentConfig }) =>
      useRerankerVerification(
        currentConfig,
        isRerankerConfigured(currentConfig),
      ),
    { initialProps: { currentConfig: config } },
  );
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function mockHistory(history = [historyRecord]) {
  return vi.spyOn(api, "getRerankerHistory").mockResolvedValue({
    fingerprint,
    history,
    saved_config: {
      base_url: enabledConfig.base_url,
      model_name: enabledConfig.model_name,
      timeout: enabledConfig.timeout,
    },
  });
}

async function probe(
  result: ReturnType<typeof renderVerificationHook>["result"],
) {
  await act(async () => {
    await result.current.runManualProbe(enabledConfig);
  });
}

async function loadHistory(
  result: ReturnType<typeof renderVerificationHook>["result"],
) {
  await act(async () => {
    await result.current.loadHistory(
      getRerankerConfigKey(enabledConfig),
      enabledConfig,
    );
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  useAgentStore.setState({ selectedAgent: "default" });
  useRerankerVerificationStore.setState({
    verificationByAgent: {},
    historyByAgent: {},
  });
});

describe("useRerankerVerification", () => {
  it("stores a completed manual verdict and history for the agent", async () => {
    vi.spyOn(api, "testReranker").mockResolvedValue(probeResponse);
    const { result } = renderVerificationHook();
    await probe(result);
    expect(api.testReranker).toHaveBeenCalledWith(enabledConfig);
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toMatchObject({
      latency: 320,
      precision: 1,
      correctCount: 5,
      total: 5,
      configKey: getRerankerConfigKey(enabledConfig),
    });
    expect(result.current.testedRerankerIsCurrent).toBe(true);
    expect(result.current.history).toEqual([historyRecord]);
    expect(result.current.testingReranker).toBe(false);
  });

  it("preserves the selected agent verification during a mixed config frame", async () => {
    vi.spyOn(api, "testReranker").mockResolvedValue(probeResponse);
    const { result, rerender } = renderVerificationHook();
    await probe(result);
    act(() => useAgentStore.setState({ selectedAgent: "other-agent" }));
    rerender({ currentConfig: disabledConfig });
    act(() => useAgentStore.setState({ selectedAgent: "default" }));
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toBeDefined();
    rerender({ currentConfig: enabledConfig });
    expect(result.current.testedRerankerIsCurrent).toBe(true);
  });

  it("clears verification when the same agent becomes disabled", async () => {
    vi.spyOn(api, "testReranker").mockResolvedValue(probeResponse);
    const { result, rerender } = renderVerificationHook();
    await probe(result);
    rerender({ currentConfig: disabledConfig });
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toBeUndefined();
  });

  it("invalidates the verdict when service config changes", async () => {
    vi.spyOn(api, "testReranker").mockResolvedValue(probeResponse);
    const { result, rerender } = renderVerificationHook();
    await probe(result);
    rerender({
      currentConfig: { ...enabledConfig, model_name: "other-model" },
    });
    await waitFor(() =>
      expect(result.current.testedRerankerIsCurrent).toBe(false),
    );
  });

  it.each([{ history: [] }, { history: [historyRecord] }])(
    "history-only loading does not manufacture a verdict (%j)",
    async ({ history }) => {
      mockHistory(history);
      const { result } = renderVerificationHook();
      await loadHistory(result);
      expect(
        useRerankerVerificationStore.getState().verificationByAgent.default,
      ).toBeUndefined();
      expect(result.current.history).toEqual(history);
    },
  );

  it("does not request history without a saved config snapshot", async () => {
    const request = mockHistory();
    const { result } = renderVerificationHook();
    await act(async () => {
      await result.current.loadHistory("");
    });
    expect(request).not.toHaveBeenCalled();
  });

  it("preserves displayed history when the backend reports a read error", async () => {
    vi.spyOn(api, "getRerankerHistory").mockResolvedValue({
      fingerprint,
      history: [],
      saved_config: {
        base_url: enabledConfig.base_url,
        model_name: enabledConfig.model_name,
        timeout: enabledConfig.timeout,
      },
      history_error: "Reranker history contains invalid UTF-8",
    });
    useRerankerVerificationStore
      .getState()
      .setHistory(
        "default",
        getRerankerConfigKey(enabledConfig),
        [historyRecord],
        fingerprint,
      );

    const { result } = renderVerificationHook();
    await loadHistory(result);

    expect(result.current.history).toEqual([historyRecord]);
    expect(result.current.historyError).toBe(
      "Reranker history contains invalid UTF-8",
    );
  });

  it("refreshes saved config when only its API-key revision changed", async () => {
    const nextFingerprint = `sha256:${"c".repeat(64)}`;
    const refreshConfig = vi.fn(async () => {});
    vi.spyOn(api, "getRerankerHistory").mockResolvedValue({
      fingerprint: nextFingerprint,
      history: [historyRecord],
      saved_config: {
        base_url: enabledConfig.base_url,
        model_name: enabledConfig.model_name,
        timeout: enabledConfig.timeout,
      },
    });
    const wrapper = ({ children }: PropsWithChildren) => (
      <MemoryMaintenanceContext.Provider
        value={{
          needsReindex: false,
          setNeedsReindex: vi.fn(),
          reindexing: false,
          setReindexing: vi.fn(),
          openMemorySettings: vi.fn(),
          runtimeStatus: { type: "unknown" },
          diagnosticsStatus: { type: "unknown" },
          checkMemoryStatus: async () => {},
          rerankerExpanded: false,
          setRerankerExpanded: vi.fn(),
          configLoadRevision: 0,
          refreshConfig,
        }}
      >
        {children}
      </MemoryMaintenanceContext.Provider>
    );
    const { result } = renderHook(
      () =>
        useRerankerVerification(
          enabledConfig,
          isRerankerConfigured(enabledConfig),
        ),
      { wrapper },
    );

    await act(async () => {
      await result.current.loadHistory(
        getRerankerConfigKey(enabledConfig),
        enabledConfig,
        fingerprint,
      );
    });

    expect(refreshConfig).toHaveBeenCalledOnce();
    expect(result.current.history).toEqual([]);
  });

  it("associates an unknown fingerprint with saved A rather than unsaved B", async () => {
    mockHistory();
    const { result, rerender } = renderVerificationHook({
      ...enabledConfig,
      model_name: "unsaved-b",
    });
    await loadHistory(result);
    expect(result.current.history).toEqual([]);
    rerender({ currentConfig: enabledConfig });
    expect(result.current.history).toEqual([historyRecord]);
    expect(result.current.testedRerankerIsCurrent).toBe(false);
  });

  it.each(["config", "agent", "unmount"])(
    "drops a pending manual response after %s changes",
    async (change) => {
      const response = deferred<RerankerTestResponse>();
      vi.spyOn(api, "testReranker").mockReturnValue(response.promise);
      const { result, rerender, unmount } = renderVerificationHook();
      let pending!: ReturnType<typeof result.current.runManualProbe>;
      await act(async () => {
        pending = result.current.runManualProbe(enabledConfig);
      });
      expect(result.current.testingReranker).toBe(true);
      if (change === "config")
        rerender({
          currentConfig: { ...enabledConfig, model_name: "changed" },
        });
      if (change === "agent")
        act(() => useAgentStore.setState({ selectedAgent: "other-agent" }));
      if (change === "unmount") unmount();
      response.resolve(probeResponse);
      await act(async () => {
        expect(await pending).toEqual({ status: "stale" });
      });
      expect(
        useRerankerVerificationStore.getState().verificationByAgent.default,
      ).toBeUndefined();
      expect(
        useRerankerVerificationStore.getState().historyByAgent.default,
      ).toBeUndefined();
    },
  );

  it("a late history read cannot erase a manual verdict or newer series", async () => {
    const older = { ...historyRecord, ts: 1000, precision: 0.2 };
    const newer = { ...historyRecord, ts: 2000, precision: 1 };
    const response = deferred<{
      fingerprint: string;
      history: (typeof older)[];
    }>();
    vi.spyOn(api, "getRerankerHistory").mockReturnValue(response.promise);
    vi.spyOn(api, "testReranker").mockResolvedValue({
      ...probeResponse,
      history: [older, newer],
    });
    const { result } = renderVerificationHook();
    let pending!: Promise<void>;
    await act(async () => {
      pending = result.current.loadHistory(
        getRerankerConfigKey(enabledConfig),
        enabledConfig,
      );
    });
    await probe(result);
    const manual =
      useRerankerVerificationStore.getState().verificationByAgent.default;
    response.resolve({ fingerprint, history: [older] });
    await act(async () => {
      await pending;
    });
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toEqual(manual);
    expect(result.current.history).toEqual([older, newer]);
  });

  it("drops a stale history read error after a newer load starts", async () => {
    const response = deferred<{
      fingerprint: string;
      history: (typeof historyRecord)[];
    }>();
    vi.spyOn(api, "getRerankerHistory").mockReturnValue(response.promise);
    const { result } = renderVerificationHook();

    let pending!: Promise<void>;
    await act(async () => {
      pending = result.current.loadHistory(
        getRerankerConfigKey(enabledConfig),
        enabledConfig,
      );
    });
    await act(async () => {
      await result.current.loadHistory("");
    });
    response.reject(new Error("old request failed"));
    await act(async () => {
      await pending;
    });

    expect(result.current.historyError).toBeNull();
  });

  it.each(["reload", "agent", "unmount"])(
    "discards stale history after %s",
    async (change) => {
      const response = deferred<{
        fingerprint: string;
        history: (typeof historyRecord)[];
      }>();
      vi.spyOn(api, "getRerankerHistory").mockReturnValue(response.promise);
      const { result, unmount } = renderVerificationHook();
      let pending!: Promise<void>;
      await act(async () => {
        pending = result.current.loadHistory(
          getRerankerConfigKey(enabledConfig),
          enabledConfig,
        );
      });
      if (change === "reload")
        await act(async () => {
          await result.current.loadHistory("");
        });
      if (change === "agent")
        act(() => useAgentStore.setState({ selectedAgent: "other-agent" }));
      if (change === "unmount") unmount();
      response.resolve({ fingerprint, history: [historyRecord] });
      await act(async () => {
        await pending;
      });
      expect(
        useRerankerVerificationStore.getState().historyByAgent.default,
      ).toBeUndefined();
    },
  );

  it("multiplier-only changes preserve the verdict", async () => {
    vi.spyOn(api, "testReranker").mockResolvedValue(probeResponse);
    const { result, rerender } = renderVerificationHook();
    await probe(result);
    const before =
      useRerankerVerificationStore.getState().verificationByAgent.default;
    rerender({ currentConfig: { ...enabledConfig, candidate_multiplier: 5 } });
    expect(result.current.testedRerankerIsCurrent).toBe(true);
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toEqual(before);
  });

  it("restores A history after switching from A to B and back", async () => {
    mockHistory();
    const { result, rerender } = renderVerificationHook();
    await loadHistory(result);
    rerender({ currentConfig: { ...enabledConfig, model_name: "model-b" } });
    expect(result.current.history).toEqual([]);
    rerender({ currentConfig: enabledConfig });
    expect(result.current.history).toEqual([historyRecord]);
  });

  it("preserves history but clears verification on a failed probe", async () => {
    const request = vi
      .spyOn(api, "testReranker")
      .mockResolvedValue(probeResponse);
    const { result } = renderVerificationHook();
    await probe(result);
    request.mockResolvedValue({
      ...probeResponse,
      success: false,
      message: "upstream 503",
      history: null,
    });
    await act(async () => {
      expect(await result.current.runManualProbe(enabledConfig)).toEqual({
        status: "failed",
        message: "upstream 503",
      });
    });
    expect(
      useRerankerVerificationStore.getState().verificationByAgent.default,
    ).toBeUndefined();
    expect(result.current.history).toEqual([historyRecord]);
  });

  it("preserves history when a successful probe reports history_error", async () => {
    mockHistory();
    vi.spyOn(api, "testReranker").mockResolvedValue({
      ...probeResponse,
      history: null,
      history_error: "disk full",
    });
    const { result } = renderVerificationHook();
    await loadHistory(result);
    await probe(result);
    expect(result.current.testedRerankerIsCurrent).toBe(true);
    expect(result.current.history).toEqual([historyRecord]);
  });
});
