import {
  broadcastPlan,
  pairKey,
  unconfirmedDeliveries,
} from "../broadcastPlan";
import type { BroadcastReview } from "../useSkillPool";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { useEffect, useMemo, useState } from "react";
import { Button, Select, Tooltip, Input } from "@agentscope-ai/design";
import NumberFlow from "@number-flow/react";
import { ArrowRight, Search, Check as CheckOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import type {
  PoolDownloadState,
  PoolSkillSpec,
  WorkspaceSkillSummary,
} from "../../../../api/types";
import { getAgentDisplayName } from "../../../../utils/agentDisplayName";
import { useSkillFilter } from "../../../Agent/Skills/useSkillFilter";
import { SkillFilterDropdown } from "../../../Agent/Skills/components/SkillFilterDropdown";
import transferStyles from "./BroadcastModal.module.less";
import styles from "../../../Agent/Skills/index.module.less";

interface BroadcastModalProps {
  open: boolean;
  surfaceId?: string;
  skills: PoolSkillSpec[];
  workspaces: WorkspaceSkillSummary[];
  initialSkillNames: string[];
  review?: BroadcastReview | null;
  excludedPairs?: ReadonlySet<string>;
  matches?: PoolSkillSpec[];
  retryIds?: string[];
  downloadState?: PoolDownloadState | null;
  afterClose?: () => void;
  onCancel: () => void;
  onCancelDownload?: () => void;
  onConfirm: (skillNames: string[], workspaceIds: string[]) => Promise<void>;
}

export function BroadcastModal({
  open,
  surfaceId,
  skills,
  workspaces,
  initialSkillNames,
  review,
  excludedPairs = new Set(),
  matches = skills,
  retryIds,
  downloadState,
  afterClose,
  onCancel,
  onCancelDownload,
  onConfirm,
}: BroadcastModalProps) {
  const { t } = useTranslation();
  const [selectedSkillNames, setSelectedSkillNames] =
    useState<string[]>(initialSkillNames);
  const [selectedWorkspaceIds, setSelectedWorkspaceIds] = useState<string[]>(
    [],
  );
  const [skipped, setSkipped] = useState(new Set<string>());
  const [submittedLocks, setSubmittedLocks] = useState<Set<string> | null>(
    null,
  );
  const submitting = submittedLocks !== null;
  const [editingSelection, setEditingSelection] = useState(
    !initialSkillNames.length,
  );
  const [skillQuery, setSkillQuery] = useState("");
  const [workspaceQuery, setWorkspaceQuery] = useState("");
  const [filterOpen, setFilterOpen] = useState(false);
  const { searchTags, setSearchTags, allTags, filteredSkills } =
    useSkillFilter(skills);

  const builtinSkillNames = useMemo(
    () => skills.filter((s) => s.source === "builtin").map((s) => s.name),
    [skills],
  );

  useEffect(() => {
    if (open) {
      setEditingSelection(!initialSkillNames.length);
      setSkillQuery("");
      setWorkspaceQuery("");
      setSelectedSkillNames(initialSkillNames);
      setSelectedWorkspaceIds(
        retryIds?.filter((id) => workspaces.some((w) => w.agent_id === id)) ??
          [],
      );
      setSearchTags([]);
    }
  }, [open, initialSkillNames, setSearchTags, retryIds, workspaces]);
  useEffect(() => setSkipped(new Set()), [review]);
  // A retry can also exclude an unconfirmed pair. Keep its warning visible
  // and count it only once, even after another attempt fails.
  const selected = broadcastPlan(
    selectedSkillNames,
    selectedWorkspaceIds,
    new Set(),
  );
  const locks = submittedLocks ?? unconfirmedDeliveries;
  const locked = selected.filter(({ key }) => locks.has(key));
  const plan = selected.filter(
    ({ key }) =>
      !locks.has(key) && !excludedPairs.has(key) && !skipped.has(key),
  );
  const unchanged = selected.length - plan.length - locked.length;
  const workspaceNames = new Map(
    workspaces.map((w) => [
      w.agent_id,
      w.agent_name && w.agent_name !== w.agent_id
        ? w.agent_name + " (" + w.agent_id + ")"
        : w.agent_id,
    ]),
  );
  const visible = new Set(matches.map((s) => s.name));
  const outside = new Set(
    plan.filter((pair) => !visible.has(pair.name)).map((pair) => pair.name),
  ).size;
  const overwrites = review ? review.conflicts.length - skipped.size : 0;
  const blocked = submitting && !review;

  const matching = filteredSkills.filter((skill) =>
    skill.name.toLocaleLowerCase().includes(skillQuery.toLocaleLowerCase()),
  );
  const downloading = Boolean(downloadState);

  const handleCancel = () => {
    setSelectedSkillNames([]);
    setSelectedWorkspaceIds([]);
    onCancel();
  };

  // While a download job runs, the left button asks the backend to stop at its
  // next safe point instead of closing the dialog, so the cancelling state
  // stays visible until the rollback has finished.
  const handleDialogCancel = () => {
    if (review) {
      review.resolve(null);
      return;
    }
    if (downloading) {
      onCancelDownload?.();
      return;
    }
    handleCancel();
  };

  return (
    <Modal
      className={transferStyles.modal}
      open={open}
      surfaceId={surfaceId}
      closable={!blocked}
      maskClosable={!blocked}
      keyboard={!blocked}
      cancelButtonProps={{ autoFocus: true, disabled: blocked && !downloading }}
      cancelText={downloading ? t("skills.cancelImport") : undefined}
      afterClose={afterClose}
      onCancel={handleDialogCancel}
      onOk={async () => {
        if (!plan.length) return;
        if (review) {
          review.resolve(skipped);
          return;
        }
        if (submitting) return;
        setSubmittedLocks(new Set(unconfirmedDeliveries));
        try {
          await onConfirm(selectedSkillNames, selectedWorkspaceIds);
        } finally {
          setSubmittedLocks(null);
        }
      }}
      // The busy state lives on the OK button rather than in `confirmLoading`,
      // because antd 5.29 short-circuits `onCancel` whenever `confirmLoading`
      // is set — which made "Cancel import" look enabled during a download
      // while doing nothing.
      okButtonProps={{
        loading: blocked,
        danger: overwrites > 0,
        disabled: !plan.length,
      }}
      title={review && overwrites > 0 ? review.title : t("skillPool.broadcast")}
      okText={
        (overwrites > 0
          ? t("confirmation.overwriteSkills")
          : t("confirmation.loadSkillsToAgents")) +
        " (" +
        plan.length +
        ")"
      }
      width={760}
    >
      <div className={transferStyles.summary} aria-live="polite">
        <div>
          <NumberFlow
            value={selectedSkillNames.length}
            respectMotionPreference
          />
          <span>{t("nav.skills")}</span>
        </div>
        <ArrowRight size={22} />
        <div>
          <NumberFlow
            value={selectedWorkspaceIds.length}
            respectMotionPreference
          />
          <span>{t("skillPool.selectWorkspaces")}</span>
        </div>
      </div>
      <div className={transferStyles.audit}>
        {locked.length > 0 && (
          <div role="alert">
            {t("skillPool.unconfirmedDelivery")}
            {locked.map(({ key, name, id }) => (
              <div key={key}>
                {name} → {workspaceNames.get(id)}
              </div>
            ))}
          </div>
        )}
        <details>
          <summary>
            {t("skillPool.deliveryCount", { count: plan.length })}
            {outside > 0 && " · " + t("skills.outside", { count: outside })}
            {review &&
              " · " + t("skillPool.replaceCount", { count: overwrites })}
          </summary>
          <div tabIndex={0}>
            {[true, false].map((inside) => {
              const rows = plan.filter(
                (pair) => visible.has(pair.name) === inside,
              );
              if (!rows.length) return null;
              return (
                <div key={String(inside)}>
                  {outside > 0 && (
                    <strong>
                      {inside
                        ? t("tools.matchCount", {
                            count: new Set(rows.map((row) => row.name)).size,
                          })
                        : t("skills.outside", { count: outside })}
                    </strong>
                  )}
                  {rows.map(({ key, name, id }) => (
                    <div key={key}>
                      {name} → {workspaceNames.get(id)}
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
        </details>
        {unchanged > 0 && (
          <small>{t("skills.unchangedCount", { count: unchanged })}</small>
        )}
        {review && (
          <>
            <p>{t("skillPool.reviewOverwrites")}</p>
            <div className={transferStyles.conflicts}>
              {review.conflicts.map((conflict) => {
                const key = pairKey(conflict.skill_name, conflict.workspace_id);
                return (
                  <label key={key}>
                    <input
                      type="checkbox"
                      checked={!skipped.has(key)}
                      onChange={() =>
                        setSkipped((prev) => {
                          const next = new Set(prev);
                          if (!next.delete(key)) next.add(key);
                          return next;
                        })
                      }
                    />
                    <span>
                      {conflict.skill_name} →{" "}
                      {workspaceNames.get(conflict.workspace_id)}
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
                    </span>
                  </label>
                );
              })}
            </div>
          </>
        )}
      </div>
      {downloading && (
        <div style={{ marginTop: 8, fontSize: 13, opacity: 0.75 }}>
          {downloadState === "cancelling"
            ? t("skillPool.cancelling")
            : t("skillPool.downloading")}
        </div>
      )}
      <fieldset
        hidden={!!review}
        disabled={submitting}
        className={transferStyles.fields}
      >
        <div style={{ display: "grid", gap: 12 }}>
          {!editingSelection ? (
            <div className={transferStyles.review}>
              <div className={transferStyles.chosen} tabIndex={0}>
                {selectedSkillNames.map((name) => (
                  <span key={name}>{name}</span>
                ))}
              </div>
              <Button size="small" onClick={() => setEditingSelection(true)}>
                {t("common.edit")}
              </Button>
            </div>
          ) : (
            <>
              {" "}
              <div className={styles.pickerSection}>
                <div className={styles.pickerHeader}>
                  <div className={styles.pickerLabel}>
                    {t("skills.selectPoolItem")}
                  </div>
                  <div className={styles.bulkActions}>
                    <Button
                      size="small"
                      type="primary"
                      onClick={() =>
                        setSelectedSkillNames((prev) =>
                          Array.from(
                            new Set([...prev, ...matching.map((s) => s.name)]),
                          ),
                        )
                      }
                    >
                      {t("agent.selectAll")}
                    </Button>
                    <Button
                      size="small"
                      onClick={() => setSelectedSkillNames(builtinSkillNames)}
                    >
                      {t("agent.selectBuiltin")}
                    </Button>
                    <Button
                      size="small"
                      onClick={() => setSelectedSkillNames([])}
                    >
                      {t("skills.clearSelection")}
                    </Button>
                  </div>
                </div>
              </div>
              <Input
                prefix={<Search size={16} />}
                value={skillQuery}
                onChange={(event) => setSkillQuery(event.target.value)}
                placeholder={t("skills.searchPlaceholder")}
                aria-label={t("skills.searchPlaceholder")}
                allowClear
              />
              {allTags.length > 0 && (
                <Select
                  disabled={submitting}
                  mode="multiple"
                  className={styles.tagSelect}
                  placeholder={t("skills.filterByTag")}
                  value={searchTags}
                  onChange={setSearchTags}
                  open={filterOpen}
                  onOpenChange={setFilterOpen}
                  allowClear
                  maxTagCount="responsive"
                  notFoundContent={<></>}
                  popupRender={() =>
                    allTags.length > 0 ? (
                      <SkillFilterDropdown
                        allTags={allTags}
                        searchTags={searchTags}
                        setSearchTags={setSearchTags}
                        styles={styles}
                      />
                    ) : (
                      <div className={styles.tagSelectEmpty}>
                        {t("skills.noTags")}
                      </div>
                    )
                  }
                />
              )}
              <div
                className={`${styles.pickerGrid} ${styles.compactPickerGrid} ${transferStyles.pickerZone}`}
              >
                {matching.map((skill) => {
                  const selected = selectedSkillNames.includes(skill.name);
                  return (
                    <button
                      type="button"
                      aria-pressed={selected}
                      key={skill.name}
                      className={`${styles.pickerCard} ${
                        styles.compactPickerCard
                      } ${selected ? styles.pickerCardSelected : ""}`}
                      onClick={() =>
                        setSelectedSkillNames(
                          selected
                            ? selectedSkillNames.filter((n) => n !== skill.name)
                            : [...selectedSkillNames, skill.name],
                        )
                      }
                    >
                      {selected && (
                        <span
                          className={`${styles.pickerCheck} ${styles.compactPickerCheck}`}
                        >
                          <CheckOutlined size="1em" />
                        </span>
                      )}
                      <Tooltip title={skill.name}>
                        <div
                          className={`${styles.pickerCardTitle} ${styles.compactPickerTitle}`}
                        >
                          {skill.name}
                        </div>
                      </Tooltip>
                    </button>
                  );
                })}
              </div>
            </>
          )}
          <div className={styles.pickerSection}>
            <div className={styles.pickerHeader}>
              <div className={styles.pickerLabel}>
                {t("skillPool.selectWorkspaces")}
              </div>
              <div className={styles.bulkActions}>
                <Button
                  size="small"
                  onClick={() =>
                    setSelectedWorkspaceIds(workspaces.map((ws) => ws.agent_id))
                  }
                >
                  {t("skillPool.allWorkspaces")}
                </Button>
                <Button
                  size="small"
                  onClick={() => setSelectedWorkspaceIds([])}
                >
                  {t("skills.clearSelection")}
                </Button>
              </div>
            </div>
          </div>

          <Input
            prefix={<Search size={16} />}
            value={workspaceQuery}
            onChange={(event) => setWorkspaceQuery(event.target.value)}
            placeholder={t("skillPool.selectWorkspaces")}
            aria-label={t("skillPool.selectWorkspaces")}
            allowClear
          />
          <div
            className={`${styles.pickerGrid} ${styles.compactPickerGrid} ${transferStyles.pickerZone}`}
          >
            {workspaces
              .filter((workspace) =>
                `${workspace.agent_name ?? ""} ${workspace.agent_id}`
                  .toLocaleLowerCase()
                  .includes(workspaceQuery.toLocaleLowerCase()),
              )
              .map((workspace) => {
                const selected = selectedWorkspaceIds.includes(
                  workspace.agent_id,
                );
                return (
                  <button
                    type="button"
                    aria-pressed={selected}
                    key={workspace.agent_id}
                    className={`${styles.pickerCard} ${
                      styles.compactPickerCard
                    } ${selected ? styles.pickerCardSelected : ""}`}
                    onClick={() =>
                      setSelectedWorkspaceIds(
                        selected
                          ? selectedWorkspaceIds.filter(
                              (id) => id !== workspace.agent_id,
                            )
                          : [...selectedWorkspaceIds, workspace.agent_id],
                      )
                    }
                  >
                    {selected && (
                      <span
                        className={`${styles.pickerCheck} ${styles.compactPickerCheck}`}
                      >
                        <CheckOutlined size="1em" />
                      </span>
                    )}
                    <Tooltip title={`ID: ${workspace.agent_id}`}>
                      <div
                        className={`${styles.pickerCardTitle} ${styles.compactPickerTitle}`}
                      >
                        {getAgentDisplayName(
                          {
                            id: workspace.agent_id,
                            name: workspace.agent_name ?? "",
                          },
                          t,
                        )}
                      </div>
                    </Tooltip>
                  </button>
                );
              })}
          </div>
        </div>
      </fieldset>
    </Modal>
  );
}
