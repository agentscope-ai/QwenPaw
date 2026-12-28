import { useSkillReturn } from "./components/useSkillReturn";
import { SelectionBar, SkillDetails } from "./components/CollectionControls";
import { LayoutGroup } from "motion/react";
import { Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useSkillMarket } from "./useSkillMarket";
import { Plus as PlusOutlined } from "lucide-react";
import { Button } from "@agentscope-ai/design";
import { Alert } from "antd";
import {
  SkillCard,
  SkillDrawer,
  PoolTransferModal,
  ImportHubModal,
  HeaderActions,
  SkillsToolbar,
  SkillListItem,
  ProviderSkillDrawer,
} from "./components";
import type { SkillSpec } from "../../../api/types";
import type { HarnessDiscoveredSkill } from "../../../api/modules/harness";
import { CollectionPageShell } from "@/components/PageShell";
import { useSelectionFocus } from "./useSelectionFocus";
import { useSkillsPage } from "./useSkillsPage";
import styles from "./index.module.less";
import { useCallback, useState } from "react";
import { LockKeyhole, Sparkles } from "lucide-react";

function SkillsPage() {
  const { t } = useTranslation();
  const page = useSkillsPage();
  const {
    channelOptions,
    getChannelName,
    skills,
    providerSkills,
    visibleSkills,
    hasMore,
    sentinelRef,
    poolSkills,
    allTags,
    sortedSkills,
    collection,
    deselectHidden,
    owner,
    batchBusy,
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
    transfer,
    setPoolModal,
    selectedSkills,
    batchModeEnabled,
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
    handleUploadToPool,
    uploadSingle,
    handleDownloadFromPool,
    handleBatchEnable,
    handleBatchDisable,
    handleBatchDelete,
    handleUploadClick,
    handleFileChange,
    handleConfirmImport,
    closeImportModal,
    closePoolModal,
    toggleSelect,
    selectAll,
    invertMatches,
    clearSelection,
    toggleBatchMode,
    toggleEnabled,
    refreshSkills,
    hardRefresh,
    cancelImport,
  } = page;

  const [detail, setDetail] = useState<SkillSpec>();
  const [selectedProviderSkill, setSelectedProviderSkill] =
    useState<HarnessDiscoveredSkill | null>(null);

  const {
    header,
    body,
    loadError,
    remember,
    exit,
    selectionMenu,
    afterDelete,
  } = useSelectionFocus(
    batchModeEnabled,
    owner,
    skills,
    ready && !loading && !error && !batchBusy,
    !!error && !loading,
    downloadReturn,
  );
  const { openMarket } = useSkillMarket(
    "workspace",
    page,
    ready && !loading && !error,
    hasMore,
    body,
  );

  const openDetail = useSkillReturn<SkillSpec>(
    body,
    owner,
    !!detail && skills.includes(detail),
    setDetail,
  );
  const select = useCallback(
    (name: string) => {
      remember(name);
      toggleSelect(name);
    },
    [remember, toggleSelect],
  );

  const renderSkillListItem = useCallback(
    (skill: SkillSpec) => (
      <SkillListItem
        key={skill.name}
        skill={skill}
        getChannelName={getChannelName}
        batchModeEnabled={batchModeEnabled}
        isSelected={selectedSkills.has(skill.name)}
        onSelect={() => select(skill.name)}
        onClick={() => handleEdit(skill)}
        onDetails={() => openDetail(skill)}
        onUploadToPool={() => void uploadSingle(skill.name)}
        onToggleEnabled={async () => {
          await toggleEnabled(skill);
        }}
        onDelete={() => handleDelete(skill)}
      />
    ),
    [
      getChannelName,
      batchModeEnabled,
      selectedSkills,
      openDetail,
      select,
      handleEdit,
      uploadSingle,
      toggleEnabled,
      handleDelete,
    ],
  );

  if (error) {
    return (
      <CollectionPageShell
        title={t("skills.title")}
        className={styles.skillsPage}
      >
        <div ref={loadError} className={styles.loadError}>
          <Alert
            type="error"
            showIcon
            message={t("skills.loadFailed")}
            action={
              <Button type="primary" onClick={() => void refreshSkills()}>
                {t("common.retry")}
              </Button>
            }
          />
        </div>
      </CollectionPageShell>
    );
  }

  if (loading || !ready) {
    return (
      <CollectionPageShell
        title={t("skills.title")}
        className={styles.skillsPage}
      >
        <div className={styles.loading} role="status">
          <span className={styles.loadingText}>{t("common.loading")}</span>
        </div>
      </CollectionPageShell>
    );
  }

  return (
    <CollectionPageShell
      title={t("skills.title")}
      className={styles.skillsPage}
      busy={batchBusy}
      extra={
        <HeaderActions
          canSelect={ready && !loading && !error && sortedSkills.length > 0}
          batchModeEnabled={batchModeEnabled}
          loading={loading}
          uploading={uploading}
          fileInputRef={fileInputRef}
          actionsRef={header}
          onToggleBatchMode={() => {
            remember();
            toggleBatchMode();
          }}
          onHardRefresh={hardRefresh}
          onOpenDownloadPool={() => {
            // The menu item unmounts before the dialog can return focus.
            header.current
              ?.querySelector<HTMLButtonElement>(
                '[data-settings-open="skill-add"]',
              )
              ?.focus();
            setPoolModal("download");
          }}
          onOpenUploadPool={() => setPoolModal("upload")}
          onUploadClick={handleUploadClick}
          onImportHub={() => setImportModalOpen(true)}
          onCreate={handleCreate}
          onBrowseMarket={openMarket}
          onFileChange={handleFileChange}
        />
      }
    >
      <ImportHubModal
        open={importModalOpen}
        importing={importing}
        cancelling={cancellingImport}
        onCancel={closeImportModal}
        onConfirm={handleConfirmImport}
        cancelImport={cancelImport}
        hint={t("skillPool.externalHubHint")}
      />

      <div ref={body} className={styles.collectionBody}>
        {providerSkills.length > 0 && skills.length > 0 && (
          <div className={styles.managementBanner}>
            <Sparkles size={16} />
            <div>
              <strong>{t("skills.qwenpawManaged")}</strong>
              <span>{t("skills.qwenpawManagedHint")}</span>
            </div>
          </div>
        )}

        {!loading && skills.length > 0 && (
          <SkillsToolbar
            collection={collection}
            searchQuery={searchQuery}
            onSearchChange={setSearchQuery}
            searchTags={searchTags}
            onTagsChange={setSearchTags}
            allTags={allTags}
            filterOpen={filterOpen}
            onFilterOpenChange={setFilterOpen}
            viewMode={viewMode}
            onViewModeChange={setViewMode}
          />
        )}

        {skills.length === 0 ? (
          <div
            className={`${styles.emptyState} ${
              providerSkills.length > 0 ? styles.emptyStateCompact : ""
            }`}
          >
            {!providerSkills.length && (
              <div className={styles.emptyStateBadge}>
                {t("skills.emptyStateBadge")}
              </div>
            )}
            <h2 className={styles.emptyStateTitle}>
              {t(
                providerSkills.length
                  ? "skills.qwenpawManaged"
                  : "skills.emptyStateTitle",
              )}
            </h2>
            <p className={styles.emptyStateText}>
              {t(
                providerSkills.length
                  ? "skills.qwenpawManagedHint"
                  : "skills.emptyStateText",
              )}
            </p>
            <div className={styles.emptyStateActions}>
              <Button
                type="primary"
                className={styles.primaryActionButton}
                onClick={handleCreate}
                icon={<PlusOutlined size="1em" />}
              >
                {t("skills.emptyStateCreate")}
              </Button>
            </div>
          </div>
        ) : sortedSkills.length === 0 ? (
          <div className={styles.noSearchResults}>
            <span className={styles.noSearchResultsIcon}>
              <Search size={28} aria-hidden="true" />
            </span>
            <span className={styles.noSearchResultsText}>
              {providerSkills.length > 0 && (
                <strong>{t("skills.qwenpawManaged")} · </strong>
              )}
              {t("skills.noSearchResults")}
            </span>
          </div>
        ) : (
          <LayoutGroup>
            {viewMode === "card" ? (
              <div className={styles.skillsGrid}>
                {visibleSkills.map((skill) => (
                  <SkillCard
                    key={skill.name}
                    skill={skill}
                    getChannelName={getChannelName}
                    selected={
                      batchModeEnabled
                        ? selectedSkills.has(skill.name)
                        : undefined
                    }
                    onSelect={() => select(skill.name)}
                    onClick={() => handleEdit(skill)}
                    onDetails={() => openDetail(skill)}
                    onUploadToPool={() => void uploadSingle(skill.name)}
                    onMouseEnter={() => {}}
                    onMouseLeave={() => {}}
                    onToggleEnabled={(e) => handleToggleEnabled(skill, e)}
                    onDelete={(e) => handleDelete(skill, e)}
                  />
                ))}
              </div>
            ) : (
              <div className={styles.skillsList}>
                {visibleSkills.map(renderSkillListItem)}
              </div>
            )}
            {hasMore && (
              <div
                key={visibleSkills.length}
                ref={sentinelRef}
                style={{ height: 1, minHeight: 1, flexShrink: 0 }}
              />
            )}
          </LayoutGroup>
        )}

        {providerSkills.length > 0 && (
          <section className={styles.providerSkillsSection}>
            <div className={styles.providerSkillsHeading}>
              <div>
                <span className={styles.providerSkillsTitle}>
                  <LockKeyhole size={16} />
                  {t("skills.providerManaged")}
                </span>
                <p>{t("skills.providerManagedHint")}</p>
              </div>
              <span className={styles.providerSkillsCount}>
                {providerSkills.length}
              </span>
            </div>
            <div className={styles.providerSkillsGrid}>
              {providerSkills.map((skill) => (
                <button
                  type="button"
                  key={`${skill.provider_id}:${skill.source}:${skill.name}`}
                  className={styles.providerSkillCard}
                  onClick={() => setSelectedProviderSkill(skill)}
                  aria-label={`${t("common.view")}: ${skill.name}`}
                >
                  <div className={styles.providerSkillTop}>
                    <span className={styles.providerSkillIcon}>
                      <LockKeyhole size={15} />
                    </span>
                    <span
                      className={
                        skill.enabled
                          ? styles.providerSkillEnabled
                          : styles.providerSkillDisabled
                      }
                    >
                      {skill.enabled
                        ? t("common.enabled")
                        : t("common.disabled")}
                    </span>
                  </div>
                  <strong title={skill.name}>{skill.name}</strong>
                  <p>{skill.description || t("skills.noDescription")}</p>
                  <div className={styles.providerSkillMeta}>
                    <span>{skill.provider_id}</span>
                    {skill.source && <span>{skill.source}</span>}
                    <span>{t("skills.providerOnly")}</span>
                    <span>{t("skills.readOnly")}</span>
                  </div>
                </button>
              ))}
            </div>
          </section>
        )}

        <ProviderSkillDrawer
          open={selectedProviderSkill !== null}
          skill={selectedProviderSkill}
          onClose={() => setSelectedProviderSkill(null)}
        />

        <PoolTransferModal
          mode={poolModal}
          transfer={transfer}
          skills={skills}
          poolSkills={poolSkills}
          onCancel={closePoolModal}
          onUpload={handleUploadToPool}
          onDownload={handleDownloadFromPool}
        />

        {detail && skills.includes(detail) && (
          <SkillDetails
            owner={owner}
            skill={detail}
            getChannelName={getChannelName}
            close={() => setDetail(undefined)}
          />
        )}
        {conflictRenameModal}
      </div>
      {batchModeEnabled && (
        <SelectionBar
          key={owner}
          owner={owner}
          names={selectedSkills}
          skills={skills}
          matches={sortedSkills}
          append={selectAll}
          invert={invertMatches}
          close={() => exit(clearSelection)}
          drop={() => exit(deselectHidden)}
          enable={handleBatchEnable}
          disable={handleBatchDisable}
          transfer={() => handleUploadToPool([...selectedSkills])}
          selectionMenu={selectionMenu}
          remove={() => handleBatchDelete(afterDelete)}
        />
      )}
      <SkillDrawer
        channelOptions={channelOptions}
        open={drawerOpen}
        editing={drawerLoading || editingSkill !== null}
        editingName={editingSkillName}
        loading={drawerLoading}
        editingSkill={editingSkill}
        form={form}
        availableTags={allTags}
        onClose={handleDrawerClose}
        onSubmit={handleSubmit}
      />
    </CollectionPageShell>
  );
}

export default SkillsPage;
