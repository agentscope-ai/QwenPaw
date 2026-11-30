import {
  Alert,
  Button,
  Descriptions,
  Modal,
  Space,
  Spin,
  Table,
  Tag,
} from "antd";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  personalLibraryApi,
  type PersonalLibraryDocument,
  type PersonalLibraryVersion,
} from "../../api/modules/personalLibrary";
import type { AgentRequestContext } from "../../api/modules/agentRequestContext";
import { useAgentStore } from "../../stores/agentStore";
import KnowledgeSourceTag from "./KnowledgeSourceTag";

export default function PersonalKnowledgeDetails({
  document,
  context,
  onClose,
  onVersion,
}: {
  document: PersonalLibraryDocument | null;
  context?: AgentRequestContext;
  onClose: () => void;
  onVersion: (version: PersonalLibraryVersion) => void;
}) {
  const { t, i18n } = useTranslation();
  const agents = useAgentStore((state) => state.agents);
  const [versions, setVersions] = useState<PersonalLibraryVersion[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const id = document?.id;
  const agentId = context?.agentId;
  const governance = context?.governance;
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    setVersions([]);
    void personalLibraryApi
      .versions(id, context, controller.signal)
      .then((rows) => {
        if (!controller.signal.aborted) setVersions(rows);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [id, agentId, governance]);
  const formatTime = (value: string) => {
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? "—"
      : date.toLocaleString(i18n.resolvedLanguage || "zh-CN");
  };
  const sourceAgent = agents.find(
    (agent) => agent.id === document?.source_agent_key,
  );
  return (
    <Modal
      open={document !== null}
      title={document?.name}
      onCancel={onClose}
      footer={null}
      width={740}
      destroyOnHidden
    >
      {document && (
        <>
          <Descriptions
            column={1}
            size="small"
            items={[
              {
                key: "source",
                label: t("knowledge.columns.source", "内容来源"),
                children: (
                  <KnowledgeSourceTag sourceKind={document.source_kind}>
                    {t(
                      `files.personalLibrary.sources.${
                        document.source_kind ?? "unknown"
                      }`,
                    )}
                  </KnowledgeSourceTag>
                ),
              },
              {
                key: "ownership",
                label: t("knowledge.columns.ownership", "归属"),
                children: t("knowledge.visibility.personal", "本人所有"),
              },
              {
                key: "updated",
                label: t("knowledge.columns.updated", "更新时间"),
                children: formatTime(document.updated_at),
              },
              ...(sourceAgent
                ? [
                    {
                      key: "agent",
                      label: t("knowledge.sourceAgent", "来源智能体"),
                      children: sourceAgent.name,
                    },
                  ]
                : []),
              {
                key: "permissions",
                label: t("knowledge.permissions", "权限"),
                children: t(
                  "knowledge.personalPermissionHint",
                  "你持有此资料。分享按固定版本授权，接收人的原件下载权限单独设置。",
                ),
              },
            ]}
          />
          <Space direction="vertical" style={{ width: "100%", marginTop: 16 }}>
            <strong>{t("knowledge.versions", "版本")}</strong>
            {loading ? (
              <Spin />
            ) : failed ? (
              <Alert
                type="error"
                showIcon
                message={t(
                  "knowledge.versionsFailed",
                  "版本加载失败，请重新打开详情。",
                )}
              />
            ) : (
              <Table<PersonalLibraryVersion>
                dataSource={versions}
                rowKey="id"
                size="small"
                pagination={false}
                scroll={{ x: 540 }}
                columns={[
                  {
                    title: t("knowledge.versions", "版本"),
                    key: "version",
                    render: (_, row, index) => (
                      <Space>
                        {`v${versions.length - index}`}
                        {row.current && (
                          <Tag>{t("knowledge.currentVersion", "当前版本")}</Tag>
                        )}
                      </Space>
                    ),
                  },
                  {
                    title: t("knowledge.columns.name", "名称"),
                    dataIndex: "name",
                    key: "name",
                  },
                  {
                    title: t("knowledge.createdAt", "保存时间"),
                    dataIndex: "created_at",
                    key: "created",
                    render: formatTime,
                  },
                  {
                    title: t("knowledge.columns.actions", "操作"),
                    key: "action",
                    render: (_, row) => (
                      <Button size="small" onClick={() => onVersion(row)}>
                        {t("knowledge.previewVersion", "预览此版本")}
                      </Button>
                    ),
                  },
                ]}
              />
            )}
          </Space>
        </>
      )}
    </Modal>
  );
}
