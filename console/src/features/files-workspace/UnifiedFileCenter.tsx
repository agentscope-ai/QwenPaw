import { Button, Tabs } from "antd";
import { ArrowLeft, Brain, Clock3, LibraryBig, Settings2 } from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import type { AgentRequestContext } from "../../api/modules/agentRequestContext";
import type {
  PersonalLibraryDocument,
  PersonalLibraryFolderScope,
} from "../../api/modules/personalLibrary";
import AgentConfigPanel from "./AgentConfigPanel";
import FilePreviewPane from "./FilePreviewPane";
import { type FileCategory, type FileLocator } from "./fileLocator";
import MemoryPanel from "./MemoryPanel";
import PersonalLibraryPanel from "./PersonalLibraryPanel";
import TemporaryAttachmentsPanel from "./TemporaryAttachmentsPanel";
import styles from "./PersonalWorkspaceNavigator.module.less";

export interface UnifiedFileCenterProps {
  agentId: string;
  requestContext: AgentRequestContext;
  initialLocator?: FileLocator | null;
  initialCategory?: FileCategory;
  onOpen?: (locator: FileLocator) => void;
  onClear?: () => void;
  onShareDocument?: (document: PersonalLibraryDocument) => void;
  standaloneCategory?: "library" | "memory";
  personalDirectory?: {
    filter?: PersonalLibraryFolderScope;
    revision: number;
    onMove: (document: PersonalLibraryDocument) => void;
  };
}

export default function UnifiedFileCenter(props: UnifiedFileCenterProps) {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  const locatorKey = props.initialLocator
    ? JSON.stringify([
        props.initialLocator.agentId,
        props.initialLocator.category,
        props.initialLocator.stableId,
        props.initialLocator.relativePath,
        props.initialLocator.conversationId,
        props.initialLocator.memoryScope,
        props.initialLocator.memorySection,
      ])
    : "";
  const locatorIdentity = useRef({ key: locatorKey, generation });
  if (locatorIdentity.current.key !== locatorKey) {
    locatorIdentity.current = { key: locatorKey, generation };
  }
  // A former account's selection must not be replayed on the identity remount.
  // Explicit navigation to a new locator remains available in the new account.
  const initialLocator =
    locatorIdentity.current.generation === generation
      ? props.initialLocator
      : null;
  return (
    <IdentityFileCenter
      key={generation}
      {...props}
      initialLocator={initialLocator}
    />
  );
}

function IdentityFileCenter({
  agentId,
  requestContext,
  initialLocator,
  initialCategory = "attachment",
  onOpen,
  onClear,
  onShareDocument,
  standaloneCategory,
  personalDirectory,
}: UnifiedFileCenterProps) {
  const { t } = useTranslation();
  const defaultCategory = standaloneCategory ?? initialCategory;
  const [activeCategory, setActiveCategory] = useState<FileCategory>(
    initialLocator?.category ?? defaultCategory,
  );
  const [selectedLocator, setSelectedLocator] = useState<FileLocator | null>(
    initialLocator ?? null,
  );
  const [libraryRevision, setLibraryRevision] = useState(0);

  useEffect(() => {
    if (
      initialLocator &&
      (initialLocator.category === "library" ||
        initialLocator.agentId === agentId)
    ) {
      setActiveCategory(initialLocator.category);
      setSelectedLocator(initialLocator);
    } else {
      setActiveCategory(defaultCategory);
      setSelectedLocator(null);
    }
  }, [agentId, defaultCategory, initialLocator]);

  const open = (locator: FileLocator) => {
    setSelectedLocator(locator);
    setActiveCategory(locator.category);
    onOpen?.(locator);
  };
  const closePreview = () => {
    setSelectedLocator(null);
    onClear?.();
  };
  const label = (icon: ReactNode, text: string) => (
    <span className={styles.tabLabel}>
      {icon}
      {text}
    </span>
  );
  const libraryDocumentChanged = (
    id: string,
    document: PersonalLibraryDocument | null,
  ) => {
    if (
      selectedLocator?.category !== "library" ||
      selectedLocator.stableId !== id
    )
      return;
    if (document) {
      open({ ...selectedLocator, relativePath: document.relative_path });
    } else {
      closePreview();
    }
  };
  const categoryPanel = (category: FileCategory, content: ReactNode) => (
    <div
      className={`${styles.categoryLayout} ${
        selectedLocator?.category === category
          ? styles.categoryLayoutWithPreview
          : ""
      }`}
    >
      <div className={styles.categoryList}>{content}</div>
      {selectedLocator?.category === category ? (
        <div className={styles.categoryPreview}>
          {standaloneCategory === "library" && (
            <div className={styles.previewToolbar}>
              <Button
                type="text"
                icon={<ArrowLeft size={16} />}
                onClick={closePreview}
              >
                {t("knowledge.backToList")}
              </Button>
            </div>
          )}
          <FilePreviewPane
            locator={selectedLocator}
            requestContext={requestContext}
          />
        </div>
      ) : null}
    </div>
  );
  const libraryPanel = categoryPanel(
    "library",
    <PersonalLibraryPanel
      locatorAgentId={agentId}
      refreshToken={libraryRevision + (personalDirectory?.revision ?? 0)}
      onOpen={open}
      onDocumentChanged={libraryDocumentChanged}
      onShare={onShareDocument}
      folderScope={personalDirectory?.filter}
      onMoveToFolder={personalDirectory?.onMove}
    />,
  );
  const memoryPanel = (
    <div className={styles.workspacePanel}>
      <MemoryPanel
        key={agentId}
        agentId={agentId}
        requestContext={requestContext}
        initialLocator={
          selectedLocator?.category === "memory" ? selectedLocator : null
        }
        onOpen={open}
      />
    </div>
  );

  const categoryTabs = (
    <Tabs
      className={styles.tabs}
      activeKey={activeCategory}
      onChange={(key) => {
        const category = key as FileCategory;
        setActiveCategory(category);
      }}
      items={[
        {
          key: "attachment",
          label: label(<Clock3 size={15} />, t("files.fileCenter.attachments")),
          children: categoryPanel(
            "attachment",
            <TemporaryAttachmentsPanel
              key={agentId}
              requestContext={requestContext}
              onLibraryChanged={() => setLibraryRevision((value) => value + 1)}
              onOpen={open}
            />,
          ),
        },
        {
          key: "library",
          label: label(<LibraryBig size={15} />, t("files.fileCenter.library")),
          children: libraryPanel,
        },
        {
          key: "agent_config",
          label: label(
            <Settings2 size={15} />,
            t("files.fileCenter.agentConfig"),
          ),
          children: (
            <div className={styles.workspacePanel}>
              <AgentConfigPanel
                agentId={agentId}
                requestContext={requestContext}
              />
            </div>
          ),
        },
        {
          key: "memory",
          label: label(<Brain size={15} />, t("files.fileCenter.memory")),
          children: memoryPanel,
        },
      ]}
    />
  );

  return (
    <div
      className={`${styles.surface} ${
        standaloneCategory === "library" ? styles.librarySurface : ""
      }`}
      style={{ flex: "1 1 auto", width: "100%", minWidth: 0 }}
      data-testid="unified-file-center"
      data-selected-item={
        selectedLocator?.stableId ?? selectedLocator?.relativePath ?? ""
      }
    >
      {activeCategory === "artifact" &&
      selectedLocator?.category === "artifact" ? (
        <div className={styles.workspacePanel}>
          <Button
            type="text"
            icon={<ArrowLeft size={16} />}
            onClick={() => {
              closePreview();
              setActiveCategory(standaloneCategory ?? "library");
            }}
          >
            {t("knowledge.backToList")}
          </Button>
          <FilePreviewPane
            locator={selectedLocator}
            requestContext={requestContext}
          />
        </div>
      ) : standaloneCategory === "library" ? (
        libraryPanel
      ) : standaloneCategory === "memory" ? (
        memoryPanel
      ) : (
        categoryTabs
      )}
    </div>
  );
}
