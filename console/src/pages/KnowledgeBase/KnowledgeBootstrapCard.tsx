import {
  Alert,
  Button,
  Card,
  Popconfirm,
  Skeleton,
  Space,
  Typography,
} from "antd";
import { useRef, useState, useSyncExternalStore } from "react";
import { RefreshCw, Settings2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { enterpriseKnowledgeApi } from "../../api/modules/knowledge";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import EnterpriseMembersPanel from "./EnterpriseMembersDialog";
import KnowledgeGovernanceDialog from "./KnowledgeGovernanceDialog";
import { useKnowledgeData, useKnowledgeRefresh } from "./knowledgeNavigation";

export default function KnowledgeBootstrapCard() {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  return <KnowledgeManagement key={generation} />;
}

function KnowledgeManagement() {
  const { t } = useTranslation();
  const [revision, refresh] = useKnowledgeRefresh();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const pending = useRef(false);
  const [governance, setGovernance] = useState(false);
  const eligibility = useKnowledgeData(
    "governance-bootstrap",
    revision,
    enterpriseKnowledgeApi.membership,
  );

  const initialize = async () => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(false);
    try {
      await enterpriseKnowledgeApi.bootstrap();
      refresh();
    } catch {
      setError(true);
    } finally {
      setBusy(false);
      pending.current = false;
    }
  };
  const data = eligibility?.data;
  if (!eligibility) return <Skeleton active paragraph={{ rows: 5 }} />;
  if (eligibility.error)
    return (
      <Alert
        showIcon
        type="error"
        message={t("knowledge.loadFailed")}
        action={
          <Button onClick={refresh} icon={<RefreshCw size={16} />}>
            {t("common.refresh", "刷新")}
          </Button>
        }
      />
    );
  if (data?.role === "manager")
    return (
      <>
        <EnterpriseMembersPanel
          canDelete={data.can_delete_members === true}
          canGroupGrant={data.can_manage_group_membership === true}
          extraActions={
            <Button
              icon={<Settings2 size={16} />}
              onClick={() => setGovernance(true)}
            >
              {t("enterpriseManagement.rules", "建库与管理规则")}
            </Button>
          }
        />
        {governance && (
          <KnowledgeGovernanceDialog
            onClose={() => setGovernance(false)}
            onChanged={refresh}
          />
        )}
      </>
    );
  if (!data?.can_bootstrap)
    return (
      <Alert
        showIcon
        type="info"
        message={t(
          "enterpriseManagement.noPermission",
          "此页面仅对企业知识管理员开放，请联系企业知识管理员。",
        )}
        action={
          <Button onClick={refresh} icon={<RefreshCw size={16} />}>
            {t("common.refresh", "刷新")}
          </Button>
        }
      />
    );
  return (
    <Card
      title={t("enterpriseManagement.knowledgeTab", "知识库管理")}
      size="small"
      style={{ marginBottom: 16 }}
    >
      <Space direction="vertical">
        <Typography.Text type="secondary">
          {t("knowledge.governance.bootstrapHint")}
        </Typography.Text>
        {error && (
          <Alert showIcon type="error" message={t("knowledge.loadFailed")} />
        )}
        {data?.can_bootstrap && (
          <Popconfirm
            title={t("knowledge.governance.bootstrapConfirm")}
            okText={t("knowledge.governance.initialize")}
            cancelText={t("common.cancel")}
            onConfirm={initialize}
          >
            <Button loading={busy}>
              {t("knowledge.governance.initialize")}
            </Button>
          </Popconfirm>
        )}
      </Space>
    </Card>
  );
}
