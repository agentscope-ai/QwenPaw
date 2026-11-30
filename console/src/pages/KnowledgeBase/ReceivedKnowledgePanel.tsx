import {
  Alert,
  Button,
  Descriptions,
  Dropdown,
  Empty,
  Input,
  Skeleton,
  Space,
  Table,
  Tabs,
  Tag,
} from "antd";
import { FileText, MoreHorizontal } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSharingApi,
  type ReceivedKnowledge,
} from "../../api/modules/knowledge";
import {
  formatKnowledgeDate,
  useKnowledgeNavigation,
  useKnowledgeRefresh,
  useKnowledgeScroll,
} from "./knowledgeNavigation";
import KnowledgeDocumentPreview from "./KnowledgeDocumentPreview";
import KnowledgeIndexStatus from "./KnowledgeIndexStatus";
import KnowledgeSourceTag from "../../features/files-workspace/KnowledgeSourceTag";
import { KnowledgeDownloadButton } from "./KnowledgeTextPreview";
import { downloadFileFromUrl } from "../../utils/downloadFileFromUrl";
import styles from "./index.module.less";

export default function ReceivedKnowledgePanel() {
  const { t, i18n } = useTranslation();
  const { params, update } = useKnowledgeNavigation();
  const versionId = params.get("versionId");
  const query = params.get("q") ?? "";
  const [items, setItems] = useState<ReceivedKnowledge[] | null>(null);
  const [revision, refresh] = useKnowledgeRefresh();
  const [failed, setFailed] = useState(false);
  const [operationFailed, setOperationFailed] = useState(false);
  const [documentTab, setDocumentTab] = useState("preview");
  const selected = items?.find((item) => item.id === versionId);
  const position = useKnowledgeScroll<HTMLElement>("received", !!items);

  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    void knowledgeSharingApi
      .received(controller.signal)
      .then((documents) => {
        if (!controller.signal.aborted) setItems(documents);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setItems(null);
          setFailed(true);
        }
      });
    return () => controller.abort();
  }, [revision]);

  const selectedId = selected?.id;
  const load = useCallback(
    (offset: number, signal: AbortSignal) =>
      knowledgeSharingApi.text(selectedId!, offset, signal),
    [selectedId],
  );
  const close = () => update({ versionId: null }, true);
  const rows = items?.filter((item) =>
    [item.name, item.shared_by ?? ""].some((value) =>
      value.toLowerCase().includes(query.toLowerCase()),
    ),
  );
  const more = (item: ReceivedKnowledge, detail = false) => (
    <Dropdown
      trigger={["click"]}
      placement="bottomRight"
      menu={{
        items: [
          { key: "preview", label: t("knowledge.detail.preview") },
          { key: "info", label: t("knowledge.detail.info") },
          { key: "rights", label: t("knowledge.detail.permissions") },
          ...(item.allow_download
            ? [{ key: "download", label: t("files.personalLibrary.download") }]
            : []),
        ],
        onClick: ({ key }) => {
          if (key === "download") {
            setOperationFailed(false);
            void downloadFileFromUrl(
              knowledgeSharingApi.downloadUrl(item.id),
              item.name,
            ).catch(() => setOperationFailed(true));
          } else {
            setDocumentTab(key);
            update({ versionId: item.id });
          }
        },
      }}
    >
      <Button
        type="text"
        className={styles.moreButton}
        aria-label={`${item.name} 的${detail ? "详情操作" : "操作菜单"}`}
        icon={<MoreHorizontal size={18} />}
      />
    </Dropdown>
  );

  return (
    <section
      className={`${styles.catalog} ${styles.receivedCatalog}`}
      aria-label={t("knowledge.received")}
      ref={position}
    >
      <header className={styles.row}>
        <Input.Search
          aria-label={t("knowledge.columns.searchShared")}
          placeholder={t("knowledge.columns.searchShared")}
          className={styles.search}
          allowClear
          value={query}
          onChange={(event) => update({ q: event.target.value }, true)}
        />
        <Button onClick={refresh}>{t("files.personalLibrary.refresh")}</Button>
      </header>
      {operationFailed && (
        <Alert
          className={styles.notice}
          showIcon
          type="error"
          message={t("files.personalLibrary.downloadFailed")}
        />
      )}
      <div className={selected ? styles.withPreview : styles.catalogList}>
        <div className={styles.catalogList}>
          {failed ? (
            <Alert showIcon type="error" message={t("knowledge.loadFailed")} />
          ) : items === null ? (
            <Skeleton active paragraph={{ rows: 4 }} />
          ) : (
            <>
              {versionId && !selected && (
                <Alert
                  className={styles.notice}
                  showIcon
                  closable
                  onClose={close}
                  type="info"
                  message={t("knowledge.locationUnavailable")}
                />
              )}
              <Table<ReceivedKnowledge>
                size="small"
                dataSource={rows}
                rowKey="id"
                pagination={false}
                tableLayout="fixed"
                scroll={{ x: 790 }}
                locale={{
                  emptyText: (
                    <Empty
                      description={t(
                        query
                          ? "knowledge.noSearchResults"
                          : "knowledge.noReceived",
                      )}
                    />
                  ),
                }}
                columns={[
                  {
                    title: t("knowledge.columns.name"),
                    key: "name",
                    width: 230,
                    render: (_, item) => (
                      <button
                        className={`${styles.textLink} ${styles.documentLink}`}
                        title={item.name}
                        onClick={() => {
                          setDocumentTab("preview");
                          update({ versionId: item.id });
                        }}
                      >
                        <FileText size={16} aria-hidden />
                        <span className={styles.fileName}>{item.name}</span>
                      </button>
                    ),
                  },
                  {
                    title: t("knowledge.columns.sharedBy"),
                    key: "sharedBy",
                    width: 112,
                    render: (_, item) => item.shared_by || "—",
                  },
                  {
                    title: t("knowledge.columns.source"),
                    key: "source",
                    width: 110,
                    render: (_, item) => (
                      <KnowledgeSourceTag sourceKind={item.source_kind}>
                        {t(
                          `files.personalLibrary.sources.${
                            item.source_kind ?? "unknown"
                          }`,
                        )}
                      </KnowledgeSourceTag>
                    ),
                  },
                  {
                    title: t("knowledge.columns.sharedAt"),
                    key: "sharedAt",
                    width: 130,
                    render: (_, item) =>
                      formatKnowledgeDate(item.shared_at, i18n.language),
                  },
                  {
                    title: t("knowledge.columns.access"),
                    key: "access",
                    width: 106,
                    render: (_, item) => (
                      <Tag>
                        {t(
                          item.allow_download
                            ? "knowledge.downloadAllowed"
                            : "knowledge.previewOnly",
                        )}
                      </Tag>
                    ),
                  },
                  {
                    title: t("knowledge.detail.index"),
                    key: "index",
                    width: 102,
                    render: (_, item) => (
                      <KnowledgeIndexStatus status={item.index_status} />
                    ),
                  },
                  {
                    title: t("knowledge.columns.actions"),
                    key: "actions",
                    width: 74,
                    fixed: "right",
                    render: (_, item) => more(item),
                  },
                ]}
              />
            </>
          )}
        </div>
        {selected && (
          <aside className={styles.details}>
            <header className={styles.row}>
              <strong>{selected.name}</strong>
              <Space>
                <Button onClick={close}>{t("knowledge.backToList")}</Button>
                {more(selected, true)}
              </Space>
            </header>
            <Tabs
              activeKey={documentTab}
              onChange={setDocumentTab}
              destroyOnHidden
              items={[
                {
                  key: "preview",
                  label: t("knowledge.detail.preview"),
                  children: (
                    <>
                      {selected.allow_download && (
                        <KnowledgeDownloadButton
                          name={selected.name}
                          url={knowledgeSharingApi.downloadUrl(selected.id)}
                        />
                      )}
                      <KnowledgeDocumentPreview
                        key={selected.id}
                        name={selected.name}
                        load={load}
                        revision={revision}
                        originalUrl={
                          selected.allow_download
                            ? knowledgeSharingApi.downloadUrl(selected.id)
                            : undefined
                        }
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
                              sourceKind={selected.source_kind}
                            >
                              {t(
                                `files.personalLibrary.sources.${
                                  selected.source_kind ?? "unknown"
                                }`,
                              )}
                            </KnowledgeSourceTag>
                          ),
                        },
                        {
                          key: "by",
                          label: t("knowledge.columns.sharedBy"),
                          children: selected.shared_by || "—",
                        },
                        {
                          key: "time",
                          label: t("knowledge.columns.sharedAt"),
                          children: formatKnowledgeDate(
                            selected.shared_at,
                            i18n.language,
                          ),
                        },
                      ]}
                    />
                  ),
                },
                {
                  key: "rights",
                  label: t("knowledge.detail.permissions"),
                  children: (
                    <div>
                      <p>{t("knowledge.detail.fixedVersion")}</p>
                      <Tag>{t("knowledge.previewOnly")}</Tag>
                      {selected.allow_download && (
                        <Tag>{t("knowledge.downloadAllowed")}</Tag>
                      )}
                    </div>
                  ),
                },
              ]}
            />
          </aside>
        )}
      </div>
    </section>
  );
}
