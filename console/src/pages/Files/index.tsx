import { Brain, FileText } from "lucide-react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import UnifiedFileCenter from "../../features/files-workspace/UnifiedFileCenter";
import {
  buildFileCenterPath,
  parseFileCategory,
  parseFileCenterLocation,
  type FileLocator,
} from "../../features/files-workspace/fileLocator";
import { useAgentStore } from "../../stores/agentStore";
import workspaceStyles from "../../features/files-workspace/FilesWorkspace.module.less";
import styles from "./index.module.less";

export default function FilesPage() {
  const { t } = useTranslation();
  const { selectedAgent } = useAgentStore();
  const [searchParams] = useSearchParams();
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const governanceAgentId =
    searchParams.get("governance") === "runtime-config"
      ? searchParams.get("agentId")
      : null;
  const memoryOnly = Boolean(governanceAgentId);
  const initialLocator = useMemo(() => {
    const locator = parseFileCenterLocation(`${pathname}${search}`);
    return !memoryOnly || locator?.category === "memory" ? locator : null;
  }, [memoryOnly, pathname, search]);
  const agentId = governanceAgentId || initialLocator?.agentId || selectedAgent;
  const requestContext = useMemo(
    () => ({
      agentId,
      ...(governanceAgentId ? { governance: true as const } : {}),
    }),
    [agentId, governanceAgentId],
  );
  const open = (locator: FileLocator) => {
    const params = new URLSearchParams(buildFileCenterPath(locator).split("?")[1]);
    if (governanceAgentId) {
      params.set("governance", "runtime-config");
      params.set("agentId", governanceAgentId);
      const agentName = searchParams.get("agentName");
      if (agentName) params.set("agentName", agentName);
    }
    navigate({ pathname, search: params.toString() }, { replace: true });
  };
  const clear = () => {
    const params = new URLSearchParams(search);
    params.delete("stableId");
    params.delete("item");
    navigate({ pathname, search: params.toString() }, { replace: true });
  };

  return (
    <section className={styles.page} aria-label={t("files.agentWorkspace")}>
      <header className={workspaceStyles.drawerHeader}>
        <div className={workspaceStyles.fileMark} aria-hidden="true">
          {memoryOnly ? <Brain size={17} /> : <FileText size={17} />}
        </div>
        <div className={workspaceStyles.drawerTitle}>
          <strong>{t("files.title")}</strong>
          {governanceAgentId && (
            <span>
              {t("files.governanceMemoryTitle", {
                name: searchParams.get("agentName") || governanceAgentId,
              })}
            </span>
          )}
        </div>
      </header>
      <div className={styles.workspace}>
        <UnifiedFileCenter
          agentId={agentId}
          requestContext={requestContext}
          initialLocator={initialLocator}
          initialCategory={parseFileCategory(searchParams.get("category"))}
          standaloneCategory={memoryOnly ? "memory" : undefined}
          onOpen={open}
          onClear={clear}
        />
      </div>
    </section>
  );
}
