import {
  broadcastPlan,
  pairKey,
  remainingPlan,
  unconfirmedDeliveries,
} from "./broadcastPlan";
import { SelectionReview } from "../../Agent/Skills/components/SelectionReview";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Modal, Form } from "@agentscope-ai/design";
import { useAppMessage } from "../../../hooks/useAppMessage";
import { useTranslation } from "react-i18next";
import api from "../../../api";
import { invalidateSkillCache } from "../../../api/modules/skill";
import type {
  BuiltinImportSpec,
  BuiltinUpdateNotice,
  PoolDownloadJob,
  PoolDownloadState,
  PoolSkillDetail,
  PoolSkillSpec,
  SkillAutomationResponse,
  SkillAutomationUpdate,
  SkillPoolDownloadRequest,
  WorkspaceSkillSummary,
} from "../../../api/types";
import type { SecurityScanErrorResponse } from "../../../api/modules/security";
import { parseErrorDetail } from "../../../utils/error";
import {
  handleScanError,
  checkScanWarnings,
  showScanErrorModal,
} from "../../../utils/scanError";
import { getAgentDisplayName } from "../../../utils/agentDisplayName";
import { isSkillBuiltin } from "../../../utils/skill";
import {
  parseFrontmatter,
  useConflictRenameModal,
} from "../../Agent/Skills/components";
import {
  useBatchGate,
  useCollection,
  groups,
  skillGroup,
} from "../../Agent/Skills/skillCollection";
import { useUploadLimitStore } from "../../../stores/uploadLimitStore";
import {
  PoolDownloadStartRejected,
  startPoolDownloadJob,
  type PoolDownloadHandle,
} from "../../../utils/skillPoolDownloadJob";

export type PoolMode = "broadcast" | "create" | "edit";

type DownloadOutcome = Pick<PoolDownloadJob, "state" | "error" | "result">;

// A failed job may still have changed some targets. Keep only those pairs
// reserved. If a rollback report cannot be mapped, protect the submitted group.
function unrestoredTargets(job: DownloadOutcome, ids: readonly string[]) {
  const failures = job.result?.restore_failures;
  if (job.state === "completed" || failures == null) return [];
  if (!Array.isArray(failures)) return ids;
  const affected = new Set<string>();
  for (const failure of failures) {
    const id = failure?.workspace_id;
    if (typeof id !== "string" || !ids.includes(id)) return ids;
    affected.add(id);
  }
  return ids.filter((id) => affected.has(id));
}

type BuiltinSkillLanguage = "en" | "zh";
interface BuiltinImportSelection {
  skill_name: string;
  language: BuiltinSkillLanguage;
}

export interface BroadcastReview {
  title: string;
  conflicts: BroadcastConflict[];
  resolve: (skipped: Set<string> | null) => void;
}
type BroadcastConflict =
  | {
      skill_name: string;
      workspace_id: string;
      workspace_name: string;
      reason: "conflict";
    }
  | {
      skill_name: string;
      workspace_id: string;
      workspace_name: string;
      reason: "builtin_upgrade";
      current_version_text: string;
      source_version_text: string;
    }
  | {
      skill_name: string;
      workspace_id: string;
      workspace_name: string;
      reason: "language_switch";
      source_language: string;
      current_language: string;
    };

const BUILTIN_NOTICE_ACK_STORAGE_KEY = "qwenpaw.skill-pool.builtin-notice.ack";

function countAutomationAttentionItems(
  result: SkillAutomationResponse,
): number {
  return (
    (result.automation?.pool_failed?.length || 0) +
    (result.automation?.sync_failed?.length || 0)
  );
}

function haveSameTargets(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  const rightSet = new Set(right);
  return left.every((target) => rightSet.has(target));
}

function buildAutomationUpdate({
  builtin,
  previousAutoUpdate,
  autoUpdate,
  previousAutoSync,
  autoSync,
  previousTargets,
  targets,
}: {
  builtin: boolean;
  previousAutoUpdate: boolean;
  autoUpdate: boolean;
  previousAutoSync: boolean;
  autoSync: boolean;
  previousTargets: string[];
  targets: string[];
}): SkillAutomationUpdate | null {
  const autoUpdateChanged = builtin && autoUpdate !== previousAutoUpdate;
  const targetsChanged = !haveSameTargets(targets, previousTargets);
  const autoSyncChanged = autoSync !== previousAutoSync || targetsChanged;
  if (!autoUpdateChanged && !autoSyncChanged) return null;

  const update: SkillAutomationUpdate = {};
  if (autoUpdateChanged) update.auto_update = autoUpdate;
  if (autoSyncChanged) {
    update.auto_sync = { enabled: autoSync };
    if (autoSync || targetsChanged) {
      update.auto_sync.targets = targets.length ? targets : null;
    }
  }
  return update;
}

function readBuiltinNoticeAcknowledgement(): string {
  if (typeof window === "undefined") return "";
  try {
    return localStorage.getItem(BUILTIN_NOTICE_ACK_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function writeBuiltinNoticeAcknowledgement(fingerprint: string): void {
  if (typeof window === "undefined" || !fingerprint) return;
  try {
    localStorage.setItem(BUILTIN_NOTICE_ACK_STORAGE_KEY, fingerprint);
  } catch {
    // Ignore storage failures and fall back to in-memory state.
  }
}

export function useSkillPool() {
  const { t, i18n } = useTranslation();
  const [downloadState, setDownloadState] = useState<PoolDownloadState | null>(
    null,
  );
  const downloadHandleRef = useRef<PoolDownloadHandle | null>(null);
  // A batch is several jobs in a row. Cancelling between them leaves no
  // handle to cancel, so the flag is what stops the next job from starting.
  const downloadBatchCancelledRef = useRef(false);
  const [skills, setSkills] = useState<PoolSkillSpec[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspaceSkillSummary[]>([]);
  const [builtinNotice, setBuiltinNotice] =
    useState<BuiltinUpdateNotice | null>(null);
  const [builtinNoticeAck, setBuiltinNoticeAck] = useState<string>(() =>
    readBuiltinNoticeAcknowledgement(),
  );
  const [loadFailed, setLoadFailed] = useState(false);
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState<PoolMode | null>(null);
  const [activeSkill, setActiveSkill] = useState<PoolSkillDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailSkillName, setDetailSkillName] = useState("");
  const [saving, setSaving] = useState(false);
  const [automationPendingSkills, setAutomationPendingSkills] = useState<
    Set<string>
  >(new Set());
  const detailRequestIdRef = useRef(0);
  const [broadcastInitialNames, setBroadcastInitialNames] = useState<string[]>(
    [],
  );
  const [configText, setConfigText] = useState("{}");
  const [builtinAutoUpdateEnabled, setBuiltinAutoUpdateEnabled] =
    useState(false);
  const [autoSyncEnabled, setAutoSyncEnabled] = useState(false);
  const [autoSyncTargets, setAutoSyncTargets] = useState<string[]>([]);
  const zipInputRef = useRef<HTMLInputElement>(null);
  const [importBuiltinModalOpen, setImportBuiltinModalOpen] = useState(false);
  const [builtinSources, setBuiltinSources] = useState<BuiltinImportSpec[]>([]);
  const [importBuiltinLoading, setImportBuiltinLoading] = useState(false);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const { showConflictRenameModal, conflictRenameModal } =
    useConflictRenameModal();
  const { message } = useAppMessage();
  const [selectedPoolSkills, setSelectedPoolSkills] = useState<Set<string>>(
    new Set(),
  );
  const batch = useBatchGate();
  const [review, setReview] = useState<BroadcastReview | null>(null);
  const [retry, setRetry] = useState<ReturnType<typeof remainingPlan> | null>(
    null,
  );
  const resetDelivery = () => setRetry(null);
  const catalogRevision = useRef(0);
  const acceptCatalog = useCallback((items: PoolSkillSpec[]) => {
    catalogRevision.current++;
    setSkills(items);
    const available = new Set(items.map((item) => item.name));
    setSelectedPoolSkills(
      (prev) => new Set([...prev].filter((n) => available.has(n))),
    );
  }, []);
  const [batchModeEnabled, setBatchModeEnabled] = useState(false);

  const [filterOpen, setFilterOpen] = useState(false);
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
  } = useCollection(skills, true);

  const builtinLanguage: BuiltinSkillLanguage = i18n.language?.startsWith("zh")
    ? "zh"
    : "en";

  const sortedSkills = useMemo(
    () =>
      filteredSkills
        .slice()
        .sort(
          (a, b) =>
            groups.indexOf(skillGroup(a)) - groups.indexOf(skillGroup(b)) ||
            a.name.localeCompare(b.name),
        ),
    [filteredSkills],
  );
  const hasUnseenBuiltinNotice = useMemo(
    () =>
      Boolean(
        builtinNotice?.has_updates &&
          builtinNotice.fingerprint &&
          builtinNotice.fingerprint !== builtinNoticeAck,
      ),
    [builtinNotice, builtinNoticeAck],
  );
  const builtinNoticeTotal = builtinNotice?.total_changes || 0;
  const hasBuiltinVersionUpdates = [
    ...(builtinNotice?.added || []),
    ...(builtinNotice?.updated || []),
  ].some((skill) => skill.status === "outdated");

  const confirmOverwrite = useCallback(
    (
      title: string,
      okText: string,
      content: ReactNode,
      danger = true,
      opener?: HTMLButtonElement,
    ) =>
      new Promise<boolean>((resolve) => {
        let cancelled = false;
        Modal.confirm({
          title,
          content,
          okText,
          afterClose: () => {
            if (!opener) return;
            // Escape can deliver onCancel after afterClose. Wait for the batch gate to release.
            requestAnimationFrame(() => {
              if (
                cancelled &&
                opener.isConnected &&
                document.activeElement === document.body &&
                !opener.closest("[inert]")
              ) {
                opener.focus({ preventScroll: true });
              }
            });
          },
          okButtonProps: { danger },
          autoFocusButton: "cancel",
          cancelText: t("common.cancel"),
          onOk: () => resolve(true),
          onCancel: () => {
            cancelled = true;
            resolve(false);
          },
        });
      }),
    [t],
  );

  const togglePoolSelect = (name: string) => {
    if (selectedPoolSkills.size === 1 && selectedPoolSkills.has(name))
      resetDelivery();
    setBatchModeEnabled(false);
    setSelectedPoolSkills((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const clearPoolSelection = () => {
    resetDelivery();
    setSelectedPoolSkills(new Set());
    setBatchModeEnabled(false);
  };

  const toggleBatchMode = () => {
    if (batchModeEnabled || selectedPoolSkills.size) {
      clearPoolSelection();
    } else {
      setBatchModeEnabled(true);
    }
  };

  const selectAllPool = () =>
    setSelectedPoolSkills(
      (prev) => new Set([...prev, ...filteredSkills.map((s) => s.name)]),
    );

  // Form state for create/edit drawer
  const [form] = Form.useForm();
  const [drawerContent, setDrawerContent] = useState("");
  const [showMarkdown, setShowMarkdown] = useState(true);

  // Use ref to cache data and avoid unnecessary reloads
  const dataLoadedRef = useRef(false);

  const markBuiltinNoticeSeen = useCallback(
    (fingerprint?: string) => {
      const nextFingerprint = String(
        fingerprint || builtinNotice?.fingerprint || "",
      ).trim();
      if (!nextFingerprint) return;
      writeBuiltinNoticeAcknowledgement(nextFingerprint);
      setBuiltinNoticeAck(nextFingerprint);
    },
    [builtinNotice],
  );

  const loadData = useCallback(
    async (forceReload = false) => {
      if (dataLoadedRef.current && !forceReload) return;

      setLoading(true);
      try {
        const [poolSkills, workspaceSummaries, notice] = await Promise.all([
          api.listSkillPoolSkills(),
          api.listSkillWorkspaces(),
          api.getPoolBuiltinNotice(),
        ]);
        setLoadFailed(false);
        acceptCatalog(poolSkills);
        setWorkspaces(workspaceSummaries);
        setBuiltinNotice(notice);
        dataLoadedRef.current = true;
      } catch {
        setLoadFailed(true);
      } finally {
        setLoading(false);
      }
    },
    [acceptCatalog],
  );

  const handleRefresh = useCallback(async () => {
    setLoading(true);
    try {
      invalidateSkillCache({ pool: true, workspaces: true });
      // Refresh runs Pool automation. Read the notice only after it completes
      // so an auto-updated builtin cannot briefly leave a stale red dot.
      const poolSkills = await api.refreshSkillPool();
      const [workspaceSummaries, notice] = await Promise.all([
        api.listSkillWorkspaces(),
        api.getPoolBuiltinNotice(),
      ]);
      setLoadFailed(false);
      acceptCatalog(poolSkills);
      setWorkspaces(workspaceSummaries);
      setBuiltinNotice(notice);
      dataLoadedRef.current = true;
    } catch (error) {
      message.error(
        error instanceof Error ? error.message : "Failed to refresh",
      );
    } finally {
      setLoading(false);
    }
  }, [message, acceptCatalog]);

  useEffect(() => {
    const revision = catalogRevision;
    void loadData();
    return () => {
      revision.current++;
    };
  }, [loadData]);

  const closeModal = () => {
    detailRequestIdRef.current += 1;
    setMode(null);
    setActiveSkill(null);
    setDetailLoading(false);
    setDetailSkillName("");
    setBroadcastInitialNames([]);
    setConfigText("{}");
  };

  const openCreate = () => {
    detailRequestIdRef.current += 1;
    setMode("create");
    setActiveSkill(null);
    setDetailLoading(false);
    setDetailSkillName("");
    setDrawerContent("");
    setConfigText("{}");
    setBuiltinAutoUpdateEnabled(false);
    setAutoSyncEnabled(false);
    setAutoSyncTargets([]);
    form.resetFields();
    form.setFieldsValue({
      name: "",
      content: "",
      tags: [],
    });
  };

  const openBroadcast = (skill?: PoolSkillSpec) => {
    resetDelivery();
    setMode("broadcast");
    setBroadcastInitialNames(skill ? [skill.name] : []);
  };

  const openBatchBroadcast = () => {
    if (loading || loadFailed) return;
    const names = skills
      .filter((s) => selectedPoolSkills.has(s.name))
      .map((s) => s.name);
    if (!names.length) return;
    const remaining = retry?.names.filter((n) => names.includes(n));
    if (!remaining?.length) resetDelivery();
    setBroadcastInitialNames(remaining?.length ? remaining : names);
    setMode("broadcast");
  };

  const openImportBuiltin = async () => {
    try {
      setImportBuiltinLoading(true);
      const [sources, notice] = await Promise.all([
        api.listPoolBuiltinSources(),
        api.getPoolBuiltinNotice(),
      ]);
      setBuiltinSources(sources);
      setBuiltinNotice(notice);
      setImportBuiltinModalOpen(true);
      if (notice.has_updates && notice.fingerprint) {
        markBuiltinNoticeSeen(notice.fingerprint);
      }
    } catch (error) {
      message.error(
        error instanceof Error
          ? error.message
          : t("skillPool.importBuiltinFailed"),
      );
    } finally {
      setImportBuiltinLoading(false);
    }
  };

  const closeImportBuiltin = () => {
    if (importBuiltinLoading) return;
    setImportBuiltinModalOpen(false);
  };

  const closeImportModal = () => {
    if (importing) return;
    setImportModalOpen(false);
  };

  const getBuiltinImportStatusLabel = useCallback(
    (status?: string, language?: string) => {
      switch (status) {
        case "outdated":
          return t("skillPool.importStatusOutdated");
        case "language_switch":
          return t("skillPool.importStatusLanguageSwitchTo", {
            language:
              language === "zh" ? t("skillPool.langZh") : t("skillPool.langEn"),
          });
        case "conflict":
          return t("skillPool.importStatusConflict");
        default:
          return "";
      }
    },
    [t],
  );

  const openEdit = useCallback(
    async (skill: PoolSkillSpec) => {
      const requestId = detailRequestIdRef.current + 1;
      detailRequestIdRef.current = requestId;
      setMode("edit");
      setActiveSkill(null);
      setDetailSkillName(skill.name);
      setDetailLoading(true);
      form.resetFields();
      try {
        const detail = await api.getPoolSkill(skill.name);
        if (detailRequestIdRef.current !== requestId) return;
        setActiveSkill(detail);
        setDrawerContent(detail.content);
        setConfigText(JSON.stringify(detail.config || {}, null, 2));
        setBuiltinAutoUpdateEnabled(Boolean(detail.auto_update));
        setAutoSyncEnabled(Boolean(detail.auto_sync));
        setAutoSyncTargets(detail.auto_sync_targets ?? []);
        form.setFieldsValue({
          name: detail.name,
          content: detail.content,
          tags: detail.tags || [],
        });
      } catch (error) {
        if (detailRequestIdRef.current !== requestId) return;
        message.error(
          error instanceof Error ? error.message : t("skills.loadFailed"),
        );
        setMode(null);
        setDetailSkillName("");
      } finally {
        if (detailRequestIdRef.current === requestId) {
          setDetailLoading(false);
        }
      }
    },
    [form, message, t],
  );

  const closeDrawer = useCallback(() => {
    detailRequestIdRef.current += 1;
    setMode(null);
    setActiveSkill(null);
    setDetailLoading(false);
    setDetailSkillName("");
  }, []);

  const handleDrawerContentChange = (content: string) => {
    setDrawerContent(content);
    form.setFieldsValue({ content });
  };

  const validateFrontmatter = useCallback(
    (_: unknown, value: string) => {
      const content = drawerContent || value;
      if (!content || !content.trim()) {
        return Promise.reject(new Error(t("skills.pleaseInputContent")));
      }
      const fm = parseFrontmatter(content);
      if (!fm) {
        return Promise.reject(new Error(t("skills.frontmatterRequired")));
      }
      if (!fm.name) {
        return Promise.reject(new Error(t("skills.frontmatterNameRequired")));
      }
      if (!fm.description) {
        return Promise.reject(
          new Error(t("skills.frontmatterDescriptionRequired")),
        );
      }
      return Promise.resolve();
    },
    [drawerContent, t],
  );

  const runPoolDownload = async (
    payload: SkillPoolDownloadRequest,
  ): Promise<DownloadOutcome> => {
    const handle = startPoolDownloadJob(payload, {
      onState: setDownloadState,
    });
    downloadHandleRef.current = handle;
    try {
      return await handle.done;
    } catch (error) {
      if (!(error instanceof PoolDownloadStartRejected)) throw error;
      // The whole group was rejected. Release only its pairs through the
      // normal failed-delivery path. An unknown receipt stays locked.
      return { state: "failed", error: null, result: null };
    } finally {
      downloadHandleRef.current = null;
      setDownloadState(null);
    }
  };

  const cancelDownload = useCallback(() => {
    // Set this first: the batch may be between two groups, in which case
    // there is no handle but the loop still has to stop before starting the
    // next one.
    downloadBatchCancelledRef.current = true;
    const handle = downloadHandleRef.current;
    if (!handle) return;
    void handle.cancel().catch((error) => {
      message.error(
        error instanceof Error ? error.message : t("skillPool.cancelFailed"),
      );
    });
  }, [message, t]);

  // The single cleanup for a batch that stopped before finishing: a job
  // that failed or was cancelled, or a cancel that landed between groups
  // when there was no handle left to stop.
  const handleDownloadStopped = async (
    job: DownloadOutcome,
    unconfirmed?: string,
  ) => {
    closeModal();
    invalidateSkillCache({ pool: true, workspaces: true });
    await loadData(true);
    if (unconfirmed) {
      message.warning(`${t("skillPool.unconfirmedDelivery")} ${unconfirmed}`);
    } else if (job.state === "cancelled") {
      message.warning(t("skills.importCancelled"));
      return;
    }
    // A rejected install keeps its scanner findings in `result`; show the
    // same modal the blocking endpoint's 422 produces.
    if (job.result?.type === "security_scan_failed") {
      showScanErrorModal(job.result as unknown as SecurityScanErrorResponse, t);
      return;
    }
    if (!unconfirmed)
      message.error(job.error || t("skillPool.broadcastFailed"));
  };

  const handleBroadcast = async (
    broadcastSkillNames: string[],
    targetWorkspaceIds: string[],
  ) => {
    const revision = catalogRevision.current;
    if (loading || loadFailed) return;
    const excluded = new Set(retry?.excluded);
    for (const key of unconfirmedDeliveries) excluded.add(key);
    const plan = broadcastPlan(
      broadcastSkillNames,
      targetWorkspaceIds,
      excluded,
    );
    if (!plan.length) return;
    let pending: typeof plan = [];
    const rememberRemaining = () => {
      const next = remainingPlan(pending, excluded, targetWorkspaceIds);
      setRetry(next);
      // The modal can replace the page selection. Retain unrelated page
      // selections, but reopen only the reviewed outstanding pairs.
      setSelectedPoolSkills((prev) => new Set([...prev, ...next.names]));
    };
    downloadBatchCancelledRef.current = false;
    try {
      const conflicts: BroadcastConflict[] = [];
      for (const skillName of new Set(plan.map((pair) => pair.name))) {
        const ids = plan
          .filter((pair) => pair.name === skillName)
          .map((pair) => pair.id);
        try {
          await api.downloadSkillPoolSkill({
            skill_name: skillName,
            targets: ids.map((workspace_id) => ({
              workspace_id,
            })),
            preview_only: true,
          });
        } catch (error) {
          if (handleScanError(error, t)) return;
          const detail = parseErrorDetail(error);
          const returnedConflicts = Array.isArray(detail?.conflicts)
            ? detail.conflicts
            : [];
          if (!returnedConflicts.length) {
            throw error;
          }
          if (
            returnedConflicts.some(
              (c) =>
                !ids.includes(c.workspace_id || "") ||
                (c.skill_name && c.skill_name !== skillName),
            )
          )
            throw error;
          conflicts.push(
            ...returnedConflicts.map((conflict): BroadcastConflict => {
              const base = {
                skill_name: conflict.skill_name || skillName,
                workspace_id: conflict.workspace_id || "",
                workspace_name:
                  conflict.workspace_name ||
                  getAgentDisplayName(
                    {
                      id: conflict.workspace_id || "",
                      name:
                        workspaces.find(
                          (workspace) =>
                            workspace.agent_id === conflict.workspace_id,
                        )?.agent_name ?? "",
                    },
                    t,
                  ),
              };
              if (conflict.reason === "builtin_upgrade") {
                return {
                  ...base,
                  reason: "builtin_upgrade" as const,
                  current_version_text: conflict.current_version_text || "",
                  source_version_text: conflict.source_version_text || "",
                };
              }
              if (conflict.reason === "language_switch") {
                return {
                  ...base,
                  reason: "language_switch" as const,
                  source_language: conflict.source_language || "",
                  current_language: conflict.current_language || "",
                };
              }
              return { ...base, reason: "conflict" as const };
            }),
          );
        }
      }
      if (conflicts.length > 0) {
        const allBuiltinUpgrades = conflicts.every(
          (conflict) => conflict.reason === "builtin_upgrade",
        );
        const allLanguageSwitch = conflicts.every(
          (conflict) => conflict.reason === "language_switch",
        );
        const title = allBuiltinUpgrades
          ? t("skills.builtinUpgradeTitle")
          : allLanguageSwitch
          ? t("skills.languageSwitchTitle")
          : t("skillPool.overwriteConfirm");
        const skipped = await new Promise<Set<string> | null>((resolve) => {
          setReview({ title, conflicts, resolve });
        });
        setReview(null);
        if (!skipped) return;
        for (const key of skipped) excluded.add(key);
      }
      if (catalogRevision.current !== revision) return;
      pending = broadcastPlan(
        broadcastSkillNames,
        targetWorkspaceIds,
        excluded,
      );
      if (!pending.length) return;
      for (const skillName of new Set(pending.map((pair) => pair.name))) {
        const ids = pending
          .filter((pair) => pair.name === skillName)
          .map((pair) => pair.id);
        const overwriteTargetIds = new Set(
          conflicts
            .filter(
              (conflict) =>
                conflict.skill_name === skillName &&
                ids.includes(conflict.workspace_id),
            )
            .map((conflict) => conflict.workspace_id)
            .filter((workspaceId): workspaceId is string =>
              Boolean(workspaceId),
            ),
        );
        const cleanTargetIds = ids.filter(
          (workspaceId) => !overwriteTargetIds.has(workspaceId),
        );

        // Normal installs first, then the confirmed overwrites. Each group is
        // checked just before it starts: a cancel that lands while the
        // previous group ran skips the rest, while a batch whose last group
        // already finished still reaches the success path below — everything
        // it promised was installed.
        const groups = [
          { workspaceIds: cleanTargetIds, overwrite: false },
          {
            workspaceIds: Array.from(overwriteTargetIds),
            overwrite: true,
          },
        ] as const;

        for (const group of groups) {
          if (group.workspaceIds.length === 0) continue;
          // There is no handle between groups, so only this flag can stop
          // the next one from starting.
          if (downloadBatchCancelledRef.current) {
            rememberRemaining();
            await handleDownloadStopped({
              state: "cancelled",
              error: null,
              result: null,
            });
            return;
          }
          const keys = group.workspaceIds.map((id) => pairKey(skillName, id));
          if (keys.some((key) => unconfirmedDeliveries.has(key)))
            throw new Error(t("skillPool.unconfirmedDelivery"));
          keys.forEach((key) => unconfirmedDeliveries.add(key));
          const job = await runPoolDownload({
            skill_name: skillName,
            targets: group.workspaceIds.map((workspace_id) => ({
              workspace_id,
            })),
            ...(group.overwrite ? { overwrite: true } : {}),
          });
          const unrestored = unrestoredTargets(job, group.workspaceIds);
          const held = new Set(unrestored.map((id) => pairKey(skillName, id)));
          for (const key of keys) {
            if (!held.has(key)) unconfirmedDeliveries.delete(key);
          }
          if (job.state !== "completed") {
            // Skills installed before the stop stay installed: only work
            // that had not started yet is skipped, so a cancelled batch
            // never undoes completed work.
            pending = pending.filter((pair) => !held.has(pair.key));
            rememberRemaining();
            await handleDownloadStopped(
              job,
              unrestored.length
                ? `${skillName} → ${unrestored.join(", ")}`
                : undefined,
            );
            return;
          }
          keys.forEach((key) => excluded.add(key));
          if (ids.every((id) => excluded.has(pairKey(skillName, id)))) {
            setSelectedPoolSkills((prev) => {
              const next = new Set(prev);
              next.delete(skillName);
              return next;
            });
          }
        }
      }
      resetDelivery();
      pending = [];
      message.success(t("skillPool.broadcastSuccess"));
      closeModal();
      invalidateSkillCache({ pool: true, workspaces: true });
      await loadData(true);
      for (const skillName of broadcastSkillNames) {
        await checkScanWarnings(
          skillName,
          api.getBlockedHistory,
          api.getSkillScanner,
          t,
        );
      }
    } catch (error) {
      if (pending.length) {
        rememberRemaining();
        closeModal();
        message.warning(t("skillPool.unconfirmedDelivery"));
        invalidateSkillCache({ pool: true, workspaces: true });
        await loadData(true);
      }
      if (!handleScanError(error, t)) {
        message.error(
          error instanceof Error
            ? error.message
            : t("skillPool.broadcastFailed"),
        );
      }
    }
  };

  const handleImportBuiltins = async (
    selections: BuiltinImportSelection[],
    overwriteConflicts: boolean = false,
  ) => {
    if (selections.length === 0) return;
    try {
      setImportBuiltinLoading(true);
      const result = await api.importSelectedPoolBuiltins({
        imports: selections,
        overwrite_conflicts: overwriteConflicts,
      });
      const imported = Array.isArray(result.imported) ? result.imported : [];
      const updated = Array.isArray(result.updated) ? result.updated : [];
      const unchanged = Array.isArray(result.unchanged) ? result.unchanged : [];

      if (!imported.length && !updated.length && unchanged.length) {
        message.info(t("skillPool.importBuiltinNoChanges"));
        closeImportBuiltin();
        return;
      }

      if (imported.length || updated.length) {
        message.success(
          t("skillPool.importBuiltinSuccess", {
            names: [...imported, ...updated].join(", "),
          }),
        );
      }
      closeImportBuiltin();
      invalidateSkillCache({ pool: true, workspaces: true });
      await loadData(true);
    } catch (error) {
      const detail = parseErrorDetail(error);
      const conflicts = Array.isArray(detail?.conflicts)
        ? detail.conflicts
        : [];
      if (conflicts.length && !overwriteConflicts) {
        Modal.confirm({
          title: t("skillPool.importBuiltinConflictTitle"),
          content: (
            <div style={{ display: "grid", gap: 8 }}>
              <div>{t("skillPool.importBuiltinConflictContent")}</div>
              {conflicts.map((item) => (
                <div key={`${item.skill_name}-${item.language || "en"}`}>
                  <strong>{item.skill_name}</strong>
                  {"  "}
                  {getBuiltinImportStatusLabel(item.status, item.language)}
                  {item.status !== "language_switch" ? (
                    <>
                      {"  "}
                      {t("skillPool.currentVersion")}:{" "}
                      {item.current_version_text || "-"}
                      {"  ->  "}
                      {t("skillPool.sourceVersion")}:{" "}
                      {item.source_version_text || "-"}
                    </>
                  ) : null}
                </div>
              ))}
            </div>
          ),
          okText: t("confirmation.useSourceVersion"),
          okButtonProps: { danger: true },
          autoFocusButton: "cancel",
          cancelText: t("common.cancel"),
          onOk: async () => {
            await handleImportBuiltins(selections, true);
          },
        });
        return;
      }
      message.error(
        error instanceof Error
          ? error.message
          : t("skillPool.importBuiltinFailed"),
      );
    } finally {
      setImportBuiltinLoading(false);
    }
  };

  const updateBuiltin = async (
    skill: PoolSkillSpec,
    opener?: HTMLButtonElement,
  ) => {
    if (
      loading ||
      loadFailed ||
      !isSkillBuiltin(skill.source) ||
      skill.sync_status !== "outdated" ||
      automationPendingSkills.has(skill.name)
    )
      return;
    // Older servers ignore only_if_newer. Keep their existing import flow.
    if (!skill.latest_version_text) return openImportBuiltin();
    const revision = catalogRevision.current;
    const confirmed = await confirmOverwrite(
      t("skillPool.updateNow") + " · " + skill.name,
      t("skillPool.updateNow"),
      <>
        <p>
          {skill.version_text || "—"} → {skill.latest_version_text}
        </p>
        <p>{t("skillPool.updateImpact")}</p>
      </>,
      false,
      opener,
    );
    if (!confirmed || revision !== catalogRevision.current) return;
    try {
      const updated = await api.updatePoolBuiltin(skill.name, "", true);
      if (Object.keys(updated).length)
        message.success(t("skillPool.updateSuccess"));
      else message.warning(t("skillPool.updateSkipped"));
    } catch (error) {
      message.error(
        error instanceof Error ? error.message : t("skillPool.updateFailed"),
      );
    } finally {
      invalidateSkillCache({ pool: true, workspaces: true });
      await loadData(true);
    }
  };
  const handleBuiltinLanguageSwitch = useCallback(
    async (skill: PoolSkillDetail, language: string) => {
      const normalized = language === "zh" ? "zh" : "en";
      if (skill.builtin_language === normalized) return;
      const confirmed = await confirmOverwrite(
        t("skillPool.builtinLanguageChangeTitle"),
        t("confirmation.changeSkillLanguage"),
        t("skillPool.builtinLanguageChangeContent", {
          name: skill.name,
          language:
            normalized === "zh" ? t("skillPool.langZh") : t("skillPool.langEn"),
        }),
      );
      if (!confirmed) return;
      try {
        await api.updatePoolBuiltin(skill.name, normalized);
        message.success(
          t("skillPool.builtinLanguageChangeSuccess", {
            name: skill.name,
            language:
              normalized === "zh"
                ? t("skillPool.langZh")
                : t("skillPool.langEn"),
          }),
        );
        closeDrawer();
        invalidateSkillCache({ pool: true, workspaces: true });
        await loadData(true);
      } catch (error) {
        message.error(
          error instanceof Error
            ? error.message
            : t("skillPool.builtinLanguageChangeFailed"),
        );
      }
    },
    [closeDrawer, confirmOverwrite, loadData, message, t],
  );

  const handleAutomationQuickAction = useCallback(
    async (skill: PoolSkillSpec, setting: "auto_sync" | "auto_update") => {
      setAutomationPendingSkills((current) => new Set(current).add(skill.name));
      try {
        const enabled = !skill[setting];
        const response = await api.updatePoolSkillAutomation(
          skill.name,
          setting === "auto_update"
            ? { auto_update: enabled }
            : { auto_sync: { enabled } },
        );
        const issueCount = countAutomationAttentionItems(response);
        if (issueCount > 0) {
          message.warning(
            t("skillPool.automationNeedsAttention", { count: issueCount }),
          );
        } else {
          message.success(
            `${t(
              setting === "auto_update"
                ? "skillPool.builtinAutoUpdate"
                : "skillPool.autoSync",
            )}: ${t(enabled ? "common.enabled" : "common.disabled")}`,
          );
        }
        invalidateSkillCache({ pool: true, workspaces: true });
        await loadData(true);
      } catch (error) {
        message.error(
          error instanceof Error
            ? error.message
            : t("skillPool.automationFailed"),
        );
      } finally {
        setAutomationPendingSkills((current) => {
          const next = new Set(current);
          next.delete(skill.name);
          return next;
        });
      }
    },
    [loadData, message, t],
  );

  const handleSavePoolSkill = async () => {
    const values = await form.validateFields().catch(() => null);
    if (!values) return;

    const trimmedConfig = configText.trim();
    let parsedConfig: Record<string, unknown> = {};
    if (trimmedConfig && trimmedConfig !== "{}") {
      try {
        parsedConfig = JSON.parse(trimmedConfig);
      } catch {
        message.error(t("skills.configInvalidJson"));
        return;
      }
    }

    const skillName = (values.name || "").trim();
    const skillContent = drawerContent || values.content;

    if (!skillName || !skillContent.trim()) return;

    // A rename counts as a change: for Auto Sync skills it migrates every
    // agent that has it.
    // Skills without Auto Sync leave agent copies untouched, so no confirm.
    if (
      mode === "edit" &&
      activeSkill &&
      skillName !== activeSkill.name &&
      activeSkill.auto_sync
    ) {
      const oldName = activeSkill.name;
      const pinned =
        Array.isArray(activeSkill.auto_sync_targets) &&
        activeSkill.auto_sync_targets.length
          ? new Set(activeSkill.auto_sync_targets)
          : null;
      const affected = workspaces.filter(
        (ws) =>
          (ws.skill_names || []).includes(oldName) &&
          (!pinned || pinned.has(ws.agent_id)),
      );
      if (affected.length > 0) {
        const confirmed = await confirmOverwrite(
          t("skillPool.renameAffectsTitle"),
          t("confirmation.renameAndSync"),
          <div style={{ display: "grid", gap: 8 }}>
            <div>
              {t("skillPool.renameAffectsContent", {
                from: oldName,
                to: skillName,
                count: affected.length,
              })}
            </div>
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {affected.map((ws) => (
                <li key={ws.agent_id}>
                  {getAgentDisplayName(
                    { id: ws.agent_id, name: ws.agent_name ?? "" },
                    t,
                  )}
                </li>
              ))}
            </ul>
          </div>,
        );
        if (!confirmed) return;
      }
    }

    const persistPoolSkill = async (overwrite = false) => {
      let automationIssueCount = 0;
      const result =
        mode === "edit"
          ? await api.saveSkillPoolSkill({
              name: skillName,
              content: skillContent,
              source_name: activeSkill?.name,
              config: parsedConfig,
              overwrite,
            })
          : await api
              .createSkillPoolSkill({
                name: skillName,
                content: skillContent,
                config: parsedConfig,
              })
              .then((created) => ({
                success: true,
                mode: "edit" as const,
                name: created.name,
              }));
      const newTags = values.tags || [];
      const oldTags = (mode === "edit" ? activeSkill?.tags : []) || [];
      const tagsChanged = JSON.stringify(newTags) !== JSON.stringify(oldTags);
      if (tagsChanged) {
        await api.updatePoolSkillTags(result.name || skillName, newTags);
      }
      const finalName = result.name || skillName;
      const remainsBuiltin = Boolean(
        mode === "edit" &&
          activeSkill &&
          isSkillBuiltin(activeSkill.source) &&
          finalName === activeSkill.name &&
          skillContent === activeSkill.content,
      );
      const automationUpdate = buildAutomationUpdate({
        builtin: remainsBuiltin,
        previousAutoUpdate: Boolean(activeSkill?.auto_update),
        autoUpdate: builtinAutoUpdateEnabled,
        previousAutoSync:
          mode === "edit" ? Boolean(activeSkill?.auto_sync) : false,
        autoSync: autoSyncEnabled,
        previousTargets:
          (mode === "edit" ? activeSkill?.auto_sync_targets : []) ?? [],
        targets: autoSyncTargets,
      });

      if (automationUpdate) {
        const automationResult = await api.updatePoolSkillAutomation(
          finalName,
          automationUpdate,
        );
        automationIssueCount = countAutomationAttentionItems(automationResult);
      }
      if (result.mode === "noop" && !tagsChanged && !automationUpdate) {
        closeDrawer();
        return;
      }
      const savedAsNew =
        mode === "edit" && activeSkill && result.name !== activeSkill.name;
      if (automationIssueCount > 0) {
        message.warning(
          t("skillPool.automationNeedsAttention", {
            count: automationIssueCount,
          }),
        );
      } else {
        message.success(
          savedAsNew
            ? `${t("common.create")}: ${result.name}`
            : mode === "edit"
            ? t("common.save")
            : t("common.create"),
        );
      }
      closeDrawer();
      invalidateSkillCache({ pool: true, workspaces: true });
      await loadData(true);
      await checkScanWarnings(
        result.name || skillName,
        api.getBlockedHistory,
        api.getSkillScanner,
        t,
      );
    };

    setSaving(true);
    try {
      await persistPoolSkill();
    } catch (error) {
      if (handleScanError(error, t)) return;
      const detail = parseErrorDetail(error);
      if (mode === "edit" && detail?.reason === "conflict") {
        const confirmed = await confirmOverwrite(
          t("skillPool.overwriteConfirm"),
          t("confirmation.overwritePoolSkills"),
          <div style={{ display: "grid", gap: 8 }}>
            <div>{t("skills.overwriteExistingList")}</div>
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              <li>{skillName}</li>
            </ul>
          </div>,
        );
        if (!confirmed) return;
        try {
          await persistPoolSkill(true);
        } catch (retryError) {
          message.error(
            retryError instanceof Error
              ? retryError.message
              : t("common.save") + " failed",
          );
        }
        return;
      }
      if (detail?.suggested_name) {
        const renameMap = await showConflictRenameModal([
          {
            key: skillName,
            label: skillName,
            suggested_name: detail.suggested_name,
          },
        ]);
        if (renameMap) {
          const newName = Object.values(renameMap)[0];
          if (newName) {
            form.setFieldsValue({ name: newName });
            await handleSavePoolSkill();
          }
        }
        return;
      }
      message.error(
        error instanceof Error ? error.message : t("common.save") + " failed",
      );
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (skill: PoolSkillSpec) => {
    Modal.confirm({
      title: t("skillPool.deleteTitle", { name: skill.name }),
      content: skill.external
        ? t("skillPool.deleteExternalConfirm", {
            path: skill.external_path || skill.name,
          })
        : skill.source === "builtin"
        ? t("skillPool.deleteBuiltinConfirm")
        : t("skillPool.deleteConfirm"),
      okText: t("confirmation.deletePoolSkill"),
      autoFocusButton: "cancel",
      cancelText: t("common.cancel"),
      okType: "danger",
      onOk: async () => {
        await api.deleteSkillPoolSkill(skill.name);
        message.success(t("skillPool.deletedFromPool"));
        invalidateSkillCache({ pool: true });
        await loadData(true);
      },
    });
  };

  const handleZipImport = async (e: React.ChangeEvent<HTMLInputElement>) => {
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
      try {
        const result = await api.uploadSkillPoolZip(file, {
          rename_map: renameMap,
        });
        if (result.count > 0) {
          message.success(
            t("skillPool.imported", { names: result.imported.join(", ") }),
          );
        } else {
          message.info(t("skillPool.noNewImports"));
        }
        invalidateSkillCache({ pool: true });
        await loadData(true);
        if (result.count > 0 && Array.isArray(result.imported)) {
          for (const name of result.imported) {
            await checkScanWarnings(
              name,
              api.getBlockedHistory,
              api.getSkillScanner,
              t,
            );
          }
        }
        break;
      } catch (error) {
        const detail = parseErrorDetail(error);
        const conflicts = Array.isArray(detail?.conflicts)
          ? detail.conflicts
          : [];
        if (conflicts.length === 0) {
          if (handleScanError(error, t)) break;
          message.error(
            error instanceof Error
              ? error.message
              : t("skillPool.zipImportFailed"),
          );
          break;
        }
        const newRenames = await showConflictRenameModal(
          conflicts.map(
            (c: { skill_name?: string; suggested_name?: string }) => ({
              key: c.skill_name || "",
              label: c.skill_name || "",
              suggested_name: c.suggested_name || "",
            }),
          ),
        );
        if (!newRenames) break;
        renameMap = { ...renameMap, ...newRenames };
      }
    }
  };

  const handleConfirmImport = async (url: string, targetName?: string) => {
    try {
      setImporting(true);
      const result = await api.importPoolSkillFromHub({
        bundle_url: url,
        target_name: targetName,
      });
      message.success(`${t("common.create")}: ${result.name}`);
      closeImportModal();
      invalidateSkillCache({ pool: true });
      await loadData(true);
      await checkScanWarnings(
        result.name,
        api.getBlockedHistory,
        api.getSkillScanner,
        t,
      );
    } catch (error) {
      if (handleScanError(error, t)) return;
      const detail = parseErrorDetail(error);
      if (detail?.suggested_name) {
        const skillName = detail?.skill_name || "";
        const renameMap = await showConflictRenameModal([
          {
            key: skillName,
            label: skillName,
            suggested_name: String(detail.suggested_name),
          },
        ]);
        if (renameMap) {
          const newName = Object.values(renameMap)[0];
          if (newName) {
            await handleConfirmImport(url, newName);
          }
        }
        return;
      }
      message.error(
        error instanceof Error ? error.message : t("skills.uploadFailed"),
      );
    } finally {
      setImporting(false);
    }
  };

  const handleBatchDeletePool = async (restoreFocus?: () => void) => {
    const revision = catalogRevision.current;
    if (loading || loadFailed) return;
    const available = new Set(skills.map((s) => s.name));
    const names = Array.from(selectedPoolSkills).filter((n) =>
      available.has(n),
    );
    if (names.length === 0) return;
    const hasExternal = skills.some(
      (s) => selectedPoolSkills.has(s.name) && s.external,
    );
    const hidden = names.filter(
      (n) => !filteredSkills.some((s) => s.name === n),
    );
    const confirmed = await new Promise<boolean>((resolve) => {
      Modal.confirm({
        afterClose: restoreFocus,
        title: t("skillPool.batchDeleteTitle", { count: names.length }),
        content: (
          <>
            <SelectionReview
              names={names}
              hidden={hidden}
              owner={t("nav.skillPool")}
            />
            <p>{t("skillPool.deleteConfirm")}</p>{" "}
            {hasExternal && (
              <div style={{ color: "var(--app-error)" }}>
                {t("skillPool.deleteExternalBatchWarning")}
              </div>
            )}
          </>
        ),
        okText:
          t("confirmation.deleteSelectedSkills") + " (" + names.length + ")",
        okType: "danger",
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      });
    });
    if (
      !confirmed ||
      revision !== catalogRevision.current ||
      loadFailed ||
      loading
    )
      return;
    try {
      const { results } = await api.batchDeletePoolSkills(names);
      const failed = names.filter((n) => !results[n]?.success);
      if (failed.length > 0) {
        message.warning(
          t("skillPool.batchDeletePartial", {
            deleted: names.length - failed.length,
            failed: failed.length,
          }),
        );
      } else {
        message.success(
          t("skillPool.batchDeleteSuccess", { count: names.length }),
        );
      }
      setSelectedPoolSkills(
        (prev) =>
          new Set(
            [...prev].filter((n) => !names.includes(n) || !results[n]?.success),
          ),
      );
      setBatchModeEnabled(false);
      invalidateSkillCache({ pool: true });
      await loadData(true);
    } catch (error) {
      invalidateSkillCache({ pool: true });
      await loadData(true);
      message.error(
        error instanceof Error
          ? error.message
          : t("skillPool.batchDeleteFailed"),
      );
    }
  };

  return {
    loading,
    skills,
    sortedSkills,
    workspaces,
    mode,
    activeSkill,
    detailLoading,
    detailSkillName,
    saving,
    automationPendingSkills,
    broadcastInitialNames,
    review,
    excludedPairs: retry?.excluded,
    retryIds: retry?.ids,
    configText,
    zipInputRef,
    importBuiltinModalOpen,
    builtinSources,
    builtinLanguage,
    builtinNotice,
    builtinNoticeTotal,
    hasUnseenBuiltinNotice,
    hasBuiltinVersionUpdates,
    importBuiltinLoading,
    importModalOpen,
    importing,
    downloadState,
    loadFailed,
    retryLoad: () => loadData(true),
    selectedPoolSkills,
    deselectHidden: () => {
      const visible = new Set(filteredSkills.map((s) => s.name));
      setSelectedPoolSkills(
        (prev) => new Set([...prev].filter((n) => visible.has(n))),
      );
      setBatchModeEnabled(false);
    },
    batchModeEnabled: batchModeEnabled || selectedPoolSkills.size > 0,
    collection,
    viewMode,
    filterOpen,
    searchQuery,
    setSearchQuery,
    searchTags,
    setSearchTags,
    allTags,
    form,
    drawerContent,
    showMarkdown,
    conflictRenameModal,
    setImportModalOpen,
    setConfigText,
    builtinAutoUpdateEnabled,
    autoSyncEnabled,
    autoSyncTargets,
    setBuiltinAutoUpdateEnabled,
    setAutoSyncEnabled,
    setAutoSyncTargets,
    setShowMarkdown,
    setFilterOpen,
    setViewMode,
    handleRefresh,
    closeModal,
    openCreate,
    openBroadcast,
    openBatchBroadcast,
    openImportBuiltin,
    closeImportBuiltin,
    closeImportModal,
    openEdit,
    closeDrawer,
    handleDrawerContentChange,
    validateFrontmatter,
    handleBroadcast: batch.guard(handleBroadcast),
    cancelDownload,
    handleImportBuiltins,
    updateBuiltin: batch.guard(updateBuiltin),
    handleBuiltinLanguageSwitch,
    handleAutomationQuickAction,
    handleSavePoolSkill,
    handleDelete,
    handleZipImport,
    handleConfirmImport,
    batchBusy: batch.busy,
    handleBatchDeletePool: batch.guard(handleBatchDeletePool),
    togglePoolSelect,
    toggleBatchMode,
    selectAllPool,
    clearPoolSelection,
  };
}
