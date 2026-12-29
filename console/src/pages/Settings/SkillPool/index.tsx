import { focusBroadcastOrigin } from "./broadcastFocus";
import { useSkillReturn } from "../../Agent/Skills/components/useSkillReturn";
import { useRef, useState, useEffect } from "react";
import api from "../../../api";
import {
  SelectionBar,
  SkillDetails,
} from "../../Agent/Skills/components/CollectionControls";
import { groups, skillGroup } from "../../Agent/Skills/skillCollection";
import { Dropdown } from "antd";
import { Ellipsis } from "lucide-react";
import { Search } from "lucide-react";
import { Button } from "@agentscope-ai/design";
import { Badge, Tooltip } from "antd";
import { LayoutGroup } from "motion/react";
import { useId } from "react";
import { useTranslation } from "react-i18next";
import { useSkillMarket } from "../../Agent/Skills/useSkillMarket";
import { ImportHubModal } from "../../Agent/Skills/components/ImportHubModal";
import { SkillsToolbar } from "../../Agent/Skills/components/SkillsToolbar";
import { AddSkillDropdown } from "../../Agent/Skills/components/AddSkillDropdown";
import {
  BroadcastModal,
  ImportBuiltinModal,
  PoolSkillCard,
  PoolSkillListItem,
  PoolSkillDrawer,
} from "./components";
import { getBuiltinNoticeLines } from "./builtinNotice";
import { useSkillPool } from "./useSkillPool";
import { useProgressiveRender } from "../../../hooks/useProgressiveRender";
import { CollectionPageShell } from "@/components/PageShell";
import type { PoolSkillSpec } from "../../../api/types";
import styles from "./index.module.less";

function SkillPoolPage() {
  const { t } = useTranslation();
  const [detail, setDetail] = useState<PoolSkillSpec>();
  const pool = useSkillPool();
  const body = useRef<HTMLDivElement>(null);
  const openDetail = useSkillReturn<PoolSkillSpec>(
    body,
    "pool",
    !!detail && pool.skills.includes(detail),
    setDetail,
  );
  const [comparison, setComparison] = useState<{
    item: PoolSkillSpec;
    version?: string;
  }>();
  useEffect(() => {
    if (detail?.sync_status !== "conflict") return;
    let active = true;
    void api
      .listPoolBuiltinSources()
      .then((sources) => {
        const source = sources.find((row) => row.name === detail.name);
        if (active)
          setComparison({
            item: detail,
            version: source?.current_language
              ? source.languages?.[source.current_language]?.version_text
              : undefined,
          });
      })
      .catch(() => {
        if (active) setComparison(undefined);
      });
    return () => {
      active = false;
    };
  }, [detail]);
  const transferId = useId();
  // null denotes the page menu. Batch mode has its own return path.
  const broadcastOrigin = useRef<string | null>();
  const openSingleBroadcast = (skill: PoolSkillSpec) => {
    broadcastOrigin.current = skill.name;
    pool.openBroadcast(skill);
  };
  const restoreBroadcastFocus = () => {
    const name = broadcastOrigin.current;
    broadcastOrigin.current = undefined;
    if (name === undefined) return;
    // The dialog sentinel can still own focus during afterClose.
    requestAnimationFrame(() => {
      if (body.current && broadcastOrigin.current === undefined)
        focusBroadcastOrigin(body.current, name);
    });
  };

  const builtinNoticeLines = getBuiltinNoticeLines(pool.builtinNotice, t);
  const {
    visibleItems: visibleSkills,
    hasMore,
    sentinelRef,
  } = useProgressiveRender(pool.sortedSkills);

  const { openMarket, scroller } = useSkillMarket(
    "pool",
    pool,
    !pool.loading && !pool.loadFailed && pool.skills.length > 0,
    hasMore,
  );

  return (
    <LayoutGroup id={transferId}>
      <CollectionPageShell
        rootRef={body}
        busy={pool.batchBusy}
        className={styles.skillsPage}
        title={t("nav.skillPool")}
        extra={
          <div className={styles.headerRight}>
            <input
              type="file"
              accept=".zip"
              ref={pool.zipInputRef}
              onChange={pool.handleZipImport}
              style={{ display: "none" }}
            />
            <Tooltip
              title={
                pool.hasBuiltinVersionUpdates
                  ? t("skillPool.builtinUpdateAvailable")
                  : null
              }
              trigger={["hover", "focus"]}
            >
              <Badge
                dot={pool.hasBuiltinVersionUpdates}
                color="var(--app-error)"
              >
                <AddSkillDropdown
                  builtin={{
                    updatesAvailable: pool.hasBuiltinVersionUpdates,
                    open: () => void pool.openImportBuiltin(),
                    hint: pool.hasUnseenBuiltinNotice
                      ? builtinNoticeLines.join(" ") ||
                        t("skillPool.importBuiltinAlertHint", {
                          count: pool.builtinNoticeTotal,
                        })
                      : t("skillPool.importBuiltinHint"),
                  }}
                  onCreate={pool.openCreate}
                  onUploadZip={() => pool.zipInputRef.current?.click()}
                  onFromUrl={() => pool.setImportModalOpen(true)}
                  onBrowseMarket={openMarket}
                />
              </Badge>
            </Tooltip>
            <Dropdown
              trigger={["click"]}
              autoFocus
              menu={{
                items: [
                  ...(!pool.batchModeEnabled
                    ? [
                        {
                          key: "choose",
                          label: t("skills.choose"),
                          onClick: pool.toggleBatchMode,
                        },
                      ]
                    : []),
                  {
                    key: "refresh",
                    label: t("skillPool.refreshHint"),
                    disabled: pool.loading,
                    onClick: () => void pool.handleRefresh(),
                  },
                  {
                    key: "send",
                    disabled: pool.loadFailed || pool.loading,
                    label: t("skillPool.broadcast"),
                    onClick: ({ domEvent }) => {
                      domEvent.preventDefault();
                      broadcastOrigin.current = null;
                      pool.openBroadcast();
                    },
                  },
                ],
              }}
            >
              <Button
                data-pool-actions=""
                aria-label={t("common.actions")}
                icon={<Ellipsis size={18} />}
              />
            </Dropdown>
          </div>
        }
      >
        {/* ---- Scrollable Content ---- */}
        <div ref={scroller} className={styles.content}>
          {/* Toolbar */}
          {!pool.loading && !pool.loadFailed && pool.skills.length > 0 && (
            <SkillsToolbar
              collection={pool.collection}
              searchQuery={pool.searchQuery}
              onSearchChange={pool.setSearchQuery}
              searchTags={pool.searchTags}
              onTagsChange={pool.setSearchTags}
              allTags={pool.allTags}
              filterOpen={pool.filterOpen}
              onFilterOpenChange={pool.setFilterOpen}
              viewMode={pool.viewMode}
              onViewModeChange={pool.setViewMode}
            />
          )}

          {pool.loading ? (
            <div className={styles.loading}>
              <span className={styles.loadingText}>{t("common.loading")}</span>
            </div>
          ) : pool.loadFailed ? (
            <div className={styles.noSearchResults} role="alert">
              {t("skills.loadFailed")}{" "}
              <Button onClick={pool.retryLoad}>{t("common.retry")}</Button>
            </div>
          ) : pool.skills.length === 0 ? (
            <div className={styles.noSearchResults}>
              <Button onClick={pool.openImportBuiltin}>
                {t("skillPool.importBuiltin")}
              </Button>
            </div>
          ) : pool.sortedSkills.length === 0 ? (
            <div className={styles.noSearchResults}>
              <span className={styles.noSearchResultsIcon}>
                <Search size={28} aria-hidden="true" />
              </span>
              <span className={styles.noSearchResultsText}>
                {t("skills.noSearchResults")}
              </span>
            </div>
          ) : (
            <>
              {groups.map((group) => {
                const items = visibleSkills.filter(
                  (s) => skillGroup(s) === group,
                );
                if (!items.length) return null;
                return (
                  <section key={group} className={styles.skillSection}>
                    <h2>
                      {t("skills.groups." + group)}{" "}
                      <span>
                        {
                          pool.sortedSkills.filter(
                            (s) => skillGroup(s) === group,
                          ).length
                        }
                      </span>
                    </h2>
                    {pool.viewMode === "card" ? (
                      <div className={`${styles.skillsGrid} responsive-grid`}>
                        {items.map((skill: PoolSkillSpec) => (
                          <PoolSkillCard
                            key={skill.name}
                            skill={skill}
                            isSelected={pool.selectedPoolSkills.has(skill.name)}
                            batchModeEnabled={pool.batchModeEnabled}
                            automationPending={pool.automationPendingSkills.has(
                              skill.name,
                            )}
                            onToggleSelect={pool.togglePoolSelect}
                            onEdit={pool.openEdit}
                            onDetails={openDetail}
                            onUpdate={pool.updateBuiltin}
                            onBroadcast={openSingleBroadcast}
                            onDelete={pool.handleDelete}
                            onAutomationQuickAction={
                              pool.handleAutomationQuickAction
                            }
                          />
                        ))}
                      </div>
                    ) : (
                      <div className={styles.skillsList}>
                        {items.map((skill: PoolSkillSpec) => (
                          <PoolSkillListItem
                            automationPending={pool.automationPendingSkills.has(
                              skill.name,
                            )}
                            onAutomationQuickAction={
                              pool.handleAutomationQuickAction
                            }
                            key={skill.name}
                            skill={skill}
                            isSelected={pool.selectedPoolSkills.has(skill.name)}
                            batchModeEnabled={pool.batchModeEnabled}
                            onToggleSelect={pool.togglePoolSelect}
                            onEdit={pool.openEdit}
                            onDetails={openDetail}
                            onUpdate={pool.updateBuiltin}
                            onBroadcast={openSingleBroadcast}
                            onDelete={pool.handleDelete}
                          />
                        ))}
                      </div>
                    )}
                  </section>
                );
              })}
              {hasMore && (
                <div
                  key={visibleSkills.length}
                  ref={sentinelRef}
                  style={{ height: 1 }}
                />
              )}
            </>
          )}
        </div>

        {pool.batchModeEnabled && !pool.loading && !pool.loadFailed && (
          <SelectionBar
            names={pool.selectedPoolSkills}
            matches={pool.sortedSkills}
            append={pool.selectAllPool}
            close={pool.clearPoolSelection}
            drop={pool.deselectHidden}
            transfer={pool.openBatchBroadcast}
            remove={pool.handleBatchDeletePool}
          />
        )}
        <ImportHubModal
          open={pool.importModalOpen}
          importing={pool.importing}
          onCancel={pool.closeImportModal}
          onConfirm={pool.handleConfirmImport}
          hint={t("skillPool.externalHubHint")}
        />

        <BroadcastModal
          surfaceId={transferId}
          open={pool.mode === "broadcast"}
          afterClose={restoreBroadcastFocus}
          skills={pool.skills}
          workspaces={pool.workspaces}
          initialSkillNames={pool.broadcastInitialNames}
          matches={pool.sortedSkills}
          review={pool.review}
          excludedPairs={pool.excludedPairs}
          retryIds={pool.retryIds}
          downloadState={pool.downloadState}
          onCancel={pool.closeModal}
          onCancelDownload={pool.cancelDownload}
          onConfirm={pool.handleBroadcast}
        />

        <ImportBuiltinModal
          open={pool.importBuiltinModalOpen}
          loading={pool.importBuiltinLoading}
          sources={pool.builtinSources}
          notice={pool.builtinNotice}
          defaultLanguage={pool.builtinLanguage}
          defaultSelectedNames={pool.builtinNotice?.actionable_skill_names}
          onCancel={pool.closeImportBuiltin}
          onConfirm={pool.handleImportBuiltins}
        />

        <PoolSkillDrawer
          mode={pool.mode}
          activeSkill={pool.activeSkill}
          loading={pool.detailLoading}
          saving={pool.saving}
          skillName={pool.detailSkillName}
          form={pool.form}
          drawerContent={pool.drawerContent}
          showMarkdown={pool.showMarkdown}
          configText={pool.configText}
          availableTags={pool.allTags}
          workspaces={pool.workspaces}
          builtinAutoUpdateEnabled={pool.builtinAutoUpdateEnabled}
          autoSyncEnabled={pool.autoSyncEnabled}
          autoSyncTargets={pool.autoSyncTargets}
          onClose={pool.closeDrawer}
          onSave={pool.handleSavePoolSkill}
          onContentChange={pool.handleDrawerContentChange}
          onShowMarkdownChange={pool.setShowMarkdown}
          onConfigTextChange={pool.setConfigText}
          onChangeBuiltinLanguage={pool.handleBuiltinLanguageSwitch}
          onBuiltinAutoUpdateEnabledChange={pool.setBuiltinAutoUpdateEnabled}
          onAutoSyncEnabledChange={pool.setAutoSyncEnabled}
          onAutoSyncTargetsChange={pool.setAutoSyncTargets}
          validateFrontmatter={pool.validateFrontmatter}
        />

        {detail && pool.skills.includes(detail) && (
          <SkillDetails
            packagedVersion={
              comparison?.item === detail ? comparison.version : undefined
            }
            pool
            skill={detail}
            close={() => setDetail(undefined)}
          />
        )}
        {pool.conflictRenameModal}
      </CollectionPageShell>
    </LayoutGroup>
  );
}

export default SkillPoolPage;
