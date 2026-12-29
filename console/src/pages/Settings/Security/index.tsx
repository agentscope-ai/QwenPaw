import { useEffect } from "react";
import { Select } from "antd";
import { useIsMobile } from "@/hooks/useIsMobile";
import { useLocation, useNavigate } from "react-router-dom";
import InlineHelp from "@/components/InlineHelp";
import { Button, Tabs } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import { useSecurityPage } from "./useSecurityPage";
import {
  ToolGuardTab,
  RuleModal,
  PreviewModal,
  SkillScannerSection,
  FileGuardSection,
  AllowNoAuthHostsTab,
} from "./components";
import { PageHeader } from "@/components/PageHeader";
import styles from "./index.module.less";

const tabLabels = {
  toolGuard: "security.toolGuardTitle",
  fileGuard: "security.fileGuard.title",
  skillScanner: "security.skillScanner.title",
  allowNoAuthHosts: "security.allowNoAuthHosts.title",
};

function SecurityPage() {
  const compact = useIsMobile();
  const { t } = useTranslation();

  const {
    activeTab,
    setActiveTab,
    form,
    config,
    enabled,
    setEnabled,
    sandboxEnabled,
    setSandboxEnabled,
    sandboxReason,
    denyPathsActive,
    denyPathsLoading,
    denyPathsProtectedPaths,
    denyPathsPlatformSupported,
    toggleDenyPaths,
    toolOptions,
    saving,
    scheduleSave,
    flushSave,
    mergedRules,
    builtinRules,
    customRules,
    toggleRule,
    toggleAutoDeny,
    deleteCustomRule,
    openAddRule,
    openEditRule,
    shellEvasionChecks,
    toggleShellEvasionCheck,
    editModal,
    setEditModal,
    editingRule,
    editForm,
    handleEditSave,
    previewRule,
    setPreviewRule,
    fileGuardHandlers,
    onFileGuardHandlersReady,
    allowNoAuthHostsHandlers,
    onAllowNoAuthHostsHandlersReady,
    loading,
    error,
    fetchAll,
  } = useSecurityPage();

  const location = useLocation();
  const navigate = useNavigate();
  const requestedTab = new URLSearchParams(location.search).get("tab");
  const target = location.state?.settingsSearchTarget;
  const choices = Object.entries(tabLabels).map(([value, key]) => ({
    value,
    label: t(key),
  }));
  const searchTab =
    target?.page === "security"
      ? choices.find(({ label }) => label === (target.tab ?? target.label))
          ?.value
      : undefined;
  const linkedTab =
    searchTab ?? choices.find(({ value }) => value === requestedTab)?.value;

  useEffect(() => {
    if (linkedTab) setActiveTab(linkedTab);
  }, [linkedTab, setActiveTab, location.key]);

  // Loading state
  if (loading) {
    return (
      <div className={styles.securityPage} data-settings-frame="">
        <PageHeader current={t("security.security")} />
        <div role="status" className={styles.centerState}>
          <span className={styles.stateText}>{t("common.loading")}</span>
        </div>
      </div>
    );
  }

  // Error state
  if (error) {
    return (
      <div className={styles.securityPage} data-settings-frame="">
        <PageHeader current={t("security.security")} />
        <div className={styles.centerState}>
          <span className={styles.stateTextError} role="alert">
            {t("security.loadFailed")}
          </span>
          {error !== t("security.loadFailed") && (
            <details>
              <summary>{t("chunkError.details")}</summary>
              {error}
            </details>
          )}
          <Button size="small" onClick={fetchAll} style={{ marginTop: 12 }}>
            {t("environments.retry")}
          </Button>
        </div>
      </div>
    );
  }

  const help =
    activeTab !== "allowNoAuthHosts" ? (
      <InlineHelp
        subject={t(
          activeTab === "toolGuard"
            ? "security.toolGuardTitle"
            : `security.${activeTab}.title`,
        )}
      >
        {t(
          activeTab === "toolGuard"
            ? "security.toolGuardDescription"
            : `security.${activeTab}.description`,
        )}
      </InlineHelp>
    ) : undefined;
  const changeTab = (value: string) => {
    void (activeTab === "toolGuard"
      ? flushSave()
      : activeTab === "fileGuard"
      ? fileGuardHandlers?.save()
      : activeTab === "allowNoAuthHosts"
      ? allowNoAuthHostsHandlers?.save()
      : undefined);
    if (requestedTab) {
      const params = new URLSearchParams(location.search);
      params.set("tab", value);
      navigate(
        { search: params.toString(), hash: location.hash },
        {
          replace: true,
          state: { ...location.state, settingsSearchTarget: undefined },
        },
      );
    }
    setActiveTab(value);
  };

  return (
    <div className={styles.securityPage} data-settings-frame="">
      <PageHeader current={t("security.security")} />

      <div className={styles.content}>
        <Tabs
          className={styles.mainTabs}
          activeKey={activeTab}
          tabBarExtraContent={help}
          renderTabBar={
            compact
              ? () => (
                  <div className={styles.tabPicker}>
                    <Select
                      aria-label={t("security.security")}
                      value={activeTab}
                      options={choices}
                      onChange={changeTab}
                      virtual={false}
                    />
                    {help}
                  </div>
                )
              : undefined
          }
          onChange={changeTab}
          items={[
            {
              key: "toolGuard",
              label: t(tabLabels.toolGuard),
              children: (
                <ToolGuardTab
                  onValuesChange={scheduleSave}
                  form={form}
                  config={config}
                  enabled={enabled}
                  setEnabled={setEnabled}
                  sandboxEnabled={sandboxEnabled}
                  setSandboxEnabled={setSandboxEnabled}
                  sandboxReason={sandboxReason}
                  toolOptions={toolOptions}
                  mergedRules={mergedRules}
                  toggleRule={toggleRule}
                  toggleAutoDeny={toggleAutoDeny}
                  onPreviewRule={setPreviewRule}
                  onEditRule={openEditRule}
                  onDeleteRule={deleteCustomRule}
                  openAddRule={openAddRule}
                  shellEvasionChecks={shellEvasionChecks}
                  toggleShellEvasionCheck={toggleShellEvasionCheck}
                />
              ),
            },
            {
              key: "fileGuard",
              label: t(tabLabels.fileGuard),
              children: (
                <div className={styles.tabContent}>
                  <div className={styles.sectionFileGuardContainer}>
                    <FileGuardSection
                      onSave={onFileGuardHandlersReady}
                      denyPathsActive={denyPathsActive}
                      denyPathsLoading={denyPathsLoading}
                      denyPathsProtectedPaths={denyPathsProtectedPaths}
                      denyPathsPlatformSupported={denyPathsPlatformSupported}
                      sandboxEnabled={sandboxEnabled}
                      sandboxReason={sandboxReason}
                      toggleDenyPaths={toggleDenyPaths}
                    />
                  </div>
                </div>
              ),
            },
            {
              key: "skillScanner",
              label: t(tabLabels.skillScanner),
              children: (
                <div className={styles.tabContent}>
                  <SkillScannerSection />
                </div>
              ),
            },
            {
              key: "allowNoAuthHosts",
              label: t(tabLabels.allowNoAuthHosts),
              children: (
                <AllowNoAuthHostsTab onSave={onAllowNoAuthHostsHandlersReady} />
              ),
            },
          ]}
        />
      </div>

      <RuleModal
        open={editModal}
        editingRule={editingRule}
        existingRuleIds={[
          ...builtinRules.map((r) => r.id),
          ...customRules.map((r) => r.id),
        ]}
        saving={saving}
        onOk={handleEditSave}
        onCancel={() => setEditModal(false)}
        form={editForm}
      />

      <PreviewModal rule={previewRule} onClose={() => setPreviewRule(null)} />
    </div>
  );
}

export default SecurityPage;
