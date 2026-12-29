import { getApiToken } from "../../../api/config";
import { runScope, readAttempt, writeAttempt, withRunLock } from "./runGuard";
import { create } from "zustand";
import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  useEffect,
} from "react";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import {
  getCronLocalProjectDir,
  requiresCronLocalProjectMapping,
  requiresCronImportReview,
  type CronJobSpecOutput,
} from "../../../api/types";
import { useAgentStore } from "../../../stores/agentStore";
import { parseErrorDetail } from "../../../utils/error";

type CronJob = CronJobSpecOutput;

function hasOwn(value: object, key: PropertyKey): boolean {
  return Object.prototype.hasOwnProperty.call(value, key);
}

/**
 * Ant Form only submits registered fields. A regular shallow replacement would
 * therefore erase the imported-job gate and provenance fields. Pending jobs
 * use a protected merge: migration metadata is immutable, while project_dir is
 * the one request-context field the review UI is allowed to override.
 */
function mergeReviewPendingJob(original: CronJob, values: CronJob): CronJob {
  const originalContext = original.request?.request_context ?? {};
  const editedContext = values.request?.request_context ?? {};
  const requestContext: Record<string, unknown> = { ...originalContext };

  if (hasOwn(editedContext, "project_dir")) {
    requestContext.project_dir =
      typeof editedContext.project_dir === "string"
        ? editedContext.project_dir.trim()
        : editedContext.project_dir;
  }

  const request =
    original.request || values.request
      ? {
          ...original.request,
          ...values.request,
          input: values.request?.input ?? original.request?.input,
          request_context: requestContext,
        }
      : undefined;

  return {
    ...original,
    ...values,
    id: original.id,
    enabled: false,
    meta: original.meta,
    dispatch: {
      ...original.dispatch,
      ...values.dispatch,
      meta: original.dispatch.meta,
    },
    request,
  };
}

// Run requests can outlive both the page and the selected agent. Keep only
// unsettled submissions and unverified outcomes, never job payloads.
const emptyRuns = {
  running: new Set<string>(),
  uncertain: new Map<string, number>(),
};
const useRuns = create(() => new Map<string, typeof emptyRuns>());
function changeRuns(agent: string, change: (runs: typeof emptyRuns) => void) {
  useRuns.setState((all) => {
    const current = all.get(agent) ?? emptyRuns;
    const runs = {
      running: new Set(current.running),
      uncertain: new Map(current.uncertain),
    };
    change(runs);
    const next = new Map(all);
    if (runs.running.size || runs.uncertain.size) next.set(agent, runs);
    else next.delete(agent);
    return next;
  }, true);
}

export function useCronJobs() {
  const { selectedAgent } = useAgentStore();
  const [jobs, setJobs] = useState<CronJob[]>([]);
  const [loading, setLoading] = useState(false);
  const locks = useRef(new Map<string, string>());
  const revisions = useRef(new Map<string, number>());
  const [localPending, setPending] = useState(new Map<string, string>());
  const owner = selectedAgent || "default";
  const [attempt, setAttempt] = useState(0);
  const [identity, setIdentity] = useState<{
    owner: string;
    attempt: number;
    scope: string | null;
  }>();
  const scope =
    identity?.owner === owner && identity.attempt === attempt
      ? identity.scope
      : undefined;
  useEffect(() => {
    let active = true;
    runScope(owner).then(
      (key) => {
        if (active) setIdentity({ owner, attempt, scope: key });
      },
      () => {
        if (active) setIdentity({ owner, attempt, scope: null });
      },
    );
    return () => {
      active = false;
    };
  }, [owner, attempt]);
  const agent = scope ?? owner;
  // A confirmation is valid only for the mounted identity that issued it.
  const lifetime = useRef(0);
  useLayoutEffect(
    () => () => {
      lifetime.current++;
    },
    [agent],
  );
  useEffect(() => {
    if (!scope) return;
    const restore = (id: string, cleared = false) => {
      const time = readAttempt(scope + id);
      if (!time && !cleared) return;
      changeRuns(agent, (runs) => {
        if (time) runs.uncertain.set(id, time);
        else runs.uncertain.delete(id);
      });
    };
    for (const job of jobs) restore(job.id);
    const sync = (event: StorageEvent) => {
      if (event.key?.startsWith(scope))
        restore(event.key.slice(scope.length), event.newValue === null);
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [agent, scope, jobs]);
  const { running, uncertain } = useRuns((all) => all.get(agent) ?? emptyRuns);
  const pending = new Map(localPending);
  for (const id of running) pending.set(id, "run");
  const mark = (id: string) =>
    revisions.current.set(id, (revisions.current.get(id) ?? 0) + 1);
  async function exclusive(
    id: string,
    action: string,
    work: () => Promise<boolean>,
  ) {
    const active = locks.current;
    if (active.has(id) || useRuns.getState().get(agent)?.running.has(id))
      return false;
    active.set(id, action);
    mark(id);
    setPending(new Map(active));
    try {
      return await work();
    } finally {
      active.delete(id);
      mark(id);
      setPending(new Map(active));
    }
  }
  const { message } = useAppMessage();
  const { t } = useTranslation();

  const getDisplayErrorMessage = (error: unknown, fallback: string): string => {
    const normalizeMessage = (raw: string): string => {
      const cleaned = raw.replace(/^Value error,\s*/i, "").trim();
      if (cleaned.includes("schedule.type is cron but cron is empty")) {
        return t("cronJobs.validation.cronRequired");
      }
      if (cleaned.includes("schedule.type is once but run_at is missing")) {
        return t("cronJobs.validation.runAtRequired");
      }
      if (
        cleaned.includes("repeat_end_type is until but repeat_until is missing")
      ) {
        return t("cronJobs.validation.repeatUntilRequired");
      }
      if (
        cleaned.includes("repeat_end_type is count but repeat_count is missing")
      ) {
        return t("cronJobs.validation.repeatCountRequired");
      }
      if (cleaned.includes("repeat_until must be later than run_at")) {
        return t("cronJobs.validation.repeatUntilAfterRunAt");
      }
      if (cleaned.includes("task_type is text but text is empty")) {
        return t("cronJobs.validation.textRequired");
      }
      if (cleaned.includes("task_type is agent but request is missing")) {
        return t("cronJobs.validation.requestRequired");
      }
      if (cleaned.includes("cron must have 5 fields")) {
        return t("cronJobs.validation.invalidCronExpression");
      }
      return cleaned;
    };

    const detail = parseErrorDetail(error) as unknown;
    if (typeof detail === "string" && detail.trim()) {
      return normalizeMessage(detail);
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      if (typeof first === "string" && first.trim()) {
        return normalizeMessage(first);
      }
      if (first && typeof first === "object") {
        const firstObj = first as { msg?: unknown; message?: unknown };
        if (typeof firstObj.msg === "string" && firstObj.msg.trim()) {
          return normalizeMessage(firstObj.msg);
        }
        if (typeof firstObj.message === "string" && firstObj.message.trim()) {
          return normalizeMessage(firstObj.message);
        }
      }
    }
    if (detail && typeof detail === "object") {
      const detailObj = detail as {
        message?: unknown;
        detail?: unknown;
        msg?: unknown;
      };
      if (typeof detailObj.message === "string" && detailObj.message.trim()) {
        return normalizeMessage(detailObj.message);
      }
      if (typeof detailObj.msg === "string" && detailObj.msg.trim()) {
        return normalizeMessage(detailObj.msg);
      }
      if (typeof detailObj.detail === "string" && detailObj.detail.trim()) {
        return normalizeMessage(detailObj.detail);
      }
    }
    if (error instanceof Error && error.message) {
      const separatorIndex = error.message.indexOf(" - ");
      const messageText =
        separatorIndex >= 0
          ? error.message.slice(0, separatorIndex)
          : error.message;
      return normalizeMessage(messageText);
    }
    return fallback;
  };

  const [loadFailed, setLoadFailed] = useState(false);
  const listRequest = useRef(0);
  const fetchJobs = useCallback(async () => {
    const request = ++listRequest.current;
    const snapshot = new Map(revisions.current);
    setLoading(true);
    try {
      const data = await api.listCronJobs();
      if (request !== listRequest.current) return;
      if (Array.isArray(data)) {
        // A list read can straddle a write even when it is the latest read.
        const changed = new Set(
          [...revisions.current]
            .filter(
              ([id, v]) => snapshot.get(id) !== v || locks.current.has(id),
            )
            .map(([id]) => id),
        );
        setJobs((prev) => {
          if (!changed.size) return data;
          const fresh = data.filter((j) => !changed.has(j.id));
          prev.forEach((j, index) => {
            if (changed.has(j.id)) fresh.splice(index, 0, j);
          });
          return fresh;
        });
      }
      setLoadFailed(!Array.isArray(data));
      return Array.isArray(data);
    } catch {
      if (request === listRequest.current) setLoadFailed(true);
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    setJobs([]);
    setLoadFailed(false);
    void fetchJobs();
  }, [selectedAgent, fetchJobs]);

  const createJob = async (values: CronJob) => {
    try {
      const created = await api.createCronJob(values);
      mark(created.id);
      setJobs((prev) => [created as CronJob, ...prev]);
      message.success("Created successfully");
      return true;
    } catch (error) {
      console.error("Failed to create cron job", error);
      message.error(getDisplayErrorMessage(error, "Failed to save"));
      return false;
    }
  };

  const updateJob = async (
    jobId: string,
    values: CronJob,
    automatic = false,
  ) => {
    const original = jobs.find((j) => j.id === jobId);
    const updatePayload =
      original && requiresCronImportReview(original)
        ? mergeReviewPendingJob(original, values)
        : values;
    const optimisticUpdate = { ...original, ...updatePayload };
    setJobs((prev) => prev.map((j) => (j.id === jobId ? optimisticUpdate : j)));

    try {
      const updated = automatic
        ? await api.replaceCronJob(
            jobId,
            updatePayload,
            selectedAgent || "default",
          )
        : await api.replaceCronJob(jobId, updatePayload);
      setJobs((prev) =>
        prev.map((j) => (j.id === jobId ? (updated as CronJob) : j)),
      );
      if (!automatic) message.success("Updated successfully");
      return true;
    } catch (error) {
      console.error("Failed to update cron job", error);
      if (original) {
        setJobs((prev) => prev.map((j) => (j.id === jobId ? original : j)));
      }
      if (automatic) throw error;
      message.error(getDisplayErrorMessage(error, "Failed to save"));
      return false;
    }
  };

  const deleteJob = async (jobId: string) => {
    try {
      await api.deleteCronJob(jobId);
      if (scope) writeAttempt(scope + jobId);
      setJobs((prev) => prev.filter((j) => j.id !== jobId));
      changeRuns(agent, (runs) => runs.uncertain.delete(jobId));
      message.success(t("cronJobs.list.deleted"));
      return true;
    } catch (error) {
      console.error("Failed to delete cron job", error);

      message.error(t("cronJobs.list.deleteFailed"));
      return false;
    }
  };

  const toggleEnabled = async (job: CronJob) => {
    if (requiresCronImportReview(job)) {
      message.error(t("cronJobs.importReviewBlocked"));
      return false;
    }
    const updated = { ...job, enabled: !job.enabled };
    setJobs((prev) => prev.map((j) => (j.id === job.id ? updated : j)));

    try {
      const returned = await api.replaceCronJob(job.id, updated);
      setJobs((prev) =>
        prev.map((j) => (j.id === job.id ? (returned as CronJob) : j)),
      );
      message.success(
        t(returned.enabled ? "common.enabled" : "common.disabled"),
      );
      return true;
    } catch (error) {
      console.error("Failed to toggle cron job", error);
      setJobs((prev) => prev.map((j) => (j.id === job.id ? job : j)));
      message.error(t("cronJobs.list.rollback"));
      return false;
    }
  };

  const executeNow = async (jobId: string, verified = false) => {
    const job = jobs.find((candidate) => candidate.id === jobId);
    if (job && requiresCronImportReview(job)) {
      message.error(t("cronJobs.importReviewBlocked"));
      return false;
    }
    if (!scope) {
      message.error(
        t(scope === null ? "cronJobs.list.identityFailed" : "common.loading"),
      );
      return false;
    }
    const generation = lifetime.current;
    const token = getApiToken();
    const current = () =>
      generation === lifetime.current &&
      (useAgentStore.getState().selectedAgent || "default") === owner &&
      getApiToken() === token;
    const key = scope + jobId;
    const expected = verified ? uncertain.get(jobId) : undefined;
    const blocked = () => {
      if (!current()) return false;
      const saved = key ? readAttempt(key) : undefined;
      if (saved) changeRuns(agent, (runs) => runs.uncertain.set(jobId, saved));
      message.error(t("cronJobs.list.unknown"));
      return false;
    };
    const send = async () => {
      if (!current()) return false;
      const previous = useRuns.getState().get(agent)?.uncertain.get(jobId);
      const saved = key ? readAttempt(key) : undefined;
      if (
        previous !== expected ||
        (saved && saved !== expected) ||
        (verified && !expected)
      )
        return blocked();
      const time = Math.max(Date.now(), (expected ?? 0) + 1);
      const stored = !!key && writeAttempt(key, time);
      if (!stored) message.warning(t("cronJobs.list.localOnly"));
      const clear = () => {
        if (stored && readAttempt(key) === time) writeAttempt(key);
        changeRuns(agent, (runs) => runs.uncertain.delete(jobId));
      };
      changeRuns(agent, (runs) => runs.running.add(jobId));
      try {
        await api.triggerCronJob(jobId, owner);
        clear();
        if (current()) message.success(t("cronJobs.list.started"));
        return true;
      } catch (error) {
        const status = (error as { status?: number } | null)?.status;
        if (status === 404 || status === 409) {
          if (stored && readAttempt(key) === time) writeAttempt(key, previous);
          // A remount may have restored the in-flight marker into memory.
          changeRuns(agent, (runs) => {
            if (runs.uncertain.get(jobId) !== time) return;
            if (previous) runs.uncertain.set(jobId, previous);
            else runs.uncertain.delete(jobId);
          });
          if (current()) message.error(t("cronJobs.list.rejected"));
        } else {
          changeRuns(agent, (runs) => runs.uncertain.set(jobId, time));
          if (current()) message.error(t("cronJobs.list.unknown"));
        }
        return false;
      } finally {
        changeRuns(agent, (runs) => runs.running.delete(jobId));
      }
    };
    return withRunLock(key, send, blocked);
  };

  const promoteImportedJob = async (jobId: string) => {
    const job = jobs.find((candidate) => candidate.id === jobId);
    if (!job || !requiresCronImportReview(job)) {
      return false;
    }
    if (requiresCronLocalProjectMapping(job) && !getCronLocalProjectDir(job)) {
      message.error(t("cronJobs.importReviewProjectDirRequired"));
      return false;
    }

    try {
      const promoted = await api.promoteCronJob(jobId);
      setJobs((prev) =>
        prev.map((candidate) =>
          candidate.id === jobId ? (promoted as CronJob) : candidate,
        ),
      );
      message.success(t("cronJobs.importReviewSuccess"));
      return true;
    } catch (error) {
      console.error("Failed to promote imported cron job", error);
      message.error(
        getDisplayErrorMessage(error, t("cronJobs.importReviewFailed")),
      );
      return false;
    }
  };

  return {
    jobs,
    loading,
    fetchJobs,
    loadFailed,
    createJob,
    updateJob: (id: string, values: CronJob, automatic = false) =>
      exclusive(id, "edit", () => updateJob(id, values, automatic)),
    deleteJob: (id: string) => exclusive(id, "delete", () => deleteJob(id)),
    toggleEnabled: (job: CronJob) =>
      exclusive(job.id, "toggle", () => toggleEnabled(job)),
    identityFailed: scope === null,
    identityLoading: scope === undefined,
    retryIdentity: () => setAttempt((value) => value + 1),
    executeNow: (id: string, verified = false) =>
      exclusive(id, "run", () => executeNow(id, verified)),
    promoteImportedJob: (id: string) =>
      exclusive(id, "review", () => promoteImportedJob(id)),
    pending,
    uncertain,
    promotingJobIds: new Set(
      [...pending]
        .filter(([, action]) => action === "review")
        .map(([id]) => id),
    ),
  };
}
