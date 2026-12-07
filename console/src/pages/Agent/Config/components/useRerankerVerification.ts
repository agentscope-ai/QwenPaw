import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "@/api";
import type {
  RerankerHistoryRecord,
  RerankerTestResponse,
} from "@/api/modules/agent";
import type { RerankerConfig } from "@/api/types/agent";
import { useAgentStore } from "@/stores/agentStore";
import { useRerankerVerificationStore } from "@/stores/rerankerVerificationStore";
import { getRerankerConfigKey, isRerankerConfigured } from "./rerankerUtils";

const EMPTY_HISTORY: RerankerHistoryRecord[] = [];

export type RerankerProbeOutcome =
  | { status: "stale" }
  | { status: "success"; result: RerankerTestResponse }
  | { status: "failed"; message: string };

export function useRerankerVerification(
  config: RerankerConfig | undefined,
  configured: boolean,
) {
  const { selectedAgent } = useAgentStore();
  const agentId = selectedAgent || "default";
  const [testingReranker, setTestingReranker] = useState(false);

  // Synchronous in-memory identity. No WebCrypto: `crypto.subtle` is missing
  // on a plain-HTTP console served from a non-loopback origin, and history
  // lookup is done server-side from the saved agent config.
  const configKey = useMemo(
    () => getRerankerConfigKey(config),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [config?.base_url, config?.api_key, config?.model_name, config?.timeout],
  );

  const verifiedReranker = useRerankerVerificationStore(
    (state) => state.verificationByAgent[agentId] ?? null,
  );
  const history = useRerankerVerificationStore((state) => {
    if (!configured || !configKey) return EMPTY_HISTORY;
    return state.historyByAgent[agentId]?.[configKey]?.records ?? EMPTY_HISTORY;
  });
  const setVerification = useRerankerVerificationStore(
    (state) => state.setVerification,
  );
  const setStoredHistory = useRerankerVerificationStore(
    (state) => state.setHistory,
  );
  const clearStoredVerification = useRerankerVerificationStore(
    (state) => state.clearVerification,
  );
  const previousAgentIdRef = useRef(agentId);

  // Latest values & lifecycle tokens for stale-response checks (async
  // callbacks close over old renders and may resolve after unmount).
  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const historyLoadIdRef = useRef(0);
  const configKeyRef = useRef(configKey);
  const configuredRef = useRef(configured);
  const agentIdRef = useRef(agentId);

  useEffect(() => {
    configKeyRef.current = configKey;
  }, [configKey]);
  useEffect(() => {
    configuredRef.current = configured;
  }, [configured]);
  useEffect(() => {
    agentIdRef.current = agentId;
    historyLoadIdRef.current += 1;
  }, [agentId]);
  useEffect(() => {
    // Switching agent, changing service fields, or disabling reranking
    // immediately abandons any in-flight manual probe and unlocks the button
    // for the new service.
    requestIdRef.current += 1;
    setTestingReranker(false);
  }, [agentId, configKey, configured]);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      historyLoadIdRef.current += 1;
    };
  }, []);

  const isMounted = useCallback(() => mountedRef.current, []);

  const clearVerification = useCallback(
    () => clearStoredVerification(agentId),
    [agentId, clearStoredVerification],
  );

  /** Load history under the saved snapshot's key, never the editable form. */
  const loadHistory = useCallback(
    async (savedConfigKey: string) => {
      const loadId = ++historyLoadIdRef.current;
      if (!savedConfigKey) return;
      const requestedAgentId = agentIdRef.current;
      try {
        const res = await api.getRerankerHistory();
        if (
          !mountedRef.current ||
          loadId !== historyLoadIdRef.current ||
          agentIdRef.current !== requestedAgentId
        ) {
          return;
        }
        if (!res.fingerprint) return;
        setStoredHistory(
          requestedAgentId,
          savedConfigKey,
          res.history,
          res.fingerprint,
        );
      } catch {
        // History is best-effort; a failed fetch must not block the UI.
      }
    },
    [setStoredHistory],
  );

  /**
   * Run a manual probe and update verification/history state while guarding
   * against stale responses, agent/config switches, and component unmount.
   */
  const runManualProbe = useCallback(
    async (
      probeConfig: RerankerConfig,
      getLiveConfig?: () => RerankerConfig | undefined,
    ): Promise<RerankerProbeOutcome> => {
      setTestingReranker(true);
      const requestId = ++requestIdRef.current;
      const testedAgentId = agentIdRef.current;
      const testedConfigKey = getRerankerConfigKey(probeConfig);
      const isCurrent = () => {
        if (
          !mountedRef.current ||
          requestId !== requestIdRef.current ||
          agentIdRef.current !== testedAgentId ||
          configKeyRef.current !== testedConfigKey
        ) {
          return false;
        }
        if (getLiveConfig) {
          return isRerankerConfigured(getLiveConfig());
        }
        return configuredRef.current;
      };

      try {
        const result = await api.testReranker(probeConfig);
        if (!isCurrent()) return { status: "stale" };
        if (result.success) {
          setVerification(testedAgentId, {
            configKey: testedConfigKey,
            latency: result.latency_ms,
            precision: result.precision,
            correctCount: result.correct_count,
            total: result.total,
            verifiedAt: Date.now(),
          });
          // Only refresh history when the server returned a series; if history
          // persistence failed (`result.history === null`), keep any existing
          // displayed trend instead of overwriting it with an empty array.
          if (result.history !== null) {
            setStoredHistory(
              testedAgentId,
              testedConfigKey,
              result.history,
              result.fingerprint ?? "",
            );
          }
          return { status: "success", result };
        }
        // Clear only the verification badge; preserve the historical trend.
        clearStoredVerification(testedAgentId);
        return { status: "failed", message: result.message };
      } catch (error) {
        if (!isCurrent()) return { status: "stale" };
        clearStoredVerification(testedAgentId);
        return {
          status: "failed",
          message: error instanceof Error ? error.message : String(error),
        };
      } finally {
        if (mountedRef.current && requestId === requestIdRef.current) {
          setTestingReranker(false);
        }
      }
    },
    [clearStoredVerification, setStoredHistory, setVerification],
  );

  useEffect(() => {
    const agentChanged = previousAgentIdRef.current !== agentId;
    previousAgentIdRef.current = agentId;

    // The selected agent updates before the shared form is repopulated. On
    // that transition frame, `config` still belongs to the previous agent and
    // must not clear the newly selected agent's stored verification.
    if (!agentChanged && config !== undefined && !configured)
      clearVerification();
  }, [agentId, clearVerification, config, configured]);

  const testedRerankerIsCurrent =
    Boolean(configKey) && verifiedReranker?.configKey === configKey;

  return {
    agentId,
    testingReranker,
    testedReranker: verifiedReranker,
    testedRerankerIsCurrent,
    history,
    configKey,
    isMounted,
    loadHistory,
    runManualProbe,
    clearVerification,
  };
}
