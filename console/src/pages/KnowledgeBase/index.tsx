import { Tabs } from "antd";
import { LibraryBig } from "lucide-react";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import type { PersonalLibraryDocument } from "../../api/modules/personalLibrary";
import { parseFileCenterLocation } from "../../features/files-workspace/fileLocator";
import workspaceStyles from "../../features/files-workspace/FilesWorkspace.module.less";
import {
  getAuthenticatedStorageUserId,
  getUserScopedStorageKey,
} from "../../stores/identityStorage";
import styles from "../Files/index.module.less";
import EnterpriseKnowledgePanel from "./EnterpriseKnowledgePanel";
import KnowledgeShareDialog from "./KnowledgeShareDialog";
import PersonalKnowledgeWorkspace from "./PersonalKnowledgeWorkspace";
import ReceivedKnowledgePanel from "./ReceivedKnowledgePanel";
import pageStyles from "./index.module.less";

type KnowledgeView = "owned" | "received" | "enterprise";

function rememberedLocation(key: string | null): string | null {
  if (!key) return null;
  try {
    const value = sessionStorage.getItem(key);
    return value?.startsWith("?") ? value : null;
  } catch {
    return null;
  }
}

export default function KnowledgeBasePage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  const [share, setShare] = useState<{
    generation: number;
    document: PersonalLibraryDocument;
  } | null>(null);
  const viewParam = new URLSearchParams(search).get("view");
  const view: KnowledgeView =
    viewParam === "enterprise" || viewParam === "received"
      ? viewParam
      : "owned";
  const userId = getAuthenticatedStorageUserId();
  const storageKey = userId
    ? getUserScopedStorageKey("knowledge-base-location", userId)
    : null;
  const restored = !search ? rememberedLocation(storageKey) : null;
  useEffect(() => {
    if (!storageKey || restored) return;
    try {
      const params = new URLSearchParams(search || "?view=owned");
      params.delete("q");
      sessionStorage.setItem(storageKey, `?${params.toString()}`);
    } catch {
      // Storage is optional in constrained browser sessions.
    }
  }, [restored, search, storageKey]);

  const openView = (next: KnowledgeView) => {
    setShare(null);
    navigate(`${pathname}?view=${next}`);
  };
  const initialLocator = useMemo(() => {
    const locator = parseFileCenterLocation(`${pathname}${search}`);
    return locator?.category === "library" && locator.stableId
      ? { ...locator, agentId: "" }
      : null;
  }, [pathname, search]);

  if (restored) return <Navigate replace to={`${pathname}${restored}`} />;

  return (
    <section
      className={styles.page}
      aria-label={t("nav.knowledgeBase", "Knowledge base")}
    >
      <header className={workspaceStyles.drawerHeader}>
        <div className={workspaceStyles.fileMark} aria-hidden="true">
          <LibraryBig size={17} />
        </div>
        <div className={workspaceStyles.drawerTitle}>
          <strong>{t("nav.knowledgeBase", "Knowledge base")}</strong>
        </div>
        <Link to="/files">{t("files.agentWorkspace")}</Link>
      </header>
      <div className={styles.workspace}>
        <Tabs
          className={pageStyles.tabs}
          activeKey={view}
          onChange={(key) => openView(key as KnowledgeView)}
          destroyOnHidden
          items={[
            {
              key: "owned",
              label: t("knowledge.owned"),
              children: (
                <PersonalKnowledgeWorkspace
                  key={generation}
                  initialLocator={initialLocator}
                  onShare={(document) => setShare({ generation, document })}
                />
              ),
            },
            {
              key: "received",
              label: t("knowledge.received"),
              children: <ReceivedKnowledgePanel key={generation} />,
            },
            {
              key: "enterprise",
              label: t("knowledge.enterprise"),
              children: <EnterpriseKnowledgePanel key={generation} />,
            },
          ]}
        />
      </div>
      {view === "owned" && share?.generation === generation && (
        <KnowledgeShareDialog
          key={share.document.id}
          document={share.document}
          onClose={() => setShare(null)}
        />
      )}
    </section>
  );
}
