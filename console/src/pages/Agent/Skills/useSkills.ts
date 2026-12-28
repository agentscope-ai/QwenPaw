import { useBackendCapabilities } from "../../../utils/agentBackend";
import { useState, useEffect, useCallback, useRef } from "react";
import { Modal } from "@agentscope-ai/design";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import type { SecurityScanErrorResponse } from "../../../api/modules/security";
import { invalidateSkillCache } from "../../../api/modules/skill";
import type { SkillSpec } from "../../../api/types";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "../../../stores/agentStore";
import {
  harnessApi,
  type HarnessDiscoveredSkill,
} from "../../../api/modules/harness";
import { parseErrorDetail } from "../../../utils/error";
import {
  handleScanError,
  checkScanWarnings as checkScanWarningsShared,
  showScanErrorModal,
} from "../../../utils/scanError";
import { subscribeToSkillChanges } from "../../../utils/skillChangeEvents";

type SkillActionResult =
  | { success: true; name?: string; imported?: string[] }
  | {
      success: false;
      conflict?: {
        suggested_name?: string;
        skill_name?: string;
        conflicts?: { suggested_name?: string; skill_name?: string }[];
      };
    };

export type SkillMutationOwner = {
  workspaceEpoch: number;
  agentId: string;
  generation: number;
};

type SkillMutationToken = SkillMutationOwner & { token: number };

type HubImport = {
  mutation: SkillMutationToken;
  taskId?: string;
  reason?: "manual" | "timeout";
  cancelReceipt?: Promise<string | undefined>;
  cancelRejected?: boolean;
  terminal: boolean;
  finalLookup?: boolean;
};

// Bound each cancellation acknowledgement and reconciliation request.
async function withinGrace<T>(request: Promise<T>): Promise<T | undefined> {
  let timer: number | undefined;
  try {
    return await Promise.race([
      request,
      new Promise<undefined>((resolve) => {
        timer = window.setTimeout(() => resolve(undefined), 5000);
      }),
    ]);
  } finally {
    window.clearTimeout(timer);
  }
}

function currentAgentId() {
  return useAgentStore.getState().selectedAgent || "default";
}

export function useSkills() {
  const { t } = useTranslation();
  const { selectedAgent, agents } = useAgentStore();
  const selectedAgentInfo = agents.find((item) => item.id === selectedAgent);
  const selectedBackend = selectedAgentInfo?.backend ?? "qwenpaw";
  const capabilities = useBackendCapabilities(selectedAgentInfo);
  const canDiscoverProviderSkills = Boolean(
    capabilities?.provider_skills_discovery,
  );
  const [skills, setSkills] = useState<SkillSpec[]>([]);
  const [providerSkills, setProviderSkills] = useState<
    HarnessDiscoveredSkill[]
  >([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<{
    agentId: string;
    value: unknown;
  } | null>(null);
  const [loadedAgent, setLoadedAgent] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [cancellingImport, setCancellingImport] = useState(false);
  const importTaskRef = useRef<HubImport | null>(null);
  const requestGenerationRef = useRef(0);
  const mutationGenerationRef = useRef(0);
  // A loader may be replaced after a locale or capability change. Only
  // leaving this workspace retires receipts from writes already sent.
  const workspaceEpoch = useRef(0);
  useEffect(
    () => () => {
      workspaceEpoch.current += 1;
    },
    [selectedAgent],
  );
  const mutationTokenRef = useRef(0);
  const activeMutationTokensRef = useRef(new Set<number>());
  const uploadTokenRef = useRef<number | null>(null);
  const loadedAgentRef = useRef<string | null>(null);
  const { message } = useAppMessage();

  const captureMutationOwner = useCallback((): SkillMutationOwner | null => {
    const agentId = currentAgentId();
    if (
      loadedAgent === null ||
      loadedAgent !== agentId ||
      loadedAgentRef.current !== agentId
    ) {
      return null;
    }
    return {
      agentId,
      generation: mutationGenerationRef.current,
      workspaceEpoch: workspaceEpoch.current,
    };
  }, [loadedAgent]);

  // The same workspace can temporarily unload while a committed request
  // is in flight. Its receipt still belongs to the original operation.
  const ownsReceipt = useCallback(
    (owner: SkillMutationOwner) =>
      owner.workspaceEpoch === workspaceEpoch.current &&
      owner.agentId === currentAgentId(),
    [],
  );
  const ownsMutationOwner = useCallback(
    (owner: SkillMutationOwner) =>
      ownsReceipt(owner) &&
      owner.generation === mutationGenerationRef.current &&
      loadedAgentRef.current === owner.agentId,
    [ownsReceipt],
  );

  const beginMutation = useCallback((): SkillMutationToken | null => {
    const owner = captureMutationOwner();
    if (!owner) return null;
    const token = ++mutationTokenRef.current;
    activeMutationTokensRef.current.add(token);
    return { ...owner, token };
  }, [captureMutationOwner]);

  const ownsMutation = useCallback(
    (mutation: SkillMutationToken) =>
      activeMutationTokensRef.current.has(mutation.token) &&
      ownsMutationOwner(mutation),
    [ownsMutationOwner],
  );

  const finishMutation = useCallback((mutation: SkillMutationToken) => {
    activeMutationTokensRef.current.delete(mutation.token);
  }, []);

  const handleError = useCallback(
    (error: unknown, defaultMsg: string): boolean => {
      if (handleScanError(error, t)) return true;
      const msg =
        error instanceof Error && error.message ? error.message : defaultMsg;
      console.error(defaultMsg, error);
      message.error(msg);
      return false;
    },
    [message, t],
  );

  const checkScanWarnings = useCallback(
    (skillName: string, mutation: SkillMutationToken) =>
      checkScanWarningsShared(
        skillName,
        api.getBlockedHistory,
        api.getSkillScanner,
        t,
        () => ownsMutation(mutation),
      ),
    [ownsMutation, t],
  );

  const loadSkillsForAgent = useCallback(
    async (
      requestedAgent: string,
      requestedBackend: string,
      discoverProviderSkills: boolean,
      hardRefresh = false,
    ) => {
      if (currentAgentId() !== requestedAgent) return;
      const generation = ++requestGenerationRef.current;
      const isCurrentRequest = () =>
        generation === requestGenerationRef.current &&
        currentAgentId() === requestedAgent;

      loadedAgentRef.current = null;
      setLoadedAgent(null);
      setLoading(true);
      setLoadError(null);
      setProviderSkills([]);
      try {
        if (hardRefresh) invalidateSkillCache({ agentId: requestedAgent });
        const data = hardRefresh
          ? await api.refreshSkills(requestedAgent)
          : await api.listSkills(requestedAgent);
        if (!isCurrentRequest()) return;

        let discoveredSkills: HarnessDiscoveredSkill[] = [];
        if (requestedBackend !== "qwenpaw" && discoverProviderSkills) {
          try {
            const result = await harnessApi.listSkills(requestedBackend);
            if (!isCurrentRequest()) return;
            discoveredSkills = result.skills;
            if (result.message) message.warning(result.message);
          } catch (providerError) {
            if (!isCurrentRequest()) return;
            console.warn("Failed to discover Provider Skills:", providerError);
          }
        }

        if (!isCurrentRequest()) return;
        setSkills(data || []);
        setProviderSkills(discoveredSkills);
        loadedAgentRef.current = requestedAgent;
        setLoadedAgent(requestedAgent);
      } catch (loadError) {
        if (!isCurrentRequest()) return;
        console.error(
          t(hardRefresh ? "skills.refreshFailed" : "skills.loadFailed"),
          loadError,
        );
        setLoadError({
          agentId: requestedAgent,
          value:
            loadError instanceof Error
              ? loadError
              : new Error(t("skills.loadFailed")),
        });
        if (hardRefresh) message.error(t("skills.refreshFailed"));
      } finally {
        if (isCurrentRequest()) setLoading(false);
      }
    },
    [message, t],
  );

  const fetchSkills = useCallback(
    () =>
      loadSkillsForAgent(
        selectedAgent || "default",
        selectedBackend,
        canDiscoverProviderSkills,
      ),
    [
      canDiscoverProviderSkills,
      loadSkillsForAgent,
      selectedAgent,
      selectedBackend,
    ],
  );

  const hardRefresh = useCallback(
    () =>
      loadSkillsForAgent(
        selectedAgent || "default",
        selectedBackend,
        canDiscoverProviderSkills,
        true,
      ),
    [
      canDiscoverProviderSkills,
      loadSkillsForAgent,
      selectedAgent,
      selectedBackend,
    ],
  );

  // Invalidate cache when agent changes
  useEffect(() => {
    mutationGenerationRef.current += 1;
    activeMutationTokensRef.current.clear();
    uploadTokenRef.current = null;
    importTaskRef.current = null;
    setCancellingImport(false);
    setUploading(false);
    setImporting(false);
    invalidateSkillCache({ agentId: selectedAgent });
    void fetchSkills();
    return () => {
      requestGenerationRef.current += 1;
      loadedAgentRef.current = null;
    };
  }, [selectedAgent, fetchSkills]);

  useEffect(
    () =>
      subscribeToSkillChanges((change) => {
        if (change.agentId !== selectedAgent) return;
        invalidateSkillCache({ agentId: selectedAgent });
        void fetchSkills();
      }),
    [fetchSkills, selectedAgent],
  );

  const createSkill = async (
    name: string,
    content: string,
    config?: Record<string, unknown>,
    enable?: boolean,
  ): Promise<SkillActionResult> => {
    const mutation = beginMutation();
    if (!mutation) return { success: false };
    try {
      const result = await api.createSkill(
        name,
        content,
        config,
        enable,
        mutation.agentId,
      );
      if (!ownsMutation(mutation)) return { success: false };
      message.success(t("skills.createdSuccessfully"));
      invalidateSkillCache({ agentId: mutation.agentId });
      await fetchSkills();
      if (!ownsMutation(mutation)) return { success: false };
      await checkScanWarnings(result.name, mutation);
      if (!ownsMutation(mutation)) return { success: false };
      return { success: true, name: result.name };
    } catch (error) {
      if (!ownsMutation(mutation)) return { success: false };
      const detail = parseErrorDetail(error);
      if (detail?.suggested_name) {
        return { success: false, conflict: detail };
      }
      handleError(error, t("skills.saveFailed"));
      return { success: false };
    } finally {
      finishMutation(mutation);
    }
  };

  const uploadSkill = async (
    file: File,
    targetName?: string,
    renameMap?: Record<string, string>,
  ): Promise<SkillActionResult> => {
    const mutation = beginMutation();
    if (!mutation) return { success: false };
    try {
      uploadTokenRef.current = mutation.token;
      setUploading(true);
      const result = await api.uploadSkill(
        file,
        {
          enable: true,
          target_name: targetName,
          rename_map: renameMap,
        },
        mutation.agentId,
      );
      if (!ownsMutation(mutation)) return { success: false };
      if (result?.count > 0) {
        message.success(
          t("skills.uploadSuccess") + `: ${result.imported.join(", ")}`,
        );
        invalidateSkillCache({ agentId: mutation.agentId });
        await fetchSkills();
        if (!ownsMutation(mutation)) return { success: false };
        for (const name of result.imported) {
          await checkScanWarnings(name, mutation);
          if (!ownsMutation(mutation)) return { success: false };
        }
      }
      if (!result?.count) {
        message.warning(t("skills.uploadNoChange"));
      }
      await fetchSkills();
      if (!ownsMutation(mutation)) return { success: false };
      return { success: true, imported: result?.imported || [] };
    } catch (error) {
      if (!ownsMutation(mutation)) return { success: false };
      const detail = parseErrorDetail(error);
      if (Array.isArray(detail?.conflicts) && detail.conflicts.length > 0) {
        return { success: false, conflict: detail };
      }
      handleError(error, t("skills.uploadFailed"));
      return { success: false };
    } finally {
      if (uploadTokenRef.current === mutation.token && ownsMutation(mutation)) {
        uploadTokenRef.current = null;
        setUploading(false);
      }
      finishMutation(mutation);
    }
  };

  // The request can be accepted before the client receives its task ID.
  const requestCancel = useCallback(
    (op: HubImport, reason: "manual" | "timeout") => {
      if (
        op !== importTaskRef.current ||
        !ownsMutation(op.mutation) ||
        op.terminal ||
        op.finalLookup ||
        op.cancelReceipt
      )
        return;
      op.reason = reason;
      setCancellingImport(true);
      if (!op.taskId) return;
      const taskId = op.taskId;
      op.cancelRejected = false;
      op.cancelReceipt = (async () => {
        try {
          const receipt = await api.cancelHubSkillInstall(
            taskId,
            op.mutation.agentId,
          );
          return receipt?.task_id === taskId ? receipt.status : undefined;
        } catch {
          if (
            op === importTaskRef.current &&
            ownsMutation(op.mutation) &&
            !op.terminal
          ) {
            op.cancelRejected = true;
            message.warning(t("skills.cancelUnconfirmed"));
          }
          return undefined;
        }
      })();
    },
    [ownsMutation, message, t],
  );

  const importFromHub = async (
    input: string,
    targetName?: string,
  ): Promise<SkillActionResult> => {
    if (!captureMutationOwner()) return { success: false };
    const text = (input || "").trim();
    if (!text) {
      message.warning(t("skills.provideUrl"));
      return { success: false };
    }
    if (!text.startsWith("http://") && !text.startsWith("https://")) {
      message.warning(t("skills.validUrl"));
      return { success: false };
    }
    if (importTaskRef.current) return { success: false };
    const mutation = beginMutation();
    if (!mutation) return { success: false };
    const timeoutMs = 90_000;
    const pollMs = 1_000;
    const startedAt = Date.now();
    const op: HubImport = { mutation, terminal: false };
    importTaskRef.current = op;
    try {
      setImporting(true);
      setCancellingImport(false);
      const payload = {
        bundle_url: text,
        enable: true,
        target_name: targetName,
      };
      const task = await api.startHubSkillInstall(payload, mutation.agentId);
      if (!ownsMutation(mutation)) return { success: false };
      if (typeof task?.task_id !== "string" || !task.task_id.trim()) {
        message.warning(t("market.missingReceipt"));
        return { success: false };
      }
      op.taskId = task.task_id;
      if (op.reason) void requestCancel(op, op.reason);

      // The cancel endpoint marks the task before the scan worker stops.
      // Recheck at the usual cadence; the API exposes no worker-finished flag.
      let cancellationChecks: number | undefined;
      while (importTaskRef.current === op && ownsMutation(mutation)) {
        // A lookup started before a failed cancellation cannot authorize a retry.
        const checkingRejection = op.cancelRejected;
        const lookup = api.getHubSkillInstallStatus(
          task.task_id,
          mutation.agentId,
        );
        const status = op.finalLookup
          ? await withinGrace(lookup).catch(() => undefined)
          : await lookup;
        if (!ownsMutation(mutation)) return { success: false };
        if (!status || (op.finalLookup && status.task_id !== task.task_id)) {
          message.warning(t("skills.importUnconfirmed"));
          return { success: false };
        }

        if (status.status === "completed" && status.result?.installed) {
          op.terminal = true;
          message.success(
            t("skills.importedSkill", { name: status.result.name }),
          );
          invalidateSkillCache({ agentId: mutation.agentId });
          await fetchSkills();
          if (!ownsMutation(mutation)) return { success: false };
          if (status.result.name) {
            await checkScanWarnings(status.result.name, mutation);
            if (!ownsMutation(mutation)) return { success: false };
          }
          return { success: true, name: String(status.result.name || "") };
        }

        if (status.status === "failed") {
          op.terminal = true;
          if (
            !op.reason &&
            Array.isArray(status.result?.conflicts) &&
            status.result.conflicts.length > 0
          ) {
            return { success: false, conflict: status.result };
          }
          const hubResult = status.result as
            | SecurityScanErrorResponse
            | null
            | undefined;
          if (hubResult?.type === "security_scan_failed") {
            showScanErrorModal(hubResult, t);
            return { success: false };
          }
          throw new Error(status.error || t("skills.importFailed"));
        }

        if (status.status === "cancelled" && op.reason) {
          cancellationChecks ??= 3;
        }
        if (cancellationChecks !== undefined && cancellationChecks > 0) {
          cancellationChecks -= 1;
          op.finalLookup = true;
          setCancellingImport(true);
          await new Promise((resolve) => window.setTimeout(resolve, pollMs));
          continue;
        }
        if (status.status === "cancelled") {
          message.warning(
            t(
              op.reason === "timeout"
                ? "skills.importTimeout"
                : "skills.importCancelled",
            ),
          );
          return { success: false };
        }

        if (op.finalLookup) {
          message.warning(t("skills.importUnconfirmed"));
          return { success: false };
        }
        if (Date.now() - startedAt >= timeoutMs) {
          if (!op.reason) requestCancel(op, "timeout");
          // Close the retry gate before awaiting the last receipt or lookup.
          op.finalLookup = true;
          setCancellingImport(true);
          const receipt =
            op.cancelReceipt && (await withinGrace(op.cancelReceipt));
          if (!ownsMutation(mutation)) return { success: false };
          if (receipt === "cancelled") cancellationChecks = 3;
          // Completed and failed receipts carry no installation or scan details.
          continue;
        }

        if (
          checkingRejection &&
          op.reason === "manual" &&
          status.task_id === task.task_id &&
          (status.status === "pending" || status.status === "importing")
        ) {
          // Retain the manual intent so timeout never resends a rejected request.
          op.cancelRejected = false;
          op.cancelReceipt = undefined;
          setCancellingImport(false);
        }

        await new Promise((resolve) => window.setTimeout(resolve, pollMs));
        if (!ownsMutation(mutation)) return { success: false };
      }

      return { success: false };
    } catch (error) {
      if (!ownsMutation(mutation)) return { success: false };
      handleError(error, t("skills.importFailed"));
      return { success: false };
    } finally {
      if (importTaskRef.current === op && ownsMutation(mutation)) {
        importTaskRef.current = null;
        setCancellingImport(false);
        setImporting(false);
      }
      finishMutation(mutation);
    }
  };

  const cancelImport = useCallback(() => {
    const op = importTaskRef.current;
    if (op) void requestCancel(op, "manual");
  }, [requestCancel]);

  const toggleEnabled = async (skill: SkillSpec) => {
    const mutation = beginMutation();
    if (!mutation) return false;
    try {
      if (skill.enabled) {
        await api.disableSkill(skill.name, mutation.agentId);
        if (!ownsMutation(mutation)) return false;
        setSkills((prev) =>
          prev.map((s) =>
            s.name === skill.name ? { ...s, enabled: false } : s,
          ),
        );
        message.success(t("skills.disabledSuccessfully"));
      } else {
        await api.enableSkill(skill.name, mutation.agentId);
        if (!ownsMutation(mutation)) return false;
        setSkills((prev) =>
          prev.map((s) =>
            s.name === skill.name ? { ...s, enabled: true } : s,
          ),
        );
        message.success(t("skills.enabledSuccessfully"));
        await checkScanWarnings(skill.name, mutation);
        if (!ownsMutation(mutation)) return false;
      }
      invalidateSkillCache({ agentId: mutation.agentId });
      return true;
    } catch (error) {
      if (!ownsMutation(mutation)) return false;
      handleError(error, t("skills.operationFailed"));
      return false;
    } finally {
      finishMutation(mutation);
    }
  };

  const deleteSkill = async (skill: SkillSpec) => {
    const owner = captureMutationOwner();
    if (!owner) return false;
    const confirmed = await new Promise<boolean>((resolve) => {
      Modal.confirm({
        title: `${t("confirmation.deleteSkill")} · ${skill.name}`,
        content: t("skills.deleteConfirm"),
        okText: t("confirmation.deleteSkill"),
        autoFocusButton: "cancel",
        okType: "danger",
        cancelText: t("common.cancel"),
        onOk: () => resolve(ownsMutationOwner(owner)),
        onCancel: () => resolve(false),
      });
    });

    if (!confirmed || !ownsMutationOwner(owner)) return false;
    const mutation = beginMutation();
    if (!mutation) return false;

    try {
      const result = await api.deleteSkill(skill.name, owner.agentId);
      if (!ownsMutation(mutation)) return false;
      if (result.deleted) {
        message.success(t("skills.deleteSuccess"));
        invalidateSkillCache({ agentId: owner.agentId });
        await fetchSkills();
        return ownsMutation(mutation);
      }
    } catch (error) {
      if (!ownsMutation(mutation)) return false;
      console.error(t("skills.deleteFailed"), error);
      message.error(t("skills.deleteFailed"));
    } finally {
      finishMutation(mutation);
    }
    return false;
  };

  const currentAgent = selectedAgent || "default";
  const error = loadError?.agentId === currentAgent ? loadError.value : null;

  return {
    skills,
    providerSkills,
    loading,
    error,
    ready: !loading && error === null && loadedAgent === currentAgent,
    uploading,
    importing,
    cancellingImport,
    createSkill,
    uploadSkill,
    importFromHub,
    cancelImport,
    toggleEnabled,
    deleteSkill,
    captureMutationOwner,
    ownsMutationOwner,
    ownsReceipt,
    refreshSkills: fetchSkills,
    hardRefresh,
  };
}
