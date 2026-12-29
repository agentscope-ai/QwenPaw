import { useTranslation } from "react-i18next";
import { useCallback, useEffect, useRef, useState } from "react";
import { parseErrorDetail } from "../../utils/error";
import { portabilityImportApi } from "../../api/modules/import";
import type {
  HarnessPluginRequirement,
  ImportJobEvent,
  ImportJobSnapshot,
  ImportSelection,
  ImportSource,
  ImportSourceProbe,
} from "../../api/types/import";
import { useAgentStore } from "../../stores/agentStore";

const terminal = new Set([
  "completed",
  "completed_with_issues",
  "failed",
  "interrupted",
]);
const ACTIVE_JOBS = "qwenpaw.portability.activeImports";
const RECONNECT_INITIAL_MS = 750;
const RECONNECT_MAX_MS = 15_000;

function activeJobs(): Record<string, string> {
  try {
    const parse = (value: string | null) => {
      const parsed = JSON.parse(value ?? "null");
      return parsed && typeof parsed === "object" && !Array.isArray(parsed)
        ? Object.fromEntries(
            Object.entries(parsed).filter(
              ([agentId, jobId]) =>
                typeof agentId === "string" && typeof jobId === "string",
            ),
          )
        : {};
    };
    const get = (storage: Storage) => {
      try {
        return storage.getItem(ACTIVE_JOBS);
      } catch {
        return null;
      }
    };
    const saved = {
      ...parse(get(localStorage)),
      ...parse(get(sessionStorage)),
    } as Record<string, string>;
    return saved;
  } catch {
    return {};
  }
}

function saveActiveJob(agentId: string, jobId = "") {
  const jobs = activeJobs();
  if (jobId) jobs[agentId] = jobId;
  else delete jobs[agentId];
  try {
    localStorage.setItem(ACTIVE_JOBS, JSON.stringify(jobs));
    sessionStorage.removeItem(ACTIVE_JOBS);
  } catch {
    try {
      sessionStorage.setItem(ACTIVE_JOBS, JSON.stringify(jobs));
    } catch {
      /* Storage is only a navigation recovery hint. */
    }
  }
}

const message = (reason: unknown) =>
  reason instanceof Error ? reason.message : String(reason);

export function useImportJob() {
  const { t } = useTranslation();
  const { selectedAgent } = useAgentStore();
  const [detection, setDetection] = useState<{
    agentId: string;
    sources: ImportSourceProbe[];
    error: string;
  } | null>(null);
  const [job, setJob] = useState<ImportJobSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorState, setErrorState] = useState<{
    agentId: string;
    message: string;
    requirement?: HarnessPluginRequirement;
  } | null>(null);
  const [streamError, setStreamError] = useState("");
  const failure = useCallback(
    (agentId: string, reason: unknown) => {
      const detail: unknown = parseErrorDetail(reason);
      const requirement =
        detail &&
        typeof detail === "object" &&
        "code" in detail &&
        detail.code === "harness_plugin_required"
          ? (detail as HarnessPluginRequirement)
          : undefined;
      const errorMessage = requirement
        ? t("portabilityImport.harnessRequired", {
            plugin: requirement.plugin_id,
            state: t(`portabilityImport.pluginStates.${requirement.state}`),
          })
        : typeof detail === "string" && detail.trim()
        ? detail
        : message(reason);
      setErrorState({ agentId, message: errorMessage, requirement });
      return errorMessage;
    },
    [t],
  );
  const selectedRef = useRef(selectedAgent);
  const mounted = useRef(true);
  const latest = useRef<ImportJobSnapshot | null>(null);
  const detectGeneration = useRef(0);
  const view = useRef({ agentId: selectedAgent, jobId: "" });
  const controller = useRef<AbortController | null>(null);
  selectedRef.current = selectedAgent;

  const isCurrent = useCallback(
    (agentId: string, jobId: string) =>
      mounted.current &&
      selectedRef.current === agentId &&
      view.current.agentId === agentId &&
      view.current.jobId === jobId,
    [],
  );

  const accept = useCallback(
    (agentId: string, jobId: string, event: ImportJobEvent) => {
      if (
        !isCurrent(agentId, jobId) ||
        event.snapshot.job_id !== jobId ||
        event.seq <= (latest.current?.seq ?? -1)
      ) {
        return;
      }
      latest.current = event.snapshot;
      setJob(event.snapshot);
    },
    [isCurrent],
  );

  const watch = useCallback(
    async (agentId: string, jobId: string, signal: AbortSignal) => {
      let delay = RECONNECT_INITIAL_MS;
      while (
        !signal.aborted &&
        isCurrent(agentId, jobId) &&
        !terminal.has(latest.current?.state ?? "")
      ) {
        try {
          await portabilityImportApi.streamEvents(
            agentId,
            jobId,
            latest.current?.seq ?? 0,
            (event) => accept(agentId, jobId, event),
            signal,
            () => {
              delay = RECONNECT_INITIAL_MS;
              if (isCurrent(agentId, jobId)) setStreamError("");
            },
          );
          if (signal.aborted || !isCurrent(agentId, jobId)) return;
          if (terminal.has(latest.current?.state ?? "")) return;
          const snapshot = await portabilityImportApi.snapshot(agentId, jobId);
          accept(agentId, jobId, { seq: snapshot.seq, snapshot });
        } catch (reason) {
          if (signal.aborted || !isCurrent(agentId, jobId)) return;
          setStreamError(message(reason));
        }
        await new Promise((resolve) => setTimeout(resolve, delay));
        delay = Math.min(delay * 2, RECONNECT_MAX_MS);
      }
    },
    [accept, isCurrent],
  );

  const show = useCallback(
    (snapshot: ImportJobSnapshot) => {
      controller.current?.abort();
      const abort = new AbortController();
      controller.current = abort;
      view.current = { agentId: snapshot.agent_id, jobId: snapshot.job_id };
      latest.current = snapshot;
      setStreamError("");
      setJob(snapshot);
      if (!terminal.has(snapshot.state)) {
        void watch(snapshot.agent_id, snapshot.job_id, abort.signal);
      }
    },
    [watch],
  );

  const detect = useCallback(async () => {
    const agentId = selectedAgent;
    const generation = ++detectGeneration.current;
    const idle = !view.current.jobId;
    const isLatestDetection = () =>
      mounted.current &&
      selectedRef.current === agentId &&
      detectGeneration.current === generation;
    if (idle) {
      setDetection(null);
      setLoading(true);
      setErrorState(null);
    }
    try {
      const result = await portabilityImportApi.sources(agentId);
      if (isLatestDetection()) {
        setDetection({ agentId, sources: result, error: "" });
      }
      return result;
    } catch (reason) {
      if (isLatestDetection() && idle && !view.current.jobId) {
        const errorMessage = failure(agentId, reason);
        setDetection({ agentId, sources: [], error: errorMessage });
      }
      throw reason;
    } finally {
      if (isLatestDetection() && idle && !view.current.jobId) {
        setLoading(false);
      }
    }
  }, [failure, selectedAgent]);

  const scan = useCallback(
    async (selected: ImportSource[]) => {
      const agentId = selectedAgent;
      setLoading(true);
      setErrorState(null);
      try {
        const created = await portabilityImportApi.create(agentId, selected);
        saveActiveJob(agentId, created.job_id);
        if (isCurrent(agentId, "")) {
          show(created);
        }
        return created;
      } catch (reason) {
        if (mounted.current && selectedRef.current === agentId) {
          failure(agentId, reason);
        }
        throw reason;
      } finally {
        if (mounted.current && selectedRef.current === agentId) {
          setLoading(false);
        }
      }
    },
    [failure, isCurrent, selectedAgent, show],
  );

  const start = useCallback(
    async (
      selections: Partial<Record<ImportSource, ImportSelection>>,
      allowPluginExecution = false,
    ) => {
      const snapshot = latest.current;
      if (!snapshot || !isCurrent(selectedAgent, snapshot.job_id)) {
        throw new Error("Import job has not been created");
      }
      setLoading(true);
      setErrorState(null);
      try {
        const started = await portabilityImportApi.start(
          selectedAgent,
          snapshot.job_id,
          selections,
          allowPluginExecution,
        );
        accept(selectedAgent, snapshot.job_id, {
          seq: started.seq,
          snapshot: started,
        });
        return started;
      } catch (reason) {
        if (isCurrent(selectedAgent, snapshot.job_id)) {
          failure(selectedAgent, reason);
        }
        throw reason;
      } finally {
        if (isCurrent(selectedAgent, snapshot.job_id)) setLoading(false);
      }
    },
    [failure, accept, isCurrent, selectedAgent],
  );

  const retry = useCallback(
    async (
      selections: Partial<Record<ImportSource, ImportSelection>>,
      allowPluginExecution = false,
    ) => {
      const snapshot = latest.current;
      if (!snapshot || !isCurrent(selectedAgent, snapshot.job_id)) {
        throw new Error("Import job has not been created");
      }
      setLoading(true);
      setErrorState(null);
      try {
        const retried = await portabilityImportApi.retry(
          selectedAgent,
          snapshot.job_id,
          selections,
          allowPluginExecution,
        );
        saveActiveJob(selectedAgent, retried.job_id);
        if (isCurrent(selectedAgent, snapshot.job_id)) show(retried);
        return retried;
      } catch (reason) {
        if (isCurrent(selectedAgent, snapshot.job_id)) {
          failure(selectedAgent, reason);
        }
        throw reason;
      } finally {
        if (mounted.current && selectedRef.current === selectedAgent) {
          setLoading(false);
        }
      }
    },
    [failure, isCurrent, selectedAgent, show],
  );

  const cancel = useCallback(async () => {
    const snapshot = latest.current;
    if (!snapshot || !isCurrent(selectedAgent, snapshot.job_id)) {
      throw new Error("Import job has not been created");
    }
    setLoading(true);
    setErrorState(null);
    try {
      const interrupted = await portabilityImportApi.cancel(
        selectedAgent,
        snapshot.job_id,
      );
      accept(selectedAgent, snapshot.job_id, {
        seq: interrupted.seq,
        snapshot: interrupted,
      });
      return interrupted;
    } catch (reason) {
      if (isCurrent(selectedAgent, snapshot.job_id)) {
        failure(selectedAgent, reason);
      }
      throw reason;
    } finally {
      if (isCurrent(selectedAgent, snapshot.job_id)) setLoading(false);
    }
  }, [failure, accept, isCurrent, selectedAgent]);

  const reset = useCallback(() => {
    const agentId = selectedAgent;
    controller.current?.abort();
    controller.current = null;
    view.current = { agentId, jobId: "" };
    latest.current = null;
    saveActiveJob(agentId);
    setJob(null);
    setErrorState(null);
    setStreamError("");
  }, [selectedAgent]);

  useEffect(() => {
    controller.current?.abort();
    controller.current = null;
    latest.current = null;
    setJob(null);
    setErrorState(null);
    setStreamError("");
    const jobId = activeJobs()[selectedAgent] ?? "";
    view.current = { agentId: selectedAgent, jobId };
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    const restore = jobId
      ? portabilityImportApi
          .snapshot(selectedAgent, jobId)
          .catch(async (reason) => {
            const current = await portabilityImportApi.current(selectedAgent);
            if (current) return current;
            throw reason;
          })
      : portabilityImportApi.current(selectedAgent);
    void restore
      .then((snapshot) => {
        if (
          !snapshot ||
          abort.signal.aborted ||
          selectedRef.current !== selectedAgent
        )
          return;
        const restoredId = snapshot.job_id;
        view.current = { agentId: selectedAgent, jobId: restoredId };
        latest.current = snapshot;
        setJob(snapshot);
        saveActiveJob(selectedAgent, restoredId);
        if (!terminal.has(snapshot.state)) {
          void watch(selectedAgent, restoredId, abort.signal);
        }
      })
      .catch((reason) => {
        if (abort.signal.aborted || selectedRef.current !== selectedAgent)
          return;
        view.current = { agentId: selectedAgent, jobId: "" };
        latest.current = null;
        saveActiveJob(selectedAgent);
        failure(selectedAgent, reason);
        setLoading(false);
      })
      .finally(() => {
        if (selectedRef.current === selectedAgent && !abort.signal.aborted) {
          setLoading(false);
        }
      });
    return () => {
      controller.current?.abort();
      controller.current = null;
    };
  }, [failure, isCurrent, selectedAgent, watch]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      controller.current?.abort();
    };
  }, []);

  const currentDetection =
    detection?.agentId === selectedAgent ? detection : null;
  const currentSources = currentDetection?.sources ?? [];
  const detectError = currentDetection?.error ?? "";
  const detectingCurrentAgent = !job && currentDetection === null;
  const currentError =
    errorState?.agentId === selectedAgent ? errorState : null;
  const currentStreamError = job?.agent_id === selectedAgent ? streamError : "";

  return {
    sources: currentSources,
    job,
    selectedAgent,
    loading: loading || detectingCurrentAgent,
    error: currentError?.message || currentStreamError,
    requirement: currentError?.requirement ?? null,
    detectError,
    detect,
    scan,
    start,
    retry,
    cancel,
    reset,
  };
}
