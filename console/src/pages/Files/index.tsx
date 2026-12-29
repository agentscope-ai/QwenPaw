import { FileText } from "lucide-react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { agentFilesScopeKey } from "../../features/files-workspace/filesWorkspaceScope";
import FilesWorkspace from "../../features/files-workspace/FilesWorkspace";
import { useAgentStore } from "../../stores/agentStore";
import { useCodingTabsStore } from "../../stores/codingTabsStore";
import { visibleEditorPath } from "../Coding/editorCopyFormatting";
import workspaceStyles from "../../features/files-workspace/FilesWorkspace.module.less";
import styles from "./index.module.less";

export default function FilesPage() {
  const { t } = useTranslation();
  const { selectedAgent } = useAgentStore();
  const scopeKey = agentFilesScopeKey(selectedAgent);
  const activePath = useCodingTabsStore((state) => {
    const tab = state.tabsByAgent[scopeKey]?.find(
      (item) => item.path === state.activeTabByAgent[scopeKey],
    );
    return tab?.displayPath ?? (tab && visibleEditorPath(tab.path));
  });
  const dirtyCount = useCodingTabsStore(
    (state) =>
      state.tabsByAgent[scopeKey]?.filter((tab) => tab.dirty).length ?? 0,
  );
  const hasDraft = dirtyCount > 0;

  // In-app navigation retains the tabs. A document unload loses their content.
  useEffect(() => {
    if (!hasDraft) return;
    const protectDraft = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", protectDraft);
    return () => window.removeEventListener("beforeunload", protectDraft);
  }, [hasDraft]);

  return (
    <section className={styles.page} aria-label={t("files.agentWorkspace")}>
      <header className={workspaceStyles.drawerHeader}>
        <div className={workspaceStyles.fileMark} aria-hidden="true">
          <FileText size={17} />
        </div>
        <div className={workspaceStyles.drawerTitle}>
          <strong>{t("files.title")}</strong>
          {activePath && (
            <span key={activePath} className={styles.path} tabIndex={0}>
              {activePath}
            </span>
          )}
        </div>
        {hasDraft && (
          <span role="status" className={styles.drafts}>
            {t("workspace.unsaved")} · {dirtyCount}
          </span>
        )}
      </header>
      <div className={styles.workspace}>
        <FilesWorkspace scope={{ kind: "agent", agentId: selectedAgent }} />
      </div>
    </section>
  );
}
