import { Tabs } from "antd";
import { Building2, LibraryBig } from "lucide-react";
import { useTranslation } from "react-i18next";
import KnowledgeBootstrapCard from "../../KnowledgeBase/KnowledgeBootstrapCard";
import styles from "./index.module.less";

export default function EnterpriseManagementPage() {
  const { t } = useTranslation();
  return (
    <section
      className={styles.page}
      aria-label={t("nav.enterpriseManagement", "企业管理")}
    >
      <header className={styles.heading}>
        <span className={styles.icon}>
          <Building2 size={24} aria-hidden />
        </span>
        <h2>{t("nav.enterpriseManagement", "企业管理")}</h2>
      </header>
      <Tabs
        className={styles.tabs}
        activeKey="knowledge"
        items={[
          {
            key: "knowledge",
            label: (
              <span className={styles.tabLabel}>
                <LibraryBig size={17} aria-hidden />
                {t("enterpriseManagement.knowledgeTab", "知识库管理")}
              </span>
            ),
            children: <KnowledgeBootstrapCard />,
          },
        ]}
      />
    </section>
  );
}
