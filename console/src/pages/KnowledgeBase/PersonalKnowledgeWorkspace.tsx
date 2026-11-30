import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import type { PersonalLibraryDocument } from "../../api/modules/personalLibrary";
import UnifiedFileCenter from "../../features/files-workspace/UnifiedFileCenter";
import type { FileLocator } from "../../features/files-workspace/fileLocator";
import { useKnowledgeNavigation } from "./knowledgeNavigation";
import styles from "./index.module.less";

const OWNER_CONTEXT = {};
interface Props {
  initialLocator: FileLocator | null;
  onShare: (document: PersonalLibraryDocument) => void;
}

export default function PersonalKnowledgeWorkspace({
  initialLocator,
  onShare,
}: Props) {
  const { t } = useTranslation();
  const { params, update } = useKnowledgeNavigation();
  const oldFolder = params.get("folderId");
  useEffect(() => {
    // 旧文件夹地址继续打开同一稳定文档，个人列表统一展示全部可用资料。
    if (oldFolder) update({ folderId: null }, true);
  }, [oldFolder, update]);
  return (
    <section
      className={styles.personalFlatWorkspace}
      aria-label={t("knowledge.owned")}
    >
      <UnifiedFileCenter
        agentId=""
        requestContext={OWNER_CONTEXT}
        initialLocator={initialLocator}
        standaloneCategory="library"
        onOpen={(locator) =>
          update({
            view: "owned",
            category: "library",
            stableId: locator.stableId ?? null,
            item: null,
            agentId: null,
            folderId: null,
          })
        }
        onClear={() =>
          update(
            { category: null, stableId: null, item: null, view: "owned" },
            true,
          )
        }
        onShareDocument={onShare}
      />
    </section>
  );
}
