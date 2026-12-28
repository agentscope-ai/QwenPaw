import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { SelectionReview } from "./SelectionReview";
import type { useSkillsPage } from "../useSkillsPage";
import { Button, Input, Modal, Select, Tooltip } from "@agentscope-ai/design";
import { Check as CheckOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PoolSkillSpec, SkillSpec } from "../../../../api/types";
import { isSkillBuiltin } from "@/utils/skill";
import { useSkillFilter } from "../useSkillFilter";
import { SkillFilterDropdown } from "./SkillFilterDropdown";
import styles from "../index.module.less";

interface PoolTransferModalProps {
  transfer: ReturnType<typeof useSkillsPage>["transfer"];
  mode: "upload" | "download" | null;
  skills: SkillSpec[];
  poolSkills: PoolSkillSpec[];
  onCancel: () => void;
  onUpload: (skillNames: string[]) => Promise<void>;
  onDownload: (poolSkillNames: string[]) => Promise<void>;
}

export function PoolTransferModal({
  mode,
  transfer,
  skills,
  poolSkills,
  onCancel,
  onUpload,
  onDownload,
}: PoolTransferModalProps) {
  const { t } = useTranslation();
  const [workspaceSkillNames, setWorkspaceSkillNames] = useState<string[]>([]);
  const [poolSkillNames, setPoolSkillNames] = useState<string[]>([]);
  const [filterOpen, setFilterOpen] = useState(false);
  const {
    searchQuery,
    setSearchQuery,
    searchTags,
    setSearchTags,
    allTags,
    filteredSkills,
  } = useSkillFilter(poolSkills);

  useEffect(() => {
    if (mode !== null) {
      setWorkspaceSkillNames([]);
      setPoolSkillNames([]);
      setSearchTags([]);
      setSearchQuery("");
      setFilterOpen(false);
    }
  }, [mode, setSearchTags, setSearchQuery]);

  const footer = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (mode !== "download") return;
    // A disabled submit button would otherwise move focus outside the dialog.
    if (
      transfer.phase === "preview" ||
      (transfer.phase === "idle" && document.activeElement === document.body)
    ) {
      footer.current
        ?.querySelector<HTMLButtonElement>("button:not(:disabled)")
        ?.focus();
    }
  }, [mode, transfer.phase]);

  const catalog = useRef<HTMLDivElement>(null);
  const handleCancel = () => {
    onCancel();
  };

  const handleOk = async () => {
    if (mode === "upload") {
      await onUpload(workspaceSkillNames);
    } else {
      await onDownload(targets);
    }
  };

  const isUpload = mode === "upload";
  const selectedNames = isUpload ? workspaceSkillNames : poolSkillNames;
  const setSelectedNames = isUpload
    ? setWorkspaceSkillNames
    : setPoolSkillNames;
  const items = isUpload ? skills : filteredSkills;
  const busy = transfer.phase !== "idle";
  const locked = new Set([
    ...transfer.completed,
    ...transfer.uncertain,
    ...transfer.rejected,
  ]);
  const stopped = !isUpload && transfer.accessLost;
  const targets = isUpload
    ? selectedNames
    : selectedNames.filter((n) => !locked.has(n));
  const continuing =
    !isUpload &&
    !stopped &&
    targets.length > 0 &&
    targets.every((name) => transfer.unattempted.includes(name));
  const matches = items.filter((item) => !locked.has(item.name));
  const addMatches = (names: string[]) =>
    setPoolSkillNames((prev) => [...new Set([...prev, ...names])]);
  const visible = new Set(items.map((s) => s.name));
  const hidden = targets.filter((n) => !visible.has(n));
  const hasSelection =
    targets.length > 0 && (isUpload || transfer.catalogState === "ready");
  const builtinNames = matches
    .filter((item) => isSkillBuiltin(item.source))
    .map((item) => item.name);

  return (
    <Modal
      open={mode !== null}
      onCancel={handleCancel}
      closable={transfer.phase !== "writing"}
      keyboard={transfer.phase !== "writing" && !filterOpen}
      title={isUpload ? t("skills.uploadToPool") : t("skills.downloadFromPool")}
      footer={
        <div ref={footer} className={styles.modalFooter}>
          <Button
            disabled={transfer.phase === "writing"}
            onClick={handleCancel}
            className={styles.modalCancelButton}
          >
            {t("common.cancel")}
          </Button>
          <Button
            type="primary"
            onClick={handleOk}
            loading={busy}
            disabled={!hasSelection || busy || stopped}
            className={styles.modalOkButton}
          >
            {continuing
              ? t("skills.continueDownload", { count: targets.length })
              : t(isUpload ? "skills.uploadToPool" : "skills.downloadFromPool")}
          </Button>
        </div>
      }
      width={600}
      centered
      styles={{
        content: {
          display: "flex",
          flexDirection: "column",
          maxHeight: "calc(100dvh - 2 * var(--app-space-4))",
        },
        body: { minHeight: 0, maxHeight: "72dvh", overflowY: "auto" },
      }}
      className={styles.poolTransferModal}
    >
      <div
        ref={catalog}
        tabIndex={-1}
        role="group"
        aria-label={
          isUpload
            ? t("skills.selectWorkspaceSkill")
            : t("skills.selectPoolItem")
        }
        className={styles.pickerSection}
        onKeyDownCapture={(event) => {
          if (
            filterOpen &&
            event.key === "Escape" &&
            !event.nativeEvent.isComposing
          ) {
            event.preventDefault();
            event.stopPropagation();
            setFilterOpen(false);
            event.currentTarget
              .querySelector<HTMLInputElement>('[role="combobox"]')
              ?.focus();
          }
        }}
      >
        {!isUpload &&
        (transfer.catalogState !== "ready" || !poolSkills.length) ? (
          <div role="status">
            {transfer.catalogState === "loading" ? (
              t("common.loading")
            ) : transfer.catalogState === "error" ? (
              <>
                <span>{t("skills.loadFailed")}</span>{" "}
                <Button
                  onClick={() => {
                    catalog.current?.focus();
                    transfer.retry();
                  }}
                >
                  {t("common.retry")}
                </Button>
              </>
            ) : !poolSkills.length ? (
              t("agent.noPoolSkills")
            ) : null}
          </div>
        ) : (
          <>
            {isUpload && <p>{t("skills.uploadToPoolHint")}</p>}
            {!isUpload && (
              <>
                {targets.length ? (
                  <SelectionReview
                    owner={transfer.owner}
                    names={targets}
                    hidden={hidden}
                  />
                ) : (
                  <div>{transfer.owner}</div>
                )}
                {hidden.length > 0 && (
                  <Button
                    className={styles.dropOutside}
                    disabled={busy}
                    size="small"
                    onClick={() =>
                      setPoolSkillNames(targets.filter((n) => visible.has(n)))
                    }
                  >
                    {t("skills.dropOutside")}
                  </Button>
                )}
                {stopped && <p role="alert">{t("skills.downloadStopped")}</p>}
                {(transfer.rejected.length > 0 ||
                  transfer.unattempted.length > 0 ||
                  transfer.completed.length > 0 ||
                  transfer.uncertain.length > 0) && (
                  <div role="status" className={styles.transferResults}>
                    {transfer.completed.length > 0 && (
                      <p>
                        {t("skills.downloadedToWorkspace")} ·{" "}
                        {transfer.completed.join(", ")}
                      </p>
                    )}
                    {transfer.rejected.map((name) => (
                      <div key={name} className={styles.transferRejection}>
                        <span>
                          {t("skills.downloadRejected")} · {name}
                        </span>
                        {!stopped && (
                          <Button
                            size="small"
                            aria-label={t("skills.retryDownload", { name })}
                            disabled={busy}
                            onClick={() => onDownload([name])}
                          >
                            {t("common.retry")}
                          </Button>
                        )}
                      </div>
                    ))}
                    {!!transfer.unattempted.length && (
                      <p>
                        {t("skills.downloadUnattempted", {
                          count: transfer.unattempted.length,
                        })}{" "}
                        · {transfer.unattempted.join(", ")}
                      </p>
                    )}
                    {!!transfer.rollbackFailed.length && (
                      <p>
                        {t("skills.rollbackIncomplete")} ·{" "}
                        {transfer.rollbackFailed.join(", ")}
                      </p>
                    )}
                    {transfer.uncertain.length > 0 && (
                      <>
                        {transfer.uncertain.some(
                          (name) => !transfer.rollbackFailed.includes(name),
                        ) && <p>{t("skills.importUnconfirmed")}</p>}
                        {transfer.uncertain.map((name) => (
                          <div key={name}>
                            {name} ·{" "}
                            {transfer.verification instanceof Set
                              ? t(
                                  transfer.verification.has(name)
                                    ? "skills.foundUnconfirmed"
                                    : "skills.notFoundUnconfirmed",
                                )
                              : t(
                                  transfer.verification === "error"
                                    ? "skills.loadFailed"
                                    : "common.loading",
                                )}
                          </div>
                        ))}
                        <Button
                          size="small"
                          disabled={busy || transfer.verification === "loading"}
                          onClick={() => {
                            catalog.current?.focus({ preventScroll: true });
                            transfer.recheck();
                          }}
                        >
                          {t("skills.recheckWorkspace")}
                        </Button>
                      </>
                    )}
                  </div>
                )}
                <Input
                  allowClear
                  disabled={busy}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  aria-label={t("skills.searchPlaceholder")}
                  placeholder={t("skills.searchPlaceholder")}
                />
              </>
            )}
            <div className={styles.pickerHeader}>
              <div className={styles.pickerLabel}>
                {isUpload
                  ? t("skills.selectWorkspaceSkill")
                  : t("skills.selectPoolItem")}
              </div>
              <div className={styles.bulkActions}>
                <Button
                  size="small"
                  type="primary"
                  disabled={busy || stopped || !matches.length}
                  onClick={() => {
                    const names = matches.map((s) => s.name);
                    if (isUpload) setWorkspaceSkillNames(names);
                    else addMatches(names);
                  }}
                  className={styles.bulkActionButton}
                >
                  {t(isUpload ? "skills.selectAll" : "skills.selectMatches")}
                </Button>
                {!isUpload && (
                  <Button
                    size="small"
                    onClick={() => addMatches(builtinNames)}
                    disabled={busy || stopped || builtinNames.length === 0}
                    className={styles.bulkActionButton}
                  >
                    {t("skills.selectBuiltinMatches")}
                  </Button>
                )}
                <Button
                  size="small"
                  disabled={busy || (!isUpload && !targets.length)}
                  onClick={() => setSelectedNames([])}
                  className={styles.bulkActionButton}
                >
                  {t(
                    isUpload
                      ? "skills.clearSelection"
                      : "skills.clearAllSelections",
                  )}
                </Button>
              </div>
            </div>

            {!isUpload && (
              <Select
                disabled={busy}
                mode="multiple"
                className={styles.tagSelect}
                aria-label={t("skills.filterByTag")}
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

            {!isUpload && !!poolSkills.length && !items.length && (
              <p>{t("skills.noSearchResults")}</p>
            )}
            <div className={`${styles.pickerGrid} ${styles.compactPickerGrid}`}>
              {items.map((skill) => {
                const selected = targets.includes(skill.name);
                return (
                  <button
                    type="button"
                    aria-pressed={selected}
                    disabled={busy || stopped || locked.has(skill.name)}
                    key={skill.name}
                    className={`${styles.pickerCard} ${
                      styles.compactPickerCard
                    } ${selected ? styles.pickerCardSelected : ""}`}
                    onClick={() =>
                      setSelectedNames(
                        selected
                          ? selectedNames.filter((n) => n !== skill.name)
                          : [...selectedNames, skill.name],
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
      </div>
    </Modal>
  );
}
