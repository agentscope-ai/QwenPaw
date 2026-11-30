import { Tooltip } from "antd";
import { useTranslation } from "react-i18next";

export default function KnowledgeIndexStatus({ status }: { status?: string }) {
  const { t } = useTranslation();
  if (!status) return <>—</>;
  const label = t(`knowledge.index.${status}`, { defaultValue: "—" });
  if (status === "on_demand") {
    const hint = t("knowledge.index.onDemandHint");
    return (
      <Tooltip title={hint}>
        <span aria-label={`${label} ${hint}`}>{label}</span>
      </Tooltip>
    );
  }
  return <>{label}</>;
}
