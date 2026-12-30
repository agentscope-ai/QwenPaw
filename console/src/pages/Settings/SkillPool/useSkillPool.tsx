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
import { useSkillFilter } from "../../Agent/Skills/useSkillFilter";
import { useUploadLimitStore } from "../../../stores/uploadLimitStore";
import {
  startPoolDownloadJob,
  type PoolDownloadHandle,
} from "../../../utils/skillPoolDownloadJob";

export type PoolMode = "broadcast" | "create" | "edit";

type BuiltinSkillLanguage = "en" | "zh";
interface BuiltinImportSelection {
  skill_name: string;
  language: BuiltinSkillLanguage;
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

// get_skill_mtime emits UTC ISO strings and omits the fraction at whole
// seconds. Compare fixed-width fractions so sub-millisecond updates survive.
function updatedSortKey(value?: string): string {
  if (!value || Number.isNaN(Date.parse(value))) return "";
  const utc = value.endsWith("Z") ? value : new Date(value).toISOString();
  const [seconds, fraction = ""] = utc.slice(0, -1).split(".");
  return seconds + "." + fraction.padEnd(6, "0");
}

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

const sortKey = "qwenpaw.skillPool.sort";
type SortOrder = "name-asc" | "name-desc" | "updated-asc" | "updated-desc";

function readSortOrder(): SortOrder {
  try {
    const value = localStorage.getItem(sortKey);
    if (
      value === "name-desc" ||
      value === "updated-asc" ||
      value === "updated-desc"
    )
      return value;
  } catch {
    // Storage can be blocked in an embedded console.
  }
  return "name-asc";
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
  const [batchModeEnabled, setBatchModeEnabled] = useState(false);
  const [viewMode, setViewMode] = useState<"card" | "list">("card");
  const [filterOpen, setFilterOpen] = useState(false);
  const {
    searchQuery,
    setSearchQuery,
    searchTags,
    setSearchTags,
    allTags,
    filteredSkills,
  } = useSkillFilter(skills);

  const builtinLanguage: BuiltinSkillLanguage = i18n.language?.startsWith("zh")
    ? "zh"
    : "en";

  const [sortOrder, setOrder] = useState<SortOrder>(readSortOrder);
  const setSortOrder = (value: SortOrder) => {
    setOrder(value);
    try {
      localStorage.setItem(sortKey, value);
    } catch {
      // Keep the current view usable without persistence.
    }
  };
  const sortedSkills = useMemo(() => {
    const direction = sortOrder.endsWith("-desc") ? -1 : 1;
    if (sortOrder.startsWith("name-")) {
      return filteredSkills
        .slice()
        .sort((a, b) => direction * a.name.localeCompare(b.name));
    }

    return filteredSkills
      .map((skill) => ({
        skill,
        timestamp: updatedSortKey(skill.last_updated),
      }))
      .sort((a, b) => {
        if (a.timestamp === b.timestamp) {
          return a.skill.name.localeCompare(b.skill.name);
        }
        if (!a.timestamp) return 1;
        if (!b.timestamp) return -1;
        return direction * (a.timestamp < b.timestamp ? -1 : 1);
      })
      .map(({ skill }) => skill);
  }, [filteredSkills, sortOrder]);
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
    (title: string, okText: string, content: ReactNode) =>
      new Promise<boolean>((resolve) => {
        Modal.confirm({
          title,
          content,
          okText,
          okButtonProps: { danger: true },
          autoFocusButton: "cancel",
          cancelText: t("common.cancel"),
          onOk: () => resolve(true),
          onCancel: () => resolve(false),
        });
      }),
    [t],
  );

  const togglePoolSelect = (name: string) => {
    setSelectedPoolSkills((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const clearPoolSelection = () => {
    setSelectedPoolSkills(new Set());
    setBatchModeEnabled(false);
  };

  const toggleBatchMode = () => {
    if (batchModeEnabled) {
      clearPoolSelection();
    } else {
      setBatchModeEnabled(true);
    }
  };

  const selectAllPool = () =>
    setSelectedPoolSkills(new Set(filteredSkills.map((s) => s.name)));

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
        setSkills(poolSkills);
        setWorkspaces(workspaceSummaries);
        setBuiltinNotice(notice);
        dataLoadedRef.current = true;
      } catch (error) {
        message.error(
          error instanceof Error ? error.message : "Failed to load skill pool",
        );
      } finally {
        setLoading(false);
      }
    },
    [message],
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
      setSkills(poolSkills);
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
  }, [message]);

  useEffect(() => {
    void loadData();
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
    setMode("broadcast");
    setBroadcastInitialNames(skill ? [skill.name] : []);
  };

  const openBatchBroadcast = () => {
    if (selectedPoolSkills.size === 0) return;
    setBroadcastInitialNames(Array.from(selectedPoolSkills));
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
  ): Promise<PoolDownloadJob> => {
    const handle = startPoolDownloadJob(payload, {
      onState: setDownloadState,
    });
    downloadHandleRef.current = handle;
    try {
      return await handle.done;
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
    job: Pick<PoolDownloadJob, "state" | "error" | "result">,
  ) => {
    closeModal();
    invalidateSkillCache({ pool: true, workspaces: true });
    await loadData(true);
    if (job.state === "cancelled") {
      message.warning(t("skills.importCancelled"));
      return;
    }
    // A rejected install keeps its scanner findings in `result`; show the
    // same modal the blocking endpoint's 422 produces.
    if (job.result?.type === "security_scan_failed") {
      showScanErrorModal(job.result as unknown as SecurityScanErrorResponse, t);
      return;
    }
    message.error(job.error || t("skillPool.broadcastFailed"));
  };

  const handleBroadcast = async (
    broadcastSkillNames: string[],
    targetWorkspaceIds: string[],
  ) => {
    downloadBatchCancelledRef.current = false;
    try {
      const conflicts: BroadcastConflict[] = [];
      for (const skillName of broadcastSkillNames) {
        try {
          await api.downloadSkillPoolSkill({
            skill_name: skillName,
            targets: targetWorkspaceIds.map((workspace_id) => ({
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
        const subtitle = allBuiltinUpgrades
          ? t("skillPool.builtinOverwriteTargetsContent")
          : allLanguageSwitch
          ? t("skills.languageSwitchContent")
          : t("skillPool.overwriteTargetsContent");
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
              <div
                key={`${conflict.skill_name}-${conflict.workspace_id || ""}`}
              >
                <strong>{conflict.skill_name}</strong>
                {"  "}
                <span>{conflict.workspace_name}</span>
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
      for (const skillName of broadcastSkillNames) {
        const overwriteTargetIds = new Set(
          conflicts
            .filter((conflict) => conflict.skill_name === skillName)
            .map((conflict) => conflict.workspace_id)
            .filter((workspaceId): workspaceId is string =>
              Boolean(workspaceId),
            ),
        );
        const cleanTargetIds = targetWorkspaceIds.filter(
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
            await handleDownloadStopped({
              state: "cancelled",
              error: null,
              result: null,
            });
            return;
          }
          const job = await runPoolDownload({
            skill_name: skillName,
            targets: group.workspaceIds.map((workspace_id) => ({
              workspace_id,
            })),
            ...(group.overwrite ? { overwrite: true } : {}),
          });
          if (job.state !== "completed") {
            // Skills installed before the stop stay installed: only work
            // that had not started yet is skipped, so a cancelled batch
            // never undoes completed work.
            await handleDownloadStopped(job);
            return;
          }
        }
      }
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

  const handleBatchDeletePool = async () => {
    const names = Array.from(selectedPoolSkills);
    if (names.length === 0) return;
    const hasExternal = skills.some(
      (s) => selectedPoolSkills.has(s.name) && s.external,
    );
    const confirmed = await new Promise<boolean>((resolve) => {
      Modal.confirm({
        title: t("skillPool.batchDeleteTitle", { count: names.length }),
        content: (
          <>
            <ul style={{ margin: "8px 0", paddingLeft: 20 }}>
              {names.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
            {hasExternal && (
              <div style={{ color: "var(--app-error)" }}>
                {t("skillPool.deleteExternalBatchWarning")}
              </div>
            )}
          </>
        ),
        okText: t("confirmation.deleteSelectedSkills"),
        okType: "danger",
        autoFocusButton: "cancel",
        cancelText: t("common.cancel"),
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      });
    });
    if (!confirmed) return;
    try {
      const { results } = await api.batchDeletePoolSkills(names);
      const failed = Object.entries(results).filter(([, r]) => !r.success);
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
      clearPoolSelection();
      invalidateSkillCache({ pool: true });
      await loadData(true);
    } catch (error) {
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
    sortOrder,
    setSortOrder,
    workspaces,
    mode,
    activeSkill,
    detailLoading,
    detailSkillName,
    saving,
    automationPendingSkills,
    broadcastInitialNames,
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
    selectedPoolSkills,
    batchModeEnabled,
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
    handleBroadcast,
    cancelDownload,
    handleImportBuiltins,
    handleBuiltinLanguageSwitch,
    handleAutomationQuickAction,
    handleSavePoolSkill,
    handleDelete,
    handleZipImport,
    handleConfirmImport,
    handleBatchDeletePool,
    togglePoolSelect,
    toggleBatchMode,
    selectAllPool,
    clearPoolSelection,
  };
}
