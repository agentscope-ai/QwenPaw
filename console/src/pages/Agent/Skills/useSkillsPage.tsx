import { SelectionReview } from "./components/SelectionReview";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Form, Modal } from "@agentscope-ai/design";
import type { PoolSkillSpec, SkillDetail, SkillSpec } from "../../../api/types";
import type { SkillDrawerFormValues } from "./components";
import { useConflictRenameModal } from "./components";
import { useProgressiveRender } from "../../../hooks/useProgressiveRender";
import { useTranslation } from "react-i18next";
import { useAgentStore } from "../../../stores/agentStore";
import { useAppMessage } from "../../../hooks/useAppMessage";
import api from "../../../api";
import type { ChannelSchema } from "../../../api/modules/channel";
import { getAgentDisplayName } from "../../../utils/agentDisplayName";
import { getChannelLabel } from "../../../utils/channel";
import { useUploadLimitStore } from "../../../stores/uploadLimitStore";
import {
  invalidateSkillCache,
  readWorkspaceSkills,
} from "../../../api/modules/skill";
import type { SecurityScanErrorResponse } from "../../../api/modules/security";
import { parseErrorDetail } from "../../../utils/error";
import {
  checkScanWarnings as checkScanWarningsShared,
  showScanErrorModal,
} from "../../../utils/scanError";
import { useSkills } from "./useSkills";
import { useBatchGate, useCollection } from "./skillCollection";

// ─── Types ──────────────────────────────────────────────────────────────────

export type DownloadConflict =
  | { skill_name: string; reason: "conflict" }
  | {
      skill_name: string;
      reason: "builtin_upgrade";
      current_version_text: string;
      source_version_text: string;
    }
  | {
      skill_name: string;
      reason: "language_switch";
      source_language: string;
      current_language: string;
    };

// ─── Hook ───────────────────────────────────────────────────────────────────

export function useSkillsPage() {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const { selectedAgent, agents = [] } = useAgentStore();
  const workspaceId = selectedAgent || "default";
  const workspace = agents.find((agent) => agent.id === workspaceId);
  const workspaceName = workspace && getAgentDisplayName(workspace, t);

  const {
    skills,
    providerSkills,
    loading,
    error,
    ready,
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
    refreshSkills,
    hardRefresh,
  } = useSkills();

  const {
    searchQuery,
    setSearchQuery,
    searchTags,
    setSearchTags,
    allTags,
    filteredSkills,
    viewMode,
    setViewMode,
    collection,
  } = useCollection(skills);

  const {
    showConflictRenameModal,
    cancelConflictRenameModal,
    conflictRenameModal,
  } = useConflictRenameModal();

  // ── Local state ─────────────────────────────────────────────────────────

  const savedEdit = useRef<SkillDetail | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<SkillDetail | null>(null);
  const [editingSkillName, setEditingSkillName] = useState("");
  const [drawerLoading, setDrawerLoading] = useState(false);
  const detailRequestIdRef = useRef(0);
  const pageGenerationRef = useRef(0);
  const selectedAgentRef = useRef(selectedAgent || "default");
  selectedAgentRef.current = selectedAgent || "default";
  const [form] = Form.useForm<SkillDrawerFormValues>();
  const formRef = useRef(form);
  formRef.current = form;
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [poolSkills, setPoolSkills] = useState<PoolSkillSpec[]>([]);
  const [poolModal, setPoolModal] = useState<"upload" | "download" | null>(
    null,
  );
  const download = useRef<{ writing: boolean } | null>(null);
  const [transferPhase, setTransferPhase] = useState<
    "idle" | "preview" | "writing"
  >("idle");
  const [completed, setCompleted] = useState<string[]>([]);
  const [rejected, setRejected] = useState<string[]>([]);
  const [unattempted, setUnattempted] = useState<string[]>([]);
  const [accessLost, setAccessLost] = useState(false);
  const accessLostRef = useRef(false);
  const recordAccess = (lost: boolean) => {
    accessLostRef.current = lost;
    setAccessLost(lost);
  };
  const [rollbackFailed, setRollbackFailed] = useState<string[]>([]);
  const [unconfirmed, setUnconfirmed] = useState<{
    owner: string;
    names: string[];
  }>();
  const uncertain = unconfirmed?.owner === workspaceId ? unconfirmed.names : [];
  const [catalogState, setCatalogState] = useState<
    "loading" | "ready" | "error"
  >("loading");
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const [selectedSkills, setSelectedSkills] = useState<Set<string>>(new Set());
  const [batchModeEnabled, setBatchModeEnabled] = useState(false);
  const batch = useBatchGate();
  const recovery = useRef<{ names: Set<string>; enabled: boolean } | null>(
    null,
  );
  useEffect(() => {
    if (!ready) return;
    const pending = recovery.current;
    recovery.current = null;
    const state = new Map(skills.map((s) => [s.name, s.enabled]));
    setSelectedSkills((prev) => {
      const remaining = [...prev].filter(
        (n) =>
          state.has(n) &&
          !(pending?.names.has(n) && state.get(n) === pending.enabled),
      );
      return remaining.length === prev.size ? prev : new Set(remaining);
    });
  }, [skills, ready]);
  const selectionOwnerRef = useRef(selectedAgent || "default");

  const [filterOpen, setFilterOpen] = useState(false);

  // ── Channel options ─────────────────────────────────────────────────────

  const [channelTypes, setChannelTypes] = useState<string[]>([]);
  const [channelSchemas, setChannelSchemas] = useState<
    Record<string, ChannelSchema>
  >({});
  const [channelsLoading, setChannelsLoading] = useState(true);
  const [channelsError, setChannelsError] = useState(false);
  const [channelsLoaded, setChannelsLoaded] = useState(false);
  const channelRequestIdRef = useRef(0);

  const refreshChannelOptions = useCallback(() => {
    const requestId = ++channelRequestIdRef.current;
    setChannelsLoading(true);
    setChannelsError(false);
    void api.listChannelTypes().then(
      (types) => {
        if (requestId !== channelRequestIdRef.current) return;
        setChannelTypes([...new Set(types)].filter((key) => key !== "all"));
        setChannelsLoaded(true);
        setChannelsLoading(false);
      },
      () => {
        if (requestId !== channelRequestIdRef.current) return;
        setChannelsError(true);
        setChannelsLoading(false);
      },
    );
    // Optional plugin names must not delay or block channel selection.
    void api.listChannelSchemas().then(
      (schemas) => {
        if (requestId === channelRequestIdRef.current)
          setChannelSchemas(schemas);
      },
      () => {
        if (requestId === channelRequestIdRef.current) setChannelSchemas({});
      },
    );
  }, []);

  useEffect(() => {
    pageGenerationRef.current += 1;
    cancelConflictRenameModal();
    setChannelTypes([]);
    setChannelSchemas({});
    setChannelsLoaded(false);
    refreshChannelOptions();
    return () => {
      channelRequestIdRef.current += 1;
    };
  }, [cancelConflictRenameModal, selectedAgent, refreshChannelOptions]);

  useEffect(() => {
    detailRequestIdRef.current += 1;
    savedEdit.current = null;
    setDrawerOpen(false);
    setDrawerLoading(false);
    setEditingSkill(null);
    setEditingSkillName("");
    setImportModalOpen(false);
    setPoolModal(null);
    setCompleted([]);
    setUnconfirmed(undefined);
    setRejected([]);
    setUnattempted([]);
    recordAccess(false);
    setRollbackFailed([]);
    setTransferPhase("idle");
    setPoolSkills([]);
    formRef.current.resetFields();
    if (fileInputRef.current) fileInputRef.current.value = "";
    recovery.current = null;
    selectionOwnerRef.current = selectedAgent || "default";
    setSelectedSkills(new Set());
    setBatchModeEnabled(false);
    return () => {
      download.current = null;
    };
  }, [cancelConflictRenameModal, selectedAgent]);

  useEffect(() => {
    if (drawerOpen) refreshChannelOptions();
  }, [drawerOpen, refreshChannelOptions]);

  const getChannelName = useCallback(
    (key: string) =>
      key === "all"
        ? t("skills.allChannels")
        : channelSchemas[key]?.label?.trim() || getChannelLabel(key, t),
    [channelSchemas, t],
  );
  const channelOptions = useMemo(
    () => ({
      options: channelTypes.map((value) => ({
        value,
        label: getChannelName(value),
      })),
      loading: channelsLoading,
      error: channelsError,
      loaded: channelsLoaded,
      onRetry: refreshChannelOptions,
    }),
    [
      channelTypes,
      getChannelName,
      channelsLoading,
      channelsError,
      channelsLoaded,
      refreshChannelOptions,
    ],
  );

  // ── Derived ─────────────────────────────────────────────────────────────

  const renderOrderSkills = useMemo(
    () => filteredSkills.slice().sort((a, b) => a.name.localeCompare(b.name)),
    [filteredSkills],
  );
  const renderKey = JSON.stringify([
    selectedAgent,
    renderOrderSkills.map((skill) => skill.name),
  ]);

  const {
    visibleItems: visibleSkills,
    hasMore,
    sentinelRef,
  } = useProgressiveRender(renderOrderSkills, renderKey);

  // ── Effects ─────────────────────────────────────────────────────────────

  useEffect(() => {
    if (!poolModal) return;
    let active = true;
    setCatalogState("loading");
    void api.listSkillPoolSkills().then(
      (items) => {
        if (!active) return;
        setPoolSkills(items);
        setCatalogState("ready");
      },
      () => {
        if (!active) return;
        setPoolSkills([]);
        setCatalogState("error");
      },
    );
    return () => {
      active = false;
    };
  }, [poolModal, catalogAttempt]);

  // ── Helpers ─────────────────────────────────────────────────────────────

  const confirmOverwrite = (
    title: string,
    okText: string,
    content: ReactNode,
    danger = true,
  ) =>
    new Promise<boolean>((resolve) => {
      Modal.confirm({
        title,
        content,
        okText,
        okButtonProps: { danger },
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      });
    });

  const checkScanWarnings = async (skillName: string) => {
    await checkScanWarningsShared(
      skillName,
      api.getBlockedHistory,
      api.getSkillScanner,
      t,
    );
  };

  const toggleSelect = (name: string) => {
    setBatchModeEnabled(false);
    setSelectedSkills((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const clearSelection = () => {
    setSelectedSkills(new Set());
    setBatchModeEnabled(false);
  };

  const selectAll = () =>
    setSelectedSkills(
      (prev) => new Set([...prev, ...filteredSkills.map((s) => s.name)]),
    );

  const invertMatches = () => {
    setBatchModeEnabled(true);
    setSelectedSkills((prev) => {
      const next = new Set(prev);
      for (const { name } of filteredSkills) {
        if (!next.delete(name)) next.add(name);
      }
      return next;
    });
  };

  const toggleBatchMode = () => {
    if (batchModeEnabled || selectedSkills.size) {
      clearSelection();
    } else {
      setBatchModeEnabled(true);
    }
  };

  const [checkAttempt, setCheckAttempt] = useState(0);
  const [verification, setVerification] = useState<
    "loading" | "error" | Set<string>
  >("loading");
  useEffect(() => {
    if (poolModal !== "download" || unconfirmed?.owner !== workspaceId) return;
    const controller = new AbortController();
    const { signal } = controller;
    setVerification("loading");
    // A matching name only proves current presence, never who wrote it.
    void readWorkspaceSkills(workspaceId, signal)
      .then((items) => {
        if (signal.aborted) return;
        if (!Array.isArray(items) || items.some((item) => !item?.name)) {
          setVerification("error");
          return;
        }
        setVerification(new Set(items.map((item) => item.name)));
      })
      .catch((error: unknown) => {
        if (signal.aborted) return;
        const status = (error as { status?: number } | null)?.status;
        if (status === 401 || status === 403) recordAccess(true);
        setVerification("error");
      });
    return () => controller.abort();
  }, [poolModal, unconfirmed, workspaceId, checkAttempt]);

  const downloadReturn = useRef<string>();
  const refreshAfterDownload = () => {
    downloadReturn.current = workspaceId;
    return refreshSkills();
  };

  const resetPoolModal = () => {
    if (download.current?.writing) return;
    download.current = null;
    setTransferPhase("idle");
    setCompleted([]);
    setUnconfirmed(undefined);
    setRejected([]);
    setUnattempted([]);
    recordAccess(false);
    setRollbackFailed([]);
    setCatalogState("loading");
    setPoolModal(null);
  };

  const closePoolModal = () => {
    if (download.current?.writing) return;
    resetPoolModal();
    // Refresh unmounts the picker.
    // Keep failed selections available until the user leaves or finishes.
    if (completed.length || uncertain.length) void refreshAfterDownload();
  };

  const handleUploadClick = () => fileInputRef.current?.click();

  // ── File upload ─────────────────────────────────────────────────────────

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const operation = {
      agentId: selectedAgent || "default",
      generation: pageGenerationRef.current,
    };
    const isCurrentOperation = () =>
      operation.generation === pageGenerationRef.current &&
      operation.agentId === selectedAgentRef.current;
    const file = e.target.files?.[0];
    if (!file) return;
    e.target.value = "";
    if (!file.name.toLowerCase().endsWith(".zip")) {
      message.warning(t("skills.zipOnly"));
      return;
    }
    const sizeMB = file.size / (1024 * 1024);
    const uploadLimit = useUploadLimitStore.getState().uploadMaxSizeMb;
    if (uploadLimit !== null && sizeMB > uploadLimit) {
      message.warning(
        t("skills.fileSizeExceeded", {
          limit: uploadLimit,
          size: sizeMB.toFixed(1),
        }),
      );
      return;
    }
    let renameMap: Record<string, string> | undefined;
    while (true) {
      if (!isCurrentOperation()) return;
      const result = await uploadSkill(file, undefined, renameMap);
      if (!isCurrentOperation()) return;
      if (result.success || !result.conflict) break;
      const conflicts = Array.isArray(result.conflict.conflicts)
        ? result.conflict.conflicts
        : [];
      if (conflicts.length === 0) break;
      const newRenames = await showConflictRenameModal(
        conflicts
          .filter((c): c is { skill_name: string; suggested_name: string } =>
            Boolean(c.skill_name && c.suggested_name),
          )
          .map((c) => ({
            key: c.skill_name,
            label: c.skill_name,
            suggested_name: c.suggested_name,
          })),
      );
      if (!isCurrentOperation()) return;
      if (!newRenames) break;
      renameMap = { ...renameMap, ...newRenames };
    }
  };

  // ── Create / Edit / Delete ──────────────────────────────────────────────

  const handleCreate = () => {
    detailRequestIdRef.current += 1;
    setEditingSkill(null);
    setEditingSkillName("");
    setDrawerLoading(false);
    form.resetFields();
    form.setFieldsValue({
      enabled: false,
      channels: ["all"],
      preload: false,
      tags: [],
    });
    setDrawerOpen(true);
  };

  const closeImportModal = () => {
    if (importing) return;
    setImportModalOpen(false);
  };

  const handleConfirmImport = async (
    url: string,
    targetName?: string,
    operation = {
      agentId: selectedAgent || "default",
      generation: pageGenerationRef.current,
    },
  ): Promise<void> => {
    const isCurrentOperation = () =>
      operation.generation === pageGenerationRef.current &&
      operation.agentId === selectedAgentRef.current;
    if (!isCurrentOperation()) return;
    const result = await importFromHub(url, targetName);
    if (!isCurrentOperation()) return;
    if (result.success) {
      closeImportModal();
    } else if (result.conflict) {
      const detail = result.conflict;
      const suggested =
        detail?.suggested_name || detail?.conflicts?.[0]?.suggested_name;
      if (suggested) {
        const skillName =
          detail?.skill_name || detail?.conflicts?.[0]?.skill_name || "";
        const renameMap = await showConflictRenameModal([
          {
            key: skillName,
            label: skillName,
            suggested_name: String(suggested),
          },
        ]);
        if (!isCurrentOperation()) return;
        if (renameMap) {
          const newName = Object.values(renameMap)[0];
          if (newName) {
            await handleConfirmImport(url, newName, operation);
            if (!isCurrentOperation()) return;
          }
        }
      }
    }
  };

  const handleEdit = async (skill: SkillSpec) => {
    const requestedAgent = selectedAgent || "default";
    const requestId = detailRequestIdRef.current + 1;
    detailRequestIdRef.current = requestId;
    setEditingSkill(null);
    setEditingSkillName(skill.name);
    setDrawerLoading(true);
    form.resetFields();
    setDrawerOpen(true);
    try {
      const detail = await api.getSkill(skill.name, requestedAgent);
      if (
        detailRequestIdRef.current !== requestId ||
        selectedAgentRef.current !== requestedAgent
      ) {
        return;
      }
      savedEdit.current = detail;
      setEditingSkill(detail);
    } catch (error) {
      if (
        detailRequestIdRef.current !== requestId ||
        selectedAgentRef.current !== requestedAgent
      ) {
        return;
      }
      message.error(
        error instanceof Error ? error.message : t("skills.loadFailed"),
      );
      setDrawerOpen(false);
      setEditingSkillName("");
    } finally {
      if (
        detailRequestIdRef.current === requestId &&
        selectedAgentRef.current === requestedAgent
      ) {
        setDrawerLoading(false);
      }
    }
  };

  const handleToggleEnabled = async (skill: SkillSpec, e: React.MouseEvent) => {
    e.stopPropagation();
    await toggleEnabled(skill);
  };

  const handleDelete = async (skill: SkillSpec, e?: React.MouseEvent) => {
    e?.stopPropagation();
    await deleteSkill(skill);
  };

  const handleDrawerClose = () => {
    detailRequestIdRef.current += 1;
    setDrawerOpen(false);
    setEditingSkill(null);
    setEditingSkillName("");
    setDrawerLoading(false);
  };

  // ── Drawer submit ───────────────────────────────────────────────────────

  const handleSubmit = async (values: SkillDetail) => {
    if (editingSkill) {
      const baseline = savedEdit.current || editingSkill;
      const sourceName = baseline.name;
      const targetName = values.name;
      const saveEditedSkill = async (overwrite = false) => {
        const result = await api.saveSkill(
          {
            name: targetName,
            content: values.content,
            source_name: sourceName !== targetName ? sourceName : undefined,
            config: values.config,
            overwrite,
          },
          selectedAgent,
        );
        savedEdit.current = { ...baseline, name: result.name };
        const sideUpdates: Promise<unknown>[] = [];
        const newChannels = values.channels || ["all"];
        if (
          JSON.stringify(newChannels) !==
          JSON.stringify(baseline.channels || ["all"])
        ) {
          sideUpdates.push(
            api.updateSkillChannels(result.name, newChannels, selectedAgent),
          );
        }
        const newPreload = values.preload ?? false;
        if (newPreload !== (baseline.preload ?? false)) {
          sideUpdates.push(
            api.updateSkillPreload(result.name, newPreload, selectedAgent),
          );
        }
        const newTags = values.tags || [];
        if (JSON.stringify(newTags) !== JSON.stringify(baseline.tags || [])) {
          sideUpdates.push(
            api.updateSkillTags(result.name, newTags, selectedAgent),
          );
        }
        await Promise.all(sideUpdates);
        savedEdit.current = { ...baseline, ...values, name: result.name };
        if (result.mode === "noop" && sideUpdates.length === 0) return;
        invalidateSkillCache({ agentId: selectedAgent });
        await refreshSkills();
      };
      try {
        await saveEditedSkill();
      } catch (error) {
        const detail = parseErrorDetail(error);
        if (detail?.reason !== "conflict") throw error;
        const confirmed = await confirmOverwrite(
          t("skillPool.overwriteConfirm"),
          t("confirmation.overwriteSkill"),
          <div>
            {t("skills.overwriteExistingList")}
            <ul>
              <li>{targetName}</li>
            </ul>
          </div>,
        );
        if (!confirmed) return false;
        await saveEditedSkill(true);
      }
    } else {
      const submitName = values.name;
      const result = await createSkill(
        submitName,
        values.content,
        values.config,
        true,
      );
      if (result.success) {
        const actualName = result.name || submitName;
        await Promise.all([
          api.updateSkillChannels(actualName, values.channels || ["all"]),
          ...(values.preload ? [api.updateSkillPreload(actualName, true)] : []),
          ...(values.tags?.length
            ? [api.updateSkillTags(actualName, values.tags)]
            : []),
        ]);
        setDrawerOpen(false);
        invalidateSkillCache({ agentId: selectedAgent });
        await refreshSkills();
        return;
      }
      if (result.conflict?.suggested_name) {
        const renameMap = await showConflictRenameModal([
          {
            key: submitName,
            label: submitName,
            suggested_name: result.conflict!.suggested_name,
          },
        ]);
        if (renameMap) {
          const newName = Object.values(renameMap)[0];
          if (newName) await handleSubmit({ ...values, name: newName });
        }
      }
    }
  };

  // ── Pool transfer ───────────────────────────────────────────────────────

  const handleUploadToPool = async (
    workspaceSkillNames: string[],
    single = false,
  ) => {
    if (workspaceSkillNames.length === 0) return;
    const owner = captureMutationOwner();
    if (!owner || owner.agentId !== (selectedAgent || "default")) return;
    const generation = pageGenerationRef.current;
    const current = () =>
      generation === pageGenerationRef.current && ownsMutationOwner(owner);
    const reloadPool = async () => {
      try {
        const next = await api.listSkillPoolSkills();
        if (current()) setPoolSkills(next);
      } catch {
        if (current()) setPoolSkills([]);
      }
    };
    let awaitingResponse = "";
    try {
      const conflictingNames: string[] = [];
      for (const skillName of workspaceSkillNames) {
        try {
          if (!current()) return;
          await api.uploadWorkspaceSkillToPool({
            workspace_id: owner.agentId,
            skill_name: skillName,
            preview_only: true,
          });
        } catch (error) {
          const detail = parseErrorDetail(error);
          if (detail?.reason === "conflict") {
            conflictingNames.push(skillName);
            continue;
          }
          throw error;
        }
      }
      if (!current()) return;
      const overwrite = conflictingNames.length > 0;
      if (single || overwrite) {
        const confirmed = await confirmOverwrite(
          t(overwrite ? "skillPool.overwriteConfirm" : "skills.uploadToPool"),
          t(
            overwrite
              ? "confirmation.overwritePoolSkills"
              : "skills.uploadToPool",
          ),
          <div style={{ overflowWrap: "anywhere" }}>
            <p>
              {owner.agentId} → {t("nav.skillPool")}
            </p>
            {overwrite && <p>{t("skills.overwriteExistingList")}</p>}
            <ul>
              {(overwrite ? conflictingNames : workspaceSkillNames).map(
                (name) => (
                  <li key={name}>{name}</li>
                ),
              )}
            </ul>
            <p>
              {t(
                overwrite
                  ? "skills.overwriteImpact"
                  : "skills.uploadToPoolHint",
              )}
            </p>
          </div>,
          overwrite,
        );
        if (!confirmed) return;
      }
      for (const skillName of workspaceSkillNames) {
        if (!current()) return;
        awaitingResponse = skillName;
        await api.uploadWorkspaceSkillToPool({
          workspace_id: owner.agentId,
          skill_name: skillName,
          overwrite: conflictingNames.includes(skillName),
        });
        awaitingResponse = "";
        invalidateSkillCache({ pool: true });
        if (!current()) return;
        setSelectedSkills((prev) => {
          if (!prev.has(skillName)) return prev;
          const next = new Set(prev);
          next.delete(skillName);
          return next;
        });
      }
      message.success(t("skills.uploadedToPool"));
      closePoolModal();
      invalidateSkillCache({ agentId: selectedAgent, pool: true });
      await refreshSkills();
      if (current()) await reloadPool();
    } catch (error) {
      if (awaitingResponse) {
        invalidateSkillCache({ pool: true, agentId: owner.agentId });
        if (!current()) return;
        const status =
          error && typeof error === "object" && "status" in error
            ? Number(error.status)
            : 0;
        if (!(status >= 400 && status < 500 && status !== 408)) {
          message.warning(
            t("skills.uploadUnknown", { name: awaitingResponse }),
          );
          await reloadPool();
          return;
        }
      }
      if (!current()) return;
      message.error(
        error instanceof Error ? error.message : t("skills.uploadFailed"),
      );
    }
  };

  const handleDownloadFromPool = async (poolSkillNames: string[]) => {
    if (accessLostRef.current) return;
    const eligible = [...new Set(poolSkillNames)].filter(
      (name) => !completed.includes(name) && !uncertain.includes(name),
    );
    // A retry cannot implicitly start a write that was never attempted.
    const retries = eligible.filter((name) => rejected.includes(name));
    const names = retries.length ? retries : eligible;
    if (!names.length || download.current) return;
    const owner = captureMutationOwner();
    if (!owner || owner.agentId !== workspaceId) return;
    const operation = { writing: false };
    download.current = operation;
    const current = () => download.current === operation && ownsReceipt(owner);
    const maySend = () =>
      current() && !accessLostRef.current && ownsMutationOwner(owner);
    setTransferPhase("preview");
    let inFlight: string | undefined;
    try {
      const conflicts: DownloadConflict[] = [];
      for (const skillName of names) {
        if (!maySend()) return;
        try {
          await api.downloadSkillPoolSkill({
            skill_name: skillName,
            targets: [{ workspace_id: workspaceId }],
            preview_only: true,
          });
        } catch (error) {
          const detail = parseErrorDetail(error);
          const status = (error as { status?: number } | null)?.status;
          if (status === 401 || status === 403) throw error;
          const returnedConflicts = Array.isArray(detail?.conflicts)
            ? detail.conflicts
            : [];
          if (
            !returnedConflicts.length ||
            returnedConflicts.some(
              (c) =>
                !c ||
                (c.workspace_id && c.workspace_id !== workspaceId) ||
                (c.skill_name && c.skill_name !== skillName),
            )
          )
            throw error;
          conflicts.push(
            ...returnedConflicts.map((conflict): DownloadConflict => {
              if (conflict?.reason === "builtin_upgrade") {
                return {
                  skill_name: conflict.skill_name || skillName,
                  reason: "builtin_upgrade" as const,
                  current_version_text: conflict.current_version_text || "",
                  source_version_text: conflict.source_version_text || "",
                };
              }
              if (conflict?.reason === "language_switch") {
                return {
                  skill_name: conflict.skill_name || skillName,
                  reason: "language_switch" as const,
                  source_language: conflict.source_language || "",
                  current_language: conflict.current_language || "",
                };
              }
              return {
                skill_name: conflict?.skill_name || skillName,
                reason: "conflict" as const,
              };
            }),
          );
        }
      }
      if (!maySend()) return;
      if (conflicts.length > 0) {
        const allBuiltinUpgrades = conflicts.every(
          (c) => c.reason === "builtin_upgrade",
        );
        const allLanguageSwitch = conflicts.every(
          (c) => c.reason === "language_switch",
        );
        const title = allBuiltinUpgrades
          ? t("skills.builtinUpgradeTitle")
          : allLanguageSwitch
          ? t("skills.languageSwitchTitle")
          : t("skillPool.overwriteConfirm");
        const subtitle = allBuiltinUpgrades
          ? t("skillPool.builtinOverwriteTargetsContent")
          : allLanguageSwitch
          ? t("skills.languageSwitchContent")
          : t("skills.overwriteExistingList");
        const confirmed = await confirmOverwrite(
          title,
          t(
            allBuiltinUpgrades
              ? "confirmation.updateSkills"
              : allLanguageSwitch
              ? "confirmation.changeSkillLanguage"
              : "confirmation.overwriteSkills",
          ),
          <div style={{ display: "grid", gap: 8 }}>
            <div>{subtitle}</div>
            {conflicts.map((conflict) => (
              <div key={conflict.skill_name}>
                <strong>{conflict.skill_name}</strong>
                {conflict.reason === "builtin_upgrade" ? (
                  <>
                    {"  "}
                    {t("skillPool.currentVersion")}:{" "}
                    {conflict.current_version_text || "-"}
                    {"  ->  "}
                    {t("skillPool.sourceVersion")}:{" "}
                    {conflict.source_version_text || "-"}
                  </>
                ) : null}
                {conflict.reason === "language_switch" ? (
                  <>
                    {"  "}
                    {conflict.current_language === "zh"
                      ? t("skillPool.langZh")
                      : t("skillPool.langEn")}
                    {"  →  "}
                    {conflict.source_language === "zh"
                      ? t("skillPool.langZh")
                      : t("skillPool.langEn")}
                  </>
                ) : null}
              </div>
            ))}
          </div>,
        );
        if (!confirmed) return;
      }
      for (const skillName of names) {
        if (!current()) return;
        if (!maySend()) {
          const rest = names
            .slice(names.indexOf(skillName))
            .filter((n) => !rejected.includes(n));
          setUnattempted((prev) => [...new Set([...prev, ...rest])]);
          return;
        }
        operation.writing = true;
        setTransferPhase("writing");
        inFlight = skillName;
        const shouldOverwrite = conflicts.some(
          (c) => c.skill_name === skillName,
        );
        const result = await api.downloadSkillPoolSkill({
          skill_name: skillName,
          targets: [{ workspace_id: workspaceId }],
          overwrite: shouldOverwrite,
        });
        const receipts = result?.downloaded;
        if (
          !Array.isArray(receipts) ||
          receipts.length !== 1 ||
          receipts[0]?.workspace_id !== workspaceId ||
          receipts[0]?.name !== skillName
        ) {
          throw new Error(t("skills.importUnconfirmed"));
        }
        inFlight = undefined;
        invalidateSkillCache({ agentId: workspaceId, pool: true });
        if (!current()) return;
        setCompleted((prev) => [...prev, skillName]);
        setRejected((prev) => prev.filter((name) => name !== skillName));
        setUnattempted((prev) => prev.filter((name) => name !== skillName));
      }
      if (
        accessLostRef.current ||
        uncertain.length ||
        [...rejected, ...unattempted].some((name) => !names.includes(name))
      )
        return;
      message.success(t("skills.downloadedToWorkspace"));
      operation.writing = false;
      resetPoolModal();
      await refreshAfterDownload();
    } catch (error) {
      if (!current()) return;
      const failure = error as {
        status?: number;
        bodyUnavailable?: boolean;
      } | null;
      const status = failure?.status;
      const detail = parseErrorDetail(error);
      const denied = status === 401 || status === 403;
      if (denied) recordAccess(true);
      // ApiError can repeat the body with a separator also present inside
      // the diagnostic. A failed rollback takes precedence over a 404/409.
      const rollback =
        !!detail?.restore_failures?.length ||
        (error instanceof Error &&
          /"restore_failures"\s*:\s*\[\s*\{/.test(error.message));
      if (inFlight) {
        const failed = inFlight;
        const tail = names
          .slice(names.indexOf(failed) + 1)
          .filter((n) => !rejected.includes(n));
        setUnattempted((prev) => [
          ...new Set([...prev.filter((n) => n !== failed), ...tail]),
        ]);
        setRejected((prev) => prev.filter((n) => n !== failed));
      }
      if (
        inFlight &&
        (rollback ||
          (!denied && failure?.bodyUnavailable) ||
          !status ||
          status >= 500 ||
          status === 408)
      ) {
        if (rollback) {
          const failed = inFlight;
          setRollbackFailed((prev) => [...prev, failed]);
        }
        const name = inFlight;
        setVerification("loading");
        setUnconfirmed({ owner: workspaceId, names: [...uncertain, name] });
        invalidateSkillCache({ agentId: workspaceId, pool: true });
        if (poolModal !== "download")
          message.error(t("skills.importUnconfirmed"));
      } else {
        if (inFlight) {
          const failed = inFlight;
          setRejected((prev) => [...prev, failed]);
          return;
        }
        if (denied) return;
        const reason =
          typeof detail === "string"
            ? detail
            : error instanceof Error && !detail
            ? error.message
            : t("skills.operationFailed");
        message.error(reason);
      }
    } finally {
      if (download.current === operation) {
        download.current = null;
        setTransferPhase("idle");
      }
    }
  };

  // ── Batch enable / disable ───────────────────────────────────────────────

  const handleBatchEnable = async (names = Array.from(selectedSkills)) => {
    const owner = captureMutationOwner();
    if (
      !owner ||
      selectionOwnerRef.current !== owner.agentId ||
      !ownsMutationOwner(owner)
    )
      return;
    if (names.length === 0) return;
    try {
      const { results } = await api.batchEnableSkills(names);
      if (!ownsMutationOwner(owner)) return;
      const entries = names.map((n) => [n, results[n]] as const);
      const succeeded = entries
        .filter(([, r]) => r?.success)
        .map(([name]) => name);
      const failed = entries.filter(([, r]) => !r?.success);
      for (const [, result] of failed) {
        const detail = result?.detail;
        if (result?.reason !== "security_scan_failed" || !detail) continue;
        showScanErrorModal(detail as SecurityScanErrorResponse, t);
      }
      if (failed.length > 0) {
        message.warning(
          t("skills.batchEnablePartial", {
            enabled: names.length - failed.length,
            failed: failed.length,
          }),
        );
      } else {
        message.success(
          t("skills.batchEnableSuccess", { count: names.length }),
        );
      }
      setSelectedSkills(
        (prev) =>
          new Set(
            [...prev].filter((n) => !names.includes(n) || !results[n]?.success),
          ),
      );
      setBatchModeEnabled(false);
      invalidateSkillCache({ agentId: selectedAgent });
      await refreshSkills();
      for (const name of succeeded) {
        await checkScanWarnings(name);
      }
    } catch (error) {
      if (!ownsMutationOwner(owner)) return;
      recovery.current = { names: new Set(names), enabled: true };
      invalidateSkillCache({ agentId: owner.agentId });
      await refreshSkills();
      message.error(
        error instanceof Error ? error.message : t("skills.batchEnableFailed"),
      );
    }
  };

  const handleBatchDisable = async (names = Array.from(selectedSkills)) => {
    const owner = captureMutationOwner();
    if (
      !owner ||
      selectionOwnerRef.current !== owner.agentId ||
      !ownsMutationOwner(owner)
    )
      return;
    if (names.length === 0) return;
    try {
      const { results } = await api.batchDisableSkills(names);
      if (!ownsMutationOwner(owner)) return;
      const failed = names.filter((n) => !results[n]?.success);
      if (failed.length > 0) {
        message.warning(
          t("skills.batchDisablePartial", {
            disabled: names.length - failed.length,
            failed: failed.length,
          }),
        );
      } else {
        message.success(
          t("skills.batchDisableSuccess", { count: names.length }),
        );
      }
      setSelectedSkills(
        (prev) =>
          new Set(
            [...prev].filter((n) => !names.includes(n) || !results[n]?.success),
          ),
      );
      setBatchModeEnabled(false);
      invalidateSkillCache({ agentId: selectedAgent });
      await refreshSkills();
    } catch (error) {
      if (!ownsMutationOwner(owner)) return;
      recovery.current = { names: new Set(names), enabled: false };
      invalidateSkillCache({ agentId: owner.agentId });
      await refreshSkills();
      message.error(
        error instanceof Error ? error.message : t("skills.batchDisableFailed"),
      );
    }
  };

  // ── Batch delete ────────────────────────────────────────────────────────

  const handleBatchDelete = async (restoreFocus?: () => void) => {
    const owner = captureMutationOwner();
    if (
      !owner ||
      selectionOwnerRef.current !== owner.agentId ||
      owner.agentId !== (selectedAgent || "default")
    ) {
      return;
    }
    const names = Array.from(selectedSkills);
    if (names.length === 0) return;
    const hidden = names.filter(
      (n) => !filteredSkills.some((s) => s.name === n),
    );
    // The dialog and the collection refresh can finish in either order.
    let afterClose!: () => void;
    const closed = new Promise<void>((resolve) => {
      afterClose = resolve;
    });
    const restore = () => {
      if (ownsMutationOwner(owner)) restoreFocus?.();
    };
    const confirmed = await new Promise<boolean>((resolve) => {
      Modal.confirm({
        afterClose,
        title: t("skills.batchDeleteTitle", { count: names.length }),
        content: (
          <>
            <SelectionReview
              names={names}
              hidden={hidden}
              owner={owner.agentId}
            />
            <p>{t("skills.removeImpact", { owner: owner.agentId })}</p>
          </>
        ),
        okText:
          t("confirmation.deleteSelectedSkills") + " (" + names.length + ")",
        okType: "danger",
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: () => resolve(ownsMutationOwner(owner)),
        onCancel: () => resolve(false),
      });
    });
    if (!confirmed || !ownsMutationOwner(owner)) {
      void closed.then(restore);
      return;
    }
    try {
      const { results } = await api.batchDeleteSkills(names, owner.agentId);
      if (!ownsMutationOwner(owner)) return;
      const failed = names.filter((n) => !results[n]?.success);
      if (failed.length > 0) {
        message.warning(
          t("skills.batchDeletePartial", {
            deleted: names.length - failed.length,
            failed: failed.length,
          }),
        );
      } else {
        message.success(
          t("skills.batchDeleteSuccess", { count: names.length }),
        );
      }
      setSelectedSkills(
        (prev) =>
          new Set(
            [...prev].filter((n) => !names.includes(n) || !results[n]?.success),
          ),
      );
      setBatchModeEnabled(false);
      invalidateSkillCache({ agentId: owner.agentId });
      await refreshSkills();
      if (!ownsMutationOwner(owner)) return;
    } catch (error) {
      if (!ownsMutationOwner(owner)) return;
      // A fresh collection removes only names that actually disappeared.
      invalidateSkillCache({ agentId: owner.agentId });
      await refreshSkills();
      message.error(
        error instanceof Error ? error.message : t("skills.batchDeleteFailed"),
      );
    } finally {
      void closed.then(restore);
    }
  };

  return {
    channelOptions,
    getChannelName,
    skills,
    providerSkills,
    sortedSkills: renderOrderSkills,
    visibleSkills,
    hasMore,
    sentinelRef,
    poolSkills,
    allTags,
    filteredSkills,
    conflictRenameModal,
    loading,
    error,
    ready,
    uploading,
    importing,
    cancellingImport,
    drawerOpen,
    drawerLoading,
    editingSkillName,
    importModalOpen,
    setImportModalOpen,
    editingSkill,
    form,
    fileInputRef,
    poolModal,
    downloadReturn,
    setPoolModal,
    transfer: {
      owner:
        workspaceName && workspaceName !== workspaceId
          ? `${workspaceName} (${workspaceId})`
          : workspaceId,
      phase: transferPhase,
      verification,
      recheck: () => setCheckAttempt((n) => n + 1),
      completed,
      rejected,
      unattempted,
      rollbackFailed,
      accessLost,
      uncertain,
      catalogState,
      retry: () => setCatalogAttempt((n) => n + 1),
    },
    selectedSkills,
    deselectHidden: () => {
      const visible = new Set(filteredSkills.map((s) => s.name));
      setSelectedSkills(
        (prev) => new Set([...prev].filter((n) => visible.has(n))),
      );
      setBatchModeEnabled(false);
    },
    batchModeEnabled: batchModeEnabled || selectedSkills.size > 0,
    owner: selectedAgent || "default",
    collection,
    viewMode,
    setViewMode,
    filterOpen,
    setFilterOpen,
    searchQuery,
    setSearchQuery,
    searchTags,
    setSearchTags,
    handleCreate,
    handleEdit,
    handleToggleEnabled,
    handleDelete,
    handleDrawerClose,
    handleSubmit,
    handleUploadToPool: batch.guard(handleUploadToPool),
    uploadSingle: batch.guard((name: string) =>
      handleUploadToPool([name], true),
    ),
    handleDownloadFromPool,
    batchBusy: batch.busy,
    handleBatchEnable: batch.guard(handleBatchEnable),
    handleBatchDisable: batch.guard(handleBatchDisable),
    handleBatchDelete: batch.guard(handleBatchDelete),
    handleUploadClick,
    handleFileChange,
    handleConfirmImport,
    closeImportModal,
    closePoolModal,
    toggleSelect,
    clearSelection,
    selectAll,
    invertMatches,
    toggleBatchMode,
    toggleEnabled,
    refreshSkills,
    hardRefresh,
    cancelImport,
  };
}
