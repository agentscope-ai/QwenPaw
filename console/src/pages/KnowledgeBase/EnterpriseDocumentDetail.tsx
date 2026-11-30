import {
  Alert,
  Button,
  Descriptions,
  Dropdown,
  List,
  Popconfirm,
  Skeleton,
  Space,
  Tabs,
  Tag,
} from "antd";
import { MoreHorizontal } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  enterpriseKnowledgeApi,
  type EnterpriseDocument,
  type KnowledgeDocumentVersion,
} from "../../api/modules/knowledge";
import {
  formatKnowledgeDate,
  isKnowledgeUnavailable,
} from "./knowledgeNavigation";
import KnowledgeDocumentPreview from "./KnowledgeDocumentPreview";
import KnowledgeIndexStatus from "./KnowledgeIndexStatus";
import KnowledgeSourceTag from "../../features/files-workspace/KnowledgeSourceTag";
import { KnowledgeDownloadButton } from "./KnowledgeTextPreview";
import { downloadFileFromUrl } from "../../utils/downloadFileFromUrl";
import styles from "./index.module.less";

interface Props {
  document: EnterpriseDocument;
  versionId: string | null;
  revision: number;
  scopeName: string;
  onClose: () => void;
  onVersion: (versionId: string | null) => void;
  onRefresh: () => void;
}

export function documentSourceLabel(document: EnterpriseDocument) {
  if (document.source_kind === "generated")
    return "knowledge.sources.generated";
  if (document.source_type === "chat_upload")
    return "knowledge.sources.chatUpload";
  if (document.source_kind === "uploaded") return "knowledge.sources.uploaded";
  return "knowledge.sources.unknown";
}

const permissions = ["reference", "download", "export", "reshare"] as const;

export default function EnterpriseDocumentDetail({
  document,
  versionId,
  revision,
  scopeName,
  onClose,
  onVersion,
  onRefresh,
}: Props) {
  const { t, i18n } = useTranslation();
  const [tab, setTab] = useState("preview");
  const [versions, setVersions] = useState<KnowledgeDocumentVersion[] | null>(
    null,
  );
  const [error, setError] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const effectiveVersion =
    document.version_id ?? versionId ?? document.current_version_id;
  const selected = versions?.find((version) => version.id === effectiveVersion);
  const selectedName = selected?.name ?? document.name;
  const originalUrl =
    document.can_download === true
      ? enterpriseKnowledgeApi.downloadUrl(document.id, effectiveVersion)
      : undefined;
  const withdrawVersion = async (id: string) => {
    setWithdrawing(true);
    try {
      await enterpriseKnowledgeApi.withdrawVersion(document.id, id);
      if (effectiveVersion === id) onVersion(null);
      onRefresh();
    } catch {
      setError(true);
    } finally {
      setWithdrawing(false);
    }
  };

  useEffect(() => {
    if (tab !== "versions") return;
    const controller = new AbortController();
    setError(false);
    void enterpriseKnowledgeApi
      .versions(document.id, controller.signal)
      .then((rows) => {
        if (!controller.signal.aborted) setVersions(rows);
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return;
        if (isKnowledgeUnavailable(failure)) setVersions([]);
        else setError(true);
      });
    return () => controller.abort();
  }, [document.id, revision, tab]);

  const load = useCallback(
    (offset: number, signal: AbortSignal) =>
      enterpriseKnowledgeApi.text(
        document.id,
        effectiveVersion,
        offset,
        signal,
      ),
    [document.id, effectiveVersion],
  );
  return (
    <aside className={styles.details} aria-label={t("knowledge.detail.info")}>
      <header className={styles.row}>
        <strong>{document.name}</strong>
        <Space>
          <Button onClick={onClose}>{t("knowledge.backToList")}</Button>
          <Dropdown
            trigger={["click"]}
            menu={{
              items: [
                { key: "info", label: t("knowledge.detail.info") },
                { key: "versions", label: t("knowledge.detail.versions") },
                {
                  key: "permissions",
                  label: t("knowledge.detail.permissions"),
                },
                ...(originalUrl
                  ? [{ key: "download", label: t("knowledge.download") }]
                  : []),
              ],
              onClick: ({ key }) => {
                if (key === "download" && originalUrl) {
                  void downloadFileFromUrl(originalUrl, selectedName).catch(
                    () => setError(true),
                  );
                } else setTab(key);
              },
            }}
          >
            <Button
              type="text"
              className={styles.moreButton}
              aria-label={`${document.name} 的操作菜单`}
              icon={<MoreHorizontal size={19} />}
            />
          </Dropdown>
        </Space>
      </header>
      {error && tab !== "versions" && (
        <Alert
          showIcon
          type="error"
          message={t("files.personalLibrary.downloadFailed")}
        />
      )}
      <Tabs
        activeKey={tab}
        onChange={setTab}
        destroyOnHidden
        items={[
          {
            key: "preview",
            label: t("knowledge.detail.preview"),
            children: (
              <>
                <Space className={styles.notice} wrap>
                  <Tag>
                    {t(
                      effectiveVersion === document.current_version_id
                        ? "knowledge.detail.current"
                        : effectiveVersion === document.pending_version_id
                        ? "knowledge.detail.pending"
                        : "knowledge.detail.history",
                    )}
                  </Tag>
                  {originalUrl && (
                    <KnowledgeDownloadButton
                      name={selectedName}
                      url={originalUrl}
                    />
                  )}
                </Space>
                <KnowledgeDocumentPreview
                  key={effectiveVersion}
                  name={selectedName}
                  load={load}
                  revision={revision}
                  originalUrl={originalUrl}
                />
              </>
            ),
          },
          {
            key: "info",
            label: t("knowledge.detail.info"),
            children: (
              <Descriptions
                column={1}
                size="small"
                items={[
                  {
                    key: "source",
                    label: t("knowledge.columns.source"),
                    children: (
                      <KnowledgeSourceTag
                        sourceKind={document.source_kind}
                        sourceType={document.source_type}
                      >
                        {t(documentSourceLabel(document))}
                      </KnowledgeSourceTag>
                    ),
                  },
                  {
                    key: "submitter",
                    label: t("knowledge.columns.submitter"),
                    children: document.submitted_by_display_name || "—",
                  },
                  {
                    key: "updatedBy",
                    label: t("knowledge.columns.updatedBy"),
                    children: document.updated_by_display_name || "—",
                  },
                  {
                    key: "updated",
                    label: t("knowledge.columns.updated"),
                    children: formatKnowledgeDate(
                      document.updated_at,
                      i18n.language,
                    ),
                  },
                  {
                    key: "status",
                    label: t("knowledge.detail.publication"),
                    children: t(`knowledge.status.${document.status}`),
                  },
                  {
                    key: "index",
                    label: t("knowledge.detail.index"),
                    children: (
                      <KnowledgeIndexStatus status={document.index_status} />
                    ),
                  },
                ]}
              />
            ),
          },
          {
            key: "versions",
            label: t("knowledge.detail.versions"),
            children: error ? (
              <Alert
                showIcon
                type="error"
                message={t("knowledge.loadFailed")}
              />
            ) : versions === null ? (
              <Skeleton active paragraph={{ rows: 2 }} />
            ) : (
              <List
                dataSource={
                  versions.length
                    ? versions
                    : [
                        {
                          id: document.current_version_id,
                          name: document.name,
                          current: true,
                          pending: false,
                          created_at: "",
                        },
                      ]
                }
                rowKey="id"
                renderItem={(version) => (
                  <List.Item>
                    <div>
                      <button
                        className={styles.textLink}
                        onClick={() => {
                          onVersion(version.id);
                          setTab("preview");
                        }}
                      >
                        {version.name}
                      </button>
                      <div className={styles.muted}>
                        {formatKnowledgeDate(
                          version.published_at ?? version.created_at,
                          i18n.language,
                        )}
                        {version.published_by_display_name &&
                          ` · ${version.published_by_display_name}`}
                      </div>
                    </div>
                    <Space wrap>
                      <Tag>
                        {t(
                          version.current
                            ? "knowledge.detail.current"
                            : version.pending
                            ? "knowledge.detail.pending"
                            : "knowledge.detail.history",
                        )}
                      </Tag>
                      {version.version_status && (
                        <Tag>
                          {t(`knowledge.status.${version.version_status}`, {
                            defaultValue: "—",
                          })}
                        </Tag>
                      )}
                      {document.can_publish &&
                        version.version_status === "published" &&
                        !version.current && (
                          <Popconfirm
                            title={t("knowledge.detail.withdrawVersionConfirm")}
                            onConfirm={() => withdrawVersion(version.id)}
                          >
                            <Button danger size="small" loading={withdrawing}>
                              {t("knowledge.detail.withdrawVersion")}
                            </Button>
                          </Popconfirm>
                        )}
                    </Space>
                  </List.Item>
                )}
              />
            ),
          },
          {
            key: "permissions",
            label: t("knowledge.detail.permissions"),
            children: (
              <>
                <p>
                  {t(
                    `knowledge.detail.accessSource.${
                      document.permission_source ?? "space"
                    }`,
                    {
                      name: scopeName,
                      defaultValue: scopeName,
                    },
                  )}
                </p>
                <Space wrap>
                  <Tag color="green">{t("knowledge.detail.canView")}</Tag>
                  {permissions.map((key) => (
                    <Tag
                      key={key}
                      color={
                        document[`can_${key}`] === true ? "green" : undefined
                      }
                    >
                      {t(`knowledge.detail.capability.${key}`)} ·{" "}
                      {t(
                        document[`can_${key}`] === true
                          ? "knowledge.detail.allowed"
                          : "knowledge.detail.unavailable",
                      )}
                    </Tag>
                  ))}
                </Space>
              </>
            ),
          },
        ]}
      />
    </aside>
  );
}
